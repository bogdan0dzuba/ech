"""Эвристика, не доказательство: ловит явные удаления, переименования и NOT NULL без значения по умолчанию.
Решение 6: миграции только расширяющие. Выкат делает миграцию ДО переключения релиза при работающем старом коде,
а откат релиза возвращает старый код на новую схему, поэтому upgrade() не должен удалять и переименовывать.
Разрушительная миграция допускается только с комментарием `# destructive-ok: причина` внутри upgrade() и отдельным
разрешением владельца (решение 6)."""
import ast
import os
import pathlib
import re
import subprocess
import sys
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

VERSIONS = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "versions"
BAD_CALLS = re.compile(r"^(drop_.*|alter_column|rename_table)$")
BAD_SQL = re.compile(r"\b(DROP|TRUNCATE|RENAME|ALTER\s+\S+\s+\S+\s+(DROP|ALTER|RENAME))\b", re.I)


def _only_relaxes_not_null(node: ast.Call) -> bool:
    """alter_column(таблица, колонка, existing_type=..., nullable=True) и ничего больше."""
    kw = {k.arg: k.value for k in node.keywords}
    nullable = kw.get("nullable")
    return (set(kw) <= {"existing_type", "nullable"} and isinstance(nullable, ast.Constant)
            and nullable.value is True and len(node.args) == 2)


def _violations(path: pathlib.Path) -> list[str]:
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    out: list[str] = []
    for fn in [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "upgrade"]:
        body = ast.get_source_segment(src, fn) or ""
        if "destructive-ok:" in body:
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "alter_column" and _only_relaxes_not_null(node):
                    continue  # снять NOT NULL расширяет схему: старый код пишет и читает как раньше (0010)
                if BAD_CALLS.match(node.func.attr):
                    out.append(f"{path.name}:{node.lineno}: op.{node.func.attr} в upgrade()")
                if node.func.attr == "add_column":
                    seg = ast.get_source_segment(src, node) or ""
                    if "nullable=False" in seg and "server_default" not in seg:
                        out.append(f"{path.name}:{node.lineno}: add_column NOT NULL без server_default")
                if node.func.attr == "execute":
                    for arg in node.args:
                        text = ast.get_source_segment(src, arg) or ""
                        if BAD_SQL.search(text):
                            out.append(f"{path.name}:{node.lineno}: разрушительный SQL в upgrade()")
    return out


def test_upgrade_is_expanding_only():
    found = [v for p in sorted(VERSIONS.glob("*.py")) for v in _violations(p)]
    assert not found, "Миграции должны быть расширяющими (решение 6):\n" + "\n".join(found)


def test_detector_catches_not_null_without_default(tmp_path):
    bad = tmp_path / "9997_nn.py"
    bad.write_text(
        "import sqlalchemy as sa\nfrom alembic import op\n\ndef upgrade():\n"
        "    op.add_column('t', sa.Column('x', sa.Text, nullable=False))\n"
    )
    assert len(_violations(bad)) == 1


def test_detector_catches_destructive(tmp_path):
    bad = tmp_path / "9999_bad.py"
    bad.write_text(
        "from alembic import op\n\ndef upgrade():\n"
        "    op.drop_column('t', 'c')\n"
        "    op.execute('ALTER TABLE t DROP COLUMN c')\n"
    )
    assert len(_violations(bad)) == 2
    ok = tmp_path / "9998_ok.py"
    ok.write_text(
        "from alembic import op\n\ndef upgrade():\n"
        "    # destructive-ok: разрешено владельцем\n"
        "    op.drop_column('t', 'c')\n"
    )
    assert _violations(ok) == []


def test_detector_allows_only_relaxing_not_null(tmp_path):
    f = tmp_path / "9996_nullable.py"
    f.write_text(
        "import sqlalchemy as sa\nfrom alembic import op\n\ndef upgrade():\n"
        "    op.alter_column('t', 'a', existing_type=sa.Text(), nullable=True)\n"
        "    op.alter_column('t', 'b', existing_type=sa.Text(), nullable=False)\n"
        "    op.alter_column('t', 'c', nullable=True, new_column_name='d')\n"
        "    op.alter_column('t', 'e', type_=sa.Integer(), nullable=True)\n"
    )
    assert len(_violations(f)) == 3


def test_busy_table_stops_migration_without_changes():
    """Миграция автовыкатом идет без человека при работающем сайте: занятую таблицу она ждет ограниченное время
    (migrations/env.py, LOCK_TIMEOUT), затем отменяется целиком, а повтор после освобождения проходит."""
    if not os.getenv("DATABASE_URL") or os.getenv("ECHO_TESTS_ALLOW_TRUNCATE") != "1":
        pytest.skip("нужны DATABASE_URL тестовой базы и ECHO_TESTS_ALLOW_TRUNCATE=1")
    base = make_url(os.environ["DATABASE_URL"])
    name = "echo_lock_%s" % uuid.uuid4().hex[:10]
    url = base.set(database=name)

    def alembic(*args):
        return subprocess.run([sys.executable, "-m", "alembic", *args], cwd=VERSIONS.parents[1], capture_output=True,
                              text=True, env=dict(os.environ, DATABASE_URL=url.render_as_string(hide_password=False)))

    admin = create_engine(base, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text('CREATE DATABASE "%s" ENCODING UTF8 TEMPLATE template0' % name))
    eng = create_engine(url)
    try:
        r = alembic("upgrade", "0102")
        assert r.returncode == 0, r.stderr[-800:]
        with eng.connect() as busy:
            busy.execute(text("LOCK TABLE app_user IN ROW EXCLUSIVE MODE"))  # как незавершенная запись сайта
            r = alembic("-x", "lock_timeout=300ms", "upgrade", "0103")  # внешний ключ на app_user
            assert r.returncode != 0
            assert "LockNotAvailable" in r.stderr, r.stderr[-800:]
            busy.rollback()
        with eng.connect() as c:
            assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0102"
            assert c.execute(text("SELECT to_regclass('team_alert_chat')")).scalar() is None
        r = alembic("-x", "lock_timeout=300ms", "upgrade", "0103")
        assert r.returncode == 0, r.stderr[-800:]
    finally:
        eng.dispose()
        with admin.connect() as c:
            c.execute(text('DROP DATABASE IF EXISTS "%s" WITH (FORCE)' % name))
        admin.dispose()


def test_default_lock_timeout_is_set():
    src = (VERSIONS.parent / "env.py").read_text(encoding="utf-8")
    assert 'LOCK_TIMEOUT = "30s"' in src
