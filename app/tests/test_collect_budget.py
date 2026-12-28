"""Предел времени на клиента у сборщиков чисел (Issue #523, решение 124): Вебмастер и общий Budget.

Время подменено: часы теста (Clock) двигают подмены сайта и Яндекса, настоящих пауз и вызовов нет. Метрика и Google
проверяются в test_metrika_collect.py и test_google_metrics.py, запуск и оповещения в test_yandex_numbers_daily.py."""
import re
from collections import Counter
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from helpers import sign_in
from notify_support import make_published
from sqlalchemy import select
from test_webmaster_collect import (
    HOST,
    SITE,
    SM_URL,
    VERIFY,
    FakeSite,
    FakeWm,
    collect,
    journal,
    metric,
    resp,
    setup_client,
    state,
    urlset,
)

from echo_api import collect_budget as cb
from echo_api import connections as conn_svc
from echo_api import webmaster_collect as wc
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import Client, Connection, Site, now
from echo_api.yandex_api import YandexApi


class Clock:
    """Монотонные часы теста: идут только когда подмена «работает»."""

    def __init__(self, start=1000.0):
        self.t = start

    def __call__(self):
        return self.t

    def tick(self, seconds):
        self.t += seconds


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    # Budget сборщика Вебмастера создается в run(): ему подставляются часы теста, остальное как в коде
    monkeypatch.setattr(wc, "Budget", lambda limit, hard_stop=None: cb.Budget(limit, hard_stop, clock=c))
    return c


class SlowSite(FakeSite):
    """Сайт клиента, каждое чтение которого «занимает» seconds: сайт отвечает, но медленно."""

    def __init__(self, clock, seconds, pages=None):
        super().__init__(pages)
        self.clock, self.seconds = clock, seconds

    def __call__(self, url, limit):
        self.clock.tick(self.seconds)
        return super().__call__(url, limit)


def big_index_pages(children=10, candidates=3):
    """robots.txt с тремя картами-индексами по десять вложенных (худший случай из приемки PR 510, условие У1)."""
    robots = "".join("Sitemap: %s/s%d.xml\n" % (SITE, n) for n in range(candidates)).encode()
    pages = {SITE + "/robots.txt": resp(SITE + "/robots.txt", body=robots, headers=[("content-type", "text/plain")])}
    for n in range(candidates):
        kids = ["%s/s%d-%d.xml" % (SITE, n, k) for k in range(children)]
        index = ("<sitemapindex>%s</sitemapindex>" % "".join("<sitemap><loc>%s</loc></sitemap>" % k for k in kids))
        pages["%s/s%d.xml" % (SITE, n)] = resp("%s/s%d.xml" % (SITE, n), body=index.encode())
        for k, address in enumerate(kids):
            pages[address] = resp(address, body=urlset("/p%d-%d" % (n, k)))
    return pages


# ---- Budget -------------------------------------------------------------------------------------------------


def test_budget_expires_by_limit_and_check_raises():
    c = Clock()
    b = cb.Budget(10, clock=c)
    b.check()
    assert not b.expired() and b.left() == 10
    c.tick(9.9)
    b.check()
    c.tick(0.1)  # ровно предел: время вышло
    assert b.expired()
    with pytest.raises(cb.ClientTimeout) as e:
        b.check()
    assert e.value.code == "timeout"


def test_hard_stop_caps_the_client_limit_and_a_child_cannot_outlive_its_parent():
    c = Clock()
    assert cb.Budget(240, hard_stop=c() + 30, clock=c).left() == 30  # клиент не переживает службу
    assert cb.Budget(240, hard_stop=c() - 1, clock=c).expired()  # срок службы уже прошел
    parent = cb.Budget(50, clock=c)
    assert parent.child(120).left() == 50 and parent.child(20).left() == 20
    c.tick(60)
    assert parent.child(120).expired()  # родитель вышел: ребенок, созданный позже, тоже
    assert cb.Budget(0, clock=c).expired()


def test_client_timeout_is_not_swallowed_by_collectors_generic_handlers():
    """Исключение вынесено из Exception не будет: в сборщиках его ловят явно; проверка, что коды совпадают."""
    from echo_api import site_health as sh

    assert cb.ClientTimeout.code in sh.ERROR_CODES
    assert cb.CLIENT_LIMIT > cb.SITEMAP_LIMIT > 0


# ---- Вебмастер: чтение карты ----------------------------------------------------------------------------------


