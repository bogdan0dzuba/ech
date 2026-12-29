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
from itertools import groupby
from urllib.parse import urljoin, urlsplit

from . import page_links
from . import wp_links as wl
from .mdrender import render_markdown, safe_url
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
# то же считает плагин (echo_ai_connect_rich): этого в тексте должно остаться ровно столько же. Адрес отдельной строкой
# WordPress сам превращает в плеер (WP_Embed::autoembed), имя шорткода бывает и таким: [3d-flip-book], [_form]
_RICH = re.compile(r"<(?:script|style|iframe|object|embed|video|audio|form|input|select|textarea|button|canvas|svg|noscript|template)"
                   r"(?=[\s/>])|\[/?(?!(?:caption|wp_caption|gallery)\b)(?:_|\d+-?)?[a-z][\w-]*"
                   r"|(?:^[ \t]*|<p(?:\s[^<>]*)?>\s*)https?://[^\s<>\"]+(?=\s*</p>|[ \t\r]*$)", re.I | re.A | re.M)
_ODD_PAIR = re.compile(r"\[/(?:_|\d+-?)[a-z]", re.I | re.A)  # wp_links такое имя не знает: где кончается шорткод, неясно
# за такой разметкой стоит скрипт темы или плагина: пропадет она, пропадет и то, что он показывает
_LIVE = re.compile(r"[\s\"']on[a-z]+\s*=|=\s*[\"']?\s*javascript:", re.I)
_LOADED = re.compile(r"\son(?:error|load)(?=\s*=)", re.I)  # картинка не загрузилась: это не кнопка
_ID = re.compile(r"[\s\"']id\s*=(?!\s*[\"']?docs-internal-guid)", re.I)  # такой id ставит вставка из Google Docs
_POPUP = re.compile(r"(?=.*\sclass\s*=)(?:.*\shref\s*=\s*(?:[\"']?\s*#|\"\s*\"|'\s*')|(?!.*\shref\s*=))", re.I | re.S)  # ссылка в никуда: по классу открывают окно
_HOOK = re.compile(r"[\s\"'](?:id|data-(?!mce|start|end)[\w-]+)\s*=", re.I)
_BUTTON = re.compile(r"\sdata-[\w-]*(?:popup|modal|call|toggle|target|form|order|action|open)|\sclass\s*=[^>]*(?:popup|modal|callback|\bjs-)", re.I)
_POSTED = re.compile(r"\sclass\s*=[^>]*(?:twitter|reddit|instagram|tiktok|embed)", re.I)  # пост соцсети: цитату оживляет скрипт рядом
_MORE = re.compile(r"\s*(?:<!-- wp:more\b.*?-->\s*)?<!--more.*?-->\s*(?:<!-- /wp:more -->\s*)?", re.S)
_INNER_MORE = re.compile(r"<!--more.*?-->", re.S)
_NEXT = re.compile(r"(?:<!-- wp:nextpage\b.*?-->\s*)?<!--nextpage-->(?:\s*<!-- /wp:nextpage -->)?", re.S)
_NOINDEX = re.compile(r"<!--\s*/?noindex\s*-->", re.I)
_MARK = re.compile(r"^[ \t]*\{\{[ \t]*вставка[ \t]+(\d{1,3})[ \t]*\}\}[ \t]*$", re.M | re.I)
_PLACED = re.compile("<p>\ue000(\\d+)\ue001</p>\n?")
_PARAGRAPH = re.compile(r"<p>(.*?)</p>", re.S)
_VIDEO = re.compile(r"<(?:video|iframe)\b[^>]*(?:youtu|rutube|vimeo|vk\.com/video|vkvideo|dzen\.ru|ok\.ru/video)|<video\b"
                    r"|\[(?:video|embed|youtube)\b|wp:(?:video|embed|core-embed)"
                    r"|(?:^|>)\s*https?://[^\s<>\"]+\s*(?:<|$)", re.I | re.M)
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
    if _NEXT.fullmatch(piece):
        return SOFT
    if _RICH.search(piece):
        return MUST
    soft, hooked, empty, heading = False, False, not _seen(piece), re.match(r"(?:<!-- wp:heading\b.*?-->\s*)?<h[1-6]\b", piece, re.I | re.S)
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
        elif _LIVE.search(_LOADED.sub(" ", piece[a:b]) if name == "img" else piece[a:b]):
            return MUST
        elif name in _SOFT_TAGS:
            soft = True
        elif name not in _TAGS or name in ("div", "a", "blockquote") and _HOOK.search(piece, a, b) or not heading and _ID.search(piece, a, b):
            return MUST  # у заголовков id ставят оглавления
        elif _BUTTON.search(piece, a, b):
            return MUST  # кнопка темы из простого слова: окно откроет скрипт
        elif name == "blockquote" and _POSTED.search(piece, a, b):
            return MUST
        elif name == "a" and kind == "open" and _POPUP.match(piece[a:b]):
            return MUST
        elif name in ("div", "span"):
            hooked |= kind == "open" and "=" in piece[a:b]
    if hooked and not soft and empty:
        return MUST  # пустой блок с классом: его заполняет скрипт
    return SOFT if soft else PLAIN


