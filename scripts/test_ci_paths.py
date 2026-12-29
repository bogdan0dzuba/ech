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


def decide(files, event="pull_request", git_fails=False, base="main", shell=SHELLS[0], wf=CI, key="code", absent=False):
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
        if absent and not vals:
            return ""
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


class TextPagesTests(unittest.TestCase):
    """Текстовые страницы сайта (REVIEW-TIERS §1в): без тестов кабинета и сервера, но с проверкой сайта."""

    def test_pages_skip_app_tests_and_run_site(self):
        for shell in SHELLS:
            for files in (["site/pages/oferta.md"], ["site/pages/a-b.md", "docs/STATUS.md"]):
                self.assertEqual(decide(files, shell=shell), "false", files)
                self.assertEqual(decide(files, shell=shell, key="pages"), "true", files)
            self.assertEqual(decide(["docs/STATUS.md"], shell=shell, key="pages", absent=True), "")

    def test_other_files_run_everything(self):
        for f in ("site/lib/layout.mjs", "site/pages/a.html", "site/pages/A.md", "site/pages/x/a.md", "app/echo_api/main.py", "docs/ADMIN.md"):
            self.assertEqual(decide(["site/pages/oferta.md", f]), "true", f)
            self.assertEqual(decide(["site/pages/oferta.md", f], key="pages"), "true", f)
        # не main и не PR: полная проверка, задание страниц не требуется
        self.assertEqual(decide(["site/pages/oferta.md"], base="claude/other"), "true")
        self.assertEqual(decide(["site/pages/oferta.md"], event="push"), "true")

    def test_backend_requires_site_pages(self):
        jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
        self.assertIn("site-pages", jobs["backend"]["needs"])
        self.assertIn("needs.changes.outputs.pages == 'true'", jobs["site-pages"]["if"])
        runs = "\n".join(s.get("run", "") for s in jobs["site-pages"]["steps"])
        self.assertIn("npm test", runs)
        self.assertIn("npm run build", runs)
        step = next(s for s in jobs["backend"]["steps"] if s.get("id") == "parts")
        for has, pages, ok in (("true", "success", True), ("true", "failure", False), ("true", "skipped", False),
                               ("true", "cancelled", False), ("", "skipped", True)):
            with tempfile.NamedTemporaryFile() as out:
                env = dict(os.environ, CHANGES="success", CODE="false", PARTS="skipped", CHECK="skipped", TYPES="skipped", HAS_PAGES=has, PAGES=pages,
                           GITHUB_OUTPUT=out.name)
                rc = subprocess.run(SHELLS[0] + [step["run"]], env=env, capture_output=True).returncode
                self.assertEqual(rc == 0, ok, (has, pages))

    def test_public_content_check_always_runs(self):
        """Тесты скриптов при быстром пути пропускаются, сама проверка на содержимое внешних клиентов нет."""
        job = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]["public-content"]
        self.assertEqual(job["if"].replace(" ", ""), "${{!cancelled()}}")
        check = [s for s in job["steps"] if "check_public_content.py" in s.get("run", "")]
        self.assertEqual(len(check), 1)
        self.assertNotIn("if", check[0])


class BootstrapDecideTests(unittest.TestCase):
    """Тот же класс ошибок в bootstrap-check.yml (задание changes, выход ops)."""

    def ops(self, files, **kw):
        return decide(files, wf=BOOTSTRAP, key="ops", **kw)

    def test_ops_and_base(self):
        self.assertEqual(self.ops(["docs/STATUS.md"]), "false")
        self.assertEqual(self.ops(["ops/x.sh"]), "true")
        # серверный тест доставки (ops/test-echo-ctl-content-ext.sh) запускает и эти файлы (Issue 1459)
        self.assertEqual(self.ops(["scripts/content_ext_pack.py"]), "true")
        self.assertEqual(self.ops(["scripts/check_public_content.py"]), "true")   # его читает content_ext_pack.py
        self.assertEqual(self.ops(["scripts/content-repo/ext-remote.sh"]), "true")
        self.assertEqual(self.ops(["scripts/content-repo/author.yml"]), "false")
        self.assertEqual(self.ops(["docs/STATUS.md"], base="claude/other"), "true")
        self.assertEqual(self.ops(["docs/STATUS.md"], event="workflow_dispatch"), "true")

    def test_long_list_with_pipefail(self):
        files = ["ops/m%05d.sh" % i for i in range(20000)]
        for shell in SHELLS:
            self.assertEqual(self.ops(files, shell=shell), "true", shell)


