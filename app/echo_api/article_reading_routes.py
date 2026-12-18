"""Чтение статей читателями (Issue #858): GET /api/site/articles/{id}/reading и GET /api/site/articles-reading.

Только чтение, сервисы не вызываются: недели пишет сборщик (echo_api.article_reading). Видят участники клиента. Режим
«поддержка» эти маршруты не видит: их нет в support.ALLOWED_GET, ответ 403 support_forbidden (как у
articles-contribution; данные только Яндекса, решение 110 о числах Google не затрагивается, расширение списка поддержки
отдельным решением). Новый раздел кабинета не
заводится (решение 134): ответ для карточки статьи и списка «Статьи» (экраны B14.12, B14.13).
"""
import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from echo_api import article_reading
from echo_api.api_routes import Current, current
from echo_api.database import get_db

router = APIRouter(prefix="/api/site")


@router.get("/articles/{publication_id}/reading")
def get_article_reading(publication_id: uuid.UUID, weeks: int = article_reading.HISTORY_WEEKS,
                        cur: Current = Depends(current), db: Session = Depends(get_db)):
    try:
        return article_reading.card(db, cur.client.id, publication_id, weeks)
    except article_reading.NotFound:
        raise HTTPException(404, "not_found") from None
    except article_reading.ReadingError as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/articles-reading")
def get_articles_reading(weeks: int = 4, cur: Current = Depends(current), db: Session = Depends(get_db)):
    try:
        return article_reading.listing(db, cur.client.id, weeks)
    except article_reading.ReadingError as exc:
        raise HTTPException(422, str(exc)) from None
