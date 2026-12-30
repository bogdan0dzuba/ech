"""Приемка PR #427 (роль «сломай»), SHA c9881af: атаки на сборщик Метрики. Яндекс не вызывается.

Тесты фиксируют поведение; находки приемки, исправленные после нее, проверяют уже исправленное поведение."""
import json
import logging
import os
import threading
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from sqlalchemy import create_engine, select, text
from test_metrika_collect import World, collect, make_client, row  # общие подделки исполнителя

from echo_api import connections as conn_svc
from echo_api import lead_goals
from echo_api import metrika_collect as mc
from echo_api import site_health as sh
from echo_api.database import session_factory
from echo_api.models import Connection, SiteMetric, now
from echo_api.yandex_api import ApiError, YandexApi, _retry_after


@pytest.fixture
def world():
    return World()


def _api(answer):
    return YandexApi(request=lambda method, url, headers, body=None: answer)


def _advisory(conn):
    return conn.execute(text(
        "SELECT l.pid, a.state FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid "
        "WHERE l.locktype = 'advisory' AND l.classid = :ns AND l.granted "
        "AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database())"), {"ns": mc.LOCK_NS}).all()


# ---- подделка ответа Метрики ------------------------------------------------------------------------------------


def test_huge_numbers_in_totals_are_bad_response_not_overflow():
    """Было (низкая): целое больше float (10**400) роняло math.isfinite с OverflowError, а сумма целей с таким целым
    и float (10**400 + 5.0) тоже. Теперь число вне разумных границ это ApiError('bad_response')."""
    for bad in (10**400, -(10**400), 10**16, 1e300):
        with pytest.raises(ApiError) as e:
            _api((200, {"totals": [bad], "sampled": False})).metrika_totals(
                "T", 1, ["ym:s:visits"], date(2026, 12, 1), date(2026, 12, 7))
        assert e.value.code == "bad_response"


def test_huge_integer_with_float_goal_is_bad_response_not_our_error(db, gw, world):
    """Было: код 'error' (наша ошибка) и код выхода 1. Теперь непонятный ответ Метрики: bad_response, числа не
    пишутся, прежних нет."""
    a = make_client(db, 1, "TOKEN-A", 111, picked=[1, 2])
    world.add(111, "TOKEN-A", goals=[1, 2], visits=10, reaches={1: 10**400, 2: 5.0})
    counts = mc.run(session_factory(), gw, world.api())
    assert counts == Counter(bad_response=1) and not mc.failed(counts)
    assert row(db, a).status == "error" and row(db, a).error == "bad_response" and not row(db, a).data


@pytest.mark.parametrize("visits,outcome,code", [
    (-1, "bad_numbers", "bad_response"),
    (1.5, "bad_numbers", "bad_response"),
    (10**12 + 1, "bad_numbers", "bad_response"),
    ("5", "bad_response", "bad_response"),
    (float("nan"), "bad_response", "bad_response"),
    (float("inf"), "bad_response", "bad_response"),
    (True, "bad_response", "bad_response"),
    ({"x": 1}, "bad_response", "bad_response"),
    ([1], "bad_response", "bad_response"),
])
def test_garbage_numbers_keep_previous_numbers_and_date(db, gw, world, visits, outcome, code):
    a = make_client(db, 1, "TOKEN-A", 111)
    world.add(111, "TOKEN-A", goals=[1], visits=10, reaches={1: 2})
    assert collect(gw, world, a) == "ok"
    before = row(db, a)
    data, fetched = dict(before.data), before.fetched_at
    world.add(111, "TOKEN-A", goals=[1], visits=visits, reaches={1: 2})
    assert collect(gw, world, a) == outcome
    after = row(db, a)
    assert after.status == "error" and after.error == code
    assert after.data == data and after.fetched_at == fetched  # прежние числа и их дата остались


def test_float_integers_from_metrika_are_accepted_as_integers(db, gw, world):
    a = make_client(db, picked=[1, 2])
    world.add(111, "TOKEN-A", goals=[1, 2], visits=12.0, reaches={1: 3.0, 2: 4.0})
    assert collect(gw, world, a) == "ok" and row(db, a).data == {
        "visits": 12, "visits_no_robots": 12, "leads": 7, "leads_set": lead_goals.fingerprint([1, 2])}


