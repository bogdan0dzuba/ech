"""Недельный отчет: Google, API, режим «поддержка», сбои сборки, команды и стык с рассылкой (Issue #719, решение 744)."""
import json
import pathlib
import sys
from collections import Counter
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in, stable_text
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from test_metrika_collect import FAR, make_client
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
    put_traffic,
    seed,
    source_of,
)

from echo_api import connections as conns
from echo_api import google_oauth as go
from echo_api import numbers_summary, search_updates
from echo_api import site_health as sh
from echo_api import weekly_report as wr
from echo_api import weekly_signals as wsig
from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import (
    Client,
    PlatformAuditLog,
    Site,
    SiteMetricHistory,
    WeeklyReportPart,
)
from echo_api.notify import sender

H = {"Origin": ORIGIN}
GSC = "sc-domain:site1.example.ru"
GOOGLE_PARTS = {"header_google", "summary_google", "start_google", "notes_google", "signals_google",
                "article_review_google"}
TODAY = date(2026, 12, 30)


def connect_google(db, cid):
    conns.save_tokens(db, cid, None, "", y.Tokens("G-ACCESS", "G-REFRESH", FAR, " ".join(go.SCOPES)),
                      provider=conns.GOOGLE)
    db.execute(text("UPDATE site SET gsc_site_url = :u, ga4_property_id = '222' WHERE client_id = :c"),
               {"u": GSC, "c": cid})
    db.commit()


def google_days(db, cid, clicks, visits=None):
    """Числа Google по дням с 7 по 29 декабря и сессии из поиска Google в визитах Метрики не меняются."""
    seed(db, cid, "google_search", date(2026, 12, 7), date(2026, 12, 29),
         lambda i: {"impressions": 1000, "clicks": clicks, "avg_position": 7.0}, subject=GSC)


@pytest.fixture
def both(db, full):
    """Клиент с числами Яндекса, Метрики, источников визитов и подключенным Google."""
    put_traffic(db, full, date(2026, 12, 14), date(2026, 12, 27), {"search_yandex": 6, "search_google": 4})
    connect_google(db, full)
    google_days(db, full, 10)
    return full


# ---- Google: отдельные части, стирание, режим «поддержка» -------------------------------------------------------

def test_google_numbers_live_only_in_google_parts(db, both):
    assert build(both) == "built"
    rows = parts_of(db, both)
    g = source_of(rows, "summary_google", "google_search")
    assert g["status"] == "ok" and g["week"]["values"]["clicks"] == 70
    assert "google_search" not in json.dumps([r.body for n, r in rows.items() if not r.google])
    assert {n for n, r in rows.items() if r.google} == GOOGLE_PARTS
    # сравнение кликов Google с визитами Метрики (70 против 28) читает данные Google: оговорка в части Google
    codes = [n["code"] for n in rows["notes_google"].body["notes"]]
    assert codes == ["anonymized", "pacific", "google_vs_metrika", "incomplete"]  # GA4 выбран, чисел еще нет
    assert "google_vs_metrika" not in json.dumps(rows["notes"].body)


def test_google_disconnect_erases_google_parts_and_keeps_the_rest(db, both):
    build(both)
    build(both, W_1, late=True)
    before = {n for n in parts_of(db, both)}
    assert GOOGLE_PARTS <= before
    assert conns.revoke(db, both, provider=conns.GOOGLE) is True
    db.commit()
    for week in (W0, W_1):
        left = set(parts_of(db, both, week))
        assert left == before - GOOGLE_PARTS  # части Яндекса и общие остаются, Google стерт со всех недель
    assert "google_vs_metrika" not in json.dumps([r.body for r in parts_of(db, both).values()])
    # повторное чтение недели после отключения не возвращает Google, пока клиент не подключил его снова
    assert wr.week_view(db, both, W0)["parts"].keys() == left - {"signals"}  # статусы правил: в ответе signals


def test_support_mode_hides_google_parts_without_numbers(web, db, gw, monkeypatch):
    admin, petr, client = setup_two(web, gw, monkeypatch)
    db.add(Site(client_id=client, url="https://site1.example.ru", engine="wordpress", metrika_counter_id=COUNTER,
                webmaster_host_id=HOST))
    db.commit()
    seed(db, client, "search", date(2026, 12, 7), date(2026, 12, 29), lambda i: SEARCH)
    connect_google(db, client)
    google_days(db, client, 10)
    build(client)
    own = petr.get("/api/reports/weekly/2026-12-21").json()
    assert own["parts"]["summary_google"]["body"]["sources"][0]["week"]["values"]["clicks"] == 70
    assert admin.post("/api/support/start", json=support_go(client), headers=H).status_code == 200
    seen = admin.get("/api/reports/weekly/2026-12-21")
    assert seen.status_code == 200
    parts = seen.json()["parts"]
    for name in GOOGLE_PARTS - {"signals_google"}:  # signals_google в parts не отдается: правила в ответе signals
        assert parts[name] == {"status": "no_data", "reason": "support_hidden", "body": None}
    assert "signals_google" not in parts
    assert "google_search" not in json.dumps(parts["header"]) and parts["summary_yandex"]["body"] is not None
    assert admin.get("/api/reports/weekly").status_code == 200


# ---- API: списки, три состояния, изоляция проектов ---------------------------------------------------------------

def api_client(web, db, **site):
    sign_in(web)
    client = web.get("/api/me").json()["client"]["id"]
    db.add(Site(client_id=client, url="https://site1.example.ru", engine="wordpress", metrika_counter_id=COUNTER,
                webmaster_host_id=HOST, **site))
    db.commit()
    return client


