"""Аудит для продаж (раздел «Клиенты» админки): права, запуск, повтор, срок хранения и сам PDF."""
import pathlib
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from urllib.parse import quote
from xml.sax.saxutils import unescape

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN
from sqlalchemy import event, select, text
from sqlalchemy.engine import Engine
from test_admin_team import boss, login_as, user  # noqa: F401 - boss это фикстура
from test_audit_api import Deferred
from test_audit_api import start as public_start
from test_audit_pages import crawl_of, pg
from test_audit_v2 import CrawlingProber

from echo_api import access, audit_offer_pdf, audit_sales_pdf, audit_service, sales_audit
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import AppUser, AuditReport, PlatformAuditLog
from echo_api.notify import site_bot

H = {"Origin": ORIGIN}
API = "/api/admin/site-audits"


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.setattr(site_bot, "deliver_async", lambda: None)  # без потоков: доставка в test_site_bot.py
    p = CrawlingProber()
    app.dependency_overrides[audit_service.get_prober] = lambda: p
    app.dependency_overrides[audit_service.get_runner] = lambda: audit_service.InlineRunner()
    sales_audit.pdf_limiter = audit_service.MemoryLimiter(*audit_service.LIMIT_PDF[0])
    yield p
    app.dependency_overrides.pop(audit_service.get_prober, None)
    app.dependency_overrides.pop(audit_service.get_runner, None)


def run(c, url="lead-site.ru"):
    return c.post(API, json={"url": url}, headers=H)


def items(c):
    r = c.get(API)
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    return r.json()["items"]


@pytest.fixture
def words(monkeypatch):
    """Все тексты, попавшие в PDF, в порядке создания: читать PDF в зависимостях нечем."""
    seen, real = [], audit_sales_pdf.Paragraph

    def paragraph(value, style):
        seen.append(unescape(re.sub(r"</?(b|font)( color='#[0-9a-f]+')?>", "", value)))
        return real(value, style)

    monkeypatch.setattr(audit_sales_pdf, "Paragraph", paragraph)
    monkeypatch.setattr(audit_offer_pdf, "Paragraph", paragraph)
    return lambda: " ".join(seen)


def test_admin_checks_a_site_and_downloads_the_report(boss, db, probe, words):  # noqa: F811
    r = run(boss, "https://Lead-Site.ru/catalog?x=1")
    assert r.status_code == 202, r.text
    [row] = items(boss)
    assert row["id"] == r.json()["id"] and row["domain"] == "lead-site.ru" and row["by"]
    assert (row["status"], row["site_status"], row["pdf"], row["error"]) == ("done", "ok", True, None)
    pdf = boss.post("%s/%s/pdf" % (API, row["id"]), headers=H)
    assert pdf.status_code == 200 and pdf.content[:5] == b"%PDF-" and pdf.headers["cache-control"] == "no-store"
    assert "lead-site.ru" in words()
    assert probe.calls == ["https://lead-site.ru"]
    logged = [x for x in db.scalars(select(PlatformAuditLog)) if x.action.startswith("site_audit.")]
    assert sorted(x.action for x in logged) == ["site_audit.create", "site_audit.pdf"]
    assert all(x.object_id == row["id"] and "lead-site" not in str(x.detail) for x in logged)


