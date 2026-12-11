"""Список клиентов для админов, только чтение (docs/ADMIN.md, раздел 4а; Issue #192). Раздел «clients».

Оплат, статусов аккаунта и режима поддержки здесь нет: их таблиц нет (Issues #93, #90), такие поля не выдумываем.
Токены, почты и логины людей не отдаются: название клиента, адрес сайта, даты и состояние подключения Яндекса.
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.models import AppUser, Client, Connection, Membership, Site

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")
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
            }
            for cid, name, created, url, status, login in rows
        ],
    }
