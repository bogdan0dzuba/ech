"""Первая оплата назначает единственный тариф сама."""
from datetime import date

import pytest
from sqlalchemy import select, text
from test_client_payments import TODAY, H, add, boss, cid, clean, fixed_today, person, petr, tx  # noqa: F401

from echo_api import service_package as sp
from echo_api.finance.models import ClientPayment
from echo_api.models import AccessGrant, Client, PlatformAuditLog, ServicePackage, ServicePackageEvent, ServicePlan, now

FULL = {"amount_minor": 300000}  # тариф: 3 месяца по 1000 рублей; период 01.12.2026-28.02.2027 у add


@pytest.fixture(autouse=True)
def plans(db, monkeypatch):
    monkeypatch.setattr(sp, "today", lambda: TODAY)
    db.execute(text("UPDATE service_plan SET active = false"))
    db.add(ServicePlan(title="Старт", articles_per_month=30, term_months=3, price_minor=100000, active=True))
    db.commit()


def packages(db, client_id):
    db.expire_all()
    return list(db.scalars(select(ServicePackage).where(ServicePackage.client_id == client_id)))


def promised(boss, client_id):  # noqa: F811
    return boss.get(f"/api/admin/finance/clients/{client_id}").json()["only_plan"]


def void(boss, payment_id):  # noqa: F811
    r = boss.post(f"/api/admin/finance/payments/{payment_id}/void", json={"reason": "ошибка"}, headers=H)
    assert r.status_code == 200
    return r.json()["tariff"]


def test_full_payment_assigns_the_only_plan(boss, petr, db):  # noqa: F811
    target = cid(petr)
    shown = boss.get(f"/api/admin/finance/clients/{target}").json()["only_plan"]
    assert shown == {"title": "Старт", "term_months": 3, "price_minor": 100000}
    assert add(boss, target, **FULL).json()["tariff"] == {"code": "assigned", "title": "Старт"}
    pkg, = packages(db, target)
    assert (pkg.kind, pkg.started_on, pkg.term_months, pkg.articles_per_month, pkg.price_minor) == (
        "paid", date(2026, 12, 1), 3, 30, 100000)
    log = db.scalar(select(PlatformAuditLog).where(PlatformAuditLog.action == "package.assign"))
    assert log.object_id == target and "300000" not in str(log.detail) and "100000" not in str(log.detail)
    event = db.scalar(select(ServicePackageEvent).where(ServicePackageEvent.client_id == pkg.client_id))
    assert event.reason == "первая оплата"
    assert boss.get(f"/api/admin/finance/clients/{target}").json()["only_plan"] is None
    # вторая оплата (продление) пакет не трогает
    r = add(boss, target, **FULL, period_from="2027-03-01", period_to="2027-05-31")
    assert r.json()["tariff"]["code"] == "has_package" and len(packages(db, target)) == 1


@pytest.mark.parametrize("over, code", [
    ({"amount_minor": 299999}, "amount"),
    ({"amount_minor": 300000, "currency": "USD"}, "amount"),
    ({"amount_minor": 300000, "period_to": "2027-01-31"}, "period"),
    ({"amount_minor": 300000, "period_to": "2027-03-01"}, "period"),
    ({"amount_minor": 300000, "paid_on": "2024-12-01", "period_from": "2024-12-01", "period_to": "2025-02-28"},
     "past"),
    ({"amount_minor": 300000, "paid_on": "2026-09-01", "period_from": "2026-09-11", "period_to": "2026-12-10"},
     "past"),
    ({"amount_minor": 300000, "paid_on": "2026-12-01", "period_from": "2028-12-01", "period_to": "2029-02-28"},
     "bad_start"),
])
def test_other_payment_is_saved_without_tariff(boss, petr, db, over, code):  # noqa: F811
    target = cid(petr)
    r = add(boss, target, **over)
    assert r.status_code == 200 and r.json()["tariff"] == {"code": code, "title": None}
    assert packages(db, target) == [] and db.scalar(select(ClientPayment.id)) is not None


def test_plan_without_price_checks_only_the_period(boss, petr, db):  # noqa: F811
    db.execute(text("UPDATE service_plan SET price_minor = NULL WHERE active"))
    db.commit()
    assert add(boss, cid(petr), amount_minor=5).json()["tariff"]["code"] == "assigned"
    assert packages(db, cid(petr))[0].price_minor is None


