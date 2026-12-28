"""Экраны «Финансы» (Issue #69): статьи, счета, операции и разметка, ДДС, приходы по клиентам, выгрузка CSV.

Главное: деньги считаются только по операциям выписок; нет выписки = «нет данных», а не ноль; остаток без полного
покрытия выписками не считается; переводы между своими счетами в итоги не входят; валюты не смешиваются."""
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in, stable_text
from sqlalchemy import select, text

from echo_api import yandex_oauth as y
from echo_api.finance import business, importer, reports
from echo_api.finance import payments as pay
from echo_api.finance.models import FinTransaction
from echo_api.main import app
from echo_api.models import PlatformAuditLog

H = {"Origin": ORIGIN}
TODAY = date(2026, 12, 14)
HEAD = ",".join(importer.TEMPLATE_COLUMNS) + "\n"
F = "/api/admin/finance"


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(pay, "today", lambda: TODAY)


@pytest.fixture(autouse=True)
def clean(db, tmp_path, monkeypatch):
    monkeypatch.setenv("ECHO_FINANCE_DIR", str(tmp_path / "fin"))
    yield
    db.rollback()
    db.execute(text("TRUNCATE finance.client_payment, finance.fin_balance_check, finance.fin_counterparty_rule, "
                    "finance.fin_transaction, finance.fin_import, finance.fin_category, finance.fin_account CASCADE"))
    db.commit()


@pytest.fixture
def boss(web, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    return web


def person(gw, uid, login, code):
    gw.info = y.YandexUser(uid, login, login.title())
    c = TestClient(app, follow_redirects=False)
    sign_in(c, code)
    return c


@pytest.fixture
def petr(boss, gw):
    return person(gw, "4004", "petr", "code-3")


def cid(c):
    return c.get("/api/me").json()["client"]["id"]


def account(boss, name="Расчетный", currency="RUB", opening_date="2026-11-01", opening=100000):
    r = boss.post(f"{F}/accounts", json={"name": name, "kind": "bank", "currency": currency,
                                         "opening_balance_minor": opening, "opening_date": opening_date}, headers=H)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def load(boss, acct, rows, period=None, name="s.csv"):
    """Загрузить и подтвердить выписку. rows: строки шаблона без заголовка."""
    q = f"{F}/imports?account_id={acct}&filename={name}"
    if period:
        q += f"&period_from={period[0]}&period_to={period[1]}"
    r = boss.post(q, content=(HEAD + "".join(rows)).encode(), headers={"Content-Type": "text/csv", **H})
    assert r.status_code == 201, r.text
    done = boss.post(f"{F}/imports/{r.json()['id']}/confirm", headers=H)
    assert done.status_code == 200, done.text
    return r.json()["id"]


def row(day, direction, amount, ref, currency="RUB", name="ООО Ромашка", inn="", purpose="оплата"):
    return f"{day},{direction},{amount},{currency},{name},{inn},{purpose},{ref}\n"


def ops(boss, **params):
    r = boss.get(f"{F}/transactions", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def seed(boss):
    r = boss.post(f"{F}/categories/seed", headers=H)
    assert r.status_code == 201, r.text
    return {c["name"]: c["id"] for c in r.json()["items"]}


def label(boss, ids, **fields):
    return boss.post(f"{F}/transactions/label", json={"ids": ids, **fields}, headers=H)


def stale(db, minutes=11):
    db.execute(text("UPDATE user_session SET created_at = now() - make_interval(mins => :m)"), {"m": minutes})
    db.commit()


def block(report, currency="RUB"):
    return next(b for b in report["currencies"] if b["currency"] == currency)


def acc_view(report, acct):
    return next(a for a in report["accounts"] if a["id"] == acct)


# --- права ---------------------------------------------------------------------------------------------------

def test_client_and_closed_section_get_nothing(boss, petr, db, gw):
    acct = account(boss)
    load(boss, acct, [row("2026-11-02", "in", "15000", "A1", name="СекретныйПлательщик")], ("2026-11-01", "2026-11-30"))
    for path in ("/transactions", "/dds", "/income", "/categories", "/transactions.csv"):
        r = petr.get(F + path)
        assert (r.status_code, r.json()) == (403, {"error": "admin_only"}), path
        assert "СекретныйПлательщик" not in r.text
    boss.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    olga = person(gw, "3003", "olga", "code-2")
    for path in ("/transactions", "/dds", "/income", "/categories"):
        r = olga.get(F + path)
        assert (r.status_code, r.json()) == (403, {"error": "section_closed"}), path
    r = olga.post(f"{F}/transactions/label", json={"ids": [acct], "note": "x"}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "section_closed"})


# --- статьи ----------------------------------------------------------------------------------------------------

def test_seed_once_and_category_rules(boss):
    cats = seed(boss)
    assert len(cats) == 13 and "Перевод между счетами" in cats
    assert boss.post(f"{F}/categories/seed", headers=H).json() == {"error": "categories_exist"}
    r = boss.post(f"{F}/categories", json={"name": "оплата ОТ клиента", "direction": "in"}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "name_taken"})  # без учета регистра
    for body, code in (({"name": "X", "direction": "sideways"}, "invalid_direction"),
                       ({"name": "X", "direction": "in", "dds_section": "magic"}, "invalid_section"),
                       ({"name": "  ", "direction": "in"}, "invalid_name"),
                       ({"name": "a‮b", "direction": "in"}, "invalid_name"),
                       ({"name": "X", "direction": "in", "sort": -1}, "invalid_sort")):
        r = boss.post(f"{F}/categories", json=body, headers=H)
        assert (r.status_code, r.json()) == (400, {"error": code}), body
    r = boss.post(f"{F}/categories", json={"name": "Кредит", "direction": "in", "dds_section": "financing"}, headers=H)
    assert r.status_code == 201 and r.json()["dds_section"] == "financing"
    assert boss.post(f"{F}/categories", json={"name": "Y", "direction": "in", "extra": 1}, headers=H).status_code == 422


