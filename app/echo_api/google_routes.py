"""Подключение Google Search Console и GA4 клиента (Issue #332): начало, возврат от Google, поиск сайтов и ресурсов,
выбор, отключение. Порядок и защита как у подключения Яндекса (auth_routes._finish_connect, api_routes.discover):
state подписан, привязан к сессии и одноразовый, менять подключение может только владелец клиента.

Без GOOGLE_CLIENT_ID и GOOGLE_CLIENT_SECRET подключение выключено: /start отвечает 503 not_configured, а /api/me
сообщает google_available = false (кабинет не показывает кнопку как работающую). То же при недопустимой настройке
ECHO_GOOGLE_SCOPES (google_oauth.offered). Подробности: docs/oauth-google.md.
"""
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import auth_service as svc
from echo_api import connections, crypto
from echo_api import google_api as ga
from echo_api import google_oauth as g
from echo_api import yandex_oauth as y
from echo_api.api_routes import Current, _site, _site_view, owner
from echo_api.auth_routes import SESSION_COOKIE, _peek_ref, put_cookie
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.google_api import GoogleApi, get_google_api
from echo_api.google_oauth import GoogleGateway, get_google_gateway
from echo_api.models import Site, now
from echo_api.yandex_api import host_of

router = APIRouter()
NONCE_COOKIE = "echo_google_nonce"
OAUTH_PATH = "/auth/google"
PROVIDER = connections.GOOGLE


@router.post("/api/connections/google/start")
def start(cur: Current = Depends(owner)):
    """Ссылка на согласие Google (права только на чтение, набор по настройке ECHO_GOOGLE_SCOPES). Ответ: {url}."""
    if not g.configured():
        return JSONResponse({"error": "not_configured"}, status_code=503)
    try:
        url, nonce = g.start(y.state_key(), cur.client.id, str(cur.session.id), svc.NoNonceStore())
    except y.OAuthError:
        return JSONResponse({"error": "oauth_failed"}, status_code=503)
    response = JSONResponse({"url": url})
    put_cookie(response, NONCE_COOKIE, nonce, get_settings(), OAUTH_PATH, y.STATE_TTL)
    return response


def _back(settings: Settings, error: str | None = None) -> RedirectResponse:
    params = {"connect_error": error, "provider": "google"} if error else {"connected": "google"}
    response = RedirectResponse(settings.app_origin + "/?" + urlencode(params), status_code=302)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/auth/google/callback")
def callback(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    gateway: GoogleGateway = Depends(get_google_gateway),
):
    result = _finish(request, dict(request.query_params), request.cookies.get(NONCE_COOKIE, ""), db, settings, gateway)
    result.delete_cookie(NONCE_COOKIE, path=OAUTH_PATH)
    return result


def _peek_project(state: str):
    """id проекта из ref в state до проверки подписи: только чтобы выбрать проект; проверку делает check_state."""
    ref = _peek_ref(state)
    if ref is None or not ref.startswith(g.REF_PREFIX):
        return None
    return ref[len(g.REF_PREFIX):]


def _finish(request, query, nonce, db, settings, gateway) -> Response:
    if query.get("error") == "access_denied":
        return _back(settings, "denied")
    found = svc.user_for_session(db, request.cookies.get(SESSION_COOKIE), settings)
    if found is None:
        return _back(settings, "session_expired")
    user, sess, _ = found
    # проект (сайт) берем из ref подписанного state, как в подключении Яндекса: не «самый старый», а тот,
    # из которого человек нажал «Подключить». Подпись и совпадение ref проверяет check_state ниже.
    wanted = _peek_project(query.get("state", ""))
    membership = None if wanted is None else svc.client_for_user(db, user, wanted)
    if membership is None or membership[1] != "owner":
        return _back(settings, "oauth_failed")
    client = membership[0]
    try:
        ref = y.check_state(y.state_key(), query.get("state", ""), nonce, str(sess.id), svc.DbNonceStore(db))
        if query.get("error") or not query.get("code") or ref != g.client_ref(client.id):
            raise y.OAuthError("неверный ответ")
        # у клиента уже есть рабочее подключение: пустое согласие не отзываем у Google, иначе погаснет и прежний доступ
        existing = connections.get(db, client.id, provider=PROVIDER)
        keep = existing is not None and existing.status != "revoked" and existing.access_token_enc is not None
        tokens = gateway.exchange_code(query["code"], revoke_missing=not keep)
        # личность в Google не запрашиваем (google_oauth.py): provider_uid пустой
        connections.save_tokens(db, client.id, user.id, "", tokens, provider=PROVIDER)
    except y.ScopesMissing:
        return _back(settings, "scopes_missing")
    except crypto.CryptoError:
        db.rollback()
        return _back(settings, "storage")
    except y.OAuthError:
        return _back(settings, "oauth_failed")
    return _back(settings)


def _part(fn, token, convert):
    """Форма источника как SourceResult кабинета: ok, none (пусто), error; not_granted: клиент не дал это право."""
    try:
        items = [convert(x) for x in fn(token)]
    except ga.ApiError as e:
        return {"status": "error", "error": e.code, "items": []}
    return {"status": "ok" if items else "none", "items": items}


def _skipped(service):
    """Права на сервис нет. not_offered: настройка сервера его не предлагает (ECHO_GOOGLE_SCOPES), кабинет не зовет
    переподключаться; not_granted: предлагали, клиент не дал (Issue #354)."""
    offered = g.offered()
    # настройка недопустима (ошибка оператора): «не предлагается» не утверждаем, остается прежнее not_granted
    return {"status": "not_offered" if offered is not None and service not in offered else "not_granted", "items": []}


def _rejected(*parts):
    return any(p.get("error") == "token_rejected" for p in parts)


