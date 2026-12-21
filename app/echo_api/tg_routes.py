"""Канал Telegram клиента в кабинете (Issue #109, docs/TELEGRAM.md, раздел «Канал клиента»): /api/connections/telegram.

Клиент берется из сессии (api_routes.current), менять доступ может только владелец клиента; режим «поддержка» только
читает. Токен бота приходит в теле запроса, проверяется запросами к api.telegram.org и сохраняется зашифрованным; в
ответы, журналы и сообщения об ошибках он не попадает (ответы Telegram в причины не копируются). Ответы не кэшируются.
"""
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr
from sqlalchemy.orm import Session

from echo_api import service_hold
from echo_api import tg_channel as tg
from echo_api.api_routes import Current, current, owner
from echo_api.database import get_db

router = APIRouter(prefix="/api/connections/telegram")
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def _reply(body, status: int = 200, extra: dict | None = None) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers={**NO_STORE, **(extra or {})})


def _error(code: str, status: int = 422) -> JSONResponse:
    extra = {"Retry-After": str(tg.CHECK_INTERVAL)} if code in ("rate_limited", "busy") else None
    return _reply({"error": code}, status, extra)


class ChannelBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # repr=False: тело запроса с токеном не печатается в отладочных выводах pydantic
    token: StrictStr = Field(max_length=200, repr=False)
    channel: StrictStr = Field(max_length=200)
    consent: StrictBool
    consent_version: StrictStr = Field(max_length=32)


class AutopostBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool
    connection_version: StrictStr = Field(max_length=160)


@router.put("/autopost")
def put_autopost(body: AutopostBody, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    try:
        row = tg.set_autopost(db, cur.client.id, cur.user.id, body.enabled, body.connection_version)
    except tg.ConnectError as e:
        return _error(e.code, e.status)
    return _reply(tg.view(row))


@router.get("")
def get_channel(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return _reply(tg.view(tg.get(db, cur.client.id)))


@router.put("")
def put_channel(body: ChannelBody, cur: Current = Depends(owner), db: Session = Depends(get_db),
                checker: tg.Checker = Depends(tg.get_checker)):
    """Проверить бота и канал и сохранить. Непроверенное не сохраняется, прежний доступ остается как был."""
    if service_hold.is_held(db, cur.client.id, service_hold.FULL):  # заявка на удаление, закрытый клиент (#627)
        db.rollback()
        return _error("service_hold", 409)
    try:
        row = tg.connect(db, checker, cur.client.id, cur.user.id, body.token, body.channel, consent=body.consent,
                         consent_version=body.consent_version)
    except tg.ConnectError as e:
        return _error(e.code, e.status)
    return _reply(tg.view(row))


@router.post("/check")
def check_channel(cur: Current = Depends(owner), db: Session = Depends(get_db),
                  checker: tg.Checker = Depends(tg.get_checker)):
    """Проверить сохраненный доступ заново. Временный сбой Telegram: статус не меняется, в ответе поле problem."""
    if service_hold.is_held(db, cur.client.id, service_hold.FULL):  # как у PUT: под остановкой к Telegram не ходим
        db.rollback()
        return _error("service_hold", 409)
    try:
        row, transient = tg.recheck(db, checker, cur.client.id, cur.user.id)
    except tg.ConnectError as e:
        return _error(e.code, e.status)
    body = tg.view(row)
    if transient is not None:
        body["problem"] = transient
    return _reply(body)


@router.delete("")
def delete_channel(cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Отключить: стереть токен и канал у нас. Токен у Telegram отзывает клиент сам (@BotFather, /revoke)."""
    if not tg.revoke(db, cur.client.id, cur.user.id):
        return _error("not_connected", 409)
    return _reply({"disconnected": True})
