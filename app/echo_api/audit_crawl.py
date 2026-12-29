"""Обход страниц сайта для бесплатного аудита (решение 71, Issue 200). Только введенный сайт, мало запросов, честные потолки.

Защита и нагрузка на чужие сайты (AGENTS.md: не усилитель запросов):
- запросы идут через site_probe.Fetcher с allowed_hosts = введенное имя и его вариант с www: чужой хост (ссылка, sitemap,
  редирект) не запрашивается и не разрешается через DNS; каждый адрес проверяется на публичность, как в пробе;
- не больше MAX_PAGES страниц, один запрос за раз, пауза между запросами не меньше PAUSE (и Crawl-delay сайта; больше 10 с: только главная),
  общий срок BUDGET секунд, страница не больше PAGE_LIMIT байт, ответ не дольше PAGE_TIMEOUT секунд;
- правила robots.txt сайта (Disallow для нашего робота и для всех) соблюдаются: закрытые страницы не запрашиваются;
- ограничение со стороны сайта (403, 429 или пять ошибок подряд) останавливает обход: проверено N страниц, остальное
  «нет данных», а не «в порядке».
Сеть берется через fetch(url, limit): в тестах подставляется поддельная, в бою это site_probe.Fetcher.

Режим detail=True (план оптимизации сайта клиента, Issue 364): в результат дополнительно попадают ссылки страниц на
свой сайт, число переадресаций, адрес до переадресации, список адресов карты сайта и проверка вариантов адреса (www, слеш).
Пределы, пауза, robots.txt и защита адресов те же, что в обычном обходе; лишних страниц режим не запрашивает, сверх
обхода идет не больше MAX_VARIANT_REQUESTS запросов вариантов адреса.

Параметры «О компании» (план docs/COMPANY-PROFILE.md, раздел 4.1, решение 935; без них поведение прежнее):
- order(urls, probe) -> urls: порядок очереди (company_extract.profile_order). Применяется к адресам карты сайта до
  первого запроса и к непрочитанным адресам после главной (ссылки главной). Только перестановка: результат, который
  добавляет или теряет адреса, или сбой функции оставляют прежний порядок. Новых запросов порядок не добавляет;
- capture="profile": по каждой прочитанной HTML-странице с кодом ниже 400 захват видимого текста (page_capture,
  PageCapture раздела 8.1) в result["captures"] по порядку чтения; не больше MAX_CAPTURE_RUN знаков текста на запуск,
  дальше страницы обходятся без захвата.
"""
import hashlib
import html.parser
import json
import re
import ssl
import time
import urllib.parse

from echo_api import audit_activity, page_capture, site_probe
from echo_api.site_probe import ProbeError

MAX_PAGES = 100
PAGE_LIMIT = 512 * 1024
PAGE_TIMEOUT = 10.0
PAUSE = 0.4
MAX_DELAY = 10.0  # Crawl-delay сайта больше: страницы не обходим (только главная), пауза не короче просимой
MAX_RULE = 600  # длина правила robots.txt и пути (вместе с запросом) при сопоставлении, знаков, после %-кодирования
MAX_PATH = 1024
MAX_ATTEMPTS_FACTOR = 2  # запросов страниц не больше чем max_pages * 2 (файлы без расширения тоже считаются)
ROBOT_AGENTS = ("echoai", "echoai-siteprobe")  # имя в User-Agent EchoAI-SiteProbe/1.0 (RFC 9309, 2.2.1)
MAX_RULES = 500  # правил robots.txt, дальше игнорируются
BUDGET = 90.0  # весь обход, секунд; поверх срока пробы главной
MAX_SITEMAP_URLS = 1000
MAX_LINKS_PER_PAGE = 300
MAX_ERRORS_IN_ROW = 5
# окончательный ответ «это не страница сайта»: ссылка ведет на другой сайт или запрещенный адрес. Это не сбой сети,
# поэтому серия таких ссылок (/tg, /vk, /wa в подвале) не останавливает обход (стратегия, Issue #452)
OFFSITE_ERRORS = frozenset({"foreign_host", "blocked_redirect", "blocked_address", "bad_redirect", "too_many_redirects",
                            "bad_url", "bad_host", "bad_port", "bad_scheme"})
MAX_CAPTURE_RUN = 300_000  # знаков захваченного текста на запуск (capture="profile", раздел 4.1 плана «О компании»)
MAX_VARIANT_REQUESTS = 4  # режим detail: запрос главной с другим www и до трех страниц со слешем и без
MAX_DETAIL_LINKS = 300
MAX_ANCHOR = 200  # знаков анкора ссылки (входящие ссылки, Issue #971)
MAX_EXCLUDE = 20  # исключаемых путей на сайт и знаков в шаблоне (Issue #970, раздел 4.8 исследования OpenSEO)
MAX_EXCLUDE_LEN = 200
MAX_HEADINGS = 300
JS_SHELL_WORDS = 20  # меньше слов видимого текста при корне приложения и скрипте: страница, скорее всего, пустая оболочка
APP_ROOT_IDS = frozenset({"root", "app", "__next", "__nuxt"})
HEAD_TAGS = frozenset(("html", "head", "title", "meta", "link", "script", "style", "base", "noscript", "template"))
HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")
LIMIT_SITEMAP = 1024 * 1024
_DAY = re.compile(r"\d{4}-\d\d-\d\d(?!\d)")
_BLOG_MAP = re.compile(r"blog|post|articl|news|stat[iy]|novost|journal", re.I)
MAX_DATED_MAPS, MAX_DATED_URLS = 5, 5000  # режим dates: вложенных карт и адресов карты
_MAP = re.compile(r"<(?:\w{1,16}:)?(?:urlset|sitemapindex)", re.I)
_INDEX = re.compile(r"<(?:\w{1,16}:)?sitemapindex", re.I)
SKIP_EXT = frozenset(
    "jpg jpeg png gif webp svg ico bmp avif pdf zip rar 7z gz tar doc docx xls xlsx ppt pptx csv txt xml json rss atom "
    "mp3 mp4 avi mov webm wav woff woff2 ttf eot css js map exe dmg apk".split())
