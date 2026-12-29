"""Анонс вышедшей статьи для канала клиента: сервер собирает его из текста самой статьи (решение 1272, #1131).

Нейросеть не вызывается (решение 3). Пост дает суть, за подробностями ведет на сайт (решение 1483): заголовок, ответ (вводная
часть статьи до первого подзаголовка), совет из раздела «Вывод» и подзаголовки списком «В статье». Вводной части нет или
она коротка: описание и первые обычные абзацы. Ни одного нового факта: все слова уже есть в согласованной статье.
Правила раздела 14.3 CONTENT-QUALITY.md: без сумм, призывов купить и рассказа о компании (promo.py), без посторонних
адресов; предложение, которое им не подходит, не берется, и абзац дальше не читается (следующее предложение без него теряет смысл). Текст с меткой
{{article_url}}, ссылку подставляет публикатор.
"""
import html
import re

from . import promo
from .marker import ARTICLE_URL_MARK

LIMITS = {"tg": 1000, "vk": 1500, "threads": 500}  # раздел 14.1: UTF-16 вместе со ссылкой
CARD_LINK = frozenset({"threads"})  # ссылка уходит карточкой под постом (threads_channel): в длину не входит
NO_INSIDE = frozenset({"threads"})  # 500 знаков нужны самому ответу, а не перечню разделов
MIN_LEN = 200
BODY_TARGET = 500  # набрали столько знаков текста статьи: анонс готов
TAIL = "Читать статью: " + ARTICLE_URL_MARK
TAILS = {"tg": "[Читать статью](%s)" % ARTICLE_URL_MARK}  # ссылка внутри слов: Telegram это умеет, ВКонтакте нет
LEAD_MIN = 150  # вводная часть короче сути не дает
ADVICE_MAX, ADVICE_SENTENCES = 260, 3  # совет из «Вывода»
INSIDE, INSIDE_MAX, INSIDE_LEN = "**В статье**", 4, 90
# подзаголовок, который читателю ленты ничего не обещает
_SERVICE = re.compile(r"(?:вывод|итог|заключени|источник|введени|коротко|частые вопрос|вопросы и ответ|содержани)|.*\bпомо(?:га|ч|ж|щ)", re.I)
# оговорка: совет, взятый без нее, меняет смысл
_CAVEAT = re.compile(r"\b(?:не|нельзя|но|однако|кроме|если|исключени\w*|только|осторожно)\b", re.I)
_TURN = re.compile(r"(?:но|однако|хотя(?!\s+бы)|зато|впрочем|правда(?=,)|тем\s+не\s+менее|а\s+вот|за\s+исключением|это\s+не\s+(?:относится|касается)|кроме(?!\s+того)|исключени\w*|(?:а\s+)?если)\b", re.I)  # оговорка к предложению перед ней
_IF = re.compile(r"(?:а\s+)?если\b", re.I)
_ADVICE = re.compile(r"(?:вывод\w*|итог\w*|заключение|коротко)\s*(?::.*)?$", re.I)
_ASSET = re.compile(r"таблиц|матриц|шаблон|чек-?лист|расчет|пример|сравнени", re.I)  # то, ради чего открывают статью

_LINK = re.compile(r"(?<!!)\[([^\]\[]*)\]\([^()\s]*(?:\s+\"[^\"]*\")?\)")
_NOT_PLAIN = re.compile(r"(?:\t| {2,})|\s*(?:#|\||>|[-*+•·▪–—]\s|\d+[.)]\s|```|~~~|<|!\[|\[|\{|:::)")  # заголовок, таблица, список, код, картинка, html
_ADDRESS = r"https?:|www\.|\bt\.me\b|(?<![\w.])[\w-]{2,}(?:\.[\w-]+)*\.[a-zа-я]{2,}(?!\w)"
_RESIDUE = re.compile(r"[\[\]{}<>*_`|@#\\]|" + _ADDRESS, re.I)
# в скобках один адрес: «каталог (вашсайт.ru/blog/)», предложение целое и без него. Есть другие слова, это может быть
# условие («кроме страниц вида …»): скобки остаются, и предложение с адресом не берется
_PAREN = re.compile(r"\s*\((?:см\.\s*|например,?\s*)?(?:https?://)?[\w-]+(?:\.[\w-]+)*\.[a-zа-я]{2,}(?:/[^()@\s]*)?\)", re.I)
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
                      r"|(?:пример|числ|строк|шаг|спис|раздел|абзац)\w* (?:выше|ниже)\b(?!\s+\d)|^(?:выше|ниже|дальше|далее)\b"
                      r"|(?:выше|ниже) (?:мы|я|привед|опис|разбер)|(?:таким образом|итак|поэтому|однако|кроме того)\b)", re.I)
