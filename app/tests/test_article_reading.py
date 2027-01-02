"""Чтение статей читателями (Issue #858): недельные агрегаты контентной аналитики Метрики по адресам наших статей,
серии разметки, доли с основанием, ответы GET /api/site/articles/{id}/reading и GET /api/site/articles-reading.
Метрика не вызывается: API подменен."""
import uuid
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pytest
from helpers import ORIGIN
from sqlalchemy import func, select
from test_article_results import published
from test_google_metrics import genv, ggw  # noqa: F401  (фикстуры)
from test_google_metrics import world as gworld
from test_metrika_collect import make_client

from echo_api import article_contribution as ac
from echo_api import article_reading as ar
from echo_api import connections as conns
from echo_api import counter_reading
from echo_api import yandex_api as ya
from echo_api.collect_budget import Budget
from echo_api.database import session_factory
from echo_api.models import (
    ArticleReadingPage,
    ArticleReadingWeek,
    ArticleWindow,
    ArticleWindowPage,
    ClientBlog,
    Site,
)

TODAY = date(2026, 12, 30)  # среда: закрытые недели заканчиваются воскресеньем 27.12 минус LAG, то есть неделей 21.12
W1 = date(2026, 12, 21)  # последняя закрытая неделя (echo_v2)
W0 = date(2026, 12, 14)  # неделя выката решения 868 (18.12): разметка mixed
WM1 = date(2026, 12, 7)  # до выката (echo_v1)
H = {"Origin": ORIGIN}
COUNTER = 114964106
METRIC_KEY = {"ym:s:publisherviews": "views", "ym:s:publisherViewsFullScroll": "scroll",
              "ym:s:publisherViewsFullRead": "read", "ym:s:sumPublisherArticleInvolvedTimeSeconds": "seconds",
              "ym:s:publisherusers": "users", "ym:s:publisherArticleUsersRecircled": "moved"}


class FakeReading:
    """metrika_counter_settings и metrika_reading по словарю «начало недели -> {адрес: {показатель: число}}»; ошибки
    по группам отчетов (core, time, recirc) из очереди."""

    def __init__(self):
        self.data = {}
        self.sampled = False
        self.settings = {"tz": "Europe/Moscow", "publisher": True}
        self.calls, self.errors, self.page_size = [], {}, 10_000
        self.reading_on = True

    def metrika_reading_on(self, token, counter_id, date_from, date_to):
        self.calls.append(("on", date_from, date_to))
        if isinstance(self.reading_on, Exception):
            raise self.reading_on
        return self.reading_on

    def metrika_reading_settings(self, token, counter_id):
        return {"counter": {"id": counter_id}, "on": self.reading_on is True, "schema": "json_ld",
                "options": ["json_ld"]}

    def metrika_counter_settings(self, token, counter_id):
        self.calls.append(("settings",))
        err = self.errors.get("settings")
        if err:
            raise err.pop(0)
        return self.settings

    def metrika_reading(self, token, counter_id, metrics, date_from, date_to, host, offset=1):
        group = "core" if "ym:s:publisherViewsFullScroll" in metrics else (
            "time" if "ym:s:sumPublisherArticleInvolvedTimeSeconds" in metrics else "recirc")
        self.calls.append((group, date_from, date_to, host, offset))
        err = self.errors.get(group)
        if err:
            raise err.pop(0)
        week = self.data.get(date_from, {})
        rows = [(u, [float(d.get(METRIC_KEY[m], 0)) for m in metrics]) for u, d in sorted(week.items()) if host in u]
        return {"rows": rows[offset - 1:offset - 1 + self.page_size], "total_rows": len(rows), "rounded": False,
                "sampled": self.sampled}

    def forget_tokens(self):
        return None


@pytest.fixture(autouse=True)
def article_page(monkeypatch):
    """Страницы статей вне нашего блога размечены JSON-LD; в сеть тесты не ходят."""
    monkeypatch.setattr(counter_reading, "_kinds", lambda *a: ("json_ld",))


@pytest.fixture
def fr():
    return FakeReading()


def setup(db, n=1, url="https://example.ru", counter=COUNTER):
    cid = make_client(db, n=n, counter=counter, url=url)
    a = published(db, cid, "a%d" % n, date(2026, 12, 8), url=url + "/blog/a/")  # три закрытые недели
    b = published(db, cid, "b%d" % n, date(2026, 12, 17), url=url + "/blog/b/")
    return cid, a, b


def site_of(db, cid):
    return db.scalar(select(Site).where(Site.client_id == cid))


def collect(cid, gw, fr, today=TODAY, budget=None):
    return ar.collect_client(session_factory(), cid, (gw, fr), budget or Budget(240), today)


def weeks_of(db, cid):
    db.expire_all()
    return {w.week_start: w for w in db.scalars(select(ArticleReadingWeek).where(ArticleReadingWeek.client_id == cid))}


def pages_of(db, cid, week):
    db.expire_all()
    return {p.publication_id: p for p in db.scalars(select(ArticleReadingPage).where(
        ArticleReadingPage.client_id == cid, ArticleReadingPage.week_start == week))}


def age(db, cid, days=1):
    """Сдвинуть попытки на дни назад: MIN_GAP прошел."""
    for r in db.scalars(select(ArticleReadingWeek).where(ArticleReadingWeek.client_id == cid)):
        r.attempted_at = r.attempted_at - timedelta(days=days)
        if r.fetched_at is not None:
            r.fetched_at = r.fetched_at - timedelta(days=days)
    db.commit()


def card(db, cid, pid, weeks=12):
    db.expire_all()
    return ar.card(db, cid, pid, weeks, today=TODAY)


# ---- правила -----------------------------------------------------------------------------------------------------

def test_closed_weeks_skip_the_unfinished_week():
    assert ar.closed_weeks(TODAY, 3) == [WM1, W0, W1]
    # воскресенье 27.12 минус LAG: сегодня 30.12 закрыта неделя до 27.12, 31.12 еще нет: LAG_DAYS 3
    assert ar.closed_weeks(date(2026, 12, 29), 1) == [W0]  # 29.12 - 3 = 26.12 (суббота): неделя 21.12 еще идет
    assert ar.closed_weeks(date(2026, 12, 30), 1) == [W1]


def test_markup_series_around_the_deploy_of_868():
    assert ar.markup_of(True, WM1) == "echo_v1"
    assert ar.markup_of(True, W0) == "mixed"  # неделя 14-20.12 содержит день выката 18.12
    assert ar.markup_of(True, W1) == "echo_v2"
    assert ar.markup_of(False, W1) == ar.markup_of(False, WM1) == "external"


def test_shares_example_100_40_20_and_basis():
    s = ar.shares(100, 40, 20, 3000)
    assert s["scrolled_of_views"]["percent"] == 40.0 and s["scrolled_of_views"]["basis"] == "от всех просмотров"
    assert s["read_of_scrolled"]["percent"] == 50.0
    assert s["read_of_scrolled"]["label"] == "Дочитали 50% из долиставших до конца"
    assert s["read_of_scrolled"]["base"] == 40 and s["read_of_scrolled"]["basis"] == "из долиставших до конца"
    assert s["read_of_views"]["percent"] == 20.0
    assert s["read_of_views"]["label"] == "Дочитали 20% от всех просмотров"
    assert s["scrolled_of_views"]["label"] == "Долистали до конца 40% от всех просмотров"
    assert s["seconds_per_view"]["value"] == 30.0
    assert "не среднее время Метрики" in s["seconds_per_view"]["basis"]


