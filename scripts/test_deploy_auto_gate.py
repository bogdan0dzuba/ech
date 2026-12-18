"""Автовыкат (Issue 728, решение 739): scripts/deploy_auto_gate.py и устройство .github/workflows/deploy.yml.

1. Решение гейта на поддельном API GitHub: стоп-кран, ручной откат, миграции и прочие ручные пути, сравнение с
   релизом, более новый коммит main.
2. Командная строка целиком с поддельным gh в PATH и настоящим чтением version.txt с локального сервера.
3. Устройство deploy.yml: пути push совпадают с RELEASE_PATHS, гейт только на push, сборка только при go == 'true',
   повторная проверка в задании выката до любого изменения на сервере, очередь queue: max, живые проверки только после
   переключения. Мутации этих мест deploy.yml ловятся здесь.
"""
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import deploy_auto_gate as g  # noqa: E402

DEPLOY = ROOT / ".github" / "workflows" / "deploy.yml"
REPO = "o/r"
A, B, C = "a" * 40, "b" * 40, "c" * 40


def job(name, conclusion, switch=None):
    j = {"name": name, "conclusion": conclusion, "status": "completed" if conclusion else "in_progress"}
    if switch is not None:
        j["steps"] = [{"name": "Не старее текущего релиза", "conclusion": "success"},
                      {"name": g.SWITCH_STEP, "conclusion": switch}]
    return j


def deployed():
    return [job("Коммит из main с зелеными проверками", "success"), job("Сборка", "success"),
            job(g.DEPLOY_JOB, "success", switch="success"), job(g.ROLLBACK_JOB, "skipped")]


def rolled_back(conclusion="success"):
    return [job("Коммит из main с зелеными проверками", "skipped"), job(g.DEPLOY_JOB, "skipped"),
            job(g.ROLLBACK_JOB, conclusion)]


class FakeApi:
    def __init__(self):
        self.freeze = []
        self.runs = [(10, deployed())]  # (id, jobs) от новых к старым
        self.cmp = {}
        self.fail = set()
        self.calls = []

    def set_cmp(self, a, b, status, *files, prev=None):
        fl = [{"filename": f} for f in files]
        if prev:
            fl.append({"filename": prev[1], "previous_filename": prev[0]})
        self.cmp["%s...%s" % (a, b)] = {"status": status, "files": fl}

    def __call__(self, path):
        self.calls.append(path)
        for key in self.fail:
            if key in path:
                raise RuntimeError("HTTP 502")
        if path.startswith("repos/%s/issues?labels=deploy-freeze" % REPO):
            return self.freeze
        if path.startswith("repos/%s/actions/workflows/deploy.yml/runs" % REPO):
            return {"workflow_runs": [{"id": rid} for rid, _ in self.runs]}
        if path.startswith("repos/%s/actions/runs/" % REPO):
            rid = int(path.split("/")[5])
            return {"jobs": dict(self.runs)[rid]}
        if path.startswith("repos/%s/compare/" % REPO):
            key = path.split("/compare/")[1]
            if key not in self.cmp:
                raise RuntimeError("HTTP 404")
            return self.cmp[key]
        raise AssertionError("неожиданный запрос " + path)


class GateTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeApi()
        self.api.set_cmp(A, B, "ahead", "web/src/App.tsx", "app/echo_api/main.py")
        self.api.set_cmp(B, "main", "identical")

    def decide(self, sha=B, prev=A, own="999", stage="verify"):
        try:
            return ("true", 0, g.decide(sha, prev, self.api, REPO, own, stage))
        except g.Stop as s:
            return (s.go, s.code, s.msg)

    def assertGo(self, res):
        self.assertEqual(res[:2], ("true", 0), res)

    def assertSkip(self, res, part=""):
        self.assertEqual(res[:2], ("false", 0), res)
        self.assertIn(part, res[2])

    def assertManual(self, res, part=""):
        self.assertEqual(res[:2], ("false", 1), res)
        self.assertIn(part, res[2])

    def test_ordinary_commit_goes(self):
        self.assertGo(self.decide())
        self.assertIn("repos/o/r/compare/%s...%s" % (A, B), self.api.calls)

    def test_freeze_label_stops(self):
        self.api.freeze = [{"number": 801}]
        self.assertManual(self.decide(), "#801")

    def test_freeze_api_failure_stops(self):
        self.api.fail.add("issues?labels")
        self.assertManual(self.decide(), "стоп-кран")

    def test_last_rollback_stops(self):
        self.api.runs = [(12, rolled_back()), (10, deployed())]
        self.assertManual(self.decide(), "откат (запуск 12)")

    def test_rollback_in_progress_or_failed_stops(self):
        for c in (None, "failure", "cancelled"):
            self.api.runs = [(12, rolled_back(c)), (10, deployed())]
            self.assertManual(self.decide(), "откат")

    def test_deploy_after_rollback_resumes(self):
        self.api.runs = [(13, deployed()), (12, rolled_back()), (10, deployed())]
        self.assertGo(self.decide())

    def test_runs_without_switch_are_skipped_when_searching(self):
        # красные verify, выкат без переключения (GO=0) и упавший выкат не перекрывают более старый откат
        no_switch = [job(g.DEPLOY_JOB, "success", switch="skipped"), job(g.ROLLBACK_JOB, "skipped")]
        failed = [job(g.DEPLOY_JOB, "failure", switch="success"), job(g.ROLLBACK_JOB, "skipped")]
        red_verify = [job("Коммит из main с зелеными проверками", "failure"), job(g.DEPLOY_JOB, "skipped")]
        self.api.runs = [(16, no_switch), (15, failed), (14, red_verify), (12, rolled_back()), (10, deployed())]
        self.assertManual(self.decide(), "откат (запуск 12)")

    def test_own_run_is_ignored(self):
        self.api.runs = [(999, rolled_back(None)), (10, deployed())]
        self.assertGo(self.decide(own="999"))

    def test_no_server_action_in_history_stops(self):
        self.api.runs = [(14, [job(g.DEPLOY_JOB, "skipped")])]
        self.assertManual(self.decide(), "ни выката, ни отката")

    def test_runs_api_failure_stops(self):
        self.api.fail.add("actions/workflows")
        self.assertManual(self.decide(), "прошлые запуски")

    def test_manual_paths_stop(self):
        for f in ("app/migrations/versions/0067_x.py", "app/requirements.lock", "app/alembic.ini", "ops/deploy-switch"):
            self.api.set_cmp(A, B, "ahead", "web/src/App.tsx", f)
            self.assertManual(self.decide(), f)

    def test_moved_migration_stops(self):
        self.api.set_cmp(A, B, "ahead", "web/src/App.tsx", prev=("app/migrations/versions/0067_x.py", "app/old/0067_x.py"))
        self.assertManual(self.decide(), "app/migrations/versions/0067_x.py")

    def test_lookalike_paths_go(self):
        for f in ("app/requirements.lock.bak", "docs/app/migrations/x.md", "web/ops/x.ts", "app/alembic.ini.example"):
            self.api.set_cmp(A, B, "ahead", f)
            self.assertGo(self.decide())

    def test_same_or_older_release_skips(self):
        self.assertSkip(self.decide(prev=B), "уже на сервере")
        # пропуск называет запуск, который переключил релиз (свой запуск не считается)
        self.api.runs = [(12, deployed()), (11, [job(g.DEPLOY_JOB, "success", switch="skipped")]), (10, deployed())]
        self.assertSkip(self.decide(prev=B, own="12"), "переключил запуск «Выкат» 10")
        # идущий выкат, уже переключивший релиз (гонка d22d03c), называется он, а не прежний завершенный (С1 PR 797)
        inflight = [job("Коммит из main с зелеными проверками", "success"), job("Сборка", "success"),
                    job(g.DEPLOY_JOB, None, switch="success"), job(g.ROLLBACK_JOB, "skipped")]
        self.api.runs = [(14, []), (13, inflight), (10, deployed())]
        self.assertSkip(self.decide(prev=B, own="14"), "переключил запуск «Выкат» 13")
        # упавший после переключения выкат не называется (сервер вернул прежний релиз)
        failed = [job(g.DEPLOY_JOB, "failure", switch="success")]
        self.api.runs = [(14, []), (13, failed), (10, deployed())]
        self.assertSkip(self.decide(prev=B, own="14"), "переключил запуск «Выкат» 10")
        self.api.runs = [(10, deployed())]
        self.api.set_cmp(A, B, "behind", "web/src/App.tsx")
        self.assertSkip(self.decide(), "более новый релиз")
        self.api.cmp["%s...%s" % (A, B)] = {"status": "identical", "files": None}
        self.assertSkip(self.decide(), "более новый релиз")

    def test_undecidable_stops(self):
        self.api.set_cmp(A, B, "diverged", "web/src/App.tsx")
        self.assertManual(self.decide(), "diverged")
        self.api.set_cmp(A, B, "ahead", *["web/src/f%d.ts" % i for i in range(300)])
        self.assertManual(self.decide(), "неполный")
        self.api.set_cmp(A, B, "ahead", *["web/src/f%d.ts" % i for i in range(299)])
        self.assertGo(self.decide())
        self.api.fail.add("compare/%s...%s" % (A, B))
        self.assertManual(self.decide(), "сравнить")

    def test_bad_input_stops(self):
        self.assertManual(self.decide(sha="abc"), "полный sha")
        self.assertManual(self.decide(prev=""), "текущий релиз")
        self.assertManual(self.decide(prev="none"), "не sha")
        self.assertManual(self.decide(prev="<html>ошибка</html>"), "не sha")

    def test_newer_release_commit_in_main_skips(self):
        self.api.set_cmp(B, "main", "ahead", "docs/STATUS.md", "web/src/Page.tsx")
        self.assertSkip(self.decide(), "web/src/Page.tsx")

    def test_newer_commit_without_release_paths_goes(self):
        self.api.set_cmp(B, "main", "ahead", "docs/STATUS.md", "web/e2e/a.spec.ts", "web/src/a.test.tsx", "ops/x")
        self.assertGo(self.decide())

    def test_newer_main_compare_failure_stops(self):
        self.api.fail.add("compare/%s...main" % B)
        self.assertManual(self.decide(), "вершиной main")

    def test_checks_run_before_compare(self):
        # стоп-кран и откат проверяются даже для уже выкаченного коммита
        self.api.freeze = [{"number": 5}]
        self.assertManual(self.decide(prev=B), "стоп-кран")


