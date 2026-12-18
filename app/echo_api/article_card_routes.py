"""Карточка статьи (Issue #865, пакет П4): GET /api/articles/{id}/card. Только чтение, сервисы не вызываются.
Видят все участники клиента; админ в режиме «поддержка» (префикс /api/articles разрешен) видит статусы без чисел Google
(решение 110). Чужая и несуществующая статья отвечают одинаково (404 not_found)."""
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from echo_api import article_card
from echo_api.api_routes import Current, current
from echo_api.database import get_db

router = APIRouter()


@router.get("/api/articles/{article_id}/card")
def get_article_card(article_id: UUID, cur: Current = Depends(current), db: Session = Depends(get_db)):
    body = article_card.build(db, cur.client.id, article_id, hide_google=cur.support is not None)
    if body is None:
        return JSONResponse({"error": "not_found"}, status_code=404)
    return body
