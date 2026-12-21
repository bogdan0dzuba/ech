"""Оперативные числа: сегодня, вчера и 7 дней отдельно от чисел для анализа (решение 937, просьба владельца 18.12).
Внешние сервисы не вызываются: API Яндекса и Google подменены."""
import time
import uuid
from collections import Counter
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import sign_in, stable_text
from sqlalchemy import select, text
from test_google_metrics import connect, genv, ggw  # noqa: F401 - фикстуры подключения Google
from test_metric_days import COUNTER, FakeGoogleDays, FakeYandex, H, cid_of, put, today

from echo_api import fresh_numbers as fn
from echo_api import metric_days as md
from echo_api import metrika_collect as mc
from echo_api import site_health as sh
from echo_api import weekly_report as wr
from echo_api import yandex_api as ya
from echo_api import yandex_oauth as y
from echo_api.collect_budget import Budget
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import Client, Connection, Site, SiteMetricHistory, now

HOST = "https:example.ru:443"


@pytest.fixture(autouse=True)
def clean_state():
    yield
    fn._pending.clear()
    fn._attempted.clear()
    fn._last.clear()


@pytest.fixture
def client(web, db, gw):
    sign_in(web)
    cid = cid_of(db)
    db.add(Site(client_id=cid, url="https://example.ru", engine="wordpress", metrika_counter_id=COUNTER,
                webmaster_host_id=HOST, wm_state="VERIFIED"))
    db.commit()
    return cid


def fresh_rows(db, cid, source="goals"):
    db.expire_all()
    return {r.day: r for r in db.scalars(select(SiteMetricHistory).where(
        SiteMetricHistory.client_id == cid, SiteMetricHistory.source == source, SiteMetricHistory.grain == "fresh"))}


def collect(cid, gw, api, google=None, day=None):
    return fn.collect_client(session_factory(), cid, (gw, api) if api else None, google, Budget(60), today=day)


def view(web):
    r = web.get("/api/site/health/fresh")
    assert r.status_code == 200, r.text
    return r.json()


def src(body, key):
    return next(s for s in body["sources"] if s["source"] == key)


class InlineDeps:
    def __init__(self, gw, api, google=None):
        self.gw, self.api, self._google = gw, api, google

    def factory(self):
        return session_factory()

    def yandex(self):
        return self.gw, self.api

    def google(self):
        return self._google


class Inline:
    def __init__(self):
        self.jobs = 0

    def submit(self, fn_):
        self.jobs += 1
        fn_()


# ---- сбор и запись ---------------------------------------------------------------------------------------------

def test_counter_set_today_shows_todays_visits_while_analysis_window_stays_empty(web, db, client, gw):
    """Случай владельца 18.12: счетчик поставлен сегодня, Метрика видит 5 визитов, окно анализа кончается раньше."""
    t = today()
    api = FakeYandex(days={t.isoformat(): 5})
    counts = collect(client, gw, api)
    assert counts["ok"] == 1, counts  # Вебмастер свежих чисел не отдает и не вызывается
    daily = [c for c in api.calls if c[0] == "daily"]
    assert daily and all((c[1], c[2]) == (t - timedelta(days=6), t) for c in daily)
    assert not any(c[0] == "wm" for c in api.calls)
    rows = fresh_rows(db, client)
    assert sorted(rows) == [t - timedelta(days=i) for i in range(6, -1, -1)]
    assert rows[t].data["visits"] == 5 and rows[t - timedelta(days=1)].data == {}  # строки нет: не ноль
    body = view(web)
    g = src(body, "goals")
    assert g["status"] == "ok" and g["preliminary"] is True and g["fetched_at"]
    assert g["today"]["values"]["visits"] == 5 and g["today"]["values"]["visits_no_robots"] == 4
    assert g["yesterday"]["state"] == "empty" and g["yesterday"]["values"] is None
    assert g["week"]["values"]["visits"] == 5 and g["week"]["days_with_data"] == 1 and g["week"]["days"] == 7
    assert g["week"]["from_day"] == t.isoformat()
    assert (g["lag_days"], g["settled_through"]) == (3, (t - timedelta(days=3)).isoformat())
    assert g["latest_settled_day"] is None
    # числа для анализа не тронуты: периоды и ряд окна оперативных строк не читают
    p = web.get("/api/site/health/periods?source=goals&period=28").json()
    assert p["current"] is None and p["days"] == []
    assert web.get("/api/site/health/history?source=goals").json()["reason"] == "not_collected_yet"


