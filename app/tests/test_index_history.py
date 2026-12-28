"""Страницы в поиске за прошлые дни из истории Вебмастера (Issue #940): разбор строк, запись точек и ряд графика.
Яндекс не вызывается: поддельный Вебмастер из test_webmaster_collect."""
from datetime import date, datetime, time, timedelta

import pytest
from sqlalchemy import delete, select
from test_webmaster_collect import HOST, SITE, FakeWm, collect, journal, make_published, setup_client

from echo_api import insights
from echo_api import metric_history as mh
from echo_api import site_health as sh
from echo_api import webmaster_collect as wc
from echo_api.database import session_factory
from echo_api.models import Client, Site, SiteMetricHistory, now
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
    ([("9999-12-31T23:59:59Z", 5), ("0001-01-01T00:00:00,000+0300", 5), (stamp(D), 6)], 6),  # край календаря
])
def test_pages_by_day(rows, want):
    got = wc.pages_by_day([(at, n, "") for at, n in rows], date(2026, 12, 1), date(2026, 12, 30))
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
    assert counts["index_history_days"] == 1 and counts["index_history_differs"] == 0  # 44 и 40 в сводке: близко
    rows = stored(db, cid)
    assert rows[ago(1)].origin == "observed" and rows[ago(1)].data == full
    assert rows[ago(2)].data == {"pages_in_search": 33} and len(rows) == 3  # поправка Яндекса, без повторов


def test_impossible_number_and_failed_source_keep_the_rest(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.hist_points = [(stamp(ago(5)), 10**9), (stamp(ago(4)), 40)]  # число вне каталога: без этого дня, сбор остается
    counts = collect(gw, api)
    assert counts["indexing_ok"] == 1 and counts["error"] == 0 and counts["index_history_days"] == 1
    assert set(stored(db, cid)) == {ago(0), ago(4)}
    api.hist_points = [(stamp(ago(5)), 10)]
    api.fail["history_indexing"] = ApiError("rate_limited", 90)  # источник не дописан: прошлых дней тоже нет
    collect(gw, api, force=True)
    assert set(stored(db, cid)) == {ago(0), ago(4)}


@pytest.mark.parametrize("now_pages, days", [(40, {5, 4, 3}), (None, {5, 4, 3}), (0, {5, 4, 3, 2, 1})])
def test_frozen_tail_of_zeros_is_not_an_empty_search(web, db, gw, now_pages, days):
    """Сводка видит страницы, а история кончается нулями: она застыла (Issue #607). Ноль внутри ряда остается."""
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.summary["searchable_pages"] = now_pages
    api.hist_points = [(stamp(ago(n)), v) for n, v in ((5, 40), (4, 0), (3, 40), (2, 0), (1, 0))]
    collect(gw, api)
    assert set(stored(db, cid)) - {ago(0)} == {ago(n) for n in days}


@pytest.mark.parametrize("now_pages, written", [(40, False), (None, False), (0, True)])
def test_history_of_zeros_only_is_frozen_too(web, db, gw, now_pages, written):
    """Во всем окне одни нули, строка есть и за первый его день: при сводке со страницами не пишется ничего."""
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.summary["searchable_pages"] = now_pages
    days = range(1, wc.HISTORY_DAYS + 1)
    api.hist_points = [(stamp(now().date() - timedelta(days=n)), 0) for n in days]
    counts = collect(gw, api)
    assert (set(stored(db, cid)) != {ago(0)}) is written and bool(counts["index_history_days"]) is written
    assert counts["index_history_differs"] == 0


def test_past_days_and_late_articles_are_both_kept(web, db, gw):
    """Один сбор пишет и прошлые дни, и сигнал о статьях, которых нет в поиске: одно действие другого не теряет."""
    cid, _ = setup_client(web, db, gw)
    make_published(db, db.get(Client, cid), "Старая не в поиске", now() - timedelta(days=30), SITE + "/b/")
    api = FakeWm()
    api.listing = {"urls": [SITE + "/zzz"], "total": 1, "complete": True}
    api.hist_points = [(stamp(ago(5)), 40)]
    counts = collect(gw, api)
    assert counts["index_history_days"] == 1 and len(journal(db, cid, "webmaster.not_in_search")) == 1


def test_older_answer_does_not_replace_a_newer_one(web, db, gw):
    """Два сбора пересеклись: ответ, полученный раньше, не затирает более поздний. Сайт в любой записи один."""
    cid, _ = setup_client(web, db, gw)
    for at, site, pages, done in ((now(), HOST.upper() + "/", 12, 1), (now() - timedelta(hours=1), HOST, 7, 0)):
        assert sh.remember_past(session_factory(), cid, "indexing", site, {ago(3): {"pages_in_search": pages}},
                                at) == done
    (row,) = stored(db, cid).values()
    assert row.data == {"pages_in_search": 12} and row.subject == sh.norm_subject(HOST)


def test_history_of_several_indicators_is_not_pages(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.hist_points = [(stamp(ago(5), 9), 100, "SEARCHABLE"), (stamp(ago(5), 10), 7, "EXCLUDED")]
    counts = collect(gw, api)
    assert counts["indexing_ok"] == 1 and set(stored(db, cid)) == {ago(0)}


def test_other_client_with_the_same_site_keeps_own_days(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    other = Client(name="Сосед", slug="sosed")
    db.add(other)
    db.flush()
    db.add(SiteMetricHistory(client_id=other.id, source="indexing", subject=HOST.lower(), day=ago(5), grain="snapshot",
                             origin="backfilled", fetched_at=now() - timedelta(days=1), data={"pages_in_search": 7}))
    db.commit()
    api = FakeWm()
    api.hist_points = [(stamp(ago(5)), 40), (stamp(ago(4)), 41)]
    collect(gw, api)
    assert stored(db, other.id)[ago(5)].data == {"pages_in_search": 7} and set(stored(db, other.id)) == {ago(5)}
    assert stored(db, cid)[ago(5)].data == {"pages_in_search": 40}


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


def test_conclusions_use_collected_points_only(web, db, gw):
    """История может быть в другом масштабе, чем сводка: 400 против 40 это не падение, вывода нет."""
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.hist_points = [(stamp(ago(n)), 400) for n in range(1, 40)]
    assert collect(gw, api)["index_history_differs"] == 1
    site = db.scalar(select(Site).where(Site.client_id == cid))
    assert mh.series(db, cid, "indexing", 13)["compare"]["reason"] == "no_previous_window"
    assert insights.indexing_change(db, cid, site, ago(27), ago(0)) is None
    subject = stored(db, cid)[ago(0)].subject
    db.execute(delete(SiteMetricHistory).where(SiteMetricHistory.day == ago(28)))
    db.add(SiteMetricHistory(client_id=cid, source="indexing", subject=subject, day=ago(28), grain="snapshot",
                             origin="observed", fetched_at=now(),
                             data={"articles_published": 0, "pages_in_search": 20}))
    db.commit()
    compare = mh.series(db, cid, "indexing", 13)["compare"]
    assert compare["previous"]["day"] == ago(28).isoformat() and compare["changes"]["pages_in_search"]["delta"] == 20
    assert insights.indexing_change(db, cid, site, ago(27), ago(0))["before"] == 20
