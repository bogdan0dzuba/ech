"""Клиентский API кабинета (/api/*). Клиент берется из членства пользователя в сессии, не из запроса."""
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from echo_api import auth_service as svc
from echo_api.auth_routes import SESSION_COOKIE, put_cookie
from echo_api.config import Settings, get_settings
from echo_api.database import get_db

router = APIRouter(prefix="/api")


class Current:
    def __init__(self, user, session, client, role):
        self.user, self.session, self.client, self.role = user, session, client, role


def current(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Current:
    raw = request.cookies.get(SESSION_COOKIE)
    found = svc.user_for_session(db, raw, settings)
    if found is None:
        raise HTTPException(401, "unauthorized")
    user, sess, touched = found
    if touched:  # срок в базе продлен: браузеру выдаем cookie на новый срок
        put_cookie(response, SESSION_COOKIE, raw, settings, "/", settings.session_days * 86400)
    membership = svc.client_for_user(db, user)
    if membership is None:
        raise HTTPException(403, "no_client")
    return Current(user, sess, membership[0], membership[1])


@router.get("/me")
def me(cur: Current = Depends(current)):
    return {
        "user": {
            "id": str(cur.user.id),
            "display_name": cur.user.display_name,
            "yandex_login": cur.user.yandex_login,
            "platform_role": cur.user.platform_role,
        },
        "client": {"id": str(cur.client.id), "name": cur.client.name, "slug": cur.client.slug, "role": cur.role},
        "connections": [],  # PR 2: статусы подключений
    }
