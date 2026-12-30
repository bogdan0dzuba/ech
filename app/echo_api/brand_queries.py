"""Есть ли в запросе название компании (Issue #2055, docs/SEARCH-SPLIT.md). Правило для Яндекса: он запросы не делит.

Как называют клиента: название проекта, название из анкеты («ООО «Вастэко»», «Клиника «Вастэко»», «ООО Вастэко») и
домены сайта. Запрос про компанию, если в нем есть такое название целиком: слитно или раздельно, русскими буквами или
латиницей, с одной ошибкой в длинном названии; название из анкеты и проекта еще и в другой форме («доброго доктора»).
Ищут обычно без лишних слов, поэтому из «Клиника Вастэко» и «Вастэко Казань» названием служит одно «Вастэко», а из
«Клиника доктора Соколова» фамилия.

Правило либо узнает компанию так, как ее ищут, либо числа нет. Лишний запрос «по названию» спрятал бы работу статей, а
пропущенный выдал бы за нее поиск компании. Поэтому нет правила у названия из слов словаря, где есть услуга, место или
обычное слово («Окна Казань», «Стоматология Улыбка»), и из одного слова словаря («Улыбка», «Ортодонт»), даже когда
домен необычный. Несколько слов словаря («Добрый доктор») это название, когда так же назван домен. По одному домену тоже не делим: он название, только если так же компанию называют анкета или имя
проекта. Имя человека или часть его почты, ставшие именем проекта при регистрации, названием сами не считаются.
Текст запроса отсюда никуда не уходит.
"""
import hashlib
import re
from collections.abc import Iterable
from itertools import islice, product

from echo_api import phrases_gate, query_norm
from echo_api.query_mask import _PROPER, _morph, look, ordinary, ordinary_sounds, readings, skeleton, spoken

VERSION = 1  # правило стало считать иначе: увеличить, иначе месяцы, посчитанные по-разному, сравнят между собой
MIN_ALONE = 4  # букв в фамилии, которая называет компанию сама
MIN_SOUNDS = 3
MAX_NAME = 6  # слов в названии
MAX_SPLIT = 3  # на столько слов могли разбить название из одного
MIN_TYPO = 6  # звуков в названии, где допускаем одну ошибку
MAX_LETTERS = 40  # длиннее не название
MAX_QUERY = 200  # как у снимка запросов (webmaster_queries): длиннее не разбираем
MAX_READINGS = 200  # прочтений одного слова латиницей
_WORD = re.compile(r"[^\W\d_]+")
_GEO = frozenset(query_norm.stems(query_norm.norm_text(w) for w in query_norm.GEO_WORDS))
_COMMON = phrases_gate.LATIN | phrases_gate.LEGAL | phrases_gate.TECHNICAL | frozenset(
    "ai pro group company studio ru com net org рф ру ком компания фирма группа официальный сайт".split())
# услуги, которых нет в словаре форм: без списка они сошли бы за название
_BORROWED = frozenset(
    "автомойка автосервис автошкола автоэлектрик барбершоп бьюти вейп веломастерская видеонаблюдение груминг детейлинг "
    "детокс зоомагазин имплантация йога каршеринг кейтеринг кератин клининг коворкинг коучинг косметолог ламинирование "
    "лизинг логопед маникюр массаж мануальщик микроблейдинг нейминг ортодонт остеопат педикюр пилатес пирсинг подолог "
    "пескоструй психолог риелтор риэлтор ритейл роллы сантехник секонд септик скрининг суши тату тендер тонировка "
    "трихолог хостел шаурма шиномонтаж шугаринг шоурум эвакуатор эпиляция".split())
_QUOTED = r"\s*[«\"“„]([^«»\"“”„\n]{2,80})[»\"”“]"
_CALLED = re.compile(r"\b(?:ООО|ОАО|ЗАО|ПАО|АО|ИП|АНО|[Кк]омпани[яиюей]+)" + _QUOTED)
# когда иначе названия нет: «ООО Вастэко» без кавычек и «Клиника «Вастэко»» в начале анкеты
_CALLED_TOO = (re.compile(r"\b(?:ООО|ОАО|ЗАО|ПАО|АО|АНО)\s+([А-ЯЁA-Z][\w-]*(?: [А-ЯЁA-Z][\w-]*){0,3})"),
               re.compile(r"\A\W*(?:[\w-]+\s+){0,3}" + _QUOTED))
_PARTNER = re.compile(r"дилер|дистриб|представит|партн[её]р|поставщик|клиент|франш|продукц", re.I)  # чужая компания


def _called(text: str, spare: bool) -> list[str]:
    """Как компанию называет анкета. «Дилер компании «Торекс»» это название чужой."""
    for rules in ((_CALLED,), _CALLED_TOO if spare else ()):
        found = [m[1] for rule in rules for m in rule.finditer(text)
                 if not _PARTNER.search(re.split(r"[.;\n]", text[:m.start(1)])[-1])]
        if found:
            return list(dict.fromkeys(found))
    return []



