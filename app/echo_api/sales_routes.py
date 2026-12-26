"""Доска и история переговоров. При выключенной функции существующий список работает по-прежнему."""
import uuid
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from sqlalchemy.orm import Session

from echo_api import audit_service, sales
from echo_api.admin_leads_routes import _id, fail, reply, require_leads
from echo_api.admin_routes import Admin, require_admin
from echo_api.admin_sales_audit_routes import fail as audit_fail
from echo_api.audit_leads import LeadError
from echo_api.audit_service import AuditError
from echo_api.database import get_db

router = APIRouter(prefix="/api/admin/sales", dependencies=[Depends(require_admin)])


class Revision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_lead_at: StrictStr = Field(min_length=1, max_length=64)
    revision: StrictStr | None = Field(max_length=22)


class Plan(Revision):
    kind: Literal["plan"]
    owner_id: uuid.UUID
    next_on: date | None
    step: StrictStr | None = Field(max_length=1000)  # обязателен: пропуск молча стер бы записанный шаг


class Contact(Revision):
    kind: Literal["contact"]
    owner_id: uuid.UUID
    next_on: date | None
    step: StrictStr | None = Field(max_length=1000)  # обязателен: пропуск молча стер бы записанный шаг
    result: Literal["no_answer", "callback", "interested", "report_sent", "declined"]
    reason: Literal["budget", "timing", "no_need", "other_supplier", "not_given"] | None = None


class Link(Revision):
    kind: Literal["link"]
    project_id: uuid.UUID


class Unlink(Revision):
    kind: Literal["unlink"]


class Reopen(Revision):
    kind: Literal["reopen"]


class LeadRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_lead_at: StrictStr = Field(min_length=1, max_length=64)


class NoteText(LeadRef):
    text: StrictStr = Field(max_length=8000)


class LeadIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    site: StrictStr = Field(max_length=300)
    contact_kind: Literal["phone", "telegram"]
    contact: StrictStr = Field(max_length=64)
    source: Literal["call", "telegram", "referral", "event", "other"]
    # сотрудник подтверждает основание: человек обратился сам и ждет ответа. Без этого контакт не записываем
    asked: Literal[True]


@router.get("")
def sales_index(
    status: str | None = Query(None, max_length=12),
    before: str | None = Query(None, max_length=80),
    owner: str | None = Query(None, max_length=36),
    due: str | None = Query(None, max_length=12),
    result: str | None = Query(None, max_length=20),
    kind: str | None = Query(None, max_length=10),
    q: str | None = Query(None, max_length=100),
    admin: Admin = Depends(require_leads),
    db: Session = Depends(get_db),
):
    try:
        return reply(sales.index(db, admin.user, status, before, owner, due, result, kind=kind, q=q))
    except LeadError as exc:
        return fail(exc)


@router.post("")
def sale_add(body: LeadIn, admin: Admin = Depends(require_leads), db: Session = Depends(get_db),
             prober=Depends(audit_service.get_prober), runner=Depends(audit_service.get_runner)):
    """Внести заявку вручную."""
    try:
        return reply(sales.add(db, admin.user, body.site, body.contact_kind, body.contact, body.source, prober, runner),
                     201)
    except LeadError as exc:
        return fail(exc)
    except AuditError as exc:
        return audit_fail(exc)


@router.get("/{report_id}")
def sale_detail(report_id: str, admin: Admin = Depends(require_leads), db: Session = Depends(get_db)):
    try:
        return reply(sales.detail(db, admin.user, _id(report_id)))
    except LeadError as exc:
        return fail(exc)


@router.post("/{report_id}")
def sale_record(
    report_id: str,
    body: Annotated[Plan | Contact | Link | Unlink | Reopen, Body(discriminator="kind")],
    admin: Admin = Depends(require_leads),
    db: Session = Depends(get_db),
):
    try:
        return reply(sales.record(db, admin.user, _id(report_id), body.model_dump()))
    except LeadError as exc:
        return fail(exc)


@router.post("/{report_id}/recheck")
def sale_recheck(report_id: str, body: LeadRef, admin: Admin = Depends(require_leads), db: Session = Depends(get_db),
                 prober=Depends(audit_service.get_prober), runner=Depends(audit_service.get_runner)):
    """Повторить проверку сайта внесенной вручную заявки."""
    try:
        return reply(sales.recheck(db, admin.user, _id(report_id), body.expected_lead_at, prober, runner), 202)
    except LeadError as exc:
        return fail(exc)
    except AuditError as exc:
        return audit_fail(exc)


@router.post("/{report_id}/notes")
def sale_note_add(report_id: str, body: NoteText, admin: Admin = Depends(require_leads),
                  db: Session = Depends(get_db)):
    return _note(db, admin, report_id, body, body.text)


@router.put("/{report_id}/notes/{note_id}")
def sale_note_edit(report_id: str, note_id: str, body: NoteText, admin: Admin = Depends(require_leads),
                   db: Session = Depends(get_db)):
    return _note(db, admin, report_id, body, body.text, note_id)


@router.post("/{report_id}/notes/{note_id}/delete")
def sale_note_delete(report_id: str, note_id: str, body: LeadRef, admin: Admin = Depends(require_leads),
                     db: Session = Depends(get_db)):
    return _note(db, admin, report_id, body, None, note_id)


def _note(db: Session, admin: Admin, report_id: str, body: LeadRef, text: str | None, note_id: str | None = None):
    try:
        return reply(sales.note(db, admin.user, _id(report_id), body.expected_lead_at, text,
                                _id(note_id) if note_id is not None else None))
    except LeadError as exc:
        return fail(exc)
