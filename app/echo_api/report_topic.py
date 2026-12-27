"""Тема группы, куда бот пишет отчеты этого сайта (docs/TELEGRAM-NOTIFY.md, «Тема группы»): владелец вставляет ссылку
на тему из Telegram.

Списка тем и их названий Bot API не дает, поэтому тему доказывает сообщение: бот пишет «Отчеты по сайту ... будут
приходить в эту тему», и только принятая именно темой отправка меняет привязку. Ошибочная ссылка ничего не меняет,
иначе первый же отчет получил бы «message thread not found» и заблокировал чат. На время запросов к Telegram
блокировок в базе нет; перед записью чат сверяется заново."""
import re
import uuid
from datetime import datetime
from typing import Callable, Optional
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import auth_service, tg_channel
from echo_api.models import AppUser, NotifyChat, Site
from echo_api.notify import bot as bot_mod
from echo_api.notify import sender
from echo_api.notify.report import site_host
from echo_api.publishing.content import audit
from echo_api.site_report import SendError, _chat_to_write
from echo_api.telegram_publisher import OK, REJECTED, TelegramApi, TelegramConfig
from echo_api.tg_target import SUPERGROUP_MAX_ID, Target

GENERAL = 1  # «General»: общий чат форум-группы, отправка туда идет без message_thread_id
SAID = "Отчеты по сайту %s будут приходить в эту тему."
_PATH = re.compile(r"/(?:c/([0-9]{5,15})|([A-Za-z][A-Za-z0-9_]{3,31}))/([0-9]{1,10})(?:/[0-9]{1,10})?/?")


def parse(raw: str) -> Optional[tuple[Optional[int], Optional[str], int]]:
    """Ссылка из «Скопировать ссылку» у темы или у сообщения в ней -> (id закрытой группы, имя открытой, номер темы)."""
    text = raw.strip()
    try:
        url = urlsplit(text if "://" in text else "https://" + text)
        if url.scheme not in ("http", "https") or url.netloc.lower() not in ("t.me", "www.t.me", "telegram.me"):
            return None
        found = _PATH.fullmatch(url.path)
        asked = parse_qs(url.query).get("thread", [])
    except ValueError:
        return None
    if found is None:
        return None
    number = asked[0] if asked else found[3]
    if not re.fullmatch(r"[0-9]{1,10}", number) or int(number) < 1:
        return None
    return int("-100" + found[1]) if found[1] else None, found[2] and found[2].lower(), int(number)


def _names(info: dict) -> set[str]:
    listed = info.get("active_usernames")
    names = [info.get("username"), *(listed if isinstance(listed, list) else [])]
    return {n.lower() for n in names if isinstance(n, str)}


def _refused(reply) -> str:
    """Почему Telegram не принял сообщение в тему."""
    if reply.kind != REJECTED or reply.code == 401:
        return "telegram_unavailable"
    if sender.is_topic_closed(reply.description):
        return "topic_closed"
    if sender.is_topic_error(reply.description):
        return "topic_not_found"
    return "topic_refused"


def check(api: TelegramApi, tg_chat_id: int, link: tuple, said_text: str,
          confirm: Callable[[], None], on_said: Optional[Callable[[dict], None]] = None) -> Optional[int]:
    """Номер темы, которую принял Telegram (в нее ушло said_text), или None для общего чата. Иначе SendError.
    Так же тему проверяет prove. on_said получает принятое темой сообщение: в нем названия группы и темы."""
    link_chat, name, thread = link
    if link_chat is not None and link_chat != tg_chat_id:
        raise SendError("topic_other_group")
    got = api.call("getChat", {"chat_id": tg_chat_id})
    if got.kind != OK:
        raise SendError(_refused(got))
    info = got.result if isinstance(got.result, dict) else {}
    if name is not None and name not in _names(info):
        raise SendError("topic_other_group")
    if info.get("is_forum") is not True:  # номер из обычной группы это сообщение, а не тема
        raise SendError("no_topics")
    if thread == GENERAL:
        return None
    confirm()  # группу могли отдать другому сайту, пока Telegram отвечал: имя этого сайта туда уже не пишем
    reply = api.call("sendMessage", {"chat_id": tg_chat_id, "message_thread_id": thread, "text": said_text,
                                     "link_preview_options": {"is_disabled": True}})
    if reply.kind != OK:
        raise SendError(_refused(reply))
    said = reply.result if isinstance(reply.result, dict) else {}
    if said.get("message_thread_id") != thread:
        raise SendError("topic_not_found")
    if on_said is not None:
        on_said(said)
    return thread


