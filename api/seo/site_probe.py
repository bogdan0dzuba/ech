"""Проба сайта клиента без его участия (Refs #104). Только стандартная библиотека.

Вызов: probe(url) -> словарь с датой проверки (checked_at). Что определяет: движок (wordpress, tilda, bitrix,
unknown), номера счетчиков Метрики в коде главной, ответ главной, HTTPS и редиректы, robots.txt, sitemap, noindex.

Правила честности: нет данных = «нет данных», не ноль и не «нет счетчика». Сайт недоступен: у каждого раздела
status «no_data» и причина. Счетчик через тег-менеджер или внешний скрипт: «не определено», не «нет».

Защита от SSRF: только http и https, порты 80 и 443, адреса только публичные (проверка после разрешения имени и на
каждом редиректе; соединение идет на проверенный адрес, а не на имя, поэтому подмена DNS между проверкой и
соединением не работает), лимит редиректов, таймауты, лимит размера ответа, сжатие отключено, свой User-Agent.
Тела ответов и заголовки в журнал не пишутся. Секретов модуль не читает и не хранит.
"""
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
import urllib.parse

USER_AGENT = 'EchoAI-SiteProbe/1.0 (+https://echo-ai.tech/)'
ALLOWED_PORTS = {'http': 80, 'https': 443}
MAX_URL = 2048
MAX_REDIRECTS = 5
CONNECT_TIMEOUT = 5.0
TOTAL_TIMEOUT = 25.0  # весь запуск probe
DNS_TIMEOUT = 5.0
LIMIT_PAGE = 1024 * 1024
LIMIT_ROBOTS = 256 * 1024
LIMIT_SITEMAP = 2 * 1024 * 1024
LIMIT_JSON = 256 * 1024
MAX_SITEMAPS = 3
REDIRECT_CODES = {301, 302, 303, 307, 308}


