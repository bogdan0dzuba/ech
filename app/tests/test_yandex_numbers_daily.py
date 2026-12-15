"""Суточный запуск сборщиков Яндекса из token_health (Issue #35, #36, решение 117): Метрика и Вебмастер после
проверки токенов и сбора Google, каждый под своим try, в общем сроке METRICS_DEADLINE. Яндекс не вызывается."""
import contextlib
import importlib.util
import pathlib
from collections import Counter

from echo_api import google_metrics, metrika_collect, token_health, webmaster_collect
from echo_api import site_health as sh
from echo_api.models import SiteMetric

SECRET = "y0_SECRET-TOKEN"


def _patch_entry(monkeypatch, token_counts=None):
    monkeypatch.setattr("echo_api.database.session_factory", lambda: None)
    monkeypatch.setattr(token_health, "run", lambda *a, **k: token_counts or Counter(ok=1))
    monkeypatch.setattr(google_metrics, "run", lambda *a, **k: Counter(ok=1))
    sent = []
    monkeypatch.setattr(token_health.alerts, "send", lambda m: sent.append(m) or True)
    return sent


def test_daily_entry_runs_metrika_then_webmaster_with_shared_deadline(monkeypatch):
    sent = _patch_entry(monkeypatch)
    calls = []
    monkeypatch.setattr(metrika_collect, "run", lambda f, g, a, deadline=None: calls.append(("m", deadline))
                        or Counter(ok=1))
    monkeypatch.setattr(webmaster_collect, "run", lambda f, g, a, deadline=None: calls.append(("w", deadline))
                        or Counter(clients=1))
    monkeypatch.setattr(token_health.time, "monotonic", lambda: 1000.0)
    assert token_health.main() == 0 and sent == []
    assert calls == [("m", 1000.0 + token_health.METRICS_DEADLINE), ("w", 1000.0 + token_health.METRICS_DEADLINE)]


def test_crash_of_one_yandex_collector_does_not_stop_the_other(monkeypatch):
    sent = _patch_entry(monkeypatch)
    ran = []

    def boom(*a, **k):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(metrika_collect, "run", boom)
    monkeypatch.setattr(webmaster_collect, "run", lambda *a, **k: ran.append(1) or Counter(clients=1))
    assert token_health.main() == 1 and ran == [1]
    assert len(sent) == 1 and "Метрики" in sent[0] and "RuntimeError" in sent[0] and SECRET not in sent[0]


def test_collector_failure_counts_reach_exit_code_and_alert(monkeypatch):
    sent = _patch_entry(monkeypatch)
    monkeypatch.setattr(metrika_collect, "run", lambda *a, **k: Counter(ok=1, rate_limited=1, token_rejected=1))
    monkeypatch.setattr(webmaster_collect, "run", lambda *a, **k: Counter(clients=2, not_checked=1))
    assert token_health.main() == 1  # Вебмастер не дошел до всех клиентов
    assert len(sent) == 1 and "Вебмастера" in sent[0]
    sent.clear()
    monkeypatch.setattr(metrika_collect, "run", lambda *a, **k: Counter(error=1))
    monkeypatch.setattr(webmaster_collect, "run", lambda *a, **k: Counter(clients=1))
    assert token_health.main() == 1 and len(sent) == 1 and "Метрики" in sent[0]


def test_without_yandex_key_collectors_do_not_run_but_google_key_alone_does_not_stop_them(monkeypatch):
    _patch_entry(monkeypatch, Counter(key_unavailable=1))
    ran = []
    monkeypatch.setattr(metrika_collect, "run", lambda *a, **k: ran.append("m") or Counter())
    monkeypatch.setattr(webmaster_collect, "run", lambda *a, **k: ran.append("w") or Counter())
    assert token_health.main() == 1 and ran == []
    _patch_entry(monkeypatch, Counter(google_key_unavailable=1))
    monkeypatch.setattr(google_metrics, "run", lambda *a, **k: ran.append("g") or Counter())
    assert token_health.main() == 1 and ran == ["m", "w"]  # Google без ключа не собирается, Яндекс собирается


def test_metrika_run_stops_taking_clients_after_deadline(monkeypatch):
    seen = []
    monkeypatch.setattr(metrika_collect, "due_clients", lambda f: ["c1", "c2", "c3"])
    monkeypatch.setattr(metrika_collect, "collect_client", lambda f, g, a, c: seen.append(c) or "ok")
    counts = metrika_collect.run(None, None, None, deadline=0.0)  # срок уже прошел
    assert seen == [] and counts["not_collected"] == 3 and metrika_collect.failed(counts)
    counts = metrika_collect.run(None, None, None)
    assert seen == ["c1", "c2", "c3"] and counts["ok"] == 3 and not metrika_collect.failed(counts)


def test_webmaster_run_stops_taking_clients_after_deadline(monkeypatch):
    seen = []

    class FakeRun:
        def __init__(self, factory, gateway, api, fetch, client_id, *rest):
            self.client_id = client_id

        def run(self):
            seen.append(self.client_id)

    monkeypatch.setattr(webmaster_collect, "eligible", lambda db, slug=None: [("c1", "h", "u"), ("c2", "h", "u")])
    monkeypatch.setattr(webmaster_collect, "ClientRun", FakeRun)
    counts = webmaster_collect.run(contextlib.nullcontext, None, None, deadline=0.0)
    assert seen == [] and counts["not_checked"] == 2 and webmaster_collect.failed(counts)
    counts = webmaster_collect.run(contextlib.nullcontext, None, None)
    assert seen == ["c1", "c2"] and counts["clients"] == 2 and not webmaster_collect.failed(counts)


def _migration(name):
    versions = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "versions"
    path = next(versions.glob(name))
    spec = importlib.util.spec_from_file_location(path.stem, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_migration_0044_extends_0042_list_and_matches_model():
    m42, m43 = _migration("0042_site_metric_google.py"), _migration("0044_wm_sync.py")
    assert (m43.revision, m43.down_revision) == ("0044", "0043")
    assert m43.OLD == m42.NEW  # откат возвращает ровно проверку 0042, а не список до Google
    model = next(c for c in SiteMetric.__table__.constraints if getattr(c, "name", None) == "ck_site_metric_source")
    assert str(model.sqltext).replace("\n", " ") == m43.NEW
    for key in sh.SOURCES:
        assert "'%s'" % key in m43.NEW
    assert "'diagnostics'" not in m43.OLD