def test_used_category_keeps_direction_inactive_is_not_assignable(boss):
    cats = seed(boss)
    acct = account(boss)
    load(boss, acct, [row("2026-12-01", "in", "100", "A1")], ("2026-12-01", "2026-12-01"))
    tid = ops(boss)["items"][0]["id"]
    assert label(boss, [tid], category_id=cats["Прочие поступления"]).status_code == 200
    r = boss.post(f"{F}/categories/{cats['Прочие поступления']}", json={"direction": "out"}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "category_in_use"})
    r = boss.post(f"{F}/categories/{cats['Прочие поступления']}", json={"dds_section": "investing", "name": "Иное"},
                  headers=H)
    assert r.status_code == 200 and r.json()["used"] == 1 and r.json()["name"] == "Иное"
    boss.post(f"{F}/categories/{cats['Оплата от клиента']}", json={"is_active": False}, headers=H)
    r = label(boss, [tid], category_id=cats["Оплата от клиента"])
    assert (r.status_code, r.json()) == (409, {"error": "category_inactive"})
    unused = cats["Прочие расходы"]
    assert boss.post(f"{F}/categories/{unused}", json={"direction": "in"}, headers=H).json()["direction"] == "in"


# --- разметка ----------------------------------------------------------------------------------------------------

def test_label_direction_bulk_all_or_nothing_and_status(boss, db):
    cats = seed(boss)
    acct = account(boss)
    load(boss, acct, [row("2026-12-01", "in", "100", "A1"), row("2026-12-02", "out", "50", "A2"),
                      row("2026-12-03", "out", "70", "A3")], ("2026-12-01", "2026-12-03"))
    items = {i["bank_ref"]: i for i in ops(boss)["items"]}
    ids = [items["A1"]["id"], items["A2"]["id"]]
    r = label(boss, ids, category_id=cats["Хостинг и домены"])  # расходная статья у прихода
    assert (r.status_code, r.json()) == (409, {"error": "category_direction"})
    assert all(i["category_id"] is None for i in ops(boss)["items"])  # ни одна не изменилась
    assert label(boss, ids, category_id=cats["Перевод между счетами"]).json() == {"updated": 2}  # перевод: оба
    after = {i["bank_ref"]: i for i in ops(boss)["items"]}
    assert after["A1"]["status"] == after["A2"]["status"] == "categorized"
    assert after["A3"]["status"] == "new"
    assert ops(boss)["unlabeled"] == 1
    assert label(boss, [ids[0]], category_id=None).json() == {"updated": 1}
    assert ops(boss, category_id="none")["total"] == 2
    unknown = "00000000-0000-0000-0000-000000000000"
    assert label(boss, [ids[0], unknown], note="x").json() == {"error": "transaction_not_found"}
    assert label(boss, [ids[0]]).json() == {"error": "nothing_to_change"}
    assert label(boss, [ids[0]], note="a\x00b").json() == {"error": "invalid_note"}
    assert label(boss, [ids[0]], category_id=unknown).json() == {"error": "category_not_found"}
    assert label(boss, [ids[0]], client_id=unknown).json() == {"error": "client_not_found"}
    assert label(boss, [], note="x").status_code == 422
    assert label(boss, ["x"] * 501, note="x").status_code == 422


def test_label_cannot_touch_deleted_and_never_changes_money(boss, db):
    seed(boss)
    acct = account(boss)
    imp = load(boss, acct, [row("2026-12-01", "in", "100", "A1")], ("2026-12-01", "2026-12-01"))
    tid = ops(boss)["items"][0]["id"]
    for extra in ({"amount_minor": 1}, {"direction": "out"}, {"occurred_on": "2026-01-01"}):
        assert label(boss, [tid], note="x", **extra).status_code == 422  # лишние поля отвергаются
    boss.post(f"{F}/imports/{imp}/reject", headers=H)
    assert label(boss, [tid], note="x").json() == {"error": "transaction_deleted"}
    db.expire_all()
    t = db.scalar(select(FinTransaction))
    assert (t.amount_minor, t.direction, t.occurred_on) == (10000, "in", date(2026, 12, 1))


def test_client_of_linked_transaction_cannot_change(boss, petr, db, gw):
    acct = account(boss)
    load(boss, acct, [row("2026-12-01", "in", "9000", "A1")], ("2026-12-01", "2026-12-01"))
    tid = ops(boss)["items"][0]["id"]
    me = cid(petr)
    assert label(boss, [tid], client_id=me).status_code == 200
    r = boss.post(f"{F}/clients/{me}/payments", json={
        "amount_minor": 900000, "paid_on": "2026-12-01", "period_from": "2026-12-01", "period_to": "2026-12-31",
        "fin_transaction_id": tid}, headers=H)
    assert r.status_code == 200, r.text
    assert ops(boss)["items"][0]["payment_id"] == r.json()["id"]
    other = cid(person(gw, "5005", "anna", "code-4"))
    assert label(boss, [tid], client_id=other).json() == {"error": "transaction_linked"}
    assert label(boss, [tid], client_id=None).json() == {"error": "transaction_linked"}
    assert label(boss, [tid], client_id=me, note="тот же клиент").status_code == 200
    boss.post(f"/api/admin/finance/payments/{r.json()['id']}/void", json={"reason": "ошибка"}, headers=H)
    assert label(boss, [tid], client_id=other).status_code == 200  # аннулированная оплата операцию освободила


# --- ДДС ---------------------------------------------------------------------------------------------------------

