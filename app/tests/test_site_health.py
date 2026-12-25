"""Здоровье сайта (Issue #114): GET /api/site/health. Яндекс и сайты не вызываются, числа записывает сборщик
(site_health.record) с синтетическими значениями."""
import json
import re
from datetime import UTC, date, datetime, timedelta

import pytest
from helpers import ORIGIN, TOKEN, sign_in, stable_text
from sqlalchemy import select, text

from echo_api import site_health as sh
from echo_api import yandex_oauth as y
from echo_api.models import Connection, Site, SiteMetric, SiteProbe, now

H = {"Origin": ORIGIN}
CHECKED = "2026-12-09T10:00:00Z"


def client_id(db):
    return db.scalar(select(Connection.client_id))


def make_site(db, **over):
    values = {"client_id": client_id(db), "url": "https://example.ru", "engine": "wordpress",
              "metrika_counter_id": 114964106, "webmaster_host_id": "https:example.ru:443"}
    values.update(over)
    db.add(Site(**values))
    db.commit()


def put_probe(db, url="https://example.ru", **over):
    result = {"url": url, "checked_at": now().isoformat(), "status": "ok", "reason": None, "engine": "wordpress",
              "counters": {"status": "found", "ids": ["114964106"]}}
    result.update(over)
    db.add(SiteProbe(client_id=client_id(db), host="example.ru", result=result, result_at=now(), running=False))
    db.commit()


def rec(db, cid, source, data, *a, **kw):
    """Как сборщик: объект измерения берется из текущего сайта клиента. У источников с периодом (search, goals), если
    тест период не задал, берется отрезок «31-1 день до получения чисел»."""
    site = db.scalar(select(Site).where(Site.client_id == cid))
    subject = sh.subject_of(source, site) if site and source in sh.SOURCES else "x"
    if source in sh.SOURCES and sh.SOURCES[source].get("period") and not a and "period_to" not in kw:
        got = kw.get("fetched_at") or now()
        kw["period_from"], kw["period_to"] = got - timedelta(days=31), got - timedelta(days=1)
    return sh.record(db, cid, source, subject, data, *a, **kw)


def rec_err(db, cid, source, code):
    site = db.scalar(select(Site).where(Site.client_id == cid))
    sh.record_error(db, cid, source, sh.subject_of(source, site) if site else "x", code)


def src(body, key):
    return next(s for s in body["sources"] if s["key"] == key)


def get(web):
    r = web.get("/api/site/health")
    assert r.status_code == 200, r.text
    return r.json()


def days_ago(n):
    return now() - timedelta(days=n)


SEARCH = {"impressions": 1200, "clicks": 34, "avg_position": 12.4}
INDEXING = {"articles_published": 10, "articles_in_search": 7, "articles_not_in_search_14d": 2,
            "pages_in_search": 55}
GOALS = {"visits": 480, "visits_no_robots": 470}
SPEED = {"perf_mobile": 71, "perf_desktop": 93, "lcp_ms": 2400, "cls": 0.04}


# ---- доступ -----------------------------------------------------------------------------------------------

def test_requires_login(web):
    assert web.get("/api/site/health").status_code == 401


def test_without_site_every_source_says_no_data_not_zero(web, db, gw):
    sign_in(web)
    body = get(web)
    assert body["site"] is None
    keys = [s["key"] for s in body["sources"]]
    assert keys == ["probe", "connection", "webmaster", "sitemap", "indexing", "search", "diagnostics", "goals",
                    "google_search", "google_genai", "google_traffic", "speed"]
    for s in body["sources"]:
        if s["key"] == "connection":
            assert s["status"] == "no_data" and s["reason"] == "not_checked_yet"  # подключен, проверка еще не шла
            continue
        assert s["status"] == "no_data" and s["reason"] == "site_missing" and s["items"] == [], s


@pytest.mark.parametrize("microsecond", [0, 120018])  # 120018: в generated_at есть подстрока «1200» (флак PR 547)
def test_client_sees_only_own_numbers(web, db, gw, monkeypatch, microsecond):
    real_now = sh.now
    monkeypatch.setattr(sh, "now", lambda: real_now().replace(microsecond=microsecond))
    sign_in(web)
    make_site(db)
    rec(db, client_id(db), "search", SEARCH)
    gw.info = y.YandexUser("2002", "petr", "Петр")
    from fastapi.testclient import TestClient

    from echo_api.main import app
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    other_id = other.get("/api/me").json()["client"]["id"]
    # у второго клиента тот же сайт и те же выбранные хост и счетчик: чтение чисел должно идти строго по client_id
    db.add(Site(client_id=other_id, url="https://example.ru", engine="wordpress", metrika_counter_id=114964106,
                webmaster_host_id="https:example.ru:443"))
    db.commit()
    body = other.get("/api/site/health").json()
    assert body["site"] == "https://example.ru"
    assert src(body, "search")["reason"] == "not_collected_yet" and src(body, "search")["items"] == []
    # числа первого клиента нигде в полях ответа второго (значения, подписи, тексты): ищем число целым словом, а не
    # подстроку JSON (в generated_at бывают микросекунды вроде 120018, это и красило тест)
    leaked = re.findall(r"(?<![\d.])(?:1200|34|12\.4)(?![\d])", json.dumps([x["items"] for x in body["sources"]]))
    assert leaked == []
    assert src(body, "search")["observed_at"] is None


# ---- числа и свежесть --------------------------------------------------------------------------------------

def test_stored_numbers_with_source_date_and_status(web, db, gw):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    start, end = days_ago(31), days_ago(3)
    rec(db, cid, "search", SEARCH, start, end)
    rec(db, cid, "indexing", INDEXING)
    rec(db, cid, "goals", GOALS, start, end)
    rec(db, cid, "speed", SPEED)
    body = get(web)
    s = src(body, "search")
    assert s["status"] == "ok" and s["origin"] == "Яндекс Вебмастер" and s["observed_at"] is not None
    assert s["period"]["from"] and s["period"]["to"]
    values = {i["key"]: i["value"] for i in s["items"]}
    assert values == SEARCH
    assert src(body, "goals")["origin"] == "Яндекс Метрика"
    assert src(body, "speed")["origin"] == "Google PageSpeed Insights"
    assert {i["key"]: i["value"] for i in src(body, "indexing")["items"]} == INDEXING


