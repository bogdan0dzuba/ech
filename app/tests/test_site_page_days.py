"""Страницы сайта по дням (Issue #760): сбор кусками, окно «7 дней» и своих дат, честные «нет данных». Яндекс не
вызывается: поддельная Метрика World из test_metrika_collect."""
from collections import Counter
from datetime import date, timedelta

import pytest
from helpers import sign_in
from sqlalchemy import delete, func, select, update
from test_metrika_collect import World
from test_site_pages import PAGE_ROWS, SITE, collect, days, last_day, publish, row, setup_client

from echo_api import lead_goals, numbers_summary
from echo_api import site_page_days as spd
from echo_api import site_pages as sp
from echo_api.collect_budget import Budget
from echo_api.models import Client, Connection, ServicePackage, Site, SitePageDay, SitePageWindow, SiteTrafficDay, now
from echo_api.yandex_api import ApiError


@pytest.fixture
def world():
    return World()


def report(db, cid, first, last):
    db.expire_all()
    return sp.report(db, cid, "custom", (first, last))


def week(db, cid, back=0):
    last = last_day() - timedelta(days=back)
    return report(db, cid, last - timedelta(days=6), last)


def day_calls(world):
    return [q for _t, _p, q in world.calls if q.get("dimensions", "").startswith("ym:s:startURL")
            and "ym:s:date" in q["dimensions"]]


def count(db, *where):
    return db.scalar(select(func.count()).select_from(SitePageDay).where(*where))


def visited(db, cid, since):
    """Разрез по источнику для признака «первый визит»: визиты с дня since."""
    db.execute(update(SiteTrafficDay).where(SiteTrafficDay.client_id == cid, SiteTrafficDay.bucket == "total",
                                            SiteTrafficDay.day >= since).values(visits=5))
    db.commit()


def test_week_sums_days_and_compares_with_week_before(db, gw, world):
    # 7 дней по PAGE_ROWS, раньше вдвое больше визитов на /ceny
    double = [("referral", SITE + "/ceny", 4, {}) if r[1] == SITE + "/ceny" else r for r in PAGE_ROWS]
    cid = setup_client(db, world, rows=days(7, lambda i: PAGE_ROWS) + days(60, lambda i: double, start=7))
    publish(db, cid, "nasha", SITE + "/blog/nasha/", last_day() - timedelta(days=40))
    assert collect(gw, world, cid) == "ok"
    assert count(db) == spd.BACKFILL_DAYS
    body = week(db, cid)
    assert (body["status"], body["reason"], body["period"], body["leads"]) == ("ok", None, "custom", "ok")
    assert body["range"] == {"from": (last_day() - timedelta(days=6)).isoformat(), "to": last_day().isoformat()}
    assert body["previous_range"]["to"] == (last_day() - timedelta(days=7)).isoformat()
    home = row(body, "/")
    assert (home["visits"], home["search"], home["leads"]) == (8 * 7, 5 * 7, 7)
    assert row(body, "/ceny")["visits"] == 2 * 7 and row(body, "/ceny")["previous"]["visits"] == 4 * 7
    assert row(body, "/blog/staraya-statya")["visits"] == 5 * 7  # www и метки сложены
    assert body["total"] == {"visits": 17 * 7, "search": 11 * 7, "leads": 21,
                             "previous": {"visits": 19 * 7, "search": 11 * 7, "leads": 21}}
    assert body["other"]["visits"] == 7 and body["no_page"]["visits"] == 7
    assert row(body, "/blog/nasha")["visits"] is None  # часть визитов без адреса входа: ноль не известен
    assert body["days"] == {"from": (last_day() - timedelta(days=spd.BACKFILL_DAYS - 1)).isoformat(),
                            "to": last_day().isoformat()}


def test_custom_28_days_equal_the_snapshot(db, gw, world):
    cid = setup_client(db, world, rows=days(56, lambda i: PAGE_ROWS[i % 3:]))
    assert collect(gw, world, cid) == "ok"
    mine, ready = report(db, cid, last_day() - timedelta(days=27), last_day()), sp.report(db, cid, "28")
    for body in (mine, ready):
        body.pop("period"), body.pop("fetched_at"), body.pop("days")
        body["rows"].sort(key=lambda r: r["key"])
    assert mine == ready


