"""Организации нужны для отчетов. Подтверждение связи не меняет права, договоры или платежи."""
import uuid
from datetime import timedelta

import pytest
from helpers import ORIGIN
from sqlalchemy import select, text
from test_admin_ai_keys import staff_user
from test_client_payments import boss, petr  # noqa: F401
from test_finance_commerce import ON, PRICE, paid, setup

from echo_api.finance import commerce, finance_db, payments
from echo_api.finance.models import ClientPayment
from echo_api.finance.org_models import OrganizationLink
from echo_api.models import Membership, PlatformAuditLog, ServicePackage, Site

H = {"Origin": ORIGIN}
URL = "/api/admin/finance/organizations"


@pytest.fixture(autouse=True)
def day(monkeypatch):
    monkeypatch.setattr(payments, "today", lambda: ON)


def create(web, label):
    response = web.post(URL, headers=H, json={"label": label})
    assert response.status_code == 201, response.text
    return next(o["id"] for o in response.json()["organizations"] if o["label"] == label)


def change(web, client, org, expected=None, confirmed=True):
    return web.put(f"{URL}/projects/{client.id}", headers=H, json={
        "organization_id": org, "expected_link_id": expected, "confirmed": confirmed})


def at(web, client):
    return next(p for p in web.get(URL).json()["projects"] if p["id"] == str(client.id))


def rename(web, group, label, version):
    return web.put(f"{URL}/{group}", headers=H, json={"label": label, "expected_version": version})


def org(web, group):
    return next(row for row in web.get(URL).json()["organizations"] if row["id"] == group)


def snapshot(db):
    return (set(db.execute(select(Membership.client_id, Membership.user_id, Membership.role))),
            set(db.execute(select(ServicePackage.client_id, ServicePackage.id, ServicePackage.price_minor,
                                  ServicePackage.started_on, ServicePackage.closed_at))),
            set(db.execute(select(ClientPayment.id, ClientPayment.client_id, ClientPayment.amount_minor,
                                  ClientPayment.voided_at))))


def test_organization_label_accepts_full_russian_alphabet(boss):  # noqa: F811
    label = "\u0401лки зел\u0451ные"
    group = create(boss, label)
    assert org(boss, group)["label"] == label
    assert boss.post(URL, headers=H, json={"label": label.lower()}).status_code == 409


def test_confirmed_companies_unassigned_and_commercial_totals(boss, db):  # noqa: F811
    a, _ = setup(db, at=ON)
    b, _ = setup(db, at=ON)
    c, _ = setup(db, price=None, at=ON)
    unpaid, _ = setup(db, at=ON)
    for client in (a, b, c):
        paid(db, client, ON.replace(day=1), ON)
    # Совпадение домена и пользователя не объединяет сайты.
    user = db.scalar(select(Membership.user_id).where(Membership.client_id == a.id))
    db.add(Membership(client_id=b.id, user_id=user, role="member"))
    db.add_all([Site(client_id=p.id, url="https://same.example") for p in (a, b)])
    a.contact_name = "Скрытый контакт"
    db.commit()
    before = snapshot(db)
    group = create(boss, "Кедр")
    assert "Скрытый контакт" not in boss.get(URL).text
    business = commerce.build(db, ON)[0]["business"]
    assert (business["paid_organizations"], business["covered_without_organization"]) == (0, 3)
    assert change(boss, a, group, confirmed=False).status_code == 422
    assert at(boss, a)["organization_id"] is None
    assert change(boss, a, group).status_code == 200
    assert at(boss, b)["organization_id"] is None
    for client in (b, unpaid):
        assert change(boss, client, group).status_code == 200
    summary = commerce.build(db, ON)[0]
    business = summary["business"]
    assert (business["paid_organizations"], business["covered_today"],
            business["covered_without_organization"]) == (1, 3, 1)
    assert summary["mrr_minor"] == 3 * PRICE
    assert "business" not in commerce.build(db, ON, [a.id])[0]
    [row] = boss.get(URL).json()["organizations"]
    assert (row["sites"], row["covered_today"], row["mrr_minor"], row["price_missing"]) == (3, 2, 3 * PRICE, 0)
    assert change(boss, c, group).status_code == 200
    [row] = boss.get(URL).json()["organizations"]
    assert (row["sites"], row["covered_today"], row["mrr_minor"], row["price_missing"]) == (4, 3, 3 * PRICE, 1)
    assert before == snapshot(db)


def test_move_and_unlink_keep_intervals_and_reject_stale_tab(boss, db):  # noqa: F811
    client, _ = setup(db, at=ON)
    paid(db, client, ON.replace(day=1), ON)
    first, second = create(boss, "Маяк"), create(boss, "Кедр")
    before = snapshot(db)
    assert change(boss, client, first).status_code == 200
    link = at(boss, client)["link_id"]
    assert change(boss, client, second).json() == {"error": "organization_changed"}
    assert change(boss, client, str(uuid.uuid4()), link).status_code == 404
    assert at(boss, client)["organization_id"] == first
    response = change(boss, client, second, link)
    assert response.status_code == 200, response.text
    current, old = response.json()["history"]
    assert old["organization_id"] == first and current["organization_id"] == second
    assert current["ended_at"] is None and old["ended_at"] == current["started_at"]
    assert change(boss, client, None, link).status_code == 409
    latest = at(boss, client)["link_id"]
    result = change(boss, client, None, latest).json()
    assert len(result["history"]) == 2 and all(r["ended_at"] for r in result["history"])
    assert at(boss, client)["organization_id"] is None
    assert snapshot(db) == before
    assert commerce.build(db, ON)[0]["business"]["covered_without_organization"] == 1
    actions = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action.like("organization.%"))
                         .order_by(PlatformAuditLog.id)).all()
    assert [a.action for a in actions] == ["organization.create"] * 2 + ["organization.link", "organization.unlink"] * 2
    assert all(a.actor_user_id and not a.detail for a in actions)


