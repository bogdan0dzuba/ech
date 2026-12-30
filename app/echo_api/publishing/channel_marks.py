"""Где стоит текст каждого канала у статей плана месяца (Issue #1131, docs/STRATEGY.md, раздел 6е): одним чтением на все.

Карточка статьи (crosspost.for_article, rewrite.attach) считает то же по одной статье и с текстами. Здесь только метка
канала: out (вышло), approved (текст утвержден: клиентом, а у статьи и системой), waits (ждет «Утвердить» клиента), auto
(утверждать не нужно), sent (отправка начата, итог еще не известен), failed (не вышло). Канала, куда текст не пойдет, в
списке нет. Условия те же, что в crosspost._will_go, кроме одного: соберется ли пост из статьи, здесь не проверяем.
"""
from datetime import datetime

from sqlalchemy import String, cast, select
from sqlalchemy.orm import Session

from echo_api import dzen_setup, service_topics
from echo_api.models import Article, ArticleVariant, AuditLog, ChannelAutopost, Client, Publication, Site

from .content import HANDED, published_file_gone
from .crosspost import CHANNELS, WINDOW
from .marker import host_belongs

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
    arts = db.execute(select(
        Article.id, Article.slug, Article.created_at, Article.segment, Article.status, Article.withdrawn_at, Article.source, Article.approved_sha256, Article.content_sha256,
        published_file_gone().label("file_gone")).where(Article.client_id == client_id, Article.id.in_(ids))).all()
    handed = select(AuditLog.id).where(
        AuditLog.client_id == client_id, AuditLog.object_id == cast(Publication.id, String),
        AuditLog.action.in_(HANDED)).correlate(Publication).exists()
    pubs = {(p.article_id, p.channel): p for p in db.execute(select(
        Publication.article_id, Publication.channel, Publication.status, Publication.maybe_posted, Publication.mode,
        Publication.restore_check, Publication.url, Publication.published_at, handed.label("handed"))
        .where(Publication.client_id == client_id, Publication.article_id.in_(ids)))}
    texts = {(v.article_id, v.channel): v for v in db.execute(select(
        ArticleVariant.article_id, ArticleVariant.channel, ArticleVariant.approved_sha256, ArticleVariant.content_sha256,
        ArticleVariant.edited_at, ArticleVariant.approved_by)
        .where(ArticleVariant.client_id == client_id, ArticleVariant.article_id.in_(ids)))}
    client = db.execute(select(Client.dzen_url, Client.channel_daily_limit).where(Client.id == client_id)).one()
    home = db.scalar(select(Site.url).where(Site.client_id == client_id)) or ""
    since = {} if not home or client.channel_daily_limit == 0 else dict(db.execute(
        select(ChannelAutopost.channel, ChannelAutopost.since).where(
            ChannelAutopost.client_id == client_id, ChannelAutopost.enabled.is_(True),
            ChannelAutopost.site_url == home)).tuples().all())
    closed = {(r.object_id, r.channel, r.action) for r in db.execute(select(
        AuditLog.object_id, AuditLog.action, AuditLog.detail["channel"].as_string().label("channel")).where(
        AuditLog.client_id == client_id, AuditLog.action.in_(("channel_declined", "announce_skipped")),
        AuditLog.object_id.in_([str(i) for i in ids])))}

    def goes(art, channel: str) -> bool:
        """Уйдет ли пост, отправка которого не начата."""
        pub, var, page = pubs.get((art.id, channel)), texts.get((art.id, channel)), pubs.get((art.id, "site"))
        if var is None and art.id in offers:  # анонс из страницы услуги сервер не собирает
            return False
        if channel not in since or art.source != "import" or art.withdrawn_at is not None or art.status not in _OPEN \
                or art.file_gone or (str(art.id), channel, "channel_declined") in closed:
            return False
        if pub is None and (str(art.id), channel, "announce_skipped") in closed or \
                pub is not None and pub.mode == "manual" and pub.handed:
            return False
        if page is None or page.status != "published":
            return True
        if not host_belongs(page.url or "", home):
            return False
        if pub is not None and var is not None and (
                var.edited_at is not None or pub.mode == "auto" and var.approved_by is not None):
            return True
        return page.published_at is not None and page.published_at >= max(since[channel], now - WINDOW)

    fed = dzen_setup.takes(db, db.get_one(Client, client_id))  # лентой: (статьи, страницы под отрасли и услуг)
    offers = service_topics.ids(db, client_id, arts)
    copied = client.dzen_url is not None and not fed[0]  # Дзен повторяет посты Telegram
    out = {}
    for art in arts:
        site = _row(pubs.get((art.id, "site")))
        if site is None and art.withdrawn_at is None and art.status in _OPEN:
            agreed = art.status == "approved" and art.approved_sha256 == art.content_sha256
            site = "approved" if agreed else "auto" if art.id in automatic else "waits"
        marks = [{"channel": "site", "state": site, "to_dzen": fed[bool(art.segment) or art.id in offers] and site in ("waits", "approved", "auto")}] if site else []
        for channel in CHANNELS:
            state = _row(pubs.get((art.id, channel)))
            if state is None and goes(art, channel):
                var = texts.get((art.id, channel))
                state = "auto" if var is None or var.edited_at is None else \
                    "approved" if var.approved_sha256 == var.content_sha256 else "waits"
            if state is not None:
                marks.append({"channel": channel, "state": state,
                              "to_dzen": channel == "tg" and copied})
        out[art.id] = marks
    return out
