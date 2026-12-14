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


if __name__ == "__main__":
    unittest.main()
