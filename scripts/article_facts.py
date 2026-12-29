"""Опоры утверждений статьи: что подтверждает каждую фразу о компании и о чужом сервисе (Issue #1122).

Автор до PR записывает опоры в таблицу <тема>.tsv, по строке на фразу, через табуляцию:

    цитата статьи <TAB> опора <TAB> цитата опоры <TAB> дата сверки

- опора `бриф`: цитата опоры дословно стоит в brief-public.md, дата «-»;
- опора `https://...`: страница справки, цитата опоры это найденные слова, дата ДД.ММ.ГГГГ;
- опора `совет`: предложение только говорит, что сделать или посмотреть; `название`: сервис лишь назван (пример, перечень,
  общее слово вроде «метрики»). О работе сервиса и о компании такое предложение ничего не утверждает. Цитата это предложение
  целиком, дальше «-».

Строка таблицы закрывает одно предложение.

    python3 -E -s article_facts.py --article <файл статьи> --brief <brief-public.md> --facts <тема>.tsv

Скрипт сверяет, что цитаты стоят в статье и в брифе, даты свежие, каждое предложение и строка таблицы с названием сервиса или
компании имеет опору, а каждый адрес из «Источников» что-то подтверждает. Что источник верен по смыслу, он не знает: это читает проверяющий. Код 0: последняя строка вывода
готова для описания PR, в ней только номера строк и адреса, без текста статьи и брифа. Код 1: замечания с кодами.
Сеть и модели не вызываются.
"""
import argparse
import datetime as dt
import re
import sys
from pathlib import Path

MAX_AGE_DAYS = 30  # статью пишут сейчас: опора сверяется при написании, а не берется из старых
MIN_WORDS = 3
# чужие сервисы, о которых статьи чаще всего ошибались; список неполный, поэтому остальное держит самопроверка автора
SERVICES = re.compile(
    r"яндекс|google|гугл|вебмастер|метрик[аеиу]\b|метрикой\b|search console|pagespeed|looker|bing\b|chatgpt|openai|gpt\b|gemini|"
    r"claude|perplexity|copilot|deepseek|gigachat|гигачат|алис[аеуы]\b|алисой\b|wordpress|вордпресс|тильд|tilda|битрикс|bitrix|amocrm|"
    r"telegram|телеграм|вконтакте|дзен|одноклассник|вордстат|schema\.org|2гис|авито|\bфнс\b|егрюл|егрип|госуслуг|роскомнадзор",
    re.IGNORECASE)
DATE = re.compile(r"(\d{2})\.(\d{2})\.(20\d{2})")
# только сам раздел источников, как в check_articles: «## Источники, которые можно проверить» это обычный раздел статьи
SOURCES = re.compile(r"^##\s+Источники\s*$")


PLAIN = {"совет", "название"}


