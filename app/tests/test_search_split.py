"""Переходы по названию компании отдельно от остальных запросов (Issue #2055, search_split): счет, сбор у Яндекса и
Google, «мало данных» не ноль, стирание, показ. Внешние сервисы подменены."""
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text
from test_google_metrics import FakeApi, genv, ggw, world  # noqa: F401
from test_google_metrics import collect as google_collect
from test_support_mode import go as support_go
from test_support_mode import setup_two
from test_webmaster_collect import HOST, collect, setup_client
from test_webmaster_queries import QWm, on  # noqa: F401

from echo_api import connections as conns
from echo_api import google_api as ga
from echo_api import google_oauth as go
from echo_api import numbers_summary
from echo_api import search_split as split
from echo_api import webmaster_queries as wq
from echo_api import yandex_oauth as y
from echo_api.brand_queries import Brand
from echo_api.models import AppUser, Client, Membership, SearchSplit, Site, now
from echo_api.yandex_api import ApiError

H = {"Origin": ORIGIN}
PROPERTY = "sc-domain:example.ru"
TODAY = date(2027, 2, 3)
JAN = date(2027, 1, 1)
GOOD = {"BRANDED": {"impressions": 50, "clicks": 12}, "NON_BRANDED": {"impressions": 900, "clicks": 40}}
ROWS = [{"query": "вастэко", "shows": 30, "clicks": 12, "position": 1.0},
        {"query": "вастеко отзывы", "shows": 5, "clicks": 1, "position": 1.0},
        {"query": "вывоз мусора", "shows": 300, "clicks": 9, "position": 6.0}]


def rows_of(db, cid, system):
    db.expire_all()
    return {r.span: r for r in db.scalars(select(SearchSplit).where(
        SearchSplit.client_id == cid, SearchSplit.system == system))}


def numbers(row):
    return row.brand_shows, row.brand_clicks, row.other_shows, row.other_clicks


def named(db, cid, title="Вастэко"):
    db.get(Client, cid).name = title
    db.commit()


# ---- счет -------------------------------------------------------------------------------------------------------

def test_count_adds_up_groups_and_keeps_unknown_clicks_unknown():
    rule = Brand("Вастэко")
    assert split.count(ROWS, rule) == {"brand_shows": 35, "brand_clicks": 13, "other_shows": 300, "other_clicks": 9}
    rows = [*ROWS, {"query": "вывоз снега", "shows": 7, "clicks": None}]
    assert split.count(rows, rule) == {"brand_shows": 35, "brand_clicks": 13, "other_shows": 307, "other_clicks": None}


# ---- Яндекс: сбор ------------------------------------------------------------------------------------------------

def test_yandex_collects_window_and_finished_months_without_query_text(web, db, gw, on):  # noqa: F811
    cid, _ = setup_client(web, db, gw)
    named(db, cid)
    due = [span for span, _ in split.months_due(db, cid, "yandex", now().date())]
    assert due  # ноябрь 2026 уже закончился
    counts = collect(gw, QWm(ROWS))
    got = rows_of(db, cid, "yandex")
    assert set(got) == {split.LAST, *due} and counts["split_ok"] == 1 + len(due)
    assert all((r.status, numbers(r)) == ("ok", (35, 13, 300, 9)) for r in got.values())
    stored = db.scalar(text("SELECT string_agg(s::text, ' ') FROM search_split s"))
    assert "вастэко" not in stored and "мусор" not in stored
    window = rows_of(db, cid, "yandex")[split.LAST]
    assert (window.period_to - window.period_from).days == 27
    second = QWm(ROWS)
    collect(gw, second, clock=None)
    months = [c for c in second.calls if c[0] == "popular" and c[3] and c[3].day == 1
              and (c[4] + timedelta(days=1)).day == 1]
    assert months == []  # собранный месяц второй раз не спрашиваем


def test_yandex_without_queries_or_distinct_name_is_no_data(web, db, gw, on):  # noqa: F811
    cid, _ = setup_client(web, db, gw)
    named(db, cid, "Стоматология")
    db.execute(text("UPDATE site SET url = 'https://okna.ru', webmaster_host_id = 'https:okna.ru:443'"))
    db.commit()
    assert collect(gw, QWm([]))["split_empty"] >= 2
    assert {r.reason for r in rows_of(db, cid, "yandex").values()} == {"empty"}
    assert collect(gw, QWm(ROWS), force=True)["split_no_name"] >= 1
    got = rows_of(db, cid, "yandex")
    assert (got[split.LAST].status, got[split.LAST].reason) == ("no_data", "no_name")
    assert split.put_yandex(db, cid, split.LAST, HOST, (None, None), None, "empty") == "no_period"
    assert all(numbers(r) == (None,) * 4 for r in got.values())


