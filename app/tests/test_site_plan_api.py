"""План оптимизации в кабинете (Issue #364): GET и POST /api/site/plan. Сайт и Яндекс не вызываются: сеть подменена."""
import threading

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text
from test_site_plan import good_site, html, probe

from echo_api import audit_crawl as ac
from echo_api import site_index
from echo_api import site_plan_service as svc
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AppUser, Membership, SitePlan

H = {"Origin": ORIGIN}
URL = "https://shop.ru"


class FakeTools:
    """Проба и обход по подмененному сайту. Считает вызовы: нужно доказать, что на сайт ходят только по сохраненному адресу."""

    def __init__(self, site=None, result=None):
        self.site = site or good_site()
        self.result = result or probe()
        self.probe_calls, self.crawl_calls, self.error, self.reader_hosts = [], 0, None, []

    def probe(self, url):
        self.probe_calls.append(url)
        if self.error:
            raise self.error
        return self.result

    def crawl(self, result):
        self.crawl_calls += 1
        return ac.crawl(result, fetch=self.site, sleep=lambda s: None, detail=True)

    def reader(self, home_host, scheme):
        """Дочитывание индекса страниц (Issue #624) по тому же подмененному сайту, без пауз."""
        self.reader_hosts.append(home_host)
        return site_index.Reader(self.site, scheme, home_host, sleep=lambda s: None)

    def index_runner(self):
        return svc.InlineRunner()


class Hold:
    """Работа не стартует (поток завис или еще в очереди); слот процесса возвращаем сами, иначе он утек бы в другие тесты."""

    def submit(self, fn):
        svc.release()


@pytest.fixture
def tools():
    t = FakeTools()
    app.dependency_overrides[svc.get_tools] = lambda: t
    app.dependency_overrides[svc.get_runner] = lambda: svc.InlineRunner()
    yield t


def save_site(web, url="shop.ru", engine="wordpress"):
    r = web.put("/api/site", json={"url": url, "engine": engine}, headers=H)
    assert r.status_code == 200, r.text


def run(web):
    return web.post("/api/site/plan", headers=H)


def expire(db):
    """Состарить запуск: прошло больше интервала лимита."""
    db.execute(text("UPDATE site_plan SET finished_at = now() - interval '1 hour'"))
    db.commit()


def test_without_site_nothing_runs(web, db, gw, tools):
    sign_in(web)
    assert web.get("/api/site/plan").json() == {"site": None, "running": False, "started_at": None, "finished_at": None,
                                                "plan": None, "outdated": False, "retry_after": 0, "waiting": False}
    r = run(web)
    assert r.status_code == 409 and r.json() == {"error": "no_site"}
    assert tools.probe_calls == []


def test_run_stores_plan_and_get_returns_it(web, db, gw, tools):
    sign_in(web)
    save_site(web)
    r = run(web)
    assert r.status_code == 202, r.text
    body = web.get("/api/site/plan").json()
    assert body["running"] is False and body["outdated"] is False and body["site"] == URL
    assert body["started_at"] and body["finished_at"] and body["retry_after"] > 0
    plan = body["plan"]
    assert plan["status"] == "ok" and plan["site_url"] == URL and plan["engine"] == "wordpress"
    assert plan["crawl"]["checked"] == 3 and plan["crawl"]["partial"] is False
    assert plan["coverage"] and plan["totals"]["checks"] == len(plan["coverage"])
    assert tools.crawl_calls == 1


def test_only_the_saved_site_is_requested_never_a_url_from_the_request(web, db, gw, tools):
    sign_in(web)
    save_site(web)
    r = web.post("/api/site/plan", json={"url": "http://127.0.0.1:8080/admin", "site": "http://169.254.169.254/"}, headers=H)
    assert r.status_code == 202
    assert tools.probe_calls == [URL]


