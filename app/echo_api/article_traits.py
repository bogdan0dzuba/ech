"""Какие статьи лучше работают у этого клиента: признаки статьи и их сравнение (Issue #2070, docs/STRATEGY.md, раздел
5).

Наблюдение по вышедшим статьям, а не опыт: статьи с признаком сравниваются с остальными статьями того же клиента,
вышедшими в том же месяце. Единица счета статья, а не визит: тысяча визитов на одну статью это одна удачная статья.
Удачная: людей из поиска на ней больше, чем на средней (медианной) статье ее месяца. Пока людей приводит меньше половины
статей, это и есть «есть люди из поиска»; когда они есть почти у всех, такая доля уже ничего не различает.

Вывод дает точный тест Фишера, сложенный по месяцам: возраст и сезон у сравниваемых статей общие, а размеры групп любые.
Признаков много, поэтому порог общий на все (поправка Холма). Вывод пересчитывается раз в месяц, а не в неделю: чем чаще
смотришь на одни и те же статьи, тем вернее случай однажды сойдет за вывод. Дальше сервера уходит только слово «чаще»
или «реже».

Здесь нет базы и сети: по тем же правилам признаки тем и строку MARK читают scripts (check_topic_set.py,
generate_articles.py)."""
import re
from collections import defaultdict
from collections.abc import Iterable
from math import comb
from typing import NamedTuple

MIN_ARTICLES = 10  # статей с признаком и столько же без него: на меньшем числе вывод держится на одной-двух статьях
# вероятность хоть одного ложного вывода за пересчет, если статьи клиента одинаковы. За год пересчетов двенадцать, и
# ложный вывод увидит не больше одного клиента из десяти (опыт на случайных статьях, test_article_traits.py)
WRONG = 0.015
MARK = "# article_traits="  # строка в начале site-pages.tsv: «чаще: цена в заголовке; реже: намерение обучение»
MORE, LESS = "more", "less"
WORDS = {MORE: "чаще", LESS: "реже"}


class Trait(NamedTuple):
    author: str  # имя признака в строке MARK, без запятых и точек с запятой
    client: str  # «У вас лучше работают ...»


TRAITS = {
    "price": Trait("цена в заголовке", "статьи с ценами"),
    "question": Trait("вопрос в заголовке", "статьи с вопросом в заголовке"),
    "number": Trait("число в заголовке", "статьи с числом в заголовке"),
    "learn": Trait("намерение обучение", "статьи, которые учат"),
    "compare": Trait("намерение сравнение", "статьи, которые помогают выбрать"),
    "buy": Trait("намерение покупка", "статьи для тех, кто готов купить"),
    "company": Trait("источник Данные компании", "статьи на сведениях вашей компании"),
    "calc": Trait("источник Свой расчет", "статьи с расчетом"),
    "case": Trait("источник Разбор случая", "разборы случаев из вашей работы"),
    "general": Trait("источник Общая тема", "статьи на общие темы"),
    "industry": Trait("страница отрасли", "страницы для отдельных отраслей"),
}
TITLE = ("price", "question", "number")  # выбирает автор статьи; остальное задает тема
INTENTS = {"обучение": "learn", "сравнение": "compare", "покупка": "buy"}  # «навигация» в план почти не попадает
SOURCES = {"данные компании": "company", "свой расчет": "calc", "разбор случая": "case",
           "общая тема": "general"}  # начало asset, как в scripts/topic_value.py

_PRICE = re.compile(r"\bцен(?:а|ы|у|е|ой|ам|ами|ах)?\b|\bстоимост|\bрасцен|\bпрайс|\bтариф"
                    r"|\bсколько (?:\w+ ){0,2}(?:сто(?:ит|ят|ить|ил[аои]?)\b|обойд)"
                    r"|\bруб(?:л(?:ь|я|ю|е|ем|ей|и|ям|ями|ях))?\b|₽")
_QUESTION = re.compile(r"\?|^(?:(?:а|в|во|на|с|со|до|для|от|из|за|о|об|к|по|у|и|при|через) )?(?:как|что|чем|чего|чему"
                       r"|кто|кого|кому|где|куда|откуда|когда|зачем|почему|сколько|насколько|каков\w?|како[йемг]\w*"
                       r"|каки[ехм]\w*|какая|какую)\b(?!-)"
                       r"|^(?:а )?\w+ ли\b")
# число само по себе: «7 ошибок», «топ-10», «5 000 рублей». Год это свежесть, а число внутри названия («1С», «B2B»,
# «44-ФЗ») ничего не считает
_YEAR = re.compile(r"\b(?:19|20)\d\d\b(?! ?(?:руб|₽))")
_NUMBER = re.compile(r"(?<![\w.,/-])(?:топ-)?\d[\d.,]*(?:-\d+| \d{3})*(?![\w-]|[.,/]\w)")


