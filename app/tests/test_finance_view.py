"""«Прибыль и счет Echo AI» для совладельца (Issue #1671): только просмотр, один выбранный счет, белый список полей."""
import uuid
from datetime import date, datetime

import pytest
from helpers import ORIGIN
from notify_support import make_client
from sqlalchemy import text
from test_admin_ai_keys import staff_user
from test_client_payments import boss, tx  # noqa: F401
from test_finance_commerce import setup as contract

from echo_api.finance import payments
from echo_api.finance.models import FinAccount, FinCategory, FinImport, FinTransaction
from echo_api.models import BankFeed, ServicePackageEvent, now

pytestmark = pytest.mark.usefixtures("dated_tariffs")

PROFIT = "/api/admin/finance/view/profit"
ACCOUNT = "/api/admin/finance/view/account"
ON = date(2026, 12, 19)
H = {"Origin": ORIGIN}


@pytest.fixture(autouse=True)
def reset(db, monkeypatch):
    monkeypatch.setattr(payments, "today", lambda: ON)
    yield
    db.rollback()
    db.execute(text("TRUNCATE finance.site_cost, finance.client_payment, finance.fin_transaction, finance.fin_import, "
                    "finance.fin_category, finance.fin_account CASCADE"))
    db.execute(text("DELETE FROM bank_feed"))
    db.commit()


@pytest.fixture
def partner(boss, db, gw):  # noqa: F811
    return staff_user(gw, db, sections=("finance_view",))


def feed(db, *keys, only=None):
    db.add(BankFeed(name="bank", token_enc=b"x", token_hint="x", only=only,
                    accounts=[{"key": k, "name": k, "last4": "0000", "error": None} for k in keys]))
    db.commit()


def bank_account(db, key="echo", name="ECHO AI, …4821", opening=100_000):
    row = FinAccount(name=name, kind="bank", opening_balance_minor=opening, opening_date=date(2026, 11, 1),
                     bank_key=key, bank_last4="4821")
    db.add(row)
    db.commit()
    return row


def statement(db, account, since=date(2026, 11, 1), until=ON):
    db.add(FinImport(account_id=account.id, filename="s", sha256=uuid.uuid4().hex, period_from=since, period_to=until,
                     status="confirmed"))
    db.commit()


def add(db, account, day, direction, amount, category=None, client=None, **over):
    db.add(FinTransaction(account_id=account.id, occurred_on=date(2026, *day) if isinstance(day, tuple) else day,
                          direction=direction, amount_minor=amount,
                          category_id=category.id if category else None, client_id=client.id if client else None,
                          dedup_key=uuid.uuid4().hex,
                          **{"counterparty_name": "ООО Хостер", "counterparty_inn": "7707083893", "note": "СЕКРЕТ-1",
                             "purpose": "СЕКРЕТ-2", "bank_ref": "СЕКРЕТ-3", **over}))
    db.commit()


def category(db, name, direction="out", section="operating"):
    row = FinCategory(name=name, direction=direction, dds_section=section)
    db.add(row)
    db.commit()
    return row


