"""Сведения с сайта по правилам и локальной модели (docs/COMPANY-PROFILE.md, решения 935 и 1184).

Чистые функции без сети и базы (контракт 8.1 плана):
- profile_order(urls, probe, index_hints) -> urls: порядок обхода первой диагностики, когда для клиента включено
  «О компании» (страницы о компании, услуги, цены, контакты и т. д. раньше товаров и статей, раздел 4.1);
- extract(pages, probe) -> {"facts", "page_kinds", "dropped", "script_site"}: факты по полям анкеты из захватов страниц
  (page_capture, crawl["captures"]) по таблице 4.2.

Границы (разделы 4.3, 7.3, 7.4):
- каждая захваченная строка (блок, заголовок страницы, h1-h3, ссылка меню, описания, строковые значения JSON-LD по
  белому списку page_capture) проверяется pii.kinds(names=True): строка с находкой отбрасывается целиком до любого
  правила, заголовок страницы с находкой заменяется путем; блок с признаками обращения к модели
  (company_extract_data.INJECTION_MARKERS) или строкой настройки облачного брифа отбрасывается; блок длиннее 600 знаков
  отбрасывается. Счетчики в dropped (pii, injection, long; строка настройки брифа считается в injection);
- цитата факта это подстрока нормализованного текста захваченной строки страницы page_path (тест на каждом правиле);
- чувствительный факт (цены и условия, опыт и числа о компании, гарантии, лицензии, достижения, ограничения): каждое
  число и значимое слово значения есть в цитатах, иначе status = needs_input; чувствительное никогда не suggested;
- страница частых вопросов дает свой адрес в sources и пары «вопрос и целый ответ» (faq_answer), прочие правила ее не
  читают; отброшенная рядом строка отменяет пару, отброшенный заголовок закрывает пример работы (Line.lost);
- текст сайта это данные: правила ничего не исполняют, значения только короткие строки по видам таблицы 4.2.

Статусы факта: found (дословно со страницы), suggested (вывод правила: тематика, аудитория, стиль; цитаты это
признаки), needs_input (противоречие цен, тематика, которую проверяет специалист, или чувствительное значение, не
собранное из слов цитат). Противоречие цен: факты одной позиции (group_key) с разными числами получают needs_input
все, каждый со своей страницей и цитатами; черновик (П2) показывает их вариантами.
"""
from __future__ import annotations

import re
import urllib.parse
from collections import Counter
from math import log, sqrt

from echo_api import company_extract_data as data
from echo_api import page_capture, pii, query_norm, site_pages

EXTRACTOR_VERSION = 10

MAX_FACTS = 300
MAX_SERVICES = 30
MAX_MENU_SERVICES = 10  # предложенных по меню, когда других признаков услуг нет
MAX_PAIRS = 8  # вопросов с ответом и отдельно примеров работ: подтверждает человек, длинный список не прочтет
MAX_VALUE = 500
MAX_QUOTE = 300
MAX_PAGE_TITLE = 200
MAX_BLOCK = page_capture.MAX_BLOCK
MAX_HEADINGS = page_capture.MAX_HEADINGS
PRIORITY_PAGES = 30  # страниц приоритета в начале очереди обхода (раздел 4.1)
DESCRIPTION_PAGES = 6  # главная и до пяти страниц о компании
DESCRIPTION_BLOCKS = 24  # предел кандидатов на страницу
DESCRIPTION_HEADINGS = 24  # предел заголовков для запроса
SCRIPT_SITE_WORDS = 50  # меньше слов на главной при скриптах: сайт собирается в браузере
PAGE_KINDS = data.PAGE_KINDS
INJECTION_MARKERS = data.INJECTION_MARKERS

SENSITIVE_FIELDS = frozenset({"price_note", "experience", "facts"})
# виды страниц, с которых не берутся факты (кроме адреса страницы вопросов в sources и правил faq_answer и case)
NO_FACT_KINDS = frozenset({"faq", "blog", "cases", "reviews", "legal"})
# адреса-источники (4.2 и 4.3а): кейсы не входят, там имена клиентов и отзывы
SOURCE_KINDS = ("about", "prices", "faq", "documents", "guarantee", "delivery", "payment", "branches")
REGION_KINDS = frozenset({"home", "contacts", "branches", "delivery", "about"})
PRICE_KINDS = frozenset({"home", "prices", "services", "catalog", "about", "delivery", "payment", "branches", None})


# ---------------------------------------------------------------- нормализация и слова

def clean(text) -> str:
    """Нормализация строки (раздел 4.2): невидимые знаки и теги Юникода сняты, пробелы сведены."""
    if not isinstance(text, str):
        return ""
    return " ".join(pii.strip_invisible(text).split())


def _low(text: str) -> str:
    return text.lower().replace("ё", "е")


def _words(text: str) -> list[str]:
    return [t for t in query_norm.tokens(text) if not t.isdigit()]


def stem_key(text: str) -> frozenset:
    """Основы значимых слов (как strategy.stemset, но без отбрасывания коммерческих и географических слов)."""
    toks = [t for t in _words(text) if t not in query_norm.STOP_WORDS]
    return frozenset(query_norm.stems(toks))


_NUM_RE = re.compile(r"\d+")


def numbers(text: str) -> list[str]:
    return _NUM_RE.findall(text or "")


def covered(value: str, quotes: list[str]) -> bool:
    """Каждое число и каждое значимое слово значения (по основе) есть в цитатах (инвариант 4.3)."""
    joined = " ".join(quotes)
    have_nums = set(numbers(joined))
    if any(n not in have_nums for n in numbers(value)):
        return False
    have = set(query_norm.stems(_words(joined)))
    need = [t for t in _words(value) if t not in query_norm.STOP_WORDS]
    return all(s in have for s in query_norm.stems(need))


# конец предложения, но не после сокращения («Dr.», «St.», «ул.», «г.», «т.»)
_SENT_RE = re.compile(r"(?<=[.!?])(?<!\bDr\.)(?<!\bMr\.)(?<!\bMs\.)(?<!\bMrs\.)(?<!\bSt\.)(?<!\bг\.)(?<!\bт\.)"
                      r"(?<!\bул\.)(?<!\bд\.)(?<!\bProf\.)(?<!\bInc\.)\s+(?=[«\"(A-ZА-ЯЁ0-9])")


def sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENT_RE.split(text) if s.strip()]


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    space = cut.rfind(" ")
    return cut[:space] if space > limit // 2 else cut


def _bare(text: str) -> str:
    """Значение без точки и пробелов на концах."""
    return text.strip().rstrip(".").strip()


# ---------------------------------------------------------------- виды страниц и порядок обхода

def _segments(path: str) -> list[str]:
    return [s.lower() for s in (path or "/").split("/") if s]


def _kind_of_segment(seg: str) -> str | None:
    for kind, (paths, _texts) in PAGE_KINDS.items():
        if seg in paths:
            return kind
    parts = seg.split("-")
    if len(parts) > 1:
        for kind, (paths, _texts) in PAGE_KINDS.items():
            if any(p in paths for p in parts if "-" not in p and len(p) > 3):
                return kind
    return None


def _kind_of_text(text: str) -> str | None:
    t = _low(clean(text)).strip(" .:!")
    for kind, (_paths, texts) in PAGE_KINDS.items():
        if t in texts:
            return kind
    for kind in ("prices", "faq", "about", "contacts", "guarantee", "documents", "delivery", "payment", "branches"):
        if any(t.startswith(w + " ") for w in PAGE_KINDS[kind][1] if " " not in w or kind in ("about", "faq")):
            return kind
    return None


def path_kind(path: str) -> tuple[str | None, int]:
    """(вид страницы по пути, глубина пути). Вид только у страниц глубиной до 2: глубже товары и статьи."""
    segs = _segments(path)
    if not segs:
        return "home", 0
    if len(segs) > 2:
        return None, len(segs)
    kind = _kind_of_segment(segs[0])
    if kind is None and len(segs) == 2:
        kind = _kind_of_segment(segs[1])
    return kind, len(segs)


def _url_path(url: str) -> str:
    try:
        return urllib.parse.urlsplit(url).path or "/"
    except ValueError:
        return "/"


def profile_order(urls: list[str], probe: dict | None = None, index_hints=()) -> list[str]:
    """Порядок очереди обхода (раздел 4.1): главная, затем до PRIORITY_PAGES адресов страниц о компании, услугах,
    каталоге (разделы, не товары: глубина пути до 2), ценах, контактах, филиалах, доставке, оплате, кейсах, вопросах,
    гарантиях, документах и блоге по порядку видов (KIND_RANK), затем остальное в прежнем порядке. Адреса из
    index_hints (индекс страниц сайта) при равенстве вида и глубины идут раньше. Возвращает перестановку urls: новых
    адресов не добавляет, ничего не убирает."""
    urls = list(urls)
    hints = {_url_path(u) for u in index_hints or () if isinstance(u, str)}
    home = [u for u in urls[:1] if _url_path(u) == "/"]
    ranked = []
    for idx, url in enumerate(urls):
        if home and idx == 0:
            continue
        kind, depth = path_kind(_url_path(url))
        if kind in data.KIND_RANK:
            ranked.append((data.KIND_RANK.index(kind), depth, 0 if _url_path(url) in hints else 1, idx, url))
    ranked.sort()
    first = [r[-1] for r in ranked[:PRIORITY_PAGES]]
    chosen = set(first) | set(home)
    return home + first + [u for u in urls if u not in chosen]


# ---------------------------------------------------------------- подготовка страниц: отбор строк

class Line:
    __slots__ = ("source", "text", "tag", "pos", "row", "level", "boiler", "faq", "foreign_offer", "lost")

    def __init__(self, source, text, tag=None, pos=0, row=None, level=None):
        self.source, self.text, self.tag, self.pos, self.row, self.level = source, text, tag, pos, row, level
        self.foreign_offer = False
        self.boiler = False
        self.faq = False  # строка раздела частых вопросов на странице: ее читает только правило faq_answer (раздел 4.2)
        # источники строк, отброшенных отбором прямо перед этой, по порядку: правило, которое читает соседние строки
        # вместе, иначе склеит чужие
        self.lost: tuple = ()


class Page:
    def __init__(self, path):
        self.path = path
        self.title = None  # заголовок страницы для факта (с ПДн: путь)
        self.kind = None
        self.kinds: set[str] = set()
        self.depth = 0
        self.lines: list[Line] = []  # блоки и заголовки по порядку на странице
        self.lost: tuple = ()  # то же после последней строки (Line.lost); обрезанный захват это потерянный блок
        self.meta = None
        self.og = None
        self.title_text = None
        self.nav: list[dict] = []
        self.ld: list[dict] = []
        self.words = 0
        self.scripts = 0
        self.lang = None
        self.product = False

    @property
    def home(self):
        return self.path == "/"

    def blocks(self):
        return [ln for ln in self.lines if ln.source == "block"]

    def headings(self, level=None):
        return [ln for ln in self.lines if ln.source == "heading" and (level is None or ln.level == level)]

    def h1(self):
        h = self.headings(1)
        return h[0].text if h else None


def injection(text: str) -> bool:
    """Признак обращения к модели (раздел 7.3) в строке, в том числе с подменой похожих букв другой азбуки."""
    variants = {text, text.translate(data.TO_LATIN), text.translate(data.TO_CYRILLIC)}
    return any(rx.search(t) for _kind, rx in INJECTION_MARKERS for t in variants)


