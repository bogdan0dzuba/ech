"""Журнал затрат и оценка прибыльности по сайтам. Без расходов и внешних запросов."""
import uuid
from datetime import date, datetime, timedelta

import pytest
from helpers import ORIGIN
from notify_support import make_article, make_client
from sqlalchemy import func, select, text
from test_ai_probe_store import approved_panel, general_keys, run_of
from test_client_payments import boss, cid, petr, stale, tx  # noqa: F401
from test_finance_commerce import setup as contract

from echo_api import ai_probe_store as store
from echo_api import service_package as sp
from echo_api.finance import commerce, costs, payments
from echo_api.finance.cost_models import SiteCost
from echo_api.finance.models import ClientPayment, FinTransaction
from echo_api.finance.org_models import Organization, OrganizationLink
from echo_api.models import AuditLog, PlatformAuditLog, ServicePackageEvent, now

ROOT = "/api/admin/finance"
COST = ROOT + "/costs"
REPORT = ROOT + "/profitability"
H = {"Origin": ORIGIN}
ON = date(2026, 12, 19)
START = ON.replace(day=1)


@pytest.fixture(autouse=True)
def reset(db, monkeypatch):
    monkeypatch.setattr(payments, "today", lambda: ON)
    yield
    db.rollback()
    db.execute(text("TRUNCATE finance.site_cost, finance.client_payment, finance.fin_transaction, "
                    "finance.fin_import, finance.fin_account CASCADE"))
    db.commit()


def item(client_id, **over):
    return {"client_id": str(client_id) if client_id else None, "amount_minor": 125,
            "occurred_on": "2026-12-02", "kind": "work", "operation_key": "test-invoice-001", **over}


def site(report, client_id):
    return next(s for s in report["sites"] if s["id"] == str(client_id))


def test_roles_reauth_and_period(boss, petr, db, gw):  # noqa: F811
    from test_admin_ai_keys import staff_user
    body = item(cid(petr))
    for user in (petr, staff_user(gw, db, sections=("clients",))):
        assert user.get(REPORT).status_code == 403
        assert user.post(COST, json=body, headers=H).status_code == 403
        assert user.post(f"{COST}/{uuid.uuid4()}/void", json={}, headers=H).status_code == 403
    for month in ("2027-01", "2026", "2026-Q4", "2026-13", "2000-01"):
        assert boss.get(REPORT, params={"month": month}).status_code == 400
    stale(db)
    assert boss.get(REPORT).status_code == 200
    for path in (COST, f"{COST}/{uuid.uuid4()}/void"):
        assert boss.post(path, json=body, headers=H).json() == {"error": "reauth_required"}
    assert db.scalar(select(func.count()).select_from(SiteCost)) == 0


def test_duplicate_document_bank_mismatch_and_void(boss, db):  # noqa: F811
    a, _ = make_client(db)
    b, _ = make_client(db)
    bank = tx(db, a.id, amount=125, direction="out")
    for record in (item(b.id), item(a.id, amount_minor=126), item(a.id, occurred_on="2026-12-03")):
        result = boss.post(COST, json={**record, "fin_transaction_id": bank}, headers=H)
        assert result.status_code == 409 and result.json()["error"] == "cost_mismatch"
    body = item(a.id, fin_transaction_id=bank)
    response = boss.post(COST, json=body, headers=H)
    assert response.status_code == 200
    key = response.json()["id"]
    for duplicate in (item(b.id, operation_key="TEST-INVOICE-001"), {**body, "operation_key": "another-key"}):
        result = boss.post(COST, json=duplicate, headers=H)
        assert result.status_code == 409 and result.json() == {"error": "duplicate_cost"}
    report = boss.get(REPORT).json()
    assert report["direct_minor"] == 125 and report["transactions"] == []
    assert body["operation_key"] not in str(report)
    assert report["entries"][0]["state"] == "matched"
    db.get(FinTransaction, uuid.UUID(bank)).deleted_at = now()
    db.commit()
    report = boss.get(REPORT).json()
    assert report["direct_minor"] is None and site(report, a.id)["conflict"]
    assert boss.post(f"{COST}/{key}/void", json={}, headers=H).status_code == 200
    assert boss.post(f"{COST}/{key}/void", json={}, headers=H).status_code == 409
    assert boss.get(REPORT).json()["entries"][0]["state"] == "void"
    assert boss.post(COST, json=item(a.id), headers=H).status_code == 409
    logs = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action.in_(("cost.create", "cost.void")))).all()
    assert len(logs) == 2 and all(set(row.detail or {}) <= {"linked"} for row in logs)


