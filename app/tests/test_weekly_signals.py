"""Сигналы недельного отчета, версия 1 (Issue #720, B5.9, docs/WEEKLY-REPORT.md, раздел 5, решение 786).
Внешние сервисы не вызываются: числа кладутся в таблицы как их кладут сборщики."""
import json
import uuid
from datetime import UTC, date, datetime, time, timedelta

import pytest
from helpers import ORIGIN
from sqlalchemy import delete, func, select, text
from test_support_mode import go as support_go
from test_support_mode import setup_two
from test_weekly_report import (  # noqa: F401  (фикстуры и помощники)
    COUNTER,
    HOST,
    NOW,
    SEARCH,
    W0,
    W_1,
    build,
    cid,
    clock,
    full,
    goals,
    parts_of,
    seed,
)
from test_weekly_report_api import GSC, add_published, connect_google

from echo_api import article_results as ar
from echo_api import connections as conns
from echo_api import crypto, numbers_summary
from echo_api import site_health as sh
from echo_api import strategy as st
from echo_api import weekly_report as wr
from echo_api import weekly_signals as wsig
from echo_api.database import session_factory
from echo_api.models import (
    ArticleResult,
    ArticleSearchDay,
    Client,
    Publication,
    Site,
    SiteMetric,
    SiteMetricHistory,
    WeeklySignal,
    WmQuery,
    YandexQaDay,
)

H = {"Origin": ORIGIN}
TODAY = date(2026, 12, 30)


@pytest.fixture(autouse=True)
def health_clock(monkeypatch):
    monkeypatch.setattr(sh, "now", lambda: NOW)  # свежесть источников «Здоровья сайта» считается от среды 30.12


def subject_of(db, cid, key):
    site = db.scalar(select(Site).where(Site.client_id == cid))
    return sh.norm_subject(sh.subject_of(key, site))


def fresh(db, cid, source, data, period=(date(2026, 12, 14), date(2026, 12, 27))):
    """Свежая запись источника в «Здоровье сайта» (статус ok): без нее empty_days не считает источник живым."""
    stamp = NOW - timedelta(hours=3)
    db.add(SiteMetric(client_id=cid, source=source, subject=subject_of(db, cid, source), status="ok", data=data,
                      period_from=datetime.combine(period[0], time(0, 0), tzinfo=UTC),
                      period_to=datetime.combine(period[1], time(0, 0), tzinfo=UTC), fetched_at=stamp,
                      attempted_at=stamp))
    db.commit()


def fresh_both(db, cid):
    fresh(db, cid, "search", SEARCH)
    fresh(db, cid, "goals", goals(50))


def rows_of(db, cid, week=W0, **where):
    db.expire_all()
    q = select(WeeklySignal).where(WeeklySignal.client_id == cid, WeeklySignal.week_start == week)
    for k, v in where.items():
        q = q.where(getattr(WeeklySignal, k) == v)
    return db.scalars(q.order_by(WeeklySignal.rule, WeeklySignal.system, WeeklySignal.place)).all()


def record(db, cid, rule, system, week=W0, google=False):
    part = parts_of(db, cid, week)["signals_google" if google else "signals"]
    return next(r for r in part.body["rules"] if r["rule"] == rule and r["system"] == system)


def week_sums(total, days=7):
    """Дни недели с суммой total (остаток в первый день): числа недели без дробей."""
    each, rest = divmod(total, days)
    return [each + (rest if i == 0 else 0) for i in range(days)]


def seed_clicks(db, cid, prev_total, now_total, key="search", subject=None, impressions=1000, position=5.0):
    """Клики по дням: прошлая неделя 14-20 декабря и неделя отчета 21-27 декабря с заданными суммами."""
    values = week_sums(prev_total) + week_sums(now_total)
    seed(db, cid, key, date(2026, 12, 14), date(2026, 12, 27), lambda i: {
        "impressions": impressions, "clicks": values[i], "avg_position": position}, subject=subject)


def pub_state(db, cid, pid, state):
    db.add(ArticleResult(publication_id=pid, source="yandex_index", span="index", client_id=cid, subject=HOST,
                         status="ok", state=state, fetched_at=NOW, attempted_at=NOW))
    db.commit()


def final_window(db, cid, monkeypatch, first=date(2026, 11, 30), last=date(2026, 12, 27), age=10):
    """Мониторинг запросов Яндекса включен, каждый день окна прочитан окончательно."""
    monkeypatch.setattr(ar, "FINAL_DAYS", 4)
    for i in range((last - first).days + 1):
        db.add(YandexQaDay(client_id=cid, day=first + timedelta(days=i), subject=HOST, read_at=NOW, read_age=age,
                           impressions=0, clicks=0))
    db.commit()


def cover(db, cid, first=date(2026, 11, 30), last=date(2026, 12, 27)):
    """Каждая вышедшая статья клиента участвовала в чтении каждого дня окна: строка дня с нулями, где строки еще нет
    (так пишет record_search; нет строки = вне охвата, #863)."""
    have = set(db.execute(select(ArticleSearchDay.publication_id, ArticleSearchDay.day).where(
        ArticleSearchDay.client_id == cid)).all())
    for pid in db.scalars(select(Publication.id).where(Publication.client_id == cid,
                                                       Publication.status == "published")):
        for i in range((last - first).days + 1):
            day = first + timedelta(days=i)
            if (pid, day) not in have:
                db.add(ArticleSearchDay(publication_id=pid, day=day, client_id=cid, subject=HOST, impressions=0,
                                        clicks=0, position=None, read_at=NOW))
    db.commit()


def shows(db, cid, pid, impressions, clicks, position, day=date(2026, 12, 20)):
    db.add(ArticleSearchDay(publication_id=pid, day=day, client_id=cid, subject=HOST, impressions=impressions,
                            clicks=clicks, position=position, read_at=NOW))
    db.commit()


def subjects(db, cid, rule, system="yandex"):
    return {r.subject for r in rows_of(db, cid, rule=rule, system=system)}


# ---- «не считалось», а не «сигналов нет» -------------------------------------------------------------------------

def test_rule_without_data_says_not_counted_and_writes_no_findings(db, full):
    build(full)
    assert rows_of(db, full) == []
    parts = parts_of(db, full)
    assert parts["signals"].status in ("partial", "ok") and parts["signals_google"].google is True
    for rule, reason in (("yandex_not_in_search", "no_articles"), ("site_problems", "no_fresh_point")):
        rec = record(db, full, rule, "yandex")
        assert rec["status"] == "not_counted" and rec["reason"] == reason
    for rule in ("near_top", "low_ctr", "no_impressions"):
        assert record(db, full, rule, "yandex")["reason"] == "monitoring_not_enabled"
        assert record(db, full, rule, "google", google=True)["reason"] == "google_window_not_collected"
    # правила, у которых данные есть, считаются: source_stale всегда проверяет статусы «Здоровья сайта»
    assert record(db, full, "source_stale", "yandex")["status"] == "counted"
    view = wr.week_view(db, full, W0)["signals"]
    assert view["status"] == "partial" and view["items"] == []
    assert [r["reason"] for r in view["rules"] if r["status"] == "not_counted" and not r["reason_text"]] == []
    assert all(r["rule"] != "site_problems" for r in view["rules"])  # правило команды клиенту не показывается
    assert any(r["rule"] == "site_problems" for r in wr.week_view(db, full, W0, team=True)["signals"]["rules"])


def test_old_week_without_signals_part_is_not_available(db, full):
    build(full)
    db.execute(text("DELETE FROM weekly_report_part WHERE part IN ('signals', 'signals_google')"))
    db.commit()
    assert wr.week_view(db, full, W0)["signals"] == {"status": "not_available", "reason": "signals_not_built_yet",
                                                      "items": [], "rules": [], "google_counts": []}
    assert wr.list_weeks(db, full, today=TODAY)["weeks"][0]["signals_new"] is None


