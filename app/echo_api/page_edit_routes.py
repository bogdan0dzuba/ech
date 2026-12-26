"""Правка вышедших страниц (Issue #1359, docs/PAGE-EDIT.md): /api/site/page-edit.

GET видят участники проекта и поддержка (только чтение, чисел Google здесь нет). Остальное только владелец проекта.
Репозиторий и файл запрос не выбирает: страница определяется по адресу и формату статей этого проекта, а репозиторий и
адрес сайта при разрешении только сверяются с подключенными. Ошибки {"error": код}; согласие привязано к предпросмотру
(preview_sha).
"""
from typing import Literal

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy.orm import Session

from echo_api import page_edit as pe
from echo_api import repo_reach
from echo_api.api_routes import Current, current, owner, permits
from echo_api.database import get_db

router = APIRouter(prefix="/api/site/page-edit")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PermissionIn(Strict):
    enabled: StrictBool
    version: str | None = Field(default=None, max_length=32)
    # что человек видел рядом с текстом: repo и site_url из GET (Issue #1563), без них не включаем
    repo: str | None = Field(default=None, max_length=300)
    site_url: str | None = Field(default=None, max_length=2000)


class PageIn(Strict):
    url: str = Field(min_length=1, max_length=1000)


class ProposalIn(PageIn):
    title: str | None = Field(default=None, max_length=1000)
    description: str | None = Field(default=None, max_length=2000)
    file_sha: str = Field(max_length=40)


class LinkFindIn(PageIn):
    source: str | None = Field(default=None, min_length=1, max_length=1000)


class LinkIn(PageIn):
    source: str = Field(min_length=1, max_length=1000)
    file_sha: str = Field(max_length=40)
    mode: Literal["wrap", "line"]
    at: StrictInt = Field(ge=0, le=2_000_000)
    text: str = Field(min_length=1, max_length=200)


class ApproveIn(Strict):
    preview_sha: str = Field(max_length=64)


class ListedIn(ApproveIn):
    id: str = Field(max_length=36)


class ApproveListIn(Strict):
    items: list[ListedIn] = Field(min_length=1, max_length=pe.MAX_OPEN)


def _error(e: pe.Refused) -> JSONResponse:
    headers = {"Retry-After": str(e.extra["retry_after"])} if "retry_after" in e.extra else None
    return JSONResponse({"error": e.code, **e.extra}, status_code=e.status, headers=headers)


def _run(cur: Current, db: Session, fn, **kw):
    """Действие, затем весь раздел заново: кабинет показывает состояние, а не догадку о нем."""
    client_id = cur.client.id
    try:
        fn(db, client_id=client_id, **kw)
    except pe.Refused as e:
        return _error(e)
    db.expire_all()
    return pe.view(db, client_id)


@router.get("")
def get_page_edit(cur: Current = Depends(current), db: Session = Depends(get_db)):
    out = pe.view(db, cur.client.id)
    if cur.outsider:  # какие страницы слабые, вывод по числам Google: поддержка не видит (решение 110)
        out["edits"] = [{**e, "auto": False} for e in out["edits"]]
    return out


@router.put("/permission")
def put_permission(body: PermissionIn, cur: Current = Depends(current), db: Session = Depends(get_db)):
    permits(body.enabled, cur, db)
    out = _run(cur, db, pe.set_permission, user_id=cur.user.id, on=body.enabled, version=body.version,
               repo=body.repo, site_url=body.site_url)
    if body.enabled and isinstance(out, dict):
        repo_reach.check_later(cur.client.id)  # до первой правки узнаем, дойдет ли она до сайта (Issue #1584)
    return out


@router.post("/read")
def post_read(body: PageIn, cur: Current = Depends(owner), db: Session = Depends(get_db), deps=Depends(pe.get_deps)):
    try:
        return pe.read_page(db, client_id=cur.client.id, url=body.url, deps=deps)
    except pe.Refused as e:
        return _error(e)


@router.post("/proposals")
def post_proposal(body: ProposalIn, cur: Current = Depends(owner), db: Session = Depends(get_db),
                  deps=Depends(pe.get_deps)):
    return _run(cur, db, pe.propose, user_id=cur.user.id, url=body.url, title=body.title,
                description=body.description, file_sha=body.file_sha, deps=deps)


@router.post("/links")
def post_find_links(body: LinkFindIn, cur: Current = Depends(owner), db: Session = Depends(get_db),
                    deps=Depends(pe.get_deps)):
    try:
        return pe.find_links(db, client_id=cur.client.id, url=body.url, source=body.source, deps=deps)
    except pe.Refused as e:
        return _error(e)


@router.post("/links/proposals")
def post_link(body: LinkIn, cur: Current = Depends(owner), db: Session = Depends(get_db), deps=Depends(pe.get_deps)):
    return _run(cur, db, pe.propose_link, user_id=cur.user.id, url=body.url, source=body.source,
                file_sha=body.file_sha, mode=body.mode, at=body.at, text=body.text, deps=deps)


@router.post("/links/auto")
def post_auto_link(body: PageIn, cur: Current = Depends(owner), db: Session = Depends(get_db),
                   deps=Depends(pe.get_deps)):
    return _run(cur, db, pe.auto_link, user_id=cur.user.id, url=body.url, deps=deps)


@router.post("/links/approve")
def post_approve_links(body: ApproveListIn, cur: Current = Depends(owner), db: Session = Depends(get_db),
                       deps=Depends(pe.get_deps), runner=Depends(pe.get_runner)):
    return _run(cur, db, pe.approve_links, user_id=cur.user.id, items=[(i.id, i.preview_sha) for i in body.items],
                deps=deps, runner=runner)


@router.post("/{edit_id}/approve")
def post_approve(edit_id: str, body: ApproveIn, cur: Current = Depends(owner), db: Session = Depends(get_db),
                 deps=Depends(pe.get_deps), runner=Depends(pe.get_runner)):
    return _run(cur, db, pe.approve, user_id=cur.user.id, edit_id=edit_id, sha=body.preview_sha, deps=deps,
                runner=runner)


@router.post("/{edit_id}/reject")
def post_reject(edit_id: str, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    return _run(cur, db, pe.reject, user_id=cur.user.id, edit_id=edit_id)


@router.post("/{edit_id}/rollback")
def post_rollback(edit_id: str, cur: Current = Depends(owner), db: Session = Depends(get_db),
                  deps=Depends(pe.get_deps), runner=Depends(pe.get_runner)):
    return _run(cur, db, pe.start_rollback, user_id=cur.user.id, edit_id=edit_id, deps=deps, runner=runner)


@router.post("/{edit_id}/check")
def post_check(edit_id: str, cur: Current = Depends(owner), db: Session = Depends(get_db),
               deps=Depends(pe.get_deps), runner=Depends(pe.get_runner)):
    return _run(cur, db, pe.check, edit_id=edit_id, deps=deps, runner=runner)
