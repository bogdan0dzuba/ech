"""Открытый адрес бесплатного аудита /public/audit (решение 59): ключ, лимиты, SSRF, CORS, заявка, PDF."""
import json
import logging
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from echo_api import audit_pdf, audit_service, site_probe
from echo_api.main import app
from echo_api.models import AuditHit, AuditReport, PlatformSetting

LANDING = "https://echo-ai.tech"
GOOD = {
    "checked_at": "2026-12-09T10:00:00Z", "status": "ok", "url": "https://example.ru",
    "response": {"status": 200, "redirects": [], "elapsed_ms": 400},
    "engine": {"value": "wordpress"}, "metrika": {"status": "found", "ids": ["12345678"]},
    "noindex": {"status": "ok", "noindex": True, "reasons": ["meta"]},
    "https": {"status": "ok", "final_https": True, "http_redirects_to_https": True},
    "robots": {"status": "ok", "exists": True, "blocks_all": False, "blocks_yandex": False, "sitemaps": []},
    "sitemap": {"status": "ok", "exists": False},
}


class Prober:
    def __init__(self):
        self.calls, self.result, self.error = [], GOOD, None

    def __call__(self, url):
        self.calls.append(url)
        if self.error:
            raise self.error
        return self.result


class Deferred:
    """Очередь без выполнения: проверка не началась."""

    def __init__(self):
        self.jobs = []

    def submit(self, fn):
        self.jobs.append(fn)

    def run(self):
        while self.jobs:
            self.jobs.pop(0)()


@pytest.fixture
def prober():
    p = Prober()
    app.dependency_overrides[audit_service.get_prober] = lambda: p
    app.dependency_overrides[audit_service.get_runner] = lambda: audit_service.InlineRunner()
    audit_service.reads = audit_service.MemoryLimiter()
    yield p
    app.dependency_overrides.clear()


@pytest.fixture
def pub(db, prober):
    return TestClient(app, client=("203.0.113.5", 50000), follow_redirects=False)


def other(ip):
    return TestClient(app, client=(ip, 50000), follow_redirects=False)


def start(c, url="example.ru", **kw):
    return c.post("/public/audit", json={"url": url}, **kw)


def test_create_poll_and_preview_only(pub, prober, db):
    r = start(pub)
    assert r.status_code == 200, r.text  # InlineRunner: проверка уже готова
    body = r.json()
    assert len(body["key"]) == 43 and body["status"] == "done" and body["domain"] == "example.ru"
    assert body["locked"] is True and body["full"] is None
    assert [c["id"] for c in body["preview"]["checks"]] == ["noindex", "sitemap", "robots"]
    assert body["preview"]["totals"]["problems"] == 2 and body["preview"]["totals"]["hidden"] == 5
    text_ = json.dumps(body["preview"], ensure_ascii=False)
    for secret in ("detail", "fix", "weight", "metrika", "speed", "engine", "response", "https"):
        assert secret not in text_.replace('"problems"', "")
    again = pub.get("/public/audit/" + body["key"])
    assert again.status_code == 200 and again.json()["preview"] == body["preview"]
    assert prober.calls == ["https://example.ru"]
    assert again.headers["cache-control"] == "no-store" and again.headers["referrer-policy"] == "no-referrer"


def test_key_is_not_stored_and_one_key_one_report(pub, db):
    a = start(pub, "alpha.ru").json()
    b = start(pub, "beta.ru").json()
    assert a["key"] != b["key"]
    assert pub.get("/public/audit/" + a["key"]).json()["domain"] == "alpha.ru"
    assert pub.get("/public/audit/" + b["key"]).json()["domain"] == "beta.ru"
    dump = " ".join(str(v) for row in db.execute(text("SELECT * FROM audit_report")).all() for v in row)
    assert a["key"] not in dump and b["key"] not in dump
    row = db.scalar(select(AuditReport).where(AuditReport.host == "alpha.ru"))
    assert row.key_sha256 == audit_service.key_hash(a["key"])


def test_bad_and_unknown_keys_are_404(pub):
    real = start(pub).json()["key"]
    for key in ("short", "x" * 43, "x" * 44, real[:-1] + ("A" if real[-1] != "A" else "B"), "a b"):
        r = pub.get("/public/audit/" + key)
        assert r.status_code == 404 and r.json() == {"error": "not_found"}, key
    assert pub.get("/public/audit/%s/pdf" % ("y" * 43)).status_code == 404
    assert pub.post("/public/audit/%s/lead" % ("y" * 43), json={"contact": {"kind": "phone", "value": "+79990001122"}}
                    ).status_code == 404


