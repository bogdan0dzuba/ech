"""Операции счетов из банка в «Финансы» (Issue #1613). Поддельный банк, без сети."""
import ssl
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi import HTTPException
from helpers import ORIGIN, sign_in
from notify_support import make_user
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import OperationalError
from test_bank_income import BANK_TOKEN, BOX, OWN_INN, RS, FakeBank, op
from test_client_payments import add
from test_person_locks import meet, staff_site

from echo_api import bank_api, bank_income
from echo_api.database import session_factory
from echo_api.finance import bank_sync, business, costs, payment_routes, receipt_routes, reports, view_routes
from echo_api.finance import payments as pay
from echo_api.finance.cost_models import SiteCost
from echo_api.finance.models import (
    ClientPayment,
    FinAccount,
    FinBalanceCheck,
    FinCategory,
    FinImport,
    FinTransaction,
    visible,
)
from echo_api.models import AppUser, BankFeed, Client, PlatformAuditLog, now
from echo_api.notify import sender

H = {"Origin": ORIGIN}
CARD = "4081781000000000" + "7777"


@pytest.fixture(autouse=True)
def clean(db):
    yield
    db.rollback()
    db.execute(text("TRUNCATE finance.fin_transaction, finance.fin_import, finance.fin_category, finance.fin_account "
                    "CASCADE"))
    db.commit()


class Bank(FakeBank):
    """Плюс остаток счета, начало окна, непонятный ответ и повод вмешаться посреди чтения."""

    def __init__(self):
        super().__init__()
        self.balance = {}
        self.on_statement = self.on_accounts = None
        self.garbled = None

    def __call__(self, path, headers):
        self.accounts = [{**a, **({"balance": {"balance": self.balance[a["accountNumber"]]}}
                                  if a["accountNumber"] in self.balance else {})} for a in self.accounts]
        if bank_api.STATEMENT_PATH in path and self.on_statement:
            self.on_statement()
        if path == bank_api.ACCOUNTS_PATH and self.on_accounts:
            self.on_accounts()
        status, body = super().__call__(path, headers)
        return status, b"{}" if self.garbled and self.garbled in path else body

    def since(self, number):
        return [q["from"] for p, q in self.calls if p == bank_api.STATEMENT_PATH and q["accountNumber"] == number]


@pytest.fixture
def bank(db):
    b = Bank()
    boss = make_user(db, "boss", role="super_admin")
    db.commit()
    bank_income.set_token(db, boss, BANK_TOKEN, b)
    b.calls.clear()
    return b


def day(days_ago=0, clock="09:00:00"):
    return (now().astimezone(bank_api.MSK) - timedelta(days=days_ago)).strftime(f"%Y-%m-%dT{clock}+03:00")


def spent(op_id, amount="1000.00", **over):
    return op(op_id, amount, **{"typeOfOperation": "Debit", "operationDate": day(1), "payPurpose": "Хостинг",
                                "payer": {"inn": OWN_INN, "acct": RS},
                                "receiver": {"name": "ООО «Хостер»", "inn": "7707083893", "acct": "9"}, **over})


def came(op_id, amount="45000.00", **over):
    return op(op_id, amount, **{"operationDate": day(1), **over})


def go(db, bank, again=True):
    db.rollback()
    if again:
        db.execute(text("UPDATE bank_feed SET ledger_at = NULL"))
        db.commit()
    counts = bank_sync.run(session_factory(), bank)
    db.rollback()
    db.expire_all()
    return counts


def live(db):
    """Что видят отчеты и списки."""
    return list(db.scalars(select(FinTransaction).where(visible())
                           .order_by(FinTransaction.direction, FinTransaction.amount_minor, FinTransaction.bank_ref)))


def account(db, number=RS):
    return db.scalar(select(FinAccount).where(FinAccount.bank_last4 == number[-4:]))


def feed(db):
    return db.scalar(select(BankFeed))


def test_incomes_and_expenses_reach_the_report_once(db, bank):
    bank.ops[RS] = [came("in"), spent("out", "990.50")]
    assert go(db, bank)["added"] == 2
    assert go(db, bank)["added"] == 0
    income, out = live(db)
    assert (income.direction, income.amount_minor, income.counterparty_name) == ("in", 4500000, "ООО «Ромашка»")
    assert (out.direction, out.amount_minor, out.counterparty_name) == ("out", 99050, "ООО «Хостер»")
    assert out.counterparty_inn == "7707083893" and out.purpose == "Хостинг" and out.bank_ref == "out"
    assert out.status == "new" and out.category_id is None and out.occurred_on == date.fromisoformat(day(1)[:10])
    acc = account(db)
    assert (acc.name, acc.currency, acc.bank_error) == ("Основной, …1111", "RUB", None)
    assert RS not in repr([getattr(acc, c.key) for c in FinAccount.__table__.columns])
    rub = reports.dds(db, reports.parse_period(day(1)[:4]))["currencies"][0]
    assert (rub["in_minor"], rub["out_minor"], rub["complete"]) == (4500000, 99050, True)
    assert rub["uncategorized"]["count"] == 2


def test_own_transfer_is_marked_but_withdrawal_to_personal_card_waits_for_a_person(db, bank):
    bank.ops[RS] = [spent("box", "500", receiver={"inn": OWN_INN, "acct": BOX}),
                    spent("card", "700", receiver={"inn": OWN_INN, "acct": CARD, "name": "Иванова Е."})]
    bank.ops[BOX] = [came("box", "500", payer={"inn": OWN_INN, "acct": RS})]
    go(db, bank)
    marked = {t.amount_minor: t.category_id for t in live(db) if t.direction == "out"}
    transfer = db.scalar(select(FinCategory).where(FinCategory.direction == "transfer"))
    assert marked == {50000: transfer.id, 70000: None}
    rub = reports.dds(db, reports.parse_period(day(1)[:4]))["currencies"][0]
    assert (rub["in_minor"], rub["out_minor"]) == (0, 70000)
    assert (rub["transfers"]["in_minor"], rub["transfers"]["out_minor"]) == (50000, 50000)


def test_person_label_survives_and_switched_off_transfer_is_respected(db, bank):
    bank.ops[RS] = [spent("box", "500", receiver={"inn": OWN_INN, "acct": BOX})]
    go(db, bank)
    [tx] = live(db)
    tx.category_id, tx.status, tx.note = None, "new", "это займ"
    db.scalar(select(FinCategory).where(FinCategory.direction == "transfer")).is_active = False
    db.commit()
    bank.ops[RS].append(spent("box2", "600", receiver={"inn": OWN_INN, "acct": BOX}))
    go(db, bank)
    assert [(t.category_id, t.note) for t in live(db)] == [(None, "это займ"), (None, "")]
    assert db.query(FinCategory).filter(FinCategory.direction == "transfer").count() == 1


def test_night_operation_with_a_new_number_keeps_its_label(db, bank):
    bank.ops[RS] = [spent("old", operationDate=day(1)), spent("twin", operationDate=day(5))]
    go(db, bank)
    row = db.scalar(select(FinTransaction).where(FinTransaction.bank_ref == "old"))
    row.note, first = "сервер", row.id
    db.commit()
    bank.ops[RS][0] = spent("renamed", operationDate=day(0, "00:30:00"))
    assert go(db, bank)["added"] == 0
    row = db.get(FinTransaction, first)
    assert (row.bank_ref, row.note, row.deleted_at) == ("renamed", "сервер", None)
    assert row.occurred_on == date.fromisoformat(day(0)[:10])
    bank.ops[RS][0] = spent("third", operationDate=day(3))  # та же сумма, но другой день: другая операция
    counts = go(db, bank)
    assert (counts["added"], counts["removed"]) == (1, 1)


def test_vanished_operation_is_hidden_and_comes_back_with_its_label(db, bank):
    bank.ops[RS] = [spent("a"), spent("b", "2000")]
    go(db, bank)
    row = next(t for t in live(db) if t.bank_ref == "b")
    row.note, kept = "реклама", row.id
    db.commit()
    bank.ops[RS] = [spent("a")]
    assert go(db, bank)["removed"] == 1
    assert [t.bank_ref for t in live(db)] == ["a"]
    bank.ops[RS] = [spent("a"), spent("b", "2000")]
    go(db, bank)
    assert db.get(FinTransaction, kept).deleted_at is None and db.get(FinTransaction, kept).note == "реклама"
    bank.ops[RS] = []  # пустой ответ вместо известных операций это сбой банка
    go(db, bank)
    assert len(live(db)) == 2 and account(db).bank_error == "bad_answer" and feed(db).ledger_error == "account"
    bank.ops[RS] = [spent("a"), spent("b", "2000")]
    go(db, bank)
    assert account(db).bank_error is None and feed(db).ledger_error is None


def test_only_operation_of_the_window_cancelled_by_the_bank(db, bank):
    if (reports.today() - bank_sync.REREAD - timedelta(days=5)) < bank_sync.LEDGER_FROM:
        pytest.skip("окно чтения еще начинается с начала учета")
    bank.ops[RS] = [came("early", operationDate=day(15)), came("wrong", "500")]
    go(db, bank)
    go(db, bank)
    early, bank.ops[RS] = bank.ops[RS][0], []
    bank.on_statement = lambda: bank.ops.update({RS: [early] if bank.calls[-1][0] == bank_api.STATEMENT_PATH else []})
    bank.calls.clear()
    assert go(db, bank)["removed"] == 1  # окно пусто, с начала года операции есть: это отмена, а не сбой
    assert bank.since(RS)[1] == "2025-12-31T21:00:00Z"
    assert [t.bank_ref for t in live(db)] == ["early"] and account(db).bank_error is None


def test_empty_statement_is_believed_only_with_the_opening_balance(db, bank):
    bank.ops[RS], bank.balance[RS] = [came("wrong", "500")], 700
    go(db, bank)
    assert account(db).opening_balance_minor == 20000
    bank.ops[RS] = []
    go(db, bank)
    assert len(live(db)) == 1 and account(db).bank_error == "bad_answer"
    bank.balance[RS], bank.ops[RS] = 200, [came("odd", typeOfOperation="?")]
    go(db, bank)
    assert len(live(db)) == 1 and account(db).bank_error == "bad_answer"
    bank.ops[RS] = []
    account(db).opening_date = bank_sync.LEDGER_FROM + timedelta(days=1)  # остаток на другой день ничего не доказывает
    db.commit()
    go(db, bank)
    assert len(live(db)) == 1
    account(db).opening_date = bank_sync.LEDGER_FROM
    db.commit()
    assert go(db, bank)["removed"] == 1
    assert live(db) == [] and account(db).bank_error is None
    [rub] = reports.dds(db, reports.parse_period(day(1)[:4]))["currencies"]
    assert (rub["in_minor"], rub["complete"]) == (0, True)
    bank.balance[RS] = 999
    go(db, bank)
    assert account(db).bank_error is None  # известных операций уже нет: пустая выписка обычна


def test_empty_statement_of_an_account_with_zero_total_proves_nothing(db, bank):
    bank.ops[RS], bank.balance[RS] = [came("in", "10"), spent("out", "10")], 0
    go(db, bank)
    kept, bank.ops[RS] = bank.ops[RS], []
    go(db, bank)
    assert len(live(db)) == 2 and account(db).bank_error == "bad_answer"
    bank.ops[RS] = kept
    go(db, bank)
    assert len(live(db)) == 2 and account(db).bank_error is None


@pytest.mark.parametrize("passes", [1, 2, 5])
def test_old_operations_return_after_a_long_failure_of_the_bank(db, bank, passes):
    full = [came("in", "10", operationDate=day(60)), spent("out", "3", operationDate=day(59)), came("new", "5")]
    bank.ops[RS], bank.balance[RS] = full, 12
    go(db, bank)
    go(db, bank)
    bank.ops[RS], bank.balance[RS] = [], 0  # остаток вернулся к начальному, выписка пуста: похоже на отмену
    for _ in range(passes):
        go(db, bank)
    assert live(db) == []
    since = account(db).bank_read_from
    bank.ops[RS], bank.balance[RS] = [o for o in full if o["operationDate"][:10] >= since.isoformat()], 12
    go(db, bank)
    assert {t.bank_ref for t in live(db)} == {"in", "out", "new"}
    assert account(db).bank_read_from > bank_sync.LEDGER_FROM


def test_quiet_new_account_does_not_hold_the_window(db, bank):
    bank.ops[BOX] = [came("other")]
    go(db, bank)
    db.add(FinTransaction(account_id=account(db).id, direction="out", amount_minor=5, currency="RUB", is_manual=True,
                          dedup_key="руками", occurred_on=reports.today(), status="new"))
    db.commit()
    account(db).bank_read_from = None
    db.commit()
    go(db, bank)
    assert account(db).bank_read_from == max(reports.today() - bank_sync.REREAD, bank_sync.LEDGER_FROM)