# ---- yandex_not_in_search ---------------------------------------------------------------------------------------

def test_not_in_search_fires_after_14_days_and_not_at_14(db, full):
    edge = add_published(db, full, "edge", date(2026, 12, 13))  # на воскресенье 27.12 ровно 14 дней
    over = add_published(db, full, "over", date(2026, 12, 12))  # 15 дней
    ok = add_published(db, full, "ok", date(2026, 12, 1))
    unchecked = add_published(db, full, "unchecked", date(2026, 12, 2))
    gone = add_published(db, full, "gone", date(2026, 12, 3), withdrawn=True)
    for pid in (edge, over, gone):
        pub_state(db, full, pid, "not_in_search")
    pub_state(db, full, ok, "in_search")
    build(full)
    found = rows_of(db, full, rule="yandex_not_in_search")
    assert [r.subject for r in found] == [str(over)]
    one = found[0]
    assert one.system == "yandex" and one.audience == "client" and one.subject_kind == "article" and one.place == 1
    assert one.numbers["days_since_publish"] == 15 and one.numbers["wording"] == "not_found_in_sample"
    assert one.refs[0]["table"] == "article_result" and one.score == 15
    rec = record(db, full, "yandex_not_in_search", "yandex")
    assert rec["status"] == "counted" and rec["skipped"] == [
        {"subject": "articles", "reason": "articles_without_index_state", "count": 1}]
    assert str(unchecked) not in json.dumps([r.numbers for r in found])  # нет состояния = не «не в поиске»


def test_no_check_at_all_is_not_counted_not_zero(db, full):
    add_published(db, full, "a", date(2026, 12, 1))
    build(full)
    assert record(db, full, "yandex_not_in_search", "yandex")["reason"] == "index_not_checked"


# ---- site_problems, source_stale ---------------------------------------------------------------------------------

def put_diagnostics(db, cid, day, **counts):
    data = {"problems_fatal": 0, "problems_critical": 0, "problems_possible": 0, "problems_recommendation": 0}
    data.update(counts)
    db.add(SiteMetricHistory(client_id=cid, source="diagnostics", subject=subject_of(db, cid, "diagnostics"), day=day,
                             grain="snapshot", origin="observed", data=data, fetched_at=NOW))
    db.commit()


def test_site_problems_counts_by_severity_for_team_and_old_point_is_not_used(db, full):
    put_diagnostics(db, full, date(2026, 12, 20), problems_fatal=1, problems_possible=2)
    put_diagnostics(db, full, date(2026, 12, 24), problems_fatal=2, problems_critical=0, problems_possible=3)
    build(full)
    found = {r.subject: r for r in rows_of(db, full, rule="site_problems")}
    assert set(found) == {"fatal", "possible"} and all(r.audience == "team" for r in found.values())
    assert found["fatal"].numbers["count"] == 2 and found["fatal"].numbers["previous_count"] == 1
    assert found["fatal"].score == 200 and found["possible"].score == 3
    assert found["fatal"].numbers["day"] == "2026-12-24"
    # точка старше 3 дней до воскресенья не годится: «не считалось»
    build(full, W_1, late=True)
    assert record(db, full, "site_problems", "yandex", W_1)["reason"] == "no_fresh_point" or \
        rows_of(db, full, W_1, rule="site_problems")  # на 20.12 точка есть: сигнал считался
    assert [r.subject for r in rows_of(db, full, W_1, rule="site_problems")] == ["fatal", "possible"]
    put_diagnostics(db, full, date(2026, 12, 1), problems_fatal=1)
    cur = wr.week_view(db, full, W0)["signals"]
    assert all(i["rule"] != "site_problems" for i in cur["items"])  # клиент team-находки не видит


def test_source_stale_audience_error_is_team_and_action_required_is_client(db, full):
    assert sh.record_error(db, full, "search", HOST, "yandex_unavailable")
    db.execute(text("UPDATE connection SET status = 'needs_action', reason = 'api_rejected' "
                    "WHERE client_id = :c AND provider = 'yandex'"), {"c": full})
    db.commit()
    build(full)
    found = {(r.system, r.subject): r for r in rows_of(db, full, rule="source_stale")}
    assert ("yandex", "connection") in found and found[("yandex", "connection")].audience == "client"
    assert found[("yandex", "connection")].numbers["status"] == "action_required"
    assert all(r.subject_kind == "source" and r.numbers["as_of"] == "2026-12-30" for r in found.values())
    assert all(k[0] != "google" for k in found)


# ---- empty_days -------------------------------------------------------------------------------------------------

def search_days(db, cid, empty):
    """Яндекс по дням: 7-29 декабря с числами, дни из empty проверены и пусты (нет показов и кликов)."""
    seed(db, cid, "search", date(2026, 12, 7), date(2026, 12, 29),
         lambda i: None if date(2026, 12, 7) + timedelta(days=i) in empty else SEARCH)
    seed(db, cid, "goals", date(2026, 12, 7), date(2026, 12, 29), lambda i: goals(50))
    fresh_both(db, cid)


def test_empty_days_two_in_a_row_fires_one_or_split_does_not(db, cid):
    search_days(db, cid, {date(2026, 12, 22), date(2026, 12, 23)})
    build(cid)
    found = rows_of(db, cid, rule="empty_days")
    assert [(r.subject, r.audience) for r in found] == [("search", "client")]
    assert found[0].numbers["longest_run"] == 2 and found[0].numbers["empty_days"] == ["2026-12-22", "2026-12-23"]
    assert found[0].numbers["previous_week"] == 70 and found[0].score == 2
    assert record(db, cid, "empty_days", "yandex")["status"] == "counted"


def test_empty_days_counts_zero_days_written_by_decision_805(db, cid):
    """Решение 805: тихий день внутри истории записан нулем сервиса, а не пустым. Провал посреди недели (два дня подряд
    без кликов при прошлой неделе не ниже порога) сигнал все равно ловит."""
    zero = {"impressions": 0, "clicks": 0, "avg_position": None}
    seed(db, cid, "search", date(2026, 12, 7), date(2026, 12, 29),
         lambda i: zero if date(2026, 12, 7) + timedelta(days=i) in (date(2026, 12, 22), date(2026, 12, 23)) else SEARCH)
    seed(db, cid, "goals", date(2026, 12, 7), date(2026, 12, 29), lambda i: goals(50))
    fresh_both(db, cid)
    build(cid)
    found = rows_of(db, cid, rule="empty_days")
    assert [r.subject for r in found] == ["search"]
    assert found[0].numbers["empty_days"] == ["2026-12-22", "2026-12-23"]


def test_empty_days_ignores_days_with_impressions_but_no_clicks(db, cid):
    """Приемка PR 805, С3: выходные малого сайта с показами и без кликов это настоящие числа сервиса, не пустые дни."""
    no_clicks = {"impressions": 100, "clicks": 0, "avg_position": 6.0}
    seed(db, cid, "search", date(2026, 12, 7), date(2026, 12, 29),
         lambda i: no_clicks if date(2026, 12, 7) + timedelta(days=i) in (date(2026, 12, 22), date(2026, 12, 23))
         else SEARCH)
    seed(db, cid, "goals", date(2026, 12, 7), date(2026, 12, 29), lambda i: goals(50))
    fresh_both(db, cid)
    build(cid)
    assert rows_of(db, cid, rule="empty_days") == []


@pytest.mark.parametrize("empty", [{date(2026, 12, 22)}, {date(2026, 12, 22), date(2026, 12, 24)}])
def test_empty_days_one_day_or_not_consecutive_is_counted_without_finding(db, cid, empty):
    search_days(db, cid, empty)
    build(cid)
    assert rows_of(db, cid, rule="empty_days") == []
    assert record(db, cid, "empty_days", "yandex")["status"] == "counted"