class ProbeError(Exception):
    """Запрос не выполнен. code: короткий код причины, message: текст для человека."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------- проверка адреса

_EMBEDDED_V4 = (ipaddress.ip_network('64:ff9b::/96'), ipaddress.ip_network('2002::/16'))
_TEREDO = ipaddress.ip_network('2001::/32')


def is_public_ip(value):
    """True только для адреса, до которого можно ходить из интернета (не внутренний, не служебный)."""
    ip = ipaddress.ip_address(value)
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            return is_public_ip(ip.ipv4_mapped)
        if ip in _TEREDO:
            return False
        if ip in _EMBEDDED_V4[0]:
            return is_public_ip(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        if ip in _EMBEDDED_V4[1]:
            return is_public_ip(ipaddress.IPv4Address((int(ip) >> 80) & 0xFFFFFFFF))
    return ip.is_global and not ip.is_multicast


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
    path = parts.path or '/'
    if parts.query:
        path += '?' + parts.query
    return scheme, host, ALLOWED_PORTS[scheme], path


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
        raise ProbeError('dns', 'Имя сайта не разрешается')
    return box['ips']


def connect(ip, port, timeout):
    return socket.create_connection((ip, port), timeout=timeout)


# ---------------------------------------------------------------- HTTP

class _Pinned(http.client.HTTPConnection):
    """Соединение на заранее проверенный адрес; имя нужно только для Host и TLS."""

    def __init__(self, host, port, scheme, ips, connector, context, timeout):
        super().__init__(host, port, timeout=timeout)
        self._scheme = scheme
        self._ips = ips
        self._connector = connector
        self._context = context
        self._timeout = timeout

    def connect(self):
        last = None
        for ip in self._ips:
            try:
                sock = self._connector(ip, self.port, self._timeout)
                break
            except OSError as error:
                last = error
        else:
            raise last or OSError('нет адресов')
        if self._scheme == 'https':
            try:
                sock = self._context.wrap_socket(sock, server_hostname=self.host)
            except Exception:
                sock.close()
                raise
        self.sock = sock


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
        return self.body.decode('utf-8', 'replace')


class Fetcher:
    """Один запуск пробы: общий срок и проверка адресов на каждом переходе."""

    def __init__(self, resolver=resolve, connector=connect, context=None, clock=time.monotonic):
        self.resolver = resolver
        self.connector = connector
        self.context = context or ssl.create_default_context()
        self.clock = clock
        self.deadline = clock() + TOTAL_TIMEOUT

    def left(self):
        remaining = self.deadline - self.clock()
        if remaining <= 0:
            raise ProbeError('timeout', 'Время проверки вышло')
        return remaining

    def checked_ips(self, host, port):
        self.left()
        try:
            ips = self.resolver(host, port)
            self.left()
        except ProbeError:
            raise
        except OSError:
            raise ProbeError('dns', 'Имя сайта не разрешается') from None
        if not ips:
            raise ProbeError('dns', 'Имя сайта не разрешается')
        for ip in ips:
            try:
                public = is_public_ip(ip)
            except ValueError:
                public = False
            if not public:
                # хотя бы один внутренний адрес в ответе DNS: отказ целиком, без выбора «хорошего»
                raise ProbeError('blocked_address', 'Адрес сайта внутренний или служебный: проверка запрещена')
        return ips

    def get(self, url, limit, follow=True):
        started = self.clock()
        chain = []
        for hop in range(MAX_REDIRECTS + 1):
            try:
                scheme, host, port, path = parse_url(url)
            except ProbeError as error:
                if hop == 0:
                    raise
                raise ProbeError('blocked_redirect', 'Редирект на запрещенный адрес: ' + error.message) from None
            try:
                ips = self.checked_ips(host, port)
            except ProbeError as error:
                if hop and error.code == 'blocked_address':
                    raise ProbeError('blocked_address', 'Редирект на внутренний или служебный адрес') from None
                raise
            response = self._once(scheme, host, port, path, ips, limit)
            status, headers, body, truncated = response
            current = '%s://%s%s' % (scheme, host, path)
            if follow and status in REDIRECT_CODES:
                location = next((v for k, v in headers if k == 'location'), None)
                chain.append((status, current))
                if not location:
                    raise ProbeError('bad_redirect', 'Редирект без адреса')
                url = urllib.parse.urljoin(current, location.strip())
                continue
            return Response(current, status, headers, body, truncated, chain,
                            int((self.clock() - started) * 1000))
        raise ProbeError('too_many_redirects', 'Слишком много редиректов')

    def _once(self, scheme, host, port, path, ips, limit):
        timeout = min(CONNECT_TIMEOUT, self.left())
        connection = _Pinned(host, port, scheme, ips, self.connector, self.context, timeout)
        try:
            connection.request('GET', path, headers={
                'Host': host, 'User-Agent': USER_AGENT, 'Accept': 'text/html,application/xml,*/*;q=0.5',
                'Accept-Encoding': 'identity', 'Connection': 'close'})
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
            headers = [(k.lower(), v) for k, v in response.getheaders()]
            return response.status, headers, bytes(body), truncated
        except ssl.SSLError as error:
            raise ProbeError('tls', 'Ошибка сертификата или TLS: ' + type(error).__name__) from None
        except TimeoutError:
            raise ProbeError('timeout', 'Сайт не ответил вовремя') from None
        except (OSError, http.client.HTTPException):
            raise ProbeError('connection', 'Сайт недоступен') from None
        finally:
            connection.close()


# ---------------------------------------------------------------- разбор страницы

class _Meta(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.metas = []  # (name, content)
        self.links = []  # (rel, href)

    def handle_starttag(self, tag, attrs):
        data = {k.lower(): (v or '') for k, v in attrs}
        if tag == 'meta' and 'name' in data:
            self.metas.append((data['name'].lower(), data.get('content', '')))
        elif tag == 'link' and 'rel' in data:
            self.links.append((data['rel'].lower(), data.get('href', '')))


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


def detect_engine(text, headers, meta, wp_json=None):
    """Движок по признакам. Возвращает {'value', 'evidence'}. Неясно или конфликт признаков = unknown."""
    low = text.lower()
    header_map = {}
    for key, value in headers:
        header_map.setdefault(key, []).append(value)
    generator = ' '.join(c for n, c in meta.metas if n == 'generator')
    strong = {'wordpress': [], 'tilda': [], 'bitrix': []}
    weak = {'wordpress': [], 'tilda': [], 'bitrix': []}

    if generator.lower().startswith('wordpress'):
        strong['wordpress'].append('generator: ' + _short(generator))
    if any('api.w.org' in v for v in header_map.get('link', [])) or \
            any('api.w.org' in rel + href for rel, href in meta.links):
        strong['wordpress'].append('ссылка на REST API WordPress (api.w.org)')
    if wp_json:
        strong['wordpress'].append('/wp-json/ отвечает как WordPress REST API')
    if '/wp-content/' in low:
        weak['wordpress'].append('/wp-content/ в коде')
    if '/wp-includes/' in low:
        weak['wordpress'].append('/wp-includes/ в коде')

    if 'data-tilda-project-id' in low or 'data-tilda-page-id' in low:
        strong['tilda'].append('атрибуты data-tilda-* в коде')
    if 'tildamode' in low:
        strong['tilda'].append('переменная tildamode в коде')
    if re.search(r'id\s*=\s*["\']allrecords["\']', low):
        strong['tilda'].append('блок id="allrecords"')
    if 'tildacdn.' in low:
        weak['tilda'].append('ресурсы tildacdn')
    if 't-records' in low:
        weak['tilda'].append('класс t-records')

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

    found = {name: strong[name] + weak[name] for name in strong
             if strong[name] or len(weak[name]) >= 2}
    if len(found) == 1:
        name = next(iter(found))
        return {'value': name, 'evidence': found[name]}
    if len(found) > 1:
        solid = [name for name in found if strong[name]]
        if len(solid) == 1:
            return {'value': solid[0], 'evidence': found[solid[0]]}
        evidence = ['признаки нескольких движков: ' + ', '.join(sorted(found))]
        return {'value': 'unknown', 'evidence': evidence}
    return {'value': 'unknown', 'evidence': []}


_COUNTER_PATTERNS = (
    re.compile(r'\bym\s*\(\s*["\']?(\d{5,10})["\']?\s*,\s*["\']init["\']'),
    re.compile(r'Ya\.Metrika2?\s*\(\s*\{[^}]{0,200}?\bid\s*:\s*["\']?(\d{5,10})'),
    re.compile(r'mc\.yandex\.(?:ru|com)/watch/(\d{5,10})'),
    re.compile(r'mc\.yandex\.(?:ru|com)/metrika/tag\.js\?id=(\d{5,10})'),
    re.compile(r'\byaCounter(\d{5,10})\b'),
)
_TAG_MANAGERS = (
    ('googletagmanager.com/gtm.js', 'Google Tag Manager'),
    ('googletagmanager.com/ns.html', 'Google Tag Manager'),
    ('tagmanager.yandex', 'Яндекс Тег-менеджер'),
)


def find_counters(text, truncated=False):
    """Счетчики Метрики в коде. status: found, not_determined (тег-менеджер или страница прочитана не полностью),
    not_found_in_html (в коде главной нет, внешние скрипты не проверялись)."""
    ids = []
    for pattern in _COUNTER_PATTERNS:
        for match in pattern.finditer(text):
            if match.group(1) not in ids:
                ids.append(match.group(1))
    low = text.lower()
    managers = sorted({label for needle, label in _TAG_MANAGERS if needle in low})
    if ids:
        result = {'status': 'found', 'ids': ids}
    elif managers:
        result = {'status': 'not_determined', 'ids': [],
                  'reason': 'Счетчик может быть внутри тег-менеджера: ' + ', '.join(managers)}
    elif truncated:
        result = {'status': 'not_determined', 'ids': [], 'reason': 'Страница прочитана не полностью'}
    else:
        result = {'status': 'not_found_in_html', 'ids': [],
                  'reason': 'В коде главной не найден; загрузка из внешних скриптов не проверялась'}
    if managers:
        result['tag_managers'] = managers
    return result


def find_noindex(headers, meta):
    reasons = []
    for key, value in headers:
        if key == 'x-robots-tag' and 'noindex' in value.lower():
            reasons.append('заголовок X-Robots-Tag: ' + _short(value))
    for name, content in meta.metas:
        if name in ('robots', 'yandex', 'googlebot') and 'noindex' in content.lower():
            reasons.append('meta %s: %s' % (name, _short(content)))
    return reasons


def parse_robots(text):
    """Минимальный разбор: запрет всего сайта для всех роботов и для Яндекса, строки Sitemap."""
    text = text.lstrip('\ufeff')
    sitemaps = []
    groups = []  # [агенты, правила Disallow, правила Allow]
    current = None
    previous_agent = False
    for raw in text.splitlines():
        line = raw.split('#', 1)[0].strip()
        if ':' not in line:
            continue
        key, value = (part.strip() for part in line.split(':', 1))
        key = key.lower()
        if key == 'user-agent':
            if not previous_agent:
                current = [[], [], []]
                groups.append(current)
            current[0].append(value.lower())
            previous_agent = True
            continue
        previous_agent = False
        if key == 'sitemap' and value:
            sitemaps.append(value)
        elif key == 'disallow' and current is not None:
            current[1].append(value)
        elif key == 'allow' and current is not None:
            current[2].append(value)

    def blocked(agent):
        specific = [g for g in groups if agent in g[0]]
        chosen = specific or [g for g in groups if '*' in g[0]]
        shut = any(rule in ('/', '/*') for g in chosen for rule in g[1])
        return shut and not any(rule in ('/', '/*') for g in chosen for rule in g[2])

    return {'blocks_all': blocked('*'), 'blocks_yandex': blocked('yandex'), 'sitemaps': sitemaps[:10]}


# ---------------------------------------------------------------- сборка результата

def _no_data(reason):
    return {'status': 'no_data', 'reason': reason}


def _origin(url):
    scheme, host, _port, _path = parse_url(url)
    return '%s://%s' % (scheme, host)


def probe(url, resolver=resolve, connector=connect, context=None, clock=time.monotonic, now=None):
    """Проба сайта. Не бросает исключений на недоступный сайт: возвращает «нет данных» с причиной.
    Неверный адрес (ProbeError до сети) тоже возвращается как status 'rejected'."""
    checked_at = (now or dt.datetime.now(dt.timezone.utc)).strftime('%Y-%m-%dT%H:%M:%SZ')
    result = {'checked_at': checked_at, 'url': url if isinstance(url, str) else None}
    try:
        parse_url(url)
    except ProbeError as error:
        return dict(result, status='rejected', reason_code=error.code, reason=error.message)
    fetcher = Fetcher(resolver, connector, context, clock)
    try:
        page = fetcher.get(url, LIMIT_PAGE)
    except ProbeError as error:
        reason = _no_data(error.message)
        return dict(result, status='unavailable', reason_code=error.code, reason=error.message,
                    engine=dict(reason, value=None), metrika=reason, https=reason,
                    robots=reason, sitemap=reason, noindex=reason)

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
    else:
        wp_json = None
        if detect_engine(text, page.headers, meta)['value'] in ('unknown', 'wordpress'):
            wp_json = _wp_json(fetcher, origin)
        result['engine'] = detect_engine(text, page.headers, meta, wp_json)
        result['metrika'] = find_counters(text, page.truncated)
        reasons = find_noindex(page.headers, meta)
        result['noindex'] = {'status': 'ok', 'noindex': bool(reasons), 'reasons': reasons}
    result['https'] = _https(fetcher, page)
    robots = _robots(fetcher, origin)
    result['robots'] = robots
    result['sitemap'] = _sitemap(fetcher, origin, robots)
    return result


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


def _sitemap(fetcher, origin, robots):
    candidates = []
    for value in (robots.get('sitemaps') or [])[:MAX_SITEMAPS]:
        address = urllib.parse.urljoin(origin + '/', value)
        if address.lower().startswith(('http://', 'https://')):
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
        return {'status': 'ok', 'exists': True, 'url': address, 'kind': kind, 'entries': count,
                'truncated': response.truncated, 'from_robots': from_robots}
    return last or _no_data('sitemap не проверялся')