def test_window_with_a_day_not_collected_has_no_numbers(db, gw, world):
    cid = setup_client(db, world, rows=days(60, lambda i: PAGE_ROWS))
    assert collect(gw, world, cid) == "ok"
    hole = last_day() - timedelta(days=3)
    db.execute(delete(SitePageDay).where(SitePageDay.day == hole))
    db.commit()
    body = week(db, cid)
    assert (body["status"], body["reason"], body["total"], body["rows"]) == ("no_data", "incomplete_window", None, [])
    assert body["days"] == {"from": (hole + timedelta(days=1)).isoformat(), "to": last_day().isoformat()}
    # дыра в прежнем окне: числа есть, сравнения нет
    body = report(db, cid, hole + timedelta(days=1), last_day())
    assert body["total"]["visits"] == 17 * 3 and body["previous_reason"] == "no_previous_window"
    # день позже последнего собранного
    assert week(db, cid, back=-1)["reason"] == "incomplete_window"
    world.calls.clear()
    assert collect(gw, world, cid) == "ok" and week(db, cid)["status"] == "ok"  # дыру закрыл следующий сбор


def test_next_collection_reads_only_the_week(db, gw, world):
    cid = setup_client(db, world)
    assert collect(gw, world, cid) == "ok"
    assert [q["date2"] for q in day_calls(world)] == sorted((q["date2"] for q in day_calls(world)), reverse=True)
    world.calls.clear()
    world.counters[111]["pages"] = days(56, lambda i: [("organic", SITE + "/late", 3, {})])
    assert collect(gw, world, cid) == "ok"
    assert [(q["date1"], q["date2"]) for q in day_calls(world)] == [
        ((last_day() - timedelta(days=6)).isoformat(), last_day().isoformat())]
    assert row(week(db, cid), "/late")["visits"] == 21  # поздние данные недели переписаны
    assert [r["path"] for r in week(db, cid, back=7)["rows"]] and not any(
        r["path"] == "/late" for r in week(db, cid, back=7)["rows"])


def test_goal_choice_rereads_days_and_old_leads_are_not_shown(db, gw, world):
    cid = setup_client(db, world, picked=(1,), rows=days(60, lambda i: PAGE_ROWS))
    world.counters[111].update(goals=[1, 2], reaches={1: 1, 2: 1})
    assert collect(gw, world, cid) == "ok"
    # прежнее окно посчитано по другим целям: визиты сравниваются, заявки нет
    db.execute(update(SitePageDay).where(SitePageDay.day == last_day() - timedelta(days=8)).values(leads_set=5))
    db.commit()
    body = week(db, cid)
    assert body["total"]["leads"] == 21 and body["total"]["previous"] == {"visits": 119, "search": 77, "leads": None}
    assert row(body, "/")["previous"]["leads"] is None
    db.execute(update(Site).where(Site.client_id == cid).values(lead_goal_ids=[2]))
    db.commit()
    body = week(db, cid)
    assert body["leads"] == "no_data" and body["total"]["leads"] is None and row(body, "/")["leads"] is None
    assert body["total"]["visits"] == 119
    assert collect(gw, world, cid) == "ok" and week(db, cid)["leads"] == "ok"
    # перечитаны все дни, а не только последняя неделя
    assert count(db, SitePageDay.leads_set == lead_goals.fingerprint([2])) == count(db) == spd.BACKFILL_DAYS


def test_page_absent_in_previous_days_with_other_goals_has_no_zero_leads(db, gw, world):
    rows = days(7, lambda i: [("organic", SITE + "/new", 1, {1: 1})]) + days(
        60, lambda i: [("organic", SITE + "/old", 1, {})], start=7)
    cid = setup_client(db, world, rows=rows)
    assert collect(gw, world, cid) == "ok"
    assert row(week(db, cid), "/new")["previous"] == {"visits": 0, "search": 0, "leads": 0}
    db.execute(update(SitePageDay).where(SitePageDay.day == last_day() - timedelta(days=8)).values(leads_set=5))
    db.commit()
    assert row(week(db, cid), "/new")["previous"] == {"visits": 0, "search": 0, "leads": None}


