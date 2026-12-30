"""Подключение сайта из репозитория через GitHub App Echo AI (Issue #757, docs/GITHUB-APP.md, этап 5 SITE-REPO.md).

Настоящий PostgreSQL, поддельный GitHub (приложение, OAuth и репозиторий в одном httpx.MockTransport), настоящая сессия
клиента. Проверяется: JWT приложения, ключ установки на один репозиторий с правами по шагу, номер установки из адреса
возврата не принимается на веру (только установки и репозитории, которые видит этот человек и куда может писать),
ключ пользователя отзывается, выбор из нескольких репозиториев по подписанному списку, отключение без «отзыва» и
перевод доступа в needs_action, когда установку удалили. Имен репозиториев клиентов здесь нет (решение 83).
"""
import base64
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fake_github import REPO, FakeGitHub
from helpers import ORIGIN, project_cookie, sign_in
from sqlalchemy import select, text

from echo_api import github_app as app_gh
from echo_api import repo_access
from echo_api.github_app_routes import get_app_gateway
from echo_api.main import app
from echo_api.models import AuditLog, Client, RepoAccess

H = {"Origin": ORIGIN}
URL = "/api/repo-access"
START = URL + "/github-app/start"
SITE_HOST = "acme.example"
APP_ID = "424242"
INSTALL = 9001
REPO_ID = 7001
FORMAT = {"generator": "astro", "dir": "src/content/blog", "file": "{slug}.md",
          "url": "https://%s/blog/{slug}/" % SITE_HOST,
          "fields": {"title": "title", "description": "description", "date": "pubDate"}}
_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_PEM = _KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                          serialization.NoEncryption())


class FakeApp:
    """Приложение, OAuth и пользовательские установки GitHub плюс FakeGitHub для чтения репозитория."""

    def __init__(self):
        self.gh = FakeGitHub()
        self.installs = {INSTALL: {"account": "acme-web", "repos": [(REPO_ID, REPO, True)], "app_id": int(APP_ID)}}
        self.visible = [INSTALL]  # установки, которые видит пользователь
        self.token_requests = []
        self.revoked_user = []
        self.codes = {"good": "ghu_" + "U" * 36}
        self.token_status = None  # подмена ответа выпуска ключа установки (404, 422, 403)
        self.issued = 0
        self.bad_tokens = set()  # ключи установки, которым репозиторий отвечает 401 (GitHub отозвал их раньше срока)
        self.whole = set()  # установки «All repositories»
        self.website = {}  # поле Website репозитория: номер -> адрес
        self.suspended = set()  # приостановленные установки (сверка установок, Issue #824)
        self.token_inst = {}  # ключ установки -> номер установки (GET /installation/repositories)
        self.token_reply = None  # подмена ответа выпуска ключа: (статус, заголовки, текст)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path
        auth = request.headers.get("authorization", "")
        if host == "github.com" and path == "/login/oauth/access_token":
            form = parse_qs(request.content.decode())
            token = self.codes.get(form.get("code", [""])[0])
            if form.get("client_secret") != ["s" * 40] or form.get("client_id") != ["Iv23liTEST"]:
                return httpx.Response(200, json={"error": "incorrect_client_credentials"})
            return httpx.Response(200, json={"access_token": token} if token else {"error": "bad_verification_code"})
        if path == "/app":
            assert _jwt_ok(auth), "GET /app без годного JWT"
            return httpx.Response(200, json={"id": int(APP_ID), "client_id": "Iv23liTEST", "slug": "echo-ai-clients"})
        m = re.fullmatch(r"/app/installations/(\d+)/access_tokens", path)
        if m and request.method == "POST":
            assert _jwt_ok(auth), "ключ установки без годного JWT"
            body = json.loads(request.content)
            self.token_requests.append((int(m.group(1)), body))
            if self.token_reply:
                status, headers, text = self.token_reply
                return httpx.Response(status, headers=headers, text=text)
            if self.token_status:
                return httpx.Response(self.token_status, json={"message": "x"})
            inst = self.installs.get(int(m.group(1)))
            if inst is None:
                return httpx.Response(404, json={"message": "Not Found"})
            if any(rid not in [r[0] for r in inst["repos"]] for rid in body.get("repository_ids", [])):
                return httpx.Response(422, json={"message": "There is at least one repository that does not exist"})
            self.issued += 1
            token = "ghs_%04d" % self.issued + "T" * 36
            self.token_inst[token] = int(m.group(1))
            return httpx.Response(201, json={"token": token, "expires_at": "2099-01-01T00:00:00Z"})
        if path == "/app/installations" and request.method == "GET":
            assert _jwt_ok(auth), "список установок без годного JWT"
            mine = sorted(i for i in self.installs if self.installs[i]["app_id"] == int(APP_ID))
            items = [{"id": i, "account": {"login": self.installs[i]["account"],
                                           "id": self.installs[i].get("owner_id", 5001)},
                      "repository_selection": "all" if i in self.whole else "selected",
                      "suspended_at": "2026-12-18T00:00:00Z" if i in self.suspended else None} for i in mine]
            per, page = int(request.url.params.get("per_page", 30)), int(request.url.params.get("page", 1))
            return httpx.Response(200, json=items[(page - 1) * per:page * per])
        if path == "/installation/repositories":
            inst = self.installs[self.token_inst[auth.removeprefix("Bearer ").removeprefix("token ")]]
            repos = [{"id": rid, "full_name": name, "owner": {"id": inst.get("owner_id", 5001)}}
                     for rid, name, _ in inst["repos"]]
            per, page = int(request.url.params.get("per_page", 30)), int(request.url.params.get("page", 1))
            return httpx.Response(200, json={"total_count": len(repos),
                                             "repositories": repos[(page - 1) * per:page * per]})
        if path == "/user/installations":
            assert auth == "Bearer " + self.codes["good"]
            items = [{"id": i, "app_id": self.installs[i]["app_id"], "account": {"login": self.installs[i]["account"]},
                      "repository_selection": "all" if i in self.whole else "selected"}
                     for i in self.visible if i in self.installs]
            return httpx.Response(200, json={"total_count": len(items), "installations": items})
        m = re.fullmatch(r"/user/installations/(\d+)/repositories", path)
        if m:
            inst = self.installs[int(m.group(1))]
            repos = [{"id": rid, "full_name": name, "archived": False, "permissions": {"push": push, "admin": False},
                      "homepage": self.website.get(rid), "owner": {"id": inst.get("owner_id", 5001)}}
                     for rid, name, push in inst["repos"]]
            per, page = int(request.url.params.get("per_page", 30)), int(request.url.params.get("page", 1))
            return httpx.Response(200, json={"total_count": len(repos),
                                             "repositories": repos[(page - 1) * per:page * per]})
        if re.fullmatch(r"/applications/[^/]+/token", path) and request.method == "DELETE":
            self.revoked_user.append(json.loads(request.content)["access_token"])
            return httpx.Response(204)
        if path == "/credentials/revoke":
            raise AssertionError("у доступа через приложение отзывать нечего")
        if auth.removeprefix("token ").removeprefix("Bearer ") in self.bad_tokens:
            return httpx.Response(401, json={"message": "Bad credentials"})
        return self.gh.handle(request)

    def transport(self):
        return httpx.MockTransport(self)


