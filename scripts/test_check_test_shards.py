"""Тесты сверки частей серверных тестов (scripts/check_test_shards.py) и раскладки файлов (app/tests/conftest.py)."""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from check_test_shards import check

HERE = Path(__file__).resolve().parent


def rep(k, n, total, files):
    return ("part%d.json" % k, {"shard": k, "of": n, "total": total, "files": files})


class CheckTests(unittest.TestCase):
    def test_full_cover_passes(self):
        self.assertEqual(check([rep(1, 2, 5, {"a": 3}), rep(2, 2, 5, {"b": 2})], 2), [])

    def test_missing_part_fails(self):
        errs = check([rep(1, 2, 5, {"a": 3})], 2)
        self.assertTrue(any("нет отчета частей: 2" in e for e in errs), errs)

    def test_no_reports_fails(self):
        self.assertTrue(check([], 3))

    def test_duplicate_part_fails(self):
        errs = check([rep(1, 2, 5, {"a": 3}), rep(1, 2, 5, {"a": 3}), rep(2, 2, 5, {"b": 2})], 2)
        self.assertTrue(any("уже была" in e for e in errs), errs)

    def test_lost_file_fails(self):
        errs = check([rep(1, 2, 6, {"a": 3}), rep(2, 2, 6, {"b": 2})], 2)
        self.assertTrue(any("5 тестов из 6" in e for e in errs), errs)

    def test_overlap_fails(self):
        errs = check([rep(1, 2, 5, {"a": 3}), rep(2, 2, 5, {"a": 2})], 2)
        self.assertTrue(any("сразу в частях" in e for e in errs), errs)

    def test_different_collections_fail(self):
        errs = check([rep(1, 2, 5, {"a": 3}), rep(2, 2, 6, {"b": 2})], 2)
        self.assertTrue(any("разный набор" in e for e in errs), errs)

    def test_wrong_part_count_fails(self):
        errs = check([rep(1, 3, 5, {"a": 3}), rep(2, 3, 5, {"b": 2})], 2)
        self.assertTrue(any("частей 3" in e for e in errs), errs)
        errs = check([rep(1, 2, 5, {"a": 3}), rep(2, 2, 5, {"b": 2}), rep(3, 2, 5, {})], 2)
        self.assertTrue(errs)

    def test_broken_report_fails(self):
        self.assertTrue(check([("x.json", {"shard": 1})], 1))
        self.assertTrue(check([("x.json", [1, 2])], 1))

    def test_cli_unreadable_file_fails(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "p1.json").write_text("{", encoding="utf-8")
            r = subprocess.run([sys.executable, "-I", str(HERE / "check_test_shards.py"), d, "1"], capture_output=True)
            self.assertEqual(r.returncode, 1)

    def test_cli_passes_and_finds_nested(self):
        with tempfile.TemporaryDirectory() as d:
            for k, files in ((1, {"a": 3}), (2, {"b": 2})):
                sub = Path(d) / ("backend-shard-%d" % k)
                sub.mkdir()
                (sub / "shard.json").write_text(json.dumps(rep(k, 2, 5, files)[1]), encoding="utf-8")
            r = subprocess.run([sys.executable, "-I", str(HERE / "check_test_shards.py"), d, "2"], capture_output=True,
                               text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class LayoutTests(unittest.TestCase):
    """Раскладка из conftest без pytest: функция чистая, импортируем ее из исходника."""

    @classmethod
    def setUpClass(cls):
        src = (HERE.parent / "app" / "tests" / "conftest.py").read_text(encoding="utf-8")
        start = src.index("def shard_files")
        end = src.index("\n\n\n", start)
        ns = {}
        exec(src[start:end], ns)  # noqa: S102 - собственный код репозитория
        cls.shard_files = staticmethod(ns["shard_files"])

    def test_every_file_in_exactly_one_part(self):
        counts = {"f%02d" % i: (i * 7) % 13 + 1 for i in range(40)}
        for n in (1, 2, 3, 5):
            owner = self.shard_files(counts, n)
            self.assertEqual(set(owner), set(counts))
            self.assertTrue(all(1 <= v <= n for v in owner.values()))

    def test_balanced_and_stable(self):
        counts = {"a": 50, "b": 40, "c": 30, "d": 20, "e": 10}
        owner = self.shard_files(counts, 2)
        loads = [sum(c for f, c in counts.items() if owner[f] == k) for k in (1, 2)]
        self.assertLessEqual(abs(loads[0] - loads[1]), 10)
        self.assertEqual(owner, self.shard_files(dict(reversed(list(counts.items()))), 2))


if __name__ == "__main__":
    unittest.main()
