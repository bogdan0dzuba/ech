"""Автовыкат (Issue 728, решение 739): scripts/deploy_auto_gate.py и устройство .github/workflows/deploy.yml.

1. Решение гейта на поддельном API GitHub: стоп-кран, ручной откат, миграции и прочие ручные пути, сравнение с
   релизом, «нечего выкатывать» без путей релиза; выбор последнего проверенного коммита main (решение 932).
2. Командная строка целиком с поддельным gh в PATH и настоящим чтением version.txt с локального сервера.
3. Устройство deploy.yml: запуск по workflow_run после CI main (решение 932), без push, гейт только у автовыката, группа
   уровня workflow без прерывания идущего, сборка только при go == 'true',
   повторная проверка в задании выката до любого изменения на сервере, очередь queue: max, живые проверки только после
   переключения. Мутации этих мест deploy.yml ловятся здесь.
"""
import base64
import http.server
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import deploy_auto_gate as g  # noqa: E402
import migration_gate  # noqa: E402

DEPLOY = ROOT / ".github" / "workflows" / "deploy.yml"
REPO = "o/r"
A, B, C = "a" * 40, "b" * 40, "c" * 40
VERSIONS = "app/migrations/versions/"
ADDITIVE = (ROOT / VERSIONS / "0103_team_alert_chat.py").read_text(encoding="utf-8")
DESTRUCTIVE = ADDITIVE.replace("def upgrade() -> None:\n", "def upgrade() -> None:\n    op.drop_table('client')\n")


def job(name, conclusion, switch=None):
    j = {"name": name, "conclusion": conclusion, "status": "completed" if conclusion else "in_progress"}
    if switch is not None:
        j["steps"] = [{"name": "Не старее текущего релиза", "conclusion": "success"},
                      {"name": g.SWITCH_STEP, "conclusion": switch}]
    return j


def restarted(conclusion="success"):
    jobs = [job(g.DEPLOY_JOB, conclusion, switch="success"), job(g.ROLLBACK_JOB, "skipped")]
    jobs[0]["steps"].insert(0, {"name": g.RESTART_STEP, "conclusion": "success"})
    return jobs


def deployed():
    return [job("Коммит из main с зелеными проверками", "success"), job("Сборка", "success"),
            job(g.DEPLOY_JOB, "success", switch="success"), job(g.ROLLBACK_JOB, "skipped")]


def rolled_back(conclusion="success"):
    return [job("Коммит из main с зелеными проверками", "skipped"), job(g.DEPLOY_JOB, "skipped"),
            job(g.ROLLBACK_JOB, conclusion)]


def content(text):
    # GitHub отдает base64 с переносами строк
    return {"type": "file", "encoding": "base64", "content": base64.encodebytes(text.encode()).decode()}


