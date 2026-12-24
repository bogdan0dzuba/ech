"""Точечная правка шапки файла статьи (Issue #1359, docs/PAGE-EDIT.md).

Файл принадлежит клиенту, поэтому он не пересобирается: меняется только само значение ключа (заголовок, описание) в его
строке, остальные байты те же (переводы строк, BOM, порядок ключей, комментарии, тело). Описания в шапке нет: под
заголовком появляется одна новая строка, возврат ее убирает. Разбор намеренно строгий: все,
что нельзя прочитать однозначно (повтор ключа, многострочное значение, ссылка или тег YAML, ключ в кавычках, шапка не
YAML), это отказ с кодом, а не догадка. Разборщик YAML не нужен: понимаем только простой вид, который пишут люди и мы.
"""
import re
from collections.abc import Mapping
from dataclasses import dataclass

from .repo_format import MAX_FILE_BYTES, _bad_chars, _template_syntax

LIMITS = {"title": 200, "description": 500}
# Ключи, которыми сборщики задают заголовок для поиска (`<title>`) отдельно от заголовка статьи. Берем такой ключ, только
# если его значение и стоит в `<title>` живой страницы (page_edit).
SEARCH_KEYS = ("seo_title", "seoTitle", "meta_title", "metaTitle")
MAX_VALUE = 5000  # прежнее значение хранится в строке правки: длиннее это уже не заголовок и не описание
_KEY = re.compile(r"([A-Za-z_][A-Za-z0-9_-]*)[ \t]*:(?=[ \t]|$)")
_DOUBLE = re.compile(r'"((?:[^"\\]|\\.)*)"')
_SINGLE = re.compile(r"'((?:[^']|'')*)'")
_ESCAPES = {"\\": "\\", '"': '"', "/": "/", "n": "\n", "t": "\t"}
_LINE_BREAKS = "\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"  # их YAML и сборщики могут считать концом строки


