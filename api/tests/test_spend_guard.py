import datetime as dt
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seo import spend_guard as g

T0 = dt.datetime(2026, 12, 8, 12, 0, 0, tzinfo=dt.timezone.utc)
H = lambda n: T0 + dt.timedelta(hours=n)


class T(unittest.TestCase):
    def test_minute_cap(self):
        L = g.MemoryLedger()
        for i in range(g.MINUTE_CAP):
            g.reserve(L, 'GetTop', 'c1', T0 + dt.timedelta(seconds=i))
        with self.assertRaises(g.BudgetExceeded):
            g.reserve(L, 'GetTop', 'c1', T0 + dt.timedelta(seconds=10))
        g.reserve(L, 'GetTop', 'c1', T0 + dt.timedelta(seconds=70))

    def test_shared_budget_100_rub_across_clients(self):
        L = g.MemoryLedger()
        for i in range(1999):  # 1999 * 0.05 = 99.95 руб. по регионам, раздельно по клиентам
            L.add('GetRegionsDistribution', H(0), 'c%d' % (i % 3))
        g.reserve(L, 'GetRegionsDistribution', 'c1', H(2))  # ровно 100.00, еще можно
        self.assertEqual(g.spent_rub(L, H(2)), 100.0)
        with self.assertRaises(g.BudgetExceeded):
            g.reserve(L, 'GetTop', 'c2', H(2))  # 100.02 > 100
        self.assertGreater(g.spent_rub(L, H(2), 'c1'), 0)
        self.assertLess(g.spent_rub(L, H(2), 'c1'), 100.0)

    def test_new_month_resets(self):
        L = g.MemoryLedger()
        for i in range(2000):
            L.add('GetRegionsDistribution', H(0), 'c1')
        with self.assertRaises(g.BudgetExceeded):
            g.reserve(L, 'GetTop', 'c1', H(5))
        g.reserve(L, 'GetTop', 'c1', dt.datetime(2027, 1, 1, 0, 5, tzinfo=dt.timezone.utc))

    def test_cost_math_per_client(self):
        L = g.MemoryLedger()
        for i in range(60):
            g.reserve(L, 'GetTop', 'echo-ai', T0 + dt.timedelta(minutes=i))
        self.assertEqual(g.spent_rub(L, H(30), 'echo-ai'), 1.2)
        self.assertEqual(g.spent_rub(L, H(30), 'other'), 0)

    def test_unknown_method_missing_client_and_counted_before_call(self):
        L = g.MemoryLedger()
        with self.assertRaises(g.BudgetExceeded):
            g.reserve(L, 'Other', 'c1', T0)
        with self.assertRaises(g.BudgetExceeded):
            g.reserve(L, 'GetTop', '', T0)
        g.reserve(L, 'GetTop', 'c1', T0)
        self.assertEqual(len(L.rows), 1)

    def test_hour_cap_is_shared_and_slides(self):
        L = g.MemoryLedger()
        for i in range(g.HOUR_CAP):
            g.reserve(L, 'GetTop', 'c%d' % (i % 2), T0 + dt.timedelta(seconds=13 * i))
        self.assertEqual(g.HOUR_CAP, 100)  # квота Яндекса
        with self.assertRaisesRegex(g.BudgetExceeded, 'в час'):
            g.reserve(L, 'GetTop', 'c1', T0 + dt.timedelta(minutes=59, seconds=59))
        g.reserve(L, 'GetTop', 'c1', T0 + dt.timedelta(minutes=60, seconds=1))

    def test_freshness(self):
        today = dt.date(2026, 12, 8)
        self.assertEqual(g.freshness(None, today), 'нет данных')
        self.assertEqual(g.freshness(dt.date(2026, 10, 7), today), 'STALE')
        self.assertEqual(g.freshness(dt.date(2026, 11, 30), today), 'fresh')
        self.assertEqual(g.freshness(dt.date(2026, 12, 20), today), 'нет данных')

    def test_persistent_ledger_survives_restart_and_is_shared(self):
        path = os.path.join(tempfile.mkdtemp(), 'l.db')
        for run, client in enumerate(('c1', 'c2')):  # два процесса, разные клиенты, один журнал
            conn = sqlite3.connect(path, isolation_level=None)
            L = g.SqliteLedger(conn)
            for i in range(1000):
                L.add('GetRegionsDistribution', H(run), client)
            conn.close()
        L = g.SqliteLedger(sqlite3.connect(path, isolation_level=None))
        self.assertEqual(g.spent_rub(L, H(3)), 100.0)
        with self.assertRaises(g.BudgetExceeded):
            g.reserve(L, 'GetTop', 'c1', H(3))

    def test_naive_and_aware_times_mix(self):
        L = g.MemoryLedger()
        g.reserve(L, 'GetTop', 'c1', dt.datetime(2026, 12, 8, 12, 0))
        g.reserve(L, 'GetTop', 'c1', T0 + dt.timedelta(minutes=5))
        self.assertEqual(g.spent_rub(L, T0 + dt.timedelta(days=1)), 0.04)

    def test_old_ledger_without_client_id_is_migrated(self):
        conn = sqlite3.connect(':memory:', isolation_level=None)
        conn.execute('CREATE TABLE wordstat_ledger(method TEXT NOT NULL, at TEXT NOT NULL)')
        conn.execute('INSERT INTO wordstat_ledger VALUES (?, ?)', ('GetTop', H(0).isoformat()))
        L = g.SqliteLedger(conn)
        self.assertEqual(g.spent_rub(L, H(1), 'echo-ai'), 0.02)
        g.reserve(L, 'GetTop', 'c1', H(1))


if __name__ == '__main__':
    unittest.main()