_PHONE = re.compile(r"\+?\d[\d\s()\u00a0-]{8,}\d|\b\d{2,3}-\d{2}-\d{2}\b")
# точка после сокращения или инициала предложение не кончает
_SENTENCE = re.compile(r"(?<=[.!?…])\s+(?=[«\"(A-ZА-Я\d])")
_ABBR = re.compile(r"(?:^|[\s(«\"])(?:[А-ЯA-Zа-яa-z]|им|ул|рис|табл|стр|гл|ст|обл|тыс|млн|млрд|руб|см|др|пр|напр|соц|мин|макс|ок)\.$")


class NoText(ValueError):
    """Из статьи не набралось текста анонса: reason идет в журнал клиента (без текста статьи)."""


def utf16(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


# знаки Юникода, которые бывают эмодзи: с запасом (стрелки, фигуры, часы, ©, ™), но без кавычек, тире, № и ₽
_EMOJI = re.compile("[\u00a9\u00ae\u200d\u203c\u2049\u20e3\u2122\u2139\u2190-\u2bff\u3030\u303d\u3297\u3299\ufe0f"
                    "\U0001f000-\U0010ffff]")


def text_size(text: str) -> int:
    """Длина по правилу Threads: эмодзи считаются байтами UTF-8, остальное знаками. Считаем не меньше, чем площадка."""
    return len(_EMOJI.sub(lambda m: "-" * len(m[0].encode("utf-8")), text))


def _plain(text: str) -> str:
    """Абзац без разметки: ссылка остается своим текстом, выделение снимается."""
    text = _LINK.sub(r"\1", html.unescape(text))
    text = re.sub(r"(\*\*|__)(.+?)\1", r"\2", text)
    text = re.sub(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])", r"\1", text)
    text = re.sub(r"`([^`\n]*)`", r"\1", text)
    return _PAREN.sub("", re.sub(r"\s+", " ", text)).strip()


