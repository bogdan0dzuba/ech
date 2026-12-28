"""Действия сотрудника по заявке с разрешенным сроком хранения."""
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN
from sqlalchemy import select
from test_admin_ai_keys import staff_user
from test_audit_leads import boss as boss
from test_audit_leads import make_lead
from test_client_payments import petr as petr
from test_domain_move import contract, decide, prepare
from test_domain_move import source as source

from echo_api.main import app
from echo_api.models import AuditReport, Client, now
from echo_api.sales import MSK, SalesEvent

URL = "/api/admin/sales"
H = {"Origin": ORIGIN}


@pytest.fixture(autouse=True)
def workspace(monkeypatch):
    monkeypatch.setenv("ECHO_SALES_WORKSPACE", "on")


def phone(db, **kw):
    return make_lead(db, "shop.example", "phone", "+79990000000", status="in_work", **kw)


def company(db):
    client = Client(name="Проект", slug="project-" + uuid.uuid4().hex[:8])
    db.add(client)
    db.commit()
    return client.id


def test_claimed_report_never_links_to_other_project(boss, db):
    cid, other = company(db), company(db)
    rid = phone(db, client=cid)
    url = f"{URL}/{rid}"
    detail = boss.get(url).json()
    stamp = detail["lead_at"]
    choices = detail["projects"]
    assert [c["id"] for c in choices] == [str(cid)]
    body = {"kind": "link", "expected_lead_at": stamp, "revision": None, "project_id": str(other)}
    assert boss.post(url, headers=H, json=body).status_code == 409
    assert not db.scalar(select(SalesEvent.id))
    body["project_id"] = str(cid)
    reply = boss.post(url, headers=H, json=body)
    assert reply.status_code == 200 and reply.json()["project_id"] == str(cid)
    assert boss.post(url, headers=H, json=body).status_code == 409
    revision = reply.json()["events"][0]["revision"]
    unlink = {"kind": "unlink", "revision": revision, "expected_lead_at": stamp}
    remove = boss.post(url, headers=H, json=unlink)
    assert remove.json()["project_id"] is None
    assert db.get(AuditReport, rid).client_id == cid


def test_empty_staff_projects_are_not_offered(boss, petr, db):
    """Issue #1778, п. 7: собственный пустой проект сотрудника не клиент. Клиент с пустым проектом остается."""
    client = company(db)
    rid = phone(db)
    mine, his = (c.get("/api/me").json()["client"]["id"] for c in (boss, petr))
    url = f"{URL}/{rid}"
    assert {p["id"] for p in boss.get(url).json()["projects"]} == {str(client), his}
    # связь, сделанную раньше, экран не теряет
    db.add(SalesEvent(report_id=rid, kind="link", client_id=uuid.UUID(mine)))
    db.commit()
    detail = boss.get(url).json()
    assert detail["project_id"] == mine and mine in {p["id"] for p in detail["projects"]}


def test_sales_excludes_unissued_targets_until_activation(boss, db, source):
    rid = phone(db)
    uri = f"{URL}/{rid}"
    stamp = boss.get(uri).json()["lead_at"]

    def choices():
        return {p["id"] for p in boss.get(uri).json()["projects"]}

    def link(card):
        return boss.post(uri, headers=H, json={"kind": "link", "expected_lead_at": stamp,
                                              "revision": None, "project_id": card["id"]})

    cancelled = prepare(boss, source)
    assert decide(boss, source, cancelled, "cancel").status_code == 200
    pending = prepare(boss, source)
    contract(db, boss, uuid.UUID(pending["id"]))
    options = choices()
    assert str(source) in options
    for card in (cancelled, pending):
        assert card["id"] not in options
        denied = link(card)
        assert (denied.status_code, denied.json()) == (409, {"error": "project_unavailable"})
    assert not db.scalar(select(SalesEvent.id).where(SalesEvent.report_id == rid))

    assert decide(boss, source, pending).status_code == 200
    assert pending["id"] in choices() and cancelled["id"] not in choices()
    linked = link(pending)
    assert linked.status_code == 200 and linked.json()["project_id"] == pending["id"]


