"""Вход по паролю, способы входа и сеансы (Issue #889).

Инварианты: пароль добровольный и только после подтвержденной почты; в базе только зашифрованная строка argon2id;
вход по паролю не создает аккаунт; ответ одинаков для адреса без аккаунта, без пароля и с неверным паролем; первый
пароль только в свежей сессии, смена свежей сессией или текущим паролем; после смены пароля и отвязки прочие сеансы
закрыты; отвязать можно, только если остается другой способ; super_admin пароля не имеет.
"""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, count, sign_in
from sqlalchemy import select, text, update

from echo_api import crypto, passwords
from echo_api.database import session_factory
from echo_api.email_routes import get_mailer
from echo_api.main import app
from echo_api.models import AppUser, EmailChallenge, PasswordAttempt, PlatformAuditLog, UserPassword, UserSession

H = {"Origin": ORIGIN}
PW = "длинный пароль 2026"
UA_CHROME = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 "
             "Safari/537.36")


class Mailbox:
    def __init__(self):
        self.sent = []

    def __call__(self, to, subject, body, html=None):
        self.sent.append((to, subject, body))

    def code(self, to):
        for addr, _, body in reversed(self.sent):
            for mark in ("Echo AI: ", "подтверждения: "):
                if addr == to and mark in body:
                    return body.split(mark, 1)[1][:6]
        raise AssertionError("письма нет")

    def subjects(self, to):
        return [subject for addr, subject, _ in self.sent if addr == to]


@pytest.fixture
def box(web, monkeypatch):
    monkeypatch.setenv("ECHO_EMAIL_LOGIN", "on")
    monkeypatch.setenv("POSTBOX_KEY_ID", "id")
    monkeypatch.setenv("POSTBOX_KEY_SECRET", "secret")
    monkeypatch.setenv("POSTBOX_FROM", "noreply@echo-ai.tech")
    b = Mailbox()
    app.dependency_overrides[get_mailer] = lambda: b
    return b


def client():
    return TestClient(app, follow_redirects=False)


def code_login(c, box, email="anna@mail.ru"):
    with session_factory()() as s:  # повторный код с того же адреса не раньше чем через минуту: сдвигаем прежние
        s.execute(update(EmailChallenge).values(created_at=EmailChallenge.created_at - timedelta(seconds=61)))
        s.commit()
    r = c.post("/auth/email/start", json={"email": email, "consent": True}, headers=H)
    assert r.status_code == 200, r.text
    r = c.post("/auth/email/verify", json={"code": box.code(email), "offer": True}, headers=H)
    assert r.status_code == 200, r.text
    return r


def pw_login(c, email="anna@mail.ru", password=PW, consent=True, headers=None):
    return c.post("/auth/email/password", json={"email": email, "password": password, "consent": consent},
                  headers={**H, **(headers or {})})


def set_pw(c, password=PW, current=None):
    body = {"password": password}
    if current is not None:
        body["current_password"] = current
    return c.post("/api/account/password", json=body, headers=H)


def stale(db, minutes=11):
    """Сессии старше окна свежести (10 минут)."""
    db.execute(update(UserSession).values(created_at=UserSession.created_at - timedelta(minutes=minutes)))
    db.commit()


def user_by(db, email):
    return db.scalar(select(AppUser).where(AppUser.email == email))


def with_password(web, box, db, email="anna@mail.ru"):
    code_login(web, box, email)
    assert set_pw(web).status_code == 200
    return user_by(db, email)


# --- включение ------------------------------------------------------------------------------------------------------

def test_methods_report_password(web, box, monkeypatch):
    assert web.get("/auth/methods").json() == {"yandex": True, "email": True, "password": True}
    monkeypatch.delenv("TOKEN_ENC_KEY")  # хеш нечем закрыть: пароль выключен, вход по коду работает
    assert web.get("/auth/methods").json() == {"yandex": True, "email": True, "password": False}
    assert pw_login(web).status_code == 404 and pw_login(web).json() == {"error": "password_login_disabled"}


