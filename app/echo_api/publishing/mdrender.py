"""Markdown статьи в HTML для площадок и кабинета (Issue #226, решения 33, 64, 65).

Один текст для людей и роботов: сырой HTML из статьи не пропускается (экранируется), адреса только из белого списка
(http, https, mailto, tel, относительные от корня и якоря). Правила и разметка повторяют `renderMarkdown` в
site/lib/blog.mjs (marked, gfm), чтобы блог на сайте и площадка клиента показывали одно и то же:
- таблицы в `<div class="tablewrap">`, зачеркнутое в `<del>`, у картинок `loading="lazy"`, у заголовков `id`;
- голые адреса (`https://...`, `www....`) и адреса в `<...>` становятся ссылками;
- ссылка или картинка с адресом не из белого списка остается просто текстом (у ссылки текст, у картинки alt);
- картинка статьи из каталога `<stem>.media/` (Issue #806, docs/ARTICLE-MEDIA.md), если вызывающий код передал ее размеры,
  получает `src="echo-media:<имя>"`, `width`, `height`: адрес на площадке подставляет адаптер (`media.substitute`), кабинет
  показывает файл через `/api/articles/{id}/media/{имя}`. Без передачи размеров такая ссылка остается текстом, как раньше.
Известные отличия от блога: переводы строк между тегами, списки задач `- [ ]` (у нас текст, у marked флажок) и зачеркивание
одной тильдой (у нас текст, у marked `del`); решение 65. Совпадение
на образце проверяет тест (tests/fixtures/markdown/sample.md и sample.html; второй файл это вывод `renderMarkdown`
из site/lib/blog.mjs на первом, при смене правил блога получить его заново). Результат детерминирован: html_sha256 публикатор сверяет перед отправкой.
Ограничение (Н4 приемки PR 919, docs/SITE-REPO.md, раздел 3): канал «репозиторий сайта» с телом `markdown` отдает текст,
только если этот модуль дает из него ровно согласованный HTML статьи. После смены правил разбора здесь уже импортированные
статьи получат `markdown_hash_mismatch`, пока их не импортируют заново: правила менять вместе с повторным импортом.
"""
import re

from markdown_it import MarkdownIt
from markdown_it.token import Token

from .media import SCHEME

_SAFE_URL = re.compile(r"^(?:https?://|mailto:|tel:|/|#)", re.I)
_PROTOCOL_RELATIVE = re.compile(r"^/[/\\]")
_HIDDEN = re.compile(r"%0[9aAdD]|%5[cC]|[\\\x00-\x20\x7f]")  # табуляция, переводы строк, пробелы, обратная косая черта в адресе

_TRANSLIT = dict(zip("абвгдежзийклмнопрстуфхцчшщъыьэюя", ["a", "b", "v", "g", "d", "e", "zh", "z", "i", "y", "k", "l", "m",
                 "n", "o", "p", "r", "s", "t", "u", "f", "h", "c", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya"]))


def safe_url(url: str) -> bool:
    u = url.strip(" \t\n\r\f\v")  # только пробелы ASCII, как safeUrl в site/lib/blog.mjs (str.strip режет и U+0085, U+001F)
    return bool(_SAFE_URL.match(u)) and not _PROTOCOL_RELATIVE.match(u) and not _HIDDEN.search(u)


def _slugify(text: str) -> str:
    s = "".join(_TRANSLIT.get(c, c) for c in text.lower())
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def _bare_link_ok(token: Token, text: str) -> bool:
    return bool(re.match(r"^(?:https?://|www\.)", text, re.I)) or (token.attrGet("href") or "").startswith("mailto:")


def _echo_media(state) -> None:
    """Картинки статьи из каталога `<stem>.media/`: адрес `echo-media:<имя>` и размеры (env: media_prefix, media)."""
    prefix, known = state.env.get("media_prefix"), state.env.get("media")
    if not prefix or not known:
        return
    for block in state.tokens:
        for t in block.children or []:
            src = t.attrGet("src") if t.type == "image" else None
            if src and src.startswith(prefix) and src[len(prefix):] in known:
                name = src[len(prefix):]
                width, height = known[name]
                t.attrSet("src", SCHEME + name)
                t.attrSet("width", str(width))
                t.attrSet("height", str(height))
                t.meta = dict(t.meta or {}, echo_media=True)


def _unsafe_links(state) -> None:
    """Ссылка с небезопасным адресом теряет разметку и остается текстом; картинка с таким адресом заменяется alt-текстом."""
    for block in state.tokens:
        if block.type != "inline" or not block.children:
            continue
        out: list[Token] = []
        skip = 0
        kids = block.children
        for n, t in enumerate(kids):
            if t.type == "link_open" and t.markup == "linkify" and not _bare_link_ok(t, kids[n + 1].content):
                skip += 1  # «example.com» без схемы и без www marked ссылкой не делает
                continue
            if t.type == "link_open" and not safe_url(t.attrGet("href") or ""):
                skip += 1
                continue
            if t.type == "link_close" and skip:
                skip -= 1
                continue
            if t.type == "image" and not (t.meta or {}).get("echo_media") and not safe_url(t.attrGet("src") or ""):
                text = Token("text", "", 0)
                text.content = t.content
                out.append(text)
                continue
            out.append(t)
        block.children = out


def _heading_ids(state) -> None:
    used: set[str] = set()
    for i, t in enumerate(state.tokens):
        if t.type == "heading_open":
            plain = "".join(c.content for c in state.tokens[i + 1].children or [] if c.type in ("text", "code_inline"))
            ident = _slugify(plain) or "razdel"
            while ident in used:
                ident += "-2"
            used.add(ident)
            t.attrSet("id", ident)


def _make() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": False, "linkify": True, "typographer": False, "breaks": False})
    md.enable(["table", "strikethrough", "linkify"])
    md.linkify.set({"fuzzy_link": True, "fuzzy_email": True, "fuzzy_ip": False})  # лишнее отсекает _unsafe_links
    md.validateLink = lambda url: True  # решает белый список выше: небезопасная ссылка остается текстом, не разметкой
    md.core.ruler.after("linkify", "echo_media", _echo_media)
    md.core.ruler.after("echo_media", "echo_unsafe_links", _unsafe_links)
    md.core.ruler.after("echo_unsafe_links", "echo_heading_ids", _heading_ids)
    rules = md.renderer.rules
    rules["s_open"] = lambda tokens, idx, options, env: "<del>"
    rules["s_close"] = lambda tokens, idx, options, env: "</del>"
    rules["table_open"] = lambda tokens, idx, options, env: '<div class="tablewrap"><table>\n'
    rules["table_close"] = lambda tokens, idx, options, env: "</table></div>\n"
    default_image = rules.get("image")

    def image(tokens, idx, options, env):
        tokens[idx].attrSet("loading", "lazy")
        return default_image(tokens, idx, options, env).replace(" />", ">")

    rules["image"] = image
    return md


_MD = _make()


def render_markdown(source: str, *, stem: str | None = None, media: dict[str, tuple[int, int]] | None = None) -> str:
    """HTML статьи. stem и media (имя файла -> (ширина, высота)) включают картинки статьи (см. описание модуля)."""
    env = {"media_prefix": stem + ".media/", "media": media} if stem and media else {}
    return _MD.render(source, env)
