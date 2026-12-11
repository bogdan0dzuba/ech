"""Выход со всех устройств (Issue #195)."""
from fastapi.testclient import TestClient
from helpers import ORIGIN, count, sign_in

from echo_api.main import app
from echo_api.models import UserSession

H = {"Origin": ORIGIN}


def test_logout_all_closes_every_session_of_the_user(web, db, gw):
    sign_in(web)
    other = TestClient(app, follow_redirects=False)  # второе устройство того же человека
    sign_in(other, "code-2")
    assert count(db, UserSession) == 2
    r = web.post("/auth/logout-all", headers=H)
    assert (r.status_code, r.json()) == (200, {"ended": 2})
    assert count(db, UserSession) == 0
    assert web.get("/api/me").status_code == 401
    assert other.get("/api/me").status_code == 401


def test_logout_all_keeps_other_users_sessions(web, db, gw):
    from echo_api import yandex_oauth as y

    sign_in(web)
    gw.info = y.YandexUser("2002", "anna", "Анна")
    stranger = TestClient(app, follow_redirects=False)
    sign_in(stranger, "code-3")
    assert web.post("/auth/logout-all", headers=H).json() == {"ended": 1}
    assert stranger.get("/api/me").status_code == 200


def test_logout_all_needs_session_and_origin(web, db, gw):
    assert web.post("/auth/logout-all", headers=H).status_code == 401
    sign_in(web)
    assert web.post("/auth/logout-all", headers={"Origin": "https://evil.example"}).status_code == 403
    assert web.get("/api/me").status_code == 200