def test_stale_list_does_not_overwrite_another_client(boss, petr, db, gw):
    acct = account(boss)
    rows = [row("2026-12-01", "in", "100", "A1"), row("2026-12-02", "in", "200", "A2")]
    load(boss, acct, rows, ("2026-12-01", "2026-12-02"))
    first, second = [t["id"] for t in ops(boss)["items"]]
    me, other = cid(petr), cid(person(gw, "5005", "anna", "code-4"))
    assert label(boss, [first], client_id=me).status_code == 200
    r = label(boss, [first, second], client_id=other, only_without_client=True)
    assert (r.status_code, r.json()) == (409, {"error": "client_already_set"})
    assert {t["id"]: t["client_id"] for t in ops(boss)["items"]} == {first: me, second: None}  # все или ни одной
    assert label(boss, [first, second], client_id=me, only_without_client=True).status_code == 200  # повтор не вреден
    assert label(boss, [first], client_id=other).status_code == 200  # разметка в «Операциях» меняет клиента, как раньше


def test_dds_sections_transfers_balances_and_identity(boss, petr, db):
    cats = seed(boss)
    boss.post(f"{F}/categories", json={"name": "Займ", "direction": "in", "dds_section": "financing"}, headers=H)
    cats = {c["name"]: c["id"] for c in boss.get(f"{F}/categories").json()["items"]}
    acct = account(boss, opening=100000)  # 1000,00 на начало 01.11.2026
    load(boss, acct, [row("2026-11-05", "in", "500", "N1")], ("2026-11-01", "2026-11-30"), name="nov.csv")
    load(boss, acct, [row("2026-12-01", "in", "15000", "D1"), row("2026-12-02", "out", "990.50", "D2"),
                      row("2026-12-03", "out", "200", "D3"), row("2026-12-04", "in", "300", "D4"),
                      row("2026-12-05", "in", "1000", "D5"), row("2026-12-06", "in", "0.01", "D6")],
         ("2026-12-01", "2026-12-14"), name="dec.csv")
    by = {i["bank_ref"]: i["id"] for i in ops(boss)["items"]}
    label(boss, [by["D1"]], category_id=cats["Оплата от клиента"], client_id=cid(petr))
    label(boss, [by["D2"]], category_id=cats["Хостинг и домены"])
    label(boss, [by["D3"], by["D4"]], category_id=cats["Перевод между счетами"])
    label(boss, [by["D5"]], category_id=cats["Займ"])
    r = boss.get(f"{F}/dds", params={"period": "2026-12"}).json()
    b = block(r)
    op = next(s for s in b["sections"] if s["key"] == "operating")
    fin = next(s for s in b["sections"] if s["key"] == "financing")
    assert (op["in_minor"], op["out_minor"], op["net_minor"]) == (1500000, 99050, 1400950)
    assert [c["name"] for c in op["categories"]] == ["Оплата от клиента", "Хостинг и домены"]
    assert (fin["in_minor"], fin["categories"][0]["count"]) == (100000, 1)
    assert b["uncategorized"] == {"in_minor": 1, "out_minor": 0, "count": 1}
    assert b["transfers"] == {"in_minor": 30000, "out_minor": 20000, "count": 2, "net_minor": 10000}
    assert (b["in_minor"], b["out_minor"]) == (1500000 + 100000 + 1, 99050)  # переводы не в итогах
    assert b["opening_minor"] == 100000 + 50000  # начало декабря: начальный остаток и ноябрь
    assert b["opening_minor"] + b["net_minor"] + b["transfers"]["net_minor"] == b["closing_minor"]
    a = acc_view(r, acct)
    assert a["coverage"] == {"state": "full", "until": "2026-12-14", "gaps": [], "error_ranges": []}
    assert a["closing"] == {"amount_minor": b["closing_minor"], "reason": None, "as_of": "2026-12-15"}
    assert a["opening"]["amount_minor"] == 150000 and a["last_statement"] == "2026-12-14"
    assert [s["filename"] for s in a["sources"]] == ["dec.csv"]
    nov = boss.get(f"{F}/dds", params={"period": "2026-11"}).json()
    assert block(nov)["closing_minor"] == 150000 and acc_view(nov, acct)["coverage"]["state"] == "full"
    assert r["previous"]["period"] == "2026-11" and r["previous"]["currencies"][0]["in_minor"] == 50000
    # оплата клиента (раздел 4а) ДДС не меняет
    before = boss.get(f"{F}/dds", params={"period": "2026-12"}).json()["currencies"]
    boss.post(f"{F}/clients/{cid(petr)}/payments", json={
        "amount_minor": 777700, "paid_on": "2026-12-10", "period_from": "2026-12-10", "period_to": "2027-01-09"},
        headers=H)
    assert boss.get(f"{F}/dds", params={"period": "2026-12"}).json()["currencies"] == before


def test_no_statement_is_no_data_not_zero(boss):
    empty = boss.get(f"{F}/dds", params={"period": "2026-12"}).json()
    assert empty["currencies"] == [] and empty["accounts"] == []
    acct = account(boss, opening_date=None)
    r = boss.get(f"{F}/dds", params={"period": "2026-10"}).json()
    a = acc_view(r, acct)
    assert a["coverage"]["state"] == "none" and a["in_minor"] is None and a["out_minor"] is None
    assert a["opening"] == {"amount_minor": None, "reason": "no_opening"}
    assert block(r)["opening_minor"] is None and block(r)["complete"] is False
    b = block(r)  # ни одной выписки за период: итоги «нет данных», а не 0
    assert b["no_data"] is True and (b["in_minor"], b["out_minor"], b["net_minor"]) == (None, None, None)
    assert all(s["net_minor"] is None for s in b["sections"]) and b["transfers"]["net_minor"] is None
    future = acc_view(boss.get(f"{F}/dds", params={"period": "2027-02"}).json(), acct)
    assert future["coverage"]["state"] == "future" and future["in_minor"] is None