def norm(text: str) -> str:
    """Сравнение без разметки, регистра, вида кавычек, тире и пробелов."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"[*_`]", "", text)
    text = re.sub(r"[«»„“”\"']", "\"", text)
    return re.sub(r"\s+", " ", re.sub(r"[–—]", "-", text)).strip().casefold().rstrip(".!?;:")


def company(brief: str) -> re.Pattern | None:
    """Название из первой строки раздела «Компания»: в кавычках, латиницей или словом перед тире, запятой и глаголом. Не нашлось: None,
    тогда опору требуют только сервисы. Регистр важен: «Лида» это компания, «лида» это заявка."""
    m = re.search(r"^##\s+Компания\s*\n+(.+)", brief, re.MULTILINE)
    head = m.group(1)[:80] if m else ""
    m = (re.search(r"[«\"]([A-ZА-Я][^»\"]{2,40})[»\"]", head)
         or re.match(r"\W*([A-Z][A-Za-z0-9.&]*(?: [A-Z][A-Za-z0-9.&]*)*)(?![\w-])", head)
         or re.match(r"\W*(?!Наш|Мы|Компани|Сервис|Студи|Это|Магазин|Агентств|Фабрик|Клиник|Завод|Фирм|Организац|Тестов)"
                     r"([А-Я][а-я-]{2,})(?=[\s*_]*[,:(—–-]|\s+[а-я]+(?:ет|ит|ют|ят)\b)", head))
    if not m:
        return None
    word = m.group(1)
    cyr = re.fullmatch(r"([А-Я][а-я-]+?)[аеиоуыьэюя]?", word)
    return re.compile(rf"\b{cyr.group(1)}[а-я]{{0,3}}\b" if cyr else rf"\b{re.escape(word)}")


def sentences(article: str) -> list:
    """[(номер строки файла, предложение)] описания и текста до «Источников»."""
    lines = article.splitlines()
    end = lines.index("---", 1) if lines[:1] == ["---"] and "---" in lines[1:] else -1
    out, code = [], False
    for n, line in enumerate(lines, 1):
        if n <= end + 1:
            m = re.match(r"description:\s*(.+)", line)
            if m:
                out.append((n, m.group(1)))
            continue
        if SOURCES.match(line):
            break
        if line.lstrip().startswith("```"):
            code = not code
            continue
        if code or not line.strip() or line.startswith("#") or re.fullmatch(r"[\s|:-]+", line):
            continue
        parts = [line] if line.lstrip().startswith("|") else re.split(r"(?<=[.!?])\s+(?=[«\"(*]*[A-ZА-Я])", line)
        out += [(n, p) for p in parts]
    return out


def clean_url(url: str) -> str:
    """Адрес без знаков препинания после него и без скобки разметки, которая его закрывает."""
    while url and (url[-1] in ".,;" or (url[-1] == ")" and url.count(")") > url.count("("))):
        url = url[:-1]
    return url


def source_urls(article: str) -> set:
    tail = re.split(r"^##\s+Источники[ \t]*$", article, maxsplit=1, flags=re.MULTILINE)
    return {clean_url(u) for u in re.findall(r"https://[^\s<>\]]+", tail[1])} if len(tail) == 2 else set()


def check(article: str, brief: str, facts: str, today: dt.date) -> tuple[list, list]:
    """(замечания, опоры). Опора: (номер строки статьи, текст для описания PR)."""
    bad, rows, covered, used = [], [], set(), set()
    text = [(n, s, norm(s)) for n, s in sentences(article)]
    brief_lines = [norm(x) for x in brief.splitlines()]
    listed = source_urls(article)
    for n, line in enumerate(facts.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        cells = [c.strip() for c in line.split("\t")]
        if len(cells) != 4:
            bad.append(f"bad_row: строка {n} таблицы, нужно 4 колонки через табуляцию")
            continue
        quote, kind, support, date = norm(cells[0]), cells[1], norm(cells[2]), cells[3]
        whole = [i for i, (_n, _s, x) in enumerate(text) if quote and quote == x]
        found = whole if kind in PLAIN else whole or [i for i, (_n, _s, x) in enumerate(text)
                                                      if len(quote.split()) >= MIN_WORDS and quote in x]
        if not found:
            bad.append(f"quote_missing: строка {n} таблицы, " + ("нужно предложение статьи целиком" if kind in PLAIN else
                       f"нет предложения статьи с такой цитатой (от {MIN_WORDS} слов или предложение целиком)"))
            continue
        at = next((i for i in found if i not in covered), found[0])  # одинаковые предложения закрываются по очереди
        if kind in PLAIN:
            shown = kind
        elif kind == "бриф":
            line_no = next((i for i, x in enumerate(brief_lines, 1) if support in x), None)
            if len(support.split()) < MIN_WORDS or line_no is None:
                bad.append(f"brief_missing: строка {n} таблицы, таких слов в брифе нет")
                continue
            shown = f"бриф, строка {line_no}"
        elif re.fullmatch(r"https://[^\s<>|]+", kind):
            m = DATE.fullmatch(date)
            try:
                day = dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1))) if m else None
            except ValueError:
                day = None
            if day is None or not dt.timedelta(-1) <= today - day <= dt.timedelta(MAX_AGE_DAYS):
                bad.append(f"bad_date: строка {n} таблицы, нужна дата сверки ДД.ММ.ГГГГ не старше {MAX_AGE_DAYS} дней")
                continue
            if len(support.split()) < MIN_WORDS:
                bad.append(f"no_support: строка {n} таблицы, нет слов справки, которые подтверждают фразу")
                continue
            url = clean_url(kind)
            used.add(url)
            shown = f"{url} ({date})" + ("" if url in listed else ", нет в «Источниках»")
        else:
            bad.append(f"bad_support: строка {n} таблицы, опора это «бриф», «совет», «название» или https-адрес")
            continue
        covered.add(at)
        rows.append((text[at][0], shown))
    brand = company(brief)
    for i, (n, s, _x) in enumerate(text):
        if i not in covered and (SERVICES.search(s) or (brand and brand.search(s))):
            bad.append(f"uncovered: строка {n} статьи, предложение о сервисе или компании без опоры")
    bad += [f"source_unused: {url} есть в «Источниках», а какую фразу подтверждает, не показано" for url in sorted(listed - used)]
    return bad, sorted(rows)


def summary(rows: list) -> str:
    """Строка для описания PR: опоры по номерам строк, советы и названия одним списком."""
    parts = [f"{n}: {shown}" for n, shown in dict.fromkeys(rows) if shown not in PLAIN]
    if plain := sorted({n for n, shown in rows if shown in PLAIN}):
        parts.append("без утверждений (совет, название): " + ", ".join(map(str, plain)))
    return "Опоры (строка статьи: источник). " + ("; ".join(parts) or "утверждений о сервисах и компании нет") + "."


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for name in ("--article", "--brief", "--facts"):
        ap.add_argument(name, type=Path, required=True)
    a = ap.parse_args(argv)
    today = (dt.datetime.now(dt.UTC) + dt.timedelta(hours=3)).date()
    article, brief, facts = (p.read_text(encoding="utf-8") for p in (a.article, a.brief, a.facts))
    bad, rows = check(article, brief, facts, today)
    if company(brief) is None:
        print("Название компании в брифе не распознано: предложения о ней найдите и добавьте в таблицу сами")
    print("\n".join(bad) if bad else summary(rows))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
