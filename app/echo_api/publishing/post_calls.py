"""Призыв клиента в конце поста соцсети («Вопросы можно задать в боте @kuhni_bot»): docs/SOCIAL-POSTS.md, раздел 1б.

Клиент пишет строку сам, для одного поста или сразу для всех в этой сети. Нейросеть ее не видит и не меняет: сервер ставит
строку перед ссылкой на статью, одинаково в карточке, при отправке и в тексте для ручной публикации. Хранится отдельно от
текста поста (post_call): новый текст статьи или поста призыв не стирает, а в репозиторий статей контакты клиента не уходят.
С чем пост ушел или выдан человеку, записано в publication.call_text.
Подпись под именем сохраняется шаблоном (call_template), у каждой сети свои. Правило сети одно: ставить текст в каждый, каждый
третий или каждый пятый пост (строка post_call без статьи, столбец every). Номер поста это число уже вышедших в сети плюс
один, он записан в publication.post_number при первой отправке: повтор того же поста номер не меняет. Своя подпись поста и «без подписи» важнее правила.
Реклама не проходит: скидки, цены и «купите» запрещены во всех сетях (без пометки erid это нарушение), в Telegram и Threads
еще и рассказ об услугах. Не помещается в предел площадки: пост уходит без призыва, карточка говорит об этом заранее.
"""
import re
import unicodedata
import uuid
from datetime import datetime, timedelta

from sqlalchemy import String, and_, cast, delete, func, literal, or_, select, tuple_, update
from sqlalchemy.orm import Session, aliased

from echo_api import service_topics, telegram_publisher
from echo_api.models import Article, AuditLog, CallTemplate, ChannelAutopost, PostCall, Publication
from echo_api.models import now as clock

from . import promo
from .announce import _BIG, _MONEY, _PHONE, CARD_LINK, LIMITS, text_size, utf16
from .marker import ARTICLE_URL_MARK, host_belongs
from .threads_channel import split_link
from .vk_channel import plain_text

EVERY = (1, 3, 5)  # в каждый, каждый третий, каждый пятый пост
MAX_TEMPLATES, MAX_NAME = 20, 45
LATE = timedelta(days=7)  # статья вышла раньше, а поста нет: его уже не будет (crosspost.WINDOW)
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
# цена и выгода: устареют раньше статьи, поэтому их нет и на сайте
_DEAL = re.compile(
    r"\b(?:\w*скид(?:к|ок|оч)|промокод|купон|распродаж|(?:промо)?акци(?:я|и|ю|ей|ям|ях)\b|акционн|рассрочк|к[эе]шб[эе]к"
    r"|(?:по)?дар(?:им|ок|к[аиоу])|бонус|бесплат(?:н|ен)|даром\b|дешев|недорог|выгодн|розыгр|разыгр|лотере|приз(?:ы|ов|ам)?\b"
    r"|только\s+(?:сегодня|сейчас|до)\b|спецпредложени|специальн\w+\s+предложени|цен(?:а|ы|у|е|ой|ам|ами|ах)?\b|расценк"
    r"|стоимост|прайс|тариф|лучш(?:ий|ая|ее|ие|их|его|ую|им|ими)\b)|\d\s*%", re.I)
# продажа: такой пост нужно помечать как рекламу, поэтому ее нет ни в одной сети. На своем сайте «закажите» можно
_SALE = re.compile(
    r"\b(?:купи|покупай|покупк|приобре"
    r"|закаж|заказать|заказыва|(?<!по )(?<!про )(?<!о )заказы?\s+(?:\w+\s+)?(?:в|через|на|у|тут|здесь|принима\w+)\b"
    r"|принима\w+\s+(?:\w+\s+)?заказ|(?:сдела|оформ)\w*\s+(?:\w+\s+)?заказ"
    r"|успе(?:й|вай)|(?:остав|отправ)\w*\s+(?:\w+\s+)?заявк)", re.I)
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
    if _DEAL.search(said) or _MONEY.search(said) or _BIG.search(said) or promo.BOAST.search(said) or promo.BOAST.search(rest):
        raise CallError("call_deal" if channel == "site" else "call_sale")
    if channel == "site":  # о своих услугах и заказе свой сайт говорит свободно
        return text
    if _SALE.search(said):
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


def rule(db: Session, client_id, channel: str) -> PostCall | None:
    """Правило сети: какой призыв и в каждый какой пост ставить. None: сам не ставится."""
    return _row(db, client_id, channel, None)


def common(db: Session, client_id, channel: str) -> str:
    """Призыв, который сеть ставит сама. Пусто: такого нет."""
    row = rule(db, client_id, channel)
    return row.text if row is not None else ""


def text_for(db: Session, client_id, article_id, channel: str, *, sending: bool = False) -> str:
    """Призыв, с которым пост уйдет: свой, а без него по правилу сети. sending: пост уходит сейчас, номер точный; иначе
    номер по плану (`number`)."""
    row = _row(db, client_id, channel, article_id)
    if row is not None:
        return row.text
    row = rule(db, client_id, channel)
    if row is None or row.every > 1 and number(db, client_id, article_id, channel, sending=sending) % row.every:
        return ""
    return row.text