def test_tomorrow_is_possible_and_the_day_after_is_not(db, bank):
    bank.ops[RS] = [came("tomorrow", operationDate=day(-1)), came("later", operationDate=day(-2))]
    assert go(db, bank)["unclear"] == 1
    assert [t.bank_ref for t in live(db)] == ["tomorrow"]


def test_operation_before_the_window_does_not_give_its_row_away(db, bank):
    if reports.today() - timedelta(days=11) < bank_sync.LEDGER_FROM:
        pytest.skip("окно чтения еще начинается с начала учета")
    bank.ops[RS] = [spent("old", operationDate=day(11))]
    go(db, bank)
    bank.ops[RS] = [spent("new", operationDate=day(10))]
    assert go(db, bank)["added"] == 1
    assert {t.bank_ref for t in live(db)} == {"old", "new"}


def test_operation_back_under_a_new_number_keeps_its_label(db, bank):
    bank.ops[RS] = [spent("a"), spent("old", "2000")]
    go(db, bank)
    row = next(t for t in live(db) if t.bank_ref == "old")
    row.note, first = "реклама", row.id
    db.commit()
    bank.ops[RS] = [spent("a")]
    go(db, bank)
    bank.ops[RS] = [spent("a"), spent("new", "2000")]
    counts = go(db, bank)
    assert (counts["added"], counts["removed"]) == (0, 0)
    [row] = [t for t in live(db) if t.amount_minor == 200000]
    assert (row.id, row.bank_ref, row.note) == (first, "new", "реклама")


@pytest.mark.parametrize("kind", ["Credit", "?"])
@pytest.mark.parametrize("when", ["9999-12-31T23:00:00Z", "0001-01-01T00:00:00+03:00", "2099-05-05T12:00:00+03:00"])
def test_impossible_date_is_unclear_and_does_not_stop_the_other_account(db, bank, when, kind):
    bank.ops[RS], bank.balance[RS] = [came("ok"), came("odd", operationDate=when, typeOfOperation=kind)], 100
    bank.ops[BOX] = [came("box", "7")]
    assert go(db, bank)["unclear"] == 1
    assert sorted(t.bank_ref for t in live(db)) == ["box", "ok"]
    assert account(db).bank_error == "bad_answer" and account(db).opening_date is None
    [rub] = reports.dds(db, reports.parse_period(day(1)[:7]))["currencies"]
    assert rub["complete"] is False


def test_one_number_with_two_sums_is_unclear(db, bank):
    bank.ops[RS] = [came("x", "10"), came("x", "20"), spent("y", "5"), came("y", "6"), spent("z", "7"), came("z", "7")]
    assert go(db, bank)["unclear"] == 1  # приход и расход с одним номером это возврат, оба понятны
    assert [t.bank_ref for t in live(db)] == ["y", "z", "y", "z"] and account(db).bank_error == "bad_answer"


def test_new_number_goes_to_the_row_still_in_the_report(db, bank):
    bank.ops[RS] = [spent("k", "1"), spent("a"), spent("b")]
    go(db, bank)
    kept = next(t.id for t in live(db) if t.bank_ref == "b")
    bank.ops[RS] = [spent("k", "1"), spent("b")]
    go(db, bank)
    bank.ops[RS] = [spent("k", "1"), spent("c")]
    counts = go(db, bank)
    assert (counts["added"], counts["removed"]) == (0, 0)
    assert [t.bank_ref for t in live(db)] == ["k", "c"] and live(db)[1].id == kept


def test_quiet_account_is_read_from_its_window_only(db, bank):
    if reports.today() - timedelta(days=15) < bank_sync.LEDGER_FROM:
        pytest.skip("окно чтения еще начинается с начала учета")
    bank.ops[RS] = [came("early", operationDate=day(15))]
    go(db, bank)
    account(db).bank_read_from = max(reports.today() - timedelta(days=12), bank_sync.LEDGER_FROM + timedelta(days=1))
    db.commit()
    bank.ops[RS] = []
    bank.calls.clear()
    go(db, bank)
    assert len(bank.since(RS)) == 1 and len(live(db)) == 1 and account(db).bank_error is None
    assert account(db).bank_read_from == reports.today() - bank_sync.REREAD


def test_operation_typed_by_a_person_is_not_touched(db, bank):
    bank.ops[RS] = [came("in")]
    go(db, bank)
    acc = account(db)
    db.add(FinTransaction(account_id=acc.id, direction="out", amount_minor=5, currency="RUB", is_manual=True,
                          dedup_key="руками", occurred_on=reports.today(), status="new"))
    db.commit()
    assert go(db, bank)["removed"] == 0
    assert len(live(db)) == 2


def test_vanished_operation_of_the_first_day_of_the_books(db, bank):
    first = bank_sync.LEDGER_FROM.isoformat() + "T12:00:00+03:00"
    bank.ops[RS] = [came("in"), spent("first", operationDate=first)]
    go(db, bank)
    account(db).bank_read_from = None
    db.commit()
    bank.ops[RS] = [came("in")]
    assert go(db, bank)["removed"] == 1  # раньше начала учета операция сдвинуться не могла


def test_operation_moved_to_the_next_month_changes_its_import(db, bank):
    turn = reports.today().replace(day=1)
    before = turn - timedelta(days=1)
    if before < bank_sync.LEDGER_FROM:
        pytest.skip("прошлого месяца в учете нет")
    bank.ops[RS] = [spent("night", operationDate=before.isoformat() + "T23:00:00+03:00")]
    go(db, bank)
    account(db).bank_read_from = None
    db.commit()
    bank.ops[RS] = [spent("morning", operationDate=turn.isoformat() + "T01:00:00+03:00")]
    go(db, bank)
    [row] = live(db)
    assert row.occurred_on == turn and db.get(FinImport, row.import_id).period_from == turn


def test_operation_fields_have_second_places(db, bank):
    long = "n" * 200
    bank.ops[RS] = [spent(long, receiver={}, payPurpose="", description="Комиссия",
                          counterParty={"name": "Банк", "inn": "7710140679", "account": BOX})]
    go(db, bank)
    [row] = live(db)
    assert (row.counterparty_name, row.counterparty_inn, row.purpose) == ("Банк", "7710140679", "Комиссия")
    assert row.bank_ref == long[:120] and row.status == "categorized"  # счет получателя свой


def test_identical_payments_are_all_counted(db, bank):
    bank.ops[RS] = [spent("a"), spent("b"), spent("a")]  # третья: та же операция во второй порции
    go(db, bank)
    assert len(live(db)) == 2
    bank.ops[RS] = [spent("c"), spent("d")]
    counts = go(db, bank)
    assert (counts["added"], counts["removed"]) == (0, 0)
    assert sorted(t.bank_ref for t in live(db)) == ["c", "d"]


def test_opening_balance_comes_from_the_bank_balance(db, bank):
    bank.ops[RS], bank.balance[RS] = [came("in", "300.00"), spent("out", "100.00")], 1200.55
    go(db, bank)
    acc = account(db)
    assert (acc.opening_date, acc.opening_balance_minor, acc.bank_balance_minor) == (
        bank_sync.LEDGER_FROM, 100055, 120055)
    assert account(db, BOX).opening_date is None  # банк остаток не назвал: нет данных, а не ноль
    latest = reports.latest_balance(db, acc, reports.statements(db)[acc.id], reports.today())
    assert latest["amount_minor"] == 120055
    acc.opening_balance_minor = 5  # поправил человек
    db.commit()
    go(db, bank)
    assert account(db).opening_balance_minor == 5


def test_balance_that_moved_during_reading_is_not_used(db, bank):
    bank.ops[RS], bank.balance[RS] = [came("in", "300.00")], 300

    def move():
        bank.balance[RS] = 301

    bank.on_statement = move
    go(db, bank)
    assert account(db).opening_date is None and account(db).bank_balance_minor is None


def test_unclear_operation_makes_its_month_incomplete_and_holds_the_window(db, bank):
    today = now().astimezone(bank_api.MSK).date()
    odd_day = max(today - timedelta(days=40), bank_sync.LEDGER_FROM)
    bank.ops[RS] = [came("ok"), came("odd", typeOfOperation="?", operationDate=odd_day.isoformat() + "T12:00:00+03:00")]
    bank.balance[RS] = 100
    assert go(db, bank)["unclear"] == 1
    acc = account(db)
    assert acc.bank_error == "bad_answer" and acc.opening_date is None
    assert acc.bank_read_from == max(odd_day - bank_sync.EDGE, bank_sync.LEDGER_FROM)
    [bad] = db.scalars(select(FinImport).where(FinImport.rows_error > 0))
    assert bad.period_from == odd_day.replace(day=1) and bad.account_id == acc.id
    bank.ops[RS][1] = came("odd", operationDate=odd_day.isoformat() + "T12:00:00+03:00")
    go(db, bank)
    assert len(live(db)) == 2 and account(db).bank_error is None
    assert db.scalar(select(FinImport.id).where(FinImport.rows_error > 0)) is None
    assert account(db).bank_read_from == max(today - bank_sync.REREAD, bank_sync.LEDGER_FROM)


@pytest.mark.parametrize("over", [
    {"operationDate": None}, {"accountAmount": None}, {"accountAmount": 0}, {"accountAmount": 10.005},
    {"accountAmount": None, "operationAmount": 5, "operationCurrencyDigitalCode": "840"}, {"operationId": ""}])
def test_operation_without_what_the_report_needs_is_not_guessed(db, bank, over):
    bank.ops[RS] = [came("ok"), spent("odd", **over)]
    assert go(db, bank)["unclear"] == 1
    assert [t.bank_ref for t in live(db)] == ["ok"]


def test_window_is_held_by_the_earliest_unclear_operation(db, bank):
    today = reports.today()
    first, last = (max(today - timedelta(days=n), bank_sync.LEDGER_FROM) for n in (40, 1))
    bank.ops[RS] = [came(d.isoformat(), typeOfOperation="?", operationDate=d.isoformat() + "T12:00:00+03:00")
                    for d in (last, first)]
    go(db, bank)
    assert account(db).bank_read_from == max(first - bank_sync.EDGE, bank_sync.LEDGER_FROM)


def test_operation_of_unknown_day_makes_every_read_month_incomplete(db, bank):
    bank.ops[RS] = [spent("odd", operationDate=None)]
    go(db, bank)
    acc = account(db)
    assert acc.bank_read_from == bank_sync.LEDGER_FROM
    assert {i.rows_error for i in db.scalars(select(FinImport).where(FinImport.account_id == acc.id))} == {1}


def test_amount_forms(db, bank):
    bank.ops[RS] = [spent("minus", -10), spent("own", accountAmount=None, operationAmount="20.5"),
                    spent("hold", operationStatus="Authorization"),
                    spent("before", "70", operationDate="2025-12-31T23:59:59+03:00"),
                    spent("text", "30", receiver={"inn": "0", "name": "А\x00Б" + "я" * 400}, payPurpose="а\nб")]
    go(db, bank)
    rows = live(db)
    assert [t.amount_minor for t in rows] == [1000, 2050, 3000]
    assert rows[2].counterparty_inn == "" and len(rows[2].counterparty_name) == 300 and rows[2].purpose == "а б"


def test_reads_hourly_and_retries_silence_sooner(db, bank):
    go(db, bank)
    bank.calls.clear()
    go(db, bank, again=False)
    assert bank.calls == []

    def later(**kw):
        db.execute(text("UPDATE bank_feed SET ledger_at = :at"), {"at": now() - timedelta(**kw)})
        db.commit()
        bank.calls.clear()
        go(db, bank, again=False)
        return bool(bank.calls)

    assert not later(minutes=59) and later(minutes=61)
    bank.error = TimeoutError()
    later(minutes=61)
    assert feed(db).ledger_error == "unavailable"
    bank.error = None
    assert not later(minutes=9)
    assert later(minutes=11) and feed(db).ledger_error is None
    bank.error = ssl.SSLCertVerificationError()
    later(minutes=61)
    assert feed(db).ledger_error == "tls" and not later(minutes=9) and later(minutes=11)


def test_second_read_starts_ten_days_back(db, bank):
    go(db, bank)
    go(db, bank)
    start = max(now().astimezone(bank_api.MSK).date() - timedelta(days=10), bank_sync.LEDGER_FROM)
    midnight = datetime(start.year, start.month, start.day, tzinfo=bank_api.MSK).astimezone(UTC)
    assert bank.since(RS) == ["2025-12-31T21:00:00Z", midnight.strftime("%Y-%m-%dT%H:%M:%SZ")]


def test_one_refused_account_does_not_stop_the_other(db, bank):
    go(db, bank)
    bank.status[RS], bank.ops[BOX] = 403, [came("in")]
    counts = go(db, bank)
    assert (counts["refused"], counts["read"]) == (1, 1)  # по ним job_health отличает сбой одного счета от общего
    assert [t.bank_ref for t in live(db)] == ["in"]
    assert (account(db).bank_error, account(db, BOX).bank_error, feed(db).ledger_error) == ("refused", None, "account")
    bank.accounts = bank.accounts[1:]
    go(db, bank)
    assert (account(db).bank_error, feed(db).ledger_error) == ("missing", "account")