def test_shares_rounding_zero_and_small_base():
    assert ar.percent(5, 80) == 6.3  # 6,25 округляется вверх до 0,1 пункта (половина вверх), не до 6,2
    assert ar.percent(1, 3) == 33.3 and ar.percent(2, 3) == 66.7
    assert ar.shares(200, 80, 25, None)["read_of_scrolled"]["label"] == "Дочитали 31,3% из долиставших до конца"
    s = ar.shares(100, 29, 20, 100)  # доскроллов 29 < MIN_BASE: дочтения среди долиставших не показываем
    assert s["read_of_scrolled"]["percent"] is None and s["read_of_scrolled"]["reason"] == "small_base"
    assert s["read_of_views"]["percent"] == 20.0
    s = ar.shares(10, 5, 2, 50)
    assert all(s[k]["percent"] is None and s[k]["reason"] == "small_base" for k in
               ("scrolled_of_views", "read_of_scrolled", "read_of_views"))
    assert s["seconds_per_view"]["value"] is None and s["seconds_per_view"]["reason"] == "small_base"
    s = ar.shares(0, 0, 0, 0)
    assert s["scrolled_of_views"]["reason"] == "zero" and s["scrolled_of_views"]["percent"] is None
    s = ar.shares(None, None, None, None)
    assert s["read_of_views"]["reason"] == "no_data" and s["seconds_per_view"]["reason"] == "no_data"
    assert ar.recirculation(200, 50)["label"] == "Перешли к другим материалам 25% читателей статьи"
    assert ar.recirculation(None, None)["reason"] == "no_data"


# ---- Метрика: запрос и разбор ответа -----------------------------------------------------------------------------

ANSWER = {"data": [{"dimensions": [{"name": "https://e.ru/blog/a/#echo_article", "id": None}],
                    "metrics": [100.0, 40.0, 20.0]}],
          "total_rows": 1, "sampled": False, "total_rows_rounded": False,
          "query": {"metrics": ["ym:s:publisherviews", "ym:s:publisherViewsFullScroll", "ym:s:publisherViewsFullRead"]}}
METRICS = ar.CORE


def api_with(answer):
    seen = []

    def req(method, url, headers, body=None):
        seen.append((method, url, body))
        return 200, answer

    return ya.YandexApi(request=req), seen


def test_metrika_reading_asks_only_the_closed_set():
    api, seen = api_with(dict(ANSWER))
    got = api.metrika_reading("t", 1, METRICS, date(2026, 12, 14), date(2026, 12, 20), "e.ru")
    assert got["rows"] == [("https://e.ru/blog/a/#echo_article", [100.0, 40.0, 20.0])]
    assert got["total_rows"] == 1 and got["sampled"] is False and got["rounded"] is False
    method, url, body = seen[-1]
    assert method == "GET" and body is None
    q = parse_qs(urlsplit(url).query)
    assert q["dimensions"] == ["ym:s:publisherArticleURL"] and q["accuracy"] == ["full"]
    assert q["filters"] == ["ym:s:publisherArticleURL=@'e.ru'"] and q["sort"] == ["ym:s:publisherArticleURL"]
    assert q["offset"] == ["1"] and q["metrics"] == [",".join(METRICS)]
    assert "searchPhrase" not in url and "ym:s:client" not in url  # ни фраз, ни посетителей по одному


@pytest.mark.parametrize("kwargs,code", [
    ({"metrics": ("ym:s:visits",)}, "bad_metric"),
    ({"metrics": ("ym:s:publisherviews", "ym:s:publisherviews")}, "bad_metric"),
    ({"metrics": ()}, "bad_metric"),
    ({"host": "e.ru' OR 1=1"}, "bad_filter"),
    ({"host": ""}, "bad_filter"),
    ({"host": "E.RU"}, "bad_filter"),
    ({"date_from": date(2026, 12, 20), "date_to": date(2026, 12, 14)}, "bad_period"),
    ({"offset": 0}, "bad_page"),
    ({"counter": "x"}, "bad_counter"),
])
def test_metrika_reading_refuses_unknown_input(kwargs, code):
    api, seen = api_with(dict(ANSWER))
    args = {"counter": 1, "metrics": METRICS, "date_from": date(2026, 12, 14), "date_to": date(2026, 12, 20),
            "host": "e.ru", "offset": 1}
    args.update(kwargs)
    with pytest.raises(ya.ApiError) as e:
        api.metrika_reading("t", args["counter"], args["metrics"], args["date_from"], args["date_to"], args["host"],
                            args["offset"])
    assert e.value.code == code and not seen


@pytest.mark.parametrize("patch", [
    {"data": [{"dimensions": [{"name": "u"}], "metrics": [1.0, 2.0]}]},  # другое число показателей
    {"data": [{"dimensions": [{"name": "u"}], "metrics": [-1.0, 0, 0]}]},
    {"data": [{"dimensions": [{"name": "u"}], "metrics": [float("nan"), 0, 0]}]},
    {"data": [{"dimensions": [{"name": "u"}], "metrics": [True, 0, 0]}]},
    {"data": [{"dimensions": [{"name": "u"}], "metrics": [1, 0, 0]}, {"dimensions": [{"name": "u"}],
                                                                       "metrics": [1, 0, 0]}]},  # повтор адреса
    {"data": "x"},
    {"total_rows": -1},
    {"query": {"metrics": ["ym:s:publisherviews"]}},  # Метрика вернула другой состав
    {"data": [{"metrics": [1, 0, 0]}]},  # нет группировки
])
def test_metrika_reading_refuses_odd_answers(patch):
    api, _ = api_with(dict(ANSWER, **patch))
    with pytest.raises(ya.ApiError) as e:
        api.metrika_reading("t", 1, METRICS, date(2026, 12, 14), date(2026, 12, 20), "e.ru")
    assert e.value.code == "bad_response" and e.value.detail.startswith("shape")


def test_log_says_why_the_reading_was_refused(db, gw, fr):
    """Issue #2193: «failed_bad_response» не отличал отказ на запрос от непонятого ответа."""
    cid, _, _ = setup(db)
    fr.errors["core"] = [ya.ApiError("bad_response", detail="http_bad_request")] * 2 + [
        ya.ApiError("bad_response", detail="shape_duplicate")]
    got = collect(cid, gw, fr)
    assert got["failed_bad_response"] == 3 and got["why_http_bad_request"] == 2 and got["why_shape_duplicate"] == 1


def test_log_says_why_a_group_was_refused(db, gw, fr):
    cid, a, _ = setup(db)
    fr.data[W1] = {"https://example.ru/blog/a/": {"views": 5, "scroll": 3, "read": 1, "seconds": 9, "users": 2,
                                                  "moved": 4}}
    got = collect(cid, gw, fr)
    assert got["ok"] and got["why_recirc_users"] == 1 and weeks_of(db, cid)[W1].recirc_state == "bad_response"


def test_metrika_counter_settings_reads_zone_and_flag_without_inventing():
    api, seen = api_with({"counter": {"id": 5, "time_zone_name": "Europe/Moscow",
                                      "publisher_options": {"enabled": False}}})
    assert api.metrika_counter_settings("t", 5) == {"tz": "Europe/Moscow", "publisher": False}
    assert seen[-1][1].endswith("?field=publisher_options")  # имя поля проверено живым ответом 02.01.2027
    api, _ = api_with({"counter": {"id": 5, "time_zone_name": "<script>"}})
    assert api.metrika_counter_settings("t", 5) == {"tz": None, "publisher": None}  # не известно, не «выключено»
    api, _ = api_with({"counter": {"id": 6}})
    with pytest.raises(ya.ApiError) as e:
        api.metrika_counter_settings("t", 5)  # номер не тот
    assert e.value.code == "bad_response"


# ---- сбор ------------------------------------------------------------------------------------------------------

