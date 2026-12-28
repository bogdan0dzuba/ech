"""Схема finance (Issue #67): таблицы в отдельной схеме, ограничения данных, доступ только у раздела «finance»."""
import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text
from sqlalchemy.exc import DataError, IntegrityError

from echo_api import yandex_oauth as y
from echo_api.finance.models import FINANCE_TABLES, FinAccount, FinBalanceCheck, FinImport, FinTransaction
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
    inside = {r[1] for r in every if r[0] == "finance"}
    assert inside == set(FINANCE_TABLES)  # client_payment (Issue #93) тоже в схеме finance
    assert not [r for r in every if r[1] == "client_payment" and r[0] != "finance"]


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
    sign_in(olga)  # выдача роли закрыла прежний сеанс
    r = olga.get("/api/admin/finance")
    assert (r.status_code, r.json()) == (403, {"error": "section_closed"})
    assert "СекретныйСчет" not in r.text


def test_overview_has_no_invented_numbers(db, web, gw, monkeypatch):
    admin, _ = admin_and_client(web, gw, monkeypatch)
    empty = admin.get("/api/admin/finance").json()  # нет счетов: пусто, не ноль
    assert (empty["accounts"], empty["balances"], empty["month"]["currencies"]) == ([], [], [])
    account(db, name="Касса", opening_balance_minor=500)  # даты начального остатка нет: остаток не показываем
    item = admin.get("/api/admin/finance").json()["accounts"][0]
    assert item["name"] == "Касса" and item["opening_date"] is None and item["opening_balance_minor"] is None
    assert admin.get("/api/admin/finance").json()["balances"][0]["closing"]["amount_minor"] is None
    assert db.scalar(select(FinAccount.opening_balance_minor)) == 500


def test_fractional_money_is_rejected_not_rounded(db):
    a = account(db)
    base = dict(account_id=a.id, occurred_on="2026-12-01", direction="in", dedup_key="k")
    for bad in (10.5, 10.4, "10.5", True, "10"):
        with pytest.raises(ValueError):
            FinTransaction(**base, amount_minor=bad)
    with pytest.raises(ValueError):
        FinAccount(name="x", kind="bank", opening_balance_minor=1.5)
    with pytest.raises(ValueError):
        FinBalanceCheck(account_id=a.id, as_of="2026-12-01", statement_balance_minor=100, computed_minor=90.5,
                        diff_minor=10)
    db.add(FinTransaction(**base, amount_minor=1050))  # целые копейки принимаются
    db.commit()


@pytest.mark.parametrize("bad", ["rub", "", "12", "R B", "RUBL", "рубль"])
def test_currency_must_be_three_capital_letters(db, bad):
    db.add(FinAccount(name="x", kind="bank", currency=bad))
    with pytest.raises((IntegrityError, DataError)):
        db.commit()
    db.rollback()
    a = account(db)
    db.add(FinTransaction(account_id=a.id, occurred_on="2026-12-01", direction="in", amount_minor=1,
                          currency=bad, dedup_key="c"))
    with pytest.raises((IntegrityError, DataError)):
        db.commit()
    db.rollback()
    ok = FinTransaction(account_id=a.id, occurred_on="2026-12-01", direction="in", amount_minor=1,
                        currency="USD", dedup_key="c2")  # валюта операции может отличаться от валюты счета
    db.add(ok)
    db.commit()


def test_balance_check_diff_must_match(db):
    a = account(db)
    db.add(FinBalanceCheck(account_id=a.id, as_of="2026-12-01", statement_balance_minor=100, computed_minor=90,
                           diff_minor=999))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    db.add(FinBalanceCheck(account_id=a.id, as_of="2026-12-01", statement_balance_minor=100, computed_minor=90,
                           diff_minor=10))
    db.commit()


def test_only_finance_package_touches_finance_tables():
    """Страховка соглашения «доступ только через finance_db»: прочие модули не импортируют finance и не знают fin_*."""
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "echo_api"
    allowed = {"finance_routes.py", "main.py"}  # маршрут (через finance_db) и регистрация схемы
    # исключение (docs/ADMIN.md, раздел 3): слияние аккаунтов знает только факт «есть запись в finance» (#93, #370)
    exceptions = {"auth_service.py": {"echo_api.finance.finance_db", "client_has_finance_records"},
                  # Сервис получает только признак покрытия своего периода без платежных реквизитов.
                  "work_access.py": {"echo_api.finance.finance_db"},
                      # проход echo-notify только запускает чтение операций из банка (Issue #1613)
                      "sender.py": {"echo_api.finance"},
                      # токен другой компании: просит скрыть счета прежней, сумм и таблиц не видит (Issue #137)
                      "bank_income.py": {"echo_api.finance"},
                  # исполнение удаления данных клиента (Issue #627): правила таблиц finance, число строк, удаление
                  # правил сопоставления плательщика; только через finance_db, без сумм и содержимого
                  "deletion_rules.py": {"echo_api.finance.finance_db", "DELETION_RULES_FINANCE", "REMAINS_FINANCE"},
                  "client_delete.py": {"echo_api.finance", "finance_db"}}
    import re
    raw_sql = re.compile(r"\bfinance\.(fin_|client_payment|organization|site_cost|lead_credit)")
    for path in root.rglob("*.py"):
        if "finance" in path.relative_to(root).parts[:1] or path.name in allowed or path.parent.name == "finance":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.ImportFrom):
                names = [node.module or ""] + [a.name for a in node.names]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert not raw_sql.search(node.value), (path.name, node.value[:80])
            bad = [n for n in names if ("finance" in n or n.startswith("Fin"))
                   and n not in exceptions.get(path.name, ())]
            assert not bad, (path.name, names)