TRACKING = re.compile(r"^(utm_|yclid$|gclid$|fbclid$|_openstat$|ysclid$|roistat)", re.I)

# ИИ-роботы, которых владельцы сайтов закрывают в robots.txt: только факт закрытия, без оценки намерений владельца.
AI_BOTS = ("gptbot", "oai-searchbot", "chatgpt-user", "claudebot", "claude-searchbot", "claude-web", "perplexitybot",
           "google-extended", "yandexadditional", "yandexadditionalbot", "ccbot")


# ---------------------------------------------------------------- robots.txt: правила для обхода и факты об ИИ-ботах

def canon(value):
    """Правило и путь к одному виду (RFC 9309, 2.2.2): знаки вне ASCII в %-кодировании UTF-8, шестнадцатеричные цифры
    заглавными. Иначе `Disallow: /каталог` не совпадет с адресом `/%D0%BA...`."""
    value = urllib.parse.quote(value, safe="/*$?=&%:@!,;~+-._()'[]")
    return re.sub(r"%[0-9a-fA-F]{2}", lambda m: m.group(0).upper(), value)


class Rules:
    """Группы robots.txt. allowed(path) для нашего робота (своя группа, иначе `*`), blocked_agents для ИИ-ботов."""

    def __init__(self, text):
        self.groups = []  # [агенты, [(Allow/Disallow, шаблон)], crawl_delay]
        current = None
        previous_agent = False
        rules = 0
        for raw in (text or "").lstrip("\ufeff").splitlines()[:5000]:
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
                rules += 1
                if rules <= MAX_RULES:
                    current[1].append((key, canon(value)[:MAX_RULE]))
            elif key == "crawl-delay":
                try:
                    delay = float(value)
                except ValueError:
                    continue
                current[2] = delay if 0 <= delay < 86400 else None  # nan, inf и отрицательные значения игнорируются

    def _group(self, agent):
        names = ROBOT_AGENTS if agent == "echoai" else (agent,)
        specific = [g for g in self.groups if any(a in names for a in g[0])]
        return specific or [g for g in self.groups if "*" in g[0]]

    def allowed(self, path, agent="echoai"):
        """Longest match как у Google: побеждает самое длинное правило, при равенстве Allow."""
        path = canon(path)
        best_len, verdict = -1, True
        for g in self._group(agent):
            for kind, pattern in g[1]:
                if not pattern:
                    continue  # пустой Disallow разрешает все
                if _match(pattern, path) and (len(pattern) > best_len or (len(pattern) == best_len and kind == "allow")):
                    best_len, verdict = len(pattern), kind == "allow"
        return verdict

    def delay(self, agent="echoai"):
        delays = [g[2] for g in self._group(agent) if g[2] is not None]
        return max(delays) if delays else 0.0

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
    """Правило robots.txt (`*` любые знаки, `$` конец адреса) без регулярных выражений: куски между звездочками ищутся
    слева направо через str.find. Время ограничено длиной правила и пути (MAX_RULE, MAX_PATH), перебора нет: правило
    сайта пишет его владелец, то есть любой посетитель бесплатного аудита."""
    pattern, path = pattern[:MAX_RULE], path[:MAX_PATH]
    anchored = pattern.endswith("$")
    if anchored:
        pattern = pattern[:-1]
    parts = pattern.split("*")
    if not path.startswith(parts[0]):
        return False
    if len(parts) == 1:
        return path == parts[0] if anchored else True
    pos = len(parts[0])
    for mid in parts[1:-1]:
        if mid:
            at = path.find(mid, pos)
            if at < 0:
                return False
            pos = at + len(mid)
    last = parts[-1]
    if anchored:
        return path.endswith(last) and len(path) - len(last) >= pos
    return not last or path.find(last, pos) >= 0


# ---------------------------------------------------------------- разбор страницы

