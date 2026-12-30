"""Строка в каждой таблице базы для каждого владельца данных: полный прогон удаления (test_client_delete_full.py).

Значения строит из описания таблицы, а не из списка: новая таблица или колонка попадает в прогон сама. Во всех текстах,
массивах и JSON лежит метка владельца, поэтому после удаления след клиента виден поиском метки по всей базе. Колонки
с правилами CHECK, которые нельзя угадать, перечислены в SET; если новая таблица не вставляется, добавьте ее туда."""
import re
import uuid
import zlib
from datetime import UTC, date, datetime

from sqlalchemy import ARRAY, JSON, CheckConstraint, insert
from sqlalchemy import types as sqltypes

from echo_api.database import Base

WHEN = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)  # понедельник: недельные таблицы требуют начала недели
MONTH = date(2026, 12, 1)
NULL = object()  # колонка остается пустой: этого требует правило таблицы

_IN = re.compile(r"\b(\w+) IN \('([^']*)'")


def client_id(mark: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_OID, "%s.client.id" % mark)


def _ref(mark):
    return str(client_id(mark))


def _slug(mark):
    return "%s-client-slug" % mark


def _email(mark):
    return "%s@example.com" % mark


# таблица -> колонка -> значение (или функция от метки владельца)
SET: dict[str, dict] = {
    "ai_bot_collector": {"id": 1}, "threads_app": {"id": 1}, "vk_reader_key": {"id": 1}, "publisher_guard": {"id": 1},
    "bank_feed": {"name": "bank"}, "team_alert_chat": {"name": "team"},
    "finance.fin_account": {"currency": "RUB"}, "finance.fin_transaction": {"currency": "RUB"},
    "finance.client_payment": {"currency": "RUB"},
    "finance.fin_import": {"sha256": lambda m: "%064x" % number(m), "format_profile": "tbank"},
    "finance.site_cost": {"currency": "RUB", "kind": "generation"},
    "finance.fin_balance_check": {"statement_balance_minor": 1, "computed_minor": 1, "diff_minor": 0},
    "finance.organization_link": {"ended_at": NULL},
    "app_user": {"email": _email, "yandex_email": _email, "platform_role": "client"},
    "client": {"slug": _slug, "contact_email": _email, "status": "active", "test_tag": "training"},
    "email_challenge": {"purpose": "link", "email": _email},
    "access_grant": {"kind": "client_invite", "identity": lambda m: "email:" + _email(m), "used_at": NULL,
                     "invited_client_id": client_id, "package_kind": "paid", "start_mode": "date", "trial_days": NULL},
    # коды программы, а не данные клиента: попадают в акт как есть
    "consent": {"version": "2026-12-01"},
    "audit_log": {"action": "brief.save", "actor_role": "client"},
    # ссылки на клиента без внешнего ключа
    "brief_export": {"client_ref": _ref, "path": lambda m: "content/%s/brief-public.md" % _slug(m), "fields": ["name"],
                     "sha": "a" * 40},
    "platform_audit_log": {"object_id": _ref, "action": "client.test", "actor_role": "admin"},
    "ai_panel": {"status": "approved"},
    "site_edit": {"field": "title", "link": NULL, "body": NULL, "retire": NULL},
    "deletion_request": {"client_ref": _ref, "status": "approved", "executed_at": NULL, "revoked_at": NULL,
                         "revoke_state": NULL},
    # состояния «все собрано»: вместе с данными ошибки быть не может
    **{name: {"status": "ok", "error": NULL} for name in (
        "article_day", "article_reading_week", "article_window", "site_metric", "site_speed_run", "site_traffic_state",
        "wm_snapshot", "site_page_window", "article_result")},
    "index_gate": {"min_pages": 5},
    "monthly_report_part": {"part": "traffic"},
    "weekly_report_part": {"part": "traffic"},
    "weekly_signal": {"rule": "traffic", "system": "yandex", "google": False},
    "notify_chat": {"kinds": ["published"], "chat_type": "group"},
    "page_trial": {"status": "done", "result": "helped"},
    "repo_access": {"status": "active", "method": "token", "installation_id": NULL, "repository_id": NULL},
    "repo_blob_approval": {"blob_sha": "a" * 40, "base_sha": "b" * 40, "state": "approved"},
    "site": {"tilda_project_id": NULL, "tilda_feed_url": NULL, "blog_place": "path"},
    "site_baseline": {"control_reason": NULL, "sealed_at": NULL, "sealed_role": NULL, "sealed_by": NULL},
    "site_baseline_item": {"status": "ok", "reason": NULL},
    "site_setup": {"needs": lambda m: [{"mark": m}]},
    "site_traffic_day": {"bucket": "search_yandex", "system": ""},
    "tg_channel": {"chat_id": lambda m: "-%d" % number(m, "chat"), "status": "active", "found_chat_id": NULL,
                   "found_at": NULL, "found_title": NULL},
    "article_reading_page": {"users": 5, "recirculated": 1},
    "article_variant": {"channel": "tg"},
    "publication": {"channel": "tg"},
    "sales_event": {"result": "declined", "reason": "budget"},
    "ai_brand_alias": {"kind": "competitor_name"},
    "ai_panel_question": {"question_key": "q-1"},
    "ai_probe_run": {"mode": "live"},
    "ai_probe_answer": {"text_purged_at": NULL},
    "connection": {"provider": "yandex"},
    "ai_probe_spend": {"outcome": "answered", "actual_kop": 700, "reserved_kop": 900, "system": "alice"},
}


