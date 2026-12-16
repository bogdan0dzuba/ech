"""Ограничитель запросов по адресу источника и приоритет вошедших (остаток A2-02, Issue #715, решение 737).

Что было: после предела тела (решение 135) и бюджета тел в полете (Issue #647) число запросов в единицу времени
нигде не ограничивалось. У открытых маршрутов (`/auth/*` до входа, `/public/*`) общего ограничителя по адресу не
было (в стандартном Caddy такого модуля нет, у бесплатного аудита свои лимиты по домену, решение 59). Один адрес
гнал запросы с такой скоростью, с какой их принимает служба, и каждый доходил до разбора и базы.

Что делает этот слой: чистый ASGI, снаружи BodyLimit и внутри CORS (ответ 429 несет заголовки CORS). Отказ
выдается до чтения тела и до приложения. Счетчик по окну в 60 секунд на пару (источник, ступень):
- `anon_open`: человек без проверенной сессии на изменяющем запросе к `/auth/*` и `/public/*` и на возврате
  Яндекса (в нем обмен кода у Яндекса): 120 в минуту. Это входы и создание проверок аудита, у которых свои лимиты
  в базе: слой лишь не дает дойти до базы тем, кто гонит запросы сотнями.
- `anon`: остальные запросы без проверенной сессии: 300 в минуту (кабинет шлет десятки запросов при открытии
  страницы, 300 это запас на несколько человек за одним адресом).
- Для источника IPv6 дополнительно счетчик сети /48 с лимитом в 8 раз выше (NET_FACTOR): одна /48 это 65 536 сетей /64,
  без него смена /64 давала бы новые лимиты.
- `user`: запросы с проверенной сессией: 1500 в минуту. Счетчики свои: поток анонимных запросов с того же адреса
  не лишает вошедших места (общий офисный адрес).
`/health` и запросы не http (lifespan) не считаются: проверку здоровья Caddy и выката ограничитель не трогает.

Источник: `scope["client"]` (uvicorn берет его из X-Forwarded-For только от 127.0.0.1, Caddy чужой заголовок
переписывает). IPv6 считается по сети /64 (абоненту выдают целую сеть, иначе смена адреса внутри /64 обнуляла бы
счетчик), IPv4-адрес в записи IPv6 (::ffff:a.b.c.d) как IPv4. Нет адреса или он не разобран: общая корзина на
все такие запросы.

Проверенная сессия: слой не ходит в базу. Сессию, которую приложение только что проверило по базе
(`auth_service.user_for_session`), оно записывает в `sessions` (по SHA-256 значения cookie, не по самому значению,
на 10 минут после последней проверки); слой сверяет с этим набором cookie запроса. Выдуманный cookie в набор не
попадает: приоритет нельзя получить, не имея живой сессии. Набор живет в памяти одного процесса (служба одна),
после перезапуска он пуст: первый же запрос человека с сессией возвращает ему приоритет. Тот же набор дает
BodyLimit приоритет бюджета тел вошедшим и отдельный пул выписки банка администраторам.

Журнал: ни адресов, ни cookie (журнал Actions публичный). Не чаще раза в минуту одна строка «отказов за минуту: N».
Счетчики в памяти одного процесса; число ключей ограничено: самые старые вытесняются (их счетчик обнуляется, новые
источники не блокируются).
"""
import hashlib
import ipaddress
import json
import logging
import threading
import time
from collections import OrderedDict

log = logging.getLogger("echo_api.source_limit")

SESSION_COOKIE = "echo_session"  # то же имя, что auth_routes.SESSION_COOKIE (модуль не импортируется: цикл)
WINDOW = 60
LIMIT_ANON_OPEN = 120
LIMIT_ANON = 300
LIMIT_USER = 1500
NET_FACTOR = 8             # лимит сети IPv6 /48 в числе лимитов одной /64
MAX_KEYS = 50_000          # пар (источник, ступень) в памяти: ~200 байт каждая
KNOWN_TTL = 600            # секунд приоритета после последней проверки сессии
KNOWN_MAX = 20_000
EXEMPT_PATHS = ("/health",)
OPEN_PREFIXES = ("/auth/", "/public/")
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
OPEN_GET_PATHS = ("/auth/yandex/callback",)  # обмен кода у Яндекса и запись в базу: считаем как изменяющий запрос


def source_key(ip) -> str:
    """Единица ограничения: IPv4-адрес, сеть IPv6 /64 или пустая строка (нет адреса, адрес не разобран)."""
    try:
        addr = ipaddress.ip_address((ip or "").strip())
    except ValueError:
        return ""
    addr = getattr(addr, "ipv4_mapped", None) or addr  # ::ffff:1.2.3.4 это IPv4-адрес, а не сеть
    if addr.version == 6:
        return str(ipaddress.ip_network("%s/64" % addr, strict=False).network_address)
    return str(addr)


def scope_source(scope) -> str:
    client = scope.get("client")
    return source_key(client[0]) if client else ""


def network48(key: str) -> str | None:
    """Сеть /48 для источника IPv6 (ключ из source_key) или None: у IPv4 и общей корзины второго уровня нет. Одна /48
    это 65 536 сетей /64: без второго уровня смена /64 давала бы новые лимиты (так же у лимита аудита, решение 59)."""
    if ":" not in key:
        return None
    return str(ipaddress.ip_network("%s/48" % key, strict=False).network_address)


