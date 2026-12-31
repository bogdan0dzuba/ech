"""Журнал затрат и оценка прибыльности по сайтам. Без расходов и внешних запросов."""
import uuid
from datetime import date, datetime, timedelta

import pytest
from helpers import ORIGIN
from notify_support import make_article, make_client
from sqlalchemy import func, select, text
from test_ai_probe_store import approved_panel, general_keys, run_of
from test_client_payments import boss, cid, petr, stale, tx  # noqa: F401
from test_domain_move import DAY, decide, prepare
from test_domain_move import contract as move_contract
from test_domain_move import source as source
from test_finance_commerce import setup as contract
from test_person_locks import meet

from echo_api import ai_probe_store as store
from echo_api import service_package as sp
from echo_api.finance import commerce, costs, payments
from echo_api.finance.cost_models import SiteCost
from echo_api.finance.models import ClientPayment, FinTransaction
from echo_api.finance.org_models import Organization, OrganizationLink
from echo_api.models import AuditLog, PlatformAuditLog, ServicePackageEvent, now

pytestmark = pytest.mark.usefixtures("dated_tariffs")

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


def test_roles_and_period(boss, petr, db, gw):  # noqa: F811
    from test_admin_ai_keys import staff_user
    body = item(cid(petr))
    for user in (petr, staff_user(gw, db, sections=("clients",))):
        assert user.get(REPORT).status_code == 403
        assert user.post(COST, json=body, headers=H).status_code == 403
        assert user.post(f"{COST}/{uuid.uuid4()}/void", json={}, headers=H).status_code == 403
    for month in ("2027-01", "2026", "2026-Q4", "2026-13", "2000-01"):
        assert boss.get(REPORT, params={"month": month}).status_code == 400
    assert boss.get(REPORT).status_code == 200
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


@pytest.mark.parametrize(("offset", "bank_first"), [
    (0, None), (0, True), (0, False), (-3, True), (-3, False), (3, True), (3, False),
])
def test_shared_subscription_concurrent_entries(boss, db, offset, bank_first):  # noqa: F811
    """До записи первого расхода второй запрос уже в работе. У общей подписки нет строки проекта (#1126)."""
    day = date(2026, 12, 2)
    document = item(None, kind="claude", occurred_on=(day + timedelta(days=offset)).isoformat())
    other = item(None, kind="claude", operation_key="subscription-002")
    if bank_first is not None:
        other["fin_transaction_id"] = tx(db, None, amount=125, direction="out")
    first, second = (other, document) if bank_first else (document, other)
    saved, refused = meet(db, lambda: boss.post(COST, json=first, headers=H), r"^INSERT INTO finance[.]site_cost ",
                          lambda: boss.post(COST, json=second, headers=H))
    assert saved.status_code == 200, saved.text
    error = "cost_link_required" if bank_first is False and offset == 0 else "similar_cost"
    assert (refused.status_code, refused.json()) == (409, {"error": error})
    (row,) = db.scalars(select(SiteCost)).all()
    assert str(row.id) == saved.json()["id"] and row.amount_minor == 125 and row.client_id is None
    assert row.occurred_on.isoformat() == first["occurred_on"]
    assert row.fin_transaction_id == (uuid.UUID(first["fin_transaction_id"]) if bank_first else None)
    entries = select(PlatformAuditLog.id).where(PlatformAuditLog.action == "cost.create")
    assert len(db.scalars(entries).all()) == 1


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
    new = item(a.id, fin_transaction_id=bank, operation_key="other-document-001")
    for confirm_similar in (False, True):
        response = boss.post(COST, json={**new, "confirm_similar": confirm_similar}, headers=H)
        assert response.status_code == 409 and response.json() == {"error": "cost_link_required"}
    assert boss.get(REPORT).json()["direct_minor"] == 125
    body = {"existing_cost_id": saved["id"], "fin_transaction_id": bank}
    assert boss.post(COST, json=body, headers=H).json() == saved
    assert boss.post(COST, json=body, headers=H).status_code == 409
    report = boss.get(REPORT).json()
    assert len(report["entries"]) == 1 and report["entries"][0]["state"] == "matched"
    assert report["direct_minor"] == 125 and not report["transactions"]
    row = db.get(SiteCost, uuid.UUID(saved["id"]))
    assert str(row.fin_transaction_id) == bank and row.kind == "work"
    actions = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action.in_(("cost.create", "cost.link")))
                         .order_by(PlatformAuditLog.created_at)).all()
    assert [(log.action, log.object_id, log.detail) for log in actions] == [
        ("cost.create", saved["id"], {"linked": False}), ("cost.link", saved["id"], {"linked": True}),
    ]


