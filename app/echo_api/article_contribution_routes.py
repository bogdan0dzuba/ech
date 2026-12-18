"""Вклад статей (Issue #604, B14.8): GET /api/site/articles-contribution?period=28|90|start|custom (custom с from и
to по Москве, суммой дней article_days, остаток Issue 865).

Только чтение, сервисы не вызываются: снимки пишет сборщик (echo_api.article_contribution). Видят участники клиента
и админ в режиме «поддержка» (числа Google ему скрыты, решение 110). Новый раздел кабинета не заводится (решение 134):
ответ для варианта «Статьи Echo AI» блока результатов на Главной и в Аналитике (экраны B14.11, B14.13).
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from echo_api import analytics_scope, article_contribution, article_days
from echo_api.api_routes import Current, current
from echo_api.database import get_db

router = APIRouter(prefix="/api/site")


@router.get("/articles-contribution")
def get_articles_contribution(period: str = "28", date_from: str | None = Query(None, alias="from"),
                              date_to: str | None = Query(None, alias="to"), cur: Current = Depends(current),
                              db: Session = Depends(get_db)):
    try:
        custom = analytics_scope.parse_range(period, date_from, date_to)
        if custom is not None:
            return article_days.view(db, cur.client.id, custom[0], custom[1], hide_google=cur.support is not None)
        return article_contribution.view(db, cur.client.id, period, hide_google=cur.support is not None)
    except (article_contribution.PeriodError, analytics_scope.RangeError) as exc:
        raise HTTPException(422, str(exc)) from None
