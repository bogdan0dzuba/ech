"""Месячный отчет клиенту (Issue #1315, docs/MONTHLY-REPORT.md). Внешние сервисы не вызываются: числа кладутся в базу
так же, как их кладут сборщики."""
import json
import uuid
from collections import Counter
from datetime import UTC, date, datetime, timedelta

import pytest
from helpers import ORIGIN, sign_in
from sqlalchemy import func, select, text
from test_ai_results import approve, measured
from test_article_results import published
from test_metrika_collect import make_client
from test_service_package import make_pkg, publish
from test_support_mode import go as support_go
from test_support_mode import setup_two
from test_weekly_report import COUNTER, HOST, SEARCH, goals, put_traffic, seed
from test_weekly_report_api import connect_google

from echo_api import ai_probe_limits as lim
from echo_api import ai_results, article_results, numbers_summary, token_health
from echo_api import article_contribution as ac
from echo_api import connections as conns
from echo_api import monthly_report as mr
from echo_api import weekly_report as wr
from echo_api.database import session_factory
from echo_api.models import (
    ArticleDay,
    ArticleDayPage,
    Client,
    MonthlyReportPart,
    PlatformSetting,
    SearchSplit,
    Site,
    SiteTrafficDay,
    StrategyTopicSet,
)
from echo_api.notify import sender

H = {"Origin": ORIGIN}
GSC = "sc-domain:site1.example.ru"
JAN = date(2027, 1, 1)
FEB = date(2027, 2, 1)
READY = date(2027, 2, 3)  # 31 января + 3 дня
FIRST_SEEN = datetime(2027, 1, 11, 9, 0, tzinfo=UTC)  # подключение в середине января
D0 = date(2026, 12, 1)  # история с догрузкой: декабрь и январь
D1 = date(2027, 1, 31)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(wr, "_moment", lambda: datetime(2027, 2, 3, 7, 0, tzinfo=UTC))


@pytest.fixture
def cid(db):
    return make_client(db, counter=COUNTER, webmaster_host_id=HOST, wm_state="VERIFIED")


@pytest.fixture
def full(db, cid):
    seed(db, cid, "search", D0, D1, lambda i: SEARCH, fetched=FIRST_SEEN)
    seed(db, cid, "goals", D0, D1, lambda i: goals(50 if i < 31 else 100), fetched=FIRST_SEEN)
    put_traffic(db, cid, D0, D1, {"search_yandex": 6, "search_google": 4})
    return cid


def parts(db, cid, month=JAN):
    db.expire_all()
    return {r.part: r for r in db.scalars(select(MonthlyReportPart).where(
        MonthlyReportPart.client_id == cid, MonthlyReportPart.month_start == month))}


def run(today=READY, **kw):
    return mr.run(session_factory(), today=today, **{"notify": lambda t: pytest.fail(t)} | kw)


def source(rows, part, key):
    return next(s for s in rows[part].body["sources"] if s["key"] == key)


def months(db, cid):
    return sorted(db.scalars(select(MonthlyReportPart.month_start).where(
        MonthlyReportPart.client_id == cid, MonthlyReportPart.part == "header")))


# ---- месяцы и сроки ----------------------------------------------------------------------------------------------

def test_client_connected_mid_month_gets_that_month_and_not_earlier(db, full):
    assert run(today=date(2027, 2, 2)) == Counter(wait=1)  # раньше третьего дня чисел конца месяца нет
    assert months(db, full) == []
    assert run() == Counter(built=1)
    assert months(db, full) == [JAN]  # декабрь догружен, но до начала работы: отчета за него нет
    head = parts(db, full)["header"].body
    assert head["month"] == {"from": "2027-01-01", "to": "2027-01-31"}
    assert head["previous_month"] == {"from": "2026-12-01", "to": "2026-12-31"}
    assert run() == Counter()  # повтор ничего не собирает


def test_numbers_are_whole_month_sums(db, full):
    run()
    rows = parts(db, full)
    search = source(rows, "summary_yandex", "search")
    assert search["current"]["values"] == {"impressions": 3100, "clicks": 310, "avg_position": 5.0}
    visits = source(rows, "summary_yandex", "goals")["changes"]["visits_no_robots"]
    assert (visits["now"], visits["before"], visits["pct"]) == (3100, 1550, 100.0)
    lines = {i["key"]: i for i in rows["traffic"].body["lines"]}
    assert lines["search_yandex"]["visits"] == 186 and lines["search_yandex"]["change"]["visits"]["pct"] == 0.0
    assert rows["traffic"].body["total"]["visits"] == 310
    assert [n["code"] for n in rows["notes"].body["notes"]][:2] == ["whole_site", "recalculated"]
    assert "недел" not in json.dumps([r.body for r in rows.values()], ensure_ascii=False)
    assert "_week" not in json.dumps([r.body for r in rows.values()])


def test_visit_sources_speak_about_month_not_week(db, cid):
    for key, make in (("search", lambda i: SEARCH), ("goals", lambda i: goals(50))):
        seed(db, cid, key, JAN, date(2027, 2, 28), make, fetched=FIRST_SEEN)
    put_traffic(db, cid, JAN, date(2027, 2, 28), {"direct": 4})
    for day in range(59):
        db.add(SiteTrafficDay(client_id=cid, subject=str(COUNTER), day=JAN + timedelta(days=day), bucket="ai",
                              system="chatgpt", visits=2, leads=None, leads_set=None, fetched_at=FIRST_SEEN))
    db.commit()
    f = session_factory()
    assert mr.build_month(f, cid, JAN, READY) == mr.build_month(f, cid, FEB, date(2027, 3, 3)) == "built"
    assert parts(db, cid)["traffic"].body["previous_reason"] == "no_previous_month"
    ai = parts(db, cid, FEB)["traffic"].body["ai"]
    # 56 визитов за 28 дней против 62 за 31: по среднему за день без изменений
    assert [(i["key"], i["visits"], i["change"]["visits"]["pct"]) for i in ai] == [("chatgpt", 56, 0.0)]


def test_percent_uses_daily_average_when_month_lengths_differ(db, cid):
    end = date(2027, 2, 28)
    seed(db, cid, "search", JAN, end, lambda i: SEARCH, fetched=FIRST_SEEN)  # каждый день поровну
    seed(db, cid, "goals", JAN, end, lambda i: goals(50), fetched=FIRST_SEEN)
    put_traffic(db, cid, JAN, end)
    assert mr.build_month(session_factory(), cid, FEB, date(2027, 3, 3)) == "built"
    rows = parts(db, cid, FEB)
    clicks = source(rows, "summary_yandex", "search")["changes"]["clicks"]
    assert (clicks["now"], clicks["before"], clicks["delta"], clicks["pct"]) == (280, 310, -30, 0.0)
    assert rows["traffic"].body["total"]["change"]["visits"]["pct"] == 0.0
    assert "month_length" in [n["code"] for n in rows["notes"].body["notes"]]


def test_missing_day_is_no_data_with_reason_not_partial_sum(db, cid):
    seed(db, cid, "search", D0, D1, lambda i: SEARCH, fetched=FIRST_SEEN, skip={date(2027, 1, 15)})
    seed(db, cid, "goals", D0, D1, lambda i: goals(50), fetched=FIRST_SEEN)
    put_traffic(db, cid, date(2027, 1, 2), D1)
    assert run() == Counter(wait=1)  # сборщик дочитывает любой пропущенный день
    assert run(today=date(2027, 2, 10)) == Counter(built=1)
    rows = parts(db, cid)
    search = source(rows, "summary_yandex", "search")
    assert search["status"] == "no_data" and search["reason"] == "days_missing"
    assert search["current"]["values"]["clicks"] is None and search["current"]["days_missing"] == 1
    assert search["changes"]["clicks"]["reason"] == "no_data_month"
    assert rows["summary_yandex"].status == "partial"
    assert rows["traffic"].status == "no_data" and rows["traffic"].body["reason"] == "incomplete_month"
    assert rows["traffic"].body["total"] is None


