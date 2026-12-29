"""Вход и регистрация по коду из письма, привязка почты и Яндекс ID, слияние дублей (решение 50).

Инварианты: код и cookie потока в базе только хешами; код одноразовый, 15 минут, 5 попыток, в том же браузере;
ответ на запрос кода не выдает, есть ли аккаунт; лимиты по адресу и IP; привязка только после подтверждения;
слияние удаляет только пустой обычный аккаунт; super_admin и аккаунты с данными не удаляются никогда.
"""
import threading
import time
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, count, sign_in, state_of
from sqlalchemy import delete, select, update

from echo_api import auth_service as svc
from echo_api import email_auth as ea
from echo_api import mail
from echo_api import yandex_oauth as y
from echo_api.config import OFFER_CONSENT_VERSION
from echo_api.config import get_settings as settings
from echo_api.database import session_factory
from echo_api.email_routes import get_mailer
from echo_api.main import app
from echo_api.models import (
    AccessGrant,
    AppUser,
    AuditLog,
    Brief,
    Client,
    Connection,
    Consent,
    EmailChallenge,
    Membership,
    PlatformAuditLog,
    Site,
    SupportSession,
    UserSession,
    now,
)

H = {"Origin": ORIGIN}


class Mailbox:
    def __init__(self):
        self.sent = []
        self.fail = None

    def __call__(self, to, subject, text, html=None):
        if self.fail:
            raise self.fail
        self.sent.append((to, subject, text))

    def code(self, to=None):
        for addr, _, text in reversed(self.sent):
            if to is None or addr == to:
                mark = "Echo AI: " if "Echo AI: " in text else "подтверждения: "
                return text.split(mark, 1)[1][:6]
        raise AssertionError("письма нет")


@pytest.fixture
def box(web, monkeypatch):
    monkeypatch.setenv("ECHO_EMAIL_LOGIN", "on")
    monkeypatch.setenv("POSTBOX_KEY_ID", "id")
    monkeypatch.setenv("POSTBOX_KEY_SECRET", "secret")
    monkeypatch.setenv("POSTBOX_FROM", "noreply@echo-ai.tech")
    b = Mailbox()
    app.dependency_overrides[get_mailer] = lambda: b
    return b


def start(web, email="anna@mail.ru", consent=True):
    return web.post("/auth/email/start", json={"email": email, "consent": consent}, headers=H)


def verify(web, code, offer=True):
    return web.post("/auth/email/verify", json={"code": code, "offer": offer}, headers=H)


def email_login(web, box, email="anna@mail.ru"):
    assert start(web, email).status_code == 200
    r = verify(web, box.code(email))
    assert r.status_code == 200, r.text
    return r


def age(db, seconds):
    """Сдвинуть все коды в прошлое (вместо ожидания)."""
    db.execute(update(EmailChallenge).values(created_at=EmailChallenge.created_at - timedelta(seconds=seconds)))
    db.commit()


# --- переключатель ---------------------------------------------------------------------------------------------

def test_email_login_is_off_by_default_and_needs_postbox(web, monkeypatch):
    assert web.get("/auth/methods").json() == {"yandex": True, "email": False, "password": False}
    assert start(web).status_code == 404 and start(web).json() == {"error": "email_login_disabled"}
    monkeypatch.setenv("ECHO_EMAIL_LOGIN", "on")  # без ключей Postbox письмо не уйдет: форму не показываем
    monkeypatch.delenv("POSTBOX_KEY_ID", raising=False)
    assert web.get("/auth/methods").json()["email"] is False
    assert verify(web, "123456").status_code == 404


def test_methods_on(web, box, monkeypatch):
    assert web.get("/auth/methods").json() == {"yandex": True, "email": True, "password": True}
    monkeypatch.delenv("ECHO_EMAIL_LOGIN")  # по умолчанию включено, если настроен Postbox
    assert web.get("/auth/methods").json()["email"] is True
    monkeypatch.setenv("ECHO_EMAIL_LOGIN", "off")
    assert web.get("/auth/methods").json()["email"] is False and start(web).status_code == 404


# --- запрос кода ------------------------------------------------------------------------------------------------

def test_start_needs_origin_consent_and_valid_address(web, box, db):
    assert web.post("/auth/email/start", json={"email": "a@mail.ru", "consent": True}).status_code == 403
    assert start(web, consent=False).json() == {"error": "consent_required"}
    for bad in ("", "anna", "a@b", "a b@mail.ru", "a@mail.ru\nBcc: x@y.ru", "x" * 250 + "@mail.ru"):
        assert start(web, bad).status_code == 422, bad
    r = web.post("/auth/email/start", json={"email": 5, "consent": True}, headers=H)
    assert r.status_code == 422
    assert count(db, EmailChallenge) == 0 and box.sent == []


def test_same_answer_for_new_and_existing_address(web, box, db):
    email_login(web, box, "old@mail.ru")
    web.cookies.clear()
    age(db, 61)
    a, b = start(web, "old@mail.ru"), start(web, "new@mail.ru")
    assert a.status_code == b.status_code == 200
    assert a.json() == b.json() == {"sent": True, "resend_after": 60, "expires_in": 900}
    assert ("echo_email_flow" in a.headers["set-cookie"]) and ("echo_email_flow" in b.headers["set-cookie"])


def test_code_and_flow_are_stored_only_as_hashes(web, box, db):
    r = start(web, "Anna@Mail.RU ")
    flow = r.cookies.get("echo_email_flow") or web.cookies.get("echo_email_flow")
    code = box.code()
    assert box.sent[0][0] == "anna@mail.ru" and code in box.sent[0][1]
    row = db.scalar(select(EmailChallenge))
    assert row.email == "anna@mail.ru" and row.attempts == 0 and row.used_at is None
    raw = repr([getattr(row, c.key) for c in EmailChallenge.__table__.columns])
    assert code.encode() not in row.code_hash and flow.encode() not in row.flow_hash
    assert code not in raw and flow not in raw
    assert row.expires_at - row.created_at == timedelta(minutes=15)
    assert "HttpOnly" in r.headers["set-cookie"] and "Path=/auth/email" in r.headers["set-cookie"]


def test_closed_signup_sends_nothing_to_unknown_but_same_answer(web, box, db, monkeypatch):
    monkeypatch.setenv("ECHO_SIGNUP", "closed")
    r = start(web, "stranger@mail.ru")
    assert r.status_code == 200 and r.json()["sent"] is True
    assert box.sent == []  # письмо чужому адресу при закрытой регистрации не уходит
    assert count(db, EmailChallenge) == 1  # лимиты считаются и для него


def test_allowlist_accepts_listed_email(web, box, db, monkeypatch):
    monkeypatch.setenv("ECHO_SIGNUP", "allowlist")
    monkeypatch.setenv("ECHO_SIGNUP_ALLOWLIST", "ivan, Boss@Mail.ru")
    email_login(web, box, "boss@mail.ru")
    assert db.scalar(select(AppUser.email)) == "boss@mail.ru"
    web.cookies.clear()
    start(web, "other@mail.ru")
    assert [s[0] for s in box.sent] == ["boss@mail.ru"]


def test_mail_failure_does_not_break_answer_or_leak_address(web, box, caplog):
    from echo_api.mail import MailError

    box.fail = MailError("Postbox недоступен")
    r = start(web, "anna@mail.ru")
    assert r.status_code == 200
    assert "anna@mail.ru" not in caplog.text


# --- лимиты -----------------------------------------------------------------------------------------------------

def test_resend_only_after_a_minute(web, box, db):
    assert start(web).status_code == 200
    r = start(web)
    assert r.status_code == 429 and r.json()["error"] == "rate_limited"
    assert 1 <= int(r.headers["Retry-After"]) <= 61 and r.json()["retry_after"] == int(r.headers["Retry-After"])
    assert len(box.sent) == 1


def test_per_address_limits(web, box, db):
    for _ in range(3):
        assert start(web).status_code == 200
        age(db, 61)
    r = start(web)
    assert r.status_code == 429  # 3 кода за 15 минут
    age(db, 15 * 60)
    for _ in range(4):
        assert start(web).status_code == 200
        age(db, 16 * 60)
    for _ in range(3):
        start(web)
        age(db, 16 * 60)
    assert start(web).status_code == 429  # 10 кодов за сутки


def test_per_ip_limit(web, box, db):
    for i in range(20):
        assert start(web, "u%d@mail.ru" % i).status_code == 200
    r = start(web, "u99@mail.ru")
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 60


def test_old_rows_are_purged(web, box, db):
    start(web, "a@mail.ru")
    age(db, 2 * 86400)
    start(web, "b@mail.ru")
    assert [r.email for r in db.scalars(select(EmailChallenge))] == ["b@mail.ru"]


# --- проверка кода ----------------------------------------------------------------------------------------------

def test_first_email_login_creates_account_client_and_consents(web, box, db):
    r = email_login(web, box)
    assert "echo_session" in r.headers["set-cookie"]
    user = db.scalar(select(AppUser))
    assert (user.email, user.yandex_uid, user.yandex_login, user.platform_role) == (
        "anna@mail.ru", None, None, "client")
    assert user.email_verified_at is not None and user.display_name == "anna"
    m = db.scalar(select(Membership))
    assert m.user_id == user.id and m.role == "owner"
    assert {c.kind for c in db.scalars(select(Consent))} == {"pd", "offer"}
    me = web.get("/api/me").json()
    assert me["user"]["email"] == "anna@mail.ru" and me["user"]["yandex_linked"] is False
    assert me["user"]["yandex_login"] is None and me["connections"] == []
    web.cookies.clear()
    age(db, 61)
    email_login(web, box)  # второй вход тем же адресом: тот же аккаунт
    assert count(db, AppUser) == 1 and count(db, Client) == 1


