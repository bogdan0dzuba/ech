"""Отчеты бесплатного аудита в кабинете клиента (/api/audit, Issue #203): привязка по ключу, изоляция клиентов,
права владельца и участника, CSRF, режим «поддержка», ПДн заявки не выходят в кабинет."""
import json
import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import test_audit_api as base
import test_audit_v2 as v2
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from notify_support import client_of, web_user
from sqlalchemy import select, text

from echo_api import audit_cabinet_routes, audit_service
from echo_api import yandex_oauth as y
from echo_api.config import get_settings
from echo_api.main import app
from echo_api.models import AuditLog, AuditReport, PlatformSetting

H = {"Origin": ORIGIN}
CLAIM = "/api/audit/claim"
LIST = "/api/audit/reports"
CONSENT = "2026-12-01"
SECRET_CONTACT = "+79990000001"


@pytest.fixture(autouse=True)
def fresh_limiters():
    audit_cabinet_routes.claim_limiter = audit_service.MemoryLimiter(window=3600, maximum=20)
    audit_cabinet_routes.pdf_limiter = audit_service.MemoryLimiter(window=3600, maximum=30)
    audit_service.reads = audit_service.MemoryLimiter()


_ip = [0]


def report(db, host="example.ru", lead=False, runner=None, prober=None):
    """Отчет, запущенный посетителем лендинга. Возвращает (строка, ключ). Посетитель у каждого вызова свой."""
    _ip[0] += 1
    row = audit_service.create(db, host, "198.51.100.%d" % _ip[0], prober or base.Prober(),
                               runner or audit_service.InlineRunner())
    key = row.key
    if lead:
        db.merge(PlatformSetting(key="audit_consent_version", value=CONSENT))
        db.commit()
        audit_service.submit_lead(db, row, "198.51.100.200", "phone", SECRET_CONTACT, CONSENT, get_settings())
    return row, key


def claim(web, key, headers=H):
    return web.post(CLAIM, json={"key": key}, headers=headers)


@pytest.fixture
def owner(web, gw, db):
    sign_in(web)
    return web, client_of(db, "ivan")


def test_requires_login(owner, db):
    _, key = report(db)
    anon = TestClient(app)
    row = db.scalar(select(AuditReport))
    assert anon.post(CLAIM, json={"key": key}, headers=H).status_code == 401
    for path in (LIST, f"{LIST}/{row.id}", f"{LIST}/{row.id}/pdf"):
        assert anon.get(path).status_code == 401, path
    assert db.get(AuditReport, row.id, populate_existing=True).client_id is None


def test_csrf_claim_needs_cabinet_origin(owner, db):
    web, _ = owner
    row, key = report(db)
    for headers in ({}, {"Origin": "https://evil.example"}, {"Origin": "https://echo-ai.tech"}):
        r = claim(web, key, headers)
        assert (r.status_code, r.json()) == (403, {"error": "forbidden_origin"}), headers
    assert db.get(AuditReport, row.id, populate_existing=True).client_id is None
    assert claim(web, key).status_code == 200


def test_claim_then_list_and_locked_detail(owner, db):
    """Решение 59 действует всегда: привязка полный отчет не открывает, клиент видит открытую треть."""
    web, client = owner
    row, key = report(db)
    r = claim(web, key)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["claimed"] is True and body["report"]["id"] == str(row.id)
    assert body["report"]["domain"] == "example.ru" and body["report"]["totals"]["problems"] == 2
    db.expire_all()
    stored = db.get(AuditReport, row.id)
    assert stored.client_id == client.id and stored.claimed_at is not None
    assert web.get(LIST).json()[0]["id"] == str(row.id)
    d = web.get(f"{LIST}/{row.id}").json()
    assert d["status"] == "done" and d["domain"] == "example.ru" and d["claimed_at"]
    assert d["locked"] is True and d["full"] is None  # без контакта полного отчета нет
    assert len(d["preview"]["checks"]) == 3 and all("fix" not in c and "detail" not in c for c in d["preview"]["checks"])
    assert d["preview"]["totals"]["problems"] == 2 and d["lead"] == {"open": False}
    assert d["pdf_url"] == f"/api/audit/reports/{row.id}/pdf"
    assert "key" not in d
    assert key not in json.dumps([body, d])  # ключ в ответах кабинета не возвращается
    assert "fix" not in json.dumps(d)  # советов закрытой части нет нигде в ответе
    pdf = web.get(d["pdf_url"])
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf" and pdf.content[:4] == b"%PDF"
    assert len(pdf.content) < len(unlocked_pdf(db))  # PDF без заявки короче полного


