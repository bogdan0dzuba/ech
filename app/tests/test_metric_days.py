"""Числа одного дня, догрузка и периоды 28, 90 дней и «с начала» (Issue #643, решение 148).
Внешние сервисы не вызываются: API Яндекса и Google подменены, разбор ответов проверяется на подставленных телах."""
import json
from collections import Counter
from datetime import date, datetime, time, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from helpers import ORIGIN, sign_in, stable_text
from sqlalchemy import select, text, update
from test_google_metrics import FakeGoogle, connect, genv, ggw  # noqa: F401 - фикстуры подключения Google

from echo_api import google_api as ga
from echo_api import metric_days as md
from echo_api import site_health as sh
from echo_api import yandex_api as ya
from echo_api import yandex_oauth as y
from echo_api.collect_budget import Budget
from echo_api.database import session_factory
from echo_api.models import Connection, Site, SiteMetric, SiteMetricHistory, now

H = {"Origin": ORIGIN}
COUNTER = 114964106


def today():
    return now().astimezone(sh.MSK).date()


def cid_of(db):
    return db.scalar(select(Connection.client_id).where(Connection.provider == "yandex"))


@pytest.fixture
def client(web, db, gw):
    sign_in(web)
    cid = cid_of(db)
    db.add(Site(client_id=cid, url="https://example.ru", engine="wordpress", metrika_counter_id=COUNTER,
                webmaster_host_id="https:example.ru:443", wm_state="VERIFIED"))
    db.commit()
    return cid


def days_rows(db, cid, source="goals"):
    db.expire_all()
    return {r.day: r for r in db.scalars(select(SiteMetricHistory).where(
        SiteMetricHistory.client_id == cid, SiteMetricHistory.source == source, SiteMetricHistory.grain == "day"))}


def put(db, cid, source, first, last, make, origin="observed", subject=None, skip=()):
    days = {first + timedelta(days=i): make(i) for i in range((last - first).days + 1)
            if first + timedelta(days=i) not in skip}
    md.remember_days(db, cid, source, subject or str(COUNTER), days, origin, now())
    db.commit()


def periods(web, source="goals", period="28", client=None):
    r = (client or web).get("/api/site/health/periods?source=%s&period=%s" % (source, period))
    assert r.status_code == 200, r.text
    return r.json()


# ---- запись чисел дня -------------------------------------------------------------------------------------------

def test_day_rows_do_not_mix_final_and_preliminary_numbers(web, db, client):
    cid, d = cid_of(db), today() - timedelta(days=2)
    for grain, visits in (("day", 5), ("fresh", 9)):
        db.add(SiteMetricHistory(client_id=cid, source="goals", subject="s", grain=grain, day=d, origin="observed",
                                 data={"visits": visits}, fetched_at=now()))
    db.commit()
    assert {g: md.day_rows(db, cid, "goals", "s", d, d, g)[d].data["visits"] for g in ("day", "fresh")} == \
        {"day": 5, "fresh": 9}


def test_remember_days_checks_catalog_and_rejects_whole_batch(web, db, client):
    d = today() - timedelta(days=5)
    with pytest.raises(sh.MetricError):  # день из будущего
        md.remember_days(db, client, "goals", str(COUNTER), {today() + timedelta(days=1): {"visits": 1}},
                         "observed", now())
    db.rollback()
    with pytest.raises(sh.MetricError):  # клики больше показов: вся пачка отклонена, хороший день тоже не лег
        md.remember_days(db, client, "search", "https:example.ru:443",
                         {d: {"impressions": 10, "clicks": 3}, d - timedelta(days=1): {"impressions": 1, "clicks": 5}},
                         "observed", now())
    db.rollback()
    with pytest.raises(sh.MetricError):
        md.remember_days(db, client, "indexing", "x", {d: {}}, "observed", now())  # источник без чисел по дням
    db.rollback()
    assert days_rows(db, client, "search") == {}


def test_empty_day_is_stored_as_checked_without_numbers_not_zero(web, db, client):
    d = today() - timedelta(days=5)
    md.remember_days(db, client, "goals", str(COUNTER), {d: None, d - timedelta(days=1): {"visits": None}},
                     "backfilled", now())
    db.commit()
    rows = days_rows(db, client)
    assert len(rows) == 2 and all(r.data == {} for r in rows.values())
    assert all(r.origin == "backfilled" and r.grain == "day" for r in rows.values())


def test_backfill_never_overwrites_observed_but_observed_replaces_backfill(web, db, client):
    d = today() - timedelta(days=6)
    md.remember_days(db, client, "goals", str(COUNTER), {d: {"visits": 10}}, "observed", now())
    db.commit()
    md.remember_days(db, client, "goals", str(COUNTER), {d: {"visits": 99}, d - timedelta(days=1): {"visits": 5}},
                     "backfilled", now())
    db.commit()
    rows = days_rows(db, client)
    assert (rows[d].origin, rows[d].data["visits"]) == ("observed", 10)
    assert rows[d - timedelta(days=1)].origin == "backfilled"
    md.remember_days(db, client, "goals", str(COUNTER), {d - timedelta(days=1): {"visits": 6}}, "observed", now())
    db.commit()
    rows = days_rows(db, client)
    assert (rows[d - timedelta(days=1)].origin, rows[d - timedelta(days=1)].data["visits"]) == ("observed", 6)


def test_window_series_does_not_read_day_points(web, db, client):
    """Ряд окна сборщика (GET /history, решение 136) числа одного дня не читает: суммы окна и дни не смешиваются."""
    end = today() - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=10), end, lambda i: {"visits": 5})
    body = web.get("/api/site/health/history?source=goals").json()
    assert body["status"] == "no_data" and body["reason"] == "not_collected_yet"


# ---- периоды ------------------------------------------------------------------------------------------------------

def test_period_28_sums_days_and_compares_with_previous_same_period(web, db, client):
    end = today() - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=55), end - timedelta(days=28),
        lambda i: {"visits": 10, "visits_no_robots": 8}, origin="backfilled")
    put(db, client, "goals", end - timedelta(days=27), end, lambda i: {"visits": 15, "visits_no_robots": 12})
    body = periods(web)
    assert body["status"] == "ok" and body["period"] == "28"
    cur, prev = body["current"], body["previous"]
    assert (cur["from"], cur["to"], cur["days"]) == ((end - timedelta(days=27)).isoformat(), end.isoformat(), 28)
    assert cur["values"] == {"visits_no_robots": 336, "visits": 420, "leads": None}
    assert prev["values"]["visits"] == 280 and prev["days_backfilled"] == 28 and cur["days_backfilled"] == 0
    assert body["changes"]["visits"] == {"delta": 140, "pct": 50.0}
    assert body["changes"]["leads"] == {"delta": None, "pct": None}


def test_incomplete_period_is_no_data_not_partial_sum(web, db, client):
    end = today() - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=27), end, lambda i: {"visits": 15},
        skip={end - timedelta(days=4)})
    body = periods(web)
    assert body["status"] == "no_data" and body["reason"] == "incomplete_period"
    assert body["current"]["values"]["visits"] is None and body["current"]["days_missing"] == 1
    md.remember_days(db, client, "goals", str(COUNTER), {end - timedelta(days=4): None}, "observed", now())
    db.commit()
    body = periods(web)  # день проверен, чисел нет: тоже «нет данных», а не ноль
    assert body["current"]["values"]["visits"] is None and body["current"]["days_empty"] == 1
    assert body["compare_reason"] == "no_previous_period"


def test_ctr_and_position_are_weighted_not_summed_and_ga4_users_not_added(web, db, client):
    end = today() - timedelta(days=3)
    db.execute(text("UPDATE site SET gsc_site_url = 'sc-domain:example.ru', ga4_property_id = '111'"))
    db.add(Connection(client_id=client, provider="google", provider_uid="", status="active",
                      scopes="https://www.googleapis.com/auth/webmasters.readonly "
                             "https://www.googleapis.com/auth/analytics.readonly"))
    db.commit()
    # 27 дней по 100 показов, позиция 10; один день 1000 показов, позиция 2: взвешенная позиция, не средняя по дням
    put(db, client, "google_search", end - timedelta(days=27), end,
        lambda i: {"impressions": 1000 if i == 0 else 100, "clicks": 10, "ctr": 1.0 if i == 0 else 10.0,
                   "avg_position": 2.0 if i == 0 else 10.0}, subject="sc-domain:example.ru")
    body = periods(web, "google_search")
    v = body["current"]["values"]
    assert (v["impressions"], v["clicks"]) == (3700, 280)
    assert v["ctr"] == round(280 * 100 / 3700, 2)
    assert v["avg_position"] == round((1000 * 2 + 2700 * 10) / 3700, 2)
    put(db, client, "google_traffic", end - timedelta(days=27), end, lambda i: {"sessions": 5, "users": 4},
        subject="111")
    v = periods(web, "google_traffic")["current"]["values"]
    assert v == {"sessions": 140, "users": None}  # уникальные пользователи дня не складываются


def test_leads_of_period_only_with_current_goal_set_every_day(web, db, client):
    from echo_api import lead_goals
    db.execute(text("UPDATE site SET lead_goal_ids = '[7]', lead_goals_counter = :c"), {"c": COUNTER})
    db.commit()
    fp = lead_goals.fingerprint([7])
    end = today() - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=27), end,
        lambda i: {"visits": 3, "leads": 1, "leads_set": fp if i else fp + 1})
    assert periods(web)["current"]["values"]["leads"] is None  # один день посчитан по другому набору целей
    put(db, client, "goals", end - timedelta(days=27), end, lambda i: {"visits": 3, "leads": 1, "leads_set": fp})
    assert periods(web)["current"]["values"]["leads"] == 28


def test_period_90_and_bad_requests(web, db, client):
    end = today() - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=89), end, lambda i: {"visits": 2})
    body = periods(web, period="90")
    assert body["current"]["values"]["visits"] == 180 and body["current"]["days"] == 90
    assert body["compare_reason"] == "no_previous_period"
    assert web.get("/api/site/health/periods?source=indexing&period=28").status_code == 422
    assert web.get("/api/site/health/periods?source=goals&period=7").status_code == 422
    assert web.get("/api/site/health/periods?source=nope&period=28").status_code == 422


def test_start_period_needs_start_date_and_marks_no_control(web, db, client):
    end = today() - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=59), end, lambda i: {"visits": 2})
    body = periods(web, period="start")
    assert (body["status"], body["reason"]) == ("no_data", "start_unknown")  # пакета услуги (#601) нет
    got = md.periods(db, client, "goals", "start", start=end - timedelta(days=59))
    assert got["status"] == "ok" and got["no_control"] is True
    assert got["current"]["values"]["visits"] == 60 and got["current"]["scale"] == "month"  # 120 за 60 дней
    assert got["compare_reason"] == "no_baseline"
    assert md.periods(db, client, "goals", "start", start=end + timedelta(days=1))["reason"] == "too_early"


def test_start_period_compares_month_average_with_baseline(web, db, client):
    from echo_api import site_baseline
    end = today() - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=29), end, lambda i: {"visits": 4})
    user = db.scalar(text("SELECT id FROM app_user LIMIT 1"))
    site_baseline.create(db, client, type("U", (), {"id": user, "role": "admin"})())
    p_from = datetime.combine(end - timedelta(days=200), time.min, sh.MSK)
    p_to = datetime.combine(end - timedelta(days=187), time(23, 59, 59), sh.MSK)  # 14 дней
    site_baseline.add_item(db, client, type("U", (), {"id": user, "role": "admin"})(), source="goals",
                           origin="yandex_metrika", status="ok", subject=str(COUNTER), method="api",
                           data={"visits": 28, "visits_no_robots": 28}, period_from=p_from, period_to=p_to,
                           captured_at=p_to, region="all", query="all", device="all", target_version="none")
    db.commit()
    got = md.periods(db, client, "goals", "start", start=end - timedelta(days=29))
    assert got["previous"]["values"]["visits"] == 60 and got["previous"]["days"] == 14  # 28 за 14 дней = 60 в месяц
    assert got["current"]["values"]["visits"] == 120
    assert got["changes"]["visits"] == {"delta": 60, "pct": 100.0} and got["no_control"] is True