def test_similar_document_requires_confirmation_but_duplicate_key_is_final(boss, db):  # noqa: F811
    a, _ = make_client(db)
    b, _ = make_client(db)
    original = item(a.id)
    assert boss.post(COST, json=original, headers=H).status_code == 200
    other = item(a.id, kind="acquisition", operation_key="invoice-002")
    warning = boss.post(COST, json=other, headers=H)
    assert warning.status_code == 409 and warning.json() == {"error": "similar_cost"}
    assert boss.post(COST, json={**other, "confirm_similar": "true"}, headers=H).status_code == 422
    assert db.scalar(select(func.count()).select_from(SiteCost)) == 1
    assert boss.get(REPORT).json()["direct_minor"] == 125
    for confirm in (False, True):
        body = {**original, "operation_key": original["operation_key"].upper(), "confirm_similar": confirm}
        assert boss.post(COST, json=body, headers=H).json() == {"error": "duplicate_cost"}
    assert boss.post(COST, json={**other, "confirm_similar": True}, headers=H).status_code == 200
    assert boss.get(REPORT).json()["direct_minor"] == 250
    for i, record in enumerate((item(b.id), item(a.id, amount_minor=126), item(a.id, occurred_on="2026-12-03"))):
        body = {**record, "operation_key": f"distinct-{i}"}
        assert boss.post(COST, json=body, headers=H).status_code == 200


def test_void_allows_new_key_and_matching_statement_does_not_hide_risk(boss, db):  # noqa: F811
    client, _ = make_client(db)
    bank = tx(db, client.id, amount=125, direction="out")
    first = boss.post(COST, json=item(client.id, fin_transaction_id=bank), headers=H).json()
    fresh = item(client.id, operation_key="corrected-001")
    assert boss.post(COST, json=fresh, headers=H).json() == {"error": "similar_cost"}
    assert boss.post(f"{COST}/{first['id']}/void", json={}, headers=H).status_code == 200
    reused = item(client.id, confirm_similar=True)
    assert boss.post(COST, json=reused, headers=H).json() == {"error": "duplicate_cost"}
    assert boss.post(COST, json=fresh, headers=H).status_code == 200
    assert boss.get(REPORT).json()["direct_minor"] == 125


def test_shared_cost_has_its_own_similarity_check(boss, db):  # noqa: F811
    client, _ = make_client(db)
    assert boss.post(COST, json=item(client.id), headers=H).status_code == 200
    original = item(None, kind="claude", operation_key="shared-001")
    assert boss.post(COST, json=original, headers=H).status_code == 200
    other = {**original, "operation_key": "shared-002"}
    assert boss.post(COST, json=other, headers=H).json() == {"error": "similar_cost"}
    assert boss.get(REPORT).json()["subscription_minor"] == 125


def test_validation_rejects_estimates_unsafe_fields_and_wrong_currency(boss, db):  # noqa: F811
    a, _ = make_client(db)
    bad = [item(a.id, kind="claude"), item(None), item(a.id, kind="generation"),
           item(a.id, occurred_on="2026-12-20"), item(a.id, operation_key="test name"), item(a.id, tokens_in=12),
           item(a.id, kind="probe"), item(a.id, amount_minor=True), item(a.id, amount_minor=12.5),
           item(a.id, currency="USD"), item(a.id, estimated=True), item(a.id, prompt="текст")]
    for body in bad:
        assert boss.post(COST, json=body, headers=H).status_code in (400, 422)
    for bank in (tx(db, a.id, 125), tx(db, a.id, 125, direction="out", currency="USD")):
        assert boss.post(COST, json=item(a.id, fin_transaction_id=bank), headers=H).status_code == 409
    assert db.scalar(select(func.count()).select_from(SiteCost)) == 0


