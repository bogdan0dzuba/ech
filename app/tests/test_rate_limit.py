"""Ограничитель запросов по адресу и приоритет вошедших (остаток A2-02, Issue #715, решение 737). Слой
echo_api/source_limit.py: ступени и лимиты, источник (IPv4, сеть IPv6 /64, нет адреса), окно, вытеснение, набор
проверенных сессий (не выдуманный cookie), /health и lifespan вне счета, 429 до чтения тела, ничего лишнего в журнале;
приложение целиком: набор заполняет проверка сессии по базе и очищают выход и отключение."""
import asyncio
import json
import logging
import time
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import update

from echo_api import source_limit as sl
from echo_api.main import app
from echo_api.models import AppUser
from echo_api.source_limit import Counters, RateLimit, Sessions, session_cookie, source_key


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Echo:
    """Приложение за слоем: считает вызовы, читает тело до конца и отвечает 200."""

    def __init__(self):
        self.calls = 0

    async def __call__(self, scope, receive, send):
        self.calls += 1
        while True:
            message = await receive()
            if message["type"] != "http.request" or not message.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


def scope(method="GET", path="/api/me", ip="203.0.113.1", cookie=None, type_="http"):
    headers = [(b"cookie", b"echo_session=" + cookie.encode())] if cookie else []
    return {"type": type_, "method": method, "path": path, "headers": headers, "client": (ip, 5000) if ip else None}


def fire(layer, sc, chunks=((b"", False),)):
    sent, pulled = [], [0]
    queue = list(chunks)

    async def receive():
        pulled[0] += 1
        body, more = queue.pop(0)
        return {"type": "http.request", "body": body, "more_body": more}

    async def send(message):
        sent.append(message)

    asyncio.run(asyncio.wait_for(layer(sc, receive, send), 5))
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], body, dict(start["headers"]), pulled[0]


def make(limits=(3, 5, 7), clock=None, **kw):
    clock = clock or Clock()
    app_ = Echo()
    layer = RateLimit(app_, counters=Counters(clock=clock, **kw), limits=limits, clock=clock)
    return layer, app_, clock


@pytest.fixture(autouse=True)
def fresh():
    sl.sessions.clear()
    yield
    sl.sessions.clear()


# ------------------------------------------------------------------ источник

@pytest.mark.parametrize("ip,expected", [
    ("203.0.113.9", "203.0.113.9"),
    ("::ffff:203.0.113.9", "203.0.113.9"),  # IPv4 в записи IPv6 это IPv4-адрес, а не сеть
    ("2001:db8:1:2::1", "2001:db8:1:2::"),
    ("2001:db8:1:2:ffff:ffff:ffff:ffff", "2001:db8:1:2::"),  # весь /64 это один источник
    ("2001:db8:1:3::1", "2001:db8:1:3::"),
    (None, ""), ("", ""), ("testclient", ""), ("unix:/tmp/s", ""), ("999.1.1.1", ""),
])
def test_source_key(ip, expected):
    assert source_key(ip) == expected


def test_same_ipv6_network_shares_one_counter_and_next_network_does_not():
    layer, app_, _ = make(limits=(3, 2, 7))
    for last in ("1", "2"):
        assert fire(layer, scope(ip="2001:db8:1:2::" + last))[0] == 200
    assert fire(layer, scope(ip="2001:db8:1:2:aaaa::7"))[0] == 429  # третий из той же /64
    assert fire(layer, scope(ip="2001:db8:1:3::1"))[0] == 200  # соседняя /64
    assert fire(layer, scope(ip="::ffff:198.51.100.5"))[0] == 200
    assert fire(layer, scope(ip="198.51.100.5"))[0] == 200  # тот же IPv4: считается вместе с записью ::ffff:
    assert fire(layer, scope(ip="198.51.100.5"))[0] == 429


def test_rotating_64_networks_inside_one_48_hits_the_network_limit():
    layer, _, _ = make(limits=(3, 2, 7))  # лимит /48 = 2 * NET_FACTOR = 16 запросов на ступень
    results = [fire(layer, scope(ip="2001:db8:7:%x::1" % i))[0] for i in range(20)]  # каждый раз новая /64 той же /48
    assert results == [200] * 2 * sl.NET_FACTOR + [429] * 4
    assert fire(layer, scope(ip="2001:db8:8::1"))[0] == 200  # другая /48 не затронута
    assert sl.network48("203.0.113.9") is None and sl.network48("") is None
    assert sl.network48("2001:db8:7:5::") == "2001:db8:7::"


