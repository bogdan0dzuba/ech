"""Заявки бесплатного аудита в админке (Issue #202): список, показ контакта, статус, удаление по отзыву, версия
согласия. Не путать с admin_audit_routes.py (журнал действий админки) и audit_routes.py (публичный аудит сайта).

Доступ: раздел «leads» (admin с открытым разделом и super_admin); включение и выключение сбора контактов только
super_admin. Контакт посетителя персональные данные: список отдает его
только замаскированным (@iv***), целиком контакт отдает отдельное действие, которое пишется в platform_audit_log
(без значения). Ответы не кэшируются. Все изменения пишутся в platform_audit_log (audit_leads).
"""
import uuid
from datetime import date

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, StrictStr
from sqlalchemy.orm import Session

from echo_api import access, audit_checks, audit_leads, audit_pdf, audit_publications, audit_service, lead_mail
from echo_api.admin_routes import Admin, fresh_until, require_admin, require_section, require_super, require_super_fresh
from echo_api.audit_leads import LeadError
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.route_tools import NO_STORE, reply

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])
require_leads = require_section("leads")
MAX_LIMIT = 100
pdf_limiter = audit_service.MemoryLimiter(*audit_service.LIMIT_PDF[0])


class LeadActionIn(BaseModel):
    expected_lead_at: StrictStr | None = None


class StatusIn(LeadActionIn):
    status: StrictStr | None = Field(default=None, max_length=12)


class EraseIn(LeadActionIn):
    reason: StrictStr = Field("revocation", max_length=16)
    received_on: date | None = None  # дата получения отзыва (по умолчанию сегодня): от нее считаются 10 рабочих дней


class EraseByContactIn(BaseModel):
    kind: StrictStr = Field(max_length=16)
    value: StrictStr = Field(max_length=254)
    received_on: date | None = None


class StopMailIn(BaseModel):
    email: StrictStr = Field(max_length=254)


class ConsentIn(BaseModel):
    version: StrictStr = Field(max_length=32)
    confirmed: list[StrictStr] = Field(max_length=16)


def fail(exc: LeadError) -> JSONResponse:
    return reply({"error": exc.code}, exc.status)


def _id(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise LeadError("not_found", 404) from None


@router.get("/audit-leads")
def leads_list(
    status: str | None = Query(None, max_length=12),
    before: str | None = Query(None, max_length=80, description="курсор next_before: вернуть более старые"),
    limit: int = Query(50, ge=1, le=MAX_LIMIT),
    admin: Admin = Depends(require_leads),
    db: Session = Depends(get_db),
):
    try:
        page = audit_leads.list_leads(db, status, before, limit)
    except LeadError as exc:
        return fail(exc)
    return reply({**page, "counts": audit_leads.counts(db), "retention_days": audit_leads.RETENTION_DAYS,
                  "revoke_working_days": audit_leads.REVOKE_WORKING_DAYS})


@router.post("/audit-leads/erase-by-contact")
def leads_erase_by_contact(body: EraseByContactIn, admin: Admin = Depends(require_leads),
                           db: Session = Depends(get_db)):
    try:
        return reply(audit_leads.erase_by_contact(db, admin.user, body.kind, body.value, body.received_on))
    except LeadError as exc:
        return fail(exc)


@router.post("/audit-leads/stop-mail")
def leads_stop_mail(body: StopMailIn, admin: Admin = Depends(require_leads), db: Session = Depends(get_db)):
    try:
        return reply(lead_mail.stop_by_staff(db, admin.user, body.email))
    except LeadError as exc:
        return fail(exc)


@router.post("/audit-leads/{report_id}/contact")
def lead_contact(report_id: str, body: LeadActionIn | None = None,
                 admin: Admin = Depends(require_leads), db: Session = Depends(get_db)):
    try:
        return reply(audit_leads.reveal(db, admin.user, _id(report_id),
                                       expected_lead_at=body.expected_lead_at if body else None))
    except LeadError as exc:
        return fail(exc)


@router.post("/audit-leads/{report_id}/pdf")
def lead_pdf(report_id: str, body: LeadActionIn | None = None,
             admin: Admin = Depends(require_leads), db: Session = Depends(get_db)):
    """Полный отчет по заявке с сайта или внесенной вручную. В работу ее берут до скачивания, чтобы посетитель
    уже не мог заменить контакт. Для PDF достаточно результатов публичной проверки сайта.
    """
    try:
        row = audit_leads.lead_for_action(db, _id(report_id), body.expected_lead_at if body else None)
        if not audit_leads.workable(row) or row.lead_status not in ("in_work", "done"):
            raise LeadError("pdf_unavailable", 409)
        if row.status != "done" or not row.result:
            raise LeadError("not_ready", 409)
    except LeadError as exc:
        return fail(exc)
    wait = pdf_limiter.allow(str(admin.user.id))
    if wait is not None:
        return JSONResponse({"error": "rate_limited"}, status_code=429, headers={**NO_STORE, "Retry-After": str(wait)})
    content = audit_pdf.render(
        audit_service.display_domain(row.host), audit_service._iso(row.checked_at), row.site_status,
        audit_checks.full(row.result), full=True, summary=audit_checks.summary(row.result, True),
        pages=audit_checks.pages(row.result, True), activity=audit_publications.seen(row.result, row.site_status),
    )
    access.audit(db, admin.user, "audit_lead.pdf", row.id)
    db.commit()
    return Response(content, media_type="application/pdf", headers={
        **NO_STORE, "X-Content-Type-Options": "nosniff",
        "Content-Disposition": 'attachment; filename="echo-ai-audit.pdf"',
    })


@router.post("/audit-leads/{report_id}/status")
def lead_status(report_id: str, body: StatusIn | None = None,
                admin: Admin = Depends(require_leads), db: Session = Depends(get_db)):
    body = body or StatusIn()
    try:
        return reply(audit_leads.set_status(db, admin.user, _id(report_id), body.status,
                                           expected_lead_at=body.expected_lead_at))
    except LeadError as exc:
        return fail(exc)


@router.post("/audit-leads/{report_id}/erase")
def lead_erase(report_id: str, body: EraseIn | None = None,
               admin: Admin = Depends(require_leads), db: Session = Depends(get_db)):
    body = body or EraseIn()
    try:
        return reply(audit_leads.erase(db, admin.user, _id(report_id), body.reason, body.received_on,
                                       expected_lead_at=body.expected_lead_at))
    except LeadError as exc:
        return fail(exc)


def _consent(db: Session, settings: Settings, admin: Admin) -> dict:
    until = fresh_until(admin.session)
    return {**audit_leads.consent_state(db, settings), "fresh_until": until.isoformat() if until else None,
            "can_edit": admin.user.platform_role == "super_admin"}


@router.get("/audit-consent")
def consent_get(admin: Admin = Depends(require_leads), db: Session = Depends(get_db),
                settings: Settings = Depends(get_settings)):
    return reply(_consent(db, settings, admin))


@router.put("/audit-consent")
def consent_set(body: ConsentIn, admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db),
                settings: Settings = Depends(get_settings)):
    try:
        audit_leads.set_consent(db, admin.user, settings, body.version, body.confirmed)
    except LeadError as exc:
        return fail(exc)
    return reply(_consent(db, settings, admin))


@router.post("/audit-consent/off")
def consent_off(admin: Admin = Depends(require_super), db: Session = Depends(get_db),
                settings: Settings = Depends(get_settings)):
    audit_leads.disable_consent(db, admin.user, settings)
    return reply(_consent(db, settings, admin))
