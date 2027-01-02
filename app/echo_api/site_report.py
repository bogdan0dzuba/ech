"""Недельный отчет по сайту из списка «Мои сайты» (Issue #1316, docs/WEEKLY-REPORT.md, раздел 7.4): посмотреть, скачать
PDF, отправить в Telegram, не заходя в кабинет сайта.

Своих чисел здесь нет: текст собирает `notify.report.render` из сохраненных частей недели, поэтому список, PDF и
сообщение в Telegram говорят одно и то же. Чисел Google нет ни в одном из них (решение 722, п. 5).

Отправка по нажатию кладет строку в ту же очередь `notify_report_message`: одно сообщение на чат и неделю, окно
10:00-20:00 по Москве, сбой и отписку разбирает тот же отправитель. Вид `weekly_report` это согласие чата; отправка
его включает, и дальше отчет приходит в этот чат сам. Чат на паузе, остановленный и заблокированный не пишется."""
import hashlib
import io
import uuid
from datetime import date, datetime, timedelta

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import audit_pdf, service_hold, weekly_report
from echo_api.models import AppUser, NotifyChat, NotifyLinkCode, NotifyReportMessage, Site, WeeklyReportPart, now
from echo_api.notify import bot as bot_mod
from echo_api.notify import link
from echo_api.notify import report as notify_report
from echo_api.notify.digest import FOOTER
from echo_api.publishing.content import audit

_AGAIN = ("cancelled", "failed", "skipped")  # точно не дошло: по нажатию можно поставить снова


class SendError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def latest(db: Session, client_id) -> tuple[date, str, str | None] | None:
    """(понедельник, текст отчета, он же таблицей) последней недели с числами; старше прошлой собранной
    недели не предлагаем."""
    last = weekly_report.last_complete_week(weekly_report._today())
    weeks: dict = {}
    for row in db.scalars(select(WeeklyReportPart).where(
            WeeklyReportPart.client_id == client_id,
            WeeklyReportPart.week_start.between(last - timedelta(days=7), last))):
        weeks.setdefault(row.week_start, {})[row.part] = row
    for week in sorted(weeks, reverse=True):
        parts = {name: {"status": r.status, "body": r.body} for name, r in weeks[week].items()}
        head = weeks[week].get("header")
        as_of = head.data_as_of if head else None
        text, rich = notify_report.message(client_id, week, parts, as_of)
        if text is not None:
            return week, text, rich
    return None


def _lines(text: str) -> list[str]:
    """Строки для экрана и PDF: без отписки и ссылки, они нужны только в чате."""
    return [line for line in text.split("\n") if line != FOOTER and not line.startswith(notify_report.OPEN)]


def group_url(chat: NotifyChat) -> str | None:
    """Ссылка на группу отчетов (или ее тему): открывается только у участников группы. Такой адрес есть у супергрупп,
    у обычной группы Telegram его нет."""
    number = str(chat.tg_chat_id)
    if chat.chat_type != "supergroup" or not number.startswith("-100"):
        return None
    return "https://t.me/c/%s/%d" % (number[4:], chat.tg_thread_id or 1)


