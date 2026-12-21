"""Проверки бюджета без сети и ключей."""
import unittest
import urllib.error
from decimal import Decimal

from router_budget import Budget, BudgetError, GenError, GuardedRouter as Router


def budget(**changes):
    args = dict(model="google/gemini-3.8-flash", approved_model="google/gemini-3.8-flash",
                input_price="100", output_price="200", unit="per_1m", input_limit=1000,
                output_limit=8192, request_limit=4, approved_budget="10")
    args.update(changes)
    return Budget(**args)


def payload():
    return dict(model="google/gemini-3.8-flash", max_tokens=8192, messages=[{"role": "user", "content": "Тема"}])


class BudgetTests(unittest.TestCase):
    def test_invalid(self):
        for change in (dict(approved_model="other"), dict(input_price="NaN"), dict(approved_budget="0"),
                       dict(unit="unknown"), dict(input_limit=True)):
            with self.subTest(change=change), self.assertRaises(BudgetError):
                budget(**change)

    def test_full_retry_reservation(self):
        b = budget(approved_budget="0.002")
        with self.assertRaises(BudgetError):
            b.check_plan(["a"], 2)
        b = budget()
        self.assertEqual(b.check_plan(["a", "b"], 2), Decimal("6.9536"))
        with self.assertRaises(BudgetError):
            b.check_plan(["a", "a"], 2)

    def test_retry_and_duplicate(self):
        calls = []
        def transport(method, path, data):
            calls.append(data)
            if len(calls) == 1:
                raise urllib.error.HTTPError("https://example.invalid", 429, "limit", {}, None)
            return {"usage": {"prompt_tokens": 10, "completion_tokens": 20}}
        b = budget()
        r = Router(key="", max_requests=4, transport=transport, sleep=lambda _: None, budget=b)
        r.chat(payload(), "a")
        self.assertEqual(len(calls), 2)
        self.assertEqual(b.reserved, b.cost * 2)
        with self.assertRaises(GenError):
            r.chat(payload(), "a")
        self.assertEqual(len(calls), 2)

    def test_unknown_outcome_never_retried(self):
        calls = []
        def transport(*args):
            calls.append(1)
            raise TimeoutError()
        r = Router(key="", max_requests=4, transport=transport, budget=budget())
        with self.assertRaises(GenError):
            r.chat(payload(), "a")
        self.assertEqual(len(calls), 1)

    def test_payload_limits(self):
        b = budget()
        for data in (dict(payload(), model="other"), dict(payload(), max_tokens=9000),
                     dict(payload(), messages=[{"content": "я" * 1000}])):
            with self.assertRaises(BudgetError):
                b.reserve(data)
        self.assertEqual(b.requests, 0)

    def test_missing_budget_never_sends(self):
        r = Router(key="", max_requests=4, transport=lambda *args: self.fail("network"))
        with self.assertRaises(GenError):
            r.chat(payload(), "a")


if __name__ == "__main__":
    unittest.main()
