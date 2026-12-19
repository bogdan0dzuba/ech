"""Ограничитель расходов на выдачу Яндекса через Yandex Search API (пакет П8, Issue #976). Только стандартная библиотека.

Единица учета: один поисковый запрос, то есть одна страница выдачи до 20 документов (страницы дальше первой не
запрашиваются). Предел в запросах ограничивает расходы: суммы docs/research/openseo/README.md, раздел 6, посчитаны для
ночного отложенного режима. Ручной запрос вне ночного окна может стоить по дневной цене отложенного режима, которой
нет в действующем прайсе (момент определения тарифа не подтвержден); таких запросов не больше MANUAL_MONTH_CAP в месяц.
Единица запрос, а не копейки, как в решении 146: режим один (отложенный), цена в коде не нужна и не дублирует прайс.

Пределы (решение владельца 19.12.2026, вариант Б: снимок конкурентов раз в месяц и еженедельно 100 позиций, только
ночным отложенным режимом; #976 issuecomment-7866680555):
- CLIENT_MONTH_CAP: 600 отложенных запросов на клиента в календарный месяц по Москве (200 + 4 x 100), ночные и ручные
  вместе;
- TOTAL_MONTH_CAP: общий потолок отложенных запросов в месяц на всех клиентов вместе. Сейчас 1200: выдача нужна двум
  внутренним клиентам (Лида и Echo AI) по 600. Поднять можно только PR с решением, не настройкой на сервере;
- MANUAL_MONTH_CAP: ручные отложенные запросы (кнопка, проверка интеграции) в месяц на всех, входят и в два предела выше;
- не чаще одного запроса в секунду на всех (квота сервиса 1 в секунду), по журналу.

Ночной плановый сбор (вид 'night') разрешен только в окне 00:00-06:00 по Москве и только при NIGHT_ENABLED. Сейчас
NIGHT_ENABLED = False: юрист не проверил хранение выдачи (условие 3 владельца). Включение только PR с решением, в
котором записан ответ юриста; выключателя на сервере нет намеренно.

Учет. Строка журнала пишется ДО обращения к сервису под одной транзакцией с проверкой (BEGIN IMMEDIATE, как резерв с
проверкой лимитов в решении 146). Каждая строка считается оплаченной, каков бы ни был исход (журнал попыток, решение
141): повтор неясного исхода оплачивается заново (условие 1 владельца). Исход
дописывается отдельно (mark) только для разбора, на пределы он не влияет.

Синхронного режима нет: по условию 2 владельца он возможен только по кнопке и со своим пределом; появится вместе с
кнопкой отдельным PR.
"""
import contextlib
import datetime as dt
import re
import sqlite3

MSK = dt.timezone(dt.timedelta(hours=3))  # Москва без перехода на летнее время с 2014 года
CLIENT_MONTH_CAP = 600
TOTAL_MONTH_CAP = 1200
MANUAL_MONTH_CAP = 20
MIN_INTERVAL = dt.timedelta(seconds=1)
NIGHT_HOURS = (0, 6)  # [с, до) по Москве
NIGHT_ENABLED = False  # условие юриста не выполнено (#976): только PR с решением
KINDS = ('night', 'manual')  # оба отложенные (searchAsync): ночной плановый и ручной
OUTCOMES = ('accepted', 'rejected', 'unknown', 'done', 'failed', 'expired')
CLIENT_RE = re.compile(r'[a-z0-9][a-z0-9-]{0,62}')
OP_RE = re.compile(r'[A-Za-z0-9]{1,64}')


class BudgetExceeded(RuntimeError):
    pass


def _utc(now):
    return now.replace(tzinfo=dt.timezone.utc) if now.tzinfo is None else now.astimezone(dt.timezone.utc)


def _iso(moment):
    """Одна запись времени для сравнения строк в SQLite: UTC с микросекундами."""
    return _utc(moment).isoformat(timespec='microseconds')