@pytest.mark.parametrize("trouble", ["refused", "bad_answer", "currency", "number", "silence"])
def test_account_never_read_makes_the_report_incomplete(db, bank, trouble):
    bank.ops[RS] = [came("in")]
    if trouble == "currency":
        bank.accounts[1]["currency"] = ""
    elif trouble == "number":
        bank.accounts[1]["accountNumber"] = "40802"
        bank.accounts.append(bank.accounts[1])  # два неотличимых счета это одна строка, а не сбой
    elif trouble == "silence":  # до второго счета проход не дошел
        bank.status[BOX] = 503
    elif trouble == "refused":
        bank.status[BOX] = 403
    else:
        bank.garbled = BOX
    go(db, bank)
    box = "Проект, без номера" if trouble == "number" else f"Проект, …{BOX[-4:]}"
    for period in (day(1)[:4], day(1)[:7]):
        report = reports.dds(db, reports.parse_period(period))
        [rub] = report["currencies"]
        assert (rub["complete"], rub["closing_minor"], rub["in_minor"]) == (False, None, 4500000)
        names = {a["name"]: a["coverage"]["state"] for a in report["accounts"]}
        assert names == {"Основной, …1111": "full", box: "none"}


def test_failed_page_writes_nothing(db, bank):
    bank.page, bank.ops[RS] = 1, [came("a"), came("b")]
    real, seen = bank.__call__, []

    def flaky(path, headers):
        if "cursor" in path:
            seen.append(path)
            raise TimeoutError
        return real(path, headers)

    db.rollback()
    counts = bank_sync.run(session_factory(), flaky)
    assert seen and counts["failed_unavailable"] == 1 and live(db) == []


def test_rejected_token_and_unreadable_key_are_named(db, bank):
    bank.status["accounts"] = 401
    go(db, bank)
    assert feed(db).ledger_error == "rejected"
    db.execute(text("UPDATE bank_feed SET token_enc = '\\x00'"))
    db.commit()
    go(db, bank)
    assert feed(db).ledger_error == "key_unreadable"


@pytest.mark.parametrize("when", ["on_accounts", "on_statement"])
def test_token_removed_during_reading_stops_the_pass(db, bank, when):
    bank.ops[RS] = [came("a")]

    def drop():
        with session_factory()() as other:
            other.execute(text("DELETE FROM bank_feed"))
            other.commit()

    setattr(bank, when, drop)
    go(db, bank)
    assert live(db) == [] and db.scalars(select(FinImport)).all() == []
    assert len(db.scalars(select(FinAccount)).all()) == (0 if when == "on_accounts" else 2)


def test_day_read_before_its_end_is_not_covered(db, bank):
    go(db, bank)
    acc = account(db)
    today = reports.today()
    assert reports.statements(db)[acc.id][-1].period_to == today
    late = db.scalar(select(FinImport).where(FinImport.account_id == acc.id, FinImport.period_to == today))
    late.period_to = today - timedelta(days=1)
    late.uploaded_at = now() - timedelta(days=1)
    late.period_from = min(late.period_from, today - timedelta(days=2))
    db.commit()
    assert reports.statements(db)[acc.id][-1].period_to == today - timedelta(days=2)
    late.uploaded_at = now()
    db.commit()
    assert reports.statements(db)[acc.id][-1].period_to == today - timedelta(days=1)


def test_screens_know_the_bank_account(db, bank, web, gw, monkeypatch):
    bank.ops[RS], bank.balance[RS] = [came("in")], 45000
    go(db, bank)
    db.execute(text("UPDATE app_user SET platform_role = 'client'"))
    db.commit()
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    r = web.get("/api/admin/finance").json()
    assert r["bank"]["error"] is None and r["bank"]["read_at"]
    acc = next(a for a in r["accounts"] if a["bank"]["last4"] == RS[-4:])
    assert acc["bank"] == {"last4": RS[-4:], "read_at": acc["bank"]["read_at"], "error": None,
                           "balance_minor": 4500000}
    up = web.post(f"/api/admin/finance/imports?account_id={acc['id']}", content=b"x", headers=H)
    assert (up.status_code, up.json()["error"]) == (409, "bank_account")
    item = next(i for i in web.get("/api/admin/finance/imports").json()["items"] if i["rows_total"])
    assert item["source"] == "api" and item["filename"].startswith("Т-Банк, ")
    no = web.post(f"/api/admin/finance/imports/{item['id']}/reject", headers=H)
    assert (no.status_code, no.json()["error"]) == (409, "bank_import")
    assert len(live(db)) == 1


def test_journal_and_output_have_no_sums_or_names(db, bank, capsys, monkeypatch):
    bank.ops[RS] = [came("in", "45123.45")]
    monkeypatch.setattr(bank_api, "https_transport", bank)
    sender.main()
    out = capsys.readouterr()
    db.rollback()
    assert "ledger_added=1" in out.out
    details = str([(a.action, a.detail) for a in db.scalars(select(PlatformAuditLog))])
    for secret in ("45123", "4512345", "Ромашка", RS, "7707083893"):
        assert secret not in details + out.out + out.err


def test_broken_reading_does_not_stop_digests(db, bank, capsys, monkeypatch):
    def broken(_factory):
        raise RuntimeError(RS)

    monkeypatch.setattr(bank_sync, "run", broken)
    monkeypatch.setattr(bank_api, "https_transport", bank)
    assert sender.main() == 0
    out = capsys.readouterr()
    assert "ledger_error=1" in out.out and RS not in out.out + out.err


def test_account_currency_must_be_known_and_stay_the_same(db, bank):
    bank.accounts[1]["currency"] = "000"
    go(db, bank)
    box = account(db, BOX)
    assert (box.currency, box.bank_error, box.bank_read_at, feed(db).ledger_error) == ("RUB", "bad_answer", None,
                                                                                    "account")
    bank.accounts[1]["currency"] = "840"
    go(db, bank)
    assert (account(db, BOX).currency, account(db, BOX).bank_error) == ("USD", None)
    bank.accounts[0]["currency"], bank.ops[RS] = "840", [came("in")]
    go(db, bank)
    assert live(db) == [] and account(db).bank_error == "bad_answer"


def test_late_operation_from_before_the_window_gets_its_month(db, bank):
    go(db, bank)
    bank.ops[RS] = [spent("late", operationDate=day(45))]
    go(db, bank)
    [tx] = live(db)
    imp = db.get(FinImport, tx.import_id)
    assert imp.period_from == tx.occurred_on.replace(day=1) and imp.rows_total == 1


def test_operation_at_the_edge_of_the_window_is_not_called_vanished(db, bank):
    bank.ops[RS] = [spent("edge", operationDate=day(9)), spent("inside", "5", operationDate=day(7)), came("in")]
    go(db, bank)
    bank.ops[RS] = [came("in")]
    assert go(db, bank)["removed"] == 1
    assert {t.bank_ref for t in live(db)} == {"edge", "in"}
    totals = db.scalars(select(FinImport.rows_total).where(FinImport.account_id == account(db).id))
    assert sum(totals) == 2  # удаленная в числе строк месяца не считается


def test_account_read_longest_ago_goes_first(db, bank):
    go(db, bank)
    account(db, BOX).bank_read_at = now() - timedelta(days=1)
    db.commit()
    bank.calls.clear()
    go(db, bank)
    assert [q["accountNumber"] for p, q in bank.calls if p == bank_api.STATEMENT_PATH] == [BOX, RS]


def test_new_token_is_read_on_the_next_pass(db, bank):
    from echo_api.models import AppUser

    bank.status[BOX] = 403
    go(db, bank)
    assert feed(db).ledger_error == "account"
    bank.status.clear()
    boss = db.scalar(select(AppUser))
    bank_income.set_token(db, boss, BANK_TOKEN, bank)
    assert (feed(db).ledger_at, feed(db).ledger_error) == (None, None)

    def replace():
        bank.on_statement = None
        with session_factory()() as other:
            bank_income.set_token(other, other.get(AppUser, boss.id), BANK_TOKEN, bank)

    bank.on_statement = replace  # заменили посреди прохода: итог прежнего токена к новому не относится
    go(db, bank, again=False)
    assert feed(db).ledger_at is None

    def replace_and_fail():
        replace()
        raise TimeoutError

    bank.on_statement = replace_and_fail
    go(db, bank, again=False)
    assert (feed(db).ledger_at, feed(db).ledger_error) == (None, None)


def test_day_is_counted_by_moscow(db, bank):
    bank.ops[RS] = [came("night", operationDate="2026-05-31T22:30:00Z"), came("date", operationDate="2026-06-02")]
    go(db, bank)
    assert {t.bank_ref: str(t.occurred_on) for t in live(db)} == {"night": "2026-06-01", "date": "2026-06-02"}


def test_only_bank_reading_cuts_the_last_day(db, bank):
    go(db, bank)
    acc, yesterday = account(db), reports.today() - timedelta(days=1)
    db.execute(text("DELETE FROM finance.fin_import"))
    for source in ("api", "file"):
        db.add(FinImport(account_id=acc.id, filename=source, sha256=source, source=source, status="confirmed",
                         period_from=yesterday, period_to=yesterday, uploaded_at=now() - timedelta(days=1)))
    db.commit()
    assert [s.filename for s in reports.statements(db)[acc.id]] == ["file"]


# ---------- выбор счетов ----------
def choose(db, *last4, **lists):
    """choose(db, "2222"): одно на все. show=[...], notify=[...]: показ и сообщения отдельно."""
    boss = db.scalar(select(AppUser).where(AppUser.platform_role == "super_admin"))
    found = {a["last4"]: a["key"] for a in bank_income.view(db)["accounts"]}
    bank_income.set_accounts(db, boss, [found[n] for n in last4],
                             **{k: [found[n] for n in v] for k, v in lists.items()})


def raw(db):
    """Все строки операций и месяцев как есть: выбор счетов их не меняет."""
    db.expire_all()
    return [sorted(repr(tuple(row)) for row in db.execute(select(*model.__table__.columns)))
            for model in (FinTransaction, FinImport)]


def old_release_hides(db, number):
    """Так счет скрывал выпуск до миграции 0184 (решение 1630)."""
    acc, moment = account(db, number), now()
    db.execute(update(FinTransaction).where(FinTransaction.account_id == acc.id, FinTransaction.deleted_at.is_(None))
               .values(deleted_at=moment))
    db.execute(update(FinImport).where(FinImport.account_id == acc.id).values(status="rejected"))
    acc.hidden_at, acc.bank_read_at, acc.bank_read_from = moment, None, None
    db.commit()


def test_unpicked_account_leaves_reports_and_comes_back_with_labels(db, bank):
    bank.balance = {RS: 100, BOX: 200}
    bank.ops[RS] = [came("rs", "45000"), spent("tax", "300", operationDate=day(100))]
    bank.ops[BOX] = [came("box", "700"), came("own", "50", payer={"inn": OWN_INN, "acct": RS})]
    go(db, bank)
    note = next(t for t in live(db) if t.bank_ref == "tax")
    note.note, note.status = "разметила", "confirmed"
    db.commit()
    choose(db, "2222")
    bank.calls.clear()
    go(db, bank, again=False)
    assert {t.bank_ref for t in live(db)} == {"box", "own"}
    assert bank.since(RS) == [] and len(bank.since(BOX)) == 1
    period = reports.parse_period(day(1)[:4])
    month = reports.dds(db, period)
    assert [a["name"] for a in month["accounts"]] == ["Проект, …2222"]
    rub = month["currencies"][0]
    assert (rub["in_minor"], rub["out_minor"], rub["complete"]) == (70000, 0, True)
    assert rub["transfers"]["in_minor"] == 5000  # перевод с невыбранного счета остается переводом
    assert [a["name"] for a in reports.income_by_client(db, period.start.year)["accounts"]] == ["Проект, …2222"]
    assert feed(db).ledger_error is None and account(db).bank_error is None
    go(db, bank)
    assert len(live(db)) == 2
    bank.ops[RS].append(came("new", "10", operationDate=day(0, "00:00:01")))
    choose(db, "1111", "2222")
    assert len(live(db)) == 4  # вернулись сразу, банк для этого не нужен
    go(db, bank, again=False)
    back = {t.bank_ref: t for t in live(db)}
    assert set(back) == {"box", "own", "rs", "tax", "new"}
    assert (back["tax"].id, back["tax"].note, back["tax"].status) == (note.id, "разметила", "confirmed")
    assert reports.dds(db, period)["currencies"][0]["complete"]


