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
  не лишает вошедших места (общий офисный адрес). Изменяющие запросы вошедших к `/auth/*` и `/public/*` идут по
  ступени `user_open` с тем же малым лимитом 120: сессия не пропуск мимо лимита входов.
- Порядок проверок: сначала счетчик сети /48 без записи, потом счетчик /64, и только принятый запрос записывается в
  сеть. Отказанные запросы ключей не создают и счетчик сети не тратят (иначе одна /48 вытесняла бы чужие ключи).
`/health` и запросы не http (lifespan) не считаются: проверку здоровья Caddy и выката ограничитель не трогает.

Источник: `scope["client"]` (uvicorn берет его из X-Forwarded-For только от 127.0.0.1, Caddy чужой заголовок
переписывает). IPv6 считается по сети /64 (абоненту выдают целую сеть, иначе смена адреса внутри /64 обнуляла бы
счетчик), IPv4-адрес в записи IPv6 (::ffff:a.b.c.d) как IPv4. Нет адреса или он не разобран: общая корзина на
все такие запросы.

Проверенная сессия. Сессию, которую приложение проверило по базе (`auth_service.user_for_session`, выдача сессии),
оно записывает в `sessions` (по SHA-256 значения cookie, не по самому значению, с видом, id пользователя и сроком 10
минут после последней проверки); слой сверяет с этим набором cookie запроса. Нет в наборе (после перезапуска службы,
через 10 минут без запросов): слой один раз спрашивает базу через `verifier` (`auth_service.peek_session`, без побочных
эффектов), в пуле потоков, не дольше VERIFY_TIMEOUT, не больше VERIFY_PARALLEL проверок одновременно; база недоступна
или медленна: запрос идет как анонимный. Неудачные проверки считаются на источник (VERIFY_FAIL_LIMIT в минуту), успешные
нет: поток выдуманных cookie с общего адреса не лишает человека с живой сессией приоритета (приемка PR 737, С1).
Выдуманный cookie приоритета не получает. Выход, отключение, снятие роли и удаление аккаунта убирают все сессии
человека (`forget_user`). Набор живет в памяти одного процесса (служба одна). Тот же набор дает BodyLimit приоритет
бюджета тел вошедшим и отдельный пул выписки банка администраторам.

