"""Проверка страниц сайта в поиске (решение 1344): разбор ответа Google, проход сборщика, запрет новых статей в
публикаторе, очередь слабых страниц, кабинет и стирание. Google, Яндекс и сайт клиента подменены."""
from collections import Counter
from datetime import timedelta

import pytest
from helpers import ORIGIN
from sqlalchemy import func, select, update
from test_google_metrics import FakeGoogle, genv, ggw  # noqa: F401  (фикстуры)
from test_google_metrics import world as gworld
from test_publisher import FakeChannel, FakeClock, Platform, Source, new_article, pub, publisher
from test_repo_auto_merge import opened
from test_webmaster_collect import FakeSite, FakeWm, resp, urlset
from test_webmaster_collect import collect as wm_collect

from echo_api import connections as conns
from echo_api import google_api as ga
from echo_api import page_watch as pw
from echo_api import page_watch_gate as gate
from echo_api import webmaster_sitemap as sm
from echo_api.collect_budget import Budget
from echo_api.database import session_factory
from echo_api.google_api import ApiError
from echo_api.models import (
    AuditLog,
    Connection,
    Membership,
    PageTask,
    PageWatch,
    PageWatchDay,
    PageWatchPage,
    Site,
    SiteIndexPage,
    SitePageWindow,
    WmSnapshot,
    now,
)

H = {"Origin": ORIGIN}
SITE = "https://example.ru"
GOOD = {"verdict": "PASS", "coverage": "Submitted and indexed"}
UNKNOWN = {"verdict": "NEUTRAL", "coverage": "URL is unknown to Google"}
NOT_TAKEN = {"verdict": "NEUTRAL", "coverage": "Crawled - currently not indexed"}


class Api:
    """gsc_inspect по словарю «путь -> ответ или ошибка», gsc_all_pages по очереди окон (нынешнее, прежнее)."""

    def __init__(self, answers=None, default=GOOD):
        self.answers, self.default = answers or {}, default
        self.asked, self.tokens, self.windows = [], [], []
        self.cur, self.old, self.full = [], [], True
        self.numbers_error = None

    def gsc_inspect(self, token, site_url, url):
        self.asked.append(url)
        self.tokens.append(token)
        got = self.answers.get(url[len(SITE):], self.default)
        if callable(got):
            got = got(token)
        if isinstance(got, Exception):
            raise got
        return {"google_canonical": None, "last_crawl": None, **got}

    def gsc_all_pages(self, token, site_url, start, end):
        self.windows.append((start, end))
        if self.numbers_error:
            raise self.numbers_error
        return (self.cur if len(self.windows) % 2 else self.old), self.full


def paths(n):
    return ["/"] + ["/p%02d/" % i for i in range(1, n)]


def site_of(*items):
    site = FakeSite()
    site.pages[SITE + "/sitemap.xml"] = resp(SITE + "/sitemap.xml", 200, urlset(*items))
    return site


@pytest.fixture
def cid(genv, web, db, ggw):  # noqa: F811
    cid = gworld(web, db, ggw)
    db.add(PageWatch(client_id=cid, enabled=True, hold_new=True))
    db.commit()
    return cid


def go(cid, ggw, api, site, **kw):  # noqa: F811
    return pw.collect_one(session_factory(), cid, ggw, api, site, **kw)


def row(db, cid):
    db.expire_all()
    return db.get(PageWatch, cid)


def page(db, cid, path):
    db.expire_all()
    return db.get(PageWatchPage, (cid, SITE + path))


# ---------- ответ Google ----------