def test_fresh_visits_do_not_turn_empty_analysis_window_into_measured_zero(web, db, client, gw):
    """Решение 876: окно без визитов у счетчика без прежних визитов это «визитов не зафиксировано», а не ноль.
    Сегодняшние оперативные визиты это правило не меняют."""
    collect(client, gw, FakeYandex(days={today().isoformat(): 5}))
    with session_factory()() as s:
        assert mc._ever_counted(s, client, str(COUNTER)) is False
    put(db, client, "goals", today() - timedelta(days=10), today() - timedelta(days=10), lambda i: {"visits": 2})
    with session_factory()() as s:
        assert mc._ever_counted(s, client, str(COUNTER)) is True


def test_refresh_replaces_rows_and_old_days_leave_window(web, db, client, gw):
    t = today()
    collect(client, gw, FakeYandex(days={(t - timedelta(days=4)).isoformat(): 3}), day=t - timedelta(days=2))
    assert min(fresh_rows(db, client)) == t - timedelta(days=8)
    collect(client, gw, FakeYandex(days={t.isoformat(): 7}))
    rows = fresh_rows(db, client)
    assert min(rows) == t - timedelta(days=6) and max(rows) == t and len(rows) == 7
    assert rows[t].data["visits"] == 7 and rows[t - timedelta(days=4)].data == {}  # новый ответ заменил прежний


def test_remember_refuses_days_outside_window_and_non_operative_source(web, db, client):
    t = today()
    for bad in ({t + timedelta(days=1): {"visits": 1}}, {t - timedelta(days=7): {"visits": 1}}):
        with pytest.raises(sh.MetricError):
            fn.remember(db, client, "goals", str(COUNTER), bad, now())
        db.rollback()
    with pytest.raises(sh.MetricError):
        fn.remember(db, client, "search", HOST, {t: {"impressions": 1, "clicks": 0}}, now())
    db.rollback()
    with pytest.raises(sh.MetricError):  # без пояса время не принимается
        fn.remember(db, client, "goals", str(COUNTER), {t: {"visits": 1}}, now().replace(tzinfo=None))
    db.rollback()
    assert fresh_rows(db, client) == {}


def test_seven_days_without_rows_is_explained_not_zero(web, db, client, gw):
    collect(client, gw, FakeYandex(days={}))
    g = src(view(web), "goals")
    assert (g["status"], g["reason"]) == ("no_data", "fresh_no_visits")
    assert g["week"]["values"]["visits"] is None and g["today"]["state"] == "empty" and g["fetched_at"]


def test_service_error_writes_nothing_and_is_explained(web, db, client, gw):
    api = FakeYandex()
    api.fail = ya.ApiError("forbidden")
    counts = collect(client, gw, api)
    assert counts["error_forbidden"] == 1 and fresh_rows(db, client) == {}
    g = src(view(web), "goals")
    assert (g["status"], g["reason"], g["last_error"]) == ("error", "forbidden", "forbidden")
    # прежние числа остаются с датой, причина последней попытки видна
    collect(client, gw, FakeYandex(days={today().isoformat(): 2}))
    api.fail = ya.ApiError("rate_limited")
    collect(client, gw, api)
    g = src(view(web), "goals")
    assert g["status"] == "ok" and g["today"]["values"]["visits"] == 2 and g["last_error"] == "rate_limited"


def test_unknown_error_code_is_not_passed_through(web, db, client, gw):
    api = FakeYandex()
    api.fail = ya.ApiError("секрет токена abc")
    collect(client, gw, api)
    assert src(view(web), "goals")["reason"] == "error"


def test_gate_reasons_and_webmaster_delay(web, db, client, gw):
    t = today()
    md.remember_days(db, client, "search", HOST, {t - timedelta(days=4): {"impressions": 9, "clicks": 1},
                                                  t - timedelta(days=3): None}, "observed", now())
    db.commit()
    s = src(view(web), "search")
    assert (s["status"], s["reason"]) == ("not_supported", "webmaster_delay")
    assert s["latest_settled_day"] == (t - timedelta(days=4)).isoformat() and s["today"] is None
    g = src(view(web), "goals")
    assert (g["status"], g["reason"]) == ("no_data", "fresh_not_loaded")
    db.execute(text("UPDATE site SET metrika_counter_id = NULL"))
    db.commit()
    assert src(view(web), "goals")["reason"] == "counter_not_selected"
    db.execute(text("UPDATE connection SET status = 'revoked' WHERE provider = 'yandex'"))
    db.commit()
    assert src(view(web), "goals")["status"] == "not_connected"
    assert src(view(web), "google_search")["reason"] == "google_not_connected"