Журнал: ни адресов, ни cookie (журнал Actions публичный). Первый отказ виден сразу, дальше не чаще раза в минуту
строка «ограничитель запросов: отказов: N» (счет с прошлой строки).
Счетчики в памяти одного процесса; число ключей ограничено: самые старые вытесняются (их счетчик обнуляется, новые
источники не блокируются).
"""
import asyncio
import hashlib
import ipaddress
import json
import logging
import threading
import time
from collections import OrderedDict
from urllib.parse import urlencode

from starlette.concurrency import run_in_threadpool

from echo_api.config import get_settings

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
VERIFY_FAIL_LIMIT = 4 * LIMIT_ANON  # неудачных проверок по базе в минуту на источник, дальше cookie считается чужим
VERIFY_PARALLEL = 8        # проверок сессии по базе одновременно во всем процессе
VERIFY_TIMEOUT = 2.0       # секунд ожидания базы: дольше человек считается анонимным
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


def body_net(key: str) -> str:
    """Сеть для общей доли запросов без сессии в бюджете тел: IPv6 /48, IPv4 /24 (пустой ключ: общая корзина). Несколько
    адресов одной сети не набирают долю по числу адресов (приемка «сломай» PR 737)."""
    if not key:
        return ""
    if ":" in key:
        return network48(key) or ""
    return str(ipaddress.ip_network("%s/24" % key, strict=False).network_address)


class Sessions:
    """Проверенные сессии: ключ SHA-256 значения cookie, значение (вид, срок, id пользователя). Вид: "user" или "admin".
    mark и forget зовут потоки запросов (синхронные зависимости FastAPI), kind зовет слой в цикле событий: нужна
    блокировка. Указатель по пользователю нужен, чтобы выход со всех устройств, отключение и удаление пользователя
    снимали приоритет у всех его сессий сразу, а не через 10 минут."""

    def __init__(self, ttl: int = KNOWN_TTL, cap: int = KNOWN_MAX, clock=time.monotonic):
        self.ttl, self.cap, self.clock = ttl, cap, clock
        self._items: OrderedDict = OrderedDict()
        self._by_user: dict = {}
        self._lock = threading.Lock()

    @staticmethod
    def _key(raw: str) -> bytes:
        return hashlib.sha256(raw.encode()).digest()

    def _drop(self, key: bytes) -> None:
        found = self._items.pop(key, None)
        if found is not None and found[2] is not None:
            keys = self._by_user.get(found[2])
            if keys is not None:
                keys.discard(key)
                if not keys:
                    del self._by_user[found[2]]

    def mark(self, raw: str | None, admin: bool = False, user_id=None) -> None:
        if not raw:
            return
        key, now = self._key(raw), self.clock()
        with self._lock:
            self._drop(key)  # заново в конец: порядок = давность последней проверки
            self._items[key] = ("admin" if admin else "user", now + self.ttl, user_id)
            if user_id is not None:
                self._by_user.setdefault(user_id, set()).add(key)
            while len(self._items) > self.cap:
                self._drop(next(iter(self._items)))

    def forget(self, raw: str | None) -> None:
        if raw:
            with self._lock:
                self._drop(self._key(raw))

    def forget_user(self, user_id) -> None:
        """Снять приоритет у всех сессий пользователя (выход везде, отключение, удаление)."""
        with self._lock:
            for key in list(self._by_user.get(user_id, ())):
                self._drop(key)

    def kind(self, raw: str | None) -> str | None:
        if not raw:
            return None
        key = self._key(raw)
        with self._lock:
            found = self._items.get(key)
            if found is None:
                return None
            if found[1] <= self.clock():
                self._drop(key)
                return None
            return found[0]

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._by_user.clear()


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

    def peek(self, key, limit: int) -> int | None:
        """Как hit, но ничего не считает и не создает ключ: None если место есть, иначе секунды до конца окна."""
        slot = self._hits.get(key)
        if slot is None or self.clock() - slot[0] >= self.window or slot[1] < limit:
            return None
        return max(1, int(self.window - (self.clock() - slot[0])) + 1)

    def bump(self, key) -> None:
        now = self.clock()
        slot = self._hits.get(key)
        if slot is None or now - slot[0] >= self.window:
            if slot is None and len(self._hits) >= self.cap:
                self._hits.popitem(last=False)  # самый давний ключ теряет счетчик, новый источник не блокируется
            slot = [now, 0]
            self._hits[key] = slot
        self._hits.move_to_end(key)
        slot[1] += 1

    def hit(self, key, limit: int) -> int | None:
        """None: запрос принят и посчитан. Число: секунд до конца окна (Retry-After), счетчик не растет."""
        wait = self.peek(key, limit)
        if wait is None:
            self.bump(key)
        return wait


shared_counters = Counters()  # общие счетчики процесса: слой создает Starlette, тесты сбрасывают их между тестами


class RateLimit:
    def __init__(self, app, counters: Counters | None = None, limits: tuple = (LIMIT_ANON_OPEN, LIMIT_ANON, LIMIT_USER),
                 clock=time.monotonic, verifier=None):
        """verifier(raw) -> (admin: bool, user_id) | None: проверка cookie по базе без побочных эффектов (синхронная,
        идет в пуле потоков). Нужна для сессии, которой нет в `sessions`: после перезапуска службы и через 10 минут
        без запросов человека с живой сессией слой иначе принимал бы за анонимного."""
        self.app = app
        self.counters = counters if counters is not None else shared_counters
        self.limit_anon_open, self.limit_anon, self.limit_user = limits
        self.clock = clock
        self.verifier = verifier
        self._gate = threading.Semaphore(VERIFY_PARALLEL)
        self._rejected, self._since = 0, None

    def tier(self, scope, signed: bool) -> tuple[str, int]:
        path, method = scope.get("path", ""), scope.get("method", "")
        open_write = path.startswith(OPEN_PREFIXES) and (method not in SAFE_METHODS or path in OPEN_GET_PATHS)
        if signed:
            # вошедший на входах и публичных маршрутах: тот же малый лимит, что у анонимного (его сессию нельзя
            # использовать как пропуск мимо лимита входов), но счетчик свой
            return ("user_open", self.limit_anon_open) if open_write else ("user", self.limit_user)
        return ("anon_open", self.limit_anon_open) if open_write else ("anon", self.limit_anon)

    def _verify_sync(self, raw: str):
        if not self._gate.acquire(blocking=False):  # база занята проверками: этого человека не проверяем
            return False
        try:
            return self.verifier(raw)
        finally:
            self._gate.release()

    async def _known(self, scope, source: str) -> bool:
        """Есть ли у запроса проверенная сессия. Нет в наборе: один раз спросить базу (число неудач на источник и число
        проверок одновременно ограничены, ответ базы ждем не дольше VERIFY_TIMEOUT)."""
        raw = session_cookie(scope)
        if not raw:
            return False
        if sessions.kind(raw):
            return True
        if self.verifier is None or self.counters.peek((source, "verify_fail"), VERIFY_FAIL_LIMIT) is not None:
            return False
        try:
            found = await asyncio.wait_for(run_in_threadpool(self._verify_sync, raw), VERIFY_TIMEOUT)
        except Exception:  # база недоступна или медленна: человек считается анонимным, запрос пойдет дальше
            return False
        if found is False:
            return False
        if found is None:
            self.counters.bump((source, "verify_fail"))
            return False
        sessions.mark(raw, admin=found[0], user_id=found[1])
        return True

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") in EXEMPT_PATHS:
            await self.app(scope, receive, send)
            return
        source = scope_source(scope)
        tier, limit = self.tier(scope, await self._known(scope, source))
        net = network48(source)
        net_key = (net, "net48:" + tier)  # свой ключ ступени: адрес сети /48 совпадает с адресом первой /64 внутри нее
        # сначала сеть без записи, потом своя /64, и только принятый запрос считается в сети: отказанные запросы не
        # создают ключей и не расходуют общий счетчик (иначе одна /48 вытесняла бы чужие ключи, приемка PR 737)
        wait = self.counters.peek(net_key, limit * NET_FACTOR) if net is not None else None
        if wait is None:
            wait = self.counters.hit((source, tier), limit)
            if wait is None and net is not None:
                self.counters.bump(net_key)
        if wait is None:
            await self.app(scope, receive, send)
            return
        self._note_rejected()
        if scope.get("method") == "GET" and scope.get("path") in OPEN_GET_PATHS:
            await self._redirect_back(send)  # переход браузера: человеку нужна страница, а не сырой JSON
            return
        body = json.dumps({"error": "too_many_requests", "retry_after": wait}).encode()
        await send({"type": "http.response.start", "status": 429, "headers": [
            (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
            (b"retry-after", str(wait).encode()), (b"connection", b"close"), (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": body})

    @staticmethod
    async def _redirect_back(send) -> None:
        """Возврат Яндекса при исчерпанном лимите: на страницу входа, ?auth_error=too_many_requests."""
        url = get_settings().app_origin + "/?" + urlencode({"auth_error": "too_many_requests"})
        await send({"type": "http.response.start", "status": 302, "headers": [
            (b"location", url.encode()), (b"cache-control", b"no-store"), (b"content-length", b"0"),
            (b"connection", b"close")]})
        await send({"type": "http.response.body", "body": b""})

    def _note_rejected(self) -> None:
        self._rejected += 1
        now = self.clock()
        if self._since is None or now - self._since >= 60:  # первый отказ виден сразу, дальше не чаще раза в минуту
            log.warning("ограничитель запросов: отказов: %d", self._rejected)  # без адресов и cookie
            self._rejected, self._since = 0, now