def test_collect_stores_only_our_articles_without_zero_rows(db, gw, fr):
    cid, a, b = setup(db)
    fr.data[W1] = {
        "https://example.ru/blog/a/#echo_article": {"views": 100, "scroll": 40, "read": 20, "seconds": 3000,
                                                    "users": 80, "moved": 20},
        "https://example.ru/blog/a/?utm_source=ysclid": {"views": 10, "scroll": 4, "read": 2, "seconds": 300,
                                                         "users": 9, "moved": 1},  # та же статья другим адресом
        "https://example.ru/blog/old-page/": {"views": 999, "scroll": 1, "read": 1, "seconds": 1, "users": 9,
                                              "moved": 1},  # чужая страница сайта: не наша
    }
    counts = collect(cid, gw, fr)
    assert counts["ok"] == 3 and counts["no_articles"] == 9  # из 12 закрытых недель статьи вышли к трем последним
    week = weeks_of(db, cid)[W1]
    assert week.status == "ok" and week.error is None and week.rows_total == 3 and week.articles == 2
    assert week.tz == "Europe/Moscow" and week.publisher is True and week.time_state == week.recirc_state == "ok"
    rows = pages_of(db, cid, W1)
    assert set(rows) == {a}  # b без строки: нуля не пишем; чужая страница не хранится
    r = rows[a]
    assert (r.views, r.full_scroll, r.full_read, r.seconds, r.markup) == (110, 44, 22, 3300, "external")
    assert r.users is None and r.recirculated is None  # две строки одной статьи: посетителей не складываем


def test_collect_marks_markup_series_for_our_blog_and_external_sites(db, gw, fr):
    cid, a, b = setup(db, url="https://blog.example.ru")
    from echo_api.models import now
    db.add(ClientBlog(client_id=cid, host="blog.example.ru", verify_token="t" * 32, verified_at=now(), enabled=True))
    db.commit()
    for week in (WM1, W0, W1):
        fr.data[week] = {"https://blog.example.ru/blog/a/": {"views": 50, "scroll": 20, "read": 10, "seconds": 500,
                                                             "users": 40, "moved": 4}}
    collect(cid, gw, fr)
    assert [pages_of(db, cid, w)[a].markup for w in (WM1, W0, W1)] == ["echo_v1", "mixed", "echo_v2"]
    # у клиента без нашего блога разметка не наша
    cid2, a2, _ = setup(db, n=2)
    fr.data[W1] = {"https://example.ru/blog/a/": {"views": 50, "scroll": 20, "read": 10, "seconds": 500,
                                                   "users": 40, "moved": 4}}
    collect(cid2, gw, fr)
    assert pages_of(db, cid2, W1)[a2].markup == "external"


def test_week_without_any_row_is_no_data_not_zero(db, gw, fr):
    cid, a, b = setup(db)
    collect(cid, gw, fr)
    week = weeks_of(db, cid)[W1]
    assert week.rows_total == 0 and not pages_of(db, cid, W1)
    body = card(db, cid, a)
    assert body["status"] == "no_data" and body["reason"] == "no_rows"
    assert all(w["state"] == "no_rows" and w["views"] is None for w in body["weeks"])
    fr.settings = {"tz": "Europe/Moscow", "publisher": False}
    cid2, a2, _ = setup(db, n=2)
    collect(cid2, gw, fr)
    assert card(db, cid2, a2)["reason"] == "content_off"  # включение на счетчике это действие владельца сайта


def test_article_missing_from_a_week_with_rows_is_not_in_report(db, gw, fr):
    cid, a, b = setup(db)
    fr.data[W1] = {"https://example.ru/blog/a/": {"views": 100, "scroll": 40, "read": 20, "seconds": 1, "users": 90,
                                                   "moved": 9}}
    collect(cid, gw, fr)
    body = card(db, cid, b)  # b вышла 17.12, в отчете недели ее нет, у отчета есть другие строки
    last = body["weeks"][-1]
    assert last["state"] == "not_in_report" and last["views"] is None and last["shares"] is None
    assert body["status"] == "ok" and body["window"]["views"] is None
    assert body["weeks"][0]["first_week"] is True  # вышла 17.12 в середине недели: неделя неполная с начала


def test_report_must_be_complete_and_sampled_report_is_an_error(db, gw, fr):
    cid, a, b = setup(db)
    fr.data[W1] = {"https://example.ru/blog/a/": {"views": 100, "scroll": 40, "read": 20}}
    fr.sampled = True
    counts = collect(cid, gw, fr)
    assert counts["failed_sampled"] == ar.MAX_FAILS_PER_RUN and counts["ok"] == 0  # по всем неделям не гоняем
    w = weeks_of(db, cid)[W1]
    assert w.status == "error" and w.error == "sampled" and w.fetched_at is None
    assert not pages_of(db, cid, W1)
    body = card(db, cid, a)
    assert body["status"] == "no_data" and body["reason"] == "error"


def test_pagination_walks_every_page_and_rejects_shifted_pages(db, gw, fr):
    cid, a, b = setup(db)
    fr.page_size = 1
    ya.METRIKA_LANDING_LIMIT, old = 1, ya.METRIKA_LANDING_LIMIT
    try:
        fr.data[W1] = {"https://example.ru/blog/a/": {"views": 100, "scroll": 40, "read": 20, "seconds": 5,
                                                       "users": 3, "moved": 1},
                       "https://example.ru/blog/b/": {"views": 60, "scroll": 30, "read": 15, "seconds": 9,
                                                       "users": 2, "moved": 0}}
        collect(cid, gw, fr)
    finally:
        ya.METRIKA_LANDING_LIMIT = old
    assert {p.publication_id: p.views for p in pages_of(db, cid, W1).values()} == {a: 100, b: 60}
    assert [c[4] for c in fr.calls if c[0] == "core" and c[1] == W1] == [1, 2]


def test_order_violation_is_stored_as_is_and_shown_without_shares(db, gw, fr):
    cid, a, b = setup(db)
    fr.data[W1] = {"https://example.ru/blog/a/": {"views": 100, "scroll": 40, "read": 50, "seconds": 5, "users": 3,
                                                   "moved": 1}}
    collect(cid, gw, fr)
    assert pages_of(db, cid, W1)[a].full_read == 50  # число не исправлено
    last = card(db, cid, a)["weeks"][-1]
    assert last["state"] == "inconsistent" and last["shares"] is None and last["full_read"] == 50


def test_time_failure_keeps_core_numbers_and_recirc_failure_keeps_time(db, gw, fr):
    cid, a, b = setup(db)
    fr.data[W1] = {"https://example.ru/blog/a/": {"views": 100, "scroll": 40, "read": 20, "seconds": 3000,
                                                   "users": 80, "moved": 20}}
    fr.errors["time"] = [ya.ApiError("bad_response")] * 12
    collect(cid, gw, fr)
    week = weeks_of(db, cid)[W1]
    assert week.time_state == "bad_response" and week.recirc_state == "ok"
    row = pages_of(db, cid, W1)[a]
    assert (row.views, row.full_scroll, row.full_read) == (100, 40, 20) and row.seconds is None
    assert (row.users, row.recirculated) == (80, 20)
    last = card(db, cid, a)["weeks"][-1]
    assert last["state"] == "ok" and last["shares"]["seconds_per_view"]["reason"] == "no_data"
    assert last["shares"]["read_of_scrolled"]["percent"] == 50.0 and last["time_state"] == "bad_response"
    cid2, a2, _ = setup(db, n=2)
    fr.errors["recirc"] = [ya.ApiError("bad_response")] * 12
    fr.errors["time"] = []
    collect(cid2, gw, fr)
    row = pages_of(db, cid2, W1)[a2]
    assert row.seconds == 3000 and row.users is None and row.recirculated is None
    assert weeks_of(db, cid2)[W1].recirc_state == "bad_response"


def test_extra_report_about_other_views_is_not_attached(db, gw, fr):
    cid, a, b = setup(db)
    fr.data[W1] = {"https://example.ru/blog/a/": {"views": 100, "scroll": 40, "read": 20, "seconds": 3000,
                                                   "users": 80, "moved": 20}}
    orig = fr.metrika_reading

    def odd(token, counter_id, metrics, date_from, date_to, host, offset=1):
        got = orig(token, counter_id, metrics, date_from, date_to, host, offset)
        if "ym:s:sumPublisherArticleInvolvedTimeSeconds" in metrics:
            got["rows"] = [(u, [v[0] + 1] + v[1:]) for u, v in got["rows"]]  # просмотры не те
        return got

    fr.metrika_reading = odd
    collect(cid, gw, fr)
    assert weeks_of(db, cid)[W1].time_state == "bad_response" and pages_of(db, cid, W1)[a].seconds is None


