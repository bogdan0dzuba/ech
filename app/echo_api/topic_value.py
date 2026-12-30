"""Чем тема ценнее того, что уже есть в поиске: источник ценности в поле asset (Issue #1827,
docs/CONTENT-QUALITY.md, раздел 3).

Начало asset называет источник, дальше дословные слова брифа и что из них будет в статье:

    Данные компании: «замер занимает два рабочих дня»; таблица сроков от замера до установки
    Свой расчет: «доставка 1 500 руб за рейс»; во сколько обходится доставка кухни по частям
    Разбор случая: «перенесли кухню в комнату без вытяжки»; порядок решений и их причины
    Общая тема: чек-лист подготовки стены к замеру

Слова в кавычках должны стоять в брифе: придуманный источник набор не проходит. Общая тема своего источника не имеет,
таких в наборе не больше GENERAL_MAX. Тема без источника в начале asset проходит только в прежних планах. Сеть и
модели не вызываются, соседние модули не нужны: check_articles.py загружает файл по пути. Скрипты берут правило отсюда
же (scripts/topic_value.py), сервер по нему считает, на сколько тем хватит фактов клиента (facts_need.py).
"""
import re

OWN = {
    "Данные компании": "Это сведения самой компании. Назови их в первой половине статьи и покажи, что из них "
                       "следует для читателя. Таблицу или список построй вокруг них.",
    "Свой расчет": "Это число компании. Покажи исходные данные, формулу словами и каждый шаг, чтобы читатель "
                   "повторил расчет со своими числами. Другие исходные числа прямо назови условными.",
    "Разбор случая": "Это случай из работы компании. Расскажи о нем только то, что сказано в брифе, и что из "
                     "этого взять читателю. Результат, срок, причины и подробности, которых нет в брифе, не добавляй: "
                     "сказано мало, значит, и случай короткий.",
}
GENERAL = "Общая тема"
GENERAL_MAX = 5  # общих тем в наборе: остальные ждут сведений клиента (решение 34, «мало фактов: меньше статей»)
QUOTE_TOPICS = 3  # тем на одно предложение брифа: дальше это одна мысль под разными заголовками
MIN_WORDS = 3
REST_MIN = 10  # что будет в статье: короче не описание
FACTS = ("Цены", "Опыт компании", "Факты и ограничения")
NUMBERS_ONLY = ("Компания", "Услуги и товары")  # название услуги есть у всех, поэтому отсюда только строки с числом
# указание автору текстов, а не сведения о компании: «Не обещать скидку», «Мы не обещаем», «Без обещаний сроков»
LIMIT = re.compile(r"\W*(?:\d+[.)]\s*)?(?:(?:использовать|разделять|указывать|упоминать|писать|"
                   r"избегать|нельзя|запрещ\w+)\b|не\s+\w+(?:ть|ти|чь)(?:ся)?\b)"
                   r"|.*\b(?:не|без|нельзя|никогда|ни)\s+(?:\w+\s+)?(?:обещ|гарантир|"
                   r"указыв|публик|придум|раскрыв|припис)\w*",
                   re.IGNORECASE)
# случай это то, что сделали
DONE = re.compile(r"\b(?!(?:если|или|стол|пол|угол|зал)\b)\w{3,}(?:л|ла|ло|ли)(?:сь|ся)?\b")
LABEL = re.compile(r"(%s):\s*(.*)" % "|".join((*OWN, GENERAL)), re.IGNORECASE | re.DOTALL)
FORM = "начните asset с источника: «%s: «слова брифа»; что будет в статье» или «%s: что будет в статье»" % (
    next(iter(OWN)), GENERAL)


def norm(text: str) -> str:
    """Слова текста через пробел: без разметки, регистра, знаков и окраски чисел («1 500» и «1500» одно число)."""
    return " ".join(re.findall(r"\w+(?:[.,]\d+)*", joined(text.lower().replace("ё", "е"))))


def joined(text: str) -> str:
    """Разряды числа вместе; «в 2019 300 заказов» остается двумя числами."""
    return re.sub(r"(?<![\d.,])\d{1,3}(?:\s\d{3})+(?!\d)", lambda m: re.sub(r"\s", "", m.group()), text)


def section(brief: str, *titles: str) -> list:
    """Строки разделов брифа (как check_articles.brief_section)."""
    found = (re.findall(r"(?ms)^##[ \t]+%s[ \t]*$(.*?)(?=^##[ \t]|\Z)" % re.escape(t), brief) for t in titles)
    return [line for parts in found for part in parts for line in part.splitlines() if line.strip()]


