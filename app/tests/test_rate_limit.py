"""Ограничитель запросов по адресу и приоритет вошедших (остаток A2-02, Issue #715, решение 163). Слой
echo_api/source_limit.py: ступени и лимиты, источник (IPv4, сеть IPv6 /64, нет адреса), окно, вытеснение, набор
проверенных сессий (не выдуманный cookie), /health и lifespan вне счета, 429 до чтения тела, ничего лишнего в журнале;
приложение целиком: набор заполняет проверка сессии по базе и очищают выход и отключение."""
import asyncio
import json
import logging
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
    assert json.loads(body) == {"error": "rate_limited", "retry_after": 41}  # до конца окна 60 с, с запасом секунды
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
    assert fire(layer, scope("GET", "/auth/yandex/callback"))[0] == 429  # возврат Яндекса: обмен кода, считается так же
    assert fire(layer, scope("GET", "/public/audit/abc"))[0] == 200  # чтение: общая анонимная ступень
    assert fire(layer, scope("GET", "/auth/methods"))[0] == 200
    assert fire(layer, scope("POST", "/api/connections/x"))[0] == 200  # изменяющий запрос кабинета тоже общая ступень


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
    assert body["error"] == "rate_limited" and body["retry_after"] >= 1
    assert r.headers["retry-after"] == str(body["retry_after"])
    assert r.headers["access-control-allow-origin"] == ORIGIN
    assert client.get("/health").status_code == 200  # проверка здоровья проходит при исчерпанном лимите


def test_app_login_marks_session_and_logout_and_disable_remove_it(client, db):
    sign_in(client)
    cookie = client.cookies.get("echo_session")
    assert cookie and sl.sessions.kind(cookie) is None  # вход выдал cookie, но сессию еще не проверяли по базе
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
