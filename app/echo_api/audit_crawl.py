"""Обход страниц сайта для бесплатного аудита (решение 68, Issue 200). Только введенный сайт, мало запросов, честные потолки.

Защита и нагрузка на чужие сайты (AGENTS.md: не усилитель запросов):
- запросы идут через site_probe.Fetcher с allowed_hosts = введенное имя и его вариант с www: чужой хост (ссылка, sitemap,
  редирект) не запрашивается и не разрешается через DNS; каждый адрес проверяется на публичность, как в пробе;
- не больше MAX_PAGES страниц, один запрос за раз, пауза между запросами не меньше PAUSE (и Crawl-delay сайта, до 5 с),
  общий срок BUDGET секунд, страница не больше PAGE_LIMIT байт, ответ не дольше PAGE_TIMEOUT секунд;
- правила robots.txt сайта (Disallow для нашего робота и для всех) соблюдаются: закрытые страницы не запрашиваются;
- ограничение со стороны сайта (403, 429 или пять ошибок подряд) останавливает обход: проверено N страниц, остальное
  «нет данных», а не «в порядке».
Сеть берется через fetch(url, limit): в тестах подставляется поддельная, в бою это site_probe.Fetcher.
"""
import html.parser
import json
import re
import ssl
import time
import urllib.parse

from echo_api import site_probe
from echo_api.site_probe import ProbeError

MAX_PAGES = 100
PAGE_LIMIT = 512 * 1024
PAGE_TIMEOUT = 10.0
PAUSE = 0.4
MAX_DELAY = 5.0
BUDGET = 90.0  # весь обход, секунд; поверх срока пробы главной
MAX_SITEMAP_URLS = 1000
MAX_LINKS_PER_PAGE = 300
MAX_ERRORS_IN_ROW = 5
LIMIT_SITEMAP = 1024 * 1024
ROBOT_NAME = "echoai"  # имя в User-Agent (EchoAI-SiteProbe)
SKIP_EXT = frozenset(
    "jpg jpeg png gif webp svg ico bmp avif pdf zip rar 7z gz tar doc docx xls xlsx ppt pptx csv txt xml json rss atom "
    "mp3 mp4 avi mov webm wav woff woff2 ttf eot css js map exe dmg apk".split())
TRACKING = re.compile(r"^(utm_|yclid$|gclid$|fbclid$|_openstat$|ysclid$|roistat)", re.I)

# ИИ-роботы, которых владельцы сайтов закрывают в robots.txt: только факт закрытия, без оценки намерений владельца.
AI_BOTS = ("gptbot", "oai-searchbot", "chatgpt-user", "claudebot", "claude-searchbot", "claude-web", "perplexitybot",
           "google-extended", "yandexadditional", "yandexadditionalbot", "ccbot")


# ---------------------------------------------------------------- robots.txt: правила для обхода и факты об ИИ-ботах

class Rules:
    """Группы robots.txt. allowed(path) для нашего робота (своя группа, иначе `*`), blocked_agents для ИИ-ботов."""

    def __init__(self, text):
        self.groups = []  # [агенты, [(Allow/Disallow, шаблон)], crawl_delay]
        current = None
        previous_agent = False
        for raw in (text or "").lstrip("\ufeff").splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, value = (p.strip() for p in line.split(":", 1))
            key = key.lower()
            if key == "user-agent":
                if not previous_agent:
                    current = [[], [], None]
                    self.groups.append(current)
                current[0].append(value.lower())
                previous_agent = True
                continue
            previous_agent = False
            if current is None:
                continue
            if key in ("allow", "disallow"):
                current[1].append((key, value))
            elif key == "crawl-delay":
                try:
                    current[2] = float(value)
                except ValueError:
                    pass

    def _group(self, agent):
        specific = [g for g in self.groups if any(a == agent for a in g[0])]
        return specific or [g for g in self.groups if "*" in g[0]]

    def allowed(self, path, agent=ROBOT_NAME):
        """Longest match как у Google: побеждает самое длинное правило, при равенстве Allow."""
        best_len, verdict = -1, True
        for g in self._group(agent):
            for kind, pattern in g[1]:
                if not pattern:
                    continue  # пустой Disallow разрешает все
                if _match(pattern, path) and (len(pattern) > best_len or (len(pattern) == best_len and kind == "allow")):
                    best_len, verdict = len(pattern), kind == "allow"
        return verdict

    def delay(self, agent=ROBOT_NAME):
        delays = [g[2] for g in self._group(agent) if g[2] is not None]
        return min(max(delays), MAX_DELAY) if delays else 0.0

    def ai_report(self):
        """{blocked: [имена ИИ-роботов, закрытых целиком по имени], star_blocks_all: bool}. Закрытие всех роботов (`*`)
        отдельная проверка сайта, здесь только ИИ-роботы, названные в файле."""
        blocked = []
        for bot in AI_BOTS:
            groups = [g for g in self.groups if bot in g[0]]
            if not groups:
                continue
            shut = any(r == ("disallow", "/") or r == ("disallow", "/*") for g in groups for r in g[1])
            reopened = any(r in (("allow", "/"), ("allow", "/*")) for g in groups for r in g[1])
            if shut and not reopened:
                blocked.append(bot)
        return {"blocked": blocked}


