"""Подсказка о встречном порядке блокировок (lock_order.py)."""
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import lock_order as lo
import pytest
from lock_order import KEY_SHARE, NO_KEY_UPDATE, SHARE, UPDATE
from sqlalchemy import select, text, update

from echo_api.models import Client

PARENTS = {"page": [(("client_id",), "client"), (("parent_id",), "page")],
           "log": [(("actor_id",), "app_user"), (("client_id",), "client"), (("client_id", "page_id"), "page")]}


@pytest.mark.parametrize("sql, params, want", [
    ("INSERT INTO log (id, actor_id, note) VALUES (1, 2, 3)", {}, [("app_user", KEY_SHARE)]),
    ("INSERT INTO log (id, actor_id, client_id) VALUES (1, 2, 3)",
     {"actor_id": None, "client_id": 3}, [("client", KEY_SHARE)]),
    ("INSERT INTO log (id, client_id, page_id) VALUES (1, 2, 3)", {"client_id": 2, "page_id": None},
     [("client", KEY_SHARE)]),
    ("INSERT INTO log (id, client_id, page_id) VALUES (1, 2, 3)", {}, [("client", KEY_SHARE), ("page", KEY_SHARE)]),
    ("INSERT INTO page (id) VALUES (1) ON CONFLICT (id) DO UPDATE SET note = 1", {}, [("page", NO_KEY_UPDATE)]),
    ("INSERT INTO page (id, parent_id) VALUES (1, 2)", {}, []),
    ("UPDATE page SET note=1 WHERE page.client_id = 5", {}, [("page", NO_KEY_UPDATE)]),
    ("UPDATE page SET client_id=1 WHERE id = 5", {}, [("page", NO_KEY_UPDATE), ("client", KEY_SHARE)]),
    ("DELETE FROM page WHERE id = 1", {}, [("page", UPDATE)]),
    ("SELECT page.id \nFROM page JOIN client ON true \nWHERE page.id = 1 FOR UPDATE", {},
     [("page", UPDATE), ("client", UPDATE)]),
    ("SELECT 1 FROM page JOIN client ON true WHERE true FOR KEY SHARE OF client", {}, [("client", KEY_SHARE)]),
    ("SELECT 1 FROM page WHERE true FOR NO KEY UPDATE SKIP LOCKED", {}, [("page", NO_KEY_UPDATE)]),
    ("SELECT id FROM page WHERE id = 1", {}, []),
    ("SELECT pg_advisory_xact_lock(hashtext(%(k)s))", {"k": "strategy:7"}, [("adv:strategy", UPDATE)]),
    ("SELECT pg_advisory_xact_lock(%(k)s)", {"k": 7}, [("adv:notify/team.py", UPDATE)]),
])
def test_statement_locks(sql, params, want):
    assert lo.statement_locks(sql, params, PARENTS, "notify/team.py _lock") == want


def tx(*locks, calls=None):
    return [(name, mode, "место " + name, call) for (name, mode), call in zip(locks, calls or [0] * len(locks))], "тест"


def test_crossed_order_is_found_and_common_first_lock_clears_it():
    one, two = (("page", UPDATE), ("state", NO_KEY_UPDATE)), (("state", NO_KEY_UPDATE), ("page", UPDATE))
    assert list(lo.crossed([tx(*one), tx(*two)])) == [("page", "state")]
    assert not lo.crossed([tx(*one), tx(*one)])
    gate = ("client", UPDATE)
    assert not lo.crossed([tx(gate, *one), tx(("client", KEY_SHARE), *two)])
    # page уже взята раньше: усиление не встречается, если первая блокировка не пускает двоих; KEY SHARE пускает
    assert not lo.crossed([tx(*one), tx(("page", NO_KEY_UPDATE), *two)])
    assert lo.crossed([tx(("page", KEY_SHARE), *two)])
    # общая блокировка в совместимых режимах или взятая позже никого не останавливает
    assert lo.crossed([tx(("client", KEY_SHARE), *one), tx(("client", KEY_SHARE), *two)])
    assert ("page", "state") in lo.crossed([tx(gate, *one), tx(*two, gate)])


