"""Письмо клиенту без Telegram о том, что по проекту нужно действие (Issue #626, находки A8-04, A9-08).

Кому: владельцу проекта с подтвержденной почтой входа, который сам включил письма в «Уведомлениях»
(`membership.mail_notify`). О чем: статья или план месяца ждет согласования, подключение требует действия. То, что уже
приходит в привязанный чат Telegram, письмом не повторяется. Правила отбора статей и подключений те же, что у сводки
(`notify.digest`).

Когда: проход `echo-notify` (раз в 5 минут) с 10:00 до 20:00 по Москве. Письмо уходит, только когда появился пункт, о
котором еще не писали, и не чаще раза в `MIN_GAP`. Пункт, который закрылся, забывается: при повторе напишем снова.
Пункт резервируется до отправки. Неизвестный исход: письмо не повторяется. Отказ получателя или письма: повтор не раньше
чем через `MIN_GAP`. Postbox недоступен или отклонил ключ либо отправителя: резерв снимается, проход останавливается,
повтор следующим проходом. Клиент с остановленным обслуживанием (любая ступень `service_hold`) не получает писем.
Адреса и тексты в журнал не пишутся.
"""
import logging
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import mail, mail_templates, service_hold, strategy_service
from echo_api.config import get_settings
from echo_api.models import AppUser, Client, Connection, Membership, NotifyChat
from echo_api.notify import digest

log = logging.getLogger("echo.client_mail")

MSK = ZoneInfo("Europe/Moscow")
HOURS = range(10, 20)
MIN_GAP = timedelta(hours=20)
MAX_PER_RUN = 100  # у Postbox бесплатно 2000 писем в месяц: один прогон не съедает заметную часть
MAX_TITLES = 10
RUN_SECONDS = 120  # у службы echo-notify предел 10 минут на весь проход: медленный Postbox не должен его съесть
LOCK_KEY = 626_001


def available() -> bool:
    """Настроена ли отправка писем на этом сервере."""
    try:
        mail.MailConfig.from_env()
    except mail.MailDisabled:
        return False
    return True


def covered_by_telegram(db: Session, client_id) -> set[str]:
    """Виды сообщений, которые клиент уже получает в привязанном чате Telegram."""
    rows = db.scalars(select(NotifyChat.kinds).where(
        NotifyChat.client_id == client_id, NotifyChat.status == "active", NotifyChat.paused_at.is_(None),
        NotifyChat.consent_at.is_not(None)))
    return {kind for kinds in rows for kind in kinds or ()}


def items(db: Session, client_id, covered: set[str], moment: datetime) -> list[tuple[str, str]]:
    """Пункты письма: (ключ, строка). Ключ не меняется, пока пункт тот же; у статьи в ключе версия текста."""
    out: list[tuple[str, str]] = []
    if "awaiting" not in covered:
        if strategy_service.awaits_approval(db, client_id):
            out.append(("plan", "Ждет согласования план статей на месяц."))
        for row in digest.awaiting_articles(db, client_id, moment):
            out.append(("article:%s:%s" % (row.id, row.content_sha256),
                        "Статья ждет согласования: «%s»" % digest.clean(row.title, 150)))
    if "connections" not in covered:
        providers = db.scalars(select(Connection.provider).where(
            Connection.client_id == client_id, Connection.status == "needs_action").order_by(Connection.provider))
        for provider in providers:
            out.append(("connection:%s" % provider, "Подключение %s требует действия: %s." % (
                digest.PROVIDER_LABELS.get(provider, provider),
                digest.PROVIDER_ACTIONS.get(provider, "войдите заново в кабинете"))))
    return out


def lines_of(found: list[tuple[str, str]]) -> list[str]:
    articles = [text for key, text in found if key.startswith("article:")]
    other = [text for key, text in found if not key.startswith("article:")]
    if len(articles) > MAX_TITLES:
        articles = articles[:MAX_TITLES] + ["Ждут согласования еще статей: %d." % (len(articles) - MAX_TITLES)]
    return articles + other


def _membership(db: Session, user_id, client_id):
    return db.execute(select(Membership).where(
        Membership.user_id == user_id, Membership.client_id == client_id).with_for_update()).scalar_one_or_none()


