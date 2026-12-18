"""Анализ бизнеса и сайта по этапам для кабинета (решение 958): GET /api/analysis.

Только чтение. Видят все участники клиента и админ в режиме «поддержка». Сами этапы запускают существующие механизмы
(первая диагностика, индекс страниц, первый сбор чисел, суточный прогон), этот маршрут только показывает их состояние.
"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from echo_api import client_analysis
from echo_api.api_routes import Current, current
from echo_api.config import Settings, get_settings
from echo_api.database import get_db

router = APIRouter(prefix="/api")


@router.get("/analysis")
def get_analysis(cur: Current = Depends(current), db: Session = Depends(get_db),
                 settings: Settings = Depends(get_settings)):
    return client_analysis.view(db, cur.client.id, settings.site_auto_plan)
