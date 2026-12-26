"""Куда бот пишет сообщения компании: чат и тема группы (приходы на счет, оповещения команды)."""
from typing import NamedTuple, Optional

SUPERGROUP_MAX_ID = -1000000000000  # id супергрупп: -100XXXXXXXXXX, у обычных групп больше, у личных чатов > 0


class Target(NamedTuple):
    """thread: тема супергруппы, None: сам чат."""

    chat: str
    thread: Optional[int]


def make(tg_chat_id: Optional[int], thread: Optional[int]) -> Optional[Target]:
    """Темы бывают только у супергрупп: номер, оставшийся от прежнего чата, не читаем."""
    if tg_chat_id is None:
        return None
    return Target(str(tg_chat_id), thread if tg_chat_id < SUPERGROUP_MAX_ID else None)
