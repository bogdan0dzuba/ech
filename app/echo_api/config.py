"""Настройки из окружения. Секреты здесь не хранятся: ключи читает yandex_oauth (secrets.env на сервере)."""
import os
from dataclasses import dataclass

CONSENT_KINDS = ("pd", "offer")


@dataclass(frozen=True)
class Settings:
    app_origin: str
    cookie_secure: bool
    signup: str  # open | allowlist | closed
    allowlist: frozenset
    consent_version: str
    session_days: int


def get_settings() -> Settings:
    signup = os.getenv("ECHO_SIGNUP", "closed").strip().lower()
    if signup not in ("open", "allowlist", "closed"):
        signup = "closed"  # неверное значение не должно открывать регистрацию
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
    )
