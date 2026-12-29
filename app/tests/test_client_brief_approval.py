"""Утверждение сохраненной анкеты владельцем проекта."""
import uuid

from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select

from echo_api import brief, client_progress, generation_input, strategy_steps
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AuditLog, Brief, Client, CompanyProfileDraft, Membership, now

H = {"Origin": ORIGIN}
FULL = {"company": "ВентПром", "services": "Монтаж вентиляции", "regions": "Челябинск"}
PATH = "/api/brief/public"


def save(web, data):
    r = web.put("/api/brief", json={"data": data}, headers=H)
    assert r.status_code == 200, r.text


def approve(web, sha, **kwargs):
    return web.post(PATH + "/approve", json={"sha": sha}, headers={**H, **kwargs})


def test_owner_approves_saved_version_and_journals(web, db, gw):
    sign_in(web)
    save(web, {**FULL, "contact_email": "private@example.org"})
    state = web.get(PATH).json()
    r = approve(web, state["full_sha"])
    assert r.status_code == 200 and r.json()["approved"] and r.json()["approved_at"]
    assert r.json() == web.get(PATH).json()
    cid = web.get("/api/me").json()["client"]["id"]
    db.expire_all()
    row = db.get(Brief, cid)
    event = db.scalar(select(AuditLog).where(AuditLog.client_id == cid, AuditLog.action == "brief.approve"))
    assert row.approved_by == event.actor_user_id and row.approved_at and event.created_at
    assert event.actor_role == "client" and event.detail == {"sha": state["full_sha"]}


def test_stale_incomplete_pii_and_short_hash_rejected(web, db, gw):
    sign_in(web)
    assert approve(web, "0" * 64).status_code == 404
    save(web, {"company": "ВентПром"})
    state = web.get(PATH).json()
    assert approve(web, state["full_sha"]).json() == {"error": "incomplete"}
    save(web, {**FULL, "experience": "перевод на карту 4276 1234 5678 9014"})
    state = web.get(PATH).json()
    assert approve(web, state["full_sha"]).json() == {"error": "pii_found"}
    save(web, {"experience": "Работаем с 2010 года"})
    state = web.get(PATH).json()
    assert approve(web, state["sha"]).json() == {"error": "stale"}
    save(web, {"experience": "Работаем с 2011 года"})
    assert approve(web, state["full_sha"]).json() == {"error": "stale"}
    assert not web.get(PATH).json()["approved"]
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == "brief.approve")) is None


def test_membership_and_project_isolation(web, db, gw):
    sign_in(web)
    save(web, FULL)
    cid = web.get("/api/me").json()["client"]["id"]
    sha = web.get(PATH).json()["full_sha"]
    gw.info = y.YandexUser("2002", "petr", "Петр")
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    other_id = other.get("/api/me").json()["client"]["id"]
    assert approve(other, sha, **{"X-Echo-Project": cid}).status_code == 404
    assert approve(other, sha).status_code == 404  # своей анкеты нет
    uid = db.scalar(select(Membership.user_id).where(Membership.client_id == uuid.UUID(other_id)))
    db.add(Membership(user_id=uid, client_id=uuid.UUID(cid), role="member"))
    db.commit()
    r = approve(other, sha, **{"X-Echo-Project": cid})
    assert r.status_code == 403
    assert not web.get(PATH).json()["approved"]


def test_draft_hash_cannot_approve_unsaved_text(web, db, gw):
    sign_in(web)
    save(web, FULL)
    cid = web.get("/api/me").json()["client"]["id"]
    db.add(CompanyProfileDraft(client_id=uuid.UUID(cid), host="example.org",
                               data={"fields": {"company": [{"text": "Другой текст"}]}}))
    db.commit()
    draft_sha = brief.public_full_sha(brief.public_text({**FULL, "company": "Другой текст"}))
    assert approve(web, draft_sha).json() == {"error": "stale"}
    assert not web.get(PATH).json()["approved"]


def test_site_off_blocks_approval(web, db, gw):
    sign_in(web)
    save(web, FULL)
    cid = web.get("/api/me").json()["client"]["id"]
    db.get(Client, uuid.UUID(cid)).site_off_at = now()
    db.commit()
    state = web.get(PATH).json()
    assert approve(web, state["full_sha"]).json() == {"error": "service_hold"}
    assert not web.get(PATH).json()["approved"]


def test_support_cannot_approve(web, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    gw.info = y.YandexUser("4004", "petr", "Петр")
    owner = TestClient(app, follow_redirects=False)
    sign_in(owner, "code-3")
    save(owner, FULL)
    cid = owner.get("/api/me").json()["client"]["id"]
    sha = owner.get(PATH).json()["full_sha"]
    assert web.post("/api/support/start", json={"client_id": cid, "reason": "Проверка"}, headers=H).status_code == 200
    r = approve(web, sha)
    assert (r.status_code, r.json()) == (403, {"error": "support_read_only"})
    assert not owner.get(PATH).json()["approved"]


def test_pending_approval_points_to_project_owner(web, db, gw):
    sign_in(web)
    save(web, FULL)
    cid = uuid.UUID(web.get("/api/me").json()["client"]["id"])
    step = strategy_steps._brief(db, cid)
    assert (step["code"], step["who"], step["action"]) == ("not_approved", "client", None)
    assert "О компании" in step["text"] and "одобрить и команда" in step["text"]
    progress = client_progress._company(step)
    assert progress["who"] == "client" and progress["text"] == step["text"]
    assert "О компании" in generation_input.MESSAGES["not_approved_brief"]
    assert approve(web, web.get(PATH).json()["full_sha"]).status_code == 200
    db.expire_all()
    assert strategy_steps._brief(db, cid)["done"]