def view(db: Session, client_id, owner: bool) -> dict:
    """Отчет строками и чаты сайта с состоянием отправки. Чаты видит только владелец проекта, как в «Уведомлениях»."""
    found = latest(db, client_id)
    out: dict = {"week_start": None, "week_end": None, "lines": [], "waiting": None, "expected": None, "bot": False,
                 "chats": []}
    if found is None:
        out["waiting"] = weekly_report.status_of(db, client_id)["report"]
        if out["waiting"] == "waiting" and not service_hold.is_held(db, client_id, service_hold.FULL):
            out["expected"] = weekly_report.expected(db, client_id)
    else:
        out |= {"week_start": found[0].isoformat(), "week_end": (found[0] + timedelta(days=6)).isoformat(),
                "lines": _lines(found[1])}
    if not owner:
        return out
    out["bot"] = bot_mod.bot_username(db) is not None
    sent = {}
    if found is not None:
        sent = dict(db.execute(select(NotifyReportMessage.chat_id, NotifyReportMessage.status).where(
            NotifyReportMessage.client_id == client_id, NotifyReportMessage.period == "week",
            NotifyReportMessage.week_start == found[0])).all())
    for chat in db.scalars(select(NotifyChat).where(NotifyChat.client_id == client_id, NotifyChat.status != "unlinked")
                           .order_by(NotifyChat.linked_at, NotifyChat.id)):
        out["chats"].append({
            "id": str(chat.id), "type": chat.chat_type, "title": chat.title, "thread_id": chat.tg_thread_id,
            "url": group_url(chat),
            "weekly": link.REPORT_KIND in (chat.kinds or []), "monthly": link.MONTH_KIND in (chat.kinds or []),
            "state": "paused" if chat.status == "active" and chat.paused_at is not None else chat.status,
            "sent": sent.get(chat.id)})
    return out


def _chat_to_write(db: Session, client_id, chat_id: uuid.UUID, moment: datetime) -> NotifyChat:
    """Чат этого сайта под блокировкой, в который бот может писать сейчас; иначе SendError с причиной."""
    held = link.lock_group_of(db, client_id, chat_id)
    # Блокировка чата держит и второе нажатие, и сборку недели: вставка строки со ссылкой на чат ждет ее конца.
    chat = db.scalar(select(NotifyChat).where(NotifyChat.id == chat_id, NotifyChat.client_id == client_id,
                                              NotifyChat.status != "unlinked").with_for_update())
    if chat is None:
        raise SendError("not_found")
    if chat.tg_chat_id != held:  # группа стала супергруппой: соседей по новому номеру мы не блокировали
        raise SendError("chat_moved")
    if bot_mod.bot_username(db) is None:
        raise SendError("bot_not_configured")
    if chat.status != "active":
        raise SendError("chat_stopped")
    if chat.paused_at is not None:
        raise SendError("chat_paused")
    if service_hold.is_held(db, client_id, service_hold.FULL, moment):  # отправитель такую строку отменит
        raise SendError("service_hold")
    return chat


def _queue(db: Session, chat: NotifyChat, period: str, start: date, text: str, rich: str | None, moment: datetime,
           again: tuple) -> datetime:
    """Поставить отчет в очередь этого чата, не раньше ближайшего окна отправки. Строка с этим ключом уже есть:
    ставится снова, только если ее состояние в `again`."""
    first = notify_report.first_send(moment)
    fresh = {"text": text, "rich": rich, "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
             "status": "pending", "attempts": 0, "not_before": first,
             "expires_at": first + notify_report.EXPIRES_AFTER, "error": None, "send_started_at": None,
             "tg_message_id": None}
    row = db.scalar(select(NotifyReportMessage).where(
        NotifyReportMessage.chat_id == chat.id, NotifyReportMessage.period == period,
        NotifyReportMessage.week_start == start).with_for_update())
    if row is None:
        db.add(NotifyReportMessage(client_id=chat.client_id, chat_id=chat.id, period=period, week_start=start,
                                   created_at=moment, **fresh))
    elif row.status in again:
        for key, value in fresh.items():
            setattr(row, key, value)
    else:
        raise SendError("already_sent" if row.status in ("sent", "unknown") else "already_queued")
    return first


def _agree(chat: NotifyChat, user: AppUser, moment: datetime) -> None:
    if chat.consent_at is None:
        chat.consent_at, chat.consent_by = moment, user.id