def test_sum_of_goals_over_limit_is_not_written(db, gw, world):
    a = make_client(db, picked=[1, 2])
    world.add(111, "TOKEN-A", goals=[1, 2], visits=1, reaches={1: 6 * 10**11, 2: 6 * 10**11})
    assert collect(gw, world, a) == "bad_numbers" and row(db, a).error == "bad_response"


def test_negative_or_huge_goal_id_is_bad_response_without_partial_sum(db, gw, world):
    for bad in (-5, 0, 10**18, "1e3", "١٢"):
        api = _api((200, {"goals": [{"id": 1}, {"id": bad}]}))
        with pytest.raises(ApiError) as e:
            api.metrika_goals("T", 1)
        assert e.value.code == "bad_response"


def test_unexpected_keys_and_shapes_in_stat(db):
    api = _api((200, {"totals": [1, 2], "data": "x", "evil": {"token": "T"}, "sampled": False}))
    assert api.metrika_totals("T", 1, ["ym:s:visits", "ym:s:goal1reaches"], date(2026, 12, 1),
                              date(2026, 12, 7)) == {"values": [1, 2], "sampled": False}
    for body in ({"totals": [1], "data": []}, {"totals": None, "data": [{"metrics": [1]}, {"metrics": [2]}]},
                 {"data": None}, {}, {"totals": "1,2"}):
        with pytest.raises(ApiError) as e:
            _api((200, body)).metrika_totals("T", 1, ["ym:s:visits", "ym:s:goal1reaches"], date(2026, 12, 1),
                                             date(2026, 12, 7))
        assert e.value.code == "bad_response"


def test_sampled_only_boolean_true_counts():
    """Замечание: 'sampled' строкой или sample_share < 1 не считаются выборкой (Метрика отдает bool, не проверено)."""
    got = _api((200, {"totals": [5], "sampled": "true", "sample_share": 0.1})).metrika_totals(
        "T", 1, ["ym:s:visits"], date(2026, 12, 1), date(2026, 12, 7))
    assert got["sampled"] is False


def test_no_rows_is_error_not_no_data(db, gw, world):
    """Признано в PR: пустой data без totals дает None по всем числам, record отказывает no_numbers, кабинет
    показывает сбой bad_response, а не «нет данных»."""
    a = make_client(db)
    world.add(111, "TOKEN-A", goals=[1])
    world.fail[(111, "stat")] = (200, {"data": [], "sampled": False})
    assert collect(gw, world, a) == "bad_numbers"
    assert row(db, a).error == "bad_response" and not row(db, a).data


# ---- период и часовой пояс --------------------------------------------------------------------------------------


@pytest.mark.parametrize("moment,today", [
    (datetime(2026, 12, 15, 20, 59, 59, tzinfo=UTC), date(2026, 12, 15)),  # 23:59:59 МСК 15.12
    (datetime(2026, 12, 15, 21, 0, 0, tzinfo=UTC), date(2026, 12, 16)),  # 00:00 МСК 16.12
    (datetime(2026, 12, 31, 21, 30, tzinfo=UTC), date(2027, 1, 1)),  # переход года
    (datetime(2026, 3, 1, 0, 0, tzinfo=UTC), date(2026, 3, 1)),
])
def test_period_edges_moscow(moment, today):
    first, end = mc.period(moment)
    last = today - timedelta(days=mc.PERIOD_GAP_DAYS)
    assert end.date() == last and first.date() == last - timedelta(days=mc.PERIOD_DAYS - 1)
    assert first.utcoffset() == end.utcoffset() == timedelta(hours=3)
    assert (first.hour, first.minute, first.second) == (0, 0, 0) and (end.hour, end.minute, end.second) == (23, 59, 59)
    assert end < moment - timedelta(days=mc.PERIOD_GAP_DAYS - 1)  # последние дни до сегодняшнего не берем


