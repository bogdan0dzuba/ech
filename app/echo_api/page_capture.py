"""Захват видимого текста страницы для «О компании» (пакет П1 плана docs/COMPANY-PROFILE.md, раздел 4.1, решение 935).

audit_crawl.crawl(capture="profile") вызывает capture() для каждой прочитанной HTML-страницы и складывает результат
в crawl["captures"]. Это PageCapture контракта 8.1 плана: заголовок, описания, заголовки h1-h3, блоки видимого текста,
ссылки меню, разобранные объекты JSON-LD разрешенных типов, язык. Сверх контракта (нужно правилам П1, П2 их не читает):
`pos` у заголовков и блоков (порядок строки на странице, общий счет), `row` у ячеек таблицы (номер строки таблицы),
`meta` (description и og:description), `words` (слов видимого текста), `scripts` (скриптов с адресом), `cut`
(захват обрезан пределом). Тег блока: p, li, td, th, dd, dt или div (текст вне этих элементов).

Не захватываются (раздел 4.1): script, style, noscript, template, svg, комментарии, поля форм (input, textarea,
select, option, button), элементы с атрибутом hidden, aria-hidden="true", со встроенным стилем display:none,
visibility:hidden или font-size:0 и все внутри них. Текст, скрытый классом CSS, выносом за экран или цветом, без
браузера не распознать: он захватывается как видимый (известный предел, защита в разделе 7.3 плана).

Из JSON-LD берется только белый список свойств раздела 4.3 (name, alternateName, description, areaServed, город,
регион и страна адреса, foundingDate, priceRange, у предложений name, price, priceCurrency, priceSpecification.price,
у каталога имена позиций); телефон, почта, улица, индекс, основатель, сотрудники, отзывы, авторы, контакты и ссылки
на профили не читаются вообще: их нет даже в захвате.

Пределы: 300 блоков по 600 знаков (длиннее: блок помечается long и правилами отбрасывается), 20 000 знаков текста на
страницу; предел 300 000 знаков на запуск держит обход (audit_crawl.MAX_CAPTURE_RUN). Текст захвата в базу не пишется.
"""
from __future__ import annotations

import html.parser
import json
import re
import urllib.parse

MAX_BLOCKS = 300
MAX_BLOCK = 600
MAX_PAGE_TEXT = 20_000
MAX_HEADINGS = 60
MAX_NAV = 200
MAX_LD_OBJECTS = 40
MAX_LD_RAW = 65_536
MAX_LD_SCRIPTS = 10
MAX_TITLE = 500
MAX_META = 1000
MAX_HREF = 500
MAX_DEPTH = 256  # открытых тегов: глубже страница не захватывается (cut)

BLOCK_TAGS = frozenset({"p", "li", "td", "th", "dd", "dt"})
HEAD_TAGS = frozenset({"h1", "h2", "h3"})
SKIP_TAGS = frozenset({"script", "style", "noscript", "template", "svg", "textarea", "select", "option", "button",
                       "iframe", "object", "canvas", "math", "head"})
VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr",
                  "param", "keygen"})
# границы строки: текст до и после такого элемента это разные строки (ссылки и выделение внутри строки не рвут ее)
BOUNDARY = BLOCK_TAGS | HEAD_TAGS | frozenset({
    "h4", "h5", "h6", "div", "section", "article", "aside", "main", "header", "footer", "nav", "ul", "ol", "dl",
    "table",
    "thead", "tbody", "tfoot", "tr", "form", "blockquote", "figure", "figcaption", "address", "pre", "hr", "body",
    "details", "summary", "label", "caption", "fieldset", "legend", "menu", "html"})
