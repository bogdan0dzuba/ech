"""Финансовый статус клиента и показатели выручки по договорам (решение 945, п. 4 и 6). Внутри пакета finance:
оплаты читаются только здесь (тест test_only_finance_package_touches_finance_tables), пакет и отметка внутреннего
проекта берутся из публичной схемы.

Финансовый статус: no_tariff, awaiting_payment, paid, expiring (оплаченный период кончается через 14 дней и меньше),
overdue, free (пробный, бесплатный пакет или внутренний проект). Назначение тарифа оплату не подтверждает: платный
пакет без оплаты на сегодня это awaiting_payment, а не paid.
Показатели: ежемесячная выручка по договорам (сумма цены действующих сегодня платных пакетов внешних клиентов, не
приостановленных и не завершенных), средний платеж, ожидаемые поступления за 30 дней (цена месяца один раз на
клиента, у которого оплаченный период кончается в ближайшие 30 дней или уже кончился). Пакет без цены в суммы не
входит и считается отдельно. Это обещанные деньги, не поступившие: поступившие считает ДДС по выпискам (решение 77).
"""
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import service_package as sp
from echo_api.finance import payments as pay
from echo_api.models import Client, ServicePackage

EXPECT_DAYS = 30
STOPPED = ("suspended", "closed", "deleted")


def finance_status(pkg: ServicePackage | None, internal: bool, state: dict) -> str:
    if internal or (pkg is not None and pkg.kind in ("trial", "free")):
        return "free"
    if pkg is None:
        return "no_tariff"
    return {"paid": "paid", "expiring": "expiring", "expired": "overdue"}.get(state["state"], "awaiting_payment")


def next_payment_on(pkg: ServicePackage | None, internal: bool, state: dict) -> str | None:
    """День следующего платежа: только у платного пакета, который продолжается после оплаченного периода."""
    if pkg is None or internal or pkg.kind != "paid":
        return None
    last = sp.last_day(pkg)
    if state.get("period_to") and state["state"] in ("paid", "expiring", "expired"):
        day = date.fromisoformat(state["period_to"]) + timedelta(days=1)
        return day.isoformat() if day <= last else None
    return pkg.started_on.isoformat()  # оплат нет: платеж ждем к началу пакета


def build(db: Session, on: date | None = None, client_ids=None) -> tuple[dict, dict]:
    """(сводка, {client_id: финансовые поля}) по всем клиентам или по client_ids (тогда сводка только по ним).
    Без commit."""
    on = on or pay.today()
    who = select(Client.id, Client.status, Client.internal)
    open_pkg = select(ServicePackage).where(ServicePackage.closed_at.is_(None))
    if client_ids is not None:
        who = who.where(Client.id.in_(client_ids))
        open_pkg = open_pkg.where(ServicePackage.client_id.in_(client_ids))
    clients = db.execute(who).all()
    ids = [cid for cid, _, _ in clients]
    periods = pay.live_periods(db, ids)
    last = pay.last_payments(db, ids) if ids else {}
    packages = {p.client_id: p for p in db.scalars(open_pkg)}
    per, mrr, paying, priced, missing, expected, internal_n = {}, 0, 0, 0, 0, 0, 0
    for cid, status, internal in clients:
        pkg = packages.get(cid)
        state = pay.state_of(periods.get(cid, []), on)
        fin = finance_status(pkg, internal, state)
        paid_until = state["period_to"] if state["state"] in ("paid", "expiring", "expired") else None
        lp = last.get(cid)
        per[cid] = {"finance_status": fin, "price_minor": pkg.price_minor if pkg is not None else None,
                    "paid_until": paid_until, "days_paid_left": state["days_left"],
                    "next_payment_on": next_payment_on(pkg, internal, state),
                    "last_paid_on": lp.paid_on.isoformat() if lp is not None else None}
        internal_n += bool(internal)
        live = (pkg is not None and pkg.kind == "paid" and not internal and status not in STOPPED
                and pkg.started_on <= on <= sp.last_day(pkg))
        if not live:
            continue
        paying += 1
        if pkg.price_minor is None:
            missing += 1
            continue
        priced += 1
        mrr += pkg.price_minor
        due = state["state"] in ("expired", "no_data") or (
            paid_until is not None and date.fromisoformat(paid_until) <= on + timedelta(days=EXPECT_DAYS))
        if due and state["state"] != "upcoming":
            expected += pkg.price_minor
    summary = {"paying": paying, "mrr_minor": mrr, "avg_minor": (mrr // priced) if priced else None,
               "expected_30d_minor": expected, "price_missing": missing, "internal": internal_n,
               "today": on.isoformat()}
    return summary, per
