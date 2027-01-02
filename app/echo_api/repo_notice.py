"""Новый доступ к репозиторию сайта и включенное автослияние (решение 2109, Issue #787, #2123).

Повторного входа эти действия не требуют (решение 1735), поэтому о них сразу узнают владельцы проекта (письмо) и команда
(чат оповещений). Сайт ведет сотрудник: владелец он, а вошедший клиент (`client_seat`) получает свое письмо. Подключения
он не меняет, поэтому вместо «отключите» в письме сказано, кому написать. Письма идут только на подтвержденную почту
аккаунта. Больше DAY_LIMIT событий одного вида за сутки по одному проекту не рассылаем: общий запас писем нужен и для
входа. Виды считаются отдельно, чтобы за переключениями нельзя было спрятать новый доступ, а последнее сообщение
предупреждает, что следующих сегодня не будет.
"""
import logging
from datetime import timedelta
from typing import NamedTuple

from fastapi import BackgroundTasks, Depends
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from echo_api import alert_sites, alerts, client_seat, tg_format
from echo_api import email_auth as ea
from echo_api.config import Settings, get_settings
from echo_api.models import AppUser, AuditLog, Client, Membership, RepoAccess, Site, now

log = logging.getLogger("echo.repo_notice")

DAY_LIMIT = 5
CONNECTED, AUTO_MERGE = "repo_connected", "repo_auto_merge"  # шаблоны писем
SEAT = "_seat"  # окончание шаблона для вошедшего клиента
TEAM = {CONNECTED: "подключен новый доступ к репозиторию", AUTO_MERGE: "включено автоматическое слияние статей"}

LAST = "О следующих таких изменениях сегодня не напишем, проверяйте «Подключения»."
SEAT_LAST = "О следующих таких изменениях сегодня не напишем."  # подключения вошедший клиент не меняет


class Post(NamedTuple):
    """Чем отправлять письма (зависимость FastAPI)."""
    sender: object
    settings: Settings


def get_post(sender=Depends(ea.get_mailer), settings: Settings = Depends(get_settings)) -> Post:
    return Post(sender, settings)


def _today(db: Session, client_id, what: str) -> int:
    """Какое это событие своего вида за сутки, вместе с нынешним (запись в журнале уже есть)."""
    kind = [AuditLog.action == "repo.connect"] if what == CONNECTED else [
        AuditLog.action == "repo.auto_merge", AuditLog.detail["enabled"].as_boolean().is_(True),
        AuditLog.detail["was"].as_boolean().is_(False)]
    return db.scalar(select(func.count()).select_from(AuditLog).where(
        AuditLog.client_id == client_id, AuditLog.created_at > now() - timedelta(days=1), *kind)) or 0


def _emails(db: Session, client_id, who) -> list[str]:
    """Подтвержденные адреса участников проекта, подходящих под условие who."""
    return list(db.scalars(select(AppUser.email).join(Membership, Membership.user_id == AppUser.id).where(
        Membership.client_id == client_id, who, AppUser.disabled_at.is_(None),
        AppUser.email.is_not(None), AppUser.email_verified_at.is_not(None)).order_by(AppUser.email)))


def _team(what: str, site: str, client_id, last: bool) -> tg_format.Alert:
    text = "Echo AI: %s, %s.%s" % (site, TEAM[what], " " + LAST if last else "")
    rich = "<p>%s</p>" % tg_format.esc(text)
    if link := alert_sites.client_link(client_id):
        text += "\nОткрыть: " + link
        rich += "<p>%s</p>" % alert_sites.anchor(link, alert_sites.OPEN % site)
    return tg_format.Alert(text, rich)


def _mail(post: Post, what: str, email: str, **values) -> None:
    """Письма и изучение репозитория идут одной цепочкой: сбой письма не должен ее оборвать."""
    try:
        ea.send_notice(post.sender, what, email, post.settings.app_origin, **values)
    except Exception as e:  # noqa: BLE001 - доступ уже сохранен; в тексте сбоя может быть адрес
        log.error("Письмо о доступе к репозиторию не отправлено: %s", type(e).__name__)


def tell(db: Session, post: Post, tasks: BackgroundTasks, client_id, what: str) -> None:
    """Звать последним, когда доступ записан и ответ собран. Сбой уведомления не отменяет уже сделанное действие.
    Транзакцию закрывает: письма после ответа не держат соединение с базой."""
    try:
        number = _today(db, client_id, what)
        if number > DAY_LIMIT:
            log.warning("Доступ к репозиторию меняли больше %d раз за сутки: уведомление не отправлено", DAY_LIMIT)
            return
        slug, url, repo, merge_at = db.execute(
            select(Client.slug, Site.url, RepoAccess.repo, RepoAccess.auto_merge_at).select_from(Client)
            .outerjoin(Site, Site.client_id == Client.id).outerjoin(RepoAccess, RepoAccess.client_id == Client.id)
            .where(Client.id == client_id)).one()
        owners, seats = (_emails(db, client_id, who) if ea.email_enabled(post.settings) else []
                         for who in (Membership.role == "owner", client_seat.IS_SEAT))
    except SQLAlchemyError as e:
        log.error("Уведомление о доступе к репозиторию не собрано: %s", type(e).__name__)
        return
    finally:
        db.rollback()
    last = number == DAY_LIMIT
    how = "выходят на ваш сайт, Echo AI сам сливает свои запросы с ними" if merge_at else "выходят на ваш сайт"
    end = "ответьте на это письмо." + (" " + LAST if last else "")
    site = alert_sites.site_name(url, slug)
    for email in owners:
        tasks.add_task(_mail, post, what, email, site=site, repo=repo or "", how=how, end=end)
    how = "Echo AI добавляет в него готовые статьи, и они выходят на ваш сайт" if merge_at else (
        "через него статьи выходят на ваш сайт")
    end = "ответьте на это письмо." + (" " + SEAT_LAST if last else "")
    for email in seats:
        tasks.add_task(_mail, post, what + SEAT, email, site=site, repo=repo or "", how=how, end=end)
    alerts.send_async(_team(what, site, client_id, last))
