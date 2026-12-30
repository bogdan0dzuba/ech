"""Статьи в ответах ИИ Google (Issue #2036, docs/AI-VISIBILITY.md, раздел 2): какие вышедшие статьи Google показал в
AI Overviews и AI Mode за 28 дней и сколько по ним перешли. Только чтение: снимок пишет сбор вклада статей
(article_contribution, источник google_genai, Search Console с scope=generativeAi).

Средней позиции и запросов в этом режиме Google не отдает. С общими числами поиска, замером нейросетей (#662) и
числами сайта (site_health, google_genai) не складывается. Нет показов это «пока не показывал», а не сбой; нет снимка
это «нет данных». Числа Google в режиме «поддержка» и чужому сотруднику не отдаются (решение 110)."""
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import article_contribution as ac
from echo_api import article_results
from echo_api import connections as conns
from echo_api.models import Article, ArticleWindow, ArticleWindowPage, Publication, Site, now

PERIOD = "28"


def view(db: Session, client_id, hide_google: bool = False, today: date | None = None) -> dict:
    """status ok: articles (статей, о которых Google мог сказать), shown (показал), items по убыванию показов."""
    body: dict = {"status": "no_data", "reason": None, "from": None, "to": None, "fetched_at": None, "stale": None,
                  "articles": None, "shown": None, "items": [], "last_error": None}
    if hide_google:
        return dict(body, reason="support_hidden")
    today = today or now().date()
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    pages = article_results.site_pages(db, client_id)
    win = ac.pages_in(pages, today - timedelta(days=ac.LAG_DAYS))
    reason = ac.google_closed(site, conns.get(db, client_id, provider=conns.GOOGLE), win)
    if reason is not None or site is None or not win:
        return dict(body, reason=reason or "no_articles")
    subject = site.gsc_site_url or ""
    row = db.get(ArticleWindow, (client_id, ac.GENAI, PERIOD))
    if row is None or row.subject != subject[:300]:
        return dict(body, reason="not_collected_yet")
    if row.status == "error":
        body["last_error"] = row.error
    if row.fetched_at is None or row.day_from is None or row.day_to is None:
        return dict(body, status="error", reason="error")
    then = ac.pages_in(pages, row.day_to)
    shared = ac.shared_addresses(pages, row.day_to)  # числа такого адреса записаны другой статье
    ours = {pid: (url, day) for pid, url, day in then if pid not in shared and ac.in_property(subject, url)}
    rows = db.execute(select(ArticleWindowPage, Article.title).join(
        Publication, Publication.id == ArticleWindowPage.publication_id).join(
        Article, Article.id == Publication.article_id).where(
        ArticleWindowPage.client_id == client_id, ArticleWindowPage.source == ac.GENAI,
        ArticleWindowPage.period == PERIOD)).all()
    shown = sorted((r for r in rows if r[0].publication_id in ours),
                   key=lambda r: (-r[0].impressions, -r[0].clicks, str(r[0].publication_id)))
    # список статей с тех пор другой (сменился адрес, статью вернули): о новых адресах Google не спрашивали
    changed = row.pages_fp != ac.fingerprint(then, ac.GENAI)
    if not ours or changed and not shown:
        return dict(body, reason="not_collected_yet")
    old = (today - row.fetched_at.date()).days > ac.FRESH_DAYS
    return dict(body, status="ok", **{"from": row.day_from.isoformat(), "to": row.day_to.isoformat()},
                fetched_at=row.fetched_at.isoformat(), stale=old or changed, articles=len(ours), shown=len(shown),
                items=[{"publication_id": str(p.publication_id), "title": title, "url": ours[p.publication_id][0],
                        "published_on": ours[p.publication_id][1].isoformat(), "impressions": p.impressions,
                        "clicks": p.clicks} for p, title in shown])
