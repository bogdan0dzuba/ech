"""Webhook бота уведомлений: POST /tg/notify (вне /api/, проверки Origin кабинета нет). Решение 51, инвариант 8.

- заголовок X-Telegram-Bot-Api-Secret-Token сравнивается за постоянное время с секретом webhook; бот не настроен или
  секрет неверный: 403, ничего не пишем и не читаем из тела;
- тело не больше 64 КБ; update_id пишется (ON CONFLICT DO NOTHING) в той же транзакции, что и обработка: сбой
  обработки откатывает отметку, Telegram повторит доставку; повтор уже принятого update_id ничего не делает;
- ответ на команду уходит в теле ответа webhook (method sendMessage), исходящих запросов обработчик не делает;
- адрес сайта от сотрудника запускает диагностику (notify.site_bot): в личном чате или в группе с упоминанием бота;
- остальные сообщения бот игнорирует: в группах он не шумит.
"""
import hmac
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy import or_, select, update
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from echo_api import bank_income, crypto, labels, tg_channel
from echo_api.database import get_db
from echo_api.models import Client, NotifyChat, NotifyTgUpdate, Site, TeamAlertChat, now
from echo_api.notify import bot as bot_mod
from echo_api.notify import digest, link, profile, site_bot, team
from echo_api.notify import report as notify_report
from echo_api.publishing.content import audit as client_audit

MAX_BODY = 64 * 1024
HEADER = "x-telegram-bot-api-secret-token"
CHAT_TYPES = ("private", "group", "supergroup", "channel")

TEXT_LINKED = ("Чат привязан к кабинету «%s». Что присылать, выберите в кабинете: Уведомления. "
               "Остановить: /stop")
TEXT_STOP_OTHER_TOPIC = ("В этой теме сводок нет. Сводки в других темах этой группы остановит /stop, "
                         "написанный в той теме или в общем чате группы.")
TEXT_TOPIC = " Сводки будут приходить в эту тему."
TEXT_HELP = "\n\nЧто умеет бот и как подключить канал: /help"
TEXT_BAD_CODE = "Код не подошел или устарел. Получите новый в кабинете Echo AI: Уведомления"
TEXT_LIMIT = "К кабинету уже привязано максимум чатов (%d). Отвяжите лишний в кабинете: Уведомления" % link.MAX_CHATS
TEXT_LIMIT_REPORT = ". Эта ссылка больше не действует: потом получите новую."
TEXT_REPORT = ("Готово. Сюда будет приходить отчет по сайту %s: раз в неделю и раз в месяц, если есть данные. "
               "Лишний можно выключить в кабинете. Отчет увидят все участники чата. Остановить: /stop")
TEXT_REPORT_PAUSED = " Сейчас чат на паузе: снимите ее в кабинете, Уведомления."
TEXT_GROUP_BUSY = ("Не подключено: эта группа уже занята другим сайтом, а отчет одного сайта не должны видеть люди "
                   "другого. Создайте для сайта отдельную группу и получите в кабинете новую ссылку: эта больше не "
                   "действует.")
TEXT_BAD_LINK = ("Ссылка не подошла или устарела. Получите новую в кабинете Echo AI: в списке сайтов «Отчет», "
                 "«Подключить группу».")
TEXT_TEAM_OK = ("Готово. Сюда будут приходить оповещения команды Echo AI: сбои публикации и сбора данных, заявки "
                "на удаление, входы админов, опасные действия в админке. Отключить можно в админке: "
                "Telegram-бот.")
TEXT_TEAM_TOPIC = " Оповещения будут приходить в эту тему."
TEXT_TEAM_BAD = ("Код не подошел или устарел. Получите новый в админке Echo AI: Telegram-бот, «Подключить оповещения» "
                 "(если чат уже подключен, «Подключить другой чат»).")
TEXT_TEAM_STATUS = "Этот чат получает оповещения команды Echo AI. Отключить можно в админке: Telegram-бот."
TEXT_STOPPED = "Сводки в этот чат остановлены. Включить снова можно новым кодом из кабинета"
TEXT_NOTHING = "К этому чату ничего не привязано."
FREQUENCY_LABELS = {"daily1": "раз в день", "daily2": "два раза в день", "daily3": "три раза в день",
                    "weekly": "раз в неделю"}
STATUS_LABELS = {"active": "активна", "stopped": "остановлена командой /stop",
                 "blocked": "бот не может писать в чат, привяжите заново"}

_COMMAND = re.compile(r"/([A-Za-z]+)(?:@([A-Za-z0-9_]+))?(?:\s+(.*))?", re.S)

router = APIRouter()


