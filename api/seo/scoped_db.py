"""Изоляция данных клиентов (Issue #40): эталон и проверка схемы. Только стандартная библиотека.

Правило: каждая таблица данных клиента имеет колонку client_id NOT NULL; чтение и запись идут только через
ScopedDb, который требует client_id и подставляет его в каждый запрос. Прямой SQL по таблицам клиентов
в коде сборщика запрещен. Эталон на SQLite; в PostgreSQL тот же контракт плюс row-level security (решает #40).
"""
import re

_NAME = re.compile(r'^[a-z_][a-z0-9_]*$')


class IsolationError(RuntimeError):
    pass


PLATFORM_TABLES = ('client', 'schema_migrations', 'alembic_version', 'app_user', 'user_session', 'oauth_nonce', 'consent')


def tables_missing_client_id(conn, exempt=PLATFORM_TABLES):
    """Вернуть таблицы без колонки client_id NOT NULL (кроме платформенных: люди, сессии, согласия; они не принадлежат клиенту).
    Пусто = схема в порядке. Новая платформенная таблица добавляется в PLATFORM_TABLES явно, решением в PR."""
    bad = []
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        if name in exempt:
            continue
        cols = {r[1]: r for r in conn.execute('SELECT cid, name, type, "notnull" FROM pragma_table_info(?)', (name,))}
        if 'client_id' not in cols or not cols['client_id'][3]:
            bad.append(name)
    return sorted(bad)


class ScopedDb:
    def __init__(self, conn, tables):
        self.conn, self.tables = conn, set(tables)

    def _check(self, table, client_id, columns=()):
        if not client_id or not isinstance(client_id, str):
            raise IsolationError('client_id обязателен')
        if table not in self.tables:
            raise IsolationError('Таблица не разрешена')
        for c in columns:
            if not _NAME.match(c) or c == 'client_id':
                raise IsolationError('Недопустимая колонка')

    def insert(self, table, client_id, row):
        self._check(table, client_id, row)
        if not row:
            raise IsolationError('Пустая строка')
        cols = list(row)
        self.conn.execute('INSERT INTO %s (client_id, %s) VALUES (?%s)' % (table, ', '.join(cols), ', ?' * len(cols)),
                          [client_id] + [row[c] for c in cols])

    def select(self, table, client_id, where=None):
        where = where or {}
        self._check(table, client_id, where)
        sql = 'SELECT * FROM %s WHERE client_id = ?' % table + ''.join(' AND %s IS NULL' % c if v is None else ' AND %s = ?' % c for c, v in where.items())
        cur = self.conn.execute(sql, [client_id] + [v for v in where.values() if v is not None])
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]
