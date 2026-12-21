"""Синтетические проверки редакторского решения."""
import unittest

from content_review_check import check


class ReviewCheckTest(unittest.TestCase):
    def setUp(self):
        self.head = "a" * 40
        self.data = {
            "head": self.head,
            "author_session": "https://claude.ai/code/author",
            "commit_sessions": ["https://claude.ai/code/author"],
            "review_session": "https://claude.ai/code/reviewer",
            "reviewed_sha": self.head,
            "verdict": "пройдено",
            "content_ci": {"workflow": "content-ci.yml", "head_sha": self.head,
                           "status": "completed", "conclusion": "success"},
        }

    def test_valid(self):
        self.assertEqual(check(self.data), [])

    def test_author_and_any_commit_author(self):
        self.data["review_session"] = self.data["author_session"]
        self.assertIn("not_independent", check(self.data))
        self.data["review_session"] = "https://claude.ai/code/editor"
        self.data["commit_sessions"].append(self.data["review_session"])
        self.assertIn("not_independent", check(self.data))

    def test_new_commit_invalidates_review_and_ci(self):
        self.data["head"] = "b" * 40
        self.assertIn("stale_review", check(self.data))
        self.assertIn("ci_not_passed_on_head", check(self.data))

    def test_missing_evidence_fails_closed(self):
        self.data["commit_sessions"] = []
        self.data["review_session"] = None
        self.assertIn("unknown_commit_session", check(self.data))
        self.assertIn("unknown_reviewer", check(self.data))
        self.assertEqual(check(None), ["invalid_snapshot"])

    def test_wrong_workflow_or_unfinished_ci(self):
        self.data["content_ci"]["workflow"] = "other.yml"
        self.assertIn("ci_not_passed_on_head", check(self.data))
        self.data["content_ci"].update(workflow="content-ci.yml", status="in_progress")
        self.assertIn("ci_not_passed_on_head", check(self.data))

    def test_rework_is_not_pass(self):
        self.data["verdict"] = "доработка"
        self.assertIn("review_not_passed", check(self.data))


if __name__ == "__main__":
    unittest.main()
