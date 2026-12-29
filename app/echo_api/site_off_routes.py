"""Отключение и включение сайта владельцем проекта (echo_api.site_off, решение 917).

POST /api/site/off и POST /api/site/on: только владелец проекта (403 owner_only у редактора, наблюдателя и в режиме
«поддержка»). Тело не нужно: проект берется из сессии и выбора вкладки (решение 107), чужой проект не достижим."""
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from echo_api import site_off
from echo_api.api_routes import Current, owner
from echo_api.database import get_db

router = APIRouter(prefix="/api/site")


def _reply(client) -> dict:
    return {"site_off": site_off.view(client)}


@router.post("/off")
def turn_off(cur: Current = Depends(owner), db: Session = Depends(get_db)):
    try:
        client = site_off.turn_off(db, cur.client.id, cur.user.id)
    except site_off.SiteOffError as e:
        return JSONResponse({"error": e.code}, status_code=e.status)
    return _reply(client)


@router.post("/on")
def turn_on(cur: Current = Depends(owner), db: Session = Depends(get_db)):
    try:
        client = site_off.turn_on(db, cur.client.id, cur.user.id)
    except site_off.SiteOffError as e:
        return JSONResponse({"error": e.code}, status_code=e.status)
    return _reply(client)