def test_unpicked_account_leaves_even_when_the_bank_is_silent_or_forgot_it(db, bank):
    bank.ops[RS], bank.ops[BOX] = [came("rs")], [came("box")]
    go(db, bank)
    choose(db, "2222")
    bank.status["accounts"] = 500
    go(db, bank, again=False)
    assert [t.bank_ref for t in live(db)] == ["box"] and feed(db).ledger_error == "unavailable"
    del bank.status["accounts"]
    bank.accounts = [a for a in bank.accounts if a["accountNumber"] == BOX]
    go(db, bank)
    assert feed(db).ledger_error is None
    db.execute(delete(FinTransaction).where(FinTransaction.account_id == account(db).id))
    db.execute(delete(FinImport).where(FinImport.account_id == account(db).id))
    assert business.receipts(db, reports.today())["statement_complete"]  # скрытый счет без выписок полноте не мешает


def totals(db):
    # 1 января вчерашний день лежит в прошлом году
    years = [reports.dds(db, reports.parse_period(y))["currencies"][0] for y in sorted({day(1)[:4], day(0)[:4]})]
    return sum(r["in_minor"] or 0 for r in years), all(r["complete"] for r in years), \
        business.receipts(db, reports.today())["statement_complete"]


def not_read_today(db):
    """Счет RS последний раз читали вчера."""
    old = reports.today() - timedelta(days=1)
    db.execute(update(FinImport).where(FinImport.account_id == account(db).id, FinImport.period_to > old)
               .values(period_to=old, uploaded_at=now() - timedelta(days=1)))
    db.commit()


@pytest.mark.parametrize("trouble", ["down", "refused", "garbled", "empty"])
def test_returned_account_keeps_its_money_when_the_bank_fails(db, bank, trouble):
    """Вернули счет, а банк его не отдал: деньги на месте, а непрочитанные дни полными себя не называют."""
    bank.balance = {RS: 15000, BOX: 0}
    bank.ops[RS] = [came("rs", "15000")]
    go(db, bank)
    whole = totals(db)
    assert whole == (1500000, True, True)
    choose(db, "2222")
    go(db, bank, again=False)
    not_read_today(db)
    choose(db, "1111", "2222")
    if trouble == "empty":
        bank.ops[RS] = []
    elif trouble == "garbled":
        bank.garbled = RS
    else:
        bank.status["accounts" if trouble == "down" else RS] = 500 if trouble == "down" else 403
    go(db, bank, again=False)
    go(db, bank)
    assert totals(db) == (1500000, False, False)
    bank.status.clear()
    bank.garbled, bank.ops[RS] = None, [came("rs", "15000")]
    go(db, bank)
    assert totals(db) == whole and account(db).bank_error is None


def linked(db, bank):
    """Оплата клиента и расход сайта, связанные с операциями счета RS."""
    [a] = owners(db, "A")
    bank.ops[RS], bank.ops[BOX] = [came("in", "1000"), spent("out", "300"), spent("free", "40")], [came("box", "50")]
    go(db, bank)
    rows = {t.bank_ref: t for t in live(db)}
    income, out = rows["in"], rows["out"]
    income.client_id = a
    db.add(ClientPayment(client_id=a, paid_on=income.occurred_on, amount_minor=100000, currency="RUB",
                         period_from=income.occurred_on, period_to=income.occurred_on, fin_transaction_id=income.id))
    db.add(SiteCost(client_id=a, fin_transaction_id=out.id, operation_hash="h", kind="work", amount_minor=30000,
                    occurred_on=out.occurred_on))
    db.commit()
    return a, {ref: t.id for ref, t in rows.items()}


def bonds(db, client):
    """Состояние связей: оплата с выпиской, расход с выпиской, какие списания предлагают связать."""
    db.expire_all()
    payment = db.scalar(select(ClientPayment))
    entries, free = costs._journal(db, reports.today() - timedelta(days=5), reports.today(), {client})
    return (pay.link_of(payment, db.get(FinTransaction, payment.fin_transaction_id)).state,
            [e["state"] for e in entries], len(free))


def test_choice_of_accounts_never_touches_operations(db, bank):
    a, _ = linked(db, bank)
    before = raw(db)
    assert bonds(db, a) == ("ok", ["matched"], 1)
    choose(db, "2222")
    assert [t.bank_ref for t in live(db)] == ["box"]  # отчет меняется сразу
    [rub] = reports.income_by_client(db, int(day(1)[:4]))["currencies"]  # деньги пришли вчера
    assert rub["total_minor"] == 5000
    got = business.receipts(db, reports.today())
    assert (got["statement_minor"] or 0) + (got["unassigned_minor"] or 0) in (0, 5000)  # 0: вчера был прошлый месяц
    assert raw(db) == before and bonds(db, a) == ("ok", ["matched"], 0)
    bank.status["accounts"] = 500
    go(db, bank, again=False)
    assert raw(db) == before
    choose(db, "1111", "2222")
    bank_income.remove(db, db.scalar(select(AppUser)))  # банк отключили раньше, чем он ответил
    assert raw(db) == before and len(live(db)) == 4 and bonds(db, a) == ("ok", ["matched"], 1)


def test_hidden_operations_are_in_no_list_and_cannot_be_changed(db, bank, gw, boss):
    a, ids = linked(db, bank)
    sign_in(boss)
    cat = FinCategory(name="Хостинг", direction="out", dds_section="operating")
    db.add(cat)
    db.flush()
    db.get(FinTransaction, ids["free"]).category_id = cat.id
    db.execute(update(ClientPayment).values(voided_at=now(), void_reason="x"))
    db.commit()

    def seen():
        got = boss.get("/api/admin/finance/transactions").json()
        text = boss.get("/api/admin/finance/transactions", params={"q": "Хостинг"}).json()
        rec = boss.get("/api/admin/finance/reconciliation").json()
        top = boss.get("/api/admin/finance").json()
        return (got["total"], got["unlabeled"], text["total"], rec["no_period"]["total"], top["to_label"],
                len(pay.candidate_transactions(db, a)), sum(bank_usage(boss)))

    assert seen() == (4, 3, 2, 1, 3, 1, 1)
    choose(db, "2222")
    assert seen() == (1, 1, 0, 0, 1, 0, 0)
    r = boss.post("/api/admin/finance/transactions/label", json={"ids": [str(ids["free"])], "note": "x"}, headers=H)
    assert (r.status_code, r.json()) == (404, {"error": "transaction_not_found"})
    with pytest.raises(HTTPException) as e:
        payment_routes._transaction_for(db, str(ids["in"]), a)
    assert e.value.detail == "transaction_not_found"
    tx = db.get(FinTransaction, ids["free"])
    r = boss.post("/api/admin/finance/costs", headers=H, json={
        "client_id": str(a), "occurred_on": tx.occurred_on.isoformat(), "kind": "work", "amount_minor": 4000,
        "fin_transaction_id": str(tx.id), "operation_key": "hidden", "confirm_similar": True})
    assert (r.status_code, r.json()) == (409, {"error": "cost_mismatch"})


def bank_usage(boss):
    return [c["used"] for c in boss.get("/api/admin/finance/categories").json()["items"]]


def test_account_is_read_while_hidden_from_reports(db, bank):
    bank.ops[RS], bank.ops[BOX] = [came("rs", "100")], [came("box", "50")]
    go(db, bank)
    choose(db, "1111", "2222", show=["2222"])
    bank.ops[RS].append(came("later", "7", operationDate=day(0, "00:00:01")))
    assert go(db, bank, again=False)["added"] == 1
    assert [t.bank_ref for t in live(db)] == ["box"] and totals(db) == (5000, True, True)
    assert view_routes.chosen_account(db).id == account(db, BOX).id  # получаем два, показываем один
    assert account(db).bank_read_at is not None and feed(db).ledger_error is None
    bank.status["accounts"] = 500
    choose(db, "1111", "2222")
    assert {t.bank_ref for t in live(db)} == {"rs", "box", "later"}


def test_account_is_shown_but_no_longer_read(db, bank):
    bank.ops[RS], bank.ops[BOX] = [came("rs", "100")], [came("box", "50")]
    go(db, bank)
    account(db).bank_error = "refused"
    db.commit()
    choose(db, "2222", show=["1111", "2222"])
    bank.calls.clear()
    go(db, bank, again=False)
    bank.accounts = [a for a in bank.accounts if a["accountNumber"] == BOX]
    go(db, bank)
    assert bank.since(RS) == [] and {t.bank_ref for t in live(db)} == {"rs", "box"}
    assert account(db).bank_error is None and feed(db).ledger_error is None  # не читаем: и отказа нет
    not_read_today(db)
    assert totals(db) == (15000, False, False)  # новых выписок нет: отчет честно неполный


def test_new_account_joins_reports_only_when_everything_is_shown(db, bank):
    choose(db, "1111", "2222")
    go(db, bank)
    boss = db.scalar(select(AppUser).where(AppUser.platform_role == "super_admin"))
    keys = [a["key"] for a in bank_income.view(db)["accounts"]]
    bank_income.set_accounts(db, boss, keys, show=keys[:1])
    bank.accounts.append({"accountNumber": OTHER, "name": "Новый", "currency": "643"})
    bank.ops[OTHER] = [came("c", "200")]
    go(db, bank, again=False)
    assert account(db, OTHER).hidden_at is not None and live(db) == []
    assert db.scalar(select(FinTransaction.bank_ref)) == "c"  # операции получаем, но в отчет сами не ставим


@pytest.mark.parametrize("steps", [
    [],
    [{"keys": 1, "show": 2, "notify": 2}, {"keys": 2, "show": 2, "notify": 2}],
    [{"keys": 1, "show": 1, "notify": 1}, {"keys": 1, "show": 2, "notify": 2}, {"keys": 2, "show": 2, "notify": 2}],
    [{"keys": 2, "show": 1, "notify": 0}, {"keys": 2, "show": 2, "notify": 0}, {"keys": 2, "show": 2, "notify": 2}],
    [{"keys": 1, "show": 2, "notify": 0}, {"keys": 1, "show": 2, "notify": 2}, {"keys": 2, "show": 2, "notify": 2}],
])
def test_new_account_joins_whatever_the_order_of_ticks(db, bank, steps):
    """Все галочки стоят: новый счет банка сразу в отчетах и в сообщениях, как бы к этому ни пришли."""
    go(db, bank)
    boss = db.scalar(select(AppUser).where(AppUser.platform_role == "super_admin"))
    keys = [a["key"] for a in bank_income.view(db)["accounts"]]
    for step in steps:
        bank_income.set_accounts(db, boss, **{name: keys[:n] for name, n in step.items()})
    bank.accounts.append({"accountNumber": OTHER, "name": "Новый", "currency": "643"})
    bank.ops[OTHER] = [came("c", "200")]
    go(db, bank)
    assert account(db, OTHER).hidden_at is None and [t.bank_ref for t in live(db)] == ["c"]
    row = feed(db)
    assert (row.only, row.shown, row.notify) == (None, None, None)


def test_new_account_is_not_announced_until_every_account_is(db, bank):
    choose(db, "1111", "2222", notify=["2222"])
    choose(db, "2222", show=["1111", "2222"], notify=["2222"])
    choose(db, "1111", "2222", notify=["2222"])
    row = feed(db)
    assert row.only is None and row.shown is None and len(row.notify) == 1


@pytest.mark.parametrize("told, error", [(["2222"], "refused"), (["1111", "2222"], None)])
def test_refusal_of_a_hidden_account_is_seen_where_it_is_ticked(db, bank, told, error):
    choose(db, "1111", "2222", show=["2222"], notify=told)
    bank.status[RS] = 403
    go(db, bank)
    seen = lambda: {a["last4"]: a["error"] for a in bank_income.view(db)["accounts"]}  # noqa: E731
    assert account(db, RS).bank_error == "refused"
    assert seen() == {"1111": error, "2222": None}  # о счете с «Писать» скажет сам проход приходов
    choose(db, "2222", show=["2222"], notify=["2222"])
    assert seen() == {"1111": None, "2222": None}


@pytest.mark.parametrize("keys", [["2222"], ["1111", "2222"]])
def test_the_only_account_left_in_the_bank_stays_chosen(db, bank, keys):
    """Показывали один счет из двух, новый токен дает только его. «Писать» снимают и возвращают: сотрудник по-прежнему
    видит этот счет, иначе вернуть его с экрана, где счет один, было бы нельзя."""
    bank.ops[RS], bank.ops[BOX] = [came("rs", "100")], [came("box", "50")]
    go(db, bank)
    choose(db, *keys, show=["2222"], notify=["2222"])
    boss = db.scalar(select(AppUser).where(AppUser.platform_role == "super_admin"))
    bank.accounts = [a for a in bank.accounts if a["accountNumber"] == BOX]
    bank_income.set_token(db, boss, BANK_TOKEN, bank)
    for told in ([], ["2222"]):
        choose(db, "2222", notify=told)
        go(db, bank)
        assert view_routes.chosen_account(db).bank_last4 == "2222"
        assert [a["notify"] for a in bank_income.view(db)["accounts"]] == [bool(told)]


