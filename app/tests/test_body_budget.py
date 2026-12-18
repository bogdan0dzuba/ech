"""Бюджет тел в полете (остаток находки A2-02, Issue #647, дополнение к решению 135). Слой echo_api/body_limit.py:
запрос платит за пришедшие байты тела в общем бюджете и в доле своего адреса до конца обработки; заголовок без тела
места не занимает; сверх бюджета чтение прекращается и уходит 503; запросы без тела (GET, /health) бюджет не трогают;
место освобождается и при ошибке приложения."""
import asyncio
import json

import pytest

from echo_api.body_limit import (
    ANON_BUDGET,
    ANON_LIMIT,
    ANON_NET_BUDGET,
    ANON_SOURCE_BUDGET,
    BIG_BUDGET,
    BODY_BUDGET,
    DEFAULT_LIMIT,
    IMPORT_LIMIT,
    SOURCE_BUDGET,
    BodyLimit,
)
from echo_api.source_limit import sessions

MIB = 1024 * 1024


class Gate:
    """Приложение, которое читает тело до конца и ждет сигнала, прежде чем ответить: держит запрос «в работе»."""

    def __init__(self):
        self.release = asyncio.Event()
        self.entered = 0
        self.fail = False

    async def __call__(self, scope, receive, send):
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                raise RuntimeError("обрыв чтения")
            if not message.get("more_body"):
                break
        self.entered += 1
        await self.release.wait()
        if self.fail:
            raise RuntimeError("сбой обработчика")
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


def scope(method="POST", path="/x", length=None, ip="203.0.113.1", cookie=None):
    headers = [] if length is None else [(b"content-length", str(length).encode())]
    if cookie:
        headers.append((b"cookie", b"echo_session=" + cookie.encode()))
    return {"type": "http", "method": method, "path": path, "headers": headers, "client": (ip, 40000)}


async def call(layer, sc, body=b"", hang=False):
    """Запрос с телом body одним куском (hang: тело не приходит вовсе); возвращает статус, тело и заголовки ответа."""
    sent = []

    async def receive():
        if hang:
            await asyncio.sleep(3600)
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        sent.append(message)

    await layer(sc, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    out = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], out, dict(start["headers"])


async def tick():
    for _ in range(3):
        await asyncio.sleep(0)


def test_constants_fit_memory():
    # Худший разбор JSON (x24) бюджета плюс база службы должен оставаться ниже MemoryMax=1G в ops/echo-api.service.
    assert BODY_BUDGET * 24 + 200 * MIB < 1024 * MIB
    assert DEFAULT_LIMIT <= SOURCE_BUDGET < BODY_BUDGET and ANON_BUDGET < BODY_BUDGET
    # анонимные доли вложены друг в друга: тело, источник, сеть, весь анонимный бюджет; места вошедшим остается больше
    assert ANON_BUDGET == 4 * MIB and ANON_LIMIT == 64 * 1024 and ANON_NET_BUDGET == MIB  # числа решения 737
    assert ANON_LIMIT <= ANON_SOURCE_BUDGET <= ANON_NET_BUDGET <= ANON_BUDGET <= BODY_BUDGET // 2
    assert BIG_BUDGET == IMPORT_LIMIT  # свой пул выписки на один запрос
    # общий бюджет без выписки; выписка читается в память целиком (около 2 x 12 МиБ), множитель разбора JSON к ней
    # не относится
    assert (BODY_BUDGET * 24 + 3 * IMPORT_LIMIT) + 200 * MIB < 1024 * MIB


def test_one_source_cannot_take_more_than_its_share():
    async def go():
        gate = Gate()
        layer = BodyLimit(gate, default=1000, budget=10_000, source_budget=3000)
        held = [asyncio.create_task(call(layer, scope(length=1000), b"x" * 1000)) for _ in range(3)]
        await tick()
        status, body, headers = await call(layer, scope(length=1000), b"x" * 1000)  # четвертый с того же адреса
        assert status == 503 and json.loads(body) == {"error": "server_busy"} and headers[b"retry-after"] == b"5"
        assert gate.entered == 3
        other = asyncio.create_task(call(layer, scope(length=1000, ip="198.51.100.7"), b"x" * 1000))
        await tick()
        assert gate.entered == 4  # другой адрес проходит
        gate.release.set()
        assert [(await t)[0] for t in held + [other]] == [200] * 4
        assert layer.pool.in_flight == 0 and layer.pool.by_source == {}
    asyncio.run(asyncio.wait_for(go(), 5))


