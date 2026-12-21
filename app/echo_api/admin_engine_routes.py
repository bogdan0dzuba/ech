"""Сводка движка для владельца платформы. Только агрегаты, без данных отдельных клиентов."""
from datetime import timedelta
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import String, case, cast, distinct, exists, func, select
from sqlalchemy.orm import Session

from echo_api.admin_routes import Admin, require_super
from echo_api.database import get_db
from echo_api.domain_names import ascii_domain, registrable_domain
from echo_api.models import Article, Client, Connection, Publication, Site, SiteMetric, now

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_super)])

# Решение 110: даты и числа данных Google скрыты в админке.
VISIBLE_SOURCES = ("speed", "indexing", "search", "goals", "diagnostics")


def _included():
    # NULL означает незаданный статус, такой клиент остается в сводке.
    return Client.status.is_distinct_from("deleted")


def _count_if(condition):
    return func.count(case((condition, 1)))


def _subject_matches():
    # Те же правила объекта измерения, что в site_health.subject_of.
    def normalized(column):
        return func.lower(func.rtrim(func.btrim(column), "/"))

    subject = case(
        (SiteMetric.source.in_(("indexing", "search", "diagnostics")), normalized(Site.webmaster_host_id)),
        (SiteMetric.source == "goals", cast(Site.metrika_counter_id, String)),
        else_=normalized(Site.url),
    )
    return SiteMetric.subject == subject


def _domain(url: str) -> str | None:
    try:
        host = urlsplit(url).hostname
        return registrable_domain(ascii_domain(host)) if host else None
    except ValueError:
        return None


def summary(db: Session) -> dict:
    moment = now()
    clients = db.execute(select(func.count(Client.id), _count_if(Client.status == "active"))
                         .where(_included())).one()
    yandex_active = db.scalar(select(func.count(Connection.id)).select_from(Connection)
                             .join(Client, Client.id == Connection.client_id)
                             .where(_included(), Connection.provider == "yandex", Connection.status == "active"))
    # При сбое источник сохраняет прежние числа и дату их получения.
    has_data = (func.jsonb_typeof(SiteMetric.data) == "object") & (
        func.jsonb_strip_nulls(SiteMetric.data) != func.jsonb_build_object())
    fresh = exists(select(1).where(SiteMetric.client_id == Site.client_id,
                                   SiteMetric.source.in_(VISIBLE_SOURCES), _subject_matches(), has_data,
                                   SiteMetric.fetched_at >= moment - timedelta(hours=24)))
    sites = db.execute(select(func.count(Site.id), _count_if(Client.site_off_at.is_(None)),
                              _count_if(Client.site_off_at.is_(None) & ~fresh))
                       .select_from(Site).join(Client, Client.id == Site.client_id).where(_included())).one()
    urls = db.scalars(select(Site.url).join(Client, Client.id == Site.client_id)
                      .where(_included(), Client.site_off_at.is_(None)))
    domains = {_domain(url) for url in urls} - {None}
    published_sites = db.scalar(
        select(func.count(distinct(Site.id))).select_from(Site)
        .join(Client, Client.id == Site.client_id)
        .join(Publication, Publication.client_id == Site.client_id)
        .where(_included(), Publication.channel == "site", Publication.status == "published",
               Publication.published_at >= moment - timedelta(days=30), Publication.published_at <= moment))
    metrics = db.execute(
        select(func.count(distinct(case((has_data, SiteMetric.client_id)))),
               func.max(case((has_data, SiteMetric.fetched_at))),
               _count_if(SiteMetric.status == "error"))
        .select_from(SiteMetric).join(Site, Site.client_id == SiteMetric.client_id)
        .join(Client, Client.id == SiteMetric.client_id)
        .where(_included(), SiteMetric.source.in_(VISIBLE_SOURCES), _subject_matches())
    ).one()
    articles = db.scalar(select(func.count(Article.id)).select_from(Article)
                         .join(Client, Client.id == Article.client_id).where(_included()))
    pubs = db.execute(
        select(func.count(distinct(case((Publication.status == "published", Publication.article_id)))),
               _count_if((Publication.mode == "auto") & (Publication.status == "pending")),
               _count_if((Publication.mode == "auto") & (Publication.status == "publishing")),
               _count_if(Publication.status == "failed"))
        .select_from(Publication).join(Client, Client.id == Publication.client_id).where(_included())
    ).one()
    return {
        "generated_at": moment.isoformat(),
        "clients": {"total": clients[0], "active": clients[1]},
        "connections": {"yandex_active": yandex_active},
        "sites": {"total": sites[0], "enabled": sites[1], "unique_domains": len(domains),
                  "without_data_24h": sites[2], "published_30d": published_sites},
        "analytics": {"sites_with_data": metrics[0], "latest_at": metrics[1].isoformat() if metrics[1] else None},
        "articles": {"total": articles, "published": pubs[0]},
        "queue": {"queued": pubs[1], "running": pubs[2]},
        "errors": {"publications": pubs[3], "analytics": metrics[2]},
    }


@router.get("/engine-status")
def engine_status(admin: Admin = Depends(require_super), db: Session = Depends(get_db)):
    return JSONResponse(summary(db), headers={"Cache-Control": "no-store"})
