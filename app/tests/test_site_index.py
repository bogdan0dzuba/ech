"""Индекс страниц сайта для стратегии и решение человека по «нужна проверка» (Issue #624, A9-02, A9-18).

Сеть подменена: сайт это словарь адрес -> ответ (test_site_plan.Site), обход и дочитывание идут через настоящие
audit_crawl и site_index. Критерии Issue: сайт на 430 страниц с картой сайта получает новые темы; тема «нужна
проверка» переводится человеком и попадает в план.
"""
import pytest
from helpers import ORIGIN, sign_in, stable_text
from sqlalchemy import event, select, text
from test_site_plan import HOME, Site, html, probe, sitemap
from test_site_plan_api import FakeTools
from test_strategy_api import client_of, sign_boss, t, topics_body

from echo_api import audit_crawl, audit_service, site_index, site_index_service
from echo_api import site_plan_service as plan_svc
from echo_api import strategy as st
from echo_api import strategy_service as svc
from echo_api.main import app
from echo_api.models import PlatformAuditLog, SiteIndex, SiteIndexPage
from echo_api.site_probe import ProbeError

H = {"Origin": ORIGIN}
ROBOTS = "https://shop.ru/robots.txt"
MAP = "https://shop.ru/sitemap.xml"


def big_site(n=430, over=None, robots="User-agent: *\nDisallow: /cart\n"):
    """Сайт на n страниц: все в карте сайта, главная ссылается на первые пять. Страница 300 про чистку дымохода,
    страница 7 закрыта noindex, остальные с нейтральными заголовками."""
    urls = ["https://shop.ru/p%d" % i for i in range(1, n + 1)]
    pages = {ROBOTS: (200, robots, "text/plain"),
             HOME: (200, html(title="Магазин печей", links=["/p1", "/p2", "/p3", "/p4", "/p5"], h1="Печи")),
             MAP: (200, sitemap(HOME, *urls), "application/xml")}
    for i, u in enumerate(urls, 1):
        pages[u] = (200, html(title="Заметка номер %d" % i, h1="Заметка %d" % i, links=["/"]))
    pages["https://shop.ru/p300"] = (200, html(title="Чистка дымохода печи", h1="Чистка дымохода"))
    pages["https://shop.ru/p7"] = (200, html(title="Кладка камина под ключ", h1="Кладка камина", noindex=True))
    pages.update(over or {})
    return Site(pages)


@pytest.fixture
def tools():
    def make(site, entries=431):
        tl = FakeTools(site=site, result=probe(entries=entries))
        app.dependency_overrides[plan_svc.get_tools] = lambda: tl
        app.dependency_overrides[plan_svc.get_runner] = lambda: plan_svc.InlineRunner()
        return tl
    yield make


def setup(web, db, gw):
    sign_in(web)
    assert web.put("/api/site", json={"url": "shop.ru", "engine": "wordpress"}, headers=H).status_code == 200
    r = web.put("/api/brief", json={"data": {"services": "Печи и камины", "goal": "заявки", "regions": "Москва"}},
                headers=H)
    assert r.status_code == 200, r.text
    return client_of(db)


def run_plan(web, db):
    db.execute(text("UPDATE site_plan SET finished_at = now() - interval '1 hour'"))
    db.commit()
    r = web.post("/api/site/plan", headers=H)
    assert r.status_code in (200, 202), r.text
    db.expire_all()


def import_topics(b, db, cid, *topics, month=5):
    url = "/api/admin/clients/%s" % cid
    r = b.post(url + "/strategy-topics", json=topics_body(db, cid, *topics), headers=H)
    assert r.status_code == 201, r.text
    r = b.put(url + "/strategy-month", json={"month_articles": month, "reason": "по договору"}, headers=H)
    assert r.status_code == 200


def build(web):
    r = web.post("/api/strategy", headers=H)
    assert r.status_code == 201, r.text
    return r.json()


def cards(body):
    return {c["query"]: c for c in body["strategy"]["result"]["topics"]}


TOPICS = (t("ремонт газового котла"), t("чистка дымохода"), t("кладка камина"))


# ---------------------------------------------------------------- критерий 1: сайт больше 100 страниц

def test_site_of_430_pages_with_sitemap_gets_new_topics(web, db, gw, monkeypatch, tools):
    tl = tools(big_site())
    cid = setup(web, db, gw)
    run_plan(web, db)
    plan = web.get("/api/site/plan").json()["plan"]
    assert plan["crawl"]["stop"] == "cap" and plan["crawl"]["checked"] == 100  # обход по-прежнему 100 страниц
    b = sign_boss(gw, monkeypatch)
    import_topics(b, db, cid, *TOPICS)
    body = build(web)
    res = body["strategy"]["result"]
    idx = res["pages"]["index"]
    assert res["pages"]["status"] == "ok" and idx["complete"] is True
    assert idx["total"] == idx["read"] == 431 and idx["unreadable"] == idx["pending"] == 0
    c = cards(body)
    assert c["ремонт газового котла"]["decision"] == "new"  # своей страницы нет среди всех 431 адреса карты
    # страница 300 лежит за пределом обхода в 100 страниц: ее нашло дочитывание
    assert c["чистка дымохода"]["decision"] == "update"
    assert c["чистка дымохода"]["nearest"]["url"] == "https://shop.ru/p300"
    # страница под noindex своя: тема под ее запрос не новая статья
    assert c["кладка камина"]["decision"] == "update" and c["кладка камина"]["nearest"]["noindex"] is True
    assert res["month_plan"]["status"] == "ok" and c["ремонт газового котла"]["key"] in res["month_plan"]["topics"]
    assert tl.reader_hosts == ["shop.ru"]  # дочитывание только по своему сайту


def test_each_address_is_requested_once_and_robots_is_respected(web, db, gw, tools):
    site = big_site(over={"https://shop.ru/p50": (200, html(title="Корзина"))},
                    robots="User-agent: *\nDisallow: /p50\n")
    tools(site)
    cid = setup(web, db, gw)
    run_plan(web, db)
    calls = [u for u in site.calls if "/p" in u]
    assert len(calls) == len(set(calls))  # что прочитал обход, дочитывание не запрашивает
    assert "https://shop.ru/p50" not in calls
    row = db.get(SiteIndexPage, (cid, "https://shop.ru/p50"))
    assert row.kind == "robots"
    index = svc.page_index(db, cid, svc.site_of(db, cid))
    assert index["complete"] is True  # закрытый robots.txt адрес это окончательный ответ