@pytest.mark.parametrize("code, stops", [("unavailable", False), ("rate_limited", True)])
def test_yandex_month_failure_keeps_window_and_is_retried(web, db, gw, on, code, stops):  # noqa: F811
    cid, _ = setup_client(web, db, gw)
    named(db, cid)

    class MonthFails(QWm):
        def webmaster_popular_queries(self, token, host_id, date_from=None, date_to=None):
            if date_from and date_from.day == 1 and (date_to + timedelta(days=1)).day == 1:
                raise ApiError(code)
            return super().webmaster_popular_queries(token, host_id, date_from, date_to)

    counts = collect(gw, MonthFails(ROWS))
    assert counts["queries_ok"] == 1 and counts["split_api_error"] == 1
    assert set(rows_of(db, cid, "yandex")) == {split.LAST}
    assert split.months_due(db, cid, "yandex", now().date())


def test_yandex_week_answer_keeps_its_own_dates(web, db, gw, on):  # noqa: F811
    cid, _ = setup_client(web, db, gw)
    named(db, cid)
    api = QWm([])
    api.week = ROWS  # за 28 дней пусто, запросы есть только за последнюю неделю
    collect(gw, api)
    row = rows_of(db, cid, "yandex")[split.LAST]
    assert (row.period_from, row.period_to, numbers(row)) == (date(2026, 12, 14), date(2026, 12, 20), (35, 13, 300, 9))


@pytest.mark.parametrize("answer, counter", [
    ({"date_from": "2026-12-14", "date_to": "2026-12-20"}, "split_other_days"),  # ответ за другие дни
    (None, "split_failed"),  # ошибка в нашем коде: остальные шаги клиента идут
])
def test_yandex_strange_month_answer_is_not_the_month(web, db, gw, on, answer, counter):  # noqa: F811
    cid, _ = setup_client(web, db, gw)
    named(db, cid)

    class Strange(QWm):
        def webmaster_popular_queries(self, token, host_id, date_from=None, date_to=None):
            out = super().webmaster_popular_queries(token, host_id, date_from, date_to)
            if date_from and date_from.day == 1 and (date_to + timedelta(days=1)).day == 1:
                return answer and {**out, **answer}
            return out

    counts = collect(gw, Strange(ROWS))
    assert counts[counter] >= 1
    got = rows_of(db, cid, "yandex")
    assert numbers(got.pop(split.LAST)) == (35, 13, 300, 9)
    # чужие дни это месяц без чисел, его повторяем не дольше прочих неудач; после ошибки записи нет
    assert {(r.reason, numbers(r)) for r in got.values()} == ({("empty", (None,) * 4)} if answer else set())


@pytest.mark.parametrize("column, value", [
    ("display_name", "Вастэко"), ("yandex_login", "вастэко"),
    ("email", "вастэко@x.ru"), ("yandex_email", "вастэко@x.ru")])
def test_name_given_at_sign_up_is_not_the_company(web, db, gw, column, value):
    sign_in(web)
    cid = db.scalar(select(Client.id))
    user = db.scalar(select(AppUser))
    named(db, cid)
    assert split.brand(db, cid)
    setattr(user, column, value)
    db.commit()
    assert split.measure(db, cid, ROWS) == (None, "no_title")


def test_yandex_disconnect_erases_and_late_answer_is_refused(web, db, gw, on):  # noqa: F811
    cid, _ = setup_client(web, db, gw)
    named(db, cid)
    db.add(SearchSplit(client_id=cid, system="google", span=split.LAST, subject=PROPERTY, status="no_data",
                       reason="few_data", period_from=JAN, period_to=JAN, fetched_at=now()))
    db.commit()

    class Leaves(QWm):  # клиент отключился, пока Яндекс отвечал за месяц
        def webmaster_popular_queries(self, token, host_id, date_from=None, date_to=None):
            out = super().webmaster_popular_queries(token, host_id, date_from, date_to)
            if len([c for c in self.calls if c[0] == "popular"]) == 2:
                assert rows_of(db, cid, "yandex")  # окно уже записано
                conns.revoke(db, cid)
                db.commit()
            return out

    collect(gw, Leaves(ROWS))
    assert rows_of(db, cid, "yandex") == {} and set(rows_of(db, cid, "google")) == {split.LAST}


def test_yandex_erase_is_called_with_the_queries(web, db, gw, on):  # noqa: F811
    cid, _ = setup_client(web, db, gw)
    collect(gw, QWm(ROWS))
    assert rows_of(db, cid, "yandex")
    wq.erase(db, cid)
    db.commit()
    assert rows_of(db, cid, "yandex") == {}


# ---- Google: разбор и сбор ----------------------------------------------------------------------------------------

@pytest.fixture
def google_on(monkeypatch):
    monkeypatch.setattr(split, "GOOGLE", True)


def google_answer(*rows):
    seen = []

    def request(method, url, headers, body=None, **kw):
        seen.append(body)
        return {"rows": list(rows)} if rows else {}
    return ga.GoogleApi(request=request), seen


