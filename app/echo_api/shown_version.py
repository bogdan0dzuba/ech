"""Версия показанного подключения: старое окно кабинета не отключает доступ, которого на нем не было (решение 1428).

Кабинет получает версию вместе с состоянием сервиса и возвращает ее при отключении. Версия меняется каждый раз, когда
доступ дают заново, даже тот же самый; продление токена и проверка ее не меняют. Кабинет ее содержимое не разбирает.
"""
from datetime import UTC
from typing import Annotated

from fastapi import HTTPException, Query

# параметр DELETE; не передан (вкладка открыта до выката): отключаем без сверки, как раньше
Expected = Annotated[str | None, Query(max_length=64)]


class Changed(HTTPException):
    """Подключение с тех пор заменили: ничего не стерто, наружу запросов не было."""

    def __init__(self):
        super().__init__(409, "connection_changed")


def of(row) -> str | None:
    """row: Connection, RepoAccess, WpCredential или строка канала (Telegram, ВКонтакте, Threads). None: подключения нет."""
    if row is None or row.status == "revoked":
        return None
    at = getattr(row, "attempt_at", None) or row.created_at
    return at.astimezone(UTC).isoformat()


def check(db, row, expected: str | None) -> None:
    """Сверить под блокировкой строки, до стирания и отзыва в сервисе. Уже отключено: пропускаем, это повтор после
    обрыва связи, и маршрут отвечает на него как без версии. Стирать нечего."""
    if expected is not None and of(row) not in (None, expected):
        db.rollback()
        raise Changed()