def test_missing_metric_is_null_not_zero(web, db, gw):
    sign_in(web)
    make_site(db)
    rec(db, client_id(db), "search", {"impressions": 0, "clicks": None})
    items = {i["key"]: i["value"] for i in src(get(web), "search")["items"]}
    assert items == {"impressions": 0, "clicks": None, "avg_position": None}  # 0 показов это измеренный ноль


def test_stale_by_source_schedule(web, db, gw):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    rec(db, cid, "search", SEARCH, fetched_at=days_ago(4))  # раз в сутки: 4 дня это уже старое
    rec(db, cid, "speed", SPEED, fetched_at=days_ago(10))  # раз в неделю: 10 дней еще свежее
    rec(db, cid, "goals", GOALS, fetched_at=days_ago(20))
    body = get(web)
    assert src(body, "search")["status"] == "stale"
    assert src(body, "speed")["status"] == "ok"
    assert src(body, "goals")["status"] == "stale"


def test_one_failing_source_does_not_hide_the_others(web, db, gw):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    rec(db, cid, "search", SEARCH)
    rec(db, cid, "goals", GOALS)
    rec_err(db, cid, "goals", "yandex_unavailable")
    body = get(web)
    goals = src(body, "goals")
    assert goals["status"] == "error" and goals["reason"] == "yandex_unavailable"
    assert {i["key"]: i["value"] for i in goals["items"]} == {
        "visits_no_robots": 470, "visits": 480, "leads": None}  # прежние числа с датой; цели заявок не выбраны
    assert src(body, "search")["status"] == "ok"


def test_error_without_earlier_numbers_has_no_items_and_no_date(web, db, gw):
    sign_in(web)
    make_site(db)
    rec_err(db, client_id(db), "speed", "quota_exceeded")
    s = src(get(web), "speed")
    assert s["status"] == "error" and s["reason"] == "quota_exceeded" and s["items"] == [] and s["observed_at"] is None


def test_internal_failure_of_one_source_is_isolated(web, db, gw, monkeypatch):
    sign_in(web)
    make_site(db)
    rec(db, client_id(db), "search", SEARCH)

    def boom(*a, **k):
        raise RuntimeError("TOKEN-IN-ERROR " + TOKEN)

    monkeypatch.setattr(sh, "_probe_source", boom)
    r = web.get("/api/site/health")
    assert r.status_code == 200
    body = r.json()
    assert src(body, "probe")["status"] == "error" and src(body, "probe")["reason"] == "internal"
    assert src(body, "search")["status"] == "ok"
    assert TOKEN not in r.text and "TOKEN-IN-ERROR" not in r.text


def test_corrupted_stored_numbers_become_no_data(web, db, gw):
    sign_in(web)
    make_site(db)
    rec(db, client_id(db), "search", SEARCH)
    db.execute(text("UPDATE site_metric SET data = '{\"impressions\": \"много\", \"clicks\": -5, \"x\": 1}'"))
    db.commit()
    s = src(get(web), "search")
    assert s["status"] == "error" and s["reason"] == "data_unreadable"  # не «данные свежие» с пустыми числами
    assert s["items"] == []


# ---- подключение и выбор сайта ----------------------------------------------------------------------------

def test_not_connected_hides_yandex_numbers(web, db, gw):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    rec(db, cid, "search", SEARCH)
    rec(db, cid, "speed", SPEED)
    db.execute(text("UPDATE connection SET status = 'revoked', revoked_at = now()"))
    db.commit()
    body = get(web)
    for key in ("connection", "webmaster", "indexing", "search", "goals"):
        assert src(body, key)["status"] == "not_connected" and src(body, key)["items"] == [], key
    assert src(body, "speed")["status"] == "ok"  # скорость не зависит от Яндекса


def test_needs_action_connection_marks_yandex_sources(web, db, gw):
    sign_in(web)
    make_site(db)
    rec(db, client_id(db), "search", SEARCH)
    db.execute(text("UPDATE connection SET status = 'needs_action', reason = 'refresh_rejected'"))
    db.commit()
    body = get(web)
    assert src(body, "connection")["status"] == "action_required"
    assert src(body, "connection")["reason"] == "refresh_rejected"
    s = src(body, "search")
    assert s["status"] == "action_required" and s["reason"] == "refresh_rejected"
    assert s["observed_at"] is not None  # прежние числа остаются с датой


def test_host_and_counter_not_selected(web, db, gw):
    sign_in(web)
    make_site(db, metrika_counter_id=None, webmaster_host_id=None)
    body = get(web)
    assert src(body, "search")["reason"] == "host_not_selected"
    assert src(body, "indexing")["reason"] == "host_not_selected"
    assert src(body, "goals")["reason"] == "counter_not_selected"
    assert src(body, "speed")["reason"] == "not_collected_yet"


# ---- проба и Вебмастер -------------------------------------------------------------------------------------

def test_probe_source(web, db, gw):
    sign_in(web)
    make_site(db)
    assert src(get(web), "probe")["reason"] == "not_checked_yet"
    put_probe(db)
    s = src(get(web), "probe")
    assert s["status"] == "ok"
    texts = {i["key"]: i["text"] for i in s["items"]}
    assert texts["engine"] == "WordPress" and "совпадает" in texts["metrika_in_code"]


def test_probe_counter_without_working_script(web, db, gw):
    sign_in(web)
    make_site(db)
    put_probe(db, counters={"status": "found", "ids": ["114964106"], "inactive": ["114964106"]})
    s = src(get(web), "probe")
    # по этим словам экран раскрывает строку: siteHealthModel.ts, needsLook
    assert "не подтверждена" in {i["key"]: i["text"] for i in s["items"]}["metrika_in_code"]


def test_probe_other_counter_and_other_site_and_failure(web, db, gw):
    sign_in(web)
    make_site(db)
    put_probe(db, counters={"status": "found", "ids": ["11111111"]})
    s = src(get(web), "probe")
    # по этим словам экран раскрывает строку: siteHealthModel.ts, needsLook
    assert "другой счетчик" in {i["key"]: i["text"] for i in s["items"]}["metrika_in_code"]
    db.execute(text("UPDATE site_probe SET result = jsonb_set(result, '{url}', '\"https://old.ru\"')"))
    db.commit()
    assert src(get(web), "probe")["reason"] == "other_site"
    db.execute(text("UPDATE site_probe SET result = jsonb_set(jsonb_set(result, '{url}', '\"https://example.ru\"'), "
                    "'{status}', '\"no_data\"')"))
    db.commit()
    s = src(get(web), "probe")
    assert s["status"] == "no_data" and s["reason"] == "site_unreachable"


