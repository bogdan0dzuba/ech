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
ограничена SOURCE_BUDGET (предел одного тела в общем пуле DEFAULT_LIMIT меньше доли адреса, поэтому один запрос адреса
всегда помещается в долю; общий бюджет может отказать и ему).
Запросы без тела (GET, /health) бюджет не трогают: служба отвечает им всегда.
Счетчики живут в одном процессе uvicorn (один цикл событий, проверка и резерв без await между ними).

Остаток по Issue #715 (решение 737):
- Приоритет вошедших. Запросы без проверенной сессии (`source_limit.sessions`; ее ставит приложение после проверки по
  базе, а слой ограничителя проверяет по базе cookie, которого в наборе нет; выдуманный cookie в набор не попадает)
  ограничены трижды: тело не больше ANON_LIMIT (64 КиБ: входы, заявки аудита, вебхук Telegram), на источник
  ANON_SOURCE_BUDGET, на сеть (IPv4 /24, IPv6 /48) ANON_NET_BUDGET, всего ANON_BUDGET общего бюджета. Остальное
  место всегда свободно людям с сессией, а два адреса с медленными телами не закрывают вход всем.
  Остаток: источники из четырех и более разных сетей (распределенная атака) все же заполняют анонимную долю.
- Выписка банка вынесена из общего бюджета в свой пул на один запрос (BIG_BUDGET = IMPORT_LIMIT) и открыта только
  администратору с проверенной сессией: ее тело `await request.body()` читает в память целиком (около 2 x 12 МиБ), а
  множитель разбора JSON к ней не относится. Остальные (без сессии, клиенты) получают на этом маршруте обычный предел
  DEFAULT_LIMIT и платят из общего бюджета: 16 МиБ «выписок» от посторонних общий бюджет больше не закрывают.
  Параллельная вторая выписка получает 503 `server_busy`. Администратора, которого после перезапуска службы нет в
  наборе, слой ограничителя проверяет по базе до этого слоя, поэтому выписка проходит и сразу после перезапуска.
- Адрес: сеть IPv6 /64 (`source_limit.source_key`), а не отдельный адрес: абоненту выдают целую сеть, иначе 4 МиБ доли
  умножались бы на 2^64 адресов.