def own(db: Session, client_id, article_id, channel: str) -> str | None:
    """Своя подпись этого поста. Пусто: решено выйти без подписи. None: своего решения нет, действует правило сети."""
    row = _row(db, client_id, channel, article_id)
    return row.text if row is not None else None


def longest_for(db: Session, client_id, article_id, channel: str) -> str:
    """Призыв, под который посту оставляют место: номер поста еще может сдвинуться, поэтому правило считаем сработавшим."""
    row = _row(db, client_id, channel, article_id)
    return row.text if row is not None else common(db, client_id, channel)


def _slot(channel: str) -> tuple[str, str]:
    """(канал строки публикации, столбец номера). Дзен берет статью с сайта, его номер в строке сайта (page_call.py)."""
    return ("site", "feed_number") if channel == "dzen" else (channel, "post_number")


def _issued(pub, column: str):
    """Пост ждет, а номер у него уже есть: текст выдан человеку или площадка разово отказала и он уйдет снова. Номер за ним."""
    return and_(pub.status == "pending", getattr(pub, column).is_not(None))


def number(db: Session, client_id, article_id, channel: str, *, sending: bool = False) -> int:
    """Который это пост в сети. Считаем разные посты, которые вышли, уходят, могли уйти или выданы человеку. Номер, с которым
    пост уже отправляли, остается за ним, если площадка его не отвергла и номер с тех пор не занял другой пост. Пока пост не
    уходит, добавляем те, что по плану выйдут раньше: клиент видит номер заранее, он уточнится в день выхода."""
    row, column = _slot(channel)
    numbered = getattr(Publication, column)
    here = and_(Publication.client_id == client_id, Publication.channel == row)
    if channel == "dzen":  # статьи, вышедшие до того, как Дзен принял ленту, не считаем
        here = and_(here, numbered.is_not(None))
    sent = or_(Publication.status.in_(("published", "publishing", "unknown", "awaiting")), Publication.maybe_posted.is_(True),
               _issued(Publication, column))
    others = select(func.count(), func.max(numbered)).where(here, Publication.article_id != article_id, sent)
    count, top = db.execute(others).one()
    mine_no = db.scalar(select(numbered).where(here, Publication.article_id == article_id))
    if mine_no is not None and not db.scalar(others.where(numbered == mine_no).with_only_columns(func.count())):
        return mine_no
    out = max(count, top or 0)
    if sending:
        return out + 1
    site, own = aliased(Publication), aliased(Publication)
    since = db.scalar(select(ChannelAutopost.since).where(  # вышедшее раньше разрешения само в канал не уйдет
        ChannelAutopost.client_id == client_id, ChannelAutopost.channel == channel))
    fresh = max(clock() - LATE, since) if since is not None else clock() - LATE
    when = func.coalesce(site.published_at, Article.publish_after)
    closed = select(AuditLog.id).where(
        AuditLog.client_id == client_id, AuditLog.object_id == cast(Article.id, String),
        AuditLog.action.in_(("channel_declined", "announce_skipped")),
        AuditLog.detail["channel"].as_string() == channel).correlate(Article).exists()
    rows = (select(Article.id, Article.created_at, when.label("at")).outerjoin(site, and_(site.article_id == Article.id, site.channel == "site"))
            .where(Article.client_id == client_id))
    mine = db.execute(rows.where(Article.id == article_id)).first()
    if mine is None:
        return out + 1
    # Только для сравнения в SQL. При чтении datetime.max в зоне UTC+3 получился бы год 10000.
    far = datetime.max.replace(tzinfo=clock().tzinfo)
    waiting = rows.add_columns(Article.slug, Article.segment, own.id.label("own")).outerjoin(own, and_(own.article_id == Article.id, own.channel == row)).where(
        Article.id != article_id, Article.withdrawn_at.is_(None), Article.source == "import",
        Article.status.in_(("in_review", "approved")), tuple_(func.coalesce(when, far), Article.created_at, Article.id) < tuple_(
            literal(mine.at or far), literal(mine.created_at), literal(mine.id)),
        or_(own.id.is_(None), and_(own.status == "pending", own.maybe_posted.is_(False), ~_issued(own, column))),
        or_(site.published_at.is_(None), site.published_at >= fresh), ~closed)
    ahead = db.execute(waiting).all()
    # из страниц под отрасль и услугу поста нет, пока его не написал автор, а лента Дзена не берет их совсем
    offers = service_topics.offer_ids(db, client_id, ahead)
    return out + sum(a.id not in offers or channel != "dzen" and a.own is not None for a in ahead) + 1


def last(db: Session, client_id, channel: str) -> str:
    """Прошлый призыв клиента в этой сети: подставить в новый, чтобы не писать заново."""
    return db.scalar(select(PostCall.text).where(
        PostCall.client_id == client_id, PostCall.channel == channel, PostCall.text != "")
        .order_by(PostCall.updated_at.desc(), PostCall.id).limit(1)) or ""


