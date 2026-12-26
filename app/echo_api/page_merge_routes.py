"""Объединение слабых страниц (Issue #1359, этап 3, docs/PAGE-MERGE.md): /api/site/page-merge.

GET видят участники проекта и поддержка (только чтение, чисел Google здесь нет). Остальное только владелец проекта.
Репозиторий и файлы запрос не выбирает; при разрешении репозиторий и адрес сайта сверяются с подключенными. Ошибки
{"error": код}; согласие привязано к предпросмотрам.
"""
from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy.orm import Session

from echo_api import page_merge as pm
from echo_api import repo_reach
from echo_api.api_routes import Current, current, owner, permits
from echo_api.database import get_db
from echo_api.page_edit_routes import ListedIn, PermissionIn, Strict, _error

router = APIRouter(prefix="/api/site/page-merge")


class RowIn(Strict):
    url: str = Field(min_length=1, max_length=1000)
    target: str | None = Field(default=None, min_length=1, max_length=1000)  # пусто: убрать из поиска
    section: str | None = Field(default=None, max_length=20_000)


class RowsIn(Strict):
    rows: list[RowIn] = Field(min_length=1, max_length=pm.MAX_ROWS)


class ApproveIn(Strict):
    items: list[ListedIn] = Field(min_length=1, max_length=pm.MAX_OPEN)


class IdsIn(Strict):
    ids: list[str] = Field(min_length=1, max_length=pm.MAX_OPEN)


def _run(cur: Current, db: Session, fn, **kw):
    """Действие, затем весь раздел заново; у предложений еще ответ по каждой строке."""
    client_id = cur.client.id
    try:
        results = fn(db, client_id=client_id, **kw)
    except pm.Refused as e:
        return _error(e)
    db.expire_all()
    out = pm.view(db, client_id)
    return out if results is None else {**out, "results": results}


@router.get("")
def get_page_merge(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return pm.view(db, cur.client.id)


@router.put("/permission")
def put_permission(body: PermissionIn, cur: Current = Depends(current), db: Session = Depends(get_db)):
    permits(body.enabled, cur, db)
    out = _run(cur, db, pm.set_permission, user_id=cur.user.id, on=body.enabled, version=body.version,
               repo=body.repo, site_url=body.site_url)
    if body.enabled and isinstance(out, dict):
        repo_reach.check_later(cur.client.id)  # до первой правки узнаем, дойдет ли она до сайта (Issue #1584)
    return out


@router.post("/proposals")
def post_proposals(body: RowsIn, cur: Current = Depends(owner), db: Session = Depends(get_db),
                   deps=Depends(pm.get_deps)):
    return _run(cur, db, pm.propose, user_id=cur.user.id, rows=[r.model_dump() for r in body.rows], deps=deps)


@router.post("/approve")
def post_approve(body: ApproveIn, cur: Current = Depends(owner), db: Session = Depends(get_db),
                 deps=Depends(pm.get_deps), runner=Depends(pm.get_runner)):
    return _run(cur, db, pm.approve, user_id=cur.user.id, items=[(i.id, i.preview_sha) for i in body.items], deps=deps,
                runner=runner)


@router.post("/reject")
def post_reject(body: IdsIn, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    return _run(cur, db, pm.reject, user_id=cur.user.id, ids=body.ids)


@router.post("/rollback")
def post_rollback(body: IdsIn, cur: Current = Depends(owner), db: Session = Depends(get_db),
                  deps=Depends(pm.get_deps), runner=Depends(pm.get_runner)):
    return _run(cur, db, pm.start_rollback, user_id=cur.user.id, ids=body.ids, deps=deps, runner=runner)


@router.post("/resume")
def post_resume(cur: Current = Depends(owner), db: Session = Depends(get_db), deps=Depends(pm.get_deps),
                runner=Depends(pm.get_runner)):
    return _run(cur, db, pm.resume, user_id=cur.user.id, deps=deps, runner=runner)


@router.post("/check")
def post_check(cur: Current = Depends(owner), db: Session = Depends(get_db), deps=Depends(pm.get_deps),
               runner=Depends(pm.get_runner)):
    return _run(cur, db, pm.check, deps=deps, runner=runner)
