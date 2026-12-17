"""Оповещения нам (команде Echo AI) в Telegram. Клиентам отсюда ничего не уходит.

Бот один на сводки клиентам и оповещения нам (решение 54; публикацию в канал клиента делает бот клиента,
решение 810): токен берется из кабинета (platform_secret, kind `telegram_notify`, зашифрован; модуль
echo_api.notify.bot), а не из окружения. Чат владельца, куда идут оповещения, это настройка
`TELEGRAM_ALERT_CHAT_ID` в окружении службы (api.env), не секрет. Нет токена в кабинете или нет чата: запись в журнал
и False, повтор в следующий раз. Отправка через TelegramApi: адрес с токеном бота не журналируется, причины отказа
проходят redact.
В текст не кладутся токены, логины, имена и адреса людей: только slug клиента (служебное имя папки: c-<hex>, имя из
адреса сайта клиента по решению 825 или echo-ai) и код причины,
потому что Telegram зарубежный сервис (152-ФЗ).
"""
import logging
import os
import threading
from typing import Callable, Optional

from echo_api.telegram_publisher import OK, TelegramApi, TelegramError, normalize_chat_id, redact

MAX_TEXT = 3500  # предел Telegram 4096 символов
log = logging.getLogger("echo_api.alerts")


def cabinet_api(transport=None) -> Optional[TelegramApi]:
    """Бот из кабинета или None, если токен не введен. Сбой базы и ключа шифрования идет наружу как исключение."""
    from echo_api.database import session_factory
    from echo_api.notify import bot

    with session_factory()() as db:
        row = bot.get_row(db)
        return bot.api_for(row, transport) if row is not None else None


def send(text: str, api_provider: Callable[[], Optional[TelegramApi]] = cabinet_api) -> bool:
    """True, если Telegram принял сообщение. Нет настроек или сбой: запись в журнал и False (повтор в следующий раз)."""
    try:
        chat = (os.getenv("TELEGRAM_ALERT_CHAT_ID") or "").strip()
        chat = normalize_chat_id(chat, private_ok=True) if chat else ""
    except TelegramError as e:
        log.warning("Оповещение не отправлено: TELEGRAM_ALERT_CHAT_ID: %s. Текст: %s", e, text)
        return False
    if not chat:
        log.warning("Оповещение не отправлено: не задан TELEGRAM_ALERT_CHAT_ID. Текст: %s", text)
        return False
    try:
        api = api_provider()
    except Exception as e:  # noqa: BLE001 - база или ключ шифрования недоступны; в журнал только тип и текст без токена
        log.warning("Оповещение не отправлено: токен бота недоступен (%s: %s). Текст: %s",
                    type(e).__name__, redact(str(e))[:200], text)
        return False
    if api is None:
        log.warning("Оповещение не отправлено: токен бота не введен в кабинете (админка, Telegram). Текст: %s", text)
        return False
    reply = api.send_message(chat, text[:MAX_TEXT])
    if reply.kind != OK:
        log.error("Оповещение не отправлено: %s. Текст: %s", reply.reason, text)
        return False
    return True


def send_async(text: str) -> None:
    """Оповещение из потока, который нельзя задерживать (вход человека): сбой Telegram не ломает и не тормозит запрос.
    Вызывать только после commit, когда событие уже зафиксировано."""
    threading.Thread(target=send, args=(text,), name="echo-alert", daemon=True).start()


# Оповещения о доступе админов (решение 112): в тексте нет логинов и адресов, только что произошло. Нужны, потому что
# окно «Команды» 12 часов: украденная сессия суперадмина может выдать роль admin или вернуть вход, и владелец должен
# узнать об этом сразу, а не из журнала.
ADMIN_GRANTED_TEXT = ("Echo AI: суперадмин выдал роль админа (разделы Клиенты и Статьи). "
                      "Вход суперадмина старше 10 минут: %s. "
                      "Если это были не вы, откройте «Админка, Команда», снимите права и закройте свои сессии.")
ADMIN_INVITE_USED_TEXT = ("Echo AI: человек вошел по приглашению и получил роль админа (разделы Клиенты и Статьи). "
                          "Если приглашение вы не создавали, откройте «Админка, Команда» и снимите права.")
ADMIN_ENABLED_TEXT = ("Echo AI: суперадмин включил вход отключенному админу (разделов сверх умолчаний: %s). "
                      "Вход суперадмина старше 10 минут: %s. Если это были не вы, отключите вход в «Админка, Команда».")
