"""Бюджет тел в полете (остаток находки A2-02, Issue #647, дополнение к решению 135). Слой echo_api/body_limit.py:
запрос платит за пришедшие байты тела в общем бюджете и в доле своего адреса до конца обработки; заголовок без тела
места не занимает; сверх бюджета чтение прекращается и уходит 503; запросы без тела (GET, /health) бюджет не трогают;
место освобождается и при ошибке приложения."""
import asyncio
import json

import pytest

from echo_api.body_limit import BODY_BUDGET, DEFAULT_LIMIT, IMPORT_LIMIT, SOURCE_BUDGET, BodyLimit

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


def scope(method="POST", path="/x", length=None, ip="203.0.113.1"):
    headers = [] if length is None else [(b"content-length", str(length).encode())]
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
    assert DEFAULT_LIMIT <= SOURCE_BUDGET < BODY_BUDGET and IMPORT_LIMIT <= BODY_BUDGET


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
        assert layer.pool.in_flight == 0 and layer.pool.by_source == {} and layer.pool.requests == {}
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
        idle = [asyncio.create_task(call(layer, scope(path="/big", length=8000, ip="192.0.2.1"), hang=True))]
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
        assert layer.pool.in_flight == 0 and layer.pool.requests == {}
    asyncio.run(asyncio.wait_for(go(), 5))


def test_single_request_of_address_may_exceed_share_up_to_its_limit():
    async def go():
        gate = Gate()
        gate.release.set()
        layer = BodyLimit(gate, overrides={("POST", "/api/admin/finance/imports"): IMPORT_LIMIT})
        status, _, _ = await call(layer, scope(path="/api/admin/finance/imports", length=IMPORT_LIMIT),
                                  b"x" * IMPORT_LIMIT)
        assert status == 200 and layer.pool.in_flight == 0  # выписка 12 МиБ больше доли адреса, но одна проходит
    asyncio.run(asyncio.wait_for(go(), 5))


def test_large_request_beside_another_of_same_address_is_limited_by_share():
    async def go():
        gate = Gate()
        layer = BodyLimit(gate, default=1000, overrides={("POST", "/big"): 8000}, budget=20_000, source_budget=1000)
        held = asyncio.create_task(call(layer, scope(length=500), b"x" * 500))
        await tick()
        assert (await call(layer, scope(path="/big", length=8000), b"x" * 8000))[0] == 503
        gate.release.set()
        assert (await held)[0] == 200
    asyncio.run(asyncio.wait_for(go(), 5))


def test_large_single_request_can_still_be_refused_by_total_budget():
    async def go():
        gate = Gate()
        layer = BodyLimit(gate, default=1000, overrides={("POST", "/big"): 8000}, budget=10_000, source_budget=1000)
        held = [asyncio.create_task(call(layer, scope(length=1000, ip=f"192.0.2.{i}"), b"x" * 1000))
                for i in range(3)]
        await tick()
        assert (await call(layer, scope(path="/big", length=8000, ip="198.51.100.1"), b"x" * 8000))[0] == 503
        gate.release.set()
        [await t for t in held]
        assert layer.pool.in_flight == 0
    asyncio.run(asyncio.wait_for(go(), 5))


def test_place_is_released_when_app_fails():
    async def go():
        gate = Gate()
        gate.fail = True
        gate.release.set()
        layer = BodyLimit(gate, default=1000, budget=1000, source_budget=1000)
        with pytest.raises(RuntimeError):
            await call(layer, scope(length=1000), b"x" * 1000)
        assert layer.pool.in_flight == 0 and layer.pool.by_source == {} and layer.pool.requests == {}
        gate.fail = False
        assert (await call(layer, scope(length=1000), b"x" * 1000))[0] == 200
    asyncio.run(asyncio.wait_for(go(), 5))


def test_over_limit_length_is_413_without_payment():
    async def go():
        layer = BodyLimit(Gate(), default=1000, budget=5000, source_budget=5000)
        assert (await call(layer, scope(length=1001)))[0] == 413
        assert layer.pool.in_flight == 0
    asyncio.run(asyncio.wait_for(go(), 5))
