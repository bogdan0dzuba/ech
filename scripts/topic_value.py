"""Чем тема ценнее того, что уже есть в поиске: источник ценности в поле asset (Issue #1827, docs/CONTENT-QUALITY.md, раздел 3).

Начало asset называет источник, дальше дословные слова брифа и что из них будет в статье:

    Данные компании: «замер занимает два рабочих дня»; таблица сроков от замера до установки
    Свой расчет: «доставка 1 500 руб за рейс»; во сколько обходится доставка кухни по частям
    Разбор случая: «перенесли кухню в комнату без вытяжки»; порядок решений и их причины
    Общая тема: чек-лист подготовки стены к замеру

Слова в кавычках должны стоять в брифе: придуманный источник набор не проходит. Общая тема своего источника не имеет, таких в
наборе не больше GENERAL_MAX. Тема без источника в начале asset проходит только в прежних планах. Сеть и модели не вызываются,
соседние модули не нужны: check_articles.py загружает файл по пути.
"""
import re

OWN = {
    "Данные компании": "Это сведения самой компании. Назови их в первой половине статьи и покажи, что из них следует для "
                       "читателя. Таблицу или список построй вокруг них.",
    "Свой расчет": "Это число компании. Покажи исходные данные, формулу словами и каждый шаг, чтобы читатель повторил расчет "
                   "со своими числами. Другие исходные числа прямо назови условными.",
    "Разбор случая": "Это случай из работы компании. Расскажи, что было, что решили и почему, что из этого взять читателю. "
                     "Результат, срок и подробности, которых нет в брифе, не добавляй.",
}
GENERAL = "Общая тема"
GENERAL_MAX = 5  # общих тем в наборе: остальные ждут сведений клиента (решение 34, «мало фактов: меньше статей»)
QUOTE_TOPICS = 3  # тем на одни и те же слова брифа: дальше это одна мысль под разными заголовками
MIN_WORDS = 3
REST_MIN = 10  # что будет в статье: короче не описание
FACTS = ("Цены", "Опыт компании", "Факты и ограничения")
NUMBERS_ONLY = ("Компания", "Услуги и товары")  # название услуги есть у всех, поэтому отсюда только строки с числом
# указание автору, а не сведения о компании
LIMIT = re.compile(r"\W*(?:не|ни|нельзя|никогда|запрещ\w+|только|использовать|разделять|указывать|упоминать|писать)\b", re.IGNORECASE)
LABEL = re.compile(r"(%s):\s*(.*)" % "|".join((*OWN, GENERAL)), re.IGNORECASE | re.DOTALL)
QUOTE = re.compile(r"«([^«»]+)»\W*(.*)", re.DOTALL)
FORM = "начните asset с источника: «%s: «слова брифа»; что будет в статье» или «%s: что будет в статье»" % (next(iter(OWN)), GENERAL)


def norm(text: str) -> str:
    """Сравнение без разметки, регистра, вида кавычек, тире и пробелов."""
    text = re.sub(r"[«»„“”\"'*_`]", "", text.lower().replace("ё", "е"))
    return re.sub(r"\s+", " ", re.sub(r"[–—]", "-", text)).strip().rstrip(".!?;:,")


def section(brief: str, *titles: str) -> list:
    """Строки разделов брифа (как check_articles.brief_section)."""
    found = (re.findall(r"(?ms)^##[ \t]+%s[ \t]*$(.*?)(?=^##[ \t]|\Z)" % re.escape(t), brief) for t in titles)
    return [line for parts in found for part in parts for line in part.splitlines() if line.strip()]


def split(asset: str) -> tuple[str | None, str, str]:
    """(источник, слова брифа, что будет в статье). Источника в начале нет: (None, "", asset)."""
    m = LABEL.fullmatch(asset.strip().replace("ё", "е"))
    if not m:
        return None, "", asset
    kind = next(k for k in (*OWN, GENERAL) if k.lower() == m.group(1).lower())
    q = QUOTE.fullmatch(m.group(2)) if kind in OWN else None
    return (kind, q.group(1).strip(), q.group(2).strip()) if q else (kind, "", m.group(2).strip())


def facts(brief: str) -> list:
    """Предложения брифа, которые бывают источником ценности, приведенные к виду для сравнения."""
    lines = [(x, False) for x in section(brief, *FACTS)] + [(re.sub(r"^\s*\d+[.)]", "", x), True) for x in section(brief, *NUMBERS_ONLY)]
    return [norm(s) for x, number in lines for s in re.split(r"(?<=[.!?])\s+(?=[«\"]?[A-ZА-Я])", x)
            if not LIMIT.match(s) and (not number or re.search(r"\b\d", s))]


def problems(assets: list, brief: str | None) -> list:
    """[(номер темы с нуля, текст)]: темы, которые в новый набор не берем. brief None: бриф уже сверен, считаем только пределы."""
    known = facts(brief) if brief is not None else []
    bad, used, general = [], [], 0
    for i, asset in enumerate(assets):
        kind, quote, rest = split(asset)
        key = norm(quote)
        if kind is None:
            why = "источник ценности не назван: " + FORM
        elif len(rest) < REST_MIN:
            why = "после источника не сказано, что будет в статье"
        elif kind == GENERAL:
            general += 1
            why = general > GENERAL_MAX and "общих тем больше %d: нужны сведения компании, а не еще один шаблон" % GENERAL_MAX
        elif len(key.split()) < MIN_WORDS:
            why = "нет слов брифа в кавычках «» (не меньше %d слов подряд)" % MIN_WORDS
        elif brief is not None and not any(key in x for x in known):
            why = ("слов в кавычках нет в разделах брифа %s; из разделов %s годятся только строки с числом"
                   % (", ".join("«%s»" % x for x in FACTS), ", ".join("«%s»" % x for x in NUMBERS_ONLY)))
        elif kind == "Свой расчет" and not re.search(r"\b\d", key):
            why = "расчету нужно число компании в словах брифа"
        elif sum(key in x or x in key for x in used) >= QUOTE_TOPICS:
            why = "на одни и те же слова брифа больше %d тем" % QUOTE_TOPICS
        else:
            why = None
            used.append(key)
        if why:
            bad.append((i, why))
    return bad


def counts(assets: list) -> dict:
    """{источник или «не назван»: число тем}."""
    out: dict = {}
    for asset in assets:
        name = split(asset)[0] or "не назван"
        out[name] = out.get(name, 0) + 1
    return out


def task(asset: str) -> str:
    """Абзац задания автору. У общей темы и у тем прежних планов пусто."""
    kind, quote, _ = split(asset)
    if kind not in OWN or not quote:
        return ""
    return "Чем статья ценнее остальных в поиске: %s «%s». %s\n" % (kind.lower(), quote, OWN[kind])


def missing(asset: str, text: str, stems) -> bool:
    """Источник назван, а в статье его не видно: нет числа из слов брифа или больше половины этих слов. stems: слова текста
    без окончаний и служебных слов."""
    kind, quote, _ = split(asset)
    if kind not in OWN or not quote:
        return False
    words = {s for s in stems(quote) if not s.isdigit()}
    return bool(numbers(quote) - numbers(text)) or 2 * len(words & set(stems(text))) < len(words)


def numbers(text: str) -> set:
    """Числа текста, «1 500» и «1500» одно число."""
    return set(re.findall(r"\b\d+", re.sub(r"(?<=\d)\s(?=\d{3}(?!\d))", "", text)))