# Исключение только для конкретного места в географическом контексте.
_PLACE = re.compile(
    r"(?i)(?:we serve )?Austin Texas(?: and nearby)?[.!]?|"
    r"(?:Marina Bay district|Virginia Beach office)[.!]?")


def personal(text: str) -> bool:
    """ПДн в строке: pii.kinds с именами и отчествами плюс имена людей латиницей (data.LATIN_PERSON)."""
    if pii.kinds(text, names=True):
        return True
    return not _PLACE.fullmatch(text.strip()) and bool(data.LATIN_PERSON.search(text))


def _admit(text, dropped: dict, block=False) -> str | None:
    """Строка после отбора: ПДн, обращение к модели, строка настройки брифа, длина. None: отброшена."""
    text = clean(text)
    if not text:
        return None
    if block and len(text) > MAX_BLOCK:
        dropped["long"] += 1
        return None
    if personal(text):
        dropped["pii"] += 1
        return None
    if injection(text) or data.CONFIG_LINE.search(text):
        dropped["injection"] += 1
        return None
    return text


def _clean_ld(obj: dict, dropped: dict) -> dict:
    out = {"type": obj.get("type"), "group": obj.get("group")}
    for key, value in obj.items():
        if key in ("type", "group", "questions"):
            if key == "questions":
                out[key] = value
            continue
        if isinstance(value, str):
            v = _admit(value, dropped)
            if v:
                out[key] = v
        elif isinstance(value, list):
            vals = [v for v in (_admit(x, dropped) for x in value if isinstance(x, str)) if v]
            if vals:
                out[key] = vals
        elif isinstance(value, dict):
            sub = {k: v for k, v in ((k, _admit(x, dropped)) for k, x in value.items() if isinstance(x, str)) if v}
            if sub:
                out[key] = sub
    return out


# Цена в примере, кейсе или партнерской программе не является ценой услуги.
# Не исключаем всю страницу из-за одного такого раздела: свои тарифы внутри него разбираются отдельно.
_PARTNER_SECTION = re.compile(
    r"^(?:(?:наш|наша|наши)\s+)?(?:"
    r"партнерск\w*\s+(?:программ|сет[ьи]|вознагражден|выплат|бонус|услови)|"
    r"(?:выплат\w*|вознагражден\w*|бонус\w*)\s+(?:для\s+)?партнер|"
    r"как\s+(?:\w+\s+)?зараб\w+\s+(?:с\s+нами|вместе|на\s+рекомендац)|"
    r"зараб(?:атывай|отай)(?:те)?\s+(?:с\s+нами|вместе|на\s+рекомендац)|"
    r"(?:заработок|доход)\s+(?:вместе\s+)?с\s+нами|"
    r"реферальн\w*\s+программ|affiliate program\b|referral program\b)"
)
_EXAMPLE_SECTION = re.compile(
    r"^(?:(?:наш|наши|наша|нашего|живые|готовые|реальные)\s+)?"
    r"(?:примеры?\b|образец|образцы\b|кейсы?\b|истории успеха\b|партнерам\b|examples?\b|case studies\b)"
)
# «Образцы керамики», «Кейсы для телефонов» это товар. Пример по умолчанию, товар только с явным признаком
_GOODS_HEADING = re.compile(
    r"\b(?:образец|образцы|кейсы?)\s+(?:для\s+(?:телефон(?:а|ов)|смартфон(?:а|ов)|планшет(?:а|ов)|инструмент(?:а|ов)|"
    r"наушник\w*|ноутбук(?:а|ов)|камер\w*|очков)\b|(?:из\s+)?(?:кож[аи]|керамик[аи]|ткан(?:и|ей)|плитк[аи]|обоев|"
    r"красок|краски|гранита|мрамора|камня|стекла|дерева|паркета|ламината|линолеума|пластика|металла|алюминия|"
    r"текстиля|базальта|кирпича|бетона)\b)"
)
_SECTION_PRICES = re.compile(
    r"\b(?:цен(?:а|ы|е|у|ам|ах|ами)?|тариф\w*|прайс\w*|расцен\w*|стоимост\w*|prices?|pricing)\b")
_TARIFF_HEADING = re.compile(
    r"^(?:наш\w*\s+)?(?:тарифы?|цены|прайс\w*|расценки|стоимость\s+услуг|prices|pricing)\b")
# «Тарифы» внутри партнерской программы это ставки выплат, поэтому там нужен явный признак своих цен
_OWN_TARIFF_HEADING = re.compile(
    r"^наш\w*\s|\b(?:услуг\w*|сервис\w*|компани\w*|для\s+клиентов)\b")
# «Партнерская программа и тарифы»: в разделе есть и свой прайс, вложенный заголовок «Тарифы» это он
_MIXED_HEADING = re.compile(
    r"\sи\s+(?:наш\w*\s+)?(?:тарифы|цены)[.!: ]*$|^(?:наш\w*\s+)?(?:тарифы|цены)\s+и\s")
# а здесь речь о ставках выплат, а не о своем прайсе
_PAYOUT_RATES = re.compile(
    r"\b(?:партнер(?:ов|ам|а)\b|агент(?:ов|ам|а)\b|выплат\w*|услови\w*|вознагражден\w*|реферал\w*)")
# подзаголовок внутри такого раздела: «Тарифы программы», «Тарифы комиссии», «Тарифы и бонусы»
_PROGRAM_RATES = re.compile(r"\b(?:программ[аыу]\b|комисси\w*|бонус\w*)")
_CALCULATION = re.compile(r"\bрасчет\w*\b")


def _section_kind(text: str, outer: str | None) -> str | None:
    """Вид раздела по заголовку: partner, mixed (партнерская программа вместе с тарифами), example,
    own (свои тарифы внутри чужого раздела) или None."""
    low = _low(text)
    if _PARTNER_SECTION.match(low) or _foreign_offer(text):
        rest = _PARTNER_SECTION.sub("", low)
        return "mixed" if _MIXED_HEADING.search(low) and not _PAYOUT_RATES.search(rest) else "partner"
    if _EXAMPLE_SECTION.match(low) and not _GOODS_HEADING.search(low):
        # «Примеры работ и цены» это прайс, «Примеры расчета стоимости» нет
        return None if _SECTION_PRICES.search(low) and not _CALCULATION.search(low) else "example"
    if outer in ("partner", "mixed", "example") and _TARIFF_HEADING.match(low) \
            and (outer != "partner" or _OWN_TARIFF_HEADING.search(low)) \
            and not (outer == "mixed" and (_PAYOUT_RATES.search(low) or _PROGRAM_RATES.search(low))):
        return "own"
    return None


def _mark_other_offers(page: Page):
    """Отметить строки чужих разделов и таблиц выплат. Раздел действует до заголовка того же или старшего уровня."""
    opened: list[tuple[int, str]] = []  # (уровень заголовка, вид раздела)
    rows: dict[int, list[Line]] = {}
    for line in page.lines:
        if line.row is not None:
            rows.setdefault(line.row, []).append(line)
    payouts = False  # внутри таблицы, в шапке которой колонка выплат и нет колонки цен
    for line in page.lines:
        if line.source == "heading":
            level = line.level or 2
            while opened and opened[-1][0] >= level:
                opened.pop()
            kind = _section_kind(line.text, opened[-1][1] if opened else None)
            if kind:
                opened.append((level, kind))
        if line.row is None:
            payouts = False
        elif line is rows[line.row][0]:
            cells = [_low(c.text) for c in rows[line.row]]
            if any(_SECTION_PRICES.search(c) for c in cells):
                payouts = False
            elif any(_PAYOUT_COLUMN.match(c) and not (_SERVICE_FEE_COLUMN.match(c) and _SERVICE_COLUMN.match(cells[0]))
                     for c in cells[1:]) and not any(numbers(c) for c in cells):
                payouts = True
        line.foreign_offer = payouts or bool(opened) and opened[-1][1] != "own"


def _prepare(capture: dict, dropped: dict) -> Page | None:
    if not isinstance(capture, dict):
        return None
    status = capture.get("status")
    if isinstance(status, int) and status >= 400:
        return None
    path = capture.get("path") or _url_path(capture.get("url") or "")
    if not isinstance(path, str) or any(site_pages._secret(seg) for seg in path.split("/")):
        return None  # путь похож на данные посетителя: страница не используется (раздел 4.3)
    page = Page(path)
    title = capture.get("title")
    if isinstance(title, str) and clean(title):
        t = clean(title)
        if personal(t):
            dropped["pii"] += 1
            page.title = path
        elif injection(t):
            dropped["injection"] += 1
            page.title = path
        else:
            page.title = _clip(t, MAX_PAGE_TITLE)
            page.title_text = t
    else:
        page.title = path
    meta = capture.get("meta") or {}
    page.meta = _admit(meta.get("description"), dropped) if meta.get("description") else None
    page.og = _admit(meta.get("og_description"), dropped) if meta.get("og_description") else None
    items = []
    for h in capture.get("headings") or ():
        if isinstance(h, dict) and isinstance(h.get("text"), str):
            items.append((h.get("pos") or 0, "heading", h))
    for b in capture.get("blocks") or ():
        if isinstance(b, dict) and isinstance(b.get("text"), str):
            items.append((b.get("pos") or 0, "block", b))
    items.sort(key=lambda x: x[0])
    headings = [pos for pos, source, _ in items if source == "heading"]
    # заголовки сверх предела захват не отдает: после последнего неизвестно, чей это блок
    last_heading = headings[-1] if len(headings) >= MAX_HEADINGS else None
    lost: list[str] = []
    for pos, source, item in items:
        if last_heading is not None and pos > last_heading:
            lost.append("heading")
        if source == "block" and item.get("long"):
            dropped["long"] += 1
            lost.append(source)
            continue
        text = _admit(item["text"], dropped, block=source == "block")
        if text is None:
            if clean(item["text"]):
                lost.append(source)
            continue
        if source == "heading":
            line = Line("heading", text, "h%d" % item.get("level", 2), pos, level=item.get("level"))
        else:
            line = Line("block", text, item.get("tag"), pos, row=item.get("row"))
        line.lost, lost = tuple(lost), []
        page.lines.append(line)
    page.lost = (*lost, "block") if capture.get("cut") else tuple(lost)
    for n in capture.get("nav") or ():
        if isinstance(n, dict) and isinstance(n.get("text"), str):
            text = _admit(n["text"], dropped)
            if text:
                parent = clean(n.get("parent")) if isinstance(n.get("parent"), str) else None
                page.nav.append({"text": text, "href": n.get("href") or "", "parent": parent})
    page.ld = [_clean_ld(o, dropped) for o in capture.get("ld") or () if isinstance(o, dict)]
    page.words = capture.get("words") if isinstance(capture.get("words"), int) else 0
    page.scripts = capture.get("scripts") if isinstance(capture.get("scripts"), int) else 0
    page.lang = (capture.get("lang") or "").lower()[:2] or None
    kind, depth = path_kind(path)
    page.kind, page.depth = kind, depth
    if kind:
        page.kinds.add(kind)
    h1 = page.h1()
    if h1:
        text_kind = _kind_of_text(h1)
        if text_kind:
            page.kinds.add(text_kind)
            if page.kind is None and depth <= 1:
                page.kind = text_kind
    if any(o.get("group") == "faq" for o in page.ld):
        page.kinds.add("faq")
    _mark_other_offers(page)
    faq_level = None
    for ln in page.lines:  # раздел «Частые вопросы» внутри страницы: до заголовка того же или старшего уровня
        if ln.source == "heading":
            if faq_level is not None and ln.level <= faq_level:
                faq_level = None
            if faq_level is None and _kind_of_text(ln.text) == "faq":
                faq_level = ln.level
                page.kinds.add("faq")
                continue
        ln.faq = faq_level is not None
    # карточка товара: Product с ценой (у него или у предложения Offer той же страницы) или глубина пути больше 2
    priced = any(o.get("price") for o in page.ld if o.get("group") in ("product", "offer"))
    page.product = (not page.home and priced and any(o.get("group") == "product" for o in page.ld)) or depth > 2
    return page


