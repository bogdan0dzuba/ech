"""Подпись статьи: своя на сайте и своя в Дзене (Issue #1954, docs/SOCIAL-POSTS.md, раздел 1б).

Правила, шаблоны и счет те же, что у постов (post_calls.py). Текст статьи подпись не меняет: ее добавляет площадка при
выходе, после согласованного текста, поэтому хеш и согласие прежние. Дзен забирает статьи лентой с сайта и своей строки
публикации не имеет: его подпись и номер записаны в строке сайта (feed_call_text, feed_number).

Подпись сайта в Дзен попасть не должна. Блог на поддомене собирает ленту из текста без подписи. На WordPress подпись
обернута комментариями, их вырезает плагин с версии 1.8.0; плагин старше, а канал в Дзене есть: статья выходит без
подписи. В файле статьи в репозитории подпись стоит последним абзацем после черты, ее убирает site/lib/dzen.mjs.
"""
import html
import re
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import service_topics
from echo_api.models import Article, Client, Publication, Site

from . import post_calls

SITE, DZEN = PAGES = ("site", "dzen")
_MD = re.compile(r"([\\`*_\[\]<>#+!~|&$%:-])")


def feed(db: Session, client_id) -> str:
    """Кто ставит подпись в ленту, которую принял Дзен: blog (блог на поддомене), plugin (WordPress), repo (наш файл в
    репозитории сайта) или пусто: Дзен ленту не принял либо собирает ее не Echo AI."""
    from echo_api import dzen_feed, dzen_repo, dzen_setup  # по месту: они сами читают подключение публикации

    client = db.get(Client, client_id)
    if client is None or not dzen_setup.accepted(db, client):
        return ""
    url, managed, _ = dzen_feed.place(db, client_id)
    if managed:
        return "blog"
    return "plugin" if dzen_feed.by_plugin(db, client_id, url) is not None else "repo" if dzen_repo.feeds(
        db, client_id) else ""


def shared(db: Session, client_id) -> bool:
    """Ленту, которую принял Дзен, собирает сам сайт клиента: его подпись попадет и туда, развести их нечем."""
    from echo_api import dzen_setup

    client = db.get(Client, client_id)
    return client is not None and dzen_setup.accepted(db, client) and not feed(db, client_id)


def clean(db: Session, client_id, channel: str, text: str) -> str:
    """post_calls.clean для подписи этой площадки. Подпись сайта, которую возьмет и Дзен, проходит по правилам Дзена."""
    site = db.scalar(select(Site.url).where(Site.client_id == client_id)) or ""
    return post_calls.clean(text, DZEN if channel == SITE and shared(db, client_id) else channel, site)


def channels(db: Session, client_id) -> tuple[str, ...]:
    """Чьи подписи настраивают: сайт, а у принятой ленты еще и Дзен."""
    return PAGES if feed(db, client_id) else (SITE,)


def _by_plugin(db: Session, client_id) -> bool:
    """Подписи сайта и Дзена разводит плагин WordPress: канал в Дзене есть, статьи выходят в WordPress."""
    from echo_api import publish_connection

    client = db.get(Client, client_id)
    return client is not None and client.dzen_url is not None \
        and publish_connection.status(db, client_id)["kind"] == "wordpress"


def _in_feed(db: Session, art: Article, pub: Publication | None, via: str) -> bool:
    """Страница под отрасль или услугу это предложение: в ленту она не идет (site/lib/client-blog.mjs, feedPosts; для
    плагина off_feed; для файла в репозитории dzen_repo.build). Статьи, которую вставил человек, в ленте нет: ленты
    берут только выпущенное Echo AI."""
    if pub is not None and pub.mode == "manual":
        return False
    return via in ("plugin", "blog", "repo") and not service_topics.is_offer(db, art)


def stamp(db: Session, art: Article, pub: Publication) -> dict:
    """Подписи и номера, с которыми статья уходит сейчас: столбцы строки сайта. Прошлая попытка могла дойти до сайта
    (запись, запрос на слияние): подпись остается той, что ушла тогда. Отказ известен (запрос закрыли): берем нынешнюю."""
    if pub.post_number is not None and pub.maybe_posted:
        return {k: getattr(pub, k) for k in ("call_text", "post_number", "feed_call_text", "feed_number")}
    out = {"call_text": post_calls.text_for(db, art.client_id, art.id, SITE, sending=True) or None,
           "post_number": post_calls.number(db, art.client_id, art.id, SITE, sending=True),
           "feed_call_text": None, "feed_number": None}
    if _in_feed(db, art, pub, feed(db, art.client_id)):
        out["feed_call_text"] = post_calls.text_for(db, art.client_id, art.id, DZEN, sending=True) or None
        out["feed_number"] = post_calls.number(db, art.client_id, art.id, DZEN, sending=True)
    return out


def went(pub: Publication) -> dict[str, str]:
    """С чем статья ушла. Без номера подпись не ставили: прежний код мог записать правило, а статью выпустить без него."""
    return {SITE: pub.call_text or "" if pub.post_number is not None else "", DZEN: pub.feed_call_text or ""}


