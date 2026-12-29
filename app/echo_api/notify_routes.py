"""API кабинета для бота уведомлений Telegram (/api/notify/*, решение 51, docs/TELEGRAM-NOTIFY.md).

Только владелец клиента (зависимость owner; письма на почту еще и клиент сотрудника, reader), клиент берется из сессии,
не из запроса; чат другого клиента: 404.
Каждое изменение пишется в audit_log клиента. Токена бота здесь нет: клиент видит только имя бота.
"""
import uuid
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictBool, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import client_mail, client_seat
from echo_api.api_routes import Current, current, owner
from echo_api.config import get_settings
from echo_api.database import get_db
from echo_api.db_locks import client_first, person_first
from echo_api.models import Membership, NotifyChat, now
from echo_api.notify import bot as bot_mod
from echo_api.notify import link
from echo_api.notify.digest import KINDS as DIGEST_KINDS
from echo_api.notify.digest import SLOTS
from echo_api.publishing.content import audit as client_audit

router = APIRouter(prefix="/api/notify/telegram")
FREQUENCIES = tuple(SLOTS)
KINDS = DIGEST_KINDS + link.REPORT_KINDS  # виды сообщений: сводки и отчеты (по умолчанию ничего не выбрано)
UNAVAILABLE_KINDS = ("positions",)  # нет сборщика позиций: галочку выбрать нельзя (нет данных, а не ноль)
BLOCKED_STATES = ("blocked",)


class CodeIn(BaseModel):
    purpose: Literal["private", "group", "channel"]


class ChatPatch(BaseModel):
    frequency: Optional[Literal["daily1", "daily2", "daily3", "weekly"]] = None
    kinds: Optional[list[StrictStr]] = None
    paused: Optional[StrictBool] = None


def _error(code: str, status: int = 400, **headers) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status, headers=headers or None)


def chat_view(chat: NotifyChat) -> dict:
    return {
        "id": str(chat.id),
        "chat_type": chat.chat_type,
        "title": chat.title,
        "thread_id": chat.tg_thread_id,  # тема группы или None (весь чат)
        "status": chat.status,
        "status_reason": chat.status_reason,
        "needs_relink": chat.status in ("blocked", "stopped"),  # вернуть можно только новым кодом
        "frequency": chat.frequency,
        "kinds": list(chat.kinds or []),
        "consent_at": chat.consent_at.isoformat() if chat.consent_at else None,
        "paused": chat.paused_at is not None,
        "paused_at": chat.paused_at.isoformat() if chat.paused_at else None,
        "linked_at": chat.linked_at.isoformat(),
        "last_sent_at": chat.last_sent_at.isoformat() if chat.last_sent_at else None,
    }


def _chat(db: Session, cur: Current, chat_id: str, lock: bool = False) -> NotifyChat:
    """Чат только своего клиента и не отвязанный: иначе 404 (чужой чат неотличим от несуществующего)."""
    try:
        cid = uuid.UUID(chat_id)
    except ValueError:
        raise HTTPException(404, "not_found") from None
    query = select(NotifyChat).where(NotifyChat.id == cid, NotifyChat.client_id == cur.client.id,
                                     NotifyChat.status != "unlinked")
    chat = db.scalar(query.with_for_update() if lock else query)
    if chat is None:
        raise HTTPException(404, "not_found")
    return chat


@router.get("")
def overview(cur: Current = Depends(owner), db: Session = Depends(get_db)):
    chats = db.scalars(select(NotifyChat).where(NotifyChat.client_id == cur.client.id, NotifyChat.status != "unlinked")
                       .order_by(NotifyChat.linked_at, NotifyChat.id))
    bot = bot_mod.bot_username(db)
    return {
        "configured": bot is not None,
        "bot": bot,
        "frequencies": list(FREQUENCIES),
        "kinds": [{"kind": k, "available": True} for k in KINDS]
        + [{"kind": k, "available": False} for k in UNAVAILABLE_KINDS],
        "max_chats": link.MAX_CHATS,
        "chats": [chat_view(c) for c in chats],
    }


