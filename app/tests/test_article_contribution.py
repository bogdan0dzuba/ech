"""Вклад статей (Issue #604, B14.8): снимки периодов 28, 90 дней и «с начала работы» по адресам наших статей из
Search Console (по странице) и Метрики (визиты из поиска по странице входа), доля от сайта на той же основе и ответ
GET /api/site/articles-contribution. Google и Яндекс не вызываются: API подменены."""
import re
from collections import Counter
from datetime import date, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from helpers import ORIGIN
from sqlalchemy import func, select
from test_article_results import published
from test_google_metrics import genv, ggw  # noqa: F401  (фикстуры)
from test_google_metrics import world as gworld

from echo_api import article_card, article_reading, article_results, lead_goals, metric_days, page_address
from echo_api import article_contribution as ac
from echo_api import connections as conns
from echo_api import google_api as ga
from echo_api import yandex_api as ya
from echo_api.collect_budget import Budget
from echo_api.database import session_factory
from echo_api.models import ArticleWindow, ArticleWindowPage, Publication, Site

TODAY = date(2026, 12, 15)
LAST = TODAY - timedelta(days=ac.LAG_DAYS)
H = {"Origin": ORIGIN}
SITE = "sc-domain:example.ru"
COUNTER = 114964106


class FakeGoogle:
    """gsc_site_by_page и gsc_pages по словарю «адрес -> (показы, клики)» с фильтром запроса; ошибки из очереди."""

    def __init__(self):
        self.site = {"impressions": 1000, "clicks": 50}
        self.pages, self.ai = {}, {}  # поиск и ответы ИИ (scope=generativeAi)
        self.calls, self.errors = [], []

    def _fail(self):
        if self.errors:
            raise self.errors.pop(0)

    def gsc_site_by_page(self, token, site_url, start, end):
        self.calls.append(("site", start, end))
        self._fail()
        return self.site

    def gsc_pages(self, token, site_url, patterns, start, end, generative=False):
        self.calls.append(("ai" if generative else "pages", start, end, len(patterns)))
        self._fail()
        asked = re.compile("|".join(patterns))  # как Search Console: только строки, подходящие под фильтр
        return [(url, s, c) for url, (s, c) in (self.ai if generative else self.pages).items() if asked.search(url)]


class FakeMetrika:
    """metrika_goals и metrika_table: строки (страница входа, визиты, {цель: достижения}); итоги по строкам, если не
    заданы явно."""

    def __init__(self):
        self.goals = []
        self.rows = []
        self.totals = self.total_rows = None
        self.sampled = self.withheld = False
        self.page_size = 10_000
        self.calls, self.errors = [], []

    def metrika_goals(self, token, counter_id):
        return [{"id": g} for g in self.goals]

    def metrika_landing(self, token, counter_id, metrics, date_from, date_to, offset=1, full_url=False):
        self.calls.append((date_from, date_to, offset))
        self.full_url = full_url
        if self.errors:
            raise self.errors.pop(0)
        ids = [int(m[len("ym:s:goal"):-len("reaches")]) for m in metrics[1:]]
        rows = [(url, [float(v)] + [float(r.get(i, 0)) for i in ids]) for url, v, r in self.rows]
        totals = self.totals or [sum(r[1][i] for r in rows) for i in range(len(metrics))]
        part = rows[offset - 1:offset - 1 + self.page_size]
        return {"rows": part, "total_rows": self.total_rows or len(rows), "totals": totals, "sampled": self.sampled,
                "withheld": self.withheld}


@pytest.fixture
def fg():
    return FakeGoogle()


@pytest.fixture
def fm():
    return FakeMetrika()


@pytest.fixture
def started_on(monkeypatch):
    holder = {"day": None}
    monkeypatch.setattr(metric_days, "start_date", lambda db, cid: holder["day"])
    return holder


def setup(web, db, ggw, google=True):  # noqa: F811
    cid = gworld(web, db, ggw, google=google)
    a = published(db, cid, "a", TODAY - timedelta(days=60), url="https://example.ru/blog/a/")
    b = published(db, cid, "b", TODAY - timedelta(days=10), url="https://example.ru/blog/b/")
    return cid, a, b


def collect(cid, gw, fg, fm, today=TODAY, ggw=None):  # noqa: F811
    return ac.collect_client(session_factory(), cid, (gw, fm), (ggw, fg) if ggw is not None else None,
                             Budget(240), today)


def age_failures(db, cid):
    """Сдвинуть время последних попыток на день назад: MIN_GAP после сбоя прошел."""
    for r in db.scalars(select(ArticleWindow).where(ArticleWindow.client_id == cid)):
        r.attempted_at = r.attempted_at - timedelta(days=1)
    db.commit()


def view(db, cid, period="28", hide=False):
    db.expire_all()
    return ac.view(db, cid, period, hide_google=hide, today=TODAY)


# ---- правила -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("url,key", [
    ("https://www.Example.RU/blog/a/?utm_source=chatgpt.com#x", "example.ru/blog/a"),
    ("http://example.ru/blog/a", "example.ru/blog/a"),
    ("https://example.ru/", "example.ru"),
    ("https://окна.рф/ст%D0%B0/", "xn--80atjc.xn--p1ai/ста"),
    ("https://example.ru/?p=123", "example.ru?p=123"),
    ("https://example.ru/?utm_source=google&p=123&yclid=5", "example.ru?p=123"),
    ("https://example.ru/?b=2&a=1", "example.ru?a=1&b=2"),
    ("https://example.ru/?utm_source=google", "example.ru"),
    ("https://example.ru/blog/a/?srsltid=AfmB&gad_source=1&gbraid=x&wbraid=y", "example.ru/blog/a"),
    ("https://example.ru/BLOG/A/", "example.ru/BLOG/A"),
    ("", None), (None, None),
])
def test_url_key(url, key):
    assert ac.url_key(url) == key


@pytest.mark.parametrize("name", sorted(page_address.TRACKING_PARAMS) + ["utm_source", "_ym_uid", "GCLID"])
def test_every_label_is_ignored_by_key_and_found_by_google_filter(name):
    url = "https://www.example.ru/blog/a/?%s=x1" % name
    assert ac.url_key(url) == "example.ru/blog/a"
    for exact in (True, False):
        assert re.search(page_address.google_regex("https://example.ru/blog/a/", exact), url)


ADDRESS = "https://example.ru/blog/a/"