def _mark_boilerplate(pages: list[Page]):
    """Блок текста, повторенный на трех и больше страницах и не меньше чем на 40% прочитанных (подвал, шапка), это не
    факт страницы: из него берутся только регионы. Заголовки не считаются (раздел каталога в списках и в h1)."""
    if len(pages) < 3:
        return
    seen: dict[str, set] = {}
    for p in pages:
        for ln in p.lines:
            if ln.source == "block":
                seen.setdefault(ln.text, set()).add(p.path)
    need = max(3, int(len(pages) * 0.4 + 0.999))
    common = {t for t, paths in seen.items() if len(paths) >= need}
    for p in pages:
        for ln in p.lines:
            ln.boiler = ln.source == "block" and ln.text in common


def _nav_kinds(pages: list[Page]):
    """Вид страницы по тексту ссылки меню на нее (пункт «Цены» ведет на /prajs/)."""
    by_path = {p.path: p for p in pages}
    for p in pages:
        for n in p.nav:
            kind = _kind_of_text(n["text"])
            if not kind:
                continue
            target = by_path.get(_url_path(n["href"]))
            if target is not None and target.depth <= 1 and not target.home:
                target.kinds.add(kind)
                if target.kind is None:
                    target.kind = kind


# ---------------------------------------------------------------- факты

class Facts:
    def __init__(self):
        self.items: list[dict] = []
        self.keys: dict[tuple, dict] = {}

    def add(self, field, kind, value, quotes, page: Page, rule, *, key=None, status="found", group_key=None):
        value = _clip(clean(value), MAX_VALUE)
        quotes = [q for q in (_clip(clean(q), MAX_QUOTE) for q in quotes) if q][:2]
        if not value or not quotes:
            return None
        sensitive = field in SENSITIVE_FIELDS
        if sensitive and status == "suggested":
            status = "needs_input"  # чувствительное не предлагается системой никогда (раздел 2, п. 4)
        if sensitive and status == "found" and not covered(value, quotes):
            status = "needs_input"
        dedupe = (field, key if key is not None else " ".join(sorted(stem_key(value))) or _low(value))
        if dedupe in self.keys:
            return None
        fact = {"field": field, "kind": kind, "value": value, "quotes": quotes, "page_path": page.path,
                "page_title": page.title, "rule": rule, "sensitive": sensitive, "status": status,
                "group_key": group_key or "%s|%s" % (field, dedupe[1])}
        self.keys[dedupe] = fact
        self.items.append(fact)
        return fact

    def similar(self, field, value) -> bool:
        """Такое же значение поля уже есть: основы слов одного входят в основы другого."""
        k = stem_key(value)
        if not k:
            return True
        for f in self.items:
            if f["field"] != field:
                continue
            other = stem_key(f["value"])
            if k <= other or other <= k:
                return True
        return False


def _sentence_with(line: str, start: int) -> str:
    """Предложение строки, в котором стоит позиция start (подстрока строки, до MAX_QUOTE знаков)."""
    pos = 0
    for s in sentences(line):
        at = line.find(s, pos)
        if at <= start < at + len(s) + 1:
            return s if len(s) <= MAX_QUOTE else _window(s, start - at)
        pos = at + len(s)
    return _window(line, start)


def _window(text: str, start: int) -> str:
    if len(text) <= MAX_QUOTE:
        return text
    lo = max(0, min(start - 100, len(text) - MAX_QUOTE))
    return text[lo:lo + MAX_QUOTE]


def _content_lines(page: Page, *, headings=True, boiler=False):
    """Строки для правил фактов: без раздела вопросов; повторяемые строки (подвал) только на главной."""
    for ln in page.lines:
        if ln.faq or (ln.boiler and not boiler and not page.home):
            continue
        if ln.source == "heading" and not headings:
            continue
        yield ln


def _fact_lines(page: Page):
    """Строки для правил опыта и фактов: содержимое страницы и, у главной, мета-описание последним (факт, который
    есть только в описании главной, тоже находится; повтор текста страницы сводится ключом)."""
    yield from _content_lines(page)
    if page.home and page.meta:
        yield Line("meta", page.meta)


def _usable(page: Page) -> bool:
    """С этой страницы берутся факты: не вопросы, блог, кейсы, отзывы, правовые страницы и не товар. Вид берется по
    пути и h1; раздел вопросов внутри обычной страницы (главная с блоком вопросов) отсекается по строкам (Line.faq)."""
    return page.kind not in NO_FACT_KINDS and not page.product


# ---- описание компании

def _describes(ln: Line) -> bool:
    """Абзац годится в описание: не вопрос, не подвал, не чувствительный факт (цена, год, гарантия, срок, число)."""
    t = ln.text
    return (ln.tag == "p" and not ln.boiler and len(_words(t)) >= 3 and "?" not in t and not PRICE_RE.search(t)
            and not _SINCE_RE.search(t) and not _GUARANTEE_RE.search(t) and not _RESTRICTION_RE.search(t)
            and not _COUNT_RE.search(t) and not _ACHIEVEMENT_RE.search(t) and not _LICENSE_RE.search(t))


def _description_query(home: Page | None, pages: list[Page]) -> list[str]:
    """Заголовки задают запрос для локального выбора абзаца. Строки уже прошли _admit."""
    labels = []
    if home:
        labels.extend(t for t in (home.title_text, home.h1()) if t)
    for page in pages:
        if not _usable(page) or not page.kinds & {"services", "catalog"}:
            continue
        for ln in _content_lines(page):
            if ln.source == "heading" and _is_service_heading(ln.text):
                labels.append(ln.text)
                if len(labels) >= DESCRIPTION_HEADINGS:
                    return labels
    return labels


def _rank_descriptions(texts: list[str], labels: list[str]) -> list[int]:
    """Косинус TF-IDF по основам слов. При равных оценках сохраняется порядок страницы."""
    if not texts:
        return []
    def terms(t):
        return query_norm.stems([w for w in _words(t[:MAX_BLOCK]) if w not in query_norm.STOP_WORDS])

    docs = [Counter(terms(t)) for t in texts]
    query = {term for label in labels[:DESCRIPTION_HEADINGS] for term in terms(label)}
    if not query:
        return list(range(len(texts)))
    df = Counter(term for doc in docs for term in doc)
    idf = {term: log(1 + (len(docs) - count + 0.5) / (count + 0.5)) for term, count in df.items()}
    q = {term: idf[term] for term in sorted(query) if term in idf}
    qnorm = sqrt(sum(v * v for v in q.values()))
    if not qnorm:
        return list(range(len(texts)))

    def score(index):
        weights = {term: (1 + log(count)) * idf[term] for term, count in sorted(docs[index].items())}
        norm = sqrt(sum(v * v for v in weights.values()))
        return sum(weight * q.get(term, 0) for term, weight in weights.items()) / (norm * qnorm) if norm else 0

    return sorted(range(len(texts)), key=lambda i: (-score(i), i))


def _description_paragraphs(pages: list[Page], home: Page | None) -> list[tuple[str, Page, str]]:
    """Выбирает по одному дословному абзацу с главной и со страницы о компании."""
    targets = ([home] if home and _usable(home) else []) + [
        p for p in pages if not p.home and "about" in p.kinds and _usable(p)
    ][:DESCRIPTION_PAGES - 1]
    candidates = []
    for page in targets:
        blocks = [ln.text for ln in _content_lines(page, headings=False)
                  if _describes(ln) and (page.home or len(_words(ln.text)) >= 5)]
        candidates.extend((t, page, "home_paragraph" if page.home else "about_paragraph")
                          for t in blocks[:DESCRIPTION_BLOCKS])
    order = _rank_descriptions([c[0] for c in candidates], _description_query(home, pages))
    selected = {}
    for index in order:
        candidate = candidates[index]
        selected.setdefault(candidate[1].path, candidate)
    # Порядок источников сохраняется независимо от оценки.
    return [selected[p.path] for p in targets if p.path in selected]


def _rule_company(pages: list[Page], home: Page | None, out: Facts):
    cands: list[tuple[str, str, Page, str]] = []  # (значение, цитата, страница, правило)
    if home is not None:
        for obj in home.ld:
            if obj.get("group") == "org" and obj.get("description"):
                cands.append((obj["description"], obj["description"], home, "ld_description"))
                break
        if home.meta:
            cands.append((home.meta, home.meta, home, "meta_description"))
    cands.extend((value, value, page, rule) for value, page, rule in _description_paragraphs(pages, home))
    if home is not None:
        if home.og:
            cands.append((home.og, home.og, home, "og_description"))
        h1 = home.h1()
        if h1 and not cands:
            cands.append((h1, h1, home, "home_h1"))
    taken = 0
    for value, quote, page, rule in cands:
        if taken >= 3:
            break
        if out.similar("company", value):
            continue
        if out.add("company", "description", value, [_window(quote, 0)], page, rule):
            taken += 1


# ---- услуги

_PRICE_NUM = r"\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?"
_CURRENCY = r"(?:₽|руб(?:\.|лей|ля|ль|\b)|р\.|rub\b|usd\b|eur\b|€|евро\b|долл\w*)"
PRICE_RE = re.compile(
    r"(?i)(?:(?:от|до|from|up\s+to|starting\s+at)\s+)?"
    r"(?:\$\s?(?:" + _PRICE_NUM + r")|(?:" + _PRICE_NUM + r")\s*(?:тыс\.?\s*)?"
    + _CURRENCY + r")(?:\s*(?:/|за|per)\s*(?:\d+\s*)?[^\s,.;:()]{1,12}(?:[²³])?)?")
FREE_RE = re.compile(r"(?i)^(?:бесплатно|free)$")


# Заголовок статьи или раздела рассказа, а не название услуги: «Преимущества гибкой черепицы», «Как выбрать кровлю».
ARTICLE_TITLE_RE = re.compile(
    r"^(?:(?:\d+\s+)?(?:преимущества?|особенности|недостатки|достоинства|плюсы|советы|ошибки|ошибок|причины)\s"
    r"|(?:как|почему|зачем|когда|что|чем|какой|какая|какие|сколько|где)\s"
    r"|(?:обзор|сравнение|рейтинг)\s|топ[\s-]\d|(?:how|why|what|when|which)\s|(?:advantages|tips)\b)")


def _is_service_heading(text: str) -> bool:
    t = _low(text).strip(" .:!")
    return (t not in data.GENERIC_HEADINGS and "?" not in text and len(_words(text)) <= 10 and len(text) <= 100
            and not PRICE_RE.search(text) and not numbers(text) and _kind_of_text(text) is None)


