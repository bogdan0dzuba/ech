"""Подключение Google Search Console и GA4 клиента (Issue #332): OAuth, хранение, поиск, выбор, отключение."""
import io
import json
import urllib.error
import uuid
from urllib.parse import parse_qs, urlparse

import pytest
from helpers import ORIGIN, count, sign_in, state_of
from notify_support import web_user
from sqlalchemy import delete, func, select, text, update

from echo_api import backup_check, connections, crypto, site_check, token_health
from echo_api import google_api as ga
from echo_api import google_oauth as g
from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.google_api import ApiError, GoogleApi, get_google_api
from echo_api.google_oauth import get_google_gateway
from echo_api.main import app
from echo_api.models import AppUser, Client, Connection, Membership, Site, SiteProbe, Strategy, now

H = {"Origin": ORIGIN}
G_ACCESS, G_REFRESH = "ya29.G-ACCESS-SECRET", "1//G-REFRESH-SECRET"
BOTH = g.GSC_SCOPE + " " + g.GA4_SCOPE

@pytest.fixture(autouse=True)
def _index_gate_stub(monkeypatch):
    """Калитка индексации (Issue #609) идет в token_health после сборщиков и читает базу; здесь фабрика сессий
    подменена, поэтому шаг калитки подменен пустым итогом (его проверяет tests/test_index_gate.py)."""
    from collections import Counter as _Counter
    monkeypatch.setattr("echo_api.index_gate.run", lambda *a, **k: _Counter())
    monkeypatch.setattr("echo_api.repo_health.run", lambda *a, **k: _Counter())  # доступы к репозиторию (#824)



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
        # точечное чтение одного ресурса (Issue #494): {property_id: потоки или код ошибки ApiError}; нет записи: сбой
        self.point = {}
        self.point_calls = []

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

    def ga4_property(self, token, property_id):
        self.tokens.append(token)
        self.point_calls.append(property_id)
        got = self.point.get(property_id, "unavailable")
        if isinstance(got, str):
            raise ApiError(got)
        return {"property_id": property_id, "name": "", "account": "", "streams": [dict(x) for x in got]}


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
    url, nonce = g.start(b"k" * 40, "c1", "s1", y.MemoryNonceStore(), ga4=True)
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


def test_ga4_property_reads_one_resource_with_the_same_parser_and_maps_404():
    """Точечное чтение (Issue #494): один запрос потоков, тот же разбор; 404 не путается с сетевым сбоем."""
    seen = []

    def request(method, url, headers, body=None):
        seen.append((method, url))
        if url == ga.GA_STREAMS % "111":
            return {"dataStreams": [
                {"type": "WEB_DATA_STREAM", "webStreamData": {"measurementId": "G-ABC1234", "defaultUri": "https://example.ru"}},
                {"type": "ANDROID_APP_DATA_STREAM"},
                {"type": "WEB_DATA_STREAM", "webStreamData": {"measurementId": "<b>", "defaultUri": "https://y.ru"}}]}
        if url == ga.GA_STREAMS % "222":
            raise ApiError("forbidden", 403)
        if url == ga.GA_STREAMS % "333":
            raise ApiError("unavailable", 404)
        if url == ga.GA_STREAMS % "444":
            raise ApiError("unavailable", 503)
        raise AssertionError(url)

    api = GoogleApi(request=request)
    assert api.ga4_property("T", "111") == {"property_id": "111", "name": "", "account": "", "streams": [
        {"measurement_id": "G-ABC1234", "uri": "https://example.ru"}, {"measurement_id": None, "uri": "https://y.ru"}]}
    assert seen == [("GET", ga.GA_STREAMS % "111")]  # ровно один запрос, без списка
    for pid, code in (("222", "forbidden"), ("333", "not_found"), ("444", "unavailable")):
        with pytest.raises(ApiError) as e:
            api.ga4_property("T", pid)
        assert e.value.code == code, pid
    for bad in ("../1", "1 2", "properties/1", "0424242", "0", "-1", "1" * 21):  # в том числе ведущие нули
        with pytest.raises(ApiError) as e:
            api.ga4_property("T", bad)
        assert e.value.code == "bad_id"
    assert len(seen) == 4  # неверный номер ушел до запроса


def test_http_error_carries_status_and_404_stays_unavailable_for_the_rest(monkeypatch):
    """_http передает статус ответа; общий код 404 остается unavailable (коды списка и сбора чисел не меняются), а
    точечное чтение ресурса различает его по статусу (not_found). Тело ответа и токен в ошибку не попадают."""
    def raising(code):
        def opener(req, timeout=20):
            body = io.BytesIO(b'{"error": {"message": "SECRET-BODY"}}')
            raise urllib.error.HTTPError(req.full_url, code, "x", {}, body)
        return opener

    for code, expected in ((404, "unavailable"), (403, "forbidden"), (401, "token_rejected"), (503, "unavailable")):
        monkeypatch.setattr(ga._OPENER, "open", raising(code))
        with pytest.raises(ApiError) as e:
            ga._http("GET", ga.GA_STREAMS % "1", {"Authorization": "Bearer SECRET-TOKEN"})
        assert (e.value.code, e.value.status) == (expected, code)
        assert "SECRET" not in str(e.value) and e.value.__cause__ is None
    monkeypatch.setattr(ga._OPENER, "open", raising(404))
    with pytest.raises(ApiError) as e:
        GoogleApi().ga4_property("SECRET-TOKEN", "1")
    assert e.value.code == "not_found" and "SECRET" not in str(e.value)
    with pytest.raises(ApiError) as e:
        GoogleApi().ga4_properties("SECRET-TOKEN")
    assert e.value.code == "unavailable"  # список: 404 прежний код
    assert ApiError("x").status is None


def test_ga4_property_403_with_a_rate_or_quota_reason_is_rate_limited_other_403_stay_forbidden(monkeypatch):
    """403 из-за лимита или квоты не «нет доступа к ресурсу» (Issue #494): в точечном чтении это rate_limited. Остальные
    вызовы и общий код 403 не меняются. Формат ответов Admin API живьем не проверен."""
    def raising(body):
        def opener(req, timeout=20):
            raise urllib.error.HTTPError(req.full_url, 403, "x", {}, io.BytesIO(json.dumps(body).encode()))
        return opener

    rate_bodies = [
        {"error": {"errors": [{"reason": "rateLimitExceeded"}]}},
        {"error": {"errors": [{"reason": "userRateLimitExceeded"}]}},
        {"error": {"errors": [{"reason": "quotaExceeded"}]}},
        {"error": {"details": [{"reason": "RATE_LIMIT_EXCEEDED"}]}},
        {"error": {"status": "RESOURCE_EXHAUSTED", "message": "SECRET-BODY"}},
    ]
    for body in rate_bodies:
        monkeypatch.setattr(ga._OPENER, "open", raising(body))
        with pytest.raises(ApiError) as e:
            GoogleApi().ga4_property("SECRET-TOKEN", "1")
        assert e.value.code == "rate_limited" and "SECRET" not in str(e.value), body
        with pytest.raises(ApiError) as e:  # общий код 403 прежний: список, проверка живости и сбор чисел его не знают
            GoogleApi().ga4_streams("SECRET-TOKEN", "1")
        assert e.value.code == "forbidden", body
    for body, code in (({"error": {"errors": [{"reason": "forbidden"}]}}, "forbidden"),
                       ({"error": {"status": "PERMISSION_DENIED"}}, "forbidden"),
                       ({"error": {"errors": [{"reason": "insufficientPermissions"}]}}, "scope_missing"),
                       ({"error": {"details": [{"reason": "SERVICE_DISABLED"}]}}, "app_unavailable"),
                       ({"error": {"status": ["x"]}}, "forbidden"), ("не json", "forbidden")):
        monkeypatch.setattr(ga._OPENER, "open", raising(body))
        with pytest.raises(ApiError) as e:
            GoogleApi().ga4_property("T", "1")
        assert e.value.code == code, body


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
    for bad in ("../1", "1 2", "properties/1", "0424242", "0", "-1", "1" * 21):
        with pytest.raises(ApiError):
            api.ga4_totals("T", bad, "a", "b")
    with pytest.raises(ApiError):
        api.gsc_totals("T", "ftp://x/", "a", "b")


def test_generative_totals_request_and_parsing():
    """gsc_generative_totals (Issue #605): тот же метод чтения, параметр scope=generativeAi, без разрезов и фильтров;
    позиции в ответе нет; строк нет = None; ответ с позицией (параметр не подействовал) не принимается."""
    replies = {}

    def request(method, url, headers, body=None):
        assert method == "POST"
        replies["url"], replies["body"] = url, body
        return replies.get("reply", {})

    api = GoogleApi(request=request)
    assert api.gsc_generative_totals("T", "sc-domain:example.ru", "2026-11-01", "2026-11-28") is None
    assert replies["url"].endswith("/sites/sc-domain%3Aexample.ru/searchAnalytics/query")
    assert replies["body"] == {"startDate": "2026-11-01", "endDate": "2026-11-28", "dataState": "final",
                               "scope": "generativeAi"}  # ни dimensions, ни фильтров по запросу или странице
    replies["reply"] = {"rows": [{"clicks": 4, "impressions": 90, "ctr": 0.0444}]}
    assert api.gsc_generative_totals("T", "https://example.ru/", "a", "b") == {
        "impressions": 90, "clicks": 4, "ctr": 0.0444}
    replies["reply"] = {"rows": [{"clicks": 0, "impressions": 0, "ctr": 0, "position": None}]}
    assert api.gsc_generative_totals("T", "https://example.ru/", "a", "b") == {
        "impressions": 0, "clicks": 0, "ctr": 0.0}  # нулевые числа Google это ноль, а не «нет данных»


