import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import merged_branches as mb

NOW = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)
OLD, FRESH = "2026-12-26T12:00:00Z", "2026-12-26T12:00:01Z"
LONG_AGO = "2026-01-01T00:00:00Z"  # main() берет настоящие часы
A, B = "a" * 40, "b" * 40


def pull(name="claude/x", sha=A, merged=OLD, state="closed", base="main", number=1, repo=mb.REPO, updated=OLD):
    return {"number": number, "state": state, "merged_at": merged, "updated_at": updated, "base": {"ref": base},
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


class IdleTest(unittest.TestCase):
    def idle(self, heads, *pulls, days=7, skip=()):
        return mb.idle(heads, list(pulls), dict.fromkeys(heads.values(), NOW - timedelta(days=days)), NOW, skip)

    def test_copy_is_pr_only_when_heads_match(self):
        cases = {"нет PR": ([], None), "PR закрыт": ([pull(merged=None)], 1), "после PR есть коммиты": ([pull(sha=B)], None),
                 "PR слит не в main": ([pull(base="codex/y")], 1), "PR из чужого репозитория": ([pull(merged=None, repo="other/ech")], None)}
        for why, (pulls, number) in cases.items():
            with self.subTest(why):
                self.assertEqual([b[:3] for b in self.idle({"claude/x": A}, *pulls)], [("claude/x", A, number)])

    def test_not_idle(self):
        cases = {"main": ({"main": A}, []), "незнакомое имя": ({"release": A}, []), "лишние знаки": ({"claude/x:main": A}, []),
                 "открыт PR": ({"claude/x": B}, [pull(merged=None, state="open")]),
                 "на ветке стоит PR": ({"claude/x": A}, [pull("codex/z", B, None, "open", "claude/x")]),
                 "слит недавно": ({"claude/x": A}, [pull(merged=FRESH)])}
        for why, (heads, pulls) in cases.items():
            with self.subTest(why):
                self.assertEqual(self.idle(heads, *pulls), [])
        self.assertEqual(self.idle({"claude/x": A}, skip={"claude/x"}), [])
        self.assertEqual(self.idle({"claude/x": A}, days=1.99), [])
        self.assertEqual(mb.idle({"claude/x": A}, [], {}, NOW), [], "дата неизвестна")

    def test_goes_after_seven_days(self):
        for days, count in ((7, 1), (6.99, 0)):
            self.assertEqual(len(mb.gone(self.idle({"claude/x": A}, days=days), NOW)), count)

    def test_report(self):
        text = mb.report(self.idle({"claude/x": A, "codex/y": B}, pull("codex/y", B, None, number=5), days=3),
                         [pull(state="open", number=8), pull(state="open", number=9, updated=FRESH), pull(number=7)], NOW)
        self.assertIn("- `claude/x`, без PR, последний коммит 25.12, уйдет после 01.01", text)
        self.assertIn("- `codex/y`, PR #5,", text)
        self.assertIn("- #8, последнее движение 26.12", text)
        self.assertNotIn("#9", text)
        self.assertNotIn("#7", text)
        self.assertEqual(mb.report([], [], NOW).count("Нет."), 2)


class ReadPullsTest(unittest.TestCase):
    def test_all_pages(self):
        pages = {1: list(range(100)), 2: list(range(100, 200)), 3: [200]}

        def gh(cmd, **_):
            return subprocess.CompletedProcess(cmd, 0, json.dumps(pages[int(cmd[2].rsplit("=", 1)[1])]))
        with mock.patch.object(mb.subprocess, "run", gh):
            self.assertEqual(mb.read_pulls(), list(range(201)))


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
        self.reports = []
        for target in (mock.patch.object(mb, "write_report", self.reports.append), contextlib.chdir(work)):
            target.__enter__()
            self.addCleanup(target.__exit__, None, None, None)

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

    def tags(self):
        return dict(reversed(line.split("\t")) for line in self.git("ls-remote", "--tags", self.remote).splitlines())

    def old_commit(self, branch, days):
        day = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with mock.patch.dict("os.environ", {"GIT_COMMITTER_DATE": day}):
            self.commit(branch)
        return mb.read_heads()[branch]

    def test_abandoned_goes_with_copy(self):
        x, y = self.old_commit("claude/x", 8), self.old_commit("claude/y", 8)
        self.old_commit("codex/soon", 3)
        self.commit("codex/fresh")
        code, out = self.run_main(lambda: [pull("claude/y", y, None)], "--delete")
        self.assertEqual((code, sorted(mb.read_heads())), (0, ["codex/fresh", "codex/soon", "main"]))
        self.assertEqual(self.tags(), {f"refs/tags/archive/claude/x-{x[:8]}": x}, "у ветки с PR копия в самом PR")
        self.assertIn("брошенных 2", out)
        self.assertIn("codex/soon", self.reports[0])
        self.assertNotIn("claude/", self.reports[0])
        self.assertNotIn("codex/fresh", self.reports[0])

    def test_abandoned_stays_without_copy(self):
        self.old_commit("claude/x", 8)
        hook = self.remote / "hooks" / "update"
        hook.write_text('#!/bin/sh\ncase "$1" in refs/tags/*) exit 1;; esac\n')
        hook.chmod(0o755)
        code, out = self.run_main(lambda: [], "--delete")
        self.assertEqual((code, "claude/x" in mb.read_heads(), self.tags()), (1, True, {}))
        self.assertIn("::error::не удалены: claude/x", out)

    def test_abandoned_with_late_commit_stays(self):
        self.old_commit("claude/x", 8)

        def late():
            self.commit("claude/x")
            return []
        code, _ = self.run_main(late, "--delete")
        self.assertEqual((code, "claude/x" in mb.read_heads(), self.tags()), (0, True, {}))

    def test_hung_push_does_not_stop_others(self):
        self.old_commit("claude/x", 9)
        self.old_commit("claude/y", 8)
        real = subprocess.run

        def run(args, **kw):
            if "push" in args and ":refs/heads/claude/x" in args:
                raise subprocess.TimeoutExpired(args, 60)
            return real(args, **kw)
        with mock.patch.object(mb.subprocess, "run", run):
            code, out = self.run_main(lambda: [], "--delete")
        self.assertEqual((code, sorted(mb.read_heads()), len(self.reports)), (1, ["claude/x", "main"], 1))
        self.assertIn("::error::не удалены: claude/x", out)

    def test_unknown_commit_has_no_date(self):
        x = mb.read_heads()["claude/x"]
        self.assertEqual(list(mb.read_dates({"claude/x": x, "claude/new": B})), [x])

    def test_more_than_one_batch(self):
        sha = mb.read_heads()["claude/x"]
        names = [f"codex/{i}" for i in range(mb.BATCH + 1)]
        self.git("push", "-q", self.remote, *(f"{sha}:refs/heads/{n}" for n in names), cwd=self.work)
        code, _ = self.run_main(lambda: [pull(n, sha, LONG_AGO) for n in names], "--delete")
        self.assertEqual((code, sorted(mb.read_heads())), (0, ["claude/x", "claude/y", "main"]))


if __name__ == "__main__":
    unittest.main()
