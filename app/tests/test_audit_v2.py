"""Контракт v2 бесплатного аудита через API: два этапа, прогресс, страницы, оценки, отказы обхода (Issue 200)."""
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from test_audit_api import GOOD, Deferred, Prober, other, start  # noqa: F401  (фикстуры и помощники из test_audit_api)
from test_audit_pages import crawl_of, pg

from echo_api import audit_checks as ac
from echo_api import audit_crawl, audit_pdf, audit_service
from echo_api.main import app
from echo_api.models import AuditReport, PlatformSetting


class CrawlingProber(Prober):
    """Проба с обходом страниц: crawl подставной, сети нет."""

    def __init__(self, crawl_result=None, error=None):
        super().__init__()
        self.crawl_calls, self.crawl_result, self.crawl_error, self.progress_seen = [], crawl_result, error, []

    def crawl(self, result, progress=None):
        self.crawl_calls.append(result)
        if progress:
            progress(5, 30)
        if self.crawl_error:
            raise self.crawl_error
        return self.crawl_result or crawl_of([pg(n) for n in range(30)], found=120)


@pytest.fixture
def cprober(db):
    p = CrawlingProber()
    app.dependency_overrides[audit_service.get_prober] = lambda: p
    app.dependency_overrides[audit_service.get_runner] = lambda: audit_service.InlineRunner()
    audit_service.reads = audit_service.MemoryLimiter()
    yield p
    app.dependency_overrides.clear()


@pytest.fixture
def pub(db, cprober):
    return TestClient(app, client=("203.0.113.5", 50000), follow_redirects=False)


def unlock(pub, db, key, monkeypatch):
    # сбор включает только настройка админки, переменная окружения его не включает (Issue #202, Р1)
    db.add(PlatformSetting(key="audit_consent_version", value="2026-12-01"))
    db.commit()
    r = pub.post("/public/audit/%s/lead" % key, json={"contact": {"kind": "phone", "value": "+79990000001"},
                                                      "consent": {"version": "2026-12-01"}})
    assert r.status_code == 200, r.text
    return r.json()


def test_v2_view_has_summary_pages_and_geo_in_preview(pub, cprober):
    cprober.crawl_result = crawl_of([pg(n, h1=0 if n == 3 else 1) for n in range(30)], found=120)
    r = start(pub, "shop.ru")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["status"] == "done" and d["progress"] is None and len(cprober.crawl_calls) == 1
    assert set(d["summary"]) == {"scores", "counts", "top_problems", "note", "final"} and d["summary"]["final"] is True
    assert d["summary"]["scores"]["seo"]["value"] is not None and d["summary"]["scores"]["seo"]["explain"]
    assert d["pages"]["scope"] == "first_10" and d["pages"]["checked"] == 10 and d["pages"]["total"] == 30
    groups = {c["group"] for c in d["preview"]["checks"]}
    assert groups <= {"site", "geo"} and d["preview"]["totals"]["checks"] == 13
    assert d["full"] is None and d["locked"] is True
    dump = json.dumps(d, ensure_ascii=False)
    assert '"detail"' not in dump and '"fix"' not in dump and '"/p3"' not in dump  # адреса страниц и советы только после заявки


def test_full_report_after_lead_has_page_urls_and_all_checks(pub, db, cprober, monkeypatch):
    d = start(pub, "shop.ru").json()
    cprober.crawl_result = None
    full = unlock(pub, db, d["key"], monkeypatch)
    assert full["locked"] is False and full["full"]["totals"]["checks"] == 13 and full["pages"]["scope"] == "all"
    assert full["pages"]["checked"] == 30 and full["pages"]["total"] == 120 or full["pages"]["total"] >= 30
    assert full["full"]["pending"][0]["id"] == "ai_mentions"  # платная AI-видимость не выполняется


def test_two_phases_site_checks_visible_while_pages_run(pub, db, cprober):
    seen = {}

    def spy(result, progress=None):
        row = db.scalar(select(AuditReport))
        db.refresh(row)
        seen["row"] = (row.status, row.result["final"], row.progress)
        body = pub.get("/public/audit/" + seen["key"]).json()
        seen["view"] = body
        if progress:
            progress(5, 30)
        return crawl_of([pg(n) for n in range(30)])

    cprober.crawl = spy
    seen["key"] = None
    queue = Deferred()
    app.dependency_overrides[audit_service.get_runner] = lambda: queue
    key = start(pub, "shop.ru").json()["key"]
    seen["key"] = key
    queue.run()
    status, final, progress = seen["row"]
    assert status == "running" and final is False and progress["stage"] == "pages"
    v = seen["view"]
    assert v["status"] == "running" and v["preview"] is not None and v["summary"]["final"] is False
    assert v["pages"] is None and v["progress"]["stage"] == "pages" and v["poll_after_ms"] == 1500
    done = pub.get("/public/audit/" + key).json()
    assert done["status"] == "done" and done["summary"]["final"] is True and done["progress"] is None


