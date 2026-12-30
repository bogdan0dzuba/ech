"""Запрет отправки публикатора после восстановления базы (Issue #373, решение 86): состояние, ручное включение, снятие.

Только super_admin. Снятие запрета это решение человека после
проверки по docs/BACKUP.md (раздел «Публикатор после восстановления»): нужно явное подтверждение и запись, что
проверено. Все изменения пишутся в platform_audit_log (без ПДн). Пометки строк на сверку снятие не снимает.
Снятие отказывает, пока после включения запрета (и не раньше часа до снятия) не было полного импорта статей
обоих источников (Issue #622, решение 1259): состояние показывает последние импорты и чего не хватает
(`imports`, `missing_imports`). Экран: «Состояние движка», блок «Отправка остановлена» (web/src/admin/SendingHold.tsx);
отказ несет `code`, по нему экран подбирает текст.
"""
from datetime import datetime

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictBool, StrictStr
from sqlalchemy.orm import Session

from echo_api import access
from echo_api.admin_routes import Admin, require_admin, require_super, require_super_fresh
from echo_api.database import get_db
from echo_api.models import now
from echo_api.publishing import restore_guard

router = APIRouter(prefix="/api/admin/publisher", dependencies=[Depends(require_admin)])


def _iso(v: datetime | None) -> str | None:
    return v.isoformat() if v is not None else None


def _import_view(m) -> dict | None:
    if m is None:
        return None
    return {"sha": m.sha, "rc": m.rc, "missing": m.missing, "started_at": _iso(m.started_at),
            "finished_at": _iso(m.finished_at)}


def _view(db: Session) -> dict:
    st = restore_guard.state(db)
    return {
        "held": st.held,
        "hold_since": _iso(st.hold_since),
        "hold_reason": st.hold_reason,
        "window_from": _iso(st.window_from),
        "last_run_at": _iso(st.last_run_at),
        "released_at": _iso(st.released_at),
        "release_note": st.release_note,
        "imports": {s: _import_view(m) for s, m in restore_guard.imports(db).items()},
        "missing_imports": restore_guard.missing_imports(db, st.hold_since, now()) if st.held else [],
        **restore_guard.counts(db),
    }


@router.get("/guard")
def guard_state(admin: Admin = Depends(require_super), db: Session = Depends(get_db)):
    return _view(db)


class HoldIn(BaseModel):
    window_from: datetime  # начало окна: время копии базы, из которой восстановлено (имя файла db-<время>)


@router.post("/guard/hold")
def guard_hold(body: HoldIn, admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db)):
    try:
        marked = restore_guard.hold(db, now(), window_from=body.window_from)
    except restore_guard.GuardError as e:
        db.rollback()
        return JSONResponse({"error": "bad_request", "detail": str(e), "code": e.code}, status_code=400)
    access.audit(db, admin.user, "publisher_hold", "publisher_guard", marked=marked)
    db.commit()
    return _view(db)


class ReleaseIn(BaseModel):
    note: StrictStr = Field(max_length=300)  # что проверено: посты за окно, отзывы доступа, паузы, удаления
    confirmed: StrictBool = False
    # доставка ech-content не настроена (в базе ни одного ее импорта): снять без него, решение человека (BACKUP.md)
    without_ext: StrictBool = False


@router.post("/guard/release")
def guard_release(body: ReleaseIn, admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db)):
    try:
        done = restore_guard.release(db, now(), user_id=admin.user.id, note=body.note, confirmed=body.confirmed,
                                     without_ext=body.without_ext)
    except restore_guard.GuardError as e:
        db.rollback()
        return JSONResponse({"error": "bad_request", "detail": str(e), "code": e.code}, status_code=400)
    if not done:
        db.rollback()
        return JSONResponse({"error": "not_held"}, status_code=409)
    access.audit(db, admin.user, "publisher_release", "publisher_guard",  # текст записи только в publisher_guard
                 without_ext=body.without_ext)
    db.commit()
    return _view(db)