def send(db: Session, client_id, user: AppUser, chat_id: uuid.UUID, seen: date, moment: datetime) -> dict:
    """Поставить отчет в очередь этого чата. Уже отправленный или стоящий в очереди второй раз не уходит. `seen`:
    неделя, которую человек видел на экране; если собралась новая, сначала показать ее."""
    chat = _chat_to_write(db, client_id, chat_id, moment)
    found = latest(db, client_id)
    if found is None:
        raise SendError("no_report")
    week, text, rich = found
    if week != seen:
        raise SendError("report_changed")
    first = _queue(db, chat, "week", week, text, rich, moment, _AGAIN)
    enabled = notify_report.KIND not in (chat.kinds or [])
    if link.group_busy(db, client_id, chat.tg_chat_id, chat.chat_type, report=True):
        raise SendError("group_busy")
    if enabled:
        chat.kinds = [*(chat.kinds or []), notify_report.KIND]
    _agree(chat, user, moment)
    audit(db, client_id, "notify.report_send", role="client", user_id=user.id, object_id=chat.id, now=moment,
          week=week.isoformat(), enabled=enabled)
    db.commit()
    return {"send_after": first.isoformat(), "now": first == moment}


def send_sample(db: Session, client_id, user: AppUser, chat_id: uuid.UUID, moment: datetime) -> dict:
    """Пример в этот чат: по сообщению на каждый включенный отчет (не включен ни один: недельный). Чисел сайта в нем
    нет, выбор отчетов не меняется. Пример, который еще не ушел, второй раз не ставится."""
    chat = _chat_to_write(db, client_id, chat_id, moment)
    if link.group_busy(db, client_id, chat.tg_chat_id, chat.chat_type, report=True):
        raise SendError("group_busy")
    # ключ строки это день нажатия: поставленный вечером пример ждал бы утра вместе с поставленным после полуночи
    if db.scalar(select(NotifyReportMessage.id).where(
            NotifyReportMessage.chat_id == chat.id, NotifyReportMessage.period.in_(("week_sample", "month_sample")),
            NotifyReportMessage.status.in_(("pending", "sending")), NotifyReportMessage.expires_at > moment).limit(1)):
        raise SendError("already_queued")
    site = db.scalar(select(Site.url).where(Site.client_id == client_id))
    today = moment.astimezone(notify_report.MSK).date()
    periods = [p for p, kind in link.KIND_OF_PERIOD.items() if kind in (chat.kinds or [])] or ["week"]
    for period in periods:
        name = period + "_sample"
        text, rich = notify_report.sample(name, site, today)
        first = _queue(db, chat, name, today, text, rich, moment, (*_AGAIN, "sent", "unknown"))
    _agree(chat, user, moment)
    audit(db, client_id, "notify.report_sample", role="client", user_id=user.id, object_id=chat.id, now=moment,
          periods=periods)
    db.commit()
    return {"send_after": first.isoformat(), "now": first == moment, "count": len(periods)}


def choose(db: Session, client_id, user: AppUser, chat_id: uuid.UUID, weekly: bool, monthly: bool) -> dict:
    """Какие отчеты приходят в этот чат сами. Сводки чата не меняются. Снятый отчет, который еще не ушел, не уйдет."""
    held = link.lock_group_of(db, client_id, chat_id)
    chat = db.scalar(select(NotifyChat).where(NotifyChat.id == chat_id, NotifyChat.client_id == client_id,
                                              NotifyChat.status != "unlinked").with_for_update())
    if chat is None:
        raise SendError("not_found")
    if chat.tg_chat_id != held:
        raise SendError("chat_moved")
    was = set(link.REPORT_KINDS) & set(chat.kinds or [])
    want = {k for k, on in ((link.REPORT_KIND, weekly), (link.MONTH_KIND, monthly)) if on}
    if want - was and chat.status == "active" and link.group_busy(db, client_id, chat.tg_chat_id, chat.chat_type,
                                                                 report=True):
        raise SendError("group_busy")
    if want != was:
        moment = now()
        chat.kinds = [k for k in chat.kinds or [] if k not in link.REPORT_KINDS] + [
            k for k in link.REPORT_KINDS if k in want]
        link.cancel_reports(db, chat.id, was - want)
        if want:
            _agree(chat, user, moment)
        audit(db, client_id, "notify.settings", role="client", user_id=user.id, object_id=chat.id, now=moment,
              kinds=list(chat.kinds))
    db.commit()
    return {"weekly": weekly, "monthly": monthly}


