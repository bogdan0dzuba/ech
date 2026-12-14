"""Вход и регистрация по коду из письма, привязка почты и Яндекс ID к аккаунту (решение 50).

Включается настроенным Postbox (POSTBOX_*) и OAUTH_STATE_KEY; ECHO_EMAIL_LOGIN=off выключает. Иначе маршруты
почты отвечают 404 email_login_disabled, а GET /auth/methods говорит кабинету не показывать форму. Регистрацию новых
людей решает общий допуск (access.signup_allowed, решение 52), как и для Яндекс ID.
"""
import logging

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictBool, StrictStr
from sqlalchemy.orm import Session

from echo_api import auth_service as svc
from echo_api import email_auth as ea
from echo_api import mail, mfa
from echo_api import yandex_oauth as y
from echo_api.api_routes import Current, current
from echo_api.auth_routes import LINK_REF, NONCE_COOKIE, OAUTH_PATH, SESSION_COOKIE, put_cookie
from echo_api.config import Settings, get_settings
from echo_api.database import get_db

router = APIRouter()
LOGIN_FLOW_COOKIE = "echo_email_flow"
LOGIN_PATH = "/auth/email"
LINK_FLOW_COOKIE = "echo_email_link"
LINK_PATH = "/api/account/email"
TRUST_COOKIE = "echo_email_trust"  # браузер, где уже входили по адресу: снимает потолки адреса (email_auth)
TRUST_DAYS = 180

log = logging.getLogger("echo_api.email")


def get_mailer():
    """Отправщик писем: в тестах подменяется."""
    return mail.send


def email_enabled(settings: Settings) -> bool:
    if not settings.email_login or not ea.has_key():
        return False  # без OAUTH_STATE_KEY хеш кода нечем защитить от перебора по утекшей базе
    try:
        mail.MailConfig.from_env()
    except mail.MailDisabled:
        return False
    return True


def _disabled():
    return JSONResponse({"error": "email_login_disabled"}, status_code=404)


def _limited(e: ea.RateLimited):
    return JSONResponse(
        {"error": "rate_limited", "retry_after": e.retry_after},
        status_code=429,
        headers={"Retry-After": str(e.retry_after)},
    )


def _code_error(e: ea.CodeError):
    body = {"error": e.code}
    if e.code == "bad_code":
        body["attempts_left"] = e.attempts_left
    return JSONResponse(body, status_code=400)


def _sent(flow: str, cookie: str, path: str, settings: Settings):
    response = JSONResponse({
        "sent": True,
        "resend_after": int(ea.RESEND_AFTER.total_seconds()),
        "expires_in": int(ea.CODE_TTL.total_seconds()),
    })
    put_cookie(response, cookie, flow, settings, path, int(ea.CODE_TTL.total_seconds()))
    return response


def _stale(cur: Current, db: Session):
    """Способы входа меняются только в первые 10 минут после входа (как ключи ИИ, решение 48): украденная старая
    сессия не должна тихо подменять почту или Яндекс ID для входа. У админа с подключенным TOTP окно считается от
    ввода кода в этой сессии (Issue #64), а не от входа."""
    if mfa.fresh_until(db, cur.user, cur.session) is None:
        return JSONResponse({"error": "reauth_required"}, status_code=403)
    return None


def _ip(request: Request) -> str | None:
    # служба слушает 127.0.0.1 за Caddy; uvicorn берет адрес клиента из X-Forwarded-For только от 127.0.0.1
    return request.client.host if request.client else None


@router.get("/auth/methods")
def methods(settings: Settings = Depends(get_settings)):
    return {"yandex": True, "email": email_enabled(settings)}


class EmailStartBody(BaseModel):
    email: StrictStr
    consent: StrictBool = False


class CodeBody(BaseModel):
    code: StrictStr


@router.post("/auth/email/start")
def login_start(
    body: EmailStartBody,
    request: Request,
    tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    sender=Depends(get_mailer),
):
    """Ответ одинаковый для нового и существующего адреса. Письмо уходит после ответа и только если по адресу можно
    войти или зарегистрироваться (при закрытой регистрации чужим адресам письма не шлем)."""
    if not email_enabled(settings):
        return _disabled()
    if body.consent is not True:
        return JSONResponse({"error": "consent_required"}, status_code=400)
    email = ea.normalize_email(body.email)
    if email is None:
        return JSONResponse({"error": "bad_email"}, status_code=422)
    allowed = svc.email_signup_allowed(db, settings, email)
    db.rollback()
    try:
        started = ea.start(db, "login", email, _ip(request), consent_version=settings.consent_version,
                           trust=request.cookies.get(TRUST_COOKIE), mailed=allowed)
    except ea.RateLimited as e:
        return _limited(e)
    if allowed:
        tasks.add_task(ea.send_code, sender, "login_code", email, started.code, settings.app_origin)
    db.rollback()  # чтение выше не держит транзакцию до фоновой отправки
    return _sent(started.flow, LOGIN_FLOW_COOKIE, LOGIN_PATH, settings)