def test_support_mode_sees_no_google_periods(web, db, gw, monkeypatch):
    from fastapi.testclient import TestClient

    from echo_api.main import app
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    pid = petr.get("/api/me").json()["client"]["id"]
    db.add(Site(client_id=pid, url="https://example.ru", engine="wordpress", metrika_counter_id=COUNTER,
                gsc_site_url="sc-domain:example.ru"))
    db.add(Connection(client_id=pid, provider="google", provider_uid="", status="active",
                      scopes="https://www.googleapis.com/auth/webmasters.readonly"))
    db.commit()
    end = today() - timedelta(days=3)
    put(db, pid, "google_search", end - timedelta(days=27), end,
        lambda i: {"impressions": 3331, "clicks": 7, "ctr": 0.21, "avg_position": 4.0}, subject="sc-domain:example.ru")
    assert periods(petr, "google_search")["current"]["values"]["impressions"] == 3331 * 28
    assert web.post("/api/support/start", json={"client_id": pid, "reason": "проверка периодов"},
                    headers=H).status_code == 200
    seen = periods(web, "google_search")
    assert (seen["status"], seen["reason"], seen["current"]) == ("no_data", "support_hidden", None)
    assert str(3331 * 28) not in stable_text(seen)


def test_support_mode_sees_no_google_previous_when_current_incomplete(web, db, gw, monkeypatch):
    """Нынешнее окно неполное (сервер отвечает no_data), прошлое полное: числа прошлого периода поддержке не уходят."""
    from fastapi.testclient import TestClient

    from echo_api.main import app
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    pid = petr.get("/api/me").json()["client"]["id"]
    db.add(Site(client_id=pid, url="https://example.ru", engine="wordpress", metrika_counter_id=COUNTER,
                gsc_site_url="sc-domain:example.ru"))
    db.add(Connection(client_id=pid, provider="google", provider_uid="", status="active",
                      scopes="https://www.googleapis.com/auth/webmasters.readonly"))
    db.commit()
    end = today() - timedelta(days=3)
    put(db, pid, "google_search", end - timedelta(days=55), end,
        lambda i: {"impressions": 3331, "clicks": 7, "ctr": 0.21, "avg_position": 4.0}, subject="sc-domain:example.ru",
        skip=(end - timedelta(days=5),))
    own = periods(petr, "google_search")
    assert own["status"] != "ok" and own["previous"]["values"]["impressions"] == 3331 * 28
    assert web.post("/api/support/start", json={"client_id": pid, "reason": "проверка периодов"},
                    headers=H).status_code == 200
    seen = periods(web, "google_search")
    assert (seen["current"], seen["previous"], seen["changes"]) == (None, None, None)
    assert str(3331 * 28) not in stable_text(seen)
    hist = web.get("/api/site/health/history", params={"source": "google_search", "weeks": 13})
    assert hist.status_code == 200 and "3331" not in stable_text(hist.text)


# ---- разбор ответов с разрезом по дням ----------------------------------------------------------------------------

def test_metrika_daily_parses_days_and_refuses_garbage():
    seen = []

    def request(method, url, headers, body=None):
        seen.append(url)
        return 200, {"data": [{"dimensions": [{"name": "2026-12-01"}], "metrics": [5, 1]},
                              {"dimensions": [{"name": "2026-12-03"}], "metrics": [7, None]}],
                     "totals": [12, 1], "sampled": False}

    api = ya.YandexApi(request=request)
    got = api.metrika_daily("t", COUNTER, ["ym:s:visits", "ym:s:goal7reaches"], date(2026, 12, 1), date(2026, 12, 3))
    assert got == {"days": {"2026-12-01": [5, 1], "2026-12-03": [7, None]}, "sampled": False}
    q = {k: v[0] for k, v in parse_qs(urlsplit(seen[0]).query).items()}
    assert q["dimensions"] == "ym:s:date" and q["accuracy"] == "full" and q["date2"] == "2026-12-03"
    with pytest.raises(ya.ApiError):  # дата вне диапазона
        ya.YandexApi(request=lambda *a, **k: (200, {"data": [{"dimensions": [{"name": "2026-11-01"}],
                                                              "metrics": [1]}]})).metrika_daily(
            "t", COUNTER, ["ym:s:visits"], date(2026, 12, 1), date(2026, 12, 3))
    with pytest.raises(ya.ApiError) as e:  # диапазон длиннее предела отклоняется до запроса
        api.metrika_daily("t", COUNTER, ["ym:s:visits"], date(2025, 1, 1), date(2026, 12, 3))
    assert e.value.code == "bad_period" and len(seen) == 1


def test_gsc_and_ga4_daily_parse_days_and_refuse_garbage():
    def gsc(method, url, headers, body=None):
        assert body["dimensions"] == ["date"] and body["dataState"] == "final"
        rows = [{"keys": ["2026-12-01"], "impressions": 10, "clicks": 1, "ctr": 0.1, "position": 3.5}]
        if body.get("scope") == "generativeAi":
            rows = [{"keys": ["2026-12-02"], "impressions": 4, "clicks": 0, "ctr": 0.0}]
        return {"rows": rows}

    api = ga.GoogleApi(request=gsc)
    assert api.gsc_daily("t", "sc-domain:example.ru", "2026-12-01", "2026-12-03") == {
        "2026-12-01": {"impressions": 10, "clicks": 1, "ctr": 0.1, "avg_position": 3.5}}
    assert api.gsc_generative_daily("t", "sc-domain:example.ru", "2026-12-01", "2026-12-03") == {
        "2026-12-02": {"impressions": 4, "clicks": 0, "ctr": 0.0}}
    general = ga.GoogleApi(request=lambda *a, **k: {"rows": [{"keys": ["2026-12-01"], "impressions": 1, "clicks": 0,
                                                              "ctr": 0.0, "position": 2.0}]})
    with pytest.raises(ga.ApiError):  # позиция в генеративном ответе: параметр не подействовал
        general.gsc_generative_daily("t", "sc-domain:example.ru", "2026-12-01", "2026-12-03")
    ga4 = ga.GoogleApi(request=lambda *a, **k: {"rows": [
        {"dimensionValues": [{"value": "20261202"}], "metricValues": [{"value": "9"}, {"value": "8"}]}]})
    assert ga4.ga4_daily("t", "111", "2026-12-01", "2026-12-03") == {"2026-12-02": {"sessions": 9, "users": 8}}
    bad = ga.GoogleApi(request=lambda *a, **k: {"rows": [
        {"dimensionValues": [{"value": "2026-12-02"}], "metricValues": [{"value": "9"}, {"value": "8"}]}]})
    with pytest.raises(ga.ApiError):
        bad.ga4_daily("t", "111", "2026-12-01", "2026-12-03")


# ---- задание: догрузка и дни после нее ----------------------------------------------------------------------------

class FakeYandex:
    """Метрика по дням: visits по дням из словаря (нет дня = Метрика строки не прислала)."""

    def __init__(self, days=None):
        self.calls = []
        self.days = days
        self.fail = None

    def metrika_counter(self, token, counter):
        self.calls.append(("counter", token))
        if self.fail:
            raise self.fail
        return {"id": counter}

    def metrika_goals(self, token, counter):
        return []

    def metrika_daily(self, token, counter, metrics, first, last, filters=None):
        self.calls.append(("daily", first, last, filters))
        days = self.days if self.days is not None else {
            (first + timedelta(days=i)).isoformat(): 10 for i in range((last - first).days + 1)}
        return {"days": {d: [v if filters is None else v - 1] for d, v in days.items()}, "sampled": False}

    def webmaster_search_history(self, token, host_id, first, last):
        self.calls.append(("wm", first, last))
        keys = [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]
        return {"TOTAL_SHOWS": {k: 50.0 for k in keys}, "TOTAL_CLICKS": {k: 5.0 for k in keys},
                "AVG_SHOW_POSITION": {k: 3.0 for k in keys}}


def run_client(db, cid, gw, api, day=None):
    return md.collect_client(session_factory(), cid, (gw, api), None, Budget(60), today=day)


def test_first_run_backfills_depth_then_next_day_is_observed_and_complete_run_makes_no_call(web, db, client, gw):
    api = FakeYandex()
    t = today()
    counts = run_client(db, client, gw, api, day=t - timedelta(days=1))
    assert counts["ok"] == 2  # Метрика и Вебмастер (права на сайт подтверждены)
    rows = days_rows(db, client)
    assert len(rows) == md.DEPTH_DAYS and {r.origin for r in rows.values()} == {"backfilled"}
    assert rows[max(rows)].data == {"visits": 10, "visits_no_robots": 9, "leads": None, "leads_set": None}
    assert len(days_rows(db, client, "search")) == md.DEPTH_DAYS
    api.calls.clear()
    counts = run_client(db, client, gw, api, day=t)  # следующий день: читается только новый день
    daily = [c for c in api.calls if c[0] == "daily"]
    assert daily and all((c[1], c[2]) == (t - timedelta(days=3), t - timedelta(days=3)) for c in daily)
    assert days_rows(db, client)[t - timedelta(days=3)].origin == "observed"
    api.calls.clear()
    counts = run_client(db, client, gw, api, day=t)
    assert api.calls == [] and counts["complete"] == 2  # все дни есть: ни одного вызова


def test_days_without_rows_are_checked_once_and_refreshed_only_recent(web, db, client, gw):
    t = today()
    end = t - timedelta(days=3)
    api = FakeYandex(days={end.isoformat(): 4})  # Метрика прислала один день
    run_client(db, client, gw, api, day=t)
    rows = days_rows(db, client)
    assert len(rows) == md.DEPTH_DAYS and sum(1 for r in rows.values() if r.data) == 1
    api.calls.clear()
    run_client(db, client, gw, api, day=t)  # пустые последние дни перечитываются, старые пустые нет
    first = [c for c in api.calls if c[0] == "daily"][0]
    assert first[1] == end - timedelta(days=md.REFRESH_DAYS - 1) and first[2] == end


class GoalsYandex(FakeYandex):
    """Метрика с целью 7: заявок в день leads, визитов 50 (отличаются от записанных 10)."""

    def __init__(self, leads=2, goals=(7,), days=None):
        super().__init__(days)
        self.leads, self.goals = leads, goals

    def metrika_goals(self, token, counter):
        return [{"id": g} for g in self.goals]

    def metrika_daily(self, token, counter, metrics, first, last, filters=None):
        self.calls.append(("daily", first, last, filters))
        days = self.days if self.days is not None else {
            (first + timedelta(days=i)).isoformat(): 50 for i in range((last - first).days + 1)}
        return {"days": {d: [v] + [self.leads] * (len(metrics) - 1) for d, v in days.items()}, "sampled": False}


def choose_goal(db, ids="[7]"):
    db.execute(text("UPDATE site SET lead_goal_ids = :i, lead_goals_counter = :c"), {"i": ids, "c": COUNTER})
    db.commit()


