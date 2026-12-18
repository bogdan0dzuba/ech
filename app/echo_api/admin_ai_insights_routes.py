"""Выводы из замеров нейросетей в админке: разрыв с конкурентами, источники, сравнение периодов, порядок упоминания
(Issue #972, пакет П3 направления OpenSEO #962, docs/AI-INSIGHTS.md). Раздел «clients», только чтение: замеров и
платных запросов здесь нет, читаются уже записанные ответы (`echo_api.ai_insights`).

Клиенту эти маршруты недоступны и в кабинете не показываются: экран «Нейросети» подключит их после PR 947 и Issue 662.
Режим `live` (по умолчанию) это настоящие замеры; `fake` это поддельные проверки, в ответе `demo: true`.
"""
from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import ai_insights as ins
from echo_api import site_baseline as sb
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.models import Client

router = APIRouter(prefix="/api/admin/clients", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
MODE = Query("live", pattern="^(live|fake)$")
DAYS = Query(None, ge=1, le=ins.MAX_DAYS)


def _reply(body, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=NO_STORE)


def _client_id(db: Session, raw: str):
    try:
        cid = sb.parse_id(raw)
    except sb.BaselineError:
        return None
    return cid if db.scalar(select(Client.id).where(Client.id == cid)) is not None else None


def _run(db: Session, client_id: str, fn, **kwargs):
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    try:
        return _reply(fn(db, cid, **kwargs))
    except ins.InsightError as exc:
        return _reply({"error": exc.code}, exc.status)


@router.get("/{client_id}/ai-insights/gaps")
def gaps(client_id: str, mode: str = MODE, days: int | None = DAYS, admin: Admin = Depends(require_clients),
         db: Session = Depends(get_db)):
    return _run(db, client_id, ins.gaps, mode=mode, days=days)


@router.get("/{client_id}/ai-insights/sources")
def sources(client_id: str, mode: str = MODE, days: int | None = DAYS, admin: Admin = Depends(require_clients),
            db: Session = Depends(get_db)):
    return _run(db, client_id, ins.sources, mode=mode, days=days)


@router.get("/{client_id}/ai-insights/order")
def order(client_id: str, mode: str = MODE, days: int | None = DAYS, admin: Admin = Depends(require_clients),
          db: Session = Depends(get_db)):
    return _run(db, client_id, ins.order_observation, mode=mode, days=days)


@router.get("/{client_id}/ai-insights/compare")
def compare(client_id: str, system: str = Query(..., pattern="^[a-z][a-z0-9_]{0,31}$"),
            kind: str = Query("search", pattern="^(search|model)$"), mode: str = MODE,
            days: int = Query(30, ge=1, le=ins.MAX_DAYS), admin: Admin = Depends(require_clients),
            db: Session = Depends(get_db)):
    return _run(db, client_id, ins.compare_periods, system=system, kind=kind, mode=mode, days=days)
