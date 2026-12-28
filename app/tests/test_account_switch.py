"""Смена аккаунта в браузере (docs/ACCOUNT-SWITCH.md, account_switch).

Инварианты: аккаунты не связываются и не объединяются; у каждой сессии свой срок и свое окно свежего входа, смена их
не продлевает и не освежает; ключ записи работает только с cookie своего браузера; режим поддержки и выбор проекта в
другой аккаунт не переходят; список не отдает адреса и логины целиком; вкладка под прежним аккаунтом получает 409.
"""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, count, sign_in
from sqlalchemy import select, update

from echo_api import account_switch as acc
from echo_api import yandex_oauth as y
from echo_api.email_routes import get_mailer
from echo_api.main import app
from echo_api.models import AppUser, Membership, PlatformAuditLog, SupportSession, UserSession, now

H = {"Origin": ORIGIN}


class Mailbox:
    def __init__(self):
        self.sent = []

    def __call__(self, to, subject, text, html=None):
        self.sent.append((to, subject, text))

    def code(self, to):
        for addr, _, text in reversed(self.sent):
            if addr == to:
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


def email_login(client, box, email):
    assert client.post("/auth/email/start", json={"email": email, "consent": True}, headers=H).status_code == 200
    r = client.post("/auth/email/verify", json={"code": box.code(email), "offer": True}, headers=H)
    assert r.status_code == 200, r.text
    return r


def yandex_login(client, gw, uid, login, name, code="code-1"):
    gw.info = y.YandexUser(uid, login, name)
    r = sign_in(client, code)
    assert r.status_code == 302 and "auth_error" not in r.headers["location"], r.headers.get("location")
    return r


def me(client, **headers):
    return client.get("/api/me", headers=headers)


def listing(client):
    r = client.get("/auth/accounts")
    assert r.status_code == 200, r.text
    return r.json()["accounts"]


def other_key(client):
    return next(a["key"] for a in listing(client) if not a["current"])


def two_accounts(web, gw, box):
    """Владелец: суперадмин по Яндекс ID и клиентский аккаунт по почте в одном браузере."""
    yandex_login(web, gw, "1001", "ivan", "Иван")
    email_login(web, box, "client@mail.ru")


def test_second_login_keeps_first_account_without_linking(web, gw, box, db):
    two_accounts(web, gw, box)
    assert me(web).json()["user"]["email"] == "client@mail.ru"
    items = listing(web)
    assert [a["current"] for a in items] == [True, False]
    assert count(db, AppUser) == 2 and count(db, UserSession) == 2  # два аккаунта, не слиты
    users = db.scalars(select(AppUser)).all()
    assert {u.email for u in users} == {None, "client@mail.ru"}  # почта не привязалась к Яндекс-аккаунту
    assert count(db, Membership) == 2  # и проекты не стали общими


def test_listing_masks_addresses_and_logins(web, gw, box):
    two_accounts(web, gw, box)
    text = web.get("/auth/accounts").text
    assert "client@mail.ru" not in text and "mail.ru" not in text and "ivan" not in text
    items = listing(web)
    assert items[0]["hint"] == "c•••@m•••.ru" and items[0]["name"] is None  # имя по умолчанию это часть адреса
    assert items[1]["hint"] == "iv•••" and items[1]["name"] == "Иван"
    assert {a["method"] for a in items} == {"email", "yandex"}
    assert all("token" not in a and len(a["key"]) == 20 for a in items)


def test_switch_without_code_and_back(web, gw, box, db):
    two_accounts(web, gw, box)
    sessions = count(db, UserSession)
    r = web.post("/auth/switch", json={"key": other_key(web)}, headers=H)
    assert (r.status_code, r.json()) == (200, {"ok": True})
    assert me(web).json()["user"]["yandex_login"] == "ivan"
    assert count(db, UserSession) == sessions  # новой сессии нет: та же, что выдал вход
    assert web.post("/auth/switch", json={"key": other_key(web)}, headers=H).status_code == 200
    assert me(web).json()["user"]["email"] == "client@mail.ru"
    assert db.scalar(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "account.switch")) == {}