def _service_parent(text) -> bool:
    return isinstance(text, str) and _low(text).strip(" .:") in data.SERVICE_PARENTS


def _service_section(text: str) -> bool:
    """Заголовок раздела услуг, а не самой услуги: «Наши услуги», «Услуги ателье», «Чем мы занимаемся»."""
    return _service_parent(text) or bool(len(_words(text)) <= 5 and "?" not in text
                                         and data.SERVICE_SECTION.match(_low(text).strip(" .:!")))


def _not_service(text: str) -> bool:
    low = _low(text).strip(" .:!")
    words = set(re.findall(r"[а-яa-z]+", low))
    return low not in data.OFFICE_EXCEPT and bool(
        data.OFFICE_START.match(low) or data.OFFICE_HEAD.match(low)
        or (words & data.OFFICE_WORDS and words <= data.OFFICE_WORDS | data.OFFICE_FILLER))


def _service_cards(page: Page):
    """Карточки услуг: подзаголовки раздела услуг до следующего заголовка того же или старшего уровня. Так устроена
    главная у большинства сайтов на конструкторах и темах WordPress: списка <li> и страницы «Услуги» у них нет."""
    level = None  # захват хранит h1-h3 (page_capture), поэтому карточки это h3 под разделом h2
    for ln in page.headings():
        if level is not None and ln.level > level:
            if _not_service(ln.text):
                level = None  # «Этапы работы», «Отзывы»: дальше уже не услуги, хотя уровень заголовка тот же
            elif _is_service_heading(ln.text) and not data.CARD_CALL.search(_low(ln.text)):
                yield ln
            continue
        level = ln.level if ln.level > 1 and _service_section(ln.text) else None


def _menu_pages(pages: list[Page]):
    """Страницы верхнего уровня, на которые ведет меню и чей вид не опознан: у сайта без раздела «Услуги» это обычно
    сами услуги («Ремонт ванной», «Штукатурка стен»). Это догадка, поэтому такие значения только предлагаются."""
    linked = {_url_path(n["href"]) for p in pages for n in p.nav}
    for page in pages:
        h1 = page.h1()
        if (page.home or page.kinds or page.kind or page.product or page.depth != 1 or page.path not in linked or not h1
                or not _is_service_heading(h1) or _not_service(h1)
                or [_low(n) for n in regions_in(h1)] == [_low(h1)]):  # страница города это не услуга
            continue
        yield h1, page


_PRICING_HEADING = re.compile(r"(?i)\b(?:цен[аыуе]|цены|стоимост\w*|тариф\w*|prices?|pricing|plans?)\b")
_DEFERRED_PRICE = re.compile(
    r"(?i)^(?:после\s+\w+|по\s+(?:запросу|договоренности)|индивидуально|upon\s+request|after\s+\w+)[.!]?$")


def _pricing_sections(page: Page):
    """Группы строк под заголовком цены до следующего заголовка."""
    current = None
    for ln in _content_lines(page):
        if ln.source == "heading":
            if current:
                yield current
            current = [] if not ln.foreign_offer and _PRICING_HEADING.search(ln.text) else None
        elif current is not None:
            current.append(ln)
    if current:
        yield current


def _deferred_pairs(section):
    for label, term in zip(section, section[1:]):
        if (label.tag == "p" and term.tag == "p" and len(_words(label.text)) <= 8
                and "?" not in label.text and _DEFERRED_PRICE.fullmatch(term.text)):
            yield label, term


def _rule_services(pages: list[Page], home: Page | None, out: Facts):
    cands: list[tuple[str, Page, str]] = []
    for page in pages:  # заголовки страниц услуг и каталога
        if not (page.kinds & {"services", "catalog"}) or not _usable(page):
            continue
        if page.depth == 1:
            for ln in page.headings():
                if ln.level in (2, 3) and _is_service_heading(ln.text):
                    cands.append((ln.text, page, "services_heading"))
    for page in pages:  # страница одной услуги или раздела каталога: ее h1
        if page.depth == 2 and (page.kinds & {"services", "catalog"}) and not page.product:
            h1 = page.h1()
            if h1 and _is_service_heading(h1):
                cands.append((h1, page, "service_page_h1"))
    for page in pages:  # подпункты меню «Услуги», «Каталог», «Продукция»
        for n in page.nav:
            if _service_parent(n["parent"]) and _is_service_heading(n["text"]):
                cands.append((n["text"], page, "nav_services"))
    for page in pages:  # списки на главной и странице услуг под заголовком об услугах или без заголовка
        if not (page.home or "services" in page.kinds) or page.product:
            continue
        heading = None
        for ln in page.lines:
            if ln.source == "heading":
                heading = ln.text
                continue
            if ln.tag != "li" or ln.boiler:
                continue
            if heading is not None and not _service_parent(heading):
                # под h1 только на одностраничном сайте без подзаголовков (список услуг сразу под названием)
                if not (heading == page.h1() and not page.headings(2)):
                    continue
            if len(_words(ln.text)) <= 8 and _is_service_heading(ln.text):
                cands.append((ln.text, page, "services_list"))
    for page in pages:  # карточки услуг на главной и странице услуг
        if (page.home or "services" in page.kinds) and _usable(page):
            cands.extend((ln.text, page, "service_cards") for ln in _service_cards(page))
    for page in pages:  # JSON-LD: услуги и позиции каталога (не товары на страницах товаров)
        if not _usable(page):
            continue
        for obj in page.ld:
            if obj.get("group") in ("service", "catalog") and obj.get("name") and _is_service_heading(obj["name"]):
                cands.append((obj["name"], page, "ld_service"))
    # Списки состава тарифа описывают предложение и на одностраничном сайте.
    for page in pages:
        if not page.home or not _usable(page):
            continue
        for section in _pricing_sections(page):
            for _, term in _deferred_pairs(section):
                start = section.index(term) + 1
                for ln in section[start:]:
                    if ln.tag != "li":
                        break  # следующий блок может относиться уже к другому предложению
                    if (not ln.boiler and "?" not in ln.text and len(_words(ln.text)) <= 18 and len(ln.text) <= 160):
                        # После двоеточия часто перечислены варианты оказания услуги.
                        label = ln.text.split(":", 1)[0].strip()
                        if label and len(_words(label)) <= 10:
                            cands.append((label, page, "pricing_services_list"))
    count = 0
    for value, page, rule in cands:
        if count >= MAX_SERVICES:
            break
        # только из услуг: тем же _is_service_heading выбирается заголовок цены, там заголовок статьи цену не теряет
        # в JSON-LD сайт сам назвал это услугой («Советы стилиста»), догадка по первому слову там не нужна
        article = rule != "ld_service" and ARTICLE_TITLE_RE.match(_low(value).strip(" .:!"))
        if article or out.similar("services", value):
            continue
        if out.add("services", "service", value, [value], page, rule):
            count += 1
    if count:
        return
    for value, page in _menu_pages(pages):  # других признаков услуг на сайте нет: предлагаем страницы меню
        if count >= MAX_MENU_SERVICES:
            break
        if ARTICLE_TITLE_RE.match(_low(value).strip(" .:!")) or out.similar("services", value):
            continue
        if out.add("services", "service", value, [value], page, "menu_page", status="suggested"):
            count += 1


# ---- регионы

class _Places:
    def __init__(self):
        self.entries = []  # (основы слов, каноническое имя)
        names = [n for n in data.CITIES if n not in data.AMBIGUOUS] + list(data.REGIONS)
        seen = set()
        for name in names:
            if name not in seen:
                seen.add(name)
                self.entries.append((self._bases(name), name))
        for alias, canon in data.ALIASES.items():
            if canon:
                self.entries.append((self._bases(alias), canon))
        self.entries.sort(key=lambda e: -len(e[0]))
        self.states = [(tuple(s.lower().split()), s) for s in data.US_STATES]

    @staticmethod
    def _tokens(text):
        return re.findall(r"[а-яa-z0-9]+", _low(text))

    @classmethod
    def _bases(cls, name):
        out = []
        for tok in cls._tokens(name):
            base = tok
            for end in data.NAME_STRIP:
                if tok.endswith(end) and len(tok) - len(end) >= 3:
                    base = tok[: -len(end)]
                    break
            out.append((base, tok))
        return tuple(out)

    def find(self, text: str) -> list[str]:
        toks = self._tokens(text)
        found, i = [], 0
        while i < len(toks):
            hit = None
            for bases, name in self.entries:
                n = len(bases)
                if i + n > len(toks):
                    continue
                ok = True
                for (base, full), tok in zip(bases, toks[i:i + n]):
                    if tok == full:
                        continue
                    if not (tok.startswith(base) and tok[len(base):] in data.CASE_ENDINGS):
                        ok = False
                        break
                if ok:
                    hit = (n, name)
                    break
            if hit:
                if hit[1] not in found:
                    found.append(hit[1])
                i += hit[0]
            else:
                i += 1
        return found

    def find_states(self, text: str) -> list[str]:
        words = re.findall(r"[A-Za-z]+", text)
        low = [w.lower() for w in words]
        out = []
        for parts, name in self.states:
            n = len(parts)
            for i in range(len(low) - n + 1):
                if tuple(low[i:i + n]) == parts and words[i][0].isupper():
                    if name not in out:
                        out.append(name)
                    break
        return out


_PLACES = None


def places() -> _Places:
    global _PLACES
    if _PLACES is None:
        _PLACES = _Places()
    return _PLACES


def regions_in(text: str) -> list[str]:
    return places().find(text)


def city_marked(text: str) -> list[str]:
    """Город с пометкой «г.» или «город»: неоднозначные имена («г. Киров», «г. Владимир») здесь уже не слово и не
    фамилия. Без пометки они по-прежнему не берутся."""
    return [data.AMBIGUOUS_CITY[_low(m.group(1)).replace("ё", "е")] for m in data.MARKED_CITY.finditer(text)]


def _rule_regions(pages: list[Page], home: Page | None, out: Facts):
    pl = places()
    for page in pages:  # JSON-LD организации: зона обслуживания, город и регион адреса
        for obj in page.ld:
            if obj.get("group") != "org":
                continue
            values = list(obj.get("areaServed") or [])
            addr = obj.get("address") or {}
            values += [addr.get("addressLocality"), addr.get("addressRegion")]
            for v in values:
                if not isinstance(v, str) or len(v) <= 3 or v.isupper():
                    continue  # коды страны и штата (RU, OR) не регион словами
                value = data.WHOLE_COUNTRY_VALUE if _low(v) in ("россия", "рф", "вся россия") else v
                out.add("regions", "region", value, [v], page, "ld_area", key=_low(value))
    for page in pages:
        if not ({page.kind} | page.kinds) & REGION_KINDS or not _usable(page):
            continue
        texts = [ln.text for ln in page.lines if "?" not in ln.text and not ln.faq]
        if page.home and page.title_text:
            texts.insert(0, page.title_text)
        for text in texts:
            for m in data.WHOLE_COUNTRY.finditer(text):
                out.add("regions", "region", data.WHOLE_COUNTRY_VALUE, [_sentence_with(text, m.start())], page,
                        "text_country", key=_low(data.WHOLE_COUNTRY_VALUE))
            found = pl.find(text)
            found += [n for n in city_marked(text) if n not in found]
            if page.lang == "en" or not found:
                found += pl.find_states(text)
            for name in found:
                out.add("regions", "region", name, [_sentence_with(text, max(0, _find_name(text, name)))], page,
                        "text_region", key=_low(name))


