"""Сбор Яндекс Метрики клиентов (Issue #35): чтение счетчика и целей, ежедневный сбор в site_metric.

Яндекс не вызывается: YandexApi получает поддельную функцию запроса (World), которая отвечает по счетчикам и
токенам-владельцам, как это делала бы Метрика (чужой токен получает 403)."""
import json
import logging
import threading
import uuid
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from helpers import ORIGIN, sign_in
from sqlalchemy import select

from echo_api import connections as conn_svc
from echo_api import crypto, metrika_collect
from echo_api import site_health as sh
from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.models import Client, Connection, Site, SiteMetric, now
from echo_api.yandex_api import ApiError, YandexApi, _http_call, _retry_after

H = {"Origin": ORIGIN}
FAR = 9999999999


class World:
    """Поддельная Метрика: счетчики с токеном-владельцем. calls: (токен, путь, параметры). fail: (счетчик, вид) ->
    (статус, тело) или исключение, которое надо поднять (вид: counter, goals, stat)."""

    def __init__(self):
        self.counters = {}
        self.calls = []
        self.fail = {}
        self.gate = None  # (event входа, event выхода): остановить запрос на время теста гонки

    def add(self, counter, token, goals=(), visits=100, reaches=None, sampled=False):
        self.counters[counter] = {"token": token, "goals": list(goals), "visits": visits, "sampled": sampled,
                                  "reaches": reaches if reaches is not None else {g: 1 for g in goals}}

    def request(self, method, url, headers, body=None):
        assert method == "GET" and body is None  # только чтение: ничего не создаем и не меняем
        token = headers["Authorization"].removeprefix("OAuth ")
        parts = urlsplit(url)
        params = {k: v[0] for k, v in parse_qs(parts.query).items()}
        self.calls.append((token, parts.path, params))
        if self.gate:
            self.gate[0].set()
            self.gate[1].wait(10)
        if parts.path.startswith("/stat/v1/data"):
            kind, cid = "stat", int(params["ids"])
        else:
            tail = parts.path.split("/counter/")[1].split("/")
            kind, cid = ("goals" if tail[1:] == ["goals"] else "counter"), int(tail[0])
        bad = self.fail.get((cid, kind)) or self.fail.get((cid, "*"))
        if isinstance(bad, Exception):
            raise bad
        if bad:
            return bad
        c = self.counters.get(cid)
        if c is None:
            return 404, {}
        if c["token"] != token:
            return 403, {}
        if kind == "counter":
            return 200, {"counter": {"id": cid, "name": "Счетчик", "site2": {"site": "example.ru"}}}
        if kind == "goals":
            return 200, {"goals": [{"id": g, "name": "g%d" % g, "type": "action"} for g in c["goals"]]}
        values = []
        for m in params["metrics"].split(","):
            values.append(c["visits"] if m == "ym:s:visits" else c["reaches"][int(m[len("ym:s:goal"):-len("reaches")])])
        return 200, {"query": {}, "data": [{"dimensions": [], "metrics": values}], "totals": values,
                     "sampled": c["sampled"]}

    def api(self):
        return YandexApi(request=self.request)

    def tokens_used(self):
        return {t for t, _, _ in self.calls}


@pytest.fixture
def world():
    return World()


def make_client(db, n=1, token="TOKEN-A", counter=111, expires=FAR, url=None, **site):
    c = Client(name="Клиент %d" % n, slug="m%d-%s" % (n, uuid.uuid4().hex[:6]))
    db.add(c)
    db.flush()
    if counter is not False:
        db.add(Site(client_id=c.id, url=url or "https://site%d.example.ru" % n, engine="wordpress",
                    metrika_counter_id=counter, **site))
    conn_svc.save_tokens(db, c.id, None, "uid-%d" % n, y.Tokens(token, "REFRESH-" + token, expires, None))
    db.commit()
    return c.id


def collect(gw, world, cid):
    return metrika_collect.collect_client(session_factory(), gw, world.api(), cid)


def row(db, cid) -> SiteMetric | None:
    db.expire_all()
    return db.get(SiteMetric, (cid, "goals"))


def view(db, cid):
    db.expire_all()
    return next(s for s in sh.build(db, cid)["sources"] if s["key"] == "goals")


def items(src):
    return {i["key"]: i["value"] for i in src["items"]}


# ---- клиент Яндекса: счетчик, цели, отчет ------------------------------------------------------------------------


