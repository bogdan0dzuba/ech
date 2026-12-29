"""Вебмастер: вызовы YandexApi для Sitemap, индексации и диагностики (Issue #36). Яндекс подменен на уровне запросов:
проверяются пути, методы, тела, ограничение адресов и разбор ответов. Форматы ответов не проверены на живом аккаунте."""
import json
import threading
from datetime import UTC, date, datetime, timedelta
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from echo_api.yandex_api import ApiError, YandexApi, _http_call, _retry_after

HOST = "https:example.ru:443"
BASE = "https://api.webmaster.yandex.net/v4/user/77/hosts/https:example.ru:443/"
USER = "https://api.webmaster.yandex.net/v4/user"


class Recorder:
    """request(method, url, headers, body): ответы по очереди; первым идет запрос номера пользователя."""

    def __init__(self, *replies, user=True):
        self.replies = ([(200, {"user_id": 77})] if user else []) + list(replies)
        self.calls = []

    def __call__(self, method, url, headers, body=None):
        self.calls.append((method, url, headers, body))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def api_with(*replies, user=True):
    rec = Recorder(*replies, user=user)
    return YandexApi(get=lambda *a: pytest.fail("чтение идет через request"), request=rec), rec


# ---- отправка Sitemap ------------------------------------------------------------------------------------------


def test_submit_sitemap_uses_user_added_sitemaps_path_exactly():
    api, rec = api_with((201, {"sitemap_id": "9f1c-22"}))
    got = api.webmaster_submit_sitemap("T", HOST, "https://example.ru/sitemap.xml")
    assert got == {"sitemap_id": "9f1c-22", "already_added": False}
    assert rec.calls[0][:2] == ("GET", USER)
    method, url, headers, body = rec.calls[1]
    assert (method, url, body) == ("POST", BASE + "user-added-sitemaps", {"url": "https://example.ru/sitemap.xml"})
    assert headers == {"Authorization": "OAuth T"}
    assert url != BASE + "sitemaps" and not url.endswith("/sitemaps/")  # реестр, раздел 11: не /sitemaps


def test_submit_sitemap_success_without_id_is_still_success():
    api, _ = api_with((200, {}))
    assert api.webmaster_submit_sitemap("T", HOST, "https://example.ru/s.xml") == {"sitemap_id": None,
                                                                                 "already_added": False}
    api, _ = api_with((201, {"sitemap_id": "../../x"}))  # небезопасный идентификатор не принимается
    assert api.webmaster_submit_sitemap("T", HOST, "https://example.ru/s.xml")["sitemap_id"] is None


@pytest.mark.parametrize("reply, code", [
    ((409, {"error_code": "SOMETHING_ELSE"}), "conflict"),
    ((403, {"error_code": "ACCESS_FORBIDDEN"}), "forbidden"),
    ((403, {}), "forbidden"),
    ((403, {"error_code": "INVALID_OAUTH_TOKEN"}), "token_rejected"),
    ((401, {}), "token_rejected"),
    ((400, {"error_code": "INVALID_URL"}), "bad_url"),
    ((400, {"error_code": "OTHER"}), "unavailable"),
    ((404, {"error_code": "HOST_NOT_FOUND"}), "host_not_found"),
    ((404, {}), "unavailable"),
    ((500, {}), "unavailable"),
])
def test_submit_sitemap_error_mapping(reply, code):
    api, _ = api_with(reply)
    with pytest.raises(ApiError) as e:
        api.webmaster_submit_sitemap("T", HOST, "https://example.ru/s.xml")
    assert e.value.code == code
    if reply[0] != 401:  # отказ токену разбирается раньше, статус сборщику там не нужен
        assert (e.value.status, e.value.error_code) == (reply[0], reply[1].get("error_code"))