def test_new_client_needs_offer_and_keeps_the_code(web, box, db):
    db.add(AppUser(email="other@mail.ru", display_name="Другой"))  # чужой аккаунт на ответ не влияет
    db.commit()
    start(web)
    code = box.code()
    assert verify(web, "000000" if code != "000000" else "111111", offer=False).json()["error"] == "bad_code"
    r = verify(web, code, offer=False)  # верный код: говорим про оферту, аккаунта нет, код еще действует
    assert (r.status_code, r.json()) == (400, {"error": "offer_required"}) and "echo_session" not in str(r.headers)
    assert count(db, AppUser) == 1 and count(db, Client) == 0 and count(db, Consent) == 0
    assert verify(web, code).json()["created"] is True
    assert {(c.kind, c.version) for c in db.scalars(select(Consent))} == {
        ("pd", settings().consent_version), ("offer", OFFER_CONSENT_VERSION)}


def test_offer_question_does_not_spend_attempts(web, box, db):
    start(web)
    code = box.code()
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(ea.MAX_ATTEMPTS - 1):
        assert verify(web, wrong).json()["error"] == "bad_code"
    assert verify(web, code, offer=False).json() == {"error": "offer_required"}
    assert db.scalar(select(EmailChallenge.attempts)) == ea.MAX_ATTEMPTS - 1
    assert verify(web, code).status_code == 200


def test_offer_question_survives_address_limit(web, box, db):
    """Чужие неверные коды исчерпали потолок адреса: верный ввод проходит, ответ об оферте этого не отнимает."""
    for i in range(4):
        s = ea.start(db, "login", "anna@mail.ru", "10.9.0.%d" % i, consent_version=settings().consent_version)
        for _ in range(ea.MAX_ATTEMPTS):
            with pytest.raises(ea.CodeError):
                ea.verify(db, "login", s.flow, "нет")
        age(db, 61)
    start(web)
    code = box.code()
    assert verify(web, code, offer=False).json() == {"error": "offer_required"}
    assert verify(web, code).status_code == 200


def test_existing_client_logs_in_without_offer(web, box, db):
    email_login(web, box)
    db.execute(delete(Consent).where(Consent.kind == "offer"))
    db.commit()
    web.cookies.clear()
    age(db, 61)
    start(web)
    r = verify(web, box.code(), offer=False)
    assert r.status_code == 200 and r.json()["created"] is False
    assert [c.kind for c in db.scalars(select(Consent))] == ["pd"]  # чего человек не отмечал, того не пишем


def test_invited_admin_logs_in_without_offer(web, box, db):
    db.add(AccessGrant(kind="admin_invite", identity="email:anna@mail.ru", expires_at=now() + timedelta(days=1)))
    db.commit()
    start(web)
    assert verify(web, box.code(), offer=False).status_code == 200
    assert db.scalar(select(AppUser.platform_role)) == "admin"
    assert [c.kind for c in db.scalars(select(Consent))] == ["pd"]


def test_wrong_code_spends_attempts_then_code_is_dead(web, box, db):
    start(web)
    good = box.code()
    bad = "000000" if good != "000000" else "111111"
    for left in (4, 3, 2, 1):
        r = verify(web, bad)
        assert r.status_code == 400 and r.json() == {"error": "bad_code", "attempts_left": left}
    assert verify(web, bad).json() == {"error": "code_expired"}
    assert verify(web, good).json() == {"error": "code_expired"}  # верный код после 5 попыток не принимается
    assert count(db, UserSession) == 0


@pytest.mark.parametrize("junk", ["12345", "1234567", "abcdef", "١٢٣٤٥٦", " 12345", ""])
def test_malformed_code_is_a_failed_attempt(web, box, db, junk):
    start(web)
    assert verify(web, junk).json()["error"] == "bad_code"
    assert db.scalar(select(EmailChallenge.attempts)) == 1


def test_code_is_single_use(web, box, db):
    start(web)
    code, flow = box.code(), web.cookies.get("echo_email_flow")
    assert verify(web, code).status_code == 200
    again = TestClient(app, follow_redirects=False)  # повтор с тем же cookie потока и кодом (перехват, второй клик)
    again.cookies.set("echo_email_flow", flow)
    assert again.post("/auth/email/verify", json={"code": code}, headers=H).json() == {"error": "code_expired"}
    assert count(db, UserSession) == 1


def test_code_bound_to_browser(web, box, db, gw):
    start(web)
    code = box.code()
    other = TestClient(app, follow_redirects=False)
    assert other.post("/auth/email/verify", json={"code": code}, headers=H).json() == {"error": "code_expired"}
    assert count(db, UserSession) == 0


def test_code_expires_after_15_minutes(web, box, db):
    start(web)
    db.execute(update(EmailChallenge).values(expires_at=EmailChallenge.created_at))
    db.commit()
    assert verify(web, box.code()).json() == {"error": "code_expired"}


def test_foreign_request_does_not_kill_code_or_lock_out_person(web, box, db, monkeypatch):
    """Злоумышленник с другого IP запрашивает коды на адрес человека: код человека жив, его лимит не тронут."""
    start(web)
    mine = box.code()
    for _ in range(10):
        ea.start(db, "login", "anna@mail.ru", "6.6.6.6", consent_version="2026-12-08")
        age(db, 16 * 60)
    db.execute(update(EmailChallenge).where(EmailChallenge.ip_hash == ea.ip_hash("testclient"))
               .values(created_at=svc.now(), expires_at=svc.now() + timedelta(minutes=15)))
    db.commit()
    assert verify(web, mine).status_code == 200
    with pytest.raises(ea.RateLimited):  # у злоумышленника исчерпан лимит пары (адрес, его IP)
        ea.start(db, "login", "anna@mail.ru", "6.6.6.6")
    age(db, 61)
    assert start(web).status_code == 200  # а человек код получает


def test_daily_cap_per_address_across_ips(web, box, db):
    for i in range(30):
        ea.start(db, "login", "anna@mail.ru", "10.0.0.%d" % i)
    with pytest.raises(ea.RateLimited):
        ea.start(db, "login", "anna@mail.ru", "10.0.1.1")
    ea.start(db, "login", "other@mail.ru", "10.0.1.1")


def test_email_login_off_without_state_key(web, box, monkeypatch):
    monkeypatch.delenv("OAUTH_STATE_KEY")
    assert web.get("/auth/methods").json()["email"] is False
    assert start(web).status_code == 404


def test_consent_version_change_kills_code(web, box, db, monkeypatch):
    start(web)
    monkeypatch.setenv("ECHO_CONSENT_VERSION", "2027-01-01")
    assert verify(web, box.code()).json() == {"error": "code_expired"}


def test_closed_signup_rejects_unknown_even_with_code(web, box, db, monkeypatch):
    start(web, "late@mail.ru")
    code = box.code()
    monkeypatch.setenv("ECHO_SIGNUP", "closed")
    r = verify(web, code, offer=False)  # об оферте не спрашиваем: регистрации все равно нет
    assert r.status_code == 403 and r.json() == {"error": "signup_closed"}
    assert count(db, AppUser) == 0


def test_disabled_user_gets_no_mail_and_no_session(web, box, db):
    email_login(web, box)
    db.execute(update(AppUser).values(disabled_at=svc.now()))
    db.commit()
    web.cookies.clear()
    box.sent.clear()
    age(db, 61)
    assert start(web).status_code == 200 and box.sent == []
    # код создан (ответ одинаковый), письма нет; даже с подтвержденным адресом вход закрыт
    with pytest.raises(svc.AuthError, match="disabled"):
        svc.sign_in_email(db, "anna@mail.ru", settings())


