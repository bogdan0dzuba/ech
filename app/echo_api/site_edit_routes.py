"""Безопасная правка сайта клиента (Issue #365, решение 109): /api/site/edit.

GET видят все участники клиента и админ в режиме «поддержка» (только чтение). Всё остальное только владелец клиента.
Адреса сайта и записи в запросах нет: запись выбирается из списка опубликованных нами материалов клиента, сайт берется
из кабинета. Согласие на правку привязано к предпросмотру (before_sha). Ответы действий: 202 (запущено), ошибки
{"error": код}; сбой чтения сайта: 502 {"error": "site_error", "reason": код}.
"""
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from echo_api import site_edit as se
from echo_api.api_routes import Current, current, owner, permits
from echo_api.database import get_db

router = APIRouter(prefix="/api/site/edit")


def _error(e: se.Refused) -> JSONResponse:
    body = {"error": e.code, **e.extra}
    headers = {"Retry-After": str(e.extra["retry_after"])} if "retry_after" in e.extra else None
    return JSONResponse(body, status_code=e.status, headers=headers)


class PermissionBody(BaseModel):
    enabled: bool
    confirm: bool = False  # включение: клиент прочитал условия на экране
    site: str | None = Field(default=None, max_length=300)  # адрес сайта, который экран показывал рядом с условиями


class OldPostsBody(BaseModel):
    enabled: bool
    version: str | None = Field(default=None, max_length=32)  # версия прочитанного текста разрешения
    site: str | None = Field(default=None, max_length=300)


class ProposalBody(BaseModel):
    publication_id: str = Field(max_length=64)
    field: str = Field(max_length=12)
    value: str = Field(max_length=2000)
    basis: str = Field(default="manual", max_length=40)


class ApproveBody(BaseModel):
    before_sha: str = Field(max_length=64)


@router.get("")
def get_edit(cur: Current = Depends(current), db: Session = Depends(get_db)):
    out = se.view(db, cur.client.id, se.site_of(db, cur.client.id))
    return out if not cur.outsider else se.hide_auto(out)


@router.get("/{edit_id}/text")
def get_text(edit_id: str, cur: Current = Depends(current), db: Session = Depends(get_db)):
    """Прежний и новый текст старой записи, которую переписал сотрудник (Issue #1590)."""
    try:
        return se.text_view(db, cur.client.id, se.site_of(db, cur.client.id), edit_id)
    except se.Refused as e:
        return _error(e)


@router.put("/permission")
def put_permission(body: PermissionBody, cur: Current = Depends(current), db: Session = Depends(get_db)):
    permits(body.enabled, cur, db)
    if body.enabled and not body.confirm:
        return JSONResponse({"error": "confirm_required"}, status_code=422)
    site = se.site_of(db, cur.client.id)
    try:
        se.set_permission(db, client_id=cur.client.id, site=site, user_id=cur.user.id, on=body.enabled, seen=body.site)
    except se.Refused as e:
        return _error(e)
    return se.view(db, cur.client.id, site)


@router.put("/old-posts")
def put_old_posts(body: OldPostsBody, cur: Current = Depends(current), db: Session = Depends(get_db)):
    """Разрешение на старые записи сайта (Issue #1590). Каждую правку согласует сотрудник Echo AI."""
    permits(body.enabled, cur, db)
    site = se.site_of(db, cur.client.id)
    try:
        se.set_old_permission(db, client_id=cur.client.id, site=site, user_id=cur.user.id, on=body.enabled,
                              version=body.version, seen=body.site)
    except se.Refused as e:
        db.rollback()
        return _error(e)
    return se.view(db, cur.client.id, site)


@router.post("/proposals")
def post_proposal(body: ProposalBody, cur: Current = Depends(owner), db: Session = Depends(get_db),
                  editor: se.Editor = Depends(se.get_editor)):
    try:
        edit = se.propose(db, client_id=cur.client.id, site=se.site_of(db, cur.client.id), user_id=cur.user.id,
                          publication_id=body.publication_id, field=body.field, value=body.value, basis=body.basis,
                          editor=editor)
    except se.Refused as e:
        return _error(e)
    return JSONResponse(se.edit_view(edit, True), status_code=201)


def _action(cur, db, fn, edit_id, **kw):
    try:
        edit = fn(db, client_id=cur.client.id, site=se.site_of(db, cur.client.id), user_id=cur.user.id, edit_id=edit_id, **kw)
    except se.Refused as e:
        return _error(e)
    db.refresh(edit)
    return JSONResponse(se.edit_view(edit, se.enabled(db, edit.site_id)), status_code=202)


@router.post("/{edit_id}/approve")
def post_approve(edit_id: str, body: ApproveBody, cur: Current = Depends(owner), db: Session = Depends(get_db),
                 editor: se.Editor = Depends(se.get_editor), runner=Depends(se.get_runner)):
    return _action(cur, db, se.approve, edit_id, sha=body.before_sha, editor=editor, runner=runner)


@router.post("/{edit_id}/rollback")
def post_rollback(edit_id: str, cur: Current = Depends(owner), db: Session = Depends(get_db),
                  editor: se.Editor = Depends(se.get_editor), runner=Depends(se.get_runner)):
    return _action(cur, db, se.start_rollback, edit_id, editor=editor, runner=runner)


@router.post("/{edit_id}/check")
def post_check(edit_id: str, cur: Current = Depends(owner), db: Session = Depends(get_db),
               editor: se.Editor = Depends(se.get_editor), runner=Depends(se.get_runner)):
    return _action(cur, db, se.start_check, edit_id, editor=editor, runner=runner)


@router.post("/{edit_id}/reject")
def post_reject(edit_id: str, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    try:
        edit = se.reject(db, client_id=cur.client.id, site=se.site_of(db, cur.client.id), user_id=cur.user.id, edit_id=edit_id)
    except se.Refused as e:
        return _error(e)
    return se.edit_view(edit, se.enabled(db, edit.site_id))
