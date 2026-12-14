"""Второй фактор входа админов: подключение приложения TOTP, ввод кода, коды восстановления (Issue #64).

Правило 5 docs/ADMIN.md: админ и super_admin без подтвержденного приложения-аутентификатора в админку не попадают
(роль не активна), а в каждой новой сессии сначала вводят код. «Свежий вход» для опасных действий (роли, ключи,
оплаты, режим поддержки) отсчитывается от последнего ввода кода в этой сессии: повторный ввод кода заменяет пароль,
которого у нас нет (вход через Яндекс ID или код из письма, решения 29 и 50).

Перебор закрыт блокировкой (приемка PR 325, NIST SP 800-63B 5.2.2): счетчик неверных кодов подряд сбрасывает только
верный код, блокировка его не обнуляет. Каждые MAX_FAILS ошибок ввод закрывается на растущий срок (LOCK_STEPS), верный
код в это время тоже не принимается; после HARD_LIMIT ошибок подряд ввод закрыт насовсем (blocked_at) до сброса
приложения: админу суперадмином, суперадмину командой на сервере. Все проверки одного человека идут под блокировкой
его строки (SELECT ... FOR UPDATE), поэтому два одновременных запроса не используют один код или код восстановления
дважды.
"""
import logging
import time
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from echo_api import crypto, totp
from echo_api.models import AppUser, PlatformAuditLog, UserSession, UserTotp, now

ADMIN_ROLES = ("admin", "super_admin")
FRESH = timedelta(minutes=10)  # окно опасных действий после ввода кода (ADMIN.md, правило 5)
SETUP_AFTER_LOGIN = timedelta(minutes=10)  # первое подключение только сразу после входа
PENDING_TTL = timedelta(minutes=15)  # сколько живет показанный, но не подтвержденный секрет
MAX_FAILS = 5
LOCK_STEPS = (timedelta(minutes=15), timedelta(hours=1), timedelta(hours=4))  # 5, 10, 15 ошибок подряд
HARD_LIMIT = MAX_FAILS * (len(LOCK_STEPS) + 1)  # 20 ошибок подряд: ввод закрыт до сброса (меньше 100 по NIST)
LOCK_FOR = LOCK_STEPS[0]

log = logging.getLogger("echo_api.mfa")


def _clock() -> float:
    """Время для сверки кода (отдельно, чтобы тесты сдвигали его без подмены time.time для всего процесса)."""
    return time.time()


class MfaError(Exception):
    """Ответ {"error": code, ...}. Текстов с кодами и секретами нет."""

    def __init__(self, code: str, status: int, **extra):
        super().__init__(code)
        self.code, self.status, self.extra = code, status, extra


def _aware(value):
    return value if value is None or value.tzinfo else value.replace(tzinfo=now().tzinfo)


def required(user: AppUser) -> bool:
    return user.platform_role in ADMIN_ROLES


def _row(db: Session, user_id, lock=False) -> UserTotp | None:
    q = select(UserTotp).where(UserTotp.user_id == user_id)
    if lock:
        q = q.with_for_update().execution_options(populate_existing=True)
    return db.scalar(q)


def enrolled(row: UserTotp | None) -> bool:
    return row is not None and row.confirmed_at is not None and row.secret_enc is not None


def session_verified(row: UserTotp | None, sess: UserSession) -> bool:
    """Код введен в этой сессии после подключения текущего приложения. Смена приложения или сброс суперадмином
    требуют кода заново во всех сессиях: старая отметка раньше confirmed_at не считается."""
    if not enrolled(row) or sess.mfa_at is None:
        return False
    return _aware(sess.mfa_at) >= _aware(row.confirmed_at)


