"""Общий проход сборщиков по клиентам (echo_api/collect_run.py, Issue #1352)."""
import logging
import re
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text

import echo_api
from echo_api import (
    article_contribution,
    article_results,
    crypto,
    fresh_numbers,
    metric_days,
    metrika_collect,
    pagespeed_collect,
    post_results,
    webmaster_collect,
)
from echo_api import connections as conns
from echo_api import yandex_oauth as y
from echo_api.collect_budget import Budget, ClientTimeout
from echo_api.collect_run import client_token, day_turn, each_client, run_lock
from echo_api.database import session_factory

log = logging.getLogger("echo_api.test_collect_run")
LATER = float("inf")


class Api:
    def __init__(self):
        self.forgotten = 0

    def forget_tokens(self):
        self.forgotten += 1


def test_failed_client_does_not_stop_the_rest(caplog):
    seen, counts, api = [], Counter(), Api()

    def collect(client_id):
        seen.append(client_id)
        if client_id == 1:
            raise ValueError("ключ клиента")

    each_client([1, 2, 3], LATER, counts, collect, log, "сбор: клиент %(client)s (%(error)s)", yandex=(None, api))
    assert seen == [1, 2, 3] and counts == Counter(client_failed=1)
    assert api.forgotten == 3  # токены забыты и после сбоя
    assert caplog.messages == ["сбор: клиент 1 (ValueError)"]  # текст исключения в журнал не попадает


def test_lost_key_stops_the_run(caplog):
    seen, counts, api = [], Counter(), Api()

    def collect(client_id):
        seen.append(client_id)
        raise crypto.KeyUnavailable("нет ключа")

    each_client([1, 2], LATER, counts, collect, log, "упал (%(error)s)", "ключ недоступен", (None, api))
    assert seen == [1] and counts == Counter(key_unavailable=1) and api.forgotten == 1
    assert caplog.messages == ["ключ недоступен"]


@pytest.mark.parametrize("size", [1, 2, 3, 6, 50, 500, 997])
@pytest.mark.parametrize("share", [.1, .3, .7])
def test_day_turn_reaches_everyone_soon(size, share):
    """Срока хватает только на долю клиентов: до каждого доходит за несколько таких долей, а не за месяцы."""
    ids, today, reach = list(range(size)), 740_000, max(1, int(size * share))
    waits = dict.fromkeys(ids, 0)
    worst = 0
    for day in range(today, today + 400):
        turn = day_turn(ids, day)
        assert sorted(turn) == ids
        for place, client in enumerate(turn):
            waits[client] = 0 if place < reach else waits[client] + 1
        worst = max(worst, *waits.values())
    assert worst <= 3 * size / reach
    assert len({day_turn(ids, day)[0] for day in range(today, today + size)}) == size
    assert day_turn([], today) == []


@pytest.mark.parametrize("module", [article_contribution, metric_days])
def test_collectors_without_attempt_time_take_the_queue_of_the_day(module, monkeypatch):
    @contextmanager
    def factory():
        yield SimpleNamespace(scalars=lambda query: [1, 1, 2, 3, 4, 5])

    first = set()
    for n in range(5):
        moment = datetime(2026, 12, 28, 12, tzinfo=UTC) + timedelta(days=n)
        monkeypatch.setattr(article_contribution, "now", lambda moment=moment: moment)
        monkeypatch.setattr(metric_days, "_today", lambda moment=moment: moment.date())
        turn = module.due_clients(factory)
        assert sorted(turn) == [1, 2, 3, 4, 5]
        first.add(turn[0])
    assert first == {1, 2, 3, 4, 5}


@pytest.mark.parametrize("module", [fresh_numbers, metrika_collect, pagespeed_collect, post_results, webmaster_collect])
def test_given_deadline_replaces_the_own_one(module, monkeypatch):
    """Суточный запуск дает сборщику его долю срока: свой короткий предел действует только без нее (Issue #633)."""
    seen = []

    def one(*args, **kwargs):
        seen.append(1)
        return "ok" if module is metrika_collect else Counter()

    monkeypatch.setattr(module, "RUN_DEADLINE", -1)  # свой срок уже вышел
    if module is webmaster_collect:
        monkeypatch.setattr(module, "eligible", lambda db, slug: [(uuid.uuid4(), "h", "https://a.example/")])
        monkeypatch.setattr(module, "ClientRun", lambda *a: SimpleNamespace(run=one))
    elif module is pagespeed_collect:
        monkeypatch.setattr(module, "eligible", lambda db, slug: [1])
        monkeypatch.setattr(module, "collect_one", one)
    else:
        monkeypatch.setattr(metric_days if module is fresh_numbers else module, "due_clients", lambda factory: [1])
        monkeypatch.setattr(module, "collect_client", one)
    arguments = () if module in (fresh_numbers, post_results) else (
        (object(),) if module is pagespeed_collect else (object(), object()))
    module.run(session_factory(), *arguments, deadline=time.monotonic() + 60)
    assert seen == [1]
    module.run(session_factory(), *arguments)
    assert seen == [1]


