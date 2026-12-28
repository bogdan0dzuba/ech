"""Проверка страниц сайта в поиске (решение 1344): GET /api/site/page-watch, PUT .../settings, POST .../tasks,
PUT .../trial (проверка ссылок с контрольной группой, page_trials).

Читают участники проекта. Режим «поддержка» не видит (решение 110: здесь числа Google; пути нет в support.ALLOWED_GET).
Проверка включается сама у всех, кто подключил Google. Выключает ее, включает обратно и снимает запрет новых статей
только владелец проекта. Запрет ставит владелец или сама проверка (page_watch_gate).
Решение по странице ставят владелец и участник. Google и Яндекс отсюда не вызываются, сайт клиента не меняется."""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.orm import Session

from echo_api import page_watch
from echo_api.api_routes import Current, current, owner
from echo_api.database import get_db

router = APIRouter(prefix="/api/site/page-watch")
EDITOR_ROLES = ("owner", "member")


class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool | None = None  # None: проверку не трогать, только запрет статей
    hold_new: StrictBool


class TrialIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on: StrictBool


class TaskIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=page_watch.MAX_URL)
    kind: str = Field(max_length=16)
    status: str | None = Field(default=None, max_length=16)


@router.get("")
def get_page_watch(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return page_watch.view(db, cur.client.id)


@router.put("/settings")
def put_settings(body: SettingsIn, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    try:
        page_watch.configure(db, cur.client.id, body.enabled, body.hold_new, cur.user.id)
    except page_watch.WatchError as e:
        return JSONResponse({"error": e.code}, status_code=e.status)
    return page_watch.view(db, cur.client.id)


@router.put("/trial")
def put_trial(body: TrialIn, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    try:
        page_watch.set_trial(db, cur.client.id, body.on, cur.user.id)
    except page_watch.WatchError as e:
        db.rollback()
        return JSONResponse({"error": e.code}, status_code=e.status)
    return page_watch.view(db, cur.client.id)


@router.post("/tasks")
def post_task(body: TaskIn, cur: Current = Depends(current), db: Session = Depends(get_db)):
    if cur.support is not None or cur.role not in EDITOR_ROLES:
        raise HTTPException(403, "forbidden")
    try:
        page_watch.decide(db, cur.client.id, body.url, body.kind, body.status, cur.user.id)
    except page_watch.WatchError as e:
        return JSONResponse({"error": e.code}, status_code=e.status)
    return page_watch.view(db, cur.client.id)