def connect_group(db: Session, client_id, user: AppUser) -> dict:
    """Ссылка «добавить бота в группу» для отчета этого сайта: код внутри одноразовый и привязан к сайту, поэтому группа
    получит отчет только по нему. Отчет включается погашением кода, отдельной настройки не нужно."""
    bot = bot_mod.bot_username(db)
    if bot is None:
        raise SendError("bot_not_configured")
    try:
        issued = link.issue(db, client_id, user, "group", bot, report=True)
    except link.LinkError as e:
        raise SendError(e.code) from None
    db.commit()
    return {k: issued[k] for k in ("id", "link", "expires_at")}


def group_state(db: Session, client_id, code_id: uuid.UUID) -> dict:
    """Что стало со ссылкой: waiting, connected (и какой это чат), refused (группу занял другой сайт или чатов уже 5),
    expired."""
    row = db.scalar(select(NotifyLinkCode).where(NotifyLinkCode.id == code_id, NotifyLinkCode.client_id == client_id,
                                                 NotifyLinkCode.report.is_(True)))
    if row is None:
        raise SendError("not_found")
    chat = db.get(NotifyChat, row.used_chat) if row.used_chat is not None else None
    if row.used_at is not None:
        state = "connected" if chat is not None else "refused"
    else:
        state = "waiting" if row.expires_at > now() else "expired"
    return {"state": state, "chat": chat and {"type": chat.chat_type, "title": chat.title}}


def disconnect(db: Session, client_id, user: AppUser, chat_id: uuid.UUID) -> None:
    """Отвязать чат этого сайта, не заходя в его кабинет: то же, что «Отвязать» в «Уведомлениях»."""
    chat = db.scalar(select(NotifyChat).where(NotifyChat.id == chat_id, NotifyChat.client_id == client_id,
                                              NotifyChat.status != "unlinked").with_for_update())
    if chat is None:
        raise SendError("not_found")
    link.unlink(db, client_id, user.id, chat)
    db.commit()


def pdf(text: str, week: date) -> bytes:
    """Страница A4 с теми же строками. Подпись до двоеточия мелко, число крупно."""
    audit_pdf._fonts()
    grey = colors.HexColor("#555555")
    h1 = ParagraphStyle("h1", fontName="Echo-Bold", fontSize=18, leading=24, spaceAfter=4)
    note = ParagraphStyle("note", fontName="Echo", fontSize=9, leading=13, textColor=grey)
    label = ParagraphStyle("label", fontName="Echo", fontSize=10, leading=14, textColor=grey, spaceBefore=10)
    value = ParagraphStyle("value", fontName="Echo-Bold", fontSize=13, leading=18)
    lines = _lines(text)
    end = week + timedelta(days=6)
    site = next((x.split(": ", 1)[1] for x in lines if x.startswith("Сайт: ")), "")
    story = [Paragraph("Отчет за неделю", h1),
             Paragraph(audit_pdf._t("%s, %s - %s" % (site, week.strftime("%d.%m.%Y"), end.strftime("%d.%m.%Y"))
                                    if site else "%s - %s" % (week.strftime("%d.%m.%Y"), end.strftime("%d.%m.%Y"))),
                       note), Spacer(1, 4 * mm)]
    for line in lines[1:]:
        if line.startswith(("Сайт: ", "Google: ")):
            continue
        head, sep, rest = line.partition(": ")
        if sep:
            story += [Paragraph(audit_pdf._t(head), label), Paragraph(audit_pdf._t(rest[:1].upper() + rest[1:]), value)]
        else:
            story += [Spacer(1, 2 * mm), Paragraph(audit_pdf._t(line), note)]
    story += [Paragraph("Данные Google в этот файл не входят.", note)]
    out = io.BytesIO()
    SimpleDocTemplate(out, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm,
                      bottomMargin=18 * mm, title="Отчет за неделю %s" % site, author="Echo AI").build(story)
    return out.getvalue()
