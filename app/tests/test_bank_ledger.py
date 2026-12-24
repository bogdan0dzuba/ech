"""Операции счетов из банка в «Финансы» (Issue #1613). Поддельный банк, без сети."""
import ssl
from datetime import UTC, date, datetime, timedelta

import pytest
from helpers import ORIGIN, sign_in
from notify_support import make_user
from sqlalchemy import delete, select, text, update
from test_bank_income import BANK_TOKEN, BOX, OWN_INN, RS, FakeBank, op

from echo_api import bank_api, bank_income
from echo_api.database import session_factory
from echo_api.finance import bank_sync, business, reports
from echo_api.finance.models import FinAccount, FinCategory, FinImport, FinTransaction
from echo_api.models import AppUser, BankFeed, PlatformAuditLog, now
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
    return list(db.scalars(select(FinTransaction).where(FinTransaction.deleted_at.is_(None))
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
    assert len(live(db)) == 6 and account(db).bank_error == "bad_answer"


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
    assert acc.bank_error == "bad_answer" and acc.bank_read_from == odd_day and acc.opening_date is None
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
    assert account(db).bank_read_from == first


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
    go(db, bank)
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
def choose(db, *last4):
    boss = db.scalar(select(AppUser).where(AppUser.platform_role == "super_admin"))
    found = bank_income.view(db)["accounts"]
    bank_income.set_accounts(db, boss, [a["key"] for a in found if a["last4"] in last4])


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
    choose(db, "1111", "2222")
    go(db, bank, again=False)
    assert bank.since(RS)[-1].startswith("2025-12-31T21:00")
    back = {t.bank_ref: t for t in live(db)}
    assert set(back) == {"box", "own", "rs", "tax"}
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
    rub = reports.dds(db, reports.parse_period(day(1)[:4]))["currencies"][0]
    return rub["in_minor"], rub["complete"], business.receipts(db, reports.today())["statement_complete"]


@pytest.mark.parametrize("trouble", ["down", "refused", "garbled", "empty"])
def test_returned_account_is_not_a_full_zero_until_it_is_read(db, bank, trouble):
    bank.balance = {RS: 15000, BOX: 0}
    bank.ops[RS] = [came("rs", "15000")]
    go(db, bank)
    whole = totals(db)
    assert whole == (1500000, True, True)
    choose(db, "2222")
    go(db, bank, again=False)
    choose(db, "1111", "2222")
    if trouble == "empty":
        bank.ops[RS] = []
    elif trouble == "garbled":
        bank.garbled = RS
    else:
        bank.status["accounts" if trouble == "down" else RS] = 500 if trouble == "down" else 403
    go(db, bank, again=False)
    go(db, bank)
    assert totals(db) == (0, False, False)
    bank.status.clear()
    bank.garbled, bank.ops[RS] = None, [came("rs", "15000")]
    go(db, bank)
    assert totals(db) == whole and account(db).bank_error is None


def test_operations_revived_by_the_previous_release_are_removed_again(db, bank):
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
