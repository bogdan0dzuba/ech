"""Визиты и заявки по источнику визита (Issue #613, B14.17): GET /api/site/traffic-sources?days=28|90.

Только чтение, Яндекс не вызывается: числа пишет сборщик Метрики (echo_api.traffic_sources.refresh). Видят те же, кто
видит «Здоровье сайта»: участники клиента и админ в режиме «поддержка» (только чтение; это числа Метрики, не Google,
решение 110 их не скрывает). Новый раздел кабинета не заводится (решение 134): ответ для вкладки «Источники и заявки»
раздела «Аналитика» (экран B14.13).
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from echo_api import traffic_sources
from echo_api.api_routes import Current, current
from echo_api.database import get_db

router = APIRouter(prefix="/api/site")


@router.get("/traffic-sources")
def get_traffic_sources(days: int = 28, cur: Current = Depends(current), db: Session = Depends(get_db)):
    try:
        return traffic_sources.safe_report(db, cur.client.id, days)
    except traffic_sources.ReportError as exc:
        raise HTTPException(422, str(exc)) from None
