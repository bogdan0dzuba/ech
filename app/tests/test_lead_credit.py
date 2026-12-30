"""Один платеж, две заявки одного сайта. Ни счета, ни денежных операций вне тестовой базы."""
import uuid
from datetime import timedelta

import pytest
from helpers import ORIGIN
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from test_admin_ai_keys import staff_user
from test_audit_leads import boss, make_lead  # noqa: F401
from test_client_delete import run_apply, world  # noqa: F401
from test_person_locks import meet

from echo_api import access, audit_service
from echo_api.finance.credit_model import LeadCredit
from echo_api.finance.credit_routes import MSK
from echo_api.finance.models import ClientPayment
from echo_api.models import AuditReport, Client, now
from echo_api.proposals import AuditProposal
from echo_api.sales import SalesEvent

URL = "/api/admin/finance/lead-credit"
H = {"Origin": ORIGIN}


@pytest.fixture(autouse=True)
def workspace(monkeypatch):
    monkeypatch.setenv("ECHO_SALES_WORKSPACE", "on")


def payment(db, cid, days=0):
    day = now().astimezone(MSK).date() - timedelta(days=days)
    p = ClientPayment(client_id=cid, paid_on=day, period_from=day, period_to=day, amount_minor=12345)
    db.add(p)
    db.commit()
    return p


def customer(db):
    client = Client(name="Проект", slug="project-" + uuid.uuid4().hex[:8])
    db.add(client)
    db.commit()
    return client.id


def link(db, cid, days=1):
    report = make_lead(db, "site.example", "phone", "+79990000000", days=days, status="in_work")
    stamp = now()
    db.add(SalesEvent(report_id=report, client_id=cid, kind="link", linked_at=stamp))
    db.commit()
    return report


def assign(web, p, rid, version=None, reason="confirmed", expected=None):
    if expected is None:
        expected = next((r["link_version"] for i in web.get(URL).json()["items"]
                         for r in i["candidates"] if r["report_id"] == str(rid)), "unavailable")
    return web.post(URL, headers=H, json={"payment_id": str(p.id), "report_id": str(rid),
                                         "expected_version": version, "reason": reason,
                                         "expected_link": expected})


def test_authorization_and_switch(boss, db, gw, monkeypatch):  # noqa: F811
    for i, key in enumerate(("leads", "clients", "finance")):
        staff = staff_user(gw, db, uid=str(5000 + i), login="maria" + str(i),
                           sections=tuple(s for s in ("leads", "clients", "finance") if s != key))
        assert staff.get(URL).status_code == 403
    monkeypatch.delenv("ECHO_SALES_WORKSPACE")
    assert boss.get(URL).json()["enabled"] is False


@pytest.mark.parametrize("cancelled", [False, True])
def test_unissued_project_cannot_receive_credit_even_with_old_link(boss, db, cancelled):  # noqa: F811
    cid = customer(db)
    rid = link(db, cid)
    p = payment(db, cid)
    stamp = boss.get(URL).json()["items"][0]["candidates"][0]["link_version"]
    access.audit(db, None, "domain_move.prepare", cid)
    if cancelled:
        access.audit(db, None, "domain_move.cancel", cid)
    db.commit()

    result = boss.get(URL).json()
    assert result["linked"] == 0 and result["items"] == []
    refused = assign(boss, p, rid, expected=stamp)
    assert refused.status_code == 409 and refused.json() == {"error": "unlinked"}
    assert not db.scalar(select(LeadCredit.id))


def test_one_confirmed_credit_correction_stale_and_void(boss, db):  # noqa: F811
    cid = customer(db)
    a, b = link(db, cid, 3), link(db, cid, 2)
    p = payment(db, cid)
    assert assign(boss, p, link(db, customer(db))).status_code == 409
    assert assign(boss, payment(db, cid), a).status_code == 409
    data = boss.get(URL).json()
    assert data["credited"] == 0 and len(data["items"]) == 1
    assert len(data["items"][0]["candidates"]) == 2
    assert "+7999" not in str(data) and "amount_minor" not in str(data)
    initial = assign(boss, p, a)
    assert initial.status_code == 201, initial.text
    assert assign(boss, p, b).status_code == 409
    correction = assign(boss, p, b, initial.json()["id"], "correction")
    assert correction.status_code == 201
    data = boss.get(URL).json()
    assert data["credited"] == 1 and data["items"][0]["selected"] == str(b)
    assert len(data["items"][0]["history"]) == 2
    assert assign(boss, p, b, correction.json()["id"], "withdrawn").status_code == 201
    assert boss.get(URL).json()["credited"] == 0
    p.voided_at, p.void_reason = now(), "Ошибка"
    db.commit()
    after = boss.get(URL).json()
    assert after["credited"] == 0 and after["items"][0]["payment_id"] != str(p.id)


