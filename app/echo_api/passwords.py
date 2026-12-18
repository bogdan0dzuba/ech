"""Постоянный пароль для входа по почте (Issue #889). Добровольный: аккаунт им не создается, пароль задает человек,
уже подтвердивший почту кодом из письма (решение 50).

Инварианты (тесты app/tests/test_password_login.py, test_password_attacks.py):
- в базе только строка argon2id (PHC), зашифрованная TOKEN_ENC_KEY (AAD: id человека): утекшая база без ключа не дает
  перебирать пароли, а строку нельзя переложить в чужую запись; смена ключа: TOKEN_ENC_KEY_PREV и rewrap_all;
- параметры argon2id по OWASP (19 МиБ, 2 прохода, 1 поток); одновременно считается не больше HASH_SLOTS хешей, чтобы
  поток попыток не съел память и процессор службы;
- ответ и время входа одинаковы для адреса без аккаунта, без пароля и с неверным паролем: в первых двух случаях
  считается хеш-пустышка с теми же параметрами;
- неверные попытки считаются по HMAC адреса (есть аккаунт или нет) и HMAC IP: 5 за 15 минут, 10 за час, 20 за сутки на
  адрес; 30 за час и 100 за сутки на IP (IPv6 по /64). Браузер с cookie доверия этого адреса (вход по коду или паролю
  был) не упирается в предел адреса: злоумышленник не отключит человеку вход паролем; предел IP для него тот же.
  Удачный вход и новый пароль стирают неверные попытки адреса.
"""
import hashlib
import hmac
import logging
import os
import threading
import unicodedata
from datetime import timedelta

from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from sqlalchemy import delete, select, text, update
from sqlalchemy.orm import Session

from echo_api import crypto
from echo_api import email_auth as ea
from echo_api.models import AppUser, PasswordAttempt, UserPassword, now

MIN_LEN = 10
MAX_LEN = 128
# OWASP Password Storage Cheat Sheet: m=19 МиБ, t=2, p=1 (около 50-80 мс на сервере)
ARGON = {"memory_cost": 19456, "iterations": 2, "lanes": 1}
HASH_SLOTS = 2
SLOT_WAIT = 15.0
EMAIL_LIMITS = ((timedelta(minutes=15), 5), (timedelta(hours=1), 10), (timedelta(days=1), 20))
IP_LIMITS = ((timedelta(hours=1), 30), (timedelta(days=1), 100))
KEEP_ROWS = timedelta(days=1)

# Частые пароли не короче MIN_LEN (короткие и так отклоняются): их пробуют первыми.
COMMON = frozenset({
    "1234567890", "0987654321", "1111111111", "0000000000", "1234512345", "1q2w3e4r5t", "1qaz2wsx3edc",
    "qwertyuiop", "qwerty1234", "qwerty12345", "qwerty123456", "1234567890q", "q1w2e3r4t5", "asdfghjkl1",
    "password12", "password123", "password1234", "passw0rd123", "iloveyou12", "zxcvbnm123", "abcdefghij",
    "abc1234567", "1234554321", "123qweasdzxc", "123456789a", "a123456789", "123456789q", "1234qwer!@",
    "йцукенгшщз", "пароль1234", "пароль12345", "привет1234", "qazwsxedcrfv", "administrator", "echoai2026",
})

log = logging.getLogger("echo_api.passwords")
_slots = threading.BoundedSemaphore(HASH_SLOTS)
_dummy: str | None = None
_dummy_lock = threading.Lock()


class Busy(RuntimeError):
    """Все места для расчета хеша заняты дольше SLOT_WAIT: 503, попробовать позже."""


class RateLimited(RuntimeError):
    def __init__(self, retry_after: int):
        super().__init__("rate_limited")
        self.retry_after = max(1, int(retry_after))


def available() -> bool:
    """Пароли включены, если есть ключ шифрования (без него хеш нечем закрыть) и ключ HMAC попыток (OAUTH_STATE_KEY).
    Почту и Postbox проверяет вызывающий (email_routes.email_enabled): без входа по почте пароль не нужен."""
    try:
        crypto._key()
    except crypto.KeyUnavailable:
        return False
    return ea.has_key()


