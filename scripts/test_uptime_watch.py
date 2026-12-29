"""Проверка доступности снаружи (scripts/uptime_watch.py, .github/workflows/uptime-watch.yml)."""
import io
import json
import os
import re
import socket
import threading
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import uptime_watch as uw
import yaml

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)


class Server(BaseHTTPRequestHandler):
    answers: list = []  # (код, тело) по очереди, последний повторяется

    def do_GET(self):
        code, body = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        self.send_response(code)
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *args):
        pass


def dead_address() -> str:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{s.getsockname()[1]}/health"


class Local(unittest.TestCase):
    def setUp(self):
        env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        env.update(GITHUB_REPOSITORY="o/r", GITHUB_RUN_ID="7")
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/"
        self.slept = []
        self.calls = []
        self.issues = []
        patcher = mock.patch.object(uw, "gh", self.gh)
        patcher.start()
        self.addCleanup(patcher.stop)

    def gh(self, method, path, fields=None):
        self.calls.append((method, path, fields))
        return self.issues if method == "GET" else None

    def run_main(self, url, expect="ok"):
        out = io.StringIO()
        with redirect_stdout(out):
            code = uw.main((("api", url, expect),), sleep=self.slept.append)
        return code, out.getvalue()

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]

    def test_dead_address_red_and_issue(self):
        code, out = self.run_main(dead_address())
        self.assertEqual(code, 1)
        self.assertIn("::error::api не отвечает снаружи", out)
        self.assertEqual(self.slept, [0, *uw.WAITS])
        (method, path, fields), = self.writes()
        self.assertEqual((method, path, fields["title"]), ("POST", "issues", uw.TITLE))
        self.assertIn("нет ответа", fields["body"])
        self.assertRegex(fields["body"], uw.MARK)

    def test_red_only_with_news(self):
        url = dead_address()
        self.issues = [{"number": 5, "title": uw.TITLE, "body": "x\n<!-- uptime-watch: api|%s -->"
                        % datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}]
        code, out = self.run_main(url)
        self.assertEqual((code, self.writes()), (0, []))
        self.assertIn("::warning::api не отвечает снаружи", out)
        os.environ["GITHUB_EVENT_NAME"] = "workflow_dispatch"
        code, out = self.run_main(url)
        self.assertEqual(code, 1)
        self.assertIn("::error::api не отвечает снаружи", out)

    def test_manual_run_of_alive_is_green(self):
        os.environ["GITHUB_EVENT_NAME"] = "workflow_dispatch"
        Server.answers = [(200, "ok")]
        self.assertEqual(self.run_main(self.url)[0], 0)

    def test_single_failure_is_quiet(self):
        Server.answers = [(502, ""), (200, "ok")]
        code, _ = self.run_main(self.url)
        self.assertEqual((code, self.writes()), (0, []))
        self.assertEqual(self.slept, [0, uw.WAITS[0]])

    def test_last_attempt_saves(self):
        Server.answers = [(502, ""), (502, ""), (200, "ok")]
        self.assertEqual(self.run_main(self.url)[0], 0)

    def test_alive(self):
        Server.answers = [(200, "ok")]
        self.assertEqual(self.run_main(self.url)[0], 0)
        self.assertEqual(self.slept, [0])
        self.assertEqual(self.writes(), [])

    def test_wrong_answers(self):
        for answer, why in (((200, "заглушка"), "нет ожидаемого текста"), ((204, ""), "код 204"),
                            ((503, "ok"), "код 503"), ((404, "ok"), "код 404")):
            Server.answers = [answer]
            self.assertIn(why, uw.probe(self.url, "ok"))

    def test_retries_only_silent(self):
        asked = []

        def ask(url, expect):
            asked.append(url)
            return "код 502" if url == "b" else None

        with redirect_stdout(io.StringIO()):
            down = uw.check((("A", "a", ""), ("B", "b", "")), ask, lambda s: None)
        self.assertEqual(asked, ["a", "b", "b", "b"])
        self.assertEqual(down, {"B": ("b", "код 502")})

    def issue(self, names, age, **extra):
        stamp = (NOW - age).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"number": 5, "title": uw.TITLE, "body": f"x\n<!-- uptime-watch: {names}|{stamp} -->", **extra}

    def report(self, down):
        uw.report({n: ("u", "код 502") for n in down}, NOW, "run")
        return [(m, p) for m, p, _ in self.writes()]

    def test_open_issue_is_not_spammed(self):
        self.issues = [self.issue("api", uw.REMIND - timedelta(minutes=1))]
        self.assertEqual(self.report(["api"]), [])

    def test_reminder_and_change(self):
        wrote = [("POST", "issues/5/comments"), ("PATCH", "issues/5")]
        for issue, down in ((self.issue("api", uw.REMIND), ["api"]), (self.issue("api", timedelta()), ["api", "сайт"]),
                            ({"number": 5, "title": uw.TITLE, "body": None}, ["api"])):
            self.issues, self.calls = [issue], []
            self.assertEqual(self.report(down), wrote)
            self.assertIn(f"<!-- uptime-watch: {','.join(sorted(down))}|2026-12-29T12:00:00Z -->",
                          self.writes()[1][2]["body"])

    def test_recovery_closes(self):
        self.issues = [self.issue("api", timedelta())]
        self.assertEqual(self.report([]), [("POST", "issues/5/comments"), ("PATCH", "issues/5")])
        self.assertEqual(self.writes()[1][2], {"state": "closed", "state_reason": "completed"})

    def test_only_own_issue(self):
        self.issues = [{"number": 1, "title": "Другая", "body": ""}, self.issue("api", timedelta(), pull_request={})]
        self.assertEqual(self.report([]), [])
        self.assertEqual(self.report(["api"]), [("POST", "issues")])
        self.assertIn("creator=github-actions%5Bbot%5D", self.calls[0][1])
        self.assertIn("state=open", self.calls[0][1])

    def test_github_down(self):
        def broken(*args, **kwargs):
            raise RuntimeError("502")

        with mock.patch.object(uw, "gh", broken):
            Server.answers = [(200, "ok")]
            code, out = self.run_main(self.url)
            self.assertEqual(code, 0)
            self.assertIn("::warning::", out)
            code, out = self.run_main(dead_address())
            self.assertEqual(code, 1)
            self.assertIn("::error::задача GitHub", out)