def put(db: Session, client_id, article_id, channel: str, text: str, *, user_id, now: datetime, every: int = 1,
        template_id=None) -> None:
    """Записать призыв поста или правило сети (article_id None; template_id: какая подпись его ставит). Пустой текст у поста значит «без призыва, даже если есть общий»."""
    row = _row(db, client_id, channel, article_id)
    if row is None:
        row = PostCall(id=uuid.uuid4(), client_id=client_id, article_id=article_id, channel=channel)
        db.add(row)
    row.text, row.every, row.updated_by, row.updated_at = text, every, user_id, now
    db.flush()
    if article_id is None:
        _named(db, client_id, channel, template_id)


def _named(db: Session, client_id, channel: str, template_id) -> None:
    """Отметить подпись, которую ставит правило сети. None: такой нет, правило выключено или написано прямо в посте."""
    mine = and_(CallTemplate.client_id == client_id, CallTemplate.channel == channel)
    db.execute(update(CallTemplate).where(mine, CallTemplate.in_rule).values(in_rule=False))
    if template_id is not None:
        db.execute(update(CallTemplate).where(mine, CallTemplate.id == template_id).values(in_rule=True))


def templates(db: Session, client_id, channel: str) -> list[CallTemplate]:
    return list(db.scalars(select(CallTemplate).where(CallTemplate.client_id == client_id, CallTemplate.channel == channel)
                           .order_by(CallTemplate.created_at, CallTemplate.id).execution_options(populate_existing=True)))


def _uuid(raw: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


def save_template(db: Session, client_id, channel: str, template_id: str | None, name: str, text: str, every: int, *,
                  user_id, now: datetime) -> CallTemplate:
    """Сохранить подпись под именем и решить, ставить ли ее самой. every 0: только вручную. Правило у сети одно: новое
    заменяет прежнее, а «вручную» выключает его, только если стояла эта подпись (у правила, поставленного прямо в посте,
    имени нет: узнаем его по тексту). text уже проверен clean."""
    name = " ".join(name.split())
    if not name or len(name) > MAX_NAME or not name.isprintable():
        raise CallError("template_name")
    if every not in (0, *EVERY):
        raise CallError("call_every")
    have = templates(db, client_id, channel)
    row = next((t for t in have if t.id == _uuid(template_id)), None) if template_id is not None else None
    if template_id is not None and row is None:
        raise CallError("template_gone")
    if any(t.name.casefold() == name.casefold() and t is not row for t in have):
        raise CallError("template_twice")
    if row is None:
        if len(have) >= MAX_TEMPLATES:
            raise CallError("template_limit")
        row = CallTemplate(id=uuid.uuid4(), client_id=client_id, channel=channel, created_at=now)
        db.add(row)
    row.name, row.text = name, text
    db.flush()
    now_rule, named = rule(db, client_id, channel), any(t.in_rule for t in have)
    if every:
        put(db, client_id, None, channel, text, user_id=user_id, now=now, every=every, template_id=row.id)
    elif now_rule is not None and (row.in_rule or not named and now_rule.text == text):
        drop(db, client_id, None, channel)
    return row


def delete_template(db: Session, client_id, channel: str, template_id: str) -> bool:
    """Удалить подпись. Стояла сама: правило выключается. Подписи, уже поставленные в отдельные посты, остаются."""
    wanted = _uuid(template_id)
    if any(t.id == wanted and t.in_rule for t in templates(db, client_id, channel)):
        drop(db, client_id, None, channel)
    return wanted is not None and db.scalar(delete(CallTemplate).where(
        CallTemplate.id == wanted, CallTemplate.client_id == client_id, CallTemplate.channel == channel)
        .returning(CallTemplate.id)) is not None


def drop(db: Session, client_id, article_id, channel: str) -> None:
    db.execute(delete(PostCall).where(
        PostCall.client_id == client_id, PostCall.channel == channel,
        PostCall.article_id.is_(None) if article_id is None else PostCall.article_id == article_id))
    if article_id is None:
        _named(db, client_id, channel, None)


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


def size(text: str, channel: str, link: str) -> int:
    """Длина готового поста (со ссылкой на месте метки) так, как ее считает площадка: предел сравнивают с ней."""
    if channel == "threads":
        return text_size(split_link(plain_text(text), link)[0])
    if channel == "tg":  # адрес спрятан в словах
        return utf16(re.sub(r"\[([^\]\[]*)\]\([^()\s]*\)", r"\1", text).replace("**", ""))
    return utf16(plain_text(text))


def room(call: str, channel: str, link: str) -> int:
    """Сколько знаков площадки займут призыв и ссылка: столько же остается сверх текста поста."""
    taken = text_size(call) if channel == "threads" else utf16(call)
    return (taken + 2 if call else 0) + (utf16(link) if channel not in CARD_LINK and channel != "tg" else 0)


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