# незакрытый элемент закрывается следующим таким же (<li>один<li>два) и, у p, началом блочного элемента
AUTO_CLOSE = frozenset({"p", "li", "dt", "dd", "td", "th", "tr"})
NAV_ZONES = frozenset({"nav", "header", "footer"})
# выделение внутри слова не рвет его; граница остальных строчных элементов (ссылка, кнопка, span) это пробел:
# <a>Войти</a><a>Аудит</a> не склеивается в «ВойтиАудит»
GLUE = frozenset({"b", "i", "em", "strong", "u", "mark", "sup", "sub", "small", "abbr", "code", "s", "q", "wbr",
                  "nobr"})
# Скрытие во встроенном стиле самого элемента (видно в атрибуте без браузера). Скрытое классом CSS не распознается.
_ZERO = r"-?(?:0+(?:\.0*)?|\.0+)(?:px|em|rem|pt|%|vh|vw)?\s*(?:!important\s*)?(?:;|$)"
_HIDDEN_STYLE = re.compile(
    r"(?:^|[;\s])(?:display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse)|font-size\s*:\s*" + _ZERO
    + r"|opacity\s*:\s*" + _ZERO + r"|clip\s*:\s*rect\(\s*0|clip-path\s*:\s*inset\(\s*50%"
    + r"|text-indent\s*:\s*-\d{3,}|(?:left|top|right|margin-left|margin-top)\s*:\s*-\d{3,}"
    + r"|transform\s*:\s*scale\(\s*0(?:\.0*)?\s*(?:,\s*0(?:\.0*)?\s*)?\))", re.I)
# нулевой или однопиксельный блок с обрезкой (обычный visually-hidden: width:1px;height:1px;overflow:hidden)
_ZERO_BOX = re.compile(r"(?:^|[;\s])(?:max-)?(?:height|width)\s*:\s*(?:" + _ZERO + r"|1px\s*(?:!important\s*)?(?:;|$))",
                       re.I)
_OVERFLOW_HIDDEN = re.compile(r"overflow(?:-[xy])?\s*:\s*hidden", re.I)


def hidden_style(style: str) -> bool:
    """Встроенный стиль прячет элемент: display:none, visibility:hidden, нулевые шрифт или прозрачность, обрезка,
    вынос за экран, нулевая высота или ширина вместе с overflow:hidden."""
    if not style:
        return False
    s = style.strip()
    return bool(_HIDDEN_STYLE.search(s) or (_ZERO_BOX.search(s) and _OVERFLOW_HIDDEN.search(s)))

# JSON-LD: разрешенные типы и свойства (раздел 4.3 плана)
ORG_TYPES = frozenset({"Organization", "Corporation", "LocalBusiness", "OnlineBusiness", "OnlineStore", "Store",
                       "ProfessionalService", "HomeAndConstructionBusiness", "MedicalOrganization",
                       "EducationalOrganization", "NGO", "SportsOrganization",
                       # подтипы LocalBusiness без общего окончания
                       "Dentist", "Physician", "Optician", "Pharmacy", "Hospital", "VeterinaryCare", "Attorney",
                       "Notary", "Plumber", "Electrician", "Locksmith", "HousePainter", "MovingCompany", "AutoRepair",
                       "AutoWash", "Florist", "HealthClub", "DaySpa", "ChildCare", "Preschool", "DryCleaningOrLaundry",
                       "RealEstateAgent", "Winery", "Brewery", "BarOrPub", "Hostel", "Motel", "Resort",
                       "TattooParlor", "SelfStorage", "CollegeOrUniversity"})
ORG_SUFFIXES = ("Business", "Store", "Organization", "Service", "Agency", "Restaurant", "Clinic", "School", "Shop",
                "Center", "Salon", "Contractor", "Dealer", "Studio", "Office", "Hotel", "Cafe", "Bakery")
ITEM_TYPES = {"Service": "service", "Product": "product", "Offer": "offer", "AggregateOffer": "offer",
              "OfferCatalog": "catalog", "FAQPage": "faq"}
# по каким свойствам спускаться к вложенным объектам: только к предложениям и каталогу, не к людям и отзывам
DESCEND = ("@graph", "makesOffer", "hasOfferCatalog", "itemListElement", "itemOffered", "offers", "item",
           "department", "subOrganization", "hasOffer")
