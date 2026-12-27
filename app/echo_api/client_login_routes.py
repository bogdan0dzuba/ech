"""Вход клиента в кабинет, который завел сотрудник (Issue #1671): пригласить и закрыть. Правила в client_seat.

Повторить письмо и отменить приглашение: общие маршруты приглашений (client_invite_routes).
"""
import uuid

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from sqlalchemy.orm import Session

from echo_api import client_invite_mail, client_seat
from echo_api import client_invites as ci
from echo_api.admin_routes import Admin, require_section
from echo_api.client_invite_routes import send
from echo_api.clients_routes import _client
from echo_api.config import Settings, get_settings
from echo_api.database import get_db

router = APIRouter(prefix="/api/admin/clients/{client_id}/login")
require_clients = require_section("clients")


class LoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: StrictStr = Field(max_length=320)


@router.post("", status_code=201)
def open_login(client_id: str, body: LoginIn, response: Response, admin: Admin = Depends(require_clients),
               db: Session = Depends(get_db), settings: Settings = Depends(get_settings),
               sender=Depends(client_invite_mail.get_mailer)):
    """Открыть клиенту кабинет: новому адресу уходит приглашение, готовый аккаунт получает сайт сразу. Ответ: вход
    клиента, как в карточке."""
    cid = _client(db, client_id).id
    try:
        grant = client_seat.invite(db, admin.user, cid, body.email, closed=ci.closed_for(db, admin.user, settings))
    except ci.InviteError as e:
        db.rollback()
        response.status_code = e.status
        return {"error": e.code}
    if grant is None:
        db.commit()
    else:
        send(db, grant, settings, sender)
    return client_seat.state(db, _client(db, client_id), admin.user, settings)


@router.delete("/{user_id}")
def close_login(client_id: str, user_id: uuid.UUID, admin: Admin = Depends(require_clients),
                db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    """Закрыть вход человеку, которого видит сотрудник. Приглашенного вместо него этим не задеть."""
    cid = _client(db, client_id).id
    if not client_seat.close(db, admin.user, cid, user_id):
        db.rollback()
        raise HTTPException(404, "not_found")
    db.commit()
    return client_seat.state(db, _client(db, client_id), admin.user, settings)
