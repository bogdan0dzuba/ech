"""Популярные запросы Яндекс Вебмастера (Issue #679, решение 153 предв.): разбор ответа Яндекса, сбор под флагом,
хранение снимка, «нет данных» не ноль, ПДн не сохраняются, стирание при отключении, просмотр в админке, признак и
балл в стратегии. Яндекс подменен, живых вызовов нет; форма ответа по справочнику и клиентам npm и PyPI."""
import threading
import time
from datetime import date, timedelta

import pytest
from helpers import ORIGIN, sign_in
from sqlalchemy import create_engine, delete, select, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool
from test_strategy import BRIEF_SHA, TODAY, body, site_plan_row, topic
from test_strategy_api import admin_import, setup_site, sign_boss, t, topics_body
from test_webmaster_collect import HOST, FakeWm, collect, setup_client
from test_webmaster_sitemap_api import BASE, api_with

from echo_api import article_results as ar
from echo_api import collect_budget
from echo_api import connections as conn_svc
from echo_api import strategy as st
from echo_api import webmaster_collect as wmc
from echo_api import webmaster_queries as wq
from echo_api.database import database_url, session_factory
from echo_api.models import Connection, PlatformAuditLog, Site, Strategy, WmQuery, now
from echo_api.yandex_api import POPULAR_LIMIT, QA_PAGE, ApiError

H = {"Origin": ORIGIN}


def item(text, shows=10, clicks=2, pos=3.4):
    ind = {"TOTAL_SHOWS": shows, "TOTAL_CLICKS": clicks, "AVG_SHOW_POSITION": pos}
    return {"query_id": "q" + str(abs(hash(text)) % 1000), "query_text": text, "indicators": ind}


def answer(*items, count=None):
    return {"queries": list(items), "date_from": "2026-11-16T00:00:00,000+0300",
            "date_to": "2026-12-13T00:00:00,000+0300", "count": len(items) if count is None else count}


# ---- разбор ответа Яндекса --------------------------------------------------------------------------------------


def test_popular_queries_request_and_parse():
    api, rec = api_with((200, answer(item("ремонт котла", 120, 9, 2.5), item("котел цена", 40, None, 0.4))))
    got = api.webmaster_popular_queries("T", HOST, date(2026, 11, 16), date(2026, 12, 13))
    method, url, headers, body = rec.calls[1]
    assert method == "GET" and url.startswith(BASE + "search-queries/popular?") and body is None
    assert "order_by=TOTAL_SHOWS" in url and "limit=%d" % POPULAR_LIMIT in url and "offset=0" in url
    assert "date_from=2026-11-16" in url and "date_to=2026-12-13" in url and "device_type_indicator=ALL" in url
    assert url.count("query_indicator=") == 3
    assert got["rows"] == [{"query": "ремонт котла", "shows": 120, "clicks": 9, "position": 2.5},
                           {"query": "котел цена", "shows": 40, "clicks": None, "position": None}]  # позиция < 1: нет
    assert (got["total"], got["date_from"], got["date_to"]) == (2, "2026-11-16", "2026-12-13")


def test_popular_queries_row_without_shows_is_dropped_not_zero():
    no_shows = item("пусто", shows=0)
    missing = {"query_text": "без показов", "indicators": {"TOTAL_CLICKS": 1}}
    api, _ = api_with((200, answer(no_shows, missing, item("есть", 5))))
    assert [r["query"] for r in api.webmaster_popular_queries("T", HOST, date(2026, 1, 1), date(2026, 1, 28))["rows"]] \
        == ["есть"]


@pytest.mark.parametrize("data", [
    {"count": 1}, {"queries": {}}, {"queries": [1]}, {"queries": [{"query_text": "x"}]},
    {"queries": [{"query_text": 5, "indicators": {"TOTAL_SHOWS": 1}}]},
    {"queries": [{"query_text": "x", "indicators": {"TOTAL_SHOWS": "1"}}]},
    {"queries": [{"query_text": "x", "indicators": {"TOTAL_SHOWS": -1}}]},
    {"queries": [{"query_text": "x", "indicators": {"TOTAL_SHOWS": True}}]},
    {"queries": [{"query_text": "x", "indicators": {"TOTAL_SHOWS": float("nan")}}]},
    {"queries": [{"query_text": "x", "indicators": {"TOTAL_SHOWS": 10**13}}]},
])
def test_popular_queries_unexpected_shape_is_bad_response(data):
    api, _ = api_with((200, data))
    with pytest.raises(ApiError) as e:
        api.webmaster_popular_queries("T", HOST, date(2026, 1, 1), date(2026, 1, 28))
    assert e.value.code == "bad_response"


@pytest.mark.parametrize("reply, code", [
    ((404, {"error_code": "HOST_NOT_INDEXED"}), "not_indexed"),
    ((404, {"error_code": "HOST_NOT_LOADED"}), "not_loaded"),
    ((404, {"error_code": "SOMETHING_ELSE"}), "unavailable"),
    ((500, {"error_code": "HOST_NOT_LOADED"}), "unavailable"),
    ((404, {"error_code": "HOST_NOT_FOUND"}), "host_not_found"),
    ((403, {"error_code": "ACCESS_FORBIDDEN"}), "forbidden"),
    ((401, {}), "token_rejected"),
])
def test_popular_queries_refusals(reply, code):
    api, _ = api_with(reply)
    with pytest.raises(ApiError) as e:
        api.webmaster_popular_queries("T", HOST, date(2026, 1, 1), date(2026, 1, 28))
    assert e.value.code == code


def test_popular_queries_takes_at_most_one_page():
    rows = [item("запрос %d" % i, 1000 - i) for i in range(POPULAR_LIMIT + 20)]
    api, rec = api_with((200, answer(*rows, count=3000)))
    got = api.webmaster_popular_queries("T", HOST, date(2026, 1, 1), date(2026, 1, 28))
    assert len(got["rows"]) == POPULAR_LIMIT and got["total"] == 3000 and len(rec.calls) == 2


# ---- мониторинг запросов по запросам (запасной источник) ---------------------------------------------------------


def qa_row(text, *days, kind="QUERY"):
    stats = [{"date": day, "field": field, "value": value} for day, shows, clicks, pos in days
             for field, value in (("IMPRESSIONS", shows), ("CLICKS", clicks), ("POSITION", pos), ("CTR", 0.0))]
    return {"text_indicator": {"type": kind, "value": text}, "statistics": stats}


