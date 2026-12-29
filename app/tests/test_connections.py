import base64
import os
import uuid
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, TOKEN, begin, count, sign_in, state_of
from sqlalchemy import func, select, text, update

from echo_api import api_routes, crypto, wp_authorize
from echo_api import connections as conn_svc
from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import AppUser, Client, Connection, Membership, Site, SiteSetup, UserSession, now
from echo_api.yandex_api import ApiError, YandexApi, get_api, host_of

H = {"Origin": ORIGIN}


class FakeApi:
    def __init__(self):
        self.counters = [
            {"id": 11, "name": "Основной", "site": "example.ru"},
            {"id": 12, "name": "Чужой", "site": "other.ru"},
        ]
        self.hosts = [
            {"host_id": "https:example.ru:443", "url": "https://example.ru", "verified": True},
            {"host_id": "https:other.ru:443", "url": "https://other.ru", "verified": False},
        ]
        self.metrika_error = None
        self.webmaster_error = None
        self.tokens_seen = []
        self.visits = {}  # номер счетчика: {адрес: визиты} или код ошибки ApiError
        self.visits_asked = []

    def metrika_table(self, token, counter_id, dimensions, metrics, date_from, date_to, filters=None, **page):
        assert (dimensions, metrics) == (["ym:s:startURLDomain"], ["ym:s:visits"])
        assert token
        self.visits_asked.append(counter_id)
        hosts = self.visits.get(counter_id, {})
        if isinstance(hosts, str):
            raise ApiError(hosts)
        rows = [{"dims": [{"id": h, "name": h}], "values": [n]} for h, n in hosts.items()]
        return {"rows": rows, "total_rows": len(rows), "totals": [sum(hosts.values())], "sampled": False}

    def metrika_counters(self, token):
        self.tokens_seen.append(token)
        if self.metrika_error:
            raise ApiError(self.metrika_error)
        return [dict(c) for c in self.counters]

    def webmaster_hosts(self, token):
        self.tokens_seen.append(token)
        if self.webmaster_error:
            raise ApiError(self.webmaster_error)
        return [dict(h) for h in self.hosts]


@pytest.fixture
def api():
    a = FakeApi()
    app.dependency_overrides[get_api] = lambda: a
    yield a


# ---- шифрование -----------------------------------------------------------------------------

def test_crypto_roundtrip_and_binding(env):
    blob = crypto.encrypt("secret-token", "client-1", "yandex", "access")
    assert b"secret-token" not in blob
    assert crypto.decrypt(blob, "client-1", "yandex", "access") == "secret-token"
    for args in (("client-2", "yandex", "access"), ("client-1", "yandex", "refresh"), ("client-1", "other", "access")):
        with pytest.raises(crypto.CryptoError):
            crypto.decrypt(blob, *args)  # шифртекст не переносится в чужую строку или поле
    assert crypto.encrypt("secret-token", "client-1", "yandex", "access") != blob  # nonce случайный


def test_crypto_refuses_missing_or_bad_key(env, monkeypatch):
    for bad in ("", "short", "A" * 44, "!!!"):
        monkeypatch.setenv("TOKEN_ENC_KEY", bad)
        with pytest.raises(crypto.CryptoError):
            crypto.encrypt("x", "c", "yandex", "access")
    monkeypatch.delenv("TOKEN_ENC_KEY")
    with pytest.raises(crypto.CryptoError):
        crypto.encrypt("x", "c", "yandex", "access")


def test_crypto_wrong_key_and_garbage(env, monkeypatch):
    blob = crypto.encrypt("t", "c", "yandex", "access")
    monkeypatch.setenv("TOKEN_ENC_KEY", base64.urlsafe_b64encode(b"\x01" * 32).decode().rstrip("="))
    for bad in (blob, b"", b"\x02" + blob[1:], blob[:20]):
        with pytest.raises(crypto.CryptoError):
            crypto.decrypt(bad, "c", "yandex", "access")


# ---- токены при входе -----------------------------------------------------------------------

def stored_bytes(db):
    c = db.scalar(select(Connection))
    return (c.access_token_enc or b"") + (c.refresh_token_enc or b"")


def test_login_stores_encrypted_tokens(web, db, gw):
    sign_in(web)
    c = db.scalar(select(Connection))
    assert c.status == "active" and c.provider_uid == "1001"
    assert TOKEN.encode() not in stored_bytes(db) and b"REFRESH-TOKEN" not in stored_bytes(db)
    raw = db.execute(text("SELECT access_token_enc::text, refresh_token_enc::text, scopes FROM connection")).first()
    assert TOKEN not in "".join(raw)
    assert crypto.decrypt(c.access_token_enc, c.client_id, "yandex", "access") == TOKEN
    me = web.get("/api/me")
    assert me.json()["connections"][0]["status"] == "connected"
    assert TOKEN not in me.text and "REFRESH-TOKEN" not in me.text


def test_login_with_only_login_scope_stores_nothing(web, db, gw):
    gw.scope = "login:info"
    sign_in(web)
    assert count(db, Connection) == 0
    assert web.get("/api/me").json()["connections"] == []


def test_login_with_partial_analytics_marks_needs_action(web, db, gw):
    gw.scope = "login:info metrika:read"
    sign_in(web)
    assert db.scalar(select(Connection)).status == "needs_action"


def test_login_survives_missing_encryption_key(web, db, gw, monkeypatch):
    monkeypatch.delenv("TOKEN_ENC_KEY")
    r = sign_in(web)
    assert parse_qs(urlparse(r.headers["location"]).query) == {"connect_error": ["storage"]}
    assert web.get("/api/me").status_code == 200 and count(db, Connection) == 0


# ---- подключение отдельным потоком ------------------------------------------------------------

def connect_start(web):
    r = web.post("/api/connections/yandex/start", headers=H)
    assert r.status_code == 200, r.text
    return r.json()["url"]


def test_connect_flow_attaches_other_yandex_account_without_changing_login(web, db, gw):
    gw.scope = "login:info"
    sign_in(web)  # вошли аккаунтом без аналитики
    before = web.get("/api/me").json()
    gw.scope = "login:info metrika:read webmaster:hostinfo"
    gw.info = y.YandexUser("9009", "analytics-account", "Аналитика")
    url = connect_start(web)
    assert parse_qs(urlparse(url).query)["scope"] == ["login:info metrika:read webmaster:hostinfo webmaster:verify"]
    r = web.get("/auth/yandex/callback", params={"code": "c2", "state": state_of(url)})
    assert parse_qs(urlparse(r.headers["location"]).query) == {"connected": ["1"]}
    after = web.get("/api/me").json()
    assert after["user"]["id"] == before["user"]["id"] and after["user"]["yandex_login"] == "ivan"
    assert count(db, AppUser) == 1
    c = db.scalar(select(Connection))
    assert c.provider_uid == "9009" and c.status == "active"