class FakeApi:
    def __init__(self):
        self.freeze = []
        self.runs = [(10, deployed())]  # (id, jobs) от новых к старым
        self.times = {}  # номер запуска -> updated_at
        self.old = set()  # запуски, которых нет в общем списке (вытеснены), а есть только среди ручных
        self.own_created = ""
        self.cmp = {}
        self.fail = set()
        self.calls = []
        self.contents = {}  # "путь?ref=sha" -> ответ contents API
        self.history = {}  # путь -> коммиты файла (по умолчанию один: добавлен и не правился)

    def add_migrations(self, a, b, *extra, **texts):
        """Сравнение a...b с новыми файлами миграций name=текст (status added) и прочими путями extra."""
        self.set_cmp(a, b, "ahead", *extra)
        for name, text in texts.items():
            path = VERSIONS + name.lstrip("_") + ".py"
            self.cmp["%s...%s" % (a, b)]["files"].append({"filename": path, "status": "added"})
            self.contents["%s?ref=%s" % (path, b)] = content(text)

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
            assert "branch=main" in path, path
            times = self.times
            runs = [dict({"id": rid}, **times.get(rid, {})) for rid, _ in self.runs]
            if "event=workflow_dispatch" not in path:
                runs = [r for r in runs if r["id"] not in self.old]
            return {"workflow_runs": runs}
        if path == "repos/%s/actions/runs/999" % REPO:
            return {"id": 999, "created_at": self.own_created}
        if path.startswith("repos/%s/actions/runs/" % REPO):
            rid = int(path.split("/")[5])
            return {"jobs": dict(self.runs)[rid]}
        if path.startswith("repos/%s/compare/" % REPO):
            key = path.split("/compare/")[1]
            if key not in self.cmp:
                raise RuntimeError("HTTP 404")
            return self.cmp[key]
        if path.startswith("repos/%s/contents/" % REPO):
            return self.contents[path.split("/contents/")[1]]
        if path.startswith("repos/%s/commits?path=" % REPO):
            name, rest = path.split("?path=")[1].split("&", 1)
            assert rest == "sha=%s&per_page=2" % B, path
            return self.history.get(name, [{"sha": B}])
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
        self.assertIn("&state=open&", [c for c in self.api.calls if "deploy-freeze" in c][0])  # закрытая Issue не держит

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

    def put_runs(self, *runs):
        """(номер, задания, время задания на сервере, время последнего изменения запуска) в любом порядке."""
        self.api.runs = [(rid, [dict(j, started_at=at) for j in jobs]) for rid, jobs, at, _ in runs]
        self.api.times = {rid: {"updated_at": upd} for rid, _, _, upd in runs}

    def test_rerun_of_old_rollback_is_the_last_action(self):
        """#745 С-Ж1: повтор старого отката стоит в списке GitHub ниже более нового выката (created_at прежнее)."""
        self.put_runs((13, deployed(), "2026-12-20T10:00", "2026-12-20T10:05"),
                      (12, rolled_back(), "2026-12-21T10:00", "2026-12-21T10:01"))
        self.assertManual(self.decide(), "откат (запуск 12)")
        self.put_runs((13, deployed(), "2026-12-20T10:00", "2026-12-20T10:05"),
                      (12, rolled_back(), "2026-12-19T10:00", "2026-12-19T10:01"))  # без повтора: последним был выкат
        self.assertGo(self.decide())

    def test_rerun_of_other_jobs_does_not_move_the_action(self):
        """Повтор упавших живых проверок старого выката: GitHub переносит прошедший выкат с прежним временем."""
        self.put_runs((10, deployed(), "2026-12-20T10:00", "2026-12-20T13:00"),
                      (12, rolled_back(), "2026-12-20T11:00", "2026-12-20T11:01"))
        self.assertManual(self.decide(), "откат (запуск 12)")
        self.put_runs((12, rolled_back(), "2026-12-20T10:00", "2026-12-20T13:00"),  # наоборот: повтор хвоста старого отката
                      (13, deployed(), "2026-12-20T11:00", "2026-12-20T11:05"))
        self.assertGo(self.decide())

    def test_latest_action_wins_in_any_list_order(self):
        old = (11, deployed(), "2026-12-19T10:00", "2026-12-19T10:05")
        self.put_runs((13, deployed(), "2026-12-20T10:00", "2026-12-20T10:05"), old,
                      (12, rolled_back(), "2026-12-21T10:00", "2026-12-21T10:01"))
        self.assertManual(self.decide(), "откат (запуск 12)")
        # у обоих запусков потом повторяли хвост: решает время действия, а не порядок изменения
        self.put_runs((12, rolled_back(), "2026-12-20T11:00", "2026-12-20T14:00"),
                      (13, deployed(), "2026-12-20T10:00", "2026-12-20T13:00"))
        self.assertManual(self.decide(), "откат (запуск 12)")
        # откат ждет очереди: его started_at раньше идущего выката, но выполнится он после
        self.put_runs((13, deployed(), "2026-12-20T11:00", "2026-12-20T11:05"),
                      (12, rolled_back(None), "2026-12-20T10:00", "2026-12-20T12:00"))
        self.assertManual(self.decide(), "откат (запуск 12)")

    def test_search_stops_at_runs_older_than_found_action(self):
        self.put_runs((13, deployed(), "2026-12-20T11:00", "2026-12-20T11:05"),
                      (12, rolled_back(), "2026-12-20T10:00", "2026-12-20T10:01"))
        self.assertGo(self.decide())
        self.assertFalse([c for c in self.api.calls if "/runs/12/jobs" in c])

    def test_rerun_of_rollback_beyond_common_list_is_seen(self):
        """Повтор отката, которого среди 300 последних запусков уже нет: он виден в списке ручных запусков."""
        self.put_runs((13, deployed(), "2026-12-20T10:00", "2026-12-20T10:05"),
                      (12, rolled_back(), "2026-12-21T10:00", "2026-12-21T10:01"))
        self.api.old = {12}
        self.assertManual(self.decide(), "откат (запуск 12)")

    def manual(self, sha=B, prev=A):
        try:
            return ("true", 0, g.check_manual(sha, prev, self.api, REPO, "999"))
        except g.Stop as s:
            return (s.go, s.code, s.msg)

    def test_manual_deploy_requested_before_rollback_stops(self):
        """Повтор старого ручного выката (или ждавший очереди) после отката вернул бы откаченный код (#630)."""
        self.api.own_created = "2026-12-20T09:59:59Z"
        for c in ("success", "failure", "cancelled", None):  # откат мог произойти; None: ждет очереди или идет
            self.put_runs((12, rolled_back(c), "2026-12-20T10:00:00Z", "2026-12-20T10:01:00Z"),
                          (10, deployed(), "2026-12-20T08:00:00Z", "2026-12-20T08:05:00Z"))
            self.assertManual(self.manual(), "до начала ручного отката (запуск 12)")
        self.api.runs[0] = (12, [dict(j, started_at="2026-12-20T10:00:00Z") for j in rolled_back()])
        self.assertManual(self.manual())
        self.api.own_created = "2026-12-20T10:00:01Z"  # человек запустил выкат уже после отката
        self.assertGo(self.manual())
        self.api.own_created = ""
        self.assertManual(self.manual())
        self.api.own_created = "2026-12-20T10:00:01Z"
        self.api.runs[0] = (12, rolled_back())  # время отката не прочитано
        self.assertManual(self.manual())

    def test_restart_after_rollback_keeps_rollback_in_force(self):
        """Перезапуск релиза, на который откатились, не выкат: иначе следующий выкат вернул бы откаченный код."""
        self.api.own_created = "2026-12-20T09:00:00Z"
        for c in ("success", None):
            self.put_runs((13, restarted(c), "2026-12-20T11:00:00Z", "2026-12-20T11:05:00Z"),
                          (12, rolled_back(), "2026-12-20T10:00:00Z", "2026-12-20T10:01:00Z"),
                          (10, deployed(), "2026-12-20T08:00:00Z", "2026-12-20T08:05:00Z"))
            self.assertManual(self.decide(), "откат (запуск 12)")
            self.assertManual(self.decide(stage="deploy"), "откат (запуск 12)")
            self.assertManual(self.manual(), "до начала ручного отката (запуск 12)")
        self.api.runs[0][1][0]["steps"][0]["conclusion"] = "skipped"  # обычный выкат: шаг есть, но пропущен
        self.assertGo(self.decide())
        self.assertGo(self.manual())

    def test_manual_deploy_in_same_second_as_rollback_stops(self):
        self.api.own_created = "2026-12-20T10:00:00Z"
        self.put_runs((12, rolled_back(), "2026-12-20T10:00:00Z", "2026-12-20T10:01:00Z"))
        self.assertManual(self.manual())

    def test_manual_deploy_other_cases(self):
        self.api.own_created = "2026-12-20T09:00:00Z"
        self.assertGo(self.manual())  # последним был выкат
        self.put_runs((12, rolled_back(), "2026-12-20T10:00:00Z", "2026-12-20T10:01:00Z"))
        self.assertGo(self.manual(sha=A))  # тот же релиз: перезапуск
        self.api.fail.add("deploy.yml/runs")
        self.assertManual(self.manual(), "не удалось узнать")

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
            self.api.set_cmp(A, B, "ahead", f, "site/index.html")  # с путем релиза, иначе «нечего выкатывать»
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

    def test_newer_commit_in_main_does_not_skip(self):
        # решение 932 (3): более новый коммит мог быть еще не проверен, выкатываем выбранный, main не сравниваем
        self.api.set_cmp(B, "main", "ahead", "docs/STATUS.md", "web/src/Page.tsx")
        self.assertGo(self.decide())
        self.assertFalse([c for c in self.api.calls if c.endswith("...main")], self.api.calls)

    def test_no_release_paths_skips(self):
        self.api.set_cmp(A, B, "ahead", "docs/STATUS.md", "web/e2e/a.spec.ts", "web/src/a.test.tsx", "app/tests/t.py")
        self.assertSkip(self.decide(), "нечего")

    def test_ops_only_skips_not_manual(self):
        # ops/ без путей релиза доставляет sysupdate.yml; раньше такой push выкат не запускал вовсе
        self.api.set_cmp(A, B, "ahead", "ops/echo-ctl", "docs/OPS.md")
        self.assertSkip(self.decide(), "нечего")

    def test_ops_with_release_path_is_manual(self):
        self.api.set_cmp(A, B, "ahead", "ops/echo-ctl", "web/src/App.tsx")
        self.assertManual(self.decide(), "ops/echo-ctl")

    def test_migration_is_release_path_and_manual(self):
        self.api.set_cmp(A, B, "ahead", "app/migrations/versions/0090_x.py")
        self.assertManual(self.decide(), "app/migrations/versions/0090_x.py")

    def test_new_additive_migrations_go(self):
        self.api.add_migrations(A, B, "app/echo_api/main.py", _0200_a=ADDITIVE, _0201_b=ADDITIVE)
        r = self.decide()
        self.assertGo(r)
        self.assertIn("миграции только добавляющие: 0200_a.py, 0201_b.py", r[2])
        # текст читается из выкатываемого коммита, а не из вершины main
        self.assertIn("repos/o/r/contents/%s0200_a.py?ref=%s" % (VERSIONS, B), self.api.calls)

    def test_one_non_additive_migration_stops_all(self):
        self.assertEqual(migration_gate.reasons(ADDITIVE), [])
        self.api.add_migrations(A, B, _0200_a=ADDITIVE, _0201_b=DESTRUCTIVE)
        r = self.decide()
        self.assertManual(r, "0201_b.py (строка")
        self.assertIn("op.drop_table", r[2])
        self.assertNotIn("0200_a.py", r[2])

    def test_additive_migration_with_other_manual_path_stops(self):
        for f in ("ops/echo-ctl", "app/requirements.lock", "app/alembic.ini", "app/migrations/env.py"):
            self.api.add_migrations(A, B, f, _0200_a=ADDITIVE)
            self.assertManual(self.decide(), f)

    def test_changed_removed_or_moved_migration_stops(self):
        # текст добавляющий, но файл не новый: на сервере эта ревизия могла быть уже применена
        path = VERSIONS + "0103_x.py"
        for status in ("modified", "removed", "renamed", "copied", "changed", None):
            self.api.add_migrations(A, B, _0103_x=ADDITIVE)
            f = self.api.cmp["%s...%s" % (A, B)]["files"][-1]
            f["status"] = status
            self.assertManual(self.decide(), path)
        for prev in (VERSIONS + "0102_x.py", "docs/0103_x.py"):
            self.api.add_migrations(A, B, _0103_x=ADDITIVE)
            f = self.api.cmp["%s...%s" % (A, B)]["files"][-1]
            f.update(status="renamed", previous_filename=prev)
            self.assertManual(self.decide(), path)

    def test_other_new_files_in_migrations_stop(self):
        for name in ("app/migrations/x.py", VERSIONS + "x.py", VERSIONS + "0200_x.txt", VERSIONS + "sub/0200_x.py",
                     VERSIONS + "0200_x.py?ref=main", VERSIONS + "0200_X.py"):
            self.api.cmp["%s...%s" % (A, B)] = {"status": "ahead", "files": [{"filename": name, "status": "added"}]}
            self.assertManual(self.decide(), name)
        self.assertFalse([c for c in self.api.calls if "/contents/" in c])

    def test_unreadable_migration_stops(self):
        path = "%s0200_a.py?ref=%s" % (VERSIONS, B)
        for answer in ([], {}, {"type": "symlink"}, dict(content(ADDITIVE), encoding="none", content=""),
                       dict(content(ADDITIVE), content="")):
            self.api.add_migrations(A, B, _0200_a=ADDITIVE)
            self.api.contents[path] = answer
            self.assertManual(self.decide(), "не удалось прочитать файл")
        self.api.add_migrations(A, B, _0200_a=ADDITIVE)
        self.api.fail.add("/contents/")
        self.assertManual(self.decide(), "не удалось прочитать файл")

    def test_migration_edited_after_merge_stops(self):
        # прошлый выкат мог упасть после миграции: прежний текст применен, правку alembic не повторит
        path = VERSIONS + "0200_a.py"
        self.api.add_migrations(A, B, _0200_a=ADDITIVE)
        self.api.history[path] = [{"sha": B}, {"sha": C}]
        self.assertManual(self.decide(), "правили после слияния")
        for answer in ([], {}, None):
            self.api.history[path] = answer
            self.assertManual(self.decide(), "не удалось прочитать файл")

    def test_additive_migration_keeps_other_stops(self):
        self.api.add_migrations(A, B, _0200_a=ADDITIVE)
        self.api.freeze = [{"number": 7}]
        self.assertManual(self.decide(), "стоп-кран")
        self.api.freeze = []
        self.api.runs = [(12, rolled_back()), (10, deployed())]
        self.assertManual(self.decide(), "ручной откат")

    def test_rollback_still_stops_release_change(self):
        self.api.runs = [(11, rolled_back()), (10, deployed())]
        self.assertManual(self.decide(), "ручной откат")

    def test_checks_run_before_compare(self):
        # стоп-кран и откат проверяются даже для уже выкаченного коммита
        self.api.freeze = [{"number": 5}]
        self.assertManual(self.decide(prev=B), "стоп-кран")