def test_total_budget_refuses_but_requests_without_body_pass():
    async def go():
        gate = Gate()
        layer = BodyLimit(gate, default=1000, budget=3000, source_budget=1000)
        held = [asyncio.create_task(call(layer, scope(length=1000, ip=f"192.0.2.{i}"), b"x" * 1000))
                for i in range(3)]
        await tick()
        assert (await call(layer, scope(length=10, ip="192.0.2.99"), b"x" * 10))[0] == 503
        health = asyncio.create_task(call(layer, scope(method="GET", path="/health", ip="192.0.2.99")))
        zero = asyncio.create_task(call(layer, scope(length=0, ip="192.0.2.98")))
        await tick()
        assert gate.entered == 5  # GET и тело 0 бюджет не трогают
        gate.release.set()
        assert [(await t)[0] for t in held + [health, zero]] == [200] * 5
        assert layer.pool.in_flight == 0
    asyncio.run(asyncio.wait_for(go(), 5))


def test_declared_length_without_body_takes_no_place():
    """С1 приемки PR 711 на a1569b5: заголовки с большой длиной без тела не закрывают POST другим."""
    async def go():
        gate = Gate()
        layer = BodyLimit(gate, default=1000, overrides={("POST", "/big"): 8000}, budget=3000, source_budget=1000)
        sessions.mark("adm", admin=True)
        idle = [asyncio.create_task(call(layer, scope(path="/big", length=8000, ip="192.0.2.1", cookie="adm"),
                                         hang=True))]
        idle += [asyncio.create_task(call(layer, scope(length=1000, ip="192.0.2.2"), hang=True)) for _ in range(4)]
        await tick()
        assert layer.pool.in_flight == 0
        other = asyncio.create_task(call(layer, scope(length=1000, ip="198.51.100.9"), b"x" * 1000))
        await tick()
        assert gate.entered == 1
        gate.release.set()
        assert (await other)[0] == 200
        for t in idle:
            t.cancel()
        await asyncio.gather(*idle, return_exceptions=True)
        assert layer.pool.in_flight == 0
    asyncio.run(asyncio.wait_for(go(), 5))


def test_statement_of_admin_goes_through_its_own_pool_beside_a_full_general_budget():
    async def go():
        gate = Gate()
        layer = BodyLimit(gate, default=1000, overrides={("POST", "/big"): 8000}, budget=3000, source_budget=1000,
                          anon_budget=3000, big_budget=8000)
        sessions.mark("adm", admin=True)
        held = [asyncio.create_task(call(layer, scope(length=1000, ip=f"192.0.2.{i}"), b"x" * 1000)) for i in range(3)]
        await tick()
        assert (await call(layer, scope(length=10, ip="192.0.2.99"), b"x" * 10))[0] == 503  # общий бюджет полон
        big = asyncio.create_task(call(layer, scope(path="/big", length=8000, cookie="adm"), b"x" * 8000))
        await tick()
        assert gate.entered == 4  # выписка администратора прошла мимо общего бюджета и своей доли адреса
        assert layer.big.in_flight == 8000 and layer.pool.in_flight == 3000
        # вторая выписка одновременно: пул на один запрос
        status, body, headers = await call(layer, scope(path="/big", length=8000, ip="198.51.100.5", cookie="adm"),
                                           b"x" * 8000)
        assert status == 503 and json.loads(body) == {"error": "server_busy"}
        gate.release.set()
        assert [(await t)[0] for t in held + [big]] == [200] * 4
        assert layer.big.in_flight == 0 and layer.pool.in_flight == 0
    asyncio.run(asyncio.wait_for(go(), 5))


