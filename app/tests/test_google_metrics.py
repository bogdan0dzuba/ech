"""Числа Google в «Здоровье сайта» (Issue #335, решение 110): сборщик google_metrics и ответ GET /api/site/health.
Google не вызывается: gateway и API подменены. Яндекс-источники записываются синтетическими числами."""
import logging
from datetime import timedelta

import pytest
from helpers import ORIGIN, TOKEN, sign_in, stable_text, state_of
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import IntegrityError

from echo_api import connections as conns
from echo_api import crypto, google_metrics, token_health
from echo_api import google_oauth as g
from echo_api import site_health as sh
from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.google_api import ApiError
from echo_api.google_oauth import get_google_gateway
from echo_api.main import app
from echo_api.models import Connection, Site, SiteMetric, now

H = {"Origin": ORIGIN}
G_ACCESS, G_REFRESH = "ya29.G-ACCESS-SECRET", "1//G-REFRESH-SECRET"
BOTH = g.GSC_SCOPE + " " + g.GA4_SCOPE
GSC = {"impressions": 1200, "clicks": 60, "ctr": 0.05, "avg_position": 8.437}
GA4 = {"sessions": 300, "users": 250}
GEN = {"impressions": 90, "clicks": 4, "ctr": 0.0444}  # генеративный поиск: доля, позиции нет

@pytest.fixture(autouse=True)
def _index_gate_stub(monkeypatch):
    """Калитка индексации (Issue #609) идет в token_health после сборщиков и читает базу; здесь фабрика сессий
    подменена, поэтому шаг калитки подменен пустым итогом (его проверяет tests/test_index_gate.py)."""
    from collections import Counter as _Counter
    monkeypatch.setattr("echo_api.index_gate.run", lambda *a, **k: _Counter())
    monkeypatch.setattr("echo_api.repo_health.run", lambda *a, **k: _Counter())  # доступы к репозиторию (#824)



class FakeGoogle:
    def __init__(self):
        self.scope = BOTH
        self.refreshed = 0
        self.refresh_error = None

    def exchange_code(self, code, revoke_missing=True):
        return y.Tokens(G_ACCESS, G_REFRESH, 9999999999, self.scope)

    def refresh(self, refresh_token):
        assert refresh_token == G_REFRESH
        self.refreshed += 1
        if self.refresh_error:
            raise self.refresh_error
        return y.Tokens("ya29.NEW", None, 9999999999, self.scope)

    def revoke(self, token):
        return True


class FakeApi:
    """gsc_totals, gsc_generative_totals и ga4_totals: ответ или ошибка из очереди (по одному на вызов), иначе числа по
    умолчанию."""

    def __init__(self):
        self.calls = []
        self.gsc, self.ga4, self.gen = dict(GSC), dict(GA4), dict(GEN)
        self.gsc_errors, self.ga4_errors, self.gen_errors = [], [], []
        self.split, self.split_errors = None, []  # деление по названию компании (#2055): Google его не дал

    def gsc_brand_split(self, token, site_url, start, end):
        self.calls.append(("split", token, site_url, start, end))
        if self.split_errors:
            raise self.split_errors.pop(0)
        return self.split

    def gsc_generative_totals(self, token, site_url, start, end):
        self.calls.append(("gen", token, site_url, start, end))
        if self.gen_errors:
            raise self.gen_errors.pop(0)
        return self.gen

    def gsc_totals(self, token, site_url, start, end):
        self.calls.append(("gsc", token, site_url, start, end))
        if self.gsc_errors:
            raise self.gsc_errors.pop(0)
        return self.gsc

    def ga4_totals(self, token, property_id, start, end):
        self.calls.append(("ga4", token, property_id, start, end))
        if self.ga4_errors:
            raise self.ga4_errors.pop(0)
        return self.ga4

    def seen(self, kind):
        return [c for c in self.calls if c[0] == kind]


