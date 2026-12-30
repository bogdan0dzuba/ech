"""«Продажи» (Issue #1671): заявка вручную, заметки, следующий шаг, возврат в работу, поиск."""
import threading
import uuid
from datetime import timedelta

import pytest
from helpers import ORIGIN
from sqlalchemy import select, text, update
from test_admin_ai_keys import staff_user
from test_audit_leads import boss as boss
from test_audit_leads import make_lead
from test_sales_audit import probe as probe

from echo_api import audit_leads, audit_service, backup_check, client_delete, crypto, sales
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import AppUser, AuditReport, Client, PlatformAuditLog, now
from echo_api.sales import SalesEvent, SalesNote

URL = "/api/admin/sales"
H = {"Origin": ORIGIN}
SECRET = "Иван просил перезвонить"


@pytest.fixture(autouse=True)
def workspace(monkeypatch):
    monkeypatch.setenv("ECHO_SALES_WORKSPACE", "on")


def add(who, **over):
    return who.post(URL, headers=H, json={"site": "https://Shop.ru/catalog", "contact_kind": "telegram",
                                          "contact": "t.me/ivan_seo", "source": "referral", "asked": True, **over})


def lead(db, **kw):
    return make_lead(db, "shop.ru", "phone", "+79990000000", status="in_work", **kw)


def stamp(db, rid):
    return db.get(AuditReport, rid, populate_existing=True).lead_at.isoformat()


def note(who, db, rid, words=SECRET, nid=None, **over):
    body = {"expected_lead_at": stamp(db, rid), "text": words, **over}
    url = f"{URL}/{rid}/notes"
    return who.put(f"{url}/{nid}", headers=H, json=body) if nid else who.post(url, headers=H, json=body)


def drop(who, db, rid, nid):
    return who.post(f"{URL}/{rid}/notes/{nid}/delete", headers=H, json={"expected_lead_at": stamp(db, rid)})


def act(who, db, rid, kind, **over):
    seen = who.get(f"{URL}/{rid}").json()
    return who.post(f"{URL}/{rid}", headers=H, json={
        "kind": kind, "expected_lead_at": stamp(db, rid),
        "revision": seen["events"][0]["revision"] if seen["events"] else None, **over})


def rows(db, model):
    db.expire_all()
    return list(db.scalars(select(model).order_by(*model.__table__.primary_key)))


def test_manual_lead_is_at_once_in_work_and_checks_the_site(boss, db, probe):
    r = add(boss)
    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["domain"], body["status"], body["contact_kind"], body["contact_masked"], body["consent_version"]) == (
        "shop.ru", "in_work", "telegram", "@iv***", "manual")
    assert "ivan_seo" not in r.text and len(probe.calls) == 1
    page = boss.get(URL).json()
    me = page["me"]
    assert [x["id"] for x in page["page"]["items"]] == [body["id"]] and page["page"]["counts"]["in_work"] == 1
    assert (page["summaries"][body["id"]]["owner_id"], page["summaries"][body["id"]]["source"]) == (me, "referral")
    assert me in page["names"]
    rid = uuid.UUID(body["id"])
    row = db.get(AuditReport, rid, populate_existing=True)
    assert (row.status, row.staff_at, row.client_id) == ("done", None, None) and row.lead_at is not None
    assert crypto.decrypt(row.contact_enc, rid, "audit", "contact") == "@ivan_seo"
    # Telegram из ручной заявки открывает то же, что телефон
    for path in ("contact", "pdf"):
        got = boss.post(f"/api/admin/audit-leads/{rid}/{path}", headers=H, json={"expected_lead_at": stamp(db, rid)})
        assert got.status_code == 200, path
    assert boss.get(f"/api/admin/audit-leads/{rid}/proposals").status_code == 200
    log = [r for r in rows(db, PlatformAuditLog) if r.action == "audit_lead.add"]
    assert len(log) == 1 and "ivan" not in str(log[0].detail) and "shop" not in str(log[0].detail)


def test_ready_report_of_the_team_is_reused(boss, db, probe):
    first = boss.post("/api/admin/site-audits", json={"url": "shop.ru"}, headers=H).json()["id"]
    r = add(boss)
    assert r.status_code == 201 and len(probe.calls) == 1  # сайт второй раз не открывали
    assert str(db.get(AuditReport, uuid.UUID(r.json()["id"])).copied_from) == first
    db.execute(text("UPDATE audit_report SET finished_at = finished_at - interval '30 days'"))
    db.commit()
    assert add(boss, contact="petr_seo").status_code == 201 and len(probe.calls) == 2
    # отчет посетителя с сайта чужой: его не берем, даже свежий
    assert add(boss, contact="oleg_seo").status_code == 201 and len(probe.calls) == 3