class BootstrapGateTests(unittest.TestCase):
    """Обязательная проверка bootstrap сводит параллельные части: ни одна не выпадает и не засчитывается без success."""

    def setUp(self):
        self.jobs = yaml.safe_load(BOOTSTRAP.read_text(encoding="utf-8"))["jobs"]

    def test_gate_covers_every_part(self):
        gate, parts = self.jobs["bootstrap"], sorted(set(self.jobs) - {"changes", "bootstrap"})
        self.assertEqual(sorted(gate["needs"]), sorted(["changes"] + parts))
        self.assertNotIn("name", gate)
        # условие у шага молча убрало бы проверку: разрешено одно, у подписи обновлений
        ifs = [(st["if"], "ops/test-sysupdate-oidc.sh" in st["run"]) for job in self.jobs if job != "changes"
               for st in self.jobs[job]["steps"] if "if" in st]
        self.assertEqual(ifs, [("${{ matrix.part == 1 }}", True)])
        # без этого права test-sysupdate-oidc.sh выходит с кодом 0 и только предупреждением
        self.assertEqual(self.jobs["ops-sysupdate"]["permissions"]["id-token"], "write")
        for job in parts + ["bootstrap"]:
            # пропуск засчитывается обязательной проверкой: условие у частей и у итога одно и то же
            self.assertEqual(self.jobs[job]["if"].replace(" ", ""),
                             "${{!cancelled()&&(needs.changes.result!='success'||needs.changes.outputs.ops=='true')}}", job)
            self.assertNotIn("continue-on-error", self.jobs[job])
            for step in self.jobs[job]["steps"]:
                self.assertNotIn("continue-on-error", step)
        step = gate["steps"][0]
        self.assertEqual(sorted(step["env"].values()), sorted("${{ needs.%s.result }}" % p for p in parts))
        names = sorted(step["env"])
        cases = [dict.fromkeys(names, "success")]
        cases += [dict(cases[0], **{n: bad}) for n in names for bad in ("failure", "cancelled", "skipped", "")]
        for env in cases:
            rc = subprocess.run(SHELLS[0] + [step["run"]], env=dict(os.environ, **env), capture_output=True).returncode
            self.assertEqual(rc == 0, env == cases[0], env)

    def test_all_ops_tests_run(self):
        """Каждый ops/test-* назван в проверке, песочница обновлений идет всеми своими частями."""
        runs = "\n".join(s.get("run", "") for j in self.jobs.values() for s in j["steps"])
        for f in sorted((ROOT / "ops").glob("test[-_]*")):
            tail = r" \$\{\{ matrix\.part \}\}" if f.name == "test-echo-sysupdate.sh" else ""
            self.assertRegex(runs, r"(?m)^ *(sudo |[A-Z]+=\S+ |/usr/bin/python3 )*ops/%s%s$" % (re.escape(f.name), tail))
        for line in ("caddy validate --config /etc/caddy/Caddyfile", 'docker run -d --name "$name" --privileged',
                     "bash /work/ops/bootstrap.sh", "shellcheck -S warning ops/echo-sysupdate ", "shellcheck -S warning ops/echo-backup "):
            self.assertIn(line, runs)
        job = self.jobs["ops-sysupdate"]
        self.assertFalse(job["strategy"]["fail-fast"])
        self.assertEqual(job["strategy"]["matrix"], {"part": [1, 2]})

    def test_sandbox_parts_split_every_scenario(self):
        """Сценарии песочницы: 1 и 2 в обеих частях, остальные ровно в одной."""
        text = (ROOT / "ops" / "test-echo-sysupdate.sh").read_text(encoding="utf-8")
        for line in ("part=${1:-all}\n", 'unshare -m "$0" inner "$part"\n', 'echo "echo-sysupdate: ПРОВАЛОВ: $fails"; exit 1; }\n'):
            self.assertEqual(text.count(line), 1, line)
        a, b = "\nif [[ $part != 2 ]]; then\n", "\nif [[ $part != 1 ]]; then\n"
        self.assertEqual((text.count(a), text.count(b)), (1, 1))
        common, rest = text.split(a)
        first, second = rest.split("\nfi\n" + b)
        second, tail = second.split("\nfi\n\n(( fails == 0 ))")
        num = lambda t: sorted(int(n) for n in re.findall(r'(?m)^echo "== (\d+)', t))
        self.assertEqual([num(t) for t in (common, first, second, tail)],
                         [[1, 2], list(range(3, 23)), [23, 24, 25, 26], []])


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


