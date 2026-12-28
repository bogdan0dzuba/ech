"""Ссылка из таблицы одного клиента на строку другого отклоняется базой (Issue #638, A6-05, миграция 0166).

Связи берутся из метаданных: новая таблица клиента с простой ссылкой на другую таблицу клиента роняет тест."""
import importlib.util
import pathlib
import uuid
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.types import JSON, Boolean, Date, DateTime, LargeBinary, Numeric, String, Uuid
from test_article_scope_keys import _alembic, _tmp_db_url

from echo_api import main  # noqa: F401  регистрирует таблицы всех модулей
from echo_api.database import Base
from echo_api.finance import models as finance_models  # noqa: F401

VERSIONS = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "versions"
spec = importlib.util.spec_from_file_location("m0166", VERSIONS / "0166_client_scope_keys.py")
m0166 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m0166)

NOW = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)
# Простая ссылка без составного ключа. Причина обязательна.
EXCEPTIONS = {
    ("ai_probe_answer", "panel_id"): "панель держит ключ (run_id, client_id, panel_id) на запуск замера",
    ("ai_probe_spend", "panel_id"): "панель держит ключ (run_id, client_id, panel_id) на запуск замера",
    ("sales_event", "report_id"): "журнал заявки: клиент записан на момент события, связь заявки с клиентом меняется",
    ("client_payment", "fin_transaction_id"): "у операции банка клиент бывает пуст и назначается позже",
    ("site_cost", "fin_transaction_id"): "у операции банка клиент бывает пуст и назначается позже",
    ("lead_credit", "report_id"): "у отчета аудита клиент бывает пуст",
    ("lead_credit", "payment_id"): "остаток A6-05: клиента платежа сверяет только маршрут finance/credit_routes.py",
}


def test_every_link_between_client_tables_carries_client_id():
    loose = []
    for table in Base.metadata.tables.values():
        if "client_id" not in table.c:
            continue
        keys = list(table.foreign_key_constraints)
        for key in keys:
            parent, columns = key.referred_table, [c.name for c in key.columns]
            if parent.name == "client" or "client_id" not in parent.c or "client_id" in columns:
                continue
            scoped = any(k.referred_table is parent and "client_id" in [c.name for c in k.columns]
                         and set(columns) <= {c.name for c in k.columns} for k in keys)
            if not scoped and (table.name, columns[0]) not in EXCEPTIONS:
                loose.append((table.name, columns, parent.name))
    assert not loose, "ссылка без client_id: добавить составной ключ по образцу миграции 0166: %s" % loose


def test_delete_rule_repeats_the_old_single_key():
    """Действие в 0166 и в модели то же, что у прежнего ключа столбца: иначе удаление родителя повело бы себя иначе."""
    for table, column, parent, action in m0166.LINKS:
        rules = {}
        for key in Base.metadata.tables[table].foreign_key_constraints:
            names = {c.name for c in key.columns}
            if column in names and names <= {column, "client_id"} and key.referred_table.name == parent:
                rules[len(names)] = (key.ondelete or "NO ACTION").split(" (")[0]
        assert rules == dict.fromkeys((1, 2), action.split(" (")[0]), (table, column)


def _row(table, **given):
    """Значения обязательных столбцов без умолчания в базе; смысла в них нет, проверяется только ключ."""
    values = dict(given)
    for c in table.columns:
        if c.name in values or c.nullable or c.server_default is not None or c.autoincrement is True:
            continue
        kind = c.type
        if isinstance(kind, Uuid):
            v = uuid.uuid4()
        elif isinstance(kind, String):
            v = uuid.uuid4().hex[: kind.length or 32]
        elif isinstance(kind, DateTime):
            v = NOW
        elif isinstance(kind, Date):
            v = date(2026, 12, 28)
        elif isinstance(kind, Boolean):
            v = False
        elif isinstance(kind, LargeBinary):
            v = uuid.uuid4().bytes
        elif isinstance(kind, JSON):
            v = {}
        elif isinstance(kind, Numeric):
            v = 1
        else:
            v = 1
        values[c.name] = v
    return values


def _only(db, table, keep=None):
    """Снять у таблицы проверки и чужие ключи, чтобы отказ мог дать только проверяемый ключ (до rollback)."""
    for name in db.scalars(text("SELECT conname FROM pg_constraint WHERE conrelid = CAST(:t AS regclass)"
                                " AND contype IN ('c', 'f') AND conname IS DISTINCT FROM :k"),
                           {"t": table.name, "k": keep}).all():
        db.execute(text('ALTER TABLE "%s" DROP CONSTRAINT "%s"' % (table.name, name)))


