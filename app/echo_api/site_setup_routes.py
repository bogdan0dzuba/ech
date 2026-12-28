"""Настройка сайта под ключ (Issue #1207): /api/site/setup.

GET видят участники клиента и админ в режиме «поддержка» (только чтение). Запуск, остановка и отмена только у владельца.
Адреса, номера счетчиков и коды из запроса не принимаются: сайт и счетчик берутся из базы. Запрос несет список действий,
на которые владелец согласился, версию показанного ему текста и номер нашего запроса на GitHub, который он закрыл сам.
Архив плагина открыт без входа (его ставит тот, кто ведет сайт), данных клиентов в нем нет."""
from fastapi import APIRouter, Depends, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from echo_api import google_site
from echo_api import site_setup as ss
from echo_api.api_routes import Current, current, owner
from echo_api.database import get_db

router = APIRouter()


class StartBody(BaseModel):
    model_config = {"extra": "forbid"}
    version: str = Field(max_length=20)
    actions: list[str] = Field(max_length=len(ss.CONSENT))


class CheckBody(BaseModel):
    model_config = {"extra": "forbid"}
    closed: int | None = Field(default=None, ge=1, le=2**31)  # номер нашего запроса, который человек закрыл сам


def _view(db: Session, client_id) -> dict:
    """Состояние настройки и код подтверждения Google (`google_site`), если его вставляет человек: задание с кодом
    одно, на сайт дважды не заходят. На WordPress код ставит плагин, как и на странице клиента (`access_site`)."""
    out = ss.view(db, client_id)
    if "values" in out:
        found = google_site.view(db, client_id)
        by_hand = found["need"] == "install_code" and found["channel"] != "wordpress"
        out["values"]["google_tag"] = found["tag"] if by_hand else None
    return out


def _error(e: ss.Refused) -> JSONResponse:
    headers = {"Retry-After": str(e.retry_after)} if e.retry_after else None
    return JSONResponse({"error": e.code}, status_code=e.status, headers=headers)


@router.get("/api/site/setup")
def get_setup(cur: Current = Depends(current), db: Session = Depends(get_db)):
    out = _view(db, cur.client.id)
    if cur.outsider and "values" in out:  # код подтверждения сайта поддержке не показываем, как в /connections
        out["values"].update(verification_code=None, verification_tag=None, google_tag=None)
        out["needs"] = [{k: v for k, v in n.items() if k != "account"} for n in out["needs"]]  # логин клиента тоже
    return out


@router.post("/api/site/setup")
def post_start(body: StartBody, cur: Current = Depends(owner), db: Session = Depends(get_db),
               runner=Depends(ss.get_runner), deps=Depends(ss.get_deps)):
    """Согласие владельца на показанный список и запуск. 202: проход идет в фоне, итог в GET."""
    try:
        ss.start(db, cur.client.id, user_id=cur.user.id, actions=body.actions, version=body.version)
    except ss.Refused as e:
        return _error(e)
    ss.submit(cur.client.id, runner, deps)
    return JSONResponse(_view(db, cur.client.id), status_code=202)


@router.post("/api/site/setup/check")
def post_check(body: CheckBody | None = None, cur: Current = Depends(owner), db: Session = Depends(get_db),
               runner=Depends(ss.get_runner), deps=Depends(ss.get_deps)):
    try:
        going = ss.check_now(db, cur.client.id, closed=body.closed if body else None)
    except ss.Refused as e:
        return _error(e)
    if not going:
        return _view(db, cur.client.id)
    ss.submit(cur.client.id, runner, deps)
    return JSONResponse(_view(db, cur.client.id), status_code=202)


@router.delete("/api/site/setup")
def delete_setup(cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Остановить и отозвать согласие. Сделанное на сайте остается, его отменяют отдельной кнопкой."""
    ss.stop(db, cur.client.id, user_id=cur.user.id)
    return _view(db, cur.client.id)


@router.post("/api/site/setup/ops/{op_id}/undo")
def post_undo(op_id: str, cur: Current = Depends(owner), db: Session = Depends(get_db), runner=Depends(ss.get_runner),
              deps=Depends(ss.get_deps)):
    try:
        ss.undo(db, cur.client.id, op_id, user_id=cur.user.id, runner=runner, deps=deps)
    except ss.Refused as e:
        return _error(e)
    return JSONResponse(_view(db, cur.client.id), status_code=202)


@router.get("/api/public/echo-ai-connect.zip")
def get_plugin():
    return Response(ss.plugin_zip(), media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="echo-ai-connect.zip"'})