def test_concurrent_link_does_not_block_project_activation(boss, db, source):
    rid = phone(db)
    uri = f"{URL}/{rid}"
    target = prepare(boss, source)
    contract(db, boss, uuid.UUID(target["id"]))
    body = {"kind": "link", "expected_lead_at": boss.get(uri).json()["lead_at"],
            "revision": None, "project_id": target["id"]}
    cookies = dict(boss.cookies)
    barrier = Barrier(2)

    def send(action):
        sender = TestClient(app, follow_redirects=False)
        sender.cookies.update(cookies)
        barrier.wait(timeout=10)
        if action == "issue":
            return decide(sender, source, target)
        return sender.post(uri, headers=H, json=body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        issued, linked = pool.map(send, ("issue", "link"))
    assert issued.status_code == 200, issued.text
    if linked.status_code == 409:
        assert linked.json() == {"error": "project_unavailable"}
        assert not db.scalar(select(SalesEvent.id).where(SalesEvent.report_id == rid))
        linked = boss.post(uri, headers=H, json=body)
    assert linked.status_code == 200 and linked.json()["project_id"] == target["id"]


def test_no_client_access_sales_scope_and_conflict(boss, db, gw):
    cid = company(db)
    rid = phone(db)
    phone(db, days=366)
    url = f"{URL}/{rid}"
    staff = staff_user(gw, db, sections=("leads",))
    initial = staff.get(URL)
    assert initial.status_code == 200 and "no-store" in initial.headers["cache-control"]
    index = initial.json()
    assert index["page"]["counts"]["total"] == 1
    assert "+79990000000" not in initial.text
    assert "projects" not in staff.get(url).json()
    stamp = index["page"]["items"][0]["lead_at"]
    body = {"kind": "link", "project_id": str(cid), "revision": None, "expected_lead_at": stamp}
    assert staff.post(url, headers=H, json=body).status_code == 403
    target = now().astimezone(MSK).date() + timedelta(days=1)
    contact = {"kind": "contact", "revision": None, "owner_id": index["me"], "result": "callback",
               "next_on": None, "step": None, "expected_lead_at": stamp}
    assert staff.post(url, headers=H, json=contact).status_code == 422
    contact["next_on"] = target.isoformat()
    result = staff.post(url, headers=H, json=contact)
    assert result.status_code == 200, result.text
    assert staff.post(url, headers=H, json=contact).status_code == 409
    assert staff.get(URL, params={"due": "today"}).json()["page"]["counts"]["total"] == 0
    filtered = staff.get(URL, params={"owner": index["me"], "due": "later", "result": "callback"})
    assert filtered.json()["page"]["counts"]["in_work"] == 1
    refusal = dict(contact, revision=result.json()["events"][0]["revision"], result="declined", next_on=None)
    assert staff.post(url, headers=H, json=refusal).status_code == 422
    refusal["reason"] = "budget"
    done = staff.post(url, headers=H, json=refusal)
    assert done.json()["status"] == "done"
    assert len(done.json()["events"]) == 2


def test_replaced_lead_cannot_receive_another_link_or_plan_even_with_empty_history(boss, db):
    cid = company(db)
    rid = phone(db, client=cid, days=1)
    url = f"{URL}/{rid}"
    detail = boss.get(url).json()
    assert detail["events"] == []
    db.get(AuditReport, rid).lead_at = now()
    db.commit()
    assert boss.get(url).json()["events"] == []
    for action in ({"kind": "link", "project_id": str(cid)},
                   {"kind": "plan", "owner_id": boss.get(URL).json()["me"], "next_on": None, "step": None}):
        body = {**action, "revision": None, "expected_lead_at": detail["lead_at"]}
        reply = boss.post(url, headers=H, json=body)
        assert reply.status_code == 409 and reply.json() == {"error": "lead_changed"}
    assert not db.scalar(select(SalesEvent.id))


def test_off_expired_and_revoked(boss, db, monkeypatch):
    assert boss.get(f"{URL}/{phone(db, days=366)}").status_code == 404
    rid = phone(db)
    db.add(SalesEvent(report_id=rid, kind="start"))
    db.commit()
    report = db.get(AuditReport, rid)
    report.lead_at = report.consent_version = report.contact_kind = report.contact_enc = report.lead_status = None
    db.commit()
    assert not db.scalar(select(SalesEvent.id))
    assert boss.get(f"{URL}/{rid}").status_code == 404
    monkeypatch.delenv("ECHO_SALES_WORKSPACE")
    assert boss.get(URL).json() == {"enabled": False}
    assert boss.get(f"{URL}/{phone(db)}").status_code == 404