@pytest.mark.parametrize("page,url,found", [
    (ADDRESS, "https://www.example.ru/blog/a/", True),
    (ADDRESS, "http://example.ru/blog/a", True),
    (ADDRESS, "https://example.ru/blog/a/?srsltid=AfmBOo&utm_source=x", True),
    (ADDRESS, "https://example.ru/blog/a/#prices", True),
    (ADDRESS, "https://example.ru/blog/a/?srsltid=1#prices", True),
    ("https://www.example.ru/blog/a", "https://example.ru/blog/a/", True),
    (ADDRESS, "https://example.ru/blog/a/?page=2", False),  # иной параметр это другая страница
    (ADDRESS, "https://example.ru/blog/a/?gclid=1&page=2", False),
    (ADDRESS, "https://example.ru/blog/ab/", False), (ADDRESS, "https://example.ru/blog/a/b/", False),
    (ADDRESS, "https://m.example.ru/blog/a/", False), (ADDRESS, "https://example.ru/BLOG/A/", False),
    (ADDRESS, "https://example.ru.evil.example/blog/a/", False), (ADDRESS, "https://exampleXru/blog/a/", False),
    ("https://example.ru/?p=12", "https://www.example.ru/?p=12&srsltid=1", True),
    ("https://example.ru/?p=12", "https://example.ru/?utm_source=x&p=12", True),
    ("https://example.ru/?p=12", "https://example.ru/?p=123", False),
    ("https://example.ru/?p=12", "https://example.ru/", False),
    ("https://example.ru/?p=12&utm_source=mine", "https://example.ru/?p=12", True),
    ("https://example.ru/", "https://www.example.ru/?srsltid=1", True),
    ("https://example.ru/", "https://example.ru/blog/a/", False),
    ("https://окна.рф/ст/", "https://www.xn--80atjc.xn--p1ai/%D1%81%D1%82/", True),
])
def test_google_filter_agrees_with_the_key(page, url, found):
    """Точный фильтр находит ровно те адреса, которые ключ считает этой страницей, широкий их не теряет."""
    assert (ac.url_key(page) == ac.url_key(url)) is found
    assert bool(re.search(page_address.google_regex(page), url)) is found
    if found:
        assert re.search(page_address.google_regex(page, exact=False), url)


def test_google_filter_has_no_syntax_unknown_to_re2():
    for page in (ADDRESS, "https://example.ru/?p=12&b=1"):
        for exact in (True, False):
            text = page_address.google_regex(page, exact)
            assert not re.search(r"\(\?(?!:|i:)|\\[1-9]|[*+?}]\+", text)  # просмотров, ссылок и сверхжадности нет


def test_wide_filter_finds_own_parameters_in_any_order():
    wide = page_address.google_regex("https://example.ru/?p=12&b=1", exact=False)
    assert re.search(wide, "https://example.ru/?b=1&p=12") and re.search(wide, "https://example.ru/?x=2&p=12&b=1#y")
    assert re.search(page_address.google_regex(ADDRESS, exact=False), "https://example.ru/blog/a/?page=2")


@pytest.mark.parametrize("subject,url,ok", [
    (SITE, ADDRESS, True), (SITE, "https://blog.example.ru/a/", True), (SITE, "https://other.ru/a/", False),
    (SITE, None, False), (None, ADDRESS, False), (SITE, "https://example.ru/a b", False),
    (SITE, "https://example.ru/?p=" + "%D1%81" * 60, True),
    ("https://example.ru/", ADDRESS, True), ("https://example.ru/blog/", ADDRESS, True),
    ("https://example.ru/статьи/", "https://example.ru/%D1%81%D1%82%D0%B0%D1%82%D1%8C%D0%B8/a/", True),
    ("https://example.ru/%D1%81%D1%82%D0%B0%D1%82%D1%8C%D0%B8/", "https://example.ru/статьи/a/", True),
    ("https://example.ru/", "https://example.ru", True),  # главная без косой черты
    ("https://example.ru/archive/", ADDRESS, False),  # выбран другой раздел сайта: ноль был бы ложным
])
def test_which_addresses_the_chosen_google_site_can_show(subject, url, ok):
    assert ac.in_property(subject, url) is ok


def test_one_too_long_address_does_not_drop_the_others(monkeypatch):
    long = "https://example.ru/" + "\u0444" * 380 + "/"
    assert not ac.in_property(SITE, long) or len(page_address.google_regex(long, False)) < ga.PAGES_REGEX_MAX
    monkeypatch.setattr(ga, "PAGES_REGEX_MAX", 80)
    assert ac.in_property(SITE, ADDRESS) and not ac.in_property(SITE, ADDRESS + "b" * 60)


def test_unreadable_address_takes_nobodys_numbers():
    day = date(2026, 12, 1)
    pages = [(1, "https://[bad", day), (2, None, day), (3, ADDRESS, day), (4, "https://www.example.ru/blog/a", day)]
    assert ac.by_key(pages) == {"example.ru/blog/a": 3} and ac.shared_addresses(pages, day) == {4}
    assert ac.shared_addresses(pages, day - timedelta(days=1)) == set() == ac.shared_addresses(pages, None)
    assert ac.shares_address(pages, 4, day) and not ac.shares_address(pages, 1, day)


def test_long_patterns_are_split_by_length_and_count():
    long = [(n, "^" + "a" * 900 + "$") for n in range(9)]
    chunks = ga.page_chunks(long)
    assert [len(c) for c in chunks] == [4, 4, 1] and [i for c in chunks for i in c] == long
    assert all(len("|".join(p for _, p in c)) <= ga.PAGES_REGEX_MAX for c in chunks)
    assert [len(c) for c in ga.page_chunks([(n, "^a$") for n in range(51)])] == [25, 25, 1]
    assert ga.page_chunks([]) == []


def test_full_google_answer_may_be_cut_and_is_refused(monkeypatch):
    monkeypatch.setattr(ga, "PAGES_MAX_ROWS", 2)
    row = {"keys": ["https://e.ru/a"], "impressions": 1, "clicks": 0}
    api = ga.GoogleApi(request=lambda *a, **k: {"rows": [row] * 2})
    with pytest.raises(ga.ApiError) as e:
        api.gsc_pages("t", SITE, [ga.page_pattern("https://e.ru/a")], "2026-11-01", "2026-11-02")
    assert e.value.code == "too_many_rows"


def test_share_is_empty_when_articles_exceed_the_site():
    assert ac._share(12, 10) is None and ac._share(10, 10) == 100.0 and ac._share(0, 10) == 0.0
    assert ac._share(1, 0) is None and ac._share(None, 10) is None


