import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import check_public_content as cpc

ROOT = Path(__file__).resolve().parent.parent


def bad(p, mode="100644"):
    return bool(cpc.violations([(p, mode)]))


class Names(unittest.TestCase):
    def test_public_client_and_code_pass(self):
        ok = ["content/quality.toml", "content/echo-ai/brief-public.md", "content/echo-ai/2026-12/01-a.md",
              "content/echo-ai/2026-12/channels/01-a.tg.md", "content/echo-ai/plan.tsv", "content/echo-ai/prices.tsv",
              "content/echo-ai/site-pages.tsv", "content/echo-ai/updates/README.md",
              "content/echo-ai/updates/records/google/2026-03-core.json", "content/echo-ai/drafts/gemini-1.md",
              "content/echo-ai/drafts/results.json", "content/echo-ai/blog/01-geo.md",
              "content/echo-ai/updates/README.md", "content/echo-ai/updates/taxonomy.json",
              "content/echo-ai/updates/guides/method.md", "app/echo_api/pricing.py", "web/src/brief-fields.test.ts",
              "app/echo_api/brief.py", "app/tests/test_brief.py",
              "app/migrations/versions/0004_brief.py", "web/src/screens/Brief.tsx", "web/src/brief-fields.ts",
              "docs/CONTENT-REPO.md", "docs/CONTENT-PLAN-echo-ai.md", "app/tests/fixtures/brief-public.md",
              "site/test/fixtures/client-articles/2026-12/01-a.md", "web/src/__fixtures__/2026-12/01-a.md"]
        self.assertEqual(cpc.violations(ok), [])

    def test_external_client_in_content_blocks(self):
        for p in ["content/acme/brief-public.md", "content/acme/2026-12/01-a.md", "content/acme/plan.tsv",
                  "content/Echo-AI/brief-public.md", "content/echo-ai2/x.md", "Content/acme/2026-12/01-a.md",
                  "CONTENT/echo-ai/2026-12/01-a.md", "content/brief-public.md", "content/README.md", "content/echo-ai"]:
            self.assertTrue(bad(p), p)

    def test_inside_public_client_only_known_layout(self):
        # приемка «сломай» 350, п. 4: чужой клиент, вложенный в каталог публичного
        for p in ["content/echo-ai/brief-acme.md", "content/echo-ai/prices-acme.tsv", "content/echo-ai/acme/brief-public.md",
                  "content/echo-ai/acme/2026-12/01-x.md", "content/echo-ai/acme/plan.tsv", "content/echo-ai/notes.md",
                  "content/echo-ai/drafts/acme/01.md", "content/echo-ai/drafts/brief-acme.md",
                  "content/echo-ai/updates/brief-acme.md", "content/echo-ai/2026-12/prices-acme.md",
                  "content/echo-ai/2026-12/01-a.html", "content/echo-ai/prices.csv",
                  "content/echo-ai/updates/acme/2026-12/01-slug.md", "content/echo-ai/updates/records/acme/x.md",
                  "content/echo-ai/updates/guides/acme/brief.md", "content/echo-ai/blog/brief-acme.md",
                  "content/echo-ai/blog/acme/01.md"]:
            self.assertTrue(bad(p), p)

    def test_client_names_outside_content_block(self):
        # приемка «сломай» 350, п. 3: любое расширение и имя в любом месте файла
        for p in ["pilot/brief-public.md", "docs/acme/brief.md", "tmp/prices-acme.tsv", "x/plan.tsv", "x/site-pages.tsv",
                  "x/queries-yandex.tsv", "x/topic-phrases.txt", "x/BRIEF-public.MD", "pilot/acme/prices.csv", "pilot/acme/prices.json", "pilot/acme/prices.xlsx",
                  "pilot/acme/prices", "tmp/acme-brief.md", "tmp/acme_prices.tsv", "tmp/acme-plan.tsv",
                  "tmp/brief-public.txt", "tmp/brief-public.pdf", "tmp/brief.markdown", "tmp/бриф-acme.md", "tmp/цены.tsv",
                  "docs/BRIEF.md", "docs/PRICES.md",
                  # приемка «сломай» PR 350 на 96ef2dc, п. 4
                  "x/price-list.csv", "x/pricelist.xlsx", "x/pricing.md", "x/price.json", "x/тарифы.xlsx",
                  "x/расценки.csv", "x/анкета.docx", "x/acme-brief.md.bak", "x/acme-brief.md~", "x/brief.zip",
                  "x/brief.7z", "x/prices.png", "x/brief.jpg", "x/brief.eml", "x/brief.xml", "x/brief.mdx",
                  "x/цены-acme.md", "x/цена.txt", "x/tarif.pdf"]:
            self.assertTrue(bad(p), p)

    def test_article_layout_and_generated_output_outside_content_block(self):
        for p in ["drafts/acme/2026-12/01-a.md", "drafts/acme/2026-12/01-slug.html", "drafts/acme/2026-12/01.markdown",
                  "pilot/out/2026-12/channels/01-a.tg.md", "pilot-out/01-acme-slug.md", "pilot-out/results.json",
                  "pilot/out/report.md"]:
            self.assertTrue(bad(p), p)

    def test_known_docs_exact_path_only(self):
        self.assertFalse(bad("docs/reviews/ARCHITECTURE-AUDIT-BRIEF.md"))
        for p in ["docs/reviews/ARCHITECTURE-AUDIT-BRIEF.md.bak", "docs/ARCHITECTURE-AUDIT-BRIEF.md",
                  "x/docs/reviews/ARCHITECTURE-AUDIT-BRIEF.md", "docs/reviews/architecture-audit-brief.md"]:
            self.assertTrue(bad(p), p)

    def test_nfd_form_does_not_bypass(self):
        import unicodedata
        self.assertTrue(bad(unicodedata.normalize("NFD", "x/прайс-acme.md")))
        self.assertTrue(bad(unicodedata.normalize("NFD", "content/echo-ai/updates/брифы.md")))

    def test_russian_word_needs_boundary(self):
        # «цен» внутри другого слова (оценка, сцена) не бриф и не цены
        self.assertEqual(cpc.violations(["x/оценка.md", "x/сцена.md", "x/оценить.txt"]), [])

    def test_fixture_exemption_only_at_known_roots(self):
        # приемка «сломай» PR 350 на 96ef2dc, п. 3
        for p in ["docs/clients/acme/tests/fixtures/brief-acme.md", "pilot-out/tests/fixtures/01-acme.md",
                  "pilot/acme/tests/fixtures/2026-12/01-real.md", "x/test/fixtures/acme/2026-12/channels/01.tg.md"]:
            self.assertTrue(bad(p), p)

    def test_links_and_submodules_in_content_block(self):
        self.assertTrue(bad("content/echo-ai/2026-12/01-x.md", "120000"))
        self.assertTrue(bad("content/echo-ai/updates", "160000"))
        self.assertFalse(bad("site/node_link", "120000"))

    def test_known_limits_are_documented_not_hidden(self):
        # шаблоны имен не ловят: статью без каталога месяца и гомоглифы (docs/CONTENT-REPO.md, раздел 1)
        self.assertFalse(bad("drafts/acme/01-slug.md"))
        self.assertFalse(bad("сontent/acme/notes.md"))


