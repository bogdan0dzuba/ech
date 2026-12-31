"""Адаптер публикации на WordPress: REST API и пароль приложения (Issue #108, решения 19 и 35).

Что делает: создает запись (`POST /wp-json/wp/v2/posts`), сверяет по ключу идемпотентности перед повтором из unknown,
проверяет права пароля приложения. Состояние publication, повторы и расписание остаются у публикатора (#95).

Проверено на живом WordPress 6.5 (локальный, не клиентский), от чего зависит схема:
- мета-поле `echo_key`, не зарегистрированное на сайте через register_meta, WordPress молча отбрасывает, а поиска по мета-полю
  в ядре REST нет. Поэтому ключ надежно хранится только в теле записи: HTML-комментарий `<!-- ref:<токен> -->` (имя без названия сервиса, по нему нельзя собрать список наших клиентов)
  (читателю и роботу не виден, текст не меняет). Токен = HMAC-SHA256(секрет, ключ), 24 hex-символа: номера клиента и статьи
  из ключа в публичный HTML не попадают. Секрет (не короче 32 байт) постоянный: потеря секрета делает сверку старых постов
  невозможной (они остаются unknown и решаются человеком).
- `status=any` не включает корзину: корзина запрашивается отдельно (`status=trash`), slug записи в корзине получает `__trashed`.
- `search=<ключ>` с `context=edit` находит запись по сырому содержимому, даже если клиент сменил slug.
- без авторизации `status=any` дает 400: сверка без доступа не может выдать «ничего нет».

Безопасность:
- Адрес сайта вводит клиент: только https на порту 443, не IP-адрес, имя должно указывать только на публичные адреса
  (защита от обращения к внутренним службам сервера). Адрес разрешается один раз и запрос идет на этот IP с SNI и Host
  исходного имени, поэтому подмена DNS между проверкой и запросом невозможна. Редиректы не выполняются: пароль уходит только на проверенный адрес.
  Единственное исключение: поиск страницы «Разрешить» (`find_authorize`) идет без пароля и до двух раз следует перенаправлению на тот же хост и порт.
- Пароль приложения не попадает в repr, исключения, журналы и в тексты ответов. Тела ответов площадки в ошибки не копируются,
  только короткий код WordPress из белого списка символов.
- Размер читаемого ответа ограничен, общий срок вызова не больше двух минут (правило 3 раздела «Публикация без дублей»).
  Срок держит каждое обращение к сети (`_Wire`, #341): поиск имени, соединение, рукопожатие, отправка, заголовки и тело
  ждут не дольше остатка. Таймауты httpx считаются заново с каждым байтом, и сайт, отдающий ответ по капле, их обходит.
  Предел действует до того, как ответ занимает память (A2-01, Issue #615): сайт получает `Accept-Encoding: identity`, ответ
  читается сырыми байтами (`iter_raw`), заявленный Content-Length сверх предела отвергается без чтения, а сжатый ответ
  (сайт сжал вопреки просьбе) распаковывается кусками с пределом на выход: распаковка в httpx идет без предела, 200 КБ gzip
  давали пик 142 МиБ, два уровня сжатия (`gzip, gzip`) 664 байта давали пик 602 МиБ (опыт автора, решение 737; аудит: 822 байта, 846 МБ). Глубина JSON тоже предел: RecursionError разбора считается неразобранным ответом.
"""
import concurrent.futures
import hashlib
import hmac
import html as htmllib
import ipaddress
import json
import re
import socket
import ssl
import time
import zlib
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpcore
import httpx

from . import media, page_call, wp_sections
from .base import (
    AMBIGUOUS,
    FOUND,
    KEY_RE,
    NOT_FOUND,
    RECONCILE_MIN_DELAY,
    SLUG_RE,
    NotSent,
    Published,
    Reconciled,
    ReconcileError,
    ReconcileTooEarly,
    Rejected,
    Unknown,
    UnknownNeedsHuman,
)

TIMEOUT = httpx.Timeout(connect=10.0, read=60.0, write=30.0, pool=5.0)
RECONCILE_DEADLINE = 120.0  # секунд на всю сверку (обычно 6 запросов)
TOTAL_DEADLINE = 110.0       # секунд на один вызов: меньше 2 минут правила 3
LEARN_DEADLINE = 20.0       # секунд на оба чтения корней: зависший корень не съедает срок самой записи
SECTION_DEADLINE = 20.0     # секунд на проверку раздела перед записью
SECTION_CLOSED = ("раздел для статей: сайт не дал его прочитать, проверьте доступ на экране «Подключение блога» и не закрыты "
                  "ли рубрики плагином защиты")
MAX_BODY = 4 * 1024 * 1024   # байт ответа, который мы готовы читать (после распаковки: предел один и тот же)
SMALL_BODY = 1024 * 1024     # ответы «кто я», проверка пароля, отзыв пароля: в них нет списков и текстов записей
MAX_PAGES = 5                # страниц по 100 записей при сверке; больше значит, что что-то не так
SLUG_VARIANTS = 20           # slug, slug-2 ... slug-20 при проверке неоднозначных
DNS_TIMEOUT = 10.0
MIN_SECRET = 32
MAX_REDIRECTS = 2            # переходов на тот же хост при поиске страницы «Разрешить»
_LOCATION_RE = re.compile(r"[\x21-\x7e]{1,500}")  # адрес перехода: печатные знаки без пробелов и управляющих
USER_AGENT = "EchoAI-Publisher/1.0"
_CODE_RE = re.compile(r"^[a-z0-9_]{1,60}$")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
# права, которых у пароля приложения для публикации быть не должно. unfiltered_html (решение 76): любой HTML и скрипты
# в записях, утечка такого пароля дает сохраненный XSS против администратора сайта; он есть у «Редактора» на обычном
# (не мультисайт) WordPress, поэтому кабинет принимает роль «Автор» (содержимое проходит фильтр kses WordPress)
EXCESSIVE_CAPS = ("manage_options", "install_plugins", "activate_plugins", "edit_plugins", "update_core", "edit_users",
                  "create_users", "delete_users", "promote_users", "switch_themes", "edit_theme_options", "install_themes",
                  "unfiltered_html")


@dataclass(frozen=True)
class WordPressCredentials:
    site_url: str
    username: str
    app_password: str = field(repr=False)

    def __repr__(self):
        return "WordPressCredentials(site_url=%r, username=%r, app_password=***)" % (self.site_url, self.username)


@dataclass(frozen=True)
class AccessReport:
    """Итог проверки доступа для кабинета. problem: None | url | resolve | network | tls | redirect | rest_disabled |
    credentials | not_logged_in | excessive_rights | forbidden | unexpected. Тексты для клиента строит кабинет, здесь только коды."""
    ok: bool
    problem: str | None = None
    can_publish: bool = False
    can_reconcile: bool = False
    can_retire: bool = False  # отметка плагина 1.9.0: объединить старые статьи, убрать в корзину (RETIRE_CAP)
    excessive_caps: tuple = ()
    code: str = ""  # код отказа 401 из ответа самого WordPress; пусто: ответил кто-то перед ним (пароль хостинга)


EDIT_FIELDS = ("title", "excerpt")
PAGE_FIELDS = "id,link,title,content.protected"  # что читаем о странице, на которую ставим ссылку
# плагин Echo AI на сайте клиента (Issue #1207, assets/wp-plugin/echo-ai-connect): только эти три значения
CONNECT_API, CONNECT_ROUTE = "/wp-json/echo-ai-connect/v1", "/settings"
RETIRE_CAP = "echo_ai_connect_retire"  # право, которое отметка в плагине дает его пользователю (retire.php)
CONNECT_KEYS = ("metrika_id", "yandex_verification", "google_verification")
_MARKER_RE = re.compile(r"<!-- ref:[0-9a-f]{24} -->")


@dataclass(frozen=True)
class PostState:
    """Что адаптер прочитал о записи (Issue #365). От текста статьи обычно только хеш, чтобы заметить его изменение."""
    post_id: int
    status: str
    type: str
    link: str
    slug: str
    modified: str          # modified_gmt записи, точна до секунды: вторую правку в ту же секунду видит только хеш (site_edit._state_sha)
    title: str             # сырое значение (context=edit)
    excerpt: str
    content_sha256: str
    has_marker: bool       # в теле есть наш HTML-комментарий <!-- ref:<токен> -->: запись создана публикатором Echo AI
    categories: tuple
    author: int
    extra: dict = field(default_factory=dict)  # что правка трогать не должна: метки, пароль записи, обложка, дата, закрепление
    content: str = field(default="", repr=False)   # текст и его вид на странице: только по просьбе (read_post, text=True)
    rendered: str = field(default="", repr=False)