def test_report_of_another_site_or_unfinished_is_not_reused(boss, db, probe):
    first = uuid.UUID(boss.post("/api/admin/site-audits", json={"url": "shop.ru"}, headers=H).json()["id"])
    other = add(boss, site="other.ru").json()["id"]
    assert db.get(AuditReport, uuid.UUID(other)).copied_from is None and len(probe.calls) == 2
    db.execute(update(AuditReport).where(AuditReport.id == first).values(result={"partial": True}))
    db.commit()
    mine = add(boss).json()["id"]
    assert db.get(AuditReport, uuid.UUID(mine)).copied_from is None and len(probe.calls) == 3


def test_same_person_for_the_same_site_is_one_lead(boss, db, probe):
    assert add(boss).status_code == 201
    r = add(boss, contact="@Ivan_SEO", site="www.shop.ru")
    assert (r.status_code, r.json()) == (409, {"error": "lead_exists"})
    assert add(boss, contact_kind="phone", contact="8 999 000-00-00").status_code == 201  # другой человек
    assert add(boss, site="other.ru").status_code == 201
    assert len(rows(db, AuditReport)) == 3


def test_double_click_waits_and_finds_the_first_lead(boss, db, probe):
    audit_service._lock(db, "lead_host", "shop.ru")  # noqa: SLF001  первое нажатие еще пишет заявку
    got = []
    second = threading.Thread(target=lambda: got.append(add(boss, contact_kind="phone", contact="89990000000")))
    second.start()
    second.join(1)
    waited = second.is_alive()
    make_lead(db, "shop.ru", "phone", "+79990000000", status="in_work")  # записала и отпустила
    second.join(20)
    assert waited and (got[0].status_code, got[0].json()) == (409, {"error": "lead_exists"})


@pytest.mark.parametrize("over, error", [
    ({"contact": "не имя"}, "bad_contact"), ({"contact_kind": "phone", "contact": "+7999"}, "bad_contact"),
    ({"contact_kind": "phone", "contact": "+799900000001"}, "bad_contact"), ({"site": "127.0.0.1"}, "bad_url"),
    ({"asked": False}, None), ({"source": "база"}, None)])
def test_bad_lead_is_not_written(boss, db, probe, over, error):
    r = add(boss, **over)
    assert r.status_code == 422 and (error is None or r.json() == {"error": error})
    assert rows(db, AuditReport) == [] and rows(db, SalesEvent) == [] and probe.calls == []


def test_limit_refuses_the_lead_whole(boss, db, probe, monkeypatch):
    monkeypatch.setattr(sales.sales_audit, "LIMIT_STAFF", ((3600, 1),))
    assert add(boss).status_code == 201
    r = add(boss, contact="petr_seo")
    assert r.status_code == 429 and r.json()["error"] == "rate_limited" and "Retry-After" in r.headers
    assert len(rows(db, AuditReport)) == len(rows(db, SalesEvent)) == 1


def test_person_is_kept_when_the_site_cannot_be_checked_now(boss, db, probe, monkeypatch):
    monkeypatch.setattr(audit_service, "LIMIT_HOST", ((3600, 1),))
    assert add(boss).status_code == 201
    r = add(boss, contact="petr_seo")
    assert (r.status_code, r.json()["report_status"], len(probe.calls)) == (201, "failed", 1)
    assert add(boss, contact="petr_seo").json() == {"error": "lead_exists"}
    rid = uuid.UUID(r.json()["id"])
    assert crypto.decrypt(db.get(AuditReport, rid).contact_enc, rid, "audit", "contact") == "@petr_seo"
    assert [e.source for e in rows(db, SalesEvent)] == ["referral"] * 2
    assert len([x for x in rows(db, PlatformAuditLog) if x.action == "audit_lead.add"]) == 2
    assert again(boss, db, rid).status_code == 429 and db.get(AuditReport, rid).status == "failed"
    monkeypatch.setattr(audit_service, "LIMIT_HOST", ((3600, 9),))
    r = again(boss, db, rid)
    assert (r.status_code, r.json()["report_status"], r.json()["site_status"]) == (202, "done", "ok")
    assert len(probe.calls) == 2 and again(boss, db, rid).json() == {"error": "already_checked"}