def test_new_site_name_rereads_days(db, gw, world):
    cid = setup_client(db, world, rows=days(60, lambda i: [("organic", "https://journal.example.org/a", 2, {})]))
    assert collect(gw, world, cid) == "ok"
    assert week(db, cid)["rows"] == [] and week(db, cid)["other"]["visits"] == 14
    publish(db, cid, "a", "https://journal.example.org/a", last_day() - timedelta(days=50))
    assert collect(gw, world, cid) == "ok"
    body = week(db, cid, back=20)
    assert [r["visits"] for r in body["rows"]] == [14] and body["other"] is None


def test_days_of_different_site_names_are_not_summed(db, gw, world):
    cid = setup_client(db, world, rows=days(60, lambda i: [("organic", "https://journal.example.org/a", 2, {})]))
    assert collect(gw, world, cid) == "ok"
    publish(db, cid, "a", "https://journal.example.org/a", last_day() - timedelta(days=50))
    assert collect(gw, world, cid, budget=Budget(spd.RESERVE - 1)) == "ok"  # перечитана только неделя
    body = week(db, cid)
    assert body["total"]["visits"] == 14 and body["previous_reason"] == "no_previous_window"  # не рост с нуля
    assert body["days"]["from"] == (last_day() - timedelta(days=6)).isoformat()
    assert report(db, cid, last_day() - timedelta(days=27), last_day())["reason"] == "incomplete_window"


def test_article_published_after_the_window_does_not_take_old_visits(db, gw, world):
    cid = setup_client(db, world, rows=days(60, lambda i: PAGE_ROWS))
    publish(db, cid, "s", SITE + "/blog/staraya-statya", last_day() - timedelta(days=7))
    assert collect(gw, world, cid) == "ok"
    assert row(week(db, cid), "/blog/staraya-statya")["group"] == "echo"
    assert row(week(db, cid, back=7), "/blog/staraya-statya")["group"] == "echo"  # вышла в последний день окна
    past = week(db, cid, back=8)
    assert row(past, "/blog/staraya-statya")["group"] == "blog" and past["groups"][0]["pages"] == 0


def test_start_period_failure_does_not_stop_days(db, gw, world, monkeypatch):
    cid = setup_client(db, world)
    db.add(ServicePackage(client_id=cid, plan_title="Тест", articles_per_month=4, term_months=6,
                          started_on=last_day() - timedelta(days=100)))
    db.commit()
    real, order = sp.fetch, []

    def fetch(api, token, counter, first, last, *a, **kw):
        order.append((last - first).days + 1)
        if order[-1] == 101:
            raise ApiError("unavailable")
        return real(api, token, counter, first, last, *a, **kw)

    monkeypatch.setattr(sp, "fetch", fetch)
    collect(gw, world, cid)
    assert order == [28, 28, 90, 90, 90, 101] and count(db) == spd.BACKFILL_DAYS
    # и наоборот: отказ дней не отменяет «с начала работы»
    monkeypatch.setattr(sp, "fetch", real)

    def refuse(*a, **kw):
        raise ApiError("bad_response")

    monkeypatch.setattr(spd, "fetch", refuse)
    notes = Counter()
    assert collect(gw, world, cid, notes=notes) == "ok" and notes == {"pages_bad_response": 1}
    db.expire_all()
    assert db.get(SitePageWindow, (cid, "start")).status == "ok"


def test_dates_before_the_counter_are_no_data(db, gw, world):
    cid = setup_client(db, world, rows=days(10, lambda i: PAGE_ROWS))
    assert collect(gw, world, cid) == "ok"
    visited(db, cid, last_day() - timedelta(days=9))
    body = week(db, cid, back=10)
    assert (body["status"], body["reason"], body["total"], body["rows"]) == ("no_data", "before_counter", None, [])
    body = week(db, cid, back=5)
    assert body["status"] == "ok" and body["data_from"] == (last_day() - timedelta(days=9)).isoformat()
    assert week(db, cid)["data_from"] is None


