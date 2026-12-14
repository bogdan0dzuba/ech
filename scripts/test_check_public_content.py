import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import check_public_content as cpc


class Violations(unittest.TestCase):
    def test_public_client_and_rules_pass(self):
        self.assertEqual(cpc.violations([
            "content/quality.toml", "content/echo-ai/brief-public.md", "content/echo-ai/2026-12/01-a.md",
            "content/echo-ai/updates/google.json", "app/echo_api/brief.py", "app/tests/test_brief.py",
            "web/src/screens/Brief.tsx", "docs/CONTENT-REPO.md",
        ]), [])

    def test_external_client_in_content_blocks(self):
        for p in ["content/acme/brief-public.md", "content/acme/2026-12/01-a.md", "content/acme/plan.tsv",
                  "content/Echo-AI/brief-public.md", "content/echo-ai2/x.md"]:
            self.assertEqual(len(cpc.violations([p])), 1, p)

    def test_stray_files_in_content_root_block(self):
        for p in ["content/brief-public.md", "content/README.md", "content/echo-ai"]:
            self.assertEqual(len(cpc.violations([p])), 1, p)

    def test_client_files_outside_content_block(self):
        for p in ["pilot/brief-public.md", "docs/acme/brief.md", "tmp/prices-acme.tsv", "x/plan.tsv",
                  "x/site-pages.tsv", "x/BRIEF-public.MD", "pilot/out/prices.txt"]:
            self.assertEqual(len(cpc.violations([p])), 1, p)

    def test_article_layout_outside_content_blocks(self):
        for p in ["drafts/acme/2026-12/01-a.md", "pilot/out/2026-12/channels/01-a.tg.md", "Content/acme/2026-12/01-a.md",
                  "CONTENT/echo-ai/2026-12/01-a.md"]:
            self.assertEqual(len(cpc.violations([p])), 1, p)

    def test_made_up_fixtures_pass(self):
        self.assertEqual(cpc.violations(["site/test/fixtures/client-articles/2026-12/01-a.md",
                                         "app/tests/fixtures/x/2026-12/channels/01-a.tg.md", "docs/2026-12-plan.md"]), [])


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = {"PATH": os.environ.get("PATH", ""), "HOME": self.tmp.name}
        self.git = lambda *a: subprocess.run(["git", "-C", str(self.root), *a], check=True, capture_output=True, env=env)
        self.git("init", "-q")

    def run_cli(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = cpc.main(["x", str(self.root)])
        return rc, out.getvalue()

    def add(self, rel):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
        self.git("add", rel)

    def test_only_tracked_files_count(self):
        self.add("content/echo-ai/brief-public.md")
        (self.root / "content/acme").mkdir(parents=True)
        (self.root / "content/acme/brief-public.md").write_text("x", encoding="utf-8")  # не в индексе: не в PR
        self.assertEqual(self.run_cli()[0], 0)
        self.git("add", "content/acme/brief-public.md")
        rc, out = self.run_cli()
        self.assertEqual(rc, 1)
        self.assertIn("content/acme/brief-public.md", out)

    def test_not_a_git_repo_is_failure_not_pass(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stderr(io.StringIO()):
            env_dir = os.environ.get("GIT_CEILING_DIRECTORIES")
            os.environ["GIT_CEILING_DIRECTORIES"] = str(Path(d).parent)
            try:
                self.assertEqual(cpc.main(["x", d]), 2)
            finally:
                if env_dir is None:
                    os.environ.pop("GIT_CEILING_DIRECTORIES")
                else:
                    os.environ["GIT_CEILING_DIRECTORIES"] = env_dir

    def test_this_repo_is_clean(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cpc.main(["x"]), 0)


if __name__ == "__main__":
    unittest.main()
