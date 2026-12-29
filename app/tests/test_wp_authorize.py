"""Подключение WordPress кнопкой «Разрешить» (Issue #129, решение 125): поиск страницы, state, callback, отказы.

Сайт клиента поддельный (httpx.MockTransport), настоящих запросов нет. Пароль приложения не должен встретиться нигде,
кроме одного заголовка Authorization проверочных запросов к сайту клиента."""
import logging
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, project_cookie, sign_in
from sqlalchemy import select, text
from test_publishing_wordpress import resolve_public
from test_wp_credentials import AUTHOR_CAPS, PASSWORD, PLAIN, UUID, FakeSite, connect, owner_with_site, row, unlimit

from echo_api import crypto
from echo_api import wp_authorize as wa
from echo_api import wp_credentials as wpc
from echo_api import yandex_oauth as y
from echo_api.auth_routes import nonce_cookie
from echo_api.main import app
from echo_api.models import AppUser, AuditLog, Membership, UserSession, WpCredential
from echo_api.publishing.wordpress import WordPressAdapter

H = {"Origin": ORIGIN}
START = "/api/connections/wordpress/authorize"
CALLBACK = "/api/connections/wordpress/callback"
GOOD = "https://client.example/wp-admin/authorize-application.php"
BACK = ORIGIN + "/connect?step=access&wordpress="


class AuthSite(FakeSite):
    """Поддельный WordPress: корень REST API отдает адрес страницы «Разрешить» (без пароля), остальное как FakeSite."""

    def __init__(self, base=""):
        super().__init__()
        self.base = base
        self.mode = "ok"  # ok | disabled | not_json | rest_route | redirect_same | redirect_other | loop | forbidden
        self.endpoint = "https://client.example%s/wp-admin/authorize-application.php" % base
        self.root = []
        self.location = ""
        self.resolver = resolve_public
        self.uuids = []   # uuid паролей приложения по порядку входов (introspect)
        self.valid = set()  # пары (логин, пароль), которые сайт считает действующими; пусто: одна пара expect_auth
        self.issued = 0
        self.plugin = False  # стоит плагин Echo AI Connect с кнопкой «Разрешить»

    def __call__(self, request):
        path, q = request.url.path, dict(request.url.params)
        if (self.uuids or self.valid) and "/wp-json/wp/v2/" in path:
            return self._app_passwords(request)
        wp_json = path == self.base + "/wp-json/"
        rest_route = path == (self.base or "") + "/" and q.get("rest_route") == "/"
        if not (wp_json or rest_route):
            return super().__call__(request)
        self.root.append(request)
        mode = self.mode
        if mode in ("first_fails", "first_fails_off") and wp_json:
            raise httpx.ConnectError("boom")
        if mode == "first_fails_off":
            return httpx.Response(200, json={"name": "x", "authentication": []})
        if mode == "forbidden":
            return httpx.Response(403, json={"code": "rest_forbidden"})
        if mode == "not_json":
            return httpx.Response(200, text="<html>plugin</html>")
        if mode == "loop":
            return httpx.Response(302, headers={"location": "https://client.example/wp-json/"})
        if mode == "redirect_other" and "_r" not in q:  # потом тот же адрес ответил бы нормально
            return httpx.Response(301, headers={"location": "https://evil.example/wp-json/?_r=1"})
        if mode == "redirect_to" and "_r" not in q:
            return httpx.Response(301, headers={"location": self.location})
        if mode == "redirect_same" and "_r" not in q:
            return httpx.Response(301, headers={"location": "https://client.example%s/wp-json/?_r=1" % self.base})
        if mode == "rest_route" and wp_json:
            return httpx.Response(404, json={"code": "rest_no_route"})
        if mode == "disabled":
            return httpx.Response(200, json={"name": "x", "authentication": []})
        routes = {"/echo-ai-connect/v1/connect": {}} if self.plugin else {}
        index = {"name": "x", "routes": routes, "authentication": {"application-passwords": {"endpoints": {
            "authorization": self.endpoint}}}}
        return httpx.Response(200, json=index)


    def _app_passwords(self, request):
        """Пароли приложения нескольких входов: introspect отдает следующий uuid,
        удалять можно любой действующий пароль."""
        import base64
        user, _, pw = base64.b64decode(request.headers.get("authorization", "Basic ")[6:]).decode().partition(":")
        if self.valid and (user, pw) not in self.valid:
            self.requests.append(request)
            return httpx.Response(401, json={"code": "incorrect_password"})
        if request.url.path.endswith("/introspect") and self.uuids and request.method == "GET":
            self.requests.append(request)
            uuid = self.uuids[min(self.issued, len(self.uuids) - 1)]
            self.issued += 1
            return httpx.Response(200, json={"uuid": uuid, "name": "Echo AI"})
        saved, self.expect_auth = self.expect_auth, (user, pw)
        try:
            return super().__call__(request)
        finally:
            self.expect_auth = saved


@pytest.fixture
def wp(env):
    fake = AuthSite()

    def factory(creds):
        return WordPressAdapter(creds, marker_secret=b"S" * 32, transport=httpx.MockTransport(fake),
                                resolver=lambda h, p: fake.resolver(h, p))
    app.dependency_overrides[wpc.get_checker] = lambda: wpc.Checker(factory)
    yield fake
    app.dependency_overrides.pop(wpc.get_checker, None)


def start(web, **body):
    return web.post(START, json=body, headers=H)


def parts(authorize_url):
    q = {k: v[0] for k, v in parse_qs(urlsplit(authorize_url).query).items()}
    return q, parse_qs(urlsplit(q["success_url"]).query)["state"][0]


def begin(web, **body):
    r = start(web, **body)
    assert r.status_code == 200, r.text
    return parts(r.json()["authorize_url"])[1]