def test_pass_resumes_where_it_stopped(web, db, gw, monkeypatch, tools):
    """Проход оборвался (перезапуск службы): прочитанное сохранено пачками, следующий проход читает только остаток."""
    site = big_site(n=200)
    tools(site)
    real = site.__call__
    seen = []

    def failing(url, limit):
        if url.startswith("https://shop.ru/p") and len(seen) >= 150:
            raise RuntimeError("служба перезапускается")
        seen.append(url)
        return real(url, limit)

    cid = setup(web, db, gw)
    monkeypatch.setattr(Site, "__call__", lambda self, url, limit: failing(url, limit))
    run_plan(web, db)
    state = db.get(SiteIndex, cid)
    assert state.running is False and state.stop == "internal"
    index = svc.page_index(db, cid, svc.site_of(db, cid))
    assert index["complete"] is False and 0 < index["pending"] < 201
    done = {u for u, in db.execute(select(SiteIndexPage.url).where(SiteIndexPage.client_id == cid)).all()}
    monkeypatch.setattr(Site, "__call__", lambda self, url, limit: real(url, limit))
    site.calls.clear()
    tl = FakeTools(site=site, result=probe(entries=201))
    assert plan_svc.audit_service  # тот же процесс
    site_index_service._slots.acquire(blocking=False)
    site_index_service.run_pass(cid, "https://shop.ru", "shop.ru", "https", tl)
    again = {u for u in site.calls if u in done and u != ROBOTS}
    assert again == set()  # уже прочитанное не запрашивается снова
    db.expire_all()
    assert svc.page_index(db, cid, svc.site_of(db, cid))["complete"] is True


def test_unfinished_index_keeps_check_with_reason(web, db, gw, monkeypatch, tools):
    tools(big_site())
    monkeypatch.setattr(site_index_service, "PASS_BUDGET", 0.0)  # проход сразу упирается в предел времени
    cid = setup(web, db, gw)
    run_plan(web, db)
    assert db.get(SiteIndex, cid).stop == "budget"
    b = sign_boss(gw, monkeypatch)
    import_topics(b, db, cid, *TOPICS)
    c = cards(build(web))["ремонт газового котла"]
    assert c["decision"] == "check"
    assert "прочитано 100 из 431" in c["decision_reason"] and "следующий запуск плана" in c["decision_reason"]


def test_unanswered_pages_make_index_incomplete(web, db, gw, monkeypatch, tools):
    tools(big_site(over={"https://shop.ru/p250": (503, "busy"), "https://shop.ru/p251": ProbeError("timeout", "t")}))
    cid = setup(web, db, gw)
    run_plan(web, db)
    index = svc.page_index(db, cid, svc.site_of(db, cid))
    assert index["complete"] is False and index["unreadable"] == 2 and index["pending"] == 0
    b = sign_boss(gw, monkeypatch)
    import_topics(b, db, cid, *TOPICS)
    assert "не ответили 2" in cards(build(web))["ремонт газового котла"]["decision_reason"]


def test_rate_limit_of_site_stops_the_pass(web, db, gw, tools):
    site = big_site(over={"https://shop.ru/p150": (429, "slow down")})
    tools(site)
    cid = setup(web, db, gw)
    run_plan(web, db)
    assert db.get(SiteIndex, cid).stop == "limited"
    assert "https://shop.ru/p151" not in site.calls  # после 429 дальше не идем
    assert svc.page_index(db, cid, svc.site_of(db, cid))["complete"] is False


def test_busy_domain_stops_the_pass_without_reading(web, db, gw, monkeypatch, tools):
    site = big_site()
    tools(site)
    monkeypatch.setattr(site_index_service, "LOCK_WAIT", 0.01)
    cid = setup(web, db, gw)
    real = site_index_service.run_pass

    def held(*a, **kw):
        lock = audit_service._domain_lock("shop.ru")
        lock.acquire()
        try:
            return real(*a, **kw)
        finally:
            lock.release()

    monkeypatch.setattr(site_index_service, "run_pass", held)
    run_plan(web, db)
    assert db.get(SiteIndex, cid).stop == "busy"
    assert "https://shop.ru/p300" not in site.calls


def test_site_change_starts_index_anew(web, db, gw, tools):
    tools(big_site(n=150))
    cid = setup(web, db, gw)
    run_plan(web, db)
    assert db.scalar(select(SiteIndexPage.url).where(SiteIndexPage.client_id == cid).limit(1))
    assert web.put("/api/site", json={"url": "other.ru", "engine": "wordpress"}, headers=H).status_code == 200
    db.expire_all()
    assert svc.page_index(db, cid, svc.site_of(db, cid)) is None  # индекс прежнего адреса не используется
    crawl = {"status": "ok", "sitemap_state": "none", "sitemap_urls": [], "pages": [
        {"url": "https://other.ru/", "status": 200, "title": "Другой", "h1_text": None, "noindex": False}]}
    assert site_index_service.record(db, cid, "https://other.ru", crawl) is False
    urls = db.scalars(select(SiteIndexPage.url).where(SiteIndexPage.client_id == cid)).all()
    assert urls == ["https://other.ru/"]


def test_noindex_site_gets_own_pages(web, db, gw, monkeypatch, tools):
    """Сайт целиком под noindex (echo-ai.tech до SITE_INDEX=1): индекс не пустой, новые темы возможны."""
    pages = {ROBOTS: (200, "User-agent: *\nAllow: /\n", "text/plain"),
             HOME: (200, html(title="Продвижение сайтов", links=["/a", "/b"], noindex=True)),
             "https://shop.ru/a": (200, html(title="Аудит сайта бесплатно", noindex=True)),
             "https://shop.ru/b": (200, html(title="Цены на продвижение", noindex=True)),
             MAP: (200, sitemap(HOME, "https://shop.ru/a", "https://shop.ru/b"), "application/xml")}
    tools(Site(pages), entries=3)
    cid = setup(web, db, gw)
    run_plan(web, db)
    b = sign_boss(gw, monkeypatch)
    import_topics(b, db, cid, t("аудит сайта"), t("ремонт газового котла"))
    body = build(web)
    assert body["strategy"]["result"]["pages"]["status"] == "ok"
    c = cards(body)
    assert c["аудит сайта"]["decision"] == "update" and c["ремонт газового котла"]["decision"] == "new"