def test_connect_flow_errors(web, db, gw):
    sign_in(web)
    gw.scope = "login:info metrika:read"
    url = connect_start(web)
    r = web.get("/auth/yandex/callback", params={"code": "c", "state": state_of(url)})
    assert parse_qs(urlparse(r.headers["location"]).query) == {"connect_error": ["scopes_missing"]}
    url = connect_start(web)
    r = web.get("/auth/yandex/callback", params={"error": "access_denied", "state": state_of(url)})
    assert parse_qs(urlparse(r.headers["location"]).query) == {"connect_error": ["denied"]}


def test_connect_does_not_accept_the_former_shared_cookie(web, db, gw):
    """Решение 1897: номер попытки читается только из cookie своего проекта, прежняя общая ничего не значит."""
    sign_in(web)
    state = state_of(connect_start(web))
    [name] = [c.name for c in web.cookies.jar if c.name.startswith("echo_oauth_nonce_")]
    nonce = web.cookies.get(name, path="/auth/yandex")
    web.cookies.delete(name)
    web.cookies.set("echo_oauth_nonce", nonce, path="/auth/yandex")
    gw.exchanged.clear()
    r = web.get("/auth/yandex/callback", params={"code": "c", "state": state})
    assert parse_qs(urlparse(r.headers["location"]).query) == {"connect_error": ["oauth_failed"]}
    assert gw.exchanged == []


def test_connect_state_cannot_be_used_without_or_with_other_session(web, db, gw):
    sign_in(web)
    state = state_of(connect_start(web))
    [name] = [c.name for c in web.cookies.jar if c.name.startswith("echo_oauth_nonce_")]  # своя у проекта
    nonce = web.cookies.get(name, path="/auth/yandex")
    # без сессии
    anon = TestClient(app, follow_redirects=False)
    anon.cookies.set(name, nonce, path="/auth/yandex")
    r = anon.get("/auth/yandex/callback", params={"code": "c", "state": state})
    assert parse_qs(urlparse(r.headers["location"]).query) == {"connect_error": ["session_expired"]}
    # чужая сессия (другой клиент) с тем же state и nonce
    gw.info = y.YandexUser("2002", "petr", "Петр")
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    other.cookies.set(name, nonce, path="/auth/yandex")
    gw.exchanged.clear()
    r = other.get("/auth/yandex/callback", params={"code": "c", "state": state})
    assert parse_qs(urlparse(r.headers["location"]).query) == {"connect_error": ["oauth_failed"]}
    assert gw.exchanged == []
    assert count(db, Connection) == 2  # у Петра только его собственный при входе, чужой state ничего не добавил


def test_connect_start_requires_session_and_origin(web, db, gw):
    assert web.post("/api/connections/yandex/start", headers=H).status_code == 401
    sign_in(web)
    assert web.post("/api/connections/yandex/start").status_code == 403


# ---- поиск счетчиков и сайтов -------------------------------------------------------------------

def test_discover_finds_and_suggests(web, db, gw, api):
    sign_in(web)
    site = {"url": "https://www.Example.ru/page?x=1", "engine": "tilda"}
    assert web.put("/api/site", json=site, headers=H).status_code == 200
    r = web.post("/api/connections/yandex/discover", headers=H)
    body = r.json()
    assert r.status_code == 200 and api.tokens_seen == [TOKEN, TOKEN]
    assert [c["id"] for c in body["metrika"]["items"] if c["suggested"]] == ["11"]  # id строкой, как в типах web/
    assert [h["id"] for h in body["webmaster"]["items"] if h["suggested"]] == ["https:example.ru:443"]
    assert TOKEN not in r.text


def chosen_host(web, db, api, state, verified, host="https:example.ru:443"):
    sign_in(web)
    web.put("/api/site", json={"url": "https://example.ru", "engine": "tilda"}, headers=H)
    db.execute(update(Site).values(webmaster_host_id=host, wm_state=state, wm_checked_at=now()))
    db.commit()
    api.hosts[0]["verified"] = verified


def after_discover(web, db):
    assert web.post("/api/connections/yandex/discover", headers=H).status_code == 200
    db.expire_all()
    return db.scalar(select(Site.wm_state)), web.get("/api/me").json()["site"]["webmaster_rights"]


@pytest.mark.parametrize("state", ["VERIFIED", None])
def test_discover_writes_down_lost_webmaster_rights(web, db, gw, api, state):
    """#1206: шаг мастера видел «не подтвержден», а полоса и «Подключения» писали «Готово»."""
    chosen_host(web, db, api, state, verified=False)
    assert after_discover(web, db) == ("NONE", "needs_confirm")


def test_engine_choice_keeps_the_counter_written_meanwhile(web, db, gw):
    """#1206: настройка записала счетчик, пока человек выбирал движок: выбор сохраняется, счетчик не теряется."""
    sign_in(web)
    web.put("/api/site", json={"url": "https://example.ru", "engine": "unknown"}, headers=H)
    db.execute(update(Site).values(metrika_counter_id=555))
    db.commit()

    def put(**extra):
        r = web.put("/api/site", json={"url": "https://example.ru", "engine": "other",
                                       "expected": {"url": "https://example.ru", "engine": "unknown"}, **extra},
                    headers=H)
        db.expire_all()
        return r.status_code, *db.execute(select(Site.engine, Site.metrika_counter_id)).one()

    assert put() == (200, "other", 555)
    assert put() == (409, "other", 555)  # движок с тех пор сменили: сверка на месте
    db.execute(update(Site).values(engine="unknown"))
    db.commit()
    assert put(metrika_counter_id=None) == (200, "other", None)  # отключают счетчик явно


@pytest.mark.parametrize("meanwhile, answer", [
    ({"metrika_counter_id": 777}, (200, "https://example.ru", 777)),  # настройка записала счетчик: берем его
    ({"url": "https://other.ru", "metrika_counter_id": 777}, (409, "https://other.ru", 777))])  # уже другой сайт
def test_omitted_counter_is_read_under_the_lock(web, db, gw, monkeypatch, meanwhile, answer):
    sign_in(web)
    web.put("/api/site", json={"url": "https://example.ru", "engine": "unknown"}, headers=H)
    check, late = api_routes._check_site_domain, [meanwhile]

    def slow(*args):  # между чтением сайта и блокировкой его успели изменить (вторая проверка идет уже под ней)
        if late:
            with session_factory()() as other:
                other.execute(update(Site).values(**late.pop()))
                other.commit()
        return check(*args)

    monkeypatch.setattr(api_routes, "_check_site_domain", slow)
    r = web.put("/api/site", json={"url": "https://example.ru", "engine": "other"}, headers=H)
    db.expire_all()
    assert (r.status_code, *db.execute(select(Site.url, Site.metrika_counter_id)).one()) == answer