class PickApi:
    """История main (sha -> первый родитель, второй родитель) и запуски CI main по коммитам."""

    def __init__(self, chain, green=(), extra_parent=None):
        self.chain = chain  # список от вершины по первым родителям
        self.green = set(green)
        self.extra_parent = extra_parent or {}  # sha -> второй родитель (merge-коммит)
        self.runs = {}  # sha -> список запусков (переопределение)
        self.jobs = {}  # run id -> задания
        self.fail = set()
        self.calls = []

    def __call__(self, path):
        self.calls.append(path)
        for key in self.fail:
            if key in path:
                raise RuntimeError("HTTP 502")
        pre = "repos/%s/" % REPO
        assert path.startswith(pre), path
        rest = path[len(pre):]
        if rest == "commits/main":
            return {"sha": self.chain[0]}
        if rest.startswith("commits/"):
            sha = rest.split("/")[1]
            i = self.chain.index(sha)
            parents = [{"sha": self.chain[i + 1]}] if i + 1 < len(self.chain) else []
            if sha in self.extra_parent:
                parents.append({"sha": self.extra_parent[sha]})
            return {"sha": sha, "parents": parents}
        if rest.startswith("actions/workflows/ci.yml/runs?head_sha="):
            sha = rest.split("head_sha=")[1].split("&")[0]
            self.assertQuery(rest)
            if sha in self.runs:
                return {"workflow_runs": self.runs[sha]}
            if sha in self.green:
                return {"workflow_runs": [ci_run(sha, 1)]}
            return {"workflow_runs": []}
        if rest.startswith("actions/runs/"):
            rid = int(rest.split("/")[2])
            if rid in self.jobs:
                return {"jobs": self.jobs[rid]}
            return {"jobs": [{"name": n, "conclusion": "success"} for n in g.REQUIRED]
                    + [{"name": "Тильда в браузере (макет)", "conclusion": "failure"}]}
        if rest.startswith("compare/"):
            return {"status": "ahead", "files": [{"filename": "web/src/App.tsx"}]}
        raise AssertionError("неожиданный запрос " + path)

    @staticmethod
    def assertQuery(rest):
        assert "event=push" in rest and "branch=main" in rest, rest


def ci_run(sha, rid, **kw):
    r = {"id": rid, "run_number": rid, "head_sha": sha, "event": "push", "head_branch": "main", "status": "completed",
         "conclusion": "success", "created_at": "2026-12-18T10:00:00Z", "head_repository": {"full_name": REPO}}
    r.update(kw)
    return r


class PickTests(unittest.TestCase):
    """Выбор последнего проверенного коммита main (решение 932 (3))."""
    D, E, F = "d" * 40, "e" * 40, "f" * 40

    def pick(self, api, prev=A, tip=None):
        try:
            return ("ok",) + g.pick(tip or api.chain[0], prev, api, REPO)
        except g.Stop as s:
            return (s.go, s.code, s.msg)

    def test_tip_green_is_picked(self):
        self.assertEqual(self.pick(PickApi([C, B, A], {C, B, A}))[:2], ("ok", C))

    def test_not_yet_checked_tip_falls_back_to_newest_green(self):
        # CI старого коммита закончился раньше нового: выкатываем последний проверенный, вершина придет своим событием
        r = self.pick(PickApi([self.E, self.D, C, B, A], {C, B}))
        self.assertEqual(r[:3], ("ok", C, [self.E, self.D]))

    def test_reaching_current_release_means_nothing_new(self):
        r = self.pick(PickApi([C, B, A], {A}))
        self.assertEqual(r[:2], ("false", 0))
        self.assertIn(C[:12], r[2])
        self.assertEqual(self.pick(PickApi([A, B], {A, B}))[:2], ("false", 0))

    def test_never_goes_below_current_release(self):
        self.assertEqual(self.pick(PickApi([C, A, B], {B}))[:2], ("false", 0))

    def test_no_release_and_no_green_is_red(self):
        self.assertEqual(self.pick(PickApi([C, B], set()), prev=self.D)[:2], ("false", 1))

    def test_unknown_prev_picks_newest_green(self):
        self.assertEqual(self.pick(PickApi([C, B], {B}), prev="")[:2], ("ok", B))

    def test_only_first_parents_are_candidates(self):
        # merge-коммит C со вторым родителем E (коммит ветки PR, зеленый по своим проверкам): E не кандидат
        api = PickApi([C, B, A], {self.E}, extra_parent={C: self.E})
        self.assertEqual(self.pick(api)[:2], ("false", 0))
        self.assertFalse([x for x in api.calls if self.E in x and "commits/" in x])

    def test_pull_request_or_fork_runs_do_not_count(self):
        for bad in ({"event": "pull_request"}, {"head_branch": "feature"}, {"head_repository": {"full_name": "x/r"}},
                    {"head_sha": B}):
            api = PickApi([C, A])
            api.runs[C] = [ci_run(C, 5, **bad)]
            self.assertEqual(self.pick(api)[:2], ("false", 0), bad)

    def test_latest_run_decides(self):
        api = PickApi([C, A])
        api.runs[C] = [ci_run(C, 5), ci_run(C, 7)]
        api.jobs[7] = [{"name": n, "conclusion": "success" if n != "frontend" else "failure"} for n in g.REQUIRED]
        self.assertEqual(self.pick(api)[:2], ("false", 0))
        api.jobs[7] = [{"name": n, "conclusion": "success"} for n in g.REQUIRED]
        self.assertEqual(self.pick(api)[:2], ("ok", C))

    def test_not_completed_cancelled_or_missing_job_is_not_green(self):
        for mod, jobs in (({"status": "in_progress"}, None),
                          ({}, [{"name": n, "conclusion": "success"} for n in g.REQUIRED[1:]]),
                          ({}, [{"name": n, "conclusion": "cancelled"} for n in g.REQUIRED]),
                          ({}, [{"name": n, "conclusion": "skipped"} for n in g.REQUIRED])):
            api = PickApi([C, A])
            api.runs[C] = [ci_run(C, 5, **mod)]
            if jobs is not None:
                api.jobs[5] = jobs
            self.assertEqual(self.pick(api)[:2], ("false", 0), (mod, jobs))

    def test_cancelled_run_with_green_required_is_not_green(self):
        # отменен после обязательных заданий (шли необязательные): не проверен, как и в условии пробуждения verify
        api = PickApi([C, B, A], {B})
        api.runs[C] = [ci_run(C, 5, conclusion="cancelled")]
        self.assertEqual(self.pick(api)[:2], ("ok", B))
        self.assertEqual(g.ci_main_state(api, REPO, C), "not")

    def test_non_required_failure_does_not_block(self):
        self.assertEqual(self.pick(PickApi([C, A], {C}))[:2], ("ok", C))

    def test_unknown_is_red_not_older_commit(self):
        # сбой API у вершины: не переходим к более старому зеленому B, запуск красный
        for key in ("ci.yml/runs?head_sha=" + C, "actions/runs/1/jobs"):
            api = PickApi([C, B, A], {C, B})
            api.fail.add(key)
            r = self.pick(api)
            self.assertEqual(r[:2], ("false", 1), key)
        # сбой чтения родителя не проверенной вершины: тоже красный, а не «нечего выкатывать»
        api = PickApi([C, B, A], {B})
        api.fail.add("commits/" + C)
        self.assertEqual(self.pick(api)[:2], ("false", 1))

    def test_garbage_is_red(self):
        api = PickApi([C, A], {C})
        api.runs[C] = "x"
        self.assertEqual(self.pick(api)[:2], ("false", 1))
        self.assertEqual(self.pick(PickApi([C], {C}), tip="main")[:2], ("false", 1))

    def test_required_matches_wait_checks(self):
        text = (ROOT / "scripts" / "wait-checks.sh").read_text(encoding="utf-8")
        line = [l for l in text.splitlines() if l.startswith("REQUIRED=(")][0]
        self.assertEqual(tuple(re.findall(r'"([^"]+)"', line)), g.REQUIRED)