def test_waits_for_late_source_and_builds_on_last_day(db, cid):
    seed(db, cid, "search", D0, date(2027, 1, 30), lambda i: SEARCH, fetched=FIRST_SEEN)  # воскресенья 31-го нет
    seed(db, cid, "goals", D0, D1, lambda i: goals(50), fetched=FIRST_SEEN)
    for day in (3, 5, 9):
        assert run(today=date(2027, 2, day)) == Counter(wait=1)
    assert mr.list_months(db, cid, date(2027, 2, 10))["next"] == {
        "month": "2027-01", "state": "collecting", "from": "2027-02-03", "to": "2027-02-10"}
    assert run(today=date(2027, 2, 10)) == Counter(built=1)
    assert parts(db, cid)["header"].late is False
    assert source(parts(db, cid), "summary_yandex", "search")["reason"] == "days_missing"


def test_last_day_that_came_after_the_outage_gets_into_the_report(db, cid):
    seed(db, cid, "search", D0, date(2027, 1, 30), lambda i: SEARCH, fetched=FIRST_SEEN)
    seed(db, cid, "goals", D0, D1, lambda i: goals(50), fetched=FIRST_SEEN)
    assert run(today=date(2027, 2, 5)) == Counter(wait=1)
    seed(db, cid, "search", D1, D1, lambda i: SEARCH, fetched=FIRST_SEEN)
    assert run(today=date(2027, 2, 6)) == Counter(built=1)
    assert source(parts(db, cid), "summary_yandex", "search")["current"]["values"]["clicks"] == 310
    assert parts(db, cid)["header"].late is False


def test_waits_for_empty_day_only_while_the_collector_rereads_it(db, cid):
    def empty(day):
        db.execute(text("DELETE FROM monthly_report_part"))
        db.execute(text("DELETE FROM site_metric_history"))
        db.commit()
        n = (day - D0).days
        seed(db, cid, "search", D0, D1, lambda i: None if i == n else SEARCH, fetched=FIRST_SEEN)
        seed(db, cid, "goals", D0, D1, lambda i: goals(50), fetched=FIRST_SEEN)

    empty(D1)  # Вебмастер ответил, но последний день еще не отдал
    assert run() == Counter(wait=1) and run(today=date(2027, 2, 9)) == Counter(wait=1)
    db.execute(text("UPDATE site_metric_history SET data = (SELECT data FROM site_metric_history "
                    "WHERE source = 'search' AND day = '2027-01-30') WHERE source = 'search' AND day = '2027-01-31'"))
    db.commit()
    assert run(today=date(2027, 2, 6)) == Counter(built=1)
    assert source(parts(db, cid), "summary_yandex", "search")["current"]["values"]["clicks"] == 310
    empty(date(2027, 1, 10))  # между днями с числами: следующий сбор запишет ноль (решение 805)
    assert run(today=date(2027, 2, 9)) == Counter(wait=1)


def test_empty_days_that_the_collector_does_not_reread_do_not_hold_the_report(db, cid):
    # до первого показа в Яндексе дни пусты, и пустыми останутся
    seed(db, cid, "search", D0, D1, lambda i: SEARCH if i > 40 else None, fetched=FIRST_SEEN)
    seed(db, cid, "goals", D0, D1, lambda i: goals(50), fetched=FIRST_SEEN)
    assert run() == Counter(built=1)


def test_quiet_tail_is_closed_by_a_number_of_the_next_month(db, cid):
    # показы 19 января и 3 февраля: последние семь дней окна сбор уже записал нулями, дни до них запишет завтра
    quiet, seen = date(2027, 1, 20), date(2027, 2, 3)

    def day(i):
        d = D0 + timedelta(days=i)
        return None if quiet <= d < date(2027, 1, 28) else SEARCH

    seed(db, cid, "search", D0, seen, day, fetched=FIRST_SEEN)
    seed(db, cid, "goals", D0, seen, lambda i: goals(50), fetched=FIRST_SEEN)
    assert run(today=date(2027, 2, 6)) == Counter(wait=1)
    db.execute(text("UPDATE site_metric_history SET data = (SELECT data FROM site_metric_history "
                    "WHERE source = 'search' AND day = '2027-01-30') WHERE source = 'search'"))
    db.commit()
    assert run(today=date(2027, 2, 7)) == Counter(built=1)
    assert source(parts(db, cid), "summary_yandex", "search")["current"]["values"]["clicks"] == 310


def test_empty_days_outside_the_month_do_not_hold_the_report(db, cid):
    # пустые дни до января и после него перечитываются, но на сумму января не влияют
    quiet = {date(2026, 12, 20), date(2027, 2, 2)}
    seed(db, cid, "search", D0, date(2027, 2, 3),
         lambda i: None if D0 + timedelta(days=i) in quiet else SEARCH, fetched=FIRST_SEEN)
    seed(db, cid, "goals", D0, D1, lambda i: goals(50), fetched=FIRST_SEEN)
    assert run(today=date(2027, 2, 6)) == Counter(built=1)


def test_empty_first_day_after_a_number_of_the_previous_month_is_a_gap(db, cid):
    quiet = {JAN, date(2027, 1, 2)}
    seed(db, cid, "search", D0, D1, lambda i: None if D0 + timedelta(days=i) in quiet else SEARCH, fetched=FIRST_SEEN)
    seed(db, cid, "goals", D0, D1, lambda i: goals(50), fetched=FIRST_SEEN)
    assert run(today=date(2027, 2, 9)) == Counter(wait=1)


def test_missing_day_inside_the_month_holds_the_report(db, cid):
    seed(db, cid, "search", D0, D1, lambda i: SEARCH, fetched=FIRST_SEEN, skip={date(2027, 1, 15)})
    seed(db, cid, "goals", D0, D1, lambda i: goals(50), fetched=FIRST_SEEN)
    assert run(today=date(2027, 2, 9)) == Counter(wait=1)


def test_visit_sources_of_disconnected_metrika_do_not_hold_the_report(db, full):
    db.execute(text("DELETE FROM site_traffic_day WHERE day = '2027-01-31'"))
    db.commit()
    assert mr.plan_client(db, full, READY)[0]["action"] == "wait"
    assert conns.revoke(db, full) is True
    db.commit()
    assert run() == Counter(built=1)


def test_waits_for_late_visit_sources(db, cid):
    for key, make in (("search", lambda i: SEARCH), ("goals", lambda i: goals(50))):
        seed(db, cid, key, D0, D1, make, fetched=FIRST_SEEN)
    put_traffic(db, cid, D0, date(2027, 1, 30))
    put_traffic(db, make_client(db, 2, counter=COUNTER), D0, D1)  # у чужого проекта с тем же счетчиком дни есть
    db.execute(text("DELETE FROM connection WHERE client_id <> :c"), {"c": cid})
    db.commit()
    assert run(today=date(2027, 2, 9))["wait"] == 1 and months(db, cid) == []
    assert run(today=date(2027, 2, 10))["built"] == 1 and months(db, cid) == [JAN]


def test_visit_sources_silent_for_the_whole_month_do_not_hold_the_report(db, cid):
    for key, make in (("search", lambda i: SEARCH), ("goals", lambda i: goals(50))):
        seed(db, cid, key, D0, D1, make, fetched=FIRST_SEEN)
    put_traffic(db, cid, D0, date(2026, 12, 31))
    put_traffic(db, cid, FEB, date(2027, 2, 2))
    assert run(today=date(2027, 2, 4)) == Counter(wait=1)
    assert run(today=date(2027, 2, 5)) == Counter(built=1)


