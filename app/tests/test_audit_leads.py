"""Заявки бесплатного аудита (Issue #202): срок хранения 365 дней, удаление по отзыву, экран заявок, версия согласия.

Инварианты:
- заявка старше 365 дней обнуляется целиком (контакт, согласие, статус), свежая и привязанная к клиенту не страдают;
- удаление по отзыву убирает отчет без клиента целиком, у привязанного только заявку; по контакту находит все заявки;
- значение контакта не попадает ни в список, ни в platform_audit_log, ни в журнал приложения: только по явному показу;
- включить сбор контактов можно только суперадмину, при ключе шифрования, работающей очистке и
  полном списке подтверждений; выключить можно сразу; запись в platform_audit_log на каждое действие.
"""
import hashlib
import logging
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text
from test_admin_team import actions, login_as
from test_audit_api import Prober, lead, start  # noqa: F401  (вспомогательные для публичной части)

from echo_api import admin_leads_routes, audit_leads, audit_pdf, audit_retention, audit_service, crypto
from echo_api.main import app
from echo_api.models import AuditReport, Client, PlatformAuditLog, PlatformSetting

H = {"Origin": ORIGIN}
ALL = list(audit_leads.CHECKLIST_KEYS)
LEAD_ACTIONS = (("contact", {}), ("pdf", {}), ("status", {"status": "in_work"}), ("erase", {}))


def make_lead(db, host="a-site.ru", kind="telegram", value="@ivan_seo", days=1, status="new", client=None,
              version="2026-12-10"):
    rid = uuid.uuid4()
    db.add(AuditReport(
        id=rid, key_sha256=hashlib.sha256(str(rid).encode()).hexdigest(), host=host, url="https://" + host,
        status="done", contact_kind=kind, contact_enc=crypto.encrypt(value, rid, "audit", "contact"),
        consent_version=version, lead_at=datetime.now(UTC) - timedelta(days=days), lead_status=status,
        client_id=client))
    db.commit()
    return rid


def row(db, rid):
    db.expire_all()
    return db.get(AuditReport, rid)


def action_body(db, rid, **fields):
    return {"expected_lead_at": row(db, rid).lead_at.isoformat(), **fields}


def log_rows(db, prefix="audit_"):
    db.expire_all()
    return [r for r in db.scalars(select(PlatformAuditLog).order_by(PlatformAuditLog.id)) if r.action.startswith(prefix)]