def test_quiet_dates_after_the_first_visit_are_zeros(db, gw, world):
    """Визиты были раньше, а в окне их нет: это ноль с пояснением, а не «счетчика еще не было»."""
    cid = setup_client(db, world, rows=days(1, lambda i: PAGE_ROWS))
    assert collect(gw, world, cid) == "ok"
    visited(db, cid, last_day() - timedelta(days=9))
    body = week(db, cid, back=1)
    assert (body["status"], body["reason"], body["total"]["visits"]) == ("ok", "no_visits_in_window", 0)


def test_first_date_of_the_calendar_is_an_answer(db, gw, world):
    cid = setup_client(db, world)
    assert collect(gw, world, cid) == "ok"
    assert report(db, cid, date.min, date.min)["reason"] == "incomplete_window"


def test_visits_metrika_did_not_return_are_without_page(db, gw, world):
    cid = setup_client(db, world, rows=days(60, lambda i: PAGE_ROWS))
    world.counters[111]["days_lost"] = True
    assert collect(gw, world, cid) == "ok"
    assert week(db, cid)["no_page"]["visits"] == 7


def test_big_report_is_split_and_one_big_day_is_cut(db, gw, world, monkeypatch):
    monkeypatch.setattr(sp, "MAX_PAGES", 1)
    many = [("organic", SITE + "/p%02d" % n, 30 - n, {}) for n in range(12)]
    cid = setup_client(db, world, rows=days(9, lambda i: many if i == 2 else many[:4]))
    world.counters[111]["pages_page"] = 9
    assert collect(gw, world, cid) == "ok"
    assert count(db) == spd.BACKFILL_DAYS
    stored = {r.day: r.data for r in db.scalars(select(SitePageDay))}
    big = stored.pop(last_day() - timedelta(days=2))
    assert len(big["rows"]) == 9 and big["cut"][:2] == [21 + 20 + 19] * 2
    assert all(d["cut"] is None for d in stored.values())
    body = week(db, cid)
    assert body["cut"]["visits"] == 60 and body["total"]["visits"] == sum(
        r["visits"] for r in body["rows"]) + 60


def test_pages_over_the_day_limit_go_to_cut(db, gw, world, monkeypatch):
    monkeypatch.setattr(sp, "TOP_ROWS", 2)
    four = [("organic", SITE + "/p%d" % n, 9 - n, {}) for n in range(4)]
    cid = setup_client(db, world, rows=days(60, lambda i: four))
    assert collect(gw, world, cid) == "ok"
    body = week(db, cid)
    assert [r["visits"] for r in body["rows"]] == [63, 56] and body["cut"]["visits"] == (7 + 6) * 7


@pytest.mark.parametrize("kw", [{"pages_sampled": True}, {"pages_totals": [1.0]}])
def test_rejected_report_keeps_days(db, gw, world, kw):
    cid = setup_client(db, world)
    assert collect(gw, world, cid) == "ok"
    before = week(db, cid)
    world.counters[111].update(kw)
    notes = Counter()
    assert collect(gw, world, cid, notes=notes) == "ok" and notes == {"pages_bad_response": 1}
    assert week(db, cid) == before


def test_rejected_old_chunk_does_not_stop_the_rest(db, gw, world, monkeypatch):
    cid = setup_client(db, world)
    real, bad = spd.fetch, last_day() - timedelta(days=20)

    def fetch(api, token, counter, first, last, *a, **kw):
        if first <= bad <= last:
            raise sp.SourceError("sampled")
        return real(api, token, counter, first, last, *a, **kw)

    monkeypatch.setattr(spd, "fetch", fetch)
    notes = Counter()
    assert collect(gw, world, cid, notes=notes) == "ok" and notes == {"pages_bad_response": 1}
    assert db.scalars(select(SitePageDay.day)).all() and count(db) == spd.BACKFILL_DAYS - 1  # нет одного плохого дня
    assert count(db, SitePageDay.day == bad) == 0 and week(db, cid)["status"] == "ok"
    monkeypatch.setattr(spd, "fetch", real)
    assert collect(gw, world, cid) == "ok" and count(db) == spd.BACKFILL_DAYS


