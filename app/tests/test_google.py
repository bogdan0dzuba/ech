"""Подключение Google Search Console и GA4 клиента (Issue #332): OAuth, хранение, поиск, выбор, отключение."""
import io
import json
import urllib.error
import uuid
from urllib.parse import parse_qs, urlparse

import pytest
from helpers import ORIGIN, count, sign_in, state_of
from notify_support import web_user
from sqlalchemy import select

from echo_api import backup_check, connections, crypto, token_health
from echo_api import google_api as ga
from echo_api import google_oauth as g
from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.google_api import ApiError, GoogleApi, get_google_api
from echo_api.google_oauth import get_google_gateway
from echo_api.main import app
from echo_api.models import AppUser, Client, Connection, Membership, Site

H = {"Origin": ORIGIN}
G_ACCESS, G_REFRESH = "ya29.G-ACCESS-SECRET", "1//G-REFRESH-SECRET"
BOTH = g.GSC_SCOPE + " " + g.GA4_SCOPE


class FakeGoogle:
    def __init__(self):
        self.scope = BOTH
        self.fail = None
        self.refreshed = 0
        self.revoked = []
        self.revoke_ok = True
        self.refresh_scope = None

    def exchange_code(self, code, revoke_missing=True):
        self.revoke_missing_seen = revoke_missing
        if self.fail:
            raise self.fail
        if not g.complete(self.scope):
            raise y.ScopesMissing("нет прав")
        return y.Tokens(G_ACCESS, G_REFRESH, 9999999999, self.scope)

    def refresh(self, refresh_token):
        assert refresh_token == G_REFRESH
        self.refreshed += 1
        return y.Tokens("ya29.NEW", None, 9999999999, self.refresh_scope or self.scope)

    def revoke(self, token):
        self.revoked.append(token)
        return self.revoke_ok


class FakeGoogleApi:
    def __init__(self):
        self.sites = [
            {"site_url": "sc-domain:example.ru", "permission": "siteOwner", "verified": True},
            {"site_url": "https://other.ru/", "permission": "siteFullUser", "verified": True},
            {"site_url": "https://example.ru/", "permission": "siteUnverifiedUser", "verified": False},
        ]
        self.props = [
            {"property_id": "111", "name": "Сайт", "account": "Акк", "streams": [
                {"measurement_id": "G-ABC1234", "uri": "https://www.example.ru"}]},
            {"property_id": "222", "name": "Чужой", "account": "Акк", "streams": None},
        ]
        self.gsc_error = self.ga_error = None
        self.tokens = []

    def gsc_sites(self, token):
        self.tokens.append(token)
        if self.gsc_error:
            raise ApiError(self.gsc_error)
        return [dict(s) for s in self.sites]

    def ga4_properties(self, token):
        self.tokens.append(token)
        if self.ga_error:
            raise ApiError(self.ga_error)
        return [dict(p) for p in self.props]