@pytest.fixture
def boss(web, db, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    monkeypatch.setenv("ECHO_SIGNUP", "open")
    sign_in(web)
    return web


# ---------------------------------------------------------------- срок хранения

def test_purge_wipes_only_expired_leads(db):
    old = make_lead(db, "old.ru", days=366)
    edge = make_lead(db, "edge.ru", days=364)
    fresh = make_lead(db, "fresh.ru", days=1)
    assert audit_leads.expired_count(db) == 1
    assert audit_leads.purge_expired(db) == 1
    o = row(db, old)
    assert (o.contact_kind, o.contact_enc, o.consent_version, o.lead_at, o.lead_status) == (None,) * 5
    assert o.host == "old.ru"  # сам отчет остается до общей очистки
    for rid in (edge, fresh):
        r = row(db, rid)
        assert r.contact_enc is not None and r.lead_at is not None and r.lead_status == "new"
    assert audit_leads.purge_expired(db) == 0 and audit_leads.expired_count(db) == 0
    entries = log_rows(db)
    assert [(e.action, e.actor_role, e.detail) for e in entries] == [
        ("audit_lead.expire", "system", {"count": 1, "retention_days": 365})]


def test_purge_keeps_claimed_report_but_drops_its_lead(db):
    client = Client(name="Клиент", slug="klient-" + uuid.uuid4().hex[:6])
    db.add(client)
    db.commit()
    rid = make_lead(db, "claimed.ru", days=400, client=client.id)
    audit_leads.purge_expired(db)
    r = row(db, rid)
    assert r.client_id == client.id and r.contact_enc is None and r.lead_at is None


def test_housekeeping_runs_retention_then_removes_empty_old_reports(db):
    old = make_lead(db, "old.ru", days=400)
    keep = make_lead(db, "keep.ru", days=2)
    db.execute(text("UPDATE audit_report SET created_at = now() - interval '400 days' WHERE id = :i"), {"i": old})
    db.commit()
    audit_service.housekeeping(db)
    db.expire_all()
    assert db.get(AuditReport, old) is None  # заявка обнулена, затем отчет без заявки старше 30 дней удален
    assert db.get(AuditReport, keep) is not None


def test_retention_job_cleans_and_leaves_a_beat(db):
    make_lead(db, "old.ru", days=500)
    from echo_api.database import session_factory

    assert audit_leads.last_beat(db) is None and not audit_leads.retention_fresh(db)
    out = audit_retention.run(session_factory())
    assert out == {"expired": 1, "still_expired": 0, "ai_texts_purged": 0, "ai_bot_rows_purged": 0,
                   "invites_purged": 0, "invite_contacts_cleared": 0}
    db.expire_all()
    assert audit_leads.retention_fresh(db)


def test_retention_job_does_not_run_twice_at_once(db):
    from echo_api.database import session_factory

    factory = session_factory()
    with factory.kw["bind"].connect() as other:
        assert other.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": audit_retention.LOCK_KEY})
        other.commit()
        assert audit_retention.run(factory) == {"busy": 1}
        other.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": audit_retention.LOCK_KEY})
        other.commit()
    assert "busy" not in audit_retention.run(factory)


def test_beat_is_stale_after_two_days(db):
    audit_leads.beat(db)
    assert audit_leads.retention_fresh(db)
    db.execute(text("UPDATE platform_setting SET updated_at = now() - interval '49 hours' WHERE key = :k"),
               {"k": audit_leads.RETENTION_BEAT})
    db.commit()
    db.expire_all()
    assert not audit_leads.retention_fresh(db)


def test_lead_status_check_rejects_unknown_status(db):
    rid = make_lead(db)
    with pytest.raises(Exception, match="ck_audit_report_lead_status"):
        db.execute(text("UPDATE audit_report SET lead_status = 'weird' WHERE id = :i"), {"i": rid})
    db.rollback()


# ---------------------------------------------------------------- доступ

def test_access_matrix(web, db, gw, monkeypatch):
    for method, path in (("get", "/api/admin/audit-leads"), ("get", "/api/admin/audit-consent"),
                         ("post", "/api/admin/audit-leads/erase-by-contact"),
                         ("post", "/api/admin/audit-leads/stop-mail"), ("put", "/api/admin/audit-consent"),
                         ("post", "/api/admin/audit-consent/off")):
        assert getattr(web, method)(path, headers=H).status_code == 401
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    monkeypatch.setenv("ECHO_SIGNUP", "open")
    sign_in(web)
    klient, _ = login_as(gw, "9009", "klient")
    assert klient.get("/api/admin/audit-leads").json() == {"error": "admin_only"}
    assert klient.post("/api/admin/audit-leads/%s/contact" % uuid.uuid4(), headers=H).status_code == 403
    olga, _ = login_as(gw, "3003", "olga")
    web.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    sign_in(olga)  # выдача роли закрыла прежний сеанс
    assert olga.get("/api/admin/audit-leads").json() == {"error": "section_closed"}
    assert olga.get("/api/admin/audit-consent").json() == {"error": "section_closed"}
    rid = make_lead(db, kind="phone", value="+79990000000", status="in_work")
    row(db, rid).result = {"checks": [], "preview_ids": []}
    db.commit()
    pdf = f"/api/admin/audit-leads/{rid}/pdf"
    assert olga.post(pdf, headers=H).json() == {"error": "section_closed"}
    olga_id = db.scalar(text("SELECT id FROM app_user WHERE yandex_login = 'olga'"))
    web.put(f"/api/admin/admins/{olga_id}/sections", json={"sections": ["leads"]}, headers=H)
    assert olga.get("/api/admin/audit-leads").status_code == 200
    assert olga.post(pdf, json=action_body(db, rid), headers=H).content.startswith(b"%PDF")
    # админ с разделом включить сбор не может ни при каких условиях
    assert olga.put("/api/admin/audit-consent", json={"version": "2026-12-10", "confirmed": ALL},
                    headers=H).json() == {"error": "super_admin_only"}
    assert olga.post("/api/admin/audit-consent/off", headers=H).json() == {"error": "super_admin_only"}


def test_lead_actions_check_access_again_after_section_revocation(boss, db, gw):
    olga, _ = login_as(gw, "3003", "olga")
    assert boss.post("/api/admin/admins", json={"login": "olga"}, headers=H).status_code < 300
    sign_in(olga)  # выдача роли закрыла прежний сеанс
    olga_id = db.scalar(text("SELECT id FROM app_user WHERE yandex_login = 'olga'"))
    sections = f"/api/admin/admins/{olga_id}/sections"
    assert boss.put(sections, json={"sections": ["leads"]}, headers=H).status_code == 200
    rid = make_lead(db, kind="phone", value="+79990000000", status="in_work")
    listed = olga.get("/api/admin/audit-leads").json()["items"][0]
    assert listed["id"] == str(rid) and listed["lead_at"]

    assert boss.put(sections, json={"sections": []}, headers=H).status_code == 200
    for action, fields in LEAD_ACTIONS:
        response = olga.post(f"/api/admin/audit-leads/{rid}/{action}",
                             json={"expected_lead_at": listed["lead_at"], **fields}, headers=H)
        assert (response.status_code, response.json()) == (403, {"error": "section_closed"})
    assert not log_rows(db)
    assert row(db, rid).lead_status == "in_work"


# ---------------------------------------------------------------- список и показ

def test_list_masks_contacts_and_pages(boss, db):
    a = make_lead(db, "a.ru", "telegram", "@ivan_seo", days=3)
    b = make_lead(db, "b.ru", "phone", "+79991112233", days=2, status="in_work")
    make_lead(db, "c.ru", days=1, status="done")
    r = boss.get("/api/admin/audit-leads")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert [i["domain"] for i in body["items"]] == ["c.ru", "b.ru", "a.ru"]
    assert body["counts"] == {"new": 1, "in_work": 1, "done": 1, "total": 3}
    by = {i["domain"]: i for i in body["items"]}
    assert by["a.ru"]["contact_masked"] == "@iv***" and by["b.ru"]["contact_masked"] == "+7********33"
    assert "ivan_seo" not in r.text and "79991112233" not in r.text
    assert by["a.ru"]["expires_at"][:10] == (datetime.now(UTC) - timedelta(days=3) + timedelta(days=365)).date().isoformat()
    page = boss.get("/api/admin/audit-leads?limit=2").json()
    assert len(page["items"]) == 2 and page["next_before"]
    rest = boss.get("/api/admin/audit-leads?limit=2", params={"before": page["next_before"]}).json()
    assert [i["id"] for i in rest["items"]] == [str(a)] and rest["next_before"] is None
    assert [i["domain"] for i in boss.get("/api/admin/audit-leads?status=in_work").json()["items"]] == ["b.ru"]
    assert str(b) in [i["id"] for i in page["items"]]
    assert boss.get("/api/admin/audit-leads?status=x").json() == {"error": "bad_status"}
    assert boss.get("/api/admin/audit-leads?before=zzz").json() == {"error": "bad_cursor"}
    assert boss.get("/api/admin/audit-leads?limit=101").status_code == 422


def test_unreadable_contact_is_listed_but_not_shown(boss, db, monkeypatch):
    rid = make_lead(db)
    monkeypatch.setenv("TOKEN_ENC_KEY", "B" * 43)  # ключ сменили без перешифровки
    item = boss.get("/api/admin/audit-leads").json()["items"][0]
    assert item["contact_masked"] is None and item["contact_readable"] is False
    r = boss.post(f"/api/admin/audit-leads/{rid}/contact", json=action_body(db, rid), headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "contact_unreadable"})
    monkeypatch.delenv("TOKEN_ENC_KEY")
    assert boss.post(f"/api/admin/audit-leads/{rid}/contact",
                     json=action_body(db, rid), headers=H).json() == {"error": "key_unavailable"}


