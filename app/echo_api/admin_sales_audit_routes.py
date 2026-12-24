"""Экран «Аудит для продаж»: проверить сайт потенциального клиента и скачать PDF (sales_audit).

Доступ: раздел «clients» (открыт админам по умолчанию). Не путать с admin_leads_routes.py (заявки с лендинга) и
admin_audit_routes.py (журнал действий). Домен в журнал не пишется: в нем только номер отчета.
"""
import uuid

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, StrictStr
from sqlalchemy.orm import Session

from echo_api import audit_service, sales_audit
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.audit_service import AuditError
from echo_api.database import get_db
from echo_api.route_tools import NO_STORE, reply

router = APIRouter(prefix="/api/admin/site-audits", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")
pdf_limiter = audit_service.MemoryLimiter(*audit_service.LIMIT_PDF[0])


class SiteIn(BaseModel):
    url: StrictStr = Field(max_length=300)


def fail(exc: AuditError) -> JSONResponse:
    retry = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
    return reply({"error": exc.code, **exc.extra}, exc.status, retry)


@router.get("")
def site_audits(admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    return reply({"items": sales_audit.listing(db)})


@router.post("")
def site_audit_start(body: SiteIn, admin: Admin = Depends(require_clients), db: Session = Depends(get_db),
                     prober=Depends(audit_service.get_prober), runner=Depends(audit_service.get_runner)):
    try:
        row = sales_audit.start(db, admin.user, body.url, prober, runner)
    except AuditError as exc:
        return fail(exc)
    return reply({"id": str(row.id)}, 202)


@router.post("/{report_id}/pdf")
def site_audit_pdf(report_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    try:
        number = uuid.UUID(report_id)
    except ValueError:
        return reply({"error": "not_found"}, 404)
    wait = pdf_limiter.allow(str(admin.user.id))
    if wait is not None:
        return reply({"error": "rate_limited"}, 429, {"Retry-After": str(wait)})
    try:
        content = sales_audit.pdf(db, admin.user, number)
    except AuditError as exc:
        return fail(exc)
    return Response(content, media_type="application/pdf", headers={
        **NO_STORE, "X-Content-Type-Options": "nosniff",
        "Content-Disposition": 'attachment; filename="echo-ai-audit.pdf"'})
