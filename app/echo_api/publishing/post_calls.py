"""Призыв клиента в конце поста соцсети («Вопросы можно задать в боте @kuhni_bot»): docs/SOCIAL-POSTS.md, раздел 1б.

Клиент пишет строку сам, для одного поста или сразу для всех в этой сети. Нейросеть ее не видит и не меняет: сервер ставит
строку перед ссылкой на статью, одинаково в карточке, при отправке и в тексте для ручной публикации. Хранится отдельно от
текста поста (post_call): новый текст статьи или поста призыв не стирает, а в репозиторий статей контакты клиента не уходят.
С чем пост ушел или выдан человеку, записано в publication.call_text.
Реклама не проходит: скидки, цены и «купите» запрещены во всех сетях (без пометки erid это нарушение), в Telegram и Threads
еще и рассказ об услугах. Не помещается в предел площадки: пост уходит без призыва, карточка говорит об этом заранее.
"""
import re
import unicodedata
import uuid
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from echo_api import telegram_publisher
from echo_api.models import PostCall

from . import promo
from .announce import _BIG, _MONEY, _PHONE, LIMITS, text_size, utf16
from .marker import ARTICLE_URL_MARK, host_belongs
from .threads_channel import split_link
from .vk_channel import plain_text

MAX_CALL = 200  # знаков UTF-16: это строка, а не второй пост
# куда можно позвать: мессенджеры и соцсети, которые не под запретом, и свой сайт
HOSTS = frozenset({"t.me", "telegram.me", "vk.com", "m.vk.com", "vk.ru", "vk.me", "max.ru", "ok.ru", "m.ok.ru",
                   "dzen.ru"})

# зона любая: у сайта клиента бывает и «.москва», а чужой адрес в любой зоне станет ссылкой
_ADDRESS = re.compile(r"(?:(\w+)://)?((?:[\w-]+\.)+(?:[a-z][a-z0-9-]+|[^\W\d_]{2,}))(?![\w-])(?::\d+)?(?:[/?#]\S*)?", re.I)
_STRANGE = re.compile(r"://|(?:\d{1,3}\.){3}\d")  # адрес без имени: «http://1.2.3.4»
_GLUED = re.compile(r"((?<=[а-яё])|(?<![\w.-])\d+)\.(?=[А-ЯЁ])|(?<![\w.-])(\d+)\.(?=[а-яё])")  # «Здравствуйте.Пишите», «1.пишите»
_MENTION = re.compile(r"(?<![\w.@/])@[A-Za-z]\w{3,31}(?![\w@.]*@)")
_MARKUP = re.compile(r"[\[\]{}<>*`|\\]|://\s")
_BIDI = re.compile("[\u200e\u200f\u202a-\u202e\u2066-\u2069]")
# продажа: такой пост нужно помечать как рекламу, поэтому ее нет ни в одной сети
_SALE = re.compile(
    r"\b(?:\w*скид(?:к|ок|оч)|промокод|купон|распродаж|(?:промо)?акци(?:я|и|ю|ей|ям|ях)\b|акционн|рассрочк|к[эе]шб[эе]к"
    r"|(?:по)?дар(?:им|ок|к[аиоу])|бонус|бесплат(?:н|ен)|даром\b|дешев|недорог|выгодн|купи|покупай|покупк|приобре"
    r"|закаж|заказать|заказыва|(?<!по )(?<!про )(?<!о )заказы?\s+(?:\w+\s+)?(?:в|через|на|у|тут|здесь|принима\w+)\b"
    r"|принима\w+\s+(?:\w+\s+)?заказ|розыгр|разыгр|лотере|приз(?:ы|ов|ам)?\b|(?:сдела|оформ)\w*\s+(?:\w+\s+)?заказ"
    r"|успе(?:й|вай)|только\s+(?:сегодня|сейчас|до)\b"
    r"|спецпредложени|специальн\w+\s+предложени|(?:остав|отправ)\w*\s+(?:\w+\s+)?заявк|цен(?:а|ы|у|е|ой|ам|ами|ах)?\b|расценк"
    r"|стоимост|прайс|тариф|лучш(?:ий|ая|ее|ие|их|его|ую|им|ими)\b)|\d\s*%", re.I)
