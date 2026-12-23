"""Анонс вышедшей статьи для канала клиента: сервер собирает его из текста самой статьи (решение 1272, #1131).

Нейросеть не вызывается (решение 3). Берутся заголовок, вводная часть статьи (наши статьи отвечают на вопрос сразу, до
первого подзаголовка) и подзаголовки списком «В статье». Вводной части нет или она коротка: описание и первые обычные
абзацы. Ни одного нового факта: все слова уже есть в согласованной статье. Правила раздела 14.3 CONTENT-QUALITY.md: без сумм и призывов
купить, без посторонних адресов; предложение, которое им не подходит, не берется, и абзац дальше не читается (следующее
предложение без него теряет смысл). Текст с меткой {{article_url}}, ссылку подставляет публикатор.
"""
import html
import re

from .marker import ARTICLE_URL_MARK

LIMITS = {"tg": 1000, "vk": 1500}  # раздел 14.1: UTF-16 вместе со ссылкой
MIN_LEN = 200
BODY_TARGET = 500  # набрали столько знаков текста статьи: анонс готов
TAIL = "Читать статью: " + ARTICLE_URL_MARK
TAILS = {"tg": "[Читать статью](%s)" % ARTICLE_URL_MARK}  # ссылка внутри слов: Telegram это умеет, ВКонтакте нет
LEAD_MIN = 150  # вводная часть короче сути не дает
INSIDE, INSIDE_MAX, INSIDE_LEN = "**В статье**", 4, 90
# подзаголовок, который читателю ленты ничего не обещает
_SERVICE = re.compile(r"(?:вывод|итог|заключени|источник|введени|коротко|частые вопрос|вопросы и ответ|содержани)|.*\bпомо(?:га|ч|ж|щ)", re.I)
_ASSET = re.compile(r"таблиц|матриц|шаблон|чек-?лист|расчет|пример|сравнени", re.I)  # то, ради чего открывают статью

_LINK = re.compile(r"(?<!!)\[([^\]\[]*)\]\([^()\s]*(?:\s+\"[^\"]*\")?\)")
_NOT_PLAIN = re.compile(r"(?:\t| {2,})|\s*(?:#|\||>|[-*+•·▪–—]\s|\d+[.)]\s|```|~~~|<|!\[|\[|\{|:::)")  # заголовок, таблица, список, код, картинка, html
_RESIDUE = re.compile(r"[\[\]{}<>*_`|@#\\]|https?:|www\.|(?<![\w.])[\w-]{2,}(?:\.[\w-]+)*\.[a-zа-я]{2,}(?!\w)", re.I)
_MONEY = re.compile(r"\d[\s\u00a0\u202f]*(?:тыс[а-я.]*|млн\.?|млрд\.?|к)?[\s\u00a0\u202f]*(?:₽|руб|р\.|р\b|\$|€|£|¥|долл|евро|юан|тенге|rub|usd|eur)"
                    r"|[$€£¥₽][\s\u00a0\u202f]*\d|\b(?:рубл|доллар|тысяч|миллион)|\d\s*(?:тыс|млн|млрд|т\.\s*р|тр\b)"
                    r"|\d[\s\u00a0\u202f]*(?:в|/)\s*(?:месяц|мес\b|год|день|сутки|час\b|неделю)"
                    r"|\d[\s\u00a0\u202f]*за\s+(?:метр|кв|м2|м²|штук|шт|час|день|месяц|выезд|услуг|один|одну)", re.I)
# число от 1000, кроме года и размера с единицей: это может быть цена, написанная любым способом
_BIG = re.compile(r"(?<![\d.,])(?!(?:20[1-3]\d|2040)(?!\d))(?:\d{4,}|\d{1,3}(?:[\s.,\u00a0\u202f]\d{3})+)"
                  r"(?![\s\u00a0\u202f]?\d)(?![\s\u00a0\u202f]*(?:мм|см|м|м²|м2|км|кг|г|л|мл|вт|квт|лм)\b)", re.I)
_YEAR = re.compile(r"\b(?:201[5-9]|202\d|203\d|2040)\b")
_PRICE = re.compile(r"(?:\bцен|\bрасценк|\bстоимост|\bстоит\b|\bстоят\b|\bстоил|\bобойд|\bпрайс|\bтариф|\bплат|\bчек\b|\bбюджет|\bбер[её]т\b|\bберут\b)", re.I)
_NUMBER = re.compile(r"\d|\b(?:сот|сто\b|двест|трист|четырест|пятьсот|шестьсот|семьсот|восемьсот|девятьсот|(?:дву|тр[её]х|четыр[её]х|пяти|шести|семи|восьми|девяти)сот)", re.I)
_BUY = re.compile(r"\b(?:купи|покупа|закаж|заказа|заказыва|приобре|оформ\w*\s+(?:заказ|рассрочк|кредит|заявк)|скидк|дешевле|гарантиру|распродаж"
                  r"|промокод|рассрочк|акци\w+\s+(?:действ|до\b|на\b)|остав\w*\s+(?:заявк|номер|контакт)|отправ\w*\s+заявк"
                  r"|(?:по)?звоните|запишитесь|записаться|обращайтесь|обратитесь|бесплатн)", re.I)
