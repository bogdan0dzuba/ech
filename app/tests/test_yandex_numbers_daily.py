"""Суточный запуск сборщиков Яндекса из token_health (Issue #35, #36, решение 118): Метрика и Вебмастер после
проверки токенов и сбора Google, каждый под своим try, в общем сроке METRICS_DEADLINE (срок делится между сборщиками
поровну, порядок сдвигается по дням: решение 124). Яндекс не вызывается."""
import contextlib
import types
from collections import Counter

from echo_api import article_results, google_metrics, index_gate, metrika_collect, token_health, webmaster_collect

SECRET = "y0_SECRET-TOKEN"


def _patch_entry(monkeypatch, token_counts=None):
    monkeypatch.setattr("echo_api.database.session_factory", lambda: None)
    monkeypatch.setattr("echo_api.threads_access.daily", lambda *a, **k: Counter())  # профили Threads (#1133)
    monkeypatch.setattr(token_health, "_day", lambda: 0)  # порядок: Google, Метрика, Вебмастер
    monkeypatch.setattr(token_health, "run", lambda *a, **k: token_counts or Counter(ok=1))
    monkeypatch.setattr(google_metrics, "run", lambda *a, **k: Counter(ok=1))
    monkeypatch.setattr(article_results, "run", lambda *a, **k: Counter(ok=1))  # статьи идут шагом Google (#453)
    monkeypatch.setattr(index_gate, "run", lambda *a, **k: Counter())  # калитка (#609): tests/test_index_gate.py
    monkeypatch.setattr("echo_api.repo_health.run", lambda *a, **k: Counter())  # доступы к репозиторию (#824)
    monkeypatch.setattr("echo_api.metric_days.run", lambda *a, **k: Counter())  # числа дня последними (#643)
    monkeypatch.setattr("echo_api.article_contribution.run", lambda *a, **k: Counter())  # вклад статей (#604)
    monkeypatch.setattr("echo_api.article_reading.run", lambda *a, **k: Counter())  # чтение статей (#858)
    monkeypatch.setattr("echo_api.post_results.run", lambda *a, **k: Counter())  # отклик постов (#1131)
    monkeypatch.setattr("echo_api.page_watch.run", lambda *a, **k: Counter())  # проверка страниц (1344)
    monkeypatch.setattr("echo_api.search_problems.run", lambda *a, **k: Counter())  # причины поиска (355)
    monkeypatch.setattr("echo_api.fresh_numbers.run", lambda *a, **k: Counter())  # оперативные числа (937)
    sent = []
    monkeypatch.setattr(token_health.alerts, "send", lambda m: sent.append(m) or True)
    return sent


def test_daily_entry_runs_metrika_then_webmaster_with_fair_shares_of_one_deadline(monkeypatch):
    sent = _patch_entry(monkeypatch)
    calls = []
    monkeypatch.setattr(google_metrics, "run", lambda f, g, a, deadline=None, hard_stop=None: calls.append(
        ("g", deadline, hard_stop)) or Counter(ok=1))
    monkeypatch.setattr(metrika_collect, "run", lambda f, g, a, deadline=None, hard_stop=None: calls.append(
        ("m", deadline, hard_stop)) or Counter(ok=1))
    monkeypatch.setattr(webmaster_collect, "run", lambda f, g, a, deadline=None, hard_stop=None: calls.append(
        ("w", deadline, hard_stop)) or Counter(clients=1))
    monkeypatch.setattr(token_health.time, "monotonic", lambda: 1000.0)
    assert token_health.main() == 0 and sent == []
    left, hard = token_health.METRICS_DEADLINE, 1000.0 + token_health.HARD_STOP
    # часы стоят: Google получает треть остатка, Метрика половину оставшегося, Вебмастер все до общего срока
    assert calls == [("g", 1000.0 + left / 3, hard), ("m", 1000.0 + left / 2, hard), ("w", 1000.0 + left, hard)]
    assert token_health.HARD_STOP < 30 * 60 and token_health.HARD_STOP > token_health.METRICS_DEADLINE


