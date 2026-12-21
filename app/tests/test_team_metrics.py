"""Сводка команды: только итог Метрики выбранного сайта (Issue #1194)."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from echo_api.models import Client, Site, SiteTrafficDay
from echo_api.team_metrics import team_metrics

MSK = timezone(timedelta(hours=3))


def test_team_metrics_scopes_counter_client_bucket_and_days(db):
    client = Client(name="Первый", slug=str(uuid4()))
    other = Client(name="Другой", slug=str(uuid4()))
    db.add_all([client, other])
    db.flush()
    db.add_all([Site(client_id=client.id, url="one.example", metrika_counter_id=123),
                Site(client_id=other.id, url="two.example", metrika_counter_id=456)])
    today = datetime.now(MSK).date()
    days = [today - timedelta(days=i) for i in range(1, 29)]

    def row(cid, subject, day, visits, bucket="total", system=""):
        return SiteTrafficDay(client_id=cid, subject=subject, day=day, visits=visits,
                              bucket=bucket, system=system, fetched_at=datetime.now(MSK))

    db.add_all([row(client.id, "123", d, 2) for d in days])
    db.add_all([row(other.id, "123", days[0], 900),
                row(client.id, "456", days[0], 800),
                row(client.id, "123", days[0], 700, "direct"),
                row(client.id, "123", today, 600),
                row(client.id, "123", today - timedelta(days=29), 500)])
    db.flush()
    result = team_metrics(db, client.id)
    assert result["visits_28d"] == 56
    assert [p["day"] for p in result["visits_trend"]] == [d.isoformat() for d in reversed(days)]
    assert [p["visits"] for p in result["visits_trend"]] == [2] * 28
    assert team_metrics(db, other.id)["visits_28d"] is None


def test_team_metrics_missing_days_and_counter_change(db):
    client = Client(name="Сайт", slug=str(uuid4()))
    db.add(client)
    db.flush()
    site = Site(client_id=client.id, url="site.example", metrika_counter_id=123)
    db.add(site)
    day = datetime.now(MSK).date() - timedelta(days=1)
    db.add(SiteTrafficDay(client_id=client.id, subject="123", day=day, bucket="total", system="", visits=0,
                          fetched_at=datetime.now(MSK)))
    db.flush()
    result = team_metrics(db, client.id)
    assert result["visits_28d"] is None
    assert result["visits_trend"][-1]["visits"] == 0
    assert result["visits_trend"][-2]["visits"] is None
    site.metrika_counter_id = 456
    db.flush()
    assert all(p["visits"] is None for p in team_metrics(db, client.id)["visits_trend"])
    site.metrika_counter_id = None
    db.flush()
    assert team_metrics(db, client.id)["visits_28d"] is None