class DeployStageNewerTests(unittest.TestCase):
    """Перед переключением: более новый проверенный коммит с путями релиза = пропуск (решение 932 (4))."""

    def setUp(self):
        self.api = PickApi([C, B, A])
        self.newer_status = "ahead"

    def call(self, path):
        if "deploy-freeze" in path:
            return []
        if "deploy.yml/runs" in path:
            return {"workflow_runs": [{"id": 10}]}
        if path.endswith("/actions/runs/10/jobs?per_page=50"):
            return {"jobs": deployed()}
        if "/compare/%s...%s" % (A, B) in path:
            return {"status": "ahead", "files": [{"filename": "web/src/App.tsx"}]}
        if "/compare/%s...%s" % (B, C) in path:
            return {"status": self.newer_status, "files": self.newer_files}
        return self.api(path)

    def decide(self, stage="deploy"):
        try:
            return ("true", 0, g.decide(B, A, self.call, REPO, "999", stage))
        except g.Stop as s:
            return (s.go, s.code, s.msg)

    def test_newer_green_with_release_paths_skips(self):
        self.api.green = {C}
        self.newer_files = [{"filename": "web/src/Page.tsx"}]
        r = self.decide()
        self.assertEqual(r[:2], ("false", 0), r)
        self.assertIn(C[:12], r[2])

    def test_newer_green_without_release_paths_goes(self):
        self.api.green = {C}
        self.newer_files = [{"filename": "docs/STATUS.md"}]
        self.assertEqual(self.decide()[:2], ("true", 0))

    def test_newer_diverged_or_incomplete_list_skips(self):
        # #745 С-Ж5: список файлов неполный или история расходится, значит считаем, что пути релиза менялись
        self.api.green = {C}
        docs = [{"filename": "docs/%d.md" % i} for i in range(g.MAX_FILES)]
        self.newer_files = docs[:-1]
        self.assertEqual(self.decide()[:2], ("true", 0))
        self.newer_files = docs
        self.assertEqual(self.decide()[:2], ("false", 0))
        self.newer_files, self.newer_status = docs[:1], "diverged"
        self.assertEqual(self.decide()[:2], ("false", 0))

    def test_newer_with_skip_ci_does_not_skip(self):
        """#745 С-Ж2: у коммита с [skip ci] запуска CI нет, выкат его не ждет, иначе не выкатился бы никто."""
        self.api.runs[C] = []
        self.newer_files = [{"filename": "web/src/Page.tsx"}]
        self.assertEqual(self.decide()[:2], ("true", 0))
        self.api.green = {B}
        self.assertEqual(g.pick(C, A, self.api, REPO), (B, [C]))

    def test_newer_not_green_goes(self):
        self.newer_files = [{"filename": "web/src/Page.tsx"}]
        self.assertEqual(self.decide()[:2], ("true", 0))

    def test_newer_cancelled_ci_does_not_skip(self):
        # CI вершины C отменен после обязательных заданий: события для C нет, поэтому B не пропускается
        self.api.runs[C] = [ci_run(C, 5, conclusion="cancelled")]
        self.newer_files = [{"filename": "web/src/Page.tsx"}]
        self.assertEqual(self.decide()[:2], ("true", 0))

    def test_verify_stage_ignores_newer(self):
        self.api.green = {C}
        self.newer_files = [{"filename": "web/src/Page.tsx"}]
        self.assertEqual(self.decide(stage="verify")[:2], ("true", 0))

    def test_unknown_newer_is_red(self):
        self.api.fail.add("ci.yml/runs?head_sha=" + C)
        self.newer_files = []
        self.assertEqual(self.decide()[:2], ("false", 1))


class OpsAppliedTests(unittest.TestCase):
    """Правка ops/ не держит автовыкат, только если sysupdate.yml уже применил ее на сервере (docs/SYSUPDATE.md)."""

    def setUp(self):
        self.files = [{"filename": "web/src/App.tsx", "status": "modified"}, {"filename": "ops/echo-ctl", "status": "modified"}]
        self.last = C  # последний коммит истории B, менявший ops/
        self.runs = [self.sysupdate()]
        self.newer = []  # запуски более новых коммитов main
        self.jobs = {31: [self.applied()], 33: [self.applied()]}
        self.calls, self.fail, self.slept = [], None, []
        self.base = FakeApi()

    def sysupdate(self, **over):
        return {**{"id": 31, "run_number": 31, "head_sha": C, "event": "push", "head_branch": "main", "status": "completed",
                   "conclusion": "success", "head_repository": {"full_name": REPO}}, **over}

    def applied(self, step="success", conclusion="success", name=g.SYSUPDATE_JOB):
        return {"name": name, "conclusion": conclusion,
                "steps": [{"name": "Итог", "conclusion": "success"}, {"name": g.SYSUPDATE_STEP, "conclusion": step}]}

    def api(self, path):
        self.calls.append(path)
        if self.fail and self.fail in path:
            raise RuntimeError("HTTP 502")
        if "/compare/" in path:
            return {"status": "ahead", "files": self.files}
        if path == "repos/%s/commits?path=ops&sha=%s&per_page=1" % (REPO, B):
            return [{"sha": self.last}] if self.last else []
        if path.startswith("repos/%s/actions/workflows/sysupdate.yml/runs?head_sha=%s&event=push&branch=main" % (REPO, C)):
            return {"workflow_runs": self.runs}
        if path.startswith("repos/%s/actions/workflows/sysupdate.yml/runs?event=push&branch=main" % REPO):
            return {"workflow_runs": self.newer + self.runs}
        if path.startswith("repos/%s/actions/runs/3" % REPO):
            return {"jobs": self.jobs[int(path.split("/")[5])]}
        return self.base(path)

    def decide(self, sleep=None, stage="verify"):
        with mock.patch.object(g.time, "sleep", sleep or self.slept.append):
            try:
                return ("true", 0, g.decide(B, A, self.api, REPO, "999", stage))
            except g.Stop as s:
                return (s.go, s.code, s.msg)

    def assertGo(self, res):
        self.assertEqual(res[:2], ("true", 0), res)

    def assertManual(self, part, stage="verify"):
        r = self.decide(stage=stage)
        self.assertEqual(r[:2], ("false", 1), r)
        self.assertIn(part, r[2])

    def test_applied_goes(self):
        r = self.decide()
        self.assertGo(r)
        self.assertIn("ops/ уже применены на сервере: ops/echo-ctl", r[2])
        self.assertEqual(self.slept, [])

    def test_every_other_outcome_is_manual(self):
        for conclusion in ("failure", "cancelled", "timed_out", "skipped", "action_required", None):
            self.runs = [self.sysupdate(conclusion=conclusion)]
            self.assertManual("не прошло")

    def test_apply_step_must_run(self):
        # на сервере нет механизма обновлений: запуск зеленый, а шаг применения пропущен
        for jobs in ([self.applied("skipped")], [self.applied(conclusion="failure")], [self.applied(name="другое")], [],
                     [{**self.applied(), "steps": []}], [self.applied(), self.applied()]):
            self.jobs = {31: jobs}
            self.assertManual("не прошло")

    def test_foreign_runs_do_not_count(self):
        for bad in ({"event": "workflow_dispatch"}, {"head_branch": "x"}, {"head_repository": {"full_name": "x/r"}}):
            self.runs = [self.sysupdate(**bad)]
            self.assertManual("не найдено")
        self.runs = [self.sysupdate(head_sha=B)]
        self.assertManual("не удалось узнать")

    def test_newer_update_must_be_applied_too(self):
        """Более новое обновление упало или прервано: что стоит на сервере, неизвестно, хотя свой коммит применялся."""
        self.newer = [self.sysupdate(id=33, run_number=33, head_sha=A)]
        self.assertGo(self.decide())
        for over in ({"conclusion": "failure"}, {"conclusion": "cancelled"}):
            self.newer = [self.sysupdate(id=33, run_number=33, head_sha=A, **over)]
            self.assertManual(A[:12] + " не прошло")
        self.newer = [self.sysupdate(id=33, run_number=33, head_sha=A, status="in_progress", conclusion=None)]
        self.assertManual("не закончилось")

    def test_latest_run_decides(self):
        self.runs = [self.sysupdate(), self.sysupdate(id=32, run_number=32, conclusion="failure")]
        self.assertManual("не прошло")

    def test_waits_for_running_apply_then_gives_up(self):
        def finish(delay):
            self.slept.append(delay)
            if len(self.slept) == 2:
                self.runs = [self.sysupdate()]
        self.runs = [self.sysupdate(status="in_progress", conclusion=None)]
        self.assertGo(self.decide(finish))
        self.assertEqual(self.slept, [g.OPS_WAIT_DELAY] * 2)
        self.runs, self.slept = [self.sysupdate(status="in_progress", conclusion=None)], []
        self.assertManual("не закончилось")
        self.assertEqual(len(self.slept), g.OPS_WAIT_TRIES - 1)

    def test_deploy_stage_never_waits(self):
        """Ожидание в очереди выката задержало бы ручной откат, а стоп-кран, поставленный за это время, остался бы незамеченным."""
        running = self.sysupdate(id=33, run_number=33, head_sha=A, status="in_progress", conclusion=None)
        for self.newer, self.runs in (([running], [self.sysupdate()]), ([], [self.sysupdate(status="queued", conclusion=None)]), ([], [])):
            self.assertManual("не закончилось", stage="deploy")
        self.assertEqual(self.slept, [])

    def test_additive_migration_does_not_hide_ops(self):
        path = VERSIONS + "0200_a.py"
        self.files.append({"filename": path, "status": "added"})
        self.base.contents["%s?ref=%s" % (path, B)] = content(ADDITIVE)
        r = self.decide()
        self.assertGo(r)
        self.assertIn("0200_a.py; ops/ уже применены", r[2])
        self.runs = [self.sysupdate(conclusion="failure")]
        self.assertManual("не прошло")

    def test_unknown_is_manual(self):
        for part in ("commits?path=ops", "sysupdate.yml/runs", "runs/31/jobs"):
            self.fail = part
            self.assertManual("не удалось узнать")
        self.fail, self.last = None, None
        self.assertManual("не удалось узнать")
        self.last = "main"
        self.assertManual("не удалось узнать")

    def test_files_sysupdate_does_not_install_are_manual(self):
        for name in ("sudoers-echo-deploy", "fix-sudoers.sh", "bootstrap.sh", "launch-setup.sh", "sysupdate-policy", "echo-api.service",
                     "upload-chunks.sh", "deploy-recover.sh", "check-health.sh", "README.md.sh", "systemd/new.service", "test-x.sh/y", "echo-ctl.bak"):
            self.files[1] = {"filename": "ops/" + name, "status": "modified"}
            self.assertManual("ops/" + name)
        self.assertFalse([c for c in self.calls if "sysupdate" in c])

    def test_removed_or_moved_server_file_is_manual(self):
        for f in ({"filename": "ops/echo-ctl", "status": "removed"}, {"filename": "ops/echo-ctl"},
                  {"filename": "ops/echo-watch", "previous_filename": "ops/echo-ctl", "status": "renamed"},
                  {"filename": "ops/test-a.sh", "previous_filename": "ops/fix-sudoers.sh", "status": "renamed"}):
            self.files[1] = f
            self.assertManual("ops/")

    def test_test_files_need_applied_run_too(self):
        for name in ("test-echo-sysupdate.sh", "test_sysupdate_verify.py", "README.md", "pack-ops.sh", "redact-status.sh"):
            self.files[1] = {"filename": "ops/" + name, "status": "removed"}
            self.assertGo(self.decide())
        self.runs = []
        self.assertManual("не найдено")

    def test_other_manual_reasons_stay(self):
        self.runs = [self.sysupdate(status="queued", conclusion=None)]  # другой причины хватает: применения не ждем
        for name in ("app/requirements.lock", "app/alembic.ini", "app/migrations/env.py"):
            self.files.append({"filename": name, "status": "modified"})
            self.assertManual(name)
            self.files.pop()
        self.assertEqual(self.slept, [])

    def test_list_matches_root_apply(self):
        """Освобожден только файл, который root-apply.sh берет из архива и ставит; тестов в архиве нет."""
        text = (ROOT / "ops" / "root-apply.sh").read_text(encoding="utf-8")
        units = re.search(r"^units=\((.*)\)$", text, re.M)[1].split()
        self.assertEqual(set(units), set(g.OPS_UNITS))
        self.assertEqual({f for f in g.OPS_APPLIED if "/systemd/" in f},
                         {"ops/systemd/" + f for f in units + re.findall(r'^put "\$src/systemd/([\w.-]+)"', text, re.M)})
        beside = set(re.search(r'^for f in (.*); do \[\[ -f "\$src/\$f"', text, re.M)[1].split())
        # политику доверия автоматика не меняет никогда; echo-api.service первым запускает выкат; root-apply.sh исполняется из архива
        self.assertEqual({"ops/" + f for f in beside - {"sysupdate-policy", "echo-api.service"}} | {"ops/root-apply.sh"},
                         {f for f in g.OPS_APPLIED if "/systemd/" not in f})
        pack = (ROOT / "ops" / "pack-ops.sh").read_text(encoding="utf-8")
        packed = set(re.search(r"^files=\((.*?)\)$", pack, re.M | re.S)[1].split())
        self.assertLessEqual(g.OPS_APPLIED, packed)
        self.assertEqual([f for f in packed if g.OPS_GITHUB_RE.match(f)], [])

    def test_names_match_sysupdate_workflow(self):
        wf = yaml.safe_load((ROOT / ".github" / "workflows" / g.SYSUPDATE_WORKFLOW).read_text(encoding="utf-8"))
        self.assertIn("ops/**", wf[True]["push"]["paths"])
        steps = [s for s in wf["jobs"][g.SYSUPDATE_JOB]["steps"] if s.get("name") == g.SYSUPDATE_STEP]
        self.assertEqual(len(steps), 1)
        self.assertNotIn("continue-on-error", steps[0])
        self.assertIn("set -o pipefail", steps[0]["run"])
        self.assertIn("sysupdate-apply", steps[0]["run"])


