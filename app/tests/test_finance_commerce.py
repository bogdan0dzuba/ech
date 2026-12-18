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


def test_contract_ending_paid_is_not_expected(db):
    """О1 приемки: договор кончается вместе с оплатой: следующего платежа нет и в ожидаемое за 30 дней он не входит."""
    client, _ = setup(db, months=1)
    paid(db, client, date(2026, 12, 1), date(2026, 12, 31))
    row = one(db, client)
    assert (row["finance_status"], row["next_payment_on"]) == ("paid", None)
    summary, _ = commerce.build(db, ON, [client.id])
    assert summary["expected_30d_minor"] == 0 and summary["mrr_minor"] == PRICE


def test_finished_contract_and_closed_client_are_ended_not_overdue(db):
    """О2 приемки: срок прошел и оплачен полностью, или обслуживание завершено: «завершено», а не «просрочено»."""
    done, _ = setup(db, months=1, started=date(2026, 10, 1))
    paid(db, done, date(2026, 10, 1), date(2026, 10, 31))
    assert one(db, done)["finance_status"] == "ended" and one(db, done)["next_payment_on"] is None
    debt, _ = setup(db, months=2, started=date(2026, 9, 1))
    paid(db, debt, date(2026, 9, 1), date(2026, 9, 30))  # второй месяц не оплачен: долг остается
    assert one(db, debt)["finance_status"] == "overdue"
    closed, _ = setup(db)
    closed.status = "closed"
    db.commit()
    assert one(db, closed)["finance_status"] == "ended"
    summary, _ = commerce.build(db, ON, [done.id, closed.id])
    assert summary["expected_30d_minor"] == 0 and summary["paying"] == 0


def test_prepaid_future_contract_is_paid(db):
    """О3 приемки: пакет с 01.01 оплачен заранее: «оплачено», следующий платеж после оплаченного, сводка согласна."""
    client, _ = setup(db, months=3, started=date(2027, 1, 1))
    paid(db, client, date(2027, 1, 1), date(2027, 1, 31))
    row = one(db, client)
    assert (row["finance_status"], row["paid_until"], row["next_payment_on"]) == ("paid", "2027-01-31", "2027-02-01")
    summary, _ = commerce.build(db, ON, [client.id])
    assert summary["expected_30d_minor"] == 0 and summary["paying"] == 0
    unpaid, _ = setup(db, started=date(2027, 1, 1))
    row = one(db, unpaid)
    assert (row["finance_status"], row["next_payment_on"]) == ("awaiting_payment", "2027-01-01")
    assert commerce.build(db, ON, [unpaid.id])[0]["expected_30d_minor"] == PRICE  # платеж к началу договора


def test_trial_after_term_and_closed_debtor_are_ended(db):
    """С3 приемки: одно правило завершения для всех видов: пробный после срока и закрытый должник «завершено»."""
    trial, _ = setup(db, kind="trial", started=date(2026, 11, 1))  # последний день 14.11
    assert one(db, trial)["finance_status"] == "ended"
    debtor, _ = setup(db, months=6, started=date(2026, 10, 1))
    paid(db, debtor, date(2026, 10, 1), date(2026, 10, 31))
    debtor.status = "closed"
    db.commit()
    row = one(db, debtor)
    assert (row["finance_status"], row["next_payment_on"]) == ("ended", None)
    gone, _ = setup(db)
    gone.status = "deleted"
    db.commit()
    summary, _ = commerce.build(db, ON, [debtor.id, gone.id])
    assert summary == {**summary, "paying": 0, "mrr_minor": 0, "expected_30d_minor": 0}


def test_debt_before_prepaid_future_month_is_expected(db):
    """С2 приемки: пакет идет с 01.12, оплачен только январь: строка «ожидается», и сводка ждет платеж."""
    client, _ = setup(db, months=3)
    paid(db, client, date(2027, 1, 1), date(2027, 1, 31))
    row = one(db, client)
    assert (row["finance_status"], row["next_payment_on"]) == ("awaiting_payment", "2026-12-01")
    assert commerce.build(db, ON, [client.id])[0]["expected_30d_minor"] == PRICE


