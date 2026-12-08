import datetime as dt
import sqlite3
import tempfile
import unittest
from pathlib import Path
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seo import spend_guard as g

T = dt.datetime(2026, 12, 8, tzinfo=dt.timezone.utc)

class BudgetTests(unittest.TestCase):
    def test_global_budget_and_attribution(self):
        c = sqlite3.connect(':memory:', isolation_level=None)
        ledger = g.SqliteLedger(c)
        for i in range(100):
            g.reserve(ledger, 'GetTop', T + dt.timedelta(minutes=i), 'echo')
        self.assertEqual(g.spent_rub(ledger, T + dt.timedelta(days=1), 'echo'), 2)
        for i in range(1960):
            g.reserve(ledger, 'GetRegionsDistribution', T + dt.timedelta(minutes=101+i), 'client')
        self.assertEqual(g.spent_rub(ledger, T + dt.timedelta(days=3)), 100)
        with self.assertRaises(g.BudgetExceeded):
            g.reserve(ledger, 'GetTop', T + dt.timedelta(days=3), 'echo')

    def test_legacy_rows_are_preserved_and_count_towards_budget(self):
        c = sqlite3.connect(':memory:', isolation_level=None)
        c.execute('CREATE TABLE wordstat_ledger(method TEXT NOT NULL, at TEXT NOT NULL)')
        c.execute('INSERT INTO wordstat_ledger VALUES (?, ?)', ('GetTop', T.isoformat()))
        ledger = g.SqliteLedger(c)
        self.assertEqual(g.spent_rub(ledger, T), 0.02)
        self.assertEqual(g.spent_rub(ledger, T, 'echo'), 0)

    def test_client_required_and_rate_limit_shared(self):
        c = sqlite3.connect(':memory:', isolation_level=None)
        ledger = g.SqliteLedger(c)
        with self.assertRaises(g.BudgetExceeded):
            g.reserve(ledger, 'GetTop', T, '')
        for i in range(5):
            g.reserve(ledger, 'GetTop', T + dt.timedelta(seconds=i), str(i))
        with self.assertRaises(g.BudgetExceeded):
            g.reserve(ledger, 'GetTop', T + dt.timedelta(seconds=6), 'other')