NOT_PERSON = frozenset({"Person", "Review", "Rating", "AggregateRating", "ContactPoint", "ImageObject"})


def norm(text: str) -> str:
    return " ".join(text.split())


# Пробел на границе строчного тега (span, a): «<span>А</span><span>Б</span>» не склеивается в «АБ», но и не дает
# «ссылкой .» перед знаком препинания и «( слово» после открывающей скобки.
SOFT = "\ue000"
_SOFT_RUN = re.compile(SOFT + "{2,}")
_SOFT_BEFORE = re.compile(SOFT + r"(?=[.,;:!?»)\]…%])")
_SOFT_AFTER = re.compile(r"(?<=[(«\[])" + SOFT)


def _soft_spaces(text: str) -> str:
    text = _SOFT_RUN.sub(SOFT, text)  # цепочки уже схлопнуты в _soft; здесь на случай SOFT в тексте страницы
    return _SOFT_AFTER.sub("", _SOFT_BEFORE.sub("", text)).replace(SOFT, " ")


def _types(node: dict) -> list[str]:
    t = node.get("@type")
    names = [t] if isinstance(t, str) else t if isinstance(t, list) else []
    return [n.rsplit("/", 1)[-1] for n in names if isinstance(n, str)]


def _group(types: list[str]) -> str | None:
    for t in types:
        if t in NOT_PERSON:
            return None
    for t in types:
        if t in ITEM_TYPES:
            return ITEM_TYPES[t]
    for t in types:
        if t in ORG_TYPES or t.endswith(ORG_SUFFIXES):
            return "org"
    return None


def _str(value, limit=500):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return str(value)[:limit]
    if isinstance(value, str):
        v = norm(value)
        return v[:limit] if v else None
    return None


def _names(value) -> list[str]:
    """Строки areaServed: строка, список строк или объекты с name (City, State, Place)."""
    out = []
    items = value if isinstance(value, list) else [value]
    for item in items[:30]:
        if isinstance(item, dict):
            item = item.get("name")
        s = _str(item, 200)
        if s:
            out.append(s)
    return out


def _clean_ld(node: dict, group: str, types: list[str]) -> dict:
    obj: dict = {"type": types[0][:60] if types else "", "group": group}
    for key in ("name", "alternateName", "description", "foundingDate", "priceRange"):
        s = _str(node.get(key), 1000 if key == "description" else 300)
        if s:
            obj[key] = s
    if group == "org":
        area = _names(node.get("areaServed"))
        if area:
            obj["areaServed"] = area
        address = node.get("address")
        if isinstance(address, list):
            address = address[0] if address else None
        if isinstance(address, dict):
            addr = {k: _str(address.get(k), 200) for k in ("addressLocality", "addressRegion", "addressCountry")}
            addr = {k: v for k, v in addr.items() if v}
            if addr:
                obj["address"] = addr
    if group in ("offer", "product", "service"):
        for key in ("price", "priceCurrency"):
            s = _str(node.get(key), 60)
            if s:
                obj[key] = s
        spec = node.get("priceSpecification")
        if isinstance(spec, dict):
            s = _str(spec.get("price"), 60)
            if s:
                obj.setdefault("price", s)
            s = _str(spec.get("priceCurrency"), 60)
            if s:
                obj.setdefault("priceCurrency", s)
    if group == "faq":
        entity = node.get("mainEntity")
        obj["questions"] = len(entity) if isinstance(entity, list) else 1 if isinstance(entity, dict) else 0
        obj.pop("description", None)
    return obj