def test_export_site_pages_include_index_beyond_crawl(web, db, gw, tools):
    from echo_api import generation_input as gen
    tools(big_site())
    cid = setup(web, db, gw)
    run_plan(web, db)
    urls = [p[0] for p in gen.site_pages(db, cid)]
    assert "https://shop.ru/p300" in urls and "https://shop.ru/p7" in urls and len(urls) == len(set(urls)) == 431


# ---------------------------------------------------------------- критерий 2: решение человека

def test_check_topic_is_decided_by_human_and_goes_to_plan(web, db, gw, monkeypatch, tools):
    tools(big_site())
    monkeypatch.setattr(site_index_service, "PASS_BUDGET", 0.0)  # индекс неполный: правило отвечает «нужна проверка»
    cid = setup(web, db, gw)
    run_plan(web, db)
    b = sign_boss(gw, monkeypatch)
    import_topics(b, db, cid, t("ремонт газового котла"), t("чистка дымохода"))  # обе без совпадения в первых 100
    body = build(web)
    c = cards(body)["ремонт газового котла"]
    assert c["decision"] == "check" and body["strategy"]["result"]["month_plan"]["status"] == "no_data"
    url = "/api/admin/clients/%s/strategy-reviews" % cid
    # клиент решения человека Echo AI не ставит
    assert web.post(url, json={"key": c["key"], "decision": "new"}, headers=H).status_code in (401, 403)
    view = b.get("/api/admin/clients/%s/strategy-topics" % cid).json()["review"]
    assert c["key"] in [x["key"] for x in view["topics"]] and view["pages"]["complete"] is False
    r = b.post(url, json={"key": c["key"], "decision": "new", "reason": "сверили с сайтом вручную"}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["review"]["reviews"][0]["decision"] == "new"
    assert web.get("/api/strategy").json()["stale"] == ["reviews_changed"]
    body = build(web)
    c2 = cards(body)["ремонт газового котла"]
    res = body["strategy"]["result"]
    assert c2["decision"] == "new" and c2["rule_decision"] == "check" and c2["review"]["applied"] is True
    assert c2["decision_reason"].startswith("решение Echo AI: новая статья")
    assert res["month_plan"]["status"] == "ok" and res["month_plan"]["topics"] == [c2["key"]]
    s = body["strategy"]
    r = web.post("/api/strategy/approve", json={"version": s["version"], "plan_sha": s["plan_sha"]}, headers=H)
    assert r.status_code == 200, r.text
    db.expire_all()
    assert [x["key"] for x in svc.approved_plan(db, cid)["topics"]] == [c2["key"]]
    # журнал платформы: решение есть, текста темы нет
    log = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "strategy.topic_review")).all()
    assert len(log) == 1 and log[0].detail["decision"] == "new" and c2["key"] not in str(log[0].detail)
    # снятое решение человека выводит тему из согласованного плана: она держалась на нем
    r = b.post(url + "/remove", json={"key": c2["key"]}, headers=H)
    assert r.status_code == 200 and r.json()["review"]["reviews"] == []
    db.expire_all()
    plan = svc.approved_plan(db, cid)
    assert plan["topics"] == [] and plan["excluded"] == [c2["key"]]


def test_review_rules(web, db, gw, monkeypatch, tools):
    tools(big_site())
    cid = setup(web, db, gw)
    run_plan(web, db)
    b = sign_boss(gw, monkeypatch)
    import_topics(b, db, cid, *TOPICS)
    c = cards(build(web))
    url = "/api/admin/clients/%s/strategy-reviews" % cid
    upd = c["чистка дымохода"]["key"]
    # найденную правилом свою страницу человек «новой» не делает
    assert b.post(url, json={"key": upd, "decision": "new"}, headers=H).json() == {"error": "not_check"}
    assert b.post(url, json={"key": upd, "decision": "refuse"}, headers=H).json() == {"error": "reason_required"}
    assert b.post(url, json={"key": upd, "decision": "maybe", "reason": "x"}, headers=H).status_code == 422
    assert b.post(url, json={"key": "нет такой", "decision": "refuse", "reason": "x"}, headers=H).status_code == 404
    new = c["ремонт газового котла"]["key"]
    s = build(web)["strategy"]
    assert web.post("/api/strategy/approve", json={"version": s["version"], "plan_sha": s["plan_sha"]},
                    headers=H).status_code == 200
    # отказ Echo AI после согласования исключает тему из выгрузки, как отклонение клиентом
    r = b.post(url, json={"key": new, "decision": "refuse", "reason": "услуги больше нет"}, headers=H)
    assert r.status_code == 200
    db.expire_all()
    assert new in svc.approved_plan(db, cid)["excluded"]
    c2 = cards(build(web))["ремонт газового котла"]
    assert c2["decision"] == "refuse" and "услуги больше нет" in c2["decision_reason"] and c2["rule_decision"] == "new"


def test_human_new_does_not_override_rule_that_found_own_page():
    """«Новая» ставилась поверх «нужна проверка»; следующая сборка нашла свою страницу (индекс дочитан) или правило
    отказало: старое решение человека итог не меняет."""
    for rule in ("update", "refuse", "new"):
        card = {"decision": rule, "decision_reason": "правило"}
        st._apply_review(card, {"decision": "new", "reason": "", "at": "2026-12-16T10:00:00Z"})
        assert card["decision"] == rule and card["rule_decision"] == rule
        assert card["review"]["applied"] is False and card["decision_reason"] == "правило"
    card = {"decision": "check", "decision_reason": "правило"}
    st._apply_review(card, {"decision": "new", "reason": "", "at": None})
    assert card["decision"] == "new" and card["review"]["applied"] is True and card["rule_decision"] == "check"
    card = {"decision": "update", "decision_reason": "правило"}
    st._apply_review(card, {"decision": "refuse", "reason": "нет услуги", "at": None})
    assert card["decision"] == "refuse" and card["review"]["applied"] is True