"""
import json

from echo_api.source_limit import body_net, scope_source, session_kind

DEFAULT_LIMIT = 1024 * 1024  # самое большое законное JSON-тело кабинета на порядок меньше (бриф до 40 000 знаков)
IMPORT_LIMIT = 12 * 1024 * 1024  # выписка банка: сам обработчик отвечает 413 после 10 МиБ (finance/importer.MAX_BYTES)

# Бюджет тел в полете: 16 МиБ пришедших байт дают в худшем случае разбора (x24) около 400 МиБ плюс копии тела у
# Starlette (x2) при базе службы около 120 МиБ и MemoryMax=1G. Доля одного адреса 4 МиБ: один источник занимает
# не больше четверти, обычный кабинет шлет тела в единицы КиБ.
BODY_BUDGET = 16 * 1024 * 1024
SOURCE_BUDGET = 4 * 1024 * 1024
# Запросы без проверенной сессии (входы, заявки аудита, вебхук Telegram: тела до единиц КиБ, у вебхука до 64 КиБ):
# тело не больше ANON_LIMIT, на источник ANON_SOURCE_BUDGET, на сеть (IPv4 /24, IPv6 /48) ANON_NET_BUDGET, всего
# ANON_BUDGET. Нужно три границы: два адреса с медленными телами не должны занять весь анонимный бюджет и закрыть
# вход всем (приемка «сломай» PR 737, С2).
ANON_LIMIT = 64 * 1024
ANON_SOURCE_BUDGET = 256 * 1024
ANON_NET_BUDGET = 1024 * 1024
ANON_BUDGET = 4 * 1024 * 1024
BIG_BUDGET = IMPORT_LIMIT      # свой пул большого тела: один запрос выписки в работе
RETRY_AFTER = "5"

# (метод, точный путь) -> предел. Все остальные маршруты получают DEFAULT_LIMIT. Тот же перечень у Caddy.
OVERRIDES = {("POST", "/api/admin/finance/imports"): IMPORT_LIMIT}

_BODY = json.dumps({"error": "too_large"}).encode()
_BUSY = json.dumps({"error": "server_busy"}).encode()  # не «busy»: тот код кабинет читает как «идет много проверок»


class Pool:
    """Счетчик пришедших байт тел в работе: всего, по адресу и отдельно у запросов без проверенной сессии (всего, по
    адресу и по сети)."""

    def __init__(self, budget: int, source_budget: int, anon_budget: int | None = None,
                 anon_source_budget: int | None = None, anon_net_budget: int | None = None):
        self.budget = budget
        self.source_budget = source_budget
        self.anon_budget = budget if anon_budget is None else anon_budget
        self.anon_source_budget = source_budget if anon_source_budget is None else anon_source_budget
        self.anon_net_budget = self.anon_budget if anon_net_budget is None else anon_net_budget
        self.in_flight = 0
        self.anon_in_flight = 0
        self.by_source: dict = {}
        self.anon_by_source: dict = {}
        self.anon_by_net: dict = {}

    def take(self, source, n: int, anon: bool = False, net=None) -> bool:
        mine = self.by_source.get(source, 0)
        if self.in_flight + n > self.budget or mine + n > self.source_budget:
            return False
        if anon and (self.anon_in_flight + n > self.anon_budget
                     or self.anon_by_source.get(source, 0) + n > self.anon_source_budget
                     or self.anon_by_net.get(net, 0) + n > self.anon_net_budget):
            return False
        self.in_flight += n
        self.by_source[source] = mine + n
        if anon:
            self.anon_in_flight += n
            self.anon_by_source[source] = self.anon_by_source.get(source, 0) + n
            self.anon_by_net[net] = self.anon_by_net.get(net, 0) + n
        return True

    @staticmethod
    def _sub(table: dict, key, paid: int) -> None:
        left = table.get(key, 0) - paid
        if left > 0:
            table[key] = left
        else:
            table.pop(key, None)

    def leave(self, source, paid: int, anon: bool = False, net=None) -> None:
        self.in_flight -= paid
        self._sub(self.by_source, source, paid)
        if anon:
            self.anon_in_flight -= paid
            self._sub(self.anon_by_source, source, paid)
            self._sub(self.anon_by_net, net, paid)


class BodyLimit:
    def __init__(self, app, default: int = DEFAULT_LIMIT, overrides: dict | None = None,
                 budget: int = BODY_BUDGET, source_budget: int = SOURCE_BUDGET, anon_budget: int = ANON_BUDGET,
                 big_budget: int = BIG_BUDGET, anon_limit: int = ANON_LIMIT,
                 anon_source_budget: int = ANON_SOURCE_BUDGET, anon_net_budget: int = ANON_NET_BUDGET):
        self.app = app
        self.default = default
        self.overrides = OVERRIDES if overrides is None else overrides
        self.anon_limit = anon_limit
        self.pool = Pool(budget, source_budget, anon_budget, anon_source_budget, anon_net_budget)
        self.big = Pool(big_budget, big_budget)  # большое тело (выписка банка): один запрос, только администратору

    def route(self, scope, kind) -> tuple[int, Pool]:
        """Предел тела и пул запроса. Исключение из OVERRIDES получает только администратор с проверенной сессией."""
        limit = self.overrides.get((scope.get("method", ""), scope.get("path", "")))
        if limit is not None and limit > self.default and kind == "admin":
            return limit, self.big
        return (self.default if kind else min(self.default, self.anon_limit)), self.pool

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        kind = session_kind(scope)
        limit, pool = self.route(scope, kind)
        for name, value in scope.get("headers", ()):
            if name == b"content-length":
                if value.isdigit() and int(value) > limit:
                    await self._refuse(send)
                    return
                break
        source = scope_source(scope)
        # paid: сколько байт этот запрос взял из бюджета; entered: запрос платил хотя бы за один байт
        # (запрос без тела бюджет не трогает)
        state = {"seen": 0, "exceeded": False, "busy": False, "answered": False, "started": False,
                 "paid": 0, "entered": False, "anon": kind is None, "pool": pool, "net": body_net(source)}
        try:
            await self._run(scope, receive, send, limit, source, state)
        finally:
            if state["entered"]:
                pool.leave(source, state["paid"], state["anon"], state["net"])

    async def _run(self, scope, receive, send, limit, source, state):
        pool = state["pool"]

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
                    if not pool.take(source, n, state["anon"], state["net"]):
                        state["exceeded"] = state["busy"] = True
                        return {"type": "http.disconnect"}
                    state["entered"] = True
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