def test_requests_without_address_share_one_bucket_and_do_not_crash():
    layer, _, _ = make(limits=(3, 2, 7))
    assert [fire(layer, scope(ip=None))[0] for _ in range(3)] == [200, 200, 429]
    assert fire(layer, scope(ip="203.0.113.1"))[0] == 200  # обычные адреса не пострадали


# ------------------------------------------------------------------ ступени и лимиты

def test_limit_then_429_with_retry_after_and_app_not_called():
    layer, app_, clock = make(limits=(3, 5, 7))
    assert [fire(layer, scope())[0] for _ in range(5)] == [200] * 5
    clock.now += 20
    status, body, headers, _ = fire(layer, scope())
    assert status == 429 and app_.calls == 5
    assert json.loads(body) == {"error": "too_many_requests", "retry_after": 41}
    assert headers[b"retry-after"] == b"41" and headers[b"connection"] == b"close"
    assert headers[b"cache-control"] == b"no-store" and headers[b"content-type"] == b"application/json"
    assert int(headers[b"content-length"]) == len(body)


def test_window_resets_after_sixty_seconds():
    layer, _, clock = make(limits=(3, 2, 7))
    assert [fire(layer, scope())[0] for _ in range(3)] == [200, 200, 429]
    clock.now += 59
    assert fire(layer, scope())[0] == 429
    clock.now += 1
    assert fire(layer, scope())[0] == 200


def test_login_and_public_posts_have_the_strict_tier_reads_do_not():
    layer, _, _ = make(limits=(3, 5, 7))
    for _ in range(3):
        assert fire(layer, scope("POST", "/auth/email/start"))[0] == 200
    assert fire(layer, scope("POST", "/auth/email/verify"))[0] == 429  # одна ступень на все изменяющие /auth
    assert fire(layer, scope("POST", "/public/audit"))[0] == 429  # и /public
    assert fire(layer, scope("GET", "/auth/yandex/callback"))[0] == 302  # возврат Яндекса: обмен кода, считается так же
    assert fire(layer, scope("GET", "/public/audit/abc"))[0] == 200  # чтение: общая анонимная ступень
    assert fire(layer, scope("GET", "/auth/methods"))[0] == 200
    assert fire(layer, scope("POST", "/api/connections/x"))[0] == 200  # изменяющий запрос кабинета тоже общая ступень


def test_yandex_return_gets_a_redirect_to_the_login_page_not_raw_json(monkeypatch):
    """Возврат Яндекса это переход браузера: сырой JSON человек увидел бы на пустой странице."""
    monkeypatch.setenv("ECHO_APP_ORIGIN", "https://app.example")
    layer, app_, _ = make(limits=(1, 5, 7))
    assert fire(layer, scope("GET", "/auth/yandex/callback"))[0] == 200
    status, body, headers, _ = fire(layer, scope("GET", "/auth/yandex/callback"))
    assert status == 302 and body == b"" and app_.calls == 1
    assert headers[b"location"] == b"https://app.example/?auth_error=too_many_requests"
    assert headers[b"cache-control"] == b"no-store"


def test_cabinet_post_without_session_uses_general_anonymous_tier():
    layer, _, _ = make(limits=(1, 3, 7))
    assert [fire(layer, scope("POST", "/api/me"))[0] for _ in range(4)] == [200, 200, 200, 429]


def test_signed_in_people_have_their_own_counter_and_flood_does_not_starve_them():
    layer, _, _ = make(limits=(3, 5, 7))
    sl.sessions.mark("good-cookie")
    for _ in range(40):
        fire(layer, scope())  # поток анонимных запросов с адреса
    assert fire(layer, scope())[0] == 429
    assert [fire(layer, scope(cookie="good-cookie"))[0] for _ in range(7)] == [200] * 7  # вошедший с того же адреса
    assert fire(layer, scope(cookie="good-cookie"))[0] == 429  # у вошедших свой, более высокий потолок


def test_forged_cookie_gives_no_priority():
    layer, _, _ = make(limits=(3, 5, 7))
    results = [fire(layer, scope(cookie="forged-%d" % i))[0] for i in range(8)]
    assert results == [200] * 5 + [429] * 3  # ступень анонимная: выдуманное значение в набор не попало