def test_movement_of_the_chosen_account(partner, db):
    """Строки, остатки и итоги сходятся; переводы владельцу одной строкой; назначение, ИНН и заметка не уходят."""
    feed(db, "echo", "tax", only=["echo"])
    echo, tax = bank_account(db), bank_account(db, "tax", "Налог")
    for account in (echo, tax):
        statement(db, account)
    hosting, transfer = category(db, "Хостинг и домены"), category(db, "Перевод между счетами", "transfer")
    out, back = category(db, "Вывод владельцу", section="financing"), category(db, "Взнос", "in", "financing")
    client, _ = make_client(db)
    client.name = "ВентПром"
    add(db, echo, (11, 20), "in", 5_000)  # прошлый месяц: только в остатке на начало
    add(db, echo, (12, 2), "out", 300, hosting)
    add(db, echo, (12, 5), "in", 90_000, client=client, counterparty_name="ИП Петров")
    add(db, echo, (12, 6), "out", 1_000, out, counterparty_name="ЛИЧНАЯ-КАРТА")
    add(db, echo, (12, 7), "out", 2_000, transfer, counterparty_name="ЛИЧНАЯ-КАРТА")
    add(db, echo, (12, 8), "in", 400, transfer)
    add(db, echo, (12, 9), "in", 600, back)
    add(db, echo, (12, 10), "out", 77, counterparty_name="НЕРАЗМЕЧЕННЫЙ")
    add(db, echo, (12, 11), "out", 55, hosting, deleted_at=now())
    add(db, echo, (12, 20), "out", 11, hosting)  # завтра: в сегодняшний остаток не входит
    add(db, tax, (12, 3), "out", 999, hosting, counterparty_name="ЧУЖОЙ-СЧЕТ")
    r = partner.get(ACCOUNT)
    assert r.status_code == 200
    body = r.json()
    assert body["account"] == {"name": "ECHO AI, …4821", "currency": "RUB", "read_at": None}
    assert [(x["day"], x["direction"], x["amount_minor"], x["title"], x["category"]) for x in body["lines"]] == [
        ("2026-12-10", "out", 77, "Не размечено", None),
        ("2026-12-05", "in", 90_000, "ВентПром", None),
        ("2026-12-02", "out", 300, "ООО Хостер", "Хостинг и домены"),
        (None, "in", 600, "Взнос", None),
        (None, "in", 400, "Взнос владельца", None),
        (None, "out", 3_000, "Вывод владельцу", None)]
    assert (body["in_minor"], body["out_minor"], body["complete"]) == (91_000, 3_377, True)
    assert body["opening"] == {"amount_minor": 105_000, "reason": None}
    assert body["closing"]["amount_minor"] == 105_000 + 91_000 - 3_377
    for hidden in ("СЕКРЕТ", "7707083893", "ЛИЧНАЯ", "НЕРАЗМЕЧЕННЫЙ", "ЧУЖОЙ", "Петров"):
        assert hidden not in r.text


def test_only_one_chosen_account_opens_the_movement(partner, db):
    """Счет не выбран, выбрано два, выбранный скрыт: закрыто, а не «все счета»."""
    closed = (409, {"error": "account_not_chosen"})
    bank_account(db)
    answers = [partner.get(ACCOUNT)]  # банк не подключен
    feed(db, "echo", "tax")
    answers.append(partner.get(ACCOUNT))  # выбор не сохранен: ведутся все
    row = db.get(BankFeed, "bank")
    row.accounts = row.accounts[:1]
    db.commit()
    answers.append(partner.get(ACCOUNT))  # счет один, но его никто не выбирал: токен могли сменить на чужой
    row.accounts = [*row.accounts, {**row.accounts[0], "key": "tax"}]
    for only in (["echo", "tax"], ["tax"], ["gone"]):  # два; выбранного нет в «Финансах»; такого счета нет
        row.only = only
        db.commit()
        answers.append(partner.get(ACCOUNT))
    row.only, row.accounts = ["echo", "tax"], row.accounts[:1]  # выбрано два, после смены токена один пропал из банка
    db.commit()
    answers.append(partner.get(ACCOUNT))
    row.only = ["echo"]
    db.commit()
    assert partner.get(ACCOUNT).status_code == 200
    db.execute(text("UPDATE finance.fin_account SET hidden_at = now()"))
    db.commit()
    answers.append(partner.get(ACCOUNT))
    assert [(r.status_code, r.json()) for r in answers] == [closed] * 8