def test_leads_of_recent_days_are_read_after_goals_were_chosen_and_nothing_else_changes(web, db, client, gw):
    from echo_api import lead_goals
    t = today()
    end = t - timedelta(days=3)
    run_client(db, client, gw, FakeYandex(), day=t)  # целей еще нет: у всех дней заявки пустые
    fp, other = lead_goals.fingerprint([7]), lead_goals.fingerprint([8])
    quiet, foreign = end - timedelta(days=2), end - timedelta(days=5)
    for d, data in ((quiet, {"visits": 0, "visits_no_robots": 0, "leads": None, "leads_set": None}),
                    (foreign, {"visits": 10, "visits_no_robots": 9, "leads": 5, "leads_set": other})):
        db.execute(update(SiteMetricHistory).where(SiteMetricHistory.day == d, SiteMetricHistory.source == "goals")
                   .values(data=data, origin="observed"))
    db.commit()
    before = {d: (dict(r.data), r.origin, r.fetched_at) for d, r in days_rows(db, client).items()}
    choose_goal(db)
    api = GoalsYandex()
    assert run_client(db, client, gw, api, day=t)["leads_filled"] == md.LEADS_BACK_DAYS - 1
    after = days_rows(db, client)
    assert set(after) == set(before)
    recent = {end - timedelta(days=i) for i in range(md.LEADS_BACK_DAYS)}
    for d, (data, origin, fetched) in before.items():
        want = dict(data)
        if d in recent and d != foreign:  # заполнено только пустое; день с заявками по другому набору не тронут
            want.update(leads=0 if d == quiet else 2, leads_set=fp)
        assert (after[d].data, after[d].origin, after[d].fetched_at) == (want, origin, fetched), d
    assert {(c[1], c[2]) for c in api.calls if c[0] == "daily"} == {(min(recent), end)}
    api.calls.clear()
    counts = run_client(db, client, gw, api, day=t)  # второй раз не читаем
    assert (counts["leads_filled"], counts["error"], api.calls) == (0, 0, [])


def test_filled_leads_stay_within_client_source_counter_and_day(web, db, client, gw):
    """Те же дни у другого клиента с тем же счетчиком, у прежнего счетчика, другого источника и оперативных чисел."""
    from test_metrika_collect import make_client
    t = today()
    end = t - timedelta(days=3)
    run_client(db, client, gw, FakeYandex(), day=t)
    other = make_client(db, 7, "TOKEN-O", COUNTER)
    blank = {"visits": 4, "visits_no_robots": 4, "leads": None, "leads_set": None}
    keys = [(other, "goals", str(COUNTER), "day"), (client, "goals", "555", "day"),
            (client, "goals", str(COUNTER), "fresh"), (client, "google_traffic", str(COUNTER), "day")]
    for cid, source, subject, grain in keys:
        db.add(SiteMetricHistory(client_id=cid, source=source, subject=subject, grain=grain, day=end,
                                 origin="observed", data=blank, fetched_at=now()))
    old = end - timedelta(days=md.LEADS_BACK_DAYS)  # старше 14 дней: не трогаем и день без визитов
    db.execute(update(SiteMetricHistory).where(SiteMetricHistory.day == old, SiteMetricHistory.source == "goals")
               .values(data=dict(blank, visits=0, visits_no_robots=0)))
    db.commit()
    choose_goal(db)
    assert run_client(db, client, gw, GoalsYandex(), day=t)["leads_filled"] == md.LEADS_BACK_DAYS
    db.expire_all()
    for cid, source, subject, grain in keys:
        assert md.day_rows(db, cid, source, subject, end, end, grain)[end].data == blank, (source, subject, grain)
    assert days_rows(db, client)[old].data["leads"] is None


def test_week_of_the_report_gets_leads_the_same_day_goals_were_chosen(web, db, client, gw):
    t = today()
    run_client(db, client, gw, FakeYandex(), day=t)
    choose_goal(db)
    run_client(db, client, gw, GoalsYandex(), day=t)
    db.expire_all()
    site, end = db.scalar(select(Site)), t - timedelta(days=3)
    for last in (end, end - timedelta(days=7)):  # неделя отчета и прошлая
        rows = md.day_rows(db, client, "goals", str(COUNTER), last - timedelta(days=6), last)
        got = md.aggregate("goals", rows, last - timedelta(days=6), last, site)
        assert (got["values"]["leads"], got["values"]["visits"]) == (14, 70)


@pytest.mark.parametrize("goals,leads", [((), 2), ((7,), None)])
def test_missing_goal_or_number_leaves_leads_empty(web, db, client, gw, goals, leads):
    t = today()
    run_client(db, client, gw, FakeYandex(), day=t)
    choose_goal(db)
    db.execute(update(SiteMetricHistory).where(SiteMetricHistory.day == t - timedelta(days=4),
                                               SiteMetricHistory.source == "goals")
               .values(data={"visits": 0, "visits_no_robots": 0, "leads": None, "leads_set": None}))
    db.commit()
    assert run_client(db, client, gw, GoalsYandex(goals=goals, leads=leads), day=t)["leads_filled"] == 0
    assert all(r.data["leads"] is None for r in days_rows(db, client).values())


def test_leads_are_not_read_without_goals_or_after_a_failed_read(web, db, client, gw):
    t = today()
    run_client(db, client, gw, FakeYandex(), day=t)
    api = GoalsYandex()
    run_client(db, client, gw, api, day=t)
    assert api.calls == []  # цели не выбраны
    choose_goal(db)
    api.fail = ya.ApiError("rate_limited")
    # новый день не прочитан: за заявками прошлых дней второй раз не идем
    counts = run_client(db, client, gw, api, day=t + timedelta(days=1))
    assert counts["error_rate_limited"] == 1 and [c[0] for c in api.calls].count("counter") == 1
    api.calls.clear()
    counts = run_client(db, client, gw, api, day=t)  # дни на месте, отказ на самих заявках
    assert counts["error_rate_limited"] == 1 and counts["error"] == 0
    assert all(r.data["leads"] is None for r in days_rows(db, client).values())


def test_only_days_with_visits_and_an_answer_are_filled(web, db, client, gw):
    from echo_api import lead_goals
    t = today()
    end = t - timedelta(days=3)
    run_client(db, client, gw, FakeYandex(), day=t)
    empty, broken = end - timedelta(days=12), end - timedelta(days=11)
    for d, data in ((empty, {}), (broken, [1])):  # «проверено, чисел нет» и ручная порча строки
        db.execute(update(SiteMetricHistory).where(SiteMetricHistory.day == d, SiteMetricHistory.source == "goals")
                   .values(data=data))
    db.commit()
    choose_goal(db)
    answered = end - timedelta(days=1)  # Метрика прислала строку только за один день
    site = db.scalar(select(Site))
    got = md.fill_leads(session_factory(), client, str(COUNTER), lead_goals.chosen(site),
                        (gw, GoalsYandex(days={answered.isoformat(): 50})), {}, Budget(60), t)
    rows = days_rows(db, client)
    assert got == 1 and rows[answered].data["leads"] == 2
    assert rows[empty].data == {} and rows[broken].data == [1]  # пустой день не стал нулем заявок
    assert rows[end].data == {"visits": 10, "visits_no_robots": 9, "leads": None, "leads_set": None}


def test_leads_are_not_read_when_yandex_is_off_stopped_or_disconnected(web, db, client, gw):
    t = today()
    run_client(db, client, gw, FakeYandex(), day=t)
    choose_goal(db)
    off = md.collect_client(session_factory(), client, None, None, Budget(60), today=t)
    assert (off["error"], off["leads_filled"]) == (0, 0)
    api = GoalsYandex()

    def rejected(*a):
        raise ya.ApiError("token_rejected")

    api.webmaster_search_history = rejected
    counts = run_client(db, client, gw, api, day=t + timedelta(days=1))
    assert counts["error_token_rejected"] == 1 and counts["leads_filled"] == 0  # токен общий: дальше не спрашиваем
    db.execute(update(Connection).values(status="needs_action"))
    db.commit()
    counts = run_client(db, client, gw, GoalsYandex(), day=t)
    assert (counts["error"], counts["leads_filled"]) == (0, 0)


def test_leads_read_for_a_changed_counter_are_not_written(web, db, client, gw):
    t = today()
    run_client(db, client, gw, FakeYandex(), day=t)
    choose_goal(db)
    api = GoalsYandex()
    real = api.metrika_goals

    def goals(token, counter):
        db.execute(text("UPDATE site SET metrika_counter_id = 5"))
        db.commit()
        return real(token, counter)

    api.metrika_goals = goals
    assert run_client(db, client, gw, api, day=t)["leads_filled"] == 0
    assert all(r.data["leads"] is None for r in days_rows(db, client).values())


def test_leads_written_by_another_run_meanwhile_are_kept(web, db, client, gw):
    t = today()
    end = t - timedelta(days=3)
    run_client(db, client, gw, FakeYandex(), day=t)
    choose_goal(db)
    api = GoalsYandex()
    real = api.metrika_goals

    def goals(token, counter):
        put(db, client, "goals", end, end, lambda i: {"visits": 11, "leads": 9, "leads_set": 1})
        return real(token, counter)

    api.metrika_goals = goals
    assert run_client(db, client, gw, api, day=t)["leads_filled"] == md.LEADS_BACK_DAYS - 1
    assert days_rows(db, client)[end].data == {"visits": 11, "leads": 9, "leads_set": 1}


class DatedYandex(FakeYandex):
    """Метрика с целями goals: {номер: (источник, {день: заявок})}; день без заявок отдает 0, как настоящая Метрика и за
    дни, когда цели еще не было."""

    def __init__(self, goals):
        super().__init__()
        self.goals = goals

    def metrika_goals(self, token, counter):
        return [{"id": g, "source": source} for g, (source, _) in self.goals.items()]

    def metrika_daily(self, token, counter, metrics, first, last, filters=None):
        self.calls.append(("daily", first, last, filters))
        ids = [int(m.removeprefix("ym:s:goal").removesuffix("reaches")) for m in metrics[1:]]
        days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
        return {"days": {d.isoformat(): [10] + [self.goals[i][1].get(d, 0) for i in ids] for d in days},
                "sampled": False}


def auto_goals(db, ids):
    """Набор целей взял сервер."""
    from echo_api import lead_goals
    db.execute(text("UPDATE site SET lead_goal_ids = :i, lead_goals_counter = :c, lead_goals_auto = :a"),
               {"i": json.dumps(ids), "c": COUNTER, "a": str(lead_goals.fingerprint(ids))})
    db.commit()


def hole(db, day):
    """Пустой день в хвосте: обычный сбор перечитает его вместе с соседними днями."""
    db.execute(update(SiteMetricHistory).where(SiteMetricHistory.day == day, SiteMetricHistory.source == "goals")
               .values(data={}))
    db.commit()


def leads_of(db, cid, end, n=md.LEADS_BACK_DAYS):
    """Заявки последних n дней до end по порядку."""
    rows = days_rows(db, cid)
    return [rows[end - timedelta(days=i)].data["leads"] for i in reversed(range(n))]


@pytest.mark.parametrize("reread", [False, True])
def test_zero_leads_before_the_goal_could_count_are_no_data(web, db, client, gw, reread):
    """Цель завели вручную: за прошлые дни Метрика отдает 0, но это «нет данных». Ноль измерен с дня, когда цель
    увидели: 3 дня до него Метрика тоже отдает нулем. Перечитали день с отметкой: она остается."""
    t = today() - timedelta(days=5)
    end = t - timedelta(days=3)
    run_client(db, client, gw, FakeYandex(), day=t)
    auto_goals(db, [7])
    api = DatedYandex({7: ("user", {})})
    hole(db, end)  # человек или сервер выбрали цель до ночного чтения: день end читается уже с ней
    run_client(db, client, gw, api, day=t)
    assert leads_of(db, client, end) == [None] * 14
    if reread:
        hole(db, end - timedelta(days=2))
    for i in range(1, 6):
        run_client(db, client, gw, api, day=t + timedelta(days=i))
        zeros = max(0, i - 2)
        assert leads_of(db, client, end + timedelta(days=i)) == [None] * (14 - zeros) + [0] * zeros


