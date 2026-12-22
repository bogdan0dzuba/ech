"""Назначение услуги, границы прав и допуск автопубликации."""
from datetime import UTC, date, datetime

import pytest
from helpers import ORIGIN
from notify_support import make_client
from test_admin_ai_keys import staff_user
from test_service_package import make_pkg, plan_of, publish
from test_work_access import pay

from echo_api import service_activation as sa
from echo_api import service_package as sp
from echo_api.models import Site

DAY = date(2026, 12, 19)
START = date(2026, 12, 1)
END = date(2026, 12, 31)
H = {"Origin": ORIGIN}


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(sp, "today", lambda: DAY)


def site_for(db, client, url):
    site = Site(client_id=client.id, url=url)
    db.add(site)
    db.commit()
    return site


def test_activation_is_bound_to_paid_project_site_and_package(db, gw):
    client, _ = make_client(db)
    other, _ = make_client(db)
    site = site_for(db, client, "https://example.org")
    foreign = site_for(db, other, "https://other.example")
    pkg = make_pkg(db, client, START, apm=2, term=1)
    pay(db, other)
    helper = staff_user(gw, db, sections=("service_packages",))
    path = f"/api/admin/clients/{client.id}/service-activation"
    body = {"site_id": str(site.id), "site_url": site.url, "package_id": str(pkg.id), "enabled": True}
    assert helper.get(path).json()["reason"] == "payment_required"
    assert helper.put(path, json=body, headers=H).status_code == 409
    payment = pay(db, client)
    assert helper.put(path, json=dict(body, site_id=str(foreign.id)), headers=H).status_code == 409
    assert helper.put(path, json=dict(body, site_url="https://old.example"), headers=H).status_code == 409
    assert helper.put(path, json=body, headers=H).json()["enabled"] is True
    assert sa.allowed(db, client.id, site.id, DAY)
    assert not sa.allowed(db, client.id, foreign.id, DAY)
    payment.voided_at, payment.void_reason = datetime.now(UTC), "ошибка"
    db.commit()
    view = helper.get(path).json()
    assert view["enabled"] and not view["eligible"] and view["reason"] == "payment_required"
    assert not sa.allowed(db, client.id, site.id, DAY)
    assert helper.put(path, json=dict(body, enabled=False), headers=H).json()["enabled"] is False


def test_site_change_pause_and_monthly_quota(db, gw):
    client, _ = make_client(db)
    site = site_for(db, client, "https://example.org")
    pkg = make_pkg(db, client, START, apm=1, term=1)
    pay(db, client)
    helper = staff_user(gw, db, sections=("service_packages",))
    path = f"/api/admin/clients/{client.id}/service-activation"
    body = {"site_id": str(site.id), "site_url": site.url, "package_id": str(pkg.id), "enabled": True}
    assert helper.put(path, json=body, headers=H).status_code == 200
    client.publishing_paused_at = datetime.now(UTC)
    db.commit()
    assert helper.get(path).json()["enabled"] and not sa.allowed(db, client.id, site.id, DAY)
    client.publishing_paused_at = None
    site.url = "https://new.example"
    db.commit()
    assert not sa.allowed(db, client.id, site.id, DAY)
    assert helper.put(path, json=body, headers=H).status_code == 409
    body["site_url"] = site.url
    assert helper.put(path, json=dict(body, enabled=False), headers=H).status_code == 200
    assert helper.put(path, json=body, headers=H).status_code == 200
    publish(db, client, date(2026, 12, 10))
    assert not sa.allowed(db, client.id, site.id, DAY)


def test_narrow_role_cannot_read_finances_or_set_prices(db, gw):
    client, _ = make_client(db)
    plan = plan_of(db)
    helper = staff_user(gw, db, sections=("service_packages",))
    url = f"/api/admin/clients/{client.id}/service-package"
    view = helper.get(url).json()
    assert view["package"] is None and "price_minor" not in view["plans"][0]
    body = {"plan_id": str(plan.id), "started_on": START.isoformat(), "expected_package_id": None}
    assert helper.put(url, json=dict(body, price_minor=1), headers=H).status_code == 422
    assert helper.put(url, json=dict(body, carry_over=False), headers=H).status_code == 422
    result = helper.put(url, json=body, headers=H)
    assert result.status_code == 200
    assert result.json()["package"]["kind"] == "paid"
    assert "price_minor" not in result.json()["package"]
    assert helper.get("/api/admin/finance").status_code == 403
    assert helper.put(url, json=body, headers=H).status_code == 409
    assert helper.post("/api/admin/tariffs", json={}, headers=H).status_code == 403

