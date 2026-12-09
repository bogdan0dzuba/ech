"""Пароль как второй способ входа по почте, параллельно с кодом из письма (решение 50, выбор владельца 09.12).

Инварианты (тесты app/tests/test_password_login.py):
- в базе только Argon2id в формате PHC (m=19 МиБ, t=2, p=1, соль 16 байт: рекомендация OWASP); пароль нигде не
  пишется и не возвращается;
- задать пароль можно только после кода из письма (регистрация, восстановление) или в настройках (текущий пароль,
  а если пароля нет, свежий вход не старше 10 минут); любая смена закрывает все другие сеансы человека;
- ответ входа один и тот же (401 bad_credentials) для неизвестного адреса, аккаунта без пароля и неверного пароля,
  и время ответа выровнено проверкой фиктивного хеша;
- неудачи считаются по паре (адрес, IP), по адресу и по IP; чужие неудачи с другого IP не блокируют человека, пока
  не набран суточный потолок адреса (50, подбор с многих IP): тогда пароль закрыт для всех, а вход кодом работает.
"""
import logging
import os
from datetime import timedelta

from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from echo_api.email_auth import RateLimited, ip_hash
from echo_api.models import AppUser, PasswordFailure, UserSession, now

MIN_LEN, MAX_LEN = 8, 128
MEMORY_KIB, ITERATIONS, LANES = 19 * 1024, 2, 1
PAIR_LIMIT = (timedelta(minutes=15), 10)
EMAIL_LIMIT = (timedelta(days=1), 50)
IP_LIMIT = (timedelta(hours=1), 50)
KEEP_ROWS = timedelta(days=1)

log = logging.getLogger("echo_api.passwords")


def _kdf() -> Argon2id:
    return Argon2id(salt=os.urandom(16), length=32, iterations=ITERATIONS, lanes=LANES, memory_cost=MEMORY_KIB)


def hash_password(password: str) -> str:
    return _kdf().derive_phc_encoded(password.encode("utf-8"))


_DUMMY = hash_password("echo-dummy-password-for-timing")


def verify_password(password, phc: str | None) -> bool:
    """Проверка с постоянной работой: без хеша проверяется фиктивный, чтобы время не выдавало аккаунт."""
    target = phc or _DUMMY
    try:
        Argon2id.verify_phc_encoded(str(password).encode("utf-8"), target)
        ok = True
    except (InvalidKey, ValueError, TypeError):
        ok = False
    return ok and phc is not None


def weak(password, email: str | None = None) -> bool:
    """Пароль от 8 до 128 символов, не из одних пробелов и не совпадает с адресом или его частью до @."""
    if not isinstance(password, str) or not MIN_LEN <= len(password) <= MAX_LEN or not password.strip():
        return True
    if email:
        low = password.strip().lower()
        if low in (email.lower(), email.lower().split("@", 1)[0]):
            return True
    return False


def _lock(db: Session, email: str):
    """Проверки пароля по одному адресу идут по очереди: параллельные запросы не обходят лимит."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": "password:" + email})


def _wait(db: Session, where, limit, current) -> int | None:
    window, most = limit
    rows = db.scalars(
        select(PasswordFailure.created_at)
        .where(*where, PasswordFailure.created_at > current - window)
        .order_by(PasswordFailure.created_at)
    ).all()
    if len(rows) >= most:
        return int((rows[len(rows) - most] + window - current).total_seconds()) + 1
    return None


def check_limits(db: Session, email: str, ip: str | None):
    """Взять блокировку адреса и проверить лимиты неудач. Бросает RateLimited. Транзакция остается открытой."""
    current = now()
    _lock(db, email)
    db.execute(delete(PasswordFailure).where(PasswordFailure.created_at < current - KEEP_ROWS))
    iph = ip_hash(ip)
    wait = _wait(db, (PasswordFailure.email == email, PasswordFailure.ip_hash == iph), PAIR_LIMIT, current)
    if wait is None:
        wait = _wait(db, (PasswordFailure.email == email,), EMAIL_LIMIT, current)
        if wait is not None:
            # потолок на адрес набран (подбор с многих IP): пароль по этому адресу закрыт до суток для всех,
            # человек входит кодом из письма; это сознательный размен: иначе ботнет подбирал бы без предела
            log.warning("Потолок неудачных паролей на адрес за сутки (возможен подбор): адрес %s",
                        ip_hash(email).hex()[:8])
    if wait is None:
        wait = _wait(db, (PasswordFailure.ip_hash == iph,), IP_LIMIT, current)
    if wait is not None:
        db.commit()
        raise RateLimited(wait)


def record_failure(db: Session, email: str, ip: str | None):
    db.add(PasswordFailure(email=email, ip_hash=ip_hash(ip)))
    db.commit()


def clear_pair(db: Session, email: str, ip: str | None):
    """Успешный вход снимает неудачи этой пары (адрес, IP), чужие неудачи с других IP остаются."""
    db.execute(delete(PasswordFailure).where(PasswordFailure.email == email,
                                             PasswordFailure.ip_hash == ip_hash(ip)))


def login(db: Session, email: str, password, ip: str | None) -> AppUser | None:
    """Вход по паролю: человек или None (одинаково для всех причин). RateLimited при превышении лимита."""
    check_limits(db, email, ip)
    user = db.scalar(select(AppUser).where(AppUser.email == email))
    if not verify_password(password, user.password_hash if user is not None else None):
        record_failure(db, email, ip)
        return None
    clear_pair(db, email, ip)
    return user


def clear_email(db: Session, email: str):
    """Пароль сменен после подтверждения владения (код или текущий пароль): прежние неудачи адреса снимаются."""
    db.execute(delete(PasswordFailure).where(PasswordFailure.email == email))


def set_password(db: Session, user: AppUser, password_hash: str, keep_session_id=None):
    """Задать пароль и закрыть все сеансы человека, кроме keep_session_id. Коммит делает вызывающий."""
    user.password_hash, user.password_changed_at = password_hash, now()
    query = delete(UserSession).where(UserSession.user_id == user.id)
    if keep_session_id is not None:
        query = query.where(UserSession.id != keep_session_id)
    db.execute(query)


def failures(db: Session, email: str) -> int:
    return db.scalar(select(func.count()).select_from(PasswordFailure).where(PasswordFailure.email == email))