def parts(raw: str) -> list[Part]:
    """Прежний текст по порядку. PageFileError: unclear_body, too_big."""
    try:
        size = len(raw.encode())
    except UnicodeEncodeError:
        raise PageFileError("unclear_body") from None
    if "\x00" in raw or _ODD_PAIR.search(raw):  # знак NUL наша база не хранит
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
        elif kind == MUST and (m := _INNER_MORE.search(raw, start, end)) and _kind(raw[start:m.start()] + raw[m.end():end]) == PLAIN:
            out += [Part(start, m.start(), PLAIN), Part(m.start(), m.end(), MORE), Part(m.end(), end, PLAIN)]  # анонс кончается внутри абзаца
        else:
            out.append(Part(start, end, kind))
    return out


def _what(piece: str) -> str:
    """Что это за вставка, словами для сотрудника."""
    if _NEXT.fullmatch(piece):
        return "разрыв: дальше вторая страница статьи"
    names = [name for rx, name in ((_VIDEO, "видео"), (_FORM, "форма"), (_MAP, "карта")) if rx.search(piece)]
    if not names:
        if (m := re.search(r"<!-- wp:([\w/-]+)", piece)) and m.group(1) not in _BLOCKS | _SOFT_BLOCKS | {"html", "shortcode"}:
            names = ["блок " + m.group(1)]
        elif m := re.search(r"\[((?:_|\d+-?)?[a-z][\w-]*)", piece, re.I):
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


# Слова сайта в Markdown: знак, который прочтется разметкой, получает косую черту. «60*40» и «а_б» разметкой не бывают
_SIGNS = re.compile(r"[`<]|(?<!\d)\*|\*(?!\d)|(?<!\w)_|_(?!\w)|~(?=~)|(?<=~)~|\](?=[(:\[]|\Z)|&(?=#?\w*(?:;|\Z))|\\")
_STARTS = re.compile(r"[#>=|]|[:-](?=[\s:|-]|$)|\+(?=\s|$)|\d{1,9}(?=[.)](?:\s|$))")


_LABEL = re.compile(r"[\[\]*]|" + _SIGNS.pattern)  # в словах ссылки адрес ссылкой не станет, скобки и звездочки закрываем все


def _escaped(words: str, link_next: bool) -> str:
    """Внутри голого адреса косая черта стала бы его частью: адрес, где есть что закрывать, ставим в <>."""
    out = ""
    pieces = re.split(r"(https?://[^\s<>\x00]+<?)", words, flags=re.I)
    for n, piece in enumerate(pieces):
        safe = _SIGNS.sub(r"\\\g<0>", piece)
        if n % 2 and (safe != piece or link_next and not any(pieces[n + 1:])):
            safe = "<%s>%s" % (piece.rstrip("<"), "\\<" * piece.endswith("<"))
        out += safe
    return out[:-1] + "\\!" if link_next and out.endswith("!") else out  # «!» и ссылка вместе это картинка


def _markdown(line: list) -> str:
    """Слова абзаца подряд, какие бы теги между ними ни стояли, и ссылки (слова, адрес)."""
    out = ""
    for is_text, group in groupby(line, lambda item: isinstance(item, str)):
        items = list(group)
        if is_text:
            out += _escaped("".join(items), items[-1] is not line[-1])
        else:
            out += "".join("[%s](%s)" % (_LABEL.sub(r"\\\g<0>", words), _target(href)) for words, href in items)
    return out


def _line_starts(md: str) -> str:
    """Начало строки, похожее на заголовок, список, цитату или черту, остается словами."""
    out = []
    for line in md.split("\n"):
        if m := _STARTS.match(line):
            line = line[:m.end()] + "\\" + line[m.end():] if m.group()[0].isdigit() else "\\" + line
        out.append(re.sub(r"(?<=\s)#+$", r"\\\g<0>", line))  # решетки в конце заголовка Markdown убирает
    return "\n".join(out)


def _target(href: str) -> str:
    href = re.sub(r"&(?=#?\w+;)|[\\<>]", r"\\\g<0>", href.strip()).replace(" ", "%20")
    return "<%s>" % href if re.search(r"[()<>\\]", href) else href


