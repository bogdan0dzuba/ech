"""Показы и клики Яндекса по адресу статьи (Issue #608, решение 154): разбор мониторинга запросов Вебмастера
(query-analytics/list, text_indicator=URL), дни сайта и статей, окончательность КАЖДОГО дня, отрезки after7 и
after28, сборщик и ответ кабинета. Яндекс подменен, живых вызовов нет; формат ответа по справочнику и открытым
клиентам API (docs/research/yandex-query-analytics-2026-12.md), живьем не проверен."""
from collections import Counter
from datetime import UTC, date, datetime, timedelta

import pytest
from helpers import ORIGIN
from notify_support import make_published
from sqlalchemy import select, text
from test_metrika_collect import make_client
from test_webmaster_collect import HOST, SITE, FakeSite, FakeWm, setup_client

from echo_api import article_results as ar
from echo_api import metrika_collect, token_health
from echo_api import webmaster_collect as wc
from echo_api.collect_budget import ClientTimeout
from echo_api.database import session_factory
from echo_api.models import (
    ArticleResult,
    ArticleSearchDay,
    Client,
    JobHealth,
    Publication,
    Site,
    YandexQaDay,
    YandexQaRun,
    now,
)
from echo_api.yandex_api import QA_PAGE, ApiError, YandexApi, _qa_row

H = {"Origin": ORIGIN}
BASE = "https://api.webmaster.yandex.net/v4/user/77/hosts/https:example.ru:443/"
SUBJECT = "https:example.ru:443"
WEBHOST = "example.ru"


# ---- разбор ответа -------------------------------------------------------------------------------------------------


def stat(day, impressions=10, clicks=1, position=4.0, extra=()):
    out = [{"date": day, "field": "IMPRESSIONS", "value": float(impressions)},
           {"date": day, "field": "CLICKS", "value": float(clicks)},
           {"date": day, "field": "CTR", "value": 0.0}, {"date": day, "field": "DEMAND", "value": 3.0}]
    if position is not None:
        out.append({"date": day, "field": "POSITION", "value": position})
    return out + list(extra)


def row(url, *stats):
    return {"text_indicator": {"type": "URL", "value": url},
            "popular_complementary_indicator": {"type": "QUERY", "value": "запрос"},
            "statistics": [s for group in stats for s in group]}


class Recorder:
    def __init__(self, *replies):
        self.replies = [(200, {"user_id": 77})] + list(replies)
        self.calls = []

    def __call__(self, method, url, headers, body=None):
        self.calls.append((method, url, None if body is None else dict(body)))
        return self.replies.pop(0)


def api_with(*replies):
    rec = Recorder(*replies)
    return YandexApi(get=lambda *a: pytest.fail("чтение идет через request"), request=rec), rec


def test_row_takes_only_impressions_clicks_position_and_keeps_days():
    url, days, broken = _qa_row(row("https://example.ru/a", stat("2026-12-01", 30, 2, 5.5),
                                    stat("2026-12-02", 0, 0, 0.0)))
    assert url == "https://example.ru/a" and not broken
    assert days == {"2026-12-01": {"impressions": 30, "clicks": 2, "position": 5.5},
                    "2026-12-02": {"impressions": 0, "clicks": 0, "position": None}}  # позиция 0 = позиции нет


@pytest.mark.parametrize("item", [
    "x", {"text_indicator": {"type": "QUERY", "value": "a"}, "statistics": []},
    {"text_indicator": {"type": "URL", "value": "https://example.ru/a"}, "statistics": "x"},
    row("https://example.ru/a", [{"date": "вчера", "field": "IMPRESSIONS", "value": 1.0}]),
    row("https://example.ru/a", [{"date": "2026-13-45", "field": "IMPRESSIONS", "value": 1.0}]),
    row("https://example.ru/a", [{"date": "2026-12-01", "field": "impressions?", "value": 1.0}]),
])
def test_row_shape_violation_is_bad_response(item):
    with pytest.raises(ApiError) as e:
        _qa_row(item)
    assert e.value.code == "bad_response"


@pytest.mark.parametrize("stats", [
    stat("2026-12-01", -1, 0), stat("2026-12-01", 1.5, 0),
    stat("2026-12-01", 3, 5),  # кликов больше показов
    stat("2026-12-01") + stat("2026-12-01"),  # повтор показателя за день
    [{"date": "2026-12-01", "field": "CLICKS", "value": 1.0}],  # нет показов
    [{"date": "2026-12-01", "field": "IMPRESSIONS", "value": float("inf")}],
    [{"date": "2026-12-01", "field": "IMPRESSIONS", "value": True}],
    stat("2026-12-02") + stat("2026-12-01", 10**13, 0),
])
def test_bad_numbers_break_only_this_row(stats):
    """С5 приемки PR 690: неверные числа одного адреса не отнимают у клиента весь сайт."""
    url, days, broken = _qa_row(row("https://example.ru/a", stats))
    assert url == "https://example.ru/a" and days is None and broken


def test_bad_row_counts_for_completeness_and_is_reported():
    api, _ = api_with((200, {"count": 2, "text_indicator_to_statistics": [
        row("https://example.ru/a", stat("2026-12-01")), row("https://example.ru/b", stat("2026-12-01", 3, 5))]}))
    got = api.webmaster_query_analytics_urls("T", HOST)
    assert got["complete"] and got["bad_urls"] == ["https://example.ru/b"] and list(got["urls"]) == [
        "https://example.ru/a"]


def test_unknown_upper_case_field_is_skipped_and_long_url_counts_without_days():
    url, days, _ = _qa_row(row("https://example.ru/a", stat("2026-12-01", extra=[
        {"date": "2026-12-01", "field": "NEW_FIELD", "value": 1.0}])))
    assert days["2026-12-01"]["impressions"] == 10
    long = "https://example.ru/" + "a" * 3000
    assert _qa_row(row(long, stat("2026-12-01")))[1] is None


