"""Проверка страниц сайта в поиске (решение 1344): разбор ответа Google, проход сборщика, запрет новых статей в
публикаторе, очередь слабых страниц, кабинет и стирание. Google, Яндекс и сайт клиента подменены."""
import threading
import time
import uuid
from collections import Counter
from datetime import timedelta

import pytest
from helpers import ORIGIN
from sqlalchemy import func, select, text, update
from test_google_metrics import FakeGoogle, connect, genv, ggw  # noqa: F401  (фикстуры)
from test_google_metrics import world as gworld
from test_publisher import FakeChannel, FakeClock, Platform, Source, make_client, new_article, pub, publisher
from test_repo_auto_merge import opened
from test_webmaster_collect import FakeSite, FakeWm, resp, urlset
from test_webmaster_collect import collect as wm_collect
from test_wm_details import DWm, ev, paged

from echo_api import connections as conns
from echo_api import google_api as ga
from echo_api import page_watch as pw
from echo_api import page_watch_gate as gate
from echo_api import publish_connection
from echo_api import webmaster_sitemap as sm
from echo_api.collect_budget import Budget
from echo_api.database import session_factory
from echo_api.google_api import ApiError
from echo_api.models import (
    AuditLog,
    Client,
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

    def gsc_all_pages(self, token, site_url, start, end, check=None):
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


def test_small_site_goes_by_the_same_share(cid, db, ggw):  # noqa: F811
    """Карта из нескольких адресов не держит выпуск навсегда: порог тот же, 60% от всей карты."""
    items = paths(5)
    go(cid, ggw, Api({items[4]: UNKNOWN, items[3]: UNKNOWN}), site_of(*items))
    assert row(db, cid).gate_state == "open"  # 3 из 5 = 60%
    db.execute(update(PageWatchPage).values(inspected_at=now() - timedelta(days=1)))
    db.commit()
    go(cid, ggw, Api({p: UNKNOWN for p in items[2:]}), site_of(*items))
    assert (row(db, cid).gate_state, row(db, cid).gate_reason) == ("closed", "low")


def test_unchecked_pages_keep_gate_closed(cid, db, ggw):  # noqa: F811
    api = Api({p: ApiError("unavailable", 500) for p in paths(40)[10:]})
    counts = go(cid, ggw, api, site_of(*paths(40)))
    r = row(db, cid)
    assert counts["stopped_unavailable"] == 1 and (r.run_status, r.run_error) == ("partial", "unavailable")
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
    assert r.gate_state is None and r.subject is None and r.run_status == "error" and gate.blocked(db, cid, now())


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
    monkeypatch.setattr(pw, "off_by_hand", lambda *a: True)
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


def test_title_needs_enough_shows_to_rule_out_chance():
    """Обычная страница на 8-10 месте при 50-150 показах часто остается без кликов: это еще не плохой заголовок."""
    got = kinds(item("/few/", shows=80, position=5.0), item("/enough/", shows=81, position=5.0),
                item("/one-few/", shows=140, clicks=1, position=5.0), item("/one/", shows=200, clicks=1, position=5.0),
                item("/many/", shows=5000, clicks=80, position=5.0),
                item("/weak/", "crawled_not_indexed", shows=60, position=5.0))
    assert got == {"/enough/": ("title", "low_ctr"), "/one/": ("title", "low_ctr"), "/many/": ("title", "low_ctr"),
                   "/weak/": ("rework", "google_not_taken")}


def test_queue_kinds():
    assert kinds(
        item("/", "noindex", shows=5000, position=2.0),  # главную очередь не предлагает никогда
        item("/ok/", shows=500, clicks=50, position=3.0),
        item("/noindex/", "noindex"), item("/dup/", "canonical"),
        item("/ctr/", shows=81, clicks=0, position=10.0),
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
    assert body["gate"] == {"hold_new": True, "auto": None, "by": ["owner"], "stuck": None, "articles": [],
                            "place": None, "min_share": 60,
                            "blocked": True, "reason": "no_data", "at": None}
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


def removed(*found):
    """Ответ Вебмастера с исключенными страницами: снимок из него собирает настоящий сборщик."""
    api = DWm()
    api.ev = paged([ev(SITE + path, excluded_url_status="LOW_QUALITY") for path in found])
    return api


def test_yandex_reason_comes_from_webmaster_events(cid, web, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_WM_DETAILS", "on")
    seed(db, cid)
    db.execute(update(Site).values(wm_state="VERIFIED", wm_checked_at=now()))
    db.commit()
    wm_collect(gw, removed("/strong"))
    db.execute(update(PageWatchPage).where(PageWatchPage.url == SITE + "/strong/").values(
        yandex_in_search=False, yandex_at=now()))
    db.commit()
    body = web.get("/api/site/page-watch").json()
    assert groups(body)["rework"] == ["/strong/", "/twin/"]
    assert body["groups"][3]["rows"][0]["reason"] == "yandex_low_quality"


def test_watch_is_switched_on_after_webmaster_events_were_collected(cid, web, db, gw, monkeypatch):
    """События Вебмастера собраны раньше, чем включена проверка: включение и перезагрузка экрана отвечают 200."""
    monkeypatch.setenv("ECHO_WM_DETAILS", "on")
    db.execute(update(Site).values(wm_state="VERIFIED", wm_checked_at=now()))
    db.execute(update(PageWatch).values(enabled=False, hold_new=False))
    db.commit()
    wm_collect(gw, removed("/old"))
    assert db.scalar(select(WmSnapshot.status).where(WmSnapshot.kind == "events")) == "ok"
    r = web.put("/api/site/page-watch/settings", headers=H, json={"enabled": True, "hold_new": True})
    assert r.status_code == 200 and r.json()["enabled"] is True
    r = web.get("/api/site/page-watch")
    assert r.status_code == 200 and r.json()["enabled"] is True and r.json()["gate"]["hold_new"] is True
    db.execute(update(WmSnapshot).values(items=None, fetched_at=None, status="error", error="error"))  # чтения не было
    db.commit()
    assert web.get("/api/site/page-watch").status_code == 200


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


# ---------- смена сайта, адреса без ответа, охват (самопроверка PR 1344) ----------

def test_new_site_address_forgets_old_share(cid, web, db, ggw):  # noqa: F811
    """Доля прежнего сайта не открывает выпуск новому, а его адреса не остаются."""
    go(cid, ggw, Api(), site_of(*paths(25)))
    assert not gate.blocked(db, cid, now())
    r = web.put("/api/site", headers=H, json={"url": "https://drugoy.ru", "engine": "wordpress"})
    assert r.status_code == 200, r.text
    r = row(db, cid)
    assert (r.enabled, r.hold_new, r.gate_state, r.total, r.subject) == (True, True, None, None, None)
    assert db.scalar(select(func.count()).select_from(PageWatchPage)) == 0
    assert db.scalar(select(func.count()).select_from(PageWatchDay)) == 0
    assert gate.blocked(db, cid, now())


def test_other_search_console_choice_forgets_share_at_once(cid, web, db, ggw):  # noqa: F811
    go(cid, ggw, Api(), site_of(*paths(25)))
    r = web.put("/api/site/google", headers=H, json={"gsc_site_url": None})
    assert r.status_code == 200, r.text
    assert row(db, cid).gate_state is None and page(db, cid, "/p01/") is None and gate.blocked(db, cid, now())


def test_site_changed_during_pass_writes_nothing(cid, db, ggw):  # noqa: F811
    """Ресурс домена покрывает и прежний, и новый поддомен: guard Google этого не видит, проверяет сама запись."""
    def move(token):
        with session_factory()() as other:
            other.execute(update(Site).values(url="https://shop.example.ru"))
            other.commit()
        return GOOD

    assert go(cid, ggw, Api({"/p01/": move}), site_of(*paths(25)))["skipped"] == 1
    assert row(db, cid).gate_state is None and page(db, cid, "/p01/").bucket is None


def test_switched_off_during_pass_writes_nothing(cid, db, ggw):  # noqa: F811
    def off(token):
        with session_factory()() as other:
            other.execute(update(PageWatch).values(enabled=False))
            other.commit()
        return GOOD

    assert go(cid, ggw, Api({"/p01/": off}), site_of(*paths(25)))["skipped"] == 1
    assert row(db, cid).gate_state is None


def test_silent_addresses_do_not_block_the_rest(cid, db, ggw):  # noqa: F811
    items = paths(60)
    dead = {p: ApiError("unavailable", 500) for p in items[1:25]}
    go(cid, ggw, Api(dead), site_of(*items))
    assert row(db, cid).run_error == "unavailable"
    for _ in range(3):
        go(cid, ggw, Api(dead), site_of(*items))
    r = row(db, cid)
    assert r.checked == 36 and r.indexed == 36  # все отвечающие адреса проверены, немые остались непроверенными


def test_address_not_accepted_by_our_check_is_other(cid, db, ggw):  # noqa: F811
    items = paths(25)
    counts = go(cid, ggw, Api({p: ApiError("bad_id") for p in items[5:]}), site_of(*items))
    assert counts["ok"] == 1 and page(db, cid, items[6]).bucket == "other"


def test_long_address_is_asked():
    answer = {"inspectionResult": {"indexStatusResult": {"verdict": "PASS", "coverageState": "Submitted and indexed"}}}
    api = ga.GoogleApi(request=lambda *a: answer)
    assert api.gsc_inspect("T", "sc-domain:example.ru", SITE + "/" + "%D0%B0" * 150 + "/")["verdict"] == "PASS"


def test_share_counts_whole_map_when_property_covers_part(cid, db, ggw):  # noqa: F811
    db.execute(update(Site).values(gsc_site_url=SITE + "/blog/"))
    db.commit()
    blog = ["/blog/p%02d/" % i for i in range(20)]
    api = Api()
    counts = go(cid, ggw, api, site_of(*blog, *paths(80)))
    r = row(db, cid)
    assert (r.total, r.checked, r.indexed, r.gate_state) == (100, 20, 20, "closed")
    assert counts["stopped_property_partial"] == 1 and len(api.asked) == 20
    db.execute(update(Site).values(gsc_site_url="https://www.example.ru/"))
    db.commit()
    counts = go(cid, ggw, Api(), site_of(*paths(25)))
    r = row(db, cid)
    assert counts["stopped_property_mismatch"] == 1 and (r.total, r.checked, r.gate_state) == (25, 0, "closed")


def test_nothing_checked_is_unknown_not_zero(cid, web, db, ggw):  # noqa: F811
    go(cid, ggw, Api(default=ApiError("rate_limited", 429)), site_of(*paths(25)))
    body = web.get("/api/site/page-watch").json()
    assert (body["total"], body["checked"], body["indexed"], body["history"]) == (25, 0, None, [])


def test_numbers_stop_when_time_is_up(monkeypatch):
    monkeypatch.setattr(ga, "PAGES_MAX_ROWS", 1)
    asked = []
    rows = [{"keys": [SITE + "/"], "impressions": 1, "clicks": 0, "ctr": 0.0, "position": 3.0}]

    def check():
        if asked:
            raise TimeoutError
    with pytest.raises(TimeoutError):
        ga.GoogleApi(request=lambda *a: asked.append(1) or {"rows": rows}).gsc_all_pages(
            "T", "sc-domain:example.ru", "2026-01-01", "2026-01-28", check)
    assert len(asked) == 1


def test_run_survives_one_broken_client_and_respects_lock(cid, db, ggw, monkeypatch):  # noqa: F811
    other = neighbour(db)
    seen = []

    def one(factory, client_id, *a, **k):
        seen.append(client_id)
        if len(seen) == 1:
            raise RuntimeError
        return Counter(ok=1)

    monkeypatch.setattr(pw, "collect_one", one)
    counts = pw.run(session_factory(), ggw, Api())
    assert set(seen) == {cid, other} and (counts["client_failed"], counts["ok"]) == (1, 1) and pw.failed(counts)
    assert pw.run(session_factory(), ggw, Api(), deadline=0)["not_collected"] == 2
    with session_factory().kw["bind"].connect() as held:
        held.execute(text("SELECT pg_advisory_lock(:k)"), {"k": pw.LOCK_KEY})
        assert pw.run(session_factory(), ggw, Api()) == Counter(busy=1)
        held.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": pw.LOCK_KEY})


def test_service_hold_stops_collection(cid, db, ggw):  # noqa: F811
    db.execute(update(Client).where(Client.id == cid).values(status="closed"))
    db.commit()
    api = Api()
    assert go(cid, ggw, api, site_of(*paths(25)))["service_hold"] == 1 and api.asked == []


@pytest.mark.parametrize("change, why", [
    ({"status": "revoked"}, "not_connected"), ({"status": "needs_action"}, "action_required"),
    ({"scopes": []}, "no_permission"), (None, "no_site"),
])
def test_not_ready_reason(cid, web, db, change, why):
    if change is None:
        db.execute(update(Site).values(gsc_site_url=None))
    else:
        db.execute(update(Connection).where(Connection.provider == "google").values(**change))
    db.commit()
    assert web.get("/api/site/page-watch").json()["not_ready"] == why


def test_token_health_runs_page_watch_and_reports_failure(monkeypatch):
    from echo_api import alerts
    from echo_api import token_health as th
    sent = []
    monkeypatch.setattr(alerts, "send", sent.append)
    monkeypatch.setattr(pw, "run", lambda *a, **k: Counter(ok=1))
    assert th._collect_pages(session_factory, 0.0, Counter()) is False and sent == []
    monkeypatch.setattr(pw, "run", lambda *a, **k: Counter(client_failed=1))
    assert th._collect_pages(session_factory, 0.0, Counter()) is True and len(sent) == 1

    def broken(*a, **k):
        raise RuntimeError
    monkeypatch.setattr(pw, "run", broken)
    assert th._collect_pages(session_factory, 0.0, Counter()) is True and len(sent) == 2
    import inspect
    assert "_collect_pages(session_factory" in inspect.getsource(th._collect_numbers)


# ---------- сосед: ни одна запись и ни одно чтение не задевают другого клиента ----------

def neighbour(db):
    """Второй клиент с тем же сайтом и своими строками во всех таблицах проверки."""
    at = now() - timedelta(hours=1)
    c = Client(id=uuid.uuid4(), name="Сосед", slug="sosed")
    db.add(c)
    db.flush()
    site = Site(client_id=c.id, url=SITE, engine="wordpress", metrika_counter_id=114964106,
                gsc_site_url="sc-domain:example.ru", webmaster_host_id="https:example.ru:443")
    db.add(site)
    db.add(PageWatch(client_id=c.id, enabled=True, hold_new=True, subject="sc-domain:example.ru", run_at=at,
                     run_status="ok", total=77, checked=77, indexed=70, gate_state="open", gate_at=at,
                     numbers_from=at.date(), numbers_to=at.date(), numbers_at=at))
    for path in ("/", "/p01/", "/twin/", "/sosed/"):
        db.add(PageWatchPage(client_id=c.id, url=SITE + path, bucket="crawled_not_indexed", inspected_at=at,
                             tried_at=at, impressions=5, clicks=4, position=3.0, yandex_in_search=True, yandex_at=at))
    db.add(PageWatchPage(client_id=c.id, url=SITE + "/novyy/"))  # еще не проверена: в чужой проход попасть не должна
    db.add(PageWatchDay(client_id=c.id, day=at.date(), total=77, checked=77, indexed=70, yandex_in_search=66,
                        buckets={"indexed": 70}))
    db.add(PageTask(client_id=c.id, url=SITE + "/twin/", kind="merge", status="done", base_visits=5, decided_at=at))
    db.flush()
    db.add(SiteIndexPage(client_id=c.id, site_id=site.id, url=SITE + "/twin/", kind="page", h1="Заголовок соседа"))
    db.add(WmSnapshot(client_id=c.id, host_id="https:example.ru:443", kind="events", attempted_at=at, fetched_at=at,
                      status="ok", items={"rows": [{"url": SITE + p, "event": "REMOVED_FROM_SEARCH",
                                                    "excluded_url_status": "LOW_QUALITY"}
                                                   for p in ("/ctr/", "/twin/")]}))
    db.commit()
    return c.id


def kept(db, client_id):
    db.expire_all()
    out = []
    for model in (PageWatch, PageWatchPage, PageWatchDay, PageTask):
        rows = db.scalars(select(model).where(model.client_id == client_id)).all()
        out += sorted(str([(c.key, getattr(r, c.key)) for c in model.__table__.columns]) for r in rows)
    return out


def test_neighbour_is_untouched_by_collection_and_erasure(cid, web, db, gw, ggw):  # noqa: F811
    other = neighbour(db)
    before = kept(db, other)
    api = Api({"/p01/": UNKNOWN})
    go(cid, ggw, api, site_of(*paths(25)))
    r = row(db, cid)
    assert (r.total, r.checked, r.indexed) == (25, 25, 24) and kept(db, other) == before
    assert SITE + "/novyy/" not in api.asked
    go(cid, ggw, Api(), site_of("/", *paths(25)[2:]))  # адрес ушел из карты у нас, у соседа он остается
    assert page(db, cid, "/p01/") is None and kept(db, other) == before
    go(cid, ggw, Api({"/p01/": ApiError("unavailable", 500)}), site_of(*paths(25)))
    assert page(db, cid, "/p01/").tried_at is not None and kept(db, other) == before
    db.execute(update(PageWatchPage).where(PageWatchPage.client_id == cid).values(inspected_at=None, bucket=None))
    db.commit()
    go(cid, ggw, Api(), site_of(*paths(25)))
    pw.record_yandex(db, cid, set(), "example.ru", now())
    assert page(db, cid, "/p01/").yandex_in_search is False and kept(db, other) == before
    pw.record_yandex(db, cid, {pw.url_key(SITE + "/p01/")}, "drugoy.ru", now())  # выборка другого сайта
    assert page(db, cid, "/p01/").yandex_in_search is False
    r = web.put("/api/site/page-watch/settings", headers=H, json={"enabled": False, "hold_new": True})
    assert r.status_code == 200 and kept(db, other) == before
    assert not pw.watched(db, cid) and pw.watched(db, other)
    web.put("/api/site/page-watch/settings", headers=H, json={"enabled": True, "hold_new": True})
    go(cid, ggw, Api(), site_of(*paths(25)))
    assert not gate.blocked(db, cid, now())
    conns.revoke(db, cid, provider=conns.GOOGLE)
    r = row(db, cid)
    assert (r.enabled, r.gate_state, r.numbers_from, r.total) == (False, None, None, None)
    assert db.scalar(select(func.count()).select_from(PageWatchDay).where(PageWatchDay.client_id == cid)) == 0
    assert kept(db, other) == before


def test_neighbour_is_not_seen_in_cabinet(cid, web, db):
    seed(db, cid)
    alone = web.get("/api/site/page-watch").json()
    other = neighbour(db)
    before = kept(db, other)
    assert web.get("/api/site/page-watch").json() == alone
    r = web.post("/api/site/page-watch/tasks", headers=H, json={"url": SITE + "/twin/", "kind": "merge",
                                                                "status": "in_work"})
    assert r.json()["decided"][0]["status"] == "in_work"
    web.post("/api/site/page-watch/tasks", headers=H, json={"url": SITE + "/twin/", "kind": "merge"})
    assert kept(db, other) == before


def test_neighbour_hold_does_not_stop_publisher(db):
    """Запрет одного клиента в выборке публикатора не задевает другого; анонсы под запретом идут."""
    from test_publisher import make_client
    clock, plat = FakeClock(), Platform()
    held, free = make_client(db), make_client(db, slug="free", site="https://free.ru")
    db.add(PageWatch(client_id=held, hold_new=True))
    db.commit()
    a, b = new_article(db, held), new_article(db, free)
    counts = publisher(Source(site=FakeChannel(plat)), clock).run_once().counts
    assert (pub(db, a).status, pub(db, b).status) == ("pending", "published")
    assert counts["clients_selected"] == 1 and counts["clients_index_share_hold"] == 1


@pytest.mark.parametrize("values, held", [
    ({}, True), ({"gate_state": "open"}, False), ({"gate_state": None, "gate_at": None}, True),
    ({"gate_state": None}, True), ({"gate_state": "open", "gate_at": "old"}, True), ({"hold_new": False}, False),
    ({"hold_new": False, "recent_state": "held"}, True), ({"gate_state": "open", "recent_state": "held"}, True),
    ({"hold_new": False, "recent_state": "released"}, False),
])
def test_sql_hold_equals_python_hold(db, values, held):
    from test_publisher import make_client
    cid, at = make_client(db), now()
    db.add(PageWatch(client_id=cid))
    db.commit()
    if values.get("gate_at") == "old":
        values = {**values, "gate_at": at - gate.GATE_FRESH - timedelta(minutes=1)}
    hold(db, cid, at, **values)
    assert gate.blocked(db, cid, at) is held
    assert bool(db.scalar(select(Client.id).where(Client.id == cid, gate.blocking(Client.id, at)))) is held


def test_long_hold_does_not_bury_open_pr(db):
    """PR, который сливаем мы, ждет доли, а не человека: сроки 7 и 14 суток под запретом не идут."""
    cid, aid, gh, env = opened(db)
    db.add(PageWatch(client_id=cid, hold_new=True))
    db.commit()
    for days in (8, 8):
        env.run(days=days)
        p = pub(db, aid)
        assert (p.status, p.last_reason, p.needs_human) == ("awaiting", "index_share_hold", False)
    hold(db, cid, env.clock(), gate_state="open", gate_reason=None, released_at=env.clock())
    env.run(minutes=31)
    assert len(gh.merges) == 1


@pytest.mark.parametrize("trouble", ["not_counted", "refused"])
def test_released_old_pr_gets_its_term_again(db, trouble):
    """PR старше 14 суток после снятия запрета не хоронит первая неудача: сроки 7 и 14 суток идут от снятия."""
    cid, aid, gh, env = opened(db)
    db.add(PageWatch(client_id=cid, hold_new=True))
    db.commit()
    env.run(days=16)
    assert pub(db, aid).last_reason == "index_share_hold"
    released = env.clock()
    hold(db, cid, released, gate_state="open", gate_reason=None, released_at=released)
    if trouble == "not_counted":
        gh.mergeable = None  # GitHub еще не посчитал
    else:
        gh.merge_refuse = 405
    for _ in range(2):
        env.run(minutes=31)
        p = pub(db, aid)
        assert (p.status, p.needs_human) == ("awaiting", False) and p.last_reason != "pr_open_14d", p.last_reason
    gh.mergeable, gh.merge_refuse = True, None
    env.run(minutes=31)
    assert len(gh.merges) == 1


def test_released_pr_still_ends_after_fourteen_days(db):
    """Отказы после снятия: 7 суток до «нужен человек», 14 до остановки, оба срока от снятия запрета."""
    cid, aid, gh, env = opened(db)
    db.add(PageWatch(client_id=cid, hold_new=True))
    db.commit()
    env.run(days=16)
    gh.mergeable = None

    def later(**kw):
        db.execute(update(PageWatch).values(gate_at=env.clock() + timedelta(**kw)))  # проход проверки идет каждый день
        db.commit()
        env.run(**kw)
        p = pub(db, aid)
        return p.status, p.last_reason, p.needs_human

    hold(db, cid, env.clock(), gate_state="open", gate_reason=None, released_at=env.clock())
    assert later(days=6)[0::2] == ("awaiting", False)
    assert later(days=1, minutes=1) == ("awaiting", "pr_open_7d", True)
    assert later(days=1) == ("awaiting", "pr_open_7d", True)  # отсчет от снятия и у строки, которую ждет человек
    assert later(days=6) == ("failed", "pr_open_14d", True)


def test_held_pr_is_not_shown_as_waiting_for_client(db):
    from echo_api import client_progress
    cid, aid, gh, env = opened(db)
    db.add(PageWatch(client_id=cid, hold_new=True))
    db.commit()
    env.run(hours=2)
    counts = client_progress.article_counts(db, [cid])[cid]
    step = client_progress._published(counts)
    assert pub(db, aid).last_reason == "index_share_hold" and counts["index_wait"] == 1
    assert (step["code"], step["who"]) == ("index_share_hold", None)  # никого не ждем: оповещения о застое нет


def test_pr_left_to_human_ages_under_hold(db):
    """Автослияние уже отказалось: PR сливает человек, запрет его не касается, сроки 7 и 14 суток идут."""
    cid, aid, gh, env = opened(db)
    db.execute(text("UPDATE publication SET merge_tries = 3, last_reason = 'auto_merge_edited' WHERE article_id = :a"),
               {"a": aid})
    db.add(PageWatch(client_id=cid, hold_new=True))
    db.commit()
    env.run(days=7, minutes=1)
    p = pub(db, aid)
    assert p.last_reason == "pr_open_7d" and p.needs_human


def test_announcement_goes_under_hold(db):
    from test_publisher import T0, consent, make_client, variant

    from echo_api.models import ArticleVariant
    from echo_api.publishing import content
    cid = make_client(db)
    aid = new_article(db, cid, variants=[variant("tg")])
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    content.approve_variant(db, cid, aid, "tg", var.content_sha256, user_id=consent(db, cid), role="client", now=T0)
    p = pub(db, aid)
    p.status, p.url, p.attempt_started_at = "published", "https://kuhni.ru/a", T0 - timedelta(days=2)
    db.add(PageWatch(client_id=cid, hold_new=True))
    db.commit()
    tg = FakeChannel(Platform(), channel="tg", auto=False)
    publisher(Source(tg=tg), FakeClock(), page_ok=lambda u: True).run_once()
    assert pub(db, aid, "tg").status == "published"


# ---------- очередь: чего не знаем, того не предлагаем ----------

def test_merge_needs_known_zero_visits_and_clicks():
    title = "Как настроить обработку заявок в мессенджере"
    others = [item("/o%d/" % i, title="Совсем другая тема номер%d" % i) for i in range(8)]
    for over, kind in (({}, "merge"), ({"visits": None}, "rework"), ({"clicks": None, "shows": None}, "rework")):
        got = kinds(item("/a/", title=title), item("/b/", "crawled_not_indexed", title=title, **over), *others)
        assert got["/b/"][0] == kind, over
    # похожая страница сама не в индексе Google: сливать не с чем
    got = kinds(item("/a/", "other", title=title), item("/b/", "crawled_not_indexed", title=title), *others)
    assert got["/b/"][0] == "rework"


def test_dismissed_weak_page_does_not_return_as_other_kind(cid, web, db):
    seed(db, cid)
    web.post("/api/site/page-watch/tasks", headers=H, json={"url": SITE + "/twin/", "kind": "merge",
                                                            "status": "dismissed"})
    db.execute(update(PageWatchPage).where(PageWatchPage.url == SITE + "/twin/").values(clicks=1))
    db.commit()
    assert groups(web.get("/api/site/page-watch").json())["rework"] == []


def test_visits_of_masked_or_cut_pages_are_unknown(cid, web, db):
    seed(db, cid)
    db.add(PageWatchPage(client_id=cid, url=SITE + "/p/79001234567", bucket="noindex", inspected_at=now()))
    snap = db.scalar(select(SitePageWindow.data))["cur"]
    snap = {**snap, "rows": [*snap["rows"], ["example.ru/p/*", 90, 80, None]]}
    db.execute(update(SitePageWindow).values(data={"cur": snap, "prev": None}))
    db.commit()

    def visits():
        return {r["url"][len(SITE):]: r["visits"] for g in web.get("/api/site/page-watch").json()["groups"]
                for r in g["rows"]}

    assert visits()["/p/79001234567"] is None and visits()["/twin/"] == 0
    db.execute(update(SitePageWindow).values(data={"cur": {**snap, "rest": [5, 5, None]}, "prev": None}))
    db.commit()
    assert visits()["/twin/"] is None and visits()["/ctr/"] == 4  # снимок обрезан: страницы в нем может не быть
    db.execute(update(Site).where(Site.client_id == cid).values(metrika_counter_id=5))
    db.commit()
    assert visits()["/ctr/"] is None  # снимок прежнего счетчика


def test_member_decides_other_roles_do_not(cid, web, db):
    seed(db, cid)
    body = {"url": SITE + "/ctr/", "kind": "title", "status": "in_work"}
    db.execute(update(Membership).where(Membership.client_id == cid).values(role="member"))
    db.commit()
    assert web.post("/api/site/page-watch/tasks", headers=H, json=body).status_code == 200
    db.execute(update(Membership).where(Membership.client_id == cid).values(role="owner"))
    db.commit()
    r = web.put("/api/site/page-watch/settings", headers=H, json={"enabled": "true", "hold_new": True})
    assert r.status_code == 422  # согласие только явным true


def test_time_ends_between_batches(cid, db, ggw):  # noqa: F811
    api = Api()

    class Short(Budget):
        def expired(self):
            return len(api.asked) >= pw.BATCH

        def check(self):
            pass

    assert go(cid, ggw, api, site_of(*paths(25)), budget=Short(60))["stopped_timeout"] == 1
    r = row(db, cid)
    assert (len(api.asked), r.checked, r.run_status) == (pw.BATCH, pw.BATCH, "partial")


# ---------- приемка PR 1344: блокировки, снятие запрета, защита от устаревшей записи ----------

def _wait_for_lock(thread):
    with session_factory()() as watch:
        for _ in range(200):
            if watch.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                                 "AND wait_event_type = 'Lock'")):
                return
            assert thread.is_alive(), "запрос кабинета прошел, не дождавшись записи сборщика"
            watch.rollback()
            time.sleep(0.05)
    pytest.fail("запрос кабинета не дошел до блокировки")


@pytest.mark.parametrize("collector", ["google", "new_page", "yandex"])
@pytest.mark.parametrize("path, body", [
    ("/api/site", {"url": "https://drugoy.ru", "engine": "wordpress"}),
    ("/api/site/google", {"gsc_site_url": None}),
    ("revoke", None),
])
def test_erasure_waits_for_collector_without_deadlock(
        cid, web, db, ggw, monkeypatch, collector, path, body):  # noqa: F811
    """Сборщик держит page_watch и меняет адреса, кабинет в это время стирает их: ждет, а не падает (DeadlockDetected),
    и после обоих от прежнего сайта ничего не остается."""
    go(cid, ggw, Api(), site_of(*paths(25)))
    db.rollback()
    got = []

    def erase():
        if path == "revoke":
            with session_factory()() as other:
                got.append(200 if conns.revoke(other, cid, conns.GOOGLE) else 500)
        else:
            got.append(web.put(path, headers=H, json=body).status_code)

    worker = threading.Thread(target=erase)

    def start():
        worker.start()
        _wait_for_lock(worker)

    try:
        if collector == "yandex":
            real = pw.url_key
            monkeypatch.setattr(pw, "url_key", lambda url: (worker.ident is None and start(), real(url))[1])
            with session_factory()() as other:
                pw.record_yandex(other, cid, set(), "example.ru", now())
        else:
            def change(other, _row):
                start()
                if collector == "google":
                    other.execute(update(PageWatchPage).where(PageWatchPage.client_id == cid).values(clicks=1))
                else:
                    other.add(PageWatchPage(client_id=cid, url=SITE + "/new/"))
                    other.flush()

            pw._write(pw._Target(session_factory(), cid, "sc-domain:example.ru", SITE), change)
    finally:
        worker.join(30)
    assert got == [200]
    assert row(db, cid).gate_state is None
    assert db.scalar(select(func.count()).select_from(PageWatchPage)) == 0


def test_settings_and_new_site_address_do_not_deadlock(cid, web, db, monkeypatch):
    """Настройка владельца пишет журнал (внешний ключ клиента) после page_watch, смена адреса берет их наоборот."""
    got = []
    worker = threading.Thread(target=lambda: got.append(web.put(
        "/api/site", headers=H, json={"url": "https://drugoy.ru", "engine": "wordpress"}).status_code))
    real = pw._journal

    def journal(*args):
        worker.start()
        _wait_for_lock(worker)
        real(*args)

    monkeypatch.setattr(pw, "_journal", journal)
    with session_factory()() as other:
        pw.configure(other, cid, True, True, None)
    worker.join(30)
    assert got == [200]


def test_choice_dropped_in_base_during_pass_writes_nothing(cid, db, ggw):  # noqa: F811
    """guard Google: выбор сайта Search Console снят, пока шел вопрос, и запись этого выбора уже не касается."""
    def drop(token):
        with session_factory()() as other:
            other.execute(update(Site).values(gsc_site_url=None))
            other.commit()
        return GOOD

    assert go(cid, ggw, Api({"/p01/": drop}), site_of(*paths(25)))["skipped"] == 1
    assert row(db, cid).gate_state is None and page(db, cid, "/p01/").bucket is None


def test_release_date_is_set_only_when_hold_lets_go(cid, web, db, ggw):  # noqa: F811
    items = paths(25)
    go(cid, ggw, Api({p: UNKNOWN for p in items[5:]}), site_of(*items))
    assert row(db, cid).released_at is None
    db.execute(update(PageWatchPage).values(inspected_at=now() - timedelta(days=1)))
    db.commit()
    go(cid, ggw, Api(), site_of(*items))
    first = row(db, cid).released_at
    assert first is not None and row(db, cid).gate_state == "open"
    go(cid, ggw, Api(), site_of(*items))
    assert row(db, cid).released_at == first  # запрет и так не держал
    hold(db, cid, now())
    for enabled, hold_new in ((True, True), (False, False)):
        assert row(db, cid).released_at == first
        r = web.put("/api/site/page-watch/settings", headers=H, json={"enabled": enabled, "hold_new": hold_new})
        assert r.status_code == 200, r.text
    assert row(db, cid).released_at > first


def test_release_date_is_read_for_its_own_client(cid, db):
    """Срок ждавшего PR идет от снятия своего запрета, а не чужого (Issue #1359, С6)."""
    mine, foreign = now() - timedelta(days=1), now() - timedelta(days=9)
    hold(db, cid, now(), released_at=mine)
    others = [make_client(db, slug="gate-%d" % n) for n in range(3)]
    for other in others[:2]:
        db.add(PageWatch(client_id=other, hold_new=True, released_at=foreign))
    db.commit()
    assert gate.released_at(db, cid) == mine
    assert gate.released_at(db, others[0]) == foreign
    assert gate.released_at(db, others[2]) is None


def test_empty_map_never_opens_gate(cid, db):
    r = row(db, cid)
    r.total = 0
    pw._evaluate(db, r, now())
    assert r.gate_state == "closed"


def test_human_reason_survives_hold(db):
    """Строку ждет человек (отказ по 7 суткам): запрет причину не затирает."""
    cid, aid, gh, env = opened(db)
    db.execute(text("UPDATE publication SET needs_human = true, last_reason = 'pr_open_7d' WHERE article_id = :a"),
               {"a": aid})
    db.add(PageWatch(client_id=cid, hold_new=True))
    db.commit()
    env.run(minutes=31)
    p = pub(db, aid)
    assert (p.status, p.last_reason, p.needs_human) == ("awaiting", "pr_open_7d", True)


def test_all_silent_or_some_silent_is_not_a_good_pass(cid, db, ggw):  # noqa: F811
    items = paths(5)
    go(cid, ggw, Api(default=ApiError("unavailable", 500)), site_of(*items))
    r = row(db, cid)
    assert (r.run_status, r.run_error) == ("error", "unavailable")
    go(cid, ggw, Api({"/p01/": ApiError("unavailable", 500)}), site_of(*items))
    r = row(db, cid)
    assert (r.run_status, r.run_error, r.checked) == ("partial", "unanswered", 4)


def test_nul_in_address_is_a_bad_request(cid, web, db):
    for status in ("done", None):
        r = web.post("/api/site/page-watch/tasks", headers=H,
                     json={"url": SITE + "/a\x00/", "kind": "links", "status": status})
        assert r.status_code == 422, r.text


def test_decisions_about_former_site_are_not_shown(cid, web, db):
    seed(db, cid)
    db.add(PageTask(client_id=cid, url="https://prezhniy.ru/a/", kind="links", status="done", decided_at=now()))
    db.add(PageTask(client_id=cid, url="https://www.example.ru/b/", kind="links", status="done", decided_at=now()))
    db.commit()
    got = web.get("/api/site/page-watch").json()["decided"]
    assert [t["url"] for t in got] == ["https://www.example.ru/b/"]


def test_held_pr_is_our_queue_in_card_and_package(db):
    from echo_api import articles_routes, service_package
    cid, aid, gh, env = opened(db)
    since = now().date() - timedelta(days=3650)
    env.run(minutes=1)
    assert service_package._facts(db, cid, since)["pipeline"]["awaiting_site_merge"] == 1
    db.add(PageWatch(client_id=cid, hold_new=True))
    db.commit()
    env.run(hours=2)
    p = pub(db, aid)
    pipe = service_package._facts(db, cid, since)["pipeline"]
    assert (pipe["awaiting_site_merge"], pipe["queued"]) == (0, 1)
    state = articles_routes._site_state(p, None)
    assert (state["kind"], state["held"], state["merged"]) == ("awaiting", True, False)


def stuck(n):
    """Карта, где Google взял только главную, а n страниц не читал."""
    items = paths(n + 1)
    return Api({p: UNKNOWN for p in items[1:]}), site_of(*items)


def enable(web, db, cid, hold_new=False):
    db.execute(update(PageWatch).where(PageWatch.client_id == cid).values(hold_new=False))  # cid уже с запретом
    db.commit()
    return save(web, hold_new)


def save(web, hold_new, enabled=True):
    r = web.put("/api/site/page-watch/settings", headers=H, json={"enabled": enabled, "hold_new": hold_new})
    assert r.status_code == 200
    return r.json()["gate"]


def test_stuck_site_is_held_and_released_without_owner(cid, ggw, web, db):  # noqa: F811
    assert enable(web, db, cid)["auto"] is None
    api, site = stuck(gate.AUTO_MIN_STUCK - 1)
    go(cid, ggw, api, site)
    assert row(db, cid).gate_reason == "low" and not gate.blocked(db, cid, now())  # страниц мало: это не затор
    go(cid, ggw, *stuck(gate.AUTO_MIN_STUCK))
    r = row(db, cid)
    assert (r.auto_state, r.hold_new, r.released_at) == ("held", False, None) and gate.blocked(db, cid, now())
    assert db.scalar(select(Client.id).where(gate.blocking(Client.id, now()))) == cid
    view = web.get("/api/site/page-watch").json()["gate"]
    assert (view["hold_new"], view["auto"], view["blocked"]) == (True, "held", True)
    actions = db.scalars(select(AuditLog.action).where(AuditLog.client_id == cid)).all()
    assert actions.count("page_watch.auto_hold") == 1
    db.execute(update(PageWatchPage).values(inspected_at=now() - timedelta(days=1)))
    db.commit()
    go(cid, ggw, Api(), stuck(gate.AUTO_MIN_STUCK)[1])
    r = row(db, cid)
    assert (r.gate_state, r.auto_state) == ("open", None) and r.released_at and not gate.blocked(db, cid, now())


NOVEL = {"verdict": "VERDICT_UNSPECIFIED", "coverage": "Новая формулировка Google"}
NOINDEX = {"verdict": "NEUTRAL", "coverage": "Excluded by ‘noindex’ tag", "indexing": "BLOCKED_BY_META_TAG"}


@pytest.mark.parametrize("answer", [ga.ApiError("bad_response", 400), NOVEL, NOINDEX])
def test_refusals_and_site_errors_are_not_a_stall(cid, ggw, web, db, answer):  # noqa: F811
    """Отказ Google, незнакомый ответ и ошибки самого сайта выпуск не останавливают."""
    enable(web, db, cid)
    items = paths(gate.AUTO_MIN_STUCK + 11)
    go(cid, ggw, Api({p: answer for p in items[1:]}), site_of(*items))
    r = row(db, cid)
    assert (r.checked, r.gate_reason, r.auto_state) == (len(items), "low", None)


@pytest.mark.parametrize("rest, held", [(None, False), (NOVEL, False), (NOINDEX, True)])
def test_stall_must_be_proven_whatever_the_rest_is(cid, ggw, web, db, rest, held):  # noqa: F811
    """Затор 50 страниц из 201: пока об остальных ничего не известно, доля может быть и выше порога."""
    enable(web, db, cid)
    items = paths(201)
    stuck_ones = items[1:gate.AUTO_MIN_STUCK + 1]
    go(cid, ggw, Api({p: UNKNOWN for p in stuck_ones}, default=rest or GOOD), site_of(*items))
    if rest is None:
        db.execute(update(PageWatchPage).where(PageWatchPage.bucket == pw.INDEXED).values(bucket=None))
        db.execute(update(PageWatch).values(auto_state=None))
        db.commit()
        pw._key_share(db, cid)  # на сервере клиента раньше page_watch берет _write (Issue #1514)
        pw._evaluate(db, row(db, cid), now())
        db.commit()
        assert row(db, cid).gate_reason == "unchecked"
    assert (row(db, cid).auto_state == "held") is held


@pytest.mark.parametrize("own", [False, True])
def test_owner_release_is_not_overruled(cid, ggw, web, db, own):  # noqa: F811
    """Владелец возобновил выпуск: следующий проход его не останавливает, чей бы запрет он ни снял."""
    enable(web, db, cid, own)
    api, site = stuck(gate.AUTO_MIN_STUCK)
    go(cid, ggw, api, site)
    assert row(db, cid).auto_state == (None if own else "held") and gate.blocked(db, cid, now())
    view = save(web, False)
    assert (view["hold_new"], view["auto"], view["blocked"]) == (False, "released", False) and row(db, cid).released_at
    go(cid, ggw, api, site)
    assert not gate.blocked(db, cid, now())


def test_auto_hold_survives_switch_off_and_goes_with_the_site(cid, ggw, web, db):  # noqa: F811
    enable(web, db, cid)
    go(cid, ggw, *stuck(gate.AUTO_MIN_STUCK))
    web.put("/api/site/page-watch/settings", headers=H, json={"enabled": False, "hold_new": True})
    r = row(db, cid)
    assert (r.enabled, r.hold_new, r.auto_state) == (False, False, "held") and gate.blocked(db, cid, now())
    conns.revoke(db, cid, provider=conns.GOOGLE)
    assert gate.blocked(db, cid, now())
    r = web.put("/api/site", headers=H, json={"url": "https://drugoy.ru", "engine": "wordpress"})
    assert r.status_code == 200, r.text
    assert row(db, cid).auto_state is None and not gate.blocked(db, cid, now())


def test_switching_the_check_does_not_lift_auto_hold(cid, ggw, web, db):  # noqa: F811
    """Снимает только отдельная кнопка: страница, открытая до ночного запрета, и повторное включение его не трогают."""
    enable(web, db, cid)
    go(cid, ggw, *stuck(gate.AUTO_MIN_STUCK))
    assert save(web, False, enabled=False)["auto"] == "held"
    assert save(web, False)["auto"] == "held" and gate.blocked(db, cid, now())
    save(web, True, enabled=False)
    assert row(db, cid).hold_new is False  # кабинет вернул запрет проверки, владелец свой не ставил
    save(web, True)
    assert (row(db, cid).hold_new, row(db, cid).auto_state) == (True, "held")  # при включении галочку ставит владелец
    assert save(web, False)["auto"] == "released" and not gate.blocked(db, cid, now())


def test_own_hold_lifted_before_first_check_promises_nothing(cid, ggw, web, db):  # noqa: F811
    """Владелец не стал ждать неизвестную долю: о заторе он еще не знал, доказанный затор выпуск остановит."""
    enable(web, db, cid, True)
    assert save(web, False)["auto"] is None and not gate.blocked(db, cid, now())
    go(cid, ggw, *stuck(gate.AUTO_MIN_STUCK))
    assert row(db, cid).auto_state == "held"


@pytest.mark.parametrize("by_hand", [True, False])
def test_stopped_articles_tell_who_turned_the_check_off(cid, web, db, ggw, monkeypatch, by_hand):  # noqa: F811
    """Затор держит статьи. Проверку выключил человек: сама не включится. Отключали Google: ближайший проход вернет."""
    monkeypatch.setattr(publish_connection, "status", lambda *a: {
        "state": "connected", "reason": None, "format_wait": None, "publisher": "on", "merge": None})

    def told():
        return web.get("/api/articles/auto-accept").json().get("stopped_index")

    go(cid, ggw, Api(default=NOT_TAKEN), site_of(*paths(60)))
    assert (told()["checking"], told()["starts_itself"]) == (True, False)
    if by_hand:
        web.put("/api/site/page-watch/settings", headers=H, json={"enabled": False, "hold_new": True})
    else:
        web.delete("/api/connections/google", headers=H)
        assert (told()["needs_google"], told()["starts_itself"]) == (True, False)
        connect(web, None, ggw)
        db.execute(update(Site).where(Site.client_id == cid).values(gsc_site_url="sc-domain:example.ru"))
        db.commit()
    assert (told()["checking"], told()["needs_google"], told()["starts_itself"]) == (False, False, not by_hand)
    pw.run(session_factory(), ggw, Api(), site_of(*paths(60)))
    assert (told() is None) is not by_hand