def test_refused_user_id_call_keeps_the_status():
    api, rec = api_with((404, {}), user=False)  # Яндекс ответил: в итоге это не «ответа нет»
    with pytest.raises(ApiError) as e:
        api.webmaster_submit_sitemap("T", HOST, "https://example.ru/s.xml")
    assert (e.value.code, e.value.status, len(rec.calls)) == ("unavailable", 404, 1)


def test_submit_sitemap_already_added_is_not_an_error():
    api, _ = api_with((409, {"error_code": "SITEMAP_ALREADY_ADDED"}))
    assert api.webmaster_submit_sitemap("T", HOST, "https://example.ru/s.xml")["already_added"] is True


@pytest.mark.parametrize("tail", ["user-added-sitemaps", "sitemaps"])
def test_sitemap_listed_reads_the_list_with_get_and_compares_the_whole_address(tail):
    rows = {"sitemaps": [None, {"sitemap_id": "1"}, {"sitemap_url": "https://example.ru/sitemap.xml"}]}
    api, rec = api_with((200, rows), (200, rows), (200, {"sitemaps": []}))
    assert api.webmaster_sitemap_listed("T", HOST, tail, "https://example.ru/sitemap.xml") is True
    assert rec.calls[1] == ("GET", BASE + tail + "?limit=100", {"Authorization": "OAuth T"}, None)
    assert api.webmaster_sitemap_listed("T", HOST, tail, "https://example.ru/sitemap") is False
    assert api.webmaster_sitemap_listed("T", HOST, tail, "https://example.ru/sitemap.xml") is False


@pytest.mark.parametrize("reply, code", [((200, {}), "bad_response"), ((200, {"sitemaps": {}}), "bad_response"),
                                         ((403, {"error_code": "ACCESS_FORBIDDEN"}), "forbidden"),
                                         ((404, {"error_code": "HOST_NOT_FOUND"}), "host_not_found")])
def test_sitemap_listed_does_not_take_a_strange_answer_for_no(reply, code):
    api, _ = api_with(reply)
    with pytest.raises(ApiError) as e:
        api.webmaster_sitemap_listed("T", HOST, "sitemaps", "https://example.ru/sitemap.xml")
    assert e.value.code == code
    if reply[0] != 200:  # по статусу итог сбора отличает отказ от «ответа не было»
        assert (e.value.status, e.value.error_code) == (reply[0], reply[1].get("error_code"))


def test_sitemap_listed_refuses_another_path_before_any_request():
    api, rec = api_with()
    with pytest.raises(ValueError):
        api.webmaster_sitemap_listed("T", HOST, "verification", "https://example.ru/sitemap.xml")
    assert not rec.calls


def test_submit_sitemap_429_carries_wait_and_nothing_else_is_sent():
    api, rec = api_with(ApiError("rate_limited", 120))
    with pytest.raises(ApiError) as e:
        api.webmaster_submit_sitemap("T", HOST, "https://example.ru/s.xml")
    assert (e.value.code, e.value.retry_after) == ("rate_limited", 120) and len(rec.calls) == 2
    api, rec = api_with(ApiError("rate_limited", 30), user=False)  # 429 уже на запросе номера пользователя
    with pytest.raises(ApiError) as e:
        api.webmaster_submit_sitemap("T", HOST, "https://example.ru/s.xml")
    assert (e.value.code, e.value.retry_after) == ("rate_limited", 30) and len(rec.calls) == 1


@pytest.mark.parametrize("address", ["", "ftp://example.ru/s.xml", "https://u:p@example.ru/s.xml",
                                     "https://example.ru/s.xml#x", "https://example.ru/a b.xml",
                                     "https://example.ru/s.xml\n", "https://example.ru/" + "a" * 600, None, 5,
                                     "https:///s.xml"])
def test_submit_sitemap_refuses_bad_address_before_any_request(address):
    api, rec = api_with()
    with pytest.raises(ApiError) as e:
        api.webmaster_submit_sitemap("T", HOST, address)
    assert e.value.code == "bad_url" and rec.calls == []