@pytest.mark.parametrize("coverage, verdict, canonical, bucket", [
    ("Submitted and indexed", "PASS", SITE + "/a/", "indexed"),
    ("Indexed, not submitted in sitemap", "PASS", None, "indexed"),
    ("Indexed, though blocked by robots.txt", "NEUTRAL", None, "indexed"),
    ("Submitted and indexed", "PASS", "https://www.example.ru/a", "indexed"),  # тот же адрес с www и без черты
    ("Submitted and indexed", "PASS", SITE + "/b/", "canonical"),
    ("URL is unknown to Google", "NEUTRAL", None, "not_crawled"),
    ("Discovered - currently not indexed", "NEUTRAL", None, "not_crawled"),
    ("Crawled - currently not indexed", "NEUTRAL", None, "crawled_not_indexed"),
    ("Excluded by \u2018noindex\u2019 tag", "NEUTRAL", None, "noindex"),
    ("Page with redirect", "NEUTRAL", None, "redirect"),
    ("Not found (404)", "FAIL", None, "not_found"),
    ("Soft 404", "FAIL", None, "not_found"),
    ("Duplicate, Google chose different canonical than user", "NEUTRAL", SITE + "/b/", "canonical"),
    ("Alternate page with proper canonical tag", "NEUTRAL", None, "canonical"),
    ("Blocked by robots.txt", "FAIL", None, "blocked"),
    ("Server error (5xx)", "FAIL", None, "blocked"),
    ("Something new from Google", "NEUTRAL", None, "other"),
])
def test_bucket_of_google_answer(coverage, verdict, canonical, bucket):
    status = {"coverage": coverage, "verdict": verdict, "google_canonical": canonical}
    assert pw.bucket_of(status, SITE + "/a/") == bucket
    assert bucket in pw.BUCKETS


def test_inspect_request_and_answer_shape():
    calls = []
    answer = {"inspectionResult": {"indexStatusResult": {
        "verdict": "PASS", "coverageState": "Submitted and indexed", "lastCrawlTime": "2026-12-20T00:00:00Z",
        "googleCanonical": SITE + "/a/", "sitemap": ["x"]}, "mobileUsabilityResult": {}}}
    api = ga.GoogleApi(request=lambda *a: calls.append(a) or answer)
    got = api.gsc_inspect("T", "sc-domain:example.ru", SITE + "/a/")
    assert got["coverage"] == "Submitted and indexed" and got["user_canonical"] is None and "sitemap" not in got
    method, url, headers, body = calls[0]
    assert (method, url) == ("POST", ga.GSC_INSPECT) and headers == {"Authorization": "Bearer T"}
    assert body == {"inspectionUrl": SITE + "/a/", "siteUrl": "sc-domain:example.ru", "languageCode": "en-US"}
    for bad in ({}, {"inspectionResult": []}, {"inspectionResult": {"indexStatusResult": {"verdict": "PASS"}}}):
        with pytest.raises(ApiError):
            ga.GoogleApi(request=lambda *a, bad=bad: bad).gsc_inspect("T", "sc-domain:example.ru", SITE + "/a/")
    with pytest.raises(ApiError):
        api.gsc_inspect("T", "sc-domain:example.ru", "javascript:1")


def test_all_pages_reads_until_short_answer_and_says_when_cut(monkeypatch):
    monkeypatch.setattr(ga, "PAGES_MAX_ROWS", 2)
    rows = [{"keys": [SITE + "/%d" % i], "impressions": 10, "clicks": 1, "ctr": 0.1, "position": 3.0}
            for i in range(20)]

    def answer(have):
        return lambda m, u, h, b: {"rows": rows[:have][b["startRow"]:b["startRow"] + b["rowLimit"]]}

    got, full = ga.GoogleApi(request=answer(3)).gsc_all_pages("T", "sc-domain:example.ru", "2026-01-01", "2026-01-28")
    assert full is True and [r[0] for r in got] == [SITE + "/0", SITE + "/1", SITE + "/2"]
    assert got[0][1:] == (10, 1, 3.0)
    got, full = ga.GoogleApi(request=answer(20)).gsc_all_pages("T", "sc-domain:example.ru", "2026-01-01", "2026-01-28")
    assert full is False and len(got) == 2 * ga.ALL_PAGES_CALLS


# ---------- проход ----------

