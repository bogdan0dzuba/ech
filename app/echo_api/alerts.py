"""Оповещения нам (команде Echo AI) в Telegram. Клиентам отсюда ничего не уходит.

Бот один на сводки клиентам, публикацию в их каналы и оповещения нам (решение 54):
токен берется из кабинета (platform_secret, kind `telegram_notify`, зашифрован; модуль
echo_api.notify.bot), а не из окружения. Чат, куда идут оповещения, привязывает суперадмин в админке
кодом (`team_alert_chat`, echo_api.notify.team, решение 1228); если не привязан, берется настройка
`TELEGRAM_ALERT_CHAT_ID` в окружении службы (api.env), не секрет. Нет токена в кабинете или нет чата: запись в журнал
и False, повтор в следующий раз. Отправка через TelegramApi: адрес с токеном бота не журналируется, причины отказа
проходят redact.
Если база или ключ шифрования недоступны, токен и чат берутся из запасного канала (echo_api.alert_channel, Issue #628).
В текст не кладутся токены, логины, имена, почты и названия клиентов, потому что Telegram зарубежный сервис
(152-ФЗ). Клиент назван адресом сайта (домен без пути; сайта нет: метка проекта) и своей ссылкой в карточку
(echo_api.alert_sites, решения 1770 и 1873), плюс код причины или слова сервера о ней. В диагностиках с сайта
(audit_alerts) похожий на имя человека адрес частично скрыт.
"""
import logging
import os
import threading
from typing import Callable, Optional

from echo_api import alert_channel, tg_format
from echo_api.telegram_publisher import (
    OK,
    REJECTED,
    Reply,
    TelegramApi,
    TelegramConfig,
    TelegramError,
    normalize_chat_id,
    redact,
)

MAX_TEXT = 3500  # предел Telegram 4096 символов
log = logging.getLogger("echo_api.alerts")


def cabinet_api(transport=None) -> Optional[TelegramApi]:
    """Бот из кабинета или None, если токен не введен. Сбой базы и ключа шифрования идет наружу как исключение."""
    from echo_api.database import session_factory
    from echo_api.notify import bot

    with session_factory()() as db:
        row = bot.get_row(db)
        return bot.api_for(row, transport) if row is not None else None


def cached_api(transport=None) -> Optional[TelegramApi]:
    """Бот из запасного канала (файл) или None. Нужен, когда кабинет недоступен."""
    token, _ = alert_channel.read()
    return TelegramApi(TelegramConfig(token), transport) if token else None


def resolve_chat() -> str:
    return resolve_target()[0]


def resolve_target() -> tuple[str, Optional[int]]:
    """Чат оповещений и тема группы: привязанный в админке, иначе TELEGRAM_ALERT_CHAT_ID. Сбой базы: последний
    известный чат из запасного канала (без темы), иначе TELEGRAM_ALERT_CHAT_ID."""
    cached = ""
    try:
        from echo_api.database import session_factory
        from echo_api.notify import team

        with session_factory()() as db:
            linked = team.target(db)
        if linked is not None:
            return linked.chat, linked.thread
    except Exception as e:  # noqa: BLE001 - базы может не быть (проверка вне службы): остается окружение
        log.warning("Чат оповещений из кабинета не прочитан (%s): беру запасной", type(e).__name__)
        cached = alert_channel.read()[1]
    return cached or (os.getenv("TELEGRAM_ALERT_CHAT_ID") or "").strip(), None


def send(text: str, api_provider: Callable[[], Optional[TelegramApi]] = cabinet_api,
         on_topic_lost: Optional[Callable[[], None]] = None,
         on_sent: Optional[Callable[[object], None]] = None) -> bool:
    """True, если Telegram принял сообщение. Нет настроек или сбой: запись в журнал и False (повтор в следующий раз)."""
    chat, thread = resolve_target()
    return send_to(chat, _masked(text), api_provider, thread, on_topic_lost, on_sent)