def test_new_bank_cost_checks_scope_and_active_unlinked_documents(boss, db):  # noqa: F811
    client, _ = make_client(db)
    other, _ = make_client(db)
    protected = [item(other.id, operation_key="other-site-001"),
                 item(client.id, occurred_on="2026-12-06", operation_key="other-day-001"),
                 item(client.id, amount_minor=126, operation_key="other-amount-001")]
    for body in protected:
        assert boss.post(COST, json=body, headers=H).status_code == 200
    void_id = boss.post(COST, json=item(client.id, operation_key="void-expense-001"), headers=H).json()["id"]
    assert boss.post(f"{COST}/{void_id}/void", headers=H).status_code == 200
    for key in ("bank-expense-001", "bank-expense-002"):
        bank = tx(db, client.id, amount=125, direction="out")
        body = item(client.id, operation_key=key, fin_transaction_id=bank)
        assert boss.post(COST, json=body, headers=H).status_code == 200
    subscription = item(None, kind="claude", operation_key="subscription-001")
    assert boss.post(COST, json=subscription, headers=H).status_code == 200
    bank = tx(db, None, amount=125, direction="out")
    body = {**subscription, "operation_key": "subscription-002", "fin_transaction_id": bank}
    assert boss.post(COST, json=body, headers=H).json() == {"error": "cost_link_required"}
    assert boss.get(REPORT).json()["subscription_minor"] == 125


def test_link_cost_requires_finance_and_matching_operation(boss, petr, db, gw):  # noqa: F811
    from test_admin_ai_keys import staff_user

    client, _ = make_client(db)
    other, _ = make_client(db)
    saved = boss.post(COST, json=item(client.id), headers=H).json()
    body = {"existing_cost_id": saved["id"], "fin_transaction_id": tx(db, other.id, amount=125, direction="out")}
    assert boss.post(COST, json=body, headers=H).json() == {"error": "cost_mismatch"}
    body["fin_transaction_id"] = tx(db, client.id, amount=125, direction="out")
    for user in (petr, staff_user(gw, db, sections=("clients",))):
        assert user.post(COST, json=body, headers=H).status_code == 403
    assert db.get(SiteCost, uuid.UUID(saved["id"])).fin_transaction_id is None
    assert boss.get(REPORT).json()["direct_minor"] == 125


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


@pytest.mark.parametrize("decision", ["cancel", "activate"])
def test_unissued_project_preserves_receipts_and_costs_without_contract_totals(boss, source, db, decision):  # noqa: F811
    card = prepare(boss, source)
    target = uuid.UUID(card["id"])
    move_contract(db, boss, target)
    assert boss.post(COST, json=item(target), headers=H).status_code == 200
    for status in ("pending", "cancelled" if decision == "cancel" else None):
        report = boss.get(ROOT + "/clients").json()
        summary = report["commerce"]
        b = summary["business"]
        details = boss.get(ROOT + "/clients/" + card["id"]).json()
        single = details["commerce"]
        row = next(r for r in report["items"] if r["id"] == card["id"])
        # Отметка о поступлении сохраняется. Сама по себе она не делает договор действующим.
        assert report["paid_now"] == 1
        assert row["payment"]["state"] == details["payment"]["state"] == "paid"
        assert single == row["commerce"]
        assert single["price_minor"] == 156000 and single["last_paid_on"] == DAY.isoformat()
        assert b["marked_minor"] == 156000 and b["marked_count"] == 1
        project = next(r for r in boss.get(ROOT + "/organizations").json()["projects"] if r["id"] == card["id"])
        result = site(boss.get(REPORT).json(), target)
        assert result["direct_minor"] == 125 and result["marked_minor"] == 156000
        if status:
            assert single["finance_status"] == "unissued" and single["domain_move"] == status
            assert single["paid_until"] is None and single["next_payment_on"] is None
            assert summary["paying"] == summary["mrr_minor"] == summary["expected_30d_minor"] == 0
            assert b["covered_today"] == 0 and b["estimated_month_minor"] is None and b["estimated_debt_minor"] is None
            assert project["mrr_minor"] is None and not project["active"] and not project["covered"]
            assert result["accrual_state"] == "unissued"
            assert result["accrued_minor"] is result["covered_minor"] is result["margin_minor"] is None
        else:
            assert "domain_move" not in single and single["finance_status"] == "paid"
            assert summary["paying"] == b["covered_today"] == 1 and summary["mrr_minor"] == 156000
            assert project["active"] and project["covered"] and project["mrr_minor"] == 156000
            assert result["accrued_minor"] == b["estimated_month_minor"] == 156000 // 31
        if status == "pending":
            response = decide(boss, source, card, action=decision)
            assert response.status_code == 200, response.text