def test_probe_old_is_stale(web, db, gw):
    sign_in(web)
    make_site(db)
    put_probe(db, checked_at=days_ago(20).isoformat())
    assert src(get(web), "probe")["status"] == "stale"


def test_webmaster_verification_states(web, db, gw):
    sign_in(web)
    make_site(db)
    assert src(get(web), "webmaster")["reason"] == "not_checked_yet"
    for state, status, reason in [("VERIFIED", "ok", None), ("NONE", "action_required", "verification_needed"),
                                  ("VERIFICATION_FAILED", "action_required", "verification_failed"),
                                  ("IN_PROGRESS", "pending", "verification_running"),
                                  ("INTERNAL_ERROR", "error", "yandex_error")]:
        db.execute(text("UPDATE site SET wm_state = :s, wm_checked_at = now()"), {"s": state})
        db.commit()
        s = src(get(web), "webmaster")
        assert (s["status"], s["reason"]) == (status, reason), state


# ---- запись чисел ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("source,data", [
    ("search", {"impressions": -1}),
    ("search", {"impressions": 10, "clicks": 11}),  # кликов больше показов
    ("search", {"impressions": True}),
    ("search", {"impressions": float("nan")}),
    ("search", {"impressions": 1.5}),
    ("search", {"unknown_key": 1}),
    ("search", {"impressions": "5"}),
    ("indexing", {"articles_published": 3, "articles_in_search": 4}),
    ("speed", {"perf_mobile": 101}),
    ("nonsense", {}),
])
def test_record_rejects_bad_numbers(db, web, gw, source, data):
    sign_in(web)
    with pytest.raises(sh.MetricError):
        rec(db, client_id(db), source, data)
    assert db.scalar(select(SiteMetric)) is None


def test_record_replaces_and_error_keeps_numbers(db, web, gw):
    sign_in(web)
    cid = client_id(db)
    rec(db, cid, "search", SEARCH)
    rec(db, cid, "search", {"impressions": 5})
    row = db.get(SiteMetric, (cid, "search"))
    assert row.data == {"impressions": 5} and row.status == "ok"
    rec_err(db, cid, "search", "bad code!!")
    db.expire_all()
    row = db.get(SiteMetric, (cid, "search"))
    assert row.status == "error" and row.error == "error" and row.data == {"impressions": 5}


def test_metrics_deleted_with_client(db, web, gw):
    sign_in(web)
    cid = client_id(db)
    rec(db, cid, "speed", SPEED)
    db.execute(text("DELETE FROM client WHERE id = :c"), {"c": cid})
    db.commit()
    assert db.scalar(select(SiteMetric)) is None


# ---- без секретов и обещаний -------------------------------------------------------------------------------

def test_response_has_no_tokens_and_no_promises(web, db, gw):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    for source, data in [("search", SEARCH), ("indexing", INDEXING), ("goals", GOALS), ("speed", SPEED)]:
        rec(db, cid, source, data)
    put_probe(db)
    r = web.get("/api/site/health")
    text_ = r.text
    for secret in (TOKEN, "REFRESH-TOKEN-456", "test-secret-value", "access_token", "refresh_token", "enc"):
        assert secret not in text_, secret
    assert "\u0451" not in text_.lower()
    for promise in ("гаранти", "топ-", "рост трафика", "обещ"):
        assert promise not in text_.lower()


def test_utc_dates_are_iso_with_timezone(web, db, gw):
    sign_in(web)
    make_site(db)
    rec(db, client_id(db), "speed", SPEED)
    stamp = src(get(web), "speed")["observed_at"]
    assert datetime.fromisoformat(stamp).tzinfo is not None and datetime.fromisoformat(stamp).astimezone(UTC)


def test_numbers_of_previous_site_are_not_shown_for_new_one(web, db, gw):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    for source, data in [("search", SEARCH), ("goals", GOALS), ("speed", SPEED), ("indexing", INDEXING)]:
        rec(db, cid, source, data)
    assert src(get(web), "search")["status"] == "ok"
    db.execute(text("UPDATE site SET url = 'https://other-site.ru', metrika_counter_id = 5, "
                    "webmaster_host_id = 'https:other-site.ru:443'"))
    db.commit()
    body = get(web)
    for key in ("search", "goals", "speed", "indexing"):
        s = src(body, key)
        assert (s["status"], s["reason"], s["items"], s["observed_at"]) == ("no_data", "subject_changed", [], None), key


def test_error_for_new_subject_drops_numbers_of_old_one(db, web, gw):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    rec(db, cid, "search", SEARCH)
    sh.record_error(db, cid, "search", "https:new.ru:443", "yandex_unavailable")
    db.expire_all()
    row = db.get(SiteMetric, (cid, "search"))
    assert row.data is None and row.subject == "https:new.ru:443"


@pytest.mark.parametrize("code", ["HTTPError: Bearer y0_AgAAAAAAxxxxAATuwQ rejected", "ошибка_токена",
                                  "y0_AgAAAAAAxxxxAATuwQ", "A" * 5, "a" * 33, "", "bad code", None, 5,
                                  "a5c3e3f1b2d4e6f8", "deadbeef" * 4, "some_unlisted_code"])
def test_error_code_never_carries_free_text_or_token_prefix(db, web, gw, code):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    rec_err(db, cid, "goals", code)
    db.expire_all()
    assert db.get(SiteMetric, (cid, "goals")).error == "error"
    assert src(get(web), "goals")["reason"] == "error"


def test_empty_or_all_null_record_is_rejected_and_status_never_ok_without_numbers(db, web, gw):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    for data in ({}, {"impressions": None, "clicks": None}):
        with pytest.raises(sh.MetricError):
            rec(db, cid, "search", data)
    db.add(SiteMetric(client_id=cid, source="speed", subject="https://example.ru", status="ok", data={},
                      fetched_at=now()))
    db.commit()
    s = src(get(web), "speed")
    assert s["status"] == "no_data" and s["reason"] == "no_numbers"


