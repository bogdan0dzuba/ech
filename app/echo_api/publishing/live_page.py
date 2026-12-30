"""Живая проверка адреса статьи (Issue #589, Г2; решение 131, docs/SITE-REPO.md, раздел 6).

Нужна каналу «репозиторий сайта» (после слияния PR) и ручной публикации. Запрос идет через `site_probe.Fetcher`
(защита от SSRF, пределы размера и времени) и только на хост адреса статьи. Итог:
- ok: ответ 200 на адрес статьи (переход только на тот же путь со слешем или без), canonical, если есть, равен адресу,
  `<title>` или `<h1>` содержит заголовок статьи, и в тексте страницы есть фрагмент тела (начало первого абзаца статьи не
  короче 40 знаков; если такого абзаца нет, см. `fragment_of`);
- not_found: 404 или 410 (страницы нет);
- not_ready: иной ответ или сбой сети: «нет данных», а не «страницы нет»;
- mismatch: 200, но canonical, заголовок или фрагмент тела не сходятся (чужая страница, пустое тело, ответ 200 на любой путь).
Без title проверка отвечает только «есть ли страница» (ok или not_found): так шаг «адрес свободен» перед первым PR.
"""
import html.parser
import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

from echo_api import site_probe

OK, NOT_FOUND, NOT_READY, MISMATCH = "ok", "not_found", "not_ready", "mismatch"
LIMIT = 2 * 1024 * 1024
MIN_FRAGMENT = 40
MAX_FRAGMENT = 200
ESCAPED_TAG = re.compile(r"</?([a-z][a-z0-9-]*)(?:\s[^<>]*|/?)>", re.I)
_ROBOT = re.compile(r"[a-z][a-z0-9_-]*")  # имя робота перед двоеточием в X-Robots-Tag
BLOCK_TAGS = frozenset(("p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "ul", "ol", "div",
                        "section", "article", "blockquote"))


def norm_text(value: str) -> str:
    """Регистр, пробелы, ё и неразрывные пробелы не важны; кавычки-«елочки», типографские и обычные кавычки и
    апострофы равны; тире и два-три дефиса подряд равны дефису (типограф сборщика сайта, например smartypants Astro,
    меняет `'` на `’` и `--` на `–`: хвост Н2 приемки PR 919)."""
    value = unicodedata.normalize("NFKC", value or "").casefold().replace("ё", "е")
    value = re.sub(r"[«»“”„‟\"'‘’‚‛′″]", '"', value)
    value = re.sub(r"[‐‑‒–—―−]", "-", value)
    value = re.sub(r"-{2,3}", "-", value)
    return " ".join(value.split())


def escaped_fragment(data: str, fragment: str) -> bool:
    """Ищет фрагмент статьи внутри показанного текстом блока HTML."""
    if not fragment or "<" not in data:
        return False
    parts, intervals, opened = [], [], {}
    size = 0
    last = 0
    previous_block = False

    def append(value):
        nonlocal size
        value = norm_text(value)
        if value:
            size += len(value) + bool(parts)
            parts.append(value)

    for match in ESCAPED_TAG.finditer(data):
        between = data[last:match.start()]
        append(between)
        tag = match.group(1).lower()
        closing = data[match.start() + 1] == "/"
        if tag in BLOCK_TAGS:
            stack = opened.setdefault(tag, [])
            if closing:
                if stack:
                    start = stack.pop()
                    if start is not None:
                        intervals.append((start, size))
            elif not match.group().endswith("/>"):
                line_tail = between.rsplit("\n", 1)
                at_start = (not line_tail[-1].strip()
                            and (len(line_tail) > 1 or previous_block or last == 0))
                stack.append(size if at_start else None)
        previous_block = tag in BLOCK_TAGS
        last = match.end()
    append(data[last:])
    if not intervals:
        return False
    plain = " ".join(parts)
    pos = plain.find(fragment)
    latest = -1
    # Концы блоков идут в порядке чтения, поэтому каждое совпадение проверяется один раз.
    for start, end in intervals:
        while pos >= 0 and pos + len(fragment) <= end:
            latest = pos
            pos = plain.find(fragment, pos + 1)
        if latest >= start:
            return True
    return False


def fragment_of(article_html: str) -> str:
    """Нормализованный текст первого абзаца статьи не короче MIN_FRAGMENT знаков, до MAX_FRAGMENT знаков. Короткие абзацы
    перед ним пропускаются, а не склеиваются с ним: между абзацами может стоять список, подзаголовок или таблица, и
    такой склейки на странице нет (Issue #1244). Склейка первых абзацев только когда длинного абзаца нет совсем; пусто,
    если и в ней текста меньше."""
    parser = _Text(paragraphs=True)
    try:
        parser.feed(article_html or "")
        parser.close()
    except (ValueError, AssertionError):
        return ""
    paragraphs = [norm_text(para) for para in parser.paragraphs]
    text = next((para for para in paragraphs if len(para) >= MIN_FRAGMENT), "")
    if not text:
        for para in paragraphs:
            text = (text + " " + para).strip()
            if len(text) >= MIN_FRAGMENT:
                break
    if len(text) < MIN_FRAGMENT:
        return ""
    return text[:MAX_FRAGMENT].rsplit(" ", 1)[0] if len(text) > MAX_FRAGMENT else text