def test_same_day_is_not_proof_and_revoke_forgets_source(boss, db):  # noqa: F811
    cid = customer(db)
    rid = link(db, cid, 0)
    p = payment(db, cid)
    assert assign(boss, p, rid).json() == {"error": "confirm_order"}
    assert assign(boss, p, rid, reason="same_day").status_code == 201
    old = boss.get(URL).json()["items"][0]
    db.add(SalesEvent(report_id=rid, kind="unlink"))
    db.commit()
    assert boss.get(URL).json()["credited"] == 0
    db.add(SalesEvent(report_id=rid, kind="link", client_id=cid, linked_at=now()))
    db.commit()
    assert boss.get(URL).json()["credited"] == 0
    stale = assign(boss, p, rid, old["version"], "same_day", expected=old["candidates"][0]["link_version"])
    assert stale.status_code == 409
    report = db.get(AuditReport, rid)
    report.lead_at = report.contact_kind = report.contact_enc = report.consent_version = report.lead_status = None
    db.commit()
    assert not db.scalar(select(LeadCredit.id))
    assert not db.scalar(select(SalesEvent.id))
    assert db.get(ClientPayment, p.id) is not None


def test_earlier_payment_never_converts_new_inquiry(boss, db):  # noqa: F811
    cid = customer(db)
    p = payment(db, cid, 8)
    rid = link(db, cid, 2)
    assert assign(boss, p, rid).status_code == 409
    assert not boss.get(URL).json()["items"]


def test_erasure_includes_unclaimed_report_and_preserves_neighbor(db, world):  # noqa: F811
    a, b = world["a"], world["b"]
    r1, r2 = link(db, a), link(db, b)
    for rid in (r1, r2):
        db.add(AuditProposal(audit_report_id=rid, version=1, content={}, source={}, author="Сотрудник"))
    db.execute(update(AuditReport).where(AuditReport.id.in_((r1, r2))).values(page="/oferta/", is_test=True))
    db.commit()
    result = run_apply(db, world)
    assert result["tables"]["sales_event"] == 1
    assert result["tables"]["audit_proposal"] == 1
    db.expire_all()
    assert db.get(AuditReport, r1).contact_enc is None and db.get(AuditReport, r2).contact_enc is not None
    left = [(row.page, row.is_test) for row in (db.get(AuditReport, r1), db.get(AuditReport, r2))]
    assert left == [(None, False), ("/oferta/", True)]
    assert list(db.scalars(select(AuditProposal.audit_report_id))) == [r2]
    assert list(db.scalars(select(SalesEvent.report_id))) == [r2]


def test_taking_the_report_and_crediting_the_lead_do_not_deadlock(boss, db):  # noqa: F811
    """Клиент забирает отчет в кабинет, а сотрудник в эту секунду засчитывает оплату этой же заявке (#1514)."""
    cid = customer(db)
    p, rid = payment(db, cid), link(db, cid)
    key = "k" * 43
    db.execute(update(AuditReport).where(AuditReport.id == rid).values(key_sha256=audit_service.key_hash(key)))
    db.commit()
    expected = next(r["link_version"] for i in boss.get(URL).json()["items"] for r in i["candidates"])

    def take():
        with Session(bind=db.get_bind()) as s:
            return audit_service.claim(s, key, cid)[1]

    taken, credit = meet(db, take, r"FROM audit_report WHERE audit_report.id = .*FOR UPDATE$",
                         lambda: assign(boss, p, rid, expected=expected))
    assert (taken, credit.status_code) == (True, 201), credit.text
