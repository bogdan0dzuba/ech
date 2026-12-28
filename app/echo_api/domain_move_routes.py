"""Новый сайт действующего владельца. Подготовка дает только карточку для учета нового договора."""
import re
import uuid
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr
from sqlalchemy import String, func, or_, select, type_coerce
from sqlalchemy.orm import Session

from echo_api import (
    access,
    auth_service,
    client_slug,
    domain_moves,
    hidden_projects,
    projects,
    service_activation,
    service_hold,
    work_access,
)
from echo_api.admin_routes import Admin, fresh_until, require_admin, require_section
from echo_api.api_routes import bad_url, normalize_site_url
from echo_api.audit_service import display_domain
from echo_api.database import get_db
from echo_api.domain_moves import ACTIVATE, CANCEL, PREPARE
from echo_api.domain_moves import digest as _digest
from echo_api.models import AccessGrant, AppUser, Client, DeletionRequest, Membership, PlatformAuditLog, Site

router = APIRouter(prefix="/api/admin/clients/{client_id}/domain-move", dependencies=[
    # след просмотра пишет последняя проверка: без права «Финансы» отказ не просмотр
    Depends(require_admin), Depends(require_section("clients", trace=False)), Depends(require_section("finance")),
])


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_url: StrictStr = Field(max_length=300)
    url: StrictStr = Field(max_length=300)
    confirmed: StrictBool


class Preparation(Confirmation):
    reason: Literal["relocation", "correction", "new_site"]


class Decision(Confirmation):
    project_id: uuid.UUID


class Cancellation(Decision):
    cancel_reason: Literal["client_request", "duplicate", "error", "other"] = "other"


def _fresh(admin: Admin = Depends(require_admin)):
    if fresh_until(admin.session) is None:
        raise HTTPException(403, "reauth_required")
    return admin


def _url(raw: str) -> str:
    # Не превращаем адрес страницы, ссылку с ключом, логином или портом в подтверждение другого адреса.
    if not re.fullmatch(r"(?:https?://)?[^/:@?#\\\s\x00-\x1f]+/?", raw.strip(), flags=re.IGNORECASE):
        raise HTTPException(422, "bad_url")
    try:
        url = normalize_site_url(raw)
    except ValueError as e:
        raise bad_url(e) from None
    host = url.removeprefix("https://")
    if (len(host) > projects.MAX_NAME or host.rsplit(".", 1)[-1].isdigit()
            or any(label.startswith("-") or label.endswith("-") for label in host.split("."))):
        raise HTTPException(422, "bad_url")
    return url


def _pending(db, source_id, *, allow_orphan=True):
    match = PlatformAuditLog.detail["client_id"].as_string() == str(source_id)
    if allow_orphan:
        # После client_delete.apply связь с источником стерта. Только для пустого detail
        # находим незавершенную подготовку по номеру самой новой карточки.
        match = or_(match, (PlatformAuditLog.object_id == str(source_id)) & (PlatformAuditLog.detail == {}))
    query = domain_moves.open_preparations().where(match)
    rows = db.scalars(query).all()
    if len(rows) > 1:
        raise HTTPException(409, "project_unavailable")
    return rows[0] if rows else None


def _get(db, query, lock):
    return db.scalar(query.with_for_update().execution_options(populate_existing=True) if lock else query)


def _source(db, cid, *, lock, allow_deleted=False):
    source = _get(db, select(Client).where(Client.id == cid), lock)
    if source is None or source.status == "deleted":
        if allow_deleted and _pending(db, cid, allow_orphan=False):
            return None, None
        raise HTTPException(404, "not_found")
    site = _get(db, select(Site).where(Site.client_id == cid), lock)
    return source, site


def _owner(db, cid, *, lock):
    ids = list(db.scalars(select(Membership.user_id).where(Membership.client_id == cid, Membership.role == "owner")))
    if len(ids) != 1:
        return None
    query = select(AppUser).where(AppUser.id == ids[0], AppUser.disabled_at.is_(None),
                                  AppUser.platform_role == "client")
    if lock:  # человек под FOR NO KEY UPDATE: почему, сказано в db_locks
        query = query.with_for_update(key_share=True).execution_options(populate_existing=True)
    return db.scalar(query)