def test_compatible_modes_do_not_cross():
    assert not lo.crossed([tx(("a", KEY_SHARE), ("b", UPDATE)), tx(("b", UPDATE), ("a", NO_KEY_UPDATE))])
    assert not lo.crossed([tx(("a", SHARE), ("b", UPDATE)), tx(("b", UPDATE), ("a", SHARE))])


def test_order_made_by_the_test_itself_does_not_count():
    """Тест вызвал подряд две функции сервера в одной транзакции: порядок между ними не серверный, общий замок держится."""
    one, two = (("page", UPDATE), ("state", UPDATE)), (("state", UPDATE), ("page", UPDATE))
    assert not lo.crossed([tx(*one), tx(*two, calls=[0, 1])])
    assert lo.crossed([tx(*one), tx(*two, calls=[1, 1])])
    gate = ("client", UPDATE)
    assert not lo.crossed([tx(gate, *one, calls=[0, 1, 1]), tx(gate, *two)])


def test_report_is_silent_about_known_pairs():
    found = lo.crossed([tx(("page", UPDATE), ("state", UPDATE)), tx(("state", UPDATE), ("page", UPDATE))])
    assert lo.report(found, {("page", "state")}) == ""
    assert lo.report(found, set()).splitlines()[0] == "page и state"
    assert ("connection", "client") not in lo.known_pairs() and ("client", "connection") in lo.known_pairs()
    assert ("client", "site") not in lo.known_pairs()  # разобрана и исправлена (Issue #1514)


def test_reviewed_place_is_silent_and_the_rest_of_the_pair_is_not():
    one, two = tx(("page", UPDATE), ("state", UPDATE)), tx(("state", UPDATE), ("page", UPDATE))
    assert not lo.crossed([one, two], {("page", "state", "место page")})
    assert lo.crossed([one, two], {("page", "state", "другое место"), ("page", "state")})
    assert not lo.crossed([one, two], {("*", "*", "место state")})
    assert lo.crossed([one, two], {("*", "*", "другое место")})
    assert ("*", "*", "client_delete.py apply") in lo.known_pairs()


def test_foreign_keys_go_in_the_order_the_database_checks_them(db):
    """Отклонение темы: база проверяет сайт (ключ из двух колонок) раньше клиента."""
    got = lo.foreign_keys(db.execute(text(lo.CHECKS)).all())
    assert [(set(cols), p) for cols, p in got["strategy_topic_veto"]] == [
        ({"site_id", "client_id"}, "site"), ({"client_id"}, "client"), ({"rejected_by"}, "app_user")]
    assert got["client_payment"]  # таблица из схемы finance названа без схемы


def test_query_of_the_test_itself_is_not_the_server():
    """Подмена из теста, которую вызвал сервер, ходит в базу сама: это подготовка данных, а не действие сервера."""
    code = "def call(f):\n    return f()\n"
    server, fake = {}, {}
    exec(compile(code, "/x/echo_api/a.py", "exec"), server)
    exec(compile(code, lo.TESTS + "test_a.py", "exec"), fake)
    probe = lo.LockOrder.place  # два кадра сверху: сама place и ее вызывающий
    assert server["call"](lambda: probe()) == "a.py call"
    assert server["call"](lambda: fake["call"](lambda: probe())) is None


def test_calls_of_the_test_are_told_apart():
    server, fake = {}, {}
    exec(compile("def call(f):\n    return f()\n", "/x/echo_api/a.py", "exec"), server)
    exec(compile("def call(f):\n    return f()\n", lo.TESTS + "test_a.py", "exec"), fake)

    def ask():
        return lo.LockOrder.call()
    first, second = server["call"](ask), server["call"](ask)
    assert first and second and first != second
    # подмена из теста, которую вызвал сервер, снова зовет сервер: вызов все тот же, внешний
    seen = []
    server["call"](lambda: (seen.append(lo.LockOrder.call()), fake["call"](lambda: server["call"](
        lambda: seen.append(lo.LockOrder.call())))))
    assert seen[0] == seen[1]
    with ThreadPoolExecutor(1) as pool:  # запрос через веб-клиент идет в другом потоке: теста над сервером нет
        assert pool.submit(server["call"], ask).result() is None