def test_empty_days_needs_previous_week_at_min_base_and_a_fresh_source(db, cid):
    # прошлая неделя 19 кликов: порог малой выборки 20, сигнал не нужен (у малого сайта пустые дни обычны)
    prev = [3, 3, 3, 3, 3, 2, 2]  # 19 кликов за 14-20 декабря
    seed(db, cid, "search", date(2026, 12, 7), date(2026, 12, 29), lambda i: (
        {"impressions": 100, "clicks": 0, "avg_position": 5.0} if i < 7 else
        {"impressions": 100, "clicks": prev[i - 7], "avg_position": 5.0} if i < 14 else
        None if 14 <= i < 16 else SEARCH))
    fresh(db, cid, "search", SEARCH)
    build(cid)
    assert rows_of(db, cid, rule="empty_days") == []
    assert {"subject": "search", "reason": "small_base"} in record(db, cid, "empty_days", "yandex")["skipped"]


def test_empty_days_with_stale_source_is_not_counted(db, cid):
    search_days(db, cid, {date(2026, 12, 22), date(2026, 12, 23)})
    db.execute(text("DELETE FROM site_metric WHERE source IN ('search', 'goals')"))
    db.commit()  # источник не собран свежо: падение до нуля не отличить от сбоя сбора
    build(cid)
    assert rows_of(db, cid, rule="empty_days") == []
    rec = record(db, cid, "empty_days", "yandex")
    assert rec["status"] == "not_counted" and rec["reason"] == "source_not_fresh"


# ---- site_drop --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("prev,now_total,fires", [(100, 70, True), (100, 71, False), (20, 14, True), (20, 15, False),
                                                   (19, 0, False), (100, 100, False), (100, 180, False)])
def test_site_drop_boundary_30_percent_with_min_base_20(db, cid, prev, now_total, fires):
    seed_clicks(db, cid, prev, now_total)
    seed(db, cid, "goals", date(2026, 12, 14), date(2026, 12, 27), lambda i: goals(50))
    build(cid)
    found = rows_of(db, cid, rule="site_drop")
    assert bool(found) is fires
    rec = record(db, cid, "site_drop", "yandex")
    assert rec["status"] == "counted"  # недели сравнимы: правило считалось и без находки
    if fires:
        assert (found[0].numbers["metric"], found[0].numbers["now"], found[0].numbers["before"]) == (
            "clicks", now_total, prev)
        assert found[0].score == prev - now_total and found[0].audience == "client"
    if prev == 19:
        assert {"subject": "search", "reason": "small_base"} in rec["skipped"]


def test_site_drop_is_not_counted_when_week_has_no_full_numbers(db, cid):
    seed_clicks(db, cid, 100, 70)
    seed(db, cid, "goals", date(2026, 12, 14), date(2026, 12, 27), lambda i: goals(50), skip={date(2026, 12, 24)})
    build(cid)
    rec = record(db, cid, "site_drop", "yandex")
    assert rec["status"] == "counted" and {"subject": "goals", "reason": "days_incomplete"} in rec["skipped"]
    assert [r.subject for r in rows_of(db, cid, rule="site_drop")] == ["search"]


# ---- near_top, low_ctr, no_impressions: статьи Яндекса ----------------------------------------------------------

CASES = [  # slug, показы, клики, позиция: near_top и low_ctr на границах порога
    ("top8", 20, 1, 8.0), ("top79", 100, 50, 7.9), ("top20", 20, 1, 20.0), ("top201", 100, 5, 20.1),
    ("s19", 19, 0, 12.0), ("low10", 50, 0, 10.0), ("ctr2", 50, 1, 9.0), ("pos101", 100, 0, 10.1),
    ("s49", 49, 0, 5.0), ("ctr199", 100, 1, 5.0)]


def test_article_rules_fire_on_the_threshold_and_not_next_to_it(db, full, monkeypatch):
    final_window(db, full, monkeypatch)
    ids = {}
    for slug, impressions, clicks, pos in CASES:
        ids[slug] = add_published(db, full, slug, date(2026, 10, 1))
        shows(db, full, ids[slug], impressions, clicks, pos)
    young = add_published(db, full, "young", date(2026, 12, 20))
    shows(db, full, young, 100, 0, 9.0)
    cover(db, full)
    build(full)
    by_slug = {str(v): k for k, v in ids.items()}
    near = {by_slug[s] for s in subjects(db, full, "near_top")}
    low = {by_slug[s] for s in subjects(db, full, "low_ctr")}
    assert near == {"top8", "top20", "low10", "ctr2", "pos101"}
    assert low == {"low10", "ctr199"}  # CTR ровно 2% не ниже порога
    assert str(young) not in subjects(db, full, "near_top") | subjects(db, full, "low_ctr")  # статья младше 28 дней
    rec = record(db, full, "near_top", "yandex")
    assert rec["status"] == "counted" and {"subject": "articles", "reason": "too_young", "count": 1} in rec["skipped"]
    top = rows_of(db, full, rule="near_top")[0]
    assert top.score == max(r.score for r in rows_of(db, full, rule="near_top"))
    assert top.refs[0]["table"] == "article_search_day" and top.numbers["window_days"] == 28


def test_no_impressions_needs_28_days_and_fully_read_window_and_missing_row_is_zero_only_then(db, full, monkeypatch):
    final_window(db, full, monkeypatch)
    old = add_published(db, full, "old", date(2026, 10, 1))
    edge = add_published(db, full, "edge", date(2026, 11, 29))  # на 27.12 ровно 28 дней
    near = add_published(db, full, "near", date(2026, 11, 30))  # 27 дней
    shown = add_published(db, full, "shown", date(2026, 10, 2))
    shows(db, full, shown, 1, 0, 30.0)
    cover(db, full)
    build(full)
    assert subjects(db, full, "no_impressions") == {str(old), str(edge)}
    assert str(near) not in subjects(db, full, "no_impressions")
    assert rows_of(db, full, rule="no_impressions")[0].numbers["impressions"] == 0


def test_201st_article_outside_the_read_is_not_counted_as_no_impressions(db, full, monkeypatch):
    """Исследование article-pilot-20261218, раздел 11 (#863): 201 статья, в чтениях участвовали только 200 новых
    (как при прежнем потолке MAX_PAGES). Самая старая (у нее наибольший вес) не получает ложного «нет показов», а
    считается «вне охвата»; остальные 200 судятся по своим нулям."""
    final_window(db, full, monkeypatch)
    ids = [add_published(db, full, "a%03d" % i, date(2026, 6, 1) + timedelta(days=i)) for i in range(201)]
    oldest = ids[0]
    cover(db, full)
    db.execute(delete(ArticleSearchDay).where(ArticleSearchDay.publication_id == oldest))
    db.commit()
    build(full)
    assert str(oldest) not in subjects(db, full, "no_impressions")
    assert len(rows_of(db, full, rule="no_impressions")) == 10  # 200 статей с доказанными нулями, вывод урезан
    for rule in ("no_impressions", "near_top", "low_ctr"):
        rec = record(db, full, rule, "yandex")
        assert rec["status"] == "counted"
        assert {"subject": "articles", "reason": "not_covered", "count": 1} in rec["skipped"]


