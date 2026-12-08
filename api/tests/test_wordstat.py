import datetime as dt
import sqlite3
import unittest
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seo.spend_guard import MemoryLedger, SqliteLedger, spent_rub
from seo.wordstat import WordstatClient, WordstatError, data_freshness

class WordstatTests(unittest.TestCase):
    def test_request_reserves_before_transport_and_scopes_client(self):
        c = sqlite3.connect(':memory:', isolation_level=None)
        ledger = SqliteLedger(c)
        now = dt.datetime(2026, 12, 8, tzinfo=dt.timezone.utc)
        def transport(url, body, key):
            self.assertEqual(spent_rub(ledger, now, 'a'), .02)
            self.assertTrue(url.endswith('/topRequests'))
            self.assertEqual(body['folderId'], 'folder')
            return {'totalCount': '9'}
        client = WordstatClient(ledger, 'folder', lambda: 'fixture', transport=transport, clock=lambda: now)
        self.assertEqual(client.call('a', 'GetTop', {'phrase': 'example'})['totalCount'], '9')

    def test_memory_ledger_is_refused(self):
        with self.assertRaises(WordstatError):
            WordstatClient(MemoryLedger(), 'folder', lambda: 'fixture')

    def test_failures_are_counted_and_sanitized(self):
        c = sqlite3.connect(':memory:', isolation_level=None)
        ledger = SqliteLedger(c)
        now = dt.datetime(2026, 12, 8, tzinfo=dt.timezone.utc)
        def fail(*args):
            raise RuntimeError('fixture secret')
        client = WordstatClient(ledger, 'folder', lambda: 'fixture', transport=fail, clock=lambda: now)
        with self.assertRaises(WordstatError) as e:
            client.call('a', 'GetDynamics', {'phrase': 'example'})
        self.assertNotIn('fixture', str(e.exception))
        self.assertEqual(spent_rub(ledger, now, 'a'), .02)

    def test_freshness_uses_response_dates_not_fetch_time(self):
        today = dt.date(2026, 12, 8)
        self.assertEqual(data_freshness({'results': [{'date': '2026-10-01T00:00:00Z', 'count': '5'}]}, today), 'STALE')
        self.assertEqual(data_freshness({'results': [{'date': '2026-11-01T00:00:00Z', 'count': '5'}]}, today), 'fresh')
        self.assertEqual(data_freshness({'results': [{'date': '2026-11-01T00:00:00Z'}]}, today), 'нет данных')
        self.assertEqual(data_freshness({'results': []}, today), 'нет данных')