class EditError(RuntimeError):
    """Чтение или правка записи не удались. code: blocked, resolve, tls, network (запрос не ушел), no_reply (запрос мог дойти),
    auth, forbidden, not_found, rate_limited, server, unexpected. sent: запрос на запись мог дойти до сайта (исход неизвестен).
    Текст без паролей, адресов и тел ответов сайта."""

    def __init__(self, code, sent=False):
        super().__init__(code)
        self.code, self.sent = code, sent


class _Blocked(Exception):
    """Адрес не прошел проверку (внутренний, схема, порт): запрос не отправлялся."""


class _NoResolve(Exception):
    """Имя не разрешилось: запрос не отправлялся."""


class _TooLarge(httpx.ReadError):
    """Ответ площадки больше предела: читать дальше нельзя. Потомок httpx.ReadError: для вызывающего кода это обрыв чтения
    после отправки запроса (publish дает unknown, как раньше при превышении срока чтения)."""


def _loads(raw):
    """json.loads; слишком глубокая вложенность (RecursionError) это тот же «не JSON», а не сбой процесса."""
    try:
        return json.loads(raw)
    except RecursionError:
        raise ValueError("слишком глубокая вложенность") from None


class _Inflater:
    """Распаковка gzip и deflate кусками с пределом на выход (zlib.decompressobj, max_length). Нужна только для сайта,
    который сжал ответ вопреки Accept-Encoding: identity."""

    def __init__(self, kind, limit):
        self._limit, self._out = limit, 0
        self._raw_fallback = kind == "deflate"  # deflate бывает со служебными байтами zlib и без них
        self._d = zlib.decompressobj(31 if kind == "gzip" else 15)
        self._first = True

    def feed(self, chunk):
        room = self._limit - self._out
        try:
            out = self._d.decompress(chunk, room + 1)
        except zlib.error:
            if not (self._first and self._raw_fallback):
                raise httpx.DecodingError("ответ площадки не распаковывается") from None
            self._d, self._raw_fallback = zlib.decompressobj(-15), False
            try:
                out = self._d.decompress(chunk, room + 1)
            except zlib.error:
                raise httpx.DecodingError("ответ площадки не распаковывается") from None
        self._first = False
        self._out += len(out)
        if self._out > self._limit or self._d.unconsumed_tail:
            raise _TooLarge("ответ после распаковки больше предела")
        return out


def _read_limited(r, limit, deadline, clock):
    """Тело ответа не больше limit байт (и сырое, и после распаковки). Лишнее не читается и не накапливается."""
    declared = r.headers.get("content-length", "").strip()
    if declared.isdigit() and int(declared) > limit:
        raise _TooLarge("заявленный размер ответа больше предела")
    if r.is_stream_consumed:  # ответ уже прочитан целиком (поддельный транспорт тестов): сетевого чтения нет
        if len(r.content) > limit:
            raise _TooLarge("ответ больше предела")
        if clock() > deadline:
            raise httpx.ReadTimeout("срок вызова вышел при чтении ответа")
        return r.content
    kind = r.headers.get("content-encoding", "").strip().lower()
    if kind in ("", "identity"):
        inflater = None
    elif kind in ("gzip", "x-gzip", "deflate"):
        inflater = _Inflater("gzip" if "gzip" in kind else "deflate", limit)
    else:
        raise httpx.DecodingError("кодирование ответа площадки не поддерживается")
    body, raw_total = bytearray(), 0
    for chunk in r.iter_raw():
        raw_total += len(chunk)
        if raw_total > limit or clock() > deadline:
            raise _TooLarge("ответ слишком большой или слишком долгий") if raw_total > limit \
                else httpx.ReadTimeout("срок вызова вышел при чтении ответа")
        piece = inflater.feed(chunk) if inflater else chunk
        if len(body) + len(piece) > limit:
            raise _TooLarge("ответ больше предела")
        body += piece
    return bytes(body)


def _system_resolver(host, port):
    return [ai[4][0] for ai in socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)]


class _Wire(httpcore.NetworkBackend):
    """Сеть с общим сроком вызова: каждое ожидание сокета не длиннее остатка до until (часы clock). Соединение переживает
    вызов (keep-alive), поэтому срок общий на адаптер, а не записан в соединение."""

    def __init__(self, clock):
        self._clock, self._net, self.until = clock, httpcore.SyncBackend(), None

    def left(self, timeout, late):
        if self.until is None:
            return timeout
        left = self.until - self._clock()
        if left <= 0:
            raise late("срок вызова вышел")
        return left if timeout is None else min(timeout, left)

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        return _WireStream(self, self._net.connect_tcp(host, port, self.left(timeout, httpcore.ConnectTimeout), local_address,
                                                       socket_options))


class _WireStream(httpcore.NetworkStream):
    PIECE = 16 * 1024  # отправка частями: иначе срок большой картинки считался бы заново с каждой принятой сайтом порцией

    def __init__(self, wire, stream):
        self._wire, self._stream = wire, stream

    def read(self, max_bytes, timeout=None):
        return self._stream.read(max_bytes, self._wire.left(timeout, httpcore.ReadTimeout))

    def write(self, buffer, timeout=None):
        for at in range(0, len(buffer), self.PIECE):
            self._stream.write(buffer[at:at + self.PIECE], self._wire.left(timeout, httpcore.WriteTimeout))

    def close(self):
        self._stream.close()

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        return _WireStream(self._wire, self._stream.start_tls(ssl_context, server_hostname,
                                                              self._wire.left(timeout, httpcore.ConnectTimeout)))

    def get_extra_info(self, info):
        return self._stream.get_extra_info(info)


def _transport(wire):
    """Обычный транспорт httpx поверх _Wire. Открытой настройки сети у httpx нет: держит ли она срок, проверяет
    test_wp_deadline.py на настоящем сокете."""
    transport = httpx.HTTPTransport(trust_env=False)
    transport._pool._network_backend = wire
    return transport


_GLOBAL_V6 = ipaddress.ip_network("2000::/3")
_TEREDO = ipaddress.ip_network("2001::/32")
_6TO4 = ipaddress.ip_network("2002::/16")


def _is_public(addr):
    """Публичный адрес. IPv4: is_global. IPv6: только 2000::/3 (так отсекаются ::/96, fec0::/10, NAT64 64:ff9b::/96 и ::ffff:);
    IPv4-совместимые ::ffff:a.b.c.d разворачиваются и проверяются как IPv4; Teredo отклоняется, у 6to4 проверяется вложенный IPv4.
    Нераспознанное значение не публичное."""
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return _is_public(str(ip.ipv4_mapped))
        if ip not in _GLOBAL_V6 or ip in _TEREDO:
            return False
        if ip in _6TO4:
            return _is_public(str(ipaddress.IPv4Address(ip.packed[2:6])))
    return ip.is_global and not ip.is_multicast


