"""Подробности Яндекс Вебмастера клиента в админке (Issue #973, этап 2, пакет П5 направления OpenSEO): коды проблем
сайта с текстами простыми словами, страницы, исключенные из поиска, с причиной, внешние ссылки на сайт.

Раздел «clients», только чтение: Яндекс здесь не вызывается, читаются снимки wm_snapshot, которые пишет сборщик
Вебмастера (webmaster_collect). Режим «поддержка» маршрут не открывает (require_admin: 403 support_mode, как у соседних
маршрутов). Данные только своего клиента из пути; чужой или несуществующий client_id: 404. Клиенту маршрут недоступен,
в кабинете клиента этих данных пока нет; сотрудник видит их в карточке клиента (web/src/admin/WebmasterDetails.tsx).
GET /api/admin/clients/{id}/webmaster-details: по каждому виду (diagnostics, events, links_samples, links_history)
status (ok, error, no_data), даты, код ошибки, api_count, truncated, stale и разобранные данные. Нет строки это
«нет данных», а не ноль и не пустой список.
"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from echo_api import wm_details
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.route_tools import client_id_or_none, reply

router = APIRouter(prefix="/api/admin/clients", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")


@router.get("/{client_id}/webmaster-details")
def webmaster_details(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    cid = client_id_or_none(db, client_id)
    if cid is None:
        return reply({"error": "not_found"}, 404)
    return reply(wm_details.view(db, cid))
