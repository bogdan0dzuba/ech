"""Цены брифа, при которых принята статья (Issue #388): статья с прежней ценой сама не выходит.

`article.price_sha` это отпечаток цен брифа на момент приема. Он есть только у статьи, в тексте которой названы цены:
смена цен останавливает ее, а статьи без цен идут своим чередом. Остальные правки брифа отпечаток не меняют.
Пусто: цен нет в статье или в брифе либо статья принята до миграции 0170. Такая статья от цен не зависит; если она еще не
вышла, отпечаток ей ставит ближайший импорт, по ценам этого дня.

Цены это поле брифа «Цены» целиком и строки с суммами в разделах «Компания», «Услуги и товары», «Факты и ограничения».
"""
import hashlib
import re
import unicodedata

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api.models import Article, Brief

PRICE_FIELD = "price_note"
OTHER_FIELDS = ("company", "services", "facts")  # строки с суммами: многие пишут цену рядом с услугой

# сумма: число и валюта рядом, знак валюты или слово «рублей»
_MONEY = re.compile(r"[\u20bd\u20ac$]|\d\s*(?:тыс\.?|млн\.?|т\.)?\s*(?:р\b\.?|руб|коп\b|евро|доллар|юан|usd|eur|rub)"
                    r"|\bрубл")
_THOUSANDS = re.compile(r"\d\s*(?:тыс|млн)\b")  # «от 200 тыс.»; в брифе это чаще число клиентов, а не цена
_WORD = re.compile(r"\b(?:цен[аыеуо]|ценой|ценам|ценах|прайс|стоимост|стоит\b|стоят\b|стоить\b|тариф|расцен|скидк|"
                   r"рассрочк|предоплат|наценк|абонентск|бюджет)")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_FREE = re.compile(r"\bбесплатн")


def _plain(text) -> str:
    """Одинаковые по смыслу записи к одному виду: регистр, пробелы внутри чисел, буква U+0451, неразрывные пробелы."""
    text = unicodedata.normalize("NFKC", str(text or "")).casefold().replace("\u0451", "\u0435")
    text = "\n".join(re.sub(r"[^\S\n]+", " ", line).strip() for line in text.splitlines())
    return re.sub(r"(?<=\d) (?=\d{3}(?!\d))", "", text)


def price_lines(data: dict | None) -> list[str]:
    """Строки цен брифа без повторов, по алфавиту: порядок строк и оформление списка ценой не считаются."""
    data = data or {}
    found = set(_plain(data.get(PRICE_FIELD)).split("\n"))
    for key in OTHER_FIELDS:
        found |= {line for line in _plain(data.get(key)).split("\n") if _MONEY.search(line)}
    cleaned = {re.sub(r"^[-*\u2022\u2013\u2014]\s*|[\s.;,]+$", "", line) for line in found}
    return sorted(cleaned - {""})


def price_sha(data: dict | None) -> str | None:
    lines = price_lines(data)
    return hashlib.sha256("\n".join(lines).encode()).hexdigest() if lines else None


def mentions(text, lines: list[str]) -> bool:
    """Названа ли в тексте цена: сумма, слово о цене и число в одном абзаце, число из цен брифа (от 100, кроме годов)
    или «бесплатно», если так сказано и в брифе. Лишнее совпадение безопасно: статья остановится, а не выйдет."""
    text = _plain(text)
    if _MONEY.search(text) or _THOUSANDS.search(text):
        return True
    if any(_WORD.search(block) and re.search(r"\d", block) for block in re.split(r"\n\s*\n", text)):
        return True
    own = "\n".join(lines)
    numbers = {n for n in _NUMBER.findall(own) if float(n.replace(",", ".")) >= 100
               and not re.fullmatch(r"(?:19|20)\d\d", n)}
    if numbers & set(_NUMBER.findall(text)):
        return True
    return bool(_FREE.search(own) and _FREE.search(text))


def _brief(db: Session, client_id) -> dict | None:
    return db.scalar(select(Brief.data).where(Brief.client_id == client_id).execution_options(populate_existing=True))


def sha_for(db: Session, client_id, *texts) -> str | None:
    """Отпечаток для статьи с этими текстами (сама статья и ее посты) или None, если от цен она не зависит."""
    data = _brief(db, client_id)
    lines = price_lines(data)
    return price_sha(data) if lines and any(mentions(t, lines) for t in texts) else None


def changed(db: Session, art: Article) -> bool:
    """Цены в брифе уже не те, при которых приняли статью. Правка действует сразу, просмотра и выгрузки брифа не ждет."""
    return art.price_sha is not None and art.price_sha != price_sha(_brief(db, art.client_id))


def post_stale(db: Session, art: Article, body: str) -> bool:
    """Пост к статье с прежней ценой не уходит, если сам называет цену. Пост без цены идет: статья уже вышла."""
    return changed(db, art) and mentions(body, price_lines(_brief(db, art.client_id)))
