"""Оповещения нам (команде Echo AI) в Telegram. Клиентам отсюда ничего не уходит.

Тот же бот и чат владельца, что у оповещений публикатора (docs/TELEGRAM.md): TELEGRAM_BOT_TOKEN и
TELEGRAM_ALERT_CHAT_ID в окружении службы. Отправка через TelegramApi: адрес с токеном бота не журналируется,
причины отказа проходят redact.
В текст не кладутся токены, логины, имена и адреса людей: только slug клиента (c-<hex> или echo-ai) и код причины,
потому что Telegram зарубежный сервис (152-ФЗ).
"""
import logging

from echo_api.telegram_publisher import OK, TelegramApi, TelegramConfig, TelegramError

MAX_TEXT = 3500  # предел Telegram 4096 символов
log = logging.getLogger("echo_api.alerts")


def send(text: str, api_factory=TelegramApi) -> bool:
    """True, если Telegram принял сообщение. Нет настроек или сбой: запись в журнал и False (повтор в следующий раз)."""
    try:
        config = TelegramConfig.from_env()
    except TelegramError as e:  # текст ошибки без токена
        log.warning("Оповещение не отправлено: %s. Текст: %s", e, text)
        return False
    if not config.alert_chat_id:
        log.warning("Оповещение не отправлено: не задан TELEGRAM_ALERT_CHAT_ID. Текст: %s", text)
        return False
    reply = api_factory(config).send_message(config.alert_chat_id, text[:MAX_TEXT])
    if reply.kind != OK:
        log.error("Оповещение не отправлено: %s. Текст: %s", reply.reason, text)
        return False
    return True
