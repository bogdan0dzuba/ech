"""Сводка посещений общего проекта из сохраненных дневных итогов Метрики."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from echo_api.models import Site, SiteTrafficDay

_MSK = timezone(timedelta(hours=3))


def team_metrics(db, client_id):
    """Последние 28 завершенных дней. Пропуски не считаются нулями."""
    today = datetime.now(_MSK).date()
    first = today - timedelta(days=28)
    days = [first + timedelta(days=i) for i in range(28)]
    counter = db.scalar(select(Site.metrika_counter_id).where(Site.client_id == client_id))
    visits = {}
    if counter:
        rows = db.execute(select(SiteTrafficDay.day, SiteTrafficDay.visits).where(
            SiteTrafficDay.client_id == client_id,
            SiteTrafficDay.subject == str(counter),
            SiteTrafficDay.bucket == "total",
            SiteTrafficDay.system == "",
            SiteTrafficDay.day >= first,
            SiteTrafficDay.day < today,
        )).all()
        visits = dict(rows)
    return {
        "visits_28d": sum(visits[d] for d in days) if len(visits) == len(days) else None,
        "visits_trend": [{"day": d.isoformat(), "visits": visits.get(d)} for d in days],
    }