def api_with(answer):
    seen = []

    def request(method, url, headers, body=None):
        seen.append((method, url, headers, body))
        return answer(url) if callable(answer) else answer

    return YandexApi(request=request), seen


def test_counter_and_goals_are_read_with_get_and_metrika_read_only():
    assert "metrika:write" not in y.SCOPES and "metrika:read" in y.SCOPES  # право на запись не запрашиваем
    api, seen = api_with((200, {"counter": {"id": 7, "name": "Мой", "site": "old.ru", "site2": {"site": "new.ru"},
                                            "owner_login": "secret-login"}}))
    assert api.metrika_counter("T", "7") == {"id": 7, "name": "Мой", "site": "new.ru"}  # логин владельца не уходит
    assert seen[0][0] == "GET" and seen[0][1].endswith("/management/v1/counter/7")
    assert seen[0][2] == {"Authorization": "OAuth T"} and seen[0][3] is None
    api, seen = api_with((200, {"goals": [{"id": 5, "name": "A", "type": "action", "conditions": [], "x": 1}]}))
    assert api.metrika_goals("T", 7) == [{"id": 5, "name": "A", "type": "action"}]
    assert seen[0][1].endswith("/management/v1/counter/7/goals")
    assert YandexApi(request=lambda *a: (200, {"goals": []})).metrika_goals("T", 7) == []


@pytest.mark.parametrize("status,code", [(401, "token_rejected"), (403, "token_rejected"), (404, "not_found"),
                                         (400, "bad_response"), (302, "bad_response")])
def test_metrika_http_statuses_map_to_codes(status, code):
    api, _ = api_with((status, {}))
    for call in (lambda: api.metrika_counter("T", 7), lambda: api.metrika_goals("T", 7),
                 lambda: api.metrika_totals("T", 7, ["ym:s:visits"], date(2026, 12, 1), date(2026, 12, 7))):
        with pytest.raises(ApiError) as e:
            call()
        assert e.value.code == code


@pytest.mark.parametrize("answer", [(200, {}), (200, {"counter": {"id": 8}}), (200, {"counter": {}}),
                                    (200, {"counter": "x"})])
def test_counter_with_other_id_or_garbage_is_bad_response(answer):
    with pytest.raises(ApiError) as e:
        api_with(answer)[0].metrika_counter("T", 7)
    assert e.value.code == "bad_response"


@pytest.mark.parametrize("answer", [(200, {}), (200, {"goals": "x"}), (200, {"goals": [{"name": "a"}]}),
                                    (200, {"goals": [{"id": "abc"}]}), (200, {"goals": [None]})])
def test_goals_without_list_or_ids_is_bad_response_not_empty(answer):
    with pytest.raises(ApiError) as e:
        api_with(answer)[0].metrika_goals("T", 7)
    assert e.value.code == "bad_response"


@pytest.mark.parametrize("bad", [0, -1, True, "7x", "", None, 10**18, 1.5])
def test_bad_counter_id_never_reaches_the_url(bad):
    api, seen = api_with((200, {}))
    with pytest.raises(ApiError) as e:
        api.metrika_counter("T", bad)
    assert e.value.code == "bad_counter" and not seen


def test_totals_url_and_parsing():
    api, seen = api_with((200, {"totals": [480.0, 9.0], "sampled": False}))
    got = api.metrika_totals("T", 7, ["ym:s:visits", "ym:s:goal5reaches"], date(2026, 12, 1), date(2026, 12, 7))
    assert got == {"values": [480.0, 9.0], "sampled": False}
    q = parse_qs(urlsplit(seen[0][1]).query)
    assert q == {"ids": ["7"], "metrics": ["ym:s:visits,ym:s:goal5reaches"], "date1": ["2026-12-01"],
                 "date2": ["2026-12-07"], "accuracy": ["full"]}
    assert urlsplit(seen[0][1]).path == "/stat/v1/data"


def test_totals_fallback_to_data_row_none_values_and_empty_rows():
    ok = {"data": [{"dimensions": [], "metrics": [3, None]}]}
    got = api_with((200, ok))[0].metrika_totals("T", 7, ["ym:s:visits", "ym:s:goal5reaches"], date(2026, 12, 1),
                                                date(2026, 12, 1))
    assert got["values"] == [3, None]  # None остается «нет данных», в ноль не превращается
    got = api_with((200, {"data": []}))[0].metrika_totals("T", 7, ["ym:s:visits"], date(2026, 12, 1), date(2026, 12, 1))
    assert got["values"] == [None]
    assert api_with((200, {"sampled": True, "totals": [1]}))[0].metrika_totals(
        "T", 7, ["ym:s:visits"], date(2026, 12, 1), date(2026, 12, 1))["sampled"] is True


