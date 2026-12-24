"""Внутренняя ссылка в тексте вышедшей страницы (Issue #1359, этап 2, docs/PAGE-EDIT.md, раздел 3а). Чистые функции.

Файл клиента не пересобирается: ссылка это вставка в одном или двух местах, остальные байты те же. Два вида:
- wrap: слова абзаца становятся ссылкой, текст страницы для читателя прежний;
- line: новый абзац «Читайте также: [заголовок](адрес).» после подходящего абзаца, когда нужных слов в тексте нет.

Место ищем только в простых абзацах верхнего уровня: без разметки, кроме выделения, без ссылок, кода, таблиц, списков и
вставок. Разбор намеренно строгий: непонятное место не предлагается. Второй рубеж независим от него: файл до и после
переводится в HTML разборщиком markdown, и отличаться они обязаны ровно на эту ссылку (_same_but_link).
Слова сравниваются по основам (query_norm), как у стратегии и подсказки ссылок решения 1003; моделей нет (решение 2).
"""
import html
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlsplit

from markdown_it import MarkdownIt
from markdown_it.common.utils import escapeHtml

from echo_api import query_norm

from .page_file import PageFileError, body_start

WRAP, LINE = "wrap", "line"
LEAD = "Читайте также: "
MIN_SHARE = 1 / 3  # доля основ темы, которая должна быть в словах ссылки (как MIN_SHARE решения 1003)
MAX_WORDS = 8
MAX_ANCHOR = 200
MAX_BYTES = 256 * 1024  # длиннее: ссылку не ставим, разбор markdown на таком файле идет секундами
CONTEXT = 120  # знаков абзаца вокруг ссылки, которые видит владелец
_WORD = re.compile(r"[^\W_]+(?:-[^\W_]+)*")
_FIRST = re.compile(r"[0-9A-Za-zА-Яа-яЁё«„“(]|\*\*?[0-9A-Za-zА-Яа-яЁё«„“]")
_LIST = re.compile(r"\d{1,9}[.)](?:[ \t]|$)")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
_HEADING = re.compile(r" {0,3}(#{1,6})[ \t]+(.*)")
_UNDERLINE = re.compile(r" {0,3}(=+|-+)[ \t]*")  # заголовок подчеркиванием
_HTML_HEADING = re.compile(r" {0,3}<h([1-6])\b[^<>]*>(.*)", re.I)
_BOLD_LINE = re.compile(r"(\*\*|__)(.+)\1:?|(.{1,40}):")  # «**Источники**» и «Источники:» вместо заголовка
# раздел источников: слово в любом месте заголовка («Список литературы», «Полезные ссылки»)
_SOURCES = re.compile(r"источник|литератур|ссылк|sources|references|bibliography", re.I)
# знаки, с которыми абзац не «простой»: ссылки, код, теги, вставки шаблонизаторов, таблицы, формулы, экранирование
_NOT_PLAIN = re.compile(r"[\[\]<>{}|$`\\]|://|www\.|@")
# вне блоков кода: разметка, внутри которой пустая строка не заканчивает блок
_OPAQUE = re.compile(r"<!--|<(?:pre|script|style|textarea)\b|\{%|\{\{|\$\$|<!\[CDATA\[|<\?", re.I)
_TAG = re.compile(r"<(/?)([a-z][a-z0-9-]*)([^<>]*)(>?)", re.I)
_VOID = frozenset("area base br col embed hr img input link meta source track wbr".split())
_DEFINITION = re.compile(r"\s*:")  # «Термин» и под ним «: определение»
_CODE_SPAN = re.compile(r"(`+)(?!`).*?(?<!`)\1(?!`)")
_BAD_TEXT = re.compile(r"[\[\]<>{}|$`\\*_~\"^=]")
_SPACES = "\t\u00a0\u00ad\u2009\u202f"  # невидимые знаки обычного текста
_MD = MarkdownIt("commonmark", {"html": True}).enable(["table", "strikethrough"])


@dataclass(frozen=True)
class Para:
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class Place:
    mode: str
    at: int  # место в тексте файла: начало слов ссылки (wrap) или конец абзаца (line)
    text: str  # слова ссылки
    before: str  # что читатель видит перед ссылкой и после нее, для предпросмотра
    after: str