def test_the_only_account_ticked_later_becomes_the_chosen_one(db, bank):
    choose(db, "1111", "2222", show=["1111"])
    go(db, bank)
    boss = db.scalar(select(AppUser).where(AppUser.platform_role == "super_admin"))
    bank.accounts = [a for a in bank.accounts if a["accountNumber"] == BOX]
    bank_income.set_token(db, boss, BANK_TOKEN, bank)
    choose(db, "2222")
    assert view_routes.chosen_account(db).bank_last4 == "2222"


def test_one_account_never_chosen_by_name_still_means_every_account(db, bank):
    bank.accounts = [a for a in bank.accounts if a["accountNumber"] == BOX]
    boss = db.scalar(select(AppUser).where(AppUser.platform_role == "super_admin"))
    bank_income.remove(db, boss)
    bank_income.set_token(db, boss, BANK_TOKEN, bank)
    choose(db, "2222", notify=[])
    choose(db, "2222")
    row = feed(db)
    assert (row.only, row.shown, row.notify) == (None, None, None)


def test_refusal_of_a_closed_account_is_not_an_error_on_the_screen(db, bank):
    choose(db, "1111", "2222", notify=["2222"])
    go(db, bank)
    db.execute(update(FinAccount).where(FinAccount.bank_last4 == "1111").values(closed_on=date(2026, 11, 30)))
    db.commit()
    bank.status[RS] = 403
    go(db, bank)
    assert account(db, RS).bank_error == "refused"
    assert [a["error"] for a in bank_income.view(db)["accounts"]] == [None, None]


def test_what_is_shown_changes_in_the_middle_of_the_pass(db, bank):
    bank.ops[RS], bank.ops[BOX] = [came("rs")], [came("box")]

    def change():
        bank.on_statement = None
        with session_factory()() as other:
            choose(other, "1111", "2222", show=["2222"])

    bank.on_statement = change
    go(db, bank)
    assert feed(db).ledger_at is None  # проход остановился, следующий начнет заново
    go(db, bank, again=False)
    assert [t.bank_ref for t in live(db)] == ["box"]
    assert db.scalar(select(func.count()).select_from(FinTransaction)) == 2


@pytest.mark.parametrize("read_on", [True, False])
def test_account_hidden_by_the_previous_release_returns_without_the_bank(db, bank, read_on):
    bank.ops[RS], bank.ops[BOX] = [came("rs", "100"), came("gone", "9")], [came("box", "50")]
    go(db, bank)
    bank.ops[RS] = bank.ops[RS][:1]
    go(db, bank)  # банк отозвал операцию до того, как счет скрыли
    db.execute(update(FinTransaction).where(FinTransaction.bank_ref == "gone")
               .values(deleted_at=now() - timedelta(hours=1)))
    db.commit()
    row = feed(db)
    row.only = [a["key"] for a in row.accounts if a["last4"] == "2222"]
    old_release_hides(db, RS)
    go(db, bank)
    assert [t.bank_ref for t in live(db)] == ["box"]
    bank.status["accounts"] = 500
    choose(db, *(["1111"] if read_on else []), "2222", show=["1111", "2222"])
    assert {t.bank_ref for t in live(db)} == {"rs", "box"}
    assert set(db.scalars(select(FinImport.status))) == {"confirmed"}
    del bank.status["accounts"]
    go(db, bank)
    assert {t.bank_ref for t in live(db)} == {"rs", "box"} and account(db).hidden_at is None


@pytest.mark.parametrize("read_on", [True, False])
def test_months_without_their_operations_are_not_called_read(db, bank, read_on):
    """Прежний выпуск вернул счет, а банк молчал: операций нет, месяцы отменены. Скрыли и показали уже здесь."""
    bank.ops[RS], bank.ops[BOX] = [came("rs", "100", operationDate=day(30))], [came("box", "50")]
    go(db, bank)
    old_release_hides(db, RS)
    db.execute(update(FinTransaction).where(FinTransaction.bank_ref == "rs")
               .values(deleted_at=now() - timedelta(hours=1)))
    account(db).hidden_at, account(db).bank_read_from = None, reports.today() - timedelta(days=10)
    db.commit()
    choose(db, "1111", "2222", show=["2222"])
    bank.status["accounts"] = 500
    choose(db, *(["1111"] if read_on else []), "2222", show=["1111", "2222"])
    go(db, bank)
    [month] = db.scalars(select(FinImport).where(FinImport.account_id == account(db).id, FinImport.rows_new == 1))
    assert month.status == "rejected" and {t.bank_ref for t in live(db)} == {"box"}
    del bank.status["accounts"]
    choose(db, "1111", "2222")
    go(db, bank)
    assert bank.since(RS)[-1].startswith("2025-12-31T21:00")  # с начала учета, а не последние дни
    assert {t.bank_ref for t in live(db)} == {"rs", "box"}
    assert set(db.scalars(select(FinImport.status))) == {"confirmed"}


def test_changing_messages_does_not_touch_an_account_the_bank_forgot(db, bank):
    """Счет без сообщений пропал из банка и с экрана. Меняют только «Писать»: он остается в отчетах, а второй счет не
    становится единственным, который видит сотрудник."""
    bank.accounts.append({"accountNumber": OTHER, "name": "Третий", "currency": "643"})
    bank.ops[RS], bank.ops[BOX], bank.ops[OTHER] = [came("rs", "100")], [came("box", "50")], []
    boss = db.scalar(select(AppUser).where(AppUser.platform_role == "super_admin"))
    bank_income.set_token(db, boss, BANK_TOKEN, bank)
    go(db, bank)
    choose(db, "1111", "2222", "5555", show=["1111", "2222"], notify=["2222"])
    bank.accounts = bank.accounts[1:]
    bank_income.set_token(db, boss, BANK_TOKEN, bank)
    assert [a["last4"] for a in bank_income.view(db)["accounts"]] == ["2222", "5555"]
    choose(db, "2222", "5555", show=["2222"], notify=[])
    assert {t.bank_ref for t in live(db)} == {"rs", "box"}
    with pytest.raises(HTTPException, match="account_not_chosen"):
        view_routes.chosen_account(db)
    choose(db, "2222", show=["5555"], notify=[])  # а изменили сам показ: остается то, что отметили
    assert live(db) == []


def test_reading_less_keeps_every_shown_account(db, bank):
    bank.ops[RS], bank.ops[BOX] = [came("rs", "100")], [came("box", "50")]
    go(db, bank)
    another_company(db, bank, BOX, OTHER)  # счет RS банк больше не называет
    choose(db, "2222", show=["2222", "5555"], notify=["2222", "5555"])
    assert {t.bank_ref for t in live(db)} == {"rs", "box"}


def test_shown_account_that_is_not_read_makes_reports_incomplete(db, bank):
    """Счет ни разу не читали, ему поставили только «Показывать»: он в отчетах без выписок, а не пропал из них."""
    bank.ops[RS], bank.ops[BOX] = [came("rs", "100")], [came("box", "50")]
    go(db, bank)
    choose(db, "2222")
    bank.accounts.append({"accountNumber": OTHER, "name": "Новый", "currency": "643"})
    bank.ops[OTHER] = [came("new", "777")]
    boss = db.scalar(select(AppUser).where(AppUser.platform_role == "super_admin"))
    bank_income.set_token(db, boss, BANK_TOKEN, bank)
    go(db, bank)
    period = reports.parse_period(day(1)[:7])
    assert account(db, OTHER) is None and len(reports.dds(db, period)["accounts"]) == 1
    before = len(bank.since(OTHER))
    choose(db, "2222", show=["2222", "5555"])
    go(db, bank)
    fin, seen = account(db, OTHER), reports.dds(db, period)
    assert fin.hidden_at is None and fin.bank_read_at is None and len(bank.since(OTHER)) == before
    assert len(seen["accounts"]) == 2 and not seen["currencies"][0]["complete"]
    assert not business.receipts(db, reports.today())["statement_complete"]
    assert [t.bank_ref for t in live(db)] == ["box"]
    choose(db, "2222")
    assert len(reports.dds(db, period)["accounts"]) == 1


def test_reading_another_set_keeps_messages_about_an_account_the_bank_forgot(db, bank):
    bank.accounts.append({"accountNumber": OTHER, "name": "Третий", "currency": "643"})
    bank.ops[OTHER] = []
    boss = db.scalar(select(AppUser).where(AppUser.platform_role == "super_admin"))
    bank_income.set_token(db, boss, BANK_TOKEN, bank)
    choose(db, "2222", show=["2222"], notify=["1111", "2222", "5555"])
    before = list(feed(db).notify)
    bank.accounts = bank.accounts[1:]  # счета 1111 в банке нет
    bank_income.set_token(db, boss, BANK_TOKEN, bank)
    choose(db, "5555", show=["2222"], notify=["2222", "5555"])  # меняют только «Получать»
    assert feed(db).notify == before and len(before) == 3


def test_trouble_with_a_hidden_account_is_not_blamed_on_the_shown_one(db, bank):
    choose(db, "1111", "2222", show=["2222"])
    bank.status[RS] = 403
    go(db, bank)
    assert feed(db).ledger_error == "account" and not receipt_routes._read_failed(db, account(db, BOX))
    bank.status = {BOX: 403}
    go(db, bank)
    assert receipt_routes._read_failed(db, account(db, BOX))
    bank.status = {"accounts": 500}
    go(db, bank)
    assert feed(db).ledger_error == "unavailable" and receipt_routes._read_failed(db, account(db, BOX))


def test_replaced_operation_does_not_return_with_the_account(db, bank):
    bank.ops[RS] = [came("rs", "100")]
    go(db, bank)
    old_release_hides(db, RS)
    db.execute(update(FinTransaction).values(dedup_key="del:x"))
    db.commit()
    choose(db, "1111", "2222")
    assert live(db) == []


def test_operations_revived_by_the_previous_release_stay_out_of_reports(db, bank):
    bank.ops[RS], bank.ops[BOX] = [came("rs", "7000")], [came("box", "100")]
    go(db, bank)
    choose(db, "2222")
    go(db, bank, again=False)
    db.execute(update(FinTransaction).values(deleted_at=None))  # прежний код о выборе не знает
    db.commit()
    go(db, bank)
    assert [t.bank_ref for t in live(db)] == ["box"]


def test_transfer_to_an_unpicked_account_is_still_a_transfer(db, bank):
    choose(db, "1111")
    bank.ops[RS] = [spent("box", "500", receiver={"inn": OWN_INN, "acct": BOX})]
    go(db, bank)
    transfer = db.scalar(select(FinCategory).where(FinCategory.direction == "transfer"))
    assert [t.category_id for t in live(db)] == [transfer.id]


def test_unpicked_account_is_hidden_from_the_screens(db, bank, web, gw, monkeypatch):
    bank.ops[RS], bank.ops[BOX] = [came("rs")], [came("box")]
    go(db, bank)
    choose(db, "2222")
    go(db, bank, again=False)
    db.execute(text("UPDATE app_user SET platform_role = 'client'"))
    db.commit()
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    got = web.get("/api/admin/finance").json()
    assert [a["name"] for a in got["accounts"]] == ["Проект, …2222"]
    assert len(got["balances"]) == 1
    files = web.get("/api/admin/finance/imports").json()
    assert {i["account_id"] for i in files["items"]} == {got["accounts"][0]["id"]}


def test_choice_before_the_first_read_and_in_the_middle_of_it(db, bank):
    bank.ops[RS], bank.ops[BOX] = [came("rs")], [came("box")]

    def change():
        bank.on_statement = None
        with session_factory()() as other:
            choose(other, "2222")

    bank.on_statement = change
    go(db, bank)
    assert live(db) == [] and feed(db).ledger_at is None  # проход остановился, следующий начнет заново
    go(db, bank, again=False)
    assert [t.bank_ref for t in live(db)] == ["box"] and feed(db).ledger_at is not None
    assert account(db).hidden_at is not None and account(db, BOX).hidden_at is None


def test_choice_after_the_last_account_is_not_forgotten(db, bank, monkeypatch):
    bank.ops[RS], bank.ops[BOX] = [came("rs")], [came("box")]
    choose(db, "2222")
    whole = bank_sync._account

    def then_choose(*args):
        done = whole(*args)
        with session_factory()() as other:
            choose(other, "1111", "2222")
        return done

    monkeypatch.setattr(bank_sync, "_account", then_choose)
    go(db, bank)
    assert feed(db).ledger_at is None
    monkeypatch.setattr(bank_sync, "_account", whole)
    go(db, bank, again=False)
    assert {t.bank_ref for t in live(db)} == {"rs", "box"}


# ---------- вторая проверка Codex (Issue #137): клиент, сумма, перевод, чужая компания ----------
def owners(db, *names):
    found = []
    for name in names:
        client = Client(slug=name.lower(), name=name)
        db.add(client)
        db.flush()
        found.append(client.id)
    db.commit()
    return found