def test_health_and_non_http_are_never_counted():
    layer, app_, _ = make(limits=(1, 1, 1))
    assert [fire(layer, scope(path="/health"))[0] for _ in range(50)] == [200] * 50
    assert fire(layer, scope())[0] == 200 and fire(layer, scope())[0] == 429
    assert fire(layer, scope(path="/health"))[0] == 200  # проверка здоровья Caddy и выката живет при исчерпанном лимите
    seen = []

    async def inner(sc, receive, send):
        seen.append(sc["type"])

    asyncio.run(RateLimit(inner, counters=Counters(), limits=(0, 0, 0))({"type": "lifespan"}, None, None))
    assert seen == ["lifespan"]


def test_refusal_comes_before_the_body_is_read():
    layer, app_, _ = make(limits=(1, 1, 1))
    fire(layer, scope("POST", "/auth/email/start"))
    status, _, headers, pulled = fire(layer, scope("POST", "/auth/email/start"), [(b"x" * 1000, True)] * 3)
    assert status == 429 and pulled == 0 and app_.calls == 1 and headers[b"connection"] == b"close"


# ------------------------------------------------------------------ память

def test_counter_table_is_bounded_and_new_sources_are_not_blocked():
    layer, _, _ = make(limits=(1, 1, 1), cap=50)
    for i in range(500):
        assert fire(layer, scope(ip="198.51.%d.%d" % (i // 250, i % 250 + 1)))[0] == 200
    assert len(layer.counters._hits) <= 50
    # давний источник вытеснен: его счетчик обнулен, это не блокировка


def test_sessions_expire_are_capped_hashed_and_forgotten():
    clock = Clock()
    s = Sessions(ttl=100, cap=3, clock=clock)
    s.mark("a", admin=True)
    s.mark("b")
    assert s.kind("a") == "admin" and s.kind("b") == "user" and s.kind("c") is None and s.kind(None) is None
    assert all(b"a" != k and b"b" != k for k in s._items)  # в наборе нет самих значений cookie
    clock.now += 99
    assert s.kind("a") == "admin"
    clock.now += 2
    assert s.kind("a") is None and s.kind("b") is None  # срок вышел
    for name in "wxyz":
        s.mark(name)
    assert len(s._items) == 3 and s.kind("w") is None and s.kind("z") == "user"  # самая давняя вытеснена
    s.forget("z")
    assert s.kind("z") is None
    s.mark("")
    s.mark(None)
    assert len(s._items) == 2


def test_mark_again_refreshes_order_and_term():
    clock = Clock()
    s = Sessions(ttl=100, cap=2, clock=clock)
    s.mark("a")
    s.mark("b")
    clock.now += 90
    s.mark("a")
    s.mark("c")  # вытеснен b, а не обновленный a
    assert s.kind("a") == "user" and s.kind("b") is None and s.kind("c") == "user"


def test_session_cookie_parsing():
    h = lambda *vals: {"headers": [(b"cookie", v.encode()) for v in vals]}  # noqa: E731
    assert session_cookie(h("a=1; echo_session=tok; b=2")) == "tok"
    assert session_cookie(h("xecho_session=no; echo_session_x=no")) is None
    assert session_cookie(h("a=1", "echo_session=second")) == "second"  # несколько заголовков Cookie
    assert session_cookie({"headers": []}) is None
    assert session_cookie(h("echo_session=")) == ""


# ------------------------------------------------------------------ журнал

def test_log_has_no_addresses_or_cookies_and_is_rare(caplog):
    layer, _, clock = make(limits=(1, 1, 1))
    with caplog.at_level(logging.DEBUG):
        fire(layer, scope(ip="203.0.113.77", cookie="secret-cookie-value"))
        for _ in range(30):
            fire(layer, scope(ip="203.0.113.77", cookie="secret-cookie-value"))
        clock.now += 61
        fire(layer, scope(ip="203.0.113.77"))
        fire(layer, scope(ip="203.0.113.77"))
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "203.0.113" not in text and "secret" not in text and "echo_session" not in text
    mine = [r for r in caplog.records if r.name == "echo_api.source_limit"]
    assert 1 <= len(mine) <= 2  # первый отказ виден сразу, дальше раз в минуту


# ------------------------------------------------------------------ приложение целиком

H = {"Origin": ORIGIN}


@pytest.fixture
def client(web):
    return web


def test_app_answers_429_with_cors_headers_and_json(client):
    """Слой внутри CORS: кабинет получает читаемый отказ, а не «сетевую ошибку». У TestClient нет адреса в нужном виде:
    все его запросы идут из общей корзины источника, ее и исчерпываем."""
    for _ in range(sl.LIMIT_ANON):
        assert sl.shared_counters.hit(("", "anon"), sl.LIMIT_ANON) is None
    r = client.get("/auth/methods", headers=H)
    assert r.status_code == 429
    body = r.json()
    assert body["error"] == "too_many_requests" and body["retry_after"] >= 1
    assert r.headers["retry-after"] == str(body["retry_after"])
    assert r.headers["access-control-allow-origin"] == ORIGIN
    assert client.get("/health").status_code == 200  # проверка здоровья проходит при исчерпанном лимите


def test_app_login_marks_session_and_logout_and_disable_remove_it(client, db):
    sign_in(client)
    cookie = client.cookies.get("echo_session")
    assert cookie and sl.sessions.kind(cookie) == "user"  # вход сразу заносит сессию в набор
    sl.sessions.clear()
    assert client.get("/api/me", headers=H).status_code == 200
    assert sl.sessions.kind(cookie) == "user"
    assert client.get("/api/me", headers={**H, "cookie": "echo_session=forged"}).status_code == 401
    assert sl.sessions.kind("forged") is None
    assert client.post("/auth/logout", headers=H).status_code == 204
    assert sl.sessions.kind(cookie) is None


def test_app_session_of_disabled_user_loses_priority(client, db):
    sign_in(client)
    cookie = client.cookies.get("echo_session")
    assert client.get("/api/me", headers=H).status_code == 200 and sl.sessions.kind(cookie) == "user"
    db.execute(update(AppUser).values(disabled_at=datetime.now(timezone.utc)))
    db.commit()
    assert client.get("/api/me", headers=H).status_code in (401, 403)
    assert sl.sessions.kind(cookie) is None


def test_app_priority_flows_into_the_stack_for_signed_in_people(client, db):
    """Человек с проверенной сессией не делит ступень с потоком анонимных запросов с того же адреса."""
    sign_in(client)
    assert client.get("/api/me", headers=H).status_code == 200
    for _ in range(sl.LIMIT_ANON):
        sl.shared_counters.hit(("", "anon"), sl.LIMIT_ANON)
    anon = TestClient(app, follow_redirects=False)
    assert anon.get("/auth/methods").status_code == 429
    assert client.get("/api/me", headers=H).status_code == 200


# ------------------------------------------------------------------ проверка сессии по базе (приемка «сломай» PR 737)

def make_verified(verifier, limits=(3, 5, 7), **kw):
    clock = Clock()
    app_ = Echo()
    layer = RateLimit(app_, counters=Counters(clock=clock, **kw), limits=limits, clock=clock, verifier=verifier)
    return layer, app_, clock


def test_session_missing_from_the_set_is_checked_in_the_base_once_and_keeps_priority_under_flood():
    """С1: после перезапуска или через 10 минут без запросов человек с живой сессией не теряет приоритет."""
    calls = []

    def verifier(raw):
        calls.append(raw)
        return (raw == "boss", 42) if raw in ("boss", "user-cookie") else None

    layer, _, _ = make_verified(verifier)
    for _ in range(40):
        fire(layer, scope())  # поток анонимных запросов с того же адреса
    assert fire(layer, scope())[0] == 429
    assert [fire(layer, scope(cookie="user-cookie"))[0] for _ in range(8)] == [200] * 7 + [429]
    assert calls == ["user-cookie"]  # база спрошена один раз, дальше сессия в наборе
    assert sl.sessions.kind("user-cookie") == "user"
    fire(layer, scope(cookie="boss"))
    assert sl.sessions.kind("boss") == "admin"


def test_forged_cookie_is_checked_and_stays_anonymous_and_failures_are_limited(monkeypatch):
    monkeypatch.setattr(sl, "VERIFY_FAIL_LIMIT", 3)
    calls = []

    def verifier(raw):
        calls.append(raw)
        return None

    layer, _, _ = make_verified(verifier, limits=(100, 100, 100))
    for i in range(10):
        fire(layer, scope(cookie="forged-%d" % i))
    assert len(calls) == 3  # дальше с этого источника база не спрашивается
    assert sl.sessions.kind("forged-0") is None
    # успешные проверки бюджет неудач не тратят: человек с живой сессией проходит и при исчерпанном бюджете другого
    other, _, _ = make_verified(lambda raw: (False, 1))
    for i in range(50):
        fire(other, scope(cookie="ok-%d" % i, ip="198.51.100.%d" % i))
    assert all(sl.sessions.kind("ok-%d" % i) == "user" for i in range(50))


def test_slow_or_failing_base_makes_the_person_anonymous_not_an_error(monkeypatch):
    monkeypatch.setattr(sl, "VERIFY_TIMEOUT", 0.05)

    def slow(raw):
        time.sleep(0.4)
        return (False, 1)

    def broken(raw):
        raise RuntimeError("база недоступна")

    for verifier in (slow, broken):
        sl.sessions.clear()
        layer, app_, _ = make_verified(verifier)
        assert fire(layer, scope(cookie="c"))[0] == 200 and app_.calls == 1
        assert sl.sessions.kind("c") is None
    time.sleep(0.5)


def test_parallel_checks_are_bounded_by_the_gate():
    layer, _, _ = make_verified(lambda raw: (False, 1))
    for _ in range(sl.VERIFY_PARALLEL):
        assert layer._gate.acquire(blocking=False)
    assert layer._verify_sync("x") is False  # все места заняты: не проверяем, но и не считаем неудачей
    sl.sessions.clear()
    assert fire(layer, scope(cookie="x"))[0] == 200 and sl.sessions.kind("x") is None
    assert layer.counters.peek(("203.0.113.1", "verify_fail"), 1) is None
    for _ in range(sl.VERIFY_PARALLEL):
        layer._gate.release()


def test_statement_upload_of_admin_is_not_lost_after_restart_but_other_people_get_413():
    from echo_api.body_limit import IMPORT_LIMIT, BodyLimit
    big = b"x" * (2 * 1024 * 1024)

    def run(verifier, cookie):
        sl.sessions.clear()
        clock, app_ = Clock(), Echo()
        layer = RateLimit(BodyLimit(app_), counters=Counters(clock=clock), clock=clock, verifier=verifier)
        sc = scope("POST", "/api/admin/finance/imports", cookie=cookie)
        sc["headers"].append((b"content-length", str(len(big)).encode()))
        return fire(layer, sc, [(big, False)])[0]

    assert IMPORT_LIMIT > len(big)
    assert run(lambda raw: (True, 1), "adm") == 200  # набор пуст (перезапуск): администратор проверен по базе
    assert run(lambda raw: (False, 1), "usr") == 413
    assert run(None, "adm") == 413  # без проверки по базе набор пуст: приоритета нет
    assert run(lambda raw: None, "forged") == 413


def test_signed_in_person_on_open_paths_keeps_the_small_tier():
    layer, _, _ = make(limits=(3, 5, 700))
    sl.sessions.mark("c")
    codes = [fire(layer, scope("POST", "/auth/email/start", cookie="c"))[0] for _ in range(5)]
    assert codes == [200] * 3 + [429] * 2  # вошедший не обходит лимит входов сессией
    assert fire(layer, scope("GET", "/api/me", cookie="c"))[0] == 200  # обычные запросы по большому лимиту


def test_rejected_requests_do_not_create_keys_or_burn_the_network_counter():
    """Ж1: одна /48 с тысячами /64 не вытесняет чужие ключи и не расходует свой счетчик отказами."""
    layer, _, _ = make(limits=(1000, 1, 1000), cap=50)
    assert fire(layer, scope(ip="203.0.113.7"))[0] == 200  # чужой законный источник
    key = ("203.0.113.7", "anon")
    for i in range(400):
        fire(layer, scope(ip="2001:db8:1:%x::1" % i))  # 8 запросов принимается, остальные отказ на сети /48
    assert key in layer.counters._hits and len(layer.counters._hits) <= 50
    net = layer.counters._hits[("2001:db8:1::", "net48:anon")]
    assert net[1] == sl.NET_FACTOR  # посчитаны только принятые
    # отказ /64 тоже не расходует сеть: одна /64 исчерпана, другая в той же /48 все еще не отказана до лимита сети
    layer2, _, _ = make(limits=(1000, 2, 1000))
    for _ in range(20):
        fire(layer2, scope(ip="2001:db8:5:1::1"))
    assert layer2.counters._hits[("2001:db8:5::", "net48:anon")][1] == 2


def test_sessions_forget_user_drops_all_sessions_of_one_person_and_index_stays_clean():
    clock = Clock()
    s = Sessions(ttl=100, cap=3, clock=clock)
    s.mark("a", user_id=1)
    s.mark("b", admin=True, user_id=1)
    s.mark("c", user_id=2)
    s.forget_user(1)
    assert s.kind("a") is None and s.kind("b") is None and s.kind("c") == "user" and 1 not in s._by_user
    s.forget_user(99)  # неизвестный человек не ошибка
    s.mark("d", user_id=3)
    s.mark("e", user_id=3)
    s.mark("f", user_id=4)  # вытеснен самый давний (c): указатель по пользователю чистится вместе с набором
    assert 2 not in s._by_user and len(s._items) == 3
    clock.now += 101
    assert s.kind("d") is None and s.kind("e") is None and s.kind("f") is None
    s.clear()
    assert not s._by_user and not s._items


def test_app_priority_survives_empty_set_under_anonymous_flood(client, db):
    """С1 на приложении целиком: набор очищен (перезапуск), анонимный поток с того же адреса исчерпал лимит, человек с
    живой сессией проходит, а с выдуманным cookie нет."""
    sign_in(client)
    assert client.get("/api/me", headers=H).status_code == 200
    sl.sessions.clear()
    for _ in range(sl.LIMIT_ANON):
        sl.shared_counters.hit(("", "anon"), sl.LIMIT_ANON)
    assert client.get("/api/me", headers=H).status_code == 200
    assert client.get("/api/me", headers={**H, "cookie": "echo_session=forged"}).status_code == 429


def test_app_logout_all_and_disable_drop_priority_at_once(client, db):
    sign_in(client)
    cookie = client.cookies.get("echo_session")
    assert client.get("/api/me", headers=H).status_code == 200 and sl.sessions.kind(cookie) == "user"
    sl.sessions.mark("second-device", user_id=db.scalar(__import__("sqlalchemy").select(AppUser.id)))
    assert client.post("/auth/logout-all", headers=H).status_code == 200
    assert sl.sessions.kind(cookie) is None and sl.sessions.kind("second-device") is None


def test_app_expired_and_unknown_sessions_lose_priority_when_the_app_checks_them(client, db):
    """Приоритет снимает сама проверка сессии приложением: просроченная в базе и несуществующая."""
    from datetime import timedelta

    from echo_api.models import UserSession
    sign_in(client)
    cookie = client.cookies.get("echo_session")
    assert client.get("/api/me", headers=H).status_code == 200 and sl.sessions.kind(cookie) == "user"
    db.execute(update(UserSession).values(expires_at=datetime.now(timezone.utc) - timedelta(minutes=1)))
    db.commit()
    assert client.get("/api/me", headers=H).status_code == 401
    assert sl.sessions.kind(cookie) is None
    sl.sessions.mark("ghost")  # в наборе есть, в базе нет (сессию закрыли в другом процессе)
    assert client.get("/api/me", headers={**H, "cookie": "echo_session=ghost"}).status_code == 401
    assert sl.sessions.kind("ghost") is None


def test_peek_session_has_no_side_effects_and_follows_the_same_rules(client, db):
    from datetime import timedelta

    from echo_api.auth_service import peek_session
    from echo_api.models import UserSession
    sign_in(client)
    cookie = client.cookies.get("echo_session")
    sess = db.query(UserSession).one()
    before = (sess.expires_at, sess.last_seen_at)
    found = peek_session(cookie)
    assert found is not None and found[0] is False
    db.refresh(sess)
    assert (sess.expires_at, sess.last_seen_at) == before  # ничего не продлено
    assert peek_session("forged") is None
    db.execute(update(UserSession).values(created_at=datetime.now(timezone.utc) - timedelta(days=91)))
    db.commit()
    assert peek_session(cookie) is None  # абсолютный срок сессии вышел
    db.execute(update(UserSession).values(created_at=datetime.now(timezone.utc),
                                          expires_at=datetime.now(timezone.utc) - timedelta(seconds=5)))
    db.commit()
    assert peek_session(cookie) is None
    db.execute(update(UserSession).values(expires_at=datetime.now(timezone.utc) + timedelta(days=1)))
    db.execute(update(AppUser).values(disabled_at=datetime.now(timezone.utc)))
    db.commit()
    assert peek_session(cookie) is None
    assert db.query(UserSession).count() == 1  # просроченную peek не удаляет
