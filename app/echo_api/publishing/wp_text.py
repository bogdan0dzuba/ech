"""Новый текст старой записи WordPress по тому же адресу (Issue #1590, этап 4). Чистые функции.

Прежний текст (content.raw) делим на куски верхнего уровня. Простой текст (абзацы, заголовки, списки) новый заменит. Все
остальное это вставки: видео, формы, скрипты, шорткоды, неизвестные блоки остаются обязательно (MUST), картинки и таблицы
можно убрать (SOFT). Сотрудник пишет новый текст в Markdown, строка {{вставка 2}} ставит вставку на место; обязательную,
которую он не поставил, ставим в конец.

Текст на сайте собирает плагин (echo_ai_connect_text_build): новый текст мы шлем сами, вставки только местами в прежнем.
Поэтому WordPress их не вычистит, а добавить на сайт чужой скрипт этим путем нельзя. Здесь мы собираем то же самое, чтобы
знать хеш: разошлись хоть на байт, плагин ничего не пишет. Непонятная разметка это отказ, а не догадка.
"""
import html
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urlsplit

from . import page_links
from . import wp_links as wl
from .mdrender import render_markdown
from .page_file import PageFileError

PLAIN, SOFT, MUST, MORE = "plain", "soft", "must", "more"
TEXT_MIN = 500  # знаков в новом тексте: короче это не статья, а почти удаление
TEXT_MAX = 100_000
_PARTS = 400  # кусков в одной просьбе; у плагина предел 500
_TAGS = frozenset("""p h1 h2 h3 h4 h5 h6 ul ol li dl dt dd blockquote cite q strong b em i u s del ins a br hr span small sup sub
 font center div mark abbr code pre wbr""".split())
_SOFT_TAGS = frozenset("""img figure figcaption picture source table thead tbody tfoot tr td th caption colgroup col""".split())
_BLOCKS = frozenset("paragraph heading list list-item quote separator spacer preformatted code".split())
_SOFT_BLOCKS = frozenset("image gallery table".split())
_SOFT_CODES = frozenset("caption wp_caption gallery".split())
_SHOWN_RAW = frozenset("pre code".split())
# то же считает плагин (echo_ai_connect_rich): этого в тексте должно остаться ровно столько же
_RICH = re.compile(r"<(?:script|style|iframe|object|embed|video|audio|form|input|select|textarea|button|canvas|svg|noscript|template)"
                   r"(?=[\s/>])|\[/?(?!(?:caption|wp_caption|gallery)\b)[a-z][\w-]*", re.I | re.A)
# за такой разметкой стоит скрипт темы или плагина: пропадет она, пропадет и то, что он показывает
_LIVE = re.compile(r"[\s\"']on[a-z]+\s*=", re.I)
_HOOK = re.compile(r"[\s\"'](?:id|data-(?!mce|start|end)[\w-]+)\s*=", re.I)
_MORE = re.compile(r"\s*(?:<!-- wp:more\b.*?-->\s*)?<!--more.*?-->\s*(?:<!-- /wp:more -->\s*)?", re.S)
_NOINDEX = re.compile(r"<!--\s*/?noindex\s*-->", re.I)
_MARK = re.compile(r"^[ \t]*\{\{[ \t]*вставка[ \t]+(\d{1,3})[ \t]*\}\}[ \t]*$", re.M | re.I)
_PLACED = re.compile("<p>\ue000(\\d+)\ue001</p>\n?")
_PARAGRAPH = re.compile(r"<p>(.*?)</p>", re.S)
_VIDEO = re.compile(r"<(?:video|iframe)\b[^>]*(?:youtu|rutube|vimeo|vk\.com/video|vkvideo|dzen\.ru|ok\.ru/video)|<video\b"
                    r"|\[(?:video|embed|youtube)\b|wp:(?:video|embed|core-embed)", re.I)