def test_changing_composition_needs_every_day_of_the_window(db, full, monkeypatch):
    """Состав чтений меняется: статья без строки хотя бы за один день окна (адрес появился позже, другой сайт) не
    судится, ни по нулям, ни по показам; статья без адреса и статья другого сайта строк не получают вовсе."""
    final_window(db, full, monkeypatch)
    late = add_published(db, full, "late", date(2026, 10, 1))
    shown = add_published(db, full, "shown", date(2026, 10, 2))
    whole = add_published(db, full, "whole", date(2026, 10, 3))
    cover(db, full)
    shows_day = date(2026, 12, 20)
    db.execute(delete(ArticleSearchDay).where(ArticleSearchDay.publication_id.in_([late, shown]),
                                              ArticleSearchDay.day == date(2026, 11, 30)))
    db.execute(delete(ArticleSearchDay).where(ArticleSearchDay.publication_id == shown,
                                              ArticleSearchDay.day == shows_day))
    db.commit()
    shows(db, full, shown, 100, 0, 9.0, day=shows_day)  # было бы near_top и low_ctr, но день 30.11 не покрыт
    build(full)
    assert subjects(db, full, "no_impressions") == {str(whole)}
    assert subjects(db, full, "near_top") == set() and subjects(db, full, "low_ctr") == set()
    for rule in ("no_impressions", "near_top", "low_ctr"):
        assert {"subject": "articles", "reason": "not_covered", "count": 2} in record(db, full, rule, "yandex")["skipped"]


def test_week_sum_of_article_shows_says_how_many_articles_were_outside_the_read(db, full, monkeypatch):
    final_window(db, full, monkeypatch)
    inside = add_published(db, full, "inside", date(2026, 10, 1))
    add_published(db, full, "outside", date(2026, 10, 2))
    db.execute(delete(ArticleSearchDay).where(ArticleSearchDay.client_id == full))
    db.commit()
    for i in range(7):
        shows(db, full, inside, 3, 1, 5.0, day=W0 + timedelta(days=i))
    build(full)
    body = parts_of(db, full)["articles"].body["yandex"]
    assert body == {"status": "ok", "impressions": 21, "clicks": 7, "articles": 2, "not_covered": 1,
                    "preliminary": False, "from": "2026-12-21", "to": "2026-12-27", "days": 7, "days_total": 7}


def week_read(db, cid, monkeypatch, final, age=3, shown=7, skip=(), monday=False):
    """Неделя отчета прочитана один раз, в возрасте age у воскресенья; показы сайта есть в первых shown днях. monday:
    показы есть и в понедельник после недели."""
    monkeypatch.setattr(ar, "FINAL_DAYS", final)
    pid = add_published(db, cid, "a", date(2026, 10, 1))
    for i in range(7):
        if i in skip:
            continue
        day, seen = W0 + timedelta(days=i), i < shown
        db.add(YandexQaDay(client_id=cid, day=day, subject=HOST, read_at=NOW, read_age=age + 6 - i,
                           impressions=50 if seen else 0, clicks=0))
        db.add(ArticleSearchDay(publication_id=pid, day=day, client_id=cid, subject=HOST, impressions=3 if seen else 0,
                                clicks=1 if seen else 0, position=None, read_at=NOW))
    if monday:
        db.add(YandexQaDay(client_id=cid, day=W0 + timedelta(days=7), subject=HOST, read_at=NOW, read_age=age - 1,
                           impressions=50, clicks=0))
    db.commit()
    build(cid)
    return parts_of(db, cid)["articles"].body["yandex"]


@pytest.mark.parametrize("final, preliminary", [(3, False), (8, True), (14, True)])
def test_week_is_summed_before_yandex_finishes_it(db, full, monkeypatch, final, preliminary):
    """Issue #2089: к среде воскресенью три дня. Порог 3: итог недели. Порог 8 и без порога: та же сумма с пометкой."""
    got = week_read(db, full, monkeypatch, final)
    assert (got["status"], got["impressions"], got["clicks"], got["preliminary"]) == ("ok", 21, 7, preliminary)
    assert (got["from"], got["to"], got["days"], got["days_total"]) == ("2026-12-21", "2026-12-27", 7, 7)


def test_days_yandex_has_not_sent_yet_are_not_zeros_of_the_week(db, full, monkeypatch):
    """Последние дни Яндекс отдает нулями, пока числа не готовы: сумма по последний присланный день, с датами."""
    got = week_read(db, full, monkeypatch, 8, shown=5)
    assert (got["impressions"], got["preliminary"]) == (15, True)
    assert (got["to"], got["days"], got["days_total"]) == ("2026-12-25", 5, 7)


def test_sunday_without_shows_is_a_zero_once_monday_arrived(db, full, monkeypatch):
    """Понедельник уже пришел с показами, значит воскресный ноль сайта настоящий и входит в сумму."""
    got = week_read(db, full, monkeypatch, 8, shown=6, monday=True)
    assert (got["impressions"], got["to"], got["days"], got["preliminary"]) == (18, "2026-12-27", 7, True)


def test_week_with_final_days_only_is_preliminary_until_the_weekend_arrives(db, full, monkeypatch):
    """Пришедшие дни (с понедельника по пятницу) окончательные, выходных еще нет: это не итог недели."""
    got = week_read(db, full, monkeypatch, 5, shown=5)
    assert (got["impressions"], got["to"], got["days"], got["preliminary"]) == (15, "2026-12-25", 5, True)


@pytest.mark.parametrize("options, want", [
    ({"final": 3}, "ok"), ({}, "ok:preliminary"), ({"shown": 0, "final": 14}, "no_data:days_not_final"),
    ({"skip": (2,)}, "no_data:days_missing"), ({"skip": range(7)}, "no_data:monitoring_not_enabled")])
def test_server_check_names_the_state_of_the_week_sum_without_numbers(db, full, monkeypatch, options, want):
    assert numbers_summary._report(db, full)["yandex"] == "-"  # недели еще нет
    week_read(db, full, monkeypatch, **{"final": 8, **options})
    line = next(s for s in numbers_summary.render(numbers_summary.collect(db), NOW) if "  report: " in s)
    assert " yandex=%s why=" % want in line


def test_server_check_takes_the_week_sum_of_this_client_and_week_only(db, full, monkeypatch):
    week_read(db, full, monkeypatch, 3)
    other = Client(name="Сосед", slug="neighbour")
    db.add(other)
    db.commit()
    assert numbers_summary._report_yandex(db, full, W0.isoformat()) == "ok"
    assert numbers_summary._report_yandex(db, other.id, W0.isoformat()) == "-"
    assert numbers_summary._report_yandex(db, full, (W0 - timedelta(days=7)).isoformat()) == "-"


def test_too_fresh_reads_wait_like_the_site_numbers(db, full, monkeypatch):
    assert week_read(db, full, monkeypatch, 8, age=1)["to"] == "2026-12-25"  # воскресенье и суббота моложе 3 дней


@pytest.mark.parametrize("options, reason", [
    ({"shown": 0, "final": 14}, "days_not_final"), ({"skip": (2,)}, "days_missing"), ({"skip": (0,)}, "days_missing"),
    ({"skip": range(7)}, "monitoring_not_enabled")])
def test_week_without_a_number_says_why(db, full, monkeypatch, options, reason):
    assert week_read(db, full, monkeypatch, **{"final": 8, **options}) == {"status": "no_data", "reason": reason}


def test_week_days_read_for_another_client_do_not_fill_ours(db, full, monkeypatch):
    other = Client(name="Сосед", slug="neighbour")
    db.add(other)
    db.flush()
    db.add(YandexQaDay(client_id=other.id, day=W0 + timedelta(days=2), subject=HOST, read_at=NOW, read_age=9,
                       impressions=50, clicks=0))
    assert week_read(db, full, monkeypatch, 8, skip=(2,)) == {"status": "no_data", "reason": "days_missing"}


def test_week_read_at_a_previous_site_is_not_summed(db, full, monkeypatch):
    db.execute(Site.__table__.update().where(Site.client_id == full).values(webmaster_host_id="https:new.example:443"))
    db.commit()
    assert week_read(db, full, monkeypatch, 3)["reason"] == "days_not_final"


