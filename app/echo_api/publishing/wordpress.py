"""Адаптер публикации на WordPress: REST API и пароль приложения (Issue #108, решения 19 и 35).

Что делает: создает запись (`POST /wp-json/wp/v2/posts`), сверяет по ключу идемпотентности перед повтором из unknown,
проверяет права пароля приложения. Состояние publication, повторы и расписание остаются у публикатора (#95).

Проверено на живом WordPress 6.5 (локальный, не клиентский), от чего зависит схема:
- мета-поле `echo_key`, не зарегистрированное на сайте через register_meta, WordPress молча отбрасывает, а поиска по мета-полю
  в ядре REST нет. Поэтому ключ надежно хранится только в теле записи: HTML-комментарий `<!-- echo_key:<токен> -->`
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
- Пароль приложения не попадает в repr, исключения, журналы и в тексты ответов. Тела ответов площадки в ошибки не копируются,
  только короткий код WordPress из белого списка символов.
- Размер читаемого ответа ограничен, общий срок вызова не больше двух минут (правило 3 раздела «Публикация без дублей»).
"""
import concurrent.futures
import hashlib
import hmac
import ipaddress
import json
import re
import socket
import ssl
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

from .base import (
    AMBIGUOUS,
    FOUND,
    KEY_RE,
    NOT_FOUND,
    SLUG_RE,
    NotSent,
    Published,
    Reconciled,
    ReconcileError,
    Rejected,
    Unknown,
)

