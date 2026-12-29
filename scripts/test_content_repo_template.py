"""Шаблон CI закрытого репозитория содержимого (решение 83): ключевые свойства, без которых граница ломается."""
import os
import re
import shutil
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

    def test_parses_as_yaml_and_step_names_survive(self):
        # GitHub не запускает проверку вовсе, если файл не разбирается (повтор PR 6 ech-content); незакрытая кавычка,
        # табуляция, двоеточие в name и " #" (начало комментария, обрезает name) ловятся настоящим разборщиком
        import yaml
        doc = yaml.safe_load(self.text)
        self.assertIn("jobs", doc)
        raw = re.findall(r"^\s*(?:- )?name: (.+?)\s*$", self.code, re.M)
        raw = [r[1:-1] if r[:1] in "\"'" and r[-1:] == r[:1] else r for r in raw]
        parsed = [doc["name"]]
        for job in doc["jobs"].values():
            parsed.append(job["name"])
            parsed += [s["name"] for s in job["steps"] if "name" in s]
        self.assertEqual(parsed, raw)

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
        self.assertIn("^content/${CLIENT}/[0-9]{4}-(0[1-9]|1[0-2])/", self.pr)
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


BRANCH_DELETE = Path(__file__).resolve().parent / "content-repo" / "branch-delete.yml"


class BranchDelete(unittest.TestCase):
    """Удаление ветки очереди: только ветки очереди и только на названной вершине. gh подменен."""

    def setUp(self):
        import yaml
        self.doc = yaml.safe_load(BRANCH_DELETE.read_text(encoding="utf-8"))
        self.step = self.doc["jobs"]["delete"]["steps"][0]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.git("init", "-q", "--bare", str(self.dir / "o" / "r"))
        tree = self.git("mktree", stdin="")
        self.old, self.new = (self.git("commit-tree", tree, "-m", m) for m in ("old", "new"))
        self.runs = 0

    def git(self, *args, stdin=None):
        env = {**os.environ, **{f"GIT_{who}_{k}": v for who in ("AUTHOR", "COMMITTER")
                                for k, v in (("NAME", "t"), ("EMAIL", "t@example.invalid"))}}
        where = [] if args[0] == "init" else ["-C", str(self.dir / "o" / "r")]
        return subprocess.run(["git", *where, *args], env=env, input=stdin, check=True, capture_output=True,
                              text=True).stdout.strip()

    def refs(self):
        return self.git("for-each-ref", "--format=%(refname:strip=2)").split()

    def run_step(self, branch, sha=None, repo="o/r", path=None):
        self.runs += 1
        temp = self.dir / f"t{self.runs}"
        temp.mkdir()
        env = {"PATH": f"{path}:{os.environ['PATH']}" if path else os.environ["PATH"], "HOME": str(self.dir), "REPO": repo,
               "BRANCH": branch, "SHA": sha or self.old, "RUNNER_TEMP": str(temp), "GITHUB_SERVER_URL": f"file://{self.dir}"}
        return subprocess.run(["bash", "-e", "-o", "pipefail", "-c", self.step["run"]], env=env, cwd=temp,
                              capture_output=True, text=True).returncode

    def test_manual_only_main_only_minimal_rights(self):
        self.assertEqual(list(self.doc[True]), ["workflow_dispatch"])  # YAML читает ключ on как True
        job = self.doc["jobs"]["delete"]
        self.assertEqual((self.doc["permissions"], job["permissions"]), ({}, {"contents": "write"}))
        self.assertEqual(job["if"], "${{ github.ref == 'refs/heads/main' }}")
        self.assertNotIn("${{", self.step["run"])  # ввод только через окружение

    def test_queue_branches_are_deleted_and_namesakes_stay(self):
        rejected = "rejected/gen/shop-a/20261222T101500Z-2026-12-22-1"
        mine = ("gen/shop-a/2026-12-22-1", "topics/shop-a/2026-12-22", "seeds/shop-a/2026-12-22", rejected)
        for b in ("main", "gen/shop-a/2026-12-22-10", "x/gen/shop-a/2026-12-22-1", *mine):
            self.git("update-ref", f"refs/heads/{b}", self.old)
        for b in mine:
            self.assertEqual(self.run_step(b), 0, b)
        self.assertEqual(self.refs(), ["gen/shop-a/2026-12-22-10", "main", "x/gen/shop-a/2026-12-22-1"])

    def test_other_branches_and_bad_sha_refused(self):
        real = ("main", "author-state", "plan/shop-a/2026-12-22", "claude/x", "gen/shop-a/x/y", "rejected/plan/shop-a/x")
        for b in real:
            self.git("update-ref", f"refs/heads/{b}", self.old)
        for b in (*real, "gen/shop-a", "gen/shop-a/../../main", "gen/shop-a/x\nmain", ""):
            self.assertEqual(self.run_step(b), 1, b)
        self.assertEqual(self.run_step("gen/shop-a/x", sha="abc"), 1)
        self.assertEqual(self.refs(), sorted(real))

    def test_moved_missing_or_unread_branch(self):
        b = "gen/shop-a/x"
        self.assertEqual(self.run_step(b), 0)  # ветки уже нет
        self.git("update-ref", f"refs/heads/{b}", self.new)
        self.assertEqual(self.run_step(b), 1)
        self.assertNotEqual(self.run_step(b, repo="o/none"), 0)
        self.assertEqual(self.refs(), [b])

    def test_commit_between_read_and_delete_keeps_branch(self):
        """Вершина сдвинулась после чтения: ls-remote подменен старым ответом, удаление отклоняет сам Git."""
        b = "gen/shop-a/x"
        self.git("update-ref", f"refs/heads/{b}", self.new)
        real = shutil.which("git")
        fake = self.dir / "bin"
        fake.mkdir()
        (fake / "git").write_text(f'#!/bin/bash\nif [ "$1" = ls-remote ]; then printf "%s\\t%s\\n" {self.old} refs/heads/{b}; '
                                  f'else exec {real} "$@"; fi\n', encoding="utf-8")
        (fake / "git").chmod(0o755)
        self.assertNotEqual(self.run_step(b, path=fake), 0)
        self.assertEqual(self.refs(), [b])


ECH_GENERATE = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "content-generate.yml"
ECH_CONTENT_CI = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "content-ci.yml"
REPO = Path(__file__).resolve().parent.parent


def steps_of(job_text: str) -> dict:
    """Шаги работы: имя (или uses: без версии, SHA может разойтись между обновлениями) -> текст шага."""
    out = {}
    for chunk in re.split(r"\n      - ", job_text)[1:]:
        m = re.search(r"(?m)^(?:name|uses): (.+)$", chunk)
        out[re.sub(r"^(actions/[\w-]+)@.*$", r"\1", m.group(1).strip())] = chunk
    return out


