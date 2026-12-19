"""Режим «поддержка» (Issue #90): просмотр кабинета клиента админом только на чтение, с журналом."""
from datetime import timedelta

from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text

from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AppUser, AuditLog, PlatformAuditLog, SupportSession, now

H = {"Origin": ORIGIN}


def go(cid):
    return {"client_id": cid, "reason": "Проверка заявки"}


def setup_two(web, gw, monkeypatch):
    """Суперадмин ivan и клиент petr с сайтом. Возвращает (admin, petr, id клиента petr)."""
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    return web, petr, petr.get("/api/me").json()["client"]["id"]


def test_start_shows_client_cabinet_read_only(web, db, gw, monkeypatch):
    admin, petr, cid = setup_two(web, gw, monkeypatch)
    own = admin.get("/api/me").json()["client"]["id"]
    r = admin.post("/api/support/start", json=go(cid), headers=H)
    assert r.status_code == 200 and r.json()["client"]["id"] == cid
    me = admin.get("/api/me").json()
    assert me["client"]["id"] == cid and me["client"]["id"] != own
    assert me["support"]["expires_at"] and me["membership_role"] == "member"
    assert admin.get("/api/articles").status_code == 200
    assert admin.get("/api/brief").status_code == 200
    # любая запись и закрытые разделы запрещены на сервере
    for method, path in (("put", "/api/brief"), ("put", "/api/site"), ("delete", "/api/connections/yandex"),
                         ("post", "/api/connections/yandex/start")):
        r = admin.request(method.upper(), path, json={}, headers=H)
        assert (r.status_code, r.json()) == (403, {"error": "support_read_only"}), path
    for path in ("/api/notify/telegram", "/api/site/webmaster", "/api/site/articles-reading"):
        assert admin.get(path).json() == {"error": "support_forbidden"}, path
    # чтение статей по статье: префикс /api/articles у поддержки открыт, запрет явный в самом маршруте (Issue #858)
    r = admin.get("/api/articles/00000000-0000-0000-0000-000000000001/reading")
    assert (r.status_code, r.json()) == (403, {"error": "support_forbidden"})


def test_admin_routes_closed_in_support_mode_and_end_restores(web, db, gw, monkeypatch):
    admin, petr, cid = setup_two(web, gw, monkeypatch)
    own = admin.get("/api/me").json()["client"]["id"]
    admin.post("/api/support/start", json=go(cid), headers=H)
    for path in ("/api/admin/clients", "/api/admin/audit", "/api/admin/admins", "/api/admin/finance",
                 "/api/admin/clients/%s/overview" % cid):
        assert admin.get(path).json() == {"error": "support_mode"}, path
    assert admin.post("/api/support/end", headers=H).json() == {"ended": True}
    assert admin.get("/api/me").json()["client"]["id"] == own
    assert admin.get("/api/admin/clients").status_code == 200
    assert admin.post("/api/support/end", headers=H).json() == {"ended": False}


def test_client_cannot_start_and_unknown_client(web, db, gw, monkeypatch):
    admin, petr, cid = setup_two(web, gw, monkeypatch)
    assert petr.post("/api/support/start", json=go(cid), headers=H).json() == {"error": "admin_only"}
    anon = TestClient(app, follow_redirects=False)
    assert anon.post("/api/support/start", json=go(cid), headers=H).status_code == 401
    assert admin.post("/api/support/start", json={"client_id": "x", "reason": "r"}, headers=H).status_code == 404
    other = "00000000-0000-0000-0000-000000000000"
    assert admin.post("/api/support/start", json={"client_id": other, "reason": "r"}, headers=H).status_code == 404
    assert db.scalar(select(SupportSession.id)) is None


def test_closed_clients_section_cannot_start(web, db, gw, monkeypatch):
    admin, petr, cid = setup_two(web, gw, monkeypatch)
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    olga = TestClient(app, follow_redirects=False)
    sign_in(olga, "code-2")
    admin.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "olga"))
    admin.put(f"/api/admin/admins/{uid}/sections", json={"sections": []}, headers=H)
    assert olga.post("/api/support/start", json=go(cid), headers=H).json() == {"error": "section_closed"}


def test_expired_session_is_rejected(web, db, gw, monkeypatch):
    admin, petr, cid = setup_two(web, gw, monkeypatch)
    own = admin.get("/api/me").json()["client"]["id"]
    admin.post("/api/support/start", json=go(cid), headers=H)
    db.execute(text("UPDATE support_session SET expires_at = now() - interval '1 minute'"))
    db.commit()
    assert admin.get("/api/me").json()["client"]["id"] == own  # окончание: обычный кабинет, не клиентский
    assert admin.get("/api/admin/clients").status_code == 200


