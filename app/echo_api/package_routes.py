"""Тарифы и пакет услуги (Issue #601, B14.5, решение 142 предв.): справочник тарифов и назначение клиенту в админке
(раздел «finance», решение 52: по умолчанию закрыт обычному админу), учет пакета по месяцам в кабинете клиента (только
чтение). Тариф клиент не выбирает и не меняет. Цен в ответах кабинета нет. Журнал платформы: tariff.create,
tariff.update, package.assign, package.end; только id, числа и дата, без названий и текстов.
Изменения требуют свежего кода TOTP (ADMIN.md, правило 5), чтение нет.
"""
import re
import uuid
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import access
from echo_api import service_package as sp
from echo_api import site_baseline as sb
from echo_api.admin_routes import Admin, fresh_until, require_admin, require_section
from echo_api.api_routes import Current, current
from echo_api.database import get_db
from echo_api.models import Client

NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
admin_router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])
client_router = APIRouter(prefix="/api/package")
require_finance = require_section("finance")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")  # только ASCII-цифры: ISO-недели и другие формы не принимаются


def require_finance_fresh(admin: Admin = Depends(require_finance)) -> Admin:
    """Изменение тарифов и назначение: свежий код TOTP не старше 10 минут, как у остальных изменений раздела «finance»
    (docs/ADMIN.md, правило 5)."""
    if fresh_until(admin.session) is None:
        raise HTTPException(403, "reauth_required")
    return admin


class PlanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: StrictStr
    articles_per_month: StrictInt
    term_months: StrictInt


class PlanPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: StrictStr | None = None
    articles_per_month: StrictInt | None = None
    term_months: StrictInt | None = None
    active: StrictBool | None = None


class AssignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan_id: StrictStr
    started_on: StrictStr
    carry_over: StrictBool = True


def _reply(body, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=NO_STORE)


def _fail(db: Session, exc: sp.PackageError) -> JSONResponse:
    db.rollback()
    return _reply({"error": exc.code}, exc.status)


def _client_id(db: Session, raw: str):
    try:
        cid = sb.parse_id(raw)
    except sb.BaselineError:
        return None
    return cid if db.scalar(select(Client.id).where(Client.id == cid)) is not None else None


def _uuid(raw: str):
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


@admin_router.get("/tariffs")
def tariffs_get(admin: Admin = Depends(require_finance), db: Session = Depends(get_db)):
    return _reply({"plans": sp.plans(db)})


@admin_router.post("/tariffs")
def tariffs_create(body: PlanIn, admin: Admin = Depends(require_finance_fresh), db: Session = Depends(get_db)):
    try:
        plan = sp.create_plan(db, admin.user, body.title, body.articles_per_month, body.term_months)
        access.audit(db, admin.user, "tariff.create", object_id=plan.id, articles_per_month=plan.articles_per_month,
                     term_months=plan.term_months)
        db.commit()
    except sp.PackageError as exc:
        return _fail(db, exc)
    return _reply({"plan": sp.plan_view(plan), "plans": sp.plans(db)}, 201)


@admin_router.patch("/tariffs/{plan_id}")
def tariffs_update(plan_id: str, body: PlanPatch, admin: Admin = Depends(require_finance_fresh),
                   db: Session = Depends(get_db)):
    pid = _uuid(plan_id)
    if pid is None:
        return _reply({"error": "not_found"}, 404)
    try:
        plan = sp.update_plan(db, pid, **body.model_dump(exclude_unset=True))
        access.audit(db, admin.user, "tariff.update", object_id=plan.id, articles_per_month=plan.articles_per_month,
                     term_months=plan.term_months, active=plan.active)
        db.commit()
    except sp.PackageError as exc:
        return _fail(db, exc)
    return _reply({"plan": sp.plan_view(plan), "plans": sp.plans(db)})


@admin_router.get("/clients/{client_id}/package")
def package_get(client_id: str, admin: Admin = Depends(require_finance), db: Session = Depends(get_db)):
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    return _reply(sp.admin_view(db, cid))


@admin_router.put("/clients/{client_id}/package")
def package_assign(client_id: str, body: AssignIn, admin: Admin = Depends(require_finance_fresh),
                   db: Session = Depends(get_db)):
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    plan_id = _uuid(body.plan_id)
    try:
        if not _DATE.fullmatch(body.started_on):
            raise ValueError
        started = date.fromisoformat(body.started_on)
    except ValueError:
        return _reply({"error": "bad_start"}, 422)
    try:
        pkg, carried = sp.assign(db, cid, admin.user, plan_id, started, body.carry_over)
        access.audit(db, admin.user, "package.assign", object_id=cid, package=str(pkg.id), plan=str(pkg.plan_id),
                     started_on=pkg.started_on.isoformat(), carried=carried)
        db.commit()
    except sp.PackageError as exc:
        return _fail(db, exc)
    return _reply(sp.admin_view(db, cid), 201)


@admin_router.post("/clients/{client_id}/package/end")
def package_end(client_id: str, admin: Admin = Depends(require_finance_fresh), db: Session = Depends(get_db)):
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    try:
        pkg = sp.end(db, cid)
        access.audit(db, admin.user, "package.end", object_id=cid, package=str(pkg.id))
        db.commit()
    except sp.PackageError as exc:
        return _fail(db, exc)
    return _reply(sp.admin_view(db, cid))


@client_router.get("")
def package_mine(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return _reply(sp.client_view(db, cur.client.id))


@client_router.get("/history")
def package_history(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0, le=100000),
                    cur: Current = Depends(current), db: Session = Depends(get_db)):
    return _reply(sp.history(db, cur.client.id, limit, offset))
