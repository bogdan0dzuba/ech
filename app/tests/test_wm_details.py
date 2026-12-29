"""Подробности Яндекс Вебмастера (Issue #973, этап 2, пакет П5 OpenSEO): коды проблем, события страниц с причиной
исключения, внешние ссылки. Разбор ответов API (подмена на уровне запросов), шаг details сборщика (подмена YandexApi),
снимки wm_snapshot, тексты простыми словами и маршрут админки. Яндекс подменен, живых вызовов нет; формы ответов по
исследованию T1 (документация Вебмастера v4), живьем не проверены. Приемочные сценарии T1 (1)-(6) отмечены в именах."""
import json
import re
import uuid
from collections import Counter
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from test_admin_ai_keys import client_user, staff_user
from test_admin_clients_overview import boss
from test_client_stage import make
from test_webmaster_collect import HOST, FakeSite, FakeWm, collect, metric, setup_client
from test_webmaster_sitemap_api import BASE, api_with

from echo_api import webmaster_collect as wc
from echo_api import wm_details as wd
from echo_api import wm_texts
from echo_api.collect_budget import ClientTimeout
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import Site, WmSnapshot, WmSync, now
from echo_api.webmaster_collect import ClientRun
from echo_api.yandex_api import MAX_URL_LEN, ApiError

H = {"Origin": ORIGIN}
SITE = "https://example.ru"
T0 = now().replace(microsecond=0) - timedelta(days=40)  # прогоны идут в прошлом: будущая дата данных не принимается

# перечень кодов проблем диагностики из исследования T1 (ApiSiteProblemTypeEnum, проверено 18.12.2026)
T1_PROBLEMS = {
    "FATAL": ["CONNECT_FAILED", "DISALLOWED_IN_ROBOTS", "DNS_ERROR", "MAIN_PAGE_ERROR", "THREATS"],
    "CRITICAL": ["INSIGNIFICANT_CGI_PARAMETER", "SLOW_AVG_RESPONSE_TIME", "SSL_CERTIFICATE_ERROR", "URL_ALERT_4XX",
                 "URL_ALERT_5XX"],
    "POSSIBLE_PROBLEM": ["DISALLOWED_URLS_ALERT", "DOCUMENTS_MISSING_DESCRIPTION", "DOCUMENTS_MISSING_TITLE",
                         "DUPLICATE_CONTENT_ATTRS", "DUPLICATE_PAGES", "ERROR_IN_ROBOTS_TXT", "ERRORS_IN_SITEMAPS",
                         "FAVICON_ERROR", "MAIN_MIRROR_IS_NOT_HTTPS", "MAIN_PAGE_REDIRECTS",
                         "NO_METRIKA_COUNTER_BINDING", "NO_METRIKA_COUNTER_CRAWL_ENABLED", "NO_ROBOTS_TXT",
                         "NO_SITEMAPS", "NO_SITEMAP_MODIFICATIONS", "NON_WORKING_VIDEO", "SOFT_404",
                         "TOO_MANY_DOMAINS_ON_SEARCH", "VIDEOHOST_OFFER_FAILED", "VIDEOHOST_OFFER_IS_NEEDED",
                         "VIDEOHOST_OFFER_NEED_PAPER"],
    "RECOMMENDATION": ["BIG_FAVICON_ABSENT", "FAVICON_PROBLEM", "NO_METRIKA_COUNTER", "NO_REGIONS", "NOT_IN_SPRAV",
                       "NOT_MOBILE_FRIENDLY", "VYGODA_POSSIBLE_ACTIVATION"],
}
T1_REASONS = ["NOTHING_FOUND", "HOST_ERROR", "REDIRECT_NOTSEARCHABLE", "HTTP_ERROR", "NOT_CANONICAL", "NOT_MAIN_MIRROR",
              "PARSER_ERROR", "ROBOTS_HOST_ERROR", "ROBOTS_URL_ERROR", "DUPLICATE", "LOW_QUALITY", "CLEAN_PARAMS",
              "NO_INDEX", "OTHER"]


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("ECHO_WM_DETAILS", "on")


# ---- подмены и помощники ---------------------------------------------------------------------------------------


def ev(url, event="REMOVED_FROM_SEARCH", date="2026-12-17T00:00:00+03:00", **kw):
    """Строка события в том виде, в каком ее отдает YandexApi.webmaster_events."""
    row = {"url": url, "title": "Страница", "event_date": date, "last_access": "2026-12-16T00:00:00+03:00",
           "event": event, "excluded_url_status": None, "bad_http_status": None, "target_url": None}
    row.update(kw)
    return row


def link(source, destination=SITE + "/a", **kw):
    row = {"source_url": source, "destination_url": destination, "discovery_date": "2026-12-10T00:00:00+03:00",
           "source_last_access_date": "2026-12-15T00:00:00+03:00"}
    row.update(kw)
    return row


def paged(rows, count=None, truncated=False, bad=0, repeats=0):
    return {"rows": rows, "count": len(rows) if count is None else count, "read": len(rows), "pages": 1, "bad": bad,
            "repeats": repeats, "truncated": truncated}


def problems(*items):
    return [{"code": c, "severity": s, "state": st, "last_state_update": "2026-12-17T00:00:00+03:00"}
            for c, s, st in items]


class DWm(FakeWm):
    """FakeWm с методами подробностей: результат задан заранее, вызов записывается (имя, токен, сайт, страниц)."""

    def __init__(self):
        super().__init__()
        self.ev = paged([ev(SITE + "/old", excluded_url_status="NO_INDEX"),
                         ev(SITE + "/new", event="APPEARED_IN_SEARCH", date="2026-12-18T00:00:00+03:00")])
        self.ln = paged([link("https://blog.other.test/post", SITE + "/a"),
                         link("https://blog.other.test/other", SITE + "/b"), link("https://news.example.test/x")])
        self.hist = {"points": [{"date": "2026-12-16", "value": 11}, {"date": "2026-12-17", "value": 12}], "bad": 0,
                     "repeats": 0}
        self.diag = {"FATAL": 1, "CRITICAL": 0, "POSSIBLE_PROBLEM": 1, "RECOMMENDATION": 0, "checked": 4,
                     "undefined": 1, "unchecked": frozenset({"RECOMMENDATION"}), "bad_codes": 0,
                     "problems": problems(("NO_SITEMAPS", "FATAL", "PRESENT"),
                                          ("SOFT_404", "POSSIBLE_PROBLEM", "PRESENT"),
                                          ("NO_REGIONS", "RECOMMENDATION", "UNDEFINED"),
                                          ("DNS_ERROR", "FATAL", "ABSENT"), ("BRAND_NEW_CODE", "CRITICAL", "PRESENT"))}

    def webmaster_events(self, token, host_id, pages=5, check=None):
        if check is not None:
            check()
        self._hit("events", token, host_id, (pages,))
        return dict(self.ev)

    def webmaster_links_samples(self, token, host_id, pages=2, check=None):
        if check is not None:
            check()
        self._hit("links_samples", token, host_id, (pages,))
        return dict(self.ln)

    def webmaster_links_history(self, token, host_id):
        self._hit("links_history", token, host_id)
        return dict(self.hist)

    def webmaster_diagnostics(self, token, host_id):
        self._hit("diagnostics", token, host_id)
        return dict(self.diag)


def snap(db, cid, kind):
    db.expire_all()
    return db.scalar(select(WmSnapshot).where(WmSnapshot.client_id == cid, WmSnapshot.kind == kind))


def details_calls(api):
    return [n for n in api.names() if n in ("events", "links_samples", "links_history")]


def fail_then_collect(gw, api, kind_name, error, at):
    api.fail[kind_name] = error
    return collect(gw, api, clock=lambda: at, force=True)