def test_parallel_verify_gives_one_session(web, box, db):
    start(web)
    flow = web.cookies.get("echo_email_flow")
    code = box.code()
    results, barrier = [], threading.Barrier(4)

    def run():
        with session_factory()() as s:
            barrier.wait()
            try:
                results.append(ea.verify(s, "login", flow, code).id)
            except ea.CodeError as e:
                results.append(e.code)

    threads = [threading.Thread(target=run) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(1 for r in results if r != "code_expired") == 1, results


def test_email_login_never_grants_super_admin(web, box, db, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "anna")
    email_login(web, box, "anna@mail.ru")
    assert db.scalar(select(AppUser.platform_role)) == "client"
    assert db.scalar(select(Client.slug)) != "echo-ai"


# --- привязка почты к аккаунту ---------------------------------------------------------------------------------

def link_email(web, email):
    return web.post("/api/account/email/start", json={"email": email}, headers=H)


def link_verify(web, code):
    return web.post("/api/account/email/verify", json={"code": code}, headers=H)


def test_yandex_user_adds_email_only_after_code(web, box, db):
    sign_in(web)
    assert link_email(web, "Ivan@Mail.ru").status_code == 200
    user = db.scalar(select(AppUser))
    assert user.email is None  # до кода адрес в аккаунт не попадает
    assert "подтверждения" in box.sent[0][2]
    r = link_verify(web, box.code())
    assert r.json() == {"ok": True, "merged": False}
    db.refresh(user)
    assert user.email == "ivan@mail.ru" and user.yandex_uid == "1001"
    assert link_email(web, "ivan@mail.ru").json() == {"error": "same_email"}
    web.cookies.clear()
    age(db, 61)
    email_login(web, box, "ivan@mail.ru")  # теперь входит и по почте в тот же аккаунт
    assert count(db, AppUser) == 1 and web.get("/api/me").json()["user"]["yandex_login"] == "ivan"


def test_link_needs_session_and_code_of_this_user(web, box, db):
    assert link_email(web, "x@mail.ru").status_code == 401
    sign_in(web)
    link_email(web, "x@mail.ru")
    code = box.code()
    flow = web.cookies.get("echo_email_link")
    # другой человек с этим cookie потока (чужая сессия) код не применит
    other = TestClient(app, follow_redirects=False)
    email_login(other, box, "eve@mail.ru")
    other.cookies.set("echo_email_link", flow)
    r = other.post("/api/account/email/verify", json={"code": code}, headers=H)
    assert r.json() == {"error": "code_expired"}
    # код входа не годится для привязки и наоборот
    assert db.scalar(select(AppUser.email).where(AppUser.yandex_uid == "1001")) is None


def test_link_email_of_empty_duplicate_merges_and_keeps_consents(web, box, db):
    dup = TestClient(app, follow_redirects=False)
    email_login(dup, box, "ivan@mail.ru")  # случайно создал пустой аккаунт по почте
    dup_id = db.scalar(select(AppUser.id).where(AppUser.email == "ivan@mail.ru"))
    sign_in(web)
    db.add(Site(client_id=db.scalar(select(Membership.client_id).where(Membership.user_id != dup_id)),
                url="https://ivan.ru", engine="other"))
    db.commit()
    age(db, 61)
    link_email(web, "ivan@mail.ru")
    assert link_verify(web, box.code("ivan@mail.ru")).json() == {"ok": True, "merged": True}
    users = db.scalars(select(AppUser)).all()
    assert len(users) == 1 and users[0].email == "ivan@mail.ru" and users[0].yandex_uid == "1001"
    assert count(db, Client) == 1 and db.get(AppUser, dup_id) is None
    assert dup.get("/api/me").status_code == 401  # сессии удаленного дубля закрыты
    assert web.get("/api/me").status_code == 200


def test_link_email_of_account_with_data_needs_support(web, box, db):
    other = TestClient(app, follow_redirects=False)
    email_login(other, box, "ivan@mail.ru")
    other_client = db.scalar(select(Membership.client_id))
    db.add(Brief(client_id=other_client, data={"company": "X"}))
    db.commit()
    sign_in(web)
    db.add(Site(client_id=db.scalar(select(Membership.client_id).where(Membership.client_id != other_client)),
                url="https://ivan.ru", engine="other"))
    db.commit()
    age(db, 61)
    link_email(web, "ivan@mail.ru")
    r = link_verify(web, box.code("ivan@mail.ru"))
    assert r.status_code == 409 and r.json() == {"error": "merge_needs_support"}
    assert count(db, AppUser) == 2 and count(db, Client) == 2
    assert db.scalar(select(AppUser.email).where(AppUser.yandex_uid == "1001")) is None


# --- привязка Яндекс ID -----------------------------------------------------------------------------------------

def link_yandex(web, code="code-link"):
    r = web.post("/api/account/yandex/link", headers=H)
    assert r.status_code == 200, r.text
    q = parse_qs(urlparse(r.json()["url"]).query)
    assert q["scope"] == ["login:info"]  # привязка входа не просит Метрику и Вебмастер
    return web.get("/auth/yandex/callback", params={"code": code, "state": q["state"][0]})


def back(r):
    u = urlparse(r.headers["location"])
    return u.path, {k: v[0] for k, v in parse_qs(u.query).items()}


def test_email_user_links_yandex_then_yandex_login_enters_same_account(web, box, db, gw):
    email_login(web, box)
    r = link_yandex(web)
    assert back(r) == ("/settings", {"linked": "yandex"})
    user = db.scalar(select(AppUser))
    db.refresh(user)
    assert (user.yandex_uid, user.yandex_login, user.email) == ("1001", "ivan", "anna@mail.ru")
    assert count(db, Connection) == 0  # токены с правом только на вход не хранятся
    assert web.post("/api/account/yandex/link", headers=H).json() == {"error": "already_linked"}
    web.cookies.clear()
    sign_in(web)
    assert count(db, AppUser) == 1 and web.get("/api/me").json()["user"]["email"] == "anna@mail.ru"


def linked_log(db):
    db.expire_all()
    return [(x.action, x.object_id, x.detail or {}) for x in
            db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action.like("account.%linked"))
                       .order_by(PlatformAuditLog.id))]


def test_new_login_method_leaves_record_and_letter(web, box, db, gw):
    """Новый вход в аккаунт виден: одна запись без адреса и логина, письмо на почту аккаунта, сеансы не закрыты."""
    email_login(web, box)
    uid = str(db.scalar(select(AppUser.id)))
    before, sessions = len(box.sent), count(db, UserSession)
    link_yandex(web)
    assert linked_log(db) == [("account.yandex_linked", uid, {})]
    assert [(to, subject) for to, subject, _ in box.sent[before:]] == [
        ("anna@mail.ru", "Добавлен вход в Echo AI через Яндекс ID")]
    assert "ivan" not in box.sent[-1][2] and count(db, UserSession) == sessions


def test_failed_letter_and_disabled_mail_do_not_break_linking(web, box, db, gw, monkeypatch):
    email_login(web, box)
    box.fail = mail.MailError("нет связи")
    assert back(link_yandex(web)) == ("/settings", {"linked": "yandex"})
    assert db.scalar(select(AppUser.yandex_uid)) == "1001"
    db.execute(update(AppUser).values(yandex_uid=None, yandex_login=None))
    db.commit()
    box.fail = None
    sent = len(box.sent)
    monkeypatch.setenv("ECHO_EMAIL_LOGIN", "off")
    assert back(link_yandex(web)) == ("/settings", {"linked": "yandex"})
    assert len(box.sent) == sent and len(linked_log(db)) == 2


def test_refused_link_leaves_no_record_and_no_letter(web, box, db, gw):
    email_login(web, box)
    q = parse_qs(urlparse(web.post("/api/account/yandex/link", headers=H).json()["url"]).query)
    sent = len(box.sent)
    r = web.get("/auth/yandex/callback", params={"error": "access_denied", "state": q["state"][0]})
    assert back(r)[1] == {"link_error": "denied"} and linked_log(db) == [] and len(box.sent) == sent


def test_same_method_confirmed_twice_is_recorded_once(web, box, db, gw):
    """Две вкладки подтвердили один и тот же способ: второй раз ничего не добавилось."""
    email_login(web, box)
    user = db.scalar(select(AppUser))
    before = len(box.sent)
    link_yandex(web)
    again = svc.link_identity(db, user, yandex=y.YandexUser("1001", "ivan", "Иван"))
    assert (again.merged, again.added) == (False, False)
    assert len(linked_log(db)) == 1 and len(box.sent) == before + 1


def test_added_and_replaced_email_are_recorded_without_address(web, box, db, gw):
    sign_in(web)
    uid = str(db.scalar(select(AppUser.id)))
    for address in ("ivan@mail.ru", "new@mail.ru"):
        assert link_email(web, address).status_code == 200
        assert link_verify(web, box.code(address)).json() == {"ok": True, "merged": False}
    assert linked_log(db) == [("account.email_linked", uid, {}), ("account.email_linked", uid, {"replaced": True})]
    assert box.sent[-1][:2] == ("ivan@mail.ru", "Почта для входа в Echo AI изменена")


@pytest.mark.parametrize("kind", ["yandex", "email"])
def test_parallel_confirmations_are_recorded_once(web, box, db, gw, kind):
    """Два подтверждения одного способа разом: второе ждет первое и видит, что способ уже есть."""
    from concurrent.futures import ThreadPoolExecutor

    from test_service_default import waiting_for_lock

    uid = people(db, 1)[0]
    if kind == "yandex":
        db.execute(update(AppUser).values(yandex_uid=None, yandex_login=None, email="anna@mail.ru"))
        db.commit()
    method = {"yandex": y.YandexUser("1001", "ivan", "Иван")} if kind == "yandex" else {"email": "new@mail.ru"}

    def link():
        with session_factory()() as own:
            return svc.link_identity(own, own.get(AppUser, uid), **method).added

    with session_factory()() as holder, ThreadPoolExecutor(2) as pool:
        holder.execute(select(AppUser.id).where(AppUser.id == uid).with_for_update())
        jobs = [pool.submit(link), pool.submit(link)]
        waited = waiting_for_lock(db)
        time.sleep(0.3)  # второй запрос тоже успевает найти, что способ пока ничей
        holder.commit()
        assert waited and sorted(job.result(20) for job in jobs) == [False, True]
    assert [(action, detail) for action, _, detail in linked_log(db)] == [("account.%s_linked" % kind, {})]


def test_merge_that_replaces_email_is_recorded(web, box, db):
    email_login(TestClient(app, follow_redirects=False, client=("10.27.0.1", 1)), box, "dup@mail.ru")
    age(db, 61)
    email_login(web, box)
    assert link_email(web, "dup@mail.ru").status_code == 200
    assert link_verify(web, box.code("dup@mail.ru")).json() == {"ok": True, "merged": True}
    assert [(action, detail) for action, _, detail in linked_log(db)] == [
        ("account.email_linked", {"merged": True, "replaced": True})]