def test_slow_sitemap_index_does_not_run_past_the_client_limit(web, db, gw, clock):
    """Условие У1 приемки PR 510: клиент с картой из 33+ чтений по 25 с не выводит прогон за предел."""
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    api, site = FakeWm(), SlowSite(clock, 25, big_index_pages())
    counts = collect(gw, api, fetch=site)
    # чтение карты: предел SITEMAP_LIMIT 120 с, чтение по 25 с: robots, индекс и три вложенные карты, шестое не начато
    assert len(site.calls) == 5 and clock.t - 1000.0 == 125.0
    assert state(db, cid).read_status == "timeout" and state(db, cid).sitemap_hash is None
    assert counts["sitemap_read_timeout"] == 1 and counts["client_timeout"] == 1 and counts["clients"] == 1
    assert "submit" not in api.names()  # карты нет: ничего не отправлено и в журнал клиента не записано
    assert journal(db, cid, "webmaster.sitemap_submit") == []
    assert wc.failed(counts)  # прогон помечен сбоем: token_health пошлет оповещение
    # три источника, прочитанные до карты, записаны
    assert all(metric(db, cid, s).status == "ok" for s in wc.SOURCES)


def test_sitemap_timeout_is_visible_in_site_health_and_keeps_previous_good_read(web, db, gw, clock):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    good = FakeSite()
    collect(gw, FakeWm(), fetch=good)
    before = state(db, cid)
    keep = (before.sitemap_url, before.sitemap_hash, before.sitemap_urls, before.read_at)
    assert before.read_status == "ok"
    collect(gw, FakeWm(), fetch=SlowSite(clock, 25, big_index_pages()), force=True)
    after = state(db, cid)
    assert after.read_status == "timeout"
    assert (after.sitemap_url, after.sitemap_hash, after.sitemap_urls, after.read_at) == keep  # дата данных, не попытки
    src = {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}["sitemap"]
    assert (src["status"], src["reason"]) == ("error", "timeout")
    assert not any(i["value"] == 0 for i in src["items"])
    # следующий запуск на живом сайте снова читает карту (повтор работает)
    collect(gw, FakeWm(), fetch=good, force=True)
    assert state(db, cid).read_status == "ok"


def test_sitemap_limit_is_inside_client_limit_not_instead_of_it(web, db, gw, clock):
    """Чтение карты не получает собственных двух минут сверх остатка клиента."""
    cid, _ = setup_client(web, db, gw, scope=VERIFY)

    class Api(FakeWm):
        def webmaster_diagnostics(self, token, host_id):
            clock.tick(cb.CLIENT_LIMIT - 30)  # до карты осталось полминуты клиента
            return super().webmaster_diagnostics(token, host_id)

    site = SlowSite(clock, 25, big_index_pages())
    counts = collect(gw, Api(), fetch=site)
    assert len(site.calls) == 2 and counts["sitemap_read_timeout"] == 1  # robots и индекс, дальше время вышло


# ---- Вебмастер: клиент целиком ----------------------------------------------------------------------------------


def test_client_time_runs_out_between_sources_and_remaining_sources_are_not_started(web, db, gw, clock):
    cid, _ = setup_client(web, db, gw)

    class Api(FakeWm):
        def webmaster_summary(self, token, host_id):
            clock.tick(cb.CLIENT_LIMIT + 1)  # сводка отвечала дольше всего предела клиента
            return super().webmaster_summary(token, host_id)

    api, site = Api(), FakeSite()
    counts = collect(gw, api, fetch=site)
    assert metric(db, cid, "indexing").status == "ok"  # начатый источник дозавершен и записан
    assert metric(db, cid, "search") is None and metric(db, cid, "diagnostics") is None
    assert "history" not in api.names() and "diagnostics" not in api.names() and site.calls == []
    assert counts["client_timeout"] == 1 and counts["clients"] == 1 and wc.failed(counts)
    assert state(db, cid) is None or state(db, cid).read_status is None  # карту не читали


def test_in_search_paging_stops_at_the_limit_and_old_numbers_stay(web, db, gw, clock):
    """До 30 страниц выборки по 20 с: после предела новой страницы нет, у источника сбой timeout, числа прежние."""
    cid, _ = setup_client(web, db, gw)
    make_published(db, db.get(Client, cid), "Статья", now() - timedelta(days=30), SITE + "/a")
    api = FakeWm()
    api.listing = {"urls": [SITE + "/a"], "total": 1, "complete": True}
    collect(gw, api)
    good = metric(db, cid, "indexing")
    assert good.status == "ok"
    keep = (dict(good.data), good.fetched_at)

    pages = []

    class Slow(FakeWm):
        def webmaster_in_search_urls(self, token, host_id, check=None):
            for _ in range(30):  # как настоящий клиент: проверка времени перед каждой страницей
                check()
                pages.append(1)
                clock.tick(20)
            return {"urls": [], "total": 3000, "complete": False}

    counts = collect(gw, Slow(), force=True)
    assert len(pages) == cb.CLIENT_LIMIT // 20  # 12 страниц вместо 30
    row = metric(db, cid, "indexing")
    assert (row.status, row.error) == ("error", "timeout")
    assert (dict(row.data), row.fetched_at) == keep  # прежние числа и их дата не тронуты
    assert counts["indexing_timeout"] == 1 and counts["client_timeout"] == 1
    assert metric(db, cid, "search").status == "ok"  # прежняя строка осталась, новый запуск ее не начинал
    assert state(db, cid) is not None