@pytest.mark.parametrize("host", ["../x", "https:ex.ru:443/evil", "", None, HOST + "\n"])
def test_bad_host_id_is_refused_before_any_request(host):
    api, rec = api_with()
    for call in (lambda: api.webmaster_submit_sitemap("T", host, "https://example.ru/s.xml"),
                 lambda: api.webmaster_summary("T", host), lambda: api.webmaster_diagnostics("T", host)):
        with pytest.raises(ApiError) as e:
            call()
        assert e.value.code == "bad_host_id"
    assert rec.calls == []


def test_user_id_is_asked_once_and_errors_are_mapped():
    api, rec = api_with((200, {"hosts": 1}), (200, {"problems": {}}))
    api.webmaster_summary("T", HOST)
    api.webmaster_diagnostics("T", HOST)
    assert [c[1] for c in rec.calls] == [USER, BASE + "summary/", BASE + "diagnostics"]
    api, _ = api_with((401, {}), user=False)
    with pytest.raises(ApiError) as e:
        api.webmaster_summary("T", HOST)
    assert e.value.code == "token_rejected"
    api, _ = api_with((200, {}), user=False)
    with pytest.raises(ApiError) as e:
        api.webmaster_summary("T", HOST)
    assert e.value.code == "bad_response"


# ---- права на сайт (чтение) ------------------------------------------------------------------------------------

HOSTS = "https://api.webmaster.yandex.net/v4/user/77/hosts"


def listing(*hosts):
    return (200, {"hosts": list(hosts)})


@pytest.mark.parametrize("flag, want", [(True, True), (False, False), ("true", None), (1, None), (None, None)])
def test_host_verified_reads_the_flag_from_the_sites_list_with_get_only(flag, want):
    """Список сайтов (а не GET одного сайта, который у Лиды получал 403, Issue #758): поле verified нашего сайта."""
    api, rec = api_with(listing({"host_id": "https:other.ru:443", "verified": False},
                                {"host_id": HOST, "verified": flag}))
    assert api.webmaster_host_verified("T", HOST) is want
    assert [(c[0], c[1]) for c in rec.calls] == [("GET", USER), ("GET", HOSTS)]  # только чтение, тела нет
    assert rec.calls[1][3] is None


def test_host_verified_flag_missing_is_none():
    api, _ = api_with(listing({"host_id": HOST}))
    assert api.webmaster_host_verified("T", HOST) is None


def test_host_verified_host_absent_from_the_list():
    api, _ = api_with(listing({"host_id": "https:other.ru:443", "verified": True}))
    with pytest.raises(ApiError) as e:
        api.webmaster_host_verified("T", HOST)
    assert e.value.code == "host_not_found"
    # список обрезан до MAX_ITEMS: отсутствие в нем ничего не доказывает
    api, _ = api_with(listing(*[{"host_id": "https:h%d.ru:443" % i, "verified": True} for i in range(100)]))
    assert api.webmaster_host_verified("T", HOST) is None


@pytest.mark.parametrize("reply", [(200, {}), (200, {"hosts": "x"}), (200, {"hosts": {"host_id": HOST}}), (200, [])])
def test_host_verified_bad_list_is_bad_response(reply):
    api, _ = api_with(reply)
    with pytest.raises(ApiError) as e:
        api.webmaster_host_verified("T", HOST)
    assert e.value.code == "bad_response"


def test_host_verified_ignores_non_dict_items_and_other_hosts_flags():
    api, _ = api_with(listing("x", None, {"host_id": "https:evil.ru:443", "verified": True}))
    with pytest.raises(ApiError) as e:
        api.webmaster_host_verified("T", HOST)
    assert e.value.code == "host_not_found"  # чужой подтвержденный сайт за наш не принимается


@pytest.mark.parametrize("reply, code", [((401, {}), "token_rejected"),
                                         ((403, {"error_code": "INVALID_OAUTH_TOKEN"}), "token_rejected"),
                                         (ApiError("rate_limited", 90), "rate_limited"), ((500, {}), "unavailable")])
