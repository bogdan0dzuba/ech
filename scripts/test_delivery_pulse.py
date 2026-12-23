"""Пульс доставки (scripts/delivery_pulse.py, .github/workflows/delivery-pulse.yml)."""
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import delivery_pulse as dp
import yaml

WF = Path(__file__).resolve().parent.parent / ".github" / "workflows"
NOW = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)


def ago(minutes):
    return (NOW - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def run(minutes, conclusion="success", status="completed", ended=None):
    return {"created_at": ago(minutes), "updated_at": ago(minutes if ended is None else ended),
            "status": status, "conclusion": conclusion}


class Due(unittest.TestCase):
    def due(self, last, interval=15, cause=None):
        return dp.due(NOW, last, interval, cause)[0]

    def test_interval(self):
        self.assertTrue(self.due(None))
        self.assertFalse(self.due(run(14)))
        self.assertTrue(self.due(run(15)))

    def test_failure_waits_an_hour(self):
        for bad in ("failure", "timed_out", "startup_failure"):
            self.assertFalse(self.due(run(59, bad)))
            self.assertTrue(self.due(run(60, bad)))
        # вытесненный из очереди запуск не сбой
        self.assertTrue(self.due(run(15, "cancelled")))

    def test_unfinished(self):
        for status in ("queued", "pending", "waiting", "in_progress"):
            self.assertFalse(self.due(run(30, None, status)))
            self.assertTrue(self.due(run(60, None, status)))

    def test_cause(self):
        # публикатор закончил после начала прошлой синхронизации: ждать интервал нельзя, даже если она идет или упала
        for last in (run(5), run(5, "failure"), run(5, None, "in_progress")):
            self.assertTrue(self.due(last, cause=run(9, ended=2)))
        self.assertTrue(self.due(run(5), cause=run(9, ended=5)))
        # запуск в очереди прочитает свежее состояние сам
        self.assertFalse(self.due(run(5, None, "queued"), cause=run(9, ended=2)))
        # закончил раньше: синхронизация его результат уже видела
        self.assertFalse(self.due(run(5), cause=run(9, ended=6)))


OLD = {"id": 1, "created_at": "2020-01-01T00:00:00Z", "updated_at": "2020-01-01T00:01:00Z",
       "status": "completed", "conclusion": "success", "html_url": "u"}


def at(minute, **extra):
    """Запуск, созданный в 12:минута и законченный через минуту."""
    return {**OLD, "created_at": f"2026-12-23T12:{minute:02}:00Z", "updated_at": f"2026-12-23T12:{minute + 1:02}:00Z", **extra}


class Main(unittest.TestCase):
    def call(self, answers, run_id="77"):
        calls = []

        def gh(*args):
            calls.append(args)
            name = args[-1] if args[0] != "-X" else args[2]
            for key, value in answers.items():
                if key in name:
                    if isinstance(value, Exception):
                        raise value
                    return json.dumps(value)
            if "/runs?" in name:
                return json.dumps({"workflow_runs": [OLD]})
            return "" if args[0] == "-X" else json.dumps({"state": "active"})

        with mock.patch.object(dp, "gh", gh), redirect_stdout(io.StringIO()) as out, \
                mock.patch.dict(os.environ, GITHUB_REPOSITORY="o/r", GITHUB_RUN_ID=run_id):
            code = dp.main()
        self.asked = [a[0] for a in calls if a[0] != "-X"]
        return code, [a for a in calls if a[0] == "-X"], out.getvalue()

    def test_dispatch_without_inputs(self):
        code, sent, _ = self.call({})
        self.assertEqual(code, 0)
        self.assertEqual(sent, [("-X", "POST", f"repos/o/r/actions/workflows/{w}/dispatches", "-f", "ref=main")
                                for w in dp.INTERVALS])
        # запуск из ветки не сдвигает интервал
        self.assertTrue(all("runs?branch=main&" in a for a in self.asked if "/runs" in a))

    def test_disabled_is_not_started(self):
        for state in ("disabled_manually", "disabled_inactivity"):
            code, sent, out = self.call({"content-deliver.yml/runs": {"workflow_runs": [OLD]}, "content-deliver.yml": {"state": state}})
            self.assertEqual((code, len(sent)), (0, len(dp.INTERVALS) - 1))
            self.assertIn("content-deliver.yml: выключен", out)

    def test_one_failure_does_not_stop_others(self):
        code, sent, out = self.call({"site-blog-sync.yml": RuntimeError("HTTP 502")})
        self.assertEqual((code, len(sent)), (1, len(dp.INTERVALS) - 1))
        self.assertIn("::error::site-blog-sync.yml: RuntimeError: HTTP 502", out)

    def test_broken_answer_does_not_stop_others(self):
        for bad in (None, [], {}, {"workflow_runs": [{"created_at": None}]}):
            code, sent, _ = self.call({"content-deliver.yml/runs": bad})
            self.assertEqual((code, len(sent)), (1, len(dp.INTERVALS) - 1), bad)
        # без окна пульса доставки все равно идут, но пульс красный
        code, sent, _ = self.call({"delivery-pulse.yml/runs": RuntimeError("HTTP 502")})
        self.assertEqual((code, len(sent)), (1, len(dp.INTERVALS)))

    def pulse(self, prev, me, reds):
        """Пульс, созданный в 12:me, после отработавшего в 12:prev; между ними вытесненный. Доставка статей: reds и зеленый после них."""
        pulses = [at(me, id=77, status="in_progress", conclusion=None), at(me - 1, id=76, conclusion="cancelled"), at(prev, id=75)]
        return self.call({"delivery-pulse.yml/runs": {"workflow_runs": pulses},
                          "content-deliver.yml/runs": {"workflow_runs": [at(50), *reds]}})

    def test_red_delivery_is_reported_once(self):
        # код 3 доставки красный один раз, следующий запуск уже зеленый: сигнал не должен пропасть
        for bad in ("failure", "timed_out", "startup_failure"):
            red = at(20, conclusion=bad, html_url="https://x/red")
            code, sent, out = self.pulse(10, 30, [red])
            self.assertEqual(code, 1)
            self.assertIn("::error::content-deliver.yml: доставка закончилась сбоем", out)
            self.assertIn("https://x/red", out)
            # соседние доставки запущены
            self.assertGreaterEqual(len(sent), len(dp.INTERVALS) - 1)
            self.assertEqual(self.pulse(30, 40, [red])[0], 0)   # следующий пульс молчит
            self.assertEqual(self.pulse(5, 15, [red])[0], 0)    # закончился после создания пульса: сообщит следующий
        # границы: закончился ровно в момент создания пульса (12:21) принадлежит ему, а не следующему
        self.assertEqual(self.pulse(10, 21, [red])[0], 1)
        self.assertEqual(self.pulse(21, 30, [red])[0], 0)
        for quiet in ("cancelled", "skipped"):
            self.assertEqual(self.pulse(10, 30, [at(20, conclusion=quiet)])[0], 0)

    def test_window_and_finish_time(self):
        # доставка создана до прошлого пульса, а закончилась после него: сообщает этот
        long = at(8, conclusion="failure", updated_at="2026-12-23T12:20:00Z")
        self.assertEqual(self.pulse(10, 30, [long])[0], 1)
        # окно от ближайшего отработавшего пульса, в том числе красного, а не от самого старого
        pulses = [at(30, id=77, conclusion=None), at(25, id=76, conclusion="failure"), at(10, id=75)]
        with mock.patch.object(dp, "gh", return_value=json.dumps({"workflow_runs": pulses})), \
                mock.patch.dict(os.environ, GITHUB_RUN_ID="77"):
            since, until = dp.window("b", NOW)
        self.assertEqual((since.minute, until.minute), (25, 30))

    def test_first_pulse_is_quiet(self):
        code, _, _ = self.call({"delivery-pulse.yml/runs": {"workflow_runs": []},
                                "content-deliver.yml/runs": {"workflow_runs": [at(20, conclusion="failure")]}})
        self.assertEqual(code, 0)

    def test_cause_skips_displaced_and_unfinished(self):
        # вытесненный «Запуск API» новее, но публикатор закончил только что; идущий не причина: статья еще может не слиться
        answer = {"workflow_runs": [at(8, conclusion="cancelled"), at(2, updated_at="2026-12-23T12:07:00Z")]}
        with mock.patch.object(dp, "gh", side_effect=lambda a: json.dumps(answer)) as gh:
            self.assertEqual(dp.last_cause("b", "launch-api.yml")["updated_at"], "2026-12-23T12:07:00Z")
        self.assertIn("status=completed", gh.call_args[0][0])


class Workflow(unittest.TestCase):
    @staticmethod
    def load(name):
        wf = yaml.safe_load((WF / name).read_text(encoding="utf-8"))
        return wf, wf.get("on", wf.get(True))

    def test_intervals(self):
        self.assertEqual(dp.INTERVALS, {"site-blog-sync.yml": 15, "content-deliver.yml": 20,
                                        "blog-deliver.yml": 30, "content-input.yml": 60})

    def test_targets_accept_dispatch_and_keep_schedule(self):
        for name in dp.INTERVALS:
            wf, on = self.load(name)
            self.assertIn("workflow_dispatch", on, name)
            self.assertIn("schedule", on, name)
            self.assertFalse(wf["concurrency"]["cancel-in-progress"], name)
            for key, spec in ((on["workflow_dispatch"] or {}).get("inputs") or {}).items():
                self.assertIs(spec.get("default"), False, f"{name}: {key}")

    def test_triggers_exist_and_do_not_loop(self):
        wf, on = self.load("delivery-pulse.yml")
        names = {yaml.safe_load(p.read_text(encoding="utf-8"))["name"]: p.name for p in WF.glob("*.yml")}
        self.assertEqual(on["workflow_run"]["types"], ["completed"])
        sources = on["workflow_run"]["workflows"]
        self.assertLessEqual(set(sources), set(names))
        files = {names[s] for s in sources}
        self.assertFalse(files & (set(dp.INTERVALS) | {"delivery-pulse.yml"}))
        self.assertLessEqual(set(dp.CAUSES.values()), files)

    def test_no_secrets_and_narrow_rights(self):
        text = (WF / "delivery-pulse.yml").read_text(encoding="utf-8")
        wf, _ = self.load("delivery-pulse.yml")
        self.assertEqual(wf["permissions"], {"contents": "read", "actions": "write"})
        self.assertNotIn("secrets.", text)
        self.assertNotIn("github.event.", text)
        self.assertEqual(wf["jobs"]["pulse"]["if"], "${{ github.ref == 'refs/heads/main' }}")
        self.assertFalse(wf["concurrency"]["cancel-in-progress"])
        self.assertEqual(wf["jobs"]["pulse"]["steps"][0]["with"]["ref"], "main")
        self.assertIs(wf["jobs"]["pulse"]["steps"][0]["with"]["persist-credentials"], False)
        self.assertNotIn("environment", wf["jobs"]["pulse"])


if __name__ == "__main__":
    unittest.main()
