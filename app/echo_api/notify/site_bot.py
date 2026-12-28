"""Диагностика сайта через бота: сотрудник присылает адрес, бот отвечает PDF (docs/AUDIT-PUBLIC.md).

Проверка, пределы и сам PDF те же, что у экрана «Аудит для продаж» (sales_audit). Здесь привязка личного чата к
сотруднику, разбор сообщения и доставка файла.

- Чат привязывает сам сотрудник кодом `site-…` с экрана. Право (раздел «Клиенты», вход не отключен) сверяется на каждом
  сообщении и еще раз перед отправкой файла. Канал и чужой чат ничего не запускают.
- В группе бот отвечает тому же сотруднику (автор сообщения и личный чат это один id), когда его упомянули или дали
  команду, и присылает файл туда же. Остальным участникам молчит. В группу не пустили: файл придет в личный чат, а после
  последней попытки туда придут слова. Про админку в группу не пишем: там бывают клиенты.
- Просьба прислать отчет лежит в `staff_audit_send`: пока она не выполнена, второй такой же нет. Доставку зовет конец
  проверки (sales_audit.start), а потерянное при перезапуске и отложенное досылает echo-notify раз в 5 минут.
- Команду в меню видит только чат сотрудника (setMyCommands с областью «один чат»), клиентам она не показана.
- Неясный ответ Telegram: файл уйдет еще раз. Второй файл сотруднику лучше, чем ни одного.
- Адреса сайтов не попадают ни в журнал действий, ни в вывод службы.
"""
import hashlib
import logging
import re
import secrets
import threading
import uuid
from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import case, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from echo_api import access, audit_service
from echo_api.audit_service import AuditError
from echo_api.models import AppUser, AuditReport, StaffAuditSend, StaffChat, now
from echo_api.publishing import restore_guard
from echo_api.telegram_publisher import OK, REJECTED, Reply, TelegramApi

log = logging.getLogger("echo_api.site_bot")

SECTION = "clients"  # тот же раздел, что у экрана «Аудит для продаж»
PREFIX = "site-"
CODE_TTL = timedelta(minutes=30)
MAX_ATTEMPTS = 3
STALE = timedelta(minutes=10)  # отправка оборвана: один вызов Telegram не дольше минуты
RETRY_AFTER = 60
REVOKED_AFTER = 30 * 60
BATCH = 50
BUTTON = "Диагностика"
COMMAND = "diagnostika"  # Telegram разрешает в командах только латиницу
KEYBOARD = {"keyboard": [[{"text": BUTTON}]], "resize_keyboard": True, "is_persistent": True,
            "input_field_placeholder": "Адрес сайта"}
NO_KEYBOARD = {"remove_keyboard": True}

WHERE = "админка Echo AI, «Аудит для продаж»"
TEXT_HOW = ("Как получить диагностику сайта:\n"
            "1. Пришлите сюда адрес, например company.ru.\n"
            "2. Подождите несколько минут: бот проверит сайт и соберет отчет.\n"
            "3. Проверьте, что в отчете назван канал клиента, и перешлите PDF.\n\n"
            "Подсказка всегда под рукой: кнопка «%s» внизу или команда /%s в меню.\n"
            "Работает и в группе, где есть бот: @%%s company.ru\n"
            "Если бот там промолчал: /%s@%%s company.ru" % (BUTTON, COMMAND, COMMAND))
TEXT_OK = "Готово, диагностика подключена.\n\n" + TEXT_HOW
TEXT_BAD = "Код не подошел или устарел. Получите новый: %s, «Подключить бота»." % WHERE
TEXT_MOVED = ("Echo AI: диагностика сайтов теперь подключена к другому чату. Если это были не вы: %s, "
              "«Отключить бота», затем завершите чужие сеансы в настройках." % WHERE)
