"""Файл ленты полных статей для Дзена у сайта из репозитория GitHub (Issue #1938, docs/research/dzen-rss.md).

Правила те же, что у ленты блога (`site/lib/dzen.mjs`): Дзен показывает только p, a, b, i, u, s, h1-h4, blockquote,
списки и картинки, поэтому таблица становится списком; призыв обратиться к самой компании в ленту не идет, на сайте он
остается; копия закрыта от поиска (`noindex`). Разбирается html статьи, который согласовал клиент (`mdrender`), а не
markdown: это тот же текст, и второй раз разбирать его не нужно. Меняешь отбор или разметку: меняй и `dzen.mjs`, и
`dzen.php`. Совпадение с `dzen.mjs` держат общие примеры `site/test/dzen-cases.json`: их гоняют оба набора тестов.
"""
import html as html_lib
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from email.utils import format_datetime
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

ITEMS = 50
MAX_BYTES = 900_000  # GitHub отдает содержимое файла в ответе до 1 МБ, больше: без самых старых статей
UTM = "utm_source=dzen&utm_medium=social&utm_campaign=echo"
MSK = ZoneInfo("Europe/Moscow")

_CALL = re.compile(r"(?<![а-я])(?:закажите|заказывайте|запросите|запрашивайте|доверьте|поручите|запишитесь|записывайтесь|зарегистрируйтесь|оставьте|отправьте|получите|обратитесь|обращайтесь|напишите|пишите|позвоните|звоните|свяжитесь|попробуйте|подключите|подключитесь|начните|воспользуйтесь|приходите|сообщите|уточните)(?![а-я])|скидк|промокод|распродаж", re.I)
_TO_US = re.compile(r"(?<![а-я«])(?:напишите|пишите|позвоните|звоните|обратитесь|обращайтесь|приходите)\s+(?:к\s+)?нам(?![а-я])|(?<![а-я«])свяжитесь\s+с\s+нами|(?<![а-я«])(?:по)?звоните(?:\s+по\s+(?:номеру|телефону))?[\s:,]*\+?[78][\s(-]*[0-9]{3}", re.I)
_SELL = re.compile(r"(?<![а-я])(?:купите|покупайте|приезжайте|заходите|выбирайте|забронируйте|оформите)(?![а-я])", re.I)
_GAP = r"[\s().‑–—-]*"
_NEAR = re.compile(r"(?<![а-яё])(?:у\s+нас|к\s+нам)(?![а-яё])|(?<![0-9])\+?[78]" + _GAP + r"[0-9]{3}" + _GAP
                   + r"[0-9]{3}" + _GAP + r"[0-9]{2}" + _GAP + r"[0-9]{2}(?![0-9])", re.I)
_OUR = r"наш(?:[аеиу]|ей|его|ему|ем|ими?|их)?)(?![а-яё])"
_OUR_SALE = re.compile(r"(?<![а-яё])(?:мы|у\s+нас|" + _OUR + r".*(?:скидк|промокод|распродаж)"
                       r"|(?:скидк|промокод|распродаж).*(?<![а-яё])(?:у\s+нас|" + _OUR, re.I | re.S)
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=(?:<[^>]+>)?[«А-ЯA-Z])")
_TAG = re.compile(r"<[^>]+>")
_FIGURE = re.compile(r"<figure><img [^>]*>(?:<figcaption>([^<]*)</figcaption>)?</figure>")
_FORMS = re.compile(r"(?:ооо|оао|зао|пао|ао|ип|нко|ано|компания)", re.I)
_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
_WEB = re.compile(r"(?:https?://|/)", re.I)


@dataclass(frozen=True)
class Voice:
    """Чья лента. articles: начало адреса статей (`https://site.ru/blog/`): ссылка туда это польза, а не приглашение."""

    name: str
    home: str  # https://site.ru, без косой в конце
    articles: str
    description: str = ""
    ours: re.Pattern | None = field(init=False)
    door: re.Pattern = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "ours", _name_rule(self.name))
        site = re.escape(re.sub(r"^https?://(?:www\.)?", "", self.home))
        own = re.sub(r"^https?://(?:www\.)?", "", self.articles).rstrip("/")
        # статьи в корне сайта от прочих его страниц по адресу не отличить: тогда приглашением считаем любую
        useful = r"(?!(?:www\.)?%s[/\"?#])" % re.escape(own) if re.escape(own) != site else ""
        object.__setattr__(self, "door", re.compile(
            r'href="https?://%s(?:[^/"@]+\.)?(?:%s)(?![A-Za-z0-9_а-я.-])(?!/(?:blog|stati|articles|news)[/"?#])'
            % (useful, site), re.I))

    def abs(self, href: str) -> str:
        return self.home + href if href.startswith("/") else href