def test_rate_limit_per_client_and_change_of_site_does_not_lift_it(web, db, gw, tools):
    sign_in(web)
    save_site(web)
    assert run(web).status_code == 202
    r = run(web)
    assert r.status_code == 429 and r.json()["error"] == "rate_limited" and int(r.headers["Retry-After"]) > 0
    assert len(tools.probe_calls) == 1
    expire(db)
    assert run(web).status_code == 202 and len(tools.probe_calls) == 2
    # смена адреса лимит не снимает: переключением www и обратно сайт проверяли бы без перерыва (приемка «сломай», B1)
    for other in ("www.shop.ru", "shop.ru", "https://new.example.ru", "shop.ru"):
        save_site(web, other)
        assert run(web).status_code == 429
    assert len(tools.probe_calls) == 2
    expire(db)
    assert run(web).status_code == 202 and len(tools.probe_calls) == 3


def test_second_start_while_running_does_not_start_another(web, db, gw, tools):
    sign_in(web)
    save_site(web)
    web.app.dependency_overrides[svc.get_runner] = lambda: Hold()  # работа не стартует
    r = run(web)
    assert r.status_code == 202 and r.json()["running"] is True and r.json()["plan"] is None
    again = run(web)
    assert again.status_code == 202 and again.json()["running"] is True
    assert db.scalar(select(SitePlan.running)) is True
    assert tools.probe_calls == []


def test_stale_running_row_is_taken_over(web, db, gw, tools):
    sign_in(web)
    save_site(web)
    web.app.dependency_overrides[svc.get_runner] = lambda: Hold()
    run(web)
    db.execute(text("UPDATE site_plan SET started_at = now() - interval '1 hour'"))
    db.commit()
    assert web.get("/api/site/plan").json()["running"] is False  # оборванный запуск не считается идущим
    web.app.dependency_overrides[svc.get_runner] = lambda: svc.InlineRunner()
    assert run(web).status_code == 202 and web.get("/api/site/plan").json()["plan"]["status"] == "ok"


def test_same_domain_of_another_client_blocks_a_parallel_run(web, db, gw, tools):
    sign_in(web)
    save_site(web)
    web.app.dependency_overrides[svc.get_runner] = lambda: Hold()
    run(web)
    gw.info = y.YandexUser("2002", "petr", "Петр")
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    save_site(other, "www.shop.ru")  # www и без это один сайт: один запуск на домен
    r = run(other)
    assert r.status_code == 429 and r.json()["retry_after"] == svc.HOST_RETRY
    assert tools.probe_calls == []


def test_busy_process_refuses_without_spending_the_limit(web, db, gw, tools):
    sign_in(web)
    save_site(web)
    held = []
    while svc.try_acquire():
        held.append(1)
    try:
        r = run(web)
        assert r.status_code == 503 and r.json() == {"error": "busy"} and r.headers["Retry-After"] == "30"
        assert db.scalar(select(SitePlan.client_id)) is None
    finally:
        for _ in held:
            svc.release()
    assert run(web).status_code == 202


def test_slot_is_released_after_every_outcome(web, db, gw, tools):
    sign_in(web)
    save_site(web)
    for n in range(svc.MAX_PENDING + 2):  # утечка слота исчерпала бы потолок
        expire(db) if n else None
        assert run(web).status_code == 202
    assert run(web).status_code == 429  # лимит интервала, а не busy


def test_member_cannot_run_but_can_read(web, db, gw, tools):
    sign_in(web)
    save_site(web)
    run(web)
    cid = db.scalar(select(Membership.client_id))
    user = AppUser(yandex_uid="3003", yandex_login="olga", display_name="Ольга")
    db.add(user)
    db.flush()
    db.add(Membership(user_id=user.id, client_id=cid, role="member"))
    db.commit()
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    member = TestClient(app, follow_redirects=False)
    sign_in(member)
    expire(db)
    r = member.post("/api/site/plan", headers=H)
    assert r.status_code == 403 and r.json() == {"error": "owner_only"} and len(tools.probe_calls) == 1
    assert member.get("/api/site/plan").json()["plan"]["status"] == "ok"


