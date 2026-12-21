"""Полнота и безопасность очистки одноразовой базы тестов (Issue #1080)."""
import re

import pytest
from conftest import CLEAN_TABLES, GUARD_ROW, _cleanup_sql
from sqlalchemy import text


def _check_tables(db, tables):
    rows = db.execute(text(
        "SELECT table_schema, table_name FROM information_schema.tables "
        "WHERE table_schema IN ('public', 'finance') AND table_type = 'BASE TABLE' "
        "AND NOT (table_schema = 'public' AND table_name = 'alembic_version')"
    ))
    actual = {name if schema == "public" else schema + "." + name for schema, name in rows}
    assert set(tables) == actual


def test_cleanup_lists_every_application_table(db):
    _check_tables(db, CLEAN_TABLES)
    # Даже пустая таблица должна попасть в обе ветки очистки.
    sql = _cleanup_sql(CLEAN_TABLES)
    _check_tables(db, re.findall(r"DELETE FROM ([\w.]+);", sql))
    _check_tables(db, sql.split("ELSE TRUNCATE ")[1].split(" CASCADE;")[0].split(", "))
    with pytest.raises(AssertionError):
        _check_tables(db, [t for t in CLEAN_TABLES if t != "publisher_guard"])


def test_cleanup_removes_rows_and_restores_trigger_mode(db):
    mode = db.execute(text("SHOW session_replication_role")).scalar_one()
    assert db.execute(text("SELECT count(*) FROM publisher_guard")).scalar_one() == 1
    # DELETE пропускает маркер, TRUNCATE захватывает его через CASCADE.
    superuser = db.execute(text("SHOW is_superuser")).scalar_one() == "on"
    db.execute(text(_cleanup_sql([t for t in CLEAN_TABLES if t != "publisher_guard"])))
    assert db.execute(text("SELECT count(*) FROM publisher_guard")).scalar_one() == int(superuser)
    db.execute(text(_cleanup_sql(CLEAN_TABLES)))
    for table in CLEAN_TABLES:
        assert db.execute(text("SELECT count(*) FROM " + table)).scalar_one() == 0, table
    assert db.execute(text("SHOW session_replication_role")).scalar_one() == mode
    db.execute(text(GUARD_ROW))
    assert db.execute(text("SELECT count(*) FROM publisher_guard")).scalar_one() == 1


def test_cleanup_bypasses_row_delete_guards(db):
    # Строковые триггеры миграции 0032 запрещают прямое удаление.
    db.execute(text("CREATE TEMP TABLE cleanup_guard_test (id integer) ON COMMIT DROP"))
    db.execute(text("INSERT INTO cleanup_guard_test VALUES (1)"))
    db.execute(text(
        "CREATE FUNCTION pg_temp.cleanup_guard_test_fn() RETURNS trigger LANGUAGE plpgsql AS "
        "$fn$ BEGIN RAISE EXCEPTION 'guard'; END; $fn$"
    ))
    db.execute(text(
        "CREATE TRIGGER cleanup_guard_test_trigger BEFORE DELETE ON cleanup_guard_test "
        "FOR EACH ROW EXECUTE FUNCTION pg_temp.cleanup_guard_test_fn()"
    ))
    db.execute(text(_cleanup_sql(["cleanup_guard_test"])))
    assert db.execute(text("SELECT count(*) FROM cleanup_guard_test")).scalar_one() == 0
    assert db.execute(text("SHOW session_replication_role")).scalar_one() == "origin"


def test_0101_downgrade_refuses_to_drop_saved_organization(db):
    """Откат не должен удалить данные, записанные после перехода на 0101 (Issue #1047)."""
    import importlib.util
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy.exc import DBAPIError

    path = Path(__file__).resolve().parents[1] / "migrations" / "versions" / "0101_business.py"
    spec = importlib.util.spec_from_file_location("mig_0101_business", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    connection = db.connection()
    migration.op = Operations(MigrationContext.configure(connection))
    db.execute(text(
        "INSERT INTO finance.organization (id, label, label_key, created_at) "
        "VALUES ('00000000-0000-0000-0000-000000000101', 'Проба', 'проба', now())"
    ))
    with pytest.raises(DBAPIError, match="Есть сохраненные данные"):
        # Alembic выполняет SQL напрямую, поэтому точку сохранения открываем на том же соединении.
        with connection.begin_nested():
            migration.downgrade()
    assert db.execute(text("SELECT label FROM finance.organization WHERE label_key = 'проба'")).scalar_one() == "Проба"