@dataclass(frozen=True)
class Item:
    url: str
    title: str
    description: str
    html: str
    at: datetime
    image: str
    call: str = ""  # подпись клиента для Дзена, готовый абзац (page_call.as_html)


def _name_rule(name: str) -> re.Pattern | None:
    """Имя клиента в тексте: без формы собственности и кавычек, у русских слов любое окончание. None: имя короткое."""
    raw = re.sub(r"[«»\"'“”„]", " ", _esc(name.split(",")[0].replace("ё", "е")).replace("&quot;", " "))
    words = [w for w in re.split(r"[\s-]+", raw) if w and not _FORMS.fullmatch(w)]
    if len("".join(words)) < 3:
        return None
    some = re.compile(r"[а-я]{3,}" if len(words) > 1 else r"[а-я]{5,}", re.I)
    stems = [re.sub(r"(?:[ая]я|[иыо]й|[иыое]е|[аеиоуыьэюяй])\Z", "", w, count=1, flags=re.I) + "[а-я]{0,3}"
             if some.fullmatch(w) else re.escape(w) for w in words]
    return re.compile(r"(?<![а-яa-z0-9])" + "[\\s«»\"\u00a0-]+".join(stems) + r"(?![а-яa-z0-9])", re.I)


def _esc(text: str) -> str:
    return html_lib.escape(text, quote=False).replace('"', "&quot;")


def _plain(h: str) -> str:
    return _TAG.sub("", h).strip()


def _unbold(h: str) -> str:
    return re.sub(r"</?b>", "", h)


def _in_text(h: str) -> str:
    """Внутри строки, пункта и ячейки картинку заменяет ее подпись."""
    return _FIGURE.sub(lambda m: m[1] or "", h)


def _pitch(h: str, me: Voice) -> bool:
    text = _plain(h)
    call = bool(_CALL.search(h))
    if _TO_US.search(h) or _OUR_SALE.search(text):
        return True
    if (_CALL.search(text) or _SELL.search(text)) and _NEAR.search(text):
        return True
    return call and bool(me.ours and me.ours.search(text.replace("ё", "е")) or me.door.search(h))


def _balanced(h: str) -> bool:
    return all(h.count("<%s>" % t) + h.count("<%s " % t) == h.count("</%s>" % t) for t in ("a", "b", "i", "s"))


def _without_pitch(h: str, me: Voice) -> str:
    said = _SENTENCE.split(h)
    kept = [x for x in said if not _pitch(x, me)]
    if len(kept) == len(said):
        return h
    # абзац начинался с приглашения или выделение тянется на несколько предложений: остаток непонятен, убираем целиком
    return " ".join(kept) if kept and kept[0] == said[0] and all(map(_balanced, kept)) else ""


# ---------- разбор html статьи ----------

@dataclass
class _Node:
    tag: str
    attrs: dict[str, str]
    kids: list["_Node | str"] = field(default_factory=list)