def test_host_verified_maps_errors(reply, code):
    api, _ = api_with(reply)
    with pytest.raises(ApiError) as e:
        api.webmaster_host_verified("T", HOST)
    assert e.value.code == code


def test_host_verified_refuses_bad_host_id_before_any_request():
    api, rec = api_with()
    with pytest.raises(ApiError) as e:
        api.webmaster_host_verified("T", "../x")
    assert e.value.code == "bad_host_id" and rec.calls == []


# ---- метка отказа 403 для диагностики (Issue #758) -------------------------------------------------------------


@pytest.mark.parametrize("reply, detail", [((403, {"error_code": "ACCESS_FORBIDDEN"}), "access_forbidden"),
                                           ((403, {}), "nocode"),
                                           ((403, {"error_code": "lowercase"}), "nocode"),  # вне белого списка
                                           ((403, {"error_code": "X" * 61}), "nocode"),
                                           ((403, {"error_code": "ВАЛИД"}), "nocode")])
def test_forbidden_detail_is_a_whitelisted_label(reply, detail):
    api, _ = api_with(reply)
    with pytest.raises(ApiError) as e:
        api.webmaster_summary("T", HOST)
    assert (e.value.code, e.value.detail) == ("forbidden", detail)


def test_forbidden_on_the_user_call_is_marked_apart_and_other_statuses_have_no_detail():
    api, _ = api_with((403, {"error_code": "ACCESS_FORBIDDEN"}), user=False)
    with pytest.raises(ApiError) as e:
        api.webmaster_summary("T", HOST)
    assert (e.value.code, e.value.detail) == ("forbidden", "u_access_forbidden")
    for reply, code in (((404, {"error_code": "HOST_NOT_FOUND"}), "host_not_found"), ((400, {}), "unavailable")):
        api, _ = api_with(reply)
        with pytest.raises(ApiError) as e:
            api.webmaster_summary("T", HOST)
        assert (e.value.code, e.value.detail) == (code, None)


def test_long_error_code_label_is_cut_to_24_signs():
    api, _ = api_with((403, {"error_code": "A_VERY_LONG_ERROR_CODE_FROM_YANDEX_NAME"}))
    with pytest.raises(ApiError) as e:
        api.webmaster_summary("T", HOST)
    assert len(e.value.detail) == 24 and e.value.detail.startswith("a_very_long")


# ---- чтение ----------------------------------------------------------------------------------------------------


def test_summary_counts_and_missing_values_are_none_not_zero():
    api, rec = api_with((200, {"searchable_pages_count": 55, "excluded_pages_count": 3, "sqi": 10}))
    assert api.webmaster_summary("T", HOST) == {"searchable_pages": 55, "excluded_pages": 3}
    assert rec.calls[1][:2] == ("GET", BASE + "summary/")
    api, _ = api_with((200, {"searchable_pages_count": "55", "excluded_pages_count": -1}))
    assert api.webmaster_summary("T", HOST) == {"searchable_pages": None, "excluded_pages": None}
    api, _ = api_with((200, {"searchable_pages_count": True}))
    assert api.webmaster_summary("T", HOST)["searchable_pages"] is None


def test_diagnostics_counts_only_present_problems():
    problems = {
        "A": {"severity": "FATAL", "state": "PRESENT"},
        "B": {"severity": "CRITICAL", "state": "PRESENT"},
        "C": {"severity": "CRITICAL", "state": "PRESENT"},
        "D": {"severity": "POSSIBLE_PROBLEM", "state": "ABSENT"},
        "E": {"severity": "RECOMMENDATION", "state": "UNDEFINED"},
        "F": {"severity": "WHATEVER", "state": "ABSENT"},
    }
    api, rec = api_with((200, {"problems": problems}))
    assert api.webmaster_diagnostics("T", HOST) == {
        "FATAL": 1, "CRITICAL": 2, "POSSIBLE_PROBLEM": 0, "RECOMMENDATION": 0, "checked": 5, "undefined": 1,
        "unchecked": frozenset({"RECOMMENDATION"}), "bad_codes": 0,
        "problems": [{"code": c, "severity": v["severity"], "state": v["state"], "last_state_update": None}
                     for c, v in problems.items()]}
    assert rec.calls[1][:2] == ("GET", BASE + "diagnostics")


