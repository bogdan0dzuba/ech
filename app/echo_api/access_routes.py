"""Ссылка на подключение аналитики одного сайта. Вход в кабинет здесь не выполняется."""
import logging
import secrets
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import select

from echo_api import access_invites as invites
from echo_api import (
    access_page,
    access_providers,
    access_site,
    access_telegram,
    connections,
    first_collect,
    google_oauth,
    projects,
    service_hold,
    site_check,
    site_setup,
)
from echo_api import yandex_oauth as y
from echo_api.api_routes import Current, _site, owner
from echo_api.config import get_settings
from echo_api.database import get_db
from echo_api.models import AppUser, AuditLog, Membership, Site

log = logging.getLogger("echo_api.access")
router = APIRouter()
router.add_api_route("/access-link", access_page.page, methods=["GET"])
router.include_router(access_telegram.subrouter)
router.include_router(access_site.subrouter)


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid")
    domain: str = Field(min_length=1, max_length=255)


class Setup(BaseModel):
    """Согласие сотрудника на показанный у кнопки список действий настройки сайта (`site_setup.CONSENT`)."""
    model_config = ConfigDict(extra="forbid")
    version: str = Field(max_length=20)
    actions: list[str] = Field(max_length=len(site_setup.CONSENT))


class Issue(Target):
    # настройка начнется сама, как только клиент подтвердит доступ (Issue #1206). null: только ссылка
    setup: Setup | None = None
    # прежний доступ к Яндексу потерян насовсем: снять выбранные счетчик и сайт Вебмастера (`access_providers.forget`)
    forget: StrictBool = False


class Secret(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=32, max_length=80)


class Step(Secret):
    provider: Literal["yandex", "google"]


class Start(Step):
    # человек на странице разрешил создать в своем аккаунте недостающее для этого сайта; только Яндекс
    create: StrictBool = False
    # страница показала слова про счетчик Метрики: без них право на него не просим, даже если выключатель уже включен
    counter: StrictBool = False


def _project(request: Request, cur: Current = Depends(owner), db=Depends(get_db)):
    # Выбор вкладки обязателен. Cookie могли изменить в другой вкладке.
    if projects.parse_id(request.headers.get(projects.HEADER)) != cur.client.id:
        raise HTTPException(409, "select_project")
    return cur


def _target(db, cur, domain=None):
    site = _site(db, cur.client.id)
    try:
        own = invites.domain_of(site.url) if site else None
        same = own is not None and (domain is None or invites.domain_of(domain) == own)
    except ValueError:  # не имя хоста: UnicodeError из idna тоже ValueError
        same = False
    if not same:
        raise HTTPException(409, "site_changed")
    return own


def _lock_actor(db, cur):
    """Человек блокируется раньше клиента, как в `put_site`: журнал и ссылка ссылаются на него внешним ключом."""
    db.execute(select(AppUser.id).where(AppUser.id == cur.user.id).with_for_update())


def _status(db, cur, domain):
    """Состояние для сотрудника. `lost`: по ссылке подключали, а доступ больше не работает (клиент отозвал права или
    сервис отключили): нужна новая ссылка."""
    last, site = invites.statuses(db, cur.client.id), _site(db, cur.client.id)
    if last is None or last["domain"] != domain:
        last = {"active": False, "expires_at": None, "steps": {}}
    out = {"active": last["active"], "domain": domain, "expires_at": last["expires_at"], "reasons": {}}
    for provider in invites.PROVIDERS:
        step = last["steps"].get(provider, {"status": "missing" if not last["active"] else "pending", "reason": None})
        conn = connections.get(db, cur.client.id, provider=provider)
        state = step["status"]
        if conn is not None and conn.status == "active":
            state = "connected"
        elif state == "connected" or (conn is not None and conn.status == "needs_action" and conn.delegated_domain
                                      and state not in ("waiting", "failed", "missing")):
            state = "lost"
        known = "unproven" if step["reason"] == "unproven_kept" else step["reason"]
        reason = known if state == step["status"] or (state == "connected" and known == "unproven") else None
        if provider == "yandex" and state == "connected":
            reason = "unproven" if access_providers.unproven(db, conn, site) else None  # сайт могли уже добавить
        elif state == "connected" and not conn.delegated_domain:
            reason = None  # сотрудник подключил сервис сам, предупреждение о ссылке устарело
        out[provider], out["reasons"][provider] = state, reason
        if provider == "google":
            out["google_gap"] = access_providers.google_gap(conn)
            out["google_gap_skipped"] = bool(out["google_gap"]) and step["status"] == "skipped"
            out["google_notes"] = access_providers.google_notes(conn, site, site_check.last(db, cur.client.id))
            # клиент вошел, а сайта в его аккаунте нет; «missing» без шага значит, что его еще не спрашивали
            out["google_missing"] = state == "missing" and reason is None and provider in last["steps"]
    out.update(access_telegram.staff_state(db, cur.client.id, last["active"]))
    out.update(access_site.staff_state(db, cur.client.id, last["active"]))
    return out