def _match(pattern, path):
    try:
        rx = "^" + re.escape(pattern).replace(r"\*", ".*").replace(r"\$", "$")
        return re.match(rx, path) is not None
    except re.error:
        return False


# ---------------------------------------------------------------- разбор страницы

class PageParser(html.parser.HTMLParser):
    """Один проход по HTML: заголовок, описание, h1/h2, canonical, robots, картинки, разметка, текст, ссылки."""

    SKIP = ("script", "style", "noscript", "template", "svg")

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = None
        self._in_title = False
        self.meta = {}
        self.canonical = None
        self.h1 = []
        self.h2 = 0
        self._h = None
        self.imgs = self.imgs_no_alt = 0
        self.ld_raw = []
        self._ld = None
        self.microdata = False
        self.links = []
        self.tel = self.mail = False
        self.words = 0
        self.lang = None
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "html":
            self.lang = a.get("lang") or None
        elif tag == "title" and self.title is None:
            self._in_title, self.title = True, ""
        elif tag == "meta" and a.get("name"):
            self.meta.setdefault(a["name"].lower(), a.get("content", ""))
        elif tag == "link" and "canonical" in a.get("rel", "").lower().split() and self.canonical is None:
            self.canonical = a.get("href", "")
        elif tag in ("h1", "h2"):
            self._h = [tag, ""]
        elif tag == "img":
            self.imgs += 1
            if not a.get("alt", "").strip():
                self.imgs_no_alt += 1
        elif tag == "a" and a.get("href"):
            href = a["href"].strip()
            low = href.lower()
            if low.startswith("tel:"):
                self.tel = True
            elif low.startswith("mailto:"):
                self.mail = True
            elif len(self.links) < MAX_LINKS_PER_PAGE:
                self.links.append(href)
        if tag == "script" and "ld+json" in a.get("type", "").lower():
            self._ld = []
        if "itemscope" in a or a.get("itemtype", "").startswith(("http://schema.org", "https://schema.org")):
            self.microdata = True
        if tag in self.SKIP:
            self._skip += 1

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag in ("h1", "h2") and self._h and self._h[0] == tag:
            if tag == "h1":
                self.h1.append(self._h[1].strip())
            else:
                self.h2 += 1
            self._h = None
        elif tag == "script" and self._ld is not None:
            if len(self.ld_raw) < 10:
                self.ld_raw.append("".join(self._ld)[:65536])
            self._ld = None
        if tag in self.SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if self._in_title and self.title is not None and len(self.title) < 500:
            self.title += data
        if self._ld is not None:
            if sum(len(x) for x in self._ld) < 65536:
                self._ld.append(data)
            return
        if self._h is not None and len(self._h[1]) < 500:
            self._h[1] += data
        if not self._skip:
            self.words += len(data.split())


def _ld_types(raws):
    """Типы schema.org из JSON-LD (до 20), контакты в разметке. Битый JSON пропускается."""
    types, contacts = [], False

    def walk(node, depth):
        nonlocal contacts
        if depth > 6 or len(types) >= 20:
            return
        if isinstance(node, list):
            for x in node[:50]:
                walk(x, depth + 1)
        elif isinstance(node, dict):
            t = node.get("@type")
            for name in ([t] if isinstance(t, str) else t if isinstance(t, list) else []):
                if isinstance(name, str) and name[:60] not in types:
                    types.append(name[:60])
            if any(k in node for k in ("telephone", "email", "address", "contactPoint")):
                contacts = True
            for v in list(node.values())[:50]:
                if isinstance(v, (dict, list)):
                    walk(v, depth + 1)

    for raw in raws:
        try:
            walk(json.loads(raw), 0)
        except (ValueError, RecursionError):
            continue
    return types, contacts


