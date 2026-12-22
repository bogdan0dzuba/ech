"""Плагин pytest для scripts/mutate.py: много мутаций за один запуск pytest (docs/CI-SPEED.md, 22.12.2026).

Обычная мутация платит за новую базу, миграции, импорт и сбор тестов. Здесь это делается один раз на копию репозитория, дальше на
каждую мутацию ветвится процесс (fork): в нем у живых функций подменяется код, и идут только тесты, которые исполняют испорченный
оператор, в порядке набора до первого отказа. Какие это тесты, запоминает прогон без мутаций (sys.monitoring).
«Поймана» здесь: тест упал с мутацией, а сразу следом та же последовательность тестов без нее прошла. Все остальное (мутация не
поймана, код исполнен при импорте или сборе тестов, сменился вид функции, функция не найдена, процесс умер или завис) решает
обычный запуск в mutate.py. Предел: тест, которому сосед готовит данные, здесь идет без соседа и может поймать больше полного набора.

ECHO_MUTATE_DIR: каталог с plan.json ({"limit": секунд, "mutations": [[файл, было, стало] или null]}) и ответами out-<n>.json (упавший
тест или null: отобранные тесты прошли),
ECHO_MUTATE_ROOT: копия репозитория этого запуска.
"""
import ast
import contextlib
import ctypes
import gc
import json
import os
import signal
import sys
import time
import types
from pathlib import Path

import pytest

TOOL = 4  # свободный номер sys.monitoring: 0, 1, 2 и 5 отданы отладчику, coverage, профилировщику и оптимизатору
EVENTS = sys.monitoring.events
PLACE, ROOT = Path(os.environ["ECHO_MUTATE_DIR"]), Path(os.environ["ECHO_MUTATE_ROOT"])


