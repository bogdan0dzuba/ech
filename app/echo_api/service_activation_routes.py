"""Управление назначением автопубликации в админке."""
from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import access, client_seat
from echo_api import service_activation as sa
from echo_api import service_package as sp
from echo_api.admin_routes import Admin
from echo_api.database import get_db
from echo_api.models import Client, ServicePlan, Site, now
from echo_api.package_routes import _DATE, _locked, require_packages, require_packages_fresh
from echo_api.publishing import content, service_publication
from echo_api.route_tools import NO_STORE, client_id_or_none

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_packages)])


def _lock(db, raw):
    """Блокировка публикатора раньше строки клиента, как у решения по статье: переключение и первое автоматическое
    принятие не создадут строку режима одновременно."""
    cid = client_id_or_none(db, raw)
    if cid is not None:
        content.lock_client(db, cid)
    return _locked(db, raw)


class ActivationBody(BaseModel):
    site_id: UUID
    package_id: UUID
    site_url: StrictStr
    enabled: StrictBool


def _view(db, cid):
    sites = db.scalars(select(Site).where(Site.client_id == cid).order_by(Site.id)).all()
    pkg = sp.open_package(db, cid)
    activation = sa.current(db, cid)
    site = sites[0] if sites else None
    reason = (sa.eligibility(db, cid, site.id, pkg.id, sp.today()) if site and pkg else
              "site_not_found" if not site else "paid_package_required")
    changed = bool(site) and sa.site_changed(db, cid, site)
    # строки нет: режим включен по умолчанию, reason говорит, чего не хватает; после смены адреса и у проекта,
    # переехавшего с выключенным режимом, его включает человек
    earlier = activation is None and not sa.by_default(db, db.get(Client, cid))
    enabled = activation.enabled if activation else not changed and not earlier
    if enabled and changed:
        reason = "site_changed"
    return {"site_id": str(site.id) if site else None, "package_id": str(pkg.id) if pkg else None,
            "sites": [{"id": str(s.id), "url": s.url} for s in sites], "enabled": enabled,
            "by_default": activation is None and not earlier, "earlier_client": earlier,
            "client_decides": not enabled and sa.client_decides(db, db.get(Client, cid)),
            # после выключения включить сможет только клиент: новый адрес подтверждают, не выключая режим
            "confirm_address": enabled and changed and client_seat.joined(db, cid) is not None,
            "site_changed": changed, "eligible": reason is None, "reason": reason}


@router.get("/clients/{client_id}/service-activation")
def get_activation(client_id: str, db: Session = Depends(get_db)):
    cid = client_id_or_none(db, client_id)
    if cid is None:
        raise HTTPException(404, "not_found")
    return JSONResponse(_view(db, cid), headers=NO_STORE)


@router.put("/clients/{client_id}/service-activation")
def put_activation(client_id: str, body: ActivationBody, admin: Admin = Depends(require_packages_fresh),
                   db: Session = Depends(get_db)):
    try:
        client = _lock(db, client_id)
    except sp.PackageError:
        raise HTTPException(404, "not_found") from None
    site = db.scalar(select(Site).where(Site.id == body.site_id, Site.client_id == client.id))
    pkg = sp.open_package(db, client.id, lock=True)
    if site is None or site.url != body.site_url or pkg is None or pkg.id != body.package_id:
        raise HTTPException(409, "assignment_changed")
    existing = sa.current(db, client.id)
    if (body.enabled and existing and existing.enabled and existing.site_url != site.url
            and client_seat.joined(db, client.id) is None):
        raise HTTPException(409, "site_changed")
    if body.enabled:
        if sa.client_decides(db, client):
            raise HTTPException(403, "client_decides")
        reason = sa.eligibility(db, client.id, site.id, pkg.id, sp.today(), lock=True)
        if reason:
            raise HTTPException(409, reason)
    sa.save(db, admin.user, client.id, site, pkg, body.enabled)
    if not body.enabled:
        service_publication.return_unsent(db, client.id, now())
    db.commit()
    return JSONResponse(_view(db, client.id), headers=NO_STORE)


class AutoPublishBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    site_id: UUID
    site_url: StrictStr


class PackageBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan_id: UUID
    expected_package_id: UUID | None
    started_on: StrictStr
    carry_over: StrictBool = True
    auto_publish: AutoPublishBody | None = None


def _package_view(db, cid):
    pkg = sp.open_package(db, cid)
    row = sp.package_row(pkg, admin=True) if pkg else None
    if row:
        row.pop("plan_id", None)
    plans = []
    for plan in db.scalars(select(ServicePlan).where(ServicePlan.active.is_(True)).order_by(ServicePlan.title)):
        item = sp.plan_view(plan)
        item.pop("price_minor", None)
        plans.append(item)
    # статей на сайте еще не было: срок нового тарифа начнет первая из них, дату начала выбирать не нужно
    return {"package": row, "plans": plans, "starts_with_article": not sp.site_published(db, cid)}


@router.get("/clients/{client_id}/service-package")
def get_package(client_id: str, db: Session = Depends(get_db)):
    cid = client_id_or_none(db, client_id)
    if cid is None:
        raise HTTPException(404, "not_found")
    return JSONResponse(_package_view(db, cid), headers=NO_STORE)


@router.put("/clients/{client_id}/service-package")
def assign_package(client_id: str, body: PackageBody, admin: Admin = Depends(require_packages_fresh),
                   db: Session = Depends(get_db)):
    try:
        client = _lock(db, client_id)
        if not body.carry_over:
            raise HTTPException(422, "carry_required")
        if not _DATE.fullmatch(body.started_on):
            raise ValueError
        started = date.fromisoformat(body.started_on)
        current = sp.open_package(db, client.id, lock=True)
        if (current.id if current else None) != body.expected_package_id:
            raise HTTPException(409, "assignment_changed")
        if current and current.plan_id == body.plan_id and (
                current.awaits_first_article or current.started_on == started):
            raise HTTPException(409, "package_unchanged")
        pkg, carried = sp.assign(db, client.id, admin.user, body.plan_id, started, body.carry_over)
        if body.auto_publish is not None:
            site = db.scalar(select(Site).where(
                Site.id == body.auto_publish.site_id, Site.client_id == client.id).with_for_update())
            if site is None or site.url != body.auto_publish.site_url:
                raise HTTPException(409, "assignment_changed")
            if sa.client_decides(db, client):
                raise HTTPException(403, "client_decides")
            activation = db.get(sa.ServiceActivation, client.id)
            if activation and activation.enabled and sa.site_changed(db, client.id, site):
                raise HTTPException(409, "site_changed")
            reason = sa.eligibility(db, client.id, site.id, pkg.id, sp.today(), lock=True)
            if reason:
                raise HTTPException(409, reason)
            sa.save(db, admin.user, client.id, site, pkg, True)
        access.audit(db, admin.user, "package.assign", object_id=client.id, package=str(pkg.id),
                     plan=str(pkg.plan_id), started_on=pkg.started_on.isoformat(), carried=carried, kind=pkg.kind)
        db.commit()
    except ValueError:
        db.rollback()
        raise HTTPException(422, "bad_start") from None
    except sp.PackageError as exc:
        db.rollback()
        raise HTTPException(exc.status, exc.code) from None
    except HTTPException:
        db.rollback()
        raise
    return JSONResponse(_package_view(db, client.id), headers=NO_STORE)