def normalize(password: str) -> str:
    """NFC: одна и та же буква с клавиатур разных систем дает одну строку."""
    return unicodedata.normalize("NFC", password)


def weakness(password, email: str | None) -> str | None:
    """Код отказа или None: password_short, password_long, password_weak (частый, из одного-трех знаков, содержит имя
    почты). Без требований к составу: длина важнее (NIST SP 800-63B)."""
    if not isinstance(password, str):
        return "password_short"
    pw = normalize(password)
    if len(pw) < MIN_LEN:
        return "password_short"
    if len(pw) > MAX_LEN:
        return "password_long"
    low = pw.lower()
    if low in COMMON or len(set(low)) <= 3:
        return "password_weak"
    local = (email or "").split("@", 1)[0].lower()
    if len(local) >= 4 and local in low:
        return "password_weak"
    if email and low == email.lower():
        return "password_weak"
    return None


def _argon(salt: bytes) -> Argon2id:
    return Argon2id(salt=salt, length=32, **ARGON)


def _acquire():
    if not _slots.acquire(timeout=SLOT_WAIT):
        log.warning("Расчет хеша пароля: все места заняты дольше %s с", SLOT_WAIT)
        raise Busy()


def make_hash(password: str) -> str:
    _acquire()
    try:
        return _argon(os.urandom(16)).derive_phc_encoded(normalize(password).encode())
    finally:
        _slots.release()


def _check(password: str, phc: str) -> bool:
    _acquire()
    try:
        Argon2id.verify_phc_encoded(normalize(password).encode(), phc)
        return True
    except (InvalidKey, ValueError):
        return False
    finally:
        _slots.release()


def _dummy_hash() -> str:
    global _dummy
    with _dummy_lock:
        if _dummy is None:
            _dummy = _argon(b"\0" * 16).derive_phc_encoded(b"echo-dummy-password")
        return _dummy


def burn(password) -> None:
    """Хеш-пустышка: адрес без аккаунта или без пароля отвечает за то же время, что неверный пароль."""
    _check(password if isinstance(password, str) else "", _dummy_hash())


def _current_params(phc: str) -> bool:
    want = "$m=%d,t=%d,p=%d$" % (ARGON["memory_cost"], ARGON["iterations"], ARGON["lanes"])
    return want in phc


def _seal(user_id, phc: str) -> bytes:
    return crypto.encrypt(phc, user_id, "password", "hash")


def _open(user_id, blob: bytes) -> str:
    return crypto.decrypt(blob, user_id, "password", "hash")


def has_password(db: Session, user_id) -> bool:
    return db.get(UserPassword, user_id) is not None


def set_at(db: Session, user_id):
    row = db.get(UserPassword, user_id)
    return None if row is None else row.set_at


def still_current(db: Session, user_id, email: str, version) -> bool:
    """После выдачи сеанса по паролю: пароль и почта те же, что проверены (решение 900). Берет строку человека
    FOR UPDATE, как смена и удаление пароля и отвязка почты до записи: либо смена ждет этого commit и закрывает новый
    сеанс своим end_user_sessions, либо она уже прошла, и здесь видна новая версия. Блокировка держится до commit
    вызывающего."""
    current_email = db.scalar(select(AppUser.email).where(AppUser.id == user_id).with_for_update())
    current = db.scalar(select(UserPassword.set_at).where(UserPassword.user_id == user_id))
    return current_email == email and version is not None and current == version


def store(db: Session, user: AppUser, password: str) -> None:
    """Записать новый пароль (без commit). Проверку силы делает вызывающий."""
    blob = _seal(user.id, make_hash(password))
    row = db.get(UserPassword, user.id, with_for_update=True)
    if row is None:
        db.add(UserPassword(user_id=user.id, hash_enc=blob, set_at=now()))
    else:
        row.hash_enc, row.set_at = blob, now()


def remove(db: Session, user_id) -> bool:
    """Стереть пароль (без commit). True: пароль был."""
    return db.execute(delete(UserPassword).where(UserPassword.user_id == user_id)).rowcount > 0


