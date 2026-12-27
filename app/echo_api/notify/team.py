"""Чат оповещений команды Echo AI: привязка кодом из админки, без ручного TELEGRAM_ALERT_CHAT_ID (решение 1228).

Порядок: суперадмин нажимает «Подключить оповещения» (код 128 бит, срок 30 минут, в базе только sha256), открывает
ссылку `t.me/<бот>?start=team-<код>` и нажимает Start. Webhook (`/tg/notify`) гасит код одним условным UPDATE и
записывает id чата в `team_alert_chat`. `alerts.send` берет чат оттуда, а если не привязан, из окружения.

Чат только личный или группа (в канал бот не отвечает, подтверждения не будет). Код выдает и чат отвязывает только
super_admin (admin_routes). Токен в ответы API не попадает, id чата есть только в ссылке на тему, ее получает
суперадмин; админ видит тип чата, названия и время.
"""
import hashlib
import os
import secrets
from dataclasses import dataclass
from datetime import timedelta
from typing import Optional

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from echo_api import alert_channel
from echo_api.models import AppUser, PlatformAuditLog, TeamAlertChat, now
from echo_api.tg_target import Target
from echo_api.tg_target import make as make_target

NAME = "team"
PREFIX = "team-"
CODE_TTL = timedelta(minutes=30)
CHAT_TYPES = ("private", "group", "supergroup")


@dataclass
class Issued:
    code: str
    expires_at: object


def is_team_code(code: str) -> bool:
    return code.startswith(PREFIX)


def _hash(code: str) -> bytes:
    return hashlib.sha256(code.encode("utf-8")).digest()


def _lock(db: Session) -> None:
    """Сериализовать выдачу, погашение и отвязку: одна строка, один владелец состояния."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": "team_alert_chat"})


def _audit(db: Session, actor, action: str, **detail) -> None:
    """Без кода, без id чата: только тип чата и флаги."""
    db.add(PlatformAuditLog(actor_user_id=getattr(actor, "id", None),
                            actor_role=getattr(actor, "platform_role", "system"), action=action, object_id=NAME,
                            detail=detail))


def _row(db: Session) -> Optional[TeamAlertChat]:
    return db.get(TeamAlertChat, NAME)


def issue(db: Session, actor) -> Issued:
    """Новый код. Прежний непогашенный код гаснет; уже привязанный чат остается, пока не погашен новый код."""
    _lock(db)
    code = PREFIX + secrets.token_urlsafe(16)  # 22 знака base64url после приставки: payload ссылки 27 знаков из 64
    moment = now()
    db.execute(pg_insert(TeamAlertChat).values(name=NAME, code_sha256=_hash(code), code_expires_at=moment + CODE_TTL,
                                               updated_by=actor.id, updated_at=moment)
               .on_conflict_do_update(index_elements=[TeamAlertChat.name],
                                      set_=dict(code_sha256=_hash(code), code_expires_at=moment + CODE_TTL,
                                                updated_by=actor.id, updated_at=moment)))
    _audit(db, actor, "team_alert.code")
    db.commit()
    return Issued(code, moment + CODE_TTL)


# Закрытие сессий не гасит выданный код привязки (Issue #1239): после него чат подключают заново.
RELINK_TEXT = (" Затем подключите чат заново (Админка, Telegram-бот): код, выданный до закрытия сессий, действует до "
               "30 минут, новый его гасит.")
MOVED_TEXT = ("Echo AI: оповещения команды перенесены в другой чат (%s). Сюда они больше приходить не будут. "
              "Если это были не вы: Админка, Команда, снимите права и закройте сессии." + RELINK_TEXT)
UNLINKED_TEXT = ("Echo AI: оповещения команды отключены в админке. Если это были не вы: Админка, Команда, "
                 "снимите права и закройте сессии." + RELINK_TEXT)
BOT_CHANGED_TEXT = ("Echo AI: бот оповещений команды заменен или удален в админке. Если это были не вы: Админка, "
                    "Команда, снимите права и закройте сессии." + RELINK_TEXT)
REMOVED_TEXT = ("Echo AI: бот удален из чата оповещений команды или заблокирован в нем, привязка снята. Оповещения "
                "теперь приходят сюда. Проверьте, кто это сделал в Telegram. Подключить чат заново: Админка, "
                "Telegram-бот.")
TYPE_LABEL = {"private": "личный чат", "group": "группа", "supergroup": "группа"}


def env_chat_id() -> str:
    """Запасной чат оповещений из окружения службы (`TELEGRAM_ALERT_CHAT_ID`); пустая строка: не задан."""
    return (os.getenv("TELEGRAM_ALERT_CHAT_ID") or "").strip()


def target(db: Session) -> Optional[Target]:
    """Привязанный чат и тема группы."""
    row = _row(db)
    return make_target(row.tg_chat_id, row.tg_thread_id) if row is not None else None


def effective_target(db: Session) -> Optional[Target]:
    """Куда оповещения идут сейчас: привязанный в кабинете чат, иначе TELEGRAM_ALERT_CHAT_ID (alerts.resolve_target)."""
    linked, chat = target(db), env_chat_id()
    return linked or (Target(chat, None) if chat else None)


TEXT_TOPIC = "Оповещения команды Echo AI будут приходить в эту тему."


class TopicError(ValueError):
    """code уходит в ответ API."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def choose_topic(db: Session, actor, raw: str, transport=None) -> None:
    """Тема группы по ссылке из Telegram; пустая строка возвращает в общий чат (report_topic.prove)."""
    from echo_api import report_topic
    from echo_api.site_report import SendError

    def current() -> Optional[Target]:
        db.expire_all()
        return target(db)

    said: list[dict] = []
    try:
        was, thread = report_topic.prove(db, raw, current, TEXT_TOPIC, transport, said.append)
    except SendError as e:
        raise TopicError(e.code) from None
    _lock(db)
    row = _row(db)
    if row is None or current() != was:  # чат сменили, пока Telegram отвечал
        raise TopicError("chat_moved")
    row.topic_name = None
    row.tg_thread_id = thread  # updated_by не трогаем: по нему сверяют, кто выдал непогашенный код
    row.updated_at = now()
    db.flush()
    if said:
        remember_names(db, said[0])
    _audit(db, actor, "team_alert.topic", topic=thread is not None)
    db.commit()