def test_password_off_without_email_login(web, db):
    assert web.get("/auth/methods").json()["password"] is False
    assert pw_login(web).json() == {"error": "password_login_disabled"}


# --- регистрация и предложение пароля --------------------------------------------------------------------------------

def test_code_login_reports_created_and_offer(web, box, db):
    r = code_login(web, box)
    assert r.json() == {"ok": True, "created": True, "password_offer": True}
    assert set_pw(web).status_code == 200
    c = client()
    r = code_login(c, box)
    assert r.json() == {"ok": True, "created": False, "password_offer": False}


def test_password_is_voluntary_and_never_creates_account(web, box, db):
    assert pw_login(web, "new@mail.ru").json() == {"error": "bad_credentials"}
    assert count(db, AppUser) == 0
    code_login(web, box, "new@mail.ru")
    assert count(db, UserPassword) == 0  # без явного шага пароля нет


# --- хранение --------------------------------------------------------------------------------------------------------

def test_password_stored_only_as_encrypted_argon2id(web, box, db):
    user = with_password(web, box, db)
    row = db.get(UserPassword, user.id)
    assert PW.encode() not in row.hash_enc and b"argon2" not in row.hash_enc
    phc = crypto.decrypt(row.hash_enc, user.id, "password", "hash")
    assert phc.startswith("$argon2id$v=19$m=19456,t=2,p=1$")
    with pytest.raises(crypto.CryptoError):  # строку нельзя переложить в чужую запись: AAD с id человека
        crypto.decrypt(row.hash_enc, "00000000-0000-0000-0000-000000000000", "password", "hash")


def test_old_parameters_are_rehashed_on_login(web, box, db, monkeypatch):
    monkeypatch.setattr(passwords, "ARGON", {"memory_cost": 8192, "iterations": 1, "lanes": 1})
    user = with_password(web, box, db)
    monkeypatch.setattr(passwords, "ARGON", {"memory_cost": 19456, "iterations": 2, "lanes": 1})
    db.expire_all()
    assert "m=8192" in crypto.decrypt(db.get(UserPassword, user.id).hash_enc, user.id, "password", "hash")
    assert pw_login(client()).status_code == 200
    db.expire_all()
    assert "m=19456,t=2" in crypto.decrypt(db.get(UserPassword, user.id).hash_enc, user.id, "password", "hash")


def test_rewrap_after_key_change(web, box, db, monkeypatch):
    user = with_password(web, box, db)
    monkeypatch.setenv("TOKEN_ENC_KEY_PREV", "A" * 43)
    monkeypatch.setenv("TOKEN_ENC_KEY", "B" * 43)
    assert pw_login(client()).status_code == 200  # прежний ключ читается, строка перешифрована при входе
    db.expire_all()
    assert not crypto.needs_rewrap(db.get(UserPassword, user.id).hash_enc, user.id, "password", "hash")
    assert passwords.rewrap_all(db) == (0, 0)


# --- вход ------------------------------------------------------------------------------------------------------------

def test_password_login_sets_session_and_trust(web, box, db):
    with_password(web, box, db)
    c = client()
    r = pw_login(c, " Anna@Mail.RU ", headers={"User-Agent": UA_CHROME})
    assert r.status_code == 200 and r.json() == {"ok": True}
    cookies = r.headers.get_list("set-cookie")
    assert any(x.startswith("echo_session=") for x in cookies)
    assert any(x.startswith("echo_email_trust=") and "Path=/auth/email" in x for x in cookies)
    assert c.get("/api/me").status_code == 200
    sess = db.scalars(select(UserSession).order_by(UserSession.created_at.desc())).first()
    assert (sess.method, sess.device) == ("password", "Chrome, Windows")
    assert len(box.sent) == 2  # код входа и письмо «пароль задан»; вход по паролю писем не шлет