class _Blocks(HTMLParser):
    """Простой текст строками для показа: заголовок, абзац, пункт списка, цитата. Ссылка видна вместе с адресом. Рядом то же
    разметкой Markdown (md), чем строка начинается (mark) и вложенность пункта (depth): из них собирается заготовка."""

    def __init__(self, base: str):
        super().__init__(convert_charrefs=True)
        self.base, self.mark = base, ""
        self.lists: list[str] = []
        self.out: list[dict] = []
        self.kind, self.text, self.quote = "p", "", 0
        self.line: list[str | tuple[str, str]] = []  # тот же абзац для заготовки: слова и ссылки
        self.links: list[tuple[int, int, str]] = []

    def flush(self):
        text, md = ("\n".join(filter(None, (" ".join(line.split()) for line in s.split("\x00")))) for s in (self.text, _markdown(self.line)))
        if text:
            kind = "quote" if self.quote and self.kind == "p" else self.kind
            self.out.append({"kind": kind, "text": text, "md": _line_starts(md), "mark": "> " if kind == "quote" else self.mark,
                             "depth": max(0, len(self.lists) - 1)})
        self.kind, self.text, self.line, self.links, self.mark = "p", "", [], [], ""

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.text += "\x00"
            self.line.append("\x00")
        elif tag == "a":
            href = dict(attrs).get("href") or ""
            try:  # «uslugi/kuhni» и «?p=12» без адреса записи ничего не значат
                href = urljoin(self.base, href) if href and href[0] not in "/#" else href
            except ValueError:
                pass
            self.links.append((len(self.text), len(self.line), href))
        elif tag in wl._BLOCKS or tag == "pre":
            if tag != "p" or self.kind != "li" or self.text.strip():  # <li><p>: это все еще пункт
                self.flush()
            self.quote += tag == "blockquote"
            if tag in ("ul", "ol"):
                self.lists.append("1. " if tag == "ol" else "- ")
            elif tag == "li":
                self.kind, self.mark = "li", (self.lists or ["- "])[-1]
            elif re.fullmatch("h[1-6]", tag):
                self.kind, self.mark = "h", "#" * max(2, int(tag[1])) + " "

    def handle_endtag(self, tag):
        if tag == "a" and self.links:
            at, first, href = self.links.pop()
            if href and self.text[at:].strip():
                self.text = "%s[%s](%s)" % (self.text[:at], self.text[at:], href)
                words = self.line[first:]
                if all(isinstance(item, str) for item in words):  # ссылка в ссылке: остается внутренняя, как в браузере
                    self.line[first:] = [("".join(map(str, words)), href)]
        elif tag in wl._BLOCKS or tag == "pre":
            self.flush()
            self.quote = max(0, self.quote - (tag == "blockquote"))
            if tag in ("ul", "ol") and self.lists:
                self.lists.pop()

    def handle_data(self, data):
        self.text += data
        self.line.append(data)


def outline(raw: str) -> list[dict]:
    """Текст для показа рядом: [{"kind": h, p, li, quote, insert или more, "text", "n" у вставки}]."""
    return [{k: line[k] for k in ("kind", "text", "n") if k in line} for line in _lines(raw, "")]


def draft(raw: str, base: str) -> str:
    """Прежний текст заготовкой нового в Markdown: без правок дает те же слова, вставки на своих местах."""
    out, depth = "", -1  # depth: вложенность прошлого пункта, глубже чем на один следующий не бывает
    for line in _lines(raw, base):
        if line["kind"] == "more":
            continue
        if line["kind"] == "insert":
            text = "{{вставка %d}}" % line["n"]
        else:
            text = line["mark"] + line["md"].replace("\n", " " if line["kind"] == "h" else "  \n")
        gap, last = "\n\n", depth
        depth = -1
        if line["kind"] == "li":
            gap, depth = "\n" if last >= 0 else "\n\n", min(line["depth"], last + 1)
            text = "    " * depth + text
        out += gap + text
    return out.strip()


def _lines(raw: str, base: str) -> list[dict]:
    out: list[dict] = []
    n = 0
    for part in parts(raw):
        piece = raw[part.start:part.end]
        if part.kind == PLAIN:
            reader = _Blocks(base)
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
    opened = {"a": 0, "button": 0, "form": 0}
    for m in _MARKS.finditer(before):
        name = (m.group(2) or "").lower()
        close = m.group().startswith("</")
        if not close and name in _IN_CODE.split("|"):
            return False
        if name in opened and not m.group().endswith("/>"):
            opened[name] = max(0, opened[name] + (-1 if close else 1))
    return not any(opened.values())


