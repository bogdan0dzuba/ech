"""Канал Telegram клиента в кабинете (Issue #109, docs/TELEGRAM.md, раздел «Канал клиента»): /api/connections/telegram.

Клиент берется из сессии (api_routes.current), менять доступ может только владелец клиента; режим «поддержка» только
читает. Порядок: POST /code (одноразовый код), клиент публикует код в своем канале, webhook бота запоминает канал, GET
показывает его в `pending`, POST /confirm подключает и разрешает анонсы, PUT /autopost включает и выключает их.
Код отдается один раз, в ответе на свою выдачу. Токена бота и id
канала в ответах нет. Ответы не кэшируются.
"""
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr
from sqlalchemy.orm import Session

from echo_api import service_hold, shown_version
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


def _held(db: Session, client_id) -> JSONResponse | None:
    """Заявка на удаление, закрытый клиент (#627): под остановкой не подключаем и к Telegram не ходим."""
    if not service_hold.is_held(db, client_id, service_hold.FULL):
        return None
    db.rollback()
    return _error("service_hold", 409)


class ConfirmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    found_at: StrictStr = Field(max_length=64)  # какой именно найденный канал видел владелец (pending.found_at)
    consent: StrictBool
    consent_version: StrictStr = Field(max_length=32)


@router.get("")
def get_channel(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return _reply(tg.view(db, tg.get(db, cur.client.id)))


@router.post("/code")
def issue_code(cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Одноразовый код для публикации в канале. Действующее подключение работает до подтверждения нового канала."""
    if (held := _held(db, cur.client.id)) is not None:
        return held
    try:
        code = tg.issue_code(db, cur.client.id, cur.user.id)
    except tg.ConnectError as e:
        return _error(e.code, e.status)
    return _reply({**tg.view(db, tg.get(db, cur.client.id)), "code": code})


@router.post("/confirm")
def confirm_channel(body: ConfirmBody, cur: Current = Depends(owner), db: Session = Depends(get_db),
                    checker: tg.Checker = Depends(tg.get_checker)):
    """Подключить найденный по коду канал. Непроверенное не сохраняется, прежний канал остается как был."""
    if (held := _held(db, cur.client.id)) is not None:
        return held
    try:
        row = tg.confirm(db, checker, cur.client.id, cur.user.id, body.found_at, consent=body.consent,
                         consent_version=body.consent_version)
    except tg.ConnectError as e:
        return _error(e.code, e.status)
    return _reply(tg.view(db, row))


class AutopostBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool
    expected: StrictStr | None = Field(default=None, max_length=64)  # autopost_version, которую показывал экран


@router.put("/autopost")
def set_autopost(body: AutopostBody, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Автоматические анонсы новых статей в подключенном канале. Выключить можно и под остановкой.
    Канал, сайт или разрешение уже не те, что на экране: 409 autopost_changed, ничего не записано."""
    if body.enabled and (held := _held(db, cur.client.id)) is not None:
        return held
    try:
        row = tg.set_autopost(db, cur.client.id, cur.user.id, body.enabled, body.expected)
    except tg.ConnectError as e:
        return _error(e.code, e.status)
    return _reply(tg.view(db, row))


@router.post("/check")
def check_channel(cur: Current = Depends(owner), db: Session = Depends(get_db),
                  checker: tg.Checker = Depends(tg.get_checker)):
    """Проверить подключение заново. Временный сбой Telegram: статус не меняется, в ответе поле problem."""
    if (held := _held(db, cur.client.id)) is not None:
        return held
    try:
        row, transient = tg.recheck(db, checker, cur.client.id, cur.user.id)
    except tg.ConnectError as e:
        return _error(e.code, e.status)
    body = tg.view(db, row)
    if transient is not None:
        body["problem"] = transient
    return _reply(body)


@router.delete("")
def delete_channel(cur: Current = Depends(owner), db: Session = Depends(get_db),
                   expected: shown_version.Expected = None):
    """Отключить: стереть канал у нас. Бота из канала убирает клиент. expected: версия подключения с экрана, оно уже
    другое: 409 connection_changed."""
    if not tg.revoke(db, cur.client.id, cur.user.id, expected=expected):
        return _error("not_connected", 409)
    return _reply({"disconnected": True})
