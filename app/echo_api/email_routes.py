"""Вход и регистрация по коду из письма, привязка почты и Яндекс ID к аккаунту (решение 50).

Переключатель: ECHO_EMAIL_LOGIN=on и настроенный Postbox (POSTBOX_*). Иначе маршруты почты отвечают 404
email_login_disabled, а GET /auth/methods говорит кабинету не показывать форму. Регистрацию новых людей дополнительно
ограничивает ECHO_SIGNUP (closed, allowlist с адресами, open), как и для Яндекс ID.
"""
import logging
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictBool, StrictStr
from sqlalchemy.orm import Session

from echo_api import access, mail
from echo_api import auth_service as svc
from echo_api import email_auth as ea
from echo_api import passwords as pw
from echo_api import yandex_oauth as y
from echo_api.api_routes import Current, current
from echo_api.auth_routes import LINK_REF, NONCE_COOKIE, OAUTH_PATH, SESSION_COOKIE, put_cookie
from echo_api.config import Settings, get_settings
from echo_api.database import get_db

router = APIRouter()
FRESH_LOGIN = timedelta(minutes=10)  # задать первый пароль можно только со свежим входом (как ключи в решении 48)
LOGIN_FLOW_COOKIE = "echo_email_flow"
LOGIN_PATH = "/auth/email"
LINK_FLOW_COOKIE = "echo_email_link"
LINK_PATH = "/api/account/email"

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


def _ip(request: Request) -> str | None:
    # служба слушает 127.0.0.1 за Caddy; uvicorn берет адрес клиента из X-Forwarded-For только от 127.0.0.1
    return request.client.host if request.client else None


@router.get("/auth/methods")
def methods(settings: Settings = Depends(get_settings)):
    on = email_enabled(settings)
    return {"yandex": True, "email": on, "password": on}


class EmailStartBody(BaseModel):
    email: StrictStr
    consent: StrictBool = False
    # регистрация с паролем или восстановление: задается после верного кода
    password: Annotated[StrictStr, Field(max_length=pw.MAX_LEN * 4)] | None = None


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
    if body.password is not None and pw.weak(body.password, email):
        return JSONResponse({"error": "weak_password"}, status_code=422)
    try:  # лимиты до хеширования пароля: Argon2id (19 МиБ) не должен считаться на каждый запрос без лимита
        started = ea.start(db, "login", email, _ip(request), consent_version=settings.consent_version)
    except ea.RateLimited as e:
        return _limited(e)
    if body.password is not None:
        ea.attach_password(db, started, pw.hash_password(body.password))
    if svc.email_signup_allowed(db, settings, email):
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
        row = ea.verify(db, "login", request.cookies.get(LOGIN_FLOW_COOKIE), body.code)
    except ea.CodeError as e:
        return _code_error(e)
    if row.consent_version != settings.consent_version:
        return _code_error(ea.CodeError("code_expired"))  # тексты согласия сменились после запроса кода
    try:
        user = svc.sign_in_email(db, row.email, settings)
    except svc.AuthError as e:
        return JSONResponse({"error": e.code}, status_code=403 if e.code in ("signup_closed", "disabled") else 503)
    if row.password_hash:  # почта подтверждена кодом: пароль задается, прежние сеансы закрываются
        pw.set_password(db, user, row.password_hash)
        pw.clear_email(db, row.email)  # неудачи по забытому паролю не должны запирать новый
        db.commit()
    raw = svc.create_session(db, user, settings)
    response = JSONResponse({"ok": True, "password_set": bool(row.password_hash)})
    put_cookie(response, SESSION_COOKIE, raw, settings, "/", settings.session_days * 86400)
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
    cur: Current = Depends(current),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    if not email_enabled(settings):
        return _disabled()
    try:
        row = ea.verify(db, "link", request.cookies.get(LINK_FLOW_COOKIE), body.code, user_id=cur.user.id)
    except ea.CodeError as e:
        return _code_error(e)
    try:
        keep, merged = svc.link_identity(db, cur.user, email=row.email)
    except svc.LinkError as e:
        return JSONResponse({"error": e.code}, status_code=409 if e.code != "disabled" else 403)
    response = JSONResponse({"ok": True, "merged": merged})
    _switch_session(response, db, keep, cur, settings)
    response.delete_cookie(LINK_FLOW_COOKIE, path=LINK_PATH)
    return response