class WordPressAdapter:
    def __init__(self, creds, *, marker_secret, transport=None, resolver=None, allow_local=False, clock=time.monotonic):
        """marker_secret: постоянный секрет (bytes, не короче 32 байт) для токена в теле записи, хранит вызывающий код.
        Бросает ValueError, если адрес сайта недопустим (не https, не порт 443, IP-адрес, логин в адресе): вызывающий код
        превращает это в понятный клиенту ответ. transport и resolver нужны тестам; allow_local=True (только тесты и
        локальный WordPress) отключает проверку адреса и https."""
        if not isinstance(marker_secret, bytes) or len(marker_secret) < MIN_SECRET:
            raise ValueError("marker_secret: не короче 32 байт")
        self._secret = marker_secret
        self._creds = creds
        self._allow_local = allow_local
        self._resolver = resolver or _system_resolver
        self._clock = clock
        self._base = self._parse_site(creds.site_url)
        self._auth = httpx.BasicAuth(creds.username, creds.app_password.strip())
        self._plain = None  # простые постоянные ссылки: REST API живет по /?rest_route=, а не по /wp-json/. None: не знаем
        # trust_env=False: переменные HTTP(S)_PROXY сервера не должны менять путь, по которому уходит пароль
        self._wire = _Wire(clock)
        self._client = httpx.Client(transport=transport or _transport(self._wire), timeout=TIMEOUT, follow_redirects=False, trust_env=False,
                                    headers={"User-Agent": USER_AGENT, "Accept": "application/json",
                                             "Accept-Encoding": "identity"})

    def _token(self, key):
        return hmac.new(self._secret, key.encode(), hashlib.sha256).hexdigest()[:24]

    def close(self):
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # --- адрес -----------------------------------------------------------------------------------------------------

    def _parse_site(self, url):
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").lower()
        scheme_ok = parts.scheme == "https" or (self._allow_local and parts.scheme == "http")
        if not scheme_ok or not host or parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("адрес сайта: нужен https://домен без логина, параметров и якоря")
        default_port = 443 if parts.scheme == "https" else 80
        port = parts.port or default_port
        if not self._allow_local:
            if port != 443:
                raise ValueError("адрес сайта: поддерживается только порт 443")
            try:
                ipaddress.ip_address(host)
            except ValueError:
                pass
            else:
                raise ValueError("адрес сайта: нужен домен, не IP-адрес")
            host = host.encode("idna").decode("ascii")
        return parts.scheme, host, port, parts.path.rstrip("/")

    def _resolve(self, host, port, left):
        """Адреса имени не дольше DNS_TIMEOUT и остатка срока left. У getaddrinfo своего срока нет, он может висеть минутами:
        ждет поток-одиночка, зависший остается фоном."""
        ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        try:
            return ex.submit(self._resolver, host, port).result(timeout=min(DNS_TIMEOUT, left))
        except concurrent.futures.TimeoutError:
            if left < DNS_TIMEOUT:
                raise httpx.ConnectTimeout("срок вызова вышел при поиске имени") from None
            raise _NoResolve() from None
        except OSError as e:
            raise _NoResolve() from e
        finally:
            ex.shutdown(wait=False)

    def _target(self, left, with_path=True):
        """(url, headers, extensions) для запроса на проверенный IP исходного имени. left: секунд до конца срока. with_path=False: без подкаталога
        установки (переход по перенаправлению на тот же хост уже несет полный путь)."""
        scheme, host, port, path = self._base
        if not with_path:
            path = ""
        if self._allow_local:
            netloc = host if port == (443 if scheme == "https" else 80) else "%s:%d" % (host, port)
            return ["%s://%s%s" % (scheme, netloc, path)], {}, {}
        addrs = self._resolve(host, port, left)
        if not addrs:
            raise _NoResolve()
        if not all(_is_public(a) for a in addrs):  # хотя бы один внутренний адрес: отказ целиком
            raise _Blocked()
        urls = []
        for a in dict.fromkeys(addrs):
            lit = "[%s]" % a if ":" in a else a
            urls.append("https://%s:%d%s" % (lit, port, path))
        return urls, {"Host": host}, {"sni_hostname": host}

    # --- транспорт -------------------------------------------------------------------------------------------------

    def _request(self, method, route, *, params=None, deadline=None, api="/wp-json/wp/v2", auth=True, **kw):
        """Вызов REST API в том виде адреса, который понимает сайт (отчет #1206): /wp-json/ или, при простых постоянных
        ссылках, /?rest_route=. Перед первой записью вид узнаем чтением корней, сама запись уходит ровно один раз, что бы
        ни ответил сайт: страница в ответ не доказывает, что запись не прошла. Чтение, на которое ответила страница,
        узнает вид и повторяется. Поиск страницы «Разрешить» (auth=False) перебирает виды сам."""
        def send():
            if self._plain and auth:
                return self._send(method, "/", params={"rest_route": api[len("/wp-json"):] + route, **(params or {})},
                                  deadline=deadline, api="", **kw)
            return self._send(method, route, params=params, deadline=deadline, api=api, auth=auth, **kw)

        deadline = deadline if deadline is not None else self._clock() + TOTAL_DEADLINE
        if auth and self._plain is None and method != "GET":
            self._learn(deadline)
            return send()
        got = send()
        if not auth or self._plain is not None or got[0] not in (200, 404):
            return got
        if _is_json(got[2]):
            self._plain = False
            return got
        self._learn(deadline)
        return send() if self._plain else got

    def _learn(self, deadline):
        """Узнать вид адреса по корням. Простой: по /wp-json/ страница сайта, а по /?rest_route= REST API. Не поняли
        (отказ, предел частоты, сбой): остается неизвестным, запросы идут по /wp-json/, как всегда."""
        deadline = min(deadline, self._clock() + LEARN_DEADLINE)
        try:
            pretty = self._rest_root("/wp-json", None, deadline)
            plain = pretty is False and self._rest_root("", {"rest_route": "/"}, deadline)
        except Exception:
            return
        if pretty is not None and plain is not None:
            self._plain = plain

    def _rest_root(self, api, params, deadline):
        """Отвечает ли по этому виду адреса корень REST API. Без пароля. False: ответила страница сайта, REST API там
        нет. None: по ответу не понять."""
        status, _, raw = self._send("GET", "/", params=params, deadline=deadline, api=api, auth=False)
        if status not in (200, 404):
            return None
        if not _is_json(raw):
            return False
        root = _loads(raw)
        return True if status == 200 and isinstance(root, dict) and isinstance(root.get("namespaces"), list) else None

    def _send(self, method, route, *, params=None, payload=None, deadline=None, api="/wp-json/wp/v2", auth=True,
              abs_path=None, max_body=MAX_BODY, content=None, extra_headers=None):
        """Один HTTP-вызов. Возвращает (status, headers, body). Исключения httpx и _Blocked/_NoResolve идут наружу;
        порядок адресов: к следующему IP переходим только если соединение не установлено (запрос не ушел).
        auth=False: без заголовка Authorization (поиск страницы «Разрешить», пароля еще нет). abs_path: полный путь
        от корня хоста (переход по перенаправлению на тот же хост), подкаталог установки не добавляется. max_body: предел
        ответа в байтах (до и после распаковки), превышение это _TooLarge без накопления лишнего. content и extra_headers:
        тело файла и его заголовки (загрузка картинки в медиатеку, Content-Type и Content-Disposition), вместе с payload нет."""
        deadline = deadline if deadline is not None else self._clock() + TOTAL_DEADLINE
        self._wire.until = deadline
        left = deadline - self._clock()
        if left <= 0:  # до поиска имени: он тоже ждет
            raise httpx.ConnectTimeout("срок вызова исчерпан до запроса")
        urls, headers, ext = self._target(left, with_path=abs_path is None)
        last = None
        for base in urls:
            left = deadline - self._clock()
            if left <= 0:
                raise httpx.ConnectTimeout("срок вызова исчерпан до соединения")
            timeout = httpx.Timeout(connect=min(10.0, left), read=min(60.0, left), write=min(30.0, left), pool=5.0)
            try:
                path = abs_path if abs_path is not None else api + route
                with self._client.stream(method, base + path, params=params, json=payload, content=content,
                                         headers={**headers, **(extra_headers or {})}, extensions=ext, timeout=timeout,
                                         auth=self._auth if auth else None) as r:
                    return r.status_code, r.headers, _read_limited(r, max_body, deadline, self._clock)
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                if _ssl_cause(e):
                    raise
                last = e
        raise last

    # --- публикация ------------------------------------------------------------------------------------------------

    def publish(self, article):
        marker = _marker(self._token(article.key))
        html, featured, urls = article.html, None, {}
        if article.section_id is not None:
            self._require_section(article.section_id)
        if article.images:
            # картинки грузятся до записи: любой сбой здесь это NotSent (записи еще нет, повтор находит загруженное по
            # метке в описании), а MediaUnresolved публикатор переводит в failed до создания записи (docs/ARTICLE-MEDIA.md)
            deadline = self._clock() + TOTAL_DEADLINE
            files = {}
            # обложка первой: если одно имя и обложка, и картинка текста, в медиатеку уходит подпись обложки (явно, а не по порядку строк)
            for img in sorted(article.images, key=lambda i: i.role != media.COVER):
                if img.name not in files:
                    files[img.name] = self._ensure_media(article, img, deadline)
            urls = {name: url for name, (_id, url) in files.items()}
            inline = media.names_in(article.html)  # те же ссылки, что заменяет substitute (src), а не любое упоминание имени в тексте
            html = media.substitute(article.html, {n: urls[n] for n in inline if n in urls})
            cover = next((i for i in article.images if i.role == media.COVER), None)
            featured = files[cover.name][0] if cover is not None else None
        call = article.call if article.call and (not article.feed or self._hides_call()) else ""
        if article.offer:  # без перевода строки: между комментариями WordPress поставил бы <br>, пустую строку над текстом
            html = marker + page_call.off_feed(html + page_call.as_html(call))
        else:
            html = marker + "\n" + html + page_call.for_wordpress(call, article.feed_call)
        body = {"title": article.title, "slug": article.slug, "status": "publish", "content": html}
        if featured is not None:
            body["featured_media"] = featured
        if article.section_id is not None:
            body["categories"] = [article.section_id]
        if article.excerpt:
            body["excerpt"] = article.excerpt
        err = None
        try:
            status, headers, raw = self._request("POST", "/posts", payload=body)
        except Exception as e:
            err = _publish_error(e)  # не цепляем e: в нем запрос с заголовком Authorization (пароль приложения)
        if err is not None:
            raise err
        post = _post_result(status, headers, raw)
        if article.images:
            self._verify_images(post, featured, [urls[n] for n in inline if n in urls])
        if article.section_id is not None:
            self._verify_section(post, article.section_id, raw)
        return replace(post, call_dropped=bool(article.call and not call))

    def _hides_call(self) -> bool:
        """Плагин на сайте уберет подпись сайта из ленты Дзена (с версии 1.8.0). Не ответил, старый, нет его: False."""
        try:
            status, _, raw = self._request("GET", CONNECT_ROUTE, api=CONNECT_API, max_body=SMALL_BODY,
                                           deadline=self._clock() + SECTION_DEADLINE)
        except Exception:  # noqa: BLE001 - статья важнее подписи: выйдет без нее
            return False
        data = _safe_json(raw) if status == 200 else None
        return isinstance(data, dict) and data.get("plugin") == "echo-ai-connect" and data.get("hides_call") is True

    # --- раздел (рубрика) для статей -------------------------------------------------------------------------------

    def _require_section(self, section_id):
        """Раздел на сайте еще есть. Несуществующий WordPress молча пропускает, и запись выходит без раздела (стенд,
        6.4.3), поэтому проверяем до загрузки картинок и создания записи. id в ответе не сверяем: на многоязычном сайте
        плагин языков может ответить переводом раздела. Отказ (3xx, 4xx) значит то же, что при создании записи."""
        status, headers, raw = self._media_call("GET", "/categories/%d" % section_id, self._clock() + SECTION_DEADLINE,
                                                what="раздел", params={"_fields": "id"})
        if status == 200:
            found = _safe_json(raw)
            if isinstance(found, dict) and type(found.get("id")) is int:
                return
            raise NotSent("раздел: ответ площадки не разобран, записи еще нет")
        if status == 404 and _code(raw) == "rest_term_invalid":
            raise Rejected("раздела для статей на сайте больше нет: выберите другой на экране «Подключение блога» и повторите")
        if 300 <= status < 400:
            _post_result(status, headers, raw)
        _media_status_error(status, headers, raw, SECTION_CLOSED if status in (401, 403, 404) else "раздел")

    def _verify_section(self, post, section_id, raw):
        """Запись создана; раздел могли удалить между `_require_section` и записью, тогда она вышла без рубрики. Другой
        номер в ответе сам по себе не расхождение: плагин языков подставляет перевод раздела. Поэтому при нем спрашиваем,
        на месте ли раздел. Ответ без списка рубрик или сайт молчит: ничего не утверждаем."""
        data = _safe_json(raw)
        got = data.get("categories") if isinstance(data, dict) else None
        if not isinstance(got, list) or section_id in got:
            return
        if got:
            try:
                status, _, answer = self._request("GET", "/categories/%d" % section_id, params={"_fields": "id"})
            except Exception:  # noqa: BLE001 - сеть: запись от этого не меняется
                return
            if status != 404 or _code(answer) != "rest_term_invalid":
                return
        raise UnknownNeedsHuman("запись вышла без раздела для статей: проверьте раздел на экране «Подключение блога» и "
                                "рубрику записи на сайте", external_id=str(post.external_id), url=post.url or "")

    def sections(self, deadline=None):
        """Разделы сайта (`wp_sections.parse`), самые наполненные первыми. Больше 300: только первые 300. None: прочитать
        не удалось. Только чтение, исключений нет: без списка доступ все равно годится."""
        out = []
        try:
            for page in range(1, wp_sections.LIMIT // 100 + 1):
                status, _, raw = self._request("GET", "/categories", deadline=deadline, params={
                    "per_page": 100, "page": page, "orderby": "count", "order": "desc",
                    "_fields": "id,name,slug,parent,count"})
                part = wp_sections.parse(_loads(raw)) if status == 200 else None
                if part is None:
                    return None
                out += part
                if len(part) < 100:
                    break
        except Exception:  # noqa: BLE001 - без цепочки: в ней запрос с паролем
            return None
        return list({s["id"]: s for s in out}.values())

    def segment_section(self):
        """id рубрики для страниц под отрасли или None: такой рубрики нет, она не одна или список не прочитался."""
        return wp_sections.pick_segment(self.sections(self._clock() + SECTION_DEADLINE) or [])

    # --- картинки в медиатеке --------------------------------------------------------------------------------------

    def _media_token(self, key, img):
        """Метка файла: HMAC от ключа статьи, имени, хеша байтов и подписи (замена картинки или исправленная подпись это новая метка, иначе остался бы файл со старым alt). Лежит в описании файла
        в медиатеке тем же комментарием, что метка записи: по ней повтор находит уже загруженный файл (без дубля)."""
        alt = hashlib.sha256(img.alt.encode("utf-8")).hexdigest()[:16]
        return self._token("media:%s:%s:%s:%s" % (key, img.name, img.sha256, alt))

    def _media_call(self, method, route, deadline, what="картинка", **kw):
        """Вызов до создания записи: любой сбой связи или ответа 5xx это NotSent (записи нет), постоянные отказы Rejected."""
        err = None
        try:
            return self._request(method, route, deadline=deadline, **kw)
        except Exception as e:
            err = _publish_error(e)
            if isinstance(err, Unknown):
                err = NotSent("%s: ответ площадки не получен (%s), записи еще нет" % (what, type(e).__name__))
        raise err

    def _ensure_media(self, article, img, deadline):
        """(id, адрес) файла в медиатеке: найденный по метке или только что загруженный."""
        token = self._media_token(article.key, img)
        found = self._find_media(token, deadline)
        if found is not None:
            return found
        filename = "%s-%s" % (article.slug, img.name)
        status, headers, raw = self._media_call(
            "POST", "/media", deadline, content=img.data,
            params={"alt_text": img.alt, "description": _marker(token)},
            extra_headers={"Content-Type": img.mime, "Content-Disposition": 'attachment; filename="%s"' % filename})
        if status in (200, 201):
            found = _media_item(_safe_json(raw))
            if found is None:
                raise NotSent("картинка: площадка ответила успехом, но файл в ответе не разобран, записи еще нет")
            return found
        _media_status_error(status, headers, raw)

    def _find_media(self, token, deadline):
        status, headers, raw = self._media_call("GET", "/media", deadline,
                                                params={"search": token, "context": "edit", "per_page": 100})
        if status == 200:
            items = _safe_json(raw)
            if not isinstance(items, list):
                raise NotSent("картинка: ответ поиска в медиатеке не разобран, записи еще нет")
            for it in items:
                desc = it.get("description") if isinstance(it, dict) else None
                text = desc.get("raw") if isinstance(desc, dict) else None
                if isinstance(text, str) and _marker(token) in text:
                    found = _media_item(it)
                    if found is not None:
                        return found
            return None
        if status in (401, 403):
            _media_status_error(status, headers, raw)
        return None  # поиск недоступен или пуст: загрузим заново, лишний файл в медиатеке не ломает статью

    def _verify_images(self, post, featured, inline_urls):
        """Запись создана; читаем ее обратно: статус publish, обложка и адреса картинок текста на месте. Расхождение это
        Unknown: запись уже есть, повтор дал бы дубль, решает человек. Чтение не удалось: ничего не утверждаем."""
        try:
            status, _h, raw = self._request("GET", "/posts/%s" % post.external_id, params={"context": "edit"})
        except Exception:  # noqa: BLE001 - сеть: запись от этого не меняется
            return
        d = _safe_json(raw) if status == 200 else None
        if not isinstance(d, dict):
            return
        content = d.get("content")
        text = content.get("raw") if isinstance(content, dict) else None
        wrong = d.get("status") != "publish" or (featured is not None and d.get("featured_media") != featured)
        # в тело адрес подставлен экранированным (media.substitute): адрес с & (CDN-плагин) лежит там как &amp;
        wrong = wrong or (isinstance(text, str) and any(htmllib.escape(u, quote=True) not in text for u in inline_urls))
        if wrong:
            # запись есть, а сверка по метке нашла бы ее и поставила «вышла» с тем же расхождением: сразу человеку (решение 823)
            raise UnknownNeedsHuman("запись создана, но на площадке отличается от отправленной (статус, обложка или картинки)",
                                    external_id=str(post.external_id), url=post.url or "")

    # --- сверка ----------------------------------------------------------------------------------------------------

    def reconcile(self, key, slug, *, attempt_started_at, now=None):
        """Сверка из unknown. attempt_started_at: когда началась последняя попытка publish() (datetime с часовым поясом).
        Раньше RECONCILE_MIN_DELAY сверка отказывает (ReconcileTooEarly): после обрыва PHP на сайте клиента может
        еще дописывать пост, и ответ «нет» был бы ложным."""
        if not KEY_RE.match(key) or not SLUG_RE.match(slug):
            raise ValueError("ключ или slug недопустимы")
        if not isinstance(attempt_started_at, datetime) or attempt_started_at.tzinfo is None:
            raise ValueError("attempt_started_at: нужен datetime с часовым поясом")
        now = now or datetime.now(timezone.utc)
        if (now - attempt_started_at).total_seconds() < RECONCILE_MIN_DELAY:
            raise ReconcileTooEarly("сверка не раньше чем через %d с после начала попытки" % RECONCILE_MIN_DELAY)
        deadline = self._clock() + RECONCILE_DEADLINE
        me = self._get("/users/me", {"context": "edit"}, deadline)
        caps = me.get("capabilities") if isinstance(me, dict) else None
        if not isinstance(caps, dict) or not caps.get("edit_posts") or not isinstance(me.get("id"), int):
            raise ReconcileError("нет доступа: пользователь не авторизован или не может править записи")
        if not caps.get("edit_others_posts"):
            # не видим чужие записи и записи, переданные другому автору: «ничего не найдено» было бы ненадежным
            raise ReconcileError("права ниже роли «Редактор»: сверка невозможна")
        token = self._token(key)
        by_key, others = {}, {}
        for status in ("any", "trash"):  # status=any не включает корзину
            for p in self._get_list("/posts", {"search": token, "status": status, "context": "edit"}, deadline):
                if _has_key(p, token):
                    by_key[p["id"]] = p
        # запасные пути без поиска сайта (плагины поиска могут вырезать комментарии из индекса): последние 100 записей
        # нашего пользователя, в том числе в корзине, и записи со slug и slug-N
        for status in ("any", "trash"):
            mine = {"author": me["id"], "status": status, "context": "edit", "orderby": "date", "order": "desc"}
            for p in self._get_list("/posts", mine, deadline, first_page_only=True):
                if _has_key(p, token):
                    by_key[p["id"]] = p
        variants = [slug] + ["%s-%d" % (slug, n) for n in range(2, SLUG_VARIANTS + 1)]
        for p in self._get_list("/posts", {"slug": ",".join(variants), "status": "any", "context": "edit"}, deadline):
            if _has_key(p, token):
                by_key[p["id"]] = p
            else:
                others[p["id"]] = p
        if len(by_key) > 1:
            return Reconciled(AMBIGUOUS, detail="две записи с нашим ключом: решает человек")
        if by_key:
            return Reconciled(FOUND, post=_published(next(iter(by_key.values()))))
        if others:
            return Reconciled(AMBIGUOUS, detail="есть записи со slug %s или %s-N без нашего ключа: решает человек" % (slug, slug))
        return Reconciled(NOT_FOUND)

    def _fetch(self, route, params, deadline):
        """GET с разбором JSON. Исключения создаются вне except и без цепочки (в ней запрос с паролем)."""
        err = None
        try:
            status, headers, raw = self._request("GET", route, params=params, deadline=deadline)
        except _Blocked:
            err = ReconcileError("адрес сайта недопустим")
        except Exception as e:
            err = ReconcileError("нет ответа площадки (%s)" % type(e).__name__)
        if err is not None:
            raise err
        if status in (401, 403):
            raise ReconcileError("нет доступа (HTTP %d)" % status)
        if status != 200:
            raise ReconcileError("неожиданный ответ площадки (HTTP %d)" % status)
        try:
            return _loads(raw), headers
        except ValueError:
            raise ReconcileError("ответ площадки не JSON") from None

    def _get(self, route, params, deadline):
        return self._fetch(route, params, deadline)[0]

    def _get_list(self, route, params, deadline, first_page_only=False):
        out = []
        for page in range(1, MAX_PAGES + 1):
            items, headers = self._fetch(route, dict(params, per_page=100, page=page), deadline)
            if not isinstance(items, list) or not all(isinstance(i, dict) and isinstance(i.get("id"), int) for i in items):
                raise ReconcileError("ответ площадки неожиданной формы")
            out += items
            if first_page_only:
                return out
            try:
                total = int(headers["X-WP-TotalPages"])  # без заголовка (CDN, WAF) полноту списка проверить нельзя
                found = int(headers["X-WP-Total"])
            except (KeyError, ValueError):
                raise ReconcileError("нет числа страниц в ответе площадки") from None
            if page >= total:
                if len(out) < found:  # WordPress молча пропускает записи, на которые нет права (чужие черновики, личные)
                    raise ReconcileError("на сайте есть подходящие записи, которые нам не видно")
                return out
        raise ReconcileError("слишком много совпадений при сверке")

    # --- проверка доступа для кабинета -----------------------------------------------------------------------------

    def deadline_in(self, seconds):
        """Общий срок для нескольких вызовов (кабинет: проверка доступа и подтверждение пароля в одном сроке)."""
        return self._clock() + seconds

    def check_access(self, deadline=None):
        """Не меняет ничего на сайте: один GET /users/me. После создания адаптера не бросает исключений, возвращает AccessReport.
        Лишние права (администратор и т.п.) дают ok=False, problem='excessive_rights': пароль с такими правами не принимаем."""
        err = None
        try:
            status, _, raw = self._request("GET", "/users/me", params={"context": "edit"}, deadline=deadline,
                                           max_body=SMALL_BODY)
        except _Blocked:
            return AccessReport(False, "url")
        except _NoResolve:
            return AccessReport(False, "resolve")
        except Exception as e:
            err = "tls" if isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)) and _ssl_cause(e) else "network"
        if err is not None:
            return AccessReport(False, err)
        if 300 <= status < 400:
            return AccessReport(False, "redirect")
        if status == 401:
            # rest_not_logged_in: заголовок Authorization не дошел (хостинг срезает его, Apache + CGI) или пароли приложений выключены;
            # неверный пароль дает другой код
            code = _code(raw)
            return AccessReport(False, "not_logged_in" if code == "rest_not_logged_in" else "credentials", code=code)
        if status == 403:
            return AccessReport(False, "forbidden")
        if status == 404:
            return AccessReport(False, "rest_disabled")
        try:
            caps = _loads(raw).get("capabilities") if status == 200 else None
        except (ValueError, AttributeError):
            caps = None
        if not isinstance(caps, dict):
            return AccessReport(False, "unexpected")
        excessive = tuple(c for c in EXCESSIVE_CAPS if caps.get(c))
        if excessive:  # пароль не принимается: флагов «можно» не выставляем, чтобы по ним его не приняли
            return AccessReport(False, "excessive_rights", excessive_caps=excessive)
        return AccessReport(True, None, can_publish=bool(caps.get("publish_posts")), can_reconcile=bool(caps.get("edit_others_posts")),
                            can_retire=bool(caps.get("edit_others_posts") and caps.get(RETIRE_CAP)))


    # --- чтение и правка записи, опубликованной нами (Issue #365, решение 109) --------------------------------------

    def read_post(self, post_id, deadline=None, text=False):
        """Один GET записи с правами автора (context=edit). Ничего не меняет. Бросает EditError. text: вернуть и текст."""
        if not isinstance(post_id, int) or isinstance(post_id, bool) or post_id <= 0:
            raise ValueError("post_id: положительное целое")
        err = None
        try:
            status, _, raw = self._request("GET", "/posts/%d" % post_id, params={"context": "edit"}, deadline=deadline)
        except Exception as e:  # без цепочки: в исключении запрос с паролем
            err = _edit_net_error(e)
        if err is not None:
            raise err
        return _post_state(_edit_json(status, raw, write=False), text=text)

    def find_page(self, slug, deadline=None):
        """Опубликованные записи и страницы с этим slug: [(адрес, заголовок, под паролем, номер)]. Два GET. Бросает EditError."""
        out = []
        for route in ("/posts", "/pages"):
            err = None
            try:
                status, _, raw = self._request("GET", route, params={"slug": slug, "status": "publish", "per_page": 10,
                                                                     "_fields": PAGE_FIELDS}, deadline=deadline)
            except Exception as e:  # без цепочки: в исключении запрос с паролем
                err = _edit_net_error(e)
            if err is not None:
                raise err
            items = _edit_json(status, raw, write=False)
            if not isinstance(items, list) or not all(
                    isinstance(i, dict) and type(i.get("id")) is int and isinstance(i.get("link"), str) and isinstance(i.get("title"), dict)
                    and isinstance(i["title"].get("rendered"), str) for i in items):
                raise EditError("unexpected")
            # WordPress старше 5.3 вложенное поле не отдает: тогда о пароле не знаем
            out += [(i["link"], i["title"]["rendered"],
                     isinstance(i.get("content"), dict) and i["content"].get("protected") is True, i["id"]) for i in items]
        return out

    def link_state(self, post_id, deadline=None):
        """Может ли плагин Echo AI на сайте поставить ссылку в эту запись: {"content_sha256", "builder", "rewrite"}. None:
        плагин старее 1.3.0, подключен не его кнопкой или эта запись ему закрыта. builder: страницу собрал конструктор.
        rewrite: разрешен ли новый текст статьи (None: плагин старше 1.6.0 и не умеет). Один GET."""
        err = None
        try:
            status, _, raw = self._request("GET", "/link/%d" % post_id, api=CONNECT_API, deadline=deadline, max_body=SMALL_BODY)
        except Exception as e:  # без цепочки: в исключении запрос с паролем
            err = _edit_net_error(e)
        if err is not None:
            raise err
        if status in (403, 404):
            return None
        return _link_view(_edit_json(status, raw, write=False), write=False)

    def put_link(self, post_id, link, undo=False, deadline=None):
        """Поставить ссылку в текст записи (undo: убрать). Ответ и ошибки как у _put_content."""
        payload = {"style": link["style"], "at": link["at"], "words": link["words"], "url": link["url"],
                   "before": link["before_sha256"], "after": link["after_sha256"], "undo": bool(undo)}
        return self._put_content("/link/%d" % post_id, payload, deadline)

    def put_text(self, post_id, before, after, *, parts=None, was=None, deadline=None):
        """Заменить текст записи: parts (publishing/wp_text.py) собирают новый, was это прежний текст целиком, плагин примет
        только тот, который сам заменил. before, after: хеши текста до и после. Ответ и ошибки как у _put_content."""
        payload = {"before": before, "after": after, **({"parts": parts} if was is None else {"was": was})}
        return self._put_content("/text/%d" % post_id, payload, deadline)

    def retire_state(self, post_id, to=0, deadline=None):
        """Где старая статья сейчас (плагин 1.9.0, retire.php): status, content_sha256, to (номер записи, куда ведет ее
        адрес, 0: никуда), incoming (сколько адресов ведет на нее), trash (корзина на сайте есть), free (прежний адрес
        статьи из корзины свободен), goal (адрес записи to, если вести на нее можно). None: плагин старый или выключен,
        отметки нет, запись ему закрыта или ее больше нет. Один GET."""
        err = None
        try:
            status, _, raw = self._request("GET", "/retire/%d" % post_id, params={"to": to} if to else None, api=CONNECT_API,
                                           deadline=deadline, max_body=SMALL_BODY)
        except Exception as e:  # без цепочки: в исключении запрос с паролем
            err = _edit_net_error(e)
        if err is not None:
            raise err
        if status in (403, 404):
            return None
        return _retire_view(_edit_json(status, raw, write=False), post_id, write=False)

    def put_retire(self, post_id, do, *, to=0, content=None, undo=False, deadline=None):
        """do: move (адрес статьи ведет на запись to) или trash (в корзину); undo: вернуть. content: хеш текста статьи,
        которую видел согласующий. Ошибки как у _put_content."""
        payload = {"do": do, "undo": bool(undo), **({"to": to} if do == "move" else {}), **({} if undo else {"content": content})}
        return _retire_view(self._put("/retire/%d" % post_id, payload, deadline), post_id, write=True)

    def _put_content(self, route, payload, deadline):
        """Текст меняет плагин и только если на сайте все еще тот, что в before. Возвращает хеш текста после записи."""
        return _link_view(self._put(route, payload, deadline), write=True)["content_sha256"]

    def _put(self, route, payload, deadline):
        """Просьба плагину на сайте. EditError: conflict (на сайте уже не то, о чем договорились) и refused (плагин не
        взялся), в обоих случаях ничего не записано; sent=True: запрос мог дойти до сайта."""
        err = None
        try:
            status, _, raw = self._request("POST", route, api=CONNECT_API, payload=payload, deadline=deadline,
                                           max_body=SMALL_BODY)
        except Exception as e:
            err = _edit_net_error(e, write=True)
        if err is not None:
            raise err
        if status == 409:
            raise EditError("conflict")
        if status == 422:
            raise EditError("refused")
        return _edit_json(status, raw, write=True)

    def find_posts(self, slug, deadline=None):
        """Опубликованные записи с этим slug: [(номер, адрес)]. Один GET, ничего не меняет. Бросает EditError."""
        err = None
        try:
            status, _, raw = self._request("GET", "/posts", params={"slug": slug, "status": "publish", "per_page": 10, "_fields": "id,link"},
                                           deadline=deadline)
        except Exception as e:  # без цепочки: в исключении запрос с паролем
            err = _edit_net_error(e)
        if err is not None:
            raise err
        items = _edit_json(status, raw, write=False)
        if not isinstance(items, list) or not all(
                isinstance(i, dict) and type(i.get("id")) is int and i["id"] > 0 and isinstance(i.get("link"), str)
                for i in items):
            raise EditError("unexpected")
        return [(i["id"], i["link"]) for i in items]

    def keeps_text(self, deadline=None):
        """Правка заголовка не испортит текст записи. WordPress при любом сохранении чистит всю запись под права
        пользователя (вырезает iframe, script, form); плагин Echo AI с версии 1.2.0 оставляет нетронутое как было, но
        только своему пользователю, о чем и отвечает. Нет плагина или он старый: False. Бросает EditError."""
        err = None
        try:
            status, _, raw = self._request("GET", CONNECT_ROUTE, api=CONNECT_API, deadline=deadline, max_body=SMALL_BODY)
        except Exception as e:  # без цепочки: в исключении запрос с паролем
            err = _edit_net_error(e)
        if err is not None:
            raise err
        if status in (403, 404):
            return False
        data = _edit_json(status, raw, write=False)
        return isinstance(data, dict) and data.get("plugin") == "echo-ai-connect" and data.get("keeps_text") is True

    def update_post(self, post_id, field, value, deadline=None):
        """Записать одно поле (title или excerpt) в запись. Другие поля адаптер не отправляет никогда. Возвращает состояние
        из ответа сайта (проверка после правки отдельным read_post). EditError.sent=True: запрос мог дойти до сайта."""
        if not isinstance(post_id, int) or isinstance(post_id, bool) or post_id <= 0:
            raise ValueError("post_id: положительное целое")
        if field not in EDIT_FIELDS or not isinstance(value, str):
            raise ValueError("поле правки: title или excerpt")
        err = None
        try:
            status, _, raw = self._request("POST", "/posts/%d" % post_id, payload={field: value}, deadline=deadline)
        except Exception as e:
            err = _edit_net_error(e, write=True)
        if err is not None:
            raise err
        return _post_state(_edit_json(status, raw, write=True), write=True)

    # --- плагин Echo AI на сайте клиента: номер счетчика и код подтверждения (Issue #1207) --------------------------

    def connect_state(self, deadline=None):
        """Что сейчас стоит в плагине Echo AI: {"can_write": bool, "values": {...}}. Один GET. EditError not_found:
        плагина нет (или REST API закрыт), forbidden: пользователь не может читать."""
        err = None
        try:
            status, _, raw = self._request("GET", CONNECT_ROUTE, api=CONNECT_API, deadline=deadline, max_body=SMALL_BODY)
        except Exception as e:  # без цепочки: в исключении запрос с паролем
            err = _edit_net_error(e)
        if err is not None:
            raise err
        return _connect_view(_edit_json(status, raw, write=False), write=False)

    def connect_write(self, expected, values, deadline=None):
        """Записать значения, только если на сайте все еще expected (сравнение делает плагин). Ответ как у connect_state.
        EditError: conflict (значения на сайте другие, ничего не записано), sent=True: запрос мог дойти до сайта."""
        for part in (expected, values):
            if set(part) != set(CONNECT_KEYS) or not all(isinstance(v, str) for v in part.values()):
                raise ValueError("значения плагина: %s" % ", ".join(CONNECT_KEYS))
        err = None
        try:
            status, _, raw = self._request("POST", CONNECT_ROUTE, api=CONNECT_API, deadline=deadline, max_body=SMALL_BODY,
                                           payload={"expected": expected, "values": values})
        except Exception as e:
            err = _edit_net_error(e, write=True)
        if err is not None:
            raise err
        if status == 409:
            raise EditError("conflict")
        return _connect_view(_edit_json(status, raw, write=True), write=True)

    def dzen_tag_write(self, line, deadline=None):
        """Метатег Дзена на главной через плагин Echo AI (1.7.0). Повтор безопасен: значение одно. Возвращает строку,
        которую плагин записал. EditError not_found: плагина нет или он старше."""
        err = None
        try:
            deadline = self._clock() + 30 if deadline is None else deadline  # ответа ждет человек у экрана
            status, _, raw = self._request("POST", "/dzen", api=CONNECT_API, deadline=deadline, max_body=SMALL_BODY,
                                           payload={"tag": line})
        except Exception as e:  # без цепочки: в исключении запрос с паролем
            err = _edit_net_error(e, write=True)
        if err is not None:
            raise err
        data = _edit_json(status, raw, write=True)
        if not isinstance(data, dict) or not isinstance(data.get("tag"), str):
            raise EditError("unexpected", sent=True)
        return data["tag"]

    # --- пароль приложения: подтверждение и отзыв (решение 76) ---------------------------------------------------

    def introspect(self, deadline=None):
        """Подтвердить, что вход идет именно паролем приложения (WordPress 5.7+). Один GET, ничего не меняет.

        Возвращает (итог, uuid): ("app_password", uuid) WordPress назвал пароль приложения, которым мы вошли;
        ("not_app_password", None) WordPress ответил, что вход не паролем приложения (плагин Basic Auth и основной
        пароль): такой доступ не принимаем; ("unknown", None) проверить нельзя (WordPress 5.6, плагин, сеть)."""
        try:
            status, _, raw = self._request("GET", "/users/me/application-passwords/introspect", params={"context": "edit"},
                                          deadline=deadline, max_body=SMALL_BODY)
        except Exception:  # без цепочки: в ней запрос с паролем
            return "unknown", None
        if status == 404 and _code(raw) == "rest_no_authenticated_app_password":
            return "not_app_password", None
        if status != 200:
            return "unknown", None
        try:
            uuid = _loads(raw).get("uuid")
        except (ValueError, AttributeError):
            return "unknown", None
        return ("app_password", uuid.lower()) if isinstance(uuid, str) and _UUID_RE.match(uuid.lower()) else ("unknown", None)

    def revoke_app_password(self, uuid, deadline=None):
        """Удалить на сайте пароль приложения, которым мы вошли (пользователь может удалять свои пароли приложений).
        True только при ответе WordPress deleted: true; любой сбой False (клиент отзывает пароль в профиле сам)."""
        if not isinstance(uuid, str) or not _UUID_RE.match(uuid):
            return False
        try:
            status, _, raw = self._request("DELETE", "/users/me/application-passwords/" + uuid, deadline=deadline,
                                          max_body=SMALL_BODY)
        except Exception:
            return False
        if status != 200:
            return False
        try:
            return _loads(raw).get("deleted") is True
        except (ValueError, AttributeError):
            return False

    # --- поиск страницы «Разрешить» (Issue #129, решение 125) -------------------------------------------------------

    def _same_host_path(self, location):
        """Путь (с запросом) из Location, если он ведет на тот же хост и порт по https; иначе None. Относительный путь
        должен начинаться с «/»; пробелы и управляющие знаки отклоняются."""
        if not isinstance(location, str) or not _LOCATION_RE.fullmatch(location):
            return None
        parts = urlsplit(location)
        scheme, host, port, _ = self._base
        if parts.scheme or parts.netloc:
            try:
                other_port = parts.port or (443 if parts.scheme == "https" else 80)
                other_host = (parts.hostname or "").encode("idna").decode("ascii")
            except (ValueError, UnicodeError):
                return None
            if (parts.scheme != scheme or parts.username or parts.password or other_host != host
                    or other_port != port):
                return None
        elif not location.startswith("/") or location.startswith("//"):
            return None
        return (parts.path or "/") + ("?" + parts.query if parts.query else "")

    def _get_public(self, api, route, params, deadline):
        """GET без пароля. Переходы по перенаправлению только на тот же хост и порт (по проверенному IP), не больше
        MAX_REDIRECTS. Возвращает (status, raw, problem): problem redirect, если перенаправляет на другой хост."""
        abs_path = None
        for _ in range(MAX_REDIRECTS + 1):
            status, headers, raw = self._request("GET", route, params=params if abs_path is None else None,
                                                 deadline=deadline, api=api, auth=False, abs_path=abs_path)
            if status not in (301, 302, 303, 307, 308):
                return status, raw, None
            abs_path = self._same_host_path(headers.get("location"))
            if abs_path is None:
                return status, b"", "redirect"
        return 0, b"", "redirect"

    def find_authorize(self, deadline=None, plugin=False):
        """Адрес страницы «Разрешить» WordPress (authentication.application-passwords.endpoints.authorization из корня
        REST API). Пароля нет, заголовок Authorization не отправляется. Возвращает (адрес или None, problem): problem
        None (механизма нет или он выключен), url, resolve, network, tls, redirect. Адрес здесь не проверяется на
        хост и путь: это делает вызывающий код (wp_authorize.valid_endpoint)."""
        deadline = deadline if deadline is not None else self._clock() + TOTAL_DEADLINE
        first = None  # первая причина неудачи первой пробы: ее и вернем, если вторая тоже ничего не нашла
        for api, params in (("/wp-json", None), ("", {"rest_route": "/"})):
            problem = None
            status, raw = 0, b""
            try:
                status, raw, problem = self._get_public(api, "/", params, deadline)
            except _Blocked:
                return None, "url"
            except _NoResolve:
                return None, "resolve"
            except (httpx.HTTPError, httpx.InvalidURL, OSError) as e:
                problem = "tls" if isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)) and _ssl_cause(e) else "network"
            if problem is None and status == 200:
                found = _authorize_endpoint(raw, plugin)
                if found is not None:
                    return found, None
            first = first or problem
        return None, first


