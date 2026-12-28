"""Страницы в поиске за прошлые дни из истории Вебмастера (Issue #940): разбор строк, запись точек и ряд графика.
Яндекс не вызывается: поддельный Вебмастер из test_webmaster_collect."""
from datetime import date, datetime, time, timedelta

import pytest
from sqlalchemy import select
from test_webmaster_collect import FakeWm, collect, setup_client

from echo_api import metric_history as mh
from echo_api import site_health as sh
from echo_api import webmaster_collect as wc
from echo_api.models import Site, SiteMetricHistory, now
from echo_api.yandex_api import ApiError

D = date(2026, 12, 10)


def ago(days):
    return now().astimezone(sh.MSK).date() - timedelta(days=days)


def stamp(day, hour=10):
    return datetime.combine(day, time(hour), sh.MSK).strftime("%Y-%m-%dT%H:%M:%S,000+0300")


def stored(db, cid):
    db.expire_all()
    return {r.day: r for r in db.scalars(select(SiteMetricHistory).where(
        SiteMetricHistory.client_id == cid, SiteMetricHistory.source == "indexing"))}


def points(db, cid):
    db.expire_all()
    return {date.fromisoformat(p["day"]): p for p in mh.series(db, cid, "indexing", 13)["points"]}


@pytest.mark.parametrize("rows, want", [
    ([(stamp(D, 9), 100), (stamp(D, 18), 101)], 101),
    ([(stamp(D, 18), 101), (stamp(D, 9), 100)], 101),  # порядок строк в ответе не важен
    ([(stamp(D, 9), 100), (stamp(D, 9), 101)], None),  # одно время, разные числа
    ([("2026-12-10", 100), ("2026-12-10", 101)], None),
    ([("2026-12-10", 100), ("2026-12-10", 100)], 100),
    ([(stamp(D, 9), 100), ("2026-12-10", 101)], None),
    ([("2026-12-10T10:00:00", 100), (stamp(D, 9), 101)], None),  # время без пояса с временем с поясом не сравнить
    ([("2026-12-10T99:00", 100), (stamp(D, 9), 101)], None),
    ([("2026-12-10 что-то", 100)], 100),
    ([(stamp(D), 0)], 0),
    ([(stamp(D), 7.0)], 7),
    ([(stamp(D), 7.5)], None),
    ([("2026-12-09T22:00:00+00:00", 8)], 8),  # 01:00 следующего дня по Москве
    ([(stamp(date(2026, 12, 31)), 5)], None),
    ([(stamp(date(2026, 11, 30)), 5)], None),
])
def test_pages_by_day(rows, want):
    got = wc.pages_by_day(rows, date(2026, 12, 1), date(2026, 12, 30))
    assert got == ({} if want is None else {D: want})


def test_chart_shows_past_days_and_keeps_gaps(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.hist_points = [(stamp(ago(30)), 100), (stamp(ago(28)), 0), (stamp(ago(27)), 98), (stamp(ago(0)), 70)]
    counts = collect(gw, api)
    assert counts["indexing_ok"] == 1 and counts["index_history_days"] == 3 and counts["index_history_differs"] == 1
    got = points(db, cid)
    assert got[ago(30)]["values"] == {"pages_in_search": 100}  # по статьям прошлого Яндекс не знает: чисел нет
    assert got[ago(30)]["origin"] == "backfilled"
    assert got[ago(29)]["values"] is None  # пропуск остается пропуском
    assert got[ago(28)]["values"]["pages_in_search"] == 0  # присланный ноль это ноль
    # сегодняшняя точка: сам сбор (сводка), а не история
    assert got[ago(0)]["origin"] == "observed" and got[ago(0)]["values"]["pages_in_search"] == 40
    assert api.names().count("history_in_search") == 1  # лишнего вызова нет


def test_downloaded_pages_never_stand_for_pages_in_search(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.hist_ago["in_search"] = None  # истории «в поиске» нет, история загрузки роботом есть
    counts = collect(gw, api)
    assert counts["index_history_days"] == 0 and set(stored(db, cid)) == {ago(0)}


def test_collected_point_is_never_overwritten(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.hist_points = [(stamp(ago(2)), 30)]
    collect(gw, api)
    row = stored(db, cid)[ago(0)]
    full = dict(row.data)
    # вчера был сбор: у точки есть числа по статьям, а у истории их нет
    row.day = ago(1)
    db.commit()
    api.hist_points = [(stamp(ago(2)), 33), (stamp(ago(1)), 44)]
    counts = collect(gw, api, force=True)
    assert counts["index_history_days"] == 2 and counts["index_history_differs"] == 0  # 44 и 40 в сводке: близко
    rows = stored(db, cid)
    assert rows[ago(1)].origin == "observed" and rows[ago(1)].data == full
    assert rows[ago(2)].data == {"pages_in_search": 33} and len(rows) == 3  # поправка Яндекса, без повторов


def test_failed_source_and_failed_write_keep_the_rest(web, db, gw, monkeypatch):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.hist_points = [(stamp(ago(5)), 10**9)]  # число вне каталога: прошлые дни не пишутся, сбор остается
    counts = collect(gw, api)
    assert counts["indexing_ok"] == 1 and counts["error"] == 0 and counts["index_history_days"] == 0
    assert set(stored(db, cid)) == {ago(0)}
    api.hist_points = [(stamp(ago(5)), 10)]
    api.fail["history_indexing"] = ApiError("rate_limited", 90)  # источник не дописан: прошлых дней тоже нет
    collect(gw, api, force=True)
    assert set(stored(db, cid)) == {ago(0)}


def test_other_site_does_not_get_the_days(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.hist_points = [(stamp(ago(5)), 10)]
    collect(gw, api)
    assert points(db, cid)[ago(5)]["values"]["pages_in_search"] == 10
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.webmaster_host_id = "https:other.example.ru:443"
    db.commit()
    assert mh.series(db, cid, "indexing", 13)["reason"] == "not_collected_yet"


def test_comparison_prefers_a_collected_point(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.hist_points = [(stamp(ago(28)), 25)]
    collect(gw, api)
    compare = mh.series(db, cid, "indexing", 13)["compare"]
    assert compare["changes"]["pages_in_search"]["delta"] == 15  # до подключения сравнить можно только страницы
    assert compare["changes"]["articles_published"]["delta"] is None
    subject = stored(db, cid)[ago(0)].subject
    db.add(SiteMetricHistory(client_id=cid, source="indexing", subject=subject, day=ago(29), grain="snapshot",
                             origin="observed", fetched_at=now(),
                             data={"articles_published": 0, "pages_in_search": 20}))
    db.commit()
    compare = mh.series(db, cid, "indexing", 13)["compare"]
    assert compare["previous"]["day"] == ago(29).isoformat() and compare["changes"]["pages_in_search"]["delta"] == 20