@pytest.mark.parametrize("stays", ["current", "other"])
def test_merge_records_method_only_where_it_was_added(web, box, db, gw, stays):
    """Остался текущий аккаунт: у него новый вход, запись и письмо. Остался другой: способ у него уже был."""
    dup = TestClient(app, follow_redirects=False)
    sign_in(dup)
    if stays == "other":
        db.add(Site(client_id=db.scalar(select(Membership.client_id)), url="https://d.ru", engine="other"))
        db.execute(update(AppUser).values(email="ivan@mail.ru"))  # и письмо слать есть куда, но не о чем
        db.commit()
    email_login(web, box)
    mine = str(db.scalar(select(AppUser.id).where(AppUser.email == "anna@mail.ru")))
    before = len(box.sent)
    assert back(link_yandex(web))[1] == {"linked": "yandex", "merged": "1"}
    if stays == "current":
        assert linked_log(db) == [("account.yandex_linked", mine, {"merged": True})]
        assert [to for to, _, _ in box.sent[before:]] == ["anna@mail.ru"]
    else:
        assert linked_log(db) == [] and len(box.sent) == before


def test_link_yandex_absorbs_empty_yandex_duplicate(web, box, db, gw):
    dup = TestClient(app, follow_redirects=False)
    sign_in(dup)  # пустой аккаунт через Яндекс, с подключением Метрики от входа
    assert count(db, Connection) == 1
    email_login(web, box)
    db.add(Site(client_id=db.scalar(select(Membership.client_id).join(AppUser, AppUser.id == Membership.user_id)
                                    .where(AppUser.email == "anna@mail.ru")), url="https://a.ru", engine="other"))
    db.commit()
    r = link_yandex(web)
    assert back(r) == ("/settings", {"linked": "yandex", "merged": "1"})
    users = db.scalars(select(AppUser)).all()
    assert len(users) == 1 and users[0].email == "anna@mail.ru" and users[0].yandex_uid == "1001"
    assert count(db, Client) == 1 and count(db, Connection) == 0
    assert dup.get("/api/me").status_code == 401


def test_empty_current_account_moves_into_account_with_data_without_its_email(web, box, db, gw):
    yandex_web = TestClient(app, follow_redirects=False)
    sign_in(yandex_web)
    yc = db.scalar(select(Membership.client_id))
    db.add(Site(client_id=yc, url="https://ivan.ru", engine="other"))
    db.commit()
    email_login(web, box, "ivan@mail.ru")  # пустой дубль по почте
    r = link_yandex(web)
    assert back(r) == ("/settings", {"linked": "yandex", "merged": "1"})
    assert "echo_session" in r.headers["set-cookie"]  # сессия переведена в оставшийся аккаунт
    users = db.scalars(select(AppUser)).all()
    assert len(users) == 1 and users[0].yandex_uid == "1001"
    assert users[0].email is None  # почта старой сессии не переносится (добавляется заново кодом)
    me = web.get("/api/me").json()
    assert me["client"]["id"] == str(yc)
    assert {c.kind for c in db.scalars(select(Consent))} == {"pd", "offer"}


