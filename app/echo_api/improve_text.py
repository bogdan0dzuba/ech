"""Правила нового заголовка и описания вышедшей страницы (docs/PAGE-IMPROVE.md, раздел 3). Без базы и сети: ту же
проверку до отправки запускает нейросеть (scripts/check_improve.py)."""
import re

from echo_api import query_norm
from echo_api.publishing import page_file

TITLE_LEN, DESCRIPTION_LEN = (15, 70), (60, 200)
_CLAIMS = re.compile(r"лучш|гаранти|№\s*1\b|номер один|идеальн|уникальн|лидер|эксклюзив|премиум|выгодн|\bтоп\b|"
                     r"самы[йехм]|бесплатн|дешев|100\s*%", re.I)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


class TextError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _stems(value: str) -> frozenset[str]:
    return frozenset(query_norm.stems(t for t in query_norm.tokens(value) if t not in query_norm.STOP_WORDS))


def check(title, description, *, before_title: str, before_description: str | None, page_text: str | None,
          with_description: bool) -> tuple[str, str | None]:
    """(заголовок, описание) для записи в файл или TextError. Писал текст кто угодно, поэтому ничему не верим: числа и
    обещания только те, что есть на странице, тема прежняя."""
    try:
        title = page_file.normalize("title", title)
        description = page_file.normalize("description", description) \
            if description is not None and with_description else None
    except page_file.PageFileError:
        raise TextError("bad_value") from None
    if not TITLE_LEN[0] <= len(title) <= TITLE_LEN[1]:
        raise TextError("bad_length")
    if description is not None and not DESCRIPTION_LEN[0] <= len(description) <= DESCRIPTION_LEN[1]:
        raise TextError("bad_length")
    source = "\n".join((before_title, before_description or "", page_text or ""))
    for value in (title, description or ""):
        if not set(_NUMBER.findall(value)) <= set(_NUMBER.findall(source)):
            raise TextError("new_number")
        if {m.group().lower() for m in _CLAIMS.finditer(value)} - {m.group().lower() for m in _CLAIMS.finditer(source)}:
            raise TextError("new_claim")
    want, old = _stems(title), _stems(before_title)
    if 3 * len(want & old) < len(old) or 3 * len(want - _stems(source)) > len(want):
        raise TextError("other_topic")
    if query_norm.tokens(title) == query_norm.tokens(before_title):
        raise TextError("no_change")
    return title, description