def test_source_silent_for_the_whole_month_does_not_hold_the_report(db, cid):
    # Вебмастер подключен, но январских дней не дал ни одного; последние дни декабря января не касаются
    seed(db, cid, "search", D0, date(2026, 12, 31), lambda i: SEARCH, fetched=FIRST_SEEN)
    seed(db, cid, "goals", D0, D1, lambda i: goals(50), fetched=FIRST_SEEN)
    seed(db, cid, "search", date(2027, 1, 25), D1, lambda i: None, fetched=FIRST_SEEN)  # проверено, чисел нет
    other = make_client(db, 2, counter=222, webmaster_host_id=HOST, wm_state="VERIFIED")  # чужие дни не считаются
    seed(db, other, "search", D0, date(2027, 1, 30), lambda i: SEARCH, fetched=FIRST_SEEN)
    assert mr.plan_client(db, cid, date(2027, 2, 4))[0]["action"] == "wait"
    assert mr.plan_client(db, cid, date(2027, 2, 5)) == [{"month": JAN, "action": "build", "late": False}]
    assert mr.plan_client(db, other, date(2027, 2, 5))[0]["action"] == "wait"


def test_disconnected_yandex_does_not_wait_and_is_named(db, full):
    assert conns.revoke(db, full) is True
    db.commit()
    assert run() == Counter(built=1)  # отключение после конца месяца: ждать нечего, чисел нет (MONTHLY-REPORT.md)
    assert {s["status"] for s in parts(db, full)["summary_yandex"].body["sources"]} == {"not_connected"}


def test_missed_months_are_built_late_within_limit(db, full):
    assert run(today=date(2027, 5, 10)) == Counter(built=3)
    assert months(db, full) == [FEB, date(2027, 3, 1), date(2027, 4, 1)]  # три последних, январь уже за пределом
    assert parts(db, full, FEB)["header"].late is True


def test_report_does_not_change_after_build(db, full):
    run()
    before = {n: r.body for n, r in parts(db, full).items()}
    db.execute(text("UPDATE site_metric_history SET data = jsonb_set(data::jsonb, '{clicks}', '999') "
                    "WHERE source = 'search'"))
    db.commit()
    assert run(today=date(2027, 2, 10)) == Counter()
    assert {n: r.body for n, r in parts(db, full).items()} == before


def test_since_bounds_first_month(db, cid, monkeypatch):
    seed(db, cid, "search", D0, D1, lambda i: SEARCH, fetched=datetime(2026, 9, 1, tzinfo=UTC))
    assert mr.first_month(db, cid) == date(2026, 12, 1)


def test_new_project_without_numbers_and_materials_has_no_report(db, cid):
    assert run(today=date(2027, 2, 10)) == Counter()
    assert mr.list_months(db, cid, date(2027, 2, 10)) == {
        "months": [], "next": {"month": "2027-02", "state": "no_data", "from": "2027-03-03", "to": "2027-03-10"}}


# ---- материалы ---------------------------------------------------------------------------------------------------

def test_materials_of_the_month_without_connected_sources(db):
    cid = make_client(db)
    client = db.get(Client, cid)
    publish(db, client, date(2026, 12, 31))
    publish(db, client, date(2027, 1, 1))
    publish(db, client, date(2027, 1, 31))
    publish(db, client, date(2027, 2, 1))
    publish(db, client, date(2027, 1, 20), withdrawn=True)
    publish(db, client, date(2027, 1, 21), status="awaiting")
    db.commit()
    assert mr.build_month(session_factory(), cid, JAN, READY) == "built"
    body = parts(db, cid)["materials"].body
    assert [i["day"] for i in body["items"]] == ["2027-01-01", "2027-01-31"]
    assert body["counts"] == {"site": 2} and body["site_total"] == 3 and body["package"] is None


def test_package_counts_articles_up_to_the_end_of_month(db):
    cid = make_client(db)
    client = db.get(Client, cid)
    make_pkg(db, client, started=date(2027, 1, 11), apm=4, term=3)
    for day in (date(2027, 1, 5), date(2027, 1, 12), date(2027, 2, 2)):
        publish(db, client, day)
    mr.build_month(session_factory(), cid, JAN, READY)
    assert parts(db, cid)["materials"].body["package"] == {
        "started_on": "2027-01-11", "ends_on": "2027-04-10", "articles": 12, "published": 1}


def test_package_of_the_month_survives_replacement_before_build(db):
    cid = make_client(db)
    client = db.get(Client, cid)
    old = make_pkg(db, client, started=date(2026, 11, 1), apm=4, term=3)
    old.closed_at, old.closed_reason = datetime(2027, 2, 1, 9, tzinfo=UTC), "replaced"
    db.commit()
    make_pkg(db, client, started=FEB, apm=8, term=3)
    publish(db, client, date(2027, 1, 12))
    mr.build_month(session_factory(), cid, JAN, READY)
    assert parts(db, cid)["materials"].body["package"] == {
        "started_on": "2026-11-01", "ends_on": "2027-01-31", "articles": 12, "published": 1}
    old.closed_at = datetime(2026, 12, 20, tzinfo=UTC)  # закрыт до начала месяца: в январе пакета не было
    db.execute(text("DELETE FROM monthly_report_part"))
    db.commit()
    mr.build_month(session_factory(), cid, JAN, READY)
    assert parts(db, cid)["materials"].body["package"] is None


def test_research_line_names_the_months_materials_and_topics(db):
    cid, other = make_client(db), make_client(db)

    def put(client_id, at, *topics):
        site = db.scalar(select(Site).where(Site.client_id == client_id))
        db.add(StrategyTopicSet(id=uuid.uuid4(), client_id=client_id, site_id=site.id, site_url=site.url,
                                source="model", sha256=uuid.uuid4().hex * 2, brief_sha="a" * 64, imported_at=at,
                                topics=[{"query": q, "reason": r} for q, r in topics]))
        db.commit()

    def line(month=JAN, today=READY):
        db.execute(text("DELETE FROM monthly_report_part"))
        db.commit()
        assert mr.build_month(session_factory(), cid, month, today) == "built"
        return parts(db, cid, month)["materials"].body["research"]

    publish(db, db.get(Client, cid), date(2027, 1, 12))
    # чужой клиент и набор до начала месяца по Москве в строку не попадают
    put(other, datetime(2027, 1, 5, tzinfo=UTC), ("чужая", "Разбор 2027-01 (9 материалов, угол 1): нет цен"))
    put(cid, datetime(2026, 12, 31, 20, 59, tzinfo=UTC), ("ранняя", "Разбор 2026-12 (8 материалов, угол 1): нет цен"))
    assert line() is None
    # набор января собран заново по декабрьскому разбору: о нем говорил прошлый отчет
    put(cid, datetime(2027, 1, 4, tzinfo=UTC), ("повтор", "Разбор 2026-12 (8 материалов, угол 1): нет цен"))
    assert line() is None
    put(cid, datetime(2027, 1, 5, tzinfo=UTC), ("первая", "Разбор 2027-01 (11 материалов, угол 1): нет цен"))
    put(cid, datetime(2027, 1, 31, 20, 59, tzinfo=UTC),
        ("вторая", "Разбор 2027-01 (12 материалов, угол 2): нет примера"),
        ("обычная", "Запрос есть в снимке"), ("третья", "Разбор 2027-01 (12 материалов, угол 1): нет цен"))
    put(cid, datetime(2027, 1, 31, 21, 0, tzinfo=UTC), ("февраль", "Разбор 2027-02 (3 материала, угол 1): нет цен"))
    assert line() == {"materials": 12, "topics": ["вторая", "третья"]}
    # старый разбор, набор по нему пришел только в феврале: строка в отчете месяца, когда темы добавили
    db.execute(text("DELETE FROM strategy_topic_set"))
    put(cid, datetime(2027, 1, 31, 20, 0, tzinfo=UTC), ("поздняя", "Разбор 2026-12 (7 материалов, угол 1): нет цен"))
    assert line() == {"materials": 7, "topics": ["поздняя"]}