@pytest.mark.parametrize("raw", ["https://instagram.com/stroyka", "vk.com/stroyka", "https://m.vk.com", "t.me/stroyka"])
def test_social_page_is_not_a_site(web, db, gw, raw):
    sign_in(web)
    r = web.put("/api/site", json={"url": raw, "engine": "other"}, headers=H)
    assert r.status_code == 422 and r.json() == {"error": "social_url"}
    r = web.post("/api/projects", json={"name": "Строители", "site_url": raw}, headers=H)
    assert r.status_code == 422 and r.json() == {"error": "social_url"}


def test_project_already_on_a_social_page_can_be_edited(web, db, gw):
    sign_in(web)
    web.put("/api/site", json={"url": "https://example.ru", "engine": "unknown"}, headers=H)
    db.execute(update(Site).values(url="https://vk.com"))
    db.commit()
    assert web.put("/api/site", json={"url": "https://vk.com", "engine": "other"}, headers=H).status_code == 200
    r = web.put("/api/site", json={"url": "https://t.me", "engine": "other"}, headers=H)
    assert (r.status_code, r.json()) == (422, {"error": "social_url"})


def test_site_with_social_words_in_the_name_is_a_site(web, db, gw):
    sign_in(web)
    for raw in ("https://my-vk.com", "https://nott.me", "https://stroy-instagram.ru"):
        assert web.put("/api/site", json={"url": raw, "engine": "other"}, headers=H).status_code == 200


@pytest.mark.parametrize("status, needs, state, by_setup", [
    ("active", ["install_code"], "NONE", True), ("active", ["webmaster_other_code"], "NONE", False),
    ("active", ["add_webmaster", "install_code"], "NONE", False),
    ("active", ["webmaster_limit", "install_code"], "NONE", False),
    ("done", ["install_code"], "NONE", False), ("active", ["install_code"], "VERIFIED", False)])
def test_webmaster_rights_wait_for_the_running_setup(web, db, gw, status, needs, state, by_setup):
    """#1206: код на сайт уже просит карточка настройки, вторую просьбу подтвердить права не пишем."""
    sign_in(web)
    web.put("/api/site", json={"url": "https://example.ru", "engine": "tilda"}, headers=H)
    cid = db.scalar(select(Site.client_id))
    db.execute(update(Site).values(webmaster_host_id="https:example.ru:443", wm_state=state))
    db.add(SiteSetup(site_id=db.scalar(select(Site.id)), client_id=cid, host="example.ru", status=status,
                     consent_at=now(), consent_version="1", consent_source="owner",
                     consent_actions=["webmaster_add"],
                     needs=[{"code": c} for c in needs]))
    db.commit()
    assert web.get("/api/me").json()["site"]["webmaster_by_setup"] is by_setup
    # доступ по ссылке «только чтение»: код появится, а подтвердить права клиент не разрешал
    db.execute(update(Connection).values(delegated_domain="example.ru", write_consent_at=None))
    db.commit()
    assert web.get("/api/me").json()["site"]["webmaster_by_setup"] is False
    db.execute(update(Connection).values(write_consent_at=now()))
    db.commit()
    assert web.get("/api/me").json()["site"]["webmaster_by_setup"] is by_setup
    db.execute(update(SiteSetup).values(consent_actions=[]))  # добавлять и подтверждать не разрешали
    db.commit()
    assert web.get("/api/me").json()["site"]["webmaster_by_setup"] is False
    db.execute(update(SiteSetup).values(host="other.ru", consent_actions=["webmaster_add"]))
    db.commit()
    assert web.get("/api/me").json()["site"]["webmaster_by_setup"] is False


@pytest.mark.parametrize(("state", "verified", "host"), [
    ("VERIFIED", True, "https:example.ru:443"),  # права на месте
    ("IN_PROGRESS", False, "https:example.ru:443"),  # проверку прав ведем не мы
    ("VERIFICATION_FAILED", False, "https:example.ru:443"),  # причина отказа точнее
    ("VERIFIED", False, "https:www.example.ru:443"),  # сайта в списке нет: ничего не утверждаем
    ("VERIFIED", True, "https:other.ru:443"),  # чужой сайт, в списке он не подтвержден
])
def test_discover_keeps_what_the_list_does_not_refute(web, db, gw, api, state, verified, host):
    chosen_host(web, db, api, state, verified, host)
    assert after_discover(web, db)[0] == state


def test_discover_list_older_than_the_check_changes_nothing(web, db, gw, api, monkeypatch):
    """Пока шел список, человек подтвердил права кнопкой: старый список их не отнимает."""
    chosen_host(web, db, api, None, verified=False)
    real = api.webmaster_hosts

    def slow(token):
        got = real(token)
        with session_factory()() as other:
            other.execute(update(Site).values(wm_state="VERIFIED", wm_checked_at=now()))
            other.commit()
        return got

    monkeypatch.setattr(api, "webmaster_hosts", slow)
    assert after_discover(web, db) == ("VERIFIED", "ok")


def test_discover_partial_failure_does_not_hide_other_source(web, db, gw, api):
    sign_in(web)
    api.webmaster_error = "unavailable"
    body = web.post("/api/connections/yandex/discover", headers=H).json()
    assert body["metrika"]["status"] == "ok" and len(body["metrika"]["items"]) == 2
    assert body["webmaster"] == {"status": "error", "error": "unavailable", "items": []}
    assert db.scalar(select(Connection)).status == "active"


def test_discover_token_rejected_marks_needs_action(web, db, gw, api):
    sign_in(web)
    api.metrika_error = "token_rejected"
    body = web.post("/api/connections/yandex/discover", headers=H).json()
    assert body["metrika"]["error"] == "token_rejected"
    assert db.scalar(select(Connection)).status == "needs_action"
    assert web.get("/api/me").json()["connections"][0]["status"] == "action_required"


def test_discover_without_connection(web, db, gw, api):
    gw.scope = "login:info"
    sign_in(web)
    r = web.post("/api/connections/yandex/discover", headers=H)
    assert r.status_code == 409 and r.json() == {"error": "not_connected"}


