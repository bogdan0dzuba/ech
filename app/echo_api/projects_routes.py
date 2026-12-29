"""Проекты человека: список, создание, переключение и переименование (Issue #436, решение 107, docs/PROJECTS.md).

Маршруты аккаунта, а не проекта: проект здесь не выбирается заголовком. Идентификатор чужого проекта и несуществующий
дают одинаковый 404 project_not_found. В режиме «поддержка» маршруты закрыты (403)."""
from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import (
    mfa,
    owner_guard,
    projects,
    report_topic,
    site_connections,
    site_plan_service,
    site_report,
    sites_overview,
    team_project,
)
from echo_api.admin_routes import Admin, get_notify_transport, require_super, require_super_fresh
from echo_api.api_routes import Account, account, bad_url, normalize_site_url
from echo_api.auth_routes import put_cookie
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.models import AppUser, now
from echo_api.work_access import enforcing, paid_access

router = APIRouter(prefix="/api/projects")
NO_STORE = {"Cache-Control": "no-store"}


def _remember(response: Response, project_id, settings: Settings) -> None:
    """Выбор по умолчанию для этого браузера. Не секрет и не подписан: годится только то, что проверит членство."""
    put_cookie(response, projects.COOKIE, str(project_id), settings, "/", projects.COOKIE_DAYS * 86400)


def _current_id(db, acc, request):
    try:
        return projects.current_project(db, acc.user, request.headers.get(projects.HEADER),
                                        request.cookies.get(projects.COOKIE))[0].id
    except projects.ProjectError as error:
        raise HTTPException(403 if error.code == "no_client" else 404, error.code) from None


def _listing(db: Session, acc: Account, request: Request) -> dict:
    current_id = _current_id(db, acc, request)
    return {"projects": projects.listing(db, acc.user, current_id), "current": str(current_id),
            "limit": projects.MAX_OWNED}


@router.get("")
def list_projects(
    request: Request,
    acc: Account = Depends(account),
    db: Session = Depends(get_db),
    q: str | None = Query(default=None, max_length=200),
    limit: int | None = Query(default=None, ge=1, le=projects.MAX_PAGE),
    offset: int | None = Query(default=None, ge=0, le=2_147_483_647),
):
    """Без параметров сохраняет прежний ответ. Поиск и страницы включаются параметрами."""
    if q is None and limit is None and offset is None:
        return JSONResponse(_listing(db, acc, request), headers=NO_STORE)
    current_id = _current_id(db, acc, request)
    result = projects.page(db, acc.user, current_id, q or "", limit or 50, offset or 0)
    result.update(current=str(current_id), owned_limit=projects.MAX_OWNED)
    return JSONResponse(result, headers=NO_STORE)


@router.get("/overview")
def sites_summary(acc: Account = Depends(account), db: Session = Depends(get_db)):
    """Сводка по всем сайтам человека: что подключено, что мешает и следующее действие (Issue #1316). Без чисел."""
    return JSONResponse({"sites": sites_overview.build(db, acc.user)}, headers=NO_STORE)


def _seen(db: Session, acc: Account, project_id) -> tuple:
    """(клиент, роль) из членств или открытый сотруднику кабинет клиента (роль viewer, решение 1666)."""
    found = (projects.find(projects.memberships(db, acc.user), str(project_id))
             or team_project.role_in(db, acc.user, projects.parse_id(str(project_id))))
    if found is None:
        raise HTTPException(404, "project_not_found")
    return found


def _member(db: Session, acc: Account, project_id: UUID) -> tuple:
    """Маршруты отчета и отправки: в отчете числа Google, поэтому просмотра кабинета мало."""
    found = _seen(db, acc, project_id)
    if found[1] == "viewer":
        raise HTTPException(404, "project_not_found")
    return found


@router.get("/{project_id}/overview")
def site_summary(project_id: UUID, acc: Account = Depends(account), db: Session = Depends(get_db)):
    """Строка одного сайта из `/overview`: следующее действие для «Обзора» и «Подключений» сотрудника (№1206)."""
    return JSONResponse({"sites": sites_overview.one(db, acc.user, _seen(db, acc, project_id))}, headers=NO_STORE)