TEXT_ASK = "Пришлите адрес сайта, например company.ru. Проверю его и пришлю PDF."
TEXT_ASK_GROUP = "Напишите адрес сайта вместе с именем бота: @%%s company.ru или /%s@%%s company.ru" % COMMAND
TEXT_NO_SITE = "Не вижу адреса сайта. Пришлите его одним сообщением, например company.ru, без порта и логина."
TEXT_MANY = "Вижу несколько адресов. Пришлите один: на каждый сайт свое сообщение."
TEXT_NOT_LINKED = "Диагностика работает у сотрудников Echo AI. Подключить этот чат: %s, «Подключить бота»." % WHERE
TEXT_CLOSED = "Диагностика вам больше не открыта: нужен доступ к разделу «Клиенты» админки Echo AI."
TEXT_STATUS = "В этом чате работает диагностика сайтов: пришлите адрес, в ответ придет PDF. Отключить: %s." % WHERE
VK_LOST = "Про %s: ВКонтакте не ответил, поэтому записей сообщества в файле нет%s. Пришлите адрес еще раз."
VK_KEY = ("Про %s: ВКонтакте не принял наш ключ%s, записей сообщества в файле нет. Суперадмину: «Ключи и боты», "
          "вкладка «ВКонтакте». После замены ключа пришлите адрес со словом «заново».")
CHECK = " Перед пересылкой посмотрите, те ли каналы компании в нем: на сайте бывают и чужие."
TEXT_STARTED = "Проверяю %s. Обычно это несколько минут, PDF пришлю сюда." + CHECK
TEXT_READY = "%s уже проверяли %s, присылаю готовый отчет. Если сайт с тех пор изменился, напишите: %s заново." + CHECK
TEXT_JUST = "%s проверяли только что, присылаю готовый отчет." + CHECK
TEXT_ALREADY = "%s уже в работе, PDF пришлю сюда."
TEXT_SENDING = ("Отчет по %s уже отправляю туда, где его просили в прошлый раз. Если сюда он не придет, пришлите "
                "адрес еще раз через пару минут.")
TEXT_BUSY = "Сейчас проверяется много сайтов. Пришлите адрес еще раз через несколько минут."
TEXT_LIMIT_DOMAIN = "Этот сайт уже проверяли три раза за час. Пришлите адрес еще раз %s."
TEXT_LIMIT_STAFF = "Слишком много проверок подряд. Пришлите адрес еще раз %s."
TEXT_SITE = {"bot_check": "%s показал проверку «вы не робот», поэтому отчета нет.",
             "bad_response": "%s ответил ошибкой, поэтому отчета нет. Пришлите адрес еще раз позже."}
TEXT_SITE_DOWN = "%s не открылся, поэтому отчета нет. Проверьте адрес или пришлите его еще раз позже."
TEXT_TIMEOUT = "%s не уложился во время, отчета нет. Пришлите адрес еще раз."
TEXT_FAILED = "Проверить %s не получилось: сбой на нашей стороне. Пришлите адрес еще раз."
TEXT_NO_FILE = "Отчет по %s готов, но Telegram не принял файл. Скачать его: " + WHERE + "."
# подпись уходит вместе с файлом, когда его пересылают: ее читает потенциальный клиент
CAPTION = ("Диагностика сайта %s от Echo AI: сколько вы рассказываете о себе покупателям "
           "и что изменится с нами.\n\n"
           "Расскажем, с чего начать: просто ответьте на это сообщение.")

# Адрес внутри любого текста: пересланного сообщения, ссылки из браузера. Почта (…@site.ru) адресом сайта не считается.
# Хвост ссылки пропускаем целиком: точки в нем (index.php, utm_source=ads.google.com) это не второй сайт.
_SITE = re.compile(r"(?<![\w@.-])((?:https?://)?(?:[\w-]+\.)+([^\W\d_][\w-]+)(?![\w@+-])(?::\d+)?)(?:[/?#]\S*)?", re.I)
_AGAIN = re.compile(r"\S+\s+заново[.!]?", re.I)  # «company.ru заново»: проверить, хотя готовый отчет есть
# Русские слова через точку («ул.Ленина», «спасибо.Пока») не адрес: кириллица только у настоящих зон.
FILE_ZONES = frozenset("pdf doc docx xls xlsx ppt pptx txt csv jpg jpeg png webp".split())  # «отчет.pdf» это имя файла
CYRILLIC_ZONES = frozenset("рф рус дети москва онлайн сайт орг ком бел укр срб мкд мон бг қаз".split())