def _find_name(text: str, name: str) -> int:
    low = _low(text)
    base = _low(name).split()[0][:4]
    at = low.find(base)
    return at if at >= 0 else 0


# ---- цены и условия

_CONDITION_RE = re.compile(
    r"(?i)оплат\w*|предоплат\w*|аванс\w*|рассрочк\w*|доставк\w*|самовывоз\w*|курьер\w*|выезд\w*|замерщик\w*|"
    r"оплачива\w+\s+отдельно|рассчитыва\w+\s+отдельно|возврат\w*|минимальн\w+\s+заказ|отсрочк\w*|безналичн\w*|"
    r"\bвходит\b|в\s+стоимость|стоимость\s+зависит|цены\s+указаны|\bpickup\b|\bdelivery\b|\bshipping\b|\brefund|"
    r"\bpayment|\bprepay")
_FREE_WORD = re.compile(r"(?i)бесплатн\w*|\bfree\b")
_GUARANTEE_RE = re.compile(
    r"(?i)гарант\w*|\bwarrant\w*|\bguarantee\w*|застрахован\w*|страхован\w+\s+ответственност\w*|"
    r"фиксированн\w+\s+смет\w*|переделаем|вернем\s+деньги|money[- ]back")
_LICENSE_RE = re.compile(
    r"(?i)лиценз\w*|(?<![а-яё])СРО(?![а-яё])|саморегулируем\w*|\bISO\s*\d+|ГОСТ|сертифи\w*|аккредит\w*|"
    r"допуск\w*\s+(?:к|на|сро)|\blicen[cs]\w*|\bcertified|\baccredited")
# строка перечня документов («Выписка из реестра СРО», «Полис страхования») это название файла, а не факт
_DOC_LISTING = re.compile(r"(?i)^(?:выписка|образец|образцы|полис|скачать|копия|копии|бланк|download|sample)\b")
_ACHIEVEMENT_RE = re.compile(
    r"(?i)собственн\w+\s+(?:производств\w*|цех\w*|склад\w*|лаборатор\w*|автопарк\w*)|"
    r"аттестованн\w*|наград\w*|награжден\w*|лауреат\w*|победител\w*|"
    r"официальн\w+\s+(?:дилер\w*|партнер\w*|представител\w*)|член\w*\s+ассоциаци\w*|"
    r"профессиональн\w+\s+(?:техник\w*|оборудован\w*)|\bown\s+(?:production|workshop|factory)|\baward")
_RESTRICTION_RE = re.compile(
    r"(?i)не\s+(?:работаем|беремся|берем|оказываем|выезжаем|обслуживаем|обещаем|гарантируем)|"
    r"работаем\s+только|только\s+(?:с\s+юридическ\w*|по\s+предоплат\w*)|\bwe\s+(?:do\s+not|don't|only)\b|"
    r"срочн\w+|(?<![а-яёa-z])за\s+(?:\d+\s*(?:час\w*|минут\w*)|(?:[1-9]|1[0-4])\s*(?:дн\w*|день|дня))(?![а-яё])|"
    r"в\s+день\s+обращени\w*|без\s+выходных|"
    r"круглосуточн\w*|24/7|same[- ]day|стади\w*\s+запуск\w*|только\s+чтени\w*|read[- ]only")
_SINCE_RE = re.compile(
    r"(?i)(?<![а-яёa-z])(?:с|since|founded\s+in|основан\w*\s+в)\s+((?:18|19|20)\d{2})(?:\s*(?:года|году|г\.|г\b))?")
_SINCE_CONTEXT = re.compile(
    r"(?i)работа\w*|на\s+рынке|основан\w*|существ\w*|открыл\w*|since|founded|компани\w*|магазин\w*|завод\w*|"
    r"мастерск\w*|студи\w*|фирм\w*|школ\w*|салон\w*|клиник\w*")
_YEARS_RE = re.compile(
    r"(?i)\d+\+?\s*(?:лет|года|год)\s+(?:на\s+рынке|опыта|работы|в\s+отрасли|в\s+профессии)|"
    r"опыт\w*[^.;]{0,40}?\d+\+?\s*(?:лет|года|год)|\d+\+?\s+years?\s+(?:of\s+experience|in\s+business)")
_COUNT_RE = re.compile(
    r"(?i)(?<![а-яёa-z])(?:более|свыше|больше|over|more\s+than)\s+(\d{1,3}(?:[ \u00a0,]\d{3})+|\d+)\s+"
    r"(?!(?:м|км|кг|г|см|мм|м²|м2|минут\w*|час\w*|дн\w*|лет|года|год|недел\w*|месяц\w*|%|руб\w*|₽|раз|miles?|"
    r"minutes?|hours?|days?|years?|percent)(?![а-яёa-z]))[а-яёa-z]")
_STAFF_RE = re.compile(
    r"(?i)(?:в\s+штате|штат\w*\s+из|команд\w+\s+из)\s+\d+\s+[а-яё]+|\d+\s+(?:сотрудник\w*|специалист\w*|"
    r"инженер\w*|employees|specialists|mechanics)")
_CAPACITY_RE = re.compile(r"(?i)(?:площад\w*|мощност\w*|производительност\w*|capacity)[^.;]{0,40}?\d")


def _clause_end(text: str, start: int) -> int:
    """Конец части предложения: точка, точка с запятой, двоеточие, вопрос и восклицание, запятая не между цифрами."""
    i = start
    while i < len(text):
        ch = text[i]
        if ch in ".;:!?":
            if ch == "." and 0 < i < len(text) - 1 and text[i - 1].isdigit() and text[i + 1].isdigit():
                i += 1
                continue
            return i
        if ch == ",":
            if 0 < i < len(text) - 1 and text[i - 1].isdigit() and text[i + 1].isdigit():
                i += 1
                continue
            return i
        i += 1
    return len(text)


def _price_only(text: str):
    """Строка это только цена («от 5 500 руб./м²», «Цены от 320 ₽ за 50 г», «$65»): (цена, есть ли слово «цены»)."""
    m = PRICE_RE.search(text)
    if not m:
        return None
    rest = (text[:m.start()] + " " + text[m.end():]).strip(" .,:;—–-")
    rest_words = [w for w in _words(rest) if w not in ("цены", "цена", "стоимость", "price", "prices", "от", "from")]
    return m.group(0).strip() if not rest_words else None


def _item_before(text: str, m) -> str:
    return text[:m.start()].strip(" —–-:,").strip()


# Денежная сумма сама по себе не означает цену услуги компании. Эти признаки
# относятся к предмету строки, а не ко всей странице или отрасли.
_REFERRAL = re.compile(
    r"\bза\s+(?:кажд\w*\s+)?(?:(?:приведен\w*|привлечен\w*|приглашен\w*|нов\w*)\s+)?"
    r"(?:клиент\w*|пользовател\w*|друга|реферал\w*|приглашение|регистраци\w*|покупател\w*|заявк\w*)\b|"
    r"\b(?:привед\w*|приглас\w*)\s+друг\w*"
)
# «Вы получаете заявки, 500 ₽ за заявку» это цена: после «получите» и «даем» должна стоять сама сумма
_PAYOUT = re.compile(
    r"\b(?:начисл\w*|выплат\w*|выплач\w*|платим|заплатим|заработ\w*|бонус\w*|вознагражден\w*|"
    r"(?<!без )комисси\w*)\b|"
    r"\b(?:получи(?:те|шь)?|получаете|даем|дарим)\s+(?:(?:до|от|по)\s+)?(?:" + _PRICE_NUM + r")\s*(?:тыс\.?\s*)?"
    + _CURRENCY
)
# шапка колонки целиком: «Выплата», «Вознаграждение партнера, ₽», но не «Выплата частями»
_PAYOUT_COLUMN = re.compile(
    r"^(?:(?:размер|сумма)\s+(?:выплат[аы]?|вознаграждения)|выплат[аы]?|вознаграждение|ваш\s+(?:доход|заработок)|заработок)"
    r"(?:\s+(?:партнер\w*|агент\w*|за\s+\w+(?:\s+\w+)?))?(?:\s*,?\s*\(?(?:₽|руб\w*\.?|%)\)?)?$")
# «Услуга | Размер вознаграждения» это прайс риелтора или юриста, а не таблица выплат
_SERVICE_COLUMN = re.compile(r"^(?:(?:наименование|название|вид)\s+)?услуг[аи]?$")
_SERVICE_FEE_COLUMN = re.compile(r"^(?:размер|сумма)\s+вознаграждения(?:\s*,?\s*\(?(?:₽|руб\w*\.?|%)\)?)?$")
_FOREIGN_SUBJECTS = tuple(re.compile(p) for p in (
    r"^(?:партнер(?:ы|ам|у)?|реферер(?:ы|ам|у)?|вознаграждение|выплаты?)[.:!? ]*$",
    r"\b(?:получа\w*|получит|зарабатыва\w*|заработа\w*|платим|выплачива\w*|выплатим|начисл\w*)\s+"
    r"(?:наш\w*\s+)?(?:партнер\w*|реферер\w*|агентам)\b",
    r"\b(?:партнер\w*|реферер\w*|агент(?:ы|ам|у)?)\s+"
    r"(?:получа\w*|зарабатыва\w*|выплачива\w*|платим|начисля\w*)\b",
    r"\b(?:вознагражден\w*|выплат\w*)\s+состав\w*\b",
    r"\b(?:комисси\w*|вознагражден\w*|выплат\w*)\s+за\s+(?:кажд\w*|привлеч\w*)\b",
    r"\b(?:заработок|вознаграждение|бонус|выплат[аы])\s+за\s+(?:кажд\w*|клиента|приглашение|привлеч\w*)\b",
    r"\b(?:вознаграждение|выплаты?)\s+(?:кредитами|баллами|деньгами)\b",
    r"\b(?:выплат\w*|вознагражден\w*|комисси\w*)\s+(?:для\s+)?"
    r"(?:партнер\w*|агентам|исполнител\w*|сотрудник\w*)\b",
    r"\b(?:выплат\w*|вознагражден\w*)\s*[:—–-]\s*(?:от\s+)?\d",
    r"\bпартнерск\w*\s+(?:вознагражден\w*|комисси\w*|выплат\w*)\b",
    r"\b(?:реферальн\w*|партнерск\w*)\s+(?:бонус\w*|программ\w*|ссылк\w*)\b",
    # «Заработок до 70 000 рублей», «Доход партнера до 70 000»: сумма стоит сразу за словами о заработке
    r"^(?:(?:ваш|наш|средний)\s+)?заработок(?:\s+в\s+(?:месяц|неделю|день))?\s*[:—–-]?\s*(?:(?:от|до)\s+)?\d",
    r"^(?:доход|заработок)\s+(?:наш\w*\s+)?(?:партнер\w*|реферер\w*|агент\w*)"
    r"(?:\s+в\s+(?:месяц|неделю|день))?\s*[:—–-]?\s*(?:(?:от|до)\s+)?\d",
    r"^зарабатывай(?:те)?\s+(?:от|до)\s+\d",
    r"^(?:допустим|предположим)(?:\s*[,:—–-]|\s+что\b)",
    r"\b(?:affiliate (?:payout|commission)|referral (?:bonus|reward)|revenue threshold)\b",
    r"\bденьги\s+выплачива\w*\b",
    r"\b(?:первая|первичная)\s*/\s*повторн\w*\s+оплат\w*",
    r"\bпорог\w*\s+(?:выручк\w*|оборот\w*|доход\w*)\b",
    r"\b(?:критери\w*|требовани\w*)\s+(?:к\s+)?(?:выручк\w*|оборот\w*)\b",
    r"^(?:выручка|оборот|доход|прибыль)\s*[:—–-]?\s*$",
    r"\b(?:в|на)\s+(?:(?:нашем|этом|данном|таком|условном|конкретном)\s+)?примере\b",
    r"^(?:пример|образец|кейс|например|к\s+примеру|example)\s*[:—–,-]",
    r"\b(?:пример|образец|демонстрация)\s+(?:базы|расчета|сметы|данных|кейса)\b",
))
# Скидка партнерам или сотрудникам чужая, если это не приписка через запятую после своей цены:
# «Монтаж — 5 000 ₽, скидка сотрудникам МЧС 10%». Сумма заказа («При заказе от 10 000 ₽») не цена.
_STAFF_DISCOUNT = re.compile(r"\bскидк\w*\s+(?:для\s+)?(?:партнер\w*|агентам|исполнител\w*|сотрудник\w*)\b")
# «на заказ от 50 000 ₽» это цена товара под заказ, а не порог, после которого дают скидку
_ORDER_SUM = re.compile(
    r"(?:(?<!на )\bзаказ\w*|\b(?:покупк|закупк|сумм|объем|чек|оборот|выручк|при\s+стоимост)\w*)"
    r"\s+(?:(?:от|на|свыше|более|больше|до)\s+)?\d|\b(?:свыше|превыш\w*)\s+\d")
