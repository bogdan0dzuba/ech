"""Улучшение страниц без человека (Issue #1605, docs/PAGE-IMPROVE.md): GET /api/site/page-improve;
ссылки на страницы с мест 11-30 (Issue #2054, docs/PAGE-LIFT.md): GET /api/site/page-lift.

Только чтение: что Echo AI изменил сам и что показали числа. Читают участники проекта. Режим «поддержка» не видит, как
и «Страницы в поиске» (решение 110: здесь числа Google; пути нет в support.ALLOWED_GET). Включает и выключает владелец
проекта разрешением «Правка страниц» (page_edit_routes)."""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from echo_api import page_improve, page_lift
from echo_api.api_routes import Current, current
from echo_api.database import get_db

router = APIRouter()


@router.get("/api/site/page-improve")
def get_page_improve(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return page_improve.view(db, cur.client.id)


@router.get("/api/site/page-lift")
def get_page_lift(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return page_lift.view(db, cur.client.id)