def _jwt_ok(auth: str) -> bool:
    try:
        head, body, sig = auth.removeprefix("Bearer ").split(".")
        pad = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))  # noqa: E731
        _KEY.public_key().verify(pad(sig), ("%s.%s" % (head, body)).encode(), padding.PKCS1v15(), hashes.SHA256())
        claims = json.loads(pad(body))
        return claims["iss"] == APP_ID and 0 < claims["exp"] - claims["iat"] <= 600
    except Exception:  # noqa: BLE001
        return False


@pytest.fixture
def appenv(monkeypatch):
    monkeypatch.setenv("ECHO_GH_APP_ID", APP_ID)
    monkeypatch.setenv("ECHO_GH_APP_SLUG", "echo-ai-clients")
    monkeypatch.setenv("ECHO_GH_APP_CLIENT_SECRET", "s" * 40)
    monkeypatch.setenv("ECHO_GH_APP_PRIVATE_KEY_B64", base64.b64encode(_PEM).decode())
    monkeypatch.delenv("ECHO_GH_APP_CLIENT_ID", raising=False)


@pytest.fixture
def fake(web, appenv, monkeypatch):
    f = FakeApp()
    gateway = app_gh.Gateway(transport=f.transport())
    monkeypatch.setattr(app_gh, "_GATEWAY", gateway)  # публикатор и token_for берут общий шлюз процесса
    app.dependency_overrides[get_app_gateway] = lambda: gateway
    app.dependency_overrides[repo_access.get_checker] = lambda: repo_access.Checker(transport=f.transport(),
                                                                                    app=gateway)
    yield f
    app.dependency_overrides.pop(get_app_gateway, None)
    app.dependency_overrides.pop(repo_access.get_checker, None)


def owner_with_site(web):
    sign_in(web)
    r = web.put("/api/site", json={"url": SITE_HOST, "engine": "static"}, headers=H)
    assert r.status_code == 200, r.text