def test_switch_does_not_refresh_freshness_or_extend_session(web, gw, box, db):
    """Опасные действия требуют свежего входа именно этого аккаунта: смена не освежает старую сессию."""
    yandex_login(web, gw, "1001", "ivan", "Иван")
    old = now() - timedelta(hours=3)
    db.execute(update(UserSession).values(created_at=old, last_seen_at=old, mfa_at=old))
    db.commit()
    before = db.execute(select(UserSession.id, UserSession.expires_at)).one()
    email_login(web, box, "client@mail.ru")
    listing(web)  # чтение списка тоже ничего не продлевает
    web.post("/auth/switch", json={"key": other_key(web)}, headers=H)
    db.expire_all()
    row = db.scalar(select(UserSession).where(UserSession.id == before.id))
    assert (row.created_at, row.mfa_at, row.expires_at) == (old, old, before.expires_at)


def test_unknown_or_foreign_key_does_nothing(web, gw, box, db):
    two_accounts(web, gw, box)
    key = other_key(web)
    stranger = TestClient(app, follow_redirects=False)  # другой браузер знает ключ, но не cookie
    yandex_login(stranger, gw, "3003", "petr", "Петр", "code-3")
    r = stranger.post("/auth/switch", json={"key": key}, headers=H)
    assert (r.status_code, r.json()) == (404, {"error": "account_not_found"})
    assert me(stranger).json()["user"]["yandex_login"] == "petr"
    for bad in ("0" * 20, "x", "", "A" * 400):
        assert web.post("/auth/switch", json={"key": bad}, headers=H).status_code in (404, 422)
    assert me(web).json()["user"]["email"] == "client@mail.ru"


def test_switch_and_logout_browser_need_cabinet_origin(web, gw, box):
    two_accounts(web, gw, box)
    key = other_key(web)
    evil = {"Origin": "https://evil.example"}
    assert web.post("/auth/switch", json={"key": key}, headers=evil).status_code == 403
    assert web.post("/auth/switch", json={"key": key}).status_code == 403
    assert web.post("/auth/logout-browser", headers=evil).status_code == 403
    assert me(web).json()["user"]["email"] == "client@mail.ru"


def test_logout_keeps_other_accounts_and_offers_them(web, gw, box, db):
    two_accounts(web, gw, box)
    assert web.post("/auth/logout", headers=H).status_code == 204
    assert me(web).status_code == 401
    items = listing(web)
    assert len(items) == 1 and items[0]["current"] is False and items[0]["hint"] == "iv•••"
    assert web.post("/auth/switch", json={"key": items[0]["key"]}, headers=H).status_code == 200
    assert me(web).json()["user"]["yandex_login"] == "ivan"


def test_logout_browser_ends_every_account_here_but_not_other_devices(web, gw, box, db):
    two_accounts(web, gw, box)
    phone = TestClient(app, follow_redirects=False)  # Яндекс-аккаунт на другом устройстве
    yandex_login(phone, gw, "1001", "ivan", "Иван", "code-9")
    r = web.post("/auth/logout-browser", headers=H)
    assert (r.status_code, r.json()) == (200, {"ok": True, "ended": 2})
    assert me(web).status_code == 401 and listing(web) == []
    assert me(phone).status_code == 200
    assert count(db, UserSession) == 1


def test_same_account_login_again_replaces_old_session(web, gw, box, db):
    two_accounts(web, gw, box)
    yandex_login(web, gw, "1001", "ivan", "Иван", "code-2")  # «Войти заново» тем же аккаунтом
    items = listing(web)
    assert [a["hint"] for a in items] == ["iv•••", "c•••@m•••.ru"]
    assert count(db, UserSession) == 2  # старая сессия Яндекс-аккаунта закрыта, а не висит в cookie


def test_at_most_five_accounts_oldest_closed(web, gw, box, db):
    for i in range(6):
        yandex_login(web, gw, str(5000 + i), "user%d" % i, "Человек %d" % i, "code-%d" % i)
    items = listing(web)
    assert len(items) == 5 and items[0]["hint"] == "us•••"
    assert count(db, UserSession) == 5  # самая старая закрыта на сервере, а не забыта


def test_disabled_or_expired_account_is_not_listed_or_switchable(web, gw, box, db):
    two_accounts(web, gw, box)
    key = other_key(web)
    db.execute(update(AppUser).where(AppUser.yandex_uid == "1001").values(disabled_at=now()))
    db.commit()
    assert len(listing(web)) == 1
    assert web.post("/auth/switch", json={"key": key}, headers=H).status_code == 404
    db.execute(update(AppUser).values(disabled_at=None))
    db.execute(update(UserSession).values(expires_at=now() - timedelta(seconds=1)))
    db.commit()
    assert listing(web) == []