def test_link_yandex_both_with_data_or_super_admin_needs_support(web, box, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    boss = TestClient(app, follow_redirects=False)
    sign_in(boss)  # владелец: super_admin, клиент Echo AI с сайтом
    assert db.scalar(select(AppUser.platform_role)) == "super_admin"
    email_login(web, box)
    db.add(Brief(client_id=db.scalar(select(Membership.client_id).join(AppUser, AppUser.id == Membership.user_id)
                                     .where(AppUser.email == "anna@mail.ru")), data={"company": "A"}))
    db.commit()
    r = link_yandex(web)
    assert back(r) == ("/settings", {"link_error": "merge_needs_support"})
    assert count(db, AppUser) == 2
    assert db.scalar(select(AppUser.platform_role).where(AppUser.yandex_uid == "1001")) == "super_admin"


def test_empty_account_does_not_merge_into_admin(web, box, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    boss = TestClient(app, follow_redirects=False)
    sign_in(boss)
    email_login(web, box)  # пустой аккаунт по почте привязывает Яндекс ID владельца
    r = link_yandex(web)
    assert back(r)[1] == {"link_error": "merge_needs_support"}
    assert count(db, AppUser) == 2 and "echo_session" not in r.headers.get("set-cookie", "")


def test_super_admin_is_never_dropped_even_if_empty(web, box, db, gw, monkeypatch):
    sign_in(web)
    db.execute(update(AppUser).values(platform_role="super_admin"))
    db.execute(Site.__table__.delete())
    db.commit()
    other = TestClient(app, follow_redirects=False)
    email_login(other, box, "x@mail.ru")
    db.add(Brief(client_id=db.scalar(select(Membership.client_id).join(AppUser, AppUser.id == Membership.user_id)
                                     .where(AppUser.email == "x@mail.ru")), data={"company": "A"}))
    db.commit()
    r = link_yandex(other)
    assert back(r)[1] == {"link_error": "merge_needs_support"}
    assert count(db, AppUser) == 2


def test_link_state_is_bound_to_session(web, box, db, gw):
    email_login(web, box)
    url = web.post("/api/account/yandex/link", headers=H).json()["url"]
    state = state_of(url)
    attacker = TestClient(app, follow_redirects=False)
    email_login(attacker, box, "eve@mail.ru")
    r = attacker.get("/auth/yandex/callback", params={"code": "c", "state": state})
    assert back(r)[1] == {"link_error": "oauth_failed"}
    nobody = TestClient(app, follow_redirects=False)
    assert back(nobody.get("/auth/yandex/callback", params={"code": "c", "state": state}))[1] == {
        "link_error": "session_expired"}
    assert db.scalar(select(AppUser.yandex_uid).where(AppUser.email == "anna@mail.ru")) is None


def test_link_denied_and_yandex_error(web, box, db, gw):
    email_login(web, box)
    r = web.post("/api/account/yandex/link", headers=H)
    state = state_of(r.json()["url"])
    assert back(web.get("/auth/yandex/callback", params={"error": "access_denied", "state": state}))[1] == {
        "link_error": "denied"}
    gw.fail = y.OAuthError("сбой")
    assert back(link_yandex(web))[1] == {"link_error": "oauth_failed"}


def test_yandex_login_does_not_guess_email_account(web, box, db, gw):
    """Без привязки вход через Яндекс создает отдельный аккаунт: совпадение по почте не угадывается."""
    email_login(web, box, "ivan@yandex.ru")
    web.cookies.clear()
    sign_in(web)
    assert count(db, AppUser) == 2


# --- общий допуск регистрации (решение 52, echo_api/access.py) -------------------------------------------------

def test_signup_grant_and_admin_invite_by_email(web, box, db, monkeypatch):
    from echo_api.models import AccessGrant

    monkeypatch.setenv("ECHO_SIGNUP", "allowlist")
    db.add_all([AccessGrant(kind="signup", identity="email:shop@mail.ru"),
                AccessGrant(kind="admin_invite", identity="email:boss@mail.ru",
                            expires_at=svc.now() + timedelta(days=7))])
    db.commit()
    email_login(web, box, "shop@mail.ru")
    assert db.scalar(select(AccessGrant.used_at).where(AccessGrant.kind == "signup")) is not None
    other = TestClient(app, follow_redirects=False)
    email_login(other, box, "boss@mail.ru")  # приглашение в админы допускает регистрацию и дает роль
    assert db.scalar(select(AppUser.platform_role).where(AppUser.email == "boss@mail.ru")) == "admin"
    third = TestClient(app, follow_redirects=False)
    start(third, "nobody@mail.ru")
    assert box.sent[-1][0] != "nobody@mail.ru"  # не в списке: письма нет


def test_owner_yandex_mailbox_registers_even_when_closed_but_gets_no_super_admin(web, box, db, monkeypatch):
    monkeypatch.setenv("ECHO_SIGNUP", "closed")
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan.petrov")
    email_login(web, box, "ivan-petrov@yandex.ru")
    assert db.scalar(select(AppUser.platform_role)) == "client"  # роль только входом через Яндекс ID


# --- правки по проверке 1 PR 148 --------------------------------------------------------------------------------

def test_super_admin_with_linked_email_cannot_log_in_by_email(web, box, db, monkeypatch):
    """B1: почта владельца привязана, но код из письма в аккаунт super_admin не пускает (только Яндекс ID)."""
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    assert db.scalar(select(AppUser.platform_role)) == "super_admin"
    tab = {**H, "X-Echo-Project": web.get("/api/me").json()["client"]["id"]}  # админ пишет с проектом вкладки (#623)
    assert web.post("/api/account/email/start", json={"email": "boss@mail.ru"}, headers=tab).status_code == 200
    # для уведомлений почту привязать можно
    assert web.post("/api/account/email/verify", json={"code": box.code()}, headers=tab).json() == {"ok": True,
                                                                                                "merged": False}
    box.sent.clear()
    age(db, 61)
    thief = TestClient(app, follow_redirects=False)
    assert start(thief, "boss@mail.ru").json()["sent"] is True  # ответ тот же
    assert box.sent == []  # письмо с кодом в аккаунт super_admin не уходит
    started = ea.start(db, "login", "boss@mail.ru", "7.7.7.7", consent_version=settings().consent_version)
    thief.cookies.set("echo_email_flow", started.flow, path="/auth/email")
    r = verify(thief, started.code)  # даже с верным кодом (перехват) входа нет
    assert r.status_code == 403 and r.json() == {"error": "use_yandex"}
    assert "echo_session" not in r.headers.get("set-cookie", "")
    assert count(db, UserSession) == 1


def test_admin_with_email_still_logs_in_by_email(web, box, db):
    email_login(web, box, "adm@mail.ru")
    db.execute(update(AppUser).values(platform_role="admin"))
    db.commit()
    web.cookies.clear()
    age(db, 61)
    email_login(web, box, "adm@mail.ru")  # решение 52: админа приглашают по почте, вход по почте ему нужен


def test_new_code_keeps_previous_code_alive(web, box, db):
    """B2, как записано в решении 50: новый код не гасит прежние (чужой запрос не ломает код человека)."""
    start(web)
    first = box.code()
    other = TestClient(app, follow_redirects=False)
    age(db, 61)
    assert start(other).status_code == 200
    assert verify(web, first).status_code == 200


def wrong(s):
    return "000000" if s.code != "000000" else "111111"


def test_failed_attempts_per_address_capped_at_20_a_day_across_codes_and_ips(web, box, db):
    """B2: после 20 неверных попыток на адрес за сутки (вход и привязка вместе) код дальше не проверяется; первая
    попытка свежего кода идет без потолка, поэтому бюджет подбора не больше 20 + 30 кодов = 50 в сутки."""
    cv = settings().consent_version
    fails = 0
    for i in range(4):
        s = ea.start(db, "login", "anna@mail.ru", "10.9.0.%d" % i, consent_version=cv)
        for _ in range(ea.MAX_ATTEMPTS):
            with pytest.raises(ea.CodeError):
                ea.verify(db, "login", s.flow, wrong(s))
            fails += 1
    assert fails == ea.EMAIL_FAILS_PER_DAY == 20
    s = ea.start(db, "login", "anna@mail.ru", "10.9.1.1", consent_version=cv)
    with pytest.raises(ea.CodeError):
        ea.verify(db, "login", s.flow, wrong(s))  # первая попытка нового кода проверяется
    with pytest.raises(ea.RateLimited) as e:
        ea.verify(db, "login", s.flow, s.code)  # вторая уже нет, даже верная
    assert 86000 < e.value.retry_after <= 86401  # честное время: когда первые неверные попытки выйдут из суток
    fresh = ea.start(db, "login", "anna@mail.ru", "10.9.1.2", consent_version=cv)
    assert ea.verify(db, "login", fresh.flow, fresh.code).email == "anna@mail.ru"  # свежий код человека работает
    other = ea.start(db, "login", "boris@mail.ru", "10.9.1.1", consent_version=cv)
    assert ea.verify(db, "login", other.flow, other.code).email == "boris@mail.ru"  # другой адрес не задет
    db.execute(update(EmailChallenge).values(created_at=EmailChallenge.created_at - timedelta(hours=23, minutes=59)))
    db.commit()
    s = ea.start(db, "login", "anna@mail.ru", "10.9.2.1", consent_version=cv)
    with pytest.raises(ea.CodeError):
        ea.verify(db, "login", s.flow, wrong(s))
    with pytest.raises(ea.RateLimited) as e:
        ea.verify(db, "login", s.flow, wrong(s))
    assert e.value.retry_after <= 61


def test_guess_budget_is_at_most_50_a_day_and_counts_link_codes_too(web, box, db):
    cv = settings().consent_version
    email_login(web, box, "eve@mail.ru")  # у злоумышленника свой аккаунт для привязки
    eve = db.scalar(select(AppUser.id).where(AppUser.email == "eve@mail.ru"))
    guesses = 0
    for i in range(40):
        try:
            purpose = "link" if i % 2 else "login"
            s = ea.start(db, purpose, "anna@mail.ru", "10.6.%d.1" % i, consent_version=cv,
                         user_id=eve if purpose == "link" else None)
        except ea.RateLimited:
            continue
        for _ in range(ea.MAX_ATTEMPTS):
            try:
                ea.verify(db, purpose, s.flow, wrong(s), user_id=eve if purpose == "link" else None)
            except ea.CodeError:
                guesses += 1
            except ea.RateLimited:
                break
    assert guesses <= ea.EMAIL_FAILS_PER_DAY + ea.EMAIL_DAY_LIMIT[1] == 50
    assert guesses >= 40


def test_parallel_first_attempts_do_not_bypass_cap(web, box, db):
    cv = settings().consent_version
    for i in range(4):
        s = ea.start(db, "login", "anna@mail.ru", "10.5.0.%d" % i, consent_version=cv)
        for _ in range(ea.MAX_ATTEMPTS):
            with pytest.raises(ea.CodeError):
                ea.verify(db, "login", s.flow, wrong(s))
    s = ea.start(db, "login", "anna@mail.ru", "10.5.1.1", consent_version=cv)
    results = []

    def go():
        local = session_factory()()
        try:
            ea.verify(local, "login", s.flow, wrong(s))
        except (ea.CodeError, ea.RateLimited) as e:
            results.append(type(e).__name__)
        finally:
            local.close()

    threads = [threading.Thread(target=go) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == ["CodeError"] + ["RateLimited"] * 4, results


def test_trusted_browser_is_not_locked_out_by_attacker_with_many_ips(web, box, db):
    """Человек уже входил в этом браузере: злоумышленник с разных IP не отключает ему вход по почте."""
    r = email_login(web, box)
    assert "echo_email_trust" in r.headers["set-cookie"] and "Path=/auth/email" in r.headers["set-cookie"]
    cv = settings().consent_version
    for i in range(29):  # потолок кодов на адрес за сутки (30 вместе с кодом входа выше)
        s = ea.start(db, "login", "anna@mail.ru", "10.8.0.%d" % i, consent_version=cv)
        if i < 4:
            for _ in range(ea.MAX_ATTEMPTS):  # и потолок неверных попыток
                with pytest.raises(ea.CodeError):
                    ea.verify(db, "login", s.flow, wrong(s))
    stranger = TestClient(app, follow_redirects=False, client=("9.9.9.1", 5555))
    r = start(stranger)
    assert r.status_code == 429 and r.json()["retry_after"] > 3600  # без доверия адрес закрыт до конца суток
    forged = TestClient(app, follow_redirects=False, client=("9.9.9.2", 5555))
    forged.cookies.set("echo_email_trust", ea.trust_token("boris@mail.ru"), path="/auth/email")
    assert start(forged).status_code == 429  # доверие к другому адресу не подходит
    old = TestClient(app, follow_redirects=False, client=("9.9.9.3", 5555))
    issued = int(svc.now().timestamp()) - 181 * 86400
    old.cookies.set("echo_email_trust", ea.trust_token("anna@mail.ru", issued), path="/auth/email")
    assert start(old).status_code == 429  # просроченное доверие не подходит
    for junk in ("", "x", "1.2.3", "abc." + "0" * 64, "9" * 20 + ".00"):
        assert ea.trusted("anna@mail.ru", junk) is False
    web.cookies.delete("echo_session")
    age(db, 61)
    email_login(web, box)  # а в своем браузере человек входит


def test_ipv6_counts_by_64_network(web, box, db):
    assert ea.ip_hash("2001:db8:1:2::1") == ea.ip_hash("2001:db8:1:2:ffff::9")
    assert ea.ip_hash("2001:db8:1:3::1") != ea.ip_hash("2001:db8:1:2::1")
    assert ea.ip_hash("::ffff:10.0.0.1") == ea.ip_hash("10.0.0.1") != ea.ip_hash("10.0.0.2")
    for i in range(20):
        ea.start(db, "login", "u%d@mail.ru" % i, "2001:db8:1:2::%x" % (i + 1))
    with pytest.raises(ea.RateLimited):
        ea.start(db, "login", "u99@mail.ru", "2001:db8:1:2::ff")


def test_service_wide_daily_cap_counts_only_mailed_codes(web, box, db, monkeypatch):
    monkeypatch.setattr(ea, "SERVICE_DAY_LIMIT", (timedelta(days=1), 5))
    monkeypatch.setenv("ECHO_SIGNUP", "closed")
    for i in range(10):  # чужие адреса при закрытой регистрации: письма нет, потолок службы не тратится
        assert start(TestClient(app, client=("10.7.2.%d" % i, 1)), "x%d@mail.ru" % i).status_code == 200
    assert box.sent == []
    for i in range(5):
        ea.start(db, "login", "s%d@mail.ru" % i, "10.7.0.%d" % i)
    with pytest.raises(ea.RateLimited):
        ea.start(db, "login", "s9@mail.ru", "10.7.1.1")
    r = start(TestClient(app, client=("10.7.3.1", 1)), "y@mail.ru")
    assert r.status_code == 429  # при достижении потолка ответ один для всех адресов


def _spoil(db, prefix, count, fails=1):
    """count кодов на разные адреса, у каждого fails неверных попыток."""
    cv = settings().consent_version
    for i in range(count):
        s = ea.start(db, "login", "%s%d@mail.ru" % (prefix, i), "10.%d.%d.%d" % (len(prefix), i // 250, i % 250),
                     consent_version=cv)
        for _ in range(fails):
            with pytest.raises(ea.CodeError):
                ea.verify(db, "login", s.flow, wrong(s))


def test_service_wide_cap_of_wrong_codes_leaves_one_attempt_per_code(web, box, db, monkeypatch, caplog):
    """Подбор по многим адресам сразу (Issue #638): дальше у каждого кода одна попытка,
    но вход не закрывается никому."""
    monkeypatch.setattr(ea, "SERVICE_FAILS_PER_DAY", 6)
    cv = settings().consent_version
    mine = ea.start(db, "login", "anna@mail.ru", "10.9.0.1", consent_version=cv)
    _spoil(db, "x", 2, fails=2)
    with pytest.raises(ea.CodeError) as e:
        ea.verify(db, "login", mine.flow, wrong(mine))  # пятая неверная на службу: предел еще не достигнут
    assert e.value.code == "bad_code"
    s = ea.start(db, "login", "boris@mail.ru", "10.9.0.2", consent_version=cv)
    with pytest.raises(ea.CodeError) as e:
        ea.verify(db, "login", s.flow, wrong(s))  # шестая: второй попытки уже не будет, и экран ее не обещает
    assert (e.value.code, e.value.attempts_left) == ("code_expired", 0)
    with pytest.raises(ea.CodeError) as e:
        ea.verify(db, "login", mine.flow, mine.code)  # вторая попытка кода не проверяется, даже верная
    assert e.value.code == "code_expired" and "Общий потолок" in caplog.text and "anna" not in caplog.text
    fresh = ea.start(db, "login", "anna@mail.ru", "10.9.0.3", consent_version=cv)
    assert ea.verify(db, "login", fresh.flow, fresh.code).email == "anna@mail.ru"  # свежий код с первого раза
    db.execute(update(EmailChallenge).values(created_at=EmailChallenge.created_at - timedelta(days=1, seconds=1)))
    db.commit()
    s = ea.start(db, "login", "anna@mail.ru", "10.9.0.4", consent_version=cv)
    with pytest.raises(ea.CodeError):
        ea.verify(db, "login", s.flow, wrong(s))
    assert ea.verify(db, "login", s.flow, s.code).email == "anna@mail.ru"  # старые попытки вышли из окна


def test_second_attempts_of_different_addresses_are_counted_one_by_one(web, box, db):
    """Параллельные попытки по разным адресам не проходят общий предел разом: счет идет под общей блокировкой."""
    from concurrent.futures import ThreadPoolExecutor

    from sqlalchemy import text
    from test_service_default import waiting_for_lock

    s = ea.start(db, "login", "anna@mail.ru", "10.9.0.1", consent_version=settings().consent_version)
    with pytest.raises(ea.CodeError):
        ea.verify(db, "login", s.flow, wrong(s))

    def second():
        with session_factory()() as own:
            return ea.verify(own, "login", s.flow, s.code).email

    with session_factory()() as holder, ThreadPoolExecutor(1) as pool:
        holder.execute(text("SELECT pg_advisory_xact_lock(hashtext('email_challenge_service'))"))
        got = pool.submit(second)
        waited = waiting_for_lock(db)
        holder.commit()
        assert waited and got.result(20) == "anna@mail.ru"


def test_service_wide_cap_ignores_unmailed_codes_and_trusted_browser(web, box, db, monkeypatch):
    monkeypatch.setattr(ea, "SERVICE_FAILS_PER_DAY", 3)
    cv = settings().consent_version
    _spoil(db, "x", 2, fails=2)
    db.execute(update(EmailChallenge).values(mailed=False))
    db.commit()
    s = ea.start(db, "login", "anna@mail.ru", "10.9.0.1", consent_version=cv)
    with pytest.raises(ea.CodeError):
        ea.verify(db, "login", s.flow, wrong(s))
    assert ea.verify(db, "login", s.flow, s.code).email == "anna@mail.ru"  # чужие адреса без письма предел не тратят
    db.execute(update(EmailChallenge).values(mailed=True))
    db.commit()
    s = ea.start(db, "login", "anna@mail.ru", "10.9.0.2", consent_version=cv)
    trust = ea.trust_token("anna@mail.ru")
    with pytest.raises(ea.CodeError) as e:
        ea.verify(db, "login", s.flow, wrong(s), trust=trust)
    assert e.value.code == "bad_code"
    assert ea.verify(db, "login", s.flow, s.code, trust=trust).email == "anna@mail.ru"  # свой браузер не упирается


def test_guess_budget_of_service_is_documented(web, box, db):
    assert ea.SERVICE_FAILS_PER_DAY + ea.SERVICE_DAY_LIMIT[1] == 400  # число из описания модуля и docs/CABINET.md
    assert ea.LINK_SERVICE_FAILS_PER_DAY + ea.LINK_SERVICE_DAY_LIMIT[1] == 100


def people(db, count):
    rows = [AppUser(yandex_uid="p%d" % i, yandex_login="p%d" % i, display_name="p") for i in range(count)]
    db.add_all(rows)
    db.commit()
    return [row.id for row in rows]


def test_link_codes_have_hour_and_day_limit_per_account(web, box, db):
    """Предел привязки считается по аккаунту, с какого бы адреса сети ни шли запросы."""
    sign_in(web)
    token = web.cookies["echo_session"]

    def ask(i):
        c = TestClient(app, client=("10.20.0.%d" % i, 1))
        c.cookies.set("echo_session", token)
        return link_email(c, "n%d@mail.ru" % i)

    assert [ask(i).status_code for i in range(5)] == [200] * 5
    r = ask(5)
    assert r.status_code == 429 and r.json()["error"] == "rate_limited" and 3500 < r.json()["retry_after"] <= 3601
    age(db, 3601)
    assert [ask(i).status_code for i in range(6, 11)] == [200] * 5
    age(db, 3601)
    r = ask(11)
    assert r.status_code == 429 and r.json()["retry_after"] > 3600  # десять за сутки
    assert len(box.sent) == 10
    neighbour = people(db, 1)[0]
    ea.start(db, "link", "other@mail.ru", "10.20.1.1", user_id=neighbour)  # чужой аккаунт предел не делит
    assert start(TestClient(app, client=("10.20.1.2", 1)), "boris@mail.ru").status_code == 200


def test_link_code_keeps_limits_of_address_and_network(web, box, db):
    """Предел аккаунта добавлен к прежним, а не вместо них."""
    uid = people(db, 1)[0]
    for _ in range(3):
        ea.start(db, "link", "anna@mail.ru", "10.24.0.1", user_id=uid)
        age(db, 61)
    with pytest.raises(ea.RateLimited) as e:
        ea.start(db, "link", "anna@mail.ru", "10.24.0.1", user_id=uid)
    assert e.value.retry_after <= 900


@pytest.mark.parametrize("stays", ["other", "current"])
def test_account_merge_keeps_link_code_counts(web, box, db, stays):
    """Человек один и тот же: после слияния его счет кодов прежний, а выданные раньше коды погашены."""
    main = TestClient(app, follow_redirects=False, client=("10.25.0.9", 1))
    email_login(main, box, "main@mail.ru")
    age(db, 61)
    if stays == "other":
        db.add(Site(client_id=db.scalar(select(Membership.client_id)), url="https://m.ru", engine="other"))
        db.commit()
    sign_in(web)
    mine = db.scalar(select(AppUser.id).where(AppUser.yandex_uid == "1001"))
    gone = mine if stays == "other" else db.scalar(select(AppUser.id).where(AppUser.id != mine))
    old = ea.start(db, "link", "old@mail.ru", "10.25.0.1", user_id=gone)
    for i in range(3):
        assert link_email(web if stays == "other" else main, "n%d@mail.ru" % i).status_code == 200
    assert link_email(web, "main@mail.ru").status_code == 200
    assert link_verify(web, box.code("main@mail.ru")).json() == {"ok": True, "merged": True}
    db.expire_all()
    left = db.scalar(select(AppUser.id))
    assert count(db, AppUser) == 1 and (left == mine) == (stays == "current")
    r = link_email(web, "more@mail.ru")
    assert r.status_code == 429 and r.json()["error"] == "rate_limited"
    with pytest.raises(ea.CodeError):
        ea.verify(db, "link", old.flow, old.code, user_id=left)


def test_code_request_waits_for_account_merge(web, box, db):
    """Запрос кода и слияние того же человека идут по очереди, без взаимной блокировки."""
    from concurrent.futures import ThreadPoolExecutor

    from test_service_default import waiting_for_lock

    uid, keep = people(db, 2)
    ea.start(db, "link", "old@mail.ru", "10.26.0.1", user_id=uid)
    age(db, 2 * 86400)

    def ask():
        with session_factory()() as own:
            return ea.start(own, "link", "new@mail.ru", "10.26.0.2", user_id=uid)

    with session_factory()() as holder, ThreadPoolExecutor(1) as pool:
        users = {u.id: u for u in holder.scalars(select(AppUser).where(AppUser.id.in_([uid, keep])).with_for_update())}
        got = pool.submit(ask)
        waited = waiting_for_lock(db)
        svc._move_code_counts(holder, users[uid], users[keep])
        holder.commit()
        assert waited and got.result(20).code


def test_parallel_link_requests_do_not_pass_account_limit(web, box, db):
    uid = people(db, 1)[0]
    results = []
    gate = threading.Barrier(12)

    def go(i):
        with session_factory()() as own:
            gate.wait()
            try:
                ea.start(own, "link", "r%d@mail.ru" % i, "10.21.0.%d" % i, user_id=uid)
                results.append("ok")
            except ea.RateLimited:
                results.append("limited")

    threads = [threading.Thread(target=go, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == ["limited"] * 7 + ["ok"] * 5


def test_link_and_login_letters_have_separate_service_limits(web, box, db, monkeypatch):
    monkeypatch.setattr(ea, "LINK_SERVICE_DAY_LIMIT", (timedelta(days=1), 3))
    monkeypatch.setattr(ea, "SERVICE_DAY_LIMIT", (timedelta(days=1), 2))
    ids = people(db, 5)
    for i in range(3):
        ea.start(db, "link", "s%d@mail.ru" % i, "10.22.0.%d" % i, user_id=ids[i])
    with pytest.raises(ea.RateLimited):
        ea.start(db, "link", "s3@mail.ru", "10.22.0.3", user_id=ids[3])
    for i in range(2):  # предел привязки выбран, а вход идет своим счетом
        assert start(TestClient(app, client=("10.22.1.%d" % i, 1)), "v%d@mail.ru" % i).status_code == 200
    assert start(TestClient(app, client=("10.22.1.9", 1)), "v9@mail.ru").status_code == 429
    age(db, 86401)
    for i in range(2):
        ea.start(db, "login", "w%d@mail.ru" % i, "10.22.2.%d" % i)
    ea.start(db, "link", "s4@mail.ru", "10.22.0.4", user_id=ids[4])  # и наоборот


def test_link_and_login_wrong_codes_have_separate_service_limits(web, box, db, monkeypatch):
    monkeypatch.setattr(ea, "LINK_SERVICE_FAILS_PER_DAY", 2)
    monkeypatch.setattr(ea, "SERVICE_FAILS_PER_DAY", 3)
    ids, cv = people(db, 3), settings().consent_version

    def fail(purpose, s, **kw):
        with pytest.raises(ea.CodeError) as e:
            ea.verify(db, purpose, s.flow, wrong(s), **kw)
        return e.value.code

    first = ea.start(db, "link", "a@mail.ru", "10.23.0.1", user_id=ids[0])
    assert fail("link", first, user_id=ids[0]) == "bad_code"
    assert fail("link", first, user_id=ids[0]) == "code_expired"  # предел привязки выбран: дальше одна попытка
    with pytest.raises(ea.CodeError):
        ea.verify(db, "link", first.flow, first.code, user_id=ids[0])
    login = ea.start(db, "login", "b@mail.ru", "10.23.0.2", consent_version=cv)
    assert fail("login", login) == "bad_code"  # неверные коды привязки вход не ограничивают
    assert ea.verify(db, "login", login.flow, login.code).email == "b@mail.ru"
    fresh = ea.start(db, "link", "c@mail.ru", "10.23.0.3", user_id=ids[1])
    assert ea.verify(db, "link", fresh.flow, fresh.code, user_id=ids[1]).email == "c@mail.ru"
    age(db, 86401)
    login = ea.start(db, "login", "d@mail.ru", "10.23.0.4", consent_version=cv)
    assert [fail("login", login) for _ in range(3)] == ["bad_code", "bad_code", "code_expired"]
    link = ea.start(db, "link", "e@mail.ru", "10.23.0.5", user_id=ids[2])
    assert fail("link", link, user_id=ids[2]) == "bad_code"  # и наоборот
    assert ea.verify(db, "link", link.flow, link.code, user_id=ids[2]).email == "e@mail.ru"


def test_ip_bucket_handles_scope_id_and_junk(web, box, db):
    assert ea.ip_hash("fe80::1%eth0") == ea.ip_hash("fe80::2")
    assert ea.ip_hash("not-an-ip") != ea.ip_hash("10.0.0.1")
    assert ea.ip_hash(None) == ea.ip_hash("-")


def stale(db):
    db.execute(update(UserSession).values(created_at=UserSession.created_at - timedelta(minutes=11)))
    db.commit()


def test_changing_login_methods_needs_fresh_login(web, box, db, gw):
    """Украденная старая сессия не меняет почту и не привязывает Яндекс ID: только первые 10 минут после входа."""
    email_login(web, box)
    stale(db)
    assert link_email(web, "new@mail.ru").json() == {"error": "reauth_required"}
    r = web.post("/api/account/yandex/link", headers=H)
    assert r.status_code == 403 and r.json() == {"error": "reauth_required"}
    assert db.scalar(select(AppUser.email)) == "anna@mail.ru" and all(m[0] != "new@mail.ru" for m in box.sent)


def test_code_requested_in_fresh_window_can_be_entered_after_it(web, box, db):
    """Свежесть проверяется при запросе кода: код, запрошенный на 9-й минуте, вводится и на 11-й."""
    email_login(web, box)
    age(db, 61)
    assert link_email(web, "new@mail.ru").status_code == 200
    stale(db)
    assert link_verify(web, box.code("new@mail.ru")).json() == {"ok": True, "merged": False}


def test_old_address_is_told_about_change(web, box, db):
    email_login(web, box)
    box.sent.clear()
    assert link_email(web, "new@mail.ru").status_code == 200
    assert link_verify(web, box.code("new@mail.ru")).json()["ok"] is True
    notices = [m for m in box.sent if m[0] == "anna@mail.ru"]
    assert len(notices) == 1 and "изменена" in notices[0][1] and "new@mail.ru" not in notices[0][2]
    assert db.scalar(select(AppUser.email)) == "new@mail.ru"


def test_account_with_linked_telegram_chat_is_not_dropped_on_merge(web, box, db):
    """Привязанный чат Telegram (решение 51) тоже данные клиента: такой аккаунт при слиянии не удаляется."""
    from echo_api.models import NotifyChat

    other = TestClient(app, follow_redirects=False)
    email_login(other, box, "ivan@mail.ru")
    other_client = db.scalar(select(Membership.client_id))
    db.add(NotifyChat(client_id=other_client, tg_chat_id=555, chat_type="private", status="active", kinds=[]))
    db.commit()
    sign_in(web)
    db.add(Site(client_id=db.scalar(select(Membership.client_id).where(Membership.client_id != other_client)),
                url="https://ivan.ru", engine="other"))
    db.commit()
    age(db, 61)
    link_email(web, "ivan@mail.ru")
    r = link_verify(web, box.code("ivan@mail.ru"))
    assert r.status_code == 409 and r.json() == {"error": "merge_needs_support"}
    assert count(db, Client) == 2


def _merge_with_other_client(web, box, db, prepare):
    other = TestClient(app, follow_redirects=False)
    email_login(other, box, "ivan@mail.ru")
    other_client = db.scalar(select(Membership.client_id))
    prepare(other_client)
    db.commit()
    sign_in(web)
    db.add(Site(client_id=db.scalar(select(Membership.client_id).where(Membership.client_id != other_client)),
                url="https://ivan.ru", engine="other"))
    db.commit()
    age(db, 61)
    link_email(web, "ivan@mail.ru")
    return link_verify(web, box.code("ivan@mail.ru"))


def test_card_opened_by_staff_does_not_block_merge(web, box, db):
    """Запись о просмотре карточки не данные клиента: пустой аккаунт сливается и после нее."""
    r = _merge_with_other_client(web, box, db, lambda cid: db.add(
        AuditLog(client_id=cid, actor_role="admin", action="support.view", object_id=str(cid), detail={"team": True})))
    assert r.status_code == 200 and count(db, AppUser) == 1


def test_help_request_does_not_block_merge(web, box, db):
    """Не смог подключиться, написал нам (Issue #560) и вошел другим способом: текст в почте, данных клиента тут нет."""
    r = _merge_with_other_client(web, box, db, lambda cid: db.add(
        AuditLog(client_id=cid, actor_role="client", action="help.sent", detail={"step": "yandex", "code": None})))
    assert r.status_code == 200 and count(db, AppUser) == 1


@pytest.mark.parametrize("answer", [True, False])
@pytest.mark.parametrize("current_is_empty", [True, False])
def test_answer_about_letters_does_not_block_merge(web, box, db, gw, monkeypatch, answer, current_is_empty):
    """Вопрос о письмах стоит первым и в пустом дубле (решение 1858): ответ на него не данные клиента.
    Ответ дубля в основной проект не переходит, там спросят отдельно."""
    monkeypatch.setenv("ECHO_REPORT_MAIL", "on")
    empty = web if current_is_empty else TestClient(app, follow_redirects=False)
    main = TestClient(app, follow_redirects=False) if current_is_empty else web
    sign_in(main)
    kept = db.scalar(select(Membership.client_id))
    db.add(Site(client_id=kept, url="https://ivan.ru", engine="other"))
    db.commit()
    email_login(empty, box, "ivan@mail.ru")
    r = empty.put("/api/notify/mail", json={"on": answer, "reports_on": answer}, headers=H)
    assert r.status_code == 200 and count(db, AuditLog) == 1
    if current_is_empty:
        assert back(link_yandex(web)) == ("/settings", {"linked": "yandex", "merged": "1"})
    else:
        age(db, 61)
        link_email(web, "ivan@mail.ru")
        assert link_verify(web, box.code("ivan@mail.ru")).json() == {"ok": True, "merged": True}
    db.expire_all()
    member = db.scalars(select(Membership)).one()
    assert member.client_id == kept and member.mail_notify is None and member.mail_reports is None
    assert count(db, AppUser) == 1


@pytest.mark.parametrize("trace", ["support", "actor", "super_actor", "granted", "client_log", None])
def test_former_staff_account_is_not_dropped_on_merge(web, box, db, trace):
    """Роль сняли, но журналы чужих клиентов ссылаются на человека (Issue #638, A6-08): удаление стерло бы след."""
    def prepare(cid):
        uid = db.scalar(select(Membership.user_id).where(Membership.client_id == cid))
        foreign = Client(name="Чужой клиент", slug="chuzhoj")
        db.add(foreign)
        db.flush()
        if trace == "support":
            db.add(SupportSession(admin_user_id=uid, client_id=foreign.id, token_hash=b"0" * 32, reason="проверка",
                                  expires_at=svc.now()))
        elif trace in ("actor", "super_actor"):
            role = "admin" if trace == "actor" else "super_admin"
            db.add(PlatformAuditLog(actor_user_id=uid, actor_role=role, action="client.archive"))
        elif trace == "granted":
            db.add(PlatformAuditLog(actor_role="system", action="admin.invite_used", object_id=str(uid)))
        elif trace == "client_log":
            db.add(AuditLog(client_id=foreign.id, actor_user_id=uid, actor_role="admin", action="support.view"))
        else:  # обычные записи о самом человеке слиянию не мешают
            db.add(PlatformAuditLog(actor_user_id=uid, actor_role="client", action="client.signup"))
            db.add(AuditLog(client_id=foreign.id, actor_user_id=uid, actor_role="client", action="x"))

    r = _merge_with_other_client(web, box, db, prepare)
    users = count(db, AppUser)
    if trace is None:
        assert r.status_code == 200 and users == 1
    else:
        assert (r.status_code, r.json()) == (409, {"error": "merge_needs_support"}) and users == 2


def test_account_with_status_is_not_dropped_on_merge(web, box, db):
    """Статус аккаунта задал админ (Issue #93): клиент не пустой, при слиянии не удаляется."""
    from sqlalchemy import update
    r = _merge_with_other_client(web, box, db, lambda cid: db.execute(
        update(Client).where(Client.id == cid).values(status="trial")))
    assert r.status_code == 409 and r.json() == {"error": "merge_needs_support"}
    assert count(db, Client) == 2


def test_account_with_payment_is_not_dropped_on_merge(web, box, db):
    """Оплата клиента (Issue #93) удалить клиента не дает: слияние отказывает, данные целы."""
    from datetime import date

    from sqlalchemy import text

    from echo_api.finance.models import ClientPayment
    r = _merge_with_other_client(web, box, db, lambda cid: db.add(ClientPayment(
        client_id=cid, amount_minor=100000, paid_on=date(2026, 12, 1), period_from=date(2026, 12, 1),
        period_to=date(2027, 2, 28))))
    assert r.status_code == 409 and r.json() == {"error": "merge_needs_support"}
    assert count(db, Client) == 2
    db.execute(text("TRUNCATE finance.lead_credit, finance.client_payment"))
    db.commit()


def test_empty_current_account_merges_into_paid_one(web, box, db):
    """Текущий аккаунт пустой, у второго только оплата: удаляется пустой текущий, клиент с оплатой остается."""
    from datetime import date

    from sqlalchemy import text

    from echo_api.finance.models import ClientPayment
    other = TestClient(app, follow_redirects=False)
    email_login(other, box, "ivan@mail.ru")
    paid = db.scalar(select(Membership.client_id))
    db.add(ClientPayment(client_id=paid, amount_minor=100000, paid_on=date(2026, 12, 1), period_from=date(2026, 12, 1),
                         period_to=date(2027, 2, 28)))
    db.commit()
    sign_in(web)
    age(db, 61)
    link_email(web, "ivan@mail.ru")
    r = link_verify(web, box.code("ivan@mail.ru"))
    assert r.status_code == 200, r.text
    assert count(db, Client) == 1 and db.scalar(select(Client.id)) == paid
    db.execute(text("TRUNCATE finance.lead_credit, finance.client_payment"))
    db.commit()


def _claim_report(db, client_id, host="claimed.ru"):
    from echo_api.models import AuditReport
    row = AuditReport(key_sha256=host.ljust(64, "0"), host=host, url="https://" + host, status="done",
                      client_id=client_id)
    db.add(row)
    return row


def test_account_with_claimed_audit_report_is_not_dropped_on_merge(web, box, db):
    """Issue #360: привязанный отчет аудита это данные клиента. Слияние отказывает, клиент и отчет целы."""
    from echo_api.models import AuditReport
    r = _merge_with_other_client(web, box, db, lambda cid: _claim_report(db, cid))
    assert r.status_code == 409 and r.json() == {"error": "merge_needs_support"}
    assert count(db, Client) == 2
    assert db.scalar(select(AuditReport.client_id)) is not None


def test_empty_current_account_merges_into_one_with_audit_report(web, box, db):
    """Текущий аккаунт пустой, у второго отчет аудита: удаляется пустой текущий, клиент с отчетом остается,
    отчет по-прежнему привязан к нему."""
    from echo_api.models import AuditReport
    other = TestClient(app, follow_redirects=False)
    email_login(other, box, "ivan@mail.ru")
    keep = db.scalar(select(Membership.client_id))
    _claim_report(db, keep)
    db.commit()
    sign_in(web)
    age(db, 61)
    link_email(web, "ivan@mail.ru")
    r = link_verify(web, box.code("ivan@mail.ru"))
    assert r.status_code == 200, r.text
    assert count(db, Client) == 1 and db.scalar(select(Client.id)) == keep
    assert db.scalar(select(AuditReport.client_id)) == keep


def test_current_account_with_audit_report_survives_merge_with_empty_duplicate(web, box, db):
    """Текущий аккаунт с отчетом, второй пустой: удаляется пустой дубль, отчет остается у текущего клиента."""
    from echo_api.models import AuditReport
    other = TestClient(app, follow_redirects=False)
    email_login(other, box, "ivan@mail.ru")
    sign_in(web)
    mine = db.scalar(select(Membership.client_id).join(AppUser, AppUser.id == Membership.user_id)
                     .where(AppUser.yandex_uid.is_not(None)))
    _claim_report(db, mine)
    db.commit()
    age(db, 61)
    link_email(web, "ivan@mail.ru")
    r = link_verify(web, box.code("ivan@mail.ru"))
    assert r.status_code == 200, r.text
    assert count(db, Client) == 1 and db.scalar(select(Client.id)) == mine
    assert db.scalar(select(AuditReport.client_id)) == mine


def test_agency_yandex_id_connects_data_to_other_account_without_link_or_merge(web, box, db, gw, monkeypatch):
    """Issue #479: один Яндекс ID (агентство, владелец) служит входом в свой аккаунт и источником данных у другого
    клиента. Подключение Метрики и Вебмастера идет отдельным потоком данных (решение 50), а не привязкой входа:
    ни слияния, ни смены входа, у каждого клиента своя строка подключения с тем же provider_uid."""
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    boss = TestClient(app, follow_redirects=False)
    sign_in(boss)  # владелец: вход Яндекс ID 1001, super_admin, токены аналитики сохранены в его клиент
    boss_conn = db.scalar(select(Connection))
    assert boss_conn is not None and boss_conn.provider_uid == "1001"
    boss_token = boss_conn.access_token_enc
    # Лида: отдельный аккаунт по почте, с данными (слить с аккаунтом владельца нельзя: бриф и роль super_admin)
    email_login(web, box)
    lida = db.scalar(select(AppUser).where(AppUser.email == "anna@mail.ru"))
    lida_client = db.scalar(select(Membership.client_id).where(Membership.user_id == lida.id))
    db.add(Brief(client_id=lida_client, data={"company": "Лида"}))
    db.commit()
    r = web.post("/api/connections/yandex/start", headers=H)
    assert r.status_code == 200, r.text
    r = web.get("/auth/yandex/callback", params={"code": "c-agency", "state": state_of(r.json()["url"])})
    assert parse_qs(urlparse(r.headers["location"]).query) == {"connected": ["1"]}
    assert "echo_session" not in r.headers.get("set-cookie", "")  # вход Лиды не меняется
    assert count(db, AppUser) == 2
    db.expire_all()
    lida = db.get(AppUser, lida.id)
    assert lida.yandex_uid is None and lida.email == "anna@mail.ru"
    rows = {c.client_id: c for c in db.scalars(select(Connection))}
    assert set(rows) == {boss_conn.client_id, lida_client}
    assert rows[lida_client].provider_uid == "1001" and rows[lida_client].status == "active"
    assert rows[boss_conn.client_id].access_token_enc == boss_token  # подключение владельца не переписано
    assert web.get("/api/me").json()["user"]["id"] == str(lida.id)
    # вход владельца, который пишет токены (лечит свое needs_action), пишет только в его клиента, Лиду не трогает
    lida_token = rows[lida_client].access_token_enc
    db.execute(update(Connection).where(Connection.id == boss_conn.id).values(status="needs_action"))
    db.commit()
    sign_in(boss, code="code-2")
    db.expire_all()
    assert db.get(Connection, boss_conn.id).status == "active"
    assert db.get(Connection, boss_conn.id).access_token_enc != boss_token  # шифртекст новый (случайный nonce)
    assert db.get(Connection, rows[lida_client].id).access_token_enc == lida_token
    assert count(db, AppUser) == 2
    # «Привязать Яндекс ID» тем же ID в аккаунте Лиды по-прежнему отказ без изменений: для данных она не нужна
    r = link_yandex(web)
    assert parse_qs(urlparse(r.headers["location"]).query) == {"link_error": ["merge_needs_support"]}
    assert count(db, AppUser) == 2
    # отключение у Лиды гасит только ее строку
    assert web.delete("/api/connections/yandex", headers=H).status_code == 204
    db.expire_all()
    lida_row = db.get(Connection, rows[lida_client].id)
    assert lida_row.status == "revoked" and lida_row.access_token_enc is None
    assert db.get(Connection, boss_conn.id).status == "active"
    assert boss.get("/api/me").json()["user"]["yandex_login"] == "ivan"
