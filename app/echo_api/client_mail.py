"""Письмо клиенту без Telegram о том, что по проекту нужно действие (Issue #626, находки A8-04, A9-08).

Кому: владельцу проекта или клиенту, который вошел в кабинет сотрудника (`client_seat`), с подтвержденной почтой входа,
если он сам включил письма (`membership.mail_notify`). Клиенту сотрудника о подключениях и плане месяца не пишем: ими
занят сотрудник. Личный чат Telegram там тоже чат сотрудника, поэтому письма клиенту он не заменяет.
О чем: статья или план месяца ждет согласования, подключение требует действия. То, что уже приходит в привязанный чат
Telegram, письмом не повторяется. Правила отбора статей и подключений те же, что у сводки (`notify.digest`).

Готовый отчет (выключатель ECHO_REPORT_MAIL, по умолчанию выключен): только тому, кто отдельно согласился на письма об
отчете (`membership.mail_reports`, Issue #1461); отметка о письмах о действии этого согласия не дает, и наоборот.
Собранный в свой срок (не `late`) недельный отчет с числами Яндекса, если он не ждет отправки в Telegram и не ушел
туда, и месячный отчет. Только о последнем полном периоде, не старше REPORT_FRESH и только об отчете, собранном после
согласия. Ключ отправленного отчета
запоминается и тогда, когда пункта больше нет в списке (выключатель, привязка и отвязка чата): второго письма об одном
периоде нет.

Когда: проход `echo-notify` (раз в 5 минут) с 10:00 до 20:00 по Москве. Письмо уходит, только когда появился пункт, о
котором еще не писали, и не чаще раза в `MIN_GAP`. Пункт, который закрылся, забывается: при повторе напишем снова.
Пункт резервируется до отправки. Неизвестный исход: письмо не повторяется. Отказ получателя или письма: повтор не раньше
чем через `MIN_GAP`. Postbox недоступен или отклонил ключ либо отправителя: резерв снимается, проход останавливается,
повтор следующим проходом. Клиент с остановленным обслуживанием (любая ступень `service_hold`) не получает писем.
База восстановлена из копии: до решения человека письма стоят (`restore_guard`, Issue #1635).
В письме ссылка отписки в один шаг, она выключает обе отметки этого проекта (`mail_unsubscribe`).
Адреса и тексты в журнал не пишутся.
"""
import logging
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select, true
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Session

from echo_api import (
    client_seat,
    mail,
    mail_templates,
    mail_unsubscribe,
    monthly_report,
    service_hold,
    strategy_service,
    weekly_report,
)
from echo_api.config import get_settings
from echo_api.db_locks import client_first
from echo_api.models import (
    AppUser,
    Client,
    Connection,
    Membership,
    MonthlyReportPart,
    NotifyChat,
    NotifyReportMessage,
    WeeklyReportPart,
)
from echo_api.notify import digest, link
from echo_api.notify import report as notify_report
from echo_api.publishing import restore_guard

log = logging.getLogger("echo.client_mail")

MSK = ZoneInfo("Europe/Moscow")
HOURS = range(10, 20)
MIN_GAP = timedelta(hours=20)
MAX_PER_RUN = 100  # у Postbox бесплатно 2000 писем в месяц: один прогон не съедает заметную часть
MAX_TITLES = 10
RUN_SECONDS = 120  # у службы echo-notify предел 10 минут на весь проход: медленный Postbox не должен его съесть
LOCK_KEY = 626_001
REPORT_FRESH = timedelta(days=7)  # об отчете, собранном раньше, уже не пишем: это не новость
REPORT = "report:"  # начало ключа пункта о готовом отчете
MONTHS = ("январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь", "ноябрь",
          "декабрь")


def available() -> bool:
    """Настроена ли отправка писем на этом сервере."""
    try:
        mail.MailConfig.from_env()
    except mail.MailDisabled:
        return False
    return True


def _reaches(seat: bool):
    """Чат, который видит получатель письма. Личный чат привязывает только владелец: клиент сотрудника его не видит."""
    return NotifyChat.chat_type != "private" if seat else true()


def covered_by_telegram(db: Session, client_id, seat: bool = False) -> set[str]:
    """Виды сообщений, которые клиент уже получает в привязанном чате Telegram."""
    rows = db.scalars(select(NotifyChat.kinds).where(
        NotifyChat.client_id == client_id, _reaches(seat), NotifyChat.status == "active",
        NotifyChat.paused_at.is_(None), NotifyChat.consent_at.is_not(None), sql_text(link.person_allowed())))
    return {kind for kinds in rows for kind in kinds or ()}


