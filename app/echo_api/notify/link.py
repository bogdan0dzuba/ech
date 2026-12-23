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

from echo_api.models import Client, Membership, NotifyChat, NotifyLinkCode, NotifyMessage, NotifyReportMessage, now
from echo_api.publishing.content import audit as client_audit

CODE_TTL = timedelta(minutes=30)
CODES_PER_HOUR = 10
MAX_CHATS = 5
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


def issue(db: Session, client_id, user, purpose: str, bot: str) -> dict:
    """Новый код привязки. Транзакцию фиксирует вызывающий. Код возвращается один раз, дальше его не восстановить."""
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
                         code_sha256=code_hash(code), created_at=moment, expires_at=moment + CODE_TTL)
    db.add(row)
    client_audit(db, client_id, "notify.code", role="client", user_id=user.id, object_id=row.id, now=moment,
                 purpose=purpose)
    link = None
    if purpose == "private":
        link = "https://t.me/%s?start=%s" % (_bare(bot), code)
    elif purpose == "group":
        link = "https://t.me/%s?startgroup=%s" % (_bare(bot), code)
    return {"code": code, "link": link, "purpose": purpose, "expires_at": row.expires_at.isoformat(),
            "instruction": instruction(purpose, bot, code)}


@dataclass(frozen=True)
class Redeemed:
    status: str  # ok | bad_code | chat_limit
    client_name: str = ""
    chat_id: Optional[uuid.UUID] = None


def redeem(db: Session, code: str, tg_chat_id: int, chat_type: str, title: Optional[str],
           thread: Optional[int] = None) -> Redeemed:
    """Погасить код и привязать чат. Все действия в транзакции вызывающего (вместе с отметкой update_id).

    Параллельные погашения одного кода сериализует блокировка клиента, а решает условный UPDATE: код гасится один раз.
    Повторная привязка остановленного или заблокированного чата (client, tg_chat_id) возвращает его в `active` и
    сбрасывает причину; настройки, согласие и пауза сохраняются. У отвязанного в кабинете чата согласие и выбор
    сбрасываются: без нового сохранения в кабинете сводок нет."""
    purpose = PURPOSE_OF_CHAT.get(chat_type)
    if purpose is None or not CODE_RE.fullmatch(code or ""):
        return Redeemed("bad_code")
    digest = code_hash(code)
    found = db.execute(select(NotifyLinkCode.id, NotifyLinkCode.client_id, NotifyLinkCode.purpose)
                       .where(NotifyLinkCode.code_sha256 == digest)).first()
    if found is None or found.purpose != purpose:
        return Redeemed("bad_code")
    lock_client(db, found.client_id)
    existing = db.scalar(select(NotifyChat).where(NotifyChat.client_id == found.client_id,
                                                  NotifyChat.tg_chat_id == tg_chat_id))
    if active_chat_count(db, found.client_id, except_id=existing.id if existing is not None else None) >= MAX_CHATS:
        return Redeemed("chat_limit")
    used = db.execute(
        update(NotifyLinkCode)
        .where(NotifyLinkCode.id == found.id, NotifyLinkCode.used_at.is_(None), NotifyLinkCode.expires_at > func.now())
        .values(used_at=func.now())
        .returning(NotifyLinkCode.created_by)
    ).first()
    if used is None:  # срок вышел или код уже погашен (в том числе параллельным запросом)
        return Redeemed("bad_code")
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
    db.execute(update(NotifyLinkCode).where(NotifyLinkCode.id == found.id).values(used_chat=chat_id))
    client_audit(db, found.client_id, "notify.link", role="client", user_id=used.created_by, object_id=chat_id,
                 now=moment, chat_type=chat_type)
    name = db.scalar(select(Client.name).where(Client.id == found.client_id)) or ""
    return Redeemed("ok", name, chat_id)


def person_allowed(table: str = "notify_chat") -> str:
    """Условие SQL на чат: личный чат, привязанный по коду человека, которому отключили вход, данных клиента не получает
    (docs/TELEGRAM-NOTIFY.md, инвариант 1). Включили вход: сводки идут снова. Чей это Telegram, сервер не знает: если по
    коду сотрудника чат привязал клиент, сводки молчат и у него. Группы и каналы не трогаем.
    table: как таблица чата названа в запросе."""
    return ("NOT (%s.chat_type = 'private' AND EXISTS (SELECT 1 FROM app_user u WHERE u.id = %s.linked_by "
            "AND u.disabled_at IS NOT NULL))" % (table, table))


def cancel_pending(db: Session, chat_ids, reason: str, reports: bool = True, digests: bool = True) -> int:
    """Неотправленные сводки и тексты отчета этих чатов -> cancelled. Строки sending не трогаем: запрос уже мог уйти.
    reports/digests: какие очереди (снятие вида weekly_report отменяет только отчет, сводки идут по своим видам)."""
    ids = list(chat_ids)
    if not ids:
        return 0
    done = 0
    for use, model in ((digests, NotifyMessage), (reports, NotifyReportMessage)):
        if use:
            done += db.execute(update(model).where(model.chat_id.in_(ids), model.status == "pending")
                               .values(status="cancelled", error=reason[:64])).rowcount
    return done
