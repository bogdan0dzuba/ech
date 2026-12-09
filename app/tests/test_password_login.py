"""Пароль как второй способ входа по почте (решение 50). Инварианты в описании echo_api/passwords.py."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, count, sign_in
from sqlalchemy import select, update
from test_email_login import Mailbox, age, start, verify

from echo_api import email_auth as ea
from echo_api import passwords as pw
from echo_api.email_routes import get_mailer
from echo_api.main import app
from echo_api.models import AppUser, EmailChallenge, PasswordFailure, UserSession

H = {"Origin": ORIGIN}
PASS = "Correct horse 42"


@pytest.fixture
def box(web, monkeypatch):
    monkeypatch.setenv("ECHO_EMAIL_LOGIN", "on")
    monkeypatch.setenv("POSTBOX_KEY_ID", "id")
    monkeypatch.setenv("POSTBOX_KEY_SECRET", "secret")
    monkeypatch.setenv("POSTBOX_FROM", "noreply@echo-ai.tech")
    b = Mailbox()
    app.dependency_overrides[get_mailer] = lambda: b
    return b


def start_pw(web, email="anna@mail.ru", password=PASS):
    return web.post("/auth/email/start", json={"email": email, "consent": True, "password": password}, headers=H)


def register(web, box, email="anna@mail.ru", password=PASS):
    assert start_pw(web, email, password).status_code == 200
    r = verify(web, box.code(email))
    assert r.status_code == 200, r.text
    return r


def login(client, email="anna@mail.ru", password=PASS, consent=True):
    return client.post("/auth/password/login", json={"email": email, "password": password, "consent": consent},
                       headers=H)


def new_client():
    return TestClient(app, follow_redirects=False)


def test_register_with_password_then_login_by_password(web, box, db):
    r = register(web, box)
    assert r.json() == {"ok": True, "password_set": True}
    user = db.scalar(select(AppUser))
    assert user.password_hash.startswith("$argon2id$v=19$m=19456,t=2,p=1$") and PASS not in user.password_hash
    assert web.get("/api/me").json()["user"]["has_password"] is True
    other = new_client()
    r = login(other)
    assert r.status_code == 200 and r.json() == {"ok": True} and "echo_session" in r.headers["set-cookie"]
    assert other.get("/api/me").json()["user"]["email"] == "anna@mail.ru"
    assert login(new_client(), "ANNA@mail.ru ").status_code == 200  # адрес без учета регистра


def test_password_never_stored_in_plain(web, box, db):
    start_pw(web)
    row = db.scalar(select(EmailChallenge))
    assert row.password_hash.startswith("$argon2id$") and PASS not in repr(
        [getattr(row, c.key) for c in EmailChallenge.__table__.columns])
    verify(web, box.code())
    u = db.scalar(select(AppUser))
    assert PASS not in repr([getattr(u, c.key) for c in AppUser.__table__.columns])
    assert PASS not in box.sent[0][2]


@pytest.mark.parametrize("bad", ["short7!", "x" * 129, "        ", "anna@mail.ru", "ANNA", "anna"])
def test_weak_password_rejected_before_anything(web, box, db, bad):
    r = start_pw(web, password=bad)
    assert r.status_code == 422 and r.json() == {"error": "weak_password"}
    assert count(db, EmailChallenge) == 0 and box.sent == []


def test_start_without_code_does_not_change_password(web, box, db):
    register(web, box)
    hash_before = db.scalar(select(AppUser.password_hash))
    attacker = new_client()
    age(db, 61)
    assert attacker.post("/auth/email/start", json={"email": "anna@mail.ru", "consent": True,
                                                    "password": "attacker-pass-1"}, headers=H).status_code == 200
    db.expire_all()
    assert db.scalar(select(AppUser.password_hash)) == hash_before
    assert login(new_client(), password="attacker-pass-1").status_code == 401
    assert login(new_client()).status_code == 200


def test_same_401_for_unknown_no_password_and_wrong(web, box, db, monkeypatch):
    calls = []
    real = pw.Argon2id.verify_phc_encoded
    monkeypatch.setattr(pw.Argon2id, "verify_phc_encoded", staticmethod(lambda p, h: calls.append(1) or real(p, h)))
    register(web, box, "has@mail.ru")
    age(db, 61)
    start(web, "nopass@mail.ru")
    verify(web, box.code("nopass@mail.ru"))  # аккаунт без пароля
    answers = [login(new_client(), e, p) for e, p in (
        ("has@mail.ru", "wrong-password"), ("nopass@mail.ru", "whatever-pass"), ("ghost@mail.ru", "whatever-pass"),
        ("not an email", "whatever-pass"))]
    assert {(r.status_code, r.text) for r in answers} == {(401, '{"error":"bad_credentials"}')}
    assert len(calls) == 4  # хеш проверяется всегда, в том числе фиктивный: время не выдает аккаунт
    assert count(db, PasswordFailure) == 4


def test_login_needs_consent_and_toggle(web, box, db, monkeypatch):
    register(web, box)
    assert login(new_client(), consent=False).json() == {"error": "consent_required"}
    monkeypatch.setenv("ECHO_EMAIL_LOGIN", "off")
    assert login(new_client()).status_code == 404


def test_disabled_user_cannot_login_by_password(web, box, db):
    register(web, box)
    db.execute(update(AppUser).values(disabled_at=pw.now()))
    db.commit()
    assert login(new_client(), password="wrong-pass-1").status_code == 401
    assert login(new_client()).json() == {"error": "disabled"}


def test_pair_limit_blocks_guessing_but_not_owner_from_other_ip(web, box, db):
    register(web, box)
    for _ in range(10):
        assert login(new_client(), password="guess-guess").status_code == 401
    r = login(new_client())  # даже верный пароль с этого IP после 10 неудач
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0
    assert pw.login(db, "anna@mail.ru", PASS, "203.0.113.7") is not None  # человек с другого IP входит


def test_daily_cap_per_address_and_ip_limit(web, box, db):
    register(web, box)
    for i in range(50):
        assert pw.login(db, "anna@mail.ru", "guess-%d" % i, "10.1.%d.1" % i) is None
    with pytest.raises(ea.RateLimited):
        pw.login(db, "anna@mail.ru", PASS, "10.9.9.9")
    for i in range(50):
        pw.login(db, "u%d@mail.ru" % i, "guess-guess", "10.2.2.2")
    with pytest.raises(ea.RateLimited):
        pw.login(db, "fresh@mail.ru", "guess-guess", "10.2.2.2")


def test_success_clears_only_own_pair_failures(web, box, db):
    register(web, box)
    pw.login(db, "anna@mail.ru", "bad-bad-bad", "testclient")
    pw.login(db, "anna@mail.ru", "bad-bad-bad", "6.6.6.6")
    assert login(new_client()).status_code == 200
    assert [r.ip_hash for r in db.scalars(select(PasswordFailure))] == [ea.ip_hash("6.6.6.6")]


def test_reset_by_code_changes_password_and_kills_other_sessions(web, box, db):
    register(web, box)
    phone = new_client()
    assert login(phone).status_code == 200
    assert count(db, UserSession) == 2
    resetter = new_client()
    age(db, 61)
    assert start_pw(resetter, password="Brand new pass").status_code == 200
    r = verify(resetter, box.code())
    assert r.json() == {"ok": True, "password_set": True}
    assert web.get("/api/me").status_code == 401 and phone.get("/api/me").status_code == 401
    assert resetter.get("/api/me").status_code == 200 and count(db, UserSession) == 1
    assert login(new_client()).status_code == 401
    assert login(new_client(), password="Brand new pass").status_code == 200


def test_code_login_without_password_keeps_password_and_sessions(web, box, db):
    register(web, box)
    hash_before = db.scalar(select(AppUser.password_hash))
    other = new_client()
    age(db, 61)
    start(other)
    assert verify(other, box.code()).json() == {"ok": True, "password_set": False}
    db.expire_all()
    assert db.scalar(select(AppUser.password_hash)) == hash_before and count(db, UserSession) == 2


def change(client, new, current=None):
    body = {"new_password": new}
    if current is not None:
        body["current_password"] = current
    return client.post("/api/account/password", json=body, headers=H)


def test_change_password_needs_current_and_kills_other_sessions(web, box, db):
    register(web, box)
    phone = new_client()
    login(phone)
    assert change(web, "Another pass 1").json() == {"error": "bad_current_password"}
    assert change(web, "Another pass 1", "wrong-current").json() == {"error": "bad_current_password"}
    assert count(db, PasswordFailure) == 2
    assert change(web, "short", PASS).json() == {"error": "weak_password"}
    assert change(web, "Another pass 1", PASS).json() == {"ok": True}
    assert web.get("/api/me").status_code == 200 and phone.get("/api/me").status_code == 401
    assert login(new_client(), password="Another pass 1").status_code == 200
    assert login(new_client()).status_code == 401


def test_change_current_password_is_rate_limited(web, box, db):
    register(web, box)
    for _ in range(10):
        change(web, "Another pass 1", "wrong-current")
    assert change(web, "Another pass 1", PASS).status_code == 429


def test_first_password_needs_fresh_login(web, box, db):
    start(web)
    verify(web, box.code())  # вошел по коду, пароля нет
    assert change(web, "First pass 123").json() == {"ok": True}
    db.execute(update(AppUser).values(password_hash=None))
    db.execute(update(UserSession).values(created_at=UserSession.created_at - timedelta(minutes=11)))
    db.commit()
    assert change(web, "First pass 456").json() == {"error": "reauth_required"}


def test_yandex_user_without_email_cannot_set_password(web, box, db):
    sign_in(web)
    assert change(web, "First pass 123").json() == {"error": "email_required"}
    me = web.get("/api/me").json()["user"]
    assert me["has_password"] is False and me["email"] is None


def test_password_endpoints_need_session_and_origin(web, box, db):
    assert change(web, "First pass 123").status_code == 401
    assert web.post("/auth/password/login", json={"email": "a@mail.ru", "password": "x" * 9,
                                                  "consent": True}).status_code == 403


def test_no_argon2_work_after_rate_limit(web, box, db, monkeypatch):
    start_pw(web)
    calls = []
    monkeypatch.setattr(pw, "hash_password", lambda p: calls.append(1) or "$argon2id$x")
    r = start_pw(web)  # тот же адрес и IP раньше минуты: 429 без хеширования
    assert r.status_code == 429 and calls == []


def test_huge_password_is_rejected_without_hashing(web, box, db):
    register(web, box)
    assert login(new_client(), password="x" * 100_000).status_code == 422
    assert start_pw(new_client(), "big@mail.ru", "x" * 100_000).status_code == 422


def test_reset_clears_failures_of_the_address(web, box, db):
    register(web, box)
    for _ in range(10):
        login(new_client(), password="forgotten-1")
    assert login(new_client()).status_code == 429
    resetter = new_client()
    age(db, 16 * 60)
    db.execute(update(PasswordFailure).values(created_at=pw.now()))  # неудачи свежие, коды старые
    db.commit()
    start_pw(resetter, password="Brand new pass")
    verify(resetter, box.code())
    assert count(db, PasswordFailure) == 0
    assert login(new_client(), password="Brand new pass").status_code == 200


def test_merge_keeps_password_of_confirmed_email(web, box, db, gw):
    register(web, box, "anna@mail.ru")  # пустой аккаунт с паролем
    yandex = new_client()
    sign_in(yandex)
    age(db, 61)
    yandex.post("/api/account/email/start", json={"email": "anna@mail.ru"}, headers=H)
    r = yandex.post("/api/account/email/verify", json={"code": box.code("anna@mail.ru")}, headers=H)
    assert r.json() == {"ok": True, "merged": True}
    assert count(db, AppUser) == 1
    assert login(new_client()).status_code == 200  # пароль ушел вместе с подтвержденной почтой
    assert new_client().get("/api/me").status_code == 401
