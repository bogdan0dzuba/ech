from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, TOKEN, begin, count, errors, sign_in, state_of
from sqlalchemy import delete, select

from echo_api import yandex_oauth as y
from echo_api.gateway import get_gateway
from echo_api.main import app
from echo_api.models import AppUser, Client, Consent, Membership, OAuthNonce, UserSession


def test_start_needs_consent_and_origin(web, db):
    for body in ({}, {"consent": False}, {"consent": "yes"}, {"consent": 1}, {"consent": None}):
        r = web.post("/auth/yandex/start", json=body, headers={"Origin": ORIGIN})
        assert r.status_code in (400, 422), body
        assert "set-cookie" not in r.headers
    assert web.get("/auth/yandex/start", params={"consent": "1"}).status_code == 405  # GET-ссылка согласия не дает
    no_origin = web.post("/auth/yandex/start", json={"consent": True})
    evil = web.post("/auth/yandex/start", json={"consent": True}, headers={"Origin": "https://evil.example"})
    assert no_origin.status_code == 403 and evil.status_code == 403
    assert count(db, OAuthNonce) == 0


def test_start_returns_yandex_url_with_all_scopes(web, db):
    r = web.post("/auth/yandex/start", json={"consent": True}, headers={"Origin": ORIGIN})
    u = urlparse(r.json()["url"])
    q = parse_qs(u.query)
    assert u.netloc == "oauth.yandex.ru" and u.path == "/authorize"
    assert q["redirect_uri"] == ["https://api.echo-ai.tech/auth/yandex/callback"]
    assert q["scope"] == ["login:info metrika:read webmaster:hostinfo webmaster:verify"]
    cookies = r.headers.get_list("set-cookie")
    assert len(cookies) == 2 and all("HttpOnly" in c and "samesite=lax" in c.lower() for c in cookies)
    assert count(db, OAuthNonce) == 0  # /start ничего не пишет в базу


def test_first_login_creates_user_client_membership_consents(web, db, gw):
    r = sign_in(web)
    assert r.status_code == 302 and r.headers["location"] == ORIGIN + "/"
    assert gw.exchanged == ["code-1"]
    user = db.scalar(select(AppUser))
    assert (user.yandex_uid, user.yandex_login, user.platform_role) == ("1001", "ivan", "client")
    member = db.scalar(select(Membership))
    assert member.user_id == user.id and member.role == "owner"
    assert db.get(Client, member.client_id).name == "Иван"
    kinds = {c.kind for c in db.scalars(select(Consent))}
    assert kinds == {"pd", "offer"}
    me = web.get("/api/me")
    assert me.status_code == 200
    body = me.json()
    assert body["user"]["yandex_login"] == "ivan" and body["membership_role"] == "owner"
    assert body["user"]["email"] is None and body["user"]["yandex_linked"] is True
    assert body["platform_role"] == "client"
    assert set(body["user"]) == {"id", "display_name", "yandex_login", "email", "yandex_linked", "yandex_email"}
    assert [c["status"] for c in body["connections"]] == ["connected"]


def test_new_client_needs_offer(web, db, gw):
    r = sign_in(web, offer=False)
    assert errors(r) == ["offer_required"] and "echo_session" not in str(r.headers)
    assert [count(db, m) for m in (AppUser, Client, Membership, Consent)] == [0, 0, 0, 0]
    begin(web)  # отметку поставили, потом сняли и начали вход заново: прежняя отметка не действует
    assert errors(sign_in(web, offer=False)) == ["offer_required"]
    assert errors(sign_in(web)) is None and count(db, AppUser) == 1


def test_offer_mark_does_not_outlive_the_return_from_yandex(web, db, gw):
    """Отметка об оферте нужна на один вход: следующий новый человек в том же браузере принимает условия сам."""
    assert errors(sign_in(web)) is None
    assert "echo_offer" not in {c.name for c in web.cookies.jar}


def test_existing_client_logs_in_without_offer(web, db, gw):
    sign_in(web)
    db.execute(delete(Consent).where(Consent.kind == "offer"))
    db.commit()
    assert errors(sign_in(web, offer=False)) is None
    assert [c.kind for c in db.scalars(select(Consent))] == ["pd"]