@pytest.mark.parametrize("answer", [{}, {"totals": [1, 2]}, {"totals": ["1"]}, {"totals": [True]},
                                    {"totals": [float("inf")]}, {"data": [{"metrics": [1]}, {"metrics": [2]}]},
                                    {"data": "x"}])
def test_totals_garbage_is_bad_response(answer):
    with pytest.raises(ApiError) as e:
        api_with((200, answer))[0].metrika_totals("T", 7, ["ym:s:visits"], date(2026, 12, 1), date(2026, 12, 1))
    assert e.value.code == "bad_response"


@pytest.mark.parametrize("metrics,d1,d2,code", [
    (["ym:s:users"], date(2026, 12, 1), date(2026, 12, 2), "bad_metric"),
    (["ym:s:visits&x=1"], date(2026, 12, 1), date(2026, 12, 2), "bad_metric"),
    ([], date(2026, 12, 1), date(2026, 12, 2), "bad_metric"),
    (["ym:s:visits"] * 21, date(2026, 12, 1), date(2026, 12, 2), "bad_metric"),
    (["ym:s:visits"], datetime(2026, 12, 1), date(2026, 12, 2), "bad_period"),
    (["ym:s:visits"], "2026-12-01", date(2026, 12, 2), "bad_period"),
    (["ym:s:visits"], date(2026, 12, 3), date(2026, 12, 2), "bad_period"),
])
def test_totals_refuses_bad_input_without_request(metrics, d1, d2, code):
    api, seen = api_with((200, {"totals": [1]}))
    with pytest.raises(ApiError) as e:
        api.metrika_totals("T", 7, metrics, d1, d2)
    assert e.value.code == code and not seen


# ---- 429 и Retry-After: настоящий HTTP на локальном сервере ------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        retry = {"/sec": "37", "/date": (datetime.now(UTC) + timedelta(seconds=90)).strftime(
            "%a, %d %b %Y %H:%M:%S GMT"), "/junk": "soon", "/huge": "99999999", "/zero": "0"}.get(self.path)
        self.send_response(429)
        if retry is not None:
            self.send_header("Retry-After", retry)
        self.end_headers()
        self.wfile.write(json.dumps({"code": 429, "message": "Quota exceeded"}).encode())

    def log_message(self, *args):
        pass


@pytest.fixture
def local_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d" % server.server_port
    server.shutdown()
    server.server_close()


def test_429_reads_retry_after_header(local_server):
    def retry(path):
        with pytest.raises(ApiError) as e:
            _http_call("GET", local_server + path, {"Authorization": "OAuth T"})
        assert e.value.code == "rate_limited"
        return e.value.retry_after

    assert retry("/sec") == 37
    assert 80 <= retry("/date") <= 90
    assert retry("/junk") is None and retry("/none") is None  # заголовка нет или он не разобран: срок неизвестен
    assert retry("/huge") == 86400 and retry("/zero") == 1  # не меньше секунды и не больше суток


def test_retry_after_header_beats_body_and_body_is_fallback():
    body = json.dumps({"exceeded_until": (datetime.now(UTC) + timedelta(hours=1)).isoformat()}).encode()
    assert _retry_after(body, "12") == 12
    assert 3500 <= _retry_after(body) <= 3600 and 3500 <= _retry_after(body, "junk") <= 3600
    assert _retry_after(b"{}", None) is None


# ---- сбор: числа, период, здоровье сайта -------------------------------------------------------------------------


def test_collect_writes_visits_and_goal_reaches_with_both_period_edges(db, gw, world):
    cid = make_client(db)
    world.add(111, "TOKEN-A", goals=[5, 6, 7], visits=480, reaches={5: 4, 6: 3, 7: 2})
    before = now()
    assert collect(gw, world, cid) == "ok"
    r = row(db, cid)
    assert r.status == "ok" and r.data == {"visits": 480, "goal_reaches": 9} and r.subject == "111"
    first, last = metrika_collect.period(before)
    assert r.period_from == first and r.period_to == last and r.period_from < r.period_to
    assert (last - first).days == metrika_collect.PERIOD_DAYS - 1 and last < before  # день окончен, сегодня не берем
    assert before <= r.attempted_at <= r.fetched_at  # attempted_at: начало прогона, не конец
    stat = [c for c in world.calls if c[1].startswith("/stat")]
    assert len(stat) == 1
    assert (stat[0][2]["date1"], stat[0][2]["date2"]) == (first.date().isoformat(), last.date().isoformat())
    src = view(db, cid)
    assert src["status"] == "ok" and items(src) == {"visits": 480, "goal_reaches": 9}
    assert src["period"]["from"] and src["period"]["to"] and src["observed_at"]


