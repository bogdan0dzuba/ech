import contextlib
import io
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import merged_branches as mb

NOW = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)
OLD, FRESH = "2026-12-26T12:00:00Z", "2026-12-26T12:00:01Z"
LONG_AGO = "2026-01-01T00:00:00Z"  # main() берет настоящие часы
A, B = "a" * 40, "b" * 40


def pull(name="claude/x", sha=A, merged=OLD, state="closed", base="main", number=1, repo=mb.REPO):
    return {"number": number, "state": state, "merged_at": merged, "base": {"ref": base},
            "head": {"ref": name, "sha": sha, "repo": repo and {"full_name": repo}}}


class ChooseTest(unittest.TestCase):
    def names(self, heads, *pulls):
        return [n for n, _, _ in mb.choose(heads, list(pulls), NOW)]

    def test_merged_branch_goes(self):
        self.assertEqual(mb.choose({"claude/x": A}, [pull()], NOW), [("claude/x", A, 1)])

    def test_kept(self):
        cases = {
            "работа после слияния": ({"claude/x": B}, [pull()]),
            "PR закрыт без слияния": ({"claude/x": A}, [pull(merged=None)]),
            "PR нет": ({"claude/x": A}, []),
            "слит меньше двух суток назад": ({"claude/x": A}, [pull(merged=FRESH)]),
            "слит не в main": ({"claude/x": A}, [pull(base="codex/y")]),
            "ветки уже нет": ({}, [pull()]),
            "чужой репозиторий": ({"claude/x": A}, [pull(repo="other/ech")]),
            "репозиторий ветки удален": ({"claude/x": A}, [pull(repo=None)]),
            "main": ({"main": A}, [pull("main")]),
            "незнакомое имя": ({"release": A}, [pull("release")]),
            "лишние знаки в имени": ({"claude/x:main": A}, [pull("claude/x:main")]),
            "из ветки открыт новый PR": ({"claude/x": A}, [pull(), pull(merged=None, state="open", number=2)]),
            "на ветке стоит открытый PR": ({"claude/x": A}, [pull(), pull("codex/z", B, None, "open", "claude/x", 2)]),
        }
        for why, (heads, pulls) in cases.items():
            with self.subTest(why):
                self.assertEqual(self.names(heads, *pulls), [])

    def test_reused_branch_goes_by_its_last_merged_head(self):
        self.assertEqual(self.names({"claude/x": B}, pull(), pull(sha=B, number=2)), ["claude/x"])
        self.assertEqual(self.names({"claude/x": B}, pull(), pull(sha=B, number=2, merged=FRESH)), [])


class DeleteTest(unittest.TestCase):
    """Настоящий git на локальном репозитории вместо GitHub."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.remote, work = Path(tmp.name, "remote.git"), Path(tmp.name, "work")
        self.git("init", "-q", "--bare", self.remote)
        self.git("init", "-q", "-b", "main", work)
        self.work = work
        for n in ("main", "claude/x", "claude/y"):
            self.commit(n)
        patch = mock.patch.object(mb, "URL", str(self.remote))
        patch.start()
        self.addCleanup(patch.stop)

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *map(str, args)], cwd=cwd, check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, branch):
        self.git("commit", "-q", "--allow-empty", "-m", branch, cwd=self.work)
        self.git("push", "-q", self.remote, f"HEAD:refs/heads/{branch}", cwd=self.work)

    def run_main(self, pulls, *argv):
        out = io.StringIO()
        with mock.patch.object(mb, "read_pulls", pulls), contextlib.redirect_stdout(out):
            code = mb.main(list(argv))
        return code, out.getvalue()

    def test_list_only_by_default(self):
        x = mb.read_heads()["claude/x"]
        code, out = self.run_main(lambda: [pull(merged=LONG_AGO, sha=x)])
        self.assertEqual((code, len(mb.read_heads())), (0, 3))
        self.assertIn(f"claude/x {x} PR 1", out)

    def test_deletes_only_chosen(self):
        x = mb.read_heads()["claude/x"]
        code, out = self.run_main(lambda: [pull(merged=LONG_AGO, sha=x)], "--delete")
        self.assertEqual((code, sorted(mb.read_heads())), (0, ["claude/y", "main"]))
        self.assertIn("Удалено 1, осталось веток 2", out)

    def test_commit_after_choice_keeps_branch_and_others_go(self):
        heads = mb.read_heads()

        def late():
            self.commit("claude/x")  # пуш между чтением и удалением
            return [pull(merged=LONG_AGO, sha=heads["claude/x"]), pull("claude/y", heads["claude/y"], LONG_AGO, number=2)]
        code, out = self.run_main(late, "--delete")
        self.assertEqual((code, sorted(mb.read_heads())), (0, ["claude/x", "main"]))
        self.assertIn("Удалено 1,", out)

    def test_refusal_is_an_error(self):
        x = mb.read_heads()["claude/x"]
        self.git("config", "receive.denyDeletes", "true", cwd=self.remote)
        code, out = self.run_main(lambda: [pull(merged=LONG_AGO, sha=x)], "--delete")
        self.assertEqual(code, 1)
        self.assertIn("::error::не удалены: claude/x", out)


if __name__ == "__main__":
    unittest.main()