def check_session(db: Session, user: AppUser, sess: UserSession) -> None:
    """Для зависимостей админки: 403 totp_setup_required (приложение не подключено) или 403 totp_required (код в
    этой сессии не введен). Клиентов (не админов) не касается."""
    if not required(user):
        return
    row = _row(db, user.id)
    if not enrolled(row):
        raise HTTPException(403, "totp_setup_required")
    if not session_verified(row, sess):
        raise HTTPException(403, "totp_required")


def session_ok(db: Session, user: AppUser, sess: UserSession) -> bool:
    """Как check_session, но без исключения: True у клиента и у админа с введенным в этой сессии кодом."""
    return not required(user) or session_verified(_row(db, user.id), sess)


def status(db: Session, user: AppUser, sess: UserSession) -> str | None:
    """Для /api/me: None у клиента, иначе setup (подключить), verify (ввести код) или ok."""
    if not required(user):
        return None
    row = _row(db, user.id)
    if not enrolled(row):
        return "setup"
    return "ok" if session_verified(row, sess) else "verify"


def fresh_until(db: Session, user: AppUser, sess: UserSession):
    """Конец окна опасных действий. С подключенным приложением: от последнего ввода кода в этой сессии (без кода
    окна нет). Без приложения (клиент): от входа, как раньше (решение 48)."""
    row = _row(db, user.id)
    if enrolled(row):
        if not session_verified(row, sess):
            return None
        until = _aware(sess.mfa_at) + FRESH
    else:
        until = _aware(sess.created_at) + FRESH
    return until if until > now() else None


def _audit(db: Session, user: AppUser, action: str, object_id=None, **detail):
    db.add(PlatformAuditLog(actor_user_id=user.id, actor_role=user.platform_role, action=action,
                            object_id=str(object_id or user.id), detail=detail or None))


def _seal(user_id, secret: str) -> bytes:
    return crypto.encrypt(secret, user_id, "totp", "secret")


def _open(user_id, blob: bytes) -> str:
    return crypto.decrypt(blob, user_id, "totp", "secret")


def _require_admin(user: AppUser):
    if not required(user):
        raise MfaError("admin_only", 403)


def _check_lock(row: UserTotp):
    if row.blocked_at is not None:
        raise MfaError("blocked", 423)
    until = _aware(row.locked_until)
    if until is not None and until > now():
        raise MfaError("locked", 429, retry_after=max(1, int((until - now()).total_seconds())))