def clean(sentence: str, brand: re.Pattern | None = None, *, title: bool = False) -> bool:
    """Предложение годится для анонса: без адресов, остатков разметки, сумм, цен с числом, рекламы, имени компании и телефонов.
    В заголовке статьи сомнительное слово («Лучшие способы замера») это тема: его согласовал человек, без него пост безымянный.
    Рассказ о себе («Почему наши кухни лучшие») не тема и в заголовке."""
    return bool(sentence) and not (
        _RESIDUE.search(sentence) or _MONEY.search(sentence) or _BUY.search(sentence) or _PHONE.search(sentence)
        or promo.AD.search(sentence) or (promo.SELF if title else promo.MAYBE).search(sentence) or (brand is not None and brand.search(sentence))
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


def _fits_feed(sentence: str, brand: re.Pattern | None = None) -> bool:
    """Целое предложение, понятное без соседних мест статьи."""
    return clean(sentence, brand) and not _CONTEXT.search(sentence) and sentence.endswith((".", "!", "?", "…", "»", ")"))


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


def sections(body_md: str) -> tuple[str, list[tuple[str, str]]]:
    """Вводная часть (все до первого подзаголовка) и разделы второго уровня: (подзаголовок без разметки, текст)."""
    text = re.sub(r"(?ms)^[ \t]*(```|~~~).*?(?:^[ \t]*\1[^\n]*$|\Z)", "", (body_md or "").replace("\r\n", "\n").replace("\r", "\n"))
    lead = re.split(r"(?m)^#{2,6}[ \t]", text, maxsplit=1)[0]
    parts = re.split(r"(?m)^##[ \t]+(.+)$", text)
    return lead, [(_plain(h[:500]).rstrip("# ").strip(), t) for h, t in zip(parts[1::2], parts[2::2], strict=True)]


def inside(heads: list[str], brand: re.Pattern | None = None) -> list[str]:
    """Подзаголовки статьи для списка «В статье»: до четырех, в порядке статьи, таблицы и шаблоны не теряются."""
    heads = [h.rstrip(".:") for h in heads if h and utf16(h) <= INSIDE_LEN and clean(h, brand) and not _SERVICE.match(h)
             and not _CONTEXT.search(h)]
    heads = list(dict.fromkeys(heads))
    best = sorted(range(len(heads)), key=lambda i: (not _ASSET.search(heads[i]), i))[:INSIDE_MAX]
    return [heads[i] for i in sorted(best)]


def advice(parts: list[tuple[str, str]], said: list[str], brand: re.Pattern | None = None) -> str:
    """Что сделать читателю: первые предложения раздела «Вывод», если они не повторяют сказанное."""
    for head, text in reversed(parts):
        if _ADVICE.match(head):
            # только абзац, с которого раздел начинается: после пропущенного списка он говорил бы о нем
            start = re.split(r"\n[ \t]*\n", text.strip(), maxsplit=1)[0]
            kept: list[str] = []
            for s in sentences(next(iter(paragraphs(start)), "")):
                if len(kept) == ADVICE_SENTENCES or not _fits_feed(s, brand) or _repeats(s, said) \
                        or utf16(" ".join([*kept, s])) > ADVICE_MAX:
                    if _CAVEAT.search(s) or _TURN.match(s):  # отброшена оговорка к взятому: совета нет
                        return ""
                    break
                kept.append(s)
            return " ".join(kept)
    return ""


def build(title: str, description: str, body_md: str, channel: str, *, link_len: int, brand: re.Pattern | None = None,
          reserve: int = 0) -> str:
    """Текст анонса с одной меткой {{article_url}}. link_len: длина готовой ссылки с метками (UTF-16).
    reserve: сколько знаков оставить призыву клиента (post_calls.py).
    brand: имя компании (promo.brand_of), о ней анонс молчит."""
    tail = TAILS.get(channel, TAIL)
    # адрес, спрятанный в словах, в длину поста не входит
    tail_len = utf16(TAIL.replace(ARTICLE_URL_MARK, "")) if tail == TAIL else utf16(_plain(tail))
    if tail == TAIL and channel not in CARD_LINK:
        tail_len += link_len
    limit = LIMITS[channel] - tail_len - reserve
    title, description = _plain(title or ""), _plain(description or "")
    lead, parts = sections(body_md)
    blocks: list[str] = []
    said: list[str] = []
    taken = 0

    measure = text_size if channel == "threads" else utf16  # Threads считает эмодзи байтами

    def size(extra: str = "") -> int:
        return sum(measure(b.replace("**", "")) + 2 for b in blocks) + measure(extra)

    def take(md: str) -> None:
        nonlocal taken
        for paragraph in paragraphs(md):
            if taken >= BODY_TARGET:
                break
            kept: list[str] = []
            for s in sentences(paragraph):
                if _repeats(s, said) and _fits_feed(s, brand):
                    if kept:
                        break
                    continue
                if not _fits_feed(s, brand) or taken >= BODY_TARGET or size(" ".join([*kept, s])) + 2 > limit:
                    lost = s
                    # отброшена оговорка: без нее предложение перед ней говорит другое. Два «если» подряд это перечень
                    while kept and _TURN.match(lost) and not (_IF.match(lost) and _IF.match(kept[-1])):
                        lost = kept.pop()
                        taken -= utf16(lost) + 1
                    break
                kept.append(s)
                taken += utf16(s) + 1
            if kept:
                blocks.append(" ".join(kept))
                said.extend(kept)

    if clean(title, brand, title=True) and measure(title) <= limit:
        blocks.append("**%s**" % title)
        said.append(title)
    head, start = list(blocks), list(said)
    take(lead)
    if taken < LEAD_MIN:  # сути до первого подзаголовка нет: описание и первые абзацы всей статьи
        blocks[:], said[:], taken = head, start, 0
        if description and not _repeats(description, said) and all(clean(s, brand) for s in sentences(description)) \
                and size(description) + 2 <= limit:
            blocks.append(description)
            said += sentences(description)
            taken = utf16(description)
        take(body_md)
    if not any(not b.startswith("**") for b in blocks):
        raise NoText("no_text")
    todo = advice(parts, said, brand)
    if todo and size(todo) + 2 <= limit:
        blocks.append(todo)
    items: list[str] = []
    for h in inside([h for h, _ in parts], brand) if channel not in NO_INSIDE else ():
        if size("\n".join([INSIDE.replace("**", ""), *items, "- " + h])) + 2 <= limit:
            items.append("- " + h)
    if len(items) >= 2:  # одна строка списком не выглядит
        blocks.append("\n".join([INSIDE, *items]))
    if size() + tail_len < MIN_LEN:
        raise NoText("no_text")
    return "\n\n".join([*blocks, tail])