def test_transient_group_failure_is_retried_but_final_data_is_not_reread(db, gw, fr):
    cid, a, b = setup(db)
    fr.data[W1] = {"https://example.ru/blog/a/": {"views": 100, "scroll": 40, "read": 20, "seconds": 3000,
                                                   "users": 80, "moved": 20}}
    fr.errors["time"] = [ya.ApiError("unavailable")]
    collect(cid, gw, fr)
    assert weeks_of(db, cid)[W1].time_state == "unavailable"
    n = len(fr.calls)
    assert collect(cid, gw, fr)["fresh"] and len(fr.calls) == n  # MIN_GAP: сразу повтор не идет
    age(db, cid)
    counts = collect(cid, gw, fr)
    assert counts["ok"] == 1 and weeks_of(db, cid)[W1].time_state == "ok" and pages_of(db, cid, W1)[a].seconds == 3000
    n = len(fr.calls)
    age(db, cid)
    assert collect(cid, gw, fr)["fresh"] >= 1 and len(fr.calls) == n  # окончательная неделя без причин не читается


def test_rate_limit_and_rejected_token_stop_the_client(db, gw, fr):
    cid, a, b = setup(db)
    fr.errors["core"] = [ya.ApiError("rate_limited")]
    counts = collect(cid, gw, fr)
    assert counts["failed_rate_limited"] == 1 and counts["ok"] == 0
    assert len([c for c in fr.calls if c[0] == "core"]) == 1  # остальные недели не читаем
    assert weeks_of(db, cid)[W1].error == "rate_limited"
    fr2 = FakeReading()
    fr2.errors["core"] = [ya.ApiError("token_rejected")]
    cid2, _, _ = setup(db, n=2)
    assert collect(cid2, gw, fr2)["failed_token_rejected"] == 1
    fr3 = FakeReading()
    fr3.errors["settings"] = [ya.ApiError("token_rejected")]  # отказ уже на настройках счетчика: тоже общий
    cid3, _, _ = setup(db, n=3)
    counts = collect(cid3, gw, fr3)
    assert counts["failed_token_rejected"] == 1 and counts["ok"] == 0 and not [c for c in fr3.calls if c[0] == "core"]
    fr4 = FakeReading()
    fr4.errors["settings"] = [ya.ApiError("unavailable")]  # сбой только настроек чтению не мешает: пояс не известен
    cid4, _, _ = setup(db, n=4)
    assert collect(cid4, gw, fr4)["ok"] == 3 and weeks_of(db, cid4)[W1].tz is None
    assert weeks_of(db, cid4)[W1].publisher is None


def test_only_four_weeks_per_run_and_newest_first(db, gw, fr):
    cid = make_client(db, n=1, counter=COUNTER, url="https://example.ru")
    published(db, cid, "old", date(2026, 9, 1), url="https://example.ru/blog/old/")  # старая статья: все 12 недель
    counts = collect(cid, gw, fr)
    assert counts["ok"] == ar.MAX_WEEKS_PER_RUN and counts["deferred"] == 8
    assert sorted(weeks_of(db, cid)) == ar.closed_weeks(TODAY, 4)
    age(db, cid)
    assert collect(cid, gw, fr)["ok"] == 4  # следующие четыре
    assert len(weeks_of(db, cid)) == 8


def test_changed_article_set_triggers_a_reread_and_new_counter_drops_old_weeks(db, gw, fr):
    cid, a, b = setup(db)
    fr.data[W1] = {"https://example.ru/blog/a/": {"views": 100, "scroll": 40, "read": 20, "seconds": 1, "users": 3,
                                                   "moved": 1}}
    collect(cid, gw, fr)
    n = len(fr.calls)
    age(db, cid)
    published(db, cid, "c", date(2026, 12, 9), url="https://example.ru/blog/c/")  # вышла еще статья (недели те же)
    counts = collect(cid, gw, fr)
    assert counts["ok"] == 3 and not counts["fresh"]  # набор статей другой: все три недели читаются заново
    assert len(fr.calls) > n
    site_of(db, cid).metrika_counter_id = 777
    db.commit()
    fr.data = {}
    collect(cid, gw, fr)
    db.expire_all()
    subjects = {w.subject for w in weeks_of(db, cid).values()}
    assert subjects == {"777"}  # недели прежнего счетчика к этому сайту не относятся
    assert not pages_of(db, cid, W1)


def test_nothing_to_do_without_connection_counter_articles_or_with_hold(db, gw, fr, monkeypatch):
    cid, a, b = setup(db)
    with monkeypatch.context() as m:
        m.setattr("echo_api.service_hold.held_in", lambda *x, **k: True)
        assert collect(cid, gw, fr)["service_hold"] == 1 and not fr.calls
    site_of(db, cid).metrika_counter_id = None
    db.commit()
    assert collect(cid, gw, fr)["nothing_to_do"] == 1 and not fr.calls
    empty = make_client(db, n=5, counter=COUNTER)
    assert collect(empty, gw, fr)["nothing_to_do"] == 1  # статей нет: читать нечего


def test_revoked_connection_during_run_writes_nothing(db, gw, fr):
    cid, a, b = setup(db)
    fr.data[W1] = {"https://example.ru/blog/a/": {"views": 100, "scroll": 40, "read": 20, "seconds": 1, "users": 3,
                                                   "moved": 1}}
    orig = fr.metrika_reading

    def revoke_then_answer(*args, **kwargs):
        with session_factory()() as s:
            conns.revoke(s, cid)
        return orig(*args, **kwargs)

    fr.metrika_reading = revoke_then_answer
    counts = collect(cid, gw, fr)
    assert counts["skipped"] >= 1 and not weeks_of(db, cid)


def test_disconnect_erases_reading_and_clients_do_not_see_each_other(db, gw, fr):
    cid, a, b = setup(db)
    cid2, a2, _ = setup(db, n=2)  # тот же путь /blog/a/ и тот же сайт у другого клиента
    row = {"views": 100, "scroll": 40, "read": 20, "seconds": 1, "users": 3, "moved": 1}
    fr.data[W1] = {"https://example.ru/blog/a/": row}
    collect(cid, gw, fr)
    fr.data[W1] = {"https://example.ru/blog/a/": dict(row, views=7, scroll=3, read=1)}
    collect(cid2, gw, fr)
    assert pages_of(db, cid, W1)[a].views == 100 and pages_of(db, cid2, W1)[a2].views == 7
    assert card(db, cid, a)["weeks"][-1]["views"] == 100
    with pytest.raises(ar.NotFound):
        ar.card(db, cid, a2, 12, today=TODAY)  # чужая публикация: нет такой
    with session_factory()() as s:
        conns.revoke(s, cid)
    db.expire_all()
    assert not weeks_of(db, cid) and weeks_of(db, cid2)
    assert db.scalar(select(func.count()).select_from(ArticleReadingPage).where(
        ArticleReadingPage.client_id == cid)) == 0


def test_client_deletion_rules_and_merge_rules_cover_the_tables():
    from echo_api import auth_service, deletion_rules
    assert deletion_rules.DELETION_RULES["article_reading_week"].action == deletion_rules.DELETE
    assert deletion_rules.DELETE_ORDER.index("article_reading_page") < deletion_rules.DELETE_ORDER.index(
        "article_reading_week")
    assert auth_service.MERGE_RULES["article_reading_week"] == auth_service.BLOCK


# ---- серии и окно ------------------------------------------------------------------------------------------------

def item(week, markup, tz="Europe/Moscow", state="ok", views=100, scroll=40, read=20, seconds=3000):
    return {"week_start": week, "week_end": week, "state": state, "markup": markup, "tz": tz, "views": views,
            "full_scroll": scroll, "full_read": read, "seconds": seconds}