def test_api_three_states_filled_new_and_source_failure(web, db):
    client = api_client(web, db)
    # новый проект: чисел нет, отчета нет, ждать нечего
    body = web.get("/api/reports/weekly").json()
    assert body["weeks"] == [] and body["pending"] is None and body["project_id"] == client
    assert web.get("/api/reports/weekly/2026-12-21").status_code == 404
    # заполненный: числа за две недели, отчет собран
    seed(db, client, "search", date(2026, 12, 7), date(2026, 12, 29), lambda i: SEARCH)
    seed(db, client, "goals", date(2026, 12, 7), date(2026, 12, 29), lambda i: goals(50))
    assert build(client) == "built"
    listing = web.get("/api/reports/weekly").json()
    assert [w["week_start"] for w in listing["weeks"]] == ["2026-12-21"] and listing["weeks"][0]["status"] == "ok"
    detail = web.get("/api/reports/weekly/2026-12-21").json()
    assert detail["week_start"] == "2026-12-21" and detail["week_end"] == "2026-12-27"
    assert detail["parts"]["summary_yandex"]["body"]["sources"][0]["week"]["values"]["clicks"] == 70
    assert detail["signals"]["status"] in ("ok", "partial") and detail["project_id"] == client
    # сбой источника: Яндекс не отвечает, неделя собрана с кодом «источник не собран», числа не потеряны
    assert sh.record_error(db, client, "search", HOST, "yandex_unavailable")
    assert build(client, W_1, late=True) == "built"
    failed = web.get("/api/reports/weekly/2026-12-14").json()
    assert failed["parts"]["header"]["body"]["code"] == 1 and failed["late"] is True
    assert failed["parts"]["summary_yandex"]["body"]["sources"][0]["status"] == "ok"  # прежние числа не потеряны
    by_week = {w["week_start"]: w for w in web.get("/api/reports/weekly").json()["weeks"]}
    assert by_week["2026-12-14"]["code"] == 1 and by_week["2026-12-14"]["late"] is True
    assert by_week["2026-12-21"]["code"] != 1  # собранная до сбоя неделя не меняется


def test_api_validates_week_and_limit_and_requires_login(web, db):
    api_client(web, db)
    assert web.get("/api/reports/weekly/2026-12-22").status_code == 422  # не понедельник
    assert web.get("/api/reports/weekly/not-a-date").status_code == 422
    assert web.get("/api/reports/weekly?limit=0").status_code == 422
    assert web.get("/api/reports/weekly?limit=61").status_code == 422
    assert web.get("/api/reports/weekly/2026-12-21").status_code == 404
    anon = TestClient(app, follow_redirects=False)
    assert anon.get("/api/reports/weekly").status_code == 401
    assert anon.get("/api/reports/weekly/2026-12-21").status_code == 401


def test_api_other_project_is_not_readable(web, db, gw):
    mine = api_client(web, db)
    seed(db, mine, "search", date(2026, 12, 7), date(2026, 12, 29), lambda i: SEARCH)
    seed(db, mine, "goals", date(2026, 12, 7), date(2026, 12, 29), lambda i: goals(50))
    build(mine)
    gw.info = y.YandexUser("5005", "olga", "Ольга")
    other = TestClient(app, follow_redirects=False)
    sign_in(other, "code-9")
    assert other.get("/api/reports/weekly").json()["weeks"] == []
    assert other.get("/api/reports/weekly/2026-12-21").status_code == 404
    assert len(web.get("/api/reports/weekly").json()["weeks"]) == 1


# ---- части: источники визитов, индексация, статьи, нейросети, справочник ---------------------------------------------

def test_goals_without_chosen_leads_is_a_whole_week(db, full):
    build(full)
    goals_src = source_of(parts_of(db, full), "summary_yandex", "goals")
    assert goals_src["status"] == "ok" and goals_src["reason"] is None and goals_src["leads"] == "not_chosen"
    assert goals_src["changes"]["leads"]["reason"] == "leads_not_chosen"
    assert goals_src["week"]["values"]["visits"] == 350


def test_traffic_part_sums_groups_and_percent_needs_base(db, full):
    put_traffic(db, full, date(2026, 12, 14), date(2026, 12, 20), {"search_yandex": 2, "direct": 1})
    put_traffic(db, full, date(2026, 12, 21), date(2026, 12, 27), {"search_yandex": 6, "direct": 1})
    build(full)
    body = parts_of(db, full)["traffic"].body
    line = next(i for i in body["lines"] if i["key"] == "search_yandex")
    assert line["visits"] == 42 and line["previous"]["visits"] == 14
    assert line["change"]["visits"]["pct"] is None and line["change"]["visits"]["reason"] == "small_base"  # было 14 < 20
    total = body["total"]
    assert total["visits"] == 49 and total["previous"]["visits"] == 21 and total["change"]["visits"]["pct"] == 133.3
    assert body["leads"] == "not_chosen" and parts_of(db, full)["traffic"].status == "ok"


def test_traffic_part_is_no_data_when_a_day_is_missing(db, full):
    put_traffic(db, full, date(2026, 12, 21), date(2026, 12, 27))
    db.execute(text("DELETE FROM site_traffic_day WHERE day = '2026-12-24'"))
    db.commit()
    build(full)
    row = parts_of(db, full)["traffic"]
    assert row.status == "no_data" and row.body["reason"] == "incomplete_week" and row.body["lines"] == []


def test_traffic_leading_zeros_before_first_visit_are_not_a_comparison(db, full):
    put_traffic(db, full, date(2026, 12, 14), date(2026, 12, 20), {"search_yandex": 0, "direct": 0}, total=0)
    put_traffic(db, full, date(2026, 12, 21), date(2026, 12, 27), {"search_yandex": 5, "direct": 5})
    build(full)
    body = parts_of(db, full)["traffic"].body
    assert body["previous_reason"] == "before_first_visit"
    assert all(i["change"] is None for i in body["lines"])


def test_ai_part_has_three_layers_and_no_panel_means_no_data(db, full):
    put_traffic(db, full, date(2026, 12, 21), date(2026, 12, 27))
    build(full)
    row = parts_of(db, full)["ai"]
    body = row.body
    assert body["citation"] == {"status": "no_data", "reason": "no_panel", "runs": []}
    assert body["robots"]["reason"] == "no_blog" and body["notes"] == ["robots_not_citation"]
    assert body["humans"]["status"] == "ok"
    assert row.status == "partial"