def test_reveal_returns_contact_and_logs_without_value(boss, db, caplog):
    rid = make_lead(db, kind="phone", value="+79991112233")
    with caplog.at_level(logging.DEBUG):
        r = boss.post(f"/api/admin/audit-leads/{rid}/contact", json=action_body(db, rid), headers=H)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.json() == {"id": str(rid), "kind": "phone", "value": "+79991112233", "email": None}
    entry = log_rows(db)[-1]
    assert (entry.action, entry.object_id, entry.detail) == ("audit_lead.reveal", str(rid), {"kind": "phone"})
    assert "79991112233" not in caplog.text and "79991112233" not in str([e.detail for e in log_rows(db)])
    assert boss.post(f"/api/admin/audit-leads/{uuid.uuid4()}/contact", headers=H).status_code == 404
    assert boss.post("/api/admin/audit-leads/not-a-uuid/contact", headers=H).status_code == 404


def test_manager_pdf_needs_a_current_phone_lead_and_ready_report(boss, db):
    old = make_lead(db, kind="phone", value="+79990000000", status="in_work", days=366)
    assert boss.get("/api/admin/audit-leads").json()["items"][0]["contact_masked"] is None
    assert boss.post(f"/api/admin/audit-leads/{old}/contact", headers=H).status_code == 404
    assert boss.post(f"/api/admin/audit-leads/{old}/pdf", headers=H).status_code == 404
    for rid in (make_lead(db, status="in_work"), make_lead(db, kind="phone", value="+79990000000")):
        assert boss.post(f"/api/admin/audit-leads/{rid}/pdf",
                         json=action_body(db, rid), headers=H).json() == {"error": "pdf_unavailable"}
    new = make_lead(db, kind="phone", value="+79990000000", status="in_work")
    assert boss.post(f"/api/admin/audit-leads/{new}/pdf",
                     json=action_body(db, new), headers=H).json() == {"error": "not_ready"}
    assert not log_rows(db, "audit_lead.pdf")