@pytest.mark.parametrize("weekday", range(7))
def test_report_never_grows_from_the_week_the_goal_appeared(web, db, client, gw, weekday):
    """Цель создали в любой день недели W: в отчетах за W и W+1 нет ни ложного нуля, ни роста с него (Issue #2086)."""
    from echo_api import weekly_report as wr
    monday = today() - timedelta(days=today().weekday() + 21)
    born = monday + timedelta(days=weekday)
    run_client(db, client, gw, FakeYandex(), day=born - timedelta(days=1))
    choose_goal(db)
    after = {monday + timedelta(days=7 + i): 2 for i in range(7)}
    api = DatedYandex({7: ("user", after)})
    reports = {}
    for i in range(weekday, 17):
        night = monday + timedelta(days=i)
        run_client(db, client, gw, api, day=night)
        if i in (9, 16):  # среды после W и W+1
            db.expire_all()
            week = monday + timedelta(days=0 if i == 9 else 7)
            changes = wr._source_numbers(wr.Ctx(db, client, week, night, now(), False), "goals")["changes"]["leads"]
            reports[i] = (changes["now"], changes["before"])
            db.rollback()
    # цель создали в понедельник до ночного чтения: вся неделя W уже с ней, ноль честный
    assert reports == {9: (0 if weekday == 0 else None, None), 16: (14, 0 if weekday == 0 else None)}


def test_spoiled_leads_do_not_stop_the_client(web, db, client, gw):
    t = today()
    end = t - timedelta(days=3)
    auto_goals(db, [7])
    api = DatedYandex({7: ("auto", {end: 2})})
    run_client(db, client, gw, api, day=t)
    for day, holed in ((end, True), (end - timedelta(days=1), False)):
        db.execute(update(SiteMetricHistory).where(SiteMetricHistory.day == day, SiteMetricHistory.source == "goals")
                   .values(data={"visits": 3, "leads": "x", "leads_set": 1}))
        db.commit()
        if holed:
            hole(db, end - timedelta(days=2))
        assert run_client(db, client, gw, api, day=t)["error"] == 0
    assert leads_of(db, client, end, 2) == [0, 2]


def test_zero_leads_after_the_first_lead_are_measured(web, db, client, gw):
    t = today()
    end = t - timedelta(days=3)
    run_client(db, client, gw, FakeYandex(), day=t)
    choose_goal(db)
    run_client(db, client, gw, DatedYandex({7: ("user", {end - timedelta(days=4): 9})}), day=t)
    assert leads_of(db, client, end) == [None] * 9 + [9, 0, 0, 0, 0]


@pytest.mark.parametrize("case", ["auto", "old_lead", "other_set", "other_counter", "other_client", "empty_lead"])
def test_quiet_two_weeks_are_zero_only_when_the_goal_is_known_to_be_older(web, db, client, gw, case):
    """Автоцель Метрики или заявка по этому же набору раньше в разрезах: ноль честный. Чужой набор, прежний счетчик и
    день без заявок ничего не доказывают."""
    from echo_api import lead_goals
    from echo_api.models import SiteTrafficDay
    t = today()
    end = t - timedelta(days=3)
    run_client(db, client, gw, FakeYandex(), day=t)
    choose_goal(db)
    if case != "auto":
        from test_metrika_collect import make_client
        fp = lead_goals.fingerprint([8] if case == "other_set" else [7])
        owner = make_client(db, 7, "TOKEN-O", COUNTER) if case == "other_client" else client
        db.add(SiteTrafficDay(client_id=owner, subject="555" if case == "other_counter" else str(COUNTER),
                              day=end - timedelta(days=60), bucket="total", system="", visits=5,
                              leads=0 if case == "empty_lead" else 1, leads_set=fp, fetched_at=now()))
        db.commit()
    run_client(db, client, gw, DatedYandex({7: ("auto" if case == "auto" else "user", {})}), day=t)
    assert leads_of(db, client, end) == ([0] * 14 if case in ("auto", "old_lead") else [None] * 14)


def test_set_with_one_goal_made_by_hand_is_not_auto(web, db, client, gw):
    t = today()
    run_client(db, client, gw, FakeYandex(), day=t)
    choose_goal(db, "[7, 8]")
    run_client(db, client, gw, DatedYandex({7: ("auto", {}), 8: ("user", {})}), day=t)
    assert leads_of(db, client, t - timedelta(days=3)) == [None] * 14


def test_quiet_days_without_visits_do_not_prove_the_goal(web, db, client, gw):
    """День без визитов это ноль заявок, но цель он не подтверждает: до первой заявки дальше «нет данных»."""
    t = today() - timedelta(days=5)
    end = t - timedelta(days=3)
    run_client(db, client, gw, FakeYandex(), day=t)
    quiet = end - timedelta(days=7)
    db.execute(update(SiteMetricHistory).where(SiteMetricHistory.day == quiet, SiteMetricHistory.source == "goals")
               .values(data={"visits": 0, "visits_no_robots": 0, "leads": None, "leads_set": None}))
    db.commit()
    choose_goal(db)
    api = DatedYandex({7: ("user", {end - timedelta(days=2): 4})})
    for i in range(6):
        run_client(db, client, gw, api, day=t + timedelta(days=i))
    assert leads_of(db, client, end) == [None] * 6 + [0] + [None] * 4 + [4, 0, 0]


def test_first_backfill_does_not_write_zero_leads_for_half_a_year(web, db, client, gw):
    """Новый клиент, цель заведена вручную: первая же догрузка за полгода."""
    t = today()
    end = t - timedelta(days=3)
    choose_goal(db)
    run_client(db, client, gw, DatedYandex({7: ("user", {end - timedelta(days=30): 1})}), day=t)
    got = leads_of(db, client, end, md.DEPTH_DAYS)
    assert got == [None] * (md.DEPTH_DAYS - 31) + [1] + [0] * 30


def test_new_auto_goal_does_not_hide_leads(web, db, client, gw):
    """К форме добавился мессенджер: дни прежнего набора сервера переходят на новый, заявки видны."""
    from test_metrika_collect import make_client

    from echo_api import lead_goals
    t = today()
    end = t - timedelta(days=3)
    form = {end - timedelta(days=i): 2 for i in range(20)}
    auto_goals(db, [7])
    run_client(db, client, gw, DatedYandex({7: ("auto", form)}), day=t)
    before = {d: (r.origin, r.fetched_at) for d, r in days_rows(db, client).items()}
    auto_goals(db, [7, 8])
    db.execute(update(SiteMetricHistory).where(SiteMetricHistory.day == end - timedelta(days=16),
                                               SiteMetricHistory.source == "goals").values(data=[1]))
    db.commit()
    other = make_client(db, 7, "TOKEN-O", COUNTER)  # соседний клиент со своим набором ни на что не влияет
    db.execute(text("UPDATE site SET lead_goal_ids = '[9]' WHERE client_id = :c"), {"c": other})
    db.execute(text("UPDATE site SET lead_goal_ids = lead_goal_ids WHERE client_id = :c"), {"c": client})
    db.commit()
    api = DatedYandex({7: ("auto", form), 8: ("auto", {end: 3})})
    assert run_client(db, client, gw, api, day=t)["leads_filled"] == 14
    assert leads_of(db, client, end) == [2] * 13 + [5]
    rows = days_rows(db, client)
    fp = lead_goals.fingerprint([7, 8])
    recent = [end - timedelta(days=i) for i in range(14)]
    assert {rows[d].data["leads_set"] for d in recent} == {fp}
    assert rows[end - timedelta(days=14)].data["leads_set"] == lead_goals.fingerprint([7])  # глубже не пересчитываем
    assert {d: (r.origin, r.fetched_at) for d, r in rows.items()} == before
    assert {rows[d].data["visits"] for d in recent} == {10}
    api.calls.clear()
    assert run_client(db, client, gw, api, day=t)["leads_filled"] == 0 and api.calls == []


def test_new_hand_made_goal_keeps_measured_zeros_of_the_previous_set(web, db, client, gw):
    from echo_api import lead_goals
    t = today()
    end = t - timedelta(days=3)
    auto_goals(db, [7])
    run_client(db, client, gw, DatedYandex({7: ("auto", {})}), day=t)
    auto_goals(db, [7, 8])
    run_client(db, client, gw, DatedYandex({7: ("auto", {}), 8: ("user", {end: 4})}), day=t)
    assert leads_of(db, client, end) == [0] * 13 + [4]
    rows = days_rows(db, client)  # и кабинет их показывает: дни переведены на нынешний набор
    assert {rows[end - timedelta(days=i)].data["leads_set"] for i in range(14)} == {lead_goals.fingerprint([7, 8])}


@pytest.mark.parametrize("ids,auto,leads", [([7], False, 0), ([8], False, None), ([7, 8], True, 0)])
def test_days_missed_after_the_goal_was_counted_are_zero(web, db, client, gw, ids, auto, leads):
    """Сбор пропустил ночи: цель уже считала (тот же выбор человека или прежний набор сервера), значит ноль измерен."""
    t = today() - timedelta(days=4)
    end = t - timedelta(days=3)
    api = DatedYandex({7: ("user", {end: 1}), 8: ("user", {})})
    (auto_goals if auto else choose_goal)(db, [7] if auto else "[7]")
    run_client(db, client, gw, api, day=t)
    (auto_goals if auto else choose_goal)(db, ids if auto else json.dumps(ids))
    api.goals = {g: (source, {}) for g, (source, _) in api.goals.items()}
    run_client(db, client, gw, api, day=t + timedelta(days=4))
    assert leads_of(db, client, end + timedelta(days=4), 4) == [leads] * 4


@pytest.mark.parametrize("ids,value,want", [([7], 1, 1), ([8], 5, 5), ([8], 6, 6), ([8], 4, 5)])
def test_usual_reread_takes_the_new_number_unless_the_server_set_lost_leads(web, db, client, gw, ids, value, want):
    """Обычный сбор перечитал день с 5 заявками. Тот же набор: Метрика уточнила число, оно новое. Другой набор сервера:
    новое, если не меньше. День старше 14: дочитывание заявок его не касается."""
    from echo_api import lead_goals
    t = today()
    end = t - timedelta(days=20)
    auto_goals(db, [7])
    run_client(db, client, gw, DatedYandex({7: ("auto", {end: 5})}), day=t)
    hole(db, end - timedelta(days=2))
    auto_goals(db, ids)
    api = DatedYandex({ids[0]: ("auto", {end: value})})
    counts = run_client(db, client, gw, api, day=t)
    kept = days_rows(db, client)[end].data
    assert counts["error"] == 0
    assert (kept["leads"], kept["leads_set"]) == (want, lead_goals.fingerprint([7] if value == 4 else ids))


def test_day_with_leads_absent_from_the_answer_is_kept(web, db, client, gw):
    t = today()
    end = t - timedelta(days=3)
    choose_goal(db)
    run_client(db, client, gw, DatedYandex({7: ("auto", {end: 5})}), day=t)
    gone = end - timedelta(days=2)
    hole(db, gone)
    counts = run_client(db, client, gw, GoalsYandex(days={(end - timedelta(days=1)).isoformat(): 10}), day=t)
    assert counts["error"] == 0 and days_rows(db, client)[end].data["leads"] == 5


