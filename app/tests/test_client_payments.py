"""Статусы клиентов и ручные оплаты за период (Issue #93, docs/ADMIN.md, раздел 4а)."""
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in, stable_text
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from echo_api import yandex_oauth as y
from echo_api.finance import payments as pay
from echo_api.finance.models import ClientPayment, FinAccount, FinTransaction
from echo_api.main import app
from echo_api.models import AppUser, Client, PlatformAuditLog

H = {"Origin": ORIGIN}
TODAY = date(2026, 12, 11)


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(pay, "today", lambda: TODAY)


@pytest.fixture(autouse=True)
def clean(db):
    yield
    db.rollback()
    db.execute(text("TRUNCATE finance.client_payment, finance.fin_transaction, finance.fin_import, "
                    "finance.fin_account CASCADE"))
    db.commit()


@pytest.fixture
def boss(web, monkeypatch):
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


def payment(**over):
    body = {"amount_minor": 900000, "paid_on": "2026-12-01", "period_from": "2026-12-01", "period_to": "2027-02-28"}
    return {**body, **over}


def add(boss, client_id, **over):
    return boss.post(f"/api/admin/finance/clients/{client_id}/payments", json=payment(**over), headers=H)


def tx(db, client_id, amount=900000, direction="in", currency="RUB", deleted=False):
    acc = db.scalar(select(FinAccount)) or FinAccount(name="Счет", kind="bank")
    db.add(acc)
    db.flush()
    t = FinTransaction(account_id=acc.id, occurred_on=date(2026, 12, 2), direction=direction, amount_minor=amount,
                       currency=currency, client_id=client_id, dedup_key=uuid.uuid4().hex,
                       deleted_at=pay.datetime.now(pay.MSK) if deleted else None)
    db.add(t)
    db.commit()
    return str(t.id)


def stale(db, minutes=11):
    db.execute(text("UPDATE user_session SET created_at = now() - make_interval(mins => :m)"), {"m": minutes})
    db.commit()


# --- доступ ---

def test_only_finance_section_and_no_bytes_to_client(boss, petr, db, gw):
    target = cid(petr)
    assert add(boss, target).status_code == 200
    anon = TestClient(app)
    assert anon.get("/api/admin/finance/clients").status_code == 401
    for path in ("/api/admin/finance/clients", f"/api/admin/finance/clients/{target}",
                 "/api/admin/finance/reconciliation"):
        r = petr.get(path)
        assert (r.status_code, r.json()) == (403, {"error": "admin_only"}), path
        assert "900000" not in stable_text(r.text)
    r = petr.post(f"/api/admin/finance/clients/{target}/payments", json=payment(), headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "admin_only"})
    assert "900000" not in stable_text(petr.get("/api/me").text)  # клиент свою оплату в кабинете не видит
    olga = person(gw, "3003", "olga", "code-2")
    boss.post("/api/admin/admins", json={"login": "olga"}, headers=H)  # «Клиенты» открыт, «finance» нет
    sign_in(olga)  # выдача роли закрыла прежний сеанс
    for path in ("/api/admin/finance/clients", "/api/admin/finance/reconciliation"):
        r = olga.get(path)
        assert (r.status_code, r.json()) == (403, {"error": "section_closed"}), path
    r = olga.post(f"/api/admin/finance/clients/{target}/status", json={"status": "active"}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "section_closed"})
    assert "status" not in olga.get("/api/admin/clients").json()["items"][0]  # статус и оплаты только в finance
    oid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "olga"))
    boss.put(f"/api/admin/admins/{oid}/sections", json={"sections": ["finance"]}, headers=H)
    assert olga.get("/api/admin/finance/clients").status_code == 200


# --- статус ---

