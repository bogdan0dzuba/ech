"""Страница «Здоровье сайта» (Issue #114): GET /api/site/health. Только чтение, Яндекс и сайт клиента не вызываются.

Видят все участники клиента и админ в режиме «поддержка» (только чтение). Числа появляются от сборщиков через
site_health.record (числа Google в режиме «поддержка» скрыты); платных запросов и действий этот маршрут не делает.
GET /api/site/health/periods: числа источника за 28 дней, 90 дней или «с начала» из чисел одного дня и сравнение
(Issue #643, metric_days), те же правила видимости и то же сокрытие Google от поддержки.
GET /api/site/health/history: ряд одного источника по дням и сравнение двух окон (Issue #602, metric_history), те же
правила видимости; поддержке он открыт тем же префиксом /api/site/health, ряд Google ей не виден (решение 110).
GET /api/site/health/insights: блок «Что изменилось и что делать» по тем же числам периода (docs/WHAT-CHANGED.md,
insights), без внешних вызовов; у поддержки выводов по Google нет (решение 110).
GET /api/site/health/search-split: переходы из поиска по названию компании отдельно от остальных (search_split); у
поддержки чисел Google нет (решение 110).
GET /api/site/health/fresh: оперативные числа (сегодня, вчера, 7 дней) с пометкой «предварительные» и датой обновления
(решение 937, fresh_numbers). Сам маршрут сервисы не вызывает: если числа старше 15 минут, ставит обновление в фоне
(не в режиме «поддержка»); у поддержки чисел Google нет (решение 110).
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from echo_api import (
    analytics_markers,
    analytics_scope,
    fresh_numbers,
    insights,
    metric_days,
    metric_history,
    search_split,
    site_health,
)
from echo_api.api_routes import Current, current
from echo_api.database import get_db

router = APIRouter(prefix="/api/site")


@router.get("/health")
def get_site_health(cur: Current = Depends(current), db: Session = Depends(get_db)):
    body = site_health.build(db, cur.client.id)
    if cur.outsider:
        # режим «поддержка»: данных Google админ не видит (решение 110), только статус и причину
        body["sources"] = [site_health.hide_google_numbers(s) for s in body["sources"]]
    return body


@router.get("/health/history")
def get_site_health_history(source: str, weeks: int = metric_history.WEEKS_DEFAULT, cur: Current = Depends(current),
                            db: Session = Depends(get_db)):
    try:
        body = metric_history.safe_series(db, cur.client.id, source, weeks)
    except metric_history.HistoryError as exc:
        raise HTTPException(422, str(exc)) from None
    if cur.outsider:
        body = metric_history.hide_google(body)  # режим «поддержка»: ряда Google админ не видит (решение 110)
    return body


@router.get("/health/periods")
def get_site_health_periods(source: str, period: str = "28", scope: str = "all", date_from: str | None = Query(
        None, alias="from"), date_to: str | None = Query(None, alias="to"), cur: Current = Depends(current),
        db: Session = Depends(get_db)):
    """period = 28, 90, start или custom (с from и to, YYYY-MM-DD по Москве); scope = all, echo, rest (решение 879)."""
    try:
        body = analytics_scope.view(db, cur.client.id, source, period, scope, date_from, date_to,
                                    hide_google=cur.outsider)
    except (metric_days.DaysError, analytics_scope.RangeError) as exc:
        raise HTTPException(422, str(exc)) from None
    if cur.outsider:
        body = metric_days.hide_google(body)  # режим «поддержка»: чисел Google админ не видит (решение 110)
    return body


@router.get("/health/search-split")
def get_search_split(cur: Current = Depends(current), db: Session = Depends(get_db)):
    """Переходы из поиска по названию компании и без него за последнее собранное окно, до 28 дней (Issue #2055)."""
    return search_split.view(db, cur.client.id, hide_google=cur.outsider)


@router.get("/health/insights")
def get_site_health_insights(period: str = "28", date_from: str | None = Query(None, alias="from"),
                             date_to: str | None = Query(None, alias="to"), cur: Current = Depends(current),
                             db: Session = Depends(get_db)):
    """period = 28, 90, start или custom (с from и to, YYYY-MM-DD по Москве, решение 879)."""
    try:
        custom = analytics_scope.parse_range(period, date_from, date_to)
        return insights.build(db, cur.client.id, period, hide_google=cur.outsider, custom=custom)
    except (metric_days.DaysError, analytics_scope.RangeError) as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/health/markers")
def get_site_health_markers(period: str = "28", date_from: str | None = Query(None, alias="from"),
                            date_to: str | None = Query(None, alias="to"), cur: Current = Depends(current),
                            db: Session = Depends(get_db)):
    """Отметки на графике «Аналитики»: выход статей и проверенные правки сайта за период (решение 879)."""
    try:
        return analytics_markers.view(db, cur.client.id, period, date_from, date_to)
    except (metric_days.DaysError, analytics_scope.RangeError) as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/health/fresh")
def get_site_health_fresh(cur: Current = Depends(current), db: Session = Depends(get_db)):
    """Оперативные числа: сегодня, вчера, последние 7 дней (предварительные), по каждому источнику дата обновления,
    дата, до которой идут числа для анализа, и причина, если чисел нет (решение 937)."""
    if not cur.outsider:
        try:
            due = fresh_numbers.needs_refresh(db, cur.client.id)
            db.rollback()
            if due:
                fresh_numbers.schedule(cur.client.id)
        except Exception:  # noqa: BLE001 - постановка обновления не должна ронять ответ
            db.rollback()
    body = fresh_numbers.view(db, cur.client.id)
    if cur.outsider:
        body = fresh_numbers.hide_google(body)  # режим «поддержка»: чисел Google админ не видит (решение 110)
    return body