def test_reopening_closed_records_resume_and_excludes_closed_days_from_both_reports(boss, db, monkeypatch):  # noqa: F811
    from echo_api.finance import payment_routes

    client, _ = contract(db, price=3100, at=ON)
    for day, state in ((5, "closed"), (12, "active")):
        at = datetime(2026, 12, day, tzinfo=payments.MSK)
        monkeypatch.setattr(payment_routes, "now", lambda at=at: at)
        reply = boss.post(f"{ROOT}/clients/{client.id}/status", json={"status": state}, headers=H)
        assert reply.status_code == 200, reply.text
    db.expire_all()
    events = db.scalars(select(ServicePackageEvent.action).where(
        ServicePackageEvent.client_id == client.id, ServicePackageEvent.action.in_(("close", "resume")))
        .order_by(ServicePackageEvent.created_at)).all()
    assert events == ["close", "resume"]
    row = site(boss.get(REPORT).json(), client.id)
    b = commerce.build(db, ON)[0]["business"]
    # С 1 по 4 и с 12 по 19 включительно. Дни с 5 по 11 исключены.
    assert row["accrued_minor"] == b["estimated_month_minor"] == b["estimated_debt_minor"] == 1200
    assert row["covered_minor"] == b["pause_missing"] == 0


@pytest.mark.parametrize("action", ["close", "resume", "site.on"])
def test_incomplete_earlier_month_blocks_current_accrual_in_both_reports(db, action):
    client, pkg = contract(db, price=3100, started=date(2026, 11, 1), months=2, at=ON)
    at = datetime(2026, 11, 20, tzinfo=payments.MSK)
    if action == "site.on":
        db.add(AuditLog(client_id=client.id, actor_role="client", action=action, created_at=at))
    else:
        db.add(ServicePackageEvent(client_id=client.id, package_id=pkg.id, action=action, created_at=at))
    client.status, client.status_changed_at = "active", datetime(2026, 11, 25, tzinfo=payments.MSK)
    db.commit()
    row = site(costs.profitability(db, START, ON, ON, False), client.id)
    b = commerce.build(db, ON)[0]["business"]
    assert row["accrual_state"] == "changed" and row["accrued_minor"] is None and row["margin_minor"] is None
    assert b["estimated_month_minor"] is None and b["estimated_debt_minor"] is None and b["pause_missing"] == 1


@pytest.mark.parametrize("reason", ["suspended", "site_off"])
def test_open_pause_counts_worked_days_once_in_overview_and_profitability(boss, db, reason):  # noqa: F811
    client, _ = contract(db, price=3100, months=2, at=ON)
    assert boss.post(COST, json=item(client.id), headers=H).status_code == 200
    db.add(ClientPayment(client_id=client.id, paid_on=START, amount_minor=400,
                         period_from=START, period_to=START.replace(day=4)))
    stop = datetime(2026, 12, 7, tzinfo=payments.MSK)
    if reason == "suspended":
        client.status = "suspended"
        client.status_changed_at = stop
    else:
        client.site_off_at = stop
    db.commit()
    for day, amount, covered in ((ON, 600, 400), (date(2027, 1, 2), 0, 0)):
        row = site(costs.profitability(db, day.replace(day=1), day, day, False), client.id)
        b = commerce.build(db, day)[0]["business"]
        assert row["accrual_state"] == "paused"
        assert row["accrued_minor"] == b["estimated_month_minor"] == amount
        assert row["covered_minor"] == covered and b["estimated_debt_minor"] == 200
        assert row["margin_minor"] == (475 if day == ON else None)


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


def test_historical_pause_before_closure_without_resume(boss, db, monkeypatch):  # noqa: F811
    from echo_api.finance import payment_routes

    client, _ = contract(db, price=3100, months=2, started=date(2026, 11, 1), at=ON)
    db.add(ClientPayment(client_id=client.id, amount_minor=3100, paid_on=date(2026, 11, 1),
                         period_from=date(2026, 11, 1), period_to=date(2026, 11, 30)))
    db.commit()
    for month, day, state in ((11, 20, "suspended"), (12, 2, "closed")):
        at = datetime(2026, month, day, tzinfo=payments.MSK)
        monkeypatch.setattr(payment_routes, "now", lambda at=at: at)
        response = boss.post(f"{ROOT}/clients/{client.id}/status", json={"status": state}, headers=H)
        assert response.status_code == 200, response.text
    past = site(boss.get(REPORT + "?month=2026-11").json(), client.id)
    assert past["accrual_state"] == "paused"
    assert past["accrued_minor"] == past["covered_minor"] == 3100 * 19 // 30
    current = site(boss.get(REPORT).json(), client.id)
    assert current["accrued_minor"] is None and current["covered_minor"] is None
    assert commerce.build(db, ON)[0]["business"]["estimated_month_minor"] is None


