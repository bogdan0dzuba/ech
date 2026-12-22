"""Чтение статей читателями (Issue #858): GET /api/site/articles/{id}/reading, GET /api/site/articles-reading и
GET /api/articles/{article_id}/reading (для карточки статьи, которая знает статью, а не публикацию).

Только чтение, сервисы не вызываются: недели пишет сборщик (echo_api.article_reading). Видят участники клиента. Режим
«поддержка» эти маршруты не видит: у /api/site/... их нет в support.ALLOWED_GET (ответ 403 support_forbidden, как у
articles-contribution), а у /api/articles/... префикс для поддержки открыт, поэтому запрет там явный. Данные только
Яндекса, решение 110 о числах Google не затрагивается; расширение списка поддержки отдельным решением. Новый раздел
кабинета не заводится (решение 134): ответ для карточки статьи и списка «Статьи» (экраны B14.12, B14.13).
"""
import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from echo_api import article_reading
from echo_api.api_routes import Current, current
from echo_api.database import get_db

router = APIRouter(prefix="/api/site")
by_article_router = APIRouter(prefix="/api/articles")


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


@by_article_router.get("/{article_id}/reading")
def get_reading_by_article(article_id: uuid.UUID, weeks: int = article_reading.HISTORY_WEEKS,
                           cur: Current = Depends(current), db: Session = Depends(get_db)):
    """Чтение статьи для карточки кабинета (знает article_id). Префикс /api/articles у поддержки открыт, поэтому
    запрет режима «поддержка» здесь явный: как у остальных маршрутов чтения, 403 support_forbidden."""
    if cur.support is not None:
        raise HTTPException(403, "support_forbidden")
    try:
        return article_reading.card_for_article(db, cur.client.id, article_id, weeks)
    except article_reading.NotFound:
        raise HTTPException(404, "not_found") from None
    except article_reading.ReadingError as exc:
        raise HTTPException(422, str(exc)) from None
