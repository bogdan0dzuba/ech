import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import ci_times


def job(name, start, end, conclusion="success", number=1):
    stamp = "2026-12-23T10:%02d:%02dZ"
    return {"id": number, "name": name, "conclusion": conclusion,
            "started_at": stamp % divmod(start, 60), "completed_at": stamp % divmod(end, 60)}


RUN = {"id": 7, "run_attempt": 1, "created_at": "2026-12-23T10:00:00Z"}
FULL = [job("backend: часть 1 из 8", 20, 140), job("backend: часть 2 из 8", 30, 180), job("frontend", 0, 170),
        job("backend", 190, 200, number=55), job("Тильда в браузере (макет)", 0, 0, "skipped")]


def runs(n, **changed):
    return [{"machine": 2000, "part": 180, "wall": 250, **changed}] * n


class Measure(unittest.TestCase):
    def test_full_run(self):
        self.assertEqual(ci_times.measure(RUN, FULL), {"id": 7, "wall": 200, "machine": 120 + 150 + 170 + 10, "part": 150, "backend": 55})

    def test_unfit_runs_are_left_out(self):
        skipped = [{**j, "conclusion": "skipped"} if "часть" in j["name"] else j for j in FULL]
        self.assertIsNone(ci_times.measure(RUN, skipped))  # правка только документов
        self.assertIsNone(ci_times.measure({**RUN, "run_attempt": 2}, FULL))  # повтор: часы идут от первой попытки
        self.assertIsNone(ci_times.measure(RUN, FULL + [job("backend: типы", 0, 9, "failure")]))


class Verdict(unittest.TestCase):
    def test_growth_over_the_limit_is_named(self):
        for key in ("machine", "part"):
            base = runs(1)[0][key]
            lines, slower = ci_times.verdict(runs(15, **{key: base * 1.21}), runs(15))
            self.assertTrue(slower)
            self.assertEqual(sum("МЕДЛЕННЕЕ" in line for line in lines), 1)
            self.assertFalse(ci_times.verdict(runs(15, **{key: base * 1.19}), runs(15))[1])

    def test_queue_is_not_our_slowdown(self):
        lines, slower = ci_times.verdict(runs(15, wall=900), runs(15))
        self.assertFalse(slower)
        self.assertIn("весь прогон с очередью: 900 с, было 250 с (+260%)", lines)

    def test_one_odd_run_does_not_decide(self):
        self.assertFalse(ci_times.verdict(runs(14) + runs(1, machine=9000), runs(15))[1])

    def test_too_few_runs_give_no_verdict(self):
        for now, before in ((14, 19), (19, 14)):
            lines, slower = ci_times.verdict(runs(now, machine=9000), runs(before))
            self.assertIsNone(slower)
            self.assertIn("рано", lines[0])


DATA = {"run_id": "7", "sha": "a", "file_phases_seconds": {"tests/test_a.py": {"setup": 1, "call": 2, "teardown": 0}}}


def log(data):
    return "2026-12-23T10:00:00.1Z шум {\n2026-12-23T10:00:01.1Z %s\n2026-12-23T10:00:02.1Z конец }\n" % json.dumps(
        data, separators=(",", ":"))


class Week(unittest.TestCase):
    def test_every_day_gives_the_same_share(self):
        asked = []

        def gh(path):
            asked.append(path)
            return json.dumps({"jobs": FULL} if "/jobs" in path else {"workflow_runs": [{**RUN, "run_attempt": 2}] + [RUN] * 9})

        with mock.patch.object(ci_times, "gh", gh):
            found = ci_times.week(datetime(2026, 12, 29, 2, tzinfo=timezone.utc))
        self.assertEqual(len(found), 7 * ci_times.PER_DAY)
        lists = sorted(a for a in asked if "workflows/ci.yml" in a)
        self.assertEqual(len(lists), 7)
        self.assertTrue(all("event=pull_request" in a and "status=success" in a for a in lists))
        self.assertIn("created=2026-12-22T02:00:00Z..2026-12-23T02:00:00Z", lists[0])
        self.assertIn("created=2026-12-28T02:00:00Z..2026-12-29T02:00:00Z", lists[-1])