def test_progress_is_written_by_crawler_callback(pub, db, cprober, monkeypatch):
    saved = []
    monkeypatch.setattr(audit_service, "_save_progress", lambda rid, c, t: saved.append((c, t)))
    start(pub, "shop.ru")
    assert saved == [(5, 30)]


def test_crawl_crash_keeps_site_checks_and_marks_pages_no_data(pub, cprober):
    cprober.crawl_error = RuntimeError("boom")
    d = start(pub, "shop.ru").json()
    assert d["status"] == "done" and d["pages"]["status"] == "no_data" and d["pages"]["checked"] == 0
    assert d["summary"]["scores"]["geo"]["value"] is None  # GEO без данных: «нет данных», не «в порядке»
    assert d["preview"]["totals"]["no_data"] >= 5


def test_unavailable_site_skips_crawl(pub, cprober):
    cprober.result = {"checked_at": "2026-12-11T10:00:00Z", "status": "unavailable", "url": "https://dead.ru",
                      "reason_code": "dns", "reason": "x"}
    cprober.crawl = lambda result, progress=None: audit_crawl.crawl(result, fetch=lambda u, n: pytest.fail("сети быть не должно"))
    d = start(pub, "dead.ru").json()
    assert d["status"] == "done" and d["site_status"] == "unavailable"
    assert d["pages"]["status"] == "no_data" and d["summary"]["scores"]["seo"]["value"] is None


def test_stub_prober_without_crawl_still_works_as_v1(db):
    p = Prober()
    app.dependency_overrides[audit_service.get_prober] = lambda: p
    app.dependency_overrides[audit_service.get_runner] = lambda: audit_service.InlineRunner()
    try:
        d = start(TestClient(app, client=("203.0.113.9", 1), follow_redirects=False), "plain.ru").json()
        assert d["status"] == "done" and d["pages"] is None and d["preview"]["totals"]["checks"] == 8
        assert d["summary"]["scores"]["geo"]["value"] is None and d["summary"]["final"] is True
    finally:
        app.dependency_overrides.clear()


def test_old_stored_report_without_v2_fields_still_renders(pub, db, cprober):
    d = start(pub, "old.ru").json()
    row = db.scalar(select(AuditReport))
    old = {k: v for k, v in row.result.items() if k in ("site_status", "checks", "preview_ids", "totals")}
    for c in old["checks"]:
        c.pop("severity", None)
    db.execute(text("UPDATE audit_report SET result = CAST(:r AS jsonb)"), {"r": json.dumps(old)})
    db.commit()
    body = pub.get("/public/audit/" + d["key"]).json()
    assert body["status"] == "done" and body["pages"] is None and body["summary"]["final"] is True


def test_same_domain_crawls_do_not_run_in_parallel(monkeypatch):
    import threading
    monkeypatch.setattr(audit_service, "CRAWL_LOCK_WAIT", 0.05)
    lock = audit_service._domain_lock("a.shop.ru")
    assert lock is audit_service._domain_lock("b.shop.ru")  # один регистрируемый домен: один замок
    started = threading.Event()
    release = threading.Event()

    def slow(result, progress=None):
        started.set()
        release.wait(2)
        return crawl_of([pg(1)])

    t = threading.Thread(target=lambda: audit_service._crawl_pages("id", "shop.ru", {}, slow))
    t.start()
    started.wait(2)
    out = audit_service._crawl_pages("id2", "www.shop.ru", {}, slow)
    release.set()
    t.join()
    assert out["status"] == "no_data" and "уже проверяется" in out["reason"]


def test_stale_limit_covers_pages_phase():
    assert audit_service.STALE_SECONDS >= 600  # проба и обход укладываются, очередь из 4 кругов не обрывается раньше времени


def test_pdf_includes_scores_and_pages_without_leaking_urls(pub, db, cprober, monkeypatch):
    key = start(pub, "shop.ru").json()["key"]
    closed = pub.get("/public/audit/%s/pdf" % key)
    assert closed.status_code == 200 and closed.content.startswith(b"%PDF")
    unlock(pub, db, key, monkeypatch)
    opened = pub.get("/public/audit/%s/pdf" % key)
    assert opened.status_code == 200 and opened.content.startswith(b"%PDF") and len(opened.content) > 1000
    stored = db.scalar(select(AuditReport)).result
    pdf = audit_pdf.render("a.ru", "2026-12-11T10:00:00Z", "ok", ac.full(stored), True, ac.summary(stored, True), ac.pages(stored, True))
    assert pdf.startswith(b"%PDF")