TIMEOUT = httpx.Timeout(connect=10.0, read=60.0, write=30.0, pool=5.0)
TOTAL_DEADLINE = 110.0       # секунд на один вызов: меньше 2 минут правила 3
MAX_BODY = 4 * 1024 * 1024   # байт ответа, который мы готовы читать
MAX_PAGES = 5                # страниц по 100 записей при сверке; больше значит, что что-то не так
SLUG_VARIANTS = 20           # slug, slug-2 ... slug-20 при проверке неоднозначных
DNS_TIMEOUT = 10.0
MIN_SECRET = 32
USER_AGENT = "EchoAI-Publisher/1.0"
_CODE_RE = re.compile(r"^[a-z0-9_]{1,60}$")
# права, которых у пароля приложения для публикации быть не должно (у роли «Редактор» их нет)
EXCESSIVE_CAPS = ("manage_options", "install_plugins", "activate_plugins", "edit_plugins", "update_core", "edit_users",
                  "create_users", "delete_users", "promote_users", "switch_themes", "edit_theme_options", "install_themes")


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
    credentials | forbidden | unexpected. Тексты для клиента строит кабинет, здесь только коды."""
    ok: bool
    problem: str | None = None
    can_publish: bool = False
    can_reconcile: bool = False
    excessive_caps: tuple = ()


class _Blocked(Exception):
    """Адрес не прошел проверку (внутренний, схема, порт): запрос не отправлялся."""


class _NoResolve(Exception):
    """Имя не разрешилось: запрос не отправлялся."""


def _system_resolver(host, port):
    """getaddrinfo без срока может висеть минутами: ограничиваем 10 секундами (поток-одиночка, зависший остается фоном)."""
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        fut = ex.submit(socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM)
        return [ai[4][0] for ai in fut.result(timeout=DNS_TIMEOUT)]
    except concurrent.futures.TimeoutError as e:
        raise OSError("DNS: срок вышел") from e
    finally:
        ex.shutdown(wait=False)


def _is_public(addr):
    ip = ipaddress.ip_address(addr)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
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
        # trust_env=False: переменные HTTP(S)_PROXY сервера не должны менять путь, по которому уходит пароль
        self._client = httpx.Client(transport=transport, timeout=TIMEOUT, follow_redirects=False, trust_env=False,
                                    headers={"User-Agent": USER_AGENT, "Accept": "application/json"})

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

    def _target(self):
        """(url, headers, extensions) для запроса на проверенный IP исходного имени."""
        scheme, host, port, path = self._base
        if self._allow_local:
            netloc = host if port == (443 if scheme == "https" else 80) else "%s:%d" % (host, port)
            return ["%s://%s%s" % (scheme, netloc, path)], {}, {}
        try:
            addrs = self._resolver(host, port)
        except OSError as e:
            raise _NoResolve() from e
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

    def _request(self, method, route, *, params=None, payload=None):
        """Один HTTP-вызов. Возвращает (status, headers, body). Исключения httpx и _Blocked/_NoResolve идут наружу;
        порядок адресов: к следующему IP переходим только если соединение не установлено (запрос не ушел)."""
        deadline = self._clock() + TOTAL_DEADLINE
        urls, headers, ext = self._target()
        last = None
        for base in urls:
            left = deadline - self._clock()
            if left <= 0:
                raise httpx.ConnectTimeout("срок вызова исчерпан до соединения")
            timeout = httpx.Timeout(connect=min(10.0, left), read=min(60.0, left), write=min(30.0, left), pool=5.0)
            try:
                with self._client.stream(method, base + "/wp-json/wp/v2" + route, params=params, json=payload,
                                         headers=headers, extensions=ext, timeout=timeout,
                                         auth=self._auth) as r:
                    body = bytearray()
                    for chunk in r.iter_bytes():
                        body += chunk
                        if len(body) > MAX_BODY or self._clock() > deadline:
                            raise httpx.ReadTimeout("ответ слишком большой или слишком долгий")
                    return r.status_code, r.headers, bytes(body)
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                if _ssl_cause(e):
                    raise
                last = e
        raise last

    # --- публикация ------------------------------------------------------------------------------------------------

    def publish(self, article):
        marker = _marker(self._token(article.key))
        body = {"title": article.title, "slug": article.slug, "status": "publish", "content": marker + "\n" + article.html}
        if article.excerpt:
            body["excerpt"] = article.excerpt
        try:
            status, headers, raw = self._request("POST", "/posts", payload=body)
        except _Blocked as e:
            raise Rejected("адрес сайта указывает на внутренний адрес или недопустим") from e
        except _NoResolve as e:
            raise NotSent("имя сайта не разрешилось") from e
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as e:
            if _ssl_cause(e):
                raise Rejected("сертификат сайта не прошел проверку") from e
            raise NotSent("соединение с сайтом не установлено") from e
        except (httpx.UnsupportedProtocol, httpx.InvalidURL) as e:
            raise Rejected("адрес сайта недопустим") from e
        except Exception as e:  # таймаут, обрыв, любой сбой после отправки: пост мог выйти
            raise Unknown("ответ площадки не получен (%s)" % type(e).__name__) from e
        return _post_result(status, headers, raw)

    # --- сверка ----------------------------------------------------------------------------------------------------

    def reconcile(self, key, slug):
        if not KEY_RE.match(key) or not SLUG_RE.match(slug):
            raise ValueError("ключ или slug недопустимы")
        me = self._get("/users/me", {"context": "edit"})
        caps = me.get("capabilities") if isinstance(me, dict) else None
        if not isinstance(caps, dict) or not caps.get("edit_posts"):
            raise ReconcileError("нет доступа: пользователь не авторизован или не может править записи")
        if not caps.get("edit_others_posts"):
            # не видим чужие записи и записи, переданные другому автору: «ничего не найдено» было бы ненадежным
            raise ReconcileError("права ниже роли «Редактор»: сверка невозможна")
        token = self._token(key)
        by_key, others = {}, {}
        for status in ("any", "trash"):  # status=any не включает корзину
            for p in self._get_list("/posts", {"search": token, "status": status, "context": "edit"}):
                if _has_key(p, token):
                    by_key[p["id"]] = p
        variants = [slug] + ["%s-%d" % (slug, n) for n in range(2, SLUG_VARIANTS + 1)]
        # запасной путь: поиск сайта мог не сработать (плагин поиска), тогда запись с нашим ключом найдется по slug
        for p in self._get_list("/posts", {"slug": ",".join(variants), "status": "any", "context": "edit"}):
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

    def _get(self, route, params):
        try:
            status, _, raw = self._request("GET", route, params=params)
        except _Blocked as e:
            raise ReconcileError("адрес сайта недопустим") from e
        except Exception as e:
            raise ReconcileError("нет ответа площадки (%s)" % type(e).__name__) from e
        if status in (401, 403):
            raise ReconcileError("нет доступа (HTTP %d)" % status)
        if status != 200:
            raise ReconcileError("неожиданный ответ площадки (HTTP %d)" % status)
        try:
            return json.loads(raw)
        except ValueError as e:
            raise ReconcileError("ответ площадки не JSON") from e

    def _get_list(self, route, params):
        out = []
        for page in range(1, MAX_PAGES + 1):
            try:
                status, headers, raw = self._request("GET", route, params=dict(params, per_page=100, page=page))
            except _Blocked as e:
                raise ReconcileError("адрес сайта недопустим") from e
            except Exception as e:
                raise ReconcileError("нет ответа площадки (%s)" % type(e).__name__) from e
            if status in (401, 403):
                raise ReconcileError("нет доступа (HTTP %d)" % status)
            if status != 200:
                raise ReconcileError("неожиданный ответ площадки (HTTP %d)" % status)
            try:
                items = json.loads(raw)
            except ValueError as e:
                raise ReconcileError("ответ площадки не JSON") from e
            if not isinstance(items, list) or not all(isinstance(i, dict) and isinstance(i.get("id"), int) for i in items):
                raise ReconcileError("ответ площадки неожиданной формы")
            out += items
            try:
                total = int(headers["X-WP-TotalPages"])  # без заголовка (CDN, WAF) полноту списка проверить нельзя
            except (KeyError, ValueError):
                raise ReconcileError("нет числа страниц в ответе площадки") from None
            if page >= total:
                return out
        raise ReconcileError("слишком много совпадений при сверке")

    # --- проверка доступа для кабинета -----------------------------------------------------------------------------

    def check_access(self):
        """Не меняет ничего на сайте: один GET /users/me. Никогда не бросает исключений, возвращает AccessReport."""
        try:
            status, _, raw = self._request("GET", "/users/me", params={"context": "edit"})
        except _Blocked:
            return AccessReport(False, "url")
        except _NoResolve:
            return AccessReport(False, "resolve")
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            return AccessReport(False, "tls" if _ssl_cause(e) else "network")
        except Exception:
            return AccessReport(False, "network")
        if 300 <= status < 400:
            return AccessReport(False, "redirect")
        if status == 401:
            return AccessReport(False, "credentials")
        if status == 403:
            return AccessReport(False, "forbidden")
        if status == 404:
            return AccessReport(False, "rest_disabled")
        try:
            caps = json.loads(raw).get("capabilities") if status == 200 else None
        except (ValueError, AttributeError):
            caps = None
        if not isinstance(caps, dict):
            return AccessReport(False, "unexpected")
        return AccessReport(True, None, can_publish=bool(caps.get("publish_posts")), can_reconcile=bool(caps.get("edit_others_posts")),
                            excessive_caps=tuple(c for c in EXCESSIVE_CAPS if caps.get(c)))


def _ssl_cause(exc):
    """Только неверный сертификат: это постоянный отказ. Сброс рукопожатия и прочие SSL-сбои бывают временными."""
    seen = 0
    while exc is not None and seen < 8:
        if isinstance(exc, ssl.SSLCertVerificationError):
            return True
        exc, seen = exc.__cause__ or exc.__context__, seen + 1
    return False


def _marker(token):
    return "<!-- echo_key:%s -->" % token


def _has_key(post, token):
    """Точное совпадение комментария в сыром содержимом (поиск WordPress ищет подстроку)."""
    content = post.get("content")
    raw = content.get("raw") if isinstance(content, dict) else None
    return isinstance(raw, str) and _marker(token) in raw


def _published(post):
    link = post.get("link")
    return Published(str(post["id"]), link if isinstance(link, str) else "", str(post.get("status", "")))


def _code(raw):
    try:
        code = json.loads(raw).get("code")
    except (ValueError, AttributeError):
        return ""
    return code if isinstance(code, str) and _CODE_RE.match(code) else ""


def _post_result(status, headers, raw):
    if status in (200, 201):
        try:
            d = json.loads(raw)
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