def test_needs_action_connection_is_explained(web, db, client, gw):
    collect(client, gw, FakeYandex(days={today().isoformat(): 5}))
    db.execute(text("UPDATE connection SET status = 'needs_action', reason = 'scopes_missing' "
                    "WHERE provider = 'yandex'"))
    db.commit()
    g = src(view(web), "goals")
    assert (g["status"], g["reason"], g["today"]) == ("action_required", "scopes_missing", None)


def test_service_hold_stops_refresh(web, db, client, gw):
    db.execute(text("UPDATE client SET site_off_at = now()"))
    db.commit()
    api = FakeYandex(days={today().isoformat(): 5})
    assert collect(client, gw, api)["service_hold"] == 1 and api.calls == []


def test_counter_change_hides_old_counter_numbers(web, db, client, gw):
    collect(client, gw, FakeYandex(days={today().isoformat(): 5}))
    db.execute(text("UPDATE site SET metrika_counter_id = 222"))
    db.commit()
    g = src(view(web), "goals")
    assert g["today"] is None and g["reason"] == "fresh_not_loaded"


# ---- Google ----------------------------------------------------------------------------------------------------

class FreshGoogle(FakeGoogleDays):
    def gsc_daily(self, token, site_url, first, last, fresh=False):
        self._hit("gsc_fresh" if fresh else "gsc", token, first, last)
        return {last: {"impressions": 20, "clicks": 2, "ctr": 0.1, "avg_position": 3.0}}


def google_client(web, db, ggw):  # noqa: F811
    sign_in(web)
    connect(web, None, ggw)
    cid = cid_of(db)
    db.add(Site(client_id=cid, url="https://example.ru", engine="wordpress", gsc_site_url="sc-domain:example.ru",
                ga4_property_id="111"))
    db.commit()
    return cid


def test_google_fresh_uses_all_data_state_and_ga4_today(web, db, gw, genv, ggw):  # noqa: F811
    cid = google_client(web, db, ggw)
    api = FreshGoogle()
    counts = fn.collect_client(session_factory(), cid, None, (ggw, api), Budget(60))
    assert counts["ok"] == 2, counts
    kinds = {c[0] for c in api.calls}
    assert kinds == {"gsc_fresh", "ga4"}  # генеративный поиск оперативно не читается
    body = view(web)
    s = src(body, "google_search")
    assert s["today"]["values"]["impressions"] == 20 and s["week"]["values"]["ctr"] == 10.0
    t = src(body, "google_traffic")
    assert t["status"] == "ok" and t["today"]["values"] == {"sessions": 9, "users": 8}
    assert t["week"]["values"] == {"sessions": 9, "users": None} and t["week"]["days_with_data"] == 1


def test_ga4_users_are_not_summed_over_week(web, db, gw, genv, ggw):  # noqa: F811
    cid = google_client(web, db, ggw)

    class Ga4(FreshGoogle):
        def ga4_daily(self, token, prop, first, last):
            self._hit("ga4", token, first, last)
            return {first: {"sessions": 3, "users": 3}, last: {"sessions": 9, "users": 8}}

    fn.collect_client(session_factory(), cid, None, (ggw, Ga4()), Budget(60))
    t = src(view(web), "google_traffic")
    assert t["status"] == "ok" and t["today"]["values"] == {"sessions": 9, "users": 8}
    assert t["week"]["values"] == {"sessions": 12, "users": None} and t["week"]["days_with_data"] == 7


def test_support_mode_sees_no_google_fresh_numbers(web, db, gw, genv, ggw, monkeypatch):  # noqa: F811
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
    fn.remember(db, uuid.UUID(pid), "google_search", "sc-domain:example.ru",
                {today(): {"impressions": 3331, "clicks": 7, "ctr": 0.21, "avg_position": 4.0}}, now())
    fn.remember(db, uuid.UUID(pid), "goals", str(COUNTER), {today(): {"visits": 4441}}, now())
    db.commit()
    assert src(view(petr), "google_search")["today"]["values"]["impressions"] == 3331
    assert web.post("/api/support/start", json={"client_id": pid, "reason": "проверка"}, headers=H).status_code == 200
    seen = view(web)
    g = src(seen, "google_search")
    assert (g["status"], g["reason"], g["today"], g["days"]) == ("no_data", "support_hidden", None, [])
    assert "3331" not in stable_text(seen)
    assert src(seen, "goals")["today"]["values"]["visits"] == 4441  # Яндекс поддержке виден, как в периодах


# ---- обновление при открытии кабинета и при первом подключении ------------------------------------------------