# ---------------------------------------------------------------- привязка чата

def is_code(code: str) -> bool:
    return code.startswith(PREFIX)


def _sha(code: str) -> bytes:
    return hashlib.sha256(code.encode("utf-8")).digest()


def _lock(db: Session) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('staff_chat'))"))


def allowed(db: Session, user: Optional[AppUser]) -> bool:
    return user is not None and user.disabled_at is None and SECTION in access.sections_of(db, user)


def view(db: Session, user: AppUser) -> dict:
    """Без id чата и кода. bot: имя без @, чтобы на экране не путали с другими ботами; None: бот не настроен."""
    from echo_api.notify import bot

    row, name = db.get(StaffChat, user.id), bot.bot_username(db)
    return {"linked": row is not None and row.tg_chat_id is not None,
            "code_pending": row is not None and row.code_expires_at is not None and row.code_expires_at > now(),
            "bot": name.lstrip("@") if name else None}


def issue(db: Session, user: AppUser) -> tuple[str, datetime]:
    """Новый код гасит прежний; подключенный чат работает, пока новый код не погашен."""
    _lock(db)
    code, expires = PREFIX + secrets.token_urlsafe(16), now() + CODE_TTL
    values: dict[str, Any] = {"code_sha256": _sha(code), "code_expires_at": expires}
    db.execute(pg_insert(StaffChat).values(user_id=user.id, **values)
               .on_conflict_do_update(index_elements=[StaffChat.user_id], set_=values))
    access.audit(db, user, "staff_chat.code")
    db.commit()
    return code, expires


def redeem(db: Session, code: str, tg_chat_id: int, chat_type: str) -> bool:
    """Webhook: погасить код. Только личный чат. commit делает webhook."""
    if chat_type != "private":
        return False
    _lock(db)
    row = db.scalar(select(StaffChat).where(StaffChat.code_sha256 == _sha(code), StaffChat.code_expires_at > now()))
    user = db.get(AppUser, row.user_id) if row is not None else None
    if row is None or user is None or not allowed(db, user):
        return False
    previous = row.tg_chat_id
    db.execute(update(StaffChat).where(StaffChat.tg_chat_id == tg_chat_id)  # один чат один сотрудник
               .values(tg_chat_id=None, linked_at=None))
    db.execute(update(StaffChat).where(StaffChat.user_id == user.id)
               .values(tg_chat_id=tg_chat_id, linked_at=now(), code_sha256=None, code_expires_at=None))
    access.audit(db, user, "staff_chat.linked")
    _menu_later(db, tg_chat_id, True, again=True)
    if previous is not None and previous != tg_chat_id:  # тихая подмена опасна, как у чата команды (решение 1228)
        from echo_api import alerts

        db.info.setdefault("after_commit", []).append(lambda: alerts.send_async_to(str(previous), TEXT_MOVED))
        _menu_later(db, previous, False, again=True)
    return True


def unlink(db: Session, user: AppUser) -> None:
    _lock(db)
    row = db.get(StaffChat, user.id)
    chat_id = row.tg_chat_id if row is not None else None
    if row is not None:
        db.delete(row)
        access.audit(db, user, "staff_chat.unlinked")
    db.commit()
    if chat_id is not None:
        menu_async(chat_id, False, again=True)


def unlink_chat(db: Session, tg_chat_id: Optional[int] = None, since: Optional[datetime] = None) -> None:
    """Сменился бот (без аргументов: все чаты и выданные коды) или человек заблокировал бота (его чат, если привязан не
    позже события): экран не должен обещать ответ. commit делает вызывающий."""
    _lock(db)
    query = select(StaffChat)
    if tg_chat_id is not None:
        query = query.where(StaffChat.tg_chat_id == tg_chat_id)
    if since is not None:
        query = query.where(StaffChat.linked_at < since + timedelta(seconds=1))
    for row in db.scalars(query):
        if row.tg_chat_id is not None:
            access.audit(db, None, "staff_chat.unlinked")
        db.delete(row)


def works_in(db: Session, chat_id: int) -> bool:
    return allowed(db, _person(db, chat_id))