_MAP = re.compile(r"<(?:iframe|script)\b[^>]*(?:/map|maps\.|map-widget|constructor)", re.I)
_FORM = re.compile(r"<(?:form|input|select|textarea)\b|\[[\w-]*form|wp:[\w/-]*form", re.I)
_SRC = re.compile(r"<(?:iframe|script|img)\b[^>]*?\ssrc\s*=\s*[\"']?([^\"'\s>]+)", re.I)


@dataclass(frozen=True)
class Part:
    start: int
    end: int
    kind: str


@dataclass(frozen=True)
class Rewrite:
    after: str
    parts: list[dict]      # что отправить плагину: {"text"} или {"at", "len"} в байтах прежнего текста
    dropped: list[str]     # картинки и таблицы прежнего текста, которых в новом не будет
    moved: list[str]       # обязательные вставки, которым места не назвали: стоят в конце


def _pieces(raw: str) -> list[tuple[int, int]]:
    """Куски верхнего уровня: блоки, шорткоды и абзацы, разделенные пустой строкой."""
    paired = {m.group(2) for m in wl._CODE.finditer(raw) if m.group(1)}
    out: list[tuple[int, int]] = []
    stack: list[str] = []
    start = 0

    def cut(at: int):
        nonlocal start
        if at > start:
            out.append((start, at))
            start = at

    for kind, name, a, b in wl._tokens(raw):
        tag = kind in ("open", "close", "void")
        whole = not tag or name in wl._BLOCKS  # блок стоит отдельно от соседнего текста; <strong> и <a> нет
        if kind in ("text", "junk"):
            if not stack:
                for m in wl._BLANK.finditer(raw, a, b):
                    cut(m.start())
                    cut(m.end())
            continue
        if tag and whole and kind != "close" and stack[-1:] == ["p"]:  # новый блок закрывает абзац, как в браузере
            stack.pop()
        if kind in ("close", "wp_close", "code_close"):
            shut = {"close": "", "wp_close": "wp:", "code_close": "["}[kind] + name
            if shut in stack:
                while stack.pop() != shut:
                    pass
            elif kind != "close":  # начало блока или шорткода не узнали: что внутри него, неясно
                raise PageFileError("unclear_body")
            if not stack and whole:
                cut(b)
            continue
        if not stack and whole:
            cut(a)
        if kind in ("open", "wp_open") or kind == "code_open" and name in paired:
            stack.append({"open": "", "wp_open": "wp:", "code_open": "["}[kind] + name)
            if len(stack) > wl._DEPTH:
                raise PageFileError("unclear_body")
        elif not stack and whole:
            cut(b)
    cut(len(raw))
    return out


def _seen(piece: str) -> str:
    """Что в куске прочтет посетитель: без содержимого скриптов, форм и роликов."""
    return wl.shown("".join(piece[a:b] for kind, name, a, b in wl._tokens(piece)
                            if not kind.startswith("code_") and (name not in wl._RAW or name in _SHOWN_RAW)))


def _kind(piece: str) -> str:
    if _MORE.fullmatch(piece):
        return MORE
    if _RICH.search(piece):
        return MUST
    soft, hooked = False, False
    for kind, name, a, b in wl._tokens(piece):
        if kind in ("text", "junk"):
            continue
        if kind == "note":
            if not _NOINDEX.fullmatch(piece, a, b) and name not in ("separator", "spacer"):
                return MUST
        elif kind in ("wp_open", "wp_close"):
            if name not in _BLOCKS | _SOFT_BLOCKS:
                return MUST
            soft |= name in _SOFT_BLOCKS
        elif kind in ("code_open", "code_close"):
            soft = True  # остальные шорткоды уже узнал _RICH
        elif name in _SOFT_TAGS:
            soft = True
        elif name not in _TAGS or _LIVE.search(piece, a, b) or name in ("div", "a") and _HOOK.search(piece, a, b):
            return MUST
        elif name in ("div", "span"):
            hooked |= kind == "open" and "=" in piece[a:b]
    if hooked and not soft and not _seen(piece):
        return MUST  # пустой блок с классом: его заполняет скрипт
    return SOFT if soft else PLAIN


