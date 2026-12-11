"""Здоровье сайта (Issue #114): GET /api/site/health. Яндекс и сайты не вызываются, числа записывает сборщик
(site_health.record) с синтетическими значениями."""
import json
from datetime import UTC, datetime, timedelta

import pytest
from helpers import ORIGIN, TOKEN, sign_in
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
GOALS = {"visits": 480, "goal_reaches": 9}
SPEED = {"perf_mobile": 71, "perf_desktop": 93, "lcp_ms": 2400, "cls": 0.04}


# ---- доступ -----------------------------------------------------------------------------------------------

def test_requires_login(web):
    assert web.get("/api/site/health").status_code == 401


def test_without_site_every_source_says_no_data_not_zero(web, db, gw):
    sign_in(web)
    body = get(web)
    assert body["site"] is None
    keys = [s["key"] for s in body["sources"]]
    assert keys == ["probe", "connection", "webmaster", "indexing", "search", "goals", "speed"]
    for s in body["sources"]:
        if s["key"] == "connection":
            assert s["status"] == "pending"  # подключен, ежедневная проверка еще не шла
            continue
        assert s["status"] == "no_data" and s["reason"] == "site_missing" and s["items"] == [], s


def test_client_sees_only_own_numbers(web, db, gw):
    sign_in(web)
    make_site(db)
    sh.record(db, client_id(db), "search", SEARCH)
    gw.info = y.YandexUser("2002", "petr", "Петр")
    from fastapi.testclient import TestClient

    from echo_api.main import app
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    body = other.get("/api/site/health").json()
    assert body["site"] is None
    assert all(not s["items"] for s in body["sources"] if s["key"] != "connection")
    assert "1200" not in json.dumps(body)


# ---- числа и свежесть --------------------------------------------------------------------------------------

def test_stored_numbers_with_source_date_and_status(web, db, gw):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    start, end = days_ago(31), days_ago(3)
    sh.record(db, cid, "search", SEARCH, start, end)
    sh.record(db, cid, "indexing", INDEXING)
    sh.record(db, cid, "goals", GOALS, start, end)
    sh.record(db, cid, "speed", SPEED)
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
    sh.record(db, client_id(db), "search", {"impressions": 0, "clicks": None})
    items = {i["key"]: i["value"] for i in src(get(web), "search")["items"]}
    assert items == {"impressions": 0, "clicks": None, "avg_position": None}  # 0 показов это измеренный ноль


def test_stale_by_source_schedule(web, db, gw):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    sh.record(db, cid, "search", SEARCH, fetched_at=days_ago(4))  # раз в сутки: 4 дня это уже старое
    sh.record(db, cid, "speed", SPEED, fetched_at=days_ago(10))  # раз в неделю: 10 дней еще свежее
    sh.record(db, cid, "goals", GOALS, fetched_at=days_ago(20))
    body = get(web)
    assert src(body, "search")["status"] == "stale"
    assert src(body, "speed")["status"] == "ok"
    assert src(body, "goals")["status"] == "stale"


def test_one_failing_source_does_not_hide_the_others(web, db, gw):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    sh.record(db, cid, "search", SEARCH)
    sh.record(db, cid, "goals", GOALS)
    sh.record_error(db, cid, "goals", "yandex_unavailable")
    body = get(web)
    goals = src(body, "goals")
    assert goals["status"] == "error" and goals["reason"] == "yandex_unavailable"
    assert {i["key"]: i["value"] for i in goals["items"]} == {"visits": 480, "goal_reaches": 9}  # прежние числа с датой
    assert src(body, "search")["status"] == "ok"


def test_error_without_earlier_numbers_has_no_items_and_no_date(web, db, gw):
    sign_in(web)
    make_site(db)
    sh.record_error(db, client_id(db), "speed", "psi_quota")
    s = src(get(web), "speed")
    assert s["status"] == "error" and s["reason"] == "psi_quota" and s["items"] == [] and s["observed_at"] is None