def test_pass_records_state_numbers_day_and_closes_gate(cid, db, ggw):  # noqa: F811
    items = paths(25)
    api = Api({p: UNKNOWN for p in items[10:]})  # 10 из 25 в индексе: 40%
    api.cur = [(SITE + "/p01/", 100, 1, 4.0), ("https://www.example.ru/p01", 100, 3, 8.0), (SITE + "/old/", 9, 9, 1.0)]
    api.old = [(SITE + "/p01/", 50, 5, 4.0)]
    counts = go(cid, ggw, api, site_of(*items))
    assert counts["ok"] == 1 and counts["inspected"] == 25 and len(set(api.asked)) == 25
    r = row(db, cid)
    assert (r.total, r.checked, r.indexed, r.run_status, r.run_error) == (25, 25, 10, "ok", None)
    assert (r.gate_state, r.gate_reason) == ("closed", "low") and gate.blocked(db, cid, now())
    p = page(db, cid, "/p01/")
    assert (p.impressions, p.clicks, p.position, p.prev_impressions, p.prev_clicks) == (200, 4, 6.0, 50, 5)
    assert page(db, cid, "/p02/").impressions == 0  # полный список Google без этой страницы: показов не было
    assert page(db, cid, "/old/") is None  # страницы вне карты не хранятся
    day = db.scalar(select(PageWatchDay))
    assert (day.total, day.checked, day.indexed, day.yandex_in_search) == (25, 25, 10, None)
    assert day.buckets == {"indexed": 10, "not_crawled": 15}
    (s1, e1), (s2, e2) = api.windows
    assert e2 < s1 and s2 < e2 < e1  # прежнее окно кончается перед нынешним


def test_gate_opens_at_sixty_percent_exactly(cid, db, ggw):  # noqa: F811
    items = paths(25)
    api = Api({p: UNKNOWN for p in items[15:]})  # 15 из 25 = ровно 60%
    go(cid, ggw, api, site_of(*items))
    assert row(db, cid).gate_state == "open" and not gate.blocked(db, cid, now())
    api.answers[items[14]] = UNKNOWN
    db.execute(update(PageWatchPage).values(inspected_at=now() - timedelta(days=1)))
    db.commit()
    go(cid, ggw, api, site_of(*items))
    assert row(db, cid).gate_state == "closed"


def test_small_site_and_unchecked_pages_keep_gate_closed(cid, db, ggw):  # noqa: F811
    go(cid, ggw, Api(), site_of(*paths(10)))
    assert (row(db, cid).gate_state, row(db, cid).gate_reason) == ("closed", "few_pages")
    api = Api({p: ApiError("unavailable", 500) for p in paths(40)[10:]})
    counts = go(cid, ggw, api, site_of(*paths(40)))
    r = row(db, cid)
    assert counts["stopped_unavailable"] == 1 and (r.run_status, r.run_error) == ("error", "unavailable")
    assert (r.gate_state, r.gate_reason) == ("closed", "unchecked")
    assert len(api.asked) <= pw.BREAKER + 2 * pw.BATCH  # серия сбоев останавливает проход


def test_old_state_does_not_count_as_indexed(cid, db, ggw):  # noqa: F811
    items = paths(25)
    go(cid, ggw, Api(), site_of(*items))
    assert row(db, cid).gate_state == "open"
    db.execute(update(PageWatchPage).values(inspected_at=now() - timedelta(days=8)))
    db.commit()
    go(cid, ggw, Api(default=ApiError("rate_limited", 429)), site_of(*items))
    r = row(db, cid)
    assert (r.indexed, r.checked, r.gate_reason, r.run_error) == (0, 0, "unchecked", "rate_limited")


def test_next_pass_asks_unchecked_first_and_skips_recent(cid, db, ggw, monkeypatch):  # noqa: F811
    monkeypatch.setattr(pw, "DAILY_LIMIT", 10)
    items = paths(25)
    first, second, third = Api(), Api(), Api()
    assert go(cid, ggw, first, site_of(*items))["stopped_daily_limit"] == 1
    assert row(db, cid).run_status == "partial"
    go(cid, ggw, second, site_of(*items))
    go(cid, ggw, third, site_of(*items))
    assert [len(a.asked) for a in (first, second, third)] == [10, 10, 5]
    assert len(set(first.asked + second.asked + third.asked)) == 25