class Reports:
    """Метрика с заданными ответами: основа и страницы за два дня, по size строк на страницу отчета."""

    def __init__(self, base, pages, totals=None, size=10):
        self.base, self.pages_rows, self.totals, self.size, self.pages_read = base, pages, totals, size, 0

    def metrika_table(self, token, counter, dims, metrics, first, last, *, offset, **kw):
        paged = dims == spd.DAY_DIMENSIONS
        self.pages_read += paged
        rows = self.pages_rows if paged else self.base
        out = [{"dims": [{"id": v, "name": v} for v in d], "values": [n]} for d, n in rows]
        return {"sampled": False, "total_rows": len(rows), "rows": out[offset - 1:offset - 1 + self.size],
                "totals": self.totals if self.totals and not paged else [sum(n for _, n in rows)]}


D1, D2 = "2026-12-01", "2026-12-02"
HOST = "site1.example.ru"
BASE = [(("organic", D1), 5), (("organic", D2), 5)]


def read(api):
    return spd.fetch(api, "t", 111, date(2026, 12, 1), date(2026, 12, 2), frozenset({HOST}))


@pytest.mark.parametrize("api, code", [
    (Reports(BASE, [], totals=[11]), "totals_less"),
    (Reports(BASE, [], totals=[9]), "totals_more"),
    (Reports([BASE[0], BASE[0]], []), "duplicate_row"),
    (Reports(BASE, [((HOST, "/a", D1, "organic"), 2)] * 2), "duplicate_row"),
    (Reports(BASE, [((HOST, "/a", D1, "organic"), 6)]), "page_exceeds"),
    (Reports(BASE, [((HOST, "/a", "2026-12-03", "organic"), 1)]), "day_out_of_range"),
    (Reports(BASE, [((HOST, "/a", None, "organic"), 1)]), "bad_day"),
])
def test_reports_that_do_not_agree_are_rejected(api, code):
    with pytest.raises(sp.SourceError) as e:
        read(api)
    assert str(e.value) == code


def test_too_big_report_is_not_read_to_the_end(monkeypatch):
    monkeypatch.setattr(sp, "MAX_PAGES", 3)
    monkeypatch.setattr(spd, "METRIKA_TABLE_LIMIT", 1)
    api = Reports(BASE, [((HOST, "/p%d" % n, D1, "organic"), 1) for n in range(5)], size=1)
    with pytest.raises(spd.TooLarge):
        read(api)
    assert api.pages_read == 1


def test_all_chunks_rejected_stop_after_a_few_splits(db, gw, world, monkeypatch):
    cid, calls = setup_client(db, world), []

    def fetch(api, token, counter, first, last, *a, **kw):
        calls.append((first, last))
        raise sp.SourceError("sampled")

    monkeypatch.setattr(spd, "fetch", fetch)
    assert collect(gw, world, cid) == "ok" and count(db) == 0
    # при шести делениях 13 запросов, дальше Яндекс не трогаем. Число, а не SPLITS: рост предела тест должен заметить
    assert len(calls) <= 13


def test_page_report_bigger_than_base_is_rejected(db, gw, world, monkeypatch):
    cid = setup_client(db, world)
    real = world.pages

    def pages(c, params):
        out = real(c, params)
        if params["dimensions"].startswith("ym:s:startURL") and "ym:s:date" in params["dimensions"] and out["data"]:
            out["data"][0]["metrics"][0] += 100
        return out

    monkeypatch.setattr(world, "pages", pages)
    collect(gw, world, cid)
    assert count(db, SitePageDay.day > last_day() - timedelta(days=56)) == 0


def test_little_time_left_stores_the_week_and_leaves_the_rest(db, gw, world):
    cid = setup_client(db, world)
    assert collect(gw, world, cid, budget=Budget(spd.RESERVE - 1)) == "ok"
    assert count(db) == spd.REFRESH_DAYS and week(db, cid)["previous_reason"] == "no_previous_window"
    assert collect(gw, world, cid) == "ok" and count(db) == spd.BACKFILL_DAYS


