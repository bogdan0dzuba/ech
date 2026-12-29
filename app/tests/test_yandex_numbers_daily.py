"""Суточный запуск сборщиков Яндекса из token_health (Issue #35, #36, решение 118): Метрика и Вебмастер после
проверки токенов, каждый под своим try, в общем сроке METRICS_DEADLINE (полосы идут рядом, внутри полосы срок делится
поровну, порядок сдвигается по дням: решение 124, Issue #633). Яндекс не вызывается."""
import contextlib
import os
import signal
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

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
    monkeypatch.setattr("echo_api.page_check.run", lambda *a, **k: Counter())  # своя проверка страниц (1768)
    monkeypatch.setattr("echo_api.fresh_numbers.run", lambda *a, **k: Counter())  # оперативные числа (937)
    sent = []
    monkeypatch.setattr(token_health.alerts, "send", lambda m: sent.append(m) or True)
    return sent


LANES = (("google", "articles", "pages"), ("metrika", "webmaster", "days", "fresh"),
         ("contribution", "reading", "posts"))
MODULES = {"google": "google_metrics", "articles": "article_results", "pages": "page_watch", "days": "metric_days",
           "metrika": "metrika_collect", "webmaster": "webmaster_collect", "fresh": "fresh_numbers",
           "contribution": "article_contribution", "reading": "article_reading", "posts": "post_results"}


def _watch(monkeypatch, step):
    """Все сборщики подменены: step(имя, deadline, hard_stop)."""
    monkeypatch.setenv("ECHO_FRESH_NUMBERS", "on")
    for name, module in MODULES.items():
        monkeypatch.setattr("echo_api.%s.run" % module, lambda *a, deadline=None, hard_stop=None, name=name, **k: step(
            name, deadline, hard_stop) or Counter())


def test_every_collector_gets_a_fair_share_of_its_own_lane(monkeypatch):
    """Часы стоят: первый в полосе получает равную долю, каждый следующий равную долю остатка, последний все."""
    sent = _patch_entry(monkeypatch)
    got = {}
    _watch(monkeypatch, lambda name, deadline, hard: got.update({name: (deadline, hard)}))
    monkeypatch.setattr(token_health.time, "monotonic", lambda: 1000.0)
    assert token_health.main() == 0 and sent == []
    for lane in LANES:
        assert [got[name] for name in lane] == [
            (1000.0 + token_health.METRICS_DEADLINE / (len(lane) - n), 1000.0 + token_health.HARD_STOP)
            for n in range(len(lane))]


def test_collector_order_shifts_every_day_so_nobody_is_always_last(monkeypatch):
    _patch_entry(monkeypatch)
    order = []
    _watch(monkeypatch, lambda name, *_: order.append(name))
    first, last = {lane: set() for lane in LANES}, {lane: set() for lane in LANES}
    for day in range(12):
        monkeypatch.setattr(token_health, "_day", lambda d=day: d)
        order.clear()
        assert token_health.main() == 0 and sorted(order) == sorted(MODULES)
        for lane in LANES:
            mine = [name for name in order if name in lane]
            first[lane].add(mine[0])
            last[lane].add(mine[-1])
            # по числам дня собирается недельный отчет, а он читает и собранное Вебмастером
            assert lane is not LANES[1] or mine[2:] == ["days", "fresh"]
    assert first[LANES[1]] == {"metrika", "webmaster"}
    assert all(last[lane] == set(lane) for lane in (LANES[0], LANES[2]))


def test_lanes_do_not_wait_for_each_other(monkeypatch):
    """Долгий вклад статей не держит ни числа сайта, ни проверку страниц: они кончаются, пока он идет."""
    _patch_entry(monkeypatch)
    done, rest = set(), threading.Event()

    def step(name, *_):
        if name == "contribution":
            assert rest.wait(10), "числа ждут вклад статей"
        done.add(name)
        if done >= {*LANES[0], *LANES[1]}:
            rest.set()

    _watch(monkeypatch, step)
    assert token_health.main() == 0 and done == set(MODULES)


def test_failed_lane_neither_cuts_the_others_nor_hides_new_search_problems(monkeypatch):
    """Приемка PR 1782: полоса со сбоем кончается первой, остальные доделывают свое, новые причины поиска смотрим."""
    _patch_entry(monkeypatch)
    done, looked, crashed = set(), [], threading.Event()

    def step(name, *_):
        assert threading.current_thread().daemon  # остановленная служба не ждет чужого ответа
        done.add(name)
        if name == "contribution":
            crashed.set()
            raise RuntimeError(SECRET)
        assert crashed.wait(10)
        time.sleep(.05)

    _watch(monkeypatch, step)
    monkeypatch.setattr(token_health, "_collect_speed", lambda *a: True)
    monkeypatch.setattr(token_health, "_search_problems", lambda *a: looked.append(set(done)) and False)
    assert token_health.main() == 1
    assert looked == [set(MODULES)]


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_crash_of_the_lane_itself_is_a_failure():
    def crash():
        raise RuntimeError("полоса упала")

    assert token_health._alongside(crash)() is True
    assert token_health._alongside(lambda: False)() is False


