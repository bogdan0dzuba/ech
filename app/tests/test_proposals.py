import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import sign_in
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from test_admin_team import age, login_as, user
from test_audit_leads import H, make_lead, row
from test_audit_leads import boss as boss

from echo_api import audit_checks, audit_leads, proposals, service_package
from echo_api.main import app
from echo_api.models import Client, PlatformAuditLog
from echo_api.proposals import AuditProposal

PHONE = "+79990000001"
CONTENT = {
    "package": "Сопровождение сайта",
    "prerequisites": "Согласовать темы и открыть чтение счетчика.",
    "validity": "14 дней после утверждения",
    "conclusion": "Предлагаем начать с устранения ошибок на главной.",
    "terms": "Работы согласуем перед началом.",
    "duration": "30 дней",
    "scope": "Проверка и подготовка трех рекомендаций.",
    "price": "25 000 рублей",
    "first_month_plan": "Проверяем страницы, согласуем изменения и повторяем диагностику.",
}


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("ECHO_SALES_WORKSPACE", "on")


def report(db, *, kind="phone", status="in_work", days=1, client=None):
    contact = PHONE if kind == "phone" else "@example_test"
    rid = make_lead(db, "example.net", kind=kind, value=contact, status=status, days=days, client=client)
    audit = row(db, rid)
    audit.checked_at = datetime(2026, 12, 10, 10, 30, tzinfo=UTC)
    audit.url = "https://example.net/private-parameter"
    audit.result = {
        "checks": [
            {"id": "robots", "status": "problem", "title": "Сырой заголовок", "summary": PHONE},
            {"id": "geo_structured_data", "status": "ok", "summary": "admin-private@example.net"},
            {"id": "geo_contacts", "status": "ok", "summary": "лишние контакты"},
        ],
        "pages": {"status": "ok", "checked": 3, "issues": [{"pages": ["/private-parameter"]}]},
        "internal_note": "Служебное примечание",
    }
    db.commit()
    return rid


def path(rid):
    return f"/api/admin/audit-leads/{rid}/proposals"


def create(boss, rid, content=CONTENT):
    stamp = boss.get(path(rid)).json()["lead_at"]
    response = boss.post(path(rid), json={**content, "expected_lead_at": stamp}, headers=H)
    assert response.status_code == 201, response.text
    return response.json()


def test_snapshot_and_manual_approval_without_contact_or_raw_audit(boss, db, enabled, monkeypatch):
    rid = report(db)
    original = boss.get(path(rid))
    assert original.status_code == 200 and original.headers["cache-control"] == "no-store"
    body = original.json()
    assert body["enabled"] and not body["items"]
    source = body["source"]
    assert source["site"] == "example.net" and source["page_sample"] == 3
    assert source["checked_at"].startswith("2026-12-10")
    assert {"area": "search", "title": "Правила для поисковых роботов", "status": "problem",
            "summary": "Файл robots.txt"} in source["findings"]
    assert any(item["area"] == "ai" and item["status"] == "ok" for item in source["findings"])

    draft = create(boss, rid)
    assert draft["status"] == "draft" and draft["version"] == 1
    assert draft["created_at"] and draft["author"] and draft["approved_at"] is None
    assert draft["content"] == CONTENT and draft["source"] == source
    approve_path = f"{path(rid)}/{draft['id']}/approve"
    stamp = datetime.now(service_package.MSK)
    monkeypatch.setattr(proposals, "now", lambda: stamp)
    confirmed = boss.post(approve_path, headers=H)
    assert confirmed.status_code == 200
    approved = confirmed.json()
    assert approved["created_at"] == draft["created_at"]
    assert approved["approved_at"] == stamp.astimezone(UTC).isoformat()
    assert approved["status"] == "approved" and approved["approved_at"] and approved["approved_by"]
    assert boss.post(approve_path, headers=H).json() == approved
    assert boss.post(f"{path(report(db))}/{draft['id']}/approve", headers=H).status_code == 404

    second = create(boss, rid, {**CONTENT, "price": "27 000 рублей"})
    assert second["version"] == 2 and second["status"] == "draft"
    versions = boss.get(path(rid))
    assert versions.json()["items"] == [second, approved]
    for r in (original, confirmed, versions):
        for secret in (PHONE, "admin-private", "private-parameter", "лишние контакты", "Служебное примечание"):
            assert secret not in r.text
    actions = list(db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action.like("audit_proposal.%"))
                              .order_by(PlatformAuditLog.id)))
    assert [entry.action for entry in actions] == ["audit_proposal.create", "audit_proposal.approve",
                                                   "audit_proposal.create"]
    assert all(set(entry.detail) == {"report_id", "version"} for entry in actions)
    with pytest.raises(DBAPIError, match="Недопустимое изменение версии предложения"):
        db.execute(text("UPDATE audit_proposal SET author = 'Другое имя' WHERE id = :id"),
                   {"id": uuid.UUID(approved["id"])})
    db.rollback()