def test_diagnostics_unknown_severity_or_shape_fails_closed():
    api, _ = api_with((200, {"problems": {"A": {"severity": "NEW_LEVEL", "state": "PRESENT"}}}))
    with pytest.raises(ApiError) as e:
        api.webmaster_diagnostics("T", HOST)
    assert e.value.code == "bad_response"
    for body in ({}, {"problems": []}, {"problems": {"A": 1}}):
        api, _ = api_with((200, body))
        with pytest.raises(ApiError) as e:
            api.webmaster_diagnostics("T", HOST)
        assert e.value.code == "bad_response"


def test_diagnostics_nothing_checked_is_not_zero_problems():
    api, _ = api_with((200, {"problems": {"A": {"severity": "FATAL", "state": "UNDEFINED"}}}))
    got = api.webmaster_diagnostics("T", HOST)
    assert got["checked"] == 0 and got["undefined"] == 1  # вызывающий видит «нет данных» и ноль не пишет


def test_search_history_request_and_parsing():
    reply = {"indicators": {
        "TOTAL_SHOWS": [{"date": "2026-12-01T00:00:00.000+03:00", "value": 10.0}, {"date": "2026-12-02", "value": 20}],
        "TOTAL_CLICKS": [{"date": "2026-12-01", "value": 1}],
    }}
    api, rec = api_with((200, reply))
    got = api.webmaster_search_history("T", HOST, date(2026, 12, 1), date(2026, 12, 2))
    assert got == {"TOTAL_SHOWS": {"2026-12-01": 10.0, "2026-12-02": 20}, "TOTAL_CLICKS": {"2026-12-01": 1},
                   "AVG_SHOW_POSITION": None}  # показателя нет в ответе: None, не пустой и не нули
    method, url, _, _ = rec.calls[1]
    assert method == "GET" and url.startswith(BASE + "search-queries/all/history/?")
    for part in ("query_indicator=TOTAL_SHOWS", "query_indicator=TOTAL_CLICKS", "query_indicator=AVG_SHOW_POSITION",
                 "date_from=2026-12-01", "date_to=2026-12-02"):
        assert part in url


@pytest.mark.parametrize("bad", [
    {"indicators": []}, {}, {"indicators": {"TOTAL_SHOWS": {}}},
    {"indicators": {"TOTAL_SHOWS": [{"date": "x", "value": 1}]}},
    {"indicators": {"TOTAL_SHOWS": [{"date": "2026-12-01", "value": -1}]}},
    {"indicators": {"TOTAL_SHOWS": [{"date": "2026-12-01", "value": True}]}},
    {"indicators": {"TOTAL_SHOWS": [{"date": "2026-12-01", "value": float("nan")}]}},
    {"indicators": {"TOTAL_SHOWS": [{"date": "2026-12-01", "value": "5"}]}},
])
def test_search_history_bad_shapes_are_bad_response(bad):
    api, _ = api_with((200, bad))
    with pytest.raises(ApiError) as e:
        api.webmaster_search_history("T", HOST, date(2026, 12, 1), date(2026, 12, 2))
    assert e.value.code == "bad_response"