def test_cabinet_shows_collected_numbers_over_http(web, db, gw, world):
    sign_in(web)
    cid = db.scalar(select(Connection.client_id))
    db.add(Site(client_id=cid, url="https://example.ru", engine="wordpress", metrika_counter_id=555))
    db.commit()
    world.add(555, "SECRET-ACCESS-TOKEN-123", goals=[1], visits=320, reaches={1: 12})  # токен из входа (helpers.TOKEN)
    assert collect(gw, world, cid) == "ok"
    body = web.get("/api/site/health").json()
    goals = next(s for s in body["sources"] if s["key"] == "goals")
    assert goals["status"] == "ok" and goals["origin"] == "Яндекс Метрика"
    assert {i["key"]: i["value"] for i in goals["items"]} == {"visits": 320, "goal_reaches": 12}
    assert goals["period"]["from"] < goals["period"]["to"]


def test_no_goals_means_no_data_not_zero(db, gw, world):
    cid = make_client(db)
    world.add(111, "TOKEN-A", goals=[], visits=50)
    assert collect(gw, world, cid) == "ok"
    assert row(db, cid).data == {"visits": 50, "goal_reaches": None}
    assert items(view(db, cid)) == {"visits": 50, "goal_reaches": None}  # кабинет пишет «нет данных»
    assert len([c for c in world.calls if c[1].startswith("/stat")]) == 1


def test_repeated_goal_id_is_not_counted_twice(db, gw, world):
    cid = make_client(db)
    world.add(111, "TOKEN-A", goals=[5, 5, 6], visits=10, reaches={5: 4, 6: 3})
    assert collect(gw, world, cid) == "ok"
    assert row(db, cid).data == {"visits": 10, "goal_reaches": 7}
    assert world.calls[-1][2]["metrics"] == "ym:s:visits,ym:s:goal5reaches,ym:s:goal6reaches"


def test_too_many_goals_are_not_summed_partially(db, gw, world):
    cid = make_client(db)
    world.add(111, "TOKEN-A", goals=list(range(1, metrika_collect.MAX_GOALS + 2)), visits=50)
    assert collect(gw, world, cid) == "ok"
    assert row(db, cid).data == {"visits": 50, "goal_reaches": None}


def test_many_goals_go_in_batches_of_twenty_and_sum_all(db, gw, world):
    cid = make_client(db)
    goals = list(range(1, 46))  # 45 целей + визиты = 46 показателей: три запроса (20 + 20 + 6)
    world.add(111, "TOKEN-A", goals=goals, visits=1000, reaches={g: g for g in goals})
    assert collect(gw, world, cid) == "ok"
    stat = [c for c in world.calls if c[1].startswith("/stat")]
    assert [len(c[2]["metrics"].split(",")) for c in stat] == [20, 20, 6]
    assert row(db, cid).data == {"visits": 1000, "goal_reaches": sum(goals)}


def test_zero_visits_from_metrika_is_a_real_zero_but_missing_numbers_are_not(db, gw, world):
    cid = make_client(db)
    world.add(111, "TOKEN-A", goals=[1], visits=0, reaches={1: 0})
    assert collect(gw, world, cid) == "ok" and row(db, cid).data == {"visits": 0, "goal_reaches": 0}
    other = make_client(db, 2, "TOKEN-B", 222)
    world.add(222, "TOKEN-B", goals=[1])
    world.fail[(222, "stat")] = (200, {"data": []})  # Метрика строк не дала: чисел нет совсем
    assert collect(gw, world, other) == "bad_numbers"
    r = row(db, other)
    assert r.status == "error" and r.error == "bad_response" and not r.data


def test_sampled_numbers_are_not_presented_as_exact(db, gw, world):
    cid = make_client(db)
    world.add(111, "TOKEN-A", goals=[1], sampled=True)
    assert collect(gw, world, cid) == "bad_response"
    r = row(db, cid)
    assert r.status == "error" and r.error == "bad_response" and not r.data
    assert view(db, cid)["status"] == "error" and view(db, cid)["items"] == []