def test_request_body_path_and_paging_until_count():
    first = [row("https://example.ru/p%d" % i, stat("2026-12-01")) for i in range(QA_PAGE)]
    api, rec = api_with((200, {"count": QA_PAGE + 1, "text_indicator_to_statistics": first}),
                        (200, {"count": QA_PAGE + 1, "text_indicator_to_statistics": [
                            row("https://example.ru/last", stat("2026-12-01"))]}))
    got = api.webmaster_query_analytics_urls("T", HOST)
    method, url, body = rec.calls[1]
    assert (method, url) == ("POST", BASE + "query-analytics/list")
    assert body == {"offset": 0, "limit": QA_PAGE, "device_type_indicator": "ALL", "text_indicator": "URL",
                    "search_location": "WEB_LOCATION"}
    assert rec.calls[2][2]["offset"] == QA_PAGE
    assert got["complete"] and got["unique"] == got["count"] == QA_PAGE + 1 and got["pages"] == 2
    assert got["dupes"] == 0 and got["bad_urls"] == []


def test_duplicates_between_pages_do_not_make_the_list_complete():
    page = [row("https://example.ru/a", stat("2026-12-01")), row("https://example.ru/b", stat("2026-12-01"))]
    api, _ = api_with((200, {"count": 3, "text_indicator_to_statistics": page}),
                      (200, {"count": 3, "text_indicator_to_statistics": [page[1]]}))  # сдвиг: повтор вместо третьей
    got = api.webmaster_query_analytics_urls("T", HOST)
    assert got["dupes"] == 1 and got["unique"] == 2 and not got["complete"]


def test_missing_count_is_never_complete():
    api, _ = api_with((200, {"text_indicator_to_statistics": [row("https://example.ru/a", stat("2026-12-01"))]}),
                      (200, {"text_indicator_to_statistics": []}))
    assert not api.webmaster_query_analytics_urls("T", HOST)["complete"]


def test_rejected_body_is_bad_request_without_retry():
    """С4 приемки PR 690: без повтора без search_location, числа другого охвата выдачи не смешиваются."""
    api, rec = api_with((400, {"error_code": "ENTITY_VALIDATION_ERROR"}))
    with pytest.raises(ApiError) as e:
        api.webmaster_query_analytics_urls("T", HOST)
    assert e.value.code == "bad_request" and len(rec.calls) == 2


@pytest.mark.parametrize("reply, code", [((403, {"error_code": "ACCESS_FORBIDDEN"}), "forbidden"),
                                         ((404, {"error_code": "HOST_NOT_FOUND"}), "host_not_found"),
                                         ((200, {"count": 1}), "bad_response")])
def test_refusals_map_to_codes(reply, code):
    api, _ = api_with(reply)
    with pytest.raises(ApiError) as e:
        api.webmaster_query_analytics_urls("T", HOST)
    assert e.value.code == code


def test_check_runs_before_every_page():
    calls = []
    api, _ = api_with((200, {"count": 1, "text_indicator_to_statistics": [row("https://example.ru/a",
                                                                              stat("2026-12-01"))]}))
    api.webmaster_query_analytics_urls("T", HOST, check=lambda: calls.append(1))
    assert calls == [1]


# ---- дни и отрезки -------------------------------------------------------------------------------------------------

READ = datetime(2026, 12, 20, 6, 0, tzinfo=UTC)  # чтение 20.12: две недели 07.12-20.12


def listing(urls, complete=True, bad=()):
    return {"urls": urls, "bad_urls": list(bad), "count": len(urls) + len(bad), "unique": len(urls) + len(bad),
            "dupes": 0, "rows": len(urls) + len(bad), "pages": 1, "complete": complete}


def days(first, last, impressions=10, clicks=1, position=3.0):
    out, d = {}, first
    while d <= last:
        out[d.isoformat()] = {"impressions": impressions, "clicks": clicks, "position": position}
        d += timedelta(days=1)
    return out


def published(db, cid, title, day, url):
    make_published(db, db.get(Client, cid), title, datetime(day.year, day.month, day.day, 9, tzinfo=UTC), url)
    return db.scalar(select(Publication.id).where(Publication.url == url))


def record(db, cid, got, at=READ):
    """Публичные счетчики и подробности вместе (в сборщике они расходятся по разным журналам)."""
    with session_factory()() as s:
        public, detail = ar.record_search(s, cid, SUBJECT, WEBHOST, got, at, wc.url_key)
    assert not set(public) & set(detail)
    assert not set(public) & {"qa_articles", "qa_matched", "qa_nonzero_days", "qa_newest_nonzero_age"}
    return Counter(public) + Counter(detail) or Counter(public)


def close(db, cid, today):
    with session_factory()() as s:
        return ar.close_spans(s, cid, SUBJECT, WEBHOST, today)


def result(db, pid, span):
    db.expire_all()
    return db.get(ArticleResult, (pid, ar.SOURCE_YANDEX, span))


