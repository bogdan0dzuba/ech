"""Проверка с двумя клонами, без внешнего API."""
from decimal import Decimal
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from author_claim import GitClaims
from author_tick import MSK, NotStarted, run_reserved, tick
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
        self.ticks = root / "ticks.sqlite"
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

    def hour(self, hour):
        """Час очереди с настоящим run_reserved внутри dispatch."""
        def dispatch(project, item):
            run_reserved(**self.args)
            return True
        return tick(db_path=self.ticks, now=dt.datetime(2026, 12, 21, hour, 35, tzinfo=MSK), enabled=True,
                    queue=lambda: {"next": {"action": "articles", "slug": "client"}},
                    admitted_projects=lambda: {"client": "42"}, dispatch=dispatch)

    def test_any_refusal_before_request_lets_queue_go_on(self):
        half = budget().cost * Decimal("1.5")

        def admission(refuse_at, action):
            """Допуск отвечает «да» до проверки с номером refuse_at."""
            count = iter(range(1, 9))
            return lambda *_: True if next(count) != refuse_at else action()

        def unavailable():
            raise OSError
        cases = {"бюджет": lambda: self.fresh(approved_budget=half), "число запросов": lambda: self.fresh(request_limit=1),
                 "нет бюджета": lambda: setattr(self.args["router"], "budget", None),
                 "лишнее поле": lambda: self.args.update(payload=payload() | {"n": 8}),
                 "лимит дня": lambda: self.args.update(daily_limit="1"),
                 "задание": lambda: self.args["identity"].update(brief_sha="x"),
                 "цена": lambda: self.price.update(prompt="101")}
        for at in (1, 2, 3):
            cases[f"допуск недоступен {at}"] = lambda at=at: self.args.update(admitted=admission(at, unavailable))
            cases[f"допуск снят {at}"] = lambda at=at: self.args.update(admitted=admission(at, lambda: False))
        for name, change in cases.items():
            self.setUp()
            good = dict(self.args, identity=dict(self.args["identity"]))
            with self.subTest(name=name):
                change()
                self.assertEqual(self.hour(10), "not_started")
                self.assertFalse(self.calls)
                self.assertFalse([r for r in self.rows() if r[1] != "released"])
                self.price["prompt"] = "100"
                self.args = good
                self.fresh()
                self.assertEqual(self.hour(11), "done")
                self.assertEqual(self.calls, ["POST"])

    def test_sent_request_stops_queue(self):
        self.usage = None
        with self.assertRaises(GenError):
            self.hour(10)
        self.fresh()
        self.assertEqual(self.hour(11), "already_claimed")
        self.assertEqual(self.calls, ["POST"])

    def test_used_executor_is_not_reported_as_unsent(self):
        self.args["router"].requests = 1
        with self.assertRaises(ValueError):
            run_reserved(**self.args)
        self.assertFalse(self.rows())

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
