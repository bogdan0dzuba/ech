import concurrent.futures
import subprocess
import tempfile
import unittest
from pathlib import Path

from author_claim import Busy, GitClaims, Unknown, work_digest


def git(*args):
    return subprocess.run(["git", *map(str, args)], capture_output=True, text=True,
                          check=True).stdout.strip()


def digest(topic="one"):
    return work_digest(client_id="42", kind="articles", brief_sha="a" * 64,
                       plan_sha="b" * 64, topic_ids=[topic])


class ClaimsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.remote = root / "remote.git"
        git("init", "--bare", self.remote)
        self.a, self.b = root / "a", root / "b"
        for repo in (self.a, self.b):
            git("init", repo)
            git("-C", repo, "remote", "add", "origin", self.remote)
        self.ca, self.cb = GitClaims(self.a), GitClaims(self.b)

    def test_single_claim_and_durable_started(self):
        claim = self.ca.acquire("client", digest())
        with self.assertRaises(Busy):
            self.cb.acquire("client", digest())
        started = self.ca.transition(claim, "started")
        with self.assertRaises(Busy):
            self.cb.acquire("client", digest("two"))
        with self.assertRaises(Busy):
            self.ca.transition(claim, "started")
        with self.assertRaises(ValueError):
            self.ca.transition(started, "complete")
        self.ca.transition(started, "complete", "c" * 64)
        with self.assertRaises(Busy):
            self.cb.acquire("client", digest())
        self.cb.acquire("client", digest("two"))

    def test_uncertain_never_retried(self):
        started = self.ca.transition(self.ca.acquire("client", digest()), "started")
        self.ca.transition(started, "uncertain")
        with self.assertRaises(Busy):
            self.cb.acquire("client", digest())
        with self.assertRaises(Busy):
            self.cb.acquire("client", digest("other"))

    def test_concurrent_claims_only_one_wins(self):
        def acquire(c):
            try:
                return c.acquire("client", digest())
            except (Busy, Unknown):
                return None
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = list(pool.map(acquire, (self.ca, self.cb)))
        self.assertEqual(sum(x is not None for x in results), 1)

    def test_lost_push_response_blocks_paid_work(self):
        class LostResponse(GitClaims):
            def _run(self, *args, **kwargs):
                out = super()._run(*args, **kwargs)
                if args[0] == "push":
                    raise Unknown("Ответ потерян")
                return out
        claim = self.ca.acquire("client", digest())
        with self.assertRaises(Unknown):
            LostResponse(self.a).transition(claim, "started")
        with self.assertRaises(Busy):
            self.cb.acquire("client", digest())

    def test_unknown_remote_is_not_empty(self):
        with self.assertRaises(Unknown):
            GitClaims(self.a, "missing").acquire("client", digest())

    def test_identity_and_boundaries(self):
        self.assertNotEqual(digest(), digest("two"))
        with self.assertRaises(ValueError):
            self.ca.acquire("../other", digest())
        with self.assertRaises(ValueError):
            work_digest(client_id="42", kind="articles", brief_sha="a"*64,
                        plan_sha="b"*64, topic_ids=["one", "two"])
        with self.assertRaises(ValueError):
            work_digest(client_id="42", kind="revision", brief_sha="a"*64,
                        plan_sha="b"*64, topic_ids=["one"])

    def test_failed_stale_transition(self):
        claim = self.ca.acquire("client", digest())
        self.ca.transition(claim, "started")
        with self.assertRaises(Busy):
            self.ca.transition(claim, "started")

    def test_independent_clients(self):
        self.ca.acquire("client", digest())
        self.cb.acquire("other", digest())


if __name__ == "__main__":
    unittest.main()
