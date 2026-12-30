"""Внутренняя ссылка в тексте старой записи WordPress (Issue #1590, этап 2, docs/PAGE-EDIT.md, конец раздела 3а). Чистые функции.

Текст записи (content.raw) это HTML с комментариями блоков или текст старого редактора, где абзацы разделены пустой
строкой. Подбор тот же, что у страниц из репозитория (page_links): слова абзаца становятся ссылкой или после абзаца
встает новый «Читайте также». Ссылку вставляет плагин на сайте по тем же правилам (echo_ai_connect_link_pieces), здесь
она собирается, чтобы заранее знать хеш текста: разошлись хоть на байт, плагин ничего не пишет.

Разбор намеренно строгий: место только в простом абзаце верхнего уровня, непонятное не предлагается. Второй рубеж
независим от него: текст до и после читает разборщик HTML, и отличаться они обязаны ровно на эту ссылку.
"""
import hashlib
import html
import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin

from echo_api import query_norm

from . import page_links
from .page_file import PageFileError

WRAP, TEXT, HTML, BLOCK = "wrap", "text", "html", "block"  # слова абзаца; новый абзац в трех видах разметки
WRAP_SHARE = 1 / 2  # как у page_edit: слова раньше нового абзаца, только если в них половина темы
_INLINE = frozenset("strong em b i u span br small".split())  # с ними абзац остается простым
_BLOCKS = frozenset("""address article aside blockquote body center dd details div dl dt fieldset figcaption figure footer form
 h1 h2 h3 h4 h5 h6 header hr li main math menu nav ol p section summary table tbody td tfoot th thead tr ul""".split())
_VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())
_RAW = frozenset("script style textarea title iframe noscript noembed xmp pre code svg object video audio select".split())
# «<button/>» для браузера открыт: косую черту в конце он не читает, и ссылка ниже оказалась бы внутри кнопки. «<a/>» здесь
# нет: незакрытую ссылку браузер закрывает сам, как только встретит следующую
_PRESSED = frozenset(("button", "summary"))
_DEPTH = 500  # незакрытых тегов сразу: в статье столько не бывает, а поиск пары среди тысяч идет секундами
_TAG = re.compile(r"</?([a-zA-Z][\w:-]*)((?:[^<>\"']|\"[^\"]*\"|'[^']*')*+)>")
_CODE = re.compile(r"\[(/?)([a-zA-Z][\w-]*)((?:[^\[\]<>\"']|\"[^\"]*\"|'[^']*')*+)\]")
_WP = re.compile(r"<!--\s+(/?)wp:([a-z][\w/-]*)")
_AFTER_P = re.compile(r"\s*<!-- /wp:paragraph -->")
_BLANK = re.compile(r"\n[ \t\r]*\n\s*")
_HIDDEN = re.compile(r"hidden|display|visibility|onclick", re.I)
_NOT_PLAIN = re.compile(r"[\[\]<>{}|$`\\]|://|www\.|@")
_ENTITY = re.compile(r"&(?:#\d+|#x[0-9a-f]+|[a-z][a-z0-9]*);?", re.I)
_SPACES = "\t\r\n\u00a0\u00ad\u2009\u202f"
_HREF = re.compile(r"<a\s(?:[^<>]*?\s)?href\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s\"'>]+))", re.I)
_URL = re.compile(r"https?://[^\s\"'<>&?#/]+/[A-Za-z0-9/_.~%-]*")
_WORDS = re.compile(r"\w+")


@dataclass(frozen=True)
class Para:
    start: int
    end: int
    kind: str  # TEXT, HTML или BLOCK
    line_at: int | None  # куда встанет новый абзац; None: некуда


@dataclass(frozen=True)
class Place:
    style: str
    at: int  # место в знаках текста
    words: str
    before: str  # что читатель видит вокруг ссылки, для предпросмотра; у нового абзаца: конец абзаца над ним
    after: str
    para: str = field(repr=False, default="")  # видимый текст абзаца


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _unclear():
    return PageFileError("unclear_body")


