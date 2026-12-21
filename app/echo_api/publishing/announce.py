"""Анонс вышедшей статьи для канала клиента: сервер собирает его из текста самой статьи (решение см. docs/decisions, #1131).

Нейросеть не вызывается (решение 3). Берутся заголовок, описание и целые предложения первых обычных абзацев. Ни одного
нового факта: все слова уже есть в согласованной статье. Правила раздела 14.3 CONTENT-QUALITY.md: без сумм и призывов
купить, без посторонних адресов; предложение, которое им не подходит, не берется, и абзац дальше не читается (следующее
предложение без него теряет смысл). Текст с меткой {{article_url}}, ссылку подставляет публикатор.
"""
import re

from .marker import ARTICLE_URL_MARK

LIMITS = {"tg": 1000, "vk": 1500}  # раздел 14.1: UTF-16 вместе со ссылкой
MIN_LEN = 200
BODY_TARGET = 500  # набрали столько знаков текста статьи: анонс готов
TAIL = "Читать статью: " + ARTICLE_URL_MARK

_LINK = re.compile(r"\[([^\]\[]*)\]\([^()\s]*(?:\s+\"[^\"]*\")?\)")
_NOT_PLAIN = re.compile(r"\s*(?:#|\||>|[-*+]\s|\d+[.)]\s|```|~~~|<|!\[|\[|\{|:::)")  # заголовок, таблица, список, код, картинка, html
_RESIDUE = re.compile(r"[\[\]{}<>*_`|@#\\]|https?:|www\.|\bt\.me\b|[a-z0-9-]+\.(?:ru|com|рф|net|org|tech|io)\b", re.I)
_MONEY = re.compile(r"\d[\s\u00a0\u202f]*(?:тыс[а-я.]*|млн\.?|млрд\.?|к)?[\s\u00a0\u202f]*(?:₽|руб|р\.|р\b|\$|€|£|¥|долл|евро|юан|тенге|rub|usd|eur)"
                    r"|[$€£¥₽][\s\u00a0\u202f]*\d|\b(?:рубл|доллар)", re.I)
_PRICE = re.compile(r"(?:\bцен|\bрасценк|\bстоимост|\bстоит\b|\bстоят\b|\bстоил|\bобойд|\bпрайс|\bтариф|\bплат)", re.I)
_BUY = re.compile(r"\b(?:купи|покупа|закаж|заказа|заказыва|приобре|оформ\w*\s+заказ)", re.I)
_PHONE = re.compile(r"\+?\d[\d\s()\u00a0-]{8,}\d")
# точка после сокращения или инициала предложение не кончает
_SENTENCE = re.compile(r"(?<=[.!?…])\s+(?=[«\"(A-ZА-Я\d])")
_ABBR = re.compile(r"(?:^|[\s(«\"])(?:[А-ЯA-Zа-яa-z]|им|ул|рис|табл|стр|гл|ст|обл|тыс|млн|млрд|руб|см|др|пр|напр|соц|мин|макс|ок)\.$")


class NoText(ValueError):
    """Из статьи не набралось текста анонса: reason идет в журнал клиента (без текста статьи)."""


def utf16(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _plain(text: str) -> str:
    """Абзац без разметки: ссылка остается своим текстом, выделение снимается."""
    text = _LINK.sub(r"\1", text)
    text = re.sub(r"(\*\*|__)(.+?)\1", r"\2", text)
    text = re.sub(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])", r"\1", text)
    text = re.sub(r"`([^`\n]*)`", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


def clean(sentence: str) -> bool:
    """Предложение годится для анонса: без адресов, остатков разметки, сумм, цен с числом, призывов купить и телефонов."""
    return bool(sentence) and not (
        _RESIDUE.search(sentence) or _MONEY.search(sentence) or _BUY.search(sentence) or _PHONE.search(sentence)
        or (_PRICE.search(sentence) and re.search(r"\d", sentence))
        or any(ord(ch) < 32 or 0xD800 <= ord(ch) <= 0xDFFF or ch in "\u2028\u2029\u200e\u200f"
               or 0x202A <= ord(ch) <= 0x202E or 0x2066 <= ord(ch) <= 0x2069 for ch in sentence))


def sentences(paragraph: str) -> list[str]:
    out: list[str] = []
    for part in _SENTENCE.split(paragraph):
        if out and _ABBR.search(out[-1]):
            out[-1] += " " + part
        else:
            out.append(part)
    return [s.strip() for s in out if s.strip()]


def _words(text: str) -> set[str]:
    return {w[:6] for w in re.findall(r"\w{4,}", text.lower())}


def _repeats(sentence: str, said: list[str]) -> bool:
    """Предложение почти повторяет уже взятое (описание статьи часто совпадает с ее первым абзацем)."""
    mine = _words(sentence)
    return bool(mine) and any(len(mine & _words(s)) >= 0.6 * len(mine) for s in said)


def paragraphs(body_md: str) -> list[str]:
    """Обычные абзацы статьи по порядку: без заголовков, списков, таблиц, кода, картинок и вставок."""
    out, fenced = [], False
    for block in re.split(r"\n[ \t]*\n", (body_md or "").replace("\r\n", "\n").replace("\r", "\n")):
        fences = len(re.findall(r"(?m)^\s*(?:```|~~~)", block))
        skip = fenced or fences or any(_NOT_PLAIN.match(line) for line in block.splitlines() if line.strip()
                                       and not _LINK.match(line.strip()))
        if fences % 2:
            fenced = not fenced
        if not skip and (text := _plain(block)):
            out.append(text)
    return out


def build(title: str, description: str, body_md: str, channel: str, *, link_len: int) -> str:
    """Текст анонса с одной меткой {{article_url}}. link_len: длина готовой ссылки с метками (UTF-16)."""
    limit = LIMITS[channel] - link_len - utf16(TAIL.replace(ARTICLE_URL_MARK, ""))
    title, description = _plain(title or ""), _plain(description or "")
    blocks, said = [], []

    def size(extra: str = "") -> int:
        return sum(utf16(b.replace("**", "")) + 2 for b in blocks) + utf16(extra)

    if clean(title) and utf16(title) <= limit:
        blocks.append("**%s**" % title)
        said.append(title)
    if description and all(clean(s) for s in sentences(description)) and size(description) + 2 <= limit:
        blocks.append(description)
        said += sentences(description)
    taken = utf16(description) if description in blocks else 0
    for paragraph in paragraphs(body_md):
        if taken >= BODY_TARGET:
            break
        kept: list[str] = []
        for s in sentences(paragraph):
            if not clean(s) or s.endswith(":") or not s.endswith((".", "!", "?", "…", "»", ")")):
                break
            if _repeats(s, said):
                if kept:
                    break
                continue
            if taken >= BODY_TARGET or size(" ".join([*kept, s])) + 2 > limit:
                break
            kept.append(s)
            taken += utf16(s) + 1
        if kept:
            blocks.append(" ".join(kept))
            said += kept
    if not blocks or size() + utf16(TAIL.replace(ARTICLE_URL_MARK, "")) + link_len < MIN_LEN or not (
            any(not b.startswith("**") for b in blocks)):
        raise NoText("no_text")
    return "\n\n".join([*blocks, TAIL])