def test_week_coverage_counts_only_articles_published_by_the_end_of_the_week(db, full, monkeypatch):
    """Приемка «сломай» PR 868: статья, вышедшая после воскресенья недели отчета (отчет строится в среду), в той
    неделе не существовала и в articles и not_covered не входит; статья последнего дня недели входит."""
    final_window(db, full, monkeypatch)
    add_published(db, full, "old", date(2026, 10, 1))
    sunday = add_published(db, full, "sunday", W0 + timedelta(days=6))
    add_published(db, full, "later", W0 + timedelta(days=8))
    cover(db, full)
    db.execute(delete(ArticleSearchDay).where(ArticleSearchDay.publication_id == sunday,
                                              ArticleSearchDay.day == W0))
    db.commit()
    build(full)
    body = parts_of(db, full)["articles"].body["yandex"]
    assert (body["articles"], body["not_covered"]) == (2, 1)


def test_window_ends_on_the_last_final_day(db, full, monkeypatch):
    """Воскресенье к среде отчета еще не окончательное (Issue #2069): окно сдвигается к последнему окончательному дню,
    в числа и в возраст статьи входят только его дни."""
    final_window(db, full, monkeypatch, first=date(2026, 11, 24), last=date(2026, 12, 21))
    for i in range(6):  # 22-27 декабря прочитаны, но не окончательно
        db.add(YandexQaDay(client_id=full, day=date(2026, 12, 22) + timedelta(days=i), subject=HOST, read_at=NOW,
                           read_age=3, impressions=900, clicks=1))
    db.commit()
    old = add_published(db, full, "old", date(2026, 10, 1))
    cover(db, full, first=date(2026, 11, 24))
    db.execute(ArticleSearchDay.__table__.update().where(
        ArticleSearchDay.publication_id == old, ArticleSearchDay.day == date(2026, 12, 23)).values(impressions=700))
    db.commit()
    build(full)
    row, = rows_of(db, full, rule="no_impressions")
    assert (row.refs[0]["from"], row.refs[0]["to"]) == ("2026-11-24", "2026-12-21")
    assert row.numbers["age_days"] == 81  # на 21 декабря, а не на воскресенье


@pytest.mark.parametrize("shift, reason", [(11, None), (12, "days_not_final")])
def test_window_that_ends_too_early_is_not_this_weeks_news(db, full, monkeypatch, shift, reason):
    last = date(2026, 12, 27) - timedelta(days=shift)
    final_window(db, full, monkeypatch, first=last - timedelta(days=30), last=last)
    add_published(db, full, "old", date(2026, 9, 1))
    cover(db, full, first=last - timedelta(days=30), last=last)
    build(full)
    assert record(db, full, "no_impressions", "yandex").get("reason") == reason


def test_window_days_of_a_previous_site_are_not_counted(db, full, monkeypatch):
    """Дни, прочитанные у другого сайта Вебмастера, окна не закрывают: сайт сменили, числа не его."""
    final_window(db, full, monkeypatch)
    add_published(db, full, "old", date(2026, 10, 1))
    cover(db, full)
    db.execute(YandexQaDay.__table__.update().where(YandexQaDay.day == date(2026, 12, 5)).values(
        subject="https:other.example:443"))
    db.commit()
    build(full)
    assert rows_of(db, full, rule="no_impressions") == []
    assert record(db, full, "no_impressions", "yandex")["reason"] == "days_not_final"


def test_window_with_one_unread_day_is_not_counted_not_zero(db, full, monkeypatch):
    final_window(db, full, monkeypatch)
    db.execute(text("DELETE FROM yandex_qa_day WHERE day = '2026-12-10'"))  # день не прочитан: строки статьи нет не ноль
    db.commit()
    add_published(db, full, "old", date(2026, 10, 1))
    build(full)
    assert rows_of(db, full, rule="no_impressions") == []
    assert record(db, full, "no_impressions", "yandex")["reason"] == "days_not_final"
    # день прочитан, но еще не окончательно (read_age меньше порога)
    db.add(YandexQaDay(client_id=full, day=date(2026, 12, 10), subject=HOST, read_at=NOW, read_age=1, impressions=0,
                       clicks=0))
    db.commit()
    build(full, replace=True)
    assert record(db, full, "no_impressions", "yandex")["reason"] == "days_not_final"


def test_one_rule_with_30_findings_does_not_push_out_the_others(db, full, monkeypatch):
    final_window(db, full, monkeypatch)
    for i in range(30):
        add_published(db, full, "o%02d" % i, date(2026, 9, 1) + timedelta(days=i))
    top = add_published(db, full, "top", date(2026, 10, 1))
    shows(db, full, top, 30, 1, 12.0)
    cover(db, full)
    build(full)
    quiet = rows_of(db, full, rule="no_impressions")
    assert len(quiet) == 10 and [r.place for r in quiet] == list(range(1, 11))
    assert [r.score for r in quiet] == sorted((r.score for r in quiet), reverse=True)
    assert record(db, full, "no_impressions", "yandex")["capped"] is True
    assert [r.subject for r in rows_of(db, full, rule="near_top")] == [str(top)]
    assert record(db, full, "near_top", "yandex")["capped"] is False


# ---- запросы Вебмастера: ключ, а не текст -----------------------------------------------------------------------

def put_queries(db, cid, rows=None, period_to=date(2026, 12, 27), status="ok"):
    rows = rows if rows is not None else [
        {"query": "кухонный уголок купить", "shows": 30, "clicks": 1, "position": 12.0},
        {"query": "кухонный уголок москва", "shows": 20, "clicks": None, "position": 14.0},
        {"query": "шкаф купе", "shows": 100, "clicks": 1, "position": 6.0},
        {"query": "цена купить", "shows": 500, "clicks": 0, "position": 9.0}]
    db.execute(text("DELETE FROM wm_query WHERE client_id = :c"), {"c": cid})
    db.add(WmQuery(client_id=cid, host_id=sh.norm_subject(HOST), status=status, dropped_pii=0, rows=rows,
                   period_from=period_to - timedelta(days=27), period_to=period_to, fetched_at=NOW, attempted_at=NOW))
    db.commit()


def test_query_findings_are_keyed_by_hmac_and_hold_no_query_text(db, full):
    put_queries(db, full)
    build(full)
    key = st.topic_key("кухонный уголок купить")
    assert key == st.topic_key("кухонный уголок москва") and not st.topic_key("цена купить")
    near = rows_of(db, full, rule="near_top", system="yandex")
    assert [r.subject for r in near] == [wsig.query_id(full, key)] and near[0].subject_kind == "query"
    assert len(near[0].subject) == 32 and near[0].numbers["queries"] == 2 and near[0].numbers["clicks"] is None
    assert near[0].numbers["impressions"] == 50 and near[0].numbers["position"] == 12.8  # позиция взвешена показами
    low = rows_of(db, full, rule="low_ctr", system="yandex")
    assert [r.subject for r in low] == [wsig.query_id(full, st.topic_key("шкаф купе"))]
    assert {"subject": "queries", "reason": "empty_key", "count": 1} in record(db, full, "near_top", "yandex")["skipped"]
    # в базе нет текста запросов: ни в находках, ни в частях отчета, ни в журнале строк
    dump = json.dumps([[r.subject, r.numbers, r.refs] for r in rows_of(db, full)], ensure_ascii=False)
    dump += json.dumps([p.body for p in parts_of(db, full).values()], ensure_ascii=False)
    for word in ("кухон", "угол", "шкаф", "купе", "москва"):
        assert word not in dump
    assert db.scalar(text("SELECT count(*) FROM weekly_signal WHERE row_to_json(weekly_signal)::text ~* 'кухон|шкаф'")) == 0