def test_manager_pdf_uses_public_checks_only_and_revocation_closes_access(boss, db, monkeypatch):
    client = Client(name="Клиент", slug="klient-" + uuid.uuid4().hex[:6])
    db.add(client)
    db.commit()
    rid = make_lead(db, kind="phone", value="+79990000000", status="in_work", client=client.id)
    report = row(db, rid)
    report.result = {"checks": [{"group": "site", "id": "test", "title": "Проверка", "status": "ok",
                                 "summary": "Итог", "detail": "Подробности"}], "preview_ids": [],
                     "activity": {"telegram": {"status": "ok"}}}
    report.site_status = "ok"
    db.commit()
    calls = []

    def render(*args, **kwargs):
        calls.append((args, kwargs))
        return b"%PDF-test"

    monkeypatch.setattr(audit_pdf, "render", render)
    monkeypatch.setattr(admin_leads_routes, "pdf_limiter", audit_service.MemoryLimiter(maximum=1))
    path = f"/api/admin/audit-leads/{rid}"
    generation = action_body(db, rid)
    r = boss.post(path + "/pdf", json=generation, headers=H)
    assert r.content == b"%PDF-test" and r.headers["content-type"] == "application/pdf"
    assert r.headers["cache-control"] == "no-store" and r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["content-disposition"].startswith("attachment;")
    args, kwargs = calls[0]
    assert kwargs["full"] is True and args[3]["checks"][0]["detail"] == "Подробности"
    assert kwargs["activity"] == {"telegram": {"status": "ok"}}  # раздел публикаций в файле сотрудника
    assert str(client.id) not in str(calls) and "79990000000" not in str(calls)
    assert row(db, rid).lead_status == "in_work"
    assert boss.post(path + "/pdf", json=generation, headers=H).status_code == 429
    assert boss.post(path + "/erase", json=generation, headers=H).status_code == 200
    assert row(db, rid).client_id == client.id
    assert boss.post(path + "/pdf", headers=H).status_code == 404
    assert len(calls) == 1
    entries = log_rows(db, "audit_lead.")
    assert [e.action for e in entries] == ["audit_lead.pdf", "audit_lead.erase"]
    assert entries[0].object_id == str(rid) and entries[0].detail == {}


def test_status_moves_forward_only(boss, db):
    rid = make_lead(db)
    url = f"/api/admin/audit-leads/{rid}/status"
    assert boss.post(url, json=action_body(db, rid, status="new"), headers=H).json() == {"error": "bad_status"}
    assert boss.post(url, json=action_body(db, rid, status="in_work"), headers=H).json()["status"] == "in_work"
    assert boss.post(url, json=action_body(db, rid, status="in_work"), headers=H).json() == {"error": "bad_transition"}
    assert boss.post(url, json=action_body(db, rid, status="done"), headers=H).json()["status"] == "done"
    assert boss.post(url, json=action_body(db, rid, status="in_work"), headers=H).json() == {"error": "bad_transition"}
    assert [e.detail for e in log_rows(db)] == [{"before": "new", "after": "in_work"}, {"before": "in_work", "after": "done"}]