def group(name, impressions=10, clicks=2):
    return {"keys": [name], "impressions": impressions, "clicks": clicks, "ctr": 0.2, "position": 1.5}


def test_google_request_and_parse():
    api, seen = google_answer(group("BRANDED", 50, 12), group("NON_BRANDED", 900, 40))
    got = api.gsc_brand_split("t", PROPERTY, "2027-01-01", "2027-01-31")
    assert seen == [{"startDate": "2027-01-01", "endDate": "2027-01-31", "dataState": "final",
                     "dimensions": ["brandedClassification"]}]
    assert {k: (v["impressions"], v["clicks"]) for k, v in got.items()} == {
        "BRANDED": (50, 12), "NON_BRANDED": (900, 40)}
    assert google_answer()[0].gsc_brand_split("t", PROPERTY, "2027-01-01", "2027-01-31") is None


@pytest.mark.parametrize("rows", [[group("OTHER")], [group("BRANDED"), group("BRANDED")], [{"impressions": 1}],
                                  [group("BRANDED", -1)], [{**group("BRANDED"), "keys": []}]])
def test_google_unexpected_answer_is_not_guessed(rows):
    with pytest.raises(ga.ApiError) as e:
        google_answer(*rows)[0].gsc_brand_split("t", PROPERTY, "2027-01-01", "2027-01-31")
    assert e.value.code == "unavailable"


def test_google_is_not_asked_until_the_owner_decides(genv, web, db, gw, ggw):  # noqa: F811
    cid = world(web, db, ggw)
    api = FakeApi()
    api.split = GOOD
    assert google_collect(cid, ggw, api)["ok"] == 3
    assert api.seen("split") == [] and rows_of(db, cid, "google") == {}


def test_google_collects_window_and_months(google_on, genv, web, db, gw, ggw):  # noqa: F811
    cid = world(web, db, ggw)
    api = FakeApi()
    api.split = GOOD
    counts = google_collect(cid, ggw, api, TODAY)
    assert [c[3:] for c in api.seen("split")] == [("2027-01-04", "2027-01-31"), ("2027-01-01", "2027-01-31"),
                                                  ("2026-12-01", "2026-12-31")]
    got = rows_of(db, cid, "google")
    assert set(got) == {split.LAST, "2027-01", "2026-12"} and counts["split_ok"] == 3
    assert all(numbers(r) == (50, 12, 900, 40) and r.subject == PROPERTY for r in got.values())
    again = FakeApi()
    again.split = GOOD
    google_collect(cid, ggw, again, TODAY)
    assert len(again.seen("split")) == 1


def test_google_few_data_is_no_data_and_missing_group_is_unknown(google_on, genv, web, db, gw, ggw):  # noqa: F811
    cid = world(web, db, ggw)
    api = FakeApi()
    assert google_collect(cid, ggw, api, TODAY)["split_few_data"] == 3
    row = rows_of(db, cid, "google")[split.LAST]
    assert (row.status, row.reason, numbers(row)) == ("no_data", "few_data", (None,) * 4)
    api.split = {"NON_BRANDED": GOOD["NON_BRANDED"]}
    google_collect(cid, ggw, api, TODAY)  # «мало данных» за месяц повторяем, пока он свежий: январь, но не декабрь
    got = {span: numbers(r) for span, r in rows_of(db, cid, "google").items()}
    assert got == {split.LAST: (None, None, 900, 40), "2027-01": (None, None, 900, 40), "2026-12": (None,) * 4}


def test_google_refusal_of_the_split_is_few_data_and_other_errors_write_nothing(google_on, genv, web, db, gw, ggw):  # noqa: F811
    cid = world(web, db, ggw)
    api = FakeApi()
    api.split_errors = [ga.ApiError("unavailable", status=503)]
    counts = google_collect(cid, ggw, api)
    assert counts["split_error"] == 1 and counts["ok"] == 3 and rows_of(db, cid, "google") == {}
    api.split_errors = [ga.ApiError("bad_request", status=400) for _ in range(3)]
    counts = google_collect(cid, ggw, api)
    assert counts["split_declined"] == len(rows_of(db, cid, "google")) >= 2 and counts["ok"] == 3
    assert {r.reason for r in rows_of(db, cid, "google").values()} == {"few_data"}
    api.split, api.split_errors = GOOD, []
    google_collect(cid, ggw, api)
    api.split_errors = [ga.ApiError("bad_request", status=400) for _ in range(3)]
    google_collect(cid, ggw, api)
    assert numbers(rows_of(db, cid, "google")[split.LAST]) == (50, 12, 900, 40)  # разовый отказ чисел не стирает