def back(web, state, **extra):
    return web.get(CALLBACK, params={"state": state, **extra})


def grant(web, state, **over):
    args = {"site_url": "https://client.example", "user_login": "echo-ai", "password": PLAIN}
    args.update(over)
    return back(web, state, **args)


def result_of(r):
    assert r.status_code == 303, r.text
    loc = r.headers["location"]
    assert loc.startswith(BACK), loc
    return loc[len(BACK):]


def forge(web, db, *, client_id=None, url="https://client.example", session_id=None, now=None, ref=None, cookie=True):
    """Подписанный state без начала через сервер: чужой клиент, чужая сессия, просроченный."""
    if client_id is None:
        client_id = db.scalar(select(WpCredential.client_id)) or db.scalar(select(Membership.client_id))
    if session_id is None:
        session_id = db.scalars(select(UserSession.id).order_by(UserSession.created_at.desc())).first()
    state, nonce = y.make_state(y.state_key(), ref or wa.ref(client_id, url, 0), str(session_id),
                                y.MemoryNonceStore(), now)
    if cookie:
        web.cookies.set(nonce_cookie(wa.NONCE_COOKIE, str(client_id)), nonce, path="/")
    return state


def app_log(caplog):
    """Записи приложения. Журнал httpx пишет адрес запроса самого TestClient (его в работе нет: access_log выключен),
    а адреса исходящих запросов к сайту клиента без пароля: оба отдельно не проверяются."""
    return "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith(("httpx", "httpcore", "asyncio")))


def audit(db, action):
    db.expire_all()
    return db.scalars(select(AuditLog).where(AuditLog.action == action)
                      .order_by(AuditLog.created_at, AuditLog.id)).all()


def logged_in(db, gw, yandex_id, login, name, site="other.example"):
    """Другой клиент со своим сайтом: возвращает его TestClient."""
    gw.info = y.YandexUser(yandex_id, login, name)
    other = TestClient(app, follow_redirects=False)
    owner_with_site(other, site)
    return other


# ---- начало: поиск страницы «Разрешить» -------------------------------------------------------------------------

def test_start_returns_authorize_url_with_signed_state(web, db, gw, wp):
    owner_with_site(web)
    r = start(web)
    assert r.status_code == 200 and set(r.json()) == {"authorize_url"}
    url = r.json()["authorize_url"]
    assert url.startswith(GOOD + "?")
    q, state = parts(url)
    assert q["app_name"] == "Echo AI" and q["app_id"] == wa.APP_ID
    assert q["success_url"] == "https://api.echo-ai.tech" + CALLBACK + "?state=" + state
    assert q["reject_url"] == q["success_url"] + "&rejected=1"
    assert set(q) == {"app_name", "app_id", "success_url", "reject_url"}
    cookie = r.headers["set-cookie"]
    assert wa.NONCE_COOKIE in cookie and "HttpOnly" in cookie and "Path=/api/connections/wordpress" in cookie
    assert r.headers["cache-control"] == "no-store"


def test_start_search_is_anonymous_and_pinned_to_public_address(web, db, gw, wp):
    owner_with_site(web)
    start(web)
    assert wp.root and all("authorization" not in rq.headers for rq in wp.root)  # пароля нет, заголовка нет
    assert all(rq.url.host == "93.184.216.34" and rq.headers["host"] == "client.example" for rq in wp.root)
    assert wp.root[0].url.path == "/wp-json/"


def test_start_for_subdirectory_install(web, db, gw, wp):
    wp.base, wp.endpoint = "/blog", "https://client.example/blog/wp-admin/authorize-application.php"
    owner_with_site(web)
    r = start(web, path="/blog")
    assert r.status_code == 200
    assert r.json()["authorize_url"].startswith("https://client.example/blog/wp-admin/authorize-application.php?")
    assert wp.root[0].url.path == "/blog/wp-json/"
    # адрес на корень сайта, когда клиент указал подкаталог: хост тот же, путь не тот, страница не принимается
    wp.endpoint = GOOD
    unlimit(db)
    assert start(web, path="/blog").json() == {"error": "no_authorize"}


def test_start_falls_back_to_rest_route(web, db, gw, wp):
    wp.mode = "rest_route"
    owner_with_site(web)
    assert start(web).status_code == 200
    assert [rq.url.path for rq in wp.root] == ["/wp-json/", "/"] and wp.root[1].url.params["rest_route"] == "/"


def test_start_follows_redirect_to_same_host_only(web, db, gw, wp):
    wp.mode = "redirect_same"
    owner_with_site(web)
    assert start(web).status_code == 200
    assert len(wp.root) == 2 and wp.root[1].url.params["_r"] == "1"
    assert all(rq.url.host == "93.184.216.34" for rq in wp.root)


def test_start_refuses_redirect_to_other_host_and_loops(web, db, gw, wp):
    owner_with_site(web)
    wp.mode = "redirect_other"
    assert start(web).json() == {"error": "redirect"}
    assert all(rq.headers["host"] == "client.example" for rq in wp.root)  # на чужой хост запрос не уходил
    unlimit(db)
    wp.mode, wp.root = "loop", []
    assert start(web).json() == {"error": "redirect"}
    assert len(wp.root) <= 2 * (1 + 2)  # перенаправлений не больше двух на попытку


@pytest.mark.parametrize("location", [
    "https://client.example:8443/wp-json/?_r=1",       # другой порт
    "http://client.example/wp-json/?_r=1",            # не https
    "https://user:pw@client.example/wp-json/?_r=1",   # логин в адресе
    "//evil.example/wp-json/?_r=1",                   # без схемы, другой хост
    "wp-json/?_r=1",                                  # относительный путь без «/»
    "/wp-json/ ?_r=1",                                # пробел в адресе
    "",
])
def test_start_refuses_unsafe_redirect_targets(web, db, gw, wp, location):
    wp.mode, wp.location = "redirect_to", location
    owner_with_site(web)
    assert start(web).json() == {"error": "redirect"}
    assert len(wp.root) == 2  # по одному обращению на `/wp-json/` и `?rest_route=/`, дальше перехода нет