def _person(db: Session, chat_id: int) -> Optional[AppUser]:
    return db.scalar(select(AppUser).join(StaffChat, StaffChat.user_id == AppUser.id)
                     .where(StaffChat.tg_chat_id == chat_id))


# ---------------------------------------------------------------- команда в меню чата

_menus: dict[int, tuple[str, bool]] = {}  # что уже отправлено из этого процесса: чат -> (бот, есть ли команда)


def _menu_later(db: Session, chat_id: int, on: bool, again: bool = False) -> None:
    db.info.setdefault("after_commit", []).append(lambda: menu_async(chat_id, on, again))


def menu_async(chat_id: int, on: bool, again: bool = False) -> None:
    """Ответ сотруднику не ждет Telegram. Сбой не страшен: команду поставит следующее сообщение из чата, а лишняя
    команда ответит, что диагностика не подключена."""
    threading.Thread(target=set_menu, args=(chat_id, on, again), name="echo-site-menu", daemon=True).start()


def set_menu(chat_id: int, on: bool, again: bool = False) -> None:
    """Показать или убрать «/diagnostika» в меню одного чата. again: отправить, даже если уже отправляли."""
    from echo_api.database import session_factory
    from echo_api.notify import bot, profile

    try:
        with session_factory()() as db:
            row = bot.get_row(db)
            if row is None or (not again and _menus.get(chat_id) == (row.model, on)):
                return
            name, api = row.model, bot.api_for(row)
        payload: dict[str, Any] = {"scope": {"type": "chat", "chat_id": chat_id}}
        if on:
            payload["commands"] = [{"command": COMMAND, "description": "Проверить сайт и получить PDF"},
                                   *profile.COMMANDS]
        if api.call("setMyCommands" if on else "deleteMyCommands", payload).kind == OK:
            _menus[chat_id] = (name, on)
    except Exception as e:  # noqa: BLE001 - меню только подсказка
        log.warning("Меню чата не обновлено: %s", type(e).__name__)


# ---------------------------------------------------------------- сообщение сотрудника

def say(message: str, keyboard: Optional[dict] = None) -> dict:
    return {"text": message, "reply_markup": keyboard or KEYBOARD}


def how(message: str, bot: str) -> str:
    """TEXT_HOW или TEXT_OK с именем бота: в группе без имени не обойтись."""
    return message % ((bot.lstrip("@"),) * 2)


def welcome(db: Session, chat_id: int, bot: str) -> Optional[dict]:
    """/start без кода. None: чат не сотрудника, отвечает общее приветствие."""
    if not works_in(db, chat_id):
        return None
    _menu_later(db, chat_id, True)
    return say(how(TEXT_HOW, bot))


def find_sites(message: str) -> list[str]:
    """Адреса сайтов из сообщения без повторов (www и без www один сайт)."""
    found: dict[str, str] = {}
    for site, zone in _SITE.findall(message):
        if zone.lower() in FILE_ZONES or not zone.isascii() and zone.lower() not in CYRILLIC_ZONES:
            continue
        try:
            _url, host, _explicit = audit_service.parse_site(site)
        except AuditError:
            continue
        found.setdefault(host, site)
    return list(found.values())


def words(message: dict) -> str:
    """Текст или подпись к картинке и адреса, спрятанные под словами."""
    body = message.get("text") or message.get("caption")
    hidden = message.get("entities") or message.get("caption_entities")
    links = [e.get("url") for e in hidden if isinstance(e, dict)] if isinstance(hidden, list) else []
    return " ".join(part for part in [body, *links] if isinstance(part, str))