def test_google_disconnect_erases_and_late_answer_is_refused(google_on, genv, web, db, gw, ggw):  # noqa: F811
    cid = world(web, db, ggw)

    class Leaves(FakeApi):
        def gsc_brand_split(self, *a):
            super().gsc_brand_split(*a)
            if len(self.seen("split")) == 2:
                assert rows_of(db, cid, "google")
                conns.revoke(db, cid, provider=conns.GOOGLE)
                db.commit()
            return GOOD

    api = Leaves()
    google_collect(cid, ggw, api, TODAY)
    assert len(api.seen("split")) == 2 and rows_of(db, cid, "google") == {}


# ---- какие месяцы собирать --------------------------------------------------------------------------------------

def test_months_due(web, db, gw):
    sign_in(web)
    cid = db.scalar(select(Client.id))

    def due(today):
        return [m for m, _ in split.months_due(db, cid, "google", today)]
    assert due(date(2027, 2, 2)) == ["2026-12"]  # январь закончился меньше трех дней назад
    assert due(date(2027, 2, 3)) == ["2027-01", "2026-12"]
    assert due(date(2026, 12, 20)) == ["2026-11"]  # октябрь 2026 не нужен
    january = (date(2027, 1, 1), date(2027, 1, 31))
    split.put_google(db, cid, "2027-01", PROPERTY, january, None)
    assert due(date(2027, 2, 10)) == ["2027-01", "2026-12"] and due(date(2027, 2, 11)) == ["2026-12"]
    split.put_google(db, cid, "2027-01", PROPERTY, january, GOOD)
    split.put_yandex(db, cid, "2026-12", HOST, january, None, "empty")
    assert due(date(2027, 2, 3)) == ["2026-12"]


# ---- Яндекс: месяц из дней ---------------------------------------------------------------------------------------

NOV = date(2026, 11, 1), date(2026, 11, 30)  # сборщик не принимает дат из будущего
DEC = date(2026, 12, 1), date(2026, 12, 31)


class Daily(QWm):
    """За месяц и неделю Яндекс запросов не дает, мониторинг отвечает по дням: в день 2 перехода по названию компании
    и 3 по услугам."""

    def __init__(self, first, last, partial=False, silent=()):
        super().__init__([])
        self.span, self.qa_partial = (first, last), partial
        days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
        days = [d.isoformat() for d in days if d not in silent]
        self.qa = [{"query": q, "shows": 10 * n * len(days), "clicks": n * len(days), "position": 3.0,
                    "days": {d: (10 * n, n) for d in days}} for q, n in (("вастэко", 2), ("вывоз мусора", 3))]

    def webmaster_query_analytics_queries(self, *args, **kw):
        return {**super().webmaster_query_analytics_queries(*args, **kw),
                "date_from": self.span[0].isoformat(), "date_to": self.span[1].isoformat()}


def read(gw, day, first, last, **kw):
    """Сбор в день day; мониторинг отвечает за first..last."""
    return collect(gw, Daily(first, last, **kw), clock=lambda: datetime(day.year, day.month, day.day, 4, tzinfo=UTC),
                   force=True)


def november(db, cid):
    return rows_of(db, cid, "yandex").get("2026-11")


def test_month_is_built_from_days_and_grows_to_the_whole(web, db, gw, on):  # noqa: F811
    cid, _ = setup_client(web, db, gw)
    named(db, cid)
    read(gw, date(2026, 11, 30), date(2026, 11, 15), date(2026, 11, 28))
    assert november(db, cid) is None  # месяц еще идет
    counts = read(gw, date(2026, 12, 3), date(2026, 11, 18), date(2026, 11, 29), silent=[date(2026, 11, 24)])
    row = november(db, cid)
    assert counts["split_days"] == 1 and row.status == "ok"
    # 24 ноября во втором ответе запросов нет: день уточнен нулем, а дни первого ответа остались
    assert (row.period_from, row.period_to, numbers(row)) == (
        date(2026, 11, 15), date(2026, 11, 29), (280, 28, 420, 42))
    seen = split.month_view(db, cid, NOV[0], "https://example.ru", {"yandex": (500, 100)})["yandex"]
    assert seen["partial"] and seen["total_clicks"] is None and not seen["brand_growth_only"]
    assert (seen["from"], seen["to"]) == ("2026-11-15", "2026-11-29")
    assert "yandex.2026-11=part" in numbers_summary._search_split(db, cid)
    assert numbers_summary._search_split(db, cid).endswith(" yandex.days=15")
    read(gw, date(2026, 12, 4), date(2026, 11, 1), date(2026, 12, 1))
    row = november(db, cid)
    assert split.whole_month(row) and numbers(row) == (600, 60, 900, 90)  # 1 декабря в ноябрь не вошло
    assert split.months_due(db, cid, "yandex", date(2026, 12, 5)) == []
    seen = split.month_view(db, cid, NOV[0], "https://example.ru", {"yandex": (500, 100)})["yandex"]
    assert not seen["partial"] and seen["total_clicks"] == 500