@pytest.mark.parametrize("missing", ["suspend", "close", "mismatch", "future"])
def test_historical_closure_requires_confirmed_pause_and_closure(db, missing):
    client, pkg = contract(db, price=3100, months=2, started=date(2026, 11, 1), at=ON)
    stop = datetime(2026, 11, 20, tzinfo=payments.MSK)
    close = datetime(2026, 12, 20 if missing == "future" else 2, tzinfo=payments.MSK)
    client.status, client.status_changed_at = "closed", close
    if missing == "mismatch":
        close += timedelta(hours=1)
    for action, at in (("suspend", stop), ("close", close)):
        if action != missing:
            db.add(ServicePackageEvent(client_id=client.id, package_id=pkg.id, action=action, created_at=at))
    db.commit()
    report = costs.profitability(db, date(2026, 11, 1), date(2026, 11, 30), ON, False)
    past = site(report, client.id)
    assert past["accrual_state"] == "paused"
    assert past["accrued_minor"] is None and past["covered_minor"] is None


def test_historical_pause_continues_through_closure_until_resume(boss, db, monkeypatch):  # noqa: F811
    from echo_api.finance import payment_routes

    client, _ = contract(db, price=3100, months=2, started=date(2026, 11, 1), at=ON)
    for month, day, state in ((11, 29, "suspended"), (12, 1, "closed"), (12, 3, "active")):
        at = datetime(2026, month, day, tzinfo=payments.MSK)
        monkeypatch.setattr(payment_routes, "now", lambda at=at: at)
        response = boss.post(f"{ROOT}/clients/{client.id}/status", json={"status": state}, headers=H)
        assert response.status_code == 200, response.text
    past = site(boss.get(REPORT + "?month=2026-11").json(), client.id)
    assert past["accrual_state"] == "paused" and past["accrued_minor"] == 3100 * 28 // 30
    assert past["covered_minor"] == 0
    current = site(boss.get(REPORT).json(), client.id)
    assert current["accrual_state"] == "estimated" and current["accrued_minor"] == 1700


def test_historical_site_pause_before_later_resume_and_replacement(boss, db):  # noqa: F811
    client, old = contract(db, price=3100, months=3, started=date(2026, 11, 1), at=ON)
    assert boss.post(COST, json=item(client.id), headers=H).status_code == 200
    for action, day in (("site.off", date(2026, 11, 29)), ("site.on", date(2026, 12, 3))):
        db.add(AuditLog(client_id=client.id, actor_role="client", action=action,
                        created_at=datetime.combine(day, datetime.min.time(), tzinfo=payments.MSK)))
    db.commit()
    past = site(boss.get(REPORT + "?month=2026-11").json(), client.id)
    # Возобновление 3 декабря уже известно. В ноябре отработано 28 из 30 дней.
    assert past["accrual_state"] == "paused" and past["accrued_minor"] == 3100 * 28 // 30
    assert past["covered_minor"] == 0
    row = site(boss.get(REPORT).json(), client.id)
    assert row["accrued_minor"] == 1700 and row["covered_minor"] == 0 and row["margin_minor"] == 1575
    sp.assign(db, client.id, None, old.plan_id, ON.replace(day=10), price_minor=6200, at=ON)
    old.closed_at = datetime(2026, 12, 10, tzinfo=payments.MSK)
    db.commit()
    row = site(boss.get(REPORT).json(), client.id)
    assert row["accrual_state"] == "changed" and row["direct_minor"] == 125
    assert row["accrued_minor"] is None and row["covered_minor"] is None and row["margin_minor"] is None


