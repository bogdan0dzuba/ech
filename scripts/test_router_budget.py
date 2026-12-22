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

    def test_only_429_is_retried_and_only_once(self):
        for code, expected in ((429, 2), (400, 1), (408, 1), (500, 1), (502, 1), (503, 1), (504, 1)):
            calls = []

            def transport(*args):
                calls.append(1)
                raise urllib.error.HTTPError("https://example.invalid", code, "error", {}, None)
            r = Router(key="", max_requests=4, transport=transport, sleep=lambda _: None, budget=budget())
            with self.subTest(code=code):
                with self.assertRaises(GenError):
                    r.chat(payload(), "a")
                self.assertEqual(len(calls), expected)

    def test_total_limits(self):
        cost = budget().cost
        for change in (dict(approved_budget=cost * Decimal("1.5")), dict(request_limit=1)):
            calls = []
            r = Router(key="", max_requests=4, budget=budget(**change), transport=lambda *a: calls.append(1) or
                       {"usage": {"prompt_tokens": 10, "completion_tokens": 20}})
            with self.subTest(change=change):
                r.chat(payload(), "a")
                with self.assertRaises(GenError):
                    r.chat(payload(), "b")
                self.assertEqual(len(calls), 1)
                self.assertEqual((r.budget.requests, r.budget.reserved), (1, cost))

    def test_unexpected_answer_needs_reconciliation(self):
        good = {"prompt_tokens": 1000, "completion_tokens": 8192}
        for answer in ({"usage": good | {"prompt_tokens": 1001}}, {"usage": good | {"completion_tokens": 8193}},
                       {"usage": good, "model": "google/gemini-3.8-pro"}, {"usage": None}, []):
            r = Router(key="", max_requests=4, transport=lambda *args: answer, budget=budget())
            with self.subTest(answer=answer), self.assertRaises(GenError):
                r.chat(payload(), "a")
        r = Router(key="", max_requests=4, transport=lambda *args: {"usage": good}, budget=budget())
        self.assertEqual(r.chat(payload(), "a"), {"usage": good})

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
                     dict(payload(), messages=[{"role": "user", "content": "я" * 400}])):
            with self.assertRaises(BudgetError):
                b.reserve(data)
        self.assertEqual(b.requests, 0)

    def test_only_known_fields_and_text(self):
        b = budget()
        text = payload()["messages"][0]
        bad = [dict(payload(), **extra) for extra in (
            {"n": 8}, {"models": ["other"]}, {"tools": []}, {"max_completion_tokens": 1000000}, {"plugins": []},
            {"stream": True}, {"future_field": 1}, {"max_tokens": 8192.0}, {"temperature": True},
            {"temperature": float("nan")}, {"messages": []}, {"messages": "Тема"}, {"messages": [dict(text, name="x")]},
            {"messages": [dict(text, role="tool")]}, {"reasoning": None}, {"reasoning": {}},
            {"reasoning": {"effort": "high"}}, {"reasoning": {"effort": "low", "max_tokens": 100000}},
            {"messages": [dict(text, content=[{"type": "image_url", "image_url": {"url": "https://example.invalid"}}])]})]
        for data in bad + [None]:
            with self.subTest(data=data), self.assertRaises(BudgetError):
                b.reserve(data)
        self.assertEqual(b.requests, 0)
        b.reserve(dict(payload(), temperature=0.5, reasoning={"effort": "low"}))

    def test_missing_budget_never_sends(self):
        r = Router(key="", max_requests=4, transport=lambda *args: self.fail("network"))
        with self.assertRaises(GenError):
            r.chat(payload(), "a")


if __name__ == "__main__":
    unittest.main()
