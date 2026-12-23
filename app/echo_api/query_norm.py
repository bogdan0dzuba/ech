"""Нормализация поискового запроса: одна для стратегии (сервер) и проверки статей (scripts/check_articles.py).

Issue #452, приемка схемы (замечание Д2): стратегия и CI статей должны одинаково решать, что два запроса это одна тема,
иначе стратегия скажет «новая», а CI заблокирует дубль, или наоборот. Правило решения 34 и CONTENT-QUALITY.md: основы
слов (Snowball, русский), без служебных, коммерческих («цена», «стоимость», «купить») и географических слов; сходство по
Жаккару. Списки и шаги совпадают с check_articles.py буква в букву; совпадение держит тест
app/tests/test_strategy.py, test_query_norm_matches_check_articles (он загружает check_articles.py и сравнивает
результат на наборе запросов).
После слияния PR #389 check_articles.py импортирует этот модуль вместо своей копии (Issue #452).

Ключ не зависит от анкеты клиента (регионы анкеты его не меняют): правка анкеты не теряет отклонения тем.
Зависимость: snowballstemmer (app/requirements.lock с хешем, та же версия, что в scripts/requirements-articles.txt).
"""
import re

import snowballstemmer

STOP_WORDS = set(
    "и в во на по с со к ко из от до для как что это под при о об за или ли не а но же у над про без через "
    "то так какой какие каких каким какую какого куда где когда зачем почему чем нужно можно надо ли".split()
)
COMMERCIAL_WORDS = ["цена", "цены", "цену", "стоимость", "сколько", "стоит", "купить", "заказать", "прайс", "тариф"]
GEO_WORDS = [
    "россия", "россии", "москва", "москве", "москвы", "санкт-петербург", "петербург", "петербурге", "спб", "казань",
    "казани", "новосибирск", "новосибирске", "екатеринбург", "екатеринбурге", "нижний", "новгород", "самара",
    "самаре", "омск", "омске", "челябинск", "челябинске", "ростов", "ростове", "уфа", "уфе", "красноярск",
    "красноярске", "воронеж", "воронеже", "пермь", "перми", "волгоград", "волгограде", "краснодар", "краснодаре",
    "саратов", "саратове", "тюмень", "тюмени", "тольятти", "ижевск", "ижевске", "барнаул", "барнауле", "иркутск",
    "иркутске", "хабаровск", "хабаровске", "владивосток", "владивостоке", "ярославль", "ярославле", "томск",
    "томске", "оренбург", "оренбурге", "кемерово", "рязань", "рязани", "тула", "туле", "калининград",
    "калининграде", "сочи", "ставрополь", "ставрополе", "подмосковье", "подмосковье", "минск", "минске", "алматы",
]
# обычные слова, основа которых совпала с городом или ценой: «шкаф купе» (купить), «рост волос» (Ростов), «чугунный
# казан» (Казань), «УФ печать» (Уфа), «выбрать СТО» (стоит), «ценные бумаги» (цена). Их не убираем: без них запрос о другом
KEEP_WORDS = frozenset(
    "купе рост роста росту ростом росте ростовая ростовой ростовое ростового ростовую ростовые ростовых казан казана "
    "казану казаном казане казаны казанов казанам казанами казанах сто уф ценный ценная ценное ценного ценной ценную "
    "ценные ценных ценным ценными".split()
)
SIMILARITY = 0.6  # [query] similarity_review в content/quality.toml

_stemmer = snowballstemmer.stemmer("russian")
_TOKEN = re.compile(r"[a-zа-я0-9]+(?:-[a-zа-я0-9]+)*")


def norm_text(s: str) -> str:
    return s.lower().replace("ё", "е")


def tokens(s: str) -> list:
    return _TOKEN.findall(norm_text(s))


def stems(words) -> list:
    return _stemmer.stemWords(list(words))


def _drop(commercial_extra=(), geo_extra=()) -> frozenset:
    drop = set(stems(norm_text(w) for w in COMMERCIAL_WORDS + list(commercial_extra)))
    drop |= set(stems(norm_text(w) for w in GEO_WORDS + list(geo_extra)))
    return frozenset(drop)


_DROP = _drop()


def significant(toks: list, stemmed: list, drop: frozenset) -> frozenset:
    """Основы без цены и географии. «Нижний» убирается только перед «Новгород»: «нижнее белье» не город."""
    out = set()
    for i, (token, stem) in enumerate(zip(toks, stemmed, strict=True)):
        city = stem != "нижн" or stemmed[i + 1:i + 2] == ["новгород"]
        if stem not in drop or token in KEEP_WORDS or not city:
            out.add(stem)
    return frozenset(out)


def query_stemset(query: str, commercial_extra=(), geo_extra=()) -> frozenset:
    """Набор основ значимых слов запроса (как check_articles.query_stemset)."""
    if not isinstance(query, str):
        return frozenset()
    drop = _DROP if not commercial_extra and not geo_extra else _drop(commercial_extra, geo_extra)
    toks = [t for t in tokens(query) if t not in STOP_WORDS]
    return significant(toks, stems(toks), drop)


def jaccard(a: frozenset, b: frozenset) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def key(query: str) -> str:
    """Ключ темы: отсортированные основы через пробел (до 200 знаков). Пустой: в запросе нет значимых слов."""
    return " ".join(sorted(query_stemset(query)))[:200]
