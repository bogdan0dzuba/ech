"""Результаты работы Echo AI для Главной (Issue #865, пакет П3): GET /api/home/results?period=28|90|start.

Только чтение, сервисы не вызываются (echo_api.echo_results). Видят участники клиента и админ в режиме «поддержка»
(числа Google ему скрыты, решение 110). Подробности чисел остаются в «Аналитике» (решение 134).
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from echo_api import echo_results
from echo_api.api_routes import Current, current
from echo_api.database import get_db

router = APIRouter(prefix="/api/home")


@router.get("/results")
def get_home_results(period: str = "28", cur: Current = Depends(current), db: Session = Depends(get_db)):
    try:
        return echo_results.view(db, cur.client.id, period, hide_google=cur.support is not None)
    except echo_results.PeriodError as exc:
        raise HTTPException(422, str(exc)) from None
