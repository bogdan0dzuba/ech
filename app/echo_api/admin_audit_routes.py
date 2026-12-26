"""Журнал действий админки: чтение platform_audit_log (docs/ADMIN.md, раздел 1; Issue #191).
Не путать с audit_routes.py (публичный аудит сайта).

Только чтение, раздел «audit» (admin с открытым разделом и super_admin). Запись делают сами действия (ключи ИИ,
бот, роли, допуск). В журнале нет значений секретов, логинов и адресов (access.audit): сюда они не попадают и при
выдаче; значения detail отдаются только короткими строками, числами, флагами и списками таких значений.
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import hidden_projects
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.models import AppUser, PlatformAuditLog

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])
require_audit = require_section("audit")
MAX_LIMIT = 100


def _scalar(v):
    if isinstance(v, bool) or v is None or isinstance(v, (int, float)):
        return v
    return v[:200] if isinstance(v, str) else None


def _detail(raw) -> dict:
    """Только безопасные по форме значения: строка до 200 знаков, число, флаг, список таких значений."""
    out = {}
    for key, v in (raw if isinstance(raw, dict) else {}).items():
        if isinstance(v, (list, tuple)):
            out[str(key)[:64]] = [_scalar(x) for x in v[:50] if not isinstance(x, (dict, list, tuple))]
        elif not isinstance(v, dict):
            out[str(key)[:64]] = _scalar(v)
    return out


@router.get("/audit")
def audit_list(
    before: int | None = Query(None, ge=1, le=2**63 - 1, description="id записи: вернуть более старые"),
    limit: int = Query(50, ge=1, le=MAX_LIMIT),
    action: str | None = Query(None, max_length=64, pattern=r"^[^\x00]*$",
                               description="точное действие или префикс до точки (signup)"),
    admin: Admin = Depends(require_audit),
    db: Session = Depends(get_db),
):
    query = (select(PlatformAuditLog).where(hidden_projects.unnamed_in_log(db))
             .order_by(PlatformAuditLog.id.desc()).limit(limit + 1))
    if before is not None:
        query = query.where(PlatformAuditLog.id < before)
    if action:
        like = action.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        prefix = PlatformAuditLog.action.like(like + ".%", escape="\\")
        query = query.where((PlatformAuditLog.action == action) | prefix)
    rows = list(db.scalars(query))
    more = len(rows) > limit
    rows = rows[:limit]
    ids = {r.actor_user_id for r in rows if r.actor_user_id}
    names = dict(db.execute(select(AppUser.id, AppUser.display_name).where(AppUser.id.in_(ids))).all()) if ids else {}
    return {
        "items": [
            {
                "id": str(r.id),
                "at": r.created_at.isoformat(),
                "actor_role": r.actor_role,
                "actor_name": names.get(r.actor_user_id),
                "action": r.action,
                "object_id": r.object_id,
                "detail": _detail(r.detail),
            }
            for r in rows
        ],
        "next_before": str(rows[-1].id) if more and rows else None,
    }