@pytest.mark.parametrize("bank_first", [False, True])
@pytest.mark.parametrize("gap", [-3, -2, -1, 1, 2, 3])
def test_nearby_statement_requires_separate_cost_confirmation(boss, db, bank_first, gap):  # noqa: F811
    client, _ = make_client(db)
    bank = tx(db, client.id, amount=125, direction="out")
    db.get(FinTransaction, uuid.UUID(bank)).occurred_on = START
    db.commit()
    document = item(client.id, occurred_on=(START - timedelta(days=gap)).isoformat())
    statement = item(client.id, occurred_on="2026-12-01", operation_key="nearby-debit", fin_transaction_id=bank)
    first, second = (statement, document) if bank_first else (document, statement)
    assert boss.post(COST, json=first, headers=H).status_code == 200
    blocked = boss.post(COST, json=second, headers=H)
    assert blocked.status_code == 409 and blocked.json() == {"error": "similar_cost"}
    assert db.scalar(select(func.count()).select_from(SiteCost)) == 1
    assert boss.post(COST, json={**second, "confirm_similar": True}, headers=H).status_code == 200
    assert db.scalar(select(func.count()).select_from(SiteCost)) == 2


@pytest.mark.parametrize("bank_first", [False, True])
@pytest.mark.parametrize("gap", [-4, 4])
def test_no_warning_four_days_apart(boss, db, bank_first, gap):  # noqa: F811
    client, _ = make_client(db)
    bank = tx(db, client.id, amount=125, direction="out")
    document = item(client.id, occurred_on=(date(2026, 12, 2) - timedelta(days=gap)).isoformat())
    statement = item(client.id, operation_key="distinct-debit", fin_transaction_id=bank)
    for body in ((statement, document) if bank_first else (document, statement)):
        assert boss.post(COST, json=body, headers=H).status_code == 200


def test_same_day_link_takes_priority_over_nearby_document(boss, db):  # noqa: F811
    client, _ = make_client(db)
    nearby = item(client.id, occurred_on="2026-12-01", operation_key="earlier")
    earlier = boss.post(COST, json=nearby, headers=H).json()
    assert boss.post(COST, json=item(client.id), headers=H).status_code == 200
    bank = tx(db, client.id, amount=125, direction="out")
    statement = item(client.id, operation_key="same-day-debit", fin_transaction_id=bank, confirm_similar=True)
    assert boss.post(COST, json=statement, headers=H).json() == {"error": "cost_link_required"}
    wrong = {"existing_cost_id": earlier["id"], "fin_transaction_id": bank}
    assert boss.post(COST, json=wrong, headers=H).json() == {"error": "cost_mismatch"}


@pytest.mark.parametrize("bank_first", [False, True])
@pytest.mark.parametrize("doc_day, debit_day", [(1, 2), (4, 7), (7, 4)])
def test_shared_nearby_warning_ignores_voided_cost(boss, db, bank_first, doc_day, debit_day):  # noqa: F811
    bank = tx(db, None, amount=125, direction="out")
    db.get(FinTransaction, uuid.UUID(bank)).occurred_on = START.replace(day=debit_day)
    db.commit()
    document = item(None, kind="claude", occurred_on=START.replace(day=doc_day).isoformat())
    statement = item(None, kind="claude", occurred_on=START.replace(day=debit_day).isoformat(),
                     operation_key="shared-debit", fin_transaction_id=bank)
    first, second = (statement, document) if bank_first else (document, statement)
    saved = boss.post(COST, json=first, headers=H).json()
    blocked = boss.post(COST, json=second, headers=H)
    assert blocked.status_code == 409 and blocked.json() == {"error": "similar_cost"}
    assert boss.post(f"{COST}/{saved['id']}/void", headers=H).status_code == 200
    assert boss.post(COST, json=second, headers=H).status_code == 200
    assert boss.get(REPORT).json()["subscription_minor"] == 125


@pytest.mark.parametrize("resumed", [False, True])
def test_closure_next_month_without_confirmed_open_pause(boss, db, monkeypatch, resumed):  # noqa: F811
    """После возобновления старая пауза не подтверждает остановку до закрытия (#1126)."""
    from echo_api.finance import payment_routes

    client, _ = contract(db, price=3100, months=2, started=date(2026, 11, 1), at=ON)
    changes = [(11, 10, "suspended"), (11, 15, "active")] if resumed else []
    for month, day, state in [*changes, (12, 2, "closed")]:
        at = datetime(2026, month, day, tzinfo=payments.MSK)
        monkeypatch.setattr(payment_routes, "now", lambda at=at: at)
        response = boss.post(f"{ROOT}/clients/{client.id}/status", json={"status": state}, headers=H)
        assert response.status_code == 200, response.text
    past = site(boss.get(REPORT + "?month=2026-11").json(), client.id)
    assert past["accrual_state"] == "paused"
    assert past["accrued_minor"] is None and past["covered_minor"] is None