def test_part_of_the_month_is_retried_and_survives_empty_answers(web, db, gw, on):  # noqa: F811
    cid, _ = setup_client(web, db, gw)
    named(db, cid)
    read(gw, date(2026, 12, 3), date(2026, 11, 19), date(2026, 11, 30))
    assert [m for m, _ in split.months_due(db, cid, "yandex", date(2026, 12, 10))] == ["2026-11"]
    assert split.months_due(db, cid, "yandex", date(2026, 12, 11)) == []
    db.execute(text("DELETE FROM search_split WHERE length(span) = 8"))
    db.commit()
    counts = collect(gw, QWm([]), clock=lambda: datetime(2026, 12, 4, 4, tzinfo=UTC), force=True)
    assert counts["split_kept"] == 1 and numbers(november(db, cid)) == (240, 24, 360, 36)


def test_part_of_the_month_is_not_replaced_by_another_site(web, db, gw):
    sign_in(web)
    cid = db.scalar(select(Client.id))
    put(db, cid, "yandex", "2026-12", HOST, date(2026, 12, 20), DEC[1], 1, 2)
    good = dict.fromkeys(split.FIELDS, 1)
    assert not split.keep_part(db, cid, "2026-12", HOST, good) and split.keep_part(db, cid, "2026-12", HOST, None)
    assert split.keep_part(db, cid, "2026-12", "https:other.ru:443", good)
    assert not split.keep_part(db, cid, "2026-11", HOST, None)
    split.put_yandex(db, cid, "2026-12", HOST, DEC, None, "empty")
    assert not split.keep_part(db, cid, "2026-12", HOST, None)  # беречь нечего


def test_incomplete_or_nameless_reading_gives_no_days(web, db, gw):
    sign_in(web)
    cid = db.scalar(select(Client.id))
    named(db, cid)
    today = date(2026, 12, 31)

    def got(**kw):
        return Daily(date(2026, 12, 20), date(2026, 12, 29), **kw).webmaster_query_analytics_queries("T", HOST)
    days, mark = split.daily(db, cid, got(), today)
    assert len(days) == 10 and mark == Brand("Вастэко").mark()
    assert days[date(2026, 12, 20)] == {"brand_shows": 20, "brand_clicks": 2, "other_shows": 30, "other_clicks": 3}
    assert split.daily(db, cid, got(partial=True), today) == ({}, None)  # прочитан не весь список
    assert split.daily(db, cid, {"rows": [], "date_from": None, "date_to": None}, today) == ({}, None)
    old = {**got(), "date_from": "1999-01-01", "date_to": "2999-01-01"}
    assert (min(split.daily(db, cid, old, today)[0]), max(split.daily(db, cid, old, today)[0])) == (
        today - timedelta(days=split.DAYS_KEPT), today)
    named(db, cid, "Стоматология")
    db.execute(text("UPDATE site SET url = 'https://okna.ru', webmaster_host_id = 'https:okna.ru:443'"))
    db.commit()
    assert split.daily(db, cid, got(), today) == ({}, None)


@pytest.mark.parametrize("gap, start", [
    (None, 10),
    ("DELETE FROM search_split WHERE span = '20261215'", 16),  # дня нет: считаем только дни подряд
    ("UPDATE search_split SET rule = 'x' WHERE span <= '20261215'", 16),  # раньше название искали по-другому
    ("UPDATE search_split SET subject = 'x' WHERE span <= '20261215'", 16),  # раньше был другой сайт
    ("DELETE FROM search_split WHERE span = '20261225'", None),  # подряд осталось шесть дней
])
def test_only_days_in_a_row_with_one_rule_make_the_month(web, db, gw, gap, start):
    sign_in(web)
    cid = db.scalar(select(Client.id))
    days = {date(2026, 12, n): dict.fromkeys(split.FIELDS, 1) for n in range(10, 32)}
    split.put_days(db, cid, HOST, days, "m", DEC[1])
    if gap:
        db.execute(text(gap))
    got = split.month_of_days(db, cid, HOST, *DEC)
    if start is None:
        assert got is None
    else:
        assert got == ((date(2026, 12, start), DEC[1]), {**dict.fromkeys(split.FIELDS, 32 - start), "rule": "m"})
    assert split.month_of_days(db, cid, HOST, date(2026, 11, 1), date(2026, 11, 30)) is None


def test_old_days_are_dropped_and_months_stay(web, db, gw):
    sign_in(web)
    cid = db.scalar(select(Client.id))
    one = dict.fromkeys(split.FIELDS, 1)
    put(db, cid, "yandex", "2026-10", HOST, date(2026, 10, 1), date(2026, 10, 31), 1, 2)
    split.put_days(db, cid, HOST, {date(2026, 10, 30): one, date(2026, 10, 31): one}, "m", date(2026, 12, 31))
    assert set(rows_of(db, cid, "yandex")) == {"2026-10", "20261030", "20261031"}
    split.put_days(db, cid, HOST, {DEC[1]: one}, "m", date(2027, 1, 1))
    assert set(rows_of(db, cid, "yandex")) == {"2026-10", "20261031", "20261231"}