def test_same_answer_for_unknown_no_password_and_wrong(web, box, db):
    code_login(web, box, "nopass@mail.ru")
    with_password(client(), box, db, "anna@mail.ru")
    answers = [pw_login(client(), e, p) for e, p in (
        ("ghost@mail.ru", PW), ("nopass@mail.ru", PW), ("anna@mail.ru", PW + "x"))]
    assert {(r.status_code, r.text) for r in answers} == {(400, '{"error":"bad_credentials"}')}
    assert all("set-cookie" not in r.headers for r in answers)


def test_login_needs_origin_consent_and_valid_address(web, box, db):
    with_password(web, box, db)
    c = client()
    assert c.post("/auth/email/password", json={"email": "anna@mail.ru", "password": PW, "consent": True}
                  ).status_code == 403
    assert pw_login(c, consent=False).json() == {"error": "consent_required"}
    assert pw_login(c, "anna").status_code == 422
    r = c.post("/auth/email/password", json={"email": "anna@mail.ru", "password": 12345678901, "consent": True},
               headers=H)
    assert r.status_code == 422


def test_disabled_account_answers_only_after_right_password(web, box, db):
    with_password(web, box, db)
    db.execute(text("UPDATE app_user SET disabled_at = now()"))
    db.commit()
    assert pw_login(client(), password="неверный пароль 1").json() == {"error": "bad_credentials"}
    r = pw_login(client())
    assert r.status_code == 403 and r.json() == {"error": "disabled"}


def test_super_admin_has_no_password(web, box, db, monkeypatch, gw):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    db.execute(text("UPDATE app_user SET email = 'boss@mail.ru', email_verified_at = now()"))
    db.commit()
    assert set_pw(web).json() == {"error": "use_yandex"}
    methods = web.get("/api/account/login-methods").json()
    assert methods["available"]["password"] is False and methods["can_unlink"]["yandex"] is False
    assert web.post("/api/account/yandex/unlink", headers=H).json() == {"error": "use_yandex"}


# --- задать, сменить, удалить ----------------------------------------------------------------------------------------

def test_weak_passwords_rejected(web, box, db):
    code_login(web, box, "annabella@mail.ru")
    for pw, code in (("короткий", "password_short"), ("x" * 129, "password_long"), ("1234567890", "password_weak"),
                     ("aaaaaaaaaaaa", "password_weak"), ("Annabella2026!", "password_weak"),
                     ("абабабабабаб", "password_weak")):
        r = set_pw(web, pw)
        assert r.status_code == 422 and r.json()["error"] == code, pw
    assert count(db, UserPassword) == 0


def test_first_password_needs_fresh_session(web, box, db):
    code_login(web, box)
    stale(db)
    assert set_pw(web).json() == {"error": "reauth_required"}
    assert web.get("/api/account/login-methods").json()["fresh_until"] is None
    assert count(db, UserPassword) == 0


def test_email_required_for_password(web, box, db, gw):
    sign_in(web)  # только Яндекс ID
    assert set_pw(web).json() == {"error": "email_required"}


def test_change_with_current_password_or_fresh_session(web, box, db):
    user = with_password(web, box, db)
    stale(db)
    assert set_pw(web, "новый пароль 2027").json() == {"error": "reauth_required"}
    r = set_pw(web, "новый пароль 2027", current="неверный пароль 1")
    assert r.status_code == 400 and r.json() == {"error": "bad_password"}
    assert count(db, PasswordAttempt) == 1  # неверный текущий пароль идет в пределы перебора
    r = set_pw(web, "новый пароль 2027", current=PW)
    assert r.status_code == 200
    assert pw_login(client()).json() == {"error": "bad_credentials"}
    assert pw_login(client(), password="новый пароль 2027").status_code == 200
    actions = db.scalars(select(PlatformAuditLog.action).where(PlatformAuditLog.actor_user_id == user.id)).all()
    assert "account.password_set" in actions and "account.password_changed" in actions


