"""Сообщество ВКонтакте клиента в кабинете (Issue #1131, docs/VK.md): /api/connections/vk.

Клиент берется из сессии, менять доступ может только владелец клиента. PUT принимает ключ сообщества, проверяет его и
подключает вместе с разрешением на анонсы; PUT /autopost выключает и включает их. Ключа в ответах нет.
POST /page по адресу сообщества отдает ссылку на его страницу ключей (vk_page) и ничего не сохраняет.
"""
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr
from sqlalchemy.orm import Session

from echo_api import service_hold, shown_version, vk_page
from echo_api import vk_access as vk
from echo_api.api_routes import Current, current, owner
from echo_api.database import get_db
from echo_api.route_tools import reply

router = APIRouter(prefix="/api/connections/vk")


def _error(code: str, status: int = 422) -> JSONResponse:
    return reply({"error": code}, status,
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


class PageBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    address: StrictStr = Field(max_length=200)


class AutopostBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


@router.get("")
def get_access(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return reply(vk.view(db, vk.get(db, cur.client.id), cur.user, cur.client))


@router.put("")
def connect(body: ConnectBody, cur: Current = Depends(owner), db: Session = Depends(get_db),
            checker: vk.Checker = Depends(vk.get_checker)):
    if not vk.available(cur.user, cur.client):
        return _error("not_open", 403)
    if (held := _held(db, cur.client.id)) is not None:
        return held
    try:
        row = vk.connect(db, checker, cur.client.id, cur.user.id, body.key, consent=body.consent,
                         consent_version=body.consent_version)
    except vk.ConnectError as e:
        return _error(e.code, e.status)
    return reply(vk.view(db, row, cur.user, cur.client))


@router.post("/page")
def key_page(body: PageBody, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    who = str(cur.client.id)
    db.rollback()  # ответа ВКонтакте ждем без открытой транзакции
    return reply(vk_page.find(body.address, who))


@router.put("/autopost")
def set_autopost(body: AutopostBody, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Выключить можно и под остановкой."""
    if body.enabled and (held := _held(db, cur.client.id)) is not None:
        return held
    try:
        row = vk.set_autopost(db, cur.client.id, cur.user.id, body.enabled)
    except vk.ConnectError as e:
        return _error(e.code, e.status)
    return reply(vk.view(db, row, cur.user, cur.client))


@router.post("/check")
def check(cur: Current = Depends(owner), db: Session = Depends(get_db), checker: vk.Checker = Depends(vk.get_checker)):
    if (held := _held(db, cur.client.id)) is not None:
        return held
    try:
        row, transient = vk.recheck(db, checker, cur.client.id, cur.user.id)
    except vk.ConnectError as e:
        return _error(e.code, e.status)
    return reply({**vk.view(db, row, cur.user, cur.client), **({"problem": transient} if transient else {})})


@router.delete("")
def disconnect(cur: Current = Depends(owner), db: Session = Depends(get_db),
               expected: shown_version.Expected = None):
    """expected: версия подключения с экрана; оно уже другое: 409 connection_changed."""
    try:
        had = vk.revoke(db, cur.client.id, cur.user.id, expected=expected)
    except vk.ConnectError as e:  # owner_only: проект передали, пока запрос ждал
        return _error(e.code, e.status)
    if not had:
        return _error("not_connected", 409)
    return reply({"disconnected": True})