def test_rate_limit_403_stops_and_keeps_what_was_read(cid, db, ggw):  # noqa: F811
    items = paths(30)
    api = Api({items[9]: ApiError("forbidden", 403, rate=True)})
    counts = go(cid, ggw, api, site_of(*items))
    r = row(db, cid)
    assert counts["stopped_rate_limited"] == 1 and (r.run_status, r.run_error) == ("partial", "rate_limited")
    assert len(api.asked) == 2 * pw.BATCH and r.checked == 2 * pw.BATCH - 1


def test_address_refused_by_google_is_other_not_failure(cid, db, ggw):  # noqa: F811
    items = paths(25)
    counts = go(cid, ggw, Api({p: ApiError("unavailable", 400) for p in items[5:]}), site_of(*items))
    assert counts["ok"] == 1 and page(db, cid, items[6]).bucket == "other"


def test_401_refreshes_once_then_gives_up(cid, db, ggw):  # noqa: F811
    items = paths(25)
    old = ApiError("token_rejected", 401)
    api = Api(default=lambda token: GOOD if token == "ya29.NEW" else old)
    assert go(cid, ggw, api, site_of(*items))["ok"] == 1
    assert ggw.refreshed == 1 and row(db, cid).indexed == 25
    db.execute(update(PageWatchPage).values(inspected_at=now() - timedelta(days=1)))
    db.commit()
    assert go(cid, ggw, Api(default=old), site_of(*items))["stopped_token_rejected"] == 1
    assert ggw.refreshed == 2


def test_failed_numbers_do_not_cancel_inspection(cid, db, ggw):  # noqa: F811
    api = Api()
    api.numbers_error = ApiError("unavailable", 500)
    go(cid, ggw, api, site_of(*paths(25)))
    r = row(db, cid)
    assert (r.checked, r.run_status, r.run_error) == (25, "partial", "unavailable")
    assert page(db, cid, "/p01/").impressions is None  # не знаем, а не ноль


def test_no_rows_or_cut_list_is_unknown_not_zero(cid, db, ggw):  # noqa: F811
    api = Api()
    go(cid, ggw, api, site_of(*paths(25)))
    assert page(db, cid, "/p01/").impressions is None
    api = Api()
    api.cur, api.full = [(SITE + "/p02/", 10, 1, 2.0)], False
    go(cid, ggw, api, site_of(*paths(25)))
    assert page(db, cid, "/p01/").impressions is None and page(db, cid, "/p02/").impressions == 10


def test_sitemap_failure_keeps_list_and_is_visible(cid, db, ggw):  # noqa: F811
    items = paths(25)
    go(cid, ggw, Api(), site_of(*items))
    db.execute(update(PageWatchPage).values(inspected_at=now() - timedelta(days=1)))
    db.commit()
    counts = go(cid, ggw, Api(), FakeSite({}))
    r = row(db, cid)
    assert counts["stopped_sitemap_not_found"] == 1 and (r.total, r.checked) == (25, 25)
    assert (r.run_status, r.run_error, r.gate_state) == ("partial", "sitemap_not_found", "open")


def test_never_read_sitemap_leaves_gate_without_result(cid, db, ggw):  # noqa: F811
    go(cid, ggw, Api(), FakeSite({}))
    r = row(db, cid)
    assert r.gate_state is None and r.run_status == "error" and gate.blocked(db, cid, now())


def test_removed_address_goes_away_and_foreign_is_ignored(cid, db, ggw):  # noqa: F811
    site = site_of(*paths(25))
    go(cid, ggw, Api(), site)
    body = urlset(*paths(24)).replace(b"</urlset>", b"<url><loc>https://other.ru/x</loc></url></urlset>")
    go(cid, ggw, Api(), site_with(body))
    assert row(db, cid).total == 24 and page(db, cid, "/p24/") is None
    assert db.scalar(select(func.count()).select_from(PageWatchPage)) == 24


