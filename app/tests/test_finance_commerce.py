"""Финансовый статус клиента и показатели выручки по договорам (решение 945, п. 4 и 6): назначение тарифа не
оплата, внутренние, пробные и бесплатные вне выручки, пакет без цены считается отдельно."""
import uuid
from datetime import date, timedelta

import pytest
from helpers import ORIGIN
from notify_support import make_client
from sqlalchemy import text
from test_client_payments import add, boss, cid, petr  # noqa: F401  фикстуры оплат
from test_service_package import plan_of

from echo_api import service_package as sp
from echo_api.finance import commerce
from echo_api.finance import payments as pay
from echo_api.finance.models import ClientPayment

H = {"Origin": ORIGIN}
ON = date(2026, 12, 11)
PRICE = 1_230_000


@pytest.fixture(autouse=True)
def clean(db):
    yield
    db.rollback()
    db.execute(text("TRUNCATE finance.client_payment CASCADE"))
    db.commit()


def paid(db, client, start, end):
    db.add(ClientPayment(client_id=client.id, amount_minor=PRICE, paid_on=start, period_from=start, period_to=end))
    db.commit()


def setup(db, kind="paid", price=PRICE, months=1, started=date(2026, 12, 1), **over):
    client, _ = make_client(db)
    plan = plan_of(db, apm=30, term=1, title="Т-" + uuid.uuid4().hex[:6])
    plan.price_minor = price
    db.commit()
    extra = {"ends_on": started + timedelta(days=13)} if kind == "trial" else {}
    pkg, _ = sp.assign(db, client.id, None, plan.id, started, kind=kind,
                       **({"price_minor": None} if kind != "paid" else {}), months=None if kind == "trial" else months,
                       **extra, **over)
    db.commit()
    return client, pkg


def one(db, client):
    return commerce.build(db, ON, [client.id])[1][client.id]


def test_assigned_tariff_is_not_payment(db):
    client, _ = setup(db)
    row = one(db, client)
    assert (row["finance_status"], row["paid_until"], row["next_payment_on"]) == ("awaiting_payment", None,
                                                                                  "2026-12-01")
    assert row["last_paid_on"] is None


def test_no_tariff_paid_expiring_overdue(db):
    bare, _ = make_client(db)
    assert one(db, bare)["finance_status"] == "no_tariff"
    client, _ = setup(db, months=3)  # оплачено три месяца вперед одной записью
    paid(db, client, date(2026, 12, 1), date(2027, 2, 28))
    row = one(db, client)
    assert (row["finance_status"], row["paid_until"], row["next_payment_on"]) == ("paid", "2027-02-28", None)
    soon, _ = setup(db, months=6)
    paid(db, soon, date(2026, 11, 20), date(2026, 12, 19))
    row = one(db, soon)
    assert (row["finance_status"], row["days_paid_left"], row["next_payment_on"]) == ("expiring", 8, "2026-12-20")
    late, _ = setup(db, months=6, started=date(2026, 10, 1))
    paid(db, late, date(2026, 10, 1), date(2026, 11, 30))
    assert one(db, late)["finance_status"] == "overdue"


def test_free_trial_internal_are_free(db):
    trial, _ = setup(db, kind="trial")
    free, _ = setup(db, kind="free")
    inner, _ = make_client(db)
    inner.internal = True
    db.commit()
    for c in (trial, free, inner):
        assert one(db, c)["finance_status"] == "free"
        assert one(db, c)["next_payment_on"] is None


def test_summary_counts_only_live_paid_external(db):
    a, _ = setup(db, months=3)
    paid(db, a, date(2026, 12, 1), date(2027, 2, 28))  # оплачен надолго: в ожидаемые 30 дней не входит
    b, _ = setup(db)  # без оплаты: ждем цену месяца
    c, _ = setup(db, price=None)  # цена не задана: отдельно, не ноль
    d, _ = setup(db, kind="trial")
    e, _ = setup(db)
    e.status = "suspended"
    f, _ = setup(db, kind="free")
    f.internal = True
    db.commit()
    summary, _ = commerce.build(db, ON, [x.id for x in (a, b, c, d, e, f)])
    assert summary == {"paying": 3, "mrr_minor": 2 * PRICE, "avg_minor": PRICE, "expected_30d_minor": PRICE,
                       "price_missing": 1, "internal": 1, "today": ON.isoformat()}


def test_empty_summary_is_no_data(db):
    summary, per = commerce.build(db, ON, [])
    assert summary["avg_minor"] is None and summary["paying"] == 0 and per == {}


def test_route_returns_commerce_only_with_finance(boss, petr, db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(pay, "today", lambda: ON)
    client_id = cid(petr)
    body = boss.get("/api/admin/finance/clients").json()
    assert set(body["commerce"]) >= {"mrr_minor", "expected_30d_minor", "price_missing"}
    item = next(i for i in body["items"] if i["id"] == client_id)
    assert item["commerce"]["finance_status"] == "no_tariff"
    assert boss.get(f"/api/admin/finance/clients/{client_id}").json()["commerce"]["finance_status"] == "no_tariff"
    assert petr.get("/api/admin/finance/clients").status_code in (401, 403)