def statement(text, old):
    """Строки оператора внутри функции, который портит мутация; пусто, если это не тело функции."""
    first = text[:text.index(old) + len(old) - len(old.lstrip())].count("\n") + 1
    last = first + old.strip().count("\n")
    tree = ast.parse(text)
    bodies = [n.body for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    if not any(b[0].lineno <= first and last <= b[-1].end_lineno for b in bodies):
        return []
    top = max((n for n in ast.walk(tree) if isinstance(n, ast.stmt) and n.lineno <= first and last <= n.end_lineno),
              key=lambda n: (n.lineno, -n.end_lineno))
    # у if, for, with только заголовок и сама мутация: тело исполняют не все тесты
    end = max(last, top.body[0].lineno - 1) if getattr(top, "body", None) else top.end_lineno
    return list(range(top.lineno, end + 1))


def inner(code):
    return [c for c in code.co_consts if isinstance(c, types.CodeType)]


def own(code):
    """Содержание кода без вложенных функций и номеров строк."""
    return (code.co_code, code.co_exceptiontable, code.co_names, code.co_varnames, code.co_freevars, code.co_cellvars, code.co_flags,
            [(type(c).__name__, repr(c)) for c in code.co_consts if not isinstance(c, types.CodeType)], len(inner(code)))


def changed(old, new):
    """Пары (прежний код, новый) самых внешних измененных функций."""
    if own(old) != own(new):
        return [(old, new)]
    return [pair for a, b in zip(inner(old), inner(new), strict=True) for pair in changed(a, b)]


def swap(name, old, new):
    """Подменить код живых функций. False: так нельзя, нужен обычный запуск."""
    loaded = [m.__file__ for m in list(sys.modules.values()) if (getattr(m, "__file__", None) or "").endswith("/" + name)]
    if len(set(loaded)) != 1:
        return False
    text = Path(loaded[0]).read_text(encoding="utf-8")
    pairs = changed(compile(text, loaded[0], "exec"), compile(text.replace(old, new), loaded[0], "exec"))
    functions = [f for f in gc.get_objects() if isinstance(f, types.FunctionType) and f.__code__.co_filename == loaded[0]]
    for before, after in pairs:
        # модуль и тело класса функциями не бывают: их код уже исполнен при импорте
        live = [f for f in functions if f.__code__ == before]
        # вид функции (генератор, async) декораторы и FastAPI запомнили при импорте
        if not live or before.co_freevars != after.co_freevars or before.co_flags != after.co_flags:
            return False
        for f in live:
            f.__code__ = after
    return bool(pairs)


def child(work, limit):
    """Выполнить work в ветви процесса. Возвращает ее ответ или None, если она умерла или зависла."""
    answer = PLACE / f"answer-{os.getpid()}.json"
    answer.unlink(missing_ok=True)
    sys.stdout.flush()
    pid = os.fork()
    if pid == 0:
        try:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            os.setpgid(0, 0)
            with contextlib.suppress(OSError, AttributeError):  # Linux: прервали pytest, ветвь уходит вместе с ним
                ctypes.CDLL(None).prctl(1, signal.SIGKILL)
            result = json.dumps(work())
            answer.write_text(result, encoding="utf-8")
        finally:
            os._exit(0)
    end = time.monotonic() + limit
    try:
        while os.waitpid(pid, os.WNOHANG)[0] == 0:
            if time.monotonic() > end:
                return None
            time.sleep(0.01)
    finally:  # и при прерывании: вместе с ветвью уходят процессы, которые оставил тест
        with contextlib.suppress(ProcessLookupError):
            os.killpg(pid, signal.SIGKILL)
        with contextlib.suppress(ChildProcessError):
            os.waitpid(pid, 0)
    with contextlib.suppress(OSError, ValueError):
        return json.loads(answer.read_text(encoding="utf-8"))
    return None


class Watch:
    """Время и отказы тестов; при lines еще и тесты, исполнившие эти строки ({файл: номера})."""

    def __init__(self, lines=None):
        self.lines, self.now, self.seconds, self.failed, self.hits = lines or {}, None, {}, [], {}
        if self.lines:
            sys.monitoring.use_tool_id(TOOL, "echo-mutate")
            sys.monitoring.register_callback(TOOL, EVENTS.PY_START, self.started)
            sys.monitoring.register_callback(TOOL, EVENTS.LINE, self.line)
            sys.monitoring.set_events(TOOL, EVENTS.PY_START)

    def stop(self):
        """Конец наблюдения; возвращает исполненные строки."""
        if self.lines:
            sys.monitoring.free_tool_id(TOOL)
        return set(self.hits)

    def name(self, code):
        return next((n for n in self.lines if code.co_filename.endswith("/" + n)), None)

    def started(self, code, _offset):
        # построчно только за нужными файлами: остальной код идет с прежней скоростью
        if self.name(code):
            sys.monitoring.set_local_events(TOOL, code, EVENTS.LINE)
        return sys.monitoring.DISABLE

    def line(self, code, number):
        name = self.name(code)
        if number not in self.lines[name]:
            return sys.monitoring.DISABLE
        self.hits.setdefault(f"{name}:{number}", {})[self.now] = 1
        return None

    def pytest_runtest_logstart(self, nodeid):
        self.now = nodeid

    def pytest_runtest_logreport(self, report):
        self.seconds[report.nodeid] = self.seconds.get(report.nodeid, 0) + report.duration
        if report.failed:
            self.failed.append(report.nodeid)


def tests(session, items, lines=None):
    """Прогнать тесты до первого отказа в этом процессе (он уже ветвь)."""
    watch = Watch(lines)
    session.config.pluginmanager.register(watch, "echo-mutate-watch")
    for i, item in enumerate(items):
        session.config.hook.pytest_runtest_protocol(item=item, nextitem=items[i + 1] if i + 1 < len(items) else None)
        if watch.failed:
            break
    with contextlib.suppress(Exception):  # после отказа завершить фикстуры модуля и сеанса: их следы увидит следующая мутация
        session._setupstate.teardown_exact(None)
    return {"failed": watch.failed, "seconds": watch.seconds, "hits": {k: list(v) for k, v in watch.hits.items()}}


PLAN = json.loads((PLACE / "plan.json").read_text(encoding="utf-8"))
SPOTS, LINES = {}, {}
for number, mutation in enumerate(PLAN["mutations"]):
    if mutation:
        SPOTS[number] = statement((ROOT / mutation[0]).read_text(encoding="utf-8"), mutation[1])
        LINES.setdefault(mutation[0], set()).update(SPOTS[number])
# с загрузки плагина, то есть до импорта кода и сбора тестов
EARLY = Watch(LINES)


@pytest.hookimpl(tryfirst=True)
def pytest_runtestloop(session):
    todo, limit, early = PLAN["mutations"], PLAN["limit"], EARLY.stop()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    items = {item.nodeid: item for item in session.items}
    if len(items) != len(session.items) or session.config.option.collectonly:
        raise pytest.UsageError("отбор мутаций: повтор имен тестов")
    base = child(lambda: tests(session, session.items, LINES), limit)
    if base is None or base["failed"]:
        raise session.Failed(f"без мутаций не проходит: {(base or {}).get('failed') or 'время вышло или процесс умер'}")

    def say(n, test):
        temp = PLACE / f"out-{n}.tmp"
        temp.write_text(json.dumps(test), encoding="utf-8")
        temp.rename(PLACE / f"out-{n}.json")

    for n, spot in SPOTS.items():
        try:
            os.close(os.open(PLACE / f"claim-{n}", os.O_CREAT | os.O_EXCL))
        except FileExistsError:
            continue
        spot = {f"{todo[n][0]}:{k}" for k in spot}
        chosen = {t for k in spot for t in base["hits"].get(k, ())}
        if spot & early or not chosen:  # значение, посчитанное при импорте, подмена кода не изменит
            continue
        run = [item for name, item in items.items() if name in chosen]
        wait = min(limit, 20 + 5 * sum(base["seconds"][i.nodeid] for i in run))
        got = child(lambda: swap(*todo[n]) and tests(session, run), wait)  # noqa: B023
        if got and got["failed"]:
            test = got["failed"][0]
            until = [i.nodeid for i in run].index(test) + 1
            # упал ли он от мутации, а не от нового соседства или следов прошлой мутации
            clean = child(lambda: tests(session, run[:until]), wait)  # noqa: B023
            if clean and not clean["failed"]:
                say(n, test)
        elif got:
            say(n, None)
    return True