def test_discover_refreshes_expired_token(web, db, gw, api):
    sign_in(web)
    c = db.scalar(select(Connection))
    c.expires_at = now()
    db.commit()
    assert web.post("/api/connections/yandex/discover", headers=H).status_code == 200
    assert gw.refreshed == 1 and api.tokens_seen[0] == "NEW-ACCESS-TOKEN"
    db.refresh(c)
    assert crypto.decrypt(c.access_token_enc, c.client_id, "yandex", "access") == "NEW-ACCESS-TOKEN"
    assert b"NEW-ACCESS-TOKEN" not in stored_bytes(db)


def test_discover_refresh_failure_requires_reconnect(web, db, gw, api):
    sign_in(web)
    c = db.scalar(select(Connection))
    c.expires_at = now()
    db.commit()
    gw.refresh = lambda token: (_ for _ in ()).throw(y.OAuthRejected("Яндекс OAuth HTTP 400"))
    r = web.post("/api/connections/yandex/discover", headers=H)
    assert r.status_code == 409 and r.json() == {"error": "reconnect_needed"}
    db.refresh(c)
    assert c.status == "needs_action"


def test_temporary_refresh_failure_keeps_connection(web, db, gw, api):
    sign_in(web)
    c = db.scalar(select(Connection))
    c.expires_at = now()
    db.commit()
    gw.refresh = lambda token: (_ for _ in ()).throw(y.OAuthError("сеть"))
    r = web.post("/api/connections/yandex/discover", headers=H)
    assert r.status_code == 503 and r.json() == {"error": "yandex_unavailable"}
    db.refresh(c)
    assert c.status == "active" and c.refresh_token_enc is not None  # переподключать не просим


def test_missing_key_gives_503_not_reconnect(web, db, gw, api, monkeypatch):
    sign_in(web)
    monkeypatch.delenv("TOKEN_ENC_KEY")
    r = web.post("/api/connections/yandex/discover", headers=H)
    assert r.status_code == 503 and r.json() == {"error": "storage_unavailable"}
    db.refresh(db.scalar(select(Connection)))
    assert db.scalar(select(Connection)).status == "active"


def test_key_rotation_reads_old_tokens_and_rewraps(web, db, gw, api, monkeypatch):
    sign_in(web)
    old = os.environ["TOKEN_ENC_KEY"]
    new = base64.urlsafe_b64encode(b"\x07" * 32).decode().rstrip("=")
    monkeypatch.setenv("TOKEN_ENC_KEY", new)
    monkeypatch.setenv("TOKEN_ENC_KEY_PREV", old)
    assert web.post("/api/connections/yandex/discover", headers=H).status_code == 200  # старый ключ читается
    reset_discover_limit(db)
    assert conn_svc.rewrap_all(db) == (2, 0)
    assert conn_svc.rewrap_all(db) == (0, 0)
    monkeypatch.delenv("TOKEN_ENC_KEY_PREV")
    assert web.post("/api/connections/yandex/discover", headers=H).status_code == 200  # уже новый ключ


def test_discover_requires_session_and_origin(web, db, gw, api):
    assert web.post("/api/connections/yandex/discover", headers=H).status_code == 401
    sign_in(web)
    assert web.post("/api/connections/yandex/discover").status_code == 403


# ---- отзыв ----------------------------------------------------------------------------------------

def test_disconnect_erases_tokens(web, db, gw, api):
    sign_in(web)
    assert web.delete("/api/connections/yandex", headers=H).status_code == 204
    c = db.scalar(select(Connection))
    db.refresh(c)
    assert (c.access_token_enc, c.refresh_token_enc, c.expires_at) == (None, None, None)
    assert c.status == "revoked" and c.revoked_at is not None
    assert web.post("/api/connections/yandex/discover", headers=H).status_code == 409
    assert web.delete("/api/connections/yandex", headers=H).status_code == 204  # повтор безопасен
    assert web.delete("/api/connections/yandex").status_code == 403  # без Origin


def test_reconnect_after_revoke_restores_active(web, db, gw, api):
    sign_in(web)
    web.delete("/api/connections/yandex", headers=H)
    url = connect_start(web)
    web.get("/auth/yandex/callback", params={"code": "c", "state": state_of(url)})
    c = db.scalar(select(Connection))
    db.refresh(c)
    assert c.status == "active" and c.revoked_at is None and count(db, Connection) == 1


# ---- старое окно и поздний возврат из Яндекса (Issue #1206, раунд 14) ----------------------------------

def version_of(web, provider="yandex"):
    return {c["provider"]: c for c in web.get("/api/me").json()["connections"]}[provider]["version"]


def drop(web, provider="yandex", **params):
    return web.delete(f"/api/connections/{provider}", params=params, headers=H)


def back(web, url, code="c", provider="yandex"):
    """Человек вернулся из сервиса. Ответ: параметры адреса, на который его вернул кабинет."""
    r = web.get(f"/auth/{provider}/callback", params={"code": code, "state": state_of(url)})
    return parse_qs(urlparse(r.headers["location"]).query)


def test_disconnect_of_replaced_connection_is_refused(web, db, gw, api):
    sign_in(web)
    shown = version_of(web)
    assert shown and shown == version_of(web)
    gw.info = y.YandexUser("9009", "other", "Другой")
    assert back(web, connect_start(web)) == {"connected": ["1"]}
    r = drop(web, expected=shown)  # вопрос «Отключить?» открыт до замены
    assert r.status_code == 409 and r.json() == {"error": "connection_changed"}
    db.expire_all()
    c = db.scalar(select(Connection))
    assert (c.status, c.provider_uid) == ("active", "9009") and c.access_token_enc is not None
    fresh = version_of(web)
    assert fresh != shown and drop(web, expected=fresh).status_code == 204
    assert version_of(web) is None
    assert drop(web, expected=fresh).status_code == 204  # повтор после обрыва связи: уже отключено


def test_same_account_reconnected_is_another_version(web, db, gw, api):
    sign_in(web)
    shown = version_of(web)
    back(web, connect_start(web))
    assert version_of(web) != shown and drop(web, expected=shown).status_code == 409


def test_token_refresh_and_old_rows_keep_the_version(web, db, gw, api):
    sign_in(web)
    shown = version_of(web)
    db.execute(update(Connection).values(expires_at=now()))
    db.commit()
    assert web.post("/api/connections/yandex/discover", headers=H).status_code == 200 and gw.refreshed == 1
    assert version_of(web) == shown
    db.execute(update(Connection).values(attempt_at=None))  # подключено до миграции 0117
    db.commit()
    shown = version_of(web)
    assert shown and drop(web, expected=shown).status_code == 204


