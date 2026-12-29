"""Проба сайта клиента без его участия (Refs #104). Только стандартная библиотека.

Вызов: probe(url) -> словарь с датой проверки (checked_at). Что определяет: движок (wordpress, tilda, bitrix, static (сайт из генератора: Astro, Hugo, Next.js и др.),
unknown), номера счетчиков Метрики в коде главной, ответ главной, HTTPS и редиректы, robots.txt, sitemap, noindex.

Правила честности: нет данных = «нет данных», не ноль и не «нет счетчика». Сайт недоступен: у каждого раздела
status «no_data» и причина. Счетчик через тег-менеджер или внешний скрипт: «не определено», не «нет».

Защита от SSRF: только http и https, порты 80 и 443, адреса только публичные (проверка после разрешения имени и на
каждом редиректе; соединение идет на проверенный адрес, а не на имя, поэтому подмена DNS между проверкой и
соединением не работает), лимит редиректов, таймауты, лимит размера ответа, сжатие отключено, свой User-Agent.
Собственный адрес сервера закрыт, кроме имен сайтов, которые сервер сам отдает как статику (echo-ai.tech, www и
подтвержденные блоги клиентов): решение 102, Issue #438, own_site_name.
Тела ответов и заголовки в журнал не пишутся. Секретов модуль не читает и не хранит.

Обнаружение для кабинета (Issue #496, discover=True; открытая проба с лендинга его не включает): поле domain (держатель
серверов имен и запись Domain Connect, только DNS, см. domain_info) и поле blog (есть ли блог). Блог ищется без
открытия адресов из чужих страниц: ссылка с главной и адрес из карты сайта только записываются (и только на этом же
домене), а новый запрос к сайту один: /wp-json/wp/v2/posts у WordPress, через ту же защиту от SSRF.
"""
import base64
import codecs
import collections
import datetime as dt
import html.parser
import http.client
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
import unicodedata
import urllib.parse

from echo_api import domain_info, robots_txt

USER_AGENT = 'EchoAI-SiteProbe/1.0 (+https://echo-ai.tech/)'
ALLOWED_PORTS = {'http': 80, 'https': 443}
MAX_URL = 2048
MAX_REDIRECTS = 5
PUBLIC_MAX_REDIRECTS = 3  # открытая проба (аудит с лендинга): меньше переходов на каждый запрос
MAX_ADDRESSES = 4  # сколько адресов из DNS пробуем при соединении
CONNECT_TIMEOUT = 5.0
TOTAL_TIMEOUT = 25.0  # все запросы к сайту одной пробы; DNS обнаружения (domain_info.DNS_BUDGET, 8 с) сверху, вместе 33 с, окно running 45 с
DNS_TIMEOUT = 5.0
LIMIT_PAGE = 1024 * 1024
LIMIT_ROBOTS = 256 * 1024
LIMIT_SITEMAP = 2 * 1024 * 1024
LIMIT_JSON = 256 * 1024
MAX_SITEMAPS = 3
BLOG_SEGMENTS = ('blog', 'news', 'stati', 'articles')  # первая часть пути, по которой узнаем раздел блога
BLOG_LINK_TEXTS = ('блог', 'blog')
# первые части пути, при которых ссылка с текстом «Блог» считается блогом (к четырем выше по пути; /careers с текстом «Блог» нет)
BLOG_TEXT_SEGMENTS = BLOG_SEGMENTS + ('blogs', 'novosti', 'journal', 'zhurnal')
MAX_LINKS = 2000  # ссылок главной и адресов карты сайта, которые разбираем при поиске блога
REDIRECT_CODES = {301, 302, 303, 307, 308}


# Имя сайта не находится в DNS. Текст читает клиент на «Обзоре» и в мастере: простыми словами, без «разрешается» (Issue #696).
DNS_MISSING = 'Сайт с таким адресом не найден (проверьте, что адрес написан без ошибок)'

# https не отвечает, а http отвечает (№1206, замечание 27). Только в пробе кабинета: аудит смотрит такой сайт по http.
NO_HTTPS = 'На сайте не работает защищенное соединение (https)'


# страница ответила переходом, за которым мы не пошли
MOVED = frozenset({"foreign_host", "blocked_redirect", "bad_redirect", "too_many_redirects"})


# коды проверки сертификата OpenSSL (X509_V_ERR_*). Остальные отказы (нет промежуточного сертификата, корень не из
# общего списка, в том числе российский): untrusted, часть браузеров такой сайт открывает
CERT_PROBLEMS = {9: 'expired', 10: 'expired', 18: 'self_signed', 62: 'name'}


