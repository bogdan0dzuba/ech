"""Общее для маршрутов (Issue #1352): заголовки закрытого ответа, ответ JSON и поиск клиента по номеру из адреса.

Новый маршрут берет их отсюда, а не заводит свою копию.
"""
import uuid

from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api.models import Client

# Ответ с данными клиента или админки: не кэшировать и не отдавать адрес страницы наружу.
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def reply(body, status: int = 200, extra: dict | None = None) -> JSONResponse:
    """extra: дополнительные заголовки ответа, например Retry-After."""
    return JSONResponse(body, status_code=status, headers={**NO_STORE, **(extra or {})})


def client_id_or_none(db: Session, raw: str) -> uuid.UUID | None:
    """Номер клиента из адреса; None, если это не UUID или такого клиента нет (маршрут отвечает 404).

    Право на клиента здесь не проверяется: его держит зависимость маршрута (require_section и другие).
    """
    try:
        cid = uuid.UUID(raw)
    except (ValueError, AttributeError, TypeError):
        return None
    return cid if db.scalar(select(Client.id).where(Client.id == cid)) is not None else None