def test_previous_period_without_statement_is_no_data(boss):
    acct = account(boss, opening_date="2026-11-01", opening=0)
    load(boss, acct, [row("2026-12-02", "in", "10", "A1")], ("2026-12-01", "2026-12-10"))
    r = boss.get(f"{F}/dds", params={"period": "2026-12"}).json()
    prev = r["previous"]["currencies"][0]
    assert prev["no_data"] is True and (prev["in_minor"], prev["out_minor"], prev["net_minor"]) == (None, None, None)
    nov = block(boss.get(f"{F}/dds", params={"period": "2026-11"}).json())
    assert nov["no_data"] is True and nov["in_minor"] is None
    dec = block(r)
    assert dec["no_data"] is False and dec["in_minor"] == 1000 and dec["complete"] is False  # частично: числа есть
    month = boss.get(F).json()["month"]["currencies"][0]
    assert month["no_data"] is False and month["in_minor"] == 1000


def test_overview_latest_balance_is_last_covered_day(boss):
    acct = account(boss, opening_date="2026-12-01", opening=500)
    load(boss, acct, [row("2026-12-02", "in", "10", "A1")], ("2026-12-01", "2026-12-10"))
    bal = boss.get(F).json()["balances"][0]
    assert bal["closing"]["amount_minor"] is None  # на сегодня не хватает выписок за 11-14.12
    assert bal["latest"] == {"amount_minor": 1500, "reason": None, "end_of": "2026-12-10"}
    acct2 = account(boss, name="Без выписок", opening_date="2026-12-01", opening=500)
    latest = next(b for b in boss.get(F).json()["balances"] if b["id"] == acct2)["latest"]
    assert latest == {"amount_minor": None, "reason": "no_statement", "end_of": None}
    acct3 = account(boss, name="Без даты", opening_date=None)
    latest = next(b for b in boss.get(F).json()["balances"] if b["id"] == acct3)["latest"]
    assert latest["amount_minor"] is None and latest["reason"] == "no_opening"


def test_income_lists_sources(boss):
    acct = account(boss)
    imp = load(boss, acct, [row("2026-03-01", "in", "10", "A1")], ("2026-03-01", "2026-03-31"), name="mar.csv")
    a = boss.get(f"{F}/income", params={"year": 2026}).json()["accounts"][0]
    assert [(s["id"], s["filename"]) for s in a["sources"]] == [(imp, "mar.csv")]


def test_empty_statement_with_period_is_zero_by_data(boss):
    acct = account(boss, opening_date="2026-10-01", opening=5000)
    load(boss, acct, [], ("2026-10-01", "2026-10-31"))
    r = boss.get(f"{F}/dds", params={"period": "2026-10"}).json()
    a = acc_view(r, acct)
    assert a["coverage"]["state"] == "full" and (a["in_minor"], a["out_minor"]) == (0, 0)
    assert a["closing"]["amount_minor"] == 5000 and block(r)["complete"] is True


def test_gap_and_error_rows_make_balance_unknown(boss):
    acct = account(boss, opening_date="2026-12-01", opening=0)
    load(boss, acct, [row("2026-12-02", "in", "10", "A1")])  # без периода: 01.12 не покрыт
    r = boss.get(f"{F}/dds", params={"period": "2026-12"}).json()
    assert acc_view(r, acct)["coverage"]["gaps"][0] == ["2026-12-01", "2026-12-01"]
    acct2 = account(boss, name="Второй", opening_date="2026-12-01", opening=0)
    load(boss, acct2, [row("2026-12-01", "in", "10", "B1"), row("2026-12-02", "in", "-5", "B2")],
         ("2026-12-01", "2026-12-13"))
    a = acc_view(boss.get(f"{F}/dds", params={"period": "2026-12"}).json(), acct2)
    assert a["coverage"]["state"] == "partial" and a["coverage"]["error_ranges"] == [["2026-12-01", "2026-12-13"]]
    assert a["closing"]["amount_minor"] is None
    load(boss, acct2, [row("2026-12-01", "in", "10", "B1"), row("2026-12-02", "in", "5", "B2")],
         ("2026-12-01", "2026-12-14"), name="fixed.csv")  # исправленная выписка закрывает ошибки
    a = acc_view(boss.get(f"{F}/dds", params={"period": "2026-12"}).json(), acct2)
    assert a["coverage"]["state"] == "full" and a["closing"]["amount_minor"] == 1500


def test_currencies_are_not_mixed(boss):
    acct = account(boss, opening=0, opening_date="2026-12-01")
    usd = account(boss, name="Валютный", currency="USD", opening=1000, opening_date="2026-12-01")
    load(boss, acct, [row("2026-12-01", "in", "100", "R1"), row("2026-12-02", "in", "7", "U1", currency="USD")],
         ("2026-12-01", "2026-12-14"))
    load(boss, usd, [row("2026-12-03", "out", "2", "U2", currency="USD")], ("2026-12-01", "2026-12-14"))
    r = boss.get(f"{F}/dds", params={"period": "2026-12"}).json()
    assert [b["currency"] for b in r["currencies"]] == ["RUB", "USD"]
    assert block(r)["in_minor"] == 10000 and block(r, "USD")["in_minor"] == 700
    a = acc_view(r, acct)
    assert a["foreign_rows"] == 1 and a["closing"]["amount_minor"] == 10000  # доллары в рублевый остаток не входят
    assert block(r, "USD")["closing_minor"] == 1000 - 200


