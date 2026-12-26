"""Явная группировка сайтов для финансовых отчетов. Связь подтверждает сотрудник, права она не дает."""
import re
import uuid
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import access, domain_moves, hidden_projects
from echo_api.admin_routes import Admin, require_admin
from echo_api.database import get_db
from echo_api.finance import commerce, payments
from echo_api.finance.org_models import Organization, OrganizationLink
from echo_api.finance.payment_routes import require_finance, require_finance_fresh
from echo_api.models import Client, PlatformAuditLog, ServicePackage, Site, now

router = APIRouter(prefix="/api/admin/finance/organizations", dependencies=[Depends(require_admin)])


class CreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: StrictStr = Field(max_length=100)


class LinkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    organization_id: uuid.UUID | None
    expected_link_id: uuid.UUID | None
    confirmed: StrictBool


class RenameIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: StrictStr = Field(max_length=100)
    expected_version: StrictStr | None


def _label(raw: str) -> str:
    """Короткая внутренняя метка. Не принимаем адреса, телефоны, ссылки и реквизиты."""
    label = re.sub(" +", " ", raw.strip(" "))
    if (not re.fullmatch(r"[а-яА-Я\u0401\u0451a-zA-Z][а-яА-Я\u0401\u0451a-zA-Z0-9 -]{1,47}", label)
            or sum(c.isdigit() for c in label) > 4):
        raise HTTPException(422, "invalid_organization_label")
    return label


def _secret(db: Session) -> set[uuid.UUID]:
    """Организации, где были только скрытые от этого сотрудника проекты: название назвало бы их владельца."""
    hidden = hidden_projects.of(db)
    if not hidden:
        return set()
    links = select(OrganizationLink.organization_id).distinct()
    return set(db.scalars(links.where(OrganizationLink.client_id.in_(hidden)), execution_options=hidden_projects.SEE)
               ) - set(db.scalars(links))


def _view(db: Session) -> dict:
    """Состав и ежемесячные суммы на сегодня. Цена без договора и не указанная цена различаются через active."""
    today = payments.today()
    # Не используем имена владельцев, их почту или контактные поля даже как подсказку для группировки.
    rows = db.execute(select(Client.id, Client.name, Client.slug, Client.status, Client.site_off_at,
                             Site.url, ServicePackage)
                      .select_from(Client)
                      .outerjoin(Site, Site.client_id == Client.id)
                      .outerjoin(ServicePackage, (ServicePackage.client_id == Client.id)
                                 & ServicePackage.closed_at.is_(None))
                      .where(Client.internal.is_(False), Client.status.is_distinct_from("deleted"))
                      .order_by(Client.name, Client.id)).all()
    ids = [r[0] for r in rows]
    periods = payments.live_periods(db, ids, paid_by=today) if ids else {}
    links = list(db.scalars(select(OrganizationLink).where(OrganizationLink.client_id.in_(ids))
                            .order_by(OrganizationLink.started_at.desc(), OrganizationLink.id))) if ids else []
    versions = dict(db.execute(select(PlatformAuditLog.object_id, func.max(PlatformAuditLog.id))
                               .where(PlatformAuditLog.action.in_(("organization.create", "organization.rename")))
                               .group_by(PlatformAuditLog.object_id)).all())
    organizations = {
        org.id: {"id": str(org.id), "label": org.label,
                 "version": str(versions[str(org.id)]) if str(org.id) in versions else None,
                 "sites": 0, "covered_today": 0,
                 "mrr_minor": None, "price_missing": 0}
        for org in db.scalars(select(Organization).where(Organization.id.not_in(_secret(db)))
                              .order_by(Organization.label_key, Organization.id))
    }
    current = {link.client_id: link for link in links if link.ended_at is None}
    projects = []
    unissued = domain_moves.unissued_ids(db)
    for cid, name, slug, status, off, url, pkg in rows:
        active = cid not in unissued and commerce.live_contract(pkg, status, False, off, today)
        covered = active and commerce.row(pkg, False, status, periods.get(cid, []), today)["finance_status"] in (
            "paid", "expiring")
        price = pkg.price_minor if active else None
        link = current.get(cid)
        if link:
            group = organizations[link.organization_id]
            group["sites"] += 1
            group["covered_today"] += int(covered)
            if price is not None:
                group["mrr_minor"] = (group["mrr_minor"] or 0) + price
            elif active:
                group["price_missing"] += 1
        projects.append({"id": str(cid), "name": name, "slug": slug, "site_url": url,
                         "organization_id": str(link.organization_id) if link else None,
                         "link_id": str(link.id) if link else None, "active": active,
                         "covered": covered, "mrr_minor": price})
    history = [{"client_id": str(link.client_id), "organization_id": str(link.organization_id),
                "started_at": link.started_at.isoformat(),
                "ended_at": link.ended_at.isoformat() if link.ended_at is not None else None} for link in links]
    return {"today": today.isoformat(), "organizations": list(organizations.values()),
            "projects": projects, "history": history}


