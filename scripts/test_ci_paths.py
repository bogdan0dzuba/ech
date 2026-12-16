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


def diff_script():
    jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
    return [s for s in jobs["changes"]["steps"] if s.get("id") == "diff"][0]["run"]


def decide(files, event="pull_request", git_fails=False):
    """Запуск шага с поддельным git; возвращает значение code из GITHUB_OUTPUT."""
    with tempfile.TemporaryDirectory() as d:
        fake = Path(d) / "git"
        listing = Path(d) / "files"
        listing.write_text("".join(f + "\n" for f in files), encoding="utf-8")
        fake.write_text("#!/bin/sh\n%s\n" % ("exit 1" if git_fails else 'cat "%s"' % listing), encoding="utf-8")
        fake.chmod(0o755)
        out = Path(d) / "out"
        out.write_text("", encoding="utf-8")
        env = dict(os.environ, PATH="%s:%s" % (d, os.environ["PATH"]), GITHUB_EVENT_NAME=event, GITHUB_OUTPUT=str(out))
        subprocess.run(["bash", "-e", "-c", diff_script()], env=env, check=True, capture_output=True)
        vals = re.findall(r"^code=(\w+)$", out.read_text(encoding="utf-8"), re.M)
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