def test_processed_lead_is_not_replaced_by_visitor(db, boss, monkeypatch, caplog):
    """Заявку в работе посетитель уже не заменяет (контракт 59 сохранен после новых статусов)."""
    db.add(PlatformSetting(key=audit_leads.CONSENT_SETTING, value="2026-12-10"))
    db.commit()
    p = Prober()
    app.dependency_overrides[audit_service.get_prober] = lambda: p
    app.dependency_overrides[audit_service.get_runner] = lambda: audit_service.InlineRunner()
    audit_service.reads = audit_service.MemoryLimiter()
    pub = TestClient(app, client=("203.0.113.5", 50000), follow_redirects=False)
    key = start(pub).json()["key"]
    assert lead(pub, key).status_code == 200
    rid = db.scalar(select(AuditReport.id))
    boss.post(f"/api/admin/audit-leads/{rid}/status", json=action_body(db, rid, status="in_work"), headers=H)
    r = lead(pub, key, value="+79990000001")
    assert (r.status_code, r.json()) == (409, {"error": "already_processed"})


def test_lead_actions_require_a_timestamp_from_the_list(boss, db):
    rid = make_lead(db, kind="phone", value="+79990000000")
    expected = action_body(db, rid)["expected_lead_at"]
    for action, fields in LEAD_ACTIONS:
        path = f"/api/admin/audit-leads/{rid}/{action}"
        absent = boss.post(path, headers=H)
        assert (absent.status_code, absent.json()) == (409, {"error": "lead_changed"})
        for invalid in (None, expected + " "):
            stale = boss.post(path, json={**fields, "expected_lead_at": invalid}, headers=H)
            assert (stale.status_code, stale.json()) == (409, {"error": "lead_changed"})
        assert boss.post(path, json={**fields, "expected_lead_at": 123}, headers=H).status_code == 422
    assert not log_rows(db)
    assert row(db, rid).lead_status == "new"


@pytest.mark.parametrize("revoke", [False, True])
def test_lead_actions_reject_an_old_timestamp_after_replacement_or_revocation(boss, db, revoke):
    db.add(PlatformSetting(key=audit_leads.CONSENT_SETTING, value="2026-12-10"))
    db.commit()
    app.dependency_overrides[audit_service.get_prober] = Prober
    app.dependency_overrides[audit_service.get_runner] = audit_service.InlineRunner
    audit_service.reads = audit_service.MemoryLimiter()
    public = TestClient(app, client=("203.0.113.5", 50000), follow_redirects=False)
    key = start(public).json()["key"]
    assert lead(public, key).status_code == 200
    card = boss.get("/api/admin/audit-leads").json()["items"][0]
    rid = uuid.UUID(card["id"])
    path = f"/api/admin/audit-leads/{rid}"
    old = {"expected_lead_at": card["lead_at"]}

    if revoke:
        client = Client(name="Клиент", slug="audit-generation-test")
        db.add(client)
        db.flush()
        db.get(AuditReport, rid).client_id = client.id
        db.commit()
        assert boss.post(path + "/erase", json=old, headers=H).json()["how"] == "wiped"
        for action, fields in LEAD_ACTIONS:
            response = boss.post(f"{path}/{action}", json={**old, **fields}, headers=H)
            assert (response.status_code, response.json()) == (404, {"error": "not_found"})

    assert lead(public, key, value="+79990000001").status_code == 200
    fresh = boss.get("/api/admin/audit-leads").json()["items"][0]
    assert fresh["id"] == card["id"] and fresh["lead_at"] != card["lead_at"]
    for action, fields in LEAD_ACTIONS:
        response = boss.post(f"{path}/{action}", json={**old, **fields}, headers=H)
        assert (response.status_code, response.json()) == (409, {"error": "lead_changed"})
    assert row(db, rid).lead_status == "new"
    assert not log_rows(db, "audit_lead.reveal")
    assert len(log_rows(db, "audit_lead.erase")) == int(revoke)

    current = {"expected_lead_at": fresh["lead_at"]}
    assert boss.post(path + "/contact", json=current, headers=H).json()["value"] == "+79990000001"
    assert boss.post(path + "/status", json={**current, "status": "in_work"}, headers=H).json()["status"] == "in_work"
    assert boss.post(path + "/pdf", json=old, headers=H).json() == {"error": "lead_changed"}
    assert boss.post(path + "/pdf", json=current, headers=H).content.startswith(b"%PDF")