def page_id(url: str) -> str:
    """Одна страница независимо от схемы, www, кодировки хоста и пути и косой черты в конце; пусто: не адрес страницы."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").encode("idna").decode().lower().removeprefix("www.")
    except (ValueError, UnicodeError):
        return ""
    if parts.scheme not in ("http", "https") or not host:
        return ""
    try:  # `%2F` и байты не в UTF-8 оставляем как есть: раскрытые, они сошлись бы с другой страницей
        path = unquote(re.sub("%2f", "%252F", parts.path, flags=re.I), errors="strict")
    except UnicodeDecodeError:
        path = parts.path
    return host + (path.rstrip("/") or "/")


def href_of(url: str) -> str:
    """Адрес в файле: от корня сайта, чтобы сборщик не принял ссылку за внешнюю. Только знаки, которые markdown не
    разбирает; кириллица кодируется. Адрес не в UTF-8 (старые сайты на cp1251) и с `%2F` без потерь не перекодировать:
    PageFileError bad_target."""
    raw = urlsplit(url).path
    try:
        path = quote(unquote(raw, errors="strict"), safe="/-._~")
    except UnicodeError:
        raise PageFileError("bad_target") from None
    if "%2f" in raw.lower():
        raise PageFileError("bad_target")
    if not path.startswith("/") or path.startswith("//") or len(path) > 3000:
        raise PageFileError("bad_target")
    return path


def decode(data: bytes) -> str:
    if len(data) > MAX_BYTES:
        raise PageFileError("too_big")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise PageFileError("not_utf8") from None


def paragraphs(text: str) -> list[Para]:
    """Простые абзацы тела, где можно поставить ссылку. PageFileError unclear_body: в тексте есть разметка, внутри
    которой границы абзацев неизвестны."""
    pos, out = body_start(text), []
    block: list[tuple[int, str]] = []
    fence, sources = "", 0  # sources: уровень заголовка, открывшего раздел источников; подзаголовок раздел не закрывает
    depth = 0  # открытых блочных тегов: одни сборщики разбирают markdown внутри <div>, другие показывают его как есть

    def heading(level, title):
        nonlocal sources
        if not sources or level <= sources:
            sources = level if _SOURCES.search(title) else 0

    def close():
        lines = [line.strip() for _, line in block]
        if len(lines) == 1 and _BOLD_LINE.fullmatch(lines[0]) and _SOURCES.search(lines[0]):
            heading(7, lines[0])
        elif len(lines) > 1 and _UNDERLINE.fullmatch(block[-1][1]):
            heading(1 if lines[-1][0] == "=" else 2, " ".join(lines[:-1]))
        if block and not sources and not depth and _plain(block):
            first, (last, line) = block[0][0], block[-1]
            end = last + len(line.rstrip(" \t"))
            out.append(Para(first, end, text[first:end]))
        block.clear()

    while pos < len(text):
        stop = text.find("\n", pos)
        stop = len(text) if stop < 0 else stop
        line = text[pos:stop].removesuffix("\r")
        mark = _FENCE.match(line)
        if fence:
            if mark and mark.group(1)[0] == fence[0] and len(mark.group(1)) >= len(fence) and not line[mark.end():].strip():
                fence = ""
        elif mark:
            close()
            fence = mark.group(1)
        elif not line.strip(" \t"):
            close()
        else:
            if _OPAQUE.search(line) and (line.count("`") > 200 or _OPAQUE.search(_CODE_SPAN.sub("", line))):
                raise PageFileError("unclear_body")
            title = _HEADING.match(line) or _HTML_HEADING.match(line)
            if title:
                level = title.group(1)
                heading(len(level) if level[0] == "#" else int(level), title.group(2))
            block.append((pos, line))
            if depth or line.lstrip(" ").startswith("<"):
                for end, name, rest, closed in _TAG.findall(line):
                    if name.lower() not in _VOID and not (closed and rest.endswith("/")):
                        depth = max(0, depth + (-1 if end else 1))
        pos = stop + 1
    close()
    return out


def _plain(block: list[tuple[int, str]]) -> bool:
    lines = [line for _, line in block]
    if any(not _FIRST.match(line) or _LIST.match(line) or _NOT_PLAIN.search(line)
           or any(not ch.isprintable() and ch not in _SPACES for ch in line) for line in lines):
        return False
    return not lines[-1].rstrip().endswith(":")  # после двоеточия идет список или таблица: разрывать их нельзя


def places(data: bytes, topic: str, limit: int = 2) -> list[Place]:
    """Места для ссылки на страницу с заголовком topic: до limit абзацев со словами темы и один новый абзац. Сначала
    то, где совпало больше слов. Пусто: в файле нет ни одного простого абзаца."""
    text = decode(data)
    want = query_norm.query_stemset(topic)
    found, near = [], []
    for para in paragraphs(text):
        common, best = match(para.text, want)
        if not _DEFINITION.match(text, para.end):
            near.append((common, para.end, para))
        if best is not None:
            score, start, end = best
            found.append((-score, para.start + start, _place(para, start, end)))
    found.sort(key=lambda f: f[:2])
    out = [f[2] for f in found[:limit]]
    if near:
        para = max(near, key=lambda n: n[:2])[2]  # больше общих слов, при равенстве ближе к концу
        out.append(Place(LINE, para.end, line_text(topic), _tail(shown(para.text)), ""))
    return out


def match(text: str, want) -> tuple[int, tuple[int, int, int] | None]:
    """Сколько основ темы want есть в абзаце и лучшие слова для ссылки (_best) или None."""
    words = [(m.start(), m.end(), _stem(m.group())) for m in _WORD.finditer(text)]
    return len({s for _, _, s in words} & want), _best(text, words, want)


def _stem(word: str) -> str:
    token = query_norm.norm_text(word)
    return "" if token in query_norm.STOP_WORDS else query_norm.stems([token])[0]


def _best(text: str, words, want) -> tuple[int, int, int] | None:
    """Самый близкий к теме кусок абзаца: (совпавших основ, начало, конец). Начинается и кончается словом темы, внутри не
    больше одного чужого слова, между словами только пробел. У темы из одного слова хватает его одного."""
    need = max(min(2, len(want)), 1)
    best = None
    for i, (start, _, stem) in enumerate(words):
        if stem not in want:
            continue
        seen, strange = {stem}, 0
        for j in range(i, min(i + MAX_WORDS, len(words))):
            if j > i:
                if text[words[j - 1][1]:words[j][0]] not in (" ", "\u00a0"):
                    break
                if words[j][2] in want:
                    seen.add(words[j][2])
                elif words[j][2]:
                    strange += 1
                    if strange > 1:
                        break
                    continue
                else:
                    continue
            key = (len(seen), -(j - i), -start)
            if len(seen) >= need and len(seen) >= MIN_SHARE * len(want) and (best is None or key > best[0]) \
                    and _free(text, start, words[j][1]):
                best = (key, start, words[j][1])
    return None if best is None else (best[0][0], best[1], best[2])


def _free(text: str, start: int, end: int) -> bool:
    """Скобки ссылки не разрежут слово (знак ударения, мягкий перенос) и не станут картинкой `![` или сноской."""
    near = text[start - 1:start], text[end:end + 1]
    return near[0] not in ("!", "^", "\u00ad") and near[1] != "\u00ad" and not (near[1] and unicodedata.combining(near[1]))


def _tail(text: str) -> str:
    return text if len(text) <= CONTEXT else "..." + text[-CONTEXT:]


def _place(para: Para, start: int, end: int) -> Place:
    words, seen = para.text[start:end], shown(para.text)
    plain, at = " ".join(words.split()), -1
    for _ in range(" ".join(para.text[:start].split()).count(plain) + 1):  # те же слова могли встретиться раньше
        at = seen.find(plain, at + 1)
    after = seen[at + len(plain):]
    return Place(WRAP, para.start + start, words, _tail(seen[:max(at, 0)]),
                 after if len(after) <= CONTEXT else after[:CONTEXT] + "...")


def shown(text: str) -> str:
    """Абзац, каким его видит читатель: без разметки выделения, сущности раскрыты, пробелы одиночные."""
    return " ".join(html.unescape(re.sub(r"<[^<>]*>", "", _MD.render(text))).split())


def clean(value: str) -> str:
    """Чужой текст без невидимых знаков: мягкий перенос и знаки направления убираются, остальные станут пробелом."""
    value = "".join(ch for ch in value if unicodedata.category(ch) != "Cf")
    return " ".join("".join(ch if ch.isprintable() else " " for ch in value).split())


def line_text(raw: str) -> str:
    """Текст ссылки нового абзаца: заголовок страницы без знаков разметки."""
    text = " ".join(_BAD_TEXT.sub(" ", re.sub(r"[\"`*]", "", clean(raw or ""))).split())
    return text[:MAX_ANCHOR].rstrip(" .")


def locate(data: bytes, mode: str, at: int, words: str) -> tuple[Place, str]:
    """Проверить место, которое выбрал человек: (место, абзац). Место из запроса, поэтому ничему в нем не верим:
    PageFileError bad_place, bad_value."""
    text = decode(data)
    for para in paragraphs(text):
        if mode == LINE and at == para.end and not _DEFINITION.match(text, para.end):
            if not words or words != line_text(words):
                raise PageFileError("bad_value")
            return Place(LINE, at, words, _tail(shown(para.text)), ""), para.text
        if mode == WRAP and para.start <= at < para.end:
            start, end = at - para.start, at - para.start + len(words)
            if (not 1 <= len(words) <= MAX_ANCHOR or para.text[start:end] != words or not _whole(para.text, start, end)
                    or _BAD_TEXT.search(words) or "\n" in words):
                raise PageFileError("bad_place")
            return _place(para, start, end), para.text
    raise PageFileError("bad_place")


def _whole(text: str, start: int, end: int) -> bool:
    """Кусок из целых слов, вокруг которого нет знаков, меняющих смысл скобок."""
    inside = [m for m in _WORD.finditer(text) if m.start() < end and m.end() > start]
    return bool(inside) and inside[0].start() == start and inside[-1].end() == end \
        and _free(text, start, end)


def inserts(data: bytes, place: Place, href: str) -> list[list]:
    """Вставки [[место, текст], ...] по возрастанию: место в знаках прежнего файла."""
    if place.mode == WRAP:
        return [[place.at, "["], [place.at + len(place.text), "](%s)" % href]]
    eol = "\r\n" if b"\r\n" in data else "\n"
    return [[place.at, "%s%s%s[%s](%s)%s" % (eol, eol, LEAD, place.text, href, _stop(place.text))]]


def _stop(text: str) -> str:
    return "" if text.endswith(("?", "!", "…")) else "."


def put(data: bytes, ops: list[list]) -> bytes:
    text = decode(data)
    for at, piece in sorted(ops, key=lambda op: op[0], reverse=True):
        if not 0 <= at <= len(text):
            raise PageFileError("bad_place")
        text = text[:at] + piece + text[at:]
    out = text.encode("utf-8")
    if len(out) > MAX_BYTES:
        raise PageFileError("too_big")
    return out


def take(data: bytes, ops: list[list]) -> bytes:
    """Обратное к put: вынуть ровно то, что вставили."""
    text = decode(data)
    for at, piece in sorted(ops, key=lambda op: op[0]):  # предыдущие уже вынуты, место снова прежнее
        if text[at:at + len(piece)] != piece:
            raise PageFileError("bad_place")
        text = text[:at] + text[at + len(piece):]
    return text.encode("utf-8")


def has(data: bytes, url: str) -> bool:
    """В файле есть адрес этой страницы: от корня или полный, с косой чертой в конце или без, кириллица кодирована или
    нет. Такой же путь на чужом сайте или внутри другого пути не считается."""
    text, host = decode(data), page_id(url).partition("/")[0]
    path = href_of(url).rstrip("/")
    try:
        hosts = {host, host.encode().decode("idna")}
    except UnicodeError:
        hosts = {host}
    before = r"(?:(?<![\w/%%.~-])|//(?:www\.)?(?:%s))" % "|".join(map(re.escape, sorted(hosts)))
    return any(re.search(before + re.escape(p) + r"/?(?![\w/%.~-])", text, re.I) is not None for p in {path, unquote(path)})


def add(data: bytes, place: Place, url: str) -> tuple[bytes, list[list]]:
    """Файл со ссылкой на url и вставки. PageFileError: already_linked, bad_place (место меняет не только ссылку)."""
    href = href_of(url)
    if has(data, url):
        raise PageFileError("already_linked")
    ops = inserts(data, place, href)
    out = put(data, ops)
    if take(out, ops) != data or not _same_but_link(data, out, place, href):
        raise PageFileError("bad_place")
    return out, ops


def _same_but_link(before: bytes, after: bytes, place: Place, href: str) -> bool:
    """HTML файла со ссылкой отличается от прежнего ровно на эту ссылку."""
    try:
        old, new = (_MD.render(text[body_start(text):]) for text in (decode(before), decode(after)))
    except Exception:  # noqa: BLE001 - не разобралось: такое место не годится
        return False
    inner = escapeHtml(place.text)
    link = '<a href="%s">%s</a>' % (href, inner)
    if place.mode == LINE:
        link, inner = "<p>%s%s%s</p>\n" % (LEAD, link, _stop(place.text)), ""
    return new.count(link) == 1 and new.replace(link, inner) == old