def test_busy_queue_keeps_the_person_and_logs_once(boss, db, probe, monkeypatch):
    monkeypatch.setattr(audit_service, "MAX_PENDING", 0)
    r = add(boss)
    assert (r.status_code, r.json()["report_status"], probe.calls) == (201, "failed", [])
    assert len([x for x in rows(db, PlatformAuditLog) if x.action == "audit_lead.add"]) == 1
    assert (len(rows(db, AuditReport)), len(rows(db, SalesEvent))) == (1, 1)
    r = again(boss, db, uuid.UUID(r.json()["id"]))
    assert (r.status_code, r.json()["error"]) == (503, "busy")


def test_recheck_tries_http_when_https_is_silent(boss, db, probe, monkeypatch):
    monkeypatch.setattr(audit_service, "MAX_PENDING", 0)
    rid = uuid.UUID(add(boss, site="shop.ru").json()["id"])
    monkeypatch.setattr(audit_service, "MAX_PENDING", 12)
    monkeypatch.setattr(probe, "result", {"status": "unavailable", "reason_code": "connection"}, raising=False)
    again(boss, db, rid)
    assert [u.split("://")[0] for u in probe.calls] == ["https", "http"]


def again(who, db, rid, **over):
    return who.post(f"{URL}/{rid}/recheck", headers=H, json={"expected_lead_at": stamp(db, rid), **over})


@pytest.mark.parametrize("how", ["failed", "unavailable", "partial", "stuck", "stuck_seen", "ready"])
def test_recheck_replaces_a_failed_check(boss, db, probe, how):
    if how == "ready":
        boss.post("/api/admin/site-audits", json={"url": "shop.ru"}, headers=H)
    rid = uuid.UUID(add(boss).json()["id"])
    note(boss, db, rid)
    values = {"failed": dict(status="failed", error_code="internal", site_status=None),
              "ready": dict(status="failed", error_code="timeout", site_status=None),
              "unavailable": dict(site_status="unavailable"),
              # сайт в это время обходила другая проверка
              "partial": dict(result=AuditReport.result.op("||")({"pages": {"status": "no_data"}})),
              "stuck": dict(status="running", created_at=now() - timedelta(hours=1))}[how.removesuffix("_seen")]
    db.execute(update(AuditReport).where(AuditReport.id == rid).values(**values))
    db.commit()
    if how == "stuck_seen":
        assert boss.get(URL).json()["page"]["items"][0]["report_status"] == "failed"
    before = len(probe.calls)
    assert boss.get(URL).json()["page"]["items"][0]["can_recheck"] is True
    r = again(boss, db, rid)
    assert r.status_code == 202 and r.json()["can_recheck"] is False
    assert [x.object_id for x in rows(db, PlatformAuditLog) if x.action == "audit_lead.recheck"] == [str(rid)]
    row = db.get(AuditReport, rid, populate_existing=True)
    assert (row.status, row.site_status, row.error_code) == ("done", "ok", None) and row.result
    assert len(probe.calls) == before + (how != "ready") and len(rows(db, SalesNote)) == 1
    pdf = boss.post(f"/api/admin/audit-leads/{rid}/pdf", headers=H, json={"expected_lead_at": stamp(db, rid)})
    assert pdf.status_code == 200


def test_recheck_waits_for_the_running_one_and_leaves_site_leads(boss, db, probe):
    rid = uuid.UUID(add(boss).json()["id"])
    assert again(boss, db, rid).json() == {"error": "already_checked"}
    db.execute(update(AuditReport).values(status="running", created_at=now()))
    db.commit()
    assert again(boss, db, rid).json() == {"error": "check_running"}
    assert boss.get(URL).json()["page"]["items"][0]["can_recheck"] is False
    assert again(boss, db, rid, expected_lead_at="2020-01-01T00:00:00+00:00").json() == {"error": "lead_changed"}
    site = lead(db)
    db.execute(update(AuditReport).where(AuditReport.id == site).values(status="failed"))
    db.commit()
    assert again(boss, db, site).json() == {"error": "already_checked"} and len(probe.calls) == 1


