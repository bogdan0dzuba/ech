"""Одно транзакционное письмо после сохранения приглашения (Issue #186, решение 52).

До commit резервируем попытку в существующем журнале. Не повторяем неизвестный результат.
"""
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from echo_api import mail, mail_templates
from echo_api.models import AccessGrant, PlatformAuditLog, now

CABINET_URL = "https://app.echo-ai.tech"
MAX_ATTEMPTS_PER_HOUR = 5
ACTION = "admin.invite"
STATUSES = frozenset({"accepted", "unknown", "disabled", "rate_limited", "no_email", "inactive", "not_recorded"})


def get_invite_mailer():
    """Подменяется в тестах, как отправщик кодов входа."""
    return mail.send


def reserve(db: Session, email: str | None) -> tuple[str, bool]:
    """Резерв до commit: общий предел попыток, включая отмененные приглашения и сбои."""
    if email is None:
        return "no_email", False
    # Отдельное пространство двух int4; блокировка только до commit создания, не на время SMTP.
    db.execute(select(func.pg_advisory_xact_lock(186, 1)))
    count = db.scalar(select(func.count()).select_from(PlatformAuditLog).where(
        PlatformAuditLog.action == ACTION,
        PlatformAuditLog.created_at >= now() - timedelta(hours=1),
        PlatformAuditLog.detail["mail_attempted"].as_boolean().is_(True),
    ))
    if count >= MAX_ATTEMPTS_PER_HOUR:
        return "rate_limited", False
    # Если процесс прервется до или после SMTP, доказательства приема не будет.
    return "unknown", True


def statuses(db: Session, ids) -> dict[str, str]:
    if not ids:
        return {}
    rows = db.execute(select(PlatformAuditLog.object_id, PlatformAuditLog.detail).where(
        PlatformAuditLog.action == ACTION, PlatformAuditLog.object_id.in_(ids),
    ))
    result = {}
    for key, detail in rows:
        status = (detail or {}).get("mail_status")
        if isinstance(status, str) and status in STATUSES:
            result[key] = status
    return result


def complete(db: Session, invite_id, email: str, sender) -> str:
    """Только после commit. Второй запрос не отправляет повторно, даже если исход неизвестен.

    Блокировка строки согласует отмену/вход с началом SMTP: если приглашение уже погашено,
    не отправляем. Если отправка началась первой, отмена ждет ее окончания. Ссылка не дает входа.
    """
    try:
        active = db.scalar(select(AccessGrant.id).where(
            AccessGrant.id == invite_id, AccessGrant.kind == "admin_invite",
            AccessGrant.used_at.is_(None), AccessGrant.expires_at > now(),
        ).with_for_update())
        status = "inactive"
        if active is not None:
            subject, body = mail_templates.render("admin_invite", CABINET_URL)
            try:
                sender(email, subject, body)
            except mail.MailDisabled:
                status = "disabled"  # ключей нет, сеть не использовалась
            except mail.MailError:
                status = "unknown"  # прием мог состояться; повторять нельзя
            else:
                status = "accepted"  # прием SMTP, не доставка в ящик
        db.execute(update(PlatformAuditLog).where(
            PlatformAuditLog.action == ACTION, PlatformAuditLog.object_id == str(invite_id),
        ).values(detail={"mail_attempted": True, "mail_status": status}))
        db.commit()
        return status
    except SQLAlchemyError:
        # Приглашение уже сохранено. Ошибку БД с параметрами не журналируем; остается резерв unknown.
        db.rollback()
        return "unknown"