# 60*40*20 это размер, а не курсив. Код, готовую косую черту и адрес, который станет ссылкой, не трогаем
_SIZE = re.compile(r"\\.|(`+).*?\1|\]\([^)\s]*\)|<https?://[^\s<>]*>|https?://(?:(?!\]\()[^\s<>])*(?:\]\()?|(?<=\d)\*(?=\d)", re.S | re.I)


def _size(m: re.Match) -> str:
    text = m.group()
    if text == "*" or text.endswith("]("):  # адрес словами ссылки сам ссылкой не станет
        return re.sub(r"(?<!\\)\*", r"\\*", text)
    return text


def _html(draft: str) -> str:
    """Markdown сотрудника в HTML, который WordPress оставит «Автору» как есть."""
    targets = re.findall(r"(?<!\\)\]\(\s*<?([^)\s>]*)", re.sub(r"\\`|<https?://[^\s<>]*>|(`+).*?\1", " ", draft, flags=re.S))
    if any(u and (not safe_url(u) or u[0] in "/#" and ":" in u) for u in targets):
        raise PageFileError("draft_link")  # tg:, viber: и подобное WordPress «Автору» не сохранит
    out = render_markdown(_SIZE.sub(_size, draft))
    out = re.sub(r"(<h[1-6]) id=\"[^\"]*\"", r"\1", out)  # такой же id бывает у формы или виджета прежнего текста
    out = re.sub(r"(</?)h1>", r"\1h2>", out)  # h1 на странице уже есть: это заголовок записи
    out = re.sub(r"(<a href=\")([a-z]+:)", lambda m: m.group(1) + m.group(2).lower(), out, flags=re.I)  # HTTPS:// WordPress исправит сам
    # голый адрес строкой (в примере кода) WordPress превратил бы в плеер
    out = re.sub(r"(?im)(^[ \t]*|<p>\s*)(h)(?=ttps?://)", lambda m: "%s&#%d;" % (m.group(1), ord(m.group(2))), out)
    if "<img" in out:
        raise PageFileError("draft_images")
    out = re.sub("[\U00010000-\U0010ffff]", lambda m: "&#x%x;" % ord(m.group()), out)  # старая база сайта такой знак не примет
    # скобки в тексте это не шорткод
    return re.sub(r"<[^>]*>|[\[\]]", lambda m: {"[": "&#091;", "]": "&#093;"}.get(
        m.group(), m.group().replace("[", "%5B").replace("]", "%5D")), out)


def _tops(text: str) -> list[str]:
    """Новый текст по элементам верхнего уровня."""
    return [text[a:b].strip() for a, b in _pieces(text) if text[a:b].strip()]


def _block(top: str) -> str:
    """Элемент блоком нового редактора. Остальное (цитата, таблица, код) редактор и без пометки покажет «Классическим» блоком."""
    m = re.match(r"<(p|h[2-6]|ul|ol)>", top)
    if m is None:
        return top
    name, tag = {"p": "paragraph", "u": "list", "o": "list"}.get(m.group(1)[0], "heading"), m.group(1)
    about = ' {"ordered":true}' if tag == "ol" else ' {"level":%s}' % tag[1] if name == "heading" and tag != "h2" else ""
    return "<!-- wp:%s%s -->\n%s\n<!-- /wp:%s -->" % (name, about, top, name)


def rewrite(raw: str, draft: str) -> Rewrite:
    """Собрать новый текст записи. PageFileError: draft_short, draft_long, draft_images, draft_link, insert_place (место
    вставки не отдельной строкой), insert_unknown (нет такой или названа дважды) и отказы parts и check."""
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
        tops = [(i, n, top) for i, item in enumerate(line) if isinstance(item, str) for n, top in enumerate(_tops(item))]
        i, n, _ = next((t for t in tops if t[2].startswith("<p>")), None) or next((t for t in tops if not t[2].startswith("<h")), tops[0])
        head = _tops(str(line[i]))
        line[i:i + 1] = ["\n".join(head[:n + 1]), more, "\n".join(head[n + 1:])]
    if "<!-- wp:" in raw:  # без блоков WordPress расставит абзацы сам и разорвет ими скрипт, который остался
        line = ["\n\n".join(map(_block, _tops(item))) if isinstance(item, str) else item for item in line]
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
    taken = sorted(mark for item in line if isinstance(item, Part) for mark in _rich(raw[item.start:item.end]))
    if len(out) > _PARTS or not _rich(after) == _rich(raw) == taken or _must(after) != _must(raw):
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