def test_window_never_mixes_series():
    items = [item("2026-12-07", "echo_v1", views=500, scroll=100, read=10), item("2026-12-14", "mixed",
                                                                                 state="markup_changed", views=None),
             item("2026-12-21", "echo_v2"), item("2026-12-28", "echo_v2")]
    win = ar.window(items)
    assert win["series"]["markup"] == "echo_v2" and win["views"] == 200 and win["weeks_with_data"] == 2
    assert win["other_series"] == [{"markup": "echo_v1", "tz": "Europe/Moscow", "weeks": 1}]
    assert win["complete"] is False  # в окне есть неделя другой серии и неделя смены разметки
    assert win["shares"]["read_of_views"]["percent"] == 20.0  # 40 из 200 дочтений, а не вместе с прежней серией
    # смена часового пояса тоже новая серия
    win = ar.window([item("2026-12-21", "echo_v2", tz="Asia/Yekaterinburg"), item("2026-12-28", "echo_v2")])
    assert win["series"]["tz"] == "Europe/Moscow" and win["views"] == 100 and win["other_series"][0]["weeks"] == 1


def test_window_without_seconds_and_empty():
    win = ar.window([item("2026-12-21", "echo_v2", seconds=None), item("2026-12-28", "echo_v2")])
    assert win["seconds"] is None and win["shares"]["seconds_per_view"]["reason"] == "no_data"
    empty = ar.window([])
    assert empty["views"] is None and empty["series"] is None and empty["complete"] is False
    assert ar.window([item("2026-12-21", "echo_v2", state="not_in_report", views=None)])["views"] is None


# ---- ответ кабинета ----------------------------------------------------------------------------------------------

def test_card_contract_and_goals_block_are_separate(db, gw, fr):
    cid, a, b = setup(db, url="https://blog.example.ru")
    from echo_api.models import now
    db.add(ClientBlog(client_id=cid, host="blog.example.ru", verify_token="t" * 32, verified_at=now(), enabled=True))
    db.commit()
    for week in (W0, W1):
        fr.data[week] = {"https://blog.example.ru/blog/a/": {"views": 100, "scroll": 40, "read": 20, "seconds": 3000,
                                                         "users": 80, "moved": 20}}
    collect(cid, gw, fr)
    site = site_of(db, cid)
    site.lead_goal_ids, site.lead_goals_counter = [55], COUNTER
    from echo_api import lead_goals
    db.add(ArticleWindow(client_id=cid, source="metrika", period="28", subject=str(COUNTER), status="ok",
                         attempted_at=datetime(2026, 12, 29, tzinfo=timezone.utc),
                         fetched_at=datetime(2026, 12, 29, tzinfo=timezone.utc), day_from=date(2026, 12, 3),
                         day_to=date(2026, 12, 27), pages_fp="x", articles=2, site_visits=500, site_leads=9,
                         leads_set=lead_goals.fingerprint([55])))
    db.flush()
    db.add(ArticleWindowPage(client_id=cid, source="metrika", period="28", publication_id=a, visits=12, leads=3))
    db.commit()
    body = card(db, cid, a)
    assert body["status"] == "ok" and body["boundary_confirmed"] is False and body["source"] == "Яндекс Метрика"
    assert body["publication_id"] == str(a) and body["published_on"] == "2026-12-08"
    states = {w["week_start"]: w["state"] for w in body["weeks"]}
    assert states[W0.isoformat()] == "markup_changed"  # неделя выката не входит ни в одну серию
    assert states[W1.isoformat()] == "ok"
    win = body["window"]
    assert win["series"]["markup"] == "echo_v2" and win["other_series"] == []
    assert win["views"] == 100 and win["shares"]["read_of_scrolled"]["label"] == "Дочитали 50% из долиставших до конца"
    last = body["weeks"][-1]
    assert last["recirculation"]["label"] == "Перешли к другим материалам 25% читателей статьи"
    # входы из поиска и заявки в отдельном блоке со своим определением, не в составе чтения
    goals = body["goals"]
    assert goals["kind"] == "search_visits_entering_article" and "не заявки, принятые бизнесом" in goals["definition"]
    assert goals["periods"]["28"]["visits"] == 12 and goals["periods"]["28"]["leads"] == 3
    assert goals["periods"]["90"]["status"] == "no_data" and goals["periods"]["90"]["visits"] is None
    assert "leads" not in last and "visits" not in last


def test_article_whose_address_moved_to_a_new_publication(db, gw, fr):
    """Issue #928: у двух публикаций один адрес. С выхода новой числа недели у нее, у прежней причина, а не «нет строки»
    и не ноль; недели до выхода новой остаются у прежней."""
    cid = make_client(db, counter=COUNTER)
    old = published(db, cid, "old", date(2026, 12, 1), url="https://example.ru/blog/a/")
    new = published(db, cid, "new", date(2026, 12, 23), url="https://www.example.ru/blog/a")
    row = {"views": 100, "scroll": 40, "read": 20, "seconds": 3000, "users": 80, "moved": 20}
    fr.data = {w: {"https://example.ru/blog/a/": row} for w in ar.closed_weeks(TODAY, 12)}
    collect(cid, gw, fr)
    before, last = card(db, cid, old), ar.closed_weeks(TODAY, 1)[0]
    states = {w["week_start"]: w["state"] for w in before["weeks"]}
    assert states.pop(last.isoformat()) == "shared_address" and "shared_address" not in states.values()
    assert before["window"]["complete"] is False
    fresh = card(db, cid, new)
    assert [w["state"] for w in fresh["weeks"]] == ["ok"] and fresh["weeks"][0]["views"] == 100
    alone = card(db, cid, old, weeks=1)
    assert (alone["status"], alone["reason"]) == ("no_data", "shared_address")
    items = {i["publication_id"]: i for i in ar.listing(db, cid, 1, today=TODAY)["items"]}
    assert (items[str(old)]["status"], items[str(old)]["reason"]) == ("no_data", "shared_address")
    assert items[str(new)]["status"] == "ok"
    wide = {i["publication_id"]: i for i in ar.listing(db, cid, 4, today=TODAY)["items"]}[str(old)]
    assert wide["status"] == "ok" and wide["window"]["views"] >= 100  # недели до выхода новой остаются у прежней
    db.add(ArticleWindow(client_id=cid, source="metrika", period="28", subject=str(COUNTER), status="ok",
                         attempted_at=datetime(2026, 12, 29, tzinfo=timezone.utc),
                         fetched_at=datetime(2026, 12, 29, tzinfo=timezone.utc), day_from=date(2026, 12, 3),
                         day_to=date(2026, 12, 27), pages_fp="x", articles=2, site_visits=500))
    db.flush()
    db.add(ArticleWindowPage(client_id=cid, source="metrika", period="28", publication_id=new, visits=12))
    db.commit()
    goals = {p: card(db, cid, p)["goals"]["periods"]["28"] for p in (old, new)}
    assert (goals[old]["status"], goals[old]["reason"], goals[old]["visits"]) == ("no_data", "shared_address", None)
    assert goals[new]["visits"] == 12


def test_article_beyond_the_snapshot_limit_is_not_zero(db, gw, fr, monkeypatch):
    """Снимок считает MAX_PAGES новых статей: у статьи дальше потолка «нет данных», у вошедшей без визитов ноль."""
    cid, a, b = setup(db)  # b новее
    monkeypatch.setattr(ar.article_results, "MAX_PAGES", 1)
    db.add(ArticleWindow(client_id=cid, source="metrika", period="28", subject=str(COUNTER), status="ok",
                         attempted_at=datetime(2026, 12, 29, tzinfo=timezone.utc),
                         fetched_at=datetime(2026, 12, 29, tzinfo=timezone.utc), day_from=date(2026, 12, 3),
                         day_to=date(2026, 12, 27), pages_fp="x", articles=1, site_visits=500))
    db.commit()
    got = {p: card(db, cid, p)["goals"]["periods"]["28"] for p in (a, b)}
    assert (got[a]["reason"], got[a]["visits"]) == ("not_in_collection", None) and got[b]["visits"] == 0


