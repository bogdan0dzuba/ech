"""Отчеты бесплатного аудита в кабинете клиента: /api/audit (Issue #203, docs/CABINET.md раздел «Аудит сайта»).

Человек запускает проверку на лендинге и получает ключ отчета (docs/AUDIT-PUBLIC.md). Войдя в кабинет, он привязывает
отчет к своему клиенту ключом (POST /claim): с этого момента отчет принадлежит клиенту и виден всем участникам клиента,
но не виден никому другому. Полный отчет, как на лендинге (решение 59), только после заявки с контактом: иначе открытая треть.

Правила изоляции:
- Клиент берется из сессии (api_routes.current), не из запроса. Чужой, неизвестный и неверный идентификатор отчета
  отвечают одинаково: 404 not_found. То же для привязки: ключ чужого отчета не отличить от несуществующего.
- Привязывает только владелец клиента; читают все участники. Режим «поддержка» (админ смотрит кабинет) сюда не допущен:
  /api/audit нет в support.ALLOWED_GET, а привязка это запись.
- Ключ отчета в ответах кабинета не возвращается и в базе не хранится (только sha256): ссылки на отчет в кабинете
  строятся по id. Контакт и согласие заявки (их читает только менеджер) в эти ответы не попадают ни в каком виде (только флаг
  `locked` и `lead.open`).
- Привязка по ссылке только после подтверждения человеком: `/claim/check` ничего не пишет и показывает домен отчета.
- Изменяющий запрос проходит проверку Origin кабинета в main.guard (CSRF), как весь /api.
"""
import uuid

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import audit_checks, audit_pdf, audit_publications, audit_service
from echo_api.api_routes import Current, current, owner
from echo_api.audit_service import AuditError, MemoryLimiter
from echo_api.config import get_settings
from echo_api.database import get_db
from echo_api.models import AuditReport

router = APIRouter(prefix="/api/audit")

# приблизительные лимиты в памяти процесса (как опрос на лендинге): привязка и PDF на пользователя в час
claim_limiter = MemoryLimiter(window=3600, maximum=20)
pdf_limiter = MemoryLimiter(window=3600, maximum=30)


class ClaimBody(BaseModel):
    key: str = Field(max_length=200)


def _error(exc: AuditError) -> JSONResponse:
    headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
    return JSONResponse({"error": exc.code, **exc.extra}, status_code=exc.status, headers=headers)


def _totals(row: AuditReport):
    """Итоги по всем проверкам или None, пока отчет не готов (нет данных не показываем нулем)."""
    if row.status != "done" or not row.result:
        return None
    # итоги закрытого отчета: те же, что в его карточке (`hidden`, `shown` считаются по открытой трети)
    data = audit_checks.full(row.result) if audit_service.lead_is_current(row) else audit_checks.preview(row.result)
    return data.get("totals")


def _scores(row: AuditReport):
    """Оценки SEO и GEO (контракт v2) для списка; None, пока отчет не готов. Оценка по всем проверкам, как в карточке."""
    if row.status != "done" or not row.result:
        return None
    return audit_checks.summary(row.result, audit_service.lead_is_current(row))["scores"]


def summary(row: AuditReport) -> dict:
    return {
        "id": str(row.id), "domain": row.host, "domain_display": audit_service.display_domain(row.host),
        "status": row.status, "site_status": row.site_status,
        "created_at": audit_service._iso(row.created_at), "checked_at": audit_service._iso(row.checked_at),
        "claimed_at": audit_service._iso(row.claimed_at), "totals": _totals(row), "scores": _scores(row),
    }


def detail(db: Session, row: AuditReport) -> dict:
    """Вид отчета для владельца: тот же, что у посетителя (audit_service.view, поэтому расширения контракта доезжают
    сами), но без ключа и без данных заявки. Решение 59 действует всегда: полный отчет (`full`) только после того, как
    оставлен контакт и действует срок заявки, иначе открытая треть (`preview`) и `locked: true`. Привязка к кабинету полный отчет
    не открывает: контакт нужен, чтобы с клиентом можно было связаться (решение 70). Строка отцепляется от сессии
    перед правкой ключа: изменения в базу не пишутся."""
    db.refresh(row)  # после отката в _reap_one поля сброшены: читаем их до отцепления
    db.expunge(row)
    row.key = ""
    out = audit_service.view(row, db, get_settings())
    out["lead"] = {"open": out["lead"]["open"]}  # версия согласия посетителю лендинга известна, кабинету не нужна
    out.pop("key", None)
    out.update(id=str(row.id), claimed_at=audit_service._iso(row.claimed_at),
               pdf_url="/api/audit/reports/%s/pdf" % row.id)
    return out


