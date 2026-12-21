"""Проверка права на новый запрос выдачи без сети и без ключа."""

import datetime as dt
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seo import serp_guard, yandex_search

NOW = dt.datetime(2026, 12, 19, tzinfo=dt.timezone.utc)


class SerpWorkAccessTests(unittest.TestCase):
    def setUp(self):
        self.ledger = serp_guard.open_ledger(":memory:")
        self.addCleanup(self.ledger.conn.close)
        self.key = mock.Mock(return_value="test-key")
        self.transport = mock.Mock(return_value={"id": "testoperation"})

    def client(self, authorize=None):
        return yandex_search.SearchClient(
            self.ledger, "folder1", self.key, transport=self.transport, clock=lambda: NOW, authorize=authorize,
        )

    def assert_no_cost(self):
        self.assertEqual(self.ledger.rows(serp_guard.month_start(NOW)), [])
        self.key.assert_not_called()
        self.transport.assert_not_called()

    def test_external_without_authorization_is_denied_before_cost(self):
        for mode in (None, "enforce", "unknown", ""):
            with self.subTest(mode=mode), mock.patch.dict(os.environ):
                if mode is None:
                    os.environ.pop("ECHO_PAID_ACCESS", None)
                else:
                    os.environ["ECHO_PAID_ACCESS"] = mode
                with self.assertRaises(yandex_search.SearchAccessDenied):
                    self.client().submit("external", "manual", "проверка", "225")
                self.assert_no_cost()

    def test_explicit_observe_preserves_local_call(self):
        with mock.patch.dict(os.environ, {"ECHO_PAID_ACCESS": "observe"}):
            self.assertEqual(self.client().submit("external", "manual", "проверка", "225"), "testoperation")
        self.transport.assert_called_once()
        self.assertEqual(serp_guard.usage(self.ledger, NOW, "external")["manual"], 1)

    def test_authorization_is_scoped_and_required_in_enforce(self):
        access = mock.Mock(side_effect=lambda slug: slug == "echo-ai")
        with mock.patch.dict(os.environ, {"ECHO_PAID_ACCESS": "enforce"}):
            client = self.client(access)
            with self.assertRaises(yandex_search.SearchAccessDenied):
                client.submit("external", "manual", "проверка", "225")
            self.assert_no_cost()
            self.assertEqual(client.submit("echo-ai", "manual", "проверка", "225"), "testoperation")
        self.assertEqual(access.call_args_list, [mock.call("external"), mock.call("echo-ai")])
        self.transport.assert_called_once()

    def test_unavailable_authoritative_check_never_downgrades(self):
        access = mock.Mock(side_effect=RuntimeError("внутренний адрес"))
        with mock.patch.dict(os.environ, {"ECHO_PAID_ACCESS": "observe"}):
            with self.assertRaisesRegex(yandex_search.SearchAccessDenied, "Нет подтвержденного права") as denied:
                self.client(access).submit("external", "manual", "проверка", "225")
            self.assertNotIn("внутренний адрес", str(denied.exception))
        self.assert_no_cost()

    def test_poll_of_accepted_operation_does_not_need_new_spend(self):
        self.transport.return_value = {"done": False}
        with mock.patch.dict(os.environ, {"ECHO_PAID_ACCESS": "enforce"}):
            self.assertEqual(self.client().fetch("testoperation"), {"state": "pending"})
        self.assertEqual(self.ledger.rows(serp_guard.month_start(NOW)), [])
        self.transport.assert_called_once_with(
            "GET", yandex_search.OPERATION_URL + "testoperation", "test-key", None,
        )