class Git(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = {"PATH": os.environ.get("PATH", ""), "HOME": self.tmp.name, "GIT_AUTHOR_NAME": "t",
               "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        self.git = lambda *a: subprocess.run(["git", "-C", str(self.root), *a], check=True, capture_output=True, env=env)
        self.git("init", "-q", "-b", "main")
        self.add("README")
        self.git("commit", "-qm", "base")
        self.git("checkout", "-qb", "pr")

    def add(self, rel, text="x"):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        self.git("add", rel)

    def cli(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            rc = cpc.main([*args, str(self.root)])
        return rc, out.getvalue()

    def test_only_tracked_files_count(self):
        self.add("content/echo-ai/brief-public.md")
        (self.root / "content/acme").mkdir(parents=True)
        (self.root / "content/acme/brief-public.md").write_text("x", encoding="utf-8")  # не в индексе: не в PR
        self.assertEqual(self.cli()[0], 0)
        self.git("add", "content/acme/brief-public.md")
        rc, out = self.cli()
        self.assertEqual(rc, 1)
        self.assertIn("content/acme/brief-public.md", out)

    def test_file_added_and_removed_in_pr_commits_is_caught(self):
        # приемка «сломай» 350, п. 2: итоговое дерево чистое, но коммит 1 при merge или rebase попадет в main
        self.add("content/acme/brief-public.md", "выдуманный бриф")
        self.git("commit", "-qm", "add")
        self.git("rm", "-q", "-r", "content/acme")
        self.git("commit", "-qm", "rm")
        self.assertEqual(self.cli()[0], 0)  # без --commits видно только дерево
        rc, out = self.cli("--commits", "main")
        self.assertEqual(rc, 1, out)
        self.assertIn("content/acme/brief-public.md", out)
        self.assertIn("в истории коммитов PR", out)

    def test_rename_away_is_caught(self):
        self.add("content/acme/plan.tsv")
        self.git("commit", "-qm", "add")
        self.git("mv", "content/acme/plan.tsv", "notes.txt")
        self.git("commit", "-qm", "mv")
        self.assertEqual(self.cli("--commits", "main")[0], 1)

    def test_symlink_in_history_is_caught(self):
        (self.root / "content/echo-ai/2026-12").mkdir(parents=True)
        os.symlink("../../../../content/acme/2026-12/01-x.md", self.root / "content/echo-ai/2026-12/01-x.md")
        self.git("add", "content")
        rc, out = self.cli()
        self.assertEqual(rc, 1)
        self.assertIn("символическая ссылка", out)
        self.git("commit", "-qm", "link")
        self.git("rm", "-q", "content/echo-ai/2026-12/01-x.md")
        self.git("commit", "-qm", "rm")
        self.assertEqual(self.cli("--commits", "main")[0], 1)

    def test_file_added_in_merge_commit_is_caught(self):
        # приемка «сломай» PR 350 на 96ef2dc, блок: при разрешении конфликта слияния git add -A захватил бриф,
        # следующий коммит его удалил; без git log -m строк у коммита слияния нет
        self.add("docs/x.md", "pr")
        self.git("commit", "-qm", "pr side")
        self.git("checkout", "-q", "main")
        self.add("docs/y.md", "main")
        self.git("commit", "-qm", "main side")
        self.git("checkout", "-q", "pr")
        self.git("merge", "-q", "--no-commit", "main")
        self.add("content/acme/brief-public.md", "выдуманный бриф")
        self.git("commit", "-qm", "merge main")
        self.git("rm", "-q", "content/acme/brief-public.md")
        self.git("commit", "-qm", "rm")
        self.assertEqual(self.cli()[0], 0)
        rc, out = self.cli("--commits", "main")
        self.assertEqual(rc, 1, out)
        self.assertIn("content/acme/brief-public.md", out)
        for fmt in ("combined", "dense-combined", "first-parent"):  # настройка log.diffMerges не влияет на проверку
            self.git("config", "log.diffMerges", fmt)
            self.assertEqual(self.cli("--commits", "main")[0], 1, fmt)

    def test_clean_pr_with_merge_commit_passes(self):
        self.add("docs/x.md")
        self.git("commit", "-qm", "doc")
        self.git("checkout", "-q", "main")
        self.add("site/y.md")
        self.git("commit", "-qm", "main moved")
        self.git("checkout", "-q", "pr")
        self.git("merge", "-q", "--no-edit", "main")
        rc, out = self.cli("--commits", "main")
        self.assertEqual(rc, 0, out)

    def test_bad_base_is_failure_not_pass(self):
        self.assertEqual(self.cli("--commits", "nope")[0], 2)

    def test_not_a_git_repo_is_failure_not_pass(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stderr(io.StringIO()):
            old = os.environ.get("GIT_CEILING_DIRECTORIES")
            os.environ["GIT_CEILING_DIRECTORIES"] = str(Path(d).parent)
            try:
                self.assertEqual(cpc.main([d]), 2)
            finally:
                if old is None:
                    os.environ.pop("GIT_CEILING_DIRECTORIES")
                else:
                    os.environ["GIT_CEILING_DIRECTORIES"] = old

    def test_this_repo_is_clean(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cpc.main([]), 0)


class ReleaseFilter(unittest.TestCase):
    """deploy.yml кладет в публичный релиз только статьи клиентов из PUBLIC_CLIENTS (защита в глубину)."""

    def test_deploy_find_names_only_public_clients(self):
        text = (ROOT / ".github/workflows/deploy.yml").read_text(encoding="utf-8")
        finds = [l for l in text.splitlines() if "find content" in l and "-regex" in l]
        self.assertEqual(len(finds), 1, finds)
        self.assertIn("'content/(" + "|".join(sorted(cpc.PUBLIC_CLIENTS)) + ")/[0-9]{4}", finds[0])


if __name__ == "__main__":
    unittest.main()