def qa_answer(*rows, count=None):
    return 200, {"count": len(rows) if count is None else count, "text_indicator_to_statistics": list(rows)}


def test_analytics_queries_request_and_days_are_summed():
    api, rec = api_with(qa_answer(
        qa_row("котел цена", ("2026-12-10", 5.0, 1.0, 9.0)),
        qa_row("ремонт котла", ("2026-12-08", 30.0, 2.0, 4.0), ("2026-12-11", 10.0, 1.0, 8.0),
               ("2026-12-12", 60.0, 0.0, 0.0)),  # позиции за день нет: в среднее не входит
        qa_row("без показов", ("2026-12-20", 0.0, 0.0, 0.0)),
        qa_row("кликов больше показов", ("2026-12-09", 1.0, 5.0, 3.0)), count=4))
    got = api.webmaster_query_analytics_queries("T", HOST)
    method, url, _headers, body = rec.calls[1]
    assert (method, url) == ("POST", BASE + "query-analytics/list")
    assert body["text_indicator"] == "QUERY" and body["search_location"] == "WEB_LOCATION"
    days = [{"2026-12-08": (30, 2), "2026-12-11": (10, 1), "2026-12-12": (60, 0)}, {"2026-12-10": (5, 1)}]
    assert got == {"rows": [{"query": "ремонт котла", "shows": 100, "clicks": 3, "position": 5.0, "days": days[0]},
                            {"query": "котел цена", "shows": 5, "clicks": 1, "position": 9.0, "days": days[1]}],
                   "listed": 4, "total": 4, "partial": False, "date_from": "2026-12-08", "date_to": "2026-12-20"}


def test_analytics_queries_best_by_shows_are_taken_from_all_pages():
    total = POPULAR_LIMIT + QA_PAGE
    rows = [qa_row("запрос %d" % i, ("2026-12-10", float(i + 1), 0.0, 5.0)) for i in range(total)]
    api, rec = api_with(*[qa_answer(*rows[n:n + QA_PAGE], count=total) for n in range(0, total, QA_PAGE)])
    checks = []
    got = api.webmaster_query_analytics_queries("T", HOST, check=lambda: checks.append(1))
    assert len(checks) == len(rec.calls) - 1 == total // QA_PAGE
    assert len(got["rows"]) == POPULAR_LIMIT and got["rows"][0]["shows"] == total  # лучший был на последней странице
    assert got["rows"][-1]["shows"] == QA_PAGE + 1 and got["listed"] == got["total"] == total


def test_analytics_queries_empty_answer_and_foreign_kind():
    api, _ = api_with(qa_answer())
    assert api.webmaster_query_analytics_queries("T", HOST) == {
        "rows": [], "listed": 0, "total": 0, "partial": False, "date_from": None, "date_to": None}
    api, _ = api_with(qa_answer(qa_row("https://example.ru/a", ("2026-12-10", 5.0, 1.0, 9.0), kind="URL")))
    with pytest.raises(ApiError) as e:
        api.webmaster_query_analytics_queries("T", HOST)
    assert e.value.code == "bad_response"  # адрес страницы не должен стать «запросом»


@pytest.mark.parametrize("replies", [
    [qa_answer(qa_row("дробные показы", ("2026-12-10", 1.5, 0.0, 5.0)))],  # все строки с неверными числами
    [qa_answer(count=700)],  # запросы есть, строк не прислали
    [(200, {"text_indicator_to_statistics": []})],  # сколько всего запросов, Яндекс не сказал
])
def test_analytics_queries_unreadable_list_is_not_empty(replies):
    api, _ = api_with(*replies)
    with pytest.raises(ApiError) as e:
        api.webmaster_query_analytics_queries("T", HOST)
    assert e.value.code == "bad_response"


def test_analytics_queries_repeated_page_is_partial():
    page = [qa_row("запрос %d" % i, ("2026-12-10", 3.0, 0.0, 5.0)) for i in range(QA_PAGE)]
    api, _ = api_with(qa_answer(*page, count=700), qa_answer(*page, count=700))
    got = api.webmaster_query_analytics_queries("T", HOST)
    assert got["partial"] and got["listed"] == QA_PAGE and got["total"] == 700


# ---- сбор ---------------------------------------------------------------------------------------------------------


class QWm(FakeWm):
    def __init__(self, rows=None):
        super().__init__()
        self.week, self.listed = None, 0  # ответ без дат; строк в ответе Яндекса до отбора
        self.qa, self.qa_listed, self.qa_partial = [], 0, False  # мониторинг запросов по запросам
        self.week_listed, self.week_dates = 0, ("2026-12-14", "2026-12-20")
        self.rows = [{"query": "ремонт газового котла", "shows": 120, "clicks": 9, "position": 2.5},
                     {"query": "котел купить", "shows": 300, "clicks": None, "position": 5.0}] if rows is None else rows

    def webmaster_popular_queries(self, token, host_id, date_from=None, date_to=None):
        self._hit("popular", token, host_id, (date_from, date_to))
        if date_from is None and self.week is not None:
            return {"rows": [dict(r) for r in self.week], "listed": self.week_listed, "total": len(self.week),
                    "date_from": self.week_dates[0], "date_to": self.week_dates[1]}
        return {"rows": [dict(r) for r in self.rows], "listed": self.listed, "total": len(self.rows),
                    "date_from": None, "date_to": None}


    def webmaster_query_analytics_queries(self, token, host_id, check=None):
        if check is not None:
            check()
        self._hit("qa_queries", token, host_id)
        return {"rows": [dict(r) for r in self.qa], "listed": self.qa_listed, "total": len(self.qa),
                "partial": self.qa_partial,
                "date_from": "2026-12-09" if self.qa else None, "date_to": "2026-12-22" if self.qa else None}


def window_reads(api):
    """Чтения окна сбора; целые календарные месяцы отдельно читает деление по названию компании (#2055)."""
    return [c for c in api.calls if c[0] == "popular"
            and not (c[3] and c[3].day == 1 and (c[4] + timedelta(days=1)).day == 1)]


def snap(db, cid):
    db.expire_all()
    return db.get(WmQuery, cid)


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("ECHO_WM_QUERIES", "1")