def test_status_unset_by_default_then_changed_with_audit(boss, petr, db):
    target = cid(petr)
    data = boss.get("/api/admin/finance/clients").json()
    # пустой проект сотрудника не клиент
    assert data["total"] == 1 and data["status_unset"] == 1 and data["active"] == 0
    assert {i["status"] for i in data["items"]} == {None}  # не задан: не «активен» и не «пробный»
    r = boss.post(f"/api/admin/finance/clients/{target}/status", json={"status": "active"}, headers=H)
    assert r.status_code == 200 and r.json()["status"] == "active"
    r = boss.post(f"/api/admin/finance/clients/{target}/status", json={"status": "active"}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "status_unchanged"})
    for bad in ({"status": "paid"}, {"status": ""}):
        assert boss.post(f"/api/admin/finance/clients/{target}/status", json=bad, headers=H).json() == {
            "error": "invalid_status"}
    assert boss.post(f"/api/admin/finance/clients/{target}/status", json={"status": 1}, headers=H).status_code == 422
    r = boss.post(f"/api/admin/finance/clients/{uuid.uuid4()}/status", json={"status": "trial"}, headers=H)
    assert r.status_code == 404
    boss.post(f"/api/admin/finance/clients/{target}/status", json={"status": "suspended"}, headers=H)
    data = boss.get("/api/admin/finance/clients").json()
    assert data["active"] == 0 and data["status_unset"] == 0
    logs = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "client.status")
                      .order_by(PlatformAuditLog.id)).all()
    assert [(x.object_id, x.detail) for x in logs] == [
        (target, {"before": None, "after": "active"}), (target, {"before": "active", "after": "suspended"})]


def test_empty_staff_project_is_hidden_until_money_is_recorded(boss, petr, db):
    """Issue #1778, п. 7. Проект сотрудника с внесенной (даже аннулированной) оплатой остается: деньги не пропадают."""
    mine = cid(boss)
    shown = lambda: {i["id"] for i in boss.get("/api/admin/finance/clients").json()["items"]}  # noqa: E731
    assert shown() == {cid(petr)}
    pid = add(boss, mine).json()["id"]
    assert shown() == {mine, cid(petr)}
    db.get(ClientPayment, uuid.UUID(pid)).voided_at = db.scalar(select(func.now()))
    db.get(ClientPayment, uuid.UUID(pid)).void_reason = "ошибка"
    db.commit()
    data = boss.get("/api/admin/finance/clients").json()
    assert data["total"] == len(data["items"]) == 2


# --- ввод оплаты ---

def test_three_months_is_one_row_and_monthly_split_is_exact(boss, petr, db):
    target = cid(petr)
    r = add(boss, target, amount_minor=1000001, period_from="2026-12-15", period_to="2027-03-14")
    assert r.status_code == 200, r.text
    body = r.json()
    assert db.scalar(select(func.count()).select_from(ClientPayment)) == 1  # одна запись, не три
    months = body["monthly"]
    assert [(m["from"], m["to"]) for m in months] == [
        ("2026-12-15", "2027-01-14"), ("2027-01-15", "2027-02-14"), ("2027-02-15", "2027-03-14")]
    assert [m["amount_minor"] for m in months] == [333333, 333333, 333335]  # остаток копеек в последний месяц
    assert sum(m["amount_minor"] for m in months) == 1000001


def test_monthly_split_edge_dates():
    assert [m["from"] for m in pay.monthly(date(2027, 1, 31), date(2027, 4, 29), 300)] == [
        "2027-01-31", "2027-02-28", "2027-03-31"]
    one = pay.monthly(date(2027, 1, 1), date(2027, 1, 10), 7)
    assert one == [{"from": "2027-01-01", "to": "2027-01-10", "amount_minor": 7}]
    year = pay.monthly(date(2027, 1, 1), date(2027, 12, 31), 100)
    assert len(year) == 12 and sum(m["amount_minor"] for m in year) == 100 and year[-1]["amount_minor"] == 12


@pytest.mark.parametrize("over,code", [
    ({"amount_minor": 10.5}, 422), ({"amount_minor": "100"}, 422), ({"amount_minor": True}, 422),
    ({"amount_minor": 0}, 400), ({"amount_minor": -5}, 400), ({"amount_minor": 10**12 + 1}, 400),
    ({"currency": "rub"}, 400), ({"currency": "RUBL"}, 400),
    ({"period_from": "2027-03-01", "period_to": "2027-02-28"}, 400),
    ({"period_to": "2030-12-31"}, 400), ({"period_from": "01.12.2026"}, 400), ({"period_from": "2026-02-30"}, 400),
    ({"paid_on": "2026-12-20"}, 400), ({"paid_on": "2019-12-31"}, 400), ({"paid_on": 20261201}, 422),
    ({"product_label": "a\x00b"}, 400), ({"note": "a\x1bb"}, 400), ({"amount": 100}, 422),
    ({"note": "abc\u202edef"}, 400), ({"product_label": "a\x9fb"}, 400), ({"product_label": "a\u200bb"}, 400),
])
def test_invalid_payment_is_rejected_not_rounded(boss, petr, db, over, code):
    r = add(boss, cid(petr), **over)
    assert r.status_code == code, r.text
    assert db.scalar(select(func.count()).select_from(ClientPayment)) == 0


