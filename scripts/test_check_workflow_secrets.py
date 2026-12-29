"""Тесты scripts/check_workflow_secrets.py (Issue #617): секреты только в защищенных окружениях и только на main."""
import contextlib
import io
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

    WR = """
    name: wr
    on:
      workflow_run:
        workflows: ["CI"]
        types: [completed]
      workflow_dispatch:
    jobs:
      verify:
        if: >-
          ${{ github.ref == 'refs/heads/main' && (github.event_name != 'workflow_run' ||
          (github.event.workflow_run.event == 'push' && github.event.workflow_run.head_branch == 'main' &&
          github.event.workflow_run.head_repository.full_name == github.repository)) }}
        runs-on: ubuntu-latest
        steps: [{run: echo}]
      build:
        needs: verify
        runs-on: ubuntu-latest
        steps: [{run: echo}]
      deploy:
        needs: build
        if: DEPLOY_IF
        environment: production
        runs-on: ubuntu-latest
        steps: [{run: "echo ${{ secrets.SSH_PRIVATE_KEY }}"}]
      rollback:
        if: ROLLBACK_IF
        environment: production
        runs-on: ubuntu-latest
        steps: [{run: "echo ${{ secrets.SSH_PRIVATE_KEY }}"}]
    """

    def wr(self, deploy_if="${{ github.ref == 'refs/heads/main' }}",
           rollback_if="${{ github.event_name == 'workflow_dispatch' && inputs.rollback && github.ref == 'refs/heads/main' }}",
           drop_needs=False):
        t = self.WR.replace("DEPLOY_IF", '"%s"' % deploy_if).replace("ROLLBACK_IF", '"%s"' % rollback_if)
        if drop_needs:
            t = t.replace("        needs: build\n", "")
        return errs(t)

    def test_workflow_run_guarded_by_needs_chain_and_dispatch(self):
        self.assertEqual(self.wr(), [])

    def test_workflow_run_job_without_event_check(self):
        e = self.wr(drop_needs=True)
        self.assertTrue(any("deploy" in x and "workflow_run" in x for x in e), e)

    def test_workflow_run_rollback_without_dispatch_only(self):
        e = self.wr(rollback_if="${{ inputs.rollback && github.ref == 'refs/heads/main' }}")
        self.assertTrue(any("rollback" in x and "workflow_run" in x for x in e), e)

    def test_workflow_run_status_function_breaks_chain(self):
        e = self.wr(deploy_if="${{ always() && github.ref == 'refs/heads/main' }}")
        self.assertTrue(any("deploy" in x and "workflow_run" in x for x in e), e)

    def test_workflow_run_status_function_with_explicit_success(self):
        """Решение 1001: !cancelled() засчитывает зависимость, только если условие явно требует ее успеха."""
        ok = "${{ !cancelled() && github.ref == 'refs/heads/main' && needs.build.result == 'success' }}"
        self.assertEqual(self.wr(deploy_if=ok), [])
        for bad in (
            "${{ !cancelled() && github.ref == 'refs/heads/main' }}",
            "${{ !cancelled() && github.ref == 'refs/heads/main' && needs.build.result != 'success' }}",
            "${{ !cancelled() && github.ref == 'refs/heads/main' && !needs.build.result == 'success' }}",
            "${{ always() && github.ref == 'refs/heads/main' && !(needs.build.result == 'success') }}",
            "${{ !cancelled() && github.ref == 'refs/heads/main' && needs.other.result == 'success' }}",
            # хвост приемки «сломай» PR 1001: сравнение результата требования с чем-то еще
            "${{ !cancelled() && github.ref == 'refs/heads/main' && (needs.build.result == 'success') == false }}",
            "${{ !cancelled() && github.ref == 'refs/heads/main' && needs.build.result == 'success' == false }}",
            "${{ !cancelled() && github.ref == 'refs/heads/main' && format('{0}', needs.build.result == 'success') }}",
        ):
            e = self.wr(deploy_if=bad)
            self.assertTrue(any("deploy" in x and "workflow_run" in x for x in e), (bad, e))
        # || снимает требование (и запрещен правилом «только main»)
        e = self.wr(deploy_if="${{ !cancelled() && github.ref == 'refs/heads/main' && (needs.build.result == 'success' || inputs.x) }}")
        self.assertTrue(any("deploy" in x for x in e), e)
        # зависимость без своей охраны не засчитывается и при явном успехе
        e = self.wr(deploy_if=ok.replace("needs.build", "needs.verify"))
        self.assertTrue(any("deploy" in x and "workflow_run" in x for x in e), e)

    def test_workflow_run_negated_dispatch_is_not_guard(self):
        e = self.wr(rollback_if="${{ github.event_name != 'workflow_dispatch' && github.ref == 'refs/heads/main' }}")
        self.assertTrue(any("rollback" in x and "workflow_run" in x for x in e), e)

    def test_repository_workflows_pass(self):
        root = Path(__file__).resolve().parent.parent / ".github" / "workflows"
        self.assertEqual(c.main(["x", str(root)]), 0)

    def test_actions_pinned_by_sha(self):
        sha = "11d5960a326750d5838078e36cf38b85af677262"
        def step(ref):
            return errs(GOOD + f"  p:\n    runs-on: x\n    steps:\n      - uses: {ref}\n")
        for ok in (f"actions/checkout@{sha}", f"actions/checkout@{sha} # v4.4.0", f"actions/cache/save@{sha}", f"Actions/checkout@{sha}"):
            self.assertEqual(step(ok), [], ok)
        for bad in ("actions/checkout@v4", "actions/checkout@main", f"actions/checkout@{sha[:12]}", f"actions/checkout@{sha}0",
                    "actions/checkout", "docker://alpine:3", "./../x", "./.github/actions/x", "./.github/workflows/../x.yml", "''", "", "5"):
            self.assertTrue(any("нужен полный SHA" in x for x in step(bad)), bad)
        for bad in (f"evil/checkout@{sha}", f"actions-x/checkout@{sha}"):
            self.assertTrue(any("владелец не из" in x for x in step(bad)), bad)

    def test_reusable_workflow_pinned_by_sha(self):
        self.assertEqual(errs(GOOD + "  r:\n    uses: ./.github/workflows/x.yml\n"), [])
        e = errs(GOOD + "  r:\n    uses: a/b/.github/workflows/x.yml@main\n")
        self.assertTrue(any("нужен полный SHA" in x for x in e), e)