def test_query_text_is_joined_from_the_current_snapshot_and_fallen_out_query_has_none(db, full):
    put_queries(db, full)
    build(full)
    items = {i["rule"]: i for i in wr.week_view(db, full, W0)["signals"]["items"]}
    assert items["near_top"]["query"] == {"text": "кухонный уголок купить", "queries": 2}  # запрос с большим показом
    assert items["low_ctr"]["query"] == {"text": "шкаф купе", "queries": 1}
    put_queries(db, full, rows=[{"query": "диван", "shows": 5, "clicks": 0, "position": 30.0}])  # снимок обновился
    items = {i["rule"]: i for i in wr.week_view(db, full, W0)["signals"]["items"]}
    assert items["near_top"]["query"] == {"text": None, "reason": "not_in_snapshot"}
    assert items["near_top"]["subject"] and "text" not in json.dumps(items["near_top"]["numbers"])
    db.execute(text("DELETE FROM wm_query"))
    db.commit()
    assert wr.week_view(db, full, W0)["signals"]["items"][0]["query"]["text"] is None  # снимка нет совсем


def test_same_query_gives_a_different_key_for_another_client(db, full):
    other = full
    assert wsig.query_id(other, "угол") != wsig.query_id(uuid.uuid4(), "угол")
    assert wsig.query_id(other, "угол") == wsig.query_id(other, "угол")


def test_query_snapshot_for_another_period_and_empty_or_failed_snapshot_are_not_counted(db, full, monkeypatch):
    put_queries(db, full, period_to=date(2026, 12, 10))
    build(full)
    assert rows_of(db, full, rule="near_top") == []
    assert {"subject": "queries", "reason": "snapshot_not_for_week"} in record(db, full, "near_top", "yandex")["skipped"]
    put_queries(db, full, rows=[], status="empty")
    build(full, replace=True)
    assert {"subject": "queries", "reason": "empty"} in record(db, full, "near_top", "yandex")["skipped"]
    put_queries(db, full)
    monkeypatch.setattr(wsig.crypto, "derive", lambda label: (_ for _ in ()).throw(crypto.KeyUnavailable("no key")))
    build(full, replace=True)
    assert rows_of(db, full, rule="near_top") == []
    assert {"subject": "queries", "reason": "key_unavailable"} in record(db, full, "near_top", "yandex")["skipped"]


# ---- стирание: Яндекс и Google ----------------------------------------------------------------------------------

def test_yandex_disconnect_erases_query_findings_only(db, full, monkeypatch):
    final_window(db, full, monkeypatch)
    put_queries(db, full)
    add_published(db, full, "old", date(2026, 10, 1))
    cover(db, full)
    build(full)
    kinds = {r.subject_kind for r in rows_of(db, full)}
    assert kinds == {"query", "article"}
    assert conns.revoke(db, full) is True
    kinds = {r.subject_kind for r in rows_of(db, full)}
    assert kinds == {"article"}  # находки по запросам стерты, остальные остаются
    assert db.scalar(select(func.count()).select_from(WmQuery)) == 0


def google_drop(db, cid):
    connect_google(db, cid)
    seed_clicks(db, cid, 140, 35, key="google_search", subject=GSC)


def test_google_disconnect_erases_google_findings_and_google_does_not_push_out_yandex(db, cid):
    full = cid
    seed_clicks(db, full, 140, 35)
    seed(db, full, "goals", date(2026, 12, 14), date(2026, 12, 27), lambda i: goals(50))
    google_drop(db, full)
    build(full)
    drops = {(r.system, r.place): r for r in rows_of(db, full, rule="site_drop")}
    assert set(drops) == {("yandex", 1), ("google", 1)}  # у каждой системы свои места: Google Яндекс не вытесняет
    google = drops[("google", 1)]
    assert google.google is True and google.audience == "client" and google.numbers["before"] == 140
    assert drops[("yandex", 1)].google is False
    assert record(db, full, "site_drop", "google", google=True)["status"] == "counted"
    assert conns.revoke(db, full, provider=conns.GOOGLE) is True
    left = rows_of(db, full)
    assert left and all(not r.google and r.system != "google" for r in left)
    assert {r.rule for r in left} >= {"site_drop"}
    assert "signals_google" not in parts_of(db, full)  # статусы правил Google стерты вместе с находками
    assert wr.week_view(db, full, W0)["signals"]["items"] != []


def test_google_numbers_hidden_from_support_and_team_findings_visible_only_to_support(web, db, gw, monkeypatch):
    admin, petr, client = setup_two(web, gw, monkeypatch)
    db.add(Site(client_id=client, url="https://site1.example.ru", engine="wordpress", metrika_counter_id=COUNTER,
                webmaster_host_id=HOST))
    db.commit()
    seed_clicks(db, client, 140, 35)
    seed(db, client, "goals", date(2026, 12, 14), date(2026, 12, 27), lambda i: goals(50))
    google_drop(db, client)
    put_diagnostics(db, client, date(2026, 12, 26), problems_fatal=1)
    build(client)
    own = petr.get("/api/reports/weekly/2026-12-21").json()["signals"]
    assert {(i["rule"], i["system"]) for i in own["items"]} == {("site_drop", "yandex"), ("site_drop", "google")}
    assert all(i["audience"] == "client" for i in own["items"])
    assert any(r["system"] == "google" for r in own["rules"]) and own["google_counts"] == []
    assert petr.get("/api/reports/weekly").json()["weeks"][0]["signals_new"] == 0
    assert admin.post("/api/support/start", json=support_go(client), headers=H).status_code == 200
    seen = admin.get("/api/reports/weekly/2026-12-21").json()["signals"]
    pairs = {(i["rule"], i["system"]) for i in seen["items"]}
    assert pairs == {("site_drop", "yandex"), ("site_problems", "yandex")}  # команда видит и свою находку
    assert seen["google_counts"] == [{"rule": "site_drop", "count": 1}]  # у Google только число по правилу
    assert all(r["system"] != "google" for r in seen["rules"])
    assert "\"google\"" not in json.dumps(seen["items"]) and "35" not in json.dumps(
        [i["numbers"] for i in seen["items"] if i["rule"] == "site_drop" and i["system"] != "yandex"])
    assert admin.get("/api/reports/weekly").status_code == 200


# ---- признак «новый» --------------------------------------------------------------------------------------------

def two_articles(db, cid):
    x = add_published(db, cid, "x", date(2026, 12, 1))  # 19 дней на 20.12, 26 на 27.12: не в поиске в обе недели
    y = add_published(db, cid, "y", date(2026, 12, 10))  # 10 дней на 20.12, 17 на 27.12: попала в находки позже
    return x, y


def test_new_flag_compares_with_the_previous_report_and_first_report_has_none(db, full):
    x, y = two_articles(db, full)
    for pid in (x, y):
        pub_state(db, full, pid, "not_in_search")
    build(full, W_1, late=True)
    first = rows_of(db, full, W_1, rule="yandex_not_in_search")
    assert [r.subject for r in first] == [str(x)] and first[0].is_new is False  # первый отчет проекта: новых нет
    build(full)
    second = {r.subject: r.is_new for r in rows_of(db, full, rule="yandex_not_in_search")}
    assert second == {str(x): False, str(y): True}
    weeks = {w["week_start"]: w["signals_new"] for w in wr.list_weeks(db, full, today=TODAY)["weeks"]}
    assert weeks == {"2026-12-21": 1, "2026-12-14": 0}


def test_after_a_week_where_the_rule_was_not_counted_nothing_is_new(db, full):
    x, y = two_articles(db, full)
    build(full, W_1, late=True)  # состояний статей еще нет: правило не считалось
    assert record(db, full, "yandex_not_in_search", "yandex", W_1)["status"] == "not_counted"
    for pid in (x, y):
        pub_state(db, full, pid, "not_in_search")
    build(full)
    assert {r.subject for r in rows_of(db, full, rule="yandex_not_in_search")} == {str(x), str(y)}
    assert not any(r.is_new for r in rows_of(db, full))


