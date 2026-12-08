"""Маршруты входа через Яндекс ID. Это переходы браузера: ошибки возвращаются редиректом с ?auth_error=<код>."""
import secrets
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, StrictBool
from sqlalchemy.orm import Session

from echo_api import auth_service as svc
from echo_api import yandex_oauth as y
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.gateway import YandexGateway, get_gateway

router = APIRouter()
SESSION_COOKIE = "echo_session"
FLOW_COOKIE = "echo_oauth_flow"
NONCE_COOKIE = "echo_oauth_nonce"
OAUTH_PATH = "/auth/yandex"


def client_ref(settings: Settings) -> str:
    return "login|" + settings.consent_version


def _back(settings: Settings, error: str | None = None) -> RedirectResponse:
    url = settings.app_origin + "/"
    if error:
        url += "?" + urlencode({"auth_error": error})
    response = RedirectResponse(url, status_code=302)
    response.headers["Cache-Control"] = "no-store"
    return response


def _clear_flow(response: Response):
    response.delete_cookie(FLOW_COOKIE, path=OAUTH_PATH)
    response.delete_cookie(NONCE_COOKIE, path=OAUTH_PATH)


def put_cookie(response: Response, name, value, settings: Settings, path="/", max_age=None):
    response.set_cookie(
        name, value, max_age=max_age, path=path, httponly=True, secure=settings.cookie_secure, samesite="lax"
    )


class StartBody(BaseModel):
    consent: StrictBool = False


@router.post("/auth/yandex/start")
def start(body: StartBody, db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    """Кабинет вызывает после галочки согласия (fetch с credentials, Origin проверяется) и переходит по `url`."""
    if body.consent is not True:
        return JSONResponse({"error": "consent_required"}, status_code=400)
    flow_id = secrets.token_urlsafe(24)
    try:
        url, nonce = y.start(
            y.state_key(), client_ref(settings), flow_id, svc.DbNonceStore(db), scopes=y.LOGIN_SCOPES
        )
    except svc.AuthError as e:
        return JSONResponse({"error": e.code}, status_code=503)
    except y.OAuthError:
        return JSONResponse({"error": "oauth_failed"}, status_code=503)  # ключи приложения не заданы
    response = JSONResponse({"url": url})
    put_cookie(response, FLOW_COOKIE, flow_id, settings, OAUTH_PATH, y.STATE_TTL)
    put_cookie(response, NONCE_COOKIE, nonce, settings, OAUTH_PATH, y.STATE_TTL)
    return response


@router.get("/auth/yandex/callback")
def callback(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    gateway: YandexGateway = Depends(get_gateway),
):
    query = dict(request.query_params)
    flow_id = request.cookies.get(FLOW_COOKIE, "")
    nonce = request.cookies.get(NONCE_COOKIE, "")
    result = _finish(query, flow_id, nonce, db, settings, gateway)
    _clear_flow(result)
    return result


def _finish(query, flow_id, nonce, db, settings, gateway) -> Response:
    if query.get("error") == "access_denied":
        return _back(settings, "denied")
    try:
        # проверка state, одноразовости и потока; код меняется на токены только после нее
        ref = y.check_state(y.state_key(), query.get("state", ""), nonce, flow_id, svc.DbNonceStore(db))
        if query.get("error") or not query.get("code"):
            raise y.OAuthError("нет кода")
        if ref != client_ref(settings):
            raise y.OAuthError("версия согласия изменилась")
        tokens = gateway.exchange_code(query["code"])
        info = gateway.user_info(tokens.access_token)
        user = svc.sign_in(db, info, settings)
    except svc.AuthError as e:
        return _back(settings, e.code)
    except y.OAuthError:
        return _back(settings, "oauth_failed")
    raw = svc.create_session(db, user, settings)
    response = _back(settings)
    put_cookie(response, SESSION_COOKIE, raw, settings, "/", settings.session_days * 86400)
    return response


@router.post("/auth/logout", status_code=204)
def logout(request: Request, db: Session = Depends(get_db)):
    svc.end_session(db, request.cookies.get(SESSION_COOKIE))
    response = Response(status_code=204)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response

