"""scripts/on_server.py: состояние правки после слияния на поддельном API GitHub, без сети."""
import datetime as dt
import unittest
from unittest import mock

import deploy_auto_gate as gate
import on_server

NOW = dt.datetime(2026, 12, 22, 12, 0, tzinfo=dt.timezone.utc)
SHA, OLD, NEW = "a" * 40, "b" * 40, "c" * 40


def ago(minutes):
    return (NOW - dt.timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def run(created, conclusion=None, number=1):
    return {"id": number, "created_at": ago(created), "conclusion": conclusion, "html_url": f"https://run/{number}",
            "status": "completed" if conclusion else "in_progress"}


def deploy_job(conclusion, step, status="completed"):
    return {"name": gate.DEPLOY_JOB, "conclusion": conclusion, "steps": [{"name": gate.SWITCH_STEP, "conclusion": step, "status": status}]}


class Api:
    def __init__(self, merged=3, files=("web/src/App.tsx",), ahead=False, deploys=(), ci=(), live="success", state="closed", jobs=None):
        self.pr = {"merged_at": None if merged is None else ago(merged), "merge_commit_sha": SHA, "state": state}
        self.files, self.ahead, self.deploys, self.ci, self.live = files, ahead, list(deploys), list(ci), live
        self.jobs = jobs or {}  # задания запусков, кроме первого

    def __call__(self, path):
        path = path.removeprefix(f"repos/{on_server.REPO}/")
        if path == "pulls/7":
            return self.pr
        if path.startswith("pulls/7/files"):
            page = int(path.rsplit("=", 1)[1])
            return [f if isinstance(f, dict) else {"filename": f} for f in self.files[(page - 1) * 100:page * 100]]
        if path.startswith("compare/"):
            assert path == f"compare/{SHA}...{NEW}" or path == f"compare/{SHA}...{OLD}", path
            return {"status": "ahead" if self.ahead else "behind"}
        if path.startswith("actions/workflows/deploy.yml/"):
            return {"workflow_runs": self.deploys}
        if path.startswith("actions/workflows/ci.yml/"):
            return {"workflow_runs": self.ci}
        if path.startswith("actions/runs/") and int(path.split("/")[2]) in self.jobs:
            return {"jobs": self.jobs[int(path.split("/")[2])]}
        if path.startswith("actions/runs/1/jobs"):
            jobs = [deploy_job("success", "success")]
            if self.live != "нет":
                jobs.append({"name": on_server.LIVE_JOB + " / checks", "conclusion": self.live})
            return {"jobs": jobs}
        raise AssertionError(path)


class OnServerTests(unittest.TestCase):
    def check(self, code, part, version=OLD, **api):
        got = on_server.status(7, Api(**api), version, NOW)
        self.assertEqual(got[0], code, got)
        self.assertIn(part, got[1])

    def test_not_merged(self):
        self.check(on_server.WAIT, "не влит", merged=None, state="open")
        self.check(on_server.STUCK, "без слияния", merged=None)

    def test_no_release_paths(self):
        self.check(on_server.READY, "не нужен", files=("docs/A.md",))
        self.check(on_server.READY, "sysupdate.yml", files=("ops/echo-ctl",))
        self.check(on_server.READY, "site-blog-sync.yml", files=("site/pages/oferta.md",))

    def test_release_path_on_second_page_of_files(self):
        self.check(on_server.WAIT, "Проверить через", files=("docs/A.md",) * 100 + ("web/src/App.tsx",))

    def test_on_server(self):
        done = [run(1, "success")]
        self.check(on_server.READY, "на сервере", version=SHA, deploys=done)
        self.check(on_server.READY, "живые проверки прошли", version=NEW, ahead=True, deploys=done)

    def test_file_moved_out_of_release(self):
        self.check(on_server.WAIT, "Проверить через", files=({"filename": "docs/a.ts", "previous_filename": "web/src/a.ts"},))

    def test_mixed_pr_names_other_delivery(self):
        self.check(on_server.READY, "sysupdate.yml", version=SHA, deploys=[run(1, "success")], files=("web/src/App.tsx", "ops/echo-ctl"))

    def test_newer_deploy_breaks_ready(self):
        two = [run(1, "failure", 2), run(9, "success")]
        self.check(on_server.STUCK, "https://run/2", version=SHA, deploys=two, jobs={2: [deploy_job("failure", "success")]})
        self.check(on_server.STUCK, "https://run/2", version=SHA, deploys=two, jobs={2: [deploy_job("failure", "failure")]})
        self.check(on_server.WAIT, "переключается", version=SHA, deploys=[run(1, None, 2), run(9, "success")],
                   jobs={2: [deploy_job(None, None, "in_progress")]})
        # новый выкат до переключения не дошел: прежний ответ верен
        self.check(on_server.READY, "actions/runs/1", version=SHA, deploys=two, jobs={2: [deploy_job("failure", "skipped")]})
        self.check(on_server.READY, "actions/runs/1", version=SHA, deploys=[run(1, None, 2), run(9, "success")],
                   jobs={2: [deploy_job(None, None, "pending")]})

    def test_rollback_is_not_ready(self):
        self.check(on_server.STUCK, "откат", version=SHA, deploys=[run(1, "success")],
                   jobs={1: [{"name": gate.ROLLBACK_JOB, "conclusion": "success"}]})

    def test_other_jobs_still_running(self):
        jobs = {1: [deploy_job("success", "success"), {"name": on_server.LIVE_JOB, "conclusion": "success"}, {"name": "Другое", "conclusion": None}]}
        self.check(on_server.WAIT, "завершает", version=SHA, deploys=[run(1)], jobs=jobs)

    def test_live_checks(self):
        done = [run(1, "success")]
        self.check(on_server.WAIT, "через 1 мин", version=SHA, deploys=done, live=None)
        for live in ("failure", "нет"):
            self.check(on_server.STUCK, "не прошли", version=SHA, deploys=done, live=live)

    def test_deploy_running(self):
        self.check(on_server.WAIT, "выкат идет. Проверить через 3 мин", deploys=[run(2)])
        self.check(on_server.WAIT, "через 1 мин", merged=20, deploys=[run(15)])

    def test_deploy_started_before_merge_does_not_count(self):
        self.check(on_server.WAIT, "проверка main", merged=1, deploys=[run(2, "failure")], ci=[run(0.9)])
        self.check(on_server.WAIT, "не появился", merged=1, deploys=[run(2, "failure")])

    def test_main_check_running(self):
        self.check(on_server.WAIT, "через 6 мин", merged=0.5, ci=[run(0.5)])
        self.check(on_server.WAIT, "через 8 мин", ci=[run(2)])

    def test_stopped_deploy_is_not_hidden_as_waiting(self):
        self.check(on_server.STUCK, "https://run/1", merged=9, deploys=[run(4, "failure")], ci=[run(9, "success")])

    def test_newest_run_decides(self):
        green = [run(9, "success")]
        self.check(on_server.WAIT, "не появился", merged=9, deploys=[run(2, "success", 2), run(5, "failure")], ci=green)
        self.check(on_server.STUCK, "https://run/2", merged=9, deploys=[run(2, "failure", 2), run(5, "success")], ci=green)
        self.check(on_server.WAIT, "не появился", merged=9, ci=[run(2, "success", 2), run(5, "failure")])
        self.check(on_server.STUCK, "https://run/2", merged=9, ci=[run(2, "failure", 2), run(5, "success")])

    def test_cancelled_and_skipped_runs_are_not_failures(self):
        for word in ("cancelled", "skipped"):
            self.check(on_server.WAIT, "не появился", merged=5, deploys=[run(2, word)], ci=[run(5, "success")])
        self.check(on_server.WAIT, "не появился", merged=5, ci=[run(5, "cancelled")])

    def test_waiting_has_a_limit(self):
        self.check(on_server.STUCK, "дольше 30", merged=60, deploys=[run(3, None, 2), run(31)])
        self.check(on_server.STUCK, "дольше 30", merged=60, ci=[run(31)])

    def test_failure_to_ask_is_not_ready(self):
        with mock.patch.object(gate, "read_version", return_value=SHA), mock.patch.object(on_server, "gh_api", side_effect=OSError("нет сети")), \
                mock.patch("builtins.print") as out:
            self.assertEqual(on_server.main(["7"]), on_server.STUCK)
        self.assertIn("нет сети", out.call_args[0][0])

    def test_red_main_check(self):
        self.check(on_server.STUCK, "проверка main не прошла", merged=9, ci=[run(9, "failure")])
        # запуск до слияния к этому PR не относится
        self.check(on_server.WAIT, "не появился", merged=2, ci=[run(9, "failure")])

    def test_nothing_started(self):
        self.check(on_server.WAIT, "не появился", merged=1)
        self.check(on_server.STUCK, "не видно", merged=30)

    def test_unknown_version(self):
        self.check(on_server.STUCK, "не удалось прочитать", version="")


if __name__ == "__main__":
    unittest.main()