def test_no_statement_is_unknown_not_zero(partner, db):
    feed(db, "echo", only=["echo"])
    account = bank_account(db)
    empty = partner.get(ACCOUNT, params={"month": "2026-11"}).json()
    assert (empty["in_minor"], empty["out_minor"], empty["complete"], empty["lines"]) == (None, None, False, [])
    assert empty["closing"] == {"amount_minor": None, "reason": "no_statement"}
    statement(db, account)
    read = partner.get(ACCOUNT, params={"month": "2026-11"}).json()
    assert (read["in_minor"], read["out_minor"], read["complete"]) == (0, 0, True)
    add(db, account, (11, 3), "in", 100, currency="USD")
    foreign = partner.get(ACCOUNT, params={"month": "2026-11"}).json()
    assert (foreign["complete"], foreign["foreign_rows"], foreign["in_minor"]) == (True, 1, 0)


def test_profit_rows_totals_and_nothing_else(partner, boss, db):  # noqa: F811
    good, bad, unknown = (contract(db, price=p)[0] for p in (310_000, 31_000, 62_000))
    internal, _ = contract(db, price=310_000)
    internal.internal = True
    make_client(db)  # без тарифа и расходов: в списке не нужен
    db.commit()
    for client, amount in ((good, 1_000), (bad, 90_000), (internal, 5), (None, 700)):
        body = {"client_id": str(client.id) if client else None, "amount_minor": amount, "occurred_on": "2026-12-02",
                "kind": "work" if client else "claude", "operation_key": uuid.uuid4().hex}
        assert boss.post("/api/admin/finance/costs", json=body, headers=H).status_code == 200
    r = partner.get(PROFIT)
    body = r.json()
    rows = body["rows"]
    assert [x["id"] for x in rows] == [str(c.id) for c in (bad, good, unknown)]  # сначала убыточные
    assert set(rows[0]) == {"id", "name", "site_url", "accrued_minor", "accrual_state", "cost_minor", "profit_minor",
                            "cost_incomplete"}
    assert rows[0]["profit_minor"] == rows[0]["accrued_minor"] - 90_000 < 0
    assert rows[2]["cost_minor"] is None and rows[2]["profit_minor"] is None  # расход не внесен: не ноль
    assert body["accrued"] == {"amount_minor": sum(x["accrued_minor"] for x in rows), "known": 3}
    assert body["cost"] == {"amount_minor": 91_000, "known": 2, "incomplete": 0}
    earned = rows[0]["accrued_minor"] + rows[1]["accrued_minor"]
    assert body["profit"] == {"amount_minor": earned - 91_000, "known": 2, "accrued_minor": earned}
    assert (body["shared_minor"], body["shared_incomplete"]) == (700, False)
    assert set(body) == {"month", "through", "today", "rows", "accrued", "cost", "profit", "shared_minor",
                         "shared_incomplete"}
    same = {s["id"]: s for s in boss.get("/api/admin/finance/profitability").json()["sites"]}
    assert all(same[x["id"]]["margin_minor"] == x["profit_minor"] for x in rows)


def test_nothing_known_is_not_zero_and_bad_month(partner, db):
    body = partner.get(PROFIT).json()
    assert body["rows"] == [] and body["profit"] == {"amount_minor": None, "known": 0, "accrued_minor": None}
    feed(db, "echo", only=["echo"])
    bank_account(db)
    for path in (PROFIT, ACCOUNT):
        for month in ("2027-01", "2026", "2026-Q4", "2026-13", "2000-01"):
            r = partner.get(path, params={"month": month})
            assert (r.status_code, r.json()) == (400, {"error": "invalid_month"})