def test_start_reports_first_probe_failure_when_second_finds_nothing(web, db, gw, wp):
    owner_with_site(web)
    wp.mode = "first_fails_off"
    assert start(web).json() == {"error": "network"}
    assert len(wp.root) == 2


def test_start_uses_second_probe_after_first_fails(web, db, gw, wp):
    owner_with_site(web)
    wp.mode = "first_fails"
    assert start(web).status_code == 200


def test_start_private_address_is_blocked_before_any_request(web, db, gw, wp):
    wp.resolver = lambda h, p: ["10.0.0.5"]
    owner_with_site(web)
    r = start(web)
    assert (r.status_code, r.json()) == (422, {"error": "url"})
    assert wp.root == [] and wp.requests == []
    unlimit(db)
    wp.resolver = lambda h, p: [resolve_public(h, p)[0], "169.254.169.254"]  # хотя бы один внутренний: отказ целиком
    assert start(web).json() == {"error": "url"} and wp.root == []


@pytest.mark.parametrize("endpoint", [
    "http://client.example/wp-admin/authorize-application.php",          # не https
    "https://evil.example/wp-admin/authorize-application.php",           # чужой хост
    "https://client.example.evil.example/wp-admin/authorize-application.php",
    "https://client.example@evil.example/wp-admin/authorize-application.php",
    "https://user:pw@client.example/wp-admin/authorize-application.php",
    "https://client.example:8443/wp-admin/authorize-application.php",    # не порт 443
    "https://client.example/wp-admin/authorize-application.php?x=1",     # параметры
    "https://client.example/wp-admin/authorize-application.php#f",
    "https://client.example/wp-admin/other.php",                         # не та страница
    "https://client.example/x/wp-admin/authorize-application.php",       # подкаталог не тот, что у сайта
    "//client.example/wp-admin/authorize-application.php",
    "/wp-admin/authorize-application.php",
    "javascript:alert(1)",
    "",
])
def test_start_rejects_bad_authorize_endpoint(web, db, gw, wp, endpoint):
    wp.endpoint = endpoint
    owner_with_site(web)
    r = start(web)
    assert (r.status_code, r.json()) == (422, {"error": "no_authorize"})
    assert "set-cookie" not in r.headers


@pytest.mark.parametrize("mode", ["disabled", "not_json", "forbidden"])
def test_start_mechanism_off_keeps_manual_path(web, db, gw, wp, mode):
    wp.mode = mode
    owner_with_site(web)
    assert start(web).json() == {"error": "no_authorize"}
    unlimit(db)
    wp.mode = "ok"  # прежний ручной путь не затронут
    assert connect(web).status_code == 200


def test_start_non_dict_authentication_is_no_authorize(web, db, gw, wp):
    owner_with_site(web)
    wp.endpoint = 5
    assert start(web).json() == {"error": "no_authorize"}


# ---- начало: права, предел, ввод ---------------------------------------------------------------------------------

def test_start_owner_only_and_support_cannot(web, db, gw, wp, monkeypatch):
    owner_with_site(web)
    assert TestClient(app).post(START, json={}, headers=H).status_code == 401
    assert web.post(START, json={}).status_code == 403  # Origin кабинета обязателен
    user = AppUser(yandex_uid="3003", yandex_login="olga", display_name="Ольга")
    db.add(user)
    db.flush()
    db.add(Membership(user_id=user.id, client_id=db.scalar(select(Membership.client_id)), role="member"))
    db.commit()
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    member = TestClient(app, follow_redirects=False)
    sign_in(member)
    r = start(member)
    assert (r.status_code, r.json()) == (403, {"error": "owner_only"}) and wp.root == []