@pytest.fixture
def genv(env, monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "g-client.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "g-secret-value")


@pytest.fixture
def ggw(web):
    fake = FakeGoogle()
    app.dependency_overrides[get_google_gateway] = lambda: fake
    return fake


@pytest.fixture
def gapi(web):
    fake = FakeGoogleApi()
    app.dependency_overrides[get_google_api] = lambda: fake
    return fake


def start(web):
    r = web.post("/api/connections/google/start", headers=H)
    assert r.status_code == 200, r.text
    return r.json()["url"]


def connect(web, code="g-code"):
    url = start(web)
    return web.get("/auth/google/callback", params={"code": code, "state": state_of(url)})


def query_of(r):
    return parse_qs(urlparse(r.headers["location"]).query)


def gconn(db):
    query = select(Connection).where(Connection.provider == "google")
    return db.scalar(query.execution_options(populate_existing=True))


def put_site(web, url="example.ru"):
    assert web.put("/api/site", json={"url": url}, headers=H).status_code == 200


# ---- OAuth без базы -------------------------------------------------------------------------------

def test_start_url_asks_only_read_scopes_and_offline(genv):
    url, nonce = g.start(b"k" * 40, "c1", "s1", y.MemoryNonceStore())
    q = parse_qs(urlparse(url).query)
    assert url.startswith(g.AUTHORIZE_URL)
    assert q["scope"] == [BOTH]  # без openid, email, profile: личность в Google не запрашиваем
    assert q["access_type"] == ["offline"] and q["prompt"] == ["consent"]
    assert q["include_granted_scopes"] == ["false"] and q["redirect_uri"] == [g.REDIRECT_URI]
    assert y.check_state(b"k" * 40, q["state"][0], nonce, "s1", _store(nonce)) == "google|c1"


def _store(nonce):
    s = y.MemoryNonceStore()
    s.add(nonce, 4102444800)
    return s


def test_complete_needs_one_data_scope():
    assert g.complete(g.GSC_SCOPE) and g.complete(g.GA4_SCOPE) and g.complete(BOTH)
    assert not g.complete("") and not g.complete(None) and not g.complete("openid email")


def test_exchange_and_refresh(genv):
    seen = []

    def post(url, data, headers):
        seen.append((url, data))
        if data["grant_type"] == "authorization_code":
            return {"access_token": "a1", "refresh_token": "r1", "expires_in": 3599, "scope": g.GSC_SCOPE}
        return {"access_token": "a2", "expires_in": 3599, "scope": g.GSC_SCOPE}

    t = g.exchange_code("code", post=post, now=1000)
    assert (t.access_token, t.refresh_token, t.expires_at, t.scope) == ("a1", "r1", 4599, g.GSC_SCOPE)
    assert seen[0][1]["redirect_uri"] == g.REDIRECT_URI and seen[0][1]["client_secret"] == "g-secret-value"
    t2 = g.refresh("r1", post=post, now=1000)
    assert t2.refresh_token == "r1"  # Google не выдал новый refresh-токен: прежний остается
    assert "G-" not in repr(t2) and "a2" not in repr(t2)


def test_exchange_without_data_scopes_is_scopes_missing(genv):
    post = lambda u, d, h: {"access_token": "a", "refresh_token": "r", "expires_in": 10, "scope": "openid"}  # noqa: E731
    revoked = []
    with pytest.raises(y.ScopesMissing):
        g.exchange_code("c", post=post, revoker=revoked.append)
    assert revoked == ["r"]  # выданный без прав на данные доступ сразу отзываем
    with pytest.raises(y.OAuthError):
        g.exchange_code("c", post=lambda u, d, h: {"expires_in": 10, "scope": g.GSC_SCOPE}, revoker=revoked.append)
    assert revoked == ["r"]


def test_google_oauth_errors_map_like_yandex(genv, monkeypatch):
    def raising(code, body):
        def opener(req, timeout=20):
            raise urllib.error.HTTPError(req.full_url, code, "x", {}, io.BytesIO(json.dumps(body).encode()))
        return opener

    monkeypatch.setattr("urllib.request.urlopen", raising(400, {"error": "invalid_grant"}))
    with pytest.raises(y.OAuthRejected) as e:
        g.refresh("r")
    assert "Google OAuth" in str(e.value) and "r" not in str(e.value).split()
    monkeypatch.setattr("urllib.request.urlopen", raising(401, {"error": "invalid_client"}))
    with pytest.raises(y.AppRejected):
        g.refresh("r")
    monkeypatch.setattr("urllib.request.urlopen", raising(503, {}))
    with pytest.raises(y.OAuthError):
        g.refresh("r")


def test_not_configured_without_keys(env, monkeypatch):
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
    assert not g.configured()


# ---- чтение Google без сети -------------------------------------------------------------------------

def test_api_parsing_lists_and_limits():
    calls = []

    def request(method, url, headers, body=None):
        calls.append(url)
        assert headers == {"Authorization": "Bearer T"}
        if url == ga.GSC_SITES:
            return {"siteEntry": [
                {"siteUrl": "sc-domain:example.ru", "permissionLevel": "siteOwner"},
                {"siteUrl": "https://example.ru/", "permissionLevel": "siteUnverifiedUser"},
                {"siteUrl": "javascript:alert(1)", "permissionLevel": "siteOwner"},
                {"siteUrl": "https://x.ru/", "permissionLevel": "weird"},
            ]}
        if url.startswith(ga.GA_ACCOUNTS):
            if "pageToken" not in url:
                return {"accountSummaries": [{"displayName": "A", "propertySummaries": [
                    {"property": "properties/111", "displayName": "P1"},
                    {"property": "properties/../x", "displayName": "bad"}]}], "nextPageToken": "n2"}
            return {"accountSummaries": [{"displayName": "B", "propertySummaries": [
                {"property": "properties/222", "displayName": "P2"}]}]}
        if url == ga.GA_STREAMS % "111":
            return {"dataStreams": [
                {"type": "WEB_DATA_STREAM", "webStreamData": {"measurementId": "G-ABC1234", "defaultUri": "https://example.ru"}},
                {"type": "ANDROID_APP_DATA_STREAM"},
                {"type": "WEB_DATA_STREAM", "webStreamData": {"measurementId": "<b>", "defaultUri": "https://y.ru"}}]}
        if url == ga.GA_STREAMS % "222":
            raise ApiError("forbidden")
        raise AssertionError(url)

    api = GoogleApi(request=request)
    sites = api.gsc_sites("T")
    assert [s["site_url"] for s in sites] == ["sc-domain:example.ru", "https://example.ru/", "https://x.ru/"]
    assert [s["verified"] for s in sites] == [True, False, False]
    props = api.ga4_properties("T")
    assert [p["property_id"] for p in props] == ["111", "222"]
    assert props[0]["streams"] == [{"measurement_id": "G-ABC1234", "uri": "https://example.ru"},
                                   {"measurement_id": None, "uri": "https://y.ru"}]
    assert props[1]["streams"] is None  # не прочитали: это «нет данных», не «потоков нет»


def test_api_totals_and_no_data():
    replies = {}

    def request(method, url, headers, body=None):
        assert method == "POST"
        replies["url"], replies["body"] = url, body
        return replies.get("reply", {})

    api = GoogleApi(request=request)
    assert api.gsc_totals("T", "sc-domain:example.ru", "2026-11-01", "2026-11-30") is None  # нет строк: нет данных
    assert replies["url"].endswith("/sites/sc-domain%3Aexample.ru/searchAnalytics/query")
    replies["reply"] = {"rows": [{"impressions": 120, "clicks": 7, "ctr": 0.058, "position": 14.2}]}
    assert api.gsc_totals("T", "https://example.ru/", "a", "b") == {
        "impressions": 120, "clicks": 7, "ctr": 0.058, "avg_position": 14.2}
    replies["reply"] = {"rows": [{"metricValues": [{"value": "50"}, {"value": "40"}]}]}
    assert api.ga4_totals("T", "111", "a", "b") == {"sessions": 50, "users": 40}
    for bad in ("../1", "1 2", "properties/1"):
        with pytest.raises(ApiError):
            api.ga4_totals("T", bad, "a", "b")
    with pytest.raises(ApiError):
        api.gsc_totals("T", "ftp://x/", "a", "b")


@pytest.mark.parametrize("status,body,code", [
    (401, {}, "token_rejected"),
    (403, {"error": {"details": [{"reason": "SERVICE_DISABLED"}]}}, "app_unavailable"),
    (403, {"error": {"errors": [{"reason": "accessNotConfigured"}]}}, "app_unavailable"),
    (403, {"error": {"details": [{"reason": "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}]}}, "scope_missing"),
    (403, {"error": {"errors": [{"reason": "forbidden"}]}}, "forbidden"),
    (403, "not json", "forbidden"),
    (429, {}, "rate_limited"),
    (500, {}, "unavailable"),
])
def test_api_error_codes(status, body, code):
    raw = body.encode() if isinstance(body, str) else json.dumps(body).encode()
    assert ga.error_code(status, raw) == code


def test_gsc_matching():
    assert ga.gsc_matches("sc-domain:example.ru", "https://example.ru")
    assert ga.gsc_matches("sc-domain:example.ru", "https://shop.example.ru")
    assert ga.gsc_matches("sc-domain:example.ru", "https://www.example.ru")
    assert ga.gsc_matches("https://www.example.ru/", "https://example.ru")
    # свойство www-имени не покрывает родительский домен и соседние поддомены
    assert ga.gsc_matches("sc-domain:www.example.ru", "https://www.example.ru")
    assert not ga.gsc_matches("sc-domain:www.example.ru", "https://example.ru")
    assert not ga.gsc_matches("sc-domain:www.example.ru", "https://shop.example.ru")
    assert not ga.gsc_matches("sc-domain:example.ru", "https://badexample.ru")
    assert not ga.gsc_matches("sc-domain:ru", "https://example.ru")  # свойство зоны не подходит к сайту (F3, мелочь)
    assert not ga.gsc_matches("sc-domain:com", "https://example.com")
    assert not ga.gsc_matches("https://example.ru.evil.com/", "https://example.ru")
    assert not ga.gsc_matches("sc-domain:example.ru", "")
    assert ga.gsc_matches("sc-domain:xn--e1afmkfd.xn--p1ai", "https://пример.рф")


# ---- маршруты -------------------------------------------------------------------------------------

def test_start_not_configured_is_503(web, db, gw, monkeypatch):
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    sign_in(web)
    r = web.post("/api/connections/google/start", headers=H)
    assert r.status_code == 503 and r.json() == {"error": "not_configured"}
    assert web.get("/api/me").json()["google_available"] is False


def test_connect_stores_encrypted_tokens_as_google(genv, web, db, gw, ggw):
    sign_in(web)
    assert web.get("/api/me").json()["google_available"] is True
    r = connect(web)
    assert query_of(r) == {"connected": ["google"]}
    c = gconn(db)
    assert c.status == "active" and c.provider_uid == "" and c.scopes == " ".join(sorted(BOTH.split()))
    raw = bytes(c.access_token_enc) + bytes(c.refresh_token_enc)
    assert G_ACCESS.encode() not in raw and G_REFRESH.encode() not in raw
    assert crypto.decrypt(c.access_token_enc, c.client_id, "google", "access") == G_ACCESS
    with pytest.raises(crypto.CryptoError):  # токен Google не читается как токен Яндекса (привязка к сервису)
        crypto.decrypt(c.access_token_enc, c.client_id, "yandex", "access")
    me = web.get("/api/me").json()
    assert [x["provider"] for x in me["connections"]] == ["yandex", "google"]
    assert "Set-Cookie" in r.headers and "echo_google_nonce" in r.headers["Set-Cookie"]


def test_partial_grant_is_active_and_none_is_refused(genv, web, db, gw, ggw):
    sign_in(web)
    ggw.scope = g.GA4_SCOPE
    assert query_of(connect(web)) == {"connected": ["google"]}
    assert gconn(db).status == "active" and gconn(db).scopes == g.GA4_SCOPE
    ggw.scope = ""
    assert query_of(connect(web, "c2")) == {"connect_error": ["scopes_missing"], "provider": ["google"]}


def test_callback_errors_and_state_binding(genv, web, db, gw, ggw):
    sign_in(web)
    r = web.get("/auth/google/callback", params={"error": "access_denied"})
    assert query_of(r)["connect_error"] == ["denied"]
    url = start(web)
    state = state_of(url)
    assert query_of(web.get("/auth/google/callback", params={"code": "c", "state": state}))["connected"] == ["google"]
    # повтор того же state: одноразовый
    assert query_of(web.get("/auth/google/callback", params={"code": "c", "state": state}))["connect_error"] == [
        "oauth_failed"]
    # state подключения Яндекса не годится для Google
    y_url = web.post("/api/connections/yandex/start", headers=H).json()["url"]
    r = web.get("/auth/google/callback", params={"code": "c", "state": state_of(y_url)})
    assert query_of(r)["connect_error"] == ["oauth_failed"]
    # и наоборот: state Google не проходит в возврат Яндекса
    url = start(web)
    r = web.get("/auth/yandex/callback", params={"code": "c", "state": state_of(url)})
    assert "connected" not in query_of(r)


def test_callback_without_session_and_for_member(genv, web, db, gw, ggw):
    sign_in(web)
    url = start(web)
    web.cookies.delete("echo_session")
    r = web.get("/auth/google/callback", params={"code": "c", "state": state_of(url)})
    assert query_of(r)["connect_error"] == ["session_expired"]
    assert count(db, Connection) == 1  # только Яндекс от входа


def test_start_requires_owner_session_and_origin(genv, web, db, gw):
    assert web.post("/api/connections/google/start", headers=H).status_code == 401
    sign_in(web)
    assert web.post("/api/connections/google/start").status_code == 403  # без Origin кабинета


def test_discover_suggests_and_selects(genv, web, db, gw, ggw, gapi):
    sign_in(web)
    put_site(web)
    connect(web)
    assert web.put("/api/site/google", json={"gsc_site_url": "sc-domain:example.ru"}, headers=H).status_code == 200
    r = web.post("/api/connections/google/discover", headers=H)
    assert r.status_code == 200, r.text
    body = r.json()
    sites = body["search_console"]["items"]
    assert body["search_console"]["status"] == "ok"
    assert [s["suggested"] for s in sites] == [True, False, False]  # неподтвержденный не предлагаем
    assert [s["selected"] for s in sites] == [True, False, False]
    props = body["analytics"]["items"]
    assert [p["suggested"] for p in props] == [True, False]
    assert gapi.tokens == [G_ACCESS, G_ACCESS]


def test_discover_skips_not_granted_service(genv, web, db, gw, ggw, gapi):
    sign_in(web)
    ggw.scope = g.GSC_SCOPE
    connect(web)
    body = web.post("/api/connections/google/discover", headers=H).json()
    assert body["analytics"] == {"status": "not_granted", "items": []}
    assert body["search_console"]["status"] == "ok"
    assert gapi.tokens == [G_ACCESS]  # к GA4 без права не ходим


def test_discover_partial_failure_and_app_problem(genv, web, db, gw, ggw, gapi):
    sign_in(web)
    connect(web)
    gapi.ga_error = "app_unavailable"
    body = web.post("/api/connections/google/discover", headers=H).json()
    assert body["analytics"] == {"status": "error", "error": "app_unavailable", "items": []}
    assert body["search_console"]["status"] == "ok"
    assert gconn(db).status == "active"  # сбой нашего приложения не переводит клиента в «нужно действие»


def test_discover_rejected_refreshes_then_marks_needs_action(genv, web, db, gw, ggw, gapi):
    sign_in(web)
    connect(web)
    gapi.gsc_error = "token_rejected"
    r = web.post("/api/connections/google/discover", headers=H)
    assert r.status_code == 200
    assert ggw.refreshed == 1 and gapi.tokens[-1] == "ya29.NEW"
    c = gconn(db)
    assert c.status == "needs_action" and c.reason == "api_rejected"
    assert crypto.decrypt(c.refresh_token_enc, c.client_id, "google", "refresh") == G_REFRESH  # прежний сохранен
    me = web.get("/api/me").json()
    assert me["connections"][1]["status"] == "action_required"


def test_discover_without_connection_and_rate_limit(genv, web, db, gw, ggw, gapi):
    sign_in(web)
    assert web.post("/api/connections/google/discover", headers=H).status_code == 409
    connect(web)
    assert web.post("/api/connections/google/discover", headers=H).status_code == 200
    assert web.post("/api/connections/google/discover", headers=H).status_code == 429
    # лимит Google не тратит лимит Яндекса
    from test_connections import FakeApi

    from echo_api.yandex_api import get_api

    app.dependency_overrides[get_api] = lambda: FakeApi()
    assert web.post("/api/connections/yandex/discover", headers=H).status_code == 200


def test_refresh_drops_one_scope_keeps_active(genv, web, db, gw, ggw):
    sign_in(web)
    connect(web)
    c = gconn(db)
    ggw.refresh_scope = g.GSC_SCOPE
    token, _ = connections.refresh(db, c, ggw, lambda row: True)
    c = gconn(db)
    assert token == "ya29.NEW" and c.status == "active" and c.scopes == g.GSC_SCOPE
    ggw.refresh_scope = "openid"
    connections.refresh(db, c, ggw, lambda row: True)
    c = gconn(db)
    assert c.status == "needs_action" and c.reason == "scopes_missing"


def test_disconnect_erases_and_revokes_at_google_only_google(genv, web, db, gw, ggw):
    sign_in(web)
    connect(web)
    r = web.delete("/api/connections/google", headers=H)
    assert r.status_code == 200 and r.json() == {"google_revoked": True}
    assert ggw.revoked == [G_REFRESH]
    c = gconn(db)
    assert c.status == "revoked" and c.access_token_enc is None and c.refresh_token_enc is None
    y_conn = db.scalar(select(Connection).where(Connection.provider == "yandex"))
    assert y_conn.status == "active"  # Яндекс не тронут
    assert web.delete("/api/connections/google", headers=H).json() == {"google_revoked": False}  # уже отключено
    assert ggw.revoked == [G_REFRESH]
    ggw.revoke_ok = False
    connect(web, "again")
    assert gconn(db).status == "active"
    assert web.delete("/api/connections/google", headers=H).json() == {"google_revoked": False}


def test_disconnect_without_key_keeps_tokens(genv, web, db, gw, ggw, monkeypatch):
    sign_in(web)
    connect(web)
    monkeypatch.delenv("TOKEN_ENC_KEY")
    r = web.delete("/api/connections/google", headers=H)
    assert r.status_code == 503 and ggw.revoked == []
    assert gconn(db).status == "active" and gconn(db).refresh_token_enc is not None  # отозвать можно будет позже


def test_discover_after_refresh_uses_new_scopes(genv, web, db, gw, ggw, gapi):
    sign_in(web)
    connect(web)
    gapi.gsc_error = "token_rejected"
    ggw.refresh_scope = g.GSC_SCOPE  # при обновлении Google вернул только Search Console
    body = web.post("/api/connections/google/discover", headers=H).json()
    assert body["analytics"] == {"status": "not_granted", "items": []}


def test_streams_budget_leaves_rest_unread(monkeypatch):
    clock = iter([0.0, 0.0, 100.0, 100.0, 100.0])
    monkeypatch.setattr(ga.time, "monotonic", lambda: next(clock))

    def request(method, url, headers, body=None):
        if url.startswith(ga.GA_ACCOUNTS):
            return {"accountSummaries": [{"propertySummaries": [
                {"property": "properties/1"}, {"property": "properties/2"}, {"property": "properties/3"}]}]}
        return {"dataStreams": []}

    props = GoogleApi(request=request).ga4_properties("T")
    assert [p["streams"] for p in props] == [[], None, None]


def test_yandex_disconnect_keeps_google(genv, web, db, gw, ggw):
    sign_in(web)
    connect(web)
    assert web.delete("/api/connections/yandex", headers=H).status_code == 204
    assert gconn(db).status == "active"


def test_site_google_selection_validation(genv, web, db, gw):
    sign_in(web)
    assert web.put("/api/site/google", json={"gsc_site_url": "sc-domain:example.ru"}, headers=H).status_code == 409
    put_site(web)
    for bad, code in (("javascript:x", "bad_gsc_site"), ("sc-domain:other.ru", "host_mismatch"),
                      ("https://example.ru.evil.com/", "host_mismatch")):
        r = web.put("/api/site/google", json={"gsc_site_url": bad}, headers=H)
        assert r.status_code == 422 and r.json() == {"error": code}, bad
    for bad in ("12a", "properties/1", "1" * 21, 12):
        assert web.put("/api/site/google", json={"ga4_property_id": bad}, headers=H).status_code == 422
    r = web.put("/api/site/google", json={"gsc_site_url": "https://www.example.ru/", "ga4_property_id": "111"},
                headers=H)
    assert r.status_code == 200
    assert r.json()["gsc_site_url"] == "https://www.example.ru/" and r.json()["ga4_property_id"] == "111"
    r = web.put("/api/site/google", json={"ga4_property_id": None}, headers=H)  # другое поле не меняется
    assert r.json()["gsc_site_url"] == "https://www.example.ru/" and r.json()["ga4_property_id"] is None
    # старая форма сайта без полей Google их не стирает; смена домена снимает выбор
    put_site(web, "example.ru")
    assert db.scalar(select(Site.gsc_site_url)) == "https://www.example.ru/"
    put_site(web, "new.ru")
    db.expire_all()
    assert db.scalar(select(Site.gsc_site_url)) is None


def test_site_google_domain_property_survives_subdomain_change(genv, web, db, gw):
    sign_in(web)
    put_site(web)
    web.put("/api/site/google", json={"gsc_site_url": "sc-domain:example.ru", "ga4_property_id": "5"}, headers=H)
    put_site(web, "shop.example.ru")
    db.expire_all()
    site = db.scalar(select(Site))
    assert site.gsc_site_url == "sc-domain:example.ru"  # свойство домена покрывает поддомен
    assert site.ga4_property_id is None  # ресурс GA4 относился к прежнему адресу


def test_only_owner_changes_google(genv, web, db, gw, ggw):
    from fastapi.testclient import TestClient
    from test_connections import make_member

    from echo_api.models import Membership

    sign_in(web)
    put_site(web)
    make_member(db, db.scalar(select(Membership.client_id)))
    gw.info = y.YandexUser("2002", "petr", "Петр")
    member = TestClient(app, follow_redirects=False)
    sign_in(member)
    url = start(web)  # владелец начал, а вернулся с этим state участник: не принимаем
    r = member.get("/auth/google/callback", params={"code": "c", "state": state_of(url)})
    assert query_of(r)["connect_error"] == ["oauth_failed"]
    denied = {"error": "owner_only"}
    for call in (
        member.post("/api/connections/google/start", headers=H),
        member.post("/api/connections/google/discover", headers=H),
        member.delete("/api/connections/google", headers=H),
        member.put("/api/site/google", json={"ga4_property_id": "1"}, headers=H),
    ):
        assert call.status_code == 403 and call.json() == denied
    assert gconn(db) is None


# ---- соседние модули ------------------------------------------------------------------------------

def test_backup_check_counts_google_by_its_provider(genv, web, db, gw, ggw):
    sign_in(web)
    connect(web)
    with session_factory()() as s:
        res = backup_check.check(s)
        s.rollback()
    assert res["google"] == (2, 0) and res["yandex"] == (2, 0)


def test_token_health_skips_google(genv, web, db, gw, ggw):
    sign_in(web)
    connect(web)
    seen = []

    class Api:
        def check(self, token):
            seen.append(token)
            return "ok"

    token_health.run(session_factory(), gw, Api(), notify=lambda text: True)
    assert G_ACCESS not in seen and len(seen) == 1


def test_rewrap_keeps_google_binding(genv, web, db, gw, ggw, monkeypatch):
    sign_in(web)
    connect(web)
    old = crypto.generate_key()
    monkeypatch.setenv("TOKEN_ENC_KEY", old)
    connect(web, "c-old")  # записано старым ключом
    monkeypatch.setenv("TOKEN_ENC_KEY_PREV", old)
    monkeypatch.setenv("TOKEN_ENC_KEY", crypto.generate_key())
    done, unreadable = connections.rewrap_all(db)
    assert done >= 2 and unreadable >= 0
    c = gconn(db)
    assert crypto.decrypt(c.access_token_enc, c.client_id, "google", "access") == G_ACCESS


def test_digest_tells_to_reconnect_google_not_to_log_in(genv, web, db, gw, ggw):
    from echo_api.notify import digest

    sign_in(web)
    connect(web)
    c = gconn(db)
    connections.mark_needs_action(db, c, "api_rejected", used=bytes(c.access_token_enc))
    from echo_api.models import now

    lines = digest.collect(db, c.client_id, ["connections"], now(), now())
    assert lines == ["Подключение Google требует действия: подключите Google заново в кабинете"]


# ---- приемка PR 339 (F1, F2, F5): переподключение, смена аккаунта, слияние аккаунтов ----------------------------

class RealGateway:
    """Настоящий google_oauth.exchange_code с подставленным ответом Google: проверяем отзыв пустого согласия."""

    def __init__(self, replies):
        self.replies = iter(replies)
        self.revoked = []

    def exchange_code(self, code, revoke_missing=True):
        return g.exchange_code(code, post=lambda u, d, h: next(self.replies), revoker=self.revoked.append,
                               revoke_missing=revoke_missing)

    def revoke(self, token):
        self.revoked.append(token)
        return True


def _real(replies):
    gw = RealGateway(replies)
    app.dependency_overrides[get_google_gateway] = lambda: gw
    return gw


def _reply(access, refresh, scope):
    return {"access_token": access, "refresh_token": refresh, "expires_in": 3600, "scope": scope}


def test_reconnect_without_scopes_does_not_revoke_working_grant(genv, web, db, gw):
    """F1: клиент подключен, при переподключении снял обе галочки. Выданный пустой токен у Google не отзываем: отзыв
    мог бы снять весь грант вместе с прежним refresh-токеном, а наша строка осталась бы active."""
    real = _real([_reply("a1", "r1", BOTH), _reply("a2", "r2", "openid")])
    sign_in(web)
    assert query_of(connect(web)) == {"connected": ["google"]}
    assert query_of(connect(web, "c2")) == {"connect_error": ["scopes_missing"], "provider": ["google"]}
    assert real.revoked == []  # у Google ничего не отозвано
    c = gconn(db)
    assert c.status == "active"
    assert crypto.decrypt(c.refresh_token_enc, c.client_id, "google", "refresh") == "r1"  # прежний доступ цел


def test_first_connect_without_scopes_still_revokes_issued_token(genv, web, db, gw):
    """Рабочего подключения нет: выданный токен без прав отзываем (лучшее усилие), строки не создаем."""
    real = _real([_reply("a2", "r2", "openid")])
    sign_in(web)
    assert query_of(connect(web)) == {"connect_error": ["scopes_missing"], "provider": ["google"]}
    assert real.revoked == ["r2"]
    assert gconn(db) is None


def test_reconnect_after_disconnect_is_first_connect_for_revoke(genv, web, db, gw):
    """Отключенное подключение (revoked) не считается рабочим: пустое согласие отзывается как при первом подключении."""
    real = _real([_reply("a1", "r1", BOTH), _reply("a2", "r2", "")])
    sign_in(web)
    connect(web)
    assert web.delete("/api/connections/google", headers=H).status_code == 200
    real.revoked.clear()
    assert query_of(connect(web, "c2"))["connect_error"] == ["scopes_missing"]
    assert real.revoked == ["r2"]
    assert gconn(db).status == "revoked"


def test_reconnect_without_refresh_drops_previous_refresh(genv, web, db, gw):
    """F2: ответ без refresh_token (другой аккаунт Google) не оставляет прежний refresh рядом с новым access."""
    _real([_reply("acc-A", "ref-A", BOTH), _reply("acc-B", None, BOTH)])
    sign_in(web)
    connect(web)
    connect(web, "c2")
    c = gconn(db)
    assert crypto.decrypt(c.access_token_enc, c.client_id, "google", "access") == "acc-B"
    assert c.refresh_token_enc is None  # чужой refresh не остался; через час доступ кончится, клиент подключит заново
    assert (c.status, c.reason) == ("needs_action", "no_refresh_token")  # «подключено» было бы неправдой


def test_yandex_reconnect_without_refresh_keeps_refresh_for_same_account(env, db):
    """Правило F2 только для Google: у Яндекса при том же аккаунте прежний refresh остается."""
    import uuid as _uuid

    from echo_api.models import Client

    client = Client(name="Я", slug="y-%s" % _uuid.uuid4().hex[:6])
    db.add(client)
    db.flush()
    connections.save_tokens(db, client.id, None, "uid1", y.Tokens("a1", "r1", 9999999999, " ".join(y.SCOPES)))
    connections.save_tokens(db, client.id, None, "uid1", y.Tokens("a2", None, 9999999999, " ".join(y.SCOPES)))
    c = connections.get(db, client.id)
    assert crypto.decrypt(c.refresh_token_enc, client.id, "yandex", "refresh") == "r1"
    db.rollback()


def test_client_with_google_access_is_not_dropped_on_merge(genv, web, db, gw, ggw):
    """F5: слияние не удаляет клиента с рабочим доступом Google (токены стерлись бы каскадом, не отозванные у Google);
    после «Отключить» (revoked) такой клиент снова пустой."""
    from echo_api import auth_service as svc
    from echo_api.models import AppUser

    sign_in(web)
    user = db.scalar(select(AppUser))
    assert svc._droppable(db, user) is True
    db.rollback()  # проверка блокирует клиента (FOR UPDATE) до конца транзакции: без отката подключение зависнет
    connect(web)
    db.expire_all()
    assert svc._droppable(db, user) is False
    db.rollback()
    assert web.delete("/api/connections/google", headers=H).status_code == 200
    db.expire_all()
    assert svc._droppable(db, user) is True
    db.rollback()


def test_merge_waits_for_reconnect_and_keeps_client_with_working_google(genv, db):
    """Приемка PR 425, N2: строка Google была revoked, переподключение обновило ее до active и еще не зафиксировало.
    Проверка слияния ждет эту строку (FOR UPDATE без фильтра по статусу), после фиксации видит active и клиента
    не удаляет: токены не стираются каскадом без отзыва у Google."""
    import threading
    import time
    import uuid

    from sqlalchemy import text

    from echo_api import auth_service as svc
    from echo_api.models import AppUser, Client, Membership

    user = AppUser(email="race@x.ru", display_name="race", platform_role="client")
    client = Client(name="race", slug="race-" + uuid.uuid4().hex[:6])
    db.add_all([user, client])
    db.flush()
    db.add(Membership(user_id=user.id, client_id=client.id, role="owner"))
    db.commit()
    uid, cid = user.id, client.id
    connections.save_tokens(db, cid, None, "", y.Tokens("a0", "r0", 9999999999, BOTH), provider="google")
    connections.revoke(db, cid, provider="google")

    flushed, go, errors, result = threading.Event(), threading.Event(), [], {}
    factory = session_factory()

    def reconnect():
        try:
            with factory() as s1:
                orig = s1.commit

                def slow_commit():
                    s1.flush()  # строка обновлена до active, блокировка взята, транзакция не закончена
                    flushed.set()
                    go.wait(10)
                    orig()

                s1.commit = slow_commit
                connections.save_tokens(s1, cid, None, "", y.Tokens("a1", "r1", 9999999999, BOTH), provider="google")
        except Exception as e:  # pragma: no cover
            errors.append(e)

    def merge():
        try:
            with factory() as s2:
                result["droppable"] = svc._droppable(s2, s2.get(AppUser, uid))
                s2.rollback()
        except Exception as e:  # pragma: no cover
            errors.append(e)

    t1 = threading.Thread(target=reconnect)
    t1.start()
    t2 = threading.Thread(target=merge)
    try:
        assert flushed.wait(10)
        t2.start()
        waiting = False
        for _ in range(100):  # ждем, пока база покажет ожидание блокировки (не по времени)
            waiting = db.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                                     "AND datname = current_database()")) > 0
            db.rollback()
            if waiting:
                break
            time.sleep(0.1)
        assert waiting and t2.is_alive()  # проверка ждет строку Google, а не читает устаревший revoked
    finally:
        go.set()
    t1.join(10)
    t2.join(10)
    assert not t1.is_alive() and not t2.is_alive() and errors == []
    assert result["droppable"] is False
    db.expire_all()
    assert db.get(Client, cid) is not None
    assert gconn(db).status == "active"


# ---- несколько сайтов в одном аккаунте (Issue #436): Google подключается к выбранному сайту ------------

def _google_conns(db):
    query = select(Connection).where(Connection.provider == "google")
    return {str(c.client_id): c for c in db.scalars(query.execution_options(populate_existing=True))}


def _new_project(web, name="Лида", site_url="lida-ai.ru"):
    r = web.post("/api/projects", json={"name": name, "site_url": site_url}, headers=H)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _start_at(web, project_id):
    r = web.post("/api/connections/google/start", headers={**H, "X-Echo-Project": project_id})
    assert r.status_code == 200, r.text
    return r.json()["url"]


def test_google_connects_to_the_selected_site_not_the_oldest_one(genv, web, db, gw, ggw):
    sign_in(web)
    first = web.get("/api/me").json()["client"]["id"]
    second = _new_project(web)
    r = web.get("/auth/google/callback", params={"code": "c", "state": state_of(_start_at(web, second))})
    assert query_of(r) == {"connected": ["google"]}
    got = _google_conns(db)
    assert set(got) == {second} and got[second].status == "active"
    assert crypto.decrypt(got[second].access_token_enc, got[second].client_id, "google", "access") == G_ACCESS
    # подключение под первым сайтом не трогает второй
    ggw.scope = g.GA4_SCOPE
    r = web.get("/auth/google/callback", params={"code": "c", "state": state_of(_start_at(web, first))})
    assert query_of(r) == {"connected": ["google"]}
    got = _google_conns(db)
    assert set(got) == {first, second}
    assert got[first].scopes == g.GA4_SCOPE and got[second].scopes == " ".join(sorted(BOTH.split()))
    # состояние подключения видно в сайте, из которого смотрят
    me_second = web.get("/api/me", headers={"X-Echo-Project": second}).json()
    me_first = web.get("/api/me", headers={"X-Echo-Project": first}).json()
    assert [c["provider"] for c in me_second["connections"]] == ["google"]
    assert [c["provider"] for c in me_first["connections"]] == ["yandex", "google"]


def test_google_state_of_a_foreign_or_forged_site_is_refused(genv, web, db, gw, ggw):
    sign_in(web)
    first = web.get("/api/me").json()["client"]["id"]
    second = _new_project(web)
    state = state_of(_start_at(web, second))
    payload, sig = state.split(".", 1)
    data = json.loads(y._unb64(payload))
    assert data["c"] == g.client_ref(second)
    data["c"] = g.client_ref(first)  # подмена сайта в подписанных данных: подпись не сходится
    forged = y._b64(json.dumps(data).encode()) + "." + sig
    r = web.get("/auth/google/callback", params={"code": "c", "state": forged})
    assert query_of(r)["connect_error"] == ["oauth_failed"] and not _google_conns(db)
    # чужой сайт, в котором человека нет, и несуществующий: одинаковый отказ, ничего не записано
    petr = web_user(gw, "2002", "petr")
    foreign = petr.get("/api/me").json()["client"]["id"]
    for ref in (foreign, "00000000-0000-0000-0000-000000000000", "not-a-uuid"):
        data["c"] = g.client_ref(ref)
        bad = y._b64(json.dumps(data).encode()) + "." + sig
        r = web.get("/auth/google/callback", params={"code": "c", "state": bad})
        assert query_of(r)["connect_error"] == ["oauth_failed"], ref
    assert not _google_conns(db)
    assert count(db, Client) == 3 and count(db, AppUser) == 2  # ничего не создано


def test_google_start_for_a_site_where_the_person_is_only_a_member_is_refused(genv, web, db, gw, ggw):
    sign_in(web)
    own = web.get("/api/me").json()["client"]["id"]
    petr = web_user(gw, "2002", "petr")
    shared = petr.get("/api/me").json()["client"]["id"]
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    db.add(Membership(user_id=uid, client_id=uuid.UUID(shared), role="member"))
    db.commit()
    r = web.post("/api/connections/google/start", headers={**H, "X-Echo-Project": shared})
    assert r.status_code == 403 and r.json() == {"error": "owner_only"}
    assert web.post("/api/connections/google/start", headers={**H, "X-Echo-Project": own}).status_code == 200