# ---------------------------------------------------------------- своя страница вне карты сайта, замок, поддержка

def test_own_pages_outside_sitemap_are_found_through_links(web, db, gw, monkeypatch, tools):
    """Карта сайта прочитана целиком, но перечисляет только 10 разделов; лента блога идет цепочкой ссылок, страница
    про дымоход на глубине 300, за пределом обхода. Ссылки прочитанных страниц пополняют список: страница найдена."""
    pages = {ROBOTS: (200, "User-agent: *\nAllow: /\n", "text/plain")}
    sec = ["https://shop.ru/s%d" % i for i in range(1, 11)]
    pages[HOME] = (200, html(title="Магазин печей", links=["/s%d" % i for i in range(1, 11)] + ["/blog/1"], h1="Печи"))
    pages[MAP] = (200, sitemap(HOME, *sec), "application/xml")
    for u in sec:
        pages[u] = (200, html(title="Раздел " + u[-2:], links=["/"]))
    for i in range(1, 400):
        pages["https://shop.ru/blog/%d" % i] = (200, html(title="Лента %d" % i, h1="Лента %d" % i,
                                                          links=["/blog/%d" % (i + 1)]))
    pages["https://shop.ru/blog/300"] = (200, html(title="Чистка дымохода печи", h1="Чистка дымохода",
                                                    links=["/blog/301"]))
    tools(Site(pages), entries=11)
    cid = setup(web, db, gw)
    run_plan(web, db)
    assert web.get("/api/site/plan").json()["plan"]["crawl"]["stop"] == "cap"
    b = sign_boss(gw, monkeypatch)
    import_topics(b, db, cid, t("чистка дымохода"), t("ремонт газового котла"))
    body = build(web)
    idx = body["strategy"]["result"]["pages"]["index"]
    assert idx["complete"] is True and idx["sitemap"] == 11 and idx["total"] == 411 and idx["lost"] == 0
    c = cards(body)
    assert c["чистка дымохода"]["decision"] == "update"
    assert c["чистка дымохода"]["nearest"]["url"] == "https://shop.ru/blog/300"
    assert c["ремонт газового котла"]["decision"] == "new"


def test_links_beyond_the_list_keep_index_incomplete(web, db, gw, monkeypatch, tools):
    """Ссылок больше предела списка: индекс неполный, тема без совпадения остается «нужна проверка»."""
    monkeypatch.setattr(site_index, "MAX_TARGETS", 150)
    pages = {ROBOTS: (200, "User-agent: *\nAllow: /\n", "text/plain")}
    pages[HOME] = (200, html(title="Магазин печей", links=["/blog/1"], h1="Печи"))
    pages[MAP] = (200, sitemap(HOME), "application/xml")
    for i in range(1, 300):
        pages["https://shop.ru/blog/%d" % i] = (200, html(title="Лента %d" % i, links=["/blog/%d" % (i + 1)]))
    tools(Site(pages), entries=1)
    cid = setup(web, db, gw)
    run_plan(web, db)
    b = sign_boss(gw, monkeypatch)
    import_topics(b, db, cid, t("ремонт газового котла"))
    body = build(web)
    idx = body["strategy"]["result"]["pages"]["index"]
    assert idx["complete"] is False and idx["cut"] is True and idx["total"] == 150
    c = cards(body)["ремонт газового котла"]
    assert c["decision"] == "check" and "больше предела списка" in c["decision_reason"]


def test_batch_releases_domain_lock_before_plan_and_audit_give_up(web, db, gw, monkeypatch, tools):
    """Медленный сайт (ответ 5 с): пачка отпускает замок домена раньше, чем обход плана и аудит перестают его ждать."""
    site = big_site(n=200)
    tl = tools(site)
    monkeypatch.setattr(site_index_service, "PASS_BUDGET", 0.0)
    cid = setup(web, db, gw)
    run_plan(web, db)
    monkeypatch.setattr(site_index_service, "PASS_BUDGET", 600.0)
    now = [0.0]

    class Slow(site_index.Reader):
        def read(self, url):
            now[0] += 5.4
            return super().read(url)

    tl.reader = lambda host, scheme: Slow(site, scheme, host, sleep=lambda s: None)
    holds, real = [], audit_service._domain_lock

    class Lock:
        def __init__(self, lk):
            self.lk = lk

        def acquire(self, timeout=-1):
            ok = self.lk.acquire(timeout=timeout)
            self.at = now[0]
            return ok

        def release(self):
            holds.append(now[0] - self.at)
            self.lk.release()

    monkeypatch.setattr(audit_service, "_domain_lock", lambda h: Lock(real(h)))
    assert site_index_service._slots.acquire(blocking=False)
    site_index_service.run_pass(cid, "https://shop.ru", "shop.ru", "https", tl, clock=lambda: now[0])
    assert len(holds) > 1 and max(holds) < audit_service.CRAWL_LOCK_WAIT
    db.expire_all()
    assert svc.page_index(db, cid, svc.site_of(db, cid))["complete"] is True  # проход дочитал все, пачками короче


def test_pass_without_reading_does_not_make_strategy_stale(web, db, gw, monkeypatch, tools):
    tl = tools(big_site(n=150))
    monkeypatch.setattr(site_index_service, "PASS_BUDGET", 0.0)
    cid = setup(web, db, gw)
    run_plan(web, db)
    b = sign_boss(gw, monkeypatch)
    import_topics(b, db, cid, t("ремонт газового котла"))
    build(web)
    assert web.get("/api/strategy").json()["stale"] == []
    monkeypatch.setattr(site_index_service, "LOCK_WAIT", 0.01)
    monkeypatch.setattr(site_index_service, "PASS_BUDGET", 600.0)
    lk = audit_service._domain_lock("shop.ru")
    lk.acquire()
    try:
        assert site_index_service._slots.acquire(blocking=False)
        site_index_service.run_pass(cid, "https://shop.ru", "shop.ru", "https", tl)
    finally:
        lk.release()
    db.expire_all()
    state = db.get(SiteIndex, cid)
    assert state.stop == "busy" and state.running is False and state.pass_id is None
    assert web.get("/api/strategy").json()["stale"] == []