class PinsTest(unittest.TestCase):
    """П. 7 (#749) и п. 6 у шаблонов (#617)."""
    PIN = "mirror.gcr.io/library/caddy:2@sha256:" + "a" * 64

    def check(self, fn, *texts):
        with tempfile.TemporaryDirectory() as d:
            paths = []
            for i, text in enumerate(texts):
                paths.append(Path(d) / f"w{i}.yml")
                paths[-1].write_text(textwrap.dedent(text), encoding="utf-8")
            return fn(paths)

    def wf(self, image):
        return f"jobs:\n  a:\n    steps:\n      - run: docker run --rm {image} true\n"

    def test_images_need_tag_and_digest(self):
        self.assertEqual(self.check(c.check_images, self.wf(self.PIN), self.wf(f'"{self.PIN}"')), [])
        for bad in ("mirror.gcr.io/library/caddy:2", "mirror.gcr.io/library/caddy", self.PIN[:-1], self.PIN + "a",
                    "mirror.gcr.io/library/caddy@sha256:" + "a" * 64):
            self.assertEqual(len(self.check(c.check_images, self.wf(bad))), 1, bad)
        for box in ("services:\n      db:\n        image: postgres:18", "container: ubuntu:26.04",
                    "container:\n      image: ubuntu:26.04"):
            self.assertEqual(len(self.check(c.check_images, f"jobs:\n  a:\n    {box}\n")), 1, box)

    def test_one_digest_per_tag(self):
        other = self.PIN.replace("a" * 64, "b" * 64)
        errors = self.check(c.check_images, self.wf(self.PIN), self.wf(other))
        self.assertEqual(len(errors), 1)
        self.assertIn("разные дайджесты", errors[0])

    def test_templates_need_sha(self):
        def one(ref):
            return self.check(lambda p: c.check_template(p[0]), f"jobs:\n  a:\n    steps:\n      - uses: {ref}\n")
        self.assertEqual(one("actions/checkout@" + "1" * 40), [])
        self.assertTrue(one("actions/checkout@v4"))
        self.assertTrue(one("evil/checkout@" + "1" * 40))

    def test_main_checks_images_and_templates(self):
        def run(image, ref):
            with tempfile.TemporaryDirectory() as d, contextlib.chdir(d), contextlib.redirect_stdout(io.StringIO()):
                files = {".github/workflows/w.yml": self.wf(image), **{
                    p.replace("*", "t"): f"jobs:\n  a:\n    steps:\n      - uses: {ref}\n" for p in c.TEMPLATES}}
                for name, text in files.items():
                    Path(name).parent.mkdir(parents=True, exist_ok=True)
                    Path(name).write_text(text, encoding="utf-8")
                return c.main(["x"])
        sha = "actions/checkout@" + "1" * 40
        self.assertEqual(run(self.PIN, sha), 0)
        self.assertEqual(run("mirror.gcr.io/library/caddy:2", sha), 1)
        self.assertEqual(run(self.PIN, "actions/checkout@v4"), 1)

    def test_real_templates_are_pinned(self):
        root = Path(__file__).resolve().parent.parent
        found = [f for pattern in c.TEMPLATES for f in root.glob(pattern)]
        self.assertGreaterEqual(len(found), 5)
        self.assertEqual([e for f in found for e in c.check_template(f)], [])


if __name__ == "__main__":
    unittest.main()