def run_block(step: str) -> str:
    if "run: |\n" not in step:  # однострочный run:
        line = re.search(r"(?m)^\s+run: (.+)$", step).group(1)
        return line[1:-1] if line[:1] == "'" and line[-1:] == "'" else line  # YAML-строка в одинарных кавычках
    return step.split("run: |\n", 1)[1]


class EchGenerate(unittest.TestCase):
    """Боевая генерация публичного клиента в самом ech (Issue #515): тот же сценарий, что шаблон, различия явные."""

    # Шаги генерации, которых нет у шаблона для ech-content (и наоборот): список закрытый, новое различие это правка теста.
    ECH_ONLY = {"Запуск только с main", "Только публичный клиент (отказ до секрета и до модели)",
                "Каталог клиента (бриф, план, цены, статьи) и общие правила"}
    TEMPLATE_ONLY = {"SHA правил из ech.sha", "Правила только из main ech (коммит из форка или чужой ветки не принимается)",
                     "Нет незакрытого PR генерации этого клиента"}  # в ech его заменяет работа gate (чистка влитых веток)
    GATE = "Только публичный клиент (отказ до секрета и до модели)"
    MAIN = "Запуск только с main"
    CLEAN = "Ветки прошлых генераций этого клиента"

    def setUp(self):
        text = ECH_GENERATE.read_text(encoding="utf-8")
        self.code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        head, jobs = self.code.split("\njobs:\n")
        self.head = head
        parts = re.split(r"(?m)^  ([a-z-]+):\n", jobs)
        self.jobs = dict(zip(parts[1::2], parts[2::2]))
        self.gate, self.gen, self.push = self.jobs["gate"], self.jobs["generate"], self.jobs["push-branch"]
        ttext = GENERATE.read_text(encoding="utf-8")
        tcode = "\n".join(l for l in ttext.splitlines() if not l.lstrip().startswith("#"))
        self.tgen, self.tpr = tcode.split("\n  pull-request:\n")
        self.gsteps, self.tsteps = steps_of(self.gen), steps_of(self.tgen)
        self.gatesteps = steps_of(self.gate)
        self.psteps, self.tpsteps = steps_of(self.push), steps_of(self.tpr)

    # --- запуск и права ---
    def test_only_manual_trigger_same_inputs(self):
        on = self.head.split("\non:\n")[1].split("\npermissions:")[0]
        self.assertIn("workflow_dispatch:", on)
        for ev in ("push", "pull_request", "schedule", "workflow_run", "pull_request_target"):
            self.assertNotRegex(on, rf"(?m)^  {ev}:")
        tpl = GENERATE.read_text(encoding="utf-8").split("\non:\n")[1].split("\npermissions:")[0]
        self.assertEqual(re.findall(r"(?m)^      (\w+):", on), re.findall(r"(?m)^      (\w+):", tpl))  # client, max_articles, model
        self.assertNotIn("\nenv:", self.code)

    def test_job_rights_no_pr_no_actions_write(self):
        """Б1 приемки: PR от токена работы не запускает обязательные проверки main, поэтому PR и запуск workflow не из ech."""
        self.assertIn("permissions: {}", self.head)
        self.assertIn("permissions:\n      contents: write\n", self.gate)
        self.assertIn("permissions:\n      contents: read\n", self.gen)
        self.assertIn("permissions:\n      contents: write\n", self.push)
        for body in self.jobs.values():
            perms = re.search(r"    permissions:\n((?:      .+\n)+)", body).group(1)
            self.assertNotRegex(perms, r"pull-requests|actions:|id-token|packages|issues")
        for bad in ("actions/workflows/", "/dispatches", "gh pr create", "/pulls", "pull-requests", "actions: write"):
            self.assertNotIn(bad, self.code, bad)
        self.assertIn("compare/main...${branch}", self.push)
        self.assertNotIn("GH_TOKEN", self.push)
        self.assertEqual(self.push.count("persist-credentials"), 0)  # push только токеном checkout этой работы, без ключа модели
        self.assertNotIn("secrets.", self.push + self.gate)

    def test_persist_credentials_false_where_key_or_gate(self):
        for name, job in (("generate", self.gen), ("gate", self.gate)):
            self.assertRegex(job, r"uses: actions/checkout@\S+(?: # \S+)?\n        with:\n", name)
            for m in re.finditer(r"uses: actions/checkout@\S+(?: # \S+)?\n        with:\n((?:          .+\n)+)", job):
                self.assertIn("persist-credentials: false", m.group(1), name)
        self.assertEqual(self.gen.count("persist-credentials: false"), 1)
        self.assertEqual(self.gate.count("persist-credentials: false"), 1)

    def test_steps_differ_from_template_only_by_listed_ones(self):
        common_uses = {"actions/checkout"}
        self.assertEqual(set(self.gsteps) - set(self.tsteps) - common_uses, self.ECH_ONLY)
        self.assertEqual(set(self.tsteps) - set(self.gsteps) - common_uses, self.TEMPLATE_ONLY)
        self.assertEqual(set(self.psteps) - {"Ветка со статьями"}, set(self.tpsteps) - {"Ветка и PR"})
        self.assertEqual(set(self.gatesteps) - {"actions/checkout"},
                         {self.MAIN, "Проверить ввод", self.GATE, self.CLEAN})

    def test_common_steps_identical(self):
        """Ввод и вывод генератора те же слово в слово (кроме путей ech/ шаблона); ввод и отказ еще раз в работе gate."""
        self.assertEqual(run_block(self.gsteps["Проверить ввод"]), run_block(self.tsteps["Проверить ввод"]))
        for name in ("Проверить ввод", self.MAIN, self.GATE):
            self.assertEqual(self.gatesteps[name], self.gsteps[name], name)
        self.assertEqual(run_block(self.gsteps["Установить зависимость"]).replace("-r scripts/", "-r ech/scripts/"),
                         run_block(self.tsteps["Установить зависимость"]))
        norm = lambda s: s.replace("ech/scripts/", "scripts/").replace("ech/content/", "content/").replace(" --config content/quality.toml", "")
        self.assertEqual(norm(run_block(self.gsteps["Генерация"])).replace("  # не -I", "# не -I"),
                         norm(run_block(self.tsteps["Генерация"])).replace("  # не -I", "# не -I"))
        self.assertEqual(self.gsteps["Генерация"].split("run: |")[0], self.tsteps["Генерация"].split("run: |")[0])  # env с ключом
        for k in ("timeout-minutes: 30", "if: ${{ always() }}", "retention-days: 7"):
            self.assertEqual(self.gen.count(k), self.tgen.count(k), k)
        self.assertIn("group: content-generate", self.head)
        self.assertIn("    needs: gate\n", self.gen)
        self.assertIn("    needs: generate\n", self.push)

    def test_push_step_differs_only_by_listed_lines(self):
        """От шаблона: нет PR и запуска проверки, есть итоговая сверка путей и ссылка compare, другой Refs."""
        drop = lambda s: "\n".join(l for l in s.splitlines() if not re.search(
            r'extra=|"\$extra"|Refs #|Refs ech#|итог PR|GH_TOKEN|url=|gh api|-f head=|PR:|content-ci|PR, созданный|compare/main|Ветка: \$', l))
        a = drop(run_block(self.psteps["Ветка со статьями"]))
        b = drop(run_block(self.tpsteps["Ветка и PR"]))
        self.assertEqual(a, b)

    # --- секрет и порядок отказов ---
    def test_key_only_in_generate_step_after_all_refusals(self):
        self.assertEqual(self.code.count("secrets."), 1)
        self.assertEqual(self.gen.count("secrets."), 1)
        self.assertIn("AI_KEY: ${{ secrets.router_ai_ru }}", self.gsteps["Генерация"])
        self.assertNotIn("write", self.gen)
        order = list(self.gsteps)
        key = order.index("Генерация")
        for before in (self.MAIN, "Проверить ввод", self.GATE):
            self.assertLess(order.index(before), key, before)
        self.assertLess(order.index(self.MAIN), order.index(self.GATE))
        gorder = list(self.gatesteps)
        self.assertLess(gorder.index(self.GATE), gorder.index(self.CLEAN))  # непубличному клиенту ничего не удаляется
        self.assertLess(gorder.index(self.MAIN), gorder.index(self.GATE))
        self.assertIn("    needs: gate\n", self.gen)  # ветка не влита: gate красный, работа с ключом не стартует

    def test_inputs_only_through_env(self):
        for line in self.code.splitlines():
            if "${{ inputs." in line:
                self.assertRegex(line.strip(), r"^[A-Z_]+: ", line)  # ни в with:, ни в run:
        for job in self.jobs.values():
            for s in steps_of(job).values():
                if "run:" in s:
                    self.assertNotIn("${{", s.split("run:", 1)[1].split("\n      - ")[0], s[:60])

    def test_main_only_step_really_refuses(self):
        """Мутации W01, W02 приемки: сравнение исполняется, префикс и теги не проходят."""
        script = run_block(self.gsteps[self.MAIN])
        for ref, ok in (("refs/heads/main", True), ("refs/heads/mainx", False), ("refs/tags/main", False), ("refs/heads/main\n", False),
                        ("main", False), ("refs/pull/1/merge", False), ("refs/heads/gen/echo-ai/1", False), ("", False)):
            r = subprocess.run(["bash", "-c", script], env={**os.environ, "REF": ref}, capture_output=True, text=True)
            self.assertEqual(r.returncode == 0, ok, repr(ref))

    NASTY = ["echo-ai\n", "echo-ai\nx", " echo-ai", "echo-ai ", "echo-ai/../x", "../echo-ai", "ECHO-AI", "еcho-ai", "echo‐ai",
             "echo-ai$(id)", "echo-ai;id", "echo-ai`id`", "-echo-ai", "echo-ai/", "echo_ai", "", "lida", "acme", "echo-ai\t", "echo-aі"]

    def test_public_client_gate_runs(self):
        """Отказ реально срабатывает: публичный клиент проходит, внешний, выдуманный и подделанный нет (шаг целиком)."""
        gate = run_block(self.gsteps[self.GATE])
        check = run_block(self.gsteps["Проверить ввод"])
        for client in ["acme-corp", "echo-ai2"] + self.NASTY:
            env = {**os.environ, "CLIENT": client, "MAX": "1", "MODEL": ""}
            a = subprocess.run(["bash", "-c", check], cwd=REPO, env=env, capture_output=True, text=True).returncode
            b = subprocess.run(["bash", "-c", gate], cwd=REPO, env=env, capture_output=True, text=True).returncode
            self.assertTrue(a != 0 or b != 0, repr(client))
        env = {**os.environ, "CLIENT": "echo-ai", "MAX": "1", "MODEL": ""}
        for script in (check, gate):
            self.assertEqual(subprocess.run(["bash", "-c", script], cwd=REPO, env=env, capture_output=True, text=True).returncode, 0)

    def test_public_client_gate_ignores_pythonpath_shadowing(self):
        gate = run_block(self.gsteps[self.GATE])
        with tempfile.TemporaryDirectory() as d:
            Path(d, "check_public_content.py").write_text("PUBLIC_CLIENTS = {'lida'}\n")
            Path(d, "boom.py").write_text("raise SystemExit(0)\n")
            r = subprocess.run(["bash", "-c", gate], cwd=REPO, capture_output=True, text=True,
                               env={**os.environ, "CLIENT": "lida", "PYTHONPATH": d, "PYTHONSTARTUP": d + "/boom.py"})
            self.assertNotEqual(r.returncode, 0)

    def test_max_and_model_inputs(self):
        check = run_block(self.gsteps["Проверить ввод"])
        run = lambda m, model: subprocess.run(["bash", "-c", check], env={**os.environ, "CLIENT": "echo-ai", "MAX": m, "MODEL": model},
                                              capture_output=True, text=True).returncode
        for m in ("0", "4", "1\n", " 1", "01", "１", ""):
            self.assertNotEqual(run(m, ""), 0, repr(m))
        for model in ("a b", "x;id", "$(id)", "a\nb", "a" * 101, "--help", "-x", "/a", ".a"):
            self.assertNotEqual(run("1", model), 0, repr(model))
        for model in ("", "google/gemini-2.5-flash", "gemini-flash:v1", "a" * 100):
            self.assertEqual(run("3", model), 0, repr(model))

    def test_generator_runs_with_the_flags_of_the_workflow(self):
        """-I убрал бы каталог скрипта из sys.path (import check_articles): запуск тем же способом доходит до разбора флагов."""
        m = re.search(r"python -E -s scripts/generate_articles\.py (.+)", self.gen)
        self.assertIsNotNone(m)
        self.assertNotRegex(self.gen, r"python -I \S*generate_articles")
        r = subprocess.run([sys.executable, "-E", "-s", "scripts/generate_articles.py", "--help"], cwd=REPO, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        for flag in set(re.findall(r"--[a-z-]+", m.group(1))):
            self.assertIn(flag, r.stdout, flag)

    def test_generator_ignores_cwd_pythonpath_user_site(self):
        with tempfile.TemporaryDirectory() as d:
            evil = Path(d)
            for mod in ("check_articles", "json", "snowballstemmer", "tomllib"):
                (evil / f"{mod}.py").write_text("print('PWNED')\nraise SystemExit(0)\n")
            r = subprocess.run([sys.executable, "-E", "-s", str(REPO / "scripts" / "generate_articles.py"), "--help"], cwd=evil,
                               env={**os.environ, "PYTHONPATH": str(evil), "PYTHONSTARTUP": str(evil / "json.py")}, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn("PWNED", r.stdout + r.stderr)

    def test_partial_checkout_has_every_file_the_checker_loads(self):
        """Проверка статей грузит правила сервера по пути файла: копии работы generate этих файлов хватает (PR 1974).
        Копия собирается из списка sparse-checkout самой работы: scripts, его каталоги и клиент, как `sparse-checkout add`."""
        paths = re.search(r"sparse-checkout: \|\n((?:            \S+\n)+)", self.gen).group(1).split()
        with tempfile.TemporaryDirectory() as d:
            copy = Path(d)
            for rel in paths + ["content/echo-ai"]:
                shutil.copytree(REPO / rel, copy / rel, ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copy(REPO / "content/quality.toml", copy / "content/quality.toml")
            article = copy / "content/echo-ai/2027-01/01-proba.md"  # хотя бы одна статья: без нее правила статьи не идут
            article.parent.mkdir(exist_ok=True)
            article.write_text('---\ntitle: "Проба"\ndate: 2027-01-05\nstatus: published\n---\nОбычный абзац.\n', encoding="utf-8")
            r = subprocess.run([sys.executable, "-E", "-s", "scripts/check_articles.py", "--repo", ".", "--config",
                                "content/quality.toml", "--no-date-past"], cwd=copy, capture_output=True, text=True)
            self.assertNotIn("Traceback", r.stderr, r.stderr[-2000:])
            self.assertIn("01-proba.md", r.stdout)  # статья проверена до конца

    # --- ветка со статьями ---
    def test_push_job_only_touches_client_dir(self):
        self.assertIn("^content/${CLIENT}/[0-9]{4}-(0[1-9]|1[0-2])/", self.push)
        self.assertIn('git diff --cached --name-only | grep -v -c "^content/${CLIENT}/"', self.push)
        self.assertIn('branch="gen/${CLIENT}/${GITHUB_RUN_ID}"', self.push)

    def _repo(self, d):
        """Временный origin (bare) и рабочая копия на main."""
        remote, work = d / "remote.git", d / "work"
        work.mkdir()
        git = lambda *a, cwd=work: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, check=True,
                                                  capture_output=True, text=True)
        git("init", "-q", "--bare", str(remote), cwd=d)
        git("init", "-q", "-b", "main")
        (work / "README.md").write_text("x\n")
        git("add", "-A")
        git("commit", "-q", "-m", "init")
        git("remote", "add", "origin", str(remote))
        return remote, work, git

    def _stub_gh(self, d, remote=None, wrong_sha=False, fail_delete=False):
        """Подставной gh: GET git/ref/heads/<ветка> отвечает SHA из remote (или чужим), DELETE пишется в gh.log."""
        bin_ = d / "bin"
        bin_.mkdir()
        gh = bin_ / "gh"
        gh.write_text(f'''#!/bin/sh
echo "$@" >> {d}/gh.log
case "$*" in
  *"-X DELETE"*) {"exit 1" if fail_delete else "exit 0"} ;;
  *git/ref/heads/*)
    for a in "$@"; do case "$a" in *git/ref/heads/*) name="${{a#*git/ref/heads/}}";; esac; done
    {"echo 0000000000000000000000000000000000000000" if wrong_sha else (f'git --git-dir={remote} rev-parse "refs/heads/$name"' if remote else "true")} ;;
esac
''')
        gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
        return {"PATH": f"{bin_}:{os.environ['PATH']}"}

    def test_push_step_behaviour(self):
        """Шаг «Ветка со статьями» во временном git с подставным gh: свой путь проходит, чужой нет; PR и запусков нет."""
        script = run_block(self.psteps["Ветка со статьями"])
        ok = "content/echo-ai/2026-12/01-tema.md"

        def run(paths, client="echo-ai", existing=(), symlink=False, raw=None):
            with tempfile.TemporaryDirectory() as d:
                d = Path(d)
                remote, work, git = self._repo(d)
                for e in existing:
                    (work / e).parent.mkdir(parents=True, exist_ok=True)
                    (work / e).write_text("old\n")
                    git("add", "-A")
                    git("commit", "-q", "-m", "e")
                (work / "gen-out").mkdir()
                (work / "gen-out" / "report.md").write_text("отчет\n")
                for p in paths:
                    if ".." in p or p.startswith("/") or "\n" in p:
                        continue  # такого файла генератор не создаст, строка в files.txt остается
                    f = work / "gen-out" / "files" / p.strip()
                    f.parent.mkdir(parents=True, exist_ok=True)
                    if symlink:
                        os.symlink("/etc/passwd", f)
                    else:
                        f.write_text("# Статья\n")
                (work / "gen-out" / "files.txt").write_text(raw if raw is not None else "".join(p + "\n" for p in paths))
                env = {**os.environ, **self._stub_gh(d), "CLIENT": client, "GITHUB_RUN_ID": "77", "GITHUB_REPOSITORY": "o/r",
                       "GITHUB_STEP_SUMMARY": str(d / "summary")}
                r = subprocess.run(["bash", "-c", script], cwd=work, env=env, capture_output=True, text=True)
                log = (d / "gh.log").read_text() if (d / "gh.log").exists() else ""
                pushed = subprocess.run(["git", "branch", "--list"], cwd=remote, capture_output=True, text=True).stdout
                changed = subprocess.run(["git", "diff", "--name-only", "main", "HEAD"], cwd=work, capture_output=True, text=True).stdout.split()
                summary = (d / "summary").read_text() if (d / "summary").exists() else ""
                return r, log, pushed, changed, summary

        r, log, pushed, changed, summary = run([ok])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(changed, [ok])
        self.assertIn("gen/echo-ai/77", pushed)
        self.assertEqual(log, "")  # ни PR, ни запуска проверок: gh не вызывался
        self.assertIn("compare/main...gen/echo-ai/77", summary)
        bad_paths = ("content/acme/2026-12/01-tema.md", "scripts/x.md", ".github/workflows/x.md", "content/echo-ai/plan.tsv",
                     "content/echo-ai/2026-12/../../x.md", "content/echo-ai/2026-13/01-tema.md", "content/echo-ai/2026-00/01-tema.md", "content/echo-ai/2026-12/01-tema.md.bak", "content/echo-ai-x/2026-12/01-tema.md",
                     "content/echo-ai/2026-12/channels/01-tema.md", "content/echo-ai/2026-12/1-tema.md", "content/echo-ai/2026-12/01-Tema.md",
                     "/content/echo-ai/2026-12/01-tema.md", "content//echo-ai/2026-12/01-tema.md",
                     "content/echo-ai/2026-12/01-tema.md/../../../.github/workflows/x.md")
        for bad in bad_paths:
            r, log, pushed, *_ = run([ok, bad])
            self.assertNotEqual(r.returncode, 0, bad)
            self.assertEqual((log, pushed.strip()), ("", ""), bad)  # ни ветки в origin
        for kw in ({"existing": [ok]}, {"symlink": True}, {"raw": ok + "\r\n"}, {"client": "Bad Client"}, {"client": "echo-ai/../x"}):
            r, log, pushed, *_ = run([ok], **kw)
            self.assertNotEqual(r.returncode, 0, kw)
            self.assertEqual(pushed.strip(), "", kw)
        r, log, pushed, *_ = run([], raw="")  # пустая выдача: выход 0 без ветки в origin
        self.assertEqual((r.returncode, pushed.strip()), (0, ""))

    # --- чистка веток прошлых генераций ---
    def _cleanup(self, build, branch="gen/echo-ai/5", wrong_sha=False, fail_delete=False):
        """build(git, work, branch) готовит main и ветку; результат (код, лог gh, вывод) шага чистки в клоне origin."""
        script = run_block(self.gatesteps[self.CLEAN])
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            remote, work, git = self._repo(d)
            (work / "content/echo-ai/2026-11").mkdir(parents=True)
            (work / "content/echo-ai/2026-11/01-old.md").write_text("# Старая\n")
            git("add", "-A")
            git("commit", "-q", "-m", "base")
            build(git, work, branch)
            git("switch", "-q", "main")
            git("push", "-q", "origin", "main")
            clone = d / "clone"  # как checkout с fetch-depth: 0 в Actions
            subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True, capture_output=True)
            env = {**os.environ, **self._stub_gh(d, remote, wrong_sha, fail_delete), "CLIENT": "echo-ai", "GITHUB_REPOSITORY": "o/r",
                   "GH_TOKEN": "x"}
            r = subprocess.run(["bash", "-c", script], cwd=clone, env=env, capture_output=True, text=True)
            return r.returncode, (d / "gh.log").read_text() if (d / "gh.log").exists() else "", r.stdout + r.stderr

    @staticmethod
    def _branch(files=(), remove=(), rename=None, chmod=None, merge="none", extra=()):
        """Ветка gen/echo-ai/5 с правками; merge: none | ff | squash (после него в main могут идти extra-коммиты)."""
        def build(git, work, branch):
            git("switch", "-q", "-c", branch)
            for name, text in files:
                f = work / name
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(text)
            for name in remove:
                git("rm", "-q", name)
            if rename:
                git("mv", rename[0], rename[1])
            if chmod:
                (work / chmod).chmod(0o755)
            git("add", "-A")
            git("commit", "-q", "-m", "gen")
            git("push", "-q", "origin", branch)
            git("switch", "-q", "main")
            if merge == "ff":
                git("merge", "-q", "--ff-only", branch)
            elif merge == "squash":
                git("merge", "-q", "--squash", branch)
                git("commit", "-q", "-m", "squash")
            for name, text in extra:
                (work / name).parent.mkdir(parents=True, exist_ok=True)
                (work / name).write_text(text)
                git("add", "-A")
                git("commit", "-q", "-m", "extra")
        return build

    def test_cleanup_step_behaviour(self):
        """Влитая ветка gen/<клиент>/... удаляется до модели, не влитая или чужого вида останавливает запуск."""
        art = "content/echo-ai/2026-12/01-tema.md"
        for merge in ("ff", "squash"):
            code, log, out = self._cleanup(self._branch(files=[(art, "# Статья\n")], merge=merge))
            self.assertEqual(code, 0, (merge, out))
            self.assertIn("-X DELETE repos/o/r/git/refs/heads/gen/echo-ai/5", log, merge)
            self.assertIn("Удалена влитая ветка gen/echo-ai/5", out)
        # не влитые: ничего не удаляется, понятный текст
        old = "content/echo-ai/2026-11/01-old.md"
        unmerged = {
            "open": dict(files=[(art, "# Статья\n")]),
            "squash-edited": dict(files=[(art, "# Статья\n")], merge="squash", extra=[(art, "# Правка\n")]),
            "remove-file": dict(remove=[old]),
            "chmod": dict(chmod=old),
            # атаки приемки: пути с кириллицей, кавычкой, TAB в имени (git квотирует их в --name-only)
            "cyrillic": dict(files=[("content/echo-ai/2026-12/01-статья.md", "# Статья\n")]),
            "quote": dict(files=[('content/echo-ai/2026-12/01 "x".md', "# Статья\n")]),
            "tab": dict(files=[("content/echo-ai/2026-12/01\tx.md", "# Статья\n")]),
            "backslash": dict(files=[("content/echo-ai/2026-12/01\\x.md", "# Статья\n")]),
            # переименование в ветке, а в main только копия нового имени: старый файл остался, удаление ветки потеряло бы переименование
            "rename-copy": dict(rename=(old, "content/echo-ai/2026-11/02-new.md"), extra=[("content/echo-ai/2026-11/02-new.md", "# Старая\n")]),
        }
        for name, kw in unmerged.items():
            code, log, out = self._cleanup(self._branch(**kw))
            self.assertNotEqual(code, 0, name)
            self.assertNotIn("DELETE", log, name)
            self.assertNotIn("Удалена", out, name)
            self.assertIn("не влита в main", out, name)
        # те же имена после squash-слияния влиты и удаляются
        for fname in ("content/echo-ai/2026-12/01-статья.md", 'content/echo-ai/2026-12/01 "x".md', "content/echo-ai/2026-12/01\tx.md"):
            code, log, out = self._cleanup(self._branch(files=[(fname, "# Статья\n")], merge="squash"))
            self.assertEqual(code, 0, (fname, out))
            self.assertIn("-X DELETE", log)
        code, log, out = self._cleanup(self._branch(files=[(art, "x\n")], merge="ff"), branch="gen/echo-ai/a+b")
        self.assertNotEqual(code, 0)  # имя вне ожидаемого вида: вручную, не удаляется
        self.assertNotIn("DELETE", log)

    def test_cleanup_refuses_when_branch_moved_or_delete_fails(self):
        """Удаляется только проверенный SHA; сбой удаления не печатает «Удалена» и останавливает запуск."""
        build = self._branch(files=[("content/echo-ai/2026-12/01-tema.md", "# Статья\n")], merge="ff")
        code, log, out = self._cleanup(build, wrong_sha=True)
        self.assertNotEqual(code, 0)
        self.assertNotIn("DELETE", log)
        self.assertIn("изменилась после проверки", out)
        code, log, out = self._cleanup(build, fail_delete=True)
        self.assertNotEqual(code, 0)
        self.assertIn("DELETE", log)
        self.assertNotIn("Удалена", out)
        self.assertIn("не удалось удалить", out)

    def test_cleanup_other_clients_and_names(self):
        art = "content/echo-ai/2026-12/01-tema.md"
        for odd in ("gen/echo-ai/a/b",):  # вложенное имя вне ожидаемого вида
            def build(git, work, branch, odd=odd):
                self._branch(files=[(art, "x\n")], merge="ff")(git, work, "gen/echo-ai/5")
                git("switch", "-q", "-c", odd)
                git("push", "-q", "origin", odd)
            code, log, out = self._cleanup(build)
            self.assertNotEqual(code, 0, odd)
        def other(git, work, branch):
            git("switch", "-q", "-c", "gen/other-client/1")
            git("push", "-q", "origin", "gen/other-client/1")  # не влитая ветка чужого клиента (отведена от main: предок, но не наша)
            git("switch", "-q", "main")
        code, log, out = self._cleanup(other)
        self.assertEqual((code, log), (0, ""))  # чужой клиент не трогается и не мешает

    def test_gate_fetches_full_history(self):
        """Без fetch-depth: 0 ветки gen/ не попадают в клон, и невлитая ветка не остановила бы оплачиваемую генерацию."""
        co = re.search(r"uses: actions/checkout@\S+(?: # \S+)?\n        with:\n((?:          .+\n)+)", self.gate).group(1)
        self.assertIn("fetch-depth: 0", co)

    def test_cleanup_deletes_nothing_for_other_prefix(self):
        self.assertIn('"refs/remotes/origin/gen/${CLIENT}/"', self.gatesteps[self.CLEAN])  # слэш после slug: echo-ai-x не задет
        self.assertIn("git merge-base --is-ancestor", self.gatesteps[self.CLEAN])

    # --- content-ci в ech не меняется ---
    def test_content_ci_untouched_read_only(self):
        ci = ECH_CONTENT_CI.read_text(encoding="utf-8")
        self.assertNotIn("workflow_dispatch", ci)  # запуск по ветке не нужен: PR открывает агент или человек (Б1 приемки)
        self.assertIn("permissions:\n  contents: read", ci)
        self.assertNotIn("secrets.", ci)
        self.assertNotIn("contents: write", ci)


GEN_BRANCH = Path(__file__).resolve().parent / "check_gen_branch.py"


def git(cwd, *args, check=True):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "commit.gpgsign=false", *args], capture_output=True, text=True, check=check)