def test_reject_removes_from_report_and_bad_period(boss):
    acct = account(boss, opening_date="2026-12-01", opening=0)
    imp = load(boss, acct, [row("2026-12-01", "in", "100", "R1")], ("2026-12-01", "2026-12-14"))
    assert block(boss.get(f"{F}/dds").json())["in_minor"] == 10000  # без period: текущий месяц
    boss.post(f"{F}/imports/{imp}/reject", headers=H)
    r = boss.get(f"{F}/dds").json()
    assert block(r)["in_minor"] is None and acc_view(r, acct)["coverage"]["state"] == "none"  # не ноль
    for bad in ("2026-13", "2019", "2026-Q5", "26-12", "2101", "x"):
        assert boss.get(f"{F}/dds", params={"period": bad}).json() == {"error": "bad_period"}, bad
    q = boss.get(f"{F}/dds", params={"period": "2026-Q4"}).json()
    assert (q["from"], q["to"], q["previous"]["period"]) == ("2026-10-01", "2026-12-31", "2026-Q3")
    assert boss.get(f"{F}/dds", params={"period": "2020"}).json()["previous"] is None


def test_period_parsing_edges():
    assert reports.parse_period("2024-02").end == date(2024, 2, 29)
    assert reports.parse_period("2026-01").previous().key == "2025-12"
    assert reports.parse_period("2026-Q1").previous().key == "2025-Q4"
    assert reports.parse_period("2026").previous().key == "2025"


# --- приходы по клиентам -------------------------------------------------------------------------------------

def test_income_by_client_month_unlabeled_and_transfers(boss, petr):
    cats = seed(boss)
    acct = account(boss)
    load(boss, acct, [row("2026-01-15", "in", "100", "J1"), row("2026-03-01", "in", "200", "M1"),
                      row("2026-03-02", "in", "50", "M2"), row("2026-03-03", "in", "999", "T1"),
                      row("2026-03-04", "out", "10", "O1"), row("2026-03-05", "in", "3", "U1", currency="USD"),
                      row("2025-12-31", "in", "1", "Y0")], ("2025-12-01", "2026-12-14"))
    by = {i["bank_ref"]: i["id"] for i in ops(boss, limit=200)["items"]}
    me = cid(petr)
    label(boss, [by["J1"], by["M1"], by["O1"], by["U1"]], client_id=me)
    label(boss, [by["T1"]], category_id=cats["Перевод между счетами"])
    r = boss.get(f"{F}/income", params={"year": 2026}).json()
    rub = block(r)
    assert len(rub["rows"]) == 1 and rub["rows"][0]["client_id"] == me
    assert rub["rows"][0]["months"][0] == 10000 and rub["rows"][0]["months"][2] == 20000
    assert (rub["rows"][0]["count"], rub["rows"][0]["last_on"], rub["rows"][0]["total_minor"]) == (2, "2026-03-01",
                                                                                                    30000)
    assert rub["unlabeled"]["total_minor"] == 5000 and rub["unlabeled_minor"] == 5000  # перевод и расход не входят
    assert rub["total_minor"] == 35000 and rub["months"][2] == 25000
    assert block(r, "USD")["rows"][0]["total_minor"] == 300
    assert boss.get(f"{F}/income", params={"year": 2019}).status_code == 422
    assert boss.get(f"{F}/income").json()["year"] == 2026


# --- список, поиск, выгрузка ---------------------------------------------------------------------------------

def test_list_filters_search_and_sums(boss):
    acct = account(boss)
    load(boss, acct, [row("2026-12-01", "in", "100", "A1", name="100% Ромашка"),
                      row("2026-12-02", "out", "30", "A2", name="Хостинг_1"),
                      row("2026-12-03", "out", "20", "A3", name="Прочее")], ("2026-12-01", "2026-12-03"))
    assert ops(boss, q="100%")["total"] == 1
    assert ops(boss, q="%")["total"] == 1  # знак процента ищется буквально
    assert ops(boss, q="_")["total"] == 1
    assert ops(boss, direction="out")["sums"] == [{"currency": "RUB", "direction": "out", "amount_minor": 5000,
                                                    "count": 2}]
    assert ops(boss, date_from="2026-12-02", date_to="2026-12-02")["total"] == 1
    page = ops(boss, limit=1, offset=1)
    assert page["total"] == 3 and len(page["items"]) == 1 and page["items"][0]["bank_ref"] == "A2"
    for bad in ({"status": "x"}, {"direction": "sideways"}, {"date_from": "01.12.2026"}, {"account_id": "x"},
                {"q": "a‮b"}):
        r = boss.get(f"{F}/transactions", params=bad)
        assert (r.status_code, r.json()) == (400, {"error": "bad_filter"}), bad


def test_csv_export_escapes_formulas_and_is_audited(boss, db):
    acct = account(boss)
    load(boss, acct, [row("2026-12-01", "in", "100.5", "=HYPERLINK(1)", name="@SUM(A1)", purpose="+1"),
                      row("2026-12-02", "out", "3", "-2", name="Обычный")], ("2026-12-01", "2026-12-02"))
    r = boss.get(f"{F}/transactions.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert r.headers["cache-control"] == "no-store"
    body = r.content.decode("utf-8-sig")
    lines = body.split("\r\n")
    assert lines[0].startswith("date;account;direction;amount")
    assert "'@SUM(A1)" in lines[1] and "'+1" in lines[1] and "'=HYPERLINK(1)" in lines[1] and ";100.50;" in lines[1]
    assert ";'-2;" in lines[2]
    rows = db.execute(select(PlatformAuditLog.action, PlatformAuditLog.detail)
                      .where(PlatformAuditLog.action == "finance.export")).all()
    assert rows == [("finance.export", {"rows": 2})]


def test_audit_has_no_amounts_or_names(boss, petr, db):
    cats = seed(boss)
    acct = account(boss)
    load(boss, acct, [row("2026-12-01", "in", "123.45", "A1", name="ТайныйПлательщик")], ("2026-12-01", "2026-12-01"))
    tid = ops(boss)["items"][0]["id"]
    label(boss, [tid], category_id=cats["Оплата от клиента"], client_id=cid(petr), note="ТайнаяЗаметка")
    boss.post(f"{F}/accounts/{acct}", json={"opening_balance_minor": 4242}, headers=H)
    dump = stable_text(str(db.execute(select(PlatformAuditLog.action, PlatformAuditLog.detail)).all()))
    for secret in ("ТайныйПлательщик", "ТайнаяЗаметка", "12345", "4242"):
        assert secret not in dump, secret
    assert "finance.label" in dump and "finance.account_update" in dump
    detail = db.scalar(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "finance.label"))
    assert detail["ids"] == [tid] and detail["rows"] == 1  # по журналу видно, какие операции переразмечены