def test_recheck_holds_no_lead_while_it_waits_for_the_limits(boss, db, probe, monkeypatch):
    """Встречная проверка держит лимиты и ждет строку: держали бы строку и мы, обе встали бы."""
    rid = uuid.UUID(add(boss).json()["id"])
    db.execute(update(AuditReport).where(AuditReport.id == rid).values(status="failed"))
    db.commit()
    spend, free = audit_service.spend, []

    def check(*args, **kw):
        with session_factory()() as other:
            free.append(other.scalar(select(AuditReport.id).where(AuditReport.id == rid)
                                     .with_for_update(skip_locked=True)))
        return spend(*args, **kw)

    monkeypatch.setattr(audit_service, "spend", check)
    assert again(boss, db, rid).status_code == 202 and free == [rid]


def test_queued_recheck_starts_clean(boss, db, probe):
    class Later:
        def submit(self, job):
            self.job = job

    rid = uuid.UUID(add(boss).json()["id"])
    db.execute(update(AuditReport).values(status="failed", created_at=now() - timedelta(days=2)))
    db.commit()
    later = Later()
    app.dependency_overrides[audit_service.get_runner] = lambda: later
    assert again(boss, db, rid).json()["report_status"] == "queued"
    left = db.execute(text("SELECT result IS NULL AND progress IS NULL AND checked_at IS NULL FROM audit_report"))
    assert left.scalar() is True
    assert boss.get(URL).json()["page"]["items"][0]["report_status"] == "queued"  # свежая, зависшей не считается
    later.job()
    assert db.get(AuditReport, rid, populate_existing=True).status == "done"


def test_old_telegram_lead_of_the_site_does_not_block_the_new_one(boss, db, probe):
    make_lead(db, "shop.ru", "telegram", "@ivan_seo", status="new")
    assert add(boss).status_code == 201 and add(boss).json() == {"error": "lead_exists"}


def test_lead_of_a_hidden_project_still_counts_as_taken(boss, db, gw, probe):
    client = Client(name="К", slug="k-1", hidden=True)
    db.add(client)
    db.commit()
    rid = uuid.UUID(add(boss).json()["id"])
    assert act(boss, db, rid, "link", project_id=str(client.id)).status_code == 200
    anna = staff_user(gw, db, "4004", "anna", sections=("leads",))
    assert anna.get(URL).json()["page"]["items"] == []
    assert add(anna).json() == {"error": "lead_exists"}


def test_only_the_leads_section_and_only_when_on(boss, db, gw, probe, monkeypatch):
    rid = lead(db)
    helper = staff_user(gw, db, "4004", "anna", sections=("clients",))
    calls = [lambda w: add(w), lambda w: note(w, db, rid), lambda w: act(boss if w is boss else w, db, rid, "reopen")
             if w is boss else w.get(f"{URL}/{rid}"), lambda w: drop(w, db, rid, uuid.uuid4())]
    assert [c(helper).json() for c in calls] == [{"error": "section_closed"}] * 4
    monkeypatch.setenv("ECHO_SALES_WORKSPACE", "off")
    assert (add(boss).status_code, note(boss, db, rid).status_code) == (404, 404)
    assert rows(db, SalesNote) == [] and len(rows(db, AuditReport)) == 1


def test_notes_are_encrypted_named_and_belong_to_the_author(boss, db, gw):
    rid = lead(db)
    r = note(boss, db, rid)
    [mine] = r.json()["notes"]
    assert (mine["text"], mine["mine"], mine["edited_at"]) == (SECRET, True, None)
    assert r.json()["names"][mine["author_id"]]
    [stored] = rows(db, SalesNote)
    assert SECRET.encode() not in stored.body_enc
    anna = staff_user(gw, db, "4004", "anna", sections=("leads",))
    seen = anna.get(f"{URL}/{rid}").json()["notes"][0]
    assert (seen["text"], seen["mine"]) == (SECRET, False)
    for r in (note(anna, db, rid, "чужое", mine["id"]), drop(anna, db, rid, mine["id"])):
        assert (r.status_code, r.json()) == (403, {"error": "not_your_note"})
    second = note(anna, db, rid, "Вторая").json()["notes"]
    assert [n["text"] for n in second] == ["Вторая", SECRET]
    assert boss.get(URL).json()["notes"] == {str(rid): {"count": 2, "last": "Вторая"}}
    changed = note(boss, db, rid, "Новый текст", mine["id"]).json()["notes"][1]
    assert changed["text"] == "Новый текст" and changed["edited_at"] and changed["at"] == mine["at"]
    assert [n["text"] for n in drop(boss, db, rid, mine["id"]).json()["notes"]] == ["Вторая"]
    log = " ".join(str(x.detail) for x in rows(db, PlatformAuditLog) if x.action == "audit_lead.note")
    assert log.count("note_id") == 4 and SECRET not in log and "Вторая" not in log
    assert [x.detail["done"] for x in rows(db, PlatformAuditLog) if x.action == "audit_lead.note"] == [
        "add", "add", "edit", "delete"]