@pytest.mark.parametrize("row", [
    {"clicks": 4, "impressions": 90, "ctr": 0.04, "position": 8.4},  # общий ответ без действия scope
    {"clicks": 4, "impressions": 90, "ctr": 0.04, "position": 0},
    {"clicks": 4, "impressions": 90},  # нет CTR
    {"impressions": 90, "ctr": 0.04},  # нет кликов
    {"clicks": -1, "impressions": 90, "ctr": 0.04},
    {"clicks": 4, "impressions": -5, "ctr": 0.04},
    {"clicks": 4, "impressions": 90, "ctr": float("nan")},
    {"clicks": 4, "impressions": 90, "ctr": float("inf")},
    {"clicks": 4, "impressions": 90, "ctr": -0.1},
    {"clicks": "много", "impressions": 90, "ctr": 0.04},
    {"clicks": None, "impressions": 90, "ctr": 0.04},
    "строка вместо объекта", 7, None,
])
def test_generative_totals_rejects_wrong_rows(row):
    api = GoogleApi(request=lambda *a, **k: {"rows": [row]})
    with pytest.raises(ApiError) as e:
        api.gsc_generative_totals("T", "sc-domain:example.ru", "a", "b")
    assert e.value.code == "unavailable"


def test_generative_totals_rejects_bad_site_before_any_request():
    def request(*a, **k):
        raise AssertionError("запрос не должен уйти")

    api = GoogleApi(request=request)
    for bad in ("ftp://x/", "", None, "sc-domain:", "javascript:1"):
        with pytest.raises(ApiError) as e:
            api.gsc_generative_totals("T", bad, "a", "b")
        assert e.value.code == "bad_id"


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


def test_exact_property_is_never_wider_or_narrower_than_the_site():
    assert ga.gsc_exact("sc-domain:example.ru", "https://www.example.ru")
    assert ga.gsc_exact("https://www.example.ru/", "https://example.ru")
    assert not ga.gsc_exact("sc-domain:www.example.ru", "https://example.ru")
    assert not ga.gsc_exact("sc-domain:example.ru", "https://shop.example.ru")
    assert not ga.gsc_exact("sc-domain:shop.example.ru", "https://example.ru")
    assert ga.gsc_exact("sc-domain:xn--e1afmkfd.xn--p1ai", "https://пример.рф")


@pytest.mark.parametrize("site_url", ["https://zeta.ru", "https://www.zeta.ru"])
def test_order_of_properties_is_the_rule(site_url):
    """Алфавит подсказать не может: «www» здесь раньше имени сайта."""
    near = {"https://zeta.ru": "https://www.zeta.ru/", "https://www.zeta.ru": "https://zeta.ru/"}[site_url]
    want = ["sc-domain:zeta.ru", "sc-domain:www.zeta.ru", site_url + "/", near, "http://zeta.ru/", near + "a/"]
    assert sorted(reversed(want), key=lambda u: ga.gsc_order(u, site_url)) == want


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
    assert gapi.tokens == [G_ACCESS] * 4  # выбор сразу после подключения и сам поиск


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


# старое окно и поздний возврат из Google (Issue #1206, раунд 14)

def _version(web):
    return {c["provider"]: c for c in web.get("/api/me").json()["connections"]}["google"]["version"]


def test_disconnect_of_replaced_google_neither_erases_nor_revokes(genv, web, db, gw, ggw):
    sign_in(web)
    connect(web)
    shown = _version(web)
    connect(web, "b")
    r = web.delete("/api/connections/google", params={"expected": shown}, headers=H)
    assert r.status_code == 409 and r.json() == {"error": "connection_changed"}
    assert ggw.revoked == [] and gconn(db).status == "active" and gconn(db).refresh_token_enc is not None
    r = web.delete("/api/connections/google", params={"expected": _version(web)}, headers=H)
    assert r.json() == {"google_revoked": True} and ggw.revoked == [G_REFRESH]
    # повтор после обрыва связи: уже отключено, экран советует проверить доступы в аккаунте Google
    r = web.delete("/api/connections/google", params={"expected": shown}, headers=H)
    assert r.json() == {"google_revoked": False} and ggw.revoked == [G_REFRESH]


def test_late_google_return_does_not_restore_access(genv, web, db, gw, ggw):
    sign_in(web)
    connect(web)
    late = start(web)
    web.delete("/api/connections/google", headers=H)
    ggw.revoked.clear()
    r = web.get("/auth/google/callback", params={"code": "c", "state": state_of(late)})
    assert query_of(r)["connect_error"] == ["superseded"]
    c = gconn(db)
    assert c.status == "revoked" and c.access_token_enc is None and c.refresh_token_enc is None
    assert ggw.revoked == []  # отзыв погасил бы все разрешения этого аккаунта, в том числе других проектов
    connect(web)
    assert gconn(db).status == "active"


@pytest.mark.parametrize("field, old, new", [
    ("gsc_site_url", "https://example.ru/", "sc-domain:example.ru"),
    ("ga4_property_id", "111", "333"),
])
def test_old_clear_does_not_remove_new_google_choice(genv, web, db, gw, ggw, gapi, field, old, new):
    sign_in(web)
    put_site(web)
    connect(web)
    db.execute(update(Site).values({field: new}))
    db.commit()
    url = web.get("/api/me").json()["site"]["url"]

    def clear(**expected):
        return web.put("/api/site/google", json={field: None, "expected": expected}, headers=H)

    def saved():
        db.expire_all()
        return db.scalar(select(getattr(Site, field)))

    for stale in ({"url": url, field: old}, {"url": "https://www.example.ru", field: new}, {field: None}):
        r = clear(**stale)
        assert r.status_code == 409 and r.json() == {"error": "site_changed"}, stale
        assert saved() == new
    gapi.tokens.clear()
    r = web.put("/api/site/google", json={"ga4_property_id": "111", "expected": {field: old + "0"}}, headers=H)
    assert r.json() == {"error": "site_changed"} and gapi.tokens == []  # Google о ресурсе не спрашиваем
    assert clear(url=url, **{field: new}).status_code == 200 and saved() is None


def test_google_choice_changed_while_the_list_was_read_is_kept(genv, web, db, gw, ggw, gapi):
    """Первая сверка прошла, но пока Google отвечал, в другом окне выбрали иное: вторая сверка под блокировкой."""
    sign_in(web)
    put_site(web)
    connect(web)
    read = gapi.ga4_properties

    def changed_meanwhile(token):
        with session_factory()() as second:
            second.execute(update(Site).values(ga4_property_id="333"))
            second.commit()
        return read(token)

    gapi.ga4_properties = changed_meanwhile
    r = web.put("/api/site/google", json={"ga4_property_id": "111", "ga4_consent": True,
                                          "expected": {"ga4_property_id": None}}, headers=H)
    assert r.status_code == 409 and r.json() == {"error": "site_changed"}
    db.expire_all()
    assert db.scalar(select(Site.ga4_property_id)) == "333"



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
    spent = []  # каждое чтение потоков занимает 100 секунд
    monkeypatch.setattr(ga.time, "monotonic", lambda: 100.0 * len(spent))

    def request(method, url, headers, body=None):
        if url.startswith(ga.GA_ACCOUNTS):
            return {"accountSummaries": [{"propertySummaries": [
                {"property": "properties/1"}, {"property": "properties/2"}, {"property": "properties/3"}]}]}
        spent.append(url)
        return {"dataStreams": []}

    props = GoogleApi(request=request).ga4_properties("T")
    assert [p["streams"] for p in props] == [[], None, None] and len(spent) == 1


def paged(streams, accounts):
    """Настоящий GoogleApi: списки потоков и ресурсов разложены по страницам."""
    asked = []

    def request(method, url, headers, body=None):
        asked.append(url)
        kind, pages = ("accountSummaries", accounts) if url.startswith(ga.GA_ACCOUNTS) else ("dataStreams", streams)
        n = int(parse_qs(urlparse(url).query).get("pageToken", ["0"])[0])
        return {kind: pages[n], **({"nextPageToken": str(n + 1)} if n + 1 < len(pages) else {})}

    return GoogleApi(request=request), asked


def web_stream(uri):
    return {"type": "WEB_DATA_STREAM", "webStreamData": {"measurementId": "G-ABC1234", "defaultUri": uri}}


def summary(pid):
    return [{"displayName": "A", "propertySummaries": [{"property": "properties/%s" % pid, "displayName": "P"}]}]


def test_streams_on_the_next_page_belong_to_the_property_too():
    from echo_api.access_providers import exclusive_ga4
    api, asked = paged([[web_stream("https://example.ru")], [web_stream("https://other.ru")]], [summary(111)])
    prop = api.ga4_property("T", "111")
    assert [s["uri"] for s in prop["streams"]] == ["https://example.ru", "https://other.ru"]
    assert exclusive_ga4(prop, "example.ru") is False and len(asked) == 2


def test_property_on_the_fourth_page_can_be_chosen(genv, web, db, gw, ggw, gapi):
    sign_in(web)
    put_site(web)
    connect(web)
    db.execute(update(Site).values(ga4_property_id=None))
    db.commit()
    api, asked = paged([[web_stream("https://example.ru")]], [summary(n) for n in (1, 2, 3, 4)])
    app.dependency_overrides[get_google_api] = lambda: api
    assert web.put("/api/site/google", headers={"Origin": ORIGIN}, json={"ga4_property_id": "4"}).status_code == 200
    assert all("pageSize=200" in u for u in asked if u.startswith(ga.GA_ACCOUNTS))