def start(web, mode="install"):
    r = web.post(START, json={"consent": True, "consent_version": repo_access.APP_CONSENT_VERSION, "mode": mode},
                 headers=H)
    assert r.status_code == 200, r.text
    return r.json()["url"]


def state_of(url):
    return parse_qs(urlparse(url).query)["state"][0]


def back(r):
    assert r.status_code == 302, r.text
    return {k: v[0] for k, v in parse_qs(urlparse(r.headers["location"]).query).items()}


def callback(web, url, **params):
    return web.get("/auth/github/callback", params={"code": "good", "state": state_of(url), **params})


def row(db):
    r = db.scalar(select(RepoAccess))
    if r is not None:
        db.refresh(r)
    return r


# ---- модуль приложения ------------------------------------------------------------------------------------------

def test_jwt_is_rs256_with_app_id_and_short_life(appenv):
    token = app_gh.make_jwt(now=1_800_000_000)
    assert _jwt_ok("Bearer " + token)
    claims = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))
    assert claims == {"iat": 1_800_000_000 - 60, "exp": 1_800_000_000 + 540, "iss": APP_ID}


def test_not_configured_without_secret_or_with_bad_key(appenv, monkeypatch):
    assert app_gh.configured()
    monkeypatch.setenv("ECHO_GH_APP_PRIVATE_KEY_B64", base64.b64encode(b"not a key").decode())
    assert not app_gh.configured()
    with pytest.raises(app_gh.AppError):
        app_gh.make_jwt()
    monkeypatch.setenv("ECHO_GH_APP_PRIVATE_KEY_B64", base64.b64encode(_PEM).decode())
    monkeypatch.delenv("ECHO_GH_APP_CLIENT_SECRET")
    assert not app_gh.configured()


def test_installation_token_is_scoped_to_one_repo_and_step(appenv):
    f = FakeApp()
    gw = app_gh.Gateway(transport=f.transport())
    read = gw.installation_token(INSTALL, REPO_ID, write=False)
    assert read.startswith("ghs_") and gw.installation_token(INSTALL, REPO_ID, write=False) == read  # из памяти
    gw.installation_token(INSTALL, REPO_ID, write=True)
    assert f.token_requests == [
        (INSTALL, {"repository_ids": [REPO_ID], "permissions": app_gh.READ}),
        (INSTALL, {"repository_ids": [REPO_ID], "permissions": app_gh.WRITE})]
    assert app_gh.READ["contents"] == "read" and "workflows" not in app_gh.WRITE
    for status, code in ((404, "app_removed"), (422, "app_repo_removed"), (403, "app_suspended"),
                         (401, "app_config"), (502, "network")):
        f.token_status = status
        with pytest.raises(app_gh.AppError) as e:
            app_gh.Gateway(transport=f.transport()).installation_token(INSTALL, REPO_ID, write=True)
        assert e.value.code == code and e.value.permanent == (code in app_gh.PERMANENT)


@pytest.mark.parametrize("headers,text", [({"retry-after": "60"}, '{"message": "x"}'),
                                          ({}, '{"message": "You have exceeded a secondary rate limit."}'),
                                          ({"x-ratelimit-remaining": "0"}, '{"message": "API rate limit exceeded"}')])
def test_secondary_rate_limit_is_transient_not_suspended(appenv, headers, text):
    """403 вторичного предела GitHub (retry-after или текст) временный сбой, а не app_suspended (Issue #824, п. 3)."""
    f = FakeApp()
    f.token_reply = (403, headers, text)
    with pytest.raises(app_gh.AppError) as e:
        app_gh.Gateway(transport=f.transport()).installation_token(INSTALL, REPO_ID, write=True)
    assert e.value.code == "rate_limited" and not e.value.permanent
    f.token_reply = (403, {}, '{"message": "This installation has been suspended"}')
    with pytest.raises(app_gh.AppError) as e:
        app_gh.Gateway(transport=f.transport()).installation_token(INSTALL, REPO_ID, write=True)
    assert e.value.code == "app_suspended" and e.value.permanent


def test_candidates_only_own_app_writable_and_hint_narrows(appenv):
    f = FakeApp()
    f.installs[INSTALL]["repos"].append((7002, "acme-web/readonly", False))  # без права записи
    f.installs[555] = {"account": "other-app", "repos": [(1, "x/y", True)], "app_id": 1}  # чужое приложение
    f.installs[9002] = {"account": "acme-org", "repos": [(7003, "acme-org/site", True)], "app_id": int(APP_ID)}
    f.visible = [INSTALL, 555, 9002]
    gw = app_gh.Gateway(transport=f.transport())
    got = gw.candidates(f.codes["good"])
    assert [(c.installation_id, c.repo) for c in got] == [(INSTALL, REPO), (9002, "acme-org/site")]
    assert [c.installation_id for c in gw.candidates(f.codes["good"], hint=9002)] == [9002]
    # подделанный номер установки, которой человек не видит, ничего не сужает и ничего не добавляет
    assert len(gw.candidates(f.codes["good"], hint=123456)) == 2