def test_change_ends_other_sessions_and_notifies(web, box, db):
    with_password(web, box, db)
    other = client()
    assert pw_login(other).status_code == 200
    third = client()
    assert pw_login(third).status_code == 200
    r = set_pw(web, "новый пароль 2027", current=PW)
    assert r.json() == {"ok": True, "sessions_ended": 2}
    assert other.get("/api/me").status_code == 401 and third.get("/api/me").status_code == 401
    assert web.get("/api/me").status_code == 200
    assert box.subjects("anna@mail.ru")[-2:] == ["Для входа в Echo AI задан пароль",
                                                 "Пароль для входа в Echo AI изменен"]
    assert all(PW not in b and "новый пароль 2027" not in b for _, _, b in box.sent)


def test_remove_password(web, box, db):
    with_password(web, box, db)
    stale(db)
    assert web.post("/api/account/password/remove", json={}, headers=H).json() == {"error": "reauth_required"}
    r = web.post("/api/account/password/remove", json={"current_password": PW}, headers=H)
    assert r.status_code == 200
    assert count(db, UserPassword) == 0
    assert pw_login(client()).json() == {"error": "bad_credentials"}
    assert web.post("/api/account/password/remove", json={}, headers=H).json() == {"error": "no_password"}
    assert box.subjects("anna@mail.ru")[-1] == "Пароль для входа в Echo AI удален"


def test_reset_by_code_login(web, box, db):
    """Забыли пароль: вход по коду дает свежую сессию, в ней новый пароль задается без старого."""
    with_password(web, box, db)
    c = client()
    for _ in range(3):
        pw_login(c, password="не помню пароль")
    db.execute(update(UserSession).values(created_at=UserSession.created_at - timedelta(minutes=30)))
    db.commit()
    r = code_login(c, box)
    assert r.json()["created"] is False and r.json()["password_offer"] is False
    assert set_pw(c, "новый пароль 2027").status_code == 200
    assert count(db, PasswordAttempt) == 0  # новый пароль стирает неверные попытки адреса
    assert pw_login(client(), password="новый пароль 2027").status_code == 200


# --- способы входа ---------------------------------------------------------------------------------------------------

def test_login_methods_view(web, box, db):
    code_login(web, box)
    m = web.get("/api/account/login-methods").json()
    assert m["yandex"] == {"linked": False, "login": None}
    assert m["email"] == {"address": "anna@mail.ru"}
    assert m["password"] == {"set": False, "set_at": None}
    assert m["available"] == {"email": True, "password": True}
    assert m["fresh_until"] is not None
    assert m["can_unlink"] == {"yandex": False, "email": False}


def test_unlink_needs_other_method_and_fresh_session(web, box, db, gw):
    code_login(web, box)
    assert web.post("/api/account/email/unlink", headers=H).json() == {"error": "last_method"}
    assert web.post("/api/account/yandex/unlink", headers=H).json() == {"error": "not_linked"}
    stale(db)
    assert web.post("/api/account/email/unlink", headers=H).json() == {"error": "reauth_required"}
    assert count(db, AppUser) == 1 and user_by(db, "anna@mail.ru") is not None


def test_unlink_yandex_keeps_email_and_ends_sessions(web, box, db, gw):
    sign_in(web)
    db.execute(text("UPDATE app_user SET email = 'anna@mail.ru', email_verified_at = now()"))
    db.commit()
    other = client()
    code_login(other, box)
    assert web.get("/api/account/login-methods").json()["can_unlink"] == {"yandex": True, "email": True}
    r = web.post("/api/account/yandex/unlink", headers=H)
    assert r.json() == {"ok": True, "sessions_ended": 1}
    user = user_by(db, "anna@mail.ru")
    db.refresh(user)
    assert user.yandex_uid is None and user.yandex_login is None
    assert other.get("/api/me").status_code == 401
    assert box.subjects("anna@mail.ru")[-1] == "Способ входа в Echo AI отвязан"
    r = sign_in(client())  # тот же Яндекс ID теперь новый человек (регистрация открыта в тестах)
    assert r.status_code == 302
    assert count(db, AppUser) == 2


