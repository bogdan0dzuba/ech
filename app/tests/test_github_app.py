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
from helpers import ORIGIN, sign_in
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
            if self.token_status:
                return httpx.Response(self.token_status, json={"message": "x"})
            inst = self.installs.get(int(m.group(1)))
            if inst is None:
                return httpx.Response(404, json={"message": "Not Found"})
            if any(rid not in [r[0] for r in inst["repos"]] for rid in body.get("repository_ids", [])):
                return httpx.Response(422, json={"message": "There is at least one repository that does not exist"})
            self.issued += 1
            return httpx.Response(201, json={"token": "ghs_%04d" % self.issued + "T" * 36,
                                             "expires_at": "2099-01-01T00:00:00Z"})
        if path == "/user/installations":
            assert auth == "Bearer " + self.codes["good"]
            items = [{"id": i, "app_id": self.installs[i]["app_id"], "account": {"login": self.installs[i]["account"]}}
                     for i in self.visible if i in self.installs]
            return httpx.Response(200, json={"total_count": len(items), "installations": items})
        m = re.fullmatch(r"/user/installations/(\d+)/repositories", path)
        if m:
            inst = self.installs[int(m.group(1))]
            repos = [{"id": rid, "full_name": name, "archived": False, "permissions": {"push": push, "admin": False}}
                     for rid, name, push in inst["repos"]]
            return httpx.Response(200, json={"total_count": len(repos), "repositories": repos})
        if re.fullmatch(r"/applications/[^/]+/token", path) and request.method == "DELETE":
            self.revoked_user.append(json.loads(request.content)["access_token"])
            return httpx.Response(204)
        if path == "/credentials/revoke":
            raise AssertionError("у доступа через приложение отзывать нечего")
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


# ---- поток подключения ----------------------------------------------------------------------------------------------

def test_start_needs_owner_consent_and_configured_app(web, db, fake, monkeypatch):
    owner_with_site(web)
    r = web.post(START, json={"consent": False, "consent_version": repo_access.APP_CONSENT_VERSION}, headers=H)
    assert r.json() == {"error": "consent_required"}
    r = web.post(START, json={"consent": True, "consent_version": repo_access.CONSENT_VERSION}, headers=H)
    assert r.status_code == 409 and r.json() == {"error": "consent_outdated"}
    url = start(web)
    assert url.startswith("https://github.com/apps/echo-ai-clients/installations/new?state=")
    assert "echo_github_nonce" in web.cookies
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
    cookie = web.cookies.get("echo_github_choice")
    web.cookies.set("echo_github_choice", cookie[:-3] + "AAA", path="/api/repo-access/github-app")
    assert web.get(URL + "/github-app/choices").status_code == 404  # подпись не сходится
    web.cookies.set("echo_github_choice", cookie, path="/api/repo-access/github-app")
    r = web.post(URL + "/github-app/choose", json={"installation_id": INSTALL, "repository_id": REPO_ID}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["method"] == "app" and row(db).repo == REPO


def test_publisher_gets_write_token_and_removed_app_needs_action(web, db, fake):
    from echo_api.publishing.live import LiveSource

    owner_with_site(web)
    back(callback(web, start(web)))
    cid = db.scalar(select(Client.id))
    repo_access.set_format(db, cid, FORMAT, None)
    loaded = repo_access.load(db, cid)
    assert loaded.token.startswith("ghs_") and fake.token_requests[-1][1]["permissions"] == app_gh.WRITE
    app_gh.get_gateway().forget(INSTALL)
    fake.token_status = 404  # клиент удалил приложение в GitHub
    src = LiveSource(marker_secret=b"m" * 32, github_transport=fake.transport())
    assert src.get(db, cid, "site") is None
    acc = row(db)
    assert (acc.status, acc.reason) == ("needs_action", "app_removed")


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


def test_switching_from_token_to_app_resets_auto_merge_keeps_format(web, db, fake):
    from fake_github import TOKEN

    owner_with_site(web)
    r = web.put(URL, json={"repo": REPO, "token": TOKEN, "consent": True,
                           "consent_version": repo_access.CONSENT_VERSION}, headers=H)
    assert r.status_code == 200, r.text
    cid = db.scalar(select(Client.id))
    repo_access.set_format(db, cid, FORMAT, None)
    repo_access.set_auto_merge(db, cid, None, True, repo_access.AUTO_MERGE_VERSION)
    back(callback(web, start(web)))
    acc = row(db)
    assert acc.method == "app" and acc.token_enc is None and acc.format_confirmed_at is not None
    assert acc.auto_merge_at is None  # согласие на автослияние давалось к тексту «вашим токеном»
    with pytest.raises(repo_access.ConnectError):
        repo_access.set_auto_merge(db, cid, None, True, repo_access.AUTO_MERGE_VERSION)
    repo_access.set_auto_merge(db, cid, None, True, repo_access.APP_AUTO_MERGE_VERSION)
    assert repo_access.auto_merge_on(row(db))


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
    ("app-auto-merge-text", "APP_AUTO_MERGE_VERSION", "2026-12-17.1"):
        "9041006662c22b6eaeeeef2c80179f294252c86399382db16dc3d7cf2cb4a469",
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
