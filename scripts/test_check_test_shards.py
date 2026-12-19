"""Проверки распределения и сверки частей серверных тестов."""
import json
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from check_test_shards import check, collection_digest

HERE = Path(__file__).resolve().parent


def reports(n=4):
    groups = [["tests/test_%d.py::test_%d" % (k, j) for j in range(k + 1)] for k in range(n)]
    ids = [i for group in groups for i in group]
    return [("part%d.json" % (k + 1), {
        "shard": k + 1, "of": n, "total": len(ids), "collection_sha256": collection_digest(ids),
        "nodeids": group, "files": dict(Counter(i.split("::", 1)[0] for i in group)),
    }) for k, group in enumerate(groups)]


class CheckTests(unittest.TestCase):
    def test_full_cover(self):
        for n in (1, 2, 4, 5):
            self.assertEqual(check(reports(n), n), [])

    def test_missing_and_duplicate_parts(self):
        rs = reports()
        self.assertTrue(any("нет отчета частей: 4" in e for e in check(rs[:-1], 4)))
        self.assertTrue(any("уже была" in e for e in check(rs + [rs[0]], 4)))
        self.assertTrue(check([], 4))

    def test_overlap_and_missing_test_with_same_count(self):
        rs = reports()
        rs[1][1]["nodeids"][0] = rs[0][1]["nodeids"][0]
        self.assertTrue(any("повторяющиеся" in e for e in check(rs, 4)))
        rs = reports()
        rs[1][1]["nodeids"][0] = "tests/test_1.py::another"
        self.assertTrue(any("полным набором" in e for e in check(rs, 4)))

    def test_file_split_across_parts(self):
        rs = reports()
        rs[1][1]["nodeids"][0] = "tests/test_0.py::different"
        self.assertTrue(any("сразу в частях" in e for e in check(rs, 4)))

    def test_lost_test(self):
        rs = reports()
        rs[2][1]["nodeids"].pop()
        self.assertTrue(any("покрыли" in e for e in check(rs, 4)))

    def test_different_collections(self):
        rs = reports()
        rs[2][1]["collection_sha256"] = "0" * 64
        self.assertTrue(any("разный набор" in e for e in check(rs, 4)))

    def test_bad_reports(self):
        for key, value in (("shard", True), ("of", 2), ("total", -1), ("files", []),
                           ("nodeids", [None]), ("collection_sha256", "bad")):
            with self.subTest(key=key):
                rs = reports()
                rs[0][1][key] = value
                self.assertTrue(check(rs, 4))
        for value in (None, [], {}, {"shard": 1}):
            self.assertTrue(check([("bad", value)], 4))
        self.assertTrue(check(reports(), 0))

    def test_wrong_file_counts(self):
        rs = reports()
        rs[0][1]["files"] = {"other": 1}
        self.assertTrue(any("по файлам" in e for e in check(rs, 4)))

    def test_cli_nested_and_invalid(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for name, report in reports():
                sub = root / (name + "-artifact")
                sub.mkdir()
                (sub / "shard.json").write_text(json.dumps(report), encoding="utf-8")
            cmd = [sys.executable, "-I", str(HERE / "check_test_shards.py"), d]
            self.assertEqual(subprocess.run(cmd + ["4"], capture_output=True).returncode, 0)
            self.assertEqual(subprocess.run(cmd + ["bad"], capture_output=True).returncode, 2)
            (root / "bad.json").write_text("{", encoding="utf-8")
            self.assertEqual(subprocess.run(cmd + ["4"], capture_output=True).returncode, 1)


class LayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        src = (HERE.parent / "app" / "tests" / "conftest.py").read_text(encoding="utf-8")
        start = src.index("def shard_files")
        end = src.index("\n\n\n", start)
        ns = {}
        exec(src[start:end], ns)  # noqa: S102
        cls.shard_files = staticmethod(ns["shard_files"])

    def test_every_file_once_and_stable(self):
        counts = {"f%02d" % i: (i * 7) % 13 + 1 for i in range(40)}
        for n in (1, 2, 3, 4, 5):
            owner = self.shard_files(counts, n)
            self.assertEqual(set(owner), set(counts))
            self.assertTrue(all(1 <= v <= n for v in owner.values()))
            self.assertEqual(set(owner.values()), set(range(1, n + 1)))
            self.assertEqual(owner, self.shard_files(dict(reversed(list(counts.items()))), n))

    def test_balanced(self):
        counts = {"a": 50, "b": 40, "c": 30, "d": 20, "e": 10}
        owner = self.shard_files(counts, 4)
        loads = [sum(c for f, c in counts.items() if owner[f] == k) for k in range(1, 5)]
        self.assertLessEqual(max(loads) - min(loads), 30)


if __name__ == "__main__":
    unittest.main()
