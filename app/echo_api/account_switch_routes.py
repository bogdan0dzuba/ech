"""Маршруты смены аккаунта в браузере (docs/ACCOUNT-SWITCH.md). Устройство и правила: account_switch.

Все три маршрута под /auth: браузер присылает cookie echo_accounts (путь /auth) только сюда и на маршруты входа.
POST проходит проверку Origin кабинета (main.guard, CSRF). Ответы no-store (main.guard).
"""
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictStr
from sqlalchemy.orm import Session

from echo_api import account_switch as acc
from echo_api.config import Settings, get_settings
from echo_api.database import get_db

router = APIRouter()


def _reply(carrier: Response, body: dict, status: int = 200) -> JSONResponse:
    """Ответ JSON с cookie, которые модуль поставил на carrier."""
    out = JSONResponse(body, status_code=status)
    out.raw_headers.extend((k, v) for k, v in carrier.raw_headers if k == b"set-cookie")
    return out


@router.get("/auth/accounts")
def accounts(request: Request, db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    """Аккаунты, в которые входили в этом браузере и чьи сессии живы. Без входа отвечает тем, что есть в cookie
    (экран входа предлагает «Продолжить как»). Адресов и логинов целиком нет, только маска."""
    items, keep, changed = acc.listing(request, db, settings)
    db.rollback()
    carrier = Response()
    if changed:  # закончившиеся и повторные записи убираются из cookie, сами сессии не трогаются
        acc._write_wallet(carrier, keep, settings)
    return _reply(carrier, {"accounts": items, "max": acc.MAX_OTHER + 1})


class SwitchBody(BaseModel):
    key: StrictStr


@router.post("/auth/switch")
def switch(body: SwitchBody, request: Request, db: Session = Depends(get_db),
           settings: Settings = Depends(get_settings)):
    """Сделать текущим другой аккаунт этого браузера без повторного входа. Права, срок и свежесть входа остаются
    своими у каждой сессии: переключение ничего не продлевает и не освежает."""
    carrier = Response()
    user = acc.switch(request, carrier, db, body.key, settings)
    if user is None:
        return _reply(carrier, {"error": "account_not_found"}, 404)
    return _reply(carrier, {"ok": True})


@router.post("/auth/logout-browser")
def logout_browser(request: Request, db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    """«Выйти из всех аккаунтов» на этом устройстве (общий компьютер). Без входа тоже 200: стирает cookie."""
    carrier = Response()
    ended = acc.logout_browser(request, carrier, db, settings)
    return _reply(carrier, {"ok": True, "ended": ended})
