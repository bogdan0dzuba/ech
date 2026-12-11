"""Markdown статьи в HTML для площадок и кабинета (Issue #226, решения 33, 61).

Один текст для людей и роботов: сырой HTML из статьи не пропускается (экранируется), адреса только из белого списка
(http, https, mailto, tel, относительные от корня и якоря). Правила совпадают с `renderMarkdown` в site/lib/blog.mjs
(gfm: таблицы, зачеркивание); отличие одно: у заголовков нет id, WordPress и кабинет они не нужны.
Результат детерминирован: один файл всегда дает один HTML (html_sha256 публикатор сверяет перед отправкой).
"""
import re

from markdown_it import MarkdownIt

_SAFE_URL = re.compile(r"^(?:https?://|mailto:|tel:|/|#)", re.I)
_PROTOCOL_RELATIVE = re.compile(r"^/[/\\]")
_HIDDEN = re.compile(r"%0[9aAdD]|%5[cC]|[\\\x00-\x20\x7f]")  # табуляция, переводы строк, пробелы, обратная косая черта в адресе


def safe_url(url: str) -> bool:
    u = url.strip()
    return bool(_SAFE_URL.match(u)) and not _PROTOCOL_RELATIVE.match(u) and not _HIDDEN.search(u)


def _make() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False, "breaks": False})
    md.enable(["table", "strikethrough"])
    md.validateLink = safe_url  # небезопасная ссылка не становится ссылкой: остается экранированным текстом
    return md


_MD = _make()


def render_markdown(source: str) -> str:
    return _MD.render(source)