# --- загрузка с периодом и настройки счета ----------------------------------------------------------------

def test_upload_declared_period_rules(boss):
    acct = account(boss)
    url = f"{F}/imports?account_id={acct}"
    body = (HEAD + row("2026-12-05", "in", "1", "A1")).encode()
    for q, code in (("&period_from=2026-12-06&period_to=2026-12-10", "period_excludes_rows"),
                    ("&period_from=2026-12-01", "bad_period"), ("&period_from=2026-12-10&period_to=2026-12-01",
                                                                "bad_period"),
                    ("&period_from=2026-12-01&period_to=2026-12-15", "period_in_future"),
                    ("&period_from=01.12.2026&period_to=2026-12-10", "bad_period")):
        r = boss.post(url + q, content=body, headers=H)
        assert (r.status_code, r.json()) == (400, {"error": code}), q
    r = boss.post(url, content=HEAD.encode(), headers=H)
    assert (r.status_code, r.json()) == (400, {"error": "period_required"})
    r = boss.post(url + "&period_from=2026-12-01&period_to=2026-12-14", content=body, headers=H)
    assert r.status_code == 201 and (r.json()["period_from"], r.json()["period_to"]) == ("2026-12-01", "2026-12-14")


def test_account_update(boss):
    acct = account(boss, opening_date=None)
    r = boss.post(f"{F}/accounts/{acct}", json={"opening_date": "2026-12-01", "opening_balance_minor": -500,
                                                 "name": " Новый  счет ", "is_active": False}, headers=H)
    assert r.status_code == 200
    assert (r.json()["name"], r.json()["opening_balance_minor"], r.json()["is_active"]) == ("Новый счет", -500, False)
    r = boss.post(f"{F}/accounts/{acct}", json={"opening_date": None}, headers=H)
    assert r.json()["opening_balance_minor"] is None  # без даты остаток не показывается
    for body, code in (({"currency": "USD"}, None), ({"opening_balance_minor": 1.5}, None),
                       ({"opening_balance_minor": 10**16}, "bad_balance"), ({"kind": "x"}, "bad_kind"),
                       ({"opening_date": "2019-12-31"}, "bad_date"), ({"name": ""}, "bad_name"),
                       ({"is_active": None}, "bad_active")):
        r = boss.post(f"{F}/accounts/{acct}", json=body, headers=H)
        assert r.status_code == (422 if code is None else 400), body
        if code:
            assert r.json() == {"error": code}


def test_overview_numbers(boss):
    seed(boss)
    acct = account(boss, opening_date="2026-12-01", opening=1000)
    load(boss, acct, [row("2026-12-01", "in", "100", "A1"), row("2026-12-02", "out", "1", "A2")],
         ("2026-12-01", "2026-12-14"))
    r = boss.get(F).json()
    assert r["to_label"] == 2 and r["imports_parsed"] == 0 and r["today"] == "2026-12-14"
    bal = r["balances"][0]
    assert bal["closing"]["amount_minor"] == 1000 + 10000 - 100 and bal["closing"]["as_of"] == "2026-12-15"
    assert r["month"]["currencies"][0]["net_minor"] == 9900


def test_label_waits_for_category_change(boss, db):
    """Разметка берет ту же блокировку статей, что и их изменение: пока статью меняют, разметка ждет и потом видит
    новое направление (приход не получает расходную статью)."""
    import threading

    from echo_api.database import session_factory

    acct = account(boss)
    load(boss, acct, [row("2026-12-01", "in", "100", "A1")], ("2026-12-01", "2026-12-01"))
    tid = ops(boss)["items"][0]["id"]
    cid_ = boss.post(f"{F}/categories", json={"name": "Новая", "direction": "in"}, headers=H).json()["id"]
    s1 = session_factory()()
    result = {}
    try:
        s1.execute(text("SELECT pg_advisory_xact_lock(69001)"))
        s1.execute(text("UPDATE finance.fin_category SET direction = 'out' WHERE id = :i"), {"i": cid_})

        def run():
            result["r"] = label(boss, [tid], category_id=cid_)

        t = threading.Thread(target=run)
        t.start()
        t.join(0.7)
        assert t.is_alive(), "разметка должна ждать блокировку статей"
        s1.commit()
        t.join(10)
    finally:
        s1.close()
    assert result["r"].json() == {"error": "category_direction"}


def test_foreign_currency_rows_make_block_incomplete(boss):
    usd = account(boss, name="Валютный", currency="USD", opening=0, opening_date="2026-12-01")
    load(boss, usd, [row("2026-12-02", "in", "15", "R1", currency="RUB")], ("2026-12-01", "2026-12-14"))
    rub = account(boss, name="Рублевый", opening=0, opening_date="2026-12-01")
    load(boss, rub, [row("2026-12-02", "in", "10", "R2")], ("2026-12-01", "2026-12-14"))
    b = block(boss.get(f"{F}/dds", params={"period": "2026-12"}).json())
    assert b["foreign_rows"] == 1 and b["complete"] is False  # рубли на долларовом счете не сходятся с остатками