def test_approval_works_in_old_session(boss, db, enabled):
    rid = report(db)
    age(db, minutes=11)
    draft = create(boss, rid)
    approve = f"{path(rid)}/{draft['id']}/approve"
    assert boss.get(path(rid)).json()["items"] == [draft]
    approvals = select(func.count()).select_from(PlatformAuditLog).where(
        PlatformAuditLog.action == "audit_proposal.approve",
    )
    assert db.scalar(approvals) == 0
    approved = boss.post(approve, headers=H)
    assert approved.status_code == 200 and approved.json()["approved_by"] == draft["author"]
    assert db.scalar(approvals) == 1


def test_source_uses_saved_diagnostics_and_versions_keep_their_snapshot(boss, db, enabled):
    rid = report(db)
    audit = row(db, rid)
    audit.result = audit_checks.build(
        {"status": "ok", "robots": {"status": "ok", "exists": True, "blocks_all": True}},
        {"status": "ok", "pages": [
            {"url": "https://example.net/private-parameter", "status": 200, "title": "Проверка"},
        ]},
    )
    db.commit()
    draft = create(boss, rid)
    compare = {finding["title"]: finding["status"] for finding in draft["source"]["findings"]}
    assert compare["Правила для поисковых роботов"] == "problem"
    assert compare["Разрешение индексировать главную"] == "no_data"
    assert draft["source"]["page_sample"] == 1
    assert "private-parameter" not in str(draft["source"])
    approve_path = f"{path(rid)}/{draft['id']}/approve"
    approved = boss.post(approve_path, headers=H).json()
    assert approved["status"] == "approved"

    row(db, rid).result = audit_checks.build(
        {"status": "ok", "robots": {"status": "ok", "exists": True, "blocks_all": False}},
    )
    db.commit()
    listed = boss.get(path(rid)).json()
    assert next(finding for finding in listed["source"]["findings"]
                if finding["title"] == "Правила для поисковых роботов")["status"] == "ok"
    assert listed["source"]["page_sample"] is None
    assert listed["items"] == [approved]


def test_new_lead_on_same_report_drops_old_proposals_and_rejects_stale_save(boss, db, enabled):
    rid = report(db)
    original = boss.get(path(rid)).json()["lead_at"]
    assert boss.post(path(rid), json=CONTENT, headers=H).status_code == 422
    old = create(boss, rid)
    row(db, rid).lead_at = datetime.now(UTC)
    db.commit()
    # Триггер 0101 стирает историю предыдущего контакта. Идентификатор новой
    # версии уникален, хотя нумерация для новой заявки на том же отчете начинается заново.
    assert db.get(AuditProposal, uuid.UUID(old["id"])) is None
    stale = boss.post(path(rid), json={**CONTENT, "expected_lead_at": original}, headers=H)
    assert stale.status_code == 409 and stale.json() == {"error": "lead_changed"}
    assert boss.get(path(rid)).json()["items"] == []
    fresh = create(boss, rid)
    assert boss.post(f"{path(rid)}/{old['id']}/approve", headers=H).status_code == 404
    assert boss.get(path(rid)).json()["items"] == [fresh]
    assert fresh["content"] == CONTENT and fresh["version"] == 1 and fresh["id"] != old["id"]