def test_statement_of_everyone_else_is_limited_to_the_common_limit_and_common_budget():
    async def go():
        gate = Gate()
        gate.release.set()
        layer = BodyLimit(gate, default=1000, overrides={("POST", "/big"): 8000}, budget=3000, source_budget=1000)
        sessions.mark("usr", admin=False)
        for cookie in (None, "usr", "forged-cookie"):
            status, body, _ = await call(layer, scope(path="/big", length=8000, cookie=cookie), b"x" * 8000)
            assert status == 413, cookie  # 16 МиБ «выписок» от посторонних общий бюджет закрыть не могут
        assert layer.pool.in_flight == 0 and layer.big.in_flight == 0
    asyncio.run(asyncio.wait_for(go(), 5))


def test_real_statement_size_passes_for_admin_through_production_constants():
    async def go():
        gate = Gate()
        gate.release.set()
        sessions.mark("adm", admin=True)
        layer = BodyLimit(gate)
        status, _, _ = await call(layer, scope(path="/api/admin/finance/imports", length=IMPORT_LIMIT, cookie="adm"),
                                  b"x" * IMPORT_LIMIT)
        assert status == 200 and layer.big.in_flight == 0
    asyncio.run(asyncio.wait_for(go(), 5))


def test_anonymous_requests_cannot_take_the_part_reserved_for_signed_in_people():
    async def go():
        gate = Gate()
        layer = BodyLimit(gate, default=1000, budget=4000, source_budget=1000, anon_budget=2000)
        sessions.mark("usr", admin=False)
        anons = [asyncio.create_task(call(layer, scope(length=1000, ip=f"192.0.2.{i}"), b"x" * 1000)) for i in range(2)]
        await tick()
        assert (await call(layer, scope(length=10, ip="192.0.2.50"), b"x" * 10))[0] == 503  # анонимная половина занята
        assert layer.pool.anon_in_flight == 2000
        # выдуманный cookie приоритета не дает
        assert (await call(layer, scope(length=10, ip="192.0.2.51", cookie="forged"), b"x" * 10))[0] == 503
        signed = [asyncio.create_task(call(layer, scope(length=1000, ip=f"198.51.100.{i}", cookie="usr"), b"x" * 1000))
                  for i in range(2)]
        await tick()
        assert gate.entered == 4  # люди с сессией заняли свою половину
        late = await call(layer, scope(length=10, ip="198.51.100.77", cookie="usr"), b"x" * 10)
        assert late[0] == 503  # общий бюджет
        gate.release.set()
        assert [(await t)[0] for t in anons + signed] == [200] * 4
        assert layer.pool.in_flight == 0 and layer.pool.anon_in_flight == 0
    asyncio.run(asyncio.wait_for(go(), 5))


def test_ipv6_share_is_counted_per_64_network():
    async def go():
        gate = Gate()
        layer = BodyLimit(gate, default=1000, budget=10_000, source_budget=2000)
        held = [asyncio.create_task(call(layer, scope(length=1000, ip=f"2001:db8:1:2::{i:x}"), b"x" * 1000))
                for i in range(1, 3)]
        await tick()
        # еще два адреса той же /64 и IPv4-запись ::ffff:...: общая доля сети занята
        assert (await call(layer, scope(length=10, ip="2001:db8:1:2:ffff::9"), b"x" * 10))[0] == 503
        other_net = asyncio.create_task(call(layer, scope(length=1000, ip="2001:db8:1:3::1"), b"x" * 1000))
        await tick()
        assert gate.entered == 3  # соседняя /64 это другой источник
        gate.release.set()
        [await t for t in held + [other_net]]
    asyncio.run(asyncio.wait_for(go(), 5))


def test_place_is_released_when_app_fails():
    async def go():
        gate = Gate()
        gate.fail = True
        gate.release.set()
        layer = BodyLimit(gate, default=1000, budget=1000, source_budget=1000)
        with pytest.raises(RuntimeError):
            await call(layer, scope(length=1000), b"x" * 1000)
        assert layer.pool.in_flight == 0 and layer.pool.by_source == {}
        gate.fail = False
        assert (await call(layer, scope(length=1000), b"x" * 1000))[0] == 200
    asyncio.run(asyncio.wait_for(go(), 5))


