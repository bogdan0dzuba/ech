"""Выводы из замеров нейросетей в админке: разрыв с конкурентами, источники, сравнение периодов, порядок упоминания
(Issue #972, пакет П3 направления OpenSEO #962, docs/AI-INSIGHTS.md). Раздел «clients», только чтение: замеров и
платных запросов здесь нет, читаются уже записанные ответы (`echo_api.ai_insights`).

Клиенту эти маршруты недоступны. `sources`, `gaps` и `services` (услуги клиента, их страницы и цены на его сайте,
`echo_api.service_pages`; там же `abroad`: не закрыт ли сайт для зарубежных адресов, `echo_api.foreign_access`) читает
экран сотрудника «Где появиться» (docs/ADMIN.md, 2д).
Режим `live` (по умолчанию) это настоящие замеры; `fake` это поддельные проверки, в ответе `demo: true`.
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from echo_api import ai_insights as ins
from echo_api import foreign_access, service_pages
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.route_tools import client_id_or_none, reply

router = APIRouter(prefix="/api/admin/clients", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")
MODE = Query("live", pattern="^(live|fake)$")
DAYS = Query(None, ge=1, le=ins.MAX_DAYS)


def _run(db: Session, client_id: str, fn, **kwargs):
    cid = client_id_or_none(db, client_id)
    if cid is None:
        return reply({"error": "not_found"}, 404)
    try:
        return reply(fn(db, cid, **kwargs))
    except ins.InsightError as exc:
        return reply({"error": exc.code}, exc.status)


@router.get("/{client_id}/ai-insights/gaps")
def gaps(client_id: str, mode: str = MODE, days: int | None = DAYS, admin: Admin = Depends(require_clients),
         db: Session = Depends(get_db)):
    return _run(db, client_id, ins.gaps, mode=mode, days=days)


@router.get("/{client_id}/ai-insights/sources")
def sources(client_id: str, mode: str = MODE, days: int | None = DAYS, admin: Admin = Depends(require_clients),
            db: Session = Depends(get_db)):
    return _run(db, client_id, ins.sources, mode=mode, days=days)


def _services(db: Session, client_id) -> dict:
    return {**service_pages.view(db, client_id), "abroad": foreign_access.view(db, client_id)}


@router.get("/{client_id}/ai-insights/services")
def services(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    return _run(db, client_id, _services)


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