def test_plan_needs_sign_in_and_cabinet_origin(web, db, gw, tools):
    assert web.get("/api/site/plan").status_code == 401
    assert web.post("/api/site/plan", headers=H).status_code == 401
    sign_in(web)
    save_site(web)
    assert web.post("/api/site/plan").status_code == 403  # без Origin кабинета
    assert tools.probe_calls == []


def test_failure_is_stored_as_no_data_without_details(web, db, gw, tools):
    sign_in(web)
    save_site(web)
    tools.error = RuntimeError("password=hunter2 postgres://secret@host/db")
    assert run(web).status_code == 202
    body = web.get("/api/site/plan").json()
    assert body["running"] is False and body["plan"]["status"] == "no_data" and body["plan"]["items"] == []
    assert "hunter2" not in web.get("/api/site/plan").text and "secret@host" not in web.get("/api/site/plan").text
    assert body["plan"]["reason"] == "Внутренняя ошибка проверки, повторите позже"


def test_nul_in_site_markup_still_stores_the_plan(web, db, gw, tools):
    sign_in(web)
    save_site(web)
    ld = '{"@type":"X\\u0000Y"}'
    tools.site = good_site(**{"https://shop.ru/": (200, html(links=["/a", "/b"], ld=ld, canonical="https://shop.ru/"))})
    assert run(web).status_code == 202
    body = web.get("/api/site/plan").json()
    assert body["running"] is False and body["plan"]["status"] == "ok"


def test_failed_store_writes_no_data_instead_of_leaving_the_run_going(web, db, gw, tools, monkeypatch):
    sign_in(web)
    save_site(web)
    real = svc.store
    calls = []

    def flaky(db_, client_id, slot, plan):
        calls.append(plan["status"])
        if len(calls) == 1:
            raise RuntimeError("база отклонила запись")
        return real(db_, client_id, slot, plan)

    monkeypatch.setattr(svc, "store", flaky)
    assert run(web).status_code == 202
    body = web.get("/api/site/plan").json()
    assert body["running"] is False and body["plan"]["status"] == "no_data" and "сохранить" in body["plan"]["reason"]


def test_unavailable_or_bot_wall_site_is_no_data(web, db, gw, tools):
    sign_in(web)
    save_site(web)
    tools.result = {"status": "bot_check", "reason": "Сайт закрыт проверкой от ботов", "checked_at": "2026-12-15T10:00:00Z"}
    run(web)
    plan = web.get("/api/site/plan").json()["plan"]
    assert plan["status"] == "no_data" and "ботов" in plan["reason"] and tools.crawl_calls == 0
    assert all(c["status"] != "ok" for c in plan["coverage"] if c["id"] in ("broken_links", "orphans", "title_missing"))


def test_runner_refusing_the_job_does_not_leave_a_running_row(web, db, gw, tools):
    sign_in(web)
    save_site(web)

    class Broken:
        def submit(self, fn):
            raise RuntimeError("pool is shut down")

    web.app.dependency_overrides[svc.get_runner] = lambda: Broken()
    assert run(web).status_code == 202
    body = web.get("/api/site/plan").json()
    assert body["running"] is False and body["plan"]["status"] == "no_data"
    assert svc._slots.acquire(blocking=False)  # слот освобожден
    svc.release()


def test_changed_site_marks_the_old_plan_outdated(web, db, gw, tools):
    sign_in(web)
    save_site(web)
    run(web)
    save_site(web, "https://other.example.ru")
    body = web.get("/api/site/plan").json()
    assert body["outdated"] is True and body["plan"]["site_url"] == URL and body["retry_after"] == 0


def test_late_result_of_an_old_run_does_not_overwrite_a_newer_one(web, db, gw, tools):
    sign_in(web)
    save_site(web)
    run(web)
    cid = db.scalar(select(SitePlan.client_id))
    old_slot = db.scalar(select(SitePlan.started_at))
    expire(db)
    run(web)  # новый запуск занял слот
    from echo_api import site_plan
    svc.store(db, cid, old_slot, site_plan.failed(URL, "поздний результат старого запуска"))
    assert web.get("/api/site/plan").json()["plan"]["status"] == "ok"


