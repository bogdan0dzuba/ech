"""Страницы и статьи сайта по данным Метрики (решение 857): GET /api/site/pages?period=28|90|start.

Только чтение, Яндекс не вызывается: снимки пишет сборщик Метрики (echo_api.site_pages.refresh). Видят те же, кто
видит «Здоровье сайта»: участники клиента и админ в режиме «поддержка» (только чтение; это числа Метрики, не Google,
решение 110 их не скрывает). Ответ для вкладки «Страницы и статьи» раздела «Аналитика».
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from echo_api import site_pages
from echo_api.api_routes import Current, current
from echo_api.database import get_db

router = APIRouter(prefix="/api/site")


@router.get("/pages")
def get_site_pages(period: str = "28", cur: Current = Depends(current), db: Session = Depends(get_db)):
    try:
        return site_pages.safe_report(db, cur.client.id, period)
    except site_pages.ReportError as exc:
        raise HTTPException(422, str(exc)) from None