def test_withdrawn_and_undated_materials(db):
    cid = make_client(db)
    client = db.get(Client, cid)
    publish(db, client, date(2027, 1, 20), withdrawn=True)
    db.commit()
    assert mr.first_month(db, cid) is None  # вышло только снятое: отчитываться не о чем
    publish(db, client, date(2027, 1, 21))
    db.execute(text("UPDATE publication SET published_at = NULL WHERE published_at > '2027-01-20 20:00+00'"))
    db.commit()
    mr.build_month(session_factory(), cid, JAN, READY)
    rows = parts(db, cid)
    assert rows["materials"].body["items"] == [] and rows["materials"].body["date_unknown"] == 1
    assert "whole_site" not in [n["code"] for n in rows["notes"].body["notes"]]  # чисел нет, оговорок к ним тоже


def test_material_day_is_moscow_day(db):
    cid = make_client(db)
    publish(db, db.get(Client, cid), date(2027, 1, 31))
    db.execute(text("UPDATE publication SET published_at = '2027-01-31 21:30+00'"))  # 1 февраля 00:30 по Москве
    db.commit()
    assert mr.first_month(db, cid) == FEB
    mr.build_month(session_factory(), cid, JAN, READY)
    assert parts(db, cid)["materials"].body["items"] == []


# ---- Google, доступ, остановка -----------------------------------------------------------------------------------

@pytest.fixture
def google(db, full):
    connect_google(db, full)
    seed(db, full, "google_search", D0, D1, lambda i: {"impressions": 1000, "clicks": 77, "avg_position": 7.0},
         subject=GSC, fetched=FIRST_SEEN)
    return full


def test_google_numbers_only_in_google_parts_and_erased_on_disconnect(db, google):
    assert mr.build_month(session_factory(), google, JAN, READY) == "built"
    rows = parts(db, google)
    assert {n for n, r in rows.items() if r.google} == {"summary_google", "notes_google", "articles_google"}
    assert source(rows, "summary_google", "google_search")["current"]["values"]["clicks"] == 77 * 31
    assert [n["code"] for n in rows["notes_google"].body["notes"]] == ["pacific", "google_vs_metrika"]
    general = json.dumps([r.body for r in rows.values() if not r.google])
    assert "google_vs" not in general and str(77 * 31) not in general
    assert conns.revoke(db, google, provider=conns.GOOGLE) is True
    db.commit()
    assert set(parts(db, google)) == {"header", "materials", "summary_yandex", "traffic", "notes", "articles",
                                      "ai_answers"}


def test_waits_until_expired_google_access_is_renewed(db, google):
    for key, make in (("google_genai", lambda i: {"impressions": 9, "clicks": 1}),
                      ("google_traffic", lambda i: {"sessions": 5})):
        seed(db, google, key, D0, D1, make, subject=GSC if key == "google_genai" else "222", fetched=FIRST_SEEN)
    state = "UPDATE connection SET status = :s, reason = :r WHERE provider = 'google'"
    db.execute(text(state), {"s": "needs_action", "r": "refresh_rejected"})
    db.commit()
    assert run() == Counter(wait=1) and run(today=date(2027, 2, 9)) == Counter(wait=1)
    assert mr.plan_client(db, google, date(2027, 2, 10))[0]["action"] == "build"
    db.execute(text(state), {"s": "active", "r": None})
    db.commit()
    assert run(today=date(2027, 2, 9)) == Counter(built=1)
    assert source(parts(db, google), "summary_google", "google_search")["current"]["values"]["clicks"] == 77 * 31


def google_status(db, status, reason=None):
    db.execute(text("UPDATE connection SET status = :s, reason = :r WHERE provider = 'google'"),
               {"s": status, "r": reason})
    db.commit()


def test_disconnected_google_does_not_wait(db, google):
    google_status(db, "revoked")
    assert run() == Counter(built=1)


def test_expired_google_does_not_hide_late_yandex(db, full):
    connect_google(db, full)
    google_status(db, "needs_action", "refresh_rejected")
    db.execute(text("DELETE FROM site_metric_history WHERE source = 'search' AND day = '2027-01-31'"))
    db.commit()
    assert run(today=date(2027, 2, 5)) == Counter(wait=1)


def test_expired_google_without_chosen_site_does_not_wait(db, google):
    google_status(db, "needs_action", "refresh_rejected")
    db.execute(text("UPDATE site SET gsc_site_url = NULL, ga4_property_id = NULL"))
    db.commit()
    assert run() == Counter(built=1)  # после входа чисел все равно не будет


def test_rare_answers_of_google_ai_hold_the_report_until_the_fifth_only(db, google):
    db.execute(text("UPDATE site SET ga4_property_id = NULL"))
    seed(db, google, "google_genai", D0, date(2027, 1, 20), lambda i: {"impressions": 9, "clicks": 1}, subject=GSC,
         fetched=FIRST_SEEN)
    assert run(today=date(2027, 2, 4)) == Counter(wait=1)
    assert run(today=date(2027, 2, 5)) == Counter(built=1)


def test_quiet_days_of_google_ai_do_not_hold_the_report(db, google):
    db.execute(text("UPDATE site SET ga4_property_id = NULL"))
    seed(db, google, "google_genai", D0, D1, lambda i: {"impressions": 9, "clicks": 1} if i < 45 else None,
         subject=GSC, fetched=FIRST_SEEN)
    assert mr.plan_client(db, google, READY)[0]["action"] == "build"  # последние дни тихие: норма
    seed(db, google, "google_genai", FEB, FEB, lambda i: {"impressions": 9, "clicks": 1}, subject=GSC,
         fetched=FIRST_SEEN)
    assert mr.plan_client(db, google, date(2027, 2, 4))[0]["action"] == "wait"  # февральское число закрыло тихие дни
    db.execute(text("DELETE FROM site_metric_history WHERE source = 'google_genai' AND day = '2027-02-01'"))
    db.execute(text("UPDATE site_metric_history SET data = '{}' WHERE source = 'google_genai' AND day = '2027-01-05'"))
    db.commit()
    assert mr.plan_client(db, google, date(2027, 2, 4))[0]["action"] == "wait"  # этот день сбор запишет нулем
    assert run(today=date(2027, 2, 5)) == Counter(built=1)


def test_expired_google_access_without_days_of_the_month_does_not_hold_the_report(db, full):
    connect_google(db, full)
    db.execute(text("UPDATE connection SET status = 'needs_action', reason = 'refresh_rejected' "
                    "WHERE provider = 'google'"))
    db.commit()
    assert run(today=date(2027, 2, 4)) == Counter(wait=1)
    assert run(today=date(2027, 2, 5)) == Counter(built=1)


def test_common_notes_go_to_google_part_when_there_are_no_yandex_numbers(db, cid):
    connect_google(db, cid)
    seed(db, cid, "google_search", JAN, date(2027, 2, 28), lambda i: {"impressions": 1000, "clicks": 77,
         "avg_position": 7.0}, subject=GSC, fetched=FIRST_SEEN)
    assert mr.build_month(session_factory(), cid, FEB, date(2027, 3, 5)) == "built"
    rows = parts(db, cid, FEB)
    assert "whole_site" not in [n["code"] for n in rows["notes"].body["notes"]]
    assert [n["code"] for n in rows["notes_google"].body["notes"]][:2] == ["whole_site", "month_length"]


