"""Проверки раскладки, сбора времени и подготовки весов."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app" / "tests"))

from shard_distribution import MIGRATION_SECONDS, WORKERS_PER_PART, load_weights, shard_files, test_counts
from shard_timing import ShardTimings
from shard_timings import summarize, weights
from check_test_shards import check
from test_check_test_shards import reports


class DistributionTests(unittest.TestCase):
    def test_deterministic_and_complete(self):
        counts = {"f%02d" % i: i + 1 for i in range(40)}
        seconds = {f: count * (3 if count % 3 else 9) for f, count in counts.items()}
        for n in (1, 2, 3, 4, 5):
            result = shard_files(counts, n, seconds)
            self.assertEqual(set(result), set(counts))
            self.assertEqual(result, shard_files(dict(reversed(list(counts.items()))), n, seconds))
            self.assertEqual(set(result.values()), set(range(1, n + 1)))

    def test_new_file_uses_median_rate(self):
        counts = {"a": 10, "b": 10, "c": 10, "new": 10}
        # 2, 4 и 100 секунд на тест дают медиану 4, новый файл весит 40.
        result = shard_files(counts, 4, {"a": 20, "b": 40, "c": 1000})
        self.assertEqual(result["c"], 2)
        self.assertEqual(result["b"], 3)
        self.assertEqual(result["new"], 4)
        self.assertEqual(result["a"], 1)

    def test_migrations_reduce_first_part_load(self):
        counts = {str(i): 1 for i in range(24)}
        result = shard_files(counts, 4, {f: 10 for f in counts})
        loads = [MIGRATION_SECONDS * WORKERS_PER_PART, 0, 0, 0]
        for part in result.values():
            loads[part - 1] += 10
        self.assertLessEqual(max(loads) - min(loads), 10)

    def test_bad_weights_and_parts(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "weights.json"
            for value in ({"seconds": {"x": -1}}, {"seconds": {"x": float("nan")}},
                          {"seconds": {}, "lower_bounds_seconds": []}):
                p.write_text(json.dumps(value))
                with self.assertRaises(ValueError):
                    load_weights(p)
        with self.assertRaises(ValueError):
            shard_files({}, 0)

    def test_missing_and_duplicate_file_mutations(self):
        missing = reports()
        missing[2][1]["nodeids"] = []
        missing[2][1]["files"] = {}
        self.assertTrue(check(missing, 4))
        duplicate = reports()
        duplicate[2][1]["nodeids"].append(duplicate[0][1]["nodeids"][0])
        duplicate[2][1]["files"]["tests/test_0.py"] = 1
        errors = check(duplicate, 4)
        self.assertTrue(any("сразу в частях" in error for error in errors))
        self.assertTrue(any("повторяющиеся" in error for error in errors))

    def test_counts_from_files(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "tests/sub").mkdir(parents=True)
            (Path(d) / "tests/test_a.py").write_text("def test_1():\n    pass\nclass T:\n    async def test_2(self): pass\n")
            (Path(d) / "tests/sub/test_b.py").write_text("for x in []: pass\n")
            (Path(d) / "tests/helpers.py").write_text("def test_3(): pass\n")
            self.assertEqual(test_counts(d, "tests"), {"tests/test_a.py": 2, "tests/sub/test_b.py": 1})

    def test_repository_weights_readable(self):
        seconds, bounds = load_weights()
        self.assertTrue(seconds or bounds)


class TimingTests(unittest.TestCase):
    def test_phase_aggregation_and_weights(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            p = root / "shard.json"
            p.write_text(json.dumps({"files": {"tests/a.py": 2}}))
            collector = ShardTimings(p)
            for phase, duration in (("setup", 1), ("call", 3), ("teardown", 2), ("call", 4)):
                report = type("Report", (), {"nodeid": "tests/a.py::test", "when": phase,
                                              "duration": duration})()
                collector.pytest_runtest_logreport(report)
            collector.pytest_sessionfinish(None, 0)
            run = summarize(root)
            self.assertEqual(run["file_phases_seconds"]["tests/a.py"]["call"], 7)
            second = {"run_id": "second", "file_phases_seconds": {
                "tests/a.py": {"setup": 1, "call": 1, "teardown": 1}}}
            self.assertEqual(weights([run, second])["seconds"]["tests/a.py"], 6.5)
            with self.assertRaises(ValueError):
                weights([run, run])

    def test_missing_phase_or_duplicate_file_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            report = {"files": {"a": 1}, "file_phases_seconds": {"a": {"call": 1}}}
            (root / "shard.json").write_text(json.dumps(report))
            with self.assertRaises(ValueError):
                summarize(root)
            report["file_phases_seconds"]["a"] = {"setup": 0, "call": 1, "teardown": 0}
            for sub in ("one", "two"):
                (root / sub).mkdir()
                (root / sub / "shard.json").write_text(json.dumps(report))
            (root / "shard.json").unlink()
            with self.assertRaises(ValueError):
                summarize(root)


if __name__ == "__main__":
    unittest.main()