def test_unreconciled_cost_is_named(partner, boss, db):  # noqa: F811
    """Расход, чья операция пропала из выписки, в сумму не входит, и экран об этом говорит. Расход без тарифа виден."""
    client, _ = make_client(db)  # тарифа нет: строка есть только из-за расхода
    for owner, kind in ((client, "work"), (None, "claude")):
        bank = tx(db, owner.id if owner else None, amount=125, direction="out")
        body = {"client_id": str(owner.id) if owner else None, "amount_minor": 125, "occurred_on": "2026-12-02",
                "kind": kind, "operation_key": uuid.uuid4().hex, "fin_transaction_id": bank}
        assert boss.post("/api/admin/finance/costs", json=body, headers=H).status_code == 200
    before = partner.get(PROFIT).json()
    assert [(x["accrual_state"], x["cost_minor"], x["cost_incomplete"]) for x in before["rows"]] == [
        ("no_package", 125, False)]
    assert (before["shared_minor"], before["shared_incomplete"]) == (125, False)
    paid, _ = contract(db)
    bank = tx(db, paid.id, amount=77, direction="out")
    body = {"client_id": str(paid.id), "amount_minor": 77, "occurred_on": "2026-12-02", "kind": "work",
            "operation_key": uuid.uuid4().hex, "fin_transaction_id": bank}
    assert boss.post("/api/admin/finance/costs", json=body, headers=H).status_code == 200
    db.execute(text("UPDATE finance.fin_transaction SET deleted_at = now()"))
    db.commit()
    after = partner.get(PROFIT).json()
    assert {x["id"]: (x["cost_minor"], x["profit_minor"], x["cost_incomplete"]) for x in after["rows"]} == {
        str(paid.id): (None, None, True), str(client.id): (None, None, True)}
    assert after["cost"] == {"amount_minor": None, "known": 0, "incomplete": 2}
    assert (after["shared_minor"], after["shared_incomplete"]) == (None, True)


def test_internal_project_is_hidden_in_every_state(partner, db):
    """Пауза, закрытие и недавняя отметка «внутренний» в расчете важнее самой отметки, но проект все равно не виден."""
    off, closed, fresh = (contract(db)[0] for _ in range(3))
    for client in (off, closed, fresh):
        client.internal = True
    off.site_off_at = closed.status_changed_at = now()
    closed.status = "closed"
    db.add(ServicePackageEvent(client_id=fresh.id, action="internal_on"))
    db.commit()
    assert partner.get(PROFIT).json()["rows"] == []


def test_long_stopped_client_leaves_the_list(partner, db):
    """Закрыли в этом месяце: строка есть, начисление неизвестно. Закрыли раньше: клиента в месяце не было."""
    client, _ = make_client(db)
    client.status, client.status_changed_at = "closed", datetime(2026, 12, 3, tzinfo=payments.MSK)
    db.commit()
    assert [x["accrual_state"] for x in partner.get(PROFIT).json()["rows"]] == ["paused"]
    client.status_changed_at = datetime(2026, 11, 30, 23, tzinfo=payments.MSK)
    db.commit()
    assert partner.get(PROFIT).json()["rows"] == []
    other, _ = make_client(db)  # тарифа нет, сайт отключили
    for month, seen in ((12, 1), (11, 0)):
        other.site_off_at = datetime(2026, month, 3, tzinfo=payments.MSK)
        db.commit()
        assert len(partner.get(PROFIT).json()["rows"]) == seen


def test_bank_mismatch_and_deleted_client_are_named(partner, db):
    feed(db, "echo", only=["echo"])
    account = bank_account(db)
    statement(db, account)
    client, _ = make_client(db)
    client.name, client.status = "ПРЕЖНЕЕ-ИМЯ", "deleted"
    add(db, account, (12, 5), "in", 500, client=client)
    for balance, error, wrong in ((None, None, False), (100_500, None, False), (90_000, None, True),
                                  (90_000, "bank_refused", False)):
        account.bank_balance_minor, account.bank_error = balance, error
        db.commit()
        body = partner.get(ACCOUNT).json()
        assert body["mismatch"] is wrong, (balance, error)
        assert body["lines"][0]["title"] == "Удаленный клиент"
    account.bank_error = None
    db.commit()
    assert partner.get(ACCOUNT, params={"month": "2026-11"}).json()["mismatch"] is False
    # завтрашняя операция: банк уже учел ее в остатке, мы еще нет; расхождения не выдумываем
    account.bank_balance_minor, account.bank_error = 1, None
    db.commit()
    assert partner.get(ACCOUNT).json()["mismatch"] is True
    add(db, account, (12, 20), "out", 5_000)
    assert partner.get(ACCOUNT).json()["mismatch"] is False