class Gh(unittest.TestCase):
    def test_request_goes_through_stdin(self):
        done = mock.Mock(returncode=0, stdout='{"number": 1}')
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "o/r", "GH_BIN": "gh"}), \
                mock.patch.object(uw.subprocess, "run", return_value=done) as run:
            self.assertEqual(uw.gh("POST", "issues", {"title": "t"}), {"number": 1})
            self.assertEqual(run.call_args.args[0], ["gh", "api", "-X", "POST", "repos/o/r/issues", "--input", "-"])
            self.assertEqual(json.loads(run.call_args.kwargs["input"]), {"title": "t"})
            done.returncode = 1
            done.stderr = "HTTP 403"
            with self.assertRaises(RuntimeError):
                uw.gh("GET", "issues")


class Workflow(unittest.TestCase):
    def setUp(self):
        self.wf = yaml.safe_load((ROOT / ".github/workflows/uptime-watch.yml").read_text(encoding="utf-8"))

    def test_targets(self):
        self.assertEqual((uw.WAITS, uw.REMIND), ((60, 120), timedelta(hours=6)))
        self.assertEqual([u for _, u, _ in uw.TARGETS], ["https://echo-ai.tech/", "https://app.echo-ai.tech/",
                                                        "https://api.echo-ai.tech/health"])
        self.assertIn(uw.TARGETS[1][2], (ROOT / "web/index.html").read_text(encoding="utf-8"))

    def test_events_wake_and_no_secrets(self):
        on = self.wf[True]
        names = {yaml.safe_load(p.read_text(encoding="utf-8"))["name"] for p in (ROOT / ".github/workflows").glob("*.yml")}
        self.assertTrue(set(on["workflow_run"]["workflows"]) <= names)
        self.assertEqual(set(on), {"workflow_run", "schedule", "workflow_dispatch"})
        self.assertEqual(self.wf["permissions"], {"contents": "read", "issues": "write"})
        self.assertNotRegex((ROOT / ".github/workflows/uptime-watch.yml").read_text(encoding="utf-8"), r"secrets\.")

    def test_fits_timeout(self):
        job = self.wf["jobs"]["watch"]
        worst = sum(uw.WAITS) + (len(uw.WAITS) + 1) * len(uw.TARGETS) * uw.TIMEOUT
        self.assertLess(worst, job["timeout-minutes"] * 60 - 60)


if __name__ == "__main__":
    unittest.main()