def parts(raw: str) -> list[Part]:
    """Прежний текст по порядку. PageFileError: unclear_body, too_big."""
    try:
        size = len(raw.encode())
    except UnicodeEncodeError:
        raise PageFileError("unclear_body") from None
    if "\x00" in raw:  # наша база такой знак не хранит
        raise PageFileError("unclear_body")
    if size > page_links.MAX_BYTES:
        raise PageFileError("too_big")
    out: list[Part] = []
    gap = True  # между кусками только пробелы
    for start, end in _pieces(raw):
        piece = raw[start:end]
        if not piece.strip():
            continue
        start += len(piece) - len(piece.lstrip())
        end -= len(piece) - len(piece.rstrip())
        kind = _kind(raw[start:end])
        gap = bool(out) and not raw[out[-1].end:start].strip()
        if kind == MUST and gap and out[-1].kind == MUST:  # место под виджет и его скрипт не разлучаем
            out[-1] = Part(out[-1].start, end, MUST)
        else:
            out.append(Part(start, end, kind))
    return out


def _what(piece: str) -> str:
    """Что это за вставка, словами для сотрудника."""
    names = [name for rx, name in ((_VIDEO, "видео"), (_FORM, "форма"), (_MAP, "карта")) if rx.search(piece)]
    if not names:
        if (m := re.search(r"<!-- wp:([\w/-]+)", piece)) and m.group(1) not in _BLOCKS | _SOFT_BLOCKS | {"html", "shortcode"}:
            names = ["блок " + m.group(1)]
        elif m := re.search(r"\[([a-z][\w-]*)", piece, re.I):
            names = ["картинка" if m.group(1).lower() in _SOFT_CODES else "шорткод [%s]" % m.group(1)[:40]]
        else:
            names = [next((name for tag, name in (("<table", "таблица"), ("<img", "картинка"), ("<script", "скрипт"), ("<iframe", "окно другого сайта"),
                                                  ("<svg", "рисунок"), ("<button", "кнопка")) if tag in piece.lower()), "особая разметка")]
    src = _SRC.search(piece)
    try:
        host = urlsplit(html.unescape(src.group(1))).hostname if src else None
    except ValueError:
        host = None
    seen = _seen(piece)
    return " и ".join(names) + (" (%s)" % host if host else "") + (": " + (seen if len(seen) <= 80 else seen[:80] + "...") if seen else "")


def inserts(raw: str) -> list[dict]:
    """Вставки прежнего текста: номер, что это, можно ли убрать."""
    kept = [p for p in parts(raw) if p.kind in (MUST, SOFT)]
    return [{"n": n, "what": _what(raw[p.start:p.end]), "must": p.kind == MUST} for n, p in enumerate(kept, 1)]