def _search(api, token, granted):
    gsc = _part(api.gsc_sites, token, dict) if g.GSC_SCOPE in granted else _skipped("gsc")
    ga4 = _part(api.ga4_properties, token, dict) if g.GA4_SCOPE in granted else _skipped("ga4")
    return gsc, ga4


@router.post("/api/connections/google/discover")
def discover(
    cur: Current = Depends(owner),
    db: Session = Depends(get_db),
    gateway: GoogleGateway = Depends(get_google_gateway),
    api: GoogleApi = Depends(get_google_api),
):
    """Сайты Search Console и ресурсы GA4 на доступе клиента, с отметкой подходящих к сайту клиента.
    Сбой одного сервиса не прячет другой; право, которое клиент не дал, отмечается not_granted, а сервис, который
    настройка сервера не предлагает, not_offered."""
    conn = connections.get(db, cur.client.id, provider=PROVIDER)
    if conn is None or conn.status == "revoked":
        return JSONResponse({"error": "not_connected"}, status_code=409)
    try:
        token, used = connections.access(db, conn, gateway)
    except connections.TemporaryError:
        return JSONResponse({"error": "google_unavailable"}, status_code=503)
    except crypto.KeyUnavailable:
        raise
    except (y.OAuthError, crypto.CryptoError):
        return JSONResponse({"error": "reconnect_needed"}, status_code=409)
    if not connections.allow_discover(db, cur.client.id, provider=PROVIDER):
        return JSONResponse(
            {"error": "rate_limited"}, status_code=429, headers={"Retry-After": str(connections.DISCOVER_INTERVAL)}
        )
    granted = set(conn.scopes.split())
    gsc, ga4 = _search(api, token, granted)
    if _rejected(gsc, ga4):
        # как у Яндекса (решение 45): одно обновление и повтор, только потом «нужно действие»
        try:
            token, used = connections.refresh(db, conn, gateway, lambda c, r=used: c.access_token_enc == r)
        except crypto.KeyUnavailable:
            raise
        except (connections.TemporaryError, y.OAuthError, crypto.CryptoError):
            token = None
        if token is not None:
            db.refresh(conn)
            granted = set(conn.scopes.split())  # обновление могло урезать права: снятое право не запрашиваем
            gsc, ga4 = _search(api, token, granted)
            if _rejected(gsc, ga4):
                connections.mark_needs_action(db, conn, "api_rejected", used=used)
    db.refresh(conn)
    if conn.status == "revoked":  # «Отключить» нажато, пока шел запрос: результат по отозванному токену не отдаем
        return JSONResponse({"error": "not_connected"}, status_code=409)
    site = _site(db, cur.client.id)
    wanted = host_of(site.url) if site else ""
    for s in gsc["items"]:
        s["suggested"] = s["verified"] and site is not None and ga.gsc_matches(s["site_url"], site.url)
        s["selected"] = site is not None and s["site_url"] == site.gsc_site_url
    for p in ga4["items"]:
        streams = p["streams"] or []
        p["suggested"] = bool(wanted) and any(host_of(st["uri"]) == wanted for st in streams if st["uri"])
        p["selected"] = site is not None and p["property_id"] == site.ga4_property_id
    return {"search_console": gsc, "analytics": ga4}


@router.delete("/api/connections/google")
def disconnect(
    cur: Current = Depends(owner),
    db: Session = Depends(get_db),
    gateway: GoogleGateway = Depends(get_google_gateway),
):
    """Стереть токены у нас и отозвать доступ у Google. google_revoked: false, если Google не подтвердил отзыв
    (сеть, доступ уже отозван): тогда кабинет советует проверить доступы в аккаунте Google."""
    conn = connections.get(db, cur.client.id, provider=PROVIDER)
    secret = None
    if conn is not None and conn.status != "revoked":
        blob, field = conn.refresh_token_enc, "refresh"
        if blob is None:
            blob, field = conn.access_token_enc, "access"
        if blob is not None:
            try:
                secret = crypto.decrypt(blob, conn.client_id, PROVIDER, field)
            except crypto.KeyUnavailable:
                raise  # без ключа не стираем: иначе отозвать доступ у Google потом будет нечем
            except crypto.CryptoError:
                secret = None  # нечитаемый токен: у нас все равно стираем
    db.rollback()
    connections.revoke(db, cur.client.id, provider=PROVIDER)
    revoked = bool(secret) and gateway.revoke(secret)
    return {"google_revoked": revoked}


class GoogleSiteBody(BaseModel):
    gsc_site_url: Annotated[StrictStr, Field(max_length=300)] | None = None
    ga4_property_id: Annotated[StrictStr, Field(max_length=20)] | None = None


@router.put("/api/site/google")
def put_site_google(body: GoogleSiteBody, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Выбрать сайт Search Console и ресурс GA4. Непереданное поле не меняется, пустая строка или null снимает выбор.
    Сайт Search Console должен относиться к сайту клиента (тот же домен; свойство домена покрывает поддомены)."""
    site = db.scalar(
        select(Site).where(Site.client_id == cur.client.id).with_for_update().execution_options(populate_existing=True)
    )
    if site is None:
        raise HTTPException(409, "no_site")
    fields = body.model_fields_set
    if "gsc_site_url" in fields:
        value = body.gsc_site_url or None
        if value is not None:
            if not ga.valid_site_url(value):
                raise HTTPException(422, "bad_gsc_site")
            if not ga.gsc_matches(value, site.url):
                raise HTTPException(422, "host_mismatch")
        site.gsc_site_url = value
    if "ga4_property_id" in fields:
        value = body.ga4_property_id or None
        if value is not None and not ga.valid_property(value):
            raise HTTPException(422, "bad_property")
        site.ga4_property_id = value
    site.updated_at = now()
    db.commit()
    return _site_view(site)