def test_support_mode_does_not_follow_to_other_account(web, gw, box, db):
    yandex_login(web, gw, "1001", "ivan", "Иван")
    admin = db.scalar(select(AppUser).where(AppUser.yandex_uid == "1001"))
    admin.platform_role = "admin"
    client_id = db.scalar(select(Membership.client_id).where(Membership.user_id == admin.id))
    db.add(SupportSession(admin_user_id=admin.id, client_id=client_id, token_hash=b"s" * 32, reason="проверка",
                          created_at=now(), expires_at=now() + timedelta(minutes=30)))
    db.commit()
    r = email_login(web, box, "client@mail.ru")
    cookies = r.headers.get_list("set-cookie")
    assert any(c.startswith("echo_support=") and "Max-Age=0" in c for c in cookies)
    assert any(c.startswith("echo_project=") and "Max-Age=0" in c for c in cookies)
    db.expire_all()
    assert db.scalar(select(SupportSession.ended_at)) is not None
    reason = db.scalar(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "support.end"))
    assert reason["reason"] == "account_switch"


def test_tab_of_previous_account_gets_409(web, gw, box, db):
    two_accounts(web, gw, box)
    client_id = me(web).json()["user"]["id"]
    assert me(web, **{"X-Echo-Account": client_id}).status_code == 200
    web.post("/auth/switch", json={"key": other_key(web)}, headers=H)
    r = me(web, **{"X-Echo-Account": client_id})
    assert (r.status_code, r.json()) == (409, {"error": "account_changed"})
    r = web.put("/api/brief", json={}, headers={**H, "X-Echo-Account": client_id})
    assert r.status_code == 409  # запись «не в тот аккаунт» не проходит


def _super_admin(db, uid="1001"):
    user = db.scalar(select(AppUser).where(AppUser.yandex_uid == uid))
    user.platform_role = "super_admin"
    db.commit()
    return user


def _support_of(db, admin):
    client_id = db.scalar(select(Membership.client_id).where(Membership.user_id != admin.id))
    db.add(SupportSession(admin_user_id=admin.id, client_id=client_id, token_hash=b"s" * 32, reason="проверка",
                          created_at=now(), expires_at=now() + timedelta(minutes=30)))
    db.commit()


def test_admin_and_totp_tabs_of_previous_account_get_409(web, gw, box, db):
    """Приемка «сломай» PR 954, С1: вкладка админки под суперадмином после смены на клиента получает 409, а не 403."""
    two_accounts(web, gw, box)
    admin = _super_admin(db)
    web.post("/auth/switch", json={"key": other_key(web)}, headers=H)  # теперь суперадмин
    assert web.get("/api/admin/clients", headers={"X-Echo-Account": str(admin.id)}).status_code == 200
    web.post("/auth/switch", json={"key": other_key(web)}, headers=H)  # обратно на клиента
    stale = {"X-Echo-Account": str(admin.id)}
    assert web.get("/api/admin/clients", headers=stale).status_code == 409
    assert web.get("/api/account/totp", headers=stale).status_code == 409


def test_switch_from_admin_in_support_closes_support_and_cookies(web, gw, box, db):
    """Смена (не вход): суперадмин в режиме поддержки переключается на клиента."""
    two_accounts(web, gw, box)
    admin = _super_admin(db)
    _support_of(db, admin)
    web.post("/auth/switch", json={"key": other_key(web)}, headers=H)  # на суперадмина
    r = web.post("/auth/switch", json={"key": other_key(web)}, headers=H)  # с суперадмина на клиента
    cookies = r.headers.get_list("set-cookie")
    assert any(c.startswith("echo_support=") and "Max-Age=0" in c for c in cookies)
    assert any(c.startswith("echo_project=") and "Max-Age=0" in c for c in cookies)
    db.expire_all()
    assert db.scalar(select(SupportSession.ended_at)) is not None


def test_logout_browser_closes_support(web, gw, box, db):
    two_accounts(web, gw, box)
    _support_of(db, _super_admin(db))
    r = web.post("/auth/logout-browser", headers=H)
    assert any(c.startswith("echo_support=") and "Max-Age=0" in c for c in r.headers.get_list("set-cookie"))
    db.expire_all()
    assert db.scalar(select(SupportSession.ended_at)) is not None


