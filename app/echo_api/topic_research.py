"""Месячный разбор свежих чужих материалов: отметка темы и проверка на чужой заголовок (Issue #1772).

Сам разбор пишет помощник очереди в `ech-content` (`content/<slug>/research/<ГГГГ-ММ>.json`, docs/TOPIC-RESEARCH.md),
на сервер файл не доставляется. Тема, взятая из разбора, начинает поле `reason` отметкой `MARK`; по отметкам в наборе
тем месячный отчет говорит клиенту, сколько материалов посмотрели и какие темы добавили.

Модуль загружается и по пути файла (scripts/check_articles.py), поэтому из echo_api ничего не берет. Зависимость:
snowballstemmer (app/requirements.lock и scripts/requirements-articles.txt).
"""
import re

import snowballstemmer  # type: ignore[import-untyped]

# «Разбор 2027-01 (12 материалов, угол 3): », а если на вопрос указали записи замера ниши (docs/NICHE-REACH.md), еще и
# сколько каналов и во сколько раз: «Разбор 2027-01 (12 материалов, угол 3, каналов 2, до 7 раз больше обычного): ».
# Пишет отметку scripts/check_research.py (made)
MARK = re.compile(r"Разбор (20\d\d-(?:0[1-9]|1[0-2])) \((\d{1,2}) материал(?:а|ов)?, угол (\d{1,2})"
                  r"(?:, каналов ([1-9]\d?), до (\d{1,6}) раза? больше обычного)?\): ")
MIN_WORDS = 5  # короче это обычный поисковый запрос («как выбрать окна»): совпадение ничего не значит
MIN_REST = 3  # столько чужих слов сверх нашего запроса: сам запрос в заголовке стоит по правилам и чужим не бывает
SKIP = frozenset("как для что это эта этот или при чем где когда зачем почему сколько стоит его они если про без"
                 .split())
SAME_TITLE, SAME_TEXT = 0.8, 0.6  # доля слов чужого заголовка в нашей строке и нашей строки в нем

_stem = snowballstemmer.stemmer("russian").stemWords
_WORD = re.compile(r"[a-zа-я0-9]{3,}")


def mark(reason) -> tuple[str, int, int] | None:
    """(месяц разбора, сколько материалов посмотрели, номер угла) из поля reason темы; отметки нет: None."""
    m = MARK.match(reason) if isinstance(reason, str) else None
    return (m.group(1), int(m.group(2)), int(m.group(3))) if m else None


def reach(reason) -> tuple[int, int] | None:
    """(в скольких каналах, до скольких раз больше обычного набрали записи о том же); замер на тему не указал: None."""
    m = MARK.match(reason) if isinstance(reason, str) else None
    return (int(m.group(4)), int(m.group(5))) if m and m.group(4) else None


def _words(text: str) -> frozenset:
    return frozenset(_stem([w for w in _WORD.findall(text.lower().replace("ё", "е")) if w not in SKIP]))


def copied(text: str, titles, query: str = "") -> bool:
    """Строка повторяет один из чужих заголовков: те же слова в любой форме и порядке. query: запрос, под который
    написана строка, его слова не в счет."""
    asked = _words(query)
    ours = _words(text) - asked
    for title in titles:
        full = _words(title)
        theirs = full - asked
        common = len(ours & theirs)
        if len(full) < MIN_WORDS or len(theirs) < MIN_REST:
            continue
        if common >= SAME_TITLE * len(theirs) and common >= SAME_TEXT * len(ours):
            return True
    return False


def summary(sets, before) -> dict | None:
    """Строка месячного отчета: {"materials": N, "topics": [запросы]}. sets: темы наборов, загруженных в этом месяце,
    before: загруженных раньше; и те, и другие свежие первыми. Разбор, о котором уже говорил прошлый отчет (набор
    собрали заново после смены брифа), второй раз не называется."""
    said = {m[0] for topics in before for t in topics if (m := mark(t.get("reason")))}
    for topics in sets:
        found = [(m, t["query"]) for t in topics if (m := mark(t.get("reason"))) and m[0] not in said]
        if found:
            return {"materials": found[0][0][1], "topics": [q for _, q in found]}
    return None