def test_replacement_keeps_mode_and_cannot_disable_foreign_site(db, gw):
    client, _ = make_client(db)
    site = site_for(db, client, "https://example.org")
    pkg = make_pkg(db, client, START, term=1)
    plan = plan_of(db)
    pay(db, client)
    helper = staff_user(gw, db, sections=("service_packages",))
    activation = f"/api/admin/clients/{client.id}/service-activation"
    body = {"site_id": str(site.id), "site_url": site.url, "package_id": str(pkg.id), "enabled": True}
    assert helper.put(activation, json=body, headers=H).status_code == 200
    package = f"/api/admin/clients/{client.id}/service-package"
    assignment = {"plan_id": str(plan.id), "started_on": DAY.isoformat(), "expected_package_id": str(pkg.id)}
    assert helper.put(activation, json=dict(body, site_id="00000000-0000-0000-0000-000000000001",
                                           enabled=False), headers=H).status_code == 409
    assert helper.put(package, json=assignment, headers=H).status_code == 200
    assert sa.allowed(db, client.id, site.id, DAY)
    new = helper.get(activation).json()["package_id"]
    assert new != body["package_id"]
    assert helper.put(activation, json=dict(body, package_id=new, enabled=False), headers=H).status_code == 200
    assert not sa.allowed(db, client.id, site.id, DAY)


def test_finishing_requires_existing_activation_and_full_payment(db, gw):
    client, _ = make_client(db)
    site = site_for(db, client, "https://example.org")
    pkg = make_pkg(db, client, START, apm=2, term=1)
    pay(db, client)
    helper = staff_user(gw, db, sections=("service_packages",))
    path = f"/api/admin/clients/{client.id}/service-activation"
    body = {"site_id": str(site.id), "site_url": site.url, "package_id": str(pkg.id), "enabled": True}
    later = date(2027, 1, 4)
    assert sa.eligibility(db, client.id, site.id, pkg.id, later) == "package_ended"
    assert helper.put(path, json=body, headers=H).status_code == 200
    assert sa.allowed(db, client.id, site.id, later)
    publish(db, client, date(2027, 1, 2))
    assert sa.allowed(db, client.id, site.id, later)
    publish(db, client, date(2027, 1, 3))
    assert sa.eligibility(db, client.id, site.id, pkg.id, later) == "package_exhausted"
    assert not sa.allowed(db, client.id, site.id, later)


def test_cumulative_months_and_opening_balance(db, gw):
    client, _ = make_client(db)
    site = site_for(db, client, "https://example.org")
    pkg = make_pkg(db, client, START, apm=2, term=2, opening=1)
    pay(db, client, end=date(2027, 1, 31))
    helper = staff_user(gw, db, sections=("service_packages",))
    path = f"/api/admin/clients/{client.id}/service-activation"
    body = {"site_id": str(site.id), "site_url": site.url, "package_id": str(pkg.id), "enabled": True}
    assert helper.put(path, json=body, headers=H).status_code == 200
    for day in (1, 2, 3):
        publish(db, client, date(2026, 12, day))
    assert sa.eligibility(db, client.id, site.id, pkg.id, DAY) == "monthly_limit"
    january = date(2027, 1, 10)
    assert sa.allowed(db, client.id, site.id, january)
    for day in (4, 5):
        publish(db, client, date(2027, 1, day))
    assert sa.eligibility(db, client.id, site.id, pkg.id, january) == "package_exhausted"


def test_extended_days_use_payment_coverage_and_do_not_add_quota(db, gw):
    client, _ = make_client(db)
    site = site_for(db, client, "https://example.org")
    pkg = make_pkg(db, client, START, apm=2, term=1)
    payment = pay(db, client)
    helper = staff_user(gw, db, sections=("service_packages",))
    path = f"/api/admin/clients/{client.id}/service-activation"
    body = {"site_id": str(site.id), "site_url": site.url, "package_id": str(pkg.id), "enabled": True}
    assert helper.put(path, json=body, headers=H).status_code == 200
    pkg.ends_on = date(2027, 1, 5)
    db.commit()
    assert sa.eligibility(db, client.id, site.id, pkg.id, date(2027, 1, 3)) == "payment_required"
    payment.period_to = date(2027, 1, 5)
    db.commit()
    assert sa.allowed(db, client.id, site.id, date(2027, 1, 3))
    for day in (1, 2):
        publish(db, client, date(2027, 1, day))
    assert not sa.allowed(db, client.id, site.id, date(2027, 1, 3))