def test_session_past_absolute_limit_is_not_listed(web, gw, box, db):
    two_accounts(web, gw, box)
    db.execute(update(UserSession).where(UserSession.method == "yandex")
               .values(created_at=now() - timedelta(days=400)))
    db.commit()
    assert len(listing(web)) == 1


def test_switch_to_second_session_of_same_person_closes_the_first(gw, box, db):
    """Две сессии одного человека в одном браузере (подброшенные cookie): смена оставляет одну, вторая закрыта."""
    first, second = TestClient(app, follow_redirects=False), TestClient(app, follow_redirects=False)
    yandex_login(first, gw, "1001", "ivan", "Иван", "code-1")
    yandex_login(second, gw, "1001", "ivan", "Иван", "code-2")
    a1, a2 = first.cookies.get("echo_session"), second.cookies.get("echo_session")
    assert count(db, UserSession) == 2
    browser = TestClient(app, follow_redirects=False)
    browser.cookies.set("echo_session", a1, path="/")
    browser.cookies.set(acc.WALLET_COOKIE, a2, path="/auth")
    assert browser.post("/auth/switch", json={"key": acc.key_of(a2)}, headers=H).status_code == 200
    assert count(db, UserSession) == 1
    assert db.scalar(select(UserSession.token_hash)) == acc.svc.hash_token(a2)


def test_active_token_repeated_in_wallet_is_listed_once(web, gw, box):
    yandex_login(web, gw, "1001", "ivan", "Иван")
    web.cookies.set(acc.WALLET_COOKIE, web.cookies.get("echo_session"), path="/auth")
    assert [a["current"] for a in listing(web)] == [True]


def test_wallet_cookie_is_httponly_and_only_for_auth_paths(web, gw, box):
    yandex_login(web, gw, "1001", "ivan", "Иван")
    r = email_login(web, box, "client@mail.ru")
    wallet = [c for c in r.headers.get_list("set-cookie") if c.startswith(acc.WALLET_COOKIE + "=")]
    assert len(wallet) == 1
    assert "HttpOnly" in wallet[0] and "Path=/auth" in wallet[0] and "SameSite=lax" in wallet[0]


def test_garbage_wallet_cookie_is_ignored(web, gw, box):
    yandex_login(web, gw, "1001", "ivan", "Иван")
    web.cookies.set(acc.WALLET_COOKIE, "not a token.." + "x" * 3000, path="/auth")
    items = listing(web)
    assert len(items) == 1 and items[0]["current"] is True


def test_parse_limits():
    toks = ["a" * 43, "b" * 43, "a" * 43, "bad token", "c" * 43, "d" * 43, "e" * 43]
    assert acc.parse(".".join(toks)) == ["a" * 43, "b" * 43, "c" * 43, "d" * 43]
    assert acc.parse(None) == [] and acc.parse("") == []


def test_logout_from_tab_of_previous_account_does_not_end_current(web, gw, box, db):
    """Вкладка не успела перезагрузиться после смены аккаунта: ее «Выйти» не закрывает аккаунт, ставший текущим."""
    two_accounts(web, gw, box)
    client_id = me(web).json()["user"]["id"]
    web.post("/auth/switch", json={"key": other_key(web)}, headers=H)
    stale = {**H, "X-Echo-Account": client_id}
    assert web.post("/auth/logout", headers=stale).status_code == 409
    assert web.post("/auth/logout-all", headers=stale).status_code == 409
    assert me(web).json()["user"]["yandex_login"] == "ivan"
    assert count(db, UserSession) == 2
    yandex_id = me(web).json()["user"]["id"]
    assert web.post("/auth/logout", headers={**H, "X-Echo-Account": yandex_id}).status_code == 204


def test_switch_cookie_lives_no_longer_than_target_session(web, gw, box, db):
    """Cookie echo_session после смены живет не дольше сессии, на которую переключились: смена срок не продлевает."""
    two_accounts(web, gw, box)
    db.execute(update(UserSession).where(UserSession.method == "yandex").values(expires_at=now() + timedelta(days=2)))
    db.commit()
    r = web.post("/auth/switch", json={"key": other_key(web)}, headers=H)
    session_cookie = next(c for c in r.headers.get_list("set-cookie") if c.startswith("echo_session="))
    max_age = int(session_cookie.split("Max-Age=", 1)[1].split(";", 1)[0])
    assert 0 < max_age <= 2 * 86400
