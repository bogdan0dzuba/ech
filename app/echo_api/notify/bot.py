"""Токен бота уведомлений и его webhook (решение 51, docs/TELEGRAM-NOTIFY.md, инвариант 9).

Токен хранится зашифрованным в platform_secret (kind `telegram_notify`, одна строка `notify`): так же, как ключи
ИИ (crypto.py, AAD «platform», вид и «key|<id>|<base_url>»). Наружу его не отдает ни один ответ API, журнал и
сообщение об ошибке: админ видит имя бота и последние 4 знака. Запросы к Telegram идут через транспорт
telegram_publisher (http.client, токен только в пути запроса, сообщения об ошибках проходят redact).

Секрет webhook не хранится: это первые 43 знака base64url от HMAC-SHA256(токен, "echo-notify-webhook"). Он меняется
вместе с токеном, а по нему токен не восстановить.
"""
import base64
import hashlib
import hmac
import re
import uuid
from datetime import UTC, datetime
from typing import Optional

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from echo_api import alert_channel, crypto
from echo_api.models import PlatformAuditLog, PlatformSecret, now
from echo_api.notify import team
from echo_api.telegram_publisher import OK, REJECTED, TOKEN_RE, TelegramApi, TelegramConfig, redact

KIND = "telegram_notify"
ROW_NAME = "notify"
BASE_URL = "https://api.telegram.org"
AAD_CLIENT = "platform"  # токен компании, а не клиента: в AAD вместо client_id (как у ключей ИИ)
WEBHOOK_PATH = "/tg/notify"
ALLOWED_UPDATES = ["message", "channel_post", "my_chat_member"]
SECRET_LEN = 43
_USERNAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{2,31}")


class BotError(ValueError):
    """code уходит в ответ API как {"error": code}; токена и текста Telegram в нем нет."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def webhook_secret(token: str) -> str:
    """Секрет заголовка X-Telegram-Bot-Api-Secret-Token: 43 знака из набора A-Za-z0-9_- (так хочет Telegram)."""
    digest = hmac.new(token.encode("utf-8"), b"echo-notify-webhook", hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")[:SECRET_LEN]


def webhook_url(origin: str) -> str:
    return origin.rstrip("/") + WEBHOOK_PATH


def check_token(raw) -> str:
    value = raw.strip() if isinstance(raw, str) else ""
    if not TOKEN_RE.fullmatch(value):
        raise BotError("bad_token")
    return value


def _field(row_id, base_url: str) -> str:
    return "key|%s|%s" % (row_id, base_url)


def _seal(row: PlatformSecret, token: str) -> None:
    row.key_enc = crypto.encrypt(token, AAD_CLIENT, KIND, _field(row.id, row.base_url))
    row.key_hint = token[-4:]


def open_token(row: PlatformSecret) -> str:
    """Расшифровать токен для запроса к Telegram. Не печатать, не писать в журнал и в ответы."""
    return crypto.decrypt(row.key_enc, AAD_CLIENT, KIND, _field(row.id, row.base_url))


def lock(db: Session) -> None:
    """Сериализовать смену и удаление токена (до чтения строки)."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": "platform_secret:" + KIND})


def get_row(db: Session) -> Optional[PlatformSecret]:
    return db.scalar(select(PlatformSecret).where(PlatformSecret.kind == KIND, PlatformSecret.name == ROW_NAME))


def bot_username(db: Session) -> Optional[str]:
    """Имя бота с @ или None, если бот не настроен."""
    row = get_row(db)
    return row.model if row is not None and row.model else None


def api_for(row: PlatformSecret, transport=None) -> TelegramApi:
    return TelegramApi(TelegramConfig(open_token(row)), transport)


def _audit(db: Session, actor, action: str, row_id, **detail) -> None:
    """Без токена и его частей: только имя бота и флаги."""
    db.add(PlatformAuditLog(actor_user_id=actor.id, actor_role=actor.platform_role, action=action,
                            object_id=str(row_id), detail=detail))


def _safe(value, token: Optional[str] = None, limit: int = 200) -> str:
    return redact(value, token)[:limit]


def _tell_team(db: Session, row: PlatformSecret, transport, text: str) -> None:
    """Чату оповещений команды сообщить о смене или удалении бота (решение 1228, вывод приемки: тихая подмена опасна).
    Сбой отправки ничего не меняет. Без id чата и токена в тексте."""
    from echo_api import alerts

    chat = team.effective_chat(db)
    if chat is None:
        return
    try:
        alerts.send_to(chat, text, api_provider=lambda: api_for(row, transport))
    except Exception:  # noqa: BLE001 - токен не читается и т.п.: оповещать нечем, смена бота идет дальше
        pass


def _channels_wait(db: Session, actor) -> None:
    """Другого бота (или никакого) в каналах клиентов нет: публикация туда ждет, пока клиенты не добавят нового."""
    from echo_api import tg_channel

    tg_channel.bot_changed(db, actor.id)


def view(row: Optional[PlatformSecret], webhook: Optional[dict] = None) -> dict:
    """Ответ админки. Токена и шифртекста здесь нет и быть не должно."""
    if row is None:
        return {"configured": False}
    return {
        "configured": True,
        "bot": row.model,
        "key_hint": ("…" + row.key_hint) if row.key_hint else "",
        "status": row.status,
        "check_error": row.check_error,
        "updated_at": row.updated_at.isoformat(),
        "webhook": webhook,
    }