@pytest.mark.parametrize("slow", [False, True])
def test_list_that_does_not_end_is_a_failure(monkeypatch, slow):
    """Не дочитали: не «ресурса нет» и не «все потоки одного сайта»."""
    endless = [[web_stream("https://example.ru")]] * (3 if slow else ga.MAX_PAGES + 1)
    api, asked = paged(endless, [summary(111)] * len(endless))
    if slow:
        monkeypatch.setattr(ga, "STREAMS_BUDGET", -1)
    for read in (lambda: api.ga4_property("T", "111"), lambda: api.ga4_properties("T")):
        asked.clear()
        with pytest.raises(ApiError) as e:
            read()
        assert e.value.code == "unavailable" and len(asked) == (1 if slow else ga.MAX_PAGES)
    api, _ = paged(endless, [summary(111)])
    assert slow or api.ga4_properties("T")[0]["streams"] is None


def test_rejected_addresses_do_not_hide_that_the_list_is_cut():
    sites = [{"siteUrl": "bad:%d" % n} for n in range(3)] + [{"siteUrl": "https://s%d.ru/" % n} for n in range(120)]
    assert len(GoogleApi(request=lambda *a: {"siteEntry": sites}).gsc_sites("T")) == ga.MAX_ITEMS


def test_long_list_is_cut_without_reading_the_rest():
    many = [{"propertySummaries": [{"property": "properties/%d" % n} for n in range(1, ga.MAX_ITEMS + 5)]}]
    api, asked = paged([[]], [many] * 3)
    assert len(api.ga4_properties("T")) == ga.MAX_ITEMS
    assert len([u for u in asked if u.startswith(ga.GA_ACCOUNTS)]) == 1


def test_yandex_disconnect_keeps_google(genv, web, db, gw, ggw):
    sign_in(web)
    connect(web)
    assert web.delete("/api/connections/yandex", headers=H).status_code == 204
    assert gconn(db).status == "active"


def test_site_google_selection_validation(genv, web, db, gw, ggw, gapi):
    sign_in(web)
    assert web.put("/api/site/google", json={"gsc_site_url": "sc-domain:example.ru"}, headers=H).status_code == 409
    put_site(web)
    connect(web)  # ресурс GA4 сверяется с ресурсами клиента (Issue #494)
    for bad, code in (("javascript:x", "bad_gsc_site"), ("sc-domain:other.ru", "host_mismatch"),
                      ("https://example.ru.evil.com/", "host_mismatch")):
        r = web.put("/api/site/google", json={"gsc_site_url": bad}, headers=H)
        assert r.status_code == 422 and r.json() == {"error": code}, bad
    for bad in ("12a", "properties/1", "1" * 21, 12):
        assert web.put("/api/site/google", json={"ga4_property_id": bad}, headers=H).status_code == 422
    r = web.put("/api/site/google", json={"gsc_site_url": "https://www.example.ru/", "ga4_property_id": "111",
                                                "ga4_consent": True}, headers=H)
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


def test_site_google_domain_property_survives_subdomain_change(genv, web, db, gw, ggw, gapi):
    sign_in(web)
    put_site(web)
    connect(web)
    r = web.put("/api/site/google", json={"gsc_site_url": "sc-domain:example.ru", "ga4_property_id": "111",
                                                "ga4_consent": True}, headers=H)
    assert r.status_code == 200, r.text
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


def test_token_health_without_google_argument_checks_only_yandex(genv, web, db, gw, ggw):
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


def test_connecting_google_to_two_sites_in_two_tabs_finishes_both(genv, web, db, gw, ggw):
    """Issue #478: у каждого сайта своя cookie, вторая вкладка не сбивает первую."""
    sign_in(web)
    first, second = web.get("/api/me").json()["client"]["id"], _new_project(web)
    states = [state_of(_start_at(web, pid)) for pid in (first, second)]
    for state in states:
        r = web.get("/auth/google/callback", params={"code": "c", "state": state})
        assert query_of(r) == {"connected": ["google"]}
    assert set(_google_conns(db)) == {first, second}
    assert not [c.name for c in web.cookies.jar if "nonce" in c.name]


def test_google_does_not_accept_the_former_shared_cookie(genv, web, db, gw, ggw):
    """Решение 1897: номер попытки читается только из cookie своего проекта, прежняя общая ничего не значит."""
    sign_in(web)
    state = state_of(start(web))
    [mine] = [c for c in web.cookies.jar if c.name.startswith("echo_google_nonce_")]
    web.cookies.delete(mine.name)
    web.cookies.set("echo_google_nonce", mine.value, path=mine.path)
    r = web.get("/auth/google/callback", params={"code": "c", "state": state})
    assert query_of(r)["connect_error"] == ["oauth_failed"] and not _google_conns(db)


def test_owner_who_became_a_member_before_google_answered_connects_nothing(genv, web, db, gw, ggw):
    """Issue #478: «Подключить» нажал владелец, а вернулся из Google уже участник."""
    sign_in(web)
    state = state_of(start(web))
    db.execute(update(Membership).values(role="member"))
    db.commit()
    r = web.get("/auth/google/callback", params={"code": "c", "state": state})
    assert query_of(r) == {"connect_error": ["oauth_failed"], "provider": ["google"]}
    assert not _google_conns(db)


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


# ---- живость токенов Google (Issue #334) ---------------------------------------------------------------

class CheckGoogle:
    """Поддельные Search Console и GA4 для проверки живости: ответ задается функцией от токена и выданных прав."""

    def __init__(self):
        self.seen = []
        self.answer = lambda token, scopes: "ok"

    def check(self, token, scopes):
        self.seen.append((token, scopes))
        return self.answer(token, scopes)


class CheckYandex:
    def __init__(self):
        self.seen = []

    def check(self, token):
        self.seen.append(token)
        return "ok"


class Notes:
    def __init__(self, ok=True):
        self.sent, self.ok = [], ok

    def __call__(self, message):
        self.sent.append(message)
        return self.ok


@pytest.fixture
def gcheck():
    return CheckGoogle()


def hrun(gw, ggw, gcheck, notes=None, yandex=None):
    return token_health.run(session_factory(), gw, yandex or CheckYandex(), notes or Notes(), google=(ggw, gcheck))


def set_g(db, **values):
    from sqlalchemy import update

    db.execute(update(Connection).where(Connection.provider == "google").values(**values))
    db.commit()


def expire(db):
    from datetime import timedelta

    from echo_api.models import now

    set_g(db, expires_at=now() - timedelta(minutes=5))


def g_access(c):
    return crypto.decrypt(c.access_token_enc, c.client_id, "google", "access")


def g_refresh(c):
    return crypto.decrypt(c.refresh_token_enc, c.client_id, "google", "refresh")


def _extra_google(db, n, prefix="c-gmass"):
    from sqlalchemy import text

    for i in range(n):
        cid = db.scalar(text("INSERT INTO client (id, name, slug, created_at) "
                             "VALUES (gen_random_uuid(), 'x', :s, now()) RETURNING id"), {"s": "%s%d" % (prefix, i)})
        db.execute(text("INSERT INTO connection (id, client_id, provider, provider_uid, scopes, status, "
                        "check_failures, access_token_enc, refresh_token_enc, expires_at, refreshed_at, created_at, "
                        "updated_at) VALUES (gen_random_uuid(), :c, 'google', '', :sc, 'active', 0, :a, :r, "
                        "now() + interval '30 minutes', now(), now(), now())"),
                   {"c": cid, "sc": BOTH, "a": crypto.encrypt("GTOK%d" % i, cid, "google", "access"),
                    "r": crypto.encrypt("GREF%d" % i, cid, "google", "refresh")})
    db.commit()


def test_google_daily_refresh_keeps_refresh_token_and_checks_new_access(genv, web, db, gw, ggw, gcheck):
    """Плановое обновление access-токена, ответ без refresh_token: прежний refresh остается, проверка новым токеном."""
    sign_in(web)
    connect(web)
    expire(db)
    notes = Notes()
    counts = hrun(gw, ggw, gcheck, notes)
    assert counts["google_ok"] == 1 and ggw.refreshed == 1 and notes.sent == []
    c = gconn(db)
    assert c.status == "active" and g_access(c) == "ya29.NEW" and g_refresh(c) == G_REFRESH
    assert [(t, set(sc.split())) for t, sc in gcheck.seen] == [("ya29.NEW", set(BOTH.split()))]
    assert c.check_result == "ok" and c.checked_at is not None


def test_google_not_expired_token_is_checked_without_refresh_until_daily_due(genv, web, db, gw, ggw, gcheck):
    from datetime import timedelta

    from echo_api.models import now

    sign_in(web)
    connect(web)
    set_g(db, expires_at=now() + timedelta(minutes=40), refreshed_at=now() - timedelta(hours=2))
    assert hrun(gw, ggw, gcheck)["google_ok"] == 1 and ggw.refreshed == 0 and gcheck.seen[0][0] == G_ACCESS
    set_g(db, refreshed_at=now() - timedelta(hours=21))  # сутки почти прошли: плановое обновление живого токена
    assert hrun(gw, ggw, gcheck)["google_ok"] == 1 and ggw.refreshed == 1 and gcheck.seen[-1][0] == "ya29.NEW"