def _eligible(db, source, site, owner, event):
    if not owner or not site or source.internal:
        return False
    if event and (event.detail.get("owner_id") != str(owner.id)
                  or event.detail.get("source_stamp") != _digest(site.id, site.url)):
        return False
    deleting = select(DeletionRequest.id).where(DeletionRequest.client_id == source.id,
                                                DeletionRequest.status.in_(("new", "approved")))
    return db.scalar(deleting.limit(1)) is None


def _display(url, key="display_url"):
    host = urlsplit(url).hostname
    if not host or "xn--" not in host:
        return {}
    shown = display_domain(host)
    return {key: url.replace(host, shown, 1)} if shown != host else {}


def _target(db, event, *, lock):
    """Имя не доказывает право. Измененная карточка остается доступной для отмены только по номеру."""
    project = _get(db, select(Client).where(Client.id == uuid.UUID(event.object_id)), lock)
    url = ""
    # Название здесь это адрес нового сайта и часть отпечатка: нужно как введено, а не как показывается.
    name = project and db.scalar(select(type_coerce(Client.name, String)).where(Client.id == project.id))
    if (project and not project.internal and project.status != "deleted"
            and event.detail.get("target_stamp") == _digest(project.id, project.slug, name)):
        url = "https://" + name
    return project, {"id": event.object_id, "url": url, **_display(url)}


def _clean(db, project):
    # Полный перечень зависимостей проекта в открытой схеме проверяет тест MERGE_RULES.
    # До выдачи допустимы только договор и история тарифа. В частности, никаких чужих участников,
    # ответов на бриф, подключений, сайта, приглашений и следов старого кабинета.
    if any((project.contact_name, project.contact_email, project.contact_phone, project.contact_updated_at)):
        return False
    checks = [
        select(AccessGrant.id).where(AccessGrant.invited_client_id == project.id).exists(),
        select(PlatformAuditLog.id).where(PlatformAuditLog.object_id == str(project.id),
                                          PlatformAuditLog.action.in_(("client.prepare", "client.claimed"))).exists(),
    ]
    for name in auth_service.MERGE_RULES:
        if name in ("service_package", "service_package_event"):
            continue
        checks.append(auth_service.client_rows(name, project.id))
    return not db.scalar(select(or_(*checks)))


def _limit_error(db, owner, url, *, exclude=None):
    pending = domain_moves.reservations(db, owner.id, exclude=exclude)
    # Общий сайт команды запрещает только новый переход, подготовленный раньше назначения завершается.
    if url and (projects.existing_site(db, owner, url) or (exclude is None and projects.team_site(db, owner, url)) or
                any(e.detail.get("host_stamp") == _digest(projects._host(url)) for e in pending)):
        return "project_exists"
    owned = db.scalar(select(func.count()).select_from(Membership).where(
        Membership.user_id == owner.id, Membership.role == "owner"), execution_options=hidden_projects.SEE)
    return "project_limit" if owned + len(pending) >= projects.MAX_OWNED else None


def _locked(db, cid, body, *, cancel=False):
    if not body.confirmed:
        raise HTTPException(422, "confirmation_required")
    if not cancel and not work_access.enforcing():
        raise HTTPException(409, "mode_changed")
    # Как при создании проектов и смене сайта: сначала строка человека. Другой исходный проект
    # того же владельца ждет, затем заново проверяет домен и лимит, включая открытые подготовки.
    owner = None if cancel else _owner(db, cid, lock=True)
    source, site = _source(db, cid, lock=True, allow_deleted=cancel)
    if body.expected_url != (site.url if site else ""):
        raise HTTPException(409, "source_changed")
    event = _pending(db, cid)
    if not cancel:
        if event and not event.detail:
            raise HTTPException(409, "project_unavailable")
        # Блокируем все строки, включая участников, чья роль могла стать owner во время ожидания.
        members = db.execute(select(Membership.user_id, Membership.role).where(
            Membership.client_id == cid).with_for_update()).all()
        owners = [uid for uid, role in members if role == "owner"]
        if not _eligible(db, source, site, owner, event) or owners != [owner.id]:
            raise HTTPException(409, "owner_unavailable")
    return owner, site, event