def test_unlink_email_removes_password(web, box, db, gw):
    sign_in(web)
    db.execute(text("UPDATE app_user SET email = 'anna@mail.ru', email_verified_at = now()"))
    db.commit()
    assert set_pw(web).status_code == 200
    r = web.post("/api/account/email/unlink", headers=H)
    assert r.status_code == 200
    assert count(db, UserPassword) == 0
    db.expire_all()
    assert db.scalar(select(AppUser.email)) is None
    assert pw_login(client()).json() == {"error": "bad_credentials"}
    assert box.subjects("anna@mail.ru")[-1] == "Почта отвязана от входа в Echo AI"


# --- сеансы ----------------------------------------------------------------------------------------------------------

def test_sessions_list_and_end_one(web, box, db):
    with_password(web, box, db)
    other = client()
    assert pw_login(other, headers={"User-Agent": UA_CHROME}).status_code == 200
    items = web.get("/api/account/sessions").json()["sessions"]
    assert [x["current"] for x in items] == [True, False]
    assert items[0]["method"] == "email" and items[1]["method"] == "password"
    assert items[1]["device"] == "Chrome, Windows"
    assert set(items[0]) == {"id", "current", "method", "device", "created_at", "last_seen_at"}
    assert web.post("/api/account/sessions/%s/end" % items[0]["id"], headers=H).json() == {"error": "current_session"}
    assert web.post("/api/account/sessions/not-a-uuid/end", headers=H).status_code == 404
    r = web.post("/api/account/sessions/%s/end" % items[1]["id"], headers=H)
    assert r.json() == {"ok": True}
    assert other.get("/api/me").status_code == 401
    assert len(web.get("/api/account/sessions").json()["sessions"]) == 1


def test_cannot_see_or_end_foreign_sessions(web, box, db):
    code_login(web, box, "anna@mail.ru")
    foreign = client()
    code_login(foreign, box, "boris@mail.ru")
    theirs = foreign.get("/api/account/sessions").json()["sessions"]
    mine = web.get("/api/account/sessions").json()["sessions"]
    assert len(theirs) == len(mine) == 1 and theirs[0]["id"] != mine[0]["id"]
    r = web.post("/api/account/sessions/%s/end" % theirs[0]["id"], headers=H)
    assert r.status_code == 404
    assert foreign.get("/api/me").status_code == 200


def test_account_routes_need_login(web, box):
    for method, path in (("GET", "/api/account/login-methods"), ("GET", "/api/account/sessions"),
                         ("POST", "/api/account/password"), ("POST", "/api/account/password/remove"),
                         ("POST", "/api/account/yandex/unlink"), ("POST", "/api/account/email/unlink")):
        r = web.request(method, path, json={"password": PW} if "password" in path else None, headers=H)
        assert r.status_code == 401, path


# --- слияние ---------------------------------------------------------------------------------------------------------

def test_password_of_dropped_account_is_not_carried(web, box, db, gw):
    """Пустой аккаунт с почтой и паролем удаляется при привязке этой почты к аккаунту с Яндекс ID: пароль уходит с ним
    и не переносится (иначе владелец старой сессии получил бы вход в аккаунт с данными)."""
    other = client()
    with_password(other, box, db, "anna@mail.ru")
    sign_in(web)
    db.execute(update(EmailChallenge).values(created_at=EmailChallenge.created_at - timedelta(seconds=61)))
    db.commit()
    r = web.post("/api/account/email/start", json={"email": "anna@mail.ru"}, headers=H)
    assert r.status_code == 200
    r = web.post("/api/account/email/verify", json={"code": box.code("anna@mail.ru")}, headers=H)
    assert r.json() == {"ok": True, "merged": True}
    assert count(db, AppUser) == 1 and count(db, UserPassword) == 0
    assert pw_login(client()).json() == {"error": "bad_credentials"}