@router.get("/api/access-link")
def status(cur: Current = Depends(_project), db=Depends(get_db)):
    return _status(db, cur, _target(db, cur))


def _begin_setup(db, cur, consent):
    """Запустить настройку сайта в той же транзакции, что и ссылка (решение 1322). Идущую или законченную не трогаем.
    Возвращает, запущена ли."""
    try:
        return site_setup.start(db, cur.client.id, user_id=cur.user.id, actions=consent.actions,
                                version=consent.version, with_link=True) is not None
    except site_setup.Refused as e:
        db.rollback()
        raise HTTPException(e.status, e.code) from None


@router.post("/api/access-link")
def issue(body: Issue, cur: Current = Depends(_project), db=Depends(get_db),
          runner=Depends(site_setup.get_runner), deps=Depends(site_setup.get_deps)):
    domain = _target(db, cur, body.domain)
    if service_hold.is_held(db, cur.client.id):
        raise HTTPException(409, "service_hold")
    if body.setup is not None and set(body.setup.actions) & set(site_setup.SEPARATE):
        raise HTTPException(422, "bad_action")  # эти действия спрашивают отдельной кнопкой
    _lock_actor(db, cur)
    try:
        ident, token = invites.issue(db, cur.client.id, domain, cur.user.id)
    except ValueError:
        raise HTTPException(409, "site_changed") from None
    if body.forget:
        conn = connections.get(db, cur.client.id, lock=True)
        site = db.scalar(select(Site).where(Site.client_id == cur.client.id).with_for_update()
                         .execution_options(populate_existing=True))
        if not access_providers.forget(db, site, conn):
            raise HTTPException(409, "still_connected")
    started = body.setup is not None and _begin_setup(db, cur, body.setup)
    db.add(AuditLog(client_id=cur.client.id, actor_user_id=cur.user.id, actor_role="client",
                    action="access.issue", object_id=str(ident), detail={"forget": body.forget}))
    db.commit()
    if started:
        site_setup.submit(cur.client.id, runner, deps)
    return {**_status(db, cur, domain), "url": get_settings().api_origin + "/access-link#" + token}


@router.post("/api/access-link/revoke")
def revoke(body: Target, cur: Current = Depends(_project), db=Depends(get_db)):
    domain = _target(db, cur, body.domain)
    _lock_actor(db, cur)
    invites.revoke(db, cur.client.id)
    db.add(AuditLog(client_id=cur.client.id, actor_user_id=cur.user.id, actor_role="client",
                    action="access.revoke"))
    db.commit()
    return _status(db, cur, domain)


def _gap(db, client_id):
    return access_providers.google_gap(connections.get(db, client_id, provider="google"))


def _again(db, body):
    """Просят дать недостающее право Google к уже подключенному доступу."""
    data = invites.lookup(db, body.token) if body.provider == "google" else None
    return data is not None and bool(_gap(db, data["client_id"]))


def _view(db, token):
    data = invites.lookup(db, token)
    if not data:
        raise HTTPException(410, "invalid_link")
    if gap := _gap(db, data["client_id"]):  # доступ работает, что бы ни вышло с дозапросом
        step = data["steps"]["google"]
        data["steps"]["google"] = {"status": "connected", "reason": step["reason"], "gap": gap,
                                   "gap_skipped": step["status"] == "skipped"}
    return {"domain": data["domain"], **data["steps"], "google_available": google_oauth.configured(),
            "counter_offered": y.write_enabled(), "telegram": access_telegram.page_state(db, data["client_id"]),
            "site": access_site.page_state(db, data["client_id"])}


@router.post("/access-link/status")
def public_status(body: Secret, db=Depends(get_db)):
    return _view(db, body.token)


@router.post("/access-link/skip")
def skip(body: Step, db=Depends(get_db)):
    if not invites.skip(db, body.token, body.provider, again=_again(db, body)):
        raise HTTPException(410, "invalid_link")
    db.commit()
    return _view(db, body.token)


