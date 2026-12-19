"""Фильтр путей CI (задание changes в .github/workflows/ci.yml, Issue 490).

1. Решение задания: настоящий bash-скрипт шага из ci.yml с поддельным git, разные наборы файлов.
2. Список read_by_code полный: документы docs/, которые читает код (тесты, скрипты, кабинет, сайт), должны в нем быть,
   иначе PR с правкой такого документа прошел бы без тестов, которые его читают.
"""
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CI = ROOT / ".github" / "workflows" / "ci.yml"
BOOTSTRAP = ROOT / ".github" / "workflows" / "bootstrap-check.yml"
# bash -e: так GitHub запускает run без shell; bash -eo pipefail: при shell: bash. Решение не должно зависеть от этого.
SHELLS = (["bash", "-e", "-c"], ["bash", "-eo", "pipefail", "-c"])


def diff_script(wf=CI, job="changes"):
    jobs = yaml.safe_load(wf.read_text(encoding="utf-8"))["jobs"]
    return [s for s in jobs[job]["steps"] if s.get("id") == "diff"][0]["run"]


def decide(files, event="pull_request", git_fails=False, base="main", shell=SHELLS[0], wf=CI, key="code"):
    """Запуск шага с поддельным git; возвращает значение code (или ops) из GITHUB_OUTPUT."""
    with tempfile.TemporaryDirectory() as d:
        fake = Path(d) / "git"
        listing = Path(d) / "files"
        listing.write_text("".join(f + "\n" for f in files), encoding="utf-8")
        fake.write_text("#!/bin/sh\n%s\n" % ("exit 1" if git_fails else 'cat "%s"' % listing), encoding="utf-8")
        fake.chmod(0o755)
        out = Path(d) / "out"
        out.write_text("", encoding="utf-8")
        env = dict(os.environ, PATH="%s:%s" % (d, os.environ["PATH"]), GITHUB_EVENT_NAME=event, GITHUB_OUTPUT=str(out),
                   BASE_REF=base)
        subprocess.run(shell + [diff_script(wf)], env=env, check=True, capture_output=True)
        vals = re.findall(r"^%s=(\w+)$" % key, out.read_text(encoding="utf-8"), re.M)
        assert len(vals) == 1, vals
        return vals[0]


class DecideTests(unittest.TestCase):
    def test_docs_only_skips(self):
        self.assertEqual(decide(["docs/STATUS.md", "docs/reviews/x/y.md", "README.md", "AGENTS.md"]), "false")

    def test_any_code_runs(self):
        for f in ("app/echo_api/main.py", "web/src/App.tsx", ".github/workflows/ci.yml", "ops/x.sh", "scripts/a.py",
                  "docs/roadmap/items.json", "docs/x.png", "web/src/guides/dns.md", "app/README.md", "site/a.md",
                  "content/x/01.md"):
            self.assertEqual(decide(["docs/STATUS.md", f]), "true", f)

    def test_doc_read_by_tests_runs(self):
        self.assertEqual(decide(["docs/ADMIN.md"]), "true")

    def test_push_git_error_and_empty_run(self):
        self.assertEqual(decide(["docs/STATUS.md"], event="push"), "true")
        self.assertEqual(decide(["docs/STATUS.md"], git_fails=True), "true")
        self.assertEqual(decide([]), "true")

    def test_quoted_odd_name_runs(self):
        self.assertEqual(decide(['"docs/\\321\\217.md"']), "true")

    def test_base_not_main_runs(self):
        """Стопка веток: база другая ветка, разница считается с ней, смена базы на main CI не перезапускает."""
        self.assertEqual(decide(["docs/STATUS.md"], base="claude/other"), "true")
        self.assertEqual(decide(["docs/STATUS.md"], base=""), "true")

    def test_long_list_with_pipefail(self):
        """grep -q в конвейере при pipefail давал SIGPIPE и ложное «только документы» на длинном списке."""
        files = ["app/m%05d.py" % i for i in range(20000)] + ["docs/STATUS.md"]
        for shell in SHELLS:
            self.assertEqual(decide(files, shell=shell), "true", shell)
            self.assertEqual(decide(["docs/STATUS.md"] + files, shell=shell), "true", shell)
            self.assertEqual(decide(["docs/S%05d.md" % i for i in range(20000)], shell=shell), "false", shell)

    def test_docs_decision_same_under_pipefail(self):
        for files in (["docs/STATUS.md"], ["docs/ADMIN.md"], ["docs/STATUS.md", "app/x.py"]):
            self.assertEqual(decide(files, shell=SHELLS[0]), decide(files, shell=SHELLS[1]), files)


