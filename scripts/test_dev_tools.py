"""Инструменты исполнителя: отбор затронутых тестов, мутации, открытие PR. Без сети и без базы."""
import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import yaml

import dev_check as dc
import doc_lines
import mutate
import open_pr
import update_deps as ud


def make_repo(tmp, files):
    root = Path(tmp) / "repo"
    root.mkdir()
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    for c in (["init", "-q", "-b", "main"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "1"],
              ["update-ref", "refs/remotes/origin/main", "HEAD"]):
        subprocess.run(["git", *c], cwd=root, check=True)
    return root


class DatabasePlace(unittest.TestCase):
    def test_small_shared_memory_goes_to_disk(self):
        shm, tmp = Path(tempfile.gettempdir()), Path("/disk")
        for free, want in ((64 << 20, tmp), (dc.SHM_MIN + 1, shm)):
            with mock.patch.object(dc.shutil, "disk_usage", return_value=mock.Mock(free=free)):
                self.assertEqual(dc.database_place(shm, tmp), want)
        self.assertEqual(dc.database_place(Path("/нет-такого"), tmp), tmp)


class SelectTests(unittest.TestCase):
    FILES = {
        "app/echo_api/reports/weekly.py": '@router.get("/clients/{cid}/weekly-report")\ndef f(): pass\n',
        "app/echo_api/reports/__init__.py": "",
        "app/echo_api/main.py": "from echo_api.reports import weekly\n",
        "app/tests/helpers.py": "import echo_api.main\n",
        "app/tests/test_direct.py": "from echo_api.reports.weekly import f\n",
        "app/tests/test_package.py": "from echo_api.reports import weekly\n",
        "app/tests/test_route.py": 'def test(client): client.get("/api/clients/1/weekly-report")\n',
        "app/tests/test_other.py": "from echo_api.main import app\n",
        "app/tests/test_longer.py": 'open("myweekly.py")\n',
        "scripts/a.py": "import json\n",
        "scripts/b.py": "from a import x\n",
        "scripts/test_b.py": "import b\n",
        "scripts/test_reader.py": 'open("ci.yml")\n',
        "scripts/test_far.py": "import json\n",
        "scripts/test-run.sh": "bash run.sh\n",
        "scripts/site-live/test-site-live.sh": "bash site-live/deliver.sh\n",
        "scripts/check.test.mjs": "import x from './check.mjs'\n",
    }

    def pick(self, *changed):
        return dc.select_tests(list(changed), self.FILES)

    def test_server_change(self):
        self.assertEqual(self.pick("app/echo_api/reports/weekly.py"),
                         ["app/tests/test_direct.py", "app/tests/test_package.py", "app/tests/test_route.py"])

    def test_scripts_follow_imports_through_modules(self):
        self.assertEqual(self.pick("scripts/a.py"), ["scripts/test_b.py"])
        longer = dict(self.FILES, **{"scripts/0.py": "import b\n", "scripts/test_0.py": "__import__('0')\nfrom d import y\n", "scripts/d.py": "import c0\n",
                                     "scripts/c0.py": "import b\n"})
        self.assertEqual(dc.select_tests(["scripts/a.py"], longer), ["scripts/test_0.py", "scripts/test_b.py"])

    def test_readers_and_changed_tests(self):
        self.assertEqual(self.pick(".github/workflows/ci.yml"), ["scripts/test_reader.py"])
        self.assertEqual(self.pick("app/tests/test_other.py", "app/tests/test_deleted.py"), ["app/tests/test_other.py"])

    def test_shell_and_node_tests(self):
        self.assertEqual(self.pick("scripts/run.sh"), ["scripts/test-run.sh"])
        self.assertEqual(self.pick("scripts/check.mjs"), ["scripts/check.test.mjs"])
        self.assertEqual(self.pick("scripts/site-live/deliver.sh"), ["scripts/site-live/test-site-live.sh"])
        self.assertEqual([dc.test_command(p) for p in self.pick("scripts/run.sh", "scripts/check.mjs", "scripts/b.py")],
                         [["node", "--test", "check.test.mjs"], ["bash", "test-run.sh"], ["python", "-m", "unittest", "test_b"]])

    def test_files_without_tests_are_named(self):
        changed = ["scripts/a.py", "scripts/lonely.py", "ops/deploy-x", "docs/a.md", "web/src/a.ts", "api/seo/a.py", "app/echo_api/main.py", "Dockerfile"]
        self.assertEqual(dc.uncovered(changed, self.FILES, dc.import_graph(self.FILES)), ["scripts/lonely.py", "ops/deploy-x", "Dockerfile"])

    def test_relative_import(self):
        self.assertIn("echo_api.reports.weekly", dc.imports("from .weekly import f", "echo_api.reports.x"))
        self.assertIn("echo_api.db", dc.imports("from .. import db", "echo_api.reports.x"))

    def test_shared_test_code_is_reported(self):
        self.assertEqual(self.pick("app/tests/helpers.py"), [])
        for path in ("app/tests/conftest.py", "app/requirements.lock", "app/pyproject.toml"):
            self.assertRegex(path, dc.SHARED)
        self.assertNotRegex("app/tests/test_a.py", dc.SHARED)

    def test_changed_files_see_commits_edits_new_and_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_repo(tmp, {"a": "1", "b": "1", "c": "1", ".gitignore": "skip\n"})
            (root / "a").write_text("2")
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qam", "2"], cwd=root, check=True)
            (root / "b").unlink()
            (root / "новый").write_text("1")
            (root / "skip").write_text("1")
            self.assertEqual(dc.changed_files(root=root), ["a", "b", "новый"])

    def test_new_test_file_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_repo(tmp, {"scripts/a.py": "1", "app/tests/x": "", "app/echo_api/x": ""})
            (root / "scripts/test_new.py").write_text("import a")
            self.assertEqual(dc.read_sources(root), {"scripts/a.py": "1", "scripts/test_new.py": "import a"})