def unlocked_pdf(db):
    from echo_api import audit_checks, audit_pdf
    row = db.scalar(select(AuditReport))
    return audit_pdf.render("example.ru", "2026-12-09T10:00:00Z", row.site_status, audit_checks.full(row.result), True)


def test_full_detail_and_pdf_only_after_lead(owner, db):
    web, _ = owner
    row, key = report(db, lead=True)
    claim(web, key)
    d = web.get(f"{LIST}/{row.id}").json()
    assert d["locked"] is False and len(d["full"]["checks"]) == 8
    assert all("fix" in c and "detail" in c for c in d["full"]["checks"])
    assert d["lead"] == {"open": True} and "consent" not in json.dumps(d)
    assert web.get(d["pdf_url"]).status_code == 200
    preview = web.get(d["pdf_url"] + "?scope=preview")
    full = web.get(d["pdf_url"] + "?scope=full")
    assert preview.content.startswith(b"%PDF") and full.content.startswith(b"%PDF")
    assert len(preview.content) < len(full.content)
    assert "no-store" in full.headers["cache-control"]


def test_cabinet_pdf_keeps_the_publications(owner, db, monkeypatch):
    web, _ = owner
    row, key = report(db, lead=True)
    claim(web, key)
    row = db.get(AuditReport, row.id)
    row.site_status, row.result = "ok", {**row.result, "activity": {"telegram": {"status": "ok"}}}
    db.commit()
    seen = []
    monkeypatch.setattr(audit_cabinet_routes.audit_pdf, "render", lambda *a, **k: seen.append(k["activity"]) or b"%PDF-test")
    assert web.get(f"{LIST}/{row.id}/pdf").status_code == 200
    assert seen == [{"telegram": {"status": "ok"}}]


def test_expired_lead_closes_claimed_report_and_pdf_before_cleanup(owner, db):
    web, client = owner
    row, key = report(db, lead=True)
    assert claim(web, key).status_code == 200
    path = f"{LIST}/{row.id}"
    opened = web.get(path + "/pdf")
    assert opened.status_code == 200 and opened.content.startswith(b"%PDF")

    row.lead_at = datetime.now(UTC) - timedelta(days=365, seconds=1)
    db.commit()
    preview = web.get(path).json()
    assert preview["locked"] is True and preview["full"] is None and preview["preview"]["checks"]
    closed = web.get(path + "/pdf")
    assert closed.status_code == 200 and closed.content.startswith(b"%PDF")
    assert len(closed.content) < len(opened.content)
    denied = web.get(path + "/pdf?scope=full")
    assert denied.status_code == 409 and denied.json() == {"error": "report_locked"}
    assert web.get(LIST).json()[0]["totals"] == preview["preview"]["totals"]
    db.refresh(row)
    assert row.client_id == client.id and row.contact_enc is not None


def test_lead_after_claim_unlocks_cabinet_report(owner, db):
    """Клиент привязал отчет, потом оставил контакт на лендинге (тот же ключ): кабинет открывает полный отчет."""
    web, _ = owner
    row, key = report(db)
    claim(web, key)
    assert web.get(f"{LIST}/{row.id}").json()["full"] is None
    db.merge(PlatformSetting(key="audit_consent_version", value=CONSENT))
    db.commit()
    audit_service.submit_lead(db, db.get(AuditReport, row.id), "198.51.100.201", "phone", SECRET_CONTACT, CONSENT,
                              get_settings())
    assert len(web.get(f"{LIST}/{row.id}").json()["full"]["checks"]) == 8


