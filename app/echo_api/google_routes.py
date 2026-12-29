"""Подключение Google Search Console и GA4 клиента (Issue #332): начало, возврат от Google, поиск сайтов и ресурсов,
выбор, отключение. Порядок и защита как у подключения Яндекса (auth_routes._finish_connect, api_routes.discover):
state подписан, привязан к сессии и одноразовый, менять подключение может только владелец клиента.

Без GOOGLE_CLIENT_ID и GOOGLE_CLIENT_SECRET подключение выключено: /start отвечает 503 not_configured, а /api/me
сообщает google_available = false (кабинет не показывает кнопку как работающую). То же при недопустимой настройке
ECHO_GOOGLE_SCOPES (google_oauth.offered). Подробности: docs/oauth-google.md.
"""
import logging
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field, StrictBool, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import auth_service as svc
from echo_api import (
    connections,
    crypto,
    first_collect,
    google_site,
    page_watch_gate,
    resource_match,
    session_cookie,
    shown_version,
    site_check,
    site_setup,
)
from echo_api import google_api as ga
from echo_api import google_oauth as g
from echo_api import yandex_oauth as y
from echo_api.access_providers import choose_google, exclusive_ga4, restrict_discovery
from echo_api.api_routes import Current, SiteExpected, _site, _site_view, current, owner, still_owner
from echo_api.auth_routes import _peek_ref, nonce_cookie, put_cookie
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.db_locks import client_first
from echo_api.google_api import GoogleApi, get_google_api
from echo_api.google_oauth import GoogleGateway, get_google_gateway
from echo_api.models import AppUser, AuditLog, Site, now
from echo_api.yandex_api import host_of

log = logging.getLogger("echo_api.google")
router = APIRouter()
NONCE_COOKIE = "echo_google_nonce"
OAUTH_PATH = "/auth/google"
PROVIDER = connections.GOOGLE


class GoogleStartBody(BaseModel):
    # клиент явно согласился подключить GA4 (кабинет показал, зачем он и почему подходит не всем; решение 802)
    ga4: StrictBool = False
    # у кнопки было сказано, что сайт добавим сами; вкладка с прежними словами поля не шлет, и лишних прав не просим
    add: StrictBool = False