class PageParser(html.parser.HTMLParser):
    """Один проход по HTML: заголовок, описание, h1/h2, canonical, robots, картинки, разметка, текст, ссылки."""

    SKIP = ("script", "style", "noscript", "template", "svg")

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = None
        self._in_title = False
        self.meta = {}
        self.published = None  # article:published_time, как написано
        self.item_dates = []  # itemprop=datePublished: у статьи одна, несколько это лента или отзывы
        self.item_types = set()  # последние слова itemtype
        self.times = []  # разные <time datetime>, кроме даты правки
        self.canonical = None
        self.h1 = []
        self.h2 = 0
        self._h = None
        self.imgs = self.imgs_no_alt = 0
        self.ld_raw = []
        self._ld = None
        self.microdata = False
        self.links = []
        self.links_cut = 0  # разных ссылок сверх MAX_LINKS_PER_PAGE: они не прочитаны
        self._seen_links = set()
        self.base = None  # <base href>: от него браузер и поисковик разрешают относительные ссылки
        self.tel = self.mail = False
        self.words = 0
        self.lang = None
        self._skip = 0
        self.levels = []  # уровни заголовков h1-h6 в порядке следования (порядок заголовков, Issue #970)
        self.anchors = {}  # адрес ссылки как в HTML -> первый непустой анкор до MAX_ANCHOR знаков (Issue #971)
        self._a = None  # [адрес, накопленный текст] открытой ссылки
        self._shown = False  # на странице вне noscript, template, svg есть картинка, ссылка или контакт (для признака оболочки)
        self.app_root = False  # корень приложения вне head и script: признак оболочки, которую наполняет скрипт
        self.scripts = 0  # исполняемые скрипты (не JSON-LD и не данные)
        self.text_words = 0  # слова видимого текста без title (для признака оболочки и хеша содержимого)
        self._text = hashlib.sha256()  # хеш видимого текста: сам текст не хранится

    def _close_anchor(self):
        if self._a is not None:
            href, text = self._a
            text = " ".join(text.split())[:MAX_ANCHOR]
            if text and href not in self.anchors and len(self.anchors) < MAX_LINKS_PER_PAGE:
                self.anchors[href] = text
            self._a = None

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag in HEADINGS and len(self.levels) < MAX_HEADINGS and not self._skip:
            self.levels.append(int(tag[1]))
        # корень приложения это элемент содержимого: теги head (script id=app и подобные) его не задают; закрывающий </head> не нужен
        if (a.get("id") in APP_ROOT_IDS or tag == "app-root") and tag not in HEAD_TAGS and not self._skip:
            self.app_root = True
        if tag == "script" and not a.get("type", "").lower().strip().endswith(("json", "ld+json", "importmap")):
            self.scripts += 1
        if tag == "a":
            self._close_anchor()
            if a.get("href", "").strip():
                self._a = [a["href"].strip(), ""]
        if self.published is None and a.get("property", "").lower() == "article:published_time":
            self.published = a.get("content") or None
        if a.get("itemprop", "").lower() == "datepublished" and len(self.item_dates) < 2:
            self.item_dates.append(a.get("content") or a.get("datetime") or "")
        if a.get("itemtype") and len(self.item_types) < 20:
            self.item_types.add(a["itemtype"].rstrip("/").rpartition("/")[2])
        if (tag == "time" and a.get("datetime") and len(self.times) < 2 and a["datetime"][:10] not in self.times
                and not re.search("updat|modif", a.get("class", "") + a.get("itemprop", ""), re.I)):
            self.times.append(a["datetime"][:10])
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
            if not self._skip:
                self._shown = True  # картинка счетчика в noscript оболочку не отменяет
            if "alt" not in a:  # alt="" у декоративной картинки допустим (HTML, WCAG): пропуск это только отсутствие атрибута
                self.imgs_no_alt += 1
        elif tag == "base" and a.get("href") and self.base is None:
            self.base = a["href"].strip()
        elif tag == "a" and a.get("href"):
            href = a["href"].strip()
            low = href.lower()
            if not self._skip and href and not href.startswith("#") and not low.startswith("javascript:"):
                self._shown = True
            if low.startswith("tel:"):
                self.tel = True
            elif low.startswith("mailto:"):
                self.mail = True
            elif href.startswith("#") or low.startswith("javascript:") or href in self._seen_links:
                pass  # якорь, скрипт или повтор (мобильное меню): не новый адрес, предел не расходует
            elif len(self.links) < MAX_LINKS_PER_PAGE:
                self._seen_links.add(href)
                self.links.append(href)
            else:
                self._seen_links.add(href)
                self.links_cut += 1
        if tag == "script" and "ld+json" in a.get("type", "").lower():
            self._ld = []
        if "itemscope" in a or a.get("itemtype", "").startswith(("http://schema.org", "https://schema.org")):
            self.microdata = True
        if tag in self.SKIP:
            self._skip += 1

    def handle_endtag(self, tag):
        if tag == "a":
            self._close_anchor()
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
        if self._a is not None and len(self._a[1]) < MAX_ANCHOR * 2 and not self._skip:
            self._a[1] += data + " "
        if not self._skip:
            words = data.split()
            self.words += len(words)
            if words and not self._in_title:
                self.text_words += len(words)
                self._text.update((" ".join(words) + " ").encode("utf-8", "replace"))

    @property
    def js_shell(self):
        """Оболочка, которую наполняет скрипт: корень приложения, исполняемый скрипт, меньше JS_SHELL_WORDS слов, нет
        заголовков, ссылок и картинок. Все условия сразу (исследование OpenSEO, раздел 4.6): иначе обычная короткая страница
        попала бы под «содержимое требует JavaScript». Это предположение по коду страницы, не доказательство."""
        return (self.app_root and self.scripts > 0 and self.text_words < JS_SHELL_WORDS and not self.levels
                and not self._shown)

    @property
    def content_hash(self):
        """sha256 видимого текста без title (None: текста нет). Текст страницы не хранится, только хеш."""
        return self._text.hexdigest() if self.text_words else None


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


ARTICLE_TYPES = frozenset(("Article", "BlogPosting", "NewsArticle", "TechArticle"))


def _published(url, parser):
    """Дата публикации статьи ГГГГ-ММ-ДД или None. Дата у WebPage не годится: ее ставят и страницам услуг. Несколько
    статей это лента. Просто <time> годится только внутри блога: у товара это дата отзыва, у акции ее срок."""
    found = []

    def walk(node, depth):
        if depth > 6 or len(found) > 1:
            return
        if isinstance(node, dict):
            kinds = node.get("@type")
            if ARTICLE_TYPES & {k for k in (kinds if isinstance(kinds, list) else [kinds]) if isinstance(k, str)}:
                if isinstance(node.get("datePublished"), str):
                    found.append(node["datePublished"])
                return  # внутри статьи даты отзывов и связанных материалов
        for v in (list(node.values()) if isinstance(node, dict) else node)[:50]:
            if isinstance(v, (dict, list)):
                walk(v, depth + 1)

    for raw in parser.ld_raw if parser.published is None else ():
        try:
            data = json.loads(raw)
            if isinstance(data, (dict, list)):
                walk(data, 0)
        except (ValueError, RecursionError):
            continue
    micro = parser.item_dates if ARTICLE_TYPES & parser.item_types else []
    times = parser.times if audit_activity.in_blog(url) else []
    for value in [parser.published, *(x[0] for x in (found, micro, times) if len(x) == 1)]:
        if len(found) > 1 or len(micro) > 1:
            break
        if value and re.fullmatch(r"\d{4}-\d\d-\d\d", value.strip()[:10]):
            return value.strip()[:10]
    return None


def _ld_invalid(raws):
    """Сколько блоков JSON-LD не разбираются как JSON. Блок, обрезанный по предельной длине, не считается: он мог быть исправным."""
    bad = 0
    for raw in raws:
        if len(raw) >= 65536:
            continue
        try:
            json.loads(raw)
        except (ValueError, RecursionError):
            bad += 1
    return bad


_LINK_ENTRY = re.compile(r"<([^<>]{1,2048})>([^<]{0,512})")
_REL = re.compile(r"""(?:^|;)\s*rel\s*=\s*(?:"([^"]*)"|([^;,\s]*))""", re.I)