def test_late_return_does_not_restore_disconnected_access(web, db, gw, api):
    sign_in(web)
    late = connect_start(web)
    assert drop(web).status_code == 204
    assert back(web, late) == {"connect_error": ["superseded"]}
    db.expire_all()
    c = db.scalar(select(Connection))
    assert c.status == "revoked" and c.access_token_enc is None and c.refresh_token_enc is None
    assert back(web, connect_start(web)) == {"connected": ["1"]}  # начатая после отключения действует


def test_later_attempt_wins_whatever_the_order_of_returns(web, db, gw, api):
    """Две попытки в двух браузерах одного человека: в одном браузере прежнюю отсекает nonce."""
    sign_in(web)
    phone = TestClient(app, follow_redirects=False)
    sign_in(phone)
    early, late = connect_start(phone), connect_start(web)
    gw.info = y.YandexUser("9009", "late", "Б")
    assert back(web, late) == {"connected": ["1"]}
    gw.info = y.YandexUser("8008", "early", "А")
    assert back(phone, early) == {"connect_error": ["superseded"]}
    db.expire_all()
    assert db.scalar(select(Connection.provider_uid)) == "9009"


def test_login_started_earlier_does_not_beat_later_connect(web, db, gw, api):
    """Вход «лечит» мертвое подключение временем своего начала: начатое позже подключение действует."""
    sign_in(web)
    db.execute(update(Connection).values(status="needs_action"))
    db.commit()
    phone = TestClient(app, follow_redirects=False)
    login = begin(phone)
    later = connect_start(web)
    phone.get("/auth/yandex/callback", params={"code": "c", "state": state_of(login)})
    assert db.scalar(select(Connection.status)) == "active"
    gw.info = y.YandexUser("9009", "late", "Б")
    assert back(web, later) == {"connected": ["1"]}
    db.execute(update(Connection).values(status="needs_action", provider_uid="1001"))
    db.commit()
    gw.info = y.YandexUser("1001", "ivan", "Иван")
    login = begin(phone)
    db.execute(update(Connection).values(attempt_at=now()))
    db.commit()
    r = phone.get("/auth/yandex/callback", params={"code": "c", "state": state_of(login)})
    assert "connect_error" not in r.headers["location"]  # вход удался, подключение новее не тронуто
    assert db.scalar(select(Connection.status)) == "needs_action"


def test_disconnect_before_attempt_time_was_stored_still_counts(web, db, gw, api):
    """Отключено до миграции 0117: время отключения берется из revoked_at."""
    sign_in(web)
    late = connect_start(web)
    drop(web)
    db.execute(update(Connection).values(attempt_at=None))
    db.commit()
    assert back(web, late) == {"connect_error": ["superseded"]}


def test_state_issued_before_the_release_has_start_time():
    fresh, _ = y.make_state(b"k" * 32, "c", "s", y.MemoryNonceStore(), now=1000.75)
    assert y.started_at(fresh).timestamp() == 1000.75
    body = base64.urlsafe_b64encode(b'{"n":"n","c":"c","s":"s","e":%d}' % (1000 + y.STATE_TTL)).rstrip(b"=").decode()
    assert y.started_at(body + ".x").timestamp() == 1000


RETURNS = ["/auth/yandex/callback", "/auth/google/callback", "/auth/github/callback", "/auth/threads/callback",
           "/api/connections/wordpress/callback"]


@pytest.mark.parametrize("path", RETURNS)
def test_unreadable_state_is_an_ordinary_refusal(web, db, gw, path, monkeypatch):
    """Негодный state на возврате от сервиса: обычный отказ, а не внутренняя ошибка."""
    def refusal(state):
        r = web.get(path, params={"code": "c", "state": state})
        assert r.status_code in (302, 303) and r.headers["location"].startswith(("https://app.", "/access-link"))
        return r.headers["location"]

    def packed(raw):
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode() + ".x"

    usual = refusal("bad.state")
    assert refusal(packed(b"[" * 40000)) == usual
    assert refusal(packed(b"[" * 2000)) == usual

    def deep(*args, **kwargs):
        raise RecursionError

    monkeypatch.setattr(y.json, "loads", deep)
    assert refusal(packed(b'{"c":"login|x"}')) == usual


def test_state_length_is_checked_before_reading(monkeypatch):
    longest = "https://%s%s" % ("a" * 253, "/" + "b" * 199)
    ref = wp_authorize.link_ref(uuid.uuid4(), longest, 10 ** 11)
    state, nonce = y.make_state(b"k" * 32, ref, "s", y.MemoryNonceStore())
    assert len(state) <= y.STATE_MAX // 2 and y.read_state(state)["c"] == ref  # самый длинный свой state проходит
    monkeypatch.setattr(y.json, "loads", lambda raw: raw)
    assert y.read_state("a" * y.STATE_MAX)
    with pytest.raises(ValueError):
        y.read_state("a" * (y.STATE_MAX + 4))  # +4: по длине это годный base64, отказ дает только предел


# ---- вход не перезаписывает подключение --------------------------------------------------------------

def test_relogin_after_disconnect_does_not_restore_tokens(web, db, gw, api):
    sign_in(web)
    assert web.delete("/api/connections/yandex", headers=H).status_code == 204
    web.post("/auth/logout", headers=H)
    sign_in(web)  # вход с полными правами аналитики
    c = db.scalar(select(Connection))
    db.refresh(c)
    assert c.status == "revoked" and c.access_token_enc is None and c.refresh_token_enc is None
    assert web.get("/api/me").json()["connections"][0]["status"] == "revoked"
    assert web.post("/api/connections/yandex/discover", headers=H).status_code == 409


def test_relogin_keeps_connection_of_other_yandex_account(web, db, gw, api):
    gw.scope = "login:info"
    sign_in(web)
    gw.scope = "login:info metrika:read webmaster:hostinfo"
    gw.info = y.YandexUser("9009", "analytics-account", "Аналитика")
    url = connect_start(web)
    web.get("/auth/yandex/callback", params={"code": "c2", "state": state_of(url)})
    before = db.scalar(select(Connection))
    db.refresh(before)
    saved = (before.provider_uid, before.access_token_enc, before.refresh_token_enc)
    web.post("/auth/logout", headers=H)
    gw.info = y.YandexUser("1001", "ivan", "Иван")  # вход основным аккаунтом, у него тоже есть аналитика
    sign_in(web)
    after = db.scalar(select(Connection))
    db.refresh(after)
    assert (after.provider_uid, after.access_token_enc, after.refresh_token_enc) == saved
    assert after.provider_uid == "9009" and count(db, Connection) == 1


def make_member(db, client_id, uid="2002", login="petr"):
    user = AppUser(yandex_uid=uid, yandex_login=login, display_name="Петр")
    db.add(user)
    db.flush()
    db.add(Membership(user_id=user.id, client_id=client_id, role="member"))
    db.commit()