@pytest.mark.parametrize("table,column,parent,action", m0166.LINKS, ids=lambda v: v if isinstance(v, str) else None)
def test_link_to_other_client_is_rejected_and_delete_rule_kept(db, table, column, parent, action):
    child, owner = Base.metadata.tables[table], Base.metadata.tables[parent]
    name = m0166._name(table, column)
    _only(db, owner, name if table == parent else None)
    if table != parent:
        _only(db, child, name)
    mine, other = uuid.uuid4(), uuid.uuid4()
    row = _row(owner, client_id=mine)
    db.execute(owner.insert().values(row))
    with pytest.raises(IntegrityError) as e, db.begin_nested():
        db.execute(child.insert().values(_row(child, client_id=other, **{column: row["id"]})))
    assert e.value.orig.diag.constraint_name == name
    db.execute(child.insert().values(_row(child, client_id=mine, **{column: row["id"]})))
    mine_rows = select(child.c[column], child.c.client_id).where(child.c.client_id == mine,
                                                                 child.c[column].is_not(None))
    assert len(db.execute(mine_rows).all()) == 1

    def drop():
        with db.begin_nested():
            db.execute(owner.delete().where(owner.c.id == row["id"]))

    if action == "NO ACTION":
        with pytest.raises(IntegrityError):
            drop()
    else:
        drop()
        assert db.execute(mine_rows).all() == []
        left = db.execute(select(child.c.client_id).where(child.c.client_id == mine)).all()
        assert len(left) == (0 if action == "CASCADE" else 1)  # SET NULL стирает ссылку, строка и клиент остаются
    db.rollback()


def test_all_keys_are_validated(db):
    names = [m0166._name(t, c) for t, c, _p, _a in m0166.LINKS]
    rows = dict(db.execute(text("SELECT conname, convalidated FROM pg_constraint WHERE conname = ANY(:n)"),
                           {"n": names}).all())
    assert rows == dict.fromkeys(names, True)


def test_migration_keeps_working_with_mismatched_rows_and_rolls_back(env):
    """Старая чужая ссылка не останавливает выкат: ключ остается NOT VALID, число названо, новые записи закрыты."""
    admin, name, url = _tmp_db_url()
    try:
        assert _alembic(url, "upgrade", m0166.down_revision).returncode == 0
        eng = create_engine(url)
        chat, code = Base.metadata.tables["notify_chat"], Base.metadata.tables["notify_link_code"]
        with eng.begin() as c:
            c.execute(text("SET session_replication_role = replica"))
            for t in ("notify_chat", "notify_link_code"):
                for n in c.scalars(text("SELECT conname FROM pg_constraint WHERE contype = 'c'"
                                        " AND conrelid = CAST(:t AS regclass)"), {"t": t}).all():
                    c.execute(text('ALTER TABLE %s DROP CONSTRAINT "%s"' % (t, n)))
            first = _row(chat, client_id=uuid.uuid4())
            c.execute(chat.insert().values(first))
            c.execute(code.insert().values(_row(code, client_id=uuid.uuid4(), used_chat=first["id"])))
        r = _alembic(url, "upgrade", "0166")
        assert r.returncode == 0, r.stderr[-800:]
        assert "fk_notify_link_code_used_chat_client оставлен NOT VALID, строк другого клиента: 1" in r.stdout
        assert r.stdout.count("NOT VALID") == 1
        with eng.connect() as c:
            open_keys = c.scalars(text("SELECT conname FROM pg_constraint"
                                       " WHERE contype = 'f' AND NOT convalidated")).all()
            assert open_keys == ["fk_notify_link_code_used_chat_client"]
            assert c.scalar(text("SELECT count(*) FROM notify_link_code WHERE used_chat IS NOT NULL")) == 1
        with pytest.raises(IntegrityError) as e, eng.begin() as c:
            c.execute(text("ALTER TABLE notify_link_code DROP CONSTRAINT notify_link_code_client_id_fkey"))
            c.execute(code.insert().values(_row(code, client_id=uuid.uuid4(), used_chat=first["id"])))
        assert "fk_notify_link_code_used_chat_client" in str(e.value.orig)
        r = _alembic(url, "downgrade", m0166.down_revision)
        assert r.returncode == 0, r.stderr[-800:]
        with eng.connect() as c:
            assert c.scalar(text("SELECT count(*) FROM pg_constraint WHERE conname LIKE 'fk\\_%\\_client'"
                                 " AND conname = ANY(:n)"),
                            {"n": [m0166._name(t, col) for t, col, _p, _a in m0166.LINKS]}) == 0
        eng.dispose()
    finally:
        with admin.connect() as c:
            c.execute(text('DROP DATABASE IF EXISTS "%s" WITH (FORCE)' % name))
        admin.dispose()
