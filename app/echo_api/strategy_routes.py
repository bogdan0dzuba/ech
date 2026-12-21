"""Стратегия продвижения сайта в кабинете (Issue #452, решение по docs/STRATEGY.md): чтение, сборка версии, отклонение
и возврат темы, комментарий к теме, замена темы из резерва, согласование плана месяца и кто его согласует.

GET видят все участники проекта и админ в режиме «поддержка» (только чтение, без чисел Google: решение 110, п. 4). Менять может только владелец проекта
(зависимость owner). Проект выбирается в current (членство человека), каждая выборка ограничена клиентом и его сайтом.
"""
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt, StrictStr
from sqlalchemy.orm import Session

from echo_api import strategy_service as svc
from echo_api.api_routes import Current, current, owner
from echo_api.database import get_db

router = APIRouter(prefix="/api/strategy")
NO_STORE = {"Cache-Control": "no-store"}


class TopicIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: StrictStr
    reason: StrictStr | None = None


class NoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: StrictStr
    text: StrictStr


class SwapIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: StrictStr  # тема плана, которую заменяем
    with_key: StrictStr  # тема из резерва, которая встанет на ее место


class ApproveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: StrictInt
    plan_sha: StrictStr


class ApprovalModeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    auto: StrictBool  # True: планы согласует система, False: владелец проекта сам


def _fail(db: Session, exc: svc.StrategyError) -> JSONResponse:
    db.rollback()
    return JSONResponse({"error": exc.code}, status_code=exc.status, headers=NO_STORE)


def _ok(db: Session, cur: Current, status: int = 200) -> JSONResponse:
    # режим «поддержка»: числа Google в «Текущем состоянии» не показываются, как в «Здоровье сайта» (решение 110, п. 4)
    return JSONResponse(svc.view(db, cur.client.id, hide_google=cur.support is not None), status_code=status,
                        headers=NO_STORE)


@router.get("")
def get_strategy(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return _ok(db, cur)


@router.post("")
def build_strategy(cur: Current = Depends(owner), db: Session = Depends(get_db)):
    try:
        svc.build(db, cur.client.id, cur.user.id)
        db.commit()
    except svc.StrategyError as exc:
        return _fail(db, exc)
    return _ok(db, cur, 201)


@router.post("/topics/reject")
def reject_topic(body: TopicIn, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    try:
        svc.reject(db, cur.client.id, cur.user.id, body.key, body.reason)
        db.commit()
    except svc.StrategyError as exc:
        return _fail(db, exc)
    return _ok(db, cur)


@router.post("/topics/restore")
def restore_topic(body: TopicIn, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    try:
        svc.restore(db, cur.client.id, cur.user.id, body.key)
        db.commit()
    except svc.StrategyError as exc:
        return _fail(db, exc)
    return _ok(db, cur)


@router.post("/topics/note")
def note_topic(body: NoteIn, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    try:
        svc.set_note(db, cur.client.id, cur.user.id, body.key, body.text)
        db.commit()
    except svc.StrategyError as exc:
        return _fail(db, exc)
    return _ok(db, cur)


@router.post("/topics/swap")
def swap_topic(body: SwapIn, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    try:
        svc.swap(db, cur.client.id, cur.user.id, body.key, body.with_key)
        db.commit()
    except svc.StrategyError as exc:
        return _fail(db, exc)
    return _ok(db, cur)


@router.post("/approve")
def approve_plan(body: ApproveIn, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    try:
        svc.approve(db, cur.client.id, cur.user.id, body.version, body.plan_sha)
        db.commit()
    except svc.StrategyError as exc:
        return _fail(db, exc)
    return _ok(db, cur)


@router.put("/approval-mode")
def approval_mode(body: ApprovalModeIn, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    try:
        svc.set_approval_mode(db, cur.client.id, cur.user.id, body.auto)
        db.commit()
    except svc.StrategyError as exc:
        return _fail(db, exc)
    return _ok(db, cur)