def test_support_reads_report_without_google_numbers(web, db, gw, monkeypatch):
    admin, petr, client = setup_two(web, gw, monkeypatch)
    db.add(Site(client_id=client, url="https://site1.example.ru", engine="wordpress", metrika_counter_id=COUNTER,
                webmaster_host_id=HOST))
    db.commit()
    seed(db, client, "search", D0, D1, lambda i: SEARCH, fetched=FIRST_SEEN)
    connect_google(db, client)
    seed(db, client, "google_search", D0, D1, lambda i: {"impressions": 1000, "clicks": 77, "avg_position": 7.0},
         subject=GSC, fetched=FIRST_SEEN)
    mr.build_month(session_factory(), client, JAN, READY)
    own = petr.get("/api/reports/monthly/2027-01").json()
    assert own["parts"]["summary_google"]["body"]["sources"][0]["current"]["values"]["clicks"] == 77 * 31
    assert admin.post("/api/support/start", json=support_go(client), headers=H).status_code == 200
    seen = admin.get("/api/reports/monthly/2027-01").json()["parts"]
    for name in ("summary_google", "notes_google", "articles_google", "ai_answers"):
        assert seen[name] == {"status": "no_data", "reason": "support_hidden", "body": None}
    assert str(77 * 31) not in json.dumps(seen) and seen["summary_yandex"]["body"] is not None
    assert admin.get("/api/reports/monthly").json()["months"][0]["month"] == "2027-01"


def test_two_clients_do_not_see_or_touch_each_other(db, google):
    """Одинаковые сайты, дни и материалы у двух клиентов: в отчет, границу первого месяца, чистку и стирание Google
    попадает только свой клиент."""
    other = make_client(db, 2, counter=222, webmaster_host_id=HOST, wm_state="VERIFIED")
    connect_google(db, other)
    publish(db, db.get(Client, google), date(2027, 1, 14))
    publish(db, db.get(Client, other), date(2026, 12, 5))
    make_pkg(db, db.get(Client, other), started=D0)
    publish(db, db.get(Client, other), date(2027, 1, 15))
    seed(db, other, "google_search", D0, D1, lambda i: {"impressions": 10, "clicks": 1, "avg_position": 7.0},
         subject=GSC, fetched=FIRST_SEEN)
    db.commit()
    assert mr.first_month(db, google) == JAN and mr.first_month(db, other) == D0
    f = session_factory()
    assert mr.build_month(f, google, JAN, READY) == mr.build_month(f, other, JAN, READY) == "built"
    body = parts(db, google)["materials"].body
    assert [i["day"] for i in body["items"]] == ["2027-01-14"] and body["site_total"] == 1
    assert body["package"] is None and parts(db, other)["materials"].body["package"]["published"] == 2
    assert conns.revoke(db, google, provider=conns.GOOGLE) is True
    db.commit()
    assert "summary_google" not in parts(db, google) and "summary_google" in parts(db, other)
    old = date(2020, 1, 1)
    for client in (google, other):  # месяцы старше срока хранения
        db.execute(text("INSERT INTO monthly_report_part (client_id, month_start, part, google, status, body, "
                        "rules_version, built_at) VALUES (:c, :m, 'header', false, 'ok', '{}', 1, now())"),
                   {"c": client, "m": old})
    db.commit()
    assert mr.build_month(f, google, FEB, date(2027, 3, 5)) == "built"
    assert old not in months(db, google) and old in months(db, other)


def test_data_as_of_of_general_parts_does_not_tell_google_days(db, google):
    seed(db, google, "google_search", FEB, date(2027, 2, 2), lambda i: {"impressions": 1, "clicks": 1,
         "avg_position": 7.0}, subject=GSC, fetched=FIRST_SEEN)
    db.execute(text("DELETE FROM site_metric_history WHERE source <> 'google_search' AND day >= '2027-01-30'"))
    db.execute(text("DELETE FROM site_traffic_day WHERE day >= '2027-01-30'"))
    db.commit()
    mr.build_month(session_factory(), google, JAN, READY)
    seen = mr.month_view(db, google, JAN, hide_google=True)["data_as_of"]
    assert seen is not None and seen < "2027-01-30"


def test_api_reads_only_own_project(web, db, full):
    mr.build_month(session_factory(), full, JAN, READY)  # отчет чужого проекта
    assert web.get("/api/reports/monthly").status_code == 401
    sign_in(web)
    own = web.get("/api/reports/monthly").json()
    assert own["months"] == [] and own["project_id"] != str(full)
    assert web.get("/api/reports/monthly/2027-01").status_code == 404
    for bad in ("2027-13", "2027-1", "2027-01-01", "x", "9999-01"):
        assert web.get("/api/reports/monthly/" + bad).status_code == 422


def test_stopped_client_is_not_built_and_not_promised(db, full, monkeypatch):
    db.get(Client, full).site_off_at = datetime(2027, 1, 20, tzinfo=UTC)
    db.commit()
    assert run() == Counter() and months(db, full) == []
    assert mr.build_month(session_factory(), full, JAN, READY) == "held"
    assert mr.list_months(db, full, date(2027, 2, 20))["next"]["state"] == "held"
    db.get(Client, full).site_off_at = None
    db.commit()
    assert run() == Counter(built=1)


# ---- сбои --------------------------------------------------------------------------------------------------------

def test_failed_part_saves_nothing_alerts_once_a_day_and_does_not_stop_others(db, full, monkeypatch):
    other = make_client(db, 2, counter=222)
    seed(db, other, "goals", D0, D1, lambda i: goals(50), subject="222", fetched=FIRST_SEEN)
    real = mr.part_traffic

    def broken(ctx):
        if ctx.client_id == full:
            raise RuntimeError("секретный текст")
        return real(ctx)

    monkeypatch.setattr(mr, "part_traffic", broken)
    assert run() == Counter(error=1, built=1)  # запуск раз в 5 минут молчит
    assert parts(db, full) == {} and months(db, other) == [JAN]
    sent = []
    run(alert_errors=True, notify=sent.append)
    assert len(sent) == 1 and "секретный" not in sent[0]
    assert mr.list_months(db, full, READY)["next"]["state"] == "collecting"
    assert mr.list_months(db, full, date(2027, 2, 11))["next"]["state"] == "delayed"
    monkeypatch.setattr(mr, "part_traffic", real)
    assert run() == Counter(built=1) and months(db, full) == [JAN]


def test_failure_of_one_month_does_not_stop_later_months(db, full, monkeypatch):
    real = mr.part_materials

    def broken(ctx):
        if ctx.week == FEB:
            raise RuntimeError("x")
        return real(ctx)

    monkeypatch.setattr(mr, "part_materials", broken)
    sent = []
    assert run(today=date(2027, 5, 10), alert_errors=True, notify=sent.append) == Counter(error=1, built=2)
    assert months(db, full) == [date(2027, 3, 1), date(2027, 4, 1)] and len(sent) == 1


def test_google_read_failure_is_an_error_not_a_disconnected_source(db, full, monkeypatch):
    real = conns.get

    def get(db_, client_id, provider=conns.PROVIDER, **kw):
        if provider == conns.GOOGLE:
            raise RuntimeError("x")
        return real(db_, client_id, provider=provider, **kw)

    monkeypatch.setattr(conns, "get", get)
    assert run()["error"] == 1 and months(db, full) == []


def test_one_run_is_limited_by_count_and_time(db, full, monkeypatch):
    other = make_client(db, 2, counter=222)
    seed(db, other, "goals", D0, D1, lambda i: goals(50), subject="222", fetched=FIRST_SEEN)
    assert run(deadline=0) == Counter(limit=1)
    with monkeypatch.context() as m:
        m.setattr(mr, "RUN_DEADLINE", -1)
        assert run() == Counter(limit=1)
    monkeypatch.setattr(mr, "RUN_BUILDS", 1)
    assert run() == Counter(built=1, limit=1)
    assert run() == Counter(built=1)  # оставшегося берет следующий запуск


def test_numbers_changed_during_the_build_do_not_mix(db, full, monkeypatch):
    real = mr.part_traffic

    def late(ctx):  # сводка уже посчитана, сборщик в это время переписал дни
        with session_factory()() as other:
            other.execute(text("UPDATE site_traffic_day SET visits = visits * 10"))
            other.commit()
        return real(ctx)

    monkeypatch.setattr(mr, "part_traffic", late)
    assert run() == Counter(built=1)
    assert parts(db, full)["traffic"].body["total"]["visits"] == 310