def test_second_login_reuses_user_and_does_not_duplicate(web, db, gw):
    sign_in(web)
    gw.info = y.YandexUser("1001", "ivan2", "Иван П.")
    sign_in(web, "code-2")
    assert count(db, AppUser) == 1 and count(db, Client) == 1 and count(db, Consent) == 2
    # повторный вход того же человека в том же браузере закрывает прежнюю сессию (account_switch.after_login)
    assert count(db, UserSession) == 1
    other = TestClient(app, follow_redirects=False)  # другое устройство: прежние сессии не трогаются
    sign_in(other, "code-3")
    assert count(db, UserSession) == 2
    assert db.scalar(select(AppUser)).yandex_login == "ivan2"


def test_replay_with_original_cookies_rejected(web, db, gw):
    state = state_of(begin(web))
    saved = {c.name: c.value for c in web.cookies.jar}
    web.get("/auth/yandex/callback", params={"code": "c", "state": state})
    replay = TestClient(app, follow_redirects=False)
    for k, v in saved.items():
        replay.cookies.set(k, v, path="/auth/yandex")
    r = replay.get("/auth/yandex/callback", params={"code": "c", "state": state})
    assert errors(r) == ["oauth_failed"]
    assert len(gw.exchanged) == 1 and count(db, UserSession) == 1


@pytest.mark.parametrize("mutate", ["state", "no_cookies", "no_state", "no_code"])
def test_bad_callbacks_do_not_call_yandex(web, db, gw, mutate):
    state = state_of(begin(web))
    params = {"code": "c", "state": state}
    if mutate == "state":
        params["state"] = state[:-3] + "AAA"
    elif mutate == "no_state":
        params.pop("state")
    elif mutate == "no_code":
        params.pop("code")
    client = web if mutate != "no_cookies" else TestClient(app, follow_redirects=False)
    r = client.get("/auth/yandex/callback", params=params)
    assert errors(r) == ["oauth_failed"] and gw.exchanged == []
    assert count(db, AppUser) == 0 and count(db, UserSession) == 0


def test_user_denied(web, db, gw):
    state = state_of(begin(web))
    r = web.get("/auth/yandex/callback", params={"error": "access_denied", "state": state})
    assert errors(r) == ["denied"] and gw.exchanged == []


def test_yandex_failure_gives_generic_error(web, db, gw):
    gw.fail = y.OAuthError("Яндекс OAuth HTTP 500")
    r = sign_in(web)
    assert errors(r) == ["oauth_failed"]
    assert count(db, AppUser) == 0


def test_consent_version_change_between_steps(web, db, gw, monkeypatch):
    state = state_of(begin(web))
    monkeypatch.setenv("ECHO_CONSENT_VERSION", "2027-01-01")
    r = web.get("/auth/yandex/callback", params={"code": "c", "state": state})
    assert errors(r) == ["oauth_failed"] and gw.exchanged == []