class PrepareTests(unittest.TestCase):
    """Подготовка части backend идет тремя делами разом: сбой любого должен ронять шаг, а не потеряться в фоне."""

    def run_step(self, **codes):
        steps = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]["backend-part"]["steps"]
        step = next(s for s in steps if s.get("name") == "База, age и пакеты разом")
        self.assertNotIn("continue-on-error", step)
        with tempfile.TemporaryDirectory() as d:
            for tool in ("docker", "sudo", "python", "psql", "sleep"):
                fake = Path(d) / tool
                fake.write_text("#!/bin/sh\n%s\nexit %d\n" % (
                    "echo %s" % codes.get("show", "off") if tool == "psql" else ":", codes.get(tool, 0)), encoding="utf-8")
                fake.chmod(0o755)
            env = dict(os.environ, **step["env"], PATH="%s:%s" % (d, os.environ["PATH"]), RUNNER_TEMP=d)
            return subprocess.run(SHELLS[0] + [step["run"]], env=env, capture_output=True, text=True, timeout=60)

    def test_long_files_first_in_ci(self):
        steps = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]["backend-part"]["steps"]
        run = next(s["run"] for s in steps if "ECHO_TEST_SHARD" in s.get("env", {}))
        self.assertIn(" --no-loadscope-reorder ", run)  # иначе xdist переставит файлы по числу тестов

    def test_any_failure_fails_the_step(self):
        ok = self.run_step()
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        for codes, name in (({"docker": 1}, "base"), ({"psql": 1}, "base"), ({"show": "on"}, "base"),
                            ({"sudo": 1}, "age_tool"), ({"python": 1}, "packages")):
            with self.subTest(codes=codes):
                bad = self.run_step(**codes)
                self.assertNotEqual(bad.returncode, 0)
                self.assertIn("::error::подготовка, %s" % name, bad.stdout)
                self.assertEqual(bad.stdout.count("::error::"), 1, bad.stdout)


class BackendGateTests(unittest.TestCase):
    def test_workflow_check_required(self):
        jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
        gate = jobs["backend"]
        self.assertIn("backend-check", gate["needs"])
        self.assertEqual(jobs["backend-check"]["if"], jobs["backend-part"]["if"])
        self.assertEqual(jobs["backend-check"]["needs"], "changes")
        step = next(s for s in gate["steps"] if s.get("id") == "parts")
        self.assertEqual(step["env"]["CHECK"], "${{ needs.backend-check.result }}")
        self.assertIn("backend-types", gate["needs"])
        # защита от послаблений mypy держится на этом наборе тестов
        self.assertIn("test_mypy_baseline", " ".join(st.get("run", "") for st in jobs["backend-check"]["steps"]))
        types = jobs["backend-types"]
        # только PR: на main тип не должен красить backend и держать выкат
        self.assertEqual(types["if"], jobs["backend-part"]["if"].replace(
            "!cancelled() && ", "!cancelled() && github.event_name == 'pull_request' && "))
        self.assertEqual(types["needs"], "changes")
        self.assertEqual(step["env"]["TYPES"], "${{ needs.backend-types.result }}")
        self.assertEqual(step["env"]["EVENT"], "${{ github.event_name }}")
        # база сравнения это первый родитель коммита слияния, он должен быть выгружен
        self.assertEqual(types["steps"][0]["with"]["fetch-depth"], 2)
        runs = [st.get("run", "") for st in types["steps"]]
        self.assertEqual([r for r in runs if "mypy" in r.replace("requirements-types", "")],
                         ["python -I scripts/mypy_baseline.py HEAD^1"])
        # без requirements.lock mypy не видит библиотек и сравнивает не то
        self.assertIn("python -m pip install --require-hashes -r app/requirements.lock -r app/requirements-types.lock", runs)
        self.assertFalse([st for st in types["steps"] if "if" in st])
        for job in (types, gate):
            self.assertFalse(job.get("continue-on-error") or any(st.get("continue-on-error") for st in job["steps"]))
        for event, changes, code, parts, check, typed, ok, run in (
            ("pull_request", "success", "true", "success", "success", "success", True, "true"),
            ("pull_request", "failure", "", "success", "success", "success", True, "true"),
            ("pull_request", "success", "false", "skipped", "skipped", "skipped", True, "false"),
            ("push", "success", "true", "success", "success", "skipped", True, "true"),
            ("push", "success", "false", "skipped", "skipped", "skipped", True, "false"),
            ("pull_request", "success", "true", "success", "failure", "success", False, ""),
            ("pull_request", "success", "true", "success", "skipped", "success", False, ""),
            ("pull_request", "failure", "false", "skipped", "skipped", "skipped", False, ""),
            ("pull_request", "success", "false", "skipped", "failure", "skipped", False, ""),
            ("pull_request", "success", "true", "failure", "success", "success", False, ""),
            ("pull_request", "success", "true", "success", "success", "failure", False, ""),
            ("pull_request", "success", "true", "success", "success", "cancelled", False, ""),
            ("pull_request", "success", "true", "success", "success", "skipped", False, ""),
            ("pull_request", "success", "false", "skipped", "skipped", "failure", False, ""),
            ("push", "success", "true", "success", "success", "failure", False, ""),
            ("push", "success", "true", "success", "success", "cancelled", False, ""),
        ):
            with self.subTest(event=event, changes=changes, code=code, parts=parts, check=check, types=typed), \
                    tempfile.TemporaryDirectory() as d:
                out = Path(d) / "out"
                out.touch()
                env = dict(os.environ, EVENT=event, CHANGES=changes, CODE=code, PARTS=parts, CHECK=check, TYPES=typed,
                           GITHUB_OUTPUT=str(out))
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