def test_days_are_not_written_after_disconnect(web, db, gw, on):  # noqa: F811
    cid, _ = setup_client(web, db, gw)
    named(db, cid)

    class Gone(Daily):
        def webmaster_query_analytics_queries(self, *args, **kw):
            out = super().webmaster_query_analytics_queries(*args, **kw)
            db.execute(text("UPDATE connection SET refreshed_at = now() + interval '1 day'"))
            db.commit()
            return out
    counts = collect(gw, Gone(date(2026, 12, 16), date(2026, 12, 29)),
                     clock=lambda: datetime(2026, 12, 30, 4, tzinfo=UTC), force=True)
    assert rows_of(db, cid, "yandex") == {} and counts["split_days"] == 0


@pytest.mark.parametrize("change, counter", [
    ("UPDATE connection SET refreshed_at = now() + interval '1 day'", "split_reissued"),
    ("UPDATE connection SET status = 'revoked'", "split_revoked"),
])
def test_days_are_refused_when_access_changes_after_the_snapshot(web, db, gw, on, monkeypatch, change, counter):  # noqa: F811
    cid, _ = setup_client(web, db, gw)
    named(db, cid)
    daily = split.daily

    def late(*args):
        db.execute(text(change))
        db.commit()
        return daily(*args)
    monkeypatch.setattr(split, "daily", late)
    counts = read(gw, date(2026, 11, 30), date(2026, 11, 15), date(2026, 11, 28))
    assert counts[counter] >= 1 and counts["split_days"] == 0
    assert set(rows_of(db, cid, "yandex")) == {split.LAST}  # окно записано раньше, дней нет


def test_collection_drops_days_out_of_term_by_its_own_clock(web, db, gw, on):  # noqa: F811
    """Популярные запросы есть, мониторинг не читается, новых дней нет: срок прежних все равно кончается."""
    cid, _ = setup_client(web, db, gw)
    named(db, cid)
    neighbour = Client(name="Ромлекс", slug="neighbour")
    db.add(neighbour)
    db.flush()
    today, one = date(2026, 12, 20), dict.fromkeys(split.FIELDS, 1)
    edge = today - timedelta(days=split.DAYS_KEPT)
    for owner in (cid, neighbour.id):
        split.put_days(db, owner, HOST, {edge: one, edge - timedelta(days=1): one}, "m", edge)
    db.commit()
    collect(gw, QWm(ROWS), clock=lambda: datetime(2026, 12, 20, 4, tzinfo=UTC), force=True)
    assert set(rows_of(db, cid, "yandex")) == {split.LAST, "2026-11", split.day_span(edge)}
    assert len(rows_of(db, neighbour.id, "yandex")) == 2  # сосед сегодня не собирался


@pytest.mark.parametrize("first, only", [(1, True), (10, False)])
def test_growth_is_not_judged_after_a_part_of_the_month(web, db, gw, first, only):
    sign_in(web)
    cid = db.scalar(select(Client.id))
    put(db, cid, "yandex", "2026-12", HOST, date(2026, 12, first), DEC[1], 50, 1)
    put(db, cid, "yandex", "2027-01", HOST, JAN, date(2027, 1, 31), 350, 1)
    got = split.month_view(db, cid, JAN, "https://example.ru", {"yandex": (450, 150)})["yandex"]
    assert got["brand_growth_only"] is only and not got["partial"]


def test_old_months_are_dropped_and_other_rows_stay(web, db, gw):
    sign_in(web)
    cid = db.scalar(select(Client.id))
    for system, span in (("google", "2020-01"), ("google", split.LAST), ("yandex", "2020-01")):
        put(db, cid, system, span, "x", JAN, JAN, 1, 2)
    split.put_google(db, cid, split.LAST, PROPERTY, (JAN, JAN), GOOD)
    assert set(rows_of(db, cid, "google")) == {split.LAST, "2020-01"}  # чистит только запись месяца
    split.put_google(db, cid, "2027-01", PROPERTY, (JAN, JAN), GOOD)
    assert set(rows_of(db, cid, "google")) == {split.LAST, "2027-01"}
    assert set(rows_of(db, cid, "yandex")) == {"2020-01"}


