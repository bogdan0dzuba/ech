"""Шифрование токенов клиентов: AES-256-GCM, ключ TOKEN_ENC_KEY только из окружения (не из базы и не из репозитория).

Формат: байт версии 1 + nonce 12 байт + шифртекст с тегом. В AAD вносятся клиент, сервис и поле: шифртекст
нельзя перенести в чужую строку. Нет ключа или он неверный: отказ, пустой ключ не подставляется.
"""
import base64
import binascii
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VERSION = b"\x01"


class CryptoError(RuntimeError):
    """Сообщение без значений ключа и токенов."""


def _key() -> bytes:
    raw = os.environ.get("TOKEN_ENC_KEY", "")
    try:
        key = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)) if raw else b""
    except (binascii.Error, ValueError):
        key = b""
    if len(key) != 32:
        raise CryptoError("TOKEN_ENC_KEY не задан или не 32 байта в base64url")
    return key


def _aad(client_id, provider, field) -> bytes:
    return ("%s|%s|%s" % (client_id, provider, field)).encode()


def encrypt(plain: str, client_id, provider: str, field: str) -> bytes:
    nonce = os.urandom(12)
    return VERSION + nonce + AESGCM(_key()).encrypt(nonce, plain.encode(), _aad(client_id, provider, field))


def decrypt(blob: bytes, client_id, provider: str, field: str) -> str:
    if not blob or blob[:1] != VERSION or len(blob) < 30:
        raise CryptoError("Неверный формат зашифрованного значения")
    try:
        return AESGCM(_key()).decrypt(blob[1:13], blob[13:], _aad(client_id, provider, field)).decode()
    except (InvalidTag, UnicodeDecodeError):
        raise CryptoError("Не удалось расшифровать значение") from None


def generate_key() -> str:
    """Новый ключ для разовой выдачи на сервере (печатать только в закрытый файл, не в журнал)."""
    return base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")