def parse_ld(raws: list[str]) -> list[dict]:
    """Объекты JSON-LD разрешенных типов с белым списком свойств. Битый JSON пропускается."""
    out: list[dict] = []

    def walk(node, depth):
        if depth > 8 or len(out) >= MAX_LD_OBJECTS:
            return
        if isinstance(node, list):
            for x in node[:60]:
                walk(x, depth + 1)
            return
        if not isinstance(node, dict):
            return
        types = _types(node)
        group = _group(types) if types else None
        if group:
            out.append(_clean_ld(node, group, types))
        if any(t in NOT_PERSON for t in types):
            return
        for key in DESCEND:
            if key in node:
                walk(node[key], depth + 1)

    for raw in raws[:MAX_LD_SCRIPTS]:
        try:
            walk(json.loads(raw), 0)
        except (ValueError, RecursionError):
            continue
    return out


class CaptureParser(html.parser.HTMLParser):
    def __init__(self, url: str):
        super().__init__(convert_charrefs=True)
        self.url = url
        self.base = url
        # Стек открытых тегов [тег, скрыт, пункт меню] и счетчики к нему: проверки «внутри скрытого», «внутри меню»,
        # «ближайший блок» и «такой тег открыт» идут за постоянное время, а не проходом по стеку (иначе страница из
        # незакрытых <b>x разбирается квадратично). Глубже MAX_DEPTH теги не кладутся, захват страницы обрезается.
        self.stack: list[list] = []
        self.open: dict[str, int] = {}
        self.hidden_n = 0
        self.units: list[str] = []
        self.buf: list[str] = []
        self.title: str | None = None
        self._in_title = False
        self.meta: dict = {}
        self.lang: str | None = None
        self.headings: list[dict] = []
        self.blocks: list[dict] = []
        self.nav: list[dict] = []
        self.ld_raw: list[str] = []
        self._ld: list[str] | None = None
        self._ld_len = 0
        self._link: list | None = None  # [href, [текст]]
        self._li: list[dict] = []  # пункты списков в меню: {"label": текст первой ссылки или первый текст пункта}
        self.pos = 0
        self.row = 0
        self.text_len = 0
        self.words = 0
        self.scripts = 0
        self.cut = False

    # ---------------------------------------------------------------- состояние стека

    def _hidden(self) -> bool:
        return self.hidden_n > 0

    def _has(self, tags) -> bool:
        return any(self.open.get(t) for t in tags)

    def _unit(self) -> str:
        return self.units[-1] if self.units else "div"

    def _soft(self):
        """Мягкий пробел границы строчного тега, не больше одного подряд: страница из пустых <a></a> или
        <span></span> не дает длинной цепочки, которую разбор пробелов обходил бы квадратично (замечание С8). Подпись
        ссылки меню копится отдельно, пробел нужен и ей."""
        for parts in (self.buf, self._link[1] if self._link else None):
            if parts is not None and (not parts or parts[-1] != SOFT):
                parts.append(SOFT)

    def _push(self, tag, hidden, nav_li) -> bool:
        if len(self.stack) >= MAX_DEPTH:
            self.cut = True  # вложенность сверх разумной: дальше страница не захватывается
            return False
        self.stack.append([tag, hidden, nav_li])
        self.open[tag] = self.open.get(tag, 0) + 1
        if hidden:
            self.hidden_n += 1
        if tag in HEAD_TAGS or tag in BLOCK_TAGS:
            self.units.append(tag)
        return True

    def _pop(self):
        t, hidden, nav_li = self.stack.pop()
        self.open[t] -= 1
        if hidden:
            self.hidden_n -= 1
        if t in HEAD_TAGS or t in BLOCK_TAGS:
            self.units.pop()
        if nav_li and self._li:
            self._li.pop()
        return t

    def _flush(self):
        if not self.buf:
            return
        text = norm(_soft_spaces("".join(self.buf)))
        self.buf = []
        if not text:
            return
        self.words += len(text.split())
        if self.cut:
            return
        unit = self._unit()
        if unit in HEAD_TAGS:
            if len(self.headings) >= MAX_HEADINGS:
                return
            text = text[:MAX_BLOCK]
            self.pos += 1
            self.headings.append({"level": int(unit[1]), "text": text, "pos": self.pos})
        else:
            if len(self.blocks) >= MAX_BLOCKS:
                self.cut = True
                return
            item = {"tag": unit, "text": text[:MAX_BLOCK + 1], "pos": self.pos + 1}
            if len(text) > MAX_BLOCK:
                item["long"] = True
            if unit in ("td", "th"):
                item["row"] = self.row
            self.pos += 1
            self.blocks.append(item)
        self.text_len += min(len(text), MAX_BLOCK + 1)
        if self.text_len >= MAX_PAGE_TEXT:
            self.cut = True

    def _pop_to(self, tag):
        if not self.open.get(tag):
            return
        while self.stack:
            if self._pop() == tag:
                return

    # ---------------------------------------------------------------- события разбора

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "html" and a.get("lang"):
            self.lang = a["lang"].strip()[:35] or None
        if tag == "title" and self.title is None:
            self._in_title, self.title = True, ""
            return
        if tag == "meta":
            name = (a.get("name") or a.get("property") or "").lower()
            if name in ("description", "og:description") and name not in self.meta:
                self.meta[name] = norm(a.get("content", ""))[:MAX_META]
            return
        if tag == "base" and a.get("href") and self.base == self.url:
            try:
                self.base = urllib.parse.urljoin(self.url, a["href"].strip())
            except ValueError:
                pass
        if tag == "script":
            if a.get("src") or a.get("type", "").lower() == "module":
                self.scripts += 1
            if "ld+json" in a.get("type", "").lower():
                self._ld, self._ld_len = [], 0
        if tag == "br":  # «Кухни<br>на заказ» это два слова; в <pre> перенос делит строки
            if self._has(("pre",)) and not self._hidden():
                self._flush()
            else:
                self._soft()
        if tag in VOID:
            return
        if tag in AUTO_CLOSE and self.open.get(tag):
            # <li>один<li>два: предыдущий такой же элемент закрывается (только ближайший, внутри своего списка)
            for e in reversed(self.stack):
                t = e[0]
                if t == tag:
                    self._flush()
                    self._pop_to(tag)
                    break
                if t in ("ul", "ol", "table", "dl", "tbody", "thead", "tfoot") or (tag in ("td", "th") and t == "tr"):
                    break
        if tag in BOUNDARY:
            self._flush()
            if tag != "p" and self.stack and self.stack[-1][0] == "p" and tag not in ("br",):
                self._pop_to("p")  # блочный элемент внутри незакрытого <p> закрывает его, как в браузере
        elif tag not in GLUE:
            self._soft()
        hidden = (tag in SKIP_TAGS or "hidden" in a or a.get("aria-hidden", "").strip().lower() == "true"
                  or hidden_style(a.get("style", "")))
        nav_li = tag == "li" and self._has(NAV_ZONES)
        if not self._push(tag, hidden, nav_li):
            return
        if tag == "tr":
            self.row += 1
        if nav_li:
            self._li.append({"label": None})
        if tag == "a" and a.get("href") is not None and not self._hidden():
            self._link = [a["href"].strip()[:MAX_HREF], []]

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
            return
        if tag == "script" and self._ld is not None:
            if len(self.ld_raw) < MAX_LD_SCRIPTS:
                self.ld_raw.append("".join(self._ld)[:MAX_LD_RAW])
            self._ld = None
        if tag == "a" and self._link is not None:
            self._end_link()
        if not self.open.get(tag):
            return
        if tag in BOUNDARY or tag in BLOCK_TAGS:
            self._flush()
        elif tag not in GLUE:
            self._soft()
        self._pop_to(tag)

    def _end_link(self):
        href, parts = self._link
        self._link = None
        text = norm(_soft_spaces("".join(parts)))
        if (not text or not self._has(NAV_ZONES) or len(self.nav) >= MAX_NAV or self.cut
                or href.lower().startswith(("mailto:", "tel:", "javascript:"))):
            return  # почта и телефон в меню не захватываются
        try:
            target = urllib.parse.urljoin(self.base, href)
        except ValueError:
            target = ""
        parent = None
        if self._li:
            current = self._li[-1]
            if current["label"] is None:
                current["label"] = text[:200]
            for outer in reversed(self._li[:-1]):
                if outer["label"]:
                    parent = outer["label"]
                    break
        self.nav.append({"text": text[:200], "href": target[:MAX_HREF], "parent": parent})

    def handle_data(self, data):
        if self._ld is not None:
            if self._ld_len < MAX_LD_RAW:
                self._ld.append(data)
                self._ld_len += len(data)
            return
        if self._in_title:
            if self.title is not None and len(self.title) < MAX_TITLE:
                self.title += data
            return
        if self._hidden():
            return
        if self._link is not None:
            self._link[1].append(data)
        elif self._li and self._li[-1]["label"] is None and data.strip():
            self._li[-1]["label"] = norm(data)[:200]  # пункт меню без ссылки («Услуги» над вложенным списком)
        if self._has(("nav",)):
            return  # меню только ссылками nav: в блоки текста не идет
        # Числа по разные стороны разметки не должны превращаться в одно
        # число. Выделение внутри слова по-прежнему не добавляет пробел.
        if self.buf and self.buf[-1] and self.buf[-1][-1:].isdigit() and data[:1].isdigit():
            self._soft()
        if self._has(("pre",)):
            # В pre перенос строки разделяет записи прайса даже без тегов.
            parts = re.split(r"\r\n|\r|\n", data)
            for index, part in enumerate(parts):
                if index:
                    self._flush()
                if part:
                    self.buf.append(part)
        else:
            self.buf.append(data)

    def handle_comment(self, data):
        pass  # комментарии не захватываются

    def finish(self) -> dict:
        self._flush()
        return {
            "title": norm(self.title)[:MAX_TITLE] if self.title else None,
            "meta": {"description": self.meta.get("description"), "og_description": self.meta.get("og:description")},
            "lang": self.lang,
            "headings": self.headings,
            "blocks": self.blocks,
            "nav": self.nav,
            "ld": parse_ld(self.ld_raw),
            "words": self.words,
            "scripts": self.scripts,
            "cut": self.cut,
        }


