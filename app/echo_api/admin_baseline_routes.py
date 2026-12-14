"""Исходный срез показателей сайта клиента в админке (Issue #377, решение 85): чтение, наблюдения, копия из «Здоровья
сайта», контрольная страница, печать. Раздел «clients».

Только админ с открытым разделом (или super_admin). Журнал платформы: baseline.create, baseline.item, baseline.capture,
baseline.control, baseline.seal; только id и коды, без чисел и адресов. Клиенты срез не видят и не меняют (кабинету
клиента он не нужен до отчета #318). Ответы не кэшируются.
"""
from datetime import datetime

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import access
from echo_api import site_baseline as sb
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.models import Client

router = APIRouter(prefix="/api/admin/clients", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class ControlIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    control_url: StrictStr | None = None
    control_reason: StrictStr | None = None


class ItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: StrictStr
    origin: StrictStr
    status: StrictStr
    subject: StrictStr
    method: StrictStr = "manual"
    captured_at: datetime
    data: dict | None = None
    reason: StrictStr | None = None
    region: StrictStr | None = None
    query: StrictStr | None = None
    device: StrictStr | None = None
    target_version: StrictStr | None = None
    period_from: datetime | None = None
    period_to: datetime | None = None


class CaptureIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_version: StrictStr | None = None


def reply(body, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=NO_STORE)


def fail(exc: sb.BaselineError) -> JSONResponse:
    return reply({"error": exc.code}, exc.status)


def _client(db: Session, raw: str):
    cid = sb.parse_id(raw)
    if db.scalar(select(Client.id).where(Client.id == cid)) is None:
        raise sb.BaselineError("not_found", 404)
    return cid


@router.get("/{client_id}/baseline")
def baseline_get(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    try:
        cid = _client(db, client_id)
    except sb.BaselineError as exc:
        return fail(exc)
    return reply(sb.view(db, cid))


def _write(db: Session, admin: Admin, client_id: str, action: str, work):
    """Одна транзакция: ошибка правила откатывает все, успех пишет журнал и фиксирует."""
    try:
        cid = _client(db, client_id)
        obj = work(cid)
        access.audit(db, admin.user, action, object_id=cid)
        db.commit()
        return reply({**sb.view(db, cid), "result": obj})
    except sb.BaselineError as exc:
        db.rollback()
        return fail(exc)


@router.post("/{client_id}/baseline")
def baseline_create(client_id: str, body: ControlIn, admin: Admin = Depends(require_clients),
                    db: Session = Depends(get_db)):
    return _write(db, admin, client_id, "baseline.create",
                  lambda cid: bool(sb.create(db, cid, admin.user, body.control_url, body.control_reason)))


@router.put("/{client_id}/baseline/control")
def baseline_control(client_id: str, body: ControlIn, admin: Admin = Depends(require_clients),
                     db: Session = Depends(get_db)):
    return _write(db, admin, client_id, "baseline.control",
                  lambda cid: bool(sb.set_control(db, cid, body.control_url, body.control_reason)))


@router.post("/{client_id}/baseline/items")
def baseline_item(client_id: str, body: ItemIn, admin: Admin = Depends(require_clients),
                  db: Session = Depends(get_db)):
    return _write(db, admin, client_id, "baseline.item",
                  lambda cid: str(sb.add_item(db, cid, admin.user, **body.model_dump()).id))


@router.post("/{client_id}/baseline/capture")
def baseline_capture(client_id: str, body: CaptureIn, admin: Admin = Depends(require_clients),
                     db: Session = Depends(get_db)):
    def work(cid):
        if sb.baseline_of(db, cid) is None:
            raise sb.BaselineError("not_found", 404)
        return sb.capture_projection(db, cid, admin.user, body.target_version)

    return _write(db, admin, client_id, "baseline.capture", work)


@router.post("/{client_id}/baseline/seal")
def baseline_seal(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    return _write(db, admin, client_id, "baseline.seal", lambda cid: bool(sb.seal(db, cid, admin.user)))
