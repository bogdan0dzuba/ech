"""Посты в соцсетях и отклик на них (Issue #1131): GET /api/site/post-results. Только чтение, для участников проекта."""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from echo_api import post_results
from echo_api.api_routes import Current, current
from echo_api.database import get_db

router = APIRouter()


@router.get("/api/site/post-results")
def results(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return post_results.view(db, cur.client.id)