# «комиссии нет» и «бонус — аудит» (подарок без суммы) не делают строку выплатой за клиента
_NO_PAYOUT = re.compile(
    r"\bбез\s+(?:скрытых\s+)?комисси\w*|\bкомисси\w*\s+(?:0\s*%|нет\b|отсутству\w*|не\s+(?:бер\w*|взима\w*|удержива\w*))|"
    r"(?<=,)\s*бонус\s*[—–:-]\s*[^\d,;.!]+(?=$|[,;.!])")
# но в строке про приведенного человека («За приведенного клиента — 500 ₽, комиссии нет») это та же выплата
_BROUGHT = re.compile(
    r"^за\s|\bваша?\s+(?:выгода|доход|заработок)\b|"
    r"\b(?:приведен\w*|привлечен\w*|приглашен\w*|друга|регистраци\w*|партнер\w*|агент(?:ам|у)\b|"
    # призыв привести человека: «Приведите клиента», «Рекомендуйте нас»; «приглашаем на замер» сюда не входит
    r"(?:привед(?:и|ите|ете|ешь|ет)|привод(?:и|ите)|приглас(?:и|ите|ишь|ит)|приглаш(?:ай|айте|аете)|"
    r"(?:по)?рекоменду(?:й|йте|ете))\b)")
# сама услуга про выплаты, программы и требования: «Разработка партнерской программы — 50 000 ₽»
_SERVICE_VERB = re.compile(
    r"\b(?:расчет\w*|учет\w*|автоматизаци\w*|проверк\w*|сопровождени\w*|разработк\w*|создани\w*|настройк\w*|"
    r"запуск\w*|внедрени\w*|аудит\w*|анализ\w*|подготовк\w*)\s+$")
# пояснения о работе сервиса и баллах: не условия оплаты и не факты о компании
_SERVICE_NOTES = re.compile(
    r"^(?:кредитами|баллами|бонусами)\s+(?:можно\s+)?оплатить\s+до\s+\d+\s*%|"
    r"^эти\s+шаги\s+бесплатны[.!]?$|"
    r"\bдоставка\s+во\s+[«\"]?входящие\b|"
    r"^что\s+входит\s+в\s+(?:сервис|пакет|тариф|стоимость)[.!]?$")
# Порог оборота или дохода. Сама сумма порога не цена, но за ней часто стоит цена услуги:
# «ООО с оборотом до 5 млн ₽ — 15 000 ₽ в месяц». Формы «о доходах», «учет доходов» это название услуги.
_AMOUNT = (r"(?:" + _PRICE_NUM + r")(?:\s*(?:тыс|млн|млрд|миллион\w*|миллиард\w*)\b\.?)?(?:\s*" + _CURRENCY + r")?")
_THRESHOLD_SUBJECT = (r"(?:выручк(?:а|ой|е|у)|оборот(?:ом|е|ы)?|доход(?:ом|е)?|контракт(?:ами|ы)|"
                      r"сумма\s+контракта)")
_THRESHOLD = re.compile(
    r"(?i)\b(?:"
    + _THRESHOLD_SUBJECT + r"\s+(?:"
    r"от\s+" + _AMOUNT + r"\s*до\s+|"
    r"(?:от|до|свыше|больше|меньше|(?:не\s+)?(?:более|менее|выше|ниже))\s+|"
    r"(?:" + _PRICE_NUM + r")\s*[—–-]\s*(?=[\d\s.,]+(?:тыс|млн|млрд|миллион|миллиард))|)"
    # «Доход — 45000 рублей» целиком, но не «Справка о доходах — 1500 рублей»
    r"|(?<![а-яё]\s)(?:(?:наш\w*|годов\w*|месячн\w*)\s+)?(?:выручка|оборот|доход)\s*[:—–-]\s*(?:(?:от|до)\s+)?"
    r")" + _AMOUNT + r"(?:\s*(?:в|за)\s+(?:месяц|год|квартал)\b)?")


def _foreign_offer(text: str) -> bool:
    """Предмет строки это выплата партнеру, пример или порог отбора, а не услуга компании."""
    normalized = _low(text)
    payout_text = normalized if _BROUGHT.search(normalized) else _NO_PAYOUT.sub(" ", normalized)
    if _REFERRAL.search(normalized) and _PAYOUT.search(payout_text):
        return True
    discount = _STAFF_DISCOUNT.search(normalized)
    if discount:
        before = normalized[:discount.start()].rstrip()
        addendum = before.endswith((",", ";")) and PRICE_RE.search(before) and not _ORDER_SUM.search(before)
        if not addendum and not _SERVICE_VERB.search(normalized[:discount.start()]):
            return True
    return any(not _SERVICE_VERB.search(normalized[:match.start()])
               for pattern in _FOREIGN_SUBJECTS for match in pattern.finditer(normalized))


def _price_match(text: str):
    """Первая сумма строки, которая не является порогом оборота или дохода."""
    spans = [m.span() for m in _THRESHOLD.finditer(text)]
    for m in PRICE_RE.finditer(text):
        if not any(start < m.end() and m.start() < end for start, end in spans):
            return m
    return None


def _offer_parts(sentence: str) -> list[str]:
    """Предложение целиком либо, если часть между точками с запятой про чужое, только остальные части дословно."""
    if ";" not in sentence or not _foreign_offer(sentence):
        return [sentence]
    return [part.strip() for part in sentence.split(";") if part.strip()]


def _rule_prices(pages: list[Page], out: Facts):
    order = sorted(pages, key=lambda p: (0 if "prices" in p.kinds else 1 if "services" in p.kinds else 2))
    for page in order:
        if not _usable(page) or page.kind not in PRICE_KINDS:
            continue
        rows: dict[int, list[Line]] = {}
        for ln in page.lines:
            if ln.source == "block" and ln.row is not None:
                rows.setdefault(ln.row, []).append(ln)
        prev: Line | None = None
        heading: Line | None = None
        for ln in page.lines:
            if ln.faq or (ln.boiler and not page.home):
                continue
            if ln.source == "heading":
                heading = ln
                prev = None
                continue
            text = ln.text
            if ln.foreign_offer or "?" in text:
                prev = ln
                continue
            only = _price_only(text)
            if only is None and FREE_RE.match(text) and (ln.row is not None or prev is not None):
                only = text  # «Аудит | Бесплатно»: цена словом в ячейке или строкой под названием
            if only is not None:
                item_line = None
                if ln.row is not None:
                    cells = [c for c in rows.get(ln.row, []) if c is not ln and _price_only(c.text) is None]
                    item_line = cells[0] if cells else None
                elif prev is not None and prev.source == "block" and _price_only(prev.text) is None \
                        and len(_words(prev.text)) <= 12 and not prev.row:
                    item_line = prev
                elif heading is not None and _is_service_heading(heading.text):
                    item_line = heading
                if item_line is not None and _words(item_line.text) \
                        and not _foreign_offer(item_line.text):
                    item = _bare(item_line.text)
                    _add_price(out, page, item, only, "%s: %s" % (item, only), [item_line.text, text],
                               "price_pair")
                prev = ln
                continue
            for sent in (part for sentence in sentences(text) for part in _offer_parts(sentence)):
                if _GUARANTEE_RE.search(sent) or _CONDITION_RE.search(sent) or _foreign_offer(sent):
                    continue
                m = _price_match(sent)
                if not m:
                    continue
                item = _item_before(sent, m)
                if not _words(item):
                    continue
                if len(sent) > MAX_QUOTE:
                    continue
                _add_price(out, page, item, m.group(0), _bare(sent), [sent], "price_line")
            prev = ln
        # Строки «позиция — цена» внутри строки таблицы, где обе части в одной ячейке, разобраны выше.


def _price_sig(text: str) -> tuple:
    return tuple(re.sub(r"\s", "", n) for n in re.findall(_PRICE_NUM, text))


def _add_price(out: Facts, page: Page, item: str, price: str, value: str, quotes: list[str], rule: str):
    regs = regions_in(item)
    item_key = stem_key(item) - set(query_norm.stems(_words(" ".join(regs))))
    reg_stems = set()
    for r in regs:
        reg_stems |= {b for b, _f in places()._bases(r)}
    item_key = frozenset(s for s in item_key if not any(s.startswith(b) for b in reg_stems))
    nums_in_item = " ".join(numbers(item))
    group = "price|%s|%s|%s" % (" ".join(sorted(item_key)), nums_in_item, ",".join(sorted(regs)))
    sig = _price_sig(price) or (_low(price),)
    key = group + "|" + " ".join(sig)
    fact = out.add("price_note", "price", value, quotes, page, rule, key=key, group_key=group)
    if fact is not None:
        fact["_sig"] = sig


