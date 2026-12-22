"""Проверки распределения и сверки частей серверных тестов."""
import json
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from check_test_shards import check

HERE = Path(__file__).resolve().parent


def reports(n=4):
    groups = [["tests/test_%d.py::test_%d" % (k, j) for j in range(k + 1)] for k in range(n)]
    ids = [i for group in groups for i in group]
    return [("part%d.json" % (k + 1), {
        "shard": k + 1, "of": n,
        "nodeids": group, "files": dict(Counter(i.split("::", 1)[0] for i in group)),
    }) for k, group in enumerate(groups)] + [("full.json", {"full": ids})]


class CheckTests(unittest.TestCase):
    def test_full_cover(self):
        for n in (1, 2, 4, 5):
            self.assertEqual(check(reports(n), n), [])

    def test_missing_and_duplicate_parts(self):
        rs = reports()
        self.assertTrue(any("нет отчета частей: 4" in e for e in check(rs[:3] + rs[4:], 4)))
        self.assertTrue(any("уже была" in e for e in check(rs + [rs[0]], 4)))
        self.assertTrue(check([], 4))

    def test_overlap_and_missing_test_with_same_count(self):
        rs = reports()
        rs[1][1]["nodeids"][0] = rs[0][1]["nodeids"][0]
        self.assertTrue(any("повторяющиеся" in e for e in check(rs, 4)))
        rs = reports()
        rs[1][1]["nodeids"][0] = "tests/test_1.py::another"
        self.assertTrue(any("не достались" in e for e in check(rs, 4)))

    def test_file_split_across_parts(self):
        rs = reports()
        rs[1][1]["nodeids"][0] = "tests/test_0.py::different"
        self.assertTrue(any("сразу в частях" in e for e in check(rs, 4)))

    def test_lost_test(self):
        rs = reports()
        rs[2][1]["nodeids"].pop()
        self.assertTrue(any("не достались" in e for e in check(rs, 4)))

    def test_full_list(self):
        rs = reports()
        self.assertTrue(any("нет полного списка" in e for e in check(rs[:-1], 4)))
        self.assertTrue(any("повторяется" in e for e in check(rs + rs[-1:], 4)))
        for bad in ([], None, [1], ["a", "a"], "abc"):
            self.assertTrue(any("неверен" in e for e in check(rs[:-1] + [("full", {"full": bad})], 4)), bad)
        # часть с ключом full не заменяет полный список собой
        self.assertTrue(check(rs[1:-1] + [("x", {**rs[0][1], "full": rs[-1][1]["full"]})], 4))
        self.assertTrue(check(rs + [("x", {**rs[0][1], "full": ["a"]})], 4))
        rs[0] = ("x", {**rs[0][1], "full": rs[0][1]["nodeids"]})
        self.assertTrue(any("неверен" in e or "повторяется" in e for e in check(rs, 4)))
        rs = reports()
        rs[-1][1]["full"] = rs[-1][1]["full"] + ["tests/test_new.py::test_a"]
        self.assertTrue(any("test_new.py" in e and "не достались" in e for e in check(rs, 4)))
        rs = reports()
        rs[-1][1]["full"] = rs[-1][1]["full"][1:]
        self.assertTrue(any("не в полном списке" in e for e in check(rs, 4)))

    def test_bad_reports(self):
        for key, value in (("shard", True), ("of", 2), ("files", []), ("nodeids", [None]), ("nodeids", [])):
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
            (root / "full.json-artifact" / "shard.json").write_text('{"full": ["tests/test_new.py::test_a"]}', encoding="utf-8")
            self.assertEqual(subprocess.run(cmd + ["4"], capture_output=True).returncode, 1)
            (root / "bad.json").write_text("{", encoding="utf-8")
            self.assertEqual(subprocess.run(cmd + ["4"], capture_output=True).returncode, 1)


if __name__ == "__main__":
    unittest.main()
