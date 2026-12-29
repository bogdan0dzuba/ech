"""Метки вместо личных данных в тексте, который уходит зарубежной нейросети.

Катя 29.12.2026: «организуйте шифрование метками, персональные данные, чтобы за границу ничего не уходило».
До отправки имена людей заменяются на ИМЯ1, ИМЯ2, а телефоны, почта, адреса, имя с фамилией и прочие находки pii.py на
ЛИЧНОЕ1 и так далее. Соответствие меток и значений живет только в памяти нашего сервера на время запроса: в базу, журнал
и к нейросети не попадает. В ответе restore ставит значения на место.

- Имена ищет словарь pymorphy3, который стоит на нашем сервере. Сомнение решается в пользу метки: лишняя метка вернется
  на место, а пропущенное имя уже не вернуть. Поэтому прячутся и «Вера», и «Роман» в начале фразы, и незнакомое слово с
  заглавной буквы внутри нее (это может быть фамилия, может быть марка).
- После замены текст еще раз проверяет pii.kinds. Осталась находка: hide поднимает Leak, запрос не уходит.
Предел: имя, которое словарь считает обычным словом, строчными («вера ждет») вне просьбы, одно имя латиницей и прозвище
не узнаются.
"""
import re
from functools import lru_cache

from echo_api import pii
from echo_api.query_mask import _morph

NAME, OTHER = "ИМЯ", "ЛИЧНОЕ"
LABEL = re.compile(rf"\b({NAME}|{OTHER})(\d{{1,3}})\b")
_LIKE = re.compile(rf"(?i)(?<![а-яё])(?:{NAME}|{OTHER})[ \t_\-№#]*\d")  # «имя 1», «Имя1»: метка, которую испортили
EMAIL = re.compile(r"([\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){1,6})")  # группа одна: split оставляет почту в списке
_WORD = re.compile(r"[А-ЯЁа-яё]{3,}")
_LETTERS = re.compile(r"[А-ЯЁа-яё]+")
_LATIN = re.compile(r"\b[A-Z][a-z]+(?:[ \t]+[A-Z][a-z]+)+\b")  # «John Smith» в просьбе; марка тоже вернется на место
_START = re.compile(r"(?:^|[.!?…:;\n|>#*•«\"(\[]|[-–—][ \t])[ \t*_«\"(\[]*$")  # перед словом начало фразы или пункта
_NEAR = re.compile(r"[ \t]+(?:[А-ЯЁ]\.[ \t]*){0,2}|-")  # между словами одного имени
# словарь знает имена Пол и Пола, а в статьях это пол
_NOT_NAME = frozenset("пол пола полу полом поле полы полов полам полами полах поля".split())


class Leak(ValueError):
    """Спрятать удалось не все: такой текст за границу не отправляем."""


@lru_cache(maxsize=20000)
def _person(word: str) -> tuple[float, float, bool]:
    """(вес разборов «имя или отчество», вес «фамилия», знает ли слово словарь)."""
    if word in _NOT_NAME:
        return 0.0, 0.0, True
    names = surnames = 0.0
    for p in _morph().parse(word):
        if "Name" in p.tag or "Patr" in p.tag:
            names += p.score
        elif "Surn" in p.tag:
            surnames += p.score
    return names, surnames, bool(_morph().word_is_known(word))


def _is_name(text: str, at: re.Match, ask: bool) -> bool:
    word = at[0]
    names, surnames, known = _person(word.lower())
    if word[0].islower():
        return known and (names >= (0.3 if ask else 0.8) or ask and surnames >= 0.5)
    if word.isupper():  # «АННА» это имя, «ИИ» и «ГГГГ» нет
        return known and len(word) > 2 and (names > 0 or surnames >= 0.5)
    if _START.search(text[max(0, at.start() - 12):at.start()] if at.start() > 12 else text[:at.start()]):
        return names > 0 or surnames >= 0.5
    return names + surnames >= 0.02 or not known