def header_canonical(response):
    """Канонический адрес из заголовка ответа `Link: <адрес>; rel="canonical"` (исследование OpenSEO, раздел 4.2). Значение
    делится по запятым между записями, rel сравнивается без учета регистра и может содержать несколько слов. Первый
    адрес побеждает. None: заголовка нет. Относительный адрес разрешается от адреса ответа."""
    for raw in response.header("link")[:5]:
        for m in _LINK_ENTRY.finditer(raw[:8192]):
            rel = _REL.search(m.group(2))
            words = ((rel.group(1) if rel and rel.group(1) is not None else rel.group(2) if rel else "") or "").lower().split()
            if "canonical" in words:
                try:
                    return urllib.parse.urljoin(response.url, m.group(1).strip()) or None
                except ValueError:
                    return None
    return None


def response_class(response, text):
    """Класс ответа страницы (исследование OpenSEO, раздел 4.5): ok, blocked (защита сайта), rate_limited (429).
    error (нет ответа вообще) ставится обходом на страницу без ответа. Порядок: 429 раньше защиты; 401, 403, 202 и заголовок
    cf-mitigated это защита; страница-заглушка с кодом 2xx и 503 с признаками защиты тоже. Страницу защиты не считать битой
    ссылкой и не разбирать как страницу сайта: ее title и h1 чужие."""
    status = response.status
    if status == 429:
        return "rate_limited"
    if status in (401, 403, 202) or response.header("cf-mitigated"):
        return "blocked"
    if (200 <= status < 300 or status == 503) and site_probe.is_bot_wall(text[:5000]):
        return "blocked"
    return "ok"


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
    links_whole = not (parser.links_cut or response.truncated or parser.js_shell)
    return {
        "url": url, "status": response.status, "elapsed_ms": response.elapsed_ms, "truncated": response.truncated,
        "response_class": response_class(response, text),
        "title": re.sub(r"\s+", " ", parser.title).strip() if parser.title is not None else None,
        "description": re.sub(r"\s+", " ", parser.meta["description"]).strip() if "description" in parser.meta else None,
        "h1": len(parser.h1), "h1_text": parser.h1[0][:120] if parser.h1 else None, "h2": parser.h2,
        "heading_skip": any(b > a + 1 for a, b in zip(parser.levels, parser.levels[1:])),
        "canonical": parser.canonical, "canonical_header": header_canonical(response),
        "noindex": "noindex" in robots_meta or "noindex" in x_robots,
        # непрочитанные ссылки: сколько их сверх предела и одна за обрезанный хвост страницы (сколько их там, не известно)
        "links_unread": parser.links_cut + (1 if response.truncated else 0),
        "viewport": "viewport" in parser.meta, "imgs": parser.imgs, "imgs_no_alt": parser.imgs_no_alt,
        "words": parser.words, "ld_types": types, "microdata": parser.microdata, "ld_invalid": _ld_invalid(parser.ld_raw),
        "js_shell": parser.js_shell, "content_hash": parser.content_hash,
        "lang": (parser.lang or "").strip()[:35] or None,
        "contacts": bool(parser.tel or parser.mail or ld_contacts), "links": parser.links,
        "links_base": parser.base, "anchors": parser.anchors,
        "published": _published(url, parser),
        # None: прочитано не все или это приглашение без имени канала
        "telegram": audit_activity.channels_of(parser.links) or (
            [] if links_whole and not audit_activity.has_invite(parser.links) else None),
        "platforms": audit_activity.platforms_of(parser.links), "vk": audit_activity.vk_names(parser.links), "links_whole": links_whole,
    }


# ---------------------------------------------------------------- адреса

def normalize(base, href, hosts, home_host, allow_xml=False, cut=None):
    """Ссылка -> адрес страницы того же сайта или None. Хост приводится к хосту главной (www и без это один сайт).
    allow_xml: адрес карты сайта (вложенная карта читается, хотя .xml для страниц пропускается)."""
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
    if ext in SKIP_EXT and not (allow_xml and ext == "xml"):
        return None
    if path.count("/") > 7:
        if cut is not None:
            cut.add(path)  # своя страница глубже предела: не проверена (обход неполный)
        return None
    query = [p for p in urllib.parse.parse_qsl(parts.query, keep_blank_values=True) if not TRACKING.match(p[0])]
    if len(query) > 2:
        if cut is not None:
            cut.add(path + "?" + parts.query)  # фильтры, поиск или сайт без ЧПУ: адрес не проверен (обход неполный)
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


_NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789:_-")  # только ASCII: lower() у İ меняет длину строки
_SPACE = frozenset(" \t\r\n\f\v\ufeff\xa0")


def _skip_space(text, pos, limit=200):
    end = min(len(text), pos + limit)
    while pos < end and text[pos] in _SPACE:
        pos += 1
    return pos


def iter_locs(text, limit):
    """Содержимое тегов <loc> по порядку, см. iter_tags."""
    return (value for _name, value in iter_tags(text, limit))


def iter_tags(text, limit, names=("loc",)):
    """(имя тега, содержимое) для тегов names (с префиксом пространства имен и CDATA) без регулярных выражений: каждый шаг ограничен по
    длине, поэтому время растет линейно с размером карты (приемка PR 273: шаблон с `\\s*` подряд дал квадратичный рост)."""
    pos, found = 0, 0
    while found < limit:
        i = text.find("<", pos)
        if i < 0:
            return
        pos = i + 1
        j = pos
        while j < len(text) and j - pos < 24 and text[j] in _NAME_CHARS:
            j += 1
        name = text[pos:j].lower()
        if name.rpartition(":")[2] not in names:
            continue
        gt = text.find(">", j, j + 101)
        if gt < 0 or (gt > j and text[j] not in _SPACE) or "<" in text[j:gt]:
            continue
        k = _skip_space(text, gt + 1)
        if text.startswith("<![CDATA[", k):
            k = _skip_space(text, k + 9)
        end = k
        while end < len(text) and end - k < 2048 and text[end] not in _SPACE and text[end] not in "<]":
            end += 1
        if end > k:
            yield name, text[k:end]
            found += 1
        pos = max(pos, end)