def authorize(db: Session, header: str) -> Optional[str]:
    """Имя бота (@...), если бот настроен и секрет верный; иначе None (403). Токен наружу не уходит."""
    row = bot_mod.get_row(db)
    if row is None:
        return None
    try:
        expected = bot_mod.webhook_secret(bot_mod.open_token(row))
    except crypto.KeyUnavailable:
        raise
    except crypto.CryptoError:
        return None
    if not hmac.compare_digest(header.encode("utf-8", "replace"), expected.encode("ascii")):
        return None
    return row.model


async def _read_limited(request: Request) -> Optional[bytes]:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_BODY:
        return None
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            return None
    return body


@router.post("/tg/notify")
async def receive(request: Request, db: Session = Depends(get_db)):
    bot = await run_in_threadpool(authorize, db, request.headers.get(HEADER, ""))
    if bot is None:
        return JSONResponse({"error": "forbidden"}, status_code=403)
    body = await _read_limited(request)
    if body is None:
        return JSONResponse({"error": "too_large"}, status_code=413)
    reply = await run_in_threadpool(process, db, body, bot)
    return JSONResponse(reply or {"ok": True})


def _int(value) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def process(db: Session, body: bytes, bot: str) -> Optional[dict]:
    """Один update: отметка update_id и обработка в одной транзакции. Возвращает тело ответа webhook или None."""
    try:
        update_obj = json.loads(body)
    except ValueError:
        return None
    uid = _int(update_obj.get("update_id")) if isinstance(update_obj, dict) else None
    if uid is None:
        return None
    fresh = db.execute(pg_insert(NotifyTgUpdate).values(update_id=uid, received_at=now())
                       .on_conflict_do_nothing().returning(NotifyTgUpdate.update_id)).first()
    if fresh is None:  # повторная доставка: уже обработан
        db.rollback()
        return None
    # Сбой обработки поднимается наружу: сессия откатывается вместе с отметкой update_id, ответ 500, Telegram
    # повторит доставку (и после разумного числа попыток сам прекратит, core.telegram.org/bots/api, setWebhook).
    reply = dispatch(db, update_obj, bot)
    db.commit()
    # то, что можно делать только после commit (сообщение прежнему чату оповещений команды, решение 1228)
    for action in db.info.pop("after_commit", []):
        try:
            action()
        except Exception:  # noqa: BLE001 - уведомление о переносе не должно ломать webhook
            pass
    return reply


def _chat(message) -> Optional[tuple[int, str, Optional[str]]]:
    chat = message.get("chat") if isinstance(message, dict) else None
    if not isinstance(chat, dict):
        return None
    chat_id, chat_type = _int(chat.get("id")), chat.get("type")
    if chat_id is None or chat_type not in CHAT_TYPES:
        return None
    title = chat.get("title")
    return chat_id, chat_type, title if isinstance(title, str) else None


def _thread(message, chat_type: str) -> Optional[int]:
    """Тема форум-группы, из которой пришла команда. Только настоящая тема (`is_topic_message`) супергруппы:
    в обычной супергруппе `message_thread_id` бывает у ответов (цепочка), и привязывать к ней нельзя."""
    if chat_type != "supergroup" or message.get("is_topic_message") is not True:
        return None
    thread = _int(message.get("message_thread_id"))
    return thread if thread is not None and thread > 0 else None


def _say(chat_id: int, text, thread: Optional[int] = None) -> dict:
    """text: строка или готовые поля ответа (приветствие с разметкой и кнопкой)."""
    fields = text if isinstance(text, dict) else {"text": text}
    reply = {"method": "sendMessage", "chat_id": chat_id, **fields}
    if thread is not None:
        reply["message_thread_id"] = thread  # ответ остается в той же теме
    return reply


def dispatch(db: Session, update_obj: dict, bot: str) -> Optional[dict]:
    if isinstance(update_obj.get("my_chat_member"), dict):
        on_member(db, update_obj["my_chat_member"])
        return None
    if isinstance(update_obj.get("message"), dict):
        return on_message(db, update_obj["message"], bot, channel=False)
    if isinstance(update_obj.get("channel_post"), dict):
        return on_message(db, update_obj["channel_post"], bot, channel=True)
    return None