# ---- сбои Яндекса: прежние числа остаются, ноль не появляется ----------------------------------------------------


@pytest.mark.parametrize("failure,outcome,code", [
    ((401, {}), "token_rejected", "token_rejected"),
    ((403, {}), "token_rejected", "token_rejected"),
    ((404, {}), "not_found", "not_found"),
    ((400, {}), "bad_response", "bad_response"),
    (ApiError("unavailable"), "unavailable", "yandex_unavailable"),
    (ApiError("rate_limited", 30), "rate_limited", "rate_limited"),
])
@pytest.mark.parametrize("kind", ["counter", "goals", "stat"])
def test_failure_keeps_previous_numbers_and_date(db, gw, world, failure, outcome, code, kind):
    cid = make_client(db)
    world.add(111, "TOKEN-A", goals=[1], visits=77, reaches={1: 5})
    assert collect(gw, world, cid) == "ok"
    fetched = row(db, cid).fetched_at
    world.fail[(111, kind)] = failure
    assert collect(gw, world, cid) == outcome
    r = row(db, cid)
    assert r.status == "error" and r.error == code and r.data == {"visits": 77, "goal_reaches": 5}
    assert r.fetched_at == fetched and r.attempted_at > fetched  # дата данных прежняя, попытка новая
    src = view(db, cid)
    assert src["status"] == "error" and src["reason"] == code and items(src) == {"visits": 77, "goal_reaches": 5}


def test_failure_without_previous_numbers_shows_no_data_and_no_zero(db, gw, world):
    cid = make_client(db)
    world.add(111, "TOKEN-A", goals=[1])
    world.fail[(111, "*")] = (403, {})
    assert collect(gw, world, cid) == "token_rejected"
    src = view(db, cid)
    assert src["status"] == "error" and src["items"] == [] and src["observed_at"] is None


def test_rate_limit_skips_client_without_retry_and_does_not_block_others(db, gw, world):
    a = make_client(db, 1, "TOKEN-A", 111)
    b = make_client(db, 2, "TOKEN-B", 222)
    world.add(111, "TOKEN-A", goals=[1])
    world.add(222, "TOKEN-B", goals=[1], visits=9, reaches={1: 2})
    world.fail[(111, "*")] = ApiError("rate_limited", 120)
    counts = metrika_collect.run(session_factory(), gw, world.api())
    assert counts == Counter(rate_limited=1, ok=1)
    assert len([c for c in world.calls if c[0] == "TOKEN-A"]) == 1  # после 429 повторов и ожидания нет
    assert row(db, a).error == "rate_limited" and row(db, b).data == {"visits": 9, "goal_reaches": 2}
    assert conn_svc.get(db, a).status == "active"  # статус подключения сбором не меняется


# ---- изоляция клиентов и токены ----------------------------------------------------------------------------------


def test_clients_are_isolated_each_uses_own_token_counter_and_row(db, gw, world):
    a = make_client(db, 1, "TOKEN-A", 111)
    b = make_client(db, 2, "TOKEN-B", 222)
    world.add(111, "TOKEN-A", goals=[1], visits=10, reaches={1: 1})
    world.add(222, "TOKEN-B", goals=[2, 3], visits=20, reaches={2: 4, 3: 5})
    counts = metrika_collect.run(session_factory(), gw, world.api())
    assert counts == Counter(ok=2)
    owner = {"TOKEN-A": "111", "TOKEN-B": "222"}
    for token, path, params in world.calls:  # каждый токен ходил только к счетчику своего клиента
        assert (params.get("ids") or path.split("/counter/")[1].split("/")[0]) == owner[token]
    assert row(db, a).data == {"visits": 10, "goal_reaches": 1} and row(db, b).data == {"visits": 20, "goal_reaches": 9}
    assert {r.client_id: r.subject for r in db.scalars(select(SiteMetric))} == {a: "111", b: "222"}
    assert world.tokens_used() == {"TOKEN-A", "TOKEN-B"}  # ни одного чужого или общего токена (World дал бы 403)
    assert items(view(db, a)) == {"visits": 10, "goal_reaches": 1}