def _cookie(provider):
    return "__Host-echo-access-" + provider


@router.post("/access-link/start")
def start(body: Start, db=Depends(get_db)):
    browser = secrets.token_urlsafe(32)
    create = body.create and body.provider == "yandex"
    counter = create and body.counter and y.write_enabled()
    state = invites.begin(db, body.token, body.provider, browser, create, counter, again=_again(db, body))
    if not state:
        raise HTTPException(410, "invalid_link")
    try:
        url = access_providers.start(body.provider, state, counter=counter)
    except (RuntimeError, ValueError):
        raise HTTPException(503, "not_configured") from None
    db.commit()
    response = JSONResponse({"url": url})
    response.set_cookie(_cookie(body.provider), browser, max_age=invites.STATE_TTL,
                        path="/", secure=True, httponly=True, samesite="lax")
    return response


def _save(db, data, provider, found):
    """Сохранение после ответа сервиса. Пока он отвечал, могли отозвать ссылку, сменить домен, снять сотрудника с
    проекта или остановить работу: все проверяется заново под блокировками. Возвращает (состояние, причина) или None."""
    cid = data["client_id"]
    # порядок блокировок: человек, клиент, ссылка (как в put_site), подключение, сайт (как в connections.revoke)
    user = db.scalar(select(AppUser).where(AppUser.id == data["actor_id"]).with_for_update())
    if not invites.confirm(db, data["id"], cid):
        return None
    member = db.scalar(select(Membership.user_id).where(
        Membership.client_id == cid, Membership.user_id == data["actor_id"], Membership.role == "owner")
        .with_for_update())
    if user is None or user.disabled_at is not None or member is None or service_hold.is_held(db, cid):
        return None
    conn = connections.get(db, cid, lock=True, provider=provider)
    site = db.scalar(select(Site).where(Site.client_id == cid).with_for_update()
                     .execution_options(populate_existing=True))
    # доступ потерян и дан заново по другой ссылке: сомнение относилось к нему же
    doubt = data["doubt"] or (provider == "google" and conn is not None and bool(conn.delegated_domain)
                              and invites.doubted(db, cid, provider))
    return access_providers.save(db, provider, found, cid, user, conn, site, data["create_allowed"], doubt)


def callback(request, db, provider, gateway, api, collector, deps, resume=None, prober=None):
    """Возврат из сервиса по ссылке. Сеансы кабинета этого браузера не читаются и не меняются.
    resume(client_id): продолжить настройку сайта после Яндекса. prober: проверка сайта перед выбором ресурса GA4."""
    response = RedirectResponse("/access-link", status_code=303, headers={"Referrer-Policy": "no-referrer"})
    query = request.query_params
    data = invites.claim(db, query.get("state", ""), provider, request.cookies.get(_cookie(provider), ""))
    db.commit()  # state погашен насовсем; дальше вызовы сервиса, строки базы не держим
    if not data:
        return response
    response.delete_cookie(_cookie(provider), secure=True, httponly=True, samesite="lax")
    result, reason, code = "failed", None, query.get("code")
    try:
        if "error" in query or not code:
            raise access_providers.AccessError("denied")
        found = access_providers.fetch(provider, code, gateway, api, data["counter"])
        if prober is not None and found.lists.get("ga4_property_id"):
            access_providers.look_at_site(db, data["client_id"], prober)
        result, reason = _save(db, data, provider, found) or ("failed", None)
    except access_providers.AccessError as e:
        reason = e.reason
    except Exception as e:  # noqa: BLE001 - в тексте может быть токен или адрес, в журнал идет только вид сбоя
        log.warning("подключение по ссылке не сохранено (%s)", type(e).__name__)
        reason = "unavailable"
    if result == "failed":
        db.rollback()  # частично записанные токены не остаются
    cid = data["client_id"]
    # Google подключен и после неудачи: это был дозапрос недостающего права, прежний доступ остался
    again = provider == "google" and (result == "connected" or bool(_gap(db, cid)))
    invites.finish(db, data["id"], cid, provider, result, reason, again=again)
    db.add(AuditLog(client_id=cid, actor_role="system", action="access.callback", object_id=str(data["id"]),
                    detail={"provider": provider, "result": result, "reason": reason,
                            "create_allowed": data["create_allowed"], "counter": data["counter"]}))
    db.commit()
    if result == "connected":
        sources = first_collect.YANDEX if provider == "yandex" else first_collect.GOOGLE
        first_collect.safely(cid, sources, collector, deps)
        if resume is not None:
            resume(cid)
    return response