def _fail(db: Session, user: AppUser, row: UserTotp, method: str, alert=None):
    """Неверный код: счетчик в базе (commit сразу, иначе откат запроса его потеряет). Каждые MAX_FAILS ошибок
    блокировка на растущий срок, на HARD_LIMIT ввод закрыт до сброса. Счетчик обнуляет только верный код."""
    row.failed_count = (row.failed_count or 0) + 1
    count = row.failed_count
    if count >= HARD_LIMIT:
        row.blocked_at, row.locked_until = now(), None
        _audit(db, user, "admin.mfa_blocked", method=method, failures=count)
        db.commit()
        _alert(alert, "ввод кода админа закрыт до сброса после %d неверных кодов подряд (роль %s)"
               % (count, user.platform_role))
        raise MfaError("blocked", 423)
    if count % MAX_FAILS == 0:
        lock = LOCK_STEPS[min(count // MAX_FAILS, len(LOCK_STEPS)) - 1]
        row.locked_until = now() + lock
        _audit(db, user, "admin.mfa_locked", method=method, failures=count, minutes=int(lock.total_seconds() // 60))
        db.commit()
        _alert(alert, "ввод кода админа заблокирован на %d мин после %d неверных кодов подряд (роль %s)"
               % (lock.total_seconds() // 60, count, user.platform_role))
        raise MfaError("locked", 429, retry_after=int(lock.total_seconds()))
    db.commit()
    raise MfaError("bad_code", 400, attempts_left=MAX_FAILS - count % MAX_FAILS)


def _alert(alert, text: str):
    """Оповещение владельцу в Telegram (если бот подключен) после ответа: без логинов, имен и адресов (alerts.py)."""
    if alert is not None:
        alert("Echo AI, безопасность: " + text)


def _ok(row: UserTotp):
    row.failed_count, row.locked_until = 0, None  # blocked_at сюда не доходит: _check_lock раньше


def _fresh_login(sess: UserSession) -> bool:
    return _aware(sess.created_at) + SETUP_AFTER_LOGIN > now()


def _fresh_mfa(row: UserTotp | None, sess: UserSession) -> bool:
    return session_verified(row, sess) and _aware(sess.mfa_at) + FRESH > now()


def view(db: Session, user: AppUser, sess: UserSession) -> dict:
    """Состояние для экрана: без секрета и без кодов восстановления."""
    _require_admin(user)
    row = _row(db, user.id)
    on = enrolled(row)
    fresh = fresh_until(db, user, sess)
    until = _aware(row.locked_until) if row is not None else None
    return {
        "enrolled": on,
        "session_verified": session_verified(row, sess),
        "fresh_until": fresh.isoformat() if fresh else None,
        # первое подключение только в первые 10 минут после входа, замена только после свежего кода
        "setup_allowed": _fresh_mfa(row, sess) if on else _fresh_login(sess),
        "confirmed_at": row.confirmed_at.isoformat() if on else None,
        "recovery_left": len(row.recovery or []) if on else 0,
        "locked_until": until.isoformat() if until is not None and until > now() else None,
        "blocked": row is not None and row.blocked_at is not None,
    }


def begin_setup(db: Session, user: AppUser, sess: UserSession) -> dict:
    """Новый секрет: показывается один раз (QR и строка для ручного ввода), в базе только шифртекст.

    Первое подключение: только в первые 10 минут после входа (украденная старая сессия не подключит свое
    приложение раньше владельца). Замена подключенного: только со свежим кодом от прежнего приложения (или кодом
    восстановления). Прежнее приложение действует, пока новое не подтверждено кодом.
    """
    _require_admin(user)
    row = _row(db, user.id, lock=True)
    if enrolled(row):
        if not _fresh_mfa(row, sess):
            raise MfaError("reauth_required", 403)
    elif not _fresh_login(sess):
        raise MfaError("reauth_required", 403)
    if row is not None:
        _check_lock(row)
    secret = totp.new_secret()
    blob = _seal(user.id, secret)
    if row is None:
        row = UserTotp(user_id=user.id, recovery=[], failed_count=0)
        db.add(row)
    row.pending_enc, row.pending_at = blob, now()
    db.commit()
    uri = totp.otpauth_uri(secret, "админка")
    return {"secret": secret, "otpauth_uri": uri, "qr_svg": totp.qr_svg(uri),
            "expires_in": int(PENDING_TTL.total_seconds())}


def confirm_setup(db: Session, user: AppUser, sess: UserSession, code: str, alert=None) -> dict:
    """Код из нового приложения подтверждает его: секрет становится действующим, выдаются коды восстановления
    (прежние сгорают), в этой сессии код считается введенным. Остальные сессии человека вводят код заново."""
    _require_admin(user)
    row = _row(db, user.id, lock=True)
    if row is None or row.pending_enc is None:
        raise MfaError("no_pending_setup", 409)
    _check_lock(row)
    if _aware(row.pending_at) + PENDING_TTL <= now():
        row.pending_enc, row.pending_at = None, None
        db.commit()
        raise MfaError("setup_expired", 409)
    replacing = enrolled(row)
    # повторная проверка условий begin_setup: между двумя шагами могли истечь окно входа или свежесть кода
    if (replacing and not _fresh_mfa(row, sess)) or (not replacing and not _fresh_login(sess)):
        raise MfaError("reauth_required", 403)
    secret = _open(user.id, row.pending_enc)
    step = totp.match(secret, totp.normalize(code), _clock(), None)
    if step is None:
        _fail(db, user, row, "setup", alert)
    codes = totp.new_recovery_codes()
    at = now()
    row.secret_enc, row.confirmed_at, row.last_step = row.pending_enc, at, step
    row.pending_enc, row.pending_at = None, None
    row.recovery = [totp.recovery_hash(c) for c in codes]
    _ok(row)
    sess.mfa_at = at
    _audit(db, user, "admin.totp_enroll", replaced=replacing)
    db.commit()
    # первое подключение идет по принципу «кто первый»: владелец узнает о каждом подключении (приемка PR 325)
    _alert(alert, "%s приложение для кодов (роль %s)" % ("заменено" if replacing else "подключено", user.platform_role))
    return {"recovery_codes": [totp.show_recovery(c) for c in codes]}


def verify(db: Session, user: AppUser, sess: UserSession, code: str, alert=None) -> dict:
    """Код из приложения или код восстановления (одноразовый). Успех отмечает сессию: админка открыта, окно
    опасных действий 10 минут от этого момента."""
    _require_admin(user)
    row = _row(db, user.id, lock=True)
    if not enrolled(row):
        raise MfaError("totp_setup_required", 409)
    _check_lock(row)
    value = totp.normalize(code)
    method = "recovery" if totp.is_recovery_code(value) else "totp"
    if method == "totp":
        step = totp.match(_open(user.id, row.secret_enc), value, _clock(), row.last_step)
        if step is None:
            _fail(db, user, row, method, alert)
        row.last_step = step
    else:
        digest = totp.recovery_hash(value)
        left = [h for h in (row.recovery or []) if h != digest]
        if len(left) == len(row.recovery or []):
            _fail(db, user, row, method, alert)
        row.recovery = left
    _ok(row)
    sess.mfa_at = now()
    if method == "recovery":
        _audit(db, user, "admin.mfa_recovery_used", recovery_left=len(row.recovery))
    db.commit()
    fresh = fresh_until(db, user, sess)
    return {"ok": True, "method": method, "fresh_until": fresh.isoformat() if fresh else None,
            "recovery_left": len(row.recovery or [])}


def regenerate_recovery(db: Session, user: AppUser, sess: UserSession) -> dict:
    """Новый набор кодов восстановления (прежние сгорают). Только со свежим кодом."""
    _require_admin(user)
    row = _row(db, user.id, lock=True)
    if not enrolled(row):
        raise MfaError("totp_setup_required", 409)
    if not _fresh_mfa(row, sess):
        raise MfaError("reauth_required", 403)
    codes = totp.new_recovery_codes()
    row.recovery = [totp.recovery_hash(c) for c in codes]
    _audit(db, user, "admin.totp_recovery_regenerate")
    db.commit()
    return {"recovery_codes": [totp.show_recovery(c) for c in codes]}


def reset(db: Session, target_id) -> bool:
    """Удалить приложение и коды человека (сброс суперадмином или снятие роли). Отметки кода в его сессиях
    снимаются. Без commit и без журнала: это делает вызывающий код. True, если было что удалять."""
    gone = db.execute(delete(UserTotp).where(UserTotp.user_id == target_id)).rowcount
    db.execute(update(UserSession).where(UserSession.user_id == target_id).values(mfa_at=None))
    return bool(gone)


def rewrap_all(db: Session) -> tuple[int, int]:
    """Перешифровка секретов после смены TOKEN_ENC_KEY (python -m echo_api.rewrap)."""
    done = unreadable = 0
    for row in db.scalars(select(UserTotp).with_for_update()).all():
        for field in ("secret_enc", "pending_enc"):
            blob = getattr(row, field)
            if blob is None:
                continue
            try:
                if crypto.needs_rewrap(blob, row.user_id, "totp", "secret"):
                    setattr(row, field, _seal(row.user_id, _open(row.user_id, blob)))
                    done += 1
            except crypto.CryptoError:
                unreadable += 1
    db.commit()
    return done, unreadable