def test_choice_internal_and_closed_package_stay_with_a_person(boss, petr, db):  # noqa: F811
    target = cid(petr)
    db.add(ServicePlan(title="Второй", articles_per_month=5, term_months=3, active=True))
    db.commit()
    assert boss.get(f"/api/admin/finance/clients/{target}").json()["only_plan"] is None
    assert add(boss, target, **FULL).json()["tariff"]["code"] == "choose"
    db.execute(text("UPDATE service_plan SET active = false WHERE title = 'Второй'"))
    client = db.get(Client, target)
    client.internal = True
    db.commit()
    assert boss.get(f"/api/admin/finance/clients/{target}").json()["only_plan"] is None
    assert add(boss, target, **FULL, allow_overlap=True).json()["tariff"]["code"] == "internal"
    client.internal = False
    db.add(ServicePackage(client_id=client.id, plan_title="Прежний", articles_per_month=1, term_months=1,
                          started_on=date(2026, 10, 1), closed_at=now(), closed_reason="ended"))
    db.commit()
    assert add(boss, target, **FULL, allow_overlap=True).json()["tariff"]["code"] == "check_package"
    assert len(packages(db, target)) == 1


def test_corrected_date_asks_to_check_the_package(boss, petr, db):  # noqa: F811
    target = cid(petr)
    wrong = add(boss, target, **FULL, period_from="2026-11-01", period_to="2027-01-31").json()
    assert wrong["tariff"]["code"] == "assigned"
    boss.post(f"/api/admin/finance/payments/{wrong['id']}/void", json={"reason": "дата"}, headers=H)
    assert add(boss, target, **FULL).json()["tariff"] == {"code": "check_package", "title": None}
    assert packages(db, target)[0].started_on == date(2026, 11, 1)


def test_statement_with_other_sum_leaves_the_choice(boss, petr, db):  # noqa: F811
    target = cid(petr)
    row = tx(db, target, amount=100)
    r = add(boss, target, **FULL, fin_transaction_id=row)
    assert r.json()["link"] == "mismatch" and r.json()["tariff"]["code"] == "statement" and packages(db, target) == []


@pytest.mark.parametrize("status", ["suspended", "closed"])
def test_stopped_client_gets_no_tariff(boss, petr, db, status):  # noqa: F811
    db.get(Client, cid(petr)).status = status
    db.commit()
    assert promised(boss, cid(petr)) is None
    assert add(boss, cid(petr), **FULL).json()["tariff"]["code"] == "stopped" and packages(db, cid(petr)) == []


def test_invite_and_unissued_card_wait_for_a_person(boss, petr, db, monkeypatch):  # noqa: F811
    from echo_api import domain_moves

    target = cid(petr)
    plan = db.scalar(select(ServicePlan).where(ServicePlan.active.is_(True)))
    db.add(AccessGrant(kind="client_invite", identity="email:x", invited_client_id=target, plan_id=plan.id,
                       start_mode="signup", expires_at=now()))
    db.commit()
    assert promised(boss, target) is None
    assert add(boss, target, **FULL).json()["tariff"]["code"] == "invite"
    db.execute(text("DELETE FROM access_grant WHERE invited_client_id = :c"), {"c": target})
    db.commit()
    assert promised(boss, target)["title"] == "Старт"
    monkeypatch.setattr(domain_moves, "unissued_ids", lambda db_, client_id=None: {client_id: "pending"})
    assert promised(boss, target) is None
    assert add(boss, target, **FULL, allow_overlap=True).json()["tariff"]["code"] == "unissued"
    monkeypatch.setattr(domain_moves, "unissued_ids", lambda db_, client_id=None: {client_id: "cancelled"})
    assert add(boss, target, **FULL, allow_overlap=True).json()["tariff"]["code"] == "move_cancelled"
    assert packages(db, target) == []


@pytest.mark.parametrize("stop", ["suspended", "closed", "pending", "cancelled"])
def test_stopped_client_with_a_tariff_is_not_told_there_is_none(boss, petr, db, monkeypatch, stop):  # noqa: F811
    """Карточка перехода по порядку ADMIN.md: сначала тариф, потом оплата. Приостановленный с тарифом тоже."""
    from echo_api import domain_moves

    target = cid(petr)
    db.add(ServicePackage(client_id=target, plan_title="Старт", articles_per_month=30, term_months=3,
                          started_on=date(2026, 12, 1)))
    if stop in ("suspended", "closed"):
        db.get(Client, target).status = stop
    else:
        monkeypatch.setattr(domain_moves, "unissued_ids", lambda db_, client_id=None: {client_id: stop})
    db.commit()
    assert add(boss, target, **FULL).json()["tariff"]["code"] == "has_package"
    assert len(packages(db, target)) == 1


def test_period_ending_today_still_assigns(boss, petr, db):  # noqa: F811
    r = add(boss, cid(petr), **FULL, paid_on="2026-09-01", period_from="2026-09-12", period_to="2026-12-11")
    assert r.json()["tariff"]["code"] == "assigned"


def test_statement_with_other_sum_does_not_hide_the_tariff(boss, petr, db):  # noqa: F811
    target = cid(petr)
    add(boss, target, **FULL)
    r = add(boss, target, **FULL, period_from="2027-03-01", period_to="2027-05-31",
            fin_transaction_id=tx(db, target, amount=100))
    assert r.json()["link"] == "mismatch" and r.json()["tariff"]["code"] == "has_package"


