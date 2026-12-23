"""Объединение слабых страниц сотрудником Echo AI (docs/PAGE-MERGE.md): /api/admin/clients/{client_id}/page-merge.

Те же действия, что у владельца (page_merge_routes), для сотрудника с разделом «clients», пока действует разрешение
нынешнего владельца (409 staff_not_allowed). Включить разрешение отсюда нельзя. Режим поддержки сюда не пускают.
"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from echo_api import page_merge as pm
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.page_merge_routes import ApproveIn, IdsIn, RowsIn
from echo_api.route_tools import client_id_or_none, reply

router = APIRouter(prefix="/api/admin/clients/{client_id}/page-merge", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")


def _run(db: Session, client_id: str, fn=None, **kw):
    """Действие, затем весь раздел заново; у предложений еще ответ по каждой строке."""
    cid = client_id_or_none(db, client_id)
    if cid is None:
        return reply({"error": "not_found"}, 404)
    try:
        results = fn(db, client_id=cid, **kw) if fn is not None else None
    except pm.Refused as e:
        answer = reply({"error": e.code, **e.extra}, e.status)
        if "retry_after" in e.extra:
            answer.headers["Retry-After"] = str(e.extra["retry_after"])
        return answer
    db.expire_all()
    out = pm.view(db, cid)
    return reply(out if results is None else {**out, "results": results})


@router.get("")
def page_merge_get(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    return _run(db, client_id)


@router.post("/proposals")
def page_merge_propose(client_id: str, body: RowsIn, admin: Admin = Depends(require_clients),
                       db: Session = Depends(get_db), deps=Depends(pm.get_deps)):
    return _run(db, client_id, pm.propose, user_id=admin.user.id, rows=[r.model_dump() for r in body.rows], deps=deps,
                staff=True)


@router.post("/approve")
def page_merge_approve(client_id: str, body: ApproveIn, admin: Admin = Depends(require_clients),
                       db: Session = Depends(get_db), deps=Depends(pm.get_deps), runner=Depends(pm.get_runner)):
    return _run(db, client_id, pm.approve, user_id=admin.user.id, items=[(i.id, i.preview_sha) for i in body.items],
                deps=deps, runner=runner, staff=True)


@router.post("/reject")
def page_merge_reject(client_id: str, body: IdsIn, admin: Admin = Depends(require_clients),
                      db: Session = Depends(get_db)):
    return _run(db, client_id, pm.reject, user_id=admin.user.id, ids=body.ids, staff=True)


@router.post("/rollback")
def page_merge_rollback(client_id: str, body: IdsIn, admin: Admin = Depends(require_clients),
                        db: Session = Depends(get_db), deps=Depends(pm.get_deps), runner=Depends(pm.get_runner)):
    return _run(db, client_id, pm.start_rollback, user_id=admin.user.id, ids=body.ids, deps=deps, runner=runner,
                staff=True)


@router.post("/resume")
def page_merge_resume(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db),
                      deps=Depends(pm.get_deps), runner=Depends(pm.get_runner)):
    return _run(db, client_id, pm.resume, user_id=admin.user.id, deps=deps, runner=runner, staff=True)


@router.post("/check")
def page_merge_check(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db),
                     deps=Depends(pm.get_deps), runner=Depends(pm.get_runner)):
    return _run(db, client_id, pm.check, deps=deps, runner=runner)
