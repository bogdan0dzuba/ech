"""Месячный отчет клиенту (Issue #1315, docs/MONTHLY-REPORT.md). Внешние сервисы не вызываются: числа кладутся в базу
так же, как их кладут сборщики."""
import json
from collections import Counter
from datetime import UTC, date, datetime, timedelta

import pytest
from helpers import ORIGIN, sign_in
from sqlalchemy import func, select, text
from test_metrika_collect import make_client
from test_service_package import make_pkg, publish
from test_support_mode import go as support_go
from test_support_mode import setup_two
from test_weekly_report import COUNTER, HOST, SEARCH, goals, put_traffic, seed
from test_weekly_report_api import connect_google

from echo_api import connections as conns
from echo_api import monthly_report as mr
from echo_api import numbers_summary, token_health
from echo_api import weekly_report as wr
from echo_api.database import session_factory
from echo_api.models import Client, MonthlyReportPart, Site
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
    run()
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
    assert run(today=date(2027, 2, 4)) == Counter(wait=1)
    assert run(today=date(2027, 2, 5)) == Counter(built=1)
    assert parts(db, cid)["header"].late is False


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
        "months": [], "next": {"month": "2027-02", "state": "no_data", "from": "2027-03-03", "to": "2027-03-05"}}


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
    assert {n for n, r in rows.items() if r.google} == {"summary_google", "notes_google"}
    assert source(rows, "summary_google", "google_search")["current"]["values"]["clicks"] == 77 * 31
    assert [n["code"] for n in rows["notes_google"].body["notes"]] == ["pacific", "google_vs_metrika"]
    general = json.dumps([r.body for r in rows.values() if not r.google])
    assert "google_vs" not in general and str(77 * 31) not in general
    assert conns.revoke(db, google, provider=conns.GOOGLE) is True
    db.commit()
    assert set(parts(db, google)) == {"header", "materials", "summary_yandex", "traffic", "notes"}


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
    for name in ("summary_google", "notes_google"):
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
    assert mr.list_months(db, full, date(2027, 2, 6))["next"]["state"] == "delayed"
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


def test_busy_client_is_skipped(db, full):
    with session_factory()() as other:
        assert wr._locked(other, full)
        assert mr.build_month(session_factory(), full, JAN, READY) == "busy"
    assert mr.build_month(session_factory(), full, JAN, READY) == "built"
    assert mr.build_month(session_factory(), full, JAN, READY) == "exists"
    assert db.scalar(select(func.count()).select_from(MonthlyReportPart)) == 7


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
        "month": "2027-02", "state": "later", "from": "2027-03-03", "to": "2027-03-05"}
    assert mr.last_day(FEB) == date(2027, 2, 28) and mr.last_day(date(2028, 2, 1)) - date(2028, 2, 1) == timedelta(28)


def test_database_rejects_wrong_day_and_google_flag(db, full):
    for month, part, google in (("2027-01-02", "x", False), ("2027-01-01", "x_google", False)):
        with pytest.raises(Exception):
            db.execute(text("INSERT INTO monthly_report_part (client_id, month_start, part, google, status, body, "
                            "rules_version, built_at) VALUES (:c, :m, :p, :g, 'ok', '{}', 1, now())"),
                       {"c": full, "m": month, "p": part, "g": google})
        db.rollback()

