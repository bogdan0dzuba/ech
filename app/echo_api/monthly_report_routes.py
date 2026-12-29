"""Месячный отчет клиенту (Issue #1315, docs/MONTHLY-REPORT.md): только чтение сохраненных частей.

GET /api/reports/monthly: месяцы проекта вкладки и ближайший отчет. GET /api/reports/monthly/{ГГГГ-ММ}: части месяца.
Проект из current (решение 107), чужой не читается. Поддержка читает отчет без чисел Google (решение 110) и
без замеров нейросетей: их раздел ей тоже закрыт (ai_panel_routes)."""
import re
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from echo_api import monthly_report
from echo_api.api_routes import Current, current
from echo_api.database import get_db

router = APIRouter(prefix="/api/reports")


@router.get("/monthly")
def get_monthly_list(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return monthly_report.list_months(db, cur.client.id) | {"project_id": str(cur.client.id)}


@router.get("/monthly/{month}")
def get_monthly(month: str, cur: Current = Depends(current), db: Session = Depends(get_db)):
    if not re.fullmatch(r"20[0-9]{2}-(0[1-9]|1[0-2])", month):
        raise HTTPException(422, "bad_month")
    body = monthly_report.month_view(db, cur.client.id, date.fromisoformat(month + "-01"),
                                     hide_google=cur.outsider, hide_ai=cur.support is not None)
    if body is None:
        raise HTTPException(404, "report_not_found")
    return body | {"project_id": str(cur.client.id)}