def _one(factory, send, user_id, client_id, moment: datetime, app_origin: str) -> str | None:
    """Одно письмо одному человеку по одному проекту. Возвращает код исхода или None: писать не о чем."""
    with factory() as db, db.begin():
        member = _membership(db, user_id, client_id)
        user = db.get(AppUser, user_id)
        if (member is None or member.role != "owner" or member.mail_notify is not True or user is None
                or not user.email or user.disabled_at is not None):
            return None
        if service_hold.is_held(db, client_id, service_hold.LIGHT, moment):
            return None
        found = items(db, client_id, covered_by_telegram(db, client_id), moment)
        keys = {key for key, _ in found}
        known = set(member.mail_sent_keys or ())
        kept = sorted(known & keys)
        if not keys - known or (member.mail_sent_at is not None and moment - member.mail_sent_at < MIN_GAP):
            if kept != sorted(known):
                member.mail_sent_keys = kept
            return None
        address, previous = user.email, member.mail_sent_at
        subject, body = mail_templates.render("client_action", app_origin,
                                              project=db.get(Client, client_id).name, items=lines_of(found))
        member.mail_sent_keys, member.mail_sent_at = sorted(keys), moment  # резерв до сети
    try:
        send(address, subject, body)
    except (mail.MailRejected, mail.MailDisabled, mail.MailUnreachable) as exc:
        log.error("Письмо клиенту не принято: %s", type(exc).__name__)
        down = isinstance(exc, (mail.MailBlocked, mail.MailDisabled, mail.MailUnreachable))  # не ушли бы и остальные
        with factory() as db, db.begin():
            member = _membership(db, user_id, client_id)
            if member is not None and member.mail_sent_at == moment:
                member.mail_sent_keys = kept  # эти пункты не ушли
                if down:
                    member.mail_sent_at = previous  # повтор следующим проходом, а не через MIN_GAP
        return "down" if down else "rejected"
    except mail.MailError as exc:
        log.error("Прием письма клиенту не подтвержден: %s", type(exc).__name__)
        return "unknown"
    return "sent"


def run(factory, send=None, now: datetime | None = None, app_origin: str | None = None) -> Counter:
    """Проход писем. Второй одновременный проход выходит сразу (advisory lock)."""
    moment = now or datetime.now(UTC)
    if moment.astimezone(MSK).hour not in HOURS:
        return Counter()
    if send is None:
        if not available():
            return Counter({"mail_off": 1})
        send = mail.send
    app_origin = app_origin or get_settings().app_origin
    with factory() as lock_db:
        if not lock_db.scalar(select(func.pg_try_advisory_lock(LOCK_KEY))):
            return Counter({"skipped_busy": 1})
        try:
            return _run(factory, send, moment, app_origin)
        finally:
            lock_db.scalar(select(func.pg_advisory_unlock(LOCK_KEY)))


def _run(factory, send, moment: datetime, app_origin: str) -> Counter:
    counts: Counter = Counter()
    with factory() as db:
        targets = db.execute(
            select(Membership.user_id, Membership.client_id)
            .join(AppUser, AppUser.id == Membership.user_id)
            .where(Membership.mail_notify.is_(True), Membership.role == "owner", AppUser.email.is_not(None),
                   AppUser.disabled_at.is_(None))
            .order_by(Membership.mail_sent_at.asc().nulls_first(), Membership.client_id, Membership.user_id)).all()
    attempts, started = 0, time.monotonic()
    for user_id, client_id in targets:
        if attempts >= MAX_PER_RUN or time.monotonic() - started >= RUN_SECONDS:
            counts["run_limit"] += 1
            break
        try:
            outcome = _one(factory, send, user_id, client_id, moment, app_origin)
        except Exception as exc:  # noqa: BLE001 - один клиент не должен остановить остальных
            log.error("Письмо клиенту: сбой (%s)", type(exc).__name__)
            counts["failed"] += 1
            continue
        if outcome is not None:
            counts[outcome] += 1
            attempts += 1
        if outcome == "down":
            break
    return counts
