"""История чисел по дням (Issue #602): запись в site_health.record, ряд и сравнение окон GET /api/site/health/history.
Внешние сервисы не вызываются, числа синтетические, как у сборщиков (сами сборщики не менялись)."""
import json
import logging
import os
import re
import subprocess
import sys
import uuid
from datetime import datetime, time, timedelta

import pytest
from helpers import ORIGIN, sign_in, stable_text
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url

from echo_api import connections as conns
from echo_api import metric_history as mh
from echo_api import site_health as sh
from echo_api import yandex_oauth as y
from echo_api.models import Connection, Site, SiteMetric, SiteMetricHistory, now

H = {"Origin": ORIGIN}
GOALS = {"visits": 480, "visits_no_robots": 9}
INDEXING = {"articles_published": 10, "articles_in_search": 7, "articles_not_in_search_14d": 2,
            "pages_in_search": 55}
GSC = {"impressions": 900, "clicks": 40, "ctr": 4.44, "avg_position": 7.5}
GSC_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"


def cid_of(db):
    return db.scalar(select(Connection.client_id).where(Connection.provider == "yandex"))


def make_site(db, cid, **over):
    values = {"client_id": cid, "url": "https://example.ru", "engine": "wordpress", "metrika_counter_id": 114964106,
              "webmaster_host_id": "https:example.ru:443"}
    values.update(over)
    db.add(Site(**values))
    db.commit()


def today():
    return now().astimezone(sh.MSK).date()


def window(end, length=28):
    """Окно как у Метрики: сутки по Москве, конец 23:59:59."""
    first = end - timedelta(days=length - 1)
    return datetime.combine(first, time.min, sh.MSK), datetime.combine(end, time(23, 59, 59), sh.MSK)


def goals(db, cid, end, data=GOALS, length=28, lag=2, subject=None):
    """Сбор Метрики, закончившийся в день end (числа получены через lag дней, утром по Москве)."""
    p_from, p_to = window(end, length)
    got = min(datetime.combine(end + timedelta(days=lag), time(6), sh.MSK), now())
    site = db.scalar(select(Site).where(Site.client_id == cid))
    return sh.record(db, cid, "goals", subject or sh.subject_of("goals", site), data, period_from=p_from,
                     period_to=p_to, fetched_at=got, attempted_at=got)


def history(web, source="goals", weeks=None, client=None):
    url = "/api/site/health/history?source=" + source + ("" if weeks is None else "&weeks=%s" % weeks)
    r = (client or web).get(url)
    assert r.status_code == 200, r.text
    return r.json()


def by_day(body):
    return {p["day"]: p for p in body["points"]}


@pytest.fixture
def client(web, db, gw):
    sign_in(web)
    cid = cid_of(db)
    make_site(db, cid)
    return cid


# ---- запись -------------------------------------------------------------------------------------------------

def test_record_adds_point_for_window_end_day_and_keeps_current_numbers(web, db, client):
    end = today() - timedelta(days=3)
    assert goals(db, client, end) is True
    rows = db.scalars(select(SiteMetricHistory)).all()
    assert [(r.source, r.day, r.grain, r.origin, r.data) for r in rows] == [("goals", end, "window", "observed", GOALS)]
    assert rows[0].subject == "114964106" and rows[0].period_to is not None
    assert db.get(SiteMetric, (client, "goals")).data == GOALS  # нынешние числа как раньше


@pytest.mark.parametrize("period_to,expect", [
    (datetime(2026, 12, 10, 0, 0, tzinfo=sh.UTC), "2026-12-10"),  # полночь UTC (Вебмастер, Google)
    (datetime(2026, 12, 10, 23, 59, 59, tzinfo=sh.MSK), "2026-12-10"),  # конец суток по Москве (Метрика)
    (datetime(2026, 12, 10, 22, 30, tzinfo=sh.UTC), "2026-12-11"),  # 01:30 по Москве уже следующий день
])
def test_history_day_is_moscow_date_of_window_end(period_to, expect):
    assert sh.history_day(period_to, datetime(2026, 12, 14, tzinfo=sh.UTC)).isoformat() == expect


def test_snapshot_source_day_is_fetch_day(web, db, client):
    site = db.scalar(select(Site))
    got = datetime.combine(today() - timedelta(days=1), time(23, 30), sh.MSK)
    assert sh.record(db, client, "indexing", sh.subject_of("indexing", site), INDEXING, fetched_at=got)
    row = db.scalar(select(SiteMetricHistory))
    assert (row.day, row.period_from, row.period_to, row.grain) == (today() - timedelta(days=1), None, None, "snapshot")