def test_closed_without_section_and_without_login(boss, db, gw, probe, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ECHO_SIGNUP", "open")
    paths = (("GET", API), ("POST", API), ("POST", "%s/%s/pdf" % (API, "0" * 32)))
    client, _ = login_as(gw, "777", "plain-client")
    for method, path in paths:
        body = {"json": {"url": "a.ru"}} if method == "POST" else {}
        assert TestClient(app).request(method, path, headers=H, **body).status_code == 401, path
        assert client.request(method, path, headers=H, **body).status_code == 403, path
    me = user(db, "plain-client")
    me.platform_role = "admin"
    access.set_sections(db, me, ["finance"], None)
    db.commit()
    for method, path in paths:
        body = {"json": {"url": "a.ru"}} if method == "POST" else {}
        assert client.request(method, path, headers=H, **body).status_code == 403, path
    assert probe.calls == []


@pytest.mark.parametrize("url", ["", "localhost", "http://127.0.0.1", "10.0.0.1", "ftp://a.ru", "a.ru:80a", "a\0.ru"])
def test_bad_address_never_reaches_the_network(boss, probe, url):  # noqa: F811
    r = run(boss, url)
    assert r.status_code == 422 and r.json() == {"error": "bad_url"} and probe.calls == []


def age(db, days=0, minutes=0, where="true"):
    db.execute(text("UPDATE audit_report SET finished_at = finished_at - make_interval(days => :d, mins => :m) WHERE "
                    + where), {"d": days, "m": minutes})
    db.commit()


def test_ready_report_serves_the_whole_team_for_a_month(boss, db, probe):  # noqa: F811
    first = run(boss)
    assert first.status_code == 202 and first.json()["saved_at"] is None
    age(db, days=29)
    for url in ("lead-site.ru", "https://www.Lead-Site.ru/a"):
        r = run(boss, url)
        assert r.status_code == 200 and r.json() == {
            "id": first.json()["id"], "domain": "lead-site.ru", "saved_at": "2026-12-09T10:00:00Z"}
    assert len(items(boss)) == 1 and len(probe.calls) == 1
    assert boss.post("%s/%s/pdf" % (API, first.json()["id"]), headers=H).status_code == 200
    age(db, days=1)
    r = run(boss)
    assert r.status_code == 202 and r.json()["id"] != first.json()["id"] and len(probe.calls) == 2


def test_new_check_on_request(boss, db, probe):  # noqa: F811
    def again():
        return boss.post(API, json={"url": "lead-site.ru", "again": True}, headers=H).json()

    first = run(boss).json()["id"]
    assert again()["id"] == first and again()["saved_at"]  # моложе 15 минут: сайт не дергаем
    age(db, minutes=16)
    second = again()
    assert second["id"] != first and second["saved_at"] is None and len(probe.calls) == 2
    assert run(boss).json()["id"] == second["id"]  # дальше всем новый
    for bad in ("да", 1, None):
        assert boss.post(API, json={"url": "lead-site.ru", "again": bad}, headers=H).status_code == 422


def test_failed_new_check_does_not_hide_the_ready_report(boss, db, probe):  # noqa: F811
    first = run(boss).json()["id"]
    age(db, minutes=16)
    probe.result = {"status": "unavailable", "reason_code": "timeout", "checked_at": "2026-12-24T10:00:00Z"}
    assert boss.post(API, json={"url": "lead-site.ru", "again": True}, headers=H).json()["id"] != first
    assert run(boss).json()["id"] == first and len(probe.calls) == 2


def test_running_new_check_goes_before_the_ready_report(boss, db, probe):  # noqa: F811
    first = run(boss).json()["id"]
    age(db, minutes=16)
    app.dependency_overrides[audit_service.get_runner] = Deferred
    second = boss.post(API, json={"url": "lead-site.ru", "again": True}, headers=H).json()["id"]
    r = run(boss)
    assert r.status_code == 202 and r.json()["id"] == second != first and r.json()["saved_at"] is None


def test_running_check_is_returned_and_stale_one_is_restarted(boss, db, probe):  # noqa: F811
    queue = Deferred()
    app.dependency_overrides[audit_service.get_runner] = lambda: queue
    first = run(boss).json()["id"]
    assert items(boss)[0]["status"] == "queued" and items(boss)[0]["pdf"] is False
    early = boss.post("%s/%s/pdf" % (API, first), headers=H)
    assert early.status_code == 409 and early.json() == {"error": "not_ready"}
    assert run(boss).json()["id"] == first and len(queue.jobs) == 1
    db.execute(text("UPDATE audit_report SET created_at = now() - interval '1 hour'"))
    db.commit()
    assert run(boss).json()["id"] != first
    assert {(x["status"], x["error"]) for x in items(boss)} == {("queued", None), ("failed", "timeout")}


def test_list_ends_a_stale_check(boss, db, probe):  # noqa: F811
    app.dependency_overrides[audit_service.get_runner] = Deferred
    run(boss)
    db.execute(text("UPDATE audit_report SET created_at = now() - interval '1 hour'"))
    db.commit()
    assert [(x["status"], x["error"]) for x in items(boss)] == [("failed", "timeout")]


def test_list_does_not_read_results_while_polling(boss, db, probe):  # noqa: F811
    for n in range(3):
        run(boss, "s%d.ru" % n)
    app.dependency_overrides[audit_service.get_runner] = Deferred
    run(boss, "s9.ru")
    seen = []

    def listen(_conn, _cursor, statement, *_rest):
        seen.append(statement)

    event.listen(Engine, "before_cursor_execute", listen)
    try:
        assert len(items(boss)) == 4
    finally:
        event.remove(Engine, "before_cursor_execute", listen)
    reads = [q for q in seen if q.startswith("SELECT") and "FROM audit_report" in q]
    assert len(reads) == 1 and "audit_report.result" not in reads[0]


def test_two_employees_at_once_start_one_check(boss, db, probe, monkeypatch):  # noqa: F811
    person, real = user(db, "ivan").id, audit_service.accept

    def slow(*args, **kw):
        time.sleep(0.4)  # окно между «такой проверки нет» и записью новой
        return real(*args, **kw)

    def one(_n):
        with session_factory()() as session:
            return sales_audit.start(session, session.get(AppUser, person), "lead-site.ru", probe, Deferred())[0].id

    monkeypatch.setattr(audit_service, "accept", slow)
    with ThreadPoolExecutor(2) as pool:
        assert len(set(pool.map(one, range(2)))) == 1
    assert len(items(boss)) == 1


ACTIVITY = {"articles": {"d30": 2, "d90": 5, "last": "2026-12-20", "dated": 9, "whole": True},
            "telegram": {"status": "ok", "channel": "lead", "d30": 1, "whole": True, "last": "2026-12-22",
                         "views": [150, 260]}}


def staff_crawl(probe, activity=ACTIVITY):
    probe.crawl = lambda result, progress=None: {**CrawlingProber().crawl(result), "activity": activity}


def test_fresh_visitor_check_is_enough_for_staff(boss, db, probe):  # noqa: F811
    visitor = TestClient(app, client=("203.0.113.9", 50000))
    public_start(visitor, "old-site.ru")  # отчет без публикаций сотруднику не годится
    run(boss, "old-site.ru")
    assert len(probe.calls) == 2
    staff_crawl(probe, activity=None)  # публикации собрать не удалось: тоже
    public_start(visitor, "null-site.ru")
    run(boss, "null-site.ru")
    assert len(probe.calls) == 4
    db.execute(text("DELETE FROM audit_report"))
    db.commit()
    staff_crawl(probe)
    key = public_start(visitor, "lead-site.ru").json()["key"]
    db.execute(text("UPDATE audit_report SET finished_at = now() - interval '20 days'"))
    db.commit()
    r = run(boss)
    assert len(probe.calls) == 5 and r.status_code == 200 and r.json()["saved_at"] and items(boss)[0]["pdf"] is True
    assert len(items(boss)) == 1  # отчет посетителя в списке сотрудника не появился
    public, staff = db.scalars(select(AuditReport).order_by(AuditReport.staff_at.is_not(None)))
    assert staff.result["activity"] == ACTIVITY and staff.copied_from == public.id
    assert staff.finished_at == public.finished_at  # месяц считается от проверки, а не от копии
    seen = visitor.get("/public/audit/" + key)
    assert seen.json()["locked"] is True and "activity" not in seen.text
    boss.post(API, json={"url": "lead-site.ru", "again": True}, headers=H)
    assert len(probe.calls) == 6  # просили новую: отчет старше 15 минут не годится
    public_start(visitor, "fresh-site.ru")
    run(boss, "other-site.ru")
    assert len(probe.calls) == 8  # свежий отчет о другом сайте этому не замена


def test_client_gets_publications_and_fixes_are_a_separate_file(boss, db, probe, words):  # noqa: F811
    staff_crawl(probe)
    path = "%s/%s/pdf" % (API, run(boss).json()["id"])
    assert boss.post(path, headers=H).content[:5] == b"%PDF-"
    out = words()
    assert "4 500 – 7 800 просмотров в месяц" in out and "Чего этот отчет не показывает" not in out
    assert boss.post(path + "?fixes=true", headers=H).status_code == 200
    assert "Чего этот отчет не показывает" in words()[len(out):]


def test_report_of_the_old_kind_is_checked_again(boss, db, probe, words):  # noqa: F811
    first = run(boss).json()["id"]
    db.execute(text("UPDATE audit_report SET result = result - 'activity'"))
    db.commit()
    path = "%s/%s/pdf" % (API, first)
    r = boss.post(path, headers=H)  # правки сайта вместо отчета клиенту не подсовываем
    assert r.status_code == 409 and r.json() == {"error": "old_report"} and words() == ""
    assert boss.post(path + "?fixes=true", headers=H).status_code == 200
    r = run(boss)
    assert r.status_code == 202 and r.json()["id"] != first


@pytest.mark.parametrize("channel", ["telegram", "vk"])
def test_silent_channel_does_not_freeze_the_report_for_a_month(boss, probe, channel):  # noqa: F811
    staff_crawl(probe, {**ACTIVITY, channel: {"status": "no_data"}})
    first = run(boss).json()["id"]
    staff_crawl(probe, {**ACTIVITY, channel: {"status": "closed"}})
    second = run(boss).json()["id"]
    assert second != first and run(boss).json()["id"] == second


def test_unknown_publications_still_make_a_ready_report(boss, probe, words):  # noqa: F811
    staff_crawl(probe, None)
    first = run(boss).json()["id"]
    assert run(boss).json()["id"] == first and len(probe.calls) == 1
    assert boss.post("%s/%s/pdf" % (API, first), headers=H).status_code == 200
    assert "Публикации посчитать не удалось" in words()


def test_visitor_report_is_not_available_here(boss, db, probe):  # noqa: F811
    public_start(TestClient(app, client=("203.0.113.9", 50000)), "lead-site.ru")
    rid = db.scalar(select(AuditReport.id))
    assert items(boss) == []
    for bad in (rid, "нет", "0" * 32):
        r = boss.post("%s/%s/pdf" % (API, bad), headers=H)
        assert r.status_code == 404 and r.json() == {"error": "not_found"}


def test_closed_site_has_no_report(boss, probe):  # noqa: F811
    probe.result = {"status": "unavailable", "reason_code": "timeout", "checked_at": "2026-12-24T10:00:00Z"}
    rid = run(boss).json()["id"]
    [row] = items(boss)
    assert (row["status"], row["site_status"], row["pdf"]) == ("done", "unavailable", False)
    r = boss.post("%s/%s/pdf" % (API, rid), headers=H)
    assert r.status_code == 409 and r.json() == {"error": "site_unavailable"}
    assert run(boss).json()["id"] != rid  # сбой мог быть временным: повтор проверяет сайт заново


def test_limits_of_staff_and_domain(boss, db, probe, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sales_audit, "LIMIT_STAFF", ((3600, 2),))
    assert [run(boss, "s%d.ru" % n).status_code for n in range(3)] == [202, 202, 429]
    r = run(boss, "s9.ru")
    assert r.json()["error"] == "rate_limited" and r.json()["scope"] == "visitor" and int(r.headers["retry-after"]) > 0
    colleague = AppUser(display_name="Коллега", platform_role="admin", yandex_uid="55", yandex_login="mate")
    db.add(colleague)
    db.commit()
    sales_audit.start(db, colleague, "s8.ru", probe, Deferred())  # предел у каждого свой
    assert [x["domain"] for x in items(boss)] == ["s8.ru", "s1.ru", "s0.ru"]  # новые сверху
    monkeypatch.setattr(sales_audit, "LIMIT_STAFF", ((3600, 99),))
    codes = [run(boss, "h%d.one-domain.ru" % n) for n in range(4)]
    assert [x.status_code for x in codes] == [202, 202, 202, 429] and codes[-1].json()["scope"] == "domain"


def test_downloads_are_limited(boss, probe):  # noqa: F811
    sales_audit.pdf_limiter = audit_service.MemoryLimiter(3600, 1)
    path = "%s/%s/pdf" % (API, run(boss).json()["id"])
    assert boss.post(path, headers=H).status_code == 200
    r = boss.post(path, headers=H)
    assert r.status_code == 429 and r.json() == {"error": "rate_limited"} and int(r.headers["retry-after"]) > 0


def test_staff_reports_live_a_year(boss, db, probe):  # noqa: F811
    ids = {}
    for days in (31, 364, 366):
        ids[days] = run(boss, "d%d.ru" % days).json()["id"]
        db.execute(text("UPDATE audit_report SET created_at = :t, staff_at = :t WHERE id = :i"),
                   {"t": datetime.now(UTC) - timedelta(days=days), "i": ids[days]})
    db.commit()
    public_start(TestClient(app, client=("203.0.113.9", 50000)), "visitor.ru")
    db.execute(text("UPDATE audit_report SET created_at = now() - interval '31 days' WHERE host = 'visitor.ru'"))
    db.commit()
    audit_service.housekeeping(db)
    assert {str(x) for x in db.scalars(select(AuditReport.id))} == {ids[31], ids[364]}


def test_deleted_employee_leaves_the_report(boss, db, gw, probe, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ECHO_SIGNUP", "open")
    c, _ = login_as(gw, "778", "gone")
    person = user(db, "gone")
    person.platform_role = "admin"
    access.set_sections(db, person, ["clients"], None)
    db.commit()
    run(c)
    db.execute(text("DELETE FROM app_user WHERE yandex_login = 'gone'"))
    db.commit()
    assert [x["by"] for x in items(boss)] == [None]


# ---------------------------------------------------------------- сам PDF

def check(cid="robots", group="site", status="ok", **kw):
    return {"id": cid, "group": group, "title": "Проверка " + cid, "status": status, "summary": "итог " + cid,
            "detail": None, "fix": None, "severity": None, **kw}


@pytest.fixture
def draw(words):
    def run_it(*args, **kw):
        assert build(*args, **kw)[:5] == b"%PDF-"
        return words()
    return run_it


def build(checks=None, counts=None, scores=None, pages=None, host="a.ru", **kw):
    checks = checks or [check(), check("geo_text", "geo")]
    groups = {g: {"checks": 1, "problems": sum(c["status"] == "problem" for c in checks if c["group"] == g)}
              for g in {c["group"] for c in checks}}
    summary = {"counts": counts or {"errors": 0, "warnings": 0, "info": 0}, "scores": scores or {}}
    return audit_sales_pdf.render(host, "2026-12-24T10:00:00Z", {"checks": checks, "totals": {"groups": groups}},
                                        summary, pages, **kw)


def issue(n=0, **kw):
    return {"id": "i%d" % n, "title": "Замечание %d" % n, "severity": "warning", "count": 7, "of": 10,
            "fix": "Совет %d" % n, "pages": ["https://a.ru/%d" % k for k in range(7)], **kw}


def test_pdf_says_what_was_not_measured_and_promises_nothing(draw):
    out = draw(pages=None)
    assert "Проверено 24.12.2026, данные актуальны до 23.01.2027." in out and "Чего этот отчет не показывает" in out
    assert "Мест, трафика и упоминаний не обещаем" in out
    assert out.count("Нет данных") == 3 and "0 из 100" not in out  # обе оценки и страницы: пропуск не выдаем за ноль
    assert "СТРАНИЦЫ САЙТА" not in out and "Проверить удалось не все" in out and "в порядке." not in out
    assert "ё" not in out


def test_pdf_without_a_date_names_no_term(words):
    audit_sales_pdf.render("a.ru", None, {"checks": [check()], "totals": {"groups": {}}}, {}, None)
    assert "актуальны" not in words()


CLEAN = {"checked": 5, "total": 5, "partial": False, "issues": []}
GEO = {"geo": {"value": 90}}


def test_pdf_praises_only_what_was_checked(draw):
    out = draw(pages=CLEAN, scores=GEO)
    assert "Техническая основа в порядке" in out and "Настройки сайта поиску не мешают" in out
    assert "Нейросети могут прочитать сайт" in out and "На проверенных страницах замечаний нет" in out


@pytest.mark.parametrize("cid", audit_sales_pdf.KEY_CHECKS)
def test_pdf_without_key_data_does_not_praise(draw, cid):
    out = draw([check(cid, status="no_data"), check("geo_text", "geo")], pages=CLEAN, scores=GEO)
    assert "Проверить удалось не все настройки" in out and "Проверить не удалось: Проверка %s." % cid in out
    assert "Техническая основа в порядке" not in out and "поиску не мешают" not in out


def test_pdf_without_geo_data_does_not_praise(draw):
    out = draw([check(), *[check("g%d" % n, "geo", "no_data") for n in range(5)]], pages=CLEAN)
    assert "Проверить готовность к нейросетям не удалось" in out and "могут прочитать" not in out
    assert "Проверка g3 и другое." in out and "Техническая основа в порядке" not in out


@pytest.mark.parametrize("cid", audit_sales_pdf.KEY_GEO)
def test_pdf_without_main_geo_check_does_not_praise(draw, cid):
    out = draw([check(), check("geo_text", "geo"), check(cid, "geo", "no_data")], pages=CLEAN, scores=GEO)
    assert "Готовность к нейросетям проверена не полностью" in out and "могут прочитать" not in out


@pytest.mark.parametrize("topics", [None, [("Какой выбрать?", "Руководство")]])
def test_pdf_leads_to_a_talk(draw, topics):
    """Просьба Кати 24.12.2026: отчет предлагает помощь по шагам и ведет к тому, кто его прислал."""
    out = draw(topics=topics)
    order = [out.index(s) for s in ("Что предлагает Echo AI", "Как мы поможем, шаг за шагом", "1. Выбираем главное",
                                    "5. Замеряем", "Напишите тому, кто прислал")]
    assert order == sorted(order)
    for part in ("Алиса и ГигаЧат", "ChatGPT", "Профессиональное SEO", "не утверждаем, что рост вызван ею"):
        assert part in out
    assert out.count("Источник: проверка") == 3  # только под разделами с данными, не под предложением


def test_pdf_case_numbers_match_the_site():
    page = (pathlib.Path(__file__).parents[2] / "site/lib/home.mjs").read_text(encoding="utf-8")
    assert "'1 → 32'" in page and "07.10 и 02.12.2026" in page and "2 806 → 4 109" in page and "'+46'" in page
    case = (pathlib.Path(__file__).parents[2] / "site/lib/pages.mjs").read_text(encoding="utf-8")
    assert "394 статьи" in case and "05.11 по 02.12" in case
    assert [c[0] for c in audit_sales_pdf.CASE] == ["1 → 32", "2 806 → 4 109"]


def test_pdf_stopped_crawl_is_not_a_clean_site(draw):
    out = draw(pages={**CLEAN, "total": 500, "partial": True}, scores=GEO)
    assert "Страницы проверены не полностью" in out and "Обход остановлен раньше конца" in out
    assert "Проверить не удалось: часть страниц сайта." in out and "замечаний нет" not in out


@pytest.mark.parametrize("severity,site,geo", [
    ("info", "Настройки сайта можно улучшить", "Нейросети читают сайт, есть что улучшить"),
    ("warning", "Поиску мешают настройки сайта", "Нейросетям трудно прочитать сайт")])
def test_pdf_title_matches_severity(draw, severity, site, geo):
    checks = [check(status="problem", severity=severity), check("g", "geo", "problem", severity=severity)]
    out = draw(checks, pages=CLEAN, scores=GEO)
    assert site in out and geo in out


def test_pdf_date_is_moscow_and_addresses_are_readable(draw):
    assert audit_sales_pdf._day("2026-12-24T22:30:00Z") == "25.12.2026"
    assert audit_sales_pdf._day(None) == "дата неизвестна"
    assert "/каталог" in draw(pages={**CLEAN, "issues": [issue(1, pages=[quote("/каталог")])]})


def test_pdf_orders_findings_and_shows_examples(draw):
    pages = {"checked": 10, "total": 120, "partial": True,
             "issues": [issue(1, severity="info"), issue(2, severity="error")]}
    out = draw([check(status="problem", severity="warning", fix="Открыть сайт", detail="Почему"), check("g", "geo")],
               {"errors": 1, "warnings": 1, "info": 1}, {"seo": {"value": 0}, "geo": {"value": 100}}, pages)
    assert "1. Совет 2 2. Открыть сайт 3. Совет 1" in out
    assert " 0 из 100 " in out and " 100 из 100 " in out and "1 вид ошибок и 1 предупреждение" in out
    assert "Из 120 найденных" in out and "Обход остановлен раньше конца" in out
    assert "https://a.ru/4 и еще 2" in out and "https://a.ru/5" not in out
    assert "Поиску мешают настройки сайта" in out and "Нейросети могут прочитать сайт" in out


def test_pdf_does_not_start_from_a_note(draw):
    """Справка о нарочно закрытых страницах это не дело, с которого начинать."""
    note = issue(1, id="page_noindex", severity="info")
    out = draw(pages={**CLEAN, "issues": [note]}, counts={"errors": 0, "warnings": 0, "info": 1}, scores=GEO)
    assert "С чего начать" not in out and "Что поправить на страницах" not in out
    out = draw(pages={**CLEAN, "issues": [note, issue(2, severity="info")]}, scores=GEO)
    assert "С чего начать 1. Совет 2" in out and "2. Совет 1" not in out
    assert "Что поправить на страницах" in out


@pytest.mark.parametrize("checked,total", [(100, 5000), (21, 61)])  # предел одной проверки; страницы не ответили
def test_pdf_names_coverage_next_to_the_verdict(draw, checked, total):
    out = draw(pages={**CLEAN, "checked": checked, "total": total}, scores=GEO)
    assert "Техническая основа в порядке" not in out and "Проверить удалось не все" in out
    assert "из %d найденных. " % total in out and "Смотрели %d страниц" % checked in out


def test_pdf_whole_site_needs_no_coverage_note(draw):
    assert "Смотрели" not in draw(pages=CLEAN, scores=GEO)


def test_pdf_cards_go_from_errors_to_advice(draw):
    out = draw([check("map", status="problem", severity="warning", detail="Про карту"),
                check("noindex", status="problem", severity="error", detail="Про запрет"), check("g", "geo")],
               pages=CLEAN, scores=GEO)
    assert out.index("Про запрет") < out.index("Про карту")
    assert "Как должно быть" in out


def test_pdf_survives_foreign_text(draw):
    nasty = "<b>&</para><font color='x'> " + "д" * 900
    long = ["https://a.ru/" + "x" * 3000] * 7
    pages = {"checked": 3, "total": 3, "issues": [issue(n, title=nasty, fix=nasty, pages=long) for n in range(20)]}
    out = draw([check(status="problem", severity="error", summary=nasty, detail=nasty, fix=nasty)] * 8, pages=pages,
               host="a" * 200 + ".ru")
    assert "</para>" in out


def test_pdf_topics_section_is_optional(draw):
    assert "ПЛАН МАТЕРИАЛОВ" not in draw()
    out = draw(topics=[("Какой выбрать?", "Руководство")])
    assert "ПЛАН МАТЕРИАЛОВ" in out and "Какой выбрать?" in out


@pytest.mark.parametrize("n,word", [*[(n, "а") for n in (1, 21)], *[(n, "б") for n in (2, 4, 22)],
                                    *[(n, "в") for n in (5, 11, 12, 112)]])
def test_word_forms(n, word):
    assert audit_sales_pdf._word(n, "а", "б", "в") == word


def test_real_crawl_goes_into_the_pdf(boss, probe, words):  # noqa: F811
    probe.crawl_result = crawl_of([pg(n, h1=0) for n in range(12)], found=120)
    rid = run(boss).json()["id"]
    assert boss.post("%s/%s/pdf?fixes=true" % (API, rid), headers=H).status_code == 200
    out = words()
    assert "12 из 12" in out and "Например:" in out
    assert access.ADMIN_DEFAULT >= {"clients"}


def test_check_does_not_touch_the_session_of_the_request(boss, db, probe):  # noqa: F811
    """Проверка идет в другом потоке. Запрос в это время перечитывает строку отчета, и ее поля пусты: чтение поля в
    потоке открывало транзакцию в сеансе запроса, и соединение возвращалось в пул с ней (ответ 500 чужому запросу)."""
    queue = Deferred()
    with session_factory()() as request_db:
        admin = request_db.scalar(select(AppUser).limit(1))
        row, ready = sales_audit.start(request_db, admin, "lead-site.ru", probe, queue)
        assert not ready and not request_db.in_transaction()
        report_id = row.id
        request_db.expire(row)  # то же состояние, что внутри refresh
        with ThreadPoolExecutor(1) as pool:
            pool.submit(queue.run).result(30)
        assert not request_db.in_transaction()
    assert db.get_one(AuditReport, report_id).status == "done"