def test_proposals_off_and_validation(boss, db, monkeypatch):
    monkeypatch.delenv("ECHO_SALES_WORKSPACE", raising=False)
    rid = report(db)
    response = boss.get(path(rid))
    assert response.status_code == 200 and response.json()["enabled"] is False
    disabled = boss.post(path(rid), json={**CONTENT, "expected_lead_at": "previous"}, headers=H)
    assert disabled.json() == {"error": "proposals_disabled"}
    assert db.scalar(select(func.count()).select_from(AuditProposal)) == 0

    monkeypatch.setenv("ECHO_SALES_WORKSPACE", "on")
    response_stamp = response.json()["lead_at"]
    for invalid in (
        {**CONTENT, "prerequisites": PHONE}, {**CONTENT, "package": ""}, {**CONTENT, "validity": " "},
        {**CONTENT, "terms": "   "}, {**CONTENT, "price": "x" * 121},
        {**CONTENT, "note": "Служебные заметки"}, {**CONTENT, "terms": f"Телефон {PHONE}"},
    ):
        response = boss.post(path(rid), json={**invalid, "expected_lead_at": response_stamp}, headers=H)
        assert response.status_code == 422 and response.json() == {"error": "invalid_request"}
    assert db.scalar(select(func.count()).select_from(AuditProposal)) == 0
    draft = create(boss, rid)

    monkeypatch.setenv("ECHO_SALES_WORKSPACE", "off")
    assert boss.get(path(rid)).json()["items"] == []
    assert boss.post(f"{path(rid)}/{draft['id']}/approve", headers=H).json() == {"error": "proposals_disabled"}


def test_contacts_in_proposal_fields_are_rejected_without_logging_payload(boss, db, enabled):
    rid = report(db)
    uri = path(rid)
    stamp = boss.get(uri).json()["lead_at"]
    contacts = (
        "(999) 000-00-01", "999 000 00 01", "9990000001", "8 (999) 000-00-01", "+7 999 000 00 01",
        "999\u00a0000‑00‑01", "999\u200b0000001", "vk.com/manager", "https://m.VK.ru/manager",
        "t.me/manager", "wa.me/79990000001", "manager@example.org", "@manager", "ivan at mail dot ru",
        "ivan [at] mail [dot] ru", "иван (собака) почта (точка) ру", "t . me/ivan", "вк: ivan",
        "telegram: ivan", "ivan(a)mail.ru", "99 90 00 00 01",
        "девять девять девять девять девять девять девять девять девять девять",
    )
    for index, value in enumerate(contacts):
        field = list(CONTENT)[index % len(CONTENT)]
        payload = {**CONTENT, field: f"Связь {value}", "expected_lead_at": stamp}
        response = boss.post(uri, json=payload, headers=H)
        assert (response.status_code, response.json()) == (422, {"error": "invalid_request"}), field
    # Пять пар цифр в расписании не отличить от номера. Проверяем и формат из подсказки кабинета.
    schedule = {**CONTENT, "terms": "19.12 10.30 11.45", "expected_lead_at": stamp}
    response = boss.post(uri, json=schedule, headers=H)
    assert (response.status_code, response.json()) == (422, {"error": "invalid_request"})
    assert not db.scalar(select(AuditProposal.id))
    assert not db.scalar(select(PlatformAuditLog.id).where(PlatformAuditLog.action == "audit_proposal.create"))
    clean = {
        **CONTENT, "price": "1 250 000 рублей", "validity": "До 30.12.2026", "duration": "30 дней",
        "terms": "19 декабря с 10:30 до 11:45",
    }
    assert create(boss, rid, clean)["content"] == clean


@pytest.mark.parametrize(("contact", "author"), [
    ("vk.com/manager", "(999) 000-00-01"),
    ("telegram: manager", "manager@example.org"),
    ("Договор № 1234567890", "ИНН 7701234567"),
])
def test_previously_saved_contacts_are_not_returned_or_approved(boss, db, enabled, contact, author):
    rid = report(db)
    uri = path(rid)
    source = boss.get(uri).json()["source"]
    first = AuditProposal(audit_report_id=rid, version=1, source=source, author="Сотрудник",
                          content={**CONTENT, "terms": f"Связь через {contact}"})
    second = AuditProposal(audit_report_id=rid, version=2, source=source, author=author,
                           content=CONTENT, approved_at=datetime.now(UTC), approved_by="Сотрудник")
    db.add_all([first, second])
    db.commit()
    listed = boss.get(uri).json()
    assert listed["items"] == [] and listed["hidden_versions"] == [2, 1]
    for private in (contact, author, first.author, second.approved_by, str(first.id), str(second.id),
                    first.content["terms"], second.content["conclusion"]):
        assert private not in str(listed)
    for version in (first, second):
        assert boss.post(f"{uri}/{version.id}/approve", headers=H).status_code == 404
    assert not first.approved_at
    saved = create(boss, rid)
    listed = boss.get(uri).json()
    assert saved["version"] == 3 and listed["items"] == [saved] and listed["hidden_versions"] == [2, 1]
    for private in (contact, author, str(first.id), str(second.id)):
        assert private not in str(listed)