# рассказ о своих услугах: во ВКонтакте можно, в Telegram и Threads нет (promo.SELLS)
_PITCH = re.compile(
    r"\b(?:наш\w{0,3}\s+(?:\w+\s+)?(?:сервис|компани|услуг|продукт|товар|магазин|салон|офис|шоурум|склад|студи|мастерск)"
    r"|(?:с?делаем|оказываем|поможем|помогаем|предлагаем|выполн(?:яем|им)|изготов(?:им|ляем)|производим|подберем"
    r"|настроим|подключим|гарантируем|продаем|приглашаем|(?:собер|установ|подбер|постро|изготов|сдела)(?:ут|ят|ют)"
    r"|начните\s+с|на\s+заказ|под\s+ключ|от\s+производителя)\b|продаж|мы\s+производител|запиш|запис(?:ь|аться|ывайтесь)\b|при(?:ходите|езжайте)|ждем\s+вас)", re.I)


# латинские буквы, неотличимые от русских
_LOOKALIKE = str.maketrans("aceopxykABCEHKMOPTXY", "асеорхукАВСЕНКМОРТХУ")


class CallError(ValueError):
    """Призыв не подходит: code идет в ответ маршрута, слова для человека в кабинете."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def unglue(text: str) -> str:
    """Забытый пробел после точки, а не адрес: «Здравствуйте.Пишите»."""
    return _GLUED.sub(lambda m: (m[1] or m[2] or "") + ". ", text)


def clean(text: str, channel: str, site_url: str) -> str:
    """Призыв одной строкой или CallError."""
    text = " ".join(_BIDI.sub("", unicodedata.normalize("NFC", text)).split())
    text = re.sub(r"^(?:[-•–—]\s+)+", "", text)  # «- » в начале строки Telegram показал бы пунктом списка
    text = unglue(text)
    if not any(ch.isalpha() for ch in text):
        raise CallError("call_empty")
    if len(text) > MAX_CALL:
        raise CallError("call_long")
    # до подсчета длины UTF-16: одиночный суррогат она не переживет
    if _MARKUP.search(text) or any(unicodedata.category(ch) in ("Cc", "Cs", "Co", "Cn") for ch in text):
        raise CallError("call_symbols")
    if utf16(text) > MAX_CALL:
        raise CallError("call_long")
    addresses, mentions = list(_ADDRESS.finditer(text)), _MENTION.findall(text)
    rest = _MENTION.sub(" ", _ADDRESS.sub(" ", text))
    if "@" in rest or any(text[:m.start()].endswith("@") for m in addresses) or _PHONE.search(rest):
        raise CallError("call_contact")  # почта или телефон
    if mentions and channel != "tg":
        raise CallError("call_mention")  # «@имя» в других сетях станет упоминанием чужой страницы
    if len(addresses) + len(mentions) > 1:
        raise CallError("call_links")
    for m in addresses:
        if (m[1] or "https").lower() not in ("http", "https") or not _own(m[2], site_url):
            raise CallError("call_link")
    if _STRANGE.search(rest):
        raise CallError("call_link")
    # слова проверяем без невидимых знаков, ударений, «ё» и латиницы внутри русских слов: иначе «дешёвле»,
    # «ски\u200bдка» и «Cкидка» с латинской «C» прошли бы
    said = "".join(ch for ch in unicodedata.normalize("NFKC", rest) if unicodedata.category(ch) not in ("Cf", "Mn"))
    said = said.replace("ё", "е").replace("Ё", "Е")
    said = re.sub(r"\w*[а-яА-Я]\w*", lambda m: m[0].translate(_LOOKALIKE), said)
    # «№» NFKC превращает в «No», поэтому «№1» ищем и в исходном тексте
    if _SALE.search(said) or _MONEY.search(said) or _BIG.search(said) or promo.BOAST.search(said) or promo.BOAST.search(rest):
        raise CallError("call_sale")
    if channel not in promo.SELLS and _PITCH.search(said):
        raise CallError("call_pitch")
    return text


def _own(host: str, site_url: str) -> bool:
    host = host.lower().removeprefix("www.")
    if host in HOSTS:
        return True
    try:
        host = host.encode("idna").decode()
    except UnicodeError:
        return False
    return host_belongs("https://" + host, site_url)


# ---------- хранение ----------


def _row(db: Session, client_id, channel: str, article_id) -> PostCall | None:
    """Призыв этого поста (article_id) или общий для сети (None)."""
    return db.scalar(select(PostCall).where(
        PostCall.client_id == client_id, PostCall.channel == channel,
        PostCall.article_id.is_(None) if article_id is None else PostCall.article_id == article_id)
        .execution_options(populate_existing=True))


def common(db: Session, client_id, channel: str) -> str:
    """Призыв, который стоит во всех постах сети. Пусто: такого нет."""
    row = _row(db, client_id, channel, None)
    return row.text if row is not None else ""


def text_for(db: Session, client_id, article_id, channel: str) -> str:
    """Призыв, с которым пост уйдет: свой, а без него общий."""
    row = _row(db, client_id, channel, article_id)
    return row.text if row is not None else common(db, client_id, channel)


def last(db: Session, client_id, channel: str) -> str:
    """Прошлый призыв клиента в этой сети: подставить в новый, чтобы не писать заново."""
    return db.scalar(select(PostCall.text).where(
        PostCall.client_id == client_id, PostCall.channel == channel, PostCall.text != "")
        .order_by(PostCall.updated_at.desc(), PostCall.id).limit(1)) or ""


def put(db: Session, client_id, article_id, channel: str, text: str, *, user_id, now: datetime) -> None:
    """Записать призыв поста или общий (article_id None). Пустой текст у поста значит «без призыва, даже если есть общий»."""
    row = _row(db, client_id, channel, article_id)
    if row is None:
        row = PostCall(id=uuid.uuid4(), client_id=client_id, article_id=article_id, channel=channel)
        db.add(row)
    row.text, row.updated_by, row.updated_at = text, user_id, now
    db.flush()


def drop(db: Session, client_id, article_id, channel: str) -> None:
    db.execute(delete(PostCall).where(
        PostCall.client_id == client_id, PostCall.channel == channel,
        PostCall.article_id.is_(None) if article_id is None else PostCall.article_id == article_id))


# ---------- текст поста ----------


def attach(body: str, call: str, channel: str, link: str) -> tuple[str, bool]:
    """(текст поста с призывом, поместился ли он). Призыв стоит отдельным абзацем перед ссылкой на статью: в Threads
    ссылка в конце уходит карточкой, поэтому последней остается она. link: ссылка статьи, нужна для длины."""
    if not call:
        return body, True
    parts = re.split(r"\n[ \t]*\n", body.strip())
    at = len(parts) - 1 if ARTICLE_URL_MARK in parts[-1] else len(parts)  # ссылка внутри текста: призыв последним
    if at < len(parts):
        head, _, tail = parts[at].rpartition("\n")
        if head and ARTICLE_URL_MARK in tail and not head.rstrip().endswith(":"):
            parts[at:] = [head, tail]  # ссылка последней строкой абзаца: призыв между абзацем и ссылкой
            at += 1
        elif at and parts[at - 1].rstrip().endswith(":"):
            at -= 1  # «Вся таблица здесь:» и ссылку не разрываем
    out = "\n\n".join([*parts[:at], call, *parts[at:]])
    return (out, True) if _fits(out.replace(ARTICLE_URL_MARK, link), channel, link) else (body, False)


def _fits(text: str, channel: str, link: str) -> bool:
    """Примет ли площадка такой текст: те же меры, что у ее адаптера."""
    try:
        if channel == "tg":
            telegram_publisher.prepare_text(text, link)
            return True
        if channel == "threads":
            return text_size(split_link(plain_text(text), link)[0]) <= LIMITS[channel]
        return utf16(plain_text(text)) <= LIMITS["vk"]
    except (ValueError, telegram_publisher.PostError):
        return False