@pytest.mark.parametrize("value", [None, 0, 4])
def test_recorded_leads_are_never_lowered_or_emptied(web, db, client, gw, value):
    """Новый набор сервера дает за записанный день меньше или ничего: прежние 5 заявок остаются в базе."""
    from echo_api import lead_goals
    t = today()
    end = t - timedelta(days=3)
    auto_goals(db, [7])
    run_client(db, client, gw, DatedYandex({7: ("auto", {end: 5})}), day=t)
    auto_goals(db, [8])
    hole(db, end - timedelta(days=2))  # и при обычном сборе прежнее число не теряется
    run_client(db, client, gw, DatedYandex({8: ("auto", {end: value})}), day=t)
    kept = days_rows(db, client)[end].data
    assert (kept["leads"], kept["leads_set"]) == (5, lead_goals.fingerprint([7]))


def test_days_of_another_set_are_not_recounted_after_human_choice(web, db, client, gw):
    """Выбор человека: дни прежнего набора не пересчитываются; и когда он успел, пока шло чтение."""
    from echo_api import lead_goals
    t = today()
    end = t - timedelta(days=3)
    choose_goal(db)
    run_client(db, client, gw, DatedYandex({7: ("auto", {end: 2})}), day=t)
    choose_goal(db, "[7, 8]")
    api = DatedYandex({7: ("auto", {end: 2}), 8: ("auto", {end: 3})})
    assert run_client(db, client, gw, api, day=t)["leads_filled"] == 0 and api.calls == []
    auto_goals(db, [7, 8])
    real = api.metrika_goals

    def goals(token, counter):
        db.execute(text("UPDATE site SET lead_goal_ids = '[8]', lead_goals_auto = NULL"))
        db.commit()
        return real(token, counter)

    api.metrika_goals = goals
    assert run_client(db, client, gw, api, day=t)["leads_filled"] == 0
    assert days_rows(db, client)[end].data["leads_set"] == lead_goals.fingerprint([7])


def test_human_choice_replaces_leads_in_the_usual_reread(web, db, client, gw):
    """Обычный сбор перечитал день: действует число по выбору человека, даже если оно меньше."""
    t = today()
    end = t - timedelta(days=3)
    choose_goal(db)
    run_client(db, client, gw, DatedYandex({7: ("auto", {end: 5})}), day=t)
    hole(db, end - timedelta(days=2))
    choose_goal(db, "[8]")
    run_client(db, client, gw, DatedYandex({8: ("auto", {end: 1})}), day=t)
    assert days_rows(db, client)[end].data["leads"] == 1


def test_metrika_limit_does_not_cost_the_client_webmaster_days(web, db, client, gw):
    """Пределы у Метрики и Вебмастера свои (Issue #1777): аккаунт без отчетов не лишает его клиентов чисел поиска."""
    api = FakeYandex()
    api.fail = ya.ApiError("rate_limited")
    counts = run_client(db, client, gw, api)
    assert counts["error_rate_limited"] == counts["ok"] == 1 and counts["skipped"] == 0
    assert days_rows(db, client) == {} and len(days_rows(db, client, "search")) == md.DEPTH_DAYS


def test_service_error_writes_nothing_and_revoked_connection_is_skipped(web, db, client, gw):
    api = FakeYandex()
    api.fail = ya.ApiError("token_rejected")
    counts = run_client(db, client, gw, api)
    assert days_rows(db, client) == {}
    assert counts["error_token_rejected"] == counts["skipped"] == 1  # Вебмастер после отказа токена не вызывается
    assert db.get(SiteMetric, (client, "goals")) is None  # экран «Здоровье сайта» заданием не меняется
    api.fail = None
    db.execute(text("UPDATE connection SET status = 'revoked' WHERE provider = 'yandex'"))
    db.commit()
    assert run_client(db, client, gw, api) == Counter()  # отключено: нечего читать


def test_subject_change_starts_new_backfill_and_old_days_stay_apart(web, db, client, gw):
    api = FakeYandex()
    first = run_client(db, client, gw, api)
    assert first["ok"] == 2, first
    assert {r.subject for r in days_rows(db, client).values()} == {str(COUNTER)}
    db.execute(text("UPDATE site SET metrika_counter_id = 222"))
    db.commit()
    api.calls.clear()
    run_client(db, client, gw, api)
    subjects = Counter(db.scalars(select(SiteMetricHistory.subject).where(SiteMetricHistory.source == "goals")))
    assert subjects == {str(COUNTER): md.DEPTH_DAYS, "222": md.DEPTH_DAYS}
    assert periods(web)["current"]["values"]["visits"] == 280  # только новый счетчик


def test_webmaster_collector_writes_observed_days_from_same_answer(web, db, gw):
    from test_webmaster_collect import FakeSite, FakeWm, setup_client

    from echo_api import webmaster_collect as wc
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    wc.run(session_factory(), gw, api, fetch=FakeSite())
    rows = days_rows(db, cid, "search")
    assert len(rows) == wc.SEARCH_WINDOW_DAYS and {r.origin for r in rows.values()} == {"observed"}
    assert next(iter(rows.values())).data == {"impressions": 100, "clicks": 7, "avg_position": 4.5}
    assert [n for n in api.names() if n == "history"] == ["history"]  # тот же один вызов истории


@pytest.mark.parametrize("broken", [{"TOTAL_CLICKS": None}, {"TOTAL_CLICKS": {}}, {"AVG_SHOW_POSITION": {}}])
def test_webmaster_collector_skips_days_when_indicator_lost_whole(web, db, gw, broken):
    # С7 приемки PR 681: та же проверка, что в задании дня (md.search_history_whole); окно сборщик пишет как раньше
    from test_webmaster_collect import FakeSite, FakeWm, setup_client

    from echo_api import webmaster_collect as wc

    class Lost(FakeWm):
        def webmaster_search_history(self, token, host_id, date_from, date_to):
            return {**super().webmaster_search_history(token, host_id, date_from, date_to), **broken}

    cid, _ = setup_client(web, db, gw)
    wc.run(session_factory(), gw, Lost(), fetch=FakeSite())
    assert days_rows(db, cid, "search") == {}
    assert db.scalar(select(SiteMetric).where(SiteMetric.client_id == cid, SiteMetric.source == "search")) is not None


def test_search_history_whole_is_one_rule():
    full = {"TOTAL_SHOWS": {"2026-12-01": 5}, "TOTAL_CLICKS": {"2026-12-01": 1}, "AVG_SHOW_POSITION": {"2026-12-01": 3}}
    assert md.search_history_whole(full)
    assert md.search_history_whole({"TOTAL_SHOWS": {}, "TOTAL_CLICKS": {}, "AVG_SHOW_POSITION": {}})  # чисел нет
    assert md.search_history_whole({**full, "TOTAL_SHOWS": {"2026-12-01": 0}, "AVG_SHOW_POSITION": {}})  # без показов
    assert not md.search_history_whole({**full, "TOTAL_CLICKS": None})
    assert not md.search_history_whole({**full, "TOTAL_CLICKS": {}})
    assert not md.search_history_whole({**full, "AVG_SHOW_POSITION": {}})


def test_token_health_runs_day_job_and_reports_only_our_failures(monkeypatch):
    from echo_api import article_results, google_metrics, metrika_collect, token_health, webmaster_collect
    monkeypatch.setattr("echo_api.threads_access.daily", lambda *a, **k: Counter())  # профили Threads (#1133)
    monkeypatch.setattr("echo_api.database.session_factory", lambda: None)
    monkeypatch.setattr(token_health, "run", lambda *a, **k: Counter(ok=1))
    order = []
    for mod, mark in ((google_metrics, "g"), (metrika_collect, "m"), (webmaster_collect, "w"), (article_results, "a")):
        monkeypatch.setattr(mod, "run", lambda *a, _m=mark, **k: order.append(_m) or Counter())
    monkeypatch.setattr("echo_api.index_gate.run", lambda *a, **k: Counter())  # калитка (#609) отдельно
    monkeypatch.setattr("echo_api.repo_health.run", lambda *a, **k: Counter())  # доступы к репозиторию (#824)
    monkeypatch.setattr("echo_api.article_contribution.run", lambda *a, **k: Counter())  # вклад статей (#604)
    monkeypatch.setattr("echo_api.article_reading.run", lambda *a, **k: Counter())  # чтение статей (#858)
    monkeypatch.setattr("echo_api.post_results.run", lambda *a, **k: Counter())  # отклик постов (#1131)
    monkeypatch.setattr("echo_api.page_watch.run", lambda *a, **k: Counter())  # проверка страниц (1344)
    monkeypatch.setattr("echo_api.search_problems.run", lambda *a, **k: Counter())  # причины поиска (355)
    monkeypatch.setattr("echo_api.page_check.run", lambda *a, **k: Counter())  # своя проверка страниц (1768)
    monkeypatch.setattr("echo_api.fresh_numbers.run", lambda *a, **k: Counter())  # оперативные числа (937)
    monkeypatch.setattr(md, "run", lambda *a, **k: order.append("d") or Counter(ok=3, error_rate_limited=1))
    sent = []
    monkeypatch.setattr(token_health.alerts, "send", lambda m: sent.append(m) or True)
    assert token_health.main() == 0 and sorted(order) == list("adgmw")
    assert sent == []  # лимит сервиса не сбой: завтра заново
    monkeypatch.setattr(md, "run", lambda *a, **k: Counter(client_failed=1))
    assert token_health.main() == 1 and len(sent) == 1


class FakeGoogleDays:
    def __init__(self):
        self.calls = []
        self.reject_once = False

    def _hit(self, kind, token, first, last):
        self.calls.append((kind, token, first, last))
        if self.reject_once:
            self.reject_once = False
            raise ga.ApiError("token_rejected")

    def gsc_daily(self, token, site_url, first, last):
        self._hit("gsc", token, first, last)
        return {first: {"impressions": 20, "clicks": 2, "ctr": 0.1, "avg_position": 3.0}}

    def gsc_generative_daily(self, token, site_url, first, last):
        self._hit("gen", token, first, last)
        raise ga.ApiError("unavailable")  # разрез по дате генеративного поиска не принят: чисел нет, остальное идет

    def ga4_daily(self, token, prop, first, last):
        self._hit("ga4", token, first, last)
        return {last: {"sessions": 9, "users": 8}}


def test_google_days_of_access_by_link_are_filtered_by_domain(web, db, gw, genv, ggw):  # noqa: F811
    """Доступ по ссылке (решение 1241): дневные числа GA4 тоже только этого домена."""
    class Api(FakeGoogleDays):
        domains = []

        def ga4_daily(self, token, prop, first, last, domain=None):
            self.domains.append(domain)
            return super().ga4_daily(token, prop, first, last)

    sign_in(web)
    connect(web, None, ggw)
    cid = cid_of(db)
    db.add(Site(client_id=cid, url="https://example.ru", engine="wordpress", gsc_site_url="sc-domain:example.ru",
                ga4_property_id="111"))
    db.execute(update(Connection).where(Connection.provider == "google").values(delegated_domain="example.ru"))
    db.commit()
    api = Api()
    md.collect_client(session_factory(), cid, None, (ggw, api), Budget(60))
    assert api.domains and set(api.domains) == {"example.ru"}


