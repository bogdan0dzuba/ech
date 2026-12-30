"""Недельный отчет клиенту: ядро (Issue #719, B5.9, docs/WEEKLY-REPORT.md, решение 744).
Внешние сервисы не вызываются: числа кладутся в site_metric_history и site_traffic_day как их кладут сборщики."""
from datetime import UTC, date, datetime, timedelta

import pytest
from helpers import ORIGIN
from sqlalchemy import func, select, text
from test_metrika_collect import make_client

from echo_api import alert_sites, article_days, lead_goals
from echo_api import site_health as sh
from echo_api import weekly_report as wr
from echo_api.database import session_factory
from echo_api.models import (
    SiteMetricHistory,
    SiteTrafficDay,
    SiteTrafficState,
    WeeklyReportPart,
)

H = {"Origin": ORIGIN}
MSK = sh.MSK
NOW = datetime(2026, 12, 30, 7, 0, tzinfo=UTC)  # среда, 10:00 по Москве: последняя полная неделя 21-27 декабря
W0 = date(2026, 12, 21)  # неделя отчета
W_1 = date(2026, 12, 14)  # прошлая неделя
COUNTER = 111
HOST = "https:site1.example.ru:443"
FIRST_SEEN = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)  # первый сбор проекта: первая неделя отчета 14 декабря
SEARCH = {"impressions": 100, "clicks": 10, "avg_position": 5.0}


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(wr, "_moment", lambda: NOW)
    monkeypatch.setattr(article_days, "now", lambda: NOW)
    monkeypatch.setattr(wr, "SINCE", date(2026, 12, 14))


def seed(db, cid, source, first, last, make, subject=None, fetched=FIRST_SEEN, origin="observed", skip=()):
    """Числа по дням, как их оставляет сборщик (grain = day). make(i) -> числа дня или None (проверено, чисел нет)."""
    subject = subject or (str(COUNTER) if source == "goals" else HOST)
    for i in range((last - first).days + 1):
        day = first + timedelta(days=i)
        if day in skip:
            continue
        data = make(i)
        db.add(SiteMetricHistory(client_id=cid, source=source, subject=subject, day=day, grain="day", origin=origin,
                                 data={} if data is None else data, fetched_at=fetched))
    db.commit()


def goals(visits):
    return {"visits": visits, "visits_no_robots": visits, "leads": None, "leads_set": None}


def put_traffic(db, cid, first, last, visits_by_bucket=None, total=None):
    """Дни источников визитов: итог дня и группы (site_traffic_day)."""
    visits_by_bucket = visits_by_bucket or {"search_yandex": 6, "direct": 4}
    for i in range((last - first).days + 1):
        day = first + timedelta(days=i)
        db.add(SiteTrafficDay(client_id=cid, subject=str(COUNTER), day=day, bucket="total", system="",
                              visits=total if total is not None else sum(visits_by_bucket.values()), leads=None,
                              leads_set=None, fetched_at=FIRST_SEEN))
        for bucket, v in visits_by_bucket.items():
            db.add(SiteTrafficDay(client_id=cid, subject=str(COUNTER), day=day, bucket=bucket, system="", visits=v,
                                  leads=None, leads_set=None, fetched_at=FIRST_SEEN))
    db.commit()


@pytest.fixture
def cid(db):
    return make_client(db, counter=COUNTER, webmaster_host_id=HOST, wm_state="VERIFIED")


@pytest.fixture
def full(db, cid):
    """Клиент с числами Яндекса по дням с 7 декабря по 29 декабря: две полные недели отчета (14 и 21 декабря)."""
    seed(db, cid, "search", date(2026, 12, 7), date(2026, 12, 29), lambda i: SEARCH)
    seed(db, cid, "goals", date(2026, 12, 7), date(2026, 12, 29), lambda i: goals(50))
    return cid


def parts_of(db, cid, week=W0):
    db.expire_all()
    return {r.part: r for r in db.scalars(select(WeeklyReportPart).where(
        WeeklyReportPart.client_id == cid, WeeklyReportPart.week_start == week))}


def build(cid, week=W0, late=False, **kw):
    return wr.build_week(session_factory(), cid, week, late, date(2026, 12, 30), **kw)


