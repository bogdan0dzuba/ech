import json
import unittest
from datetime import datetime, timezone
from unittest import mock

import ci_times


def job(name, start, end, conclusion="success", number=1):
    stamp = "2026-12-23T10:%02d:%02dZ"
    return {"id": number, "name": name, "conclusion": conclusion,
            "started_at": stamp % divmod(start, 60), "completed_at": stamp % divmod(end, 60)}


RUN = {"id": 7, "run_attempt": 1, "created_at": "2026-12-23T10:00:00Z"}
FULL = [job("backend: часть 1 из 8", 20, 140), job("backend: часть 2 из 8", 30, 180), job("frontend", 10, 70),
        job("backend", 190, 200, number=55), job("Тильда в браузере (макет)", 0, 0, "skipped")]


def runs(n, **changed):
    return [{"machine": 2000, "part": 180, "wall": 250, **changed}] * n


class Measure(unittest.TestCase):
    def test_full_run(self):
        self.assertEqual(ci_times.measure(RUN, FULL), {"id": 7, "wall": 200, "machine": 120 + 150 + 60 + 10, "part": 150, "backend": 55})

    def test_unfit_runs_are_left_out(self):
        skipped = [{**j, "conclusion": "skipped"} if "часть" in j["name"] else j for j in FULL]
        self.assertIsNone(ci_times.measure(RUN, skipped))  # правка только документов
        self.assertIsNone(ci_times.measure({**RUN, "run_attempt": 2}, FULL))  # повтор: часы идут от первой попытки
        self.assertIsNone(ci_times.measure(RUN, FULL + [job("backend: типы", 0, 9, "failure")]))


class Verdict(unittest.TestCase):
    def test_growth_over_the_limit_is_named(self):
        for key in ("machine", "part"):
            base = runs(1)[0][key]
            lines, slower = ci_times.verdict(runs(5, **{key: base * 1.21}), runs(5))
            self.assertTrue(slower)
            self.assertEqual(sum("МЕДЛЕННЕЕ" in line for line in lines), 1)
            self.assertFalse(ci_times.verdict(runs(5, **{key: base * 1.19}), runs(5))[1])

    def test_queue_is_not_our_slowdown(self):
        lines, slower = ci_times.verdict(runs(5, wall=900), runs(5))
        self.assertFalse(slower)
        self.assertIn("весь прогон с очередью: 900 с, было 250 с (+260%)", lines)

    def test_too_few_runs_give_no_verdict(self):
        for now, before in ((4, 9), (9, 4)):
            lines, slower = ci_times.verdict(runs(now, machine=9000), runs(before))
            self.assertFalse(slower)
            self.assertIn("рано", lines[0])


class Week(unittest.TestCase):
    def test_reads_seven_days_and_stops_on_the_last_page(self):
        asked = []

        def gh(path):
            asked.append(path)
            return json.dumps({"jobs": FULL} if "/jobs" in path else {"workflow_runs": [RUN, {**RUN, "id": 8, "run_attempt": 2}]})

        with mock.patch.object(ci_times, "gh", gh):
            found = ci_times.week(datetime(2026, 12, 29, 2, tzinfo=timezone.utc))
        self.assertEqual([m["id"] for m in found], [7])
        self.assertIn("created=2026-12-22T02:00:00Z..2026-12-29T02:00:00Z", asked[0])
        self.assertEqual(sum("workflows/ci.yml" in a for a in asked), 1)


class Timings(unittest.TestCase):
    def test_line_is_found_in_the_log(self):
        data = {"run_id": "7", "sha": "a", "file_phases_seconds": {"tests/test_a.py": {"setup": 1, "call": 2, "teardown": 0}}}
        log = "2026-12-23T10:00:00.1Z шум {\n2026-12-23T10:00:01.1Z %s\n2026-12-23T10:00:02.1Z конец }\n" % json.dumps(data, separators=(",", ":"))
        with mock.patch.object(ci_times, "gh", lambda path: log):
            self.assertEqual(ci_times.timings(1), data)
        with mock.patch.object(ci_times, "gh", lambda path: "журнал старой версии"):
            self.assertIsNone(ci_times.timings(1))


if __name__ == "__main__":
    unittest.main()