def test_busy_client_is_skipped(db, full):
    with session_factory()() as other:
        assert wr._locked(other, full)
        assert mr.build_month(session_factory(), full, JAN, READY) == "busy"
    assert mr.build_month(session_factory(), full, JAN, READY) == "built"
    assert mr.build_month(session_factory(), full, JAN, READY) == "exists"
    assert db.scalar(select(func.count()).select_from(MonthlyReportPart)) == 10


def test_both_timers_build_the_month(db, full, monkeypatch, capsys):
    monkeypatch.setattr(wr, "safe_run", lambda *a, **k: Counter())
    seen = []
    monkeypatch.setattr(mr, "safe_run", lambda *a, **k: seen.append(k.get("alert_errors", False)) or Counter(built=1))
    sender.main()
    assert "month_built=1" in capsys.readouterr().out
    token_health._monthly_report(session_factory)
    assert seen == [False, True] and "итог месячного отчета: built=1" in capsys.readouterr().out


def test_numbers_line_has_codes_only(db, full):
    run()
    lines = numbers_summary.render(numbers_summary.collect(db), datetime(2027, 2, 3, tzinfo=UTC))
    line = next(x for x in lines if x.startswith("  month report:"))
    assert line == "  month report: last=2027-01-01 status=ok built=2027-02-03 next=2027-02-01 next_status=later"


def test_next_month_after_built_one(db, full):
    run()
    assert mr.list_months(db, full, READY)["next"] == {
        "month": "2027-02", "state": "later", "from": "2027-03-03", "to": "2027-03-10"}
    assert mr.last_day(FEB) == date(2027, 2, 28) and mr.last_day(date(2028, 2, 1)) - date(2028, 2, 1) == timedelta(28)


def test_database_rejects_wrong_day_and_google_flag(db, full):
    for month, part, google in (("2027-01-02", "x", False), ("2027-01-01", "x_google", False)):
        with pytest.raises(Exception):
            db.execute(text("INSERT INTO monthly_report_part (client_id, month_start, part, google, status, body, "
                            "rules_version, built_at) VALUES (:c, :m, :p, :g, 'ok', '{}', 1, now())"),
                       {"c": full, "m": month, "p": part, "g": google})
        db.rollback()



def test_report_lost_on_the_way_to_the_queue_is_counted(db, full, monkeypatch):
    """Issue #1811: отчет собран, в очередь Telegram не встал, повтора нет: прогон обязан это назвать."""
    def broken(*_a, **_kw):
        raise ValueError("x")

    monkeypatch.setattr(mr.wr.notify_report, "enqueue", broken)
    found = run()
    assert found["built"] >= 1 and found["queue_error"] >= 1


def test_report_carries_transitions_by_company_name_apart(db, google):
    assert mr.build_month(session_factory(), google, JAN, READY) == "built"
    for system, other in (("yandex", 7), ("google", 2)):
        db.add(SearchSplit(client_id=google, system=system, span="2027-01",
                           subject=HOST if system == "yandex" else GSC, status="ok", brand_shows=9, brand_clicks=5,
                           other_shows=90, other_clicks=other, period_from=JAN, period_to=D1, fetched_at=FIRST_SEEN))
    db.commit()
    got = mr.month_view(db, google, JAN)["search_split"]
    assert (got["yandex"]["other_clicks"], got["google"]["other_clicks"]) == (7, 2)
    assert got["google"]["total_clicks"] == 77 * 31 and got["yandex"]["total_clicks"] == SEARCH["clicks"] * 31
    assert mr._search_clicks(parts(db, google))["google"] == (77 * 31, 77 * 31)  # прошлый месяц для вывода о росте
    assert mr.month_view(db, google, JAN, hide_google=True)["search_split"]["google"] is None
    lines = numbers_summary.render(numbers_summary.collect(db), datetime(2027, 2, 3, tzinfo=UTC))
    assert "  search split: yandex.2027-01=ok google.2027-01=ok" in lines  # без чисел


# ---- что сделали статьи и что ответили нейросети (Issue #2081) ----------------------------------------------------

BLOG = "https://site1.example.ru/blog/%s/"


@pytest.fixture
def january(monkeypatch):
    """Статьи вышли в декабре, а отчет собираем только за январь."""
    monkeypatch.setattr(mr, "SINCE", JAN)


def article(db, cid, slug, day):
    return published(db, cid, slug, day, url=BLOG % slug)


def article_days(db, cid, source, first, last, made, skip=(), rest=0, leads_set=None):
    """Дни вклада статей, как их оставляет сборщик (article_days.save). made: {публикация: числа дня}; сайт за день:
    1000 показов и 50 кликов Google, 40 визитов и 2 заявки из поиска в Метрике."""
    pages = article_results.site_pages(db, cid)
    google = source == "google_search"
    for i in range((last - first).days + 1):
        day = first + timedelta(days=i)
        if day in skip:
            continue
        site = {"site_impressions": 1000, "site_clicks": 50} if google else \
            {"site_visits": 40, "site_leads": 2 if leads_set else None, "site_visits_rest": rest,
             "leads_set": leads_set}
        db.add(ArticleDay(client_id=cid, source=source, day=day, subject=GSC if google else str(COUNTER),
                          status="ok", attempted_at=FIRST_SEEN, fetched_at=datetime(2027, 2, 9, tzinfo=UTC),
                          pages_fp=ac.fingerprint(ac.pages_in(pages, day), source), articles=len(pages), **site))
        db.flush()
        for pid, (a, b) in made.items():
            values = {"impressions": a, "clicks": b} if google else {"visits": a, "leads": b if leads_set else None}
            db.add(ArticleDayPage(client_id=cid, source=source, day=day, publication_id=pid, **values))
    db.commit()


def choose_leads(db, cid):
    from echo_api import lead_goals
    site = db.scalar(select(Site).where(Site.client_id == cid))
    lead_goals.save(site, [7])
    site.lead_goals_counter = COUNTER
    db.commit()
    return lead_goals.fingerprint([7])


def test_articles_of_the_month_numbers_share_and_three_best(db, google):
    ids = [article(db, google, "s%d" % i, date(2026, 12, 20)) for i in range(5)]
    goals_set = choose_leads(db, google)
    # соседние месяцы собраны тоже: в сумму входят только дни января
    article_days(db, google, "metrika", date(2026, 12, 20), date(2027, 2, 6),
                 {ids[0]: (3, 0), ids[1]: (1, 1), ids[2]: (5, 0)}, leads_set=goals_set)
    article_days(db, google, "google_search", date(2026, 12, 20), date(2027, 2, 6),
                 {ids[1]: (10, 1), ids[3]: (90, 9), ids[4]: (700, 0)})
    assert mr.build_month(session_factory(), google, JAN, READY) == "built"
    rows = parts(db, google)
    mine, his = rows["articles"].body, rows["articles_google"].body
    assert rows["articles"].status == rows["articles_google"].status == "ok"
    assert (mine["from"], mine["to"]) == ("2027-01-01", "2027-01-31")
    assert mine["values"] == {"visits": 9 * 31, "leads": 31} and mine["site"] == {"visits": 40 * 31, "leads": 62}
    assert mine["share"] == {"visits": 22.5, "leads": 50.0}
    assert his["values"] == {"impressions": 800 * 31, "clicks": 10 * 31}
    assert his["share"] == {"impressions": 80.0, "clicks": 20.0}
    # сначала заявки, затем визиты, затем клики; статья с одними показами лучшей не бывает
    assert [a["url"] for a in mine["top"]] == [BLOG % s for s in ("s1", "s2", "s0")]
    assert [a["url"] for a in his["top"]] == [BLOG % s for s in ("s1", "s2", "s0")]
    assert mine["top"][0] == {"title": mine["top"][0]["title"], "url": BLOG % "s1", "published_on": "2026-12-20",
                              "leads": 31, "visits": 31}
    assert his["top"][0]["clicks"] == 31
    assert [n["code"] for n in rows["notes"].body["notes"]].count("articles") == 1
    assert "articles" not in [n["code"] for n in rows["notes_google"].body["notes"]]