def source_of(rows, part, key):
    return next(s for s in rows[part].body["sources"] if s["key"] == key)


# ---- границы недели, нижняя граница и идемпотентность -----------------------------------------------------------

def test_week_is_monday_to_sunday_and_built_once(db, full):
    assert build(full) == "built"
    rows = parts_of(db, full)
    head = rows["header"].body
    assert head["week"] == {"from": "2026-12-21", "to": "2026-12-27"} and head["built_on"] == "2026-12-30"
    search = source_of(rows, "summary_yandex", "search")
    assert search["week"]["from"] == "2026-12-21" and search["week"]["to"] == "2026-12-27"
    assert search["week"]["values"] == {"impressions": 700, "clicks": 70, "avg_position": 5.0}  # ровно 7 дней
    assert search["previous"]["from"] == "2026-12-14" and search["previous"]["to"] == "2026-12-20"
    assert all(r.rules_version == 1 and r.week_start == W0 for r in rows.values())
    assert build(full) == "exists"  # повторный запуск ничего не меняет
    assert db.scalar(select(func.count()).select_from(WeeklyReportPart)) == len(rows)


def test_part_names_and_google_flag_are_consistent(db, full):
    build(full)
    rows = parts_of(db, full)
    assert {n for n, r in rows.items() if r.google} == {"header_google", "summary_google", "start_google",
                                                        "notes_google", "signals_google", "article_review_google"}
    with pytest.raises(Exception):  # база не принимает часть Google без флага и наоборот
        db.execute(text("INSERT INTO weekly_report_part (client_id, week_start, part, google, status, body, "
                        "rules_version, built_at) VALUES (:c, :w, 'x_google', false, 'ok', '{}', 1, now())"),
                   {"c": full, "w": date(2027, 1, 4)})
    db.rollback()
    with pytest.raises(Exception):  # неделя начинается не с понедельника
        db.execute(text("INSERT INTO weekly_report_part (client_id, week_start, part, google, status, body, "
                        "rules_version, built_at) VALUES (:c, :w, 'x', false, 'ok', '{}', 1, now())"),
                   {"c": full, "w": date(2027, 1, 5)})
    db.rollback()


def test_missing_day_gives_null_and_reason_not_partial_sum(db, cid):
    seed(db, cid, "search", date(2026, 12, 7), date(2026, 12, 29), lambda i: SEARCH, skip={date(2026, 12, 24)})
    seed(db, cid, "goals", date(2026, 12, 7), date(2026, 12, 29), lambda i: goals(50))
    build(cid)
    search = source_of(parts_of(db, cid), "summary_yandex", "search")
    assert search["week"]["values"] == {"impressions": None, "clicks": None, "avg_position": None}
    assert search["week"]["days_missing"] == 1 and search["reason"] == "days_missing"
    assert search["status"] == "no_data"
    assert search["changes"]["clicks"]["reason"] == "no_data_week" and search["changes"]["clicks"]["delta"] is None
    rows = parts_of(db, cid)
    assert rows["summary_yandex"].status == "partial"  # Метрика собрана, Вебмастер нет
    assert rows["header"].body["code"] == 1  # источник не собран


def test_empty_day_is_counted_and_not_zero(db, cid):
    seed(db, cid, "goals", date(2026, 12, 7), date(2026, 12, 29), lambda i: None if i == 15 else goals(50))
    build(cid)
    goals_src = source_of(parts_of(db, cid), "summary_yandex", "goals")
    assert goals_src["week"]["days_empty"] == 1
    assert goals_src["week"]["values"]["visits"] is None and goals_src["reason"] == "days_without_numbers"


