"""Одно транзакционное письмо после сохранения приглашения (Issue #186, решение 52).

До commit резервируем попытку в существующем журнале. Не повторяем неизвестный результат.
"""
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from echo_api import access, mail, mail_templates
from echo_api.models import AccessGrant, PlatformAuditLog, now

MAX_ATTEMPTS_PER_HOUR = 5
ACTION = "admin.invite"
RESULT_ACTION = "admin.invite_mail_result"
STATUSES = frozenset({
    "accepted", "unknown", "rejected", "disabled", "rate_limited", "no_email", "inactive", "not_recorded",
})


def get_invite_mailer():
    """Подменяется в тестах, как отправщик кодов входа."""
    return mail.send


def reserve(db: Session, email: str | None, enabled: bool = False) -> tuple[str, bool]:
    """Резерв до commit: общий предел попыток, включая отмененные приглашения и сбои."""
    if email is None:
        return "no_email", False
    if not enabled:
        return "disabled", False  # выключатель ECHO_ADMIN_INVITE_MAIL: ни записи попытки, ни сети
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
        PlatformAuditLog.action.in_((ACTION, RESULT_ACTION)), PlatformAuditLog.object_id.in_(ids),
    ).order_by(PlatformAuditLog.id))
    result = {}
    for key, detail in rows:
        status = (detail or {}).get("mail_status")
        if isinstance(status, str) and status in STATUSES:
            result[key] = status
    return result


def complete(db: Session, invite_id, email: str, sender, app_origin: str) -> str:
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
            try:
                letter = mail_templates.render("admin_invite", app_origin)
                sender(email, letter.subject, letter.text, html=letter.html)
            except mail.MailDisabled:
                status = "disabled"  # ключей нет, сеть не использовалась
            except mail.MailRejected:
                status = "rejected"  # известный отказ Postbox
            except Exception:
                # На границе отправщика даже неожиданная ошибка не отменяет допуск. Не пишем исключение:
                # в нем могут быть адреса/секреты. Прием мог состояться, повторять нельзя.
                status = "unknown"
            else:
                status = "accepted"  # прием SMTP, не доставка в ящик
        # Журнал дополняем, не переписываем первоначальный резерв.
        access.audit(db, None, RESULT_ACTION, invite_id, mail_status=status)
        db.commit()
        return status
    except SQLAlchemyError:
        # Приглашение уже сохранено. Ошибку БД с параметрами не журналируем; остается резерв unknown.
        db.rollback()
        return "unknown"