def test_future_dates_and_wrong_order_are_rejected(db, web, gw):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    with pytest.raises(sh.MetricError):
        rec(db, cid, "search", SEARCH, fetched_at=now() + timedelta(days=3650))
    with pytest.raises(sh.MetricError):
        rec(db, cid, "search", SEARCH, now(), now() + timedelta(days=30))
    rec(db, cid, "search", {"impressions": 7}, fetched_at=days_ago(0))
    rec(db, cid, "search", {"impressions": 1}, fetched_at=days_ago(2))  # опоздавшая старая запись не затирает новую
    assert db.get(SiteMetric, (cid, "search")).data == {"impressions": 7}


@pytest.mark.parametrize("source,data", [
    ("search", {"avg_position": 0}),
    ("indexing", {"articles_published": 3, "articles_not_in_search_14d": 4}),
])
def test_more_consistency_rules(db, web, gw, source, data):
    sign_in(web)
    with pytest.raises(sh.MetricError):
        rec(db, client_id(db), source, data)


def test_failing_sql_in_one_source_rolls_back_and_leaves_others(web, db, gw, monkeypatch):
    sign_in(web)
    make_site(db)
    rec(db, client_id(db), "speed", SPEED)

    def bad_sql(site, db_, cid):
        with pytest.raises(Exception):  # noqa: B017 - сам сбой SQL должен случиться, иначе тест ничего не проверяет
            db_.execute(text("SELECT * FROM table_that_does_not_exist"))
        raise RuntimeError("sql failed")

    monkeypatch.setattr(sh, "_probe_source", bad_sql)
    body = get(web)
    assert src(body, "probe")["status"] == "error" and body["site"] == "https://example.ru"
    assert src(body, "speed")["status"] == "ok" and src(body, "search")["reason"] == "not_collected_yet"
    assert src(body, "connection")["status"] != "error"


def test_failed_last_check_does_not_show_connection_as_working(web, db, gw):
    sign_in(web)
    make_site(db)
    for result, expected in [("ok", "ok"), ("expiring", "action_required"), ("unavailable", "error"),
                             ("app_rejected", "error"), ("error", "error"), ("unreadable", "error")]:
        db.execute(text("UPDATE connection SET checked_at = now(), check_result = :r"), {"r": result})
        db.commit()
        s = src(get(web), "connection")
        assert s["status"] == expected, result
        if expected == "error":
            assert s["reason"] == "last_check_failed" and s["items"] == []


def test_connection_and_webmaster_rights_go_stale(web, db, gw):
    sign_in(web)
    make_site(db)
    db.execute(text("UPDATE connection SET checked_at = now() - interval '5 days', check_result = 'ok'"))
    db.execute(text("UPDATE site SET wm_state = 'VERIFIED', wm_checked_at = now() - interval '40 days'"))
    db.commit()
    body = get(web)
    assert src(body, "connection")["status"] == "stale" and src(body, "webmaster")["status"] == "stale"


def test_old_period_is_stale_even_when_collected_today(web, db, gw):
    sign_in(web)
    make_site(db)
    rec(db, client_id(db), "search", SEARCH, days_ago(400), days_ago(371))
    assert src(get(web), "search")["status"] == "stale"


def test_stale_error_run_does_not_override_newer_success(db, web, gw):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    started = days_ago(1)
    assert rec(db, cid, "search", SEARCH, fetched_at=now()) is True
    site = db.scalar(select(Site))
    assert sh.record_error(db, cid, "search", sh.subject_of("search", site), "timeout", started_at=started) is False
    db.expire_all()
    assert db.get(SiteMetric, (cid, "search")).status == "ok"
    assert src(get(web), "search")["status"] == "ok"


def test_record_reports_when_it_was_dropped_as_older(db, web, gw):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    assert rec(db, cid, "search", {"impressions": 7}, fetched_at=days_ago(0)) is True
    assert rec(db, cid, "search", {"impressions": 1}, fetched_at=days_ago(2)) is False


def test_subject_is_normalized_on_write(db, web, gw):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    sh.record(db, cid, "speed", "HTTPS://Example.RU/", SPEED)
    assert src(get(web), "speed")["status"] == "ok"
    for bad in ("", "   ", "/", None, "x" * 301):
        with pytest.raises(sh.MetricError):
            sh.record(db, cid, "speed", bad, SPEED)
        with pytest.raises(sh.MetricError):
            sh.record_error(db, cid, "speed", bad, "timeout")


def test_naive_time_and_bad_period_are_rejected(db, web, gw):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    with pytest.raises(sh.MetricError):
        rec(db, cid, "search", SEARCH, datetime(2026, 12, 1), datetime(2026, 12, 2, tzinfo=UTC))
    with pytest.raises(sh.MetricError):
        rec(db, cid, "search", SEARCH, days_ago(1), days_ago(5))
    with pytest.raises(sh.MetricError):
        sh.record_error(db, cid, "search", "x", "timeout", started_at=datetime(2026, 12, 1))


@pytest.mark.parametrize("source,data", [
    ("indexing", {"articles_published": 10, "articles_in_search": 9, "articles_not_in_search_14d": 5}),
    ("indexing", {"articles_in_search": 9, "pages_in_search": 3}),
    ("search", {"impressions": 0, "avg_position": 3.0}),
])
def test_cross_checks_between_numbers(db, web, gw, source, data):
    sign_in(web)
    with pytest.raises(sh.MetricError):
        rec(db, client_id(db), source, data)


def test_support_mode_reads_clients_health_read_only(web, db, gw, monkeypatch):
    """Админ в режиме «поддержка» видит здоровье сайта клиента (только GET), без записи и без токенов."""
    from fastapi.testclient import TestClient

    from echo_api.main import app
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)  # ivan, суперадмин
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    pid = petr.get("/api/me").json()["client"]["id"]
    db.add(Site(client_id=pid, url="https://petr.example", engine="other", metrika_counter_id=1,
                webmaster_host_id="https:petr.example:443"))
    db.commit()
    rec(db, pid, "search", SEARCH)
    assert web.get("/api/site/health").json()["site"] != "https://petr.example"  # до режима видит свой кабинет
    r = web.post("/api/support/start", json={"client_id": pid, "reason": "проверка здоровья сайта"}, headers=H)
    assert r.status_code == 200, r.text
    body = web.get("/api/site/health").json()
    assert body["site"] == "https://petr.example"
    assert {i["key"]: i["value"] for i in src(body, "search")["items"]} == SEARCH
    assert web.post("/api/site/health", json={}, headers=H).status_code in (403, 405)  # записи нет
    r = web.put("/api/site", json={"url": "https://x.ru", "engine": "other", "metrika_counter_id": None,
                                   "webmaster_host_id": None}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "support_read_only"})
    logged = db.scalar(text("SELECT count(*) FROM platform_audit_log WHERE action = 'support.request' "
                            "AND detail->>'route' = '/api/site/health'"))
    assert logged >= 1