def test_snapshot_point_day_ignores_real_observation_date_of_indexing(web, db, client):
    """Issue #607: у indexing period_to это дата последнего реального наблюдения (застывшая история): точка снимка
    датируется днем получения, а не этой датой, иначе ежедневные сборы затирали бы одну давнюю точку."""
    site = db.scalar(select(Site))
    got = datetime.combine(today() - timedelta(days=1), time(10, 0), sh.MSK)  # вчера: не зависит от часа запуска теста
    frozen = got - timedelta(days=40)
    for pages in (50, 77):  # два сбора в один день: остается поздний, день вчерашний
        numbers = {**INDEXING, "pages_in_search": pages}
        assert sh.record(db, client, "indexing", sh.subject_of("indexing", site), numbers, period_to=frozen,
                         fetched_at=got + timedelta(minutes=pages))
    rows = db.scalars(select(SiteMetricHistory)).all()
    yesterday = today() - timedelta(days=1)
    assert [(r.day, r.grain, r.data["pages_in_search"]) for r in rows] == [(yesterday, "snapshot", 77)]
    assert rows[0].period_to is not None  # дата наблюдения хранится в точке как есть


def test_two_runs_same_day_keep_later_one_point(web, db, client):
    end = today() - timedelta(days=4)
    goals(db, client, end, {"visits": 100, "visits_no_robots": 1}, lag=1)
    goals(db, client, end, {"visits": 120, "visits_no_robots": 2}, lag=2)
    rows = db.scalars(select(SiteMetricHistory)).all()
    assert len(rows) == 1 and rows[0].data == {"visits": 120, "visits_no_robots": 2}


def test_older_point_for_same_day_does_not_replace_newer(web, db, client):
    """Точка того же дня с более ранним fetched_at не затирает более позднюю (прямой вызов, как прогон до отката)."""
    end = today() - timedelta(days=5)
    goals(db, client, end, {"visits": 120, "visits_no_robots": 2}, lag=2)
    site = db.scalar(select(Site))
    p_from, p_to = window(end)
    sh._remember(db, {"client_id": client, "source": "goals", "subject": sh.subject_of("goals", site),
                      "data": {"visits": 1, "visits_no_robots": 0}, "period_from": p_from, "period_to": p_to,
                      "fetched_at": datetime.combine(end + timedelta(days=1), time(6), sh.MSK)})
    db.commit()
    assert db.scalar(select(SiteMetricHistory.data)) == {"visits": 120, "visits_no_robots": 2}


def test_observed_replaces_backfilled_and_day_values_stay_apart(web, db, client):
    """Догруженное задним числом (решение владельца 16.12: «догружено», а не «наблюдалось») уступает наблюденному за
    тот же день и окно, даже если догружено позже; число одного дня (grain day) лежит рядом с суммой окна и в ряд
    окон не попадает."""
    end = today() - timedelta(days=3)
    subj = sh.subject_of("goals", db.scalar(select(Site)))
    p_from, p_to = window(end)
    later = now()
    db.add(SiteMetricHistory(client_id=client, source="goals", subject=subj, day=end, grain="window",
                             origin="backfilled", data={"visits": 1, "visits_no_robots": 0}, period_from=p_from,
                             period_to=p_to, fetched_at=later))  # догрузка позже наблюдения
    db.add(SiteMetricHistory(client_id=client, source="goals", subject=subj, day=end, grain="day",
                             origin="backfilled", data={"visits": 3, "visits_no_robots": 0},
                             period_from=datetime.combine(end, time.min, sh.MSK), period_to=p_to, fetched_at=later))
    db.add(SiteMetricHistory(client_id=client, source="goals", subject=subj, day=end - timedelta(days=28),
                             grain="window", origin="backfilled", data={"visits": 40, "visits_no_robots": 1},
                             period_from=p_from - timedelta(days=28), period_to=p_to - timedelta(days=28),
                             fetched_at=later))
    db.commit()
    goals(db, client, end, {"visits": 50, "visits_no_robots": 2})  # наблюдение раньше по времени, но наблюдение
    db.expire_all()
    rows = {(r.grain, r.day): (r.origin, r.data["visits"]) for r in db.scalars(select(SiteMetricHistory))}
    assert rows == {("window", end): ("observed", 50), ("day", end): ("backfilled", 3),
                    ("window", end - timedelta(days=28)): ("backfilled", 40)}
    body = history(web)
    c = body["compare"]
    assert (c["current"]["origin"], c["previous"]["origin"]) == ("observed", "backfilled")
    assert c["changes"]["visits"] == {"delta": 10, "pct": 25.0}
    assert by_day(body)[end.isoformat()]["values"]["visits"] == 50  # число одного дня (3) в ряд окон не попало


