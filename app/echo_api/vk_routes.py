"""Сообщество ВКонтакте клиента в кабинете (Issue #1131, docs/VK.md): /api/connections/vk.

Клиент берется из сессии, менять доступ может только владелец клиента. PUT принимает ключ сообщества, проверяет его и
подключает вместе с разрешением на анонсы; PUT /autopost выключает и включает их. Ключа в ответах нет.
"""
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr
from sqlalchemy.orm import Session

from echo_api import service_hold, shown_version
from echo_api import vk_access as vk
from echo_api.api_routes import Current, current, owner
from echo_api.database import get_db

router = APIRouter(prefix="/api/connections/vk")
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def _reply(body, status: int = 200, extra: dict | None = None) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers={**NO_STORE, **(extra or {})})


def _error(code: str, status: int = 422) -> JSONResponse:
    return _reply({"error": code}, status,
                  {"Retry-After": str(vk.CHECK_INTERVAL)} if code in ("rate_limited", "busy") else None)


def _held(db: Session, client_id) -> JSONResponse | None:
    if not service_hold.is_held(db, client_id, service_hold.FULL):
        return None
    db.rollback()
    return _error("service_hold", 409)


class ConnectBody(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    key: StrictStr = Field(max_length=2000, repr=False)
    consent: StrictBool
    consent_version: StrictStr = Field(max_length=32)


class AutopostBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


@router.get("")
def get_access(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return _reply(vk.view(db, vk.get(db, cur.client.id), cur.user))


@router.put("")
def connect(body: ConnectBody, cur: Current = Depends(owner), db: Session = Depends(get_db),
            checker: vk.Checker = Depends(vk.get_checker)):
    if not vk.available(cur.user):
        return _error("not_open", 403)
    if (held := _held(db, cur.client.id)) is not None:
        return held
    try:
        row = vk.connect(db, checker, cur.client.id, cur.user.id, body.key, consent=body.consent,
                         consent_version=body.consent_version)
    except vk.ConnectError as e:
        return _error(e.code, e.status)
    return _reply(vk.view(db, row, cur.user))


@router.put("/autopost")
def set_autopost(body: AutopostBody, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Выключить можно и под остановкой."""
    if body.enabled and (held := _held(db, cur.client.id)) is not None:
        return held
    try:
        row = vk.set_autopost(db, cur.client.id, cur.user.id, body.enabled)
    except vk.ConnectError as e:
        return _error(e.code, e.status)
    return _reply(vk.view(db, row, cur.user))


@router.post("/check")
def check(cur: Current = Depends(owner), db: Session = Depends(get_db), checker: vk.Checker = Depends(vk.get_checker)):
    if (held := _held(db, cur.client.id)) is not None:
        return held
    try:
        row, transient = vk.recheck(db, checker, cur.client.id, cur.user.id)
    except vk.ConnectError as e:
        return _error(e.code, e.status)
    return _reply({**vk.view(db, row, cur.user), **({"problem": transient} if transient else {})})


@router.delete("")
def disconnect(cur: Current = Depends(owner), db: Session = Depends(get_db),
               expected: shown_version.Expected = None):
    """expected: версия подключения с экрана; оно уже другое: 409 connection_changed."""
    if not vk.revoke(db, cur.client.id, cur.user.id, expected=expected):
        return _error("not_connected", 409)
    return _reply({"disconnected": True})