def test_support_mode_does_not_see_google_numbers(web, db, gw, monkeypatch):
    """Поддержка видит у Google только статус и причину: числа, период и дату видит клиент (решение 110)."""
    from fastapi.testclient import TestClient

    from echo_api.main import app
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    pid = petr.get("/api/me").json()["client"]["id"]
    db.add(Site(client_id=pid, url="https://petr.example", engine="other", metrika_counter_id=1,
                webmaster_host_id="https:petr.example:443", gsc_site_url="sc-domain:petr.example"))
    db.add(Connection(client_id=pid, provider="google", provider_uid="", status="active",
                      scopes="https://www.googleapis.com/auth/webmasters.readonly"))
    db.commit()
    rec(db, pid, "search", SEARCH)
    rec(db, pid, "google_search", {"impressions": 900, "clicks": 40, "ctr": 4.44, "avg_position": 7.5})
    own = {s["key"]: s for s in petr.get("/api/site/health").json()["sources"]}
    assert own["google_search"]["status"] == "ok" and own["google_search"]["items"]  # клиент числа видит
    assert web.post("/api/support/start", json={"client_id": pid, "reason": "проверка здоровья сайта"},
                    headers=H).status_code == 200
    seen = {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}
    g = seen["google_search"]
    assert (g["status"], g["reason"], g["items"], g["period"], g["observed_at"]) == (
        "no_data", "support_hidden", [], None, None)
    assert {i["key"]: i["value"] for i in seen["search"]["items"]} == SEARCH  # Яндекс как раньше
    assert "900" not in stable_text(seen["google_search"])
    # «Google не вернул строк» и дата проверки тоже видны только клиенту
    sh.record_error(db, pid, "google_traffic", "111", "no_rows")
    db.execute(text("UPDATE site SET ga4_property_id = '111'"))
    db.execute(text("UPDATE connection SET scopes = scopes || ' https://www.googleapis.com/auth/analytics.readonly' "
                    "WHERE provider = 'google'"))
    db.commit()
    own = {s["key"]: s for s in petr.get("/api/site/health").json()["sources"]}
    assert (own["google_traffic"]["reason"], bool(own["google_traffic"]["note"])) == ("google_no_rows", True)
    seen = {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}
    t = seen["google_traffic"]
    assert (t["status"], t["reason"], t["note"], t["observed_at"], t["items"]) == (
        "no_data", "support_hidden", None, None, [])


# ---- замечания приемок PR 276 (Issue #289) ------------------------------------------------------------------

def subj(db, source="search"):
    return sh.subject_of(source, db.scalar(select(Site)))


def test_attempt_time_orders_failure_and_success_not_data_date(db, web, gw):
    """Более старый успех не перекрывает более новый сбой того же объекта: сравнение по времени попытки."""
    sign_in(web)
    make_site(db)
    cid, s = client_id(db), None
    s = subj(db)
    t0, t1, t2 = days_ago(2), days_ago(1), days_ago(0)
    assert sh.record(db, cid, "search", s, SEARCH, t0 - timedelta(days=30), t0, fetched_at=t0) is True
    assert sh.record_error(db, cid, "search", s, "timeout", started_at=t2) is True
    # опоздавший успех: числа получены позже прежних (t1 > t0), но прогон начался раньше сбоя (t1 < t2)
    assert sh.record(db, cid, "search", s, {"impressions": 1}, t1 - timedelta(days=30), t1, fetched_at=t1) is False
    db.expire_all()
    row = db.get(SiteMetric, (cid, "search"))
    assert (row.status, row.error, row.data) == ("error", "timeout", SEARCH)
    assert src(get(web), "search")["status"] == "error"
    # прогон новее сбоя заменяет его и снимает код сбоя
    assert sh.record(db, cid, "search", s, {"impressions": 2}, now() - timedelta(days=30), now()) is True
    db.expire_all()
    row = db.get(SiteMetric, (cid, "search"))
    assert (row.status, row.error, row.data) == ("ok", None, {"impressions": 2})


def test_failure_codes_are_ordered_by_attempt_time(db, web, gw):
    sign_in(web)
    make_site(db)
    cid, s = client_id(db), subj(db, "speed")
    assert sh.record_error(db, cid, "speed", s, "timeout", started_at=days_ago(1)) is True
    assert sh.record_error(db, cid, "speed", s, "rate_limited", started_at=days_ago(3)) is False  # старее: не затирает
    db.expire_all()
    assert db.get(SiteMetric, (cid, "speed")).error == "timeout"
    assert sh.record_error(db, cid, "speed", s, "quota_exceeded", started_at=days_ago(0)) is True
    db.expire_all()
    row = db.get(SiteMetric, (cid, "speed"))
    assert row.error == "quota_exceeded" and row.attempted_at > days_ago(1)


def test_attempted_at_defaults_and_validation(db, web, gw):
    sign_in(web)
    make_site(db)
    cid, s = client_id(db), subj(db, "speed")
    got = days_ago(2)
    sh.record(db, cid, "speed", s, SPEED, fetched_at=got)
    assert db.get(SiteMetric, (cid, "speed")).attempted_at == got  # без attempted_at: время получения чисел
    sh.record(db, cid, "speed", s, SPEED, fetched_at=now(), attempted_at=now() - timedelta(minutes=3))
    db.expire_all()
    assert db.get(SiteMetric, (cid, "speed")).attempted_at < now() - timedelta(minutes=2)
    with pytest.raises(sh.MetricError):  # прогон не мог начаться позже, чем получены его числа
        sh.record(db, cid, "speed", s, SPEED, fetched_at=days_ago(1), attempted_at=days_ago(0))
    with pytest.raises(sh.MetricError):
        sh.record(db, cid, "speed", s, SPEED, attempted_at=now() + timedelta(days=2))