def _own(db: Session, cur: Current, report_id: str) -> AuditReport:
    try:
        rid = uuid.UUID(report_id)
    except ValueError:
        raise AuditError("not_found", 404) from None
    row = db.scalar(select(AuditReport).where(AuditReport.id == rid, AuditReport.client_id == cur.client.id))
    if row is None:
        raise AuditError("not_found", 404)  # чужой отчет и несуществующий неразличимы
    if row.status in ("queued", "running"):
        audit_service._reap_one(db, row)  # зависшую проверку честно показываем как сбой
    return row


@router.post("/claim")
def claim(body: ClaimBody, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Привязать отчет по ключу. 200 {report, claimed}: claimed=false, если отчет уже был у этого клиента."""
    wait = claim_limiter.allow(str(cur.user.id))
    if wait is not None:
        return _error(AuditError("rate_limited", 429, retry_after=wait))
    try:
        row, claimed = audit_service.claim(db, body.key.strip(), cur.client.id, cur.user.id)
    except AuditError as exc:
        return _error(exc)
    return {"claimed": claimed, "report": summary(row)}


@router.post("/claim/check")
def claim_check(body: ClaimBody, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Показать, какой отчет будет привязан, ничего не записывая: привязка по ссылке с лендинга выполняется только
    после нажатия кнопки человеком (иначе чужая ссылка заняла бы слот в кабинете без его действия)."""
    wait = claim_limiter.allow(str(cur.user.id))
    if wait is not None:
        return _error(AuditError("rate_limited", 429, retry_after=wait))
    try:
        row, mine = audit_service.peek(db, body.key.strip(), cur.client.id)
    except AuditError as exc:
        return _error(exc)
    return {"already": mine, "report": {
        "domain": row.host, "domain_display": audit_service.display_domain(row.host), "status": row.status,
        "created_at": audit_service._iso(row.created_at), "checked_at": audit_service._iso(row.checked_at)}}


@router.get("/reports")
def reports(cur: Current = Depends(current), db: Session = Depends(get_db)):
    rows = db.scalars(select(AuditReport).where(AuditReport.client_id == cur.client.id)
                      .order_by(AuditReport.claimed_at.desc(), AuditReport.id))
    return [summary(r) for r in rows]


@router.get("/reports/{report_id}")
def report(report_id: str, cur: Current = Depends(current), db: Session = Depends(get_db)):
    try:
        row = _own(db, cur, report_id)
    except AuditError as exc:
        return _error(exc)
    return detail(db, row)


@router.get("/reports/{report_id}/pdf")
def report_pdf(report_id: str, cur: Current = Depends(current), db: Session = Depends(get_db),
               scope: audit_service.PdfScope | None = None):
    try:
        row = _own(db, cur, report_id)
        if row.status != "done" or not row.result:
            raise AuditError("not_ready", 409)
        wait = pdf_limiter.allow(str(cur.user.id))
        if wait is not None:
            raise AuditError("rate_limited", 429, retry_after=wait)
        row, unlocked = audit_service.pdf_report(db, row.id, scope, client_id=cur.client.id)
    except AuditError as exc:
        return _error(exc)
    data = audit_checks.full(row.result) if unlocked else audit_checks.preview(row.result)
    # контракт v2 (решение 71): оценки и страницы в PDF те же, что у публичного PDF этого отчета
    content = audit_pdf.render(audit_service.display_domain(row.host), audit_service._iso(row.checked_at),
                               row.site_status, data, unlocked, summary=audit_checks.summary(row.result, unlocked),
                               pages=audit_checks.pages(row.result, unlocked), activity=audit_publications.seen(row.result, row.site_status))
    return Response(content, media_type="application/pdf", headers={
        "Content-Disposition": 'attachment; filename="echo-ai-audit-%s.pdf"' % row.host,
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