def test_database_refuses_unknown_grain_and_origin(web, db, client):
    from sqlalchemy.exc import IntegrityError
    for over in ({"grain": "week"}, {"origin": "guessed"}):
        values = {"grain": "window", "origin": "observed"}
        values.update(over)
        db.add(SiteMetricHistory(client_id=client, source="goals", subject="1", day=today(), data={"visits": 1},
                                 fetched_at=now(), **values))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_failure_and_dropped_write_add_no_point(web, db, client):
    site = db.scalar(select(Site))
    end = today() - timedelta(days=3)
    goals(db, client, end, lag=2)
    sh.record_error(db, client, "goals", sh.subject_of("goals", site), "timeout")  # сбой: точки нет
    assert db.scalar(select(func.count()).select_from(SiteMetricHistory)) == 1
    db.execute(text("UPDATE site_metric SET attempted_at = fetched_at"))  # вернуть «последний прогон» к успешному
    db.commit()
    # прогон, начавшийся раньше уже записанного, отбрасывается целиком: и site_metric, и история
    p_from, p_to = window(end - timedelta(days=1))
    old = datetime.combine(end, time(6), sh.MSK)
    assert sh.record(db, client, "goals", sh.subject_of("goals", site), {"visits": 5, "visits_no_robots": 0},
                     period_from=p_from, period_to=p_to, fetched_at=old, attempted_at=old) is False
    assert db.scalar(select(func.count()).select_from(SiteMetricHistory)) == 1


def test_history_failure_does_not_block_current_numbers(web, db, client, monkeypatch, caplog):
    def boom(_db, _values):
        _db.execute(text("SELECT 1/0"))  # настоящая ошибка базы внутри точки сохранения истории

    monkeypatch.setattr(sh, "_remember", boom)
    caplog.set_level(logging.WARNING, logger="echo_api.site_health")
    assert goals(db, client, today() - timedelta(days=3), {"visits": 4321, "visits_no_robots": 7}) is True
    db.expire_all()
    assert db.get(SiteMetric, (client, "goals")).data == {"visits": 4321, "visits_no_robots": 7}
    assert db.scalar(select(func.count()).select_from(SiteMetricHistory)) == 0
    assert "история чисел" in caplog.text and "4321" not in stable_text(caplog.text)


def test_old_points_are_purged_for_this_client_and_source_only(web, db, client, gw):
    gw.info = y.YandexUser("2002", "petr", "Петр")
    from fastapi.testclient import TestClient

    from echo_api.main import app
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    oid = other.get("/api/me").json()["client"]["id"]
    old = today() - timedelta(days=sh.HISTORY_DAYS + 1)
    keep = today() - timedelta(days=sh.HISTORY_DAYS)
    for c, src, day in ((client, "goals", old), (client, "goals", keep), (client, "speed", old), (oid, "goals", old)):
        db.add(SiteMetricHistory(client_id=c, source=src, subject="s", day=day, data={"visits": 1}, grain="window",
                                 fetched_at=now() - timedelta(days=1500)))
    db.commit()
    goals(db, client, today() - timedelta(days=3))
    left = {(str(r.client_id), r.source, r.day) for r in db.scalars(select(SiteMetricHistory).where(
        SiteMetricHistory.subject == "s"))}
    assert left == {(str(client), "goals", keep), (str(client), "speed", old), (str(oid), "goals", old)}


def test_history_deleted_with_client(web, db, client):
    goals(db, client, today() - timedelta(days=3))
    db.execute(text("DELETE FROM client WHERE id = :c"), {"c": client})
    db.commit()
    assert db.scalar(select(func.count()).select_from(SiteMetricHistory)) == 0