def test_member_login_does_not_replace_owner_connection(web, db, gw, api):
    sign_in(web)
    owner_conn = db.scalar(select(Connection))
    db.refresh(owner_conn)
    saved = (owner_conn.provider_uid, owner_conn.access_token_enc)
    make_member(db, owner_conn.client_id)
    gw.info = y.YandexUser("2002", "petr", "Петр")
    member = TestClient(app, follow_redirects=False)
    sign_in(member)
    db.refresh(owner_conn)
    assert (owner_conn.provider_uid, owner_conn.access_token_enc) == saved and count(db, Connection) == 1


def test_member_login_does_not_create_connection_for_owner_client(web, db, gw, api):
    gw.scope = "login:info"
    sign_in(web)
    client_id = db.scalar(select(Membership.client_id))
    make_member(db, client_id)
    gw.scope = "login:info metrika:read webmaster:hostinfo"
    gw.info = y.YandexUser("2002", "petr", "Петр")
    member = TestClient(app, follow_redirects=False)
    sign_in(member)
    assert count(db, Connection) == 0


def test_only_owner_changes_connection_and_site(web, db, gw, api):
    sign_in(web)
    make_member(db, db.scalar(select(Membership.client_id)))
    gw.info = y.YandexUser("2002", "petr", "Петр")
    member = TestClient(app, follow_redirects=False)
    sign_in(member)
    assert member.get("/api/me").json()["membership_role"] == "member"
    denied = {"error": "owner_only"}
    for call in (
        member.post("/api/connections/yandex/start", headers=H),
        member.post("/api/connections/yandex/discover", headers=H),
        member.delete("/api/connections/yandex", headers=H),
        member.put("/api/site", json={"url": "example.ru"}, headers=H),
    ):
        assert call.status_code == 403 and call.json() == denied
    assert db.scalar(select(Connection)).status == "active"


def test_connect_callback_refuses_member(web, db, gw, api):
    sign_in(web)
    make_member(db, db.scalar(select(Membership.client_id)))
    gw.info = y.YandexUser("2002", "petr", "Петр")
    member = TestClient(app, follow_redirects=False)
    sign_in(member)
    owner_state = state_of(connect_start(web))
    [name] = [c.name for c in web.cookies.jar if c.name.startswith("echo_oauth_nonce_")]  # своя у проекта
    nonce = web.cookies.get(name, path="/auth/yandex")
    member.cookies.set(name, nonce, path="/auth/yandex")
    r = member.get("/auth/yandex/callback", params={"code": "c", "state": owner_state})
    assert parse_qs(urlparse(r.headers["location"]).query) == {"connect_error": ["oauth_failed"]}


@pytest.mark.parametrize("host_id", ["a b", "x<script>", "https://x/\n", "a" * 301])
def test_bad_webmaster_host_id_rejected(web, db, gw, host_id):
    sign_in(web)
    r = web.put("/api/site", json={"url": "example.ru", "webmaster_host_id": host_id}, headers=H)
    assert r.status_code == 422


# ---- изоляция клиентов ------------------------------------------------------------------------------

def test_clients_are_isolated(web, db, gw, api):
    sign_in(web)
    web.put("/api/site", json={"url": "a-site.ru", "engine": "wordpress"}, headers=H)
    gw.info = y.YandexUser("2002", "petr", "Петр")
    gw.scope = "login:info"
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    me = other.get("/api/me").json()
    assert me["site"] is None and me["connections"] == [] and me["membership_role"] == "owner"
    # токен чужого клиента не используется
    assert other.post("/api/connections/yandex/discover", headers=H).status_code == 409
    assert other.delete("/api/connections/yandex", headers=H).status_code == 204
    assert db.scalar(select(Connection).where(Connection.provider_uid == "1001")).status == "active"
    other.put("/api/site", json={"url": "b-site.ru"}, headers=H)
    assert {s.url for s in db.scalars(select(Site))} == {"https://a-site.ru", "https://b-site.ru"}
    assert web.get("/api/me").json()["site"]["url"] == "https://a-site.ru"
    assert conn_svc.get(db, db.scalar(select(Site).where(Site.url == "https://b-site.ru")).client_id) is None


def test_client_tables_have_client_id_not_null(db):
    rows = db.execute(
        text(
            "SELECT table_name FROM information_schema.columns WHERE table_schema = 'public' "
            "AND column_name = 'client_id' AND is_nullable = 'NO'"
        )
    ).scalars().all()
    assert {"connection", "site", "membership"} <= set(rows)


# ---- сайт ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize(
    "raw,expected",
    [
        ("example.ru", "https://example.ru"),
        ("  HTTP://Example.RU/path?q=1#x ", "https://example.ru"),
        ("https://пример.рф/", "https://xn--e1afmkfd.xn--p1ai"),
    ],
)
def test_site_url_normalized(web, db, gw, raw, expected):
    sign_in(web)
    r = web.put("/api/site", json={"url": raw, "engine": "bitrix"}, headers=H)
    assert r.status_code == 200 and r.json()["url"] == expected and r.json()["engine"] == "bitrix"


@pytest.mark.parametrize(
    "raw",
    [
        "", "localhost", "127.0.0.1", "http://10.0.0.1", "[::1]", "a.local", "a.internal",
        "ftp://x.ru", "https://u:p@x.ru", "nodot", "x" * 300 + ".ru",
    ],
)
def test_bad_site_urls_rejected(web, db, gw, raw):
    sign_in(web)
    assert web.put("/api/site", json={"url": raw}, headers=H).status_code == 422
    assert count(db, Site) == 0


def test_errors_have_one_shape(web, db, gw):
    assert web.get("/api/me").json() == {"error": "unauthorized"}
    sign_in(web)
    assert web.put("/api/site", json={"url": "localhost"}, headers=H).json() == {"error": "bad_url"}
    assert web.put("/api/site", json={"engine": "tilda"}, headers=H).json() == {"error": "invalid_request"}
    bad = {"url": "a.ru", "metrika_counter_id": "x"}
    assert web.put("/api/site", json=bad, headers=H).json() == {"error": "bad_counter"}