def test_start_in_support_mode_is_read_only(web, db, gw, wp, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    petr = logged_in(db, gw, "4004", "petr", "Петр")
    cid = petr.get("/api/me").json()["client"]["id"]
    assert web.post("/api/support/start", json={"client_id": cid, "reason": "Проверка"}, headers=H).status_code == 200
    r = start(web)
    assert (r.status_code, r.json()) == (403, {"error": "support_read_only"})
    assert wp.root == []


def test_start_needs_site_and_valid_path(web, db, gw, wp):
    sign_in(web)
    assert start(web).json() == {"error": "no_site"}
    web.put("/api/site", json={"url": "client.example", "engine": "wordpress"}, headers=H)
    for bad in ("../x", "/a/b/c/d", "/with space", "/x" * 60):
        assert start(web, path=bad).status_code == 422, bad
    assert wp.root == []


def test_start_rate_limit_shared_with_checks(web, db, gw, wp):
    owner_with_site(web)
    assert start(web).status_code == 200
    r = start(web)
    assert r.status_code == 429 and r.headers["Retry-After"] == str(wpc.CHECK_INTERVAL)
    assert len(wp.root) == 1
    unlimit(db)
    assert start(web).status_code == 200


def test_start_requires_https_api_origin(web, db, gw, wp, monkeypatch):
    monkeypatch.setenv("ECHO_API_ORIGIN", "http://api.example")
    owner_with_site(web)
    assert start(web).json() == {"error": "not_configured"} and wp.root == []


# ---- возврат: успех ---------------------------------------------------------------------------------------------

def test_callback_saves_checked_access_and_never_echoes_password(web, db, gw, wp, caplog):
    caplog.set_level(logging.DEBUG)
    owner_with_site(web)
    state = begin(web)  # возврат сразу за началом, быстрее CHECK_INTERVAL: пароль не должен теряться
    r = grant(web, state)
    assert result_of(r) == "ok"
    assert r.headers["cache-control"] == "no-store" and r.headers["referrer-policy"] == "no-referrer"
    assert PLAIN not in r.headers["location"] and PLAIN not in r.text and "password" not in r.headers["location"]
    assert wa.NONCE_COOKIE in r.headers["set-cookie"]  # cookie nonce очищается
    stored = row(db)
    assert stored.status == "active" and stored.username == "echo-ai" and stored.site_url == "https://client.example"
    assert stored.app_password_uuid == UUID and PLAIN.encode() not in stored.app_password_enc
    assert wpc.load(db, stored.client_id)[0].app_password == PLAIN
    view = web.get("/api/connections/wordpress")
    assert view.json()["status"] == "connected" and PLAIN not in view.text
    logs = audit(db, "wordpress.connect")
    assert len(logs) == 1 and PLAIN not in str(logs[0].detail) and "echo-ai" not in str(logs[0].detail)
    everything = app_log(caplog) + " ".join(str(a.detail) for a in db.scalars(select(AuditLog)).all())
    assert PLAIN not in everything and PASSWORD not in everything
    # пароль ушел только в проверочные запросы к сайту клиента
    assert all(rq.headers["host"] == "client.example" for rq in wp.requests)


def test_callback_replaces_previous_access(web, db, gw, wp):
    owner_with_site(web)
    wp.expect_auth = ("old-user", PLAIN)
    unlimit(db)
    assert connect(web, username="old-user").status_code == 200
    assert row(db).username == "old-user"
    wp.expect_auth = ("echo-ai", "n" * 24)
    unlimit(db)
    state = begin(web)
    assert result_of(grant(web, state, password="n" * 24)) == "ok"
    stored = row(db)
    assert (stored.username, stored.status) == ("echo-ai", "active")
    assert wpc.load(db, stored.client_id)[0].app_password == "n" * 24
    assert [a.detail["replaced"] for a in audit(db, "wordpress.connect")][-1] is True
    assert db.query(WpCredential).count() == 1


def test_callback_accepts_trailing_slash_and_spaced_password(web, db, gw, wp):
    owner_with_site(web)
    state = begin(web)
    assert result_of(grant(web, state, site_url="https://Client.Example/", password=PASSWORD)) == "ok"


def test_callback_for_subdirectory_checks_subdirectory(web, db, gw, wp):
    wp.base, wp.endpoint = "/blog", "https://client.example/blog/wp-admin/authorize-application.php"
    owner_with_site(web)
    state = begin(web, path="/blog")
    assert result_of(grant(web, state, site_url="https://client.example")) == "host_mismatch"  # корень, не /blog
    unlimit(db)
    state = begin(web, path="/blog")
    assert result_of(grant(web, state, site_url="https://client.example/Blog")) == "host_mismatch"  # регистр пути
    unlimit(db)
    state = begin(web, path="/blog")
    assert result_of(grant(web, state, site_url="https://client.example/blog")) == "ok"
    assert row(db).site_url == "https://client.example/blog"


# ---- возврат: отказ клиента и ответы WordPress --------------------------------------------------------------------

@pytest.mark.parametrize("extra", [{"rejected": "1"}, {"success": "false"}])
def test_callback_rejected_saves_nothing(web, db, gw, wp, extra):
    owner_with_site(web)
    state = begin(web)
    n = len(wp.requests)
    assert result_of(back(web, state, **extra)) == "rejected"
    assert len(wp.requests) == n and row(db).status == "revoked" and row(db).app_password_enc is None
    assert web.get("/api/connections/wordpress").json()["status"] == "not_connected"
    assert audit(db, "wordpress.authorize")[0].detail == {"result": "rejected"}
    assert result_of(grant(web, state)) == "state_invalid"  # отказ тоже расходует state


def test_rejected_does_not_touch_existing_access(web, db, gw, wp):
    owner_with_site(web)
    connect(web)
    unlimit(db)
    before = row(db).app_password_enc
    assert result_of(back(web, begin(web), rejected="1")) == "rejected"
    assert row(db).status == "active" and row(db).app_password_enc == before


@pytest.mark.parametrize("over,code", [
    ({"site_url": "https://evil.example"}, "host_mismatch"),
    ({"site_url": "https://client.example.evil.example"}, "host_mismatch"),
    ({"site_url": "http://client.example"}, "host_mismatch"),
    ({"site_url": "https://user:pw@client.example"}, "host_mismatch"),
    ({"site_url": "https://client.example:8443"}, "host_mismatch"),
    ({"site_url": "javascript:1"}, "host_mismatch"),
    ({"site_url": ""}, "bad_response"),
    ({"user_login": ""}, "bad_response"),
    ({"password": ""}, "bad_response"),
    ({"password": "short"}, "not_app_password_format"),
    ({"password": "MyMainPassword!2026"}, "not_app_password_format"),
    ({"user_login": "a:b"}, "bad_input"),
])
def test_callback_bad_response_saves_nothing_and_sends_nothing(web, db, gw, wp, over, code):
    owner_with_site(web)
    state = begin(web)
    n = len(wp.requests)
    assert result_of(grant(web, state, **over)) == code
    assert len(wp.requests) == n  # пароль с чужого адреса на сайт не отправлялся и не проверялся
    assert row(db).app_password_enc is None


def test_host_mismatch_other_subdirectory_revokes_only_on_same_host(web, db, gw, wp):
    owner_with_site(web)
    state = begin(web)
    assert result_of(grant(web, state, site_url="https://client.example/blog")) == "host_mismatch"
    assert wp.deleted == [UUID] and all(rq.headers["host"] == "client.example" for rq in wp.requests)
    assert any(rq.url.path.startswith("/blog/") for rq in wp.requests)  # отзыв на адресе из site_url, тот же хост
    assert row(db).app_password_enc is None


def test_host_mismatch_other_host_sends_nothing_anywhere(web, db, gw, wp):
    owner_with_site(web)
    state = begin(web)
    assert result_of(grant(web, state, site_url="https://evil.example")) == "host_mismatch"
    assert wp.requests == [] and wp.deleted == []


def test_callback_wrong_password_is_not_saved(web, db, gw, wp):
    owner_with_site(web)
    wp.expect_auth = ("echo-ai", "z" * 24)
    assert result_of(grant(web, begin(web))) == "credentials"
    assert row(db).app_password_enc is None
    assert web.get("/api/connections/wordpress").json()["status"] == "not_connected"
    assert audit(db, "wordpress.authorize")[0].detail == {"result": "credentials"}


def test_callback_failed_check_keeps_previous_access(web, db, gw, wp):
    owner_with_site(web)
    connect(web)
    unlimit(db)
    before = row(db).app_password_enc
    wp.expect_auth = ("echo-ai", "z" * 24)
    assert result_of(grant(web, begin(web))) == "credentials"
    stored = row(db)
    assert stored.status == "active" and stored.app_password_enc == before


@pytest.mark.parametrize("caps,code", [
    (dict(AUTHOR_CAPS, manage_options=True), "excessive_rights"),
    (dict(AUTHOR_CAPS, unfiltered_html=True), "excessive_rights"),
    ({"edit_posts": True}, "insufficient_rights"),
])
def test_callback_wrong_role_not_saved_and_password_removed_on_site(web, db, gw, wp, caps, code):
    owner_with_site(web)
    wp.caps = caps
    assert result_of(grant(web, begin(web))) == code
    assert row(db).app_password_enc is None
    assert wp.deleted == [UUID]  # лишний пароль приложения не остался на сайте клиента


def test_callback_not_app_password_and_network_errors(web, db, gw, wp):
    owner_with_site(web)
    wp.introspect = "not_app"
    assert result_of(grant(web, begin(web))) == "not_app_password"
    unlimit(db)
    wp.introspect, wp.fail_get = "ok", "connect"
    assert result_of(grant(web, begin(web))) == "network"
    assert row(db).app_password_enc is None


def test_status_after_callback_follows_recheck_and_disconnect(web, db, gw, wp):
    owner_with_site(web)
    assert result_of(grant(web, begin(web))) == "ok"
    unlimit(db)
    wp.caps = dict(AUTHOR_CAPS, manage_options=True)  # пользователя повысили до администратора
    body = web.post("/api/connections/wordpress/check", headers=H).json()
    assert (body["status"], body["reason"]) == ("action_required", "excessive_rights")
    assert "problem" not in body  # отказ постоянный: его называет статус
    r = web.delete("/api/connections/wordpress", headers=H)
    assert r.json() == {"remote_revoked": True}
    assert web.get("/api/connections/wordpress").json()["status"] == "revoked"


def test_check_names_temporary_failure_and_keeps_status(web, db, gw, wp, monkeypatch):
    owner_with_site(web)
    assert result_of(grant(web, begin(web))) == "ok"
    unlimit(db)
    _check_returns(monkeypatch, "network")
    body = web.post("/api/connections/wordpress/check", headers=H).json()
    assert (body["status"], body["problem"]) == ("connected", "network")
    assert "problem" not in web.get("/api/connections/wordpress").json()


# ---- выданный кнопкой пароль не остается на сайте --------------------------------------------------------------

def _check_returns(monkeypatch, problem):
    monkeypatch.setattr(wpc.Checker, "check", lambda self, client_id, creds: wpc.CheckResult(problem))


@pytest.mark.parametrize("problem", ["network", "resolve", "unexpected", "tls", "redirect", "forbidden",
                                     "rest_disabled"])
def test_issued_password_revoked_when_check_fails(web, db, gw, wp, monkeypatch, problem):
    owner_with_site(web)
    state = begin(web)
    _check_returns(monkeypatch, problem)
    assert result_of(grant(web, state)) == problem
    assert wp.deleted == [UUID] and row(db).app_password_enc is None


def test_issued_password_revoked_when_busy(web, db, gw, wp, monkeypatch):
    owner_with_site(web)
    state = begin(web)

    def busy(self, client_id, creds):
        raise wpc.Busy()
    monkeypatch.setattr(wpc.Checker, "check", busy)
    assert result_of(grant(web, state)) == "busy"
    assert wp.deleted == [UUID]


@pytest.mark.parametrize("problem", ["credentials", "not_app_password", "url"])
def test_nothing_to_revoke_for_unusable_password(web, db, gw, wp, monkeypatch, problem):
    owner_with_site(web)
    state = begin(web)
    _check_returns(monkeypatch, problem)
    n = len(wp.requests)
    assert result_of(grant(web, state)) == problem
    assert len(wp.requests) == n and wp.deleted == []


def test_issued_password_revoked_when_site_changed(web, db, gw, wp):
    owner_with_site(web)
    state = begin(web)
    assert web.put("/api/site", json={"url": "other.example", "engine": "wordpress"}, headers=H).status_code == 200
    assert result_of(grant(web, state)) == "site_changed"
    assert wp.deleted == [UUID] and all(rq.headers["host"] == "client.example" for rq in wp.requests)


def test_issued_password_revoked_when_site_removed(web, db, gw, wp):
    owner_with_site(web)
    state = begin(web)
    db.execute(text("DELETE FROM site"))
    db.commit()
    assert result_of(grant(web, state)) == "no_site"
    assert wp.deleted == [UUID]


def test_issued_password_revoked_when_site_changes_during_check(web, db, gw, wp, monkeypatch):
    """Сайт в кабинете сменили между проверкой на сайте и сохранением: save отказывает, пароль отзывается."""
    owner_with_site(web)
    state = begin(web)
    real = wpc.Checker.check

    def check_then_change_site(self, client_id, creds):
        result = real(self, client_id, creds)
        db.execute(text("UPDATE site SET url = 'https://other.example'"))
        db.commit()
        return result
    monkeypatch.setattr(wpc.Checker, "check", check_then_change_site)
    assert result_of(grant(web, state)) == "site_changed"
    assert wp.deleted == [UUID] and row(db).app_password_enc is None


def test_issued_password_revoked_when_check_raises(web, db, gw, wp, monkeypatch):
    owner_with_site(web)
    state = begin(web)

    def boom(self, client_id, creds):
        raise RuntimeError("сбой проверки")
    monkeypatch.setattr(wpc.Checker, "check", boom)
    assert result_of(grant(web, state)) == "failed"
    assert wp.deleted == [UUID]


def test_issued_password_revoked_when_previous_lookup_fails(web, db, gw, wp, monkeypatch):
    """Сбой чтения прежнего доступа (базы) до сохранения тоже отзывает только что выданный пароль."""
    owner_with_site(web)
    state = begin(web)

    def boom(db_, client_id):
        raise RuntimeError("сбой базы")
    monkeypatch.setattr(wpc, "_previous", boom)
    assert result_of(grant(web, state)) == "failed"
    assert wp.deleted == [UUID]


def test_issued_password_revoked_when_storage_or_unexpected_failure(web, db, gw, wp, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    owner_with_site(web)
    state = begin(web)

    def no_key(*a, **k):
        raise crypto.KeyUnavailable("нет ключа")
    monkeypatch.setattr(wpc, "_encrypt", no_key)
    assert result_of(grant(web, state)) == "storage"
    assert wp.deleted == [UUID] and row(db).app_password_enc is None
    unlimit(db)
    wp.deleted.clear()
    state = begin(web)

    def boom(*a, **k):
        raise RuntimeError("секрет " + PLAIN)
    monkeypatch.setattr(wpc, "save", boom)
    assert result_of(grant(web, state)) == "failed"
    assert wp.deleted == [UUID] and PLAIN not in app_log(caplog)


def test_revoke_failure_does_not_change_outcome_or_leak(web, db, gw, wp, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    owner_with_site(web)
    state = begin(web)
    wp.fail_delete = True
    _check_returns(monkeypatch, "network")
    r = grant(web, state)
    assert result_of(r) == "network" and wp.deleted == [] and PLAIN not in app_log(caplog)
    unlimit(db)
    state = begin(web)
    monkeypatch.setattr(wpc.Checker, "discard", lambda self, whose, creds: (_ for _ in ()).throw(RuntimeError(PLAIN)))
    assert result_of(grant(web, state, site_url="https://client.example/blog")) == "host_mismatch"
    assert PLAIN not in app_log(caplog)


def test_reauthorize_revokes_previous_password_after_saving_new(web, db, gw, wp):
    owner_with_site(web)
    wp.uuids = ["11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"]
    first, second = "a" * 24, "b" * 24
    wp.valid = {("echo-ai", first), ("echo-ai", second)}
    assert result_of(grant(web, begin(web), password=first)) == "ok"
    assert wp.deleted == []  # прежнего доступа не было
    unlimit(db)
    assert result_of(grant(web, begin(web), password=second)) == "ok"
    assert wp.deleted == [wp.uuids[0]]
    stored = row(db)
    assert stored.app_password_uuid == wp.uuids[1] and wpc.load(db, stored.client_id)[0].app_password == second


def test_reauthorize_revoke_failure_keeps_new_access(web, db, gw, wp):
    owner_with_site(web)
    wp.uuids = ["11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"]
    first, second = "a" * 24, "b" * 24
    wp.valid = {("echo-ai", first), ("echo-ai", second)}
    assert result_of(grant(web, begin(web), password=first)) == "ok"
    unlimit(db)
    wp.fail_delete = True
    assert result_of(grant(web, begin(web), password=second)) == "ok"
    assert row(db).app_password_uuid == wp.uuids[1] and wp.deleted == []


def test_reauthorize_leaves_previous_password_if_it_was_not_active(web, db, gw, wp):
    owner_with_site(web)
    wp.uuids = ["11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"]
    first, second = "a" * 24, "b" * 24
    wp.valid = {("echo-ai", first), ("echo-ai", second)}
    assert result_of(grant(web, begin(web), password=first)) == "ok"
    db.execute(text("UPDATE wp_credential SET status = 'needs_action', reason = 'credentials', last_check_at = NULL"))
    db.commit()
    assert result_of(grant(web, begin(web), password=second)) == "ok"
    assert wp.deleted == [] and row(db).app_password_uuid == wp.uuids[1] and row(db).status == "active"


def test_failed_reauthorize_keeps_and_does_not_revoke_previous_password(web, db, gw, wp):
    owner_with_site(web)
    wp.uuids = ["11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"]
    first, second = "a" * 24, "b" * 24
    wp.valid = {("echo-ai", first), ("echo-ai", second)}
    assert result_of(grant(web, begin(web), password=first)) == "ok"
    unlimit(db)
    wp.caps = dict(AUTHOR_CAPS, manage_options=True)
    assert result_of(grant(web, begin(web), password=second)) == "excessive_rights"
    assert wp.deleted == [wp.uuids[1]]  # отозван только новый, лишний по правам; прежний работает
    assert row(db).app_password_uuid == wp.uuids[0] and row(db).status == "active"


# ---- возврат: state ------------------------------------------------------------------------------------------------

def test_replayed_state_is_refused_and_changes_nothing(web, db, gw, wp):
    owner_with_site(web)
    state = begin(web)
    name = project_cookie(web.cookies, wa.NONCE_COOKIE)
    assert result_of(grant(web, state)) == "ok"
    before = row(db).app_password_enc
    wp.expect_auth = ("echo-ai", "n" * 24)
    web.cookies.set(name, "x", path="/")
    assert result_of(grant(web, state, password="n" * 24)) == "state_invalid"
    assert row(db).app_password_enc == before


def test_replayed_state_with_valid_cookie_is_refused(web, db, gw, wp):
    """Cookie с nonce остается у браузера (злоумышленник вернул ее): одноразовость держит таблица oauth_nonce."""
    owner_with_site(web)
    r = start(web)
    state = parts(r.json()["authorize_url"])[1]
    name = project_cookie(web.cookies, wa.NONCE_COOKIE)
    nonce = web.cookies.get(name)
    assert result_of(grant(web, state)) == "ok"
    wp.expect_auth = ("echo-ai", "n" * 24)
    web.cookies.set(name, nonce, path="/")
    assert result_of(grant(web, state, password="n" * 24)) == "state_invalid"
    assert wpc.load(db, row(db).client_id)[0].app_password == PLAIN


def test_forged_and_garbage_state_refused(web, db, gw, wp):
    owner_with_site(web)
    state = begin(web)
    body, sig = state.split(".")
    flipped = body + "." + ("A" if sig[0] != "A" else "B") + sig[1:]
    for bad in (flipped, "", "x", "a.b", body, body + "." + sig + "x", ".", "..", state.replace(".", "..")):
        assert result_of(grant(web, bad)) == "state_invalid", bad
    name = project_cookie(web.cookies, wa.NONCE_COOKIE)
    nonce = web.cookies.get(name)
    other = forge(web, db, ref=wa.ref(db.scalar(select(WpCredential.client_id)), "https://evil.example", 0))
    assert result_of(grant(web, other.replace(".", "x."))) == "state_invalid"
    assert row(db).app_password_enc is None
    web.cookies.set(name, nonce, path="/")
    assert result_of(grant(web, state)) == "ok"  # неудачные попытки state не израсходовали


def test_state_signed_with_other_key_is_refused(web, db, gw, wp):
    owner_with_site(web)
    begin(web)
    cid = row(db).client_id
    sid = db.scalars(select(UserSession.id)).first()
    state, nonce = y.make_state(b"Z" * 40, wa.ref(cid, "https://client.example", 0), str(sid), y.MemoryNonceStore())
    web.cookies.set(nonce_cookie(wa.NONCE_COOKIE, str(cid)), nonce, path="/")
    assert result_of(grant(web, state)) == "state_invalid"


def test_state_of_yandex_login_flow_is_not_accepted(web, db, gw, wp):
    owner_with_site(web)
    begin(web)
    cid = row(db).client_id
    state = forge(web, db, ref=str(cid))  # ref «подключение Яндекса» не годится для WordPress
    assert result_of(grant(web, state)) == "state_invalid"


def test_expired_state_is_refused(web, db, gw, wp):
    owner_with_site(web)
    begin(web)
    old = forge(web, db, now=time.time() - y.STATE_TTL - 5)
    assert result_of(grant(web, old)) == "state_invalid"
    fresh = forge(web, db, now=time.time() - y.STATE_TTL + 30)
    assert result_of(grant(web, fresh)) == "ok"


def test_state_without_cookie_nonce_is_refused(web, db, gw, wp):
    owner_with_site(web)
    state = begin(web)
    web.cookies.clear()
    sign_in(web, "code-2")  # тот же человек, новая сессия, без cookie nonce
    assert result_of(grant(web, state)) == "state_invalid"


def test_state_bound_to_session(web, db, gw, wp):
    owner_with_site(web)
    r = start(web)
    state = parts(r.json()["authorize_url"])[1]
    name = project_cookie(web.cookies, wa.NONCE_COOKIE)
    nonce = web.cookies.get(name)
    second = TestClient(app, follow_redirects=False)  # тот же человек, другая сессия, nonce тот же
    sign_in(second, "code-9")
    second.cookies.set(name, nonce, path="/")
    assert result_of(grant(second, state)) == "state_invalid"
    assert row(db).app_password_enc is None
    assert result_of(grant(web, state)) == "ok"  # исходная сессия по-прежнему может завершить


def test_state_of_other_client_is_refused_and_isolated(web, db, gw, wp):
    owner_with_site(web)
    state_a = begin(web)
    cid_a = row(db).client_id
    b = logged_in(db, gw, "2002", "petr", "Петр")
    # клиент B подставляет state клиента A (с его cookie nonce): членства в A нет
    name = project_cookie(web.cookies, wa.NONCE_COOKIE)
    b.cookies.set(name, web.cookies.get(name), path="/")
    assert result_of(grant(b, state_a)) == "state_invalid"
    assert b.get("/api/connections/wordpress").json()["status"] == "not_connected"
    # свой state B, но ref чужого клиента
    forged = forge(b, db, client_id=cid_a)
    assert result_of(grant(b, forged)) == "state_invalid"
    assert web.get("/api/connections/wordpress").json()["status"] == "not_connected"  # у A еще ничего не сохранено
    assert result_of(grant(web, state_a)) == "ok"
    assert b.get("/api/connections/wordpress").json()["status"] == "not_connected"
    assert row(db).client_id == cid_a
    assert db.query(WpCredential).filter(WpCredential.app_password_enc.is_not(None)).count() == 1


def test_member_not_owner_cannot_finish(web, db, gw, wp):
    owner_with_site(web)
    begin(web)
    cid = row(db).client_id
    user = AppUser(yandex_uid="3003", yandex_login="olga", display_name="Ольга")
    db.add(user)
    db.flush()
    db.add(Membership(user_id=user.id, client_id=cid, role="member"))
    db.commit()
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    member = TestClient(app, follow_redirects=False)
    sign_in(member)
    state = forge(member, db, client_id=cid, session_id=db.scalars(
        select(UserSession.id).where(UserSession.user_id == user.id)).first())
    assert result_of(grant(member, state)) == "owner_only"
    assert row(db).app_password_enc is None
    assert audit(db, "wordpress.authorize") == []


def test_callback_without_session(web, db, gw, wp):
    owner_with_site(web)
    state = begin(web)
    anon = TestClient(app, follow_redirects=False)
    name = project_cookie(web.cookies, wa.NONCE_COOKIE)
    anon.cookies.set(name, web.cookies.get(name), path="/")
    r = grant(anon, state)
    assert result_of(r) == "session_expired" and PLAIN not in r.headers["location"]
    assert row(db).app_password_enc is None


def test_site_changed_between_start_and_callback(web, db, gw, wp):
    owner_with_site(web)
    state = begin(web)
    assert web.put("/api/site", json={"url": "other.example", "engine": "wordpress"}, headers=H).status_code == 200
    assert result_of(grant(web, state)) == "site_changed"
    assert wp.deleted == [UUID] and row(db).app_password_enc is None  # на сайт ушел только отзыв выданного пароля


def test_no_site_at_callback(web, db, gw, wp):
    owner_with_site(web)
    state = begin(web)
    db.execute(WpCredential.__table__.update().values(site_url=None))
    db.execute(text("DELETE FROM site"))
    db.commit()
    assert result_of(grant(web, state)) == "no_site"


# ---- пароль не попадает в журналы и ошибки -----------------------------------------------------------------------

def test_unexpected_failure_logs_only_class_name_and_audits_nothing_secret(web, db, gw, wp, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    owner_with_site(web)
    state = begin(web)

    def boom(*a, **k):
        raise RuntimeError("секрет %s и %s" % (PLAIN, PASSWORD))
    monkeypatch.setattr(wpc, "connect", boom)
    r = grant(web, state)
    assert result_of(r) == "failed" and PLAIN not in r.headers["location"]
    assert "RuntimeError" in app_log(caplog) and PLAIN not in app_log(caplog) and PASSWORD not in app_log(caplog)
    assert PLAIN not in caplog.text.split("callback?")[0]  # исходящие запросы к сайту клиента без пароля в адресе
    assert all(PLAIN not in str(a.detail) for a in db.scalars(select(AuditLog)).all())
    assert row(db).app_password_enc is None


def test_encryption_key_failure_is_storage_error(web, db, gw, wp, monkeypatch):
    owner_with_site(web)
    state = begin(web)
    monkeypatch.delenv("TOKEN_ENC_KEY")
    assert result_of(grant(web, state)) == "storage"


def test_password_in_query_never_logged_by_server_config():
    """Журнал доступа выключен в коде uvicorn, а Caddy прячет всю строку после «?» в своем журнале (ops/Caddyfile)."""
    from echo_api.__main__ import server_options
    assert server_options()["access_log"] is False
    caddy = (Path(__file__).resolve().parents[2] / "ops" / "Caddyfile").read_text(encoding="utf-8")
    assert 'request>uri regexp "([A-Za-z0-9_-]{40,})|([?]).*$" "${2}REDACTED"' in caddy
    # сам фильтр: адрес возврата с паролем после него не содержит ни state, ни логина, ни пароля (Go и Python RE2/re
    # одинаково читают это выражение, замена ${2} это вторая группа)
    import re
    pattern = re.search(r'request>uri regexp "([^"]+)" "\$\{2\}REDACTED"', caddy).group(1)
    uri = "%s?state=%s&site_url=https%%3A%%2F%%2Fclient.example&user_login=echo-ai&password=%s" % (
        CALLBACK, "s" * 90, PLAIN)
    logged = re.sub(pattern, lambda m: (m.group(2) or "") + "REDACTED", uri)
    assert logged == CALLBACK + "?REDACTED"
    assert PLAIN not in logged and "echo-ai" not in logged and "state=" not in logged
    # Журналов два: общий (ошибки) и журнал роботов блогов (решение 152, docs/AI-BOTS.md): он только в блоке блогов
    # (api., где адрес возврата, исключен), только для строк агента роботов, строку запроса Caddy срезает до отправки,
    # и записи уходят в память службы по UDP, а не в файл или journald.
    assert caddy.count("log {") == 2
    blog = caddy[caddy.index("\nhttps:// {"):]
    assert blog.count("log {") == 1 and "output net udp/127.0.0.1:9124" in blog and "log_skip @not_ai_bot" in blog
    assert caddy.index("log_skip @not_ai_bot") > caddy.index("\nhttps:// {")


def test_two_projects_in_two_tabs_both_connect(web, db, gw, wp):
    """Issue #478: вторая вкладка перезаписывала cookie первой, и первое подключение кончалось `state_invalid`."""
    owner_with_site(web)
    first = web.get("/api/me").json()["client"]["id"]
    second = web.post("/api/projects", json={"name": "Лида", "site_url": "other.example"}, headers=H).json()["id"]
    heads = {pid: {**H, "X-Echo-Project": pid} for pid in (first, second)}
    assert web.put("/api/site", json={"url": "other.example", "engine": "wordpress"},
                   headers=heads[second]).status_code == 200
    states = {}
    for pid, host in ((first, "client.example"), (second, "other.example")):
        wp.endpoint = "https://%s/wp-admin/authorize-application.php" % host
        r = web.post(START, json={}, headers=heads[pid])
        assert r.status_code == 200, r.text
        states[pid] = parts(r.json()["authorize_url"])[1]
    for pid, host in ((first, "client.example"), (second, "other.example")):
        assert result_of(grant(web, states[pid], site_url="https://" + host)) == "ok", pid
    saved = {str(r.client_id): r.status for r in db.scalars(select(WpCredential))}
    assert saved == {first: "active", second: "active"}
    assert not [c.name for c in web.cookies.jar if "nonce" in c.name]