def test_candidates_read_all_pages_and_put_site_like_repo_first(appenv):
    f = FakeApp()
    f.installs[INSTALL]["repos"] = [(100 + i, "acme-web/lib-%03d" % i, True) for i in range(149)]
    f.installs[INSTALL]["repos"].append((999, "acme-web/acme-example-site", True))  # 150-й, на второй странице
    gw = app_gh.Gateway(transport=f.transport())
    got = gw.candidates(f.codes["good"], site_host=SITE_HOST)
    assert len(got) == 150 and got[0].repo == "acme-web/acme-example-site"
    assert [c.repo for c in got[1:3]] == ["acme-web/lib-000", "acme-web/lib-001"]  # остальные в порядке GitHub
    assert app_gh.site_rank("o/lida-ai", "www.lida-ai.ru") == 0 and app_gh.site_rank("o/blog", "lida-ai.ru") == 1


def test_hint_without_writable_repos_falls_back_to_all_installations(appenv):
    f = FakeApp()
    f.installs[9002] = {"account": "acme-org", "repos": [(7003, "acme-org/readonly", False)], "app_id": int(APP_ID)}
    f.visible = [INSTALL, 9002]
    gw = app_gh.Gateway(transport=f.transport())
    assert [c.repo for c in gw.candidates(f.codes["good"], hint=9002)] == [REPO]


def test_refused_token_is_forgotten(appenv):
    f = FakeApp()
    gw = app_gh.Gateway(transport=f.transport())
    first = gw.installation_token(INSTALL, REPO_ID, write=False)
    assert gw.installation_token(INSTALL, REPO_ID, write=False, fresh=True) != first  # fresh не берет из памяти
    f.token_status = 404
    with pytest.raises(app_gh.AppError):
        gw.installation_token(INSTALL, REPO_ID, write=False, fresh=True)
    f.token_status = None
    cached = gw.installation_token(INSTALL, REPO_ID, write=True)
    f.token_status = 403
    with pytest.raises(app_gh.AppError):
        gw.installation_token(INSTALL, REPO_ID, write=False)  # отказ выпуска стирает ключи установки
    f.token_status = None
    assert gw.installation_token(INSTALL, REPO_ID, write=True) != cached


# ---- поток подключения ----------------------------------------------------------------------------------------------

def test_start_needs_owner_consent_and_configured_app(web, db, fake, monkeypatch):
    owner_with_site(web)
    r = web.post(START, json={"consent": False, "consent_version": repo_access.APP_CONSENT_VERSION}, headers=H)
    assert r.json() == {"error": "consent_required"}
    r = web.post(START, json={"consent": True, "consent_version": repo_access.CONSENT_VERSION}, headers=H)
    assert r.status_code == 409 and r.json() == {"error": "consent_outdated"}
    url = start(web)
    assert url.startswith("https://github.com/apps/echo-ai-clients/installations/new?state=")
    assert project_cookie(web.cookies, "echo_github_nonce")
    auth = start(web, mode="authorize")
    assert auth.startswith("https://github.com/login/oauth/authorize?") and "client_id=Iv23liTEST" in auth
    monkeypatch.delenv("ECHO_GH_APP_CLIENT_SECRET")
    r = web.post(START, json={"consent": True, "consent_version": repo_access.APP_CONSENT_VERSION}, headers=H)
    assert r.status_code == 503 and r.json() == {"error": "not_configured"}
    assert web.get(URL).json()["app_available"] is False