CORE_PAGE, PLUGIN_PAGE = "/authorize-application.php", "/options-general.php"
PLUGIN_ROUTE = "/echo-ai-connect/v1/connect"  # есть у плагина Echo AI Connect с кнопкой «Разрешить» (1.1.0 и новее)


def _authorize_endpoint(raw, plugin=False):
    """Строка authentication["application-passwords"]["endpoints"]["authorization"] из ответа корня REST API или None.
    plugin: подключают по ссылке клиента. Стоит плагин Echo AI Connect, значит нужна страница его настроек в той же
    админке: там доступ дает администратор, а пользователя с ролью «Автор» плагин создает сам (решение 1325)."""
    try:
        node = data = _loads(raw)
        for key in ("authentication", "application-passwords", "endpoints", "authorization"):
            node = node[key]
        routes = data.get("routes")
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if not isinstance(node, str) or not 0 < len(node) <= 500:
        return None
    if plugin and isinstance(routes, dict) and PLUGIN_ROUTE in routes and node.endswith(CORE_PAGE):
        return node[:-len(CORE_PAGE)] + PLUGIN_PAGE
    return node


def _ssl_cause(exc):
    """Только неверный сертификат: это постоянный отказ. Сброс рукопожатия и прочие SSL-сбои бывают временными."""
    seen = 0
    while exc is not None and seen < 8:
        if isinstance(exc, ssl.SSLCertVerificationError):
            return True
        exc, seen = exc.__cause__ or exc.__context__, seen + 1
    return False