def twins(db, bank, *clients, clocks=("22:05:00", "22:55:00"), accts=("8", "9")):
    """Одинаковые на вид платежи разных клиентов: свой счет отправителя и свое время."""
    payer = {"name": "ООО «Ромашка»", "inn": "7707083893"}
    ops = [came(f"n{i}", operationDate=day(1, clock), payer={**payer, "acct": acct})
           for i, (clock, acct) in enumerate(zip(clocks, accts, strict=True))]
    bank.ops[RS] = ops
    go(db, bank)
    for i, client in enumerate(clients):
        db.execute(update(FinTransaction).where(FinTransaction.bank_ref == f"n{i}").values(client_id=client))
    db.commit()
    return ops


def whose(db):
    return {t.bank_ref: t.client_id for t in live(db)}


@pytest.mark.parametrize("turn", [1, -1])
@pytest.mark.parametrize("clocks, accts", [
    (("22:05:00", "22:55:00"), ("8", "9")), (("22:05:00", "22:55:00"), ("8", "8")),
    (("22:05:00", "22:05:00"), ("8", "9")), (("00:00:00", "00:00:00"), ("8", "9")),
    (("22:05:00", "22:55:00"), ("", ""))])
def test_two_payments_with_new_numbers_keep_their_clients(db, bank, turn, clocks, accts):
    a, b = owners(db, "A", "B")
    ops = twins(db, bank, a, b, clocks=clocks, accts=accts)
    bank.ops[RS] = [{**o, "operationId": "new" + o["operationId"]} for o in ops][::turn]
    counts = go(db, bank)
    assert (counts["added"], counts["removed"], counts["doubtful"]) == (0, 0, 0)
    assert whose(db) == {"newn0": a, "newn1": b}


def test_moved_time_is_matched_by_the_sender_account(db, bank):
    a, b = owners(db, "A", "B")
    ops = twins(db, bank, a, b)
    bank.ops[RS] = [{**ops[i], "operationId": f"new{i}", "operationDate": day(0, "00:30:00")} for i in (1, 0)]
    go(db, bank)
    assert whose(db) == {"new0": a, "new1": b}


@pytest.mark.parametrize("act", ["payment", "assign", "undo"])
def test_reading_the_bank_and_the_payment_of_the_same_client(web, db, bank, monkeypatch, act):
    """Ночная операция клиента переехала в новый месяц: чтение банка меняет ее дважды, и база сама берет строку клиента.
    В ту же секунду по этому клиенту вводят, привязывают или отменяют оплату: клиент, потом операция (Issue #2134).
    Привязку поступления с чтением банка разводит замок статей (`categories.lock`)."""
    choose(db, RS[-4:])
    db.execute(update(AppUser).values(platform_role="client"))  # суперадмин один
    db.commit()
    cid, _ = staff_site(web, db, monkeypatch)
    month = date.fromisoformat(day()[:10]).replace(day=1)
    night = {"operationDate": f"{month - timedelta(days=1)}T23:40:00+03:00"}
    bank.ops[RS] = [came("n0", **night), came("other", "7")]
    go(db, bank)
    ids = {t.bank_ref: str(t.id) for t in live(db)}
    db.execute(update(FinTransaction).where(FinTransaction.bank_ref == "n0").values(client_id=cid))
    db.commit()
    if act == "undo":
        paid = add(web, cid, fin_transaction_id=ids["n0"]).json()["id"]
    bank.ops[RS] = [came("new", operationDate=f"{month}T00:20:00+03:00"), came("other", "7")]
    db.execute(update(FinAccount).values(bank_read_from=bank_sync.LEDGER_FROM))  # граница месяца попадает в окно чтения
    db.execute(text("UPDATE bank_feed SET ledger_at = NULL"))
    db.commit()
    period = {"client_id": str(cid), "period_from": "2026-01-01", "period_to": "2026-01-31"}
    press = {
        "payment": lambda: add(web, cid, fin_transaction_id=ids["n0"]),
        "assign": lambda: web.post(f"/api/admin/finance/receipts/{ids['other']}/assign", json=period, headers=H),
        "undo": lambda: web.post(f"/api/admin/finance/receipts/{ids['n0']}/undo", json={"payment_id": paid}, headers=H),
    }[act]
    pressed, _ = meet(db, press, r"FROM finance.fin_transaction .*FOR UPDATE$",
                      lambda: bank_sync.run(session_factory(), bank))
    db.expire_all()
    assert pressed.status_code == 200, pressed.text
    assert account(db).bank_error is None
    assert whose(db) == {"new": None if act == "undo" else cid, "other": cid if act == "assign" else None}


@pytest.mark.parametrize("left", [2, 1])
def test_payment_without_a_clear_pair_waits_for_a_person(db, bank, left):
    a, b = owners(db, "A", "B")
    ops = twins(db, bank, a, b, clocks=("00:00:00", "00:00:00"), accts=("8", "8"))
    bank.ops[RS] = [{**o, "operationId": "new" + o["operationId"]} for o in ops][:left]
    counts = go(db, bank)
    assert (counts["doubtful"], counts["added"], counts["removed"]) == (left, left, 2)
    assert set(whose(db).values()) == {None} and len(live(db)) == left  # сумма в отчете не удвоилась
    assert go(db, bank)["added"] == 0


def test_new_twin_does_not_take_the_client_of_the_renamed_one(db, bank):
    [a] = owners(db, "A")
    ops = twins(db, bank, a, clocks=("00:00:00",), accts=("8",))
    bank.ops[RS] = [{**ops[0], "operationId": "x"}, {**ops[0], "operationId": "y"}]
    go(db, bank)
    assert whose(db) == {"x": None, "y": None}


def test_row_left_to_a_person_does_not_give_its_client_later(db, bank):
    a, b = owners(db, "A", "B")
    ops = twins(db, bank, a, clocks=("00:00:00",), accts=("8",))
    bank.ops[RS] = [{**ops[0], "operationId": n} for n in "xy"]
    go(db, bank)
    for name, client in (("x", a), ("y", b)):
        db.execute(update(FinTransaction).where(FinTransaction.bank_ref == name).values(client_id=client))
    db.commit()
    bank.ops[RS].append({**ops[0], "operationId": "z", "operationDate": day(0, "00:00:00")})
    go(db, bank)
    assert whose(db) == {"x": a, "y": b, "z": None}


def test_row_with_a_wrong_sum_does_not_give_its_client_later(db, bank):
    [a] = owners(db, "A")
    ops = twins(db, bank, a, clocks=("00:00:00",), accts=("8",))
    bank.ops[RS] = [{**ops[0], "accountAmount": 7}]
    go(db, bank)
    bank.ops[RS].append({**ops[0], "operationId": "z"})
    go(db, bank)
    assert whose(db) == {"n0": None, "z": None}


@pytest.mark.parametrize("acct", ["8", ""])
@pytest.mark.parametrize("turn", [1, -1])
def test_corrected_sum_and_a_new_twin_in_one_read(db, bank, acct, turn):
    [a] = owners(db, "A")
    ops = twins(db, bank, a, clocks=("10:00:00",), accts=(acct,))
    bank.ops[RS] = [{**ops[0], "accountAmount": 54000},
                    {**ops[0], "operationId": "two", "operationDate": day(0, "00:01:00")}][::turn]
    go(db, bank)
    assert whose(db) == {"n0": None, "two": None}


def test_payment_two_days_later_is_another_one(db, bank):
    [a] = owners(db, "A")
    ops = twins(db, bank, a, clocks=("10:00:00",), accts=("8",))
    bank.ops[RS] = [{**ops[0], "operationId": "x", "operationDate": day(-1, "10:00:00")}]
    go(db, bank)
    assert whose(db) == {"x": None}


def test_doubtful_rows_at_the_edge_of_the_window_are_not_counted_twice(db, bank):
    a, b = owners(db, "A", "B")
    ops = [came(f"n{i}", operationDate=day(9, "00:00:00")) for i in range(2)]
    bank.ops[RS] = ops
    go(db, bank)
    for i, client in enumerate((a, b)):
        db.execute(update(FinTransaction).where(FinTransaction.bank_ref == f"n{i}").values(client_id=client))
    db.commit()
    bank.ops[RS] = [{**o, "operationId": "new" + o["operationId"]} for o in ops]
    go(db, bank)
    assert whose(db) == {"newn0": None, "newn1": None}


def test_same_client_twins_are_not_doubtful(db, bank):
    [a] = owners(db, "A")
    ops = twins(db, bank, a, a, clocks=("00:00:00", "00:00:00"), accts=("8", "8"))
    bank.ops[RS] = [{**o, "operationId": "new" + o["operationId"]} for o in ops]
    assert go(db, bank)["doubtful"] == 0 and set(whose(db).values()) == {a}


def test_other_sender_account_is_another_payment(db, bank):
    [a] = owners(db, "A")
    ops = twins(db, bank, a, clocks=("22:05:00",), accts=("8",))
    bank.ops[RS] = [{**ops[0], "operationId": "x", "payer": {**ops[0]["payer"], "acct": "9"}}]
    go(db, bank)
    assert whose(db) == {"x": None}


def test_cost_of_a_site_does_not_move_to_a_twin(db, bank):
    a, b = owners(db, "A", "B")
    bank.ops[RS] = [spent("n0", operationDate=day(1, "00:00:00")), spent("n1", operationDate=day(1, "00:00:00"))]
    go(db, bank)
    for i, client in enumerate((a, b)):
        tx = db.scalar(select(FinTransaction).where(FinTransaction.bank_ref == f"n{i}"))
        db.add(SiteCost(client_id=client, fin_transaction_id=tx.id, operation_hash=f"h{i}", kind="work",
                        occurred_on=tx.occurred_on, amount_minor=tx.amount_minor))
    db.commit()
    bank.ops[RS] = [{**o, "operationId": "new" + o["operationId"]} for o in bank.ops[RS]]
    assert go(db, bank)["doubtful"] == 2


def test_first_read_after_the_update_covers_the_whole_year(db, bank):
    """Прежние строки без времени и счета отправителя: один раз читаем все заново и дополняем."""
    a, b = owners(db, "A", "B")
    twins(db, bank, a, b)
    db.execute(text("UPDATE finance.fin_transaction SET bank_at = NULL, party_key = '', category_auto = NULL"))
    db.commit()
    bank.calls.clear()
    go(db, bank)
    assert bank.since(RS) == ["2025-12-31T21:00:00Z"]
    assert all(t.bank_at and t.party_key and t.category_auto is not None for t in live(db))
    go(db, bank)
    assert bank.since(RS)[1] != "2025-12-31T21:00:00Z" and "8" not in {t.party_key for t in live(db)}


@pytest.mark.parametrize("days", [40, 9, 1])
def test_wrong_sum_leaves_the_report_after_the_bank_corrects_it(db, bank, days):
    when = day(days)
    bank.ops[RS] = [came("x", "10", operationDate=when), came("x", "20", operationDate=when), came("ok", "5")]
    go(db, bank)
    assert [t.amount_minor for t in live(db)] == [500]  # какая сумма верна, неизвестно: не берем ни одну
    [rub] = reports.dds(db, reports.parse_period(when[:7]))["currencies"]
    assert rub["complete"] is False
    del bank.ops[RS][0]
    go(db, bank)
    go(db, bank)
    assert [t.amount_minor for t in live(db)] == [500, 2000] and account(db).bank_error is None


def test_both_sums_written_by_the_previous_release_are_sorted_out(db, bank):
    when = day(9)
    bank.ops[RS] = [came("x", "10", operationDate=when), came("ok", "5")]
    go(db, bank)
    bank.ops[RS][0] = came("x", "20", operationDate=when)
    go(db, bank)  # край окна: по дате «пропавшей» операцию не считаем, но ее номер пришел с другой суммой
    assert [t.amount_minor for t in live(db)] == [500, 2000]


def test_disputed_sum_keeps_the_row_a_person_marked(db, bank):
    [a] = owners(db, "A")
    twins(db, bank, a, clocks=("22:05:00",), accts=("8",))
    bank.ops[RS] = [*bank.ops[RS], {**bank.ops[RS][0], "accountAmount": 7}]
    counts = go(db, bank)
    assert (counts["unclear"], counts["removed"]) == (1, 0) and whose(db) == {"n0": a}
    assert db.scalar(select(FinImport.id).where(FinImport.rows_error > 0))


def test_transfer_that_became_an_expense(db, bank):
    bank.ops[RS] = [spent("t", "500", receiver={"inn": OWN_INN, "acct": BOX})]
    go(db, bank)
    bank.ops[RS] = [spent("t", "500")]
    go(db, bank)
    [row] = live(db)
    assert (row.category_id, row.status, row.needs_check) == (None, "new", False)
    assert totals(db)[0] == 0
    rub = reports.dds(db, reports.parse_period(day(1)[:4]))["currencies"][0]
    assert (rub["out_minor"], rub["transfers"]["out_minor"]) == (50000, 0)
    bank.ops[RS] = [spent("t", "500", receiver={"inn": OWN_INN, "acct": BOX})]
    go(db, bank)
    rub = reports.dds(db, reports.parse_period(day(1)[:4]))["currencies"][0]
    assert (rub["out_minor"], rub["transfers"]["out_minor"]) == (0, 50000) and live(db)[0].status == "categorized"