@router.post("/api/connections/google/start")
def start(body: GoogleStartBody | None = None, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Ссылка на согласие Google. Ответ: {url}. Права только на чтение, а с add, если сайт не выбран в Search Console
    (google_site.wanted), еще и на подтверждение и добавление сайта в Search Console (Issue #357).

    Просим все предлагаемые права чтения сразу: Search Console и GA4 (решение владельца 19.12: при подключении
    берем все, что нужно для работы; заменяет условие решения 802 «GA4 только с отдельного согласия»). Тело
    {"ga4": ...} принимается для совместимости и не меняет набор. Чтение уже установленного GA4 не ставит счетчик на
    сайт клиента: новый ресурс мы не создаем и не предлагаем (решение 802 в этой части остается)."""
    if not g.configured():
        return JSONResponse({"error": "not_configured"}, status_code=503)
    if not g.requested_for(True):
        return JSONResponse({"error": "not_configured"}, status_code=503)
    try:
        url, nonce = g.start(y.state_key(), cur.client.id, str(cur.session.id), svc.NoNonceStore(), ga4=True,
                             add=body is not None and body.add and google_site.wanted(db, cur.client.id))
    except y.OAuthError:
        return JSONResponse({"error": "oauth_failed"}, status_code=503)
    response = JSONResponse({"url": url})
    put_cookie(response, nonce_cookie(NONCE_COOKIE, str(cur.client.id)), nonce, get_settings(), OAUTH_PATH, y.STATE_TTL)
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
    api: GoogleApi = Depends(get_google_api),
    collector=Depends(first_collect.get_runner),
    collect_deps=Depends(first_collect.get_deps),
    prober: site_check.Prober = Depends(site_check.get_prober),
    add_runner=Depends(site_setup.get_runner),
    add_deps=Depends(google_site.get_deps),
):
    if request.query_params.get("state", "").startswith("access_"):
        from echo_api import access_routes

        return access_routes.callback(
            request, db, "google", gateway, api, collector, collect_deps, prober=prober,
            added=lambda cid, uid: google_site.after_connect(db, cid, uid, add_runner, add_deps))
    name = nonce_cookie(NONCE_COOKIE, _peek_project(request.query_params.get("state", "")))
    result = _finish(request, dict(request.query_params), request.cookies.get(name, ""), db, settings, gateway,
                     api, prober, lambda cid: first_collect.safely(cid, first_collect.GOOGLE, collector, collect_deps),
                     lambda cid, uid: google_site.after_connect(db, cid, uid, add_runner, add_deps))
    result.delete_cookie(name, path=OAUTH_PATH)
    return result


def _peek_project(state: str):
    """id проекта из ref в state до проверки подписи: только чтобы выбрать проект; проверку делает check_state."""
    ref = _peek_ref(state)
    if ref is None or not ref.startswith(g.REF_PREFIX):
        return None
    return ref[len(g.REF_PREFIX):]


def _finish(request, query, nonce, db, settings, gateway, api, prober, connected=None,
            added=None) -> Response:
    """api, prober: после сохранения выбираем подходящее сайту сами (choose_google).
    added(client_id, user_id): сайта в аккаунте нет, добавляем его сами (google_site).
    connected(client_id): после сохранения токенов (первый сбор того, что уже выбрано, first_collect)."""
    if query.get("error") == "access_denied":
        return _back(settings, "denied")
    found = svc.user_for_session(db, session_cookie.token(request.scope, settings), settings)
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
        # и не отзываем, если этим аккаунтом Google может быть подключен другой проект: погас бы он
        shared = keep or connections.google_shared(db, client.id)
        tokens = gateway.exchange_code(query["code"], revoke_missing=not shared)
        if (g.add_enabled() and keep and existing is not None and existing.status == "active"
                and g.GSC_SCOPE in g.granted_set(existing.scopes)
                and g.GSC_SCOPE not in g.granted_set(tokens.scope) and "gsc" in g.offered()):
            # чтение и добавление сайта у Google одна отметка: сняв ее, человек потерял бы и числа
            db.rollback()
            return _back(settings, "gsc_unticked")
        if not svc.lock_owner(db, user.id, client.id):  # проект передали, пока отвечал Google
            db.rollback()
            return _back(settings, "oauth_failed")
        # личность в Google не запрашиваем (google_oauth.py): provider_uid пустой
        conn = connections.save_tokens(db, client.id, user.id, "", tokens, provider=PROVIDER,
                                       started=y.started_at(query["state"]))
    except connections.Superseded:
        return _back(settings, "superseded")
    except y.ScopesMissing:
        return _back(settings, "scopes_missing")
    except crypto.CryptoError:
        db.rollback()
        return _back(settings, "storage")
    except y.OAuthError:
        return _back(settings, "oauth_failed")
    client_id, user_id, used = client.id, user.id, conn.access_token_enc
    if conn.status == "active":
        try:
            choose_google(db, client_id, user_id, tokens, api, used, prober)
        except Exception as e:  # noqa: BLE001 - доступ уже сохранен, не выбралось: человек выберет сам
            db.rollback()
            log.warning("google: выбор после подключения не сделан (%s)", type(e).__name__)
    if connected is not None:
        connected(client_id)
    if added is not None:
        added(client_id, user_id)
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
    url = site.url if site else None
    others = resource_match.other_projects(db, cur.user, cur.client.id)
    probe_ids = resource_match.probe_ga4_ids(db, cur.client.id, url)
    running = resource_match.probe_ga4_ids(db, cur.client.id, url, running=True)
    for s in gsc["items"]:
        s["suggested"] = s["verified"] and site is not None and ga.gsc_matches(s["site_url"], site.url)
        s["fits"] = resource_match.gsc_fits(s, url)
        s["part"] = ga.gsc_part(s["site_url"])  # только раздел сайта: сами не предлагаем, человеку говорим
        s["selected"] = site is not None and s["site_url"] == site.gsc_site_url
    for p in ga4["items"]:
        streams = p["streams"] or []
        p["suggested"] = bool(wanted) and any(host_of(st["uri"]) == wanted for st in streams if st["uri"])
        # fits: единое правило resource_match; null у ресурса, чьи потоки не читались (нет данных, не «не подходит»)
        p["fits"] = resource_match.ga4_fits(p, url, probe_ids)
        # на сайте работает код этого ресурса; null: работающего кода GA4 не видно или потоки не читались
        p["on_site"] = (any(st["measurement_id"] in running for st in streams)
                        if running and p["streams"] is not None else None)
        # занят, если подходит сайту того проекта; потоки не читались: решит сохранение, оно читает их точечно (№815)
        p["in_other_project"] = None if p["fits"] is None else resource_match.ga4_holder(db, others, p)
        p["selected"] = site is not None and p["property_id"] == site.ga4_property_id
    restrict_discovery(conn, url, gsc=gsc, ga4=ga4)
    return {"search_console": gsc, "analytics": ga4}


def _verify_property(db, cur, gateway, api, property_id, url):
    """Ресурс GA4 подходит к сайту url, иначе HTTPException. Ресурсы берутся с токена Google клиента (как в discover).
    409 not_connected: Google не подключен; 409 ga4_not_granted: клиент не дал право на GA4 (постоянная причина, нужно
    выдать доступ заново); 409 resource_unverifiable: данных нет по временной причине (Google недоступен, токен
    отвергнут, потоки не прочитались): нет данных не равно «не подходит», сохраненное значение не трогается;
    422 resource_mismatch: ресурса нет у клиента или его потоки другого сайта.
    Ресурс вне списка (список обрезан MAX_ITEMS) или с непрочитанными потоками (после MAX_STREAM_LOOKUPS, медленный
    Google) проверяется точечным чтением его потоков (api.ga4_property, Issue #494); discover его не делает.
    Возвращает ресурс с потоками (из списка или точечного запроса): по нему сверяется занятость другим проектом."""
    conn = connections.get(db, cur.client.id, provider=PROVIDER)
    if conn is None or conn.status == "revoked":
        raise HTTPException(409, "not_connected")
    if g.GA4_SCOPE not in set(conn.scopes.split()):
        raise HTTPException(409, "ga4_not_granted")
    try:
        token, _ = connections.access(db, conn, gateway)
        items = api.ga4_properties(token)
    except crypto.KeyUnavailable:
        raise
    except ga.ApiError as e:
        # scope_missing: Google сам говорит «права Analytics нет» (постоянная причина, как нет права в выданных)
        raise HTTPException(409, "ga4_not_granted" if e.code == "scope_missing" else "resource_unverifiable") from None
    except (connections.TemporaryError, y.OAuthError, crypto.CryptoError):
        raise HTTPException(409, "resource_unverifiable") from None
    found = next((p for p in items if p["property_id"] == property_id), None)
    # список обрезан пределом: ресурс мог остаться за ним, это «нет данных», а не «чужой»
    if found is None and len(items) < ga.MAX_ITEMS:
        raise HTTPException(422, "resource_mismatch")
    in_list = found is not None
    probe_ids = resource_match.probe_ga4_ids(db, cur.client.id, url)
    fits = resource_match.ga4_fits(found, url, probe_ids) if in_list else None
    if fits is None:
        try:
            found = api.ga4_property(token, property_id)
        except ga.ApiError as e:
            # Формат ответов Admin API для чужого и несуществующего ресурса живьем не проверен (Issue #494).
            # scope_missing: права Analytics нет, постоянная причина. 403 (forbidden) и 404 (not_found) значат
            # «ресурса нет у клиента» ТОЛЬКО для ресурса вне списка (список клиента его не содержит и обрезан):
            # ресурс, найденный в списке клиента, с отказом на потоки это «нет данных». Прочее (сеть, 5xx, лимит и
            # квота, токен, приложение): нет данных.
            if e.code == "scope_missing":
                raise HTTPException(409, "ga4_not_granted") from None
            if e.code in ("forbidden", "not_found") and not in_list:
                raise HTTPException(422, "resource_mismatch") from None
            raise HTTPException(409, "resource_unverifiable") from None
        fits = resource_match.ga4_fits(found, url, probe_ids)
    if fits is None:
        raise HTTPException(409, "resource_unverifiable")
    if conn.delegated_domain and (conn.delegated_domain != host_of(url)
                                  or not exclusive_ga4(found, conn.delegated_domain)):
        raise HTTPException(422, "resource_mismatch")
    if not fits:
        raise HTTPException(422, "resource_mismatch")
    return found


@router.delete("/api/connections/google")
def disconnect(
    cur: Current = Depends(owner),
    db: Session = Depends(get_db),
    gateway: GoogleGateway = Depends(get_google_gateway),
    expected: shown_version.Expected = None,
):
    """Стереть токены у нас и отозвать доступ у Google. google_revoked: false, если Google не подтвердил отзыв
    (сеть, доступ уже отозван): тогда кабинет советует проверить доступы в аккаунте Google. Доступ
    по ссылке: у Google одно разрешение на аккаунт, а на нем могут быть подключены и другие сайты, поэтому стираем
    только у себя, разрешение в аккаунте Google убирает тот, кто его дал. По той же причине не отзываем и обычный
    доступ, если им может пользоваться другой проект (connections.google_shared): тогда в ответе google_shared: true.
    expected: версия подключения с экрана, оно уже другое: 409 connection_changed, у Google ничего не отзываем.
    Проект передали другому, пока запрос ждал: 403 owner_only."""
    still_owner(db, cur)
    # токен читаем под той же блокировкой, что и стираем: отзываем у Google ровно тот доступ, который отключили
    conn = connections.get(db, cur.client.id, lock=True, provider=PROVIDER)
    shown_version.check(db, conn, expected)
    secret, by_link = None, conn is not None and conn.status != "revoked" and bool(conn.delegated_domain)
    if conn is not None and conn.status != "revoked" and not by_link:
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
    # и при повторе после обрыва связи: иначе кабинет посоветовал бы убрать разрешение, нужное другому проекту этого
    # человека (дубль сайта под другим входом при повторе не узнать: выбор и числа уже стерты)
    shared = not by_link and connections.google_shared(db, cur.client.id)
    connections.revoke(db, cur.client.id, provider=PROVIDER)
    if shared:
        return {"google_revoked": False, "google_shared": True}
    revoked = bool(secret) and gateway.revoke(secret)
    return {"google_revoked": revoked}


def _refused(e: google_site.Refused) -> JSONResponse:
    headers = {"Retry-After": str(e.retry_after)} if e.retry_after else None
    return JSONResponse({"error": e.code}, status_code=e.status, headers=headers)


@router.get("/api/site/google/add")
def get_add(cur: Current = Depends(current), db: Session = Depends(get_db)):
    """Ход добавления сайта в Search Console. Код подтверждения поддержке не показываем, как в /api/site/setup."""
    out = google_site.view(db, cur.client.id)
    return {**out, "tag": None} if cur.outsider else out


@router.post("/api/site/google/add")
def post_add(cur: Current = Depends(owner), db: Session = Depends(get_db), runner=Depends(site_setup.get_runner),
             deps=Depends(google_site.get_deps)):
    """Проверить сейчас или начать заново. 202: проход идет в фоне, итог в GET."""
    try:
        google_site.check_now(db, cur.client.id, cur.user.id)
    except google_site.Refused as e:
        return _refused(e)
    google_site.submit(cur.client.id, runner, deps)
    return JSONResponse(google_site.view(db, cur.client.id), status_code=202)


class GoogleAccountBody(BaseModel):
    version: Annotated[StrictStr, Field(min_length=1, max_length=64)]  # какое подключение было на экране


@router.post("/api/site/google/add/account")
def post_add_account(body: GoogleAccountBody, cur: Current = Depends(owner), db: Session = Depends(get_db),
                     runner=Depends(site_setup.get_runner), deps=Depends(google_site.get_deps)):
    """Доступ по ссылке: сотрудник подтвердил, что аккаунт Google дал клиент."""
    try:
        google_site.confirm_account(db, cur.client.id, cur.user.id, body.version)
    except google_site.Refused as e:
        return _refused(e)
    google_site.submit(cur.client.id, runner, deps)
    return JSONResponse(google_site.view(db, cur.client.id), status_code=202)


class GoogleSiteBody(BaseModel):
    gsc_site_url: Annotated[StrictStr, Field(max_length=300)] | None = None
    ga4_property_id: Annotated[StrictStr, Field(max_length=20)] | None = None
    # принимается для совместимости; с решения владельца 19.12 выбор уже установленного ресурса GA4 согласия не требует
    ga4_consent: StrictBool = False
    expected: SiteExpected | None = None  # что показывал экран: сайт и выбор, который меняют


def _check_delegated_gsc(db, client_id, value, site_url):
    """Доступ по ссылке дан для одного домена: свойство родительского домена показало бы и чужие поддомены."""
    conn = connections.get(db, client_id, provider=PROVIDER)
    if conn is not None and conn.status != "revoked" and conn.delegated_domain and (
            conn.delegated_domain != host_of(site_url) or not ga.gsc_exact(value, site_url)):
        raise HTTPException(422, "host_mismatch")


@router.put("/api/site/google")
def put_site_google(
    body: GoogleSiteBody,
    cur: Current = Depends(owner),
    db: Session = Depends(get_db),
    gateway: GoogleGateway = Depends(get_google_gateway),
    api: GoogleApi = Depends(get_google_api),
    collector=Depends(first_collect.get_runner),
    collect_deps=Depends(first_collect.get_deps),
):
    """Выбрать сайт Search Console и ресурс GA4. Непереданное поле не меняется, пустая строка или null снимает выбор.
    Сайт Search Console должен относиться к сайту клиента (тот же домен; свойство домена покрывает поддомены).
    Новый или другой ресурс GA4 тоже должен подходить к сайту (resource_match, Issue #494): 422 resource_mismatch,
    409 resource_in_other_project (уже в другом проекте этого аккаунта), 409 not_connected, ga4_not_granted (нет права
    GA4) и resource_unverifiable (сверить не с чем). Тот же ресурс, что уже сохранен, не сверяется: прежний выбор молча
    не снимается. Согласие на GA4 (ga4_consent) больше не требуется: подключение Google сразу дает право на чтение GA4
    (решение владельца 19.12). Новый или другой выбор ставит первый сбор чисел
    Google (first_collect). expected: адрес или выбор с тех пор изменили: 409 site_changed, ничего не записано."""
    site = _site(db, cur.client.id)
    if site is None:
        raise HTTPException(409, "no_site")
    if body.expected is not None and body.expected.outdated(site):
        raise HTTPException(409, "site_changed")
    fields = body.model_fields_set
    gsc_value = ga4_value = None
    if "gsc_site_url" in fields:
        gsc_value = body.gsc_site_url or None
        if gsc_value is not None:
            if not ga.valid_site_url(gsc_value):
                raise HTTPException(422, "bad_gsc_site")
            if not ga.gsc_matches(gsc_value, site.url):
                raise HTTPException(422, "host_mismatch")
            _check_delegated_gsc(db, cur.client.id, gsc_value, site.url)
    if "ga4_property_id" in fields:
        ga4_value = body.ga4_property_id or None
        if ga4_value is not None and not ga.valid_property(ga4_value):
            raise HTTPException(422, "bad_property")
    checked_url = site.url
    snapshot = (site.url, site.ga4_property_id, site.gsc_site_url)  # по нему считалась сверка
    ga4_changed = ga4_value is not None and ga4_value != site.ga4_property_id
    found = None
    if ga4_changed:
        # до блокировок: вызов Google не держит строки
        found = _verify_property(db, cur, gateway, api, ga4_value, checked_url)
    # блокировки в том же порядке, что в put_site: строка человека, потом строка сайта
    db.execute(select(AppUser.id).where(AppUser.id == cur.user.id).with_for_update(key_share=True))
    client_first(db, cur.client.id)  # запись о выборе GA4 в журнал ссылается на клиента: берем его до сайта
    site = db.scalar(
        select(Site).where(Site.client_id == cur.client.id).with_for_update().execution_options(populate_existing=True)
    )
    if site is None:
        db.rollback()
        raise HTTPException(409, "no_site")
    if body.expected is not None and body.expected.outdated(site):  # изменили, пока ждали Google или блокировку
        db.rollback()
        raise HTTPException(409, "site_changed")
    if gsc_value is not None and not ga.gsc_matches(gsc_value, site.url):  # адрес могли сменить до блокировки
        db.rollback()
        raise HTTPException(422, "host_mismatch")
    if gsc_value is not None:
        _check_delegated_gsc(db, cur.client.id, gsc_value, site.url)
    # поле, которое запрос оставляет как было (то же значение), не должно молча вернуть старое, если за время
    # ожидания блокировки его или адрес сайта изменили; явная смена или снятие значения пишется как есть
    kept_ga4 = "ga4_property_id" in fields and ga4_value == snapshot[1]
    kept_gsc = "gsc_site_url" in fields and gsc_value == snapshot[2]
    if (kept_ga4 and (site.url, site.ga4_property_id) != snapshot[:2]) or (
            kept_gsc and (site.url, site.gsc_site_url) != (snapshot[0], snapshot[2])):
        db.rollback()
        raise HTTPException(409, "site_changed")
    if ga4_changed:
        if site.url != checked_url:  # адрес сайта сменили, пока шла сверка: она относилась к прежнему
            db.rollback()
            raise HTTPException(409, "site_changed")
        # занимает только проект, к сайту которого ресурс подходит (решение 814)
        if resource_match.ga4_holder(db, resource_match.other_projects(db, cur.user, cur.client.id), found):
            db.rollback()
            raise HTTPException(409, "resource_in_other_project")
    fresh = (("gsc_site_url" in fields and gsc_value is not None and gsc_value != site.gsc_site_url)
             or ("ga4_property_id" in fields and ga4_value is not None and ga4_value != site.ga4_property_id))
    if "gsc_site_url" in fields:
        if gsc_value != site.gsc_site_url:
            page_watch_gate.forget(db, cur.client.id)  # состояния страниц относились к прежнему сайту Search Console
        site.gsc_site_url = gsc_value
    if "ga4_property_id" in fields:
        if ga4_value is None or ga4_changed:  # отказ и выбор человека: снятое им сами не возвращаем (#1046)
            db.add(AuditLog(client_id=cur.client.id, actor_user_id=cur.user.id, actor_role="client",
                            action=resource_match.GA4_DECLINED if ga4_value is None else resource_match.GA4_CHOSEN,
                            object_id=str(site.id), detail={}))
        site.ga4_property_id = ga4_value
    site.updated_at = now()
    db.commit()
    view = _site_view(site, db)
    if fresh:
        first_collect.safely(cur.client.id, first_collect.GOOGLE, collector, collect_deps)
    return view
