"""Замеры нейросетей для раздела «Нейросети» кабинета (Issue #610, `ai_results`).

`GET /api/ai-panel/results` и `GET /api/ai-panel/results/{key}` видят все участники проекта; в режиме «поддержка»
маршруты закрыты (их нет в `support.ALLOWED_GET`). Вопросы клиент видит в результатах замера; саму панель (варианты
названия, конкуренты, черновик) ведет только команда в админке, клиенту она не отдается (Issue #2128).
"""
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from echo_api import ai_panel_service as svc
from echo_api import ai_results
from echo_api.api_routes import Current, current
from echo_api.database import get_db

router = APIRouter(prefix="/api/ai-panel")
NO_STORE = {"Cache-Control": "no-store"}


@router.get("/results")
def get_results(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return JSONResponse(ai_results.results(db, cur.client.id), headers=NO_STORE)


@router.get("/results/{key}")
def get_answers(key: str, cur: Current = Depends(current), db: Session = Depends(get_db)):
    try:
        body = ai_results.answers_of(db, cur.client.id, key)
    except svc.PanelError as exc:
        return JSONResponse({"error": exc.code}, status_code=exc.status, headers=NO_STORE)
    return JSONResponse(body, headers=NO_STORE)
