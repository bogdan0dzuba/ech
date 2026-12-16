"""Калитка выпуска по индексации в админке (Issue #609, B7.16, решение 146 предв.). Раздел «clients».

Админ включает калитку клиенту и задает пороги; видит итог последнего расчета и готовую причину паузы для клиента.
Паузу ставит человек существующей кнопкой паузы (POST /api/admin/clients/{id}/publishing/pause, решение 35): этот
модуль выпуск не останавливает. Журнал платформы: index_gate.settings (id клиента, включено, пороги).
"""
import uuid

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import access, index_gate
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.models import Client

router = APIRouter(prefix="/api/admin/clients", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")
NO_STORE = {"Cache-Control": "no-store"}


class GateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool
    min_share: StrictInt | None = None  # проценты; null: по умолчанию
    min_pages: StrictInt | None = None  # статей в выборке; null: по умолчанию


def reply(body, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=NO_STORE)


def _client(db: Session, raw: str):
    try:
        cid = uuid.UUID(raw)
    except (ValueError, AttributeError, TypeError):
        return None
    return cid if db.scalar(select(Client.id).where(Client.id == cid)) is not None else None


@router.get("/{client_id}/index-gate")
def index_gate_get(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    cid = _client(db, client_id)
    if cid is None:
        return reply({"error": "not_found"}, 404)
    return reply(index_gate.view(db, cid))


@router.put("/{client_id}/index-gate")
def index_gate_put(client_id: str, body: GateIn, admin: Admin = Depends(require_clients),
                   db: Session = Depends(get_db)):
    cid = _client(db, client_id)
    if cid is None:
        return reply({"error": "not_found"}, 404)
    try:
        index_gate.configure(db, cid, enabled=body.enabled, min_share=body.min_share, min_pages=body.min_pages,
                             user_id=admin.user.id)
    except ValueError:
        db.rollback()
        return reply({"error": "out_of_range"}, 422)
    access.audit(db, admin.user, "index_gate.settings", cid, enabled=body.enabled, min_share=body.min_share,
                 min_pages=body.min_pages)
    db.commit()
    return reply(index_gate.view(db, cid))