def test_indexing_sums_from_a_fresh_point_and_cohorts_are_as_of_build_date(db, full):
    sub = HOST.lower()
    for day, shown in ((date(2026, 12, 26), 7), (date(2026, 12, 19), 5), (date(2026, 12, 20) - timedelta(days=9), 1)):
        db.add(SiteMetricHistory(client_id=full, source="indexing", subject=sub, day=day, grain="snapshot",
                                 origin="observed", fetched_at=NOW,
                                 data={"articles_published": shown, "articles_in_search": shown - 1,
                                       "articles_not_in_search_14d": 0, "pages_in_search": 100}))
    db.commit()
    for slug, day in (("a", date(2026, 12, 29)), ("b", date(2026, 12, 20)), ("c", date(2026, 12, 1)),
                      ("d", date(2026, 11, 1))):
        add_published(db, full, slug, day)
    build(full)
    body = parts_of(db, full)["indexing"].body
    assert body["point"]["day"] == "2026-12-26" and body["point"]["values"]["articles_published"] == 7
    assert body["previous_point"]["day"] == "2026-12-19"
    assert body["cohorts_as_of"] == "2026-12-30"
    assert {k: v["published"] for k, v in body["cohorts"].items()} == {"0-6": 1, "7-13": 1, "14-27": 0, "28+": 2,
                                                                         "unknown": 0}
    assert body["cohorts"]["0-6"]["no_state"] == 1 and body["cohorts"]["0-6"]["share_in_search"] is None


def test_indexing_uses_collected_points_only(db, full):
    """Issue #940: точка из истории Вебмастера только для графика, в отчет она не идет, даже если другой нет."""
    full_data = {"articles_published": 7, "articles_in_search": 6, "articles_not_in_search_14d": 0,
                 "pages_in_search": 100}
    for day, origin, data in ((date(2026, 12, 26), "observed", full_data),
                              (date(2026, 12, 27), "backfilled", {"pages_in_search": 90}),
                              (date(2026, 12, 20), "backfilled", {"pages_in_search": 80})):
        db.add(SiteMetricHistory(client_id=full, source="indexing", subject=HOST.lower(), day=day, grain="snapshot",
                                 origin=origin, fetched_at=NOW, data=data))
    db.commit()
    build(full)
    body = parts_of(db, full)["indexing"].body
    assert body["point"] == {"day": "2026-12-26", "values": full_data}
    assert body["previous_point"] == {"day": None, "values": None}


def test_indexing_point_older_than_three_days_before_sunday_is_not_used(db, full):
    db.add(SiteMetricHistory(client_id=full, source="indexing", subject=HOST.lower(), day=date(2026, 12, 20),
                             grain="snapshot", origin="observed", fetched_at=NOW,
                             data={"articles_published": 3, "articles_in_search": 3,
                                   "articles_not_in_search_14d": 0, "pages_in_search": 9}))
    db.commit()
    build(full)
    row = parts_of(db, full)["indexing"]
    assert row.status == "no_data" and row.body["point"] == {"day": None, "values": None}


def add_published(db, cid, slug, day, withdrawn=False):
    from test_article_results import published

    return published(db, cid, slug, day, withdrawn=withdrawn)


def test_articles_part_counts_week_total_and_skips_withdrawn(db, full):
    add_published(db, full, "w1", date(2026, 12, 22))
    add_published(db, full, "w2", date(2026, 12, 27))
    add_published(db, full, "old", date(2026, 12, 1))
    add_published(db, full, "gone", date(2026, 12, 23), withdrawn=True)
    build(full)
    body = parts_of(db, full)["articles"].body
    assert (body["published_week"], body["published_total"]) == (2, 3)
    contribution = body["contribution"]
    assert (contribution["status"], contribution["reason"], contribution["values"]) == ("no_data", "days_missing", None)
    assert body["yandex"]["reason"] == "monitoring_not_enabled" and body["package"] is None


def test_updates_directory_events_overlap_week_and_respect_publication(tmp_path):
    base = tmp_path / "records" / "yandex"
    base.mkdir(parents=True)

    def rec(name, **kw):
        data = {"id": name, "platform": "yandex", "title": "Событие " + name, "event_date": "2026-12-22",
                "editorial_status": "published", "published_at": "2026-12-24", "importance": "minor",
                "status": "completed"} | kw
        (base / (name + ".json")).write_text(json.dumps(data), encoding="utf-8")

    rec("inside")
    rec("major", importance="major", event_date="2026-12-27")
    rec("long", event_date="2026-12-10", end_date="2026-12-22")
    rec("before", event_date="2026-12-10")
    rec("draft", editorial_status="draft")
    rec("future", published_at="2026-12-31")
    (base / "broken.json").write_text("{", encoding="utf-8")
    got = search_updates.week_events(date(2026, 12, 21), date(2026, 12, 27), TODAY, tmp_path / "records")
    assert [e["id"] for e in got] == ["major", "long", "inside"]
    assert got[0]["link"] == "/obnovleniya/yandex/#major"
    empty = tmp_path / "empty"
    empty.mkdir()
    assert search_updates.week_events(date(2026, 12, 21), date(2026, 12, 27), TODAY, empty) == []


def test_updates_directory_keeps_only_google_and_yandex_before_the_limit(tmp_path):
    """Issue #1294: под словами «обновления поиска» не идут события других площадок, и они не вытесняют нужные из
    предела MAX_EVENTS (чужие здесь существенные и раньше по дате, то есть в общей сортировке первые)."""
    def rec(platform, name, **kw):
        folder = tmp_path / platform
        folder.mkdir(exist_ok=True)
        data = {"id": name, "platform": platform, "title": name, "event_date": "2026-12-22",
                "editorial_status": "published", "published_at": "2026-12-23", "importance": "major"} | kw
        (folder / (name + ".json")).write_text(json.dumps(data), encoding="utf-8")

    for i in range(search_updates.MAX_EVENTS):
        rec("max", "max%d" % i, event_date="2026-12-21")
    for platform in ("yandex-maps", "chatgpt", "telegram", "bing"):
        rec(platform, platform + "-news", event_date="2026-12-21")
    rec("google", "g1", importance="minor")
    rec("yandex", "y1", importance="minor")
    got = search_updates.week_events(date(2026, 12, 21), date(2026, 12, 27), TODAY, tmp_path)
    assert [e["id"] for e in got] == ["g1", "y1"]


def test_updates_directory_reads_the_repository_source_and_deploy_packs_it():
    assert search_updates.available() is True
    assert isinstance(search_updates.week_events(date(2026, 12, 21), date(2026, 12, 27), TODAY), list)
    deploy = (pathlib.Path(__file__).resolve().parents[2] / ".github" / "workflows" / "deploy.yml").read_text("utf-8")
    assert "content/echo-ai/updates/records" in deploy and "assets/updates_records" in deploy


