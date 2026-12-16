"""Роботы нейросетей на статьях клиента в кабинете (Issue #611, docs/AI-BOTS.md): только чтение агрегатов.

GET видят все участники проекта; в режиме «поддержка» маршрут закрыт (его нет в `support.ALLOWED_GET`), как панель
контрольных вопросов. Данные только по client_id выбранного проекта (current).
"""
from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from echo_api import ai_bots_store
from echo_api.api_routes import Current, current
from echo_api.database import get_db

router = APIRouter(prefix="/api/ai-bots")
NO_STORE = {"Cache-Control": "no-store"}


@router.get("")
def get_bots(days: int = Query(30, ge=1, le=90), cur: Current = Depends(current), db: Session = Depends(get_db)):
    return JSONResponse(ai_bots_store.client_view(db, cur.client.id, days), headers=NO_STORE)