def test_check_constraints_list_every_source():
    """Оба списка источников в базе (site_metric и история) совпадают с каталогом: новый источник без расширения
    проверки истории ронял бы ее запись (сбор шел бы, а история молча пропадала)."""
    def names(model, cname):
        ck = next(c for c in model.__table__.constraints if c.name == cname)
        return set(re.findall(r"'([a-z_]+)'", str(ck.sqltext)))
    assert names(SiteMetric, "ck_site_metric_source") == set(sh.SOURCES)
    assert names(SiteMetricHistory, "ck_site_metric_history_source") == set(sh.SOURCES)


# ---- ряд -----------------------------------------------------------------------------------------------------

def test_requires_login_and_validates_query(web, db, gw):
    assert web.get("/api/site/health/history?source=goals").status_code == 401
    sign_in(web)
    for q in ("source=nope", "source=goals&weeks=3", "source=goals&weeks=157", "source=goals&weeks=x", ""):
        r = web.get("/api/site/health/history?" + q)
        assert r.status_code == 422, q
    assert web.post("/api/site/health/history?source=goals", json={}, headers=H).status_code == 405


def test_series_has_every_day_and_gap_is_null_not_zero(web, db, client):
    t = today()
    for back in (20, 19, 17):  # день 18 сборщик пропустил
        goals(db, client, t - timedelta(days=back), {"visits": 100 + back, "visits_no_robots": 1})
    body = history(web, weeks=4)
    assert (body["status"], body["kind"], body["weeks"], body["to"]) == ("ok", "window", 4, t.isoformat())
    assert len(body["points"]) == 28 and body["from"] == (t - timedelta(days=27)).isoformat()
    days = by_day(body)
    assert days[(t - timedelta(days=18)).isoformat()]["values"] is None  # пропуск, а не ноль
    assert days[(t - timedelta(days=17)).isoformat()]["values"] == {"visits": 117, "visits_no_robots": 1}
    assert days[(t - timedelta(days=17)).isoformat()]["period"]["to"]
    assert sum(1 for p in body["points"] if p["values"] is not None) == 3
    assert [m["key"] for m in body["metrics"]] == ["visits_no_robots", "visits", "leads"]
    assert len(history(web)["points"]) == mh.WEEKS_DEFAULT * 7 == 91  # по умолчанию 13 недель


def test_no_points_yet_is_no_data(web, db, client):
    body = history(web)
    assert (body["status"], body["reason"], body["compare"]) == ("no_data", "not_collected_yet", None)
    assert all(p["values"] is None for p in body["points"])


def test_subject_change_breaks_series(web, db, client):
    t = today()
    goals(db, client, t - timedelta(days=40))
    goals(db, client, t - timedelta(days=10))
    db.execute(text("UPDATE site SET metrika_counter_id = 222"))
    db.commit()
    body = history(web)
    assert (body["status"], body["reason"]) == ("no_data", "not_collected_yet")  # числа прежнего счетчика не наши
    goals(db, client, t - timedelta(days=3), {"visits": 7, "visits_no_robots": 0})
    body = history(web)
    assert [p["day"] for p in body["points"] if p["values"]] == [(t - timedelta(days=3)).isoformat()]
    assert body["compare"]["previous"] is None and body["compare"]["reason"] == "no_previous_window"


def test_gate_hides_series_like_health(web, db, client):
    goals(db, client, today() - timedelta(days=3))
    db.execute(text("UPDATE connection SET status = 'revoked'"))
    db.commit()
    body = history(web)
    assert (body["status"], body["reason"]) == ("not_connected", None)
    assert all(p["values"] is None for p in body["points"]) and body["compare"] is None
    db.execute(text("UPDATE connection SET status = 'active'; UPDATE site SET metrika_counter_id = NULL"))
    db.commit()
    assert history(web)["reason"] == "counter_not_selected"


def test_corrupted_row_is_a_gap(web, db, client):
    t = today()
    goals(db, client, t - timedelta(days=5))
    db.execute(text("""UPDATE site_metric_history SET data = '{"visits": -5}'"""))
    db.commit()
    body = history(web)
    assert body["status"] == "no_data" and all(p["values"] is None for p in body["points"])