class _Text(html.parser.HTMLParser):
    """Текст страницы, <title>, первые <h1>, canonical. Скрипты и стили пропускаются."""

    SKIP = {"script", "style", "noscript", "template"}
    BLOCK = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "td", "th", "tr", "table",
             "section", "article", "header", "footer", "main", "blockquote", "pre", "hr"}

    def __init__(self, paragraphs: bool = False, fragment: str = ""):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.h1 = []
        self.canonical = None
        self.head_title = None  # первый <title>: следующие бывают у картинок SVG
        self.description = None  # первый <meta name="description"> (сверка правки страницы, Issue #1359)
        self.base = None  # <base href>: от него считаются относительные ссылки страницы
        self.hrefs: list[str] = []  # адреса <a>, по которым поиск может пройти (без nofollow)
        self.robots: list[str] = []  # <meta name="robots"> и "googlebot"
        self.chunks = []
        self.paragraphs = []
        self._para = None
        self._want_paragraphs = paragraphs
        self._skip = 0
        self._in_title = False
        self._in_h1 = False
        self._code_depth = 0
        self.fragment = fragment
        self.escaped_article = False

    def handle_starttag(self, tag, attrs):
        data = {k.lower(): (v or "") for k, v in attrs}
        if tag in ("code", "pre"):
            self._code_depth += 1
        if tag in self.BLOCK:
            self._gap()
        if tag in self.SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "h1":
            self._in_h1 = True
            self.h1.append("")
        elif tag == "link" and "canonical" in data.get("rel", "").lower().split() and self.canonical is None:
            self.canonical = data.get("href", "")
        elif tag == "meta" and data.get("name", "").strip().lower() == "description" and self.description is None:
            self.description = data.get("content", "")
        elif tag == "meta" and data.get("name", "").strip().lower() in ("robots", "googlebot"):
            self.robots.append(data.get("content", ""))
        elif tag == "base" and self.base is None:
            self.base = data.get("href", "")
        elif tag == "a" and not self._skip and data.get("href") and "nofollow" not in data.get("rel", "").lower().split():
            self.hrefs.append(data["href"])
        elif tag == "p" and self._want_paragraphs:
            self._para = ""
        elif tag == "br" and self._para is not None:
            self._para += " "  # на странице между строками пробел (br в BLOCK): иначе ложное расхождение фрагмента

    def handle_endtag(self, tag):
        if tag in ("code", "pre") and self._code_depth:
            self._code_depth -= 1
        if tag in self.BLOCK:
            self._gap()
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
            if self.head_title is None:
                self.head_title = self.title
        elif tag == "h1":
            self._in_h1 = False
        elif tag == "p" and self._para is not None:
            if self._para.strip():
                self.paragraphs.append(self._para.strip())
            self._para = None

    def _gap(self):
        """Граница блока или <br>: слова по ее сторонам не склеиваются, в том числе внутри <h1>."""
        self.chunks.append(" ")
        if self._in_h1 and not self._skip:
            self.h1[-1] += " "

    def handle_data(self, data):
        if self._skip:
            return
        if not self._code_depth and not self.escaped_article:
            self.escaped_article = escaped_fragment(data, self.fragment)
        if self._in_title:
            self.title += data
        if self._in_h1 and self.h1:
            self.h1[-1] += data
        if self._para is not None:
            self._para += data
        self.chunks.append(data)


def _same_page(a: str, b: str) -> bool:
    try:
        pa, pb = urlsplit(a or ""), urlsplit(b or "")
    except ValueError:  # битый адрес в canonical
        return False
    return (pa.scheme == pb.scheme == "https" and (pa.hostname or "").lower() == (pb.hostname or "").lower()
            and pa.path.rstrip("/") == pb.path.rstrip("/"))


def _get(url: str, fetcher_factory=None):
    """(итог, ответ): ответ 200 по адресу статьи без ухода на другую страницу или причина, почему его нет."""
    host = (urlsplit(url or "").hostname or "").lower()
    if urlsplit(url or "").scheme != "https" or not host:
        return NOT_READY, None
    factory = fetcher_factory or (lambda hosts: site_probe.Fetcher(allowed_hosts=hosts))
    try:
        response = factory({host}).get(url, LIMIT)
    except site_probe.ProbeError:
        return NOT_READY, None
    except Exception:  # noqa: BLE001 - любой сбой проверки это «нет данных»
        return NOT_READY, None
    if response.status in (404, 410):
        return NOT_FOUND, None
    if response.status != 200:
        return NOT_READY, None
    if not _same_page(response.url, url):
        return MISMATCH, None  # переход увел на другую страницу (например, главную)
    return OK, response