def items(db: Session, client_id, covered: set[str], moment: datetime, seat: bool = False) -> list[tuple[str, str]]:
    """Пункты письма: (ключ, строка). Ключ не меняется, пока пункт тот же; у статьи в ключе версия текста."""
    out: list[tuple[str, str]] = []
    if "awaiting" not in covered:
        if not seat and strategy_service.awaits_approval(db, client_id):  # план месяца тоже за сотрудником
            out.append(("plan", "Ждет согласования план статей на месяц."))
        for row in digest.awaiting_articles(db, client_id, moment):
            out.append(("article:%s:%s" % (row.id, row.content_sha256),
                        "Статья ждет согласования: «%s»" % digest.clean(row.title, 150)))
    if "connections" not in covered and not seat:
        providers = db.scalars(select(Connection.provider).where(
            Connection.client_id == client_id, Connection.status == "needs_action").order_by(Connection.provider))
        for provider in providers:
            out.append(("connection:%s" % provider, "Подключение %s требует действия: %s." % (
                digest.PROVIDER_LABELS.get(provider, provider),
                digest.PROVIDER_ACTIONS.get(provider, "войдите заново в кабинете"))))
    return out


def report_items(db: Session, client_id, moment: datetime, since: datetime,
                 seat: bool = False) -> list[tuple[str, str | mail_templates.Link]]:
    """Пункты о готовых отчетах, собранных после `since` и не раньше REPORT_FRESH назад."""
    today = moment.astimezone(MSK).date()
    since = max(since, moment - REPORT_FRESH)
    out: list[tuple[str, str | mail_templates.Link]] = []
    week = weekly_report.last_complete_week(today)
    # Строка очереди появляется вместе с частями отчета. Нет строки (чат привязан позже) или Telegram не доставил
    # (failed, cancelled): отчет уходит письмом, даже если чат активен
    in_telegram = db.scalar(select(func.count()).select_from(NotifyReportMessage).join(
        NotifyChat, NotifyChat.id == NotifyReportMessage.chat_id).where(
        _reaches(seat), NotifyReportMessage.client_id == client_id, NotifyReportMessage.period == "week",
        NotifyReportMessage.week_start == week,
        NotifyReportMessage.status.not_in(("failed", "cancelled"))))
    if not in_telegram and db.scalar(
            select(func.count()).select_from(WeeklyReportPart).where(
                WeeklyReportPart.client_id == client_id, WeeklyReportPart.week_start == week,
                WeeklyReportPart.late.is_(False), WeeklyReportPart.built_at > since,
                # без чисел Яндекса писать не о чем: кнопки «Отчет» в «Моих сайтах» без него нет
                WeeklyReportPart.part == "summary_yandex",
                WeeklyReportPart.status.in_(("ok", "partial")))):
        out.append(("%sweek:%s" % (REPORT, week.isoformat()),
                    mail_templates.Link("Готов отчет за неделю с %s по %s." % (
                        week.strftime("%d.%m"), (week + timedelta(days=6)).strftime("%d.%m")),
                        "Открыть отчет", notify_report.week_path(client_id, week))))
    month = monthly_report.last_complete_month(today)
    head = db.get(MonthlyReportPart, (client_id, month, "header"))
    if head is not None and head.built_at > since:
        out.append(("%smonth:%s" % (REPORT, month.isoformat()[:7]),
                    "Готов отчет за %s %d: в кабинете «Аналитика», вкладка «Отчеты по месяцам»."
                    % (MONTHS[month.month - 1], month.year)))
    return out


def with_reports(keys: set[str], known: set[str]) -> list[str]:
    """Ключи для записи: текущие пункты и последний отправленный отчет каждого вида."""
    reports: dict[str, str] = {}
    for key in sorted(k for k in keys | known if k.startswith(REPORT)):
        reports[key.rsplit(":", 1)[0]] = key  # даты в ключах одной длины: последняя по порядку самая новая
    return sorted({k for k in keys if not k.startswith(REPORT)} | set(reports.values()))


def without_actions(keys: list | None) -> list[str] | None:
    """Письма о действии включили заново: о том, что ждет сейчас, напишем снова, об отправленном отчете нет."""
    return [k for k in keys or () if k.startswith(REPORT)] or None


