"""Письмо приглашения клиента (раздел «Клиенты» админки, миграция 0083). По образцу admin_invite_mail.

Порядок как у приглашения админа: до commit резервируем попытку (след в строке приглашения и в журнале платформы),
после commit отправляем одно письмо. Неизвестный исход не повторяем сами: повторную отправку делает человек кнопкой,
не чаще RESEND_PAUSE и не больше MAX_PER_INVITE раз на одно приглашение. Общий предел MAX_PER_HOUR в час на все
приглашения клиентов защищает ящик отправителя и чужие адреса от потока писем.

Выключатель общий с приглашением админа: ECHO_ADMIN_INVITE_MAIL (решение 52, разрешение владельца на письма-приглашения
15.12.2026 и поручение владельца 18.12.2026 о персональном приглашении клиента). Выключен: письма нет, статус disabled,
приглашение действует, админ передает адрес кабинета сам.
"""
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from echo_api import access, client_seat, mail, mail_templates
from echo_api.models import AccessGrant, PlatformAuditLog, now
from echo_api.service_package import local_day

KIND = "client_invite"
MAX_PER_HOUR = 20
MAX_PER_INVITE = 5
RESEND_PAUSE = timedelta(minutes=10)
ACTION = "client.invite_mail"
RESULT_ACTION = "client.invite_mail_result"
LOCK = (186, 2)  # пространство advisory-блокировок писем приглашений: (186, 1) у приглашения админа
STATUSES = frozenset({"accepted", "unknown", "rejected", "disabled", "rate_limited", "inactive"})


def get_mailer():
    """Подменяется в тестах, как отправщик кодов входа."""
    return mail.send


def resend_after(grant: AccessGrant):
    """Когда можно отправить снова (None: можно сейчас)."""
    if grant.mail_sent_at is None:
        return None
    at = grant.mail_sent_at + RESEND_PAUSE
    return at if at > now() else None


def reserve(db: Session, grant: AccessGrant, enabled: bool, renew=None) -> tuple[str, bool]:
    """До commit. Вернуть (статус, отправлять ли). Пишет след в строку приглашения и запись журнала без адреса.
    renew (timedelta): повторная отправка продлевает срок от сейчас, только если письмо пытаемся отправить."""
    if not enabled:
        status, attempt = "disabled", False  # ни записи попытки, ни сети
    else:
        db.execute(select(func.pg_advisory_xact_lock(*LOCK)))  # только до commit резерва, не на время SMTP
        count = db.scalar(select(func.count()).select_from(PlatformAuditLog).where(
            PlatformAuditLog.action == ACTION,
            PlatformAuditLog.created_at >= now() - timedelta(hours=1),
            PlatformAuditLog.detail["mail_attempted"].as_boolean().is_(True),
        ))
        if count >= MAX_PER_HOUR:
            status, attempt = "rate_limited", False
        else:
            status, attempt = "unknown", True  # прервется до или после SMTP: доказательства приема не будет
    grant.mail_status = status
    if attempt:
        grant.mail_sent_at = now()
        grant.mail_count = (grant.mail_count or 0) + 1
        if renew is not None:
            grant.expires_at = now() + renew
    access.audit(db, None, ACTION, grant.id, mail_status=status, mail_attempted=attempt)
    return status, attempt


def complete(db: Session, grant_id, email: str, sender, app_origin: str, company: str | None) -> str:
    """Только после commit. Строка приглашения блокируется: если его уже отменили или использовали, письма нет;
    если отправка началась первой, отмена ждет ее конца. Ссылка в письме доступа не дает: вход только кодом из письма
    на этот адрес или через Яндекс ID с этой почтой."""
    try:
        grant = db.scalar(select(AccessGrant).where(
            AccessGrant.id == grant_id, AccessGrant.kind == KIND,
            AccessGrant.used_at.is_(None), AccessGrant.expires_at > now(),
        ).with_for_update())
        status = "inactive"
        if grant is not None:
            try:
                site = client_seat.site_name(db, grant)
                # 180: закрывающая кавычка не срезается пределом подстановки 200 (mail_templates._clean)
                about = "сайт компании «%s»" % company[:180] if company else "ваш сайт"
                until = local_day(grant.expires_at).strftime("%d.%m.%Y")  # дата по Москве
                letter = (mail_templates.render("client_invite", app_origin, about=about, until=until)
                          if site is None else
                          mail_templates.render("client_seat", app_origin, site=site, until=until))
                sender(email, letter.subject, letter.text, html=letter.html)
            except mail.MailDisabled:
                status = "disabled"  # ключей нет, сеть не использовалась
            except mail.MailRejected:
                status = "rejected"  # известный отказ Postbox
            except Exception:
                # неожиданная ошибка на границе отправщика: прием мог состояться, повторять нельзя; текст исключения
                # не пишем (в нем могут быть адрес и секреты)
                status = "unknown"
            else:
                status = "accepted"  # прием SMTP, не доставка в ящик
            grant.mail_status = status
        access.audit(db, None, RESULT_ACTION, grant_id, mail_status=status)
        db.commit()
        return status
    except SQLAlchemyError:
        db.rollback()  # резерв unknown остается
        return "unknown"