def _masked(text: str) -> str:
    """Чат общий, а скрытый проект (Issue #1671) видит только суперадмин: имя папки, название и адрес заменены. База
    не ответила: оповещение о сбое важнее и уходит как есть."""
    try:
        from echo_api import hidden_projects
        from echo_api.database import session_factory

        with session_factory()() as db:
            change = hidden_projects.masker(db)
    except Exception as e:  # noqa: BLE001 - базы может не быть (проверка вне службы)
        log.warning("Скрытые проекты не прочитаны (%s): оповещение уходит как есть", type(e).__name__)
        return text
    if isinstance(text, tg_format.Alert):
        return tg_format.Alert(change(str(text)), change(text.rich), text.button)
    return change(text)


def send_to(chat: str, text: str, api_provider: Optional[Callable[[], Optional[TelegramApi]]] = None,
            thread: Optional[int] = None, on_topic_lost: Optional[Callable[[], None]] = None,
            on_sent: Optional[Callable[[object], None]] = None) -> bool:
    """То же в указанный чат (прежний чат при замене, решение 1228).
    thread: тема группы; ее удалили или закрыли: пишем в общий чат (и зовем on_topic_lost), оповещение важнее
    места. api_provider None: бот из кабинета. on_sent получает сообщение, каким его принял Telegram."""
    if api_provider is None:
        api_provider = cabinet_api
    try:
        chat = (chat or "").strip()
        chat = normalize_chat_id(chat, private_ok=True) if chat else ""
    except TelegramError as e:
        log.warning("Оповещение не отправлено: TELEGRAM_ALERT_CHAT_ID: %s. Текст: %s", e, text)
        return False
    if not chat:
        log.warning("Оповещение не отправлено: чат не привязан (админка, Telegram-бот) и TELEGRAM_ALERT_CHAT_ID "
                    "не задан. Текст: %s", text)
        return False
    try:
        api = api_provider()
    except Exception as e:  # noqa: BLE001 - база или ключ шифрования недоступны; в журнал только тип и текст без токена
        log.warning("Токен бота из кабинета недоступен (%s: %s): беру запасной канал",
                    type(e).__name__, redact(str(e))[:200])
        api = cached_api()
        if api is None:
            log.warning("Оповещение не отправлено: запасного канала нет. Текст: %s", text)
            return False
    if api is None:
        log.warning("Оповещение не отправлено: токен бота не введен в кабинете (админка, Telegram). Текст: %s", text)
        return False
    reply = _deliver(api, chat, text, thread)
    if thread is not None and reply.kind == REJECTED:
        from echo_api.notify import sender

        if sender.is_topic_error(reply.description) or sender.is_topic_closed(reply.description):
            log.warning("Темы для оповещений нет или она закрыта: шлю в общий чат группы")
            thread = None
            reply = _deliver(api, chat, text, None)
            if on_topic_lost is not None:
                on_topic_lost()
    if reply.kind != OK:
        log.error("Оповещение не отправлено: %s. Текст: %s", reply.reason, text)
        return False
    said = reply.result
    if thread is not None and isinstance(said, dict) and "message_id" in said \
            and said.get("message_thread_id") != thread:  # принял, но показал не в теме: вторую копию не шлем
        log.warning("Оповещение принято, но попало мимо выбранной темы")
        if on_topic_lost is not None:
            on_topic_lost()
    if on_sent is not None:
        on_sent(said)
    return True


def _deliver(api: TelegramApi, chat: str, text: str, thread: Optional[int]) -> Reply:
    reply = None
    if isinstance(text, tg_format.Alert):
        keyboard = tg_format.keyboard(text.button)
        reply = (api.send_rich(chat, text.rich, keyboard) if thread is None
                 else api.send_rich(chat, text.rich, keyboard, thread=thread))
        if reply.kind == REJECTED:  # явный отказ: сообщение не вышло, шлем простым текстом. Неясный исход не повторяем
            log.warning("Оформленное оповещение не принято (%s): шлю простым текстом", reply.reason)
            reply = None
    if reply is None:
        plain = str(text[:MAX_TEXT])
        reply = api.send_message(chat, plain) if thread is None else api.send_message(chat, plain, thread=thread)
    return reply