def test_period_reaches_metrika_and_database_with_both_edges(db, gw, world):
    a = make_client(db)
    world.add(111, "TOKEN-A", goals=[1])
    assert collect(gw, world, a) == "ok"
    stat = [p for _, path, p in world.calls if path == "/stat/v1/data"][0]
    first, last = mc.period(now())
    assert stat["date1"] == first.date().isoformat() and stat["date2"] == last.date().isoformat()
    assert stat["accuracy"] == "full" and "ids" in stat
    r = row(db, a)
    assert r.period_from == first and r.period_to == last


# ---- блокировка -------------------------------------------------------------------------------------------------


def test_lock_is_session_level_idle_not_in_transaction_and_freed(db, gw, world):
    a = make_client(db)
    world.add(111, "TOKEN-A", goals=[1])
    entered, release = threading.Event(), threading.Event()
    world.gate = (entered, release)
    engine = session_factory().kw["bind"]
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("r", collect(gw, world, a)))
    t.start()
    assert entered.wait(10)
    with engine.connect() as probe:
        held = _advisory(probe)
        busy_tx = probe.execute(text(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid() "
            "AND state LIKE 'idle in transaction%'")).scalar()
    release.set()
    t.join(10)
    assert result["r"] == "ok"
    assert len(held) == 1 and held[0][1] == "idle"  # блокировка держится на соединении без транзакции
    assert busy_tx == 0  # во время запроса к Яндексу ни одна сессия не держит транзакцию
    with engine.connect() as probe:
        assert _advisory(probe) == []
    assert engine.pool.checkedout() == 0


def test_lock_freed_after_key_unavailable_and_unexpected_exception(db, gw, world, monkeypatch):
    a = make_client(db)
    world.add(111, "TOKEN-A", goals=[1])
    engine = session_factory().kw["bind"]
    monkeypatch.delenv("TOKEN_ENC_KEY")
    assert mc.run(session_factory(), gw, world.api()) == Counter(key_unavailable=1)
    with engine.connect() as probe:
        assert _advisory(probe) == []

    def boom(*args):
        raise MemoryError("x")  # не Exception-подкласс из списка: все равно через finally

    monkeypatch.setattr(mc, "_collect_locked", boom)
    with pytest.raises(MemoryError):
        mc.collect_client(session_factory(), gw, world.api(), a)
    with engine.connect() as probe:
        assert _advisory(probe) == []
    assert engine.pool.checkedout() == 0


def test_lock_from_other_process_engine_gives_busy(db, gw, world):
    a = make_client(db)
    world.add(111, "TOKEN-A", goals=[1])
    other = create_engine(os.environ["DATABASE_URL"])  # как второй процесс: свой пул и свои соединения
    try:
        with mc.source_lock(other, a, "goals") as got:
            assert got
            assert collect(gw, world, a) == "busy" and world.calls == []
    finally:
        other.dispose()
    assert collect(gw, world, a) == "ok"


def test_lock_backend_killed_mid_run_is_released_and_next_run_works(db, gw, world, caplog):
    a = make_client(db)
    world.add(111, "TOKEN-A", goals=[1])
    entered, release = threading.Event(), threading.Event()
    world.gate = (entered, release)
    engine = session_factory().kw["bind"]
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("r", collect(gw, world, a)))
    t.start()
    assert entered.wait(10)
    with engine.connect() as probe:
        pid = _advisory(probe)[0][0]
        probe.execute(text("SELECT pg_terminate_backend(:p)"), {"p": pid})
    release.set()
    t.join(10)
    world.gate = None
    assert result["r"] == "ok"  # запись чисел идет через сессию, обрыв соединения блокировки ее не трогает
    assert "не снята явно" in caplog.text
    assert collect(gw, world, a) == "ok"


def test_unlock_returning_false_closes_the_connection(db, gw, world, monkeypatch, caplog):
    """Блокировка не была удержана (unlock дал false): соединение закрывается, в журнале предупреждение."""
    a = make_client(db)
    world.add(111, "TOKEN-A", goals=[1])
    real = mc.text

    def other_key(sql):
        return real("SELECT pg_advisory_unlock(1, 2)") if "unlock" in sql else real(sql)  # чужой ключ: false

    monkeypatch.setattr(mc, "text", other_key)
    assert collect(gw, world, a) == "ok"
    assert "не была удержана" in caplog.text
    engine = session_factory().kw["bind"]
    assert engine.pool.checkedout() == 0
    with engine.connect() as probe:
        assert _advisory(probe) == []  # закрытое соединение блокировку отдало