def _dated_locs(text, limit):
    """[(адрес, день правки YYYY-MM-DD или "")]: lastmod относится к последнему адресу страницы, а не картинки."""
    out = []
    for name, value in iter_tags(text, limit * 2, ("loc", "lastmod")):
        prefix, _colon, tag = name.rpartition(":")
        if tag == "loc":
            if prefix not in ("image", "video"):
                out.append([value, ""])
        elif out and _DAY.match(value) and value >= "2000":  # 0001-01-01 и 1970 это заглушки, а не дни
            out[-1][1] = value[:10]
    return out[:limit]


def _blog_maps_first(locs):
    """Вложенные карты: сначала похожие по имени на статьи, затем недавно правленные."""
    fresh = sorted(locs, key=lambda x: x[1], reverse=True)
    return sorted(fresh, key=lambda x: not _BLOG_MAP.search(x[0]))


def _sitemap_urls(fetch, sitemap_url, hosts, home_host, info=None, dates=None, others=(), late=None):
    """Адреса страниц из sitemap (и до двух вложенных карт). XML-парсера нет (защита от «миллиарда смехов»): линейный разбор тегов loc, iter_locs.
    info (словарь, необязательно): info["complete"] = True, только если прочитаны все карты и все адреса помещены в список;
    иначе список неполный и вывод «страницы нет в карте» по нему делать нельзя (план оптимизации, Issue 364).
    dates (словарь, необязательно): адрес -> день правки из lastmod; карт и адресов тогда читаем больше. С ним же others:
    остальные карты из robots.txt, late(): пора ли остановиться."""
    urls, queue, seen, have = [], [sitemap_url], 0, set()
    complete = True
    if others:
        extra = [normalize(sitemap_url, x, hosts, home_host, allow_xml=True) for x, _day in _blog_maps_first([(x, "") for x in others])]
        complete = None not in extra  # карта на чужом сайте: не прочитаем
        same = normalize(sitemap_url, sitemap_url, hosts, home_host, allow_xml=True)
        queue += [x for x in dict.fromkeys(extra) if x and x != same]
    maps, cap = (2, MAX_SITEMAP_URLS) if dates is None else (MAX_DATED_MAPS, MAX_DATED_URLS)
    while queue and seen < maps + 1 and len(urls) < cap and not (late and late()):
        address = queue.pop(0)
        seen += 1
        try:
            response = fetch(address, LIMIT_SITEMAP)
        except ProbeError:
            complete = False
            continue
        if response.status != 200 or response.body[:2] == b"\x1f\x8b":
            complete = False
            continue
        if response.truncated:
            complete = False  # карта обрезана по LIMIT_SITEMAP: адреса после обреза не прочитаны
        text = response.text
        if not _MAP.search(text):
            complete = False  # ответ 200, а внутри не карта: заглушка или страница ошибки
        # линейный разбор без регулярных выражений
        locs = [(x, "") for x in iter_locs(text, cap * 3)] if dates is None else _dated_locs(text, cap * 3)
        if _INDEX.search(text):
            if len(locs) > maps:
                complete = False  # вложенных карт больше предела: остальные не читаются
            for loc, _day in (locs if dates is None else _blog_maps_first(locs))[:maps]:
                n = normalize(address, loc, hosts, home_host, allow_xml=True)
                if n:
                    queue.append(n)
                else:
                    complete = False
            continue
        if len(locs) >= cap * 3:
            complete = False  # разбор остановлен на пределе тегов loc: остаток карты не прочитан
        cut = set()
        for loc, day in locs:
            n = normalize(address, loc, hosts, home_host, cut=cut)
            if n and n not in have:
                have.add(n)
                urls.append(n)
                if dates is not None and day:
                    dates[n] = day
            if len(urls) >= cap:
                complete = False
                break
        if cut:
            complete = False  # свои адреса карты глубже 7 уровней или с 3+ параметрами: не проверены (N10)
    if queue:
        complete = False  # карты остались непрочитанными (предел числа карт или адресов)
    if info is not None:
        info["complete"] = complete
    return urls


# ---------------------------------------------------------------- обход

def _target(url):
    """Путь с запросом для сверки с правилами robots.txt (`/list?sort=asc`)."""
    parts = urllib.parse.urlsplit(url)
    return (parts.path or "/") + ("?" + parts.query if parts.query else "")


def _no_data(reason, stop=None):
    return {"status": "no_data", "reason": reason, "pages": [], "found": 0, "stop": stop, "robots": {"status": "no_data"}}


_PROBE_PATHS = ("/x", "/a/b", "/p/q/r.html")  # шаблон, под который попадают все три, исключает весь сайт


def clean_exclude(patterns):
    """Исключаемые пути обхода (исследование OpenSEO, раздел 4.8; Issue #970): до MAX_EXCLUDE шаблонов, каждый начинается с
    `/` или `*`, не длиннее MAX_EXCLUDE_LEN. `*` любая последовательность, `$` конец адреса, как в robots.txt. Лишнее и
    неверное отбрасывается. Возвращает (шаблоны в виде для сверки с адресом, шаблоны как заданы). Шаблон `/` и `*` не
    принимаются: они исключили бы весь сайт."""
    shown = []
    for raw in patterns if isinstance(patterns, (list, tuple)) else []:
        if not isinstance(raw, str):
            continue
        raw = raw.strip()
        if not raw or len(raw) > MAX_EXCLUDE_LEN or raw[0] not in "/*" or raw in ("/", "*", "/*") or raw in shown:
            continue
        rule = canon(raw)[:MAX_RULE]
        if all(_match(rule, probe) for probe in _PROBE_PATHS):
            continue  # шаблон (например `**`) совпал бы с любым адресом: исключил бы весь сайт
        shown.append(raw)
        if len(shown) >= MAX_EXCLUDE:
            break
    return [canon(x)[:MAX_RULE] for x in shown], shown