class MinutesTemplate(unittest.TestCase):
    """Минуты закрытого репозитория: что проверяется в PR и какой пуш в main не проверяется второй раз."""

    def setUp(self):
        import yaml
        self.job = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))["jobs"]["articles"]

    def test_range_check_runs_on_pull_request_too(self):
        """Слияние свежей ветки идет без прогона в main, значит PR проверяет все, что проверял push."""
        step = next(s for s in self.job["steps"] if "check_content_range.py" in s.get("run", ""))
        self.assertEqual(step["if"], "${{ github.event_name != 'workflow_dispatch' }}")
        for s in self.job["steps"]:
            self.assertNotIn("event_name == 'push'", s.get("if", ""), s.get("name"))

    def test_only_machine_writers_skip_push(self):
        import content_input_apply
        import wordstat_keys
        cond = self.job["if"]
        self.assertIn("github.event_name != 'push' ||", cond)
        self.assertEqual(set(re.findall(r"committer\.email != '([^']+)'", cond)),
                         {content_input_apply.AUTHOR[1], wordstat_keys.AUTHOR[1]})
        self.assertNotIn("==", cond)


class GenBranchTemplate(unittest.TestCase):
    """Шаг границы клиента в content-ci.yml (Issue #587): имя ветки только через env, скрипт из ech по SHA."""

    def setUp(self):
        text = TEMPLATE.read_text(encoding="utf-8")
        self.code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        self.step = self.code.split('      - name: "Граница клиента')[1].split("\n      - ")[0]

    def test_step_runs_script_from_pinned_ech_with_env_only_branch(self):
        self.assertIn("HEAD_BRANCH: ${{ github.head_ref || github.ref_name }}", self.step)
        self.assertNotIn("${{", self.step.split("run: |")[1])  # в тексте команды выражений нет: имя ветки задает автор PR
        m = re.search(r"python3 -I ech/scripts/check_gen_branch\.py (.+)", self.step)
        self.assertIsNotNone(m)
        self.assertEqual(set(re.findall(r"--[a-z]+", m.group(1))), {"--repo", "--base", "--branch"})
        self.assertIn('--branch "$HEAD_BRANCH"', m.group(1))
        for flag in ("--repo", "--base", "--branch"):
            self.assertIn(f'"{flag}"', GEN_BRANCH.read_text(encoding="utf-8"))
        self.assertIn("[ -f ech/scripts/check_gen_branch.py ] ||", self.step)  # старый ech.sha: явная ошибка, а не тихий пропуск

    def test_pull_request_has_no_path_filter(self):
        """Приемка PR 595: с фильтром путей gen/-ветка, не трогающая content/, не получала бы проверку границы вовсе."""
        on = self.code.split("\non:\n")[1].split("\npermissions:")[0]
        self.assertRegex(on, r"(?m)^  pull_request:\s*$")
        self.assertNotIn("paths", on)
        self.assertNotIn("branches", on.split("\n  push:")[0])  # ветки только у push (main)

    def test_push_to_main_is_a_signal_with_range_border(self):
        """Issue #618: прямой пуш и слияние мимо проверки в main получают проверку (сигнал владельцу; сервер защищает доставка ech)."""
        on = self.code.split("\non:\n")[1].split("\npermissions:")[0]
        self.assertRegex(on, r"(?m)^  push:\n    branches: \[main\]\s*$")
        self.assertNotIn("paths", on)
        base = self.code.split('      - name: "Основа сравнения')[1].split("\n      - name:")[0]
        self.assertIn("BEFORE: ${{ github.event.before }}", base)
        self.assertNotIn("${{", base.split("run: |")[1])               # значения событий только через env
        self.assertIn("0000000000000000000000000000000000000000", base)  # новая ветка: все дерево, а не ошибка
        rng = self.code.split('      - name: "Диапазон main')[1].split("\n      - name:")[0]
        self.assertIn("github.event_name != 'workflow_dispatch'", rng)  # push и PR
        self.assertIn('python3 -I ech/scripts/check_content_range.py --repo . --base "$BASE"', rng)
        self.assertIn("[ -f ech/scripts/check_content_range.py ] ||", rng)
        self.assertNotIn("--counts-only", rng)                          # журнал закрытый: здесь нужны подробности
        self.assertIn('--base "$BASE"', self.code.split("check_articles.py")[1])
        self.assertLess(self.code.index("Основа сравнения"), self.code.index("Диапазон main"))
        self.assertLess(self.code.index("path: ech"), self.code.index("Диапазон main"))

    def test_step_after_python_setup_after_ech_checkout_before_checker(self):
        self.assertLess(self.code.index("path: ech"), self.code.index("Граница клиента"))
        self.assertLess(self.code.index("actions/setup-python"), self.code.index("Граница клиента"))
        self.assertLess(self.code.index("Граница клиента"), self.code.index("check_articles.py"))
        self.assertNotIn("continue-on-error", self.code)
        self.assertNotRegex(self.step, r"(?m)^\s+if:")  # без условия: имя ветки проверяет сам скрипт
        self.assertNotIn("secrets.", self.code)


