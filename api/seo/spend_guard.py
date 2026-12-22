"""Ограничение расходов и проверка свежести для Вордстата (Issue #37). Только стандартная библиотека.

Платный Yandex Search API: GetTop и GetDynamics 20 руб. за 1000 запросов, регионы 50 руб. (с НДС,
https://aistudio.yandex.ru/ru/docs/search-api/pricing, 08.12.2026). Потолок проверяется ДО запроса.
Пределы 5 запросов в минуту и 100 в час общие для всех клиентов, не на клиента. Часовой это квота Яндекса на методы Вордстата
(страница «Квоты и лимиты» Search API, сверено по выдаче 22.12.2026): отказ до вызова не тратит деньги на ответ 429.
Бюджет: общий потолок 100 руб. за месяц (решение владельца, Issue #37); баланс Yandex Cloud может быть ниже потолка, пополнять нельзя без согласия.
"""
import contextlib
import datetime as dt
import sqlite3

PRICE_RUB_PER_1000 = {'GetTop': 20, 'GetDynamics': 20, 'GetRegionsDistribution': 50}
# Деньги в милли-рублях (целые): цена за 1000 запросов в рублях = цена одного запроса в милли-рублях.
MINUTE_CAP = 5         # запросов в минуту
HOUR_CAP = 100         # запросов в час: квота Яндекса на аккаунт
RUB_CAP_MILLI = 100000  # решение владельца 08.12.2026: 100 рублей в календарный месяц на Echo AI и всех клиентов вместе


class BudgetExceeded(RuntimeError):
    pass


def _utc(now):
    """Единое время: UTC с часовым поясом. Наивное время считается UTC."""
    return (now.replace(tzinfo=dt.timezone.utc) if now.tzinfo is None else now.astimezone(dt.timezone.utc))


class MemoryLedger:
    """Только для тестов: теряется при перезапуске."""

    def __init__(self):
        self.rows = []

    def add(self, method, at, client_id):
        self.rows.append((method, _utc(at), client_id))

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
        conn.execute('CREATE TABLE IF NOT EXISTS wordstat_ledger(method TEXT NOT NULL, at TEXT NOT NULL, client_id TEXT NOT NULL)')
        cols = [r[1] for r in conn.execute('PRAGMA table_info(wordstat_ledger)')]
        if 'client_id' not in cols:  # журнал прежней версии без клиента: история сохраняется, расход относим к Echo AI
            conn.execute("ALTER TABLE wordstat_ledger ADD COLUMN client_id TEXT NOT NULL DEFAULT 'echo-ai'")

    def add(self, method, at, client_id):
        self.conn.execute('INSERT INTO wordstat_ledger VALUES (?, ?, ?)', (method, _utc(at).isoformat(), client_id))

    def since(self, start):
        return [(m, dt.datetime.fromisoformat(a), c) for m, a, c in
                self.conn.execute('SELECT method, at, client_id FROM wordstat_ledger WHERE at >= ?', (start.isoformat(),))]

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


def reserve(ledger, method, client_id, now):
    """Записать запрос ДО обращения к API. Отказ при выходе за общий бюджет месяца (100 руб. на всех клиентов
    и Echo AI вместе) или за предел в минуту или в час; повторы тоже учитываются, расход ведется по client_id.
    Рабочий код обязан передавать постоянный журнал (SqliteLedger или таблицу PostgreSQL), не MemoryLedger.
    client_id: клиент, ради которого сделан запрос; для самого Echo AI фиксированное значение 'echo-ai'."""
    if method not in PRICE_RUB_PER_1000:
        raise BudgetExceeded('Метод не разрешен: ' + method)
    if not client_id or not isinstance(client_id, str):
        raise BudgetExceeded('Нужен client_id')
    now = _utc(now)
    with ledger.transaction():
        month = ledger.since(_month_start(now))
        if sum(PRICE_RUB_PER_1000[r[0]] for r in month) + PRICE_RUB_PER_1000[method] > RUB_CAP_MILLI:
            raise BudgetExceeded('Исчерпан общий бюджет месяца')
        if len(ledger.since(now - dt.timedelta(minutes=1))) >= MINUTE_CAP:
            raise BudgetExceeded('Предел запросов в минуту')
        if len(ledger.since(now - dt.timedelta(hours=1))) >= HOUR_CAP:
            raise BudgetExceeded('Предел запросов в час')
        ledger.add(method, now, client_id)


def spent_rub(ledger, now, client_id=None):
    """Расход за календарный месяц (UTC), всего или по клиенту."""
    now = _utc(now)
    rows = [r for r in ledger.since(_month_start(now)) if client_id is None or r[2] == client_id]
    return sum(PRICE_RUB_PER_1000[r[0]] for r in rows) / 1000


def freshness(last_point, today, max_lag_days=45):
    """last_point: дата последней точки в ответе (date) или None. Нет даты или старше max_lag_days = STALE, не «текущие данные»."""
    if last_point is None:
        return 'нет данных'
    if last_point > today:
        return 'нет данных'  # дата из будущего: ответ не принимаем
    return 'STALE' if (today - last_point).days > max_lag_days else 'fresh'