def site_with(body):
    site = FakeSite()
    site.pages[SITE + "/sitemap.xml"] = resp(SITE + "/sitemap.xml", 200, body)
    return site


def test_time_is_up_before_google(cid, db, ggw):  # noqa: F811
    api = Api()
    assert go(cid, ggw, api, site_of(*paths(25)), budget=Budget(0))["stopped_timeout"] == 1
    assert api.asked == []


def test_disconnect_during_pass_writes_nothing(cid, db, ggw):  # noqa: F811
    done = []

    def off(token):
        if not done:
            done.append(1)
            with session_factory()() as other:
                conns.revoke(other, cid, provider=conns.GOOGLE)
        return GOOD

    counts = go(cid, ggw, Api({"/p01/": off}), site_of(*paths(25)))
    assert counts["skipped"] == 1 and counts["ok"] == 0
    r = row(db, cid)
    assert db.scalar(select(func.count()).select_from(PageWatchPage)) == 0
    assert db.scalar(select(func.count()).select_from(PageWatchDay)) == 0
    # согласие снято, запрет остался: отключение Google не открывает выпуск молча
    assert (r.enabled, r.hold_new, r.gate_state, r.total) == (False, True, None, None)
    assert gate.blocked(db, cid, now())


def test_other_search_console_site_starts_over(cid, db, ggw):  # noqa: F811
    go(cid, ggw, Api(), site_of(*paths(25)))
    db.execute(update(Site).values(gsc_site_url=SITE + "/"))
    db.commit()
    api = Api()
    go(cid, ggw, api, site_of(*paths(25)))
    assert len(api.asked) == 25 and row(db, cid).subject == SITE + "/"


def test_run_takes_only_enabled_projects(cid, db, ggw, monkeypatch):  # noqa: F811
    monkeypatch.setattr(pw, "collect_one", lambda *a, **k: Counter(ok=1))
    assert pw.run(session_factory(), ggw, Api())["ok"] == 1
    db.execute(update(PageWatch).values(enabled=False))
    db.commit()
    assert pw.run(session_factory(), ggw, Api()) == Counter()


# ---------- Яндекс ----------

def test_yandex_state_from_full_listing_even_without_our_articles(cid, db, gw, ggw):  # noqa: F811
    db.execute(update(Site).values(wm_state="VERIFIED", wm_checked_at=now()))
    db.commit()
    go(cid, ggw, Api(), site_of(*paths(25)))
    api = FakeWm()
    api.listing = {"urls": ["https://www.example.ru/p01"], "total": 1, "complete": True}
    wm_collect(gw, api)
    assert page(db, cid, "/p01/").yandex_in_search is True and page(db, cid, "/p02/").yandex_in_search is False
    api.listing = {"urls": [], "total": 9000, "complete": False}  # неполная выборка ничего не доказывает
    wm_collect(gw, api, force=True)
    assert page(db, cid, "/p01/").yandex_in_search is True


def test_yandex_listing_is_not_read_without_watch(cid, db, gw):
    db.execute(update(Site).values(wm_state="VERIFIED", wm_checked_at=now()))
    db.execute(update(PageWatch).values(enabled=False))
    db.commit()
    api = FakeWm()
    wm_collect(gw, api)
    assert "in_search" not in api.names()


# ---------- запрет новых статей в публикаторе ----------

def hold(db, cid, at, **kw):
    db.execute(update(PageWatch).where(PageWatch.client_id == cid).values(**{
        "hold_new": True, "gate_state": "closed", "gate_reason": "low", "gate_at": at, **kw}))
    db.commit()