def test_google_real_refresh_reply_without_refresh_token_keeps_it(genv, web, db, gw, ggw, gcheck):
    """Настоящий разбор ответа Google (google_oauth.refresh): refresh_token в ответе нет, прежний сохраняется."""
    sign_in(web)
    connect(web)
    expire(db)
    posts = []

    def post(url, data, headers):
        posts.append((url, data["grant_type"], data["refresh_token"]))
        return {"access_token": "ya29.REAL", "expires_in": 3599, "scope": BOTH, "token_type": "Bearer"}

    class Real:
        def refresh(self, refresh_token):
            return g.refresh(refresh_token, post=post)

    assert hrun(gw, Real(), gcheck)["google_ok"] == 1
    c = gconn(db)
    assert g_access(c) == "ya29.REAL" and g_refresh(c) == G_REFRESH
    assert posts == [(g.TOKEN_URL, "refresh_token", G_REFRESH)]


def test_google_hour_access_token_is_never_reported_as_expiring(genv, web, db, gw, ggw, gcheck):
    """У Google срок access-токена час: после обновления это не «токен истекает» (оно только у Яндекса)."""
    import time

    sign_in(web)
    connect(web)
    expire(db)
    ggw.refresh = lambda token: y.Tokens("ya29.H", None, int(time.time()) + 3599, BOTH)
    notes = Notes()
    counts = hrun(gw, ggw, gcheck, notes)
    assert counts["google_ok"] == 1 and counts["google_expiring"] == 0 and notes.sent == []


def test_google_checks_only_granted_services(genv, web, db, gw, ggw, gcheck):
    sign_in(web)
    ggw.scope = g.GSC_SCOPE  # клиент дал только Search Console: GA4 это not_granted
    connect(web)
    assert gconn(db).scopes == g.GSC_SCOPE
    notes = Notes()
    assert hrun(gw, ggw, gcheck, notes)["google_ok"] == 1
    assert gcheck.seen == [(G_ACCESS, g.GSC_SCOPE)] and notes.sent == []


def test_google_api_probe_urls_follow_granted_scopes():
    calls = []

    def request(method, url, headers, body=None):
        calls.append((method, url, headers["Authorization"]))
        return {}

    api = GoogleApi(request)
    assert api.check("T", g.GSC_SCOPE) == "ok"
    assert calls == [("GET", ga.GSC_SITES, "Bearer T")]
    calls.clear()
    assert api.check("T", g.GA4_SCOPE + " openid") == "ok"
    assert calls == [("GET", "https://analyticsadmin.googleapis.com/v1beta/accountSummaries?pageSize=1", "Bearer T")]
    calls.clear()
    assert api.check("T", BOTH) == "ok" and len(calls) == 2
    calls.clear()
    assert api.check("T", "openid") == "unavailable" and api.check("T", None) == "unavailable" and calls == []


@pytest.mark.parametrize("answers,expected", [
    (["ok", "ok"], "ok"),
    (["token_rejected", "ok"], "token_rejected"),
    (["ok", "token_rejected"], "token_rejected"),
    (["app_unavailable", "ok"], "app_unavailable"),
    (["token_rejected", "app_unavailable"], "token_rejected"),
    (["scope_missing", "ok"], "ok"),  # права в строке устарели, второй сервис жив
    (["scope_missing", "scope_missing"], "scope_missing"),  # доступ пуст: одно обновление и повтор
    (["rate_limited", "ok"], "ok"),  # токен жив: отказ второго сервиса не про живость токена
    (["forbidden", "ok"], "ok"),
    (["rate_limited", "forbidden"], "unavailable"),
    (["unavailable", "scope_missing"], "unavailable"),
])
def test_google_probe_classification(answers, expected):
    replies = iter(answers)

    def request(method, url, headers, body=None):
        code = next(replies)
        if code != "ok":
            raise ApiError(code)
        return {}

    assert GoogleApi(request).check("T", BOTH) == expected


def test_google_http_codes_map_to_probe_states(monkeypatch):
    """Разбор ответов: 401 токен, 403 SERVICE_DISABLED и accessNotConfigured наш проект, прочий 403 нет."""
    disabled = json.dumps({"error": {"code": 403, "errors": [{"reason": "accessNotConfigured"}],
                                     "details": [{"reason": "SERVICE_DISABLED"}]}}).encode()
    assert ga.error_code(401) == "token_rejected"
    assert ga.error_code(403, disabled) == "app_unavailable"
    assert ga.error_code(403, b'{"error": {"errors": [{"reason": "forbidden"}]}}') == "forbidden"
    insufficient = b'{"error": {"details": [{"reason": "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}]}}'
    assert ga.error_code(403, insufficient) == "scope_missing"
    assert ga.error_code(429) == "rate_limited" and ga.error_code(503) == "unavailable"


def test_google_api_rejection_refreshes_once_then_ok(genv, web, db, gw, ggw, gcheck):
    sign_in(web)
    connect(web)
    gcheck.answer = lambda token, scopes: "token_rejected" if token == G_ACCESS else "ok"
    notes = Notes()
    assert hrun(gw, ggw, gcheck, notes)["google_ok"] == 1
    c = gconn(db)
    assert ggw.refreshed == 1 and c.status == "active" and g_access(c) == "ya29.NEW" and notes.sent == []


def test_google_api_rejection_after_refresh_needs_action_and_digest_says_reconnect(genv, web, db, gw, ggw, gcheck):
    from echo_api.models import now
    from echo_api.notify import digest

    sign_in(web)
    connect(web)
    gcheck.answer = lambda token, scopes: "token_rejected"
    notes = Notes()
    counts = hrun(gw, ggw, gcheck, notes)
    assert counts["google_needs_action"] == 1 and ggw.refreshed == 1
    c = gconn(db)
    assert (c.status, c.reason) == ("needs_action", "api_rejected")
    assert "подключения Google" in notes.sent[0] and "Search Console или Analytics отклоняют токен" in notes.sent[0]
    assert "подключите Google заново" in notes.sent[0]
    lines = digest.collect(db, c.client_id, ["connections"], now(), now())
    assert lines == ["Подключение Google требует действия: подключите Google заново в кабинете"]
    # повторный прогон: «нужно действие» уже сообщено, Google не трогаем
    ggw.refreshed, calls = 0, len(gcheck.seen)
    notes2 = Notes()
    assert hrun(gw, ggw, gcheck, notes2)["google_needs_action"] == 1
    assert ggw.refreshed == 0 and len(gcheck.seen) == calls and notes2.sent == []


def test_google_refresh_invalid_grant_is_the_clients_needs_action(genv, web, db, gw, ggw, gcheck):
    """Доступ отозван клиентом или кончился refresh-токен режима Testing (7 дней): это не сбой нашего приложения."""
    sign_in(web)
    connect(web)
    expire(db)

    def revoked(token):
        raise y.OAuthRejected("Google OAuth HTTP 400 invalid_grant")

    ggw.refresh = revoked
    notes = Notes()
    counts = hrun(gw, ggw, gcheck, notes)
    c = gconn(db)
    assert counts["google_needs_action"] == 1 and (c.status, c.reason) == ("needs_action", "refresh_rejected")
    assert "отозвал доступ" in notes.sent[0] and "Testing" in notes.sent[0] and gcheck.seen == []
    assert c.refresh_token_enc is not None  # данные не стираем: решает клиент и мы


def test_google_planned_refresh_of_live_token_rejected_is_final_for_google(genv, web, db, gw, ggw, gcheck):
    """Ежесуточное обновление еще действующего access-токена: invalid_grant сразу «нужно действие» (у Яндекса токен
    пока работает, у Google refresh-токен без доступа бесполезен: через час доступ кончится)."""
    from datetime import timedelta

    from echo_api.models import now

    sign_in(web)
    connect(web)
    set_g(db, refreshed_at=now() - timedelta(hours=22))

    def revoked(token):
        raise y.OAuthRejected("Google OAuth HTTP 400 invalid_grant")

    ggw.refresh = revoked
    assert hrun(gw, ggw, gcheck)["google_needs_action"] == 1
    assert gconn(db).reason == "refresh_rejected"


def test_google_app_rejected_at_refresh_is_ours_not_clients(genv, web, db, gw, ggw, gcheck):
    sign_in(web)
    connect(web)
    expire(db)

    def bad_client(token):
        raise y.AppRejected("Google OAuth HTTP 401 invalid_client")

    ggw.refresh = bad_client
    notes = Notes()
    for _ in range(4):
        assert hrun(gw, ggw, gcheck, notes)["google_app_rejected"] == 1
    c = gconn(db)
    assert c.status == "active" and c.check_failures == 0
    assert notes.sent
    assert all("Google отклоняет наше приложение" in m and "GOOGLE_CLIENT_SECRET" in m for m in notes.sent)


def test_google_api_disabled_in_our_project_is_ours_not_clients(genv, web, db, gw, ggw, gcheck):
    """403 SERVICE_DISABLED и accessNotConfigured: сбой нашего приложения, клиент остается подключенным."""
    sign_in(web)
    connect(web)
    gcheck.answer = lambda token, scopes: "app_unavailable"
    notes = Notes()
    for _ in range(4):
        counts = hrun(gw, ggw, gcheck, notes)
        assert counts["google_app_unavailable"] == 1 and counts["google_needs_action"] == 0
    c = gconn(db)
    assert c.status == "active" and c.check_failures == 0 and c.check_result == "app_unavailable"
    assert ggw.refreshed == 0
    assert notes.sent and all("API выключен" in m and "Search Console API" in m for m in notes.sent)


