"""Коды привязки чата и сами привязки (решение 51, инварианты 7 и 10 docs/TELEGRAM-NOTIFY.md).

Код: 128 бит случайности (secrets.token_urlsafe(16) = 22 знака base64url, входит в предел 64 знака deep link
Telegram). В базе только sha256, срок 30 минут, погашение одним условным UPDATE. Назначение кода (личный чат,
группа, канал) должно совпасть с типом чата, иначе код не гасится. Коды выдает только владелец клиента.
"""
import hashlib
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Optional

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from echo_api import hidden_projects
from echo_api.models import (
    AppUser,
    Client,
    Membership,
    NotifyChat,
    NotifyLinkCode,
    NotifyMessage,
    NotifyReportMessage,
    Site,
    now,
)
from echo_api.publishing.content import audit as client_audit

CODE_TTL = timedelta(minutes=30)
CODES_PER_HOUR = 10
MAX_CHATS = 5
REPORT_KIND = "weekly_report"  # вид чата: согласие на недельный отчет
MONTH_KIND = "monthly_report"  # то же на месячный
REPORT_KINDS = (REPORT_KIND, MONTH_KIND)
# период строки очереди -> вид чата, который ее разрешает; пример человек просит сам, вид ему не нужен
KIND_OF_PERIOD = {"week": REPORT_KIND, "month": MONTH_KIND}
PURPOSES = ("private", "group", "channel")
CODE_RE = re.compile(r"[A-Za-z0-9_-]{22}")
# тип чата Telegram -> какое назначение кода ему подходит
PURPOSE_OF_CHAT = {"private": "private", "group": "group", "supergroup": "group", "channel": "channel"}


class LinkError(ValueError):
    """code уходит в ответ API как {"error": code}."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def code_hash(code: str) -> bytes:
    return hashlib.sha256(code.encode("utf-8")).digest()


def lock_client(db: Session, client_id) -> None:
    """Сериализовать выдачу и погашение кодов клиента: пределы (10 кодов в час, 5 чатов) и «один раз»."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": "notify_link:%s" % client_id})