def test_claim_is_logged_without_key_or_domain(owner, db):
    web, client = owner
    row, key = report(db)
    claim(web, key)
    logs = list(db.scalars(select(AuditLog).where(AuditLog.client_id == client.id)))
    assert [(x.action, x.actor_role, x.object_id) for x in logs] == [("audit_claimed", "client", str(row.id))]
    assert key not in json.dumps([x.detail for x in logs]) and "example" not in json.dumps([x.detail for x in logs])


def test_repeat_claim_is_harmless(owner, db):
    web, client = owner
    row, key = report(db)
    first = claim(web, key).json()
    again = claim(web, key)
    assert again.status_code == 200 and again.json()["claimed"] is False
    assert again.json()["report"]["claimed_at"] == first["report"]["claimed_at"]
    assert len(web.get(LIST).json()) == 1
    assert len(list(db.scalars(select(AuditLog).where(AuditLog.client_id == client.id)))) == 1


def test_other_client_cannot_claim_or_read(owner, db, gw):
    web, client = owner
    row, key = report(db)
    claim(web, key)
    petr = web_user(gw, "2002", "petr")
    petr_client = client_of(db, "petr")
    unknown = claim(petr, audit_service.new_key())
    stolen = claim(petr, key)
    assert (stolen.status_code, stolen.json()) == (404, {"error": "not_found"})
    assert (stolen.status_code, stolen.json()) == (unknown.status_code, unknown.json())  # чужой не отличить от несуществующего
    assert petr.get(LIST).json() == []
    nowhere = f"{LIST}/{uuid.uuid4()}"
    for suffix in ("", "/pdf"):
        theirs, ghost = petr.get(f"{LIST}/{row.id}{suffix}"), petr.get(nowhere + suffix)
        assert (theirs.status_code, theirs.json()) == (404, {"error": "not_found"}), suffix
        assert (theirs.status_code, theirs.json()) == (ghost.status_code, ghost.json()), suffix
    assert petr.get(f"{LIST}/not-a-uuid").status_code == 404
    db.expire_all()
    assert db.get(AuditReport, row.id).client_id == client.id and petr_client.id != client.id
    assert web.get(f"{LIST}/{row.id}").status_code == 200  # владелец по-прежнему видит


def test_each_client_sees_only_own_reports(owner, db, gw):
    web, _ = owner
    mine, my_key = report(db, "mine.ru")
    theirs, their_key = report(db, "theirs.ru")
    claim(web, my_key)
    petr = web_user(gw, "2002", "petr")
    assert claim(petr, their_key).status_code == 200
    assert [r["domain"] for r in web.get(LIST).json()] == ["mine.ru"]
    assert [r["domain"] for r in petr.get(LIST).json()] == ["theirs.ru"]
    assert web.get(f"{LIST}/{theirs.id}").status_code == 404


