"""Цены брифа, при которых приняты статья и ее посты (Issue #388): текст с прежней ценой сам не выходит.

`price_sha` статьи и поста (`article`, `article_variant`) это отпечаток цен брифа на момент приема. Он есть только у
текста, где названы цены: смена цен останавливает его, а тексты без цен идут своим чередом. Остальные правки брифа
отпечаток не меняют. Пусто: цен нет в тексте или в брифе либо текст принят до миграции 0170. Такой текст от цен не
зависит; если он еще не вышел, отпечаток ему ставит ближайший импорт, по ценам этого дня.

Цены это поле брифа «Цены» целиком и строки с суммами в разделах «Компания», «Услуги и товары», «Факты и ограничения».
"""
import hashlib
import html
import re
import unicodedata

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api.models import Article, ArticleVariant, Brief

PRICE_FIELD = "price_note"
OTHER_FIELDS = ("company", "services", "facts")  # строки с суммами: многие пишут цену рядом с услугой

# сумма: число и валюта рядом, знак валюты или слово «рублей»
_MONEY = re.compile(r"[\u20bd\u20ac$\u00a3\u00a5\u20b8\u20b4]|\d\s*(?:тыс\.?|млн\.?|т\.)?\s*(?:р\b\.?|руб|коп\b|евро|доллар|юан|"
                    r"тенге|фунт|дирхам|лир\b|usd|eur|rub|gbp|cny|kzt|byn|aed|try\b)|\bрубл")
# «от 200 тыс.», «150 тысяч», «150к»; в брифе это чаще число клиентов, а не цена
_THOUSANDS = re.compile(r"\d(?:к|\s*(?:тыс(?:яч\w*)?|млн|миллион\w*|т\.?\s?р))\b")
_WORD = re.compile(r"\b(?:цен[аыеуо]|ценой|ценам|ценах|прайс|стоимост|стоит\b|стоят\b|стоить\b|стоил|обойд|обходит|"
                   r"тариф|расцен|скидк|рассрочк|предоплат|наценк|абонентск|бюджет|плат(?:а|ы|е|у|ой|еж\w*|ить|ят|ите)\b)")
_AMOUNT = re.compile(r"\d|\b(?:тысяч|миллион|полтор|полутор|сотн)")  # «обойдется в полтора миллиона»
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_FREE = re.compile(r"\bбесплатн")


def _plain(text) -> str:
    """Одинаковые по смыслу записи к одному виду: регистр, разделители тысяч, буква U+0451, неразрывные пробелы."""
    text = unicodedata.normalize("NFKC", html.unescape(str(text or ""))).casefold().replace("\u0451", "\u0435")
    text = "\n".join(re.sub(r"[^\S\n]+", " ", line).strip() for line in text.splitlines())
    return re.sub(r"(?<=\d)[ .,](?=\d{3}(?!\d))", "", text)


def shown_lines(data: dict | None) -> list[str]:
    """Те же строки цен, какими их написал клиент: сотруднику для сверки со страницей."""
    data = data or {}
    lines = str(data.get(PRICE_FIELD) or "").splitlines()
    for key in OTHER_FIELDS:
        lines += [line for line in str(data.get(key) or "").splitlines() if _MONEY.search(_plain(line))]
    return list(dict.fromkeys(line.strip() for line in lines if line.strip()))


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
    if any(_WORD.search(block) and _AMOUNT.search(block) for block in re.split(r"\n\s*\n", text)):
        return True
    own = "\n".join(lines)
    if numbers(own) & numbers(text):
        return True
    return bool(_FREE.search(own) and _FREE.search(text))


def numbers(text) -> set[str]:
    """Числа, похожие на сумму: от 100, кроме годов."""
    return {n for n in _NUMBER.findall(_plain(text)) if float(n.replace(",", ".")) >= 100
            and not re.fullmatch(r"(?:19|20)\d\d", n)}


def _brief(db: Session, client_id) -> dict | None:
    return db.scalar(select(Brief.data).where(Brief.client_id == client_id).execution_options(populate_existing=True))


def sha_for(db: Session, client_id, *texts) -> str | None:
    """Отпечаток для текста (статьи или поста) или None, если от цен он не зависит."""
    data = _brief(db, client_id)
    lines = price_lines(data)
    return price_sha(data) if lines and any(mentions(t, lines) for t in texts) else None


def changed(db: Session, row: Article | ArticleVariant) -> bool:
    """Цены в брифе уже не те, при которых приняли текст. Правка действует сразу, просмотра и выгрузки брифа не ждет."""
    return row.price_sha is not None and row.price_sha != price_sha(_brief(db, row.client_id))


def confirm(db: Session, row: Article | ArticleVariant) -> None:
    """Человек проверил текст и вернул его в очередь: он верен при нынешних ценах. Следующая смена цен остановит снова."""
    if row.price_sha is not None:
        row.price_sha = price_sha(_brief(db, row.client_id))