def test_late_token_check_leaves_each_collector_a_share_not_the_whole_remainder(monkeypatch):
    """Проверка токенов задержалась: остаток 6 минут делится внутри полосы, Вебмастер не получает «не дошел» у всех."""
    _patch_entry(monkeypatch)
    got = {}
    _watch(monkeypatch, lambda name, deadline, _: got.update({name: deadline}))
    monkeypatch.setattr(token_health.time, "monotonic", lambda: 1000.0)
    token_health._collect_numbers(lambda: None, 1000.0 - token_health.METRICS_DEADLINE + 360.0, Counter())
    assert [got[name] - 1000.0 for name in LANES[1]] == [90.0, 120.0, 180.0, 360.0]


def test_whole_release_is_loaded_before_the_long_collection(tmp_path):
    """Выкат может убрать каталог релиза, пока идет сбор: после начала запуска новых модулей echo_api не читаем."""
    code = ("import sys, echo_api.token_health as th; th._preload(); "
            "import pkgutil, echo_api; "
            "print([m.name for m in pkgutil.walk_packages(echo_api.__path__, 'echo_api.') "
            "if m.name not in sys.modules and not m.name.endswith(('.main', '.__main__'))])")
    done = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parents[1], capture_output=True, text=True,
                          check=False)
    assert done.returncode == 0 and done.stdout.strip() == "[]", done.stderr[-500:]


def test_broken_module_does_not_stop_the_token_check(monkeypatch, caplog):
    _patch_entry(monkeypatch)
    _watch(monkeypatch, lambda *_: None)

    def broken(name):
        raise ImportError(SECRET)

    monkeypatch.setattr(token_health, "importlib", SimpleNamespace(import_module=broken))
    assert token_health.main() == 0
    assert "не загружен заранее: ImportError" in caplog.text and SECRET not in caplog.text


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
    monkeypatch.setattr(webmaster_collect, "run", lambda *a, **k: Counter(clients=2, not_collected=1))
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
    monkeypatch.setattr("echo_api.collect_run.wait_db", lambda *a: False)  # базы нет
    counts = webmaster_collect.run(contextlib.nullcontext, None, None, deadline=0.0)
    assert seen == [] and counts["not_collected"] == 2 and webmaster_collect.failed(counts)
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


def _terminate(*args, **kwargs):
    """systemd останавливает службу посреди шага; шаг кончается, когда служба приняла сигнал."""
    os.kill(os.getpid(), signal.SIGTERM)
    assert token_health._stopping.wait(10)
    return Counter()


def _signalling_entry(monkeypatch):
    sent = _patch_entry(monkeypatch)
    ran = []
    monkeypatch.setattr(metrika_collect, "run", lambda *a, **k: ran.append("m") or _terminate())
    monkeypatch.setattr(webmaster_collect, "run", lambda *a, **k: ran.append("w") or Counter())
    return sent, ran


def test_sigterm_from_systemd_timeout_alerts_stops_and_restores_the_handler(monkeypatch):
    sent, ran = _signalling_entry(monkeypatch)
    before = signal.getsignal(signal.SIGTERM)
    assert token_health.main() == 143
    for thread in threading.enumerate():
        if thread.name == "alongside":
            thread.join(15)
    assert ran == ["m"]  # Вебмастер после обрыва не запускается, хотя полоса еще жива
    assert len(sent) == 1 and "прервана сигналом" in sent[0] and "вышел срок службы" in sent[0]
    assert signal.getsignal(signal.SIGTERM) == before


def test_sigterm_is_not_swallowed_by_collector_exception_handlers(monkeypatch):
    """Сбор под `except Exception`: сигнал не должен превратиться в обычный сбой и продолжить прогон."""
    sent, ran = _signalling_entry(monkeypatch)
    assert token_health.main() == 143 and "Метрики" not in "".join(sent)


def test_second_sigterm_does_not_interrupt_the_alert(monkeypatch):
    _patch_entry(monkeypatch)
    monkeypatch.setattr(metrika_collect, "run", _terminate)
    monkeypatch.setattr(webmaster_collect, "run", lambda *a, **k: Counter())
    seen = []

    def send(text):
        os.kill(os.getpid(), signal.SIGTERM)  # systemd повторяет сигнал: оповещение должно дойти до конца
        seen.append(text)
        return True

    monkeypatch.setattr(token_health.alerts, "send", send)
    assert token_health.main() == 143 and len(seen) == 1


def test_main_outside_main_thread_does_not_install_a_signal_handler(monkeypatch):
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
