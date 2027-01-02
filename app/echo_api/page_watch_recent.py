"""Берет ли Google последние вышедшие статьи (Issue #1827, docs/PAGE-WATCH.md, раздел 3): второе правило, по которому
проверка страниц сама останавливает выпуск. Первое (page_watch_gate.decide_auto) ждет 50 непрочитанных страниц, а это
около двух месяцев выпуска; это видит сбой, как только десятая статья отстоится 14 дней.

Окно: ARTICLES последних статей нынешнего сайта старше MIN_AGE_DAYS, не снятых и не убранных нами (page_merge). В глубь
истории окно не уходит: старые взятые статьи скрыли бы, что новые не берутся. Не взял это «не прочитал» и «прочитал и не
взял». Остальное выпуск не останавливает: неизвестность (не проверено или проверено давно, адреса нет в карте сайта,
отказ или незнакомый ответ) и ошибки сайта (noindex, 404, переадресация, не открылась, главным выбран другой адрес).
Но и не возобновляет: для этого Google должен взять статьи.

Статьи блога на поддомене клиента (решение 2035) в окне наравне со статьями сайта. Их адреса берем у себя, а не из
карты блога: спрашиваем Google о статьях окна (blog_urls), остальные страницы поддомена не проверяем. В долю страниц
сайта, очередь работы и причины они не входят."""
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import blog as client_blog
from echo_api import page_merge
from echo_api.article_results import MIN_AGE_DAYS, site_pages
from echo_api.google_api import gsc_matches
from echo_api.models import Article, ClientBlog, PageMergeItem, PageWatch, PageWatchPage, Publication, Site
from echo_api.page_watch_gate import STUCK_BUCKETS
from echo_api.publishing.page_links import page_id
from echo_api.webmaster_collect import url_key
from echo_api.yandex_api import host_of

ARTICLES = 10
RESUME = 4  # статей не в индексе, с которыми выпуск возобновляется: на одну меньше половины, чтобы не дребезжал
REASONS = {"not_crawled": "not_crawled", "crawled_not_indexed": "google_not_taken"}  # коды причин, как в очереди
FRESH = timedelta(days=7)  # состояние старше не считается, как и в доле (page_watch.FRESH)


class Recent(NamedTuple):
    articles: int
    stuck: int
    indexed: int

    @property
    def bad(self) -> bool:
        """Не взял больше половины полного окна, что бы ни оказалось с остальными."""
        return self.articles == ARTICLES and self.stuck * 2 > ARTICLES

    @property
    def good(self) -> bool:
        """Неполное окно тоже годится: слабые статьи убрали, а новых под запретом не будет."""
        return self.articles - self.indexed <= RESUME


def _blog(db: Session, site: Site) -> ClientBlog | None:
    """Действующий блог на поддомене. Клиент ответил, что статьи выходят в разделе сайта: остаток блога не считаем."""
    found = client_blog.get(db, site.client_id)
    if (found is None or not found.enabled or found.verified_at is None or site.blog_place == "path"
            or client_blog.issues(found, site)):
        return None
    return found


def _window(db: Session, client_id, at: datetime) -> dict[tuple[str, str], str]:
    """{ключ адреса: адрес} статей окна, новые первыми."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    if site is None:
        return {}
    found = _blog(db, site)
    hosts = {host_of(site.url)} | ({host_of(found.host)} if found is not None else set())
    ours = {page_id(url) for url in db.scalars(select(PageMergeItem.url).where(
        PageMergeItem.site_id == site.id, page_merge.gone()))}
    today = at.astimezone(UTC).date()
    out: dict[tuple[str, str], str] = {}
    for _pid, url, day in site_pages(db, client_id):  # новые первыми
        key = url_key(url)
        if ((today - day).days >= MIN_AGE_DAYS and host_of(url) in hosts and page_id(url) not in ours
                and key not in out and len(out) < ARTICLES):
            out[key] = url
    return out


def blog_urls(db: Session, client_id, subject: str, at: datetime) -> set[str]:
    """Адреса статей окна в блоге на поддомене, о которых можно спросить Google. Выбранный сайт Search Console
    поддомен не покрывает или клиент закрыл блог от поиска: пусто, и состояние этих статей остается неизвестным."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    found = _blog(db, site) if site is not None else None
    if found is None or not found.indexable or not gsc_matches(subject, "https://" + found.host):
        return set()
    return {url for url in _window(db, client_id, at).values() if host_of(url) == host_of(found.host)}