def _open(db: Session, art: Article, pub: Publication | None) -> bool:
    """Статья еще не ушла: подпись можно менять."""
    from .content import _shown  # content читает подписи через этот модуль

    if art.withdrawn_at is not None or art.status not in ("in_review", "approved"):
        return False
    return pub is None or (pub.status == "pending" and not pub.maybe_posted and not pub.restore_check
                           and not _shown(db, art.client_id, pub))


def view(db: Session, art: Article, pub: Publication | None) -> list[dict]:
    """Подписи статьи для карточки: сайт и, если Дзен берет статьи лентой, Дзен. open: статья еще не ушла. Остальные поля те
    же, что у поста (crosspost._with_call). plugin: нужен плагин WordPress версии 1.8.0. Снятая и отклоненная статья: пусто."""
    ready = _open(db, art, pub)
    sent = pub if not ready else None
    if not ready and (sent is None or sent.status == "pending" and sent.post_number is None):
        return []
    via, plugin, both = feed(db, art.client_id), _by_plugin(db, art.client_id), shared(db, art.client_id)
    out = []
    for channel in PAGES:
        if channel == DZEN and (not _in_feed(db, art, pub, via) if sent is None else sent.feed_number is None):
            continue
        rule = post_calls.rule(db, art.client_id, channel)
        text = (post_calls.text_for(db, art.client_id, art.id, channel) if sent is None
                else went(sent)[channel])
        out.append({"channel": channel, "open": ready, "plugin": plugin, "to_dzen": both and channel == SITE,
                    "text": text, "fits": True,
                    "common": rule.text if rule is not None else "", "every": rule.every if rule is not None else 0,
                    "own": post_calls.own(db, art.client_id, art.id, channel) is not None,
                    "number": post_calls.number(db, art.client_id, art.id, channel) if ready else None,
                    "last": post_calls.last(db, art.client_id, channel)})
    return out


def set_call(db: Session, art: Article, channel: str, text: str, *, user_id, now: datetime, by_rule: bool) -> bool:
    """Подпись одной статьи. Пустой text: выйти без подписи. by_rule: своей больше нет, действует правило. False: статья
    уже выходит, вышла или Дзену ее не отдаем. CallError: текст не подходит. Блокировку клиента держит вызывающий."""
    pub = db.scalar(select(Publication).where(Publication.article_id == art.id, Publication.channel == SITE)
                    .execution_options(populate_existing=True))
    if not any(c["channel"] == channel and c["open"] for c in view(db, art, pub)):
        return False
    call = clean(db, art.client_id, channel, text) if text.strip() else ""
    if by_rule:
        post_calls.drop(db, art.client_id, art.id, channel)
    else:
        post_calls.put(db, art.client_id, art.id, channel, call, user_id=user_id, now=now)
    return True


# ---------- разметка ----------


def _parts(call: str):
    """Куски подписи: (слова, "") или (адрес словами, ссылка)."""
    at = 0
    for m in post_calls._ADDRESS.finditer(call):
        shown = m[0].rstrip(".,;:!?»)\"'")
        yield call[at:m.start()], ""
        yield shown, (m[1].lower() + shown[len(m[1]):]) if m[1] else "https://" + shown  # «Https» ставит телефон
        at = m.start() + len(shown)
    yield call[at:], ""


def as_html(call: str | None) -> str:
    """Абзац подписи или пусто. Адрес становится ссылкой."""
    if not call:
        return ""
    return "<p>%s</p>" % "".join(
        '<a href="%s">%s</a>' % (html.escape(url), html.escape(text, quote=False)) if url
        else html.escape(text, quote=False) for text, url in _parts(call))


def _in_brackets(url: str) -> str:
    """Скобка в адресе закрыла бы ссылку раньше времени."""
    return url.replace("(", "%28").replace(")", "%29")


def as_markdown(call: str | None) -> str:
    """Подпись в конец файла статьи: черта и абзац."""
    if not call:
        return ""
    line = "".join("[%s](%s)" % (_MD.sub(r"\\\1", text), _in_brackets(url)) if url else _MD.sub(r"\\\1", text) for text, url in _parts(call))
    return "\n\n***\n\n" + re.sub(r"^(\d+)([.)])", r"\1\\\2", line) + "\n"  # «1. Закажите» не список


def off_feed(body: str) -> str:
    """Предложение в WordPress: плагин с версии 1.8.0 вырезает из ленты Дзена все между этими комментариями, а запись без
    текста в ленту не берет. На странице сайта ничего не меняется."""
    return "<!-- echo-podpis -->%s<!-- /echo-podpis -->" % body


def for_wordpress(call: str | None, feed_call: str | None) -> str:
    """Подпись сайта между комментариями и подпись Дзена в комментарии: на странице ее нет, в ленту ее ставит плагин."""
    out = "\n<!-- echo-podpis -->%s<!-- /echo-podpis -->" % as_html(call) if call else ""
    if feed_call:
        # два дефиса закончили бы комментарий: в словах это тире, в адресе знак кодируем
        safe = "".join(re.sub("--+", "—", text) if not url else text.replace("--", "-%2D") for text, url in _parts(feed_call))
        out += "\n<!-- echo-dzen: %s -->" % html.escape(safe, quote=False)
    return out