def month_start(now):
    """Начало календарного месяца по Москве (в UTC)."""
    msk = _utc(now).astimezone(MSK)
    return msk.replace(day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(dt.timezone.utc)


def in_night(now):
    return NIGHT_HOURS[0] <= _utc(now).astimezone(MSK).hour < NIGHT_HOURS[1]


class SqliteLedger:
    """Постоянный журнал: переживает перезапуск. Соединение открывать с isolation_level=None."""

    def __init__(self, conn):
        self.conn = conn
        conn.execute('CREATE TABLE IF NOT EXISTS serp_ledger(id INTEGER PRIMARY KEY, at TEXT NOT NULL, '
                     'client_id TEXT NOT NULL, kind TEXT NOT NULL, outcome TEXT, op TEXT)')

    def add(self, at, client_id, kind):
        return self.conn.execute('INSERT INTO serp_ledger(at, client_id, kind) VALUES (?, ?, ?)',
                                 (_iso(at), client_id, kind)).lastrowid

    def since(self, start):
        return [(dt.datetime.fromisoformat(a), c, k) for a, c, k in self.conn.execute(
            'SELECT at, client_id, kind FROM serp_ledger WHERE at >= ? ORDER BY at', (_iso(start),))]

    def last_at(self):
        row = self.conn.execute('SELECT max(at) FROM serp_ledger').fetchone()
        return dt.datetime.fromisoformat(row[0]) if row and row[0] else None

    def mark(self, row_id, outcome, op=None):
        if outcome not in OUTCOMES or (op is not None and not OP_RE.fullmatch(op)):
            raise ValueError('Недопустимый исход')
        self.conn.execute('UPDATE serp_ledger SET outcome = ?, op = coalesce(?, op) WHERE id = ?', (outcome, op, row_id))

    def rows(self, start):
        return list(self.conn.execute('SELECT id, at, client_id, kind, outcome, op FROM serp_ledger WHERE at >= ? '
                                      'ORDER BY id', (_iso(start),)))

    @contextlib.contextmanager
    def transaction(self):
        self.conn.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.conn.execute('COMMIT')
        except BaseException:
            self.conn.execute('ROLLBACK')
            raise


def open_ledger(path):
    return SqliteLedger(sqlite3.connect(path, isolation_level=None, timeout=30))


def usage(ledger, now, client_id=None):
    """Число запросов этого месяца по видам: всего или по клиенту."""
    rows = [r for r in ledger.since(month_start(now)) if client_id is None or r[1] == client_id]
    return {kind: sum(1 for r in rows if r[2] == kind) for kind in KINDS}


def check(ledger, client_id, kind, now):
    """Проверка без записи: причина отказа или None. Вызывать внутри транзакции резерва."""
    if kind not in KINDS:
        return 'Недопустимый вид запроса'
    if not isinstance(client_id, str) or not CLIENT_RE.fullmatch(client_id):
        return 'Нужен client_id'
    if kind == 'night':
        if not NIGHT_ENABLED:
            return 'Ночной сбор выключен до ответа юриста (#976)'
        if not in_night(now):
            return 'Ночной сбор только 00:00-06:00 по Москве'
    last = ledger.last_at()
    if last is not None and _utc(now) - last < MIN_INTERVAL:
        return 'Предел запросов в секунду'
    month = ledger.since(month_start(now))
    if kind == 'manual' and sum(1 for r in month if r[2] == 'manual') >= MANUAL_MONTH_CAP:
        return 'Исчерпан предел ручных запросов месяца'
    if sum(1 for r in month if r[1] == client_id) >= CLIENT_MONTH_CAP:
        return 'Исчерпан предел клиента на месяц'
    if len(month) >= TOTAL_MONTH_CAP:
        return 'Исчерпан общий потолок месяца'
    return None


def reserve(ledger, client_id, kind, now):
    """Записать запрос ДО обращения к сервису; отказ исключением, сети при отказе нет. Возвращает номер строки."""
    with ledger.transaction():
        reason = check(ledger, client_id, kind, now)
        if reason:
            raise BudgetExceeded(reason)
        return ledger.add(now, client_id, kind)
