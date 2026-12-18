"""Граница клиента для веток генерации `gen/<клиент>/<имя>` (check_gen_branch.py, решения 83, 130): новые статьи и их
картинки (Issue 806, решение 888), ничего больше."""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_gen_branch as g  # noqa: E402


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "commit.gpgsign=false", *args], capture_output=True, text=True, check=True)


@unittest.skipUnless(shutil.which("git"), "нужен git")
class GenBranch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        git(self.repo, "init", "-q", "-b", "main")
        self.put("content/c-1/brief-public.md", "бриф\n")
        self.put("content/c-1/2026-12/01-old.md", "x\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")
        git(self.repo, "checkout", "-q", "-b", "gen/c-1/batch")

    def put(self, rel, text="x\n"):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def check(self, branch="gen/c-1/batch"):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "gen")
        return g.check(self.repo, "main", branch)

    def test_new_article_and_its_media_pass(self):
        self.put("content/c-1/2026-12/02-nova.md")
        self.put("content/c-1/2026-12/02-nova.media/hero.png", "PNG")
        self.put("content/c-1/2026-12/02-nova.media/sxema-2.webp", "PNG")
        self.put("content/c-1/2026-12/channels/02-nova.tg.md")
        self.assertEqual(self.check(), [])

    def test_media_without_article_added_in_same_branch_fails(self):
        """Картинка к уже влитой статье или в каталоге без статьи (Ж1 приемки): рядом со статьей ветки, а не просто по шаблону."""
        self.put("content/c-1/2026-12/01-old.media/foto.webp", "PNG")           # статья 01-old.md уже в main
        self.put("content/c-1/2025-01/07-nothing.media/a.png", "PNG")           # статьи нет совсем
        bad = self.check()
        self.assertEqual(len(bad), 2, bad)
        self.assertTrue(all("без статьи" in b for b in bad), bad)

    def test_media_of_article_added_in_same_branch_passes_only_for_its_own_stem(self):
        self.put("content/c-1/2026-12/02-nova.md")
        self.put("content/c-1/2026-12/02-nova.media/hero.png", "PNG")
        self.put("content/c-1/2026-12/03-other.media/hero.png", "PNG")
        bad = self.check()
        self.assertEqual(len(bad), 1, bad)
        self.assertIn("03-other.media", bad[0])

    def test_media_outside_own_client_month_or_article_slug_fail(self):
        for rel in ("content/c-2/2026-12/02-nova.media/hero.png",           # другой клиент
                    "content/c-1/2026-12/nova.media/hero.png",               # основа без NN-
                    "content/c-1/2026/02-nova.media/hero.png",               # не месяц
                    "content/c-1/2026-12/channels/02-nova.media/hero.png",   # внутри channels
                    "content/c-1/2026-12/02-nova.media/sub/hero.png",        # вложенный каталог
                    "content/c-1/2026-12/02-nova.media/Hero.png",            # заглавная
                    "content/c-1/2026-12/02-nova.media/hero.svg",            # SVG запрещен
                    "content/c-1/2026-12/02-nova.media/hero.gif",
                    "content/c-1/2026-12/02-nova.media/hero.png.exe"):
            self.put(rel, "PNG")
        bad = self.check()
        self.assertEqual(len(bad), 9, bad)

    def test_changing_or_deleting_existing_media_fail_and_symlink_fails(self):
        self.put("content/c-1/2026-12/01-old.media/hero.png", "PNG")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "уже влито")
        git(self.repo, "checkout", "-q", "main")
        git(self.repo, "merge", "-q", "gen/c-1/batch")
        git(self.repo, "checkout", "-q", "-b", "gen/c-1/next")
        self.put("content/c-1/2026-12/01-old.media/hero.png", "PNG2")
        self.assertTrue(any(b.startswith("M ") for b in self.check("gen/c-1/next")))
        git(self.repo, "reset", "-q", "--hard", "main")
        (self.repo / "content/c-1/2026-12/01-old.media/hero.png").unlink()
        self.assertTrue(any(b.startswith("D ") for b in self.check("gen/c-1/next")))
        git(self.repo, "reset", "-q", "--hard", "main")
        import os
        os.symlink("/etc/passwd", self.repo / "content/c-1/2026-12/03-b.md")
        self.assertTrue(any("120000" in b for b in self.check("gen/c-1/next")))

    def test_not_gen_branch_is_not_checked(self):
        self.put("content/c-2/2026-12/02-nova.media/hero.svg", "x")
        self.assertEqual(self.check("plan/c-1/x"), [])


if __name__ == "__main__":
    unittest.main()