@router.get("/{project_id}/connections")
def get_site_connections(project_id: UUID, acc: Account = Depends(account), db: Session = Depends(get_db)):
    """Что именно подключено на сайте из списка (Issue #1316): названия и состояния, без ключей и чисел."""
    client, role = _seen(db, acc, project_id)
    return JSONResponse({"items": site_connections.view(db, client.id, role == "owner")}, headers=NO_STORE)


@router.get("/{project_id}/weekly-report")
def get_site_report(project_id: UUID, acc: Account = Depends(account), db: Session = Depends(get_db)):
    """Недельный отчет сайта из списка: текст и чаты для отправки (Issue #1316). Вкладку на этот сайт не переключает."""
    client, role = _member(db, acc, project_id)
    return JSONResponse(site_report.view(db, client.id, role == "owner"), headers=NO_STORE)


@router.get("/{project_id}/weekly-report.pdf")
def get_site_report_pdf(project_id: UUID, week: date, acc: Account = Depends(account), db: Session = Depends(get_db)):
    client, _role = _member(db, acc, project_id)
    found = site_report.latest(db, client.id)
    if found is None:
        raise HTTPException(404, "no_report")
    if found[0] != week:  # пока экран был открыт, собралась новая неделя: файл не должен разойтись с экраном
        raise HTTPException(409, "report_changed")
    return Response(site_report.pdf(found[1], week), media_type="application/pdf", headers={
        **NO_STORE, "Content-Disposition": 'attachment; filename="echo-ai-%s.pdf"' % week.isoformat()})


class SendReportBody(BaseModel):
    chat_id: UUID
    week_start: date


@router.post("/{project_id}/weekly-report/telegram", status_code=202)
def send_site_report(project_id: UUID, body: SendReportBody, acc: Account = Depends(account),
                     db: Session = Depends(get_db)):
    """Отправить отчет в чат этого сайта и включить чату недельный отчет. Только владелец, как и «Уведомления»."""
    client = _owned(db, acc, project_id)
    try:
        done = site_report.send(db, client.id, acc.user, body.chat_id, body.week_start, now())
    except site_report.SendError as e:
        db.rollback()
        raise HTTPException(404 if e.code in ("not_found", "no_report") else 409, e.code) from None
    return JSONResponse(done, status_code=202, headers=NO_STORE)


@router.post("/{project_id}/weekly-report/chats/{chat_id}/sample", status_code=202)
def send_report_sample(project_id: UUID, chat_id: UUID, acc: Account = Depends(account),
                       db: Session = Depends(get_db)):
    """Пример отчета с вымышленными числами в чат этого сайта. Только владелец."""
    client = _owned(db, acc, project_id)
    try:
        done = site_report.send_sample(db, client.id, acc.user, chat_id, now())
    except site_report.SendError as e:
        db.rollback()
        raise HTTPException(404 if e.code == "not_found" else 409, e.code) from None
    return JSONResponse(done, status_code=202, headers=NO_STORE)


class ReportChoice(BaseModel):
    weekly: StrictBool
    monthly: StrictBool


@router.put("/{project_id}/weekly-report/chats/{chat_id}/kinds")
def choose_reports(project_id: UUID, chat_id: UUID, body: ReportChoice, acc: Account = Depends(account),
                   db: Session = Depends(get_db)):
    """Какие отчеты бот присылает в этот чат сам: недельный, месячный. Только владелец."""
    client = _owned(db, acc, project_id)
    try:
        done = site_report.choose(db, client.id, acc.user, chat_id, body.weekly, body.monthly)
    except site_report.SendError as e:
        db.rollback()
        raise HTTPException(404 if e.code == "not_found" else 409, e.code) from None
    return JSONResponse(done, headers=NO_STORE)


class ReportTopic(BaseModel):
    link: StrictStr = Field(max_length=300)


@router.put("/{project_id}/weekly-report/chats/{chat_id}/topic")
def choose_report_topic(project_id: UUID, chat_id: UUID, body: ReportTopic, acc: Account = Depends(account),
                        db: Session = Depends(get_db), transport=Depends(get_notify_transport)):
    """Тема группы, куда бот пишет по этому сайту: ссылка на нее из Telegram, пусто это общий чат. Только владелец."""
    client = _owned(db, acc, project_id)
    try:
        done = report_topic.choose(db, client.id, acc.user, chat_id, body.link, now(), transport)
    except site_report.SendError as e:
        db.rollback()
        status = {"not_found": 404, "topic_link_bad": 422, "too_often": 429, "telegram_unavailable": 503}
        raise HTTPException(status.get(e.code, 409), e.code) from None
    return JSONResponse(done, headers=NO_STORE)