def on_member(db: Session, member: dict) -> None:
    """Бот удален из чата или заблокирован пользователем: чат blocked, его сводки cancelled. В канале еще и право
    публиковать: от него зависит подключенный канал клиента (tg_channel)."""
    chat = _chat(member)
    fresh = member.get("new_chat_member")
    since = _date(member)
    # без времени не знаем, не устарело ли обновление (у настоящего обновления Telegram оно есть всегда)
    if chat is None or not isinstance(fresh, dict) or since is None:
        return
    chat_id, chat_type, _ = chat
    gone = fresh.get("status") in ("kicked", "left")
    if gone:  # чат оповещений команды тоже перестал принимать (решение 1228); раньше каналов, как смена бота (#1514)
        team.drop_blocked(db, chat_id, since)
    if chat_type == "channel":
        tg_channel.on_bot_member(db, chat_id, fresh, since)
    if gone:
        block(db, chat_id, "user_blocked" if chat_type == "private" else "bot_removed", since=since)
        # приходы и диагностика последними: тот же порядок замков, что в notify.bot (#1595)
        bank_income.unlink(db, chat_id, since)
        site_bot.unlink_chat(db, chat_id, since)


def _date(obj: dict) -> Optional[datetime]:
    """Время события по часам Telegram (поле date, секунды Unix) или None."""
    value = _int(obj.get("date"))
    return datetime.fromtimestamp(value, UTC) if value is not None and value > 0 else None


def _not_newer(since: Optional[datetime]):
    """Событие из чата касается только привязок, сделанных не позже него: запоздавшее старое «бот удален» или /stop
    не гасит свежую привязку. Привязка в ту же секунду считается более старой (date с точностью до секунды)."""
    return True if since is None else NotifyChat.linked_at < since + timedelta(seconds=1)


def block(db: Session, tg_chat_id: int, reason: str, since: Optional[datetime] = None) -> int:
    """Все активные привязки Telegram-чата -> blocked с причиной; сводки cancelled; запись в журнал клиента."""
    moment = now()
    rows = db.execute(update(NotifyChat).where(NotifyChat.tg_chat_id == tg_chat_id, NotifyChat.status == "active",
                                               _not_newer(since))
                      .values(status="blocked", status_reason=reason)
                      .returning(NotifyChat.id, NotifyChat.client_id)).all()
    link.cancel_pending(db, [r.id for r in rows], "blocked")
    for chat_id, client_id in rows:
        client_audit(db, client_id, "notify.blocked", role="system", object_id=chat_id, now=moment, reason=reason)
    return len(rows)


def block_binding(db: Session, notify_chat_id, reason: str, thread: Optional[int]) -> int:
    """Одна привязка -> blocked (тема группы пропала, а сам чат жив). Только если привязка еще смотрит в эту тему."""
    moment = now()
    same = NotifyChat.tg_thread_id.is_(None) if thread is None else NotifyChat.tg_thread_id == thread
    rows = db.execute(update(NotifyChat).where(NotifyChat.id == notify_chat_id, NotifyChat.status == "active", same)
                      .values(status="blocked", status_reason=reason)
                      .returning(NotifyChat.id, NotifyChat.client_id)).all()
    link.cancel_pending(db, [r.id for r in rows], "blocked")
    for chat_id, client_id in rows:
        client_audit(db, client_id, "notify.blocked", role="system", object_id=chat_id, now=moment, reason=reason)
    return len(rows)


SUPERGROUP_MAX_ID = -1000000000000  # id супергрупп и каналов Telegram: -100XXXXXXXXXX


def migrate(db: Session, old_id: int, new_id: int) -> int:
    """Группа стала супергруппой: у привязок меняется id чата (настройки сохраняются). Только из обычной группы и только
    на id супергруппы: иначе поддельное обновление перенаправило бы сводки в чужой чат. Возвращает число привязок."""
    if not isinstance(new_id, int) or new_id > SUPERGROUP_MAX_ID:
        return 0
    # чат оповещений команды (решение 1228): группа стала супергруппой, иначе оповещения уходили бы по старому id
    db.execute(update(TeamAlertChat).where(TeamAlertChat.chat_type == "group", TeamAlertChat.tg_chat_id == old_id)
               .values(tg_chat_id=new_id, chat_type="supergroup", tg_thread_id=None, topic_name=None, updated_at=now()))
    link.lock_group(db, new_id)
    rows = db.execute(select(NotifyChat.id, NotifyChat.client_id, NotifyChat.kinds, NotifyChat.status).where(
        NotifyChat.tg_chat_id == old_id, NotifyChat.chat_type == "group")).all()
    # Новую группу мог уже занять другой сайт (весть о переходе запоздала): считаем до переноса, чтобы не мешали друг
    # другу те, кто делил старую
    taken = {r.id for r in rows if r.status == "active" and link.group_busy(
        db, r.client_id, new_id, "supergroup", bool(set(link.REPORT_KINDS) & set(r.kinds or [])))}
    for chat_id, client_id, _kinds, _status in rows:
        clash = db.scalar(select(NotifyChat.id).where(NotifyChat.client_id == client_id,
                                                      NotifyChat.tg_chat_id == new_id))
        if clash is None and chat_id not in taken:
            db.execute(update(NotifyChat).where(NotifyChat.id == chat_id).values(tg_chat_id=new_id,
                                                                                 chat_type="supergroup"))
        else:  # у клиента уже есть привязка нового id или группу занял другой сайт: старая строка не нужна
            db.execute(update(NotifyChat).where(NotifyChat.id == chat_id)
                       .values(status="blocked", status_reason="chat_not_found"))
            link.cancel_pending(db, [chat_id], "blocked")
    bank_income.migrate(db, old_id, new_id)  # последними, как в on_member
    return len(rows)