@pytest.mark.parametrize("url", [
    "http://127.0.0.1", "localhost", "169.254.169.254", "http://10.0.0.1/admin", "192.168.1.1", "[::1]",
    "http://user:pw@example.ru", "ftp://example.ru", "example.ru:8080", "https://example.ru:22/", "0x7f.1", "2130706433",
    "", "   ", "no-dot", "a" * 300, "http://[fe80::1]/", "gopher://x.ru", "file:///etc/passwd", "exa mple.ru",
])
def test_bad_addresses_never_reach_the_network(pub, prober, url):
    r = start(pub, url)
    assert r.status_code in (422,), (url, r.status_code, r.text)
    assert prober.calls == []


def test_only_site_root_is_probed(pub, prober):
    start(pub, "https://www.Example.ru/some/page?q=1#x")
    assert prober.calls == ["https://www.example.ru"]


def test_real_probe_blocks_internal_resolution(pub, db, monkeypatch):
    """Имя сайта указывает на внутренний адрес: настоящая проба (не подмена) отказывает, отчет честно «нет данных»."""
    def real(url):
        return site_probe.probe(url, resolver=lambda host, port, timeout=None: ["10.0.0.5"])

    app.dependency_overrides[audit_service.get_prober] = lambda: real
    body = start(pub, "evil.example.ru").json()
    assert body["status"] == "done" and body["site_status"] == "unavailable"
    assert body["preview"]["totals"]["problems"] == 0
    assert all(c["status"] == "no_data" for c in body["preview"]["checks"])


def test_visitor_limit_by_ip_and_ipv6_network(pub, prober):
    for i in range(6):
        assert start(pub, "site%d.ru" % i).status_code == 200
    r = start(pub, "site7.ru")
    assert r.status_code == 429 and r.json() == {"error": "rate_limited", "scope": "visitor"}
    assert int(r.headers["retry-after"]) > 0
    assert start(other("203.0.113.6"), "site7.ru").status_code == 200  # другой посетитель не пострадал
    six = [other("2001:db8:1:1:%x::1" % i) for i in range(1, 8)]  # одна сеть /64, разные адреса
    codes = [start(c, "v6-%d.ru" % i).status_code for i, c in enumerate(six)]
    assert codes == [200] * 6 + [429]


def test_fresh_check_of_same_site_is_shared_without_new_crawl(pub, prober):
    keys = []
    for i in range(5):
        r = start(other("198.51.100.%d" % (i + 1)), "same.ru")
        assert r.status_code == 200
        keys.append(r.json())
    assert len(prober.calls) == 1
    assert len({k["key"] for k in keys}) == 5 and len({k["checked_at"] for k in keys}) == 1


def test_domain_limit_counts_real_crawls_only(pub, db, prober):
    for i in range(3):
        assert start(other("198.51.100.%d" % (i + 1)), "target.ru").status_code == 200
        db.execute(text("UPDATE audit_report SET finished_at = now() - interval '1 hour'"))  # свежесть вышла
        db.commit()
    assert len(prober.calls) == 3
    r = start(other("198.51.100.9"), "target.ru")
    assert r.status_code == 429 and r.json()["scope"] == "domain" and len(prober.calls) == 3
    assert start(other("198.51.100.9"), "www.target.ru").status_code == 429  # www тот же сайт
    assert start(other("198.51.100.9"), "another.ru").status_code == 200


def test_global_ceiling_and_pending_queue(pub, db, prober, monkeypatch):
    monkeypatch.setattr(audit_service, "LIMIT_GLOBAL", ((3600, 2),))
    assert start(other("198.51.100.1"), "g1.ru").status_code == 200
    assert start(other("198.51.100.2"), "g2.ru").status_code == 200
    r = start(other("198.51.100.3"), "g3.ru")
    assert r.status_code == 503 and r.json() == {"error": "busy"} and int(r.headers["retry-after"]) > 0
    assert len(prober.calls) == 2


