"""Синтетические проверки редакторской связки без сети."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import subprocess

from editorial_gate import Blocked, Candidate, RevisionLedger, handoff, revision_request


class Checker:
    def __init__(self, findings=(), callback=lambda: None):
        self.findings = findings
        self.callback = callback

    def run(self, content, **kwargs):
        self.callback()
        return self.findings


class GateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.c = Candidate("shop", "content/shop/2026-12/01-test.md", "a"*64, "b"*64,
                           "c"*40, b"article", "https://claude.ai/code/author",
                           ("https://claude.ai/code/author",))
        self.path = self.repo / self.c.article
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(self.c.source)
        self.git("init", "-q")
        self.commit()
        self.reviewer = "https://claude.ai/code/editor"
        self.ci = {"workflow": "content-ci.yml", "head_sha": self.c.head_sha,
                   "status": "completed", "conclusion": "success"}
        self.review = {"context": self.c.context(), "verdict": "пройдено",
                       "reviewed_sha": self.c.head_sha, "checked_codes": []}
        self.current = self.c
        self.read = lambda client, article: self.current
        self.checker = Checker()

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self):
        self.git("add", "content")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.test",
                 "commit", "-qm", "fixture")
        self.c = replace(self.c, head_sha=self.git("rev-parse", "HEAD"))

    def send(self, **kw):
        args = dict(candidate=self.c, reviewer=self.reviewer, ci=self.ci, review=self.review,
                    read_current=self.read, repo=self.repo, checker=self.checker)
        return handoff(**(args | kw))

    def test_pass_and_reviewed_warning(self):
        self.checker.findings = [SimpleNamespace(level="review", code="claim", file=self.c.article)]
        with self.assertRaisesRegex(Blocked, "unreviewed"):
            self.send()
        self.review["checked_codes"] = ["claim"]
        self.assertEqual(self.send().candidate, self.c)

    def test_reject_self_and_stale_review_or_ci(self):
        for kw in ({"reviewer": self.c.author_session},
                   {"review": self.review | {"reviewed_sha": "d"*40}},
                   {"ci": self.ci | {"conclusion": "failure"}},
                   {"review": self.review | {"verdict": "доработка"}}):
            with self.subTest(kw=kw), self.assertRaises(Blocked):
                self.send(**kw)
        self.current = replace(self.c, source=b"new")
        with self.assertRaisesRegex(Blocked, "stale"):
            self.send()

    def test_quality_and_freshness_fail_closed(self):
        self.checker.findings = [SimpleNamespace(level="error", code="front-matter", file=self.c.article)]
        with self.assertRaisesRegex(Blocked, "quality_failed"):
            self.send()
        self.checker = Checker(callback=lambda: setattr(self, "current", None))
        with self.assertRaisesRegex(Blocked, "stale"):
            self.send()
        self.current = self.c
        self.path.write_bytes(b"other")
        with self.assertRaisesRegex(Blocked, "source_mismatch"):
            self.send()

    def test_router_requires_verified_roles(self):
        router = "routerai:12345678-1234-1234-1234-123456789abc"
        self.c = replace(self.c, author_session=router, commit_sessions=(router,))
        self.current = self.c
        self.review["context"] = self.c.context()
        with self.assertRaisesRegex(Blocked, "unverified_run"):
            self.send()
        verify = lambda session, context, role: session in (router, self.reviewer) and context == self.c.context()
        self.assertEqual(self.send(verify_run=verify).candidate, self.c)
        with self.assertRaises(Blocked):
            self.send(reviewer=router, verify_run=verify)
        with self.assertRaises(Blocked):
            self.send(verify_run=lambda *args: False)

    def test_revisions_limited_and_verified(self):
        ledger = RevisionLedger(Path(self.tmp.name).parent / (self.repo.name + ".db"))
        self.addCleanup(Path(ledger.path).unlink, missing_ok=True)
        def prepare():
            return {"client": "shop", "brief_sha": "b"*12, "topics": [
                {"slug": "test", "file": self.c.article, "messages": [{"role": "system", "content": "system"},
                                             {"role": "user", "content": "user"}]}]}
        def request(codes):
            review = {"context": self.c.context(), "verdict": "доработка",
                      "reviewed_sha": self.c.head_sha, "codes": codes}
            return revision_request(self.c, self.reviewer, self.ci, review, self.read,
                                    self.repo, self.checker, ledger, prepare, lambda task: "digest")
        self.checker.findings = [SimpleNamespace(level="review", code="no-source-phrase", file=self.c.article)]
        with self.assertRaises(ValueError):
            request(["link-contact"])
        task = request(["no-source-phrase"])
        self.assertEqual(task["topics"][0]["messages"][0]["content"], "system")
        self.assertIn("Проверьте", task["topics"][0]["messages"][1]["content"])
        with self.assertRaisesRegex(Blocked, "already_requested"):
            request(["no-source-phrase"])
        self.c = replace(self.c, source=b"second")
        self.current = self.c
        self.path.write_bytes(self.c.source)
        self.commit()
        self.ci["head_sha"] = self.c.head_sha
        self.current = self.c
        request(["no-source-phrase"])
        self.c = replace(self.c, source=b"third")
        self.current = self.c
        self.path.write_bytes(self.c.source)
        self.commit()
        self.ci["head_sha"] = self.c.head_sha
        self.current = self.c
        with self.assertRaisesRegex(ValueError, "retry_limit"):
            request(["no-source-phrase"])


if __name__ == "__main__":
    unittest.main()
