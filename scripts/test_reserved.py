"""Проверка с двумя клонами, без внешнего API."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from author_claim import GitClaims
from author_tick import NotStarted, run_reserved
from author_ledger import Ledger, LedgerError
import datetime as dt
from test_author_claim import git
from test_router_budget import BudgetError, GenError, Router, budget, payload


class Reserved(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        git("init", "--bare", root / "remote")
        for name in ["a", "b"]:
            git("init", root / name)
            git("-C", root / name, "remote", "add", "origin", root / "remote")
        self.other = GitClaims(root / "b")
        self.calls = []
        self.saved = []
        self.price = {"prompt": "100", "completion": "200"}
        self.usage = {"prompt_tokens": 10, "completion_tokens": 20}

        def send(method, path, body):
            if method == "GET":
                return [{"id": payload()["model"], "pricing": self.price}]
            self.calls.append(method)
            return {"usage": self.usage, "model": body["model"]}

        def persist(slug, work, response, attempts):
            self.saved.append(attempts[-1]["cost_rub"])
            return "c" * 64

        self.args = dict(ledger=Ledger(root / "ledger.sqlite", create=True), daily_limit="5", monthly_limit="10",
                         now=dt.datetime.now(dt.timezone.utc), claims=GitClaims(root / "a"), slug="client",
                         identity=dict(client_id="42", kind="articles", brief_sha="a" * 64,
                                       plan_sha="b" * 64, topic_ids=["topic"]),
                         router=Router(key="", max_requests=2, transport=send, budget=budget()),
                         payload=payload(), price_unit="per_1m", admitted=lambda *_: True, persist=persist)

    def fresh(self, **limits):
        self.args["router"] = Router(key="", max_requests=2, transport=self.args["router"].transport,
                                     budget=budget(**limits))

    def refused(self, cause):
        with self.assertRaises(NotStarted) as caught:
            run_reserved(**self.args)
        self.assertIsInstance(caught.exception.__cause__, cause)

    def rows(self):
        with self.args["ledger"].connection() as db:
            return [(r["reserved"], r["status"]) for r in db.execute("SELECT * FROM jobs")]

    def test_refusal_before_request_frees_reserve(self):
        self.price["prompt"] = "101"
        self.refused(BudgetError)
        self.assertEqual(self.rows(), [(3476800, "released")])
        self.price["prompt"] = "100"
        self.fresh()
        run_reserved(**self.args)
        self.assertEqual(self.calls, ["POST"])

    def test_failure_after_request_keeps_reserve(self):
        self.usage = None
        with self.assertRaises(GenError):
            run_reserved(**self.args)
        self.assertEqual(self.rows(), [(3476800, "unknown")])
        self.fresh()
        self.refused(LedgerError)
        self.assertEqual(self.calls, ["POST"])

    def test_reserve_is_rounded_up(self):
        self.price.update(prompt="100.00001", completion="200")
        self.fresh(input_price="100.00001")
        run_reserved(**self.args)
        self.assertEqual(self.rows(), [(3476801, "reserved")])

    def test_two_projects_share_limit(self):
        ident, result = run_reserved(**self.args)
        self.assertEqual(result.phase, "complete")
        self.assertEqual(self.args["ledger"].get(ident)["status"], "reserved")
        self.fresh()
        self.refused(LedgerError)
        self.args["identity"]["client_id"] = "43"
        self.args["slug"] = "other"
        self.refused(LedgerError)
        self.assertEqual(self.calls, ["POST"])
        self.args["ledger"].settle(ident, "0.005")
        run_reserved(**self.args)
        self.assertEqual(self.calls, ["POST", "POST"])
