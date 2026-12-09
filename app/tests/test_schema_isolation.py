"""Каждая таблица приложения принадлежит клиенту (client_id NOT NULL) или явно названа платформенной."""
from echo_api import models  # noqa: F401
from echo_api.database import Base

# Платформенные таблицы: люди, сессии, согласия, служебное. Новая таблица сюда попадает только решением в PR.
PLATFORM_TABLES = {
    "client", "app_user", "user_session", "oauth_nonce", "consent",
    "platform_secret", "platform_audit_log",  # ключи и журнал компании, не клиента (решение 48)
    "access_grant", "platform_setting", "admin_access",  # допуск регистрации и приглашения админов (решение 52)
    "email_challenge",  # коды входа по почте до появления аккаунта (решение 50)
    "audit_report", "audit_hit",  # аудит с лендинга: посетитель без аккаунта, client_id пуст (решение 56)
    "notify_tg_update",  # принятые update_id Telegram: ключ идемпотентности webhook, не данные клиента (решение 51)
}


def test_every_table_is_client_scoped_or_explicitly_platform():
    unscoped = []
    for name, table in Base.metadata.tables.items():
        if name in PLATFORM_TABLES:
            continue
        col = table.columns.get("client_id")
        if col is None or col.nullable:
            unscoped.append(name)
    assert unscoped == [], "таблицы без client_id NOT NULL: %s" % unscoped


def test_platform_list_has_no_stale_names():
    assert PLATFORM_TABLES <= set(Base.metadata.tables)
