"""Слова настоящего alembic, по которым ops/echo-ctl отличает базу новее кода от отставшей (Issue #630, A12-05).

Сами команды проверяет ops/test-echo-ctl-schema.sh, там alembic заменен заглушкой. Новая версия alembic с другим текстом
отказа сделала бы заглушку неверной, а echo-ctl после отката отказывал бы во всех командах: это ловит только этот тест.
"""
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, make_url, text

APP = Path(__file__).resolve().parents[1]
CTL = APP.parent / "ops" / "echo-ctl"

SCRIPT = """set -Eeuo pipefail
LOG=$2
run_py_as_echo() { shift 2; ( cd "$APP" && "$PY" "$@" ); }
eval "$(sed -n '/^schema_state() {/,/^}/p' "$1")"
schema_state vid api
"""


def test_schema_state_on_real_alembic(tmp_path):
    if not os.getenv("DATABASE_URL") or os.getenv("ECHO_TESTS_ALLOW_TRUNCATE") != "1":
        pytest.skip("нужны DATABASE_URL тестовой базы и ECHO_TESTS_ALLOW_TRUNCATE=1")
    config = Config(str(APP / "alembic.ini"))
    config.set_main_option("script_location", str(APP / "migrations"))
    script = ScriptDirectory.from_config(config)
    head = script.get_current_head()
    before = script.get_revision(head).down_revision
    base = make_url(os.environ["DATABASE_URL"])
    name = "echo_ctl_%s" % uuid.uuid4().hex[:10]
    url = base.set(database=name)
    log = tmp_path / "ctl.log"

    def state(target):
        env = dict(os.environ, APP=str(APP), PY=sys.executable,
                   DATABASE_URL=target.render_as_string(hide_password=False))
        r = subprocess.run(["bash", "-c", SCRIPT, "bash", str(CTL), str(log)], capture_output=True, text=True, env=env)
        assert r.returncode == 0, r.stderr[-800:]
        return r.stdout.strip()

    admin = create_engine(base, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text('CREATE DATABASE "%s" ENCODING UTF8 TEMPLATE template0' % name))
    eng = create_engine(url)
    try:
        assert state(url) == "behind"  # пустая база: миграций еще не было
        with eng.begin() as c:
            c.execute(text("CREATE TABLE alembic_version (version_num varchar(32) PRIMARY KEY)"))
            c.execute(text("INSERT INTO alembic_version VALUES (:v)"), {"v": before})
        for revision, expected in ((before, "behind"), (head, "head"), ("9999", "newer 9999")):
            with eng.begin() as c:
                c.execute(text("UPDATE alembic_version SET version_num = :v"), {"v": revision})
            assert state(url) == expected
        assert not log.exists()
        assert state(base.set(database=name + "_absent", password="topsecret")) == "unknown"
        assert "alembic current: " in log.read_text(encoding="utf-8")
        assert "topsecret" not in log.read_text(encoding="utf-8")
    finally:
        eng.dispose()
        with admin.connect() as c:
            c.execute(text('DROP DATABASE IF EXISTS "%s" WITH (FORCE)' % name))
        admin.dispose()
