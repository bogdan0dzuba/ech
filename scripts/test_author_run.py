"""Проверка с двумя клонами, без внешнего API."""
import json
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from author_claim import Busy, GitClaims
from author_run import execute_one
from test_author_claim import git
from test_router_budget import Router, budget, payload, BudgetError, GenError


class OneRun(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.remote = root / "remote"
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

        self.args = dict(claims=GitClaims(root / "a"), slug="client",
                         identity=dict(client_id="42", kind="articles", brief_sha="a" * 64,
                                       plan_sha="b" * 64, topic_ids=["topic"]),
                         router=Router(key="", max_requests=2, transport=send, budget=budget()),
                         payload=payload(), price_unit="per_1m", admitted=lambda *_: True, persist=persist)

    def test_single_charge(self):
        self.assertEqual(execute_one(**self.args).phase, "complete")
        self.assertEqual(self.saved, ["0.0050"])
        self.blocked()

    def blocked(self):
        self.args["claims"] = self.other
        self.args["router"].budget = budget()
        with self.assertRaises(Busy):
            execute_one(**self.args)
        self.assertEqual(self.calls, ["POST"])

    def phase(self):
        """Фаза последней записи захвата, None без ветки."""
        if not git("-C", self.remote, "for-each-ref", "refs/heads/author-claims/client"):
            return None
        return json.loads(git("-C", self.remote, "show", "-s", "--format=%B", "refs/heads/author-claims/client"))["phase"]

    def test_refused_before_claim(self):
        """Лишние поля, другая модель и нехватка бюджета на повтор: ни захвата, ни запроса."""
        half = budget().cost * Decimal("1.5")
        for change, limits in (({"n": 8}, {}), ({"models": ["other"]}, {}), ({"tools": []}, {}),
                               ({"max_completion_tokens": 1000000}, {}), ({"model": "google/gemini-3.8-pro"}, {}),
                               ({}, {"approved_budget": half}), ({}, {"request_limit": 1})):
            self.args["payload"] = payload() | change
            self.args["router"].budget = budget(**limits)
            with self.subTest(change=change, limits=limits):
                with self.assertRaises(BudgetError):
                    execute_one(**self.args)
                self.assertIsNone(self.phase())
        self.assertFalse(self.calls)

    def test_changed_price(self):
        for value in ("101", None, "nan", "0"):
            self.price["prompt"] = value
            with self.assertRaises(BudgetError):
                execute_one(**self.args)
        self.assertFalse(self.calls)

    def test_pause(self):
        for checks in ([True, False], [True, True, False]):
            self.setUp()
            stream = iter(checks)
            self.args["admitted"] = lambda *_: next(stream)
            with self.assertRaises(BudgetError):
                execute_one(**self.args)
            self.assertEqual(len(self.calls), len(checks) - 2)
            self.assertFalse(self.saved)
            self.assertEqual(self.phase(), "uncertain" if self.calls else "released")

    def test_resume_after_pause(self):
        """Допуск снят или недоступен до запроса: после возврата то же задание выполняется один раз."""
        def unavailable():
            raise OSError
        for second in (lambda: False, unavailable):
            self.setUp()
            stream = iter([lambda: True, second])
            self.args["admitted"] = lambda *_: next(stream)()
            with self.assertRaises((BudgetError, OSError)):
                execute_one(**self.args)
            self.args["admitted"] = lambda *_: True
            self.assertEqual(execute_one(**self.args).phase, "complete")
            self.assertEqual(self.calls, ["POST"])

    def test_missing_usage(self):
        self.usage = None
        with self.assertRaises(GenError):
            execute_one(**self.args)
        self.assertEqual(self.phase(), "uncertain")
        self.blocked()

    def test_lost_save(self):
        def lost(*_):
            raise TimeoutError
        self.args["persist"] = lost
        with self.assertRaises(TimeoutError):
            execute_one(**self.args)
        self.assertEqual(self.phase(), "uncertain")
        self.blocked()