def _tokens(raw: str):
    """(вид, имя, начало, конец): text, open, close, void, wp_open, wp_close, note, code_open, code_close, junk.
    PageFileError unclear_body: граница разметки неизвестна."""
    pos, size = 0, len(raw)
    while pos < size:
        at = min((i for i in (raw.find("<", pos), raw.find("[", pos)) if i >= 0), default=size)
        if at > pos:
            yield "text", "", pos, at
        if at == size:
            return
        pos = at
        if raw.startswith("<!--", at):
            end = raw.find("-->", at + 4)
            if end < 0:
                raise _unclear()
            pos = end + 3
            wp = _WP.match(raw, at)
            kind = "note" if wp is None or raw[at:pos].endswith("/-->") else "wp_close" if wp.group(1) else "wp_open"
            yield kind, wp.group(2) if wp else "", at, pos
        elif raw[at] == "[":
            m = _CODE.match(raw, at)
            pos = m.end() if m else at + 1
            yield ("junk", "", at, pos) if m is None else ("code_close" if m.group(1) else "code_open", m.group(2), at, pos)
        elif not re.match(r"</?[a-zA-Z]", raw[at:at + 3]):
            if raw[at + 1:at + 2] in ("!", "?", "/"):
                raise _unclear()
            pos = at + 1
            yield "junk", "", at, pos
        else:
            m = _TAG.match(raw, at)
            if m is None:
                raise _unclear()
            pos, name = m.end(), m.group(1).lower()
            if raw[at + 1] == "/":
                yield "close", name, at, pos
            elif name in _VOID or m.group(2).endswith("/") and name not in _RAW | _PRESSED:
                yield "void", name, at, pos
            else:
                if name in _RAW:  # содержимое не разбираем: оно не текст статьи
                    closing = re.compile("</%s\\s*>" % name, re.I).search(raw, pos)
                    if closing is None:
                        raise _unclear()
                    pos = closing.end()
                    yield "void", name, at, pos
                else:
                    yield "open", name, at, pos