@router.get("")
def state(client_id: uuid.UUID, response: Response, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    source, site = _source(db, client_id, lock=False, allow_deleted=True)
    event = _pending(db, client_id)
    owner = _owner(db, client_id, lock=False)
    available = source is not None and work_access.enforcing() and _eligible(db, source, site, owner, event)
    pending = None
    if event:
        project, pending = _target(db, event, lock=False)
        available = (available and bool(pending["url"]) and _clean(db, project)
                     and _limit_error(db, owner, pending["url"], exclude=event.object_id) is None)
    elif available:
        available = _limit_error(db, owner, None) is None
    return {"available": available, "pending": pending, **_display(site.url if site else "", "source_display_url")}


@router.post("", status_code=201)
def prepare(client_id: uuid.UUID, body: Preparation, admin: Admin = Depends(_fresh), db: Session = Depends(get_db)):
    owner, site, event = _locked(db, client_id, body)
    if event:
        raise HTTPException(409, "domain_move_pending")
    url = _url(body.url)
    if error := _limit_error(db, owner, url):
        raise HTTPException(409, error)
    # Пока нет Site, фоновый обход не начнется даже после ввода оплаты.
    # новая карточка скрытого проекта тоже скрыта: иначе она назвала бы исходный
    target = Client(name=url.removeprefix("https://"), slug=auth_service._new_slug(db),
                    hidden=db.scalar(select(Client.hidden).where(Client.id == client_id)))
    db.add(target)
    db.flush()
    access.audit(db, admin.user, PREPARE, target.id, client_id=str(client_id), owner_id=str(owner.id),
                 reason=body.reason,
                 source_stamp=_digest(site.id, site.url),
                 target_stamp=_digest(target.id, target.slug, target.name), host_stamp=_digest(projects._host(url)))
    result = {"id": str(target.id), "url": url, **_display(url)}
    db.commit()
    return result


def _decision(db, admin, cid, body, *, cancel):
    owner, _, event = _locked(db, cid, body, cancel=cancel)
    if not event or event.object_id != str(body.project_id):
        raise HTTPException(409, "project_unavailable")
    target, result = _target(db, event, lock=True)
    # Если исходный клиент уже удален, от повторной отмены защищает блокировка целевой карточки.
    if cancel and (not target or not _pending(db, cid)):
        raise HTTPException(409, "project_unavailable")
    if body.url != result["url"]:
        raise HTTPException(409, "project_unavailable")
    if not cancel:
        if target and service_hold.service_hold(db, target.id) is not None:
            raise HTTPException(409, "service_hold")
        if not result["url"] or not _clean(db, target):
            raise HTTPException(409, "project_unavailable")
        if error := _limit_error(db, owner, body.url, exclude=event.object_id):
            raise HTTPException(409, error)
        if not work_access.activation_access(db, target.id):
            raise HTTPException(409, "payment_required")
        db.add(Site(client_id=target.id, url=body.url, engine="unknown"))
        db.add(Membership(client_id=target.id, user_id=owner.id, role="owner"))
        db.flush()
        access.audit(db, admin.user, ACTIVATE, event.object_id, client_id=str(cid), preparation=event.id,
                     client_approves=service_activation.client_approves(db, db.get(Client, cid)))
        db.flush()  # завершенная подготовка больше не блокирует автоматическое имя новой карточки
        client_slug.auto_assign(db, target.id, body.url)
    else:
        access.audit(db, admin.user, CANCEL, event.object_id, client_id=str(cid), preparation=event.id,
                     cancel_reason=body.cancel_reason)
    db.commit()
    return result


@router.post("/activate")
def activate(client_id: uuid.UUID, body: Decision, admin: Admin = Depends(_fresh), db: Session = Depends(get_db)):
    return _decision(db, admin, client_id, body, cancel=False)


@router.post("/cancel")
def cancel(client_id: uuid.UUID, body: Cancellation, admin: Admin = Depends(_fresh), db: Session = Depends(get_db)):
    return _decision(db, admin, client_id, body, cancel=True)
