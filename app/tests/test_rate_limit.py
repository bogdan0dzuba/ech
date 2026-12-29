"""Ограничитель запросов по адресу и приоритет вошедших (остаток A2-02, Issue #715, решение 737). Слой
echo_api/source_limit.py: ступени и лимиты, источник (IPv4, сеть IPv6 /64, нет адреса), окно, вытеснение, набор
проверенных сессий (не выдуманный cookie), /health и lifespan вне счета, 429 до чтения тела, ничего лишнего в журнале;
приложение целиком: набор заполняет проверка сессии по базе и очищают выход и отключение."""
import asyncio
import json
import logging
import threading
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select, update

from echo_api import source_limit as sl
from echo_api.auth_service import hash_token
from echo_api.main import app
from echo_api.models import AppUser, Client, UserSession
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
    assert fire(layer, scope(path="/health"))[0] == 200  # проверка здоровья после выката живет при исчерпанном лимите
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


# ------------------------------------------------------------------ набор живых сессий (приемки «сломай» PR 737)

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


def _session_rows(db, **kw):
    """Живая сессия в базе (вход прямо в таблицу): возвращает (cookie, id пользователя)."""
    import secrets as _secrets

    from echo_api.auth_service import hash_token
    from echo_api.models import UserSession
    user = db.query(AppUser).first()
    raw = _secrets.token_urlsafe(16)
    now_ = datetime.now(timezone.utc)
    db.add(UserSession(user_id=user.id, token_hash=hash_token(raw), created_at=kw.get("created", now_),
                       last_seen_at=kw.get("seen", now_), expires_at=kw.get("expires", now_ + timedelta(days=30))))
    db.commit()
    return raw, user.id


def test_load_sessions_takes_only_live_sessions_with_their_own_term(client, db):
    """Запуск службы: набор заполняется живыми сессиями с их сроком; просроченные, старше 90 дней и сессии
    отключенного человека не попадают. Ничего не продлевается и не удаляется."""
    from echo_api.auth_service import load_sessions
    from echo_api.models import UserSession
    sign_in(client)
    user = db.query(AppUser).first()
    live, uid = _session_rows(db)
    expired, _ = _session_rows(db, expires=datetime.now(timezone.utc) - timedelta(seconds=5))
    old, _ = _session_rows(db, created=datetime.now(timezone.utc) - timedelta(days=91))
    before = db.query(UserSession).count()
    sl.sessions.clear()
    assert load_sessions() == 2  # живая и вход из sign_in
    assert sl.sessions.kind(live) == "user" and sl.sessions.kind(expired) is None and sl.sessions.kind(old) is None
    assert sl.sessions.kind(client.cookies.get("echo_session")) == "user"
    key = sl.sessions._key(live)
    assert 29 * 86400 < sl.sessions._items[key][1] - sl.sessions.clock() <= 30 * 86400  # срок самой сессии, не 10 минут
    assert db.query(UserSession).count() == before
    user.disabled_at = datetime.now(timezone.utc)
    db.commit()
    sl.sessions.clear()
    assert load_sessions() == 0
    user.disabled_at = None
    user.platform_role = "admin"
    db.commit()
    assert load_sessions() == 2 and sl.sessions.kind(live) == "admin"
    sl.sessions.clear()
    assert load_sessions(limit=1) == 1  # не больше limit


def test_load_sessions_with_a_limit_keeps_the_most_recently_seen(client, db):
    from echo_api.auth_service import load_sessions
    moment = datetime.now(timezone.utc)
    sign_in(client)
    # вставляем не по порядку, чтобы порядок строк в базе не совпал с порядком по last_seen_at
    middle, _ = _session_rows(db, seen=moment + timedelta(minutes=2))
    fresh, _ = _session_rows(db, seen=moment + timedelta(minutes=3))
    stale, _ = _session_rows(db, seen=moment + timedelta(minutes=1))
    sl.sessions.clear()
    assert load_sessions(limit=1) == 1
    assert [sl.sessions.kind(c) for c in (stale, middle, fresh)] == [None, None, "user"]
    sl.sessions.clear()
    cap, sl.sessions.cap = sl.sessions.cap, 3
    try:
        assert load_sessions() == 4
        assert [sl.sessions.kind(c) for c in (stale, middle, fresh)] == ["user", "user", "user"]
        sl.sessions.mark("new", user_id=None)  # набор полон (вход из sign_in уже вытеснен): уходит давняя
        assert [sl.sessions.kind(c) for c in (stale, middle, fresh)] == [None, "user", "user"]
    finally:
        sl.sessions.cap = cap