def test_edit_and_delete_touch_only_the_named_note(boss, db):
    rid = lead(db)
    for words in ("первая", "вторая", "третья"):
        last = note(boss, db, rid, words).json()["notes"]
    middle = last[1]["id"]
    assert [n["text"] for n in note(boss, db, rid, "правка", middle).json()["notes"]] == ["третья", "правка", "первая"]
    assert [n["text"] for n in drop(boss, db, rid, middle).json()["notes"]] == ["третья", "первая"]


def test_filtered_list_carries_nothing_about_other_leads(boss, db, gw):
    anna = staff_user(gw, db, "4004", "anna", sections=("clients",))
    first, second = lead(db), make_lead(db, "b.ru", "phone", "+79990000009", status="in_work")
    for rid in (first, second):
        note(boss, db, rid)
        act(boss, db, rid, "plan", owner_id=boss.get(URL).json()["me"], next_on=None, step="шаг")
    page = boss.get(URL, params={"q": "b.ru"}).json()
    assert list(page["notes"]) == list(page["summaries"]) == [str(second)]
    outsider = db.scalar(select(AppUser.id).where(AppUser.id != uuid.UUID(page["me"])))
    assert anna.get(URL).status_code == 403 and outsider and str(outsider) not in page["names"]


def test_note_of_another_lead_and_bad_text(boss, db):
    rid, other = lead(db), lead(db)
    nid = note(boss, db, rid).json()["notes"][0]["id"]
    for r in (note(boss, db, other, "x", nid), drop(boss, db, other, nid)):
        assert (r.status_code, r.json()) == (404, {"error": "note_not_found"})
    for bad in ("", "  \n ", "я" * 2001, "a\x00b", "\u200b"):
        assert note(boss, db, rid, bad).json() == {"error": "bad_note"}
    assert note(boss, db, rid, "я" * 2000).status_code == 200
    r = note(boss, db, rid, "x", expected_lead_at="2020-01-01T00:00:00+00:00")
    assert (r.status_code, r.json()) == (409, {"error": "lead_changed"})
    new = make_lead(db, "new.ru", "phone", "+79990000001")  # не взята в работу
    old = make_lead(db, "old.ru", "telegram", status="in_work")  # Telegram со старой формы не расширяем
    gone = lead(db, days=audit_leads.RETENTION_DAYS)
    assert [note(boss, db, x).status_code for x in (new, old, gone)] == [404] * 3
    assert len(rows(db, SalesNote)) == 2


def test_telegram_lead_with_the_new_consent_is_worked_like_a_phone_one(boss, db):
    rid = make_lead(db, "new.ru", "telegram", version=audit_leads.TELEGRAM_SINCE)
    take = {"status": "in_work", "expected_lead_at": stamp(db, rid)}
    assert boss.post(f"/api/admin/audit-leads/{rid}/status", headers=H, json=take).status_code == 200
    assert [e.kind for e in rows(db, SalesEvent)] == ["start"]
    assert note(boss, db, rid).status_code == 200


@pytest.mark.parametrize("version", [None, "", "off", audit_leads.MANUAL, "2026-12-27"])
def test_no_consent_word_opens_telegram(version):
    assert audit_leads.telegram_allowed(version) is False


def test_site_funnel_counts_sites_not_checks(boss, db):
    def check(host, days=1, **kw):
        fields = {"status": "done", "site_status": "ok", **kw}
        db.add(AuditReport(key_sha256=uuid.uuid4().hex, host=host, url="https://" + host,
                           created_at=now() - timedelta(days=days), **fields))
        db.commit()

    client = Client(name="К", slug="k-1")
    db.add(client)
    db.commit()
    left = make_lead(db, "left.ru", "phone", "+79990000001")
    seen = {"expected_lead_at": stamp(db, left)}  # запись журнала о заявке с сайта из воронки ее не убирает
    assert boss.post(f"/api/admin/audit-leads/{left}/contact", headers=H, json=seen).status_code == 200
    make_lead(db, "manual.ru", version=audit_leads.MANUAL)
    check("left.ru", 3)
    check("quiet.ru", 5)
    check("quiet.ru", 2, status="failed", site_status=None)
    check("closed.ru", 4, site_status="unavailable")
    check("xn--e1afmkfd.xn--p1ai", 3, site_status="bot_check")
    check("mine.ru", client_id=client.id)
    check("staff.ru", staff_at=now())
    check("ours.ru", is_test=True)
    check("old.ru", 29)
    check("queue.ru", 0, status="running", site_status="ok")
    assert add(boss, site="gone.ru").status_code == 201
    db.execute(update(AuditReport).where(AuditReport.host == "gone.ru").values(  # как при удалении клиента
        contact_kind=None, contact_enc=None, consent_version=None, lead_at=None, lead_status=None))
    db.commit()
    site = boss.get(URL).json()["site"]
    assert [site[k] for k in ("days", "runs", "checked", "shown", "leads")] == [28, 7, 5, 4, 1]
    assert [(s["domain"], s["shown"]) for s in site["without"]] == [
        ("quiet.ru", True), ("пример.рф", True), ("closed.ru", False)]
    for i in range(sales.SITE_LIST):
        check(f"more{i}.ru")
    assert len(boss.get(URL).json()["site"]["without"]) == sales.SITE_LIST