def test_card_reasons_without_data(db, gw, fr):
    cid, a, b = setup(db)
    assert card(db, cid, a)["reason"] == "not_collected_yet"  # еще не собирали: нет данных, а не ноль
    assert all(w["state"] == "not_collected" and w["views"] is None for w in card(db, cid, a)["weeks"])
    with session_factory()() as s:
        conns.revoke(s, cid)
    assert card(db, cid, a)["reason"] == "not_connected"
    # статья вышла после последней закрытой недели
    c2 = make_client(db, n=7, counter=COUNTER)
    new = published(db, c2, "n", TODAY - timedelta(days=1), url="https://example.ru/n/")
    assert card(db, c2, new)["reason"] == "too_early" and card(db, c2, new)["weeks"] == []
    with pytest.raises(ar.ReadingError):
        ar.card(db, c2, new, 0, today=TODAY)
    with pytest.raises(ar.ReadingError):
        ar.card(db, c2, new, 13, today=TODAY)
    # публикация без адреса
    from test_article_results import new_article, pub
    pending = pub(db, new_article(db, c2, slug="p"))
    db.commit()
    assert card(db, c2, pending.id)["reason"] == "not_published"
    with pytest.raises(ar.NotFound):
        ar.card(db, c2, uuid.uuid4(), 12, today=TODAY)


def test_listing_summarises_each_article_in_one_series(db, gw, fr):
    cid, a, b = setup(db)
    fr.data[W1] = {"https://example.ru/blog/a/": {"views": 100, "scroll": 40, "read": 20, "seconds": 3000,
                                                   "users": 80, "moved": 20}}
    collect(cid, gw, fr)
    db.expire_all()
    body = ar.listing(db, cid, 4, today=TODAY)
    assert body["weeks"] == [d.isoformat() for d in ar.closed_weeks(TODAY, 4)] and body["boundary_confirmed"] is False
    by = {i["publication_id"]: i for i in body["items"]}
    assert by[str(a)]["status"] == "ok" and by[str(a)]["window"]["views"] == 100
    assert by[str(a)]["window"]["shares"]["read_of_views"]["percent"] == 20.0
    assert by[str(b)]["window"]["views"] is None  # b вышла 17.12: чтений нет (не ноль)
    assert [i["publication_id"] for i in body["items"]][0] == str(b)  # новые первыми


def test_routes_isolation_and_validation(web, db, gw, genv, ggw, fr):  # noqa: F811
    cid = gworld(web, db, ggw, google=False)
    a = published(db, cid, "a", date(2026, 11, 1), url="https://example.ru/blog/a/")
    fr.data[W1] = {"https://example.ru/blog/a/": {"views": 100, "scroll": 40, "read": 20, "seconds": 3000,
                                                   "users": 80, "moved": 20}}
    collect(cid, gw, fr)
    r = web.get("/api/site/articles/%s/reading" % a, headers=H)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["publication_id"] == str(a) and body["boundary_confirmed"] is False and body["min_base"] == 30
    assert web.get("/api/site/articles/%s/reading" % a, params={"weeks": 0}, headers=H).status_code == 422
    assert web.get("/api/site/articles/%s/reading" % a, params={"weeks": "x"}, headers=H).status_code == 422
    assert web.get("/api/site/articles/not-a-uuid/reading", headers=H).status_code == 422
    assert web.get("/api/site/articles/%s/reading" % uuid.uuid4(), headers=H).status_code == 404
    other = make_client(db, n=9, counter=COUNTER)
    stranger = published(db, other, "z", date(2026, 11, 1), url="https://example.ru/blog/z/")
    assert web.get("/api/site/articles/%s/reading" % stranger, headers=H).status_code == 404  # публикация чужая
    r = web.get("/api/site/articles-reading", params={"weeks": 4}, headers=H)
    assert r.status_code == 200 and [i["publication_id"] for i in r.json()["items"]] == [str(a)]
    assert web.get("/api/site/articles-reading", params={"weeks": 99}, headers=H).status_code == 422
    from fastapi.testclient import TestClient

    from echo_api.main import app
    assert TestClient(app).get("/api/site/articles-reading").status_code in (401, 403)  # без входа ничего нет