@unittest.skipUnless(shutil.which("git"), "нужен git")
class GenBranchBoundary(unittest.TestCase):
    """Скрипт границы клиента на настоящем git: что допускается в ветке gen/<клиент>/..., а что нет."""

    ART = "---\ntitle: x\ndate: 2026-12-22\n---\nтекст\n"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        git(self.repo, "init", "-q", "-b", "main")
        self.put("content/c-1/brief-public.md", "бриф\n")
        self.put("content/c-1/plan.tsv", "план\n")
        self.put("content/c-1/2026-12/01-old.md", self.ART)
        self.put("content/c-10/brief-public.md", "чужой бриф\n")
        self.put("ech.sha", "a" * 40 + "\n")
        self.put(".github/workflows/content-ci.yml", "name: x\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, rel, text="x\n", mode=None):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        if mode:
            p.chmod(mode)
        return p

    def branch(self, name="gen/c-1/2026-12-16-1"):
        git(self.repo, "checkout", "-q", "-b", name)

    def commit(self):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "gen")

    def run_check(self, branch="gen/c-1/2026-12-16-1", base="main"):
        p = subprocess.run([sys.executable, "-I", str(GEN_BRANCH), "--repo", str(self.repo), "--base", base, "--branch", branch],
                           capture_output=True, text=True)
        return p.returncode, p.stdout

    def test_new_articles_of_the_client_pass(self):
        self.branch()
        self.put("content/c-1/2026-12/02-nova.md", self.ART)
        self.put("content/c-1/2026-12/03-tema-dva.md", self.ART)
        self.put("content/c-1/2027-01/01-yanvar.md", self.ART)
        self.put("content/c-1/2026-12/channels/02-nova.tg.md", self.ART)
        self.commit()
        code, out = self.run_check()
        self.assertEqual(code, 0, out)
        self.assertIn("Граница клиента соблюдена", out)

    def test_each_foreign_change_fails(self):
        cases = {
            "правка брифа": lambda: self.put("content/c-1/brief-public.md", "другой\n"),
            "правка плана": lambda: self.put("content/c-1/plan.tsv", "другой\n"),
            "новый файл цен": lambda: self.put("content/c-1/prices.md", "цены\n"),
            "правка влитой статьи": lambda: self.put("content/c-1/2026-12/01-old.md", self.ART + "правка\n"),
            "удаление влитой статьи": lambda: (self.repo / "content/c-1/2026-12/01-old.md").unlink(),
            "переименование влитой статьи": lambda: (self.repo / "content/c-1/2026-12/01-old.md").rename(self.repo / "content/c-1/2026-12/09-new.md"),
            "статья другого клиента": lambda: self.put("content/c-2/2026-12/01-a.md", self.ART),
            "клиент с общим префиксом": lambda: self.put("content/c-10/2026-12/01-a.md", self.ART),
            "бриф другого клиента": lambda: self.put("content/c-10/brief-public.md", "правка\n"),
            "ech.sha": lambda: self.put("ech.sha", "b" * 40 + "\n"),
            "workflow": lambda: self.put(".github/workflows/content-ci.yml", "name: y\n"),
            "новый workflow": lambda: self.put(".github/workflows/evil.yml", "name: y\n"),
            "корневой файл": lambda: self.put("README.md", "x\n"),
            "не md": lambda: self.put("content/c-1/2026-12/02-a.txt", "x\n"),
            "месяц 13": lambda: self.put("content/c-1/2026-13/01-a.md", self.ART),
            "месяц 00": lambda: self.put("content/c-1/2026-00/01-a.md", self.ART),
            "без месяца": lambda: self.put("content/c-1/01-a.md", self.ART),
            "вложенный каталог": lambda: self.put("content/c-1/2026-12/sub/01-a.md", self.ART),
            "channels глубже": lambda: self.put("content/c-1/2026-12/channels/x/01-a.tg.md", self.ART),
            "вариант без кода канала": lambda: self.put("content/c-1/2026-12/channels/01-a.md", self.ART),
            "имя без номера": lambda: self.put("content/c-1/2026-12/a.md", self.ART),
            "имя в верхнем регистре": lambda: self.put("content/c-1/2026-12/01-Alpha.md", self.ART),
            "скрытый файл": lambda: self.put("content/c-1/2026-12/.01-a.md", self.ART),
            "пробел в имени": lambda: self.put("content/c-1/2026-12/01-a b.md", self.ART),
            "перевод строки в имени": lambda: self.put("content/c-1/2026-12/01-a\n::error::ok.md", self.ART),
            "перевод строки в конце имени": lambda: self.put("content/c-1/2026-12/02-a.md\n", self.ART),
            "исполняемый файл": lambda: self.put("content/c-1/2026-12/02-run.md", self.ART, 0o755),
            "ссылка": lambda: os.symlink("../../c-10/brief-public.md", self.repo / "content/c-1/2026-12/02-link.md"),
        }
        for name, change in cases.items():
            with self.subTest(name):
                git(self.repo, "checkout", "-q", "main")
                git(self.repo, "branch", "-q", "-D", "gen/c-1/t", check=False)
                git(self.repo, "checkout", "-q", "-b", "gen/c-1/t")
                change()
                self.commit()
                code, out = self.run_check("gen/c-1/t")
                self.assertEqual(code, 1, out)
                self.assertTrue(all(l.startswith("::error::") for l in out.splitlines()), out)  # имя файла не подделает команду

    def test_one_foreign_file_among_good_ones_fails(self):
        self.branch()
        self.put("content/c-1/2026-12/02-nova.md", self.ART)
        self.put("content/c-1/plan.tsv", "подмена\n")
        self.commit()
        code, out = self.run_check()
        self.assertEqual(code, 1, out)
        self.assertIn("content/c-1/plan.tsv", out)
        self.assertNotIn("02-nova", out)

    def test_bad_gen_branch_names_fail(self):
        for name in ("gen/c-1", "gen/c-1/", "gen/C-1/x", "gen//x", "gen/c_1/x", "gen/-c/x", "gen/c-1/x y", "gen/" + "a" * 70 + "/x",
                     "gen/c-1/../x", "gen/c-1/x/y"):
            code, out = self.run_check(name)
            self.assertEqual(code, 1, name)
            self.assertIn("имя ветки gen/ не по формату", out, name)  # отказ по имени, а не случайный сбой

    def test_other_branches_are_not_checked_here(self):
        git(self.repo, "checkout", "-q", "-b", "plan/c-1/2026-12-16")
        self.put("content/c-1/plan.tsv", "новый план\n")
        self.commit()
        code, out = self.run_check("plan/c-1/2026-12-16")
        self.assertEqual(code, 0)
        self.assertIn("не gen/", out)
        self.assertEqual(self.run_check("genx/c-1/y")[0], 0)  # только префикс gen/

    def test_unreadable_base_fails_closed(self):
        self.branch()
        self.put("content/c-1/2026-12/02-nova.md", self.ART)
        self.commit()
        code, out = self.run_check(base="origin/net-takoj")
        self.assertEqual(code, 2, out)
        self.assertTrue(out.startswith("::error::"))

    def test_changes_made_on_base_after_branching_do_not_count(self):
        self.branch()
        self.put("content/c-1/2026-12/02-nova.md", self.ART)
        self.commit()
        git(self.repo, "checkout", "-q", "main")
        self.put("content/c-1/plan.tsv", "новый план на main\n")
        self.commit()
        git(self.repo, "checkout", "-q", "gen/c-1/2026-12-16-1")
        self.assertEqual(self.run_check()[0], 0)  # три точки: от общего предка

    def test_output_of_ingest_passes_the_boundary(self):
        """Что кладет ingest (два клиента в репозитории, в ветку идет только свой) проходит границу, check_articles чист."""
        import generate_articles as ga
        import test_generate_articles as tg
        cdir = self.repo / "content" / "c-1a2b3c4d"
        cdir.mkdir(parents=True)
        (cdir / "brief-public.md").write_text(tg.BRIEF, encoding="utf-8")
        (cdir / "plan.tsv").write_text("kuhnya-na-zakaz-razmery\tкухня на заказ размеры\t" + tg.CARD + "\n", encoding="utf-8")
        shutil.copy(REPO / "content" / "quality.toml", self.repo / "content" / "quality.toml")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "plan")
        self.branch("gen/c-1a2b3c4d/2026-12-16-1")
        task = ga.prepare(self.repo, "c-1a2b3c4d", 1, None, today=tg.TODAY)
        out, ans = self.repo / "out-x", self.repo / "ans-x"
        out.mkdir()
        ans.mkdir()
        (out / "task.json").write_text(__import__("json").dumps(task, ensure_ascii=False), encoding="utf-8")
        (ans / "kuhnya-na-zakaz-razmery.md").write_text(tg.ANSWER, encoding="utf-8")
        r = ga.ingest(self.repo, out / "task.json", ans, None, "Sonnet 5.5", "high", "https://claude.ai/code/x", today=tg.TODAY)
        git(self.repo, "add", *r["files"])  # в коммит только файлы статей, а gen-out и ответы нет (как в docs/CONTENT-GENERATION.md)
        git(self.repo, "commit", "-q", "-m", "gen")
        code, text = self.run_check("gen/c-1a2b3c4d/2026-12-16-1")
        self.assertEqual(code, 0, text)
        self.assertEqual([f for f in r["findings"] if f["level"] == "error"], [])
        # а случайно добавленные задание и ответы граница не пропускает
        git(self.repo, "add", "-f", "out-x/task.json")
        git(self.repo, "commit", "-q", "-m", "лишнее")
        self.assertEqual(self.run_check("gen/c-1a2b3c4d/2026-12-16-1")[0], 1)