def test_report_does_not_change_after_build_and_previous_week_is_recalculated(db, full):
    build(full, W_1, late=True)
    first = parts_of(db, full, W_1)["summary_yandex"].body
    build(full)
    assert source_of(parts_of(db, full), "summary_yandex", "search")["previous"]["values"]["clicks"] == 70
    # Яндекс уточнил числа прошлой недели уже после сборки обоих отчетов
    db.execute(text("UPDATE site_metric_history SET data = jsonb_set(data, '{clicks}', '20') "
                    "WHERE source = 'search' AND day BETWEEN '2026-12-14' AND '2026-12-20'"))
    db.commit()
    assert build(full, W_1, late=True) == "exists" and build(full) == "exists"
    assert parts_of(db, full, W_1)["summary_yandex"].body == first  # снимок не меняется
    # следующая неделя сравнивается с прошлой по нынешним данным
    seed(db, full, "search", date(2026, 12, 30), date(2027, 1, 3), lambda i: SEARCH)
    seed(db, full, "goals", date(2026, 12, 30), date(2027, 1, 3), lambda i: goals(50))
    wr.build_week(session_factory(), full, date(2026, 12, 28), False, date(2027, 1, 6))
    nxt = source_of(parts_of(db, full, date(2026, 12, 28)), "summary_yandex", "search")
    assert nxt["week"]["values"] is not None  # у недели 28.12 не хватает дней 4-5 января: числа нет
    assert source_of(parts_of(db, full), "summary_yandex", "search")["previous"]["values"]["clicks"] == 70


@pytest.mark.parametrize("prev_clicks,pct,reason", [(10, None, "small_base"), (19, None, "small_base"),
                                                    (20, 250.0, None), (70, 0.0, None)])
def test_percent_only_when_previous_week_has_min_base(db, cid, prev_clicks, pct, reason):
    per_day = prev_clicks / 7
    seed(db, cid, "search", date(2026, 12, 14), date(2026, 12, 20),
         lambda i: {"impressions": 1000, "clicks": prev_clicks // 7 + (1 if i < prev_clicks % 7 else 0),
                    "avg_position": 5.0})
    seed(db, cid, "search", date(2026, 12, 21), date(2026, 12, 27), lambda i: {"impressions": 1000, "clicks": 10,
                                                                                 "avg_position": 5.0})
    seed(db, cid, "goals", date(2026, 12, 14), date(2026, 12, 27), lambda i: goals(50))
    assert per_day >= 0
    build(cid)
    change = source_of(parts_of(db, cid), "summary_yandex", "search")["changes"]["clicks"]
    assert change["before"] == prev_clicks and change["now"] == 70
    if pct is None:
        assert change["pct"] is None and change["reason"] == reason and change["delta"] == 70 - prev_clicks
    else:
        assert change["pct"] == round((70 - prev_clicks) * 100 / prev_clicks, 1) and change["reason"] is None


def test_position_change_needs_50_impressions_in_both_weeks(db, cid):
    seed(db, cid, "search", date(2026, 12, 14), date(2026, 12, 20), lambda i: {"impressions": 3, "clicks": 0,
                                                                                 "avg_position": 9.0})
    seed(db, cid, "search", date(2026, 12, 21), date(2026, 12, 27), lambda i: {"impressions": 100, "clicks": 1,
                                                                                 "avg_position": 4.0})
    seed(db, cid, "goals", date(2026, 12, 14), date(2026, 12, 27), lambda i: goals(50))
    build(cid)
    pos = source_of(parts_of(db, cid), "summary_yandex", "search")["changes"]["avg_position"]
    assert pos["delta"] is None and pos["reason"] == "small_base" and (pos["now"], pos["before"]) == (4.0, 9.0)


# ---- нижняя граница, недели, пропущенные запуски ---------------------------------------------------------------

def plan(db, cid, today=date(2026, 12, 30)):
    db.expire_all()
    return wr.plan_client(db, cid, today)


def test_first_week_starts_after_first_collection_not_by_days_of_numbers(db, cid):
    """Догрузка дает числа за 180 дней до подключения, но неделя отчета начинается после первого сбора."""
    seed(db, cid, "goals", date(2026, 7, 1), date(2026, 12, 29), lambda i: goals(5), fetched=NOW - timedelta(days=1))
    seed(db, cid, "search", date(2026, 12, 1), date(2026, 12, 29), lambda i: SEARCH, fetched=NOW - timedelta(days=1))
    got = plan(db, cid)
    # первый сбор 29 декабря (вторник): первая неделя отчета 4 января, недели 14 и 21 декабря не собираются
    assert got["first"] == date(2027, 1, 4) and got["actions"] == []
    # подключили в понедельник 28 декабря: неделя 28 декабря первая, 21 декабря и раньше нет
    db.execute(text("UPDATE site_metric_history SET fetched_at = :t"), {"t": datetime(2026, 12, 28, 5, tzinfo=UTC)})
    db.commit()
    assert plan(db, cid)["first"] == date(2026, 12, 28) and plan(db, cid)["actions"] == []
    # подключили до SINCE: границей служит SINCE
    db.execute(text("UPDATE site_metric_history SET fetched_at = :t"), {"t": datetime(2026, 11, 2, 5, tzinfo=UTC)})
    db.commit()
    assert plan(db, cid)["first"] == date(2026, 12, 14)