def on_message(db: Session, message: dict, bot: str, channel: bool) -> Optional[dict]:
    chat = _chat(message)
    if chat is None:
        return None
    chat_id, chat_type, title = chat
    if channel != (chat_type == "channel"):
        return None  # канал приходит только как channel_post, остальное только как message
    migrate_to = _int(message.get("migrate_to_chat_id"))
    if migrate_to is not None and chat_type == "group":
        migrate(db, chat_id, migrate_to)
        return None
    text = message.get("text")
    if channel and (code := tg_channel.code_in(text)) is not None:  # канал для публикации анонсов, а не для сводок
        # пересланный пост ничего не доказывает: код мог опубликовать у себя посторонний, а админ канала переслать
        if not any(key in message for key in ("forward_origin", "forward_date", "forward_from_chat")):
            tg_channel.redeem(db, code, chat_id, title, message["chat"].get("username"))
        return None
    found = _COMMAND.fullmatch(text.strip()) if isinstance(text, str) else None
    thread = _thread(message, chat_type)
    if found is None:
        words = site_bot.words(message)
        if chat_type == "private":
            ask = site_bot.on_text(db, chat_id, words)
        else:
            called = None if channel else site_bot.mentioned(words, bot)
            ask = site_bot.on_group(db, message, called, bot, thread) if called is not None else None
        return _say(chat_id, ask, thread) if ask else None
    name, target, rest = found.group(1).lower(), found.group(2), (found.group(3) or "").strip()
    if target is not None and target.lower() != bot.lstrip("@").lower():
        return None  # команда другому боту в той же группе
    reply = None
    if name == "start":
        reply = _start(db, chat_id, chat_type, title, rest.split()[0] if rest else "", bot, thread)
    elif name == "help" and chat_type == "private":  # в группе /help чаще зовет другого бота
        reply = profile.welcome()
        if site_bot.works_in(db, chat_id):
            reply["text"] = site_bot.how(site_bot.TEXT_HOW, bot) + "\n\n" + reply["text"]
    elif name == site_bot.COMMAND and chat_type == "private":
        reply = site_bot.on_text(db, chat_id, rest, command=True)
    elif name == site_bot.COMMAND and not channel:
        reply = site_bot.on_group(db, message, rest, bot, thread)
    elif name == "stop":
        since = _date(message)
        reply = _stop(db, chat_id, since, thread) if since is not None else None
        if since is not None and bank_income.unlink(db, chat_id, since, thread):
            reply = " ".join(filter(None, (reply, bank_income.TEXT_STOPPED)))
        if reply is None and chat_type == "private" and site_bot.works_in(db, chat_id):
            reply = site_bot.TEXT_STATUS  # сводок нет, а диагностику отключают на экране
    elif name == "status" and not channel:
        reply = _status(db, chat_id, chat_type)
    if channel or reply is None:  # в канал бот не отвечает: ответ видели бы подписчики
        return None
    return _say(chat_id, reply, thread)