def test_route_by_article_id_for_the_card(web, db, gw, genv, ggw, fr):  # noqa: F811
    from test_article_results import new_article

    from echo_api.models import Publication
    cid = gworld(web, db, ggw, google=False)
    a = published(db, cid, "a", date(2026, 11, 1), url="https://example.ru/blog/a/")
    aid = db.get(Publication, a).article_id
    fr.data[W1] = {"https://example.ru/blog/a/": {"views": 100, "scroll": 40, "read": 20, "seconds": 3000,
                                                   "users": 80, "moved": 20}}
    collect(cid, gw, fr)
    r = web.get("/api/articles/%s/reading" % aid, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["publication_id"] == str(a) and r.json()["boundary_confirmed"] is False  # неделя по настоящей дате
    assert web.get("/api/articles/%s/reading" % aid, params={"weeks": 0}, headers=H).status_code == 422
    assert web.get("/api/articles/%s/reading" % uuid.uuid4(), headers=H).status_code == 404
    draft = new_article(db, cid, slug="draft")  # статья есть, вышедшей записи нет: «не вышла», не 404 и не ноль
    r = web.get("/api/articles/%s/reading" % draft, headers=H)
    assert r.status_code == 200
    body = r.json()
    got = (body["status"], body["reason"], body["publication_id"], body["weeks"])
    assert got == ("no_data", "not_published", None, [])
    other = make_client(db, n=9, counter=COUNTER)
    stranger = published(db, other, "z", date(2026, 11, 1), url="https://example.ru/blog/z/")
    assert web.get("/api/articles/%s/reading" % db.get(Publication, stranger).article_id,
                   headers=H).status_code == 404  # статья чужого клиента


# ---- запуск ------------------------------------------------------------------------------------------------------

def test_run_counts_clients_and_failed_rules(db, gw, fr):
    cid, a, b = setup(db)
    counts = ar.run(session_factory(), (gw, fr))
    assert counts["ok"] >= 1 and not ar.failed(counts)  # сегодня настоящая дата: закрытых недель у статьи от одной
    assert ar.failed(Counter(error=1)) and ar.failed(Counter(client_failed=1)) and ar.failed(Counter(key_unavailable=1))
    assert not ar.failed(Counter(failed_rate_limited=3, client_timeout=1))
    counts = ar.run(session_factory(), (gw, fr), deadline=0)  # общий срок вышел: клиента не берем
    assert counts["not_collected"] == 1


def test_token_health_runs_reading_and_alerts_only_on_our_failure(monkeypatch):
    from echo_api import article_results, google_metrics, metric_days, metrika_collect, token_health, webmaster_collect
    monkeypatch.setattr("echo_api.threads_access.daily", lambda *a, **k: Counter())  # профили Threads (#1133)
    monkeypatch.setattr("echo_api.database.session_factory", lambda: None)
    monkeypatch.setattr(token_health, "run", lambda *a, **k: Counter(ok=1))
    order = []
    for mod, mark in ((google_metrics, "g"), (metrika_collect, "m"), (webmaster_collect, "w"), (article_results, "a"),
                      (metric_days, "d")):
        monkeypatch.setattr(mod, "run", lambda *a, _m=mark, **k: order.append(_m) or Counter())
    monkeypatch.setattr("echo_api.index_gate.run", lambda *a, **k: Counter())
    monkeypatch.setattr("echo_api.repo_health.run", lambda *a, **k: Counter())  # доступы к репозиторию (#824)
    monkeypatch.setattr(ac, "run", lambda *a, **k: order.append("c") or Counter())
    monkeypatch.setattr("echo_api.fresh_numbers.run", lambda *a, **k: order.append("f") or Counter())  # решение 937
    monkeypatch.setattr(ar, "run", lambda *a, **k: order.append("r") or Counter(ok=2, failed_rate_limited=1))
    monkeypatch.setattr("echo_api.post_results.run", lambda *a, **k: order.append("p") or Counter())  # #1131
    monkeypatch.setattr("echo_api.search_problems.run", lambda *a, **k: Counter())  # причины поиска (355)
    monkeypatch.setattr("echo_api.page_check.run", lambda *a, **k: Counter())  # своя проверка страниц (1768)
    sent = []
    monkeypatch.setattr(token_health.alerts, "send", lambda m: sent.append(m) or True)
    assert token_health.main() == 0 and sorted(order) == list("acdfgmprw") and sent == []  # лимит сервиса не сбой
    monkeypatch.setattr(ar, "run", lambda *a, **k: Counter(error=1))
    assert token_health.main() == 1 and len(sent) == 1 and "чтение статей" in sent[0]
    monkeypatch.setattr(ar, "run", lambda *a, **k: 1 / 0)
    assert token_health.main() == 1 and len(sent) == 2
    monkeypatch.setattr(ar, "run", lambda *a, **k: Counter(reading_rejected=1))
    assert token_health.main() == 1 and "Три дня" in sent[-1]
    monkeypatch.setattr(ar, "run", lambda *a, **k: Counter())
    for broken in (lambda *a, **k: Counter(reading_rejected=1), lambda *a, **k: 1 / 0):
        monkeypatch.setattr("echo_api.post_results.run", broken)
        assert token_health.main() == 1 and "отклик на посты" in sent[-1]


# ---- приемка PR 886: блокеры и выжившие мутации -------------------------------------------------------------------

def test_site_and_its_subdomain_in_one_client_are_read_once(db, gw, fr):
    cid = make_client(db, n=1, counter=COUNTER, url="https://example.ru")
    a = published(db, cid, "a", date(2026, 12, 8), url="https://example.ru/blog/a/")
    c = published(db, cid, "c", date(2026, 12, 8), url="https://blog.example.ru/c/")
    row = {"views": 100, "scroll": 40, "read": 20, "seconds": 30, "users": 9, "moved": 1}
    fr.data[W1] = {"https://example.ru/blog/a/": row, "https://blog.example.ru/c/": dict(row, views=70, scroll=30,
                                                                                          read=10)}
    counts = collect(cid, gw, fr)
    assert counts["ok"] == 3 and not counts["failed_bad_response"] and not counts["error"]
    assert {c_[3] for c_ in fr.calls if c_[0] == "core"} == {"example.ru"}  # имя поддомена покрыто именем сайта
    assert {p.publication_id: p.views for p in pages_of(db, cid, W1).values()} == {a: 100, c: 70}


def test_empty_metrika_value_is_not_zero(db, gw, fr):
    cid, a, b = setup(db)
    fr.data[W1] = {"https://example.ru/blog/a/": {"views": 100, "scroll": 40, "read": 20, "seconds": 3000,
                                                   "users": 80, "moved": 20}}
    orig = fr.metrika_reading

    def with_null(token, counter_id, metrics, *rest, **kw):
        got = orig(token, counter_id, metrics, *rest, **kw)
        if "ym:s:sumPublisherArticleInvolvedTimeSeconds" in metrics:
            got["rows"] = [(u, [v[0], None]) for u, v in got["rows"]]
        return got

    fr.metrika_reading = with_null
    collect(cid, gw, fr)
    row = pages_of(db, cid, W1)[a]
    assert row.seconds is None and (row.views, row.full_read) == (100, 20)  # группа времени отклонена, не ноль
    assert weeks_of(db, cid)[W1].time_state == "bad_response"
    last = card(db, cid, a)["weeks"][-1]
    assert last["shares"]["seconds_per_view"]["value"] is None and last["seconds"] is None
    # пустое значение в основном отчете: неделя ошибка, чисел нет
    cid2, a2, _ = setup(db, n=2)

    def core_null(token, counter_id, metrics, *rest, **kw):
        got = orig(token, counter_id, metrics, *rest, **kw)
        if "ym:s:publisherViewsFullRead" in metrics:
            got["rows"] = [(u, [v[0], v[1], None]) for u, v in got["rows"]]
        return got

    fr.metrika_reading = core_null
    counts = collect(cid2, gw, fr)
    assert counts["failed_bad_response"] >= 1 and not pages_of(db, cid2, W1)


def test_zero_row_shown_by_metrika_is_kept_as_zero_views(db, gw, fr):
    cid, a, b = setup(db)
    fr.data[W1] = {"https://example.ru/blog/a/": {"views": 0, "scroll": 0, "read": 0, "seconds": 0, "users": 0,
                                                   "moved": 0}}
    collect(cid, gw, fr)
    last = card(db, cid, a)["weeks"][-1]
    assert last["state"] == "ok" and last["views"] == 0  # Метрика строку показала: это не «не показала»
    assert last["shares"]["read_of_views"]["reason"] == "zero"


def test_rounded_total_rows_reads_until_a_short_page(db, gw, fr):
    cid, a, b = setup(db)
    fr.data[W1] = {"https://example.ru/blog/a/": {"views": 100, "scroll": 40, "read": 20, "seconds": 1, "users": 3,
                                                   "moved": 1},
                   "https://example.ru/blog/b/": {"views": 60, "scroll": 30, "read": 15, "seconds": 2, "users": 2,
                                                   "moved": 0}}
    orig = fr.metrika_reading

    def rounded(*args, **kw):
        got = orig(*args, **kw)
        got["total_rows"], got["rounded"] = 1, True  # округленный итог меньше настоящего
        return got

    fr.metrika_reading = rounded
    ya.METRIKA_LANDING_LIMIT, old = 1, ya.METRIKA_LANDING_LIMIT
    try:
        collect(cid, gw, fr)
    finally:
        ya.METRIKA_LANDING_LIMIT = old
    assert {p.publication_id for p in pages_of(db, cid, W1).values()} == {a, b}


def test_repeated_address_across_pages_rejects_the_report(db, gw, fr):
    cid, a, b = setup(db)
    fr.data[W1] = {"https://example.ru/blog/a/": {"views": 100, "scroll": 40, "read": 20}}
    orig = fr.metrika_reading

    def again(token, counter_id, metrics, first, last, host, offset=1):
        got = orig(token, counter_id, metrics, first, last, host, 1)  # вторая страница снова отдает первую строку
        got["total_rows"] = 2
        return got

    fr.metrika_reading = again
    ya.METRIKA_LANDING_LIMIT, old = 1, ya.METRIKA_LANDING_LIMIT
    try:
        counts = collect(cid, gw, fr)
    finally:
        ya.METRIKA_LANDING_LIMIT = old
    assert counts["failed_bad_response"] and not pages_of(db, cid, W1)


def test_group_with_rejected_name_is_retried_within_the_window(db, gw, fr):
    cid, a, b = setup(db)
    fr.data[W1] = {"https://example.ru/blog/a/": {"views": 100, "scroll": 40, "read": 20, "seconds": 3000,
                                                   "users": 80, "moved": 20}}
    fr.errors["time"] = [ya.ApiError("bad_response")] * 3
    collect(cid, gw, fr)
    assert weeks_of(db, cid)[W1].time_state == "bad_response" and pages_of(db, cid, W1)[a].seconds is None
    age(db, cid)  # имя показателя исправили: прежние недели в пределах срока перечитываются
    collect(cid, gw, fr)
    assert weeks_of(db, cid)[W1].time_state == "ok" and pages_of(db, cid, W1)[a].seconds == 3000


def test_permanent_group_failure_does_not_starve_unread_weeks(db, gw, fr, monkeypatch):
    """Н9: группа времени отказывает всегда; повтор новых недель не должен вытеснять чтение старых."""
    monkeypatch.setattr(ar, "MAX_WEEKS_PER_RUN", 1)
    cid, a, b = setup(db)
    fr.errors["time"] = [ya.ApiError("bad_response")] * 50
    for _ in range(3):
        collect(cid, gw, fr)
        age(db, cid)
    assert set(weeks_of(db, cid)) == {W1, W0, WM1}  # за три запуска прочитаны все три недели, не одна и та же


def test_retry_runs_after_first_reads(db, gw, fr, monkeypatch):
    monkeypatch.setattr(ar, "MAX_WEEKS_PER_RUN", 1)
    cid, a, b = setup(db)
    fr.errors["time"] = [ya.ApiError("bad_response")]  # только у первой прочитанной недели
    collect(cid, gw, fr)
    assert weeks_of(db, cid)[W1].time_state == "bad_response"
    age(db, cid)
    collect(cid, gw, fr)
    assert set(weeks_of(db, cid)) == {W1, W0}  # место заняла непрочитанная неделя, не повтор W1
    assert weeks_of(db, cid)[W1].time_state == "bad_response"
    age(db, cid)
    collect(cid, gw, fr)
    age(db, cid)
    collect(cid, gw, fr)
    assert weeks_of(db, cid)[W1].time_state == "ok"  # когда непрочитанных нет, повтор доходит до W1


def test_error_week_is_not_hidden_behind_no_rows(db, gw, fr):
    cid, a, b = setup(db)
    fr.errors["core"] = [ya.ApiError("bad_response")]
    collect(cid, gw, fr)  # W1 ошибка, остальные недели без строк
    body = card(db, cid, a)
    assert body["reason"] == "error"


def test_metric_names_in_answer_are_compared_without_case():
    answer = dict(ANSWER, query={"metrics": [m.lower() for m in METRICS]})
    api, _ = api_with(answer)
    assert api.metrika_reading("t", 1, METRICS, date(2026, 12, 14), date(2026, 12, 20), "e.ru")["rows"]


def test_share_base_boundary_29_and_30():
    assert ar.shares(100, 29, 10, None)["read_of_scrolled"]["reason"] == "small_base"
    assert ar.shares(100, 30, 15, None)["read_of_scrolled"]["percent"] == 50.0
    assert ar.shares(29, 10, 5, 100)["read_of_views"]["reason"] == "small_base"
    assert ar.shares(30, 10, 5, 100)["read_of_views"]["percent"] == 16.7


def test_save_of_new_counter_drops_weeks_of_the_old_one(db, gw, fr):
    cid, a, b = setup(db)
    collect(cid, gw, fr)
    assert len(weeks_of(db, cid)) == 3
    with session_factory()() as s:
        pages = [(a, "https://example.ru/blog/a/", date(2026, 12, 8))]
        ar.save(s, cid, W1, "999", pages, frozenset(), {"rows": 0, "pages": {}, "time_state": "ok",
                                                         "recirc_state": "ok"}, {}, ar.now())
        s.commit()
    assert {w.week_start: w.subject for w in weeks_of(db, cid).values()} == {W1: "999"}


def test_two_clients_with_one_counter_see_only_their_own_weeks(db, gw, fr):
    cid, a, b = setup(db)
    cid2, a2, _ = setup(db, n=2)
    fr.data[W1] = {"https://example.ru/blog/a/": {"views": 100, "scroll": 40, "read": 20, "seconds": 1, "users": 3,
                                                   "moved": 1}}
    collect(cid, gw, fr)
    assert card(db, cid2, a2)["weeks"][-1]["state"] == "not_collected"  # чужие недели одного счетчика не видны
    rows, pages = ar._load(db, cid2, [W1])
    assert not rows and not pages


@pytest.mark.parametrize("group", ["core", "time", "recirc"])
def test_alert_after_three_days_and_reset(db, gw, fr, group):
    cid, article, _ = setup(db)
    for day in range(3):
        fr.errors[group] = [ya.ApiError("bad_response", detail="http_bad_request")] * 20
        counts = collect(cid, gw, fr)
        assert ar.failed(counts) == (day == 2), counts
        assert counts["reading_rejected"] == int(day == 2)
        if day == 2:
            field = {"core": "error", "time": "time_state", "recirc": "recirc_state"}[group]
            assert card(db, cid, article)["weeks"][-1][field] == "bad_response"
        age(db, cid)
    fr.errors[group] = []
    assert not ar.failed(collect(cid, gw, fr))
    latest = max(weeks_of(db, cid).values(), key=lambda row: row.attempted_at)
    field = {"core": "error", "time": "time_state", "recirc": "recirc_state"}[group]
    assert ar._streak(latest, latest.attempted_at + timedelta(days=1), field, "bad_response") == "bad_response"


REFUSED = "http_bad_request"


def test_counter_without_content_analytics_is_a_setting_not_a_failure(db, gw, fr):
    """01.01.2027: ночная проверка третий день падала, потому что счетчик сайта не отдает контентную аналитику."""
    cid, article, _ = setup(db)
    fr.reading_on = False
    for _ in range(4):
        fr.calls.clear()
        fr.errors["core"] = [ya.ApiError("bad_response", detail=REFUSED)] * 20
        counts = collect(cid, gw, fr)
        assert not ar.failed(counts) and counts["content_off"] == 1 and not counts["failed_bad_response"]
        assert [c[0] for c in fr.calls] == ["settings", "core", "on"]  # одна неделя, не все двенадцать
        assert card(db, cid, article)["reason"] == "content_off"
        age(db, cid)
    fr.reading_on, fr.errors["core"] = True, []  # настройку исправили: следующей ночью числа приходят сами
    fr.data[W1] = {"https://example.ru/blog/a/": {"views": 5, "scroll": 3, "read": 1, "seconds": 9, "users": 3}}
    assert collect(cid, gw, fr)["ok"] and card(db, cid, article)["status"] == "ok"


@pytest.mark.parametrize("detail,on,read_before", [
    (REFUSED, True, False),  # простой отчет приходит: не принят именно наш запрос
    (REFUSED, False, True),  # раньше числа приходили: пропажу не замалчиваем
    ("shape_data", False, False),  # ответ пришел, но непонятен
    (REFUSED, ya.ApiError("unavailable"), False),  # не узнали
])
def test_other_refusals_still_raise_the_alarm(db, gw, fr, detail, on, read_before):
    cid, _, _ = setup(db)
    if read_before:
        assert collect(cid, gw, fr)["ok"]
        for row in db.scalars(select(ArticleReadingWeek).where(ArticleReadingWeek.client_id == cid)):
            row.pages_fp = "0" * len(row.pages_fp)  # статьи изменились: недели пора перечитать
        db.commit()
        age(db, cid)
    fr.reading_on = on
    for day in range(3):
        fr.errors["core"] = [ya.ApiError("bad_response", detail=detail)] * 20
        counts = collect(cid, gw, fr)
        assert ar.failed(counts) == (day == 2) and not counts["content_off"], counts
        age(db, cid)


def test_old_counter_history_does_not_make_a_new_counter_a_failure(db, gw, fr):
    """Числа прежнего счетчика не доказывают, что новый отдает контентную аналитику."""
    cid, _, _ = setup(db)
    assert collect(cid, gw, fr)["ok"]
    site_of(db, cid).metrika_counter_id = COUNTER + 1
    db.commit()
    fr.reading_on, fr.errors["core"] = False, [ya.ApiError("bad_response", detail=REFUSED)] * 20
    counts = collect(cid, gw, fr)
    assert counts["content_off"] == 1 and not counts["failed_bad_response"]


@pytest.mark.parametrize("status,expected", [(200, True), (400, False), (404, None), (403, None)])
def test_metrika_reading_on_asks_the_simplest_report(status, expected):
    seen = []

    def request(method, url, headers, body=None):
        seen.append(parse_qs(urlsplit(url).query))
        return status, {"data": []}

    api = ya.YandexApi(request=request)
    if expected is None:
        with pytest.raises(ya.ApiError):
            api.metrika_reading_on("t", 5, W1, W1 + timedelta(days=6))
    else:
        assert api.metrika_reading_on("t", 5, W1, W1 + timedelta(days=6)) is expected
    assert "filters" not in seen[0] and "sort" not in seen[0] and seen[0]["metrics"] == ["ym:s:publisherviews"]


def test_rate_limit_and_gap_break_reading_streak(db, gw, fr):
    cid, _, _ = setup(db)
    for code, days in [("bad_response", 1), ("bad_response", 1), ("rate_limited", 1),
                       ("bad_response", 1), ("bad_response", 2), ("bad_response", 1)]:
        fr.errors["core"] = [ya.ApiError(code)] * 20
        assert not ar.failed(collect(cid, gw, fr))
        age(db, cid, days)
    assert ar._public("bad_response:3") == "bad_response"