def test_connected_today_gives_no_stubs_and_no_late_reports(db, cid):
    seed(db, cid, "goals", date(2026, 7, 1), date(2026, 12, 29), lambda i: goals(5), fetched=NOW)
    seed(db, cid, "search", date(2026, 12, 15), date(2026, 12, 29), lambda i: SEARCH, fetched=NOW)
    counts = wr.run(session_factory(), notify=lambda text: pytest.fail("оповещение не нужно"), today=date(2026, 12, 30))
    assert counts["built"] == counts["stubs"] == 0 and counts["no_sources"] == 0
    assert db.scalar(select(func.count()).select_from(WeeklyReportPart)) == 0


def test_no_history_means_no_sources_and_nothing_stored(db, cid):
    counts = wr.run(session_factory(), today=date(2026, 12, 30))
    assert counts["no_sources"] == 1 and db.scalar(select(func.count()).select_from(WeeklyReportPart)) == 0
    assert wr.status_of(db, cid, date(2026, 12, 30))["report"] == "no_sources"


def test_weeks_wait_until_wednesday_then_for_sources_until_friday(db, full):
    # понедельник и вторник: окно сборщиков не дошло до воскресенья
    assert [a["reason"] for a in plan(db, full, date(2026, 12, 28))["actions"] if a["week"] == W_1] == ["ok"]
    got = {a["week"]: a for a in plan(db, full, date(2026, 12, 28))["actions"]}
    assert got[W0]["action"] == "wait" and got[W0]["reason"] == "no_data_yet"
    # среда: у источников есть воскресенье
    assert {a["week"]: a for a in plan(db, full)["actions"]}[W0] == {"week": W0, "action": "build", "reason": "ok",
                                                                    "late": False}
    # у Метрики нет воскресенья: ждем до пятницы, в пятницу собираем «неполно», позже пятницы late
    db.execute(text("DELETE FROM site_metric_history WHERE source = 'goals' AND day = '2026-12-27'"))
    db.commit()
    assert {a["week"]: a for a in plan(db, full)["actions"]}[W0]["action"] == "wait"
    assert plan(db, full)["actions"][-1]["reason"] == "sources_incomplete"
    friday = {a["week"]: a for a in plan(db, full, date(2027, 1, 1))["actions"]}[W0]
    assert friday["action"] == "build" and friday["reason"] == "partial" and friday["late"] is False
    saturday = {a["week"]: a for a in plan(db, full, date(2027, 1, 2))["actions"]}[W0]
    assert saturday["late"] is True


def action(db, cid, today=date(2026, 12, 30)):
    got = {a["week"]: a for a in plan(db, cid, today)["actions"]}[W0]
    return got["action"], got["reason"]


@pytest.mark.parametrize("source", ["search", "goals"])
@pytest.mark.parametrize("late", ["empty_sunday", "no_tuesday"])
def test_day_that_the_source_still_owes_holds_the_week_until_friday(db, cid, source, late):
    """В среду сервис ответил, но воскресенье еще не отдал (или день пропустил сбор): готовый отчет не пересобирается,
    и число источника за всю неделю пропало бы навсегда. Ждем следующего сбора, крайний срок пятница."""
    owed = date(2026, 12, 27) if late == "empty_sunday" else date(2026, 12, 22)
    for key, value in (("search", SEARCH), ("goals", goals(50))):
        seed(db, cid, key, date(2026, 12, 7), date(2026, 12, 27),
             lambda i, k=key, v=value: None if k == source and date(2026, 12, 7) + timedelta(days=i) == owed else v,
             skip={owed} if key == source and late == "no_tuesday" else ())
    assert action(db, cid) == ("wait", "sources_incomplete")
    assert action(db, cid, date(2027, 1, 1)) == ("build", "partial")
    db.execute(text("DELETE FROM site_metric_history WHERE source = :s AND day = :d"), {"s": source, "d": owed})
    seed(db, cid, source, owed, owed, lambda i: SEARCH if source == "search" else goals(50))
    assert action(db, cid, date(2026, 12, 31)) == ("build", "ok")