@pytest.fixture
def genv(env, monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "g-client.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "g-secret-value")


@pytest.fixture
def ggw(web):
    fake = FakeGoogle()
    app.dependency_overrides[get_google_gateway] = lambda: fake
    return fake


@pytest.fixture
def api():
    return FakeApi()


def client_id(db):
    return db.scalar(select(Connection.client_id).where(Connection.provider == "yandex"))


def connect(web, scope=None, ggw=None):
    if ggw is not None and scope is not None:
        ggw.scope = scope
    url = web.post("/api/connections/google/start", headers=H).json()["url"]
    r = web.get("/auth/google/callback", params={"code": "g-code", "state": state_of(url)})
    assert r.status_code in (302, 303, 307), r.text


def world(web, db, ggw, scope=None, gsc="sc-domain:example.ru", ga4="111", google=True):
    """Клиент с сайтом, выбранными ресурсами Google и (по умолчанию) подключением Google."""
    sign_in(web)
    if google:
        connect(web, scope, ggw)
    cid = client_id(db)
    db.add(Site(client_id=cid, url="https://example.ru", engine="wordpress", metrika_counter_id=114964106,
                webmaster_host_id="https:example.ru:443", gsc_site_url=gsc, ga4_property_id=ga4))
    db.commit()
    return cid


def collect(cid, ggw, api, today=None):
    return google_metrics.collect_one(session_factory(), cid, ggw, api, today)


def health(web):
    r = web.get("/api/site/health")
    assert r.status_code == 200, r.text
    return {s["key"]: s for s in r.json()["sources"]}


def row(db, cid, key):
    return db.scalar(select(SiteMetric).where(SiteMetric.client_id == cid, SiteMetric.source == key)
                     .execution_options(populate_existing=True))


def values(src):
    return {i["key"]: i["value"] for i in src["items"]}


def conn(db):
    query = select(Connection).where(Connection.provider == "google")
    return db.scalar(query.execution_options(populate_existing=True))


# ---- сборщик: успех и нет данных ---------------------------------------------------------------------------

def test_success_records_both_sources_with_date_period_and_origin(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    counts = collect(cid, ggw, api)
    assert counts["ok"] == 3 and counts["error"] == 0
    h = health(web)
    gs, gt = h["google_search"], h["google_traffic"]
    assert (gs["status"], gs["origin"]) == ("ok", "Google Search Console")
    assert (gt["status"], gt["origin"]) == ("ok", "Google Analytics 4")
    assert values(gs) == {"impressions": 1200, "clicks": 60, "ctr": 5.0, "avg_position": 8.44}
    assert values(gt) == {"sessions": 300, "users": 250}
    for s in (gs, gt):
        assert s["observed_at"] and s["period"]["from"] and s["period"]["to"] and s["reason"] is None
    today = now().date()
    assert api.seen("gsc")[0][2:] == ("sc-domain:example.ru", (today - timedelta(days=30)).isoformat(),
                                      (today - timedelta(days=3)).isoformat())
    assert api.seen("ga4")[0][2:] == ("111", (today - timedelta(days=28)).isoformat(),
                                      (today - timedelta(days=1)).isoformat())
    assert api.seen("gsc")[0][1] == G_ACCESS  # токен расшифрован из connection тем же путем, что у проверки живости


def test_no_rows_is_no_data_not_zero_with_check_date_and_own_reason(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    api.gsc = None  # Search Console: в ответе нет строк (новый сайт)
    counts = collect(cid, ggw, api)
    assert counts["no_rows"] == 1 and counts["ok"] == 2 and counts["error"] == 0
    r = row(db, cid, "google_search")
    assert (r.status, r.error, r.data) == ("error", "no_rows", None)  # отметка проверки, не числа
    h = health(web)
    gs = h["google_search"]
    assert (gs["status"], gs["reason"]) == ("no_data", "google_no_rows")  # не «сбор не подключен» и не сбой
    assert gs["items"] == [] and gs["observed_at"] is None
    assert gs["note"] == "Проверено: " + now().strftime("%d.%m.%Y")
    assert h["google_traffic"]["status"] == "ok"


def test_ga4_without_sessions_is_the_same_honest_no_data(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    api.ga4 = None
    collect(cid, ggw, api)
    t = health(web)["google_traffic"]
    assert (t["status"], t["reason"], t["items"]) == ("no_data", "google_no_rows", [])


def test_no_rows_after_numbers_keeps_old_numbers_with_their_date(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    collect(cid, ggw, api)
    first = row(db, cid, "google_search").fetched_at
    api.gsc = None
    collect(cid, ggw, api)
    after = row(db, cid, "google_search")
    assert after.fetched_at == first and after.data["clicks"] == 60 and after.error == "no_rows"
    gs = health(web)["google_search"]
    assert gs["status"] == "ok" and values(gs)["clicks"] == 60 and "строк не вернула" in gs["note"]
    api.gsc = dict(GSC)
    collect(cid, ggw, api)  # числа вернулись: отметка снята, примечания нет
    gs = health(web)["google_search"]
    assert gs["status"] == "ok" and gs["note"] is None and row(db, cid, "google_search").error is None


def test_clients_are_collected_in_order_of_last_google_attempt(genv, web, db, gw, ggw, api, monkeypatch):
    first = world(web, db, ggw)
    collect(first, ggw, api)  # у первого клиента уже есть попытка
    cid2 = db.scalar(text("INSERT INTO client (id, name, slug, created_at) VALUES (gen_random_uuid(), 'x', 'c-two', "
                          "now()) RETURNING id"))
    db.execute(text("INSERT INTO connection (id, client_id, provider, provider_uid, scopes, status, check_failures, "
                    "access_token_enc, refresh_token_enc, expires_at, refreshed_at, created_at, updated_at, "
                    "checked_at) VALUES (gen_random_uuid(), :c, 'google', '', :sc, 'active', 0, :a, :r, "
                    "now() + interval '30 minutes', now(), now() - interval '1 day', now(), now())"),
               {"c": cid2, "sc": BOTH, "a": crypto.encrypt("T2", cid2, "google", "access"),
                "r": crypto.encrypt("R2", cid2, "google", "refresh")})
    db.commit()
    order = []
    monkeypatch.setattr(google_metrics, "collect_one",
                        lambda f, c, g_, a, today=None, budget=None: order.append(c) or google_metrics.Counter())
    google_metrics.run(session_factory(), ggw, api)
    assert order == [cid2, first]  # без записей Google первым, потом самый давний сбор


def test_source_removed_long_ago_does_not_keep_the_client_first(genv, web, db, gw, ggw, api, monkeypatch):
    """Строка источника, который клиент убрал, не обновляется: очередь считает самую позднюю попытку клиента."""
    first = world(web, db, ggw)
    collect(first, ggw, api)
    cid2 = db.scalar(text("INSERT INTO client (id, name, slug, created_at) VALUES (gen_random_uuid(), 'x', 'c-two', "
                          "now()) RETURNING id"))
    db.execute(text("INSERT INTO connection (id, client_id, provider, provider_uid, scopes, status, check_failures, "
                    "created_at, updated_at, access_token_enc) VALUES (gen_random_uuid(), :c, 'google', '', :sc, "
                    "'active', 0, now(), now(), :a)"),
               {"c": cid2, "sc": BOTH, "a": crypto.encrypt("T2", cid2, "google", "access")})
    db.execute(text("INSERT INTO site_metric (client_id, source, subject, status, error, fetched_at, attempted_at) "
                    "SELECT :c, 'google_search', 'sc-domain:x.ru', 'error', 'no_rows', now(), "
                    "min(attempted_at) - interval '1 hour' FROM site_metric"), {"c": cid2})
    db.execute(text("UPDATE site_metric SET attempted_at = now() - interval '90 days', "
                    "fetched_at = now() - interval '90 days' "
                    "WHERE client_id = :c AND source = 'google_traffic'"), {"c": first})
    db.commit()
    order = []
    monkeypatch.setattr(google_metrics, "collect_one",
                        lambda f, c, g_, a, today=None, budget=None: order.append(c) or google_metrics.Counter())
    google_metrics.run(session_factory(), ggw, api)
    assert order == [cid2, first]


def test_zero_numbers_from_google_are_zero_not_missing(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    api.ga4 = {"sessions": 0, "users": 0}  # строка есть, значения нулевые: это данные
    collect(cid, ggw, api)
    assert values(health(web)["google_traffic"]) == {"sessions": 0, "users": 0}


# ---- сбои API --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("code", ["forbidden", "scope_missing", "app_unavailable", "unavailable", "rate_limited"])
def test_api_failure_is_error_with_code_and_keeps_previous_numbers(code, genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    collect(cid, ggw, api)
    before = row(db, cid, "google_search")
    got = before.fetched_at
    api.gsc_errors = [ApiError(code)]
    counts = collect(cid, ggw, api)
    assert counts["error"] == 1 and counts["ok"] == 2
    h = health(web)
    assert (h["google_search"]["status"], h["google_search"]["reason"]) == ("error", code)
    assert values(h["google_search"])["clicks"] == 60  # прежние числа остаются
    assert row(db, cid, "google_search").fetched_at == got  # с датой данных, не попытки
    assert h["google_traffic"]["status"] == "ok"  # сбой одного источника не прячет другой
    assert conn(db).status == "active"  # статус подключения решает проверка живости, не сборщик


def test_error_without_previous_numbers_shows_no_items_and_no_date(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    api.ga4_errors = [ApiError("unavailable")]
    collect(cid, ggw, api)
    t = health(web)["google_traffic"]
    assert (t["status"], t["reason"], t["items"], t["observed_at"]) == ("error", "unavailable", [], None)


def test_401_refreshes_token_once_and_retries(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    api.gsc_errors = [ApiError("token_rejected")]
    counts = collect(cid, ggw, api)
    assert counts["ok"] == 3 and ggw.refreshed == 1
    assert [c[1] for c in api.seen("gsc")] == [G_ACCESS, "ya29.NEW"]
    assert api.seen("ga4")[0][1] == "ya29.NEW"  # обновленный токен берет и второй источник
    assert crypto.decrypt(conn(db).access_token_enc, cid, "google", "access") == "ya29.NEW"


def test_401_twice_is_error_token_rejected_and_status_stays(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    api.gsc_errors = [ApiError("token_rejected"), ApiError("token_rejected")]
    counts = collect(cid, ggw, api)
    assert counts["error"] == 1 and ggw.refreshed == 1 and len(api.seen("gsc")) == 2
    assert health(web)["google_search"]["reason"] == "token_rejected"
    assert conn(db).status == "active"


def test_refresh_rejected_marks_through_existing_path_and_writes_nothing(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    db.execute(text("UPDATE connection SET expires_at = now() - interval '5 minutes' WHERE provider = 'google'"))
    db.commit()
    ggw.refresh_error = y.OAuthRejected("отозван")
    counts = collect(cid, ggw, api)
    assert counts["skipped"] == 1 and api.calls == []
    c = conn(db)
    assert (c.status, c.reason) == ("needs_action", "refresh_rejected")
    assert db.scalar(select(SiteMetric)) is None
    gs = health(web)["google_search"]
    assert (gs["status"], gs["reason"]) == ("action_required", "google_refresh_rejected")


def test_temporary_refresh_failure_is_error_not_status_change(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    db.execute(text("UPDATE connection SET expires_at = now() - interval '5 minutes' WHERE provider = 'google'"))
    db.commit()
    ggw.refresh_error = y.OAuthError("сеть")
    counts = collect(cid, ggw, api)
    assert counts["error"] == 3 and api.calls == []
    assert conn(db).status == "active"
    assert health(web)["google_search"]["reason"] == "unavailable"


def test_inconsistent_numbers_become_bad_response_not_stored(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    api.gsc = {"impressions": 10, "clicks": 20, "ctr": 0.05, "avg_position": 3.0}  # кликов больше показов
    counts = collect(cid, ggw, api)
    assert counts["error"] == 1
    r = row(db, cid, "google_search")
    assert (r.status, r.error, r.data) == ("error", "bad_response", None)


def test_unexpected_exception_in_one_source_does_not_stop_the_other(genv, web, db, gw, ggw, api, caplog):
    cid = world(web, db, ggw)
    api.gsc_errors = [RuntimeError("секрет ya29.LEAK")]
    with caplog.at_level(logging.INFO):
        counts = collect(cid, ggw, api)
    assert counts["error"] == 1 and counts["ok"] == 2
    assert health(web)["google_traffic"]["status"] == "ok"
    assert "ya29" not in caplog.text and "LEAK" not in caplog.text and G_ACCESS not in caplog.text


def test_key_unavailable_stops_without_writing(genv, web, db, gw, ggw, api, monkeypatch):
    cid = world(web, db, ggw)

    def boom(*a, **k):
        raise crypto.KeyUnavailable("нет ключа")

    monkeypatch.setattr(conns, "access", boom)
    counts = google_metrics.run(session_factory(), ggw, api)
    assert counts["key_unavailable"] == 1 and api.calls == [] and db.scalar(select(SiteMetric)) is None
    assert cid


# ---- права, выбор, подключение ------------------------------------------------------------------------------

def test_ga4_only_grant_collects_ga4_and_gsc_is_no_data_not_error(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw, scope=g.GA4_SCOPE)
    counts = collect(cid, ggw, api)
    assert counts["ok"] == 1 and counts["error"] == 0 and api.seen("gsc") == []
    h = health(web)
    assert (h["google_search"]["status"], h["google_search"]["reason"]) == ("no_data", "google_scope_not_granted")
    assert h["google_traffic"]["status"] == "ok"
    assert row(db, cid, "google_search") is None


def test_gsc_only_grant_collects_gsc_only(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw, scope=g.GSC_SCOPE)
    collect(cid, ggw, api)
    assert api.seen("ga4") == [] and len(api.seen("gsc")) == 1 and len(api.seen("gen")) == 1  # оба замера SC
    t = health(web)["google_traffic"]
    assert (t["status"], t["reason"]) == ("no_data", "google_scope_not_granted")


def test_old_numbers_are_hidden_after_the_right_is_gone(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    collect(cid, ggw, api)
    db.execute(text("UPDATE connection SET scopes = :s WHERE provider = 'google'"), {"s": g.GA4_SCOPE})
    db.commit()
    gs = health(web)["google_search"]
    assert (gs["status"], gs["reason"], gs["items"]) == ("no_data", "google_scope_not_granted", [])


def test_not_selected_resources_are_no_data_and_not_requested(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw, gsc=None, ga4=None)
    counts = collect(cid, ggw, api)
    assert counts["skipped"] == 1 and api.calls == []
    h = health(web)
    assert (h["google_search"]["status"], h["google_search"]["reason"]) == ("no_data", "gsc_not_selected")
    assert (h["google_traffic"]["status"], h["google_traffic"]["reason"]) == ("no_data", "ga4_not_selected")


def test_only_selected_service_is_requested(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw, ga4=None)
    collect(cid, ggw, api)
    assert api.seen("ga4") == [] and len(api.seen("gsc")) == 1
    assert health(web)["google_traffic"]["reason"] == "ga4_not_selected"


def test_without_google_connection_nothing_is_collected(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw, google=False)
    assert collect(cid, ggw, api)["skipped"] == 1 and api.calls == []
    h = health(web)
    assert (h["google_search"]["status"], h["google_search"]["reason"]) == ("no_data", "google_not_connected")
    assert h["google_traffic"]["reason"] == "google_not_connected"


def test_needs_action_connection_is_not_collected_and_shows_action(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    db.execute(text("UPDATE connection SET status = 'needs_action', reason = 'api_rejected' "
                    "WHERE provider = 'google'"))
    db.commit()
    assert collect(cid, ggw, api)["skipped"] == 1 and api.calls == []
    gs = health(web)["google_traffic"]
    assert (gs["status"], gs["reason"]) == ("action_required", "google_api_rejected")


def test_revoked_connection_is_not_collected(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    db.execute(text("UPDATE connection SET status = 'revoked' WHERE provider = 'google'"))
    db.commit()
    assert collect(cid, ggw, api)["skipped"] == 1 and api.calls == []
    assert health(web)["google_search"]["reason"] == "google_not_connected"


def test_changed_resource_hides_numbers_of_the_previous_one(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    collect(cid, ggw, api)
    db.execute(text("UPDATE site SET gsc_site_url = 'sc-domain:other.ru', ga4_property_id = '222'"))
    db.commit()
    h = health(web)
    for key in ("google_search", "google_traffic"):
        assert (h[key]["status"], h[key]["reason"], h[key]["items"]) == ("no_data", "subject_changed", [])


def test_old_collection_is_stale(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    collect(cid, ggw, api)
    old = now() - timedelta(days=10)
    db.execute(text("UPDATE site_metric SET fetched_at = :t, attempted_at = :t, period_to = :p"),
               {"t": old, "p": old - timedelta(days=1)})
    db.commit()
    assert health(web)["google_search"]["status"] == "stale"


# ---- изоляция от Яндекса, слои раздельно ------------------------------------------------------------------

def yandex_numbers(db, cid):
    site = db.scalar(select(Site).where(Site.client_id == cid))
    got = now()
    sh.record(db, cid, "search", sh.subject_of("search", site),
              {"impressions": 5000, "clicks": 90, "avg_position": 11.5},
              period_from=got - timedelta(days=31), period_to=got - timedelta(days=1))
    sh.record(db, cid, "goals", sh.subject_of("goals", site), {"visits": 700, "visits_no_robots": 690},
              period_from=got - timedelta(days=31), period_to=got - timedelta(days=1))


def test_google_failure_does_not_touch_yandex_sources(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    db.execute(text("UPDATE connection SET checked_at = now(), check_result = 'ok'"))
    yandex_numbers(db, cid)
    before = health(web)
    api.gsc_errors = [ApiError("unavailable")]
    api.ga4_errors = [ApiError("forbidden")]
    collect(cid, ggw, api)
    after = health(web)
    for key in ("search", "goals", "connection", "webmaster", "indexing", "speed", "probe"):
        assert after[key] == before[key], key
    assert after["google_search"]["status"] == after["google_traffic"]["status"] == "error"


def test_yandex_error_does_not_hide_google_numbers(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    collect(cid, ggw, api)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    sh.record_error(db, cid, "search", sh.subject_of("search", site), "yandex_unavailable")
    db.execute(text("UPDATE connection SET status = 'needs_action', reason = 'refresh_rejected' "
                    "WHERE provider = 'yandex'"))
    db.commit()
    h = health(web)
    assert h["search"]["status"] != "ok"
    assert h["google_search"]["status"] == "ok" and values(h["google_search"])["clicks"] == 60


def test_yandex_and_google_are_separate_sources_never_summed(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    yandex_numbers(db, cid)
    collect(cid, ggw, api)
    h = health(web)
    assert values(h["search"])["impressions"] == 5000 and values(h["google_search"])["impressions"] == 1200
    assert values(h["goals"])["visits"] == 700 and values(h["google_traffic"])["sessions"] == 300
    assert h["search"]["origin"] == "Яндекс Вебмастер" and h["google_search"]["origin"] == "Google Search Console"
    rows = {r.source: r.data for r in db.scalars(select(SiteMetric))}
    assert set(rows) == {"search", "goals", "google_search", "google_genai", "google_traffic"}  # строка на источник
    assert rows["search"]["impressions"] == 5000 and rows["google_search"]["impressions"] == 1200


def test_google_numbers_visible_without_yandex_connection_only_google_missing_is_not_yandex_status(
        genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    collect(cid, ggw, api)
    db.execute(text("UPDATE connection SET status = 'revoked' WHERE provider = 'yandex'"))
    db.commit()
    h = health(web)
    assert h["search"]["status"] == "not_connected" and h["google_search"]["status"] == "ok"


def test_one_failing_client_does_not_stop_the_others(genv, web, db, gw, ggw, api, monkeypatch):
    first = world(web, db, ggw)
    calls = []
    real = google_metrics.collect_one

    def flaky(factory, client_id, gateway, a, today=None, budget=None):
        calls.append(client_id)
        if len(calls) == 1:
            raise RuntimeError("сбой")
        return real(factory, client_id, gateway, a, today, budget)

    # второй клиент с готовым подключением Google
    cid2 = db.scalar(text("INSERT INTO client (id, name, slug, created_at) VALUES (gen_random_uuid(), 'x', 'c-two', "
                          "now()) RETURNING id"))
    db.execute(text("INSERT INTO connection (id, client_id, provider, provider_uid, scopes, status, check_failures, "
                    "access_token_enc, refresh_token_enc, expires_at, refreshed_at, created_at, updated_at) VALUES "
                    "(gen_random_uuid(), :c, 'google', '', :sc, 'active', 0, :a, :r, now() + interval '30 minutes', "
                    "now(), now(), now())"),
               {"c": cid2, "sc": BOTH, "a": crypto.encrypt("T2", cid2, "google", "access"),
                "r": crypto.encrypt("R2", cid2, "google", "refresh")})
    db.add(Site(client_id=cid2, url="https://two.ru", engine="wordpress", gsc_site_url="sc-domain:two.ru"))
    db.commit()
    monkeypatch.setattr(google_metrics, "collect_one", flaky)
    counts = google_metrics.run(session_factory(), ggw, api)
    assert counts["client_failed"] == 1 and len(calls) == 2
    assert calls[0] == first  # первым шел сбойный клиент (оба без записей, по времени подключения), второй собран
    assert set(db.scalars(select(SiteMetric.source).where(SiteMetric.client_id == cid2))) == {"google_search",
                                                                                              "google_genai"}
    assert db.scalar(select(SiteMetric.source).where(SiteMetric.client_id == first)) is None


# ---- запуск ----------------------------------------------------------------------------------------------

def test_without_app_keys_collector_is_off_without_errors(env, web, db, gw, ggw, api, monkeypatch):
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    cid = world(web, db, ggw, google=False)
    assert cid
    counts = google_metrics.run(session_factory(), ggw, api)
    assert counts["not_configured"] == 1 and api.calls == []


def test_deadline_leaves_clients_for_the_next_run(genv, web, db, gw, ggw, api):
    world(web, db, ggw)
    counts = google_metrics.run(session_factory(), ggw, api, deadline=0.0)
    assert counts["not_collected"] == 1 and api.calls == []


def test_two_runs_do_not_overlap(genv, web, db, gw, ggw, api):
    world(web, db, ggw)
    factory = session_factory()
    with factory.kw["bind"].connect() as lock:
        assert lock.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": google_metrics.LOCK_KEY})
        lock.commit()
        try:
            assert google_metrics.run(factory, ggw, api)["busy"] == 1 and api.calls == []
        finally:
            lock.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": google_metrics.LOCK_KEY})
            lock.commit()


def test_token_health_entry_collects_google_numbers_in_its_own_try(genv, web, db, gw, ggw, api, monkeypatch):
    world(web, db, ggw)
    seen = {}

    def fake_run(factory, gateway, a, deadline=None, hard_stop=None):
        seen["deadline"] = deadline
        raise RuntimeError("упал сбор")

    sent = []
    monkeypatch.setattr(google_metrics, "run", fake_run)
    monkeypatch.setattr(token_health.alerts, "send", lambda m: sent.append(m) or True)
    assert token_health._collect_google_site_numbers(session_factory, 0.0) is True
    assert seen["deadline"] == token_health.METRICS_DEADLINE and len(sent) == 1
    assert "RuntimeError" in sent[0] and G_ACCESS not in sent[0]

    monkeypatch.setattr(google_metrics, "run", lambda *a, **k: google_metrics.Counter(ok=2))
    assert token_health._collect_google_site_numbers(session_factory, 0.0) is False


# ---- база и миграция -------------------------------------------------------------------------------------

def test_site_metric_accepts_google_sources_and_still_rejects_others(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    collect(cid, ggw, api)
    assert {r.source for r in db.scalars(select(SiteMetric))} == {"google_search", "google_genai", "google_traffic"}
    db.execute(text("INSERT INTO site_metric (client_id, source, subject, status, error, fetched_at, attempted_at) "
                    "VALUES (:c, 'speed', 'x', 'error', 'error', now(), now())"), {"c": cid})
    db.commit()
    with pytest.raises(IntegrityError):
        db.execute(text("INSERT INTO site_metric (client_id, source, subject, status, error, fetched_at, "
                        "attempted_at) VALUES (:c, 'bing_search', 'x', 'error', 'error', now(), now())"), {"c": cid})
    db.rollback()


def test_migration_constraint_matches_model_and_chain_is_single_head():
    import importlib.util
    import pathlib

    versions = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "versions"
    path = next(versions.glob("0042_site_metric_google.py"))
    spec = importlib.util.spec_from_file_location("m0042", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    model = next(c for c in SiteMetric.__table__.constraints if getattr(c, "name", None) == "ck_site_metric_source")
    # модель знает и более поздние источники (diagnostics, миграция 0044): список только расширяется
    model_sql = str(model.sqltext).replace("\n", " ")
    assert model_sql.startswith(mod.NEW[:-1]) and model_sql.endswith(")")
    for key in sh.SOURCES:
        assert "'%s'" % key in model_sql
    for key in ("google_search", "google_traffic"):
        assert "'%s'" % key in mod.NEW
    assert all("'%s'" % key not in mod.OLD for key in sh.GOOGLE_KEYS)
    assert (mod.revision, mod.down_revision) == ("0042", "0041")


def test_token_text_never_reaches_logs_or_error_codes(genv, web, db, gw, ggw, api, caplog):
    cid = world(web, db, ggw)
    api.gsc_errors = [ApiError("unavailable")]
    with caplog.at_level(logging.DEBUG):
        collect(cid, ggw, api)
        google_metrics.run(session_factory(), ggw, api)
    assert G_ACCESS not in caplog.text and G_REFRESH not in caplog.text and TOKEN not in caplog.text


def test_main_exit_code_follows_collector_and_skips_it_without_key(monkeypatch):
    from collections import Counter

    monkeypatch.setattr("echo_api.threads_access.daily", lambda *a, **k: Counter())  # профили Threads (#1133)
    monkeypatch.setattr("echo_api.database.session_factory", lambda: None)
    monkeypatch.setattr(token_health.alerts, "send", lambda m: True)
    ran = []
    monkeypatch.setattr(token_health, "run", lambda *a, **k: Counter(ok=1))
    monkeypatch.setattr(google_metrics, "run", lambda *a, **k: ran.append(1) or Counter(ok=2))
    monkeypatch.setattr("echo_api.metrika_collect.run", lambda *a, **k: Counter())  # числа Яндекса (решение 118)
    monkeypatch.setattr("echo_api.webmaster_collect.run", lambda *a, **k: Counter())
    monkeypatch.setattr("echo_api.metric_days.run", lambda *a, **k: Counter())  # числа дня (#643)
    monkeypatch.setattr("echo_api.article_contribution.run", lambda *a, **k: Counter())  # вклад статей (#604)
    monkeypatch.setattr("echo_api.article_reading.run", lambda *a, **k: Counter())  # чтение статей (#858)
    monkeypatch.setattr("echo_api.post_results.run", lambda *a, **k: Counter())  # отклик постов (#1131)
    monkeypatch.setattr("echo_api.page_watch.run", lambda *a, **k: Counter())  # проверка страниц (1344)
    monkeypatch.setattr("echo_api.search_problems.run", lambda *a, **k: Counter())  # причины поиска (355)
    monkeypatch.setattr("echo_api.page_check.run", lambda *a, **k: Counter())  # своя проверка страниц (1768)
    monkeypatch.setattr("echo_api.fresh_numbers.run", lambda *a, **k: Counter())  # оперативные числа (937)
    monkeypatch.setattr("echo_api.article_results.run", lambda *a, **k: Counter())  # результаты статей (#453)
    assert token_health.main() == 0 and ran == [1]
    sent = []
    monkeypatch.setattr(token_health.alerts, "send", lambda m: sent.append(m) or True)
    monkeypatch.setattr(google_metrics, "run", lambda *a, **k: Counter(client_failed=1))
    assert token_health.main() == 1 and len(sent) == 1  # сбой виден в коде возврата и в сообщении нам
    ran.clear()
    monkeypatch.setattr(google_metrics, "run", lambda *a, **k: ran.append(1) or Counter())
    monkeypatch.setattr(token_health, "run", lambda *a, **k: Counter(google_key_unavailable=1))
    assert token_health.main() == 1 and ran == []  # без ключа шифрования сбор не запускается


# ---- Issue #502: «Отключить Google» стирает числа, сборщик с токеном в руках не пишет их заново -------------

class DisconnectingApi(FakeApi):
    """Между чтением Google и записью клиент нажимает «Отключить»: ответ приходит уже после стирания."""

    def __init__(self, on_call):
        super().__init__()
        self.on_call = on_call

    def gsc_totals(self, token, site_url, start, end):
        out = super().gsc_totals(token, site_url, start, end)
        self.on_call()
        return out

    def ga4_totals(self, token, property_id, start, end):
        out = super().ga4_totals(token, property_id, start, end)
        self.on_call()
        return out

    def gsc_generative_totals(self, token, site_url, start, end):
        out = super().gsc_generative_totals(token, site_url, start, end)
        self.on_call()
        return out


def _google_rows(db):
    return db.scalars(select(SiteMetric.source).where(SiteMetric.source.in_(sh.GOOGLE_KEYS))
                      .execution_options(populate_existing=True)).all()


def test_collector_in_flight_does_not_write_after_disconnect(genv, web, db, gw, ggw):
    cid = world(web, db, ggw)

    def disconnect():
        with session_factory()() as other:
            conns.revoke(other, cid, provider=conns.GOOGLE)

    api = DisconnectingApi(disconnect)
    counts = collect(cid, ggw, api)
    assert counts["ok"] == 0 and counts["not_written"] == 0
    db.expire_all()
    assert _google_rows(db) == []  # числа, полученные до отключения, после него не записываются
    site = db.scalar(select(Site).where(Site.client_id == cid))
    assert site.gsc_site_url is None and site.ga4_property_id is None


def test_collector_in_flight_does_not_write_no_rows_mark_after_disconnect(genv, web, db, gw, ggw):
    cid = world(web, db, ggw)

    def disconnect():
        with session_factory()() as other:
            conns.revoke(other, cid, provider=conns.GOOGLE)

    api = DisconnectingApi(disconnect)
    api.gsc = api.ga4 = api.gen = None  # нет строк: отметка no_rows тоже данные Google
    collect(cid, ggw, api)
    db.expire_all()
    assert _google_rows(db) == []


def test_wipe_list_matches_google_sources_of_the_catalog():
    assert conns.GOOGLE_METRIC_SOURCES == sh.GOOGLE_KEYS


# ---- Issue #523: предел времени на клиента (решение 119) -----------------------------------------------------------


def test_second_source_is_not_started_after_the_client_limit(genv, web, db, gw, ggw, api):
    from echo_api import collect_budget as cb

    cid = world(web, db, ggw)
    clock = [1000.0]
    real = api.gsc_totals

    def slow_gsc(*a):
        clock[0] += 300  # поиск отвечал дольше предела клиента
        return real(*a)

    api.gsc_totals = slow_gsc
    counts = google_metrics.collect_one(session_factory(), cid, ggw, api, None, cb.Budget(240, clock=lambda: clock[0]))
    assert counts["ok"] == 1 and counts["client_timeout"] == 1
    assert row(db, cid, "google_search").status == "ok"  # начатый источник записан
    assert row(db, cid, "google_traffic") is None and api.seen("ga4") == []  # второй не начат


def test_budget_not_exhausted_collects_both_sources(genv, web, db, gw, ggw, api):
    from echo_api import collect_budget as cb

    cid = world(web, db, ggw)
    counts = google_metrics.collect_one(session_factory(), cid, ggw, api, None, cb.Budget(240))
    assert counts["ok"] == 3 and counts["client_timeout"] == 0


def test_run_with_service_deadline_passed_does_not_call_google_and_reports_it(genv, web, db, gw, ggw, api):
    import time

    world(web, db, ggw)
    counts = google_metrics.run(session_factory(), ggw, api, hard_stop=time.monotonic() - 1)
    assert counts["client_timeout"] == 1 and api.calls == []


# ---- Issue #605: генеративный поиск Google (scope=generativeAi), отдельный источник google_genai -----------------

def test_generative_numbers_are_a_separate_source_never_added_to_search(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    assert collect(cid, ggw, api)["ok"] == 3
    h = health(web)
    gs, gg = h["google_search"], h["google_genai"]
    assert (gg["status"], gg["reason"]) == ("ok", None)
    assert gg["origin"] == "Google Search Console, генеративный поиск" and gg["title"] != gs["title"]
    # числа генеративного поиска сами по себе; общие показатели поиска не изменились и не сложены с ними
    assert values(gg) == {"impressions": 90, "clicks": 4, "ctr": 4.44}  # доля 0.0444 показана в процентах
    assert values(gs) == {"impressions": 1200, "clicks": 60, "ctr": 5.0, "avg_position": 8.44}
    assert "avg_position" not in values(gg)  # позиции в этом режиме у Google нет, нуля вместо нее нет
    assert gg["period"] == gs["period"] and gg["observed_at"]
    assert "не складывается" in gg["note"]
    rows = {r.source: r.data for r in db.scalars(select(SiteMetric))}
    assert rows["google_genai"] == {"impressions": 90, "clicks": 4, "ctr": 4.44}
    assert rows["google_search"]["impressions"] == 1200


def test_generative_request_uses_the_same_site_and_period_as_search(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    collect(cid, ggw, api)
    today = now().date()
    assert api.seen("gen")[0][2:] == ("sc-domain:example.ru", (today - timedelta(days=30)).isoformat(),
                                      (today - timedelta(days=3)).isoformat())
    assert api.seen("gen")[0][1] == G_ACCESS and len(api.seen("gen")) == 1  # один запрос на клиента и сбор


def test_generative_no_rows_is_no_data_not_zero_and_does_not_touch_search(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    api.gen = None  # Google строк не вернул (нет показов в генеративном поиске или данных еще нет)
    counts = collect(cid, ggw, api)
    assert counts["no_rows"] == 1 and counts["ok"] == 2 and counts["error"] == 0
    r = row(db, cid, "google_genai")
    assert (r.status, r.error, r.data) == ("error", "no_rows", None)
    h = health(web)
    gg = h["google_genai"]
    assert (gg["status"], gg["reason"], gg["items"], gg["observed_at"]) == ("no_data", "google_no_rows", [], None)
    assert h["google_search"]["status"] == "ok" and h["google_traffic"]["status"] == "ok"


def test_generative_zero_from_google_is_zero(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    api.gen = {"impressions": 0, "clicks": 0, "ctr": 0.0}
    collect(cid, ggw, api)
    # нули показов и кликов это числа Google, а CTR без показов нет (решение 876, как нулевой день решения 805)
    assert values(health(web)["google_genai"]) == {"impressions": 0, "clicks": 0, "ctr": None}


@pytest.mark.parametrize("code", ["forbidden", "scope_missing", "app_unavailable", "unavailable", "rate_limited"])
def test_generative_failure_is_own_error_and_keeps_search_and_previous_numbers(code, genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    collect(cid, ggw, api)
    got = row(db, cid, "google_genai").fetched_at
    api.gen_errors = [ApiError(code)]  # например Google не знает параметр или отказал в нем: 400 -> unavailable
    counts = collect(cid, ggw, api)
    assert counts["error"] == 1 and counts["ok"] == 2
    h = health(web)
    assert (h["google_genai"]["status"], h["google_genai"]["reason"]) == ("error", code)
    assert values(h["google_genai"])["clicks"] == 4 and row(db, cid, "google_genai").fetched_at == got
    assert h["google_search"]["status"] == "ok" and h["google_traffic"]["status"] == "ok"
    assert conn(db).status == "active"


def test_generative_failure_does_not_stop_the_other_sources(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    api.gen_errors = [ApiError("unavailable")]
    counts = collect(cid, ggw, api)
    assert counts["error"] == 1 and counts["ok"] == 2
    h = health(web)
    assert h["google_genai"]["status"] == "error" and h["google_genai"]["items"] == []
    assert h["google_search"]["status"] == h["google_traffic"]["status"] == "ok"


def test_generative_401_refreshes_token_once_and_retries(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    api.gen_errors = [ApiError("token_rejected")]
    counts = collect(cid, ggw, api)
    assert counts["ok"] == 3 and ggw.refreshed == 1
    assert [c[1] for c in api.seen("gen")] == [G_ACCESS, "ya29.NEW"]
    assert health(web)["google_genai"]["status"] == "ok"


def test_generative_inconsistent_numbers_become_bad_response_not_stored(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    api.gen = {"impressions": 3, "clicks": 9, "ctr": 3.0}  # кликов больше показов
    counts = collect(cid, ggw, api)
    assert counts["error"] == 1 and counts["ok"] == 2
    r = row(db, cid, "google_genai")
    assert (r.status, r.error, r.data) == ("error", "bad_response", None)


def test_generative_needs_only_the_search_console_right(genv, web, db, gw, ggw):
    cid = world(web, db, ggw, scope=g.GA4_SCOPE)  # выдан только GA4: Search Console не трогаем
    api = FakeApi()
    collect(cid, ggw, api)
    h = health(web)
    assert api.seen("gen") == [] and api.seen("gsc") == [] and row(db, cid, "google_genai") is None
    assert (h["google_genai"]["status"], h["google_genai"]["reason"]) == ("no_data", "google_scope_not_granted")


def test_generative_without_selected_site_is_not_requested(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw, gsc=None)
    collect(cid, ggw, api)
    assert api.seen("gen") == [] and api.seen("gsc") == [] and len(api.seen("ga4")) == 1
    h = health(web)
    assert (h["google_genai"]["status"], h["google_genai"]["reason"]) == ("no_data", "gsc_not_selected")


def test_generative_numbers_of_the_previous_site_are_hidden_after_change(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    collect(cid, ggw, api)
    db.execute(text("UPDATE site SET gsc_site_url = 'sc-domain:other.ru'"))
    db.commit()
    gg = health(web)["google_genai"]
    assert (gg["status"], gg["reason"], gg["items"]) == ("no_data", "subject_changed", [])


def test_generative_not_written_after_disconnect_in_flight(genv, web, db, gw, ggw):
    cid = world(web, db, ggw)
    sent = []

    def disconnect():
        if not sent:
            sent.append(1)
            assert web.delete("/api/connections/google", headers=H).status_code == 200

    api = DisconnectingApi(disconnect)
    collect(cid, ggw, api)
    db.expire_all()
    assert _google_rows(db) == []  # ни google_genai, ни прочие числа и отметки Google после «Отключить»


def test_generative_numbers_are_erased_with_other_google_data(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    collect(cid, ggw, api)
    assert row(db, cid, "google_genai") is not None
    assert web.delete("/api/connections/google", headers=H).status_code == 200
    db.expire_all()
    assert row(db, cid, "google_genai") is None and _google_rows(db) == []
    assert db.scalar(text("SELECT count(*) FROM site_metric_history WHERE source = 'google_genai'")) == 0


def test_generative_point_goes_to_history_as_window_of_its_own_series(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    collect(cid, ggw, api)
    rows = db.execute(text("SELECT source, grain, subject FROM site_metric_history WHERE source LIKE 'google%' "
                           "ORDER BY source")).all()
    assert [(r[0], r[1]) for r in rows] == [("google_genai", "window"), ("google_search", "window"),
                                            ("google_traffic", "window")]
    body = web.get("/api/site/health/history", params={"source": "google_genai"}).json()
    assert body["status"] == "ok" and body["source"] == "google_genai"
    assert [m["key"] for m in body["metrics"]] == ["impressions", "clicks", "ctr"]
    point = next(p for p in body["points"] if p["values"] is not None)
    assert point["values"] == {"impressions": 90, "clicks": 4, "ctr": 4.44}
    # ряд общего поиска остался своим и не содержит чисел генеративного
    other = web.get("/api/site/health/history", params={"source": "google_search"}).json()
    assert next(p for p in other["points"] if p["values"] is not None)["values"]["impressions"] == 1200


def test_generative_source_is_hidden_from_support_like_other_google_numbers(genv, web, db, gw, ggw, api):
    from echo_api.site_health import hide_google_numbers

    cid = world(web, db, ggw)
    collect(cid, ggw, api)
    seen = hide_google_numbers(health(web)["google_genai"])
    assert (seen["status"], seen["reason"], seen["items"], seen["period"], seen["observed_at"], seen["note"]) == (
        "no_data", "support_hidden", [], None, None, None)
    assert "90" not in stable_text(seen)


def test_catalog_keeps_generative_apart_from_search_numbers():
    gen, srch = sh.SOURCES["google_genai"], sh.SOURCES["google_search"]
    assert gen["needs"] == srch["needs"] == "google_gsc" and gen["period"] is True
    assert [m[0] for m in gen["metrics"]] == ["impressions", "clicks", "ctr"]  # без avg_position
    assert len("google_genai") <= 16  # длина колонки source
    assert "google_genai" in sh.GOOGLE_KEYS and sh.history_grain("google_genai") == "window"


def test_migration_0053_lists_match_models_and_database_accepts_genai(genv, web, db, gw, ggw, api):
    import importlib.util
    import pathlib

    from echo_api.models import SiteMetricHistory

    path = next((pathlib.Path(__file__).resolve().parents[1] / "migrations" / "versions").glob("0053_*.py"))
    spec = importlib.util.spec_from_file_location("m0053", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for table, name in ((SiteMetric, "ck_site_metric_source"), (SiteMetricHistory, "ck_site_metric_history_source")):
        model = next(c for c in table.__table__.constraints if getattr(c, "name", None) == name)
        assert " ".join(str(model.sqltext).split()) == mod.NEW, name  # модель и миграция называют один список
    assert "'google_genai'" in mod.NEW and "'google_genai'" not in mod.OLD
    assert mod.OLD in mod.NEW.replace(", 'google_genai'", "")  # прежний список только расширен
    cid = world(web, db, ggw)
    moment = now()  # одно время на попытку и получение: два вызова now() расходятся на микросекунды
    sh.record(db, cid, "google_genai", "sc-domain:example.ru", {"impressions": 1, "clicks": 0, "ctr": 0.0},
              period_from=moment - timedelta(days=30), period_to=moment - timedelta(days=3), fetched_at=moment,
              attempted_at=moment)
    db.commit()
    assert row(db, cid, "google_genai") is not None


def test_generative_no_rows_after_numbers_keeps_old_numbers_and_both_notes(genv, web, db, gw, ggw, api, caplog):
    """Приемка «сломай» PR 665 (О1): у источника два примечания (отдельный замер и «строк не вернула»); они не должны
    давать TypeError и сбой internal, неделя без показов в генеративном поиске обычное дело."""
    cid = world(web, db, ggw)
    collect(cid, ggw, api)
    first = row(db, cid, "google_genai").fetched_at
    api.gen = None
    collect(cid, ggw, api)
    after = row(db, cid, "google_genai")
    assert after.fetched_at == first and after.data["clicks"] == 4 and after.error == "no_rows"
    with caplog.at_level(logging.WARNING):
        gg = health(web)["google_genai"]
    assert "не собран" not in caplog.text
    assert (gg["status"], gg["reason"]) == ("ok", None) and values(gg) == {"impressions": 90, "clicks": 4, "ctr": 4.44}
    assert "строк не вернула" in gg["note"] and "не складывается" in gg["note"]  # оба примечания
    assert health(web)["google_search"]["note"] is None  # общий поиск примечания замера не получает
    api.gen = dict(GEN)
    collect(cid, ggw, api)  # числа вернулись: остается только примечание замера
    gg = health(web)["google_genai"]
    assert gg["status"] == "ok" and "строк не вернула" not in gg["note"] and "не складывается" in gg["note"]


def test_generative_no_rows_without_old_numbers_is_no_data(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    api.gen = None
    collect(cid, ggw, api)
    gg = health(web)["google_genai"]
    assert (gg["status"], gg["reason"], gg["items"], gg["note"].startswith("Проверено: ")) == (
        "no_data", "google_no_rows", [], True)


# ---- нулевые показы и позиция, которой нет (решение 876, echo-ai.tech 18.12.2026) -----------------------------

def _real_api(reply):
    """Настоящий разбор GoogleApi поверх ответа Search Console (без сети): так проверяется путь «ответ -> кабинет»."""
    from echo_api.google_api import GoogleApi

    def request(method, url, headers, body=None):
        if "generativeAi" in str(body):
            return {}  # генеративного замера в этих проверках нет: строк нет
        return reply

    return GoogleApi(request=request)


class _RealSearchApi(FakeApi):
    def __init__(self, reply):
        super().__init__()
        self.real = _real_api(reply)

    def gsc_totals(self, token, site_url, start, end):
        self.calls.append(("gsc", token, site_url, start, end))
        return self.real.gsc_totals(token, site_url, start, end)


@pytest.mark.parametrize("row_reply", [
    {"clicks": 0, "impressions": 0, "ctr": 0, "position": 0},  # так отвечает ресурс без показов (позиция 0)
    {"clicks": 0, "impressions": 0, "ctr": 0},  # позиции в строке нет
    {"clicks": 0, "impressions": 0, "ctr": 0, "position": None},
    {"clicks": 0, "impressions": 0, "ctr": 0, "position": 0.4},
])
def test_zero_impressions_row_is_google_zero_without_ctr_and_position_not_check_error(row_reply, genv, web, db, gw,
                                                                                        ggw, api):
    cid = world(web, db, ggw)
    real = _RealSearchApi({"rows": [row_reply]})
    counts = collect(cid, ggw, real)
    assert counts["error"] == 0 and counts["ok"] >= 1
    r = row(db, cid, "google_search")
    assert (r.status, r.error) == ("ok", None)
    assert r.data == {"impressions": 0, "clicks": 0, "ctr": None, "avg_position": None}
    gs = health(web)["google_search"]
    assert gs["status"] == "ok" and gs["reason"] is None
    assert values(gs) == {"impressions": 0, "clicks": 0, "ctr": None, "avg_position": None}  # не 0 и не 1-е место


def test_position_with_impressions_is_kept_rounded(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    collect(cid, ggw, _RealSearchApi({"rows": [{"clicks": 2, "impressions": 40, "ctr": 0.05, "position": 3.456}]}))
    assert values(health(web)["google_search"]) == {"impressions": 40, "clicks": 2, "ctr": 5.0, "avg_position": 3.46}


@pytest.mark.parametrize("bad,code", [
    # при показах больше 0 Google позицию присылает всегда и не меньше 1 (приемка «сломай» PR 876, С3)
    ({"clicks": 2, "impressions": 40, "ctr": 0.05, "position": 0}, "unavailable"),
    ({"clicks": 2, "impressions": 40, "ctr": 0.05}, "unavailable"),
    ({"clicks": 2, "impressions": 40, "ctr": 0.05, "position": None}, "unavailable"),
    ({"clicks": 2, "impressions": 40, "ctr": 0.05, "position": 0.4}, "unavailable"),
    # при нуле показов позиция или CTR это противоречие, а не нули
    ({"clicks": 0, "impressions": 0, "ctr": 0, "position": 7.5}, "bad_response"),
    ({"clicks": 0, "impressions": 0, "ctr": 0.7, "position": 0}, "bad_response"),
    # непонятные значения
    ({"clicks": 0, "impressions": 0, "ctr": 0, "position": -1}, "unavailable"),
    ({"clicks": 0, "impressions": 0, "ctr": 0, "position": "x"}, "unavailable"),
    ({"clicks": 0, "impressions": 0, "ctr": 0, "position": True}, "unavailable"),
    ({"clicks": 0, "impressions": 0, "ctr": 0, "position": float("nan")}, "unavailable"),
    ({"clicks": 0, "impressions": 0, "ctr": -0.1, "position": 0}, "unavailable"),
    ({"clicks": 0, "impressions": -1, "ctr": 0, "position": 0}, "unavailable"),
])
def test_impossible_search_row_is_still_an_error_not_a_zero(bad, code, genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    counts = collect(cid, ggw, _RealSearchApi({"rows": [bad]}))
    assert counts["error"] == 1
    r = row(db, cid, "google_search")
    assert (r.status, r.error, r.data) == ("error", code, None)


def test_clicks_above_zero_impressions_stay_a_check_error(genv, web, db, gw, ggw, api):
    cid = world(web, db, ggw)
    collect(cid, ggw, _RealSearchApi({"rows": [{"clicks": 3, "impressions": 0, "ctr": 0, "position": 0}]}))
    r = row(db, cid, "google_search")
    assert (r.status, r.error) == ("error", "bad_response")  # кликов больше показов: число неверно, не ноль


def test_access_by_link_reads_only_its_domain(web, db, gw, genv, ggw):
    """Доступ по ссылке (решение 1241): числа GA4 только этого домена, и после обновления токена тоже. Обычное
    подключение читает ресурс целиком."""
    class Api(FakeApi):
        domains = []

        def ga4_totals(self, token, property_id, start, end, domain=None):
            self.domains.append(domain)
            return super().ga4_totals(token, property_id, start, end)

    cid, api = world(web, db, ggw), Api()
    collect(cid, ggw, api)
    assert set(api.domains) == {None}
    api.domains.clear()
    db.execute(update(Connection).where(Connection.provider == "google").values(delegated_domain="example.ru"))
    db.execute(delete(SiteMetric))
    db.commit()
    api.ga4_errors = [ApiError("token_rejected")]
    collect(cid, ggw, api)
    assert len(api.domains) >= 2 and set(api.domains) == {"example.ru"}