def test_real_in_search_paging_calls_check_before_every_page(monkeypatch):
    """Настоящий YandexApi: страницы идут, пока check не бросит; без check поведение прежнее (30 страниц)."""
    api = YandexApi()
    served = []

    def fake_get(token, host_id, tail, query=None):
        served.append(query["offset"])
        return {"count": 10_000, "samples": [{"url": "https://example.ru/%d-%d" % (query["offset"], i)}
                                             for i in range(100)]}

    monkeypatch.setattr(api, "_wm_get", fake_get)
    c = Clock()
    budget = cb.Budget(55, clock=c)

    def tick_check():
        budget.check()
        c.tick(20)

    with pytest.raises(cb.ClientTimeout):
        api.webmaster_in_search_urls("T", HOST, check=tick_check)
    assert len(served) == 3  # 0, 20, 40 с проходят, на 60-й секунде время вышло
    served.clear()
    api.webmaster_in_search_urls("T", HOST)  # без check: прежнее поведение, предел страниц
    assert len(served) == 30


def test_next_client_is_collected_after_a_slow_one_and_the_run_does_not_stall(web, db, gw, clock):
    cid_a, _ = setup_client(web, db, gw, token="TOKEN-AAAA")
    gw.info = y.YandexUser("2002", "petr", "Петр")
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    cid_b = other.get("/api/me").json()["client"]["id"]
    conn_b = db.scalar(select(Connection).where(Connection.client_id == cid_b))
    db.add(Site(client_id=cid_b, url="https://shop.ru", engine="wordpress", webmaster_host_id="https:shop.ru:443",
                wm_state="VERIFIED", wm_checked_at=now()))
    db.commit()
    tokens_b = y.Tokens("TOKEN-BBBB", "R", 9999999999, None)
    conn_svc.save_tokens(db, cid_b, conn_b.created_by, conn_b.provider_uid, tokens_b)

    class Api(FakeWm):
        def webmaster_summary(self, token, host_id):
            if token == "TOKEN-AAAA":
                clock.tick(cb.CLIENT_LIMIT + 1)  # первый клиент съел весь свой предел
            return super().webmaster_summary(token, host_id)

    site = FakeSite({SITE + "/sitemap.xml": resp(SITE + "/sitemap.xml", body=urlset("/")),
                     "https://shop.ru/sitemap.xml": resp("https://shop.ru/sitemap.xml",
                                                         body=urlset("/", host="https://shop.ru"))})
    counts = collect(gw, Api(), fetch=site)
    assert counts["clients"] == 2 and counts["client_timeout"] == 1
    assert metric(db, cid_a, "search") is None  # у первого остальное в следующий раз
    assert {metric(db, cid_b, s).status for s in wc.SOURCES} == {"ok"}  # второй собран целиком


def test_hard_stop_ends_a_client_started_before_the_service_deadline(web, db, gw, clock):
    cid, _ = setup_client(web, db, gw)

    class Api(FakeWm):
        def webmaster_summary(self, token, host_id):
            clock.tick(31)
            return super().webmaster_summary(token, host_id)

    # общий срок службы через 30 с: далеко до CLIENT_LIMIT, но источник после него не начинается
    counts = collect(gw, Api(), hard_stop=clock.t + 30)
    assert metric(db, cid, "search") is None and counts["client_timeout"] == 1


def test_hard_stop_already_passed_means_no_calls_and_no_rows(web, db, gw, clock):
    cid, _ = setup_client(web, db, gw)
    api, site = FakeWm(), FakeSite()
    counts = collect(gw, api, fetch=site, hard_stop=clock.t - 1)
    assert api.calls == [] and site.calls == [] and metric(db, cid, "indexing") is None
    assert counts["client_timeout"] == 1 and wc.failed(counts)


