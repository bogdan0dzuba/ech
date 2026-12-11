import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seo.scoped_db import ScopedDb, IsolationError, tables_missing_client_id


def make():
    c = sqlite3.connect(':memory:')
    c.executescript('''CREATE TABLE client(id TEXT PRIMARY KEY);
        CREATE TABLE metric_day(client_id TEXT NOT NULL, source TEXT, day TEXT, value REAL);
        CREATE TABLE signal(client_id TEXT NOT NULL, rule TEXT, page TEXT);''')
    return c


class T(unittest.TestCase):
    def setUp(self):
        self.c = make()
        self.db = ScopedDb(self.c, ['metric_day', 'signal'])
        self.db.insert('metric_day', 'A', {'source': 'metrika', 'day': '2026-12-01', 'value': 5})
        self.db.insert('metric_day', 'B', {'source': 'metrika', 'day': '2026-12-01', 'value': 99})
        self.db.insert('signal', 'B', {'rule': 'stale', 'page': '/x'})

    def test_client_a_never_sees_b(self):
        self.assertEqual([r['value'] for r in self.db.select('metric_day', 'A')], [5])
        self.assertEqual(self.db.select('signal', 'A'), [])
        self.assertEqual(len(self.db.select('metric_day', 'A', {'source': 'metrika'})), 1)

    def test_client_id_required(self):
        for bad in (None, '', 5):
            with self.assertRaises(IsolationError):
                self.db.select('metric_day', bad)
            with self.assertRaises(IsolationError):
                self.db.insert('metric_day', bad, {'value': 1})

    def test_cannot_override_client_id_or_inject(self):
        with self.assertRaises(IsolationError):
            self.db.select('metric_day', 'A', {'client_id': 'B'})
        with self.assertRaises(IsolationError):
            self.db.select('metric_day', 'A', {'source = source OR 1': 1})
        with self.assertRaises(IsolationError):
            self.db.select('client', 'A')

    def test_schema_check_finds_unscoped_table(self):
        self.assertEqual(tables_missing_client_id(self.c), [])
        self.c.execute('CREATE TABLE leak(x TEXT)')
        self.c.execute('CREATE TABLE nullable(client_id TEXT, x TEXT)')
        self.assertEqual(tables_missing_client_id(self.c), ['leak', 'nullable'])

    def test_platform_tables_are_exempt_by_name_only(self):
        for name in ('app_user', 'user_session', 'oauth_nonce', 'consent', 'alembic_version'):
            self.c.execute('CREATE TABLE %s(x TEXT)' % name)
        self.assertEqual(tables_missing_client_id(self.c), [])
        self.c.execute('CREATE TABLE app_user_notes(x TEXT)')  # не по префиксу
        self.assertEqual(tables_missing_client_id(self.c), ['app_user_notes'])

    def test_empty_row_and_null_filter_and_odd_table_name(self):
        with self.assertRaises(IsolationError):
            self.db.insert('signal', 'A', {})
        self.db.insert('metric_day', 'A', {'source': None, 'day': '2026-12-02', 'value': 1})
        self.assertEqual(len(self.db.select('metric_day', 'A', {'source': None})), 1)
        self.c.execute('CREATE TABLE "client-data"(x TEXT)')
        self.assertIn('client-data', tables_missing_client_id(self.c))

    def test_finance_schema_tables_are_never_allowed(self):
        """Финансы компании (схема finance, docs/ADMIN.md раздел 3): ни одна таблица fin_* не доступна через ScopedDb."""
        for table in ('fin_account', 'fin_transaction', 'fin_import', 'finance.fin_account', 'finance.fin_transaction'):
            for call in (lambda t=table: self.db.select(t, 'A'), lambda t=table: self.db.insert(t, 'A', {'x': 1})):
                with self.assertRaises(IsolationError):
                    call()


if __name__ == '__main__':
    unittest.main()