def test_concurrent_starts_make_one_run(web, db, gw, tools):
    sign_in(web)
    save_site(web)
    web.app.dependency_overrides[svc.get_runner] = lambda: Hold()
    statuses = []

    def go():
        statuses.append(TestClient(app, follow_redirects=False, cookies=web.cookies).post("/api/site/plan", headers=H).status_code)

    threads = [threading.Thread(target=go) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert statuses == [202] * 4
    assert db.scalar(select(text("count(*)")).select_from(SitePlan)) == 1


def test_support_mode_reads_plan_but_cannot_run(web, db, gw, tools, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    save_site(petr)
    run(petr)
    cid = petr.get("/api/me").json()["client"]["id"]
    assert web.post("/api/support/start", json={"client_id": cid, "reason": "Проверка заявки"}, headers=H).status_code == 200
    assert web.get("/api/site/plan").json()["plan"]["status"] == "ok"
    r = web.post("/api/site/plan", headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "support_read_only"})
    assert len(tools.probe_calls) == 1


def test_default_tools_are_the_closed_site_only_probe_and_detail_crawl(monkeypatch):
    seen = {}
    monkeypatch.setattr(svc.site_probe, "probe", lambda url, **kw: seen.update(probe=(url, kw)) or {"status": "unavailable"})
    monkeypatch.setattr(svc.audit_crawl, "crawl", lambda result, **kw: seen.update(crawl=kw) or {})
    svc.Tools.probe("https://shop.ru")
    svc.Tools.crawl({})
    assert seen["probe"] == ("https://shop.ru", {"same_site_only": True})  # только введенный сайт, не любые адреса
    assert seen["crawl"] == {"detail": True}


def test_real_fetcher_refuses_internal_addresses(monkeypatch):
    """Настоящий обход через настоящий Fetcher: сайт, чье имя указывает на внутренний адрес, не запрашивается."""
    from echo_api import site_probe
    result = site_probe.probe("https://internal.example", resolver=lambda host, port: ["127.0.0.1"], same_site_only=True)
    assert result["status"] == "unavailable" and result["reason_code"] == "blocked_address"
    crawled = ac.crawl({"status": "ok", "url": "https://internal.example", "final_url": "https://internal.example/",
                        "response": {"status": 200}, "sitemap": {"status": "ok", "exists": False}},
                       fetch=ac.default_fetch("internal.example", resolver=lambda host, port: ["10.0.0.5"],
                                              connector=lambda *a, **k: pytest.fail("соединение с внутренним адресом")),
                       sleep=lambda s: None, detail=True)
    assert crawled["status"] == "no_data" and crawled["pages"] == []


def test_html_helper_is_importable():
    assert "<h1>" in html()


class ProfileTools(FakeTools):
    """Обход с признаком «О компании» (решение 935): запоминает, с каким profile его позвали."""

    def __init__(self):
        super().__init__()
        self.profiles = []

    def crawl(self, result, profile=False):
        self.profiles.append(profile)
        extra = {"order": svc.company_extract.profile_order, "capture": "profile"} if profile else {}
        return ac.crawl(result, fetch=self.site, sleep=lambda s: None, detail=True, **extra)


@pytest.mark.parametrize("mode,expect", [("off", False), ("all", True), ("bad value", False)])
def test_company_profile_switch_controls_crawl_capture(web, db, gw, monkeypatch, mode, expect):
    """Порядок обхода и захват текста только у клиента под выключателем; план строится и хранится как прежде,
    текста захвата в плане нет."""
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", mode)
    t = ProfileTools()
    app.dependency_overrides[svc.get_tools] = lambda: t
    app.dependency_overrides[svc.get_runner] = lambda: svc.InlineRunner()
    sign_in(web)
    save_site(web)
    assert run(web).status_code == 202
    assert t.profiles == [expect]
    body = web.get("/api/site/plan").json()
    assert body["plan"]["status"] == "ok"
    stored = db.scalar(select(SitePlan.result))
    assert "captures" not in str(stored)