# ---- тексты ----------------------------------------------------------------------------------------------------


def test_every_t1_problem_code_has_a_text():
    codes = [c for group in T1_PROBLEMS.values() for c in group]
    assert len(codes) == len(set(codes)) == 38
    for code in codes:
        got = wm_texts.problem(code)
        assert got["known"] is True and got["title"] and got["text"], code
    assert set(wm_texts.PROBLEM_TEXTS) == set(codes)  # лишних кодов в словаре нет, важность в нем не хранится


def test_every_t1_exclusion_reason_has_a_text_and_four_are_not_called_errors():
    for code in T1_REASONS:
        got = wm_texts.reason(code)
        assert got["known"] is True and got["code"] == code and got["title"] and got["text"], code
    assert set(wm_texts.REASON_TEXTS) == set(T1_REASONS)
    soft = ("NOT_CANONICAL", "REDIRECT_NOTSEARCHABLE", "NO_INDEX", "CLEAN_PARAMS")
    for code in soft:
        got = wm_texts.reason(code)
        assert got["may_be_intentional"] is True, code  # может быть намеренной настройкой
        assert "ошибк" not in (got["title"] + got["text"]).lower(), code
    assert all(wm_texts.reason(c)["may_be_intentional"] is False for c in T1_REASONS if c not in soft)


def test_texts_have_no_forbidden_letter_or_promises():
    every = [t for pair in wm_texts.PROBLEM_TEXTS.values() for t in pair]
    every += [t for triple in wm_texts.REASON_TEXTS.values() for t in triple[:2]]
    for item in every:
        assert "ё" not in item.lower()
        assert not re.search(r"гаранти|обязательно вырастет|топ-?\d|первых позиц|увеличит трафик", item.lower()), item


def test_unknown_codes_are_shown_as_codes_with_no_description():
    got = wm_texts.problem("BRAND_NEW_CODE")
    assert got == {"known": False, "title": "BRAND_NEW_CODE",
                   "text": "Яндекс сообщает о проблеме с кодом BRAND_NEW_CODE, описания у нас пока нет."}
    assert wm_texts.reason("FUTURE_STATUS")["known"] is False
    assert "FUTURE_STATUS" in wm_texts.reason("FUTURE_STATUS")["text"]
    assert wm_texts.problem(None)["known"] is False and wm_texts.problem("bad code!")["title"] == "?"


# ---- разбор ответов Яндекса ------------------------------------------------------------------------------------


def test_diagnostics_problems_sc1_present_absent_undefined_new_code_and_different_severity():
    """Сценарий (1): PRESENT, ABSENT, UNDEFINED, новый код и важность, которая отличается от таблицы справочника."""
    reply = {"problems": {
        "NO_SITEMAPS": {"severity": "FATAL", "state": "PRESENT", "last_state_update": "2026-12-17T00:00:00.000+03:00"},
        "SOFT_404": {"severity": "POSSIBLE_PROBLEM", "state": "ABSENT", "last_state_update": "2026-12-01T10:00:00Z"},
        "NO_REGIONS": {"severity": "RECOMMENDATION", "state": "UNDEFINED"},
        "NEW_FUTURE_2X": {"severity": "BRAND_NEW_LEVEL", "state": "ABSENT", "last_state_update": "вчера"},
        "BAD code": {"severity": "FATAL", "state": "PRESENT"},
        "lower_case": {"severity": "FATAL", "state": "ABSENT"},
        "X" * 65: {"severity": "FATAL", "state": "ABSENT"},
        "WEIRD_STATE": {"severity": "x" * 40, "state": "SOMETHING"},
    }}
    # PRESENT с кодом не по форме все равно считается в счетчиках важности (поведение счетчиков не менялось)
    api, rec = api_with((200, reply))
    got = api.webmaster_diagnostics("T", HOST)
    by_code = {p["code"]: p for p in got["problems"]}
    assert set(by_code) == {"NO_SITEMAPS", "SOFT_404", "NO_REGIONS", "NEW_FUTURE_2X", "WEIRD_STATE"}
    assert got["bad_codes"] == 3  # «BAD code», lower_case, код длиннее 64 знаков
    assert by_code["NO_SITEMAPS"] == {"code": "NO_SITEMAPS", "severity": "FATAL", "state": "PRESENT",
                                      "last_state_update": "2026-12-17T00:00:00+03:00"}
    assert by_code["SOFT_404"]["state"] == "ABSENT"
    assert by_code["SOFT_404"]["last_state_update"].startswith("2026-12-01")
    assert by_code["NO_REGIONS"]["state"] == "UNDEFINED" and by_code["NO_REGIONS"]["last_state_update"] is None
    assert by_code["NEW_FUTURE_2X"]["severity"] == "BRAND_NEW_LEVEL"
    assert by_code["NEW_FUTURE_2X"]["last_state_update"] is None
    assert by_code["WEIRD_STATE"]["severity"] is None and by_code["WEIRD_STATE"]["state"] is None
    assert got["FATAL"] == 2  # счетчики прежние: PRESENT с важностью FATAL (в том числе «BAD code»)
    assert rec.calls[1][:2] == ("GET", BASE + "diagnostics")


def test_diagnostics_counters_do_not_change_and_unknown_present_severity_still_fails():
    api, _ = api_with((200, {"problems": {"A": {"severity": "NEW_LEVEL", "state": "PRESENT"}}}))
    with pytest.raises(ApiError) as e:
        api.webmaster_diagnostics("T", HOST)
    assert e.value.code == "bad_response"


def page_of(rows, count):
    return (200, {"count": count, "samples": rows})


def sample(i, **kw):
    row = {"url": "https://example.ru/p%d" % i, "title": "T%d" % i, "event_date": "2026-12-17T00:00:00.000+03:00",
           "last_access": "2026-12-16T00:00:00.000+03:00", "event": "REMOVED_FROM_SEARCH"}
    row.update(kw)
    return row


def test_events_request_and_row_parsing_sc2():
    """Сценарий (2): исключение и возврат одного URL с разным временем, причина есть и ее нет."""
    rows = [
        sample(1, excluded_url_status="NO_INDEX", bad_http_status=404, target_url="https://example.ru/t"),
        sample(1, event="APPEARED_IN_SEARCH", event_date="2026-12-18T12:00:00.000+03:00"),
        sample(2, event="SOMETHING_NEW"),  # неизвестное будущее событие сохраняется кодом
        sample(3, event="removed"),  # не по форме: строка пропускается
        sample(4, url="ftp://example.ru/x"), sample(5, url="https://example.ru/a b"), sample(6, url=None),
        sample(7, url="https://example.ru/" + "a" * MAX_URL_LEN),
        sample(8, excluded_url_status="not valid", bad_http_status=99),
        sample(9, bad_http_status=600), sample(10, bad_http_status="404"), sample(11, bad_http_status=True),
        "строка", None,
        sample(12, title="a\x00b\x07c\n d" + "я" * 400, target_url="javascript:alert(1)"),
    ]
    api, rec = api_with(page_of(rows, 15))
    got = api.webmaster_events("T", HOST)
    assert rec.calls[1][1] == BASE + "search-urls/events/samples/?offset=0&limit=100"
    assert got["count"] == 15 and got["read"] == 15 and got["truncated"] is False and got["pages"] == 1
    by = {(r["url"], r["event"]): r for r in got["rows"]}
    first = by[("https://example.ru/p1", "REMOVED_FROM_SEARCH")]
    assert (first["excluded_url_status"], first["bad_http_status"], first["target_url"]) == ("NO_INDEX", 404,
                                                                                            "https://example.ru/t")
    back = by[("https://example.ru/p1", "APPEARED_IN_SEARCH")]  # тот же адрес, событие позже и без причины
    assert back["excluded_url_status"] is None and back["event_date"].startswith("2026-12-18T12:00:00")
    assert ("https://example.ru/p2", "SOMETHING_NEW") in by
    assert not any(u.endswith(("/p3", "/p4", "/p6")) or " " in u for u, _ in by)
    assert not [u for u, _ in by if len(u) > MAX_URL_LEN]
    assert by[("https://example.ru/p8", "REMOVED_FROM_SEARCH")]["excluded_url_status"] is None
    assert by[("https://example.ru/p8", "REMOVED_FROM_SEARCH")]["bad_http_status"] is None
    for n in (9, 10, 11):
        assert by[("https://example.ru/p%d" % n, "REMOVED_FROM_SEARCH")]["bad_http_status"] is None
    last = by[("https://example.ru/p12", "REMOVED_FROM_SEARCH")]
    assert "\x00" not in last["title"] and "\x07" not in last["title"] and len(last["title"]) == 300
    assert last["title"].startswith("abc d") and last["target_url"] is None
    assert got["bad"] == 7  # p3, p4, p5, p6, p7 (длинный адрес), строка не словарь и None