def test_google_days_backfill_with_one_token_refresh_and_failed_source_isolated(web, db, gw, genv, ggw):  # noqa: F811
    sign_in(web)
    connect(web, None, ggw)
    cid = cid_of(db)
    db.add(Site(client_id=cid, url="https://example.ru", engine="wordpress", gsc_site_url="sc-domain:example.ru",
                ga4_property_id="111"))
    db.commit()
    api = FakeGoogleDays()
    api.reject_once = True
    counts = md.collect_client(session_factory(), cid, None, (ggw, api), Budget(60))
    assert counts["ok"] == 2 and counts["error_unavailable"] == 1 and ggw.refreshed == 1
    gsc = days_rows(db, cid, "google_search")
    assert len(gsc) == md.DEPTH_DAYS and sum(1 for r in gsc.values() if r.data) == 1
    assert {r.origin for r in gsc.values()} == {"backfilled"}
    assert days_rows(db, cid, "google_genai") == {}
    assert days_rows(db, cid, "google_traffic")[today() - timedelta(days=1)].data == {"sessions": 9, "users": 8}
    assert all(c[1] != "ya29.G-ACCESS-SECRET" for c in api.calls[1:])  # после 401 новый токен


def test_start_period_takes_start_from_open_service_package(web, db, client):
    from echo_api.models import ServicePackage
    end = today() - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=29), end, lambda i: {"visits": 3})
    db.add(ServicePackage(client_id=client, plan_title="Тест", articles_per_month=4, term_months=6,
                          started_on=end - timedelta(days=29)))
    db.commit()
    body = periods(web, period="start")
    assert body["status"] == "ok" and body["current"]["from"] == (end - timedelta(days=29)).isoformat()
    assert body["current"]["values"]["visits"] == 90 and body["no_control"] is True


def test_full_service_hold_stops_day_job(web, db, client, gw):
    db.execute(text("UPDATE client SET status = 'closed' WHERE id = :c"), {"c": client})
    db.commit()
    api = FakeYandex()
    assert run_client(db, client, gw, api) == Counter(service_hold=1) and api.calls == []


# ---- замечания приемки на eaf4ae0 ---------------------------------------------------------------------------------

def test_webmaster_answer_without_indicator_writes_nothing_and_is_read_again(web, db, client, gw):
    class NoClicks(FakeYandex):
        def webmaster_search_history(self, token, host_id, first, last):
            got = super().webmaster_search_history(token, host_id, first, last)
            got["TOTAL_CLICKS"] = None  # показателя нет в ответе целиком
            return got

    counts = run_client(db, client, gw, NoClicks())
    assert counts["error_bad_response"] == 1 and days_rows(db, client, "search") == {}
    run_client(db, client, gw, FakeYandex())
    assert len(days_rows(db, client, "search")) == md.DEPTH_DAYS  # на следующий запуск читается вся глубина


def test_empty_answer_does_not_mark_whole_range_checked(web, db, client, gw):
    counts = run_client(db, client, gw, FakeYandex(days={}))
    assert counts["empty_response"] == 1 and days_rows(db, client) == {}


def test_empty_day_does_not_overwrite_written_numbers(web, db, client, gw):
    t = today()
    end = t - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=md.DEPTH_DAYS - 1), end, lambda i: {"visits": 5},
        skip={end - timedelta(days=100)})  # дыра: читается диапазон от нее
    api = FakeYandex(days={(end - timedelta(days=100)).isoformat(): 1})
    run_client(db, client, gw, api, day=t)
    rows = days_rows(db, client)
    assert rows[end - timedelta(days=100)].data["visits"] == 1
    assert rows[end - timedelta(days=50)].data["visits"] == 5  # дня нет в ответе: числа остались


def test_webmaster_retry_after_is_respected_and_set_on_429(web, db, client, gw):
    from echo_api.models import WmSync
    db.add(WmSync(client_id=client, host_id="https:example.ru:443", retry_after_at=now() + timedelta(hours=1)))
    db.commit()
    api = FakeYandex()
    counts = run_client(db, client, gw, api)
    assert counts["wm_retry_after"] == 1 and not [c for c in api.calls if c[0] == "wm"]
    db.execute(text("UPDATE wm_sync SET retry_after_at = NULL"))
    db.commit()

    class Limited(FakeYandex):
        def webmaster_search_history(self, token, host_id, first, last):
            raise ya.ApiError("rate_limited", retry_after=300)

    db.execute(text("DELETE FROM site_metric_history"))
    db.commit()
    counts = run_client(db, client, gw, Limited())
    db.expire_all()
    until = db.scalar(select(WmSync.retry_after_at))
    assert counts["error_rate_limited"] == 1 and until is not None and until > now() + timedelta(seconds=250)


def test_start_period_needs_28_days_since_start(web, db, client):
    end = today() - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=40), end, lambda i: {"visits": 7})
    assert md.periods(db, client, "goals", "start", start=end)["reason"] == "too_early"  # один день не месяц
    assert md.periods(db, client, "goals", "start", start=end - timedelta(days=26))["reason"] == "too_early"
    assert md.periods(db, client, "goals", "start", start=end - timedelta(days=27))["status"] == "ok"


def test_start_date_survives_package_replacement_but_not_ended_package(web, db, client):
    from echo_api.models import ServicePackage
    t = today()
    old = ServicePackage(client_id=client, plan_title="A", articles_per_month=4, term_months=6,
                         started_on=t - timedelta(days=200), closed_at=now() - timedelta(days=10),
                         closed_reason="replaced", created_at=now() - timedelta(days=200))
    db.add(old)
    db.commit()
    db.add(ServicePackage(client_id=client, plan_title="B", articles_per_month=8, term_months=6,
                          started_on=t - timedelta(days=10), created_at=now()))
    db.commit()
    assert md.start_date(db, client) == t - timedelta(days=200)  # смена тарифа не сбрасывает «с начала»
    old.closed_reason = "ended"
    db.commit()
    assert md.start_date(db, client) == t - timedelta(days=10)  # пакет был снят: новый пакет это новое начало


def test_webmaster_shows_without_any_click_points_is_bad_response(web, db, client, gw):
    class EmptyClicks(FakeYandex):
        def webmaster_search_history(self, token, host_id, first, last):
            got = super().webmaster_search_history(token, host_id, first, last)
            got["TOTAL_CLICKS"] = {}  # показатель есть, но без единой точки
            return got

    counts = run_client(db, client, gw, EmptyClicks())
    assert counts["error_bad_response"] == 1 and days_rows(db, client, "search") == {}


def test_package_replaced_before_its_start_gives_no_start_date(web, db, client):
    from echo_api.models import ServicePackage
    t = today()
    db.add(ServicePackage(client_id=client, plan_title="A", articles_per_month=4, term_months=6,
                          started_on=t - timedelta(days=60), closed_at=now() - timedelta(days=88),
                          closed_reason="replaced", created_at=now() - timedelta(days=90)))
    db.commit()
    db.add(ServicePackage(client_id=client, plan_title="B", articles_per_month=4, term_months=6,
                          started_on=t - timedelta(days=30), created_at=now() - timedelta(days=88)))
    db.commit()
    assert md.start_date(db, client) == t - timedelta(days=30)  # перенос старта: A так и не начинался


def test_start_before_read_history_has_own_reason(web, db, client):
    end = today() - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=40), end, lambda i: {"visits": 7})
    got = md.periods(db, client, "goals", "start", start=end - timedelta(days=100))
    assert (got["status"], got["reason"]) == ("no_data", "start_before_history")


# ---- день без строки между днями с числами (решение 805) ----------------------------------------------------------

def test_zero_gaps_only_between_days_with_numbers():
    d = date(2026, 10, 1)
    days = {d + timedelta(days=i): None for i in range(10)}
    days[d + timedelta(days=3)] = {"visits": 2}
    days[d + timedelta(days=7)] = {"visits": 1}
    got = md.zero_gaps(days, {"visits": 0})
    assert [got[d + timedelta(days=i)] for i in range(3)] == [None, None, None]  # до первой строки: чисел нет
    assert [got[d + timedelta(days=i)] for i in (4, 5, 6)] == [{"visits": 0}] * 3  # между строками: ноль сервиса
    assert [got[d + timedelta(days=i)] for i in (8, 9)] == [None, None]  # после последней: данные могут прийти
    # самый ранний день с числами в базе раньше ответа: дни ответа до первой строки тоже ноль
    got = md.zero_gaps(days, {"visits": 0}, known=frozenset({d - timedelta(days=1)}))
    assert [got[d + timedelta(days=i)] for i in range(3)] == [{"visits": 0}] * 3
    # день с числами в базе, за который ответ строки не прислал, нулем не становится (защита решения 148)
    got = md.zero_gaps(days, {"visits": 0}, known=frozenset({d - timedelta(days=1), d + timedelta(days=5)}))
    assert got[d + timedelta(days=5)] is None and got[d + timedelta(days=4)] == {"visits": 0}
    assert md.zero_gaps({d: None}, {"visits": 0}) == {d: None}  # пустой ответ не превращается в нули


def test_quiet_day_inside_answer_is_zero_and_period_has_numbers(web, db, client, gw):
    """Малый сайт: Метрика не присылает строку за день без визитов. Такой день внутри ответа это ноль, итог периода
    есть; дни до первой строки остаются «чисел нет» (решение 805)."""
    t = today()
    end = t - timedelta(days=3)
    first = end - timedelta(days=60)
    # первый день ответа и каждый пятый день без визитов; последний день с визитами
    days = {(first + timedelta(days=i)).isoformat(): 3 for i in range(61) if i and i % 5 != 2}
    run_client(db, client, gw, FakeYandex(days=days), day=t)
    rows = days_rows(db, client)
    assert rows[first].data == {}  # первый день ответа без строки и раньше чисел нет: не ноль
    quiet = first + timedelta(days=7)
    assert rows[quiet].data == {"visits": 0, "visits_no_robots": 0, "leads": None, "leads_set": None}
    assert rows[first - timedelta(days=1)].data == {}
    body = periods(web, period="28")
    assert body["status"] == "ok" and body["current"]["values"]["visits"] == 3 * sum(
        1 for i in range(28) if ((end - timedelta(days=i)) - first).days % 5 != 2)
    assert body["current"]["days_empty"] == 0
    body = periods(web, period="90")  # начало периода раньше первых чисел: «данные с», не «часть дней»
    assert body["status"] == "no_data" and body["reason"] == "history_short"
    assert body["data_from"] == (first + timedelta(days=1)).isoformat()


def test_old_empty_day_between_numbers_is_read_again_once(web, db, client, gw):
    """Дни, записанные пустыми до решения 805 между днями с числами, перечитываются один раз и ложатся нулем."""
    t = today()
    end = t - timedelta(days=3)
    hole = end - timedelta(days=40)
    put(db, client, "goals", end - timedelta(days=md.DEPTH_DAYS - 1), end, lambda i: {"visits": 5}, skip={hole})
    md.remember_days(db, client, "goals", str(COUNTER), {hole: None}, "backfilled", now())
    db.commit()
    with session_factory()() as s:
        rng = md.needed_range(s, client, "goals", str(COUNTER), t)
    assert rng is not None and rng[0] == hole
    days = {(hole + timedelta(days=i)).isoformat(): 5 for i in range((end - hole).days + 1) if i}
    api = FakeYandex(days=days)
    run_client(db, client, gw, api, day=t)
    assert days_rows(db, client)[hole].data["visits"] == 0
    with session_factory()() as s:
        assert md.needed_range(s, client, "goals", str(COUNTER), t) is None  # больше не перечитывается


