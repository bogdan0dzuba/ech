"""Новый доступ к репозиторию сайта и включенный автоматический выход статей (решение __PR__, Issue #787).

Повторного входа эти действия не требуют (решение 1735), поэтому о них сразу узнают владельцы проекта (письмо) и команда
(чат оповещений). Письма идут только на подтвержденную почту аккаунта. Больше DAY_LIMIT таких событий за сутки по одному
проекту не рассылаем: о первых уже написали, а общий запас писем нужен и для входа.
"""
import logging
from datetime import timedelta
from typing import NamedTuple

from fastapi import BackgroundTasks, Depends
from sqlalchemy import func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from echo_api import alert_sites, alerts, tg_format
from echo_api import email_auth as ea
from echo_api.config import Settings, get_settings
from echo_api.models import AppUser, AuditLog, Client, Membership, RepoAccess, Site, now

log = logging.getLogger("echo.repo_notice")

DAY_LIMIT = 5
CONNECTED, AUTO_MERGE = "repo_connected", "repo_auto_merge"  # шаблоны писем
TEAM = {CONNECTED: "подключен новый доступ к репозиторию", AUTO_MERGE: "включен автоматический выход статей"}


class Post(NamedTuple):
    """Чем отправлять письма (зависимость FastAPI)."""
    sender: object
    settings: Settings


def get_post(sender=Depends(ea.get_mailer), settings: Settings = Depends(get_settings)) -> Post:
    return Post(sender, settings)


def _too_many(db: Session, client_id) -> bool:
    turned_on = (AuditLog.action == "repo.auto_merge") & (AuditLog.detail["enabled"].as_boolean().is_(True)
                                                          & AuditLog.detail["was"].as_boolean().is_(False))
    events = db.scalar(select(func.count()).select_from(AuditLog).where(
        AuditLog.client_id == client_id, AuditLog.created_at > now() - timedelta(days=1),
        or_(AuditLog.action == "repo.connect", turned_on)))
    return (events or 0) > DAY_LIMIT


def _owners(db: Session, client_id) -> list[str]:
    return list(db.scalars(select(AppUser.email).join(Membership, Membership.user_id == AppUser.id).where(
        Membership.client_id == client_id, Membership.role == "owner", AppUser.disabled_at.is_(None),
        AppUser.email.is_not(None), AppUser.email_verified_at.is_not(None)).order_by(AppUser.email)))


def _team(what: str, site: str, client_id) -> tg_format.Alert:
    text = "Echo AI: %s, %s." % (site, TEAM[what])
    rich = "<p>%s</p>" % tg_format.esc(text)
    if link := alert_sites.client_link(client_id):
        text += "\nОткрыть: " + link
        rich += "<p>%s</p>" % alert_sites.anchor(link, alert_sites.OPEN % site)
    return tg_format.Alert(text, rich)


def tell(db: Session, post: Post, tasks: BackgroundTasks, client_id, what: str) -> None:
    """Звать после записи доступа в базу. Сбой уведомления не отменяет уже сделанное действие."""
    try:
        if _too_many(db, client_id):
            log.warning("Доступ к репозиторию меняли больше %d раз за сутки: уведомление не отправлено", DAY_LIMIT)
            return
        slug, url, repo = db.execute(
            select(Client.slug, Site.url, RepoAccess.repo).select_from(Client)
            .outerjoin(Site, Site.client_id == Client.id).outerjoin(RepoAccess, RepoAccess.client_id == Client.id)
            .where(Client.id == client_id)).one()
        emails = _owners(db, client_id) if ea.email_enabled(post.settings) else []
    except SQLAlchemyError as e:
        db.rollback()
        log.error("Уведомление о доступе к репозиторию не собрано: %s", type(e).__name__)
        return
    site = alert_sites.site_name(url, slug)
    for email in emails:
        tasks.add_task(ea.send_notice, post.sender, what, email, post.settings.app_origin, site=site, repo=repo or "")
    alerts.send_async(_team(what, site, client_id))
