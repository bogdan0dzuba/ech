"""Результаты по вышедшим статьям (Issue #453): GET /api/published/results. Только чтение.

Видят все участники клиента; админ в режиме «поддержка» видит статусы, но не числа Google (решение 110). Число для
каждого отрезка приходит со своим источником, периодом и датой получения; «нет данных» и «рано судить» это статусы, а не
нули (echo_api.article_results).

GET /api/published/works: какие статьи клиента люди чаще находят в поиске (article_review.works), словами для клиента:
то же слово получают авторы. Отдельно, чтобы таблица статей его не ждала и от его сбоя не падала; чисел Google в нем
нет."""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from echo_api import article_results, article_review, article_traits
from echo_api.api_routes import Current, current
from echo_api.database import get_db
from echo_api.models import now

router = APIRouter()


@router.get("/api/published/results")
def published_results(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return article_results.build_view(db, cur.client.id, hide_google=cur.outsider)


@router.get("/api/published/works")
def published_works(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return article_traits.told(article_review.works(db, cur.client.id, now().date()))
