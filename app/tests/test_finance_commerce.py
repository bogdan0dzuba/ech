"""Финансовый статус клиента и показатели выручки по договорам (решение 945, п. 4 и 6): назначение тарифа не
оплата, внутренние, пробные и бесплатные вне выручки, пакет без цены считается отдельно."""
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from helpers import ORIGIN
from notify_support import make_client
from sqlalchemy import select, text
from test_client_payments import add, boss, cid, petr, tx  # noqa: F401  фикстуры оплат
from test_service_package import plan_of

from echo_api import service_package as sp
from echo_api.finance import business, commerce
from echo_api.finance import payments as pay
from echo_api.finance.models import ClientPayment, FinAccount, FinCategory, FinImport, FinTransaction
from echo_api.models import AuditLog, Client, ServicePackage, ServicePackageEvent, now

pytestmark = pytest.mark.usefixtures("dated_tariffs")

H = {"Origin": ORIGIN}
ON = date(2026, 12, 11)
PRICE = 1_230_000


@pytest.fixture(autouse=True)
def clean(db):
    yield
    db.rollback()
    db.execute(text("TRUNCATE finance.client_payment, finance.fin_transaction, finance.fin_import, "
                    "finance.fin_account CASCADE"))
    db.commit()


def paid(db, client, start, end, *, received=None):
    db.add(ClientPayment(client_id=client.id, amount_minor=PRICE, paid_on=received or start,
                         period_from=start, period_to=end))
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
    assert set(body["commerce"]) >= {"mrr_minor", "expected_30d_minor", "price_missing", "business"}
    assert body["commerce"]["business"]["covered_today"] == 0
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
    paid(db, client, date(2027, 1, 1), date(2027, 1, 31), received=ON)
    row = one(db, client)
    assert (row["finance_status"], row["paid_until"], row["next_payment_on"]) == ("paid", "2027-01-31", "2027-02-01")
    summary, _ = commerce.build(db, ON, [client.id])
    assert summary["expected_30d_minor"] == 0 and summary["paying"] == 0
    unpaid, _ = setup(db, started=date(2027, 1, 1))
    row = one(db, unpaid)
    assert (row["finance_status"], row["next_payment_on"]) == ("awaiting_payment", "2027-01-01")
    assert commerce.build(db, ON, [unpaid.id])[0]["expected_30d_minor"] == PRICE  # платеж к началу договора


def test_future_receipt_is_not_an_advance_until_received(db):
    start = ON + timedelta(days=3)
    client, _ = setup(db, started=start, at=ON)
    paid(db, client, start, date(2027, 1, 13), received=ON + timedelta(days=1))
    summary, rows = commerce.build(db, ON)
    row = rows[client.id]
    assert (row["finance_status"], row["last_paid_on"], row["paid_until"]) == ("awaiting_payment", None, None)
    assert row["next_payment_on"] == start.isoformat()
    assert summary["business"]["marked_count"] == 0 and summary["expected_30d_minor"] == PRICE
    later, rows = commerce.build(db, ON + timedelta(days=1))
    assert rows[client.id]["finance_status"] == "paid" and later["expected_30d_minor"] == 0
    assert later["business"]["marked_count"] == 1 and later["business"]["covered_today"] == 0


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
    paid(db, client, date(2027, 1, 1), date(2027, 1, 31), received=ON)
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
        paid(db, client, date(2027, 1, 1), date(2027, 1, 31), received=ON)
    row = one(db, client)
    assert (row["finance_status"], row["next_payment_on"]) == (status, nxt)


def test_payment_starting_after_package_start_is_not_prepayment(db):
    client, _ = setup(db, months=3, started=date(2027, 1, 1))
    paid(db, client, date(2027, 1, 5), date(2027, 2, 4), received=ON)  # первые 4 дня не оплачены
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