def test_webmaster_history_both_shapes_and_request():
    """История «в поиске» и «индексации» (Issue #607): форма не проверена на живом аккаунте, принимаются две формы."""
    points = [{"date": "2026-12-01", "value": 5}, {"date": "2026-12-02T00:00:00", "value": 0}]
    api, rec = api_with((200, {"history": points}))
    assert api.webmaster_history("T", HOST, "in_search", date(2026, 12, 1), date(2026, 12, 2)) == [
        ("2026-12-01", 5, ""), ("2026-12-02T00:00:00", 0, "")]
    method, url, _, _ = rec.calls[1]
    assert method == "GET" and url.startswith(BASE + "search-urls/in-search/history/?")
    assert "date_from=2026-12-01" in url and "date_to=2026-12-02" in url
    api, rec = api_with((200, {"indicators": {"DOWNLOADED": [{"date": "2026-12-01", "value": 3}],
                                              "OTHER": [{"date": "2026-12-01", "value": 2}]}}))
    assert api.webmaster_history("T", HOST, "indexing", date(2026, 12, 1), date(2026, 12, 2)) == [
        ("2026-12-01", 3, "DOWNLOADED"), ("2026-12-01", 2, "OTHER")]
    url = rec.calls[1][1]
    assert url.startswith(BASE + "indexing/history/?") and "indexing_indicator=DOWNLOADED" in url
    api, _ = api_with((200, {"history": []}))
    assert api.webmaster_history("T", HOST, "in_search", date(2026, 12, 1), date(2026, 12, 2)) == []  # пусто, не ноль


@pytest.mark.parametrize("bad", [
    [], {}, {"history": {}}, {"indicators": []}, {"indicators": {"A": {}}},
    {"history": [{"date": "x", "value": 1}]}, {"history": [{"date": "2026-13-45", "value": 1}]},
    {"history": [{"date": "2026-12-01", "value": -1}]}, {"history": [{"date": "2026-12-01", "value": True}]},
    {"history": [{"date": "2026-12-01", "value": float("nan")}]}, {"history": [{"date": "2026-12-01", "value": "5"}]},
    {"history": [1]}, {"history": [{"date": "2026-12-01", "value": 10**400}]},
])
def test_webmaster_history_bad_shapes_are_bad_response(bad):
    api, _ = api_with((200, bad))
    with pytest.raises(ApiError) as e:
        api.webmaster_history("T", HOST, "in_search", date(2026, 12, 1), date(2026, 12, 2))
    assert e.value.code == "bad_response"
    with pytest.raises(ApiError) as e:
        api.webmaster_history("T", HOST, "nope", date(2026, 12, 1), date(2026, 12, 2))  # неизвестный вид: без вызова
    assert e.value.code == "bad_response"


def test_in_search_urls_pages_until_total_and_is_complete():
    page1 = {"count": 3, "samples": [{"url": "https://example.ru/a"}, {"url": "https://example.ru/b"}]}
    page2 = {"count": 3, "samples": [{"url": "https://example.ru/c"}, {"x": 1}]}
    api, rec = api_with((200, page1), (200, page2))
    got = api.webmaster_in_search_urls("T", HOST)
    assert got == {"urls": ["https://example.ru/a", "https://example.ru/b", "https://example.ru/c"], "total": 3,
                   "complete": True}
    assert "offset=0" in rec.calls[1][1] and "offset=2" in rec.calls[2][1] and "limit=100" in rec.calls[1][1]
    assert rec.calls[1][1].startswith(BASE + "search-urls/in-search/samples/?")


def test_in_search_urls_is_incomplete_without_total_or_when_pages_run_out():
    api, _ = api_with((200, {"samples": [{"url": "https://example.ru/a"}]}), (200, {"samples": []}))
    assert api.webmaster_in_search_urls("T", HOST)["complete"] is False  # общего числа нет
    api, _ = api_with((200, {"count": 10, "samples": [{"url": "https://example.ru/a"}]}), (200, {"count": 10,
                                                                                                "samples": []}))
    got = api.webmaster_in_search_urls("T", HOST)
    assert got["complete"] is False and got["total"] == 10 and len(got["urls"]) == 1
    api, _ = api_with((200, {"count": 5}))
    with pytest.raises(ApiError) as e:
        api.webmaster_in_search_urls("T", HOST)
    assert e.value.code == "bad_response"