def test_rights_read_is_not_started_after_the_deadline(web, db, gw, clock):
    """Чтение прав у Яндекса (решение 132) тоже вызов: после срока клиента и службы оно не идет."""
    cid, _ = setup_client(web, db, gw, wm_state=None)
    api = FakeWm()
    counts = collect(gw, api, hard_stop=clock.t - 1)
    assert api.calls == [] and counts["client_timeout"] == 1 and wc.failed(counts)
    db.expire_all()
    assert db.scalar(select(Site.wm_state).where(Site.client_id == cid)) is None


def test_slow_client_does_not_read_rights_twice_or_spend_other_clients_time(web, db, gw, clock):
    cid, _ = setup_client(web, db, gw, wm_state=None)

    class Api(FakeWm):
        def webmaster_host_verified(self, token, host_id):
            clock.tick(cb.CLIENT_LIMIT + 1)  # чтение прав заняло весь предел клиента
            return super().webmaster_host_verified(token, host_id)

    api = Api()
    counts = collect(gw, api)
    assert api.names() == ["host_verified"] and counts["client_timeout"] == 1  # права прочитаны, числа в следующий раз


def test_without_timeouts_nothing_changes(web, db, gw, clock, monkeypatch):
    monkeypatch.setattr(wc, "sitemap_write_consent", lambda client_id: True)
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    api, site = FakeWm(), SlowSite(clock, 1)
    counts = collect(gw, api, fetch=site, hard_stop=clock.t + 3600)
    assert counts["client_timeout"] == 0 and not wc.failed(counts) and "submit" in api.names()
    assert state(db, cid).read_status == "ok"


# ---- Вебмастер: повторная отправка карты не позже, чем придет следующий суточный запуск ---------------------------


def test_submit_interval_survives_the_timer_jitter(web, db, gw, monkeypatch):
    """Ж1 приемки PR 510: запуск с разбросом на 15 минут раньше прошлого не откладывает отправку на следующие сутки."""
    from echo_api import webmaster_sitemap as sm

    monkeypatch.setattr(wc, "sitemap_write_consent", lambda client_id: True)
    assert timedelta(hours=20) <= sm.SUBMIT_INTERVAL <= timedelta(hours=23, minutes=45)
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    api, site = FakeWm(), FakeSite()
    t0 = now() - timedelta(days=3)
    collect(gw, api, fetch=site, clock=lambda: t0)
    site.pages[SM_URL] = resp(SM_URL, body=urlset("/", "/a", "/b", "/c"))  # карта изменилась
    soon = collect(gw, api, fetch=site, clock=lambda: t0 + sm.SUBMIT_INTERVAL - timedelta(minutes=1), force=True)
    assert soon["sitemap_daily_limit"] == 1 and api.names().count("submit") == 1
    next_day = collect(gw, api, fetch=site, clock=lambda: t0 + timedelta(hours=24) - timedelta(minutes=15), force=True)
    assert next_day["sitemap_submit_ok"] == 1 and api.names().count("submit") == 2


def test_counter_keys_do_not_mix_with_other_collectors():
    assert wc.failed(Counter(client_timeout=1)) and not wc.failed(Counter(clients=3, stopped_rate_limited=1))


def test_budget_constants_fit_the_service_timeout():
    """Худший конец службы: HARD_STOP плюс один вызов (до 25 с) плюс оповещения укладывается в TimeoutStartSec."""
    from echo_api import token_health

    unit = (Path(__file__).parents[2] / "ops/systemd/echo-token-health.service").read_text()
    hours, minutes = re.search(r"^TimeoutStartSec=(\d+)h (\d+)min$", unit, re.M).groups()
    timeout = int(hours) * 3600 + int(minutes) * 60
    assert token_health.METRICS_DEADLINE < token_health.HARD_STOP
    assert token_health.HARD_STOP + 25 + 12 * 70 <= timeout  # последний вызов и по оповещению до 70 с на сборщик
    assert timeout < 20 * 3600  # следующий суточный запуск начинается свободным


def test_histories_are_skipped_when_client_time_is_out_and_source_is_finished(web, db, gw, clock):
    """Issue #607: после предела клиента историй свежести не просим, источник indexing дозавершается без них."""
    cid, _ = setup_client(web, db, gw)

    class Api(FakeWm):
        def webmaster_summary(self, token, host_id):
            clock.tick(cb.CLIENT_LIMIT + 1)
            return super().webmaster_summary(token, host_id)

    api = Api()
    counts = collect(gw, api, fetch=FakeSite())
    assert metric(db, cid, "indexing").status == "ok" and metric(db, cid, "indexing").period_to is None
    assert counts["history_skipped_timeout"] == 1
    assert "history_in_search" not in api.names() and "history_indexing" not in api.names()
