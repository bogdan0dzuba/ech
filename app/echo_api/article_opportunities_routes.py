"""Правила улучшения статей в админке (Issue #859): карточки редактора на вымышленных примерах.

Только админ с открытым разделом «clients» (super_admin всегда). Клиенты карточки не видят (первый этап перечня #856).
Данных клиентов маршрут не читает: до адаптера к вкладу статей (#864) и чтению (#858) правила показываются только
на примерах article_opportunities.EXAMPLES.
Ответ не кэшируется.
"""
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from echo_api import article_opportunities as ao
from echo_api.admin_routes import require_admin, require_section

router = APIRouter(prefix="/api/admin/article-opportunities", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


@router.get("/examples", dependencies=[Depends(require_clients)])
def examples() -> JSONResponse:
    thresholds = {name: getattr(ao, name) for name in (
        "MIN_AGE_DAYS", "CTR_MIN_IMPRESSIONS", "CTR_MIN_GAP", "POSITION_SHIFT", "WILSON_LEVEL", "DROP_PCT",
        "DROP_MIN_CLICKS", "GROUP_DROP_PCT", "CONTROL_MAX_SHARE", "SEGMENT_MIN_IMPRESSIONS", "SETTLE_DAYS",
        "READ_MIN_VIEWS", "READ_LOW", "READ_GOOD", "GOALS_ENOUGH", "ENTRIES_MIN")}
    return JSONResponse({"synthetic": True, "rules_version": ao.RULES_VERSION, "thresholds": thresholds,
                         "examples": ao.examples()}, headers=NO_STORE)
