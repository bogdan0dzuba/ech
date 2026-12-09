"""Настройки из окружения. Секреты здесь не хранятся: ключи читает yandex_oauth (secrets.env на сервере)."""
import os
from dataclasses import dataclass

CONSENT_KINDS = ("pd", "offer")


def normalize_login(value: str) -> str:
    """Яндекс считает логины без учета регистра и точку равной дефису."""
    return value.strip().lower().replace(".", "-")


@dataclass(frozen=True)
class Settings:
    app_origin: str
    cookie_secure: bool
    signup: str  # open | allowlist | closed
    allowlist: frozenset
    consent_version: str
    session_days: int
    owner_login: str = ""  # Яндекс-логин владельца: его клиент называется «Echo AI» (решение 28, Issue #70)
    email_login: bool = True  # вход по коду из письма (решение 50): работает, когда настроен Postbox; off выключает


def get_settings() -> Settings:
    signup = os.getenv("ECHO_SIGNUP", "closed").strip().lower()
    if signup not in ("open", "allowlist", "closed"):
        signup = "closed"  # неверное значение не должно открывать регистрацию
    # логины Яндекса и адреса почты (с @) через запятую
    allowlist = frozenset(
        x.strip().lower() for x in os.getenv("ECHO_SIGNUP_ALLOWLIST", "").split(",") if x.strip()
    )
    version = os.getenv("ECHO_CONSENT_VERSION", "2026-12-08").strip()
    if not version or len(version) > 32 or "|" in version:
        raise ValueError("ECHO_CONSENT_VERSION: от 1 до 32 символов, без символа |")
    return Settings(
        app_origin=os.getenv("ECHO_APP_ORIGIN", "https://app.echo-ai.tech").rstrip("/"),
        cookie_secure=os.getenv("ECHO_COOKIE_SECURE", "1") != "0",
        signup=signup,
        allowlist=allowlist,
        consent_version=version,
        session_days=30,
        owner_login=normalize_login(os.getenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "")),
        email_login=os.getenv("ECHO_EMAIL_LOGIN", "on").strip().lower() != "off",
    )