def _publish_error(e):
    if isinstance(e, _Blocked):
        return Rejected("адрес сайта указывает на внутренний адрес или недопустим")
    if isinstance(e, _NoResolve):
        return NotSent("имя сайта не разрешилось")
    if isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
        if _ssl_cause(e):
            return Rejected("сертификат сайта не прошел проверку")
        return NotSent("соединение с сайтом не установлено")
    if isinstance(e, (httpx.UnsupportedProtocol, httpx.InvalidURL)):
        return Rejected("адрес сайта недопустим")
    return Unknown("ответ площадки не получен (%s)" % type(e).__name__)  # таймаут, обрыв, любой сбой после отправки


def _safe_json(raw):
    try:
        return _loads(raw)
    except ValueError:
        return None


def _media_item(d):
    """(id, адрес файла) из ответа медиатеки или None: адрес http или https, без пробелов, до 500 знаков."""
    if not isinstance(d, dict) or not isinstance(d.get("id"), int) or isinstance(d.get("id"), bool):
        return None
    url = d.get("source_url")
    if not isinstance(url, str) or not re.fullmatch(r"https?://[\x21-\x7e]{1,490}", url):
        return None
    return d["id"], url


def _media_status_error(status, headers, raw, what="картинка"):
    """Ответ на загрузку файла (what: или проверку раздела) без успеха: постоянный отказ Rejected, временный NotSent (записи еще нет)."""
    if status == 429:
        try:
            wait = max(0, min(int(headers.get("Retry-After", "")), 3600))
        except ValueError:
            wait = None
        raise NotSent("площадка просит подождать (429)", retry_after=wait)
    if status >= 500 or status in (408, 425):
        raise NotSent("%s: ответ площадки HTTP %d, записи еще нет" % (what, status))
    code = _code(raw)
    if status == 413:
        raise Rejected("картинка слишком велика для сайта (HTTP 413)")
    raise Rejected("%s: площадка отказала (HTTP %d%s)" % (what, status, ", " + code if code else ""))