def _start(db: Session, chat_id: int, chat_type: str, title: Optional[str], code: str, bot: str,
           thread: Optional[int] = None) -> str | dict:
    if not code:  # открыл бота сам, без ссылки из кабинета
        return (site_bot.welcome(db, chat_id, bot) if chat_type == "private" else None) or profile.welcome()
    if site_bot.is_code(code):  # диагностика сайтов, только личный чат сотрудника
        if not site_bot.redeem(db, code, chat_id, chat_type):
            return site_bot.TEXT_BAD
        return site_bot.say(site_bot.how(site_bot.TEXT_OK, bot))
    if team.is_team_code(code):  # оповещения команды, а не сводки клиента (решение 1228)
        if not team.redeem(db, code, chat_id, chat_type, thread):
            return TEXT_TEAM_BAD
        if chat_type == "private":
            return TEXT_TEAM_OK + TEXT_HELP
        return TEXT_TEAM_OK + (TEXT_TEAM_TOPIC if thread is not None else "")
    if bank_income.is_code(code):  # приходы на счет компании: личный чат или группа (Issue #1595)
        return bank_income.redeem(db, code, chat_id, chat_type, thread) or bank_income.TEXT_BAD
    result = link.redeem(db, code, chat_id, chat_type, title, thread)
    if result.status == "group_busy":
        return TEXT_GROUP_BUSY
    if result.status == "ok" and result.report:
        return TEXT_REPORT % _shown(result.client_name, result.site) + (TEXT_REPORT_PAUSED if result.paused else "")
    if result.status == "ok":
        return (TEXT_LINKED % _shown(result.client_name, result.site)) + (TEXT_TOPIC if thread is not None else "")
    if result.status == "chat_limit":
        return TEXT_LIMIT + (TEXT_LIMIT_REPORT if result.report else "")
    return TEXT_BAD_LINK if result.report else TEXT_BAD_CODE


def _shown(name: str, site: Optional[str]) -> str:
    """Чем назвать проект в Telegram: адрес сайта, как в отчетах. Название ИП это имя человека, за границу не уходит."""
    hidden = labels.found(name, frozenset())
    return notify_report.site_host(site) or ("без названия" if hidden else digest.clean(name, 100))


def _stop(db: Session, chat_id: int, since: Optional[datetime] = None, thread: Optional[int] = None) -> Optional[str]:
    """Останавливает привязки этого чата (чат могут делить несколько клиентов, инвариант 10). В общем чате все привязки
    чата, в теме группы привязки этой темы и привязки «весь чат» (сводка без темы приходит и в эту группу, подвал
    обещает /stop в чате); привязки других тем не трогаем."""
    moment = now()
    in_topic = True if thread is None else or_(NotifyChat.tg_thread_id == thread, NotifyChat.tg_thread_id.is_(None))
    rows = db.execute(update(NotifyChat).where(NotifyChat.tg_chat_id == chat_id, NotifyChat.status == "active",
                                               _not_newer(since), in_topic)
                      .values(status="stopped", status_reason="stop_command")
                      .returning(NotifyChat.id, NotifyChat.client_id)).all()
    if not rows:
        if thread is not None and db.scalar(select(NotifyChat.id).where(
                NotifyChat.tg_chat_id == chat_id, NotifyChat.status == "active", _not_newer(since)).limit(1)):
            return TEXT_STOP_OTHER_TOPIC  # в группе есть сводки в других темах: объясняем, а не молчим
        return None
    link.cancel_pending(db, [r.id for r in rows], "stopped")
    for row_id, client_id in rows:
        client_audit(db, client_id, "notify.stop", role="system", object_id=row_id, now=moment)
    return TEXT_STOPPED


def _status(db: Session, chat_id: int, chat_type: str) -> Optional[str]:
    rows = db.execute(select(NotifyChat, Client.name, Site.url).join(Client, Client.id == NotifyChat.client_id)
                      .outerjoin(Site, Site.client_id == NotifyChat.client_id)
                      .where(NotifyChat.tg_chat_id == chat_id, NotifyChat.status != "unlinked",
                             sql_text(link.person_allowed()))  # вход отключен: названий клиентов не называем
                      .order_by(NotifyChat.linked_at)).all()
    if not rows:
        if chat_type == "private" and team.chat_id(db) == chat_id:
            return TEXT_TEAM_STATUS
        if chat_type == "private" and bank_income.chat_id(db) == chat_id:
            return bank_income.TEXT_STATUS
        if chat_type == "private" and site_bot.works_in(db, chat_id):
            return site_bot.TEXT_STATUS
        return TEXT_NOTHING if chat_type == "private" else None
    if chat_type != "private":
        # в группе команду видит и вызывает любой участник: названий кабинетов и настроек не показываем
        active = sum(1 for chat, _, _ in rows if chat.status == "active")
        return "К этому чату привязано кабинетов Echo AI: %d, активных: %d. Подробности в кабинете: Уведомления" % (
            len(rows), active)
    lines = ["Кабинеты, привязанные к этому чату:"]
    for chat, name, site in rows:
        state = STATUS_LABELS.get(chat.status, chat.status)
        if chat.status == "active":
            if chat.paused_at is not None:
                state += ", на паузе"
            if not chat.kinds:
                state += ", что присылать, не выбрано"
        frequency = FREQUENCY_LABELS.get(chat.frequency, chat.frequency)
        lines.append("«%s»: %s, %s" % (_shown(name, site), frequency, state))
    return "\n".join(lines)