def test_expected_window_is_30_days(db):
    """Граница ожидаемого: следующий платеж ровно через 30 дней входит, через 31 нет; просроченный входит."""
    edge, _ = setup(db, months=6)
    paid(db, edge, date(2026, 12, 1), ON + timedelta(days=29))  # следующий платеж ON + 30
    out, _ = setup(db, months=6)
    paid(db, out, date(2026, 12, 1), ON + timedelta(days=30))  # следующий платеж ON + 31
    late, _ = setup(db, months=6, started=date(2026, 10, 1))
    paid(db, late, date(2026, 10, 1), date(2026, 11, 30))  # просрочен с 01.12
    assert one(db, edge)["next_payment_on"] == (ON + timedelta(days=30)).isoformat()
    for c, want in ((edge, PRICE), (out, 0), (late, PRICE)):
        assert commerce.build(db, ON, [c.id])[0]["expected_30d_minor"] == want, c.id
    assert one(db, late)["last_paid_on"] == "2026-10-01"


def test_summary_excludes_not_started_finished_and_internal(db):
    """Выручка в месяц только по действующим сегодня платным пакетам внешних клиентов."""
    future, _ = setup(db, started=date(2027, 1, 1))
    old, _ = setup(db, months=1, started=date(2026, 10, 1))
    paid(db, old, date(2026, 10, 1), date(2026, 10, 31))
    inner, _ = setup(db)  # платный, затем отмечен внутренним
    inner.internal = True
    db.commit()
    assert one(db, inner)["finance_status"] == "free"
    summary, _ = commerce.build(db, ON, [future.id, old.id, inner.id])
    assert (summary["paying"], summary["mrr_minor"], summary["internal"]) == (0, 0, 1)
    assert summary["expected_30d_minor"] == PRICE  # будущий договор ждет платеж к 01.01, внутренний нет


def test_admin_without_finance_gets_no_commerce(boss, petr, db, gw):  # noqa: F811
    from test_admin_ai_keys import staff_user
    olga = staff_user(gw, db, sections=("clients",))
    r = olga.get("/api/admin/finance/clients")
    assert r.status_code == 403 and r.json() == {"error": "section_closed"}


def _renewed(db, started):
    """Клиент с прошлым договором 01.10-31.10, оплаченным полностью и снятым, и новым пакетом с даты started."""
    client, _ = setup(db, months=1, started=date(2026, 10, 1))
    paid(db, client, date(2026, 10, 1), date(2026, 10, 31))
    sp.end(db, client.id)
    plan = plan_of(db, apm=30, term=1, title="Т-" + uuid.uuid4().hex[:6])
    plan.price_minor = PRICE
    db.commit()
    sp.assign(db, client.id, None, plan.id, started, months=3, at=started if started > ON else ON)
    db.commit()
    return client


@pytest.mark.parametrize("started,pay_jan,status,nxt", [
    (date(2027, 1, 1), False, "awaiting_payment", "2027-01-01"),
    (date(2027, 1, 1), True, "paid", "2027-02-01"),
    (date(2026, 12, 1), False, "awaiting_payment", "2026-12-01"),
])
def test_previous_contract_payments_do_not_drive_new_package(db, started, pay_jan, status, nxt):
    """С7 приемки: оплаты прошлого договора статус нового пакета не меняют, следующий платеж не раньше его начала."""
    client = _renewed(db, started)
    if pay_jan:
        paid(db, client, date(2027, 1, 1), date(2027, 1, 31))
    row = one(db, client)
    assert (row["finance_status"], row["next_payment_on"]) == (status, nxt)