class _Tree(HTMLParser):
    """Дерево разметки mdrender: теги закрыты и вложены верно, сырого html в ней не бывает."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("", {})
        self._open = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, {k: v or "" for k, v in attrs})
        self._open[-1].kids.append(node)
        if tag not in ("img", "br", "hr"):
            self._open.append(node)

    def handle_startendtag(self, tag, attrs):
        self._open[-1].kids.append(_Node(tag, {k: v or "" for k, v in attrs}))

    def handle_endtag(self, tag):
        if len(self._open) > 1 and self._open[-1].tag == tag:
            self._open.pop()

    def handle_data(self, data):
        self._open[-1].kids.append(data)


def _tree(source: str) -> list[_Node | str]:
    parser = _Tree()
    parser.feed(source)
    parser.close()
    return parser.root.kids


_BLOCKS = frozenset({"p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "blockquote", "pre", "hr", "table", "div"})
_MARKS = {"strong": "b", "em": "i", "del": "s"}


def _text(node: _Node | str) -> str:
    return node if isinstance(node, str) else "".join(map(_text, node.kids))


def _inline(nodes: Iterable[_Node | str], me: Voice) -> str:
    out: list[str] = []
    for n in nodes:
        if isinstance(n, str):
            out.append(_esc(n[1:] if out and out[-1] == " " and n.startswith("\n") else n))
        elif n.tag in _MARKS:
            out.append("<%s>%s</%s>" % (_MARKS[n.tag], _inline(n.kids, me), _MARKS[n.tag]))
        elif n.tag == "br":
            out.append(" ")
        elif n.tag == "code":
            out.append(_esc(_text(n)))
        elif n.tag == "img":
            src, alt = n.attrs.get("src", ""), _esc(n.attrs.get("alt", ""))
            out.append('<figure><img src="%s">%s</figure>' % (
                _esc(me.abs(src)), "<figcaption>%s</figcaption>" % alt if alt else "") if _WEB.match(src) else alt)
        elif n.tag == "a":
            href, words = n.attrs.get("href", ""), _in_text(_inline(n.kids, me))
            # якорь этой же страницы, почта и телефон в Дзене никуда не ведут
            out.append('<a href="%s">%s</a>' % (_esc(me.abs(href)), words) if _WEB.match(href) else words)
        else:
            out.append(_inline(n.kids, me))
    return "".join(out)


def _paragraph(inner: str, me: Voice) -> str:
    figures = "".join(m[0] + "\n" for m in _FIGURE.finditer(inner))
    text = _without_pitch(re.sub(r" {2,}", " ", _FIGURE.sub(" ", inner)).strip(), me)
    return ("<p>%s</p>\n" % text if text else "") + figures  # картинка стоит своим блоком после абзаца


def _parts(nodes: Iterable[_Node | str]) -> Iterable[_Node]:
    """Дети по порядку; строчные узлы подряд собраны в один узел без имени."""
    run: list[_Node | str] = []
    for n in nodes:
        if isinstance(n, _Node) and n.tag in _BLOCKS:
            if any(not isinstance(x, str) or x.strip() for x in run):
                yield _Node("", {}, run)
            run = []
            yield n
        else:
            run.append(n)
    if any(not isinstance(x, str) or x.strip() for x in run):
        yield _Node("", {}, run)


def _block(n: _Node, me: Voice) -> str:
    if n.tag == "":
        return _inline(n.kids, me).strip("\n")
    if n.tag == "p":
        return _paragraph(_inline(n.kids, me), me)
    if n.tag[0] == "h" and n.tag[1:].isdigit():
        text, depth = _unbold(_in_text(_inline(n.kids, me))), min(int(n.tag[1:]), 4)
        return "" if _pitch(text, me) else "<h%d>%s</h%d>\n" % (depth, text, depth)
    if n.tag in ("ul", "ol"):
        start = ' start="%s"' % _esc(n.attrs["start"]) if "start" in n.attrs else ""
        items = "".join(_item(x, me) for x in n.kids if isinstance(x, _Node) and x.tag == "li")
        return "<%s%s>\n%s</%s>\n" % (n.tag, start, items, n.tag)
    if n.tag == "blockquote":
        return "<blockquote>\n%s</blockquote>\n" % _blocks(n.kids, me)
    if n.tag == "pre":  # каждая строка кода своим абзацем
        lines = [x for x in _text(n).split("\n") if x.strip()]
        return "<blockquote>%s</blockquote>\n" % "".join("<p>%s</p>" % _esc(x) for x in lines)
    if n.tag == "table":
        return _table(n, me)
    return "" if n.tag == "hr" else _blocks(n.kids, me)


def _blocks(nodes: Iterable[_Node | str], me: Voice) -> str:
    return "".join(_block(n, me) for n in _parts(nodes))


def _item(li: _Node, me: Voice) -> str:
    parts = list(_parts(li.kids))
    own = _in_text(" ".join(_inline(n.kids, me).strip("\n") if n.tag == "p" else _block(n, me)
                            for n in parts if n.tag not in ("ul", "ol")))
    own = re.sub(r"</p>\s*", " ", re.sub(r"</?blockquote>", "", own)).replace("<p>", "")
    own = _CHECKBOX.sub("", re.sub(r" {2,}", " ", own).strip())
    inner = (_without_pitch(own, me) + "".join(_block(n, me) for n in parts if n.tag in ("ul", "ol"))).strip()
    return "<li>%s</li>\n" % inner if inner else ""


def _rows(n: _Node) -> Iterable[_Node]:
    for kid in n.kids:
        if isinstance(kid, _Node):
            if kid.tag == "tr":
                yield kid
            else:
                yield from _rows(kid)


def _table(n: _Node, me: Voice) -> str:
    """Строка таблицы это пункт: первый столбец жирным, дальше «подпись столбца: значение». Столбцы шаблона, пустые во
    всех строках, называем под списком: на них ссылается текст статьи."""
    grid = [[_in_text(_inline(c.kids, me)) for c in row.kids if isinstance(c, _Node)] for row in _rows(n)]
    if not grid:
        return ""
    head, rows = grid[0], grid[1:]
    cols = [(i, _unbold(label)) for i, label in enumerate(head)][1:]
    blank = [(i, label) for i, label in cols if _plain(label) and all(not _plain(r[i]) for r in rows)]
    used = [c for c in cols if c not in blank]
    items = []
    for r in rows:
        text = "; ".join("%s: %s" % (label, r[i]) if len(used) > 1 and _plain(label) else r[i]
                         for i, label in used if _plain(r[i]))
        if _plain(r[0]):
            end = "" if not text or _plain(r[0])[-1] in ".?!:…" else "." if len(used) > 1 else ":"
            text = "<b>%s</b>%s%s" % (_unbold(r[0]), end, " " + text if text else "")
        if text and not _pitch(text, me):
            items.append("<li>%s</li>" % text)
    if not items:
        return ""
    ask = "<p>Заполните сами: %s.</p>\n" % ", ".join(label for _, label in blank) if blank else ""
    return "<ul>%s</ul>\n%s" % ("".join(items), ask)


_CHECKBOX = re.compile(r"\A\[[ xX]\] ")  # пункт списка задач: у mdrender это текст, у блога флажок, которого в ленте нет
_EMPTY = re.compile(r"<(ul|ol|li|blockquote)>\s*</\1>\s*")
_BARE_HEAD = re.compile(r"<h([1-4])>(?:(?!</h\1>).)*</h\1>\s*(?=<h([1-4])>|\Z)", re.S)


def body(source: str, me: Voice) -> str:
    """Текст статьи в разметке Дзена. Что осталось пустым без приглашений (список, цитата, раздел), убираем."""
    h, was = _blocks(_tree(source), me), ""
    while was != h:
        was = h
        h = _BARE_HEAD.sub(lambda m: m[0] if m[2] and m[2] > m[1] else "", _EMPTY.sub("", h))
    return h


# ---------- лента ----------

def _clean(text: str) -> str:
    return _CONTROL.sub("", text)


def _entry(i: Item, me: Voice) -> str:
    text = body(i.html, me)
    if not text.strip():
        return ""
    source = i.url + ("&" if "?" in i.url else "?") + UTM
    full = '<figure><img src="%s"></figure>\n%s%s<p>Источник: <a href="%s">блог %s</a></p>' % (
        _esc(i.image), text, i.call, _esc(source), _esc(me.name))
    day = i.at.astimezone(MSK).replace(hour=0, minute=0, second=0, microsecond=0)
    return ("<item>\n<title>%s</title>\n<link>%s</link>\n<guid isPermaLink=\"true\">%s</guid>\n<pubDate>%s</pubDate>\n"
            "<description>%s</description>\n<category>format-article</category>\n<category>noindex</category>\n"
            '<enclosure url="%s" type="image/png"/>\n<content:encoded><![CDATA[%s]]></content:encoded>\n</item>\n') % (
        _esc(_clean(i.title)), _esc(i.url), _esc(i.url), format_datetime(day), _esc(_clean(i.description)),
        _esc(i.image), _clean(full).replace("]]>", "]]]]><![CDATA[>"))


def feed(items: Iterable[Item], me: Voice, *, empty: bool = False) -> bytes:
    """Файл ленты, новые статьи сверху. Пусто: показывать нечего (empty: тогда лента без статей). Один и тот же набор
    статей дает те же байты."""
    top = ('<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0" '
           'xmlns:content="http://purl.org/rss/1.0/modules/content/">\n<channel>\n<title>%s</title>\n<link>%s/</link>\n'
           "<description>%s</description>\n<language>ru</language>\n") % (
        _esc(_clean("Блог " + me.name)), _esc(me.home), _esc(_clean(me.description or "Статьи компании " + me.name)))
    end = "</channel>\n</rss>\n"
    entries: list[str] = []
    size = len((top + end).encode())
    for i in sorted(items, key=lambda x: x.at, reverse=True):
        entry = _entry(i, me)
        size += len(entry.encode())
        if len(entries) == ITEMS or size > MAX_BYTES:
            break
        if entry:
            entries.append(entry)
    return (top + "".join(entries) + end).encode() if entries or empty else b""