@dataclass(frozen=True)
class Head:
    """Что видит поиск на странице: итог (ok, not_found, not_ready, mismatch), `<title>`, описание (None: его нет),
    а для внутренних ссылок (этап 2) первый `<h1>`, текст, запреты роботам и страницы, на которые она ссылается."""
    state: str
    title: str = ""
    description: str | None = None
    h1: str = field(default="", compare=False)
    text: str = field(default="", compare=False)  # нормализованный (norm_text)
    robots: frozenset[str] = field(default=frozenset(), compare=False)  # noindex, nofollow, none и прочее
    links: frozenset[str] = field(default=frozenset(), compare=False)  # page_links.page_id без nofollow


def head(url: str, *, fetcher_factory=None) -> Head:
    """`<title>` и описание живой страницы для правки заголовка (Issue #1359). Чужой canonical это mismatch."""
    state, response = _get(url, fetcher_factory)
    if state != OK:
        return Head(state)
    parser = _Text()
    try:
        parser.feed(response.text)
        parser.close()
    except (ValueError, AssertionError):
        return Head(MISMATCH)
    if parser.canonical is not None and not _same_page(parser.canonical, url):
        return Head(MISMATCH)
    try:
        base = urljoin(url, parser.base) if parser.base else url
    except ValueError:
        base = url
    rules = parser.robots + [value for name, value in getattr(response, "headers", None) or ()
                             if name.lower() == "x-robots-tag"]
    return Head(OK, (parser.head_title or "").strip(), parser.description,
                h1=" ".join(parser.h1[0].split()) if parser.h1 else "", text=norm_text("".join(parser.chunks)),
                robots=frozenset(rule for one in rules for rule in _rules(one)),
                links=frozenset(_targets(base, parser.hrefs)))


def moved(url: str, target: str | None, *, fetcher_factory=None) -> str:
    """Что отдает адрес убранной страницы (Issue #1359, этап 3). target: куда должна вести переадресация, None: страницы
    быть не должно. ok, still_there (страница прежняя), soft_redirect (переадресация самой страницей, а не сервером),
    not_permanent (302, 307), wrong_target, not_found (ждали переадресацию), not_ready (сайт не ответил)."""
    host = (urlsplit(url or "").hostname or "").lower()
    factory = fetcher_factory or (lambda hosts: site_probe.Fetcher(allowed_hosts=hosts))
    try:
        response = factory({host}).get(url, LIMIT, follow=False)
    except Exception:  # noqa: BLE001 - любой сбой проверки это «нет данных»
        return NOT_READY
    if response.status in (404, 410):
        return NOT_FOUND if target is not None else OK
    if response.status in site_probe.REDIRECT_CODES:
        location = next((v for k, v in response.headers if k.lower() == "location"), "")
        try:  # http.client читает заголовки как latin-1
            location = location.encode("latin-1").decode("utf-8")
        except UnicodeError:
            pass
        from .page_links import page_id

        if target is None or page_id(urljoin(url, location.strip())) != page_id(target):
            return "wrong_target"
        return OK if response.status in (301, 308) else "not_permanent"
    if response.status != 200:
        return NOT_READY
    return "soft_redirect" if re.search(r"<meta[^<>]+http-equiv=.?refresh", response.text, re.I) else "still_there"


def _rules(value: str):
    """Запреты из robots для всех роботов и googlebot. `max-image-preview:none` это не запрет, `yandex: noindex` в
    заголовке ответа относится не к Google."""
    ours = True
    for part in value.lower().split(","):
        name, colon, rule = (x.strip() for x in part.partition(":"))
        if colon and (name.startswith("max-") or name == "unavailable_after"):
            continue
        if colon and not _ROBOT.fullmatch(name):
            continue  # время внутри даты: «25 jun 2030 15:00:00 gmt»
        if colon:
            ours = name == "googlebot"
        if ours and (rule if colon else name):
            yield rule if colon else name


def _targets(base: str, hrefs: list[str]):
    from .page_links import page_id  # page_links тянет разборщик markdown, публикатору он здесь не нужен

    for href in hrefs:
        try:
            found = page_id(urljoin(base, href.strip()))
        except ValueError:
            continue
        if found:
            yield found


def check(url: str, title: str = "", fragment: str = "", *, fetcher_factory=None) -> str:
    """Итог одной проверки. fetcher_factory(allowed_hosts) нужен тестам (поддельный сайт)."""
    state, response = _get(url, fetcher_factory)
    if state != OK:
        return state
    if not title:
        return OK
    parser = _Text(fragment=fragment)
    try:
        parser.feed(response.text)
        parser.close()
    except (ValueError, AssertionError):
        return MISMATCH
    if parser.canonical is not None and not _same_page(parser.canonical, url):
        return MISMATCH
    want = norm_text(title)
    if not want or not (want in norm_text(parser.title) or any(want in norm_text(h) for h in parser.h1)):
        return MISMATCH
    if fragment and fragment not in norm_text("".join(parser.chunks)):
        return MISMATCH
    if parser.escaped_article:
        return MISMATCH
    return OK
