"""Бюджет тел в полете (остаток находки A2-02, Issue #647, дополнение к решению 135). Слой echo_api/body_limit.py:
запрос с телом занимает место в общем бюджете и в доле своего адреса до конца обработки; сверх бюджета сразу 503
без чтения тела; запросы без тела (GET, /health) бюджет не трогают; место освобождается и при ошибке приложения."""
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
            if message["type"] != "http.request" or not message.get("more_body"):
                break
        self.entered += 1
        await self.release.wait()
        if self.fail:
            raise RuntimeError("сбой обработчика")
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


def scope(method="POST", path="/x", length=None, chunked=False, ip="203.0.113.1"):
    headers = []
    if length is not None:
        headers.append((b"content-length", str(length).encode()))
    if chunked:
        headers.append((b"transfer-encoding", b"chunked"))
    return {"type": "http", "method": method, "path": path, "headers": headers, "client": (ip, 40000)}


async def call(layer, sc):
    """Запрос с пустым концом тела; возвращает статус и тело ответа."""
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    await layer(sc, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], body, dict(start["headers"])


def test_constants_fit_memory():
    # Худший разбор JSON (x24) бюджета плюс база службы должен оставаться ниже MemoryMax=1G в ops/echo-api.service.
    assert BODY_BUDGET * 24 + 200 * MIB < 1024 * MIB
    assert DEFAULT_LIMIT <= SOURCE_BUDGET < BODY_BUDGET and IMPORT_LIMIT <= BODY_BUDGET


def test_one_source_cannot_take_more_than_its_share():
    async def go():
        gate = Gate()
        layer = BodyLimit(gate, default=1000, budget=10_000, source_budget=3000)
        held = [asyncio.create_task(call(layer, scope(length=1000))) for _ in range(3)]
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        status, body, headers = await call(layer, scope(length=1000))  # четвертый с того же адреса
        assert status == 503 and json.loads(body) == {"error": "server_busy"} and headers[b"retry-after"] == b"5"
        assert gate.entered == 3  # отказ без вызова приложения и без чтения тела
        other = asyncio.create_task(call(layer, scope(length=1000, ip="198.51.100.7")))
        await asyncio.sleep(0)
        assert gate.entered == 4  # другой адрес проходит
        gate.release.set()
        assert [(await t)[0] for t in held + [other]] == [200] * 4
        assert layer.in_flight == 0 and layer.by_source == {}
    asyncio.run(asyncio.wait_for(go(), 5))


def test_total_budget_refuses_but_requests_without_body_pass():
    async def go():
        gate = Gate()
        layer = BodyLimit(gate, default=1000, budget=3000, source_budget=1000)
        held = [asyncio.create_task(call(layer, scope(length=1000, ip=f"192.0.2.{i}"))) for i in range(3)]
        await asyncio.sleep(0)
        status, _, _ = await call(layer, scope(length=10, ip="192.0.2.99"))
        assert status == 503  # общий бюджет занят, адрес новый
        # GET и /health без тела бюджет не трогают
        health = asyncio.create_task(call(layer, scope(method="GET", path="/health", ip="192.0.2.99")))
        zero = asyncio.create_task(call(layer, scope(length=0, ip="192.0.2.98")))
        await asyncio.sleep(0)
        assert gate.entered == 5
        gate.release.set()
        assert [(await t)[0] for t in held + [health, zero]] == [200] * 5
        assert layer.in_flight == 0
    asyncio.run(asyncio.wait_for(go(), 5))


def test_chunked_body_reserves_its_whole_limit():
    async def go():
        gate = Gate()
        layer = BodyLimit(gate, default=1000, budget=10_000, source_budget=1500)
        held = asyncio.create_task(call(layer, scope(chunked=True)))
        await asyncio.sleep(0)
        assert layer.in_flight == 1000
        assert (await call(layer, scope(length=600)))[0] == 503  # 1000 + 600 > доли 1500
        gate.release.set()
        assert (await held)[0] == 200 and layer.in_flight == 0
    asyncio.run(asyncio.wait_for(go(), 5))


def test_single_large_request_passes_alone_above_source_share():
    async def go():
        gate = Gate()
        gate.release.set()
        layer = BodyLimit(gate, overrides={("POST", "/api/admin/finance/imports"): IMPORT_LIMIT})
        status, _, _ = await call(layer, scope(path="/api/admin/finance/imports", length=IMPORT_LIMIT))
        assert status == 200 and layer.in_flight == 0  # выписка 12 МиБ больше доли адреса, но одна проходит
    asyncio.run(asyncio.wait_for(go(), 5))


def test_place_is_released_when_app_fails():
    async def go():
        gate = Gate()
        gate.fail = True
        gate.release.set()
        layer = BodyLimit(gate, default=1000, budget=1000, source_budget=1000)
        with pytest.raises(RuntimeError):
            await call(layer, scope(length=1000))
        assert layer.in_flight == 0 and layer.by_source == {}
        gate.fail = False
        assert (await call(layer, scope(length=1000)))[0] == 200
    asyncio.run(asyncio.wait_for(go(), 5))


def test_over_limit_length_is_413_without_reservation():
    async def go():
        layer = BodyLimit(Gate(), default=1000, budget=5000, source_budget=5000)
        assert (await call(layer, scope(length=1001)))[0] == 413
        assert layer.in_flight == 0
    asyncio.run(asyncio.wait_for(go(), 5))


def test_chunked_with_zero_length_still_reserves_limit():
    async def go():
        gate = Gate()
        layer = BodyLimit(gate, default=1000, budget=10_000, source_budget=1500)
        sc = scope(length=0, chunked=True)
        held = asyncio.create_task(call(layer, sc))
        await asyncio.sleep(0)
        assert layer.in_flight == 1000  # Content-Length: 0 рядом с chunked не дает пройти мимо бюджета
        gate.release.set()
        assert (await held)[0] == 200 and layer.in_flight == 0
    asyncio.run(asyncio.wait_for(go(), 5))


def test_large_single_request_can_still_be_refused_by_total_budget():
    async def go():
        gate = Gate()
        layer = BodyLimit(gate, default=1000, overrides={("POST", "/big"): 8000}, budget=10_000, source_budget=1000)
        held = [asyncio.create_task(call(layer, scope(length=1000, ip=f"192.0.2.{i}"))) for i in range(3)]
        await asyncio.sleep(0)
        assert (await call(layer, scope(path="/big", length=8000, ip="198.51.100.1")))[0] == 503  # 3000 + 8000 > 10000
        gate.release.set()
        [await t for t in held]
    asyncio.run(asyncio.wait_for(go(), 5))
