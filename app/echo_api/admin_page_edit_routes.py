"""Правка вышедших страниц сотрудником Echo AI (docs/PAGE-EDIT.md, раздел 4а): /api/admin/clients/{client_id}/page-edit.

Те же действия, что у владельца в кабинете (page_edit_routes), для сотрудника с разделом «clients». Предлагать,
согласовать и возвращать прежнее он может, только пока правка включена: с подключением или владельцем (409
staff_not_allowed). Включить разрешение отсюда нельзя: его дает владелец проекта. Режим поддержки сюда не пускают.
"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from echo_api import page_edit as pe
from echo_api import page_lift
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.page_edit_routes import ApproveIn, ApproveListIn, LinkFindIn, LinkIn, PageIn, ProposalIn
from echo_api.route_tools import client_id_or_none, reply

router = APIRouter(prefix="/api/admin/clients/{client_id}/page-edit", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")


def _run(db: Session, client_id: str, fn, *, view: bool = True, **kw):
    """Действие, затем весь раздел заново. view False: ответ самого действия (чтение и подбор)."""
    cid = client_id_or_none(db, client_id)
    if cid is None:
        return reply({"error": "not_found"}, 404)
    try:
        got = fn(db, client_id=cid, **kw)
    except pe.Refused as e:
        answer = reply({"error": e.code, **e.extra}, e.status)
        if "retry_after" in e.extra:
            answer.headers["Retry-After"] = str(e.extra["retry_after"])
        return answer
    if not view:
        return reply(got)
    db.expire_all()
    return reply(pe.view(db, cid))


@router.get("")
def page_edit_get(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    return _run(db, client_id, pe.view, view=False)


@router.get("/near")
def page_edit_near(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    return _run(db, client_id, page_lift.view, view=False, staff=True)


@router.post("/read")
def page_edit_read(client_id: str, body: PageIn, admin: Admin = Depends(require_clients),
                   db: Session = Depends(get_db), deps=Depends(pe.get_deps)):
    return _run(db, client_id, pe.read_page, view=False, url=body.url, deps=deps, staff=True)


@router.post("/proposals")
def page_edit_propose(client_id: str, body: ProposalIn, admin: Admin = Depends(require_clients),
                      db: Session = Depends(get_db), deps=Depends(pe.get_deps)):
    return _run(db, client_id, pe.propose, user_id=admin.user.id, url=body.url, title=body.title,
                description=body.description, file_sha=body.file_sha, deps=deps, staff=True)


@router.post("/links")
def page_edit_find_links(client_id: str, body: LinkFindIn, admin: Admin = Depends(require_clients),
                         db: Session = Depends(get_db), deps=Depends(pe.get_deps)):
    return _run(db, client_id, pe.find_links, view=False, url=body.url, source=body.source, deps=deps, staff=True)


@router.post("/links/proposals")
def page_edit_link(client_id: str, body: LinkIn, admin: Admin = Depends(require_clients),
                   db: Session = Depends(get_db), deps=Depends(pe.get_deps)):
    return _run(db, client_id, pe.propose_link, user_id=admin.user.id, url=body.url, source=body.source,
                file_sha=body.file_sha, mode=body.mode, at=body.at, text=body.text, deps=deps, staff=True)


@router.post("/links/auto")
def page_edit_auto_link(client_id: str, body: PageIn, admin: Admin = Depends(require_clients),
                        db: Session = Depends(get_db), deps=Depends(pe.get_deps)):
    return _run(db, client_id, pe.auto_link, user_id=admin.user.id, url=body.url, deps=deps, staff=True)


@router.post("/links/approve")
def page_edit_approve_links(client_id: str, body: ApproveListIn, admin: Admin = Depends(require_clients),
                            db: Session = Depends(get_db), deps=Depends(pe.get_deps), runner=Depends(pe.get_runner)):
    return _run(db, client_id, pe.approve_links, user_id=admin.user.id,
                items=[(i.id, i.preview_sha) for i in body.items], deps=deps, runner=runner, staff=True)


@router.post("/{edit_id}/approve")
def page_edit_approve(client_id: str, edit_id: str, body: ApproveIn, admin: Admin = Depends(require_clients),
                      db: Session = Depends(get_db), deps=Depends(pe.get_deps), runner=Depends(pe.get_runner)):
    return _run(db, client_id, pe.approve, user_id=admin.user.id, edit_id=edit_id, sha=body.preview_sha, deps=deps,
                runner=runner, staff=True)


@router.post("/{edit_id}/reject")
def page_edit_reject(client_id: str, edit_id: str, admin: Admin = Depends(require_clients),
                     db: Session = Depends(get_db)):
    return _run(db, client_id, pe.reject, user_id=admin.user.id, edit_id=edit_id, staff=True)


@router.post("/{edit_id}/rollback")
def page_edit_rollback(client_id: str, edit_id: str, admin: Admin = Depends(require_clients),
                       db: Session = Depends(get_db), deps=Depends(pe.get_deps), runner=Depends(pe.get_runner)):
    return _run(db, client_id, pe.start_rollback, user_id=admin.user.id, edit_id=edit_id, deps=deps, runner=runner,
                staff=True)


@router.post("/{edit_id}/check")
def page_edit_check(client_id: str, edit_id: str, admin: Admin = Depends(require_clients),
                    db: Session = Depends(get_db), deps=Depends(pe.get_deps), runner=Depends(pe.get_runner)):
    return _run(db, client_id, pe.check, edit_id=edit_id, deps=deps, runner=runner)