def check_message() -> str:
    """Пробное сообщение из админки: заодно видно, как Telegram этого человека показывает оформление."""
    text = "Echo AI: проверка оповещений команды. Если вы видите это сообщение, оповещения подключены."
    return tg_format.Alert(
        text,
        "<h3>Оповещения подключены</h3><p>Это проверка оповещений команды Echo AI.</p>" + tg_format.table(
            ["Что будет приходить", "Когда"],
            [["Сбои публикации", "сразу"], ["Сбои сбора данных", "после проверки"], ["Заявки на удаление", "сразу"],
             ["Роли, защита входа и опасные действия админов", "сразу"],
             ["Новый доступ к репозиторию сайта клиента", "сразу"], ["Застой клиента", "раз на причину"],
             ["Диагностики и заявки с сайта echo-ai.tech", "сразу"],
             ["Таблица «Ждет вас»: какие клиенты ждут команду", "утром в рабочий день, если есть кто"],
             ["Какие сайты проверить на санкции Google", "раз в месяц"]]),
        ("Открыть настройки бота", "/admin/telegram-bot"))


def send_async_to(chat: str, text: str, thread: Optional[int] = None) -> None:
    """send_to из отдельного потока (после commit webhook: обработчик сам исходящих запросов не делает)."""
    threading.Thread(target=send_to, args=(chat, text), kwargs={"thread": thread}, name="echo-alert-moved",
                     daemon=True).start()


def send_async(text: str) -> None:
    """Оповещение из потока, который нельзя задерживать (вход человека): сбой Telegram не ломает и не тормозит запрос.
    Вызывать только после commit, когда событие уже зафиксировано."""
    try:
        threading.Thread(target=send, args=(text,), name="echo-alert", daemon=True).start()
    except RuntimeError as e:  # поток не запустился: действие уже в базе, запрос и его следующие шаги не срываются
        log.error("Оповещение не отправлено: %s. Текст: %s", type(e).__name__, text)


# Оповещения о доступе админов (решение 112): в тексте нет логинов и адресов, только что произошло. Нужны, потому что
# повторного входа у «Команды» нет: украденная сессия суперадмина может выдать роль admin или вернуть вход, и
# владелец должен узнать об этом сразу, а не из журнала.
ADMIN_GRANTED_TEXT = ("Echo AI: суперадмин выдал роль админа (разделы Клиенты и Статьи). "
                      "Вход суперадмина старше 10 минут: %s. "
                      "Если это были не вы, откройте «Админка, Команда», снимите права и закройте свои сессии.")
ADMIN_INVITE_USED_TEXT = ("Echo AI: человек вошел по приглашению и получил роль админа (разделы Клиенты и Статьи). "
                          "Если приглашение вы не создавали, откройте «Админка, Команда» и снимите права.")
ADMIN_ENABLED_TEXT = ("Echo AI: суперадмин включил вход отключенному админу (разделов сверх умолчаний: %s). "
                      "Вход суперадмина старше 10 минут: %s. Если это были не вы, отключите вход в «Админка, Команда».")
# Опасные действия суперадмина без повторного входа (Issue #1737): тот же канал, без логинов, имен и адресов.
ADMIN_SECTIONS_TEXT = ("Echo AI: суперадмин открыл админу разделы сверх обычных: %s. "
                       "Если это были не вы, уберите разделы в «Админка, Команда» и закройте свои сессии.")
SIGNUP_OPEN_TEXT = ("Echo AI: включен режим регистрации «Открыта всем»: зарегистрироваться может любой. "
                    "Если это были не вы, верните прежний режим в «Админка, Команда» и закройте свои сессии.")
TOTP_RESET_TEXT = ("Echo AI: суперадмин сбросил приложение с кодами у другого админа, теперь тот входит без кода. "
                   "Если это были не вы, отключите этому админу вход в «Админка, Команда» и закройте свои сессии.")
DELETION_APPROVED_TEXT = ("Echo AI: одобрена заявка на удаление данных клиента, номер %s. %s"
                          "Если это были не вы, верните заявку в рассмотрение в админке и закройте свои сессии.")
DELETION_REVOKES_TEXT = "Доступы клиента отзываются сразу, это необратимо. "
