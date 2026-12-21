"""Подробности Яндекс Вебмастера клиента в админке (Issue #973, этап 2, пакет П5 направления OpenSEO): коды проблем
сайта с текстами простыми словами, страницы, исключенные из поиска, с причиной, внешние ссылки на сайт.

Раздел «clients», только чтение: Яндекс здесь не вызывается, читаются снимки wm_snapshot, которые пишет сборщик
Вебмастера (webmaster_collect). Режим «поддержка» маршрут не открывает (require_admin: 403 support_mode, как у соседних
маршрутов). Данные только своего клиента из пути; чужой или несуществующий client_id: 404. Клиенту маршрут недоступен,
экрана кабинета пока нет.
GET /api/admin/clients/{id}/webmaster-details: по каждому виду (diagnostics, events, links_samples, links_history)
status (ok, error, no_data), даты, код ошибки, api_count, truncated, stale и разобранные данные. Нет строки это
«нет данных», а не ноль и не пустой список.
"""
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import site_baseline as sb
from echo_api import wm_details
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.models import Client

router = APIRouter(prefix="/api/admin/clients", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def _reply(body, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=NO_STORE)


def _client_id(db: Session, raw: str):
    try:
        cid = sb.parse_id(raw)
    except sb.BaselineError:
        return None
    return cid if db.scalar(select(Client.id).where(Client.id == cid)) is not None else None


@router.get("/{client_id}/webmaster-details")
def webmaster_details(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    return _reply(wm_details.view(db, cid))