def test_non_ascii_digits_are_not_a_period(boss):
    assert boss.get(f"{F}/dds", params={"period": "٢٠٢٦-١٢"}).json() == {"error": "bad_period"}
    assert boss.get(f"{F}/transactions", params={"date_from": "٢٠٢٦-١٢-٠١"}).json() == {"error": "bad_filter"}


# --- закрытый счет (Issue #1618) и выписка без принятых строк (Issue #328) -------------------------------------------

def close(boss, acct, day):
    return boss.post(f"{F}/accounts/{acct}", json={"closed_on": day}, headers=H)


def dds_of(boss, period):
    return boss.get(f"{F}/dds", params={"period": period}).json()


def two_accounts(boss):
    """«Старый» с выпиской по 20.10 и «Новый» с выписками по сегодня."""
    old = account(boss, name="Старый", opening_date="2026-10-01", opening=0)
    load(boss, old, [row("2026-10-02", "in", "10", "A1"), row("2026-10-20", "out", "10", "A2")],
         ("2026-10-01", "2026-10-20"), name="old.csv")
    new = account(boss, name="Новый", opening_date="2026-10-01", opening=0)
    load(boss, new, [row("2026-11-05", "in", "7", "B1")], ("2026-10-01", "2026-12-14"), name="new.csv")
    return old, new


def test_closed_account_does_not_spoil_later_months(boss, db):
    old, _ = two_accounts(boss)
    before = {p: block(dds_of(boss, p))["complete"] for p in ("2026-10", "2026-11", "2026-12", "2026-Q4")}
    assert set(before.values()) == {False}  # без даты закрытия отчет по-прежнему неполный
    boss.post(f"{F}/accounts/{old}", json={"is_active": False}, headers=H)
    assert block(dds_of(boss, "2026-11"))["complete"] is False
    r = close(boss, old, "2026-10-20")
    assert (r.status_code, r.json()["closed_on"]) == (200, "2026-10-20")
    closing, after = dds_of(boss, "2026-10"), dds_of(boss, "2026-11")
    assert block(closing)["complete"] is True and acc_view(closing, old)["coverage"] == {
        "state": "full", "until": "2026-10-20", "gaps": [], "error_ranges": []}
    a = acc_view(after, old)
    assert a["coverage"]["state"] == "closed" and (a["in_minor"], a["out_minor"]) == (0, 0)
    b = block(after)
    assert (b["complete"], b["no_data"], b["in_minor"], b["opening_minor"], b["closing_minor"]) == (
        True, False, 700, 0, 700)
    assert block(dds_of(boss, "2026-Q4"))["complete"] is True
    income = boss.get(f"{F}/income", params={"year": 2026}).json()["accounts"]
    assert next(x for x in income if x["id"] == old)["coverage"]["until"] == "2026-10-20"
    latest = next(x for x in boss.get(F).json()["balances"] if x["id"] == old)["latest"]
    assert latest == {"amount_minor": 0, "reason": None, "end_of": "2026-10-20"}
    assert business.receipts(db, TODAY)["statement_complete"] is True
    assert close(boss, old, None).json()["closed_on"] is None
    assert block(dds_of(boss, "2026-11"))["complete"] is False
    assert business.receipts(db, TODAY)["statement_complete"] is False


def test_month_of_closing_still_needs_statements_up_to_that_day(boss):
    old, _ = two_accounts(boss)
    assert close(boss, old, "2026-10-25").status_code == 200
    r = dds_of(boss, "2026-10")
    a = acc_view(r, old)
    assert block(r)["complete"] is False and a["coverage"]["gaps"] == [["2026-10-21", "2026-10-25"]]
    assert a["closing"]["amount_minor"] == 0  # счет закрыт: денег на нем нет, хотя выписки кончились раньше
    nov = dds_of(boss, "2026-11")
    assert (block(nov)["complete"], block(nov)["closing_minor"]) == (True, 700)
    latest = next(x for x in boss.get(F).json()["balances"] if x["id"] == old)["latest"]
    assert latest["end_of"] == "2026-10-20"


def test_closed_account_does_not_vouch_for_another_one(boss, db):
    old = account(boss, name="Старый", opening_date="2026-10-01", opening=0)
    load(boss, old, [], ("2026-10-01", "2026-10-20"))
    close(boss, old, "2026-10-20")
    only = block(dds_of(boss, "2026-11"))  # других счетов нет: движения не было, и это известно
    assert (only["in_minor"], only["complete"], only["no_data"]) == (0, True, False)
    assert business.receipts(db, TODAY)["statement_minor"] == 0
    fresh = account(boss, name="Новый", opening_date="2026-10-01", opening=0)
    b = block(dds_of(boss, "2026-11"))
    assert (b["in_minor"], b["complete"], b["no_data"]) == (None, False, True)
    assert business.receipts(db, TODAY)["statement_minor"] is None
    db.add(FinTransaction(account_id=fresh, direction="in", amount_minor=700, currency="RUB", dedup_key="hand",
                          occurred_on=TODAY.replace(day=1), status="new"))
    db.commit()  # приход без выписки: число есть, но неполное
    assert business.receipts(db, TODAY)["unassigned_minor"] == 700
    assert acc_view(dds_of(boss, "2027-02"), old)["coverage"]["state"] == "future"