def lines_of(found: list[tuple[str, str | mail_templates.Link]]) -> list[str | mail_templates.Link]:
    articles = [text for key, text in found if key.startswith("article:")]
    other = [text for key, text in found if not key.startswith("article:")]
    if len(articles) > MAX_TITLES:
        articles = articles[:MAX_TITLES] + ["Ждут согласования еще статей: %d." % (len(articles) - MAX_TITLES)]
    return articles + other


def _membership(db: Session, user_id, client_id):
    return db.execute(select(Membership).where(
        Membership.user_id == user_id, Membership.client_id == client_id).with_for_update()).scalar_one_or_none()


def _one(factory, send, user_id, client_id, moment: datetime, app_origin: str,
         reports: bool = False) -> str | None:
    """Одно письмо одному человеку по одному проекту. Возвращает код исхода или None: писать не о чем."""
    with factory() as db, db.begin():
        client_first(db, client_id)  # проверка оплаты ниже возьмет клиента, а смена проекта команды ждет членство с ним
        member = _membership(db, user_id, client_id)
        user = db.get(AppUser, user_id)
        if (member is None or not client_seat.may_consent(db, client_id, user_id) or user is None or not user.email
                or user.disabled_at is not None):
            return None
        seat = member.role != "owner"
        actions = member.mail_notify is True
        since = member.mail_reports_at if reports and member.mail_reports is True else None
        if not actions and since is None:
            return None
        if (service_hold.is_held(db, client_id, service_hold.LIGHT, moment)
                or restore_guard.outbound_block(db) is not None):
            return None
        found: list[tuple[str, str | mail_templates.Link]] = []
        if actions:
            found += items(db, client_id, covered_by_telegram(db, client_id, seat), moment, seat)
        if since is not None:
            found += report_items(db, client_id, moment, since, seat)
        keys = {key for key, _ in found}
        known = set(member.mail_sent_keys or ())
        kept = with_reports(known & keys, known)
        if not keys - known or (member.mail_sent_at is not None and moment - member.mail_sent_at < MIN_GAP):
            if kept != sorted(known):
                member.mail_sent_keys = kept
            return None
        address, previous = user.email, member.mail_sent_at
        # об отчете, о котором уже писали, второй строки нет; незакрытые действия повторяются в новом письме
        found = [(key, text) for key, text in found if not (key.startswith(REPORT) and key in known)]
        only_reports = all(key.startswith(REPORT) for key, _ in found)
        unsubscribe = mail_unsubscribe.link(user_id, client_id)
        letter = mail_templates.render("client_report" if only_reports else "client_action", app_origin,
                                       unsubscribe=unsubscribe, project=db.get(Client, client_id).name,
                                       items=lines_of(found))
        member.mail_sent_keys, member.mail_sent_at = with_reports(keys, known), moment  # резерв до сети
    try:
        send(address, letter.subject, letter.text, html=letter.html, unsubscribe=unsubscribe)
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
    with factory() as db:
        if restore_guard.outbound_block(db) is not None:
            return Counter({"restore_hold": 1})
    moment = now or datetime.now(UTC)
    if moment.astimezone(MSK).hour not in HOURS:
        return Counter()
    if send is None:
        if not available():
            return Counter({"mail_off": 1})
        send = mail.send
    app_origin = app_origin or get_settings().app_origin
    reports = get_settings().report_mail
    with factory() as lock_db:
        if not lock_db.scalar(select(func.pg_try_advisory_lock(LOCK_KEY))):
            return Counter({"skipped_busy": 1})
        try:
            return _run(factory, send, moment, app_origin, reports)
        finally:
            lock_db.scalar(select(func.pg_advisory_unlock(LOCK_KEY)))


def _run(factory, send, moment: datetime, app_origin: str, reports: bool) -> Counter:
    counts: Counter = Counter()
    chosen = [Membership.mail_notify.is_(True)]
    if reports:
        chosen.append(Membership.mail_reports.is_(True))
    with factory() as db:
        targets = db.execute(
            select(Membership.user_id, Membership.client_id)
            .join(AppUser, AppUser.id == Membership.user_id)
            .where(or_(*chosen), or_(Membership.role == "owner", client_seat.IS_SEAT), AppUser.email.is_not(None),
                   AppUser.disabled_at.is_(None))
            .order_by(Membership.mail_sent_at.asc().nulls_first(), Membership.client_id, Membership.user_id)).all()
    attempts, started = 0, time.monotonic()
    for user_id, client_id in targets:
        if attempts >= MAX_PER_RUN or time.monotonic() - started >= RUN_SECONDS:
            counts["run_limit"] += 1
            break
        try:
            outcome = _one(factory, send, user_id, client_id, moment, app_origin, reports)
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