# ссылка на соседнее место статьи: в анонсе его нет
_CONTEXT = re.compile(r"\b(?:рис\.|табл\.|см\.\s*(?:рис|табл|выше|ниже|раздел|также|подробн|в\b|на\b)|как видно|(?:смотри\w*|показа\w*|привед\w*)\s+(?:в\s+|на\s+)?(?:таблиц|рисун|схем|фото)|таблиц\w*\s+\d|на (?:схеме|рисунке|фото|скриншоте)|(?:в|из) таблиц|таблиц\w* (?:выше|ниже)"
                      r"|(?:выше|ниже) (?:мы|я|привед|опис|разбер)|(?:таким образом|итак|поэтому|однако|кроме того)\b)", re.I)
_PHONE = re.compile(r"\+?\d[\d\s()\u00a0-]{8,}\d|\b\d{2,3}-\d{2}-\d{2}\b")
# точка после сокращения или инициала предложение не кончает
_SENTENCE = re.compile(r"(?<=[.!?…])\s+(?=[«\"(A-ZА-Я\d])")
_ABBR = re.compile(r"(?:^|[\s(«\"])(?:[А-ЯA-Zа-яa-z]|им|ул|рис|табл|стр|гл|ст|обл|тыс|млн|млрд|руб|см|др|пр|напр|соц|мин|макс|ок)\.$")


class NoText(ValueError):
    """Из статьи не набралось текста анонса: reason идет в журнал клиента (без текста статьи)."""


def utf16(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _plain(text: str) -> str:
    """Абзац без разметки: ссылка остается своим текстом, выделение снимается."""
    text = _LINK.sub(r"\1", html.unescape(text))
    text = re.sub(r"(\*\*|__)(.+?)\1", r"\2", text)
    text = re.sub(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])", r"\1", text)
    text = re.sub(r"`([^`\n]*)`", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


def clean(sentence: str) -> bool:
    """Предложение годится для анонса: без адресов, остатков разметки, сумм, цен с числом, рекламы и телефонов."""
    return bool(sentence) and not (
        _RESIDUE.search(sentence) or _MONEY.search(sentence) or _BUY.search(sentence) or _PHONE.search(sentence)
        or _BIG.search(sentence) or (_PRICE.search(sentence) and _NUMBER.search(_YEAR.sub("", sentence)))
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


def lead(body_md: str) -> str:
    """Вводная часть: все до первого подзаголовка."""
    return re.split(r"(?m)^#{2,6}\s", (body_md or "").replace("\r\n", "\n").replace("\r", "\n"), maxsplit=1)[0]


def inside(body_md: str) -> list[str]:
    """Подзаголовки статьи для списка «В статье»: до четырех, в порядке статьи, таблицы и шаблоны не теряются."""
    text = re.sub(r"(?ms)^\s*(```|~~~).*?(?:^\s*\1|\Z)", "", (body_md or "").replace("\r\n", "\n").replace("\r", "\n"))
    heads = [_plain(h).rstrip("# ").strip() for h in re.findall(r"(?m)^##[ \t]+(.+)$", text)]
    heads = [h.rstrip(".:") for h in heads if h and utf16(h) <= INSIDE_LEN and clean(h) and not _SERVICE.match(h)
             and not _CONTEXT.search(h)]
    heads = list(dict.fromkeys(heads))
    best = sorted(range(len(heads)), key=lambda i: (not _ASSET.search(heads[i]), i))[:INSIDE_MAX]
    return [heads[i] for i in sorted(best)]


def build(title: str, description: str, body_md: str, channel: str, *, link_len: int) -> str:
    """Текст анонса с одной меткой {{article_url}}. link_len: длина готовой ссылки с метками (UTF-16)."""
    tail = TAILS.get(channel, TAIL)
    link_len = link_len if tail == TAIL else 0  # адрес спрятан в словах и в длину не входит
    tail_len = utf16(TAIL.replace(ARTICLE_URL_MARK, ""))
    limit = LIMITS[channel] - link_len - tail_len
    title, description = _plain(title or ""), _plain(description or "")
    blocks, said = [], []

    def size(extra: str = "") -> int:
        return sum(utf16(b.replace("**", "")) + 2 for b in blocks) + utf16(extra)

    if clean(title) and utf16(title) <= limit:
        blocks.append("**%s**" % title)
        said.append(title)
    def take(md: str) -> None:
        nonlocal taken
        for paragraph in paragraphs(md):
            if taken >= BODY_TARGET:
                break
            kept: list[str] = []
            for s in sentences(paragraph):
                if not clean(s) or _CONTEXT.search(s) or s.endswith(":") or not s.endswith((".", "!", "?", "…", "»", ")")):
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
                said.extend(kept)

    taken = 0
    head, start = list(blocks), list(said)
    take(lead(body_md))
    if taken < LEAD_MIN:  # сути до первого подзаголовка нет: описание и первые абзацы всей статьи
        blocks[:], said[:], taken = head, start, 0
        if description and not _repeats(description, said) and all(clean(s) for s in sentences(description)) \
                and size(description) + 2 <= limit:
            blocks.append(description)
            said += sentences(description)
            taken = utf16(description)
        take(body_md)
    if not any(not b.startswith("**") for b in blocks):
        raise NoText("no_text")
    items: list[str] = []
    for h in inside(body_md):
        if size("\n".join([INSIDE.replace("**", ""), *items, "- " + h])) + 2 <= limit:
            items.append("- " + h)
    if len(items) >= 2:  # одна строка списком не выглядит
        blocks.append("\n".join([INSIDE, *items]))
    if size() + tail_len + link_len < MIN_LEN:
        raise NoText("no_text")
    return "\n\n".join([*blocks, tail])