def remember_names(db: Session, message: object) -> None:
    """Названия группы и темы из сообщения бота, которое принял Telegram: метода для имени темы в Bot API нет,
    его несет служебное сообщение о создании темы, на которое «отвечает» первое сообщение цепочки. Сообщение не из
    привязанного чата и темы ничего не меняет; нет названия в ответе: остается прежнее."""
    from echo_api.notify.digest import clean

    def part(source: object, key: str) -> dict:
        value = source.get(key) if isinstance(source, dict) else None
        return value if isinstance(value, dict) else {}

    _lock(db)  # чат могли сменить или отвязать, пока Telegram отвечал
    db.expire_all()
    row, chat = _row(db), part(message, "chat")
    if row is None or row.tg_chat_id is None or chat.get("id") != row.tg_chat_id:
        return
    title = chat.get("title")
    if isinstance(title, str) and clean(title, 128):
        row.chat_title = clean(title, 128)
    assert isinstance(message, dict)
    name = part(part(message, "reply_to_message"), "forum_topic_created").get("name")
    if row.tg_thread_id is not None and message.get("message_thread_id") == row.tg_thread_id \
            and isinstance(name, str) and clean(name, 128):
        row.topic_name = clean(name, 128)


def topic_url(to: Optional[Target]) -> Optional[str]:
    """Ссылка, которая открывает тему в Telegram у участника группы. В ней номер группы: отдаем только суперадмину."""
    return "https://t.me/c/%s/%d" % (to.chat.removeprefix("-100"), to.thread) if to and to.thread else None