def test_old_telegram_leads_of_the_site_are_not_extended(boss, db):
    old, new = make_lead(db, "old.ru", "telegram"), make_lead(db, "new.ru", "phone", "+79990000001")
    take = {"status": "in_work", "expected_lead_at": stamp(db, old)}
    assert boss.post(f"/api/admin/audit-leads/{old}/status", headers=H, json=take).status_code == 200
    assert rows(db, SalesEvent) == []
    for rid in (old, new):  # Telegram с сайта в работе и телефон, который еще не взяли
        r = boss.post(f"/api/admin/audit-leads/{rid}/pdf", headers=H, json={"expected_lead_at": stamp(db, rid)})
        assert r.status_code == 409
        assert boss.get(f"/api/admin/audit-leads/{rid}/proposals").json() == {"error": "proposal_unavailable"}


@pytest.mark.parametrize("how", ["erase", "claimed", "expire", "replace", "contact"])
def test_notes_leave_with_the_lead(boss, db, how):
    client = Client(name="К", slug="k-1")
    db.add(client)
    db.commit()
    rid, stays = lead(db, client=client.id if how != "erase" else None), make_lead(
        db, "b.ru", "phone", "+79990000009", status="in_work")
    note(boss, db, rid)
    act(boss, db, rid, "plan", owner_id=boss.get(URL).json()["me"], next_on=None, step=SECRET)
    note(boss, db, stays)
    if how in ("erase", "claimed"):
        r = boss.post(f"/api/admin/audit-leads/{rid}/erase", headers=H, json={"expected_lead_at": stamp(db, rid)})
        assert r.status_code == 200
    elif how == "expire":
        db.execute(update(AuditReport).where(AuditReport.id == rid).values(finished_at=now()))
        db.execute(text("ALTER TABLE audit_report DISABLE TRIGGER audit_lead_history_reset"))
        db.execute(update(AuditReport).where(AuditReport.id == rid).values(lead_at=now() - timedelta(days=400)))
        db.execute(text("ALTER TABLE audit_report ENABLE TRIGGER audit_lead_history_reset"))
        db.commit()
        assert audit_leads.purge_expired(db) == 1
    elif how == "replace":
        db.execute(update(AuditReport).where(AuditReport.id == rid).values(lead_at=now()))
        db.commit()
    else:
        r = boss.post("/api/admin/audit-leads/erase-by-contact", headers=H,
                      json={"kind": "phone", "value": "+79990000000"})
        assert r.json()["erased"] == 1
    assert [n.report_id for n in rows(db, SalesNote)] == [stays]
    assert [e for e in rows(db, SalesEvent) if e.report_id == rid] == []


def test_project_deletion_counts_and_takes_notes(boss, db):
    client = Client(name="К", slug="k-1")
    db.add(client)
    db.commit()
    rid = lead(db)
    note(boss, db, rid)
    assert act(boss, db, rid, "link", project_id=str(client.id)).status_code == 200
    note(boss, db, lead(db))
    held = client_delete._project_rows("sales_note", client.id)  # noqa: SLF001
    assert [n.report_id for n in db.scalars(select(SalesNote).where(held))] == [rid]


