"""Шаблон CI закрытого репозитория содержимого (решение 83): ключевые свойства, без которых граница ломается."""
import re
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
        m = re.search(r"python -I ech/scripts/generate_articles\.py (.+)", self.gen)
        self.assertIsNotNone(m)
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


if __name__ == "__main__":
    unittest.main()