def test_overlap_needs_confirmation_adjacent_does_not(boss, petr, db):
    target = cid(petr)
    first = add(boss, target).json()
    assert first["overlap"] is False
    r = add(boss, target, period_from="2027-03-01", period_to="2027-03-31")  # продолжение без разрыва
    assert r.status_code == 200 and r.json()["overlap"] is False
    r = add(boss, target, period_from="2027-02-01", period_to="2027-04-30")
    assert r.status_code == 409 and r.json()["error"] == "period_overlap"
    assert [o["id"] for o in r.json()["overlaps"]] == [first["id"], r.json()["overlaps"][1]["id"]]
    r = add(boss, target, period_from="2027-02-01", period_to="2027-04-30", allow_overlap=True)
    assert r.status_code == 200 and r.json()["overlap"] is True
    assert db.scalar(select(func.count()).select_from(ClientPayment)) == 3
    detail = db.scalars(
        select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "payment.create").order_by(PlatformAuditLog.id)
    ).all()
    assert [d["overlap"] for d in detail] == [False, False, True]
    assert all("amount_minor" not in d and "900000" not in stable_text(d) for d in detail)  # без сумм в журнале


def test_payment_does_not_touch_cash_flow(boss, petr, db):
    """ДДС считается только по операциям: ввод оплаты не создает операций и не меняет обзор счетов."""
    before = boss.get("/api/admin/finance").json()
    add(boss, cid(petr))
    assert db.scalar(select(func.count()).select_from(FinTransaction)) == 0
    assert boss.get("/api/admin/finance").json() == before


# --- состояние оплаты ---

def state(boss, client_id):
    return next(i for i in boss.get("/api/admin/finance/clients").json()["items"] if i["id"] == client_id)["payment"]


def test_no_payments_is_no_data_not_zero(boss, petr):
    s = state(boss, cid(petr))
    assert s == {"state": "no_data", "period_from": None, "period_to": None, "days_left": None, "days_overdue": None,
                 "next_from": None, "next_to": None, "last": None}
    data = boss.get("/api/admin/finance/clients").json()
    assert data["no_data"] == 1 and data["paid_now"] == 0 and data["expired"] == 0


def test_states_paid_expiring_expired_upcoming(boss, petr, db):
    target = cid(petr)
    add(boss, target, period_from="2026-12-01", period_to="2026-12-25")
    assert state(boss, target)["state"] == "expiring" and state(boss, target)["days_left"] == 14
    add(boss, target, period_from="2026-12-26", period_to="2027-01-31", amount_minor=500)  # смежный: продлевает
    s = state(boss, target)
    assert (s["state"], s["period_from"], s["period_to"], s["days_left"]) == ("paid", "2026-12-01", "2027-01-31", 51)
    assert s["last"] == {"amount_minor": 500, "currency": "RUB", "paid_on": "2026-12-01"}
    data = boss.get("/api/admin/finance/clients").json()
    assert data["paid_now"] == 1 and data["expiring"] == 0


def test_expired_and_upcoming(boss, petr, gw):
    a = cid(petr)
    add(boss, a, paid_on="2026-10-01", period_from="2026-10-01", period_to="2026-11-30")
    s = state(boss, a)
    assert (s["state"], s["days_overdue"], s["period_to"]) == ("expired", 11, "2026-11-30")
    b = cid(person(gw, "6006", "anna", "code-5"))
    add(boss, b, period_from="2027-01-01", period_to="2027-01-31")
    assert state(boss, b)["state"] == "upcoming"
    data = boss.get("/api/admin/finance/clients").json()
    assert (data["expired"], data["upcoming"], data["no_data"]) == (1, 1, 0)


def test_voided_payment_is_not_a_period(boss, petr, db):
    target = cid(petr)
    p = add(boss, target).json()
    assert state(boss, target)["state"] == "paid"
    url = f"/api/admin/finance/payments/{p['id']}/void"
    assert boss.post(url, json={"reason": "  "}, headers=H).json() == {"error": "reason_required"}
    r = boss.post(url, json={"reason": "ошибка в сумме"}, headers=H)
    assert r.status_code == 200 and r.json()["voided_at"] and r.json()["void_reason"] == "ошибка в сумме"
    assert boss.post(url, json={"reason": "еще раз"}, headers=H).json() == {"error": "already_voided"}
    s = state(boss, target)
    assert s["state"] == "no_data" and s["last"] is None
    card = boss.get(f"/api/admin/finance/clients/{target}").json()
    assert len(card["payments"]) == 1 and card["payments"][0]["voided_at"]  # история сохраняется, удаления нет
    assert db.scalar(select(func.count()).select_from(ClientPayment)) == 1
    log = db.scalar(select(PlatformAuditLog).where(PlatformAuditLog.action == "payment.void"))
    assert log.detail == {"client_id": target} and "ошибка" not in str(log.detail)
    r = add(boss, target)  # аннулированная не мешает внести заново
    assert r.status_code == 200 and r.json()["overlap"] is False