def prove(db: Session, raw: str, current: Callable[[], Optional[Target]], said_text: str,
          transport=None, on_said: Optional[Callable[[dict], None]] = None) -> tuple[Target, Optional[int]]:
    """Тема чата компании (приходы, оповещения команды) по ссылке; пустая строка: общий чат. Возвращает чат, каким он
    был до запросов, и новую тему: перед записью вызывающий под своим замком сверяет, что чат тот же. current читает
    привязку заново. На время запросов к Telegram замков в базе нет. Отказ: SendError."""
    link = parse(raw) if raw.strip() else None
    if raw.strip() and link is None:
        raise SendError("topic_link_bad")
    was = current()
    if was is None:
        raise SendError("not_linked")
    if link is None:
        return was, None
    if int(was.chat) >= SUPERGROUP_MAX_ID:
        raise SendError("no_topics")
    row = bot_mod.get_row(db)
    if row is None:
        raise SendError("not_configured")
    api = bot_mod.api_for(row, transport)
    db.rollback()

    def confirm() -> None:
        if current() != was:
            raise SendError("chat_moved")
        db.rollback()

    return was, check(api, int(was.chat), link, said_text, confirm, on_said)


def choose(db: Session, client_id, user: AppUser, chat_id: uuid.UUID, raw: str, moment: datetime,
           transport=None) -> dict:
    """Запомнить тему по ссылке; пустая строка возвращает в общий чат. Пишет туда и сводки: привязка одна."""
    link = parse(raw) if raw.strip() else None
    if raw.strip() and link is None:
        raise SendError("topic_link_bad")
    chat = _chat_to_write(db, client_id, chat_id, moment)
    thread = None
    if link is not None:
        if chat.chat_type != "supergroup":  # темы бывают только у супергрупп
            raise SendError("no_topics")
        user_id = user.id
        tg_chat_id, was = chat.tg_chat_id, chat.tg_thread_id
        if link[0] == tg_chat_id and link[2] == was:
            db.rollback()
            return {"thread_id": was}
        host = site_host(db.scalar(select(Site.url).where(Site.client_id == client_id))) or "Echo AI"
        row = bot_mod.get_row(db)
        token = bot_mod.open_token(row) if row is not None else None
        if token is None:
            raise SendError("bot_not_configured")
        if not tg_channel.allow_call(db, client_id):  # фиксирует: на время запросов блокировок нет
            raise SendError("too_often")
        if not tg_channel._SLOTS.acquire(blocking=False):
            raise SendError("telegram_unavailable")

        def same_chat() -> NotifyChat:
            """Тот же чат, та же группа и прежняя тема, сайт еще у этого владельца; иначе SendError."""
            db.expire_all()  # сессия помнит чат, каким он был до запроса
            if not auth_service.lock_owner(db, user_id, client_id):  # сайт передали, пока Telegram отвечал
                raise SendError("not_found")
            again = _chat_to_write(db, client_id, chat_id, moment)
            if again.tg_chat_id != tg_chat_id or again.tg_thread_id != was:  # перенесли или привязали заново
                raise SendError("chat_moved")
            return again

        def confirm() -> None:
            same_chat()
            db.rollback()  # на время отправки блокировок нет

        try:
            thread = check(TelegramApi(TelegramConfig(token), transport), tg_chat_id, link, SAID % host, confirm)
        finally:
            tg_channel._SLOTS.release()
        chat = same_chat()
    if chat.tg_thread_id != thread:
        chat.tg_thread_id = thread
        audit(db, client_id, "notify.topic", role="client", user_id=user.id, object_id=chat.id, now=moment,
              topic=thread is not None)
    db.commit()
    return {"thread_id": thread}
