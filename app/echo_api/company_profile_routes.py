"""«О компании» с автозаполнением с сайта: маршруты кабинета (docs/COMPANY-PROFILE.md, раздел 8.3, решение 935).

Пакет П0 задал контракт, права и выключатель; пакет П2 подключил службу (`company_profile_service`) и черновик
(`company_draft`): пути, права и форма ответа те же. Прежняя анкета (`GET` и `PUT /api/brief`) работает как раньше при
любом значении выключателя.

Выключатель ECHO_COMPANY_PROFILE (config.enabled_for): для клиента вне значения все маршруты отвечают 404
`feature_off`, как будто их нет. Клиент определяется по id проекта запроса (решение 107), не по slug.
Права (docs/TEAM.md, раздел 2.1): чтение GET любая роль проекта и админ в режиме «поддержка» (только чтение, чисел
Google в ответе нет, решение 110 не затронуто); запись только `editor` (владелец или редактор); поддержка не пишет
(`support.restrict` отвечает 403 `support_read_only` раньше обработчика). Роли: по решению 890 `member` это наблюдатель,
а `editor` появится с кодом ролей. Пока его нет в схеме, пишет любой член проекта (`owner` и `member`), как
`PUT /api/brief`; PR ролей 890 заменяет `EDITOR_ROLES` на `owner` и `editor`
(тест test_editor_roles_follow_membership_roles напомнит).
Выключатель проверяется раньше роли: вне значения и запись отвечает 404 `feature_off`.
"""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import company_profile_service as svc
from echo_api import site_plan_service as plan_svc
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.api_routes import Current, current
from echo_api.config import Settings, enabled_for, get_settings
from echo_api.database import get_db
from echo_api.models import AuditLog, SitePlan

router = APIRouter(prefix="/api/company-profile")
admin_router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")

NO_STORE = {"Cache-Control": "no-store"}
MAX_OPS = 200  # правок в одном запросе; больше значит ошибку кабинета, а не работу человека
MAX_IDS = 200  # предложений в одном решении
MAX_FIELDS = 40  # полей анкеты в `seen` (их 17)
# временно: пока нет роли editor (решение 890) пишет любой член проекта; PR ролей 890 заменит на ("owner", "editor")
EDITOR_ROLES = ("owner", "member")


def _switch(cur: Current, settings: Settings) -> None:
    if not enabled_for(cur.client.id, settings):
        raise HTTPException(404, "feature_off")


def reader(cur: Current = Depends(current), settings: Settings = Depends(get_settings)) -> Current:
    _switch(cur, settings)
    return cur


def writer(cur: Current = Depends(current), settings: Settings = Depends(get_settings)) -> Current:
    """Запись «О компании»: выключатель, затем роль (владелец и редактор). Поддержка не пишет (отказ раньше, в
    support.restrict)."""
    _switch(cur, settings)
    if cur.support is not None or cur.role not in EDITOR_ROLES:
        raise HTTPException(403, "editor_only")
    return cur


Short = Annotated[StrictStr, Field(max_length=64)]  # идентификаторы, имена полей и операций


class Op(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Short
    field: Short
    item_id: Short | None = None
    value: Annotated[StrictStr, Field(max_length=6000)] | None = None  # предел брифа 5000 знаков и запас на пробелы
    keep: Short | None = None  # у rebase: draft или brief


class DraftIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: StrictInt
    ops: list[Op]


class ConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: StrictInt
    seen_version: StrictInt
    ops: list[Op] = []
    seen: list[Short] = Field(default=[], max_length=MAX_FIELDS)


class DecideIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: StrictInt
    ids: list[Short]
    accept: StrictBool


def _json(body, status: int = 200, headers=None) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers={**NO_STORE, **(headers or {})})


def _too_many(items: list, limit: int) -> None:
    if len(items) > limit:
        raise HTTPException(422, "too_many")


def _call(fn, *args):
    try:
        return _json(fn(*args))
    except svc.ServiceError as e:
        return _json(e.body, e.status)


def _ops(ops: list) -> list[dict]:
    return [o.model_dump(exclude_none=True) for o in ops]


@router.get("")
def get_profile(cur: Current = Depends(reader), db: Session = Depends(get_db)):
    """Состояние экрана. Без побочных действий: ничего не запускает и не пишет (раздел 8.3)."""
    return _json(svc.view(db, cur.client.id))


