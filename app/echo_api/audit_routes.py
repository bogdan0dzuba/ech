"""Открытый адрес бесплатного аудита для лендинга echo-ai.tech (решение 59): /public/audit. Без входа и без cookie.

Защита: CORS только страницы лендинга (main.SplitCORS); запрос с чужим Origin отклоняется до работы; лимиты по
посетителю, по сайту и общий потолок (audit_service); ключ отчета 256 бит, неверный ключ = 404 без подробностей;
ответы не кэшируются и не передают адрес страницы дальше (Referrer-Policy). Журнал доступа службы выключен, но ключ
в адресе, а общий журнал ошибок Caddy пишет адрес запроса: правка Caddy еще не сделана (docs/AUDIT-PUBLIC.md,
«Не сделано»).
"""
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy.orm import Session

from echo_api import audit_pdf, audit_publications, audit_service
from echo_api.audit_service import AuditError, Prober
from echo_api.config import get_settings
from echo_api.database import get_db

router = APIRouter(prefix="/public/audit")
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"}


class CreateBody(BaseModel):
    url: str = Field(max_length=300)
    page: object = None  # путь страницы с формой; негодное значение не мешает проверке (audit_source.clean)


class Contact(BaseModel):
    kind: str = Field(max_length=16)
    value: str = Field(max_length=64)


class Consent(BaseModel):
    version: str = Field(max_length=32)


class Mail(BaseModel):
    """Почта по желанию: на нее уйдет отчет. news: отдельная галочка на советы и предложения, news_version ее текст."""
    address: str = Field(max_length=254)
    news: StrictBool = False
    news_version: str | None = Field(None, max_length=32)


class LeadBody(BaseModel):
    contact: Contact
    consent: Consent | None = None
    mail: Mail | None = None


def client_ip(request: Request) -> str | None:
    """Адрес посетителя. Службу отдает Caddy на 127.0.0.1: uvicorn подставляет адрес из заголовка прокси только от
    доверенного адреса 127.0.0.1 (forwarded-allow-ips по умолчанию), Caddy чужой X-Forwarded-For переписывает."""
    return request.client.host if request.client else None


def reply(body, status: int = 200, headers: dict | None = None) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers={**HEADERS, **(headers or {})})


def error(exc: AuditError) -> JSONResponse:
    headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
    return reply({"error": exc.code, **exc.extra}, exc.status, headers)


def origin_ok(request: Request) -> bool:
    """Браузер всегда шлет Origin на POST: чужая страница не проходит. Без Origin (curl, сервер) допустимо:
    защиту дают лимиты, а не заголовок."""
    origin = request.headers.get("origin")
    return origin is None or origin in get_settings().audit_origins


def load(db: Session, request: Request, key: str):
    wait = audit_service.reads.allow(audit_service.visitor_subject(client_ip(request)))
    if wait is not None:
        raise AuditError("rate_limited", 429, retry_after=wait, extra={"scope": "visitor"})
    row = audit_service.find(db, key)
    if row is None:
        raise AuditError("not_found", 404)
    return row


@router.post("")
def create(body: CreateBody, request: Request, db: Session = Depends(get_db),
           prober: Prober = Depends(audit_service.get_prober), runner=Depends(audit_service.get_runner)):
    if not origin_ok(request):
        return reply({"error": "forbidden_origin"}, 403)
    try:
        row = audit_service.create(db, body.url, client_ip(request), prober, runner, body.page)
    except AuditError as exc:
        return error(exc)
    return reply(audit_service.view(row, db, get_settings()), 200 if row.status == "done" else 202)


@router.get("/{key}")
def get(key: str, request: Request, db: Session = Depends(get_db)):
    try:
        row = load(db, request, key)
    except AuditError as exc:
        return error(exc)
    return reply(audit_service.view(row, db, get_settings()), 200)


@router.post("/{key}/lead")
def lead(key: str, body: LeadBody, request: Request, db: Session = Depends(get_db)):
    if not origin_ok(request):
        return reply({"error": "forbidden_origin"}, 403)
    try:
        row = load(db, request, key)
        mail = body.mail
        audit_service.submit_lead(db, row, client_ip(request), body.contact.kind, body.contact.value,
                                  body.consent.version if body.consent else None, get_settings(),
                                  address=mail.address if mail else None, news=mail.news if mail else False,
                                  news_version=mail.news_version if mail else None)
    except AuditError as exc:
        return error(exc)
    return reply(audit_service.view(row, db, get_settings()), 200)


@router.post("/{key}/claim-token")
def claim_token(key: str, request: Request, db: Session = Depends(get_db)):
    """Одноразовый токен привязки к кабинету вместо ключа отчета в адресе (решение 81, Issue #284). Тело пустое: знание
    ключа в пути и есть доказательство. Токен живет `expires_in` секунд и срабатывает один раз; прежний токен отчета
    отзывается. Токен не открывает отчет для чтения: только привязку в кабинете."""
    if not origin_ok(request):
        return reply({"error": "forbidden_origin"}, 403)
    try:
        row = load(db, request, key)
        audit_service.check_hit(db, "claim_token", audit_service.visitor_subject(client_ip(request)),
                                audit_service.LIMIT_CLAIM_TOKEN, scope="visitor")
        token, ttl = audit_service.issue_claim_token(db, row)
    except AuditError as exc:
        return error(exc)
    return reply({"token": token, "expires_in": ttl})


@router.get("/{key}/pdf")
def pdf(key: str, request: Request, db: Session = Depends(get_db), scope: audit_service.PdfScope | None = None):
    try:
        row = load(db, request, key)
        if row.status != "done" or not row.result:
            raise AuditError("not_ready", 409)
        report_id = row.id
        audit_service.check_hit(db, "pdf", audit_service.visitor_subject(client_ip(request)),
                                audit_service.LIMIT_PDF, scope="visitor")
        row, unlocked = audit_service.pdf_report(db, report_id, scope, key=key)
    except AuditError as exc:
        return error(exc)
    data = audit_service.audit_checks.full(row.result) if unlocked else audit_service.audit_checks.preview(row.result)
    ac = audit_service.audit_checks
    content = audit_pdf.render(audit_service.display_domain(row.host), audit_service._iso(row.checked_at), row.site_status, data,
                               unlocked, summary=ac.summary(row.result, unlocked), pages=ac.pages(row.result, unlocked),
                               activity=audit_publications.seen(row.result, row.site_status))
    name = "echo-ai-audit-%s.pdf" % row.host
    return Response(content, media_type="application/pdf",
                    headers={**HEADERS, "Content-Disposition": 'attachment; filename="%s"' % name})
