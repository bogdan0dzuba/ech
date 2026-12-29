"""Вышедшие статьи с прежней ценой (Issue #388): что поправить на сайте клиента.

До выхода статью с прежней ценой останавливает публикатор (prices.py). Вышедшую он не трогает, а сайт клиента мы из-за
цены сами не меняем: разрешение клиента правки текста страниц не обещает (web/src/pageEdit.ts). Поэтому это задача
команде: статья, адрес, места с ценой и цены брифа сейчас, в «Ждет решения» и в суточной сводке. Сотрудник правит цену
на сайте (или просит клиента) и отмечает «Цены верны»: до следующей смены цен статьи в списке нет. Клиент вернул
прежние цены: статья уходит из списка сама.

Отметка пишется только в журнал клиента (`article_prices_checked`). `Article.price_sha` она не меняет: по нему судят новые
посты статьи (content._post_sha), а текст, из которого их пишут, прежний. Ни сети, ни записи на сайт.
"""
import html
import re
import uuid
from datetime import datetime
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import service_hold
from echo_api.models import Article, AuditLog, Brief, Client, Publication, Site

from . import attention, content, prices

PLACES = 3  # мест с ценой в строке списка
PLACE_CHARS = 300
BRIEF_LINES = 8
STEP = "old_prices"
CHECKED = "article_prices_checked"  # событие: сотрудник проверил цены на странице
_BLOCK = re.compile(r"</?(?:p|li|ul|ol|h[1-6]|tr|table|thead|tbody|div|section|blockquote|figure|figcaption|pre|br|hr)\b[^>]*>", re.I)


class Outdated(NamedTuple):
    article: uuid.UUID  # id статьи: текст берет только список
    pub: uuid.UUID
    sha: str | None  # цены, с которыми страницу сверяли последний раз: прием статьи или отметка «Цены верны»
    current: str | None
    brief: Brief | None
    client_id: uuid.UUID
    client_name: str
    site_url: str | None


def outdated(db: Session, now: datetime | None = None, client_id=None) -> list[Outdated]:
    """Статья вышла на сайт клиента, а цены брифа с ее приема или с последней отметки сменились. Клиентов с
    остановленным обслуживанием нет: их сайты не ведем. Три запроса на всех клиентов; давние правки брифа первыми."""
    query = (select(Article.id, Article.price_sha, Publication.id, Publication.published_at, Article.client_id,
                    Client.name, Site.url)
             .join(Publication, (Publication.article_id == Article.id) & (Publication.client_id == Article.client_id))
             .join(Client, Client.id == Article.client_id).outerjoin(Site, Site.client_id == Article.client_id)
             .where(Publication.channel == "site", Publication.status == "published", Article.price_sha.is_not(None),
                    service_hold.not_held(Article.client_id, now=now))
             .order_by(Publication.published_at.desc(), Article.id))
    if client_id is not None:
        query = query.where(Article.client_id == client_id)
    found = db.execute(query).all()
    clients = {r.client_id for r in found}
    briefs = {b.client_id: b for b in db.scalars(
        select(Brief).where(Brief.client_id.in_(clients)).execution_options(populate_existing=True))}
    current = {cid: prices.price_sha(b.data) for cid, b in briefs.items()}
    marks = {oid: (at, detail.get("new")) for oid, at, detail in db.execute(
        select(AuditLog.object_id, AuditLog.created_at, AuditLog.detail)
        .where(AuditLog.client_id.in_(clients), AuditLog.action == CHECKED).order_by(AuditLog.id))}
    out = []
    for aid, sha, pid, published_at, cid, name, url in found:
        at, seen = marks.get(str(aid), (None, None))
        if at is not None and (published_at is None or at >= published_at):  # отметка о прошлом выходе не в счет
            sha = seen
        if sha != current.get(cid):
            out.append(Outdated(aid, pid, sha, current.get(cid), briefs.get(cid), cid, name, url))
    return sorted(out, key=lambda x: (_since(x.brief), str(x.client_id)))


def places(art: Article, data: dict | None) -> list[str]:
    """Места статьи, где названа цена: сначала те, где есть число, которого в ценах брифа нет. Пусто: не нашли."""
    lines = prices.price_lines(data)
    own = prices.numbers("\n".join(lines))
    found = []
    for raw in [art.title, art.meta_description or "", *_BLOCK.split(art.html or "")]:
        text = " ".join(html.unescape(re.sub(r"<[^>]*>", " ", raw)).split())
        if text and prices.mentions(text, lines):
            found.append(text)
    found.sort(key=lambda t: not prices.numbers(t) - own)
    return [t if len(t) <= PLACE_CHARS else t[:PLACE_CHARS].rstrip() + "..." for t in dict.fromkeys(found)][:PLACES]


def rows(db: Session, found: list[Outdated], limit: int = attention.MAX_ROWS) -> list[dict]:
    """Строки списка «Прежние цены на сайте» для админки."""
    found = found[:limit]
    texts = {a.id: (a, p) for a, p in db.execute(
        select(Article, Publication).join(Publication, Publication.article_id == Article.id)
        .where(Publication.id.in_([x.pub for x in found])))}
    out = []
    for x in found:
        art, pub = texts[x.article]
        data = x.brief.data if x.brief is not None else None
        out.append({"id": str(pub.id), "client_id": str(x.client_id), "client_name": x.client_name, "site_url": x.site_url,
                    "title": art.title, "url": pub.url, "since": _since(x.brief) or None, "places": places(art, data),
                    "brief_prices": prices.shown_lines(data)[:BRIEF_LINES], "prices": x.current or ""})
    return out


def _since(brief: Brief | None) -> str:
    return brief.updated_at.isoformat() if brief is not None else ""


def queue(db: Session, now: datetime) -> list[dict]:
    """Строка на клиента для «Что стоит» и суточной сводки (client_stall.queue): сколько статей и с какого времени.
    Давность по последней правке брифа: когда именно сменилась цена, не храним."""
    lines: dict = {}
    for x in outdated(db, now):
        line = lines.setdefault(x.client_id, {"client_id": x.client_id, "articles": 0,
                                              "since": x.brief.updated_at if x.brief is not None else now})
        line["articles"] += 1
    return list(lines.values())


def checked(db: Session, client_id, publication_id, seen: str, *, user_id, now: datetime) -> None:
    """Сотрудник проверил страницу: цены на ней верны. seen: отпечаток цен, которые он видел в списке; клиент успел
    сменить их снова: отказ, смотреть надо заново. Коммит делает вызывающий."""
    content.lock_client(db, client_id)
    if db.scalar(select(Publication.id).where(Publication.id == publication_id, Publication.client_id == client_id)) is None:
        raise attention.DecisionError("not_found", 404)
    row = next((x for x in outdated(db, now, client_id) if x.pub == publication_id), None)
    if row is None:
        raise attention.DecisionError("not_waiting")
    if (row.current or "") != seen:
        raise attention.DecisionError("prices_changed")
    content.audit(db, client_id, CHECKED, role="admin", user_id=user_id, object_id=row.article, now=now,
                  old=row.sha, new=row.current)
