"""Способы входа и сеансы в настройках аккаунта (Issue #889): пароль, отвязка Яндекс ID и почты, список сеансов.

Привязка почты и Яндекс ID остается в email_routes (решение 50). Все маршруты здесь от аккаунта, без проекта: режим
«поддержка» их не открывает (api_routes.account), у админа с приложением для кодов нужен код в этой сессии.

Правила (docs/decisions, Issue #889):
- пароль задается только при подтвержденной почте; super_admin пароля не имеет (вход только Яндекс ID, решение 50);
- первый пароль: только в свежей сессии (10 минут после входа, у админа с приложением от ввода кода; mfa.fresh_until);
  смена и удаление: свежая сессия или верный текущий пароль; неверный текущий пароль идет в те же пределы перебора;
- отвязка способа: только в свежей сессии и только если остается другой способ; Яндекс ID super_admin не отвязывается;
  отвязка почты стирает и пароль (он работает только вместе с почтой);
- после смены пароля и любой отвязки закрываются все прочие сеансы человека, на почту уходит уведомление;
- в журнал (platform_audit_log) пишется только действие, без адресов и паролей.
"""
import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import auth_service as svc
from echo_api import email_auth as ea
from echo_api import mfa, passwords
from echo_api.api_routes import Account, account
from echo_api.auth_routes import put_cookie
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.email_routes import LOGIN_PATH, TRUST_COOKIE, TRUST_DAYS, _ip, email_enabled, get_mailer, password_enabled
from echo_api.models import AppUser, PlatformAuditLog, UserSession, now
from echo_api.source_limit import sessions as known_sessions

router = APIRouter()


def _iso(value):
    return None if value is None else value.isoformat()


def _fresh(db: Session, acc: Account):
    return mfa.fresh_until(db, acc.user, acc.session)


def _audit(db: Session, user: AppUser, action: str, **detail):
    db.add(PlatformAuditLog(actor_user_id=user.id, actor_role=user.platform_role, action=action,
                            object_id=str(user.id), detail=detail or None))


def _notify(tasks: BackgroundTasks, sender, settings: Settings, email: str | None, template: str):
    if email and email_enabled(settings):
        tasks.add_task(ea.send_notice, sender, template, email, settings.app_origin)


def _err(code: str, status: int, **extra):
    return JSONResponse({"error": code, **extra}, status_code=status)


@router.get("/api/account/login-methods")
def login_methods(acc: Account = Depends(account), db: Session = Depends(get_db),
                  settings: Settings = Depends(get_settings)):
    """Способы входа человека для экрана настроек. fresh_until: до какого времени можно привязывать, отвязывать и
    задавать пароль без текущего пароля (null: нужен новый вход)."""
    user = acc.user
    owner = user.platform_role == "super_admin"
    has_yandex, has_email = user.yandex_uid is not None, user.email is not None
    fresh = _fresh(db, acc)
    return {
        "yandex": {"linked": has_yandex, "login": user.yandex_login},
        "email": {"address": user.email},
        "password": {"set": passwords.has_password(db, user.id), "set_at": _iso(passwords.set_at(db, user.id))},
        "available": {"email": email_enabled(settings), "password": password_enabled(settings) and not owner},
        # админ задает пароль только при подключенном приложении для кодов (решение 900)
        "password_needs_totp": _needs_totp(db, user),
        "fresh_until": _iso(fresh),
        # отвязать можно, если остается другой способ входа; владелец платформы входит только Яндекс ID
        "can_unlink": {"yandex": has_yandex and has_email and not owner, "email": has_email and has_yandex},
    }


class PasswordBody(BaseModel):
    password: StrictStr
    current_password: StrictStr | None = None


class CurrentPasswordBody(BaseModel):
    current_password: StrictStr | None = None


def _proof(db: Session, acc: Account, request: Request, current_password: str | None):
    """Право менять пароль, если он уже есть: свежая сессия или верный текущий пароль. None: можно; иначе ответ."""
    if current_password:
        try:
            mac, iph = passwords.check_limits(db, acc.user.email, _ip(request), False)
            ok = passwords.matches(db, acc.user, current_password)
        except passwords.RateLimited as e:
            return _err("rate_limited", 429, retry_after=e.retry_after)
        except passwords.Busy:
            return _err("busy", 503, retry_after=5)
        if not ok:
            passwords.failed(db, mac, iph)
            db.commit()
            return _err("bad_password", 400)
        return None
    if _fresh(db, acc) is None:
        return _err("reauth_required", 403)
    return None