# ---- сбои и ограничения базы ------------------------------------------------------------------------------------

def test_one_failing_rule_does_not_cancel_the_report_or_the_other_rules(db, full, monkeypatch):
    put_diagnostics(db, full, date(2026, 12, 26), problems_fatal=1)
    add_published(db, full, "old", date(2026, 10, 1))
    final_window(db, full, monkeypatch)

    def boom(ctx):
        raise RuntimeError("secret-value")

    monkeypatch.setattr(wsig, "_published_known", boom)
    assert build(full) == "built"
    rows = parts_of(db, full)
    assert wsig.RULES_VERSION == 1 and rows["summary_yandex"].status in ("ok", "partial")
    assert record(db, full, "yandex_not_in_search", "yandex")["reason"] == "internal"
    assert record(db, full, "near_top", "google", google=True)["reason"] == "google_window_not_collected"  # свой проход
    assert [r.subject for r in rows_of(db, full, rule="site_problems")] == ["fatal"]  # остальные правила считаются
    assert "signals" in rows["header"].body["failed_parts"] and rows["header"].body["code"] == 1
    assert "signals_google" not in rows["header_google"].body["failed_parts"]  # сбой Яндекса Google не задевает
    assert "secret-value" not in json.dumps([p.body for p in rows.values()])


def test_not_a_number_in_a_finding_loses_the_rule_not_the_week(db, full, monkeypatch):
    real = wsig._finding
    monkeypatch.setattr(wsig, "rule_site_drop", None)  # правило ниже подменено в перечне

    def broken(ctx, out):
        out[("site_drop", "yandex")].found.append(
            real("site_drop", "yandex", "client", "source", "search", {"position": float("nan")}, [], 1.0))

    functions = tuple(broken if RULE == ("site_drop",) else f for f, RULE in wsig.RULES_OF_FUNCTION.items())
    rules = {(broken if r == ("site_drop",) else f): r for f, r in wsig.RULES_OF_FUNCTION.items()}
    monkeypatch.setattr(wsig, "RULE_FUNCTIONS", functions)
    monkeypatch.setattr(wsig, "RULES_OF_FUNCTION", rules)
    assert build(full) == "built"
    assert record(db, full, "site_drop", "yandex")["reason"] == "internal"
    assert record(db, full, "source_stale", "yandex")["reason"] != "internal"


def test_client_is_not_told_that_a_rule_with_team_findings_is_clean(db, full):
    db.add(SiteMetric(client_id=full, source="search", subject=subject_of(db, full, "search"), status="error",
                      error="yandex_unavailable", data={}, fetched_at=None, attempted_at=NOW))
    db.commit()
    fresh(db, full, "goals", goals(50))
    build(full)
    assert {r.audience for r in rows_of(db, full, rule="source_stale", system="yandex")} == {"team"}

    def seen(team):
        got = wsig.view(db, full, W0, team=team)
        rule = next(r for r in got["rules"] if (r["rule"], r["system"]) == ("source_stale", "yandex"))
        return rule["status"], rule["reason"], [i for i in got["items"] if i["rule"] == "source_stale"]

    assert seen(False) == ("counted", "team_review", [])
    assert seen(True)[1] is None and seen(True)[2]
    others = [r["reason"] for r in wsig.view(db, full, W0)["rules"] if r["rule"] != "source_stale"]
    assert "team_review" not in others
    db.add(WeeklySignal(client_id=full, week_start=W0, rule="source_stale", system="yandex", place=9, google=False,
                        audience="client", subject_kind="source", subject="goals", numbers={}, refs=[], score=1.0,
                        is_new=False, rules_version=1, built_at=NOW))
    db.commit()
    assert seen(False)[1] is None and seen(False)[2]  # находка для клиента есть: правило показываем как есть
    assert wsig.reason_text("team_review") == "есть наблюдения для команды, она их уже видит"


def test_whole_signal_module_failure_gives_not_counted_internal_and_keeps_the_report(db, full, monkeypatch):
    monkeypatch.setattr(wsig, "_previous", lambda ctx: (_ for _ in ()).throw(RuntimeError("boom")))
    assert build(full) == "built"
    rows = parts_of(db, full)
    assert rows_of(db, full) == [] and rows["header"].status == "ok"
    for name in ("signals", "signals_google"):
        assert rows[name].status == "no_data"
        assert {r["reason"] for r in rows[name].body["rules"]} == {"internal"}
    assert rows["header"].body["failed_parts"] == ["signals"] and rows["header"].body["code"] == 1


def test_database_refuses_inconsistent_findings(db, full):
    build(full)
    base = {"c": full, "w": W0, "rv": 1}

    def put(**over):
        values = {"rule": "site_drop", "system": "yandex", "place": 5, "google": "false", "audience": "client",
                  "kind": "source", "subject": "search"} | over
        db.execute(text(
            "INSERT INTO weekly_signal (client_id, week_start, rule, system, place, google, audience, subject_kind, "
            "subject, numbers, refs, score, rules_version, built_at) VALUES (:c, :w, :rule, :system, :place, "
            "CAST(:google AS boolean), :audience, :kind, :subject, '{}', '[]', 1, :rv, now())"), base | values)
        db.commit()

    for bad in ({"place": 11}, {"place": 0}, {"system": "google"},  # флаг google не совпал с системой
                {"system": "google", "google": "true", "audience": "team"},  # находка на данных Google только client
                {"audience": "all"}, {"kind": "text"}, {"subject": ""}, {"system": "bing"}):
        with pytest.raises(Exception):
            put(**bad)
        db.rollback()
    put()  # согласованная строка ложится
    with pytest.raises(Exception):  # неделя не с понедельника
        db.execute(text("UPDATE weekly_signal SET week_start = '2026-12-22' WHERE client_id = :c"), {"c": full})
        db.commit()
    db.rollback()


def test_rebuild_replaces_signals_of_the_week_and_stays_in_one_client(db, full, monkeypatch):
    final_window(db, full, monkeypatch)
    add_published(db, full, "old", date(2026, 10, 1))
    other = db.scalar(select(Client.id).where(Client.id != full)) if db.scalar(select(func.count()).select_from(
        Client)) > 1 else None
    cover(db, full)
    build(full)
    before = [(r.rule, r.system, r.place, r.subject) for r in rows_of(db, full)]
    assert before
    slug = db.scalar(select(Client.slug).where(Client.id == full))
    assert wr.rebuild(session_factory(), slug, W0, "проверка пересборки", TODAY) == "built"
    assert [(r.rule, r.system, r.place, r.subject) for r in rows_of(db, full)] == before
    assert other is None  # изоляция клиентов: см. test_signals_of_one_client_are_not_visible_to_another


def test_signals_of_one_client_are_not_visible_to_another(db, full, monkeypatch):
    final_window(db, full, monkeypatch)
    add_published(db, full, "old", date(2026, 10, 1))
    cover(db, full)
    build(full)
    stranger = uuid.uuid4()
    assert wr.week_view(db, stranger, W0) is None
    assert wsig.view(db, stranger, W0)["status"] == "not_available"
    assert wsig.new_counts(db, stranger, [W0]) == {W0: None}
    assert db.scalar(select(func.count()).select_from(WeeklySignal).where(WeeklySignal.client_id == stranger)) == 0