def test_google_numbers_and_order_do_not_get_into_the_general_part(db, google):
    a, b = (article(db, google, s, date(2026, 12, 20)) for s in ("a", "b"))
    article_days(db, google, "metrika", JAN, D1, {a: (1, 0)})
    article_days(db, google, "google_search", date(2026, 12, 25), D1, {b: (10, 3)})
    assert mr.build_month(session_factory(), google, JAN, READY) == "built"
    rows = parts(db, google)
    assert [x["url"] for x in rows["articles_google"].body["top"]] == [BLOG % "a", BLOG % "b"]
    general = json.dumps(rows["articles"].body)
    assert BLOG % "b" not in general and "clicks" not in general and "impressions" not in general
    hidden = mr.month_view(db, google, JAN, hide_google=True)["parts"]["articles_google"]
    assert hidden == {"status": "no_data", "reason": "support_hidden", "body": None}
    conns.revoke(db, google, provider=conns.GOOGLE)
    db.commit()
    assert "articles_google" not in parts(db, google) and parts(db, google)["articles"].status == "ok"


def test_order_of_equal_articles_in_the_general_part_does_not_tell_google_clicks(db, google):
    urls = {article(db, google, s, date(2026, 12, 20)): BLOG % s for s in ("a", "b")}
    first, second = sorted(urls, key=str)
    article_days(db, google, "metrika", JAN, D1, {first: (1, 0), second: (1, 0)})
    article_days(db, google, "google_search", date(2026, 12, 25), D1, {second: (10, 3)})
    assert mr.build_month(session_factory(), google, JAN, READY) == "built"
    rows = parts(db, google)
    assert [x["url"] for x in rows["articles"].body["top"]] == [urls[first], urls[second]]
    assert [x["url"] for x in rows["articles_google"].body["top"]] == [urls[second], urls[first]]


def test_article_only_in_google_is_named_with_google_clicks(db, google, january):
    b = article(db, google, "b", date(2026, 12, 20))
    article_days(db, google, "google_search", date(2026, 12, 25), D1, {b: (10, 3)})
    assert run(today=date(2027, 2, 5)) == Counter(built=1)
    rows = parts(db, google)
    assert rows["articles"].status == "no_data" and rows["articles"].body["top"] == []
    assert [x["clicks"] for x in rows["articles_google"].body["top"]] == [93]
    assert "articles" not in [n["code"] for n in rows["notes"].body["notes"]]
    assert "articles" in [n["code"] for n in rows["notes_google"].body["notes"]]  # общая часть о статьях молчит


def test_first_article_in_the_middle_of_the_month_counts_from_that_day(db, full, january):
    a = article(db, full, "a", date(2027, 1, 12))
    article_days(db, full, "metrika", date(2027, 1, 12), D1, {a: (2, 0)})
    assert run() == Counter(built=1)
    body = parts(db, full)["articles"].body
    assert (body["from"], body["values"]["visits"], body["site"]["visits"]) == ("2027-01-12", 40, 800)


def test_unnamed_visits_are_unknown_not_zero(db, full, january):
    article(db, full, "a", date(2026, 12, 20))
    article_days(db, full, "metrika", JAN, D1, {}, rest=4)
    run()
    body = parts(db, full)["articles"].body
    assert body["values"]["visits"] is None and body["unnamed"]["visits"] == 124 and body["top"] == []


def test_report_waits_for_days_of_articles_until_the_fifth_only(db, full, january):
    a = article(db, full, "a", date(2026, 12, 20))
    article_days(db, full, "metrika", JAN, D1, {a: (2, 0)}, skip={D1})
    assert run() == run(today=date(2027, 2, 4)) == Counter(wait=1)
    assert run(today=date(2027, 2, 5)) == Counter(built=1)
    part = parts(db, full)["articles"]
    assert part.status == "no_data" and part.body["reason"] == "days_missing"  # неполной суммы нет
    assert part.body["values"] is None and part.body["top"] == []
    assert parts(db, full)["summary_yandex"].status == "ok"


def test_failed_day_of_articles_is_awaited_and_named_as_missing(db, full, january):
    a = article(db, full, "a", date(2026, 12, 20))
    article_days(db, full, "metrika", JAN, D1, {a: (2, 0)}, skip={D1})
    db.add(ArticleDay(client_id=full, source="metrika", day=D1, subject=str(COUNTER), status="error", error="timeout",
                      attempted_at=FIRST_SEEN))
    db.commit()
    assert run() == Counter(wait=1)
    assert run(today=date(2027, 2, 5)) == Counter(built=1)
    assert parts(db, full)["articles"].body["reason"] == "days_missing"


def test_late_google_days_of_articles_hold_the_report_too(db, google):
    a = article(db, google, "a", date(2026, 12, 20))
    article_days(db, google, "metrika", JAN, D1, {a: (2, 0)})
    article_days(db, google, "google_search", JAN, D1, {a: (2, 0)}, skip={D1})
    assert mr._lagging(db, google, JAN, READY)["articles"] is False
    article_days(db, google, "google_search", D1, D1, {a: (2, 0)})
    assert "articles" not in mr._lagging(db, google, JAN, READY)


def test_days_read_with_previous_lead_goals_are_awaited(db, full, january):
    a = article(db, full, "a", date(2026, 12, 20))
    goals_set = choose_leads(db, full)
    article_days(db, full, "metrika", JAN, date(2027, 1, 30), {a: (2, 1)}, leads_set=goals_set + 1)
    article_days(db, full, "metrika", D1, D1, {a: (2, 1)}, leads_set=goals_set)
    assert run() == Counter(wait=1)
    db.execute(text("UPDATE article_day SET leads_set = :s"), {"s": goals_set})
    db.commit()
    assert run() == Counter(built=1)
    assert parts(db, full)["articles"].body["values"] == {"visits": 62, "leads": 31}


def test_leads_not_chosen_do_not_hold_the_report(db, full, january):
    a = article(db, full, "a", date(2026, 12, 20))
    article_days(db, full, "metrika", JAN, D1, {a: (2, 0)})
    assert run() == Counter(built=1)
    assert parts(db, full)["articles"].body["leads_reason"] == "not_chosen"


def test_best_articles_name_an_address_once_and_skip_shows_without_visits(db, google):
    ids = [published(db, google, s, date(2026, 12, 20), url=BLOG % u) for s, u in (("a", "a"), ("b", "a"), ("c", "c"))]
    article_days(db, google, "metrika", JAN, D1, {ids[0]: (1, 0), ids[1]: (3, 0)})
    article_days(db, google, "google_search", date(2026, 12, 25), D1, {ids[2]: (10, 0)})
    assert mr.build_month(session_factory(), google, JAN, READY) == "built"
    best = [(x["url"], x["visits"]) for x in parts(db, google)["articles_google"].body["top"]]
    assert best == [(BLOG % "a", 93)]


def test_expired_yandex_keeps_collected_numbers_of_articles(db, full, january):
    a = article(db, full, "a", date(2026, 12, 20))
    article_days(db, full, "metrika", JAN, D1, {a: (2, 0)})
    db.execute(text("UPDATE connection SET status = 'needs_action', reason = 'refresh_rejected'"))
    db.commit()
    assert run() == Counter(built=1)
    assert parts(db, full)["articles"].body["values"]["visits"] == 62