def test_next_step_is_kept_until_the_stage_changes(boss, db):
    rid = lead(db)
    me = boss.get(URL).json()["me"]
    day = (now() + timedelta(days=2)).date().isoformat()
    r = act(boss, db, rid, "plan", owner_id=me, next_on=day, step=" Прислать смету ")
    top = r.json()["events"][0]
    assert (top["kind"], top["step"], top["next_on"]) == ("plan", "Прислать смету", day)
    assert SECRET.encode() not in rows(db, SalesEvent)[0].step_enc
    assert boss.get(URL).json()["summaries"][str(rid)]["step"] == "Прислать смету"
    client = Client(name="К", slug="k-1")
    db.add(client)
    db.commit()
    assert act(boss, db, rid, "plan", owner_id=me, next_on=day).status_code == 422  # без step прежний шаг бы стерся
    silent = {"owner_id": me, "next_on": day, "result": "no_answer"}
    assert act(boss, db, rid, "contact", **silent).status_code == 422
    linked = act(boss, db, rid, "link", project_id=str(client.id)).json()["events"][0]
    assert (linked["step"], linked["next_on"]) == ("Прислать смету", day)  # связь с проектом шаг не трогает
    assert act(boss, db, rid, "plan", owner_id=me, next_on=None, step="я" * 201).json() == {"error": "bad_step"}
    declined = {"owner_id": me, "next_on": None, "result": "declined", "reason": "budget"}
    assert act(boss, db, rid, "contact", step="Позвонить", **declined).json() == {"error": "bad_result"}
    assert act(boss, db, rid, "contact", step=None, **{**declined, "next_on": day}).json() == {"error": "bad_result"}
    r = act(boss, db, rid, "contact", step=None, **declined)
    assert (r.json()["status"], r.json()["events"][0]["step"]) == ("done", None)


def test_finished_lead_has_no_next_step(boss, db):
    rid = lead(db)
    act(boss, db, rid, "plan", owner_id=boss.get(URL).json()["me"], next_on=None, step="Позвонить")
    done = {"status": "done", "expected_lead_at": stamp(db, rid)}
    assert boss.post(f"/api/admin/audit-leads/{rid}/status", headers=H, json=done).status_code == 200
    assert [e["step"] for e in boss.get(f"{URL}/{rid}").json()["events"]] == [None, "Позвонить"]


def test_reopen_after_the_section_was_off_drops_the_old_step(boss, db, monkeypatch):
    rid = lead(db)
    act(boss, db, rid, "plan", owner_id=boss.get(URL).json()["me"],
        next_on=now().astimezone(sales.MSK).date().isoformat(), step="Позвонить")
    monkeypatch.setenv("ECHO_SALES_WORKSPACE", "off")  # закрыли без события в истории
    done = {"status": "done", "expected_lead_at": stamp(db, rid)}
    assert boss.post(f"/api/admin/audit-leads/{rid}/status", headers=H, json=done).status_code == 200
    monkeypatch.setenv("ECHO_SALES_WORKSPACE", "on")
    top = act(boss, db, rid, "reopen").json()["events"][0]
    assert (top["kind"], top["step"], top["next_on"]) == ("start", None, None)


def test_reopen_returns_to_work_and_keeps_history(boss, db):
    rid = lead(db)
    me = boss.get(URL).json()["me"]
    assert act(boss, db, rid, "reopen").json() == {"error": "bad_transition"}
    act(boss, db, rid, "contact", owner_id=me, next_on=None, step=None, result="declined", reason="budget")
    r = act(boss, db, rid, "reopen")
    assert (r.status_code, r.json()["status"]) == (200, "in_work")
    top, before = r.json()["events"][:2]
    assert (top["kind"], top["result"], top["owner_id"]) == ("start", None, me) and before["result"] == "declined"
    log = [x.detail for x in rows(db, PlatformAuditLog) if x.action == "audit_lead.status"]
    assert log[-1] == {"before": "done", "after": "in_work"}
    act(boss, db, rid, "contact", owner_id=me, next_on=None, step=None, result="interested", reason=None)
    done = {"status": "done", "expected_lead_at": stamp(db, rid)}
    assert boss.post(f"/api/admin/audit-leads/{rid}/status", headers=H, json=done).status_code == 200
    assert act(boss, db, rid, "reopen").json()["events"][0]["result"] == "interested"  # не отказ: итог разговора верен


