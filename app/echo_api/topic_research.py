"""Месячный разбор свежих чужих материалов: отметка темы и проверка на чужой заголовок (Issue #1772).

Сам разбор пишет помощник очереди в `ech-content` (`content/<slug>/research/<ГГГГ-ММ>.json`, docs/TOPIC-RESEARCH.md), на
сервер файл не доставляется. Тема, взятая из разбора, начинает поле `reason` отметкой `MARK`; по отметкам в наборе тем
месячный отчет говорит клиенту, сколько материалов посмотрели и какие темы добавили.

Модуль загружается и по пути файла (scripts/check_articles.py), поэтому из echo_api ничего не берет. Зависимость:
snowballstemmer (app/requirements.lock и scripts/requirements-articles.txt).
"""
import re

import snowballstemmer  # type: ignore[import-untyped]

MARK = re.compile(r"Разбор (20\d\d-(?:0[1-9]|1[0-2])) \((\d{1,2}) материал(?:а|ов)?, угол (\d)\): ")
MIN_WORDS = 5  # короче это обычный поисковый запрос («как выбрать окна»): совпадение ничего не значит
SAME_TITLE, SAME_TEXT = 0.8, 0.6  # доля слов чужого заголовка в нашей строке и нашей строки в нем

_stem = snowballstemmer.stemmer("russian").stemWords
_WORD = re.compile(r"[a-zа-я0-9]{3,}")


def mark(reason) -> tuple[str, int, int] | None:
    """(месяц разбора, сколько материалов посмотрели, номер угла) из поля reason темы; отметки нет: None."""
    m = MARK.match(reason) if isinstance(reason, str) else None
    return (m.group(1), int(m.group(2)), int(m.group(3))) if m else None


def _words(text: str) -> frozenset:
    return frozenset(_stem(_WORD.findall(text.lower().replace("ё", "е"))))


def copied(text: str, titles) -> bool:
    """Строка повторяет один из чужих заголовков: те же слова в любой форме и порядке."""
    ours = _words(text)
    for title in titles:
        theirs = _words(title)
        common = len(ours & theirs)
        if len(theirs) >= MIN_WORDS and common >= SAME_TITLE * len(theirs) and common >= SAME_TEXT * len(ours):
            return True
    return False


def summary(sets, month: str) -> dict | None:
    """Строка отчета за месяц «ГГГГ-ММ» по наборам тем, свежие первыми: {"materials": N, "topics": [запросы]}."""
    for topics in sets:
        found = [(m[1], t["query"]) for t in topics if (m := mark(t.get("reason"))) and m[0] == month]
        if found:
            return {"materials": found[0][0], "topics": [q for _, q in found]}
    return None