def test_queue_is_bounded_and_progress_is_honest(pub, db, prober, monkeypatch):
    queue = Deferred()
    app.dependency_overrides[audit_service.get_runner] = lambda: queue
    monkeypatch.setattr(audit_service, "MAX_PENDING", 2)
    a = start(other("198.51.100.1"), "q1.ru")
    b = start(other("198.51.100.2"), "q2.ru")
    assert a.status_code == 202 and a.json()["status"] == "queued" and a.json()["preview"] is None
    assert a.json()["poll_after_ms"] > 0
    c = start(other("198.51.100.3"), "q3.ru")
    assert c.status_code == 503 and c.json() == {"error": "busy"}
    queue.run()
    assert pub.get("/public/audit/" + a.json()["key"]).json()["status"] == "done"
    assert pub.get("/public/audit/" + b.json()["key"]).json()["preview"] is not None
    assert start(other("198.51.100.3"), "q3.ru").status_code == 202  # очередь освободилась


def test_stuck_check_becomes_honest_failure(pub, db, prober):
    queue = Deferred()
    app.dependency_overrides[audit_service.get_runner] = lambda: queue
    key = start(pub, "stuck.ru").json()["key"]
    db.execute(text("UPDATE audit_report SET created_at = now() - interval '20 minutes'"))
    db.commit()
    body = pub.get("/public/audit/" + key).json()
    assert body["status"] == "failed" and body["error"]["code"] == "timeout" and body["preview"] is None
    queue.run()  # поздно проснувшаяся задача не воскрешает оборванный отчет
    assert pub.get("/public/audit/" + key).json()["status"] == "failed"


def test_prober_crash_is_failure_not_500(pub, prober):
    prober.error = RuntimeError("boom")
    body = start(pub, "crash.ru").json()
    assert body["status"] == "failed" and body["error"]["code"] == "internal" and "boom" not in json.dumps(body)


def test_http_fallback_only_for_bare_domain_without_https(pub, prober):
    dead = {"checked_at": "2026-12-09T10:00:00Z", "status": "unavailable", "reason_code": "connection", "reason": "x"}

    class Sequence:
        def __init__(self, *results):
            self.calls, self.results = [], list(results)

        def __call__(self, url):
            self.calls.append(url)
            return self.results.pop(0)

    seq = Sequence(dead, GOOD)
    app.dependency_overrides[audit_service.get_prober] = lambda: seq
    assert start(pub, "plain.ru").json()["status"] == "done"
    assert seq.calls == ["https://plain.ru", "http://plain.ru"]
    seq = Sequence(dead, GOOD)
    start(other("198.51.100.8"), "https://explicit.ru")
    assert seq.calls == ["https://explicit.ru"]  # схему указал сам посетитель: не подменяем


