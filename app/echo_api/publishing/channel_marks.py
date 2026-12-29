"""Где стоит текст каждого канала у статей плана месяца (Issue #1131, docs/STRATEGY.md, раздел 6е): одним чтением на все.

Карточка статьи (crosspost.for_article, rewrite.attach) считает то же точнее, но по одной статье и с текстами. Здесь только
метка канала: out (вышло), approved (клиент утвердил), waits (ждет его «Утвердить»), auto (выйдет само), sent (отправка
начата, итог еще не известен), failed (не вышло). Канала, куда статья не пойдет, в списке нет.
"""
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api.models import Article, ArticleVariant, AuditLog, ChannelAutopost, Client, Publication, Site

from .crosspost import CHANNELS

_OPEN = ("in_review", "approved")


def _row(pub) -> str | None:
    """Что говорит строка публикации. None: отправка не начата."""
    if pub is None or pub.status == "pending" and not pub.maybe_posted and not pub.restore_check:
        return None
    return {"published": "out", "failed": "failed"}.get(pub.status, "sent")


def of(db: Session, client_id, ids: list, automatic: set, now: datetime) -> dict:
    """Номер статьи -> [{channel, state, to_dzen}] по порядку вкладок карточки. automatic: статьи, которые система примет
    сама (service_publication.automatic_ids)."""
    if not ids:
        return {}
    arts = db.execute(select(Article.id, Article.status, Article.withdrawn_at, Article.source, Article.approved_sha256,
                             Article.content_sha256).where(Article.client_id == client_id, Article.id.in_(ids))).all()
    pubs = {(p.article_id, p.channel): p for p in db.execute(select(
        Publication.article_id, Publication.channel, Publication.status, Publication.maybe_posted,
        Publication.restore_check).where(Publication.client_id == client_id, Publication.article_id.in_(ids)))}
    edited = {(v.article_id, v.channel): v.approved_sha256 == v.content_sha256 for v in db.execute(select(
        ArticleVariant.article_id, ArticleVariant.channel, ArticleVariant.approved_sha256, ArticleVariant.content_sha256)
        .where(ArticleVariant.client_id == client_id, ArticleVariant.article_id.in_(ids),
               ArticleVariant.edited_at.is_not(None)))}
    client = db.execute(select(Client.dzen_url, Client.channel_daily_limit).where(Client.id == client_id)).one()
    goes = set() if client.channel_daily_limit == 0 else set(db.scalars(
        select(ChannelAutopost.channel).join(Site, Site.client_id == ChannelAutopost.client_id).where(
            ChannelAutopost.client_id == client_id, ChannelAutopost.enabled.is_(True),
            ChannelAutopost.site_url == Site.url)))
    declined = {(r.object_id, r.channel) for r in db.execute(select(
        AuditLog.object_id, AuditLog.detail["channel"].as_string().label("channel")).where(
        AuditLog.client_id == client_id, AuditLog.action == "channel_declined",
        AuditLog.object_id.in_([str(i) for i in ids])))}
    out = {}
    for art in arts:
        site = _row(pubs.get((art.id, "site")))
        if site is None and art.withdrawn_at is None and art.status in _OPEN:
            agreed = art.status == "approved" and art.approved_sha256 == art.content_sha256
            site = "approved" if agreed else "auto" if art.id in automatic else "waits"
        marks = [{"channel": "site", "state": site, "to_dzen": False}] if site else []
        for channel in CHANNELS:
            key = (art.id, channel)
            state = _row(pubs.get(key))
            if state is None and channel in goes and site in ("approved", "auto", "waits", "sent") \
                    and art.source == "import" and (str(art.id), channel) not in declined:
                state = "auto" if key not in edited else "approved" if edited[key] else "waits"
            if state is not None:
                marks.append({"channel": channel, "state": state,
                              "to_dzen": channel == "tg" and client.dzen_url is not None})
        out[art.id] = marks
    return out