def _rule_conditions(pages: list[Page], out: Facts):
    for page in pages:
        if not _usable(page) or page.kind not in PRICE_KINDS:
            continue
        money_page = bool(page.kinds & {"prices", "payment", "delivery"})
        for section in _pricing_sections(page):
            for label, term in _deferred_pairs(section):
                if _foreign_offer(label.text + " " + term.text):
                    continue
                out.add("price_note", "condition", "%s: %s" % (_bare(label.text), _bare(term.text)),
                        [label.text, term.text], page, "condition_pair")
        for ln in _content_lines(page, headings=False):
            if ln.foreign_offer:
                continue
            parts = [part for sentence in sentences(ln.text) for part in _offer_parts(sentence)]
            for index, sent in enumerate(parts):
                if _foreign_offer(sent) or _SERVICE_NOTES.search(_low(sent)):
                    continue
                if "?" in sent or len(_words(sent)) < 3 or len(sent) > MAX_QUOTE or _GUARANTEE_RE.search(sent):
                    continue
                # Упоминание доставки само по себе не сообщает условий заказа.
                if re.search(r"(?i)доставк\w*|\bdelivery\b|\bshipping\b", sent) and not re.search(
                        r"(?i)\d|бесплатн\w*|\bfree\b|\bпри\b|\bдо\b|\bот\b|день|час|срок|"
                        r"включ\w*|стоимост\w*|\bwithin\b|\bunder\b", sent):
                    continue
                if _CONDITION_RE.search(sent) or (money_page and _FREE_WORD.search(sent)):
                    following = parts[index + 1] if index + 1 < len(parts) else ""
                    if (following and not _foreign_offer(following) and _FREE_WORD.search(following)
                            and sent + " " + following in ln.text and len(sent + " " + following) <= MAX_QUOTE
                            and re.search(r"(?i)стоимост\w*\s+зависит|price\s+depends", sent)):
                        combined = sent + " " + following
                        out.add("price_note", "condition", _bare(combined), [combined], page, "condition")
                    else:
                        out.add("price_note", "condition", _bare(sent), [sent], page, "condition")


def _rule_experience(pages: list[Page], home: Page | None, out: Facts):
    used: set[str] = set()
    years_found = set()
    for page in pages:
        if not _usable(page) or "contacts" in page.kinds:
            continue
        for ln in _fact_lines(page):
            for sent in sentences(ln.text):
                if "?" in sent or len(sent) > MAX_QUOTE or _foreign_offer(sent):
                    continue
                m = _SINCE_RE.search(sent)
                if m and (_SINCE_CONTEXT.search(sent) or ln.source == "heading" or ln.tag == "li"):
                    year = m.group(1)
                    value = _bare(m.group(0))
                    if out.add("experience", "experience", value, [sent], page, "since_year", key="since:" + year):
                        years_found.add(year)
                    used.add(sent)
                m = _YEARS_RE.search(sent)
                if m and not _SINCE_RE.search(sent):
                    out.add("experience", "experience", _bare(sent), [sent], page, "years_experience",
                            key="years:" + " ".join(numbers(m.group(0))))
                    used.add(sent)
                limits = [t.span() for t in _THRESHOLD.finditer(sent)]
                for m in _COUNT_RE.finditer(sent):
                    if any(start <= m.start() < end for start, end in limits):
                        continue  # «с выручкой более 60 млн ₽»: порог тарифа, а не опыт компании
                    end = _clause_end(sent, m.end())
                    start = m.start()
                    value = sent[start:end].strip()
                    if ln.tag == "li" and _bare(sent).lower().startswith(m.group(0)[:5].lower()):
                        value = _bare(sent)
                    out.add("experience", "experience", value, [sent], page, "count",
                            key="count:" + re.sub(r"\D", "", m.group(1)))
                    used.add(sent)
                m = _STAFF_RE.search(sent)
                if m:
                    end = _clause_end(sent, m.end())
                    out.add("experience", "experience", sent[:end].strip(), [sent], page, "staff",
                            key="staff:" + " ".join(numbers(m.group(0))))
                    used.add(sent)
                if _CAPACITY_RE.search(sent) and not re.search(r"(?i)(?<![а-яё])не\s", sent):
                    out.add("experience", "experience", _bare(sent), [sent], page, "capacity",
                            key="capacity:" + " ".join(numbers(sent)))
                    used.add(sent)
    for page in pages:  # дата основания из JSON-LD, если в тексте того же года нет
        for obj in page.ld:
            founded = obj.get("foundingDate") if obj.get("group") == "org" else None
            m = re.match(r"((?:18|19|20)\d{2})", founded or "")
            if m and m.group(1) not in years_found:
                out.add("experience", "experience", m.group(1), [founded], page, "ld_founding",
                        key="since:" + m.group(1))
    return used


def _guarantee_parts(sent: str) -> list[str]:
    """«Гарантия на все работы 3 года, на электромонтаж 5 лет»: две гарантии, если каждая часть со своим сроком."""
    parts = [p.strip() for p in re.split(r",\s+(?=на\s|for\s)", _bare(sent)) if p.strip()]
    dur = re.compile(r"(?i)\d+\s*(?:лет|года|год|месяц\w*|мес|years?|months?|days?)")
    if len(parts) > 1 and all(dur.search(p) for p in parts):
        return parts
    return [_bare(sent)]


def _rule_facts(pages: list[Page], used: set[str], out: Facts):
    pref = {"guarantee": 0, "documents": 1, "about": 2}
    order = sorted(pages, key=lambda p: min([pref.get(k, 3) for k in p.kinds] or [3]))
    for page in order:
        if not _usable(page) or "contacts" in page.kinds:
            continue
        guarantee_page = "guarantee" in page.kinds
        for ln in _fact_lines(page):
            if ln.source == "heading" and len(_words(ln.text)) <= 3:
                continue
            if ln.source == "heading" and "," in ln.text:
                continue  # перечень тем заголовка не подтверждает каждое утверждение
            for sent in sentences(ln.text):
                if ("?" in sent or len(sent) > MAX_QUOTE or len(_words(sent)) < 2
                        or _DOC_LISTING.search(sent) or _foreign_offer(sent) or _SERVICE_NOTES.search(_low(sent))):
                    continue
                if "©" in sent or sent.lstrip().startswith("("):
                    continue
                match = _RESTRICTION_RE.search(sent)
                if match:
                    if "(" in sent[:match.start()] or (ln.source == "heading" and ":" not in sent):
                        continue  # пояснение в скобках и заголовок раздела не являются отдельным фактом
                    if len(_words(sent[:match.start()])) > 8:
                        continue
                    # Не отрываем исключения, сроки и условия от ограничения. Убираем только
                    # отдельную датировку примера, чтобы не выдавать ее за дату компании.
                    value = re.split(r"(?i),\s*(?:данные (?:кейса|примера)|информация в примере) на "
                                     r"\d{1,2}[./-]\d{1,2}[./-]\d{4}\.?$", sent)[0]
                    out.add("facts", "condition", _bare(value), [sent], page, "restriction")
                    continue
                if _GUARANTEE_RE.search(sent) or (guarantee_page and ln.source == "block" and len(_words(sent)) >= 4):
                    for part in _guarantee_parts(sent):
                        out.add("facts", "guarantee", part, [sent], page, "guarantee",
                                key="guarantee|" + " ".join(sorted(stem_key(part))) + "|" + " ".join(numbers(part)))
                    continue
                m = _LICENSE_RE.search(sent)
                if m and _THRESHOLD.search(sent):
                    continue  # «Предприятия в СРО с выручкой от 70 млн ₽»: отбор компаний, а не допуск самой
                if m:
                    ident = re.search(r"(?i)(ГОСТ\s*[\d.\-]+|ISO\s*[\d:]+|СРО)", sent)
                    key = "license|" + (re.sub(r"\s", "", ident.group(1)).upper() if ident else
                                        " ".join(sorted(stem_key(sent))))
                    value = re.sub(r"(?i)^(?:компания|организация|предприятие)\s+является\s+", "", _bare(sent))
                    out.add("facts", "license", value, [sent], page, "license", key=key)
                    continue
                m = _ACHIEVEMENT_RE.search(sent)
                if m and sent not in used:
                    clause = _bare(sent)
                    parts = [p.strip() for p in re.split(r",\s+", clause)]
                    if len(parts) > 1:
                        for p in parts:
                            if _ACHIEVEMENT_RE.search(p):
                                clause = p
                                break
                    out.add("facts", "achievement", clause, [sent], page, "achievement")


# ---- частые вопросы и примеры работ: то, чего нет в чужих статьях

# общая справка и зазывные вопросы («Боитесь переплатить?»): о компании они не говорят
_EMPTY_QUESTION = re.compile(
    r"(?i)^(?:что\s+такое|что\s+значит|чем\s+отлича\w*|зачем|what\s+is|why)\b|не\s+нашли|(?:остались|есть|появились)\s+вопрос|"
    r"^(?:боитесь|хотите|устали|надоел\w*|готовы|ищете|мечтаете|планируете|need|want|ready|looking)\b")
_INVITE = re.compile(
    r"(?i)(?<![а-яёa-z])(?:оставьте|позвоните|напишите|свяжитесь|закажите|перезвоним|call\s+us|contact\s+us)")
# сумму без знака рубля от срока не отличить, а цены разбирают свои правила
_MONEY_TALK = re.compile(
    r"(?i)стоит|стоимост|(?<![а-яё])цен[аыуе]?(?![а-яё])|тариф|(?<![а-яё])тыс(?:яч\w*)?(?![а-яё])|скидк|бюджет|потрат|"
    r"доплат|\bcost|\bprice|\bbudget|"
    # число от тысячи, за которым не названо, чего столько: «от 5000.», «1500 за выезд»; год не сумма
    r"(?<![\d.,])(?!(?:19|20)\d\d(?!\d))(?:\d{1,3}(?:[ \u00a0]\d{3})+|\d{4,})(?![\d.,]*\d)"
    r"\s*(?:[^\w\s]|$|(?:за|и|в|на|с|по|при)\b)")
# ответ о самой компании: число или речь от своего лица
_OWN_WORDS = re.compile(
    r"(?i)\d|(?<![а-яёa-z])(?:мы|нас|нам|нами|наш\w*|we|our|(?:дела|работа|выезжа|бер|принима|предоставля|да|привоз|"
    r"отправля|использу|заключа|составля|помога|начина|оформля|провод|постав)(?:ем|ём|им))(?![а-яёa-z])")
_CASE_PART = re.compile(  # раздел внутри одного примера, а не его название
    r"(?i)^(?:задача|цель|проблема|решение|результат\w*|итог\w*|что\s+(?:сделали|было)|как\s+(?:делали|было)|о\s+проекте|"
    r"ход\s+работ|этапы|task|solution|results?|challenge)\b")
_NOT_CASE = re.compile(  # заголовок страницы, а не пример: «Почему выбирают нас», «Что говорят клиенты»
    r"(?i)^(?:что|как|почему|зачем|кто|где|когда|сколько|why|how|what)\b|отзыв|клиент|преимуществ|каталог|(?<![а-яё])наш|"
    r"(?<![а-яё])нас(?![а-яё])|review|testimonial")
_NEIGHBOURS = re.compile(r"(?i)похожи|другие|related|similar")  # дальше на странице примера чужие примеры
_FOOTER = re.compile(
    r"(?i)^(?:опубликован|обновлен|показать|загрузить|смотреть|читать)|\d\s+просмотр|"
    r"©|права\s+защищен|all\s+rights|\d{4}\s*[-–—]\s*\d{4}")
# чужая компания, человек или сайт: их согласия у нас нет, а отличить «Ивановых» от «Яндекса» правило не может
_OTHER_NAME = re.compile(
    r"[«\"“„][A-ZА-ЯЁ]|(?<![А-Яа-яЁё])(?:ООО|ОАО|ЗАО|ПАО|АО|ИП)(?![А-Яа-яЁё])|\w\.(?i:ru|рф|com|net|org|su)\b")