def test_site_other_validation_and_update(web, db, gw, api):
    api.counters = [{"id": 11, "name": "Основной", "site": "a.ru", "mirrors": ["b.ru"]}]  # зеркало: b.ru тоже подходит
    sign_in(web)
    assert web.put("/api/site", json={"url": "a.ru", "engine": "joomla"}, headers=H).status_code == 422
    for bad in (-5, "abc", "1.5", 0, "1_000", "+5", " 11 ", "１１", True, "9" * 21, 2**60):
        assert web.put("/api/site", json={"url": "a.ru", "metrika_counter_id": bad}, headers=H).status_code == 422
    r = web.put("/api/site", json={"url": "a.ru", "metrika_counter_id": 11}, headers=H)
    assert r.json()["metrika_counter_id"] == "11"
    assert web.put("/api/site", json={"url": "a.ru"}).status_code == 403
    web.put("/api/site", json={"url": "a.ru"}, headers=H)
    full = {"engine": "tilda", "metrika_counter_id": "11", "webmaster_host_id": "https:b.ru:443"}
    r = web.put("/api/site", json={"url": "b.ru", **full}, headers=H)
    assert r.json() == {"url": "https://b.ru", **full, "gsc_site_url": None, "ga4_property_id": None,
                        "lead_goal_ids": [], "lead_goals_state": None,
                        "webmaster_rights": None, "webmaster_by_setup": False,
                        "blog_place": None, "blog_url": None,
                        "repo_kept": False, "tilda_connected": False}
    assert count(db, Site) == 1


# ---- чтение Яндекса ------------------------------------------------------------------------------------

def test_yandex_api_parsing_and_limits():
    calls = []

    def get(url, headers):
        calls.append((url, headers))
        if url.endswith("/counters?per_page=100&field=mirrors"):
            return {"counters": [{"id": 5, "name": "N", "site2": {"site": "ex.ru"}, "owner_login": "secret-owner",
                                  "mirrors2": [{"site": "www.shop.ex.ru"}, {"nosite": 1}, "x"],
                                  "mirrors": [{"site": "old.ex.ru"}]}]}
        if url.endswith("/v4/user"):
            return {"user_id": 77}
        return {"hosts": [{"host_id": "https:ex.ru:443", "ascii_host_url": "https://ex.ru", "verified": True, "x": 1}]}

    api = YandexApi(get)
    counters = api.metrika_counters("T")
    # логин владельца не отдаем; зеркала из mirrors2 и mirrors, непонятные элементы пропускаются
    assert counters == [{"id": 5, "name": "N", "site": "ex.ru", "mirrors": ["www.shop.ex.ru", "old.ex.ru"]}]
    assert api.webmaster_hosts("T") == [{"host_id": "https:ex.ru:443", "url": "https://ex.ru", "verified": True}]
    assert all(h == {"Authorization": "OAuth T"} for _, h in calls)
    assert calls[-1][0].endswith("/v4/user/77/hosts")


@pytest.mark.parametrize("reply", [{}, {"counters": [{"name": "no id"}]}, [], {"counters": "x"}])
def test_yandex_api_bad_replies(reply):
    with pytest.raises(ApiError):
        YandexApi(lambda u, h: reply).metrika_counters("T")


def test_host_of():
    assert host_of("https://www.Example.ru/a") == "example.ru"
    assert host_of("example.ru") == "example.ru" and host_of("") == ""


def test_session_table_unaffected(web, db, gw):
    sign_in(web)
    assert count(db, UserSession) == 1


def reset_discover_limit(db):
    db.execute(text("UPDATE connection SET last_discover_at = NULL"))
    db.commit()


def test_rewrap_skips_unreadable_field_and_reports_it(web, db, gw, api, monkeypatch):
    sign_in(web)
    old = os.environ["TOKEN_ENC_KEY"]
    monkeypatch.setenv("TOKEN_ENC_KEY", base64.urlsafe_b64encode(b"\x07" * 32).decode().rstrip("="))
    monkeypatch.setenv("TOKEN_ENC_KEY_PREV", old)
    c = db.scalar(select(Connection))
    c.refresh_token_enc = b"\x01" + b"x" * 40  # повреждено
    db.commit()
    assert conn_svc.rewrap_all(db) == (1, 1)


def test_bad_previous_key_does_not_break_current(web, db, gw, api, monkeypatch):
    sign_in(web)
    monkeypatch.setenv("TOKEN_ENC_KEY_PREV", "oops")
    assert web.post("/api/connections/yandex/discover", headers=H).status_code == 200


def test_refresh_with_fewer_scopes_needs_reconnect(web, db, gw, api):
    sign_in(web)
    c = db.scalar(select(Connection))
    c.expires_at = now()
    db.commit()
    gw.refresh = lambda token: (_ for _ in ()).throw(y.ScopesMissing("права отозваны"))
    r = web.post("/api/connections/yandex/discover", headers=H)
    assert r.status_code == 409 and r.json() == {"error": "reconnect_needed"}
    db.refresh(c)
    assert c.status == "needs_action"


def test_login_heals_needs_action_connection_of_same_account(web, db, gw, api):
    sign_in(web)
    c = db.scalar(select(Connection))
    c.status = "needs_action"
    db.commit()
    web.post("/auth/logout", headers=H)
    sign_in(web)
    db.refresh(c)
    assert c.status == "active" and c.access_token_enc is not None


# ---- гонки отзыва (вторая приемка PR #82) ---------------------------------------------------------

def other_session():
    from echo_api.database import session_factory

    return session_factory()()


def test_revoke_during_discover_with_rejected_token_stays_revoked(web, db, gw, api):
    sign_in(web)
    client_id = db.scalar(select(Connection.client_id))

    def metrika_rejected(token):
        with other_session() as second:  # «Отключить» нажато, пока идет запрос к Яндексу
            assert conn_svc.revoke(second, client_id)
        raise ApiError("token_rejected")

    api.metrika_counters = metrika_rejected
    r = web.post("/api/connections/yandex/discover", headers=H)
    assert r.status_code == 409 and r.json() == {"error": "not_connected"}  # результат по отозванному токену не отдаем
    c = db.scalar(select(Connection))
    db.refresh(c)
    assert c.status == "revoked" and c.access_token_enc is None and c.revoked_at is not None
    web.post("/auth/logout", headers=H)
    sign_in(web)  # следующий вход не оживляет отозванное
    db.refresh(c)
    assert c.status == "revoked" and c.access_token_enc is None and c.refresh_token_enc is None


def test_mark_needs_action_does_not_touch_revoked_row(web, db, gw):
    sign_in(web)
    c = db.scalar(select(Connection))  # объект в памяти остается «active»
    with other_session() as second:
        conn_svc.revoke(second, c.client_id)
    assert c.status == "active"
    assert conn_svc.mark_needs_action(db, c, used=c.access_token_enc) is False
    assert c.status == "revoked"  # объект перечитан, строка не изменена