def test_cookie_of_other_admin_does_not_work(web, db, gw, monkeypatch):
    admin, petr, cid = setup_two(web, gw, monkeypatch)
    admin.post("/api/support/start", json=go(cid), headers=H)
    token = admin.cookies.get("echo_support")
    assert token
    petr.cookies.set("echo_support", token)
    assert petr.get("/api/me").json()["client"]["id"] == cid and petr.get("/api/me").json()["support"] is None


def test_journal_has_start_requests_end_and_client_sees_view(web, db, gw, monkeypatch):
    admin, petr, cid = setup_two(web, gw, monkeypatch)
    admin.post("/api/support/start", json=go(cid), headers=H)
    admin.get("/api/articles")
    admin.put("/api/brief", json={}, headers=H)  # отказ в журнал запросов не попадает
    admin.post("/api/support/end", headers=H)
    db.expire_all()
    rows = db.execute(select(PlatformAuditLog.action, PlatformAuditLog.detail)
                      .where(PlatformAuditLog.action.like("support.%")).order_by(PlatformAuditLog.id)).all()
    assert [a for a, _ in rows] == ["support.start", "support.request", "support.end"]
    sid = rows[0][1]["support_session_id"]
    assert rows[1][1]["support_session_id"] == sid and rows[1][1]["method"] == "GET"
    assert rows[1][1]["route"].startswith("/api/articles")
    mine = db.scalars(select(AuditLog.action).where(AuditLog.client_id == cid)).all()
    assert "support.view" in mine  # клиент видит, что поддержка смотрела кабинет
    assert "@" not in str(rows) and "petr" not in str(rows)


def test_logout_ends_support_cookie(web, db, gw, monkeypatch):
    admin, petr, cid = setup_two(web, gw, monkeypatch)
    own = admin.get("/api/me").json()["client"]["id"]
    admin.post("/api/support/start", json=go(cid), headers=H)
    admin.post("/auth/logout", headers=H)
    assert admin.cookies.get("echo_support") is None
    gw.info = y.YandexUser("1001", "ivan", "Иван")
    sign_in(admin, "code-9")
    assert admin.get("/api/me").json()["client"]["id"] == own


def test_new_start_closes_previous(web, db, gw, monkeypatch):
    admin, petr, cid = setup_two(web, gw, monkeypatch)
    admin.post("/api/support/start", json=go(cid), headers=H)
    # повторный вход напрямую закрыт: админский маршрут и /start в режиме поддержки допускаются только после выхода
    admin.post("/api/support/end", headers=H)
    admin.post("/api/support/start", json=go(cid), headers=H)
    db.expire_all()
    left = db.scalars(select(SupportSession).where(SupportSession.ended_at.is_(None))).all()
    assert len(left) == 1 and left[0].expires_at - left[0].created_at == timedelta(minutes=30)
    assert now() < left[0].expires_at


def test_taking_clients_section_stops_support_at_once(web, db, gw, monkeypatch):
    admin, petr, cid = setup_two(web, gw, monkeypatch)
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    olga = TestClient(app, follow_redirects=False)
    sign_in(olga, "code-2")
    admin.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "olga"))
    own = olga.get("/api/me").json()["client"]["id"]
    assert olga.post("/api/support/start", json=go(cid), headers=H).status_code == 200
    assert olga.get("/api/me").json()["client"]["id"] == cid
    admin.put(f"/api/admin/admins/{uid}/sections", json={"sections": []}, headers=H)
    me = olga.get("/api/me").json()  # раздел отнят: кабинет клиента больше не открывается
    assert me["client"]["id"] == own and me["support"] is None
    assert olga.get("/api/brief").status_code == 200 and olga.get("/api/articles").json() == []


def test_logout_closes_support_session_on_server_and_journals(web, db, gw, monkeypatch):
    admin, petr, cid = setup_two(web, gw, monkeypatch)
    admin.post("/api/support/start", json=go(cid), headers=H)
    token = admin.cookies.get("echo_support")
    admin.post("/auth/logout", headers=H)
    db.expire_all()
    assert db.scalar(select(SupportSession.ended_at)) is not None
    ends = db.scalars(select(PlatformAuditLog.action).where(PlatformAuditLog.action == "support.end")).all()
    assert ends == ["support.end"]
    gw.info = y.YandexUser("1001", "ivan", "Иван")
    sign_in(admin, "code-9")
    admin.cookies.set("echo_support", token)  # сохраненный токен после нового входа не работает
    own = admin.get("/api/me").json()
    assert own["client"]["id"] != cid and own["support"] is None


def test_logout_all_closes_support_session(web, db, gw, monkeypatch):
    admin, petr, cid = setup_two(web, gw, monkeypatch)
    admin.post("/api/support/start", json=go(cid), headers=H)
    assert admin.post("/auth/logout-all", headers=H).status_code == 200
    db.expire_all()
    assert db.scalar(select(SupportSession.ended_at)) is not None
    detail = db.scalar(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "support.end"))
    assert detail["reason"] == "logout"


