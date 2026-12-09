"""Ручная проверка Telegram: `python -m echo_api.telegram_check --yes` шлет ОДИН тестовый пост в ТЕСТОВЫЙ канал.

Канал берется из TELEGRAM_TEST_CHAT_ID (свой тестовый канал владельца, бот в нем администратор). В канал клиента эта
проверка не пишет никогда. Без --yes ничего не отправляется. После поста читает обновления канала и печатает,
увидел ли бот свой пост (так проверяется сверка из docs/TELEGRAM.md). Токен нигде не печатается.
"""

import os
import re
import sys
import time
import uuid
from pathlib import Path

from echo_api import telegram_publisher as tp

SECRETS = Path("~/.config/echo-ai/secrets.env").expanduser()
NAMES = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_ALERT_CHAT_ID", "TELEGRAM_TEST_CHAT_ID")
LINE = re.compile(r"^(TELEGRAM_BOT_TOKEN|TELEGRAM_ALERT_CHAT_ID|TELEGRAM_TEST_CHAT_ID)=([A-Za-z0-9._~+/:=@-]{1,8192})$")
TEST_TEMPLATE = (
    "**Проверка связи Echo AI**\n\n"
    "Это тестовый пост проверки публикации в Telegram-канал. Он нужен только затем, чтобы убедиться, что бот "
    "администратор канала и текст доходит без искажений. Его можно удалить.\n\n{{article_url}}"
)
TEST_URL = "https://echo-ai.tech/"


class _CheckPublisher(tp.TelegramPublisher):
    _allow_check_keys = True  # ключи echo-check-...: только здесь, боевой адаптер их отвергает


def load_secrets(path: Path = SECRETS) -> None:
    """secrets.env не исполняется через shell (docs/set-secret.md): читаются только строки NAME=value из NAMES."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        found = LINE.match(line)
        if found and not os.getenv(found.group(1)):
            os.environ[found.group(1)] = found.group(2)


def main(argv: list[str], api=None) -> int:
    if argv != ["--yes"]:
        print("Использование: python -m echo_api.telegram_check --yes (один тестовый пост в тестовый канал)")
        return 2
    load_secrets()
    try:
        config = tp.TelegramConfig.from_env()
        if not os.getenv("TELEGRAM_TEST_CHAT_ID", "").strip():
            raise tp.TelegramError("нет TELEGRAM_TEST_CHAT_ID (свой тестовый канал)")
        chat = tp.normalize_chat_id(os.getenv("TELEGRAM_TEST_CHAT_ID"))
    except tp.TelegramError as e:
        print("Не отправлено: %s" % tp.redact(e))
        return 1
    api = api or tp.TelegramApi(config)
    key = "echo-check-%d-tg" % int(time.time())
    secret = uuid.uuid4().hex + uuid.uuid4().hex  # разовый секрет: проверка не трогает секрет сервера
    store = tp.InMemoryStore()
    store.add(key)
    publisher = _CheckPublisher(api, store, chat, secret)
    result = publisher.claim_and_send(key, tp.render_variant(TEST_TEMPLATE, TEST_URL, key, secret), TEST_URL)
    print("Публикация: %s%s" % (result.status, " (message_id %s)" % result.message_id if result.message_id else ""))
    if result.reason:
        print("Причина: %s" % tp.redact(result.reason, config.token))
    if result.status != tp.PUBLISHED:
        return 1
    hint = publisher.reconcile(key)
    print("Сверка по обновлениям канала: %s. %s" % (hint.state, hint.note))
    print("Удалите тестовый пост в канале вручную, если он не нужен.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
