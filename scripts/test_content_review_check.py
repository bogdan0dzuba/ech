"""Синтетические проверки редакторского решения."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import content_review_check as review
import revision_feedback as rf
from content_review_check import check, collect, main

URL = "https://claude.ai/code/session_"
AUTHOR, REVIEWER, OTHER = "author0001", "reviewer01", "other00001"


class ReviewCheckTest(unittest.TestCase):
    def setUp(self):
        self.head = "a" * 40
        self.data = {
            "head": self.head,
            "author_session": URL + AUTHOR,
            "commit_sessions": [URL + AUTHOR],
            "review_session": URL + REVIEWER,
            "reviewed_sha": self.head,
            "verdict": "пройдено",
            "content_ci": {"workflow": "content-ci.yml", "head_sha": self.head,
                           "status": "completed", "conclusion": "success"},
            "passed_only": True,
            "rejected_by_others": [],
        }

    def test_valid(self):
        self.assertEqual(check(self.data), [])

    def test_reviewer_is_pr_author(self):
        self.data["review_session"] = self.data["author_session"]
        self.data["commit_sessions"] = [URL + OTHER]
        self.assertIn("not_independent", check(self.data))

    def test_reviewer_is_any_commit_author(self):
        self.data["commit_sessions"].append(self.data["review_session"])
        self.assertEqual(check(self.data), ["not_independent"])

    def test_same_session_in_another_notation(self):
        for form in ("cse_", "session_", "https://claude.ai/code/cse_"):
            with self.subTest(form=form):
                self.data["review_session"] = form + AUTHOR
                self.assertEqual(check(self.data), ["not_independent"])

    def test_unknown_identifiers(self):
        for bad in (None, "", "session_", "claude", "https://claude.ai/code/project/chan_1?thread=cmsg_1",
                    "https://example.com/code/session_" + OTHER, URL + OTHER + "\n", URL + OTHER + "?a=1", ["x"],
                    "routerai:12345678-1234-1234-1234-123456789abc"):
            with self.subTest(bad=bad):
                self.assertEqual(check({**self.data, "review_session": bad}), ["unknown_reviewer"])
                self.assertEqual(check({**self.data, "author_session": bad}), ["unknown_author"])
                self.assertEqual(check({**self.data, "commit_sessions": [URL + AUTHOR, bad]}), ["unknown_commit_session"])

    def test_paid_run_is_author_but_never_reviewer(self):
        self.assertEqual(check({**self.data, "author_session": "run:42", "commit_sessions": ["run:42"]}), [])
        self.assertEqual(check({**self.data, "review_session": "run:42"}), ["unknown_reviewer"])

    def test_author_must_be_among_commits(self):
        self.data["commit_sessions"] = [URL + OTHER]
        self.assertEqual(check(self.data), ["author_not_in_commits"])

    def test_new_commit_invalidates_review_and_ci(self):
        self.data["head"] = "b" * 40
        self.assertEqual(check(self.data), ["stale_review", "ci_not_passed_on_head"])

    def test_review_on_another_sha(self):
        self.data["reviewed_sha"] = "b" * 40
        self.assertEqual(check(self.data), ["stale_review"])

    def test_missing_evidence_fails_closed(self):
        self.data["commit_sessions"] = []
        self.data["review_session"] = None
        self.assertEqual(check(self.data), ["unknown_reviewer", "unknown_commit_session"])
        self.assertEqual(check(None), ["invalid_snapshot"])
        for bad in (None, "abc", "A" * 40):
            self.assertEqual(check({**self.data, "head": bad}), ["invalid_head"])

    def test_ci_must_be_green_on_head(self):
        for change in ({"workflow": "other.yml"}, {"status": "in_progress"}, {"conclusion": "failure"},
                       {"conclusion": None}, {"conclusion": "skipped"}, {"head_sha": "b" * 40}):
            with self.subTest(change=change):
                data = {**self.data, "content_ci": self.data["content_ci"] | change}
                self.assertEqual(check(data), ["ci_not_passed_on_head"])
        self.assertEqual(check({**self.data, "content_ci": None}), ["ci_not_passed_on_head"])

    def test_rework_is_not_pass(self):
        for verdict in ("доработка", "заблокировано", "Пройдено", None):
            self.assertEqual(check({**self.data, "verdict": verdict}), ["review_not_passed"])


class CollectTest(unittest.TestCase):
    """Вход в форме ответов API GitHub."""

    def setUp(self):
        self.head = "a" * 40
        self.pull = {"head": {"sha": self.head, "ref": "gen/shop/2026-12-21-1"}, "commits": 2, "changed_files": 2,
                     "user": {"login": "owner"}, "body": f"Автор: тред Claude. Тред: {URL}{AUTHOR}"}
        self.commits = [self.commit("c" * 40, f"захват: shop\n\nClaude-Session: {URL}{AUTHOR}"),
                        self.commit(self.head, f"Статьи\n\nCo-Authored-By: Claude\nClaude-Session: {URL}{AUTHOR}")]
        self.runs = {"workflow_runs": [self.run_(7)]}
        self.passed = ["content/shop/2027-01/01-a.md", "content/shop/2027-01/02-b.md"]
        self.files = [{"filename": f, "status": "added"} for f in self.passed]
        self.trim, self.reviewed = None, self.head
        self.comments = []

    @staticmethod
    def commit(sha, message):
        return {"sha": sha, "commit": {"message": message}}

    def run_(self, number, **change):
        return {"head_sha": self.head, "path": ".github/workflows/content-ci.yml", "run_number": number,
                "status": "completed", "conclusion": "success"} | change

    def errors(self, reviewer="session_" + REVIEWER):
        return check(collect(self.pull, self.commits, self.runs, reviewer, self.reviewed, "пройдено", self.files,
                             self.passed, self.comments, self.trim))

    def cut(self, session=REVIEWER):
        """Проверяющий убрал из PR непройденную третью статью отдельным коммитом."""
        self.reviewed = "d" * 40
        self.commits[1]["sha"] = self.reviewed
        self.commits.append(self.commit(self.head, f"Убраны непройденные\n\nClaude-Session: {URL}{session}"))
        self.pull["commits"] = 3
        self.trim = {"sha": self.head, "parents": [{"sha": self.reviewed}],
                     "files": [{"filename": "content/shop/2027-01/03-c.md", "status": "removed"}]}

    def comment(self, lines, session=OTHER, sha=None):
        return {"body": f"Модель: Opus.\nВершина: {sha or self.head}\nsession=session_{session}\n\n{lines}\n"}

    def test_refusal_of_another_session_holds_its_article(self):
        """Случай статьи 34: тред отказал, а следующий запуск на той же вершине написал «пройдено»."""
        for lines in ("2027-01/01: fact_wrong, пункт 2; строки 32", "01: пройдено, но есть оговорка",
                      "`01`: доработка"):
            with self.subTest(lines=lines):
                self.comments = [self.comment(lines), self.comment("01: пройдено", REVIEWER)]
                self.assertEqual(self.errors(), ["rejected_by_other"])

    def test_refusal_of_the_whole_pr_without_article_lines(self):
        """Вердикт треда без строк «NN: ...» держит все файлы PR."""
        for lines in ("Проверка | head x | уровень: полный | вердикт: CHANGES REQUESTED", "Итог: доработка", "**Заблокировано**: чужой клиент"):
            with self.subTest(lines=lines):
                self.comments = [self.comment(lines)]
                self.assertEqual(self.errors(), ["rejected_by_other"])
                self.comments = [self.comment(lines, REVIEWER)]
                self.assertEqual(self.errors(), [])
        for lines in ("вердикт: APPROVED", "Итог: пройдено", "01: пройдено\nИтог: доработка"):
            with self.subTest(lines=lines):
                self.comments = [self.comment(lines)]
                self.assertEqual(self.errors(), [])

    def test_refusal_that_does_not_hold(self):
        for comment in (self.comment("2027-01/01: пройдено\n2027-01/02: пройдено."),
                        self.comment("2027-02/01: filler"), self.comment("03: filler"),
                        self.comment("01: filler", REVIEWER), self.comment("01: filler", sha="b" * 40),
                        self.comment("01.tg: filler"), {"body": "01: filler"}, {"body": None}):
            with self.subTest(comment=comment):
                self.comments = [comment]
                self.assertEqual(self.errors(), [])

    def test_refusal_of_a_post_holds_only_that_post(self):
        self.passed = ["content/shop/2027-01/channels/01-a.tg.md", "content/shop/2027-01/channels/01-a.vk.md"]
        self.files = [{"filename": f, "status": "added"} for f in self.passed]
        self.comments = [self.comment("01.vk: filler")]
        self.assertEqual(self.errors(), ["rejected_by_other"])
        self.comments = [self.comment("01.dzen: filler")]
        self.assertEqual(self.errors(), [])

    def test_refusal_on_reviewed_sha_survives_trim(self):
        self.cut()
        self.comments = [self.comment("02: filler", sha=self.reviewed)]
        self.assertEqual(self.errors(), ["rejected_by_other"])
        self.comments = [self.comment("03: filler", sha=self.reviewed)]
        self.assertEqual(self.errors(), [])

    def test_incomplete_comment_list_blocks(self):
        self.comments = [{"body": ""}] * 100
        with self.assertRaises(ValueError):
            self.errors()

    def test_line_is_read_like_the_next_author_reads_it(self):
        for line in ("2027-01/34: fact_wrong; строки 3", "**01**: доработка", "- 02-slug.md: пройдено"):
            with self.subTest(line=line):
                got, want = review.LINE.search(line), rf.LINE.search(line)
                self.assertEqual([got[k] for k in ("month", "n", "rest")], [want[k] for k in ("month", "n", "rest")])
        self.assertEqual(review.PASSED.pattern, rf.PASSED.pattern)

    def test_reviewer_may_remove_failed_articles(self):
        self.cut()
        self.assertEqual(self.errors(), [])
        self.assertEqual(self.errors("session_" + AUTHOR), ["not_independent", "invalid_trim"])
        self.trim = None  # без доказательства коммит проверяющего остается авторством
        self.assertEqual(self.errors(), ["not_independent", "stale_review"])

    def test_trim_must_only_remove_on_top_of_reviewed_sha(self):
        for change in ({"files": []}, {"parents": [{"sha": "e" * 40}]}, {"sha": "e" * 40},
                       {"parents": [{"sha": "d" * 40}, {"sha": "e" * 40}]},
                       {"files": [{"filename": "x", "status": "removed"}, {"filename": "y", "status": "modified"}]}):
            with self.subTest(change=change):
                self.setUp()
                self.cut()
                self.trim |= change
                self.assertEqual(self.errors(), ["not_independent", "invalid_trim"])

    def test_trim_by_another_session_is_not_accepted(self):
        self.cut(session=OTHER)
        self.assertEqual(self.errors(), ["invalid_trim"])
        self.setUp()
        self.cut()
        self.commits[-1]["commit"]["message"] += f"\nClaude-Session: {URL}{OTHER}"
        self.assertEqual(self.errors(), ["not_independent", "invalid_trim"])

    def test_trim_keeps_other_checks(self):
        self.cut()
        self.runs["workflow_runs"] = [self.run_(7, head_sha=self.reviewed)]
        self.assertEqual(self.errors(), ["ci_not_passed_on_head"])

    def test_only_passed_files_are_merged(self):
        self.passed = self.passed[:1]
        self.assertEqual(self.errors(), ["files_not_passed"])
        self.setUp()
        self.files[0]["status"] = "modified"
        self.assertEqual(self.errors(), ["files_not_passed"])
        self.setUp()
        self.pull["changed_files"] = 3
        with self.assertRaises(ValueError):
            self.errors()

    def test_valid(self):
        self.assertEqual(self.errors(), [])
        self.assertEqual(self.errors("cse_" + AUTHOR), ["not_independent"])

    def test_commit_without_session_blocks(self):
        for message in ("захват: shop", f"захват: shop {URL}{AUTHOR}", "захват\n\nClaude-Session: нет"):
            with self.subTest(message=message):
                self.commits[1] = self.commit(self.head, message)
                self.assertEqual(self.errors(), ["unknown_commit_session"])

    def test_session_line_case_does_not_hide_second_author(self):
        self.commits[-1]["commit"]["message"] += f"\nclaude-session: {URL}{REVIEWER}"
        self.assertIn("not_independent", self.errors())

    def test_every_session_counts(self):
        self.commits[1] = self.commit(self.head, f"x\n\nClaude-Session: {URL}{AUTHOR}\nClaude-Session: {URL}{REVIEWER}")
        self.assertEqual(self.errors(), ["not_independent"])

    def test_session_that_opened_pr_is_author(self):
        self.pull["body"] = f"Тред: {URL}{REVIEWER}."
        self.assertEqual(self.errors(), ["not_independent"])
        self.pull["body"] = None
        self.assertEqual(self.errors(), [])

    def test_incomplete_commit_list(self):
        self.pull["commits"] = 3
        with self.assertRaises(ValueError):
            self.errors()
        self.pull["commits"] = 2
        self.commits.reverse()
        with self.assertRaises(ValueError):
            self.errors()

    def test_last_run_of_right_workflow_decides(self):
        other = self.run_(9, path=".github/workflows/other.yml", conclusion="failure")
        self.runs["workflow_runs"] = [other, self.run_(7, conclusion="failure"), self.run_(8)]
        self.assertEqual(self.errors(), [])
        self.runs["workflow_runs"] = [self.run_(7), self.run_(8, status="in_progress", conclusion=None)]
        self.assertEqual(self.errors(), ["ci_not_passed_on_head"])
        self.runs["workflow_runs"] = [self.run_(7), self.run_(9, head_sha="b" * 40, conclusion="failure")]
        self.assertEqual(self.errors(), [])
        self.runs["workflow_runs"] = [self.run_(7, head_sha="b" * 40)]
        self.assertEqual(self.errors(), ["ci_not_passed_on_head"])
        self.runs["workflow_runs"] = []
        self.assertEqual(self.errors(), ["ci_not_passed_on_head"])

    def test_paid_run(self):
        self.pull |= {"commits": 1, "user": {"login": "github-actions[bot]"}, "body": "без цены"}
        self.pull["head"]["ref"] = "gen/shop/4242"
        self.commits = [self.commit(self.head, "Статьи клиента shop: генерация, запуск 4242 (Refs ech#320)")]
        self.assertEqual(self.errors(), [])
        self.commits = [self.commit(self.head, "Статьи клиента shop: генерация, запуск 42421")]
        self.assertEqual(self.errors(), ["unknown_author", "unknown_commit_session"])
        self.commits = [self.commit(self.head, "Статьи клиента shop: генерация, запуск 4242")]
        self.pull["user"]["login"] = "owner"
        self.assertEqual(self.errors(), ["unknown_author", "unknown_commit_session"])

    def call(self, **files):
        with tempfile.TemporaryDirectory() as tmp:
            args = []
            for name in ("pull", "commits", "runs", "files", "comments"):
                path = Path(tmp) / f"{name}.json"
                path.write_text(files.get(name) or json.dumps(getattr(self, name)), encoding="utf-8")
                args += [f"--{name}", str(path)]
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main([*args, *(x for p in self.passed for x in ("--passed", p)), "--review-session", "session_" + REVIEWER, "--reviewed-sha", self.head,
                             "--verdict", "пройдено"])
            return code, out.getvalue().strip()

    def test_main_exit_code(self):
        self.assertEqual(self.call(), (0, "пройдено"))
        self.assertEqual(self.call(runs=json.dumps({"workflow_runs": []})), (1, "ci_not_passed_on_head"))
        for bad in ("{", "[]", "null", '{"message": "Not Found"}'):
            with self.subTest(bad=bad):
                self.assertEqual(self.call(pull=bad), (1, "invalid_snapshot"))
                self.assertEqual(self.call(commits=bad), (1, "invalid_snapshot"))
                self.assertEqual(self.call(runs=bad), (1, "invalid_snapshot"))


if __name__ == "__main__":
    unittest.main()