def test_bounds():
    assert ac.bounds("28", TODAY, None) == (LAST - timedelta(days=27), LAST)
    assert ac.bounds("90", TODAY, None) == (LAST - timedelta(days=89), LAST)
    assert ac.bounds("start", TODAY, None) == "start_unknown"
    assert ac.bounds("start", TODAY, LAST + timedelta(days=1)) == "too_early"
    assert ac.bounds("start", TODAY, date(2026, 10, 1)) == (date(2026, 10, 1), LAST)


# ---- клиенты API ----------------------------------------------------------------------------------------------

def test_gsc_pages_and_site_by_page_bodies():
    seen = []

    def req(method, url, headers, body=None):
        seen.append(body)
        if "dimensions" in body:
            return {"rows": [{"keys": ["https://example.ru/a/"], "impressions": 5, "clicks": 1}]}
        return {"rows": [{"impressions": 100, "clicks": 3}]}

    api = ga.GoogleApi(request=req)
    assert api.gsc_site_by_page("t", SITE, "2026-11-01", "2026-11-28") == {"impressions": 100, "clicks": 3}
    assert seen[-1]["aggregationType"] == "byPage" and "dimensions" not in seen[-1]
    pats = [ga.page_pattern("https://example.ru/a/"), ga.page_pattern("https://example.ru/b/")]
    assert api.gsc_pages("t", SITE, pats, "2026-11-01", "2026-11-28") == [("https://example.ru/a/", 5, 1)]
    body = seen[-1]
    assert body["dimensions"] == ["page"]  # только страница: поисковых фраз (query) не читаем
    assert body["dimensionFilterGroups"][0]["filters"][0]["expression"] == "|".join(pats)
    with pytest.raises(ga.ApiError):
        api.gsc_pages("t", SITE, ["a"], "2026-11-01", "2026-11-28")  # не шаблон page_pattern
    with pytest.raises(ga.ApiError):
        api.gsc_pages("t", SITE, pats * 13, "2026-11-01", "2026-11-28")  # больше PAGES_PER_CALL


def test_gsc_pages_rejects_negative_numbers():
    api = ga.GoogleApi(request=lambda *a, **k: {"rows": [{"keys": ["https://e.ru/a"], "impressions": -1, "clicks": 0}]})
    with pytest.raises(ga.ApiError):
        api.gsc_pages("t", SITE, [ga.page_pattern("https://e.ru/a")], "2026-11-01", "2026-11-02")


def test_metrika_landing_reads_only_start_url_with_organic_filter():
    seen = []
    answer = {"data": [{"dimensions": [{"name": "e.ru"}, {"name": "/a"}], "metrics": [3.0]},
                       {"dimensions": [{"name": "e.ru"}, {"name": None}], "metrics": [1.0]}],
              "total_rows": 2, "totals": [4.0], "sampled": False}

    def req(method, url, headers, body=None):
        seen.append((method, url, body))
        return 200, answer

    api = ya.YandexApi(request=req)
    got = api.metrika_landing("t", 1, ["ym:s:visits"], date(2026, 11, 1), date(2026, 11, 2))
    assert got["rows"] == [("https://e.ru/a", [3.0]), (None, [1.0])] and got["totals"] == [4.0]
    assert got["withheld"] is False
    method, url, body = seen[-1]
    assert method == "GET" and body is None
    q = parse_qs(urlsplit(url).query)
    assert q["dimensions"] == ["ym:s:startURLDomain,ym:s:startURLPath"] and q["filters"] == [ya.METRIKA_ORGANIC]
    assert q["accuracy"] == ["full"] and "searchPhrase" not in url
    assert q["sort"] == q["dimensions"]  # страницы отчета не меняют порядок строк (Issue #773)
    assert q["include_undefined"] == ["true"]  # визит без страницы входа остается в строках (Issue #875)
    full = {"data": [{"dimensions": [{"name": "https://e.ru/?p=1", "id": None}], "metrics": [3.0]}], "total_rows": 1,
            "totals": [9.0], "sampled": False, "contains_sensitive_data": True}
    got = ya.YandexApi(request=lambda *a, **k: (seen.append(a), (200, full))[1]).metrika_landing(
        "t", 1, ["ym:s:visits"], date(2026, 11, 1), date(2026, 11, 2), full_url=True)
    assert got["rows"] == [("https://e.ru/?p=1", [3.0])] and got["withheld"] is True
    assert parse_qs(urlsplit(seen[-1][1]).query)["dimensions"] == ["ym:s:startURL"]
    answer["data"][0]["metrics"] = [-1.0]  # отрицательное число: непонятный ответ
    with pytest.raises(ya.ApiError) as e:
        api.metrika_landing("t", 1, ["ym:s:visits"], date(2026, 11, 1), date(2026, 11, 2))
    assert e.value.code == "bad_response" and e.value.detail == "shape"
    with pytest.raises(ya.ApiError) as e:
        api.metrika_landing("t", 1, ["ym:s:visits"], date(2026, 11, 2), date(2026, 11, 1))
    assert e.value.code == "bad_period"


# ---- сбор ------------------------------------------------------------------------------------------------------

def test_collects_three_periods_with_site_totals_and_only_our_pages(web, db, gw, genv, ggw, fg, fm,  # noqa: F811
                                                                    started_on):
    cid, a, b = setup(web, db, ggw)
    started_on["day"] = TODAY - timedelta(days=40)
    fg.pages = {"https://example.ru/blog/a/": (300, 12), "https://example.ru/blog/a": (10, 1),
                "https://example.ru/blog/b/": (20, 0)}
    fm.goals = [7]
    db.get(Site, cid)  # noqa: B018
    site = db.scalar(select(Site).where(Site.client_id == cid))
    lead_goals.save(site, [7])
    site.lead_goals_counter = COUNTER
    db.commit()
    fm.rows = [("https://example.ru/blog/a/?utm_source=x", 30, {7: 2}), ("https://example.ru/blog/a", 5, {}),
               ("https://example.ru/price/", 101, {7: 9})]
    c = collect(cid, gw, fg, fm, ggw=ggw)
    assert c["ok"] == 7 and c["genai_ok"] == 1, c  # два источника по три периода и ответы ИИ за 28 дней
    assert c["google_ok"] == 3 and c["metrika_ok"] == 3, c  # по источникам: видно, что читался Google (Issue #875)
    body = view(db, cid)
    g, m = body["google_search"], body["metrika"]
    assert g["status"] == "ok" and g["values"] == {"impressions": 330, "clicks": 13}
    assert g["site"] == {"impressions": 1000, "clicks": 50} and g["share"] == {"impressions": 33.0, "clicks": 26.0}
    assert m["values"] == {"visits": 35, "leads": 2} and m["site"] == {"visits": 136, "leads": 11}
    assert m["share"] == {"visits": 25.7, "leads": 18.2}
    assert (g["from"], g["to"]) == ((LAST - timedelta(days=27)).isoformat(), LAST.isoformat())
    assert g["articles"] == 2 and g["stale"] is False
    top = body["top"]
    assert [t["publication_id"] for t in top] == [str(a), str(b)]  # заявки, затем визиты, затем клики
    assert top[0]["leads"] == 2 and top[0]["visits"] == 35 and top[0]["clicks"] == 13
    assert top[1]["visits"] == 0 and top[1]["impressions"] == 20
    assert view(db, cid, "start")["status"] == "ok"
    # второй прогон в тот же день: все снимки свежие, вызовов нет
    n, k = len(fg.calls), len(fm.calls)
    again = collect(cid, gw, fg, fm, ggw=ggw)
    assert again["fresh"] == 7 and (len(fg.calls), len(fm.calls)) == (n, k)
    assert again["google_fresh"] == 3 and again["metrika_fresh"] == 3, again