def test_without_articles_and_measurements_reasons_are_named_and_the_rest_is_whole(db, full, january):
    article(db, full, "feb", date(2027, 2, 1))  # вышла уже после месяца: к нему не относится
    assert run() == Counter(built=1)
    rows = parts(db, full)
    for name in ("articles", "articles_google"):
        assert rows[name].status == "no_data" and rows[name].body["reason"] == "no_articles"
    assert rows["ai_answers"].status == "no_data" and rows["ai_answers"].body == {
        "systems": [], "enabled": False}
    assert source(rows, "summary_yandex", "search")["current"]["values"]["clicks"] == 310


def test_disconnected_google_reason_is_named_for_articles(db, full, january):
    a = article(db, full, "a", date(2026, 12, 20))
    article_days(db, full, "metrika", JAN, D1, {a: (2, 0)})
    assert run() == Counter(built=1)  # неподключенный Google не ждем
    assert parts(db, full)["articles_google"].body["reason"] == "not_connected"


def finished(db, run_, day):
    run_.finished_at = datetime(day.year, day.month, day.day, 9, tzinfo=UTC)
    db.commit()


def test_ai_answers_of_the_month(web, db, gw, monkeypatch):
    cid, _ = approve(web, db, gw, monkeypatch)
    old = measured(db, cid, system="alice", planned=date(2026, 12, 15), mentioned=15)
    good = measured(db, cid, system="alice", planned=JAN, ok=14, mentioned=6)
    cut = measured(db, cid, system="alice", planned=date(2027, 1, 15), ok=3, mentioned=3, status="limit")
    small = measured(db, cid, system="chatgpt", planned=JAN, ok=11, mentioned=11)
    none = measured(db, cid, system="deepseek", planned=JAN)
    fake = measured(db, cid, system="gemini", planned=JAN, mode="fake", mentioned=15)
    later = measured(db, cid, system="perplexity", planned=date(2027, 1, 31), mentioned=15)
    # замер плана января, законченный в феврале, это уже февраль; день по Москве
    for r, day in ((old, date(2026, 12, 15)), (good, date(2027, 1, 2)), (cut, date(2027, 1, 16)), (small, JAN),
                   (none, D1), (fake, JAN), (later, FEB)):
        finished(db, r, day)
    got = ai_results.of_period(db, cid, JAN, D1)
    assert got == [
        # оборванный замер свежее, но вывода не дал: остается последний с выводом
        {"system": "alice", "kind": "search", "measured_on": "2027-01-02", "named": 6, "answered": 14, "total": 15,
         "note": None},
        {"system": "chatgpt", "kind": "search", "measured_on": "2027-01-01", "named": None, "answered": 11,
         "total": 15, "note": "small_sample"},
        {"system": "deepseek", "kind": "search", "measured_on": "2027-01-31", "named": 0, "answered": 15, "total": 15,
         "note": None}]
    published(db, cid, "a", date(2027, 1, 10))
    assert mr.build_month(session_factory(), cid, JAN, READY) == "built"
    part = parts(db, cid)["ai_answers"]
    assert part.status == "ok" and part.body == {"systems": got, "enabled": False}
    raw = json.dumps(part.body, ensure_ascii=False)
    assert "диван" not in raw and "lotos" not in raw  # ни вопросов, ни чужих сайтов
    finished(db, good, date(2026, 12, 30))
    assert [s["note"] for s in ai_results.of_period(db, cid, JAN, D1) if s["system"] == "alice"] == ["limit"]


def test_newer_measurement_with_conclusion_replaces_the_older_one(web, db, gw, monkeypatch):
    cid, _ = approve(web, db, gw, monkeypatch)
    for day, n in ((date(2027, 1, 5), 9), (date(2027, 1, 20), 2)):
        finished(db, measured(db, cid, planned=day, mentioned=n), day)
    assert [(s["named"], s["measured_on"]) for s in ai_results.of_period(db, cid, JAN, D1)] == [(2, "2027-01-20")]


def test_of_two_measurements_without_conclusion_the_last_is_named(web, db, gw, monkeypatch):
    cid, _ = approve(web, db, gw, monkeypatch)
    for day, ok in ((date(2027, 1, 5), 3), (date(2027, 1, 20), 7)):
        finished(db, measured(db, cid, planned=day, ok=ok), day)
    assert [(s["named"], s["answered"]) for s in ai_results.of_period(db, cid, JAN, D1)] == [(None, 7)]


def test_report_tells_disabled_measurement_from_a_month_without_one(web, db, gw, monkeypatch):
    """Отчет не меняется, поэтому причину пустой части он запоминает в день сборки (Issue #1315)."""
    cid, _ = approve(web, db, gw, monkeypatch)
    other = make_client(db, 2)  # вопросов нет: замер у него не включен, хотя у соседа идет
    for c in (cid, other):
        published(db, c, "a", date(2027, 1, 10))
    monkeypatch.setenv("ECHO_AI_PROBE_MODE", "live")
    settings = {lim.LIVE_KEY: "on", lim.SYSTEMS_KEY: "alice"}
    db.add_all(PlatformSetting(key=k, value=v) for k, v in settings.items())
    db.commit()
    assert ai_results.running(db, cid) and not ai_results.running(db, other)
    for key, off in ((lim.LIVE_KEY, "off"), (lim.SYSTEMS_KEY, "")):
        db.get(PlatformSetting, key).value = off
        db.flush()
        assert not ai_results.running(db, cid), key
        db.rollback()
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")  # пакет не оплачен: служба такого клиента не спрашивает
    assert not ai_results.running(db, cid)
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    monkeypatch.setenv("ECHO_AI_PROBE_MODE", "off")
    assert not ai_results.running(db, cid)
    monkeypatch.setenv("ECHO_AI_PROBE_MODE", "live")
    for c, enabled in ((cid, True), (other, False)):
        assert mr.build_month(session_factory(), c, JAN, READY) == "built"
        part = parts(db, c)["ai_answers"]
        assert (part.status, part.body) == ("no_data", {"systems": [], "enabled": enabled})
    db.get(PlatformSetting, lim.LIVE_KEY).value = "off"
    db.commit()
    assert mr.month_view(db, cid, JAN)["parts"]["ai_answers"]["body"]["enabled"] is True  # готовый отчет не меняется


def test_articles_and_answers_of_another_client_are_not_mixed(web, db, gw, monkeypatch, full):
    a = article(db, full, "a", date(2026, 12, 20))
    article_days(db, full, "metrika", JAN, D1, {a: (2, 0)})
    cid, _ = approve(web, db, gw, monkeypatch)
    finished(db, measured(db, cid, planned=JAN, mentioned=3), JAN)
    other = make_client(db, 2, counter=COUNTER, webmaster_host_id=HOST, wm_state="VERIFIED")
    b = published(db, other, "b", date(2026, 12, 20), url=BLOG % "a")
    article_days(db, other, "metrika", JAN, D1, {b: (7, 0)})
    f = session_factory()
    assert mr.build_month(f, full, JAN, READY) == mr.build_month(f, other, JAN, READY) == "built"
    assert parts(db, full)["articles"].body["values"]["visits"] == 62
    assert parts(db, other)["articles"].body["values"]["visits"] == 217
    assert parts(db, full)["ai_answers"].body == parts(db, other)["ai_answers"].body == {
        "systems": [], "enabled": False}


def test_report_saved_before_the_new_parts_opens_as_before(db, full):
    run()
    db.execute(text("DELETE FROM monthly_report_part WHERE part IN ('articles', 'articles_google', 'ai_answers')"))
    db.execute(text("UPDATE monthly_report_part SET rules_version = 1"))
    db.commit()
    got = mr.month_view(db, full, JAN)
    assert set(got["parts"]) == {"header", "materials", "summary_yandex", "summary_google", "traffic", "notes",
                                 "notes_google"} and got["rules_version"] == 1
    assert run(today=date(2027, 2, 6)) == Counter()  # готовый отчет не пересобирается
