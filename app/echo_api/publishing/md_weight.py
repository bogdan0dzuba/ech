"""Пределы тела markdown: тело, разбор которого занял бы сервер на секунды, отклоняется до разбора (Issue #1706).

Один модуль для канала «репозиторий сайта» (repo_format.py), публикатора, импорта статей (importer.py) и CI статей
(scripts/check_articles.py грузит его по пути файла, поэтому здесь нет импортов из `echo_api`: только стандартная
библиотека и, для тела с определениями ссылок, markdown-it-py).
"""
import functools
import re

# Пределы тела markdown (Issue 1706): разбор коротких ссылок и скобок в 0,9 МБ шел 6-35 с и занимал публикатор. Все,
# кроме раскрытия ссылок по определениям, считается по знакам до разбора. В переборе тяжелых тел у самих пределов разбор
# занимал до 2,5 с (замер 29.12); запас к обычной
# статье (до 20 КБ, 150 строк, 600 знаков разметки, 20 заголовков) не меньше семикратного.
MAX_MD_BYTES = 128 * 1024  # он же предел суммы адресов и подписей всех ссылок: `[a]: ...` раскрывается в каждое `[a]`
MAX_MD_LINES = 3000
MAX_MD_MARKS = 5000  # все знаки, на которых разборщик markdown останавливается (и таблицы)
MD_MARKS = "[]<>*_`~!|&#{}$%+-:=@\\^"
MAX_MD_HEADINGS = 500  # id одинаковых заголовков растут квадратично
MAX_MD_DOTS = 3000  # «слово.слово»: каждое может оказаться адресом, поиск таких ссылок растет квадратично
MAX_MD_SCHEMES = 500  # «://»: на каждом разборщик заново смотрит остаток абзаца
# Поиск голых адресов (linkify) квадратичен и в слитной строке без пробелов со знаками [$+<=>^`|]: 10 КБ вида `|www.a`
# шли секунды, 123 КБ 72 с. Считается сумма по таким отрезкам «число этих знаков на длину отрезка»; у обычной ссылки с
# параметрами это тысячи, предел в сотни раз выше.
MAX_MD_GLUED = 1_500_000
_GLUE_MARK = re.compile("[$+<=>^`|\uff5c]")
# Цитаты: строки после `>` разборщик просматривает заново от каждого такого знака; 400 знаков на 2400 строк шли 12 с
MAX_MD_QUOTES = 50
_QUOTE_PREFIX = re.compile(r"^[ \t>*+\-\d.)]*>", re.M)  # начало строки до последнего `>`, в том числе в пункте списка
_HEADING_MARK = re.compile(r"#(?=[ \t]|$)", re.M)
_DOT_JOIN = re.compile(r"\w\.(?=\w)")


@functools.cache
def _links_parser():
    from markdown_it import MarkdownIt  # нужен только телу с определениями ссылок

    md = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
    md.validateLink = lambda url: True  # считаются все адреса, и небезопасные
    return md


def too_heavy(text: str) -> bool:
    """Тело, разбор которого надолго занял бы публикатор. Сначала только счет знаков; разбор (один, без HTML) нужен лишь
    телу с определениями ссылок: сколько раз они раскроются, по знакам не видно."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if (len(text.encode("utf-8", "replace")) > MAX_MD_BYTES or text.count("\n") >= MAX_MD_LINES
            or sum(text.count(mark) for mark in MD_MARKS) > MAX_MD_MARKS
            or len(_HEADING_MARK.findall(text)) > MAX_MD_HEADINGS or len(_DOT_JOIN.findall(text)) > MAX_MD_DOTS
            or text.count("://") > MAX_MD_SCHEMES
            or _glued(text) > MAX_MD_GLUED
            or sum(prefix.count(">") for prefix in _QUOTE_PREFIX.findall(text)) > MAX_MD_QUOTES):
        return True
    return "]:" in text and _links_size(_links_parser().parse(text)) > MAX_MD_BYTES


def _glued(text: str) -> int:
    return sum(len(_GLUE_MARK.findall(run)) * len(run) for run in text.split())


def _links_size(tokens) -> int:
    total = 0
    for t in tokens or ():
        if t.type in ("link_open", "image"):
            total += sum(len(t.attrGet(name) or "") for name in ("href", "src", "title"))
        total += _links_size(t.children)
    return total
