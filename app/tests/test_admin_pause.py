"""Пауза публикаций клиента из админки (Issue #242): права, журнал, снятие, взаимодействие с кабинетом клиента."""
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text

from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AppUser, AuditLog, PlatformAuditLog

H = {"Origin": ORIGIN}


def two(web, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    return web, petr, petr.get("/api/me").json()["client"]["id"]


def url(cid, action):
    return f"/api/admin/clients/{cid}/publishing/{action}"


def test_admin_pause_blocks_client_resume_and_admin_resumes(web, db, gw, monkeypatch):
    admin, petr, cid = two(web, gw, monkeypatch)
    r = admin.post(url(cid, "pause"), json={"reason": "  Проверка   оплаты "}, headers=H)
    assert r.status_code == 200
    paused = r.json()["publishing_paused"]
    assert paused["reason"] == "Проверка оплаты" and paused["by"] == "admin"
    assert petr.get("/api/publishing").json()["paused"]["by"] == "admin"
    assert petr.post("/api/publishing/resume", headers=H).json() == {"error": "paused_by_admin"}
    assert admin.post(url(cid, "pause"), json={"reason": "еще"}, headers=H).json() == {"error": "already_paused"}
    listed = [i for i in admin.get("/api/admin/clients").json()["items"] if i["id"] == cid][0]
    assert listed["publishing_paused"]["by"] == "admin"
    assert admin.post(url(cid, "resume"), headers=H).json() == {"publishing_paused": None}
    assert admin.post(url(cid, "resume"), headers=H).json() == {"error": "not_paused"}
    assert petr.get("/api/publishing").json()["paused"] is None
    db.expire_all()
    assert db.scalars(select(AuditLog.action).where(AuditLog.client_id == cid).order_by(AuditLog.id)).all() == [
        "support.view", "publishing_paused", "publishing_resumed"]  # первым след сотрудника (Issue #629)
    plat = db.execute(select(PlatformAuditLog.action, PlatformAuditLog.detail)
                      .where(PlatformAuditLog.action.like("client.%")).order_by(PlatformAuditLog.id)).all()
    assert [a for a, _ in plat] == ["client.pause", "client.resume"] and "Проверка" not in str(plat)


def test_admin_resumes_clients_own_pause(web, db, gw, monkeypatch):
    admin, petr, cid = two(web, gw, monkeypatch)
    petr.post("/api/publishing/pause", json={"reason": "ремонт"}, headers=H)
    assert admin.post(url(cid, "resume"), headers=H).json() == {"publishing_paused": None}


def test_validation_and_unknown_client(web, db, gw, monkeypatch):
    admin, petr, cid = two(web, gw, monkeypatch)
    raw = {"Content-Type": "application/json", **H}
    long = ('{"reason":"%s"}' % ("я" * 501)).encode()
    for body, code in ((b'{"reason":"  "}', "reason_required"), (long, "reason_too_long"),
                       (b'{"reason":"a\\u0000b"}', "invalid_reason"), (b'{"reason":"\\ud800"}', "invalid_reason")):
        r = admin.post(url(cid, "pause"), content=body, headers=raw)
        assert (r.status_code, r.json()) == (400, {"error": code})
    zero = "00000000-0000-0000-0000-000000000000"
    assert admin.post(url(zero, "pause"), json={"reason": "x"}, headers=H).status_code == 404
    assert admin.post(url("bad", "resume"), headers=H).status_code == 404
    assert petr.get("/api/publishing").json()["paused"] is None


def test_roles_and_closed_section(web, db, gw, monkeypatch):
    admin, petr, cid = two(web, gw, monkeypatch)
    assert petr.post(url(cid, "pause"), json={"reason": "x"}, headers=H).json() == {"error": "admin_only"}
    assert TestClient(app).post(url(cid, "pause"), json={"reason": "x"}, headers=H).status_code == 401
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    olga = TestClient(app, follow_redirects=False)
    sign_in(olga, "code-2")
    admin.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    sign_in(olga)  # выдача роли закрыла прежний сеанс
    ok = olga.post(url(cid, "pause"), json={"reason": "x"}, headers=H)
    assert ok.status_code == 200  # «Клиенты» открыт по умолчанию
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "olga"))
    admin.put(f"/api/admin/admins/{uid}/sections", json={"sections": []}, headers=H)
    assert olga.post(url(cid, "resume"), headers=H).json() == {"error": "section_closed"}


def test_other_owner_gets_honest_error(web, db, gw, monkeypatch):
    admin, petr, cid = two(web, gw, monkeypatch)
    petr.post("/api/publishing/pause", json={"reason": "ремонт"}, headers=H)
    # поставил другой владелец
    db.execute(text("UPDATE client SET publishing_paused_by = NULL WHERE id = :c"), {"c": cid})
    db.commit()
    assert petr.post("/api/publishing/resume", headers=H).json() == {"error": "paused_by_other"}
