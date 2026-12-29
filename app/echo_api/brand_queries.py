"""Есть ли в запросе название компании (Issue #2055, docs/SEARCH-SPLIT.md). Правило для Яндекса: он запросы не делит.

Как называют клиента: название проекта, домены сайта, название в кавычках после «ООО» или «компания» из анкеты. Запрос
про компанию, если в нем есть такое название: слитно, раздельно, в любой форме слова, русскими буквами или латиницей,
с одной ошибкой в длинном названии. Город, услуга и обычные слова сами по себе компанию не называют, поэтому «Окна
Казань» отделить нельзя: правила нет, и числа нет.

Пределы: название из одного словарного слова («Улыбка») узнается, только когда рядом лишь слова услуги, места или
обычные («улыбка стоматология», но не «голливудская улыбка»); одно слово из словарного названия («добрый» при «Добрый
доктор») и ошибка в коротком названии не узнаются. Текст запроса отсюда никуда не уходит.
"""
import re
from collections.abc import Iterable
from itertools import permutations, product

from echo_api import phrases_gate, query_norm
from echo_api.query_mask import _join, _morph, look, ordinary, ordinary_sounds, readings, skeleton, spoken

MIN_ALONE = 4  # букв в слове, которое называет компанию само
MIN_SOUNDS = 3
MAX_NAME = 6  # слов в названии
MIN_TYPO = 6  # звуков в названии, где допускаем одну ошибку
_WORD = re.compile(r"[^\W\d_]+")
_GEO = frozenset(query_norm.stems(query_norm.norm_text(w) for w in query_norm.GEO_WORDS))
_COMMON = phrases_gate.LATIN | phrases_gate.LEGAL | phrases_gate.TECHNICAL | frozenset(
    "ai pro group company studio ru com net org рф ру ком компания фирма группа официальный сайт".split())
_CALLED = re.compile(r"\b(?:ООО|ОАО|ЗАО|ПАО|АО|ИП|АНО|[Кк]омпани[яиюей]+)\s*[«\"“„]([^«»\"“”„\n]{2,80})[»\"”“]")


def _words(text: str | None) -> list[str]:
    return _WORD.findall(query_norm.norm_text(text or ""))


def _near(a: str, b: str) -> bool:
    """Записи отличаются не больше чем одной правкой: лишний, пропущенный, другой знак или два соседних местами."""
    if abs(len(a) - len(b)) > 1:
        return False
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    x, y = a[i:], b[i:]
    return x[1:] == y[1:] or x[1:] == y or x == y[1:] or (x[:2] == y[:2][::-1] and x[2:] == y[2:])


def _said(name: str) -> set[str]:
    """Прочтения названия; «ch» еще и как в `echo`."""
    forms = {name, name.replace("ch", "h"), name.replace("ch", "k")}
    return {skeleton(x) for form in forms for x in readings(form)} - {""}


def _base(word: str) -> frozenset[str]:
    """Начальные формы слова названия. Написано начальной формой («Лида»): другие разборы («лид») не в счет."""
    lemmas = look(word).lemmas
    return frozenset((word,)) if word in lemmas else lemmas


def _surname(word: str) -> frozenset[str]:
    return frozenset(query_norm.norm_text(p.normal_form) for p in _morph().parse(word) if "Surn" in p.tag)


def _joined(words: list[str], known: frozenset[str]) -> bool:
    """Все эти слова вместе, каждое в любой форме, звучат как название."""
    if skeleton("".join(words)) in known:
        return True
    heads = {""}
    for word in words:
        heads = {_join(head + x) for head in heads for x in spoken(word)}
        heads = {h for h in heads if any(name.startswith(h.rstrip("i")) for name in known)}
    return bool(heads & known)


