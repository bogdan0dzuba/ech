"""Входящие ссылки сайта клиента и страницы для ссылок на новую статью, админка (Issue #971, решение 1003).

Раздел «clients», только чтение, ничего не пишется и сайт не запрашивается: данные берутся из сохраненного плана
оптимизации клиента (site_plan_service, блок `links` и индекс страниц `pages`), поэтому у каждого клиента свой план и свой
сайт: чужой client_id в запросе не читает ничего, кроме плана этого клиента, а статья ищется только среди статей этого клиента.
GET /api/admin/clients/{id}/site-links: состояние входящих ссылок (только по полному обходу, иначе no_data с причиной),
вышедшие статьи Echo AI и у каких нет входящих ссылок.
GET /api/admin/clients/{id}/site-links/suggest?article_id=... или ?topic=...: до трех страниц сайта для ссылки на статью.
Передача этого списка в задания тредам не делается (согласуется с #860 отдельным решением).
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import site_baseline as sb
from echo_api import site_links, site_plan_service
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.models import Article, Publication, Site, SitePlan
from echo_api.route_tools import client_id_or_none, reply

router = APIRouter(prefix="/api/admin/clients", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")


def _plan(db: Session, cid) -> tuple[dict | None, str | None]:
    """Сохраненный план ТЕКУЩЕГО адреса сайта клиента и причина, если его нет. Итог прежнего адреса, пока новый не проверен
    (в том числе когда его проверка оборвалась), планом нового сайта не считается (решение 987, как strategy_service)."""
    row = db.scalar(select(SitePlan).where(SitePlan.client_id == cid))
    site = db.scalar(select(Site).where(Site.client_id == cid))
    if row is None or not isinstance(row.result, dict) or site_plan_service.interrupted(row.result) > 0 or site is None:
        return None, "план оптимизации сайта еще не собран"
    if row.site_url != site.url or site_plan_service.own_result(row.result, site.url) is None:
        return None, "адрес сайта сменился, план нового адреса еще не собран: запустите проверку заново"
    return row.result, None


@router.get("/{client_id}/site-links")
def site_links_get(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    cid = client_id_or_none(db, client_id)
    if cid is None:
        return reply({"error": "not_found"}, 404)
    plan, why = _plan(db, cid)
    if plan is None or plan.get("status") != "ok":
        return reply({"status": "no_data", "reason": why or "план оптимизации сайта еще не собран", "checked_at": None, "pages": [],
                       "articles": []})
    links = plan.get("links")
    if not isinstance(links, dict):  # план собран до пакета П1б
        links = {"status": "no_data", "reason": "в этом плане входящие ссылки не считались: запустите проверку заново",
                 "pages": [], "articles": []}
    return reply({"status": links["status"], "reason": links.get("reason"), "checked_at": plan.get("checked_at"),
                   "site_url": plan.get("site_url"), "partial": bool((plan.get("crawl") or {}).get("partial")),
                   "pages": links.get("pages") or [], "articles": links.get("articles") or []})


@router.get("/{client_id}/site-links/suggest")
def site_links_suggest(client_id: str, article_id: str | None = Query(None, max_length=64),
                       topic: str | None = Query(None, max_length=200), admin: Admin = Depends(require_clients),
                       db: Session = Depends(get_db)):
    cid = client_id_or_none(db, client_id)
    if cid is None:
        return reply({"error": "not_found"}, 404)
    if bool(article_id) == bool(topic):
        return reply({"error": "bad_request", "reason": "нужен ровно один параметр: article_id или topic"}, 422)
    plan, why = _plan(db, cid)
    article_url, linked, title = None, (), topic
    if article_id:
        try:
            aid = sb.parse_id(article_id)
        except sb.BaselineError:
            return reply({"error": "not_found"}, 404)
        row = db.execute(select(Article.title, Publication.url)
                         .join(Publication, (Publication.article_id == Article.id) & (Publication.channel == "site"), isouter=True)
                         .where(Article.id == aid, Article.client_id == cid)).first()
        if row is None:
            return reply({"error": "not_found"}, 404)  # чужая или несуществующая статья
        title, article_url = row
        for a in ((plan or {}).get("links") or {}).get("articles") or []:
            if a.get("id") == str(aid):
                linked = [u for u in a.get("from") or []]
    if plan is None:  # плана текущего адреса нет: страницы прежнего сайта не предлагаются
        return reply({"status": "no_data", "reason": why, "topic": title, "pages": []})
    out = site_links.suggest(plan, title, article_url=article_url, linked_from=linked)
    out["topic"] = title
    return reply(out)

