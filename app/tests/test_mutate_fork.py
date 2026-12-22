"""Быстрый путь scripts/mutate.py (плагин scripts/mutate_fork.py): итоги те же, что у отдельных запусков."""
# ruff: noqa: E501  (тексты маленьких модулей и тестов в одну строку)
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import mutate  # noqa: E402

CODE = '''import functools

LIMIT = 10


def wrap(f):
    @functools.wraps(f)
    def inner(*a):
        return f(*a)
    return inner


@wrap
def allowed(n):
    if n < 0:
        return False
    return n < LIMIT


class Box:
    size = 3

    def full(self, n):
        return n >= self.size


def order(state):
    return state.get("ready", 0) + 1


def unused():
    return 1


NAMES = [str(n) for n in range(3)]


def label(n):
    return f"n{n}"


FIRST = label(1)
'''
TEST = '''import subprocess
import sys

import m

STATE = {}


def test_prepare():
    STATE["ready"] = 1


def test_needs_neighbour():
    assert m.order(STATE) >= 2


def test_allowed():
    assert m.allowed(5) and not m.allowed(10)


def test_box():
    assert m.Box().full(3)


def test_child_process():
    code = "import m; print(m.unused())"
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout == "1\\\\n"


def test_import_time():
    assert m.FIRST == "n1"
'''.replace("\\\\n", "\\n")
MUTATIONS = {
    ("return n < LIMIT", "return n <= LIMIT"): "поймана",
    ("if n < 0:", "if n < -1:"): "выжила",
    ("LIMIT = 10", "LIMIT = 11"): "поймана",  # исполняется при импорте
    ("size = 3", "size = 4"): "поймана",  # тело класса
    ("n >= self.size", "n > self.size"): "поймана",
    ("return 1\n", "return 2\n"): "поймана",  # функцию исполняет только подпроцесс
    ("return f\"n{n}\"", "return f\"x{n}\""): "поймана",  # функция исполнена при импорте, тест ее не вызывает
    ('state.get("ready", 0) + 1', '1 + state.get("ready", 0)'): "выжила",
    ('state.get("ready", 0) + 1', 'state.get("ready", 0)'): "поймана",
    ("return f(*a)", "import os; os._exit(3)"): "поймана",  # процесс умирает
    ("range(3)", "range(4)"): "выжила",
    ("def allowed(n):", "def allowed(n"): "негодная: синтаксическая ошибка",
}


@pytest.fixture
def repo(tmp_path):
    def make(code=CODE, test=TEST):
        root = tmp_path / "r"
        root.mkdir()
        for name, text in {"m.py": code, "test_m.py": test, "conftest.py": ""}.items():
            (root / name).write_text(text, encoding="utf-8")
        for args in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "t"]):
            subprocess.run(["git", *args], cwd=root, check=True)
        return root
    return make


COMMAND = [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "test_m.py"]


def verdicts(root, *mutations, jobs=1, limit=60, **options):
    result = mutate.check([["m.py", *m] for m in mutations], COMMAND, jobs, limit, root, **options)
    return [v.split(":")[0] for _, v in result]


def test_verdicts_match_separate_runs(repo, capsys):
    root = repo()
    quick = verdicts(root, *MUTATIONS, jobs=3)
    assert quick == [v.split(":")[0] for v in MUTATIONS.values()]
    # быстрый путь работал: он называет упавший тест, отдельный запуск печатает последнюю строку вывода
    out = capsys.readouterr().out
    assert "n < LIMIT -> return n <= LIMIT  [test_m.py::test_allowed]" in out
    assert "n > self.size  [test_m.py::test_box]" in out
    assert verdicts(root, *MUTATIONS, jobs=3, slow=True) == quick


def test_failure_without_neighbour_is_not_a_catch(repo):
    """Отобранный тест без соседа падает и без мутации: «поймана» ставить нельзя, судит полный запуск."""
    assert verdicts(repo(), ('state.get("ready", 0) + 1', '1 + state.get("ready", 0)')) == ["выжила"]


def test_broken_baseline_stops(repo):
    with pytest.raises(SystemExit, match="без мутаций"):
        verdicts(repo(test=TEST + "\n\ndef test_bad():\n    assert 0\n"), ("n < 0", "n < 1"), jobs=2)


def test_hang_goes_to_full_run(repo):
    assert verdicts(repo(), ("return n < LIMIT", "__import__('time').sleep(60)"), limit=3) == ["поймана"]