def test_search_and_filters(boss, db, gw, probe):
    first = uuid.UUID(add(boss, site="кафе-сад.рф").json()["id"])
    second = make_lead(db, "shop.ru", "phone", "+79990000000", status="in_work")
    new = make_lead(db, "new.ru", "phone", "+79990000001")
    note(boss, db, second, "Просила Скидку")
    me = boss.get(URL).json()["me"]
    today = now().astimezone(sales.MSK).date()
    act(boss, db, second, "plan", owner_id=me, next_on=(today + timedelta(days=1)).isoformat(), step=None)
    r = act(boss, db, first, "plan", owner_id=me, next_on=today.isoformat(), step="Отправить договор")
    assert r.json()["events"][0]["source"] == "referral"  # откуда пришла, видно и после следующих событий
    db.execute(update(AppUser).where(AppUser.id == uuid.UUID(me)).values(display_name="Катя Проверка"))
    db.commit()

    def found(query):
        page = boss.get(URL, params=query).json()["page"]
        assert page["counts"]["total"] == len(page["items"])
        return {uuid.UUID(x["id"]) for x in page["items"]}

    assert found({"q": "КАФЕ-сад"}) == {first} and found({"q": "скидк"}) == {second}
    assert found({"q": "https://www.Shop.ru/"}) == {second} and found({"q": "www.shop"}) == {second}
    assert found({"q": "shop.ru/catalog?x=1"}) == {second} and found({"q": "/"}) == found({"q": "www."}) == set()
    assert found({"q": "s/b"}) == set() and found({"q": "shop.ru?utm=1"}) == {second}
    # экран ждет отчет поиском по показанному имени: оно и то, что понимает поиск, одно и то же
    shown = boss.get(URL, params={"q": "кафе-сад.рф"}).json()["page"]["items"]
    assert [x["domain"] for x in shown] == ["кафе-сад.рф"]
    assert found({"q": "договор"}) == {first} and found({"q": "катя пров"}) == {first, second}
    assert found({"q": "9990000"}) == set() and found({"q": " "}) == {first, second, new}
    assert found({"kind": "telegram"}) == {first} and found({"kind": "phone"}) == {second, new}
    assert found({"due": "now"}) == {first} and found({"owner": "none"}) == {new}
    assert found({"q": "ru", "kind": "phone", "owner": me}) == {second}
    assert boss.get(URL, params={"kind": "email"}).json() == {"error": "bad_kind"}


def test_one_unreadable_note_does_not_close_the_section(boss, db, probe, monkeypatch):
    rid = lead(db)
    note(boss, db, rid)
    act(boss, db, rid, "plan", owner_id=boss.get(URL).json()["me"], next_on=None, step="шаг")
    monkeypatch.setenv("TOKEN_ENC_KEY", crypto.generate_key())
    assert boss.get(f"{URL}/{rid}").json()["notes"][0]["text"] is None
    assert boss.get(URL, params={"q": "просил"}).json()["page"]["items"] == []
    assert add(boss).status_code == 201  # контакт прежней заявки не прочитать: новую это не запрещает
    page = boss.get(URL, params={"q": "shop"}).json()
    assert page["notes"][str(rid)] == {"count": 1, "last": None} and page["summaries"][str(rid)]["step"] is None
    monkeypatch.setenv("TOKEN_ENC_KEY", "")
    assert (note(boss, db, rid).status_code, note(boss, db, rid).json()) == (503, {"error": "key_unavailable"})


def test_rewrap_covers_notes_and_steps(boss, db, monkeypatch):
    rid = lead(db)
    note(boss, db, rid)
    act(boss, db, rid, "plan", owner_id=boss.get(URL).json()["me"], next_on=None, step="шаг")
    import os

    old = os.environ["TOKEN_ENC_KEY"]
    monkeypatch.setenv("TOKEN_ENC_KEY_PREV", old)
    monkeypatch.setenv("TOKEN_ENC_KEY", crypto.generate_key())
    assert sales.rewrap_all(db) == (2, 0) and sales.rewrap_all(db) == (0, 0)
    monkeypatch.delenv("TOKEN_ENC_KEY_PREV")
    assert boss.get(f"{URL}/{rid}").json()["notes"][0]["text"] == SECRET


def test_backup_check_reads_notes_and_steps(boss, db, monkeypatch):
    rid = lead(db)
    note(boss, db, rid)
    act(boss, db, rid, "plan", owner_id=boss.get(URL).json()["me"], next_on=None, step="шаг")
    seen = backup_check.check(db)
    db.rollback()
    monkeypatch.setenv("TOKEN_ENC_KEY", crypto.generate_key())
    wrong = backup_check.check(db)
    db.rollback()
    for kind in ("sales_note", "sales_step"):
        assert (tuple(seen[kind]), tuple(wrong[kind])) == ((1, 0), (1, 1)), kind