def test_business_distinguishes_contract_coverage_and_one_advance(db):
    client, _ = setup(db, months=3)
    setup(db)  # есть договор, но нет оплаты
    setup(db, price=None)
    db.add(ClientPayment(client_id=client.id, amount_minor=PRICE * 3, paid_on=ON,
                         period_from=date(2026, 12, 1), period_to=date(2027, 2, 28)))
    db.commit()
    summary, _ = commerce.build(db, ON)
    b = summary["business"]
    assert (summary["paying"], b["covered_today"], summary["price_missing"]) == (3, 1, 1)
    assert (summary["mrr_minor"], summary["avg_minor"], b["annual_minor"]) == (2 * PRICE, PRICE, 24 * PRICE)
    assert (b["expected_missing"], b["estimate_missing"], summary["expected_30d_minor"]) == (1, 1, PRICE)
    assert (b["marked_count"], b["marked_minor"]) == (1, PRICE * 3)
    assert (b["estimated_month_minor"], b["estimated_debt_minor"]) == (2 * (PRICE * 11 // 31), PRICE * 11 // 31)
    assert b["statement_minor"] is None and not b["statement_complete"] and b["difference_minor"] is None
    assert "business" not in commerce.build(db, ON, [client.id])[0]


def test_business_no_coverage_after_void_future_entry_gap_or_pause(db):
    start = ON.replace(day=1)
    stop = ON.replace(day=31)
    for reason in ("void", "future", "gap", "suspended", "off", "internal"):
        client, _ = setup(db)
        row = ClientPayment(client_id=client.id, amount_minor=PRICE, paid_on=ON, period_from=start, period_to=stop)
        if reason == "void":
            row.voided_at, row.void_reason = datetime.now(UTC), "ошибка"
        if reason == "future":
            row.paid_on = ON + timedelta(days=1)
        if reason == "gap":
            row.period_from = ON
        if reason == "suspended":
            client.status = "suspended"
        if reason == "off":
            client.site_off_at = datetime.now(UTC)
        if reason == "internal":
            client.internal = True
        db.add(row)
        db.commit()
    summary, _ = commerce.build(db, ON)
    b = summary["business"]
    assert (summary["paying"], b["covered_today"]) == (3, 0)
    assert b["marked_count"] == 3  # реальные отметки внешних проектов не пропадают при паузе
    assert b["estimated_debt_minor"] == 2 * (PRICE * 11 // 31) + PRICE * 10 // 31


def test_accrual_counts_only_gaps_once_and_distributes_every_kopeck(db):
    client, pkg = setup(db, price=10001, started=date(2024, 1, 31), at=date(2024, 1, 31))
    start, end = date(2024, 1, 31), date(2024, 2, 28)
    january, _ = business.accrued(pkg, [], start)
    february, debt = business.accrued(pkg, [], end)
    assert january + february == debt == 10001
    spans = [(start, start), (date(2024, 2, 2), end), (date(2024, 2, 5), end)]
    assert business.accrued(pkg, spans, end) == (february, 10001 * 2 // 29 - january)
    sp.extend(db, client.id, None, days=4)
    assert business.accrued(pkg, [], date(2024, 3, 3)) == (0, 10001)


def test_statement_coverage_transfers_and_difference(db):
    client, _ = setup(db)
    paid(db, client, ON, ON)
    db.add(ClientPayment(client_id=client.id, paid_on=ON, period_from=ON, period_to=ON, amount_minor=5, currency="USD"))
    tx(db, client.id, amount=PRICE + 100)
    tx(db, client.id, amount=10, deleted=True)
    tx(db, client.id, amount=20, direction="out")
    tx(db, client.id, amount=30, currency="USD")
    transfer = db.get(FinTransaction, uuid.UUID(tx(db, client.id, amount=40)))
    category = db.scalar(select(FinCategory).where(FinCategory.direction == "transfer"))
    if not category:
        category = FinCategory(name="Перевод", direction="transfer", dds_section="operating")
        db.add(category)
        db.flush()
    transfer.category_id = category.id
    account = db.scalar(select(FinAccount))
    statement = FinImport(account_id=account.id, filename="test", sha256=uuid.uuid4().hex * 2, status="confirmed",
                          period_from=ON.replace(day=2), period_to=ON)
    db.add(statement)
    db.commit()
    b = business.receipts(db, ON)
    assert (b["marked_minor"], b["marked_count"], b["statement_minor"]) == (PRICE, 1, PRICE + 100)
    assert not b["statement_complete"] and b["difference_minor"] is None
    assert b["statement_daily"] is None
    statement.period_from = ON.replace(day=1)
    db.commit()
    b = business.receipts(db, ON)
    assert b["statement_complete"] and b["difference_minor"] == -100
    assert b["statement_daily"] == [{"date": "2026-12-02", "amount_minor": PRICE + 100}]
    later = db.get(FinTransaction, uuid.UUID(tx(db, client.id, amount=25)))
    later.occurred_on = ON
    db.commit()
    b = business.receipts(db, ON)
    assert b["statement_daily"] == [{"date": "2026-12-02", "amount_minor": PRICE + 100},
                                     {"date": ON.isoformat(), "amount_minor": 25}]
    assert sum(row["amount_minor"] for row in b["statement_daily"]) == b["statement_minor"]
    tx(db, None, amount=75)
    b = business.receipts(db, ON)
    assert b["unassigned_minor"] == 75 and b["difference_minor"] is None
    assert b["statement_daily"] is None


@pytest.mark.parametrize("reason", ["suspended", "site_off"])
def test_paused_debt_keeps_worked_days_but_no_active_contract(db, reason):
    c, _ = setup(db, price=3100, at=ON)
    stop = datetime(2026, 12, 6, 21, 30, tzinfo=UTC)  # 7 декабря по Москве
    if reason == "suspended":
        c.status = "suspended"
        c.status_changed_at = stop
    else:
        c.site_off_at = stop
    db.commit()
    paid(db, c, date(2026, 12, 1), date(2026, 12, 2))
    for day, accrued in ((ON.replace(day=7), 600), (ON, 600), (ON.replace(day=31), 600), (date(2027, 1, 5), None)):
        summary, _ = commerce.build(db, day)
        assert (summary["paying"], summary["mrr_minor"], summary["expected_30d_minor"]) == (0, 0, 0)
        b = summary["business"]
        assert b["covered_today"] == 0 and b["estimated_month_minor"] == accrued
        assert b["estimated_debt_minor"] == 400 and b["pause_missing"] == 0
    db.add(ClientPayment(client_id=c.id, amount_minor=400, paid_on=ON, period_from=date(2026, 12, 3),
                         period_to=date(2026, 12, 6)))
    db.commit()
    settled = commerce.build(db, ON)[0]["business"]
    assert settled["estimated_debt_minor"] == 0 and settled["estimated_month_minor"] == 600
    c.status = "closed"
    db.commit()
    closed = commerce.build(db, ON)[0]["business"]
    assert closed["estimated_debt_minor"] is None and closed["estimated_month_minor"] is None


def test_paused_debt_unknown_stop_then_dated_history(db):
    c, pkg = setup(db, price=3100, at=ON)
    c.status = "suspended"
    db.commit()
    unknown = commerce.build(db, ON)[0]["business"]
    assert unknown["estimated_debt_minor"] is None and unknown["pause_missing"] == 1
    assert unknown["estimated_month_minor"] is None
    db.add(ServicePackageEvent(client_id=c.id, package_id=pkg.id, action="suspend",
                               created_at=datetime(2026, 12, 5, tzinfo=pay.MSK)))
    db.commit()
    known = commerce.build(db, ON)[0]["business"]
    assert known["estimated_debt_minor"] == 400 and known["pause_missing"] == 0
    assert known["estimated_month_minor"] == 400


@pytest.mark.parametrize("stop", [1, 7, 11])
def test_paused_paid_days_only_count_in_month_of_work(db, stop):
    c, _ = setup(db, price=3119, months=2, at=ON)
    c.status = "suspended"
    c.status_changed_at = datetime(2026, 12, stop, tzinfo=pay.MSK)
    db.commit()
    paid(db, c, ON.replace(day=1), ON.replace(day=31))
    for day, amount in ((ON, 3119 * (stop - 1) // 31), (date(2027, 1, 1), 0)):
        summary, _ = commerce.build(db, day)
        b = summary["business"]
        assert b["estimated_month_minor"] == amount and b["estimated_debt_minor"] == 0
        assert b["covered_today"] == 0 and b["marked_count"] == int(day == ON)
        assert summary["paying"] == summary["mrr_minor"] == summary["expected_30d_minor"] == 0


def test_overlapping_stops_keep_worked_days_but_only_active_site_counts_toward_contracts(db):
    c, pkg = setup(db, price=6200, at=ON)
    setup(db, price=3100, at=ON)
    for action, day in (("suspend", 3), ("resume", 7)):
        db.add(ServicePackageEvent(client_id=c.id, package_id=pkg.id, action=action,
                                   created_at=datetime(2026, 12, day, tzinfo=pay.MSK)))
    c.site_off_at = datetime(2026, 12, 5, tzinfo=pay.MSK)
    db.commit()
    summary, _ = commerce.build(db, ON)
    assert (summary["paying"], summary["mrr_minor"], summary["expected_30d_minor"]) == (1, 3100, 3100)
    # Активный сайт за 11 дней и приостановленный только за 1 и 2 декабря.
    b = summary["business"]
    assert b["estimated_month_minor"] == b["estimated_debt_minor"] == 1100 + 400


def test_resuming_does_not_restore_debt_for_overlapping_pauses(db):
    c, pkg = setup(db, price=3100, at=ON)
    for action, day in (("suspend", 3), ("resume", 7)):
        db.add(ServicePackageEvent(client_id=c.id, package_id=pkg.id, action=action,
                                   created_at=datetime(2026, 12, day, tzinfo=pay.MSK)))
    for action, day in (("site.off", 5), ("site.on", 9)):
        db.add(AuditLog(client_id=c.id, actor_role="client", action=action,
                        created_at=datetime(2026, 12, day, tzinfo=pay.MSK)))
    db.commit()
    paid(db, c, ON.replace(day=2), ON.replace(day=5))
    summary, _ = commerce.build(db, ON)
    assert summary["paying"] == 1 and summary["mrr_minor"] == 3100
    # Работа 1 и 2 числа и с 9 по 11 декабря. Только 2 декабря покрыто оплатой.
    assert summary["business"]["estimated_month_minor"] == 500
    assert summary["business"]["estimated_debt_minor"] == 400


def test_replacement_does_not_hide_open_debt_or_claim_full_month(db):
    c, old = setup(db, price=3100, at=ON)
    sp.assign(db, c.id, None, old.plan_id, ON.replace(day=8), price_minor=6200, at=ON)
    old.closed_at = datetime(2026, 12, 8, tzinfo=pay.MSK)
    db.commit()
    summary, _ = commerce.build(db, ON)
    b = summary["business"]
    assert summary["mrr_minor"] == 6200 and b["estimated_debt_minor"] == 800
    assert b["history_missing"] == 1 and b["estimated_month_minor"] is None
    setup(db, price=3100, at=ON)
    b = commerce.build(db, ON)[0]["business"]
    assert b["history_missing"] == 1 and b["estimated_month_minor"] == 1100
    assert b["estimated_debt_minor"] == 1900


@pytest.mark.parametrize("action", ["site.on", "resume"])
def test_unpaired_resume_does_not_create_debt(db, action):
    c, pkg = setup(db, price=3100, at=ON)
    at = datetime(2026, 12, 8, tzinfo=pay.MSK)
    if action == "resume":
        db.add(ServicePackageEvent(client_id=c.id, package_id=pkg.id, action=action, created_at=at))
    else:
        db.add(AuditLog(client_id=c.id, actor_role="client", action=action, created_at=at))
    db.commit()
    b = commerce.build(db, ON)[0]["business"]
    assert b["pause_missing"] == 1 and b["estimated_month_minor"] is None and b["estimated_debt_minor"] is None


def test_list_and_card_name_the_tariff_and_marks(boss, petr, db, monkeypatch):  # noqa: F811
    """Первый экран «Финансов»: тариф со сроком и метки «Тест» и «Наш сайт»; закрытый пакет тарифом не считается."""
    monkeypatch.setattr(pay, "today", lambda: ON)
    client_id = cid(petr)

    def seen():
        items = boss.get("/api/admin/finance/clients").json()["items"]
        card = boss.get(f"/api/admin/finance/clients/{client_id}").json()
        item = next(i for i in items if i["id"] == client_id)
        assert [item[k] for k in ("plan", "test", "internal")] == [card[k] for k in ("plan", "test", "internal")]
        return item

    bare = seen()
    assert (bare["plan"], bare["test"], bare["internal"]) == (None, False, False)
    client = db.get(Client, uuid.UUID(client_id))
    client.test, client.internal = True, True
    pkg = ServicePackage(client_id=client.id, plan_title="Три месяца", articles_per_month=30, term_months=3,
                         start_day=date(2026, 12, 1), kind="paid", price_minor=PRICE)
    db.add(pkg)
    db.commit()
    row = seen()
    assert (row["plan"]["title"], row["plan"]["ends_on"], row["test"], row["internal"]) == (
        "Три месяца", "2027-02-28", True, True)
    assert "price_minor" not in row["plan"]  # цена остается в commerce
    pkg.closed_at, pkg.closed_reason = now(), "ended"
    db.commit()
    assert seen()["plan"] is None


def swap(db, client, price=PRICE * 3, apm=60, **over):
    """Замена тарифа сегодня с заданной ценой и объемом."""
    plan = plan_of(db, apm=apm, term=1, title="Н-" + uuid.uuid4().hex[:6])
    plan.price_minor = price
    db.commit()
    pkg, _ = sp.assign(db, client.id, None, plan.id, over.pop("started", ON), at=ON, carry_over=False, **over)
    db.commit()
    return pkg


def test_upgrade_without_extra_payment_is_shown(db):
    """Приемка PR 1682: менеджер сменил оплаченному клиенту тариф, а денег за новый никто не вносил."""
    client, old = setup(db, at=ON)
    paid(db, client, date(2026, 12, 1), date(2026, 12, 31))
    assert "upgrade" not in one(db, client)
    new = swap(db, client)
    row = one(db, client)
    assert row["finance_status"] == "paid" and row["price_minor"] == PRICE * 3
    assert row["upgrade"] == {"title": old.plan_title, "price_minor": PRICE, "articles_per_month": 30,
                              "new_articles_per_month": 60, "changed_on": sp.local_day(new.created_at).isoformat()}
    # остальных клиентов это не касается, в общем списке та же строка
    other, _ = setup(db, at=ON)
    paid(db, other, date(2026, 12, 1), date(2026, 12, 31))
    per = commerce.build(db, ON)[1]
    assert per[client.id]["upgrade"] == row["upgrade"] and "upgrade" not in per[other.id]
    # доплата за тот же период снимает строку, ее отмена возвращает
    db.add(extra := ClientPayment(client_id=client.id, amount_minor=1, paid_on=ON, period_from=ON,
                                  period_to=date(2026, 12, 31)))
    db.commit()
    assert "upgrade" not in one(db, client)
    extra.voided_at, extra.void_reason = now(), "ошибка"
    db.commit()
    assert "upgrade" in one(db, client)


def test_upgrade_ignores_payment_for_next_period_and_ends_with_paid_one(db):
    client, _ = setup(db, months=3, at=ON)
    paid(db, client, date(2026, 12, 1), date(2026, 12, 31))
    swap(db, client, months=3)
    paid(db, client, date(2027, 1, 1), date(2027, 1, 31), received=ON)
    assert "upgrade" in one(db, client)  # следующий месяц оплачен по-новому, этот нет
    assert "upgrade" in commerce.build(db, date(2026, 12, 31), [client.id])[1][client.id]
    assert "upgrade" not in commerce.build(db, date(2027, 1, 1), [client.id])[1][client.id]


@pytest.mark.parametrize("price,apm,shown", [
    (PRICE + 1, 30, True), (PRICE, 31, True), (None, 31, True), (PRICE - 1, 31, True),  # больше статей за те же деньги
    (PRICE, 30, False), (PRICE - 1, 30, False), (None, 30, False), (PRICE - 1, 10, False)])
def test_upgrade_means_dearer_or_more_articles(db, price, apm, shown):
    client, _ = setup(db, at=ON)
    paid(db, client, date(2026, 12, 1), date(2026, 12, 31))
    swap(db, client, price, apm)
    assert ("upgrade" in one(db, client)) is shown


def test_upgrade_is_silent_when_the_sum_already_fits(db):
    """Внесли сразу по новой цене, тариф поправили потом. Сумма считается за месяц, части одного месяца складываются."""
    client, _ = setup(db, months=3, at=ON)
    db.add(ClientPayment(client_id=client.id, amount_minor=PRICE * 6, paid_on=ON, period_from=date(2026, 12, 1),
                         period_to=date(2027, 2, 28)))
    db.commit()
    swap(db, client, PRICE * 2, months=3)
    assert "upgrade" not in one(db, client)
    swap(db, client, PRICE * 2 + 1, months=3)
    assert "upgrade" in one(db, client)
    parts, _ = setup(db, at=ON)
    paid(db, parts, date(2026, 12, 1), date(2026, 12, 31))
    paid(db, parts, date(2026, 12, 1), date(2026, 12, 31))
    swap(db, parts, PRICE * 2)
    assert "upgrade" not in one(db, parts)


def test_upgrade_compares_with_the_tariff_of_the_payment(db):
    """Замены подряд: сравнение с оплаченным тарифом, а не с соседним; возврат к нему доплаты не требует."""
    client, old = setup(db, at=ON)
    paid(db, client, date(2026, 12, 1), date(2026, 12, 31))
    swap(db, client, PRICE * 3)
    swap(db, client, PRICE * 2)
    assert one(db, client)["upgrade"]["title"] == old.plan_title
    swap(db, client, PRICE, 30)
    assert "upgrade" not in one(db, client)


def test_upgrade_after_trial_or_early_payment_is_the_paid_tariff(db):
    """Оплату внесли в пробный период или до тарифа: она за первый платный тариф, а не «без доплаты»."""
    client, _ = setup(db, kind="trial", at=ON)
    paid(db, client, date(2026, 12, 1), date(2026, 12, 31))
    first = swap(db, client, PRICE * 2)
    assert "upgrade" not in one(db, client)
    swap(db, client, PRICE * 4)
    assert one(db, client)["upgrade"]["title"] == first.plan_title
    early, _ = make_client(db)
    paid(db, early, date(2026, 12, 1), date(2026, 12, 31))
    swap(db, early, PRICE * 2)
    assert "upgrade" not in one(db, early)


def test_upgrade_before_first_article_and_before_start(db):
    """Срок не идет: сравнивается первый оплаченный месяц, а два месяца подряд не складываются в одну цену."""
    client, pkg = setup(db, months=2, at=ON)
    pkg.awaits_first_article = True
    paid(db, client, date(2026, 12, 20), date(2027, 1, 19), received=ON)
    paid(db, client, date(2027, 1, 20), date(2027, 2, 19), received=ON)
    swap(db, client, PRICE * 2, months=2).awaits_first_article = True
    db.commit()
    assert "upgrade" in one(db, client)
    future = date(2027, 1, 10)
    later, _ = setup(db, started=future, at=ON)
    paid(db, later, future, date(2027, 2, 9), received=ON)
    swap(db, later, started=future)
    assert "upgrade" in one(db, later)


def test_upgrade_counts_only_received_rubles_of_this_contract(db):
    """Доплата с датой в будущем еще не поступила, чужая валюта с ценой в рублях не сравнивается, а оплата прошлого
    договора к новому сроку не относится. Кончается оплаченный период: строка остается."""
    client, _ = setup(db, at=ON)
    paid(db, client, date(2026, 12, 1), date(2026, 12, 20))
    swap(db, client)
    paid(db, client, date(2026, 12, 1), date(2026, 12, 20), received=ON + timedelta(days=1))
    assert (one(db, client)["finance_status"], "upgrade" in one(db, client)) == ("expiring", True)
    foreign, _ = setup(db, at=ON)
    db.add(ClientPayment(client_id=foreign.id, amount_minor=PRICE * 9, currency="USD", paid_on=ON,
                         period_from=date(2026, 12, 1), period_to=date(2026, 12, 31)))
    db.commit()
    swap(db, foreign)
    assert "upgrade" in one(db, foreign)
    # прошлый договор кончился до начала этого: его большая сумма новый срок не закрывает
    again, pkg = setup(db, started=date(2026, 12, 5), at=ON)
    db.add(ClientPayment(client_id=again.id, amount_minor=PRICE * 9, paid_on=date(2026, 11, 1),
                         period_from=date(2026, 11, 1), period_to=date(2026, 11, 30)))
    paid(db, again, date(2026, 12, 5), date(2027, 1, 4))
    pkg.awaits_first_article = True
    db.commit()
    swap(db, again, started=date(2026, 12, 5)).awaits_first_article = True
    db.commit()
    assert "upgrade" in one(db, again)


def test_upgrade_extra_payment_before_first_article(db):
    """Срок не идет, доплату внесли за часть первого оплаченного месяца: этого достаточно."""
    client, pkg = setup(db, at=ON)
    pkg.awaits_first_article = True
    paid(db, client, date(2026, 12, 1), date(2026, 12, 31))
    swap(db, client, PRICE * 2).awaits_first_article = True
    db.commit()
    assert "upgrade" in one(db, client)
    paid(db, client, ON, date(2026, 12, 25))
    assert "upgrade" not in one(db, client)


@pytest.mark.parametrize("start,end,months", [
    (date(2026, 12, 1), date(2027, 1, 1), 1), (date(2026, 11, 30), date(2026, 12, 30), 1),
    (date(2026, 12, 1), date(2026, 12, 14), 1), (date(2026, 12, 1), date(2027, 11, 30), 12)])
def test_upgrade_month_price_of_uneven_period(db, start, end, months):
    """Лишний день в периоде не делает из месяца два: цена за месяц не занижается вдвое."""
    client, _ = setup(db, started=start, months=months, at=ON)
    db.add(ClientPayment(client_id=client.id, amount_minor=PRICE * 2 * months, paid_on=start, period_from=start,
                         period_to=end))
    db.commit()
    swap(db, client, PRICE * 2, months=months)
    assert "upgrade" not in one(db, client)
    swap(db, client, PRICE * 2 + 1, months=months)
    assert "upgrade" in one(db, client)