def test_proposal_routes_require_leads_permission(boss, db, gw, enabled):
    rid = report(db)
    draft = create(boss, rid)
    uri = path(rid)
    approve = f"{uri}/{draft['id']}/approve"
    anonymous = TestClient(app, follow_redirects=False)
    client, _ = login_as(gw, "5231", "testclient")
    manager, _ = login_as(gw, "5232", "testmanager")
    assert boss.post("/api/admin/admins", json={"login": "testmanager"}, headers=H).status_code < 300
    sign_in(manager)  # выдача роли закрыла прежний сеанс
    for session, error in ((anonymous, "unauthorized"), (client, "admin_only"), (manager, "section_closed")):
        assert session.get(uri).json() == {"error": error}
        assert session.post(uri, json={**CONTENT, "expected_lead_at": "previous"}, headers=H).json() == {"error": error}
        assert session.post(approve, headers=H).json() == {"error": error}

    manager_id = user(db, "testmanager").id
    sections = boss.put(f"/api/admin/admins/{manager_id}/sections", json={"sections": ["leads"]}, headers=H)
    assert sections.status_code == 200
    assert manager.get(uri).status_code == 200
    assert manager.post(approve, headers=H).status_code == 200


def test_ineligible_lead_revocation_and_expiry(boss, db, enabled):
    for rid in (report(db, kind="telegram"), report(db, status="new"), report(db, days=366)):
        assert boss.get(path(rid)).status_code in (404, 409)
        response = boss.post(path(rid), json={**CONTENT, "expected_lead_at": "previous"}, headers=H)
        assert response.status_code in (404, 409)

    client = Client(name="Тестовый клиент", slug="proposal-revocation-example")
    db.add(client)
    db.commit()
    retained = report(db, client=client.id)
    uncoupled = report(db)
    expired = report(db)
    for rid in (retained, uncoupled, expired):
        create(boss, rid)
    for rid in (retained, uncoupled):
        payload = {"reason": "revocation", "expected_lead_at": boss.get(path(rid)).json()["lead_at"]}
        response = boss.post(f"/api/admin/audit-leads/{rid}/erase", json=payload, headers=H)
        assert response.status_code == 200
        assert boss.get(path(rid)).status_code == 404
    assert row(db, retained).lead_at is None and row(db, uncoupled) is None

    row(db, expired).lead_at = datetime.now(UTC) - timedelta(days=366)
    db.commit()
    assert boss.get(path(expired)).status_code == 404
    audit_leads.purge_expired(db)
    assert row(db, expired).lead_at is None
    assert db.scalar(select(func.count()).select_from(AuditProposal)) == 0


def test_version_times_are_utc_when_database_uses_moscow(boss, db, enabled):
    """Время версии в списке не зависит от часового пояса соединения (Issue #1126, М34)."""
    rid = report(db)
    draft = create(boss, rid)
    approved = boss.post(f"{path(rid)}/{draft['id']}/approve", headers=H)
    assert approved.status_code == 200
    db.expire_all()
    db.execute(text("SET LOCAL TIME ZONE 'Europe/Moscow'"))
    saved = db.get(AuditProposal, uuid.UUID(draft["id"]))
    assert saved.created_at.utcoffset() == saved.approved_at.utcoffset() == timedelta(hours=3)
    (version,) = proposals.list_versions(db, rid, enabled=True)["items"]
    assert version["created_at"] == saved.created_at.astimezone(UTC).isoformat()
    assert version["approved_at"] == saved.approved_at.astimezone(UTC).isoformat()


@pytest.mark.parametrize("prefix", ["", ".", "-", pytest.param("а." * 1470, id="dots"),
                                    pytest.param("а-" * 1470, id="dashes")])
def test_contact_after_long_name_is_still_hidden(prefix):
    assert not proposals._has_contact(prefix + "пример текста")
    assert proposals._has_contact(prefix + "пример (a) example dot org")
    assert proposals._has_contact(prefix + "пример (a) example.org")