def test_token_comes_only_from_the_clients_connection_and_is_refreshed_there(db, gw, world):
    cid = make_client(db, 1, "TOKEN-OLD", 111, expires=1)  # просрочен: обновление через шлюз клиента
    world.add(111, "NEW-ACCESS-TOKEN", goals=[1])  # шлюз выдает NEW-ACCESS-TOKEN
    assert collect(gw, world, cid) == "ok" and gw.refreshed == 1
    assert world.tokens_used() == {"NEW-ACCESS-TOKEN"}
    c = conn_svc.get(db, cid)
    assert crypto.decrypt(c.access_token_enc, cid, "yandex", "access") == "NEW-ACCESS-TOKEN"


def test_other_clients_counter_is_refused_by_metrika_and_recorded_as_rejected(db, gw, world):
    a = make_client(db, 1, "TOKEN-A", 222)  # клиент A выбрал счетчик клиента B
    world.add(222, "TOKEN-B", goals=[1])
    assert collect(gw, world, a) == "token_rejected"
    assert row(db, a).error == "token_rejected" and not row(db, a).data


def test_nothing_is_called_without_counter_connection_or_with_needs_action(db, gw, world):
    no_site = make_client(db, 1, counter=False)
    no_counter = make_client(db, 2, counter=None)
    revoked = make_client(db, 3, "TOKEN-R", 333)
    conn_svc.revoke(db, revoked)
    action = make_client(db, 4, "TOKEN-N", 444)
    db.execute(Connection.__table__.update().where(Connection.client_id == action).values(
        status="needs_action", reason="scopes_missing"))
    db.commit()
    world.add(333, "TOKEN-R")
    world.add(444, "TOKEN-N")
    assert metrika_collect.due_clients(session_factory()) == []
    assert collect(gw, world, no_site) == "no_counter" and collect(gw, world, no_counter) == "no_counter"
    assert collect(gw, world, revoked) == "not_connected" and collect(gw, world, action) == "needs_action"
    assert world.calls == [] and db.scalar(select(SiteMetric.client_id).limit(1)) is None


def test_rejected_refresh_marks_needs_action_through_connections_and_calls_nothing(db, gw, world):
    cid = make_client(db, 1, "TOKEN-OLD", 111, expires=1)

    def refuse(refresh):
        raise y.OAuthRejected("invalid_grant")

    gw.refresh = refuse
    world.add(111, "TOKEN-OLD", goals=[1])
    assert collect(gw, world, cid) == "needs_action"
    assert conn_svc.get(db, cid).status == "needs_action" and world.calls == []


def test_unreadable_token_is_recorded_and_missing_key_stops_the_run(db, gw, world, monkeypatch):
    a = make_client(db, 1, "TOKEN-A", 111)
    make_client(db, 2, "TOKEN-B", 222)
    world.add(111, "TOKEN-A")
    monkeypatch.setenv("TOKEN_ENC_KEY", "B" * 43)  # другой ключ: токен не расшифровывается
    assert collect(gw, world, a) == "unreadable" and row(db, a).error == "error" and world.calls == []
    monkeypatch.delenv("TOKEN_ENC_KEY")
    counts = metrika_collect.run(session_factory(), gw, world.api())
    assert counts == Counter(key_unavailable=1) and world.calls == []


def test_unexpected_error_of_one_client_does_not_stop_the_others(db, gw, world):
    a = make_client(db, 1, "TOKEN-A", 111)
    b = make_client(db, 2, "TOKEN-B", 222)
    world.add(111, "TOKEN-A", goals=[1])
    world.add(222, "TOKEN-B", goals=[1], visits=3, reaches={1: 1})
    world.fail[(111, "*")] = RuntimeError("наша ошибка")
    counts = metrika_collect.run(session_factory(), gw, world.api())
    assert counts == Counter(error=1, ok=1)
    assert row(db, a).status == "error" and row(db, a).error == "error"
    assert row(db, b).data == {"visits": 3, "goal_reaches": 1}


def test_failure_of_goals_source_does_not_touch_other_sources(db, gw, world):
    cid = make_client(db)
    world.add(111, "TOKEN-A", goals=[1])
    assert sh.record(db, cid, "indexing", "x", {"articles_published": 3}, fetched_at=now())
    world.fail[(111, "*")] = (403, {})
    collect(gw, world, cid)
    assert db.get(SiteMetric, (cid, "indexing")).status == "ok"  # чужой источник не тронут
    keys = {s["key"]: s["status"] for s in sh.build(db, cid)["sources"]}
    assert keys["goals"] == "error" and keys["search"] == "no_data" and keys["speed"] == "no_data"


# ---- блокировка и порядок записи ---------------------------------------------------------------------------------