def of(title: str, intent: str | None = None, asset: str | None = None, segment: str | None = None) -> dict:
    """{признак: да, нет или None, если не знаем}. title: заголовок статьи, а у темы, где статьи еще нет, ее запрос."""
    text = " ".join((title or "").lower().replace("ё", "е").split())
    source = SOURCES.get((asset or "").partition(":")[0].strip().lower().replace("ё", "е"))
    return {"price": bool(_PRICE.search(text)), "question": bool(_QUESTION.search(text)),
            "number": bool(_NUMBER.search(_YEAR.sub("", text))),
            **{key: None if intent is None else intent == name for name, key in INTENTS.items()},
            **{key: None if source is None else key == source for key in SOURCES.values()},
            "industry": bool(segment)}


def exact(tables: Iterable[tuple[int, int, int, int]]) -> tuple[float, bool, float]:
    """(вероятность такого же или более редкого расклада у одинаковых статей, удачных с признаком больше ожидаемого,
    вероятность самого редкого расклада при тех же размерах: если и она велика, вывода не дал бы никакой ответ).
    tables: по месяцу (всего статей, удачных, с признаком, удачных с признаком). Один месяц и равные группы дают
    page_trials.fisher. Веса целые: сравнение раскладов точное."""
    ways, total, seen, expected = {0: 1}, 1, 0, 0.0
    for n, good, marked, both in tables:
        joined: dict[int, int] = defaultdict(int)
        for i in range(max(0, good + marked - n), min(good, marked) + 1):
            weight = comb(good, i) * comb(n - good, marked - i)
            for k, w in ways.items():
                joined[k + i] += w * weight
        ways, total, seen, expected = joined, total * comb(n, marked), seen + both, expected + good * marked / n
    return sum(w for w in ways.values() if w <= ways[seen]) / total, seen > expected, min(ways.values()) / total


def compare(articles: Iterable[tuple]) -> dict | None:
    """{"more": [признаки], "less": [...]} по статьям [(месяц выхода, визиты из поиска, признаки из of)]. Признак, по
    которому вывода нет, не назван: данных мало или разница похожа на случай. None: ни один признак сравнить нельзя,
    статей с ним или без него мало либо удачных так мало, что вывода не дал бы никакой расклад."""
    months = defaultdict(list)
    for month, visits, traits in articles:
        months[month].append((visits, traits))
    found = []
    for key in TRAITS:
        tables = []
        for rows in months.values():
            known = [(visits, traits[key]) for visits, traits in rows if traits[key] is not None]
            middle = sorted(v for v, _has in known)[(len(known) - 1) // 2] if known else 0
            tables.append((len(known), sum(v > middle for v, _has in known), sum(has for _v, has in known),
                           sum(has and v > middle for v, has in known)))
        marked = sum(t[2] for t in tables)
        if marked >= MIN_ARTICLES and sum(t[0] for t in tables) - marked >= MIN_ARTICLES:
            found.append((*exact(t for t in tables if t[0]), key))
    if all(least > WRONG for _chance, _better, least, _key in found):
        return None
    out: dict[str, list] = {MORE: [], LESS: []}
    # Холм: чем реже расклад, тем раньше
    for i, (chance, better, _least, key) in enumerate(sorted(found, key=lambda f: f[0])):
        if chance > WRONG / (len(found) - i):
            break
        out[MORE if better else LESS].append(key)
    return {word: sorted(keys, key=list(TRAITS).index) for word, keys in out.items()}


def mark(works: dict) -> str:
    """Строка MARK для автора или пусто: только слова, чисел в ней нет."""
    said = ["%s: %s" % (WORDS[word], ", ".join(TRAITS[key].author for key in works[word]))
            for word in (MORE, LESS) if works.get(word)]
    return MARK + "; ".join(said) + "\n" if said else ""


def told(works: dict) -> dict:
    """works с именами признаков для клиента вместо ключей."""
    return works | {word: [TRAITS[key].client for key in works[word]] for word in (MORE, LESS)}


def read(text: str) -> dict:
    """Обратное к mark по тексту site-pages.tsv. Незнакомое имя (сервер новее правил автора) пропускается."""
    line = next((x[len(MARK):] for x in text.splitlines() if x.startswith(MARK)), "")
    said = dict(part.strip().partition(": ")[::2] for part in line.split(";"))
    names = {trait.author: key for key, trait in TRAITS.items()}
    return {word: [names[n] for n in said.get(WORDS[word], "").split(", ") if n in names] for word in (MORE, LESS)}
