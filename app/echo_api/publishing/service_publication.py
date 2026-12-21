"""Автоматическое разрешение проверенной импортированной версии для сайта по оплаченному пакету."""

import hashlib
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import String, cast, select

from echo_api import service_activation
from echo_api.models import Article, AuditLog, ServicePackage, Site

from . import content

MSK = ZoneInfo("Europe/Moscow")
_SHA = re.compile(r"[0-9a-f]{64}")
_COMMIT = re.compile(r"[0-9a-f]{40}")
ACTION = "article_service_approved"


def candidate():
    """Предварительный отбор. Оплату, срок и адрес проверяет allowed под блокировкой."""
    return Article.client_id.in_(
        select(service_activation.ServiceActivation.client_id).where(
            service_activation.ServiceActivation.enabled.is_(True)
        )
    )


def enabled(db, client_id) -> bool:
    activation = db.get(service_activation.ServiceActivation, client_id, populate_existing=True)
    if activation is None or not activation.enabled:
        return False
    package_id = db.scalar(select(ServicePackage.id).where(ServicePackage.client_id == client_id,
                                                          ServicePackage.closed_at.is_(None)))
    site_url = db.scalar(select(Site.url).where(Site.id == activation.site_id, Site.client_id == client_id))
    return package_id == activation.package_id and site_url == activation.site_url


def site_allowed(db, client_id, now: datetime) -> bool:
    site_id = db.scalar(select(Site.id).where(Site.client_id == client_id))
    return site_id is not None and service_activation.allowed(db, client_id, site_id, now.astimezone(MSK).date())


def _event(db, art, action, field):
    return (
        db.scalar(
            select(AuditLog.id)
            .where(
                AuditLog.client_id == art.client_id,
                AuditLog.object_id == str(art.id),
                AuditLog.actor_role == "system",
                AuditLog.action == action,
                AuditLog.detail[field].as_string() == art.content_sha256,
            )
            .limit(1)
        )
        is not None
    )


def service_approval_exists():
    """Коррелированное условие для исключения вариантов из автоматической очереди."""
    return (
        select(AuditLog.id)
        .where(
            AuditLog.client_id == Article.client_id,
            AuditLog.object_id == cast(Article.id, String),
            AuditLog.actor_role == "system",
            AuditLog.action == ACTION,
            AuditLog.detail["sha"].as_string() == Article.content_sha256,
        )
        .correlate(Article)
        .exists()
    )


def service_approved(db, art) -> bool:
    return art.approved_by is None and _event(db, art, ACTION, "sha")


def _url_hash(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def authorized(db, art, now: datetime) -> bool:
    """Разрешение версии действительно только для того же пакета и сайта."""
    activation = db.get(service_activation.ServiceActivation, art.client_id, populate_existing=True)
    if activation is None or not site_allowed(db, art.client_id, now):
        return False
    return db.scalar(select(AuditLog.id).where(
        AuditLog.client_id == art.client_id, AuditLog.object_id == str(art.id),
        AuditLog.actor_role == "system", AuditLog.action == ACTION,
        AuditLog.detail["sha"].as_string() == art.content_sha256,
        AuditLog.detail["package_id"].as_string() == str(activation.package_id),
        AuditLog.detail["site_id"].as_string() == str(activation.site_id),
        AuditLog.detail["site_url_sha256"].as_string() == _url_hash(activation.site_url)).limit(1)) is not None


def approvable(db, art) -> bool:
    """Можно ли согласовать эту версию автоматически: все проверки approve, кроме пакета, оплаты и адреса сайта
    (site_allowed). Только чтение: этим же пользуется «Ход работы» клиента."""
    if (
        art.source != "import"
        or art.status != "in_review"
        or art.withdrawn_at is not None
        or art.approved_sha256 is not None
        or not _SHA.fullmatch(art.content_sha256 or "")
        or not _COMMIT.fullmatch(art.merge_sha or "")
    ):
        return False
    # Импорт пишет журнал версии. Без записи о происхождении автоматического разрешения нет.
    imported = db.scalar(select(AuditLog.id).where(
        AuditLog.client_id == art.client_id, AuditLog.object_id == str(art.id),
        AuditLog.actor_role == "system", AuditLog.action == "article_imported",
        AuditLog.detail["sha"].as_string() == art.content_sha256,
        AuditLog.detail["merge_sha"].as_string() == art.merge_sha).limit(1))
    if imported is None:
        return False
    changed_or_decided = db.scalar(
        select(AuditLog.id)
        .where(
            AuditLog.client_id == art.client_id,
            AuditLog.object_id == str(art.id),
            AuditLog.action.in_(
                (
                    "article_content_changed",
                    "article_revision_requested",
                    "article_rejected",
                    "article_approved",
                    ACTION,
                )
            ),
        )
        .limit(1)
    )
    return changed_or_decided is None


def approve(db, art, now: datetime) -> bool:
    """Вызывается под блокировкой клиента. Решения клиента и варианты каналов не меняются."""
    if not approvable(db, art) or not site_allowed(db, art.client_id, now):
        return False
    if not content.approve_article(db, art.client_id, art.id, art.content_sha256, user_id=None, role="system", now=now):
        return False
    activation = db.get(service_activation.ServiceActivation, art.client_id, populate_existing=True)
    content.audit(
        db,
        art.client_id,
        ACTION,
        role="system",
        object_id=art.id,
        now=now,
        sha=art.content_sha256,
        merge_sha=art.merge_sha,
        package_id=str(activation.package_id),
        site_id=str(activation.site_id),
        site_url_sha256=_url_hash(activation.site_url),
    )
    return True