def test_lock_blocks_second_run_of_same_client_and_source_only(db, gw, world):
    a = make_client(db, 1, "TOKEN-A", 111)
    b = make_client(db, 2, "TOKEN-B", 222)
    world.add(111, "TOKEN-A", goals=[1])
    world.add(222, "TOKEN-B", goals=[1])
    engine = session_factory().kw["bind"]
    with metrika_collect.source_lock(engine, a, "goals") as got:
        assert got
        assert collect(gw, world, a) == "busy" and world.calls == []  # тот же клиент и источник: пропуск
        assert collect(gw, world, b) == "ok"  # другой клиент не задет
        with metrika_collect.source_lock(engine, a, "search") as other:
            assert other  # другой источник того же клиента не задет
    assert collect(gw, world, a) == "ok"  # блокировка снята


def test_two_concurrent_runs_of_one_client_do_not_overlap(db, gw, world):
    a = make_client(db)
    world.add(111, "TOKEN-A", goals=[1])
    entered, release = threading.Event(), threading.Event()
    world.gate = (entered, release)
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("first", collect(gw, world, a)))
    t.start()
    assert entered.wait(10)  # первый прогон внутри запроса к Метрике, блокировка держится
    second = collect(gw, world, a)
    release.set()
    t.join(10)
    assert second == "busy" and result["first"] == "ok"
    assert len([c for c in world.calls if c[1].startswith("/management/v1/counter/111") and "goals" not in c[1]]) == 1


def test_lock_released_after_exception(db, gw, world):
    a = make_client(db)
    engine = session_factory().kw["bind"]
    with pytest.raises(RuntimeError), metrika_collect.source_lock(engine, a, "goals"):
        raise RuntimeError("x")
    with metrika_collect.source_lock(engine, a, "goals") as got:
        assert got


def test_record_gets_attempted_at_and_session_is_committed(db, gw, world, monkeypatch):
    cid = make_client(db)
    world.add(111, "TOKEN-A", goals=[1])
    seen = {}
    real = sh.record

    def spy(session, *args, **kw):
        seen.update(kw)
        seen["before"] = now()
        return real(session, *args, **kw)

    monkeypatch.setattr(sh, "record", spy)
    assert collect(gw, world, cid) == "ok"
    assert seen["attempted_at"] is not None and seen["attempted_at"] <= seen["fetched_at"] <= seen["before"]
    with session_factory()() as other:  # другая сессия видит запись: commit сделан
        assert other.get(SiteMetric, (cid, "goals")).status == "ok"


def test_older_run_does_not_overwrite_a_newer_row(db, gw, world, monkeypatch):
    cid = make_client(db)
    world.add(111, "TOKEN-A", goals=[1], visits=1, reaches={1: 1})
    future = now() + timedelta(seconds=60)
    sh.record(db, cid, "goals", "111", {"visits": 999, "goal_reaches": 9}, now() - timedelta(days=7),
              now() - timedelta(days=1), fetched_at=future - timedelta(seconds=1), attempted_at=future - timedelta(
                  seconds=2))
    assert collect(gw, world, cid) == "superseded"
    assert row(db, cid).data == {"visits": 999, "goal_reaches": 9}
    world.fail[(111, "*")] = (403, {})
    assert collect(gw, world, cid) == "token_rejected"  # запись сбоя тоже старее: отброшена, строка не затерта
    assert row(db, cid).status == "ok"


# ---- токены не в журналах и не в базе ----------------------------------------------------------------------------


def test_tokens_never_reach_logs_output_or_database(db, gw, world, caplog, capsys):
    secret = "SECRET-TOKEN-ZZZ-9981"
    a = make_client(db, 1, secret, 111)
    b = make_client(db, 2, secret + "B", 222)
    world.add(111, secret, goals=[1])
    world.add(222, secret + "B", goals=[1])
    world.fail[(222, "stat")] = ApiError("rate_limited", 5)
    caplog.set_level(logging.DEBUG)
    metrika_collect.run(session_factory(), gw, world.api())
    world.fail[(111, "*")] = RuntimeError("Authorization: OAuth " + secret)  # текст исключения в журнал не попадает
    metrika_collect.run(session_factory(), gw, world.api())
    out = capsys.readouterr()
    logs = caplog.text + out.out + out.err
    assert secret not in logs and "REFRESH-" not in logs and "Authorization" not in logs
    for r in db.scalars(select(SiteMetric)):
        assert secret not in json.dumps([r.data, r.error, r.subject], default=str)
    assert {a, b} == {r.client_id for r in db.scalars(select(SiteMetric))}