def test_no_new_clients_after_deadline():
    seen, counts = [], Counter()

    def collect(client_id):
        seen.append(client_id)
        time.sleep(0.05)

    each_client([1, 2, 3], time.monotonic() + 0.02, counts, collect, log, "упал (%(error)s)")
    assert seen == [1] and counts == Counter(not_collected=2)


def test_run_lock_lets_one_run_and_is_released_after_failure(db):
    factory = session_factory()
    with pytest.raises(RuntimeError), run_lock(factory, 1352) as first, run_lock(factory, 1352) as second:
        assert (first, second) == (True, False)
        with run_lock(factory, 1353) as other:
            assert other is True
        raise RuntimeError
    with run_lock(factory, 1352) as again:
        assert again is True


def test_run_lock_does_not_hold_a_transaction(db):
    """Проход идет долго: соединение замка не должно висеть в открытой транзакции."""
    with run_lock(session_factory(), 1352):
        state = db.scalar(text("SELECT a.state FROM pg_locks l JOIN pg_stat_activity a USING (pid) "
                               "WHERE l.locktype = 'advisory' AND l.objid = 1352 "
                               "AND a.datname = current_database()"))
    assert state == "idle"


def test_article_results_run_is_skipped_while_another_goes(db, monkeypatch):
    monkeypatch.setattr(article_results.go, "configured", lambda: True)
    monkeypatch.setattr(article_results, "each_client", lambda *a, **k: pytest.fail("второй запуск начал сбор"))
    with run_lock(session_factory(), article_results.LOCK_KEY):
        assert article_results.run(session_factory(), None, None) == Counter(busy=1)


class Base:
    """Сессия базы: помнит, сколько раз ее открыли и откатили."""

    def __init__(self):
        self.opened = self.rolled_back = 0

    def __call__(self):
        self.opened += 1
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def rollback(self):
        self.rolled_back += 1


def fake_connection(monkeypatch, status="active", enc="blob-1"):
    conn = SimpleNamespace(status=status, delegated_domain="site.example", access_token_enc=enc)
    monkeypatch.setattr(conns, "get", lambda db, client_id, provider: conn)
    monkeypatch.setattr(conns, "access", lambda db, c, gateway: ("token-1", "blob-1"))
    return conn


def test_token_is_taken_once_and_session_is_released(monkeypatch):
    fake_connection(monkeypatch)
    base, tokens = Base(), {}
    for _ in range(2):
        assert client_token(base, 1, conns.PROVIDER, None, tokens, Budget(60)) == "token-1"
    assert base.rolled_back == 1 and tokens == {conns.PROVIDER: ("token-1", "blob-1")}


@pytest.mark.parametrize("status", ["revoked", "action_required", None])
def test_inactive_connection_gives_no_token(monkeypatch, status):
    fake_connection(monkeypatch, status=status)
    if status is None:
        monkeypatch.setattr(conns, "get", lambda db, client_id, provider: None)
    with pytest.raises(y.OAuthError):
        client_token(Base(), 1, conns.PROVIDER, None, {}, Budget(60))


def test_no_token_request_after_client_time_is_over(monkeypatch):
    fake_connection(monkeypatch)
    base = Base()
    with pytest.raises(ClientTimeout):
        client_token(base, 1, conns.PROVIDER, None, {}, Budget(0))
    assert base.opened == 0


def test_rejected_token_is_refreshed_only_if_nobody_changed_it(monkeypatch):
    conn = fake_connection(monkeypatch)
    seen = []

    def refresh(db, c, gateway, due):
        seen.append(due(c))
        conn.access_token_enc = "blob-2"  # ключ сменил другой процесс
        seen.append(due(c))
        return "token-2", "blob-2"

    monkeypatch.setattr(conns, "refresh", refresh)
    tokens = {conns.PROVIDER: ("token-1", "blob-1")}
    assert client_token(Base(), 1, conns.PROVIDER, None, tokens, Budget(60), fresh=True) == "token-2"
    assert seen == [True, False] and tokens[conns.PROVIDER] == ("token-2", "blob-2")


def test_collectors_do_not_copy_the_loop():
    """Цикл с общим сроком пишется один раз. Остались сборщики со своими счетчиками исходов и проверка токенов."""
    copy = re.compile(r'for n, .+ in enumerate\((?:ids|todo)\):\n +if time\.monotonic\(\) >=? ')
    found = {p.name for p in Path(echo_api.__file__).parent.rglob("*.py") if copy.search(p.read_text(encoding="utf-8"))}
    assert found == {"collect_run.py", "metrika_collect.py", "token_health.py", "webmaster_collect.py"}, \
        "новый сборщик берет each_client, список только убывает"


@pytest.mark.parametrize("module", ["article_contribution", "article_reading", "fresh_numbers", "metric_days"])
def test_collectors_reading_yandex_forget_client_tokens(module):
    """Без последнего аргумента токены клиента остались бы в памяти до конца прохода."""
    code = (Path(echo_api.__file__).parent / f"{module}.py").read_text(encoding="utf-8")
    assert re.search(r"each_client\(ids, [^\n]+\n[^\n]+, yandex\)\n", code)
