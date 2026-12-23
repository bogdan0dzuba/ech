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


class Main(unittest.TestCase):
    def call(self, answers):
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
                old = {"created_at": "2020-01-01T00:00:00Z", "updated_at": "2020-01-01T00:01:00Z",
                       "status": "completed", "conclusion": "success"}
                return json.dumps({"workflow_runs": [old]})
            return "" if args[0] == "-X" else json.dumps({"state": "active"})

        with mock.patch.object(dp, "gh", gh), mock.patch.dict(os.environ, GITHUB_REPOSITORY="o/r"), \
                redirect_stdout(io.StringIO()) as out:
            code = dp.main()
        return code, [a for a in calls if a[0] == "-X"], out.getvalue()

    def test_dispatch_without_inputs(self):
        code, sent, _ = self.call({})
        self.assertEqual(code, 0)
        self.assertEqual(sent, [("-X", "POST", f"repos/o/r/actions/workflows/{w}/dispatches", "-f", "ref=main")
                                for w in dp.INTERVALS])

    def test_disabled_is_not_started(self):
        code, sent, out = self.call({"content-deliver.yml": {"state": "disabled_manually"}})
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

    def test_queries(self):
        # запуск из ветки не сдвигает интервал, а незаконченный «Запуск API» не причина: статья еще может не слиться
        asked = []
        with mock.patch.object(dp, "gh", lambda *a: asked.append(a[0]) or '{"workflow_runs": []}'):
            self.assertIsNone(dp.last_run("b", "x.yml"))
        self.assertEqual(asked, ["b/x.yml/runs?branch=main&per_page=1"])
        with mock.patch.object(dp, "last_run", return_value=None) as last, \
                mock.patch.object(dp, "gh", return_value='{"state": "active"}'), \
                mock.patch.dict(os.environ, GITHUB_REPOSITORY="o/r"), redirect_stdout(io.StringIO()):
            dp.main()
        self.assertIn(mock.call("repos/o/r/actions/workflows", "launch-api.yml", "&status=completed"), last.mock_calls)


class Workflow(unittest.TestCase):
    @staticmethod
    def load(name):
        wf = yaml.safe_load((WF / name).read_text(encoding="utf-8"))
        return wf, wf.get("on", wf.get(True))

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
        self.assertNotIn("environment", wf["jobs"]["pulse"])


if __name__ == "__main__":
    unittest.main()