def _owned(db: Session, acc: Account, project_id: UUID):
    client, role = _member(db, acc, project_id)
    if role != "owner":
        raise HTTPException(403, "owner_only")
    owner_guard.watch(db, acc.user.id, client.id)
    return client


@router.post("/{project_id}/weekly-report/group", status_code=201)
def connect_report_group(project_id: UUID, acc: Account = Depends(account), db: Session = Depends(get_db)):
    """Одноразовая ссылка: добавить бота в группу этого сайта и сразу включить там недельный отчет. Только владелец."""
    client = _owned(db, acc, project_id)
    try:
        done = site_report.connect_group(db, client.id, acc.user)
    except site_report.SendError as e:
        db.rollback()
        if e.code == "rate_limited":
            raise HTTPException(429, e.code, headers={"Retry-After": "3600"}) from None
        raise HTTPException(409, e.code) from None
    return JSONResponse(done, status_code=201, headers=NO_STORE)


@router.get("/{project_id}/weekly-report/group/{code_id}")
def report_group_state(project_id: UUID, code_id: UUID, acc: Account = Depends(account), db: Session = Depends(get_db)):
    """Экран ждет, пока бота добавят в группу: погашена ли ссылка и какой чат подключился. Кода в ответе нет."""
    client = _owned(db, acc, project_id)
    try:
        return JSONResponse(site_report.group_state(db, client.id, code_id), headers=NO_STORE)
    except site_report.SendError as e:
        raise HTTPException(404, e.code) from None


@router.delete("/{project_id}/weekly-report/chats/{chat_id}", status_code=204)
def disconnect_report_chat(project_id: UUID, chat_id: UUID, acc: Account = Depends(account),
                           db: Session = Depends(get_db)):
    client = _owned(db, acc, project_id)
    try:
        site_report.disconnect(db, client.id, acc.user, chat_id)
    except site_report.SendError as e:
        db.rollback()
        raise HTTPException(404, e.code) from None
    return Response(status_code=204)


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
    if strict:  # как в create ниже: проверка оплаты держит клиента, а человек всегда раньше него (Issue #1514)
        db.execute(select(AppUser.id).where(AppUser.id == acc.user.id).with_for_update(key_share=True))
    if strict and not any(role == "owner" and paid_access(db, c.id)
                          for c, role in projects.memberships(db, acc.user)):
        raise HTTPException(403, "paid_project_required")
    try:
        name = projects.clean_name(body.name)
        url = None
        if body.site_url is not None and body.site_url.strip():
            try:
                url = normalize_site_url(body.site_url)
            except ValueError as e:
                raise bad_url(e) from None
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
    client, role = _seen(db, acc, body.id)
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
    """Назначение требует подключенного приложения с кодом в этой сессии и владения выбранным проектом."""
    if mfa.status(db, admin.user, admin.session) != "ok":
        raise HTTPException(403, "reauth_required")
    if not team_project.assign(db, admin.user, body.project_id):
        raise HTTPException(404, "project_not_found")
    return JSONResponse({"project_id": str(body.project_id) if body.project_id else None}, headers=NO_STORE)


@router.get("/team/{project_id}")
def get_team_project(project_id: UUID, acc: Account = Depends(account), db: Session = Depends(get_db)):
    shared = team_project.visible(db, acc.user, project_id)
    if shared is None:
        raise HTTPException(404, "project_not_found")
    return JSONResponse(team_project.overview(db, *shared), headers=NO_STORE)


@router.get("/team/{project_id}/articles/{article_id}")
def get_team_article(project_id: UUID, article_id: UUID, acc: Account = Depends(account),
                     db: Session = Depends(get_db)):
    shared = team_project.visible(db, acc.user, project_id)
    if shared is None:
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
    owner_guard.watch(db, acc.user.id, client.id)
    try:
        name = projects.clean_name(body.name)
    except projects.ProjectError as e:
        raise HTTPException(422, e.code) from None
    projects.rename(db, acc.user, client, name)
    urls = projects.site_urls(db, [client.id])
    return JSONResponse(projects.view(client, role, urls.get(client.id), client.id), headers=NO_STORE)