def test_events_paging_cap_sets_truncated_sc3():
    """Сценарий (3): частичная пагинация: прочитали две страницы из трех по нашему пределу, сохранили полноту как «не
    полностью»."""
    page1 = page_of([sample(i) for i in range(100)], 250)
    page2 = page_of([sample(i) for i in range(100, 200)], 250)
    api, rec = api_with(page1, page2)
    got = api.webmaster_events("T", HOST, pages=2)
    urls = [c[1] for c in rec.calls[1:]]
    assert urls == [BASE + "search-urls/events/samples/?offset=0&limit=100",
                    BASE + "search-urls/events/samples/?offset=100&limit=100"]
    assert got["count"] == 250 and got["read"] == 200 and len(got["rows"]) == 200 and got["truncated"] is True
    # count достигнут на последней разрешенной странице: не обрезано
    api, _ = api_with(page_of([sample(i) for i in range(100)], 100))
    assert api.webmaster_events("T", HOST, pages=5)["truncated"] is False
    # пустая страница это конец, даже если count больше (Яндекс сам не дал больше)
    api, rec = api_with(page_of([sample(1)], 500), page_of([], 500))
    got = api.webmaster_events("T", HOST)
    assert got["truncated"] is False and got["count"] == 500 and len(rec.calls) == 3 and len(got["rows"]) == 1
    # без count: короткая страница это конец; полная страница на пределе: возможно есть еще
    api, _ = api_with((200, {"samples": [sample(1)]}))
    assert api.webmaster_events("T", HOST)["truncated"] is False
    api, _ = api_with((200, {"samples": [sample(i) for i in range(100)]}))
    got = api.webmaster_events("T", HOST, pages=1)
    assert got["truncated"] is True and got["count"] is None


def test_events_repeated_page_stops_and_is_truncated_exact_repeats_counted():
    rows = [sample(i) for i in range(100)]
    api, rec = api_with(page_of(rows, 1000), page_of(rows, 1000), page_of(rows, 1000))
    got = api.webmaster_events("T", HOST, pages=5)
    assert len(rec.calls) == 3 and got["truncated"] is True and got["repeats"] == 100 and len(got["rows"]) == 100
    api, _ = api_with(page_of([sample(1), sample(1)], 2))
    got = api.webmaster_events("T", HOST)
    assert len(got["rows"]) == 1 and got["repeats"] == 1


@pytest.mark.parametrize("body", [{}, {"samples": {}}, {"count": 3}, []])
def test_events_wrong_shape_is_bad_response(body):
    api, _ = api_with((200, body))
    with pytest.raises(ApiError) as e:
        api.webmaster_events("T", HOST)
    assert e.value.code == "bad_response"


def test_events_budget_check_runs_before_every_page():
    calls = []
    api, rec = api_with(page_of([sample(i) for i in range(100)], 300),
                        page_of([sample(i) for i in range(100, 200)], 300))

    def check():
        calls.append(1)
        if len(calls) == 2:
            raise ClientTimeout()

    with pytest.raises(ClientTimeout):
        api.webmaster_events("T", HOST, pages=5, check=check)
    assert len(calls) == 2 and len(rec.calls) == 2  # номер пользователя и первая страница; вторая не начата


def test_links_samples_request_and_parsing_sc6_source_is_not_requested():
    """Сценарий (6): ссылки: назначение обязано быть адресом, источник только хранится (его никто не запрашивает)."""
    rows = [{"source_url": "https://blog.other.test/a", "destination_url": "https://example.ru/x",
             "discovery_date": "2026-12-10T00:00:00.000+03:00",
             "source_last_access_date": "2026-12-12T00:00:00.000+03:00"},
            {"source_url": "javascript:alert(1)", "destination_url": "https://example.ru/y"},
            {"source_url": "https://blog.other.test/" + "a" * 2100, "destination_url": "https://example.ru/z"},
            {"source_url": "https://s.test/\x00", "destination_url": "https://example.ru/n"},
            {"source_url": "https://s.test/ok", "destination_url": None}, 7]
    api, rec = api_with((200, {"count": 6, "links": rows}))
    got = api.webmaster_links_samples("T", HOST)
    assert rec.calls[1][1] == BASE + "links/external/samples/?offset=0&limit=100"
    assert [r["destination_url"] for r in got["rows"]] == ["https://example.ru/x", "https://example.ru/y",
                                                           "https://example.ru/z", "https://example.ru/n"]
    assert [r["source_url"] for r in got["rows"]] == ["https://blog.other.test/a", None, None, None]
    assert got["bad"] == 2 and got["truncated"] is False
    assert set(got["rows"][0]) == {"source_url", "destination_url", "discovery_date", "source_last_access_date"}
    # источник ссылки не открывался: кроме номера пользователя ушел один вызов, на страницу образцов
    assert [c[1] for c in rec.calls][1:] == [BASE + "links/external/samples/?offset=0&limit=100"]


def test_links_samples_page_limit_defaults_to_two_in_collector():
    assert wc.LINKS_PAGES == 2 and wc.EVENTS_PAGES == 5 and wc.DETAILS_GAP == timedelta(hours=20)
    pages = [(200, {"count": 900, "links": [link("https://s%d.test/%d" % (p, i), SITE + "/d%d_%d" % (p, i))
                                            for i in range(100)]}) for p in range(2)]
    api, rec = api_with(*pages)
    got = api.webmaster_links_samples("T", HOST, pages=wc.LINKS_PAGES)
    assert len(rec.calls) == 3 and got["truncated"] is True and got["count"] == 900 and len(got["rows"]) == 200


def hist(*points):
    return (200, {"indicators": {"LINKS_TOTAL_COUNT": [{"date": d, "value": v} for d, v in points]}})


def test_links_history_value_as_string_or_number_and_two_measurements_a_day_sc4():
    """Сценарий (4): value строкой и числом, два замера за один день: последняя точка, не сумма."""
    api, rec = api_with(hist(("2026-12-17T00:00:00.000+03:00", 12), ("2026-12-16T00:00:00.000+03:00", "11"),
                             ("2026-12-17T10:00:00.000+03:00", "15"), ("2026-12-18", 20), ("2026-12-19", 12.5),
                             ("2026-12-20", "abc"), ("2026-12-21", True), ("2026-12-22", -1), ("2026-12-23", None),
                             ("вчера", 5), ("2026-13-45", 5), ("2026-12-24", "٣٣"), ("2026-12-25", "12 ")))
    got = api.webmaster_links_history("T", HOST)
    assert rec.calls[1][1] == BASE + "links/external/history/?indicator=LINKS_TOTAL_COUNT"
    assert got["points"] == [{"date": "2026-12-16", "value": 11}, {"date": "2026-12-17", "value": 15},
                             {"date": "2026-12-18", "value": 20}]
    assert got["repeats"] == 1 and got["bad"] == 9