def test_stale_check_sees_new_index_without_reading_pages(web, db, gw, monkeypatch, tools):
    """Сверка идет на каждый запрос стратегии: версия индекса берется из одной строки, без ссылок страниц (Issue #654)."""
    tools(big_site(n=150))
    cid = setup(web, db, gw)
    run_plan(web, db)
    b = sign_boss(gw, monkeypatch)
    import_topics(b, db, cid, t("ремонт газового котла"))
    build(web)
    asked = []

    def spy(_conn, _cur, sql, *_rest):
        asked.append(sql)

    event.listen(db.get_bind().engine, "before_cursor_execute", spy)
    try:
        assert web.get("/api/strategy").json()["stale"] == []
    finally:
        event.remove(db.get_bind().engine, "before_cursor_execute", spy)
    assert any("site_index" in sql for sql in asked)
    assert not any("site_index_page" in sql or "site_index.targets" in sql for sql in asked)
    for column in ("updated_at", "finished_at"):  # новый список адресов и конец прохода
        db.execute(text(f"UPDATE site_index SET {column} = {column} + interval '1 second'"))
        db.commit()
        assert web.get("/api/strategy").json()["stale"] == ["index_changed"], column
        db.execute(text(f"UPDATE site_index SET {column} = {column} - interval '1 second'"))
        db.commit()
        assert web.get("/api/strategy").json()["stale"] == [], column
    db.execute(text("UPDATE site_index SET site_url = 'https://other.ru'"))  # индекс прежнего адреса не свой
    db.commit()
    assert web.get("/api/strategy").json()["stale"] == ["index_changed"]


def test_support_mode_does_not_see_google_numbers_in_strategy(web, db, gw, monkeypatch):
    """Решение 110, п. 4: числа Search Console и GA4 видит только клиент, поддержка получает статус и причину."""
    import json

    from fastapi.testclient import TestClient
    from test_site_health import SEARCH, rec

    from echo_api import yandex_oauth as y
    from echo_api.models import Connection
    from echo_api.models import Site as SiteRow
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    pid = petr.get("/api/me").json()["client"]["id"]
    db.add(SiteRow(client_id=pid, url="https://petr.example", engine="other", metrika_counter_id=1,
                   webmaster_host_id="https:petr.example:443", gsc_site_url="sc-domain:petr.example"))
    db.add(Connection(client_id=pid, provider="google", provider_uid="", status="active",
                      scopes="https://www.googleapis.com/auth/webmasters.readonly"))
    db.commit()
    rec(db, pid, "search", SEARCH)
    rec(db, pid, "google_search", {"impressions": 98765, "clicks": 40, "ctr": 4.44, "avg_position": 7.5})
    assert petr.post("/api/strategy", headers=H).status_code == 201
    own = [s for s in petr.get("/api/strategy").json()["strategy"]["result"]["state"] if s["key"] == "gsc"][0]
    assert own["status"] == "ok" and "98765" in json.dumps(own)  # клиент свои числа видит
    assert web.post("/api/support/start", json={"client_id": pid, "reason": "проверка"}, headers=H).status_code == 200
    seen = web.get("/api/strategy")
    assert seen.status_code == 200
    gsc = [s for s in seen.json()["strategy"]["result"]["state"] if s["key"] == "gsc"][0]
    assert gsc["status"] == "no_data" and gsc["reason"] == "support_hidden" and gsc["items"] == []
    assert gsc["period"] is None and gsc["observed_at"] is None
    assert "98765" not in stable_text(seen.json())


# ---------------------------------------------------------------- проход: метка, смена адреса, старые ответы

def test_old_pass_does_not_touch_new_pass_and_site_change_frees_claim(web, db, gw, monkeypatch, tools):
    tools(big_site(n=150))
    monkeypatch.setattr(site_index_service, "PASS_BUDGET", 0.0)
    cid = setup(web, db, gw)
    run_plan(web, db)
    first = site_index_service.claim(db, cid, "https://shop.ru")
    assert first is not None and site_index_service.claim(db, cid, "https://shop.ru") is None  # проход уже идет
    db.execute(text("UPDATE site_index SET heartbeat_at = now() - interval '1 hour'"))
    db.commit()
    second = site_index_service.claim(db, cid, "https://shop.ru")  # первый оборван: отметка устарела
    assert second is not None and second[1] != first[1]
    # оборванный проход проснулся: ни писать, ни снимать отметку нового он не может
    assert site_index_service.save(db, cid, "https://shop.ru", [("https://shop.ru/p1", {"kind": "gone"})],
                                   first[1]) is None
    site_index_service.finish(db, cid, "https://shop.ru", None, first[1], True)
    db.expire_all()
    state = db.get(SiteIndex, cid)
    assert state.running is True and state.pass_id == second[1]
    # адрес «не из списка» проход не пишет
    assert site_index_service.save(db, cid, "https://shop.ru", [("https://shop.ru/zzz", {"kind": "gone"})],
                                   second[1]) == []
    assert db.get(SiteIndexPage, (cid, "https://shop.ru/zzz")) is None
    # смена адреса сайта: проход старого адреса больше не держит индекс, новый занимается сразу
    assert web.put("/api/site", json={"url": "other.ru", "engine": "wordpress"}, headers=H).status_code == 200
    crawl = {"status": "ok", "sitemap_state": "complete", "sitemap_urls": ["https://other.ru/", "https://other.ru/a"],
             "pages": [{"url": "https://other.ru/", "status": 200, "title": "Другой", "links_lost": 0}]}
    assert site_index_service.record(db, cid, "https://other.ru", crawl) is True
    assert site_index_service.claim(db, cid, "https://other.ru") is not None


