"""Профиль Threads клиента в кабинете (Issue #1133, docs/THREADS.md): /api/connections/threads и возврат из Threads.

Клиент берется из сессии, менять доступ может только владелец. Подключение идет входом в Threads: POST /start дает
ссылку, согласие с анонсами подтверждено до нее, версия его текста лежит в подписанном state. Токена в ответах нет.
"""
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr
from sqlalchemy.orm import Session

from echo_api import auth_service as svc
from echo_api import crypto, service_hold, session_cookie, shown_version, threads_app
from echo_api import threads_access as threads
from echo_api import yandex_oauth as y
from echo_api.api_routes import Current, current, owner
from echo_api.auth_routes import _peek_ref, nonce_cookie, put_cookie
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.route_tools import reply
from echo_api.threads_api import ThreadsApi, authorize_url, get_threads_api

router = APIRouter()
BASE = "/api/connections/threads"
OAUTH_PATH = "/auth/threads"
NONCE_COOKIE = "echo_threads_nonce"
REF_PREFIX = "threads|"  # threads|<клиент>|<версия согласия>


def redirect_uri(settings: Settings) -> str:
    """Тот же адрес вписан в приложение Meta (админка показывает его рядом с полем)."""
    return settings.api_origin + threads_app.CALLBACK


def _error(code: str, status: int = 422) -> JSONResponse:
    return reply({"error": code}, status,
                 {"Retry-After": str(threads.CHECK_INTERVAL)} if code == "rate_limited" else None)


def _held(db: Session, client_id) -> JSONResponse | None:
    if not service_hold.is_held(db, client_id, service_hold.FULL):
        return None
    db.rollback()
    return _error("service_hold", 409)


class StartBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    consent: StrictBool
    consent_version: StrictStr = Field(max_length=32)


class AutopostBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


@router.get(BASE)
def get_access(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return reply(threads.view(db, threads.get(db, cur.client.id), cur.user, cur.client))


@router.post(BASE + "/start")
def start(body: StartBody, cur: Current = Depends(owner), db: Session = Depends(get_db),
          settings: Settings = Depends(get_settings)):
    """Ссылка на вход в Threads. Ответ: {url}."""
    if not threads.available(cur.user, cur.client):
        return _error("not_open", 403)
    if (held := _held(db, cur.client.id)) is not None:
        return held
    if not body.consent:
        return _error("consent_required")
    if body.consent_version != threads.CONSENT_VERSION:
        return _error("consent_outdated", 409)
    try:
        app = threads_app.load(db)
    except crypto.KeyUnavailable:
        raise
    except crypto.CryptoError:  # секрет не читается: команда вводит его в админке заново
        return _error("storage", 503)
    if app is None:
        return _error("not_configured", 503)
    try:
        state, nonce = y.make_state(y.state_key(), "%s%s|%s" % (REF_PREFIX, cur.client.id, body.consent_version),
                                    str(cur.session.id), svc.NoNonceStore())
    except y.OAuthError:
        return _error("oauth_failed", 503)
    response = reply({"url": authorize_url(app.app_id, redirect_uri(settings), state)})
    put_cookie(response, nonce_cookie(NONCE_COOKIE, str(cur.client.id)), nonce, settings, OAUTH_PATH, y.STATE_TTL)
    return response


@router.get(threads_app.CALLBACK)
def callback(request: Request, db: Session = Depends(get_db), settings: Settings = Depends(get_settings),
             api: ThreadsApi = Depends(get_threads_api)):
    ref = _peek_ref(request.query_params.get("state", "")) or ""
    name = nonce_cookie(NONCE_COOKIE, ref.removeprefix(REF_PREFIX).partition("|")[0])
    try:
        error = _finish(request, request.cookies.get(name, ""), db, settings, api)
    except threads.ConnectError as e:
        db.rollback()
        error = e.code
    except crypto.CryptoError:
        db.rollback()
        error = "storage"
    # сразу на строку Threads в «Подключениях»: итог покажет сама карточка (web/src/screens/ThreadsAccess.tsx)
    url = settings.app_origin + "/connect?" + urlencode({"threads": error or "ok"}) + "#threads"
    response = RedirectResponse(url, status_code=302)
    response.headers["Cache-Control"] = "no-store"
    response.delete_cookie(name, path=OAUTH_PATH)
    return response


def _finish(request: Request, nonce: str, db: Session, settings: Settings, api: ThreadsApi) -> str | None:
    """Причина отказа или None. Проект берем из state: тот, из которого человек нажал «Подключить»."""
    query = request.query_params
    if query.get("error") == "access_denied":
        return "denied"
    found = svc.user_for_session(db, session_cookie.token(request.scope, settings), settings)
    if found is None:
        return "session_expired"
    user, session, _ = found
    ref = _peek_ref(query.get("state", "")) or ""
    client_id, _, version = ref.removeprefix(REF_PREFIX).partition("|")
    membership = svc.client_for_user(db, user, client_id) if ref.startswith(REF_PREFIX) else None
    if membership is None or membership[1] != "owner":
        return "oauth_failed"
    client = membership[0]
    try:
        checked = y.check_state(y.state_key(), query.get("state", ""), nonce, str(session.id), svc.DbNonceStore(db))
    except y.OAuthError:
        return "oauth_failed"
    code = query.get("code", "").removesuffix("#_")  # Threads дописывает к адресу «#_», в код он не входит
    if checked != ref or query.get("error") or not code or len(code) > 2000:
        return "oauth_failed"
    if not threads.available(user, client):
        return "not_open"
    if service_hold.is_held(db, client.id, service_hold.FULL):
        return "service_hold"
    app = threads_app.load(db)
    if app is None:
        return "not_configured"
    threads.connect(db, api, app, client.id, user.id, code, redirect_uri(settings), version)
    return None


@router.put(BASE + "/autopost")
def set_autopost(body: AutopostBody, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Выключить можно и под остановкой."""
    if body.enabled and (held := _held(db, cur.client.id)) is not None:
        return held
    try:
        row = threads.set_autopost(db, cur.client.id, cur.user.id, body.enabled)
    except threads.ConnectError as e:
        return _error(e.code, e.status)
    return reply(threads.view(db, row, cur.user, cur.client))


@router.post(BASE + "/check")
def check(cur: Current = Depends(owner), db: Session = Depends(get_db), api: ThreadsApi = Depends(get_threads_api)):
    if (held := _held(db, cur.client.id)) is not None:
        return held
    try:
        row, transient = threads.recheck(db, api, cur.client.id, cur.user.id)
    except threads.ConnectError as e:
        return _error(e.code, e.status)
    return reply({**threads.view(db, row, cur.user, cur.client), **({"problem": transient} if transient else {})})


@router.delete(BASE)
def disconnect(cur: Current = Depends(owner), db: Session = Depends(get_db), expected: shown_version.Expected = None):
    """expected: версия подключения с экрана; оно уже другое: 409 connection_changed."""
    try:
        had = threads.revoke(db, cur.client.id, cur.user.id, expected=expected)
    except threads.ConnectError as e:  # owner_only: проект передали, пока запрос ждал
        return _error(e.code, e.status)
    if not had:
        return _error("not_connected", 409)
    return reply({"disconnected": True})