@pytest.mark.parametrize("hour, want", [(0, "wait"), (7, "wait"), (8, "build")])
def test_incomplete_week_is_built_on_friday_after_the_last_collection(db, cid, monkeypatch, hour, want):
    seed(db, cid, "search", date(2026, 12, 7), date(2026, 12, 26), lambda i: SEARCH)
    friday = date(2027, 1, 1)
    monkeypatch.setattr(wr, "_moment", lambda: datetime(2027, 1, 1, hour, 5, tzinfo=sh.MSK))
    assert action(db, cid, friday)[0] == want
    waits, promised = wr.status_of(db, cid, friday), wr.expected(db, cid, friday)  # экран говорит то же, что план
    if want == "wait":
        assert (waits["report"], waits["reason"]) == ("waiting", "sources_incomplete")
        assert promised["ready_on"] == "2027-01-01"
    else:
        assert waits["report"] == "error" and promised is None
    monkeypatch.setattr(wr, "_moment", lambda: datetime(2027, 1, 2, 0, 5, tzinfo=sh.MSK))
    assert action(db, cid, friday)[0] == "build"  # час считается только у сегодняшней пятницы
    assert action(db, cid, friday + timedelta(days=1)) == ("build", "partial")  # опоздавшую неделю больше не держим


def test_source_without_a_number_for_the_whole_week_does_not_hold_it(db, cid):
    seed(db, cid, "search", date(2026, 12, 7), date(2026, 12, 27), lambda i: SEARCH)
    seed(db, cid, "goals", date(2026, 12, 7), date(2026, 12, 27), lambda i: goals(5) if i < 3 else None)
    assert action(db, cid) == ("build", "ok")


def test_failed_first_collection_of_visit_sources_holds_the_week(db, full):
    def state(subject, status):
        db.execute(text("DELETE FROM site_traffic_state"))
        db.add(SiteTrafficState(client_id=full, subject=subject, status=status, attempted_at=NOW,
                                error="yandex_unavailable" if status == "error" else None))
        db.commit()

    state(str(COUNTER), "error")
    assert action(db, full) == ("wait", "sources_incomplete")
    state("999", "error")  # сбой был у прежнего счетчика
    assert action(db, full) == ("build", "ok")
    state(str(COUNTER), "ok")
    assert action(db, full) == ("build", "ok")


def test_visit_sources_of_disconnected_metrika_do_not_hold_the_week(db, full):
    put_traffic(db, full, date(2026, 12, 7), date(2026, 12, 20))
    assert action(db, full) == ("wait", "sources_incomplete")
    db.execute(text("UPDATE site SET metrika_counter_id = NULL WHERE client_id = :c"), {"c": full})
    db.commit()
    assert action(db, full) == ("build", "ok")


def test_missed_weeks_are_built_late_and_older_ones_become_stubs_with_one_alert(db, full, monkeypatch):
    seed(db, full, "search", date(2026, 11, 2), date(2026, 12, 6), lambda i: SEARCH)
    seed(db, full, "goals", date(2026, 11, 2), date(2026, 12, 6), lambda i: goals(50))
    db.execute(text("UPDATE site_metric_history SET fetched_at = '2026-10-01 00:00+00'"))
    db.commit()
    monkeypatch.setattr(wr, "SINCE", date(2026, 10, 5))  # функция включена давно: 12 недель, 4 свежие собираются, остальные заглушки
    alerts = []
    counts = wr.run(session_factory(), notify=alerts.append, today=date(2026, 12, 30))
    assert counts["built"] == 4 and counts["built_late"] == 3 and counts["built_in_time"] == 1
    assert counts["stubs"] == 8  # недели с 5 октября по 23 ноября
    stubs = db.scalars(select(WeeklyReportPart).where(WeeklyReportPart.status == "skipped")).all()
    assert len(stubs) == counts["stubs"] and all(s.part == "header" and s.body["reason"] == "missed" for s in stubs)
    assert len(alerts) == 1  # одно оповещение на запуск, с сайтом и числом, без названий и значений
    site = alert_sites.site_names(db, [full])[full]
    assert "\n%s\n- Пропущено недель: 8.\n" % site in alerts[0] and "/admin/clients/%s" % full in alerts[0]
    assert "Клиент 1" not in alerts[0]
    late = parts_of(db, full, W_1)
    assert all(r.late for r in late.values()) and not any(r.late for r in parts_of(db, full).values())
    again = wr.run(session_factory(), notify=lambda t: pytest.fail("повторного оповещения нет"),
                   today=date(2026, 12, 30))
    assert again["built"] == 0 and again["stubs"] == 0  # идемпотентность


