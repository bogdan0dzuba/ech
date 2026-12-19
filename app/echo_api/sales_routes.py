"""Доска и история переговоров. При выключенной функции существующий список работает по-прежнему."""
import uuid
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from sqlalchemy.orm import Session

from echo_api import sales
from echo_api.admin_leads_routes import _id, fail, reply, require_leads
from echo_api.admin_routes import Admin, require_admin
from echo_api.audit_leads import LeadError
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


class Contact(Revision):
    kind: Literal["contact"]
    owner_id: uuid.UUID
    next_on: date | None
    result: Literal["no_answer", "callback", "interested", "report_sent", "declined"]
    reason: Literal["budget", "timing", "no_need", "other_supplier", "not_given"] | None = None


class Link(Revision):
    kind: Literal["link"]
    project_id: uuid.UUID


class Unlink(Revision):
    kind: Literal["unlink"]


@router.get("")
def sales_index(
    status: str | None = Query(None, max_length=12),
    before: str | None = Query(None, max_length=80),
    owner: str | None = Query(None, max_length=36),
    due: str | None = Query(None, max_length=12),
    result: str | None = Query(None, max_length=20),
    admin: Admin = Depends(require_leads),
    db: Session = Depends(get_db),
):
    try:
        return reply(sales.index(db, admin.user, status, before, owner, due, result))
    except LeadError as exc:
        return fail(exc)


@router.get("/{report_id}")
def sale_detail(report_id: str, admin: Admin = Depends(require_leads), db: Session = Depends(get_db)):
    try:
        return reply(sales.detail(db, admin.user, _id(report_id)))
    except LeadError as exc:
        return fail(exc)


@router.post("/{report_id}")
def sale_record(
    report_id: str,
    body: Annotated[Plan | Contact | Link | Unlink, Body(discriminator="kind")],
    admin: Admin = Depends(require_leads),
    db: Session = Depends(get_db),
):
    try:
        return reply(sales.record(db, admin.user, _id(report_id), body.model_dump()))
    except LeadError as exc:
        return fail(exc)