def split(asset: str) -> tuple[str | None, str, str]:
    """(источник, слова брифа, что будет в статье). Источника в начале нет: (None, "", asset)."""
    m = LABEL.fullmatch(asset.strip().replace("ё", "е"))
    if not m:
        return None, "", asset
    kind, rest = next(k for k in (*OWN, GENERAL) if k.lower() == m.group(1).lower()), m.group(2).strip()
    if kind in OWN and rest.startswith("«"):
        depth = 0
        for i, ch in enumerate(rest):  # в словах брифа бывают свои кавычки: «поставили «Бриз» с фильтром»
            depth += (ch == "«") - (ch == "»")
            if depth == 0:
                return kind, rest[1:i].strip(), rest[i + 1:].strip(" ;:,.—–-")
    return kind, "", rest


def facts(brief: str) -> list:
    """[(предложение брифа, сведение в нем)] в виде для сравнения. Они разные у вопроса с ответом: «Сколько длится
    монтаж? Обычно 2 дня» это одно предложение, а сведение в нем только ответ, вопрос задают всем."""
    brief = brief.replace("\r\n", "\n")
    lines = [(x, False) for x in section(brief, *FACTS)]
    lines += [(re.sub(r"^\s*\d+[.)]", "", x), True) for x in section(brief, *NUMBERS_ONLY)]
    parts = [(s, number) for x, number in lines
             for s in re.split(r"(?<=[.!])(?<!\bг\.)(?<!\bул\.)\s+(?=[«\"]?[A-ZА-Я])", x)]
    pairs = [(s, s.rsplit("?", 1)[-1], number) for s, number in parts]
    return [(norm(s), norm(x)) for s, x, number in pairs
            if norm(x) and not LIMIT.match(x) and (not number or re.search(r"\b\d", x))]


def _confirmed(words: str, key: str, known: list) -> frozenset:
    """Номера сведений брифа, которые подтверждают слова темы. Целые слова: «1 500 руб» не подтверждается строкой «11
    500 руб»; сверяем и вопрос, он тоже уходит автору. От ответа нужны три слова подряд или он весь: «Да,
    бесплатно»."""
    return frozenset(n for n, (x, fact) in enumerate(known) if f" {words} " in f" {x} " and f" {key} " in f" {fact} "
                     and (key == fact or len(key.split()) >= MIN_WORDS))


def usable(brief: str) -> list:
    """[(предложение, сведение)]: разные сведения брифа, каждое держит до QUOTE_TOPICS тем набора. Повтор и часть
    другого предложения своих тем не добавляют: problems считает их одним. Короче MIN_WORDS слов процитировать
    нельзя."""
    known = facts(brief)
    whole = {_confirmed(x, fact, known): (x, fact) for x, fact in known if len(x.split()) >= MIN_WORDS}
    return [pair for lines, pair in whole.items() if not any(other < lines for other in whole)]


def capacity(brief: str) -> int:
    """Сколько тем пройдет problems в одном наборе по этому брифу."""
    return len(usable(brief)) * QUOTE_TOPICS + GENERAL_MAX


def problems(assets: list, brief: str) -> list:
    """[(номер темы с нуля, текст)]: темы, которые в новый набор не берем."""
    known = facts(brief)
    bad: list = []
    used: list = []
    general = 0
    for i, asset in enumerate(assets):
        kind, quote, rest = split(asset)
        words, key = norm(quote), norm(quote.rsplit("?", 1)[-1])
        lines = _confirmed(words, key, known)
        if kind is None:
            why = "источник ценности не назван: " + FORM
        elif len(rest) < REST_MIN:
            why = "после источника не сказано, что будет в статье"
        elif kind == GENERAL:
            general += 1
            why = "" if general <= GENERAL_MAX else (
                "общих тем больше %d: нужны сведения компании, а не еще один шаблон" % GENERAL_MAX)
        elif len(words.split()) < MIN_WORDS:
            why = "нет слов брифа в кавычках «» (не меньше %d слов подряд)" % MIN_WORDS
        elif not lines:
            why = ("слов в кавычках нет в разделах брифа %s; из разделов %s годятся только строки с числом"
                   % (", ".join("«%s»" % x for x in FACTS), ", ".join("«%s»" % x for x in NUMBERS_ONLY)))
        elif kind == "Свой расчет" and not re.search(r"\b\d", key):
            why = "расчету нужно число компании в словах брифа"
        elif kind == "Разбор случая" and not DONE.search(key):
            why = "в словах брифа не сказано, что сделали: это «Данные компании», а не случай"
        elif sum(bool(lines & seen) for seen in used) >= QUOTE_TOPICS:
            why = "на одно и то же предложение брифа больше %d тем" % QUOTE_TOPICS
        else:
            why = ""
            used.append(lines)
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
    """Источник назван, а в статье его не видно: нет числа из слов брифа или больше половины этих слов. stems: слова
    текста без окончаний и служебных слов."""
    kind, quote, _ = split(asset)
    if kind not in OWN or not quote:
        return False
    words = {s for s in stems(quote) if not s.isdigit()}
    return bool(numbers(quote) - numbers(text)) or 2 * len(words & set(stems(text))) < len(words)


def numbers(text: str) -> set:
    return set(re.findall(r"\b\d+", joined(text)))