def test_site_profit_prepaid_coverage_and_no_implicit_allocation(boss, db):  # noqa: F811
    a, _ = contract(db, price=3100, months=3, at=ON)
    b, _ = contract(db, price=None, at=ON)
    db.add(ClientPayment(client_id=a.id, amount_minor=9300, paid_on=START, period_from=START,
                         period_to=date(2027, 2, 28)))
    db.commit()
    assert boss.post(COST, json=item(None, kind="claude"), headers=H).status_code == 200
    assert boss.get(REPORT + "?by_articles=true").json()["allocated_minor"] is None
    for i, c in enumerate((a, a, b, b)):
        article = make_article(db, c, status="rejected" if i == 3 else "approved")
        article.created_at = datetime(2026, 12, 1, tzinfo=payments.MSK)
        db.commit()
    for i, c in enumerate((a, b)):
        body = item(c.id, amount_minor=2000, kind="generation", operation_key=f"invoice-{i}", model_name="vendor/name")
        assert boss.post(COST, json=body, headers=H).status_code == 200
    base = boss.get(REPORT).json()
    row = site(base, a.id)
    assert (row["marked_minor"], row["accrued_minor"], row["covered_minor"]) == (9300, 1900, 1900)
    assert row["margin_minor"] == -100 and row["result_minor"] is None
    assert row["models_minor"] == 2000 and row["share_minor"] is None
    assert site(base, b.id)["margin_minor"] is None
    scenario = boss.get(REPORT + "?by_articles=true").json()
    assert scenario["direct_minor"] == base["direct_minor"] == 4000
    assert scenario["allocated_minor"] == scenario["subscription_minor"] == 125
    assert site(scenario, a.id)["share_minor"] == 83 and site(scenario, b.id)["share_minor"] == 42
    assert site(scenario, a.id)["result_minor"] == -183
    assert db.scalar(select(func.count()).select_from(SiteCost)) == 3
    previous = boss.get(REPORT + "?month=2026-11").json()
    assert previous["entries"] == [] and previous["direct_minor"] is None
    a.status = "suspended"
    db.commit()
    assert site(boss.get(REPORT).json(), a.id)["margin_minor"] is None


def test_only_actual_live_probe_attempts_count_once(db):
    client_id, panel = approved_panel(db)
    keys = general_keys(db, panel)
    run = run_of(db, client_id)
    for attempt in (1, 2):
        store.settle(db, store.reserve(db, run, keys[0], attempt, 100, day=ON), "answered", actual_kop=75)
    store.settle(db, store.reserve(db, run, keys[1], 1, 100, day=ON), "answered", actual_kop=70, estimated=True)
    store.settle(db, store.reserve(db, run, keys[2], 1, 100, day=ON), "not_sent")
    store.reserve(db, run, keys[3], 1, 100, day=ON)
    fake = run_of(db, client_id, mode="fake", planned=ON)
    store.settle(db, store.reserve(db, fake, keys[0], 1, 100, day=ON), "answered", actual_kop=50)
    db.commit()
    report = costs.profitability(db, START, ON, ON, False)
    assert report["direct_minor"] == 150 and len(report["entries"]) == 2
    assert site(report, client_id)["unknown_probes"] == 2
    assert site(report, client_id)["models_minor"] == 150


def test_late_statement_links_to_same_cost_without_second_charge(boss, db):  # noqa: F811
    a, _ = make_client(db)
    saved = boss.post(COST, json=item(a.id), headers=H).json()
    bank = tx(db, a.id, amount=125, direction="out")
    assert boss.get(REPORT).json()["direct_minor"] == 125
    body = {"existing_cost_id": saved["id"], "fin_transaction_id": bank}
    assert boss.post(COST, json=body, headers=H).json() == saved
    assert boss.post(COST, json=body, headers=H).status_code == 409
    report = boss.get(REPORT).json()
    assert len(report["entries"]) == 1 and report["entries"][0]["state"] == "matched"
    assert report["direct_minor"] == 125 and not report["transactions"]