def capture(url: str, status: int, text: str) -> dict:
    """PageCapture страницы (раздел 8.1 плана). Не бросает исключений: битый HTML дает то, что успели разобрать."""
    parser = CaptureParser(url)
    try:
        parser.feed(text)
        parser.close()
    except (ValueError, AssertionError, RecursionError):
        pass
    out = parser.finish()
    try:
        path = urllib.parse.urlsplit(url).path or "/"
    except ValueError:
        path = "/"
    out.update({"url": url, "path": path, "status": status, "kind": None})
    return out


def size(page: dict) -> int:
    """Знаков в захвате страницы: все строки (lines) и адреса меню. Им считается предел на запуск (MAX_CAPTURE_RUN)."""
    total = sum(len(text) for _, text in lines(page))
    return total + sum(len(n.get("href") or "") for n in page.get("nav") or ())


def lines(page: dict):
    """Все строки захвата с источником: (источник, текст). Источники: title, meta, og, heading, block, nav, ld."""
    if page.get("title"):
        yield "title", page["title"]
    meta = page.get("meta") or {}
    if meta.get("description"):
        yield "meta", meta["description"]
    if meta.get("og_description"):
        yield "og", meta["og_description"]
    for h in page.get("headings") or ():
        yield "heading", h["text"]
    for b in page.get("blocks") or ():
        yield "block", b["text"]
    for n in page.get("nav") or ():
        yield "nav", n["text"]
    for obj in page.get("ld") or ():
        for value in ld_strings(obj):
            yield "ld", value


def ld_strings(obj: dict):
    for key, value in obj.items():
        if key in ("type", "group", "questions"):
            continue
        if isinstance(value, str):
            yield value
        elif isinstance(value, list):
            yield from (v for v in value if isinstance(v, str))
        elif isinstance(value, dict):
            yield from (v for v in value.values() if isinstance(v, str))