def tables():
    return list(Base.metadata.sorted_tables)


def number(mark: str, salt: str = "") -> int:
    return zlib.crc32((mark + salt).encode()) % 10**8 + 10**8


def _choices(table) -> dict:
    out = {}
    for c in sorted(table.constraints, key=lambda c: str(c.name)):
        if isinstance(c, CheckConstraint):
            for name, first in _IN.findall(str(c.sqltext)):
                out.setdefault(name, first)
    return out


def _text(column, mark: str) -> str:
    """Метка в начале, чтобы предел длины ее не отрезал; уникальна для колонки."""
    value = "%s-%s-%s" % (mark, column.table.name, column.name)
    size = getattr(column.type, "length", None)
    return value if size is None or len(value) <= size else ("%s-%d" % (mark, number(column.name)))[:size]


def _value(column, mark: str, choices: dict):
    t = column.type
    if isinstance(t, sqltypes.TypeDecorator):
        t = t.impl_instance
    if column.name in choices:
        return choices[column.name]
    if isinstance(t, sqltypes.Uuid):
        return uuid.uuid5(uuid.NAMESPACE_OID, "%s.%s.%s" % (mark, column.table.fullname, column.name))
    if isinstance(t, sqltypes.Boolean):
        return False
    if isinstance(t, sqltypes.SmallInteger):
        return 1
    if isinstance(t, sqltypes.BigInteger):
        return number(mark, column.name)
    if isinstance(t, sqltypes.Integer):
        return number(mark, column.name) if column.primary_key or column.unique else 1
    if isinstance(t, (sqltypes.Numeric, sqltypes.Float)):
        return 1
    if isinstance(t, sqltypes.DateTime):
        return WHEN
    if isinstance(t, sqltypes.Date):
        return MONTH if "month" in column.name else WHEN.date()
    if isinstance(t, ARRAY):
        return [_text(column, mark)]
    if isinstance(t, JSON):
        return {"mark": _text(column, mark)}
    if isinstance(t, sqltypes.LargeBinary):
        return (mark + column.name).encode().ljust(32, b"-")[:32]
    if isinstance(t, sqltypes.String):
        return _text(column, mark)
    raise AssertionError("нет значения для %s %r" % (column, t))


def row(table, mark: str, parents: dict) -> dict:
    """Значения строки. parents: полное имя таблицы -> строка того же владельца (для ссылок)."""
    choices, forced, out = _choices(table), SET.get(table.fullname, {}), {}
    for column in table.columns:
        fks = [fk for fk in column.foreign_keys if fk.column.table is not table]
        if column.name in forced:
            value = forced[column.name]
            value = value(mark) if callable(value) else value
            if value is not NULL:
                out[column.name] = value
        elif fks:
            for fk in fks:
                parent = parents.get(fk.column.table.fullname)
                if parent is not None:
                    out[column.name] = parent[fk.column.name]
        elif column.foreign_keys:
            continue  # ссылка на свою же таблицу
        elif column.name == "client_id" and "client" in parents:
            out[column.name] = parents["client"]["id"]
        else:
            out[column.name] = _value(column, mark, choices)
    return out


def fill(conn, mark: str, skip=(), parents: dict | None = None) -> dict:
    """По строке в каждой таблице, кроме skip. Возвращает вставленное: имя таблицы -> строка."""
    made = dict(parents or {})
    for table in tables():
        if table.fullname in skip:
            continue
        values = row(table, mark, made)
        made[table.fullname] = dict(conn.execute(insert(table).values(values).returning(*table.c)).mappings().one())
    return made


__all__ = ["MONTH", "NULL", "SET", "WHEN", "fill", "number", "row", "tables"]