class Sessions:
    """Проверенные приложением сессии: ключ SHA-256 значения cookie, значение (вид, срок). Вид: "user" или "admin".
    mark и forget зовут потоки запросов (синхронные зависимости FastAPI), kind зовет слой в цикле событий:
    нужна блокировка."""

    def __init__(self, ttl: int = KNOWN_TTL, cap: int = KNOWN_MAX, clock=time.monotonic):
        self.ttl, self.cap, self.clock = ttl, cap, clock
        self._items: OrderedDict = OrderedDict()
        self._lock = threading.Lock()

    @staticmethod
    def _key(raw: str) -> bytes:
        return hashlib.sha256(raw.encode()).digest()

    def mark(self, raw: str | None, admin: bool = False) -> None:
        if not raw:
            return
        key, now = self._key(raw), self.clock()
        with self._lock:
            self._items.pop(key, None)  # заново в конец: порядок = давность последней проверки
            self._items[key] = ("admin" if admin else "user", now + self.ttl)
            while len(self._items) > self.cap:
                self._items.popitem(last=False)

    def forget(self, raw: str | None) -> None:
        if raw:
            with self._lock:
                self._items.pop(self._key(raw), None)

    def kind(self, raw: str | None) -> str | None:
        if not raw:
            return None
        key = self._key(raw)
        with self._lock:
            found = self._items.get(key)
            if found is None:
                return None
            if found[1] <= self.clock():
                del self._items[key]
                return None
            return found[0]

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


sessions = Sessions()


def session_cookie(scope) -> str | None:
    """Значение cookie сессии из заголовков запроса (без разбора остальных cookie)."""
    for name, value in scope.get("headers", ()):
        if name == b"cookie":
            for part in value.decode("latin-1").split(";"):
                key, _, val = part.strip().partition("=")
                if key == SESSION_COOKIE:
                    return val
    return None


def session_kind(scope) -> str | None:
    return sessions.kind(session_cookie(scope))


class Counters:
    """Счетчики окна: ключ (источник, ступень) -> [начало окна, число запросов]. Фиксированное окно: на стыке двух окон
    возможен двойной всплеск, для защиты от потока запросов этого достаточно."""

    def __init__(self, window: int = WINDOW, cap: int = MAX_KEYS, clock=time.monotonic):
        self.window, self.cap, self.clock = window, cap, clock
        self._hits: OrderedDict = OrderedDict()

    def reset(self) -> None:
        self._hits.clear()

    def hit(self, key, limit: int) -> int | None:
        """None: запрос принят. Число: секунд до конца окна (Retry-After)."""
        now = self.clock()
        slot = self._hits.get(key)
        if slot is None or now - slot[0] >= self.window:
            if slot is None and len(self._hits) >= self.cap:
                self._hits.popitem(last=False)  # самый давний ключ теряет счетчик, новый источник не блокируется
            slot = [now, 0]
            self._hits[key] = slot
        self._hits.move_to_end(key)
        if slot[1] >= limit:
            return max(1, int(self.window - (now - slot[0])) + 1)
        slot[1] += 1
        return None


shared_counters = Counters()  # общие счетчики процесса: слой создает Starlette, тесты сбрасывают их между тестами


class RateLimit:
    def __init__(self, app, counters: Counters | None = None, limits: tuple = (LIMIT_ANON_OPEN, LIMIT_ANON, LIMIT_USER),
                 clock=time.monotonic):
        self.app = app
        self.counters = counters if counters is not None else shared_counters
        self.limit_anon_open, self.limit_anon, self.limit_user = limits
        self.clock = clock
        self._rejected, self._since = 0, None

    def tier(self, scope) -> tuple[str, int]:
        if session_kind(scope):
            return "user", self.limit_user
        path, method = scope.get("path", ""), scope.get("method", "")
        if path.startswith(OPEN_PREFIXES) and (method not in SAFE_METHODS or path in OPEN_GET_PATHS):
            return "anon_open", self.limit_anon_open
        return "anon", self.limit_anon

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") in EXEMPT_PATHS:
            await self.app(scope, receive, send)
            return
        tier, limit = self.tier(scope)
        source = scope_source(scope)
        wait = self.counters.hit((source, tier), limit)
        net = network48(source)
        if wait is None and net is not None:
            # свой ключ ступени: адрес сети /48 совпадает с адресом первой /64 внутри нее
            wait = self.counters.hit((net, "net48:" + tier), limit * NET_FACTOR)
        if wait is None:
            await self.app(scope, receive, send)
            return
        self._note_rejected()
        body = json.dumps({"error": "rate_limited", "retry_after": wait}).encode()
        await send({"type": "http.response.start", "status": 429, "headers": [
            (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
            (b"retry-after", str(wait).encode()), (b"connection", b"close"), (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": body})

    def _note_rejected(self) -> None:
        self._rejected += 1
        now = self.clock()
        if self._since is None or now - self._since >= 60:  # первый отказ виден сразу, дальше не чаще раза в минуту
            log.warning("ограничитель запросов: отказов: %d", self._rejected)  # без адресов и cookie
            self._rejected, self._since = 0, now