def test_one_person_keeps_only_their_latest_sessions_in_the_set():
    clock = Clock()
    known = Sessions(per_user=3, clock=clock)
    known.mark("other", user_id=2)
    for i in range(3):
        known.mark("s%d" % i, user_id=1)
    known.mark("s0", user_id=1)  # проверили снова: теперь давняя это s1
    known.mark("s3", user_id=1)
    assert [known.kind("s%d" % i) for i in range(4)] == ["user", None, "user", "user"]
    assert known.kind("other") == "user"
    for i in range(4):
        known.mark("nobody%d" % i)  # без человека предел на человека не действует
    assert [known.kind("nobody%d" % i) for i in range(4)] == ["user"] * 4
    known.forget_user(1)
    assert [known.kind("s%d" % i) for i in range(4)] == [None] * 4 and known.kind("other") == "user"


def test_load_sessions_takes_at_most_the_latest_per_person(client, db, monkeypatch):
    from echo_api.auth_service import load_sessions
    monkeypatch.setattr(sl.sessions, "per_user", 2)
    moment = datetime.now(timezone.utc)
    sign_in(client)
    mine = [_session_rows(db, seen=moment + timedelta(minutes=i))[0] for i in (2, 3, 1)]
    expired, _ = _session_rows(db, seen=moment + timedelta(minutes=9), expires=moment - timedelta(seconds=5))
    other = AppUser(email="other@example.com", display_name="Другой", platform_role="client")
    db.add(other)
    db.commit()
    theirs = "theirs"
    db.add(UserSession(user_id=other.id, token_hash=hash_token(theirs), created_at=moment,
                       last_seen_at=moment - timedelta(days=1), expires_at=moment + timedelta(days=1)))
    db.commit()
    sl.sessions.clear()
    assert load_sessions() == 3  # две свежие одного и одна другого; просроченная место не занимает
    assert [sl.sessions.kind(c) for c in mine] == ["user", "user", None]
    assert sl.sessions.kind(theirs) == "user" and sl.sessions.kind(expired) is None


def test_sessions_closed_during_a_load_do_not_come_back_and_fresh_marks_win():
    known = Sessions(per_user=2)
    rows = [(Sessions._key(raw), False, uid, 100.0) for raw, uid in (("a", 1), ("b", 2), ("c", 3), ("d", 4), ("e", 4))]
    with known.loading():
        known.forget("a")
        known.forget_user(2)
        known.forget_hash(Sessions._key("c"))
        known.mark("f", user_id=4)  # вошел, пока шло чтение базы
        known.load(rows)
    assert [known.kind(c) for c in "abcdef"] == [None, None, None, "user", None, "user"]
    known.forget("d")
    with known.loading():
        known.load([(Sessions._key("d"), False, 4, 100.0)])  # прежнее окно загрузки закрыто и забыто
    assert known.kind("d") == "user"


def test_logout_between_the_read_and_the_insert_of_a_load_stays_logged_out(client, db, monkeypatch):
    from echo_api import auth_service
    sign_in(client)
    cookie = client.cookies.get("echo_session")
    sl.sessions.clear()
    real = sl.sessions.load

    def logout_first(rows):
        sl.sessions.forget(cookie)
        real(rows)

    monkeypatch.setattr(sl.sessions, "load", logout_first)
    auth_service.load_sessions()
    assert sl.sessions.kind(cookie) is None


def test_lifespan_repeats_the_load_until_the_base_answers(client, db, monkeypatch):
    from echo_api import auth_service, main
    sign_in(client)
    cookie = client.cookies.get("echo_session")
    sl.sessions.clear()
    calls, done = [], threading.Event()

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("база недоступна")
        loaded = auth_service.load_sessions()
        done.set()
        return loaded

    monkeypatch.setattr(main, "load_sessions", flaky)
    monkeypatch.setattr(main, "SESSIONS_RETRY_FIRST", 0.01)
    with TestClient(app):
        assert done.wait(10)
        assert sl.sessions.kind(cookie) == "user"
    assert len(calls) == 3


def test_stop_of_the_service_cancels_the_waiting_repeat(monkeypatch):
    from echo_api import main

    def broken():
        raise RuntimeError("база недоступна")

    monkeypatch.setattr(main, "load_sessions", broken)

    async def run():
        async with main.lifespan(app):
            pass
        return [t.get_coro().__name__ for t in asyncio.all_tasks() if t is not asyncio.current_task()]

    assert "_retry_known_sessions" not in asyncio.run(run())  # повтор не переживает остановку службы