def test_expected_names_the_week_and_the_day(db, cid):
    """Подключили в середине недели: за прошлую неделю отчета не будет, экран называет первую полную и ее среду."""
    assert wr.expected(db, cid, date(2026, 12, 24)) is None  # данных нет: обещать нечего
    seed(db, cid, "search", date(2026, 12, 1), date(2026, 12, 23), lambda i: SEARCH,
         fetched=datetime(2026, 12, 18, 5, tzinfo=UTC))
    first = {"week_start": "2026-12-21", "week_end": "2026-12-27", "first": True, "ready_on": "2026-12-30"}
    assert wr.status_of(db, cid, date(2026, 12, 24))["report"] == "waiting"
    assert wr.expected(db, cid, date(2026, 12, 24)) == wr.expected(db, cid, date(2026, 12, 30)) == first
    assert wr.expected(db, cid, date(2026, 12, 31)) == first | {"ready_on": "2027-01-01"}  # среда прошла: до пятницы
    assert wr.expected(db, cid, date(2027, 1, 1)) is None  # срок вышел: это сбой, а не ожидание
    assert wr.expected(db, cid, date(2027, 1, 4)) == {"week_start": "2026-12-28", "week_end": "2027-01-03",
                                                      "first": False, "ready_on": "2027-01-06"}


def test_status_of_reports_each_state(db, full):
    assert wr.status_of(db, full, date(2026, 12, 28)) == {"week": "2026-12-21", "report": "waiting", "code": None,
                                                         "reason": "no_data_yet", "built": None}
    db.execute(text("DELETE FROM site_metric_history WHERE source = 'goals' AND day = '2026-12-27'"))
    db.commit()
    assert wr.status_of(db, full, date(2026, 12, 30))["reason"] == "sources_incomplete"
    assert wr.status_of(db, full, date(2027, 1, 1))["report"] == "error"  # после пятницы отчета нет: так быть не должно
    build(full)
    got = wr.status_of(db, full, date(2026, 12, 30))
    assert got["report"] == "partial" and got["code"] in (1, 2) and got["week"] == "2026-12-21"
    build(full, W_1, late=True)
    assert wr.status_of(db, full, date(2026, 12, 30))["report"] == "partial"


@pytest.mark.parametrize("shows,status,reason", [(0, "ok", None), (100, "partial", "no_numbers")])
def test_no_position_is_a_gap_only_when_there_were_shows(db, cid, shows, status, reason):
    """Показов за неделю не было: позиции не существует, неделя собрана целиком."""
    seed(db, cid, "search", W_1, date(2026, 12, 27),
         lambda i: {"impressions": shows, "clicks": 0, "avg_position": None})
    build(cid)
    parts = parts_of(db, cid)
    (src,) = [s for s in parts["summary_yandex"].body["sources"] if s["key"] == "search"]
    assert (src["status"], src["reason"], src["week"]["values"]["impressions"]) == (status, reason, shows * 7)
    assert ("search" in parts["notes"].body["incomplete_sources"]) is (status == "partial")