def test_old_answers_are_read_again(web, db, gw, tools):
    tools(big_site(n=120))
    cid = setup(web, db, gw)
    run_plan(web, db)
    urls = db.get(SiteIndex, cid).targets
    assert site_index_service.pending(db, cid, urls) == []
    db.execute(text("UPDATE site_index_page SET fetched_at = now() - interval '31 days' WHERE url = :u"),
               {"u": "https://shop.ru/p110"})
    db.commit()
    assert site_index_service.pending(db, cid, urls) == ["https://shop.ru/p110"]


# ---------------------------------------------------------------- чистые правила

def _crawl(**over):
    base = {"status": "ok", "sitemap_state": "complete", "sitemap_urls": ["https://shop.ru/", "https://shop.ru/a"],
            "pages": [{"url": "https://shop.ru/", "status": 200, "title": "Главная", "h1_text": None, "noindex": False,
                       "links": ["https://shop.ru/a", "https://shop.ru/c", "https://shop.ru/c?sort=1"]}]}
    base.update(over)
    return base


def test_targets_order_and_links_without_query():
    tg = site_index.targets(_crawl())
    assert tg["urls"] == ["https://shop.ru/", "https://shop.ru/a", "https://shop.ru/c"]
    assert tg["sitemap_count"] == 2 and tg["cut"] is False and tg["sitemap_state"] == "complete"
    assert site_index.targets({"status": "no_data", "pages": []}) is None
    assert site_index.targets({"status": "ok", "pages": []}) is None  # обход не в режиме detail


def test_targets_cut_makes_index_incomplete(monkeypatch):
    monkeypatch.setattr(site_index, "MAX_TARGETS", 2)
    tg = site_index.targets(_crawl())
    assert tg["cut"] is True
    rows = {u: {"kind": "page"} for u in tg["urls"]}
    assert site_index.summary({"urls": tg["urls"], "sitemap_count": 2, "sitemap_state": "complete", "cut": True},
                              rows)["complete"] is False


@pytest.mark.parametrize("state,kinds,complete", [
    ("complete", ["page", "gone"], True),
    ("complete", ["page", "unreadable"], False),
    ("complete", ["page", None], False),
    ("partial", ["page", "page"], False),
    ("none", ["page", "page"], False),
])
def test_summary_completeness(state, kinds, complete):
    urls = ["https://shop.ru/", "https://shop.ru/a"]
    rows = {u: {"kind": k} for u, k in zip(urls, kinds, strict=True) if k}
    assert site_index.summary({"urls": urls, "sitemap_count": 2, "sitemap_state": state, "cut": False},
                              rows)["complete"] is complete


def test_summary_requires_sitemap_and_every_own_link():
    urls = ["https://shop.ru/", "https://shop.ru/a"]
    state = {"urls": urls, "sitemap_count": 2, "sitemap_state": "complete", "cut": False}
    page = {"kind": "page", "links": ["https://shop.ru/a"], "lost": 0}
    assert site_index.summary(state, {urls[0]: page, urls[1]: {"kind": "gone"}})["complete"] is True
    # пустая карта сайта с состоянием complete: полноты по карте нет
    assert site_index.summary({**state, "sitemap_count": 0}, {urls[0]: page, urls[1]: {"kind": "gone"}})[
        "complete"] is False
    # своей ссылки не видно (страница прочитана не вся или адрес глубже предела)
    got = site_index.summary(state, {urls[0]: {**page, "lost": 2}, urls[1]: {"kind": "gone"}})
    assert got["complete"] is False and got["lost"] == 2
    # ссылка на адрес вне списка (список не пополнен): индекс неполный
    got = site_index.summary(state, {urls[0]: {**page, "links": ["https://shop.ru/b"]}, urls[1]: {"kind": "gone"}})
    assert got["complete"] is False and got["cut"] is True
    why = st._index_why({**got, "cut": False, "lost": 2, "running": False}, {}, 2)
    assert "видны не все свои ссылки (не видно: 2" in why


def test_link_outside_the_list_is_seen_on_any_page():
    urls = ["https://shop.ru/", "https://shop.ru/a", "https://shop.ru/c"]
    state = {"urls": urls, "sitemap_count": 3, "sitemap_state": "complete", "cut": False}
    # те же страницы, записанные иначе: с www и со слешем в конце
    page = {"kind": "page", "links": ["https://www.shop.ru/a/", "https://shop.ru/c"], "lost": 0}
    assert site_index.summary(state, dict.fromkeys(urls, page))["complete"] is True
    for i in range(3):
        rows = dict.fromkeys(urls, page) | {urls[i]: {**page, "links": [*page["links"], "https://shop.ru/b"]}}
        got = site_index.summary(state, rows)
        assert got["cut"] is True and got["complete"] is False


def _state(n, rows=None, **over):
    """Сайт из n адресов карты: все прочитаны, кроме перечисленных в rows {номер: строка}."""
    urls = [over.pop("first", "https://shop.ru/p0"), *("https://shop.ru/p%d" % i for i in range(1, n))]
    out = {u: {"kind": "page", "links": [], "lost": 0, "title": "Страница"} for u in urls}
    for i, row in (rows or {}).items():
        out[urls[i]] = {**out[urls[i]], **row}
    state = {"urls": urls, "sitemap_count": n, "sitemap_state": "complete", "cut": False, **over}
    return site_index.summary(state, out)


LOST, SILENT = {"lost": 1}, {"kind": "unreadable"}


@pytest.mark.parametrize("n,rows,over,near", [
    (3, {0: LOST}, {}, True),  # одна обрезанная страница допустима на любом сайте
    (3, {0: {"lost": 2}}, {}, False),
    (39, {0: LOST, 1: LOST}, {}, False),
    (40, {0: LOST, 1: LOST}, {}, True),
    (40, {0: LOST, 1: LOST, 2: LOST}, {}, False),
    (19, {0: SILENT}, {}, False),  # адрес без ответа: только доля, маленькому сайту нельзя
    (20, {0: SILENT}, {}, True),
    (20, {0: SILENT, 1: LOST}, {}, False),  # пробелы складываются
    (100, {1: {"kind": None}}, {}, False),  # адрес еще не читали
    (100, {1: LOST}, {"sitemap_state": "partial"}, False),
    (100, {1: LOST}, {"sitemap_state": "none"}, False),
    (100, {1: LOST}, {"sitemap_count": 0}, False),
    (100, {1: LOST}, {"cut": True}, False),
    (100, {1: {"lost": 1, "links": ["https://shop.ru/new"]}}, {}, False),  # известный адрес вне списка
    (100, {}, {}, False),  # полный индекс: не «почти»
])
def test_nearly_full_index_limits(n, rows, over, near):
    got = _state(n, rows, **over)
    assert got["near"] is near and got["complete"] is (not rows and not over)
    code = st.pages_state(None, got)
    assert (code == "near") is near and (code == "full") is got["complete"]