def test_links_history_is_ascending_trimmed_to_400_latest_and_empty_is_not_zero():
    day0 = datetime(2025, 1, 1).date()
    series = [((day0 + timedelta(days=i)).isoformat(), i) for i in range(500)][::-1]  # по убыванию дат
    api, _ = api_with(hist(*series))
    got = api.webmaster_links_history("T", HOST)
    assert len(got["points"]) == 400 and got["points"][0]["value"] == 100 and got["points"][-1]["value"] == 499
    assert [p["date"] for p in got["points"]] == sorted(p["date"] for p in got["points"])
    api, _ = api_with(hist())
    assert api.webmaster_links_history("T", HOST) == {"points": [], "bad": 0, "repeats": 0}  # пустой ряд, не ноль точек


@pytest.mark.parametrize("body", [{}, {"indicators": []}, {"indicators": {}}, {"indicators": {"LINKS_TOTAL_COUNT": {}}},
                                  {"indicators": {"OTHER": []}}, []])
def test_links_history_wrong_shape_is_bad_response(body):
    api, _ = api_with((200, body))
    with pytest.raises(ApiError) as e:
        api.webmaster_links_history("T", HOST)
    assert e.value.code == "bad_response"


@pytest.mark.parametrize("call", ["webmaster_events", "webmaster_links_samples", "webmaster_links_history"])
@pytest.mark.parametrize("reply, code", [((403, {"error_code": "ACCESS_FORBIDDEN"}), "forbidden"),
                                         ((403, {"error_code": "INVALID_OAUTH_TOKEN"}), "token_rejected"),
                                         ((404, {"error_code": "HOST_NOT_FOUND"}), "host_not_found"),
                                         ((500, {}), "unavailable"), (ApiError("rate_limited", 90), "rate_limited")])
def test_new_methods_map_errors_like_other_webmaster_calls_sc5(call, reply, code):
    api, _ = api_with(reply)
    with pytest.raises(ApiError) as e:
        getattr(api, call)("T", HOST)
    assert e.value.code == code


# ---- запись снимков --------------------------------------------------------------------------------------------


def test_snapshot_constraints_and_error_keeps_previous_data(db):
    cid = make(db, "Клиент")
    assert wd.record_ok(db, cid, "events", HOST, {"rows": [1]}, 7, True, T0) is True
    db.commit()
    assert wd.record_error(db, cid, "events", HOST, "forbidden", T0 + timedelta(hours=1)) is True
    db.commit()
    row = snap(db, cid, "events")
    assert (row.status, row.error, row.api_count, row.truncated, row.items) == ("error", "forbidden", 7, True,
                                                                                 {"rows": [1]})
    assert row.fetched_at == T0 and row.attempted_at == T0 + timedelta(hours=1)
    wd.record_ok(db, cid, "events", HOST, {"rows": []}, 0, False, T0 + timedelta(hours=2))
    db.commit()
    row = snap(db, cid, "events")
    assert (row.status, row.error, row.api_count, row.items) == ("ok", None, 0, {"rows": []})
    # запись старше записанной отбрасывается (параллельный прогон новее)
    assert wd.record_ok(db, cid, "events", HOST, {"rows": [9]}, 1, False, T0) is False
    assert wd.record_error(db, cid, "events", HOST, "error", T0) is False
    db.commit()
    assert snap(db, cid, "events").items == {"rows": []}
    # код вне закрытого списка превращается в error
    wd.record_error(db, cid, "links_history", HOST, "SECRET text", T0)
    db.commit()
    assert snap(db, cid, "links_history").error == "error"
    # снимок другого сайта при ошибке не переносит чужие данные
    wd.record_error(db, cid, "events", "https:other.ru:443", "not_found", T0 + timedelta(hours=3))
    db.commit()
    row = snap(db, cid, "events")
    assert (row.host_id, row.items, row.fetched_at, row.api_count, row.truncated) == ("https:other.ru:443", None, None,
                                                                                      None, False)
    for bad in ({"kind": "other"}, {"status": "weird"}, {"status": "error", "error": None},
                {"status": "ok", "error": "forbidden"}, {"status": "ok", "fetched_at": None}):
        values = {"client_id": cid, "host_id": HOST, "kind": "diagnostics", "attempted_at": T0, "fetched_at": T0,
                  "status": "ok", "error": None, "truncated": False}
        values.update(bad)
        db.execute(text("DELETE FROM wm_snapshot WHERE kind = 'diagnostics'"))
        with pytest.raises(IntegrityError):
            db.add(WmSnapshot(**values))
            db.flush()
        db.rollback()
    with pytest.raises(ValueError):
        wd.record_ok(db, cid, "nothing", HOST, {}, None, False, T0)


def test_unique_per_client_and_kind_and_cascade_with_client(db):
    a, b = make(db, "А"), make(db, "Б")
    for cid in (a, b):
        wd.record_ok(db, cid, "events", HOST, {"rows": []}, None, False, T0)
    db.commit()
    assert db.scalar(text("SELECT count(*) FROM wm_snapshot")) == 2
    db.execute(text("DELETE FROM client WHERE id = :c"), {"c": a})
    db.commit()
    assert db.scalar(text("SELECT count(*) FROM wm_snapshot")) == 1


# ---- сборщик: источник diagnostics и шаг details ---------------------------------------------------------------