def test_parallel_claims_one_winner(owner, db, gw):
    web, client = owner
    petr = web_user(gw, "2002", "petr")
    row, key = report(db)
    out, gate = [], threading.Barrier(2)

    def go(c):
        gate.wait()
        out.append(claim(c, key).status_code)

    threads = [threading.Thread(target=go, args=(c,)) for c in (web, petr)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(out) == [200, 404]
    db.expire_all()
    winner = db.get(AuditReport, row.id).client_id
    assert winner in (client.id, client_of(db, "petr").id)
    assert len(web.get(LIST).json()) + len(petr.get(LIST).json()) == 1


def test_claim_does_not_unlock_public_key_or_touch_lead(owner, db):
    web, _ = owner
    row, key = report(db)
    claim(web, key)
    pub = TestClient(app, client=("203.0.113.9", 5000), follow_redirects=False)
    body = pub.get(f"/public/audit/{key}").json()
    assert body["locked"] is True and body["full"] is None  # привязка не открывает полный отчет по публичному ключу
    assert db.get(AuditReport, row.id, populate_existing=True).lead_at is None


def test_lead_contact_never_reaches_cabinet(owner, db):
    web, _ = owner
    row, key = report(db, lead=True)
    assert db.get(AuditReport, row.id, populate_existing=True).lead_status == "new"
    answers = [claim(web, key), web.get(LIST), web.get(f"{LIST}/{row.id}"), web.get(f"{LIST}/{row.id}/pdf")]
    for r in answers:
        assert r.status_code == 200
        text_ = r.text
        assert SECRET_CONTACT not in text_ and CONSENT not in text_
        assert "contact" not in text_ and "consent" not in text_
    db.expire_all()
    after = db.get(AuditReport, row.id)
    assert after.lead_status == "new" and after.contact_enc is not None  # заявка менеджера не тронута


def test_member_reads_but_cannot_claim(owner, db):
    web, client = owner
    row, key = report(db)
    claim(web, key)
    _, key2 = report(db, "second.ru")
    db.execute(text("UPDATE membership SET role = 'member'"))
    db.commit()
    assert web.get(LIST).status_code == 200 and web.get(f"{LIST}/{row.id}").status_code == 200
    r = claim(web, key2)
    assert (r.status_code, r.json()) == (403, {"error": "owner_only"})
    assert db.scalar(select(AuditReport.client_id).where(AuditReport.host == "second.ru")) is None


def test_support_mode_cannot_read_or_claim(web, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    cid = petr.get("/api/me").json()["client"]["id"]
    row, key = report(db)
    assert claim(petr, key).status_code == 200
    assert web.post("/api/support/start", json={"client_id": cid, "reason": "Проверка"}, headers=H).status_code == 200
    for path in (LIST, f"{LIST}/{row.id}", f"{LIST}/{row.id}/pdf"):
        r = web.get(path)
        assert (r.status_code, r.json()) == (403, {"error": "support_forbidden"}), path
    _, key2 = report(db, "second.ru")
    r = claim(web, key2)
    assert (r.status_code, r.json()) == (403, {"error": "support_read_only"})
    assert db.scalar(select(AuditReport.client_id).where(AuditReport.host == "second.ru")) is None


@pytest.mark.parametrize("key", ["", "short", "A" * 42, "A" * 44, "A" * 42 + "!", "../" + "A" * 40, "A" * 20 + "\n" + "A" * 22])
def test_bad_key_format_is_422(owner, key):
    web, _ = owner
    r = claim(web, key)
    assert (r.status_code, r.json()) == (422, {"error": "bad_key"})


def test_bad_body_shapes(owner):
    web, _ = owner
    for body in ({}, {"key": 5}, {"key": None}, {"key": "A" * 500}, [], "x"):
        r = web.post(CLAIM, json=body, headers=H)
        assert (r.status_code, r.json()) == (422, {"error": "invalid_request"}), body


def test_claimed_limit_per_client(owner, db, monkeypatch):
    web, _ = owner
    monkeypatch.setattr(audit_service, "MAX_CLAIMED", 2)
    keys = [report(db, "s%d.ru" % i)[1] for i in range(3)]
    assert [claim(web, k).status_code for k in keys] == [200, 200, 409]
    assert claim(web, keys[0]).status_code == 200  # уже свой: повтор не считается новым
    assert claim(web, keys[2]).json() == {"error": "limit_reached"}


def test_claim_rate_limit(owner, db):
    web, _ = owner
    audit_cabinet_routes.claim_limiter = audit_service.MemoryLimiter(window=3600, maximum=2)
    assert [claim(web, audit_service.new_key()).status_code for _ in range(2)] == [404, 404]
    r = claim(web, audit_service.new_key())
    assert r.status_code == 429 and r.json() == {"error": "rate_limited"} and int(r.headers["retry-after"]) > 0


def test_report_in_progress_is_honest(owner, db):
    web, _ = owner
    queue = base.Deferred()
    row, key = report(db, runner=queue)
    assert claim(web, key).status_code == 200
    d = web.get(f"{LIST}/{row.id}").json()
    assert d["status"] == "queued" and d["full"] is None and d["poll_after_ms"] == 1500
    assert web.get(LIST).json()[0]["totals"] is None  # нет данных, а не нули
    assert web.get(f"{LIST}/{row.id}/pdf").json() == {"error": "not_ready"}
    queue.run()
    assert web.get(f"{LIST}/{row.id}").json()["status"] == "done"


def test_stale_report_is_reported_as_failed(owner, db):
    web, _ = owner
    row, key = report(db, runner=base.Deferred())
    db.execute(text("UPDATE audit_report SET created_at = now() - interval '1 hour'"))
    db.commit()
    assert claim(web, key).status_code == 200
    d = web.get(f"{LIST}/{row.id}").json()
    assert d["status"] == "failed" and d["error"]["code"] == "timeout" and d["full"] is None


def test_claim_works_when_signup_is_closed(owner, db, monkeypatch):
    web, _ = owner
    monkeypatch.setenv("ECHO_SIGNUP", "closed")  # привязка это действие уже вошедшего клиента, а не регистрация
    _, key = report(db)
    assert claim(web, key).status_code == 200


def test_claimed_report_survives_purge_and_unclaimed_goes_with_client(owner, db):
    web, client = owner
    row, key = report(db)
    other_row, _ = report(db, "other.ru")
    claim(web, key)
    db.execute(text("UPDATE audit_report SET created_at = now() - interval '40 days'"))
    db.commit()
    audit_service.housekeeping(db)
    ids = set(db.scalars(select(AuditReport.id)))
    assert ids == {row.id}  # привязанный остался, чужой непривязанный без заявки удален
    db.execute(text("DELETE FROM client WHERE id = :c"), {"c": client.id})
    db.commit()
    assert db.get(AuditReport, row.id, populate_existing=True).client_id is None  # отчет не удаляется каскадом


def test_pasted_key_with_spaces_is_trimmed(owner, db):
    web, _ = owner
    _, key = report(db)
    assert claim(web, "  %s\n" % key).status_code == 200
    with pytest.raises(audit_service.AuditError):  # сервисная функция строгая: пробелы срезает только маршрут
        audit_service.claim(db, key + "\n", client_of(db, "ivan").id)


def test_list_totals_match_card_for_locked_report(owner, db):
    web, _ = owner
    row, key = report(db)
    claim(web, key)
    listed = web.get(LIST).json()[0]["totals"]
    card = web.get(f"{LIST}/{row.id}").json()["preview"]["totals"]
    assert listed == card and card["hidden"] == 5  # список не говорит «скрытого нет»


CHECK = "/api/audit/claim/check"


def test_claim_check_writes_nothing_and_shows_domain(owner, db):
    web, client = owner
    row, key = report(db, "visible.ru")
    r = web.post(CHECK, json={"key": key}, headers=H)
    assert r.status_code == 200 and r.json()["already"] is False
    assert r.json()["report"]["domain"] == "visible.ru" and key not in r.text
    db.expire_all()
    assert db.get(AuditReport, row.id).client_id is None  # без нажатия «Привязать» ничего не привязано
    assert web.get(LIST).json() == []
    assert not list(db.scalars(select(AuditLog).where(AuditLog.client_id == client.id)))
    claim(web, key)
    assert web.post(CHECK, json={"key": key}, headers=H).json()["already"] is True


def test_claim_check_hides_foreign_reports_and_obeys_rules(owner, db, gw):
    web, _ = owner
    row, key = report(db, "private.ru")
    claim(web, key)
    petr = web_user(gw, "2002", "petr")
    foreign = petr.post(CHECK, json={"key": key}, headers=H)
    unknown = petr.post(CHECK, json={"key": audit_service.new_key()}, headers=H)
    assert (foreign.status_code, foreign.json()) == (404, {"error": "not_found"}) == (unknown.status_code, unknown.json())
    assert "private" not in foreign.text
    assert petr.post(CHECK, json={"key": "bad"}, headers=H).status_code == 404
    assert TestClient(app).post(CHECK, json={"key": key}, headers=H).status_code == 401
    assert web.post(CHECK, json={"key": key}).status_code == 403  # CSRF: без Origin кабинета нельзя
    db.execute(text("UPDATE membership SET role = 'member' WHERE user_id IN (SELECT id FROM app_user WHERE yandex_login = 'ivan')"))
    db.commit()
    assert web.post(CHECK, json={"key": key}, headers=H).json() == {"error": "owner_only"}


def test_claim_for_deleted_client_is_404_not_500(owner, db):
    _, key = report(db)
    with pytest.raises(audit_service.AuditError) as e:
        audit_service.claim(db, key, uuid.uuid4())  # клиента нет (удален между проверкой сессии и привязкой)
    assert (e.value.code, e.value.status) == ("not_found", 404)
    assert db.scalar(select(AuditReport.client_id)) is None


# ---------------------------------------------------------------- контракт v2 (решение 71): оценки, страницы, прогресс

def test_v2_detail_locked_then_unlocked(owner, db):
    web, _ = owner
    row, key = report(db, "shop.ru", prober=v2.CrawlingProber())
    claim(web, key)
    d = web.get(f"{LIST}/{row.id}").json()
    assert d["summary"]["scores"]["seo"]["value"] is not None and d["summary"]["final"] is True
    assert d["pages"]["scope"] == "first_10" and d["pages"]["checked"] == 10 and d["progress"] is None
    assert d["locked"] is True and d["full"] is None
    dump = json.dumps(d, ensure_ascii=False)
    assert '"fix"' not in dump and '"detail"' not in dump and "/p3" not in dump  # закрытая часть и адреса страниц не в ответе
    assert key not in dump
    listed = web.get(LIST).json()[0]
    assert listed["scores"]["seo"]["value"] == d["summary"]["scores"]["seo"]["value"]
    _consent(db)
    audit_service.submit_lead(db, db.get(AuditReport, row.id), "198.51.100.230", "phone", SECRET_CONTACT, CONSENT,
                              get_settings())
    full = web.get(f"{LIST}/{row.id}").json()
    assert full["locked"] is False and full["pages"]["scope"] == "all" and full["pages"]["checked"] == 30
    assert full["full"]["totals"]["checks"] == 13  # после заявки открыты все проверки, включая GEO
    assert SECRET_CONTACT not in json.dumps(full) and CONSENT not in json.dumps(full)  # слово «contact» бывает в тексте проверок


def _consent(db):
    db.merge(PlatformSetting(key="audit_consent_version", value=CONSENT))
    db.commit()
    return True


def test_v2_progress_and_preview_while_pages_run(owner, db):
    web, _ = owner
    seen = {}
    queue = base.Deferred()
    prober = v2.CrawlingProber()

    def spy(result, progress=None):
        seen["view"] = web.get(f"{LIST}/{seen['id']}").json()
        return v2.crawl_of([v2.pg(n) for n in range(30)], found=120)

    prober.crawl = spy
    row, key = report(db, "shop.ru", runner=queue, prober=prober)
    seen["id"] = str(row.id)
    claim(web, key)
    queue.run()
    v = seen["view"]
    assert v["status"] == "running" and v["preview"] is not None and v["summary"]["final"] is False
    assert v["pages"] is None and v["progress"]["stage"] == "pages" and v["full"] is None
    done = web.get(f"{LIST}/{row.id}").json()
    assert done["status"] == "done" and done["summary"]["final"] is True and done["progress"] is None


def test_cabinet_pdf_carries_v2_summary_and_pages(owner, db, monkeypatch):
    web, _ = owner
    row, key = report(db, "shop.ru", prober=v2.CrawlingProber())
    claim(web, key)
    seen = {}
    real = audit_cabinet_routes.audit_pdf.render

    def spy(*args, **kw):
        seen.update(kw, args=args)
        return real(*args, **kw)

    monkeypatch.setattr(audit_cabinet_routes.audit_pdf, "render", spy)
    r = web.get(f"{LIST}/{row.id}/pdf")
    assert r.status_code == 200 and r.content[:4] == b"%PDF"
    assert seen["summary"]["scores"]["seo"]["value"] is not None and seen["pages"]["scope"] == "first_10"
    assert seen["args"][4] is False  # до заявки закрытая часть