# --- связь с выпиской и сверка ---

def test_link_rules(boss, petr, db, gw):
    a = cid(petr)
    b = cid(person(gw, "6006", "anna", "code-5"))
    p = add(boss, a).json()
    link = f"/api/admin/finance/payments/{p['id']}/link"
    assert boss.post(link, json={"transaction_id": tx(db, b)}, headers=H).json() == {"error": "client_mismatch"}
    assert boss.post(link, json={"transaction_id": tx(db, a, direction="out")}, headers=H).json() == {
        "error": "transaction_not_income"}
    assert boss.post(link, json={"transaction_id": tx(db, a, deleted=True)}, headers=H).json() == {
        "error": "transaction_deleted"}
    assert boss.post(link, json={"transaction_id": str(uuid.uuid4())}, headers=H).json() == {
        "error": "transaction_not_found"}
    good = tx(db, a)
    r = boss.post(link, json={"transaction_id": good}, headers=H)
    assert r.status_code == 200 and r.json()["link"] == "ok"
    assert boss.post(link, json={"transaction_id": tx(db, a)}, headers=H).json() == {"error": "already_linked"}
    other = add(boss, a, period_from="2027-03-01", period_to="2027-03-31").json()
    r = boss.post(f"/api/admin/finance/payments/{other['id']}/link", json={"transaction_id": good}, headers=H)
    assert r.json() == {"error": "transaction_taken"}  # одна операция подтверждает одну оплату
    r = add(boss, a, period_from="2027-04-01", period_to="2027-04-30", fin_transaction_id=good)
    assert r.json() == {"error": "transaction_taken"}
    boss.post(f"/api/admin/finance/payments/{p['id']}/void", json={"reason": "не тот период"}, headers=H)
    r = boss.post(f"/api/admin/finance/payments/{other['id']}/link", json={"transaction_id": good}, headers=H)
    assert r.status_code == 200  # после аннулирования операция свободна


def test_one_transaction_one_live_payment_in_database(boss, petr, db):
    a = uuid.UUID(cid(petr))
    t = uuid.UUID(tx(db, str(a)))
    row = dict(client_id=a, amount_minor=1, paid_on=TODAY, period_from=TODAY, period_to=TODAY, fin_transaction_id=t)
    db.add(ClientPayment(**row, voided_at=pay.datetime.now(pay.MSK), void_reason="x"))
    db.add(ClientPayment(**row))
    db.commit()
    db.add(ClientPayment(**row))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    with pytest.raises(ValueError):
        ClientPayment(**{**row, "amount_minor": 10.5})


def test_reconciliation_queues(boss, petr, db):
    a = cid(petr)
    waiting = add(boss, a).json()
    lone = tx(db, a, amount=777)
    mism = add(boss, a, period_from="2027-03-01", period_to="2027-03-31", amount_minor=1000).json()
    t = tx(db, a, amount=999)
    r = boss.post(f"/api/admin/finance/payments/{mism['id']}/link", json={"transaction_id": t}, headers=H)
    assert r.json()["link"] == "mismatch"  # связь создана, но с пометкой
    rec = boss.get("/api/admin/finance/reconciliation").json()
    assert [i["id"] for i in rec["waiting"]["items"]] == [waiting["id"]]
    assert [i["id"] for i in rec["no_period"]["items"]] == [lone]
    assert [i["id"] for i in rec["mismatch"]["items"]] == [mism["id"]]
    r = add(boss, a, period_from="2027-04-01", period_to="2027-04-30", amount_minor=777, fin_transaction_id=lone)
    assert r.status_code == 200 and r.json()["link"] == "ok"  # «создать запись оплаты» из операции
    rec = boss.get("/api/admin/finance/reconciliation").json()
    assert rec["no_period"]["total"] == 0
    db.execute(text("UPDATE finance.fin_transaction SET deleted_at = now() WHERE id = :t"), {"t": t})
    db.commit()
    rec = boss.get("/api/admin/finance/reconciliation").json()  # отмена импорта: оплата снова ждет выписку
    assert {i["id"] for i in rec["waiting"]["items"]} == {waiting["id"], mism["id"]} and rec["mismatch"]["total"] == 0
    relink = tx(db, a, amount=1000)
    r = boss.post(f"/api/admin/finance/payments/{mism['id']}/link", json={"transaction_id": relink}, headers=H)
    assert r.status_code == 200 and r.json()["link"] == "ok"