def test_error_after_success_keeps_date_of_earlier_numbers(db, web, gw):
    """Сбой обновляет время попытки, но не дату данных: «данные от» остается прежней, период тоже."""
    sign_in(web)
    make_site(db)
    cid, s = client_id(db), subj(db)
    got = days_ago(2)
    p_from, p_to = got - timedelta(days=30), got - timedelta(days=1)
    sh.record(db, cid, "search", s, SEARCH, p_from, p_to, fetched_at=got)
    sh.record_error(db, cid, "search", s, "timeout", started_at=days_ago(0))
    db.expire_all()
    row = db.get(SiteMetric, (cid, "search"))
    assert row.fetched_at == got and row.period_from == p_from and row.period_to == p_to and row.data == SEARCH
    assert row.attempted_at > got
    shown = src(get(web), "search")
    assert shown["observed_at"] == got.isoformat() and shown["period"]["to"] == p_to.isoformat()


def test_error_for_new_subject_drops_period_and_date_of_old_one(db, web, gw):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    rec(db, cid, "search", SEARCH)
    at = days_ago(0)
    sh.record_error(db, cid, "search", "https:new.ru:443", "timeout", started_at=at)
    db.expire_all()
    row = db.get(SiteMetric, (cid, "search"))
    assert (row.data, row.period_from, row.period_to, row.fetched_at) == (None, None, None, at)


@pytest.mark.parametrize("source,data", [("search", SEARCH), ("goals", GOALS)])
def test_period_is_required_with_both_edges_for_search_and_goals(db, web, gw, source, data):
    sign_in(web)
    make_site(db)
    cid, s = client_id(db), subj(db, source)
    edge = days_ago(1)
    for kw in ({}, {"period_from": edge}, {"period_to": edge}):
        with pytest.raises(sh.MetricError, match="period_required"):
            sh.record(db, cid, source, s, data, **kw)
    assert db.scalar(select(SiteMetric)) is None
    assert sh.record(db, cid, source, s, data, days_ago(31), days_ago(1)) is True


@pytest.mark.parametrize("source,data", [("indexing", INDEXING), ("speed", SPEED)])
def test_snapshot_sources_need_no_period(db, web, gw, source, data):
    sign_in(web)
    make_site(db)
    assert sh.record(db, client_id(db), source, subj(db, source), data) is True


def test_period_end_cannot_be_after_fetch_time(db, web, gw):
    sign_in(web)
    make_site(db)
    cid, s = client_id(db), subj(db)
    got = days_ago(10)
    with pytest.raises(sh.MetricError, match="period_after_fetch"):
        sh.record(db, cid, "search", s, SEARCH, days_ago(40), days_ago(2), fetched_at=got)  # числа «из будущего»
    sh.record(db, cid, "search", s, SEARCH, got - timedelta(days=30), got + timedelta(hours=23), fetched_at=got)
    with pytest.raises(sh.MetricError, match="period_after_fetch"):
        sh.record(db, cid, "search", s, SEARCH, got - timedelta(days=30), got + timedelta(days=1, hours=1),
                  fetched_at=got)


def test_reading_rejects_rows_not_written_by_record(db, web, gw):
    """Глубокая защита при чтении: период, конец периода после получения, код сбоя как текст."""
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    subject = subj(db)
    got = days_ago(1)
    base = {"client_id": cid, "source": "search", "subject": subject, "status": "ok", "data": SEARCH, "fetched_at": got,
            "attempted_at": got}
    for bad in ({"period_from": None, "period_to": None},
                {"period_from": got - timedelta(days=30), "period_to": None},
                {"period_from": got - timedelta(days=30), "period_to": got + timedelta(days=3)}):
        db.execute(text("DELETE FROM site_metric"))
        db.add(SiteMetric(**{**base, **bad}))
        db.commit()
        s = src(get(web), "search")
        assert (s["status"], s["reason"], s["items"]) == ("error", "data_unreadable", []), bad
    db.execute(text("DELETE FROM site_metric"))
    db.add(SiteMetric(**{**base, "period_from": got - timedelta(days=30), "period_to": got}))
    db.commit()
    assert src(get(web), "search")["status"] == "ok"


def test_reading_never_returns_free_text_error_code(db, web, gw):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    rec_err(db, cid, "speed", "timeout")
    db.execute(text("UPDATE site_metric SET error = 'Bearer y0_AgAAAAAAxxxxAATuwQ'"))
    db.commit()
    r = web.get("/api/site/health")
    assert src(r.json(), "speed")["reason"] == "error" and "y0_AgAAAA" not in r.text
    db.execute(text("UPDATE site_metric SET error = 'timeout'"))
    db.commit()
    assert src(get(web), "speed")["reason"] == "timeout"  # код из списка проходит как есть


def test_database_refuses_ok_with_error_code_and_other_bad_rows(db, web, gw):
    sign_in(web)
    cid = client_id(db)
    for status, error, data in (("ok", "'timeout'", "'{\"perf_mobile\": 1}'"), ("error", "NULL", "NULL"),
                                ("ok", "NULL", "NULL")):
        with pytest.raises(Exception, match="ck_site_metric"):
            db.execute(text("INSERT INTO site_metric (client_id, source, subject, status, error, data, fetched_at, "
                            "attempted_at) VALUES (:c, 'speed', 'x', :s, %s, %s, now(), now())" % (error, data)),
                       {"c": cid, "s": status})
        db.rollback()


def test_dropped_write_does_not_commit_foreign_session_changes(db, web, gw):
    """record и record_error фиксируют сессию только при записи; отброшенная запись чужие правки не коммитит."""
    from echo_api.database import session_factory

    sign_in(web)
    make_site(db)
    cid, s = client_id(db), subj(db, "speed")
    sh.record(db, cid, "speed", s, SPEED, fetched_at=now())

    def url_in_other_session():
        with session_factory()() as other:
            return other.scalar(text("SELECT url FROM site"))

    db.execute(text("UPDATE site SET url = 'https://pending.example'"))  # чужая правка сессии, еще не зафиксирована
    assert sh.record(db, cid, "speed", s, SPEED, fetched_at=days_ago(2)) is False
    assert url_in_other_session() == "https://example.ru"
    assert sh.record_error(db, cid, "speed", s, "timeout", started_at=days_ago(2)) is False
    assert url_in_other_session() == "https://example.ru"
    db.rollback()
    # записанный результат фиксируется
    assert sh.record(db, cid, "speed", s, SPEED, fetched_at=now()) is True
    with session_factory()() as other:
        assert other.get(SiteMetric, (cid, "speed")).status == "ok"