def test_cut_home_page_needs_a_bigger_site():
    """На главной ссылки всего сайта: ее хвост на маленьком сайте это не малый пробел."""
    for home in ("https://shop.ru", "https://www.shop.ru/"):
        assert _state(1, {0: LOST}, first=home)["near"] is False
        assert _state(19, {0: LOST}, first=home)["near"] is False
        assert _state(19, {1: LOST}, first=home)["near"] is True
        assert _state(20, {0: LOST}, first=home)["near"] is True


def test_pages_state_codes():
    def code(rows=None, n=10, **over):
        extra = {k: over.pop(k) for k in ("running",) if k in over}
        return st.pages_state(None, {**_state(n, rows, **over), **extra})

    assert st.pages_state(None, None) == "none"
    assert code({1: {"kind": None}}) == "unread" and code({1: {"kind": None}}, running=True) == "reading"
    assert code({1: LOST}, sitemap_state="none") == "no_sitemap"
    assert code({1: LOST}, sitemap_state="partial") == "sitemap_partial"
    assert code({1: LOST}, cut=True) == "list_cut" and code({1: SILENT}) == "unanswered"
    assert code({1: {"lost": 5}}) == "links_lost"
    gone = {i: {"kind": "gone"} for i in range(10)}
    assert code(gone) == "no_pages"  # адреса есть, страниц ни одной: сравнивать не с чем
    crawl = {"plan": {"status": "ok", "crawl": {"partial": True},
                      "pages": [{"url": "https://shop.ru/", "title": "Печи"}]}}
    assert st.pages_state(crawl, None) == "crawl_partial"
    full = {"plan": {**crawl["plan"], "crawl": {"partial": False, "stop": None, "unreadable": 0, "links_dropped": 0,
                                                "sitemap": "complete"}}}
    assert st.pages_state(full, None) == "full"
    assert st.pages_state(full, _state(10, {1: LOST})) == "full"  # полный обход важнее пробелов индекса


BIG = "<!-- %s -->" % ("x" * 600_000)  # страница больше предела чтения 512 КБ


def _big(nofollow):
    """Страница с кодом внутри, как демо-кабинет: предел чтения обрезает ее до последней ссылки."""
    page = html(title="Демо", links=["/a"]).replace("</body>", BIG + "<a href='/tail'>x</a></body>")
    return page.replace("<head>", "<head><meta name=robots content='noindex, nofollow'>") if nofollow else page


@pytest.mark.parametrize("nofollow", [False, True])
def test_page_over_the_limit(nofollow):
    """Непрочитанный хвост это одна потеря и у страницы с nofollow: пробел остается виден в карточке темы."""
    r, site = _reader({"https://shop.ru/demo": (200, _big(nofollow))})
    r.open()
    got = r.read("https://shop.ru/demo")
    assert (got["kind"], got["lost"], got["links"], got["noindex"]) == ("page", 1, ["https://shop.ru/a"], nofollow)
    crawl = audit_crawl.crawl(probe(), fetch=Site({ROBOTS: (200, "", "text/plain"), HOME: (200, _big(nofollow)),
                                                   MAP: (200, sitemap(HOME), "application/xml")}),
                              sleep=lambda s: None, detail=True)
    home = next(p for p in crawl["pages"] if p["url"] == HOME)
    assert home["links_lost"] == 1 and home["links_hidden"] is True
    assert "links_unread" not in home and crawl["links_dropped"] == 1


def test_error_page_over_the_limit_loses_no_links():
    missing = "https://shop.ru/gone"
    crawl = audit_crawl.crawl(probe(), fetch=Site({ROBOTS: (200, "", "text/plain"), HOME: (200, html(links=["/gone"])),
                                                   MAP: (200, sitemap(HOME), "application/xml"),
                                                   missing: (404, _big(False))}),
                              sleep=lambda s: None, detail=True)
    page = next(p for p in crawl["pages"] if p["url"] == missing)
    assert page["links_lost"] == 0 and crawl["links_dropped"] == 0  # у страницы ошибки ссылок не ждем


def test_links_over_the_limit_are_counted():
    links = ["/c%d" % i for i in range(audit_crawl.MAX_LINKS_PER_PAGE + 40)]
    r, _ = _reader({"https://shop.ru/map": (200, html(title="Карта", links=links + links[-3:]))})
    r.open()
    assert r.read("https://shop.ru/map")["lost"] == 40  # каждая один раз: страница-карта «почти полной» не станет


def test_one_page_over_the_limit_does_not_stop_new_topics(web, db, gw, monkeypatch, tools):
    """Случай Echo AI: сайт прочитан, но одна страница больше предела чтения."""
    urls = ["https://shop.ru/p%d" % i for i in range(1, 8)]
    page = html(title="Калькулятор", h1="Калькулятор", links=["/"]).replace("</body>", BIG + "</body>")
    site = Site({ROBOTS: (200, "", "text/plain"),
                 HOME: (200, html(title="Магазин печей", h1="Печи", links=["/p1", "/calc"])),
                 MAP: (200, sitemap(HOME, *urls), "application/xml"), "https://shop.ru/calc": (200, page),
                 **{u: (200, html(title="Заметка %d" % i, h1="Заметка %d" % i)) for i, u in enumerate(urls)}})
    tools(site, entries=8)
    cid = setup(web, db, gw)
    run_plan(web, db)
    import_topics(sign_boss(gw, monkeypatch), db, cid, *TOPICS)
    body = build(web)
    pages, card = body["strategy"]["result"]["pages"], cards(body)["ремонт газового котла"]
    assert pages["status"] == "ok" and pages["index"]["complete"] is False and pages["index"]["near"] is True
    assert card["decision"] == "new" and card["page_check"] == "ok"
    assert "почти полный" in card["decision_reason"] and "видны не все" in card["decision_reason"]


