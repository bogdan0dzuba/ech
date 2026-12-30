"""Отправка просьбы в группу клиента по кнопке сотрудника (client_asks). Уходит сразу, а не в окно отчетов 10-20: это
ответ на нажатие, и сотрудник видит итог. Блокировок в базе на время запроса к Telegram нет: попытка записана в журнал
до него, поэтому повторное нажатие и второй сотрудник получают already_sent, а обрыв остается «неизвестно»."""
import uuid
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import alerts, auth_service, client_asks, tg_channel
from echo_api.models import AppUser, AuditLog, NotifyChat
from echo_api.notify import bot as bot_mod
from echo_api.notify import link, webhook
from echo_api.publishing.content import audit
from echo_api.report_topic import _refused
from echo_api.site_report import SendError, _chat_to_write, group_url
from echo_api.telegram_publisher import OK, REJECTED, RETRY, TelegramApi, TelegramConfig

REPEAT = timedelta(hours=24)  # ту же просьбу в ту же группу раньше не повторяем


def groups(db: Session, client_id) -> list[dict]:
    """Группы этого клиента. Личные чаты и каналы сюда не входят: просьба адресована людям клиента."""
    return [{"id": str(c.id), "title": c.title, "url": group_url(c),
             "state": "paused" if c.status == "active" and c.paused_at is not None else c.status}
            for c in db.scalars(select(NotifyChat).where(
                NotifyChat.client_id == client_id, NotifyChat.status != "unlinked",
                NotifyChat.chat_type.in_(client_asks.GROUPS))
                .order_by(NotifyChat.linked_at, NotifyChat.id))]


def _already(db: Session, client_id, chat_id, codes: set, moment: datetime) -> bool:
    """Хоть одна из просьб уже уходила в эту группу: второй сотрудник мог выбрать другой набор."""
    rows = db.execute(select(AuditLog.action, AuditLog.detail).where(
        AuditLog.client_id == client_id, AuditLog.object_id == str(chat_id), AuditLog.created_at > moment - REPEAT,
        AuditLog.action.in_((client_asks.SEND, client_asks.RESULT)))).all()
    refused = {d.get("attempt") for action, d in rows if action == client_asks.RESULT and d.get("result") == "refused"}
    return any(action == client_asks.SEND and codes & set(d.get("codes", ())) and d.get("attempt") not in refused
               for action, d in rows)


def send(db: Session, client_id, user: AppUser, chat_id: uuid.UUID, codes: list[str], seen: str, moment: datetime,
         transport=None) -> dict:
    """{"result": sent | unknown}. Явный отказ Telegram: SendError, повторить можно сразу."""
    user_id = user.id
    if not auth_service.lock_owner(db, user_id, client_id):
        raise SendError("not_found")
    chat = _chat_to_write(db, client_id, chat_id, moment)
    if chat.chat_type not in client_asks.GROUPS:
        raise SendError("not_group")
    if link.group_busy(db, client_id, chat.tg_chat_id, chat.chat_type, report=True):
        raise SendError("group_busy")
    try:
        site, asks = client_asks.pick(db, client_id, codes, seen, moment)
    except client_asks.Changed:
        raise SendError("asks_changed") from None
    text = client_asks.message(site, asks)
    if len(text) > alerts.MAX_TEXT:  # хвост отрезался бы молча
        raise SendError("too_long")
    if _already(db, client_id, chat.id, {a.code for a in asks}, moment):
        raise SendError("already_sent")
    if client_asks.waits_answer(db, client_id, asks, moment):
        raise SendError("facts_asked")
    row = bot_mod.get_row(db)
    token = bot_mod.open_token(row) if row is not None else None
    if token is None:
        raise SendError("bot_not_configured")
    tg_chat_id, thread, attempt = chat.tg_chat_id, chat.tg_thread_id, uuid.uuid4().hex
    if not tg_channel._SLOTS.acquire(blocking=False):
        raise SendError("telegram_unavailable")
    try:
        counted = {"facts": n for a in asks if (n := a.facts) is not None}  # noqa: B035 такая просьба одна
        audit(db, client_id, client_asks.SEND, role="admin", user_id=user_id, object_id=chat_id, now=moment,
              attempt=attempt, codes=[a.code for a in asks], **counted)
        db.commit()
        reply = alerts._deliver(TelegramApi(TelegramConfig(token), transport), str(tg_chat_id), text, thread)
    finally:
        tg_channel._SLOTS.release()
    result = "sent" if reply.kind == OK else "refused" if reply.kind in (REJECTED, RETRY) else "unknown"
    audit(db, client_id, client_asks.RESULT, role="admin", user_id=user_id, object_id=chat_id, now=moment,
          attempt=attempt, result=result)
    # весть о новом id группы через webhook не дошла: без переноса каждый повтор кончался бы тем же отказом
    moved = result == "refused" and reply.migrate_to_chat_id is not None and webhook.migrate(
        db, tg_chat_id, reply.migrate_to_chat_id)
    db.commit()
    if result == "refused":
        raise SendError("chat_moved" if moved else _refused(reply) if thread is not None or reply.kind == RETRY
                        or reply.code == 401 else "chat_refused")
    return {"result": result}