def test_client_sees_only_own_series(web, db, client, gw):
    goals(db, client, today() - timedelta(days=3), {"visits": 98765, "visits_no_robots": 4})
    gw.info = y.YandexUser("2002", "petr", "Петр")
    from fastapi.testclient import TestClient

    from echo_api.main import app
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    oid = other.get("/api/me").json()["client"]["id"]
    make_site(db, oid)  # тот же счетчик и сайт: чтение строго по client_id
    body = history(web, client=other)
    assert body["status"] == "no_data" and "98765" not in stable_text(body)


# ---- сравнение окон -----------------------------------------------------------------------------------------

def test_compare_takes_adjacent_whole_window(web, db, client):
    t = today()
    cur_end = t - timedelta(days=3)
    for back in range(60, 2, -1):  # каждый день окно 28 дней, кончающееся в этот день
        end = t - timedelta(days=back)
        data = {"visits": 1, "visits_no_robots": 1}
        if end == cur_end:
            data = {"visits": 200, "visits_no_robots": 4}
        elif end == cur_end - timedelta(days=28):
            data = {"visits": 160, "visits_no_robots": 0}
        goals(db, client, end, data)
    c = history(web)["compare"]
    assert c["current"]["day"] == cur_end.isoformat()
    assert c["previous"]["day"] == (cur_end - timedelta(days=28)).isoformat()  # окно целиком до нынешнего
    assert (c["gap_days"], c["same_length"], c["reason"]) == (0, True, None)
    assert c["changes"] == {"visits": {"delta": 40, "pct": 25.0}, "visits_no_robots": {"delta": 4, "pct": None},
                          "leads": {"delta": None, "pct": None}}


def test_compare_never_uses_overlapping_window_and_reports_gap(web, db, client):
    t = today()
    cur_end = t - timedelta(days=3)
    goals(db, client, cur_end - timedelta(days=40), {"visits": 50, "visits_no_robots": 1})  # не пересекается
    goals(db, client, cur_end - timedelta(days=10), {"visits": 70, "visits_no_robots": 1})  # пересекается: не берется
    goals(db, client, cur_end, {"visits": 100, "visits_no_robots": 2})
    c = history(web)["compare"]
    assert c["previous"]["day"] == (cur_end - timedelta(days=40)).isoformat()
    assert c["gap_days"] == 12 and c["changes"]["visits"] == {"delta": 50, "pct": 100.0}
    db.execute(text("DELETE FROM site_metric_history WHERE day = :d"), {"d": cur_end - timedelta(days=40)})
    db.commit()
    c = history(web)["compare"]
    assert (c["previous"], c["reason"], c["changes"]) == (None, "no_previous_window", None)


def test_compare_reports_unequal_windows_and_missing_numbers(web, db, client):
    t = today()
    cur_end = t - timedelta(days=3)
    goals(db, client, cur_end - timedelta(days=28), {"visits": 0, "visits_no_robots": None}, length=20)
    goals(db, client, cur_end, {"visits": 10, "visits_no_robots": 3})
    c = history(web)["compare"]
    assert (c["same_length"], c["reason"]) == (False, "unequal_windows")
    assert c["previous"]["values"] == {"visits": 0, "visits_no_robots": None}  # окно показано, но не сравнивается
    assert c["changes"] == {"visits": {"delta": None, "pct": None}, "visits_no_robots": {"delta": None, "pct": None},
                          "leads": {"delta": None, "pct": None}}


def test_unequal_windows_give_no_percent_growth(web, db, client):
    """Проба приемки «сломай»: прежнее окно 7 дней, нынешнее 28: «рост на 300%» был бы ложным."""
    t = today()
    cur_end = t - timedelta(days=3)
    goals(db, client, cur_end - timedelta(days=28), {"visits": 100, "visits_no_robots": 1}, length=7)
    goals(db, client, cur_end, {"visits": 400, "visits_no_robots": 4})
    c = history(web)["compare"]
    assert c["reason"] == "unequal_windows"
    assert all(v == {"delta": None, "pct": None} for v in c["changes"].values())


def test_missing_number_in_one_window_is_null_not_zero(web, db, client):
    t = today()
    cur_end = t - timedelta(days=3)
    goals(db, client, cur_end - timedelta(days=28), {"visits": 0, "visits_no_robots": None})
    goals(db, client, cur_end, {"visits": 10, "visits_no_robots": 3})
    c = history(web)["compare"]
    assert (c["same_length"], c["reason"]) == (True, None)
    assert c["changes"] == {"visits": {"delta": 10, "pct": None}, "visits_no_robots": {"delta": None, "pct": None},
                          "leads": {"delta": None, "pct": None}}