def test_notes_part_reports_directory_unavailable_not_empty_week(db, full, monkeypatch):
    monkeypatch.setattr(search_updates, "root", lambda: None)
    build(full)
    assert parts_of(db, full)["notes"].body["updates"] == {"status": "no_data", "reason": "directory_unavailable",
                                                          "events": []}


# ---- сбои сборки, рассылка, бот, команды ---------------------------------------------------------------------------

def test_one_failing_part_does_not_cancel_the_report(db, full, monkeypatch):
    def boom(ctx):
        raise RuntimeError("секретное значение 12345")

    monkeypatch.setattr(wr, "part_ai", boom)
    assert build(full) == "built"
    rows = parts_of(db, full)
    assert rows["ai"].status == "no_data" and rows["ai"].body == {"reason": "internal"}
    assert rows["header"].body["failed_parts"] == ["ai"] and rows["header"].body["code"] == 1
    assert "12345" not in stable_text([r.body for r in rows.values()])
    assert rows["summary_yandex"].status == "ok"


def test_build_failure_does_not_stop_telegram_digest(db, full, monkeypatch, capsys):
    """Сбой сборки отчета: сводки уходят, в журнале код сбоя без значений (report_error=1)."""
    def boom(*a, **k):
        raise RuntimeError("password=hunter2")

    monkeypatch.setattr(wr, "run", boom)
    calls = []

    class FakeRunner:
        def __init__(self, factory):
            pass

        def run_once(self):
            calls.append(1)
            return Counter({"daily1": 1})

    monkeypatch.setattr(sender, "Runner", FakeRunner)
    assert sender.main() == 0
    out = capsys.readouterr().out
    assert calls == [1] and "report_error=1" in out and "daily1=1" in out and "hunter2" not in out
    # даже если упал сам вызов (база недоступна при открытии), сводки идут
    monkeypatch.setattr(wr, "safe_run", boom)
    assert sender.main() == 0 and calls == [1, 1]


def test_bot_not_configured_report_is_built_and_numbers_tell_build_from_sending(db, full, capsys):
    assert sender.main() == 0
    out = capsys.readouterr().out
    assert "no_bot=1" in out and "report_built=2" in out  # сводки стоят, отчеты собраны (две полные недели)
    assert db.scalar(select(func.count()).select_from(WeeklyReportPart).where(WeeklyReportPart.part == "header")) == 2
    from echo_api import numbers_summary as ns

    db.expire_all()
    lines = ns.render(ns.collect(db), NOW)
    line = next(line for line in lines if line.strip().startswith("report:"))
    assert "week=2026-12-21" in line and "status=" in line and "built=2026-12-30" in line and "sent=no_chat" in line
    assert all(ord(ch) < 128 for ch in line)  # только коды, без названий и значений
    assert wr.safe_run(session_factory())["built"] == 0  # повторный запуск ничего не собирает


def test_rebuild_replaces_parts_keeps_late_and_writes_audit(db, full):
    build(full, W_1, late=True)
    slug = db.scalar(select(Client.slug).where(Client.id == full))
    db.execute(text("UPDATE site_metric_history SET data = jsonb_set(data, '{clicks}', '20') "
                    "WHERE source = 'search' AND day BETWEEN '2026-12-14' AND '2026-12-20'"))
    db.commit()
    assert wr.rebuild(session_factory(), slug, W_1, "Яндекс уточнил числа", TODAY) == "built"
    rows = parts_of(db, full, W_1)
    assert source_of(rows, "summary_yandex", "search")["week"]["values"]["clicks"] == 140
    assert all(r.late for r in rows.values())
    audit = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "weekly_report.rebuild")).all()
    assert len(audit) == 1 and audit[0].object_id == slug and audit[0].detail["reason"] == "Яндекс уточнил числа"
    for bad, kw in (("bad_reason", dict(week=W_1, reason="  ")), ("bad_week", dict(week=date(2026, 12, 15), reason="x")),
                    ("week_not_complete", dict(week=date(2026, 12, 28), reason="x")),
                    ("client_not_found", dict(week=W_1, reason="x", slug="nope"))):
        with pytest.raises(wr.ReportError, match=bad):
            wr.rebuild(session_factory(), kw.get("slug", slug), kw["week"], kw["reason"], TODAY)


def test_rebuild_refuses_a_week_without_report(db, full):
    """Несобранную неделю командой не строим: готовый отчет отменил бы плановую сборку, а с ней сообщение в Telegram."""
    slug = db.scalar(select(Client.slug).where(Client.id == full))
    with pytest.raises(wr.ReportError, match="not_built"):
        wr.rebuild(session_factory(), slug, W0, "x", TODAY)
    assert parts_of(db, full, W0) == {}


def test_rebuild_without_platform_key_keeps_the_report(db, full, monkeypatch):
    """Без TOKEN_ENC_KEY находок по запросам нет: пересборка отказывает до удаления прежних частей."""
    build(full, W0)
    before = parts_of(db, full, W0)["header"].built_at
    monkeypatch.delenv("TOKEN_ENC_KEY")
    slug = db.scalar(select(Client.slug).where(Client.id == full))
    with pytest.raises(wr.ReportError, match="key_unavailable"):
        wr.rebuild(session_factory(), slug, W0, "x", TODAY)
    db.expire_all()
    assert parts_of(db, full, W0)["header"].built_at == before


def test_busy_client_is_skipped_and_released_afterwards(db, full):
    other = session_factory()()  # соседний запуск держит блокировку клиента (блокировки обоих видов общие)
    try:
        other.execute(text("SELECT pg_advisory_lock(:ns, :k)"), {"ns": wr.LOCK_NS, "k": wr._lock_key(full)})
        assert build(full) == "busy"
        assert wr.run(session_factory(), today=TODAY)["busy"] >= 1
        assert db.scalar(select(func.count()).select_from(WeeklyReportPart)) == 0
    finally:
        other.execute(text("SELECT pg_advisory_unlock_all()"))
        other.close()
    assert build(full) == "built"


def test_held_client_is_not_built(db, full):
    db.execute(text("UPDATE client SET status = 'closed' WHERE id = :c"), {"c": full})
    db.commit()
    assert build(full) == "held"
    counts = wr.run(session_factory(), today=TODAY)
    assert counts["built"] == 0 and db.scalar(select(func.count()).select_from(WeeklyReportPart)) == 0