def crawl(probe_result, fetch=None, clock=time.monotonic, sleep=time.sleep, progress=None, budget=BUDGET,
          max_pages=MAX_PAGES, detail=False, order=None, capture=None, exclude_paths=None, dates=False):
    """Обойти до max_pages страниц. Не бросает исключений. Результат:
    {status: ok|no_data, reason, pages[], found (сколько страниц известно), stop (почему остановились или None), robots}.
    progress(checked, total) вызывается по ходу (запись прогресса для опроса).
    detail=True: см. docstring модуля (ссылки страниц, переадресации, карта сайта, варианты адреса).
    exclude_paths: исключаемые пути (clean_exclude): такие адреса не запрашиваются, не входят в число страниц, а в
    результате excluded показывает, сколько адресов пропущено (без полного обхода сирот считать нельзя).
    dates=True (отчет продаж): order получает probe_result с ключом lastmod (адрес -> день правки по карте сайта), в
    результате unread: [(непрочитанный адрес, день правки, None: в карте без даты, False: в карте его нет)], sitemap_complete и
    sitemap_lost.
    order, capture="profile": см. docstring модуля («О компании»); с capture в результате всегда есть captures."""
    result = _crawl_guarded(probe_result, fetch, clock, sleep, progress, budget, max_pages, detail, order, capture, exclude_paths,
                            dates)
    if capture == "profile":
        result.setdefault("captures", [])
    return result


def _crawl_guarded(probe_result, fetch, clock, sleep, progress, budget, max_pages, detail, order, capture, exclude_paths=None,
                   dates=False):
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
        return _crawl(probe_result, fetch, hosts, home_host, home, clock, sleep, progress, budget, started, max_pages,
                      detail, order, capture == "profile", clean_exclude(exclude_paths), dates)
    except ProbeError as error:
        return _no_data(error.message, "error")
    except Exception:  # noqa: BLE001 - последняя страховка: обход не роняет отчет
        return _no_data("внутренняя ошибка обхода", "internal")


def read_robots(fetch, scheme, home_host):
    """robots.txt сайта: (правила, сведения для отчета, недоступен ли файл). Читается дважды при сбое: временная ошибка
    не должна лишать отчет страниц. Недоступен (5xx, сбой соединения дважды): сайт закрыт для обхода (RFC 9309,
    2.3.1.4). Общий для обхода и дочитывания индекса страниц (site_index, Issue #624)."""
    robots = {"status": "no_data"}
    rules = Rules("")
    unavailable = False
    for _attempt in range(2):
        try:
            r = fetch("%s://%s/robots.txt" % (scheme, home_host), site_probe.LIMIT_ROBOTS)
        except ProbeError:
            unavailable = True
            continue
        unavailable = r.status >= 500
        if unavailable:
            continue
        if r.status == 200 and "html" not in (r.header("content-type") or [""])[0].lower():
            rules = Rules(r.text)
            robots = {"status": "ok", "exists": True, "ai": rules.ai_report()}
        elif r.status < 500:  # 404, 410, прочие 4xx и страница-заглушка вместо файла: ограничений нет (RFC 9309, 2.3.1.3)
            robots = {"status": "ok", "exists": False, "ai": {"blocked": []}}
        break
    return rules, robots, unavailable


def _redirect_loop(chain):
    """Цикл переадресаций: адрес повторился в цепочке переходов (A -> B -> A). Просто длинная цепочка без повтора это не цикл."""
    return isinstance(chain, (list, tuple)) and len(set(chain)) < len(chain)


def _reorder(order, urls, probe_result):
    """Порядок очереди от order (company_extract.profile_order): только перестановка тех же адресов, иначе прежний."""
    if order is None or len(urls) < 2:
        return urls
    try:
        result = list(order(list(urls), probe_result))
    except Exception:  # noqa: BLE001 - порядок необязателен: сбой оставляет прежний порядок, обход идет дальше
        return urls
    if len(result) != len(urls) or set(result) != set(urls):
        return urls
    return result


