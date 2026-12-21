"""Передача проекта между сотрудниками сопровождения без изменения подключений."""
import re
import uuid

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import access, domain_moves, projects, site_probe
from echo_api import access_invites as invites
from echo_api.admin_routes import Admin, fresh_until, require_super
from echo_api.database import get_db
from echo_api.models import (
    AppUser,
    AuditLog,
    Client,
    Connection,
    DeletionRequest,
    Membership,
    PlatformAuditLog,
    Site,
    SupportSession,
    now,
)

router = APIRouter()


class Handoff(BaseModel):
    model_config = ConfigDict(extra="forbid")
    domain: str = Field(min_length=1, max_length=255)
    from_user_id: uuid.UUID
    to_user_id: uuid.UUID


def _host(url):
    return invites._domain(url).removeprefix("www.")


def _deny(code="project_unavailable"):
    raise HTTPException(409, code)


def _domain(raw):
    # Принимаем только явно указанный хост, без пути, порта и учетных данных.
    if not re.fullmatch(r"[\w.-]+", raw.strip()) or "." not in raw:
        raise HTTPException(422, "bad_domain")
    try:
        return _host(raw.strip())
    except (ValueError, UnicodeError):
        raise HTTPException(422, "bad_domain") from None


def _has_provenance(db, client_id, domain, owner_id):
    """Проверяем исходное подключение и непрерывную цепочку передач по журналу."""
    domains = (domain, "www." + domain)
    proof = select(invites._inv.c.created_by, invites._inv.c.created_at, invites._step.c.provider).join(
        invites._step, invites._step.c.invite_id == invites._inv.c.id
    ).where(invites._inv.c.client_id == client_id, invites._inv.c.domain.in_(domains),
            invites._inv.c.created_by.is_not(None), invites._step.c.status == "connected")
    origins = db.execute(proof).all()
    if not origins:
        return False
    connections = list(db.scalars(select(Connection).where(Connection.client_id == client_id)
                                  .with_for_update().execution_options(populate_existing=True)))
    providers = {c.provider for c in connections if c.delegated_domain and _host(c.delegated_domain) == domain}
    events = list(db.scalars(select(PlatformAuditLog).where(
        PlatformAuditLog.action == "project.handoff", PlatformAuditLog.object_id == str(client_id)
    ).order_by(PlatformAuditLog.id)))
    stamp = domain_moves.digest(domain)
    for origin, created_at, provider in origins:
        if provider not in providers:
            continue
        current = str(origin)
        for event in events:
            if event.created_at < created_at or event.detail.get("domain_stamp") != stamp:
                continue
            if event.detail.get("from_user_id") == current:
                current = event.detail.get("to_user_id")
        if current == str(owner_id):
            return True
    return False


def _locked(db, client_id, body):
    if body.from_user_id == body.to_user_id:
        _deny("same_user")
    expected = _domain(body.domain)
    client = db.scalar(select(Client).where(Client.id == client_id).with_for_update(key_share=True)
                       .execution_options(populate_existing=True))
    if not client or client.internal or client.status == "deleted":
        _deny()
    # Порядок блокировок совпадает с выпуском и возвратом OAuth: приглашение, сайт, членство.
    db.execute(select(invites._inv.c.id).where(invites._inv.c.client_id == client_id).with_for_update()).all()
    site = db.scalar(select(Site).where(Site.client_id == client_id).with_for_update()
                     .execution_options(populate_existing=True))
    platform_hosts = {h.removeprefix("www.") for h in site_probe.OWN_STATIC_SITES}
    if not site or _host(site.url) != expected or expected in platform_hosts:
        _deny("site_changed")
    users = list(db.scalars(select(AppUser).where(AppUser.id.in_((body.from_user_id, body.to_user_id)))
                            .order_by(AppUser.id).with_for_update().execution_options(populate_existing=True)))
    if len(users) != 2 or any(u.platform_role != "admin" or u.disabled_at is not None for u in users):
        _deny("staff_unavailable")
    members = list(db.scalars(select(Membership).where(Membership.client_id == client_id)
                              .order_by(Membership.user_id).with_for_update()
                              .execution_options(populate_existing=True)))
    # Общий проект и личные кабинеты не передаем. Требуется единственный владелец.
    if len(members) != 1 or members[0].user_id != body.from_user_id or members[0].role != "owner":
        _deny("owner_changed")
    deleting = select(DeletionRequest.id).where(DeletionRequest.client_id == client_id,
                                               DeletionRequest.status.in_(("new", "approved")))
    if db.scalar(deleting.limit(1)) is not None:
        _deny()
    # Сравниваем канонические адреса в SQL. Адрес сайта обычно имеет вид https://хост.
    urls = [scheme + host + slash for scheme in ("https://", "http://")
            for host in (expected, "www." + expected) for slash in ("", "/")]
    if db.scalar(select(Site.id).where(Site.client_id != client_id, Site.url.in_(urls)).limit(1)) is not None:
        _deny("shared_site")
    if not _has_provenance(db, client_id, expected, body.from_user_id):
        _deny("delegation_required")
    owned = db.scalar(select(func.count()).select_from(Membership).join(Client, Client.id == Membership.client_id)
                      .where(Membership.user_id == body.from_user_id, Membership.role == "owner",
                             Client.status.is_distinct_from("deleted")))
    if owned <= 1:
        _deny("last_project")
    target_owned = db.scalar(select(func.count()).select_from(Membership).where(
        Membership.user_id == body.to_user_id, Membership.role == "owner"))
    if target_owned + len(domain_moves.reservations(db, body.to_user_id)) >= projects.MAX_OWNED:
        _deny("project_limit")
    target = next(u for u in users if u.id == body.to_user_id)
    if projects.site_taken(db, target, site.url, client_id):
        _deny("project_exists")
    return members[0]


@router.post("/api/admin/clients/{client_id}/handoff")
def handoff(client_id: uuid.UUID, body: Handoff, response: Response,
            admin: Admin = Depends(require_super), db: Session = Depends(get_db)):
    if fresh_until(admin.session) is None:
        raise HTTPException(403, "reauth_required")
    owner = _locked(db, client_id, body)
    invites.revoke(db, client_id)
    db.delete(owner)
    db.flush()
    db.add(Membership(client_id=client_id, user_id=body.to_user_id, role="owner"))
    # Прежняя сессия поддержки не должна сохранять доступ к переданному проекту.
    sessions = db.scalars(select(SupportSession).where(
        SupportSession.client_id == client_id, SupportSession.admin_user_id == body.from_user_id,
        SupportSession.ended_at.is_(None)).with_for_update()).all()
    for sess in sessions:
        sess.ended_at = now()
        db.add(PlatformAuditLog(actor_user_id=admin.user.id, actor_role=admin.user.platform_role,
                                action="support.end", object_id=str(client_id),
                                detail={"support_session_id": str(sess.id), "reason": "project_handoff"}))
    detail = {"from_user_id": str(body.from_user_id), "to_user_id": str(body.to_user_id),
              "domain_stamp": domain_moves.digest(_domain(body.domain))}
    access.audit(db, admin.user, "project.handoff", client_id, **detail)
    db.add(AuditLog(client_id=client_id, actor_user_id=admin.user.id, actor_role="admin",
                    action="project.handoff", object_id=str(client_id), detail=detail))
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"client_id": str(client_id), "result": "transferred"}