def _marker(token):
    return "<!-- ref:%s -->" % token


def _has_key(post, token):
    """Точное совпадение комментария в сыром содержимом (поиск WordPress ищет подстроку)."""
    content = post.get("content")
    raw = content.get("raw") if isinstance(content, dict) else None
    return isinstance(raw, str) and _marker(token) in raw


def _published(post):
    link = post.get("link")
    return Published(str(post["id"]), link if isinstance(link, str) else "", str(post.get("status", "")))


def _is_json(raw):
    try:
        _loads(raw)
    except ValueError:
        return False
    return True


def _code(raw):
    try:
        code = _loads(raw).get("code")
    except (ValueError, AttributeError):
        return ""
    return code if isinstance(code, str) and _CODE_RE.match(code) else ""


def _post_result(status, headers, raw):
    if status in (200, 201):
        try:
            d = _loads(raw)
            if isinstance(d, dict) and isinstance(d.get("id"), int) and isinstance(d.get("link"), str):
                return _published(d)
        except ValueError:
            pass
        raise Unknown("площадка ответила успехом, но запись в ответе не разобрана")
    if status == 429:
        try:
            wait = max(0, min(int(headers.get("Retry-After", "")), 3600))
        except ValueError:
            wait = None
        raise NotSent("площадка просит подождать (429)", retry_after=wait)
    if status >= 500 or status == 408 or status < 200:
        raise Unknown("ответ площадки HTTP %d" % status)
    if 300 <= status < 400:
        raise Rejected("площадка перенаправляет запрос: укажите точный адрес сайта (HTTP %d)" % status)
    code = _code(raw)
    raise Rejected("площадка отказала (HTTP %d%s)" % (status, ", " + code if code else ""))