def paragraphs(raw: str) -> list[Para]:
    """Простые абзацы верхнего уровня: без ссылок, картинок, вставок и адресов, не в разделе источников."""
    if len(raw.encode("utf-8", "replace")) > page_links.MAX_BYTES:
        raise PageFileError("too_big")
    blocks = "<!-- wp:" in raw  # новый редактор: пустая строка абзацев не делит
    paired = {m.group(2) for m in _CODE.finditer(raw) if m.group(1)}
    out: list[Para] = []
    stack: list[str] = []
    run: list[tuple[str, str, int, int]] = []
    sources, clean = 0, True  # sources: уровень заголовка раздела источников; clean: слева от куска граница абзаца
    p_ok = False
    hanging: list[str] = []  # открытые <a>, <strong> и подобные: они бывают и вокруг нескольких абзацев
    lone, loose = None, []  # куски от одиночной «[» до ближайшей «]»: плагин там ссылку не ставит (echo_ai_connect_link_place)

    def flush(right: bool, stop: int):
        """Кусок между структурными тегами закончился. right: справа граница абзаца."""
        nonlocal sources
        items, run[:] = run[:], []
        if not items:
            return
        first, last = items[0][2], items[-1][3]
        free = {}  # начало куска разметки: вокруг него ничего не открыто
        for what, name, a, _ in items:
            free[a] = not hanging
            if what == "open":
                hanging.append(name)
                if len(hanging) > _DEPTH:
                    raise _unclear()
            elif what == "close" and name in hanging:
                while hanging.pop() != name:
                    pass
        if stack and re.fullmatch("h[1-6]", stack[-1]):
            title = shown(raw[first:last])
            level = int(stack[-1][1])
            if not sources or level <= sources:
                sources = level if page_links._SOURCES.search(title) else 0
            return
        if stack in (["p"], ["wp:paragraph", "p"]):
            if not (p_ok and right and clean and free[first]):
                return
            block = _AFTER_P.match(raw, stop) if len(stack) == 2 else None
            line_at = stop if len(stack) == 1 else block.end() if block else None
            keep(items, first, last, HTML if len(stack) == 1 else BLOCK, line_at)
        elif not stack and not blocks:
            text = raw[first:last]
            cuts = [first, *(first + pos for m in _BLANK.finditer(text) for pos in m.span()), last]
            pairs = list(zip(cuts[::2], cuts[1::2], strict=True))
            starts, ends = [item[2] for item in items], [item[3] for item in items]
            for n, (start, end) in enumerate(pairs):
                if (n or clean) and (n < len(pairs) - 1 or right):
                    piece = raw[start:end]
                    start += len(piece) - len(piece.lstrip())
                    end = max(start, end - (len(piece) - len(piece.rstrip())))
                    inside = items[bisect_right(ends, start):bisect_left(starts, end)]
                    if inside and free[inside[0][2]]:
                        keep([(kind, name, max(a, start), min(b, end)) for kind, name, a, b in inside],
                             start, end, TEXT, end)

    def keep(items, start, end, kind, line_at):
        nonlocal sources
        opened = []
        for what, name, a, b in items:
            if what == "text":
                if _NOT_PLAIN.search(raw, a, b) or any(not c.isprintable() and c not in _SPACES for c in raw[a:b]):
                    return
            elif name not in _INLINE or what not in ("open", "close", "void") or _HIDDEN.search(raw, a, b):
                return
            elif what == "open":
                opened.append(name)
            elif what == "close" and (not opened or opened.pop() != name):
                return
        seen = shown(raw[start:end])
        if opened or not seen:
            return
        bold = re.match(r"\s*<(?:strong|b)\b", raw[start:end], re.I)
        if not sources and len(seen) <= 40 and (bold or seen.endswith(":")) and page_links._SOURCES.search(seen):
            sources = 7
        if not sources and not seen.endswith(":"):  # после двоеточия идет список или таблица
            out.append(Para(start, end, kind, line_at))

    for kind, name, start, end in _tokens(raw):
        if kind == "junk" and raw[start] == "[":
            lone = start if lone is None else lone
        elif kind == "text" and lone is not None and "]" in raw[start:end]:
            loose.append((lone, raw.index("]", start, end)))
            lone = None
        shut = {"close": name, "wp_close": "wp:" + name, "code_close": "[" + name}.get(kind)
        if kind in ("open", "close", "void") and name in _BLOCKS:
            edge = True
        elif kind in ("wp_open", "wp_close"):
            edge = False
        elif kind in ("code_open", "code_close") and name in paired:
            edge = False
        else:
            run.append((kind, name, start, end))
            continue
        flush(edge and (stack[-1:] != ["p"] or (kind, name) == ("close", "p")), end if name == "p" else start)
        clean = edge
        if stack[-1:] == ["p"] and kind != "close":  # новый блок закрывает абзац, как в браузере
            stack.pop()
        if kind == "code_close" and shut not in stack:  # начало этого шорткода не узнали: что внутри него, неясно
            raise _unclear()
        if shut is not None:
            if shut in stack:
                while stack.pop() != shut:
                    pass
        elif kind != "void":
            stack.append({"open": "", "wp_open": "wp:", "code_open": "["}[kind] + name)
            if len(stack) > _DEPTH:
                raise _unclear()
            p_ok = name == "p" and not _HIDDEN.search(raw, start, end)
    flush(True, len(raw))
    if lone is not None:
        loose.append((lone, len(raw)))
    begins = [a for a, _ in loose]
    return [p for p in out if not (n := bisect_left(begins, p.start)) or loose[n - 1][1] <= p.start]


def shown(text: str) -> str:
    """Текст, каким его видит читатель: без тегов и комментариев, сущности раскрыты, пробелы одиночные."""
    last = text.rfind("-->") + 3  # дальше закрытых комментариев нет: не искать конец у каждого незакрытого до конца записи
    text = re.sub(r"<!--.*?-->", " ", text[:last], flags=re.S) + text[last:]
    text = re.sub(r"</?(?:%s)\b[^<>]*>" % "|".join(sorted(_INLINE - {"br"})), "", text, flags=re.I)
    return " ".join(html.unescape(re.sub(r"<[^<>]*>", " ", text)).split())


def page_words(rendered: str) -> str:
    """Слова записи, как ее показывает WordPress. Только слова: кавычки и тире он при показе заменяет."""
    return " %s " % " ".join(_WORDS.findall(shown(rendered)))


def in_page(para: str, words: str) -> bool:
    """Абзац есть среди слов страницы (page_words)."""
    want = " ".join(_WORDS.findall(para))
    return bool(want) and " %s " % want in words


def has(text: str, url: str, base: str) -> bool:
    """В тексте есть ссылка на эту страницу, полная или от корня сайта."""
    want = page_links.page_id(url)
    for m in _HREF.finditer(text):
        try:
            if page_links.page_id(urljoin(base, html.unescape(next(g for g in m.groups() if g is not None)))) == want:
                return True
        except ValueError:
            continue
    return False


