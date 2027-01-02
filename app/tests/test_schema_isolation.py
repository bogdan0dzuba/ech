"""Каждая таблица приложения принадлежит клиенту (client_id NOT NULL) или явно названа платформенной."""
from echo_api import models  # noqa: F401
from echo_api.database import Base
from echo_api.finance import models as finance_models  # noqa: F401
from echo_api.finance.models import FINANCE_TABLES

FINANCE_SCHEMA = "finance"  # финансы компании: схема исключается по имени схемы, не по префиксу (ADMIN.md, раздел 3)

# Платформенные таблицы: люди, сессии, согласия, служебное. Новая таблица сюда попадает только решением в PR.
PLATFORM_TABLES = {
    "client", "app_user", "user_session", "user_totp", "oauth_nonce", "consent",
    "vk_reader_key",  # сервисный ключ ВКонтакте для отчета продаж (решение 1661)
    "threads_app",  # приложение Echo AI в Meta для Threads (Issue #1133)
    "platform_secret", "platform_audit_log",  # ключи и журнал компании, не клиента (решение 48)
    "team_alert_chat",  # чат оповещений команды, не клиента (решение 1228)
    "bank_feed", "bank_income_seen",  # счет самой компании: токен, чат, sha256 показанных операций (Issue #1595)
    "staff_chat", "staff_audit_send",  # чат сотрудника и его просьбы об отчете по сайту потенциального клиента
    "access_grant", "platform_setting", "admin_access",  # допуск регистрации и приглашения админов (решение 52)
    "email_challenge",  # коды входа по почте до появления аккаунта (решение 50)
    "user_password", "password_attempt",  # пароль человека и неверные попытки по HMAC адреса и IP (решение 900)
    "sales_event", "sales_note", "audit_proposal", "audit_mail",  # Только сотрудники. Срок и доступ ограничены заявкой.
    "audit_report", "audit_hit",  # аудит с лендинга: посетитель без аккаунта, client_id пуст (решение 59)
    "deletion_request",  # заявки на удаление: client_id обнуляется вместе с клиентом, запись остается (решение 79)
    "brief_export",  # журнал копий брифа вне России: переживает удаление клиента по client_ref, как заявка (решение 87)
    "notify_tg_update",  # принятые update_id Telegram: ключ идемпотентности webhook, не данные клиента (решение 51)
    "ai_bot_collector",  # состояние службы echo-ai-bots: одна строка на платформу, данных клиента нет (решение 152)
    "service_plan",  # справочник тарифов компании; пакет клиента service_package с client_id (решение 145)
    "publisher_guard",  # опознание базы и запрет публикатора после восстановления: один на платформу (решение 86)
    "ai_probe_spend_past",  # расходы замеров удаленных клиентов по дням, без клиента (Issue #627)
    "restore_unaccepted",  # статьи, не принятые импортом во время запрета: только sha256 имени (Issue #622)
    "job_health",  # получаются ли фоновые работы сервера: строка на работу (Issue #1635)
    "content_import_mark",  # последний полный импорт статей по источнику (release, ext): один на платформу (Issue #622)
}


def test_every_table_is_client_scoped_or_explicitly_platform():
    unscoped = []
    for name, table in Base.metadata.tables.items():
        if name in PLATFORM_TABLES or table.schema == FINANCE_SCHEMA:
            continue
        col = table.columns.get("client_id")
        if col is None or col.nullable:
            unscoped.append(name)
    assert unscoped == [], "таблицы без client_id NOT NULL: %s" % unscoped


def test_platform_list_has_no_stale_names():
    assert PLATFORM_TABLES <= set(Base.metadata.tables)


def test_finance_exemption_is_by_schema_not_by_name():
    """Таблица с именем fin_* в схеме public не освобождается от client_id; освобождены только таблицы схемы finance."""
    fin = [t for t in Base.metadata.tables.values() if t.schema == FINANCE_SCHEMA]
    assert fin and {t.name for t in fin} == set(FINANCE_TABLES)  # fin_* и client_payment (Issue #93)
    assert not [n for n in Base.metadata.tables if n.startswith("fin_")]  # в public таких таблиц нет
    assert not [n for n in PLATFORM_TABLES if n.startswith("fin")]  # и в список платформенных они не вписаны