def test_in_search_urls_stops_at_page_limit():
    from echo_api import yandex_api as ya

    pages = [(200, {"count": 10**6, "samples": [{"url": "https://example.ru/%d-%d" % (n, i)} for i in range(100)]})
             for n in range(ya.IN_SEARCH_MAX_PAGES)]
    api, rec = api_with(*pages)
    got = api.webmaster_in_search_urls("T", HOST)
    assert got["complete"] is False and len(rec.calls) == 1 + ya.IN_SEARCH_MAX_PAGES


# ---- 429 и Retry-After на настоящем HTTP -----------------------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        when = format_datetime(datetime.now(UTC) + timedelta(seconds=300), usegmt=True)
        headers, body = {
            "/broken": ({}, b'{"error_code": "SOME_FAILURE", "error_message": "secret text"}'),
            "/broken-odd": ({}, b'{"error_code": "secret text"}'),
            "/seconds": ({"Retry-After": "120"}, b"{}"),
            "/date": ({"Retry-After": when}, b"{}"),
            "/junk": ({"Retry-After": "soon"}, b"{}"),
            "/both": ({"Retry-After": "45"},
                      json.dumps({"exceeded_until": (datetime.now(UTC) + timedelta(hours=1)).isoformat()}).encode()),
        }.get(self.path, ({}, b"{}"))
        self.send_response(500 if self.path.startswith("/broken") else 429)
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d" % srv.server_port
    srv.shutdown()
    srv.server_close()


def test_real_429_reads_retry_after_header(server):
    def wait(path):
        with pytest.raises(ApiError) as e:
            _http_call("GET", server + path, {})
        assert e.value.code == "rate_limited"
        return e.value.retry_after

    assert wait("/seconds") == 120
    assert 290 <= wait("/date") <= 300
    assert wait("/both") == 45  # заголовок главнее тела
    assert wait("/junk") is None


def test_real_5xx_keeps_the_status_and_only_a_whitelisted_code(server):
    for path, code in (("/broken", "SOME_FAILURE"), ("/broken-odd", None)):
        with pytest.raises(ApiError) as e:
            _http_call("GET", server + path, {})
        assert (e.value.code, e.value.status, e.value.error_code) == ("unavailable", 500, code)
        assert "secret" not in repr(vars(e.value)) + str(e.value)


def test_retry_after_header_parsing_bounds():
    assert _retry_after(b"", "0") == 1 and _retry_after(b"", "999999") == 86400
    assert _retry_after(b"", "  30 ") == 30
    past = format_datetime(datetime.now(UTC) - timedelta(hours=1), usegmt=True)
    assert _retry_after(b"", past) == 1
    assert _retry_after(b"", "-5") is None and _retry_after(b"", "1.5") is None and _retry_after(b"", "") is None
    body = json.dumps({"exceeded_until": (datetime.now(UTC) + timedelta(hours=1)).isoformat()}).encode()
    assert 3500 <= _retry_after(body, "garbage") <= 3600  # заголовок не разобран: берется тело


def test_in_search_urls_repeated_page_is_not_complete():
    page = {"count": 250, "samples": [{"url": "https://example.ru/%d" % i} for i in range(100)]}
    api, rec = api_with((200, page), (200, page))  # offset игнорируется: вторая страница та же
    got = api.webmaster_in_search_urls("T", HOST)
    assert got["complete"] is False and len(got["urls"]) == 100 and len(rec.calls) == 3


def test_diagnostics_odd_severity_of_unchecked_problem_is_not_a_crash():
    api, _ = api_with((200, {"problems": {"A": {"severity": ["CRITICAL"], "state": "UNDEFINED"},
                                          "B": {"severity": "FATAL", "state": "ABSENT"}}}))
    got = api.webmaster_diagnostics("T", HOST)
    assert got["checked"] == 1 and got["unchecked"] == frozenset({"FATAL", "CRITICAL", "POSSIBLE_PROBLEM",
                                                                  "RECOMMENDATION"})