def lock_group(db: Session, tg_chat_id: int) -> None:
    """Сериализовать привязки и включение отчета в одном Telegram-чате у разных клиентов. Берется после блокировки
    клиента и до строки notify_chat: в другом порядке встреча с погашением кода отменила бы одного из двоих."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": "notify_tg:%s" % tg_chat_id})


def lock_group_of(db: Session, client_id, chat_id) -> int | None:
    """То же по строке чата своего клиента; строку саму не блокирует. Возвращает номер, под который взят замок: пока
    его ждали, группа могла стать супергруппой, поэтому после блокировки строки вызывающий сверяет с ним tg_chat_id."""
    tg_chat_id = db.scalar(select(NotifyChat.tg_chat_id).where(NotifyChat.id == chat_id,
                                                               NotifyChat.client_id == client_id))
    if tg_chat_id is not None:
        lock_group(db, tg_chat_id)
    return tg_chat_id


def group_busy(db: Session, client_id, tg_chat_id: int, chat_type: str, report: bool) -> bool:
    """Отчет сайта не показываем людям другого сайта: группа и канал с отчетом принадлежат одному клиенту
    (docs/TELEGRAM-NOTIFY.md, инвариант 10). report: этот клиент сам включает отчет, тогда мешает любой чужой активный
    чат; иначе только чужой чат с отчетом. Личного чата не касается: там один читатель. Вызывать под lock_group."""
    if chat_type == "private":
        return False
    query = select(NotifyChat.id).where(NotifyChat.tg_chat_id == tg_chat_id, NotifyChat.client_id != client_id,
                                        NotifyChat.status == "active").execution_options(**hidden_projects.SEE)
    if not report:
        query = query.where(NotifyChat.kinds.overlap(list(REPORT_KINDS)))
    return db.scalar(query.limit(1)) is not None


def active_chat_count(db: Session, client_id, except_id=None) -> int:
    """Предел 5 считает только активные чаты: остановленный или заблокированный чат можно привязать заново новым
    кодом, даже если у клиента уже 5 чатов (иначе пришлось бы отвязать его и потерять настройки)."""
    query = select(func.count()).select_from(NotifyChat).where(NotifyChat.client_id == client_id,
                                                                NotifyChat.status == "active")
    if except_id is not None:
        query = query.where(NotifyChat.id != except_id)
    return db.scalar(query)


def _bare(bot: str) -> str:
    return bot.lstrip("@")


def instruction(purpose: str, bot: str, code: str) -> str:
    if purpose == "private":
        return "Откройте ссылку в Telegram и нажмите «Start». Код действует 30 минут и работает один раз."
    if purpose == "group":
        return ("Откройте ссылку в Telegram, выберите группу и добавьте бота: сводки пойдут в общий чат группы. "
                "Для темы группы с темами ссылку не открывайте: добавьте бота в группу сами и напишите в нужной теме "
                "/start@%s %s. Код действует 30 минут и работает один раз." % (_bare(bot), code))
    return ("Сначала добавьте бота %s администратором канала с правом публикации, потом опубликуйте в канале "
            "сообщение: /start %s. После привязки этот пост можно удалить. Код действует 30 минут и работает один раз. "
            "Проверьте в кабинете, что привязан именно ваш канал." % (bot, code))


def issue(db: Session, client_id, user, purpose: str, bot: str, report: bool = False) -> dict:
    """Новый код привязки. Транзакцию фиксирует вызывающий. Код возвращается один раз, дальше его не восстановить.
    report: владелец нажал «Подключить группу» у отчета, это его согласие на отчеты в чат, где код погасят."""
    if purpose not in PURPOSES:
        raise LinkError("invalid_request")
    lock_client(db, client_id)
    if db.scalar(select(Membership.user_id).where(Membership.client_id == client_id, Membership.user_id == user.id,
                                                  Membership.role == "owner")) is None:
        raise LinkError("owner_only")  # проект передали, пока запрос ждал блокировку
    moment = now()
    recent = db.scalar(select(func.count()).select_from(NotifyLinkCode).where(
        NotifyLinkCode.client_id == client_id, NotifyLinkCode.created_at > moment - timedelta(hours=1)))
    if recent >= CODES_PER_HOUR:
        raise LinkError("rate_limited")
    if active_chat_count(db, client_id) >= MAX_CHATS:
        raise LinkError("chat_limit")
    code = secrets.token_urlsafe(16)
    row = NotifyLinkCode(id=uuid.uuid4(), client_id=client_id, created_by=user.id, purpose=purpose,
                         code_sha256=code_hash(code), created_at=moment, expires_at=moment + CODE_TTL,
                         report=report or None)
    db.add(row)
    client_audit(db, client_id, "notify.code", role="client", user_id=user.id, object_id=row.id, now=moment,
                 purpose=purpose, **({"report": True} if report else {}))
    link = None
    if purpose == "private":
        link = "https://t.me/%s?start=%s" % (_bare(bot), code)
    elif purpose == "group":
        link = "https://t.me/%s?startgroup=%s" % (_bare(bot), code)
    return {"id": str(row.id), "code": code, "link": link, "purpose": purpose, "expires_at": row.expires_at.isoformat(),
            "instruction": instruction(purpose, bot, code)}


@dataclass(frozen=True)
class Redeemed:
    status: str  # ok | bad_code | chat_limit | group_busy
    client_name: str = ""
    chat_id: Optional[uuid.UUID] = None
    report: bool = False  # код от отчета: чату включены отчеты
    site: Optional[str] = None  # адрес сайта проекта
    paused: bool = False


def _owner_stands(db: Session, client_id, user_id) -> bool:
    """Выдавший код все еще владелец проекта и может войти: иначе его согласие на отчет больше не действует."""
    return db.scalar(select(AppUser.id).join(Membership, Membership.user_id == AppUser.id).where(
        AppUser.id == user_id, AppUser.disabled_at.is_(None), Membership.client_id == client_id,
        Membership.role == "owner")) is not None


def redeem(db: Session, code: str, tg_chat_id: int, chat_type: str, title: Optional[str],
           thread: Optional[int] = None) -> Redeemed:
    """Погасить код и привязать чат. Все действия в транзакции вызывающего (вместе с отметкой update_id).

    Параллельные погашения одного кода сериализует блокировка клиента, а решает условный UPDATE: код гасится один раз.
    Повторная привязка остановленного или заблокированного чата (client, tg_chat_id) возвращает его в `active` и
    сбрасывает причину; настройки, согласие и пауза сохраняются. У отвязанного в кабинете чата согласие и выбор
    сбрасываются: без нового сохранения в кабинете сводок нет. Код от отчета (`report`) добавляет чату оба вида
    отчета (REPORT_KINDS) и согласие выдавшего код (он еще владелец, вход открыт); остальной выбор и паузу
    не меняет. Группа,
    занятая другим клиентом, не привязывается, а код гасится: его уже увидели чужие люди, и он открыл бы им отчет."""
    purpose = PURPOSE_OF_CHAT.get(chat_type)
    if purpose is None or not CODE_RE.fullmatch(code or ""):
        return Redeemed("bad_code")
    digest = code_hash(code)
    found = db.execute(select(NotifyLinkCode.id, NotifyLinkCode.client_id, NotifyLinkCode.purpose,
                              NotifyLinkCode.report, NotifyLinkCode.created_by)
                       .where(NotifyLinkCode.code_sha256 == digest)).first()
    if found is None or found.purpose != purpose:
        return Redeemed("bad_code")
    lock_client(db, found.client_id)
    lock_group(db, tg_chat_id)
    existing = db.scalar(select(NotifyChat).where(NotifyChat.client_id == found.client_id,
                                                  NotifyChat.tg_chat_id == tg_chat_id))
    full = active_chat_count(db, found.client_id, except_id=existing.id if existing is not None else None) >= MAX_CHATS
    if full and not found.report:
        return Redeemed("chat_limit")
    kept = existing.kinds or [] if existing is not None and existing.status != "unlinked" else []
    # обычный код вернул бы остановленному чату прежний отчет
    reports = bool(found.report) or bool(set(REPORT_KINDS) & set(kept))
    if reports and not _owner_stands(db, found.client_id, found.created_by):
        return Redeemed("bad_code", report=bool(found.report))
    used = db.execute(
        update(NotifyLinkCode)
        .where(NotifyLinkCode.id == found.id, NotifyLinkCode.used_at.is_(None), NotifyLinkCode.expires_at > func.now())
        .values(used_at=func.now())
        .returning(NotifyLinkCode.created_by)
    ).first()
    if used is None:  # срок вышел или код уже погашен (в том числе параллельным запросом)
        return Redeemed("bad_code", report=bool(found.report))
    if full:  # код отчета гасим и здесь: его видели в группе, а в другой он включил бы отчет
        return Redeemed("chat_limit", report=True)
    if group_busy(db, found.client_id, tg_chat_id, chat_type, reports):
        return Redeemed("group_busy")
    moment = now()
    # у личного чата имя человека не храним (в Telegram у него и нет title)
    stored_title = None if chat_type == "private" else ((title or "").strip()[:128] or None)
    chat_id = db.execute(
        pg_insert(NotifyChat).values(
            id=uuid.uuid4(), client_id=found.client_id, tg_chat_id=tg_chat_id, chat_type=chat_type,
            title=stored_title, tg_thread_id=thread, status="active", linked_by=used.created_by, linked_at=moment)
        .on_conflict_do_update(
            constraint="uq_notify_chat_client_tg",
            set_={"status": "active", "status_reason": None, "chat_type": chat_type, "title": stored_title,
                  "tg_thread_id": thread, "linked_by": used.created_by, "linked_at": moment})
        .returning(NotifyChat.id)
    ).scalar_one()
    if existing is not None and existing.status == "unlinked":
        # отвязанный в кабинете чат начинает с чистого листа: прежнее согласие не действует, выбор «что присылать»
        # нужно сохранить заново (инвариант 1). Остановленный и заблокированный чат настройки сохраняет.
        db.execute(update(NotifyChat).where(NotifyChat.id == chat_id)
                   .values(kinds=[], consent_at=None, consent_by=None, paused_at=None))
    if found.report:
        for kind in REPORT_KINDS:
            db.execute(update(NotifyChat).where(NotifyChat.id == chat_id, ~NotifyChat.kinds.contains([kind]))
                       .values(kinds=func.array_append(NotifyChat.kinds, kind)))
        db.execute(update(NotifyChat).where(NotifyChat.id == chat_id, NotifyChat.consent_at.is_(None))
                   .values(consent_at=moment, consent_by=used.created_by))
    db.execute(update(NotifyLinkCode).where(NotifyLinkCode.id == found.id).values(used_chat=chat_id))
    client_audit(db, found.client_id, "notify.link", role="client", user_id=used.created_by, object_id=chat_id,
                 now=moment, chat_type=chat_type, **({"report": True} if found.report else {}))
    name = db.scalar(select(Client.name).where(Client.id == found.client_id)) or ""
    site = db.scalar(select(Site.url).where(Site.client_id == found.client_id))
    if not found.report:
        return Redeemed("ok", name, chat_id, False, site)
    return Redeemed("ok", name, chat_id, True, site,
                    db.scalar(select(NotifyChat.paused_at).where(NotifyChat.id == chat_id)) is not None)


def unlink(db: Session, client_id, user_id, chat: NotifyChat) -> None:
    """Отвязать чат, строка которого уже под FOR UPDATE. В чат ничего не пишется. Фиксирует вызывающий."""
    chat.status, chat.status_reason = "unlinked", "unlinked"
    cancel_pending(db, [chat.id], "unlinked")
    client_audit(db, client_id, "notify.unlink", role="client", user_id=user_id, object_id=chat.id, now=now())


def person_allowed(table: str = "notify_chat") -> str:
    """Условие SQL на чат: личный чат, привязанный по коду человека, которому отключили вход, данных клиента не получает
    (docs/TELEGRAM-NOTIFY.md, инвариант 1). Включили вход: сводки идут снова. Чей это Telegram, сервер не знает: если по
    коду сотрудника чат привязал клиент, сводки молчат и у него. Группы и каналы не трогаем.
    table: как таблица чата названа в запросе."""
    return ("NOT (%s.chat_type = 'private' AND EXISTS (SELECT 1 FROM app_user u WHERE u.id = %s.linked_by "
            "AND u.disabled_at IS NOT NULL))" % (table, table))


def cancel_reports(db: Session, chat_id, removed) -> None:
    """Сняли галочку отчета: его неотправленная строка не уйдет. Сводки, другой отчет и пример не трогаем."""
    periods = [period for period, kind in KIND_OF_PERIOD.items() if kind in removed]
    db.execute(update(NotifyReportMessage).where(
        NotifyReportMessage.chat_id == chat_id, NotifyReportMessage.status == "pending",
        NotifyReportMessage.period.in_(periods)).values(status="cancelled", error="kind_removed"))


def cancel_pending(db: Session, chat_ids, reason: str) -> int:
    """Неотправленные сводки и тексты отчета этих чатов -> cancelled. Строки sending не трогаем: запрос уже мог уйти."""
    ids = list(chat_ids)
    if not ids:
        return 0
    done = 0
    for model in (NotifyMessage, NotifyReportMessage):
        done += db.execute(update(model).where(model.chat_id.in_(ids), model.status == "pending")
                           .values(status="cancelled", error=reason[:64])).rowcount
    return done