def _skip(text: str, found: re.Match) -> int:
    """Начало имени в находке pii: «Позвоните» и «мастер» перед ним не прячем, иначе нейросеть не поймет фразу."""
    at = found.start()
    for word in _WORD.finditer(text, at, found.end()):
        if word.end() == found.end() or _person(word[0].lower()) != (0.0, 0.0, True):
            break
        at = word.end()
    return at + len(text[at:]) - len(text[at:].lstrip())


def _spans(text: str, ask: bool, names: bool) -> list[tuple[int, int, str]]:
    found = [(m.start(), m.end(), OTHER) for m in EMAIL.finditer(text)]
    found += [(m.start(), m.end(), OTHER) for m in LABEL.finditer(text)]  # в тексте клиента уже стоит «ИМЯ1»
    for _, rx in pii.RULES:
        if rx is not None and rx is not pii.EMAIL_RE and (names or rx not in (pii.NAME_RE, pii.ROLE_NAME_RE)):
            person = rx in pii._NAME_RULES
            found += [(_skip(text, m) if person else m.start(), m.end(), NAME if person else OTHER)
                      for m in rx.finditer(text)]
    if names:
        found += [(m.start(), m.end(), NAME) for m in _WORD.finditer(text) if _is_name(text, m, ask)]
    if ask:
        found += [(m.start(), m.end(), NAME) for m in _LATIN.finditer(text)]
    out: list[tuple[int, int, str]] = []
    for start, end, kind in sorted(found):
        if start == end:
            continue
        last = out[-1] if out else (0, 0, "")
        if start < last[1] or kind == last[2] == NAME and _NEAR.fullmatch(text, last[1], start):
            out[-1] = (last[0], max(end, last[1]), NAME if kind == last[2] == NAME else OTHER)
        else:
            out.append((start, end, kind))
    # одно слово это имя, имя с фамилией уже личные данные: в новый пост их не ставим
    return [(a, b, OTHER if len(_LETTERS.findall(text, a, b)) > 1 else kind) for a, b, kind in out]


class Labels:
    """Метки одного запроса: одно и то же значение во всех его частях получает одну метку."""

    def __init__(self) -> None:
        self._label: dict[str, str] = {}
        self._value: dict[str, str] = {}

    @property
    def values(self) -> dict[str, str]:
        """Метка -> значение. Личные данные: не писать ни в журнал, ни в базу, ни наружу."""
        return dict(self._value)

    def __repr__(self) -> str:
        return "Labels(%d)" % len(self._value)  # случайный вывод в журнал значений не покажет

    def _put(self, value: str, kind: str) -> str:
        if value not in self._label:
            label = kind + str(sum(x.startswith(kind) for x in self._value) + 1)
            self._label[value], self._value[label] = label, value
        return self._label[value]

    def hide(self, text: str, *, ask: bool = False, names: bool = True) -> str:
        """Текст с метками или Leak. ask: просьба клиента, ее пишут наспех, поэтому имена ищем и среди строчных.
        names=False: поле с названиями («Салон Анна»), имена из словаря не прячем, как у pii.kinds."""
        parts, at = [], 0
        for start, end, kind in _spans(text, ask, names):
            parts += [text[at:start], self._put(text[start:end], kind)]
            at = end
        hidden = "".join(parts) + text[at:]
        if pii.kinds(LABEL.sub("•", hidden), names=names):
            raise Leak
        return hidden

    def hide_lines(self, text: str) -> str:
        """То же для справочного текста: строка, где спрятать все не вышло, не уходит вовсе."""
        try:
            return self.hide(text)
        except Leak:
            pass
        out = []
        for line in text.split("\n"):
            try:
                out.append(self.hide(line))
            except Leak:
                continue
        return "\n".join(out)

    def restore(self, text: str) -> str | None:
        """Значения на местах меток. None: метка испорчена или такой не было."""
        if any(m[0] not in self._value for m in LABEL.finditer(text)) or _LIKE.search(LABEL.sub("•", text)):
            return None
        return LABEL.sub(lambda m: self._value[m[0]], text)

    @staticmethod
    def private(text: str) -> set[str]:
        """Метки контактов и полных имен в тексте: новых в ответе быть не должно."""
        return {m[0] for m in LABEL.finditer(text) if m[1] == OTHER}