@router.post("/codes", status_code=201)
def new_code(body: CodeIn, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    bot = bot_mod.bot_username(db)
    if bot is None:
        return _error("bot_not_configured", 409)
    try:
        issued = link.issue(db, cur.client.id, cur.user, body.purpose, bot)
    except link.LinkError as e:
        db.rollback()
        if e.code == "rate_limited":
            return _error("rate_limited", 429, **{"Retry-After": "3600"})
        return _error(e.code, 409)
    db.commit()
    return {k: v for k, v in issued.items() if k != "id"}


@router.patch("/chats/{chat_id}")
def change_chat(chat_id: str, body: ChatPatch, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    seen = _chat(db, cur, chat_id).id
    reports = body.kinds is not None and bool(set(link.REPORT_KINDS) & set(body.kinds))
    held = link.lock_group_of(db, cur.client.id, seen) if reports else None
    chat = _chat(db, cur, chat_id, lock=True)
    if reports and chat.tg_chat_id != held:  # группа стала супергруппой: соседей по новому номеру мы не блокировали
        db.rollback()
        return _error("chat_moved", 409)
    moment = now()
    detail: dict = {}
    if body.kinds is not None:
        kinds = list(dict.fromkeys(body.kinds))
        if any(k in UNAVAILABLE_KINDS for k in kinds):
            db.rollback()
            return _error("kind_unavailable")
        if any(k not in KINDS for k in kinds):
            db.rollback()
            return _error("invalid_request")
        if kinds != list(chat.kinds or []):
            was, now_on = ({k for k in link.REPORT_KINDS if k in source} for source in (chat.kinds or [], kinds))
            if now_on - was and chat.status == "active" and link.group_busy(
                    db, cur.client.id, chat.tg_chat_id, chat.chat_type, report=True):
                db.rollback()
                return _error("group_busy", 409)  # отчет увидели бы люди другого сайта
            link.cancel_reports(db, chat.id, was - now_on)  # снятая галочка: отчет не уйдет
            chat.kinds = kinds
            detail["kinds"] = kinds
        if kinds and chat.consent_at is None:  # первое сохранение с непустым выбором = согласие на отправку в чат
            chat.consent_at, chat.consent_by = moment, cur.user.id
            detail["consent"] = True
    if body.frequency is not None and body.frequency != chat.frequency:
        chat.frequency = body.frequency
        detail["frequency"] = body.frequency
    if body.paused is not None and body.paused != (chat.paused_at is not None):
        chat.paused_at = moment if body.paused else None
        detail["paused"] = body.paused
        if body.paused:
            link.cancel_pending(db, [chat.id], "paused")
    if detail:
        client_audit(db, cur.client.id, "notify.settings", role="client", user_id=cur.user.id, object_id=chat.id,
                     now=moment, **detail)
    db.commit()
    return chat_view(chat)


@router.delete("/chats/{chat_id}", status_code=204)
def unlink_chat(chat_id: str, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Отвязать: unlinked, неотправленные сводки cancelled. В чат ничего не пишется."""
    chat = _chat(db, cur, chat_id, lock=True)
    link.unlink(db, cur.client.id, cur.user.id, chat)
    db.commit()
    return Response(status_code=204)


# ---------- письма на почту (Issue #626, echo_api.client_mail) ----------
mail_router = APIRouter(prefix="/api/notify/mail")


class MailIn(BaseModel):
    """Меняется только названное: on это письма о нужном действии, reports_on о готовом отчете (Issue #1461)."""
    on: StrictBool | None = None
    reports_on: StrictBool | None = None


def _member(db: Session, cur: Current, lock: bool = False) -> Membership:
    query = select(Membership).where(Membership.user_id == cur.user.id, Membership.client_id == cur.client.id)
    member = db.scalar(query.with_for_update() if lock else query)
    if member is None:  # проект передали, пока запрос ждал
        raise HTTPException(403, "owner_only")
    return member


def _mail_view(cur: Current, member: Membership) -> dict:
    return {"available": client_mail.available(), "address": cur.user.email, "on": member.mail_notify is True,
            "reports": get_settings().report_mail, "reports_on": member.mail_reports is True,
            # человек уже выбирал, получать ли письма (в том числе отказался): вопрос на «Обзоре» больше не задается
            "asked": member.mail_notify is not None or member.mail_reports is not None}


def reader(cur: Current = Depends(current), db: Session = Depends(get_db)) -> Current:
    """Письма получает владелец проекта или клиент, который вошел в кабинет, где сайт ведет сотрудник (client_seat)."""
    if cur.role == "owner" or (cur.role == "member" and client_seat.may_consent(db, cur.client.id, cur.user.id)):
        return cur
    raise HTTPException(403, "owner_only")


@mail_router.get("")
def mail_state(cur: Current = Depends(reader), db: Session = Depends(get_db)):
    """Выбор самого вошедшего человека по этому проекту. address: почта входа, на нее и уходят письма."""
    return _mail_view(cur, _member(db, cur))


@mail_router.put("")
def mail_change(body: MailIn, cur: Current = Depends(reader), db: Session = Depends(get_db)):
    if body.on is None and body.reports_on is None:
        return _error("invalid_request")
    if (body.on or body.reports_on) and not cur.user.email:
        return _error("email_required", 409)
    if body.reports_on and not get_settings().report_mail:
        return _error("reports_off", 409)  # кабинет этой отметки не показывает: соглашаться пока не на что
    person_first(db, cur.user.id)  # человек и клиент раньше членства: смена владельца держит клиента и ждет его
    client_first(db, cur.client.id)
    member = _member(db, cur, lock=True)
    moment, changed = now(), {}
    if body.on is not None and body.on is not member.mail_notify:  # отказ на вопрос тоже запоминается
        member.mail_notify = changed["on"] = body.on
        if body.on:  # согласие: с этого момента; первое письмо расскажет обо всем, что ждет сейчас
            member.mail_notify_at, member.mail_sent_keys = moment, client_mail.without_actions(member.mail_sent_keys)
    if body.reports_on is not None and body.reports_on is not member.mail_reports:
        member.mail_reports = changed["reports_on"] = body.reports_on
        if body.reports_on:  # согласие: об отчетах, собранных после этого момента
            member.mail_reports_at = moment
    if changed:
        client_audit(db, cur.client.id, "notify.mail", role="client", user_id=cur.user.id, now=moment, **changed)
        db.commit()
    return _mail_view(cur, member)