class ReleasePathTests(unittest.TestCase):
    def test_paths(self):
        yes = ["site/index.html", "content/echo-ai/a/b.md", "web/src/App.tsx", "web/package.json",
               "app/echo_api/main.py", "app/migrations/versions/x.py", "app/alembic.ini", "app/requirements.lock"]
        no = ["web/e2e/a.spec.ts", "web/src/a.test.tsx", "web/a.test.ts", "web/src/x/y.test.ts", "docs/x.md",
              "app/tests/test_x.py", "content/lida/a.md", "ops/x", "app/requirements.lock.bak", "sitex/a"]
        for p in yes:
            self.assertTrue(g.is_release_path(p), p)
        for p in no:
            self.assertFalse(g.is_release_path(p), p)


class Handler(http.server.BaseHTTPRequestHandler):
    body = b""

    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.end_headers()
        self.wfile.write(Handler.body)

    def log_message(self, *a):
        pass


class CliTests(unittest.TestCase):
    """Скрипт целиком: поддельный gh отдает ответы из папки, version.txt с локального сервера."""

    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        d = Path(self.d.name)
        self.resp = d / "resp"
        self.resp.mkdir()
        gh = d / "gh"
        gh.write_text("#!/usr/bin/env python3\nimport sys, pathlib, hashlib\n"
                      "p = sys.argv[2]\n"
                      "r = pathlib.Path(%r)\n"
                      "for f in sorted(r.iterdir()):\n"
                      "    if f.name.split('@')[0] in p.replace('/', '_'):\n"
                      "        print(f.read_text()); sys.exit(0)\n"
                      "print('HTTP 404 ' + p, file=sys.stderr); sys.exit(1)\n" % str(self.resp))
        gh.chmod(0o755)
        self.out, self.summary = d / "out", d / "summary"
        self.env = dict(os.environ, PATH="%s:%s" % (d, os.environ["PATH"]), GITHUB_REPOSITORY=REPO,
                        GITHUB_OUTPUT=str(self.out), GITHUB_STEP_SUMMARY=str(self.summary), GITHUB_RUN_ID="999",
                        GATE_DELAY="0")
        self.put("issues?labels=deploy-freeze", [])
        self.put("deploy.yml_runs", {"workflow_runs": [{"id": 10}]})
        self.put("runs_10_jobs", {"jobs": deployed()})
        self.put("compare_%s...%s" % (A, B), {"status": "ahead", "files": [{"filename": "web/src/App.tsx"}]})
        self.put("compare_%s...main" % B, {"status": "identical", "files": []})
        self.srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.env["BASE_URL"] = "http://127.0.0.1:%d" % self.srv.server_port

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.d.cleanup()

    def put(self, key, obj):
        (self.resp / key.replace("/", "_")).write_text(json.dumps(obj))

    def run_gate(self, *args):
        self.out.write_text("")
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "deploy_auto_gate.py"), *args], env=self.env,
                           capture_output=True, text=True, timeout=60)
        go = [l[3:] for l in self.out.read_text().splitlines() if l.startswith("go=")]
        return r.returncode, go[-1] if go else None, r.stdout

    def test_go_from_version_txt(self):
        Handler.body = (A + "\n").encode()
        rc, go, out = self.run_gate("--stage", "verify", B)
        self.assertEqual((rc, go), (0, "true"), out)
        self.assertIn("Автовыкат (verify)", self.summary.read_text())

    def test_manual_is_red_with_annotation(self):
        Handler.body = (A + "\n").encode()
        self.put("compare_%s...%s" % (A, B), {"status": "ahead", "files": [{"filename": "app/migrations/versions/x.py"}]})
        rc, go, out = self.run_gate("--stage", "verify", B)
        self.assertEqual((rc, go), (1, "false"), out)
        self.assertIn("::error title=Нужен ручной выкат::", out)

    def test_skip_is_green_notice(self):
        rc, go, out = self.run_gate("--stage", "deploy", "--prev", B, B)
        self.assertEqual((rc, go), (0, "false"), out)
        self.assertIn("::notice", out)

    def test_garbage_version_is_red(self):
        Handler.body = b"<html>error</html>"
        rc, go, out = self.run_gate("--stage", "verify", B)
        self.assertEqual((rc, go), (1, "false"), out)

    def test_prev_overrides_version_txt(self):
        Handler.body = (C + "\n").encode()  # сайт показывает другое, задание выката верит серверу
        rc, go, out = self.run_gate("--stage", "deploy", "--prev", A, B)
        self.assertEqual((rc, go), (0, "true"), out)