def test_view_schedules_background_refresh_once_and_respects_retry(web, db, client, gw, monkeypatch):
    monkeypatch.setenv("ECHO_FRESH_NUMBERS", "on")
    runner = Inline()
    api = FakeYandex(days={today().isoformat(): 5})
    monkeypatch.setattr(fn, "get_runner", lambda: runner)
    monkeypatch.setattr(fn, "get_deps", lambda: InlineDeps(gw, api))
    body = view(web)
    assert runner.jobs == 1 and src(body, "goals")["today"]["values"]["visits"] == 5
    view(web)
    assert runner.jobs == 1  # числа свежие: повторного обновления нет
    db.execute(text("UPDATE site_metric_history SET fetched_at = now() - interval '1 hour' WHERE grain = 'fresh'"))
    db.commit()
    view(web)
    assert runner.jobs == 1  # числа старые, но попытка была меньше RETRY назад
    fn._attempted.clear()
    view(web)
    assert runner.jobs == 2


def test_view_does_not_refresh_when_switched_off_or_nothing_to_read(web, db, client, gw, monkeypatch):
    runner = Inline()
    monkeypatch.setattr(fn, "get_runner", lambda: runner)
    monkeypatch.setattr(fn, "get_deps", lambda: InlineDeps(gw, FakeYandex()))
    view(web)  # ECHO_FRESH_NUMBERS=off (conftest)
    assert runner.jobs == 0
    monkeypatch.setenv("ECHO_FRESH_NUMBERS", "on")
    db.execute(text("UPDATE connection SET status = 'revoked' WHERE provider = 'yandex'"))
    db.commit()
    view(web)
    assert runner.jobs == 0


def test_pending_refresh_is_reported_as_loading(web, db, client, gw, monkeypatch):
    monkeypatch.setenv("ECHO_FRESH_NUMBERS", "on")

    class Hold:
        def submit(self, fn_):
            pass  # задание ждет потока

    monkeypatch.setattr(fn, "get_runner", lambda: Hold())
    body = view(web)
    assert body["refreshing"] is True
    assert (src(body, "goals")["status"], src(body, "goals")["reason"]) == ("pending", "fresh_loading")


def test_first_collect_reads_fresh_numbers_first(web, db, client, gw, monkeypatch):
    from echo_api import first_collect as fc
    monkeypatch.setenv("ECHO_FRESH_NUMBERS", "on")
    api = FakeYandex(days={today().isoformat(): 5})
    calls = []
    monkeypatch.setattr(fc, "_recent", lambda *a: True)  # сборщики не нужны: проверяется только шаг оперативных
    monkeypatch.setattr(fc.metric_days, "collect_client", lambda *a, **k: calls.append("days") or Counter())
    counts = fc.run_client(client, ["metrika"], InlineDeps(gw, api))
    assert counts["fresh_ok"] == 1, counts
    assert fresh_rows(db, client)[today()].data["visits"] == 5 and calls == ["days"]


def test_weekly_report_first_week_ignores_fresh_rows(web, db, client, gw):
    collect(client, gw, FakeYandex(days={today().isoformat(): 5}))
    with session_factory()() as s:
        assert wr.first_week(s, client) is None  # оперативные строки не наблюдение для недельного отчета


def test_migration_check_allows_fresh_grain(db, client):
    assert db.scalar(select(Client.id).where(Client.id == client)) is not None
    with pytest.raises(Exception):
        db.execute(text("INSERT INTO site_metric_history (client_id, source, subject, day, grain, origin, data, "
                        "fetched_at) VALUES (:c, 'goals', '1', current_date, 'other', 'observed', '{}', now())"),
                   {"c": client})
    db.rollback()
    db.execute(text("INSERT INTO site_metric_history (client_id, source, subject, day, grain, origin, data, "
                    "fetched_at) VALUES (:c, 'goals', '1', current_date, 'fresh', 'observed', '{}', now())"),
               {"c": client})
    db.commit()


def test_daily_run_refreshes_active_clients_only_when_switched_on(web, db, client, gw, monkeypatch):
    api = FakeYandex(days={today().isoformat(): 5})
    assert fn.run(session_factory(), (gw, api), None) == Counter(disabled=1) and api.calls == []
    monkeypatch.setenv("ECHO_FRESH_NUMBERS", "on")
    counts = fn.run(session_factory(), (gw, api), None)
    assert counts["ok"] == 1 and not fn.failed(counts)
    assert fresh_rows(db, client)[today()].data["visits"] == 5
    api.fail = ya.ApiError("unavailable")
    fn._attempted.clear()
    counts = fn.run(session_factory(), (gw, api), None)
    assert counts["error_unavailable"] == 1 and not fn.failed(counts)  # отказ сервиса не сбой: прежние числа остаются


