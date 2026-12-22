"""Быстрый путь scripts/mutate.py (плагин scripts/mutate_fork.py): итоги те же, что у отдельных запусков."""
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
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


def test_fast_path_only_for_plain_pytest(tmp_path):
    for c in (["pytest", "-n", "4"], ["pytest", "-n4"], ["sh", "-c", "pytest"], ["true"]):
        assert mutate.fast_command(c, "", tmp_path) is None, c


def test_overlapping_mutations_are_not_joined(repo):
    pairs = [("n < 0", "n < 1"), ("if n < 0:", "if n:"), ("range(3)", "range(4)")]
    texts, taken = mutate.together([("m.py", *p) for p in pairs], repo())
    assert len(taken) == 2
    assert "range(4)" in texts["m.py"]