class ProbeError(Exception):
    """Запрос не выполнен. code: короткий код причины, message: текст для человека."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message
        self.tls_failed = False  # https не заработал: до ответа сайта дело не дошло
        self.tls = None  # чем плох сертификат: ключ CERT_PROBLEMS (только код tls)


# ---------------------------------------------------------------- проверка адреса

_SIX_TO_FOUR = ipaddress.ip_network('2002::/16')
_TEREDO = ipaddress.ip_network('2001::/32')
_GLOBAL_V6 = ipaddress.ip_network('2000::/3')  # из IPv6 разрешен только глобальный unicast
# Собственный адрес сервера Echo AI (docs/STATUS.md). Сам по себе он внутренний: на нем же api.echo-ai.tech
# (echo-api за Caddy) и кабинет. Исключение только по имени сайта (решение 102, Issue #438): см. own_site_name.
OWN_ADDRESSES = frozenset({'159.194.252.11'})
# Наша зона: в ней к собственному адресу пускаются только имена статического сайта ниже, остальные (api., app. и любые
# будущие) запрещены всегда, даже если попадут в список блогов.
OWN_ZONE = 'echo-ai.tech'
# Сайты, которые Caddy на нашем сервере отдает как статику (ops/Caddyfile, блоки echo-ai.tech и www.echo-ai.tech).
# Сверку с ops/Caddyfile держит тест app/tests/test_own_sites.py, CaddyfileGuardTests: имя с reverse_proxy сюда не попадет.
OWN_STATIC_SITES = frozenset({'echo-ai.tech', 'www.echo-ai.tech'})


def _no_extra_hosts():
    return frozenset()


# Источник остальных имен, которые наш сервер отдает как статику: подтвержденные и включенные блоги клиентов
# (решение 90). Модуль не ходит в базу сам: источник ставит приложение (echo_api.own_sites.install).
_own_hosts_source = _no_extra_hosts


def set_own_hosts_source(source):
    """source() -> множество имен. Возвращает прежний источник (для тестов)."""
    global _own_hosts_source
    previous, _own_hosts_source = _own_hosts_source, source
    return previous


def own_hosts():
    """Имена, с которыми можно соединяться с собственным адресом: статический сайт и имена из источника.
    Сбой источника не открывает ничего лишнего: остается только статический сайт."""
    try:
        extra = frozenset(_own_hosts_source())
    except Exception:  # noqa: BLE001 - источник ходит в базу; проба не должна падать
        extra = frozenset()
    return OWN_STATIC_SITES | extra


def own_site_name(host, allowed):
    """Можно ли с этим именем соединиться с собственным адресом. Caddy выбирает сайт по имени (Host и SNI), а имя
    уходит то же, что проверено, поэтому с разрешенным именем запрос попадает только в статический сайт или блог."""
    if host not in allowed:
        return False
    if host == OWN_ZONE or host.endswith('.' + OWN_ZONE):
        return host in OWN_STATIC_SITES
    return True


def is_own_ip(value):
    """True для собственного адреса сервера в обычной записи IPv4. Другие записи того же адреса (::ffff:, 6to4)
    исключения не получают и остаются запрещенными в is_public_ip."""
    ip = ipaddress.ip_address(value)
    return ip.version == 4 and str(ip) in OWN_ADDRESSES


def is_public_ip(value):
    """True только для адреса, до которого можно ходить из интернета (не внутренний, не служебный)."""
    ip = ipaddress.ip_address(value)
    if str(ip) in OWN_ADDRESSES:
        return False
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            return is_public_ip(ip.ipv4_mapped)
        if ip not in _GLOBAL_V6:
            return False
        if ip in _TEREDO:
            return False
        if ip in _SIX_TO_FOUR:
            return is_public_ip(ipaddress.IPv4Address((int(ip) >> 80) & 0xFFFFFFFF))
    return ip.is_global and not ip.is_multicast


def site_hosts(host):
    """Имена одного сайта для открытой пробы: адрес без www и с www. Другие поддомены и чужие домены это другой сайт."""
    base = host[4:] if host.startswith('www.') else host
    return frozenset((base, 'www.' + base))


def parse_url(url):
    """Разобрать и проверить адрес до сети. Возвращает (scheme, host, port, path_with_query)."""
    if not isinstance(url, str) or not url.strip():
        raise ProbeError('bad_url', 'Адрес пустой')
    url = url.strip()
    if len(url) > MAX_URL:
        raise ProbeError('bad_url', 'Адрес слишком длинный')
    if '://' not in url:
        url = 'https://' + url
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        raise ProbeError('bad_url', 'Адрес не разобран') from None
    scheme = parts.scheme.lower()
    if scheme not in ALLOWED_PORTS:
        raise ProbeError('bad_scheme', 'Разрешены только http и https')
    if parts.username is not None or parts.password is not None or '@' in parts.netloc:
        raise ProbeError('bad_url', 'Логин и пароль в адресе не поддерживаются')
    host = (parts.hostname or '').rstrip('.').lower()
    if not host:
        raise ProbeError('bad_url', 'В адресе нет имени сайта')
    folded = unicodedata.normalize('NFKC', host)  # nameprep кодека idna разворачивает «ﷺ» в 18 знаков: длины считаем и после него
    if any(len(name) > 253 or any(len(label) > 63 for label in name.split('.')) for name in (host, folded)):
        # до кодирования: кодек idna считает punycode за время, квадратичное по числу разных символов метки (метка из 2000
        # знаков стоит около 0,6 с); метка длиннее 63 знаков недопустима и после кодирования (приемка 7bfddd6)
        raise ProbeError('bad_url', 'Недопустимое имя сайта')
    try:
        host = host.encode('idna').decode('ascii')
    except UnicodeError:
        raise ProbeError('bad_url', 'Имя сайта не разобрано') from None
    if not re.fullmatch(r'[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*', host) or len(host) > 253:
        raise ProbeError('bad_url', 'Недопустимое имя сайта')
    last = host.rsplit('.', 1)[-1]
    if '.' not in host or last.isdigit() or last.startswith('0x') or host == 'localhost' or last == 'localhost':
        # IP-адреса (в любой записи), localhost и имена без точки: только доменные имена
        raise ProbeError('bad_host', 'Нужно доменное имя сайта, а не адрес или локальное имя')
    if port is not None and port != ALLOWED_PORTS[scheme]:
        raise ProbeError('bad_port', 'Разрешены только порты 80 и 443')
    path = urllib.parse.quote(parts.path or '/', safe="/%:@!$&'()*+,;=~")
    if parts.query:
        path += '?' + urllib.parse.quote(parts.query, safe="/?%:@!$&'()*+,;=~[]")
    return scheme, host, ALLOWED_PORTS[scheme], path


NAME_UNKNOWN = (socket.EAI_NONAME, getattr(socket, 'EAI_NODATA', socket.EAI_NONAME))  # только это «такого имени нет»


def resolve(host, port, timeout=None):
    """Разрешить имя в список адресов с ограничением времени."""
    box = {}

    timeout = min(DNS_TIMEOUT, timeout) if timeout else DNS_TIMEOUT

    def work():
        try:
            box['ips'] = list(dict.fromkeys(
                info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))
        except OSError as error:
            box['error'] = error

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(timeout)
    if 'ips' not in box:
        if thread.is_alive():
            raise ProbeError('timeout', 'Имя сайта не разрешилось вовремя')
        error = box.get('error')
        if error is not None and getattr(error, 'errno', None) not in NAME_UNKNOWN:
            # сбой службы имен или нашего сервера не значит, что сайта нет: по DNS_MISSING просят клиента проверить адрес
            raise ProbeError('timeout', 'Имя сайта не разрешилось: служба имен не ответила')
        raise ProbeError('dns', DNS_MISSING)
    return box['ips']


def connect(ip, port, timeout):
    return socket.create_connection((ip, port), timeout=timeout)


# ---------------------------------------------------------------- HTTP

class _Pinned(http.client.HTTPConnection):
    """Соединение на заранее проверенный адрес; имя нужно только для Host и TLS.
    Сторож: по сроку пробы сокет закрывается принудительно, поэтому медленный сервер (по байту раз в
    несколько секунд) не удерживает пробу дольше общего срока."""

    def __init__(self, host, port, scheme, ips, connector, context, remaining):
        super().__init__(host, port)
        self._scheme = scheme
        self._ips = ips[:MAX_ADDRESSES]
        self._connector = connector
        self._context = context
        self._remaining = remaining  # секунд до конца срока пробы; сам бросает ProbeError('timeout')
        self._live = None
        self._timer = None
        self.ready = False  # соединение установлено, для https вместе с рукопожатием

    def _kill(self):
        try:
            if self._live is not None:
                self._live.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def connect(self):
        sock = None
        last = None
        for ip in self._ips:
            timeout = min(CONNECT_TIMEOUT, self._remaining())
            try:
                sock = self._connector(ip, self.port, timeout)
                break
            except OSError as error:
                last = error
        if sock is None:
            raise last or OSError('нет адресов')
        self._live = sock
        self._timer = threading.Timer(self._remaining(), self._kill)
        self._timer.daemon = True
        self._timer.start()
        sock.settimeout(min(CONNECT_TIMEOUT, self._remaining()))
        if self._scheme == 'https':
            try:  # рукопожатие отдельным шагом, чтобы сторож видел уже обернутый сокет
                sock = self._context.wrap_socket(sock, server_hostname=self.host, do_handshake_on_connect=False)
                self._live = sock
                sock.do_handshake()
            except BaseException:
                self.release()
                raise
        self.sock = sock
        self.ready = True

    def release(self):
        """Конец запроса: снять сторожа и закрыть сокет. close() из http.client сторожа не трогает:
        он вызывается уже при разборе заголовков, а тело еще читается."""
        if self._timer is not None:
            self._timer.cancel()
        if self._live is not None:
            try:
                self._live.close()
            except OSError:
                pass
        self.close()


CHARSETS = {'windows-1251': 'cp1251', 'cp1251': 'cp1251', 'win-1251': 'cp1251', 'koi8-r': 'koi8-r', 'koi8-u': 'koi8-u',
            'iso-8859-5': 'iso-8859-5', 'windows-1252': 'cp1252', 'iso-8859-1': 'cp1252'}
_CHARSET = re.compile(r'charset\s{0,5}=\s{0,5}["\']?\s{0,5}([a-z0-9_-]{1,20})', re.I)
_META_CHARSET = re.compile(r'<meta\s[^>]{0,300}?' + _CHARSET.pattern, re.I)


def _declared_charset(response):
    """Кодировка, которую объявил сайт: заголовок ответа важнее метатега (стандарт HTML). None: не объявлена или не из списка."""
    declared = _CHARSET.search((response.header('content-type') or [''])[0][:500])
    declared = declared or _META_CHARSET.search(response.body[:4096].decode('ascii', 'replace'))
    return CHARSETS.get(declared[1].lower()) if declared else None


class Response:
    def __init__(self, url, status, headers, body, truncated, chain, elapsed_ms):
        self.url = url
        self.status = status
        self.headers = headers  # список пар (имя в нижнем регистре, значение)
        self.body = body
        self.truncated = truncated
        self.chain = chain  # [(код, адрес)] по переходам
        self.elapsed_ms = elapsed_ms

    def header(self, name):
        name = name.lower()
        return [value for key, value in self.headers if key == name]

    @property
    def text(self):
        """Тело страницы текстом. Верный UTF-8 читаем как UTF-8, что бы ни объявлял сайт; иначе в кодировке из заголовка
        ответа или метатега (старые сайты в windows-1251), но только из списка CHARSETS; иначе с заменой битых знаков."""
        try:  # у обрезанного по пределу тела последний знак может быть неполным
            return codecs.getincrementaldecoder('utf-8')().decode(self.body, final=not self.truncated)
        except UnicodeDecodeError:
            return self.body.decode(_declared_charset(self) or 'utf-8', 'replace')


class Fetcher:
    """Один запуск пробы: общий срок и проверка адресов на каждом переходе."""

    def __init__(self, resolver=resolve, connector=connect, context=None, clock=time.monotonic,
                 allowed_hosts=None, max_redirects=MAX_REDIRECTS, own_hosts=None):
        """allowed_hosts: только эти имена (запрос и каждый редирект); None: любые публичные (закрытая проба кабинета).
        own_hosts: имена, с которыми можно к собственному адресу сервера; None: общий список (own_hosts()), читается
        только когда DNS вернул собственный адрес; frozenset(): собственный адрес запрещен целиком."""
        self.resolver = resolver
        self.connector = connector
        self.context = context or ssl.create_default_context()
        self.clock = clock
        self.deadline = clock() + TOTAL_TIMEOUT
        self.allowed_hosts = allowed_hosts
        self.max_redirects = max_redirects
        self.own_hosts = None if own_hosts is None else frozenset(own_hosts)

    def left(self):
        remaining = self.deadline - self.clock()
        if remaining <= 0:
            raise ProbeError('timeout', 'Время проверки вышло')
        return remaining

    def checked_ips(self, host, port):
        self.left()
        try:
            if self.resolver is resolve:
                ips = resolve(host, port, self.left())
            else:
                ips = self.resolver(host, port)
            self.left()
        except ProbeError:
            raise
        except OSError:
            raise ProbeError('dns', DNS_MISSING) from None
        if not ips:
            raise ProbeError('dns', DNS_MISSING)
        own_ok = None
        for ip in ips:
            try:
                if is_own_ip(ip):
                    if own_ok is None:
                        own_ok = self.own_allowed(host)
                    if own_ok:
                        continue  # наш сервер, имя статического сайта или блога: проверка разрешена
                public = is_public_ip(ip)
            except ValueError:
                public = False
            if not public:
                # хотя бы один внутренний адрес в ответе DNS: отказ целиком, без выбора «хорошего»
                raise ProbeError('blocked_address', 'Адрес сайта внутренний или служебный: проверка запрещена')
        return ips

    def own_allowed(self, host):
        """Собственный адрес только с именем из списка и только при контексте с проверкой сертификата. Порт уже
        проверен parse_url: на 443 TLS подтверждает, что отвечает сайт с этим именем; на 80 TLS нет, там Caddy
        публичного адреса отдает только переадресации на https, а переход проверяется заново (решение 102)."""
        context = self.context
        if context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname:
            return False
        allowed = own_hosts() if self.own_hosts is None else self.own_hosts
        return own_site_name(host, allowed)

    def get(self, url, limit, follow=True, request_headers=None):
        """request_headers: дополнительные заголовки запроса (например Authorization). С ними follow должен быть
        False: заголовок с ключом не уходит на адрес из редиректа."""
        if request_headers and follow:
            raise ValueError('заголовки только без перехода по редиректам')
        if request_headers and any(k.lower() == 'host' for k in request_headers):
            # Caddy выбирает сайт по Host: подмена Host увела бы запрос с проверенного имени (решение 102)
            raise ValueError('заголовок Host задается только проверенным именем')
        started = self.clock()
        chain = []
        for hop in range(self.max_redirects + 1):
            try:
                scheme, host, port, path = parse_url(url)
            except ProbeError as error:
                if hop == 0:
                    raise
                raise ProbeError('blocked_redirect', 'Редирект на запрещенный адрес: ' + error.message) from None
            if self.allowed_hosts is not None and host not in self.allowed_hosts:
                # открытая проба ходит только на введенный сайт: чужой хост (редирект, sitemap) не запрашиваем
                raise ProbeError('foreign_host', 'Адрес ведет на другой сайт: проверяется только введенный')
            try:
                ips = self.checked_ips(host, port)
            except ProbeError as error:
                if hop and error.code == 'blocked_address':
                    raise ProbeError('blocked_address', 'Редирект на внутренний или служебный адрес') from None
                if hop and error.code == 'dns':  # введенный адрес живой: мертвое имя стоит в переадресации
                    raise ProbeError('dns', 'Редирект на ненайденный адрес') from None
                raise
            try:
                response = self._once(scheme, host, port, path, ips, limit, request_headers)
            except ProbeError as error:
                error.tls_failed = error.tls_failed and hop == 0  # после перехода https самого сайта уже ответил
                raise
            status, headers, body, truncated = response
            current = '%s://%s%s' % (scheme, host, path)
            if follow and status in REDIRECT_CODES:
                location = next((v for k, v in headers if k == 'location'), None)
                chain.append((status, current))
                if not location:
                    raise ProbeError('bad_redirect', 'Редирект без адреса')
                try:  # http.client читает заголовки как latin-1; сырой UTF-8 в Location возвращаем в UTF-8
                    location = location.encode('latin-1').decode('utf-8')
                except UnicodeError:
                    pass
                url = urllib.parse.urljoin(current, location.strip())
                continue
            return Response(current, status, headers, body, truncated, chain,
                            int((self.clock() - started) * 1000))
        error = ProbeError('too_many_redirects', 'Слишком много редиректов')
        error.chain = [address for _code, address in chain] + [url]  # переходы с последней целью: по ним находят цикл (Issue #970)
        raise error

    def _once(self, scheme, host, port, path, ips, limit, extra=None):
        self.left()
        connection = _Pinned(host, port, scheme, ips, self.connector, self.context, self.left)
        try:
            return self._exchange(connection, host, path, limit, extra)
        except ProbeError as error:
            error.tls_failed = scheme == 'https' and not connection.ready
            raise

    def _exchange(self, connection, host, path, limit, extra):
        sent = {'Host': host, 'User-Agent': USER_AGENT, 'Accept': 'text/html,application/xml,*/*;q=0.5',
                'Accept-Encoding': 'identity', 'Connection': 'close'}
        sent.update(extra or {})
        try:
            connection.request('GET', path, headers=sent)
            response = connection.getresponse()
            body = bytearray()
            truncated = False
            while True:
                self.left()
                chunk = response.read(min(16384, limit + 1 - len(body)))
                if not chunk:
                    break
                body += chunk
                if len(body) > limit:
                    del body[limit:]
                    truncated = True
                    break
            self.left()  # принудительно закрытый сторожем сокет выглядит как конец тела
            headers = [(k.lower(), v) for k, v in response.getheaders()]
            return response.status, headers, bytes(body), truncated
        except ssl.SSLError as error:
            failure = ProbeError('tls', 'Ошибка сертификата или TLS: ' + type(error).__name__)
            if isinstance(error, ssl.SSLCertVerificationError):
                failure.tls = CERT_PROBLEMS.get(getattr(error, 'verify_code', None), 'untrusted')
            raise failure from None
        except TimeoutError:
            raise ProbeError('timeout', 'Сайт не ответил вовремя') from None
        except (ValueError, http.client.InvalidURL):
            raise ProbeError('bad_url', 'Адрес содержит недопустимые символы') from None
        except (OSError, http.client.HTTPException):
            if self.clock() >= self.deadline:
                raise ProbeError('timeout', 'Сайт не ответил вовремя') from None
            raise ProbeError('connection', 'Сайт недоступен') from None
        finally:
            connection.release()


# ---------------------------------------------------------------- разбор страницы

class _Meta(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.metas = []  # (name, content)
        self.links = []  # (rel, href)
        self.assets = []  # адреса скриптов и стилей: <script src>, <link href> (признаки генератора сайта, решение 849)
        self.gatsby_root = False  # корневой блок id="___gatsby"
        self.tilda = False  # атрибуты data-tilda-* у настоящих тегов
        self.allrecords = False  # блок Тильды id="allrecords"
        self.code = []  # теги и скрипты без текста страницы: статья о движке не делает сайт сайтом на этом движке
        self.running = []  # из них скрипты, которые браузер выполняет
        self._script = None  # внутри script: выполняется ли он
        self._templates = 0  # внутри <template> содержимое странице не принадлежит

    def handle_starttag(self, tag, attrs):
        if tag == 'template':
            self._templates += 1
        if self._templates:
            return
        data = {k.lower(): (v or '') for k, v in attrs}
        self.code.append(self.get_starttag_text() or '')
        self._script = _runs(data) if tag == 'script' else None
        self.tilda = self.tilda or 'data-tilda-project-id' in data or 'data-tilda-page-id' in data
        self.allrecords = self.allrecords or data.get('id', '').lower() == 'allrecords'
        if tag == 'meta' and 'name' in data:
            self.metas.append((data['name'].lower(), data.get('content', '')))
        elif tag == 'link' and 'rel' in data:
            self.links.append((data['rel'].lower(), data.get('href', '')))
        if tag == 'script' and data.get('src') and len(self.assets) < 500:
            self.assets.append(data['src'].strip())
        elif tag == 'link' and data.get('href') and len(self.assets) < 500:
            self.assets.append(data['href'].strip())
        if data.get('id') == '___gatsby':
            self.gatsby_root = True

    def handle_endtag(self, tag):
        if tag == 'template' and self._templates:
            self._templates -= 1
        elif tag == 'script':
            self._script = None

    def handle_data(self, data):
        if self._script is not None and not self._templates:
            self.code.append(data)
            if self._script:
                self.running.append(data)


def parse_meta(text):
    parser = _Meta()
    try:
        parser.feed(text)
        parser.close()
    except (ValueError, AssertionError):  # разбор мусорной разметки не должен ронять пробу
        return parser
    return parser


def _short(value, limit=80):
    return re.sub(r'\s+', ' ', value).strip()[:limit]


def _own_asset(value, prefix, origin):
    """Адрес ресурса страницы на этом же сайте и начинается с prefix (/_astro/): относительный или своего хоста.
    Чужие адреса (CDN другого сайта, картинка в статье) признаком генератора этого сайта не считаются."""
    v = value.strip().lower()
    if v.startswith(prefix) or v.startswith('.' + prefix):
        return True
    if not origin or not v.startswith(('http://', 'https://', '//')):
        return False
    parsed = urllib.parse.urlsplit(v if not v.startswith('//') else 'https:' + v)
    own = urllib.parse.urlsplit(origin.lower()).hostname or ''
    host = parsed.hostname or ''
    return bool(own) and host.removeprefix('www.') == own.removeprefix('www.') and parsed.path.startswith(prefix)


def detect_engine(text, headers, meta, wp_json=None, origin=None):
    """Движок по признакам. Возвращает {'value', 'evidence'}. Неясно или конфликт признаков = unknown.
    origin: адрес сайта, чтобы отличить свои ресурсы /_astro/ от чужих."""
    low = '\n'.join(meta.code).lower()
    header_map = {}
    for key, value in headers:
        header_map.setdefault(key, []).append(value)
    generators = [c for n, c in meta.metas if n == 'generator']
    generator = ' '.join(generators)
    strong = {'wordpress': [], 'tilda': [], 'bitrix': [], 'static': []}
    weak = {'wordpress': [], 'tilda': [], 'bitrix': [], 'static': []}
    strong_static_gens = []  # генератор каждого сильного признака static
    weak_static_gens = []  # генератор каждого слабого признака static (слабые разных генераторов не складываются)
    static_gens = []  # все узнанные генераторы; имя в ответе выбирается ниже по решающим признакам (решение 874)

    # каждый meta generator отдельно: два тега (Hugo и WordPress) дают два сильных признака и спор, а не первый по порядку
    wp_gen = next((g for g in generators if g.lower().strip().startswith('wordpress')), None)
    if wp_gen is not None:
        strong['wordpress'].append('generator: ' + _short(wp_gen))
    if any('api.w.org' in v for v in header_map.get('link', [])) or \
            any('api.w.org' in rel + href for rel, href in meta.links):
        strong['wordpress'].append('ссылка на REST API WordPress (api.w.org)')
    if wp_json:
        strong['wordpress'].append('/wp-json/ отвечает как WordPress REST API')
    if '/wp-content/' in low:
        weak['wordpress'].append('/wp-content/ в коде')
    if '/wp-includes/' in low:
        weak['wordpress'].append('/wp-includes/ в коде')

    if meta.tilda:
        strong['tilda'].append('атрибуты data-tilda-* в коде')
    if any('tildamode' in code.lower() for code in meta.running):
        strong['tilda'].append('переменная tildamode в коде')
    if meta.allrecords:
        strong['tilda'].append('блок id="allrecords"')
    if 'tildacdn.' in low:
        weak['tilda'].append('ресурсы tildacdn')
    if 't-records' in low:
        weak['tilda'].append('класс t-records')
    if (urllib.parse.urlsplit(origin or '').hostname or '').lower().endswith('.tilda.ws'):
        strong['tilda'].append('адрес на tilda.ws')

    if 'bitrix' in generator.lower():
        strong['bitrix'].append('generator: ' + _short(generator))
    if any('bitrix' in v.lower() for v in header_map.get('x-powered-cms', [])):
        strong['bitrix'].append('заголовок X-Powered-CMS: Bitrix')
    if any('bitrix_sm_' in v.lower() for v in header_map.get('set-cookie', [])):
        strong['bitrix'].append('cookie BITRIX_SM_*')
    if '/bitrix/js/' in low:
        weak['bitrix'].append('/bitrix/js/ в коде')
    if '/bitrix/templates/' in low:
        weak['bitrix'].append('/bitrix/templates/ в коде')
    if 'bitrix_sessid' in low or 'bx.message(' in low:
        weak['bitrix'].append('скрипты ядра Битрикса (BX.*)')

    # сайт, собранный генератором из файлов (обычно хранится в git): Astro, Hugo, Next.js и другие
    # сильные признаки только в своих тегах: meta generator, свои скрипты и стили /_astro/, корневой блок Gatsby;
    # то же слово в тексте статьи или в чужом адресе картинки остается слабым признаком (приемка PR 849, З1)
    for g in generators:
        g_low = g.lower().strip()
        hit = next((gen for prefix, gen in _STATIC_GENERATORS if g_low.startswith(prefix)), None)
        if hit:
            strong['static'].append('generator: ' + _short(g))
            static_gens.append(hit)
            strong_static_gens.append(hit)
            break
    if any(_own_asset(a, '/_astro/', origin) for a in meta.assets):
        strong['static'].append('свои скрипты или стили /_astro/')
        static_gens.append('astro')
        strong_static_gens.append('astro')
    elif '/_astro/' in low:
        weak['static'].append('/_astro/ в коде')
        static_gens.append('astro')
        weak_static_gens.append('astro')
    if meta.gatsby_root or any(_own_asset(a, '/_gatsby/', origin) for a in meta.assets):
        strong['static'].append('корневой блок или ресурсы Gatsby')
        static_gens.append('gatsby')
        strong_static_gens.append('gatsby')
    elif '/_gatsby/' in low or '___gatsby' in low:
        weak['static'].append('следы Gatsby в коде')
        static_gens.append('gatsby')
        weak_static_gens.append('gatsby')
    if '/_next/static/' in low:
        weak['static'].append('/_next/static/ в коде')
        static_gens.append('next')
        weak_static_gens.append('next')
    if any(g.lower().strip().startswith('next.js') for g in generators):
        weak['static'].append('generator: ' + _short(generator))
        static_gens.append('next')
        weak_static_gens.append('next')
    if '/_nuxt/' in low:
        weak['static'].append('/_nuxt/ в коде')
        static_gens.append('nuxt')
        weak_static_gens.append('nuxt')
    if any(g.lower().strip().startswith('nuxt') for g in generators):
        weak['static'].append('generator: ' + _short(generator))
        static_gens.append('nuxt')
        weak_static_gens.append('nuxt')

    # слабые признаки static считаются по одному генератору: /_astro/ и ___gatsby в тексте (два разных) не складываются
    static_weak_ok = any(weak_static_gens.count(g) >= 2 for g in set(weak_static_gens))
    # имя генератора у static: от сильного признака, иначе от генератора с двумя слабыми (не первое по порядку проверок)
    weak_pair = [g for g in weak_static_gens if weak_static_gens.count(g) >= 2]
    static_gens = (strong_static_gens or weak_pair)[:1]

    def enough(name):
        if strong[name]:
            return True
        return static_weak_ok if name == 'static' else len(weak[name]) >= 2
    found = {name: strong[name] + weak[name] for name in strong if enough(name)}
    # static только по слабым признакам и любой признак CMS рядом: спор, а не «сайт из файлов» (хвост PR 849, #870)
    cms_sign = any(strong[n] or weak[n] for n in ('wordpress', 'tilda', 'bitrix'))
    if 'static' in found and not strong['static'] and cms_sign:
        names = sorted(set(found) | {n for n in ('wordpress', 'tilda', 'bitrix') if strong[n] or weak[n]})
        if not any(strong[n] for n in found if n != 'static'):
            return {'value': 'unknown', 'evidence': ['признаки нескольких движков: ' + ', '.join(names)]}
        found.pop('static')
    if len(found) == 1:
        name = next(iter(found))
        return _engine_result(name, found[name], static_gens)
    if len(found) > 1:
        solid = [name for name in found if strong[name]]
        if len(solid) == 1:
            return _engine_result(solid[0], found[solid[0]], static_gens)
        evidence = ['признаки нескольких движков: ' + ', '.join(sorted(found))]
        return {'value': 'unknown', 'evidence': evidence}
    return {'value': 'unknown', 'evidence': []}


# начало meta generator (в нижнем регистре) -> имя генератора; порядок важен только для общих начал
_STATIC_GENERATORS = (
    ('astro', 'astro'), ('hugo', 'hugo'), ('gatsby', 'gatsby'), ('jekyll', 'jekyll'), ('eleventy', 'eleventy'),
    ('hexo', 'hexo'), ('docusaurus', 'docusaurus'), ('vuepress', 'vuepress'), ('vitepress', 'vitepress'),
)


def _engine_result(name, evidence, static_gens):
    """Ответ detect_engine; у static дополнительно generator (astro, hugo, next и т.д., иначе None)."""
    result = {'value': name, 'evidence': evidence}
    if name == 'static':
        result['generator'] = static_gens[0] if static_gens else None
    return result


# Кавычка строки JavaScript. Номер в кавычках и window["ym"](...) это те же вставки.
_Q = r'["\'`]'
_YM = r'\bym(?:' + _Q + r'\])?\s*(?:\?\.\s*)?\(\s*'
_YM_VIA = r'\bym(?:' + _Q + r'\])?\s*(?:\?\.|\.)\s*(?:call|apply)\s*\([^,()]{0,80},\s*'
_COUNTER_PATTERNS = (
    re.compile(_YM + _Q + r'?(\d{5,10})' + _Q + r'?\s*,\s*' + _Q + 'init' + _Q),
    # ym.call(window, 555001, "init") и ym.apply(window, [555001, "init"])
    re.compile(_YM_VIA + r'\[?\s*' + _Q + r'?(\d{5,10})' + _Q + r'?\s*,\s*' + _Q + 'init' + _Q),
    re.compile(r'mc\.yandex\.(?:ru|com)/watch/(\d{5,10})'),
    re.compile(r'mc\.yandex\.(?:ru|com)/metrika/tag\.js\?id=(\d{5,10})'),
    re.compile(r'\byaCounter(\d{5,10})\b'),
)
# Счетчик включают, а вместо номера переменная или вызов (отчет #1206). Первая группа: чем задан номер.
_NUMBERLESS = re.compile(_YM + r'(?!' + _Q + r'?\d{5,10}\b)([^\s,;][^,;]{0,80}),\s*' + _Q + 'init' + _Q)
_NUMBERLESS_VIA = re.compile(_YM_VIA + r'\[?\s*(?!' + _Q + r'?\d{5,10}\b)([^\s,;\[][^,;]{0,80}),\s*' + _Q + 'init' + _Q)
# Номер и «init» рядом, но вызывают не ym, а короткое имя (track = window.ym). Что это Метрика, не доказано: номер есть,
# установка не подтверждена
_LOOSE = re.compile(r'(?<![\w.$])' + _Q + r'?(\d{5,10})' + _Q + r'?\s*,\s*' + _Q + 'init' + _Q)
# Цели и просмотры без init рядом: счетчик включает другой файл
_YM_USE = re.compile(_YM + _Q + r'?(\d{5,10})' + _Q + r'?\s*,')
# Прежний код Метрики: new Ya.Metrika({id: 555001, ...}). Ключ бывает в кавычках, перед ним вложенные параметры.
_CONSTRUCTOR = re.compile(r'\bYa(?:\.Metrika2?|\[' + _Q + 'Metrika2?' + _Q + r'\])\s*\(\s*')
_OBJECT_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*+"?|\'(?:[^\'\\]|\\.)*+\'?|[{}\[\]()]|[^"\'{}\[\]()]++', re.S)
_ID_KEY = re.compile(r'(?:^|[{,])\s*' + _Q + '?id' + _Q + r'?\s*:\s*([^\s,}]{1,100})')
_NUMBER = re.compile(_Q + r'?(\d{5,10})' + _Q + '?')
MAX_OBJECT = 3000  # знаков параметров, среди которых ищем id
MAX_CONSTRUCTORS = 50  # сколько вызовов разбираем: их число задает чужая страница
_LOADER = re.compile(r'/(?:metrika|yandex-metrica-watch)/(?:tag|watch)\w*\.js')  # загрузчик Метрики: счетчик есть, даже если номера не видно
_NAME = re.compile(r'[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*')
MAX_NAMES = 5  # сколько разных переменных с номером разбираем
# Тильда: счетчик из настроек проекта. Шаблон по чужому описанию, на живом сайте Тильды не сверен.
_TILDA_ID = re.compile(r'\bmainMetrikaId\s*=\s*["\'](\d{5,10})')
_TAG_MANAGERS = (
    ('googletagmanager.com/gtm.js', 'Google Tag Manager'),
    ('googletagmanager.com/ns.html', 'Google Tag Manager'),
    ('tagmanager.yandex', 'Яндекс Тег-менеджер'),
)


# Разбор страницы на работающий код, спящий код и все остальное (read_code). Номер в видимом тексте, в комментарии HTML
# или в ссылке не говорит о сайте ничего; номер в спящем коде говорит, что вставка есть, но не что она работает.
_RAW_TEXT = frozenset(('script', 'style', 'textarea', 'title', 'xmp', 'iframe', 'noembed', 'noframes'))  # разметки внутри нет
_RAW_KEPT = frozenset(('textarea', 'iframe', 'noembed', 'noframes'))  # здесь код держат для отложенной загрузки
_FOREIGN = frozenset(('svg', 'math'))  # внутри них «/>» закрывает элемент, а <title>, <style>, <noscript> не особые
_HTML_INSIDE = frozenset(('foreignobject', 'desc', 'title', 'mi', 'mo', 'mn', 'ms', 'mtext'))  # а внутри этих снова HTML
# Эти теги браузер внутри svg не держит: сам закрывает незакрытый svg
_BREAKOUT = frozenset(('b', 'big', 'blockquote', 'body', 'br', 'center', 'code', 'dd', 'div', 'dl', 'dt', 'em', 'embed',
                       'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'head', 'hr', 'i', 'img', 'li', 'listing', 'menu', 'meta',
                       'nobr', 'ol', 'p', 'pre', 'ruby', 's', 'small', 'span', 'strong', 'strike', 'sub', 'sup',
                       'table', 'tt', 'u', 'ul', 'var'))
_MARKUP = re.compile(r'<(?:!--|!|\?|/(?![A-Za-z])|/?(?=[A-Za-z]))')
_COMMENT_END = re.compile(r'--!?>')
_COMMENT = re.compile(r'<!--(?:-?>|(?:(?!--!?>).)*+(?:--!?>)?)', re.S)
_TAG_NAME = re.compile(r'[^\s/>]*')
_BETWEEN = re.compile(r'[\s/]*')
_ATTR_NAME = re.compile(r'=?[^\s/>=]*')
_UNQUOTED = re.compile(r'[^\s>]*')
_SPACES = re.compile(r'\s*')
# атрибуты с текстом для человека и адресами ссылок: их пишут и посетители, о коде сайта они не говорят
_PRELOAD = re.compile(r'(?<!\S)(?:modulepreload|preload|prefetch)(?!\S)', re.I)
_TEXT_ATTRS = frozenset(('href', 'title', 'alt', 'placeholder', 'content', 'value', 'cite', 'action', 'label'))
_NAMING_ATTRS = _TEXT_ATTRS | {'id', 'class', 'name', 'for', 'style', 'type', 'rel', 'src'}  # функций не зовут
_MAX_ATTR_NAME = 32
MAX_NESTED = 100  # глубже вложенные svg не считаем: их число задает чужая страница


# Типы, с которыми браузер выполняет script. Любой другой тип это блок данных: так менеджеры согласия и отложенной
# загрузки держат код выключенным (text/plain, rocketlazyloadscript).
_JS_TYPES = frozenset(('text/javascript', 'application/javascript', 'application/ecmascript',
                       'application/x-ecmascript', 'application/x-javascript', 'text/ecmascript', 'text/javascript1.0',
                       'text/javascript1.1', 'text/javascript1.2', 'text/javascript1.3', 'text/javascript1.4',
                       'text/javascript1.5', 'text/jscript', 'text/livescript', 'text/x-ecmascript', 'text/x-javascript'))


def _data_code(src):
    """Код из src="data:...": так оптимизаторы скорости (LiteSpeed и другие) откладывают встроенные скрипты."""
    head, comma, body = src.strip().partition(',')
    if not comma or not head.lower().startswith('data:'):
        return ''
    body = urllib.parse.unquote(body)
    if not head.lower().rstrip().endswith(';base64'):
        return body
    try:
        return base64.b64decode(body + '=' * (-len(body) % 4)).decode('utf-8', 'replace')
    except ValueError:
        return ''


def _tag_end(text, at):
    """(позиция за «>» тега, его атрибуты: имя -> значение, закрыт ли тег). Кавычка открывает значение только сразу после
    «=»: внутри значения без кавычек это обычный знак. «>» и «<!--» внутри значения в кавычках тег не заканчивают и
    комментарий не начинают. Из повторных атрибутов действует первый."""
    attrs = {}
    while True:
        at = _BETWEEN.match(text, at).end()
        if at >= len(text):
            return at, attrs, False
        if text[at] == '>':
            return at + 1, attrs, True
        name = _ATTR_NAME.match(text, at)
        at = _SPACES.match(text, name.end()).end()
        key = name.group().lower() if name.end() - name.start() <= _MAX_ATTR_NAME else ''
        value = ''
        if text[at:at + 1] == '=':
            at = _SPACES.match(text, at + 1).end()
            if text[at:at + 1] in ('"', "'"):
                end = text.find(text[at], at + 1)
                if end < 0:
                    return len(text), attrs, False
                value, at = text[at + 1:end], end + 1
            else:
                end = _UNQUOTED.match(text, at).end()
                value, at = text[at:end], end
        if key and key not in attrs:
            attrs[key] = html.unescape(value) if '&' in value else value


# Cloudflare Rocket Loader переписывает обычные скрипты в «<метка>-text/javascript» и сам выполняет у каждого посетителя
_ROCKET_LOADER = re.compile(r'\A[0-9a-f]{8,64}-(?=.)')  # только начало значения: иначе разбор квадратичный


def _runs(attrs):
    """Выполнит ли браузер такой script сразу. nomodule выключает только обычный скрипт, модуль его не замечает."""
    kind = attrs.get('type')
    if kind is None:
        language = attrs.get('language', '')
        kind = 'text/' + language if language else ''
    kind = _ROCKET_LOADER.sub('', kind.lower(), count=1)
    if kind == 'module':
        return True
    return 'nomodule' not in attrs and (not kind or kind.strip(' \t\r\n\f') in _JS_TYPES)


# Комментарии JavaScript. «//» внутри строки, шаблонной строки и регулярного выражения комментарием не считается.
# Незакрытое тянется до конца строки или текста, поэтому возвратов нет и время растет вместе с размером.
_JS_MARK = re.compile(r'["\'`/(){}]|<!--')
_JS_STRING = {'"': re.compile(r'"(?:[^"\\\n\r]|\\.)*+"?', re.S), "'": re.compile(r"'(?:[^'\\\n\r]|\\.)*+'?", re.S)}
_JS_NOTE = re.compile(r'(?://|<!--)[^\n\r\u2028\u2029]*+|/\*(?:[^*]|\*(?!/))*+(?:\*/)?', re.S)
_JS_REGEX = re.compile(r'/(?![/*])(?:[^/\\\n\r\[]|\\.|\[(?:[^\]\\\n\r]|\\.){0,100}+\]){1,500}+/')
_JS_TEMPLATE = re.compile(r'(?:[^`\\$]|\\.|\$(?!\{))*+', re.S)  # часть шаблонной строки до «`» или «${»
# после этого «/» начинает регулярное выражение, а не деление
_JS_VALUE_NEXT = re.compile(r'(?:\A|[=(,:;!&|?{\[+\-*%~^<]|=>|(?<![\w$.])(?:return|typeof|case|in|of|do|else|void|delete))\Z')
_JS_HEAD = re.compile(r'(?<![\w$.])(?:if|while|for|with)\Z')  # скобка после этих слов это условие, а не значение


def _split_js(body):
    """(код, который выполняется, остальное: комментарии и строки с кодом внутри). Вызов внутри строки это данные, а
    выражение внутри ${} выполняется: шаблонная строка выходит сложением частей, `a${b}c` как `a`+(b)+`c`."""
    out, notes = [], []
    opened = []  # открытые скобки: '(' условие ли это, '{' номер части шаблонной строки или None
    before, at = '', 0  # before: конец уже прочитанного кода без пробелов и комментариев

    def literal(parts):
        text = '${}'.join(out[i][1:-1] for i in parts)
        if '(' in text and 'init' in text:
            notes.append(text)
            for i in parts:
                out[i] = '""'

    def template(start, parts):
        """Прочитать часть шаблонной строки с позиции start: до ее конца или до «${»."""
        end = _JS_TEMPLATE.match(body, start).end()
        parts.append(len(out))
        out.append('`' + body[start:end] + '`')
        if body.startswith('${', end):
            out.append('+(')
            opened.append(parts)
            return end + 2, '('
        literal(parts)
        return end + 1, '`'

    while True:
        found = _JS_MARK.search(body, at)
        stop = found.start() if found else len(body)
        plain = body[at:stop]
        out.append(plain)
        plain = plain.rstrip()
        if plain:
            before = plain[-12:]
        if found is None:
            break
        mark, at = found.group(), found.end()
        if mark in _JS_STRING:
            text = _JS_STRING[mark].match(body, stop).group()
            at, before = stop + len(text), '"'
            if '(' in text and 'init' in text:
                notes.append(text)
                text = '""'
            out.append(text)
        elif mark == '`':
            at, before = template(at, [])
        elif mark == '<!--' or body.startswith(('//', '/*'), stop):
            text = _JS_NOTE.match(body, stop).group()
            at = stop + len(text)
            notes.append(text)
            out.append(' ')
        elif mark == '/':
            value = _JS_VALUE_NEXT.search(before) and not before.endswith(('++', '--'))
            regex = _JS_REGEX.match(body, stop) if value else None
            before = '/'
            if regex:  # кавычки и скобки внутри него ничего не открывают
                notes.append(regex.group())
                at, mark, before = regex.end(), '/./', '"'
            out.append(mark)
        elif mark == '}' and opened and isinstance(opened[-1], list):
            out.append(')+')
            at, before = template(at, opened.pop())
        else:
            out.append(mark)
            if mark in '({':
                opened.append(mark == '(' and bool(_JS_HEAD.search(before)))
                before = mark
            else:
                head = opened.pop() if opened and not isinstance(opened[-1], list) else False
                before = ';' if mark == ')' and head else mark  # после if (…) начинается новое выражение
    for parts in opened:
        if isinstance(parts, list):  # шаблонная строка не закрыта
            literal(parts)
    return ''.join(out), notes


# Функция, которую вызывают по имени: объявление, присваивание, метод объекта или класса. Тело стрелочной функции бывает
# и без скобок. Обработчики (window.onload = function) не спят: их вызывает браузер. Имя в кавычках (ключ объекта) и остальные строки названы раньше скобок, чтобы скобки внутри них не считались.
_JS_ARGS = r'\([^(){}]{0,300}\)'
_JS_FN = (r'(?:async\s{0,20})?(?:function\s{0,20}\*?\s{0,20}(?:[\w$]{1,60}\s{0,20})?' + _JS_ARGS + r'\s{0,20}\{'
          r'|(?:' + _JS_ARGS + r'|[\w$]{1,60})\s{0,20}=>\s*+\{?+)')
_JS_CLASS = r'(?:\s{1,20}extends\s[^{};]{1,100})?\s{0,20}\{'
_JS_BLOCK = re.compile(
    r'\bfunction(?:\s{1,20}|\s{0,20}\*\s{0,20})(?P<function>[\w$]{1,60})\s{0,20}' + _JS_ARGS + r'\s{0,20}\{'
    r'|(?<![.\w$])class\s{1,20}(?!extends\b)(?P<class>[\w$]{1,60})' + _JS_CLASS +
    r'|(?<![.\w$])(?:(?:window|self|globalThis)\.)?(?P<assigned>[\w$]{1,60})\s{0,20}=\s{0,20}(?:' + _JS_FN +
    r'|(?P<kind>class(?:\s{1,20}(?!extends\b)[\w$]{1,60})?' + _JS_CLASS + r'|\{))'
    r'|(?<![.\w$])(?P<owner>[\w$]{1,60})(?:\.prototype)?\.(?P<added>[\w$]{1,60})\s{0,20}=\s{0,20}' + _JS_FN +
    r'|(?<![.\w$"\'])(?P<quote>["\']?)(?P<key>[\w$]{1,60})(?P=quote)\s{0,20}'
    r'(?:' + _JS_ARGS + r'\s{0,20}\{|:\s{0,20}(?:' + _JS_FN + r'|(?P<nested>\{)))'
    r'|(?<![.\w$])(?P<field>[\w$]{1,60})\s{0,20}=(?![=>])'
    r'|"(?:[^"\\\n\r]|\\.)*+"?|\'(?:[^\'\\\n\r]|\\.)*+\'?|`(?:[^`\\]|\\.)*+`?'
    r'|[{}()\[\];,\n]', re.S)
_JS_NAME = re.compile(r'[A-Za-z_$][\w$]*')
_JS_EXPORT = re.compile(r'(?<![\w$.])export\Z')
_JS_WORD_BEFORE = re.compile(r'(?<![\w$.])(?:var|let|const)\Z')


def _declares(code, start, listed):
    """Начинается ли здесь инструкция. Функция с именем внутри вызова или выражения (addEventListener("load", function f(){}),
    export default function f(){}) кому-то передана, поэтому спящей не считается. listed: присваивание вне скобок, запятая
    перед ним это перечисление (var z=1,consent=function(){}), а не параметр вызова. Обычный export никому функцию не
    передает: встроенный модуль другие не импортируют."""
    before = code[max(0, start - 200):start]
    head = before.rstrip()
    if head.endswith('async') and not head[:-5].endswith(('.', '$', '_')):
        before = head[:-5]
        head = before.rstrip()
    if _JS_EXPORT.search(head):
        before = head[:-6]
        head = before.rstrip()
    if not head:
        return start <= 200
    return head[-1] in ';{})' or listed and head[-1] == ',' or bool(_JS_WORD_BEFORE.search(head)) or (
        '\n' in before[len(head):] and head[-1] not in '(,=:?!&|+-*/%~^<>[.')


# Где имя упомянуто как вызов или передача, а не как текст, ключ объекта или метод другого объекта.
_JS_QUOTED = re.compile(r'(\[\s{0,20})?("(?:[^"\\\n\r]|\\.)*+"?|\'(?:[^\'\\\n\r]|\\.)*+\'?|`(?:[^`\\]|\\.)*+`?)', re.S)
_JS_KEY = re.compile(r'(?<=[{,])(\s{0,200}+)(?:(?:async|get|set)\s{1,20})?\*?\s{0,20}[\w$]{1,60}\s{0,20}(?=:|\([^(){}]{0,300}\)\s{0,20}\{)')
_JS_USE = re.compile(r'(new\s{1,20})?(?<![\w$])([A-Za-z_$][\w$]*+)(\s{0,20}\??\.\s{0,20}#?)?')
_JS_LITERAL = re.compile(r'(?<![.\w$])([\w$]{1,60})\s{0,20}=\s{0,20}\{')
_JS_STATEMENT = re.compile(r'(?:\A|[;{}\n])[ \t]{0,40}+([A-Za-z_$][\w$]*+)\s{0,20}\([^(){}]{0,300}\)[ \t]{0,40}+(?=[;}\n]|\Z)')  # track();
_JS_STATIC = re.compile(r'(?<![\w$.])static\s+\Z')
_JS_ROUNDS = 3  # функция, которую зовет только спящая функция, тоже спит: столько раз повторяем разбор
_JS_SPACE = re.compile(r'\s*+')
_JS_MORE = re.compile(r'(?!\+\+|--)(?:[.(\[`+\-*/,?:&|=<>%^)\]};]|!=|(?:in|instanceof)\b)')  # следующая строка продолжает выражение
_JS_ENDED = re.compile(r'(?:[^(,=:?!&|+\-*/%~^<>\[.{]|\+\+|--|/\./)\Z')  # здесь перенос строки может закончить выражение
_JS_IMPLICIT = frozenset(('handleEvent', 'then', 'toString', 'valueOf', 'toJSON'))  # зовут без имени


class _Uses:
    """Упоминания имен в коде страницы. Строка упоминанием не считается, кроме window["later"] и строки с кодом
    (setTimeout("later()")); ключ объекта тоже ({later:true}, {later(){}})."""

    def __init__(self, code, called):
        text = _JS_QUOTED.sub(lambda m: m.group() if m.group(1) or '(' in m.group(2) else '""', code)
        text = self.text = _JS_KEY.sub(r'\1', text)
        self.called = called  # имена из атрибутов разметки: onload="start()"
        self.loose, self.made, self.bare = collections.Counter(), collections.Counter(), collections.Counter()
        self.members = collections.defaultdict(collections.Counter)  # {имя: {перед точкой: сколько раз}}
        self.statements = collections.Counter(_JS_STATEMENT.findall(text))
        before, stop = None, -1
        for use in _JS_USE.finditer(text):
            new, name, dot = use.groups()
            start = use.start(2)
            if start == stop:
                self.members[name][before] += 1
            elif start and text[start - 1] in '."\'`':
                self.members[name][None] += 1
            else:
                self.bare[name] += 1
            if not dot:
                (self.made if new else self.loose)[name] += 1
            before, stop = name, use.end() if dot else -1
        self.literals = {name for name in _JS_LITERAL.findall(text) if self.private(name)}
        # {имя: сколько раз оно стоит не у объекта страницы}; считаем один раз, иначе разбор многих объектов квадратичный
        self.foreign = {name: sum(count for before, count in members.items() if before not in self.literals)
                        for name, members in self.members.items()}

    def private(self, name, extends=False, declared=1):
        """Кроме объявления, имя стоит только перед точкой или после new (new наследника зовет методы родителя)."""
        return self.loose[name] <= declared and name not in self.called and not (extends and self.bare[name] > 1)

    def silent(self, name, declared, owner=None):
        """Имя больше нигде не вызвано и не передано. declared: сколько упоминаний дает само объявление. owner: чей это
        метод; одноименный метод другого объекта страницы к нему не относится."""
        others = self.foreign.get(name, 0)
        if owner in self.literals and name in self.members:
            others += self.members[name][owner]
        return others + (0 if owner else self.bare[name]) <= declared and name not in self.called

    def constructed(self, name):
        return bool(self.made[name] or self.made['this'])

    def only_iterators(self, name):
        """Генератор вызван, а перебор его не начат: `track();` само тело не выполняет."""
        return (self.statements[name] + 1 == self.bare[name] and name not in self.members
                and name not in self.called)


def _split_idle(active, called):
    """(active без функций, которые никто не вызывает, эти функции). Имя нигде больше не вызвано и не передано: включить
    функцию может только внешний файл, а этого не видно (вставка ждет согласия посетителя). Метод спит так же, но только
    у объекта или класса с именем, который никому не передан: переданный (new Vue(options)) вызывает методы сам."""
    idle = []
    for _ in range(_JS_ROUNDS):
        if 'init' not in active and 'Metrika' not in active:
            break
        active, found = _split_once(active, _Uses(active, frozenset(_JS_NAME.findall(called))))
        if not found:
            break
        idle.append(found)
    return active, '\n'.join(idle)


def _split_once(active, uses):
    private = uses.private
    owners = set()  # объекты, классы и функции этой страницы, которые никому не переданы
    stack, keep, idle, at, depth = [], [], [], 0, 0  # stack: (начало, объявление ли, box, имя); depth: открытые спящие
    inner = [0]  # сколько круглых и квадратных скобок открыто внутри каждого блока
    short = None  # начало спящей стрелочной функции без скобок и глубина блока, где она стоит
    blank = 0  # конец прочитанного пробела: переносы строк до него уже проверены, иначе разбор квадратичный

    def cut(begin, end):
        nonlocal at, depth
        depth -= 1
        keep.append(active[at:begin])
        idle.append(active[begin:end])
        at = end

    def line_ends(start):
        """Заканчивает ли перенос строки выражение (точки с запятой нет)."""
        nonlocal blank
        if start < blank:
            return False
        blank = _JS_SPACE.match(active, start).end()
        head = active[max(0, start - 100):start].rstrip()
        return (not head or bool(_JS_ENDED.search(head))) and not _JS_MORE.match(active, blank)

    for match in _JS_BLOCK.finditer(active):
        piece = match.group()
        if short and len(stack) == short[1] and not inner[-1] and (
                piece in ('}', ')', ']', ';', ',') or piece == '\n' and line_ends(match.start())):
            cut(short[0], match.start())
            short = None
        if piece == '}':
            begin, stated, _box, _name = stack.pop() if stack else (None, False, None, None)
            if len(inner) > 1:
                inner.pop()
            if begin is not None:
                rest = active[match.end():match.end() + 20].lstrip()
                if stated or not rest.startswith(('(', ')(')):  # присвоена и тут же вызвана; объявление так не вызвать
                    cut(begin, match.end())
                else:
                    depth -= 1
        elif piece in ('(', '['):
            inner[-1] += 1
        elif piece in (')', ']'):
            inner[-1] -= inner[-1] > 0
        elif piece not in (';', ',', '\n') and (piece == '{' or match.lastgroup):
            start, group = match.start(), match.groupdict()
            box, owner = (stack[-1][2:] if stack and not inner[-1] else (None, None))
            stated = bool(group['function'] or group['key'] and ':' not in piece)
            name, waits, opens = group['function'] or group['assigned'] or group['key'], False, None
            member = bool(box) and bool(group['key'] or box == 'class' and group['assigned'])
            if group['class'] or group['kind'] or group['nested']:
                name = group['class'] or name
                extends = 'extends' in piece
                shape = 'object' if group['nested'] or group['kind'] == '{' else 'class'
                if member and not extends and private(name, declared=0 if group['nested'] else 1):  # run(app.part)
                    opens = (shape, name)
                elif not group['key'] and private(name, extends) and _declares(active, start, not inner[-1]):
                    owners.add(name)
                    opens = (shape, name)
            elif group['field']:  # значение поля экземпляра без new не вычисляется
                waits = (box == 'class' and not uses.constructed(owner)
                         and not _JS_STATIC.search(active[max(0, start - 40):start]))
            elif group['added']:
                waits = (group['owner'] in owners and uses.silent(group['added'], 1, group['owner'])
                         and _declares(active, start, False))
            elif member:
                waits = (not uses.constructed(owner) if name == 'constructor'
                         else name not in _JS_IMPLICIT and uses.silent(name, 0, owner))
            elif name and not group['key']:
                stated_here = _declares(active, start, group['function'] is None and not inner[-1])
                iterator = '*' in piece.partition('(')[0]
                waits = stated_here and not name.startswith('on') and (
                    uses.silent(name, 1) or iterator and uses.only_iterators(name))
                if group['function'] and private(name) and stated_here:
                    owners.add(name)
            waits = bool(waits) and not depth
            if piece.endswith('{'):
                depth += waits
                stack.append((start if waits else None, stated) + (opens or (None, None)))
                inner.append(0)
            elif waits and not inner[-1]:
                depth += 1
                short = (start, len(stack))
    if short:
        cut(short[0], len(active))
    return ''.join(keep) + active[at:], '\n'.join(idle)


def read_code(text, called=None):
    """(работающий код страницы, спящий код). Работает то, что браузер выполнит или загрузит при открытии: тело script,
    адрес script и картинки. Спит то, что он сам не запустит, но может включить другой код или посетитель: script с чужим
    типом, <template>, <noscript>, обработчики и data-атрибуты, комментарии JavaScript. Видимый текст, комментарии HTML и
    ссылки не входят никуда. called: сюда складываем атрибуты, которые могут вызвать функцию страницы. Один проход: время растет вместе с размером страницы."""
    active, latent = [], []
    at = 0
    nested = []  # открытые <svg>, <math> и элементы внутри них, где снова начинается HTML
    templates = []  # открытые <template>: спит ли содержимое (теневое дерево из разметки браузер выполняет)
    while True:
        found = _MARKUP.search(text, at)
        if found is None:
            break
        start, mark = found.start(), found.group()
        if mark == '<!--':
            if text.startswith(('>', '->'), start + 4):  # «<!-->» и «<!--->» это законченные комментарии
                at = text.index('>', start + 4) + 1
            else:
                end = _COMMENT_END.search(text, start + 4)
                at = end.end() if end else len(text)
            continue
        if mark in ('<!', '<?') or (mark == '</' and not text[found.end():found.end() + 1].isalpha()):
            end = text.find('>', found.end())  # «<!x», «<?x», «</ x» браузер тоже читает как комментарий
            at = end + 1 if end >= 0 else len(text)
            continue
        name = _TAG_NAME.match(text, found.end())
        at, attrs, whole = _tag_end(text, name.end())
        if not whole:  # недописанный тег браузер отбрасывает вместе с остатком страницы
            break
        tag = name.group().lower()
        closed = text[at - 2:at] == '/>'
        if mark == '</':
            if nested and (tag == nested[-1] or nested[-1] in _FOREIGN and tag in nested):
                while nested.pop() != tag:
                    pass
            elif tag == 'template' and templates and not (nested and nested[-1] in _FOREIGN):
                templates.pop()
            continue
        if tag in _BREAKOUT:
            while nested and nested[-1] in _FOREIGN:
                nested.pop()
        foreign = bool(nested) and nested[-1] in _FOREIGN
        asleep = any(templates)
        latent.extend(value for key, value in attrs.items()
                      if value and key not in _TEXT_ATTRS and not key.startswith('aria-')
                      and not (key == 'src' and tag in ('script', 'img')))
        if called is not None:
            called.extend(value for key, value in attrs.items() if value and key not in _NAMING_ATTRS)
        if tag == 'link' and _PRELOAD.search(attrs.get('rel', '')):  # файл браузер загружает, а кто его включит, не видно
            latent.append(attrs.get('href', ''))
        if tag == 'img' and attrs.get('src'):
            (latent if asleep else active).append(attrs['src'])
        if tag in _FOREIGN:
            if not closed and len(nested) < MAX_NESTED:
                nested.append(tag)
        elif foreign and closed:
            if tag == 'script' and attrs.get('src'):
                latent.append(attrs['src'])
        elif foreign and tag != 'script':
            if tag in _HTML_INSIDE and len(nested) < MAX_NESTED:
                nested.append(tag)
        elif tag == 'template':
            templates.append(attrs.get('shadowrootmode', '').lower() not in ('open', 'closed'))
        elif tag == 'plaintext':
            break
        elif tag == 'noscript':
            end = re.compile(r'</noscript(?=[\s/>])', re.I).search(text, at)
            stop = end.start() if end else len(text)
            latent.append(html.unescape(_COMMENT.sub(' ', text[at:stop])))
            at = stop
        elif tag in _RAW_TEXT:
            end = re.compile(r'</%s(?=[\s/>])' % tag, re.I).search(text, at)
            stop = end.start() if end else len(text)
            body, at = text[at:stop], stop
            if tag == 'script':
                if foreign:  # у script внутри svg браузер смотрит только на type
                    latent.append(attrs.pop('src', ''))
                    attrs = {'type': attrs.get('type', '')}
                runs = _runs(attrs) and not asleep and end is not None  # незакрытый script браузер не выполняет
                if attrs.get('src'):
                    (active if runs else latent).append(attrs['src'])
                    if runs:
                        inline, notes = _split_js(_data_code(attrs['src']))
                        active.append(inline)
                        latent.extend(notes)
                if runs and 'src' not in attrs:
                    code, notes = _split_js(body)
                    active.append(code)
                    latent.extend(notes)
                else:
                    latent.append(body)
            elif tag in _RAW_KEPT:
                latent.append(html.unescape(body))
    return ';\n'.join(active), '\n'.join(latent)  # script кончился: следующий его выражение не продолжает


_JS_SLASH = re.compile(r'\\+([nrt]?)')


def _unquoted(code):
    """Код, который лежит внутри строк (Next.js, JSON): без обратных косых черт."""
    return _JS_SLASH.sub(lambda m: ' ' if m.group(1) else '', code) if '\\' in code else code


def _constructor_id(code, at):
    """Чем задан id в параметрах new Ya.Metrika(...), начиная с позиции at. Пустая строка: не нашли."""
    if code[at:at + 1] != '{':
        return ''
    top, depth, stop = [], 0, min(len(code), at + MAX_OBJECT)
    while at < stop:
        token = _OBJECT_TOKEN.match(code, at, stop)
        piece, at = token.group(), token.end()
        if piece in ('}', ']', ')'):
            depth -= 1
            if not depth:
                break
        elif piece in ('{', '[', '('):
            depth += 1
        elif depth == 1:  # id вложенных объектов (params, ecommerce) это не номер счетчика
            top.append(piece)
    found = _ID_KEY.search(''.join(top))
    return found.group(1) if found else ''


def _activations(code):
    """(номера, которые Метрика получает не буквальным первым параметром ym, есть ли включение, номер которого не
    доказан). Номер из переменной берем, только если ей везде присвоено одно и то же число; это все равно вывод, а не
    чтение, поэтому включение остается недоказанным."""
    names, numbers, unread = [], [], False
    calls = [m.group(1).strip() for pattern in (_NUMBERLESS, _NUMBERLESS_VIA) for m in pattern.finditer(code)]
    for count, match in enumerate(_CONSTRUCTOR.finditer(code)):
        if count >= MAX_CONSTRUCTORS:
            unread = True
            break
        value = _constructor_id(code, match.end())
        number = _NUMBER.fullmatch(value)
        if number:
            numbers.append(number.group(1))
        else:
            calls.append(value)
    for name in calls:
        unread = True
        if name not in names and len(names) < MAX_NAMES and _NAME.fullmatch(name):
            names.append(name)
    for name in names:
        values = {v.strip('"\'`') for v in re.findall(
            r'(?<![\w$.])' + re.escape(name) + r'\s*=(?![=>])\s*([^\s;,)}]{1,40})', code)}
        value = values.pop() if len(values) == 1 else ''
        if re.fullmatch(r'\d{5,10}', value) and value not in numbers:
            numbers.append(value)
    return numbers, unread


def find_counters(text, truncated=False):
    """Счетчики Метрики в коде. status: found, not_determined (номер не прочитан, тег-менеджер или страница прочитана не
    полностью), not_found_in_html (в коде главной нет, внешние скрипты не проверялись). ids это все номера в коде;
    inactive те из них, что встретились только в спящем коде: номер обнаружен, установка не подтверждена. unsure: на сайте
    может стоять еще один счетчик, которого не видно, и второй код сами не ставим: number (Метрика включается, номер не
    прочитан), manager (тег-менеджер), truncated (страница прочитана не вся)."""
    called: list[str] = []
    active, latent = read_code(text, called)
    active, idle = _split_idle(active, '\n'.join(called))
    every = _unquoted('\n'.join((latent, idle, active)))
    ids, running, notes = [], set(), []
    unread = False
    for source in (active, every):
        numbers = [m.group(1) for pattern in _COUNTER_PATTERNS for m in pattern.finditer(source)]
        named, hidden = _activations(source)
        unread = unread or hidden
        tilda = [m.group(1) for m in _TILDA_ID.finditer(source)]
        if source is every:
            numbers += _LOOSE.findall(every) + _YM_USE.findall(every)
        for number in numbers + named + tilda:
            if number not in ids:
                ids.append(number)
            if source is active:
                running.add(number)
        for number in tilda:
            note = 'Номер ' + number + ' из mainMetrikaId (Тильда): шаблон не сверен на живом сайте'
            if note not in notes:
                notes.append(note)
    low = every.lower()
    managers = sorted({label for needle, label in _TAG_MANAGERS if needle in low})
    if not running and _LOADER.search(active) or not ids and _LOADER.search(every):
        unread = True  # Метрика загружается, а номер в другом файле
    unsure = 'number' if unread else 'manager' if managers else 'truncated' if truncated else None
    if ids:
        result = {'status': 'found', 'ids': ids}
    elif unsure:
        result = {'status': 'not_determined', 'ids': [], 'reason': {
            'number': 'Код Метрики на странице есть, но номер счетчика прочитать не удалось',
            'manager': 'Счетчик может быть внутри тег-менеджера: ' + ', '.join(managers),
            'truncated': 'Страница прочитана не полностью'}[unsure]}
    else:
        result = {'status': 'not_found_in_html', 'ids': [],
                  'reason': 'В коде главной не найден; загрузка из внешних скриптов не проверялась'}
    if unsure:
        result['unsure'] = unsure
    inactive = [i for i in ids if i not in running]
    if inactive:
        result['inactive'] = inactive
    if managers:
        result['tag_managers'] = managers
    if notes:
        result['notes'] = notes
    return result


# GA4 (Issue #338): идентификатор потока G-... в коде gtag. Старые UA- не ищем: Universal Analytics закрыт.
_GA4_PATTERNS = (
    re.compile(r'(?i:googletagmanager\.com/gtag/js\?id=)(G-[A-Z0-9]{4,20})\b'),
    re.compile(r'\bgtag\s*\(\s*' + _Q + 'config' + _Q + r'\s*,\s*' + _Q + '(G-[A-Z0-9]{4,20})' + _Q),
)
# общий тег Google (GT-...), тег Рекламы (AW-...) или любой gtag.js без G-: поток GA4 может быть настроен внутри
_GOOGLE_TAG = re.compile(r'(?i:googletagmanager\.com/gtag/js)|\bgtag\s*\(\s*["\']config["\']\s*,\s*["\'](?:GT|AW|DC)-')
MAX_GA4 = 5


def find_ga4(text, truncated=False):
    """Потоки GA4 в коде главной. status и inactive как у find_counters: found, not_determined (тег-менеджер или страница
    прочитана не полностью), not_found_in_html (в коде главной нет, внешние скрипты не проверялись)."""
    active, latent = read_code(text)
    every = _unquoted(latent + '\n' + active)
    ids, running = [], set()
    for source in (active, every):
        for pattern in _GA4_PATTERNS:
            for match in pattern.finditer(source):
                if match.group(1) not in ids and len(ids) < MAX_GA4:
                    ids.append(match.group(1))
                if source is active:
                    running.add(match.group(1))
    if ids:
        inactive = [i for i in ids if i not in running]
        return {'status': 'found', 'ids': ids, **({'inactive': inactive} if inactive else {})}
    low = every.lower()
    if any(needle in low for needle, label in _TAG_MANAGERS if label == 'Google Tag Manager'):
        return {'status': 'not_determined', 'ids': [], 'reason': 'Поток может быть внутри Google Tag Manager'}
    if _GOOGLE_TAG.search(every):
        return {'status': 'not_determined', 'ids': [], 'reason': 'Поток может быть настроен внутри тега Google'}
    if truncated:
        return {'status': 'not_determined', 'ids': [], 'reason': 'Страница прочитана не полностью'}
    return {'status': 'not_found_in_html', 'ids': [],
            'reason': 'В коде главной не найден; загрузка из внешних скриптов не проверялась'}


def find_verification(meta, truncated=False):
    """Есть ли на главной метатеги подтверждения прав Google и Яндекса. Только факт наличия: код подтверждения
    не сохраняем (он публичный, но нам не нужен). Метатег не доказывает, что права подтверждены у этого аккаунта.
    Страница прочитана не полностью: None (нет данных), отсутствие тега не утверждаем."""
    names = {name for name, content in meta.metas if content.strip()}  # пустой тег ничего не подтверждает
    found = {'google': 'google-site-verification' in names, 'yandex': 'yandex-verification' in names}
    if truncated:
        # ненайденный тег на обрезанной странице: нет данных (None), а не «нет»
        found = {key: (True if value else None) for key, value in found.items()}
        if not any(found.values()):
            return None
    return found


_ROBOTS_VALUES = re.compile(r'(?:max-snippet|max-image-preview|max-video-preview|unavailable_after)\s*:\s*[^\s,]+')
_ROBOT_NAME = re.compile(r'\s*(\*|[a-z][\w-]*)\s*:(.*)', re.S)
_INDEX_BOTS = ('*', 'robots', 'googlebot', 'yandex', 'yandexbot', 'bingbot')


def _is_noindex(value):
    """Запрет индексации для поисковиков: «GPTBot: noindex» и «max-image-preview: none» к ним не относятся."""
    ours = True
    for part in _ROBOTS_VALUES.sub(' ', value.lower()).split(','):
        named = _ROBOT_NAME.fullmatch(part)
        if named and named[1] not in ('noindex', 'none'):  # запись «робот: правила» действует до следующего имени
            ours, part = named[1] in _INDEX_BOTS, named[2]
        if ours and re.search(r'(?<![\w-])(?:noindex|none)(?![\w-])', part):
            return True
    return False


_BOT_WALL = re.compile(
    r'<title>\s*(?:just a moment|attention required|ddos-guard|проверка браузера|вы не робот|are you a robot)', re.I)
_BOT_WALL_WORDS = ('ddos-guard', 'qrator', 'smartcaptcha', 'cf-browser-verification')


def is_bot_wall(text):
    """Страница защиты от ботов с кодом 200: настоящего сайта мы не видели."""
    return bool(_BOT_WALL.search(text[:4000])) or (
        len(text) < 5000 and any(word in text.lower() for word in _BOT_WALL_WORDS))


def find_noindex(headers, meta):
    reasons = []
    for key, value in headers:
        if key == 'x-robots-tag' and _is_noindex(value):
            reasons.append('заголовок X-Robots-Tag: ' + _short(value))
    for name, content in meta.metas:
        if name in ('robots', 'yandex', 'googlebot') and _is_noindex(content):
            reasons.append('meta %s: %s' % (name, _short(content)))
    return reasons


def parse_robots(text):
    """Закрыт ли сайт целиком роботу Яндекса и роботу Google и строки Sitemap. blocks_all: закрыт обоим. Запрет только
    для остальных роботов (`*`) поиску не мешает."""
    rules = robots_txt.Rules(text, robots_txt.WHOLE_FILE, robots_txt.WHOLE_FILE)
    yandex, google = rules.closed('yandexbot'), rules.closed('googlebot')
    return {'blocks_all': yandex and google, 'blocks_yandex': yandex, 'blocks_google': google,
            'sitemaps': rules.sitemaps[:10]}


# ---------------------------------------------------------------- сборка результата

def _no_data(reason):
    return {'status': 'no_data', 'reason': reason}


def _origin(url):
    scheme, host, _port, _path = parse_url(url)
    return '%s://%s' % (scheme, host)


def probe(url, resolver=resolve, connector=connect, context=None, clock=time.monotonic, now=None,
          same_site_only=False, discover=False, dns_resolver=None):
    """Проба сайта. Не бросает исключений на недоступный сайт: возвращает «нет данных» с причиной.
    Неверный адрес (ProbeError до сети) тоже возвращается как status 'rejected'.
    same_site_only: открытая проба без входа (аудит с лендинга): запросы и редиректы только на введенный сайт
    (с www и без), до PUBLIC_MAX_REDIRECTS переходов, sitemap только с этого же сайта. Иначе проба стала бы
    усилителем запросов на чужие сайты.
    discover: проба кабинета (Issue #496) добавляет поля domain и blog; dns_resolver: клиент DNS (echo_api.blog_dns.Resolver,
    в тестах подмена), по умолчанию открытые резолверы. В открытой пробе (same_site_only) обнаружение выключено."""
    checked_at = (now or dt.datetime.now(dt.timezone.utc)).strftime('%Y-%m-%dT%H:%M:%SZ')
    result = {'checked_at': checked_at, 'url': url[:MAX_URL] if isinstance(url, str) else None}
    try:
        _scheme, first_host, _port, _path = parse_url(url)
    except ProbeError as error:
        return dict(result, status='rejected', reason_code=error.code, reason=error.message)
    discovery = None
    if discover and not same_site_only:
        # домен не зависит от сайта: держатель NS виден и тогда, когда сайт недоступен
        discovery = _discovery(first_host, dns_resolver, clock)
        result['domain'] = discovery.domain if discovery else None
    tls = None
    try:
        if same_site_only:
            fetcher = Fetcher(resolver, connector, context, clock,
                              allowed_hosts=site_hosts(first_host), max_redirects=PUBLIC_MAX_REDIRECTS)
        else:
            fetcher = Fetcher(resolver, connector, context, clock)
        return _probe(url, result, fetcher, discovery)
    except ProbeError as error:
        code, message, tls = error.code, error.message, error.tls
        if discover and error.tls_failed and _http_only(first_host, fetcher):
            code, message = 'no_https', NO_HTTPS
    except Exception:  # noqa: BLE001 - последняя страховка: проба не бросает исключений
        code, message = 'internal', 'Внутренняя ошибка пробы'
    reason = _no_data(message)
    if tls:
        result['tls'] = tls
    return dict(result, status='unavailable', reason_code=code, reason=message,
                engine=dict(reason, value=None), metrika=reason, https=reason,
                robots=reason, sitemap=reason, noindex=reason)


def _http_only(host, broken):
    """https не заработал: открывается ли сайт по http. Защиты и общий срок те же, что у пробы, переходы только внутри
    этого сайта. Ответ с ошибкой или переход на https (он не работает) это не «сайт открывается»."""
    plain = Fetcher(broken.resolver, broken.connector, broken.context, broken.clock, allowed_hosts=site_hosts(host))
    plain.deadline = broken.deadline
    try:
        page = plain.get('http://%s/' % host, LIMIT_PAGE)
    except Exception:  # noqa: BLE001 - кривой адрес перехода; проба не бросает исключений
        return False
    return page.url.startswith('http://') and page.status < 400


def _discovery(host, dns_resolver, clock=time.monotonic):
    try:
        return domain_info.Discovery(host, dns_resolver or domain_info.default_resolver(), clock)
    except Exception:  # noqa: BLE001 - обнаружение не должно ронять пробу: поле domain останется «нет данных»
        return None


def _probe(url, result, fetcher, discovery=None):
    page = fetcher.get(url, LIMIT_PAGE)

    result['status'] = 'ok'
    result['final_url'] = page.url
    result['response'] = {
        'status': page.status, 'redirects': [{'status': s, 'url': u} for s, u in page.chain],
        'elapsed_ms': page.elapsed_ms, 'truncated': page.truncated,
        'content_type': _short((page.header('content-type') or [''])[0], 100)}
    origin = _origin(page.url)
    text = page.text
    meta = parse_meta(text)

    if page.status >= 400:
        # страница ошибки не показывает ни движок, ни счетчик: «нет данных», а не «нет»
        reason = _no_data('Главная ответила кодом %d' % page.status)
        result['status'] = 'bad_response'
        result['engine'] = dict(reason, value=None)
        result['metrika'] = reason
        result['noindex'] = reason
        blog_reason = reason['reason']
    elif is_bot_wall(text) and not find_counters(text)['ids']:
        reason = _no_data('Сайт закрыт проверкой от ботов: страницу сайта проба не увидела')
        result['status'] = 'bot_check'
        result['engine'] = dict(reason, value=None)
        result['metrika'] = reason
        result['noindex'] = reason
        blog_reason = reason['reason']
    else:
        blog_reason = None
        wp_json = None
        # /wp-json/ спрашиваем и у «сайта из файлов»: WordPress без ссылки на REST API не должен уйти в GitHub
        if detect_engine(text, page.headers, meta, origin=origin)['value'] in ('unknown', 'wordpress', 'static'):
            wp_json = _wp_json(fetcher, origin)
        result['engine'] = detect_engine(text, page.headers, meta, wp_json, origin=origin)
        result['metrika'] = find_counters(text, page.truncated)
        result['ga4'] = find_ga4(text, page.truncated)
        result['verification'] = find_verification(meta, page.truncated)
        if any(name == 'yandex-verification' and not content.strip() for name, content in meta.metas):
            result['yandex_tag_empty'] = True  # рядом с нашим кодом останется конкурирующий пустой тег: просим убрать
        reasons = find_noindex(page.headers, meta)
        result['noindex'] = {'status': 'ok', 'noindex': bool(reasons), 'reasons': reasons}
    result['https'] = _https(fetcher, page)
    robots = _robots(fetcher, origin)
    result['robots'] = robots
    hints = {}
    result['sitemap'] = _sitemap(fetcher, origin, robots, hints)
    if discovery is not None:
        if blog_reason:
            result['blog'] = {'status': 'no_data', 'url': None, 'reason': blog_reason}
        else:
            try:
                hosts = {domain_info.strip_www(parse_url(u)[1]) for u in (url, page.url)}
                result['blog'] = _blog(fetcher, page, text, result['engine']['value'], result['sitemap'], hints,
                                       discovery, hosts)
            except Exception:  # noqa: BLE001 - поиск блога не должен ронять пробу: остальные поля целы, блог «нет данных»
                result['blog'] = {'status': 'no_data', 'url': None, 'via': None, 'reason': 'блог не удалось проверить'}
            engine = result.get('engine') or {}
            blog = result.get('blog') or {}
            if engine.get('value') == 'unknown' and not engine.get('evidence') and blog.get('status') == 'found':
                try:
                    result['engine'] = _blog_engine(fetcher, blog.get('url'), page.url) or engine
                except Exception:  # noqa: BLE001 - сбой проверки раздела не роняет пробу: остается прежний unknown (#870)
                    result['engine'] = engine
    _own_static_engine(result, url, page.url)
    return result


def _own_static_engine(result, asked_url, final_url):
    """Сайт, который наш сервер сам отдает статикой (echo-ai.tech, www): страницы собирает свой сборщик без признаков
    генератора, и проба писала «движок не определен» (Issue #898). Имя сайта это факт хостинга (OWN_STATIC_SITES, сверка
    с ops/Caddyfile держит test_own_sites), поэтому движок `static`, генератор не назван. Только вместо `unknown` без
    признаков и только если НЕ ТОЛЬКО итоговое, но и введенное клиентом имя наше: чужой сайт, который переадресует на
    echo-ai.tech, остается `unknown` (иначе переадресация подставляла бы нашу пометку чужому сайту). Спор признаков и
    найденный движок не перекрываются."""
    engine = result.get('engine') or {}
    if result.get('status') != 'ok' or engine.get('value') != 'unknown' or engine.get('evidence'):
        return
    try:
        host = parse_url(final_url)[1]
        asked = parse_url(asked_url)[1]
    except ProbeError:
        return
    if host in OWN_STATIC_SITES and asked in OWN_STATIC_SITES:
        result['engine'] = {'value': 'static', 'evidence': ['сайт отдается нашим сервером как набор файлов'], 'generator': None}


def _blog_engine(fetcher, blog_url, home_url):
    """Главная без признаков движка, а раздел блога на этом же сайте найден (лендинг вручную, блог из генератора, как
    у Лиды): движок по странице раздела. Берем только «сайт из файлов» (static): у него статьи кладутся в тот же
    репозиторий; другие движки по разделу не выводим. Один запрос; сбой = прежний ответ (unknown)."""
    if not blog_url:
        return None
    home_host = domain_info.strip_www(parse_url(home_url)[1])
    if domain_info.strip_www(parse_url(blog_url)[1]) != home_host:
        return None
    try:
        page = fetcher.get(blog_url, LIMIT_PAGE)
    except ProbeError:
        return None
    if page.status >= 400 or domain_info.strip_www(parse_url(page.url)[1]) != home_host:
        return None
    found = detect_engine(page.text, page.headers, parse_meta(page.text), origin=_origin(page.url))
    if found.get('value') != 'static':
        return None
    found['evidence'] = ['раздел блога: ' + e for e in found['evidence']]
    return found


def _wp_json(fetcher, origin):
    try:
        response = fetcher.get(origin + '/wp-json/', LIMIT_JSON)
        data = json.loads(response.text)
    except (ProbeError, ValueError, RecursionError):
        return None
    namespaces = data.get('namespaces') if isinstance(data, dict) else None
    return bool(isinstance(namespaces, list) and 'wp/v2' in namespaces)


def _https(fetcher, page):
    final_https = page.url.startswith('https://')
    result = {'status': 'ok', 'final_https': final_https}
    if final_https:
        host = urllib.parse.urlsplit(page.url).hostname
        try:
            plain = fetcher.get('http://%s/' % host, 4096)
            result['http_redirects_to_https'] = plain.url.startswith('https://')
        except ProbeError as error:
            result['http_redirects_to_https'] = None
            result['http_note'] = 'нет данных: ' + error.message
    else:
        result['http_redirects_to_https'] = False
    return result


def _robots(fetcher, origin):
    try:
        response = fetcher.get(origin + '/robots.txt', LIMIT_ROBOTS)
    except ProbeError as error:
        return _no_data(error.message)
    if response.status == 404 or response.status == 410:
        return {'status': 'ok', 'exists': False, 'http_status': response.status, 'sitemaps': []}
    if response.status != 200:
        return _no_data('robots.txt ответил кодом %d' % response.status)
    kind = (response.header('content-type') or [''])[0].lower()
    if 'html' in kind:
        # отдельная страница-заглушка вместо файла: считаем, что файла нет
        return {'status': 'ok', 'exists': False, 'http_status': 200, 'sitemaps': [],
                'note': 'вместо robots.txt отдается HTML'}
    return dict(parse_robots(response.text), status='ok', exists=True, http_status=200,
                truncated=response.truncated)


def _sitemap(fetcher, origin, robots, hints=None):
    candidates = []
    for value in (robots.get('sitemaps') or [])[:MAX_SITEMAPS]:
        address = urllib.parse.urljoin(origin + '/', value)
        if address.lower().startswith(('http://', 'https://')):
            if getattr(fetcher, "allowed_hosts", None) is not None:
                try:
                    if parse_url(address)[1] not in fetcher.allowed_hosts:
                        continue  # sitemap на чужом хосте не запрашиваем (открытая проба)
                except ProbeError:
                    continue
            candidates.append(address)
    from_robots = bool(candidates)
    fallback = origin + '/sitemap.xml'
    if fallback not in candidates:
        candidates.append(fallback)
    last = None
    for address in candidates:
        try:
            response = fetcher.get(address, LIMIT_SITEMAP)
        except ProbeError as error:
            last = {'status': 'no_data', 'url': address, 'reason': error.message}
            continue
        if response.status in (404, 410):
            if last is None or last['status'] == 'ok':
                last = {'status': 'ok', 'exists': False, 'url': address, 'http_status': response.status}
            continue
        if response.status != 200:
            last = {'status': 'no_data', 'url': address, 'reason': 'ответ %d' % response.status}
            continue
        if response.body[:2] == b'\x1f\x8b':
            return {'status': 'no_data', 'url': address, 'exists': True,
                    'reason': 'sitemap сжат gzip: содержимое не проверялось', 'from_robots': from_robots}
        text = response.text
        # XML-парсер не используем: защита от «миллиарда смехов»; считаем теги регулярным выражением
        count = len(re.findall(r'<(?:\w+:)?loc[ >]', text, re.IGNORECASE))
        kind = 'index' if re.search(r'<(?:\w+:)?sitemapindex', text, re.IGNORECASE) else (
            'urlset' if re.search(r'<(?:\w+:)?urlset', text, re.IGNORECASE) else None)
        if kind is None:
            last = {'status': 'no_data', 'url': address, 'reason': 'ответ 200, но не похож на sitemap'}
            continue
        if hints is not None:
            hints['kind'] = kind
            hints['truncated'] = response.truncated
            hints['text'] = text if kind == 'urlset' else ''  # адреса страниц, из которых ищем раздел блога
        return {'status': 'ok', 'exists': True, 'url': address, 'kind': kind, 'entries': count,
                'truncated': response.truncated, 'from_robots': from_robots}
    return last or _no_data('sitemap не проверялся')


# ---------------------------------------------------------------- блог (Issue #496)

class _Anchors(html.parser.HTMLParser):
    """Ссылки главной: (адрес, текст). Только разбор строки, в сеть не ходит."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.overflow = False  # ссылок больше MAX_LINKS: часть страницы не просмотрена
        self._href = None
        self._text = []

    def handle_starttag(self, tag, attrs):
        if tag == 'a' and len(self.links) >= MAX_LINKS:
            self.overflow = True
        elif tag == 'a':
            self._href = dict((k.lower(), v or '') for k, v in attrs).get('href')
            self._text = []

    def handle_data(self, data):
        if self._href is not None and sum(map(len, self._text)) < 100:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == 'a' and self._href is not None:
            self.links.append((self._href, _short(''.join(self._text), 60)))
            self._href = None


def _blog_url(address, base, hosts, by_text=False):
    """Адрес раздела блога из адреса со страницы сайта. Только запись строки: по нему мы НЕ ходим. Условия: адрес
    разбирается parse_url (http или https, обычные порты, доменное имя, не IP), имя входит в домен сайта (сам домен или
    его поддомен по границе точки), первая часть пути из BLOG_SEGMENTS. Чужой домен, внутренний адрес и IP отбрасываются.
    by_text: ссылка с текстом «Блог» принимается, если первая часть пути из BLOG_TEXT_SEGMENTS или это поддомен blog.;
    иначе слабый признак, и адрес не берется (текст «Блог» на ссылке /careers блогом не делает)."""
    try:  # адрес из чужой страницы: любой сбой разбора (скобки IPv6, мусор) значит «пропустить ссылку», а не сбой пробы
        scheme, host, _port, path = parse_url(urllib.parse.urljoin(base, address.strip()))
    except (ProbeError, ValueError):
        return None
    if not any(host == h or host.endswith('.' + h) for h in hosts):
        return None
    segments = [part for part in path.split('?', 1)[0].split('/') if part]
    if segments and segments[0].lower() in BLOG_SEGMENTS:
        return '%s://%s/%s/' % (scheme, host, segments[0].lower())
    if by_text and segments and segments[0].lower() in BLOG_TEXT_SEGMENTS:
        return '%s://%s/%s/' % (scheme, host, segments[0].lower())
    if by_text and host.startswith('blog.') and domain_info.strip_www(host) not in hosts:
        return ('%s://%s%s' % (scheme, host, path.split('?', 1)[0]))[:300]
    return None


def find_blog_link(text, base, hosts):
    """Ссылка на блог на главной: сначала по пути (/blog/, /news/, /stati/, /articles/), потом по тексту «Блог».
    -> (адрес или None, просмотрено ли все): ссылок больше MAX_LINKS, непросмотренная часть не позволяет сказать «нет»."""
    parser = _Anchors()
    try:
        parser.feed(text)
        parser.close()
    except (ValueError, AssertionError):
        pass
    by_text = []
    for href, label in parser.links:
        found = _blog_url(href, base, hosts)
        if found:
            return found, True
        if label.lower() in BLOG_LINK_TEXTS:
            by_text.append(href)
    for href in by_text:
        found = _blog_url(href, base, hosts, by_text=True)
        if found:
            return found, True
    return None, not parser.overflow


MAX_LOC = 4096  # символов от конца открывающего тега <loc> до конца значения: длиннее адреса и пробелы вокруг не разбираем
MAX_LOC_TAG = 256  # символов от «loc» до «>» открывающего тега (пробелы и атрибуты: <loc >, <loc xml:lang="ru">)
MAX_LOC_PREFIX = 64  # символов префикса в <префикс:loc>


def _loc_values(low):
    """Значения <loc> (и <префикс:loc>) из карты сайта в нижнем регистре. Линейный разбор через str.find без регулярных
    выражений: на враждебной карте (мегабайты пробелов, `<loc` без `>`) регулярка с вложенными квантификаторами держала бы
    поток и GIL часами. Тег читается не дальше MAX_LOC_TAG, значение не дальше MAX_LOC символов; закрывающие теги и мусор
    стоят O(1). None: открывающий тег найден, а значение прочитать не удалось (тег или значение длиннее предела, тег или
    значение не закрыты): это не «пустой адрес», про такую запись ничего не известно."""
    pos = 0
    while True:
        hit = low.find('loc', pos)
        if hit < 0:
            return
        pos = hit + 3
        after = low[pos:pos + 1]
        if after != '>' and not after.isspace():
            continue  # «location», «loc» в тексте и подобное
        before = low[hit - 1] if hit else ''
        if before == ':':  # <префикс:loc>: префикс из букв, цифр, «_», «-» и точки не длиннее MAX_LOC_PREFIX знаков
            j = hit - 2
            while j >= 0 and hit - j <= MAX_LOC_PREFIX + 1 and (low[j].isalnum() or low[j] in '_-.'):
                j -= 1
            if j < 0 or low[j] != '<' or hit - j < 3:
                continue
        elif before != '<':
            continue  # закрывающий тег </loc> или текст
        if after == '>':
            start = pos + 1
        else:
            gt = low.find('>', pos, pos + MAX_LOC_TAG)
            if gt < 0 or low.find('<', pos, gt) >= 0:  # тег не закрыт или внутри него открылся другой: следующий разбираем сам
                yield None
                continue
            start = gt + 1
        chunk = low[start:start + MAX_LOC].lstrip()
        if chunk.startswith('<![cdata['):
            chunk = chunk[9:]
            end = chunk.find(']]>')
        else:
            end = chunk.find('<')
        if end < 0:
            yield None  # длиннее предела или значение не закрыто
            continue
        value = chunk[:end].split(None, 1)
        yield value[0] if value else ''  # каждый открывающий тег считается вызывающим: предел MAX_LINKS ограничивает и работу


def find_blog_in_sitemap(text, base, hosts):
    """Раздел блога среди адресов страниц карты сайта (urlset): первый адрес с путем /blog/, /news/ и так далее.
    -> (адрес или None, просмотрено ли все): адресов больше MAX_LINKS или запись, которую не удалось прочитать,
    не позволяют сказать «нет»."""
    complete = True
    for count, value in enumerate(_loc_values(text.lower())):
        if count >= MAX_LINKS:
            return None, False
        if value is None:
            complete = False
            continue
        found = _blog_url(value, base, hosts)
        if found:
            return found, True
    return None, complete


def _wp_posts(fetcher, origin):
    """Единственный новый запрос к сайту при поиске блога: /wp-json/wp/v2/posts?per_page=1 (через ту же защиту).
    True: ответ JSON-список с записями (пустой список не доказательство: интерфейс есть у любого WordPress); False: ответ
    получен, записей нет (404, 410, пустой список); None: не удалось проверить (сбой запроса, 401 и 403: интерфейс закрыт
    плагином, ответ 5xx, 200 не JSON или JSON не список: про блог это ничего не говорит)."""
    try:
        # без переходов по редиректам: новый запрос к сайту ровно один (редирект на главную это не ответ интерфейса)
        response = fetcher.get(origin + '/wp-json/wp/v2/posts?per_page=1', LIMIT_JSON, follow=False)
    except ProbeError:
        return None
    if response.status in (404, 410):
        return False
    if response.status != 200:
        return None
    body = response.text.lstrip()
    try:
        data = json.loads(body)
        if not isinstance(data, list):
            return None  # 200 и JSON не список ({"code": ...}, null): плагин закрыл интерфейс, про записи ничего не известно
        return len(data) > 0
    except (ValueError, RecursionError):
        # ответ обрезан по лимиту, но начинается как непустой список (одна запись может быть большой)
        if response.truncated and body.startswith('[') and body[1:].lstrip()[:1] not in ('', ']'):
            return True
        return None  # 200 не JSON (страница сайта, редирект на главную, закрытый интерфейс): про блог ничего не известно


def _blog(fetcher, page, text, engine, sitemap, hints, discovery, hosts):
    """Есть ли у сайта блог. status: found (via: link, sitemap, wp_json), subdomain_found (поддомен blog.<домен>
    разрешается в адрес; сайт по нему не открывался), none (проверено и признаков нет), no_data (часть проверок не
    удалась и ничего не найдено: нет данных, а не «нет»). url: адрес раздела блога или None (у WordPress без ссылки)."""
    complete = not page.truncated
    reason = 'главная прочитана не полностью' if page.truncated else None
    url, seen_all = find_blog_link(text, page.url, hosts)
    if url:
        return {'status': 'found', 'url': url, 'via': 'link'}
    if not seen_all:
        complete, reason = False, reason or 'на главной слишком много ссылок: часть не просмотрена'
    sitemap_text = hints.get('text')
    if sitemap_text:
        url, seen_all = find_blog_in_sitemap(sitemap_text, page.url, hosts)
        if url:
            return {'status': 'found', 'url': url, 'via': 'sitemap'}
        if not seen_all:
            complete, reason = False, reason or 'в карте сайта слишком много адресов: часть не просмотрена'
    if sitemap.get('status') != 'ok' or hints.get('truncated') or hints.get('kind') == 'index':
        complete, reason = False, reason or 'карта сайта прочитана не полностью'
    if engine == 'wordpress':
        posts = _wp_posts(fetcher, _origin(page.url))
        if posts:
            return {'status': 'found', 'url': None, 'via': 'wp_json'}
        if posts is None:
            complete, reason = False, reason or 'список записей WordPress не удалось проверить'
    state, url = discovery.blog_subdomain()
    if state == 'found':
        return {'status': 'subdomain_found', 'url': url, 'via': 'subdomain'}
    if state == 'no_data':
        complete, reason = False, reason or 'поддомен blog не удалось проверить'
    if complete:
        return {'status': 'none', 'url': None, 'via': None}
    return {'status': 'no_data', 'url': None, 'via': None, 'reason': reason}