def test_failed_unlock_on_live_connection_does_not_leak_lock_into_pool(db, gw, world, monkeypatch):
    """Было (низкая): если pg_advisory_unlock упал, а соединение живо, оно возвращалось в пул с блокировкой
    (ROLLBACK при возврате не снимает сессионную блокировку). Теперь соединение закрывается (invalidate)."""
    a = make_client(db)
    world.add(111, "TOKEN-A", goals=[1])
    real = mc.text

    def broken(sql):
        return real("SELECT pg_advisory_unlock(:a, :b, :a)") if "unlock" in sql else real(sql)

    monkeypatch.setattr(mc, "text", broken)
    assert collect(gw, world, a) == "ok"
    engine = session_factory().kw["bind"]
    assert engine.pool.checkedout() == 0
    with engine.connect() as probe:
        assert _advisory(probe) == []  # блокировки в пуле нет
    other = create_engine(os.environ["DATABASE_URL"])
    try:
        with mc.source_lock(other, a, "goals") as got:
            assert got  # «второй процесс» не видит занято
    finally:
        other.dispose()


# ---- изоляция клиентов и статус подключения ----------------------------------------------------------------------


def test_failing_client_does_not_touch_other_clients_row(db, gw, world):
    a = make_client(db, 1, "TOKEN-A", 111)
    b = make_client(db, 2, "TOKEN-B", 222)
    world.add(111, "TOKEN-A", goals=[1])
    world.add(222, "TOKEN-B", goals=[1], visits=7, reaches={1: 1})
    world.fail[(111, "*")] = (403, {})
    assert mc.run(session_factory(), gw, world.api()) == Counter(token_rejected=1, ok=1)
    assert db.execute(select(Connection.status).where(Connection.client_id == a)).scalar() == "active"  # 403 не меняет
    snap = {c.name: getattr(row(db, b), c.name) for c in SiteMetric.__table__.columns}
    world.fail.clear()
    world.fail[(222, "*")] = ApiError("unavailable")  # Метрика B «лежит», но прогон A ее не трогает
    assert collect(gw, world, a) == "ok"
    snap2 = {c.name: getattr(row(db, b), c.name) for c in SiteMetric.__table__.columns}
    assert snap2 == snap  # строка B не тронута прогоном A
    assert {t for t, _, p in world.calls if p.get("ids") == "222"} == {"TOKEN-B"}
    assert {t for t, path, _ in world.calls if "/111" in path or "/111/" in path} <= {"TOKEN-A"}


def test_collector_does_change_connection_status_on_scope_cut(db, gw, world):
    """Находка (документация, исправлена в решении 115 и docstring): обновление просроченного токена через
    connections.access меняет статус подключения: invalid_grant -> needs_action (тест исполнителя
    test_rejected_refresh_marks_needs_action...) и урезанные права -> needs_action/scopes_missing. Отказ API Метрики
    (401, 403) статус не меняет (test_failing_client_does_not_touch_other_clients_row)."""
    a = make_client(db, 1, "TOKEN-A", 111, expires=1)
    gw.scope = "login:info webmaster:hostinfo"  # Яндекс вернул токен без metrika:read
    world.add(111, "NEW-ACCESS-TOKEN", goals=[1])
    out = collect(gw, world, a)
    c = conn_svc.get(db, a)
    db.refresh(c)
    assert c.status == "needs_action" and c.reason == "scopes_missing"
    assert out == "ok"  # и при этом числа собраны и записаны свежим токеном после смены статуса


# ---- HTTP: 401/403/5xx/3xx, Retry-After --------------------------------------------------------------------------


