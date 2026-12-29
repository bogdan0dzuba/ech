"""Второй слой защиты общих фраз перед отправкой автору тем (решение 1853).

Катя 29.12.2026: передавать с масками и добавить еще слой, чтобы наружу не ушли ни данные клиента, ни ссылки и домены.
Первый слой (query_mask) пропускает только слова из анкеты и списка обычных слов. Этот не верит ему на слово и смотрит
на готовую фразу целиком:
- только русские слова и короткий список сокращений: ссылке, почте, домену, цифре и нику в ней нечем стоять;
- нет слов, которыми адрес диктуют («точка ру», «собака»), и двух чисел словами подряд («восемь девятьсот»);
- нет названия, домена и slug НИ ОДНОГО клиента сервиса, а не только того, чьи это запросы: слитно, раздельно, в любой
  форме слова и латиницей; название, записанное русскими словами, еще и со служебными словами между частями и без них,
  а до TURNED слов и в другом порядке;
- нет персональных данных при повторном поиске и нет слова, которое словарь считает именем, местом или маркой
  либо не знает.
Сомнение решается отказом: фраза отбрасывается целиком. Третий слой стоит на раннере перед записью в репозиторий
(scripts/content_input_apply.py, phrases_clean) и от кода сервера не зависит.

Пределы: название или домен из одного обычного слова («Магазин», `magazin`) не ищется, оно никого не называет; одно
слово из названия в несколько слов чужого клиента проходит («добрый» при «Добрый доктор»), своего ловит первый слой;
название, разбитое значимым словом, тоже проходит («мир красивых дверей» при «Мир дверей»); в домене и slug служебные
слова ищутся только на своих местах, а латиница, которую можно прочесть двояко (`detskiy` как «децкий»), не всегда;
марку, которую словарь знает как обычное слово, отличить нельзя.
"""
import re
from collections.abc import Iterable
from functools import lru_cache
from itertools import pairwise, permutations

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import client_slug, query_mask, query_norm
from echo_api.models import Client, Site
from echo_api.webmaster_queries import looks_personal

MAX_WORDS = 6
MAX_CHARS = 100  # как phrases_clean на раннере: там длинная фраза оставила бы пустым весь файл
TURNED = 4  # названия до стольких слов ищутся в любом порядке
NUMBERS = frozenset("ноль нуль тысяча миллион миллиард".split())  # числа, которые словарь считает существительными
SMALL = query_norm.STOP_WORDS | frozenset("между перед после около возле среди вокруг внутри".split())  # не в счет
LATIN = frozenset("api cms crm erp it seo smm".split())
SPELLED = frozenset("ру рф ком орг инфо точка тчк собака слеш слэш дефис хттп ввв".split())
SHAPE = re.compile(r"(?:[а-я]+|%s)(?:[ -](?:[а-я]+|%s))*" % (("|".join(sorted(LATIN)),) * 2))
TECHNICAL = frozenset("www blog shop site store app lk online".split())  # имена служб в домене: никого не называют
LEGAL = frozenset("ип ооо оао зао пао ао нко ано гк тд".split())
MIN_NAME = 4  # короче: совпадет с кусками обычных слов


def _labels(address: str | None) -> list[str]:
    """Части домена без зоны: `https://www.dom-edy.ru/x` и `https:dom-edy.ru:443` дают `dom-edy`."""
    text = (address or "").strip().lower()
    if "//" in text:
        text = text.split("//", 1)[1]
    elif ":" in text:
        text = text.split(":")[1]
    host = re.split(r"[/:?#]", text)[0]
    try:
        host = host.encode("idna").decode("idna")
    except UnicodeError:
        pass  # такое имя сравниваем как написано
    return [x for x in host.split(".")[:-1] if x not in TECHNICAL]


def names(db: Session) -> frozenset[str]:
    """Как называют всех клиентов сервиса, грубой записью звуков (query_mask.skeleton)."""
    out = set()
    called = select(Client.name, Client.slug, Site.url, Site.webmaster_host_id)
    for name, slug, url, host in db.execute(called.outerjoin(Site, Site.client_id == Client.id)):
        words = [w for w in re.findall(r"[^\W\d_]+", query_norm.norm_text(name or "")) if w not in LEGAL]
        if client_slug.RANDOM_RE.fullmatch(slug):  # случайное имя папки никого не называет
            slug = ""
        content = _content(words)
        parts = [words, content] if 1 < len(content) < len(words) else [words]
        orders = [x for part in parts for x in (permutations(part) if len(part) <= TURNED else [part])]
        for text in (*map("".join, orders), slug, *_labels(url), *_labels(host)):
            letters = re.sub(r"[^а-яa-z]", "", query_norm.norm_text(text or ""))
            if len(letters) >= MIN_NAME and not query_mask.ordinary(letters):
                out |= {query_mask.skeleton(x) for x in query_mask.readings(letters)}
    return frozenset(x for x in out if len(x) >= MIN_NAME - 1) - query_mask.ordinary_sounds()


def _content(words: list[str]) -> list[str]:
    return [w for w in words if w not in SMALL]


@lru_cache(maxsize=2)
def _starts(known: frozenset[str]) -> frozenset[str]:
    return frozenset(name[:n] for name in known for n in range(len(name) + 1))


def _called(words: list[str], known: frozenset[str]) -> bool:
    """Слова подряд, каждое в любой форме, вместе звучат как чье-то название."""
    starts = _starts(known)
    for i in range(len(words)):
        heads = {""}
        for n, word in enumerate(words[i:], i + 1):
            # на стыке звуки сливаются, как в самом названии: «вкус» и «сыров» это `vkusirov`
            said = {query_mask._join(head + x) for head in heads for x in query_mask.spoken(word)}
            if said & known or query_mask.skeleton("".join(words[i:n])) in known:
                return True
            heads = {x for x in said if x in starts or (x[-1] == "i" and x[:-1] in starts)}  # «и» уйдет перед гласной
    return False


def _number(word: str) -> bool:
    return query_mask.numeral(word) or bool(query_mask.look(word).lemmas & NUMBERS)


def _plain(word: str) -> bool:
    """Обычное слово языка, а не имя, фамилия, место, марка или незнакомое слово."""
    return word in LATIN or query_mask.ordinary(word) or query_mask.look(word).known


def clean(phrase: str, known: frozenset[str]) -> bool:
    words = re.split(r"[ -]", phrase)
    return bool(SHAPE.fullmatch(phrase)) and len(words) <= MAX_WORDS and len(phrase) <= MAX_CHARS \
        and not SPELLED & set(words) \
        and not any(_number(a) and _number(b) for a, b in pairwise(words)) \
        and all(map(_plain, words)) and not looks_personal(phrase) \
        and not _called(words, known) and not _called(_content(words), known)


def through(db: Session, phrases: Iterable[str]) -> list[str]:
    """Фразы, прошедшие оба слоя. Меньше MIN_PHRASES: пусто, как у первого слоя."""
    known = names(db)
    left = [p for p in phrases if clean(p, known)]
    return left if len(left) >= query_mask.MIN_PHRASES else []
