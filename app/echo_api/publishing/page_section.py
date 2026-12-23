"""Раздел, перенесенный из слабой страницы в сильную (Issue #1359, этап 3, docs/PAGE-MERGE.md, раздел 2). Чистые функции.

Текст раздела пишет и согласует человек, здесь он только вставляется перед списком источников или в конец файла.
Остальные байты прежние; HTML файла после вставки отличается ровно на этот раздел, иначе bad_section.
"""
import re

from .page_file import PageFileError, body_start
from .page_links import _FENCE, _HEADING, _MD, _SOURCES, clean, decode, paragraphs, shown
from .repo_format import FormatError, markdown_body

MAX_SECTION = 6000
MAX_HEADS = 12
_HEAD = "---\n---\n"  # paragraphs читает файл с шапкой, у раздела ее нет


def normalize(raw: str | None) -> str | None:
    """Раздел из формы или None (переносить нечего). PageFileError bad_section: разметка, которую сборщик сайта
    прочитал бы иначе, чем мы показали."""
    if raw is None or not raw.strip():
        return None
    try:
        text = markdown_body(raw.strip())
    except FormatError:
        raise PageFileError("bad_section") from None
    if len(text) > MAX_SECTION or not _paragraph(text):
        raise PageFileError("bad_section")
    return text


def _paragraph(text: str) -> str:
    """Самый длинный простой абзац: по нему раздел узнают на живой странице."""
    return max((p.text for p in paragraphs(_HEAD + text)), key=len, default="")


def fragment(text: str) -> str:
    return shown(_paragraph(text))


def _lines(text: str):
    """(место, строка, уровень и текст заголовка или None) вне блоков кода."""
    pos, fence = body_start(text), ""
    while pos < len(text):
        stop = text.find("\n", pos)
        stop = len(text) if stop < 0 else stop
        line = text[pos:stop].removesuffix("\r")
        mark = _FENCE.match(line)
        if fence:
            if mark and mark.group(1)[0] == fence[0] and len(mark.group(1)) >= len(fence):
                fence = ""
        elif mark:
            fence = mark.group(1)
        else:
            head = _HEADING.match(line)
            yield pos, line, (len(head.group(1)), head.group(2)) if head else None
        pos = stop + 1


def outline(data: bytes) -> dict:
    """Что на странице: слов и подзаголовки. Подсказка тому, кто читает страницы перед объединением."""
    text = decode(data)
    heads = [clean(shown(head[1].rstrip("# ")))[:200] for _, _, head in _lines(text) if head and head[0] in (2, 3)]
    return {"words": len(re.findall(r"\w+", shown(text[body_start(text):]))), "heads": heads[:MAX_HEADS]}


def insert(data: bytes, section: str) -> tuple[bytes, str]:
    """Файл с разделом и вставленный кусок (по нему раздел потом вынимается)."""
    text = decode(data)
    paragraphs(text)  # непонятное тело (комментарии, вставки шаблонизатора): unclear_body, файл не трогаем
    if not any(t.type == "paragraph_open" for t in _MD.parse(text[body_start(text):])):
        raise PageFileError("section_html")  # тело записано в HTML: сайт показал бы разметку раздела как есть
    at = len(text)
    for pos, _, head in _lines(text):
        if head and _SOURCES.search(head[1]):
            at = min(at, pos)
        elif head and head[0] <= 2:
            at = len(text)  # после списка источников есть обычный раздел: список не последний
    eol = "\r\n" if "\r\n" in text else "\n"
    section = section.replace("\n", eol)
    before = text[:at]
    gap = "" if before.endswith(eol * 2) else eol if before.endswith(eol) else eol * 2
    piece = gap + section + (eol if at == len(text) else eol * 2)
    if piece.strip() in text:
        raise PageFileError("bad_section")
    after = before + piece + text[at:]
    start = body_start(text)
    if _MD.render(after[start:]) != _MD.render(text[start:at]) + _MD.render(section) + _MD.render(text[at:]) \
            or _MD.render(text[start:]) != _MD.render(text[start:at]) + _MD.render(text[at:]):
        raise PageFileError("bad_section")
    return after.encode("utf-8"), piece


def remove(data: bytes, piece: str) -> bytes:
    """Вынуть раздел. Его уже нет: файл прежний. Раздел правили: changed_since. Соседние тексты не склеиваются: где
    отступ держался на разделе, остается пустая строка."""
    text = decode(data)
    if text.count(piece) != 1:
        ours, there = ({line.strip() for line in t.splitlines()} - {""} for t in (piece, text))
        if ours & there:
            raise PageFileError("changed_since")
        return data
    before, after = text.split(piece)
    start = body_start(text)
    if start > len(before):
        raise PageFileError("changed_since")
    eol = "\r\n" if "\r\n" in text else "\n"
    want = _MD.render(before[start:]) + _MD.render(after)
    for gap in ("", eol, eol * 2):
        if _MD.render(before[start:] + gap + after) == want:
            return (before + gap + after).encode("utf-8")
    raise PageFileError("changed_since")