def test_flood_of_forged_cookies_costs_no_base_and_keeps_priority_of_a_live_session(client, db, monkeypatch):
    """С1 и С3 приемки PR 737: с того же адреса поток выдуманных cookie исчерпывает анонимный лимит, но человек с
    живой сессией проходит, а отказанные запросы в базу не ходят."""
    from echo_api import database
    sign_in(client)
    assert client.get("/api/me", headers=H).status_code == 200
    sl.sessions.clear()
    from echo_api.auth_service import load_sessions
    load_sessions()  # как после запуска службы
    opened = []
    real = database.session_factory
    monkeypatch.setattr(database, "session_factory", lambda: (opened.append(1), real())[1])
    codes = [client.get("/auth/methods", headers={**H, "cookie": "echo_session=forged-%d" % i}).status_code
             for i in range(sl.LIMIT_ANON + 50)]
    assert codes.count(429) >= 50
    refused = len(opened)
    for i in range(200):
        assert client.get("/auth/methods", headers={**H, "cookie": "echo_session=more-%d" % i}).status_code == 429
    assert len(opened) == refused  # отказанные запросы базу не трогают
    assert client.get("/api/me", headers=H).status_code == 200  # живая сессия из набора проходит


def test_session_not_in_the_set_is_anonymous_until_the_app_checks_it(client, db):
    """Набор не загрузился (или сессию создал другой процесс): человек анонимный, но первый же запрос, дошедший до
    проверки сессии приложением, возвращает ему приоритет."""
    sign_in(client)
    cookie = client.cookies.get("echo_session")
    sl.sessions.clear()
    assert sl.session_kind({"headers": [(b"cookie", b"echo_session=" + cookie.encode())]}) is None
    assert client.get("/api/me", headers=H).status_code == 200
    assert sl.sessions.kind(cookie) == "user"


def test_app_marks_the_session_until_its_own_expiry_and_extends_it(client, db):
    from echo_api.models import UserSession
    sign_in(client)
    cookie = client.cookies.get("echo_session")
    left = sl.sessions._items[sl.sessions._key(cookie)][1] - sl.sessions.clock()
    assert left > 20 * 86400  # срок сессии (дни), а не 10 минут
    sl.sessions.clear()
    db.execute(update(UserSession).values(expires_at=datetime.now(timezone.utc) + timedelta(hours=5),
                                          last_seen_at=datetime.now(timezone.utc)))
    db.commit()
    assert client.get("/api/me", headers=H).status_code == 200
    left = sl.sessions._items[sl.sessions._key(cookie)][1] - sl.sessions.clock()
    assert 4 * 3600 < left <= 5 * 3600 + 5  # срок записи равен сроку сессии в базе


def test_statement_upload_of_a_loaded_admin_passes_right_after_restart():
    from echo_api.body_limit import BodyLimit
    big = b"x" * (2 * 1024 * 1024)

    def run(cookie, mark):
        sl.sessions.clear()
        if mark:
            sl.sessions.mark(cookie, admin=True, user_id=1, ttl=3600)
        clock, app_ = Clock(), Echo()
        layer = RateLimit(BodyLimit(app_), counters=Counters(clock=clock), clock=clock)
        sc = scope("POST", "/api/admin/finance/imports", cookie=cookie)
        sc["headers"].append((b"content-length", str(len(big)).encode()))
        return fire(layer, sc, [(big, False)])[0]

    assert run("adm", True) == 200   # администратор из набора (загружен при запуске): выписка проходит
    assert run("adm", False) == 413  # нет в наборе: обычный предел 1 МиБ
    assert run("forged", False) == 413


def test_lifespan_loads_sessions_and_a_failing_base_does_not_stop_the_service(client, db, monkeypatch):
    from echo_api import main
    sign_in(client)
    cookie = client.cookies.get("echo_session")
    sl.sessions.clear()
    with TestClient(app):  # запуск службы: набор заполняется из базы
        assert sl.sessions.kind(cookie) == "user"
    sl.sessions.clear()

    def broken():
        raise RuntimeError("база недоступна")

    monkeypatch.setattr(main, "load_sessions", broken)
    with TestClient(app) as c:
        assert c.get("/health").status_code == 200  # служба поднялась
    assert sl.sessions.kind(cookie) is None


def test_dropping_a_merged_account_drops_priority_of_its_sessions(client, db):
    from echo_api.auth_service import _drop_account
    sign_in(client)
    user = db.query(AppUser).first()
    cookie = client.cookies.get("echo_session")
    assert sl.sessions.kind(cookie) == "user"
    db.scalar(select(AppUser.id).with_for_update())  # как link_identity: человек, клиент, потом сеансы
    db.scalar(select(Client.id).with_for_update())
    _drop_account(db, user)
    db.commit()
    assert sl.sessions.kind(cookie) is None