@pytest.mark.parametrize("values, goes", [
    ({}, False),
    ({"gate_state": "open", "gate_reason": None}, True),
    ({"gate_state": None, "gate_at": None}, False),  # доля неизвестна
    ({"gate_state": "open", "stale": True}, False),  # итог старше трех дней
    ({"hold_new": False}, True),  # запрет снят владельцем
])
def test_publisher_respects_hold(db, values, goes):
    from test_publisher import make_client
    clock, plat = FakeClock(), Platform()
    cid = make_client(db)
    db.add(PageWatch(client_id=cid))
    db.commit()
    stale = values.pop("stale", False) if values else False
    hold(db, cid, clock() - (timedelta(days=4) if stale else timedelta(hours=1)), **values)
    aid = new_article(db, cid)
    p = publisher(Source(site=FakeChannel(plat)), clock)
    p.run_once()
    assert (pub(db, aid).status == "published") is goes and plat.calls == int(goes)
    # захват сам перепроверяет запрет, даже если клиент попал в выборку до его включения
    if not goes:
        from echo_api.publishing.publisher import RunReport
        report = RunReport()
        assert p.claim(cid, {"site": FakeChannel(plat)}, report) is None and report.counts["index_share_hold"] == 1


def test_hold_stops_auto_merge_but_not_live_check(db):
    cid, aid, gh, env = opened(db)
    db.add(PageWatch(client_id=cid, hold_new=True))
    db.commit()
    env.run(minutes=31)
    env.run(minutes=40)
    env.run(minutes=5)
    assert gh.merges == [] and pub(db, aid).status == "awaiting"
    hold(db, cid, env.clock(), gate_state="open", gate_reason=None)
    env.run(minutes=16)
    env.run(minutes=31)
    assert len(gh.merges) == 1


# ---------- очередь ----------

def item(path, bucket="indexed", title=None, shows=0, clicks=0, position=None, yandex=True, reason=None, visits=0):
    url = SITE + path
    return {"key": pw.url_key(url), "url": url, "title": title, "bucket": bucket, "impressions": shows,
            "clicks": clicks, "position": position, "yandex_in_search": yandex, "yandex_reason": reason,
            "visits": visits}


def kinds(*items):
    return {i["url"][len(SITE):]: (i["kind"], i["reason"]) for i in pw.classify(list(items))}


def test_queue_kinds():
    assert kinds(
        item("/", "noindex", shows=5000, position=2.0),  # главную очередь не предлагает никогда
        item("/ok/", shows=500, clicks=50, position=3.0),
        item("/noindex/", "noindex"), item("/dup/", "canonical"),
        item("/ctr/", shows=50, clicks=0, position=10.0),
        item("/ctr-ok/", shows=100, clicks=2, position=5.0),  # ровно 2%: не мало
        item("/ctr-few/", shows=49, position=5.0), item("/ctr-deep/", shows=500, position=10.1),
        item("/crawled/", "crawled_not_indexed"),
        item("/low/", yandex=False, reason="LOW_QUALITY"),
        item("/both/", "crawled_not_indexed", yandex=False, reason="LOW_QUALITY"),
        item("/back/", yandex=True, reason="LOW_QUALITY"),  # Яндекс убирал, но вернул
        item("/new/", "not_crawled"),
        item("/unknown/", None, shows=None, clicks=None),
    ) == {"/noindex/": ("fix", "noindex"), "/dup/": ("fix", "canonical"), "/ctr/": ("title", "low_ctr"),
          "/crawled/": ("rework", "google_not_taken"), "/low/": ("rework", "yandex_low_quality"),
          "/both/": ("rework", "both"), "/new/": ("links", "not_crawled")}


def test_merge_only_with_similar_strong_page_and_without_search_visits():
    strong = item("/a/", title="Как настроить обработку заявок в мессенджере | Имя")
    twin = "Настройка обработки заявок в мессенджере | Имя"
    others = [item("/o%d/" % i, title="Совсем другая тема номер%d | Имя" % i) for i in range(8)]
    got = pw.classify([strong, item("/b/", "crawled_not_indexed", title=twin), *others])
    assert [(g["kind"], g["url"], g["target_url"]) for g in got] == [("merge", SITE + "/b/", SITE + "/a/")]
    # на страницу уже приходят из поиска: сливать не предлагаем
    assert kinds(strong, item("/b/", "crawled_not_indexed", title=twin, visits=1), *others)["/b/"][0] == "rework"
    assert kinds(strong, item("/b/", "crawled_not_indexed", title=twin, clicks=1), *others)["/b/"][0] == "rework"
    # похожая страница сама слабая: сливать не с чем
    weak = [item(p, "crawled_not_indexed", title=twin) for p in ("/b/", "/c/")]
    assert {k for k, _ in kinds(*weak, *others).values()} == {"rework"}
    # общее только имя сайта
    assert kinds(item("/b/", "crawled_not_indexed", title="Цены и тарифы | Имя"), strong, *others)["/b/"][0] == "rework"