@pytest.mark.parametrize("kw", [{"fetched_at": date(2026, 12, 1)}, {"attempted_at": date(2026, 12, 1)},
                                {"period_from": date(2026, 11, 1)}, {"period_to": date(2026, 11, 30)},
                                {"fetched_at": "2026-12-01T00:00:00Z"}, {"period_to": 5}])
def test_date_or_text_instead_of_datetime_is_metric_error(db, web, gw, kw):
    sign_in(web)
    make_site(db)
    base = {"period_from": days_ago(31), "period_to": days_ago(1)}
    with pytest.raises(sh.MetricError):
        sh.record(db, client_id(db), "search", subj(db), SEARCH, **{**base, **kw})
    assert db.scalar(select(SiteMetric)) is None


def test_date_instead_of_datetime_in_record_error(db, web, gw):
    sign_in(web)
    make_site(db)
    with pytest.raises(sh.MetricError):
        sh.record_error(db, client_id(db), "speed", subj(db, "speed"), "timeout", started_at=date(2026, 12, 1))


def test_expiring_token_is_not_shown_as_green(web, db, gw):
    sign_in(web)
    make_site(db)
    db.execute(text("UPDATE connection SET checked_at = now(), check_result = 'expiring'"))
    db.commit()
    s = src(get(web), "connection")
    assert (s["status"], s["reason"]) == ("action_required", "token_expiring")
    assert s["observed_at"] is not None and s["items"] == []


def test_webmaster_without_selected_host_says_host_not_selected(web, db, gw):
    sign_in(web)
    make_site(db, webmaster_host_id=None)
    db.execute(text("UPDATE site SET wm_state = 'VERIFIED', wm_checked_at = now()"))  # остаток прежнего выбора
    db.commit()
    s = src(get(web), "webmaster")
    assert (s["status"], s["reason"], s["items"]) == ("no_data", "host_not_selected", [])


def test_webmaster_verified_without_date_is_not_ok(web, db, gw):
    sign_in(web)
    make_site(db)
    db.execute(text("UPDATE site SET wm_state = 'VERIFIED', wm_checked_at = NULL"))
    db.commit()
    s = src(get(web), "webmaster")
    assert (s["status"], s["reason"], s["observed_at"]) == ("no_data", "not_checked_yet", None)
    db.execute(text("UPDATE site SET wm_checked_at = now()"))
    db.commit()
    assert src(get(web), "webmaster")["status"] == "ok"


def test_no_source_is_ok_without_a_date(web, db, gw):
    """Общее правило страницы: статус «данные свежие» не выдается без даты наблюдения."""
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    put_probe(db, checked_at=None)
    for source, data in [("search", SEARCH), ("indexing", INDEXING), ("goals", GOALS), ("speed", SPEED)]:
        rec(db, cid, source, data)
    db.execute(text("UPDATE site SET wm_state = 'VERIFIED', wm_checked_at = now()"))
    db.execute(text("UPDATE connection SET checked_at = now(), check_result = 'ok'"))
    db.commit()
    for s in get(web)["sources"]:
        if s["status"] == "ok":
            assert s["observed_at"], s["key"]


def test_failed_source_is_logged_by_name_and_class_without_values(web, db, gw, monkeypatch, caplog):
    import logging

    sign_in(web)
    make_site(db)

    def boom(*a, **k):
        raise RuntimeError("SECRET-VALUE " + TOKEN)

    monkeypatch.setattr(sh, "_probe_source", boom)
    with caplog.at_level(logging.WARNING, logger="echo_api.site_health"):
        assert web.get("/api/site/health").status_code == 200
    records = [r for r in caplog.records if r.name == "echo_api.site_health"]
    assert len(records) == 1 and records[0].levelno == logging.WARNING
    line = records[0].getMessage()
    assert "probe" in line and "RuntimeError" in line
    assert "SECRET-VALUE" not in caplog.text and TOKEN not in caplog.text
    assert records[0].exc_info is None  # трассировка с значениями в журнал не идет


def test_record_returns_to_clean_session_state_after_validation_error(db, web, gw):
    """Ошибка проверки случается до обращения к базе: сессия остается рабочей, ничего не записано."""
    sign_in(web)
    make_site(db)
    with pytest.raises(sh.MetricError):
        sh.record(db, client_id(db), "search", subj(db), {"impressions": -1}, days_ago(31), days_ago(1))
    assert db.scalar(select(SiteMetric)) is None and db.scalar(select(Site)) is not None


def test_older_failure_does_not_override_newer_failure_after_success(db, web, gw):
    """Дата данных после сбоев остается прежней (t0), поэтому сравнивать надо по времени попытки (t2), не по ней."""
    sign_in(web)
    make_site(db)
    cid, s = client_id(db), subj(db)
    t0, t1, t2 = days_ago(3), days_ago(2), days_ago(1)
    sh.record(db, cid, "search", s, SEARCH, t0 - timedelta(days=30), t0, fetched_at=t0)
    assert sh.record_error(db, cid, "search", s, "quota_exceeded", started_at=t2) is True
    assert sh.record_error(db, cid, "search", s, "timeout", started_at=t1) is False
    db.expire_all()
    row = db.get(SiteMetric, (cid, "search"))
    assert (row.error, row.attempted_at, row.fetched_at) == ("quota_exceeded", t2, t0)


def test_first_failure_stores_its_attempt_time(db, web, gw):
    sign_in(web)
    make_site(db)
    cid, started = client_id(db), days_ago(2)
    sh.record_error(db, cid, "speed", subj(db, "speed"), "timeout", started_at=started)
    assert db.get(SiteMetric, (cid, "speed")).attempted_at == started


# ---- правки после приемок PR 308 -------------------------------------------------------------------------

def test_dropped_write_releases_row_lock(db, web, gw):
    """INSERT ... ON CONFLICT блокирует строку, даже если условие ложно: отброшенная запись обязана снять блокировку."""
    from echo_api.database import session_factory

    sign_in(web)
    make_site(db)
    cid, s = client_id(db), subj(db, "speed")
    sh.record(db, cid, "speed", s, SPEED, fetched_at=now())
    assert sh.record(db, cid, "speed", s, SPEED, fetched_at=days_ago(2)) is False
    with session_factory()() as other:
        other.execute(text("SET LOCAL lock_timeout = '1s'"))
        assert sh.record_error(other, cid, "speed", s, "timeout", started_at=now()) is True  # не ждет блокировки
    assert sh.record_error(db, cid, "speed", s, "timeout", started_at=days_ago(3)) is False
    with session_factory()() as other:
        other.execute(text("SET LOCAL lock_timeout = '1s'"))
        assert sh.record(other, cid, "speed", s, SPEED, fetched_at=now()) is True


