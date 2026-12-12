"""Импорт выписок CSV (Issue #68): шаблон, предпросмотр, подтверждение, повторы и пересечения, отмена, права."""
import hashlib

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import func, select, text

from echo_api import yandex_oauth as y
from echo_api.finance import importer
from echo_api.finance.models import FinAccount, FinImport, FinTransaction
from echo_api.main import app
from echo_api.models import PlatformAuditLog

H = {"Origin": ORIGIN}
HEAD = ",".join(importer.TEMPLATE_COLUMNS) + "\n"
ROW1 = "2026-12-01,in,15000.00,RUB,ООО Ромашка,7700000000,Оплата по счету 12,PP-001\n"
ROW2 = "2026-12-02,out,990.50,RUB,Хостинг,7800000000,Оплата хостинга,\n"
ROW3 = "2026-12-03,in,100,RUB,ИП Иванов,,Предоплата,PP-003\n"
URL = "/api/admin/finance/imports"


@pytest.fixture(autouse=True)
def clean(db, tmp_path, monkeypatch):
    monkeypatch.setenv("ECHO_FINANCE_DIR", str(tmp_path / "fin"))
    yield
    db.rollback()
    db.execute(text("TRUNCATE finance.fin_balance_check, finance.fin_counterparty_rule, finance.fin_transaction, "
                    "finance.fin_import, finance.fin_category, finance.fin_account CASCADE"))
    db.commit()