def test_google_addresses_with_www_and_labels_belong_to_the_article(web, db, gw, genv, ggw, fg, fm,  # noqa: F811
                                                                   started_on):
    """Issue #875: ресурс sc-domain отдает адрес с www и с ?srsltid=, а раньше в снимке стоял ноль."""
    cid, a, b = setup(web, db, ggw)
    fg.pages = {"https://www.example.ru/blog/a/": (300, 12), "https://www.example.ru/blog/a/?srsltid=Af": (7, 2),
                "https://example.ru/blog/a/#price": (3, 0), "https://example.ru/blog/a/?page=2": (90, 9),
                "https://example.ru/blog/": (500, 20)}
    collect(cid, gw, fg, fm, ggw=ggw)
    body = view(db, cid)
    assert body["google_search"]["values"] == {"impressions": 310, "clicks": 14}
    assert body["top"][0]["publication_id"] == str(a) and body["top"][0]["clicks"] == 14


def test_google_row_repeated_in_two_parts_is_counted_once(web, db, gw, genv, ggw, fg, fm, started_on,  # noqa: F811
                                                          monkeypatch):
    cid = gworld(web, db, ggw)
    for n in (12, 13):
        published(db, cid, "p%d" % n, TODAY - timedelta(days=60), url="https://example.ru/?p=%d" % n)
    monkeypatch.setattr(ga, "PAGES_PER_CALL", 1)
    fg.gsc_pages = lambda *a, **k: [("https://example.ru/?p=12", 10, 1), ("https://example.ru/?p=13", 20, 2)]
    collect(cid, gw, fg, fm, ggw=ggw)
    assert view(db, cid)["google_search"]["values"] == {"impressions": 30, "clicks": 3}