# ---- самопроверка границ: время, нули, команда, запасная точка -----------------------------------------------------

def test_week_boundary_follows_moscow_time_not_utc(monkeypatch):
    # вторник 21:30 UTC уже среда 00:30 по Москве: последняя полная неделя заканчивается 27 декабря, дни считаются от среды
    monkeypatch.setattr(wr, "_moment", lambda: datetime(2026, 12, 29, 21, 30, tzinfo=UTC))
    assert wr._today() == date(2026, 12, 30) and wr.last_complete_week(wr._today()) == W0
    monkeypatch.setattr(wr, "_moment", lambda: datetime(2026, 12, 29, 20, 30, tzinfo=UTC))  # еще вторник по Москве
    assert wr._today() == date(2026, 12, 29)
    # воскресенье 23:30 UTC уже понедельник по Москве; полная неделя та же, новая еще не закончилась
    monkeypatch.setattr(wr, "_moment", lambda: datetime(2026, 12, 27, 21, 30, tzinfo=UTC))
    assert wr._today() == date(2026, 12, 28) and wr.last_complete_week(wr._today()) == W0


def test_zero_week_is_a_number_not_a_missing_one(db, cid):
    seed(db, cid, "search", date(2026, 12, 14), date(2026, 12, 27),
         lambda i: {"impressions": 0, "clicks": 0, "avg_position": None})
    seed(db, cid, "goals", date(2026, 12, 14), date(2026, 12, 27), lambda i: goals(0))
    build(cid)
    rows = parts_of(db, cid)
    search = source_of(rows, "summary_yandex", "search")
    assert search["week"]["values"]["clicks"] == 0 and search["week"]["values"]["impressions"] == 0
    assert search["changes"]["clicks"]["now"] == 0 and search["changes"]["clicks"]["reason"] == "small_base"
    assert search["changes"]["clicks"]["pct"] is None and search["changes"]["avg_position"]["now"] is None
    assert rows["header"].body["failed_parts"] == []


def test_token_health_runs_the_report_first_and_survives_its_failure(db, full, monkeypatch, capsys):
    from echo_api import token_health as th

    th._weekly_report(session_factory)
    assert "итог недельного отчета" in capsys.readouterr().out
    assert db.scalar(select(func.count()).select_from(WeeklyReportPart).where(WeeklyReportPart.part == "header")) == 2

    def boom(*a, **k):
        raise RuntimeError("password=hunter2")

    monkeypatch.setattr(wr, "safe_run", boom)
    th._weekly_report(session_factory)  # не падает
    assert "hunter2" not in capsys.readouterr().out


def test_command_run_and_rebuild_return_codes(db, full, capsys, monkeypatch):
    slug = db.scalar(select(Client.slug).where(Client.id == full))
    assert wr.main(["run"]) == 0 and "built=2" in capsys.readouterr().out
    assert wr.main(["rebuild", "--client", slug, "--week", "2026-12-21", "--reason", "проверка"]) == 0
    assert wr.main(["rebuild", "--client", slug, "--week", "2026-12-22", "--reason", "проверка"]) == 2
    assert wr.main(["rebuild", "--client", slug, "--week", "2026-12-21", "--reason", " "]) == 2
    assert wr.main(["rebuild", "--client", "nope", "--week", "2026-12-21", "--reason", "x"]) == 2
    assert wr.main(["rebuild", "--client", slug, "--week", "2026-12-28", "--reason", "x"]) == 2  # неделя не закончилась
    capsys.readouterr()


def test_rebuild_by_client_number_matches_numbers_summary(db, full, capsys):
    """Номер тот же, что `client N` в echo-ctl numbers: порядок по дате создания, а не по имени или id."""
    mine = db.get(Client, full)
    early = Client(slug="zz-early", name="Ранний", created_at=mine.created_at - timedelta(days=2))
    late = Client(slug="aa-late", name="Поздний", created_at=mine.created_at + timedelta(days=2))
    last = Client(slug="ab-last", name="Последний", created_at=mine.created_at + timedelta(days=3))
    db.add_all([early, late, last])
    db.commit()
    order = [c.id for c in numbers_summary.in_order(db)]
    number = order.index(full) + 1
    assert number != len(order) - number + 1  # не середина списка: иначе счет с конца дал бы того же клиента
    assert order.index(early.id) < number - 1 < order.index(late.id)
    assert [v["n"] for v in numbers_summary.collect(db)] == list(range(1, len(order) + 1))
    build(full, W0)
    args = ["rebuild", "--week", W0.isoformat(), "--reason", "Источник уточнил числа (octocat:1)"]
    capsys.readouterr()
    assert wr.main([*args, "--client-number", str(number)]) == 0
    assert capsys.readouterr().out == "итог: built\n"
    db.expire_all()
    audit = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "weekly_report.rebuild")).one()
    assert audit.object_id == mine.slug and audit.detail["reason"] == "Источник уточнил числа (octocat:1)"
    for bad, code in ((0, "client_not_found"), (-1, "client_not_found"), (len(order) + 1, "client_not_found"), (number + 1, "not_built")):
        assert wr.main([*args, "--client-number", str(bad)]) == 2
        assert capsys.readouterr().err == "отказ: %s\n" % code


def test_erase_client_data_removes_report_parts(db, full):
    build(full)
    from echo_api import deletion_rules

    assert deletion_rules.DELETION_RULES["weekly_report_part"].action == deletion_rules.DELETE
    db.execute(text("DELETE FROM client WHERE id = :c"), {"c": full})
    db.commit()
    assert db.scalar(select(func.count()).select_from(WeeklyReportPart)) == 0  # ON DELETE CASCADE


# ---- общие части не несут следов Google (решение 110, правило частей Google) ------------------------------------------

def general_text(rows):
    return json.dumps([(r.body, r.data_as_of.isoformat() if r.data_as_of else None) for _, r in sorted(rows.items())
                       if not r.google], default=str)


