"""Результаты по вышедшим статьям (Issue #453): GET /api/published/results. Только чтение.

Видят все участники клиента; админ в режиме «поддержка» видит статусы, но не числа Google (решение 110). Число для
каждого отрезка приходит со своим источником, периодом и датой получения; «нет данных» и «рано судить» это статусы, а не
нули (echo_api.article_results). works: какие статьи клиента люди чаще находят в поиске (article_review.works), словами
для клиента: то же слово получают авторы."""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from echo_api import article_results, article_review, article_traits, post_results
from echo_api.api_routes import Current, current
from echo_api.database import get_db
from echo_api.models import now

router = APIRouter()


@router.get("/api/published/results")
def published_results(cur: Current = Depends(current), db: Session = Depends(get_db)):
    monday = post_results.monday(now()).date()
    return article_results.build_view(db, cur.client.id, hide_google=cur.outsider) | {
        "works": article_traits.told(article_review.works(db, cur.client.id, monday))}