class PageFileError(ValueError):
    """Файл или значение не подходит для точечной правки; code для кабинета."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Field:
    value: str  # прочитанное значение
    token: str  # как оно записано в файле (с кавычками): по нему откат возвращает прежние байты
    start: int  # место token в тексте файла
    end: int


def normalize(field: str, raw) -> str:
    """Новое значение: одна строка без разметки и управляющих знаков. Прямые кавычки и обратная косая не принимаются:
    сборщики сайтов читают экранирование по-разному, а «елочки» и „лапки“ выглядят одинаково у всех."""
    if field not in LIMITS or not isinstance(raw, str) or _bad_chars(raw):
        raise PageFileError("bad_value")
    value = " ".join(raw.split())
    if not 1 <= len(value) <= LIMITS[field] or any(ch in '<>"\\' for ch in value) or _bad_chars(value):
        raise PageFileError("bad_value")
    if _template_syntax(value) or not value.isprintable():
        raise PageFileError("bad_value")
    return value


def token_of(value: str) -> str:
    """Значение в файле: всегда в двойных кавычках, как пишет канал статей. Экранировать нечего (normalize)."""
    return '"%s"' % value


def value_of(token: str) -> str:
    """Значение по его записи в файле (Field.token)."""
    return _field([(0, "k: " + token)], 0).value


def read(data: bytes, keys: dict[str, str]) -> dict[str, Field]:
    """Поля шапки: keys это наше имя -> ключ в файле клиента. Нет ключа: поля в ответе нет. PageFileError: too_big,
    not_utf8, no_header, unclear_header, duplicate_key, unclear_value."""
    if len(data) > MAX_FILE_BYTES:
        raise PageFileError("too_big")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise PageFileError("not_utf8") from None
    lines, _ = _header(text)
    found: dict[str, list[int]] = {}
    for i, (_, line) in enumerate(lines):
        if not line.strip() or line[0] in " \t#" or line == "-" or line.startswith("- "):
            continue  # пустая строка, комментарий, вложенное значение или список под ключом
        m = _KEY.match(line)
        if m is None:
            raise PageFileError("unclear_header")
        value = line[m.end():].strip()
        if value[:1] in ('"', "'") and _quoted(value) is None:
            raise PageFileError("unclear_header")  # кавычка не закрыта: дальше может идти текст, а не ключи
        found.setdefault(m.group(1), []).append(i)
    out = {}
    for name, key in keys.items():
        at = found.get(key, [])
        if len(at) > 1:
            raise PageFileError("duplicate_key")
        if at:
            out[name] = _field(lines, at[0])
    return out


def search_titles(data: bytes, keys: dict[str, str]) -> dict[str, Field]:
    """Заголовки для поиска в шапке: ключ -> поле. Непонятно записанный ключ пропускаем: мешать правке обычного
    заголовка он не должен."""
    out = {}
    for key in SEARCH_KEYS:
        if key in keys.values():
            continue
        try:
            out.update(read(data, {key: key}))
        except PageFileError:
            continue
    return out


def replace(data: bytes, keys: dict[str, str], tokens: Mapping[str, str | None]) -> bytes:
    """Файл, где у названных полей стоит новая запись значения. Поля нет в шапке: новая строка сразу под заголовком;
    None: строку поля убрать (возврат такой правки). Все остальные байты те же."""
    fields = read(data, keys)
    text = data.decode("utf-8")
    cuts: list[tuple[int, int, str]] = []
    for name, token in tokens.items():
        f = fields.get(name)
        if name == "title" and (f is None or token is None) or f is None and token is None:
            raise PageFileError("no_key")
        if f is None:
            if name not in keys or "title" not in fields:
                raise PageFileError("no_key")
            at = text.index("\n", fields["title"].end) + 1  # шапка закрыта, поэтому перевод строки есть
            eol = "\r\n" if text[at - 2] == "\r" else "\n"
            cuts.append((at, at, "%s: %s%s" % (keys[name], token, eol)))
        elif token is None:
            cuts.append((text.rindex("\n", 0, f.start) + 1, text.index("\n", f.end) + 1, ""))
        else:
            cuts.append((f.start, f.end, token))
    for start, end, piece in sorted(cuts, reverse=True):
        text = text[:start] + piece + text[end:]
    out = text.encode("utf-8")
    if len(out) > MAX_FILE_BYTES:
        raise PageFileError("too_big")
    want = {n: f.token for n, f in fields.items()} | dict(tokens)
    if {n: f.token for n, f in read(out, keys).items()} != {n: t for n, t in want.items() if t is not None}:
        raise PageFileError("unclear_value")
    return out


def body_start(text: str) -> int:
    """Где в тексте файла кончается шапка и начинается тело."""
    return _header(text)[1]


def _header(text: str) -> tuple[list[tuple[int, str]], int]:
    """Строки шапки между двумя `---`: (место начала строки в тексте, строка без перевода строки), и начало тела."""
    pos = 1 if text.startswith("\ufeff") else 0
    lines: list[tuple[int, str]] = []
    opened = False
    while pos < len(text):
        end = text.find("\n", pos)
        stop = len(text) if end < 0 else end
        line = text[pos:stop - 1] if stop > pos and text[stop - 1] == "\r" else text[pos:stop]
        if any(ch in _LINE_BREAKS for ch in line):
            raise PageFileError("unclear_header")
        fence = line.rstrip(" \t") == "---"
        if not opened:
            if not fence:
                break
            opened = True
        elif fence:
            return lines, len(text) if end < 0 else end + 1
        elif line.rstrip(" \t") == "...":
            raise PageFileError("unclear_header")
        else:
            lines.append((pos, line))
        if end < 0:
            break
        pos = end + 1
    raise PageFileError("no_header")


def _quoted(value: str):
    """Совпадение значения в кавычках, если после него только пробелы или комментарий."""
    m = (_DOUBLE if value[0] == '"' else _SINGLE).match(value)
    if m is None:
        return None
    rest = value[m.end():]
    return m if not rest.strip() or re.match(r"[ \t]+#", rest) else None


def _field(lines: list[tuple[int, str]], i: int) -> Field:
    at, line = lines[i]
    for _, following in lines[i + 1:]:
        if following.strip():
            if following[0] in " \t":  # продолжение значения или вложенная структура
                raise PageFileError("unclear_value")
            break
    m = _KEY.match(line)
    if m is None:
        raise PageFileError("unclear_header")
    begin = m.end() + len(line[m.end():]) - len(line[m.end():].lstrip(" \t"))
    raw = line[begin:].rstrip(" \t")
    if not raw or raw[0] == "#":
        raise PageFileError("unclear_value")
    if raw[0] in "\"'":
        q = _quoted(raw)
        token = q.group(0)
        value = _unescape(q.group(1)) if raw[0] == '"' else q.group(1).replace("''", "'")
    else:
        token = re.split(r"[ \t]+#", raw, maxsplit=1)[0]
        if token[0] in "|>&*!{}[]%@`,#" or re.match(r"[-?:]([ \t]|$)", token) or re.search(r":([ \t]|$)", token):
            raise PageFileError("unclear_value")
        value = token
    if not value.strip() or len(value) > MAX_VALUE or "\x00" in value:
        raise PageFileError("unclear_value")
    return Field(value, token, at + begin, at + begin + len(token))


def _unescape(inner: str) -> str:
    def one(m):
        if m.group(1) not in _ESCAPES:
            raise PageFileError("unclear_value")
        return _ESCAPES[m.group(1)]
    return re.sub(r"\\(.)", one, inner)