def on_text(db: Session, chat_id: int, message: str, command: bool = False) -> Optional[dict]:
    """Сообщение в личном чате или слова после команды /diagnostika. None: молчим, как и на любой другой текст."""
    person, message = _person(db, chat_id), message.strip()
    asked = command or message.lstrip("/").lower() == BUTTON.lower()
    if person is None:
        if not asked:
            return None
        _menu_later(db, chat_id, False)  # чат могли отвязать, а команда в меню осталась
        return say(TEXT_NOT_LINKED, NO_KEYBOARD)
    sites = find_sites(message)
    if not allowed(db, person):
        _menu_later(db, chat_id, False)
        return say(TEXT_CLOSED, NO_KEYBOARD) if asked or sites else None
    _menu_later(db, chat_id, True)
    if asked and not sites:
        return say(TEXT_ASK)
    if not message:  # закрепление, голосовое, картинка из альбома
        return None
    if len(sites) != 1:
        return say(TEXT_MANY if sites else TEXT_NO_SITE)
    return say(_request(db, person.id, sites[0], bool(_AGAIN.fullmatch(message))))


def mentioned(message: str, bot: str) -> Optional[str]:
    """Слова сообщения без упоминания бота или None, если бота не звали."""
    rest, count = re.subn(r"(?<!\w)@%s(?!\w)" % re.escape(bot.lstrip("@")), " ", message, flags=re.I)
    return rest.strip() if count else None


def on_group(db: Session, message: dict, asked: str, bot: str, thread: Optional[int]) -> Optional[dict]:
    """Бота позвали в группе: упоминанием или командой. Отвечаем только сотруднику с подключенным личным чатом (у
    личного чата тот же id, что у человека), остальным молчим: в группе могут быть клиенты."""
    sender = message.get("from")
    user_id = sender.get("id") if isinstance(sender, dict) else None
    if not isinstance(user_id, int) or isinstance(user_id, bool):
        return None
    person = _person(db, user_id)
    if person is None or not allowed(db, person):
        return None
    sites, name = find_sites(asked), bot.lstrip("@")
    if len(sites) != 1:
        answer = TEXT_MANY if sites else TEXT_ASK_GROUP % (name, name)
    else:
        answer = _request(db, person.id, sites[0], bool(_AGAIN.fullmatch(asked)), (message["chat"]["id"], thread),
                          "@%s " % name)
    return {"text": answer, "reply_parameters": {"message_id": message.get("message_id"),
                                                 "allow_sending_without_reply": True}}


def _request(db: Session, user_id: uuid.UUID, site: str, again: bool,
             place: tuple[Optional[int], Optional[int]] = (None, None), call: str = "") -> str:
    """Запустить проверку и записать просьбу. Своя сессия: sales_audit.start фиксирует и откатывает сам, а в сессии
    webhook лежит отметка update_id. Сбой после старта повторит Telegram, и повтор найдет уже идущую проверку.
    place: группа и тема, куда прислать; пусто: личный чат. Просили дважды: файл придет в последнее место."""
    from echo_api import audit_sales_pdf, sales_audit
    from echo_api.database import session_factory

    wait = sales_audit.pdf_limiter.allow(str(user_id))
    if wait is not None:
        return TEXT_LIMIT_STAFF % _later(wait)
    with session_factory()() as own:
        user = own.get(AppUser, user_id)
        try:
            report, _saved = sales_audit.start(own, user, site, audit_service.get_prober(), audit_service.get_runner(),
                                               again)
        except AuditError as e:
            return _refusal(e)
        name, ready = audit_service.display_domain(report.host), report.status == "done"
        ended = report.finished_at or now()
        seen, old = report.checked_at or ended, ended < now() - timedelta(seconds=audit_service.FRESH_SECONDS)
        fresh = own.execute(pg_insert(StaffAuditSend).values(id=uuid.uuid4(), report_id=report.id, user_id=user_id,
                                                               tg_chat_id=place[0], tg_thread_id=place[1])
                            .on_conflict_do_nothing().returning(StaffAuditSend.id)).first()
        moved = fresh is None and own.execute(
            update(StaffAuditSend).where(StaffAuditSend.report_id == report.id, StaffAuditSend.user_id == user_id,
                                         StaffAuditSend.status == "pending")
            .values(tg_chat_id=place[0], tg_thread_id=place[1]).returning(StaffAuditSend.id)).first() is not None
        own.commit()
    # проверка могла кончиться раньше, чем записана просьба
    db.info.setdefault("after_commit", []).append(deliver_async)
    if fresh is None:
        return (TEXT_ALREADY if moved else TEXT_SENDING) % name  # не перенесли: файл уже уходит в прежнее место
    if old:
        return TEXT_READY % (name, seen.astimezone(audit_sales_pdf.MSK).strftime("%d.%m.%Y"), call + name)
    return (TEXT_JUST if ready else TEXT_STARTED) % name


