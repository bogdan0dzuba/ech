"""Режим «поддержка» (Issue #90): вход админа в кабинет клиента на просмотр и выход. Правила: docs/ADMIN.md 3а.

Маршруты вне /api/admin: в режиме поддержки админские маршруты закрыты (support_mode), а выход нужен именно тогда.
Вход требует раздел «Клиенты»; сессия 30 минут, только чтение, каждый запрос в журнале платформы."""
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, StrictStr
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import access
from echo_api import support as sup
from echo_api.admin_routes import Admin, admin_any_mode, fresh_until
from echo_api.auth_routes import put_cookie
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.models import Client

router = APIRouter(prefix="/api/support")


def _admin(request: Request, response: Response, db: Session = Depends(get_db),
           settings: Settings = Depends(get_settings)) -> Admin:
    return admin_any_mode(request, response, db, settings)


class StartIn(BaseModel):
    client_id: StrictStr
    reason: StrictStr


@router.post("/start")
def start(body: StartIn, request: Request, response: Response, admin: Admin = Depends(_admin),
          db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    if fresh_until(admin.session) is None:
        raise HTTPException(403, "reauth_required")  # вход в режим поддержки только после свежего входа (ADMIN.md 3а)
    reason = sup.clean_reason(body.reason)
    if admin.user.platform_role != "super_admin" and "clients" not in access.sections_of(db, admin.user):
        raise HTTPException(403, "section_closed")
    try:
        cid = uuid.UUID(body.client_id)
    except ValueError:
        raise HTTPException(404, "not_found") from None
    client = db.get(Client, cid)
    if client is None:
        raise HTTPException(404, "not_found")
    try:
        raw = sup.start_session(db, admin.user, client, reason)
        db.commit()
    except IntegrityError:  # параллельный вход того же админа: индекс допускает одну сессию
        db.rollback()
        raise HTTPException(409, "support_busy") from None
    put_cookie(response, sup.COOKIE, raw, settings, "/", int(sup.TTL.total_seconds()))
    return {"client": {"id": str(client.id), "name": client.name},
            "expires_in": int(sup.TTL.total_seconds())}


@router.post("/end")
def end(request: Request, response: Response, admin: Admin = Depends(_admin), db: Session = Depends(get_db)):
    sess = sup.active(db, request, admin.user)
    response.delete_cookie(sup.COOKIE, path="/")
    if sess is None:
        return {"ended": False}
    sup.end_session(db, sess, admin.user)
    db.commit()
    return {"ended": True}
