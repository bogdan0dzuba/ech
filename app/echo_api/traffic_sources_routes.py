"""Визиты и заявки по источнику визита (Issue #613, B14.17): GET /api/site/traffic-sources?days=28|90.

Только чтение, Яндекс не вызывается: числа пишет сборщик Метрики (echo_api.traffic_sources.refresh). Видят те же, кто
видит «Здоровье сайта»: участники клиента и админ в режиме «поддержка» (только чтение; это числа Метрики, не Google,
решение 110 их не скрывает). Новый раздел кабинета не заводится (решение 134): ответ для вкладки «Источники и заявки»
раздела «Аналитика» (экран B14.13).
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from echo_api import analytics_scope, traffic_sources
from echo_api.api_routes import Current, current
from echo_api.database import get_db

router = APIRouter(prefix="/api/site")


@router.get("/traffic-sources")
def get_traffic_sources(days: int | None = None, source: str = "all", scope: str = "all",
                        date_from: str | None = Query(None, alias="from"),
                        date_to: str | None = Query(None, alias="to"), cur: Current = Depends(current),
                        db: Session = Depends(get_db)):
    """days = 28 или 90 либо диапазон from и to (YYYY-MM-DD, по Москве); source = all, yandex, google (поиск этой
    системы по последнему переходу Метрики); scope = all (echo и rest: «не поддерживается», решение 879)."""
    try:
        return analytics_scope.traffic_view(db, cur.client.id, days, date_from, date_to, source, scope)
    except (traffic_sources.ReportError, analytics_scope.RangeError) as exc:
        raise HTTPException(422, str(exc)) from None