# ---------- кабинет ----------

def seed(db, cid):
    """Одна слабая страница с двойником и одна с низким CTR, визиты Метрики за 28 дней."""
    at = now()
    rows = {"/": {}, "/strong/": {"impressions": 90, "clicks": 9, "position": 4.0},
            "/twin/": {"bucket": "crawled_not_indexed", "impressions": 0, "clicks": 0},
            "/ctr/": {"impressions": 400, "clicks": 1, "position": 6.0}}
    for path, v in rows.items():
        db.add(PageWatchPage(client_id=cid, url=SITE + path, **{"bucket": "indexed", "inspected_at": at, **v}))
    site_id = db.scalar(select(Site.id))
    for path, h1 in (("/strong/", "Обработка заявок ночью"), ("/twin/", "Обработка заявок ночью и утром"),
                     ("/ctr/", "Цены"), ("/", "Главная")):
        db.add(SiteIndexPage(client_id=cid, site_id=site_id, url=SITE + path, kind="page", h1=h1))
    snap = {"rows": [["example.ru/strong", 9, 7, None], ["example.ru/ctr", 5, 4, None]], "rest": None, "cut": None,
            "other": [0, 0, None], "no_page": [0, 0, None], "total": [14, 11, None], "pages": 2}
    today = at.date()
    db.add(SitePageWindow(client_id=cid, site_id=site_id, period="28", subject="114964106", status="ok",
                          first_day=today - timedelta(days=28), last_day=today - timedelta(days=1), data={
                              "cur": snap, "prev": {**snap, "total": [20, 16, None]}}, fetched_at=at, tried_at=at))
    db.commit()


def groups(body):
    return {g["kind"]: [r["url"][len(SITE):] for r in g["rows"]] for g in body["groups"]}


def test_cabinet_shows_queue_and_keeps_visits_before_decision(cid, web, db):
    seed(db, cid)
    body = web.get("/api/site/page-watch").json()
    assert groups(body) == {"fix": [], "title": ["/ctr/"], "merge": ["/twin/"], "rework": [], "links": []}
    assert body["visits"]["search"] == 11 and body["visits"]["previous"] == 16
    assert body["gate"] == {"hold_new": True, "min_share": 60, "blocked": True, "reason": "no_data", "at": None}
    r = web.post("/api/site/page-watch/tasks", headers=H, json={"url": SITE + "/twin/", "kind": "merge",
                                                                "status": "in_work"})
    assert r.status_code == 200 and groups(r.json())["merge"] == []
    task = r.json()["decided"][0]
    assert (task["status"], task["target_url"], task["base_visits"]) == ("in_work", SITE + "/strong/", 7)
    db.execute(update(SitePageWindow).values(data={**db.scalar(select(SitePageWindow.data)), "cur": {
        "rows": [["example.ru/strong", 20, 15, None]], "rest": None, "cut": None, "other": [0, 0, None],
        "no_page": [0, 0, None], "total": [20, 15, None], "pages": 1}}))
    db.execute(update(PageWatchPage).where(PageWatchPage.url == SITE + "/twin/").values(bucket="redirect"))
    db.commit()
    r = web.post("/api/site/page-watch/tasks", headers=H, json={"url": SITE + "/twin/", "kind": "merge",
                                                                "status": "done"})
    task = r.json()["decided"][0]
    assert (task["status"], task["base_visits"], task["visits"]) == ("done", 7, 15)
    r = web.post("/api/site/page-watch/tasks", headers=H, json={"url": SITE + "/twin/", "kind": "merge"})
    assert r.json()["decided"] == [] and db.scalar(select(func.count()).select_from(PageTask)) == 0
    assert [a.detail["status"] for a in db.scalars(select(AuditLog).where(AuditLog.action == "page_watch.task")
                                                   .order_by(AuditLog.id))] == ["in_work", "done", "open"]