def _run(cur: Current, db: Session, tools, runner, trigger: str) -> JSONResponse:
    """Запуск изучения сайта в обходе первой диагностики: те же лимит, замок домена и потолок процесса, что у кнопки
    плана оптимизации; адреса в запросе нет (проверяется сохраненный сайт клиента)."""
    site = svc.site_of(db, cur.client.id)
    if site is None:
        return _json({"error": "no_site"}, 409)
    try:
        svc._hold(db, cur.client.id)
    except svc.ServiceError as e:
        return _json(e.body, e.status)
    if trigger == "start" and not svc.needs_run(db, cur.client.id, site):
        return _json({"status": "exists"}, 202)  # запуск этого хоста уже был: новый только «Обновить с сайта»
    if not plan_svc.try_acquire():
        return _json({"error": "busy"}, 503, {"Retry-After": "30"})
    claim = plan_svc.start(db, cur.client.id, site, tools, runner, trigger=trigger, requested_by=cur.user.id)
    if claim.kind == "limited":
        body = {"error": "rate_limited", "retry_after": claim.retry_after}
        last = db.scalar(select(SitePlan.finished_at).where(SitePlan.client_id == cur.client.id))
        if last is not None:
            body["last_run_at"] = last.isoformat()  # конец прошлой проверки сайта: от него считается предел
        return _json(body, 429, {"Retry-After": str(claim.retry_after)})
    if trigger == "refresh":
        db.add(AuditLog(client_id=cur.client.id, actor_user_id=cur.user.id, actor_role="client",
                        action="company_profile.refresh", detail={"status": claim.kind}))
        db.commit()
    return _json({"status": claim.kind}, 202)


@router.post("/start")
def start(cur: Current = Depends(writer), db: Session = Depends(get_db), tools=Depends(plan_svc.get_tools),
          runner=Depends(plan_svc.get_runner)):
    """Первый запуск изучения для клиента без запуска этого хоста (раздел 3); пересобирает и план оптимизации."""
    return _run(cur, db, tools, runner, "start")


@router.patch("/draft")
def patch_draft(body: DraftIn, cur: Current = Depends(writer), db: Session = Depends(get_db)):
    _too_many(body.ops, MAX_OPS)
    return _call(svc.patch, db, cur.client.id, cur.user.id, body.version, _ops(body.ops))


@router.post("/confirm")
def confirm(body: ConfirmIn, cur: Current = Depends(writer), db: Session = Depends(get_db)):
    _too_many(body.ops, MAX_OPS)
    return _call(svc.confirm, db, cur.client.id, cur.user.id, body.version, body.seen_version, _ops(body.ops),
                 list(body.seen))


@router.post("/refresh")
def refresh(cur: Current = Depends(writer), db: Session = Depends(get_db), tools=Depends(plan_svc.get_tools),
            runner=Depends(plan_svc.get_runner)):
    """«Обновить информацию с сайта»: новый обход, итог только предложениями изменений (раздел 6.4)."""
    return _run(cur, db, tools, runner, "refresh")


@router.get("/changes")
def get_changes(cur: Current = Depends(reader), db: Session = Depends(get_db)):
    return _json({"changes": svc.changes(db, cur.client.id)})


@router.post("/changes/decide")
def decide(body: DecideIn, cur: Current = Depends(writer), db: Session = Depends(get_db)):
    _too_many(body.ids, MAX_IDS)
    return _call(svc.decide, db, cur.client.id, cur.user.id, body.version, list(body.ids), body.accept)


@router.get("/sources")
def get_sources(item: str = Query(min_length=1, max_length=64), cur: Current = Depends(reader),
                db: Session = Depends(get_db)):
    """Источник элемента черновика из его снимка (раздел 5.3): только своего клиента, адрес из сохраненного сайта."""
    out = svc.source(db, cur.client.id, item)
    if out is None:
        raise HTTPException(404, "item_not_found")
    return _json(out)


@admin_router.get("/clients/{client_id}/company-profile")
def admin_profile(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    """Вкладка «О компании» карточки клиента (раздел 6.6): все, что видит клиент, плюс запуски, факты с цитатами и
    правилами, журнал подтверждений, предложения и облачный бриф. Только чтение; поддержка видит то же."""
    from echo_api.clients_routes import _client

    client = _client(db, client_id)
    out = svc.view(db, client.id, admin=True)
    out["enabled"] = enabled_for(client.id)
    return _json(out)