def test_collector_order_shifts_every_day_so_nobody_is_always_last(monkeypatch):
    _patch_entry(monkeypatch)
    order = []
    monkeypatch.setattr(google_metrics, "run", lambda *a, **k: order.append("g") or Counter())
    monkeypatch.setattr(metrika_collect, "run", lambda *a, **k: order.append("m") or Counter())
    monkeypatch.setattr(webmaster_collect, "run", lambda *a, **k: order.append("w") or Counter())
    seen = []
    for day in range(3):
        monkeypatch.setattr(token_health, "_day", lambda d=day: d)
        order.clear()
        assert token_health.main() == 0
        seen.append("".join(order))
    assert seen == ["gmw", "mwg", "wgm"] and {s[-1] for s in seen} == {"w", "g", "m"}  # последним бывает каждый


def test_late_token_check_leaves_each_collector_a_share_not_the_whole_remainder(monkeypatch):
    """Проверка токенов задержалась: остаток 6 минут делится на три, Вебмастер не получает «не дошел» у всех."""
    _patch_entry(monkeypatch)
    ticks = iter([0.0, 0.0, token_health.METRICS_DEADLINE - 360.0])  # вход службы, начало запуска; потом часы стоят
    last = [0.0]

    def clock():
        last[0] = next(ticks, last[0])
        return last[0]

    got = {}
    monkeypatch.setattr(token_health, "time", types.SimpleNamespace(monotonic=clock))  # считает только token_health
    monkeypatch.setattr(google_metrics, "run", lambda f, g, a, deadline=None, hard_stop=None: got.setdefault(
        "g", deadline) and Counter())
    monkeypatch.setattr(metrika_collect, "run", lambda f, g, a, deadline=None, hard_stop=None: got.setdefault(
        "m", deadline) and Counter())
    monkeypatch.setattr(webmaster_collect, "run", lambda f, g, a, deadline=None, hard_stop=None: got.setdefault(
        "w", deadline) and Counter())
    token_health.main()
    now = token_health.METRICS_DEADLINE - 360.0
    assert got["g"] == now + 120.0 and got["m"] == now + 180.0 and got["w"] == now + 360.0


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
    assert "g" not in ran


def test_metrika_run_stops_taking_clients_after_deadline(monkeypatch):
    seen = []
    monkeypatch.setattr(metrika_collect, "due_clients", lambda f: ["c1", "c2", "c3"])
    monkeypatch.setattr(metrika_collect, "collect_client",
                        lambda f, g, a, c, budget=None, notes=None: seen.append(c) or "ok")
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
    monkeypatch.setattr(webmaster_collect, "skipped", lambda db, slug=None: Counter())  # базы нет: отбор подменен
    monkeypatch.setattr(webmaster_collect, "ClientRun", FakeRun)
    monkeypatch.setattr(webmaster_collect.service_hold, "held_in", lambda *a, **k: False)  # базы нет
    counts = webmaster_collect.run(contextlib.nullcontext, None, None, deadline=0.0)
    assert seen == [] and counts["not_checked"] == 2 and webmaster_collect.failed(counts)
    counts = webmaster_collect.run(contextlib.nullcontext, None, None)
    assert seen == ["c1", "c2"] and counts["clients"] == 2 and not webmaster_collect.failed(counts)


# ---- Issue #523: оповещения о пределе времени и обрыве службы (решение 124) ----------------------------------------


def test_client_timeouts_are_reported_by_number_without_client_names(monkeypatch):
    sent = _patch_entry(monkeypatch)
    monkeypatch.setattr(metrika_collect, "run", lambda *a, **k: Counter(ok=2))
    monkeypatch.setattr(webmaster_collect, "run", lambda *a, **k: Counter(clients=3, client_timeout=2))
    assert token_health.main() == 1  # код возврата службы 1: сбой виден и в systemctl
    assert len(sent) == 1 and "Вебмастера" in sent[0]
    assert "предел 4 мин на клиента: 2" in sent[0] and "следующем запуске" in sent[0]


def test_google_client_timeout_and_unreached_clients_now_alert(monkeypatch):
    sent = _patch_entry(monkeypatch)
    monkeypatch.setattr(google_metrics, "run", lambda *a, **k: Counter(ok=1, client_timeout=1, not_collected=4))
    monkeypatch.setattr(metrika_collect, "run", lambda *a, **k: Counter())
    monkeypatch.setattr(webmaster_collect, "run", lambda *a, **k: Counter())
    assert token_health.main() == 1
    assert len(sent) == 1 and "Google" in sent[0] and "предел 4 мин" in sent[0]
    assert "до клиентов из-за общего срока: 4" in sent[0]