def _mask(text: str) -> str:
    """Теги и сущности на тех же местах чужими знаками: словом ссылки они не станут. Мягкий перенос и теги рядом со словом
    запрещают его брать (_free у page_links): слово может продолжаться за ними."""
    text = re.sub(r"<[^<>]*>", lambda m: "\u00ad" * len(m.group()), text)
    return _ENTITY.sub(lambda m: ("\x00" if _splits(html.unescape(m.group())) else "\u00ad") * len(m.group()), text)


def _splits(sign: str) -> bool:
    return sign.isspace() or (sign.isprintable() and not sign[:1].isalnum())


def places(raw: str, topic: str) -> list[Place]:
    """Места для ссылки на страницу с заголовком topic, лучшие первыми: слова абзаца с половиной темы, затем новый абзац
    после самых близких по словам, затем слова послабее."""
    want = query_norm.query_stemset(topic)
    label = "".join(ch for ch in page_links.line_text(topic) if ch <= "\uffff").strip()
    strong: list[tuple[int, int, Place]] = []
    lines: list[tuple[int, int, Place]] = []
    weak: list[tuple[int, int, Place]] = []
    for para in paragraphs(raw):
        text = raw[para.start:para.end]
        common, best = page_links.match(_mask(text), want)
        seen = shown(text)
        if best is not None:
            score, start, end = best
            words = text[start:end]
            before, after = shown(text[:start] + "\x02")[:-1], shown("\x02" + text[end:])[1:]
            place = Place(WRAP, para.start + start, words, page_links._tail(before),
                          after if len(after) <= page_links.CONTEXT else after[:page_links.CONTEXT] + "...", seen)
            (strong if score >= WRAP_SHARE * len(want) else weak).append((-score, place.at, place))
        if label and para.line_at is not None:
            lines.append((-common, -para.line_at, Place(para.kind, para.line_at, label, page_links._tail(seen), page_links._stop(label), seen)))
    return [found[2] for group in (strong, lines, weak) for found in sorted(group, key=lambda f: f[:2])]


def link_url(url: str) -> str:
    """Адрес, который можно поставить в ссылку. PageFileError bad_target."""
    if not _URL.fullmatch(url) or len(url) > 1000:
        raise PageFileError("bad_target")
    return url


def pieces(raw: str, place: Place, url: str) -> list[tuple[int, str]]:
    """Вставки (место, текст). То же собирает плагин: echo_ai_connect_link_pieces."""
    opened = '<a href="%s">' % url
    if place.style == WRAP:
        return [(place.at, opened), (place.at + len(place.words), "</a>")]
    eol = "\r\n" if "\r\n" in raw else "\n"
    line = page_links.LEAD + opened + place.words.replace("&", "&amp;") + "</a>" + page_links._stop(place.words)
    piece = {TEXT: eol * 2 + line, HTML: "%s<p>%s</p>" % (eol, line),
             BLOCK: "%s<!-- wp:paragraph -->%s<p>%s</p>%s<!-- /wp:paragraph -->" % (eol * 2, eol, line, eol)}[place.style]
    return [(place.at, piece)]


def add(raw: str, place: Place, url: str) -> str:
    """Текст со ссылкой. PageFileError bad_place: изменилось бы не только это."""
    out, ops = raw, pieces(raw, place, link_url(url))
    for at, piece in reversed(ops):
        out = out[:at] + piece + out[at:]
    link = _read('<a href="%s">%s</a>' % (url, place.words))
    extra, left = (link, place.words) if place.style == WRAP else (_read(ops[0][1]), "")
    new = _read(out)
    if new.count(extra) != 1 or new.replace(extra, left) != _read(raw):
        raise PageFileError("bad_place")
    return out


class _Reader(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.out: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.out.append("\x01%s\x02" % self.get_starttag_text())

    handle_startendtag = handle_starttag

    def handle_endtag(self, tag):
        self.out.append("\x01/%s\x02" % tag)

    def handle_data(self, data):
        self.out.append(data)

    def handle_entityref(self, name):
        self.out.append("\x03%s;" % name)

    def handle_charref(self, name):
        self.out.append("\x03#%s;" % name)

    def handle_comment(self, data):
        self.out.append("\x04%s\x05" % data)

    handle_decl = unknown_decl = handle_pi = handle_comment


def _read(text: str) -> str:
    reader = _Reader()
    reader.feed(text)
    reader.close()
    return "".join(reader.out)
