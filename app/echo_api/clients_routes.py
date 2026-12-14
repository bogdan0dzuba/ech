"""Список клиентов для админов, только чтение (docs/ADMIN.md, раздел 4а; Issue #192). Раздел «clients».

Оплат, статусов аккаунта и режима поддержки здесь нет: их таблиц нет (Issues #93, #90), такие поля не выдумываем.
Токены, почты и логины людей не отдаются: название клиента, адрес сайта, даты и состояние подключения Яндекса.
"""
import re
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, StrictStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import access
from echo_api import brief as brief_svc
from echo_api.admin_routes import Admin, require_admin, require_section, require_super_fresh
from echo_api.database import get_db
from echo_api.models import AppUser, Client, Connection, Membership, Site, now
from echo_api.publishing import content

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
YANDEX = {"active": "connected", "needs_action": "action_required", "revoked": "revoked"}


@router.get("/clients")
def clients_list(
    limit: int = Query(100, ge=1, le=200),
    offset: int = Query(0, ge=0, le=100000),
    admin: Admin = Depends(require_clients),
    db: Session = Depends(get_db),
):
    total = db.scalar(select(func.count()).select_from(Client))
    rows = db.execute(
        select(
            Client.id, Client.name, Client.created_at, Site.url, Connection.status,
            Client.publishing_paused_at, Client.publishing_paused_reason, Client.publishing_paused_role,
            select(func.max(AppUser.last_login_at))
            .join(Membership, Membership.user_id == AppUser.id)
            .where(Membership.client_id == Client.id)
            .scalar_subquery(),
        )
        .outerjoin(Site, Site.client_id == Client.id)
        .outerjoin(Connection, (Connection.client_id == Client.id) & (Connection.provider == "yandex"))
        .order_by(Client.created_at.desc(), Client.id)
        .limit(limit)
        .offset(offset)
    ).all()
    summary = db.execute(
        select(
            func.count(Site.id),
            func.count(Connection.id).filter(Connection.status == "active"),
        )
        .select_from(Client)
        .outerjoin(Site, Site.client_id == Client.id)
        .outerjoin(Connection, (Connection.client_id == Client.id) & (Connection.provider == "yandex"))
    ).one()
    return {
        "total": total,
        "with_site": summary[0],
        "yandex_connected": summary[1],
        "items": [
            {
                "id": str(cid),
                "name": name,
                "site_url": url,
                "created_at": created.isoformat(),
                "last_login_at": login.isoformat() if login else None,  # нет входов: null, не «давно»
                "yandex": YANDEX.get(status) if status else None,  # null: подключения нет
                "publishing_paused": None if paused_at is None else {
                    "at": paused_at.isoformat(), "reason": paused_reason or "", "by": paused_role},
            }
            for cid, name, created, url, status, paused_at, paused_reason, paused_role, login in rows
        ],
    }


class PauseIn(BaseModel):
    reason: StrictStr


def _client(db: Session, client_id: str) -> Client:
    try:
        cid = uuid.UUID(client_id)
    except ValueError:
        raise HTTPException(404, "not_found") from None
    client = db.get(Client, cid, populate_existing=True)
    if client is None:
        raise HTTPException(404, "not_found")
    return client


def _view(client: Client) -> dict:
    if client.publishing_paused_at is None:
        return {"publishing_paused": None}
    return {"publishing_paused": {"at": client.publishing_paused_at.isoformat(),
                                  "reason": client.publishing_paused_reason or "",
                                  "by": client.publishing_paused_role}}


@router.post("/clients/{client_id}/publishing/pause")
def pause_publishing(client_id: str, body: PauseIn, admin: Admin = Depends(require_clients),
                     db: Session = Depends(get_db)):
    """Пауза публикаций клиента от имени админа с причиной. Клиент такую паузу не снимает.
    Журнал: клиента (с причиной) и платформы (только факт)."""
    reason = " ".join(body.reason.split())
    if not reason:
        raise HTTPException(400, "reason_required")
    if len(reason) > 500:
        raise HTTPException(400, "reason_too_long")
    try:
        reason.encode("utf-8")
    except UnicodeEncodeError:
        raise HTTPException(400, "invalid_reason") from None
    if _CONTROL.search(reason):
        raise HTTPException(400, "invalid_reason")
    client = _client(db, client_id)
    if not content.set_pause(db, client.id, user_id=admin.user.id, role="admin", reason=reason, now=now()):
        db.rollback()
        raise HTTPException(409, "already_paused")
    access.audit(db, admin.user, "client.pause", client.id)  # причина в журнале клиента, в платформенном только факт
    db.commit()
    return _view(_client(db, client_id))


@router.post("/clients/{client_id}/publishing/resume")
def resume_publishing(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    client = _client(db, client_id)
    if not content.clear_pause(db, client.id, user_id=admin.user.id, role="admin", now=now()):
        db.rollback()
        raise HTTPException(409, "not_paused")
    access.audit(db, admin.user, "client.resume", client.id)
    db.commit()
    return _view(_client(db, client_id))


class BriefShaIn(BaseModel):
    sha: StrictStr  # полный sha256 версии (`full_sha`): короткий хеш допуском быть не может


@router.get("/clients/{client_id}/brief-public")
def brief_public(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    """Облачный бриф клиента для просмотра владельцем до первой выгрузки (решение 20, Issue #96)."""
    client = _client(db, client_id)
    return brief_svc.public_state(db, client.id)


@router.post("/clients/{client_id}/brief-public/approve")
def brief_public_approve(client_id: str, body: BriefShaIn, admin: Admin = Depends(require_super_fresh),
                         db: Session = Depends(get_db)):
    """Только владелец (super_admin) со свежим входом (передача брифа за пределы России).
    Просмотрено: версия с полным хешем sha.
    Правка облачного поля делает просмотр недействительным."""
    client = _client(db, client_id)
    try:
        state = brief_svc.approve_public(db, client.id, admin.user.id, body.sha)
    except brief_svc.BriefError as e:
        db.rollback()
        raise HTTPException(409 if e.code != "no_brief" else 404, e.code) from None
    access.audit(db, admin.user, "brief.approve", client.id, sha=body.sha)
    db.commit()
    return state


@router.post("/clients/{client_id}/brief-public/export")
def brief_public_export(client_id: str, body: BriefShaIn, admin: Admin = Depends(require_super_fresh),
                        db: Session = Depends(get_db)):
    """Только владелец (super_admin) со свежим входом (передача брифа за пределы России). Отдать текст для файла
    content/<клиент>/brief-public.md и записать дату выгрузки (только просмотренная версия)."""
    client = _client(db, client_id)
    try:
        state = brief_svc.export_public(db, client.id, body.sha)
    except brief_svc.BriefError as e:
        db.rollback()
        raise HTTPException(409 if e.code != "no_brief" else 404, e.code) from None
    access.audit(db, admin.user, "brief.export", client.id, sha=body.sha)
    db.commit()
    return state