@router.post("/api/account/password")
def set_password(body: PasswordBody, request: Request, tasks: BackgroundTasks, acc: Account = Depends(account),
                 db: Session = Depends(get_db), settings: Settings = Depends(get_settings), sender=Depends(get_mailer)):
    """Задать или сменить пароль. Первый пароль: только в свежей сессии. Остальные сеансы закрываются."""
    user = acc.user
    if not password_enabled(settings):
        return _err("password_login_disabled", 404)
    if user.platform_role == "super_admin":
        return _err("use_yandex", 403)
    if user.email is None:
        return _err("email_required", 409)
    if _needs_totp(db, user):
        return _err("admin_needs_totp", 403)
    weak = passwords.weakness(body.password, user.email)
    if weak is not None:
        return _err(weak, 422, min_length=passwords.MIN_LEN, max_length=passwords.MAX_LEN)
    had = passwords.has_password(db, user.id)
    if had:
        if (denied := _proof(db, acc, request, body.current_password)) is not None:
            return denied
    elif _fresh(db, acc) is None:
        return _err("reauth_required", 403)
    # строка человека FOR UPDATE до записи и закрытия сеансов: вход паролем, идущий сейчас, либо уже выдал сеанс
    # (его закроет end_user_sessions), либо увидит новую версию в passwords.still_current (решение 900)
    _locked_user(db, user.id)
    try:
        passwords.store(db, user, body.password)
    except passwords.Busy:
        db.rollback()
        return _err("busy", 503, retry_after=5)
    passwords.clear(db, user.email)
    ended = svc.end_user_sessions(db, user.id, keep_session_id=acc.session.id)
    _audit(db, user, "account.password_changed" if had else "account.password_set", sessions_ended=ended)
    db.commit()
    _notify(tasks, sender, settings, user.email, "password_changed" if had else "password_set")
    response = JSONResponse({"ok": True, "sessions_ended": ended})
    # cookie доверия выдается заново: прежние, выданные до смены, предел адреса больше не снимают (решение 900)
    put_cookie(response, TRUST_COOKIE, ea.trust_token(user.email), settings, LOGIN_PATH, TRUST_DAYS * 86400)
    return response


@router.post("/api/account/password/remove")
def remove_password(body: CurrentPasswordBody, request: Request, tasks: BackgroundTasks,
                    acc: Account = Depends(account), db: Session = Depends(get_db),
                    settings: Settings = Depends(get_settings), sender=Depends(get_mailer)):
    """Убрать пароль: дальше вход по коду из письма или Яндекс ID. Остальные сеансы закрываются."""
    user = acc.user
    if not passwords.has_password(db, user.id):
        return _err("no_password", 409)
    if (denied := _proof(db, acc, request, body.current_password)) is not None:
        return denied
    _locked_user(db, user.id)  # как в set_password: гонка со входом паролем
    passwords.remove(db, user.id)
    ended = svc.end_user_sessions(db, user.id, keep_session_id=acc.session.id)
    _audit(db, user, "account.password_removed", sessions_ended=ended)
    db.commit()
    _notify(tasks, sender, settings, user.email, "password_removed")
    return {"ok": True, "sessions_ended": ended}


def _needs_totp(db: Session, user) -> bool:
    return user.platform_role == "admin" and not mfa.enrolled(mfa._row(db, user.id))


def _locked_user(db: Session, user_id) -> AppUser | None:
    return db.scalar(select(AppUser).where(AppUser.id == user_id).with_for_update()
                     .execution_options(populate_existing=True))