def test_past_pause_is_not_lost_after_later_resume(db):
    client, pkg = contract(db, price=3100, months=3, started=date(2026, 11, 1), at=ON)
    for action, day in (("suspend", date(2026, 11, 29)), ("resume", date(2027, 1, 2))):
        db.add(ServicePackageEvent(client_id=client.id, package_id=pkg.id, action=action,
                                   created_at=datetime(day.year, day.month, day.day, tzinfo=payments.MSK)))
    db.commit()
    row = site(costs.profitability(db, START, ON, ON, False), client.id)
    assert row["accrual_state"] == "changed"
    assert row["accrued_minor"] is None and row["margin_minor"] is None


def test_grouping_uses_entire_interval_and_preserves_totals(boss, db, monkeypatch):  # noqa: F811
    since = datetime(2026, 12, 1, tzinfo=payments.MSK)
    cutoff = datetime(2026, 12, 19, 13, tzinfo=payments.MSK)
    monkeypatch.setattr(costs, "now", lambda: cutoff)
    a, _ = contract(db, price=3100, at=ON)
    b, _ = contract(db, price=6200, at=ON)
    late, _ = make_client(db)
    moved, _ = make_client(db)
    unlinked, _ = make_client(db)
    first = Organization(label="Первая", label_key="первая")
    second = Organization(label="Вторая", label_key="вторая")
    db.add_all([first, second])
    db.flush()

    def link(client, org, start, end=None):
        db.add(OrganizationLink(client_id=client.id, organization_id=org.id, started_at=start, ended_at=end))

    link(a, second, since - timedelta(days=10), since)  # точная левая граница
    link(a, first, since, cutoff)
    link(a, second, cutoff)  # точная правая граница
    link(b, first, since)
    link(late, first, since + timedelta(microseconds=1))
    link(moved, first, since, cutoff - timedelta(seconds=1))
    link(moved, second, cutoff - timedelta(seconds=1))
    db.add(ClientPayment(client_id=a.id, amount_minor=3100, paid_on=START, period_from=START, period_to=ON))
    db.commit()

    for i, client in enumerate((a, b, late)):
        article = make_article(db, client)
        article.created_at = since
        db.commit()
        assert boss.post(COST, json=item(client.id, operation_key=f"test-key-{i}"), headers=H).status_code == 200
    assert boss.post(COST, json=item(None, kind="claude"), headers=H).status_code == 200
    base = boss.get(REPORT).json()
    group, = base["organizations"]
    assert group["id"] == str(first.id) and set(group["site_ids"]) == {str(a.id), str(b.id)}
    assert group["articles"] == 2 and group["marked_minor"] is None  # b без отметки
    assert group["direct_minor"] == 250 and group["accrued_minor"] == 5700 and group["covered_minor"] == 1900
    assert group["margin_minor"] == 5450 and group["share_minor"] is None and group["result_minor"] is None
    assert site(base, late.id)["organization_state"] == site(base, moved.id)["organization_state"] == "changed"
    assert site(base, unlinked.id)["organization_state"] == "missing"
    assert all(site(base, c.id)["organization_id"] is None for c in (late, moved, unlinked))
    scenario = boss.get(REPORT + "?by_articles=true").json()
    grouped, = scenario["organizations"]
    assert scenario["direct_minor"] == base["direct_minor"] == 375
    assert grouped["direct_minor"] + site(scenario, late.id)["direct_minor"] == 375
    assert grouped["share_minor"] + site(scenario, late.id)["share_minor"] == scenario["allocated_minor"] == 125
    assert grouped["result_minor"] == 5450 - grouped["share_minor"]
    target = next(e["id"] for e in scenario["entries"] if e["client_id"] == str(b.id))
    assert boss.post(f"{COST}/{target}/void", json={}, headers=H).status_code == 200
    incomplete, = boss.get(REPORT + "?by_articles=true").json()["organizations"]
    assert incomplete["direct_minor"] is incomplete["margin_minor"] is incomplete["result_minor"] is None
    assert incomplete["accrued_minor"] == 5700 and incomplete["share_minor"] == grouped["share_minor"]