def test_google_snapshot_of_the_old_matching_is_reread(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    """Снимок с нулями, собранный до исправления, перечитывается сразу; снимок Метрики остается."""
    cid, a, b = setup(web, db, ggw)
    collect(cid, gw, fg, fm, ggw=ggw)
    for r in db.scalars(select(ArticleWindow).where(ArticleWindow.client_id == cid,
                                                    ArticleWindow.source == "google_search")):
        r.pages_fp = ac.fingerprint(article_results.site_pages(db, cid))  # отпечаток прежнего вида, без правила
    db.commit()
    assert view(db, cid)["google_search"]["stale"] is True
    fg.pages = {"https://www.example.ru/blog/a/": (300, 12)}
    asked = len(fm.calls)
    collect(cid, gw, fg, fm, ggw=ggw)
    assert view(db, cid)["google_search"]["values"]["impressions"] == 300 and len(fm.calls) == asked


def test_articles_outside_the_chosen_google_site_are_no_data_not_zero(web, db, gw, genv, ggw, fg, fm,  # noqa: F811
                                                                      started_on):
    cid = gworld(web, db, ggw)
    published(db, cid, "a", TODAY - timedelta(days=60), url="https://blog.other.ru/a/")
    collect(cid, gw, fg, fm, ggw=ggw)
    g = view(db, cid)["google_search"]
    assert g["status"] == "no_data" and g["reason"] == "other_site" and g["values"]["impressions"] is None
    published(db, cid, "b", TODAY - timedelta(days=60), url="https://example.ru/b/")
    fg.pages = {"https://example.ru/b/": (5, 1)}
    collect(cid, gw, fg, fm, ggw=ggw)
    assert view(db, cid)["google_search"]["values"] == {"impressions": 5, "clicks": 1}


def test_article_published_after_period_end_is_not_counted(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    late = published(db, cid, "late", LAST + timedelta(days=1), url="https://example.ru/blog/late/")
    fm.rows = [("https://example.ru/blog/late/", 50, {})]
    fg.pages = {"https://example.ru/blog/late/": (40, 4)}
    collect(cid, gw, fg, fm, ggw=ggw)
    body = view(db, cid)
    assert body["metrika"]["values"]["visits"] == 0 and body["metrika"]["articles"] == 2
    assert str(late) not in [t["publication_id"] for t in body["top"]]


def test_top_has_no_google_zero_for_article_outside_the_chosen_section(
        web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    """Issue #1823: выбран раздел /blog/, статья /news/ вне его: показов и кликов Google у нее нет, а не ноль."""
    cid, a, _ = setup(web, db, ggw)
    c = published(db, cid, "c", TODAY - timedelta(days=50), url="https://example.ru/news/c/")
    db.scalar(select(Site).where(Site.client_id == cid)).gsc_site_url = "https://example.ru/blog/"
    db.commit()
    fm.rows = [("https://example.ru/news/c/", 9, {}), ("https://example.ru/blog/a/", 3, {})]
    fg.pages = {"https://example.ru/blog/a/": (40, 4)}
    collect(cid, gw, fg, fm, ggw=ggw)
    top = {t["publication_id"]: (t["visits"], t["impressions"], t["clicks"]) for t in view(db, cid)["top"]}
    assert top == {str(c): (9, None, None), str(a): (3, 40, 4)}


def test_top_has_no_zero_for_article_whose_address_moved(web, db, genv, ggw):  # noqa: F811
    """Issue #1823: адрес перешел к новой статье: числа, которых у прежней нет, посчитаны у новой, это не ноль."""
    cid = gworld(web, db, ggw)
    old = published(db, cid, "old", LAST - timedelta(days=30), url="https://example.ru/blog/a/")
    new = published(db, cid, "new", LAST - timedelta(days=5), url="https://www.example.ru/blog/a")
    pages = article_results.site_pages(db, cid)
    google = [SimpleNamespace(publication_id=new, impressions=7, clicks=1)]
    visits = [SimpleNamespace(publication_id=old, visits=4, leads=0)]
    top = {t["publication_id"]: t for t in ac._top(db, cid, pages, google, visits, True, SITE, LAST)}
    assert (top[str(old)]["visits"], top[str(old)]["clicks"], top[str(old)]["impressions"]) == (4, None, None)
    assert (top[str(new)]["visits"], top[str(new)]["clicks"]) == (0, 1)


def test_top_of_moved_address_with_google_at_the_old_article(web, db, genv, ggw):  # noqa: F811
    """Зеркальный случай: клики у прежней статьи, визиты уже у новой. До перехода адреса ноль остается нулем."""
    cid = gworld(web, db, ggw)
    old = published(db, cid, "old", LAST - timedelta(days=30), url="https://example.ru/blog/a/")
    new = published(db, cid, "new", LAST - timedelta(days=5), url="https://www.example.ru/blog/a")
    pages = article_results.site_pages(db, cid)
    google = [SimpleNamespace(publication_id=old, impressions=7, clicks=1)]
    visits = [SimpleNamespace(publication_id=new, visits=4, leads=0)]

    def top(last):
        return {t["publication_id"]: t for t in ac._top(db, cid, pages, google, visits, True, SITE, last)}

    got = top(LAST)
    assert (got[str(old)]["visits"], got[str(old)]["leads"], got[str(old)]["clicks"]) == (None, None, 1)
    assert (got[str(new)]["visits"], got[str(new)]["clicks"]) == (4, 0)
    assert top(LAST - timedelta(days=10))[str(old)]["visits"] == 0


def test_article_without_pretty_url_does_not_take_home_page_visits(web, db, gw, genv, ggw, fg, fm,  # noqa: F811
                                                                   started_on):
    """WordPress без ЧПУ: адрес статьи /?p=123. Визиты главной, /?utm_... и другой статьи /?p=456 ей не достаются;
    метки рядом с ?p=123 не мешают совпадению."""
    cid = gworld(web, db, ggw)
    p123 = published(db, cid, "p123", TODAY - timedelta(days=60), url="https://example.ru/?p=123")
    p456 = published(db, cid, "p456", TODAY - timedelta(days=60), url="https://example.ru/?p=456")
    fm.rows = [("https://example.ru/", 900, {}), ("https://example.ru/?utm_source=google", 50, {}),
               ("https://example.ru/?p=456", 7, {}), ("https://example.ru/blog/a/", 3, {}),
               ("https://www.example.ru/?utm_source=yandex&p=123", 2, {}), ("https://example.ru/?p=123", 1, {})]
    collect(cid, gw, fg, fm, ggw=ggw)
    body = view(db, cid)
    m = body["metrika"]
    assert m["values"]["visits"] == 10 and m["site"]["visits"] == 963 and m["articles"] == 2
    visits = {t["publication_id"]: t["visits"] for t in body["top"]}
    assert visits == {str(p456): 7, str(p123): 3}


def test_new_article_or_next_day_rebuilds_snapshot(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    collect(cid, gw, fg, fm, ggw=ggw)
    published(db, cid, "c", TODAY - timedelta(days=5), url="https://example.ru/blog/c/")
    assert view(db, cid)["metrika"]["stale"] is True  # набор статей другой: снимок помечен
    c = collect(cid, gw, fg, fm, ggw=ggw)
    assert c["ok"] == 5 and view(db, cid)["metrika"]["articles"] == 3
    c = collect(cid, gw, fg, fm, today=TODAY + timedelta(days=1), ggw=ggw)
    assert c["ok"] == 5  # следующий день: периоды сдвинулись


def test_incomplete_metrika_report_is_failure_and_keeps_previous_snapshot(web, db, gw, genv, ggw, fg, fm,  # noqa: F811
                                                                          started_on):
    cid, a, b = setup(web, db, ggw)
    fm.rows = [("https://example.ru/blog/a/", 10, {})]
    collect(cid, gw, fg, fm, ggw=ggw)
    before = view(db, cid)["metrika"]
    fm.totals = [1.0]  # строк больше итога: отчет себе противоречит
    c = collect(cid, gw, fg, fm, today=TODAY + timedelta(days=1), ggw=ggw)
    assert c["failed_bad_response"] == 2 and c["metrika_why_totals_more"] == 2, c
    after = view(db, cid)["metrika"]
    assert after["status"] == "ok" and after["values"] == before["values"] and after["last_error"] == "bad_response"
    assert after["to"] == before["to"]  # прежний снимок со своими датами
    fm.totals, fm.sampled = None, True
    assert collect(cid, gw, fg, fm, today=TODAY + timedelta(days=2), ggw=ggw)["fresh"] >= 2  # MIN_GAP после сбоя
    age_failures(db, cid)
    c = collect(cid, gw, fg, fm, today=TODAY + timedelta(days=2), ggw=ggw)
    assert c["failed_sampled"] == 2


@pytest.mark.parametrize("totals,rows,why", [
    ([1.0], [("https://example.ru/blog/a/", 10, {})], "totals_more"),
    ([10.5], [("https://example.ru/blog/a/", 10, {})], "fraction"),
    ([10.0], [("https://example.ru/blog/a/", -10, {})], "negative"),
])
def test_refused_metrika_report_says_why(web, db, gw, genv, ggw, fg, fm, started_on, totals, rows,  # noqa: F811
                                         why):
    cid, a, b = setup(web, db, ggw)
    fm.totals, fm.rows = totals, rows
    c = collect(cid, gw, fg, fm, ggw=ggw)
    assert c["metrika_why_" + why] == 2 and c["metrika_failed_bad_response"] == 2, c
    assert view(db, cid)["metrika"]["last_error"] == "bad_response"  # в базу и на экран без подробности


def test_refused_request_says_why_and_unknown_detail_stays_out(web, db, gw, genv, ggw, fg, fm,  # noqa: F811
                                                                started_on):
    cid, a, b = setup(web, db, ggw)
    fm.errors = [ya.ApiError("bad_response", detail="http_bad_request"),
                 ya.ApiError("bad_response", detail="https://example.ru/blog/a/")]
    c = collect(cid, gw, fg, fm, ggw=ggw)
    assert c["metrika_why_http_bad_request"] == 1 and c["metrika_failed_bad_response"] == 2, c
    assert all(re.fullmatch(r"[a-z_]{1,40}", k) for k in c), c


def test_unclear_goals_answer_is_told_apart_from_the_report(web, db, gw, genv, ggw, fg, fm,  # noqa: F811
                                                            started_on, monkeypatch):
    cid, a, b = setup(web, db, ggw)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    lead_goals.save(site, [7])
    site.lead_goals_counter = COUNTER
    db.commit()

    def unclear(*args):
        raise ya.ApiError("bad_response")

    monkeypatch.setattr(fm, "metrika_goals", unclear)
    c = collect(cid, gw, fg, fm, ggw=ggw)
    assert c["metrika_why_goals"] == 2 and c["metrika_failed_bad_response"] == 2 and not fm.calls, c

    def limited(*args):
        raise ya.ApiError("rate_limited")

    monkeypatch.setattr(fm, "metrika_goals", limited)
    age_failures(db, cid)
    c = collect(cid, gw, fg, fm, ggw=ggw)
    assert c["metrika_failed_rate_limited"] == 1 and not c["metrika_why_goals"], c  # другой отказ остается собой


def test_too_many_report_pages_is_failure(web, db, gw, genv, ggw, fg, fm, started_on, monkeypatch):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    monkeypatch.setattr(ac, "MAX_REPORT_PAGES", 2)
    fm.page_size = 1
    fm.rows = [("https://example.ru/x%d/" % i, 1, {}) for i in range(3)]
    c = collect(cid, gw, fg, fm, ggw=ggw)
    assert c["failed_too_many_rows"] == 2
    assert view(db, cid)["metrika"]["status"] == "error"
    fm.rows = fm.rows[:2]  # ровно две страницы: принимается
    age_failures(db, cid)
    c = collect(cid, gw, fg, fm, today=TODAY + timedelta(days=1), ggw=ggw)
    assert c["ok"] >= 2 and view(db, cid)["metrika"]["site"]["visits"] == 2


def test_google_rate_limit_stops_google_periods_metrika_goes_on(web, db, gw, genv, ggw, fg, fm,  # noqa: F811
                                                                started_on):
    cid, a, b = setup(web, db, ggw)
    fg.errors = [ga.ApiError("rate_limited")]
    c = collect(cid, gw, fg, fm, ggw=ggw)
    assert c["failed_rate_limited"] == 1 and c["ok"] == 2  # Метрика: 28 и 90 (даты начала нет)
    assert c["google_failed_rate_limited"] == 1 and c["metrika_ok"] == 2 and not c["google_ok"], c
    assert view(db, cid)["google_search"]["status"] == "error"
    # сразу повтор: после сбоя MIN_GAP не бьем в тот же отказ
    c = collect(cid, gw, fg, fm, ggw=ggw)
    assert c["fresh"] == 4 and c["genai_last_failed"] == 1  # отказ записан и у ответов ИИ
    assert c["google_last_failed"] == 1 and c["metrika_fresh"] == 2, c  # сбой не выдается за свежий снимок


def test_every_counter_name_passes_the_server_white_list(web, db, gw, genv, ggw, fg, fm, started_on,  # noqa: F811
                                                         monkeypatch):
    """echo-ctl token-health-run печатает строку итога, только если все коды из строчных латинских букв и
    подчеркиваний: один код с заглавной (имя класса отказа) спрятал бы всю строку (Issue #875)."""
    cid, a, b = setup(web, db, ggw)

    def refused(*a, **k):
        raise ac.conns.TemporaryError("временный отказ")

    monkeypatch.setattr(ac, "client_token", refused)
    c = collect(cid, gw, fg, fm, ggw=ggw)
    assert c["skipped_temporaryerror"] == 2, c  # оба источника
    assert c["google_skipped_temporaryerror"] == 1 and c["metrika_skipped_temporaryerror"] == 1, c
    assert all(re.fullmatch(r"[a-z_]{1,40}", k) for k in c), c


def test_our_error_counts_as_failure(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fm.errors = [ya.ApiError("bad_metric")]
    c = collect(cid, gw, fg, fm, ggw=ggw)
    assert c["error"] == 1 and ac.failed(c)
    assert not ac.failed(Counter(failed_rate_limited=3))


def test_no_rows_for_site_is_no_data_not_zero(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fg.site = None
    collect(cid, gw, fg, fm, ggw=ggw)
    g = view(db, cid)["google_search"]
    assert g["status"] == "ok" and g["values"] == {"impressions": None, "clicks": None}
    assert g["share"] == {"impressions": None, "clicks": None}


def test_leads_not_chosen_or_changed_are_not_shown(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fm.rows = [("https://example.ru/blog/a/", 10, {})]
    collect(cid, gw, fg, fm, ggw=ggw)
    m = view(db, cid)["metrika"]
    assert m["values"]["leads"] is None and m["leads_reason"] == "not_chosen" and m["values"]["visits"] == 10
    site = db.scalar(select(Site).where(Site.client_id == cid))
    lead_goals.save(site, [7])
    site.lead_goals_counter = COUNTER
    db.commit()
    m = view(db, cid)["metrika"]
    assert m["values"]["leads"] is None and m["leads_reason"] == "no_data"  # снимок по прежнему набору целей
    fm.goals = [7]
    fm.rows = [("https://example.ru/blog/a/", 10, {7: 3})]
    assert collect(cid, gw, fg, fm, ggw=ggw)["ok"] == 2  # набор целей сменился: снимок пересобран
    assert view(db, cid)["metrika"]["values"]["leads"] == 3


def test_google_disconnect_erases_google_snapshots(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fg.pages = {"https://example.ru/blog/a/": (5, 1)}
    collect(cid, gw, fg, fm, ggw=ggw)
    conns.revoke(db, cid, conns.GOOGLE)
    assert db.scalar(select(func.count()).select_from(ArticleWindow)
                     .where(ArticleWindow.source == "google_search")) == 0
    assert db.scalar(select(func.count()).select_from(ArticleWindowPage)
                     .where(ArticleWindowPage.source == "google_search")) == 0
    assert db.scalar(select(func.count()).select_from(ArticleWindow).where(ArticleWindow.source == "metrika")) == 2
    assert view(db, cid)["google_search"]["reason"] == "not_connected"


def test_counter_change_hides_old_snapshot(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fm.rows = [("https://example.ru/blog/a/", 10, {})]
    collect(cid, gw, fg, fm, ggw=ggw)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.metrika_counter_id = 555
    db.commit()
    m = view(db, cid)["metrika"]
    assert m["status"] == "no_data" and m["values"]["visits"] is None and m["reason"] == "not_collected_yet"


def test_support_mode_hides_google_numbers_and_from_top(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fg.pages = {"https://example.ru/blog/b/": (500, 40)}
    fm.rows = [("https://example.ru/blog/a/", 3, {})]
    collect(cid, gw, fg, fm, ggw=ggw)
    body = view(db, cid, hide=True)
    assert body["google_search"]["reason"] == "support_hidden"
    assert body["google_search"]["values"] == {"impressions": None, "clicks": None}
    assert all(t["clicks"] is None and t["impressions"] is None for t in body["top"])
    assert [t["publication_id"] for t in body["top"]] == [str(a)]


def test_no_articles_and_no_start(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid = gworld(web, db, ggw)
    assert collect(cid, gw, fg, fm, ggw=ggw)["nothing_to_do"] == 1 and not fg.calls and not fm.calls
    assert view(db, cid)["reason"] == "no_articles"
    published(db, cid, "a", TODAY - timedelta(days=60), url="https://example.ru/blog/a/")
    assert view(db, cid, "start")["reason"] == "start_unknown"
    with pytest.raises(ac.PeriodError):
        view(db, cid, "7")


def test_service_hold_skips_client(web, db, gw, genv, ggw, fg, fm, started_on, monkeypatch):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    monkeypatch.setattr("echo_api.service_hold.held_in", lambda *a, **k: True)
    assert collect(cid, gw, fg, fm, ggw=ggw)["service_hold"] == 1 and not fm.calls


def test_route_and_isolation(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fm.rows = [("https://example.ru/blog/a/", 4, {})]
    collect(cid, gw, fg, fm, ggw=ggw)
    r = web.get("/api/site/articles-contribution", params={"period": "28"}, headers=H)
    assert r.status_code == 200 and r.json()["metrika"]["values"]["visits"] == 4
    assert web.get("/api/site/articles-contribution", params={"period": "x"}, headers=H).status_code == 422
    # другой клиент с тем же счетчиком, сайтом Search Console и адресом статьи снимков первого не видит
    from test_metrika_collect import make_client
    other = make_client(db, n=9, counter=COUNTER, url="https://example.ru", gsc_site_url=SITE)
    published(db, other, "a2", TODAY - timedelta(days=60), url="https://example.ru/blog/a/")
    body = ac.view(db, other, "28", today=TODAY)
    assert body["metrika"]["reason"] == "not_collected_yet" and body["metrika"]["values"]["visits"] is None
    assert body["top"] == []
    fm.rows = [("https://example.ru/blog/a/", 9, {})]
    assert collect(other, gw, fg, fm, ggw=None)["ok"] == 2  # у другого клиента нет Google: только Метрика
    db.expire_all()
    assert ac.view(db, other, "28", today=TODAY)["metrika"]["values"]["visits"] == 9
    assert ac.view(db, cid, "28", today=TODAY)["metrika"]["values"]["visits"] == 4  # первый не изменился


def test_token_health_runs_contribution_and_alerts_only_on_our_failure(monkeypatch):
    from echo_api import article_results, google_metrics, metrika_collect, token_health, webmaster_collect
    monkeypatch.setattr("echo_api.database.session_factory", lambda: None)
    monkeypatch.setattr("echo_api.threads_access.daily", lambda *a, **k: Counter())  # профили Threads (#1133)
    monkeypatch.setattr(token_health, "run", lambda *a, **k: Counter(ok=1))
    order = []
    for mod, mark in ((google_metrics, "g"), (metrika_collect, "m"), (webmaster_collect, "w"), (article_results, "a"),
                      (metric_days, "d")):
        monkeypatch.setattr(mod, "run", lambda *a, _m=mark, **k: order.append(_m) or Counter())
    monkeypatch.setattr("echo_api.index_gate.run", lambda *a, **k: Counter())
    monkeypatch.setattr("echo_api.repo_health.run", lambda *a, **k: Counter())  # доступы к репозиторию (#824)
    monkeypatch.setattr("echo_api.article_reading.run", lambda *a, **k: Counter())  # чтение статей (#858)
    monkeypatch.setattr("echo_api.post_results.run", lambda *a, **k: Counter())  # отклик постов (#1131)
    monkeypatch.setattr("echo_api.page_watch.run", lambda *a, **k: Counter())  # проверка страниц (1344)
    monkeypatch.setattr("echo_api.search_problems.run", lambda *a, **k: Counter())  # причины поиска (355)
    monkeypatch.setattr("echo_api.page_check.run", lambda *a, **k: Counter())  # своя проверка страниц (1768)
    monkeypatch.setattr("echo_api.fresh_numbers.run", lambda *a, **k: Counter())  # оперативные числа (937)
    monkeypatch.setattr(ac, "run", lambda *a, **k: order.append("c") or Counter(ok=2, failed_rate_limited=1))
    sent = []
    monkeypatch.setattr(token_health.alerts, "send", lambda m: sent.append(m) or True)
    assert token_health.main() == 0 and sorted(order) == list("acdgmw") and sent == []  # лимит сервиса не сбой
    monkeypatch.setattr(ac, "run", lambda *a, **k: Counter(error=1))
    assert token_health.main() == 1 and len(sent) == 1 and "вклад статей" in sent[0]
    monkeypatch.setattr(ac, "run", lambda *a, **k: 1 / 0)
    assert token_health.main() == 1 and len(sent) == 2


def test_support_response_does_not_depend_on_google_snapshot(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    from echo_api import article_days

    cid, a, b = setup(web, db, ggw)
    fg.pages = {"https://example.ru/blog/b/": (500, 40)}
    fm.rows = [("https://example.ru/blog/a/", 3, {})]
    collect(cid, gw, fg, fm, ggw=ggw)
    body = view(db, cid, hide=True)
    assert body["google_search"] == ac.hidden_google()
    assert all(t["clicks"] is None and t["impressions"] is None for t in body["top"])
    assert body["metrika"]["values"]["visits"] == 3
    custom = article_days.view(db, cid, LAST - timedelta(days=2), LAST, hide_google=True)
    assert custom["google_search"] == dict(ac.hidden_google(), days_missing=None)
    conns.revoke(db, cid, conns.GOOGLE)
    assert view(db, cid, hide=True)["google_search"] == body["google_search"]
    second = article_days.view(db, cid, LAST - timedelta(days=2), LAST, hide_google=True)
    assert second["google_search"] == custom["google_search"]


# ---- Метрика не назвала часть страниц (Issue #1926) ---------------------------------------------------------------

def test_unnamed_pages_keep_numbers_but_never_become_zero(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fm.rows, fm.totals, fm.withheld = [("https://example.ru/blog/a/", 12, {}), ("https://example.ru/", 20, {}),
                                       (None, 3, {})], [40.0], True
    c = collect(cid, gw, fg, fm, ggw=ggw)
    assert c["metrika_ok"] == 2 and c["metrika_unnamed"] == 2 and c["metrika_unnamed_withheld"] == 2, c
    assert c["metrika_unnamed_blank_row"] == 2 and not c["metrika_unnamed_no_rows"], c
    assert all(re.fullmatch(r"[a-z_]{1,40}", k) for k in c), c
    body = view(db, cid)
    m = body["metrika"]
    assert m["site"]["visits"] == 40 and m["values"]["visits"] == 12 and m["share"]["visits"] == 30.0
    assert m["unnamed"] == {"visits": 8, "leads": 0}  # 5 нет в строках, 3 пришли строкой без адреса
    other = [t["visits"] for t in body["top"] if t["publication_id"] == str(b)]
    assert other in ([], [None])  # у второй статьи строки нет: не ноль


def test_all_pages_unnamed_is_no_data_not_zero(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fm.rows, fm.totals = [], [7.0]
    c = collect(cid, gw, fg, fm, ggw=ggw)
    assert c["metrika_ok"] == 2 and c["metrika_unnamed_no_rows"] == 2 and not c["metrika_unnamed_withheld"], c
    m = view(db, cid)["metrika"]
    assert m["status"] == "ok" and m["site"]["visits"] == 7
    assert m["values"]["visits"] is None and m["share"]["visits"] is None and m["unnamed"]["visits"] == 7


def test_complete_report_still_gives_exact_zero(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fm.rows = [("https://example.ru/", 20, {})]
    c = collect(cid, gw, fg, fm, ggw=ggw)
    assert c["metrika_ok"] == 2 and not c["metrika_unnamed"], c
    m = view(db, cid)["metrika"]
    assert m["values"]["visits"] == 0 and m["unnamed"] == {"visits": 0, "leads": 0}


def test_unnamed_leads_are_kept_apart_from_visits(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fm.goals = [7]
    site = db.scalar(select(Site).where(Site.client_id == cid))
    lead_goals.save(site, [7])
    site.lead_goals_counter = COUNTER
    db.commit()
    fm.rows, fm.totals = [("https://example.ru/blog/a/", 12, {})], [20.0, 0.0]
    collect(cid, gw, fg, fm, ggw=ggw)
    m = view(db, cid)["metrika"]
    assert m["values"] == {"visits": 12, "leads": 0} and m["unnamed"] == {"visits": 8, "leads": 0}  # заявок не было
    fm.totals = [20.0, 2.0]
    collect(cid, gw, fg, fm, today=TODAY + timedelta(days=1), ggw=ggw)
    body = view(db, cid)
    m = body["metrika"]
    assert m["values"] == {"visits": 12, "leads": None} and m["unnamed"]["leads"] == 2
    assert [(t["visits"], t["leads"]) for t in body["top"] if t["publication_id"] == str(a)] == [(12, None)]
    # карточка статьи и «Чтение»: остаток виден экрану, а ноль при нем неизвестен
    block = article_card.build(db, cid, db.get(Publication, a).article_id, hide_google=False,
                               today=TODAY)["periods"]["28"]["metrika"]
    assert block["unnamed"] == {"visits": 8, "leads": 2}
    pages = [(a, "https://example.ru/blog/a/", TODAY - timedelta(days=60)),
             (b, "https://example.ru/blog/b/", TODAY - timedelta(days=10))]
    db.refresh(site)
    got = {pid: article_reading.goals(db, cid, pid, day, site, pages)["periods"]["28"] for pid, _url, day in pages}
    assert {pid: (p["status"], p["visits"], p["leads"], p["unnamed"]) for pid, p in got.items()} == {
        a: ("ok", 12, None, {"visits": 8, "leads": 2}), b: ("ok", None, None, {"visits": 8, "leads": 2})}


def test_hiding_named_on_the_first_report_page_is_not_lost():
    """Признак скрытия стоит на первой странице отчета, на последней его нет: это скрытие, а не обрыв."""
    fm, day = FakeMetrika(), date(2026, 12, 1)
    fm.page_size, fm.totals, fm.total_rows = 1, [40.0], 3
    fm.rows = [("https://example.ru/blog/a/", 12, {}), ("https://example.ru/", 20, {})]
    real = fm.metrika_landing
    fm.metrika_landing = lambda *a, **kw: dict(real(*a, **kw), withheld=len(fm.calls) == 1)
    got = ac.fetch_metrika(fm, "t", 1, [("pid", "https://example.ru/blog/a/", day)], day, day, [], ac.Budget(60, None))
    assert got["rest"]["visits"] == 8 and "unnamed_withheld" in got["notes"]


def test_failure_of_another_counter_erases_the_old_remainder(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fm.rows, fm.totals = [("https://example.ru/blog/a/", 12, {})], [20.0]
    collect(cid, gw, fg, fm, ggw=ggw)
    row = db.scalar(select(ArticleWindow).where(ArticleWindow.client_id == cid, ArticleWindow.source == "metrika",
                                                ArticleWindow.period == "28"))
    assert row.site_visits_rest == 8
    row.site_leads_rest = 2
    ac.record_failure(db, cid, "metrika", "28", "555", "unavailable", row.attempted_at)
    db.commit()
    db.expire_all()
    assert (row.site_visits, row.site_visits_rest, row.site_leads_rest) == (None, None, None)


def test_article_with_query_address_asks_for_full_url():
    fm = FakeMetrika()
    day, budget = date(2026, 12, 1), ac.Budget(60, None)
    for url, full in (("https://example.ru/?p=5", True), ("https://example.ru/blog/a/", False)):
        fm.rows = [(url, 4, {})]
        got = ac.fetch_metrika(fm, "t", 1, [("pid", url, day)], day, day, [], budget)
        assert fm.full_url is full and got["pages"] == {"pid": (4, None)} and got["rest"]["visits"] == 0


def test_cut_report_is_refused_unless_metrika_says_it_hides(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fm.rows, fm.totals, fm.total_rows = [("https://example.ru/blog/a/", 12, {})], [40.0], 3
    c = collect(cid, gw, fg, fm, ggw=ggw)
    assert c["metrika_why_rows_short"] == 2 and not c["metrika_ok"], c
    fm.withheld = True
    age_failures(db, cid)
    assert collect(cid, gw, fg, fm, ggw=ggw)["metrika_ok"] == 2
    fm.rows, fm.totals, fm.total_rows = [], [None], 0  # скрыто все, и итога нет: это не ноль визитов
    c = collect(cid, gw, fg, fm, today=TODAY + timedelta(days=1), ggw=ggw)
    assert c["metrika_why_no_totals"] == 2, c