# ---------------------------------------------------------------- удаление по отзыву

def test_erase_one_deletes_unclaimed_report(boss, db):
    rid = make_lead(db, value="@ivan_seo")
    other = make_lead(db, "b.ru", value="@petr_seo")
    r = boss.post(f"/api/admin/audit-leads/{rid}/erase", json=action_body(db, rid, reason="revocation"), headers=H)
    assert r.status_code == 200 and r.json() == {"erased": 1, "how": "deleted", "working_days": 0, "overdue": False}
    assert row(db, rid) is None and row(db, other) is not None
    entry = log_rows(db)[-1]
    assert entry.action == "audit_lead.erase" and entry.object_id == str(rid)
    assert entry.detail["reason"] == "revocation" and entry.detail["how"] == "deleted" and "ivan" not in str(entry.detail)
    assert boss.post(f"/api/admin/audit-leads/{rid}/erase", json={}, headers=H).status_code == 404


def test_erase_claimed_keeps_report_and_drops_lead(boss, db):
    client = Client(name="Клиент", slug="klient-" + uuid.uuid4().hex[:6])
    db.add(client)
    db.commit()
    rid = make_lead(db, client=client.id)
    assert boss.post(f"/api/admin/audit-leads/{rid}/erase", json=action_body(db, rid),
                     headers=H).json()["how"] == "wiped"
    r = row(db, rid)
    assert r is not None and r.client_id == client.id and r.contact_enc is None and r.lead_at is None


def test_erase_counts_working_days_for_the_ten_day_deadline(boss, db):
    for received, over in ((date.today(), False), (date.today() - timedelta(days=30), True)):
        rid = make_lead(db)
        r = boss.post(f"/api/admin/audit-leads/{rid}/erase",
                      json=action_body(db, rid, received_on=received.isoformat()), headers=H).json()
        assert r["overdue"] is over and (r["working_days"] > 10) is over
    assert audit_leads.working_days_since(date(2026, 12, 4), date(2026, 12, 14)) == 6  # пт -> пн: 4 рабочих дня и т. д.
    assert audit_leads.working_days_since(date(2026, 12, 11), date(2026, 12, 11)) == 0
    assert audit_leads.working_days_since(date(2026, 12, 11), date(2026, 12, 12)) == 0  # суббота не рабочий день


def test_erase_rejects_bad_input(boss, db):
    rid = make_lead(db)
    url = f"/api/admin/audit-leads/{rid}/erase"
    assert boss.post(url, json=action_body(db, rid, reason="whim"), headers=H).json() == {"error": "bad_reason"}
    future = (date.today() + timedelta(days=1)).isoformat()
    assert boss.post(url, json=action_body(db, rid, received_on=future), headers=H).json() == {"error": "bad_date"}
    assert boss.post(url, json=action_body(db, rid, received_on="2000-01-01"), headers=H).json() == {"error": "bad_date"}
    assert boss.post(url, json=action_body(db, rid, received_on="вчера"), headers=H).status_code == 422
    assert row(db, rid) is not None  # ни одна ошибка ничего не удалила


def test_erase_by_contact_finds_all_reports_of_one_person(boss, db):
    a = make_lead(db, "a.ru", "telegram", "@ivan_seo")
    b = make_lead(db, "b.ru", "telegram", "@ivan_seo", days=40)
    c = make_lead(db, "c.ru", "telegram", "@petr_seo")
    d = make_lead(db, "d.ru", "phone", "+79991112233")
    r = boss.post("/api/admin/audit-leads/erase-by-contact",
                  json={"kind": "telegram", "value": "https://t.me/Ivan_Seo"}, headers=H)
    assert r.status_code == 200 and r.json()["erased"] == 2 and r.json()["unreadable"] == 0
    assert row(db, a) is None and row(db, b) is None and row(db, c) is not None and row(db, d) is not None
    assert boss.post("/api/admin/audit-leads/erase-by-contact",
                     json={"kind": "phone", "value": "8 (999) 111-22-33"}, headers=H).json()["erased"] == 1
    assert row(db, d) is None and row(db, c) is not None
    entry = log_rows(db)[-1]
    assert entry.action == "audit_lead.erase_by_contact" and entry.detail["count"] == 1 and entry.detail["kind"] == "phone"
    assert "999" not in str([e.detail for e in log_rows(db)])