_NAME_WORD = re.compile(r"[^\W\d_]+(?:[-'’][^\W\d_]+)*")
_AREA = re.compile(r"\s+(?:район\w*|област\w*|кра[йяе]|округ\w*|республик\w*)(?![а-яё])")
_POLITE = re.compile(r"Ва[сшм]\w*|Вы")


def _names(text: str) -> bool:
    """В строке есть чужое имя: слово с большой буквы внутри предложения (кроме мест, сокращений и «Вы») или латиница с
    большой буквы в начале русской строки."""
    if _OTHER_NAME.search(text):
        return True
    known = stem_key(" ".join(regions_in(text)))
    russian = re.search(r"[а-яё]", text)
    for sent in sentences(text):
        for n, m in enumerate(_NAME_WORD.finditer(sent)):
            word = m.group(0)
            if not word[0].isupper() or word.isupper() and len(word) <= 5 or _POLITE.fullmatch(word):
                continue
            if n == 0 and not (russian and word[0].isascii()):
                continue
            if _AREA.match(sent, m.end()) or stem_key(word) <= known:
                continue
            return True
    return False


def _answer_ends(reply: Line, after: Line | None, lost: tuple) -> bool:
    """Ответ кончился на этом абзаце: дальше заголовок, новый вопрос, подвал или конец страницы. Сомнение решается в
    пользу продолжения. lost: строки, отброшенные отбором сразу за ответом. Если на страницах повторяется и сам
    ответ, это общий раздел вопросов, а не подвал."""
    if lost:
        return lost[0] == "heading"
    return (after is None or after.source == "heading" or after.boiler and not reply.boiler or after.text.endswith("?")
            or after.tag == "dt")


def _rule_answers(pages: list[Page], out: Facts):
    """Вопрос со страницы вопросов или из раздела вопросов и ответ под ним: одним абзацем и целиком. От длинного ответа
    часть не берем: «это не так» и «только для постоянных» стоят в конце."""
    left = MAX_PAIRS
    for page in pages:
        if page.product or page.kinds & {"blog", "reviews", "legal"}:
            continue
        for ask, reply, after in zip(page.lines, page.lines[1:], [*page.lines[2:], None], strict=False):
            question, answer = ask.text, reply.text
            if not (ask.faq or page.kind == "faq"):
                continue
            if (not left or not question.endswith("?") or len(sentences(question)) > 1 or reply.source != "block"
                    or reply.lost or not _answer_ends(reply, after, after.lost if after else page.lost)
                    or not 3 <= len(question.split()) <= 25 or _EMPTY_QUESTION.search(question)
                    or not 3 <= len(answer.split()) or len(answer) > MAX_QUOTE or "?" in answer):
                continue
            pair = "%s %s" % (question, answer)
            if (not _OWN_WORDS.search(answer) or _INVITE.search(answer) or PRICE_RE.search(answer)
                    or re.search(r"\d", answer) and _MONEY_TALK.search(pair) or _names(question) or _names(answer)
                    or len(pair) > MAX_VALUE or _foreign_offer(question) or _foreign_offer(answer)
                    or any(covered(answer, f["quotes"]) for f in out.items if f["sensitive"])):
                continue
            left -= out.add("facts", "answer", pair, [question, answer], page, "faq_answer",
                            key="answer|" + _low(question)) is not None


def _case_lines(page: Page):
    """(название примера, строка под ним). На отдельной странице примера название в h1, прочие заголовки либо его
    разделы («Результат»), либо не о нем («Похожие проекты»). Отброшенный заголовок был чьим-то названием: до
    следующего названия строки ничьи."""
    main = title = None
    for ln in page.lines:
        neighbours = ln.source == "heading" and _NEIGHBOURS.search(ln.text)
        if "heading" in ln.lost or neighbours:
            main = title = None
        if ln.source != "heading":
            if title and not (ln.boiler or ln.faq):
                yield title, ln
        elif _CASE_PART.search(ln.text):
            title = main if page.depth > 1 else title
        else:
            named = (not neighbours and len(ln.text.split()) > 1 and "?" not in ln.text and not _kind_of_text(ln.text)
                     and not _NOT_CASE.search(ln.text) and (page.depth < 2 or ln.level == 1))
            title = ln.text if named else None
            main = main or title


def _rule_cases(pages: list[Page], out: Facts):
    """Название примера работ и первая фраза с числом под ним. Без сумм, имен людей и чужих компаний."""
    left = MAX_PAIRS
    for page in pages:
        if page.kind != "cases" or page.product:
            continue
        for title, ln in _case_lines(page):
            for sent in sentences(ln.text):
                value = "%s: %s" % (_bare(title), sent)
                if (not left or not re.search(r"\d", sent) or len(sent.split()) < 4 or len(sent) > MAX_QUOTE
                        or "?" in sent or PRICE_RE.search(value) or _MONEY_TALK.search(sent) or _FOOTER.search(sent)
                        or _COUNT_RE.search(sent) or _foreign_offer(sent) or _names(title) or _names(sent)):
                    continue
                left -= out.add("experience", "case", value, [title, sent], page, "case",
                                key="case|" + _low(title)) is not None
                break


# ---- адреса страниц-источников

def _rule_sources(pages: list[Page], out: Facts):
    paths = {p.path for p in pages}
    for page in pages:
        kinds = [k for k in SOURCE_KINDS if k in page.kinds]
        if not kinds or page.product or not page.blocks():
            continue  # пустая страница (сайт в браузере) не источник
        if page.depth > 1:
            parent = "/" + page.path.strip("/").split("/")[0] + "/"
            if parent in paths or parent.rstrip("/") in paths:
                continue
        quote = page.h1() or (page.title_text if page.title_text else None)
        if "faq" in kinds and page.home:
            quote = next((h.text for h in page.headings() if _kind_of_text(h.text) == "faq"), quote)
        if quote:
            out.add("sources", "source_page", page.path, [quote], page, "page_kind:" + kinds[0], key=page.path)


# ---- предложено системой: тематика, аудитория, стиль

def _rule_topic(home: Page | None, out: Facts, services: list[dict], pages: list[Page]):
    if home is None:
        return
    h1 = home.h1() or (re.split(r"\s+[|—–-]\s+", home.title_text)[0] if home.title_text else None)
    if h1:
        value = h1
        regs = regions_in(h1)
        if regs:
            m = re.search(r"(?i)\s+(?:в|по|in)\s+\S", h1)
            if m and m.start() > 3:
                value = h1[:m.start()]
        out.add("topic", "topic", value, [h1], home, "home_h1", status="suggested")
    # признак в названии услуги: факт со страницы этой услуги, цитата это строка той страницы (инвариант 8.1)
    by_path = {p.path: p for p in pages}
    texts = [(t, home) for t in (h1, home.meta) if t]
    texts += [(f["quotes"][0], by_path[f["page_path"]]) for f in services if f["page_path"] in by_path]
    for area, patterns in data.YMYL.items():
        rx = re.compile("(?i)" + "|".join(patterns))
        for text, page in texts:
            if rx.search(text):
                out.add("topic", "topic", area, [text], page, "ymyl", status="needs_input", key="ymyl:" + area)
                break


def _rule_audience(pages: list[Page], out: Facts):
    for label, patterns in data.AUDIENCE.items():
        rx = re.compile("(?i)" + "|".join(patterns))
        for page in pages:
            if not _usable(page) and not page.home:
                continue
            hits = [ln.text for ln in _content_lines(page) if rx.search(ln.text)]
            if page.home and page.meta and rx.search(page.meta) and not hits:
                hits = [page.meta]
            if hits:
                out.add("audience", "audience", label, hits[:2], page, "audience_markers", status="suggested",
                        key="audience:" + label)
                break


_PRON_FRIENDLY = re.compile(r"(?i)(?<![а-яё])(?:ты|тебя|тебе|твой|твоя|твои)(?![а-яё])")
_PRON_ANY = re.compile(r"(?i)(?<![а-яёa-z])(?:мы|нас|нам|наш\w*|вы|вас|вам|ваш\w*|we|our|us|you|your)(?![а-яёa-z])")
_YOU = re.compile(r"(?i)\b(?:you|your)\b")


def _rule_tone(home: Page | None, out: Facts):
    if home is None:
        return
    lines = [ln.text for ln in _content_lines(home)]
    if not lines:
        return
    joined = " ".join(lines)
    you = [t for t in lines if _YOU.search(t)]
    friendly = [t for t in lines if _PRON_FRIENDLY.search(t)]
    if friendly or (home.lang == "en" and len(you) >= 2) or joined.count("!") >= 2:
        quote = (friendly or you or [t for t in lines if "!" in t] or lines)[-1]
        out.add("tone", "tone", data.TONE_FRIENDLY, [quote], home, "tone_friendly", status="suggested", key="tone")
    elif not _PRON_ANY.search(joined):
        quote = next((t for t in lines if len(_words(t)) >= 5), lines[0])
        out.add("tone", "tone", data.TONE_OFFICIAL, [quote], home, "tone_official", status="suggested", key="tone")
    else:
        quote = next((t for t in lines if _PRON_ANY.search(t)), lines[0])
        out.add("tone", "tone", data.TONE_CALM, [quote], home, "tone_calm", status="suggested", key="tone")


# ---------------------------------------------------------------- противоречия цен и итог

def _conflicts(facts: list[dict]):
    groups: dict[str, list[dict]] = {}
    for f in facts:
        if f["field"] == "price_note" and f["kind"] == "price":
            groups.setdefault(f["group_key"], []).append(f)
    for items in groups.values():
        if len({f.get("_sig") for f in items}) > 1:
            for f in items:
                f["status"] = "needs_input"
    for f in facts:
        f.pop("_sig", None)


def extract(pages: list[dict], probe: dict | None = None) -> dict:
    """Факты о компании из захватов страниц (контракт 8.1 плана). Не бросает исключений на данных сайта."""
    dropped = {"pii": 0, "injection": 0, "long": 0}
    prepared = [p for p in (_prepare(c, dropped) for c in (pages or ())) if p is not None]
    _mark_boilerplate(prepared)
    _nav_kinds(prepared)
    home = next((p for p in prepared if p.home), None)
    out = Facts()
    _rule_company(prepared, home, out)
    _rule_services(prepared, home, out)
    _rule_regions(prepared, home, out)
    _rule_prices(prepared, out)
    _rule_conditions(prepared, out)
    used = _rule_experience(prepared, home, out)
    _rule_facts(prepared, used, out)
    _rule_sources(prepared, out)
    _rule_topic(home, out, [f for f in out.items if f["field"] == "services"], prepared)
    _rule_audience(prepared, out)
    _rule_tone(home, out)
    _rule_answers(prepared, out)  # последними: в пределе MAX_FACTS прочее важнее
    _rule_cases(prepared, out)
    _conflicts(out.items)
    kinds: dict[str, list[str]] = {}
    for p in prepared:
        for k in sorted(p.kinds | ({"home"} if p.home else set())):
            kinds.setdefault(k, []).append(p.path)
    script_site = bool(home is not None and home.words < SCRIPT_SITE_WORDS and home.scripts > 0)
    if home is None and prepared:
        first = prepared[0]
        script_site = first.words < SCRIPT_SITE_WORDS and first.scripts > 0
    return {"facts": out.items[:MAX_FACTS], "page_kinds": kinds, "dropped": dropped, "script_site": script_site}
