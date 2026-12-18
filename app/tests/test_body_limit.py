"""Предел размера тела запроса (находка аудита A2-02, решение 135). Слой echo_api/body_limit.py: заявленная длина,
тело без длины, ложная длина, исключение для выписки банка, прохождение обычных запросов. Приложение целиком: тело
в несколько МиБ без входа получает 413 до чтения модели и до проверки сессии."""
import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from echo_api.body_limit import ANON_LIMIT, DEFAULT_LIMIT, IMPORT_LIMIT, BodyLimit
from echo_api.main import app
from echo_api.source_limit import sessions

MIB = 1024 * 1024


# ------------------------------------------------------------------ слой отдельно, на голом ASGI

class Recorder:
    """Приложение, которое читает тело до конца (как FastAPI) и отвечает 200 с числом прочитанных байт."""

    def __init__(self, answer_even_if_cut=True):
        self.read = 0
        self.called = False
        self.answer_even_if_cut = answer_even_if_cut

    async def __call__(self, scope, receive, send):
        self.called = True
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                if not self.answer_even_if_cut:
                    raise RuntimeError("клиент отключился")
                break
            self.read += len(message.get("body", b""))
            if not message.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": str(self.read).encode()})


def run(layer, chunks, headers=(), method="POST", path="/x"):
    """Прогоняет запрос через слой; возвращает (статус, тело ответа, сколько кусков тела слой отдал приложению)."""
    sent, pulled = [], [0]
    queue = list(chunks)

    async def receive():
        if not queue:
            await asyncio.sleep(3600)  # клиент молчит: зависание поймает тест по таймауту
        pulled[0] += 1
        body, more = queue.pop(0)
        return {"type": "http.request", "body": body, "more_body": more}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": method, "path": path,
             "headers": [(k.encode(), v.encode()) for k, v in headers]}
    asyncio.run(asyncio.wait_for(layer(scope, receive, send), 5))
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], body, pulled[0], sent


def pieces(total, size=64 * 1024):
    out = []
    while total > 0:
        n = min(size, total)
        total -= n
        out.append((b"x" * n, total > 0))
    return out


def test_small_body_passes_unchanged():
    inner = Recorder()
    status, body, _, _ = run(BodyLimit(inner, default=1000), [(b"a" * 400, True), (b"b" * 400, False)])
    assert (status, body, inner.read) == (200, b"800", 800)


def test_exactly_the_limit_passes():
    inner = Recorder()
    status, _, _, _ = run(BodyLimit(inner, default=1000), [(b"a" * 1000, False)], [("content-length", "1000")])
    assert status == 200 and inner.read == 1000


def test_declared_length_over_limit_is_refused_without_reading():
    inner = Recorder()
    status, body, pulled, _ = run(BodyLimit(inner, default=1000), pieces(5000), [("content-length", "1001")])
    assert status == 413 and json.loads(body) == {"error": "too_large"}
    assert not inner.called and pulled == 0  # приложение не вызвано, тело не прочитано ни куском


def test_chunked_body_is_cut_at_the_limit():
    inner = Recorder()
    status, body, pulled, _ = run(BodyLimit(inner, default=100 * 1024), pieces(50 * MIB))
    assert status == 413 and json.loads(body) == {"error": "too_large"}
    assert pulled <= 3  # 64 КиБ + 64 КиБ > 100 КиБ: дальше слой ничего не читает
    assert inner.read <= 64 * 1024  # приложение получило обрыв, а не 50 МиБ


def test_lying_content_length_does_not_help():
    inner = Recorder()
    status, _, pulled, _ = run(BodyLimit(inner, default=100 * 1024), pieces(10 * MIB), [("content-length", "10")])
    assert status == 413 and pulled <= 3


def test_app_error_after_cut_still_gives_413():
    inner = Recorder(answer_even_if_cut=False)  # приложение падает на обрыве чтения
    status, body, _, _ = run(BodyLimit(inner, default=100), pieces(1000))
    assert status == 413 and json.loads(body) == {"error": "too_large"}


def test_app_error_without_cut_is_not_hidden():
    class Broken:
        async def __call__(self, scope, receive, send):
            raise ValueError("ошибка приложения")

    with pytest.raises(ValueError):
        run(BodyLimit(Broken(), default=1000), [(b"a", False)])


def test_refusal_is_a_single_complete_response():
    inner = Recorder()
    _, _, _, sent = run(BodyLimit(inner, default=100), pieces(1000))
    assert [m["type"] for m in sent] == ["http.response.start", "http.response.body"]  # ответ приложения отброшен


def test_override_only_for_exact_method_and_path_and_only_for_admin():
    layer = BodyLimit(Recorder(), default=100, overrides={("POST", "/big"): 1000})
    assert layer.route({"method": "POST", "path": "/big"}, "admin") == (1000, layer.big)
    assert layer.route({"method": "PUT", "path": "/big"}, "admin") == (100, layer.pool)
    assert layer.route({"method": "POST", "path": "/big/"}, "admin") == (100, layer.pool)
    assert layer.route({"method": "POST", "path": "/api/big"}, "admin") == (100, layer.pool)
    # без проверенной сессии и у клиента (не админа) исключения нет: общий предел и общий бюджет
    assert layer.route({"method": "POST", "path": "/big"}, None) == (100, layer.pool)
    assert layer.route({"method": "POST", "path": "/big"}, "user") == (100, layer.pool)