def test_install_callback_connects_one_repo_without_storing_secret(web, db, fake):
    owner_with_site(web)
    view = web.get(URL).json()
    assert view["app_available"] is True and view["app_page"] == "https://github.com/apps/echo-ai-clients"
    assert back(callback(web, start(web), installation_id=str(INSTALL), setup_action="install")) == \
        {"connected": "github"}
    acc = row(db)
    assert (acc.method, acc.status, acc.installation_id, acc.repository_id, acc.repo) == \
        ("app", "active", INSTALL, REPO_ID, REPO)
    assert acc.token_enc is None and acc.token_last4 is None
    assert fake.revoked_user == [fake.codes["good"]]  # ключ пользователя отозван сразу
    assert fake.token_requests[-1][1]["permissions"] == app_gh.READ  # проверка только чтением
    detail = db.scalar(select(AuditLog.detail).where(AuditLog.action == "repo.connect"))
    assert detail["method"] == "app" and detail["consent_version"] == repo_access.APP_CONSENT_VERSION
    assert "ghs_" not in json.dumps(detail) and "ghu_" not in json.dumps(detail)
    view = web.get(URL).json()
    assert view["method"] == "app" and view["token_mask"] is None and view["status"] == "no_format"
    assert view["consent_current"] is True and view["consent_version"] == repo_access.APP_CONSENT_VERSION
    assert view["auto_merge"] is True and acc.auto_merge_version == repo_access.APP_AUTO_MERGE_VERSION
    assert "ghs_" not in json.dumps(view)


def test_forged_installation_id_and_foreign_state_are_refused(web, db, fake):
    owner_with_site(web)
    fake.visible = []  # человек не видит ни одной установки: номер из адреса ничего не дает
    assert back(callback(web, start(web), installation_id=str(INSTALL))) == \
        {"connect_error": "no_repo", "provider": "github"}
    assert row(db) is None or row(db).status == "revoked"
    fake.visible = [INSTALL]
    url = start(web)
    assert back(callback(web, url))["connected"] == "github"
    assert back(callback(web, url)) == {"connect_error": "oauth_failed", "provider": "github"}  # state одноразовый
    y_url = web.post("/api/connections/yandex/start", headers=H).json()["url"]
    assert back(web.get("/auth/github/callback", params={"code": "good", "state": state_of(y_url)}))[
        "connect_error"] == "oauth_failed"
    assert back(web.get("/auth/github/callback", params={"setup_action": "request"}))["connect_error"] == \
        "install_requested"


