"""Страница «Здоровье сайта» (Issue #114): GET /api/site/health. Только чтение, Яндекс и сайт клиента не вызываются.

Видят все участники клиента и админ в режиме «поддержка» (только чтение). Числа появляются от сборщиков через
site_health.record; платных запросов и действий у клиентов этот маршрут не делает.
"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from echo_api import site_health
from echo_api.api_routes import Current, current
from echo_api.database import get_db

router = APIRouter(prefix="/api/site")


@router.get("/health")
def get_site_health(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return site_health.build(db, cur.client.id)