class _H(BaseHTTPRequestHandler):
    def do_GET(self):
        code = int(self.path.strip("/").split("?")[0] or 200)
        self.send_response(code)
        if code in (301, 302, 307):
            self.send_header("Location", "http://127.0.0.2:1/steal")
        if code == 429:
            self.send_header("Retry-After", self.headers.get("X-RA", ""))
        self.end_headers()
        self.wfile.write(b'{"counter": {"id": 1}}' if code == 200 else b"{}")

    def log_message(self, *a):
        pass


@pytest.fixture
def srv():
    s = ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d" % s.server_port
    s.shutdown()
    s.server_close()


@pytest.mark.parametrize("code,expect", [(401, "token_rejected"), (403, "token_rejected"), (404, "not_found"),
                                         (400, "bad_response"), (302, "bad_response"), (307, "bad_response"),
                                         (500, "unavailable"), (503, "unavailable"), (429, "rate_limited")])
def test_real_http_statuses_through_metrika_read(srv, code, expect, monkeypatch):
    import echo_api.yandex_api as ya

    monkeypatch.setattr(ya, "METRIKA_COUNTER", srv + "/" + str(code) + "?c=%d")
    with pytest.raises(ApiError) as e:
        YandexApi().metrika_counter("T", 1)
    assert e.value.code == expect


@pytest.mark.parametrize("header,low,high", [
    ("-5", None, None), ("9" * 5000, None, None), ("1e3", None, None), ("Fri, 31 Dec 9999 23:59:59 GMT", 86400, 86400),
    ("Wed, 21 Oct 2015 07:28:00 GMT", 1, 1), ("Wed, 21 Oct 2015 07:28:00 -0000", None, None), (" 15 ", 15, 15),
    ("١٢", None, None),
])
def test_retry_after_header_edges(header, low, high):
    got = _retry_after(b"", header)
    assert (got is None) if low is None else (low <= got <= high)


def test_retry_after_is_not_waited_and_other_clients_continue(db, gw, world, monkeypatch):
    import time as _t

    slept = []
    monkeypatch.setattr(_t, "sleep", lambda s: slept.append(s))
    make_client(db, 1, "TOKEN-A", 111, picked=[1])
    make_client(db, 2, "TOKEN-B", 222, picked=[1])
    world.add(111, "TOKEN-A", goals=[1])
    world.add(222, "TOKEN-B", goals=[1])
    world.fail[(111, "goals")] = ApiError("rate_limited", 86400)
    assert mc.run(session_factory(), gw, world.api()) == Counter(rate_limited=1, ok=1) and slept == []


# ---- журналы, исключения, код выхода -----------------------------------------------------------------------------


def test_no_token_in_exception_chain_of_api_error(srv, monkeypatch):
    import echo_api.yandex_api as ya

    monkeypatch.setattr(ya, "METRIKA_COUNTER", srv + "/401?c=%d")
    with pytest.raises(ApiError) as e:
        YandexApi().metrika_counter("SECRET-XYZ", 1)
    chain, exc = [], e.value
    while exc is not None:
        chain.append(repr(exc) + str(getattr(exc, "headers", "")) + str(getattr(exc, "url", "")))
        exc = exc.__context__ or exc.__cause__
    assert "SECRET-XYZ" not in "".join(chain)


def test_main_without_encryption_key_exits_1_without_network(db, gw, world, monkeypatch, capsys):
    make_client(db, 1, "TOKEN-A", 111)
    monkeypatch.delenv("TOKEN_ENC_KEY")
    import echo_api.yandex_api as ya

    def no_net(*a, **k):
        raise AssertionError("сеть")

    monkeypatch.setattr(ya, "_http_call", no_net)
    monkeypatch.setattr(ya.YandexApi.__init__, "__defaults__", (ya._http_get, no_net))
    assert mc.main() == 1
    assert "key_unavailable=1" in capsys.readouterr().out


def test_our_bug_codes_from_api_raise_exit_code(db, gw, world):
    """Было: bad_counter (номер счетчика в базе вне диапазона) писался кодом 'error', но не поднимал код выхода 1.
    Теперь bad_counter, bad_metric и bad_period входят в FAIL_OUTCOMES."""
    a = make_client(db, 1, "TOKEN-A", 10**18)
    counts = mc.run(session_factory(), gw, world.api())
    assert counts == Counter(bad_counter=1) and row(db, a).error == "error" and mc.failed(counts)
    assert all(mc.failed(Counter({k: 1})) for k in ("bad_counter", "bad_metric", "bad_period"))
    assert not mc.failed(Counter(ok=3, rate_limited=1, bad_response=2, needs_action=1))