class Brand:
    """Как называют одного клиента. Пусто (bool): по запросам его не отличить."""

    def __init__(self, title: str | None, addresses: Iterable[str | None] = (), brief: dict | None = None):
        brief = brief or {}
        text = " ".join(str(brief.get(k) or "") for k in ("services", "topic", "regions"))
        self.service = frozenset(x for w in _words(text) if w not in query_norm.STOP_WORDS for x in look(w).lemmas)
        self.sounds = ordinary_sounds() | {s for x in self.service for s in spoken(x)} \
            | {skeleton(w) for w in (*query_norm.GEO_WORDS, *_COMMON)}
        self.names: set[str] = set()  # названия целиком грубой записью звуков
        self.alone: set[str] = set()  # слово названия, которого нет в словаре: называет компанию само («соколов»)
        self.lemmas: set[str] = set()  # как это слово и название из одного слова пишутся в начальной форме
        address = title and " " not in title.strip() and "." in title  # проект назван адресом сайта
        for text in ([] if address else [title], _CALLED.findall(str(brief.get("company") or ""))):
            for name in text:
                self._add(_words(name), alone=True)
        for site in (*addresses, title if address else None):
            for label in phrases_gate._labels(site):
                self._add(_words(label), alone=False)

    def _plain(self, word: str) -> bool:
        """Слово услуги, места или обычное: компанию не называет."""
        if word in _COMMON or word in query_norm.STOP_WORDS or ordinary(word) or look(word).lemmas & self.service \
                or query_norm.stems([word])[0] in _GEO:
            return True
        return re.fullmatch("[a-z]+", word) is not None and any(self._made(x) for x in _said(word))

    def _made(self, sound: str) -> bool:
        """Слитная латиница целиком из обычных слов и слов услуг: `oknakazan`."""
        ends = {0}
        for i in range(len(sound)):
            if i in ends:
                ends |= {j for j in range(i + 3, len(sound) + 1) if sound[i:j] in self.sounds}
        return len(sound) in ends

    def _add(self, words: list[str], *, alone: bool) -> None:
        words = [w for w in words if w not in phrases_gate.LEGAL]
        own = [w for w in words if not self._plain(w) and not look(w).from_place]  # «Казанские окна»
        if not own:
            return
        if len(words) == 1:
            self.lemmas |= _base(words[0])
        content = [w for w in words if w not in query_norm.STOP_WORDS]
        for part in (words, content):
            for order in permutations(part) if len(part) <= phrases_gate.TURNED else [part]:
                self.names |= {x for x in _said("".join(order)) if len(x) >= MIN_SOUNDS}
        for word in own:
            if alone and not look(word).known and len(word) >= MIN_ALONE:
                self.alone |= _said(word)
                self.lemmas |= _base(word)

    def __bool__(self) -> bool:
        return bool(self.names)

    def _single(self, word: str, rest: list[str]) -> bool:
        """Название одним словом. Словарное слово («улыбка») это компания, только если рядом нет чужих слов."""
        said = spoken(word)
        if look(word).known:
            return bool(said & self.names) and all(self._plain(w) for w in rest)
        if skeleton(word) in self.names | self.alone:
            return True
        # в другой форме: «соколовым», но «лиды» могут быть заявками, а не «Лидой»: сомнение это не компания
        return bool(said & (self.names | self.alone)) and (look(word).lemmas <= self.lemmas
                                                           or bool(_surname(word) & self.lemmas))

    def _typo(self, words: list[str]) -> bool:
        for i, n in product(range(len(words)), range(1, 4)):
            part = words[i:i + n]
            if len(part) < n or all(self._plain(w) or look(w).known for w in part):
                continue  # все слова правильные: это другое слово, а не ошибка
            said = skeleton("".join(part))
            if any(len(name) >= MIN_TYPO and _near(said, name) for name in self.names):
                return True
        return False

    def named(self, query: str) -> bool:
        if not self.names:
            return False
        words = _words(query)
        content = [w for w in words if w not in query_norm.STOP_WORDS]
        if any(self._single(w, content[:i] + content[i + 1:]) for i, w in enumerate(content)):
            return True
        known = frozenset(self.names)
        for text in (words, content):
            for i in range(len(text) - 1):  # от двух слов подряд: одно слово решает _single
                if any(_joined(text[i:j], known) for j in range(i + 2, min(len(text), i + MAX_NAME) + 1)):
                    return True
        return self._typo(content)