def test_erase_by_contact_reports_unreadable_and_bad_contact(boss, db, monkeypatch):
    make_lead(db, "a.ru", "telegram", "@ivan_seo")
    monkeypatch.setenv("TOKEN_ENC_KEY", "B" * 43)
    r = boss.post("/api/admin/audit-leads/erase-by-contact", json={"kind": "telegram", "value": "@ivan_seo"}, headers=H)
    assert r.json() == {"erased": 0, "unreadable": 1, "scanned": 1, "incomplete": False, "working_days": 0, "overdue": False}
    assert boss.post("/api/admin/audit-leads/erase-by-contact", json={"kind": "email", "value": "a@b"},
                     headers=H).json() == {"error": "bad_contact"}
    monkeypatch.delenv("TOKEN_ENC_KEY")
    assert boss.post("/api/admin/audit-leads/erase-by-contact", json={"kind": "telegram", "value": "@ivan_seo"},
                     headers=H).json() == {"error": "key_unavailable"}


# ---------------------------------------------------------------- версия согласия

def ready(db):
    audit_leads.beat(db)


def put(boss, **body):
    return boss.put("/api/admin/audit-consent", json={"version": "2026-12-10", "confirmed": ALL, **body}, headers=H)


def test_consent_state_is_off_by_default(boss, db):
    s = boss.get("/api/admin/audit-consent").json()
    assert s["enabled"] is False and s["version"] is None and s["source"] == "none" and s["key_ready"] is True
    assert s["retention_days"] == 365 and s["retention_fresh"] is False and s["can_edit"] is True
    assert [c["key"] for c in s["checklist"]] == ALL and s["counts"]["total"] == 0 and s["fresh_until"]


def test_environment_does_not_enable_and_is_reported_as_ignored(boss, db, monkeypatch):
    monkeypatch.setenv("ECHO_AUDIT_CONSENT_VERSION", "2026-12-10")
    s = boss.get("/api/admin/audit-consent").json()
    assert (s["enabled"], s["version"], s["source"], s["env_ignored"]) == (False, None, "none", True)


def test_enable_needs_every_condition(boss, db, monkeypatch):
    assert put(boss).json() == {"error": "retention_not_running"}  # очистка еще не отрабатывала
    ready(db)
    assert put(boss, confirmed=ALL[:-1]).json() == {"error": "checklist_incomplete"}
    assert put(boss, confirmed=[]).json() == {"error": "checklist_incomplete"}
    assert put(boss, confirmed=ALL + ["extra"]).json() == {"error": "checklist_incomplete"}
    for bad in ("", "10.12.2026", "2026-13-40", "2026-12-10 x", "off", "2026-12-1", "2026-12-10|1"):
        assert put(boss, version=bad).json() == {"error": "bad_version"}, bad
    assert put(boss, version="x" * 33).status_code == 422
    assert db.get(PlatformSetting, audit_leads.CONSENT_SETTING) is None  # ничего не записано
    monkeypatch.delenv("TOKEN_ENC_KEY")
    assert put(boss).json() == {"error": "key_unavailable"}
    assert db.get(PlatformSetting, audit_leads.CONSENT_SETTING) is None and not log_rows(db)