def test_mass_bad_response_exits_0(db, gw, world):
    """Известное ограничение (предохранитель по доле оставлен PR таймера и оповещений): смена формата Метрики у всех
    клиентов дает bad_response у всех, код выхода 0, оповещения нет."""
    for n in range(3):
        make_client(db, n + 1, "T%d" % n, 100 + n)
        world.add(100 + n, "T%d" % n, goals=[1])
        world.fail[(100 + n, "stat")] = (200, {"unexpected": True})
    counts = mc.run(session_factory(), gw, world.api())
    assert counts == Counter(bad_response=3)
    assert not (counts["key_unavailable"] or counts["error"] or counts["unreadable"] or counts["not_collected"])


def test_only_get_and_only_metrika_host(db, gw, world):
    seen = []
    api = world.api()
    real = api.request

    def spy(method, url, headers, body=None):
        seen.append((method, url.split("/")[2], body))
        return real(method, url, headers, body)

    api.request = spy
    a = make_client(db, picked=list(range(1, 20)))
    world.add(111, "TOKEN-A", goals=list(range(1, 46)))
    assert mc.collect_client(session_factory(), gw, api, a) == "ok"
    assert {m for m, _, _ in seen} == {"GET"} and {h for _, h, _ in seen} == {"api-metrika.yandex.net"}
    assert all(b is None for _, _, b in seen)
    # счетчик, цели, отчет (визиты и 19 целей одним запросом), визиты без роботов и два отчета по источнику визита
    # (Issue #613, #759: основа и со ссылающейся страницей, оба пустые, по одной странице), затем четыре отчета страниц
    # сайта (решение 872: 28 и 90 дней с прежними окнами; «с начала работы» без даты начала не читается) и отчет
    # просмотров за 28 дней (решение 1042); первый сбор страниц по дням (решение 1817): последняя неделя и шесть кусков
    # до 182 дней назад, по два отчета; окно для выводов за 90 дней, раз в месяц (решение 2160)
    assert len(seen) == 11 + 2 * 7 + 1


def test_logs_have_no_site_url_or_counter_name(db, gw, world, caplog):
    caplog.set_level(logging.DEBUG)
    a = make_client(db, 1, "TOKEN-A", 111, url="https://secret-site.example.ru")
    world.add(111, "TOKEN-A", goals=[1])
    world.fail[(111, "stat")] = (200, {"totals": [-1, 1]})
    collect(gw, world, a)
    world.fail[(111, "stat")] = ApiError("rate_limited", 30)
    collect(gw, world, a)
    assert "secret-site" not in caplog.text and "Счетчик" not in caplog.text
    assert json.dumps([r.getMessage() for r in caplog.records], ensure_ascii=False).count(str(a)) >= 2


def test_superseded_row_from_future_run_and_attempted_at_monotonic(db, gw, world):
    a = make_client(db)
    world.add(111, "TOKEN-A", goals=[1])
    assert collect(gw, world, a) == "ok"
    r = row(db, a)
    f1, t1, d1 = r.fetched_at, r.attempted_at, dict(r.data)
    world.fail[(111, "*")] = ApiError("unavailable")  # так _http_call отдает 5xx (проверено на живом HTTP выше)
    assert collect(gw, world, a) == "unavailable"
    r2 = row(db, a)
    t2 = r2.attempted_at
    assert t2 > f1 >= t1  # новый прогон начат после записи прежнего
    assert r2.fetched_at == f1 and r2.data == d1 and r2.error == "yandex_unavailable"
    world.fail.clear()
    assert collect(gw, world, a) == "ok"
    assert row(db, a).status == "ok" and row(db, a).attempted_at > t2
    assert db.execute(select(Connection.status).where(Connection.client_id == a)).scalar() == "active"
    assert sh.build(db, a)  # кабинет строится
