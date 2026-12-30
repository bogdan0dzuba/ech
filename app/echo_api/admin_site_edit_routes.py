"""Правка старых записей WordPress сотрудником Echo AI (Issue #1590): /api/admin/clients/{client_id}/site-edit.

Сотрудник с разделом «clients» вставляет адрес записи, видит «было / станет», согласует и возвращает прежнее. Все это,
только пока действует разрешение владельца проекта (409 permission_off). Включить его отсюда нельзя. Правки записей,
которые опубликовал Echo AI, здесь не видны: их согласует владелец (site_edit_routes).
"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from echo_api import site_edit as se
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.route_tools import client_id_or_none, reply
from echo_api.site_edit_routes import ApproveBody

router = APIRouter(prefix="/api/admin/clients/{client_id}/site-edit", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")


class OldProposalBody(BaseModel):
    url: str = Field(max_length=1000)
    field: str = Field(max_length=12)
    value: str = Field(max_length=110_000)  # новый текст статьи; короткие поля проверяет site_edit


class ApproveOldBody(ApproveBody):
    confirm: bool = False  # отдельное подтверждение: запись уходит в корзину


class OldTextBody(BaseModel):
    url: str = Field(max_length=1000)


def _answer(db: Session, client_id: str, fn, **kw):
    cid = client_id_or_none(db, client_id)
    if cid is None:
        return reply({"error": "not_found"}, 404)
    try:
        return reply(fn(db, client_id=cid, site=se.site_of(db, cid), **kw))
    except se.Refused as e:
        return _refused(db, e)


def _refused(db: Session, e: se.Refused):
    db.rollback()
    retry = {"Retry-After": str(e.extra["retry_after"])} if "retry_after" in e.extra else None
    return reply({"error": e.code, **e.extra}, e.status, retry)


def _run(db: Session, client_id: str, admin: Admin | None = None, fn=None, **kw):
    """Действие (если есть), затем весь экран заново."""
    cid = client_id_or_none(db, client_id)
    if cid is None:
        return reply({"error": "not_found"}, 404)
    if fn is not None and admin is not None:
        try:
            fn(db, client_id=cid, site=se.site_of(db, cid), user_id=admin.user.id, **kw)
        except se.Refused as e:
            return _refused(db, e)
        db.expire_all()
    return reply(se.view(db, cid, se.site_of(db, cid), staff=True))


@router.get("")
def site_edit_get(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    return _run(db, client_id)


@router.post("/proposals")
def site_edit_propose(client_id: str, body: OldProposalBody, admin: Admin = Depends(require_clients),
                      db: Session = Depends(get_db), editor: se.Editor = Depends(se.get_editor)):
    return _run(db, client_id, admin, se.propose, url=body.url, field=body.field, value=body.value, editor=editor)


@router.post("/text")
def site_edit_read_text(client_id: str, body: OldTextBody, admin: Admin = Depends(require_clients),
                        db: Session = Depends(get_db), editor: se.Editor = Depends(se.get_editor)):
    """Прежний текст записи, с которого сотрудник начинает новый (этап 4)."""
    return _answer(db, client_id, se.read_text, url=body.url, editor=editor)


@router.get("/{edit_id}/text")
def site_edit_text(client_id: str, edit_id: str, admin: Admin = Depends(require_clients),
                   db: Session = Depends(get_db)):
    return _answer(db, client_id, se.text_view, edit_id=edit_id, staff=True)


@router.post("/{edit_id}/approve")
def site_edit_approve(client_id: str, edit_id: str, body: ApproveOldBody, admin: Admin = Depends(require_clients),
                      db: Session = Depends(get_db), editor: se.Editor = Depends(se.get_editor),
                      runner=Depends(se.get_runner)):
    return _run(db, client_id, admin, se.approve, edit_id=edit_id, sha=body.before_sha, editor=editor, runner=runner,
                staff=True, confirm=body.confirm)


@router.post("/{edit_id}/reject")
def site_edit_reject(client_id: str, edit_id: str, admin: Admin = Depends(require_clients),
                     db: Session = Depends(get_db)):
    return _run(db, client_id, admin, se.reject, edit_id=edit_id, staff=True)


@router.post("/{edit_id}/rollback")
def site_edit_rollback(client_id: str, edit_id: str, admin: Admin = Depends(require_clients),
                       db: Session = Depends(get_db), editor: se.Editor = Depends(se.get_editor),
                       runner=Depends(se.get_runner)):
    return _run(db, client_id, admin, se.start_rollback, edit_id=edit_id, editor=editor, runner=runner, staff=True)


@router.post("/{edit_id}/check")
def site_edit_check(client_id: str, edit_id: str, admin: Admin = Depends(require_clients),
                    db: Session = Depends(get_db), editor: se.Editor = Depends(se.get_editor),
                    runner=Depends(se.get_runner)):
    return _run(db, client_id, admin, se.start_check, edit_id=edit_id, editor=editor, runner=runner, staff=True)