def test_transfer_to_an_account_that_was_closed_stays_a_transfer(db, bank):
    bank.ops[RS] = [spent("t", "500", receiver={"inn": OWN_INN, "acct": BOX})]
    go(db, bank)
    bank.accounts = [a for a in bank.accounts if a["accountNumber"] == RS]
    go(db, bank)
    bank.ops[RS] = [spent("t", "500", receiver={"inn": OWN_INN})]  # счет получателя банк больше не назвал
    go(db, bank)
    assert live(db)[0].category_id is not None


def test_transfer_seen_after_the_second_account_is_added(db, bank):
    bank.accounts = [a for a in bank.accounts if a["accountNumber"] == RS]
    bank.ops[RS] = [spent("t", "500", receiver={"inn": OWN_INN, "acct": BOX})]
    go(db, bank)
    assert live(db)[0].category_id is None
    bank.accounts.append({"accountNumber": BOX, "name": "Проект", "currency": "643"})
    go(db, bank)
    assert live(db)[0].status == "categorized"


def test_choice_of_a_person_is_kept_and_the_contradiction_is_shown(db, bank, web, gw, monkeypatch):
    bank.ops[RS] = [spent("t", "500"), spent("u", "600")]
    go(db, bank)
    db.execute(text("UPDATE app_user SET platform_role = 'client'"))
    db.commit()
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    hosting = db.scalar(select(FinCategory).where(FinCategory.name == "Хостинг и домены")).id
    row = next(t.id for t in live(db) if t.bank_ref == "t")

    def label(category):
        r = web.post("/api/admin/finance/transactions/label", headers=H,
                     json={"ids": [str(row)], "category_id": category and str(category)})
        assert r.status_code == 200
        db.expire_all()

    def shown():
        r = web.get("/api/admin/finance/transactions?category_id=none").json()
        return {i["bank_ref"]: i["needs_check"] for i in r["items"]}, r["unlabeled"]

    label(hosting)
    assert shown() == ({"u": False}, 1)
    bank.ops[RS][0] = spent("t", "500", receiver={"inn": OWN_INN, "acct": BOX})
    go(db, bank)
    assert db.get(FinTransaction, row).category_id == hosting
    assert shown() == ({"t": True, "u": False}, 2)
    assert web.get("/api/admin/finance").json()["to_label"] == 2
    go(db, bank)
    label(None)  # человек снял статью: сами перевод не ставим
    go(db, bank)
    assert shown() == ({"t": False, "u": False}, 2) and db.get(FinTransaction, row).category_id is None


def test_client_of_a_payment_is_not_dropped_by_new_details(db, bank):
    [a] = owners(db, "A")
    twins(db, bank, a, clocks=("22:05:00",), accts=("8",))
    bank.ops[RS] = [{**bank.ops[RS][0], "payer": {"inn": OWN_INN, "acct": BOX}}]
    go(db, bank)
    [row] = live(db)
    assert (row.client_id, row.category_id, row.needs_check) == (a, None, True)


def test_rows_of_the_previous_release_are_checked_once(db, bank):
    bank.ops[RS] = [spent("ok", "1", receiver={"inn": OWN_INN, "acct": BOX}), spent("plain", "2"),
                    spent("bad", "3"), spent("cleared", "4", receiver={"inn": OWN_INN, "acct": BOX})]
    go(db, bank)
    transfer = db.scalar(select(FinCategory.id).where(FinCategory.direction == "transfer"))
    db.execute(update(FinTransaction).values(category_auto=None, party_key="", bank_at=None))
    db.execute(update(FinTransaction).where(FinTransaction.bank_ref == "bad").values(category_id=transfer))
    db.execute(update(FinTransaction).where(FinTransaction.bank_ref == "cleared").values(category_id=None))
    db.commit()
    assert go(db, bank)["to_check"] == 1
    assert go(db, bank)["to_check"] == 0
    assert {t.bank_ref: (t.category_auto, t.needs_check, t.category_id) for t in live(db)} == {
        "ok": (True, False, transfer), "plain": (True, False, None), "bad": (False, True, transfer),
        "cleared": (False, False, None)}


def test_new_encryption_key_does_not_look_like_new_details(db, bank, monkeypatch):
    bank.ops[RS] = [spent("t", "500", receiver={"inn": OWN_INN, "acct": BOX})]
    go(db, bank)
    real = bank_sync.crypto.derive
    monkeypatch.setattr(bank_sync.crypto, "derive", lambda label: real(label + "new"))
    bank.accounts = [a for a in bank.accounts if a["accountNumber"] == RS]
    go(db, bank)
    assert live(db)[0].status == "categorized"


def test_receiver_that_was_not_named_for_a_while(db, bank):
    for receiver in ({"inn": OWN_INN, "acct": BOX}, {"inn": OWN_INN}, {"inn": OWN_INN, "acct": CARD}):
        bank.ops[RS] = [spent("t", "500", receiver=receiver)]
        go(db, bank)
    assert live(db)[0].category_id is None


OTHER = "4080281000000000" + "5555"


def another_company(db, bank, *numbers):
    boss = db.scalar(select(AppUser).where(AppUser.platform_role == "super_admin"))
    bank.accounts = [{"accountNumber": n, "name": "Счет", "currency": "643"} for n in numbers]
    for n in numbers:
        bank.ops.setdefault(n, [])
    return bank_income.set_token(db, boss, BANK_TOKEN, bank)


@pytest.mark.parametrize("removed", [False, True])
def test_money_of_another_company_is_not_added(db, bank, removed):
    bank.ops[RS], bank.ops[BOX] = [came("a", "100")], [came("b", "50")]
    go(db, bank)
    row = next(t for t in live(db) if t.bank_ref == "a")
    row.note, kept = "разметила", row.id
    db.commit()
    choose(db, "1111")
    go(db, bank, again=False)
    if removed:
        bank_income.remove(db, db.scalar(select(AppUser)))
    bank.ops[OTHER] = [came("c", "200")]
    another_company(db, bank, OTHER)
    assert live(db) == []  # деньги прежней компании ушли из отчета сразу, а не со следующим чтением
    go(db, bank, again=False)
    go(db, bank)
    assert totals(db) == (20000, True, True)
    report = reports.dds(db, reports.parse_period(day(1)[:4]))
    assert [a["name"] for a in report["accounts"]] == ["Счет, …5555"]
    another_company(db, bank, RS)  # вернули прежний токен: история с разметкой на месте
    go(db, bank, again=False)
    assert totals(db)[0] == 10000 and db.get(FinTransaction, kept).note == "разметила"


def test_closed_account_of_the_same_company_stays(db, bank):
    bank.ops[RS], bank.ops[BOX] = [came("a", "100")], [came("b", "50")]
    go(db, bank)
    another_company(db, bank, RS, OTHER)  # счет БОКС закрыт, открыт новый: компания та же
    go(db, bank, again=False)
    assert {t.bank_ref for t in live(db)} == {"a", "b"} and account(db, BOX).hidden_at is None


def test_account_listed_again_without_a_new_token(db, bank):
    bank.ops[RS], bank.ops[OTHER] = [came("a", "100")], [came("c", "200")]
    go(db, bank)
    another_company(db, bank, OTHER)
    go(db, bank, again=False)
    bank.accounts.append({"accountNumber": RS, "name": "Основной", "currency": "643"})
    go(db, bank)
    go(db, bank)
    assert {t.bank_ref for t in live(db)} == {"a", "c"} and account(db).hidden_at is None


def test_marked_row_is_not_lost_next_to_an_unmarked_twin(db, bank):
    """Две операции с временем и счетом непомеченной строки, рядом помеченная: клиент не пропадает молча."""
    [a] = owners(db, "A")
    ops = twins(db, bank, a, clocks=("22:05:00",), accts=("",))
    bank.ops[RS] = [ops[0], {**ops[0], "operationId": "p", "operationDate": day(1, "22:55:00")}]
    go(db, bank)
    bank.ops[RS] = [{**bank.ops[RS][1], "operationId": n} for n in ("x", "y")]
    go(db, bank)
    assert sorted(map(str, whose(db).values())) == sorted(["None", str(a)])


def test_same_company_after_the_token_was_removed(db, bank):
    bank.ops[RS], bank.ops[BOX] = [came("a", "100")], [came("b", "50")]
    go(db, bank)
    bank_income.remove(db, db.scalar(select(AppUser)))
    another_company(db, bank, RS, OTHER)  # счет БОКС за это время закрыли
    go(db, bank, again=False)
    assert {t.bank_ref for t in live(db)} == {"a", "b"} and account(db, BOX).hidden_at is None


def test_typed_and_file_rows_survive_another_company(db, bank):
    bank.ops[RS] = [came("a", "100")]
    go(db, bank)
    acc = account(db)
    cash = FinAccount(name="Касса", kind="cash", currency="RUB", opening_balance_minor=0)
    db.add(cash)
    db.flush()
    for where, manual, ref in ((acc.id, True, "руками"), (cash.id, False, "файл")):
        db.add(FinTransaction(account_id=where, direction="out", amount_minor=5, currency="RUB", is_manual=manual,
                              dedup_key=ref, bank_ref=ref, occurred_on=reports.today(), status="new"))
    db.commit()
    bank.calls.clear()
    go(db, bank)
    assert bank.since(RS) != ["2025-12-31T21:00:00Z"] or reports.today() < date(2026, 1, 12)
    another_company(db, bank, OTHER)
    go(db, bank, again=False)
    assert {t.bank_ref for t in live(db)} == {"файл"}  # запись руками скрыта вместе со своим счетом, но цела
    assert not db.scalars(select(FinTransaction).where(FinTransaction.deleted_at.is_not(None))).all()
    db.expire_all()
    assert db.get(FinAccount, cash.id).hidden_at is None and account(db).hidden_at is not None
    actions = set(db.scalars(select(PlatformAuditLog.action)))
    assert "finance.account_hide" in actions and "finance.account_show" not in actions


def test_unmarked_deleted_row_does_not_compete_with_the_live_one(db, bank):
    [a] = owners(db, "A")
    ops = twins(db, bank, None, a, clocks=("00:00:00", "00:00:00"), accts=("8", "8"))
    bank.ops[RS] = ops[1:]
    go(db, bank)
    bank.ops[RS] = [{**ops[1], "operationId": "x"}]
    go(db, bank)
    assert whose(db) == {"x": a}


def test_cancelled_cost_does_not_make_twins_doubtful(db, bank):
    [a] = owners(db, "A")
    bank.ops[RS] = [spent("n0", operationDate=day(1, "00:00:00")), spent("n1", operationDate=day(1, "00:00:00"))]
    go(db, bank)
    tx = live(db)[0]
    db.add(SiteCost(client_id=a, fin_transaction_id=tx.id, operation_hash="h", kind="work", voided_at=now(),
                    occurred_on=tx.occurred_on, amount_minor=tx.amount_minor))
    db.commit()
    bank.ops[RS] = [{**o, "operationId": "new" + o["operationId"]} for o in bank.ops[RS]]
    assert go(db, bank)["doubtful"] == 0


@pytest.mark.parametrize("step", [0, 1, 2, 3])
def test_company_changed_at_any_step_of_the_pass(db, bank, monkeypatch, step):
    bank.ops[RS], bank.ops[OTHER] = [came("a", "100")], [came("c", "200")]
    go(db, bank)
    real, seen = bank_sync._same, []

    def then_change(*args, **kw):
        if len(seen) == step:
            with session_factory()() as other:
                another_company(other, bank, OTHER)
        seen.append(1)
        return real(*args, **kw)

    monkeypatch.setattr(bank_sync, "_same", then_change)
    go(db, bank)
    monkeypatch.setattr(bank_sync, "_same", real)
    go(db, bank)
    go(db, bank)
    assert [t.bank_ref for t in live(db)] == ["c"] and account(db).hidden_at is not None


@pytest.mark.parametrize("where", ["_bank_accounts", "_reconcile"])
def test_company_cannot_change_between_the_check_and_the_write(db, bank, monkeypatch, where):
    bank.ops[RS] = [came("a", "100")]
    go(db, bank)
    real, blocked = getattr(bank_sync, where), []

    def probe(*args, **kw):
        with session_factory()() as other:
            other.execute(text("SET lock_timeout = '100ms'"))
            try:
                other.execute(text("UPDATE bank_feed SET ledger_at = NULL"))
            except OperationalError:
                blocked.append(1)
            else:
                blocked.append(0)
            other.rollback()
        return real(*args, **kw)

    monkeypatch.setattr(bank_sync, where, probe)
    go(db, bank)
    assert blocked and all(blocked)


# --- закрытый счет (Issue #1618) -------------------------------------------------------------------------------------

@pytest.fixture
def boss(web, db, monkeypatch):
    """Экраны от имени суперадмина. gw не нужен: вход тестовый."""
    db.execute(text("UPDATE app_user SET platform_role = 'client'"))
    db.commit()
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    return web