def steps_of(jobs, name):
    return jobs[name]["steps"]


def step(jobs, jobname, pred):
    found = [s for s in steps_of(jobs, jobname) if pred(s)]
    assert len(found) == 1, (jobname, found)
    return found[0]


class WorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.wf = yaml.safe_load(DEPLOY.read_text(encoding="utf-8"))
        cls.jobs = cls.wf["jobs"]
        cls.on = cls.wf[True] if True in cls.wf else cls.wf["on"]  # PyYAML читает on как True

    def test_push_paths_match_gate(self):
        self.assertEqual(self.on["push"]["paths"], g.RELEASE_PATHS)
        self.assertEqual(self.on["push"]["branches"], ["main"])

    def test_verify_gate_only_on_push_and_closed_by_default(self):
        v = self.jobs["verify"]
        auto = step(self.jobs, "verify", lambda s: s.get("id") == "auto")
        self.assertEqual(auto["if"].replace(" ", ""), "${{github.event_name=='push'}}")
        self.assertIn("deploy_auto_gate.py --stage verify", auto["run"])
        self.assertEqual(v["outputs"]["go"].replace(" ", ""),
                         "${{github.event_name!='push'&&'true'||steps.auto.outputs.go}}")
        self.assertEqual(v["permissions"].get("actions"), "read")
        self.assertEqual(v["permissions"].get("issues"), "read")
        checkout = [s for s in v["steps"] if s.get("uses", "").startswith("actions/checkout")][0]
        self.assertIn("scripts/deploy_auto_gate.py", checkout["with"]["sparse-checkout"])
        names = [s.get("id") or s.get("name") for s in v["steps"]]
        self.assertGreater(names.index("auto"), names.index("Обязательные проверки CI этого коммита прошли"))

    def test_build_requires_go(self):
        self.assertIn("needs.verify.outputs.go == 'true'", self.jobs["build"]["if"])

    def test_web_tests_run_on_verified_revision(self):
        ci = yaml.safe_load((DEPLOY.parent / "ci.yml").read_text(encoding="utf-8"))
        frontend = ci["jobs"]["frontend"]
        self.assertEqual(frontend["defaults"]["run"]["working-directory"], "web")
        test = step(ci["jobs"], "frontend", lambda s: s.get("run") == "npm test")
        self.assertNotIn("if", test)
        self.assertFalse(test.get("continue-on-error"))
        self.assertEqual(test["env"]["VITE_APP_VERSION"], "${{ github.sha }}")
        self.assertEqual(self.jobs["build"]["needs"], "verify")
        checkout = step(self.jobs, "build", lambda s: s.get("uses", "").startswith("actions/checkout@"))
        self.assertEqual(checkout["with"]["ref"], "${{ needs.verify.outputs.sha }}")

    def test_web_build_retests_only_on_manual_deploy(self):
        web = step(self.jobs, "build", lambda s: s.get("working-directory") == "web")
        self.assertEqual(web["env"]["VITE_APP_VERSION"], "${{ steps.rev.outputs.sha }}")
        commands = [line.strip() for line in web["run"].splitlines()
                    if line.strip() and not line.lstrip().startswith("#")]
        self.assertEqual(commands, [
            "npm ci", 'if [ "$GITHUB_EVENT_NAME" = workflow_dispatch ]; then', "npm test", "fi",
            "npm run build", "npm run check:bundle",
        ])

    def test_deploy_regate_before_server_changes(self):
        d = self.jobs["deploy"]
        self.assertEqual(d["env"]["GO"], "1")
        st = d["steps"]
        ids = [s.get("id") or s.get("name") for s in st]
        regate = step(self.jobs, "deploy", lambda s: s.get("id") == "regate")
        self.assertEqual(regate["if"].replace(" ", ""), "${{github.event_name=='push'}}")
        self.assertIn('--stage deploy --prev "$PREV" "$SHA"', regate["run"])
        self.assertIn('echo "GO=0"', regate["run"])
        self.assertIn("set -euo pipefail", regate["run"])
        self.assertGreater(ids.index("regate"), ids.index("Состояние до выката"))
        guarded = ["Не старее текущего релиза (возврат только входом rollback или revert-коммитом)",
                   "Загрузить релиз (новый каталог, готовый релиз не меняется)",
                   "API до переключения (окружение python; если API включен на сервере, еще и копия с миграциями)",
                   "switch", "health", "apihealth"]
        for name in guarded:
            s = st[ids.index(name)]
            self.assertGreater(ids.index(name), ids.index("regate"), name)
            self.assertEqual(s.get("if", "").replace(" ", ""), "${{env.GO=='1'}}", name)
        for name in ("Оставить 5 последних релизов (текущий и предыдущий не трогать)", "Итог"):
            self.assertIn("env.GO == '1'", st[ids.index(name)]["if"], name)
        self.assertEqual(d["permissions"].get("actions"), "read")
        self.assertEqual(d["permissions"].get("issues"), "read")
        self.assertEqual(d["outputs"]["switched"].replace(" ", ""), "${{steps.switch.outcome=='success'}}")

    def test_journal_marks_skipped_when_gate_stopped(self):
        j = step(self.jobs, "deploy", lambda s: s.get("name") == "Журнал выката на сервере")
        self.assertIn('[ "${GO:-1}" = 1 ] || res="skipped"', j["run"])
        self.assertIn("result=$res", j["run"])

    def test_queue_keeps_every_waiting_run(self):
        for name in ("deploy", "rollback"):
            c = self.jobs[name]["concurrency"]
            self.assertEqual(c["group"], "deploy-production", name)
            self.assertEqual(c.get("queue"), "max", name)
            self.assertIs(c["cancel-in-progress"], False, name)

    def test_gate_job_and_step_names_match_workflow(self):
        self.assertEqual(self.jobs["deploy"]["name"], g.DEPLOY_JOB)
        self.assertEqual(self.jobs["rollback"]["name"], g.ROLLBACK_JOB)
        self.assertEqual(step(self.jobs, "deploy", lambda s: s.get("id") == "switch")["name"], g.SWITCH_STEP)

    def test_live_checks_only_after_switch(self):
        lc = self.jobs["live-checks"]
        self.assertEqual(lc["needs"], "deploy")
        self.assertEqual(lc["if"].replace(" ", ""), "${{needs.deploy.outputs.switched=='true'}}")
        self.assertEqual(lc["uses"], "./.github/workflows/live-checks.yml")
        self.assertNotIn("secrets", lc)


if __name__ == "__main__":
    unittest.main()