def test_google_quiet_day_inside_answer_is_zero():
    d = date(2026, 10, 1)

    class Api:
        def gsc_daily(self, token, site_url, first, last):
            return {d.isoformat(): {"impressions": 4, "clicks": 1, "ctr": 0.25, "avg_position": 7.0},
                    (d + timedelta(days=2)).isoformat(): {"impressions": 2, "clicks": 0, "ctr": 0.0,
                                                          "avg_position": 9.0}}

    got = md._google_days(Api(), "google_search", "t", "sc-domain:example.ru", d, d + timedelta(days=3))
    assert got[d + timedelta(days=1)] == {"impressions": 0, "clicks": 0, "ctr": None, "avg_position": None}
    assert got[d + timedelta(days=3)] is None


def test_robot_only_day_gives_zero_humans_not_unknown(web, db, client, gw):
    """Приемка PR 805, Ж4: день есть в основном отчете Метрики, а в отчете без роботов строки нет (заходили только
    роботы): людей 0, а не «нет данных», иначе визиты без роботов за период пропадали бы целиком."""

    class RobotDay(FakeYandex):
        def metrika_daily(self, token, counter, metrics, first, last, filters=None):
            got = super().metrika_daily(token, counter, metrics, first, last, filters)
            if filters is not None:
                got["days"].pop(last.isoformat(), None)  # последний день: только роботы
            return got

    t = today()
    run_client(db, client, gw, RobotDay(), day=t)
    rows = days_rows(db, client)
    end = t - timedelta(days=3)
    assert rows[end].data["visits"] == 10 and rows[end].data["visits_no_robots"] == 0
    assert rows[end - timedelta(days=1)].data["visits_no_robots"] == 9


def test_numbered_day_without_row_in_answer_is_not_overwritten_by_zero(web, db, client, gw):
    """Приемка PR 805, С1: у дня в базе есть числа, а очередной ответ строки за него не прислал (по обе стороны дни с
    числами). Ноль решения 805 такой день не затирает: защита решения 148 «пустой ответ за день не затирает числа»."""
    t = today()
    end = t - timedelta(days=3)
    hole = end - timedelta(days=40)
    kept = end - timedelta(days=20)
    put(db, client, "goals", end - timedelta(days=md.DEPTH_DAYS - 1), end, lambda i: {"visits": 5}, skip={hole})
    md.remember_days(db, client, "goals", str(COUNTER), {hole: None}, "backfilled", now())
    db.commit()
    days = {(hole + timedelta(days=i)).isoformat(): 5 for i in range((end - hole).days + 1) if i}
    days.pop(kept.isoformat())  # сервис не прислал строку за день, у которого числа уже записаны
    run_client(db, client, gw, FakeYandex(days=days), day=t)
    rows = days_rows(db, client)
    assert rows[hole].data["visits"] == 0  # старый пустой день между числами: ноль сервиса
    assert rows[kept].data["visits"] == 5  # записанные числа остались


def test_webmaster_quiet_day_inside_answer_is_zero():
    """Приемка PR 805, Ж3 (M12): тихий день Вебмастера внутри ответа это ноль показов, края остаются None."""
    d = date(2026, 10, 1)

    class Api:
        def webmaster_search_history(self, token, host_id, first, last):
            days = [d, d + timedelta(days=2)]
            return {name: {x.isoformat(): 3 for x in days} for name in ("TOTAL_SHOWS", "TOTAL_CLICKS",
                                                                        "AVG_SHOW_POSITION")}

    got = md._search_days(Api(), "t", "https:example.ru:443", d, d + timedelta(days=3), Budget(60))
    assert got[d + timedelta(days=1)] == {"impressions": 0, "clicks": 0, "avg_position": None}
    assert got[d + timedelta(days=3)] is None


def test_hide_google_drops_data_from_at_any_status():
    """Приемка PR 805, Ж3 (M6): дата начала данных Google в режиме поддержки не видна (решение 110)."""
    body = {"source": "google_search", "status": "no_data", "reason": "history_short", "data_from": "2026-10-01",
            "current": {"impressions": 1}, "previous": None, "changes": None}
    out = md.hide_google(body)
    assert "data_from" not in out and out["current"] is None and out["reason"] == "history_short"
    assert md.hide_google(dict(body, source="goals"))["data_from"] == "2026-10-01"  # Яндекс не скрывается


def test_empty_filtered_report_does_not_turn_humans_into_zero(web, db, client, gw):
    """Приемка PR 805, «сломай» Ж2: отчет без роботов пришел пустым при визитах: людей «нет данных», не 0."""

    class EmptyFiltered(FakeYandex):
        def metrika_daily(self, token, counter, metrics, first, last, filters=None):
            got = super().metrika_daily(token, counter, metrics, first, last, filters)
            if filters is not None:
                got["days"] = {}
            return got

    t = today()
    run_client(db, client, gw, EmptyFiltered(), day=t)
    rows = days_rows(db, client)
    assert rows and all(r.data.get("visits_no_robots") is None for r in rows.values() if r.data)


# ---- ряд графика за выбранный период (Issue #808) ----------------------------------------------------------------

def test_period_days_are_the_same_days_as_period_numbers(web, db, client):
    """Issue #808: ряд графика это дни того же периода, что и числа карточек: 28 и 90 дней дают разные ряды."""
    end = today() - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=179), end, lambda i: {"visits": i % 5, "visits_no_robots": i % 5})
    for period, n in (("28", 28), ("90", 90)):
        body = periods(web, period=period)
        pts = body["days"]
        assert len(pts) == n == body["current"]["days"]
        assert (pts[0]["day"], pts[-1]["day"]) == (body["current"]["from"], body["current"]["to"])
        assert all(p["state"] == "ok" for p in pts)
        assert sum(p["values"]["visits"] for p in pts) == body["current"]["values"]["visits"]
        assert set(pts[0]["values"]) == {"visits_no_robots", "visits", "leads"}
    # ноль самого сервиса остается нулем (решение 805), а не пропуском
    assert any(p["values"]["visits"] == 0 for p in periods(web)["days"])


def test_period_days_keep_gaps_as_null_not_zero(web, db, client):
    """Несобранный день (missing) и день без строки сервиса (empty) дают values = null: линия рвется, нуля нет."""
    end = today() - timedelta(days=3)
    gap, empty = end - timedelta(days=4), end - timedelta(days=9)
    put(db, client, "goals", end - timedelta(days=27), end, lambda i: {"visits": 15}, skip={gap})
    md.remember_days(db, client, "goals", str(COUNTER), {empty: None}, "observed", now())
    db.commit()
    body = periods(web)
    assert body["status"] == "no_data" and body["reason"] == "incomplete_period"  # итога нет, ряд есть
    by_day = {p["day"]: p for p in body["days"]}
    assert len(by_day) == 28
    assert by_day[gap.isoformat()] == {"day": gap.isoformat(), "state": "missing", "values": None}
    assert by_day[empty.isoformat()] == {"day": empty.isoformat(), "state": "empty", "values": None}
    assert by_day[end.isoformat()]["values"]["visits"] == 15


def test_safe_periods_error_body_keeps_the_same_keys(db, client, monkeypatch):
    """Issue 865: при внутреннем сбое ответ того же вида, что и обычный: пустые days и previous_days, без значений."""
    def boom(*_a, **_k):
        raise RuntimeError("сбой")
    monkeypatch.setattr(md, "periods", boom)
    body = md.safe_periods(db, client, "search", "28")
    assert body["status"] == "error" and body["reason"] == "internal"
    assert body["days"] == [] and body["previous_days"] == []


def test_previous_days_are_the_previous_period_of_the_same_length(web, db, client):
    """Issue 865: пунктир прошлого периода на графике. previous_days это те же n дней до начала периода, что и числа
    previous; пропуск прошлого периода тоже null, не ноль; у «с начала» прошлого ряда нет (там исходный срез)."""
    end = today() - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=179), end, lambda i: {"visits": i % 7, "visits_no_robots": i % 7})
    gap = end - timedelta(days=40)
    db.query(SiteMetricHistory).filter(SiteMetricHistory.client_id == client, SiteMetricHistory.day == gap).delete()
    db.commit()
    for period, n in (("28", 28), ("90", 90)):
        body = periods(web, period=period)
        prev = body["previous_days"]
        assert len(prev) == n == body["previous"]["days"]
        assert (prev[0]["day"], prev[-1]["day"]) == (body["previous"]["from"], body["previous"]["to"])
        assert (date.fromisoformat(body["days"][0]["day"]) - date.fromisoformat(prev[-1]["day"])).days == 1
        if period == "28":
            assert {p["day"]: p for p in prev}[gap.isoformat()] == {"day": gap.isoformat(), "state": "missing",
                                                                     "values": None}
        else:
            assert sum(p["values"]["visits"] for p in prev) == body["previous"]["values"]["visits"]
    got = md.periods(db, client, "goals", "start", start=end - timedelta(days=29))
    assert got["previous_days"] == []
    gbody = {"source": "google_search", "status": "ok", "previous_days": [{"day": "2026-10-01", "state": "ok",
                                                                           "values": {"clicks": 3}}]}
    assert md.hide_google(gbody)["previous_days"] == []  # поддержке прошлые дни Google тоже не видны (решение 110)
    assert md.hide_google(dict(gbody, status="no_data"))["previous_days"] == []


def test_history_short_period_still_has_days_with_numbers(web, db, client):
    """Лида 18.12: у Метрики за 90 дней числа только с середины периода (history_short), итога нет, а дни с числами
    график показывает; дни до начала данных это пропуск, не ноль."""
    end = today() - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=89), end - timedelta(days=60), lambda i: None)
    put(db, client, "goals", end - timedelta(days=59), end, lambda i: {"visits": 3})
    body = periods(web, period="90")
    assert (body["status"], body["reason"]) == ("no_data", "history_short")
    assert body["data_from"] == (end - timedelta(days=59)).isoformat()
    states = Counter(p["state"] for p in body["days"])
    assert states == Counter({"ok": 60, "empty": 30})
    assert all(p["values"] is None for p in body["days"][:30])


def test_start_period_days_from_start_even_when_too_early(web, db, client):
    end = today() - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=40), end, lambda i: {"visits": 7})
    got = md.periods(db, client, "goals", "start", start=end - timedelta(days=9))
    assert got["reason"] == "too_early" and len(got["days"]) == 10 and got["days"][0]["values"]["visits"] == 7
    got = md.periods(db, client, "goals", "start", start=end - timedelta(days=29))
    assert got["status"] == "ok" and len(got["days"]) == 30 and got["days"][-1]["day"] == got["current"]["to"]
    assert md.periods(db, client, "goals", "start", start=end + timedelta(days=1))["days"] == []
    assert md.periods(db, client, "goals", "start")["days"] == []  # даты начала нет: ряда нет


def test_closed_or_unknown_source_has_no_days(web, db, client):
    assert periods(web, "search")["days"] == []  # дней Вебмастера нет
    body = {"source": "google_search", "status": "no_data", "reason": "history_short", "data_from": "2026-10-01",
            "current": None, "previous": None, "changes": None,
            "days": [{"day": "2026-10-01", "state": "ok", "values": {"impressions": 3331}}]}
    assert md.hide_google(body)["days"] == []
    assert md.hide_google(dict(body, status="ok"))["days"] == []
    assert md.hide_google(dict(body, source="goals"))["days"] == body["days"]  # Яндекс не скрывается


# ---- новый клиент без накопленной статистики (решение 876, echo-ai.tech 18.12.2026) --------------------------------

def _gsc_site(web, db, ggw):  # noqa: F811
    sign_in(web)
    connect(web, None, ggw)
    cid = cid_of(db)
    db.add(Site(client_id=cid, url="https://example.ru", engine="wordpress", gsc_site_url="sc-domain:example.ru"))
    db.commit()
    return cid