def test_card_lists_candidates_and_history(boss, petr, db):
    a = cid(petr)
    p = add(boss, a, product_label="  SEO   базовый ", note="за три месяца").json()
    assert p["product_label"] == "SEO базовый"
    free = tx(db, a)
    card = boss.get(f"/api/admin/finance/clients/{a}").json()
    assert [c["id"] for c in card["candidates"]] == [free]
    assert card["payment"]["state"] == "paid" and card["status"] is None
    assert card["payments"][0]["link"] == "none" and card["payments"][0]["note"] == "за три месяца"
    assert boss.get(f"/api/admin/finance/clients/{uuid.uuid4()}").status_code == 404
    assert boss.get("/api/admin/finance/clients/not-a-uuid").status_code == 404


def test_gap_today_between_past_and_future_is_expired_not_upcoming(boss, petr):
    """Оплачен ноябрь и февраль, сегодня 11 декабря: сейчас не оплачен, это просрочка, будущая оплата отдельно."""
    a = cid(petr)
    add(boss, a, paid_on="2026-11-01", period_from="2026-11-01", period_to="2026-11-30")
    add(boss, a, period_from="2027-02-01", period_to="2027-02-28")
    s = state(boss, a)
    assert (s["state"], s["period_to"], s["days_overdue"]) == ("expired", "2026-11-30", 11)
    assert (s["next_from"], s["next_to"]) == ("2027-02-01", "2027-02-28")
    data = boss.get("/api/admin/finance/clients").json()
    assert data["expired"] == 1 and data["upcoming"] == 0 and data["paid_now"] == 0
    assert pay.state_of([(date(2027, 2, 1), date(2027, 2, 28))], TODAY)["state"] == "upcoming"  # прошлых нет


def test_note_keeps_newlines_and_tabs(boss, petr):
    r = add(boss, cid(petr), note="строка 1\nстрока\t2")
    assert r.status_code == 200 and r.json()["note"] == "строка 1\nстрока\t2"


def test_void_reason_rejects_bidi(boss, petr):
    p = add(boss, cid(petr)).json()
    r = boss.post(f"/api/admin/finance/payments/{p['id']}/void", json={"reason": "ошибка\u202e"}, headers=H)
    assert r.json() == {"error": "invalid_reason"}


def test_leaving_closed_is_super_admin_only(boss, petr, db, gw):
    """Снятие closed снимает полную остановку клиента (service_hold, #627, 4.2): админу с разделом finance нельзя."""
    target = cid(petr)
    r = boss.post(f"/api/admin/finance/clients/{target}/status", json={"status": "closed"}, headers=H)
    assert r.status_code == 200
    olga = person(gw, "3003", "olga", "code-2")
    boss.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    sign_in(olga)  # выдача роли закрыла прежний сеанс
    oid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "olga"))
    boss.put(f"/api/admin/admins/{oid}/sections", json={"sections": ["finance"]}, headers=H)
    r = olga.post(f"/api/admin/finance/clients/{target}/status", json={"status": "active"}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "super_admin_only"})
    assert db.scalar(select(Client.status).where(Client.id == target)) == "closed"
    # в closed админ перевести может (это усиливает остановку), из closed только владелец
    other = cid(boss)
    r = olga.post(f"/api/admin/finance/clients/{other}/status", json={"status": "closed"}, headers=H)
    assert r.status_code == 200
    r = boss.post(f"/api/admin/finance/clients/{target}/status", json={"status": "active"}, headers=H)
    assert r.status_code == 200 and r.json()["status"] == "active"


def test_two_payments_of_one_client_go_in_turn(boss, db):
    """Одну оплату вводят в двух вкладках сразу: вторая ждет первую и видит ее период."""
    from test_person_locks import meet  # здесь: тот модуль сам берет отсюда payment
    client = cid(boss)
    first, second = meet(db, lambda: add(boss, client), r"^INSERT INTO finance.client_payment",
                         lambda: add(boss, client))
    assert (first.status_code, second.status_code) == (200, 409), second.text
    assert second.json()["error"] == "period_overlap"