def test_parallel_start_gives_409_not_500(web, db, gw, monkeypatch):
    import threading

    admin, petr, cid = setup_two(web, gw, monkeypatch)
    codes = []

    def run():
        c = TestClient(app, follow_redirects=False)
        c.cookies.update(admin.cookies)
        codes.append(c.post("/api/support/start", json=go(cid), headers=H).status_code)

    threads = [threading.Thread(target=run) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert set(codes) <= {200, 409} and 200 in codes, codes
    db.expire_all()
    assert len(db.scalars(select(SupportSession).where(SupportSession.ended_at.is_(None))).all()) == 1


def test_reason_is_required_validated_and_stored(web, db, gw, monkeypatch):
    admin, petr, cid = setup_two(web, gw, monkeypatch)
    raw = {"Content-Type": "application/json", **H}
    cases = ((b'{"client_id":"%s","reason":"   "}' % cid.encode(), "reason_required"),
             (('{"client_id":"%s","reason":"%s"}' % (cid, "я" * 501)).encode(), "reason_too_long"),
             (b'{"client_id":"%s","reason":"a\\u0000b"}' % cid.encode(), "invalid_reason"),
             (b'{"client_id":"%s","reason":"\\ud800"}' % cid.encode(), "invalid_reason"))
    for body, code in cases:
        r = admin.post("/api/support/start", content=body, headers=raw)
        assert (r.status_code, r.json()) == (400, {"error": code})
    assert admin.post("/api/support/start", json={"client_id": cid}, headers=H).status_code == 422  # поля нет
    assert db.scalar(select(SupportSession.id)) is None
    assert admin.post("/api/support/start", json={"client_id": cid, "reason": "  Вопрос   по оплате "},
                      headers=H).status_code == 200
    db.expire_all()
    assert db.scalar(select(SupportSession.reason)) == "Вопрос по оплате"
    detail = db.scalar(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "support.start"))
    assert detail["reason"] == "Вопрос по оплате"
    assert "Вопрос" not in str(db.scalars(select(AuditLog.detail).where(AuditLog.client_id == cid)).all())


def test_start_needs_fresh_login(web, db, gw, monkeypatch):
    admin, petr, cid = setup_two(web, gw, monkeypatch)
    db.execute(text("UPDATE user_session SET created_at = now() - interval '11 minutes'"))
    db.commit()
    r = admin.post("/api/support/start", json={"client_id": cid, "reason": "r"}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})
    assert db.scalar(select(SupportSession.id)) is None


def test_disabling_admin_closes_support_session(web, db, gw, monkeypatch):
    admin, petr, cid = setup_two(web, gw, monkeypatch)
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    olga = TestClient(app, follow_redirects=False)
    sign_in(olga, "code-2")
    admin.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "olga"))
    olga.post("/api/support/start", json={"client_id": cid, "reason": "r"}, headers=H)
    assert admin.post(f"/api/admin/admins/{uid}/disable", headers=H).status_code == 200
    db.expire_all()
    assert db.scalar(select(SupportSession.ended_at).where(SupportSession.admin_user_id == uid)) is not None
    ends = db.scalars(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "support.end")).all()
    assert len(ends) == 1


def test_article_contribution_support_read_only_and_exact_route(web, db, gw, monkeypatch):
    admin, petr, cid = setup_two(web, gw, monkeypatch)
    assert admin.post("/api/support/start", json=go(cid), headers=H).status_code == 200
    path = "/api/site/articles-contribution"
    for params in ({"period": "28"}, {"period": "90"}, {"period": "start"},
                   {"period": "custom", "from": "2026-11-01", "to": "2026-11-10"}):
        assert admin.get(path, params=params).status_code == 200
    assert admin.get(path, params={"period": "bad"}).status_code == 422
    # Несуществующие пути и методы отвергает маршрутизатор до входа в зависимость current.
    assert admin.get(path + "/other").status_code == 404
    assert admin.post(path, headers=H).status_code == 405
    visits = "/api/site/article-visits"
    for window in ("28", "90"):
        response = admin.get(visits, params={"period": window})
        assert response.status_code == 200 and response.json()["period"] == window
        assert "google" not in response.text.lower()
    assert admin.get(visits, params={"period": "bad"}).status_code == 422


def test_support_exact_route_policy():
    from types import SimpleNamespace

    import pytest
    from fastapi import HTTPException

    from echo_api import support

    for path in ("/api/site/articles-contribution", "/api/site/article-visits"):
        for suffix, method, reason in (("/other", "GET", "support_forbidden"), ("", "POST", "support_read_only")):
            req = SimpleNamespace(method=method, url=SimpleNamespace(path=path + suffix))
            with pytest.raises(HTTPException) as exc:
                support.restrict(None, req, None, None)
            assert exc.value.status_code == 403 and exc.value.detail == reason
