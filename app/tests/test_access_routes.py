"""Два браузера и разные проекты. Оба клиента тестовые, запросов наружу нет."""
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in

from echo_api import access_providers as providers
from echo_api import projects
from echo_api.main import app

API = "https://api.echo-ai.tech"
H = {"Origin": API}


def create(web, host):
    resp = web.post("/api/projects", json={"name": host, "site_url": host}, headers={"Origin": ORIGIN})
    assert resp.status_code == 201
    return {"Origin": ORIGIN, projects.HEADER: resp.json()["id"]}


def invite(web, headers, host):
    resp = web.post("/api/access-link", headers=headers, json={
        "domain": host, "email": "owner@example.org", "google_email": "google@example.org",
    })
    assert resp.status_code == 200, resp.text
    url = urlsplit(resp.json()["url"])
    assert url.path == "/access-link" and not url.query
    return url.fragment


def test_phone_flow_switch_and_replay(web, monkeypatch):
    sign_in(web)
    a = create(web, "example.org")
    token = invite(web, a, "example.org")
    phone = TestClient(app, base_url=API, follow_redirects=False)
    assert phone.get("/access-link").status_code == 200
    assert phone.get("/api/access-link").status_code == 401
    assert phone.post("/access-link/status", json={"token": token}).status_code == 403
    body = {"token": token, "provider": "yandex"}
    link = phone.post("/access-link/start", headers=H, json=body).json()["url"]
    state = parse_qs(urlsplit(link).query)["state"][0]
    b = create(web, "second.example.org")
    calls = []

    def finish(db, provider, code, email, client_id, user_id, url):
        calls.append((provider, str(client_id), url))
        return "missing"

    monkeypatch.setattr(providers, "finish", finish)
    params = {"state": state, "code": "test-code"}
    web.get("/auth/yandex/callback", params=params)
    assert not calls
    result = phone.get("/auth/yandex/callback", params=params)
    assert result.status_code == 303 and result.headers["location"] == "/access-link"
    assert not any("session" in s for s in result.headers.get_list("set-cookie"))
    phone.get("/auth/yandex/callback", params=params)
    assert calls == [("yandex", a[projects.HEADER], "https://example.org")]
    assert web.get("/api/access-link", headers=b).json()["active"] is False
    assert web.get("/api/access-link", headers=a).json()["yandex"] == "missing"
    assert phone.get("/api/me").status_code == 401
    assert phone.post("/access-link/skip", headers=H, json=body).json()["yandex"] == "skipped"
    assert web.post("/api/access-link/revoke", headers=b, json={"domain": "example.org"}).status_code == 409
    assert web.post("/api/access-link/revoke", headers=a, json={"domain": "example.org"}).status_code == 200
    assert phone.post("/access-link/start", headers=H, json=body).status_code == 410


def test_reissue_and_google_recipient(web, monkeypatch):
    sign_in(web)
    headers = create(web, "example.org")
    old = invite(web, headers, "example.org")
    new = invite(web, headers, "example.org")
    phone = TestClient(app, base_url=API, follow_redirects=False)
    assert phone.post("/access-link/status", headers=H, json={"token": old}).status_code == 410
    result = phone.post("/access-link/status", headers=H, json={"token": new})
    assert set(result.json()) == {"domain", "google", "yandex"}
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test")
    link = phone.post("/access-link/start", headers=H, json={"token": new, "provider": "google"}).json()["url"]
    state = parse_qs(urlsplit(link).query)["state"][0]
    matches = []

    def finish(db, provider, code, email, *args):
        matches.append(providers.access_invites.email_matches(email, "google@example.org"))
        raise providers.AccessError("отказ")

    monkeypatch.setattr(providers, "finish", finish)
    phone.get("/auth/google/callback", params={"state": state, "code": "test"})
    assert matches == [True]
    assert web.get("/api/access-link", headers=headers).json()["google"] == "failed"


def test_hidden_resources_and_nested_streams():
    conn = SimpleNamespace(delegated_domain="example.org")
    part = {"status": "ok", "items": [
        {"fits": True, "streams": [{"uri": "https://example.org"}, {"uri": "https://other.org"}]},
        {"fits": True, "streams": [{"uri": "https://example.org"}]},
        {"fits": False, "streams": [{"uri": "https://other.org"}]},
    ]}
    providers.restrict_discovery(conn, "https://example.org", ga4=part)
    assert part["items"] == [{"fits": True, "streams": [{"uri": "https://example.org"}]}]
    providers.restrict_discovery(conn, "https://other.org", ga4=part)
    assert part == {"items": [], "status": "none"}


def test_two_providers_one_link_and_local_disconnect(web, monkeypatch):
    sign_in(web)
    headers = create(web, "example.org")
    token = invite(web, headers, "example.org")
    phone = TestClient(app, base_url=API, follow_redirects=False)
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test")
    y, g = providers.y, providers.g
    monkeypatch.setattr(y, "exchange_code", lambda *a, **k: y.Tokens("ys", "yr", 9999999999, None))
    monkeypatch.setattr(g, "exchange_code", lambda *a, **k: y.Tokens("gs", "gr", 9999999999, g.GSC_SCOPE))
    monkeypatch.setattr(providers, "_identity", lambda provider, access: (
        "123", "google@example.org" if provider == "google" else "owner@example.org"))
    monkeypatch.setattr(providers.ya.YandexApi, "metrika_counters", lambda *a: [
        {"id": 125, "site": "example.org"}, {"id": 126, "site": "another.org"}])
    monkeypatch.setattr(providers.ya.YandexApi, "webmaster_hosts", lambda *a: [])
    monkeypatch.setattr(providers.ga.GoogleApi, "gsc_sites", lambda *a: [
        {"site_url": "sc-domain:example.org", "verified": True}])
    for provider in ("yandex", "google"):
        body = {"token": token, "provider": provider}
        link = phone.post("/access-link/start", headers=H, json=body).json()["url"]
        state = parse_qs(urlsplit(link).query)["state"][0]
        phone.get(f"/auth/{provider}/callback", params={"state": state, "code": "temporary"})
        assert web.get("/api/access-link", headers=headers).json()[provider] == "connected"
        assert phone.post("/access-link/start", headers=H, json=body).status_code == 410
    site = web.get("/api/me", headers=headers).json()["site"]
    assert str(site["metrika_counter_id"]) == "125"
    assert site["gsc_site_url"] == "sc-domain:example.org"
    assert web.post("/api/site/webmaster/add", headers=headers).status_code == 403
    assert web.delete("/api/connections/google", headers=headers).json() == {"google_revoked": False}
    summary = web.get("/api/access-link", headers=headers).json()
    assert summary["yandex"] == "connected" and summary["google"] == "failed"
