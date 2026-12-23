"""Хуки частей CI (conftest.py) вместе со сверкой scripts/check_test_shards.py на маленьком наборе."""
import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
CHECK = HERE.parents[1] / "scripts" / "check_test_shards.py"


def run(root, opts="", extra=None):
    """Две части и полный список, как в ci.yml; (коды pytest, код сверки, вывод сверки)."""
    tests, out = root / "tests", root / "reports"
    tests.mkdir()
    for name in ("conftest.py", "helpers.py", "shard_distribution.py", "shard_timing.py"):
        shutil.copy(HERE / name, tests)
    for k in range(4):
        (tests / ("test_s%d.py" % k)).write_text("def test_a():\n    pass\n\n\ndef test_b():\n    pass\n")
    if extra:
        (tests / extra).write_text("def test_c():\n    pass\n")
    # тяжелее миграций, которые раскладка записывает части 1: иначе ей не досталось бы ни одного из четырех файлов
    weights = {"seconds": {"tests/test_s%d.py" % k: 100 for k in range(4)}}
    (tests / "shard_weights.json").write_text(json.dumps(weights))
    (root / "pytest.ini").write_text("[pytest]\ntestpaths = tests\naddopts = %s\n" % opts)
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("ECHO_TEST", "PYTEST", "DATABASE_URL"))}

    def one(part):
        (out / part).mkdir(parents=True)
        env = {**clean, "PYTHONPATH": str(HERE.parent)}
        if part == "full":
            env["ECHO_TEST_FULL_REPORT"] = str(out / part / "full.json")
        else:
            env.update(ECHO_TEST_SHARD=part + "/2", ECHO_TEST_SHARD_REPORT=str(out / part / "shard.json"))
        cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"] + ["--collect-only"] * (part == "full")
        return subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True, timeout=120).returncode

    with ThreadPoolExecutor(3) as pool:
        codes = list(pool.map(one, ("1", "2", "full")))
    done = subprocess.run([sys.executable, "-I", str(CHECK), str(out), "2"], capture_output=True, text=True)
    return codes, done.returncode, done.stdout


def test_parts_cover_everything(tmp_path):
    codes, code, text = run(tmp_path)
    assert (codes, code) == ([0, 0, 0], 0), text
    assert "8 тестов в 2 частях" in text


@pytest.mark.parametrize("opts", ['-k "not test_a or not s1"', "--deselect tests/test_s1.py::test_a"])
def test_common_selection_is_noticed(tmp_path, opts):
    """Отбор, общий для частей и полного списка (addopts), убирает тест с обеих сторон: сверка обязана отказать."""
    codes, code, text = run(tmp_path, opts)
    assert codes == [0, 0, 0]
    assert code == 1 and "1 тестов не достались ни одной части, например tests/test_s1.py::test_a" in text


def test_file_outside_layout_stops_part(tmp_path):
    codes, code, _ = run(tmp_path, extra="odd_test.py")
    assert codes == [4, 4, 0] and code == 1


def test_long_files_go_first(tmp_path):
    """Воркеры берут файлы в порядке сбора: сначала долгие по весам, внутри файла порядок прежний."""
    tests = tmp_path / "tests"
    tests.mkdir()
    for name in ("conftest.py", "helpers.py", "shard_distribution.py", "shard_timing.py"):
        shutil.copy(HERE / name, tests)
    for k in range(3):
        (tests / ("test_s%d.py" % k)).write_text("def test_b():\n    pass\n\n\ndef test_a():\n    pass\n")
    (tests / "shard_weights.json").write_text(json.dumps(
        {"seconds": {"tests/test_s0.py": 5, "tests/test_s1.py": 1, "tests/test_s2.py": 50}}))
    (tmp_path / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n")
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("ECHO_TEST", "PYTEST", "DATABASE_URL"))}
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--collect-only"],
                          cwd=tmp_path, env={**clean, "PYTHONPATH": str(HERE.parent), "ECHO_TEST_SHARD": "1/1"},
                          capture_output=True, text=True, timeout=120)
    ids = [line for line in done.stdout.splitlines() if "::" in line]
    assert ids == ["tests/test_s%d.py::test_%s" % (k, t) for k in (2, 0, 1) for t in "ba"], done.stdout + done.stderr