def test_internal_deleted_paused_and_future_do_not_count_as_paying(boss, db):  # noqa: F811
    org = create(boss, "Восток")
    inner, _ = setup(db, at=ON)
    gone, _ = setup(db, at=ON)
    inner.internal, gone.status = True, "deleted"
    db.commit()
    for c in (inner, gone):
        assert change(boss, c, org).status_code == 404
        assert str(c.id) not in boss.get(URL).text
    paused, _ = setup(db, at=ON)
    future, _ = setup(db, started=ON + timedelta(days=1), at=ON)
    paused.status = "suspended"
    for c in (paused, future):
        paid(db, c, ON.replace(day=1), ON + timedelta(days=20))
        assert change(boss, c, org).status_code == 200
    [row] = boss.get(URL).json()["organizations"]
    assert (row["covered_today"], row["mrr_minor"], row["price_missing"]) == (0, None, 0)
    assert commerce.build(db, ON)[0]["business"]["paid_organizations"] == 0


def test_restricted_to_finance_and_fresh_changes(boss, petr, db, gw):  # noqa: F811
    client, _ = setup(db, at=ON)
    group = create(boss, "Лес")
    worker = staff_user(gw, db, sections=("clients",))
    for denied in (petr, worker):
        response = denied.get(URL)
        assert response.status_code == 403 and "Лес" not in response.text
        assert denied.post(URL, json={"label": "Новая"}, headers=H).status_code == 403
        assert rename(denied, group, "Новая", org(boss, group)["version"]).status_code == 403
        assert change(denied, client, group).status_code == 403
    db.execute(text("UPDATE user_session SET created_at = now() - interval '20 minutes'"))
    db.commit()
    assert boss.get(URL).status_code == 200
    assert change(boss, client, group).json() == {"error": "reauth_required"}
    assert boss.post(URL, json={"label": "Новая"}, headers=H).json() == {"error": "reauth_required"}
    assert rename(boss, group, "Новая", org(boss, group)["version"]).json() == {"error": "reauth_required"}


def test_rename_checks_version_preserves_links_and_does_not_log_labels(boss, db):  # noqa: F811
    client, _ = setup(db, at=ON)
    group = create(boss, "Кедр")
    assert change(boss, client, group).status_code == 200
    before = snapshot(db)
    link = at(boss, client)["link_id"]
    version = org(boss, group)["version"]
    assert version is not None
    result = rename(boss, group, "Осина", version)
    assert result.status_code == 200, result.text
    [item] = result.json()["organizations"]
    assert item["label"] == "Осина" and item["version"] != version
    assert at(boss, client)["link_id"] == link
    assert snapshot(db) == before
    assert rename(boss, group, "Липа", version).json() == {"error": "organization_label_changed"}
    assert rename(boss, group, "Кедр", item["version"]).status_code == 200
    # Даже возврат к прежней метке не делает версию старой вкладки действительной.
    assert rename(boss, group, "Липа", version).status_code == 409
    events = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "organization.rename")).all()
    assert len(events) == 2 and all(not event.detail and event.object_id == group for event in events)
    assert all("Кедр" not in str(event.detail) and "Осина" not in str(event.detail) for event in events)


def test_finance_staff_can_rename(boss, db, gw):  # noqa: F811
    group = create(boss, "Кедр")
    worker = staff_user(gw, db, sections=("finance",))
    version = org(worker, group)["version"]
    response = rename(worker, group, "Осина", version)
    assert response.status_code == 200, response.text
    assert org(worker, group)["label"] == "Осина"


def test_rename_validates_label_and_uniqueness(boss):  # noqa: F811
    first, second = create(boss, "Кедр"), create(boss, "Осина")
    version = org(boss, first)["version"]
    assert rename(boss, first, "https://example.ru", version).status_code == 422
    assert rename(boss, first, " ОСИНА ", version).json() == {"error": "organization_exists"}
    assert org(boss, first)["label"] == "Кедр"
    assert org(boss, second)["label"] == "Осина"
    assert boss.put(f"{URL}/{first}", headers=H, json={"label": "Липа"}).status_code == 422
    assert rename(boss, str(uuid.uuid4()), "Липа", None).status_code == 404


def test_label_does_not_accept_contact_fields_or_duplicate_case(boss):  # noqa: F811
    for raw in (" ", "a@b.ru", "Кедр 89115555555", "https://example.ru", "Кедр\nГруппа", "К" * 49):
        assert boss.post(URL, headers=H, json={"label": raw}).status_code == 422
    assert boss.post(URL, headers=H, json={"label": "Кедр", "phone": "123"}).status_code == 422
    create(boss, "Кедр")
    assert boss.post(URL, headers=H, json={"label": " кЕДР "}).json() == {"error": "organization_exists"}


def test_deletion_removes_only_own_links(boss, db):  # noqa: F811
    org = create(boss, "Осина")
    one, _ = setup(db, at=ON)
    two, _ = setup(db, at=ON)
    for c in (one, two):
        assert change(boss, c, org).status_code == 200
    assert finance_db.client_has_finance_records(db, one.id)
    assert finance_db.client_deletion_counts(db, one.id)["finance.organization_link"] == 1
    assert finance_db.delete_client_links(db, one.id)["finance.organization_link"] == 1
    db.flush()
    assert list(db.scalars(select(OrganizationLink.client_id))) == [two.id]