def test_snapshot_compare_is_four_weeks_back(web, db, client):
    site = db.scalar(select(Site))
    subj = sh.subject_of("indexing", site)
    t = today()
    for back, pages in ((40, 30), (33, 40), (20, 50), (2, 70)):
        got = datetime.combine(t - timedelta(days=back), time(9), sh.MSK)
        sh.record(db, client, "indexing", subj, dict(INDEXING, pages_in_search=pages), fetched_at=got)
    body = history(web, "indexing")
    c = body["compare"]
    assert body["kind"] == "snapshot"
    assert (c["current"]["day"], c["previous"]["day"]) == ((t - timedelta(days=2)).isoformat(),
                                                           (t - timedelta(days=33)).isoformat())
    assert c["gap_days"] == 3 and c["changes"]["pages_in_search"] == {"delta": 30, "pct": 75.0}
    assert c["same_length"] is None


def test_float_metric_delta_has_no_percent(web, db, client):
    db.execute(text("UPDATE site SET gsc_site_url = 'sc-domain:example.ru'"))
    db.add(Connection(client_id=client, provider="google", provider_uid="", status="active", scopes=GSC_SCOPE))
    db.commit()
    subj = sh.subject_of("google_search", db.scalar(select(Site)))
    t = today()
    for back, data in ((40, dict(GSC, ctr=4.0, avg_position=8.25)), (5, GSC)):
        end = datetime.combine(t - timedelta(days=back), time.min, sh.UTC)
        sh.record(db, client, "google_search", subj, data, period_from=end - timedelta(days=27), period_to=end,
                  fetched_at=end + timedelta(days=3), attempted_at=end + timedelta(days=3))
    c = history(web, "google_search")["compare"]
    assert c["changes"]["ctr"] == {"delta": 0.44, "pct": None}
    assert c["changes"]["avg_position"] == {"delta": -0.75, "pct": None}


# ---- Google: поддержка и отключение (решение 110) -----------------------------------------------------------

def _google_client(db, cid):
    db.execute(text("UPDATE site SET gsc_site_url = 'sc-domain:example.ru'"))
    db.add(Connection(client_id=cid, provider="google", provider_uid="", status="active", scopes=GSC_SCOPE))
    db.commit()
    end = datetime.combine(today() - timedelta(days=3), time.min, sh.UTC)
    got = now()
    assert sh.record(db, cid, "google_search", sh.subject_of("google_search", db.scalar(select(Site))), GSC,
                     period_from=end - timedelta(days=27), period_to=end, fetched_at=got, attempted_at=got)


def test_support_mode_sees_no_google_series(web, db, gw, monkeypatch):
    from fastapi.testclient import TestClient

    from echo_api.main import app
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)  # ivan, суперадмин
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    pid = petr.get("/api/me").json()["client"]["id"]
    make_site(db, pid)
    _google_client(db, pid)
    goals(db, pid, today() - timedelta(days=3), {"visits": 4567, "visits_no_robots": 3})
    own = history(web, "google_search", client=petr)
    assert own["status"] == "ok" and own["compare"]["current"]["values"]["impressions"] == 900
    assert web.post("/api/support/start", json={"client_id": pid, "reason": "проверка графиков"},
                    headers=H).status_code == 200
    seen = history(web, "google_search")
    assert (seen["status"], seen["reason"], seen["compare"]) == ("no_data", "support_hidden", None)
    assert all(p["values"] is None and p["fetched_at"] is None for p in seen["points"])
    assert "900" not in stable_text(seen["points"]) and "4.44" not in stable_text(seen)
    assert history(web, "goals")["compare"]["current"]["values"]["visits"] == 4567  # Яндекс поддержка видит
    logged = db.scalar(text("SELECT count(*) FROM platform_audit_log WHERE action = 'support.request' "
                            "AND detail->>'route' = '/api/site/health/history'"))
    assert logged >= 1


def test_google_disconnect_erases_google_history_only(web, db, client):
    _google_client(db, client)
    goals(db, client, today() - timedelta(days=3))
    conns.erase_google_data(db, client)
    db.commit()
    left = db.scalars(select(SiteMetricHistory.source)).all()
    assert left == ["goals"]