@router.post("/api/account/yandex/unlink")
def unlink_yandex(tasks: BackgroundTasks, acc: Account = Depends(account), db: Session = Depends(get_db),
                  settings: Settings = Depends(get_settings), sender=Depends(get_mailer)):
    """Отвязать Яндекс ID от входа. Подключение Метрики и Вебмастера (отдельные токены клиента) не меняется."""
    if _fresh(db, acc) is None:
        return _err("reauth_required", 403)
    user = _locked_user(db, acc.user.id)
    if user is None or user.yandex_uid is None:
        db.rollback()
        return _err("not_linked", 409)
    if user.platform_role == "super_admin":
        db.rollback()
        return _err("use_yandex", 403)
    if user.email is None:
        db.rollback()
        return _err("last_method", 409)
    user.yandex_uid, user.yandex_login = None, None
    # адрес из Яндекс ID (решение 949) пришел от снятого способа: без источника его не держим (ПДн)
    user.yandex_email, user.yandex_email_at = None, None
    ended = svc.end_user_sessions(db, user.id, keep_session_id=acc.session.id)
    _audit(db, user, "account.yandex_unlinked", sessions_ended=ended)
    db.commit()
    _notify(tasks, sender, settings, user.email, "login_method_removed")
    return {"ok": True, "sessions_ended": ended}


@router.post("/api/account/email/unlink")
def unlink_email(tasks: BackgroundTasks, acc: Account = Depends(account), db: Session = Depends(get_db),
                 settings: Settings = Depends(get_settings), sender=Depends(get_mailer)):
    """Отвязать почту от входа. Пароль стирается вместе с ней: без почты им не войти."""
    if _fresh(db, acc) is None:
        return _err("reauth_required", 403)
    user = _locked_user(db, acc.user.id)
    if user is None or user.email is None:
        db.rollback()
        return _err("not_linked", 409)
    if user.yandex_uid is None:
        db.rollback()
        return _err("last_method", 409)
    previous = user.email
    user.email, user.email_verified_at = None, None
    had_password = passwords.remove(db, user.id)
    ended = svc.end_user_sessions(db, user.id, keep_session_id=acc.session.id)
    _audit(db, user, "account.email_unlinked", password_removed=had_password, sessions_ended=ended)
    db.commit()
    _notify(tasks, sender, settings, previous, "email_unlinked")
    return {"ok": True, "sessions_ended": ended}


class StartPageBody(BaseModel):
    # ключи знает экран (web/src/startPage.ts): незнакомый ключ он пропускает и открывает страницу по правам
    page: StrictStr | None = Field(pattern=r"^[a-z_]{1,32}$")
    model_config = {"extra": "forbid"}


@router.put("/api/account/start-page")
def set_start_page(body: StartPageBody, acc: Account = Depends(account), db: Session = Depends(get_db)):
    """Что открывать сотруднику при входе (Issue #1671). null: по открытым разделам. Прав выбор не дает."""
    if acc.user.platform_role not in ("admin", "super_admin"):
        return _err("admin_only", 403)
    acc.user.start_page = body.page
    db.commit()
    return {"start_page": body.page}


@router.get("/api/account/sessions")
def sessions(acc: Account = Depends(account), db: Session = Depends(get_db)):
    """Открытые сеансы человека: устройство, способ входа, начало и последняя активность. Токенов в ответе нет."""
    rows = db.scalars(select(UserSession).where(UserSession.user_id == acc.user.id, UserSession.expires_at > now())
                      .order_by(UserSession.last_seen_at.desc())).all()
    items = [{
        "id": str(row.id),
        "current": row.id == acc.session.id,
        "method": row.method,
        "device": row.device,
        "created_at": _iso(row.created_at),
        "last_seen_at": _iso(row.last_seen_at),
    } for row in rows]
    items.sort(key=lambda x: not x["current"])  # текущий первым, остальные по последней активности
    return {"sessions": items}


@router.post("/api/account/sessions/{session_id}/end")
def end_session(session_id: str, acc: Account = Depends(account), db: Session = Depends(get_db)):
    """Завершить один чужой сеанс человека (свой: «Выйти»). Чужой или несуществующий id: 404."""
    try:
        sid = uuid.UUID(session_id)
    except ValueError:
        return _err("not_found", 404)
    if sid == acc.session.id:
        return _err("current_session", 409)
    row = db.scalar(select(UserSession).where(UserSession.id == sid, UserSession.user_id == acc.user.id))
    if row is None:
        return _err("not_found", 404)
    token_hash = bytes(row.token_hash)
    db.delete(row)
    _audit(db, acc.user, "account.session_ended")
    db.commit()
    known_sessions.forget_hash(token_hash)  # приоритет в ограничителе снимается сразу (Issue #715)
    return {"ok": True}