class _Blocks(HTMLParser):
    """Простой текст строками для показа: заголовок, абзац, пункт списка, цитата. Ссылка видна вместе с адресом."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[dict] = []
        self.kind, self.text, self.quote = "p", "", 0
        self.links: list[tuple[int, str]] = []

    def flush(self):
        text = "\n".join(filter(None, (" ".join(line.split()) for line in self.text.split("\x00"))))
        if text:
            self.out.append({"kind": "quote" if self.quote and self.kind == "p" else self.kind, "text": text})
        self.kind, self.text, self.links = "p", "", []

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.text += "\x00"
        elif tag == "a":
            self.links.append((len(self.text), dict(attrs).get("href") or ""))
        elif tag in wl._BLOCKS or tag == "pre":
            if tag != "p" or self.kind != "li" or self.text.strip():  # <li><p>: это все еще пункт
                self.flush()
            self.quote += tag == "blockquote"
            self.kind = "h" if re.fullmatch("h[1-6]", tag) else "li" if tag == "li" else self.kind

    def handle_endtag(self, tag):
        if tag == "a" and self.links:
            at, href = self.links.pop()
            if href and self.text[at:].strip():
                self.text = "%s[%s](%s)" % (self.text[:at], self.text[at:], href)
        elif tag in wl._BLOCKS or tag == "pre":
            self.flush()
            self.quote = max(0, self.quote - (tag == "blockquote"))

    def handle_data(self, data):
        self.text += data


def outline(raw: str) -> list[dict]:
    """Текст для показа рядом: [{"kind": h, p, li, quote, insert или more, "text", "n" у вставки}]."""
    out: list[dict] = []
    n = 0
    for part in parts(raw):
        piece = raw[part.start:part.end]
        if part.kind == PLAIN:
            reader = _Blocks()
            reader.feed(piece)
            reader.close()
            reader.flush()
            out += reader.out
        elif part.kind == MORE:
            out.append({"kind": "more", "text": "граница анонса"})
        else:
            n += 1
            out.append({"kind": "insert", "text": _what(piece), "n": n})
    return out


def words(raw: str) -> int:
    return sum(len(wl._WORDS.findall(_seen(raw[p.start:p.end]))) for p in parts(raw))


def check(raw: str, found: list[Part]) -> None:
    """Эту запись можно переписать: текст в ней наш разбор видит, а не прячет во вставках."""
    size = dict.fromkeys((PLAIN, SOFT, MUST, MORE), 0)
    for p in found:
        size[p.kind] += len(wl._WORDS.findall(_seen(raw[p.start:p.end])))
    if size[MUST] > size[PLAIN]:
        raise PageFileError("text_in_blocks")
    if not size[PLAIN]:
        raise PageFileError("no_text")


_IN_CODE = "script|style|textarea|title|iframe|noscript|noembed|xmp|pre|code|svg|object|video|audio|select"
_QUOTED = "\"[^\"]*\"|'[^']*'"
_MARKS = re.compile(r"<!--.*?-->|<(" + _IN_CODE + r")(?=[\s/>]).*?</\1\s*>|</?([a-z][\w:-]*)(?:[^<>\"']|" + _QUOTED + r")*+>"
                    r"|\[/?[a-z][\w-]*(?:[^\[\]<>\"']|" + _QUOTED + r")*+\]", re.I | re.S | re.A)
_REST = re.compile(r"<(?:[a-z/!?]|\Z)|\[[^\]]*\Z", re.I | re.A)


def open_place(text: str, at: int) -> bool:
    """Здесь плагин согласится разрезать текст: то же правило, что echo_ai_connect_link_place."""
    before = text[:at]
    if _REST.search(_MARKS.sub("", before)):
        return False
    opened = {"a": 0, "button": 0}
    for m in _MARKS.finditer(before):
        name = (m.group(2) or "").lower()
        close = m.group().startswith("</")
        if not close and name in _IN_CODE.split("|"):
            return False
        if name in opened and not m.group().endswith("/>"):
            opened[name] = max(0, opened[name] + (-1 if close else 1))
    return not any(opened.values())


def _html(draft: str) -> str:
    """Markdown сотрудника в HTML, который WordPress оставит «Автору» как есть."""
    out = render_markdown(draft)
    out = re.sub(r"(<h[1-6]) id=\"[^\"]*\"", r"\1", out)  # такой же id бывает у формы или виджета прежнего текста
    out = re.sub(r"(</?)h1>", r"\1h2>", out)  # h1 на странице уже есть: это заголовок записи
    if "<img" in out:
        raise PageFileError("draft_images")
    out = re.sub("[\U00010000-\U0010ffff]", lambda m: "&#x%x;" % ord(m.group()), out)  # старая база сайта такой знак не примет
    # скобки в тексте это не шорткод
    return re.sub(r"<[^>]*>|[\[\]]", lambda m: {"[": "&#091;", "]": "&#093;"}.get(
        m.group(), m.group().replace("[", "%5B").replace("]", "%5D")), out)


def rewrite(raw: str, draft: str) -> Rewrite:
    """Собрать новый текст записи. PageFileError: draft_short, draft_long, draft_images, insert_place (место вставки не
    отдельной строкой), insert_unknown (нет такой или названа дважды) и отказы parts и check."""
    found = parts(raw)
    check(raw, found)
    if len(draft) > TEXT_MAX:
        raise PageFileError("draft_long")
    kept = {n: p for n, p in enumerate((p for p in found if p.kind in (MUST, SOFT)), 1)}
    marked = _MARK.sub(lambda m: "\n\n\ue000%d\ue001\n\n" % int(m.group(1)), draft.replace("\r\n", "\n").replace("\r", "\n"))
    split = _PLACED.split(_html(marked))
    texts, order = split[::2], [int(n) for n in split[1::2]]
    if any("\ue000" in t or re.search(r"\{\{\s*вставка", t, re.I) for t in texts):
        raise PageFileError("insert_place")
    if len(set(order)) != len(order) or any(n not in kept for n in order):
        raise PageFileError("insert_unknown")
    if len(wl.shown("".join(texts))) < TEXT_MIN or not _PARAGRAPH.search("".join(texts)):
        raise PageFileError("draft_short")
    rest = [n for n, p in kept.items() if p.kind == MUST and n not in order]
    line: list[str | Part] = []
    for i, text in enumerate(texts):
        line += [text.strip(), *([kept[order[i]]] if i < len(order) else [])]
    line += [kept[n] for n in rest]
    more = next((p for p in found if p.kind == MORE), None)
    if more is not None:  # анонс на странице блога кончается после первого абзаца
        i = next(i for i, item in enumerate(line) if isinstance(item, str) and "</p>" in item)
        head, tail = str(line[i]).split("</p>", 1)
        line[i:i + 1] = [head + "</p>", more, tail.strip()]
    line = [item for item in line if item]
    out: list[dict] = []
    after = ""
    for i, item in enumerate(line):
        glue = "\n\n" if i else ""
        if isinstance(item, str):
            piece = item
        else:
            if not open_place(raw, item.start) or not open_place(raw, item.end):
                raise PageFileError("unclear_body")
            piece = raw[item.start:item.end]
        after += glue + piece
        if isinstance(item, str):
            out.append({"text": glue + piece})
        else:
            out += [*([{"text": glue}] if glue else []),
                    {"at": len(raw[:item.start].encode()), "len": len(piece.encode())}]
    if len(out) > _PARTS or _rich(after) != _rich(raw) or _must(after) != _must(raw):
        raise PageFileError("unclear_body")
    if len(after.encode()) > page_links.MAX_BYTES:
        raise PageFileError("draft_long")
    return Rewrite(after, out, [_what(raw[p.start:p.end]) for n, p in kept.items() if p.kind == SOFT and n not in order],
                   [_what(raw[kept[n].start:kept[n].end]) for n in rest])


def _rich(text: str) -> list[str]:
    return sorted(m.group().lower() for m in _RICH.finditer(text))


def _must(text: str) -> list[str]:
    """Обязательные вставки без пробелов между ними, по порядку букв: соседние куски могли слиться."""
    return sorted("".join(text[a:b].split()) for p in parts(text) if p.kind == MUST
                  for a, b in ((p.start + s, p.start + e) for s, e in _pieces(text[p.start:p.end])) if text[a:b].strip())


def visible(raw: str, rendered: str) -> bool:
    """Страница показывает этот текст: хотя бы половину его абзацев (рекламу и переходы плагины вставляют между ними)."""
    seen = wl.page_words(rendered)
    lines = [text for p in parts(raw) if p.kind == PLAIN
             for text in (wl.shown(t) for t in _PARAGRAPH.findall(raw[p.start:p.end]) or [raw[p.start:p.end]]) if text]
    return bool(lines) and 2 * sum(wl.in_page(text, seen) for text in lines) >= len(lines)
