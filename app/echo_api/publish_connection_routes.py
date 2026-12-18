"""Единый статус подключения автоматической публикации (экран «Статьи»): /api/publish-connection.

Клиент берется из сессии; статус видят все участники (и поддержка, только чтение), передачу и проверку делает владелец.
Ответы не кэшируются. Логика и коды: echo_api/publish_connection.py.
"""
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from echo_api import blog as blog_mod
from echo_api import publish_connection as pc
from echo_api import repo_access, wp_credentials
from echo_api.api_routes import Current, current, owner
from echo_api.database import get_db

router = APIRouter(prefix="/api/publish-connection")
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def _reply(body, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=NO_STORE)


class HandoffBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: str | None = None  # agent, developer, later или null (сбросить); проверяет set_handoff (422 bad_mode)


@router.get("")
def get_status(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return _reply(pc.status(db, cur.client.id))


@router.put("/handoff")
def put_handoff(body: HandoffBody, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    try:
        return _reply(pc.set_handoff(db, cur.client.id, cur.user.id, body.mode))
    except pc.PublishConnectionError as e:
        return _reply({"error": e.code}, e.status)


@router.post("/check")
def post_check(cur: Current = Depends(owner), db: Session = Depends(get_db),
               repo_checker: repo_access.Checker = Depends(repo_access.get_checker),
               wp_checker: wp_credentials.Checker = Depends(wp_credentials.get_checker),
               resolver=Depends(blog_mod.get_resolver)):
    """Проверить сохраненное подключение живьем и отдать статус; отдельная неудача проверки идет в check.error (200)."""
    return _reply(pc.check(db, cur.client.id, cur.user.id, repo_checker=repo_checker, wp_checker=wp_checker,
                           blog_resolver=resolver))