class Timings(unittest.TestCase):
    def test_line_is_found_in_the_log(self):
        with mock.patch.object(ci_times, "gh", lambda path: log(DATA)):
            self.assertEqual(ci_times.timings(1), DATA)
        with mock.patch.object(ci_times, "gh", lambda path: "журнал старой версии"):
            self.assertIsNone(ci_times.timings(1))
        with mock.patch.object(ci_times, "gh", side_effect=subprocess.CalledProcessError(1, "gh")):
            self.assertIsNone(ci_times.timings(1))


class Main(unittest.TestCase):
    """Поддельный GitHub: сутки до недельной границы считаются прошлой неделей."""

    def run_main(self, *args, now=170, before=170, logs=9, broken=False, empty=False, garbled=None, main_broken=False):
        start = datetime.now(timezone.utc)

        def gh(path):
            if broken:
                raise subprocess.CalledProcessError(1, "gh", stderr="HTTP 502")
            if garbled:
                return garbled
            if main_broken and "branch=main" in path:
                raise subprocess.TimeoutExpired("gh", 60)
            if empty and "event=pull_request" in path:
                return json.dumps({"workflow_runs": []})
            if "/logs" in path:
                n = int(path.split("/jobs/")[1].split("/")[0])
                return log({**DATA, "run_id": str(n)}) if n <= logs else "без замеров"
            if "/jobs" in path:
                run = int(path.split("/runs/")[1].split("/")[0])
                end = before if run >= 100 else now
                return json.dumps({"jobs": [job("backend: часть 1 из 8", 0, end), job("backend", 170, 171, number=run)]})
            if "branch=main&event=push" in path:
                return json.dumps({"workflow_runs": [{**RUN, "id": n} for n in range(1, 10)]})
            until = datetime.fromisoformat(path.split("..")[1].split("&")[0])
            old = (start - until).total_seconds() > 6.5 * 86400
            return json.dumps({"workflow_runs": [{**RUN, "id": 100 if old else 1}] * 3})

        out = io.StringIO()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(ci_times, "gh", gh), contextlib.redirect_stdout(out):
            target = Path(d) / "w.json"
            with mock.patch.object(ci_times, "WEIGHTS", target):
                code = ci_times.main(list(args))
            return code, out.getvalue(), json.loads(target.read_text(encoding="utf-8")) if target.exists() else None

    def test_codes(self):
        self.assertEqual(self.run_main()[0], 0)
        self.assertEqual(self.run_main(now=230)[0], 1)
        self.assertEqual(self.run_main(before=230)[0], 0)  # стало быстрее
        code, text, _ = self.run_main(broken=True)
        self.assertEqual((code, "HTTP 502" in text), (2, True))  # сбой GitHub это не замедление

    def test_nothing_to_compare_is_not_a_good_result(self):
        for logs in (9, 0):
            code, text, _ = self.run_main(empty=True, logs=logs)
            self.assertEqual((code, "Сравнивать рано" in text), (2, True))

    def test_unreadable_answer_is_not_a_slowdown(self):
        for answer in ("<html>502</html>", "[]", "null", '{"workflow_runs": null}', "{}"):
            code, text, _ = self.run_main(garbled=answer)
            self.assertEqual((code, "не измерена" in text), (2, True), answer)

    def test_slowdown_is_kept_when_the_logs_fail(self):
        for args in ((), ("--weights",)):
            code, text, _ = self.run_main(*args, now=230, main_broken=True)
            self.assertEqual((code, "МЕДЛЕННЕЕ" in text), (1, True))
        self.assertEqual(self.run_main(main_broken=True)[0], 0)
        self.assertEqual(self.run_main("--weights", main_broken=True)[0], 2)

    def test_weights_are_written_only_when_asked(self):
        self.assertIsNone(self.run_main()[2])
        saved = self.run_main("--weights")[2]
        self.assertEqual((saved["runs"], saved["seconds"]), (["1", "2", "3"], {"tests/test_a.py": 3}))
        code, text, saved = self.run_main("--weights", logs=2)
        self.assertEqual((code, saved), (2, None))
        self.assertIn("не пересчитаны", text)
        self.assertEqual(self.run_main(logs=2)[0], 0)


if __name__ == "__main__":
    unittest.main()
