"""Тесты scripts/check_workflow_secrets.py (Issue #617): секреты только в защищенных окружениях и только на main."""
import tempfile
import textwrap
import unittest
from pathlib import Path

import check_workflow_secrets as c

GOOD = """
name: ok
on:
  workflow_dispatch:
permissions: {}
jobs:
  a:
    if: ${{ github.ref == 'refs/heads/main' }}
    environment: production
    runs-on: ubuntu-latest
    steps:
      - run: echo
        env:
          K: ${{ secrets.SSH_PRIVATE_KEY }}
  b:
    runs-on: ubuntu-latest
    steps:
      - run: echo ${{ github.token }} ${{ secrets.GITHUB_TOKEN }}
"""


def errs(text: str) -> list[str]:
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "w.yml"
        p.write_text(textwrap.dedent(text), encoding="utf-8")
        return c.check_workflow(p)


class T(unittest.TestCase):
    def test_good(self):
        self.assertEqual(errs(GOOD), [])

    def test_secret_without_environment(self):
        e = errs(GOOD.replace("    environment: production\n", ""))
        self.assertTrue(any("без окружения" in x for x in e), e)

    def test_secret_bracket_syntax(self):
        e = errs(GOOD.replace("    environment: production\n", "").replace("secrets.SSH_PRIVATE_KEY", "secrets['SSH_PRIVATE_KEY']"))
        self.assertTrue(any("без окружения" in x for x in e), e)

    def test_unknown_environment(self):
        e = errs(GOOD.replace("environment: production", "environment: staging"))
        self.assertTrue(any("не из" in x for x in e), e)

    def test_expression_environment(self):
        e = errs(GOOD.replace("environment: production", "environment: ${{ inputs.env }}"))
        self.assertTrue(any("не из" in x for x in e), e)

    def test_environment_dict_and_deployment_false(self):
        ok = errs(GOOD.replace("environment: production", "environment:\n      name: production\n      url: https://x"))
        self.assertEqual(ok, [])
        e = errs(GOOD.replace("environment: production", "environment:\n      name: production\n      deployment: false"))
        self.assertTrue(any("deployment: false" in x for x in e), e)

    def test_main_only_required(self):
        e = errs(GOOD.replace("    if: ${{ github.ref == 'refs/heads/main' }}\n", ""))
        self.assertTrue(any("refs/heads/main" in x for x in e), e)
        e = errs(GOOD.replace("github.ref == 'refs/heads/main'", "github.ref != 'refs/heads/main'"))
        self.assertTrue(any("refs/heads/main" in x for x in e), e)

    def test_protected_environment_without_secrets_still_main_only(self):
        e = errs(GOOD.replace("          K: ${{ secrets.SSH_PRIVATE_KEY }}\n", "          K: x\n").replace(
            "    if: ${{ github.ref == 'refs/heads/main' }}\n", ""))
        self.assertTrue(any("refs/heads/main" in x for x in e), e)

    def test_top_level_env_secret(self):
        e = errs(GOOD.replace("permissions: {}\n", "permissions: {}\nenv:\n  K: ${{ secrets.X }}\n"))
        self.assertTrue(any("верхнего уровня" in x for x in e), e)

    def test_secrets_inherit(self):
        e = errs(GOOD + "  c:\n    uses: ./.github/workflows/x.yml\n    secrets: inherit\n")
        self.assertTrue(any("inherit" in x for x in e), e)

    def test_pull_request_target(self):
        e = errs(GOOD.replace("  workflow_dispatch:\n", "  pull_request_target:\n"))
        self.assertTrue(any("pull_request_target" in x for x in e), e)
        e = errs(GOOD.replace("on:\n  workflow_dispatch:\n", "on: [push, pull_request_target]\n"))
        self.assertTrue(any("pull_request_target" in x for x in e), e)

    def test_secret_in_job_level_env_and_with(self):
        e = errs(GOOD + "  d:\n    runs-on: x\n    env:\n      T: ${{ secrets.T }}\n    steps: [{run: echo}]\n")
        self.assertTrue(any("задание d" in x for x in e), e)
        e = errs(GOOD + "  d:\n    runs-on: x\n    steps:\n      - uses: a/b@v1\n        with:\n          t: ${{ secrets.T }}\n")
        self.assertTrue(any("задание d" in x for x in e), e)

    def test_plain_text_is_not_a_secret(self):
        self.assertEqual(errs(GOOD + "  e:\n    runs-on: x\n    steps:\n      - run: python3 scripts/check_workflow_secrets.py\n"), [])

    def test_secret_inside_long_multiline_run(self):
        long = "x" * 300
        e = errs(GOOD + f"  f:\n    runs-on: x\n    steps:\n      - run: |\n          echo {long}\n          echo ${{{{ secrets.T }}}} {long}\n")
        self.assertTrue(any("задание f" in x for x in e), e)

    def test_case_and_whole_context(self):
        for form in ("SECRETS.X", "Secrets.X", "toJSON(secrets)", "secrets [ 'X' ]"):
            e = errs(GOOD.replace("    environment: production\n", "").replace("secrets.SSH_PRIVATE_KEY", form))
            self.assertTrue(any("без окружения" in x for x in e), (form, e))
        self.assertEqual(errs(GOOD.replace("secrets.GITHUB_TOKEN", "SECRETS.github_token")), [])
        e = errs(GOOD + "  g:\n    runs-on: x\n    steps:\n      - run: |\n          echo ${{\tsecrets.T\t}}\n")
        self.assertTrue(any("задание g" in x for x in e), e)

    def test_main_condition_not_weakened(self):
        for cond in ("${{ github.ref == 'refs/heads/main' || true }}", "${{ !(github.ref == 'refs/heads/main') }}",
                     "${{ !github.ref == 'refs/heads/main' }}", "${{ xgithub.ref == 'refs/heads/main' }}"):
            e = errs(GOOD.replace("${{ github.ref == 'refs/heads/main' }}", cond, 1))
            self.assertTrue(any("refs/heads/main" in x for x in e), (cond, e))
        ok = errs(GOOD.replace("${{ github.ref == 'refs/heads/main' }}", "${{ !inputs.r && github.ref == 'refs/heads/main' }}", 1))
        self.assertEqual(ok, [])

    def test_repository_workflows_pass(self):
        root = Path(__file__).resolve().parent.parent / ".github" / "workflows"
        self.assertEqual(c.main(["x", str(root)]), 0)


if __name__ == "__main__":
    unittest.main()