def test_metrika_unreached_clients_message_says_so(monkeypatch):
    sent = _patch_entry(monkeypatch)
    monkeypatch.setattr(metrika_collect, "run", lambda *a, **k: Counter(not_collected=3, error=1))
    monkeypatch.setattr(webmaster_collect, "run", lambda *a, **k: Counter())
    assert token_health.main() == 1 and len(sent) == 1
    assert "Метрики" in sent[0] and "до клиентов из-за общего срока: 3" in sent[0] and "сбой у клиентов: 1" in sent[0]


def _signalling_entry(monkeypatch):
    import os
    import signal

    sent = _patch_entry(monkeypatch)
    ran = []
    monkeypatch.setattr(metrika_collect, "run", lambda *a, **k: ran.append("m") or os.kill(os.getpid(), signal.SIGTERM))
    monkeypatch.setattr(webmaster_collect, "run", lambda *a, **k: ran.append("w") or Counter())
    return sent, ran


def test_sigterm_from_systemd_timeout_alerts_stops_and_restores_the_handler(monkeypatch):
    import signal

    sent, ran = _signalling_entry(monkeypatch)
    before = signal.getsignal(signal.SIGTERM)
    assert token_health.main() == 143
    assert ran == ["m"]  # Вебмастер после обрыва не запускается
    assert len(sent) == 1 and "прервана сигналом" in sent[0] and "30 мин" in sent[0]
    assert signal.getsignal(signal.SIGTERM) == before


def test_sigterm_is_not_swallowed_by_collector_exception_handlers(monkeypatch):
    """Сбор под `except Exception`: сигнал не должен превратиться в обычный сбой и продолжить прогон."""
    sent, ran = _signalling_entry(monkeypatch)
    assert token_health.main() == 143 and "Метрики" not in "".join(sent)


def test_second_sigterm_does_not_interrupt_the_alert(monkeypatch):
    import os
    import signal

    _patch_entry(monkeypatch)
    monkeypatch.setattr(metrika_collect, "run", lambda *a, **k: os.kill(os.getpid(), signal.SIGTERM))
    monkeypatch.setattr(webmaster_collect, "run", lambda *a, **k: Counter())
    seen = []

    def send(text):
        os.kill(os.getpid(), signal.SIGTERM)  # systemd повторяет сигнал: оповещение должно дойти до конца
        seen.append(text)
        return True

    monkeypatch.setattr(token_health.alerts, "send", send)
    assert token_health.main() == 143 and len(seen) == 1


def test_main_outside_main_thread_does_not_install_a_signal_handler(monkeypatch):
    import threading

    _patch_entry(monkeypatch)
    monkeypatch.setattr(metrika_collect, "run", lambda *a, **k: Counter())
    monkeypatch.setattr(webmaster_collect, "run", lambda *a, **k: Counter())
    out = []
    thread = threading.Thread(target=lambda: out.append(token_health.main()))
    thread.start()
    thread.join()
    assert out == [0]  # signal.signal в потоке бросил бы ValueError


def test_numbers_problem_text_has_only_counts():
    text = token_health._numbers_problem(Counter(client_timeout=2, not_checked=1, key_unavailable=1, error=3))
    assert "2" in text and "ключ шифрования недоступен" in text and "сбой у клиентов: 3" in text
    assert token_health._numbers_problem(Counter()) == "сбой у клиентов"


def test_google_run_that_did_not_reach_all_clients_alone_alerts(monkeypatch):
    """Раньше нехватка срока у Google молчала: сборщик, не дошедший до клиентов, это недособранные числа."""
    sent = _patch_entry(monkeypatch)
    monkeypatch.setattr(google_metrics, "run", lambda *a, **k: Counter(ok=1, not_collected=2))
    monkeypatch.setattr(metrika_collect, "run", lambda *a, **k: Counter())
    monkeypatch.setattr(webmaster_collect, "run", lambda *a, **k: Counter())
    assert token_health.main() == 1
    assert len(sent) == 1 and "Google" in sent[0] and "до клиентов из-за общего срока: 2" in sent[0]
    assert "предел" not in sent[0]  # причина названа верно: срок общий, а не предел клиента


def test_numbers_problem_counts_every_failing_outcome_of_metrika():
    text = token_health._numbers_problem(Counter(unreadable=1, bad_counter=2, bad_metric=1, bad_period=1, error=1))
    assert "сбой у клиентов: 6" in text and "предел" not in text