# «М.Видео» и «Дом.ру» это названия
_ADDRESS = re.compile(r"[^\s«»\"(]+\.(?:xn--[a-z0-9-]+|[a-z]{2,}|рф|рус|онлайн|сайт|москва|дети|орг|бел)(?![^\W_])"
                      r"(?:[/:][^\s)]*)?", re.I)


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


_LATIN = (("shch", "щ"), ("sch", "щ"), ("zh", "ж"), ("kh", "х"), ("ts", "ц"), ("ch", "ч"), ("sh", "ш"), ("yu", "ю"),
          ("ju", "ю"), ("ya", "я"), ("ja", "я"), ("yo", "е"), ("ck", "к"), ("y", "ыйи"), ("i", "ий"),
          ("e", "еэ"), ("c", "цк"), ("j", "йж"), ("h", "х"), ("w", "в"), ("x", "х"), ("q", "к"),
          *zip("abvgdzklmnoprstuf", "абвгдзклмнопрстуф", strict=True))


def _cyrillic(word: str) -> set[str]:
    """Как латинское слово написали бы по-русски: `ortodont` это «ортодонт»."""
    options, i = [], 0
    while i < len(word):
        sound, letters = next(((a, b) for a, b in _LATIN if word.startswith(a, i)), (word[i], word[i]))
        options.append(letters)
        i += len(sound)
    return {"".join(x) for x in islice(product(*options), MAX_READINGS)}


def _place(word: str) -> bool:
    tags = [p.tag for p in _morph().parse(word)]  # «Лида» еще и город, но прежде всего имя
    town = any("Geox" in t for t in tags) and not any("Name" in t for t in tags)
    return town or query_norm.stems([word])[0] in _GEO


def _common(word: str) -> bool:
    """Слово словаря, а не имя и не марка. «Роман» и «Роза» тоже: в запросе это чаще не человек."""
    return look(word).known or (_morph().word_is_known(word) and any(
        p.normal_form == word and not _PROPER & set(p.tag.grammemes) for p in _morph().parse(word)))


def _any(word: str, check) -> bool:
    return any(check(x) for x in ({word} | _cyrillic(word) if re.fullmatch("[a-z]+", word) else {word}))


def _surname(word: str) -> frozenset[str]:
    return frozenset(query_norm.norm_text(p.normal_form) for p in _morph().parse(word) if "Surn" in p.tag)


