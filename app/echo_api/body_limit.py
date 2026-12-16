"""Предел размера тела запроса к API (находка аудита A2-02, решение 135).

FastAPI читает тело в память целиком до проверки модели и до входа; без предела один запрос без входа выводил
службу за MemoryMax. Первый рубеж стоит в Caddy (`request_body max_size`, ops/Caddyfile), этот слой второй: служба
защищена и без Caddy (тесты, запуск вручную, обход по локальному адресу).

Чистый ASGI-слой, не BaseHTTPMiddleware: тело считается на уровне `receive`, до любой модели и зависимости.
- Заявленный Content-Length больше предела: ответ 413, приложение не вызывается, тело не читается.
- Тело без длины (chunked) или с неверной длиной: байты считаются по мере чтения; сверх предела чтение прекращается
  (приложению отдается обрыв соединения), а вместо его ответа уходит 413. Ответ приложения после превышения
  отбрасывается: частичное тело нельзя принимать за целое.
- Только `http`; websocket и lifespan проходят как есть (в приложении их нет).

Бюджет тел (остаток A2-02, Issue #647): предел одного тела не ограничивает сумму. Тело JSON в 1 МиБ при разборе
занимает до ~24 МиБ объектов Python (приемка PR 711: `[{},{},...]`), поэтому несколько десятков одновременных тел у
предела выводили службу за MemoryMax=1G. Запрос с телом до чтения занимает место в общем бюджете: заявленный
Content-Length, а без него (chunked) весь свой предел; место освобождается, когда приложение закончило запрос (разбор
идет внутри). Не хватает места: сразу 503 `{"error": "server_busy"}` с Retry-After, тело не читается. Доля одного
адреса (`scope["client"]`: uvicorn берет его из X-Forwarded-For только от 127.0.0.1, Caddy чужой заголовок
переписывает) ограничена SOURCE_BUDGET; доля не мешает одному запросу до своего предела, если у адреса больше ничего
не идет (выписка банка 12 МиБ), но общий бюджет может отказать и ему.
Запросы без тела (GET, /health) бюджет не трогают: служба отвечает им всегда.
Счетчики живут в одном процессе uvicorn (один цикл событий, проверка и резерв без await между ними).
"""
import json

DEFAULT_LIMIT = 1024 * 1024  # самое большое законное JSON-тело кабинета на порядок меньше (бриф до 40 000 знаков)
IMPORT_LIMIT = 12 * 1024 * 1024  # выписка банка: сам обработчик отвечает 413 после 10 МиБ (finance/importer.MAX_BYTES)

# Бюджет тел в полете: 16 МиБ заявленных байт дают в худшем случае разбора (x24) около 400 МиБ плюс копии тела у
# Starlette (x2) при базе службы около 120 МиБ и MemoryMax=1G. Доля одного адреса 4 МиБ: один источник занимает
# не больше четверти, обычный кабинет шлет тела в единицы КиБ.
BODY_BUDGET = 16 * 1024 * 1024
SOURCE_BUDGET = 4 * 1024 * 1024
RETRY_AFTER = "5"

# (метод, точный путь) -> предел. Все остальные маршруты получают DEFAULT_LIMIT. Тот же перечень у Caddy.
OVERRIDES = {("POST", "/api/admin/finance/imports"): IMPORT_LIMIT}

_BODY = json.dumps({"error": "too_large"}).encode()
_BUSY = json.dumps({"error": "server_busy"}).encode()  # не «busy»: тот код кабинет читает как «идет много проверок»


class BodyLimit:
    def __init__(self, app, default: int = DEFAULT_LIMIT, overrides: dict | None = None,
                 budget: int = BODY_BUDGET, source_budget: int = SOURCE_BUDGET):
        self.app = app
        self.default = default
        self.overrides = OVERRIDES if overrides is None else overrides
        self.budget = budget
        self.source_budget = source_budget
        self.in_flight = 0  # заявленных байт у запросов, которые сейчас читаются или разбираются
        self.by_source: dict = {}

    def _reserve(self, source, weight: int) -> bool:
        mine = self.by_source.get(source, 0)
        if self.in_flight + weight > self.budget or mine + weight > max(self.source_budget, weight):
            return False
        self.in_flight += weight
        self.by_source[source] = mine + weight
        return True

    def _release(self, source, weight: int) -> None:
        self.in_flight -= weight
        left = self.by_source.get(source, 0) - weight
        if left > 0:
            self.by_source[source] = left
        else:
            self.by_source.pop(source, None)

    def limit_for(self, scope) -> int:
        return self.overrides.get((scope.get("method", ""), scope.get("path", "")), self.default)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self.limit_for(scope)
        declared, chunked = None, False  # при chunked h11 читает тело по кускам, заявленная длина тогда не действует
        for name, value in scope.get("headers", ()):
            if name == b"content-length" and declared is None:
                if value.isdigit() and int(value) > limit:
                    await self._refuse(send)
                    return
                declared = int(value) if value.isdigit() else limit
            elif name == b"transfer-encoding":
                chunked = True
        # вес в бюджете: тело chunked (даже с Content-Length рядом) может дойти до предела, иначе заявленная длина
        weight = limit if chunked else (declared or 0)
        if weight <= 0:
            await self._run(scope, receive, send, limit)
            return
        client = scope.get("client")
        source = client[0] if client else ""
        if not self._reserve(source, weight):
            await self._busy(send)
            return
        try:
            await self._run(scope, receive, send, limit)
        finally:
            self._release(source, weight)

    async def _run(self, scope, receive, send, limit):
        state = {"seen": 0, "exceeded": False, "answered": False, "started": False}

        async def counting_receive():
            if state["exceeded"]:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                state["seen"] += len(message.get("body", b""))
                if state["seen"] > limit:
                    state["exceeded"] = True
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message):
            if not state["exceeded"]:
                state["started"] = state["started"] or message["type"] == "http.response.start"
                await send(message)
                return
            if not state["answered"] and not state["started"]:
                state["answered"] = True
                await self._refuse(send)

        try:
            await self.app(scope, counting_receive, guarded_send)
        except Exception:
            if not state["exceeded"]:
                raise
            # приложение споткнулось об обрыв чтения: клиенту все равно уходит 413
        if state["exceeded"] and not state["answered"] and not state["started"]:
            await self._refuse(send)

    @staticmethod
    async def _busy(send):
        await send({"type": "http.response.start", "status": 503, "headers": [
            (b"content-type", b"application/json"), (b"content-length", str(len(_BUSY)).encode()),
            (b"retry-after", RETRY_AFTER.encode()), (b"connection", b"close"), (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": _BUSY})

    @staticmethod
    async def _refuse(send):
        await send({"type": "http.response.start", "status": 413, "headers": [
            (b"content-type", b"application/json"), (b"content-length", str(len(_BODY)).encode()),
            (b"connection", b"close"), (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": _BODY})