def test_google_mass_api_rejection_does_not_touch_clients(genv, web, db, gw, ggw, gcheck):
    sign_in(web)
    connect(web)
    _extra_google(db, 3)
    gcheck.answer = lambda token, scopes: "token_rejected"
    ggw.refresh = lambda token: y.Tokens("ya29.N", None, 9999999999, BOTH)
    notes = Notes()
    counts = hrun(gw, ggw, gcheck, notes)
    assert counts["google_api_rejected_held"] == 4 and counts["google_needs_action"] == 0
    assert db.scalar(select(func.count()).select_from(Connection).where(
        Connection.provider == "google", Connection.status == "active")) == 4
    assert "у 4 из 4" in notes.sent[0] and "Google Cloud" in notes.sent[0]


def test_google_single_api_rejection_among_many_is_marked(genv, web, db, gw, ggw, gcheck):
    sign_in(web)
    connect(web)
    _extra_google(db, 3)
    ggw.refresh = lambda token: y.Tokens("ya29.N", None, 9999999999, BOTH)
    gcheck.answer = lambda token, scopes: "token_rejected" if token in (G_ACCESS, "ya29.N") else "ok"
    counts = hrun(gw, ggw, gcheck)
    assert counts["google_needs_action"] == 1 and counts["google_ok"] == 3


def test_google_mass_invalid_grant_is_marked_with_one_explaining_line(genv, web, db, gw, ggw, gcheck):
    """Режим Testing: refresh-токены всех тестовых клиентов кончаются разом (7 дней). Это не сбой нашего приложения:
    клиентам «нужно действие», нам одна поясняющая строка про Testing."""
    sign_in(web)
    connect(web)
    _extra_google(db, 3)
    expire(db)

    def revoked(token):
        raise y.OAuthRejected("Google OAuth HTTP 400 invalid_grant")

    ggw.refresh = revoked
    notes = Notes()
    counts = hrun(gw, ggw, gcheck, notes)
    assert counts["google_needs_action"] == 4 and counts["google_api_rejected_held"] == 0
    assert db.scalar(select(func.count()).select_from(Connection).where(
        Connection.provider == "google", Connection.status == "needs_action")) == 4
    assert "сразу у 4 из 4" in notes.sent[-1] and "Testing" in notes.sent[-1] and gcheck.seen == []


def test_google_single_invalid_grant_among_many_is_the_clients(genv, web, db, gw, ggw, gcheck):
    """Один отказ среди живых: клиент отозвал доступ или кончился refresh-токен режима Testing (7 дней)."""
    sign_in(web)
    connect(web)
    _extra_google(db, 3)
    expire(db)

    def refresh(token):
        if token == G_REFRESH:
            raise y.OAuthRejected("Google OAuth HTTP 400 invalid_grant")
        return y.Tokens("ya29.N", None, 9999999999, BOTH)

    ggw.refresh = refresh
    counts = hrun(gw, ggw, gcheck)
    assert counts["google_needs_action"] == 1 and counts["google_ok"] == 3
    assert db.scalar(select(Connection.reason).where(Connection.provider == "google",
                                                     Connection.status == "needs_action")) == "refresh_rejected"


def test_google_temporary_failure_alerts_after_three_runs(genv, web, db, gw, ggw, gcheck):
    sign_in(web)
    connect(web)
    gcheck.answer = lambda token, scopes: "unavailable"
    notes = Notes()
    for _ in range(2):
        assert hrun(gw, ggw, gcheck, notes)["google_unavailable"] == 1
    assert notes.sent == []
    hrun(gw, ggw, gcheck, notes)
    c = gconn(db)
    assert c.status == "active" and c.check_failures == 3
    assert len(notes.sent) == 1 and "Google недоступен" in notes.sent[0] and "Яндекс" not in notes.sent[0]


def test_google_reduced_scopes_at_refresh_check_only_remaining_service(genv, web, db, gw, ggw, gcheck):
    sign_in(web)
    connect(web)
    expire(db)
    ggw.refresh_scope = g.GA4_SCOPE  # клиент снял Search Console в аккаунте Google
    assert hrun(gw, ggw, gcheck)["google_ok"] == 1
    c = gconn(db)
    assert c.status == "active" and c.scopes == g.GA4_SCOPE
    assert gcheck.seen == [("ya29.NEW", g.GA4_SCOPE)]


def test_google_refresh_without_any_data_scope_needs_action(genv, web, db, gw, ggw, gcheck):
    sign_in(web)
    connect(web)
    expire(db)
    ggw.refresh_scope = "openid"
    notes = Notes()
    counts = hrun(gw, ggw, gcheck, notes)
    c = gconn(db)
    assert counts["google_needs_action"] == 1 and (c.status, c.reason) == ("needs_action", "scopes_missing")
    assert gcheck.seen == [] and "выданы не все права" in notes.sent[0]


def test_google_without_app_keys_is_skipped_quietly(web, db, gw, ggw, gcheck, monkeypatch):
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
    sign_in(web)
    notes = Notes()
    counts = hrun(gw, ggw, gcheck, notes)
    assert counts["google_not_configured"] == 1 and gcheck.seen == [] and ggw.refreshed == 0 and notes.sent == []
    assert counts["google_skipped_connections"] == 0
    assert not any(k.startswith("google_") and k != "google_not_configured" for k in counts)
    assert counts["ok"] == 1  # Яндекс проверен как обычно


def test_google_failure_does_not_hide_yandex_and_messages_are_separate(genv, web, db, gw, ggw, gcheck):
    sign_in(web)
    connect(web)
    gcheck.answer = lambda token, scopes: "app_unavailable"
    yandex = CheckYandex()
    yandex.check = lambda token: "token_rejected"
    notes = Notes()
    counts = hrun(gw, ggw, gcheck, notes, yandex)
    assert counts["needs_action"] == 1 and counts["google_app_unavailable"] == 1
    assert len(notes.sent) == 2
    assert notes.sent[0].startswith("Echo AI, подключения Яндекса:")
    assert notes.sent[1].startswith("Echo AI, подключения Google:")


def test_google_revoked_connection_is_not_checked(genv, web, db, gw, ggw, gcheck):
    sign_in(web)
    connect(web)
    assert web.delete("/api/connections/google", headers=H).status_code == 200
    counts = hrun(gw, ggw, gcheck)
    assert gcheck.seen == [] and not [k for k in counts if k.startswith("google_")]


def test_google_missing_key_stops_the_whole_run(genv, web, db, gw, ggw, gcheck, monkeypatch):
    sign_in(web)
    connect(web)
    monkeypatch.delenv("TOKEN_ENC_KEY")
    notes = Notes()
    counts = hrun(gw, ggw, gcheck, notes)
    assert counts["key_unavailable"] == 1 and len(notes.sent) == 1 and gcheck.seen == []


def test_google_our_code_error_is_reported_without_tokens(genv, web, db, gw, ggw, gcheck, caplog, capsys):
    import logging

    sign_in(web)
    connect(web)

    def boom(token, scopes):
        raise RuntimeError("Bearer %s %s" % (token, G_REFRESH))

    gcheck.answer = boom
    notes = Notes()
    with caplog.at_level(logging.DEBUG):
        counts = hrun(gw, ggw, gcheck, notes)
    out = capsys.readouterr()
    assert counts["google_error"] == 1 and gconn(db).status == "active"
    for place in (caplog.text, out.out, out.err, " ".join(notes.sent)):
        assert G_ACCESS not in place and G_REFRESH not in place


def test_google_reconnect_resets_health_marks(genv, web, db, gw, ggw, gcheck):
    sign_in(web)
    connect(web)
    gcheck.answer = lambda token, scopes: "token_rejected"
    notes = Notes()
    hrun(gw, ggw, gcheck, notes)
    assert gconn(db).status == "needs_action" and gconn(db).alert_kind == "needs_action"
    connect(web, "c2")  # клиент подключил заново
    c = gconn(db)
    assert c.status == "active" and c.alert_kind is None and c.checked_at is None


def test_main_exit_code_counts_google_failures(monkeypatch):
    from collections import Counter

    monkeypatch.setattr("echo_api.threads_access.daily", lambda *a, **k: Counter())  # профили Threads (#1133)
    monkeypatch.setattr(token_health, "run", lambda *a, **k: Counter(google_error=1))
    monkeypatch.setattr("echo_api.database.session_factory", lambda: None)
    monkeypatch.setattr("echo_api.google_metrics.run", lambda *a, **k: Counter())  # сбор чисел Google (#335) отдельно
    monkeypatch.setattr("echo_api.article_results.run", lambda *a, **k: Counter())  # результаты статей (#453) отдельно
    monkeypatch.setattr("echo_api.metrika_collect.run", lambda *a, **k: Counter())  # числа Яндекса (решение 118)
    monkeypatch.setattr("echo_api.webmaster_collect.run", lambda *a, **k: Counter())
    monkeypatch.setattr("echo_api.metric_days.run", lambda *a, **k: Counter())  # числа дня (#643)
    monkeypatch.setattr("echo_api.article_contribution.run", lambda *a, **k: Counter())  # вклад статей (#604)
    monkeypatch.setattr("echo_api.article_reading.run", lambda *a, **k: Counter())  # чтение статей (#858)
    monkeypatch.setattr("echo_api.post_results.run", lambda *a, **k: Counter())  # отклик постов (#1131)
    monkeypatch.setattr("echo_api.page_watch.run", lambda *a, **k: Counter())  # проверка страниц (1344)
    monkeypatch.setattr("echo_api.search_problems.run", lambda *a, **k: Counter())  # причины поиска (355)
    monkeypatch.setattr("echo_api.page_check.run", lambda *a, **k: Counter())  # своя проверка страниц (1768)
    monkeypatch.setattr("echo_api.fresh_numbers.run", lambda *a, **k: Counter())  # оперативные числа (937)
    assert token_health.main() == 1
    monkeypatch.setattr(token_health, "run", lambda *a, **k: Counter(google_not_configured=1, ok=2, busy=1))
    assert token_health.main() == 0