def test_payment_starting_after_package_start_is_not_prepayment(db):
    client, _ = setup(db, months=3, started=date(2027, 1, 1))
    paid(db, client, date(2027, 1, 5), date(2027, 2, 4))  # первые 4 дня не оплачены
    row = one(db, client)
    assert (row["finance_status"], row["paid_until"], row["next_payment_on"]) == ("awaiting_payment", None,
                                                                                  "2027-01-01")


def test_last_day_of_term_is_not_ended_yet(db):
    client, _ = setup(db, months=1, started=date(2026, 11, 12))  # последний день 11.12 = ON
    paid(db, client, date(2026, 11, 12), date(2026, 12, 11))
    row = one(db, client)
    assert (row["finance_status"], row["days_paid_left"], row["next_payment_on"]) == ("expiring", 0, None)
    assert commerce.build(db, ON, [client.id])[0]["paying"] == 1


@pytest.mark.parametrize("days,status", [(14, "expiring"), (15, "paid")])
def test_expiring_threshold_14_days(db, days, status):
    client, _ = setup(db, months=6)
    paid(db, client, date(2026, 12, 1), ON + timedelta(days=days))
    assert one(db, client)["finance_status"] == status


def test_overdue_has_no_days_left_and_deleted_alone_is_ended(db):
    late, _ = setup(db, months=6, started=date(2026, 10, 1))
    paid(db, late, date(2026, 10, 1), date(2026, 11, 30))
    assert one(db, late)["days_paid_left"] is None
    gone, _ = setup(db)
    gone.status = "deleted"
    db.commit()
    assert one(db, gone)["finance_status"] == "ended"
    paused, _ = setup(db)
    paused.status = "suspended"
    db.commit()
    assert one(db, paused)["finance_status"] == "awaiting_payment"  # пауза не завершает договор
    summary, _ = commerce.build(db, ON, [gone.id, paused.id])
    assert (summary["paying"], summary["mrr_minor"], summary["expected_30d_minor"]) == (0, 0, 0)


def test_paid_beyond_term_is_shown(db):
    """Н1 приемки PR 955: оплата на 3 месяца при пакете на 1: «оплачено до» по договору обрезано сроком, а переплата
    видна отдельным полем; после срока договор завершен."""
    client, _ = setup(db, months=1)
    paid(db, client, date(2026, 12, 1), date(2027, 2, 28))
    row = one(db, client)
    assert (row["paid_until"], row["paid_beyond_term_until"]) == ("2026-12-31", "2027-02-28")
    exact, _ = setup(db, months=1)
    paid(db, exact, date(2026, 12, 1), date(2026, 12, 31))
    assert one(db, exact)["paid_beyond_term_until"] is None


def test_one_day_payment_on_first_day_and_one_day_gap(db):
    """Н2 приемки: оплата одного первого дня считается; разрыв в один день между оплатами рвет «оплачено до»."""
    one_day, _ = setup(db, months=1)
    paid(db, one_day, date(2026, 12, 1), date(2026, 12, 1))
    row = one(db, one_day)
    assert (row["paid_until"], row["next_payment_on"]) == ("2026-12-01", "2026-12-02")
    gap, _ = setup(db, months=3)
    paid(db, gap, date(2026, 12, 1), date(2026, 12, 9))
    paid(db, gap, date(2026, 12, 11), date(2027, 1, 31))  # 10.12 не оплачен
    row = one(db, gap)
    assert (row["finance_status"], row["paid_until"], row["next_payment_on"]) == ("overdue", "2026-12-09",
                                                                                  "2026-12-10")


def test_debt_after_term_is_not_monthly_revenue(db):
    """Н2 приемки: пакет после срока с долгом остается «просрочено» и ожидаемым, но не входит в выручку месяца."""
    client, _ = setup(db, months=1, started=date(2026, 10, 1))
    paid(db, client, date(2026, 10, 1), date(2026, 10, 15))
    assert one(db, client)["finance_status"] == "overdue"
    summary, _ = commerce.build(db, ON, [client.id])
    assert (summary["paying"], summary["mrr_minor"], summary["expected_30d_minor"]) == (0, 0, PRICE)