def test_google_without_scope_or_resource_is_no_data(web, db, client):
    _google_client(db, client)
    db.execute(text("UPDATE connection SET scopes = '' WHERE provider = 'google'"))
    db.commit()
    assert history(web, "google_search")["reason"] == "google_scope_not_granted"


# ---- миграция 0049 ------------------------------------------------------------------------------------------

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _alembic(url, *args):
    exe = os.path.join(os.path.dirname(sys.executable), "alembic")
    cmd = [exe] if os.path.exists(exe) else [sys.executable, "-m", "alembic"]
    env = dict(os.environ, DATABASE_URL=url.render_as_string(hide_password=False))
    return subprocess.run([*cmd, *args], cwd=APP_DIR, env=env, capture_output=True, text=True)


@pytest.fixture
def schema_0048(env):
    """Отдельная база на схеме 0048 (до истории)."""
    if not os.getenv("DATABASE_URL") or os.getenv("ECHO_TESTS_ALLOW_TRUNCATE") != "1":
        pytest.skip("нужны DATABASE_URL тестовой базы и ECHO_TESTS_ALLOW_TRUNCATE=1")
    base = make_url(os.environ["DATABASE_URL"])
    name = "echo_hist_%s" % uuid.uuid4().hex[:10]
    admin = create_engine(base, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as c:
            c.execute(text('CREATE DATABASE "%s" ENCODING UTF8 TEMPLATE template0' % name))
    except Exception:  # noqa: BLE001 - нет права создавать базу: тест пропускается
        admin.dispose()
        pytest.skip("нет права CREATE DATABASE")
    url = base.set(database=name)
    try:
        r = _alembic(url, "upgrade", "0048")
        assert r.returncode == 0, r.stderr[-800:]
        eng = create_engine(url)
        yield url, eng
        eng.dispose()
    finally:
        with admin.connect() as c:
            c.execute(text('DROP DATABASE IF EXISTS "%s" WITH (FORCE)' % name))
        admin.dispose()


def test_migration_seeds_first_point_and_downgrade_keeps_current_numbers(schema_0048):
    url, eng = schema_0048
    cid = str(uuid.uuid4())
    with eng.begin() as c:
        c.execute(text("INSERT INTO client (id, name, slug, status, created_at) "
                       "VALUES (:i, 'a', 'a', 'active', now())"), {"i": cid})
        # окно Метрики: конец 23:59:59 по Москве (20:59:59 UTC); снимок индексации получен в 22:30 UTC (01:30 МСК)
        c.execute(text(
            "INSERT INTO site_metric (client_id, source, subject, status, data, period_from, period_to, fetched_at, "
            "attempted_at, error) VALUES "
            "(:c, 'goals', '1', 'ok', '{\"visits\": 5}', '2026-11-13 00:00+03', '2026-12-10 23:59:59+03', "
            "'2026-12-12 06:00+03', '2026-12-12 06:00+03', NULL), "
            "(:c, 'indexing', 'h', 'ok', '{\"pages_in_search\": 3}', NULL, NULL, '2026-12-10 22:30+00', "
            "'2026-12-10 22:30+00', NULL), "
            "(:c, 'speed', 'h', 'error', NULL, NULL, NULL, '2026-12-11 10:00+00', '2026-12-11 10:00+00', 'timeout')"),
            {"c": cid})
    r = _alembic(url, "upgrade", "0049")
    assert r.returncode == 0, r.stderr[-800:]
    with eng.connect() as c:
            rows = c.execute(text("SELECT source, day::text, grain, origin, data FROM site_metric_history "
                              "ORDER BY source")).all()
    assert [tuple(x) for x in rows] == [("goals", "2026-12-10", "window", "observed", {"visits": 5}),
                                        ("indexing", "2026-12-11", "snapshot", "observed", {"pages_in_search": 3})]
    r = _alembic(url, "downgrade", "0048")
    assert r.returncode == 0, r.stderr[-800:]
    with eng.connect() as c:
        assert c.execute(text("SELECT to_regclass('site_metric_history')")).scalar() is None
        assert c.execute(text("SELECT count(*) FROM site_metric")).scalar() == 3  # нынешние числа не тронуты


# ---- стык с заявками по отмеченным целям (Issue #603) ------------------------------------------------------

def test_history_of_goals_hides_set_fingerprint_and_leads_of_other_goal_set(web, db, client):
    from echo_api import lead_goals as lg
    site = db.scalar(select(Site))
    lg.save(site, [1, 2])
    db.commit()
    end = today() - timedelta(days=3)
    fp = lg.fingerprint([1, 2])
    assert goals(db, client, end, {"visits": 480, "visits_no_robots": 450, "leads": 7, "leads_set": fp})
    body = history(web)
    assert [m["key"] for m in body["metrics"]] == ["visits_no_robots", "visits", "leads"]  # отпечатка в перечне нет
    point = by_day(body)[end.isoformat()]
    assert point["values"] == {"visits_no_robots": 450, "visits": 480, "leads": 7}  # отпечатка в значениях нет
    assert "leads_set" not in json.dumps(body)
    # выбор целей сменился: заявки прежнего набора в ряд не идут (null, не ноль и не чужое число), визиты остаются
    lg.save(db.scalar(select(Site)), [3])
    db.commit()
    point = by_day(history(web))[end.isoformat()]
    assert point["values"] == {"visits_no_robots": 450, "visits": 480, "leads": None}
    # цели не выбраны вовсе: заявок в ряду нет
    lg.save(db.scalar(select(Site)), [])
    db.commit()
    assert by_day(history(web))[end.isoformat()]["values"]["leads"] is None


def test_compare_of_goals_has_no_fingerprint_and_no_leads_across_different_goal_sets(web, db, client):
    from echo_api import lead_goals as lg
    site = db.scalar(select(Site))
    lg.save(site, [1])
    db.commit()
    end = today() - timedelta(days=3)
    old = lg.fingerprint([9])  # прежний набор: заявки той точки не сравниваются с нынешними
    goals(db, client, end - timedelta(days=28), {"visits": 400, "leads": 5, "leads_set": old}, lag=1)
    goals(db, client, end, {"visits": 480, "leads": 7, "leads_set": lg.fingerprint([1])}, lag=1)
    changes = history(web)["compare"]["changes"]
    assert set(changes) == {"visits_no_robots", "visits", "leads"}
    assert changes["visits"] == {"delta": 80, "pct": 20.0}
    assert changes["leads"] == {"delta": None, "pct": None}


def test_history_reads_point_with_legacy_goal_reaches_key(web, db, client):
    """Точку, скопированную миграцией 0049 из старой строки site_metric, ряд читает: прежний ключ goal_reaches не
    показывается, визиты на месте."""
    end = today() - timedelta(days=3)
    p_from, p_to = window(end)
    got = datetime.combine(end + timedelta(days=2), time(6), sh.MSK)
    site = db.scalar(select(Site))
    db.add(SiteMetricHistory(client_id=client, source="goals", subject=sh.subject_of("goals", site), grain="window",
                             day=end, origin="observed", data={"visits": 300, "goal_reaches": 5}, period_from=p_from,
                             period_to=p_to, fetched_at=min(got, now())))
    db.commit()
    point = by_day(history(web))[end.isoformat()]
    assert point["values"] == {"visits": 300}


@pytest.mark.parametrize("source,junk", [("goals", [1, 2]), ("goals", "строка"), ("goals", 5), ("goals", True),
                                         ("indexing", [1, 2])])
def test_history_row_with_non_dict_data_is_a_gap_not_a_lost_series(web, db, client, source, junk):
    end = today() - timedelta(days=3)
    assert goals(db, client, end) is True
    site = db.scalar(select(Site))
    p_from, p_to = window(end - timedelta(days=1))
    db.add(SiteMetricHistory(client_id=client, source=source, subject=sh.subject_of(source, site),
                             grain=sh.history_grain(source), day=end - timedelta(days=1), origin="observed",
                             data=junk, period_from=p_from if source == "goals" else None,
                             period_to=p_to if source == "goals" else None,
                             fetched_at=min(datetime.combine(end, time(6), sh.MSK), now())))
    db.commit()
    body = history(web, "goals")
    assert body["status"] == "ok"
    assert by_day(body)[end.isoformat()]["values"] == GOALS
    assert by_day(body)[(end - timedelta(days=1)).isoformat()]["values"] is None
    assert history(web, source)["status"] in ("ok", "no_data")  # ряд читается, не error/internal


def test_history_values_without_site_never_show_leads():
    got = sh.history_values("goals", None, {"visits": 5, "leads": 3, "leads_set": 7})
    assert got == {"visits": 5, "leads": None}
    assert sh.history_values("goals", None, {"visits": 5}) == {"visits": 5}