@pytest.mark.parametrize("people,skip,shown", [(4, (), 28), (0, (), None), (11, (), None), (4, ("2026-12-23",), None)])
def test_people_visits_come_from_sources_when_a_day_lacks_them(db, cid, people, skip, shown):
    """Метрика не дала визиты без роботов за один день: число недели из источников визитов (тот же фильтр), если они
    собраны за все дни и не больше всех визитов (10 в день). Прошлая неделя: дни без чисел, сравнения нет."""
    seed(db, cid, "goals", W0, date(2026, 12, 27),
         lambda i: dict(goals(10), visits_no_robots=None if i == 2 else 4))
    put_traffic(db, cid, W_1, date(2026, 12, 27), {"direct": people})
    db.add(SiteTrafficDay(client_id=make_client(db, 7, counter=COUNTER), subject=str(COUNTER), day=W0, bucket="total",
                          system="", visits=9, leads=None, leads_set=None, fetched_at=FIRST_SEEN))
    for day in skip:
        db.execute(text("DELETE FROM site_traffic_day WHERE day = :d AND client_id = :c"), {"d": day, "c": cid})
    db.commit()
    build(cid)
    parts = parts_of(db, cid)
    (src,) = [s for s in parts["summary_yandex"].body["sources"] if s["key"] == "goals"]
    got = src["changes"]["visits_no_robots"]
    assert (src["week"]["values"]["visits_no_robots"], got["now"], got["before"]) == (shown, shown, None)
    assert src["status"] == ("ok" if shown is not None else "partial")
    assert ("goals" in parts["notes"].body["incomplete_sources"]) is (shown is None)


def test_people_visits_of_the_previous_week_come_from_sources_too(db, cid):
    seed(db, cid, "goals", W_1, date(2026, 12, 27), lambda i: dict(goals(10), visits_no_robots=None if i == 2 else 4))
    put_traffic(db, cid, W_1, date(2026, 12, 27), {"direct": 5})
    build(cid)
    (src,) = [s for s in parts_of(db, cid)["summary_yandex"].body["sources"] if s["key"] == "goals"]
    got = src["changes"]["visits_no_robots"]
    assert (got["now"], got["before"]) == (28, 35)  # у этой недели число свое, у прошлой из источников


def test_people_visits_of_the_day_reports_are_kept(db, full):
    put_traffic(db, full, W_1, date(2026, 12, 27), {"direct": 3})
    build(full)
    (src,) = [s for s in parts_of(db, full)["summary_yandex"].body["sources"] if s["key"] == "goals"]
    assert src["week"]["values"]["visits_no_robots"] == 350


@pytest.mark.parametrize("day_leads,before,now_leads,shown", [
    (lambda i: 1, 0, 9, (9, 0)),  # цель считала обе недели: ноль прошлой недели измерен
    (lambda i: None if i < 7 else 1, 0, 9, (9, None)),  # на прошлой неделе цели не было: роста с нуля нет
    (lambda i: None if i < 7 else 0, 0, 0, (0, None)),  # тихая неделя с целью: ноль измерен
    (lambda i: None if i < 10 else 0, 0, 0, (None, None)),  # цель появилась в середине недели и молчит: не ноль
    (lambda i: None if i < 10 else 1, 0, 9, (9, None)),  # но настоящие заявки недели видны
])
def test_visit_sources_do_not_show_growth_from_days_without_the_goal(db, cid, day_leads, before, now_leads, shown):
    fp = lead_goals.fingerprint([7])
    db.execute(text("UPDATE site SET lead_goal_ids = '[7]', lead_goals_counter = :c"), {"c": COUNTER})
    first = date(2026, 12, 14)
    seed(db, cid, "goals", first, date(2026, 12, 27),
         lambda i: dict(goals(10), leads=day_leads(i), leads_set=None if day_leads(i) is None else fp))
    put_traffic(db, cid, first, date(2026, 12, 27))
    db.execute(text("UPDATE site_traffic_day SET leads = 0, leads_set = :f"), {"f": fp})
    for day, data in ((date(2026, 12, 18), "{}"), (date(2026, 12, 25), "[1]"),  # день без чисел, порча, день без визитов
                      (date(2026, 12, 26), '{"visits": 0, "visits_no_robots": 0, "leads": null, "leads_set": null}')):
        db.execute(text("UPDATE site_metric_history SET data = CAST(:v AS jsonb) WHERE day = :d"), {"v": data, "d": day})
    for day, leads in ((date(2026, 12, 15), before), (date(2026, 12, 26), now_leads)):
        db.execute(text("UPDATE site_traffic_day SET leads = :n WHERE day = :d AND bucket IN ('total', 'direct')"),
                   {"n": leads, "d": day})
    db.commit()
    got = wr._traffic_numbers(wr.Ctx(db, cid, W0, date(2026, 12, 30), NOW, False))
    total = got["total"]
    assert (total["leads"], total["previous"]["leads"]) == shown
    assert total["visits"] == total["previous"]["visits"] == 70  # визиты от этого не меняются
    assert got["leads"] == ("no_data" if shown[0] is None else "ok")