def test_google_empty_grant_after_refresh_is_scopes_missing(genv, web, db, gw, ggw, gcheck):
    """Все выданные сервисы отвечают «недостаточно прав» и после обновления: причина scopes_missing, не api_rejected."""
    sign_in(web)
    connect(web)
    gcheck.answer = lambda token, scopes: "scope_missing"
    notes = Notes()
    counts = hrun(gw, ggw, gcheck, notes)
    c = gconn(db)
    assert counts["google_needs_action"] == 1 and ggw.refreshed == 1
    assert (c.status, c.reason) == ("needs_action", "scopes_missing") and "выданы не все права" in notes.sent[0]


def test_google_app_failure_breaks_the_unavailable_streak(genv, web, db, gw, ggw, gcheck):
    sign_in(web)
    connect(web)
    gcheck.answer = lambda token, scopes: "unavailable"
    notes = Notes()
    for _ in range(2):
        hrun(gw, ggw, gcheck, notes)
    assert gconn(db).check_failures == 2
    gcheck.answer = lambda token, scopes: "app_unavailable"
    hrun(gw, ggw, gcheck, notes)
    assert gconn(db).check_failures == 0
    gcheck.answer = lambda token, scopes: "unavailable"
    hrun(gw, ggw, gcheck, notes)  # одна сетевая неудача после сбоя у нас не третья подряд
    assert gconn(db).check_failures == 1 and not any("недоступен" in m for m in notes.sent)


def test_google_token_issued_this_run_is_probed_again_not_refreshed_twice(genv, web, db, gw, ggw, gcheck):
    """Токен только что выдан обновлением этого прогона и отвергнут: второе обновление дало бы такой же, поэтому
    повторяем только запрос (разовый сбой 401 не переводит клиента в «нужно действие»)."""
    sign_in(web)
    connect(web)
    expire(db)
    answers = iter(["token_rejected", "ok"])
    gcheck.answer = lambda token, scopes: next(answers)
    assert hrun(gw, ggw, gcheck)["google_ok"] == 1 and ggw.refreshed == 1 and len(gcheck.seen) == 2
    assert gconn(db).status == "active"
    expire(db)
    gcheck.answer = lambda token, scopes: "token_rejected"
    counts = hrun(gw, ggw, gcheck)
    assert counts["google_needs_action"] == 1 and ggw.refreshed == 2 and gconn(db).reason == "api_rejected"


def test_google_invalid_grant_on_retry_refresh_is_the_clients_immediately(genv, web, db, gw, ggw, gcheck):
    """Токен не просрочен, запрос дал 401, повторное обновление отклонено (invalid_grant): «нужно действие»."""
    sign_in(web)
    connect(web)
    gcheck.answer = lambda token, scopes: "token_rejected"

    def revoked(token):
        raise y.OAuthRejected("Google OAuth HTTP 400 invalid_grant")

    ggw.refresh = revoked
    counts = hrun(gw, ggw, gcheck)
    assert counts["google_needs_action"] == 1 and gconn(db).reason == "refresh_rejected"


def test_google_api_disabled_outranks_other_service_ok():
    api = GoogleApi(lambda method, url, headers, body=None: (_ for _ in ()).throw(ApiError("app_unavailable"))
                    if "analyticsadmin" in url else {})
    assert api.check("T", BOTH) == "app_unavailable"


def test_google_without_app_keys_counts_skipped_and_warns(genv, web, db, gw, ggw, gcheck, monkeypatch, caplog):
    import logging

    sign_in(web)
    connect(web)
    monkeypatch.delenv("GOOGLE_CLIENT_ID")
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET")
    notes = Notes()
    with caplog.at_level(logging.WARNING):
        counts = hrun(gw, ggw, gcheck, notes)
    assert counts["google_not_configured"] == 1 and counts["google_skipped_connections"] == 1
    assert notes.sent == [] and gcheck.seen == [] and "1 подключений Google не проверены" in caplog.text
    assert G_ACCESS not in caplog.text


def test_google_crash_keeps_yandex_result_and_is_reported(genv, web, db, gw, ggw, gcheck, monkeypatch):
    sign_in(web)
    connect(web)
    real = token_health._run

    def run(factory, svc, *args):
        if svc.provider == "google":
            raise OSError("база недоступна")
        return real(factory, svc, *args)

    monkeypatch.setattr(token_health, "_run", run)
    notes = Notes()
    counts = hrun(gw, ggw, gcheck, notes)
    assert counts["ok"] == 1 and counts["google_error"] == 1
    assert "Google упала (OSError)" in notes.sent[-1]


# ---- Issue #502: «Отключить Google» стирает данные Google проекта --------------------------------------

def _seed_google_data(db, cid, gsc="sc-domain:example.ru", ga4="111"):
    """Выбор сайта и ресурса, числа Google (в том числе отметка no_rows) и числа Яндекса одного проекта."""
    from echo_api.models import SiteMetric, now

    site = db.scalar(select(Site).where(Site.client_id == cid))
    if site is None:
        site = Site(client_id=cid, url="https://example.ru", engine="wordpress",
                    webmaster_host_id="https:example.ru:443")
        db.add(site)
    site.gsc_site_url, site.ga4_property_id = gsc, ga4
    stamp = now()
    db.execute(text("DELETE FROM site_metric WHERE client_id = :c"), {"c": cid})
    db.add(SiteMetric(client_id=cid, source="google_search", subject=gsc, status="ok", fetched_at=stamp,
                      data={"impressions": 10, "clicks": 1, "ctr": 10.0, "avg_position": 3.0},
                      period_from=stamp, period_to=stamp))
    db.add(SiteMetric(client_id=cid, source="google_traffic", subject=ga4, status="error", error="no_rows",
                      fetched_at=stamp))
    db.add(SiteMetric(client_id=cid, source="search", subject="https:example.ru:443", status="ok", fetched_at=stamp,
                      data={"impressions": 5}, period_from=stamp, period_to=stamp))
    db.commit()


def _google_state(db, cid):
    """Все данные Google проекта, как они лежат в базе: токены, числа, выбор."""
    from echo_api.models import SiteMetric

    cid = uuid.UUID(str(cid))
    conn = db.scalar(select(Connection).where(Connection.client_id == cid, Connection.provider == "google")
                     .execution_options(populate_existing=True))
    site = db.scalar(select(Site).where(Site.client_id == cid).execution_options(populate_existing=True))
    metrics = db.scalars(select(SiteMetric.source).where(SiteMetric.client_id == cid,
                                                         SiteMetric.source.in_(("google_search", "google_traffic")))
                         .execution_options(populate_existing=True)).all()
    return {
        "tokens": conn is not None and (conn.access_token_enc is not None or conn.refresh_token_enc is not None),
        "metrics": sorted(metrics),
        "gsc": site.gsc_site_url if site else None,
        "ga4": site.ga4_property_id if site else None,
    }


def _yandex_metrics(db, cid):
    from echo_api.models import SiteMetric

    return db.scalars(select(SiteMetric.source).where(SiteMetric.client_id == uuid.UUID(str(cid)),
                                                      SiteMetric.source == "search")).all()


def _two_projects_and_a_stranger(genv, web, db, gw, ggw):
    sign_in(web)
    first = web.get("/api/me").json()["client"]["id"]
    second = _new_project(web)
    for pid in (first, second):
        r = web.get("/auth/google/callback", params={"code": "c", "state": state_of(_start_at(web, pid))})
        assert query_of(r) == {"connected": ["google"]}
    petr = web_user(gw, "2002", "petr")
    foreign = petr.get("/api/me").json()["client"]["id"]
    assert query_of(petr.get("/auth/google/callback", params={
        "code": "c", "state": state_of(petr.post("/api/connections/google/start", headers=H).json()["url"])
    })) == {"connected": ["google"]}
    for cid in (first, second, foreign):
        _seed_google_data(db, uuid.UUID(cid))
    return first, second, foreign


def test_disconnect_wipes_google_data_of_the_project_only(genv, web, db, gw, ggw):
    first, second, foreign = _two_projects_and_a_stranger(genv, web, db, gw, ggw)
    full = {"tokens": True, "metrics": ["google_search", "google_traffic"], "gsc": "sc-domain:example.ru", "ga4": "111"}
    assert [_google_state(db, c) for c in (first, second, foreign)] == [full, full, full]
    r = web.delete("/api/connections/google", headers={**H, "X-Echo-Project": first})
    assert r.status_code == 200 and r.json() == {"google_revoked": False, "google_shared": True}
    assert ggw.revoked == []  # отзыв снял бы разрешение всего аккаунта Google, и второй проект отключился бы
    # в базе нет данных Google этого проекта: токены, числа (включая отметку no_rows), выбор
    assert _google_state(db, first) == {"tokens": False, "metrics": [], "gsc": None, "ga4": None}
    # Яндекс этого проекта не тронут; второй проект того же человека и чужой клиент не тронуты
    assert _yandex_metrics(db, first) == ["search"]
    site = db.scalar(select(Site).where(Site.client_id == uuid.UUID(first)).execution_options(populate_existing=True))
    assert site.webmaster_host_id == "https:example.ru:443" and site.url == "https://example.ru"
    assert _google_state(db, second) == full and _google_state(db, foreign) == full
    assert _yandex_metrics(db, second) == ["search"] and _yandex_metrics(db, foreign) == ["search"]
    for cid in (second, foreign):
        conn = db.scalar(select(Connection).where(Connection.client_id == uuid.UUID(cid),
                                                  Connection.provider == "google")
                         .execution_options(populate_existing=True))
        assert conn.status == "active"
    # теперь второй проект: первый остается стертым
    # у чужого клиента другой человек и другой сайт: последний проект человека отзывает доступ у Google
    db.execute(update(Site).where(Site.client_id == uuid.UUID(foreign)).values(url="https://foreign.example"))
    db.commit()
    r = web.delete("/api/connections/google", headers={**H, "X-Echo-Project": second})
    assert r.json() == {"google_revoked": True} and ggw.revoked == [G_REFRESH]
    assert _google_state(db, second)["metrics"] == [] and _google_state(db, foreign) == full
    assert _google_state(db, first) == {"tokens": False, "metrics": [], "gsc": None, "ga4": None}