def test_login_heal_rereads_row_under_lock(web, db, gw):
    from echo_api import auth_routes

    sign_in(web)
    c = db.scalar(select(Connection))
    conn_svc.mark_needs_action(db, c, used=c.access_token_enc)
    user = db.scalar(select(AppUser))
    assert c.status == "needs_action"  # устаревший объект, как у входа, проверившего «лечение»
    with other_session() as second:
        conn_svc.revoke(second, c.client_id)  # «Отключить» между проверкой и записью
    tokens = y.Tokens("NEW", "NEW-R", 9999999999, "login:info metrika:read webmaster:hostinfo")
    assert auth_routes._store_login_tokens(db, user, y.YandexUser(user.yandex_uid, "ivan", "Иван"), tokens)
    db.refresh(c)
    assert c.status == "revoked" and c.access_token_enc is None and c.revoked_at is not None


# ---- ограничение частоты поиска -----------------------------------------------------------------

def test_discover_is_rate_limited_per_client(web, db, gw, api):
    sign_in(web)
    assert web.post("/api/connections/yandex/discover", headers=H).status_code == 200
    r = web.post("/api/connections/yandex/discover", headers=H)
    assert r.status_code == 429 and r.json() == {"error": "rate_limited"} and r.headers["retry-after"] == "15"
    assert len(api.tokens_seen) == 2  # второй вызов до Яндекса не дошел
    other = TestClient(app, follow_redirects=False)
    gw.info = y.YandexUser("2002", "petr", "Петр")
    sign_in(other)
    assert other.post("/api/connections/yandex/discover", headers=H).status_code == 200
    reset_discover_limit(db)
    assert web.post("/api/connections/yandex/discover", headers=H).status_code == 200


# ---- ключ -----------------------------------------------------------------------------------------

def test_broken_previous_key_is_server_error_when_needed(web, db, gw, api, monkeypatch):
    sign_in(web)
    monkeypatch.setenv("TOKEN_ENC_KEY", base64.urlsafe_b64encode(b"\x07" * 32).decode().rstrip("="))
    monkeypatch.setenv("TOKEN_ENC_KEY_PREV", "oops")  # токены зашифрованы старым ключом, а прежний ключ битый
    r = web.post("/api/connections/yandex/discover", headers=H)
    assert r.status_code == 503 and r.json() == {"error": "storage_unavailable"}
    assert db.scalar(select(Connection)).status == "active"


def test_key_with_stray_characters_is_rejected(env, monkeypatch):
    monkeypatch.setenv("TOKEN_ENC_KEY", os.environ["TOKEN_ENC_KEY"] + "!!")
    with pytest.raises(crypto.KeyUnavailable):
        crypto.encrypt("x", "c", "yandex", "access")


def test_failed_token_step_does_not_use_rate_limit_slot(web, db, gw, api):
    sign_in(web)
    c = db.scalar(select(Connection))
    c.expires_at = now()
    db.commit()
    real = gw.refresh
    gw.refresh = lambda token: (_ for _ in ()).throw(y.OAuthError("сеть"))
    assert web.post("/api/connections/yandex/discover", headers=H).status_code == 503
    gw.refresh = real
    assert web.post("/api/connections/yandex/discover", headers=H).status_code == 200  # не 429


def test_standard_base64_key_is_accepted(env, monkeypatch):
    key = base64.b64encode(bytes(range(32, 64))).decode()  # как openssl rand -base64 32, возможны + и /
    monkeypatch.setenv("TOKEN_ENC_KEY", key + "\n")
    assert crypto.decrypt(crypto.encrypt("t", "c", "yandex", "access"), "c", "yandex", "access") == "t"


# ---- владелец платформы это обычный клиент (решение 99, Issue #440; прежде #70) -------------------------------

def test_owner_first_login_gets_ordinary_client(web, db, gw, api, monkeypatch):
    """Особого клиента «Echo AI» с сайтом при входе владельца нет: такой же клиент, как у любого человека."""
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "Ivan")  # регистр логина не важен
    sign_in(web)
    me = web.get("/api/me").json()
    assert me["client"]["name"] == "Иван" and me["client"]["slug"].startswith("c-") and me["membership_role"] == "owner"
    assert me["site"] is None
    assert db.scalar(select(Client.id).where(Client.slug == "echo-ai")) is None
    assert db.scalar(select(func.count()).select_from(Site)) == 0
    # подключение Метрики у него то же, что у обычных клиентов
    assert me["connections"][0]["status"] == "connected"
    # админ платформы пишет только с проектом вкладки (A10-01, Issue #623)
    assert web.post("/api/connections/yandex/discover",
                    headers={**H, "X-Echo-Project": me["client"]["id"]}).status_code == 200


def test_owner_and_other_user_get_the_same_kind_of_client(web, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    owner = web.get("/api/me").json()
    web.post("/auth/logout", headers=H)
    gw.info = y.YandexUser("2002", "petr", "Петр")
    sign_in(web)
    other = web.get("/api/me").json()
    shape = lambda m: (m["client"]["slug"][:2], m["site"], m["membership_role"])  # noqa: E731
    assert shape(owner) == shape(other) == ("c-", None, "owner")


def test_owner_who_logged_in_earlier_is_not_renamed(web, db, gw, monkeypatch):
    sign_in(web)  # логин владельца еще не задан: обычный клиент
    before = web.get("/api/me").json()["client"]
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    web.post("/auth/logout", headers=H)
    sign_in(web)
    me = web.get("/api/me").json()
    assert me["client"] == before and me["site"] is None


def test_existing_echo_ai_client_is_kept_as_is(web, db, gw, monkeypatch):
    """Клиент echo-ai, созданный прежним кодом, остается со своим сайтом: вход владельца его не трогает и не создает
    второго (ничего не удаляется, решение 99а)."""
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    cid = uuid.UUID(web.get("/api/me").json()["client"]["id"])
    db.execute(update(Client).where(Client.id == cid).values(name="Echo AI", slug="echo-ai"))
    db.add(Site(client_id=cid, url="https://echo-ai.tech", engine="other"))
    db.commit()
    web.post("/auth/logout", headers=H)
    sign_in(web)
    me = web.get("/api/me").json()
    assert (me["client"]["name"], me["client"]["slug"], me["site"]["url"]) == ("Echo AI", "echo-ai", "https://echo-ai.tech")
    assert db.scalar(select(func.count()).select_from(Client)) == 1


def test_owner_login_dot_and_dash_are_equal(web, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan.petrov")
    gw.info = y.YandexUser("1001", "Ivan-Petrov", "Иван")
    sign_in(web)
    assert db.scalar(select(AppUser.platform_role).where(AppUser.yandex_uid == "1001")) == "super_admin"
