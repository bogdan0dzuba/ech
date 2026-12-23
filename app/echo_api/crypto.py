"""Шифрование токенов клиентов: AES-256-GCM, ключ TOKEN_ENC_KEY только из окружения (не из базы и не из репозитория).

Формат: байт версии 1 + nonce 12 байт + шифртекст с тегом. В AAD вносятся клиент, сервис и поле: шифртекст
нельзя перенести в чужую строку. Нет ключа или он неверный: отказ, пустой ключ не подставляется.
"""
import base64
import binascii
import os
import re

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VERSION = b"\x01"


class CryptoError(RuntimeError):
    """Сообщение без значений ключа и токенов."""


class KeyUnavailable(CryptoError):
    """Ключа нет или он неверной формы: проблема сервера, а не клиента."""


def _decode(raw: str) -> bytes:
    raw = raw.strip().replace("+", "-").replace("/", "_")  # ключ openssl rand -base64 32 тоже принимается
    if not re.fullmatch(r"[A-Za-z0-9_-]*={0,2}", raw):
        return b""  # посторонние символы (опечатка) не отбрасываются молча
    try:
        key = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)) if raw else b""
    except (binascii.Error, ValueError):
        key = b""
    return key


def _key() -> bytes:
    key = _decode(os.environ.get("TOKEN_ENC_KEY", ""))
    if len(key) != 32:
        raise KeyUnavailable("TOKEN_ENC_KEY не задан или не 32 байта в base64url")
    return key


def _previous_key():
    """Прежний ключ только для расшифровки при смене ключа (TOKEN_ENC_KEY_PREV), необязателен.

    Запрашивается лишь когда текущий ключ не подошел. Задан, но битый: KeyUnavailable (сбой настройки сервера,
    а не вина клиента).
    """
    raw = os.environ.get("TOKEN_ENC_KEY_PREV", "")
    if not raw:
        return None
    key = _decode(raw)
    if len(key) != 32:
        raise KeyUnavailable("TOKEN_ENC_KEY_PREV не 32 байта в base64url")
    return key


def _aad(client_id, provider, field) -> bytes:
    return ("%s|%s|%s" % (client_id, provider, field)).encode()


def encrypt(plain: str, client_id, provider: str, field: str) -> bytes:
    nonce = os.urandom(12)
    return VERSION + nonce + AESGCM(_key()).encrypt(nonce, plain.encode(), _aad(client_id, provider, field))


def _open(key: bytes, blob: bytes, client_id, provider: str, field: str):
    try:
        return AESGCM(key).decrypt(blob[1:13], blob[13:], _aad(client_id, provider, field)).decode()
    except (InvalidTag, UnicodeDecodeError):
        return None


def decrypt(blob: bytes, client_id, provider: str, field: str) -> str:
    """Расшифровать текущим ключом, при неудаче прежним (смена ключа). needs_rewrap() покажет, что пора заменить."""
    if not blob or blob[:1] != VERSION or len(blob) < 30:
        raise CryptoError("Неверный формат зашифрованного значения")
    plain = _open(_key(), blob, client_id, provider, field)
    if plain is None:
        previous = _previous_key()
        plain = None if previous is None else _open(previous, blob, client_id, provider, field)
    if plain is None:
        raise CryptoError("Не удалось расшифровать значение")
    return plain


def needs_rewrap(blob: bytes, client_id, provider: str, field: str) -> bool:
    """True, если значение читается только прежним ключом. Нечитаемое никаким ключом: CryptoError."""
    decrypt(blob, client_id, provider, field)
    return _open(_key(), blob, client_id, provider, field) is None


def rewrap_rows(db, rows, fields) -> tuple[int, int]:
    """После смены TOKEN_ENC_KEY: перешифровать новым ключом столбцы строк запроса rows (строки берутся под блокировку).

    fields(row): [(столбец, client_id, provider, field)], привязка та же, с какой значение шифровалось. Возвращает
    (перешифровано, нечитаемых): нечитаемое пропускается и не мешает остальным. Ключа нет: откат и KeyUnavailable."""
    done = unreadable = 0
    for row in db.scalars(rows.with_for_update()):
        for column, *bound in fields(row):
            blob = getattr(row, column)
            if blob is None:
                continue
            try:
                if needs_rewrap(blob, *bound):
                    setattr(row, column, encrypt(decrypt(blob, *bound), *bound))
                    done += 1
            except KeyUnavailable:
                db.rollback()
                raise
            except CryptoError:
                unreadable += 1
    db.commit()
    return done, unreadable


def generate_key() -> str:
    """Новый ключ для разовой выдачи на сервере (печатать только в закрытый файл, не в журнал)."""
    return base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")


def derive(label: str) -> bytes:
    """Отдельный 32-байтный ключ для задачи (HMAC-SHA256 от TOKEN_ENC_KEY и названия). Не для шифрования токенов."""
    import hashlib
    import hmac

    return hmac.new(_key(), b"derive|" + label.encode(), hashlib.sha256).digest()


# --- отдельные ключи для узких задач (файл сессии Тильды): не TOKEN_ENC_KEY ----------------------------------------
def _named_key(env_name: str):
    key = _decode(os.environ.get(env_name, ""))
    if len(key) != 32:
        raise KeyUnavailable("%s не задан или не 32 байта в base64url" % env_name)
    return key


def _named_previous(env_name: str):
    raw = os.environ.get(env_name, "")
    if not raw:
        return None
    key = _decode(raw)
    if len(key) != 32:
        raise KeyUnavailable("%s не 32 байта в base64url" % env_name)
    return key


def encrypt_with(env_name: str, plain: str, client_id, provider: str, field: str) -> bytes:
    """Как encrypt, но ключ из переменной env_name (например TILDA_SESSION_KEY). TOKEN_ENC_KEY не используется."""
    nonce = os.urandom(12)
    aes = AESGCM(_named_key(env_name))
    return VERSION + nonce + aes.encrypt(nonce, plain.encode(), _aad(client_id, provider, field))


def decrypt_with(env_name: str, prev_env_name: str, blob: bytes, client_id, provider: str, field: str) -> str:
    """Расшифровать ключом env_name, при неудаче ключом prev_env_name (смена ключа)."""
    if not blob or blob[:1] != VERSION or len(blob) < 30:
        raise CryptoError("Неверный формат зашифрованного значения")
    plain = _open(_named_key(env_name), blob, client_id, provider, field)
    if plain is None:
        previous = _named_previous(prev_env_name)
        plain = None if previous is None else _open(previous, blob, client_id, provider, field)
    if plain is None:
        raise CryptoError("Не удалось расшифровать значение")
    return plain


def same_key_value(env_a: str, env_b: str) -> bool:
    """True, если обе переменные заданы и содержат один и тот же ключ (отдельный ключ не должен совпадать с общим)."""
    a, b = _decode(os.environ.get(env_a, "")), _decode(os.environ.get(env_b, ""))
    return len(a) == 32 and a == b