def _at(project):
    return {**H, "X-Echo-Project": project}


def _set(db, model, cid, **values):
    where = [model.client_id == uuid.UUID(cid)] + ([Connection.provider == "google"] if model is Connection else [])
    db.execute(update(model).where(*where).values(**values))
    db.commit()


@pytest.mark.parametrize("case, shared", [
    ("active", True), ("needs_action", True), ("revoked", False), ("other_person", False),
    ("old_row", True), ("other_owner", True)])
def test_disconnect_leaves_the_grant_only_while_another_project_uses_it(genv, web, db, gw, ggw, case, shared):
    """Человек подключил своим Google два сайта. old_row: в строке соседа прежний человек, а владелец тот же.
    other_owner: сосед уже у другого владельца, но токены в нем все еще этого человека."""
    first, second, foreign = _two_projects_and_a_stranger(genv, web, db, gw, ggw)
    _set(db, Site, first, url="https://first.example")
    petr = db.scalar(select(Connection.created_by).where(Connection.client_id == uuid.UUID(foreign)))
    if case in ("needs_action", "revoked"):
        _set(db, Connection, second, status=case)
    if case in ("old_row", "other_person"):
        _set(db, Connection, second, created_by=petr)
    if case in ("other_owner", "other_person"):
        _set(db, Membership, second, user_id=petr)
    r = web.delete("/api/connections/google", headers=_at(first))
    assert r.json() == ({"google_revoked": False, "google_shared": True} if shared else {"google_revoked": True})
    assert ggw.revoked == ([] if shared else [G_REFRESH])
    assert _google_state(db, first)["tokens"] is False and _google_state(db, second)["tokens"] is True
    # повтор после обрыва связи: убрать разрешение, нужное второму сайту, не советуем
    again = web.delete("/api/connections/google", headers=_at(first)).json()
    assert again == ({"google_revoked": False, "google_shared": True} if shared else {"google_revoked": False})


@pytest.mark.parametrize("case, shared", [
    ("numbers", True), ("no_rows", True), ("failed_later", True), ("never_read", False), ("other_subject", False),
    ("not_chosen", False), ("other_site", False), ("neighbour_off", False), ("subdomain", True), ("parent", False),
    ("part", False)])
def test_disconnect_of_a_duplicate_under_another_login(genv, web, db, gw, ggw, case, shared):
    """Тот же сайт под другим входом: разрешение оставляем, только если Google уже отдавал данные сайта этому проекту.
    Иначе по ответу можно было бы узнать, что чужой сайт у нас есть: адрес сайта и выбор человек пишет сам."""
    from echo_api.models import SiteMetric
    from echo_api.site_health import norm_subject

    first, second, foreign = _two_projects_and_a_stranger(genv, web, db, gw, ggw)
    _set(db, Connection, second, status="revoked")
    _set(db, Site, foreign, url={"other_site": "https://notexample.ru", "subdomain": "https://blog.example.ru",
                                 "parent": "https://ru"}.get(case, "https://www.example.ru/blog"))
    search = SiteMetric.client_id == uuid.UUID(first), SiteMetric.source == "google_search"
    if case in ("no_rows", "failed_later", "never_read"):
        db.execute(update(SiteMetric).where(*search).values(
            status="error", error="no_rows" if case == "no_rows" else "unavailable",
            **({} if case == "failed_later" else {"period_from": None, "period_to": None})))
    if case == "other_subject":
        db.execute(update(SiteMetric).where(*search).values(subject="sc-domain:mine.example"))
    if case == "part":  # свой раздел на общем хосте подтвердит любой
        db.execute(update(SiteMetric).where(*search).values(subject=norm_subject("https://example.ru/me/")))
        _set(db, Site, first, gsc_site_url="https://example.ru/me/")
    db.commit()
    if case == "not_chosen":
        _set(db, Site, first, gsc_site_url=None)
    if case == "neighbour_off":
        _set(db, Connection, foreign, status="revoked")
    assert connections.google_shared(db, uuid.UUID(first), any_site=True) is (
        case not in ("other_site", "neighbour_off"))  # удаление проекта: ответ видим только мы
    r = web.delete("/api/connections/google", headers=_at(first))
    assert r.json() == ({"google_revoked": False, "google_shared": True} if shared else {"google_revoked": True})
    assert ggw.revoked == ([] if shared else [G_REFRESH])
    assert _google_state(db, first)["tokens"] is False


@pytest.mark.parametrize("case", ["their_member", "our_member", "yandex_by_other", "old_row_off"])
def test_other_people_of_a_project_do_not_count(genv, web, db, gw, ggw, case):
    """Участник не держит чужое подключение; Яндекс и отключенный Google другого человека о доступе не говорят."""
    first, second, foreign = _two_projects_and_a_stranger(genv, web, db, gw, ggw)
    _set(db, Connection, second, status="revoked")
    _set(db, Site, foreign, url="https://foreign.example")
    mine, petr = (db.scalar(select(Connection.created_by).where(
        Connection.client_id == uuid.UUID(cid), Connection.provider == "google")) for cid in (first, foreign))
    if case in ("their_member", "our_member"):
        db.add(Membership(client_id=uuid.UUID(foreign if case == "their_member" else first), role="member",
                          user_id=mine if case == "their_member" else petr))
    if case == "yandex_by_other":
        db.execute(update(Connection).where(Connection.client_id == uuid.UUID(first), Connection.provider == "yandex")
                   .values(created_by=petr))
    if case == "old_row_off":
        db.execute(update(Connection).where(Connection.client_id == uuid.UUID(first), Connection.provider == "google")
                   .values(created_by=petr, status="revoked"))
    db.commit()
    assert db.scalar(select(func.count()).where(Connection.created_by == petr)) >= 1
    r = web.delete("/api/connections/google", headers=_at(first))
    assert r.json() == {"google_revoked": case != "old_row_off"}


def test_empty_consent_for_a_second_site_does_not_cut_the_first(genv, web, db, gw):
    """Второй сайт подключают впервые и снимают галочки: отзыв пустого токена погасил бы первый сайт."""
    real = _real([_reply("a1", "r1", BOTH), _reply("a2", "r2", "openid"), _reply("a3", "r3", "openid")])
    sign_in(web)
    first, second = web.get("/api/me").json()["client"]["id"], _new_project(web)
    web.get("/auth/google/callback", params={"code": "c", "state": state_of(_start_at(web, first))})
    r = web.get("/auth/google/callback", params={"code": "c", "state": state_of(_start_at(web, second))})
    assert query_of(r) == {"connect_error": ["scopes_missing"], "provider": ["google"]}
    assert real.revoked == [] and _google_state(db, first)["tokens"] is True
    _set(db, Connection, first, status="revoked")  # первый отключен: пустой токен снова отзываем
    web.get("/auth/google/callback", params={"code": "c", "state": state_of(_start_at(web, second))})
    assert real.revoked == ["r3"]


def test_reconnect_by_another_person_changes_whose_tokens_are_stored(genv, web, db, gw, ggw):
    """created_by это чьи токены лежат сейчас: по нему решаем, нужен ли доступ другому проекту."""
    first, _, foreign = _two_projects_and_a_stranger(genv, web, db, gw, ggw)
    who = select(Connection.created_by).where(Connection.client_id == uuid.UUID(first), Connection.provider == "google")
    petr = db.scalar(select(Connection.created_by).where(Connection.client_id == uuid.UUID(foreign)))
    assert db.scalar(who) != petr
    connections.save_tokens(db, uuid.UUID(first), petr, "", y.Tokens("a", "r", 9999999999, BOTH), provider="google")
    assert db.scalar(who) == petr


def _strategy_state(seen):
    ok = {"status": "ok", "reason": None, "observed_at": "2026-12-08T03:00:00+00:00", "period": {"days": 28}}
    rows = (("search", "Яндекс", 43210), ("gsc", "Google", seen), ("ga4", "Google", seen))
    return [{"key": k, "title": k, "origin": o, **ok, "items": [{"key": "clicks", "value": v}]} for k, o, v in rows]


