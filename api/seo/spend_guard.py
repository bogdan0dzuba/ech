"""Ограничение расходов и проверка свежести для Вордстата (Issue #37). Только стандартная библиотека.

Платный Yandex Search API: GetTop и GetDynamics 20 руб. за 1000 запросов, регионы 50 руб. (с НДС,
https://aistudio.yandex.ru/ru/docs/search-api/pricing, 08.12.2026). Потолок проверяется ДО запроса.
"""
import contextlib
import datetime as dt
import sqlite3

PRICE_RUB_PER_1000 = {'GetTop': 20, 'GetDynamics': 20, 'GetRegionsDistribution': 50}
# Деньги в милли-рублях (целые): цена за 1000 запросов в рублях = цена одного запроса в милли-рублях.
MONTH_CAP = 100        # запросов в календарный месяц (пилот, около 2 руб.)
MINUTE_CAP = 5         # запросов в минуту
RUB_CAP_MILLI = 3000   # 3 рубля в месяц, жесткий предел (в милли-рублях)


class BudgetExceeded(RuntimeError):
    pass


def _utc(now):
    """Единое время: UTC с часовым поясом. Наивное время считается UTC."""
    return (now.replace(tzinfo=dt.timezone.utc) if now.tzinfo is None else now.astimezone(dt.timezone.utc))


class MemoryLedger:
    """Только для тестов: теряется при перезапуске."""

    def __init__(self):
        self.rows = []

    def add(self, method, at):
        self.rows.append((method, _utc(at)))

    def since(self, start):
        return [r for r in self.rows if r[1] >= start]

    @contextlib.contextmanager
    def transaction(self):
        yield


class SqliteLedger:
    """Постоянный журнал: переживает перезапуск, проверка и запись под одной транзакцией (BEGIN IMMEDIATE).
    Открывать соединение с isolation_level=None. В PostgreSQL тот же контракт через advisory lock."""

    def __init__(self, conn):
        self.conn = conn
        conn.execute('CREATE TABLE IF NOT EXISTS wordstat_ledger(method TEXT NOT NULL, at TEXT NOT NULL)')

    def add(self, method, at):
        self.conn.execute('INSERT INTO wordstat_ledger VALUES (?, ?)', (method, _utc(at).isoformat()))

    def since(self, start):
        return [(m, dt.datetime.fromisoformat(a)) for m, a in
                self.conn.execute('SELECT method, at FROM wordstat_ledger WHERE at >= ?', (start.isoformat(),))]

    @contextlib.contextmanager
    def transaction(self):
        self.conn.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.conn.execute('COMMIT')
        except BaseException:
            self.conn.execute('ROLLBACK')
            raise


def _month_start(now):
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def reserve(ledger, method, now):
    """Записать запрос ДО обращения к API. Отказ при выходе за предел; повторы тоже учитываются.
    Рабочий код обязан передавать постоянный журнал (SqliteLedger или таблицу PostgreSQL), не MemoryLedger."""
    if method not in PRICE_RUB_PER_1000:
        raise BudgetExceeded('Метод не разрешен: ' + method)
    now = _utc(now)
    with ledger.transaction():
        month = ledger.since(_month_start(now))
        if len(month) >= MONTH_CAP:
            raise BudgetExceeded('Месячный предел запросов')
        if len(ledger.since(now - dt.timedelta(minutes=1))) >= MINUTE_CAP:
            raise BudgetExceeded('Предел запросов в минуту')
        if sum(PRICE_RUB_PER_1000[m] for m, _ in month) + PRICE_RUB_PER_1000[method] > RUB_CAP_MILLI:
            raise BudgetExceeded('Предел расхода в рублях')
        ledger.add(method, now)


def spent_rub(ledger, now):
    now = _utc(now)
    return sum(PRICE_RUB_PER_1000[m] for m, _ in ledger.since(_month_start(now))) / 1000


def freshness(last_point, today, max_lag_days=45):
    """last_point: дата последней точки в ответе (date) или None. Нет даты или старше max_lag_days = STALE, не «текущие данные»."""
    if last_point is None:
        return 'нет данных'
    if last_point > today:
        return 'нет данных'  # дата из будущего: ответ не принимаем
    return 'STALE' if (today - last_point).days > max_lag_days else 'fresh'