def test_first_day_of_the_month_as_the_last_day_of_the_account(boss):
    acct = account(boss, opening_date="2026-11-01", opening=0)
    close(boss, acct, "2026-12-01")
    a = acc_view(dds_of(boss, "2026-12"), acct)
    assert a["coverage"]["state"] == "none"  # сам день закрытия еще ждет выписку
    assert (a["opening"]["amount_minor"], a["closing"]["amount_minor"]) == (None, 0)


def test_statement_without_operations_is_still_a_statement(boss):
    acct = account(boss, opening_date="2026-11-01", opening=0)
    load(boss, acct, [], ("2026-11-01", "2026-11-30"))
    assert acc_view(dds_of(boss, "2026-11"), acct)["last_statement"] == "2026-11-30"


def test_leftover_on_a_closed_account_is_shown(boss):
    acct = account(boss, opening_date="2026-12-01", opening=500)
    load(boss, acct, [row("2026-12-02", "in", "10", "A1")], ("2026-12-01", "2026-12-10"))
    close(boss, acct, "2026-12-10")
    shown = boss.get(F).json()["balances"][0]
    assert shown["latest"] == {"amount_minor": 1500, "reason": None, "end_of": "2026-12-10"}
    assert shown["leftover_minor"] == 1500


def test_closing_day_must_fit_the_operations(boss, db):
    acct = account(boss, opening_date="2026-12-01", opening=0)
    load(boss, acct, [row("2026-12-05", "in", "10", "A1")], ("2026-12-01", "2026-12-10"))
    for day, status, code in (("2026-12-15", 400, "bad_closed_date"), ("2026-11-30", 400, "bad_closed_date"),
                              ("вчера", 400, "bad_closed_date"), ("2026-12-04", 409, "operations_after_closing")):
        r = close(boss, acct, day)
        assert (r.status_code, r.json()) == (status, {"error": code}), day
    other = account(boss, name="Другой", opening_date="2026-12-01", opening=0)
    load(boss, other, [row("2026-12-08", "in", "10", "B1")], ("2026-12-01", "2026-12-10"), name="other.csv")
    tx = next(t for t in db.scalars(select(FinTransaction)) if str(t.account_id) == acct)
    db.add(FinTransaction(account_id=tx.account_id, direction="in", amount_minor=5, currency="RUB", dedup_key="x",
                          occurred_on=date(2026, 12, 9), status="new", is_manual=True, deleted_at=datetime.now(UTC)))
    db.commit()  # операция другого счета и отмененная не мешают
    assert close(boss, acct, "2026-12-05").status_code == 200
    r = boss.post(f"{F}/accounts/{acct}", json={"opening_date": "2026-12-06"}, headers=H)
    assert r.json() == {"error": "bad_closed_date"}
    r = boss.post(f"{F}/accounts/{acct}", json={"opening_date": "2026-12-06", "closed_on": "2026-12-06"}, headers=H)
    assert r.status_code == 200


def test_statement_with_operations_after_closing_is_not_confirmed(boss):
    acct = account(boss, opening_date="2026-12-01", opening=0)
    close(boss, acct, "2026-12-05")
    live = account(boss, name="Открытый", opening_date="2026-12-01", opening=0)

    def upload(day, ref, to=acct):
        r = boss.post(f"{F}/imports?account_id={to}", content=(HEAD + row(day, "in", "1", ref)).encode(),
                      headers={"Content-Type": "text/csv", **H})
        return boss.post(f"{F}/imports/{r.json()['id']}/confirm", headers=H)

    late = upload("2026-12-06", "A1")
    assert (late.status_code, late.json()) == (409, {"error": "account_closed"}) and ops(boss)["total"] == 0
    assert upload("2026-12-05", "A2").status_code == 200
    assert upload("2026-12-06", "A3", live).status_code == 200  # закрыт другой счет


def test_statement_without_accepted_rows_is_no_data(boss, db):
    acct = account(boss, opening_date="2026-11-01", opening=5000)
    load(boss, acct, [row("2026-11-02", "in", "-5", "B1"), row("2026-11-03", "in", "x", "B2")],
         ("2026-11-01", "2026-11-30"))
    r = dds_of(boss, "2026-11")
    b, a = block(r), acc_view(r, acct)
    assert b["no_data"] is True and (b["in_minor"], b["out_minor"], b["net_minor"]) == (None, None, None)
    assert all(s["in_minor"] is None for s in b["sections"]) and b["closing_minor"] is None
    assert (a["coverage"]["state"], a["in_minor"], a["last_statement"]) == ("none", None, None)
    assert a["sources"][0]["rows_error"] == 2  # откуда отказ, видно
    latest = boss.get(F).json()["balances"][0]["latest"]
    assert latest == {"amount_minor": None, "reason": "no_statement", "end_of": None}
    load(boss, acct, [row("2026-11-02", "in", "5", "C1"), row("2026-11-03", "in", "x", "C2")],
         ("2026-11-01", "2026-11-10"), name="part.csv")
    b = block(dds_of(boss, "2026-11"))
    assert (b["no_data"], b["complete"], b["in_minor"]) == (False, False, 500)
    assert acc_view(dds_of(boss, "2026-11"), acct)["coverage"]["gaps"] == [["2026-11-11", "2026-11-30"]]


def test_repeated_rows_are_accepted_rows(boss):
    acct = account(boss, opening_date="2026-11-01", opening=0)
    load(boss, acct, [row("2026-11-02", "in", "5", "C1")], ("2026-11-01", "2026-11-10"))
    load(boss, acct, [row("2026-11-02", "in", "5", "C1"), row("2026-11-12", "in", "x", "C2")],
         ("2026-11-01", "2026-11-30"), name="again.csv")
    c = acc_view(dds_of(boss, "2026-11"), acct)["coverage"]
    assert c["gaps"] == [] and c["error_ranges"] == [["2026-11-11", "2026-11-30"]]