@router.get("")
def organizations(admin: Admin = Depends(require_finance), db: Session = Depends(get_db)):
    return _view(db)


@router.post("", status_code=201)
def create(body: CreateIn, admin: Admin = Depends(require_finance_fresh), db: Session = Depends(get_db)):
    label = _label(body.label)
    group = Organization(label=label, label_key=label.casefold())
    db.add(group)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "organization_exists") from None
    access.audit(db, admin.user, "organization.create", group.id)
    db.flush()
    data = _view(db)
    db.commit()
    return data


@router.put("/{organization_id}")
def rename(organization_id: uuid.UUID, body: RenameIn, admin: Admin = Depends(require_finance_fresh),
           db: Session = Depends(get_db)):
    """Переименование без изменения связи проектов; журнал не содержит метку."""
    group = db.scalar(select(Organization).where(Organization.id == organization_id).with_for_update()
                      .execution_options(populate_existing=True))
    if group is None or group.id in _secret(db):
        raise HTTPException(404, "organization_not_found")
    version = db.scalar(select(func.max(PlatformAuditLog.id)).where(
        PlatformAuditLog.object_id == str(group.id),
        PlatformAuditLog.action.in_(("organization.create", "organization.rename"))))
    if (str(version) if version is not None else None) != body.expected_version:
        raise HTTPException(409, "organization_label_changed")
    label = _label(body.label)
    if group.label == label:
        raise HTTPException(409, "organization_label_unchanged")
    group.label, group.label_key = label, label.casefold()
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "organization_exists") from None
    access.audit(db, admin.user, "organization.rename", group.id)
    db.flush()
    data = _view(db)
    db.commit()
    return data


@router.put("/projects/{client_id}")
def assign(client_id: uuid.UUID, body: LinkIn, admin: Admin = Depends(require_finance_fresh),
           db: Session = Depends(get_db)):
    """Закрытие старой связи и открытие новой происходят в одной транзакции. Отвязка только закрывает связь."""
    if not body.confirmed:
        raise HTTPException(422, "confirmation_required")
    # Блокируем и проект без связи. Вторая вкладка обязана подтвердить новый состав после чужого изменения.
    client = db.scalar(select(Client).where(Client.id == client_id).with_for_update()
                       .execution_options(populate_existing=True))
    if not client or client.internal or client.status == "deleted":
        raise HTTPException(404, "project_not_found")
    previous = db.scalar(select(OrganizationLink).where(
        OrganizationLink.client_id == client_id, OrganizationLink.ended_at.is_(None)).with_for_update())
    if (previous.id if previous else None) != body.expected_link_id:
        raise HTTPException(409, "organization_changed")
    target = body.organization_id
    if target == (previous.organization_id if previous else None):
        raise HTTPException(409, "organization_unchanged")
    if target is not None and (db.get(Organization, target) is None or target in _secret(db)):
        raise HTTPException(404, "organization_not_found")
    at = now()
    if previous:
        at = max(at, previous.started_at + timedelta(microseconds=1))
        previous.ended_at = at
        db.flush()  # освободить уникальное место открытой связи до вставки
        access.audit(db, admin.user, "organization.unlink", previous.id)
    if target is not None:
        link = OrganizationLink(client_id=client_id, organization_id=target, started_at=at)
        db.add(link)
        db.flush()
        access.audit(db, admin.user, "organization.link", link.id)
    data = _view(db)
    db.commit()
    return data