def test_flag_on_by_default(monkeypatch):
    monkeypatch.delenv("ECHO_WM_QUERIES", raising=False)
    assert wq.enabled()  # решение 958: спрос сайта нужен анализу с первого дня
    for off in ("0", "off", " OFF "):
        monkeypatch.setenv("ECHO_WM_QUERIES", off)
        assert not wq.enabled()


def test_flag_off_makes_no_call(web, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_WM_QUERIES", "0")
    cid, _ = setup_client(web, db, gw)
    api = QWm()
    counts = collect(gw, api)
    assert "popular" not in api.names() and snap(db, cid) is None
    assert not [k for k in counts if k.startswith("queries_")]


def test_collects_snapshot_sorted_with_period(web, db, gw, on):
    cid, token = setup_client(web, db, gw)
    api = QWm()
    counts = collect(gw, api)
    assert counts["queries_ok"] == 1
    call = [c for c in api.calls if c[0] == "popular"][0]
    assert call[1:3] == (token, HOST)
    begin, end = call[3], call[4]
    assert (end - begin).days == 27 and end == now().date() - timedelta(days=3)
    row = snap(db, cid)
    assert row.status == "ok" and row.error is None and row.host_id == HOST
    assert [r["query"] for r in row.rows] == ["котел купить", "ремонт газового котла"]  # по показам
    assert row.rows[0]["clicks"] is None  # нет данных, не ноль
    assert (row.period_from, row.period_to) == (begin, end)
    assert row.fetched_at == row.attempted_at


def test_personal_data_like_queries_are_not_stored(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    rows = [{"query": "стоматолог +7 912 345-67-89", "shows": 50, "clicks": 1, "position": 2.0},
            {"query": "ivan.petrov@mail.ru адрес", "shows": 40, "clicks": 0, "position": 3.0},
            {"query": "Иванов Петр Сергеевич врач", "shows": 30, "clicks": 0, "position": 3.0},
            {"query": "имплантация зубов", "shows": 20, "clicks": 2, "position": 4.0},
            {"query": "имплантация​ зубов", "shows": 5, "clicks": 0, "position": 9.0},  # повтор после очистки
            {"query": "x" * 201, "shows": 5, "clicks": 0, "position": 9.0}]
    collect(gw, QWm(rows))
    row = snap(db, cid)
    assert [r["query"] for r in row.rows] == ["имплантация зубов"]
    assert row.dropped_pii == 3


def test_popular_queries_without_dates_asks_for_yandex_period():
    api, rec = api_with((200, answer(item("пусто", shows=0))))
    got = api.webmaster_popular_queries("T", HOST)
    assert "date_" not in rec.calls[1][1] and "limit=%d" % POPULAR_LIMIT in rec.calls[1][1]
    assert got["rows"] == [] and got["listed"] == 1


@pytest.mark.parametrize("listed, why", [(0, "queries_retry_no_rows"), (4, "queries_retry_no_shows")])
def test_empty_month_is_asked_again_for_the_week(web, db, gw, on, listed, why):
    cid, _ = setup_client(web, db, gw)
    api = QWm([])
    api.listed, api.week = listed, [{"query": "котел купить", "shows": 30, "clicks": 1, "position": 5.0}]
    counts = collect(gw, api)
    assert (counts[why], counts["queries_week"], counts["queries_ok"], counts["queries_empty"]) == (1, 1, 1, 0)
    row = snap(db, cid)
    assert [r["query"] for r in row.rows] == ["котел купить"]
    assert (row.period_from, row.period_to) == (date(2026, 12, 14), date(2026, 12, 20))  # период из ответа Яндекса


@pytest.mark.parametrize("dates", [(None, None), (None, "2026-12-14"), ("2026-12-14", None)])
def test_week_without_dates_has_no_invented_period(web, db, gw, on, dates):
    cid, _ = setup_client(web, db, gw)
    api = QWm([])
    api.week, api.week_dates = [{"query": "котел купить", "shows": 30, "clicks": 1, "position": 5.0}], dates
    collect(gw, api)
    row = snap(db, cid)
    assert row.status == "ok" and (row.period_from, row.period_to) == (None, None)


@pytest.mark.parametrize("listed, why", [(0, "queries_week_no_rows"), (7, "queries_week_no_shows")])
def test_empty_week_says_what_came(web, db, gw, on, listed, why):
    setup_client(web, db, gw)
    api = QWm([])
    api.week, api.week_listed = [], listed
    counts = collect(gw, api)
    assert (counts[why], counts["queries_empty"], counts["queries_week"]) == (1, 1, 0)


QA_ROWS = [{"query": "котел купить", "shows": 30, "clicks": 1, "position": 5.0},
           {"query": "ivan.petrov@mail.ru адрес", "shows": 20, "clicks": 0, "position": 3.0}]


def test_empty_popular_list_is_replaced_by_query_analytics(web, db, gw, on):
    cid, token = setup_client(web, db, gw)
    api = QWm([])
    api.qa = QA_ROWS
    counts = collect(gw, api)
    assert (counts["queries_qa"], counts["queries_ok"], counts["queries_empty"]) == (1, 1, 0)
    assert counts["queries_qa_partial"] == 0
    assert len(window_reads(api)) == 2 and [c[1:3] for c in api.calls if c[0] == "qa_queries"] == [(token, HOST)]
    row = snap(db, cid)
    assert [r["query"] for r in row.rows] == ["котел купить"] and row.dropped_pii == 1  # тот же фильтр ПДн
    assert (row.period_from, row.period_to) == (date(2026, 12, 9), date(2026, 12, 22))  # период из ответа Яндекса


def test_partial_query_analytics_is_counted(web, db, gw, on):
    setup_client(web, db, gw)
    api = QWm([])
    api.qa, api.qa_partial = QA_ROWS, True
    counts = collect(gw, api)
    assert (counts["queries_ok"], counts["queries_qa_partial"]) == (1, 1)


@pytest.mark.parametrize("month, week", [(True, False), (False, True)])
def test_query_analytics_is_not_asked_when_popular_has_queries(web, db, gw, on, month, week):
    setup_client(web, db, gw)
    api = QWm(None if month else [])
    api.week = [QA_ROWS[0]] if week else None
    counts = collect(gw, api)
    assert counts["queries_ok"] == 1 and "qa_queries" not in api.names()


@pytest.mark.parametrize("listed, why", [(0, "queries_qa_no_rows"), (3, "queries_qa_no_shows")])
def test_empty_query_analytics_says_what_came(web, db, gw, on, listed, why):
    cid, _ = setup_client(web, db, gw)
    api = QWm([])
    api.qa_listed = listed
    counts = collect(gw, api)
    assert (counts[why], counts["queries_empty"], counts["queries_qa"]) == (1, 1, 0)
    assert snap(db, cid).status == "empty"


@pytest.mark.parametrize("code, count, saved", [("bad_request", "queries_qa_bad_request", "error"),
                                                ("forbidden", "queries_qa_failed", "forbidden"),
                                                ("bad_response", "queries_qa_failed", "bad_response")])
def test_query_analytics_failure_keeps_snapshot_and_next_steps(web, db, gw, on, code, count, saved):
    cid, _ = setup_client(web, db, gw)
    collect(gw, QWm())
    api = QWm([])
    api.fail["qa_queries"] = ApiError(code)
    counts = collect(gw, api, force=True)
    row = snap(db, cid)
    assert counts[count] == 1 and counts["queries_empty"] == 0 and counts["queries_" + saved] == 1
    assert (row.status, row.error, len(row.rows)) == ("error", saved, 2)
    assert not counts["error"] and not [k for k in counts if k.startswith("stopped_")]


def test_query_analytics_rate_limit_stops_client(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    api = QWm([])
    api.fail["qa_queries"] = ApiError("rate_limited", 120)
    counts = collect(gw, api)
    assert counts["stopped_rate_limited"] == 1 and "submit" not in api.names()
    assert snap(db, cid).error == "rate_limited"


def test_article_days_are_read_before_queries(web, db, gw, on, monkeypatch):
    """429 на запросах останавливает клиента, а пропущенный день статьи через две недели уже не прочитать."""
    setup_client(web, db, gw)
    monkeypatch.setenv(ar.QA_FLAG, "1")
    asked = []
    monkeypatch.setattr(wmc.ClientRun, "article_search", lambda self: asked.append(1))
    api = QWm()
    api.fail["popular"] = ApiError("rate_limited", 120)
    assert collect(gw, api)["stopped_rate_limited"] == 1 and asked == [1]


def test_query_analytics_has_own_time_limit(web, db, gw, on, monkeypatch):
    """Долгое чтение запросов не отнимает время у следующих шагов: дни статей Яндекс хранит только две недели."""
    cid, _ = setup_client(web, db, gw)
    collect(gw, QWm())
    monkeypatch.setattr(wmc, "QUERIES_QA_LIMIT", 0)
    counts = collect(gw, QWm([]), force=True)
    row = snap(db, cid)
    assert (counts["queries_qa_timeout"], counts["queries_timeout"], counts["client_timeout"]) == (1, 1, 0)
    assert (row.error, len(row.rows)) == ("timeout", 2)


def test_query_analytics_stops_with_the_client_time(web, db, gw, on, monkeypatch):
    setup_client(web, db, gw)
    api = QWm([])
    real = collect_budget.Budget.check

    def check(self, *a, **kw):
        if len(window_reads(api)) == 2:
            raise collect_budget.ClientTimeout()
        return real(self)

    monkeypatch.setattr(collect_budget.Budget, "check", check)
    counts = collect(gw, api)
    assert counts["client_timeout"] == 1 and "qa_queries" not in api.names() and not counts["queries_timeout"]


def test_week_is_not_asked_when_client_time_is_over(web, db, gw, on, monkeypatch):
    setup_client(web, db, gw)
    api = QWm([])

    def check(self, *a, **kw):
        if "popular" in api.names():
            raise collect_budget.ClientTimeout()

    monkeypatch.setattr(collect_budget.Budget, "check", check)
    assert collect(gw, api)["client_timeout"] == 1 and len(window_reads(api)) == 1


def test_month_with_queries_is_not_asked_twice(web, db, gw, on):
    setup_client(web, db, gw)
    api = QWm()
    counts = collect(gw, api)
    assert len(window_reads(api)) == 1 and not [k for k in counts if k.startswith("queries_retry")]


def test_empty_answer_is_no_data_not_zero(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    counts = collect(gw, QWm([]))
    row = snap(db, cid)
    assert counts["queries_empty"] == 1 and row.status == "empty" and row.rows is None and not counts["queries_week"]
    assert wq.by_key(db, cid)["keys"] == {}


def test_failure_keeps_previous_snapshot_and_is_from_closed_list(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    collect(gw, QWm())
    api = QWm()
    api.fail["popular"] = ApiError("not_indexed")
    counts = collect(gw, api, force=True)
    row = snap(db, cid)
    assert counts["queries_not_indexed"] == 1
    assert row.status == "error" and row.error == "not_indexed" and len(row.rows) == 2
    assert row.fetched_at < row.attempted_at
    view = wq.view(db, cid)
    assert view["reason"] == "not_indexed" and len(view["rows"]) == 2  # прежние строки с их датой


def test_queries_of_a_new_site_name_the_reason(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    api = QWm()
    api.fail["popular"] = ApiError("not_loaded")
    assert collect(gw, api)["queries_not_loaded"] == 1
    db.expire_all()
    view = wq.view(db, cid)
    assert view["reason"] == "not_loaded" and "недавно добавлен" in view["reason_text"]


def test_rate_limit_stops_client_and_holds(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    api = QWm()
    api.fail["popular"] = ApiError("rate_limited", 120)
    counts = collect(gw, api)
    assert counts["stopped_rate_limited"] == 1 and "submit" not in api.names()
    assert snap(db, cid).error == "rate_limited"


def test_recent_snapshot_is_not_requested_again(web, db, gw, on):
    setup_client(web, db, gw)
    collect(gw, QWm())
    api = QWm()
    counts = collect(gw, api)
    assert counts["queries_recent"] == 1 and "popular" not in api.names()


def test_bug_in_our_code_is_contained(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    api = QWm()
    api.fail["popular"] = ZeroDivisionError()
    counts = collect(gw, api)
    assert counts["error"] == 1 and snap(db, cid).error == "error"
    assert "diagnostics" in api.names()


def test_disconnect_erases_and_late_write_is_refused(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    collect(gw, QWm())
    assert snap(db, cid) is not None
    conn_svc.revoke(db, cid)
    assert snap(db, cid) is None
    # сборщик, получивший ответ до отзыва, снимок не кладет
    assert wq.record(db, cid, HOST, {"rows": QWm().rows}, (date(2026, 1, 1), date(2026, 1, 28)), now(),
                     issued=wq.generation(db, cid)) == "revoked"
    assert wq.record_error(db, cid, HOST, "error", now(), issued=wq.generation(db, cid)) is False
    db.commit()
    assert snap(db, cid) is None


def test_other_host_snapshot_is_not_shown_and_older_run_does_not_overwrite(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    collect(gw, QWm())
    first = snap(db, cid).attempted_at
    assert wq.record(db, cid, HOST, {"rows": []}, (date(2026, 1, 1), date(2026, 1, 28)),
                     first - timedelta(hours=1), issued=wq.generation(db, cid)) == "older"
    db.rollback()
    db.execute(Site.__table__.update().where(Site.client_id == cid).values(webmaster_host_id="https:other.ru:443"))
    db.commit()
    view = wq.view(db, cid)
    assert view["status"] == "no_data" and view["reason"] == "host_changed" and view["rows"] == []
    assert wq.by_key(db, cid) is None


def test_counter_keys_fit_public_log_whitelist(web, db, gw, on):
    import re
    setup_client(web, db, gw)
    counts = collect(gw, QWm())
    assert all(re.fullmatch(r"[a-z_]{1,40}", k) for k in counts)


# ---- админка ------------------------------------------------------------------------------------------------------


def test_admin_view_and_access(web, db, gw, on, monkeypatch):
    cid, _ = setup_client(web, db, gw)
    url = "/api/admin/clients/%s/webmaster-queries" % cid
    assert web.get(url).status_code in (401, 403)  # клиент кабинета не читает
    b = sign_boss(gw, monkeypatch)
    r = b.get(url)
    assert r.status_code == 200 and r.json()["status"] == "no_data" and r.json()["reason"] == "not_collected"
    collect(gw, QWm())
    r = b.get(url)
    body = r.json()
    assert body["status"] == "ok" and [x["query"] for x in body["rows"]] == ["котел купить", "ремонт газового котла"]
    assert r.headers["cache-control"] == "no-store"
    assert b.get("/api/admin/clients/%s/webmaster-queries" % "00000000-0000-0000-0000-000000000000").status_code == 404
    assert not db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action.like("%quer%"))).all()


def test_admin_view_says_disabled_when_flag_off(web, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_WM_QUERIES", "0")
    cid, _ = setup_client(web, db, gw)
    b = sign_boss(gw, monkeypatch)
    body = b.get("/api/admin/clients/%s/webmaster-queries" % cid).json()
    assert body["reason"] == "disabled" and body["enabled"] is False


# ---- стратегия ----------------------------------------------------------------------------------------------------


def test_strategy_marks_topics_with_yandex_shows_and_adds_point(web, db, gw, monkeypatch):
    sign_in(web)
    cid = setup_site(web, db)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.webmaster_host_id = "https:shop.ru:443"
    db.add(WmQuery(client_id=cid, host_id="https:shop.ru:443", status="ok", dropped_pii=0,
                   rows=[{"query": "кухонный уголок купить", "shows": 80, "clicks": 4, "position": 14.0},
                         {"query": "кухонный уголок москва", "shows": 20, "clicks": None, "position": 22.0},
                         {"query": "кухонные уголки", "shows": 500, "clicks": 9, "position": 4.0}],
                   period_from=date(2026, 11, 16), period_to=date(2026, 12, 13), fetched_at=now(), attempted_at=now()))
    conn = db.scalar(select(Connection).where(Connection.client_id == cid))
    assert conn is not None
    db.commit()
    b = sign_boss(gw, monkeypatch)
    assert admin_import(b, cid, topics_body(db, cid, t("кухонный уголок"), t("шкаф купе на заказ"))).status_code == 201
    res = web.post("/api/strategy", headers=H).json()["strategy"]
    cards = {c["query"]: c for c in res["result"]["topics"]}
    shown, other = cards["кухонный уголок"], cards["шкаф купе на заказ"]
    # текста запросов Яндекса в карточке нет (только ключ темы из набора); позиция взвешена показами: (80*14+20*22)/100
    assert shown["yandex"] == {"shows": 100, "clicks": None, "queries": 2, "position": 15.6}
    assert any(r.startswith("есть показы в Яндексе: показов 100, клики: нет данных, средняя позиция 15,6 "
                            "(2026-11-16..2026-12-13, запросов: 2") for r in shown["reasons"])
    assert other["yandex"] is None and not any("Яндексе" in r for r in other["reasons"])
    # «кухонные уголки» другая основа (Snowball: уголк): тот же ключ, что у дублей тем, не совпадает
    # без спроса: покупка 1 + показы 1 = 2 (средний) против 1 (низкий)
    assert shown["priority"] == "medium" and other["priority"] == "low"
    meta = res["result"]["yandex_queries"]
    assert meta["status"] == "ok" and meta["matched"] == 1 and meta["count"] == 3
    assert {x["name"]: x["status"] for x in res["inputs"]}["yandex_queries"] == "ok"
    # новый снимок версию устаревшей не делает
    db.execute(WmQuery.__table__.update().where(WmQuery.client_id == cid).values(fetched_at=now()))
    db.commit()
    assert web.get("/api/strategy").json()["stale"] == []


def test_strategy_without_snapshot_is_no_data(web, db, gw, monkeypatch):
    sign_in(web)
    cid = setup_site(web, db)
    b = sign_boss(gw, monkeypatch)
    admin_import(b, cid, topics_body(db, cid, t("кухонный уголок")))
    res = web.post("/api/strategy", headers=H).json()["strategy"]
    assert res["result"]["yandex_queries"] == {"status": "no_data"}
    assert all(c["yandex"] is None for c in res["result"]["topics"])


# ---- приемка PR 699: ПДн строчными, суррогаты, гонки, смена сайта и аккаунта, стирание из стратегий, первая страница


P = (date(2026, 1, 1), date(2026, 1, 28))


def test_lowercase_names_cards_and_handles_are_not_stored(web, db, gw, on):
    """Запросы поиска строчные: ФИО с отчеством строчными, номер карты и ник ловятся; город и имя в названии нет."""
    cid, _ = setup_client(web, db, gw)
    personal = ["иванов иван иванович стоматолог", "петрова анна сергеевна юрист",
                "врач петров сергей николаевич отзывы", "оплата 4111 1111 1111 1111", "4111111111111111",
                "@ivan_petrov телеграм"]
    kept = ["юрист по банкротству владимир", "ремонт квартир в иваново", "салон красоты анна", "диван 160 200 см",
            "гостиница николаевская"]
    rows = [{"query": q, "shows": 50 - i, "clicks": 1, "position": 2.0} for i, q in enumerate(personal + kept)]
    collect(gw, QWm(rows))
    row = snap(db, cid)
    assert sorted(r["query"] for r in row.rows) == sorted(kept)
    assert row.dropped_pii == len(personal)
    assert wq.looks_personal("378282246310005")  # карта из 15 цифр: pii.kinds знает только 16
    assert not wq.looks_personal("4111 1111 1111 1112")  # не проходит проверку Луна: артикул, не карта


def test_lone_surrogate_query_is_skipped_not_a_failed_write(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    rows = [{"query": "котел\ud800", "shows": 9, "clicks": 0, "position": 2.0},
            {"query": "ремонт котла", "shows": 5, "clicks": 0, "position": 2.0}]
    counts = collect(gw, QWm(rows))
    assert counts["queries_ok"] == 1
    assert [r["query"] for r in snap(db, cid).rows] == ["ремонт котла"]


def test_race_collector_first_then_revoke_waits_and_erases(web, db, gw, on):
    """Без блокировки строки подключения в _connected отзыв прошел бы мимо незафиксированного снимка, и тот остался бы
    после отключения."""
    cid, _ = setup_client(web, db, gw)
    engine = create_engine(database_url(), poolclass=NullPool)
    c = Session(engine)
    # держит FOR SHARE, не зафиксировано
    assert wq.record(c, cid, HOST, {"rows": QWm().rows}, P, now(), issued=wq.generation(c, cid)) == "ok"
    done = {}

    def revoke():
        with Session(engine) as r:
            done["ok"] = conn_svc.revoke(r, cid)

    th = threading.Thread(target=revoke)
    th.start()
    time.sleep(1.0)
    waited = th.is_alive()
    c.commit()  # и при провале проверки: иначе открытая транзакция держит очистку базы после теста
    c.close()
    th.join(10)
    engine.dispose()
    assert waited, "отзыв не ждал записи снимка"
    assert done["ok"] is True and snap(db, cid) is None


def test_race_revoke_first_then_collector_waits_and_refuses(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    collect(gw, QWm())
    engine = create_engine(database_url(), poolclass=NullPool)
    r = Session(engine)
    r.execute(update(Connection).where(Connection.client_id == cid).values(status="revoked"))
    r.execute(delete(WmQuery).where(WmQuery.client_id == cid))
    out = {}

    def write():
        with Session(engine) as c:
            gen = wq.generation(c, cid)
            out["rec"] = wq.record(c, cid, HOST, {"rows": QWm().rows}, P, now(), issued=gen)
            out["err"] = wq.record_error(c, cid, HOST, "error", now(), issued=gen)
            c.commit()

    th = threading.Thread(target=write)
    th.start()
    time.sleep(1.0)
    waited = th.is_alive()
    r.commit()
    r.close()
    th.join(10)
    engine.dispose()
    assert waited, "сборщик не ждал отзыва"
    assert out == {"rec": "revoked", "err": False} and snap(db, cid) is None


def test_error_for_other_host_clears_previous_rows(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    collect(gw, QWm())
    assert wq.record_error(db, cid, "https:other.ru:443", "forbidden", now(),
                           issued=wq.generation(db, cid)) is True
    db.commit()
    row = snap(db, cid)
    assert row.host_id == "https:other.ru:443" and row.error == "forbidden"
    assert row.rows is None and row.total is None and row.fetched_at is None and row.period_from is None


def test_same_host_error_keeps_rows(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    collect(gw, QWm())
    assert wq.record_error(db, cid, HOST, "timeout", now(), issued=wq.generation(db, cid)) is True
    db.commit()
    assert len(snap(db, cid).rows) == 2


def test_stale_or_disconnected_snapshot_is_not_used_by_strategy(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    collect(gw, QWm())
    assert wq.by_key(db, cid) is not None
    db.rollback()
    db.execute(update(Connection).where(Connection.client_id == cid).values(status="needs_action"))
    db.commit()
    assert wq.by_key(db, cid) is not None  # снимок собран, пока доступ был
    db.rollback()
    db.execute(update(WmQuery).where(WmQuery.client_id == cid)
               .values(fetched_at=now() - timedelta(days=wq.STALE_DAYS)))
    db.commit()
    assert wq.by_key(db, cid) is None  # старые числа в стратегию не идут
    assert wq.view(db, cid)["stale"] is True


def test_other_yandex_account_erases_snapshot(web, db, gw, on):
    from echo_api import yandex_oauth as y
    cid, _ = setup_client(web, db, gw)
    collect(gw, QWm())
    conn = db.scalar(select(Connection).where(Connection.client_id == cid))
    conn_svc.save_tokens(db, cid, conn.created_by, conn.provider_uid, y.Tokens("T2", "R2", 9999999999, None))
    db.commit()
    assert snap(db, cid) is not None  # тот же аккаунт: снимок остается
    conn_svc.save_tokens(db, cid, conn.created_by, "other-uid", y.Tokens("T3", "R3", 9999999999, None))
    db.commit()
    assert snap(db, cid) is None


def _strategy_with_shows(web, db, gw, monkeypatch, position=14.0):
    sign_in(web)
    cid = setup_site(web, db)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.webmaster_host_id = "https:shop.ru:443"
    db.add(WmQuery(client_id=cid, host_id="https:shop.ru:443", status="ok", dropped_pii=0,
                   rows=[{"query": "кухонный уголок купить", "shows": 80, "clicks": 4, "position": position}],
                   period_from=date(2026, 11, 16), period_to=date(2026, 12, 13), fetched_at=now(), attempted_at=now()))
    db.commit()
    b = sign_boss(gw, monkeypatch)
    assert admin_import(b, cid, topics_body(db, cid, t("кухонный уголок"))).status_code == 201
    web.post("/api/strategy", headers=H)
    return cid


def test_disconnect_scrubs_yandex_data_from_saved_strategies(web, db, gw, monkeypatch):
    cid = _strategy_with_shows(web, db, gw, monkeypatch)
    before = db.scalar(select(Strategy).where(Strategy.client_id == cid))
    card = before.result["topics"][0]
    assert card["yandex"]["shows"] == 80 and any("Яндекс" in r for r in card["reasons"])
    sha, decision = before.plan_sha, card["decision"]
    conn_svc.revoke(db, cid)
    db.expire_all()
    after = db.scalar(select(Strategy).where(Strategy.client_id == cid))
    card = after.result["topics"][0]
    assert card["yandex"] is None and not any("Яндекс" in r for r in card["reasons"])
    assert after.result["yandex_queries"] == {"status": "erased"}
    assert "80" not in str(after.result["topics"])
    # решение темы и хеш плана не меняются: согласование остается в силе
    assert card["decision"] == decision and after.plan_sha == sha == st.plan_sha(after.result)


def _build_unit(position, reviews=None):
    topic_set = st.validate_topic_set(body(topic("установка бойлера", intent="покупка", asset="калькулятор объема")),
                                      today=TODAY)
    topic_set["imported_at"] = "2026-12-15T09:00:00Z"
    key = st.topic_key("установка бойлера")
    yandex = None if position == "none" else {
        "keys": {key: {"shows": 40, "clicks": 3, "queries": 1, "position": position}},
        "meta": {"period_from": "2026-11-16", "period_to": "2026-12-13", "fetched_at": "2026-12-15T00:00:00+00:00",
                 "status": "ok", "count": 1}}
    res = st.build(brief={"services": "Ремонт котлов"}, site_url="https://shop.ru", health=None,
                   plan_row=site_plan_row(), topic_set=topic_set, articles=[], vetoes={}, month_articles=5,
                   brief_sha=BRIEF_SHA, yandex=yandex, reviews={key: reviews} if reviews else None)
    return res["topics"][0]


def test_first_page_in_yandex_needs_human_check_and_gets_no_point():
    """Тест допуска: под запрос, по которому сайт уже на первой странице, новая статья без решения человека не идет."""
    base = _build_unit("none")
    assert base["decision"] == "new"
    top = _build_unit(3.0)
    assert top["decision"] == "check" and top["rule_decision"] == "check"
    assert "первой странице Яндекса" in top["decision_reason"]
    assert any(r.startswith("сайт уже на первой странице Яндекса: показов 40") for r in top["reasons"])
    assert top["priority"] == base["priority"]  # балла нет
    far = _build_unit(15.0)
    assert far["decision"] == "new" and any(r.startswith("есть показы в Яндексе") for r in far["reasons"])
    unknown = _build_unit(None)
    assert unknown["decision"] == "new" and any("средняя позиция: нет данных" in r for r in unknown["reasons"])
    human = _build_unit(3.0, reviews={"decision": "new", "reason": "страница услуги, статья о другом", "at": "x"})
    assert human["decision"] == "new" and human["review"]["applied"] is True


def test_failed_snapshot_write_is_contained(web, db, gw, on, monkeypatch):
    cid, _ = setup_client(web, db, gw)

    def broken(*a, **kw):
        raise ValueError("запись")

    monkeypatch.setattr(wq, "record", broken)
    api = QWm()
    counts = collect(gw, api)
    assert counts["error"] == 1 and snap(db, cid).error == "error"
    assert counts["queries_error"] == 1 and any(k.startswith("sitemap") for k in counts)  # шаги после запросов идут


def test_disconnect_scrubs_first_page_decision_reason_and_inputs(web, db, gw, monkeypatch):
    """Приемка PR 699, С8: причина решения «уже на первой странице Яндекса» тоже вывод из Вебмастера."""
    cid = _strategy_with_shows(web, db, gw, monkeypatch, position=3.0)
    before = db.scalar(select(Strategy).where(Strategy.client_id == cid))
    card = before.result["topics"][0]
    assert card["decision_reason"] == st.FIRST_PAGE_REASON
    sha, decision = before.plan_sha, card["decision"]
    conn_svc.revoke(db, cid)
    db.expire_all()
    after = db.scalar(select(Strategy).where(Strategy.client_id == cid))
    card = after.result["topics"][0]
    assert card["decision"] == decision and card["decision_reason"] == st.FIRST_PAGE_ERASED
    assert "Яндекс" not in str(after.result["topics"]) and "Вебмастер" not in str(after.result["topics"])
    assert {i["name"]: i for i in after.inputs}["yandex_queries"] == {"name": "yandex_queries", "status": "erased",
                                                                       "at": None}
    assert after.plan_sha == sha
    shown = web.get("/api/strategy").json()
    assert "Вебмастер" not in str(shown["strategy"]["result"]["topics"])
    assert shown["stale"] == []  # стирание версию устаревшей не делает


def test_human_decision_over_first_page_rule_is_scrubbed_too():
    card = _build_unit(3.0, reviews={"decision": "new", "reason": "статья о другом", "at": "x"})
    assert st.FIRST_PAGE_REASON in card["decision_reason"]
    cleaned = wq._scrub({"topics": [card], "yandex_queries": {"status": "ok"}})
    assert "Яндекс" not in str(cleaned["topics"]) and st.FIRST_PAGE_ERASED in cleaned["topics"][0]["decision_reason"]


def test_race_strategy_build_then_revoke_waits_and_scrubs(web, db, gw, monkeypatch):
    """Без FOR SHARE в by_key отзыв прошел бы мимо незафиксированной версии стратегии, и та осталась бы с данными
    Вебмастера (приемка PR 699, Ж1; тест приемщика)."""
    from echo_api import strategy_service as svc
    cid = _strategy_with_shows(web, db, gw, monkeypatch, position=14.0)
    user = db.scalar(select(Connection.created_by).where(Connection.client_id == cid))
    db.commit()
    engine = create_engine(database_url(), poolclass=NullPool)
    a, b = Session(engine), Session(engine)
    try:
        row = svc.build(a, cid, user)
        a.flush()
        assert row.result["topics"][0]["yandex"] is not None
        th = threading.Thread(target=lambda: conn_svc.revoke(b, cid))
        th.start()
        time.sleep(1.0)
        waited = th.is_alive()
        a.commit()
        th.join(10)
    finally:
        a.close()
        b.close()
        engine.dispose()
    assert waited, "отзыв не ждал сборки стратегии"
    db.expire_all()
    left = [s.version for s in db.scalars(select(Strategy).where(Strategy.client_id == cid))
            if s.result["topics"][0]["yandex"] is not None]
    assert left == []



# ---- дополнительная проверка PR 699, P2: ответ, запрошенный прежним токеном ---------------------------------------


class SwapWm(QWm):
    """Пока идет запрос популярных запросов, в другой сессии происходит действие с подключением (смена аккаунта,
    отзыв и повторное подключение): ответ приходит уже после него."""

    def __init__(self, during, rows=None, fail=None):
        super().__init__(rows)
        self.during, self.fail_with = during, fail

    def webmaster_popular_queries(self, token, host_id, date_from, date_to):
        self.during()
        if self.fail_with is not None:
            raise self.fail_with
        return super().webmaster_popular_queries(token, host_id, date_from, date_to)


def _relogin(cid, uid, revoke_first=False):
    from echo_api import yandex_oauth as y

    def act():
        with session_factory()() as s:
            conn = s.scalar(select(Connection).where(Connection.client_id == cid))
            user = conn.created_by
            if revoke_first:
                conn_svc.revoke(s, cid)
            conn_svc.save_tokens(s, cid, user, uid or conn.provider_uid, y.Tokens("NEW", "R9", 9999999999, None))
            s.commit()
    return act


@pytest.mark.parametrize("revoke_first, other_account", [(False, True), (True, False), (True, True)])
def test_answer_fetched_with_old_token_is_not_stored_after_relogin(web, db, gw, on, revoke_first, other_account):
    cid, _ = setup_client(web, db, gw)
    collect(gw, QWm())  # прежний снимок прежнего подключения
    old = [r["query"] for r in snap(db, cid).rows]
    act = _relogin(cid, "other-uid" if other_account else None, revoke_first)
    counts = collect(gw, SwapWm(act, rows=[{"query": "старый ответ", "shows": 9, "clicks": 0, "position": 2.0}]),
                     force=True)
    assert counts["queries_reissued"] == 1
    row = snap(db, cid)
    if other_account or revoke_first:
        assert row is None  # стерто при смене аккаунта или отзыве, старый ответ не лег
    else:
        assert [r["query"] for r in row.rows] == old


def test_error_fetched_with_old_token_is_not_stored_after_relogin(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    counts = collect(gw, SwapWm(_relogin(cid, "other-uid"), fail=ApiError("forbidden")))
    assert counts["queries_forbidden"] == 1
    assert snap(db, cid) is None  # отказ прежнего аккаунта не пишется новому


def test_token_refresh_by_same_account_after_request_is_refused_then_collected_next_run(web, db, gw, on):
    """Обновление токена тем же аккаунтом во время запроса тоже меняет поколение: снимок не ложится (осторожная
    сторона), следующий прогон собирает его: попытка не отмечена, пауза 20 часов не действует."""
    cid, _ = setup_client(web, db, gw)

    def refresh():
        with session_factory()() as s:
            s.execute(update(Connection).where(Connection.client_id == cid).values(refreshed_at=now()))
            s.commit()

    counts = collect(gw, SwapWm(refresh))
    assert counts["queries_reissued"] == 1 and snap(db, cid) is None
    counts = collect(gw, QWm())
    assert counts["queries_ok"] == 1


def test_record_without_generation_is_refused(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    assert wq.record(db, cid, HOST, {"rows": QWm().rows}, P, now(), issued=None) == "reissued"
    assert wq.record_error(db, cid, HOST, "error", now(), issued=None) is False
    gen = wq.generation(db, cid)
    assert wq.generation(db, cid, b"other blob") is None
    assert gen is not None and wq.record(db, cid, HOST, {"rows": QWm().rows}, P, now(), issued=gen) == "ok"


def test_race_new_tokens_wait_for_snapshot_write_then_erase(web, db, gw, on):
    """save_tokens другого аккаунта (FOR UPDATE строки подключения) ждет записи снимка под FOR SHARE и стирает его."""
    from echo_api import yandex_oauth as y
    cid, _ = setup_client(web, db, gw)
    user = db.scalar(select(Connection.created_by).where(Connection.client_id == cid))
    db.commit()
    engine = create_engine(database_url(), poolclass=NullPool)
    c = Session(engine)
    assert wq.record(c, cid, HOST, {"rows": QWm().rows}, P, now(), issued=wq.generation(c, cid)) == "ok"

    def relogin():
        with Session(engine) as r:
            conn_svc.save_tokens(r, cid, user, "other-uid", y.Tokens("NEW", "R9", 9999999999, None))
            r.commit()

    th = threading.Thread(target=relogin)
    th.start()
    time.sleep(1.0)
    waited = th.is_alive()
    c.commit()
    c.close()
    th.join(10)
    engine.dispose()
    assert waited, "смена аккаунта не ждала записи снимка"
    assert snap(db, cid) is None


def test_generation_is_per_client(web, db, gw, on):
    """Смена аккаунта у другого клиента не трогает поколение и снимок этого (изоляция, самопроверка п. 3)."""
    from fastapi.testclient import TestClient

    from echo_api import yandex_oauth as y
    from echo_api.main import app
    cid, _ = setup_client(web, db, gw)
    gw.info = y.YandexUser("2002", "petr", "Петр")
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    other_id = other.get("/api/me").json()["client"]["id"]
    assert str(other_id) != str(cid)
    mine = wq.generation(db, cid)
    db.rollback()
    conn = db.scalar(select(Connection).where(Connection.client_id == other_id))
    conn_svc.save_tokens(db, other_id, conn.created_by, "third-uid", y.Tokens("X", "R", 9999999999, None))
    db.commit()
    assert wq.generation(db, cid) == mine
    counts = collect(gw, QWm())
    assert counts["queries_ok"] == 1 and snap(db, cid).rows
