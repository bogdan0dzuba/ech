"""Ограничитель запросов по адресу источника и приоритет вошедших (остаток A2-02, Issue #715, решение 737).

Что было: после предела тела (решение 135) и бюджета тел в полете (Issue #647) число запросов в единицу времени
нигде не ограничивалось. У открытых маршрутов (`/auth/*` до входа, `/public/*`) общего ограничителя по адресу не
было (в стандартном Caddy такого модуля нет, у бесплатного аудита свои лимиты по домену, решение 59). Один адрес
гнал запросы с такой скоростью, с какой их принимает служба, и каждый доходил до разбора и базы.

Что делает этот слой: чистый ASGI, снаружи BodyLimit и внутри CORS (ответ 429 несет заголовки CORS). Отказ
выдается до чтения тела и до приложения. Счетчик по окну в 60 секунд на пару (источник, ступень):
- `anon_open`: человек без проверенной сессии на изменяющем запросе к `/auth/*`, `/public/*`, `/access-link/*` и на
  возврате Яндекса (в нем обмен кода у Яндекса): 120 в минуту. Это входы и создание проверок аудита, у которых свои
  лимиты в базе: слой лишь не дает дойти до базы тем, кто гонит запросы сотнями.
- `anon`: остальные запросы без проверенной сессии: 300 в минуту (кабинет шлет десятки запросов при открытии
  страницы, 300 это запас на несколько человек за одним адресом).
- Для источника IPv6 дополнительно счетчик сети /48 с лимитом в 8 раз выше (NET_FACTOR): одна /48 это 65 536 сетей /64,
  без него смена /64 давала бы новые лимиты.
- `user`: запросы с проверенной сессией: 1500 в минуту. Счетчики свои: поток анонимных запросов с того же адреса
  не лишает вошедших места (общий офисный адрес). Изменяющие запросы вошедших к `/auth/*` и `/public/*` идут по
  ступени `user_open` с тем же малым лимитом 120: сессия не пропуск мимо лимита входов.
- Порядок проверок: сначала счетчик сети /48 без записи, потом счетчик /64, и только принятый запрос записывается в
  сеть. Отказанные запросы ключей не создают и счетчик сети не тратят (иначе одна /48 вытесняла бы чужие ключи).
`/health` и запросы не http (lifespan) не считаются: проверку здоровья после выката ограничитель не трогает.

Источник: `scope["client"]` (uvicorn берет его из X-Forwarded-For только от 127.0.0.1, Caddy чужой заголовок
переписывает). IPv6 считается по сети /64 (абоненту выдают целую сеть, иначе смена адреса внутри /64 обнуляла бы
счетчик), IPv4-адрес в записи IPv6 (::ffff:a.b.c.d) как IPv4. Нет адреса или он не разобран: общая корзина на
все такие запросы.

Живые сессии. Слой в базу не ходит. Набор `sessions` содержит все живые сессии (SHA-256 значения cookie, вид user или
admin, id пользователя, срок самой сессии): при запуске службы его заполняет `auth_service.load_sessions` из базы, новые
сессии заносит `create_session`, срок продлевает проверка сессии приложением (`user_for_session`), а выход, отклоненная
или просроченная сессия, выход на всех устройствах, отключение, снятие роли и удаление аккаунта убирают запись
(`forget`, `forget_user`). Cookie, которого в наборе нет, не живая сессия: выдуманные cookie ничего не стоят атакующему
и ничего не дают (ни приоритета, ни обращения к базе: приемка PR 737, С1 и С3). Набор в памяти одного процесса (служба
одна); сессию, закрытую вне службы (например команда сброса TOTP или исполнение удаления данных `python -m
echo_api.client_delete apply` на сервере), он держит до ее срока или до первого запроса с ней (приложение ее отклонит и
уберет): доступа это не дает, права проверяет база на каждом запросе. Не загрузилось при запуске (база недоступна):
служба повторяет загрузку в фоне, пока она не удастся (`main.py`), а до тех пор люди без записи считаются анонимными,
пока приложение не проверит их сессию. У одного человека в наборе не больше USER_SESSIONS самых свежих сессий, лишняя
давняя вытесняется. Больше KNOWN_MAX живых сессий: загружаются самые свежие по последнему запросу. Тот же набор дает
BodyLimit приоритет бюджета тел вошедшим и отдельный пул выписки банка администраторам.

Журнал: ни адресов, ни cookie (журнал Actions публичный). Первый отказ виден сразу, дальше не чаще раза в минуту
строка «ограничитель запросов: отказов: N» (счет с прошлой строки).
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
from contextlib import contextmanager
from urllib.parse import urlencode

from echo_api.config import get_settings

log = logging.getLogger("echo_api.source_limit")

SESSION_COOKIE = "echo_session"  # то же имя, что auth_routes.SESSION_COOKIE (модуль не импортируется: цикл)
WINDOW = 60
LIMIT_ANON_OPEN = 120
LIMIT_ANON = 300
LIMIT_USER = 1500
NET_FACTOR = 8             # лимит сети IPv6 /48 в числе лимитов одной /64
MAX_KEYS = 50_000          # пар (источник, ступень) в памяти: около 330 байт каждая
KNOWN_TTL = 600            # секунд записи по умолчанию (приложение ставит срок самой сессии)
KNOWN_MAX = 100_000        # живых сессий в памяти: до 660 байт каждая
USER_SESSIONS = 20         # из них не больше стольких у одного человека (Issue #775): один не занимает весь набор
EXEMPT_PATHS = ("/health",)
OPEN_PREFIXES = ("/auth/", "/public/", "/access-link/")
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

    def __init__(self, ttl: int = KNOWN_TTL, cap: int = KNOWN_MAX, clock=time.monotonic,
                 per_user: int = USER_SESSIONS):
        self.ttl, self.cap, self.clock, self.per_user = ttl, cap, clock, per_user
        self._items: OrderedDict = OrderedDict()
        self._by_user: dict = {}  # id пользователя -> ключи его сессий по давности проверки (dict без значений)
        self._gone: tuple | None = None  # идет загрузка из базы: (снятые ключи, снятые пользователи)
        self._lock = threading.Lock()

    @staticmethod
    def _key(raw: str) -> bytes:
        return hashlib.sha256(raw.encode()).digest()

    def _drop(self, key: bytes) -> None:
        found = self._items.pop(key, None)
        if found is not None and found[2] is not None:
            keys = self._by_user.get(found[2])
            if keys is not None:
                keys.pop(key, None)
                if not keys:
                    del self._by_user[found[2]]

    def mark(self, raw: str | None, admin: bool = False, user_id=None, ttl: float | None = None) -> None:
        if raw:
            self.mark_hash(self._key(raw), admin, user_id, ttl)

    def mark_hash(self, key: bytes, admin: bool = False, user_id=None, ttl: float | None = None) -> None:
        """Запись по SHA-256 значения cookie (так сессии хранит база). ttl: секунд до конца сессии."""
        now = self.clock()
        with self._lock:
            self._put(key, ("admin" if admin else "user", now + (self.ttl if ttl is None else ttl), user_id))

    def _put(self, key: bytes, value: tuple) -> None:
        self._drop(key)  # заново в конец: порядок = давность последней проверки
        self._items[key] = value
        if value[2] is not None:
            keys = self._by_user.setdefault(value[2], {})
            keys[key] = None
            while len(keys) > self.per_user:  # лишняя это давняя сессия того же человека, чужие не трогаем
                self._drop(next(iter(keys)))
        while len(self._items) > self.cap:
            self._drop(next(iter(self._items)))

    @contextmanager
    def loading(self):
        """Окно загрузки из базы, пока служба уже отвечает на запросы: сессии, снятые после начала чтения, `load`
        не вернет. Снятые до открытия окна, но еще не зафиксированные в базе, вернуться могут (только приоритет, права
        проверяет база; решение __PR__)."""
        with self._lock:
            self._gone = (set(), set())
        try:
            yield
        finally:
            with self._lock:
                self._gone = None

    def load(self, rows) -> None:
        """Влить прочитанные из базы сессии (ключ, admin, id пользователя, секунд до конца), свежие первыми, внутри
        `loading`. Они встают раньше занесенных приложением за это время: те свежее и при переполнении остаются."""
        now = self.clock()
        with self._lock:
            assert self._gone is not None, "load вызывается внутри loading"
            gone_keys, gone_users = self._gone
            marked = list(self._items.items())
            self._items.clear()
            self._by_user.clear()
            for key, admin, user_id, ttl in reversed(rows):
                if key not in gone_keys and user_id not in gone_users:
                    self._put(key, ("admin" if admin else "user", now + ttl, user_id))
            for key, value in marked:
                self._put(key, value)

    def _forget_key(self, key: bytes) -> None:
        if self._gone is not None:
            self._gone[0].add(key)
        self._drop(key)

    def forget(self, raw: str | None) -> None:
        if raw:
            with self._lock:
                self._forget_key(self._key(raw))

    def forget_hash(self, key: bytes) -> None:
        """Снять одну сессию по SHA-256 cookie (завершение одного сеанса в настройках, Issue #889)."""
        with self._lock:
            self._forget_key(key)

    def forget_user(self, user_id) -> None:
        """Снять приоритет у всех сессий пользователя (выход везде, отключение, удаление)."""
        with self._lock:
            if self._gone is not None:
                self._gone[1].add(user_id)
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
                 clock=time.monotonic):
        self.app = app
        self.counters = counters if counters is not None else shared_counters
        self.limit_anon_open, self.limit_anon, self.limit_user = limits
        self.clock = clock
        self._rejected, self._since = 0, None

    def tier(self, scope, signed: bool) -> tuple[str, int]:
        path, method = scope.get("path", ""), scope.get("method", "")
        open_write = path.startswith(OPEN_PREFIXES) and (method not in SAFE_METHODS or path in OPEN_GET_PATHS)
        if signed:
            # вошедший на входах и публичных маршрутах: тот же малый лимит, что у анонимного (его сессию нельзя
            # использовать как пропуск мимо лимита входов), но счетчик свой
            return ("user_open", self.limit_anon_open) if open_write else ("user", self.limit_user)
        return ("anon_open", self.limit_anon_open) if open_write else ("anon", self.limit_anon)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") in EXEMPT_PATHS:
            await self.app(scope, receive, send)
            return
        source = scope_source(scope)
        tier, limit = self.tier(scope, bool(session_kind(scope)))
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