class PlanTests(unittest.TestCase):
    def names(self, *changed):
        return [j[0] for j in dc.plan(list(changed), {})]

    def test_by_area(self):
        self.assertEqual(self.names("docs/STATUS.md"), ["документы"])
        self.assertEqual(self.names("app/migrations/versions/1.py"), ["ruff", "миграции вверх и вниз"])
        self.assertEqual(self.names("app/requirements-test.lock"), ["ruff", "типы"])
        self.assertEqual(self.names("web/src/main.tsx"), ["кабинет: типы", "кабинет: связанные тесты"])
        self.assertEqual(self.names("web/package.json", "web/src/main.tsx"), ["кабинет: типы", "кабинет: все тесты"])
        self.assertEqual(self.names("site/lib/x.mjs"), ["сайт"])
        self.assertEqual(self.names("ops/deploy-switch"), [])
        self.assertEqual(self.names("api/seo/wordstat.py"), ["api"])

    def test_types_as_in_ci(self):
        """PR 1378, 1379, 1482, 1518 вернули за красную «backend: типы»: локально ее никто не гонял."""
        for path in ("app/echo_api/x.py", "app/pyproject.toml", "app/requirements-types.lock", "scripts/mypy_baseline.py"):
            self.assertIn("типы", self.names(path))
        for path in ("app/tests/test_x.py", "app/echo_api/x.json", "scripts/x.py"):
            self.assertNotIn("типы", self.names(path))

    def test_decision_without_mark_is_named(self):
        head = "20. 23.12.2026 (уточняет решения 5 (кроме п. 12), 6 и 7 и меняет прежнее решение 8; дополняет решение 4; отменяет в решении 9 пункт; не меняет решение 4). "
        with tempfile.TemporaryDirectory() as tmp:
            root = make_repo(tmp, {"docs/decisions/5.md": "5. Уточнено решением 20.\n",
                                   "docs/decisions/6.md": "6. Уточнено решением 120.\n", "docs/decisions/4.md": "4.\n",
                                   "docs/decisions/3.md": "3.\n", "docs/DECISIONS.md": "7. Старое.\n8. Уточнено решением 20.\n"})
            (root / "docs/decisions/20.md").write_text(head + "Подменяет решение 3.\n", encoding="utf-8")
            changed = ["docs/decisions/20.md", "docs/decisions/99.md", "docs/x.md"]
            self.assertEqual(dc.unmarked_decisions(changed, root=root), [("20", "6"), ("20", "7")])
            # старое решение, в которое только дописали пометку, чужих напоминаний не дает
            (root / "docs/decisions/6.md").write_text("6. Дополняет решение 4. Уточнено решением 20.\n", encoding="utf-8")
            self.assertEqual(dc.unmarked_decisions(["docs/decisions/6.md"], root=root), [])
            (root / "docs/decisions/__PR__.md").write_text("__PR__. Заменяет решение 4.\n", encoding="utf-8")
            self.assertEqual(dc.unmarked_decisions(["docs/decisions/__PR__.md"], root=root), [("__PR__", "4")])

    def test_guides_reach_their_tests(self):
        """PR 1417: правку guides/*.md инструмент называл проверенной, а тест инструкций падал уже в CI."""
        for path in ("web/src/guides/google-ga4-find.md", "web/src/guides/deleted.md"):
            self.assertIn("кабинет: все тесты", self.names(path))

    def test_migration_that_waits_for_a_person_is_named(self):
        head = "import sqlalchemy as sa\nfrom alembic import op\nrevision = '1'\ndown_revision = '0'\n\n\ndef upgrade():\n"
        add = "op.add_column('t', sa.Column('a', sa.Integer(), nullable=True))\n"
        place, plain = "app/migrations/versions/", head + "    " + add
        with tempfile.TemporaryDirectory() as tmp:
            root = make_repo(tmp, {place + "0001_old.py": plain, place + "0002_gone.py": plain, "app/migrations/env.py": "a = 1\n"})
            new = {"0001_old.py": plain + "\n", "0003_ok.py": plain, "0004-Bad.py": plain,
                   "0005_loop.py": head + "    for t in 'ab':\n        " + add}
            for name, text in new.items():
                (root / place / name).write_text(text, encoding="utf-8")
            (root / place / "0002_gone.py").unlink()
            paths = [place + n for n in (*new, "0002_gone.py")] + ["app/migrations/env.py", "app/echo_api/x.py"]
            held = dc.manual_migrations(paths, "HEAD", root)
        self.assertEqual([h.split(": ")[0].split("/")[-1] for h in held],
                         ["0001_old.py", "0004-Bad.py", "0005_loop.py", "0002_gone.py", "env.py"])
        self.assertIn("For", held[2])

    def test_api_runs_without_root(self):
        for uid, first in ((0, "runuser"), (1000, sys.executable)):
            with mock.patch.object(dc.os, "geteuid", return_value=uid):
                self.assertEqual(dc.plan(["api/seo/x.py"], {})[0][2][0], first)

    def test_api_tests_are_in_required_job(self):
        """api-tests.yml в обязательные проверки main не входит: рубеж платных запросов держит только этот шаг."""
        jobs = yaml.safe_load((dc.ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
        steps = [s for s in jobs["backend-check"]["steps"] if s.get("working-directory") == "api"]
        self.assertEqual([s["run"] for s in steps], ["python3 -I -m unittest discover -s tests"])
        self.assertFalse({"if", "continue-on-error"} & (set(steps[0]) | {k for k in jobs["backend-check"] if k == "continue-on-error"}))
        self.assertIn("backend-check", jobs["backend"]["needs"])

    def test_cabinet_contract_is_in_required_job(self):
        jobs = yaml.safe_load((dc.ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
        steps = [s for s in jobs["backend-check"]["steps"] if "cabinet_contract.py" in s.get("run", "")]
        self.assertEqual([s["run"].splitlines()[1:] for s in steps],
                         [["(cd scripts && python -m unittest test_cabinet_contract)", "python scripts/cabinet_contract.py"]])
        self.assertFalse({"if", "continue-on-error"} & set(steps[0]))
        for changed in ("app/echo_api/main.py", "web/src/api/client.ts"):
            self.assertIn(dc.CONTRACT, [j[0] for j in dc.plan([changed], {})])

    def test_packages_for_site_delivery(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(dc, "ROOT", Path(tmp)), mock.patch.object(dc.subprocess, "run") as run:
            dc.node_modules([(dc.CONTRACT, ".", [], 1)])
            dc.node_modules([("scripts: site-live/test-site-live.sh", "scripts", [], 1), ("документы", ".", [], 1)])
        self.assertEqual([c.kwargs["cwd"].name for c in run.call_args_list], ["web", "site"])

    def test_note_names_files_without_tests(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(out), \
                mock.patch.multiple(dc, CACHE=Path(tmp), changed_files=lambda _: ["app/tests/conftest.py", "ops/x"], read_sources=dict,
                                    plan=lambda *_: [("а", ".", ["true"], 1)], catch_signals=lambda: None, execute=lambda *_: []):
            dc.main([])
        self.assertIn("\n  app/tests/conftest.py\n  ops/x\n", out.getvalue())
        self.assertRegex(out.getvalue().splitlines()[-1], "отбор неполный.*Без проверки здесь: 2")

    def test_execute_reports_every_failure(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            jobs = [("да", ".", ["true"], 1), ("нет", ".", ["false"], 9), ("нет команды", ".", ["net-takoj-komandy"], 1)]
            self.assertEqual(sorted(dc.execute(jobs, None, 2, Path(tmp))), ["нет", "нет команды"])
            with mock.patch.object(dc, "LIMIT", 0.2):
                self.assertEqual(dc.execute([("завис", ".", ["sleep", "5"], 1)], None, 2, Path(tmp)), ["завис"])

    def test_interrupt_ends_running_and_queued(self):
        """Ctrl+C и SIGTERM: идущее завершено вместе с потомками, очередь не стартует."""
        code = ("import dev_check as d, pathlib, sys; d.catch_signals(); t = pathlib.Path(sys.argv[1]); print('go', flush=True)\n"
                "d.execute([('a', '.', ['sh', '-c', f'sleep 7.5 & echo $! > {t}/pid; wait'], 2), ('b', '.', ['touch', f'{t}/b'], 2)], None, 2, t)")
        for sig in (signal.SIGINT, signal.SIGTERM):
            with tempfile.TemporaryDirectory() as tmp:
                p = subprocess.Popen([sys.executable, "-c", code, tmp], cwd=dc.ROOT / "scripts", stdout=subprocess.PIPE)
                pid = Path(tmp, "pid")
                while not (pid.exists() and pid.read_text().strip()):
                    time.sleep(0.02)
                p.send_signal(sig)
                p.communicate(timeout=5)
                self.assertEqual(p.returncode, 128 + sig)
                self.assertFalse(Path(tmp, "b").exists())
                stat = Path("/proc", pid.read_text().strip(), "stat")
                self.assertTrue(not stat.exists() or " Z " in stat.read_text())

    def test_second_signal_neither_hangs_nor_breaks_cleanup(self):
        """Второй сигнал застает поток на любой строке внутри самого флага, третий уборку: выход один, уборка доведена."""
        code = ("import dev_check as d, signal, sys\n"
                "again = lambda: signal.raise_signal(signal.SIGTERM)\n"
                "left = [int(sys.argv[1])]\n"
                "def inside(frame, event, _):\n"
                "    if frame.f_code.co_name == 'set' and event == 'line':\n"
                "        left[0] -= 1\n"
                "        if not left[0]:\n"
                "            try: again()\n"
                "            except SystemExit: pass\n"
                "    return inside\n"
                "d.catch_signals(); sys.settrace(inside)\n"
                "try: again()\n"
                "finally: sys.settrace(None); again(); print('clean')\n")
        for line in "123":
            with self.subTest(line=line):
                done = subprocess.run([sys.executable, "-c", code, line], cwd=dc.ROOT / "scripts", capture_output=True, text=True, timeout=10)
                self.assertEqual((done.returncode, done.stdout), (128 + signal.SIGTERM, "clean\n"), done.stderr)

    def test_abandoned_databases(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in (f"echo-dev-db.{os.getpid()}.a", "echo-dev-db.99999999.b", "echo-dev-db.old", "other.99999999.c"):
                Path(tmp, name).mkdir()
            self.assertEqual([d.name for d in dc.abandoned(Path(tmp))], ["echo-dev-db.99999999.b"])

    def test_server_failures_and_clean_environment(self):
        """--failed у сервера берет упавшие тесты, а не файлы целиком; чужой DATABASE_URL до тестов не доходит."""
        seen = mock.Mock(return_value=["сервер"])
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.dict(os.environ, DATABASE_URL="postgresql://prod/echo", PYTHONPATH="/x"), \
                mock.patch.multiple(dc, CACHE=Path(tmp), changed_files=lambda _: ["x"], read_sources=dict, uncovered=lambda *_: [],
                                    plan=lambda *_: [("сервер", "app", ["pytest"], 1)], catch_signals=lambda: None, execute=seen,
                                    python_env=lambda: Path(tmp), database=contextlib.nullcontext):
            dc.main([])
            dc.main(["--failed"])
        first, second = (c[0] for c in seen.call_args_list)
        self.assertEqual([j[0][2] for j in (first[0], second[0])], [["pytest"], ["pytest", "--lf"]])
        self.assertFalse({"DATABASE_URL", "PYTHONPATH"} & set(first[1]))

    def test_missing_lock_report_and_held_migration_are_said(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(out), \
                mock.patch.multiple(dc, CACHE=Path(tmp), changed_files=lambda _: ["x"], read_sources=dict, uncovered=lambda *_: [],
                                    plan=lambda *_: [("сервер", "app", ["pytest"], 1)], catch_signals=lambda: None,
                                    execute=lambda *_: [], python_env=lambda: Path(tmp), database=contextlib.nullcontext,
                                    manual_migrations=lambda *_: ["0999.py: цикл"]):
            self.assertEqual(dc.main([]), 0)
            self.assertNotIn("Повтор только упавшего", out.getvalue())
            dc.main(["--failed"])
        for text in ("Порядок блокировок НЕ проверен", "0999.py: цикл", "Миграция сама на сервер не уедет", "Повтор только упавшего"):
            self.assertIn(text, out.getvalue())

    def test_hints_for_the_author_before_review(self):
        for changed, marks, hinted in ((["app/echo_api/a.py"], [("20", "6")], True), (["app/tests/a.py"], [], False)):
            out = io.StringIO()
            with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(out), mock.patch.multiple(
                    dc, CACHE=Path(tmp), changed_files=lambda _: changed, read_sources=dict, uncovered=lambda *_: [],  # noqa: B023
                    plan=lambda *_: [("а", ".", ["true"], 1)], catch_signals=lambda: None, execute=lambda *_: [],
                    unmarked_decisions=lambda *_: marks):  # noqa: B023
                self.assertEqual(dc.main([]), 0)
            self.assertEqual("в решении 6 нет пометки о 20" in out.getvalue(), bool(marks))
            self.assertEqual("mutate.py --changed" in out.getvalue(), hinted)

    def test_crossed_locks_are_shown_even_when_tests_pass(self):
        def run(jobs, env, cores, logs):
            Path(env["ECHO_TEST_LOCK_ORDER"]).write_text(text, encoding="utf-8")
            return []
        for text in ("page и state\n", ""):
            out = io.StringIO()
            with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(out), \
                    mock.patch.multiple(dc, CACHE=Path(tmp), changed_files=lambda _: ["x"], read_sources=dict, uncovered=lambda *_: [],
                                        plan=lambda *_: [("а", ".", ["true"], 1)], catch_signals=lambda: None, execute=run):
                self.assertEqual(dc.main([]), 0)
            self.assertEqual("page и state" in out.getvalue(), bool(text))
            self.assertEqual("Есть встречный порядок блокировок" in out.getvalue(), bool(text))

    def test_failed_reruns_only_failed_and_never_nothing(self):
        jobs = [("а", ".", ["true"], 1), ("б", ".", ["true"], 1)]
        for last, expect in ((["б"], ["б"]), (["в"], ["а", "б"]), ([], ["а", "б"])):
            with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), \
                    mock.patch.multiple(dc, CACHE=Path(tmp), changed_files=lambda _: ["x"], read_sources=dict, plan=lambda *_: list(jobs), uncovered=lambda *_: ["без"],
                                        catch_signals=lambda: None, execute=mock.Mock(return_value=["б"])) as _:
                self.assertEqual(dc.main([]), 1)
                state = next(Path(tmp).glob("failed-*"))
                state.write_text(json.dumps(last), encoding="utf-8")
                dc.execute.reset_mock()
                dc.main(["--failed"])
                got = [j[0] for j in dc.execute.call_args[0][0]] if dc.execute.called else []
                self.assertEqual(got, expect)


class MutateTests(unittest.TestCase):
    CODE = "def allowed(n):\n    if n < 0:\n        return False\n    return n < 10\n"
    TEST = "from m import allowed\nassert allowed(5)\nassert not allowed(10)\n"

    def run_check(self, mutations, command=(sys.executable, "t.py"), dirty=None, limit=30):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = make_repo(tmp, {"m.py": self.CODE, "t.py": self.TEST})
            for name, text in (dirty or {}).items():
                (root / name).write_text(text, encoding="utf-8")
            before = {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}
            result = [v for _, v in mutate.check(mutations, list(command), 2, limit, root)]
            self.assertEqual({p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}, before)
            return result

    def test_verdicts(self):
        self.assertEqual(self.run_check([["m.py", "n < 10", "n < 11"], ["m.py", "n < 0", "n < -1"], ["m.py", "n < 10", "True"]]),
                         ["поймана", "выжила", "поймана"])

    def test_bad_mutations_are_not_counted_as_caught(self):
        got = self.run_check([["m.py", "нет такого", "x"], ["m.py", "return", "x"], ["m.py", "n < 10", "n <"], ["net.py", "a", "b"],
                              ["m.py", "n < 10", "n < 10"], ["/etc/hostname", "a", "b"]])
        self.assertTrue(all(v.startswith("негодная") for v in got), got)

    def test_path_outside_copy_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = make_repo(tmp, {"m.py": self.CODE})
            got = mutate.check([[str(root / "m.py"), "n < 10", "n < 11"]], ["true"], 1, 5, root)
            self.assertTrue(got[0][1].startswith("негодная"), got)

    def test_sees_uncommitted_code(self):
        self.assertEqual(self.run_check([["m.py", "n < 5", "n < 6"]], dirty={"m.py": self.CODE.replace("10", "5"), "t.py": "from m import "
                                        "allowed\nassert not allowed(5)\n"}), ["поймана"])

    def test_sees_new_files(self):
        self.assertEqual(self.run_check([["m.py", "n < 10", "n < 11"]], command=(sys.executable, "new.py"), dirty={"new.py": self.TEST}),
                         ["поймана"])

    def test_interrupted_is_not_a_catch(self):
        with mock.patch.object(mutate, "run", side_effect=[(0, ""), (None, "")]), mock.patch.object(mutate, "STOP") as stop:
            stop.is_set.side_effect = [False, True]
            self.assertEqual(self.run_check([["m.py", "n < 10", "n < 11"]]), ["негодная: прервано"])

    def test_exit_code(self):
        for verdicts, code in ((["поймана"], 0), (["поймана", "выжила"], 1), (["негодная: x"], 1), ([], 1)):
            with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), \
                    mock.patch.multiple(mutate, check=lambda *_, **__: [("m", v) for v in verdicts], catch_signals=lambda: None):  # noqa: B023
                Path(tmp, "m.json").write_text("[]")
                self.assertEqual(mutate.main([f"{tmp}/m.json", "--", "true"]), code)

    def test_broken_baseline_stops(self):
        with self.assertRaises(SystemExit):
            self.run_check([["m.py", "n < 10", "n < 11"]], command=("false",))

    def test_shared_resource_is_not_a_catch(self):
        """Копии мешают друг другу: это видно до мутаций, а не засчитано как «поймана»."""
        with tempfile.TemporaryDirectory() as tmp:
            busy = ("sh", "-c", f"mkdir {tmp}/lock && sleep 0.5 && rmdir {tmp}/lock")
            with self.assertRaisesRegex(SystemExit, "-j 1"):
                self.run_check([["m.py", "n < 10", "n < 11"], ["m.py", "n < 10", "n < 12"]], command=busy)

    def test_hang_and_crash_count_as_caught(self):
        self.assertEqual(self.run_check([["m.py", "n < 10", "__import__('time').sleep(30)"], ["m.py", "n < 10", "__import__('os')._exit(3)"]],
                                        limit=2), ["поймана", "поймана"])

    def test_hang_is_caught_with_children(self):
        started = time.time()
        code, _ = mutate.run(["sh", "-c", "sleep 30 & wait"], "/", 0.3)
        self.assertIsNone(code)
        self.assertLess(time.time() - started, 10)


class AutoMutateTests(unittest.TestCase):
    OLD = "def keep(rows):\n    return rows\n"
    NEW = ("def keep(rows, who, stop):\n    q = rows.where(who.id == 1, who.on)\n    if stop and who.on:\n        return None\n"
           "    while stop:\n        break\n    имя = 'я' if stop else 'он'\n    return [r for r in q if r]\n")

    def made(self, text, lines):
        return [(rank, *mutate.shown(old, new)) for rank, _, (_, old, new) in mutate.auto_mutations(text, "m.py", lines)]

    def test_kinds_of_mutations(self):
        got = self.made(self.NEW, set(range(1, 9)))
        self.assertEqual(sorted(g[2] for g in got if g[0] == 0),
                         ["q = rows.where(True, who.on)", "q = rows.where(who.id == 1, True)"])
        self.assertEqual(sorted(g[2] for g in got if g[0] == 1),
                         sorted(["if False:", "if True:", "while False:", "имя = 'я' if False else 'он'", "имя = 'я' if True else 'он'",
                                 "return [r for r in q if False]", "return [r for r in q if True]"]))
        self.assertEqual(sorted(g[2] for g in got if g[0] == 2), ["if ((stop)):", "if ((who.on)):"])

    def test_meaning_of_the_rest_is_kept(self):
        text = "def a(x, y, z):\n    s = 'a\u2028b'\n    if (x or y) and z:\n        return (m := x) and m\n    if __name__ == '__main__':\n        pass\n    if TYPE_CHECKING:\n        pass\n"
        got = self.made(text, set(range(1, 9)))
        self.assertIn((2, "if (x or y) and z:", "if ((x or y)):"), got)
        self.assertIn((2, "if (x or y) and z:", "if ((z)):"), got)
        self.assertFalse([g for g in got if "__main__" in g[1] or "TYPE_CHECKING" in g[1]])
        self.assertEqual([g[2] for g in got if "m :=" in g[1]], ["return ((m := x))"])
        for _, _, (_, old, new) in mutate.auto_mutations(text, "m.py", set(range(1, 9))):
            compile(text.replace(old, new), "m.py", "exec")

    def test_joining_word_and_short_view(self):
        for word in ("and", "or"):
            got = self.made(f"def a(x, y, z):\n    return x {word} y {word} z\n", {2})
            self.assertIn(f"return ((x) {word} (y))", [g[2] for g in got])
        self.assertEqual(mutate.shown("a = 1\nif x:\n    pass\n", "a = 1\nif True:\n    pass\n"), ("if x:", "if True:"))
        self.assertEqual(self.made("def a(rows, c):\n    return rows.where(*c)\n", {2}), [])

    def test_only_changed_lines_and_old_is_unique(self):
        text = "def a(x):\n    if x:\n        return 1\n\n\ndef b(x):\n    if x:\n        return 2\n"
        found = mutate.auto_mutations(text, "m.py", {7})
        self.assertEqual([line for _, line, _ in found], [7, 7])
        for _, _, (_, old, new) in found:
            self.assertEqual(text.count(old), 1)
            self.assertIn("def a(x):\n    if x:", text.replace(old, new))
        self.assertEqual(mutate.auto_mutations(text, "m.py", {3}), [])

    def test_plan_from_the_working_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_repo(tmp, {"app/echo_api/m.py": self.OLD, "app/tests/test_m.py": "x = 1\n"})
            self.assertEqual(mutate.auto_plan("origin/main", root), ([], 0))
            (root / "app/echo_api/m.py").write_text(self.NEW, encoding="utf-8")
            (root / "app/tests/test_m.py").write_text("x = 1 if x else 2\n", encoding="utf-8")
            (root / "scripts").mkdir()
            (root / "scripts/new.py").write_text("if 1:\n    pass\n", encoding="utf-8")
            (root / "scripts/test_new.py").write_text("if 1:\n    pass\n", encoding="utf-8")
            (root / "scripts/new.sh").write_text("if true; then :; fi\n", encoding="utf-8")
            made, left = mutate.auto_plan("origin/main", root)
            self.assertEqual((left, {m[0] for m in made}), (0, {"app/echo_api/m.py", "scripts/new.py"}))
            self.assertIn("where", made[0][1])  # условия запросов первыми: при пределе они не выпадают
            self.assertEqual(mutate.auto_plan("origin/main", root, limit=3), (made[:3], len(made) - 3))
            self.assertEqual({m[0] for m in mutate.auto_plan("origin/main", root, only=mutate.MUTATED[:1])[0]}, {"app/echo_api/m.py"})

    def test_main_takes_changed_or_a_file(self):
        seen = mock.Mock(return_value=[("m", "поймана")])
        plan = mock.Mock(return_value=([("a.py", "x", "y")], 2))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.multiple(
                mutate, check=seen, catch_signals=lambda: None, auto_plan=plan, changed_lines=lambda *_: {"scripts/a.py": {1}},
                selected_command=lambda *_: ["pytest"]):
            self.assertEqual(mutate.main(["--changed"]), 0)
            self.assertEqual(mutate.main(["--changed", "--", "true"]), 0)
        self.assertEqual([c[0][1] for c in seen.call_args_list], [["pytest"], ["true"]])
        # без своей команды тесты только сервера, поэтому scripts/ не мутируются и об этом сказано
        self.assertEqual([c[1]["only"] for c in plan.call_args_list], [("app/echo_api/",), mutate.MUTATED])
        self.assertEqual(out.getvalue().count("scripts/ не мутирую"), 1)
        self.assertIn("не проверено из-за предела 2", out.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as only_scripts, mock.patch.multiple(
                mutate, catch_signals=lambda: None, auto_plan=lambda *_, **__: ([], 0), changed_lines=lambda *_: {"scripts/a.py": {1}}):
            self.assertEqual(mutate.main(["--changed"]), 2)
        self.assertNotIn("мутировать нечего", only_scripts.getvalue())
        for argv in ([], ["m.json"], ["m.json", "--changed", "--", "true"]):
            with self.assertRaises(SystemExit):
                mutate.main(argv)
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.multiple(mutate, check=seen, catch_signals=lambda: None,
                                                                            auto_plan=lambda *_, **__: ([], 0),
                                                                            changed_lines=lambda *_: {}):
            self.assertEqual(mutate.main(["--changed"]), 0)
        self.assertEqual(seen.call_count, 2)

    def test_selected_command(self):
        def command(changed, selected):
            with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), mock.patch.multiple(
                    dc, select_tests=lambda *_: selected, changed_files=lambda *_: changed, read_sources=lambda *_: {}):
                root = make_repo(tmp, {"app/tests/test_own.py": "x = 1\n", "app/tests/helpers.py": "x = 1\n"})
                return mutate.selected_command("origin/main", root)[1:]

        head = ["scripts/dev_check.py", "--env", "--", "pytest", "-q", "-x"]
        many = [f"app/tests/test_{n}.py" for n in range(mutate.AUTO_TESTS)]
        # тесты из правки важнее отобранных по связям; удаленный и не тест не берутся
        self.assertEqual(command(["app/tests/test_own.py", "app/tests/test_gone.py", "app/tests/helpers.py"], many), [*head, "tests/test_own.py"])
        self.assertEqual(command(["app/echo_api/m.py"], ["app/tests/test_m.py", "scripts/test_x.py"]), [*head, "tests/test_m.py"])
        self.assertEqual(len(command([], many)), len(head) + mutate.AUTO_TESTS)
        for selected in ([], [*many, "app/tests/test_more.py"]):
            with self.assertRaises(SystemExit):
                command([], selected)


class OpenPrTests(unittest.TestCase):
    BODY = "Refs #931\nКарта: нет\n## Уровень приемки\nполный\n## Как проверено\nтесты\nСамопроверка: раздел 7 пройден\n"

    def test_body(self):
        self.assertEqual(open_pr.body_errors(self.BODY), [])
        self.assertEqual(len(open_pr.body_errors("")), 5)
        for word in ("Closes #1", "fixes: #1", "Resolved #1", "Fixes bogdan0dzuba/ech#5", "closes GH-5",
                     "Resolves https://github.com/bogdan0dzuba/ech/issues/5"):
            self.assertTrue(open_pr.body_errors(self.BODY + word), word)

    def test_number_goes_to_names_and_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mark = open_pr.MARK
            (root / "docs").mkdir()
            (root / f"docs/{mark}.md").write_text(f"{mark}. Решение {mark}", encoding="utf-8")
            (root / "docs/x.md").write_text("без номера", encoding="utf-8")
            self.assertEqual(open_pr.fill_number(77, [f"docs/{mark}.md", "docs/x.md", "docs/deleted.md"], root), [f"docs/{mark}.md"])
            made = root / f"docs/{77}.md"
            self.assertEqual(made.read_text(encoding="utf-8"), "77. Решение 77")
            self.assertFalse((root / f"docs/{mark}.md").exists())
            (root / f"docs/{mark}.md").write_text("второй", encoding="utf-8")
            with self.assertRaises(SystemExit):
                open_pr.fill_number(77, [f"docs/{mark}.md"], root)
            # код с заглушкой (эти инструменты и их проверка) не меняется
            (root / "x.py").write_text(mark, encoding="utf-8")
            self.assertEqual(open_pr.fill_number(77, ["x.py"], root), [])

    def open(self, changed, *extra, branch="claude/x", dirty="", opened=(), base="1", log="", docs=0):
        calls = self.calls = []

        def api(method, path, **fields):
            calls.append((method, path))
            self.assertEqual(fields.get("draft", True), True)
            return list(opened) if method == "GET" else {"number": 77}

        def git(*args, **_):
            if args[0] == "merge-base":
                return base
            return "1" if args[-1] == "origin/main" else {"rev-parse": branch + "\n", "status": dirty, "log": log}.get(args[0], "")

        def run(command, **options):
            calls.append((command[0], command[1]))
            if command[0] == "node":
                self.assertIn(options["env"]["ECHO_PR_NUMBER"], ("77", "78"))
                self.assertEqual(options["env"]["ECHO_DOCS_BASE"], "origin/main")  # без базы номер решения не сверяется
                return mock.Mock(returncode=docs)
            return mock.Mock(returncode=0)

        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.multiple(open_pr, api=api, git=git, changed_files=lambda: changed,
                                                                                 manual_migrations=lambda _: ['причина'],
                                                                                 fill_number=lambda *_: []), \
                mock.patch.object(open_pr.subprocess, "run", side_effect=run), contextlib.redirect_stdout(out):
            body = Path(tmp) / "b.md"
            body.write_text(self.BODY, encoding="utf-8")
            open_pr.main(["--title", "т", "--body", str(body), *extra])
        self.printed = out.getvalue()
        return calls

    def test_auto_merge_only_when_ready_and_without_migrations(self):
        merge, ready = ("PUT", "pulls/77/ccr/auto_merge"), ("POST", "pulls/77/ccr/ready_for_review")
        self.assertEqual(self.open(["site/x"])[-2:], [ready, merge])
        calls = self.open(["app/migrations/versions/1.py"])
        self.assertIn(ready, calls)
        self.assertNotIn(merge, calls)
        self.assertIn("не пропустит, напиши это координатору вместе с SHA: причина", self.printed)
        self.assertFalse({merge, ready} & set(self.open(["site/x"], "--draft")))

    def test_edited_documents_are_laid_out(self):
        commit = ("git", "commit")
        with mock.patch.object(open_pr.doc_lines, "lay_file", return_value=True) as lay:
            calls = self.open([doc_lines.DOCS[0], "site/x"])
        self.assertEqual([c.args[0] for c in lay.call_args_list], [open_pr.ROOT / doc_lines.DOCS[0]])
        self.assertLess(calls.index(("node", "scripts/check-docs.mjs")), calls.index(commit))
        with mock.patch.object(open_pr.doc_lines, "lay_file", return_value=False):
            self.assertNotIn(commit, self.open([doc_lines.DOCS[0]]))

    def test_continues_opened_pr(self):
        off, draft = ("DELETE", "pulls/78/ccr/auto_merge"), ("POST", "pulls/78/ccr/convert_to_draft")
        ready = [{"number": 78, "draft": False, "auto_merge": {"merge_method": "squash"}}]
        for args, held in ((["app/migrations/versions/1.py"], False), (["site/x", "--draft"], True)):
            calls = self.open(args[:1], *args[1:], opened=ready)
            self.assertLess(calls.index(off), calls.index(("git", "push")))  # прежнее согласие снято до нового кода
            self.assertNotIn(("PUT", "pulls/78/ccr/auto_merge"), calls)
            self.assertEqual(draft in calls, held)
        calls = self.open(["site/x"], opened=ready)
        self.assertNotIn(("POST", "pulls"), calls)
        self.assertEqual(calls[-1], ("PUT", "pulls/78/ccr/auto_merge"))
        self.assertIn(("PATCH", "pulls/78"), calls)
        self.assertNotIn(("POST", "pulls/78/ccr/ready_for_review"), calls)
        # черновик после отказа проверки документов: снимать нечего, а ready нужен
        calls = self.open(["site/x"], opened=[{"number": 78, "draft": True, "auto_merge": None}])
        self.assertNotIn(off, calls)
        self.assertIn(("POST", "pulls/78/ccr/ready_for_review"), calls)

    def test_bad_documents_or_decision_number_stop_merge(self):
        with self.assertRaisesRegex(SystemExit, "Документы не прошли"):
            self.open(["site/x"], docs=1)
        self.assertFalse({("PUT", "pulls/77/ccr/auto_merge"), ("POST", "pulls/77/ccr/ready_for_review")} & set(self.calls))

    def test_refuses_before_touching_github(self):
        for bad in ({"branch": "main"}, {"branch": "HEAD"}, {"dirty": " M x"}, {"base": "0"}, {"log": "Fixes #5"}):
            with self.assertRaisesRegex(SystemExit, "PR не открыт"):
                self.open([], **bad)


class UpdateDepsTests(unittest.TestCase):
    """scripts/update_deps.py: какие версии брать нельзя. Реестр поддельный, без сети."""
    NOW = datetime(2026, 12, 22, tzinfo=timezone.utc)
    CUT = NOW - timedelta(days=ud.DAYS)

    def times(self, **days):
        return {v.replace("_", ".").lstrip("v"): self.NOW - timedelta(days=d) for v, d in days.items()}

    def test_newest_is_stable_old_enough_and_numeric(self):
        times = self.times(v7_9_0=90, v7_10_0=20, v8_0_0=15, v8_1_0=3) | {"9.0.0-rc.1": self.CUT, "9.0rc1": self.CUT}
        self.assertEqual(ud.newest(times, self.CUT), "8.0.0")
        self.assertEqual(ud.newest(times, self.CUT, major="7"), "7.10.0")
        self.assertEqual(ud.newest(times), "8.1.0")
        self.assertIsNone(ud.newest({"1.0.0": self.NOW}, self.CUT))
        self.assertGreater(ud.key("1.0"), ud.key("1.0rc1"))
        self.assertGreater(ud.key("1.0.post1"), ud.key("1.0"))

    def test_images_get_the_mirror_digest(self):
        old, new = "sha256:" + "a" * 64, "sha256:" + "b" * 64
        with tempfile.TemporaryDirectory() as d:
            wf = Path(d) / ".github" / "workflows"
            wf.mkdir(parents=True)
            text = f"image=mirror.gcr.io/library/caddy:2@{old}\nother: mirror.gcr.io/library/caddy:2\n"
            for name in ("a.yml", "b.yml"):
                (wf / name).write_text(text, encoding="utf-8")
            asked = []
            with contextlib.redirect_stdout(io.StringIO()):
                changed = ud.update_images(Path(d), lambda n, tag: asked.append((n, tag)) or new)
                again = ud.update_images(Path(d), lambda n, tag: new)
            self.assertEqual((changed, again, asked), (["a.yml", "b.yml"], [], [("library/caddy", "2")]))
            self.assertEqual((wf / "b.yml").read_text(encoding="utf-8"), text.replace(old, new))

    def test_foundation_names_newer_branches(self):
        tags = {"postgres": ["9.6", "18", "18.7", "19", "19.0", "20beta1", "latest"], "python": ["3.9", "3.14.9", "3.15.2", "3", "3.16-rc"],
                "ubuntu": ["8", "24.04", "26.04", "26.10", "27.04", "resolute"]}
        with tempfile.TemporaryDirectory() as d:
            wf = Path(d) / ".github" / "workflows"
            wf.mkdir(parents=True)
            digest = "@sha256:" + "a" * 64
            (wf / "a.yml").write_text(f"mirror.gcr.io/library/postgres:18{digest}\n  python-version: '3.14'\n", encoding="utf-8")
            (wf / "b.yml").write_text(f"mirror.gcr.io/library/ubuntu:24.04{digest}\n  python-version: '3.14'\n", encoding="utf-8")
            with mock.patch.object(ud, "fetch", lambda url: {"tags": tags[url.split("/")[5]]}):
                self.assertEqual(ud.foundation(Path(d)),
                                 [("postgres", "18", "19"), ("python", "3.14", "3.15"), ("ubuntu", "24.04", "26.04")])

    def test_problems(self):
        times = self.times(v1_0_0=90, v1_1_0=14, v1_2_0=13)
        def bad(before, after, now=()):
            return ud.problems("npm", {("a", v) for v in before}, {("a", v) for v in after}, lambda n: times, self.CUT, now)
        self.assertEqual(bad(["1.0.0"], ["1.1.0"]), [])  # ровно 14 дней уже можно
        self.assertIn("моложе 14 дней", bad(["1.0.0"], ["1.2.0"])[0])
        self.assertEqual(bad(["1.0.0"], ["1.2.0"], now=["a"]), [])
        self.assertEqual(bad(["1.2.0"], ["1.2.0"]), [])  # уже стояла: правка ее не вносит
        self.assertIn("понизилась", bad(["1.1.0"], ["1.0.0"], now=["a"])[0])
        self.assertIn("не найден", bad(["1.0.0"], ["1.3.0"], now=["a"])[0])  # --now снимает только срок
        self.assertEqual(bad(["1.0.0", "1.1.0"], ["1.0.0"]), [])  # старшая копия просто ушла
        self.assertIn("понизилась, 1.1.0 -> 1.0.0", bad(["1.2.0", "1.1.0"], ["1.2.0", "1.0.0"])[0])  # старшая осталась
        self.assertEqual(bad(["1.1.0"], ["1.1.0", "1.0.0"]), [])  # еще одна копия рядом видна в таблице, но не отказ

    def test_withdrawn_releases_are_not_offered(self):
        at = "2026-01-01T00:00:00Z"
        docs = {ud.HOST + "@s%2Fa": {"time": {"1.0.0": at, "1.1.0": at}, "versions": {"1.0.0": {"deprecated": ""}, "1.1.0": {"deprecated": "x"}}},
                "https://pypi.org/pypi/b/json": {"releases": {"1.0": [{"upload_time_iso_8601": at, "yanked": False}], "2.0": [],
                                                              "1.1": [{"upload_time_iso_8601": at, "yanked": True}]}}}
        with mock.patch.object(ud, "fetch", docs.__getitem__):
            self.assertEqual(set(ud.released("npm", "@s/a")), {"1.0.0"})
            self.assertEqual(set(ud.released("pypi", "b")), {"1.0"})

    def test_articles_follow_server_lock(self):
        lock = "pillow==14.0.0 \\\n    --hash=sha256:new\n    # via x\nother==1 \\\n    --hash=sha256:o\n"
        old = "# pillow\npyyaml==6.0.3 \\\n    --hash=sha256:y\npillow==13.0.0 \\\n    --hash=sha256:a \\\n    --hash=sha256:b\n"
        self.assertEqual(ud.sync_articles(old, lock),
                         "# pillow\npyyaml==6.0.3 \\\n    --hash=sha256:y\npillow==14.0.0 \\\n    --hash=sha256:new\n")

    PY = "p==1.0 \\\n    --hash=sha256:" + "a" * 64 + "\n"

    def entry(self, version, **extra):
        return {"version": version, "resolved": f"{ud.HOST}a/-/a-{version}.tgz", "integrity": f"sha512-{version}", **extra}

    def check(self, npm=None, now=(), inner="1.0.0", deep="1.0.0", **files):
        """check на подложенном наборе: npm это запись прямого пакета a в web, files меняют остальные файлы; база и реестр одни и те же."""
        def lock(entry, inner="1.0.0"):
            return json.dumps({"packages": {"": {"dependencies": {"a": "*"}}, "node_modules/a": entry,
                                            "node_modules/b/node_modules/a": self.entry(inner)}})
        old = {**dict.fromkeys(("web/package-lock.json", "site/package-lock.json"), lock(self.entry("1.0.0"))),
               **dict.fromkeys(ud.PY_LOCKS, self.PY)}
        if inner != "1.0.0":  # в базе прямой пакет новее, а старая копия лежит глубже
            old["web/package-lock.json"] = lock(self.entry(inner))
        names = {"lock": ud.LOCK, "test": ud.TEST, "types": ud.TYPES, "tilda": "app/requirements-tilda.lock", "articles": ud.ARTICLES,
                 "site": "site/package-lock.json", "shrinkwrap": "web/npm-shrinkwrap.json"}
        head = {**old, "web/package-lock.json": lock(npm or self.entry("1.0.0"), deep),
                **{names[k]: lock(v) if k == "site" else v for k, v in files.items()}}

        def file(digest, at="2026-01-01T00:00:00Z"):
            return {"upload_time_iso_8601": at, "yanked": False, "digests": {"sha256": digest * 64}}
        docs = {ud.HOST + "a": {"time": dict.fromkeys(("0.9.0", "1.0.0", "1.1.0"), "2026-01-01T00:00:00Z"),
                                "versions": {v: {"dist": {"integrity": f"sha512-{v}"}} for v in ("0.9.0", "1.0.0", "1.1.0")}},
                "https://pypi.org/pypi/p/json": {"releases": {"0.9": [file("c")], "1.0": [file("a"), file("e", "2026-12-21T00:00:00Z")],
                                                              "1.1": [file("b"), file("f", "2026-12-21T00:00:00Z")]}}}
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in head.items():
                (Path(tmp) / name).parent.mkdir(parents=True, exist_ok=True)
                (Path(tmp) / name).write_text(text, encoding="utf-8")
            with mock.patch.multiple(ud, ROOT=Path(tmp), base=old.__getitem__, fetch=docs.__getitem__), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                ud.check(self.CUT, now)
        return out.getvalue()

    def refused(self, why, **kw):
        with self.assertRaisesRegex(SystemExit, why):
            self.check(**kw)

    def test_check_npm(self):
        self.assertIn("не менялись", self.check())
        self.assertIn("пройдена", self.check(self.entry("1.1.0")))
        for source in ("https://evil.example/a.tgz", ud.HOST + "b/-/b-1.0.0.tgz", "git+ssh://git@github.com/x/a.git", ""):
            for version in ("1.0.0", "1.1.0"):  # и у той версии, что уже стояла
                self.refused("источник не registry", npm=self.entry(version, resolved=source))
        for value in ("sha512-x", ""):
            self.refused("хеш не тот", npm=self.entry("1.0.0", integrity=value))
        self.refused("хеш не тот", site=self.entry("1.0.0", integrity="sha512-x"))
        self.refused("npm-shrinkwrap", shrinkwrap="{}")
        self.refused("прямая зависимость понизилась, 1.1.0 -> 1.0.0", inner="1.1.0")
        self.refused("копия понизилась, 1.0.0 -> 0.9.0", npm=self.entry("1.1.0"), deep="0.9.0")  # другая копия выросла
        self.assertIn("не менялись", self.check(inner="0.9.0", deep="0.9.0"))  # npm поменял те же копии местами
        self.refused("чужое имя", npm=self.entry("1.0.0", name="ms"))
        self.refused("ссылка", npm={"link": True, "resolved": "../x"})
        script = self.entry("1.1.0", hasInstallScript=True)
        self.refused("скрипт установки", npm=script)
        self.assertIn("пройдена", self.check(script, now=["a"]))

    def test_check_python(self):
        def pin(version, digest):
            return self.PY.replace("1.0", version).replace("a" * 64, digest * 64)
        new = pin("1.1", "b")
        self.assertIn("пройдена", self.check(lock=new, articles=new))
        self.refused("расходится", lock=new)
        for line in ("p @ https://evil.example/p.whl", "--index-url https://evil.example/simple", "q @ git+https://x/q",
                     "p==1.1 ; python_version > '3' --hash=sha512:" + "0" * 128 + " \\",
                     "p==1.1 ; python_version > '3' -\"-\"hash=sha512:" + "0" * 128 + " \\"):
            self.refused("посторонняя строка", lock=self.PY + line + "\n")
        self.refused("без хеша", lock="p==1.1 \\\n")
        self.refused("записан дважды", lock=self.PY + self.PY.replace("p==", "P=="))
        for name in ("lock", "test", "types", "tilda", "articles"):  # проверяется каждый файл
            self.refused("хеш не тот", **{name: pin("1.0", "d")})
        self.refused("понизилась", types=pin("0.9", "c"))
        self.refused("хеш не тот", types=pin("1.1", "a"))  # версия новая, а хеш остался от прежней

    def test_new_lock_file_has_no_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(ud, "ROOT", make_repo(tmp, {ud.LOCK: self.PY})):
                self.assertEqual((ud.base(ud.LOCK), ud.base(ud.TEST)), (self.PY, ""))

    def test_fresh_file_in_an_old_python_release(self):
        added = self.PY.rstrip("\n") + " \\\n    --hash=sha256:" + "e" * 64 + "\n"
        self.refused("файл в выпуске моложе", types=added)  # версия стояла, прибавился хеш
        self.assertEqual(ud.py_source("x", added, added, self.CUT), [])  # свежий файл уже стоял: правка его не вносит
        fresh = self.PY.replace("1.0", "1.1").replace("a" * 64, "f" * 64)
        self.refused("файл в выпуске моложе", types=fresh)
        both = fresh.rstrip("\n") + " \\\n    --hash=sha256:" + "b" * 64 + "\n"
        self.refused("файл в выпуске моложе", types=both)  # старый файл рядом свежего не оправдывает
        self.assertIn("пройдена", self.check(types=fresh, now=["p"]))

    def test_failed_audit_is_not_a_clean_result(self):
        with mock.patch.object(ud, "PY_LOCKS", ()), mock.patch.object(ud.subprocess, "run") as run:
            run.return_value = mock.Mock(stdout='{"message": "нет сети"}', stderr="")
            with self.assertRaisesRegex(SystemExit, "не ответил"):
                ud.vulnerable()


class DocLinesTests(unittest.TestCase):
    TAIL = "Второе предложение про то же самое, чтобы строка стала длиннее двухсот знаков и ее пришлось делить. "

    def long(self, *parts):
        text = " ".join(parts) + " " + self.TAIL * 3
        return text.strip()

    def test_paragraph_and_nested_item(self):
        text = self.long("Первое. ")
        out = doc_lines.layout(text).split("\n")
        self.assertEqual(out, ["Первое."] + [self.TAIL.strip()] * 3)
        item = doc_lines.layout("  - " + text).split("\n")
        self.assertEqual(item[0], "  - Первое.")
        self.assertEqual(set(item[1:]), {"    " + self.TAIL.strip()})
        self.assertEqual(doc_lines.layout("Первое. Второе."), "Первое. Второе.")

    def test_where_not_to_split(self):
        for part in ("см. Раздел", "п. 3 и т. Д", "`a; b. C`", "конец. - Не пункт", "конец. 1. Не номер", "конец. # Не заголовок",
                     "конец. > Не цитата", "конец. | Не таблица", "слово. со строчной"):
            line = doc_lines.layout(self.long(part)).split("\n")[0]
            self.assertTrue(line.startswith(part), (part, line))

    def test_code_heading_and_short_table_stay(self):
        long = self.long("Первое.")
        for text in ("```\n" + long + "\n```", "## " + long, "| a | b |\n|---|---|\n| 1 | 2 |"):
            self.assertEqual(doc_lines.layout(text), text)

    def test_long_table_becomes_list(self):
        rows = ["| Путь | Что | PR |", "|---|---|---|", "| GET /a | " + self.long("Верно.") + self.TAIL * 2 + " `x|y` и `p\\|q` | 5 |",
                "| POST /b | коротко |", "| **c** | d | 6 | лишнее |"]
        out = doc_lines.layout("Текст\n" + "\n".join(rows) + "\n\nПосле").split("\n")
        self.assertEqual(out[:6], ["Текст", "", "*Путь · Что · PR*", "", "- **GET /a**", "  Что: Верно."])
        self.assertEqual(out[-10:], ["  `x|y` и `p|q`", "  PR: 5", "- **POST /b**", "  Что: коротко", "- **c**", "  Что: d", "  PR: 6",
                                    "  лишнее", "", "После"])

    def test_other_markup_stays(self):
        long = self.long("Первое.")
        for text in ("~~~\n```\n" + long + "\n~~~", "````\n```\n" + long + "\n````", "```\n```py\n" + long + "\n```",
                     "a | b\n---|---\n" + long + " | 2", "  | a | b |\n  |---|---|\n  | " + long + " | 2 |", "    " + long):
            self.assertEqual(doc_lines.layout(text), text)
        self.assertIn("\nПервое.\n", doc_lines.layout("```\nx\n```\n" + long))  # после блока снова делим

    def test_row_without_closing_bar_keeps_last_cell(self):
        out = doc_lines.layout("| a | b |\n|---|---|\n| к | " + self.long("Верно.") + self.TAIL * 2 + "хвост\n| к2 | конец")
        self.assertIn("хвост", out)
        self.assertTrue(out.endswith("- **к2**\n  конец"))

    def test_repeat_changes_nothing_and_docs_are_laid(self):
        for name in doc_lines.DOCS:
            text = (doc_lines.ROOT / name).read_text(encoding="utf-8")
            once = doc_lines.layout(text)
            self.assertEqual(doc_lines.layout(once), once, name)

    def merge(self, ours, theirs, base=None, before=lambda git, root: None):
        """Ветка от прежней раскладки правит документ, main его тем временем переложил и тоже поправил."""
        doc = doc_lines.DOCS[0]
        base = base or self.long("Первое.") + "\n\nВторой абзац.\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = make_repo(tmp, {name: base for name in doc_lines.DOCS})

            def git(*args):
                return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=root, check=True,
                                      capture_output=True, text=True).stdout

            git("config", "user.name", "t")
            git("config", "user.email", "t@example.com")
            git("branch", "work")
            new = theirs(base)
            if new is None:
                (root / doc).unlink()
            else:
                (root / doc).write_text(new, encoding="utf-8")
            git("commit", "-qam", "main")
            git("checkout", "-q", "work")
            (root / doc).write_text(ours(base), encoding="utf-8")
            (root / "new.txt").write_text("1", encoding="utf-8")
            git("add", "-A")
            git("commit", "-qm", "work")
            before(git, root)
            with mock.patch.object(doc_lines, "ROOT", root), contextlib.redirect_stdout(io.StringIO()):
                code = doc_lines.merge("main")
            return code, (root / doc).exists() and (root / doc).read_text(encoding="utf-8"), git("status", "--porcelain"), git("rev-list", "--parents", "-1", "HEAD")

    def test_merge_keeps_both_edits(self):
        code, text, status, parents = self.merge(lambda t: t.replace("Первое.", "Первое наше."),
                                                 lambda t: doc_lines.layout(t.replace("Второй", "Второй их")))
        self.assertEqual((code, status, len(parents.split())), (0, "", 3))
        self.assertTrue(text.startswith("Первое наше.\nВторое"))
        self.assertIn("Второй их абзац.", text)
        self.assertNotIn("<<<<", text)

    def test_merge_leaves_real_conflict_to_author(self):
        code, text, status, _ = self.merge(lambda t: t.replace("Первое.", "Первое наше."), lambda t: doc_lines.layout(t.replace("Первое.", "Первое их.")))
        self.assertEqual(code, 1)
        self.assertLess(text.index("<<<<<<< "), text.index("Первое наше."))
        self.assertLess(text.index("Первое наше."), text.index("======="))
        self.assertLess(text.index("======="), text.index("Первое их."))
        self.assertIn("UU " + doc_lines.DOCS[0], status)

    def test_conflict_only_after_layout_is_not_committed(self):
        """git свел бы версии сам, а разложенные спорят: ветка удлинила строку, и таблица стала списком."""
        rows = ["| a%d | b |" % i for i in range(9)]
        base = "| Что | Как |\n|---|---|\n" + "\n".join(rows) + "\n"
        code, text, status, parents = self.merge(lambda t: t.replace("| a0 | b |", "| a0 | " + self.TAIL * 5 + "|"),
                                                 lambda t: t.replace("| a8 | b |", "| a8 | их |"), base)
        self.assertEqual((code, len(parents.split())), (1, 2))
        self.assertIn("UU " + doc_lines.DOCS[0], status)
        self.assertIn("<<<<", text)

    def refuse(self, why, before):
        """Отказ до начала: ни коммита, ни правки в документе."""
        doc, seen = doc_lines.DOCS[0], {}

        def spy(git, root):
            before(git, root)
            seen.update(root=root, git=git, state=(git("rev-parse", "HEAD"), git("status", "--porcelain"), (root / doc).read_text(encoding="utf-8")))

        def after():
            git, root = seen["git"], seen["root"]
            return git("rev-parse", "HEAD"), git("status", "--porcelain"), (root / doc).read_text(encoding="utf-8")

        real = doc_lines.merge

        def merge(ref):
            with self.assertRaisesRegex(SystemExit, why):
                real(ref)
            self.assertEqual(after(), seen["state"])
            return 2

        with mock.patch.object(doc_lines, "merge", merge):
            code, *_ = self.merge(lambda t: t.replace("Первое.", "Первое наше."), lambda t: t.replace("Второй", "Второй их"), before=spy)
        self.assertEqual(code, 2)

    def test_refuses_unfinished_merge(self):
        self.refuse("не закончено", lambda git, root: git("merge", "-q", "-s", "ours", "--no-commit", "main"))

    def test_refuses_uncommitted_edit(self):
        self.refuse("закоммить", lambda git, root: (root / doc_lines.DOCS[0]).write_text("правка", encoding="utf-8"))

    def test_refuses_when_git_did_not_start(self):
        def before(git, root):  # на пути слияния лежит посторонний файл
            git("checkout", "-q", "main")
            (root / "stray.txt").write_text("main", encoding="utf-8")
            git("add", "-A")
            git("commit", "-qm", "stray")
            git("checkout", "-q", "work")
            (root / "stray.txt").write_text("мое", encoding="utf-8")

        self.refuse("не начал", before)

    def test_refuses_several_or_no_common_bases(self):
        def cross(git, root):
            work, main = git("rev-parse", "work").strip(), git("rev-parse", "main").strip()
            git("merge", "-q", "--no-edit", main)
            git("checkout", "-q", "main")
            git("merge", "-q", "--no-edit", work)
            git("checkout", "-q", "work")

        self.refuse("предков 2", cross)
        self.refuse("предков 0", lambda git, root: (git("checkout", "-q", "--orphan", "alone"), git("commit", "-qm", "alone")))

    def test_conflict_sides_are_named_right(self):
        """git checkout --ours и --theirs берут свою сторону."""
        with tempfile.TemporaryDirectory() as tmp:
            root = make_repo(tmp, {"a.md": "x"})
            with mock.patch.object(doc_lines, "ROOT", root):
                doc_lines._mark_conflict("a.md", ["наше", "база", "их"])
            shown = [subprocess.run(["git", "show", f":{n}:a.md"], cwd=root, check=True, capture_output=True, text=True).stdout for n in (1, 2, 3)]
        self.assertEqual(shown, ["база", "наше", "их"])

    def test_table_edges(self):
        cell = "Верно. " + "А" * (doc_lines.LONG - 8) + "."
        text = "| a | b |\n|---|---|\n| к | " + cell + " |\n| к2 | " + "б" * doc_lines.LONG_ROW + " |\n|"
        once = doc_lines.layout(text)
        self.assertIn("  Верно.\n", once)
        self.assertEqual(doc_lines.layout(once), once)

    def test_document_deleted_in_main(self):
        code, text, _, parents = self.merge(lambda t: t, lambda t: None)
        self.assertEqual((code, text, len(parents.split())), (0, False, 3))

    def test_runs_from_git_show_in_branch_without_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_repo(tmp, {name: self.long("Первое.") for name in doc_lines.DOCS})
            done = subprocess.run([sys.executable, "-", "--merge", "main"], cwd=root, capture_output=True, text=True,
                                  input=Path(doc_lines.__file__).read_text(encoding="utf-8"))
            self.assertEqual((done.returncode, done.stdout), (0, "main уже влит\n"), done.stderr)


if __name__ == "__main__":
    unittest.main()