@router.post("/auth/email/verify")
def login_verify(
    body: CodeBody,
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    if not email_enabled(settings):
        return _disabled()
    try:
        row = ea.verify(db, "login", request.cookies.get(LOGIN_FLOW_COOKIE), body.code,
                        trust=request.cookies.get(TRUST_COOKIE))
    except ea.CodeError as e:
        return _code_error(e)
    except ea.RateLimited as e:
        return _limited(e)
    if row.consent_version != settings.consent_version:
        return _code_error(ea.CodeError("code_expired"))  # тексты согласия сменились после запроса кода
    try:
        user = svc.sign_in_email(db, row.email, settings)
    except svc.AuthError as e:
        code = 403 if e.code in ("signup_closed", "disabled", "use_yandex") else 503
        return JSONResponse({"error": e.code}, status_code=code)
    raw = svc.create_session(db, user, settings)
    response = JSONResponse({"ok": True})
    put_cookie(response, SESSION_COOKIE, raw, settings, "/", settings.session_days * 86400)
    put_cookie(response, TRUST_COOKIE, ea.trust_token(row.email), settings, LOGIN_PATH, TRUST_DAYS * 86400)
    response.delete_cookie(LOGIN_FLOW_COOKIE, path=LOGIN_PATH)
    return response


class AccountEmailBody(BaseModel):
    email: StrictStr


@router.post("/api/account/email/start")
def link_email_start(
    body: AccountEmailBody,
    request: Request,
    tasks: BackgroundTasks,
    cur: Current = Depends(current),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    sender=Depends(get_mailer),
):
    """Добавить или сменить почту для входа. Адрес попадает в аккаунт только после кода из письма."""
    if not email_enabled(settings):
        return _disabled()
    if (stale := _stale(cur, db)) is not None:
        return stale
    email = ea.normalize_email(body.email)
    if email is None:
        return JSONResponse({"error": "bad_email"}, status_code=422)
    if email == cur.user.email:
        return JSONResponse({"error": "same_email"}, status_code=409)
    try:
        started = ea.start(db, "link", email, _ip(request), user_id=cur.user.id)
    except ea.RateLimited as e:
        return _limited(e)
    tasks.add_task(ea.send_code, sender, "link_code", email, started.code, settings.app_origin)
    return _sent(started.flow, LINK_FLOW_COOKIE, LINK_PATH, settings)


def _switch_session(response, db, keep, cur: Current, settings: Settings):
    """После слияния сессия должна вести в оставшийся аккаунт: если удален текущий, выдаем новую сессию."""
    if keep.id != cur.user.id:
        raw = svc.create_session(db, keep, settings)
        put_cookie(response, SESSION_COOKIE, raw, settings, "/", settings.session_days * 86400)


@router.post("/api/account/email/verify")
def link_email_verify(
    body: CodeBody,
    request: Request,
    tasks: BackgroundTasks,
    cur: Current = Depends(current),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    sender=Depends(get_mailer),
):
    if not email_enabled(settings):
        return _disabled()
    # свежесть сессии проверена при запросе кода: cookie потока и user_id связывают код с тем запросом
    try:
        row = ea.verify(db, "link", request.cookies.get(LINK_FLOW_COOKIE), body.code, user_id=cur.user.id)
    except ea.CodeError as e:
        return _code_error(e)
    except ea.RateLimited as e:
        return _limited(e)
    previous = cur.user.email
    try:
        keep, merged = svc.link_identity(db, cur.user, email=row.email)
    except svc.LinkError as e:
        return JSONResponse({"error": e.code}, status_code=409 if e.code != "disabled" else 403)
    if previous and previous != row.email:
        # прежний адрес узнает о смене: если сессию украли, человек увидит это в своей почте
        tasks.add_task(ea.send_notice, sender, "email_changed", previous, settings.app_origin)
    response = JSONResponse({"ok": True, "merged": merged})
    _switch_session(response, db, keep, cur, settings)
    response.delete_cookie(LINK_FLOW_COOKIE, path=LINK_PATH)
    return response


@router.post("/api/account/yandex/link")
def link_yandex_start(cur: Current = Depends(current), db: Session = Depends(get_db),
                      settings: Settings = Depends(get_settings)):
    """Привязать Яндекс ID для входа (только логин и имя; Метрику подключает отдельная кнопка). Ответ: {url}."""
    if cur.user.yandex_uid is not None:
        return JSONResponse({"error": "already_linked"}, status_code=409)
    if (stale := _stale(cur, db)) is not None:
        return stale
    try:
        url, nonce = y.start(
            y.state_key(), LINK_REF + str(cur.user.id), str(cur.session.id), svc.NoNonceStore(),
            scopes=y.LOGIN_SCOPES,
        )
    except y.OAuthError:
        return JSONResponse({"error": "oauth_failed"}, status_code=503)
    response = JSONResponse({"url": url})
    put_cookie(response, NONCE_COOKIE, nonce, settings, OAUTH_PATH, y.STATE_TTL)
    return response