def test_statement_with_other_sum_for_internal_project(boss, petr, db):  # noqa: F811
    target = cid(petr)
    db.get(Client, target).internal = True
    db.commit()
    r = add(boss, target, **FULL, fin_transaction_id=tx(db, target, amount=100))
    assert r.json()["link"] == "mismatch" and r.json()["tariff"]["code"] == "internal"


def test_date_corrected_back_asks_to_check_the_package(boss, petr, db):  # noqa: F811
    target = cid(petr)
    late = add(boss, target, **FULL, period_from="2026-12-05", period_to="2027-03-04").json()
    assert late["tariff"]["code"] == "assigned"
    void(boss, late["id"])
    right = {"paid_on": "2026-11-10", "period_from": "2026-11-10", "period_to": "2027-02-09"}
    assert add(boss, target, **FULL, **right).json()["tariff"]["code"] == "check_package"


def test_old_history_and_payment_from_the_first_day_do_not_warn(boss, petr, db):  # noqa: F811
    target = cid(petr)
    add(boss, target, **FULL)
    old = {"paid_on": "2026-09-01", "period_from": "2026-09-01", "period_to": "2026-11-30"}
    assert add(boss, target, **FULL, **old).json()["tariff"]["code"] == "has_package"
    touching = {"paid_on": "2026-09-02", "period_from": "2026-09-02", "period_to": "2026-12-01"}
    assert add(boss, target, **FULL, **touching, allow_overlap=True).json()["tariff"]["code"] == "check_package"
    assert add(boss, target, **FULL, allow_overlap=True).json()["tariff"]["code"] == "has_package"


def test_void_says_that_the_package_is_left_unpaid(boss, petr, db):  # noqa: F811
    target = cid(petr)
    first = add(boss, target, **FULL).json()["id"]
    twice = add(boss, target, **FULL, allow_overlap=True).json()["id"]
    later = add(boss, target, **FULL, period_from="2027-03-01", period_to="2027-05-31").json()["id"]
    old = add(boss, target, **FULL, paid_on="2026-09-01", period_from="2026-09-01", period_to="2026-11-30").json()["id"]
    assert void(boss, twice) is None  # срок закрыт другой оплатой
    assert void(boss, later) is None  # к сроку пакета не относится
    assert void(boss, first) == {"code": "check_package", "title": None}
    assert void(boss, old) is None  # оплаченный срок от этого не сократился
    pkg, = packages(db, target)
    assert pkg.closed_at is None  # пакет сами не снимаем


def test_void_of_a_later_part_warns_too(boss, petr, db):  # noqa: F811
    target = cid(petr)
    whole = add(boss, target, **FULL).json()["id"]
    add(boss, target, amount_minor=100000, period_to="2026-12-31", allow_overlap=True)
    assert void(boss, whole)["code"] == "check_package"  # сегодня оплачено, но с января уже нет


def test_void_without_paid_package_is_silent(boss, petr, db):  # noqa: F811
    target = cid(petr)
    assert void(boss, add(boss, target, amount_minor=1).json()["id"]) is None
    other = add(boss, target, **FULL).json()["id"]
    pkg, = packages(db, target)
    pkg.kind, pkg.price_minor = "free", None
    db.commit()
    assert void(boss, other) is None


@pytest.mark.parametrize(("start", "end", "code"), [("2026-09-01", "2026-11-30", "check_package"),
                                                    ("2026-09-12", "2026-12-11", "has_package")])
def test_renewal_of_an_ended_open_package_asks_to_check(boss, petr, db, start, end, code):  # noqa: F811
    """Срок оплачен и вышел, пакет не снят: продление само его не продлевает. Последний день еще действует."""
    target = cid(petr)
    db.add(ServicePackage(client_id=target, plan_title="Старт", articles_per_month=30, term_months=3,
                          started_on=date.fromisoformat(start)))
    db.commit()
    add(boss, target, **FULL, paid_on=start, period_from=start, period_to=end)
    r = add(boss, target, **FULL, paid_on="2026-12-11", period_from="2026-12-12", period_to="2027-03-11")
    assert r.json()["tariff"]["code"] == code and len(packages(db, target)) == 1


def test_void_of_a_duplicate_does_not_alarm_a_monthly_payer(boss, petr, db):  # noqa: F811
    target = cid(petr)
    void(boss, add(boss, target, **FULL).json()["id"])
    month = {"amount_minor": 100000, "period_to": "2026-12-31"}
    paid = add(boss, target, **month).json()["id"]
    assert void(boss, add(boss, target, **month, allow_overlap=True).json()["id"]) is None
    assert void(boss, paid)["code"] == "check_package"
