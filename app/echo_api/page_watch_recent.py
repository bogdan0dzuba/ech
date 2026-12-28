"""Берет ли Google последние вышедшие статьи (Issue #1827, docs/PAGE-WATCH.md, раздел 3): второе правило, по которому
проверка страниц сама останавливает выпуск. Первое (page_watch_gate.decide_auto) ждет 50 непрочитанных страниц, а это
около двух месяцев выпуска; это видит сбой, как только десятая статья отстоится 14 дней.

Окно: ARTICLES последних статей нынешнего сайта старше MIN_AGE_DAYS, не снятых и не убранных нами (page_merge). В глубь
истории окно не уходит: старые взятые статьи скрыли бы, что новые не берутся. Не взял это «не прочитал» и «прочитал и не
взял». Остальное выпуск не останавливает: неизвестность (не проверено или проверено давно, адреса нет в карте сайта,
отказ или незнакомый ответ) и ошибки сайта (noindex, 404, переадресация, не открылась, главным выбран другой адрес).
Но и не возобновляет: для этого Google должен взять статьи."""
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import page_merge
from echo_api.article_results import MIN_AGE_DAYS, site_pages
from echo_api.models import PageMergeItem, PageWatch, PageWatchPage, Site
from echo_api.page_watch_gate import STUCK_BUCKETS
from echo_api.publishing.page_links import page_id
from echo_api.webmaster_collect import url_key
from echo_api.yandex_api import host_of

ARTICLES = 10
RESUME = 4  # статей не в индексе, с которыми выпуск возобновляется: на одну меньше половины, чтобы не дребезжал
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


def _window(db: Session, client_id, at: datetime) -> list[tuple[str, str]]:
    """Ключи адресов статей окна, новые первыми."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    if site is None:
        return []
    ours = {page_id(url) for url in db.scalars(select(PageMergeItem.url).where(
        PageMergeItem.site_id == site.id, page_merge.gone()))}
    today = at.astimezone(UTC).date()
    keys: list[tuple[str, str]] = []
    for _pid, url, day in site_pages(db, client_id):  # новые первыми
        key = url_key(url)
        if ((today - day).days >= MIN_AGE_DAYS and host_of(url) == host_of(site.url) and page_id(url) not in ours
                and key not in keys):
            keys.append(key)
    return keys[:ARTICLES]


def urls(db: Session, client_id, at: datetime) -> list[str]:
    """Адреса карты сайта со статьями окна: их проход спрашивает первыми, иначе на сайте, который за неделю не обойти,
    их состояние устаревало бы и запрет не снялся."""
    keys = set(_window(db, client_id, at))
    return [url for url in db.scalars(select(PageWatchPage.url).where(PageWatchPage.client_id == client_id))
            if url_key(url) in keys] if keys else []


def look(db: Session, client_id, at: datetime) -> Recent:
    """Только чтение и только этот клиент."""
    keys = _window(db, client_id, at)
    states = {url_key(url): bucket for url, bucket in db.execute(select(PageWatchPage.url, PageWatchPage.bucket).where(
        PageWatchPage.client_id == client_id, PageWatchPage.inspected_at >= at - FRESH))} if keys else {}
    found = [states.get(key) for key in keys]
    return Recent(len(keys), sum(1 for b in found if b in STUCK_BUCKETS), found.count("indexed"))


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