def test_google_gap_leaves_no_trace_in_general_parts(db, both):
    """Нет воскресенья только у Google: общие части, код шапки и «данные на» остаются как без Google."""
    db.execute(text("DELETE FROM site_metric_history WHERE source = 'google_search' AND day = '2026-12-27'"))
    db.commit()
    build(both)
    rows = parts_of(db, both)
    assert not any(k in general_text(rows) for k in ("google_search", "google_genai", "google_traffic", "Search Console"))
    assert rows["notes"].body["incomplete_sources"] == [] and "incomplete" not in [
        n["code"] for n in rows["notes"].body["notes"]]
    assert rows["header"].body["code"] != 1 and rows["header"].body["failed_parts"] == []
    # у Google неполнота и свой код К5
    assert "google_search" in rows["notes_google"].body["incomplete_sources"]
    assert "incomplete" in [n["code"] for n in rows["notes_google"].body["notes"]]
    assert rows["header_google"].body["code"] in (1, 2)
    # такой же отчет без Google: общие части совпадают побайтно (кроме времени сборки)
    web_like = general_text(rows)
    assert conns.revoke(db, both, provider=conns.GOOGLE) is True
    db.commit()
    assert general_text(parts_of(db, both)) == web_like


def test_data_as_of_of_general_parts_ignores_google_days(db, both):
    db.execute(text("DELETE FROM site_metric_history WHERE source IN ('search', 'goals') "
                    "AND day IN ('2026-12-26', '2026-12-27')"))
    db.commit()
    build(both)
    rows = parts_of(db, both)
    assert {r.data_as_of for n, r in rows.items() if not r.google} == {date(2026, 12, 25)}
    assert {r.data_as_of for r in rows.values() if r.google} == {date(2026, 12, 27)}


def test_google_part_failure_is_not_counted_in_general_code(db, both, monkeypatch):
    def boom(ctx, keys):
        raise RuntimeError("x")

    real = wr.part_start
    monkeypatch.setattr(wr, "part_start", lambda ctx, keys: boom(ctx, keys) if keys == wr.GOOGLE_SOURCES
                        else real(ctx, keys))
    build(both)
    rows = parts_of(db, both)
    assert rows["header"].body["failed_parts"] == [] and rows["header_google"].body["failed_parts"] == ["start_google"]
    assert rows["header_google"].body["code"] == 1 and rows["header"].body["code"] != 1


# ---- приемка «сломай» 744: гонка со стиранием Google, источники визитов, границы --------------------------------------

def test_google_disconnect_during_build_waits_and_erases_the_new_parts(db, both, monkeypatch):
    """С1: отключение Google посреди сборки ждет ее конца и стирает части, которые сборка успела записать."""
    import threading

    original, done = wr.build_parts, []

    def slow(ctx):
        parts = original(ctx)  # Google прочитан в снимке сборки

        def other():
            with session_factory()() as s:
                conns.revoke(s, both, provider=conns.GOOGLE)
                s.commit()
            done.append(1)

        worker = threading.Thread(target=other)
        worker.start()
        worker.join(1.5)
        assert worker.is_alive() and not done  # отключение ждет блокировку сборки
        slow.worker = worker
        return parts

    monkeypatch.setattr(wr, "build_parts", slow)
    assert build(both) == "built"
    slow.worker.join(10)
    assert done == [1]
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(WeeklyReportPart).where(
        WeeklyReportPart.client_id == both, WeeklyReportPart.google)) == 0
    assert db.scalar(select(func.count()).select_from(WeeklyReportPart).where(
        WeeklyReportPart.client_id == both, ~WeeklyReportPart.google)) > 0


def test_build_during_google_disconnect_is_busy_and_retried(db, both):
    """Обратный порядок: отключение держит блокировку, сборка не ждет и не пишет (busy), потом собирается без Google."""
    other = session_factory()()
    try:
        other.execute(select(func.pg_advisory_xact_lock(wr.LOCK_NS, wr._lock_key(both))))
        assert build(both) == "busy"
    finally:
        other.rollback()
        other.close()
    assert build(both) == "built"


@pytest.mark.parametrize("provider", [conns.GOOGLE, conns.PROVIDER])
def test_disconnect_that_ended_between_snapshot_and_lock_makes_the_build_busy(db, both, monkeypatch, provider):
    """Снимок берется в начале запроса блокировки: отключение, которое закончилось в этот миг, блокировку уже отпустило,
    а его стирания снимок не видит. Без проверки строк сборка вставила бы стертые числа."""
    real = wr._locked

    def locked(s, client_id):
        s.scalar(select(func.count()).select_from(Client))  # снимок взят
        with session_factory()() as other:
            assert conns.revoke(other, both, provider=provider) is True
        return real(s, client_id)

    monkeypatch.setattr(wr, "_locked", locked)
    assert build(both) == "busy"
    monkeypatch.setattr(wr, "_locked", real)
    assert db.scalar(select(func.count()).select_from(WeeklyReportPart)) == 0
    assert build(both) == "built"


@pytest.mark.parametrize("table", ["site", "connection"])
def test_build_does_not_wait_for_a_locked_row(db, both, table):
    """Держатель строки может сам ждать блокировку сборки (отключение): сборка уступает, взаимного ожидания нет."""
    with session_factory()() as other:
        other.execute(text("SELECT 1 FROM %s WHERE client_id = :c FOR UPDATE" % table), {"c": both})
        assert build(both) == "busy"
    assert build(both) == "built"


def test_locked_row_of_another_client_does_not_stop_the_build(db, both):
    other = make_client(db, 2)
    with session_factory()() as s:
        s.execute(text("SELECT 1 FROM site WHERE client_id = :c FOR UPDATE"), {"c": other})
        assert build(both) == "built"


@pytest.mark.parametrize("where", ["part", "rule", "signals", "health", "google"])
def test_slow_query_cancels_the_whole_build(db, both, monkeypatch, where):
    """Готовый отчет сам не пересобирается: прерванный по времени запрос не должен навсегда стать «нет данных»."""
    def slow(s):
        s.execute(text("SET LOCAL statement_timeout = '50ms'"))
        s.execute(text("SELECT pg_sleep(5)"))

    with monkeypatch.context() as m:
        if where == "part":
            m.setattr(wr, "part_ai", lambda ctx: slow(ctx.db))
        elif where == "rule":
            first = wsig.RULE_FUNCTIONS[0]

            def broken(ctx, out):
                slow(ctx.db)

            m.setattr(wsig, "RULE_FUNCTIONS", (broken,))
            m.setitem(wsig.RULES_OF_FUNCTION, broken, wsig.RULES_OF_FUNCTION[first])
        elif where == "signals":
            m.setattr(wsig, "compute", lambda ctx: slow(ctx.db))
        elif where == "health":
            m.setattr(sh, "_probe_source", lambda site, s, client_id: slow(s))
        else:
            real = conns.get

            def get(s, client_id, provider=conns.PROVIDER):
                health = sys._getframe(1).f_globals["__name__"] == sh.__name__  # только чтение «Здоровья сайта»
                return slow(s) if provider == conns.GOOGLE and health else real(s, client_id, provider=provider)

            m.setattr(sh.conns, "get", get)
        with pytest.raises(DBAPIError):
            build(both)
    assert parts_of(db, both) == {}
    assert build(both) == "built"