class Brand:
    """Как называют одного клиента. Пусто (bool): по запросам его не отличить, почему, сказано в reason."""

    def __init__(self, title: str | None, addresses: Iterable[str | None] = (), brief: dict | None = None,
                 people: Iterable[str | None] = ()):
        """people: как зовут участников проекта и начала их почты."""
        title = (title or "").strip()
        brief = brief or {}
        text = " ".join(str(brief.get(k) or "") for k in ("services", "topic", "regions"))
        self.service = frozenset(x for w in _words(text) if w not in query_norm.STOP_WORDS for x in look(w).lemmas)
        self.sounds = ordinary_sounds() | {s for x in self.service for s in spoken(x)} \
            | {skeleton(w) for w in (*query_norm.GEO_WORDS, *_COMMON)}
        self._seen: dict[str, bool] = {}
        self.names: set[str] = set()  # названия целиком грубой записью звуков
        self.phrases: list[list[frozenset[str]]] = []  # названия из нескольких слов: каждое слово во всех формах
        self.alone: set[str] = set()  # фамилия из названия: называет компанию сама
        self.lemmas: set[str] = set()  # фамилия и название из одного слова в начальной форме
        # зоны нет в списке, но это адрес самого сайта. «Вастэко (vasteco.ru)»: название без адреса
        here = [] if " " in title else phrases_gate._labels(title)
        address = _ADDRESS.fullmatch(title) is not None or bool(here) and any(
            here == phrases_gate._labels(x) for x in addresses)
        signed_up = title.casefold() in {(x or "").strip().casefold() for x in people}
        about = str(brief.get("company") or "")
        called = [_ADDRESS.sub(" ", title)] if title and not address and not signed_up else []
        for site in (*addresses, title if address else None):
            for label in phrases_gate._labels(site):
                self._add(_words(label), title=False)
        self.sites = frozenset(self.names)
        # домен не поможет, если саму компанию зовут обычными словами: «улыбка отзывы» ушло бы к услугам
        known = [self._add(_words(name), title=True) for name in (*called, *_called(about, not called))]
        # smile-dent.ru про «Улыбку» ничего не говорит, а «ВентПром, вентиляция» на ventprom.ru говорит
        said = known or any(self._has(_words(x)) for x in (title if signed_up else "", _ADDRESS.sub(" ", about)))
        self.reason = None if self.names and all(known) and said else "no_name" if known else "no_title"

    def _plain(self, word: str) -> bool:
        if word not in self._seen:
            self._seen[word] = self._is_plain(word)
        return self._seen[word]

    def _is_plain(self, word: str) -> bool:
        """Слово услуги, места или обычное: компанию не называет."""
        if word in _COMMON or word in query_norm.STOP_WORDS:
            return True
        if _any(word, lambda x: ordinary(x) or x in _BORROWED or _place(x) or look(x).from_place
                or bool(look(x).lemmas & self.service)):
            return True
        return re.fullmatch("[a-z]+", word) is not None and any(self._made(x) for x in _said(word))

    def _made(self, sound: str) -> bool:
        """Слитная латиница целиком из обычных слов и слов услуг: `oknakazan`."""
        ends = {0}
        for i in range(len(sound)):
            if i in ends:
                ends |= {j for j in range(i + 3, len(sound) + 1) if sound[i:j] in self.sounds}
        return len(sound) in ends

    def _add(self, words: list[str], *, title: bool) -> bool:
        """Запомнить название. False: по запросам его не отличить («Улыбка», «АБ», «7745»)."""
        words = [w for w in words if w not in phrases_gate.LEGAL]
        if not words or len(words) > MAX_NAME or sum(map(len, words)) > MAX_LETTERS:
            return False
        plain = [self._plain(w) for w in words]
        if title:
            for word in words:
                if len(word) >= MIN_ALONE and _morph().word_is_known(word) and not _common(word) and _surname(word):
                    self.alone |= _said(word)
                    self.lemmas |= _surname(word)
        listed = all(p or _any(w, _common) for w, p in zip(words, plain, strict=True))
        if listed and (any(plain) or len(words) == 1):
            return False
        own = [w for w, p in zip(words, plain, strict=True) if not p and not _any(w.replace("ch", "h"), _common)]
        if title and len(words) > 1 and len(own) == 1:  # «Клиника Вастэко», «Вастэко Казань»: ищут просто «вастэко»
            return len(own[0]) >= MIN_ALONE and self._add(own, title=True)
        if title and 1 < len(own) < len(words):
            self._add(own, title=True)
        said = {x for spelled in ("".join(words), "".join("ии" if w == "ai" else w for w in words))  # «эхо ии»
                for x in islice(_said(spelled), MAX_READINGS) if len(x) >= MIN_SOUNDS}
        if not said or title and len(words) > 1 and not own and not said & self.sites:
            return False  # «Добрый доктор» или «Улыбка (тест)»: как его ищут, подскажет только такой же домен
        self.names |= said
        if len(words) == 1:
            self.lemmas.add(words[0])
        elif title:
            self.phrases.append([spoken(w) | _said(w) for w in words])
        return True

    def __bool__(self) -> bool:
        return self.reason is None

    def mark(self) -> str:
        """Отпечаток правила: у двух месяцев он один, значит, название в запросах искали одинаково."""
        said = (VERSION, sorted(self.names), sorted(self.alone), sorted(self.lemmas),
                sorted([sorted(forms) for forms in name] for name in self.phrases))
        return hashlib.sha256(repr(said).encode()).hexdigest()[:16]

    def _single(self, word: str) -> bool:
        """Название одним словом. В другой форме: «соколовым», но «лиды» могут быть заявками, а не «Лидой», а «мая»
        месяцем, а не «Майей»: сомнение это не компания."""
        said = self.names | self.alone
        if not look(word).known and skeleton(word) in said:
            return True
        return bool(spoken(word) & said) and (look(word).lemmas <= self.lemmas or bool(_surname(word) & self.lemmas))

    def _whole(self, words: list[str]) -> bool:
        """Несколько слов подряд вместе и есть название."""
        if skeleton("".join(words)) in self.names:
            return True
        return any(len(name) == len(words) and all(spoken(w) & forms for w, forms in zip(words, name, strict=True))
                   for name in self.phrases)

    def _typo(self, part: list[str]) -> bool:
        if all(self._plain(w) or look(w).known for w in part):
            return False  # все слова правильные: это другое слово, а не ошибка
        said = skeleton("".join(part))
        return any(len(name) >= MIN_TYPO and _near(said, name) for name in self.names)

    def _has(self, words: list[str]) -> bool:
        """Название в словах есть, без опечаток."""
        longest = max(MAX_SPLIT, *map(len, self.phrases)) if self.phrases else MAX_SPLIT
        return any(map(self._single, words)) or any(
            self._whole(words[i:i + n]) for n in range(2, longest + 1) for i in range(len(words) - n + 1))

    def named(self, query: str) -> bool:
        if not self or len(query) > MAX_QUERY:
            return False
        words = _words(query)
        return self._has(words) or any(
            self._typo(words[i:i + n]) for n in range(1, MAX_SPLIT + 1) for i in range(len(words) - n + 1))