def test_token_health_runs_fresh_step_and_reports_our_failure(web, db, client, gw, monkeypatch):
    from echo_api import token_health as th
    monkeypatch.setenv("ECHO_FRESH_NUMBERS", "on")
    monkeypatch.setattr(fn, "run", lambda *a, **k: Counter(ok=1))
    sent = []
    monkeypatch.setattr(th.alerts, "send", lambda text: sent.append(text))
    t0 = time.monotonic()
    assert th._collect_fresh(session_factory, t0, Counter()) is False and sent == []
    monkeypatch.setattr(fn, "run", lambda *a, **k: Counter(client_failed=1))
    assert th._collect_fresh(session_factory, t0, Counter()) is True and len(sent) == 1
    assert th._collect_fresh(session_factory, t0, Counter(key_unavailable=1, google_key_unavailable=1)) is False
    seen = {}
    monkeypatch.setattr(fn, "run", lambda *a, **k: seen.update(k) or Counter(ok=1))
    th._collect_fresh(session_factory, t0, Counter())
    assert seen == {"deadline": t0 + th.METRICS_DEADLINE, "hard_stop": t0 + th.HARD_STOP}  # срок общий (решение 124)


def test_daily_run_takes_no_client_after_shared_deadline(web, db, client, gw, monkeypatch):
    """Решение 124: шаг идет в остаток общего срока запуска; срок вышел: клиентов не начинает, сервис не вызывает."""
    monkeypatch.setenv("ECHO_FRESH_NUMBERS", "on")
    api = FakeYandex(days={today().isoformat(): 5})
    past = time.monotonic() - 1
    counts = fn.run(session_factory(), (gw, api), None, deadline=past, hard_stop=past)
    assert counts["not_collected"] == 1 and api.calls == [] and fresh_rows(db, client) == {}
    counts = fn.run(session_factory(), (gw, api), None, deadline=time.monotonic() + 60, hard_stop=past)
    assert counts["client_timeout"] == 1 and fresh_rows(db, client) == {}  # предел клиента не позже общего срока


def test_numbers_summary_fresh_line_has_no_values(web, db, client, gw):
    from echo_api import numbers_summary as ns
    collect(client, gw, FakeYandex(days={today().isoformat(): 4441}))
    got = ns._fresh(db, client)
    goals = next(f for f in got if f["key"] == "goals")
    assert (goals["status"], goals["days"], goals["today"], goals["last_error"]) == ("ok", "1/7", "yes", "-")
    assert goals["fetched"] != "-"
    assert "4441" not in stable_text(got)
    assert {f["key"] for f in got} == {"goals", "google_search", "google_traffic"}


def test_numbers_summary_hides_recorded_google_fresh_numbers(web, db, gw, genv, ggw):  # noqa: F811
    from echo_api import numbers_summary as ns
    cid = google_client(web, db, ggw)
    fn.remember(db, cid, "google_search", "sc-domain:example.ru",
                {today(): {"impressions": 3331, "clicks": 7, "ctr": 0.21, "avg_position": 4.0}}, now())
    fn.remember(db, cid, "google_traffic", "111", {today(): {"sessions": 5551, "users": 5552}}, now())
    db.commit()
    assert src(view(web), "google_search")["status"] == "ok"  # клиент свои числа видит
    got = {f["key"]: f for f in ns._fresh(db, cid)}
    for key in ("google_search", "google_traffic"):
        g = got[key]
        assert (g["status"], g["reason"], g["days"], g["today"], g["fetched"]) == (
            "no_data", "support_hidden", "-", "-", "-"), g
    text_out = stable_text(got)
    assert "3331" not in text_out and "5551" not in text_out and "5552" not in text_out


def test_rows_of_source_left_out_of_plan_do_not_force_refresh(web, db, client, gw):
    collect(client, gw, FakeYandex(days={today().isoformat(): 5}))
    assert not fn.needs_refresh(db, client)
    # числа Google остались от снятого ресурса: в плане их нет, обновлять каждые 10 минут незачем
    fn.remember(db, client, "google_search", "sc-domain:old.ru", {today(): {"impressions": 1, "clicks": 0}},
                now() - timedelta(hours=2))
    db.commit()
    assert "google_search" not in fn._plan(db, client)
    assert not fn.needs_refresh(db, client)
    assert fn.needs_refresh(db, client, now() + fn.STALE)