def test_build_holds_no_rows_and_cannot_hang(db, both, monkeypatch):
    seen = []
    real = wr.part_ai

    def probe(ctx):
        with session_factory()() as s:
            s.execute(text("SELECT 1 FROM site WHERE client_id = :c FOR UPDATE NOWAIT"), {"c": both})
        seen.append([ctx.db.scalar(text("SHOW " + n)) for n in
                     ("statement_timeout", "idle_in_transaction_session_timeout")])
        return real(ctx)

    monkeypatch.setattr(wr, "part_ai", probe)
    assert build(both) == "built" and seen == [["20s", "1min"]]
    with session_factory()() as s:
        assert s.scalar(text("SHOW statement_timeout")) != "20s"  # только на время сборки


def test_not_a_number_loses_one_part_not_the_week(db, both, monkeypatch):
    monkeypatch.setattr(wr, "part_ai", lambda ctx: {"status": "ok", "body": {"share": float("nan")}})
    assert build(both) == "built"
    rows = parts_of(db, both)
    assert rows["ai"].body == {"reason": "internal"} and rows["header"].body["failed_parts"] == ["ai"]


def test_broken_sql_of_one_health_source_keeps_lock_and_report(db, both, monkeypatch):
    held, real = [], sh._stored_source

    def stored(s, client_id, key, *rest):
        if key == "speed":
            s.execute(text("SELECT нет_такой_функции()"))
        return real(s, client_id, key, *rest)

    def probe(ctx):
        with session_factory()() as s:
            held.append(not s.scalar(select(func.pg_try_advisory_xact_lock(wr.LOCK_NS, wr._lock_key(both)))))
        return {"status": "no_data", "body": {}}

    monkeypatch.setattr(sh, "_stored_source", stored)
    monkeypatch.setattr(wr, "part_ai", probe)
    assert build(both) == "built" and held == [True]
    header = parts_of(db, both)["header"].body
    assert next(s for s in header["sources"] if s["key"] == "speed")["reason"] == "internal"


def test_start_part_of_the_report_reads_up_to_sunday(db, both, monkeypatch):
    from echo_api import metric_days as md

    asked, real = [], md.periods
    monkeypatch.setattr(md, "periods", lambda *a, **k: asked.append(k["upto"]) or real(*a, **k))
    assert build(both) == "built"
    assert set(asked) == {date(2026, 12, 27)}


def test_quiet_tail_of_google_ai_answers_does_not_hold_the_week(db, both):
    seed(db, both, "google_genai", date(2026, 12, 7), date(2026, 12, 27),
         lambda i: {"impressions": 3, "clicks": 0} if i < 16 else None, subject=GSC)
    got = {a["week"]: a for a in plan_of(db, both, TODAY)["actions"]}[W0]
    assert (got["action"], got["reason"]) == ("wait", "sources_incomplete")  # GA4 подключен, а дней нет
    db.execute(text("UPDATE site SET ga4_property_id = NULL"))
    db.commit()
    got = {a["week"]: a for a in plan_of(db, both, TODAY)["actions"]}[W0]
    assert (got["action"], got["reason"]) == ("build", "ok")


def test_traffic_sources_without_sunday_make_the_week_wait_until_friday(db, full):
    put_traffic(db, full, date(2026, 12, 14), date(2026, 12, 26))  # у источников визитов нет воскресенья 27.12
    got = {a["week"]: a for a in plan_of(db, full, date(2026, 12, 30))["actions"]}[W0]
    assert (got["action"], got["reason"]) == ("wait", "sources_incomplete")
    friday = {a["week"]: a for a in plan_of(db, full, date(2027, 1, 1))["actions"]}[W0]
    assert (friday["action"], friday["reason"]) == ("build", "partial")
    put_traffic(db, full, date(2026, 12, 27), date(2026, 12, 27))  # четверговый сбор дописал воскресенье
    assert {a["week"]: a for a in plan_of(db, full, date(2026, 12, 31))["actions"]}[W0]["reason"] == "ok"


def test_clients_without_any_traffic_rows_are_not_held_back(db, full):
    got = {a["week"]: a for a in plan_of(db, full, date(2026, 12, 30))["actions"]}[W0]
    assert (got["action"], got["reason"]) == ("build", "ok")


def plan_of(db, cid, today):
    db.expire_all()
    return wr.plan_client(db, cid, today)


def test_google_connection_read_failure_keeps_the_build_lock(db, both, monkeypatch):
    """Ж1: сбой чтения подключения Google откатывает точку сохранения, а не транзакцию сборки с ее блокировкой."""
    held = []
    real_get, real_ai = conns.get, wr.part_ai

    def broken(db_, client_id, lock=False, provider=conns.PROVIDER):
        if provider == conns.GOOGLE:
            raise RuntimeError("не читается")
        return real_get(db_, client_id, lock=lock, provider=provider)

    def probe(ctx):
        with session_factory()() as s:
            held.append(not s.scalar(select(func.pg_try_advisory_xact_lock(wr.LOCK_NS, wr._lock_key(both)))))
        return real_ai(ctx)

    monkeypatch.setattr(conns, "get", broken)
    monkeypatch.setattr(wr, "part_ai", probe)
    assert build(both) == "built" and held == [True]


def test_start_part_stops_at_the_sunday_of_the_week(db, cid):
    """Ж2: «с начала» для недели считается по ее воскресенье, а не по день сборки."""
    from echo_api import metric_days as md

    seed(db, cid, "search", date(2026, 11, 1), date(2027, 1, 5), lambda i: SEARCH)
    body = md.periods(db, cid, "search", "start", start=date(2026, 11, 1), upto=date(2026, 12, 27))
    assert body["current"]["to"] == "2026-12-27"
    later = md.periods(db, cid, "search", "start", start=date(2026, 11, 1), upto=date(2027, 1, 3))
    assert later["current"]["to"] == "2027-01-03"


