"""Админы и допуск регистрации (решение 52): инварианты ролей, приглашения, режим регистрации, журнал."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, errors, sign_in
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from echo_api import access, admin_invite_mail, alerts, mail
from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import AccessGrant, AppUser, PlatformAuditLog, UserSession
from echo_api.source_limit import sessions as known_sessions

H = {"Origin": ORIGIN}
REAL_SEND_ASYNC = alerts.send_async


@pytest.fixture(autouse=True)
def invitation_mailbox(monkeypatch):
    """Ни один тест команды не обращается к настоящему Postbox."""
    sent = []

    def send(to, subject, body, html=None):
        assert html and html.startswith("<!")  # оформленная версия уходит вместе с текстовой
        sent.append((to, subject, body))

    monkeypatch.setattr(mail, "send", send)
    monkeypatch.setenv("ECHO_ADMIN_INVITE_MAIL", "on")  # выключатель по умолчанию выкл.: тесты включают явно
    return sent


@pytest.fixture(autouse=True)
def owner_alerts(monkeypatch):
    """Оповещения владельцу в Telegram (решение 112) собираются в список, настоящий Telegram не вызывается."""
    sent = []
    monkeypatch.setattr(alerts, "send", lambda text, *a, **k: sent.append(text) or True)
    monkeypatch.setattr(alerts, "send_async", lambda text: sent.append(text))
    return sent


@pytest.fixture
def boss(web, gw, monkeypatch):
    """Владелец (ECHO_SUPERADMIN_YANDEX_LOGIN) после входа super_admin. Регистрация в окружении закрыта."""
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    monkeypatch.setenv("ECHO_SIGNUP", "closed")
    sign_in(web)
    return web


def login_as(gw, uid, login, name="Человек"):
    gw.info = y.YandexUser(uid, login, name)
    c = TestClient(app, follow_redirects=False)
    r = sign_in(c)
    return c, r


def user(db, login):
    db.expire_all()
    return db.scalar(select(AppUser).where(AppUser.yandex_login == login))


def actions(db):
    db.expire_all()
    return [a for (a,) in db.execute(select(PlatformAuditLog.action).order_by(PlatformAuditLog.id))]


OLD = 12 * 60 + 5  # старше окна «Команды» (решение 112)


def age(db, minutes=OLD):
    db.execute(text("UPDATE user_session SET created_at = now() - make_interval(mins => :m)"), {"m": minutes})
    db.commit()


def open_signup(db, monkeypatch):
    monkeypatch.setenv("ECHO_SIGNUP", "open")


# ---- ключ человека ----------------------------------------------------------------------------------

@pytest.mark.parametrize("raw,key", [
    ("Ivan.Petrov", "ya:ivan-petrov"),
    ("  ivan-petrov ", "ya:ivan-petrov"),
    ("ivan.petrov@yandex.ru", "ya:ivan-petrov"),
    ("Ivan.Petrov+shop@YA.RU", "ya:ivan-petrov"),
    ("anna@mail.ru", "email:anna@mail.ru"),
    ("Anna.K@Gmail.com", "email:anna.k@gmail.com"),
    ("", None), ("   ", None), ("ivan petrov", None), ("ivan@", None), ("@mail.ru", None),
    ("-ivan", None), ("ivan..petrov", None), ("a@b", None), ("x" * 255, None), ("иван", None),
])
def test_identity_of(raw, key):
    assert access.identity_of(raw) == key


# ---- выдача прав --------------------------------------------------------------------------------------

def test_grant_existing_user_admin_at_once(boss, db, gw, monkeypatch):
    open_signup(db, monkeypatch)
    olga, _ = login_as(gw, "3003", "Olga.K")
    assert olga.get("/api/admin/ai-keys").json() == {"error": "admin_only"}
    r = boss.post("/api/admin/admins", json={"login": "olga-k@yandex.ru"}, headers=H)
    assert r.status_code == 200, r.text
    sign_in(olga)  # выдача роли закрыла прежний сеанс
    assert r.json()["result"] == "granted" and r.json()["item"]["platform_role"] == "admin"
    me = olga.get("/api/me").json()  # роль и разделы читаются на каждый запрос
    assert (me["platform_role"], me["admin_sections"]) == ("admin", ["clients", "articles"])
    # ключи ИИ по умолчанию закрыты: раздел открывает суперадмин
    assert olga.get("/api/admin/ai-keys").json() == {"error": "section_closed"}
    # admin не правит ключи и не управляет админами, даже собой
    assert olga.post("/api/admin/ai-keys", json={"base_url": "https://routerai.ru/api/v1", "key": "k" * 30},
                     headers=H).json() == {"error": "super_admin_only"}
    for r in (olga.get("/api/admin/admins"), olga.post("/api/admin/admins", json={"login": "Olga.K"}, headers=H),
              olga.put("/api/admin/signup", json={"mode": "open"}, headers=H)):
        assert (r.status_code, r.json()) == (403, {"error": "super_admin_only"})
    assert actions(db)[-1] == "admin.grant"
    listed = boss.get("/api/admin/admins").json()
    assert [(i["login"], i["platform_role"], i["is_me"]) for i in listed["items"]] == [
        ("ivan", "super_admin", True), ("Olga.K", "admin", False)]


def test_invite_then_first_login_gets_admin_even_with_closed_signup(boss, db, gw):
    r = boss.post("/api/admin/admins", json={"login": "Petr.Sidorov@yandex.ru"}, headers=H)
    assert r.status_code == 201 and r.json()["result"] == "invited"
    invite = r.json()["invite"]
    assert invite["login"] == "Petr.Sidorov@yandex.ru" and invite["expires_at"]
    assert [i["id"] for i in boss.get("/api/admin/admins").json()["invites"]] == [invite["id"]]
    petr, resp = login_as(gw, "4004", "petr.sidorov")
    assert errors(resp) is None
    assert petr.get("/api/me").json()["platform_role"] == "admin"
    assert boss.get("/api/admin/admins").json()["invites"] == []
    grant = db.scalar(select(AccessGrant))
    assert grant.used_at is not None and grant.used_by == user(db, "petr.sidorov").id
    assert actions(db)[-3:] == ["admin.invite", "admin.invite_mail_result", "admin.invite_used"]


def test_expired_invite_neither_grants_nor_opens_signup(boss, db, gw):
    boss.post("/api/admin/admins", json={"login": "petr"}, headers=H)
    db.execute(text("UPDATE access_grant SET expires_at = now() - interval '1 minute'"))
    db.commit()
    _, resp = login_as(gw, "4004", "petr")
    assert errors(resp) == ["signup_closed"]
    assert boss.get("/api/admin/admins").json()["invites"] == []
    r = boss.post("/api/admin/admins", json={"login": "petr"}, headers=H)  # новое приглашение вместо истекшего
    assert r.status_code == 201


def test_cancelled_invite_does_not_grant(boss, db, gw, monkeypatch):
    iid = boss.post("/api/admin/admins", json={"login": "petr"}, headers=H).json()["invite"]["id"]
    assert boss.delete(f"/api/admin/admin-invites/{iid}", headers=H).status_code == 204
    assert boss.delete(f"/api/admin/admin-invites/{iid}", headers=H).status_code == 404
    open_signup(db, monkeypatch)
    petr, _ = login_as(gw, "4004", "petr")
    assert petr.get("/api/me").json()["platform_role"] == "client"
    assert "admin.invite_cancel" in actions(db)


def test_add_admin_errors(boss, db, gw, monkeypatch):
    def add(login):
        r = boss.post("/api/admin/admins", json={"login": login}, headers=H)
        return r.status_code, r.json().get("error")

    assert add("not a login") == (400, "invalid_login")
    assert add("ivan") == (409, "cannot_change_super_admin")  # себя не повысить и не понизить
    assert add("Ivan@yandex.ru") == (409, "cannot_change_super_admin")
    open_signup(db, monkeypatch)
    login_as(gw, "3003", "olga")
    assert add("olga") == (200, None)
    assert add("OLGA") == (409, "already_admin")
    assert add("petr")[0] == 201
    assert add("petr") == (409, "already_invited")
    login_as(gw, "5005", "max")
    db.execute(text("UPDATE app_user SET disabled_at = now() WHERE yandex_login = 'max'"))
    db.commit()
    assert add("max") == (409, "user_disabled")
    assert user(db, "max").platform_role == "client"


def test_one_invite_per_identity_in_database(boss, db):
    db.add(AccessGrant(kind="admin_invite", identity="ya:petr"))
    db.commit()
    db.add(AccessGrant(kind="admin_invite", identity="ya:petr"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


# ---- снятие прав ---------------------------------------------------------------------------------------

def test_revoke_admin_with_client_sites_needs_explicit_consent(boss, db, gw, monkeypatch):
    """Без прав админа человек остался бы владельцем сайтов, которые вел: снять права молча нельзя."""
    monkeypatch.setenv("ECHO_SIGNUP", "open")
    olga, _ = login_as(gw, "2", "olga")
    boss.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    olga, _ = login_as(gw, "2", "olga")
    path = f"/api/admin/admins/{user(db, 'olga').id}"
    first = olga.get("/api/me").json()["client"]["id"]
    projects = lambda: next(  # noqa: E731
        x for x in boss.get("/api/admin/admins").json()["items"] if x["login"] == "olga")["projects"]
    assert projects() == []  # проект создался сам при входе и пуст
    assert olga.put("/api/brief", json={"data": {"company": "Клиент ООО"}},
                    headers={**H, "X-Echo-Project": first}).status_code == 200
    assert [(p["id"], p["url"]) for p in projects()] == [(first, "")]  # адреса нет, но бриф клиента уже там
    assert boss.delete(path, headers=H).status_code == 409
    site = {"url": "https://klient.example", "engine": "unknown"}
    assert olga.put("/api/site", json=site, headers={**H, "X-Echo-Project": first}).status_code == 200
    boss.post(path + "/disable", headers=H)

    shown = projects()
    assert [(p["id"], p["url"]) for p in shown] == [(first, "https://klient.example")]
    r = boss.delete(path, headers=H)
    assert r.status_code == 409 and r.json() == {"error": "has_projects", "projects": shown}
    other = boss.delete(path, params={"keep": str(uuid4())}, headers=H)
    assert other.status_code == 409
    person = user(db, "olga")
    assert person.platform_role == "admin" and person.disabled_at is not None

    assert boss.delete(path, params={"keep": first}, headers=H).status_code == 204
    assert user(db, "olga").platform_role == "client"
    kept = db.scalar(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "admin.revoke"))
    assert kept["kept_projects"] == [first]


def test_revoke_admin_ends_all_sessions(boss, db, gw, monkeypatch):
    open_signup(db, monkeypatch)
    olga, _ = login_as(gw, "3003", "olga")
    olga2, _ = login_as(gw, "3003", "olga")  # второй браузер
    boss.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    sign_in(olga)  # выдача роли закрыла прежние сеансы
    sign_in(olga2)
    oid = user(db, "olga").id
    assert db.scalar(select(UserSession.id).where(UserSession.user_id == oid).limit(1)) is not None
    cookies = [olga.cookies.get("echo_session"), olga2.cookies.get("echo_session")]
    assert all(known_sessions.kind(c) for c in cookies)  # вход занес обе сессии в набор ограничителя
    assert boss.delete(f"/api/admin/admins/{oid}", headers=H).status_code == 204
    assert [known_sessions.kind(c) for c in cookies] == [None, None]  # приоритет снят сразу, до их запросов
    assert user(db, "olga").platform_role == "client"
    assert db.scalar(select(UserSession.id).where(UserSession.user_id == oid).limit(1)) is None
    for c in (olga, olga2):
        assert c.get("/api/me").status_code == 401
        assert c.get("/api/admin/ai-keys").status_code == 401
    detail = db.scalar(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "admin.revoke"))
    assert detail == {"sessions_ended": 2, "login_restored": False, "totp_removed": False}
    r = boss.delete(f"/api/admin/admins/{oid}", headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "not_admin"})


def test_super_admin_cannot_be_removed_or_changed_by_anyone(boss, db, gw, monkeypatch):
    """Последний (и единственный) super_admin не снимается: ни собой, ни admin, ни через приглашение."""
    me = user(db, "ivan")
    r = boss.delete(f"/api/admin/admins/{me.id}", headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "cannot_change_self"})
    open_signup(db, monkeypatch)
    olga, _ = login_as(gw, "3003", "olga")
    boss.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    sign_in(olga)  # выдача роли закрыла прежний сеанс
    r = olga.delete(f"/api/admin/admins/{me.id}", headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "super_admin_only"})
    assert boss.delete("/api/admin/admins/00000000-0000-0000-0000-000000000000", headers=H).status_code == 404
    assert boss.delete("/api/admin/admins/not-a-uuid", headers=H).status_code == 404
    assert user(db, "ivan").platform_role == "super_admin"
    roles = [r for (r,) in db.execute(select(AppUser.platform_role).where(AppUser.platform_role == "super_admin"))]
    assert roles == ["super_admin"]


def test_admin_cannot_promote_self_to_super(boss, db, gw, monkeypatch):
    open_signup(db, monkeypatch)
    olga, _ = login_as(gw, "3003", "olga")
    boss.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    sign_in(olga)  # выдача роли закрыла прежний сеанс
    # роль super_admin нельзя ни запросить через API, ни получить второй в базе
    assert olga.post("/api/admin/admins", json={"login": "olga"}, headers=H).status_code == 403
    with pytest.raises(IntegrityError):
        db.execute(text("UPDATE app_user SET platform_role = 'super_admin' WHERE yandex_login = 'olga'"))
    db.rollback()


def test_owner_variable_change_does_not_hand_over_super_admin(boss, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "olga")
    olga, _ = login_as(gw, "3003", "olga")  # владелец по переменной всегда может войти
    assert olga.get("/api/me").json()["platform_role"] == "client"
    assert user(db, "ivan").platform_role == "super_admin"


# ---- регистрация ---------------------------------------------------------------------------------------

def test_signup_mode_from_interface_overrides_server(boss, db, gw, monkeypatch):
    s = boss.get("/api/admin/signup").json()
    assert (s["mode"], s["mode_source"], s["server_allowlist_count"]) == ("closed", "server", 0)
    _, resp = login_as(gw, "3003", "olga")
    assert errors(resp) == ["signup_closed"]
    s = boss.put("/api/admin/signup", json={"mode": "open"}, headers=H).json()
    assert (s["mode"], s["mode_source"]) == ("open", "interface")
    _, resp = login_as(gw, "3003", "olga")
    assert errors(resp) is None
    monkeypatch.setenv("ECHO_SIGNUP", "open")
    boss.put("/api/admin/signup", json={"mode": "closed"}, headers=H)
    _, resp = login_as(gw, "4004", "petr")
    assert errors(resp) == ["signup_closed"]  # выбор в кабинете важнее окружения
    _, resp = login_as(gw, "3003", "olga")
    assert errors(resp) is None  # уже зарегистрированный входит при любом режиме
    r = boss.put("/api/admin/signup", json={"mode": "everyone"}, headers=H)
    assert (r.status_code, r.json()) == (400, {"error": "invalid_mode"})
    detail = db.scalar(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "signup.mode")
                       .order_by(PlatformAuditLog.id))
    assert detail == {"before": "closed", "after": "open", "source": "server"}


def test_allowlist_from_interface_and_server(boss, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SIGNUP_ALLOWLIST", "Max.Old, anna@mail.ru, ???")
    boss.put("/api/admin/signup", json={"mode": "allowlist"}, headers=H)
    r = boss.post("/api/admin/signup/allowlist", json={"login": "Olga.K@yandex.ru"}, headers=H)
    assert r.status_code == 201 and r.json()["login"] == "Olga.K@yandex.ru" and r.json()["used_at"] is None
    gid = r.json()["id"]
    r = boss.post("/api/admin/signup/allowlist", json={"login": "olga.k"}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "already_listed"})
    assert boss.post("/api/admin/signup/allowlist", json={"login": "a b"}, headers=H).json() == {
        "error": "invalid_login"}
    _, resp = login_as(gw, "4004", "petr")
    assert errors(resp) == ["signup_closed"]
    olga, resp = login_as(gw, "3003", "olga.k")
    assert errors(resp) is None
    _, resp = login_as(gw, "5005", "max-old")  # из ECHO_SIGNUP_ALLOWLIST, точка равна дефису
    assert errors(resp) is None
    s = boss.get("/api/admin/signup").json()
    assert s["server_allowlist_count"] == 2 and s["allowlist"][0]["used_at"] is not None
    # убрать из списка не значит отключить: человек входит дальше
    assert boss.delete(f"/api/admin/signup/allowlist/{gid}", headers=H).status_code == 204
    _, resp = login_as(gw, "3003", "olga.k")
    assert errors(resp) is None
    assert boss.delete(f"/api/admin/signup/allowlist/{gid}", headers=H).status_code == 404


def test_allowlist_entries_do_nothing_when_closed(boss, db, gw):
    boss.post("/api/admin/signup/allowlist", json={"login": "olga"}, headers=H)
    _, resp = login_as(gw, "3003", "olga")
    assert errors(resp) == ["signup_closed"]


def test_owner_can_always_register(db, gw, monkeypatch, web):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "Ivan")
    monkeypatch.setenv("ECHO_SIGNUP", "closed")
    assert errors(sign_in(web)) is None
    assert web.get("/api/me").json()["platform_role"] == "super_admin"
    assert actions(db) == ["role.grant_super_admin"]


def test_disabled_user_with_invite_stays_out(boss, db, gw, monkeypatch):
    open_signup(db, monkeypatch)
    login_as(gw, "3003", "olga")
    db.execute(text("UPDATE app_user SET disabled_at = now() WHERE yandex_login = 'olga'"))
    db.commit()
    db.add(AccessGrant(kind="admin_invite", identity="ya:olga"))
    db.commit()
    _, resp = login_as(gw, "3003", "olga")
    assert errors(resp) == ["disabled"]
    assert user(db, "olga").platform_role == "client"


def test_invite_for_existing_user_applies_on_next_login(boss, db, gw, monkeypatch):
    """Гонка: приглашение создано, пока человек впервые входил. Следующий вход выдает роль."""
    open_signup(db, monkeypatch)
    login_as(gw, "3003", "olga")
    db.add(AccessGrant(kind="admin_invite", identity="ya:olga"))
    db.commit()
    olga, _ = login_as(gw, "3003", "olga")
    assert olga.get("/api/me").json()["platform_role"] == "admin"


# ---- журнал --------------------------------------------------------------------------------------------

def test_audit_has_no_logins_or_emails(boss, db, gw, monkeypatch):
    open_signup(db, monkeypatch)
    olga, _ = login_as(gw, "3003", "olga.secret")
    boss.post("/api/admin/admins", json={"login": "olga.secret"}, headers=H)
    boss.post("/api/admin/admins", json={"login": "hidden.person@mail.ru"}, headers=H)
    boss.post("/api/admin/signup/allowlist", json={"login": "another.secret"}, headers=H)
    boss.put("/api/admin/signup", json={"mode": "allowlist"}, headers=H)
    oid = user(db, "olga.secret").id
    boss.delete(f"/api/admin/admins/{oid}", headers=H)
    rows = db.execute(select(PlatformAuditLog.object_id, PlatformAuditLog.detail)).all()
    dump = json.dumps([[o, d] for o, d in rows])
    assert {"admin.grant", "admin.invite", "signup.allow_add", "signup.mode", "admin.revoke"} <= set(actions(db))
    for secret in ("olga", "hidden", "mail.ru", "another"):
        assert secret not in dump


# ---- необычные логины Яндекса (замечания /code-review) ----------------------------------------------

def test_open_signup_lets_in_any_yandex_login(boss, db, gw):
    """Открытая регистрация не зависит от разбора логина: логин с «_» или очень длинный все равно проходит."""
    boss.put("/api/admin/signup", json={"mode": "open"}, headers=H)
    for uid, login in (("6006", "ivan_petrov"), ("7007", "x" * 90)):
        _, resp = login_as(gw, uid, login)
        assert errors(resp) is None, login


def test_server_allowlist_keeps_logins_strict_parser_rejects(boss, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SIGNUP_ALLOWLIST", "Ivan_Petrov")
    monkeypatch.setenv("ECHO_SIGNUP", "allowlist")
    _, resp = login_as(gw, "6006", "ivan_petrov")
    assert errors(resp) is None


def test_domain_account_login_is_found_as_existing_user(boss, db, gw, monkeypatch):
    """Аккаунт Яндекс 360 на своем домене: логин выглядит как адрес. Выдача прав находит его, а не приглашает."""
    open_signup(db, monkeypatch)
    login_as(gw, "8008", "Ivan@Company.ru")
    r = boss.post("/api/admin/admins", json={"login": "ivan@company.ru"}, headers=H)
    assert r.status_code == 200 and r.json()["result"] == "granted"
    db.execute(text("UPDATE app_user SET disabled_at = now() WHERE yandex_uid = '8008'"))
    db.execute(text("UPDATE app_user SET platform_role = 'client' WHERE yandex_uid = '8008'"))
    db.commit()
    r = boss.post("/api/admin/admins", json={"login": "ivan@company.ru"}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "user_disabled"})
    assert db.scalar(select(AccessGrant.id).limit(1)) is None


# ---- доступы админа по разделам (решение 52) --------------------------------------------------------

def _staff(boss, db, gw, monkeypatch, uid="3003", login="olga"):
    open_signup(db, monkeypatch)
    c, _ = login_as(gw, uid, login)
    boss.post("/api/admin/admins", json={"login": login}, headers=H)
    sign_in(c)  # выдача роли закрыла прежний сеанс
    return c, user(db, login).id


def test_sections_catalog_and_defaults(boss, db, gw, monkeypatch):
    _staff(boss, db, gw, monkeypatch)
    listed = boss.get("/api/admin/admins").json()
    keys = [c["key"] for c in listed["catalog"]]
    assert keys == list(access.SECTION_KEYS) and "team" in keys
    assert [c["key"] for c in listed["catalog"] if not c["grantable"]] == ["team"]
    by_role = {i["platform_role"]: i["sections"] for i in listed["items"]}
    assert by_role == {"super_admin": list(access.SECTION_KEYS), "admin": ["clients", "articles"]}
    assert boss.get("/api/me").json()["admin_sections"] == list(access.SECTION_KEYS)


def test_open_and_close_section_takes_effect_at_once(boss, db, gw, monkeypatch):
    olga, oid = _staff(boss, db, gw, monkeypatch)
    assert olga.get("/api/admin/ai-keys").json() == {"error": "section_closed"}
    r = boss.put(f"/api/admin/admins/{oid}/sections", json={"sections": ["ai_keys", "finance"]}, headers=H)
    assert r.status_code == 200 and r.json()["sections"] == ["ai_keys", "finance"]
    assert olga.get("/api/admin/ai-keys").status_code == 200
    assert olga.get("/api/me").json()["admin_sections"] == ["ai_keys", "finance"]
    # открытый раздел ключей не дает права их менять
    assert olga.post("/api/admin/ai-keys", json={"base_url": "https://routerai.ru/api/v1", "key": "k" * 30},
                     headers=H).json() == {"error": "super_admin_only"}
    boss.put(f"/api/admin/admins/{oid}/sections", json={"sections": []}, headers=H)
    assert olga.get("/api/admin/ai-keys").json() == {"error": "section_closed"}
    q = select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "admin.sections").order_by(PlatformAuditLog.id)
    details = [d for (d,) in db.execute(q)]
    assert details == [{"added": ["ai_keys", "finance"], "removed": ["articles", "clients"]},
                       {"added": [], "removed": ["ai_keys", "finance"]}]


def test_team_section_is_never_granted(boss, db, gw, monkeypatch):
    olga, oid = _staff(boss, db, gw, monkeypatch)
    for bad in (["team"], ["clients", "team"], ["nope"]):
        r = boss.put(f"/api/admin/admins/{oid}/sections", json={"sections": bad}, headers=H)
        assert (r.status_code, r.json()) == (400, {"error": "unknown_section"}), bad
    db.execute(text("INSERT INTO admin_access (user_id, section, granted_at) VALUES (:u, 'team', now())"), {"u": oid})
    db.commit()
    assert "team" not in olga.get("/api/me").json()["admin_sections"]  # даже строкой в базе
    assert olga.get("/api/admin/admins").json() == {"error": "super_admin_only"}


def test_sections_only_for_admins_by_super(boss, db, gw, monkeypatch):
    olga, oid = _staff(boss, db, gw, monkeypatch)
    me = user(db, "ivan").id
    r = boss.put(f"/api/admin/admins/{me}/sections", json={"sections": []}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "cannot_change_self"})
    r = olga.put(f"/api/admin/admins/{oid}/sections", json={"sections": ["finance"]}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "super_admin_only"})  # себе админ разделы не открывает
    petr, _ = login_as(gw, "4004", "petr")
    pid = user(db, "petr").id
    r = boss.put(f"/api/admin/admins/{pid}/sections", json={"sections": ["clients"]}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "not_admin"})
    assert petr.get("/api/me").json()["admin_sections"] == []
    age(db)
    r = boss.put(f"/api/admin/admins/{oid}/sections", json={"sections": ["finance"]}, headers=H)
    assert r.status_code == 200 and r.json()["sections"] == ["finance"]  # давний вход правам не мешает


def test_revoke_clears_sections_and_regrant_starts_from_defaults(boss, db, gw, monkeypatch):
    _, oid = _staff(boss, db, gw, monkeypatch)
    boss.put(f"/api/admin/admins/{oid}/sections", json={"sections": ["finance", "api"]}, headers=H)
    boss.delete(f"/api/admin/admins/{oid}", headers=H)
    assert db.execute(text("SELECT count(*) FROM admin_access WHERE user_id = :u"), {"u": oid}).scalar() == 0
    boss.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    assert [i["sections"] for i in boss.get("/api/admin/admins").json()["items"] if i["id"] == str(oid)] == [
        ["clients", "articles"]]


def test_invited_admin_gets_default_sections(boss, db, gw):
    boss.post("/api/admin/admins", json={"login": "petr"}, headers=H)
    petr, _ = login_as(gw, "4004", "petr")
    assert petr.get("/api/me").json()["admin_sections"] == ["clients", "articles"]


@pytest.mark.parametrize("email,login", [
    ("Ivan.Petrov@Yandex.ru", "ivan-petrov"), ("ivan.petrov+shop@ya.ru", "ivan-petrov"),
    ("anna@mail.ru", None), ("ivan@yandex.ru.evil.com", None),
])
def test_ya_login_of_email_sql_matches_identity_of(db, email, login):
    """Пользователь только с почтой на yandex.ru находится по ключу ya:логин (для регистрации по e-mail, PR 148)."""
    from sqlalchemy import literal

    assert db.scalar(select(access.ya_login_of_email_sql(literal(email)))) == login
    key = access.identity_of(email)
    assert (key == "ya:" + login) if login else not key.startswith("ya:")


# ---- находки проверки 1 PR 151 ---------------------------------------------------------------------------

def _leftover_invite(db, login="olga"):
    db.add(AccessGrant(kind="admin_invite", identity="ya:" + login, label=login,
                       expires_at=access.now() + access.INVITE_TTL))
    db.commit()


def _active_invites(db):
    db.expire_all()
    return list(db.scalars(access._active(select(AccessGrant).where(AccessGrant.kind == "admin_invite"))))


def test_revoked_role_does_not_come_back_from_leftover_invite(boss, db, gw, monkeypatch):
    """Приглашение осталось от гонки с первым входом. Прямая выдача и снятие гасят его: роль не возвращается."""
    open_signup(db, monkeypatch)
    login_as(gw, "3003", "olga")
    _leftover_invite(db)
    assert boss.post("/api/admin/admins", json={"login": "olga"}, headers=H).json()["result"] == "granted"
    assert _active_invites(db) == []  # прямая выдача гасит приглашение
    _leftover_invite(db)  # и если приглашение снова появилось (гонка), снятие гасит его тоже
    oid = user(db, "olga").id
    assert boss.delete(f"/api/admin/admins/{oid}", headers=H).status_code == 204
    assert _active_invites(db) == []
    olga, resp = login_as(gw, "3003", "olga")
    assert errors(resp) is None
    assert olga.get("/api/me").json()["platform_role"] == "client"
    assert actions(db).count("admin.invite_cancel") == 2


@pytest.mark.parametrize("bad", ["a\x00b@gmail.com", "x\x00@corp.ru", "ivan\x01", "ivan\x7f"])
def test_control_characters_in_login_are_400(boss, bad):
    for path in ("/api/admin/admins", "/api/admin/signup/allowlist"):
        r = boss.post(path, json={"login": bad}, headers=H)
        assert (r.status_code, r.json()) == (400, {"error": "invalid_login"}), path


def test_too_long_login_from_yandex_is_refused_not_500(boss, db, gw):
    boss.put("/api/admin/signup", json={"mode": "open"}, headers=H)
    _, resp = login_as(gw, "9009", "x" * 300)
    assert errors(resp) == ["oauth_failed"]


def test_owner_by_code_hash_gets_super_admin_on_existing_account_with_closed_signup(db, gw, web, monkeypatch):
    """Решение 53 поверх 52: владелец без переменной (по хэшу из кода) уже зарегистрирован; при закрытой регистрации
    он входит и получает super_admin. Новую регистрацию хэш не открывает (это проверяет test_owner_from_code)."""
    from echo_api import config

    monkeypatch.setenv("ECHO_SIGNUP", "open")
    monkeypatch.delenv("ECHO_SUPERADMIN_YANDEX_LOGIN", raising=False)
    monkeypatch.setattr(config, "OWNER_YANDEX_LOGIN_SHA256", "")
    gw.info = y.YandexUser("7001", "Owner.Test", "Владелец")
    assert errors(sign_in(web)) is None  # аккаунт создан, пока владелец не был известен
    monkeypatch.setenv("ECHO_SIGNUP", "closed")
    monkeypatch.setattr(config, "OWNER_YANDEX_LOGIN_SHA256", config.login_sha256("owner-test"))
    c = TestClient(app, follow_redirects=False)
    assert errors(sign_in(c)) is None
    assert c.get("/api/me").json()["platform_role"] == "super_admin"


# ---- почтовое приглашение (Issue #186) ---------------------------------------------------------------

def test_mail_only_after_commit_and_status_survives_reload(boss, db, monkeypatch):
    sent = []

    def send(to, subject, body, html=None):
        assert html and html.startswith("<!")  # оформленная версия уходит вместе с текстовой
        # Другая сессия видит уже зафиксированное приглашение и резерв попытки.
        with session_factory()() as other:
            grant = other.scalar(select(AccessGrant).where(AccessGrant.identity == "email:new@example.test"))
            assert grant is not None
            audit = other.scalar(select(PlatformAuditLog).where(PlatformAuditLog.object_id == str(grant.id)))
            assert audit.detail == {"mail_status": "unknown", "mail_attempted": True}
        sent.append((to, subject, body))

    monkeypatch.setattr(mail, "send", send)
    r = boss.post("/api/admin/admins", json={"login": " New@Example.test "}, headers=H)
    assert r.status_code == 201
    invite = r.json()["invite"]
    assert invite["mail_status"] == "accepted"
    assert len(sent) == 1
    to, subject, body = sent[0]
    assert to == "new@example.test" and "Echo AI" in subject
    assert "7 дней" in body and "https://app.echo-ai.tech/" in body
    assert "подтвержденного входа" in body and "Сама ссылка не дает доступа" in body
    assert boss.get("/api/admin/admins").json()["invites"][0]["mail_status"] == "accepted"
    assert boss.post("/api/admin/admins", json={"login": "NEW@example.test"}, headers=H).status_code == 409
    assert len(sent) == 1
    db.expire_all()
    rows = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.object_id == invite["id"])
                      .order_by(PlatformAuditLog.id)).all()
    assert [row.action for row in rows] == ["admin.invite", "admin.invite_mail_result"]
    assert rows[0].detail == {"mail_attempted": True, "mail_status": "unknown"}
    assert rows[1].detail == {"mail_status": "accepted"}
    assert "example.test" not in json.dumps([row.detail for row in rows])


def test_mail_not_guessed_and_invalid_address_rejected(boss, invitation_mailbox):
    r = boss.post("/api/admin/admins", json={"login": "new.person"}, headers=H)
    assert r.json()["invite"]["mail_status"] == "no_email"
    assert boss.post("/api/admin/admins", json={"login": "a..b@example.test"}, headers=H).status_code == 400
    assert invitation_mailbox == []


def test_existing_admin_grant_does_not_send(boss, db, gw, monkeypatch, invitation_mailbox):
    open_signup(db, monkeypatch)
    login_as(gw, "4004", "new.person")
    r = boss.post("/api/admin/admins", json={"login": "new.person@yandex.ru"}, headers=H)
    assert r.json()["result"] == "granted"
    assert invitation_mailbox == []


@pytest.mark.parametrize("error,status", [
    (mail.MailError, "unknown"), (mail.MailDisabled, "disabled"),
    (mail.MailRejected, "rejected"), (RuntimeError, "unknown"),
])
def test_mail_failure_keeps_invite_and_no_retry(boss, monkeypatch, error, status):
    calls = []

    def send(*args, **parts):
        calls.append(1)
        raise error("test failure")

    monkeypatch.setattr(mail, "send", send)
    r = boss.post("/api/admin/admins", json={"login": "new@example.test"}, headers=H)
    assert r.status_code == 201 and r.json()["invite"]["mail_status"] == status
    assert boss.get("/api/admin/admins").json()["invites"][0]["mail_status"] == status
    assert boss.post("/api/admin/admins", json={"login": "new@example.test"}, headers=H).status_code == 409
    assert calls == [1]
    iid = r.json()["invite"]["id"]
    assert boss.delete(f"/api/admin/admin-invites/{iid}", headers=H).status_code == 204
    assert calls == [1]


def test_mail_rate_limit_survives_cancel(boss, db, invitation_mailbox):
    for _ in range(admin_invite_mail.MAX_ATTEMPTS_PER_HOUR):
        r = boss.post("/api/admin/admins", json={"login": "new@example.test"}, headers=H)
        assert r.json()["invite"]["mail_status"] == "accepted"
        iid = r.json()["invite"]["id"]
        assert boss.delete(f"/api/admin/admin-invites/{iid}", headers=H).status_code == 204
    r = boss.post("/api/admin/admins", json={"login": "new@example.test"}, headers=H)
    assert r.status_code == 201 and r.json()["invite"]["mail_status"] == "rate_limited"
    assert len(invitation_mailbox) == admin_invite_mail.MAX_ATTEMPTS_PER_HOUR
    db.execute(text("UPDATE platform_audit_log SET created_at = now() - interval '2 hours'"))
    db.execute(text("UPDATE access_grant SET expires_at = now() - interval '1 minute'"))
    db.commit()
    r = boss.post("/api/admin/admins", json={"login": "new@example.test"}, headers=H)
    assert r.json()["invite"]["mail_status"] == "accepted"
    assert len(invitation_mailbox) == admin_invite_mail.MAX_ATTEMPTS_PER_HOUR + 1


def test_mail_not_sent_without_permissions(boss, db, gw, monkeypatch, invitation_mailbox):
    open_signup(db, monkeypatch)
    other, _ = login_as(gw, "4004", "other")
    boss.post("/api/admin/admins", json={"login": "other"}, headers=H)
    sign_in(other)  # выдача роли закрыла прежний сеанс
    body = {"login": "new@example.test"}
    assert other.post("/api/admin/admins", json=body, headers=H).status_code == 403
    assert invitation_mailbox == []


def test_invite_commit_failure_never_calls_sender(boss, db, monkeypatch, invitation_mailbox):
    def fail(_session):
        raise SQLAlchemyError("test commit failure")

    with monkeypatch.context() as m:
        m.setattr(Session, "commit", fail)
        r = boss.post("/api/admin/admins", json={"login": "new@example.test"}, headers=H)
    assert r.status_code == 503 and r.json() == {"error": "invite_save_failed"}
    assert invitation_mailbox == []
    assert db.scalar(select(AccessGrant.id)) is None


@pytest.mark.parametrize("cancel", [True, False])
def test_no_mail_if_invite_cancelled_or_expired_before_attempt(boss, db, monkeypatch, invitation_mailbox, cancel):
    original = admin_invite_mail.complete

    def before_attempt(session, invite_id, email, sender, *rest):
        with session_factory()() as other:
            grant = other.get(AccessGrant, invite_id)
            if cancel:
                other.delete(grant)
            else:
                grant.expires_at = access.now() - access.INVITE_TTL
            other.commit()
        return original(session, invite_id, email, sender, *rest)

    monkeypatch.setattr(admin_invite_mail, "complete", before_attempt)
    r = boss.post("/api/admin/admins", json={"login": "new@example.test"}, headers=H)
    assert r.status_code == 201 and r.json()["invite"]["mail_status"] == "inactive"
    assert invitation_mailbox == []
    assert boss.get("/api/admin/admins").json()["invites"] == []


def test_concurrent_invite_requests_keep_hourly_limit(boss, invitation_mailbox):
    def invite(i):
        with TestClient(app, follow_redirects=False, cookies=boss.cookies) as client:
            return client.post("/api/admin/admins", json={"login": f"test{i}@example.test"}, headers=H)

    n = admin_invite_mail.MAX_ATTEMPTS_PER_HOUR
    with ThreadPoolExecutor(max_workers=n + 1) as pool:
        responses = list(pool.map(invite, range(n + 1)))
    assert all(r.status_code == 201 for r in responses)
    statuses = [r.json()["invite"]["mail_status"] for r in responses]
    assert statuses.count("accepted") == n
    assert statuses.count("rate_limited") == 1
    assert len(invitation_mailbox) == n


def test_concurrent_duplicate_invite_sends_once(boss, invitation_mailbox):
    def invite(_):
        with TestClient(app, follow_redirects=False, cookies=boss.cookies) as client:
            return client.post("/api/admin/admins", json={"login": "same@example.test"}, headers=H)

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(invite, range(2)))
    assert sorted(r.status_code for r in responses) == [201, 409]
    assert len(invitation_mailbox) == 1


def test_mail_result_commit_failure_leaves_unknown_no_retry(boss, db, monkeypatch):
    calls = []
    original_commit = Session.commit

    def send(*args, **parts):
        calls.append(1)

    def commit(session):
        if calls:
            raise SQLAlchemyError("test result commit failure")
        return original_commit(session)

    with monkeypatch.context() as m:
        m.setattr(mail, "send", send)
        m.setattr(Session, "commit", commit)
        r = boss.post("/api/admin/admins", json={"login": "new@example.test"}, headers=H)
    assert r.status_code == 201 and r.json()["invite"]["mail_status"] == "unknown"
    assert boss.get("/api/admin/admins").json()["invites"][0]["mail_status"] == "unknown"
    assert boss.post("/api/admin/admins", json={"login": "new@example.test"}, headers=H).status_code == 409
    assert calls == [1]
    db.expire_all()
    assert "admin.invite_mail_result" not in actions(db)


def test_invite_mail_is_off_by_default_no_attempt_no_send(boss, db, monkeypatch, invitation_mailbox):
    monkeypatch.delenv("ECHO_ADMIN_INVITE_MAIL")
    r = boss.post("/api/admin/admins", json={"login": "new@example.test"}, headers=H)
    assert r.status_code == 201 and r.json()["invite"]["mail_status"] == "disabled"
    assert invitation_mailbox == []
    row = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "admin.invite")).one()
    assert row.detail["mail_attempted"] is False  # лимит попыток выключенная отправка не тратит
    assert boss.get("/api/admin/admins").json()["invites"][0]["mail_status"] == "disabled"


def test_invite_mail_uses_configured_app_origin(boss, monkeypatch, invitation_mailbox):
    monkeypatch.setenv("ECHO_APP_ORIGIN", "https://staging.example.test/")
    r = boss.post("/api/admin/admins", json={"login": "new@example.test"},
                  headers={"Origin": "https://staging.example.test"})
    assert r.json()["invite"]["mail_status"] == "accepted"
    body = invitation_mailbox[0][2]
    assert "https://staging.example.test/" in body and "app.echo-ai.tech" not in body


# ---- отключение входа админа (Issue #196) -------------------------------------------------------------

def test_disable_admin_closes_sessions_and_blocks_login_until_enabled(boss, db, gw, monkeypatch):
    open_signup(db, monkeypatch)
    olga, _ = login_as(gw, "3003", "olga")
    uid = str(user(db, "olga").id)
    boss.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    sign_in(olga)  # выдача роли закрыла прежний сеанс
    assert olga.get("/api/admin/clients").status_code == 200
    cookie = olga.cookies.get("echo_session")
    assert known_sessions.kind(cookie)
    r = boss.post(f"/api/admin/admins/{uid}/disable", headers=H)
    assert r.status_code == 200 and r.json()["disabled"] is True and r.json()["platform_role"] == "admin"
    assert known_sessions.kind(cookie) is None  # приоритет снят сразу, до запроса самого человека
    assert olga.get("/api/me").status_code == 401  # сессии закрыты
    _, resp = login_as(gw, "3003", "olga")
    assert errors(resp) == ["disabled"]  # войти нельзя
    listed = [i for i in boss.get("/api/admin/admins").json()["items"] if i["id"] == uid][0]
    assert listed["disabled"] is True and listed["platform_role"] == "admin"
    assert boss.post(f"/api/admin/admins/{uid}/disable", headers=H).json() == {"error": "already_disabled"}
    r = boss.post(f"/api/admin/admins/{uid}/enable", headers=H)
    assert r.status_code == 200 and r.json()["disabled"] is False
    assert boss.post(f"/api/admin/admins/{uid}/enable", headers=H).json() == {"error": "not_disabled"}
    again, resp = login_as(gw, "3003", "olga")
    assert errors(resp) is None and again.get("/api/me").json()["platform_role"] == "admin"
    assert [a for a in actions(db) if a in ("admin.disable", "admin.enable")] == ["admin.disable", "admin.enable"]


def test_revoke_clears_disabled_so_person_can_log_in_as_client(boss, db, gw, monkeypatch):
    open_signup(db, monkeypatch)
    login_as(gw, "3003", "olga")
    uid = str(user(db, "olga").id)
    boss.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    boss.post(f"/api/admin/admins/{uid}/disable", headers=H)
    assert boss.delete(f"/api/admin/admins/{uid}", headers=H).status_code == 204
    db.expire_all()
    assert user(db, "olga").disabled_at is None
    again, resp = login_as(gw, "3003", "olga")
    assert errors(resp) is None and again.get("/api/me").json()["platform_role"] == "client"


def test_disable_admin_guards(boss, db, gw, monkeypatch):
    open_signup(db, monkeypatch)
    me_id = str(user(db, "ivan").id)
    assert boss.post(f"/api/admin/admins/{me_id}/disable", headers=H).json() == {"error": "cannot_change_self"}
    login_as(gw, "3003", "olga")
    uid = str(user(db, "olga").id)  # обычный клиент, не админ
    assert boss.post(f"/api/admin/admins/{uid}/disable", headers=H).json() == {"error": "not_admin"}
    assert boss.post("/api/admin/admins/not-a-uuid/disable", headers=H).status_code == 404
    db.expire_all()
    assert user(db, "olga").disabled_at is None


def test_disable_works_in_old_session_and_audit_has_no_login(boss, db, gw, monkeypatch):
    open_signup(db, monkeypatch)
    login_as(gw, "3003", "olga")
    boss.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    uid = str(user(db, "olga").id)
    age(db)
    assert boss.post(f"/api/admin/admins/{uid}/disable", headers=H).status_code == 200
    assert "olga" not in json.dumps([r.detail for r in db.scalars(select(PlatformAuditLog))])


# ---- изменения всю сессию, правила 10 минут нет ------------------------------------------------------------------

def test_team_info_reports_session_window(boss, db):
    age(db, 11)
    for url in ("/api/admin/admins", "/api/admin/signup"):
        body = boss.get(url).json()
        assert body["fresh_until"] and "strict_fresh_until" not in body


def test_ordinary_team_actions_work_after_ten_minutes(boss, db, gw, monkeypatch):
    open_signup(db, monkeypatch)
    login_as(gw, "3003", "olga")
    age(db, 11)
    r = boss.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    assert (r.status_code, r.json()["result"]) == (200, "granted")
    oid = user(db, "olga").id
    r = boss.put(f"/api/admin/admins/{oid}/sections", json={"sections": ["clients"]}, headers=H)  # из умолчаний
    assert r.status_code == 200 and r.json()["sections"] == ["clients"]
    assert boss.post(f"/api/admin/admins/{oid}/disable", headers=H).status_code == 200
    assert boss.post(f"/api/admin/admins/{oid}/enable", headers=H).status_code == 200
    assert boss.post("/api/admin/signup/allowlist", json={"login": "petr"}, headers=H).status_code == 201
    gid = boss.get("/api/admin/signup").json()["allowlist"][0]["id"]
    assert boss.put("/api/admin/signup", json={"mode": "allowlist"}, headers=H).status_code == 200
    assert boss.delete(f"/api/admin/signup/allowlist/{gid}", headers=H).status_code == 204
    r = boss.post("/api/admin/admins", json={"login": "new.person@example.test"}, headers=H)
    assert r.status_code == 201
    iid = r.json()["invite"]["id"]
    assert boss.delete(f"/api/admin/admin-invites/{iid}", headers=H).status_code == 204
    assert boss.delete(f"/api/admin/admins/{oid}", headers=H).status_code == 204
    assert {"admin.grant", "admin.sections", "admin.disable", "admin.enable", "signup.allow_add", "signup.mode",
            "signup.allow_remove", "admin.invite", "admin.invite_cancel", "admin.revoke"} <= set(actions(db))


def test_no_ten_minute_rule_for_rights_signup_and_totp_reset(boss, db, gw, monkeypatch):
    """Права с деньгами и ключами, режим «open» и сброс приложения админа доступны всю сессию."""
    _, oid = _staff(boss, db, gw, monkeypatch)
    age(db, 24 * 60)
    for key in sorted(access.SENSITIVE_SECTIONS):
        r = boss.put(f"/api/admin/admins/{oid}/sections", json={"sections": ["clients", key]}, headers=H)
        assert r.status_code == 200 and key in r.json()["sections"], r.text
    assert boss.put("/api/admin/signup", json={"mode": "open"}, headers=H).status_code == 200
    r = boss.post(f"/api/admin/admins/{oid}/totp/reset", headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "totp_not_enrolled"})  # дошло до дела, а не до входа
    assert {"admin.sections", "signup.mode"} <= set(actions(db))


def test_super_admin_cannot_be_granted_or_changed_at_any_age(boss, db, gw, monkeypatch):
    """Выдачи super_admin в этом API нет: ни по логину, ни разделом «Команда», ни при свежем входе."""
    _, oid = _staff(boss, db, gw, monkeypatch)
    sid = user(db, "ivan").id
    for minutes in (1, 11):
        age(db, minutes)
        for r in (boss.post("/api/admin/admins", json={"login": "ivan"}, headers=H),
                  boss.delete(f"/api/admin/admins/{sid}", headers=H),
                  boss.post(f"/api/admin/admins/{sid}/disable", headers=H),
                  boss.put(f"/api/admin/admins/{sid}/sections", json={"sections": ["clients"]}, headers=H)):
            assert r.status_code in (403, 409), r.text
            assert r.json() != {"result": "granted"}
        r = boss.put(f"/api/admin/admins/{oid}/sections", json={"sections": ["team"]}, headers=H)
        assert (r.status_code, r.json()) == (400, {"error": "unknown_section"})
    assert user(db, "ivan").platform_role == "super_admin" and user(db, "olga").platform_role == "admin"
    assert [u.platform_role for u in db.scalars(select(AppUser)) if u.platform_role == "super_admin"] == ["super_admin"]


def test_enable_login_with_sensitive_sections_works_all_session(boss, db, gw, monkeypatch):
    _, oid = _staff(boss, db, gw, monkeypatch)
    assert boss.put(f"/api/admin/admins/{oid}/sections", json={"sections": ["clients", "finance"]},
                    headers=H).status_code == 200
    age(db, 11)
    assert boss.post(f"/api/admin/admins/{oid}/disable", headers=H).status_code == 200
    assert boss.post(f"/api/admin/admins/{oid}/enable", headers=H).status_code == 200
    assert user(db, "olga").disabled_at is None and "admin.enable" in actions(db)


# ---- оповещения владельцу о доступе админов (решение 112) -----------------------------------------------------

def test_alert_on_grant_to_existing_person_reports_session_age_without_logins(boss, db, gw, monkeypatch, owner_alerts):
    open_signup(db, monkeypatch)
    login_as(gw, "3003", "olga")
    assert boss.post("/api/admin/admins", json={"login": "olga"}, headers=H).status_code == 200
    assert owner_alerts == [alerts.ADMIN_GRANTED_TEXT % "нет"]
    login_as(gw, "4004", "petr")
    age(db, 11)
    assert boss.post("/api/admin/admins", json={"login": "petr"}, headers=H).status_code == 200
    assert owner_alerts[-1] == alerts.ADMIN_GRANTED_TEXT % "да" and len(owner_alerts) == 2
    assert not any("olga" in t or "petr" in t for t in owner_alerts)


def test_alert_counts_age_from_code_not_from_login(boss, db, gw, monkeypatch, owner_alerts):
    open_signup(db, monkeypatch)
    login_as(gw, "3003", "olga")
    age(db, 11)
    db.execute(text("UPDATE user_session SET mfa_at = now()"))  # вход давний, код введен только что
    db.commit()
    assert boss.post("/api/admin/admins", json={"login": "olga"}, headers=H).status_code == 200
    assert owner_alerts == [alerts.ADMIN_GRANTED_TEXT % "нет"]


def test_no_alert_when_nothing_changed_or_login_only_invited(boss, db, gw, monkeypatch, owner_alerts):
    open_signup(db, monkeypatch)
    login_as(gw, "3003", "olga")
    boss.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    owner_alerts.clear()
    assert boss.post("/api/admin/admins", json={"login": "olga"}, headers=H).status_code == 409  # уже админ
    assert boss.post("/api/admin/admins", json={"login": "ivan"}, headers=H).status_code == 409  # суперадмин
    assert boss.post("/api/admin/admins", json={"login": "!!"}, headers=H).status_code == 400
    assert boss.post("/api/admin/admins", json={"login": "new.person"}, headers=H).status_code == 201  # приглашение
    assert owner_alerts == []


def test_alert_when_invited_person_logs_in_and_not_otherwise(boss, db, gw, owner_alerts):
    boss.post("/api/admin/admins", json={"login": "petr.sidorov"}, headers=H)
    assert owner_alerts == []  # создание приглашения: оповещения нет, срабатывает вход
    login_as(gw, "5005", "stranger")  # чужой вход без приглашения
    assert owner_alerts == []
    _, resp = login_as(gw, "4004", "petr.sidorov")
    assert errors(resp) is None
    assert owner_alerts == [alerts.ADMIN_INVITE_USED_TEXT]
    login_as(gw, "4004", "petr.sidorov")  # повторный вход
    assert owner_alerts == [alerts.ADMIN_INVITE_USED_TEXT]


def test_alert_on_enable_only_and_counts_sensitive_sections(boss, db, gw, monkeypatch, owner_alerts):
    _, oid = _staff(boss, db, gw, monkeypatch)
    boss.put(f"/api/admin/admins/{oid}/sections", json={"sections": ["clients", "finance", "api"]}, headers=H)
    owner_alerts.clear()
    assert boss.post(f"/api/admin/admins/{oid}/disable", headers=H).status_code == 200
    assert owner_alerts == []  # отключение защитное: без оповещения
    assert boss.post(f"/api/admin/admins/{oid}/enable", headers=H).status_code == 200
    assert owner_alerts == [alerts.ADMIN_ENABLED_TEXT % (2, "нет")]
    boss.post(f"/api/admin/admins/{oid}/disable", headers=H)
    owner_alerts.clear()
    age(db, 11)
    assert boss.post(f"/api/admin/admins/{oid}/enable", headers=H).status_code == 200
    assert owner_alerts == [alerts.ADMIN_ENABLED_TEXT % (2, "да")]  # давний вход виден владельцу в оповещении


def test_alert_on_opening_sections_with_money_and_keys(boss, db, gw, monkeypatch, owner_alerts):
    _, oid = _staff(boss, db, gw, monkeypatch)
    url = f"/api/admin/admins/{oid}/sections"

    def put(*sections):
        owner_alerts.clear()
        assert boss.put(url, json={"sections": list(sections)}, headers=H).status_code == 200
        return owner_alerts

    assert put("clients") == []  # разделы по умолчанию и их снятие не опасны
    assert put("clients", "finance", "ai_keys", "articles") == [alerts.ADMIN_SECTIONS_TEXT % "Ключи ИИ, ДДС и финансы"]
    assert put("clients", "finance", "ai_keys", "articles") == []  # без изменений
    assert put("clients", "finance") == []  # снятие защитное
    assert put("clients", "finance", "tariffs") == [alerts.ADMIN_SECTIONS_TEXT % "Создание тарифов"]
    assert not any("olga" in t for t in owner_alerts)


def test_alert_when_signup_opens_for_everyone(boss, db, owner_alerts):
    def put(mode):
        owner_alerts.clear()
        assert boss.put("/api/admin/signup", json={"mode": mode}, headers=H).status_code == 200
        return owner_alerts

    assert put("allowlist") == []
    assert put("open") == [alerts.SIGNUP_OPEN_TEXT]
    assert put("open") == []  # уже открыта
    assert put("closed") == []


def test_alert_thread_that_cannot_start_does_not_break_action(boss, db, monkeypatch):
    def no_threads(self):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(alerts, "send_async", REAL_SEND_ASYNC)
    monkeypatch.setattr(alerts.threading, "Thread", type("T", (threading.Thread,), {"start": no_threads}))
    assert boss.put("/api/admin/signup", json={"mode": "open"}, headers=H).status_code == 200


def test_reopening_signup_waits_for_the_concurrent_close(boss, db, owner_alerts):
    assert boss.put("/api/admin/signup", json={"mode": "open"}, headers=H).status_code == 200
    owner_alerts.clear()
    with session_factory()() as other, ThreadPoolExecutor(1) as pool:
        other.execute(text("SELECT pg_advisory_xact_lock(hashtext('signup_mode'))"))  # чужая замена в полете
        other.execute(text("UPDATE platform_setting SET value = 'closed' WHERE key = 'signup_mode'"))
        again = pool.submit(boss.put, "/api/admin/signup", json={"mode": "open"}, headers=H)
        with pytest.raises(TimeoutError):
            again.result(timeout=1)
        other.commit()
        assert again.result(timeout=10).status_code == 200
    assert owner_alerts == [alerts.SIGNUP_OPEN_TEXT]


def test_telegram_failure_does_not_break_dangerous_action(boss, db, monkeypatch):
    called = threading.Event()

    def broken(text, *a, **k):
        called.set()
        raise RuntimeError("Telegram не отвечает")

    monkeypatch.setattr(alerts, "send", broken)
    monkeypatch.setattr(alerts, "send_async", REAL_SEND_ASYNC)
    monkeypatch.setattr(threading, "excepthook", lambda args: None)  # сбой в потоке ожидаем
    assert boss.put("/api/admin/signup", json={"mode": "open"}, headers=H).status_code == 200
    assert called.wait(5)


def test_paid_only_blocks_public_and_listed_signup_but_keeps_team(boss, gw, monkeypatch):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    assert boss.put("/api/admin/signup", json={"mode": "open"}, headers=H).status_code == 200
    assert boss.post("/api/admin/signup/allowlist", json={"login": "anna"}, headers=H).status_code == 201
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    assert boss.get("/api/admin/signup").json()["paid_only"] is True
    assert boss.put("/api/admin/signup", json={"mode": "open"}, headers=H).status_code == 403
    assert errors(login_as(gw, "201", "petr")[1]) == ["signup_closed"]
    assert boss.put("/api/admin/signup", json={"mode": "allowlist"}, headers=H).status_code == 200
    assert errors(login_as(gw, "202", "anna")[1]) == ["signup_closed"]
    assert boss.post("/api/admin/signup/allowlist", json={"login": "maria"}, headers=H).status_code == 403
    assert boss.post("/api/admin/admins", json={"login": "olga"}, headers=H).status_code == 201
    olga, result = login_as(gw, "203", "olga")
    assert errors(result) is None and olga.get("/api/me").json()["platform_role"] == "admin"