def test_enable_then_public_lead_then_disable(boss, db, monkeypatch):
    ready(db)
    p = Prober()
    app.dependency_overrides[audit_service.get_prober] = lambda: p
    app.dependency_overrides[audit_service.get_runner] = lambda: audit_service.InlineRunner()
    audit_service.reads = audit_service.MemoryLimiter()
    pub = TestClient(app, client=("203.0.113.5", 50000), follow_redirects=False)
    key = start(pub).json()["key"]
    assert lead(pub, key).json() == {"error": "leads_disabled"}
    r = put(boss)
    assert r.status_code == 200 and r.json()["enabled"] is True and r.json()["version"] == "2026-12-10"
    assert r.json()["source"] == "setting"
    db.expire_all()
    assert db.get(PlatformSetting, audit_leads.CONSENT_SETTING).value == "2026-12-10"
    view = pub.get("/public/audit/%s" % key).json()
    assert view["lead"] == {"open": True, "consent_version": "2026-12-10"}
    assert lead(pub, key).status_code == 200
    assert lead(pub, key, version="2026-01-01").json() == {"error": "consent_version_mismatch"}
    rid = db.scalar(select(AuditReport.id))
    assert boss.post(f"/api/admin/audit-leads/{rid}/contact",
                     json=action_body(db, rid), headers=H).json()["value"] == "+79990000000"
    off = boss.post("/api/admin/audit-consent/off", headers=H)
    assert off.json()["enabled"] is False and off.json()["version"] is None
    key2 = start(pub, "other.ru").json()["key"]
    assert lead(pub, key2).json() == {"error": "leads_disabled"}
    # уже собранная заявка не пропала и живет по сроку хранения
    assert boss.get("/api/admin/audit-consent").json()["counts"]["total"] == 1
    assert [a for a in actions(db) if a.startswith("audit_consent")] == ["audit_consent.set", "audit_consent.off"]


def test_consent_audit_entries_hold_no_secrets(boss, db):
    ready(db)
    put(boss)
    boss.post("/api/admin/audit-consent/off", headers=H)
    set_, off = log_rows(db, "audit_consent")
    assert (set_.action, set_.actor_role, set_.object_id) == ("audit_consent.set", "super_admin", "audit_consent_version")
    assert set_.detail == {"version": "2026-12-10", "previous": None, "previous_source": "none", "confirmed": ALL}
    assert off.action == "audit_consent.off" and off.detail == {"previous": "2026-12-10", "previous_source": "setting"}
    # экран журнала действий отдает эти записи только простыми значениями
    shown = boss.get("/api/admin/audit?action=audit_consent").json()["items"]
    assert [i["action"] for i in shown] == ["audit_consent.off", "audit_consent.set"]


def test_off_after_on_keeps_collection_closed_even_with_environment(boss, db, monkeypatch):
    ready(db)
    put(boss)
    monkeypatch.setenv("ECHO_AUDIT_CONSENT_VERSION", "2026-12-10")
    off = boss.post("/api/admin/audit-consent/off", headers=H).json()
    assert off["enabled"] is False and off["source"] == "setting"


def test_erase_by_contact_processes_every_lead_beyond_one_batch(boss, db, monkeypatch):
    monkeypatch.setattr(audit_leads, "SCAN_BATCH", 2)
    mine = [make_lead(db, "m%d.ru" % i, value="@ivan_seo", days=i + 1) for i in range(5)]
    others = [make_lead(db, "o%d.ru" % i, value="@petr_%d_seo" % i) for i in range(3)]
    r = boss.post("/api/admin/audit-leads/erase-by-contact", json={"kind": "telegram", "value": "@ivan_seo"}, headers=H).json()
    assert r["erased"] == 5 and r["scanned"] == 8 and r["incomplete"] is False
    assert all(row(db, i) is None for i in mine) and all(row(db, i) is not None for i in others)


def test_erase_by_contact_says_when_scan_was_cut_short(boss, db, monkeypatch):
    monkeypatch.setattr(audit_leads, "SCAN_BATCH", 2)
    monkeypatch.setattr(audit_leads, "SCAN_LIMIT", 2)
    for i in range(4):
        make_lead(db, "m%d.ru" % i, value="@ivan_seo", days=i + 1)
    r = boss.post("/api/admin/audit-leads/erase-by-contact", json={"kind": "telegram", "value": "@ivan_seo"}, headers=H).json()
    assert r["incomplete"] is True and r["scanned"] == 2
    assert log_rows(db)[-1].detail["incomplete"] is True


@pytest.mark.parametrize("value", ["x" * 40, "2026|12", "  2026-12-10  "])
def test_env_value_never_stops_the_service(monkeypatch, value):
    """Переменная сбор не включает, поэтому любое значение не мешает запуску службы (приемка PR 277)."""
    from echo_api import config

    monkeypatch.setenv("ECHO_AUDIT_CONSENT_VERSION", value)
    assert config.get_settings().audit_consent_version == value.strip()
