"""Коды из письма для входа по почте и для привязки почты к аккаунту (решение 50). Пароля нет.

Инварианты (тесты app/tests/test_email_login.py):
- в базе нет ни кода, ни cookie потока: только sha256 cookie и HMAC кода (ключ OAUTH_STATE_KEY, с id строки);
- код вводится в том же браузере, где запрошен (cookie потока), действует 15 минут, один раз, не больше 5 попыток;
- лимиты частоты считаются по строкам этой таблицы под блокировкой адреса и IP: на пару (адрес, IP) раз в минуту,
  3 за 15 минут, 10 в сутки (это и есть бюджет человека); на адрес от всех IP 30 в сутки (потолок подбора:
  30 кодов по 5 попыток); на IP 20 в час и 60 в сутки (спам писем). Чужой запрос кода не гасит код человека,
  и пока злоумышленник сидит на одном IP, он не исчерпает лимит пары (адрес, IP) человека;
- ответ на запрос кода не зависит от того, есть ли аккаунт с этим адресом (решает вызывающий код, а письмо уходит
  после ответа).
"""
import hashlib
import hmac
import logging
import secrets
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session

from echo_api import mail
from echo_api import yandex_oauth as y
from echo_api.models import EmailChallenge, now

CODE_TTL = timedelta(minutes=15)
RESEND_AFTER = timedelta(seconds=60)
MAX_ATTEMPTS = 5
KEEP_ROWS = timedelta(days=1)
# (окно, предел) по адресу и по IP; пределы на IP шире: за одним IP бывает офис или мобильный оператор
PAIR_LIMITS = ((timedelta(minutes=15), 3), (timedelta(days=1), 10))
EMAIL_DAY_LIMIT = (timedelta(days=1), 30)
IP_LIMITS = ((timedelta(hours=1), 20), (timedelta(days=1), 60))
CODE_DIGITS = 6

log = logging.getLogger("echo_api.email_auth")


class RateLimited(RuntimeError):
    def __init__(self, retry_after: int):
        super().__init__("rate_limited")
        self.retry_after = max(1, int(retry_after))


class CodeError(RuntimeError):
    """code: bad_code (attempts_left > 0) или code_expired (нужно запросить новый код)."""

    def __init__(self, code: str, attempts_left: int = 0):
        super().__init__(code)
        self.code, self.attempts_left = code, attempts_left


@dataclass(frozen=True)
class Started:
    flow: str  # значение cookie потока
    code: str  # уходит только в письмо


def normalize_email(value) -> str | None:
    """Адрес в нижнем регистре или None. Точки и плюс в имени не трогаем: это разные ящики у разных почт."""
    if not isinstance(value, str):
        return None
    email = value.strip().lower()
    return email if mail.valid_address(email) else None


def _sha(raw: str) -> bytes:
    return hashlib.sha256(raw.encode()).digest()


def _key() -> bytes:
    """Ключ OAUTH_STATE_KEY: без него код из 6 цифр по утекшей базе подбирался бы перебором за секунды. Без ключа вход
    по почте выключен (email_routes.email_enabled), сюда не доходит."""
    return y.state_key()


def has_key() -> bool:
    try:
        _key()
    except y.OAuthError:
        return False
    return True


def _code_hash(challenge_id, code: str) -> bytes:
    return hmac.new(_key(), ("code:%s:%s" % (challenge_id, code)).encode(), hashlib.sha256).digest()


def ip_hash(ip: str | None) -> bytes:
    """IP в базе не храним: HMAC, 16 байт, только для лимитов."""
    return hmac.new(_key(), ("ip:%s" % (ip or "-")).encode(), hashlib.sha256).digest()[:16]


