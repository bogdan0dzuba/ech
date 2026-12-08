import datetime as dt
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seo import spend_guard as g

T0 = dt.datetime(2026, 12, 8, 12, 0, 0, tzinfo=dt.timezone.utc)


class T(unittest.TestCase):
    def test_minute_cap(self):
        L = g.MemoryLedger()
        for i in range(g.MINUTE_CAP):
            g.reserve(L, 'GetTop', T0 + dt.timedelta(seconds=i))
        with self.assertRaises(g.BudgetExceeded):
            g.reserve(L, 'GetTop', T0 + dt.timedelta(seconds=10))
        g.reserve(L, 'GetTop', T0 + dt.timedelta(seconds=70))  # окно прошло

    def test_month_cap_and_new_month(self):
        L = g.MemoryLedger()
        for i in range(g.MONTH_CAP):
            g.reserve(L, 'GetDynamics', T0 + dt.timedelta(minutes=i))
        with self.assertRaises(g.BudgetExceeded):
            g.reserve(L, 'GetDynamics', T0 + dt.timedelta(days=1))
        g.reserve(L, 'GetDynamics', dt.datetime(2027, 1, 1, 0, 5, tzinfo=dt.timezone.utc))

    def test_cost_math_and_rub_cap(self):
        L = g.MemoryLedger()
        for i in range(60):
            g.reserve(L, 'GetTop', T0 + dt.timedelta(minutes=i))
        self.assertEqual(g.spent_rub(L, T0 + dt.timedelta(days=1)), 1.2)  # 60 * 20 / 1000
        L2 = g.MemoryLedger()
        for i in range(59):
            L2.add('GetRegionsDistribution', T0)  # 59 * 0.05 = 2.95 руб.
        later = T0 + dt.timedelta(hours=1)
        g.reserve(L2, 'GetRegionsDistribution', later)  # 3.00 = предел, еще можно
        with self.assertRaises(g.BudgetExceeded):
            g.reserve(L2, 'GetTop', later + dt.timedelta(minutes=2))  # 3.02 > 3.0

    def test_unknown_method_and_failed_calls_counted(self):
        L = g.MemoryLedger()
        with self.assertRaises(g.BudgetExceeded):
            g.reserve(L, 'Other', T0)
        g.reserve(L, 'GetTop', T0)  # запись до вызова: если вызов упал, запрос уже учтен
        self.assertEqual(len(L.rows), 1)

    def test_freshness(self):
        today = dt.date(2026, 12, 8)
        self.assertEqual(g.freshness(None, today), 'нет данных')
        self.assertEqual(g.freshness(dt.date(2026, 10, 7), today), 'STALE')  # 62 дня
        self.assertEqual(g.freshness(dt.date(2026, 11, 30), today), 'fresh')
        self.assertEqual(g.freshness(dt.date(2026, 12, 20), today), 'нет данных')

    def test_persistent_ledger_survives_restart(self):
        import tempfile, os
        path = os.path.join(tempfile.mkdtemp(), 'l.db')
        for run in range(2):  # два процесса подряд: журнал общий
            conn = sqlite3.connect(path, isolation_level=None)
            L = g.SqliteLedger(conn)
            for i in range(g.MONTH_CAP // 2):
                g.reserve(L, 'GetTop', T0 + dt.timedelta(hours=run, minutes=i))
            conn.close()
        L = g.SqliteLedger(sqlite3.connect(path, isolation_level=None))
        with self.assertRaises(g.BudgetExceeded):
            g.reserve(L, 'GetTop', T0 + dt.timedelta(days=1))

    def test_naive_and_aware_times_mix(self):
        L = g.MemoryLedger()
        g.reserve(L, 'GetTop', dt.datetime(2026, 12, 8, 12, 0))
        g.reserve(L, 'GetTop', T0 + dt.timedelta(minutes=5))
        self.assertEqual(g.spent_rub(L, T0 + dt.timedelta(days=1)), 0.04)


if __name__ == '__main__':
    unittest.main()
