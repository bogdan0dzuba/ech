"""Аудит для продаж: сотрудник проверяет сайт потенциального клиента и получает PDF (раздел «Клиенты» админки).

Проверка та же, что у открытой формы (audit_service): те же очередь, защита от SSRF, лимит домена и общий потолок.
Отличие одно: отчет принадлежит сотруднику (staff_at, staff_by), виден в админке целиком и живет год. Ключ такого
отчета никому не выдается, поэтому открыть его с лендинга или привязать к кабинету нельзя. Контактов в нем нет.
"""
import hashlib
import uuid

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.orm import Session, defer

from echo_api import access, audit_checks, audit_sales_pdf, audit_service
from echo_api.audit_service import AuditError
from echo_api.models import AppUser, AuditReport

LIMIT_STAFF = ((3600, 30), (86400, 100))
LIST_MAX = 100
# файлов в час на человека: с экрана и через бота
pdf_limiter = audit_service.MemoryLimiter(*audit_service.LIMIT_PDF[0])
ACTIVE = ("queued", "running")


class _ThenDeliver:
    """Очередь, которая после каждой проверки отправляет готовые отчеты тем, кто просил их в Telegram."""

    def __init__(self, runner):
        self._runner = runner

    def submit(self, fn) -> None:
        from echo_api.notify import site_bot

        def job() -> None:
            fn()
            site_bot.deliver_async()

        self._runner.submit(job)


def _subject(user: AppUser) -> str:
    return hashlib.sha256(("staff|%s" % user.id).encode()).hexdigest()


# Сайт открылся и страницы обошли. Неполную проверку сотрудник вправе повторить сразу.
COMPLETE = and_(AuditReport.status == "done", AuditReport.site_status == "ok",
                AuditReport.result[("pages", "status")].as_string() == "ok")


def _repeat(db: Session, host: str, again: bool) -> AuditReport | None:
    """Идущая проверка того же сайта, иначе последний полный отчет любого сотрудника не старше VALID_DAYS: один сайт
    вся команда проверяет один раз. again: сотрудник просит новую, тогда годится только отчет моложе 15 минут.
    Блокировка живет до записи нового отчета в accept: два сотрудника разом не обойдут один сайт дважды."""
    audit_service._lock(db, "staff_host", host)
    keep = audit_service.FRESH_SECONDS if again else audit_sales_pdf.VALID_DAYS * 86400
    return db.scalar(select(AuditReport).where(
        AuditReport.host == host, AuditReport.staff_at.is_not(None), or_(
            AuditReport.status.in_(ACTIVE),
            and_(COMPLETE, AuditReport.finished_at > func.now() - text("interval '%d seconds'" % keep))))
        .order_by(AuditReport.status.in_(ACTIVE).desc(), AuditReport.finished_at.desc()).limit(1))


def start(db: Session, user: AppUser, raw_url, prober, runner, again: bool = False) -> tuple[AuditReport, bool]:
    """(отчет, готовый ли он): готовый взят из прежних, сайт не открывали, лимиты не тронуты."""
    url, host, explicit = audit_service.parse_site(raw_url)
    audit_service.maybe_housekeeping(db)
    audit_service.reap(db)  # до блокировки: зависшая проверка не должна выдаваться за идущую
    row = _repeat(db, host, again)
    if row is not None:
        return row, row.status == "done"
    fresh = audit_service.fresh_copy(db, host)
    if fresh is not None and db.scalar(select(AuditReport.id).where(AuditReport.id == fresh.id, COMPLETE)) is None:
        fresh = None
    row = audit_service.accept(db, url, host, explicit, fresh, [("staff", "staff", _subject(user), LIMIT_STAFF)],
                               prober, _ThenDeliver(runner), staff_at=func.now(), staff_by=user.id)
    access.audit(db, user, "site_audit.create", row.id)
    db.commit()
    return row, False


def listing(db: Session) -> list[dict]:
    """Последние проверки сотрудников. Сам результат (сотни килобайт на отчет) не читаем: список опрашивается."""
    audit_service.reap(db)  # служба перезапускалась: честный сбой вместо вечного «идет»
    rows = db.execute(
        select(AuditReport, AppUser.display_name, AppUser.yandex_login)
        .outerjoin(AppUser, AppUser.id == AuditReport.staff_by).where(AuditReport.staff_at.is_not(None))
        .options(defer(AuditReport.result)).order_by(AuditReport.staff_at.desc(), AuditReport.id).limit(LIST_MAX)).all()
    return [view(row, name or login) for row, name, login in rows]


def view(row: AuditReport, by: str | None) -> dict:
    progress = row.progress if row.status == "running" and isinstance(row.progress, dict) else {}
    return {
        "id": str(row.id), "domain": audit_service.display_domain(row.host), "status": row.status,
        "site_status": row.site_status if row.status == "done" else None, "by": by,
        "created_at": audit_service._iso(row.staff_at), "checked_at": audit_service._iso(row.checked_at),
        "pages_checked": progress.get("pages_checked"), "pages_total": progress.get("pages_total"),
        "error": (row.error_code or "internal") if row.status == "failed" else None,
        "pdf": row.status == "done" and row.site_status == "ok",
    }


def pdf(db: Session, user: AppUser, report_id: uuid.UUID) -> bytes:
    row = db.scalar(select(AuditReport).where(AuditReport.id == report_id, AuditReport.staff_at.is_not(None)))
    if row is None:
        raise AuditError("not_found", 404)
    if row.status != "done" or not row.result:
        raise AuditError("not_ready", 409)
    if row.site_status != "ok":
        raise AuditError("site_unavailable", 409)
    content = audit_sales_pdf.render(
        audit_service.display_domain(row.host), audit_service._iso(row.checked_at), audit_checks.full(row.result),
        audit_checks.summary(row.result, True), audit_checks.pages(row.result, True))
    access.audit(db, user, "site_audit.pdf", row.id)
    db.commit()
    return content