def test_dropped_write_keeps_foreign_pending_changes_in_session(db, web, gw):
    """Возврат к точке сохранения не откатывает чужие незавершенные изменения той же сессии и не фиксирует их."""
    sign_in(web)
    make_site(db)
    cid, s = client_id(db), subj(db, "speed")
    sh.record(db, cid, "speed", s, SPEED, fetched_at=now())
    db.execute(text("UPDATE site SET url = 'https://pending.example'"))
    assert sh.record(db, cid, "speed", s, SPEED, fetched_at=days_ago(2)) is False
    assert db.scalar(text("SELECT url FROM site")) == "https://pending.example"  # правка на месте
    db.rollback()
    assert db.scalar(text("SELECT url FROM site")) == "https://example.ru"


def test_time_with_tzinfo_but_no_offset_is_metric_error(db, web, gw):
    from datetime import tzinfo

    class NoOffset(tzinfo):
        def utcoffset(self, dt):
            return None

        def dst(self, dt):
            return None

        def tzname(self, dt):
            return None

    sign_in(web)
    make_site(db)
    bad = datetime(2026, 12, 1, tzinfo=NoOffset())
    base = {"period_from": days_ago(31), "period_to": days_ago(1)}
    for kw in ({"fetched_at": bad}, {"attempted_at": bad}, {"period_from": bad}, {"period_to": bad}):
        with pytest.raises(sh.MetricError):
            sh.record(db, client_id(db), "search", subj(db), SEARCH, **{**base, **kw})
    with pytest.raises(sh.MetricError):
        sh.record_error(db, client_id(db), "speed", subj(db, "speed"), "timeout", started_at=bad)


def test_equal_attempt_time_last_call_wins(db, web, gw):
    """Правило при равном времени попытки: побеждает поздний вызов (и успех, и сбой)."""
    sign_in(web)
    make_site(db)
    cid, s, t = client_id(db), subj(db, "speed"), days_ago(1)
    assert sh.record(db, cid, "speed", s, SPEED, fetched_at=t) is True
    assert sh.record_error(db, cid, "speed", s, "timeout", started_at=t) is True
    assert db.get(SiteMetric, (cid, "speed")).status == "error"
    assert sh.record(db, cid, "speed", s, SPEED, fetched_at=t) is True
    db.expire_all()
    assert db.get(SiteMetric, (cid, "speed")).status == "ok"
    assert sh.record_error(db, cid, "speed", s, "timeout", started_at=t - timedelta(microseconds=1)) is False


def test_period_end_boundary_at_write_and_read(db, web, gw):
    sign_in(web)
    make_site(db)
    cid, s = client_id(db), subj(db)
    got = days_ago(5)
    one = timedelta(days=1)
    sh.record(db, cid, "search", s, SEARCH, got - timedelta(days=30), got + one, fetched_at=got)  # ровно сутки: можно
    with pytest.raises(sh.MetricError, match="period_after_fetch"):
        sh.record(db, cid, "search", s, SEARCH, got - timedelta(days=30), got + one + timedelta(microseconds=1),
                  fetched_at=got)
    assert src(get(web), "search")["status"] in ("ok", "stale")  # граница при чтении та же: строка читается
    db.execute(text("UPDATE site_metric SET period_to = fetched_at + interval '1 day 1 second'"))
    db.commit()
    assert (src(get(web), "search")["status"], src(get(web), "search")["reason"]) == ("error", "data_unreadable")


def test_reading_period_from_missing_or_inverted_and_future_fetch(db, web, gw):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    got = days_ago(1)
    base = {"client_id": cid, "source": "search", "subject": subj(db), "status": "ok", "data": SEARCH,
            "fetched_at": got, "attempted_at": got}
    for bad in ({"period_from": None, "period_to": got},
                {"period_from": got, "period_to": got - timedelta(days=5)},
                {"period_from": got - timedelta(days=30), "period_to": got, "fetched_at": now() + timedelta(days=30)}):
        db.execute(text("DELETE FROM site_metric"))
        db.add(SiteMetric(**{**base, **bad}))
        db.commit()
        s = src(get(web), "search")
        assert (s["status"], s["reason"], s["items"]) == ("error", "data_unreadable", []), bad
    # снимок без периода (indexing, speed): перевернутого периода нет, но дата из будущего тоже не принимается
    db.execute(text("DELETE FROM site_metric"))
    db.add(SiteMetric(client_id=cid, source="speed", subject=subj(db, "speed"), status="ok", data=SPEED,
                      fetched_at=now() + timedelta(days=30), attempted_at=got))
    db.commit()
    assert src(get(web), "speed")["reason"] == "data_unreadable"


def test_refresh_lost_connection_is_not_green(web, db, gw):
    sign_in(web)
    make_site(db)
    db.execute(text("UPDATE connection SET checked_at = now(), check_result = 'refresh_lost'"))
    db.commit()
    s = src(get(web), "connection")
    assert (s["status"], s["reason"]) == ("action_required", "token_expiring")


def test_old_code_update_does_not_let_older_run_override_newer_success(db, web, gw):
    """Окно отката релиза: прежний код обновляет строку, не трогая attempted_at; новый код это учитывает."""
    sign_in(web)
    make_site(db)
    cid, s = client_id(db), subj(db, "speed")
    t2, t25, t3 = days_ago(3), days_ago(2) - timedelta(hours=12), days_ago(2)
    assert sh.record_error(db, cid, "speed", s, "timeout", started_at=t2) is True
    db.execute(text("UPDATE site_metric SET status = 'ok', error = NULL, data = CAST(:d AS jsonb), fetched_at = :f"),
               {"d": json.dumps(SPEED), "f": t3})  # как писал прежний код: attempted_at остался t2
    db.commit()
    assert sh.record_error(db, cid, "speed", s, "timeout", started_at=t25) is False
    db.expire_all()
    assert db.get(SiteMetric, (cid, "speed")).status == "ok"