def matches(db: Session, user: AppUser, password) -> bool:
    """Верен ли пароль человека. Нет пароля: считается пустышка (то же время), False. Старые параметры или прежний ключ
    шифрования: после верной проверки строка пересчитывается (без commit, его делает вызывающий)."""
    row = db.get(UserPassword, user.id)
    if row is None or not isinstance(password, str) or len(password) > MAX_LEN * 4:
        burn(password if isinstance(password, str) and len(password) <= MAX_LEN * 4 else "")
        return False
    try:
        phc = _open(user.id, row.hash_enc)
    except crypto.CryptoError:
        log.error("Хеш пароля не расшифровывается (ключ TOKEN_ENC_KEY сменен без перешифровки?)")
        burn(password)
        return False
    if not _check(password, phc):
        return False
    try:
        blob = None
        if not _current_params(phc):
            blob = _seal(user.id, make_hash(password))
        elif crypto.needs_rewrap(row.hash_enc, user.id, "password", "hash"):
            blob = _seal(user.id, phc)
        if blob is not None:  # только если пароль не сменили за время проверки (иначе затерли бы новый хеш старым)
            db.execute(update(UserPassword).where(UserPassword.user_id == user.id, UserPassword.set_at == row.set_at)
                       .values(hash_enc=blob).execution_options(synchronize_session=False))
    except (crypto.CryptoError, Busy):
        pass  # пересчет не обязателен: вход по верному паролю от него не зависит
    return True


# --- пределы неверных попыток ---------------------------------------------------------------------------------------

def email_mac(email: str) -> bytes:
    return hmac.new(ea._key(), ("password-email:%s" % email).encode(), hashlib.sha256).digest()[:16]


def _lock(db: Session, mac: bytes, iph: bytes):
    """Порядок блокировок всегда адрес, затем IP (как email_auth._lock): взаимной блокировки нет."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": "password_email:" + mac.hex()})
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": "password_ip:" + iph.hex()})


def _wait(db: Session, column, value: bytes, limits, current) -> int | None:
    for window, limit in limits:
        oldest = db.scalar(
            select(PasswordAttempt.created_at)
            .where(column == value, PasswordAttempt.created_at > current - window)
            .order_by(PasswordAttempt.created_at.desc())
            .offset(limit - 1)
            .limit(1)
        )
        if oldest is not None:
            return int((oldest + window - current).total_seconds()) + 1
    return None


def check_limits(db: Session, email: str, ip: str | None, trusted: bool) -> tuple[bytes, bytes]:
    """До проверки пароля, под блокировками адреса и IP (держатся до commit вызывающего, поэтому параллельные попытки
    одного адреса идут по очереди и не проходят предел). Предел достигнут: commit и RateLimited."""
    current = now()
    mac, iph = email_mac(email), ea.ip_hash(ip)
    _lock(db, mac, iph)
    db.execute(delete(PasswordAttempt).where(PasswordAttempt.created_at < current - KEEP_ROWS))
    wait = None if trusted else _wait(db, PasswordAttempt.email_mac, mac, EMAIL_LIMITS, current)
    if wait is not None:
        log.warning("Предел неверных паролей на адрес (возможен подбор): адрес %s", mac.hex()[:8])
    if wait is None:
        wait = _wait(db, PasswordAttempt.ip_hash, iph, IP_LIMITS, current)
    if wait is not None:
        db.commit()
        raise RateLimited(wait)
    return mac, iph


def failed(db: Session, mac: bytes, iph: bytes) -> None:
    db.add(PasswordAttempt(email_mac=mac, ip_hash=iph, created_at=now()))


def clear(db: Session, email: str) -> None:
    db.execute(delete(PasswordAttempt).where(PasswordAttempt.email_mac == email_mac(email)))


def rewrap_all(db: Session) -> tuple[int, int]:
    """Перешифровка строк хеша после смены TOKEN_ENC_KEY (python -m echo_api.rewrap). Пароли при этом не нужны."""
    done = unreadable = 0
    for row in db.scalars(select(UserPassword).with_for_update()).all():
        try:
            if crypto.needs_rewrap(row.hash_enc, row.user_id, "password", "hash"):
                row.hash_enc = _seal(row.user_id, _open(row.user_id, row.hash_enc))
                done += 1
        except crypto.CryptoError:
            unreadable += 1
    db.commit()
    return done, unreadable