def test_several_repos_go_through_signed_choice(web, db, fake):
    owner_with_site(web)
    fake.installs[INSTALL]["repos"].append((7002, "acme-web/other", True))
    assert back(callback(web, start(web))) == {"connected": "github", "choose": "1"}
    assert row(db) is None or row(db).status == "revoked"
    items = web.get(URL + "/github-app/choices").json()["items"]
    assert [i["repo"] for i in items] == [REPO, "acme-web/other"]
    # не из списка: отказ
    r = web.post(URL + "/github-app/choose", json={"installation_id": INSTALL, "repository_id": 1}, headers=H)
    assert r.status_code == 404
    name = project_cookie(web.cookies, "echo_github_choice")
    cookie = web.cookies.get(name)
    web.cookies.set(name, cookie[:-3] + "AAA", path="/api/repo-access/github-app")
    assert web.get(URL + "/github-app/choices").status_code == 404  # подпись не сходится
    web.cookies.set(name, cookie, path="/api/repo-access/github-app")
    r = web.post(URL + "/github-app/choose", json={"installation_id": INSTALL, "repository_id": REPO_ID}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["method"] == "app" and row(db).repo == REPO


def test_repo_that_names_the_site_is_first_and_marked(web, db, fake):
    """Замечание 42 (#1206): Website репозитория называет адрес сайта: он первый и с пометкой, похожее имя следом."""
    owner_with_site(web)
    host = repo_access.site_host(db, db.scalar(select(Client.id)))
    fake.installs[INSTALL]["repos"] = [(7001, "acme-web/api", True), (REPO_ID, REPO, True),
                                       (7003, "acme-web/zz", True), (7004, "acme-web/docs", True)]
    fake.website = {7001: "https://other.example", 7003: "https://www.%s/blog" % host, 7004: "https://docs." + host}
    assert back(callback(web, start(web))) == {"connected": "github", "choose": "1"}
    items = web.get(URL + "/github-app/choices").json()["items"]
    assert items[0]["repo"] == "acme-web/zz"
    assert [i["repo"] for i in items if i["names_site"]] == ["acme-web/zz"]


def test_empty_website_names_no_site():
    from echo_api.publishing import repo_link

    assert not any(repo_link.same_site(v, "") for v in (None, "", " ", 5))


def test_choice_signed_before_the_mark_is_still_read(monkeypatch):
    """Cookie, выданная прежней версией (без пометки), после выката читается."""
    from echo_api import github_app_routes as routes

    monkeypatch.setenv("OAUTH_STATE_KEY", "k" * 43)
    item = app_gh.Candidate(1, 2, "acme/site", "acme", names_site=True)
    raw = routes._sign_choice("c", "s", [item])
    assert routes._read_choice(raw, "c", "s").items == [item]
    key, body = routes.y.state_key(), json.loads(routes.y._unb64(raw.split(".")[0]))
    body["o"] = [one[:4] for one in body["o"]]
    old = routes.y._b64(json.dumps(body).encode())
    got = routes._read_choice(old + "." + routes.y._sign(key, old), "c", "s")
    assert [(c.repo, c.names_site) for c in got.items] == [("acme/site", False)]


def test_reconnect_after_refused_token_takes_fresh_token(web, db, fake):
    owner_with_site(web)
    back(callback(web, start(web)))
    old = app_gh.get_gateway().installation_token(INSTALL, REPO_ID, write=False)  # из памяти: тот, что проверял
    fake.bad_tokens.add(old)  # GitHub отозвал ключ раньше срока
    before = len(fake.token_requests)
    assert back(callback(web, start(web, mode="authorize"))) == {"connected": "github"}
    assert len(fake.token_requests) == before + 1 and row(db).status == "active"


def test_check_clears_forbidden_for_app_by_write_token(web, db, fake):
    owner_with_site(web)
    back(callback(web, start(web)))
    db.execute(text("UPDATE repo_access SET status = 'needs_action', reason = 'forbidden', "
                    "last_check_at = now() - interval '1 hour'"))
    db.commit()
    r = web.post(URL + "/check", headers=H)
    assert r.status_code == 200 and r.json()["status"] != "needs_action", r.text
    assert fake.token_requests[-1][1]["permissions"] == app_gh.WRITE  # выпуск с записью доказывает права
    assert row(db).reason is None
    # GitHub не дает записи (права не приняты): выпуск 422, причина приложения, а не вечный forbidden
    db.execute(text("UPDATE repo_access SET status = 'needs_action', reason = 'forbidden', "
                    "last_check_at = now() - interval '1 hour'"))
    db.commit()
    fake.token_status = 422
    r = web.post(URL + "/check", headers=H)
    assert (r.json()["status"], r.json()["reason"]) == ("needs_action", "app_repo_removed")


def test_choice_fits_cookie_with_long_names_and_flags(web, db, fake):
    owner_with_site(web)
    fake.whole.add(INSTALL)
    long_owner = "o" * 39
    fake.installs[INSTALL]["repos"] = [(100 + i, "%s/%s-%02d" % (long_owner, "r" * 95, i), True) for i in range(40)]
    fake.installs[INSTALL]["repos"].append((999, long_owner + "/acme-example", True))
    assert back(callback(web, start(web))) == {"connected": "github", "choose": "1"}
    cookie = web.cookies.get(project_cookie(web.cookies, "echo_github_choice"))
    assert len(cookie) <= 3800
    got = web.get(URL + "/github-app/choices").json()
    assert got["items"][0]["repo"] == long_owner + "/acme-example"  # похожий на сайт первым
    assert got["more"] is True and got["whole_account"] is True and 1 < len(got["items"]) < 41


def test_one_repository_one_client(web, db, fake):
    import uuid

    owner_with_site(web)
    other = Client(name="Другой", slug="c-" + uuid.uuid4().hex[:8])
    db.add(other)
    db.flush()
    db.add(RepoAccess(client_id=other.id, provider="github", status="active", method="app", installation_id=1,
                      repository_id=REPO_ID, repo="other/site", base_branch="main",
                      consented_at=repo_access.now()))
    db.commit()
    assert back(callback(web, start(web))) == {"connect_error": "repo_taken", "provider": "github"}


def test_installation_update_from_github_settings(web, db, fake):
    owner_with_site(web)
    r = web.get("/auth/github/callback", params={"code": "good", "installation_id": str(INSTALL),
                                                 "setup_action": "update"})
    assert back(r) == {"connect_error": "install_updated", "provider": "github"}


def test_publisher_gets_write_token_and_removed_app_needs_action(web, db, fake):
    from echo_api.publishing.live import LiveSource

    owner_with_site(web)
    back(callback(web, start(web)))
    cid = db.scalar(select(Client.id))
    repo_access.set_format(db, cid, FORMAT, None, html_checked=True)
    loaded = repo_access.load(db, cid)
    assert loaded.token.startswith("ghs_") and fake.token_requests[-1][1]["permissions"] == app_gh.WRITE
    app_gh.get_gateway().forget(INSTALL)
    fake.token_status = 404  # клиент удалил приложение в GitHub
    src = LiveSource(marker_secret=b"m" * 32, github_transport=fake.transport())
    assert src.get(db, cid, "site") is None
    acc = row(db)
    assert (acc.status, acc.reason) == ("needs_action", "app_removed")


def test_publisher_refusal_forgets_installation_token(web, db, fake):
    from echo_api.publishing.live import LiveSource

    owner_with_site(web)
    back(callback(web, start(web)))
    cid = db.scalar(select(Client.id))
    repo_access.set_format(db, cid, FORMAT, None, html_checked=True)
    channel = LiveSource(marker_secret=b"m" * 32, github_transport=fake.transport()).get(db, cid, "site")
    used = app_gh.get_gateway().installation_token(INSTALL, REPO_ID, write=True)
    channel._on_access("forbidden")  # адаптер получил 403 этим ключом
    assert app_gh.get_gateway().installation_token(INSTALL, REPO_ID, write=True) != used
    assert (row(db).status, row(db).reason) == ("needs_action", "forbidden")


def test_recheck_and_disconnect_for_app(web, db, fake):
    owner_with_site(web)
    back(callback(web, start(web)))
    db.execute(text("UPDATE repo_access SET last_check_at = now() - interval '1 hour'"))
    db.commit()
    app_gh.get_gateway().forget(INSTALL)
    fake.token_status = 422  # репозиторий убрали из установки
    r = web.post(URL + "/check", headers=H)
    assert r.status_code == 200 and r.json()["status"] == "needs_action" and r.json()["reason"] == "app_repo_removed"
    r = web.delete(URL, headers=H)
    assert r.json() == {"remote_revoked": False, "method": "app", "app_page": "https://github.com/apps/echo-ai-clients"}
    acc = row(db)
    assert acc.status == "revoked" and acc.installation_id is None and acc.repository_id is None


@pytest.mark.parametrize("was_on", [True, False])
def test_switching_from_token_to_app_keeps_auto_merge_choice_and_format(web, db, fake, was_on):
    from fake_github import TOKEN

    owner_with_site(web)
    r = web.put(URL, json={"repo": REPO, "token": TOKEN, "consent": True,
                           "consent_version": repo_access.CONSENT_VERSION}, headers=H)
    assert r.status_code == 200, r.text
    cid = db.scalar(select(Client.id))
    repo_access.set_format(db, cid, FORMAT, None, html_checked=True)
    assert repo_access.auto_merge_on(row(db))
    if not was_on:
        repo_access.set_auto_merge(db, cid, None, False)
    since = row(db).auto_merge_at
    back(callback(web, start(web)))
    acc = row(db)
    assert acc.method == "app" and acc.token_enc is None and acc.format_confirmed_at is not None
    assert repo_access.auto_merge_on(acc) is was_on  # новый текст приложения согласован, выбор клиента прежний
    assert acc.auto_merge_version == (repo_access.APP_AUTO_MERGE_VERSION if was_on else None)
    assert not was_on or acc.auto_merge_at > since  # согласие с новым текстом: час считается заново
    with pytest.raises(repo_access.ConnectError):
        repo_access.set_auto_merge(db, cid, None, True, repo_access.AUTO_MERGE_VERSION)
    repo_access.set_auto_merge(db, cid, None, True, repo_access.APP_AUTO_MERGE_VERSION)
    assert repo_access.auto_merge_on(row(db))


def test_renamed_repository_keeps_auto_merge_off(web, db, fake):
    owner_with_site(web)
    back(callback(web, start(web)))
    repo_access.set_auto_merge(db, db.scalar(select(Client.id)), None, False)
    renamed = "acme-web/renamed"
    fake.gh.repo = fake.gh.full_name = renamed
    fake.installs[INSTALL]["repos"] = [(REPO_ID, renamed, True)]
    db.execute(text("UPDATE repo_access SET status = 'needs_action', reason = 'repo_moved'"))
    db.commit()
    assert back(callback(web, start(web, mode="authorize"))) == {"connected": "github"}
    db.expire_all()
    acc = row(db)
    assert (acc.repo, acc.repository_id, acc.status) == (renamed, REPO_ID, "active") and acc.auto_merge_at is None


def test_member_cannot_start(web, db, gw, fake):
    from fastapi.testclient import TestClient
    from test_connections import make_member

    from echo_api import yandex_oauth as y
    from echo_api.models import Membership

    owner_with_site(web)
    make_member(db, db.scalar(select(Membership.client_id)))
    gw.info = y.YandexUser("2002", "petr", "Петр")
    member = TestClient(app, follow_redirects=False)
    sign_in(member, code="member-code")
    r = member.post(START, json={"consent": True, "consent_version": repo_access.APP_CONSENT_VERSION}, headers=H)
    assert r.status_code in (403, 404)


# ---- тексты согласия приложения закреплены за версиями ----------------------------------------------------------

APP_TEXT_SHA = {
    ("app-consent-text", "APP_CONSENT_VERSION", "2026-12-17.1"):
        "04617af42edd286b71725f76e9120988361cfc54da3dd48279803a69958d2621",
    # решение 1478: согласие на подключение содержит и автослияние
    ("app-consent-text", "APP_CONSENT_VERSION", "2026-12-23.2"):
        "e6d9e32f48f5084c0a6212bf62f19c74231cc8604999ad26043156df873f256d",
    # Issue 1591: защита, которую GitHub не применяет на бесплатном тарифе, слиянию не мешает
    ("app-consent-text", "APP_CONSENT_VERSION", "2026-12-24.2"):
        "3c2ccb969fca7ecf54505516522b61e94e209f2206011f1c4a9156b2b48071e2",
    # вместе с подключением включается и правка вышедших страниц
    ("app-consent-text", "APP_CONSENT_VERSION", "2026-12-25.2"):
        "b209be2b8ba60417ff0d5e087309e5aa62e9893e644aaeb5d3cbef3ddac2fd5c",
    ("app-auto-merge-text", "APP_AUTO_MERGE_VERSION", "2026-12-17.1"):
        "9041006662c22b6eaeeeef2c80179f294252c86399382db16dc3d7cf2cb4a469",
    # решение 1024: правила наборов, которые приложение не обходит, автослиянию не мешают
    ("app-auto-merge-text", "APP_AUTO_MERGE_VERSION", "2026-12-18.1"):
        "66d6c0dfa6fc01e5e07178710d8251741a924862e7c70b763473b61a2e2848e3",
    ("app-auto-merge-text", "APP_AUTO_MERGE_VERSION", "2026-12-24.2"):  # Issue 1591
        "9f3670b6d13e1e836fe429073f087fc342bd1c61102214c500455d3f1549d218",
}


@pytest.mark.parametrize("block,const", [("app-consent-text", "APP_CONSENT_VERSION"),
                                         ("app-auto-merge-text", "APP_AUTO_MERGE_VERSION")])
def test_app_consent_texts_are_pinned(block, const):
    src = Path(__file__).resolve().parents[2] / "web" / "src" / "repoAccess.ts"
    if not src.exists():
        pytest.skip("нет каталога web")
    m = re.search(r"// %s:begin.*?\n(.*?)// %s:end" % (block, block), src.read_text(encoding="utf-8"), re.S)
    assert m, "в repoAccess.ts нет блока " + block
    sent = re.search(r'export const %s = "([^"]+)"' % const, m.group(1))
    server = getattr(repo_access, const)
    assert sent and sent.group(1) == server, "версия в repoAccess.ts и на сервере разные"
    assert APP_TEXT_SHA.get((block, const, server)) == hashlib.sha256(m.group(1).encode()).hexdigest(), \
        "текст изменен: поднимите версию"


def test_two_projects_in_two_tabs_both_connect(web, db, fake, monkeypatch):
    """Issue #478: у каждого проекта своя cookie и номера, и списка репозиториев на выбор."""
    monkeypatch.setattr(repo_access.Checker, "check",
                        lambda *_: repo_access.gh.AccessReport(None, base_branch="main"))
    owner_with_site(web)
    fake.installs[INSTALL]["repos"].append((7002, "acme-web/other", True))
    first = web.get("/api/me").json()["client"]["id"]
    second = web.post("/api/projects", json={"name": "Лида", "site_url": "lida.example"}, headers=H).json()["id"]
    heads = {pid: {**H, "X-Echo-Project": pid} for pid in (first, second)}
    assert web.put("/api/site", json={"url": "lida.example", "engine": "static"},
                   headers=heads[second]).status_code == 200
    body = {"consent": True, "consent_version": repo_access.APP_CONSENT_VERSION, "mode": "install"}
    urls = {pid: web.post(START, json=body, headers=heads[pid]).json()["url"] for pid in heads}
    for pid in heads:  # оба возврата с GitHub раньше, чем сделан первый выбор
        assert back(callback(web, urls[pid])) == {"connected": "github", "choose": "1"}, pid
    for pid, repository in ((first, REPO_ID), (second, 7002)):
        assert web.get(URL + "/github-app/choices", headers=heads[pid]).status_code == 200, pid
        r = web.post(URL + "/github-app/choose", json={"installation_id": INSTALL, "repository_id": repository},
                     headers=heads[pid])
        assert r.status_code == 200, r.text
    assert {str(r.client_id): r.repo for r in db.scalars(select(RepoAccess))} == {first: REPO, second: "acme-web/other"}
    assert not [c.name for c in web.cookies.jar if "github" in c.name]