def test_non_http_scope_is_passed_through():
    seen = []

    async def inner(scope, receive, send):
        seen.append(scope["type"])

    asyncio.run(BodyLimit(inner, default=1)({"type": "lifespan"}, None, None))
    assert seen == ["lifespan"]


def test_production_limits():
    assert DEFAULT_LIMIT == MIB and IMPORT_LIMIT == 12 * MIB
    from echo_api.finance import importer

    assert importer.MAX_BYTES < IMPORT_LIMIT  # своя проверка размера в обработчике срабатывает раньше предела слоя


# ------------------------------------------------------------------ приложение целиком

@pytest.fixture
def anon(db, gw, monkeypatch):
    return TestClient(app, follow_redirects=False)


def chunks(total):
    """Тело без Content-Length (httpx отдает генератор кусками)."""
    def gen():
        sent = 0
        while sent < total:
            n = min(64 * 1024, total - sent)
            sent += n
            yield b"x" * n
    return gen()


def test_public_audit_big_body_refused_before_model(anon):
    r = anon.post("/public/audit", content=b"x" * (2 * MIB), headers={"content-type": "application/json"})
    assert r.status_code == 413 and r.json() == {"error": "too_large"}


def test_public_audit_big_chunked_body_refused(anon):
    r = anon.post("/public/audit", content=chunks(3 * MIB), headers={"content-type": "application/json"})
    assert r.status_code == 413 and r.json() == {"error": "too_large"}


def test_cabinet_route_with_forged_origin_refused_without_session(anon):
    for path, method in (("/auth/email/start", "POST"), ("/api/connections/wordpress", "PUT")):
        r = anon.request(method, path, content=b"x" * (2 * MIB), headers={"origin": "https://app.echo-ai.tech"})
        assert r.status_code == 413, path


def test_normal_requests_still_reach_the_handlers(anon):
    r = anon.post("/public/audit", json={"url": "не адрес"})
    assert r.status_code != 413  # обычное тело доходит до проверки модели
    # у предела анонимного тела (64 КиБ) и у предела вошедшего (1 МиБ): ответ обработчика, не слоя
    r = anon.post("/public/audit", content=b"x" * (ANON_LIMIT - 10), headers={"content-type": "application/json"})
    assert r.status_code == 422
    r = anon.post("/public/audit", content=b"x" * (ANON_LIMIT + 10), headers={"content-type": "application/json"})
    assert r.status_code == 413 and r.json() == {"error": "too_large"}  # анонимному больше 64 КиБ не нужно
    sessions.mark("signed-in-cookie")
    r = anon.post("/public/audit", content=b"x" * (MIB - 10),
                  headers={"content-type": "application/json", "cookie": "echo_session=signed-in-cookie"})
    assert r.status_code == 422  # с проверенной сессией действует общий предел 1 МиБ


def test_statement_upload_gets_its_own_limit_for_a_checked_admin_only(anon):
    """Выписка до 12 МиБ доходит до проверки входа (401/403) только у администратора с проверенной сессией (набор
    sessions заполняет приложение после проверки по базе; здесь он заполнен прямо). Остальным 413 уже с 1 МиБ."""
    r = anon.post("/api/admin/finance/imports", content=b"x" * (5 * MIB))
    assert r.status_code == 413  # без сессии
    sessions.mark("adm-cookie", admin=True)
    ADMIN = {"cookie": "echo_session=adm-cookie"}
    sessions.mark("usr-cookie", admin=False)
    r = anon.post("/api/admin/finance/imports", content=b"x" * (5 * MIB), headers={"cookie": "echo_session=usr-cookie"})
    assert r.status_code == 413  # вошедший клиент
    r = anon.post("/api/admin/finance/imports", content=b"x" * (5 * MIB), headers=ADMIN)
    assert r.status_code in (401, 403)  # сам обработчик отвечает: сессии в базе нет
    r = anon.post("/api/admin/finance/imports", content=b"x" * (13 * MIB), headers=ADMIN)
    assert r.status_code == 413
    r = anon.put("/api/admin/finance/imports", content=b"x" * (5 * MIB), headers=ADMIN)
    assert r.status_code == 413  # другой метод: общий предел
    r = anon.post("/api/admin/finance/imports/x/confirm", content=b"x" * (2 * MIB))
    assert r.status_code == 413


def test_413_carries_cors_headers_for_the_cabinet(anon):
    r = anon.post("/api/connections/wordpress/authorize", content=b"x" * (2 * MIB),
                  headers={"origin": "https://app.echo-ai.tech"})
    assert r.status_code == 413
    assert r.headers.get("access-control-allow-origin") == "https://app.echo-ai.tech"
