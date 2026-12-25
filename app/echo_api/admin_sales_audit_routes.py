"""Экран «Аудит для продаж»: проверить сайт потенциального клиента и скачать PDF (sales_audit).

Доступ: раздел «clients» (открыт админам по умолчанию). Не путать с admin_leads_routes.py (заявки с лендинга) и
admin_audit_routes.py (журнал действий). Домен в журнал не пишется: в нем только номер отчета.
`/bot`: свой личный чат сотрудника для диагностики через бота (notify.site_bot).
"""
import uuid

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, StrictBool, StrictStr
from sqlalchemy.orm import Session

from echo_api import audit_service, sales_audit
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.audit_service import AuditError
from echo_api.database import get_db
from echo_api.notify import bot, site_bot
from echo_api.route_tools import NO_STORE, reply

router = APIRouter(prefix="/api/admin/site-audits", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")


class SiteIn(BaseModel):
    url: StrictStr = Field(max_length=300)
    again: StrictBool = False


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
        row, ready = sales_audit.start(db, admin.user, body.url, prober, runner, body.again)
    except AuditError as exc:
        return fail(exc)
    return reply({"id": str(row.id), "domain": audit_service.display_domain(row.host),
                  "saved_at": audit_service._iso(row.checked_at or row.finished_at) if ready else None},
                 200 if ready else 202)


@router.get("/bot")
def site_bot_view(admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    return reply(site_bot.view(db, admin.user))


@router.post("/bot/code")
def site_bot_code(admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    """Одноразовая ссылка на 30 минут в личный чат с ботом."""
    username = bot.bot_username(db)
    if username is None:
        return reply({"error": "not_configured"}, 409)
    code, expires = site_bot.issue(db, admin.user)
    return reply({"link": "https://t.me/%s?start=%s" % (username.lstrip("@"), code), "expires_at": expires.isoformat()})


@router.delete("/bot")
def site_bot_unlink(admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    site_bot.unlink(db, admin.user)
    return reply(site_bot.view(db, admin.user))


@router.post("/{report_id}/pdf")
def site_audit_pdf(report_id: str, fixes: bool = False, admin: Admin = Depends(require_clients),
                   db: Session = Depends(get_db)):
    try:
        number = uuid.UUID(report_id)
    except ValueError:
        return reply({"error": "not_found"}, 404)
    wait = sales_audit.pdf_limiter.allow(str(admin.user.id))
    if wait is not None:
        return reply({"error": "rate_limited"}, 429, {"Retry-After": str(wait)})
    try:
        content = sales_audit.pdf(db, admin.user, number, fixes)
    except AuditError as exc:
        return fail(exc)
    return Response(content, media_type="application/pdf", headers={
        **NO_STORE, "X-Content-Type-Options": "nosniff",
        "Content-Disposition": 'attachment; filename="echo-ai-audit.pdf"'})
