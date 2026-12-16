"""Предел размера тела запроса к API (находка аудита A2-02, решение 136).

FastAPI читает тело в память целиком до проверки модели и до входа; без предела один запрос без входа выводил
службу за MemoryMax. Первый рубеж стоит в Caddy (`request_body max_size`, ops/Caddyfile), этот слой второй: служба
защищена и без Caddy (тесты, запуск вручную, обход по локальному адресу).

Чистый ASGI-слой, не BaseHTTPMiddleware: тело считается на уровне `receive`, до любой модели и зависимости.
- Заявленный Content-Length больше предела: ответ 413, приложение не вызывается, тело не читается.
- Тело без длины (chunked) или с неверной длиной: байты считаются по мере чтения; сверх предела чтение прекращается
  (приложению отдается обрыв соединения), а вместо его ответа уходит 413. Ответ приложения после превышения
  отбрасывается: частичное тело нельзя принимать за целое.
- Только `http`; websocket и lifespan проходят как есть (в приложении их нет).
"""
import json

DEFAULT_LIMIT = 1024 * 1024  # самое большое законное JSON-тело кабинета на порядок меньше (бриф до 40 000 знаков)
IMPORT_LIMIT = 12 * 1024 * 1024  # выписка банка: сам обработчик отвечает 413 после 10 МиБ (finance/importer.MAX_BYTES)

# (метод, точный путь) -> предел. Все остальные маршруты получают DEFAULT_LIMIT. Тот же перечень у Caddy.
OVERRIDES = {("POST", "/api/admin/finance/imports"): IMPORT_LIMIT}

_BODY = json.dumps({"error": "too_large"}).encode()


class BodyLimit:
    def __init__(self, app, default: int = DEFAULT_LIMIT, overrides: dict | None = None):
        self.app = app
        self.default = default
        self.overrides = OVERRIDES if overrides is None else overrides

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
    async def _refuse(send):
        await send({"type": "http.response.start", "status": 413, "headers": [
            (b"content-type", b"application/json"), (b"content-length", str(len(_BODY)).encode()),
            (b"connection", b"close"), (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": _BODY})