def test_origin_and_cors(pub, prober):
    assert start(pub, headers={"Origin": "https://evil.example"}).status_code == 403
    assert prober.calls == []
    ok = start(pub, headers={"Origin": LANDING})
    assert ok.status_code == 200 and ok.headers["access-control-allow-origin"] == LANDING
    assert "access-control-allow-credentials" not in ok.headers
    assert "Retry-After" in ok.headers["access-control-expose-headers"]  # сайт читает время ожидания при 429
    key = ok.json()["key"]
    assert pub.post("/public/audit/%s/lead" % key, headers={"Origin": "https://evil.example"},
                    json={"contact": {"kind": "phone", "value": "+79990001122"}}).status_code == 403
    pre = pub.options("/public/audit", headers={"Origin": LANDING, "Access-Control-Request-Method": "POST",
                                                "Access-Control-Request-Headers": "content-type"})
    assert pre.status_code == 200 and pre.headers["access-control-allow-origin"] == LANDING
    assert "access-control-allow-credentials" not in pre.headers
    bad = pub.options("/public/audit", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert bad.status_code == 400
    # кабинет не изменился: лендинг к /api не допущен, кабинет допущен и с cookie
    assert pub.options("/api/me", headers={"Origin": LANDING, "Access-Control-Request-Method": "GET"}).status_code == 400
    cab = pub.options("/api/me", headers={"Origin": "https://app.echo-ai.tech", "Access-Control-Request-Method": "GET"})
    assert cab.status_code == 200 and cab.headers["access-control-allow-credentials"] == "true"
    assert pub.get("/public/audit/" + key, headers={"Origin": "https://evil.example"}).headers.get(
        "access-control-allow-origin") is None


def test_read_limiter_unit():
    t = [0.0]
    lim = audit_service.MemoryLimiter(window=60, maximum=3, cap=2, clock=lambda: t[0])
    assert [lim.allow("a") for _ in range(3)] == [None, None, None]
    assert lim.allow("a") == 60
    t[0] = 61
    assert lim.allow("a") is None
    assert lim.allow("b") is None
    assert lim.allow("c") is None and len(lim._hits) <= 2  # корзин больше потолка: вытеснена давняя, новый не заблокирован
    for i in range(50):
        assert lim.allow("flood%d" % i) is None and len(lim._hits) <= 2  # память не растет


def test_polling_is_limited_per_visitor(pub, prober):
    key = start(pub).json()["key"]
    audit_service.reads = audit_service.MemoryLimiter(window=60, maximum=5)
    codes = [pub.get("/public/audit/" + key).status_code for _ in range(7)]
    assert codes[:5] == [200] * 5 and codes[5:] == [429, 429]
    assert other("203.0.113.77").get("/public/audit/" + key).status_code == 200


# ---------------------------------------------------------------- заявка

@pytest.fixture
def leads_on(db, monkeypatch):
    """Сбор включен настройкой админки (platform_setting). Переменная окружения сбор не включает (Issue #202, Р1)."""
    db.add(PlatformSetting(key="audit_consent_version", value="2026-12-10"))
    db.commit()


@pytest.mark.parametrize("version,ok", [("2026-12-27", False), ("2026-12-28", True), ("2027-01-15", True)])
def test_telegram_name_needs_the_consent_that_names_it(pub, db, version, ok):
    db.add(PlatformSetting(key="audit_consent_version", value=version))
    db.commit()
    key = start(pub).json()["key"]
    assert lead(pub, key, "telegram", "ivan petrov", version).status_code == 422
    r = lead(pub, key, "telegram", "https://t.me/Ivan_Seo", version)
    row = db.scalar(select(AuditReport))
    assert (r.status_code, row.contact_kind) == ((200, "telegram") if ok else (422, None))
    if ok:
        from echo_api import crypto
        assert crypto.decrypt(row.contact_enc, row.id, "audit", "contact") == "@Ivan_Seo"


def lead(c, key, kind="phone", value="+79990000000", version="2026-12-10", **kw):
    body = {"contact": {"kind": kind, "value": value}}
    if version is not None:
        body["consent"] = {"version": version}
    return c.post("/public/audit/%s/lead" % key, json=body, **kw)


def test_leads_are_off_by_default(pub, db):
    body = start(pub).json()
    assert body["lead"] == {"open": False, "consent_version": None}
    r = lead(pub, body["key"], version="2026-12-10")
    assert r.status_code == 503 and r.json() == {"error": "leads_disabled"}
    row = db.scalar(select(AuditReport))
    assert row.contact_enc is None and row.lead_at is None
    assert pub.get("/public/audit/" + body["key"]).json()["full"] is None


def test_lead_opens_full_report_and_stores_encrypted_contact(pub, db, leads_on, caplog):
    first = start(pub).json()
    assert first["lead"] == {"open": True, "consent_version": "2026-12-10"}
    caplog.set_level(logging.DEBUG)
    r = lead(pub, first["key"], value="8 (999) 000-00-00")
    assert r.status_code == 200
    body = r.json()
    assert body["locked"] is False and len(body["full"]["checks"]) == 8 and body["full"]["totals"]["hidden"] == 0
    assert all(c["detail"] for c in body["full"]["checks"])
    for phone in ("+79990000000", "8 (999) 000-00-00"):
        assert phone not in r.text and phone not in caplog.text
    row = db.scalar(select(AuditReport))
    assert row.contact_kind == "phone" and row.consent_version == "2026-12-10" and row.lead_at is not None
    assert b"+79990000000" not in row.contact_enc and row.lead_status == "new"
    from echo_api import crypto
    assert crypto.decrypt(row.contact_enc, row.id, "audit", "contact") == "+79990000000"
    assert pub.get("/public/audit/" + first["key"]).json()["full"] is not None  # открыто и при повторном заходе


def test_lead_of_one_report_does_not_open_another(pub, db, leads_on):
    a = start(pub, "a-site.ru").json()
    b = start(pub, "b-site.ru").json()
    assert lead(pub, a["key"]).status_code == 200
    got = pub.get("/public/audit/" + b["key"]).json()
    assert got["locked"] is True and got["full"] is None
    assert db.scalar(select(AuditReport.lead_at).where(AuditReport.host == "b-site.ru")) is None


def test_lead_validation(pub, db, leads_on):
    key = start(pub).json()["key"]
    assert lead(pub, key, version=None).json() == {"error": "consent_required"}
    assert lead(pub, key, version="").status_code == 422
    r = lead(pub, key, version="2025-01-01")
    assert r.status_code == 409 and r.json() == {"error": "consent_version_mismatch"}
    for kind, value in (("telegram", "@ivan_seo"), ("phone", "123"), ("phone", "+7 (999) abc"),
                        ("phone", "+7999123456"), ("phone", "+799912345678"), ("phone", "+" + "9" * 20),
                        ("phone", "+09991234567"), ("email", "a@b.ru"), ("phone", "")):
        r = lead(pub, key, kind, value)
        assert r.status_code == 422 and r.json() == {"error": "bad_contact"}, (kind, value)
    assert lead(pub, key, "phone", "x" * 100).status_code == 422
    assert pub.post("/public/audit/%s/lead" % key, json={"contact": "nope"}).status_code == 422
    assert db.scalar(select(AuditReport.lead_at)) is None  # ничего не записано


@pytest.mark.parametrize("raw,norm", [("8 (999) 123-45-67", "+79991234567"), ("+7 999 123 45 67", "+79991234567"),
                                       ("9991234567", "+79991234567"), ("(495) 123-45-67", "+74951234567"),
                                       ("+375291234567", "+375291234567")])
def test_phone_normalization(pub, db, leads_on, raw, norm):
    key = start(pub).json()["key"]
    assert lead(pub, key, "phone", raw).status_code == 200
    from echo_api import crypto
    row = db.scalar(select(AuditReport))
    assert crypto.decrypt(row.contact_enc, row.id, "audit", "contact") == norm


def test_lead_is_idempotent_and_can_be_replaced_until_processed(pub, db, leads_on):
    key = start(pub).json()["key"]
    assert lead(pub, key).status_code == 200 and lead(pub, key).status_code == 200
    first_at = db.scalar(select(AuditReport.lead_at))
    assert lead(pub, key, "phone", "+79991234567").status_code == 200  # исправил контакт
    db.expire_all()
    row = db.scalar(select(AuditReport))
    assert row.contact_kind == "phone" and row.lead_at >= first_at
    db.execute(text("UPDATE audit_report SET lead_status = 'done'"))
    db.commit()
    r = lead(pub, key, value="+79990000001")
    assert r.status_code == 409 and r.json() == {"error": "already_processed"}


def test_lead_needs_finished_report(pub, db, leads_on):
    queue = Deferred()
    app.dependency_overrides[audit_service.get_runner] = lambda: queue
    key = start(pub, "slow.ru").json()["key"]
    r = lead(pub, key)
    assert r.status_code == 409 and r.json() == {"error": "not_ready"}


def test_lead_rate_limit(pub, db, leads_on):
    keys = [start(other("198.51.100.%d" % i), "l%d.ru" % i).json()["key"] for i in range(1, 6)]
    codes = [lead(pub, keys[i % 5], "phone", "+7999000%04d" % i).status_code for i in range(12)]
    assert codes[:10] == [200] * 10 and codes[10:] == [429, 429]


def test_env_alone_does_not_open_collection(pub, db, monkeypatch):
    monkeypatch.setenv("ECHO_AUDIT_CONSENT_VERSION", "2026-12-10")
    key = start(pub).json()["key"]
    assert pub.get("/public/audit/" + key).json()["lead"] == {"open": False, "consent_version": None}
    assert lead(pub, key).status_code == 503
    assert db.scalar(select(AuditReport.lead_at)) is None


def test_consent_setting_from_cabinet_can_be_turned_off_and_changed(pub, db, leads_on):
    key = start(pub).json()["key"]
    db.execute(text("UPDATE platform_setting SET value = 'off'"))
    db.commit()
    assert pub.get("/public/audit/" + key).json()["lead"]["open"] is False
    assert lead(pub, key).status_code == 503
    db.execute(text("UPDATE platform_setting SET value = '2026-12-11'"))
    db.commit()
    assert lead(pub, key, version="2026-12-11").status_code == 200
    assert lead(pub, key, version="2026-12-10").status_code in (409,)


@pytest.mark.parametrize(("version", "status", "code"), [
    ("off", 503, "leads_disabled"),
    ("2026-12-11", 409, "consent_version_mismatch"),
])
def test_lead_rechecks_consent_after_rate_limit(pub, db, leads_on, monkeypatch, version, status, code):
    key = start(pub).json()["key"]
    check_hit = audit_service.check_hit

    def change_consent(*args, **kwargs):
        check_hit(*args, **kwargs)
        with audit_service.session_factory()() as writer:
            writer.execute(text("UPDATE platform_setting SET value = :version WHERE key = 'audit_consent_version'"),
                           {"version": version})
            writer.commit()

    monkeypatch.setattr(audit_service, "check_hit", change_consent)
    response = lead(pub, key)
    assert (response.status_code, response.json()) == (status, {"error": code})
    row = db.scalar(select(AuditReport))
    assert row.lead_at is None and row.contact_enc is None and row.consent_version is None


def test_lead_returns_not_found_if_report_is_deleted_after_read(pub, db, leads_on, monkeypatch):
    key = start(pub).json()["key"]
    check_hit = audit_service.check_hit

    def remove_report(*args, **kwargs):
        check_hit(*args, **kwargs)
        with audit_service.session_factory()() as writer:
            writer.execute(text("DELETE FROM audit_report WHERE key_sha256 = :key"),
                           {"key": audit_service.key_hash(key)})
            writer.commit()

    monkeypatch.setattr(audit_service, "check_hit", remove_report)
    response = lead(pub, key)
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    assert db.scalar(select(AuditReport.id)) is None


# ---------------------------------------------------------------- PDF, хранение

def test_pdf_locked_and_full(pub, db, leads_on):
    key = start(pub).json()["key"]
    closed = pub.get("/public/audit/%s/pdf" % key)
    assert closed.status_code == 200 and closed.headers["content-type"] == "application/pdf"
    assert closed.content.startswith(b"%PDF") and "echo-ai-audit-example.ru.pdf" in closed.headers["content-disposition"]
    assert lead(pub, key, version=None).status_code == 422
    assert pub.get("/public/audit/" + key).json()["full"] is None
    assert lead(pub, key).status_code == 200
    opened = pub.get("/public/audit/%s/pdf" % key)
    assert opened.content.startswith(b"%PDF") and len(opened.content) > len(closed.content)


def test_pdf_scope_checks_current_lead_after_limiting(pub, db, leads_on, monkeypatch):
    key = start(pub).json()["key"]
    path = f"/public/audit/{key}/pdf"
    locked = pub.get(path + "?scope=full")
    assert locked.status_code == 409 and locked.json() == {"error": "report_locked"}
    assert locked.headers["cache-control"] == "no-store"
    assert lead(pub, key).status_code == 200
    preview = pub.get(path + "?scope=preview")
    full = pub.get(path + "?scope=full")
    assert preview.content.startswith(b"%PDF") and full.content.startswith(b"%PDF")
    assert len(preview.content) < len(full.content)
    assert pub.get(path + "?scope=unknown").status_code == 422

    original = audit_service.check_hit

    def revoke(session, *args, **kwargs):
        original(session, *args, **kwargs)
        with audit_service.session_factory()() as writer:
            writer.execute(text("UPDATE audit_report SET lead_at = now() - interval '366 days'"))
            writer.commit()

    monkeypatch.setattr(audit_service, "check_hit", revoke)
    denied = pub.get(path + "?scope=full")
    assert denied.status_code == 409 and denied.json() == {"error": "report_locked"}


def test_expired_lead_closes_public_report_and_pdf_before_cleanup(pub, db, leads_on):
    key = start(pub).json()["key"]
    path = "/public/audit/" + key
    assert lead(pub, key).json()["locked"] is False
    opened = pub.get(path + "/pdf")
    assert opened.status_code == 200 and opened.content.startswith(b"%PDF")

    row = db.scalar(select(AuditReport))
    old = datetime.now(UTC) - timedelta(days=365, seconds=1)
    row.lead_at, row.lead_status = old, "done"
    db.commit()
    assert row.contact_enc is not None
    preview = pub.get(path).json()
    assert preview["locked"] is True and preview["full"] is None and preview["preview"]["checks"]
    closed = pub.get(path + "/pdf")
    assert closed.status_code == 200 and closed.content.startswith(b"%PDF")
    assert len(closed.content) < len(opened.content)

    assert pub.get(path + "/pdf?scope=full").json() == {"error": "report_locked"}
    renewed = lead(pub, key)
    assert renewed.status_code == 200 and renewed.json()["full"] is not None
    db.expire_all()
    assert row.lead_at > old and row.lead_status == "new"


def test_pdf_not_ready_and_limited(pub, db, prober):
    queue = Deferred()
    app.dependency_overrides[audit_service.get_runner] = lambda: queue
    key = start(pub, "later.ru").json()["key"]
    assert pub.get("/public/audit/%s/pdf" % key).status_code == 409
    queue.run()
    codes = [pub.get("/public/audit/%s/pdf" % key).status_code for _ in range(31)]
    assert codes[:30] == [200] * 30 and codes[30] == 429


def test_pdf_escapes_markup():
    data = {"checks": [{"id": "x", "title": "<b>t</b> & <i>", "status": "ok", "summary": "<para>&nbsp;", "detail": "<", "fix": "&"}],
            "totals": {"checks": 1, "ok": 1, "problems": 0, "no_data": 0, "shown": 1, "hidden": 0}}
    assert audit_pdf.render("a<b>&c.ru", "2026-12-09T10:00:00Z", "ok", data, True).startswith(b"%PDF")


def test_housekeeping_purges_old_reports_without_leads_and_old_hits(pub, db, leads_on):
    keep = start(pub, "keep.ru").json()["key"]
    lead(pub, keep)
    start(pub, "drop.ru")
    start(pub, "new.ru")
    db.execute(text("UPDATE audit_report SET created_at = now() - interval '40 days' WHERE host IN ('keep.ru', 'drop.ru')"))
    db.execute(text("UPDATE audit_hit SET at = now() - interval '2 days'"))
    db.commit()
    audit_service.housekeeping(db)
    hosts = {r.host for r in db.scalars(select(AuditReport))}
    assert hosts == {"keep.ru", "new.ru"}  # с заявкой хранится, без заявки старше 30 дней удален
    assert db.scalar(select(text("count(*)")).select_from(AuditHit)) == 0


def test_long_site_name_does_not_break_limits(pub, prober):
    host = "a" * 50 + "." + "b" * 50 + ".ru"  # допустимое имя длиннее 64 знаков
    r = start(pub, host)
    assert r.status_code == 200, r.text
    assert prober.calls == ["https://" + host]


def test_lead_rereads_row_after_lock(pub, db, leads_on):
    """Параллельная заявка уже записана и обработана менеджером: устаревший объект в сессии не затирает ее."""
    from echo_api.config import get_settings
    key = start(pub).json()["key"]
    stale = audit_service.find(db, key)  # прочитан до чужой заявки
    assert stale.lead_at is None
    assert lead(other("203.0.113.9"), key).status_code == 200
    db.execute(text("UPDATE audit_report SET lead_status = 'done'"))
    db.commit()
    with pytest.raises(audit_service.AuditError) as e:
        audit_service.submit_lead(db, stale, "203.0.113.5", "phone", "+79991234567", "2026-12-10", get_settings())
    assert e.value.code == "already_processed"
    db.expire_all()
    assert db.scalar(select(AuditReport.contact_kind)) == "phone" and db.scalar(select(AuditReport.lead_status)) == "done"


def test_key_rotation_rewraps_lead_contacts(pub, db, leads_on, monkeypatch):
    import base64
    import os

    from echo_api import crypto
    key = start(pub).json()["key"]
    assert lead(pub, key).status_code == 200
    old = os.environ["TOKEN_ENC_KEY"]
    monkeypatch.setenv("TOKEN_ENC_KEY", base64.urlsafe_b64encode(b"\x07" * 32).decode().rstrip("="))
    monkeypatch.setenv("TOKEN_ENC_KEY_PREV", old)
    assert lead(pub, key).status_code == 200  # тот же контакт под прежним ключом читается: повтор безвреден
    assert audit_service.rewrap_all(db) == (1, 0) and audit_service.rewrap_all(db) == (0, 0)
    monkeypatch.delenv("TOKEN_ENC_KEY_PREV")
    row = db.scalar(select(AuditReport))
    assert crypto.decrypt(row.contact_enc, row.id, "audit", "contact") == "+79990000000"


def test_unreadable_old_contact_is_replaced_not_500(pub, db, leads_on, monkeypatch):
    import base64
    key = start(pub).json()["key"]
    assert lead(pub, key).status_code == 200
    monkeypatch.setenv("TOKEN_ENC_KEY", base64.urlsafe_b64encode(b"\x09" * 32).decode().rstrip("="))  # прежнего ключа нет
    assert lead(pub, key).status_code == 200
    assert lead(pub, key, "phone", "+79991234567").status_code == 200


def test_refused_requests_do_not_burn_visitor_limit(pub, db, prober, monkeypatch):
    monkeypatch.setattr(audit_service, "LIMIT_GLOBAL", ((3600, 1),))
    assert start(other("198.51.100.1"), "first.ru").status_code == 200
    for i in range(10):  # очередь занята общим потолком: 503, но лимит посетителя не тратится
        assert start(pub, "busy%d.ru" % i).status_code == 503
    monkeypatch.setattr(audit_service, "LIMIT_GLOBAL", ((3600, 600),))
    assert start(pub, "now-free.ru").status_code == 200


def test_waf_answer_is_no_data_not_problem(pub, prober):
    prober.result = dict(GOOD, status="bad_response", response={"status": 403, "redirects": [], "elapsed_ms": 90})
    body = pub.get("/public/audit/" + start(pub).json()["key"]).json()
    assert body["preview"]["totals"]["problems"] == 2  # noindex и sitemap из GOOD; ответ 403 проблемой не считается
    full_checks = {c["id"]: c for c in audit_service.audit_checks.build(prober.result)["checks"]}
    assert full_checks["response"]["status"] == "no_data" and "защита от ботов" in full_checks["response"]["summary"]


def test_ipv4_mapped_address_is_the_ipv4_visitor():
    a = audit_service.visitor_subject("::ffff:203.0.113.5")
    assert a == audit_service.visitor_subject("203.0.113.5")
    assert a != audit_service.visitor_subject("::ffff:203.0.113.6")


def test_visitor_subject_works_without_token_key(monkeypatch):
    monkeypatch.delenv("TOKEN_ENC_KEY", raising=False)
    assert audit_service.visitor_subject("203.0.113.5") == audit_service.visitor_subject("203.0.113.5")


def test_invalid_consent_setting_keeps_leads_off(pub, db, leads_on):
    key = start(pub).json()["key"]
    db.execute(text("UPDATE platform_setting SET value = :v"), {"v": "x" * 40})
    db.commit()
    assert pub.get("/public/audit/" + key).json()["lead"]["open"] is False


def test_timestamps_are_utc_whatever_session_zone(pub, db):
    key = start(pub).json()["key"]
    db.execute(text("SET TIME ZONE 'Europe/Moscow'"))
    row = db.scalar(select(AuditReport))
    assert audit_service._iso(row.created_at).endswith("Z")
    assert audit_service._iso(row.created_at) == audit_service._iso(row.created_at.astimezone(__import__("datetime").UTC))
    db.execute(text("RESET TIME ZONE"))
    assert pub.get("/public/audit/" + key).json()["created_at"].endswith("Z")


def test_full_report_has_pending_ai_mentions_placeholder(pub, db, leads_on):
    key = start(pub).json()["key"]
    assert "pending" not in json.dumps(pub.get("/public/audit/" + key).json()["preview"])
    full = lead(pub, key).json()["full"]
    assert full["pending"] == [{"id": "ai_mentions", "group": "geo", "title": "Упоминают ли ваш сайт нейросети", "status": "preparing"}]
    assert full["totals"]["checks"] == 8  # «готовится» в итоги не входит


def test_cyrillic_domain_is_shown_decoded(pub, prober):
    body = start(pub, "пример.рф").json()
    assert body["domain"] == "xn--e1afmkfd.xn--p1ai" and body["domain_display"] == "пример.рф"
    assert start(pub, "example.ru").json()["domain_display"] == "example.ru"
    assert audit_service.display_domain("xn--") == "xn--"  # неразбираемое не роняет ответ


def test_rewrap_main_covers_lead_contacts(pub, db, leads_on, monkeypatch, capsys):
    import base64
    import os

    from echo_api import crypto, rewrap
    key = start(pub).json()["key"]
    assert lead(pub, key).status_code == 200
    old = os.environ["TOKEN_ENC_KEY"]
    monkeypatch.setenv("TOKEN_ENC_KEY", base64.urlsafe_b64encode(b"\x07" * 32).decode().rstrip("="))
    monkeypatch.setenv("TOKEN_ENC_KEY_PREV", old)
    assert rewrap.main() == 0 and "перешифровано полей: 1" in capsys.readouterr().out
    monkeypatch.delenv("TOKEN_ENC_KEY_PREV")
    db.expire_all()
    row = db.scalar(select(AuditReport))
    assert crypto.decrypt(row.contact_enc, row.id, "audit", "contact") == "+79990000000"