def _edit_net_error(e, write=False):
    if isinstance(e, _Blocked):
        return EditError("blocked")
    if isinstance(e, _NoResolve):
        return EditError("resolve")
    if isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
        return EditError("tls" if _ssl_cause(e) else "network")  # соединения не было: запрос не ушел
    return EditError("no_reply", sent=write)  # таймаут, обрыв после отправки


def _edit_json(status, raw, write):
    if status in (200, 201):
        try:
            data = _loads(raw)
        except ValueError:
            raise EditError("unexpected", sent=write) from None
        return data
    if status == 401:
        raise EditError("auth")
    if status == 403:
        raise EditError("forbidden")
    if status == 404:
        raise EditError("not_found")
    if status == 429:
        raise EditError("rate_limited")
    if status >= 500 or status == 408 or status < 200:
        raise EditError("server", sent=write)
    raise EditError("unexpected", sent=write)


def _connect_view(data, write):
    """Ответ плагина Echo AI. Чужая форма ответа за состояние не принимается (unexpected)."""
    values = data.get("values") if isinstance(data, dict) and data.get("plugin") == "echo-ai-connect" else None
    if (not isinstance(values, dict) or not isinstance(data.get("can_write"), bool)
            or any(not isinstance(values.get(k), str) or len(values[k]) > 128 for k in CONNECT_KEYS)):
        raise EditError("unexpected", sent=write)
    return {"can_write": data["can_write"], "values": {k: values[k] for k in CONNECT_KEYS}}