def test_projects_do_not_touch_each_other(web, db, gw, monkeypatch):
    _, petr, cid = setup_two(web, gw, monkeypatch)
    other = db.scalar(select(Client.id).where(Client.id != uuid.UUID(cid)))
    db.get(Client, uuid.UUID(cid)).name, db.get(Client, other).name = "Вастэко", "Ромлекс"
    for user in db.scalars(select(AppUser)):  # соседа зовут, как чужую компанию: названием она быть не перестает
        mine = db.get(Membership, (user.id, uuid.UUID(cid)))
        user.display_name = "Ромлекс" if mine else "Вастэко"
    for one in (cid, other):
        db.add(Site(client_id=one, url="https://%s.ru" % ("zubrex" if one == cid else "tavrolit"), engine="wordpress",
                    webmaster_host_id=HOST if one == cid else "https:tavrolit.ru:443", gsc_site_url=PROPERTY))
        for system, what in (("google", PROPERTY), ("yandex", HOST)):
            put(db, one, system, split.LAST, HOST if system == "yandex" else what, JAN, JAN, 1 if one == cid else 5, 2)
            for span, days in (("2020-01", 31), ("2019-12", 31), ("2019-11", 30)):
                first = date.fromisoformat(span + "-01")
                put(db, one, system, span, what, first, first.replace(day=days), 1, 2)
    assert [split.brand(db, cid).named(q) for q in ("вастэко", "зубрекс", "ромлекс", "тавролит")] == [1, 1, 0, 0]
    assert [split.brand(db, other).named(q) for q in ("вастэко", "зубрекс", "ромлекс", "тавролит")] == [0, 0, 1, 1]
    assert petr.get("/api/site/health/search-split").json()["yandex"]["brand_clicks"] == 1
    lines = numbers_summary.render(numbers_summary.collect(db), now())
    assert lines.count("  search split: yandex.last28=ok yandex.2020-01=ok yandex.2019-12=ok "
                       "google.last28=ok google.2020-01=ok google.2019-12=ok") == 2
    split.put_google(db, cid, "2027-01", PROPERTY, (JAN, JAN), GOOD)
    assert [m for m, _ in split.months_due(db, other, "google", TODAY)] == ["2027-01", "2026-12"]
    months = {split.LAST, "2020-01", "2019-12", "2019-11"}
    assert set(rows_of(db, other, "google")) == months
    conns.erase_google_data(db, cid)
    db.commit()
    assert rows_of(db, cid, "google") == {} and rows_of(db, cid, "yandex")
    wq.erase(db, cid)
    db.commit()
    assert rows_of(db, cid, "yandex") == {}
    assert set(rows_of(db, other, "google")) == set(rows_of(db, other, "yandex")) == months


# ---- показ -------------------------------------------------------------------------------------------------------

def put(db, cid, system, span, subject, first, last, brand, other):
    db.merge(SearchSplit(client_id=cid, system=system, span=span, subject=subject, status="ok", reason=None,
                         brand_shows=brand, brand_clicks=brand, other_shows=other, other_clicks=other,
                         period_from=first, period_to=last, fetched_at=now()))
    db.commit()


def test_route_shows_each_system_with_the_rest_of_the_window(google_on, genv, web, db, gw, ggw):  # noqa: F811
    cid = world(web, db, ggw)
    assert web.get("/api/site/health/search-split").json() == {"yandex": None, "google": None}
    api = FakeApi()
    api.split = GOOD
    google_collect(cid, ggw, api)
    body = web.get("/api/site/health/search-split").json()
    got = body["google"]
    assert body["yandex"] is None
    assert (got["status"], got["brand_clicks"], got["other_clicks"], got["total_clicks"]) == ("ok", 12, 40, 60)
    db.execute(text("UPDATE site_metric SET period_to = period_to - interval '1 day' WHERE source = 'google_search'"))
    db.commit()
    assert split.view(db, cid)["google"]["total_clicks"] is None  # другое окно не вычитаем
    db.execute(text("UPDATE search_split SET fetched_at = now() - interval '8 days' WHERE span = 'last28'"))
    db.commit()
    assert split.view(db, cid)["google"] is None  # устарело


def test_old_site_numbers_are_not_shown(google_on, genv, web, db, gw, ggw):  # noqa: F811
    cid = world(web, db, ggw)
    google_collect(cid, ggw, FakeApi())
    assert split.view(db, cid)["google"]
    db.execute(text("UPDATE connection SET status = 'needs_action', reason = 'refresh_rejected'"))
    db.commit()
    assert split.view(db, cid)["google"] is None  # подключение не работает: окно больше не обновится
    db.execute(text("UPDATE connection SET status = 'active', reason = NULL"))
    db.execute(text("UPDATE site SET gsc_site_url = 'sc-domain:other.ru'"))
    db.commit()
    assert split.view(db, cid)["google"] is None


