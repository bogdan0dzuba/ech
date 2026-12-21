"""Разрешение на автоматический анонс. Само подключение или оплата сайта его не дают (Refs #1149)."""
from sqlalchemy import and_, select

from echo_api.models import Article, ArticleVariant, AuditLog, Publication, Site, TgChannel

from . import service_publication


def candidate(site_pub):
    """Недорогой отбор. Только новые статьи и только после выхода сайта."""
    return and_(
        Publication.channel == "tg", Article.source == "import",
        Publication.last_reason != "variant_revision_requested",
        ArticleVariant.channel == "tg", ArticleVariant.client_id == Article.client_id,
        ArticleVariant.article_id == Article.id,
        select(TgChannel.id).where(
            TgChannel.client_id == Article.client_id, TgChannel.status == "active",
            TgChannel.autopost_since.is_not(None), TgChannel.autopost_since < Article.created_at,
        ).correlate(Article).exists(),
        select(site_pub.id).where(site_pub.article_id == Article.id, site_pub.client_id == Article.client_id,
                                  site_pub.channel == "site", site_pub.status == "published").correlate(Article).exists(),
    )


def permitted(db, art, pub, var, target, now):
    """Проверить точную привязку и происхождение. Не сохраняем за клиента согласование текста навсегда."""
    if (var is None or pub.channel != "tg" or var.channel != "tg" or pub.mode != "auto"
            or var.article_id != art.id or pub.article_id != art.id or pub.variant_id != var.id
            or var.client_id != art.client_id or pub.client_id != art.client_id
            or art.source != "import" or art.status != "approved" or art.withdrawn_at is not None
            or art.approved_sha256 != art.content_sha256 or pub.last_reason == "variant_revision_requested"
            or pub.restore_check or pub.needs_human or pub.maybe_posted):
        return False
    connected = db.scalar(
        select(TgChannel.id).join(Site, Site.client_id == TgChannel.client_id)
        .where(TgChannel.client_id == art.client_id, TgChannel.status == "active",
               TgChannel.chat_id == target, TgChannel.autopost_site_url == Site.url,
               TgChannel.autopost_since.is_not(None), TgChannel.autopost_since < art.created_at,
               TgChannel.autopost_since < var.created_at))
    if connected is None:
        return False
    # Нельзя автоматически утвердить новую редакцию после ручного запроса правок.
    history = select(AuditLog.action).where(AuditLog.client_id == art.client_id,
                                             AuditLog.object_id == str(var.id))
    actions = set(db.scalars(history))
    if "variant_imported" not in actions:
        return False
    if actions & {"variant_revision_requested", "variant_content_changed"} and (
            var.approved_sha256 != var.content_sha256 or not var.approved_by):
        return False
    # Удаление файла и его возврат создают новый variant_id, но не отменяют отказ по статье.
    if db.scalar(select(AuditLog.id).where(
            AuditLog.client_id == art.client_id, AuditLog.object_id == str(art.id),
            AuditLog.action == "channel_declined", AuditLog.detail["channel"].as_string() == "tg").limit(1)):
        return False
    if service_publication.service_approved(db, art):
        return service_publication.authorized(db, art, now)
    return True