def parse_page(url, response):
    """Ответ -> словарь признаков страницы (без текста страницы: хранится только то, что нужно проверкам)."""
    text = response.text
    parser = PageParser()
    try:
        parser.feed(text)
        parser.close()
    except (ValueError, AssertionError):
        pass
    robots_meta = parser.meta.get("robots", "").lower()
    x_robots = " ".join(response.header("x-robots-tag")).lower()
    types, ld_contacts = _ld_types(parser.ld_raw)
    return {
        "url": url, "status": response.status, "elapsed_ms": response.elapsed_ms, "truncated": response.truncated,
        "title": re.sub(r"\s+", " ", parser.title).strip() if parser.title is not None else None,
        "description": re.sub(r"\s+", " ", parser.meta["description"]).strip() if "description" in parser.meta else None,
        "h1": len(parser.h1), "h1_text": parser.h1[0][:120] if parser.h1 else None, "h2": parser.h2,
        "canonical": parser.canonical, "noindex": "noindex" in robots_meta or "noindex" in x_robots,
        "viewport": "viewport" in parser.meta, "imgs": parser.imgs, "imgs_no_alt": parser.imgs_no_alt,
        "words": parser.words, "ld_types": types, "microdata": parser.microdata,
        "contacts": bool(parser.tel or parser.mail or ld_contacts), "links": parser.links,
    }


# ---------------------------------------------------------------- адреса

def normalize(base, href, hosts, home_host):
    """Ссылка -> адрес страницы того же сайта или None. Хост приводится к хосту главной (www и без это один сайт)."""
    href = href.strip()
    if not href or href.startswith(("#", "javascript:", "mailto:", "tel:", "data:")):
        return None
    try:
        parts = urllib.parse.urlsplit(urllib.parse.urljoin(base, href))
        host = (parts.hostname or "").lower().rstrip(".")
        parts.port  # noqa: B018 - проверка номера порта
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or host not in hosts or parts.username or parts.password:
        return None
    if parts.port not in (None, 80, 443):
        return None
    path = parts.path or "/"
    ext = path.rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else ""
    if ext in SKIP_EXT or path.count("/") > 7:
        return None
    query = [p for p in urllib.parse.parse_qsl(parts.query, keep_blank_values=True) if not TRACKING.match(p[0])]
    if len(query) > 2:
        return None  # фильтры и поиск: бесконечное число адресов
    q = urllib.parse.urlencode(query)
    return "%s://%s%s%s" % (parts.scheme, home_host, urllib.parse.quote(path, safe="/%:@!$&'()*+,;=~"), "?" + q if q else "")


def default_fetch(first_host, resolver=site_probe.resolve, connector=site_probe.connect, context=None,
                  clock=time.monotonic):
    """Запрос страницы через Fetcher: только введенное имя сайта (с www и без), свой срок на каждый запрос."""
    hosts = site_probe.site_hosts(first_host)
    ctx = context or ssl.create_default_context()

    def fetch(url, limit):
        fetcher = site_probe.Fetcher(resolver, connector, ctx, clock, allowed_hosts=hosts,
                                     max_redirects=site_probe.PUBLIC_MAX_REDIRECTS)
        fetcher.deadline = clock() + PAGE_TIMEOUT
        return fetcher.get(url, limit)

    return fetch


def _sitemap_urls(fetch, sitemap_url, hosts, home_host):
    """Адреса страниц из sitemap (и до двух вложенных карт). XML-парсера нет: регулярное выражение, как в пробе."""
    urls, queue, seen = [], [sitemap_url], 0
    while queue and seen < 3 and len(urls) < MAX_SITEMAP_URLS:
        address = queue.pop(0)
        seen += 1
        try:
            response = fetch(address, LIMIT_SITEMAP)
        except ProbeError:
            continue
        if response.status != 200 or response.body[:2] == b"\x1f\x8b":
            continue
        text = response.text
        locs = re.findall(r"<(?:\w+:)?loc[^>]*>\s*(?:<!\[CDATA\[)?\s*([^<\]\s]+)", text, re.I)
        if re.search(r"<(?:\w+:)?sitemapindex", text, re.I):
            for loc in locs[:2]:
                n = normalize(address, loc, hosts, home_host)
                if n:
                    queue.append(n)
            continue
        for loc in locs:
            n = normalize(address, loc, hosts, home_host)
            if n and n not in urls:
                urls.append(n)
            if len(urls) >= MAX_SITEMAP_URLS:
                break
    return urls


# ---------------------------------------------------------------- обход

def _no_data(reason, stop=None):
    return {"status": "no_data", "reason": reason, "pages": [], "found": 0, "stop": stop, "robots": {"status": "no_data"}}


