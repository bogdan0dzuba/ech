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
предела выводили службу за MemoryMax=1G. Запрос платит за байты тела по мере прихода (а не по заявленной длине:
иначе заголовок без тела держал бы место до `read_body` Caddy, приемка «сломай» PR 711 на a1569b5); место
освобождается, когда приложение закончило запрос (разбор идет внутри), и при ошибке. Не хватает места: чтение
прекращается, вместо ответа приложения уходит 503 `{"error": "server_busy"}` с Retry-After. Доля одного адреса
(`scope["client"]`: uvicorn берет его из X-Forwarded-For только от 127.0.0.1, Caddy чужой заголовок переписывает)
ограничена SOURCE_BUDGET; единственный запрос адреса может дойти до своего предела, но общий бюджет может отказать
и ему.
Запросы без тела (GET, /health) бюджет не трогают: служба отвечает им всегда.
Счетчики живут в одном процессе uvicorn (один цикл событий, проверка и резерв без await между ними).
"""
import json

DEFAULT_LIMIT = 1024 * 1024  # самое большое законное JSON-тело кабинета на порядок меньше (бриф до 40 000 знаков)
IMPORT_LIMIT = 12 * 1024 * 1024  # выписка банка: сам обработчик отвечает 413 после 10 МиБ (finance/importer.MAX_BYTES)

# Бюджет тел в полете: 16 МиБ пришедших байт дают в худшем случае разбора (x24) около 400 МиБ плюс копии тела у
# Starlette (x2) при базе службы около 120 МиБ и MemoryMax=1G. Доля одного адреса 4 МиБ: один источник занимает
# не больше четверти, обычный кабинет шлет тела в единицы КиБ.
BODY_BUDGET = 16 * 1024 * 1024
SOURCE_BUDGET = 4 * 1024 * 1024
RETRY_AFTER = "5"

# (метод, точный путь) -> предел. Все остальные маршруты получают DEFAULT_LIMIT. Тот же перечень у Caddy.
OVERRIDES = {("POST", "/api/admin/finance/imports"): IMPORT_LIMIT}

_BODY = json.dumps({"error": "too_large"}).encode()
_BUSY = json.dumps({"error": "server_busy"}).encode()  # не «busy»: тот код кабинет читает как «идет много проверок»


class Pool:
    """Счетчик пришедших байт тел в работе: всего, по адресу и число запросов с телом у адреса."""

    def __init__(self, budget: int, source_budget: int):
        self.budget = budget
        self.source_budget = source_budget
        self.in_flight = 0
        self.by_source: dict = {}
        self.requests: dict = {}

    def enter(self, source) -> None:
        self.requests[source] = self.requests.get(source, 0) + 1

    def take(self, source, n: int, limit: int) -> bool:
        mine = self.by_source.get(source, 0)
        # единственный запрос адреса может дойти до своего предела, иначе доля адреса
        cap = max(self.source_budget, limit if self.requests.get(source) == 1 else 0)
        if self.in_flight + n > self.budget or mine + n > cap:
            return False
        self.in_flight += n
        self.by_source[source] = mine + n
        return True

    def leave(self, source, paid: int) -> None:
        self.in_flight -= paid
        left = self.by_source.get(source, 0) - paid
        if left > 0:
            self.by_source[source] = left
        else:
            self.by_source.pop(source, None)
        count = self.requests.get(source, 0) - 1
        if count > 0:
            self.requests[source] = count
        else:
            self.requests.pop(source, None)


class BodyLimit:
    def __init__(self, app, default: int = DEFAULT_LIMIT, overrides: dict | None = None,
                 budget: int = BODY_BUDGET, source_budget: int = SOURCE_BUDGET):
        self.app = app
        self.default = default
        self.overrides = OVERRIDES if overrides is None else overrides
        self.pool = Pool(budget, source_budget)

    def limit_for(self, scope) -> int:
        return self.overrides.get((scope.get("method", ""), scope.get("path", "")), self.default)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self.limit_for(scope)
        for name, value in scope.get("headers", ()):
            if name == b"content-length":
                if value.isdigit() and int(value) > limit:
                    await self._refuse(send)
                    return
                break
        client = scope.get("client")
        source = client[0] if client else ""
        # paid: сколько байт этот запрос взял из бюджета; entered: адрес посчитан после первого байта тела
        # (запрос без тела бюджет и счет запросов адреса не трогает)
        state = {"seen": 0, "exceeded": False, "busy": False, "answered": False, "started": False,
                 "paid": 0, "entered": False}
        try:
            await self._run(scope, receive, send, limit, source, state)
        finally:
            if state["entered"]:
                self.pool.leave(source, state["paid"])

    async def _run(self, scope, receive, send, limit, source, state):
        pool = self.pool

        async def counting_receive():
            if state["exceeded"]:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                n = len(message.get("body", b""))
                state["seen"] += n
                if state["seen"] > limit:
                    state["exceeded"] = True
                    return {"type": "http.disconnect"}
                # плата за пришедшие байты: заголовок без тела места не занимает
                if n:
                    if not state["entered"]:
                        state["entered"] = True
                        pool.enter(source)
                    if not pool.take(source, n, limit):
                        state["exceeded"] = state["busy"] = True
                        return {"type": "http.disconnect"}
                    state["paid"] += n
            return message

        async def refuse():
            await (self._busy(send) if state["busy"] else self._refuse(send))

        async def guarded_send(message):
            if not state["exceeded"]:
                state["started"] = state["started"] or message["type"] == "http.response.start"
                await send(message)
                return
            if not state["answered"] and not state["started"]:
                state["answered"] = True
                await refuse()

        try:
            await self.app(scope, counting_receive, guarded_send)
        except Exception:
            if not state["exceeded"]:
                raise
            # приложение споткнулось об обрыв чтения: клиенту все равно уходит 413 или 503
        if state["exceeded"] and not state["answered"] and not state["started"]:
            state["answered"] = True
            await refuse()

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