def test_signup_modes(web, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SIGNUP", "closed")
    assert errors(sign_in(web)) == ["signup_closed"]
    monkeypatch.setenv("ECHO_SIGNUP", "allowlist")
    monkeypatch.setenv("ECHO_SIGNUP_ALLOWLIST", "someone, IVAN")
    assert sign_in(web).headers["location"] == ORIGIN + "/"
    # уже зарегистрированный входит и при закрытой регистрации
    monkeypatch.setenv("ECHO_SIGNUP", "closed")
    assert sign_in(web, "c2").headers["location"] == ORIGIN + "/"
    gw.info = y.YandexUser("2002", "petr", "Петр")
    assert errors(sign_in(web, "c3")) == ["signup_closed"]
    assert count(db, AppUser) == 1


def test_unknown_signup_value_is_closed(web, db, monkeypatch):
    monkeypatch.setenv("ECHO_SIGNUP", "OPEN ")  # лишний пробел и регистр допустимы
    assert sign_in(web).headers["location"] == ORIGIN + "/"
    monkeypatch.setenv("ECHO_SIGNUP", "everyone")
    web.cookies.clear()
    gw = app.dependency_overrides[get_gateway]()
    gw.info = y.YandexUser("3003", "new", "Новый")
    assert errors(sign_in(web)) == ["signup_closed"]


def test_disabled_user_cannot_sign_in_or_use_session(web, db):
    sign_in(web)
    assert web.get("/api/me").status_code == 200
    user = db.scalar(select(AppUser))
    from echo_api.models import now

    user.disabled_at = now()
    db.commit()
    assert web.get("/api/me").status_code == 401  # действует сразу
    web.cookies.clear()
    assert errors(sign_in(web, "c2")) == ["disabled"]


def test_session_cookie_properties_and_storage(web, db):
    r = sign_in(web)
    cookie = next(c for c in r.headers.get_list("set-cookie") if c.startswith("echo_session="))
    assert "HttpOnly" in cookie and "samesite=lax" in cookie.lower() and "Path=/;" in cookie + ";"
    raw = cookie.split("=", 1)[1].split(";", 1)[0]
    stored = db.scalar(select(UserSession))
    assert stored.token_hash != raw.encode() and len(stored.token_hash) == 32
    assert raw not in str(stored.token_hash)


def test_no_tokens_leak_in_responses(web, db):
    r = sign_in(web)
    everything = str(r.headers) + r.text + str(web.get("/api/me").headers) + web.get("/api/me").text
    assert TOKEN not in everything and "REFRESH-TOKEN" not in everything
    assert count(db, AppUser) == 1


def test_me_requires_session_and_expires(web, db):
    assert web.get("/api/me").status_code == 401
    sign_in(web)
    sess = db.scalar(select(UserSession))
    from datetime import timedelta

    from echo_api.models import now

    sess.expires_at = now() - timedelta(seconds=1)
    db.commit()
    assert web.get("/api/me").status_code == 401
    assert count(db, UserSession) == 0


def test_garbage_session_cookie(web, db):
    web.cookies.set("echo_session", "nonsense")
    assert web.get("/api/me").status_code == 401


def test_logout_needs_origin_and_deletes_session(web, db):
    sign_in(web)
    assert web.post("/auth/logout").status_code == 403
    assert web.post("/auth/logout", headers={"Origin": "https://evil.example"}).status_code == 403
    assert count(db, UserSession) == 1
    assert web.post("/auth/logout", headers={"Origin": ORIGIN}).status_code == 204
    assert count(db, UserSession) == 0
    assert web.get("/api/me").status_code == 401


def test_cors_allows_only_cabinet_origin(web):
    ok = web.options(
        "/api/me",
        headers={"Origin": ORIGIN, "Access-Control-Request-Method": "GET"},
    )
    assert ok.headers.get("access-control-allow-origin") == ORIGIN
    assert ok.headers.get("access-control-allow-credentials") == "true"
    bad = web.options(
        "/api/me",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
    )
    assert "access-control-allow-origin" not in bad.headers


def test_auth_and_api_not_cached(web, db):
    sign_in(web)
    assert web.get("/api/me").headers["cache-control"] == "no-store"
    r = web.post("/auth/yandex/start", json={"consent": True}, headers={"Origin": ORIGIN})
    assert r.headers["cache-control"] == "no-store"


def test_users_see_only_their_client(web, db, gw):
    sign_in(web)
    a = web.get("/api/me").json()
    gw.info = y.YandexUser("2002", "petr", "Петр")
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    b = other.get("/api/me").json()
    assert a["client"]["id"] != b["client"]["id"] and a["user"]["id"] != b["user"]["id"]
    assert web.get("/api/me").json()["client"]["id"] == a["client"]["id"]


def test_role_is_read_from_database_on_each_request(web, db):
    sign_in(web)
    assert web.get("/api/me").json()["platform_role"] == "client"
    user = db.scalar(select(AppUser))
    user.platform_role = "admin"
    db.commit()
    assert web.get("/api/me").json()["platform_role"] == "admin"


def test_flood_of_start_requests_does_not_block_login(web, db):
    for _ in range(60):
        assert web.post("/auth/yandex/start", json={"consent": True}, headers={"Origin": ORIGIN}).status_code == 200
    assert count(db, OAuthNonce) == 0
    assert sign_in(web).headers["location"] == ORIGIN + "/"
    assert count(db, OAuthNonce) == 1  # строка только после успешной проверки state


def test_users_without_client_get_403_and_no_cookie_loss(web, db):
    from datetime import timedelta

    from echo_api.models import Membership, now

    sign_in(web)
    db.query(Membership).delete()
    sess = db.scalar(select(UserSession))
    sess.last_seen_at = now() - timedelta(hours=2)
    db.commit()
    r = web.get("/api/me")
    assert r.status_code == 403 and "set-cookie" not in r.headers


def test_nonce_store_is_one_time_and_cleans_up(db):
    from datetime import timedelta

    from echo_api.auth_service import DbNonceStore
    from echo_api.models import now

    store = DbNonceStore(db)
    ts = int(now().timestamp())
    store.add("n1", ts + 600)  # ничего не пишет
    assert count(db, OAuthNonce) == 0
    assert store.consume("n1", ts, ts + 600) is True
    assert store.consume("n1", ts, ts + 600) is False  # повтор
    assert store.consume("n2", ts + 700, ts + 600) is False  # просрочен: не записывается
    assert count(db, OAuthNonce) == 1
    db.add(OAuthNonce(nonce="fresh-expired", expires_at=now() - timedelta(seconds=3)))  # запас очистки 10 секунд
    db.add(OAuthNonce(nonce="old", expires_at=now() - timedelta(minutes=1)))
    db.commit()
    assert store.consume("n3", ts, ts + 600) is True
    assert {n.nonce for n in db.scalars(select(OAuthNonce))} == {"n1", "n3", "fresh-expired"}


def test_signup_is_closed_by_default(web, db, monkeypatch):
    monkeypatch.delenv("ECHO_SIGNUP")
    assert errors(sign_in(web)) == ["signup_closed"]


def test_session_has_absolute_lifetime(web, db):
    from datetime import timedelta

    from echo_api.models import now

    sign_in(web)
    sess = db.scalar(select(UserSession))
    sess.created_at = now() - timedelta(days=89, hours=23)
    sess.last_seen_at = now() - timedelta(hours=2)
    db.commit()
    r = web.get("/api/me")  # продление упирается в 90 дней от создания
    assert r.status_code == 200 and "Max-Age=" in r.headers["set-cookie"]
    left = int(r.headers["set-cookie"].split("Max-Age=")[1].split(";")[0])
    assert 0 < left <= 3600
    db.refresh(sess)
    sess.created_at = now() - timedelta(days=91)
    db.commit()
    assert web.get("/api/me").status_code == 401
    assert count(db, UserSession) == 0


def test_service_runs_without_access_log():
    from echo_api.__main__ import server_options

    opts = server_options()
    assert opts["access_log"] is False and opts["host"] == "127.0.0.1"


def test_session_cookie_is_renewed_with_database_expiry(web, db):
    from datetime import timedelta

    from echo_api.models import now

    sign_in(web)
    first = web.get("/api/me")
    assert "set-cookie" not in first.headers  # свежая сессия не продлевается на каждый запрос
    sess = db.scalar(select(UserSession))
    sess.last_seen_at = now() - timedelta(hours=2)
    sess.expires_at = now() + timedelta(days=1)
    db.commit()
    renewed = web.get("/api/me")
    cookie = renewed.headers["set-cookie"]
    assert cookie.startswith("echo_session=")
    assert 2591000 < int(cookie.split("Max-Age=")[1].split(";")[0]) <= 2592000
    db.refresh(sess)
    assert sess.expires_at > now() + timedelta(days=29)


def test_expired_sessions_are_purged_at_login(web, db):
    from datetime import timedelta

    from echo_api.models import now

    sign_in(web)
    sess = db.scalar(select(UserSession))
    sess.expires_at = now() - timedelta(days=1)
    db.commit()
    web.cookies.clear()
    sign_in(web, "c2")
    assert count(db, UserSession) == 1


def test_consent_version_is_validated_at_startup(monkeypatch):
    from echo_api.config import get_settings

    for bad in ("", "x" * 33, "a|b"):
        monkeypatch.setenv("ECHO_CONSENT_VERSION", bad)
        with pytest.raises(ValueError):
            get_settings()


def test_concurrent_first_login_is_retried(web, db, gw, monkeypatch):
    """Параллельный первый вход: первая фиксация падает на уникальности, повтор находит созданного."""
    from sqlalchemy.exc import IntegrityError

    from echo_api import auth_service

    real_commit = db.commit
    calls = {"n": 0}

    def flaky_commit():
        calls["n"] += 1
        if calls["n"] == 1:
            raise IntegrityError("x", {}, dup)
        return real_commit()

    dup = Exception("dup")
    dup.sqlstate = "23505"  # как у psycopg: повторяем только совпадение ключа
    settings = auth_service.Settings("https://a", False, "open", frozenset(), "v1", 30)
    monkeypatch.setattr(db, "commit", flaky_commit)
    user = auth_service.sign_in(db, gw.info, settings, offer=True)
    assert user.yandex_uid == "1001" and count(db, AppUser) == 1
