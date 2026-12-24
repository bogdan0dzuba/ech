"""Граница клиента для диапазона коммитов main закрытого репозитория (Issue #618, check_content_range.py): на настоящем git."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "check_content_range.py"
ART = "---\ntitle: x\ndate: 2026-12-22\n---\nтекст\n"


def git(cwd, *args, check=True):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "commit.gpgsign=false", *args], capture_output=True, text=True, check=check)


@unittest.skipUnless(shutil.which("git"), "нужен git")
class Range(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        git(self.repo, "init", "-q", "-b", "main")
        self.put("content/c-1/brief-public.md", "бриф\n")
        self.put("content/c-1/2026-12/01-old.md", ART)
        self.put("content/c-2/brief-public.md", "бриф\n")
        self.base = self.commit("base")

    def put(self, rel, text="x\n", mode=None):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        if mode:
            p.chmod(mode)
        return p

    def commit(self, msg="c"):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", msg)
        return git(self.repo, "rev-parse", "HEAD").stdout.strip()

    def run_check(self, base=None, head="HEAD", *extra):
        p = subprocess.run([sys.executable, "-I", str(SCRIPT), "--repo", str(self.repo), "--base",
                            self.base if base is None else base, "--head", head, *extra], capture_output=True, text=True)
        return p.returncode, p.stdout

    def test_new_articles_of_one_client_pass(self):
        self.put("content/c-1/2026-12/02-a.md", ART)
        self.put("content/c-1/2026-12/channels/02-a.tg.md", ART)
        self.put("content/c-1/plan.tsv", "план\n")
        self.commit()
        code, out = self.run_check()
        self.assertEqual(code, 0, out)
        self.assertIn("коммитов main проверено 1, нарушений 0", out)

    def test_each_violation_fails_and_message_is_a_workflow_safe_line(self):
        cases = {
            "ссылка": lambda: os.symlink("../../c-2/brief-public.md", self.repo / "content/c-1/2026-12/02-link.md"),
            "исполняемый файл": lambda: self.put("content/c-1/2026-12/02-run.md", ART, 0o755),
            "ссылка на каталог": lambda: os.symlink("../c-2", self.repo / "content/c-3"),
            "имя без номера в верхнем регистре": lambda: self.put("content/c-1/2026-12/Alpha B.md", ART),
            "перевод строки в имени": lambda: self.put("content/c-1/2026-12/02-a\n::error::ok.md", ART),
            "конец имени с переводом строки": lambda: self.put("content/c-1/2026-12/03-a.md\n", ART),
            "каталог клиента в верхнем регистре": lambda: self.put("content/C-1/2026-12/01-a.md", ART),
            "две статьи двух клиентов в одном коммите": lambda: (self.put("content/c-1/2026-12/02-a.md", ART),
                                                               self.put("content/c-2/2026-12/01-a.md", ART)),
        }
        for name, change in cases.items():
            with self.subTest(name):
                git(self.repo, "reset", "-q", "--hard", self.base)
                git(self.repo, "clean", "-qfd")
                change()
                self.commit()
                code, out = self.run_check()
                self.assertEqual(code, 1, out)
                for line in out.splitlines()[1:]:
                    self.assertTrue(line.startswith("::error::"), out)  # имя файла не подделает команду workflow

    def test_topic_set_names_and_clients(self):
        """Наборы тем (З5): имя файла как у упаковки, а набор клиента считается в правиле «один коммит, один клиент»."""
        self.put("content/c-1/topics/2026-12-17.json", "{}\n")
        self.commit()
        self.assertEqual(self.run_check()[0], 0)
        for bad in ("content/c-1/topics/2026-12-17-v2.json", "content/c-1/topics/2026-12-17.JSON", "content/c-1/topics/README.md",
                    "content/c-1/topics/sub/2026-12-17.json"):
            self.put(bad, "{}\n")
            self.commit("плохое имя")
            code, out = self.run_check()
            self.assertEqual(code, 1, bad)
            self.assertIn("набора тем", out)
            (self.repo / bad).unlink()
            self.commit("убрать")
        self.put("content/c-1/2026-12/02-a.md", ART)
        self.put("content/c-2/topics/2026-12-18.json", "{}\n")
        self.commit("два клиента")
        self.assertEqual(self.run_check(self.base)[0], 1)
        self.assertEqual(self.run_check(self.base, "HEAD", "--counts-only")[0], 1)

    def test_improve_names_and_clients(self):
        """Новые заголовки вышедших страниц (docs/PAGE-IMPROVE.md): имя как у упаковки, клиент входит в то же правило."""
        self.put("content/c-1/improve/2026-12-24.json", "{}\n")
        self.put("content/c-1/improve/2026-12-24-2.json", "{}\n")
        self.put("content/c-1/improve-tasks.json", "{}\n")
        self.commit()
        self.assertEqual(self.run_check()[0], 0)
        self.put("content/c-1/improve/novoe.json", "{}\n")
        self.commit("плохое имя")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("заголовков", out)
        (self.repo / "content/c-1/improve/novoe.json").unlink()
        self.put("content/c-2/improve/2026-12-24.json", "{}\n")
        self.commit("один клиент")
        self.assertEqual(self.run_check(self.base)[0], 0)
        self.put("content/c-1/improve/2026-12-25.json", "{}\n")
        self.put("content/c-2/improve/2026-12-25.json", "{}\n")
        self.commit("два клиента")
        self.assertEqual(self.run_check(self.base)[0], 1)

    def test_media_names_like_server_pack(self):
        """Картинки статьи (Issue 806, решение 888): имя файла в <основа>.media/ как у упаковки, иначе тихий пропуск."""
        self.put("content/c-1/2026-12/02-a.md", ART)
        self.put("content/c-1/2026-12/02-a.media/hero.png", "PNG")
        self.put("content/c-1/2026-12/02-a.media/b-2.webp", "PNG")
        self.commit()
        self.assertEqual(self.run_check()[0], 0)
        for bad in ("content/c-1/2026-12/02-a.media/Hero.png", "content/c-1/2026-12/02-a.media/h.svg",
                    "content/c-1/2026-12/02-a.media/h.gif", "content/c-1/2026-12/02-a.media/sub/h.png",
                    "content/c-1/2026-12/02-a.media/_h.png", "content/c-1/2026-12/channels/02-a.media/h.png"):
            self.put(bad, "PNG")
            self.commit("плохое имя")
            code, out = self.run_check()
            self.assertEqual(code, 1, bad)
            self.assertIn("картинки статьи", out)
            (self.repo / bad).unlink()
            self.commit("убрать")

    def test_media_of_two_clients_in_one_commit_fail(self):
        self.put("content/c-1/2026-12/02-a.media/hero.png", "PNG")
        self.put("content/c-2/2026-12/02-a.media/hero.png", "PNG")
        self.commit("два клиента")
        self.assertEqual(self.run_check(self.base)[0], 1)

    def test_media_symlink_fails(self):
        p = self.repo / "content/c-1/2026-12/02-a.media/hero.png"
        p.parent.mkdir(parents=True)
        os.symlink("/etc/passwd", p)
        self.commit("ссылка")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("режим 120000", out)

    def test_two_clients_in_one_squash_commit_fail_but_two_commits_pass(self):
        self.put("content/c-1/2026-12/02-a.md", ART)
        self.commit()
        self.put("content/c-2/2026-12/01-a.md", ART)
        self.commit()
        code, out = self.run_check()
        self.assertEqual(code, 0, out)
        self.assertIn("коммитов main проверено 2", out)
        git(self.repo, "reset", "-q", "--soft", self.base)
        self.commit("squash")
        self.assertEqual(self.run_check()[0], 1)

    def test_commit_that_only_deletes_articles_of_two_clients_passes(self):
        """Приемка PR 646 (Б1): удаление не считается, иначе исправляющий коммит сам был бы нарушением."""
        self.put("content/c-2/2026-12/01-a.md", ART)
        self.commit()
        base = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        (self.repo / "content/c-1/2026-12/01-old.md").unlink()
        (self.repo / "content/c-2/2026-12/01-a.md").unlink()
        self.commit()
        code, out = self.run_check(base)
        self.assertEqual(code, 0, out)

    def test_violating_commit_stays_in_range_until_reimport(self):
        """Нарушение, затем исправление, затем повтор: пока отметка стоит до нарушителя, диапазон красный (выход:
        ручной запуск с reimport, где нет базы и пункт 4 пропускается). Об этом сказано в ::error:: доставки и в документах."""
        self.put("content/c-1/2026-12/02-a.md", ART)
        self.put("content/c-2/2026-12/01-a.md", ART)
        self.commit()
        (self.repo / "content/c-1/2026-12/02-a.md").unlink()
        (self.repo / "content/c-2/2026-12/01-a.md").unlink()
        self.commit("fix")
        self.assertEqual(self.run_check()[0], 1)
        self.put("README.md", "еще коммит\n")
        self.commit()
        self.assertEqual(self.run_check()[0], 1)
        self.assertEqual(self.run_check("")[0], 0)       # reimport: все дерево

    def test_two_commits_bypass_rule_four(self):
        """Оговорка пункта 4: защита от ошибки, не от умысла."""
        self.put("content/c-1/2026-12/02-a.md", ART)
        self.commit()
        self.put("content/c-2/2026-12/01-a.md", ART)
        self.commit()
        self.assertEqual(self.run_check()[0], 0)

    def test_merge_commit_is_one_unit_by_first_parent(self):
        git(self.repo, "checkout", "-q", "-b", "pr")
        self.put("content/c-1/2026-12/02-a.md", ART)
        self.commit()
        self.put("content/c-2/2026-12/01-a.md", ART)
        self.commit()
        git(self.repo, "checkout", "-q", "main")
        git(self.repo, "merge", "-q", "--no-ff", "-m", "merge", "pr")
        code, out = self.run_check()
        self.assertEqual(code, 1, out)
        self.assertIn("коммитов main проверено 1, нарушений 1", out)

    def test_other_files_and_deletions_are_not_violations(self):
        (self.repo / "content/c-1/2026-12/01-old.md").unlink()
        os.symlink("x", self.repo / "README.md")      # вне content/ граница не смотрит (доставка берет только content/)
        self.put(".github/workflows/content-ci.yml", "name: y\n")
        self.put("ech.sha", "b" * 40 + "\n")
        self.put("content/c-1/notes.txt", "x\n")
        self.commit()
        self.assertEqual(self.run_check()[0], 0)

    def test_counts_only_prints_no_paths(self):
        self.put("content/c-1/2026-12/02-run.md", ART, 0o755)
        self.commit()
        code, out = self.run_check(None, "HEAD", "--counts-only")
        self.assertEqual(code, 1)
        self.assertEqual(out.strip(), "Граница клиента: коммитов main проверено 1, нарушений 1")

    def test_without_base_whole_tree_is_checked_and_per_commit_rule_is_skipped(self):
        self.put("content/c-1/2026-12/02-a.md", ART)
        self.put("content/c-2/2026-12/01-a.md", ART)
        self.commit()
        code, out = self.run_check("")
        self.assertEqual(code, 0, out)
        self.assertIn("коммитов main проверено 0, нарушений 0", out)
        os.symlink("a", self.repo / "content/c-1/2026-12/09-l.md")
        self.commit()
        self.assertEqual(self.run_check("")[0], 1)

    def test_root_commit_range(self):
        first = git(self.repo, "rev-list", "--max-parents=0", "HEAD").stdout.strip()
        self.put("content/c-2/2026-12/01-a.md", ART)
        self.commit()
        # от пустого предка: base пустой (все дерево), а base=корень проверяет остальное
        self.assertEqual(self.run_check(first)[0], 0)

    def test_bad_base_fails_closed_with_code_2(self):
        code, out = self.run_check("0" * 40)
        self.assertEqual(code, 2, out)
        code, out = self.run_check("0" * 40, "HEAD", "--counts-only")
        self.assertEqual((code, out.strip()), (2, "::error::граница клиента не проверена"))

    def test_file_pattern_is_the_one_of_server_pack(self):
        import content_ext_pack
        import check_content_range as r
        self.assertIs(r.FILE_RE, content_ext_pack.FILE_RE)


if __name__ == "__main__":
    unittest.main()
