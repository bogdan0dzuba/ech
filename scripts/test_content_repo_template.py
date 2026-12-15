"""Шаблон CI закрытого репозитория содержимого (решение 83): ключевые свойства, без которых граница ломается."""
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import check_articles as ca

TEMPLATE = Path(__file__).resolve().parent / "content-repo" / "content-ci.yml"


class Template(unittest.TestCase):
    def setUp(self):
        self.text = TEMPLATE.read_text(encoding="utf-8")
        self.code = "\n".join(l for l in self.text.splitlines() if not l.lstrip().startswith("#"))

    def test_rules_from_ech_main_by_pinned_sha(self):
        self.assertIn("repository: bogdan0dzuba/ech", self.code)
        self.assertIn("ref: ${{ steps.pin.outputs.sha }}", self.code)
        self.assertIn("^[0-9a-f]{40}$", self.code)
        self.assertIn("merge-base --is-ancestor HEAD origin/main", self.code)

    def test_runs_this_checker_with_its_flags(self):
        m = re.search(r"python -I ech/scripts/check_articles\.py (.+)", self.code)
        self.assertIsNotNone(m)
        flags = set(re.findall(r"--[a-z]+", m.group(1)))
        self.assertEqual(flags, {"--repo", "--config", "--base"})
        for flag in flags:  # флаги действительно есть у скрипта
            self.assertIn(f'"{flag}"', Path(ca.__file__).read_text(encoding="utf-8"))

    def test_no_secrets_no_write_no_artifacts(self):
        self.assertNotIn("secrets.", self.code)
        self.assertIn("permissions:\n  contents: read", self.code)
        self.assertNotIn("upload-artifact", self.code)
        self.assertEqual(self.code.count("persist-credentials: false"), 2)
        self.assertNotIn("pull_request_target", self.code)


GENERATE = Path(__file__).resolve().parent / "content-repo" / "content-generate.yml"


class GenerateTemplate(unittest.TestCase):
    """Шаблон генерации (Issue #320): ключ модели и право записи в разных работах, генератор из ech по SHA."""

    def setUp(self):
        text = GENERATE.read_text(encoding="utf-8")
        self.code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        self.gen, self.pr = self.code.split("\n  pull-request:\n")

    def test_only_manual_trigger(self):
        on = self.code.split("\non:\n")[1].split("\npermissions:")[0]
        self.assertIn("workflow_dispatch:", on)
        for ev in ("push", "pull_request", "schedule", "workflow_run", "pull_request_target"):
            self.assertNotRegex(on, rf"(?m)^  {ev}:")

    def test_key_only_in_readonly_job(self):
        self.assertIn("permissions: {}", self.code)
        self.assertEqual(self.code.count("secrets."), 1)
        self.assertIn("AI_KEY: ${{ secrets.router_ai_ru }}", self.gen)
        self.assertIn("permissions:\n      contents: read\n", self.gen)
        self.assertNotIn("secrets.", self.pr)
        self.assertNotIn("write", self.gen)
        self.assertEqual(self.gen.count("persist-credentials: false"), 2)

    def test_generator_from_ech_main_by_pinned_sha(self):
        self.assertIn("repository: bogdan0dzuba/ech", self.gen)
        self.assertIn("ref: ${{ steps.pin.outputs.sha }}", self.gen)
        self.assertIn("merge-base --is-ancestor HEAD origin/main", self.gen)
        m = re.search(r"python -E -s ech/scripts/generate_articles\.py (.+)", self.gen)
        self.assertIsNotNone(m)
        self.assertNotRegex(self.gen, r"python -I \S*generate_articles")  # -I убирает каталог скрипта: import check_articles падает
        import generate_articles as ga
        src = Path(ga.__file__).read_text(encoding="utf-8")
        for flag in set(re.findall(r"--[a-z-]+", m.group(1) + " --config --out")):
            self.assertIn(f'"{flag}"', src)

    def test_inputs_only_through_env(self):
        for line in self.code.splitlines():
            if "${{ inputs." in line:
                self.assertRegex(line.strip(), r"^([A-Z_]+: |content/|group: |if: )", line)
        self.assertIn("^[a-z0-9][a-z0-9-]{0,62}$", self.gen)
        self.assertIn("^[1-3]$", self.gen)

    def test_pr_job_accepts_only_new_article_paths(self):
        self.assertIn("^content/${CLIENT}/[0-9]{4}-[0-9]{2}/", self.pr)
        self.assertIn('[ ! -e "$f" ]', self.pr)
        self.assertIn('[ ! -L "$src" ]', self.pr)
        self.assertIn("-f base=main", self.pr)
        self.assertIn("actions/workflows/content-ci.yml/dispatches", self.pr)

    def test_rerun_guard_before_model(self):
        """Д4: незакрытая ветка прошлой генерации клиента останавливает запуск до ключа модели."""
        guard = self.gen.index("matching-refs/heads/gen/${CLIENT}")
        self.assertLess(guard, self.gen.index("generate_articles.py"))
        self.assertIn('startswith("refs/heads/gen/" + $ENV.CLIENT + "/")', self.gen)
        self.assertIn('[ "$n" = 0 ] || {', self.gen)
        self.assertIn('branch="gen/${CLIENT}/${GITHUB_RUN_ID}"', self.pr)  # тот же префикс, что ищет проверка

    def test_attempts_journal_survives_timeout(self):
        """З2: журнал попыток выгружается всегда, генератор укладывается в срок работы с запасом."""
        import generate_articles as ga
        m = re.search(r"timeout-minutes: (\d+)", self.gen)
        self.assertLess(ga.DEADLINE + 2 * 60, int(m.group(1)) * 60)
        self.assertLessEqual(int(m.group(1)), 30)  # зависший запуск не держит раннер и очередь клиента дольше
        up = self.gen[self.gen.index("actions/upload-artifact"):]
        self.assertIn("if: ${{ always() }}", up.split("\n      - ")[0])

    def test_content_ci_can_be_dispatched(self):
        ci = TEMPLATE.read_text(encoding="utf-8")
        self.assertIn("  workflow_dispatch:", ci)
        self.assertIn("github.base_ref || 'main'", ci)