def test_internal_failure_of_one_source_is_isolated(web, db, gw, monkeypatch):
    sign_in(web)
    make_site(db)
    sh.record(db, client_id(db), "search", SEARCH)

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
    sh.record(db, client_id(db), "search", SEARCH)
    db.execute(text("UPDATE site_metric SET data = '{\"impressions\": \"много\", \"clicks\": -5, \"x\": 1}'"))
    db.commit()
    s = src(get(web), "search")
    assert [i["value"] for i in s["items"]] == [None, None, None]


# ---- подключение и выбор сайта ----------------------------------------------------------------------------

def test_not_connected_hides_yandex_numbers(web, db, gw):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    sh.record(db, cid, "search", SEARCH)
    sh.record(db, cid, "speed", SPEED)
    db.execute(text("UPDATE connection SET status = 'revoked', revoked_at = now()"))
    db.commit()
    body = get(web)
    for key in ("connection", "webmaster", "indexing", "search", "goals"):
        assert src(body, key)["status"] == "not_connected" and src(body, key)["items"] == [], key
    assert src(body, "speed")["status"] == "ok"  # скорость не зависит от Яндекса


def test_needs_action_connection_marks_yandex_sources(web, db, gw):
    sign_in(web)
    make_site(db)
    sh.record(db, client_id(db), "search", SEARCH)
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


def test_probe_other_counter_and_other_site_and_failure(web, db, gw):
    sign_in(web)
    make_site(db)
    put_probe(db, counters={"status": "found", "ids": ["11111111"]})
    s = src(get(web), "probe")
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
        sh.record(db, client_id(db), source, data)
    assert db.scalar(select(SiteMetric)) is None


def test_record_replaces_and_error_keeps_numbers(db, web, gw):
    sign_in(web)
    cid = client_id(db)
    sh.record(db, cid, "search", SEARCH)
    sh.record(db, cid, "search", {"impressions": 5})
    row = db.get(SiteMetric, (cid, "search"))
    assert row.data == {"impressions": 5} and row.status == "ok"
    sh.record_error(db, cid, "search", "bad code!!")
    db.expire_all()
    row = db.get(SiteMetric, (cid, "search"))
    assert row.status == "error" and row.error == "badcode" and row.data == {"impressions": 5}


def test_metrics_deleted_with_client(db, web, gw):
    sign_in(web)
    cid = client_id(db)
    sh.record(db, cid, "speed", SPEED)
    db.execute(text("DELETE FROM client WHERE id = :c"), {"c": cid})
    db.commit()
    assert db.scalar(select(SiteMetric)) is None


# ---- без секретов и обещаний -------------------------------------------------------------------------------

def test_response_has_no_tokens_and_no_promises(web, db, gw):
    sign_in(web)
    make_site(db)
    cid = client_id(db)
    for source, data in [("search", SEARCH), ("indexing", INDEXING), ("goals", GOALS), ("speed", SPEED)]:
        sh.record(db, cid, source, data)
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
    sh.record(db, client_id(db), "speed", SPEED)
    stamp = src(get(web), "speed")["observed_at"]
    assert datetime.fromisoformat(stamp).tzinfo is not None and datetime.fromisoformat(stamp).astimezone(UTC)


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
    sh.record(db, pid, "search", SEARCH)
    assert web.get("/api/site/health").json()["site"] != "https://petr.example"  # до режима видит свой кабинет
    r = web.post("/api/support/start", json={"client_id": pid, "reason": "проверка здоровья сайта"}, headers=H)
    assert r.status_code == 200, r.text
    body = web.get("/api/site/health").json()
    assert body["site"] == "https://petr.example"
    assert {i["key"]: i["value"] for i in src(body, "search")["items"]} == SEARCH
    assert web.post("/api/site/health", json={}, headers=H).status_code in (403, 405)  # записи нет