def test_no_days_yet_says_why(db, gw, world):
    cid = setup_client(db, world)
    assert week(db, cid)["reason"] == "not_collected_yet"
    world.fail[(111, "pages")] = ApiError("unavailable")
    collect(gw, world, cid)
    body = week(db, cid)
    assert (body["status"], body["reason"], body["days"]) == ("error", "yandex_unavailable", None)


def test_counter_change_drops_days_of_the_old_one(db, gw, world):
    cid = setup_client(db, world)
    assert collect(gw, world, cid) == "ok"
    # день прежнего счетчика старше срока перечитывания: новый сбор его не переписывает, а стирает
    db.execute(update(SitePageDay).where(SitePageDay.day == last_day()).values(
        day=last_day() - timedelta(days=spd.BACKFILL_DAYS + 20)))
    db.commit()
    world.add(222, "TOKEN-A", goals=[1], pages=days(60, lambda i: [("direct", SITE + "/b", 1, {})]))
    db.execute(update(Site).where(Site.client_id == cid).values(metrika_counter_id=222))
    db.commit()
    assert week(db, cid)["reason"] == "subject_changed"
    assert collect(gw, world, cid) == "ok"
    assert set(db.scalars(select(SitePageDay.subject).distinct())) == {"222"}
    assert [r["path"] for r in week(db, cid)["rows"]] == ["/b"]


def test_first_visit_stale_and_retention(db, gw, world):
    cid = setup_client(db, world, rows=days(10, lambda i: PAGE_ROWS))
    mark = spd.basis(frozenset({"site1.example.ru"}))
    site_id = db.scalar(select(Site.id).where(Site.client_id == cid))
    old = {"client_id": cid, "site_id": site_id, "subject": "111", "data": {}, "fetched_at": now()}
    ages = [(spd.sh.HISTORY_DAYS + 1, mark), (spd.sh.HISTORY_DAYS - 1, mark), (spd.BACKFILL_DAYS + 3, "x")]
    db.add_all([SitePageDay(**old, day=last_day() - timedelta(days=n), basis=b) for n, b in ages])
    db.commit()
    assert collect(gw, world, cid) == "ok"
    # стерты день старше срока хранения и день с прежними именами, который уже не перечитать
    assert count(db) == spd.BACKFILL_DAYS + 1
    assert count(db, SitePageDay.day == last_day() - timedelta(days=spd.sh.HISTORY_DAYS - 1)) == 1
    visited(db, cid, last_day() - timedelta(days=9))
    assert week(db, cid)["previous_reason"] == "before_first_visit"
    db.execute(update(SitePageDay).values(fetched_at=now() - timedelta(days=sp.FRESH_DAYS, hours=1)))
    db.commit()
    assert week(db, cid)["status"] == "stale" and week(db, cid)["total"]


def test_other_client_with_the_same_counter_keeps_own_days(db, gw, world):
    cid = setup_client(db, world)
    other = Client(name="Сосед", slug="sosed")
    db.add(other)
    db.flush()
    site = Site(client_id=other.id, url="https://sosed.example.ru", engine="wordpress", metrika_counter_id=111)
    db.add(site)
    db.flush()
    mine = spd.basis(frozenset({"site1.example.ru"}))
    picked = db.scalar(select(Site.lead_goal_ids).where(Site.client_id == cid))
    # те же имена сайта и цели за давний день (не «уже собран» для первого клиента) и день новее с другими именами
    for ago, basis in ((0, mine), (20, mine), (-1, "x")):
        db.add(SitePageDay(client_id=other.id, site_id=site.id, subject="111", day=last_day() - timedelta(days=ago),
                           fetched_at=now(), basis=basis, leads_set=lead_goals.fingerprint(picked) if picked else None,
                           data={"rows": [["site1.example.ru/sosed", 9, 9, None]], "other": [0, 0, None],
                                 "no_page": [0, 0, None], "cut": None, "total": [9, 9, None]}))
    db.commit()
    assert collect(gw, world, cid) == "ok"
    assert count(db, SitePageDay.client_id == other.id) == 3
    assert count(db, SitePageDay.client_id == cid) == spd.BACKFILL_DAYS
    body = week(db, cid)
    assert body["total"]["visits"] == 119 and "sosed" not in str(body)
    assert body["days"]["to"] == last_day().isoformat()
    # свежесть тоже своя: сосед собран только что, а наши дни старые
    db.execute(update(SitePageDay).where(SitePageDay.client_id == cid).values(
        fetched_at=now() - timedelta(days=sp.FRESH_DAYS, hours=1)))
    db.commit()
    assert week(db, cid)["status"] == "stale"