@pytest.fixture
def boss(web, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    return web


@pytest.fixture
def acct(boss):
    r = boss.post("/api/admin/finance/accounts", json={"name": "Расчетный", "kind": "bank"}, headers=H)
    assert r.status_code == 201
    return r.json()["id"]


def up(c, acct, body, name="s.csv"):
    return c.post(f"{URL}?account_id={acct}&filename={name}", content=body.encode() if isinstance(body, str) else body,
                  headers={"Content-Type": "text/csv", **H})


def txs(db):
    db.expire_all()
    return db.scalars(select(FinTransaction).where(FinTransaction.deleted_at.is_(None))).all()


def test_preview_does_not_write_and_confirm_is_one_step(boss, acct, db):
    r = up(boss, acct, HEAD + ROW1 + ROW2 + ROW3)
    assert r.status_code == 201, r.text
    p = r.json()
    assert (p["rows_total"], p["rows_new"], p["rows_duplicate"], p["rows_error"]) == (3, 3, 0, 0)
    assert p["income_minor"] == 1510000 and p["expense_minor"] == 99050  # копейки, не рубли
    assert (p["period_from"], p["period_to"]) == ("2026-12-01", "2026-12-03")
    assert txs(db) == []  # предпросмотр ничего не записал
    done = boss.post(f"{URL}/{p['id']}/confirm", headers=H)
    assert done.status_code == 200 and done.json()["status"] == "confirmed"
    rows = txs(db)
    assert len(rows) == 3 and sorted(t.amount_minor for t in rows) == [10000, 99050, 1500000]
    assert boss.post(f"{URL}/{p['id']}/confirm", headers=H).json() == {"error": "not_parsed"}


def test_same_file_rejected_and_overlapping_period_has_no_duplicates(boss, acct, db):
    first = up(boss, acct, HEAD + ROW1 + ROW2).json()
    boss.post(f"{URL}/{first['id']}/confirm", headers=H)
    dup = up(boss, acct, HEAD + ROW1 + ROW2)
    assert dup.status_code == 409 and dup.json() == {"error": "duplicate_file", "import_id": first["id"]}
    second = up(boss, acct, HEAD + ROW2 + ROW1 + ROW3, name="b.csv").json()  # пересекающийся период
    assert (second["rows_new"], second["rows_duplicate"]) == (1, 2)
    boss.post(f"{URL}/{second['id']}/confirm", headers=H)
    assert len(txs(db)) == 3


def test_identical_rows_inside_file_are_kept_by_order_number(boss, acct, db):
    twin = "2026-12-05,out,10.00,RUB,Кофе,,Кофе,\n"  # две одинаковые покупки в один день
    p = up(boss, acct, HEAD + twin + twin).json()
    assert p["rows_new"] == 2
    boss.post(f"{URL}/{p['id']}/confirm", headers=H)
    assert len(txs(db)) == 2
    again = up(boss, acct, HEAD + twin + twin + twin, name="c.csv").json()
    assert (again["rows_new"], again["rows_duplicate"]) == (1, 2)  # третья такая же покупка новая


def test_bad_rows_are_reported_without_content_and_not_rounded(boss, acct, db):
    bad = ("2026-12-01,in,10.555,RUB,A,,x,\n"  # три знака копеек
           "2026-12-01,in,abc,RUB,A,,x,\n"
           "2026-12-01,in,-5,RUB,A,,x,\n"
           "2026-12-01,sideways,5,RUB,A,,x,\n"
           "2026-12-01,in,5,rub,A,,x,\n"
           "2026-12-01,in,5,RUB,A,123,x,\n"
           "не дата,in,5,RUB,A,,x,\n"
           "2026-12-01,in,5,RUB,A\n"
           "2026-12-01,in,10.50,RUB,Хорошая,,строка,\n")
    p = up(boss, acct, HEAD + bad).json()
    assert (p["rows_total"], p["rows_new"], p["rows_error"]) == (9, 1, 8)
    assert [e["code"] for e in p["errors"]] == ["amount", "amount", "amount", "direction", "currency", "inn", "date",
                                                 "columns"]
    assert "Хорошая" not in str(p["errors"])
    boss.post(f"{URL}/{p['id']}/confirm", headers=H)
    assert [t.amount_minor for t in txs(db)] == [1050]


def test_unknown_format_needs_profile_and_nothing_is_imported(boss, acct, db):
    r = up(boss, acct, "Дата;Сумма;Назначение\n01.12.2026;100;x\n")
    assert (r.status_code, r.json()) == (422, {"error": "needs_profile"})
    assert up(boss, acct, "   \n").json() == {"error": "empty"}
    assert up(boss, acct, b"\xff\xfe\x00bad").json() == {"error": "bad_encoding"}
    assert db.scalar(select(func.count()).select_from(FinImport)) == 0


def test_semicolon_delimiter_and_decimal_comma_are_accepted(boss, acct, db):
    body = HEAD.replace(",", ";") + "2026-12-01;in;1 500,25;RUB;ООО;;Оплата;\n"
    p = up(boss, acct, body).json()
    assert p["rows_new"] == 1 and p["income_minor"] == 150025


def test_reject_frees_keys_so_corrected_file_can_be_loaded(boss, acct, db):
    p = up(boss, acct, HEAD + ROW1).json()
    boss.post(f"{URL}/{p['id']}/confirm", headers=H)
    r = boss.post(f"{URL}/{p['id']}/reject", headers=H)
    assert r.json()["status"] == "rejected" and txs(db) == []
    assert boss.post(f"{URL}/{p['id']}/reject", headers=H).json() == {"error": "already_rejected"}
    again = up(boss, acct, HEAD + ROW1).json()  # тот же файл после отмены можно загрузить заново
    assert again["rows_new"] == 1
    boss.post(f"{URL}/{again['id']}/confirm", headers=H)
    assert len(txs(db)) == 1


def test_account_validation_and_unknown_account(boss, acct):
    bad = [{"name": " ", "kind": "bank"}, {"name": "x", "kind": "vault"},
           {"name": "x", "kind": "bank", "currency": "rub"}, {"name": "x", "kind": "bank", "opening_date": "завтра"}]
    for body in bad:
        assert boss.post("/api/admin/finance/accounts", json=body, headers=H).status_code == 400
    assert boss.post("/api/admin/finance/accounts", json={"name": "x", "kind": "bank", "opening_balance_minor": 1.5},
                     headers=H).status_code == 422  # дробные копейки: ошибка, не округление
    zero = "00000000-0000-0000-0000-000000000000"
    assert up(boss, zero, HEAD + ROW1).status_code == 404
    assert up(boss, "bad", HEAD + ROW1).status_code == 404


def test_stored_file_is_private_and_audit_has_no_content(boss, acct, db, tmp_path):
    p = up(boss, acct, HEAD + ROW1).json()
    imp = db.get(FinImport, p["id"])
    import os
    assert os.stat(imp.stored_path).st_mode & 0o777 == 0o600
    assert imp.sha256 == hashlib.sha256((HEAD + ROW1).encode()).hexdigest()
    boss.post(f"{URL}/{p['id']}/confirm", headers=H)
    log = str(db.execute(select(PlatformAuditLog.action, PlatformAuditLog.detail)
                         .where(PlatformAuditLog.action.like("finance.%"))).all())
    assert "Ромашка" not in log and "7700000000" not in log and "PP-001" not in log
    assert "finance.import_upload" in log and "finance.import_confirm" in log


def test_oversize_and_roles(boss, acct, gw, db, monkeypatch):
    big = HEAD + "x" * (importer.MAX_BYTES + 1)
    assert up(boss, acct, big).status_code == 413
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    assert up(petr, acct, HEAD + ROW1).status_code == 403
    assert petr.get(URL).status_code == 403
    assert petr.get("/api/admin/finance/template").status_code == 403
    assert TestClient(app).get(URL).status_code == 401
    assert "date,direction,amount" in boss.get("/api/admin/finance/template").text
    assert db.scalar(select(func.count()).select_from(FinAccount)) == 1


def test_reject_blocked_when_later_import_skipped_rows_as_duplicates(boss, acct, db):
    a = up(boss, acct, HEAD + ROW1 + ROW2).json()
    boss.post(f"{URL}/{a['id']}/confirm", headers=H)
    b = up(boss, acct, HEAD + ROW2 + ROW1 + ROW3, name="b.csv").json()
    boss.post(f"{URL}/{b['id']}/confirm", headers=H)
    r = boss.post(f"{URL}/{a['id']}/reject", headers=H)
    assert r.status_code == 409 and r.json() == {"error": "later_import_overlaps", "import_id": b["id"]}
    assert len(txs(db)) == 3  # ничего не потеряно


def test_huge_and_exotic_amounts_and_dates_are_row_errors(boss, acct):
    bad = ("2026-12-01,in,1e30,RUB,A,,x,\n2026-12-01,in,100000000000000000000000000.00,RUB,A,,x,\n"
           "2026-12-01,in,1_000,RUB,A,,x,\n20261201,in,5,RUB,A,,x,\n2026-12-01,in,10,RUB,A,,ok,\n")
    r = up(boss, acct, HEAD + bad)
    assert r.status_code == 201
    p = r.json()
    assert (p["rows_new"], p["rows_error"]) == (1, 4)


def test_semicolon_file_with_commas_in_text(boss, acct):
    body = ("date;direction;amount;currency;counterparty_name;counterparty_inn;purpose;bank_ref\n"
            "2026-12-01;in;10,50;RUB;ООО А, Б;;оплата, счет 1, счет 2;\n")
    assert up(boss, acct, body).json()["rows_new"] == 1


def test_account_and_upload_validation_gives_4xx_not_500(boss, acct):
    base = {"name": "Счет", "kind": "bank", "currency": "RUB"}
    for patch, code in ((dict(currency="A1B"), "bad_currency"), (dict(currency="R1B"), "bad_currency"),
                        (dict(opening_balance_minor=2**63), "bad_balance")):
        r = boss.post("/api/admin/finance/accounts", json={**base, **patch}, headers=H)
        assert (r.status_code, r.json()) == (400, {"error": code})
    r = boss.post("/api/admin/finance/accounts", json={**base, "name": "a\x00b"}, headers=H)
    assert r.status_code == 201
    raw = '{"name":"a\\ud800b","kind":"bank","currency":"RUB"}'.encode()  # одиночный суррогат в JSON
    r = boss.post("/api/admin/finance/accounts", content=raw, headers={**H, "content-type": "application/json"})
    assert r.status_code == 201
    r = boss.post(f"{URL}?account_id={acct}&filename=a%00b.csv", content=(HEAD + ROW1).encode(), headers=H)
    assert r.status_code == 201 and "\x00" not in r.json()["filename"]


def test_reject_blocked_by_confirm_order_not_upload_order(boss, acct, db):
    a = up(boss, acct, HEAD + ROW1 + ROW2).json()
    b = up(boss, acct, HEAD + ROW2 + ROW1 + ROW3, name="b.csv").json()  # B загружен позже, но подтвержден раньше
    boss.post(f"{URL}/{b['id']}/confirm", headers=H)
    boss.post(f"{URL}/{a['id']}/confirm", headers=H)  # A: все строки повторы
    assert boss.post(f"{URL}/{b['id']}/reject", headers=H).status_code == 409
    assert len(txs(db)) == 3


def test_currency_and_amount_are_ascii_only_and_no_trailing_newline(boss, acct):
    r = boss.post("/api/admin/finance/accounts", json={"name": "С", "kind": "bank", "currency": "RUB\n"}, headers=H)
    assert r.status_code == 400
    bad = "2026-12-01,in,１２３,RUB,A,,x,\n2026-12-01,in,5,RUB,A,,ok,\n"
    p = up(boss, acct, HEAD + bad).json()
    assert (p["rows_new"], p["rows_error"]) == (1, 1)