def set_token(db: Session, actor, raw_token, origin: str, transport=None) -> dict:
    """Проверка формата, getMe, запись зашифрованно, setWebhook. Сбой setWebhook: токен сохранен, статус failed."""
    token = check_token(raw_token)
    me = TelegramApi(TelegramConfig(token), transport).call("getMe", {})
    if me.kind != OK:
        raise BotError("token_rejected" if me.kind == REJECTED else "telegram_unavailable")
    username = me.result.get("username") if isinstance(me.result, dict) else None
    if not isinstance(username, str) or not _USERNAME_RE.fullmatch(username):
        raise BotError("telegram_unavailable")
    lock(db)
    row = get_row(db)
    if row is None:
        row = PlatformSecret(id=uuid.uuid4(), kind=KIND, name=ROW_NAME, base_url=BASE_URL, is_primary=True,
                             created_by=actor.id)
        db.add(row)
    if row.model and row.model != "@" + username:  # другой бот: личный чат или группа с прежним ботом ему не подходит
        _tell_team(db, row, transport, team.BOT_CHANGED_TEXT)  # прежним токеном, пока он не заменен
        team.unlink(db, actor)
        _channels_wait(db, actor)
    row.model = "@" + username
    row.updated_by, row.updated_at = actor.id, now()
    row.status, row.check_error, row.checked_at = "unchecked", None, None
    _seal(row, token)
    sealed = row.key_enc
    db.flush()
    _audit(db, actor, "notify_bot.set", row.id, bot=row.model)
    alert_channel.forget_after_commit(db)  # прежний токен не нужен; новый запишет echo-notify (Issue #628)
    db.commit()  # токен сохранен до сетевого вызова: сбой setWebhook его не откатывает
    reply = TelegramApi(TelegramConfig(token), transport).call("setWebhook", {
        "url": webhook_url(origin), "secret_token": webhook_secret(token), "allowed_updates": ALLOWED_UPDATES,
        "drop_pending_updates": True,
        # одно соединение: Telegram доставляет обновления по очереди, старое «бот удален» или /stop не обгонит новую
        # привязку (по умолчанию до 40 параллельных доставок)
        "max_connections": 1})
    row = db.get(PlatformSecret, row.id)
    if row is None:  # токен удалили, пока шел вызов
        raise BotError("not_configured")
    if bytes(row.key_enc) != bytes(sealed):  # пока шел вызов, другой админ записал другой токен: его итог не трогаем
        raise BotError("changed_concurrently")
    ok = reply.kind == OK
    row.status, row.check_error, row.checked_at = ("ok", None, now()) if ok else ("failed", "webhook_failed", now())
    _audit(db, actor, "notify_bot.webhook", row.id, bot=row.model, ok=ok)
    db.commit()
    return view(row, {"state": "set" if ok else "failed"})


def remove(db: Session, actor, transport=None) -> bool:
    """deleteWebhook (сбой не мешает: токен мог быть отозван у BotFather) и удаление строки. False: бота не было."""
    lock(db)
    row = get_row(db)
    if row is None:
        return False
    _tell_team(db, row, transport, team.BOT_CHANGED_TEXT)  # пока токен еще читается: потом сообщить будет нечем
    deleted = False
    try:
        deleted = api_for(row, transport).call("deleteWebhook", {"drop_pending_updates": True}).kind == OK
    except crypto.KeyUnavailable:
        raise
    except crypto.CryptoError:
        pass
    _audit(db, actor, "notify_bot.remove", row.id, bot=row.model, webhook_deleted=deleted)
    alert_channel.forget_after_commit(db)
    team.unlink(db, actor)  # без бота оповещения команды не уходят: привязка не нужна
    _channels_wait(db, actor)
    db.delete(row)
    db.commit()
    return True


def info(db: Session, origin: str, transport=None) -> dict:
    """Состояние бота и webhook из getWebhookInfo: адрес наш или нет, ожидающие обновления, последняя ошибка."""
    row = get_row(db)
    if row is None:
        return view(None)
    try:
        token = open_token(row)
    except crypto.KeyUnavailable:
        raise
    except crypto.CryptoError:
        return view(row, {"state": "key_unreadable"})
    reply = TelegramApi(TelegramConfig(token), transport).call("getWebhookInfo", {})
    result = reply.result if reply.kind == OK and isinstance(reply.result, dict) else None
    if result is None:
        return view(row, {"state": "unavailable"})
    last = result.get("last_error_date")
    message = result.get("last_error_message")
    pending = result.get("pending_update_count")
    return view(row, {
        "state": "ok",
        "url_ours": result.get("url") == webhook_url(origin),
        "pending_update_count": pending if isinstance(pending, int) and not isinstance(pending, bool) else None,
        "last_error_at": (datetime.fromtimestamp(last, UTC).isoformat()
                          if isinstance(last, int) and not isinstance(last, bool) and last > 0 else None),
        "last_error_message": _safe(message, token) if isinstance(message, str) and message else None,
    })


def rewrap_all(db: Session) -> tuple[int, int]:
    """После смены TOKEN_ENC_KEY: перешифровать токен бота новым ключом (как ai_keys.rewrap_all)."""
    done = unreadable = 0
    for row in db.scalars(select(PlatformSecret).where(PlatformSecret.kind == KIND).with_for_update()):
        field = _field(row.id, row.base_url)
        try:
            if crypto.needs_rewrap(row.key_enc, AAD_CLIENT, KIND, field):
                row.key_enc = crypto.encrypt(crypto.decrypt(row.key_enc, AAD_CLIENT, KIND, field),
                                             AAD_CLIENT, KIND, field)
                done += 1
        except crypto.KeyUnavailable:
            db.rollback()
            raise
        except crypto.CryptoError:
            unreadable += 1
    db.commit()
    return done, unreadable
