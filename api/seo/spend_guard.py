"""Атомарный общий лимит Wordstat; суммы в тысячных рубля, даты UTC."""
import contextlib
import datetime as dt

PRICE_RUB_PER_1000 = {'GetTop': 20, 'GetDynamics': 20, 'GetRegionsDistribution': 50}
MINUTE_CAP = 5
RUB_CAP_MILLI = 100000

class BudgetExceeded(RuntimeError):
    pass

def _utc(now):
    return now.replace(tzinfo=dt.timezone.utc) if now.tzinfo is None else now.astimezone(dt.timezone.utc)

def _month_start(now):
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

class SqliteLedger:
    """Единая постоянная база для всех клиентов; соединение с isolation_level=None."""
    def __init__(self, conn):
        if conn.isolation_level is not None:
            raise ValueError('Нужно соединение в режиме autocommit')
        self.conn = conn
        with self.transaction():
            conn.execute('CREATE TABLE IF NOT EXISTS wordstat_ledger(method TEXT NOT NULL, at TEXT NOT NULL)')
            columns = {row[1] for row in conn.execute('PRAGMA table_info(wordstat_ledger)')}
            if 'client_id' not in columns:
                conn.execute("ALTER TABLE wordstat_ledger ADD COLUMN client_id TEXT NOT NULL DEFAULT ''")

    @contextlib.contextmanager
    def transaction(self):
        self.conn.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.conn.execute('COMMIT')
        except BaseException:
            self.conn.execute('ROLLBACK')
            raise

    def add(self, method, at, client_id):
        self.conn.execute('INSERT INTO wordstat_ledger(method, at, client_id) VALUES (?, ?, ?)',
                          (method, _utc(at).isoformat(), client_id))

    def between(self, start, end):
        return self.conn.execute('SELECT method, client_id FROM wordstat_ledger WHERE at >= ? AND at <= ?',
                                 (start.isoformat(), end.isoformat())).fetchall()

def reserve(ledger, method, now, client_id):
    if method not in PRICE_RUB_PER_1000 or not isinstance(client_id, str) or not client_id.strip():
        raise BudgetExceeded('Метод или клиент не указан')
    now = _utc(now)
    with ledger.transaction():
        month = ledger.between(_month_start(now), now)
        minute = ledger.between(now - dt.timedelta(minutes=1), now)
        if len(minute) >= MINUTE_CAP:
            raise BudgetExceeded('Предел запросов в минуту')
        try:
            total = sum(PRICE_RUB_PER_1000[m] for m, _ in month)
        except KeyError:
            raise BudgetExceeded('Неизвестная стоимость в журнале') from None
        if total + PRICE_RUB_PER_1000[method] > RUB_CAP_MILLI:
            raise BudgetExceeded('Предел расхода в рублях')
        ledger.add(method, now, client_id)

def spent_rub(ledger, now, client_id=None):
    now = _utc(now)
    rows = ledger.between(_month_start(now), now)
    return sum(PRICE_RUB_PER_1000[m] for m, c in rows if client_id is None or c == client_id) / 1000

def freshness(last_point, today, max_lag_days=45):
    if last_point is None or last_point > today:
        return 'нет данных'
    return 'STALE' if (today - last_point).days > max_lag_days else 'fresh'
