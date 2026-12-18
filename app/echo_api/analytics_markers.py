"""Отметки на графике «Аналитики»: когда вышли статьи и когда проверена правка сайта (Issue #865, решение 879).

GET /api/site/health/markers?period=28|90|start|custom&from=&to=: за те же даты, что график, возвращает события двух
видов, каждое с адресом материала, чтобы экран открыл его по нажатию на точку:
- publication: статья Echo AI вышла на сайт клиента (publication.published_at по Москве, канал site, не снята);
- optimization: правка записи на сайте проверена после записи (site_edit.status verified, verified_at; решение 109:
  заголовок или краткое описание статьи, которую публиковали мы). Предложения, неудачные правки и откаты отметок
  не дают: «сделано» говорим только о проверенном.
Это журнал нашей работы, а не причина изменения чисел: экран не должен подписывать рост отметкой (AGENTS.md: рост не
приписывать нам без контрольной группы). Дни по Москве, как точки графика. Только клиент запроса (client_id).
Не больше LIMIT отметок каждого вида (новые первыми), truncated говорит, что период длиннее. Числа Google и данные
посетителей здесь не участвуют, поддержке ответ открыт префиксом /api/site/health."""
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import metric_days as md
from echo_api import site_health as sh
from echo_api.analytics_scope import RangeError, parse_range, today_msk
from echo_api.models import Article, Publication, SiteEdit

LIMIT = 200  # отметок каждого вида в ответе
FIELDS = ("title", "excerpt")


def _bounds(db: Session, client_id, period: str, date_from, date_to, today: date):
    """(первый день, последний день) или (None, None, причина)."""
    custom = parse_range(period, date_from, date_to, today)
    if custom is not None:
        return custom[0], custom[1], None
    if period in ("28", "90"):
        n = int(period)
        return today - timedelta(days=n - 1), today, None
    if period == "start":
        start = md.start_date(db, client_id)
        if start is None:
            return None, None, "start_unknown"
        return start, max(start, today), None
    raise RangeError("bad_period")


def _msk_edge(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=sh.MSK)


def _msk_day(value: datetime) -> date:
    return sh._aware(value).astimezone(sh.MSK).date()


def view(db: Session, client_id, period: str, date_from=None, date_to=None, today: date | None = None) -> dict:
    today = today or today_msk()
    first, last, reason = _bounds(db, client_id, period, date_from, date_to, today)
    body = {"period": period, "from": None, "to": None, "status": "ok", "reason": reason, "markers": [],
            "truncated": False, "limit": LIMIT}
    if first is None:
        body["status"] = "no_data"
        return body
    body.update({"from": first.isoformat(), "to": last.isoformat()})
    lo, hi = _msk_edge(first), _msk_edge(last + timedelta(days=1))
    pubs = db.execute(
        select(Publication.id, Publication.article_id, Publication.url, Publication.published_at, Article.title)
        .join(Article, Article.id == Publication.article_id)
        .where(Publication.client_id == client_id, Publication.channel == "site", Publication.status == "published",
               Publication.url.is_not(None), Publication.published_at.is_not(None),
               Publication.published_at >= lo, Publication.published_at < hi, Article.withdrawn_at.is_(None))
        .order_by(Publication.published_at.desc(), Publication.id).limit(LIMIT + 1)).all()
    edits = db.execute(
        select(SiteEdit.id, SiteEdit.publication_id, SiteEdit.post_url, SiteEdit.field, SiteEdit.verified_at,
               Publication.article_id, Article.title)
        .join(Publication, Publication.id == SiteEdit.publication_id)
        .join(Article, Article.id == Publication.article_id)
        .where(SiteEdit.client_id == client_id, Publication.client_id == client_id, SiteEdit.status == "verified",
               SiteEdit.verified_at.is_not(None), SiteEdit.verified_at >= lo, SiteEdit.verified_at < hi,
               Article.withdrawn_at.is_(None))
        .order_by(SiteEdit.verified_at.desc(), SiteEdit.id).limit(LIMIT + 1)).all()
    body["truncated"] = len(pubs) > LIMIT or len(edits) > LIMIT
    out = [{"kind": "publication", "day": _msk_day(at).isoformat(), "at": sh._iso(at), "publication_id": str(pid),
            "article_id": str(aid), "title": title, "url": url}
           for pid, aid, url, at, title in pubs[:LIMIT]]
    out += [{"kind": "optimization", "day": _msk_day(at).isoformat(), "at": sh._iso(at), "edit_id": str(eid),
             "publication_id": str(pid), "article_id": str(aid), "title": title, "url": url,
             "field": field if field in FIELDS else None}
            for eid, pid, url, field, at, aid, title in edits[:LIMIT]]
    body["markers"] = sorted(out, key=lambda m: (m["at"], m["kind"]))
    return body