ECH_GENERATE = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "content-generate.yml"
ECH_CONTENT_CI = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "content-ci.yml"
REPO = Path(__file__).resolve().parent.parent


def steps_of(job_text: str) -> dict:
    """Шаги работы: имя (или uses:) -> текст шага."""
    out = {}
    for chunk in re.split(r"\n      - ", job_text)[1:]:
        m = re.search(r"(?m)^(?:name|uses): (.+)$", chunk)
        out[m.group(1).strip()] = chunk
    return out


def run_block(step: str) -> str:
    if "run: |\n" not in step:  # однострочный run:
        return re.search(r"(?m)^\s+run: (.+)$", step).group(1)
    return step.split("run: |\n", 1)[1]


class EchGenerate(unittest.TestCase):
    """Боевая генерация публичного клиента в самом ech (Issue #515): тот же сценарий, что шаблон, различия явные."""

    # Шаги, которых нет у шаблона для ech-content (и наоборот): список закрытый, новое различие это правка теста.
    ECH_ONLY = {"Запуск только с main", "Только публичный клиент (отказ до секрета и до модели)",
                "Каталог клиента (бриф, план, цены, статьи) и общие правила"}
    TEMPLATE_ONLY = {"SHA правил из ech.sha", "Правила только из main ech (коммит из форка или чужой ветки не принимается)"}
    GATE = "Только публичный клиент (отказ до секрета и до модели)"

    def setUp(self):
        text = ECH_GENERATE.read_text(encoding="utf-8")
        self.code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        self.gen, self.pr = self.code.split("\n  pull-request:\n")
        ttext = GENERATE.read_text(encoding="utf-8")
        tcode = "\n".join(l for l in ttext.splitlines() if not l.lstrip().startswith("#"))
        self.tgen, self.tpr = tcode.split("\n  pull-request:\n")
        self.gsteps, self.tsteps = steps_of(self.gen), steps_of(self.tgen)
        self.psteps, self.tpsteps = steps_of(self.pr), steps_of(self.tpr)

    def test_only_manual_trigger_same_inputs(self):
        on = self.code.split("\non:\n")[1].split("\npermissions:")[0]
        self.assertIn("workflow_dispatch:", on)
        for ev in ("push", "pull_request", "schedule", "workflow_run", "pull_request_target"):
            self.assertNotRegex(on, rf"(?m)^  {ev}:")
        tpl = GENERATE.read_text(encoding="utf-8").split("\non:\n")[1].split("\npermissions:")[0]
        self.assertEqual(re.findall(r"(?m)^      (\w+):", on), re.findall(r"(?m)^      (\w+):", tpl))  # client, max_articles, model

    def test_steps_differ_from_template_only_by_listed_ones(self):
        common_uses = {"actions/checkout@v4"}
        self.assertEqual(set(self.gsteps) - set(self.tsteps) - common_uses, self.ECH_ONLY)
        self.assertEqual(set(self.tsteps) - set(self.gsteps) - common_uses, self.TEMPLATE_ONLY)
        self.assertEqual(set(self.psteps), set(self.tpsteps))

    def test_common_steps_identical(self):
        """Ввод, защита от повторного запуска и вывод генератора те же слово в слово (кроме путей ech/ шаблона)."""
        for name in ("Проверить ввод", "Нет незакрытого PR генерации этого клиента"):
            self.assertEqual(run_block(self.gsteps[name]), run_block(self.tsteps[name]), name)
        self.assertEqual(run_block(self.gsteps["Установить зависимость"]).replace("-r scripts/", "-r ech/scripts/"),
                         run_block(self.tsteps["Установить зависимость"]))
        norm = lambda s: s.replace("ech/scripts/", "scripts/").replace("ech/content/", "content/").replace(" --config content/quality.toml", "")
        self.assertEqual(norm(run_block(self.gsteps["Генерация"])).replace("  # не -I", "# не -I"),
                         norm(run_block(self.tsteps["Генерация"])).replace("  # не -I", "# не -I"))
        self.assertEqual(self.gsteps["Генерация"].split("run: |")[0], self.tsteps["Генерация"].split("run: |")[0])  # env с ключом
        for k in ("timeout-minutes", "permissions:\n      contents: read", "if: ${{ always() }}", "retention-days: 7"):
            self.assertEqual(self.gen.count(k), self.tgen.count(k), k)
        self.assertEqual(self.pr.split("steps:")[0], self.tpr.split("steps:")[0])  # права и условие работы PR
        self.assertIn("group: content-generate", self.code)

    def test_pr_step_differs_only_by_listed_lines(self):
        drop = lambda s: "\n".join(l for l in s.splitlines() if not re.search(r'extra=|"\$extra"|Refs #|Refs ech#', l))
        self.assertEqual(drop(run_block(self.psteps["Ветка и PR"])), drop(run_block(self.tpsteps["Ветка и PR"])))

    def test_key_only_in_generate_step_after_both_refusals(self):
        self.assertIn("permissions: {}", self.code)
        self.assertEqual(self.code.count("secrets."), 1)
        self.assertEqual(self.gen.count("secrets."), 1)
        self.assertNotIn("secrets.", self.pr)
        self.assertIn("AI_KEY: ${{ secrets.router_ai_ru }}", self.gsteps["Генерация"])
        self.assertNotIn("write", self.gen)
        order = list(self.gsteps)
        key = order.index("Генерация")
        for before in ("Запуск только с main", "Проверить ввод", self.GATE, "Нет незакрытого PR генерации этого клиента"):
            self.assertLess(order.index(before), key, before)
        self.assertLess(order.index("Запуск только с main"), order.index(self.GATE))
        self.assertIn("refs/heads/main", self.gsteps["Запуск только с main"])

    def test_inputs_only_through_env(self):
        for line in self.code.splitlines():
            if "${{ inputs." in line:
                self.assertRegex(line.strip(), r"^[A-Z_]+: ", line)  # ни в with:, ни в run:

    def test_public_client_gate_runs(self):
        """Отказ реально срабатывает: публичный клиент проходит, внешний и выдуманный нет (то, что стоит в шаге)."""
        script = run_block(self.gsteps[self.GATE])
        for client, ok in (("echo-ai", True), ("acme-corp", False), ("lida", False), ("echo-ai2", False), ("", False)):
            r = subprocess.run(["bash", "-c", script], cwd=REPO, env={**os.environ, "CLIENT": client}, capture_output=True, text=True)
            self.assertEqual(r.returncode == 0, ok, (client, r.stdout, r.stderr))

    def test_generator_runs_with_the_flags_of_the_workflow(self):
        """-I убрал бы каталог скрипта из sys.path (import check_articles): запуск тем же способом доходит до разбора флагов."""
        m = re.search(r"python -E -s scripts/generate_articles\.py (.+)", self.gen)
        self.assertIsNotNone(m)
        self.assertNotRegex(self.gen, r"python -I \S*generate_articles")
        r = subprocess.run([sys.executable, "-E", "-s", "scripts/generate_articles.py", "--help"], cwd=REPO, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        for flag in set(re.findall(r"--[a-z-]+", m.group(1))):
            self.assertIn(flag, r.stdout, flag)

    def test_pr_job_only_touches_client_dir(self):
        self.assertIn("-f base=main", self.pr)
        self.assertIn("^content/${CLIENT}/[0-9]{4}-[0-9]{2}/", self.pr)
        self.assertIn('git diff --cached --name-only | grep -v -c "^content/${CLIENT}/"', self.pr)
        self.assertIn("actions/workflows/content-ci.yml/dispatches", self.pr)
        self.assertIn('branch="gen/${CLIENT}/${GITHUB_RUN_ID}"', self.pr)
        self.assertRegex(self.code, r"(?m)^    needs: generate$")

    def test_pr_step_behaviour(self):
        """Шаг «Ветка и PR» во временном репозитории с подставными remote и gh: свой путь проходит, чужой нет."""
        script = run_block(self.psteps["Ветка и PR"])

        def run(paths, client="echo-ai"):
            with tempfile.TemporaryDirectory() as d:
                d = Path(d)
                remote, work, bin_ = d / "remote.git", d / "work", d / "bin"
                work.mkdir()
                bin_.mkdir()
                git = lambda *a, cwd=work: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True)
                git("init", "-q", "--bare", str(remote), cwd=d)
                git("init", "-q", "-b", "main")
                (work / "README.md").write_text("x\n")
                git("add", "-A")
                git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")
                git("remote", "add", "origin", str(remote))
                (work / "gen-out").mkdir()
                (work / "gen-out" / "report.md").write_text("отчет\n")
                for p in paths:
                    f = work / "gen-out" / "files" / p
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_text("# Статья\n")
                (work / "gen-out" / "files.txt").write_text("".join(p + "\n" for p in paths))
                gh = bin_ / "gh"
                gh.write_text(f'#!/bin/sh\necho "$@" >> {d}/gh.log\necho https://example.invalid/pr/1\n')
                gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
                env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "CLIENT": client, "GITHUB_RUN_ID": "77",
                       "GITHUB_REPOSITORY": "o/r", "GITHUB_STEP_SUMMARY": str(d / "summary"), "GH_TOKEN": "x"}
                r = subprocess.run(["bash", "-c", script], cwd=work, env=env, capture_output=True, text=True)
                log = (d / "gh.log").read_text() if (d / "gh.log").exists() else ""
                pushed = subprocess.run(["git", "branch", "--list"], cwd=remote, capture_output=True, text=True).stdout
                changed = subprocess.run(["git", "diff", "--name-only", "main", "HEAD"], cwd=work, capture_output=True, text=True).stdout.split()
                return r, log, pushed, changed

        ok = "content/echo-ai/2026-12/01-tema.md"
        r, log, pushed, changed = run([ok])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(changed, [ok])
        self.assertIn("gen/echo-ai/77", pushed)
        self.assertIn("pulls", log)
        self.assertIn("content-ci.yml/dispatches -f ref=gen/echo-ai/77", log)
        for bad in ("content/acme/2026-12/01-tema.md", "scripts/x.md", ".github/workflows/x.md", "content/echo-ai/plan.tsv",
                    "content/echo-ai/2026-12/../../x.md", "content/echo-ai/2026-12/01-tema.md.bak"):
            r, log, pushed, _ = run([ok, bad])
            self.assertNotEqual(r.returncode, 0, bad)
            self.assertEqual((log, pushed.strip()), ("", ""), bad)  # ни PR, ни ветки
        r, *_ = run([ok], client="Bad Client")
        self.assertNotEqual(r.returncode, 0)

    def test_content_ci_dispatchable_in_ech(self):
        ci = ECH_CONTENT_CI.read_text(encoding="utf-8")
        self.assertIn("  workflow_dispatch:", ci)
        self.assertIn("github.base_ref || 'main'", ci)
        self.assertIn("  pull_request:", ci)  # обычные PR проверяются по-прежнему
        self.assertNotIn("secrets.", ci)


if __name__ == "__main__":
    unittest.main()
