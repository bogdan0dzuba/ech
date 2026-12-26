"""Обзор по открытым пакетам и поступлениям с начала месяца. Только для раздела finance.

Оценки по дням не меняют ни условия договора, ни журнал оплат, ни движение денег по выпискам.
"""
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import hidden_projects
from echo_api import service_package as sp
from echo_api.finance import payments, reports
from echo_api.finance.models import ClientPayment, FinAccount, FinCategory, FinTransaction
from echo_api.models import Client, ServicePackage


def accrued(pkg: ServicePackage, periods, on: date) -> tuple[int, int]:
    """Начислено с начала календарного месяца и стоимость всех непокрытых дней пакета до сегодня.

    В каждом месяце тарифа распределяем цену по дням целыми копейками. Разница накопленных сумм
    сохраняет каждую копейку. Дополнительные дни сверх оплачиваемых месяцев цену не увеличивают.
    Разрыв в оплате оставляет долг только за дни разрыва, даже если статус договора просрочен.
    """
    month_start = on.replace(day=1)
    stop = min(on, sp.last_day(pkg)) + payments.ONE_DAY
    spans = payments.merged(periods)
    current = debt = 0
    for i in range(1, pkg.term_months + 1):
        start, end = sp.month_window(pkg.started_on, i)
        if start >= stop:
            break
        limit = min(end, stop)
        days = (end - start).days

        # вызывается только в этом же шаге цикла: start и days те самые
        def value(day: date) -> int:
            return pkg.price_minor * (day - start).days // days  # noqa: B023

        amount = value(limit)
        if limit > month_start:
            current += amount - value(max(start, month_start))
        debt += amount
        for first, last in spans:
            if first >= limit:
                break
            if last >= start:
                debt -= value(min(limit, last + payments.ONE_DAY)) - value(max(start, first))
    return current, debt


def receipts(db: Session, on: date) -> dict:
    """Рубли внешних проектов независимо от текущего тарифа. Два ряда по разным датам, без суммирования."""
    start = on.replace(day=1)
    amount, count = db.execute(
        select(func.sum(ClientPayment.amount_minor), func.count())
        .join(Client, Client.id == ClientPayment.client_id)
        .where(Client.internal.is_(False), ClientPayment.voided_at.is_(None), ClientPayment.currency == "RUB",
               ClientPayment.paid_on.between(start, on))
        .execution_options(**hidden_projects.SEE)  # выписка считает и скрытые проекты: иначе разница была бы ложной
    ).one()
    statements = reports.statements(db)
    accounts = list(db.scalars(select(FinAccount.id).where(FinAccount.currency == "RUB",
                                                           FinAccount.hidden_at.is_(None))))
    states = [reports.coverage(statements.get(a, []), start, on, on)["state"] for a in accounts]
    complete = bool(states) and all(s == "full" for s in states)
    bank = 0
    # Как в reports.income_by_client: незакрепленные приходы не относятся к клиентам, переводы исключены.
    tx = FinTransaction
    totals = db.execute(
        select(tx.client_id.is_(None), FinAccount.currency, tx.occurred_on, func.sum(tx.amount_minor))
        .join(FinAccount, FinAccount.id == tx.account_id)
        .outerjoin(Client, Client.id == tx.client_id)
        .outerjoin(FinCategory, FinCategory.id == tx.category_id)
        .where(tx.deleted_at.is_(None), tx.occurred_on.between(start, on), tx.currency == "RUB",
               tx.direction == "in", tx.is_manual.is_(False), Client.internal.is_not(True),
               FinCategory.direction.is_distinct_from("transfer"))
        .group_by(tx.client_id.is_(None), FinAccount.currency, tx.occurred_on)
    )
    unassigned = 0
    has_unassigned = False
    daily = {}
    for no_client, currency, day, total in totals:
        if currency != "RUB":
            complete = False
        if no_client:
            has_unassigned = True
            unassigned += int(total)
        else:
            bank += int(total)
            daily[day] = daily.get(day, 0) + int(total)
    present = bank or unassigned or any(s != "none" for s in states)
    return {
        "marked_minor": int(amount) if count else None, "marked_count": count,
        "statement_minor": bank if present else None, "statement_complete": complete,
        "unassigned_minor": unassigned if present else None,
        "difference_minor": int(amount) - bank if complete and count and not unassigned else None,
        # Только дневные суммы, без сведений об операциях и клиентах.
        "statement_daily": [{"date": day.isoformat(), "amount_minor": daily[day]} for day in sorted(daily)]
        if complete and present and not has_unassigned else None,
    }