def test_ready_after_boundary_status_and_retention(db, full):
    assert [a["action"] for a in plan_of(db, full, date(2026, 12, 29))["actions"] if a["week"] == W0] == ["wait"]  # вторник
    assert [a["action"] for a in plan_of(db, full, date(2026, 12, 30))["actions"] if a["week"] == W0] == ["build"]
    db.execute(text("DELETE FROM site_metric_history WHERE source = 'goals' AND day = '2026-12-27'"))
    db.commit()
    assert wr.status_of(db, full, date(2027, 1, 1) - timedelta(days=1))["report"] == "waiting"  # четверг
    assert wr.status_of(db, full, date(2027, 1, 1))["report"] == "error"  # пятница, отчета нет
    # срок хранения: старая неделя уходит при следующей сборке
    old = date(2023, 12, 18)
    db.add(WeeklyReportPart(client_id=full, week_start=old, part="header", google=False, status="ok", body={},
                            rules_version=1, built_at=NOW))
    db.commit()
    build(full)
    db.expire_all()
    assert db.get(WeeklyReportPart, (full, old, "header")) is None


def test_first_week_uses_moscow_day_not_utc_and_ignores_google_and_backfill(db, cid):
    seed(db, cid, "goals", date(2026, 12, 10), date(2026, 12, 29), lambda i: goals(5),
         fetched=datetime(2026, 12, 27, 21, 30, tzinfo=UTC))  # воскресенье 21:30 UTC уже понедельник 28.12 по Москве
    assert wr.first_week(db, cid) == date(2026, 12, 28)
    connect_google(db, cid)
    seed(db, cid, "google_search", date(2026, 12, 10), date(2026, 12, 29), lambda i: SEARCH, subject=GSC,
         fetched=datetime(2026, 12, 14, 8, 0, tzinfo=UTC))  # Google раньше наблюдений Яндекса: граница не двигается
    seed(db, cid, "search", date(2026, 7, 1), date(2026, 12, 9), lambda i: SEARCH, origin="backfilled",
         fetched=datetime(2026, 12, 30, 8, 0, tzinfo=UTC))  # повторная догрузка позже
    assert wr.first_week(db, cid) == date(2026, 12, 28)
    conns.revoke(db, cid, provider=conns.GOOGLE)
    db.commit()
    assert wr.first_week(db, cid) == date(2026, 12, 28)  # стирание Google границу не меняет


def test_general_code_ignores_google_statuses():
    from types import SimpleNamespace

    ctx = SimpleNamespace(health={"google_search": {"status": "action_required"}, "goals": {"status": "ok"}},
                          errors=[], no_numbers=[], incomplete=[], g_errors=[], g_no_numbers=[], g_incomplete=[])
    assert wr._code_of(ctx) == 0 and wr._code_of(ctx, True) == 3


# ---- строка report в echo-ctl numbers: почему неделя ждет или неполная ------------------------------------------------

def report_line(db, cid):
    db.expire_all()
    return numbers_summary._report(db, cid)


def test_numbers_name_the_sources_a_waiting_week_is_held_by(db, both):
    db.execute(text("UPDATE site SET ga4_property_id = NULL"))
    db.execute(text("DELETE FROM site_metric_history WHERE day = '2026-12-23' AND source IN ('search', 'google_search')"))
    db.commit()
    got = report_line(db, both)
    assert (got["state"], got["reason"], got["why"]) == ("waiting", "sources_incomplete", "google,search")


def test_numbers_say_why_a_built_week_is_not_whole(db, both, monkeypatch):
    db.execute(text("DELETE FROM site_metric_history WHERE day = '2026-12-23' AND source = 'search'"))
    db.commit()
    monkeypatch.setattr(wr, "part_ai", lambda ctx: 1 / 0)
    monkeypatch.setattr(sh, "_sitemap_source", lambda *a: sh._source("sitemap", "Карта", "Яндекс", "error", reason="x"))
    assert build(both) == "built"
    got = report_line(db, both)
    assert got["state"] == "partial" and got["why"].split(",") == ["part:ai", "search:incomplete", "sitemap:error"]
    line = next(s for s in numbers_summary.render(numbers_summary.collect(db), NOW) if "  report: " in s)
    assert line.endswith("why=part:ai,search:incomplete,sitemap:error")


def test_numbers_name_lost_visit_sources_and_stay_short(db, both):
    db.execute(text("DELETE FROM site_traffic_day WHERE day = '2026-12-23'"))
    db.commit()
    assert build(both) == "built"
    assert "traffic:incomplete" in report_line(db, both)["why"].split(",")
    db.execute(text("UPDATE weekly_report_part SET body = jsonb_set(body, '{failed_parts}', "
                    "(SELECT jsonb_agg('part_' || n) FROM generate_series(1, 9) n)) WHERE part = 'header'"))
    db.execute(text("UPDATE weekly_report_part SET body = body - 'incomplete_sources' WHERE part = 'notes'"))
    db.execute(text("UPDATE weekly_report_part SET body = body - 'sources' WHERE part = 'header'"))
    db.commit()
    assert report_line(db, both)["why"] == ",".join("part:part_%d" % i for i in range(1, 7)) + ",more:3"


def test_numbers_have_no_reason_for_a_whole_week_and_for_a_site_without_data(db, both):
    empty = make_client(db, 2)
    assert build(both) == "built"
    for client, week in ((empty, W0), (both, W_1)):  # чужой проект и другая неделя
        db.add(WeeklyReportPart(client_id=client, week_start=week, part="header", google=False, status="ok",
                                body={"failed_parts": ["ai"]}, rules_version=1, built_at=NOW, late=False))
    db.commit()
    got = report_line(db, both)
    assert not [w for w in got["why"].split(",") if w.startswith(("part:", "search", "goals", "google"))]
    assert report_line(db, make_client(db, 3))["why"] == "-"


def test_numbers_say_from_which_week_a_new_site_gets_reports(db, both):
    db.execute(text("UPDATE site_metric_history SET fetched_at = '2026-12-23T04:00:00Z'"))
    db.commit()
    got = report_line(db, both)
    assert (got["state"], got["reason"], got["why"]) == ("waiting", "no_data_yet", "from:2026-12-28")