def test_nothing_about_visitors_is_stored_or_logged(db, gw, world, caplog):
    cid = setup_client(db, world, rows=days(9, lambda i: [("organic", SITE + "/unsubscribe/ivan@example.ru", 1, {}),
                                                          ("direct", "https://chuzhoy.example.com/tayna", 1, {})]))
    with caplog.at_level("DEBUG"):
        assert collect(gw, world, cid) == "ok"
    stored = str([r.data for r in db.scalars(select(SitePageDay))])
    for word in ("ivan", "chuzhoy", "tayna"):
        assert word not in stored and word not in caplog.text
    assert db.get(SitePageWindow, (cid, "28")).status == "ok"


def test_route(web, db, gw, world):
    path = "/api/site/pages?period=%s"
    first, last = (last_day() - timedelta(days=6)).isoformat(), last_day().isoformat()
    assert web.get(path % "custom&from=%s&to=%s" % (first, last)).status_code == 401
    sign_in(web)
    cid = db.scalar(select(Connection.client_id))
    db.add(Site(client_id=cid, url=SITE, engine="wordpress", metrika_counter_id=555))
    db.commit()
    world.add(555, "SECRET-ACCESS-TOKEN-123", pages=days(60, lambda i: PAGE_ROWS))
    assert collect(gw, world, cid) == "ok"
    got = web.get(path % "custom&from=%s&to=%s" % (first, last))
    assert got.status_code == 200 and got.json()["total"]["visits"] == 119
    for bad in ("custom", "custom&from=" + first, "28&from=%s&to=%s" % (first, last),
                "custom&from=%s&to=%s" % (last, first), "7"):
        assert web.get(path % bad).status_code == 422, bad


def test_numbers_summary_compares_days_with_the_snapshot(db, gw, world):
    def flags():
        db.expire_all()
        line = next(x for x in numbers_summary.run() if "metrika/page days:" in x)
        return line.split(": ")[1]

    cid = setup_client(db, world)
    assert flags() == "pagedays=- pagedaysum=- pagefound=- humangaps=-"
    assert collect(gw, world, cid) == "ok"
    assert flags() == "pagedays=%d pagedaysum=ok pagefound=1-9 humangaps=-" % spd.BACKFILL_DAYS
    day = db.scalar(select(SitePageDay).where(SitePageDay.day == last_day()))
    day.data = {**day.data, "total": [15, 0, 0]}
    db.commit()
    assert "pagedaysum=near" in flags()  # 474 против 476
    day.data = {**day.data, "total": [1, 0, 0]}
    db.commit()
    assert "pagedaysum=differ" in flags()
    db.execute(delete(SitePageDay).where(SitePageDay.day == last_day() - timedelta(days=5)))
    db.commit()
    assert flags() == "pagedays=5 pagedaysum=nocmp pagefound=1-9 humangaps=-"
    row = db.get(SitePageWindow, (cid, "90"))
    row.data = {k: v for k, v in row.data.items() if k != "closed"}
    db.commit()
    assert flags() == "pagedays=5 pagedaysum=nocmp pagefound=- humangaps=-"  # окна для выводов нет: не ноль страниц


def test_days_before_the_counter_are_collected_as_empty(db, gw, world, monkeypatch):
    """Отчет без единой строки может прийти без итога: старые дни собраны, а не отвергаются каждый день заново."""
    cid = setup_client(db, world, rows=days(10, lambda i: PAGE_ROWS))
    real = world.pages

    def pages(c, params):
        out = real(c, params)
        return out if out["data"] or "ym:s:date" not in params["dimensions"] else {**out, "totals": [None, None]}

    monkeypatch.setattr(world, "pages", pages)
    assert collect(gw, world, cid, notes=(notes := Counter())) == "ok" and not notes
    assert count(db) == spd.BACKFILL_DAYS