def test_crawl_counts_lost_links_and_rows_keep_them():
    crawl = {"status": "ok", "sitemap_state": "complete", "sitemap_urls": ["https://shop.ru/"], "pages": [
        {"url": "https://shop.ru/", "status": 200, "title": "Главная", "links": ["https://shop.ru/a", "https://shop.ru/a?x=1"],
         "links_lost": 3},
        {"url": "https://shop.ru/a", "status": 200, "title": "А", "links": []}]}  # обход до правки: поля нет
    rows = site_index.crawl_rows(crawl)
    assert rows["https://shop.ru/"]["links"] == ["https://shop.ru/a"] and rows["https://shop.ru/"]["lost"] == 3
    assert rows["https://shop.ru/a"]["lost"] == 1
    deep = "/" + "/".join("d%d" % i for i in range(9))
    r, _ = _reader({"https://shop.ru/x": (200, html(title="Икс", links=["/y", "/y?sort=1", deep, "https://other.ru/z"]))})
    r.open()
    got = r.read("https://shop.ru/x")
    assert got["links"] == ["https://shop.ru/y"] and got["lost"] == 1  # глубже предела пути: не проверить


def test_reader_stops_on_series_of_401():
    r, _ = _reader({"https://shop.ru/%d" % i: (401, "auth") for i in range(5)})
    assert r.open()
    for i in range(5):
        assert r.read("https://shop.ru/%d" % i)["kind"] == "unreadable"
    assert r.stop == "errors"


def _reader(pages, robots="User-agent: *\nDisallow: /closed\n"):
    site = Site({ROBOTS: (200, robots, "text/plain"), **pages})
    r = site_index.Reader(site, "https", "shop.ru", sleep=lambda s: None)
    return r, site


def test_reader_kinds():
    r, site = _reader({"https://shop.ru/a": (200, html(title="Диваны", h1="Диваны в наличии", noindex=True)),
                       "https://shop.ru/gone": (410, "gone"),
                       "https://shop.ru/price": (200, "%PDF", "application/pdf"),
                       "https://shop.ru/out": ProbeError("foreign_host", "чужой сайт"),
                       "https://shop.ru/auth": (401, "auth"),
                       "https://shop.ru/moved": ("redirect", "https://shop.ru/closed/x"),
                       "https://shop.ru/closed/x": (200, html(title="Закрытая"))})
    assert r.open()
    a = r.read("https://shop.ru/a")
    assert a["kind"] == "page" and a["noindex"] is True and a["title"] == "Диваны" and a["h1"] == "Диваны в наличии"
    assert r.read("https://shop.ru/gone")["kind"] == "gone"
    assert r.read("https://shop.ru/price")["kind"] == "file"
    assert r.read("https://shop.ru/out")["kind"] == "offsite"
    assert r.read("https://shop.ru/auth")["kind"] == "unreadable"
    assert r.read("https://shop.ru/moved")["kind"] == "robots"
    assert r.read("https://shop.ru/closed/y")["kind"] == "robots" and "https://shop.ru/closed/y" not in site.calls
    assert r.stop is None


def test_reader_stops_on_errors_and_limits():
    r, _ = _reader({"https://shop.ru/%d" % i: (500, "err") for i in range(5)})
    assert r.open()
    for i in range(5):
        assert r.read("https://shop.ru/%d" % i)["kind"] == "unreadable"
    assert r.stop == "errors"
    r, _ = _reader({"https://shop.ru/x": (429, "slow")})
    r.open()
    r.read("https://shop.ru/x")
    assert r.stop == "limited"


def test_reader_respects_unavailable_robots_and_long_delay():
    r, _ = _reader({}, robots=None)
    r.fetch = Site({ROBOTS: (503, "down")})
    assert r.open() is False and r.stop == "robots"
    r, _ = _reader({}, robots="User-agent: *\nCrawl-delay: 30\n")
    assert r.open() is False and r.stop == "delay"


def test_reader_pauses_before_every_request():
    pauses = []
    site = Site({ROBOTS: (200, "User-agent: *\nCrawl-delay: 2\n", "text/plain"), "https://shop.ru/a": (200, html())})
    r = site_index.Reader(site, "https", "shop.ru", sleep=pauses.append)
    r.open()
    r.read("https://shop.ru/a")
    r.read("https://shop.ru/a")
    assert pauses == [2.0, 2.0]


# ---------------------------------------------------------------- A9-18: Google в состоянии стратегии

def test_google_state_comes_from_site_health():
    health = {"sources": [
        {"key": "google_search", "title": "Показы и клики в Google", "origin": "Google Search Console", "status": "ok",
         "reason": None, "observed_at": "2026-12-15T05:00:00Z", "period": {"from": "2026-11-15", "to": "2026-12-14"},
         "items": [{"label": "Показы", "value": 1200, "unit": "шт.", "text": None}]},
        {"key": "google_traffic", "title": "Визиты по данным Google Analytics 4", "origin": "Google Analytics 4",
         "status": "no_data", "reason": "google_scope_not_granted", "items": []}]}
    res = st.build(brief={}, site_url="https://shop.ru", health=health, plan_row=None, topic_set=None, articles=[],
                   vetoes={}, month_articles=None, brief_sha=None, google={"gsc": True, "ga4": True})
    by = {s["key"]: s for s in res["state"]}
    assert by["gsc"]["status"] == "ok" and by["gsc"]["items"][0]["value"] == 1200 and by["gsc"]["observed_at"]
    assert by["ga4"]["reason"] == "google_scope_not_granted"
    assert all(s["reason"] != "collector_not_ready" for s in res["state"])
    res = st.build(brief={}, site_url="https://shop.ru", health=None, plan_row=None, topic_set=None, articles=[],
                   vetoes={}, month_articles=None, brief_sha=None, google={"gsc": True, "ga4": False})
    by = {s["key"]: s for s in res["state"]}
    assert by["gsc"]["reason"] == "health_unavailable" and by["ga4"]["status"] == "not_connected"