def test_main_exit_code_and_summary(db, monkeypatch, capsys):
    monkeypatch.setattr(metrika_collect, "run", lambda *a: Counter(ok=2, rate_limited=1))
    assert metrika_collect.main() == 0 and "ok=2, rate_limited=1" in capsys.readouterr().out
    monkeypatch.setattr(metrika_collect, "run", lambda *a: Counter(error=1))
    assert metrika_collect.main() == 1
    monkeypatch.setattr(metrika_collect, "run", lambda *a: Counter(key_unavailable=1))
    assert metrika_collect.main() == 1
    monkeypatch.setattr(metrika_collect, "run", lambda *a: Counter(unreadable=3))
    assert metrika_collect.main() == 1  # ключ шифрования не подходит ко всем токенам
    monkeypatch.setattr(metrika_collect, "run", lambda *a: Counter())
    assert metrika_collect.main() == 0 and "клиентов нет" in capsys.readouterr().out


def test_period_window_is_pinned_to_28_days_with_3_day_gap():
    """Окно закреплено числами раздела 7 SEO-INTEGRATIONS (28 суток, отступ 3), а не константами модуля."""
    first, last = metrika_collect.period(datetime(2026, 12, 15, 9, 0, tzinfo=UTC))
    assert first.isoformat() == "2026-11-15T00:00:00+03:00"
    assert last.isoformat() == "2026-12-12T23:59:59+03:00"


# ---- Issue #523: предел времени на клиента (решение 119) ----------------------------------------------------------


class SlowClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def slow_world(world, clock, seconds):
    """Каждый запрос к Метрике «занимает» seconds по часам теста."""
    real = world.request

    def request(*a, **k):
        clock.t += seconds
        return real(*a, **k)

    world.request = request


def test_client_with_many_goals_stops_between_reports_at_the_limit_and_keeps_old_numbers(db, gw, world):
    from echo_api import collect_budget as cb

    cid = make_client(db)
    world.add(111, "TOKEN-A", goals=range(1, 46), visits=100)  # 46 показателей: три отчета по 20
    assert collect(gw, world, cid) == "ok"
    good = row(db, cid)
    keep = (dict(good.data), good.fetched_at)
    world.calls.clear()
    clock = SlowClock()
    slow_world(world, clock, 100)
    out = metrika_collect.collect_client(session_factory(), gw, world.api(), cid, cb.Budget(240, clock=clock))
    assert out == "client_timeout"
    after = row(db, cid)
    assert (after.status, after.error) == ("error", "timeout") and (dict(after.data), after.fetched_at) == keep
    assert len(world.calls) == 3  # счетчик, цели и один отчет; второй и третий отчеты не начаты
    assert view(db, cid)["status"] == "error" and view(db, cid)["reason"] == "timeout"


def test_run_gives_every_client_its_own_limit_and_keeps_going(db, gw, world, monkeypatch):
    from echo_api import collect_budget as cb

    a, b = make_client(db, 1, "TOKEN-A", 111), make_client(db, 2, "TOKEN-B", 222)
    world.add(111, "TOKEN-A", goals=range(1, 46))
    world.add(222, "TOKEN-B", goals=[1])
    clock = SlowClock()
    monkeypatch.setattr(metrika_collect, "Budget",
                        lambda limit, hard_stop=None: cb.Budget(limit, hard_stop, clock=clock))
    real = world.request

    def request(method, url, headers, body=None):
        if "TOKEN-A" in headers["Authorization"]:
            clock.t += 100  # у первого клиента запросы медленные, у второго мгновенные
        return real(method, url, headers, body)

    world.request = request
    counts = metrika_collect.run(session_factory(), gw, world.api())
    assert counts["client_timeout"] == 1 and counts["ok"] == 1 and metrika_collect.failed(counts)
    assert {row(db, a).error, row(db, b).error} == {"timeout", None}
    assert row(db, b).status == "ok"


def test_run_with_service_deadline_passed_starts_no_requests(db, gw, world):
    import time

    cid = make_client(db)
    world.add(111, "TOKEN-A", goals=[1])
    counts = metrika_collect.run(session_factory(), gw, world.api(), hard_stop=time.monotonic() - 1)
    assert counts["client_timeout"] == 1 and world.calls == [] and metrika_collect.failed(counts)
    assert row(db, cid).error == "timeout"  # у клиента виден сбой «не уложились», а не молчание