@router.post("/api/account/yandex/link")
def link_yandex_start(cur: Current = Depends(current), settings: Settings = Depends(get_settings)):
    """Привязать Яндекс ID для входа (только логин и имя; Метрику подключает отдельная кнопка). Ответ: {url}."""
    if cur.user.yandex_uid is not None:
        return JSONResponse({"error": "already_linked"}, status_code=409)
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


class PasswordLoginBody(BaseModel):
    email: Annotated[StrictStr, Field(max_length=320)]
    password: Annotated[StrictStr, Field(max_length=pw.MAX_LEN * 4)]  # длинное в Argon2id не пускаем
    consent: StrictBool = False


@router.post("/auth/password/login")
def password_login(
    body: PasswordLoginBody,
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    """Вход по почте и паролю. Неизвестный адрес, аккаунт без пароля и неверный пароль: один ответ 401."""
    if not email_enabled(settings):
        return _disabled()
    if body.consent is not True:
        return JSONResponse({"error": "consent_required"}, status_code=400)
    email = ea.normalize_email(body.email) or body.email.strip().lower()[:254]
    try:
        user = pw.login(db, email, body.password, _ip(request))
    except ea.RateLimited as e:
        return _limited(e)
    if user is None:
        return JSONResponse({"error": "bad_credentials"}, status_code=401)
    if user.disabled_at is not None:
        db.rollback()
        return JSONResponse({"error": "disabled"}, status_code=403)
    user.last_login_at = svc.now()
    access.apply_on_login(db, user, False)  # приглашение в админы по почте (решение 52)
    svc._record_consents(db, user, settings.consent_version)
    db.commit()
    raw = svc.create_session(db, user, settings)
    response = JSONResponse({"ok": True})
    put_cookie(response, SESSION_COOKIE, raw, settings, "/", settings.session_days * 86400)
    return response


class PasswordChangeBody(BaseModel):
    new_password: Annotated[StrictStr, Field(max_length=pw.MAX_LEN * 4)]
    current_password: Annotated[StrictStr, Field(max_length=pw.MAX_LEN * 4)] | None = None


@router.post("/api/account/password")
def password_change(
    body: PasswordChangeBody,
    request: Request,
    cur: Current = Depends(current),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    """Задать или сменить пароль. Есть пароль: нужен текущий. Нет: вход не старше 10 минут. Другие сеансы
    закрываются, текущий остается."""
    if not email_enabled(settings):
        return _disabled()
    user = cur.user
    if user.email is None:
        return JSONResponse({"error": "email_required"}, status_code=409)
    if pw.weak(body.new_password, user.email):
        return JSONResponse({"error": "weak_password"}, status_code=422)
    if user.password_hash is not None:
        try:
            pw.check_limits(db, user.email, _ip(request))
        except ea.RateLimited as e:
            return _limited(e)
        if body.current_password is None or not pw.verify_password(body.current_password, user.password_hash):
            pw.record_failure(db, user.email, _ip(request))
            return JSONResponse({"error": "bad_current_password"}, status_code=400)
    elif svc._aware(cur.session.created_at) + FRESH_LOGIN < svc.now():
        return JSONResponse({"error": "reauth_required"}, status_code=403)
    new_hash = pw.hash_password(body.new_password)
    db.refresh(user)
    pw.set_password(db, user, new_hash, keep_session_id=cur.session.id)
    pw.clear_email(db, user.email)
    db.commit()
    return {"ok": True}