def _later(seconds: int) -> str:
    return "через %d мин" % max(1, -(-seconds // 60))


def _refusal(e: AuditError) -> str:
    if e.code == "rate_limited":
        limit = TEXT_LIMIT_DOMAIN if e.extra.get("scope") == "domain" else TEXT_LIMIT_STAFF
        return limit % _later(e.retry_after or 60)
    return TEXT_BUSY if e.code == "busy" else TEXT_NO_SITE


# ---------------------------------------------------------------- доставка

def deliver_async() -> None:
    """Из webhook после commit и из потока проверок: ни тот ни другой не ждет Telegram."""
    threading.Thread(target=deliver_quietly, name="echo-site-bot", daemon=True).start()


def deliver_quietly() -> None:
    try:
        deliver()
    except Exception as e:  # noqa: BLE001 - сбой доставки не мешает проверке; повторит echo-notify
        log.warning("Отчет сотруднику не доставлен: %s", type(e).__name__)


def deliver(factory=None, telegram: Optional[TelegramApi] = None) -> Counter:
    """Отправить все готовое. Каждую просьбу берет один вызов, поэтому одновременные проходы не мешают друг другу."""
    from echo_api.database import session_factory
    from echo_api.notify import bot

    factory, counts = factory or session_factory(), Counter[str]()
    with factory() as db:
        unfinished = select(StaffAuditSend.id).where(StaffAuditSend.status.in_(("pending", "sending")))
        if db.scalar(unfinished.limit(1)) is None:
            return counts
        if restore_guard.outbound_block(db) is not None:  # база из копии: файл мог уйти раньше
            return Counter(restore_hold=1)
        db.execute(update(StaffAuditSend)
                   .where(StaffAuditSend.status == "sending", StaffAuditSend.claimed_at < now() - STALE)
                   .values(status=case((StaffAuditSend.attempts >= MAX_ATTEMPTS, "failed"), else_="pending")))
        audit_service.reap(db)  # служба перезапускалась посреди проверки: сотрудник узнает, что ее надо повторить
        waiting = list(db.scalars(
            select(StaffAuditSend.id).join(AuditReport, AuditReport.id == StaffAuditSend.report_id)
            .where(StaffAuditSend.status == "pending", AuditReport.status.in_(("done", "failed")),
                   or_(StaffAuditSend.not_before.is_(None), StaffAuditSend.not_before <= now()))
            .order_by(StaffAuditSend.created_at).limit(BATCH)))
        row = bot.get_row(db) if waiting else None
        telegram = telegram or (bot.api_for(row) if row is not None else None)
    if telegram is None:
        return counts
    for send_id in waiting:
        outcome = _deliver_one(factory, telegram, send_id)
        if outcome is not None:
            counts[outcome] += 1
    return counts


def _deliver_one(factory, telegram: TelegramApi, send_id: uuid.UUID) -> Optional[str]:
    with factory() as db:
        claimed = db.execute(update(StaffAuditSend)
                             .where(StaffAuditSend.id == send_id, StaffAuditSend.status == "pending")
                             .values(status="sending", attempts=StaffAuditSend.attempts + 1, claimed_at=now())
                             .returning(StaffAuditSend.report_id, StaffAuditSend.user_id,
                                        StaffAuditSend.attempts, StaffAuditSend.tg_chat_id,
                                        StaffAuditSend.tg_thread_id)).first()
        db.commit()
        if claimed is None:
            return None  # взял другой проход
        user, chat = db.get(AppUser, claimed.user_id), db.get(StaffChat, claimed.user_id)
        report = db.get(AuditReport, claimed.report_id)
        if user is None or report is None:
            return None  # удалены вместе с просьбой
        if chat is None or chat.tg_chat_id is None or not allowed(db, user):
            return _finish(factory, send_id, claimed.attempts, "cancelled")
        group, private = claimed.tg_chat_id, str(chat.tg_chat_id)
        target, host = str(group or private), report.host
        name = audit_service.display_domain(host)
        content, problem = _content(db, user, report, name)
        note = _vk_note(report.result, name) if content is not None else ""
    # соединение с базой на время запроса к Telegram не держим
    reply = _send(telegram, target, host, name, content, problem, claimed.tg_thread_id)
    if reply.kind == OK:
        done = _finish(factory, send_id, claimed.attempts, "sent")
        if note:  # только сотруднику лично: подпись файла уходит клиенту, а в группе он может быть сам
            telegram.send_message(private, note)
        return done
    revoked = reply.code == 401  # токен бота отозван: ждем новый, как у сводок
    if claimed.attempts < MAX_ATTEMPTS and (reply.kind != REJECTED or revoked):
        pause = REVOKED_AFTER if revoked else reply.retry_after or RETRY_AFTER
        return _finish(factory, send_id, claimed.attempts, "pending", now() + timedelta(seconds=pause))
    if group is not None and claimed.attempts < MAX_ATTEMPTS:
        # группа сменила id либо не принимает файл (бота убрали, нет права, тема закрыта): тогда в личный чат
        _finish(factory, send_id, claimed.attempts, "pending", move=(reply.migrate_to_chat_id,))
        return _deliver_one(factory, telegram, send_id)
    # последние слова только в личный чат; не дошли туда сами слова или бот там заблокирован: писать некуда
    if group is not None or content is not None and reply.code != 403:
        telegram.send_message(private, TEXT_NO_FILE % name if content is not None else problem)
    return _finish(factory, send_id, claimed.attempts, "failed")


def _send(telegram: TelegramApi, chat: str, host: str, name: str, content: Optional[bytes], problem: str,
          thread: Optional[int] = None) -> Reply:
    if content is None:
        return telegram.send_message(chat, problem, thread=thread)
    short = host.isascii() and "xn--" not in host and len(host) <= 80
    return telegram.send_document(chat, content, "audit-%s.pdf" % host if short else "echo-ai-audit.pdf",
                                  "application/pdf", CAPTION % name[:200], thread)


def _vk_note(result, name: str) -> str:
    """Сотруднику, а не клиенту: почему в файле нет записей ВКонтакте. Номер отказа помогает найти причину."""
    activity = result.get("activity") if isinstance(result, dict) else None
    vk = activity.get("vk") if isinstance(activity, dict) else None
    status, code = (vk.get("status"), vk.get("code")) if isinstance(vk, dict) else (None, None)
    text = VK_LOST if status == "no_data" else VK_KEY if status == "no_key" and code else ""
    return text % (name[:200], " (отказ %d)" % code if type(code) is int and code else "") if text else ""


def _content(db: Session, user: AppUser, report: AuditReport, name: str) -> tuple[Optional[bytes], str]:
    """PDF или слова, почему его нет."""
    from echo_api import sales_audit

    if report.status == "failed":
        return None, (TEXT_TIMEOUT if report.error_code == "timeout" else TEXT_FAILED) % name
    if report.site_status != "ok":
        return None, TEXT_SITE.get(report.site_status or "", TEXT_SITE_DOWN) % name
    try:
        return sales_audit.pdf(db, user, report.id), ""
    except Exception as e:  # noqa: BLE001 - файл не собрался: сотрудник не должен ждать его молча
        log.error("PDF для бота не собран: %s", type(e).__name__)
        return None, TEXT_FAILED % name


def _finish(factory, send_id: uuid.UUID, attempt: int, status: str, not_before: Optional[datetime] = None,
            move: Optional[tuple[Optional[int]]] = None) -> str:
    """move: (новая группа,) или (None,), тогда файл уйдет в личный чат."""
    values: dict[str, Any] = {"status": status, "not_before": not_before}
    if move is not None:
        values.update(tg_chat_id=move[0], tg_thread_id=None)
    with factory() as db, db.begin():
        db.execute(update(StaffAuditSend)
                   .where(StaffAuditSend.id == send_id, StaffAuditSend.status == "sending",
                          StaffAuditSend.attempts == attempt)
                   .values(**values))
    return "retry" if status == "pending" else status