def test_diagnostics_snapshot_is_written_from_the_same_answer_without_extra_call_sc1(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = DWm()
    counts = collect(gw, api, clock=lambda: T0)
    assert counts["diagnostics_ok"] == 1 and counts["details_diagnostics_ok"] == 1
    assert api.names().count("diagnostics") == 1  # лишнего вызова нет
    row = snap(db, cid, "diagnostics")
    assert (row.status, row.host_id, row.truncated, row.api_count) == ("ok", HOST, False, None)
    assert row.fetched_at == T0 and row.attempted_at == T0
    assert {p["code"] for p in row.items["problems"]} == {"NO_SITEMAPS", "SOFT_404", "NO_REGIONS", "DNS_ERROR",
                                                          "BRAND_NEW_CODE"}  # новый код сохранен как код
    assert row.items["bad_codes"] == 0
    # счетчики site_metric прежние
    assert metric(db, cid, "diagnostics").data == {"problems_fatal": 1, "problems_critical": 0,
                                                   "problems_possible": 1, "problems_recommendation": None}
    # новое чтение заменяет items целиком
    api.diag = dict(api.diag, problems=problems(("NO_ROBOTS_TXT", "POSSIBLE_PROBLEM", "PRESENT")))
    collect(gw, api, clock=lambda: T0 + timedelta(hours=7))
    assert [p["code"] for p in snap(db, cid, "diagnostics").items["problems"]] == ["NO_ROBOTS_TXT"]


def test_diagnostics_failure_keeps_previous_snapshot_and_nothing_checked_still_stores_codes(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = DWm()
    collect(gw, api, clock=lambda: T0)
    before = snap(db, cid, "diagnostics").items
    api.fail["diagnostics"] = ApiError("unavailable")
    counts = collect(gw, api, clock=lambda: T0 + timedelta(hours=7))
    row = snap(db, cid, "diagnostics")
    assert counts["diagnostics_yandex_unavailable"] == 1
    assert (row.status, row.error, row.items, row.fetched_at) == ("error", "yandex_unavailable", before, T0)
    # Яндекс ничего не проверил (все UNDEFINED): числа не пишутся, а снимок кодов с состоянием UNDEFINED остается
    api.fail.pop("diagnostics")
    api.diag = dict(api.diag, checked=0, problems=problems(("DNS_ERROR", "FATAL", "UNDEFINED")))
    counts = collect(gw, api, clock=lambda: T0 + timedelta(hours=14))
    assert counts["diagnostics_empty"] == 1
    assert snap(db, cid, "diagnostics").items["problems"][0]["state"] == "UNDEFINED"


def test_details_collects_three_kinds_with_own_site_rows_only_sc2_sc3_sc4_sc6(web, db, gw, on):
    cid, token = setup_client(web, db, gw)
    api = DWm()
    api.ev = paged([
        ev(SITE + "/a", event="REMOVED_FROM_SEARCH", date="2026-12-10T00:00:00+03:00", excluded_url_status="NO_INDEX"),
        ev(SITE + "/a", event="APPEARED_IN_SEARCH", date="2026-12-12T00:00:00+03:00"),  # позже: остается она
        ev(SITE + "/b", event="APPEARED_IN_SEARCH", date="2026-12-11T00:00:00+03:00"),
        ev(SITE + "/b", event="REMOVED_FROM_SEARCH", date="2026-12-09T00:00:00+03:00", excluded_url_status="DUPLICATE"),
        ev("https://www.example.ru/w", target_url="https://other.test/x"),  # свой сайт (без www), чужая цель
        ev(SITE + "/t", target_url="https://example.ru/target", excluded_url_status="NOT_CANONICAL"),
        ev("https://blog.example.ru/sub"), ev("https://other.test/x"), ev("https://example.ru.evil.test/x"),
    ], count=40, truncated=True, bad=2, repeats=1)
    api.ln = paged([link("https://blog.other.test/p", SITE + "/a"), link("https://s.test/q", "https://other.test/z"),
                    link("https://s.test/r", "https://sub.example.ru/y"), link(None, SITE + "/c")], count=4)
    counts = collect(gw, api, clock=lambda: T0)
    assert (counts["details_ok"], counts["details_foreign"], counts["details_truncated"]) == (3, 3 + 2, 1), dict(counts)
    assert details_calls(api) == ["events", "links_samples", "links_history"]
    assert api.names().index("diagnostics") < api.names().index("events")
    calls = {c[0]: c for c in api.calls}
    assert calls["events"][1:] == (token, HOST, wc.EVENTS_PAGES) and calls["links_samples"][3] == wc.LINKS_PAGES
    row = snap(db, cid, "events")
    assert (row.status, row.api_count, row.truncated, row.host_id) == ("ok", 40, True, HOST)
    assert row.fetched_at == T0
    by = {r["url"]: r for r in row.items["rows"]}
    assert set(by) == {SITE + "/a", SITE + "/b", "https://www.example.ru/w", SITE + "/t"}
    assert by[SITE + "/a"]["event"] == "APPEARED_IN_SEARCH" and by[SITE + "/a"]["excluded_url_status"] is None
    assert by[SITE + "/b"]["event"] == "APPEARED_IN_SEARCH"  # из двух строк адреса остается поздняя по event_date
    assert by["https://www.example.ru/w"]["target_url"] is None  # цель на чужом сайте не хранится
    assert by[SITE + "/t"]["target_url"] == "https://example.ru/target"
    assert by[SITE + "/t"]["excluded_url_status"] == "NOT_CANONICAL"
    assert (row.items["foreign"], row.items["bad"], row.items["duplicates"]) == (3, 2, 3)
    assert [r["event_date"] for r in row.items["rows"]] == sorted((r["event_date"] for r in row.items["rows"]),
                                                                  reverse=True)
    links = snap(db, cid, "links_samples")
    assert [r["destination_url"] for r in links.items["rows"]] == [SITE + "/a", SITE + "/c"]
    assert links.items["rows"][1]["source_url"] is None and links.items["foreign"] == 2
    history = snap(db, cid, "links_history")
    assert history.items["points"] == [{"date": "2026-12-16", "value": 11}, {"date": "2026-12-17", "value": 12}]
    assert history.api_count is None and history.truncated is False


def test_events_duplicate_url_keeps_later_date_in_any_order():
    old = ev(SITE + "/a", date="2026-12-01T00:00:00+03:00", excluded_url_status="DUPLICATE")
    new = ev(SITE + "/a", event="APPEARED_IN_SEARCH", date="2026-12-05T00:00:00+03:00")
    for rows in ([old, new], [new, old]):
        got, foreign, repeats = wd.own_events(rows, "example.ru")
        assert [r["event"] for r in got] == ["APPEARED_IN_SEARCH"] and (foreign, repeats) == (0, 1)
    same = [ev(SITE + "/a", date="2026-12-01T00:00:00+03:00", event="E_ONE"),
            ev(SITE + "/a", date="2026-12-01T00:00:00+03:00", event="E_TWO")]
    assert [r["event"] for r in wd.own_events(same, "example.ru")[0]] == ["E_ONE"]  # равные даты: первая
    undated = [ev(SITE + "/a", date=None, event="E_ONE"),
               ev(SITE + "/a", date="2026-12-01T00:00:00+03:00", event="E_TWO")]
    assert [r["event"] for r in wd.own_events(undated, "example.ru")[0]] == ["E_TWO"]  # без даты уступает
    naive = [ev(SITE + "/a", date="2026-12-01T00:00:00", event="E_ONE"),
             ev(SITE + "/a", date="2026-12-02T00:00:00+03:00", event="E_TWO")]  # без пояса и с поясом сравниваются
    assert [r["event"] for r in wd.own_events(naive, "example.ru")[0]] == ["E_TWO"]


def test_foreign_host_rows_are_dropped_and_counted_but_never_fetched(web, db, gw, on):
    """Сценарий (6): чужой host не привязывается к клиенту; адреса источников ссылок не запрашиваются."""
    cid, _ = setup_client(web, db, gw)
    api = DWm()
    api.ev = paged([ev("https://other.test/x"), ev("http://example.ru/ok"), ev("https://EXAMPLE.ru/up")])
    api.ln = paged([link("https://spam.test/p", "https://other.test/y")])
    site = FakeSite()
    counts = collect(gw, api, fetch=site, clock=lambda: T0)
    assert counts["details_foreign"] == 2
    assert {r["url"] for r in snap(db, cid, "events").items["rows"]} == {"http://example.ru/ok", "https://EXAMPLE.ru/up"}
    assert snap(db, cid, "links_samples").items["rows"] == []  # ссылки на чужой сайт не наши
    assert not [u for u in site.calls if "spam.test" in u or "other.test" in u]  # сайты из ответов не запрашивались


def test_title_with_nul_and_control_characters_is_stored(web, db, gw, on):
    """Текст из Яндекса: NUL и управляющие символы убраны, предел 300, запись в PostgreSQL не падает (PR 422, 668)."""
    cid, _ = setup_client(web, db, gw)
    api = DWm()
    api.ev = paged([ev(SITE + "/nul", title="Заголовок\x00 с NUL\x01\x1f\u2028 и \ud800 суррогатом"),
                    ev(SITE + "/long", title="я" * 5000), ev(SITE + "/empty", title="\x00\x00"),
                    ev(SITE + "/%s" % ("x" * 2200)), ev(SITE + "/bad\x00url")])
    counts = collect(gw, api, clock=lambda: T0)
    assert counts["details_ok"] == 3 and counts["details_error"] == 0 and counts["error"] == 0
    by = {r["url"]: r for r in snap(db, cid, "events").items["rows"]}
    assert set(by) == {SITE + "/nul", SITE + "/long", SITE + "/empty"}  # длинный адрес и адрес с NUL пропущены
    assert by[SITE + "/nul"]["title"] == "Заголовок с NUL и суррогатом"
    assert len(by[SITE + "/long"]["title"]) == 300 and by[SITE + "/empty"]["title"] is None
    assert "\\u0000" not in json.dumps(snap(db, cid, "events").items)


def test_pause_is_20_hours_from_the_last_attempt_and_force_lifts_it(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    api = DWm()
    collect(gw, api, clock=lambda: T0)
    assert len(details_calls(api)) == 3
    counts = collect(gw, api, clock=lambda: T0 + timedelta(hours=19, minutes=59))
    assert counts["details_recent"] == 3 and len(details_calls(api)) == 3
    counts = collect(gw, api, clock=lambda: T0 + timedelta(hours=1), force=True)
    assert counts["details_ok"] == 3 and len(details_calls(api)) == 6  # --force снимает паузу
    counts = collect(gw, api, clock=lambda: T0 + timedelta(hours=1, minutes=1))
    assert counts["details_recent"] == 3 and len(details_calls(api)) == 6
    counts = collect(gw, api, clock=lambda: T0 + timedelta(hours=21, minutes=2))  # 20 часов от последней попытки
    assert counts["details_ok"] == 3 and len(details_calls(api)) == 9
    # пауза считается от попытки, а не от успеха: неудачная попытка тоже ее запускает
    api.fail["events"] = ApiError("unavailable")
    collect(gw, api, clock=lambda: T0 + timedelta(hours=42), force=True)
    counts = collect(gw, api, clock=lambda: T0 + timedelta(hours=43))
    assert counts["details_recent"] == 3 and details_calls(api).count("events") == 4


def test_switch_off_makes_no_details_call_and_keeps_rows(web, db, gw, monkeypatch):
    cid, _ = setup_client(web, db, gw)
    api = DWm()
    monkeypatch.setenv("ECHO_WM_DETAILS", "on")
    collect(gw, api, clock=lambda: T0)
    before = snap(db, cid, "events").items
    for off in ("off", "0", " OFF "):
        monkeypatch.setenv("ECHO_WM_DETAILS", off)
        assert not wd.enabled()
        counts = collect(gw, api, clock=lambda: T0 + timedelta(days=2), force=True)
        assert not [k for k in counts if k.startswith("details_") and k != "details_diagnostics_ok"]
    assert len(details_calls(api)) == 3 and snap(db, cid, "events").items == before
    monkeypatch.delenv("ECHO_WM_DETAILS")
    assert wd.enabled()  # по умолчанию включено
    collect(gw, api, clock=lambda: T0 + timedelta(days=3), force=True)
    assert len(details_calls(api)) == 6


@pytest.mark.parametrize("error, code, counter", [
    (ApiError("forbidden", detail="access_forbidden"), "forbidden", "details_forbidden"),
    (ApiError("host_not_found"), "not_found", "details_not_found"),
    (ApiError("unavailable"), "yandex_unavailable", "details_yandex_unavailable"),
    (ApiError("bad_response"), "bad_response", "details_bad_response"),
    (ApiError("weird_code"), "error", "details_error"),
])
@pytest.mark.parametrize("kind", ["events", "links_samples", "links_history"])
def test_failed_read_keeps_previous_snapshot_and_other_kinds_continue_sc5(web, db, gw, on, kind, error, code, counter):
    """Сценарий (5): 403, 404, сбой: прежнее значение не обнуляется, остальные виды читаются."""
    cid, _ = setup_client(web, db, gw)
    api = DWm()
    collect(gw, api, clock=lambda: T0)
    before = snap(db, cid, kind)
    kept, count_before, fetched = before.items, before.api_count, before.fetched_at
    api.fail[kind] = error
    counts = collect(gw, api, clock=lambda: T0 + timedelta(days=1), force=True)
    assert counts[counter] >= 1 and counts["details_ok"] == 2  # из трех чтений два успешны
    row = snap(db, cid, kind)
    assert (row.status, row.error) == ("error", code)
    assert (row.items, row.api_count, row.fetched_at) == (kept, count_before, fetched)  # прежние данные остались
    assert row.attempted_at == T0 + timedelta(days=1)
    for other in ("events", "links_samples", "links_history"):
        if other != kind:
            assert snap(db, cid, other).status == "ok" and snap(db, cid, other).attempted_at == T0 + timedelta(days=1)
    if code == "forbidden":
        assert counts["details_forbidden_access_forbidden"] == 1  # метка отказа в итоге: [a-z_] без цифр
    # после восстановления снимок снова ok
    api.fail.pop(kind)
    collect(gw, api, clock=lambda: T0 + timedelta(days=3), force=True)
    row = snap(db, cid, kind)
    assert (row.status, row.error, row.fetched_at) == ("ok", None, T0 + timedelta(days=3))


def test_first_failure_without_previous_data_is_error_without_items_not_zero(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    api = DWm()
    api.fail["events"] = ApiError("forbidden")
    collect(gw, api, clock=lambda: T0)
    row = snap(db, cid, "events")
    assert (row.status, row.error, row.items, row.fetched_at, row.api_count) == ("error", "forbidden", None, None, None)


def test_rate_limit_and_rejected_token_stop_the_client_like_other_sources(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    api = DWm()
    collect(gw, api, clock=lambda: T0)
    api.fail["links_samples"] = ApiError("rate_limited", 120)
    counts = collect(gw, api, clock=lambda: T0 + timedelta(days=1), force=True)
    assert counts["details_rate_limited"] == 1 and counts["stopped_rate_limited"] == 1
    assert details_calls(api)[-2:] == ["events", "links_samples"]  # links_history после 429 не вызывался
    assert snap(db, cid, "links_samples").error == "rate_limited" and snap(db, cid, "links_samples").items is not None
    assert snap(db, cid, "links_history").attempted_at == T0  # его попытки не было
    wait = db.scalar(select(WmSync.retry_after_at).where(WmSync.client_id == cid))
    assert wait is not None
    db.expire_all()
    api2 = DWm()
    api2.fail["events"] = ApiError("token_rejected")
    counts = collect(gw, api2, clock=lambda: T0 + timedelta(days=9), force=True)
    assert counts["details_token_rejected"] == 1 and counts["stopped_token_rejected"] == 1
    assert details_calls(api2) == ["events"]
    assert snap(db, cid, "events").error == "token_rejected"


def test_bug_in_one_read_is_contained_and_text_of_exception_is_not_stored(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    api = DWm()
    api.fail["links_samples"] = RuntimeError("boom: token SECRET")
    counts = collect(gw, api, clock=lambda: T0)
    assert counts["details_error"] == 1 and counts["details_ok"] == 2 and counts["error"] == 1
    row = snap(db, cid, "links_samples")
    assert (row.status, row.error) == ("error", "error") and "SECRET" not in repr(row.__dict__)
    assert snap(db, cid, "links_history").status == "ok"


def test_client_time_out_during_details_records_timeout_and_keeps_data(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    api = DWm()
    collect(gw, api, clock=lambda: T0)
    api.fail["links_samples"] = ClientTimeout()
    counts = collect(gw, api, clock=lambda: T0 + timedelta(days=1), force=True)
    assert counts["details_timeout"] == 1 and counts["client_timeout"] == 1
    row = snap(db, cid, "links_samples")
    assert (row.status, row.error, row.fetched_at) == ("error", "timeout", T0) and row.items is not None
    assert details_calls(api)[-2:] == ["events", "links_samples"]  # третье чтение не начато


def test_page_cap_comes_from_constants_and_truncated_is_stored(web, db, gw, on, monkeypatch):
    cid, _ = setup_client(web, db, gw)
    monkeypatch.setattr(wc, "EVENTS_PAGES", 3)
    monkeypatch.setattr(wc, "LINKS_PAGES", 1)
    api = DWm()
    api.ev = paged([ev(SITE + "/%d" % i) for i in range(300)], count=1200, truncated=True)
    counts = collect(gw, api, clock=lambda: T0)
    assert [c[3] for c in api.calls if c[0] in ("events", "links_samples")] == [3, 1]
    row = snap(db, cid, "events")
    assert row.truncated is True and row.api_count == 1200 and len(row.items["rows"]) == 300
    assert counts["details_truncated"] == 1


def test_empty_answers_are_ok_with_zero_rows_not_a_missing_snapshot(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    api = DWm()
    api.ev, api.ln, api.hist = paged([], count=0), paged([], count=0), {"points": [], "bad": 0, "repeats": 0}
    collect(gw, api, clock=lambda: T0)
    row = snap(db, cid, "events")
    assert (row.status, row.api_count, row.items["rows"]) == ("ok", 0, [])


def test_snapshot_of_another_host_is_not_current_and_is_rewritten_on_success(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    api = DWm()
    collect(gw, api, clock=lambda: T0)
    other = "https:old-site.ru:443"
    db.execute(text("UPDATE wm_snapshot SET host_id = :h"), {"h": other})
    db.commit()
    # пауза от другого сайта не действует: читаем сразу; успех перезаписывает снимок под нынешний сайт
    counts = collect(gw, api, clock=lambda: T0 + timedelta(hours=7))
    assert counts["details_ok"] == 3 and counts["details_recent"] == 0
    assert {snap(db, cid, k).host_id for k in wd.KINDS} == {HOST}
    # ошибка на новом сайте не оставляет чужие данные под нынешним сайтом
    db.execute(text("UPDATE wm_snapshot SET host_id = :h"), {"h": other})
    db.commit()
    api.fail["events"] = ApiError("forbidden")
    collect(gw, api, clock=lambda: T0 + timedelta(hours=8), force=True)
    row = snap(db, cid, "events")
    assert (row.host_id, row.status, row.items, row.fetched_at) == (HOST, "error", None, None)


def test_busy_lock_skips_details_without_failure(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    api = DWm()
    factory = session_factory()
    holder = ClientRun(factory, gw, api, None, cid, HOST, SITE, now, Counter(), False)
    with holder.lock("details") as got:
        assert got
        counts = collect(gw, api, clock=lambda: T0)
    assert counts["busy"] >= 1 and details_calls(api) == [] and not wc.failed(counts)


def test_not_verified_site_makes_no_details_calls(web, db, gw, on):
    cid, _ = setup_client(web, db, gw, wm_state=None)
    api = DWm()
    api.verified = False
    collect(gw, api, clock=lambda: T0)
    assert details_calls(api) == []


def test_counters_are_letters_and_underscores_only(web, db, gw, on):
    cid, _ = setup_client(web, db, gw)
    api = DWm()
    api.fail["events"] = ApiError("forbidden", detail="access_forbidden")
    counts = collect(gw, api, clock=lambda: T0)
    names = [k for k in counts if k.startswith("details_")]
    assert names and all(re.fullmatch(r"[a-z_]{1,40}", k) for k in names), names


# ---- админка ---------------------------------------------------------------------------------------------------


def url(cid):
    return "/api/admin/clients/%s/webmaster-details" % cid


def seed(db, cid, host=HOST, at=None):
    """Снимки всех видов клиента (как после сборщика)."""
    at = at or now()
    wd.record_ok(db, cid, "diagnostics", host, {"problems": problems(
        ("SOFT_404", "POSSIBLE_PROBLEM", "PRESENT"), ("NO_SITEMAPS", "FATAL", "PRESENT"),
        ("BRAND_NEW_CODE", "CRITICAL", "UNDEFINED"), ("DNS_ERROR", "FATAL", "ABSENT"),
        ("NOT_MOBILE_FRIENDLY", "RECOMMENDATION", "PRESENT"), ("ODD_ONE", "WEIRD", "PRESENT"),
        ("URL_ALERT_4XX", "CRITICAL", "PRESENT")), "bad_codes": 2}, None, False, at)
    wd.record_ok(db, cid, "events", host, {"rows": [
        ev(SITE + "/n", excluded_url_status="NO_INDEX", bad_http_status=None),
        ev(SITE + "/d", excluded_url_status="DUPLICATE"), ev(SITE + "/f", excluded_url_status="FUTURE_REASON"),
        ev(SITE + "/ok", event="APPEARED_IN_SEARCH")], "foreign": 1, "bad": 0, "duplicates": 2}, 40, True, at)
    rows = [link("https://a.test/%d" % i, SITE + "/p") for i in range(30)]
    rows += [link("https://www.b.test/x", SITE + "/p"), link("https://B.test/y", SITE + "/p"), link(None, SITE + "/p")]
    wd.record_ok(db, cid, "links_samples", host, {"rows": rows, "foreign": 0, "bad": 0}, 33, False, at)
    wd.record_ok(db, cid, "links_history", host, {"points": [{"date": "2026-12-17", "value": 12}], "bad": 0}, None,
                 False, at)
    db.commit()


def test_route_no_rows_say_no_data_not_zero(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid = make(db, "Клиент А")
    r = b.get(url(cid))
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert set(body["kinds"]) == {"diagnostics", "events", "links_samples", "links_history"}
    for kind in body["kinds"].values():
        assert kind["status"] == "no_data" and kind["items"] is None and kind["reason"]
        assert kind["api_count"] is None and kind["fetched_at"] is None and kind["stale"] is False


def test_route_view_texts_order_stale_and_domains(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid = make(db, "Клиент А", webmaster_host_id=HOST)
    seed(db, cid)
    body = b.get(url(cid)).json()
    assert body["host_id"] == HOST
    diag = body["kinds"]["diagnostics"]
    assert (diag["status"], diag["stale"], diag["stale_reason"], diag["truncated"]) == ("ok", False, None, False)
    shown = diag["items"]["problems"]
    # только PRESENT и UNDEFINED, по важности из ответа: FATAL, CRITICAL, POSSIBLE_PROBLEM, RECOMMENDATION, иное в конце
    assert [(p["code"], p["severity"]) for p in shown] == [
        ("NO_SITEMAPS", "FATAL"), ("BRAND_NEW_CODE", "CRITICAL"), ("URL_ALERT_4XX", "CRITICAL"),
        ("SOFT_404", "POSSIBLE_PROBLEM"), ("NOT_MOBILE_FRIENDLY", "RECOMMENDATION"), ("ODD_ONE", "WEIRD")]
    by = {p["code"]: p for p in shown}
    assert by["NO_SITEMAPS"]["known"] and by["NO_SITEMAPS"]["text"]  # важность FATAL взята из ответа, не из словаря
    assert by["BRAND_NEW_CODE"]["known"] is False and "описания у нас пока нет" in by["BRAND_NEW_CODE"]["text"]
    assert diag["items"]["present"] == {"FATAL": 1, "CRITICAL": 1, "POSSIBLE_PROBLEM": 1, "RECOMMENDATION": 1,
                                        "WEIRD": 1} and diag["items"]["bad_codes"] == 2
    events = body["kinds"]["events"]
    assert events["truncated"] is True and events["api_count"] == 40
    reasons = {r["url"].rsplit("/", 1)[1]: r["reason"] for r in events["items"]["rows"]}
    assert reasons["n"]["code"] == "NO_INDEX" and reasons["n"]["may_be_intentional"] is True
    assert reasons["d"]["known"] is True and reasons["f"]["known"] is False and reasons["ok"] is None
    assert events["items"]["removed_by_reason"] == {"NO_INDEX": 1, "DUPLICATE": 1, "FUTURE_REASON": 1}
    assert events["items"]["skipped"] == {"foreign": 1, "bad": 0, "duplicates": 2}
    links = body["kinds"]["links_samples"]["items"]
    assert links["domains"]["own_count"] is True and links["domains"]["total_domains"] == 2
    assert links["domains"]["top"] == [{"domain": "a.test", "links": 30}, {"domain": "b.test", "links": 2}]
    assert body["kinds"]["links_history"]["items"]["points"] == [{"date": "2026-12-17", "value": 12}]


def test_domain_summary_is_top_20_by_count():
    rows = [link("https://d%02d.test/x" % i, SITE + "/p") for i in range(25) for _ in range(i + 1)]
    summary = wd.domains(rows)
    assert len(summary["top"]) == 20 and summary["total_domains"] == 25
    assert summary["top"][0] == {"domain": "d24.test", "links": 25} and summary["top"][-1]["links"] == 6


def test_route_stale_by_age_and_by_other_host_and_current_site_missing(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid = make(db, "Клиент А", webmaster_host_id=HOST)
    seed(db, cid, at=now() - timedelta(days=8))
    kinds = b.get(url(cid)).json()["kinds"]
    assert all(k["stale"] is True and k["stale_reason"] == "old" for k in kinds.values())
    seed(db, cid, at=now() - timedelta(days=6, hours=23))
    assert all(k["stale"] is False for k in b.get(url(cid)).json()["kinds"].values())
    db.execute(text("UPDATE site SET webmaster_host_id = 'https:new-site.ru:443' WHERE client_id = :c"), {"c": cid})
    db.commit()
    body = b.get(url(cid)).json()
    assert body["host_id"] == "https:new-site.ru:443"
    for k in body["kinds"].values():
        assert k["stale"] is True and k["stale_reason"] == "other_host" and k["snapshot_host_id"] == HOST
    db.execute(text("UPDATE site SET webmaster_host_id = NULL WHERE client_id = :c"), {"c": cid})
    db.commit()
    assert all(k["stale_reason"] == "other_host" for k in b.get(url(cid)).json()["kinds"].values())


def test_route_error_row_shows_previous_data_with_error_code(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid = make(db, "Клиент А", webmaster_host_id=HOST)
    seed(db, cid, at=now() - timedelta(days=1))
    wd.record_error(db, cid, "events", HOST, "forbidden", now())
    wd.record_error(db, cid, "links_history", "https:x.ru:443", "not_found", now())
    db.commit()
    kinds = b.get(url(cid)).json()["kinds"]
    assert (kinds["events"]["status"], kinds["events"]["error"]) == ("error", "forbidden")
    assert kinds["events"]["items"] is not None and kinds["events"]["fetched_at"] is not None  # прежние данные с датой
    assert kinds["links_history"]["status"] == "error" and kinds["links_history"]["items"] is None
    assert "нет" in kinds["links_history"]["reason"]


def test_route_isolation_between_clients_with_the_same_site_objects(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    a = make(db, "Клиент А", webmaster_host_id=HOST)
    c = make(db, "Клиент Б", webmaster_host_id=HOST)
    wd.record_ok(db, a, "events", HOST, {"rows": [ev(SITE + "/only-a")], "foreign": 0, "bad": 0, "duplicates": 0}, 1,
                 False, now())
    wd.record_ok(db, c, "events", HOST, {"rows": [ev(SITE + "/only-b")], "foreign": 0, "bad": 0, "duplicates": 0}, 1,
                 False, now())
    db.commit()
    ra, rc = b.get(url(a)).json(), b.get(url(c)).json()
    assert [r["url"] for r in ra["kinds"]["events"]["items"]["rows"]] == [SITE + "/only-a"]
    assert [r["url"] for r in rc["kinds"]["events"]["items"]["rows"]] == [SITE + "/only-b"]
    assert "only-b" not in json.dumps(ra) and "only-a" not in json.dumps(rc)
    assert b.get(url(uuid.uuid4())).status_code == 404 and b.get("/api/admin/clients/not-a-uuid/webmaster-details"
                                                                 ).status_code == 404


def test_route_rights_client_staff_without_section_and_support_mode(web, gw, db, monkeypatch):
    b = boss(web, monkeypatch)  # раньше остальных входов: вход берет нынешнего пользователя шлюза
    cid = make(db, "Клиент А", webmaster_host_id=HOST)
    seed(db, cid)
    anon = TestClient(app, follow_redirects=False)
    assert anon.get(url(cid)).status_code == 401
    other = client_user(gw)
    r = other.get(url(cid))
    assert (r.status_code, r.json()) == (403, {"error": "admin_only"})
    closed = staff_user(gw, db, "4004", "anna", sections=())
    assert closed.get(url(cid)).json() == {"error": "section_closed"}
    staff = staff_user(gw, db, "3003", "olga")
    assert staff.get(url(cid)).status_code == 200
    assert b.get(url(cid)).status_code == 200
    # режим «поддержка» маршрут админки не открывает (как соседние маршруты: контексты не смешиваются)
    r = b.post("/api/support/start", json={"client_id": str(cid), "reason": "Проверка подробностей"}, headers=H)
    assert r.status_code == 200, r.text
    r = b.get(url(cid))
    assert (r.status_code, r.json()) == (403, {"error": "support_mode"})


def test_route_is_read_only_no_yandex_call(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid = make(db, "Клиент А", webmaster_host_id=HOST)
    for method in ("post", "put", "patch", "delete"):
        assert getattr(b, method)(url(cid), headers=H).status_code in (404, 405)
    assert db.scalar(select(Site.url).where(Site.client_id == cid)) is not None


# ---- приемка PR 1043, роль «сломай»: С2 огромный count, С3 сбой записи снимка ----------------------------------


@pytest.mark.parametrize("count", [2**31, 2**63, 10**30, -1, True, 1.5])
def test_huge_or_bad_count_is_no_data_not_a_failed_write_c2(db, count):
    cid = make(db, "Клиент")
    assert wd.record_ok(db, cid, "events", HOST, {"rows": []}, count, False, T0) is True
    db.commit()
    expected = count if isinstance(count, int) and not isinstance(count, bool) and 0 <= count <= wd.MAX_API_COUNT \
        else None
    assert snap(db, cid, "events").api_count == expected
    assert wd.record_ok(db, cid, "events", HOST, {"rows": []}, wd.MAX_API_COUNT, False, T0 + timedelta(1)) is True
    db.commit()
    assert snap(db, cid, "events").api_count == wd.MAX_API_COUNT  # граница проходит, больше 2**31 в столбце BigInteger


def test_snapshot_store_error_fails_the_run_and_names_itself_in_the_alert_c3(web, db, gw, on, monkeypatch):
    from echo_api import token_health
    setup_client(web, db, gw)

    def broken(*a, **kw):
        raise RuntimeError("db down")
    monkeypatch.setattr(wd, "record_ok", broken)
    counts = collect(gw, DWm(), clock=lambda: T0)
    assert counts["details_store_error"] >= 1, dict(counts)
    assert wc.failed(counts) is True  # снимок перестал обновляться: это наш сбой, код выхода 1 и оповещение
    assert "подробности Вебмастера не записались" in token_health._numbers_problem(counts)
    assert wc.failed(Counter({"details_ok": 3})) is False


def test_view_checked_and_unknown_state():
    """Пустой список проблем не значит «проблем нет»: отдаются число проверенных и незнакомых состояний."""
    rows = [{"code": c, "severity": "FATAL", "state": s}
            for c, s in (("A", None), ("B", "ABSENT"), ("C", "PRESENT"), ("D", "UNDEFINED"))]
    got = wd.problems_view({"problems": rows})
    assert (got["checked"], got["unknown_state"]) == (2, 1) and [r["code"] for r in got["problems"]] == ["C", "D"]