def _crawl(probe_result, fetch, hosts, home_host, home, clock, sleep, progress, budget, started, max_pages, detail=False,
           order=None, profile=False, exclude=((), ()), dates=False):
    rules, robots, unavailable = read_robots(fetch, home.split("://")[0], home_host)
    if unavailable:
        # RFC 9309, 2.3.1.4: robots.txt недоступен (5xx, сбой соединения): сайт считается закрытым для обхода
        return _no_data("robots.txt сайта недоступен (ошибка сервера или сбой), по правилам роботов страницы не проверялись", "robots")
    delay = rules.delay()
    pause = max(PAUSE, delay)
    slow_site = delay > MAX_DELAY  # сайт просит редких запросов: обходить страницы нельзя, проверяем только главную

    sitemap = probe_result.get("sitemap") if isinstance(probe_result.get("sitemap"), dict) else {}
    known = [home]
    sitemap_list, sitemap_info = [], {}
    if sitemap.get("status") == "ok" and sitemap.get("exists") and sitemap.get("url"):
        lastmod = {} if dates else None
        others = (probe_result.get("robots") or {}).get("sitemaps") or () if dates else ()
        sitemap_list = _sitemap_urls(fetch, sitemap["url"], hosts, home_host, sitemap_info, lastmod, others,
                                     lambda: dates and clock() - started >= budget / 2)
        known = list(dict.fromkeys([home, *sitemap_list]))
        if dates:
            probe_result = {**probe_result, "lastmod": lastmod}
    # что объявлено в карте: только по полностью прочитанной карте можно сказать «страницы в карте нет»
    listed = {_page_key(u) for u in sitemap_list} if sitemap_list and sitemap_info.get("complete") else None
    robots_maps = (probe_result.get("robots") or {}).get("sitemaps") or ()
    if listed is not None and not dates and any(not _same_map(x, sitemap["url"]) for x in robots_maps):
        listed = None  # карт несколько, а читается только первая
    entries = sitemap.get("entries") if isinstance(sitemap.get("entries"), int) else 0
    known = _reorder(order, known, probe_result)
    captures, captured_chars, reordered = [], 0, False
    queued = set(known)
    pages, skipped_robots, errors_in_row, stop, attempts = [], 0, 0, None, 0
    files, dropped = 0, 0  # свои адреса с файлом вместо страницы (RSS, PDF); ссылки, не взятые из-за предела списка
    excluded, exclude_rules = 0, exclude[0]
    closed = []  # закрытые robots.txt адреса
    room = MAX_DATED_URLS if dates else max(MAX_SITEMAP_URLS, max_pages)  # сколько адресов держим в списке
    i = 0
    while i < len(known) and len(pages) < max_pages:
        if attempts >= max_pages * MAX_ATTEMPTS_FACTOR:
            stop = "cap"
            break
        if slow_site and pages:
            stop = "delay"
            break
        if clock() - started >= budget:
            stop = "budget"
            break
        url = known[i]
        i += 1
        if not rules.allowed(_target(url)):
            skipped_robots += 1
            closed.append(url)
            if dates and len(closed) >= MAX_SITEMAP_URLS:
                stop = "cap"  # дальше одна проверка правил robots.txt заняла бы весь срок
                break
            continue
        if exclude_rules and i > 1 and any(_match(rule, canon(_target(url))) for rule in exclude_rules):
            excluded += 1  # путь исключен по заданию: не запрашивается и не расходует предел страниц (главная не исключается)
            continue
        if attempts:
            sleep(pause)
        attempts += 1
        try:
            response = fetch(url, PAGE_LIMIT)
        except ProbeError as error:
            if error.code not in OFFSITE_ERRORS:
                errors_in_row += 1
            entry = {"url": url, "status": None, "error": error.code, "response_class": "error"}
            if error.code == "too_many_redirects" and _redirect_loop(getattr(error, "chain", None)):
                entry["loop"] = True  # цикл переадресаций, а не просто длинная цепочка: отдельная находка плана
            pages.append(entry)
            if errors_in_row >= MAX_ERRORS_IN_ROW:
                stop = "errors"
                break
            continue
        if response.status in (403, 429) and len(pages) >= 1:
            pages.append({"url": url, "status": response.status, "error": "limited",
                          "response_class": "rate_limited" if response.status == 429 else "blocked"})
            stop = "limited"
            break
        if response.status >= 500 or response.status == 408:
            errors_in_row += 1  # перегруженный сайт: серия 5xx останавливает обход, как серия сбоев соединения
        else:
            errors_in_row = 0
        kind = (response.header("content-type") or [""])[0].lower()
        if response.status < 400 and kind and "html" not in kind:
            files += 1
            continue  # не страница (файл по адресу без расширения): не считаем
        if response.url != url and not rules.allowed(_target(response.url)):
            closed.append(url)
            skipped_robots += 1  # редирект внутри сайта привел на закрытый robots.txt адрес: страница не используется
            continue
        page = parse_page(response.url, response)
        if listed is not None:
            page["in_sitemap"] = _page_key(url) in listed or _page_key(response.url) in listed
        if profile and response.status < 400 and captured_chars < MAX_CAPTURE_RUN:
            item = page_capture.capture(response.url, response.status, response.text)
            item["cut"] = item["cut"] or response.truncated  # последняя строка могла прочитаться не до конца
            captured_chars += page_capture.size(item)  # весь захват: блоки, заголовки, меню, мета, JSON-LD
            captures.append(item)
        links = page.pop("links")
        link_base = page.pop("links_base")
        try:
            link_base = urllib.parse.urljoin(response.url, link_base) if link_base else response.url
        except ValueError:
            link_base = response.url
        unread = page.pop("links_unread")
        partial = bool(unread)
        if partial and response.status < 400:
            dropped += 1  # страница прочитана не вся (обрез по PAGE_LIMIT) или ссылок больше предела: часть ссылок не видна
        anchors = page.pop("anchors")
        targets, cut, target_anchors = [], set(), {}
        if response.status < 400 and (detail or dates or len(known) < room):
            seen_targets = set()
            for href in links:
                n = normalize(link_base, href, hosts, home_host, cut=cut)
                if n and n not in seen_targets:
                    seen_targets.add(n)
                    targets.append(n)
                    if anchors.get(href):
                        target_anchors[n] = anchors[href]
            dropped += len(cut)  # свои адреса за пределами глубины или числа параметров: не проверены
        if detail:
            page["links"] = targets[:MAX_DETAIL_LINKS]
            page["anchors"] = {n: target_anchors[n] for n in targets[:MAX_DETAIL_LINKS] if n in target_anchors}
            # часть ссылок не прочитана (страница обрезана, ссылок больше предела или адреса глубже предела): отсутствие
            # внутренних ссылок на такой странице утверждать нельзя
            page["links_hidden"] = bool(cut) or partial
            # своих ссылок не видно (индекс страниц, Issue #624): глубже предела пути и часть страницы или ссылок за
            # пределом чтения; ссылки с запросом это варианты страниц, индекс их не берет
            page["links_lost"] = (sum(1 for c in cut if "?" not in c) + (unread if response.status < 400 else 0)
                                  + max(0, len(targets) - MAX_DETAIL_LINKS))
            page["redirects"] = len(response.chain)
            if response.url != url:
                page["requested"] = url
        pages.append(page)
        if errors_in_row >= MAX_ERRORS_IN_ROW:
            stop = "errors"
            break
        if len(known) < room and response.status < 400:
            for n in targets:
                if n not in queued:
                    queued.add(n)
                    known.append(n)
        elif response.status < 400:
            dropped += sum(1 for n in targets if n not in queued)  # список адресов полон: эти ссылки не проверены
        if order is not None and not reordered and response.status < 400:
            # ссылки первой прочитанной страницы (обычно главной) с адресами о компании, ценах и т. д.; раньше нее
            # могла быть запись сбоя соединения, поэтому признак, а не len(pages) == 1
            reordered = True
            if i < len(known):
                known[i:] = _reorder(order, known[i:], probe_result)
        if progress is not None and (len(pages) == 1 or len(pages) % 5 == 0):
            progress(len(pages), min(max(len(known) - skipped_robots - excluded, len(pages)), max_pages))
    if stop is None and i < len(known) and len(pages) >= max_pages:
        stop = "cap"
    found = max(len(known) - skipped_robots - excluded, entries, len(pages))
    variants = None
    if detail and pages and stop in (None, "cap") and clock() - started < budget:
        variants = _variants(fetch, pages, hosts, home_host, rules, pause, sleep)
    if progress is not None:
        progress(len(pages), min(found, max_pages) if stop in (None, "cap") else len(pages))
    result = {"status": "ok" if pages else "no_data", "reason": None if pages else ("robots.txt сайта закрывает страницы от робота, они не проверялись" if skipped_robots
                                                  else "страницы не открылись"),
              "pages": pages, "found": found, "stop": stop, "robots": robots, "links_lost": bool(dropped),
              "skipped_by_robots": skipped_robots, "excluded": excluded, "exclude_paths": exclude[1]}
    if dates:
        lastmod, listed = probe_result.get("lastmod") or {}, set(sitemap_list)
        result["lastmod"] = lastmod
        result["unread"] = [(u, lastmod.get(u) if u in listed else False) for u in [*known[i:], *closed]]
        result["sitemap_complete"] = bool(sitemap_info.get("complete")) and bool(sitemap_list)
        result["sitemap_lost"] = sitemap_info.get("complete") is False  # карта есть, но прочитана не вся
    if profile:
        result["captures"] = captures
    if detail:
        result["sitemap_urls"] = sitemap_list
        result["sitemap_complete"] = bool(sitemap_info.get("complete")) and bool(sitemap_list)
        # карты нет: none; прочитана вся: complete; есть, но прочитана не вся или с ошибкой: partial
        no_map = not sitemap_info and sitemap.get("status") == "ok" and not sitemap.get("exists")
        result["sitemap_state"] = ("none" if no_map else "complete" if sitemap_info.get("complete") else "partial")
        result["files"], result["links_dropped"] = files, dropped
        result["variants"] = variants
    return result