def _link_view(data, write):
    if (not isinstance(data, dict) or data.get("plugin") != "echo-ai-connect" or not isinstance(data.get("builder"), bool)
            or not isinstance(data.get("content_sha256"), str)):
        raise EditError("unexpected", sent=write)
    rewrite = data.get("rewrite")
    return {"content_sha256": data["content_sha256"], "builder": data["builder"],
            "rewrite": rewrite if isinstance(rewrite, bool) else None}


def _retire_view(data, post_id, write):
    kinds = {"status": str, "content_sha256": str, "to": int, "goal": str, "incoming": int, "trash": bool, "free": bool}
    if (not isinstance(data, dict) or data.get("plugin") != "echo-ai-connect" or data.get("post") != post_id
            or any(type(data.get(k)) is not kind for k, kind in kinds.items())):
        raise EditError("unexpected", sent=write)
    return {k: data[k] for k in kinds}


def _raw(node):
    value = node.get("raw") if isinstance(node, dict) else None
    return value if isinstance(value, str) else None


def _post_state(d, write=False, text=False):
    """Разбор записи в context=edit. Любое отклонение формы это EditError: неполный ответ за состояние не принимаем."""
    try:
        title, excerpt, content = _raw(d.get("title")), _raw(d.get("excerpt")), _raw(d.get("content"))
        cats = d.get("categories")
        ok = (isinstance(d.get("id"), int) and not isinstance(d.get("id"), bool) and title is not None
              and excerpt is not None and content is not None and isinstance(d.get("status"), str)
              and isinstance(d.get("modified_gmt"), str) and isinstance(d.get("link"), str)
              and isinstance(d.get("slug"), str) and isinstance(d.get("type"), str) and isinstance(d.get("author"), int)
              and isinstance(cats, list) and all(isinstance(c, int) for c in cats))
    except AttributeError:
        ok = False
    if not ok:
        raise EditError("unexpected", sent=write)
    return PostState(post_id=d["id"], status=d["status"], type=d["type"], link=d["link"], slug=d["slug"],
                     modified=d["modified_gmt"][:40], title=title, excerpt=excerpt,
                     content_sha256=hashlib.sha256(content.encode("utf-8", "replace")).hexdigest(),
                     has_marker=bool(_MARKER_RE.search(content)), categories=tuple(sorted(cats)), author=d["author"],
                     extra=_post_extra(d), content=content if text else "",
                     rendered=str(d["content"].get("rendered") or "") if text else "")


def _post_extra(d) -> dict:
    """Поля записи, которых правка заголовка или описания касаться не должна. Нет поля в ответе: значение по умолчанию
    (один и тот же ответ дает одно и то же), поэтому старый WordPress без поля не дает ложного расхождения."""
    tags = d.get("tags")
    media = d.get("featured_media")
    return {"tags": sorted(t for t in tags if isinstance(t, int)) if isinstance(tags, list) else [],
            "featured_media": media if isinstance(media, int) and not isinstance(media, bool) else 0,
            "password": d.get("password") if isinstance(d.get("password"), str) else "",
            "sticky": d.get("sticky") is True,
            "date_gmt": str(d.get("date_gmt"))[:40] if d.get("date_gmt") is not None else ""}