def _lock(db: Session, email: str, iph: bytes):
    """Запросы по одному адресу и с одного IP идут по очереди: иначе параллельные запросы прошли бы лимит.
    Порядок блокировок всегда адрес, затем IP: взаимной блокировки нет."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": "email_challenge:" + email})
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": "email_challenge_ip:" + iph.hex()})


def _retry_after(db: Session, where, limits, current) -> int | None:
    for window, limit in limits:
        since = current - window
        rows = db.scalars(
            select(EmailChallenge.created_at)
            .where(*where, EmailChallenge.created_at > since)
            .order_by(EmailChallenge.created_at)
        ).all()
        if len(rows) >= limit:
            return int((rows[len(rows) - limit] + window - current).total_seconds()) + 1
    return None


def start(db: Session, purpose: str, email: str, ip: str | None, consent_version=None, user_id=None) -> Started:
    """Создать код. Лимиты в описании модуля."""
    current = now()
    iph = ip_hash(ip)
    _lock(db, email, iph)
    db.execute(delete(EmailChallenge).where(EmailChallenge.created_at < current - KEEP_ROWS))
    pair = (EmailChallenge.email == email, EmailChallenge.ip_hash == iph)
    last = db.scalar(select(func.max(EmailChallenge.created_at)).where(*pair))
    if last is not None and last + RESEND_AFTER > current:
        db.commit()
        raise RateLimited((last + RESEND_AFTER - current).total_seconds() + 1)
    wait = _retry_after(db, pair, PAIR_LIMITS, current)
    if wait is None:
        wait = _retry_after(db, (EmailChallenge.email == email,), (EMAIL_DAY_LIMIT,), current)
        if wait is not None:
            log.warning("Потолок кодов на адрес за сутки (возможен подбор): адрес %s", ip_hash(email).hex()[:8])
    if wait is None:
        wait = _retry_after(db, (EmailChallenge.ip_hash == iph,), IP_LIMITS, current)
    if wait is not None:
        db.commit()
        raise RateLimited(wait)
    flow = secrets.token_urlsafe(32)
    code = "".join(secrets.choice("0123456789") for _ in range(CODE_DIGITS))
    row = EmailChallenge(
        purpose=purpose,
        email=email,
        user_id=user_id,
        flow_hash=_sha(flow),
        code_hash=b"\0" * 32,
        consent_version=consent_version,
        ip_hash=iph,
        created_at=current,
        expires_at=current + CODE_TTL,
    )
    db.add(row)
    db.flush()
    row.code_hash = _code_hash(row.id, code)
    db.commit()
    return Started(flow, code)


def attach_password(db: Session, started: Started, password_hash: str):
    """Новый пароль к только что созданному коду: хеш считается после лимитов (ea.start), а не до."""
    db.execute(update(EmailChallenge).where(EmailChallenge.flow_hash == _sha(started.flow))
               .values(password_hash=password_hash))
    db.commit()


def verify(db: Session, purpose: str, flow: str | None, code, user_id=None) -> EmailChallenge:
    """Проверить код. Возвращает погашенную строку (used_at задан и записан) или бросает CodeError.

    Попытка списывается до сравнения одним условным UPDATE: параллельные запросы не получают лишних попыток.
    Гашение тоже условное: один код дает один вход, даже если два запроса с верным кодом пришли одновременно.
    """
    if not flow:
        raise CodeError("code_expired")
    row = db.scalar(select(EmailChallenge).where(EmailChallenge.flow_hash == _sha(flow)))
    if row is None or row.purpose != purpose or row.user_id != user_id:
        raise CodeError("code_expired")
    current = now()
    attempts = db.scalar(
        update(EmailChallenge)
        .where(
            EmailChallenge.id == row.id,
            EmailChallenge.used_at.is_(None),
            EmailChallenge.expires_at > current,
            EmailChallenge.attempts < MAX_ATTEMPTS,
        )
        .values(attempts=EmailChallenge.attempts + 1)
        .returning(EmailChallenge.attempts)
    )
    db.commit()
    if attempts is None:
        raise CodeError("code_expired")
    ok = (
        isinstance(code, str)
        and len(code) == CODE_DIGITS
        and code.isascii()
        and code.isdigit()
        and hmac.compare_digest(_code_hash(row.id, code), row.code_hash)
    )
    if not ok:
        left = MAX_ATTEMPTS - attempts
        raise CodeError("bad_code" if left > 0 else "code_expired", left)
    used = db.execute(
        update(EmailChallenge)
        .where(EmailChallenge.id == row.id, EmailChallenge.used_at.is_(None))
        .values(used_at=current)
    ).rowcount
    db.commit()
    if used != 1:
        raise CodeError("code_expired")
    db.refresh(row)
    return row


def send_code(sender, template: str, email: str, code: str, app_origin: str):
    """Отправка после ответа клиенту (фоновая задача): время ответа не выдает, есть ли аккаунт. Адрес в журнал не
    пишется."""
    from echo_api import mail_templates

    subject, body = mail_templates.render(template, app_origin, code=code)
    try:
        sender(email, subject, body)
    except mail.MailError as e:
        log.error("Код входа не отправлен: %s", e)