def test_over_limit_length_is_413_without_payment():
    async def go():
        layer = BodyLimit(Gate(), default=1000, budget=5000, source_budget=5000)
        assert (await call(layer, scope(length=1001)))[0] == 413
        assert layer.pool.in_flight == 0
    asyncio.run(asyncio.wait_for(go(), 5))


def test_two_sources_with_slow_bodies_cannot_close_anonymous_login_for_everyone():
    """Приемка «сломай» PR 737, С2: два адреса держат медленные тела; анонимный вход третьего адреса из другой сети
    проходит (доля адреса и сети ниже всего анонимного бюджета)."""
    async def go():
        gate = Gate()
        layer = BodyLimit(gate, default=1000, budget=100_000, source_budget=50_000, anon_budget=4000, anon_limit=1000,
                          anon_source_budget=1000, anon_net_budget=2000)
        held = [asyncio.create_task(call(layer, scope(length=1000, ip=ip), b"x" * 1000))
                for ip in ("192.0.2.1", "198.51.100.1")]
        await tick()
        # те же два адреса больше места не получают
        assert (await call(layer, scope(length=10, ip="192.0.2.1"), b"x" * 10))[0] == 503
        assert (await call(layer, scope(length=10, ip="198.51.100.1"), b"x" * 10))[0] == 503
        third = asyncio.create_task(call(layer, scope(length=10, ip="203.0.113.5"), b"x" * 10))
        await tick()
        assert gate.entered == 3  # входит человек из третьей сети
        gate.release.set()
        assert [(await t)[0] for t in held + [third]] == [200] * 3
        assert layer.pool.anon_in_flight == 0 and not layer.pool.anon_by_source and not layer.pool.anon_by_net
    asyncio.run(asyncio.wait_for(go(), 5))


def test_addresses_of_one_network_share_the_network_part_of_anonymous_budget():
    async def go():
        gate = Gate()
        layer = BodyLimit(gate, default=1000, budget=100_000, source_budget=50_000, anon_budget=10_000, anon_limit=1000,
                          anon_source_budget=1000, anon_net_budget=2000)
        held = [asyncio.create_task(call(layer, scope(length=1000, ip="192.0.2.%d" % i), b"x" * 1000)) for i in (1, 2)]
        await tick()
        # третий адрес той же сети /24 и соседняя /64 внутри /48 упираются в долю сети, а не в свою долю
        assert (await call(layer, scope(length=10, ip="192.0.2.3"), b"x" * 10))[0] == 503
        v6 = [asyncio.create_task(call(layer, scope(length=1000, ip="2001:db8:1:%x::1" % i), b"x" * 1000))
              for i in (1, 2)]
        await tick()
        assert (await call(layer, scope(length=10, ip="2001:db8:1:ff::1"), b"x" * 10))[0] == 503
        outsider = asyncio.create_task(call(layer, scope(length=10, ip="203.0.113.9"), b"x" * 10))
        await tick()
        assert gate.entered == 5  # чужая сеть проходит
        gate.release.set()
        [await t for t in held + v6 + [outsider]]
    asyncio.run(asyncio.wait_for(go(), 5))


def test_anonymous_body_is_limited_to_64_kib_and_signed_in_keeps_the_common_limit():
    async def go():
        layer = BodyLimit(Gate(), default=1 * MIB)
        status, out, _ = await call(layer, scope(length=ANON_LIMIT + 1), b"x" * (ANON_LIMIT + 1))
        assert status == 413
        sessions.mark("usr")
        gate = Gate()
        gate.release.set()
        layer = BodyLimit(gate, default=1 * MIB)
        assert (await call(layer, scope(length=MIB, cookie="usr"), b"x" * MIB))[0] == 200
    asyncio.run(asyncio.wait_for(go(), 5))