def test_incomplete_read_writes_nothing(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    got = record(db, cid, listing({SITE + "/a": days(date(2026, 12, 7), date(2026, 12, 16))}, complete=False))
    assert got["qa_incomplete"] == 1 and db.scalars(select(YandexQaDay)).first() is None


def test_complete_read_records_days_ages_sums_and_only_our_articles(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    pid = published(db, cid, "Наша", date(2026, 12, 1), SITE + "/a")
    published(db, cid, "Другой сайт", date(2026, 12, 1), "https://blog.other.ru/a")
    got = record(db, cid, listing({SITE + "/a/": days(date(2026, 12, 7), date(2026, 12, 16), 10, 1),
                                   SITE + "/chuzhaya": days(date(2026, 12, 7), date(2026, 12, 16), 5, 0)}))
    marks = {r.day: r for r in db.scalars(select(YandexQaDay).where(YandexQaDay.client_id == cid))}
    assert sorted(marks) == [date(2026, 12, 7) + timedelta(days=i) for i in range(14)]  # окно Яндекса целиком
    assert marks[date(2026, 12, 16)].read_age == 4 and marks[date(2026, 12, 7)].read_age == 13
    assert marks[date(2026, 12, 20)].read_age == 0 and marks[date(2026, 12, 20)].impressions == 0
    assert (marks[date(2026, 12, 10)].impressions, marks[date(2026, 12, 10)].clicks) == (15, 1)  # весь сайт
    rows = list(db.scalars(select(ArticleSearchDay)))
    # чужие страницы и статья другого сайта не хранятся; наша статья участвовала в чтении всех 14 дней: 10 дней с
    # показами и 4 дня нулями (нет строки = вне охвата, не ноль, #863)
    assert {r.publication_id for r in rows} == {pid} and len(rows) == 14
    assert sum(1 for r in rows if r.impressions == 0 and r.clicks == 0 and r.position is None) == 4
    assert got["qa_articles"] == 1 and got["qa_matched"] == 1 and got["qa_days_written"] == 14
    assert got["qa_oldest_age"] == 13 and got["qa_newest_nonzero_age"] == 4


def test_whole_window_counts_as_read_even_if_site_had_no_rows(web, db, gw):
    """С2 приемки PR 690: полное чтение отмечает все дни окна, и при редких показах, и при пустом ответе."""
    cid, _ = setup_client(web, db, gw)
    record(db, cid, listing({SITE + "/a": {"2026-12-08": {"impressions": 3, "clicks": 0, "position": 2.0},
                                           "2026-12-12": {"impressions": 1, "clicks": 0, "position": 9.0}}}))
    marks = {r.day: r.impressions for r in db.scalars(select(YandexQaDay))}
    want = {date(2026, 12, 7) + timedelta(days=i): 0 for i in range(14)}
    assert marks == want | {date(2026, 12, 8): 3, date(2026, 12, 12): 1}
    got = record(db, cid, listing({}), READ + timedelta(days=1))  # count=0: у сайта нет показов
    db.expire_all()
    # дни с показами из прошлого чтения нулями не перезаписываются (С9), остальные 12 отмечены
    assert got["qa_days_written"] == 12 and got["qa_kept_days"] == 2 and "qa_oldest_age" not in got
    assert max(r.day for r in db.scalars(select(YandexQaDay))) == date(2026, 12, 21)


def test_rows_outside_window_do_not_mark_or_erase_days(web, db, gw):
    """С1 приемки PR 690: одна строка со старой датой не отмечает прочитанными нулями дни вне окна."""
    cid, _ = setup_client(web, db, gw)
    pid = published(db, cid, "Наша", date(2026, 11, 20), SITE + "/a")
    record(db, cid, listing({SITE + "/a": days(date(2026, 11, 20), date(2026, 12, 3))}),
           datetime(2026, 12, 3, 6, tzinfo=UTC))
    got = record(db, cid, listing({SITE + "/a": days(date(2026, 12, 7), date(2026, 12, 16)),
                                   SITE + "/chuzhaya": days(date(2026, 10, 20), date(2026, 10, 20))}))
    db.expire_all()
    assert got["qa_out_of_window"] == 1 and got["qa_oldest_age"] == 13
    assert db.get(YandexQaDay, (cid, date(2026, 10, 20))) is None
    assert db.get(YandexQaDay, (cid, date(2026, 11, 25))).impressions == 10  # прежнее чтение не тронуто
    assert db.get(ArticleSearchDay, (pid, date(2026, 11, 25))).impressions == 10


def test_daily_reads_with_one_stray_old_row_give_true_after28(web, db, gw, monkeypatch):
    """С1, сценарий приемки: 10 показов в день, ежедневные чтения, в одном чтении чужая строка за 20.10."""
    monkeypatch.setattr(ar, "FINAL_DAYS", 4)
    cid, _ = setup_client(web, db, gw)
    start = date(2026, 11, 1)
    pid = published(db, cid, "Наша", start, SITE + "/a")
    for n in range(1, 33):
        at = datetime(2026, 11, 1, 6, tzinfo=UTC) + timedelta(days=n)
        urls = {SITE + "/a": days(max(start, at.date() - timedelta(days=13)), at.date() - timedelta(days=1))}
        if n == 20:
            urls[SITE + "/chuzhaya"] = days(date(2026, 10, 20), date(2026, 10, 20))
        record(db, cid, listing(urls), at)
    close(db, cid, date(2026, 12, 3))
    res = result(db, pid, "after28")
    assert res.status == "ok" and res.impressions == 280


def test_revision_is_measured_on_site_sums_even_without_our_articles(web, db, gw):
    """У2 приемки PR 677: у новой статьи показов может не быть, пересмотр меряется по суммам всего сайта."""
    cid, _ = setup_client(web, db, gw)
    record(db, cid, listing({SITE + "/x": days(date(2026, 12, 7), date(2026, 12, 16), 10, 1)}))
    later = days(date(2026, 12, 8), date(2026, 12, 17), 10, 1)
    later["2026-12-12"]["impressions"] = 11  # Яндекс досчитал день возрастом 9 дней (на второе чтение)
    got = record(db, cid, listing({SITE + "/x": later}), READ + timedelta(days=1))
    # 12.12 пересмотрен в возрасте 9, 17.12 (возраст 4) в первом чтении еще был пуст: так меряется задержка
    assert got["qa_revised_days"] == 2 and got["qa_revised_max_age"] == 9 and got["qa_articles"] == 0


def test_bad_foreign_row_skips_revision_and_bad_own_row_writes_nothing(web, db, gw):
    """С5: чужая неверная строка не мешает записи (но пересмотр в таком чтении не меряется), своя неверная
    строка останавливает запись: иначе у статьи были бы ложные «нет строк»."""
    cid, _ = setup_client(web, db, gw)
    published(db, cid, "Наша", date(2026, 12, 1), SITE + "/a")
    record(db, cid, listing({SITE + "/x": days(date(2026, 12, 7), date(2026, 12, 16), 10, 1)}))
    got = record(db, cid, listing({SITE + "/x": days(date(2026, 12, 8), date(2026, 12, 17), 12, 1)},
                                  bad=[SITE + "/y"]), READ + timedelta(days=1))
    assert got["qa_bad_rows"] == 1 and got["qa_days_written"] == 14 and "qa_revised_days" not in got
    got = record(db, cid, listing({SITE + "/x": days(date(2026, 12, 9), date(2026, 12, 18))},
                                  bad=[SITE + "/a/"]), READ + timedelta(days=2))
    assert got["qa_bad_own_row"] == 1 and "qa_days_written" not in got
    assert db.get(YandexQaDay, (cid, date(2026, 12, 22))) is None


def test_one_bad_foreign_row_does_not_fake_revisions_next_day(web, db, gw):
    """С8 приемки PR 690: три чтения подряд, во втором чужая строка с неверными числами. Заниженные суммы не
    сохраняются, поэтому третье чтение не видит ложного пересмотра."""
    cid, _ = setup_client(web, db, gw)
    for n, bad in enumerate((False, True, False)):
        at = READ + timedelta(days=n)
        urls = {SITE + "/x": days(at.date() - timedelta(days=13), at.date(), 10, 1)}
        if not bad:
            urls[SITE + "/y"] = days(at.date() - timedelta(days=13), at.date(), 5, 0)
        got = record(db, cid, listing(urls, bad=[SITE + "/y"] if bad else ()), at)
    assert "qa_revised_days" not in got and "qa_revised_max_age" not in got
    db.expire_all()
    assert db.get(YandexQaDay, (cid, date(2026, 12, 15))).impressions == 15  # полные суммы первого чтения
    assert db.get(YandexQaDay, (cid, date(2026, 12, 22))).impressions == 15


def short_window_reads(db, cid, start, shown=9):
    """Яндекс отдает только shown дней (R-shown..R-1), статья с 10 показами в день, 32 ежедневных чтения."""
    for n in range(1, 33):
        at = datetime(start.year, start.month, start.day, 6, tzinfo=UTC) + timedelta(days=n)
        record(db, cid, listing({SITE + "/a": days(max(start, at.date() - timedelta(days=shown)),
                                                    at.date() - timedelta(days=1))}), at)


def test_short_yandex_window_never_turns_shown_days_into_zeros(web, db, gw, monkeypatch):
    """С9 приемки PR 690: окно Яндекса короче 14 дней. День левее ответа с показами в базе нулями не перезаписывается;
    порог не больше реального окна дает верный ok, порог больше окна дает честный gap, но не ложное no_rows."""
    start = date(2026, 11, 1)
    cid, _ = setup_client(web, db, gw)
    pid = published(db, cid, "Наша", start, SITE + "/a")
    short_window_reads(db, cid, start)
    db.expire_all()
    assert db.get(YandexQaDay, (cid, date(2026, 11, 7))).impressions == 10
    assert db.get(ArticleSearchDay, (pid, date(2026, 11, 7))).impressions == 10
    monkeypatch.setattr(ar, "FINAL_DAYS", 8)
    close(db, cid, date(2026, 12, 3))
    assert result(db, pid, "after7").status == "ok" and result(db, pid, "after7").impressions == 70


def test_short_yandex_window_with_too_high_threshold_is_gap_not_no_rows(web, db, gw, monkeypatch):
    start = date(2026, 11, 1)
    cid, _ = setup_client(web, db, gw)
    pid = published(db, cid, "Наша", start, SITE + "/a")
    short_window_reads(db, cid, start)
    monkeypatch.setattr(ar, "FINAL_DAYS", 11)
    close(db, cid, date(2026, 12, 3))
    assert result(db, pid, "after7").error == "gap"


def test_older_read_does_not_overwrite_newer(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    record(db, cid, listing({SITE + "/x": days(date(2026, 12, 7), date(2026, 12, 16), 10)}))
    got = record(db, cid, listing({SITE + "/x": days(date(2026, 12, 7), date(2026, 12, 16), 99)}),
                 READ - timedelta(hours=1))
    assert got["qa_days_written"] == 0
    assert {r.impressions for r in db.scalars(select(YandexQaDay))} == {10, 0}  # 99 из старого чтения нет


def test_threshold_unset_writes_no_spans(web, db, gw, monkeypatch):
    monkeypatch.setattr(ar, "FINAL_DAYS", 14)  # окончательного дня в двух неделях Яндекса нет
    cid, _ = setup_client(web, db, gw)
    published(db, cid, "Наша", date(2026, 12, 1), SITE + "/a")
    assert close(db, cid, date(2026, 12, 30))["qa_threshold_unset"] == 1
    assert db.scalars(select(ArticleResult)).first() is None


@pytest.mark.parametrize("value", [0, 14, 20, True, "4"])
def test_threshold_out_of_range_counts_as_unset(db, monkeypatch, value):
    monkeypatch.setattr(ar, "FINAL_DAYS", value)
    assert ar.final_days(db, None) is None and ar.measured_final(db)["basis"] == "manual"


# ---- порог окончательности меряет сервер (Issue #2069) ---------------------------------------------------------------


def measured(db):
    db.expire_all()
    db.rollback()
    got = ar.measured_final(db, db.scalar(select(YandexQaRun.client_id).limit(1)))
    return got["days"], got["basis"], got["runs"], got["max_age"]


def read_daily(db, cid, reads, first=READ, revise=None, shows=10, values=None):
    """Чтения сайта в дни first + n без пересмотров; revise {номер чтения: возраст дня}: этот день изменился. values:
    показы по дням, чтобы продолжить прежние чтения."""
    values = {} if values is None else values
    for n in reads:
        at = first + timedelta(days=n)
        window = [at.date() - timedelta(days=i) for i in range(14)]
        for day in window:
            values.setdefault(day, shows)
        if n in (revise or {}):
            values[at.date() - timedelta(days=revise[n])] += 1
        record(db, cid, listing({SITE + "/x": {d.isoformat(): {"impressions": values[d], "clicks": 0, "position": 5.0}
                                               for d in window}}), at)
    return values


def test_threshold_is_assumed_until_seven_measuring_reads(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    assert measured(db) == (8, "assumed", 0, None)
    seen = read_daily(db, cid, range(7))  # первое чтение сравнивать не с чем: измерений шесть
    assert measured(db) == (8, "assumed", 6, None)
    read_daily(db, cid, [7], values=seen)
    assert measured(db) == (3, "measured", 7, None)  # пересмотров нет: порог не ниже ожидания чисел сайта


def test_revised_old_day_moves_the_threshold_and_leaves_with_its_read(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    seen = read_daily(db, cid, range(3), revise={2: 9})
    assert measured(db) == (10, "assumed", 2, 9)  # до полного измерения пересмотр порог только поднимает
    read_daily(db, cid, range(3, 9), revise={7: 5}, values=seen)
    assert measured(db) == (10, "measured", 7, 9)
    read_daily(db, cid, [9], values=seen)
    assert measured(db) == (6, "measured", 7, 5)  # пересмотр старше семи последних измерений больше не действует
    run = db.get(YandexQaRun, (cid, READ.date() + timedelta(days=7)))
    assert (run.checked_days, run.revised_days, run.revised_age) == (13, 1, 5)


def put_runs(db, *ages, reads=7, hosts=None):
    """Сайты с полным измерением; ages: самый старый пересмотр каждого (None: не было), замечен в последнем чтении."""
    ids = []
    for i, age in enumerate(ages):
        client = Client(name="Сайт %d" % i, slug="s%d" % i)
        db.add(client)
        db.flush()
        host = (hosts or {}).get(i, "https:s%d.example:443" % i)
        db.add(Site(client_id=client.id, url="https://s%d.example" % i, engine="other", webmaster_host_id=host))
        for n in range(reads):
            hit = age is not None and n == reads - 1
            db.add(YandexQaRun(client_id=client.id, read_day=READ.date() + timedelta(days=n), checked_days=13,
                               revised_days=int(hit), revised_age=age if hit else None))
        ids.append(client.id)
    db.commit()
    return ids


def test_one_site_with_an_old_revision_does_not_stop_the_others(db):
    """Issue #2147: пересмотр возрастом 13 дней у одного сайта. Ему порога нет, остальным осторожные 8 дней."""
    odd, *rest = put_runs(db, 13, None, 4, None)
    assert ar.final_days(db, odd) is None
    assert {ar.final_days(db, cid) for cid in rest} == {8}
    got = ar.measured_final(db)
    assert (got["days"], got["confirmed"], got["sites_unset"], got["max_age"]) == (8, 4, 1, 13)


@pytest.mark.parametrize("ages, days", [
    ((13, 13, None), None),  # подтвердил второй сайт: так Яндекс досчитывает, окончательных дней нет ни у кого
    ((13, 10, None), 11),  # общий возраст тот, что видели оба
    ((5, None, None), 6), ((9, None, None), 8), ((None, None, None), 3), ((13,), 8),
    ((13, 13) + (4,) * 1 + (None,) * 27, 8),  # 30 сайтов: нужно три, третий видел 4
    ((13, 13, 13) + (None,) * 27, None),
])
def test_shared_threshold_needs_other_sites(db, ages, days):
    put_runs(db, *ages)
    assert ar.measured_final(db)["days"] == days


def test_site_whose_reads_measured_nothing_is_not_counted(db):
    _, quiet = put_runs(db, 4, None)
    db.execute(YandexQaRun.__table__.update().where(YandexQaRun.client_id == quiet).values(checked_days=0))
    db.commit()
    assert ar.measured_final(db)["sites"] == 1


def test_two_projects_of_one_site_do_not_confirm_each_other(db):
    put_runs(db, 13, 13, None, hosts={0: "https:one.example:443", 1: "https:ONE.example:443/"})
    assert ar.measured_final(db)["days"] == 8


def test_before_full_measurement_one_site_raises_only_itself(db):
    odd, other = put_runs(db, 10, None, reads=3)
    assert (ar.final_days(db, odd), ar.final_days(db, other)) == (11, 8)


def test_lost_shared_threshold_is_noted_for_the_team_and_taken_back(db, monkeypatch):
    def state():
        ar.watch_final(session_factory())
        db.expire_all()
        return db.get(JobHealth, "yandex").error
    ids = put_runs(db, 13, None)
    assert state() is None  # один сайт: общий порог есть
    sixth = READ.date() + timedelta(days=6)
    db.execute(YandexQaRun.__table__.update().where(YandexQaRun.client_id == ids[1], YandexQaRun.read_day == sixth)
               .values(revised_days=1, revised_age=13))
    db.commit()
    assert state() == "off:no_final_day"
    monkeypatch.setattr(ar, "FINAL_DAYS", 14)
    assert state() is None  # выключено рукой: это решение, а не сбой


@pytest.mark.parametrize("name, checked", [("webmaster", True), ("metrika", False)])
def test_webmaster_collect_checks_the_shared_threshold(db, monkeypatch, name, checked):
    """Порог сверяет сам суточный сбор Вебмастера: без этого вызова команда о пропавшем пороге не узнает."""
    module = {"webmaster": wc, "metrika": metrika_collect}[name]
    monkeypatch.setattr(module, "run", lambda *a, **kw: Counter())
    assert token_health._collect_yandex(name, name, session_factory, 0.0, 1.0) is False
    db.expire_all()
    assert (db.get(JobHealth, "yandex") is not None) is checked


def test_missed_reads_do_not_measure_and_do_not_age_the_revision(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    read_daily(db, cid, (0, 1, 2, 8), revise={8: 8})
    # чтения 0-2 и 8: последнее видит дни через шесть суток после прежнего. Измененный день был прочитан в возрасте 2
    # (чтение 2), сейчас ему 8: доказано только то, что в возрасте 2 число не было окончательным
    assert measured(db) == (8, "assumed", 2, 3)
    run = db.get(YandexQaRun, (cid, READ.date() + timedelta(days=8)))
    assert (run.checked_days, run.revised_days, run.revised_age) == (0, 1, 3)
    record(db, cid, listing({SITE + "/x": days(date(2026, 12, 15), date(2026, 12, 28))}),
           READ + timedelta(days=8, hours=7))  # второе чтение за день измерением не становится
    assert measured(db)[2] == 2


def test_site_without_enough_shown_days_does_not_measure(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    read_daily(db, cid, range(9), shows=0)
    assert measured(db) == (8, "assumed", 0, None)


def test_bad_row_and_incomplete_reads_leave_no_measurement(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    read_daily(db, cid, [0])
    record(db, cid, listing({SITE + "/x": days(date(2026, 12, 8), date(2026, 12, 21))}, bad=[SITE + "/y"]),
           READ + timedelta(days=1))
    record(db, cid, listing({}, complete=False), READ + timedelta(days=2))
    assert [r.read_day for r in db.scalars(select(YandexQaRun))] == [READ.date()]


def test_reads_with_a_bad_foreign_row_do_not_age_the_next_revision(web, db, gw):
    """Самопроверка: такие чтения сумм не обновляют. День изменился в возрасте 1, увидели через десять чтений: доказан
    возраст 1, а не 11 (порог 12 выключил бы выводы всем клиентам), и замером это чтение не считается."""
    cid, _ = setup_client(web, db, gw)
    read_daily(db, cid, [0])
    for n in range(1, 11):
        record(db, cid, listing({SITE + "/x": days(date(2026, 12, 8), date(2026, 12, 21))}, bad=[SITE + "/y"]),
               READ + timedelta(days=n))
    read_daily(db, cid, [11], revise={11: 11})
    assert measured(db) == (8, "assumed", 0, 1)
    run = db.get(YandexQaRun, (cid, READ.date() + timedelta(days=11)))
    assert (run.checked_days, run.revised_days, run.revised_age) == (0, 1, 1)


def test_revision_seen_by_another_client_moves_only_the_common_threshold(web, db, gw):
    """Порог общий: он о том, как Яндекс досчитывает дни. Дни и статьи второго клиента при этом не читаются."""
    cid, _ = setup_client(web, db, gw)
    other = make_client(db)
    read_daily(db, other, range(9), revise={4: 11})
    assert measured(db) == (12, "measured", 7, 11)
    assert not ar.search_was_read(db, cid) and ar.search_was_read(db, other)  # новый клиент: сбор еще не шел
    assert db.scalars(select(YandexQaRun).where(YandexQaRun.client_id == cid)).first() is None


def test_old_measurements_are_cleaned(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    read_daily(db, cid, [-ar.QA_RETAIN_DAYS - 1, 0])
    assert [r.read_day for r in db.scalars(select(YandexQaRun))] == [READ.date()]


def test_after7_ok_when_every_day_was_read_at_final_age(web, db, gw, monkeypatch):
    monkeypatch.setattr(ar, "FINAL_DAYS", 4)
    cid, _ = setup_client(web, db, gw)
    pid = published(db, cid, "Наша", date(2026, 12, 3), SITE + "/a")
    page = days(date(2026, 12, 3), date(2026, 12, 9), 10, 1, 3.0)
    page["2026-12-04"] = {"impressions": 30, "clicks": 3, "position": 7.0}
    # день 09.12 окончателен при чтении 13.12 и позже: одно чтение 16.12 покрывает 03-12.12 возрастом 4-13
    record(db, cid, listing({SITE + "/a": page | days(date(2026, 12, 10), date(2026, 12, 12), 0, 0, None)}),
           datetime(2026, 12, 16, 6, tzinfo=UTC))
    got = close(db, cid, date(2026, 12, 16))
    res = result(db, pid, "after7")
    assert got["qa_spans_ok"] == 1 and res.status == "ok"
    assert (res.impressions, res.clicks) == (90, 9) and res.ctr == pytest.approx(0.1)
    assert res.position == pytest.approx((60 * 3 + 30 * 7) / 90, abs=0.01)  # средняя с весом показов
    assert (res.period_from, res.period_to) == (date(2026, 12, 3), date(2026, 12, 9))
    assert result(db, pid, "after28") is None  # after28 еще не закончился


def test_stopped_collector_gives_gap_not_false_zero(web, db, gw, monkeypatch):
    """У1 приемки PR 677: день прочитан только на следующий день (там нули), потом сборщик стоял две недели.
    Окончательным такой день не был: отрезок навсегда gap, а не ok с нулем."""
    monkeypatch.setattr(ar, "FINAL_DAYS", 4)
    cid, _ = setup_client(web, db, gw)
    pid = published(db, cid, "Наша", date(2026, 12, 1), SITE + "/a")
    for n in range(0, 8):  # ежедневные чтения 02-09.12: день 08.12 прочитан в возрасте 1, правый край в нулях
        at = datetime(2026, 12, 2 + n, 6, tzinfo=UTC)
        record(db, cid, listing({SITE + "/a": days(at.date() - timedelta(days=13), at.date() - timedelta(days=1),
                                                    0, 0, None)}), at)
    assert close(db, cid, date(2026, 12, 9))["qa_spans_ok"] == 0
    got = close(db, cid, date(2026, 12, 23))  # сборщик стоял 10-22.12; 07.12 старше двух недель
    res = result(db, pid, "after7")
    assert got["qa_spans_gap"] == 1 and res.status == "error" and res.error == "gap"
    assert res.impressions is None and res.clicks is None


def test_not_final_day_inside_two_weeks_waits(web, db, gw, monkeypatch):
    monkeypatch.setattr(ar, "FINAL_DAYS", 4)
    cid, _ = setup_client(web, db, gw)
    pid = published(db, cid, "Наша", date(2026, 12, 3), SITE + "/a")
    record(db, cid, listing({SITE + "/a": days(date(2026, 12, 1), date(2026, 12, 11))}),
           datetime(2026, 12, 12, 6, tzinfo=UTC))  # день 09.12 прочитан в возрасте 3: меньше порога
    assert close(db, cid, date(2026, 12, 13)) == Counter()
    assert result(db, pid, "after7") is None
    record(db, cid, listing({SITE + "/a": days(date(2026, 12, 1), date(2026, 12, 12))}),
           datetime(2026, 12, 13, 6, tzinfo=UTC))
    assert close(db, cid, date(2026, 12, 13))["qa_spans_ok"] == 1


def test_read_days_without_article_rows_give_no_rows(web, db, gw, monkeypatch):
    monkeypatch.setattr(ar, "FINAL_DAYS", 4)
    cid, _ = setup_client(web, db, gw)
    pid = published(db, cid, "Наша", date(2026, 12, 3), SITE + "/a")
    record(db, cid, listing({SITE + "/other": days(date(2026, 12, 3), date(2026, 12, 12))}),
           datetime(2026, 12, 16, 6, tzinfo=UTC))
    assert close(db, cid, date(2026, 12, 16))["qa_spans_no_rows"] == 1
    res = result(db, pid, "after7")
    assert res.status == "no_rows" and res.impressions is None


def test_read_has_no_200_cap_and_every_article_gets_every_day(web, db, gw):
    """#863: прежде record_search брал 200 новых статей (MAX_PAGES), 201-я в чтение не входила. Теперь входят все
    статьи сайта; у статьи без строк в ответе Яндекса 14 дней нулями, у статьи другого сайта и без адреса строк нет."""
    cid, _ = setup_client(web, db, gw)
    ids = [published(db, cid, "Статья %03d" % i, date(2026, 6, 1) + timedelta(days=i), SITE + "/s%03d" % i)
           for i in range(201)]
    other = published(db, cid, "Другой сайт", date(2026, 6, 1), "https://blog.other.ru/a")
    make_published(db, db.get(Client, cid), "Без адреса", datetime(2026, 6, 1, 9, tzinfo=UTC), None)
    newest = {SITE + "/s%03d" % i: days(date(2026, 12, 7), date(2026, 12, 20), 2, 1, 5.0) for i in range(1, 201)}
    got = record(db, cid, listing(newest))
    assert got["qa_articles"] == 201 and got["qa_matched"] == 200
    per = Counter(r.publication_id for r in db.scalars(select(ArticleSearchDay)))
    assert set(per) == set(ids) and set(per.values()) == {14} and other not in per
    oldest = list(db.scalars(select(ArticleSearchDay).where(ArticleSearchDay.publication_id == ids[0])))
    assert {(r.impressions, r.clicks, r.position) for r in oldest} == {(0, 0, None)}


def test_day_the_article_was_outside_the_read_gives_gap_not_no_rows(web, db, gw, monkeypatch):
    """Адрес статьи был на другом сайте, затем перенесен на сайт Вебмастера. Дни, последнее чтение которых статью не
    включало, а перечитать их уже нельзя, дают gap, а не ложное «нет строк». До #863 было no_rows."""
    monkeypatch.setattr(ar, "FINAL_DAYS", 4)
    cid, _ = setup_client(web, db, gw)
    pid = published(db, cid, "Наша", date(2026, 12, 3), "https://blog.other.ru/a")
    for n in range(4, 24):
        at = datetime(2026, 12, n, 6, tzinfo=UTC)
        if n == 20:
            db.execute(text("UPDATE publication SET url = :u WHERE id = :p"), {"u": SITE + "/a", "p": pid})
            db.commit()
        record(db, cid, listing({SITE + "/other": days(at.date() - timedelta(days=13), at.date(), 1, 0, 9.0)}), at)
    got = close(db, cid, date(2026, 12, 23))
    res = result(db, pid, "after7")
    assert got["qa_spans_gap"] >= 1 and res.status == "error" and res.error == "gap"


def test_recent_day_outside_the_read_waits_for_the_next_read(web, db, gw, monkeypatch):
    monkeypatch.setattr(ar, "FINAL_DAYS", 4)
    cid, _ = setup_client(web, db, gw)
    pid = published(db, cid, "Наша", date(2026, 12, 3), SITE + "/a")
    at = datetime(2026, 12, 16, 6, tzinfo=UTC)
    record(db, cid, listing({SITE + "/other": days(date(2026, 12, 3), date(2026, 12, 12))}), at)
    with session_factory()() as s:  # день 05.12 статья в чтении не участвовала: перечитать можно, решать рано
        s.execute(text("DELETE FROM article_search_day WHERE publication_id = :p AND day = '2026-12-05'"), {"p": pid})
        s.commit()
    assert close(db, cid, date(2026, 12, 16)) == Counter() and result(db, pid, "after7") is None
    record(db, cid, listing({SITE + "/other": days(date(2026, 12, 3), date(2026, 12, 12))}),
           datetime(2026, 12, 17, 6, tzinfo=UTC))
    assert close(db, cid, date(2026, 12, 17))["qa_spans_no_rows"] == 1


def test_decided_span_is_not_recomputed_and_other_site_rows_ignored(web, db, gw, monkeypatch):
    monkeypatch.setattr(ar, "FINAL_DAYS", 4)
    cid, _ = setup_client(web, db, gw)
    pid = published(db, cid, "Наша", date(2026, 12, 3), SITE + "/a")
    record(db, cid, listing({SITE + "/a": days(date(2026, 12, 3), date(2026, 12, 12), 10)}),
           datetime(2026, 12, 16, 6, tzinfo=UTC))
    close(db, cid, date(2026, 12, 16))
    record(db, cid, listing({SITE + "/a": days(date(2026, 12, 4), date(2026, 12, 13), 50)}),
           datetime(2026, 12, 17, 6, tzinfo=UTC))
    assert close(db, cid, date(2026, 12, 17))["qa_spans_ok"] == 0
    assert result(db, pid, "after7").impressions == 70
    with session_factory()() as s:  # день прочитан с другого сайта Вебмастера: в отрезок не засчитывается
        span = (date(2026, 12, 3), date(2026, 12, 9))
        assert ar._yandex_window(s, cid, pid, "https:other.ru:443", span, date(2026, 12, 16), 4) is None
        # самый старый день отрезка достиг двух недель и не прочитан с того сайта: дочитать нельзя, gap
        assert ar._yandex_window(s, cid, pid, "https:other.ru:443", span, date(2026, 12, 17), 4) == ("gap", None)


def test_old_days_are_cleaned(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    published(db, cid, "Наша", date(2026, 9, 1), SITE + "/a")
    record(db, cid, listing({SITE + "/a": days(date(2026, 9, 1), date(2026, 9, 10))}),
           datetime(2026, 9, 12, 6, tzinfo=UTC))
    assert db.scalars(select(ArticleSearchDay)).first() is not None
    record(db, cid, listing({SITE + "/a": days(date(2026, 12, 7), date(2026, 12, 16))}))
    db.expire_all()
    assert min(r.day for r in db.scalars(select(YandexQaDay))) == date(2026, 12, 7)
    assert min(r.day for r in db.scalars(select(ArticleSearchDay))) == date(2026, 12, 7)


# ---- сборщик -------------------------------------------------------------------------------------------------------


class QaWm(FakeWm):
    def __init__(self, got=None, error=None):
        super().__init__()
        self.qa = got
        self.qa_error = error

    def webmaster_query_analytics_urls(self, token, host_id, check=None):
        if check is not None:
            check()
        self._hit("qa", token, host_id)
        if self.qa_error is not None:
            raise self.qa_error
        return self.qa


def run(gw, api, **kw):
    return wc.run(session_factory(), gw, api, fetch=FakeSite(), **kw)


def test_flag_off_by_default_no_call(web, db, gw, monkeypatch):
    monkeypatch.delenv(ar.QA_FLAG, raising=False)
    setup_client(web, db, gw)
    api = QaWm(listing({}))
    run(gw, api)
    assert "qa" not in api.names()


def test_flag_on_reads_records_and_prints_only_counters(web, db, gw, monkeypatch):
    monkeypatch.setenv(ar.QA_FLAG, "on")
    cid, _ = setup_client(web, db, gw)
    today = now().date()
    api = QaWm(listing({SITE + "/a": days(today - timedelta(days=13), today - timedelta(days=4))}))
    counts = run(gw, api)
    assert api.names().count("qa") == 1 and counts["qa_ok"] == 1 and counts["qa_days_written"] == 14
    assert "qa_threshold_unset" not in counts  # порог есть и до первого полного измерения
    # Д3 приемки PR 690: величины сайта клиента в публичную строку итога не идут (решение 133)
    assert not set(counts) & {"qa_count", "qa_rows", "qa_unique", "qa_pages", "qa_dupes", "qa_articles",
                              "qa_matched", "qa_nonzero_days", "qa_newest_nonzero_age"}
    assert db.scalars(select(YandexQaDay).where(YandexQaDay.client_id == cid)).first() is not None
    assert all(k.isascii() and k.replace("_", "").isalpha() for k in counts)  # белый список token-health-run
    counts = run(gw, api)  # второй прогон в течение 6 часов: Яндекс не вызывается
    assert api.names().count("qa") == 1 and counts["qa_recent"] == 1


def test_rate_limit_stops_client(web, db, gw, monkeypatch):
    monkeypatch.setenv(ar.QA_FLAG, "on")
    setup_client(web, db, gw)
    api = QaWm(error=ApiError("rate_limited", 120))
    counts = run(gw, api)
    assert counts["qa_rate_limited"] == 1 and counts["stopped_rate_limited"] == 1
    assert not any(k.startswith("sitemap_") for k in counts) and "submit" not in api.names()


def test_refusal_is_counted_and_sitemap_still_runs(web, db, gw, monkeypatch):
    monkeypatch.setenv(ar.QA_FLAG, "on")
    setup_client(web, db, gw)
    api = QaWm(error=ApiError("forbidden"))
    counts = run(gw, api)
    assert counts["qa_forbidden"] == 1 and counts["error"] == 0
    assert any(k.startswith("sitemap_") for k in counts)  # отказ мониторинга не мешает карте сайта


@pytest.mark.parametrize("fail", [{"qa": ApiError("forbidden")}, {"qa": ApiError("bad_response")},
                                  {"host_verified": ApiError("forbidden")}, {"qa": ClientTimeout()}])
def test_refusal_still_decides_spans(web, db, gw, monkeypatch, fail):
    """С3 приемки PR 690: при отказе чтения или прав отрезки решаются по базе, а не висят pending навсегда."""
    monkeypatch.setenv(ar.QA_FLAG, "on")
    monkeypatch.setattr(ar, "FINAL_DAYS", 4)
    cid, _ = setup_client(web, db, gw)
    pid = published(db, cid, "Наша", now().date() - timedelta(days=40), SITE + "/a")
    api = QaWm(listing({}))
    api.fail.update(fail)
    counts = run(gw, api)
    assert counts["qa_spans_gap"] == 2
    assert result(db, pid, "after7").error == "gap" and result(db, pid, "after28").error == "gap"


def test_store_error_is_counted_not_raised(web, db, gw, monkeypatch):
    monkeypatch.setenv(ar.QA_FLAG, "on")
    setup_client(web, db, gw)
    monkeypatch.setattr(ar, "record_search", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    counts = run(gw, QaWm(listing({})))
    assert counts["qa_store_error"] == 1 and counts["error"] == 0


# ---- ответ кабинета ------------------------------------------------------------------------------------------------


def test_view_says_why_yandex_numbers_are_missing(web, db, gw, monkeypatch):
    monkeypatch.delenv(ar.QA_FLAG, raising=False)
    cid, _ = setup_client(web, db, gw)
    published(db, cid, "Наша", now().date() - timedelta(days=40), SITE + "/a")
    body = web.get("/api/published/results", headers=H).json()
    assert body["yandex"] == "not_collected"
    win = body["items"][0]["yandex_windows"]
    assert set(win) == {"after7", "after28"}
    assert win["after7"]["status"] == "unavailable" and win["after7"]["reason"] == "not_collected"
    monkeypatch.setenv(ar.QA_FLAG, "on")
    assert web.get("/api/published/results", headers=H).json()["yandex"] == "ok"
    monkeypatch.setattr(ar, "FINAL_DAYS", 14)
    assert web.get("/api/published/results", headers=H).json()["yandex"] == "threshold_unset"


def test_view_shows_numbers_gap_and_other_site(web, db, gw, monkeypatch):
    monkeypatch.setenv(ar.QA_FLAG, "on")
    monkeypatch.setattr(ar, "FINAL_DAYS", 4)
    cid, _ = setup_client(web, db, gw)
    start = now().date() - timedelta(days=40)
    pid = published(db, cid, "Наша", start, SITE + "/a")
    other = published(db, cid, "Чужой сайт", start, "https://blog.other.ru/a")
    at = now()
    db.add(ArticleResult(publication_id=pid, source=ar.SOURCE_YANDEX, span="after7", client_id=cid, subject=SUBJECT,
                         status="ok", impressions=90, clicks=9, ctr=0.1, position=4.333, fetched_at=at,
                         attempted_at=at, period_from=start, period_to=start + timedelta(days=6)))
    db.add(ArticleResult(publication_id=pid, source=ar.SOURCE_YANDEX, span="after28", client_id=cid,
                         subject=SUBJECT, status="error", error="gap", fetched_at=at, attempted_at=at))
    db.commit()
    body = web.get("/api/published/results", headers=H).json()
    items = {i["publication_id"]: i for i in body["items"]}
    mine = items[str(pid)]["yandex_windows"]
    assert mine["after7"]["status"] == "ok" and mine["after7"]["impressions"] == 90
    assert mine["after7"]["ctr"] == 10.0 and mine["after7"]["position"] == 4.33
    assert mine["after28"]["status"] == "gap" and mine["after28"]["impressions"] is None
    assert items[str(other)]["yandex_windows"]["after7"]["reason"] == "other_site"
    assert items[str(pid)]["windows"]["after7"]["source"] == "Google Search Console"  # Google отдельно


def test_view_too_early_and_pending_ready_date(web, db, gw, monkeypatch):
    monkeypatch.setenv(ar.QA_FLAG, "on")
    monkeypatch.setattr(ar, "FINAL_DAYS", 4)
    cid, _ = setup_client(web, db, gw)
    fresh = published(db, cid, "Свежая", now().date() - timedelta(days=3), SITE + "/fresh")
    old_day = now().date() - timedelta(days=20)
    old = published(db, cid, "Старая", old_day, SITE + "/old")
    items = {i["publication_id"]: i for i in web.get("/api/published/results", headers=H).json()["items"]}
    assert items[str(fresh)]["yandex_windows"]["after7"]["status"] == "too_early"
    pending = items[str(old)]["yandex_windows"]["after28"]
    assert pending["status"] == "pending"
    assert pending["ready_on"] == (old_day + timedelta(days=27 + 4)).isoformat()