@pytest.mark.parametrize("lead,days,previous", [
    ("2026-12-05", True, 0), ("2026-12-14", True, 1), ("2026-12-15", True, 1), ("2026-12-21", True, None), ("2026-12-21", False, 0)])
def test_visit_sources_compare_leads_when_the_goal_is_known_to_be_older(db, cid, lead, days, previous):
    """Заявки по дням глубже 14 дней не дочитываются, но в разрезах есть заявка не позже начала прошлой недели: цель
    считала; настоящие заявки прошлой недели видны и так. Чисел Метрики по дням нет совсем: судить по ним нельзя."""
    fp = lead_goals.fingerprint([7])
    db.execute(text("UPDATE site SET lead_goal_ids = '[7]', lead_goals_counter = :c"), {"c": COUNTER})
    if days:
        seed(db, cid, "goals", W_1, date(2026, 12, 27), lambda i: goals(10))
    put_traffic(db, cid, date(2026, 12, 1), date(2026, 12, 27))
    db.execute(text("UPDATE site_traffic_day SET leads = 0, leads_set = :f"), {"f": fp})
    db.execute(text("UPDATE site_traffic_day SET leads = 1 WHERE day = :d AND bucket = 'total'"), {"d": lead})
    db.commit()
    total = wr._traffic_numbers(wr.Ctx(db, cid, W0, date(2026, 12, 30), NOW, False))["total"]
    assert (total["leads"], total["previous"]["leads"]) == (1 if lead >= "2026-12-21" else 0, previous)


def test_visit_sources_without_chosen_goals_say_so(db, cid):
    seed(db, cid, "goals", W_1, date(2026, 12, 27), lambda i: goals(10))
    put_traffic(db, cid, W_1, date(2026, 12, 27))
    got = wr._traffic_numbers(wr.Ctx(db, cid, W0, date(2026, 12, 30), NOW, False))
    assert (got["leads"], got["total"]["leads"], got["total"]["visits"]) == ("not_chosen", None, 70)


@pytest.mark.parametrize("auto,now_set,previous", [(True, False, 0), (False, False, None), (False, True, 0)])
@pytest.mark.parametrize("gap", [False, True])
def test_zero_of_previous_goal_set_counts_only_for_the_server(db, cid, auto, now_set, previous, gap):
    """Дни прошлой недели посчитаны по прежнему набору. Набор брал сервер: ноль честный. Набор сменил человек: новая цель
    могла появиться вчера, с нулем не сравниваем. Пропущенный день Метрики ответа не меняет."""
    fp = lead_goals.fingerprint([7, 8])
    db.execute(text("UPDATE site SET lead_goal_ids = '[7, 8]', lead_goals_counter = :c, lead_goals_auto = :a"),
               {"c": COUNTER, "a": str(fp) if auto else None})
    old = fp if now_set else lead_goals.fingerprint([7])
    seed(db, cid, "goals", W_1, date(2026, 12, 27), lambda i: dict(goals(10), leads=0, leads_set=old),
         skip=(date(2026, 12, 16),) if gap else ())
    put_traffic(db, cid, W_1, date(2026, 12, 27))
    db.execute(text("UPDATE site_traffic_day SET leads = 0, leads_set = :f"), {"f": fp})
    db.execute(text("UPDATE site_traffic_day SET leads = 9 WHERE day = '2026-12-25' AND bucket = 'total'"))
    db.commit()
    total = wr._traffic_numbers(wr.Ctx(db, cid, W0, date(2026, 12, 30), NOW, False))["total"]
    assert (total["leads"], total["previous"]["leads"]) == (9, previous)
