"""Вклад статей (Issue #604, B14.8): GET /api/site/articles-contribution?period=28|90|start|custom (custom с from и
to по Москве, суммой дней article_days, остаток Issue 865).

Только чтение, сервисы не вызываются: снимки пишет сборщик (echo_api.article_contribution). Видят участники клиента
и админ в режиме «поддержка» (числа Google ему скрыты, решение 110). Новый раздел кабинета не заводится (решение 134):
ответ для варианта «Статьи Echo AI» блока результатов на Главной и в Аналитике (экраны B14.11, B14.13).
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import analytics_scope, article_ai, article_contribution, article_days, article_results
from echo_api.api_routes import Current, current
from echo_api.database import get_db
from echo_api.models import Publication

router = APIRouter(prefix="/api/site")


@router.get("/article-visits")
def get_article_visits(period: str = "28", cur: Current = Depends(current), db: Session = Depends(get_db)):
    """Визиты из поиска по страницам за одно полное окно; без вызовов внешних сервисов."""
    if period not in ("28", "90"):
        raise HTTPException(422, "bad_period")
    first, last = article_contribution.bounds(period, analytics_scope.today_msk(), None)
    view = article_days.view(db, cur.client.id, first, last, hide_google=True)
    block = view.get("metrika") or {}
    complete = (
        block.get("status") == "ok"
        and block.get("to") == last.isoformat()
        and block.get("site", {}).get("visits") is not None
    )
    pages = article_results.site_pages(db, cur.client.id)
    identities = dict(db.execute(select(Publication.id, Publication.article_id).where(
        Publication.client_id == cur.client.id, Publication.channel == "site",
        Publication.id.in_([p[0] for p in pages]))).all()) if pages else {}
    sums = (
        {
            p.publication_id: p.visits
            for p in article_days._page_sums(db, cur.client.id, first, last)
            if p.source == "metrika"
        }
        if complete
        else {}
    )
    rest = (block.get("unnamed") or {}).get("visits") if complete else None
    shared = article_contribution.shared_addresses(pages, last)  # type: ignore[arg-type]  # у 28 и 90 дней всегда дата
    return {
        "period": period,
        "from": first.isoformat(),
        "to": last.isoformat(),
        "status": "ok" if complete else "no_data",
        "reason": None if complete else (block.get("reason") or view.get("reason") or "not_collected_yet"),
        # визиты из поиска, страницу которых Метрика не назвала: числа статей тогда «не меньше» (Issue #1926)
        "unnamed": rest,
        "items": [
            {
                "article_id": str(identities[pid]),
                "url": url,
                "published_on": day.isoformat(),
                # адрес занят другой статьей: ее визиты не ноль и не часть окна у прежней (Issue #928)
                "visits": (article_contribution.known(sums.get(pid, 0), rest)
                           if complete and day <= first and pid not in shared else None),
            }
            for pid, url, day in pages if pid in identities
        ],
    }


@router.get("/articles-contribution")
def get_articles_contribution(
    period: str = "28",
    date_from: str | None = Query(None, alias="from"),
    date_to: str | None = Query(None, alias="to"),
    cur: Current = Depends(current),
    db: Session = Depends(get_db),
):
    try:
        custom = analytics_scope.parse_range(period, date_from, date_to)
        if custom is not None:
            return article_days.view(db, cur.client.id, custom[0], custom[1], hide_google=cur.outsider)
        return article_contribution.view(db, cur.client.id, period, hide_google=cur.outsider)
    except (article_contribution.PeriodError, analytics_scope.RangeError) as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/articles-ai")
def get_articles_ai(cur: Current = Depends(current), db: Session = Depends(get_db)):
    """Какие статьи Google показал в ответах ИИ за 28 дней (Issue #2036). Режиму поддержки закрыто."""
    return article_ai.view(db, cur.client.id, hide_google=cur.outsider)