def test_disconnect_wipes_google_numbers_in_saved_strategies(genv, web, db, gw, ggw):
    """Решение 1507: политика обещает стереть числа Google при отключении, версии стратегии хранили их дальше."""
    first, second, _ = _two_projects_and_a_stranger(genv, web, db, gw, ggw)
    rows = {}
    for cid in (first, second):
        site = db.scalar(select(Site).where(Site.client_id == uuid.UUID(cid)))
        for version in (1, 2):
            row = Strategy(client_id=uuid.UUID(cid), site_id=site.id, site_url=site.url, version=version, veto_sha="0",
                           plan_sha="p", inputs=[], result={"state": _strategy_state(98765), "topics": [{"key": "t"}]})
            db.add(row)
            rows[cid, version] = row
    db.commit()
    assert web.delete("/api/connections/google", headers={**H, "X-Echo-Project": first}).status_code == 200
    db.expire_all()
    for version in (1, 2):
        row = rows[first, version]
        assert "98765" not in json.dumps(row.result)
        by_key = {s["key"]: s for s in row.result["state"]}
        assert by_key["search"]["items"] == [{"key": "clicks", "value": 43210}]  # Яндекс остается
        assert [by_key[k]["status"] for k in ("gsc", "ga4")] == ["not_connected"] * 2
        assert row.result["topics"] == [{"key": "t"}] and row.plan_sha == "p"
        assert rows[second, version].result["state"] == _strategy_state(98765)  # второй проект не тронут


def test_disconnect_twice_and_without_connection_is_safe(genv, web, db, gw, ggw):
    sign_in(web)
    cid = uuid.UUID(web.get("/api/me").json()["client"]["id"])
    _seed_google_data(db, cid)  # подключения нет вовсе (остаток данных): отключение не падает и стирает
    r = web.delete("/api/connections/google", headers=H)
    assert r.status_code == 200 and r.json() == {"google_revoked": False} and ggw.revoked == []
    assert _google_state(db, cid) == {"tokens": False, "metrics": [], "gsc": None, "ga4": None}
    connect(web)
    _seed_google_data(db, cid, gsc="sc-domain:new.ru", ga4="222")
    assert web.delete("/api/connections/google", headers=H).json() == {"google_revoked": True}
    assert web.delete("/api/connections/google", headers=H).json() == {"google_revoked": False}  # повтор
    assert _google_state(db, cid) == {"tokens": False, "metrics": [], "gsc": None, "ga4": None}
    assert _yandex_metrics(db, cid) == ["search"]


def test_disconnect_wipes_even_if_google_does_not_confirm_revoke(genv, web, db, gw, ggw):
    sign_in(web)
    connect(web)
    cid = uuid.UUID(web.get("/api/me").json()["client"]["id"])
    _seed_google_data(db, cid)
    ggw.revoke_ok = False  # Google не подтвердил (сеть, доступ уже снят): у нас все равно стерто, ответ честный
    assert web.delete("/api/connections/google", headers=H).json() == {"google_revoked": False}
    assert _google_state(db, cid) == {"tokens": False, "metrics": [], "gsc": None, "ga4": None}


def test_disconnect_wipes_before_the_revoke_call_even_if_it_fails_hard(genv, web, db, gw, ggw, monkeypatch):
    sign_in(web)
    connect(web)
    cid = uuid.UUID(web.get("/api/me").json()["client"]["id"])
    _seed_google_data(db, cid)

    def boom(token):
        raise RuntimeError("сеть")

    monkeypatch.setattr(ggw, "revoke", boom)
    from fastapi.testclient import TestClient

    quiet = TestClient(app, raise_server_exceptions=False, follow_redirects=False)
    quiet.cookies.update(web.cookies)
    assert quiet.delete("/api/connections/google", headers=H).status_code == 500
    assert _google_state(db, cid) == {"tokens": False, "metrics": [], "gsc": None, "ga4": None}


def test_disconnect_without_key_wipes_nothing(genv, web, db, gw, ggw, monkeypatch):
    sign_in(web)
    connect(web)
    cid = uuid.UUID(web.get("/api/me").json()["client"]["id"])
    _seed_google_data(db, cid)
    monkeypatch.delenv("TOKEN_ENC_KEY")
    assert web.delete("/api/connections/google", headers=H).status_code == 503
    assert _google_state(db, cid) == {"tokens": True, "metrics": ["google_search", "google_traffic"],
                                      "gsc": "sc-domain:example.ru", "ga4": "111"}  # ничего не стерто: токен цел


def test_yandex_disconnect_keeps_google_numbers_and_selection(genv, web, db, gw, ggw):
    sign_in(web)
    connect(web)
    cid = uuid.UUID(web.get("/api/me").json()["client"]["id"])
    _seed_google_data(db, cid)
    assert web.delete("/api/connections/yandex", headers=H).status_code == 204
    assert _google_state(db, cid) == {"tokens": True, "metrics": ["google_search", "google_traffic"],
                                      "gsc": "sc-domain:example.ru", "ga4": "111"}


# ---- выбор сразу после подключения (choose_google) -----------------------------------------------------------------

def chosen(db):
    db.rollback()
    site = db.scalar(select(Site).execution_options(populate_existing=True))
    return site.gsc_site_url, site.ga4_property_id


def test_connect_chooses_the_only_match_itself(genv, web, db, gw, ggw, gapi):
    sign_in(web)
    put_site(web)
    gapi.props[1]["streams"] = [{"measurement_id": "G-ZZZ", "uri": "https://other.ru"}]
    connect(web)
    assert chosen(db) == ("sc-domain:example.ru", "111")


def found_code(db, code, **more):
    db.execute(delete(SiteProbe))
    view = {"status": "ok", "url": "https://example.ru", "checked_at": now().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "ga4": {"status": "found", "ids": [code], **more}}
    db.add(SiteProbe(client_id=db.scalar(select(Site.client_id)), host="example.ru", result=view, result_at=now()))
    db.commit()


def test_code_on_the_site_settles_the_doubt(genv, web, db, gw, ggw, gapi):
    sign_in(web)
    put_site(web)
    gapi.props.append({**gapi.props[0], "property_id": "333", "streams": [
        {"measurement_id": "G-THIRD33", "uri": "https://example.ru"}]})
    found_code(db, "G-THIRD33")
    connect(web)
    assert chosen(db) == ("sc-domain:example.ru", "333")


def test_connect_looks_at_the_site_first(genv, web, db, gw, ggw, gapi):
    """Кнопка в кабинете до первой проверки сайта: код на сайте важнее единственного ресурса."""
    sign_in(web)
    put_site(web)
    gapi.props = gapi.props[:1]
    app.dependency_overrides[site_check.get_prober] = lambda: lambda url: {
        "status": "ok", "ga4": {"status": "found", "ids": ["G-OTHER99"]}}
    connect(web)
    assert chosen(db) == ("sc-domain:example.ru", None)


@pytest.mark.parametrize("case", ["two", "unread", "other_code", "parent", "error", "code_and_error", "crash",
                                  "unverified", "section", "asleep"])
def test_connect_leaves_doubts_to_the_person(genv, web, db, gw, ggw, gapi, case):
    sign_in(web)
    put_site(web)
    want = ("sc-domain:example.ru", None)
    if case != "unread":  # поток второго ресурса не прочитан: единственный ли первый, неизвестно
        gapi.props[1]["streams"] = [{"measurement_id": "G-ZZZ", "uri": "https://other.ru"}]
    if case == "unread":
        pass
    elif case == "code_and_error":
        found_code(db, "G-ABC1234")
        gapi.ga_error = "unavailable"
    elif case == "two":
        gapi.props.append({**gapi.props[0], "property_id": "333"})
    elif case == "other_code":  # на сайте стоит код другого ресурса
        found_code(db, "G-OTHER99")
    elif case == "parent":
        gapi.props[0]["streams"].append({"measurement_id": "G-ZZZ", "uri": "https://other.ru"})
    elif case == "error":
        gapi.ga_error = "unavailable"
    elif case == "asleep":  # код другого ресурса на странице есть, но не выполняется: не в счет
        found_code(db, "G-OTHER99", inactive=["G-OTHER99"])
        want = ("sc-domain:example.ru", "111")
    elif case == "crash":
        gapi.gsc_sites = lambda token: 1 / 0
        want = (None, None)
    elif case == "section":
        gapi.sites = [{**gapi.sites[0], "site_url": "https://example.ru/archive/"}]
        want = (None, "111")
    else:
        gapi.sites = gapi.sites[1:]
        want = (None, "111")
    connect(web)
    assert gconn(db).status == "active" and chosen(db) == want


def test_connect_keeps_the_previous_choice(genv, web, db, gw, ggw, gapi):
    sign_in(web)
    put_site(web)
    db.execute(update(Site).values(gsc_site_url="https://example.ru/", ga4_property_id="999"))
    db.commit()
    connect(web)
    assert chosen(db) == ("https://example.ru/", "999") and gapi.tokens == []


@pytest.mark.parametrize("what", ["moved", "disconnected", "replaced", "handed_over", "chosen"])
def test_connect_chooses_nothing_when_things_changed_meanwhile(genv, web, db, gw, ggw, gapi, what):
    sign_in(web)
    put_site(web)
    real = gapi.gsc_sites

    def meanwhile(token):
        with session_factory()() as other:
            if what == "moved":
                other.execute(update(Site).values(url="https://www.example.ru"))
            elif what == "disconnected":
                other.execute(update(Connection).where(Connection.provider == "google").values(status="revoked"))
            elif what == "handed_over":
                other.execute(update(Membership).values(role="member"))
            elif what == "chosen":  # человек успел выбрать сам
                other.execute(update(Site).values(gsc_site_url="https://example.ru/", ga4_property_id="999"))
            else:
                other.execute(update(Connection).where(Connection.provider == "google").values(access_token_enc=b"x"))
            other.commit()
        return real(token)

    gapi.gsc_sites = meanwhile
    connect(web)
    assert chosen(db) == (("https://example.ru/", "999") if what == "chosen" else (None, None))