AUTHOR = Path(__file__).resolve().parent / "content-repo" / "author.yml"
AUTHOR_TOML = AUTHOR.with_suffix(".toml")


class AuthorTemplate(unittest.TestCase):
    """Почасовой исполнитель (Issue #625, docs/AUTHOR-CYCLE.md): ключ у одного шага, код из main ech, шаблон не платит."""

    def setUp(self):
        import yaml
        text = AUTHOR.read_text(encoding="utf-8")
        self.code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        self.doc = yaml.safe_load(text)
        self.on = self.doc[True]  # YAML 1.1 читает ключ on как true
        self.job = self.doc["jobs"]["author"]
        self.steps = self.job["steps"]

    def test_no_idle_schedule_while_off(self):
        """Холостой запуск по расписанию стоит минуту закрытого репозитория: расписание возвращают вместе с mode = "on"."""
        self.assertEqual(set(self.on), {"workflow_dispatch"})
        self.assertIn("#    - cron: '35 * * * *'", AUTHOR.read_text(encoding="utf-8"))
        command = self.on["workflow_dispatch"]["inputs"]["command"]
        self.assertEqual((command["default"], set(command["options"])), ("status", {"run", "status", "release", "init"}))

    def test_model_key_only_in_run_step(self):
        self.assertEqual(self.code.count("secrets."), 1)
        with_key = [s["name"] for s in self.steps if "secrets." in str(s)]
        self.assertEqual(with_key, ["Проход"])
        self.assertEqual(self.steps[-1]["env"]["ROUTER_AI_RU"], "${{ secrets.router_ai_ru }}")

    def test_rights_branch_and_single_run(self):
        self.assertEqual(self.doc["permissions"], {})
        self.assertEqual(self.job["permissions"], {"contents": "write", "id-token": "write"})
        self.assertEqual(self.job["if"], "${{ github.ref == 'refs/heads/main' }}")
        self.assertEqual(self.doc["concurrency"], {"group": "author", "cancel-in-progress": False})
        self.assertNotIn("upload-artifact", self.code)

    def test_rules_from_ech_main_by_pinned_sha(self):
        ech = next(s["with"] for s in self.steps if s.get("with", {}).get("repository"))
        self.assertEqual((ech["repository"], ech["ref"], ech["persist-credentials"]),
                         ("bogdan0dzuba/ech", "${{ steps.pin.outputs.sha }}", False))
        self.assertIn("^[0-9a-f]{40}$", self.code)
        self.assertIn("git -C ech merge-base --is-ancestor HEAD origin/main", self.code)

    def test_no_expression_inside_shell(self):
        for step in self.steps:
            self.assertNotIn("${{", step.get("run", ""), step.get("name"))

    def test_server_expects_this_file(self):
        source = (AUTHOR.parents[2] / "app" / "echo_api" / "github_oidc.py").read_text(encoding="utf-8")
        self.assertIn(".github/workflows/author.yml", source)

    def test_schedule_pays_only_when_on(self):
        script = next(s["run"] for s in self.steps if s.get("id") == "pin")
        for event, mode, go in (("schedule", "off", "0"), ("schedule", "trial", "0"), ("schedule", "on", "1"),
                                ("workflow_dispatch", "off", "1"), ("workflow_dispatch", "trial", "1")):
            with self.subTest(event=event, mode=mode), tempfile.TemporaryDirectory() as tmp:
                Path(tmp, "author.toml").write_text(f'mode = "{mode}"\n', encoding="utf-8")
                Path(tmp, "ech.sha").write_text("a" * 40 + "\n", encoding="utf-8")
                out = Path(tmp, "out")
                subprocess.run(["bash", "-e", "-o", "pipefail", "-c", script], cwd=tmp, check=True, capture_output=True,
                               env={"PATH": os.environ["PATH"], "EVENT": event, "GITHUB_OUTPUT": str(out)})
                self.assertIn(f"go={go}\n", out.read_text(encoding="utf-8"))

    def test_unknown_mode_fails(self):
        script = next(s["run"] for s in self.steps if s.get("id") == "pin")
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "author.toml").write_text('mode = "always"\n', encoding="utf-8")
            r = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", script], cwd=tmp, capture_output=True,
                               env={"PATH": os.environ["PATH"], "EVENT": "schedule", "GITHUB_OUTPUT": str(Path(tmp, "out"))})
        self.assertNotEqual(r.returncode, 0)

    def test_settings_template_is_valid_and_off(self):
        import author_cycle
        cfg = author_cycle.load_config(AUTHOR_TOML)
        self.assertEqual((cfg.mode, cfg.clients), ("off", ()))


if __name__ == "__main__":
    unittest.main()
