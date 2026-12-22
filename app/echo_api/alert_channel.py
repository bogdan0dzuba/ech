"""Запасной канал оповещений команде, не зависящий от базы и ключа шифрования (Issue #628).

Пока база и ключ целы, токен бота из кабинета и чат команды кладутся в закрытый файл (refresh, вызывает echo-notify раз
в 5 минут). Когда база или ключ пропали, из этого файла шлют alerts.send и сторож ops/echo-watch (root). Файл 0600,
владелец echo: эта учетная запись и так читает базу и ключ, новых прав файл не дает. Значения в журнал не попадают.

Файл стирается только по действию в кабинете (удаление или замена бота, отвязка чата: forget). Пустая или недоступная
база его не трогает: именно тогда он нужен.
"""
import logging
import os
import re
import tempfile
from typing import Optional

from sqlalchemy import event

from echo_api.telegram_publisher import TOKEN_RE

DEFAULT_PATH = "/var/lib/echo/alert-channel.env"
_CHAT_RE = re.compile(r"^(-?\d{1,20}|@[A-Za-z0-9_]{5,32})$")
log = logging.getLogger("echo_api.alert_channel")


def path() -> str:
    return os.getenv("ECHO_ALERT_CHANNEL") or DEFAULT_PATH


def read() -> tuple[str, str]:
    """(токен, чат) из файла; чего нет или что не того вида, то пустая строка."""
    values = {}
    try:
        with open(path(), encoding="utf-8") as f:
            for line in f.read(1024).splitlines():
                key, _, value = line.partition("=")
                values[key] = value
    except (OSError, UnicodeError):
        return "", ""
    token, chat = values.get("TOKEN", ""), values.get("CHAT", "")
    return (token if TOKEN_RE.fullmatch(token) else ""), (chat if _CHAT_RE.fullmatch(chat) else "")


def write(token: str, chat: str) -> bool:
    """Записать файл целиком (0600). True, если что-то изменилось; значения не того вида не пишутся."""
    if not TOKEN_RE.fullmatch(token) or not _CHAT_RE.fullmatch(chat) or read() == (token, chat):
        return False
    target = path()
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(target) or ".", prefix=".alert-channel.")  # mkstemp: 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("TOKEN=%s\nCHAT=%s\n" % (token, chat))
        os.replace(tmp, target)
    except BaseException:
        os.unlink(tmp)
        raise
    return True


def forget_after_commit(db) -> None:
    """Стереть после фиксации действия кабинета: до нее echo-notify еще видит прежние значения и записал бы их снова."""
    event.listen(db, "after_commit", lambda _session: forget(), once=True)


def forget() -> None:
    try:
        os.unlink(path())
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning("Запасной канал оповещений не стерт (%s)", type(e).__name__)


def refresh(factory=None) -> Optional[str]:
    """Обновить файл из кабинета. "saved", "same", "changed", "no_bot", "no_chat", "invalid". Сбой базы или ключа:
    исключение, файл цел."""
    from echo_api.database import session_factory

    factory = factory or session_factory()
    state, token, chat = _cabinet(factory)
    if state:
        return state
    if not write(token, chat):
        return "same"
    # пока писали, бота или чат могли сменить: стирание после их фиксации прошло бы раньше записи
    if _cabinet(factory) != (None, token, chat):
        forget()
        return "changed"
    return "saved"


def _cabinet(factory) -> tuple:
    """(None, токен, чат) из кабинета или (причина, "", ""), если записывать нечего."""
    from echo_api.notify import bot, team

    with factory() as db:
        row = bot.get_row(db)
        if row is None:
            return "no_bot", "", ""
        token = bot.open_token(row)
        linked = team.chat_id(db)
    chat = str(linked) if linked is not None else (os.getenv("TELEGRAM_ALERT_CHAT_ID") or "").strip()
    if not chat:
        return "no_chat", "", ""
    if not TOKEN_RE.fullmatch(token) or not _CHAT_RE.fullmatch(chat):
        return "invalid", "", ""
    return None, token, chat