def test_yandex_disconnect_during_a_build_waits_and_leaves_no_query_findings(db, full, monkeypatch):
    """Гонка как у Google (приемка 744, С1): сборка прочитала снимок запросов, отключение Яндекса ждет ее блокировку
    и стирает находки, которые она записала; иначе ключи запросов пережили бы отключение."""
    import threading

    put_queries(db, full)
    done = []
    real = wr.build_parts

    def slow(ctx):
        parts = real(ctx)

        def disconnect():
            with session_factory()() as s:
                conns.revoke(s, full)
            done.append(1)

        worker = threading.Thread(target=disconnect)
        worker.start()
        worker.join(1.5)
        assert worker.is_alive() and not done  # отключение ждет блокировку сборки
        slow.worker = worker
        return parts

    monkeypatch.setattr(wr, "build_parts", slow)
    assert build(full) == "built"
    slow.worker.join(10)
    assert done == [1]
    assert [r for r in rows_of(db, full) if r.subject_kind == "query"] == []


def test_build_during_yandex_disconnect_is_busy_and_retried_without_queries(db, full):
    put_queries(db, full)
    other = session_factory()()
    try:
        other.execute(select(func.pg_advisory_xact_lock(wr.LOCK_NS, wr._lock_key(full))))
        assert build(full) == "busy"
    finally:
        other.rollback()
        other.close()
    assert rows_of(db, full) == []


# ---- что видит клиент (правки приемки) --------------------------------------------------------------------------

def test_client_response_has_no_team_rule_status_and_no_signal_parts(web, db, gw, monkeypatch):
    admin, petr, client = setup_two(web, gw, monkeypatch)
    db.add(Site(client_id=client, url="https://site1.example.ru", engine="wordpress", metrika_counter_id=COUNTER,
                webmaster_host_id=HOST))
    db.commit()
    seed_clicks(db, client, 140, 35)
    put_diagnostics(db, client, date(2026, 12, 26), problems_fatal=1)
    build(client)
    body = petr.get("/api/reports/weekly/2026-12-21").json()
    assert "signals" not in body["parts"] and "signals_google" not in body["parts"]
    assert all(r["rule"] != "site_problems" for r in body["signals"]["rules"])
    assert "site_problems" not in json.dumps(body)
    assert admin.post("/api/support/start", json=support_go(client), headers=H).status_code == 200
    seen = admin.get("/api/reports/weekly/2026-12-21").json()
    assert "signals" not in seen["parts"] and "signals_google" not in seen["parts"]
    assert any(r["rule"] == "site_problems" for r in seen["signals"]["rules"])  # команде статус виден


def test_source_stale_is_not_counted_for_a_system_with_every_source_closed(db, full):
    build(full)  # Google клиенту не подключен: все его источники закрыты
    rec = record(db, full, "source_stale", "google", google=True)
    assert rec["status"] == "not_counted" and rec["reason"] == "google_not_connected"
    assert wsig.reason_text("google_no_rows") != wsig.reason_text("google_refresh_rejected")
    assert "обновить" not in wsig.reason_text("google_something_new")


def test_google_failure_does_not_break_yandex_rules_or_the_general_header(db, cid, monkeypatch):
    seed_clicks(db, cid, 140, 35)
    google_drop(db, cid)
    real = wr._source_numbers

    def numbers(ctx, key):
        if key == "google_search":
            raise RuntimeError("google-secret")
        return real(ctx, key)

    monkeypatch.setattr(wr, "_source_numbers", numbers)
    assert build(cid) == "built"
    rows = parts_of(db, cid)
    assert record(db, cid, "site_drop", "yandex")["status"] == "counted"  # правило Яндекса считалось
    assert [r.system for r in rows_of(db, cid, rule="site_drop")] == ["yandex"]
    assert record(db, cid, "site_drop", "google", google=True)["reason"] == "internal"
    assert rows["header"].body["failed_parts"] == []  # общая шапка след сбоя Google не несет
    assert "signals_google" in rows["header_google"].body["failed_parts"]
    assert "google-secret" not in json.dumps([p.body for p in rows.values()])
    conns.revoke(db, cid, conns.GOOGLE)  # после отключения Google в общих частях следа сбоя нет
    rows = parts_of(db, cid)
    assert "signals_google" not in json.dumps([p.body for p in rows.values()]) and "signals_google" not in rows


def test_after_yandex_disconnect_past_weeks_do_not_say_counted_without_findings(db, full):
    put_queries(db, full)
    build(full)
    before = record(db, full, "near_top", "yandex")
    assert before["status"] == "counted" and before["kinds"] == ["query"]
    assert [r.subject_kind for r in rows_of(db, full, rule="near_top")] == ["query"]
    assert conns.revoke(db, full) is True
    after = record(db, full, "near_top", "yandex")
    assert after["status"] == "not_counted" and after["reason"] == "queries_erased"
    assert {"subject": "queries", "reason": "queries_erased"} in after["skipped"]
    view = wr.week_view(db, full, W0)["signals"]
    rec = next(r for r in view["rules"] if r["rule"] == "near_top" and r["system"] == "yandex")
    assert rec["status"] == "not_counted" and rec["reason_text"]


def test_reconnected_yandex_does_not_make_every_query_new(db, full):
    put_queries(db, full, period_to=date(2026, 12, 20))
    build(full, W_1, late=True)
    assert [r.is_new for r in rows_of(db, full, W_1, rule="near_top")] == [False]
    assert conns.revoke(db, full) is True  # находки W-1 стерты, а правило в W-1 считалось по запросам
    put_queries(db, full)
    build(full)
    assert [r.is_new for r in rows_of(db, full, rule="near_top")] == [False]  # вида «query» в прошлом отчете нет


def test_metrika_without_visits_has_own_reason_text():
    text = wsig.reason_text("metrika_no_visits")
    assert text and text != wsig.UNKNOWN_REASON and "Метрика" in text


# (источник, система, обычный день, тихий день, тихий день считается пустым)
_G = {"impressions": 100, "clicks": 10, "ctr": 10.0}
_GA = {"sessions": 50, "users": 40}
VOLUME_CASES = [
    ("google_search", "google", _G, {"impressions": 100, "clicks": 0, "ctr": 0.0}, False),
    ("google_search", "google", _G, {"impressions": 0, "clicks": 0, "ctr": 0.0}, True),
    ("google_search", "google", _G, {"impressions": 0, "clicks": 3, "ctr": 0.0}, False),
    ("google_genai", "google", _G, {"impressions": 100, "clicks": 0, "ctr": 0.0}, False),
    ("google_genai", "google", _G, {"impressions": 0, "clicks": 0, "ctr": 0.0}, True),
    ("goals", "yandex", goals(50), {"visits": 100, "visits_no_robots": 0, "leads": None, "leads_set": None}, False),
    ("goals", "yandex", goals(50), goals(0), True),
    ("google_traffic", "google", _GA, {"sessions": 0, "users": 5}, True),
    ("search", "yandex", SEARCH, {"impressions": 0, "clicks": 3, "avg_position": None}, False),
]


@pytest.mark.parametrize(("key", "system", "usual", "quiet", "fires"), VOLUME_CASES)
def test_empty_days_volume_of_each_source(db, cid, key, system, usual, quiet, fires):
    """#818: пустой день это нулевой объем источника (показы, визиты, сеансы) и ноль числа правила."""
    if key.startswith("google"):
        connect_google(db, cid)
    subject = {"google_search": GSC, "google_genai": GSC, "google_traffic": "222"}.get(key)
    quiet_days = (date(2026, 12, 22), date(2026, 12, 23))
    seed(db, cid, key, date(2026, 12, 7), date(2026, 12, 29),
         lambda i: quiet if date(2026, 12, 7) + timedelta(days=i) in quiet_days else usual, subject=subject)
    fresh(db, cid, key, usual)
    build(cid)
    found = [r.subject for r in rows_of(db, cid, rule="empty_days")]
    assert found == ([key] if fires else [])
    assert record(db, cid, "empty_days", system, google=system == "google")["status"] == "counted"