class LookbackTests(unittest.TestCase):
    def test_pages_and_skipped_runs(self):
        calls = []

        def api(path):
            calls.append(path)
            if "deploy.yml/runs" in path:
                page = int(path.split("page=")[-1])
                if page == 1:
                    return {"workflow_runs": [{"id": i, "conclusion": "skipped"} for i in range(100)]}
                if page == 2:
                    return {"workflow_runs": [{"id": 500, "conclusion": "success"}]}
            if path.endswith("/actions/runs/500/jobs?per_page=50"):
                return {"jobs": deployed()}
            raise AssertionError(path)
        self.assertEqual(g.last_server_action(api, REPO, "1"), ("deploy", 500))
        self.assertFalse([c for c in calls if "/runs/5/jobs" in c])  # пропущенные запуски не читаются


class ReleasePathTests(unittest.TestCase):
    def test_paths(self):
        yes = ["site/index.html", "content/echo-ai/a/b.md", "web/src/App.tsx", "web/package.json",
               "app/echo_api/main.py", "app/migrations/versions/x.py", "app/alembic.ini", "app/requirements.lock"]
        no = ["web/e2e/a.spec.ts", "web/src/a.test.tsx", "web/a.test.ts", "web/src/x/y.test.ts", "docs/x.md",
              "app/tests/test_x.py", "content/lida/a.md", "ops/x", "app/requirements.lock.bak", "sitex/a", "site/pages/oferta.md"]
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
        self.put("commits_main", {"sha": B})  # вершина main = выкатываемый коммит: более новых нет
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
        # шаг 3 #931: у промежуточных коммитов нет своего CI main, поэтому называем полный SHA проверенного коммита
        self.assertIn("ref = %s)" % B, out)
        self.assertNotIn("ref = main", out)

    def test_new_migration_cli(self):
        # скрипт целиком, обе стадии: добавляющая миграция выкатывается, с удалением нет
        name = VERSIONS + "0200_x.py"
        self.put("compare_%s...%s" % (A, B), {"status": "ahead", "files": [{"filename": name, "status": "added"}]})
        self.put("commits?path=" + name, [{"sha": B}])
        for text, want in ((ADDITIVE, (0, "true")), (DESTRUCTIVE, (1, "false"))):
            self.put("contents_%s?ref=%s" % (name, B), content(text))
            for stage in ("verify", "deploy"):
                rc, go, out = self.run_gate("--stage", stage, "--prev", A, B)
                self.assertEqual((rc, go), want, out)
        self.assertIn("op.drop_table", out)
        self.assertIn("ref = %s)" % B, out)

    def test_rollback_annotation_names_no_sha(self):
        # после ручного отката выбранный коммит содержит откаченный код: его SHA в аннотации быть не должно
        Handler.body = (A + "\n").encode()
        self.put("runs_10_jobs", {"jobs": rolled_back()})
        for stage in ("verify", "deploy"):
            rc, go, out = self.run_gate("--stage", stage, "--prev", A, B)
            self.assertEqual((rc, go), (1, "false"), out)
            self.assertIn("ручной откат", out)
            self.assertNotIn(B, out)
            self.assertIn("ref = полный SHA коммита main с прошедшим CI main", out)

    def test_server_mark_stops_auto_even_if_last_run_is_deploy(self):
        rc, go, out = self.run_gate("--stage", "deploy", "--prev", A, "--rolledback", "", B)
        self.assertEqual((rc, go), (0, "true"), out)
        rc, go, out = self.run_gate("--stage", "deploy", "--prev", A, "--rolledback", C, B)
        self.assertEqual((rc, go), (1, "false"), out)
        self.assertIn("ушли ручным откатом", out)
        self.assertNotIn(B, out)

    def test_manual_stage_cli(self):
        self.put("runs_10_jobs", {"jobs": [dict(j, started_at="2026-12-20T10:00:00Z") for j in rolled_back()]})
        # поддельный gh ищет подстроку по порядку имен: «runs_10_jobs» раньше «runs_999»
        self.put("deploy.yml_runs", {"workflow_runs": [{"id": 10}]})
        for created, code in (("2026-12-20T09:00:00Z", 1), ("2026-12-20T11:00:00Z", 0)):
            self.put("runs_999", {"id": 999, "created_at": created})
            rc, go, out = self.run_gate("--stage", "manual", "--prev", A, B)
            self.assertEqual((rc, go), (code, None), out)
            self.assertEqual("::error title=Ручной выкат остановлен::" in out, bool(code), out)
        self.assertIn("Ручной выкат остановлен", self.summary.read_text())

    def test_skip_is_green_notice(self):
        rc, go, out = self.run_gate("--stage", "deploy", "--prev", B, B)
        self.assertEqual((rc, go), (0, "false"), out)
        self.assertIn("::notice", out)

    def test_garbage_version_is_red(self):
        Handler.body = b"<html>error</html>"
        rc, go, out = self.run_gate("--stage", "verify", B)
        self.assertEqual((rc, go), (1, "false"), out)

    def test_pick_writes_sha_or_nothing(self):
        Handler.body = (A + "\n").encode()
        self.put("commits_" + C, {"sha": C, "parents": [{"sha": B}]})
        self.put("commits_" + B, {"sha": B, "parents": [{"sha": A}]})
        self.put("ci.yml_runs?head_sha=" + C, {"workflow_runs": []})
        self.put("ci.yml_runs?head_sha=" + B, {"workflow_runs": []})
        self.out.write_text("")
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "deploy_auto_gate.py"), "--stage", "pick", C],
                           env=self.env, capture_output=True, text=True, timeout=60)
        # CI main нет ни у C, ни у B: поиск дошел до текущего релиза A, зеленый пропуск без sha
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("sha=", self.out.read_text())
        self.assertIn("::notice", r.stdout)
        self.put("ci.yml_runs?head_sha=" + C, {"workflow_runs": [ci_run(C, 3)]})
        self.put("runs_3_jobs", {"jobs": [{"name": n, "conclusion": "success"} for n in g.REQUIRED]})
        self.out.write_text("")
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "deploy_auto_gate.py"), "--stage", "pick", C],
                           env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("sha=%s" % C, self.out.read_text())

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

    def test_ci_main_is_one_group_without_cancel(self):
        # решение 932 (6), шаг 3 #931: push в main одной группой ci-main, идущий не прерывается; PR по ветке с отменой
        ci = yaml.safe_load((DEPLOY.parent / "ci.yml").read_text(encoding="utf-8"))
        on = ci[True] if True in ci else ci["on"]
        self.assertEqual(set(on), {"pull_request", "push"})
        self.assertEqual(on["push"], {"branches": ["main"]})
        c = ci["concurrency"]
        self.assertEqual(c["group"],
                         "${{ github.event_name == 'pull_request' && format('ci-{0}', github.ref) || 'ci-main' }}")
        self.assertEqual(c["cancel-in-progress"], "${{ github.event_name == 'pull_request' }}")
        self.assertNotIn("queue", c)  # по умолчанию один ожидающий: пачка слияний дает один запуск вершины
        self.assertNotIn("run_id", c["group"])

    def test_trigger_is_ci_completion_on_main(self):
        self.assertNotIn("push", self.on)
        wr = self.on["workflow_run"]
        self.assertEqual(wr["workflows"], ["Проверка приложения"])
        self.assertEqual(wr["types"], ["completed"])
        self.assertEqual(wr["branches"], ["main"])
        ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
        self.assertEqual(ci["name"], "Проверка приложения")
        self.assertIn("workflow_dispatch", self.on)

    def test_auto_group_never_cancels_running(self):
        c = self.wf["concurrency"]
        self.assertIs(c["cancel-in-progress"], False)
        self.assertNotIn("queue", c)  # по умолчанию: один ожидающий, новый заменяет прежний
        grp = " ".join(c["group"].split())
        self.assertTrue(grp.endswith("&& 'deploy-auto' || format('deploy-run-{0}', github.run_id) }}"), grp)

    def test_auto_group_key_only_for_runs_that_pass_verify(self):
        # Д2 приемки PR 932: отмененный CI или CI из форка не должен вытеснять ожидающий выкат
        grp = " ".join(self.wf["concurrency"]["group"].split())
        for part in ("github.event_name == 'workflow_run'", "github.event.workflow_run.event == 'push'",
                     "github.event.workflow_run.head_branch == 'main'",
                     "github.event.workflow_run.head_repository.full_name == github.repository",
                     "github.event.workflow_run.conclusion != 'cancelled'"):
            self.assertIn(part, grp)
            self.assertIn(part.replace("github.event_name == 'workflow_run'", "github.event_name != 'workflow_run'")
                          if part.startswith("github.event_name") else part, " ".join(self.jobs["verify"]["if"].split()))

    def test_rollback_only_manual(self):
        self.assertTrue(self.jobs["rollback"]["if"].replace(" ", "").startswith(
            "${{github.event_name=='workflow_dispatch'&&inputs.rollback&&"))

    def test_no_event_payload_used(self):
        text = DEPLOY.read_text(encoding="utf-8")
        for bad in ("workflow_run.head_sha", "workflow_run.id", "workflow_run.artifacts_url", "run-id:",
                    "github-token:"):
            self.assertNotIn(bad, text)

    def test_verify_only_for_push_ci_of_this_repo(self):
        cond = " ".join(self.jobs["verify"]["if"].split())
        for part in ("github.event.workflow_run.event == 'push'", "github.event.workflow_run.head_branch == 'main'",
                     "github.event.workflow_run.head_repository.full_name == github.repository",
                     "github.event.workflow_run.conclusion != 'cancelled'", "github.ref == 'refs/heads/main'",
                     "!inputs.rollback"):
            self.assertIn(part, cond)

    def test_verify_picks_then_checks_then_gates(self):
        v = self.jobs["verify"]
        latest = step(self.jobs, "verify", lambda s: s.get("id") == "latest")
        self.assertEqual(latest["if"].replace(" ", ""), "${{github.event_name=='workflow_run'}}")
        self.assertIn('deploy_auto_gate.py --stage pick "$GITHUB_SHA"', latest["run"])
        pick = step(self.jobs, "verify", lambda s: s.get("id") == "pick")
        self.assertIn("steps.latest.outputs.sha", pick["env"]["INPUT_REF"])
        self.assertIn("compare/${sha}...${GITHUB_SHA}", pick["run"])
        auto = step(self.jobs, "verify", lambda s: s.get("id") == "auto")
        self.assertEqual(auto["if"].replace(" ", ""), "${{github.event_name=='workflow_run'&&steps.pick.outputs.sha!=''}}")
        self.assertIn("deploy_auto_gate.py --stage verify", auto["run"])
        self.assertEqual(v["outputs"]["go"].replace(" ", ""),
                         "${{github.event_name=='workflow_dispatch'&&'true'||steps.auto.outputs.go}}")
        self.assertEqual(v["outputs"]["sha"].replace(" ", ""), "${{steps.pick.outputs.sha}}")
        self.assertEqual(v["permissions"].get("actions"), "read")
        self.assertEqual(v["permissions"].get("issues"), "read")
        self.assertEqual(v["permissions"].get("checks"), "read")
        checkout = [s for s in v["steps"] if s.get("uses", "").startswith("actions/checkout")][0]
        self.assertEqual(checkout["with"]["ref"], "${{ github.sha }}")
        self.assertIn("scripts/deploy_auto_gate.py", checkout["with"]["sparse-checkout"])
        self.assertIn("scripts/wait-checks.sh", checkout["with"]["sparse-checkout"])
        self.assertIn("scripts/migration_gate.py", checkout["with"]["sparse-checkout"])
        names = [s.get("id") or s.get("name") for s in v["steps"]]
        wait = "Обязательные проверки CI этого коммита прошли"
        self.assertLess(names.index(names[0]), names.index("latest"))
        self.assertLess(names.index("latest"), names.index("pick"))
        self.assertLess(names.index("pick"), names.index(wait))
        self.assertGreater(names.index("auto"), names.index(wait))
        self.assertIn('scripts/wait-checks.sh "$SHA"', step(self.jobs, "verify", lambda s: s.get("name") == wait)["run"])

    def test_build_requires_go(self):
        self.assertIn("needs.verify.outputs.go == 'true'", self.jobs["build"]["if"])

    def test_web_tests_run_on_verified_revision(self):
        ci = yaml.safe_load((DEPLOY.parent / "ci.yml").read_text(encoding="utf-8"))
        frontend = ci["jobs"]["frontend"]
        self.assertEqual(frontend["defaults"]["run"]["working-directory"], "web")
        test = step(ci["jobs"], "frontend", lambda s: s.get("run") == "npm test")
        # единственный пропуск: то же дерево целиком уже прошло полный CI своего PR (scripts/ci_same_tree.py)
        self.assertEqual(test["if"], "${{ needs.changes.outputs.tested != 'true' }}")
        self.assertFalse(test.get("continue-on-error"))
        self.assertEqual(test["env"]["VITE_APP_VERSION"], "${{ github.sha }}")
        self.assertIn("verify", self.jobs["build"]["needs"])
        # основная выгрузка (без path): выкатываемый коммит; скрипты блога из main выгружаются отдельно в tools
        checkout = step(self.jobs, "build", lambda s: s.get("uses", "").startswith("actions/checkout@")
                        and "path" not in s.get("with", {}))
        self.assertEqual(checkout["with"]["ref"], "${{ needs.verify.outputs.sha }}")

    def test_blog_never_blocks_product_deploy(self):
        """Решение 895, часть 5б: шаги блога в выкате не валят выкат, deploy зависит от verify напрямую."""
        bf = self.jobs["blog-fetch"]
        self.assertEqual(bf["environment"], "production")
        self.assertEqual(bf["needs"], "verify")
        self.assertIn("needs.verify.outputs.go == 'true'", bf["if"])
        for s in bf["steps"][1:]:
            self.assertTrue(s.get("continue-on-error"), s.get("name"))
        # сборка продукта блога не ждет и о нем не знает: сбой блога не меняет release.tgz
        b = self.jobs["build"]
        self.assertEqual(b["needs"], "verify")
        self.assertIn("!cancelled()", b["if"])
        self.assertIn("needs.verify.result == 'success'", b["if"])
        self.assertNotIn("site-live", yaml.safe_dump(b, allow_unicode=True))
        bb = self.jobs["blog-build"]
        self.assertEqual(bb["needs"], ["verify", "blog-fetch"])
        self.assertIn("needs.verify.outputs.go == 'true'", bb["if"])
        self.assertIn("needs.blog-fetch.outputs.ok == 'true'", bb["if"])
        # чужие статьи разбираются только здесь, и доступа к серверу у задания нет
        self.assertNotIn("environment", bb)
        self.assertNotIn("secrets.", yaml.safe_dump(bb, allow_unicode=True))
        self.assertEqual(bb["permissions"], {"contents": "read"})
        self.assertEqual(bb["steps"][0]["with"]["ref"], "${{ needs.verify.outputs.sha }}")
        run = [s["run"] for s in bb["steps"] if "build.sh" in s.get("run", "")]
        self.assertEqual(len(run), 1)
        self.assertIn('"${{ needs.verify.outputs.sha }}"', run[0])
        for i, s in enumerate(bb["steps"]):
            self.assertTrue(s.get("continue-on-error"), s.get("name"))
            self.assertTrue(i == 0 or ".outcome == 'success'" in s["if"], s.get("name"))
        # выкат о блоге не знает: ни ожидания, ни отката из-за него; ручные откат и выкат в очереди блог не ждут
        d = self.jobs["deploy"]
        self.assertEqual(d["needs"], ["verify", "build"])
        self.assertNotIn("site-live", yaml.safe_dump(d, allow_unicode=True))
        bd = self.jobs["blog-deliver"]
        self.assertEqual(bd["needs"], ["verify", "deploy", "blog-build"])
        self.assertNotIn("concurrency", bd)
        self.assertEqual(bd["environment"], "production")
        self.assertEqual(bd["if"], "${{ !cancelled() && github.ref == 'refs/heads/main' && needs.verify.result == 'success' "
                                   "&& needs.deploy.result == 'success' && needs.deploy.outputs.switched == 'true' }}")
        self.assertEqual(bd["env"]["SHA"], "${{ needs.verify.outputs.sha }}")
        self.assertEqual(bd["steps"][0]["with"]["ref"], "${{ github.sha }}")
        ids = [s.get("id") or s.get("name") for s in bd["steps"]]
        deliver = "Блог echo-ai.tech: выкладка сборки под новый код"
        follow = "Блог echo-ai.tech: страницы по текущему релизу (site-live-follow)"
        self.assertEqual(ids[-3:], ["livedl", deliver, follow])
        st = {s.get("id") or s.get("name"): s for s in bd["steps"]}
        self.assertEqual(st["livedl"]["if"], "${{ needs.blog-build.outputs.ok == 'true' }}")
        self.assertEqual(st[deliver]["if"], "${{ steps.livedl.outcome == 'success' }}")
        for k in ("livedl", deliver, follow):
            self.assertTrue(st[k].get("continue-on-error"), k)
        # follow идет и без сборки, но только если релиз все еще наш: иначе сайт остался бы без статей
        self.assertNotIn("if", st[follow])
        self.assertLess(st[follow]["run"].index('[ "$cur" = "$SHA" ] ||'), st[follow]["run"].index("site-live-follow"))
        self.assertEqual(bb["outputs"], {"ok": "${{ steps.liveup.outcome == 'success' }}"})
        self.assertEqual([s["with"]["name"] for s in bb["steps"] if s.get("id") == "liveup"], ["site-live"])
        self.assertEqual(st["livedl"]["with"]["name"], "site-live")
        self.assertEqual([s["with"]["ref"] for s in bb["steps"] if s.get("id") == "bloguse"], ["${{ github.sha }}"])
        for part in ("!inputs.rollback", "github.ref == 'refs/heads/main'"):
            self.assertIn(part, bb["if"])
        # шаги блога в blog-fetch и blog-build с пределом, сумма пределов меньше предела задания
        bf_limits = [s.get("timeout-minutes") for s in bf["steps"]]
        self.assertTrue(all(isinstance(x, int) for x in bf_limits), bf_limits)
        self.assertLess(sum(bf_limits), bf["timeout-minutes"])
        blog_limits = [s.get("timeout-minutes") for s in bb["steps"]]
        self.assertTrue(all(isinstance(x, int) for x in blog_limits), blog_limits)
        self.assertLess(sum(blog_limits), bb["timeout-minutes"])
        self.assertLess(sum(s["timeout-minutes"] for s in bd["steps"]), bd["timeout-minutes"])
        # follow сам не падает: любой код дает предупреждение
        self.assertNotIn("exit 1", st[follow]["run"])

    def blog_step(self, name, files, **env):
        """Выполнить шаг blog-deliver с подменой команд: (код, вывод, вызовы ssh)."""
        run = next(s["run"] for s in self.jobs["blog-deliver"]["steps"] if name in s.get("name", ""))
        with tempfile.TemporaryDirectory() as d:
            for path, text in files.items():
                p = Path(d, path)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("#!/bin/bash\n" + text)
                p.chmod(0o755)
            r = subprocess.run(["bash", "-e", "-c", run], cwd=d, capture_output=True, text=True, timeout=30, env={
                "PATH": f"{d}/bin:{os.environ['PATH']}", "RUNNER_TEMP": d, "SSH_OPTS": "", "RETRY_S": "0", **env})
            log = Path(d, "calls")
            return r.returncode, r.stdout, log.read_text().splitlines() if log.exists() else []

    def test_blog_deliver_exit_codes(self):
        for code, want in ((0, 0), (3, 0), (1, 1), (5, 5)):
            got = self.blog_step("выкладка сборки", {"scripts/site-live/deliver.sh": f"exit {code}\n"})
            self.assertEqual(got[0], want, code)

    def test_blog_follow_only_for_our_release(self):
        ssh = ('echo "$*" >> calls\ncase "$*" in *status*)\n'
               '  [ "$(grep -c status calls)" -gt "$MISS" ] || exit 255\n  echo "current=$CUR";; esac\n')

        def follow(cur, miss):
            code, out, calls = self.blog_step("site-live-follow", {"bin/ssh": ssh}, SHA="a1", CUR=cur, MISS=str(miss))
            self.assertEqual(code, 0)
            return sum("site-live-follow" in c for c in calls), "::warning::" in out
        self.assertEqual(follow("a1", 0), (1, False))
        self.assertEqual(follow("a1", 2), (1, False))  # разовый обрыв связи страниц не лишает
        self.assertEqual(follow("a1", 3), (0, True))
        self.assertEqual(follow("b2", 0), (0, True))

    def test_deploy_explicit_status_condition(self):
        """Приемка «сломай» PR 1001, С1: без функции статуса неявный success() смотрит всю цепочку needs, и сбой
        задания blog-fetch пропускал выкат при успешной сборке (проверено запуском). Нужны !cancelled() и явный успех
        verify и build; ручной откат выкат по-прежнему пропускает (build skipped)."""
        cond = self.jobs["deploy"]["if"]
        self.assertIn("!cancelled()", cond)
        self.assertIn("needs.verify.result == 'success'", cond)
        self.assertIn("needs.build.result == 'success'", cond)
        self.assertIn("github.ref == 'refs/heads/main'", cond)
        self.assertNotIn("||", cond)
        self.assertEqual(self.jobs["deploy"]["needs"], ["verify", "build"])
        self.assertIn("!inputs.rollback", self.jobs["build"]["if"])

    def test_site_blog_sync_own_queue(self):
        """site-blog-sync.yml: своя очередь (не deploy-production), разбор статей только в задании без секретов."""
        wf = yaml.safe_load((DEPLOY.parent / "site-blog-sync.yml").read_text(encoding="utf-8"))
        self.assertEqual(wf["concurrency"]["group"], "site-live")
        # быстрый путь (REVIEW-TIERS §1в): правка текстовой страницы в main сразу запускает синхронизацию
        push = wf.get("on", wf.get(True))["push"]
        self.assertEqual(push, {"branches": ["main"], "paths": ["site/pages/**"]})
        src = [s for s in wf["jobs"]["fetch"]["steps"] if (s.get("with") or {}).get("path") == "pages-src"]
        self.assertEqual(src[0]["with"]["ref"], "main")
        self.assertEqual([s["env"].get("PAGES_SRC") for s in wf["jobs"]["fetch"]["steps"] if "fetch.sh" in s.get("run", "")],
                         ["pages-src/site/pages"])
        self.assertFalse(wf["concurrency"]["cancel-in-progress"])
        jobs = wf["jobs"]
        self.assertEqual(jobs["fetch"]["environment"], "production")
        self.assertEqual(jobs["deliver"]["environment"], "production")
        self.assertNotIn("environment", jobs["build"])
        self.assertNotIn("secrets.", yaml.safe_dump(jobs["build"], allow_unicode=True))
        for j in jobs.values():
            self.assertNotIn("deploy-production", yaml.safe_dump(j, allow_unicode=True))
        self.assertIn("needs.fetch.outputs.go == 'true'", jobs["build"]["if"])
        run = [s["run"] for s in jobs["build"]["steps"] if "build.sh" in s.get("run", "")]
        self.assertEqual(len(run), 1)
        self.assertIn('"$CODE"', run[0])
        # сборщик читает и данные справочника вне site/: без них страниц /obnovleniya/ в сборке нет
        self.assertEqual(jobs["build"]["steps"][0]["with"]["sparse-checkout"].split(), [".nvmrc", "site", "content/echo-ai/updates"])

    def test_pages_catchup_after_deploy(self):
        """Правка текстовой страницы, вышедшая во время выката, и откат: задание без секретов сверяет сайт с main."""
        j = self.jobs["pages-catchup"]
        self.assertEqual(j["needs"], ["deploy", "rollback", "blog-deliver"])
        # без !cancelled() неявный success() пропустил бы сверку при сбое blog-fetch, автооткате и ручном откате
        self.assertEqual(j["if"], "${{ !cancelled() && (needs.deploy.outputs.switched == 'true' || needs.deploy.result == 'failure' "
                                  "|| needs.rollback.result == 'success' || needs.rollback.result == 'failure') }}")
        self.assertIn("bash scripts/site-live/pages-catchup.sh site/pages", [s.get("run") for s in j["steps"]])
        self.assertEqual([s["env"].get("PAGES_SRC") for s in self.jobs["blog-fetch"]["steps"] if "fetch.sh" in s.get("run", "")],
                         ["pages-src/site/pages"])
        self.assertNotIn("environment", j)
        self.assertNotIn("secrets.", yaml.safe_dump(j, allow_unicode=True))
        self.assertEqual(j["permissions"], {"contents": "read", "actions": "write"})
        src = [s for s in self.jobs["blog-fetch"]["steps"] if (s.get("with") or {}).get("path") == "pages-src"]
        self.assertEqual(src[0]["with"]["ref"], "main")
        self.assertTrue(src[0]["continue-on-error"])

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
        self.assertEqual(regate["if"].replace(" ", ""), "${{github.event_name=='workflow_run'}}")
        self.assertIn('--stage deploy --prev "$PREV" --rolledback "$ROLLED_BACK" "$SHA"', regate["run"])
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

    def test_backup_and_restore_check_before_migration(self):
        """Решение 1250: автовыкат миграции не обходит копию. Миграция только через echo-ctl migrate до
        переключения; там условие проверенного восстановления, свежая копия и ее проверка раньше alembic upgrade."""
        st = self.jobs["deploy"]["steps"]
        mig = [i for i, s in enumerate(st) if "echo-ctl migrate" in s.get("run", "")]
        self.assertEqual(len(mig), 1)
        self.assertLess(mig[0], [s.get("id") for s in st].index("switch"))
        self.assertNotIn("event_name", st[mig[0]]["run"] + st[mig[0]]["if"])  # порядок один для людей и автомата
        self.assertFalse(st[mig[0]].get("continue-on-error"))
        ctl = (ROOT / "ops" / "echo-ctl").read_text(encoding="utf-8")
        body = ctl.split("\n  migrate)\n")[1].split(";;")[0]
        order = [body.index(x) for x in ('"$BACKUP" gate || die', '"$BACKUP" run\n', '"$BACKUP" verify-remote\n',
                                         "-m alembic upgrade head")]
        self.assertEqual(order, sorted(order))

    def test_journal_marks_skipped_when_gate_stopped(self):
        j = step(self.jobs, "deploy", lambda s: s.get("name") == "Журнал выката на сервере")
        self.assertIn('[ "${GO:-1}" = 1 ] || res="skipped"', j["run"])
        self.assertIn("result=$res", j["run"])

    def test_regate_accepts_only_exact_go(self):
        """#745 С-Ж5: grep без -x принял бы строку, где go=true только часть."""
        run = step(self.jobs, "deploy", lambda s: s.get("id") == "regate")["run"]
        self.assertIn("""grep -qx 'go=true' "$RUNNER_TEMP/regate.out" || echo "GO=0" >> "$GITHUB_ENV\"""", run)

    def test_manual_deploy_checks_rollback_before_server_changes(self):
        st = self.jobs["deploy"]["steps"]
        i = [n for n, s in enumerate(st) if "--stage manual" in s.get("run", "")]
        self.assertEqual(len(i), 1)
        s = st[i[0]]
        self.assertEqual(s["if"].replace(" ", ""), "${{github.event_name=='workflow_dispatch'}}")
        self.assertIn('--stage manual --prev "$PREV" "$SHA"', s["run"])
        self.assertNotIn("||", s["run"])
        self.assertFalse(s.get("continue-on-error"))
        names = [x.get("name") for x in st]
        self.assertGreater(i[0], names.index("Состояние до выката"))
        self.assertLess(i[0], names.index("Загрузить релиз (новый каталог, готовый релиз не меняется)"))

    def test_recover_runs_after_failure_or_cancel(self):
        s = step(self.jobs, "deploy", lambda s: "deploy-recover.sh after-failure" in s.get("run", ""))
        self.assertEqual(s["if"], "${{ (failure() || cancelled()) && steps.switch.outcome != 'skipped' }}")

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

    def test_rollback_goes_to_previous_or_chosen_release(self):
        """Issue 2049: ref = main это предыдущий релиз, полный SHA это выбранный; значение идет через окружение, не в текст шага."""
        st = step(self.jobs, "rollback", lambda s: "deploy-recover.sh" in s.get("run", ""))
        self.assertEqual(st["env"], {"TARGET": "${{ inputs.ref }}"})
        self.assertNotIn("inputs.", st["run"])
        for target, want in (("main", "manual-rollback"), ("", "manual-rollback"), (A, "manual-rollback " + A), ("$(id) x", "manual-rollback $(id) x")):
            with tempfile.TemporaryDirectory() as d:
                Path(d, "ops").mkdir()
                Path(d, "ops/deploy-recover.sh").write_text('#!/bin/sh\necho "$@" > args\n[ $# -le 2 ] || exit 9\nexit 4\n')
                Path(d, "ssh").write_text("#!/bin/sh\necho current=x\n")
                for f in ("ops/deploy-recover.sh", "ssh"):
                    Path(d, f).chmod(0o755)
                r = subprocess.run(["bash", "-e", "-c", re.sub(r"\$\{\{.*?\}\}", "1", st["run"])], cwd=d, env={"PATH": d + ":" + os.environ["PATH"], "TARGET": target, "SSH_OPTS": ""})
                self.assertEqual((r.returncode, Path(d, "args").read_text().strip()), (4, want))

    def test_live_checks_result_reaches_the_team(self):
        """Issue 2048, п. 3: и красный, и зеленый итог уходит сторожу; пропущенные и отмененные проверки итогом не считаются."""
        j = self.jobs["live-checks-result"]
        for part in ("!cancelled()", "needs.live-checks.result != 'skipped'", "needs.live-checks.result != 'cancelled'", "needs.deploy.result == 'success'"):
            self.assertIn(part, j["if"])
        send = j["steps"][-1]
        self.assertEqual(send["env"]["RESULT"], "${{ needs.live-checks.result == 'success' && 'ok' || 'red' }}")
        self.assertEqual(send["env"]["SHA"], "${{ needs.verify.outputs.sha }}")
        self.assertIn("echo-ctl live-checks $RESULT $GITHUB_RUN_ID $SHA", send["run"])

    def test_restart_after_rollback_is_marked(self):
        """Настоящий скрипт шага «Состояние до выката»: откаченный релиз доходит до ворот и до шага отметки."""
        mark = step(self.jobs, "deploy", lambda s: s.get("name") == g.RESTART_STEP)
        self.assertEqual(mark["if"], "${{ env.ROLLED_BACK != '' && env.PREV == env.SHA }}")
        names = [s.get("name") for s in self.jobs["deploy"]["steps"]]
        self.assertEqual(names.index(g.RESTART_STEP), names.index("Состояние до выката") + 1)
        run = step(self.jobs, "deploy", lambda s: s.get("name") == "Состояние до выката")["run"]
        for status, want in (("current=%s\nprevious=%s\nrolledback=%s" % (A, B, B), B),
                             ("current=%s\nprevious=%s" % (A, B), ""),
                             ("current=%s\nprevious=%s\nrolledback=%s" % (B, C, C), C),
                             ("current=\nprevious=", "")):
            with tempfile.TemporaryDirectory() as d:
                Path(d, "ssh").write_text("#!/bin/sh\nprintf '%s\\n' \"$STATUS\"\n")
                Path(d, "ssh").chmod(0o755)
                env = {"PATH": d + ":" + os.environ["PATH"], "GITHUB_ENV": d + "/env", "SHA": A, "SSH_OPTS": "", "STATUS": status}
                subprocess.run(["bash", "-e", "-c", run], env=env, check=True, capture_output=True)
                out = Path(d, "env").read_text()
            self.assertEqual(re.findall("^ROLLED_BACK=(.*)$", out, re.M), [want], status)
            self.assertEqual(re.findall("^PREV=(.*)$", out, re.M), [status[8:].split("\n")[0] or "none"], status)

    def test_live_checks_only_after_switch(self):
        lc = self.jobs["live-checks"]
        # страницы echo-ai.tech меняет blog-deliver: проверки до него смотрели бы прежние (приемка «сломай» PR 1451)
        self.assertEqual(lc["needs"], ["deploy", "blog-deliver"])
        self.assertEqual(lc["if"], "${{ !cancelled() && needs.deploy.result == 'success' "
                                   "&& needs.deploy.outputs.switched == 'true' }}")
        self.assertEqual(lc["uses"], "./.github/workflows/live-checks.yml")
        self.assertNotIn("secrets", lc)


if __name__ == "__main__":
    unittest.main()