def test_decision_only_for_page_in_queue(cid, web, db):
    seed(db, cid)
    for body, code in (({"url": SITE + "/strong/", "kind": "rework", "status": "done"}, 409),
                       ({"url": SITE + "/", "kind": "title", "status": "done"}, 409),
                       ({"url": SITE + "/ctr/", "kind": "title", "status": "gone"}, 422),
                       ({"url": SITE + "/ctr/", "kind": "drop", "status": "done"}, 422)):
        assert web.post("/api/site/page-watch/tasks", headers=H, json=body).status_code == code, body
    assert db.scalar(select(func.count()).select_from(PageTask)) == 0


def test_settings_are_owner_only_and_need_google(genv, web, db, ggw):  # noqa: F811
    cid = gworld(web, db, ggw, google=False)
    on = {"enabled": True, "hold_new": True}
    r = web.put("/api/site/page-watch/settings", headers=H, json=on)
    assert r.status_code == 409 and r.json()["error"] == "not_connected"
    assert web.get("/api/site/page-watch").json()["not_ready"] == "not_connected"
    db.execute(update(Membership).where(Membership.client_id == cid).values(role="member"))
    db.commit()
    assert web.put("/api/site/page-watch/settings", headers=H, json=on).status_code == 403
    assert web.get("/api/site/page-watch").status_code == 200


def test_switching_off_erases_google_pages(cid, web, db, ggw):  # noqa: F811
    go(cid, ggw, Api(), site_of(*paths(25)))
    body = web.put("/api/site/page-watch/settings", headers=H, json={"enabled": False, "hold_new": False}).json()
    assert body["enabled"] is False and body["total"] is None and body["history"] == []
    assert db.scalar(select(func.count()).select_from(PageWatchPage)) == 0
    body = web.put("/api/site/page-watch/settings", headers=H, json={"enabled": True, "hold_new": True}).json()
    assert body["enabled"] is True and body["gate"]["blocked"] is True


def test_yandex_reason_comes_from_webmaster_events(cid, web, db):
    seed(db, cid)
    at = now()
    db.execute(update(PageWatchPage).where(PageWatchPage.url == SITE + "/strong/").values(
        yandex_in_search=False, yandex_at=at))
    db.add(WmSnapshot(client_id=cid, host_id="https:example.ru:443", kind="events", attempted_at=at, fetched_at=at,
                      status="ok", items=[{"url": SITE + "/strong", "event": "REMOVED_FROM_SEARCH",
                                           "excluded_url_status": "LOW_QUALITY"}]))
    db.commit()
    body = web.get("/api/site/page-watch").json()
    assert groups(body)["rework"] == ["/strong/", "/twin/"]
    assert body["groups"][3]["rows"][0]["reason"] == "yandex_low_quality"


def test_support_mode_does_not_see_google_pages():
    from echo_api import support
    path = "/api/site/page-watch"
    assert path not in support.ALLOWED_EXACT_GET
    assert not any(path == p or path.startswith(p + "/") for p in support.ALLOWED_GET)


def test_sitemap_gives_addresses():
    found = sm.read(SITE, site_of("/a", "/b"))
    assert found.urls == (SITE + "/a", SITE + "/b") and found.count == 2
    assert found == sm.Sitemap(found.url, 2, found.digest)  # адреса в сравнение и печать не входят
    assert "/a" not in repr(found)


def test_connection_must_be_active(cid, db, ggw):  # noqa: F811
    db.execute(update(Connection).where(Connection.provider == "google").values(status="needs_action"))
    db.commit()
    assert go(cid, ggw, Api(), site_of(*paths(25)))["skipped"] == 1
