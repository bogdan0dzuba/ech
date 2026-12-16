"""Панель контрольных вопросов к нейросетям в кабинете (Issue #658, docs/AI-VISIBILITY.md, 3.1).

GET видят все участники проекта; в режиме «поддержка» маршрут закрыт (его нет в
`support.ALLOWED_GET`). Клиент видит только утвержденную панель
(вопросы, язык, регион) и может предложить замену формулировки; предложение ничего не меняет, пока админ не внесет его в
новую версию. Предлагает только владелец проекта. Варианты названия и конкуренты клиенту не отдаются. Нет утвержденной
панели: `panel` пусто, кабинет показывает пустое состояние (слой появляется у клиента после утверждения админом).

`GET /api/ai-panel/results` и `GET /api/ai-panel/results/{key}`: замеры live для раздела «Нейросети» (Issue #610,
`ai_results`). Тот же префикс, поэтому режим «поддержка» их тоже не читает.
"""
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictStr
from sqlalchemy.orm import Session

from echo_api import ai_panel_service as svc
from echo_api import ai_results
from echo_api.api_routes import Current, current, owner
from echo_api.database import get_db

router = APIRouter(prefix="/api/ai-panel")
NO_STORE = {"Cache-Control": "no-store"}


class SuggestionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: StrictStr
    text: StrictStr


@router.get("")
def get_panel(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return JSONResponse(svc.client_view(db, cur.client.id), headers=NO_STORE)


@router.post("/suggestions")
def suggest(body: SuggestionIn, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    try:
        svc.suggest(db, cur.client.id, cur.user.id, body.key, body.text)
        db.commit()
    except svc.PanelError as exc:
        db.rollback()
        return JSONResponse({"error": exc.code}, status_code=exc.status, headers=NO_STORE)
    return JSONResponse(svc.client_view(db, cur.client.id), headers=NO_STORE)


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