CASES = {
    # отобранные тесты в другом порядке падали бы и без мутации
    "порядок": ("def a(x):\n    return x + 1\n",
                "import time, m\nS = []\ndef test_1():\n    time.sleep(0.2); m.a(1); assert not S\ndef test_2():\n    m.a(1); S.append(1)\n",
                [("x + 1", "x + 2")], ["выжила"]),
    # значение посчитано при импорте тем же кодом
    "импорт": ("def label(n):\n    return n + 1\n\n\nFIRST = label(1)\n", "import m\ndef test_1():\n    assert m.label(1) == m.FIRST\n",
               [("n + 1", "n + 2")], ["выжила"]),
    "сбор": ("def names():\n    return [1, 2]\n", "import m, pytest\n@pytest.mark.parametrize('n', m.names())\n"
             "def test_1(n):\n    assert n in m.names()\n", [("[1, 2]", "[3, 4]")], ["выжила"]),
    # декоратор запомнил вид функции при импорте
    "вид": ("import inspect\n\n\ndef deco(f):\n    gen = inspect.isgeneratorfunction(f)\n    return lambda: next(f()) if gen else f()\n\n\n"
            "@deco\ndef value():\n    yield 5\n", "import m\ndef test_1():\n    assert m.value() == 5\n", [("yield 5", "return 5")], ["выжила"]),
    # первая мутация оставляет файл, из-за которого упал бы тест второй
    "следы": ("def a():\n    return 1\n\n\ndef b():\n    return 5\n",
              "import m, os\nP = os.environ['ECHO_TEST_MARK']\ndef test_1():\n    m.b()\n    assert not os.path.exists(P)\n"
              "def test_2():\n    open(P, 'w').close()\n    assert m.a() == 1\n    os.unlink(P)\n",
              [("return 1", "return 2"), ("return 5", "return 6")], None),
    # две мутации одной функции гасят друг друга
    "пара": ("def h(n):\n    x = n + 1\n    y = 2\n    return x + y\n\n\ndef late():\n    return h(1)\n",
             "import subprocess, sys, m\ndef test_1():\n    m.h(5)\n    assert subprocess.run([sys.executable, '-c', "
             "'import m; assert m.late() == 4']).returncode == 0\n", [("n + 1", "n + 2"), ("y = 2", "y = 1")], ["поймана", "поймана"]),
}


@pytest.mark.parametrize("name", CASES)
def test_same_verdict_as_separate_run(repo, tmp_path, monkeypatch, capsys, name):
    """Случаи, где быстрый путь ошибался до самопроверки."""
    mark = tmp_path / "mark"
    monkeypatch.setenv("ECHO_TEST_MARK", str(mark))
    code, test, mutations, expected = CASES[name]
    quick = verdicts(repo(code=code, test=test), *mutations)
    if expected:
        assert quick == expected
        assert verdicts(tmp_path / "r", *mutations, slow=True) == quick
    else:
        # прежний способ сам делит этот файл между запусками, сравнивать с ним нечего
        assert quick == ["поймана", "выжила"]
        assert "[test_m.py::test_2]" in capsys.readouterr().out


def test_interrupt_takes_children(repo, tmp_path):
    """SIGTERM посреди зависшего теста: процесс, который он запустил, не остается."""
    pid = tmp_path / "pid"
    root = repo(code="def a():\n    return 1\n", test=f"import subprocess, m\ndef test_1():\n    m.a()\n    p = subprocess.Popen(['sleep', '987'])\n"
                f"    open({str(pid)!r}, 'w').write(str(p.pid))\n    p.wait()\n")
    (tmp_path / "m.json").write_text(json.dumps([["m.py", "return 1", "return 2"]]), encoding="utf-8")
    run = f"import sys, mutate; mutate.check.__defaults__ = ({str(root)!r}, False); sys.exit(mutate.main({[str(tmp_path / 'm.json'), '--', *COMMAND]!r}))"
    p = subprocess.Popen([sys.executable, "-c", run], env={**os.environ, "PYTHONPATH": str(SCRIPTS)}, stdout=subprocess.DEVNULL)
    end = time.time() + 30
    while not (pid.exists() and pid.read_text()) and time.time() < end:
        time.sleep(0.05)
    p.send_signal(signal.SIGTERM)
    p.wait(30)
    child = int(pid.read_text())
    while time.time() < end and Path(f"/proc/{child}").exists() and ") Z " not in Path(f"/proc/{child}/stat").read_text():
        time.sleep(0.05)
    assert not Path(f"/proc/{child}").exists() or ") Z " in Path(f"/proc/{child}/stat").read_text()


def test_fast_path_only_for_plain_pytest(tmp_path):
    for c in (["pytest", "-n", "4"], ["pytest", "-n4"], ["sh", "-c", "pytest"], ["true"]):
        assert mutate.fast_command(c, "", tmp_path) is None, c


def test_overlapping_mutations_are_not_joined(repo):
    pairs = [("n < 0", "n < 1"), ("if n < 0:", "if n:"), ("range(3)", "range(4)"),
             ("return False", "return None")]
    texts, taken = mutate.together([("m.py", *p) for p in pairs], repo())
    assert len(taken) == 2
    assert "range(4)" in texts["m.py"]