def test_records_only_server_code_and_only_touched_rows(db, monkeypatch):
    watch = lo.LockOrder("нет", True)
    try:
        monkeypatch.setattr(watch, "place", lambda: "a.py f")
        db.execute(select(Client.id).where(Client.slug == "нет").with_for_update())  # строк нет, блокировки тоже
        db.execute(text("SELECT pg_advisory_xact_lock(1)"))
        db.add(Client(slug="lock-order", name="x"))
        db.flush()
        db.execute(update(Client).where(Client.slug == "lock-order").values(name="y"))
        monkeypatch.setattr(watch, "place", lambda: None)
        db.execute(text("SELECT pg_advisory_xact_lock(2)"))
        db.rollback()
        seen = [[(n, m) for n, m, *_ in locks] for locks in watch.seen]
        assert seen == [[("adv:a.py", UPDATE), ("client", NO_KEY_UPDATE)]]
        assert not watch.open
        assert [p for _, p in watch.parents["strategy_topic_veto"]] == ["site", "client", "app_user"]
    finally:
        watch.close()


SAMPLE = {
    "echo_api/models.py": "from sqlalchemy.orm import DeclarativeBase\n\n\nclass Base(DeclarativeBase):\n    pass\n",
    "echo_api/code.py": """
from sqlalchemy import create_engine, text


def run(*names):
    with create_engine("sqlite://").connect() as c:
        for n in ("a_row", "b_row"):
            c.execute(text(f"CREATE TABLE {n} (v)"))
            c.execute(text(f"INSERT INTO {n} VALUES (1)"))
        c.commit()
        for n in names:
            c.execute(text(f"UPDATE {n} SET v=2"))
        c.commit()
""",
    "test_one.py": "from echo_api.code import run\n\n\ndef test_one():\n    run('a_row', 'b_row')\n",
    "test_two.py": "from echo_api.code import run\n\n\ndef test_two():\n    run('b_row', 'a_row')\n",
}


@pytest.mark.parametrize("workers", [(), ("-n", "2")])
def test_pair_reaches_the_report(tmp_path, workers):
    """Весь путь: conftest по переменной, запись в процессах pytest, отчет. Иначе подсказка отключилась бы молча."""
    (tmp_path / "echo_api").mkdir()
    # строки настоящего conftest, которые включают подсказку
    real = Path(__file__).with_name("conftest.py").read_text(encoding="utf-8")
    switch = real[real.index('    if os.getenv("ECHO_TEST_LOCK_ORDER"):'):].split("\n\n")[0]
    conftest = "import os\n\n\ndef pytest_configure(config):\n" + switch + "\n"
    for name, code in (SAMPLE | {"conftest.py": conftest}).items():
        (tmp_path / name).write_text(code, encoding="utf-8")
    out = tmp_path / "report"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ECHO_TEST", "PYTEST", "DATABASE_URL"))}
    env |= {"PYTHONPATH": f"{tmp_path}{os.pathsep}{Path(__file__).parent}", "ECHO_TEST_LOCK_ORDER": str(out)}
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *workers, str(tmp_path)],
                          cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout
    assert out.read_text(encoding="utf-8").splitlines()[0] == "a_row и b_row", done.stdout
    # та же встреча, внесенная в список с местом, больше не показана
    known = tmp_path / "known.txt"
    known.write_text("a_row b_row code.py run\n", encoding="utf-8")
    line = "        lock_order.register"
    quiet = conftest.replace(line, "        lock_order.KNOWN = lock_order.Path(%r)\n%s" % (str(known), line))
    assert quiet != conftest
    (tmp_path / "conftest.py").write_text(quiet, encoding="utf-8")
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *workers, str(tmp_path)],
                          cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0 and out.read_text(encoding="utf-8") == "", done.stdout