def patch(web, acc_id, **fields):
    return web.post(f"/api/admin/finance/accounts/{acc_id}", json=fields, headers=H)


def month_of(db):
    [rub] = reports.dds(db, reports.current_period("month"))["currencies"]
    return rub


@pytest.mark.parametrize("trouble", ["missing", "refused"])
def test_closed_account_is_not_a_reading_error(db, bank, gw, boss, trouble):
    bank.ops[BOX], bank.balance[BOX] = [came("in", "10", operationDate=day(3)), spent("out", "10",
                                                                                     operationDate=day(2))], 0
    go(db, bank)
    if trouble == "missing":
        bank.accounts = bank.accounts[:1]
    else:
        bank.status[BOX] = 403
    go(db, bank)
    assert (account(db, BOX).bank_error, feed(db).ledger_error) == (trouble, "account")
    sign_in(boss)
    assert boss.get("/api/admin/finance").json()["bank"]["error"] == "account"
    assert patch(boss, account(db, BOX).id, closed_on=day(2)[:10]).status_code == 200
    assert boss.get("/api/admin/finance").json()["bank"]["error"] is None  # следующего чтения не ждем
    go(db, bank)
    assert (account(db, BOX).bank_error, feed(db).ledger_error) == (trouble, None)
    assert month_of(db)["complete"] is True
    bank.status[RS] = 403  # другой счет по-прежнему заметен
    go(db, bank)
    assert feed(db).ledger_error == "account"
    assert boss.get("/api/admin/finance").json()["bank"]["error"] == "account"


@pytest.mark.parametrize("emptied", [True, False])
def test_last_day_read_before_its_end(db, bank, emptied):
    """Счет закрыли в день D, а последний раз читали его в тот же день: второго чтения не будет."""
    bank.ops[BOX], bank.balance[BOX] = [came("in", "10", operationDate=day(0, "00:00:01"))], 10
    if emptied:
        bank.ops[BOX].append(spent("out", "10", operationDate=day(0, "00:00:02")))
        bank.balance[BOX] = 0
    go(db, bank)
    acc, today = account(db, BOX), reports.today()
    closed = today - timedelta(days=1)
    db.execute(update(FinTransaction).where(FinTransaction.account_id == acc.id).values(occurred_on=closed))
    late = db.scalar(select(FinImport).where(FinImport.account_id == acc.id, FinImport.period_to == today))
    late.period_from = min(late.period_from, closed)
    late.period_to, late.uploaded_at, acc.closed_on = closed, now() - timedelta(days=1), closed
    # первого числа вчерашний день лежит в выписке прошлого месяца: ее тоже читали вчера
    db.execute(update(FinImport).where(FinImport.account_id == acc.id, FinImport.period_to == closed)
               .values(uploaded_at=late.uploaded_at))
    db.commit()
    mine = reports.statements(db).get(acc.id, [])
    state = reports.coverage(mine, closed, closed, today, closed)["state"]
    assert state == ("full" if emptied else "none")
    acc.closed_on = None
    db.commit()
    assert reports.coverage(reports.statements(db).get(acc.id, []), closed, closed, today)["state"] == "none"


def test_operation_after_the_closing_day_opens_the_account(db, bank):
    bank.ops[RS] = [came("a", operationDate=day(4))]
    go(db, bank)
    account(db).closed_on = reports.today() - timedelta(days=4)
    db.commit()
    go(db, bank)
    bank.ops[BOX] = [came("other")]  # операция другого счета и отмененная операция этого счет не открывают
    db.add(FinTransaction(account_id=account(db).id, direction="out", amount_minor=5, currency="RUB", dedup_key="x",
                          occurred_on=reports.today(), status="new", is_manual=True, deleted_at=now()))
    db.commit()
    go(db, bank)
    go(db, bank)
    assert account(db).closed_on is not None
    bank.ops[RS].append(came("b"))
    go(db, bank)
    assert account(db).closed_on is None
    assert db.scalar(select(PlatformAuditLog.object_id).where(
        PlatformAuditLog.action == "finance.account_reopen")) == str(account(db).id)


def numberless(db, bank):
    bank.accounts[1]["accountNumber"] = "40802"
    go(db, bank)
    return db.scalar(select(FinAccount).where(FinAccount.bank_last4 == ""))


def test_account_that_got_its_number_can_be_removed(db, bank, gw, boss):
    blank = numberless(db, bank)
    sign_in(boss)
    url = f"/api/admin/finance/accounts/{blank.id}/remove"
    no = boss.post(url, headers=H)
    assert (no.status_code, no.json()) == (409, {"error": "account_not_removable"})  # банк его еще называет
    bank.accounts[1]["accountNumber"] = BOX
    go(db, bank)
    assert month_of(db)["complete"] is False
    assert boss.post(url, headers=H).json() == {"removed": True}
    go(db, bank)
    assert {a.bank_last4 for a in db.scalars(select(FinAccount))} == {RS[-4:], BOX[-4:]}
    assert month_of(db)["complete"] is True and feed(db).ledger_error is None
    assert boss.post(url, headers=H).status_code == 404


def test_hidden_account_is_not_removed_and_neighbours_do_not_hold(db, bank, gw, boss):
    blank = numberless(db, bank)
    blank.bank_error, blank.hidden_at, other = "missing", now(), account(db).id
    db.add(FinTransaction(account_id=other, direction="out", amount_minor=5, currency="RUB", dedup_key="x",
                          occurred_on=reports.today(), status="new"))
    db.add(FinBalanceCheck(account_id=other, as_of=reports.today(), statement_balance_minor=0, computed_minor=0,
                          diff_minor=0))
    db.commit()
    sign_in(boss)
    url = f"/api/admin/finance/accounts/{blank.id}/remove"
    assert boss.post(url, headers=H).status_code == 404
    blank.hidden_at = None
    db.commit()
    assert boss.post(url, headers=H).status_code == 200  # операции и сверки другого счета не мешают


@pytest.mark.parametrize("keep", ["operation", "deleted", "number", "typed", "file"])
def test_account_with_a_trace_is_not_removed(db, bank, gw, boss, keep):
    blank = numberless(db, bank)
    blank.bank_error = "missing"
    if keep in ("operation", "deleted"):
        db.add(FinTransaction(account_id=blank.id, direction="out", amount_minor=5, currency="RUB", dedup_key="x",
                              occurred_on=reports.today(), status="new",
                              deleted_at=now() if keep == "deleted" else None))
    elif keep == "number":
        blank.bank_last4 = "1234"
    elif keep == "file":
        db.add(FinImport(account_id=blank.id, sha256="f" * 64, source="file", status="parsed", filename="f.csv",
                         format_profile="echo"))
    else:
        blank.bank_key = None
    db.commit()
    sign_in(boss)
    r = boss.post(f"/api/admin/finance/accounts/{blank.id}/remove", headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "account_not_removable"})


def test_account_removed_in_the_middle_of_reading(db, bank):
    acc_id = account_after(db, bank)

    def removed():
        bank.on_statement = None
        with session_factory()() as other:
            other.execute(delete(FinImport).where(FinImport.account_id == acc_id))
            other.execute(delete(FinAccount).where(FinAccount.id == acc_id))
            other.commit()

    bank.on_statement = removed
    go(db, bank)
    assert db.get(FinAccount, acc_id) is None
    go(db, bank)
    assert account(db) is not None and feed(db).ledger_error is None


def account_after(db, bank):
    go(db, bank)
    acc = account(db)
    acc.bank_read_at = None  # читается первым
    db.commit()
    return acc.id


@pytest.mark.parametrize("odd", [{"typeOfOperation": "?"}, {"typeOfOperation": "?", "operationDate": "когда-то"}])
def test_unclear_operation_after_the_closing_day_opens_the_account(db, bank, gw, boss, odd):
    """Банк прислал то, что мы не разобрали: полным отчет без этого не назовем."""
    bank.ops[RS] = [came("a", operationDate=day(45)), came("old", operationDate=day(44), typeOfOperation="?")]
    go(db, bank)
    closed = reports.today() - timedelta(days=44)
    account(db).closed_on = closed
    db.commit()
    go(db, bank)
    assert account(db).closed_on == closed  # непонятная операция в сам день закрытия счет не открывает
    bank.ops[RS].append(came("b", **{"operationDate": day(0, "00:00:01"), **odd}))
    go(db, bank)
    assert account(db).closed_on is None and month_of(db)["complete"] is False
    sign_in(boss)  # и человек не закроет счет раньше месяца, где она лежит
    r = patch(boss, account(db).id, closed_on=closed.isoformat())
    assert (r.status_code, r.json()) == (409, {"error": "operations_after_closing"})
    assert patch(boss, account(db).id, closed_on=reports.today().isoformat()).status_code == 200


@pytest.mark.parametrize("closed", [True, False])
def test_closed_account_gone_from_the_choice_keeps_its_history(db, bank, closed):
    """Закрытого счета на экране выбора уже нет: сняли галочку с другого, а его операции из отчетов не ушли."""
    bank.ops[RS], bank.ops[BOX] = [came("a", "100")], [came("b", "50")]
    go(db, bank)
    another_company(db, bank, RS, OTHER)
    account(db, BOX).closed_on = reports.today() if closed else None
    db.commit()
    choose(db, RS[-4:])
    go(db, bank, again=False)
    assert (account(db, BOX).hidden_at is None) is closed
    assert {t.bank_ref for t in live(db)} == ({"a", "b"} if closed else {"a"})


def test_closed_account_still_in_the_choice_can_be_unpicked(db, bank):
    bank.ops[RS], bank.ops[BOX] = [came("a", "100")], [came("b", "50")]
    go(db, bank)
    account(db, BOX).closed_on = reports.today()
    db.commit()
    choose(db, RS[-4:])
    go(db, bank, again=False)
    assert account(db, BOX).hidden_at is not None and {t.bank_ref for t in live(db)} == {"a"}


def test_account_read_long_after_its_last_day_can_be_closed(db, bank, gw, boss):
    """Пустые месяцы после закрытия и непонятная операция другого счета не мешают."""
    bank.ops[RS] = [came("a", operationDate=day(45))]
    bank.ops[BOX] = [came("b", operationDate=day(0, "00:00:01"), typeOfOperation="?")]
    go(db, bank)
    sign_in(boss)
    assert patch(boss, account(db).id, closed_on=day(44)[:10]).status_code == 200


def test_two_accounts_gone_and_only_one_closed_is_still_an_error(db, bank):
    bank.accounts.append({**bank.accounts[1], "accountNumber": OTHER})
    bank.ops[OTHER] = []
    go(db, bank)
    account(db, BOX).closed_on = reports.today()
    db.commit()
    bank.accounts = bank.accounts[:1]
    go(db, bank)
    assert feed(db).ledger_error == "account"


def test_closed_and_unpicked_account_stays_out_after_a_rollback(db, bank, gw, boss):
    """Прежний код мог вернуть операции скрытого счета: закрытый и снятый с выбора убирается снова, хотя его уже нет
    на экране. И его прежняя ошибка раздел не тревожит."""
    bank.ops[BOX] = [came("b", "50")]
    go(db, bank)
    sign_in(boss)
    account(db, BOX).closed_on = reports.today()
    db.commit()
    choose(db, RS[-4:])
    go(db, bank, again=False)
    another_company(db, bank, RS)
    db.execute(update(FinTransaction).values(deleted_at=None))
    db.commit()
    go(db, bank)
    assert live(db) == [] and account(db, BOX).hidden_at is not None
    account(db, BOX).closed_on, account(db, BOX).bank_error, feed(db).ledger_error = None, "missing", "account"
    db.commit()
    assert boss.get("/api/admin/finance").json()["bank"]["error"] is None


def test_money_left_on_a_closed_account_is_named(db, bank, gw, boss):
    """Последний день прочитали не до конца, вывода не видели: деньги по операциям видны, хотя день не покрыт."""
    bank.ops[RS], bank.balance[RS] = [came("a", "5000", operationDate=day(0, "00:00:01"))], 5000
    go(db, bank)
    acc = account(db)
    sign_in(boss)

    def shown():
        [found] = [b for b in boss.get("/api/admin/finance").json()["balances"] if b["id"] == str(acc.id)]
        return found["leftover_minor"]

    assert shown() is None  # открытый счет
    acc.closed_on = reports.today()
    db.commit()
    assert shown() == 500000
    acc.closed_on = reports.today() - timedelta(days=1)  # остаток на день закрытия, а не на сегодня
    db.commit()
    assert shown() == 0
    acc.closed_on = reports.today()
    db.execute(delete(FinImport).where(FinImport.account_id == acc.id, FinImport.period_from < reports.today()
                                       .replace(day=1)))  # выписок не хватает
    db.commit()
    assert shown() == 500000
    acc.opening_date = None
    db.commit()
    assert shown() is None  # без начального остатка не посчитать