def _host_of(url):
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _toggle_slash(url):
    """Тот же адрес со слешем в конце и без него. None: у адреса есть запрос или это файл, вариант не строится."""
    parts = urllib.parse.urlsplit(url)
    if parts.query or parts.path in ("", "/"):
        return None
    last = parts.path.rsplit("/", 1)[-1]
    if "." in last:
        return None
    path = parts.path[:-1] if parts.path.endswith("/") else parts.path + "/"
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def _page_key(u):
    parts = urllib.parse.urlsplit(u)
    host = (parts.hostname or "").lower()
    return (host[4:] if host.startswith("www.") else host, parts.path.rstrip("/"), parts.query)


def _same_map(line, url):
    """Строка Sitemap из robots.txt это та же карта. Неразобранный адрес: чужая карта, а не сбой обхода."""
    try:
        return _page_key(line) == _page_key(url)
    except ValueError:
        return False


def _same_page(a, b):
    """Адреса одной страницы с точностью до схемы, www и слеша в конце."""
    return _page_key(a) == _page_key(b)


def _variants(fetch, pages, hosts, home_host, rules, pause, sleep):
    """Дубли одной страницы под разными адресами (план оптимизации, Issue 364): главная с другим www и до трех внутренних
    страниц со слешем в конце и без. Не больше MAX_VARIANT_REQUESTS запросов через тот же fetch (тот же сайт, та же пауза,
    robots.txt соблюдается). Сбой запроса это «нет данных» по этой проверке, а не «дубля нет»."""
    out = {"host": {"status": "no_data", "reason": "вариант адреса не проверялся"},
           "slash": {"status": "no_data", "reason": "страниц для проверки нет", "checked": 0, "duplicates": []}}
    sent = 0
    home = pages[0]
    scheme = (home.get("url") or "https://").split("://")[0]
    alt_hosts = sorted(h for h in hosts if h != home_host)
    if alt_hosts and isinstance(home.get("status"), int) and home["status"] < 400:
        alt_url = "%s://%s/" % (scheme, alt_hosts[0])
        sent += 1
        sleep(pause)  # пауза и Crawl-delay действуют и перед первым запросом варианта (приемка «сломай»)
        try:
            r = fetch(alt_url, PAGE_LIMIT)
            final_host = _host_of(r.url)
            if r.status >= 500 or r.status in (403, 429):
                out["host"] = {"status": "no_data", "reason": "вариант адреса ответил кодом %d" % r.status}
            elif r.status >= 400:
                out["host"] = {"status": "ok", "duplicate": False, "alt_url": alt_url}  # вариант не открывается: дубля нет
            elif final_host == home_host:
                out["host"] = {"status": "ok", "duplicate": False, "alt_url": alt_url}
            else:
                canonical = parse_page(r.url, r)["canonical"] or ""
                to_main = bool(canonical) and _host_of(urllib.parse.urljoin(r.url, canonical)) == home_host
                out["host"] = {"status": "ok", "duplicate": not to_main, "alt_url": alt_url, "canonical_to_main": to_main}
        except ProbeError as error:
            out["host"] = {"status": "no_data", "reason": "вариант адреса не открылся (%s)" % error.code}
    else:
        out["host"] = {"status": "no_data", "reason": "главная не открылась или варианта адреса нет"}
    candidates = []
    for p in pages[1:]:
        if len(candidates) >= MAX_VARIANT_REQUESTS - 1:
            break
        if not isinstance(p.get("status"), int) or p["status"] != 200 or p.get("noindex") or p.get("requested"):
            continue
        if _host_of(p["url"]) != home_host:
            continue
        alt = _toggle_slash(p["url"])
        if alt and rules.allowed(_target(alt)):
            candidates.append((p["url"], alt))
    checked, duplicates = 0, []
    for url, alt in candidates:
        if sent >= MAX_VARIANT_REQUESTS:
            break
        sleep(pause)
        sent += 1
        try:
            r = fetch(alt, PAGE_LIMIT)
        except ProbeError:
            continue
        if r.status >= 500 or r.status in (403, 429):
            continue
        checked += 1
        if r.status >= 400 or r.url != alt:
            continue  # вариант не открывается или переадресует (на основную страницу): дубля нет
        if r.status == 200:
            canonical = parse_page(r.url, r)["canonical"] or ""
            if canonical and _same_page(urllib.parse.urljoin(r.url, canonical), url):
                continue  # вариант указывает основную страницу каноническим адресом
            duplicates.append(url)
    if checked:
        out["slash"] = {"status": "ok", "checked": checked, "duplicates": duplicates}
    elif candidates:
        out["slash"] = {"status": "no_data", "reason": "варианты адресов не открылись", "checked": 0, "duplicates": []}
    return out