def test_support_does_not_see_google(web, db, gw, monkeypatch):
    admin, petr, cid = setup_two(web, gw, monkeypatch)
    db.add(Site(client_id=cid, url="https://example.ru", engine="wordpress", webmaster_host_id=HOST,
                gsc_site_url=PROPERTY))
    db.commit()
    conns.save_tokens(db, cid, None, "", y.Tokens("G", "R", 9999999999, " ".join(go.SCOPES)), provider=conns.GOOGLE)
    db.commit()
    subject = split.sh.norm_subject
    for system, what in (("yandex", HOST), ("google", PROPERTY)):
        put(db, cid, system, split.LAST, subject(what), date(2027, 1, 1), date(2027, 1, 28), 1, 2)
    own = petr.get("/api/site/health/search-split").json()
    assert own["yandex"] and own["google"]
    assert admin.post("/api/support/start", json=support_go(str(cid)), headers=H).status_code == 200
    seen = admin.get("/api/site/health/search-split").json()
    assert seen["yandex"] == own["yandex"] and seen["google"] is None


def months(db, cid, was, became, totals, site="https://example.ru"):
    """was и became: переходы по названию компании; totals: все переходы (месяц, прошлый)."""
    put(db, cid, "google", "2026-12", PROPERTY, date(2026, 12, 1), date(2026, 12, 31), was, 1)
    put(db, cid, "google", "2027-01", PROPERTY, date(2027, 1, 1), date(2027, 1, 31), became, 1)
    return split.month_view(db, cid, JAN, site, {"google": totals})["google"]


@pytest.mark.parametrize("was, became, totals, only", [
    (50, 150, (250, 150), True),     # прибавили только те, кто искал компанию
    (50, 150, (240, 150), True),
    (50, 90, (218, 150), False),     # остальных стало на 28 больше: рост не только по названию
    (50, 150, (251, 150), False),
    (50, 55, (155, 150), False),     # заметного роста нет
    (150, 50, (150, 250), False),    # падение
    (1, 30, (32, 3), False),         # чисел слишком мало для вывода
    (None, 150, (250, 150), False),  # чего-то не знаем: вывода нет
    (50, None, (250, 150), False),
    (50, 150, (None, 150), False),
    (50, 150, (250, None), False),
])
def test_growth_by_company_name_only(web, db, gw, was, became, totals, only):
    sign_in(web)
    got = months(db, db.scalar(select(Client.id)), was, became, totals)
    assert got["brand_growth_only"] is only and got["total_clicks"] == totals[0]


def test_growth_is_not_judged_across_sites_and_month_length_counts(web, db, gw):
    sign_in(web)
    cid = db.scalar(select(Client.id))
    months(db, cid, 50, 150, (250, 150))
    put(db, cid, "google", "2026-12", "sc-domain:other.ru", date(2026, 12, 1), date(2026, 12, 31), 50, 1)
    got = split.month_view(db, cid, JAN, "https://example.ru", {"google": (250, 150)})["google"]
    assert not got["brand_growth_only"]
    put(db, cid, "google", "2027-02", PROPERTY, date(2027, 2, 1), date(2027, 2, 28), 250, 1)
    # в январе остальных 100 за 31 день, в феврале 95 за 28: в пересчете на день их больше
    assert not split.month_view(db, cid, date(2027, 2, 1), "https://example.ru", {"google": (345, 250)})["google"][
        "brand_growth_only"]


@pytest.mark.parametrize("was, only", [("Вастэко", False), ("Зубрекс", False), ("ООО «Вастэко»", False)])
def test_growth_is_not_judged_when_the_name_changed(web, db, gw, was, only):
    """Декабрь посчитан под прежним названием, январь под новым: услуги выросли с 50 до 90, а не только название."""
    sign_in(web)
    cid = db.scalar(select(Client.id))
    for title, span, first, last, brand, other in (
            (was, "2026-12", date(2026, 12, 1), date(2026, 12, 31), 50, 50),
            ("Вастэко", "2027-01", JAN, date(2027, 1, 31), 60, 90)):
        named(db, cid, title)
        rows = [{"query": "вастэко", "shows": 900, "clicks": brand},
                {"query": "вывоз мусора", "shows": 900, "clicks": other}]
        split.put_yandex(db, cid, span, HOST, (first, last), *split.measure(db, cid, rows))
        db.commit()
    got = split.month_view(db, cid, JAN, "https://example.ru", {"yandex": (150, 100)})["yandex"]
    assert got["brand_growth_only"] is only


def test_mark_follows_the_name_not_the_spelling():
    assert Brand("Вастэко").mark() == Brand("ООО «Вастэко»").mark() != Brand("Зубрекс").mark()
    assert Brand("Вастэко Зубрекс").mark() != Brand("Вастэко Ромлекс").mark()


@pytest.mark.parametrize("site, shown", [
    ("https://example.ru", True), ("https://www.example.ru/", True), ("https://other.ru", False), (None, False),
])
def test_report_month_shows_only_its_own_site(web, db, gw, site, shown):
    sign_in(web)
    assert bool(months(db, db.scalar(select(Client.id)), 1, 2, (3, 3), site)) is shown
