"""Схема finance (Issue #67): таблицы в отдельной схеме, ограничения данных, доступ только у раздела «finance»."""
import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from echo_api import yandex_oauth as y
from echo_api.finance.models import FINANCE_TABLES, FinAccount, FinImport, FinTransaction
from echo_api.main import app

H = {"Origin": ORIGIN}


@pytest.fixture(autouse=True)
def clean(db):
    yield
    db.rollback()
    db.execute(text("TRUNCATE finance.fin_balance_check, finance.fin_counterparty_rule, finance.fin_transaction, "
                    "finance.fin_import, finance.fin_category, finance.fin_account CASCADE"))
    db.commit()


def account(db, **kw):
    a = FinAccount(name=kw.pop("name", "Расчетный счет"), kind="bank", **kw)
    db.add(a)
    db.commit()
    return a


def test_tables_live_only_in_finance_schema(db):
    every = db.execute(text("SELECT table_schema, table_name FROM information_schema.tables")).all()
    rows = [r for r in every if r[1].startswith("fin_")]
    assert {r[0] for r in rows} == {"finance"}  # в public ни одной таблицы fin_*
    assert {r[1] for r in rows} == set(FINANCE_TABLES)


def test_money_and_dedup_constraints(db):
    a = account(db)
    base = dict(account_id=a.id, occurred_on="2026-12-01", direction="in", dedup_key="k1")
    for bad in ({"amount_minor": 0}, {"amount_minor": -5}, {"amount_minor": 100, "direction": "no"}):
        db.add(FinTransaction(**{**base, "amount_minor": 100, **bad}))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
    db.add(FinTransaction(**base, amount_minor=100))
    db.commit()
    db.add(FinTransaction(**base, amount_minor=100))  # тот же счет и ключ: повторная строка выписки
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    db.add(FinTransaction(**{**base, "dedup_key": "k2"}, amount_minor=100))  # другой ключ можно
    db.commit()


def test_same_file_cannot_be_imported_twice(db):
    a = account(db)
    for n in range(2):
        db.add(FinImport(account_id=a.id, filename=f"f{n}.csv", sha256="a" * 64))
        if n == 0:
            db.commit()
    with pytest.raises(IntegrityError):
        db.commit()


def admin_and_client(web, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    return web, petr


def test_finance_route_roles(web, db, gw, monkeypatch):
    admin, petr = admin_and_client(web, gw, monkeypatch)
    assert TestClient(app).get("/api/admin/finance").status_code == 401
    r = petr.get("/api/admin/finance")  # клиент не получает ни байта данных компании
    assert (r.status_code, r.json()) == (403, {"error": "admin_only"})
    account(db, name="СекретныйСчет", opening_balance_minor=12345)
    assert "СекретныйСчет" not in petr.get("/api/admin/finance").text
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    olga = TestClient(app, follow_redirects=False)
    sign_in(olga, "code-2")
    admin.post("/api/admin/admins", json={"login": "olga"}, headers=H)  # «finance» по умолчанию закрыт
    r = olga.get("/api/admin/finance")
    assert (r.status_code, r.json()) == (403, {"error": "section_closed"})
    assert "СекретныйСчет" not in r.text


def test_overview_has_no_invented_numbers(db, web, gw, monkeypatch):
    admin, _ = admin_and_client(web, gw, monkeypatch)
    assert admin.get("/api/admin/finance").json() == {"accounts": []}  # нет счетов: пусто, не ноль
    account(db, name="Касса", opening_balance_minor=500)  # даты начального остатка нет: остаток не показываем
    item = admin.get("/api/admin/finance").json()["accounts"][0]
    assert item["name"] == "Касса" and item["opening_date"] is None and item["opening_balance_minor"] is None
    assert db.scalar(select(FinAccount.opening_balance_minor)) == 500