class BootstrapDecideTests(unittest.TestCase):
    """Тот же класс ошибок в bootstrap-check.yml (задание changes, выход ops)."""

    def ops(self, files, **kw):
        return decide(files, wf=BOOTSTRAP, key="ops", **kw)

    def test_ops_and_base(self):
        self.assertEqual(self.ops(["docs/STATUS.md"]), "false")
        self.assertEqual(self.ops(["ops/x.sh"]), "true")
        self.assertEqual(self.ops(["docs/STATUS.md"], base="claude/other"), "true")
        self.assertEqual(self.ops(["docs/STATUS.md"], event="workflow_dispatch"), "true")

    def test_long_list_with_pipefail(self):
        files = ["ops/m%05d.sh" % i for i in range(20000)]
        for shell in SHELLS:
            self.assertEqual(self.ops(files, shell=shell), "true", shell)


class MatrixTests(unittest.TestCase):
    """Число частей в ECHO_TEST_SHARD, E2E_SHARD и в сверке backend совпадает с матрицей: при «part: [1, 2]» и «/3»
    треть набора молча не шла бы."""

    def test_parts_match_matrix(self):
        jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
        for job, var in (("backend-part", "ECHO_TEST_SHARD"), ("e2e-shard", "E2E_SHARD")):
            parts = jobs[job]["strategy"]["matrix"]["part"]
            envs = [st.get("env", {}).get(var) for st in jobs[job]["steps"] if var in st.get("env", {})]
            self.assertEqual(len(envs), 1, job)
            self.assertEqual(envs[0], "${{ matrix.part }}/%d" % len(parts), job)
            self.assertEqual(parts, list(range(1, len(parts) + 1)), job)
        n = len(jobs["backend-part"]["strategy"]["matrix"]["part"])
        check = [st["run"] for st in jobs["backend"]["steps"] if "check_test_shards.py" in st.get("run", "")]
        self.assertEqual(len(check), 1)
        self.assertTrue(check[0].rstrip().endswith(" %d" % n), check[0])


class BackendGateTests(unittest.TestCase):
    def test_workflow_check_required(self):
        jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
        gate = jobs["backend"]
        self.assertIn("backend-check", gate["needs"])
        self.assertEqual(jobs["backend-check"]["if"], jobs["backend-part"]["if"])
        self.assertEqual(jobs["backend-check"]["needs"], "changes")
        step = next(s for s in gate["steps"] if s.get("id") == "parts")
        self.assertEqual(step["env"]["CHECK"], "${{ needs.backend-check.result }}")
        for changes, code, parts, check, ok, run in (
            ("success", "true", "success", "success", True, "true"),
            ("failure", "", "success", "success", True, "true"),
            ("success", "false", "skipped", "skipped", True, "false"),
            ("success", "true", "success", "failure", False, ""),
            ("success", "true", "success", "skipped", False, ""),
            ("failure", "false", "skipped", "skipped", False, ""),
            ("success", "false", "skipped", "failure", False, ""),
            ("success", "true", "failure", "success", False, ""),
        ):
            with self.subTest(changes=changes, code=code, parts=parts, check=check), tempfile.TemporaryDirectory() as d:
                out = Path(d) / "out"
                out.touch()
                env = dict(os.environ, CHANGES=changes, CODE=code, PARTS=parts, CHECK=check, GITHUB_OUTPUT=str(out))
                result = subprocess.run(SHELLS[0] + [step["run"]], env=env, capture_output=True)
                self.assertEqual(result.returncode == 0, ok, result.stdout)
                self.assertEqual(out.read_text().strip(), "run=" + run if run else "")


READ = re.compile(r"read_text|read_bytes|open\(|readFile|import |import\(|glob|\?raw|fetch\(")
DOC = re.compile(r"""docs/([\w./-]+\.\w+)|["']docs["']\s*/\s*["']([\w./-]+)["']""")
SCAN = ("app", "scripts", "web/src", "web/e2e", "web/scripts", "site/src", "site/scripts")


class ReadByCodeTests(unittest.TestCase):
    def test_docs_read_by_code_are_listed(self):
        m = re.search(r"read_by_code='([^']*)'", diff_script())
        self.assertTrue(m, "в шаге нет read_by_code")
        listed = re.compile(m.group(1))
        missing = []
        for top in SCAN:
            base = ROOT / top
            if not base.exists():
                continue
            for p in base.rglob("*"):
                if p.suffix not in (".py", ".ts", ".tsx", ".mjs", ".js", ".sh", ".astro") or "node_modules" in p.parts:
                    continue
                if p.name == Path(__file__).name:
                    continue
                for n, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                    if not READ.search(line) and not re.search(r"""["']docs["']\s*/""", line):
                        continue
                    for a, b in DOC.findall(line):
                        doc = "docs/" + (a or b)
                        if not listed.search(doc):
                            missing.append("%s:%d %s" % (p.relative_to(ROOT), n, doc))
        self.assertEqual(missing, [], "код читает документы, их нет в read_by_code ci.yml")


if __name__ == "__main__":
    unittest.main()