def own_pages(db: Session, client_id, pages: list) -> list:
    """Страницы карты самого сайта, без статей блога на поддомене: их состояние нужно только этому правилу, в долю,
    очередь, причины и числа сайта они не входят. pages: строки со столбцом url."""
    host = host_of(db.scalar(select(Site.url).where(Site.client_id == client_id)) or "")
    return [p for p in pages if host_of(p.url) == host]


def urls(db: Session, client_id, at: datetime) -> list[str]:
    """Проверяемые адреса со статьями окна: их проход спрашивает первыми, иначе на сайте, который за неделю не обойти,
    их состояние устаревало бы и запрет не снялся."""
    keys = _window(db, client_id, at)
    return [url for url in db.scalars(select(PageWatchPage.url).where(PageWatchPage.client_id == client_id))
            if url_key(url) in keys] if keys else []


def _states(db: Session, client_id, at: datetime) -> dict[str, str | None]:
    """{адрес статьи окна: свежее состояние у Google}, новые первыми. None: не знаем."""
    keys = _window(db, client_id, at)
    states = {url_key(url): bucket for url, bucket in db.execute(select(PageWatchPage.url, PageWatchPage.bucket).where(
        PageWatchPage.client_id == client_id, PageWatchPage.inspected_at >= at - FRESH))} if keys else {}
    return {url: states.get(key) for key, url in keys.items()}


def look(db: Session, client_id, at: datetime) -> Recent:
    """Только чтение и только этот клиент."""
    found = list(_states(db, client_id, at).values())
    return Recent(len(found), sum(1 for b in found if b in STUCK_BUCKETS), found.count("indexed"))


def stuck_articles(db: Session, client_id, at: datetime) -> tuple[list[dict], str | None]:
    """Статьи окна, которых Google не взял, новые первыми, и где они: site, blog (блог на поддомене) или both. Ни одной
    не знаем (состояния стерты или устарели): где все статьи окна. Окно пустое: None."""
    states = _states(db, client_id, at)
    site_host = host_of(db.scalar(select(Site.url).where(Site.client_id == client_id)) or "")
    stuck = {url: bucket for url, bucket in states.items() if bucket in STUCK_BUCKETS}
    titles = {url: title for url, title in db.execute(
        select(Publication.url, Article.title).join(Article, Article.id == Publication.article_id).where(
            Publication.client_id == client_id, Publication.url.in_(stuck)))}
    places = {"site" if host_of(url) == site_host else "blog" for url in stuck or states}
    return [{"url": url, "title": titles.get(url), "blog": host_of(url) != site_host,
             "reason": REASONS[bucket]} for url, bucket in stuck.items()], (
        "both" if len(places) > 1 else places.pop() if places else None)


def decide(row: PageWatch, got: Recent) -> bool:
    """Поставить или снять запрет по этому правилу. Ответ: поставлен сейчас. Снятый владельцем (released) сам не
    вернется, пока Google хоть раз не возьмет достаточно последних статей. Снял запрет по доле, и она еще не дошла до
    порога: слово владельца относится и к этому правилу, даже если десять статей набрались позже."""
    if got.good:
        row.recent_state = None
    elif row.recent_state is None and got.bad:
        row.recent_state, row.recent_alerted_at = "released" if row.auto_state == "released" else "held", None
        return row.recent_state == "held"
    return False