def test_past_grouping_ignores_new_owner_and_rejects_overlaps(db, monkeypatch):
    since = datetime(2026, 11, 1, tzinfo=payments.MSK)
    until = datetime(2026, 12, 1, tzinfo=payments.MSK)
    monkeypatch.setattr(costs, "now", lambda: until + timedelta(days=18))
    a, _ = make_client(db)
    b, _ = make_client(db)
    org = Organization(label="Прежняя", label_key="прежняя")
    new = Organization(label="Новая", label_key="новая")
    db.add_all([org, new])
    db.flush()
    for c in (a, b):
        db.add(OrganizationLink(client_id=c.id, organization_id=org.id, started_at=since, ended_at=until))
    db.add(OrganizationLink(client_id=a.id, organization_id=new.id, started_at=until))
    db.add(OrganizationLink(client_id=b.id, organization_id=new.id, started_at=until - timedelta(seconds=1)))
    db.commit()
    data = costs.profitability(db, since.date(), until.date() - timedelta(days=1), ON, False)
    group, = data["organizations"]
    assert group["label"] == "Прежняя" and group["site_ids"] == [str(a.id)]
    assert site(data, b.id)["organization_state"] == "changed"


def test_resumed_site_excludes_overlapping_pauses_from_profit_and_coverage(boss, db):  # noqa: F811
    client, pkg = contract(db, price=3100, months=3, at=ON)
    assert boss.post(COST, json=item(client.id), headers=H).status_code == 200
    db.add(ClientPayment(client_id=client.id, amount_minor=400, paid_on=START, period_from=START,
                         period_to=START.replace(day=4)))
    for action, day in (("suspend", 3), ("resume", 7)):
        db.add(ServicePackageEvent(client_id=client.id, package_id=pkg.id, action=action,
                                   created_at=datetime(2026, 12, day, tzinfo=payments.MSK)))
    for action, day in (("site.off", 5), ("site.on", 9)):
        db.add(AuditLog(client_id=client.id, actor_role="client", action=action,
                        created_at=datetime(2026, 12, day, tzinfo=payments.MSK)))
    db.commit()
    row = site(boss.get(REPORT).json(), client.id)
    b = commerce.build(db, ON)[0]["business"]
    assert row["accrued_minor"] == b["estimated_month_minor"] == 1300
    assert row["covered_minor"] == 200 and b["estimated_debt_minor"] == 1100
    assert row["margin_minor"] == 1175


def test_historical_site_pause_before_later_resume_and_replacement(boss, db):  # noqa: F811
    client, old = contract(db, price=3100, months=3, started=date(2026, 11, 1), at=ON)
    assert boss.post(COST, json=item(client.id), headers=H).status_code == 200
    for action, day in (("site.off", date(2026, 11, 29)), ("site.on", date(2026, 12, 3))):
        db.add(AuditLog(client_id=client.id, actor_role="client", action=action,
                        created_at=datetime.combine(day, datetime.min.time(), tzinfo=payments.MSK)))
    db.commit()
    past = site(boss.get(REPORT + "?month=2026-11").json(), client.id)
    assert past["accrual_state"] == "changed" and past["accrued_minor"] is None
    row = site(boss.get(REPORT).json(), client.id)
    assert row["accrued_minor"] == 1700 and row["covered_minor"] == 0 and row["margin_minor"] == 1575
    sp.assign(db, client.id, None, old.plan_id, ON.replace(day=10), price_minor=6200, at=ON)
    old.closed_at = datetime(2026, 12, 10, tzinfo=payments.MSK)
    db.commit()
    row = site(boss.get(REPORT).json(), client.id)
    assert row["accrual_state"] == "changed" and row["direct_minor"] == 125
    assert row["accrued_minor"] is None and row["covered_minor"] is None and row["margin_minor"] is None
