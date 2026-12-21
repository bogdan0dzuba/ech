"""Ссылка на подключение аналитики одного сайта. Вход в кабинет здесь не выполняется."""
import secrets
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from echo_api import access_invites as invites
from echo_api import access_page, access_providers, connections, first_collect, projects, service_hold
from echo_api.api_routes import Current, _site, owner
from echo_api.config import get_settings
from echo_api.database import get_db
from echo_api.models import AppUser, AuditLog, Membership

router = APIRouter()
router.add_api_route("/access-link", access_page.page, methods=["GET"])


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid")
    domain: str = Field(min_length=1, max_length=255)


class Recipient(Target):
    google_email: str | None = Field(default=None, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    email: str = Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class Secret(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=32, max_length=80)


class Step(Secret):
    provider: Literal["yandex", "google"]


def _project(request: Request, cur: Current = Depends(owner), db=Depends(get_db)):
    # Выбор вкладки обязателен. Cookie могли изменить в другой вкладке.
    if projects.parse_id(request.headers.get(projects.HEADER)) != cur.client.id:
        raise HTTPException(409, "select_project")
    return cur


def _target(db, cur, domain=None):
    site = _site(db, cur.client.id)
    if not site or (domain and invites._domain(site.url) != domain.lower()):
        raise HTTPException(409, "site_changed")
    return invites._domain(site.url)


@router.get("/api/access-link")
def status(cur: Current = Depends(_project), db=Depends(get_db)):
    domain = _target(db, cur)
    result = invites.statuses(db, cur.client.id)
    if result["domain"] != domain:
        return dict(active=False, domain=domain, yandex="missing", google="missing", expires_at=None)
    for provider in invites.PROVIDERS:
        if result[provider] == "connected":
            conn = connections.get(db, cur.client.id, provider=provider)
            if not conn or conn.status != "active":
                result[provider] = "failed"
    return result


@router.post("/api/access-link")
def issue(body: Recipient, cur: Current = Depends(_project), db=Depends(get_db)):
    domain = _target(db, cur, body.domain)
    if service_hold.is_held(db, cur.client.id):
        raise HTTPException(409, "service_hold")
    try:
        ident, token = invites.issue(db, cur.client.id, domain, body.email, cur.user.id,
                                       google_email=body.google_email)
    except ValueError:
        raise HTTPException(409, "site_changed") from None
    db.add(AuditLog(client_id=cur.client.id, actor_user_id=cur.user.id, actor_role="client",
                    action="access.issue", object_id=str(ident)))
    result = status(cur, db)
    db.commit()
    return {**result, "url": get_settings().api_origin + "/access-link#" + token}


@router.post("/api/access-link/revoke")
def revoke(body: Target, cur: Current = Depends(_project), db=Depends(get_db)):
    _target(db, cur, body.domain)
    invites.revoke(db, cur.client.id)
    db.add(AuditLog(client_id=cur.client.id, actor_user_id=cur.user.id, actor_role="client",
                    action="access.revoke"))
    db.commit()
    return status(cur, db)


def _view(db, token):
    data = invites.lookup(db, token)
    if not data:
        raise HTTPException(410, "invalid_link")
    return {key: data[key] for key in ("domain", "yandex", "google")}


@router.post("/access-link/status")
def public_status(body: Secret, db=Depends(get_db)):
    return _view(db, body.token)


@router.post("/access-link/skip")
def skip(body: Step, db=Depends(get_db)):
    if not invites.skip(db, body.token, body.provider):
        raise HTTPException(410, "invalid_link")
    result = _view(db, body.token)
    db.commit()
    return result


def _cookie(provider):
    return "__Host-echo-access-" + provider


@router.post("/access-link/start")
def start(body: Step, db=Depends(get_db)):
    from fastapi.responses import JSONResponse

    browser = secrets.token_urlsafe(32)
    state = invites.begin(db, body.token, body.provider, browser)
    if not state:
        raise HTTPException(410, "invalid_link")
    try:
        url = access_providers.start(body.provider, state)
    except (RuntimeError, ValueError, access_providers.AccessError):
        raise HTTPException(503, "not_configured") from None
    db.commit()
    response = JSONResponse({"url": url})
    response.set_cookie(_cookie(body.provider), browser, max_age=invites.STATE_TTL,
                        path="/", secure=True, httponly=True, samesite="lax")
    return response


def _connect(db, data, provider, code):
    cid, actor = data["client_id"], data["actor_id"]
    if not actor or not code or service_hold.is_held(db, cid):
        return "failed"
    member = db.scalar(select(Membership).join(AppUser, AppUser.id == Membership.user_id).where(
        Membership.client_id == cid, Membership.user_id == actor,
        Membership.role == "owner", AppUser.disabled_at.is_(None)).with_for_update())
    if not member:
        return "failed"
    return access_providers.finish(db, provider, code, data["email"], cid, actor, _site(db, cid).url)


def callback(request, db, provider, collector, deps):
    """Для делегированного state не читаем и не меняем ни одну сессию кабинета."""
    response = RedirectResponse("/access-link", status_code=303, headers={"Referrer-Policy": "no-referrer"})
    query = request.query_params
    data = invites.claim(db, query.get("state", ""), provider, request.cookies.get(_cookie(provider), ""))
    if not data:
        return response
    response.delete_cookie(_cookie(provider), secure=True, httponly=True, samesite="lax")
    try:
        # При отказе откатываем только запись токенов, но сохраняем погашение state.
        with db.begin_nested():
            result = _connect(db, data, provider, None if "error" in query else query.get("code"))
            if not invites.finish(db, data["id"], provider, result):
                raise ValueError("expired")
    except Exception:
        # Исключения провайдера могут содержать токен или адрес. В журнал идет только итог.
        result = "failed"
        invites.finish(db, data["id"], provider, result)
    cid = data["client_id"]
    db.add(AuditLog(client_id=cid, actor_role="system", action="access.callback",
                    object_id=str(data["id"]), detail={"provider": provider, "result": result}))
    db.commit()
    if result == "connected":
        sources = first_collect.YANDEX if provider == "yandex" else first_collect.GOOGLE
        first_collect.safely(cid, sources, collector, deps)
    return response
