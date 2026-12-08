"""Ограничение расходов и проверка свежести для Вордстата (Issue #37). Только стандартная библиотека.

Платный Yandex Search API: GetTop и GetDynamics 20 руб. за 1000 запросов, регионы 50 руб. (с НДС,
https://aistudio.yandex.ru/ru/docs/search-api/pricing, 08.12.2026). Потолок проверяется ДО запроса.
"""
import datetime as dt

PRICE_RUB_PER_1000 = {'GetTop': 20, 'GetDynamics': 20, 'GetRegionsDistribution': 50}
MONTH_CAP = 100        # запросов в календарный месяц (пилот, около 2 руб.)
MINUTE_CAP = 5         # запросов в минуту
RUB_CAP = 3.0          # рублей в месяц, жесткий предел


class BudgetExceeded(RuntimeError):
    pass


class MemoryLedger:
    """Журнал запросов. В работе: таблица PostgreSQL (method, at, ok); считать и неудачные запросы."""

    def __init__(self):
        self.rows = []

    def add(self, method, at):
        self.rows.append((method, at))

    def since(self, start):
        return [r for r in self.rows if r[1] >= start]


def reserve(ledger, method, now):
    """Записать запрос ДО обращения к API. Отказ при выходе за предел; повторы тоже учитываются."""
    if method not in PRICE_RUB_PER_1000:
        raise BudgetExceeded('Метод не разрешен: ' + method)
    month = ledger.since(now.replace(day=1, hour=0, minute=0, second=0, microsecond=0))
    if len(month) >= MONTH_CAP:
        raise BudgetExceeded('Месячный предел запросов')
    if len([r for r in ledger.since(now - dt.timedelta(minutes=1))]) >= MINUTE_CAP:
        raise BudgetExceeded('Предел запросов в минуту')
    spent = sum(PRICE_RUB_PER_1000[m] for m, _ in month) / 1000
    if spent + PRICE_RUB_PER_1000[method] / 1000 > RUB_CAP:
        raise BudgetExceeded('Предел расхода в рублях')
    ledger.add(method, now)


def spent_rub(ledger, now):
    month = ledger.since(now.replace(day=1, hour=0, minute=0, second=0, microsecond=0))
    return round(sum(PRICE_RUB_PER_1000[m] for m, _ in month) / 1000, 4)


def freshness(last_point, today, max_lag_days=45):
    """last_point: дата последней точки в ответе (date) или None. Нет даты или старше max_lag_days = STALE, не «текущие данные»."""
    if last_point is None:
        return 'нет данных'
    return 'STALE' if (today - last_point).days > max_lag_days else 'fresh'