def redeem(db: Session, code: str, tg_chat_id: int, chat_type: str, thread: Optional[int] = None) -> bool:
    """Webhook: погасить код и привязать чат. False: код неверный, устарел, уже использован или тип чата не подходит.
    Условный UPDATE: код гасится ровно один раз даже при двух одновременных доставках. Выдавший код должен до сих пор
    быть суперадмином. Прежний чат оповещений после commit получает сообщение о переносе (db.info["after_commit"])."""
    if chat_type not in CHAT_TYPES or not is_team_code(code) or len(code) != len(PREFIX) + 22:
        return False
    _lock(db)
    moment = now()
    previous = effective_target(db)
    issuer = select(AppUser.id).where(AppUser.platform_role == "super_admin").scalar_subquery()
    row = db.execute(update(TeamAlertChat)
                     .where(TeamAlertChat.name == NAME, TeamAlertChat.code_sha256 == _hash(code),
                            TeamAlertChat.code_expires_at > moment, TeamAlertChat.updated_by.in_(issuer))
                     .values(tg_chat_id=tg_chat_id, chat_type=chat_type, tg_thread_id=thread, linked_at=moment,
                             chat_title=None, topic_name=None,
                             code_sha256=None, code_expires_at=None, updated_at=moment)
                     .returning(TeamAlertChat.updated_by)).first()
    if row is None:
        return False
    db.add(PlatformAuditLog(actor_user_id=row.updated_by, actor_role="system", action="team_alert.linked",
                            object_id=NAME, detail={"chat_type": chat_type}))
    if previous is not None and previous.chat != str(tg_chat_id):
        from echo_api import alerts

        db.info.setdefault("after_commit", []).append(
            lambda: alerts.send_async_to(previous.chat, MOVED_TEXT % TYPE_LABEL[chat_type], previous.thread))
    return True  # commit делает webhook вместе с отметкой update_id


def drop_blocked(db: Session, tg_chat_id: int, since) -> bool:
    """Бот удален из чата или заблокирован (my_chat_member kicked/left): привязка снимается, экран честно покажет
    «Не подключены». Только привязки, сделанные не позже события (как `_not_newer` у клиентских чатов). Запасному
    чату из окружения, если он задан и это другой чат, после commit уходит сообщение (Issue #1239); нет его: только
    журнал."""
    _lock(db)
    moment = now()
    rows = db.execute(update(TeamAlertChat)
                      .where(TeamAlertChat.name == NAME, TeamAlertChat.tg_chat_id == tg_chat_id,
                             TeamAlertChat.linked_at < since + timedelta(seconds=1))
                      .values(tg_chat_id=None, chat_type=None, tg_thread_id=None, linked_at=None, updated_at=moment,
                              chat_title=None, topic_name=None)
                      .returning(TeamAlertChat.chat_type)).all()
    if rows:
        alert_channel.forget_after_commit(db)
        db.add(PlatformAuditLog(actor_user_id=None, actor_role="system", action="team_alert.blocked", object_id=NAME,
                                detail={}))
        fallback = env_chat_id()
        if fallback and fallback != str(tg_chat_id):
            from echo_api import alerts

            db.info.setdefault("after_commit", []).append(lambda: alerts.send_async_to(fallback, REMOVED_TEXT))
    return bool(rows)


def chat_id(db: Session) -> Optional[int]:
    row = _row(db)
    return row.tg_chat_id if row is not None else None


def unlink(db: Session, actor=None) -> bool:
    """Отвязать чат и погасить непогашенный код. False: ничего не было."""
    return unlink_returning(db, actor)[0]


def unlink_returning(db: Session, actor=None) -> tuple[bool, Optional[Target]]:
    """unlink и прежний чат с темой, прочитанный под той же блокировкой (одновременное погашение кода не разминется)."""
    _lock(db)
    row = _row(db)
    if row is None:
        return False, None
    previous = target(db)
    had = previous is not None or row.code_sha256 is not None
    alert_channel.forget_after_commit(db)  # отвязанный чат не должен получать и запасные оповещения (Issue #628)
    db.delete(row)
    if had:
        _audit(db, actor, "team_alert.unlink")
    db.flush()
    return had, previous


def view(db: Session, env_chat: bool, with_url: bool = False) -> dict:
    """Состояние для админки. Кода здесь нет, id чата только внутри ссылки на тему (with_url: суперадмину).
    env_chat: задан ли TELEGRAM_ALERT_CHAT_ID (запасной путь)."""
    row, to = _row(db), target(db)
    moment = now()
    return {
        "linked": row is not None and row.tg_chat_id is not None,
        "chat_type": row.chat_type if row is not None else None,
        "topic": to.thread if to is not None else None,
        "chat_title": row.chat_title if row is not None else None,
        "topic_name": row.topic_name if to is not None and to.thread is not None and row is not None else None,
        "topic_url": topic_url(to) if with_url else None,
        "linked_at": row.linked_at.isoformat() if row is not None and row.linked_at is not None else None,
        "code_pending": row is not None and row.code_expires_at is not None and row.code_expires_at > moment,
        "code_expires_at": row.code_expires_at.isoformat()
        if row is not None and row.code_expires_at is not None and row.code_expires_at > moment else None,
        "env_fallback": env_chat,
    }