def test_gsc_zero_days_with_position_zero_are_zero_days_not_rejected_batch(web, db, gw, genv, ggw):  # noqa: F811
    """Search Console отдает за ресурс без показов строки дней из нулей с позицией 0: раньше позиция 0 (меньше 1)
    отклоняла всю пачку дней (MetricError), и «Аналитика» писала «еще не собраны». Теперь это нули Google без CTR и
    позиции, а дни без строки до первой строки остаются «проверено, чисел нет» (решение 805)."""
    cid = _gsc_site(web, db, ggw)
    end = today() - timedelta(days=md.DAY_SOURCES["google_search"])
    first_row = end - timedelta(days=4)

    def reply(method, url, headers, body=None):
        if body.get("scope") == "generativeAi":
            return {}
        return {"rows": [{"keys": [(first_row + timedelta(days=i)).isoformat()], "impressions": 0, "clicks": 0,
                          "ctr": 0, "position": 0} for i in range(5)]}

    counts = md.collect_client(session_factory(), cid, None, (ggw, ga.GoogleApi(request=reply)), Budget(60))
    assert counts["rejected"] == 0 and counts["ok"] == 1
    got = days_rows(db, cid, "google_search")
    assert got[end].data == {"impressions": 0, "clicks": 0, "ctr": None, "avg_position": None}
    assert got[first_row - timedelta(days=1)].data == {}  # до первой строки Google: не ноль
    p = periods(web, "google_search")
    assert p["reason"] == "history_short" and p["data_from"] == first_row.isoformat()


def test_metrika_window_without_visits_says_the_same_on_health_and_analytics(web, db, client, gw):
    """Метрика за окно не насчитала визитов: «Здоровье сайта» и «Аналитика» говорят одно и то же
    (metrika_no_visits), а не «0 визитов, данные свежие» против «числа по дням еще не собраны»."""
    started = now()
    with session_factory()() as s:
        sh.record_error(s, client, "goals", str(COUNTER), "no_rows", started_at=started)
        s.commit()
    counts = run_client(db, client, gw, FakeYandex(days={}))  # отчет по дням тоже без строк
    assert counts["empty_response"] == 1 and days_rows(db, client) == {}
    health = {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}["goals"]
    assert (health["status"], health["reason"], health["items"]) == ("no_data", "metrika_no_visits", [])
    for period in ("28", "90"):
        p = periods(web, "goals", period)
        assert (p["status"], p["reason"], p["current"]) == ("no_data", "metrika_no_visits", None)


def test_google_no_rows_without_days_is_own_reason_and_hidden_from_support(web, db, gw, genv, ggw):  # noqa: F811
    cid = _gsc_site(web, db, ggw)
    with session_factory()() as s:
        sh.record_error(s, cid, "google_search", "sc-domain:example.ru", "no_rows", started_at=now())
        s.commit()
    p = periods(web, "google_search")
    assert (p["status"], p["reason"]) == ("no_data", "google_no_rows")
    hidden = md.hide_google(p)
    assert (hidden["status"], hidden["reason"], hidden["current"]) == ("no_data", "support_hidden", None)


def test_gsc_day_with_impressions_but_without_position_rejects_the_answer_not_the_period_position():
    """Приемка «сломай» PR 876, С3: день с показами и позицией 0 или без позиции не дает молча «позиции нет» у
    всего периода: ответ непонятен (unavailable), диапазон читается снова."""
    d = date(2026, 12, 1)
    for row in ({"keys": [d.isoformat()], "impressions": 12, "clicks": 1, "ctr": 0.0833},
                {"keys": [d.isoformat()], "impressions": 12, "clicks": 1, "ctr": 0.0833, "position": 0}):
        api = ga.GoogleApi(request=lambda *a, row=row, **k: {"rows": [row]})
        with pytest.raises(ga.ApiError) as e:
            md._google_days(api, "google_search", "t", "sc-domain:example.ru", d, d)
        assert e.value.code == "unavailable"


def test_generative_days_have_no_position_and_bad_ctr_is_refused():
    d = date(2026, 12, 1)
    api = ga.GoogleApi(request=lambda *a, **k: {"rows": [{"keys": [d.isoformat()], "impressions": 0, "clicks": 0,
                                                          "ctr": 0}]})
    got = md._google_days(api, "google_genai", "t", "sc-domain:example.ru", d, d)
    assert got[d] == {"impressions": 0, "clicks": 0, "ctr": None}  # ключа позиции у генеративного замера нет
    neg = ga.GoogleApi(request=lambda *a, **k: {"rows": [{"keys": [d.isoformat()], "impressions": 5, "clicks": 0,
                                                          "ctr": -0.1, "position": 3}]})
    with pytest.raises(ga.ApiError) as e:
        neg.gsc_daily("t", "sc-domain:example.ru", d.isoformat(), d.isoformat())
    assert e.value.code == "unavailable"


# ---- визиты без роботов, которых не записалось (Issue #2166) --------------------------------------------------------

def visits_day(db, cid, day, **data):
    md.remember_days(db, cid, "goals", str(COUNTER), {day: data}, "observed", now())
    db.commit()


class Filtered(FakeYandex):
    """robots: дни, где ходили только роботы; over: дни, где людей в ответе больше, чем визитов."""

    def __init__(self, robots=(), over=(), sampled=False):
        super().__init__()
        self.robots, self.over, self.sampled = robots, over, sampled

    def metrika_daily(self, token, counter, metrics, first, last, filters=None):
        got = super().metrika_daily(token, counter, metrics, first, last, filters)
        if filters is not None:
            got["days"] = {d: [50] if date.fromisoformat(d) in self.over else v for d, v in got["days"].items()
                           if date.fromisoformat(d) not in self.robots}
            got["sampled"] = self.sampled
        return got


def test_single_new_day_of_robots_only_is_zero_humans(web, db, client, gw):
    """Ежедневный сбор читает один новый день: отчет с фильтром за него пуст целиком и сам ничего не доказывает."""
    t = today()
    end = t - timedelta(days=3)
    run_client(db, client, gw, FakeYandex(), day=t - timedelta(days=1))
    api = Filtered(robots=(end,))
    counts = run_client(db, client, gw, api, day=t)
    data = days_rows(db, client)[end].data
    assert (data["visits"], data["visits_no_robots"], counts["humans_robots_only"]) == (10, 0, 1)
    last = [c for c in api.calls if c[0] == "daily"][-1]
    assert last == ("daily", end - timedelta(days=27), end, ya.METRIKA_NO_ROBOTS)
    api.calls.clear()
    run_client(db, client, gw, api, day=t)
    assert not [c for c in api.calls if c[0] == "daily"]  # пропусков нет: лишнего запроса нет


def test_day_without_visits_has_no_humans_whatever_the_filter_said(web, db, client, gw):
    """Ноль между днями с визитами: людей 0 и тогда, когда отчет без роботов пуст; прежняя запись исправляется."""
    d = date(2026, 10, 1)
    days = {(d + timedelta(days=i)).isoformat(): 5 for i in (0, 2)}

    class NoFilter(FakeYandex):
        def metrika_daily(self, token, counter, metrics, first, last, filters=None):
            got = super().metrika_daily(token, counter, metrics, first, last, filters)
            return got if filters is None else {"days": {}, "sampled": False}

    got = md._metrika_days(NoFilter(days=days), "t", COUNTER, d, d + timedelta(days=2), [], Budget(60))
    assert (got[d + timedelta(days=1)]["visits_no_robots"], got[d]["visits_no_robots"]) == (0, None)
    t = today()
    run_client(db, client, gw, FakeYandex(), day=t)
    quiet = t - timedelta(days=9)
    visits_day(db, client, quiet, visits=0, visits_no_robots=None, leads=0, leads_set=7)
    api = FakeYandex()
    counts = run_client(db, client, gw, api, day=t)
    assert days_rows(db, client)[quiet].data == {"visits": 0, "visits_no_robots": 0, "leads": 0, "leads_set": 7}
    assert counts["humans_zero_day"] == 1 and not api.calls  # Метрику ради нуля не спрашиваем


def test_missed_humans_are_read_later_and_impossible_ones_are_not_written(web, db, client, gw):
    t = today()
    run_client(db, client, gw, FakeYandex(), day=t)
    late, over = t - timedelta(days=5), t - timedelta(days=60)
    for day in (late, over):
        visits_day(db, client, day, visits=10, visits_no_robots=None, leads=2, leads_set=7)
    counts = run_client(db, client, gw, Filtered(over=(over,)), day=t)
    rows = days_rows(db, client)
    assert rows[late].data == {"visits": 10, "visits_no_robots": 9, "leads": 2, "leads_set": 7}
    assert rows[over].data["visits_no_robots"] is None
    assert (counts["humans_late"], counts["humans_over"]) == (1, 1)


def test_filled_humans_stay_within_client_source_counter_and_day(web, db, client, gw):
    """Тот же день у другого клиента с тем же счетчиком, у прежнего счетчика, другого источника и оперативных чисел."""
    from test_metrika_collect import make_client

    from echo_api import numbers_summary
    t = today()
    end = t - timedelta(days=3)
    run_client(db, client, gw, FakeYandex(), day=t)
    other = make_client(db, 7, "TOKEN-O", COUNTER)
    blank = {"visits": 40, "visits_no_robots": None, "leads": None, "leads_set": None}  # люди клиента сюда влезли бы
    keys = [(other, "goals", str(COUNTER), "day"), (client, "goals", "555", "day"),
            (client, "goals", str(COUNTER), "fresh"), (client, "google_traffic", str(COUNTER), "day")]
    for cid, source, subject, grain in keys:
        db.add(SiteMetricHistory(client_id=cid, source=source, subject=subject, grain=grain, day=end,
                                 origin="observed", data=blank, fetched_at=now()))
    db.commit()
    assert numbers_summary._human_gaps(db, client, str(COUNTER)) == "0"  # пропуск соседа сюда не попадает
    visits_day(db, client, end, visits=10, visits_no_robots=None)
    assert run_client(db, client, gw, FakeYandex(), day=t)["humans_late"] == 1
    db.expire_all()
    for cid, source, subject, grain in keys:
        assert md.day_rows(db, cid, source, subject, end, end, grain)[end].data == blank, (source, subject, grain)
    assert numbers_summary._human_gaps(db, other, str(COUNTER)) == "1"


def test_humans_written_by_another_run_meanwhile_are_kept(web, db, client, gw):
    t = today()
    end = t - timedelta(days=3)
    run_client(db, client, gw, FakeYandex(), day=t)
    visits_day(db, client, end, visits=10, visits_no_robots=None)
    api = FakeYandex()
    real = api.metrika_daily

    def daily(*args, **kwargs):
        visits_day(db, client, end, visits=11, visits_no_robots=3)
        return real(*args, **kwargs)

    api.metrika_daily = daily
    assert not run_client(db, client, gw, api, day=t)["humans_late"]
    assert days_rows(db, client)[end].data == {"visits": 11, "visits_no_robots": 3}


@pytest.mark.parametrize("api", [Filtered(sampled=True),
                                 Filtered(robots=[today() - timedelta(days=i) for i in range(200)])])
def test_sampled_or_empty_filtered_report_proves_nothing(web, db, client, gw, api):
    t = today()
    run_client(db, client, gw, FakeYandex(), day=t)
    day = t - timedelta(days=5)
    visits_day(db, client, day, visits=10, visits_no_robots=None)
    assert run_client(db, client, gw, api, day=t)["humans_no_report"] == 1
    assert days_rows(db, client)[day].data["visits_no_robots"] is None
