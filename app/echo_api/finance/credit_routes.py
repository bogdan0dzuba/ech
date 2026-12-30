"""Воронка заявок и подтверждение источника первой оплаты сотрудником с тремя правами."""
import uuid
from collections import defaultdict
from datetime import datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, StrictStr
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from echo_api import access, sales
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.finance.credit_model import LeadCredit
from echo_api.finance.models import ClientPayment
from echo_api.finance.payment_routes import require_finance_fresh
from echo_api.models import AuditReport, Client, now

router = APIRouter(prefix="/api/admin/finance", dependencies=[
    Depends(require_admin), Depends(require_section("finance")), Depends(require_section("leads")),
    Depends(require_section("clients")),
])
MSK = ZoneInfo("Europe/Moscow")


class Assignment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    payment_id: uuid.UUID
    report_id: uuid.UUID
    expected_link: StrictStr
    expected_version: StrictStr | None
    reason: Literal["confirmed", "correction", "same_day", "withdrawn"]


def _first(on):
    # Дата получения и время записи различаются. При равной дате порядок детерминирован.
    return (select(ClientPayment).where(ClientPayment.voided_at.is_(None), ClientPayment.paid_on <= on)
            .order_by(ClientPayment.paid_on, ClientPayment.created_at, ClientPayment.id))


def _eligible(report, payment):
    # Более ранняя реальная дата платежа исключает заявку даже при вводе задним числом.
    return report.lead_at.astimezone(MSK).date() <= payment.paid_on and report.lead_at <= payment.created_at


@router.get("/lead-credit")
def overview(response: Response, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    if not sales.enabled():
        return {"enabled": False, "items": [], "total": 0, "linked": 0, "credited": 0}
    today = now().astimezone(MSK).date()
    # Когорта заявок за 28 календарных дней по Москве, без чтения контактов и содержимого диагностики.
    since = today - timedelta(days=27)
    rows = db.execute(select(AuditReport.id, AuditReport.host, AuditReport.lead_at,
                             AuditReport.client_id.label("claimed"),
                             sales.SalesEvent.client_id, sales.SalesEvent.linked_at)
                      .select_from(AuditReport).outerjoin(sales.SalesEvent, sales.SalesEvent.id == sales._latest_id())
                      .where(*sales._active(), AuditReport.lead_at >= datetime.combine(since, time.min, tzinfo=MSK),
                             AuditReport.lead_at <= now(), AuditReport.contact_kind == "phone",
                             AuditReport.is_test.is_(False))
                      .order_by(AuditReport.lead_at, AuditReport.id)).all()
    grouped = defaultdict(list)
    for row in rows:
        if row.client_id and row.linked_at and row.claimed in (None, row.client_id):
            grouped[row.client_id].append(row)
    items = []
    linked = 0
    clients = list(db.execute(select(Client.id, Client.name).where(
        Client.id.in_(list(grouped)), Client.id.in_(sales._projects()), Client.internal.is_(False))
        .order_by(Client.name, Client.id)))
    payments = {}
    for payment in db.scalars(_first(today).where(ClientPayment.client_id.in_([cid for cid, _ in clients]))):
        payments.setdefault(payment.client_id, payment)
    history = defaultdict(list)
    for event in db.scalars(select(LeadCredit).where(
            LeadCredit.payment_id.in_([p.id for p in payments.values()])).order_by(LeadCredit.id.desc())):
        history[event.payment_id].append(event)
    for cid, name in clients:
        linked += len(grouped[cid])
        pay = payments.get(cid)
        if not pay:
            continue
        eligible = {r.id: r for r in grouped[cid] if _eligible(r, pay)}
        if not eligible:
            continue
        records = history[pay.id]
        choices = [e for e in records if e.report_id in eligible and e.linked_at == eligible[e.report_id].linked_at]
        selected = next((str(e.report_id) for e in choices if e.active), None)
        candidates = [{"report_id": str(r.id), "host": r.host, "lead_at": r.lead_at.isoformat(),
                       "link_version": r.linked_at.isoformat(),
                       "same_day": r.lead_at.astimezone(MSK).date() == pay.paid_on} for r in eligible.values()]
        items.append({"client_id": str(cid), "name": name, "payment_id": str(pay.id),
                      "paid_on": pay.paid_on.isoformat(), "selected": selected,
                      "version": str(records[0].id) if records else None,
                      "candidates": candidates, "history": [
                          {"report_id": str(e.report_id), "reason": e.reason, "recorded_at": e.created_at.isoformat()}
                          for e in choices]})
    return {"enabled": True, "total": len(rows), "linked": linked, "items": items,
            "credited": sum(i["selected"] is not None for i in items)}


@router.post("/lead-credit", status_code=201)
def assign(body: Assignment, response: Response, admin: Admin = Depends(require_finance_fresh),
           db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    if not sales.enabled():
        raise HTTPException(404, "not_found")
    report = db.scalar(select(AuditReport).where(
        AuditReport.id == body.report_id, AuditReport.contact_kind == "phone", AuditReport.is_test.is_(False),
        *sales._active()).with_for_update())
    if not report:
        raise HTTPException(404, "not_found")
    event = db.scalar(select(sales.SalesEvent).where(sales.SalesEvent.report_id == report.id)
                      .order_by(sales.SalesEvent.id.desc()).limit(1))
    cid = event.client_id if event else None
    if not cid or not event.linked_at or event.linked_at.isoformat() != body.expected_link:
        raise HTTPException(409, "stale_credit")
    if (report.client_id and report.client_id != cid) or not sales.lock_project(db, cid, external_only=True):
        raise HTTPException(409, "unlinked")
    today = now().astimezone(MSK).date()
    payment = db.scalar(_first(today).where(ClientPayment.client_id == cid).limit(1).with_for_update())
    if (not payment or payment.id != body.payment_id or not _eligible(report, payment)
            or report.lead_at.astimezone(MSK).date() < today - timedelta(days=27)):
        raise HTTPException(409, "ineligible")
    records = list(db.scalars(select(LeadCredit).where(LeadCredit.payment_id == payment.id)
                              .order_by(LeadCredit.id.desc()).with_for_update()))
    if body.expected_version != (str(records[0].id) if records else None):
        raise HTTPException(409, "stale_credit")
    active = next((e for e in records if e.active), None)
    same = active and active.report_id == report.id and active.linked_at == event.linked_at
    if body.reason == "withdrawn":
        if not same:
            raise HTTPException(409, "stale_credit")
    elif same:
        return {"id": str(active.id)}
    elif report.lead_at.astimezone(MSK).date() == payment.paid_on:
        if body.reason != "same_day":
            raise HTTPException(409, "confirm_order")
    elif body.reason not in ("correction", "confirmed"):
        raise HTTPException(409, "stale_credit")
    db.execute(update(LeadCredit).where(LeadCredit.payment_id == payment.id, LeadCredit.active).values(active=False))
    reason = "correction" if active and body.reason == "confirmed" else body.reason
    choice = LeadCredit(client_id=cid, payment_id=payment.id, report_id=report.id, linked_at=event.linked_at,
                        actor_id=admin.user.id, active=body.reason != "withdrawn", reason=reason)
    db.add(choice)
    db.flush()
    access.audit(db, admin.user, "sales.credit", choice.id, reason=reason, client_id=str(cid))
    result = {"id": str(choice.id)}
    db.commit()
    return result