def crawl(probe_result, fetch=None, clock=time.monotonic, sleep=time.sleep, progress=None, budget=BUDGET,
          max_pages=MAX_PAGES):
    """Обойти до max_pages страниц. Не бросает исключений. Результат:
    {status: ok|no_data, reason, pages[], found (сколько страниц известно), stop (почему остановились или None), robots}.
    progress(checked, total) вызывается по ходу (запись прогресса для опроса)."""
    if not isinstance(probe_result, dict) or probe_result.get("status") != "ok":
        return _no_data("главная сайта не открылась, страницы не проверялись")
    response = probe_result.get("response") or {}
    if not isinstance(response.get("status"), int) or response["status"] >= 400:
        return _no_data("главная ответила ошибкой, страницы не проверялись")
    try:
        _scheme, home_host, _p, _path = site_probe.parse_url(probe_result.get("final_url") or probe_result.get("url"))
    except ProbeError:
        return _no_data("адрес главной не разобран")
    hosts = site_probe.site_hosts(home_host)
    if fetch is None:
        fetch = default_fetch(home_host)
    started = clock()
    scheme = (probe_result.get("final_url") or "https://").split("://")[0]
    home = "%s://%s/" % (scheme, home_host)
    try:
        return _crawl(probe_result, fetch, hosts, home_host, home, clock, sleep, progress, budget, started, max_pages)
    except ProbeError as error:
        return _no_data(error.message, "error")
    except Exception:  # noqa: BLE001 - последняя страховка: обход не роняет отчет
        return _no_data("внутренняя ошибка обхода", "internal")


def _crawl(probe_result, fetch, hosts, home_host, home, clock, sleep, progress, budget, started, max_pages):
    robots = {"status": "no_data"}
    rules = Rules("")
    try:
        r = fetch("%s://%s/robots.txt" % (home.split("://")[0], home_host), site_probe.LIMIT_ROBOTS)
        if r.status in (404, 410):
            robots = {"status": "ok", "exists": False, "ai": {"blocked": []}}
        elif r.status == 200 and "html" not in (r.header("content-type") or [""])[0].lower():
            rules = Rules(r.text)
            robots = {"status": "ok", "exists": True, "ai": rules.ai_report()}
        elif r.status == 200:
            robots = {"status": "ok", "exists": False, "ai": {"blocked": []}}
    except ProbeError:
        pass
    pause = max(PAUSE, rules.delay())

    sitemap = probe_result.get("sitemap") if isinstance(probe_result.get("sitemap"), dict) else {}
    known = [home]
    if sitemap.get("status") == "ok" and sitemap.get("exists") and sitemap.get("url"):
        for u in _sitemap_urls(fetch, sitemap["url"], hosts, home_host):
            if u not in known:
                known.append(u)
    entries = sitemap.get("entries") if isinstance(sitemap.get("entries"), int) else 0
    queued = set(known)
    pages, skipped_robots, errors_in_row, stop = [], 0, 0, None
    i = 0
    while i < len(known) and len(pages) < max_pages:
        if clock() - started >= budget:
            stop = "budget"
            break
        url = known[i]
        i += 1
        if not rules.allowed(urllib.parse.urlsplit(url).path or "/"):
            skipped_robots += 1
            continue
        if pages:
            sleep(pause)
        try:
            response = fetch(url, PAGE_LIMIT)
        except ProbeError as error:
            errors_in_row += 1
            pages.append({"url": url, "status": None, "error": error.code})
            if errors_in_row >= MAX_ERRORS_IN_ROW:
                stop = "errors"
                break
            continue
        if response.status in (403, 429) and len(pages) >= 1:
            pages.append({"url": url, "status": response.status, "error": "limited"})
            stop = "limited"
            break
        errors_in_row = 0
        kind = (response.header("content-type") or [""])[0].lower()
        if response.status < 400 and kind and "html" not in kind:
            continue  # не страница (файл по адресу без расширения): не считаем
        page = parse_page(response.url, response)
        links = page.pop("links")
        pages.append(page)
        if len(known) < max(MAX_SITEMAP_URLS, max_pages) and response.status < 400:
            for href in links:
                n = normalize(response.url, href, hosts, home_host)
                if n and n not in queued:
                    queued.add(n)
                    known.append(n)
        if progress is not None and (len(pages) == 1 or len(pages) % 5 == 0):
            progress(len(pages), min(max(len(known) - skipped_robots, len(pages)), max_pages))
    if stop is None and i < len(known) and len(pages) >= max_pages:
        stop = "cap"
    found = max(len(known) - skipped_robots, entries, len(pages))
    if progress is not None:
        progress(len(pages), min(found, max_pages) if stop in (None, "cap") else len(pages))
    return {"status": "ok" if pages else "no_data", "reason": None if pages else "страницы не открылись",
            "pages": pages, "found": found, "stop": stop, "robots": robots,
            "skipped_by_robots": skipped_robots}
