"""Недельный отчет клиенту (Issue #719, B5.9, docs/WEEKLY-REPORT.md, раздел 7.1): только чтение сохраненных частей.

GET /api/reports/weekly: список недель проекта вкладки (неделя, статус, дата сборки, код источников) и состояние
ближайшей несобранной недели. GET /api/reports/weekly/{week_start}: части недели. Проект берется из current (заголовок
вкладки или cookie, решение 107), чужой проект не читается; в ответе проект назван, чтобы ссылка на отчет несла его.

Видимость как у «Здоровья сайта»: участники клиента и админ в режиме «поддержка» (только чтение). У поддержки части
Google приходят без чисел и без текста (`support_hidden`, решение 110). Яндекс, Google и внешние сервисы здесь не
вызываются.
"""
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from echo_api import weekly_report
from echo_api.api_routes import Current, current
from echo_api.database import get_db

router = APIRouter(prefix="/api/reports")
LIMIT_MAX = 60


@router.get("/weekly")
def get_weekly_list(limit: int = 26, cur: Current = Depends(current), db: Session = Depends(get_db)):
    if not 1 <= limit <= LIMIT_MAX:
        raise HTTPException(422, "bad_limit")
    body = weekly_report.list_weeks(db, cur.client.id, limit, hide_google=cur.outsider)
    body["project_id"] = str(cur.client.id)
    return body


@router.get("/weekly/{week_start}")
def get_weekly(week_start: str, cur: Current = Depends(current), db: Session = Depends(get_db)):
    try:
        week = date.fromisoformat(week_start)
    except ValueError:
        raise HTTPException(422, "bad_week") from None
    if week != weekly_report.monday(week):
        raise HTTPException(422, "bad_week")
    # находки для команды видны только в режиме «поддержка» (решение 110): сотрудник в чужом кабинете видит то же, что клиент
    body = weekly_report.week_view(db, cur.client.id, week, hide_google=cur.outsider, team=cur.support is not None)
    if body is None:
        raise HTTPException(404, "report_not_found")
    body["project_id"] = str(cur.client.id)
    return body
