"""Тарифы и пакет услуги (Issue #601, B14.5, решение 145 предв.): справочник тарифов и назначение клиенту в админке,
учет пакета по месяцам в кабинете клиента (только чтение). Назначает раздел «service_packages», справочник меняет
«tariffs», «finance» может и то и другое (Issue #1671); обычному админу все три по умолчанию закрыты. Тариф клиент не
выбирает и не меняет. Цен в ответах кабинета нет. Журнал платформы: tariff.create, tariff.update, package.assign,
package.end; только id, числа и дата, без названий и текстов.
Повторный вход для изменений не нужен (ADMIN.md, правило 5).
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
from echo_api.admin_routes import Admin, fresh_until, require_admin, require_section, require_super
from echo_api.api_routes import Current, current
from echo_api.database import get_db
from echo_api.models import Client, now
from echo_api.route_tools import client_id_or_none, reply

admin_router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])
client_router = APIRouter(prefix="/api/package")
require_packages = require_section("finance", "service_packages")
require_tariffs = require_section("finance", "tariffs")
require_plans = require_section("finance", "service_packages", "tariffs")  # список нужен и назначать, и менять
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")  # только ASCII-цифры: ISO-недели и другие формы не принимаются


def require_packages_fresh(admin: Admin = Depends(require_packages)) -> Admin:
    """Назначить, продлить, приостановить, снять."""
    if fresh_until(admin.session) is None:
        raise HTTPException(403, "reauth_required")
    return admin


def require_tariffs_fresh(admin: Admin = Depends(require_tariffs)) -> Admin:
    """Создать или изменить тариф в справочнике."""
    if fresh_until(admin.session) is None:
        raise HTTPException(403, "reauth_required")
    return admin


class PlanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: StrictStr
    articles_per_month: StrictInt
    term_months: StrictInt
    price_minor: StrictInt | None = None  # цена в месяц в копейках, решение 945


class PlanPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: StrictStr | None = None
    articles_per_month: StrictInt | None = None
    term_months: StrictInt | None = None
    active: StrictBool | None = None
    price_minor: StrictInt | None = None  # передан null: цена снимается


class AssignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan_id: StrictStr
    started_on: StrictStr
    carry_over: StrictBool = True
    # решение 945: вид пакета, цена в месяц (не передана: из тарифа), срок месяцами или датой последнего дня, условия
    kind: StrictStr = "paid"
    price_minor: StrictInt | None = None
    months: StrictInt | None = None
    ends_on: StrictStr | None = None
    note: StrictStr | None = None


class ExtendIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    months: StrictInt | None = None
    days: StrictInt | None = None
    until: StrictStr | None = None
    reason: StrictStr | None = None


class ReasonIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: StrictStr


class InternalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    internal: StrictBool


def _day(raw: str | None, code: str):
    """Дата ГГГГ-ММ-ДД или None; иначе PackageError(code)."""
    if raw is None:
        return None
    try:
        if not _DATE.fullmatch(raw):
            raise ValueError
        return date.fromisoformat(raw)
    except ValueError:
        raise sp.PackageError(code) from None


def _reason(raw) -> str:
    text = " ".join((raw or "").split()) if isinstance(raw, str) else ""
    if not 1 <= len(text) <= 500 or any(ord(c) < 32 for c in text):
        raise sp.PackageError("bad_reason")
    return text


def _fail(db: Session, exc: sp.PackageError) -> JSONResponse:
    db.rollback()
    return reply({"error": exc.code}, exc.status)


def _locked(db: Session, raw: str) -> Client:
    try:
        cid = sb.parse_id(raw)
    except sb.BaselineError:
        raise sp.PackageError("not_found", 404) from None
    client = db.scalar(select(Client).where(Client.id == cid).with_for_update())
    if client is None:
        raise sp.PackageError("not_found", 404)
    return client


def _uuid(raw: str):
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


@admin_router.get("/tariffs")
def tariffs_get(admin: Admin = Depends(require_plans), db: Session = Depends(get_db)):
    return reply({"plans": sp.plans(db)})


@admin_router.post("/tariffs")
def tariffs_create(body: PlanIn, admin: Admin = Depends(require_tariffs_fresh), db: Session = Depends(get_db)):
    try:
        plan = sp.create_plan(db, admin.user, body.title, body.articles_per_month, body.term_months, body.price_minor)
        access.audit(db, admin.user, "tariff.create", object_id=plan.id, articles_per_month=plan.articles_per_month,
                     term_months=plan.term_months)
        db.commit()
    except sp.PackageError as exc:
        return _fail(db, exc)
    return reply({"plan": sp.plan_view(plan), "plans": sp.plans(db)}, 201)


@admin_router.patch("/tariffs/{plan_id}")
def tariffs_update(plan_id: str, body: PlanPatch, admin: Admin = Depends(require_tariffs_fresh),
                   db: Session = Depends(get_db)):
    pid = _uuid(plan_id)
    if pid is None:
        return reply({"error": "not_found"}, 404)
    try:
        plan = sp.update_plan(db, pid, **body.model_dump(exclude_unset=True))
        access.audit(db, admin.user, "tariff.update", object_id=plan.id, articles_per_month=plan.articles_per_month,
                     term_months=plan.term_months, active=plan.active,
                     price_changed="price_minor" in body.model_fields_set)
        db.commit()
    except sp.PackageError as exc:
        return _fail(db, exc)
    return reply({"plan": sp.plan_view(plan), "plans": sp.plans(db)})


@admin_router.get("/clients/{client_id}/package")
def package_get(client_id: str, admin: Admin = Depends(require_packages), db: Session = Depends(get_db)):
    cid = client_id_or_none(db, client_id)
    if cid is None:
        return reply({"error": "not_found"}, 404)
    return reply(sp.admin_view(db, cid))


@admin_router.put("/clients/{client_id}/package")
def package_assign(client_id: str, body: AssignIn, admin: Admin = Depends(require_packages_fresh),
                   db: Session = Depends(get_db)):
    cid = client_id_or_none(db, client_id)
    if cid is None:
        return reply({"error": "not_found"}, 404)
    plan_id = _uuid(body.plan_id)
    try:
        if not _DATE.fullmatch(body.started_on):
            raise ValueError
        started = date.fromisoformat(body.started_on)
    except ValueError:
        return reply({"error": "bad_start"}, 422)
    try:
        price = body.price_minor if "price_minor" in body.model_fields_set else sp._FROM_PLAN
        pkg, carried = sp.assign(db, cid, admin.user, plan_id, started, body.carry_over, kind=body.kind,
                                 price_minor=price, months=body.months, ends_on=_day(body.ends_on, "bad_end"),
                                 note=body.note)
        access.audit(db, admin.user, "package.assign", object_id=cid, package=str(pkg.id), plan=str(pkg.plan_id),
                     started_on=pkg.started_on.isoformat(), carried=carried, kind=pkg.kind)
        db.commit()
    except sp.PackageError as exc:
        return _fail(db, exc)
    return reply(sp.admin_view(db, cid), 201)


@admin_router.post("/clients/{client_id}/package/extend")
def package_extend(client_id: str, body: ExtendIn, admin: Admin = Depends(require_packages_fresh),
                   db: Session = Depends(get_db)):
    """Продлить открытый пакет на месяцы, дни или до даты (решение 945)."""
    cid = client_id_or_none(db, client_id)
    if cid is None:
        return reply({"error": "not_found"}, 404)
    try:
        reason = None if body.reason is None else _reason(body.reason)
        pkg = sp.extend(db, cid, admin.user, months=body.months, days=body.days, until=_day(body.until, "bad_extend"),
                        reason=reason)
        access.audit(db, admin.user, "package.extend", object_id=cid, package=str(pkg.id),
                     ends_on=sp.last_day(pkg).isoformat())
        db.commit()
    except sp.PackageError as exc:
        return _fail(db, exc)
    return reply(sp.admin_view(db, cid))


@admin_router.get("/clients/{client_id}/package/history")
def package_changes(client_id: str, admin: Admin = Depends(require_packages), db: Session = Depends(get_db)):
    """История изменений тарифа клиента (решение 945) с ценами и причинами."""
    cid = client_id_or_none(db, client_id)
    if cid is None:
        return reply({"error": "not_found"}, 404)
    return reply({"events": sp.changes(db, cid, money=True)})


@admin_router.post("/clients/{client_id}/service/suspend")
def service_suspend(client_id: str, body: ReasonIn, admin: Admin = Depends(require_packages_fresh),
                    db: Session = Depends(get_db)):
    """Приостановить обслуживание (решение 945): client.status suspended, как прежний маршрут статуса (решение 72);
    действие на фоновые процессы задает service_hold (ступень light). Причина в историю тарифа, не в журнал."""
    try:
        reason = _reason(body.reason)
        client = _locked(db, client_id)
        if client.status in ("suspended", "closed", "deleted"):
            raise sp.PackageError("status_" + client.status, 409)
        before = client.status
        client.status, client.status_changed_at = "suspended", now()
        sp.record(db, client.id, "suspend", admin.user, sp.open_package(db, client.id), reason)
        access.audit(db, admin.user, "client.status", client.id, before=before, after="suspended")
        db.commit()
    except sp.PackageError as exc:
        return _fail(db, exc)
    return reply(sp.admin_view(db, client.id))


@admin_router.post("/clients/{client_id}/service/resume")
def service_resume(client_id: str, body: ReasonIn, admin: Admin = Depends(require_packages_fresh),
                   db: Session = Depends(get_db)):
    """Возобновить обслуживание: снять suspended (статус становится не задан). Ответ несет число дней приостановки
    (`paused_days`), экран предлагает продлить пакет на них; автоматически сроки не сдвигаются (решение 945)."""
    try:
        reason = _reason(body.reason)
        client = _locked(db, client_id)
        if client.status != "suspended":
            raise sp.PackageError("not_suspended", 409)
        since = client.status_changed_at
        client.status, client.status_changed_at = None, now()
        paused = max(0, (sp.today() - sp.local_day(since)).days) if since else None
        sp.record(db, client.id, "resume", admin.user, sp.open_package(db, client.id), reason, paused_days=paused)
        access.audit(db, admin.user, "client.status", client.id, before="suspended", after=None)
        db.commit()
    except sp.PackageError as exc:
        return _fail(db, exc)
    return reply(dict(sp.admin_view(db, client.id), paused_days=paused))


@admin_router.post("/clients/{client_id}/internal")
def client_internal(client_id: str, body: InternalIn, admin: Admin = Depends(require_super),
                    db: Session = Depends(get_db)):
    """Отметить клиента внутренним проектом или снять отметку (решение 945): только super_admin,
    отметка убирает клиента из выручки. Отметить нельзя при открытом платном или пробном пакете: сначала заменить
    его бесплатным, чтобы история цены не пропала молча."""
    if fresh_until(admin.session) is None:
        return reply({"error": "reauth_required"}, 403)
    try:
        client = _locked(db, client_id)
        if client.internal == body.internal:
            raise sp.PackageError("internal_unchanged", 409)
        if body.internal and client.hidden:
            raise sp.PackageError("internal_hidden", 409)  # в нашем проекте работает команда
        pkg = sp.open_package(db, client.id, lock=True)
        if body.internal and pkg is not None and pkg.kind != "free":
            raise sp.PackageError("internal_needs_free", 409)
        client.internal = body.internal
        sp.record(db, client.id, "internal_on" if body.internal else "internal_off", admin.user, pkg)
        access.audit(db, admin.user, "client.internal", client.id, internal=body.internal)
        db.commit()
    except sp.PackageError as exc:
        return _fail(db, exc)
    return reply(sp.admin_view(db, client.id))


@admin_router.post("/clients/{client_id}/package/activate")
def package_activate(client_id: str, admin: Admin = Depends(require_packages_fresh), db: Session = Depends(get_db)):
    """«Активировать» тариф из приглашения с началом «после активации» (решение 945, п. 7): пакет по условиям
    приглашения с сегодняшнего дня по Москве."""
    from echo_api import client_invites as ci

    cid = client_id_or_none(db, client_id)
    if cid is None:
        return reply({"error": "not_found"}, 404)
    try:
        grant = ci.activate(db, cid, admin.user)
        pkg = sp.open_package(db, cid)
        access.audit(db, admin.user, "package.assign", object_id=cid, package=str(pkg.id), plan=str(pkg.plan_id),
                     started_on=pkg.started_on.isoformat(), carried=0, kind=pkg.kind, invite=str(grant.id))
        db.commit()
    except ci.InviteError as exc:
        db.rollback()
        return reply({"error": exc.code}, exc.status)
    return reply(sp.admin_view(db, cid), 201)


@admin_router.post("/clients/{client_id}/package/end")
def package_end(client_id: str, admin: Admin = Depends(require_packages_fresh), db: Session = Depends(get_db)):
    cid = client_id_or_none(db, client_id)
    if cid is None:
        return reply({"error": "not_found"}, 404)
    try:
        pkg = sp.end(db, cid, admin.user)
        access.audit(db, admin.user, "package.end", object_id=cid, package=str(pkg.id))
        db.commit()
    except sp.PackageError as exc:
        return _fail(db, exc)
    return reply(sp.admin_view(db, cid))


@client_router.get("")
def package_mine(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return reply(sp.client_view(db, cur.client.id))


@client_router.get("/history")
def package_history(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0, le=100000),
                    cur: Current = Depends(current), db: Session = Depends(get_db)):
    return reply(sp.history(db, cur.client.id, limit, offset))
