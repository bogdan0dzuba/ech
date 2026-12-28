"""Страницы и статьи сайта по данным Метрики (решение 872): GET /api/site/pages?period=28|90|start|custom.

Только чтение, Яндекс не вызывается: снимки пишет сборщик Метрики (echo_api.site_pages.refresh). Видят те же, кто
видит «Здоровье сайта»: участники клиента и админ в режиме «поддержка» (только чтение; это числа Метрики, не Google,
решение 110 их не скрывает). Ответ для вкладки «Страницы и статьи» раздела «Аналитика».
У period=custom обязательны from и to (YYYY-MM-DD, по Москве), как у /api/site/health/periods.
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from echo_api import analytics_scope, site_pages
from echo_api.api_routes import Current, current
from echo_api.database import get_db

router = APIRouter(prefix="/api/site")


@router.get("/pages")
def get_site_pages(period: str = "28", date_from: str | None = Query(None, alias="from"),
                   date_to: str | None = Query(None, alias="to"), cur: Current = Depends(current),
                   db: Session = Depends(get_db)):
    try:
        window = analytics_scope.parse_range(period, date_from, date_to)
        return site_pages.safe_report(db, cur.client.id, period, window)
    except (site_pages.ReportError, analytics_scope.RangeError) as exc:
        raise HTTPException(422, str(exc)) from None
