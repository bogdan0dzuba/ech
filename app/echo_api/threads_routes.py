"""OAuth Threads для владельца проекта."""
import logging
import uuid

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from echo_api import auth_service as auth
from echo_api import mfa
from echo_api import threads_connection as tc
from echo_api import threads_oauth as oauth
from echo_api import yandex_oauth as shared
from echo_api.api_routes import Current, owner
from echo_api.auth_routes import SESSION_COOKIE, _peek_ref, put_cookie
from echo_api.config import Settings, get_settings
from echo_api.database import get_db

router = APIRouter(prefix="/api/connections/threads")
COOKIE = "echo_threads_nonce"
CALLBACK = "/api/connections/threads/callback"
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
log = logging.getLogger("echo_api.threads")


@router.get("")
def status(cur: Current = Depends(owner), db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    return JSONResponse(tc.view(db, cur.client.id, tc.configuration(settings) is not None), headers=HEADERS)


@router.post("/start")
def start(cur: Current = Depends(owner), db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    config = tc.configuration(settings)
    if config is None:
        return JSONResponse({"error": "not_configured"}, status_code=503, headers=HEADERS)
    app_id, _, uri = config
    url, nonce = oauth.start_flow(
        app_id, uri, cur.client.id, str(cur.session.id), shared.state_key(), auth.DbNonceStore(db)
    )
    response = JSONResponse({"url": url}, headers=HEADERS)
    put_cookie(response, COOKIE, nonce, settings, CALLBACK, shared.STATE_TTL)
    return response


def _finish(request, db, settings):
    found = auth.user_for_session(db, request.cookies.get(SESSION_COOKIE), settings)
    if found is None:
        return False
    user, session, _ = found
    mfa.check_session(db, user, session)
    ref = _peek_ref(request.query_params.get("state", ""))
    if not ref or not ref.startswith("threads|"):
        return False
    try:
        project = uuid.UUID(ref.split("|", 1)[1])
    except ValueError:
        return False
    member = auth.client_for_user(db, user, project)
    if member is None or member[1] != "owner":
        return False
    config = tc.configuration(settings)
    if config is None:
        return False
    app_id, secret, uri = config
    code = oauth.finish_flow(request.query_params, request.cookies.get(COOKIE, ""), project, str(session.id),
                             shared.state_key(), auth.DbNonceStore(db))
    short, uid = oauth.exchange_code(app_id, secret, uri, code)
    token, ttl = tc.long_token(short, secret)
    tc.verify_token(token, app_id, secret, uid)
    tc.save(db, project, user.id, uid, token, ttl)
    return True


@router.get("/callback")
def callback(request: Request, db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    try:
        ok = _finish(request, db, settings)
    except Exception as exc:  # noqa: BLE001 - сообщения исключений могут содержать секреты
        db.rollback()
        log.warning("сбой подключения Threads: %s", type(exc).__name__)
        ok = False
    response = RedirectResponse(settings.app_origin + "/settings?threads=" + ("connected" if ok else "error"),
                                status_code=303, headers=HEADERS)
    if ok:
        response.delete_cookie(COOKIE, path=CALLBACK)
    return response


@router.delete("")
def disconnect(cur: Current = Depends(owner), db: Session = Depends(get_db)):
    tc.disconnect(db, cur.client.id, cur.user.id)
    return Response(status_code=204, headers=HEADERS)
