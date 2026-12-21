"""Проекты человека: список, создание, переключение и переименование (Issue #436, решение 107, docs/PROJECTS.md).

Маршруты аккаунта, а не проекта: проект здесь не выбирается заголовком. Идентификатор чужого проекта и несуществующий
дают одинаковый 404 project_not_found. В режиме «поддержка» все четыре закрыты (403 support_forbidden)."""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from sqlalchemy.orm import Session

from echo_api import mfa, projects, site_plan_service, team_project
from echo_api.admin_routes import Admin, require_super, require_super_fresh
from echo_api.api_routes import Account, _project_of, account, normalize_site_url
from echo_api.auth_routes import put_cookie
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.work_access import enforcing, paid_access

router = APIRouter(prefix="/api/projects")
NO_STORE = {"Cache-Control": "no-store"}


def _remember(response: Response, project_id, settings: Settings) -> None:
    """Выбор по умолчанию для этого браузера. Не секрет и не подписан: годится только то, что проверит членство."""
    put_cookie(response, projects.COOKIE, str(project_id), settings, "/", projects.COOKIE_DAYS * 86400)


def _listing(db: Session, acc: Account, request: Request) -> dict:
    current_id = _project_of(request, db, acc.user)[0].id if projects.memberships(db, acc.user) else None
    return {"projects": projects.listing(db, acc.user, current_id), "current": str(current_id) if current_id else None,
            "limit": projects.MAX_OWNED}


@router.get("")
def list_projects(request: Request, acc: Account = Depends(account), db: Session = Depends(get_db)):
    return JSONResponse(_listing(db, acc, request), headers=NO_STORE)


class CreateBody(BaseModel):
    name: StrictStr = Field(max_length=400)
    site_url: StrictStr | None = Field(default=None, max_length=300)


@router.post("", status_code=201)
def create_project(
    body: CreateBody,
    acc: Account = Depends(account),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    tools=Depends(site_plan_service.get_tools),
    runner=Depends(site_plan_service.get_runner),
):
    """Новый проект: название обязательно, адрес сайта нет (мастер спросит его на первом шаге). Проект сразу
    становится выбранным в этом браузере."""
    strict = enforcing()
    if strict and not any(role == "owner" and paid_access(db, c.id)
                          for c, role in projects.memberships(db, acc.user)):
        raise HTTPException(403, "paid_project_required")
    try:
        name = projects.clean_name(body.name)
        url = None
        if body.site_url is not None and body.site_url.strip():
            try:
                url = normalize_site_url(body.site_url)
            except ValueError:
                raise HTTPException(422, "bad_url") from None
        client = projects.create(db, acc.user, name, url)
    except projects.ProjectError as e:
        status = 409 if e.code in ("project_limit", "project_exists") else 422
        raise HTTPException(status, e.code) from None
    body_out = projects.view(client, "owner", url, client.id)
    if url is not None and not strict:
        # сайт сохранен: первая диагностика (Issue #439)
        site_plan_service.after_save(db, client.id, tools, runner, settings)
    response = JSONResponse(body_out, status_code=201, headers=NO_STORE)
    _remember(response, client.id, settings)
    return response


class CurrentBody(BaseModel):
    id: StrictStr = Field(max_length=64)


@router.put("/current")
def select_project(
    body: CurrentBody,
    acc: Account = Depends(account),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    """Сделать проект выбранным по умолчанию для этого браузера. Вкладка дальше шлет его заголовком."""
    found = projects.find(projects.memberships(db, acc.user), body.id)
    if found is None:
        raise HTTPException(404, "project_not_found")
    client, role = found
    urls = projects.site_urls(db, [client.id])
    response = JSONResponse(projects.view(client, role, urls.get(client.id), client.id), headers=NO_STORE)
    _remember(response, client.id, settings)
    return response


class TeamProjectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: UUID | None


@router.get("/team")
def get_team_setting(admin: Admin = Depends(require_super), acc: Account = Depends(account),
                     db: Session = Depends(get_db)):
    project_id = team_project.configured_id(db)
    return JSONResponse({"project_id": str(project_id) if project_id else None}, headers=NO_STORE)


@router.put("/team")
def set_team_project(body: TeamProjectBody, admin: Admin = Depends(require_super_fresh),
                     acc: Account = Depends(account), db: Session = Depends(get_db)):
    """Назначение требует свежего кода приложения и владения выбранным проектом."""
    if mfa.status(db, admin.user, admin.session) != "ok" or mfa.fresh_until(db, admin.user, admin.session) is None:
        raise HTTPException(403, "reauth_required")
    if not team_project.assign(db, admin.user, body.project_id):
        raise HTTPException(404, "project_not_found")
    return JSONResponse({"project_id": str(body.project_id) if body.project_id else None}, headers=NO_STORE)


@router.get("/team/{project_id}")
def get_team_project(project_id: UUID, acc: Account = Depends(account), db: Session = Depends(get_db)):
    shared = team_project.shared(db, acc.user)
    if shared is None or shared[0].id != project_id:
        raise HTTPException(404, "project_not_found")
    return JSONResponse(team_project.overview(db, *shared), headers=NO_STORE)


@router.get("/team/{project_id}/articles/{article_id}")
def get_team_article(project_id: UUID, article_id: UUID, acc: Account = Depends(account),
                     db: Session = Depends(get_db)):
    shared = team_project.shared(db, acc.user)
    if shared is None or shared[0].id != project_id:
        raise HTTPException(404, "project_not_found")
    article = team_project.article_detail(db, project_id, article_id)
    if article is None:
        raise HTTPException(404, "article_not_found")
    return JSONResponse(article, headers=NO_STORE)


class RenameBody(BaseModel):
    name: StrictStr = Field(max_length=400)


@router.patch("/{project_id}")
def rename_project(
    project_id: str,
    body: RenameBody,
    acc: Account = Depends(account),
    db: Session = Depends(get_db),
):
    """Название меняет только владелец проекта. Участник проекта видит его в списке и получает 403 owner_only."""
    found = projects.find(projects.memberships(db, acc.user), project_id)
    if found is None:
        raise HTTPException(404, "project_not_found")
    client, role = found
    if role != "owner":
        raise HTTPException(403, "owner_only")
    try:
        name = projects.clean_name(body.name)
    except projects.ProjectError as e:
        raise HTTPException(422, e.code) from None
    projects.rename(db, acc.user, client, name)
    urls = projects.site_urls(db, [client.id])
    return JSONResponse(projects.view(client, role, urls.get(client.id), client.id), headers=NO_STORE)
