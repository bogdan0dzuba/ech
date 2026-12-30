"""Просьба к Яндексу обойти страницу (Issue #2053, решение __PR__, docs/CABINET.md, раздел «Сборщик Вебмастера»): какие
страницы и когда. Сам вызов yandex_api.webmaster_recrawl, порядок и права webmaster_collect.ClientRun.recrawl.

О новой статье на сайте клиента Яндекс узнает, только когда придет сам, это могут быть недели. Просим:
- new: вышедшая статья, которой нет в поиске Яндекса и о которой мы еще не просили (список страниц в поиске пришел
  неполным, и о статье он молчит: просим, только если она вышла за CHANGED_FOR);
- changed: наша правка вышедшей страницы (site_edit, page_edit) за CHANGED_FOR, после которой мы еще не просили.
Один повод это одна принятая просьба. Не приняли: снова на следующий день, но не больше TRIES раз за CHANGED_FOR.
Отказ «нет права» касается всего сайта: REFUSED_FOR не просим ничего, пока Яндекс не выдал доступ заново.

Память это журнал клиента (audit_log, ACTION): object_id хеш адреса, detail повод, итог, остаток предела и хеш сайта
Вебмастера, без самих адресов. Потерянная
запись дает лишнюю просьбу, на нее Яндекс отвечает «уже в очереди»."""
import hashlib
from collections import Counter
from datetime import datetime, timedelta
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import article_results
from echo_api import connections as conns
from echo_api.models import ArticleResult, AuditLog, Connection, PageEdit, SiteEdit
from echo_api.yandex_api import host_of

ACTION = "webmaster.recrawl"
ACCEPTED = frozenset({"ok", "known"})  # принято или уже стоит в очереди Яндекса
NO_RIGHT = frozenset({"forbidden", "host_not_verified", "host_not_found"})
QUOTA = "quota_exceeded"  # дневной предел сайта кончился: о самой странице ничего не говорит
PER_DAY = 5  # просьб за сутки на клиента: дневной предел Яндекса общий с тем, что клиент просит сам
READS = 10  # страниц читаем за прогон, чтобы не звать робота на закрытую или ненайденную
TRIES = 5
CHANGED_FOR = timedelta(days=30)
REFUSED_FOR = timedelta(days=7)
DAY = timedelta(hours=20)  # суточный запуск идет с разбросом: при 24 часах просьбы сдвигались бы на сутки


class Page(NamedTuple):
    url: str
    key: str
    why: str  # new, changed


def key(url: str) -> str:
    from echo_api.webmaster_collect import url_key  # webmaster_collect -> webmaster_recrawl: импорт на месте

    return hashlib.sha256("\n".join(url_key(url)).encode()).hexdigest()[:24]


def site_key(subject: str) -> str:
    return hashlib.sha256(subject.encode()).hexdigest()[:12]


def _refused(db: Session, client_id, subject: str, log, at: datetime) -> bool:
    """Последний ответ Яндекса был «нет права» на этот сайт, и доступ с тех пор не выдавали заново."""
    if not log or log[-1].detail.get("result") not in NO_RIGHT or log[-1].created_at <= at - REFUSED_FOR:
        return False
    renewed = db.scalar(select(Connection.refreshed_at).where(
        Connection.client_id == client_id, Connection.provider == conns.PROVIDER))
    return log[-1].detail.get("site") == site_key(subject) and not (renewed and renewed > log[-1].created_at)


def _edits(db: Session, client_id, since: datetime) -> dict[str, tuple[str, datetime]]:
    """{ключ: (адрес, когда правка видна на сайте)}: последняя правка или ее возврат."""
    found = [(url, at) for url, done, back in db.execute(select(
        SiteEdit.post_url, SiteEdit.verified_at, SiteEdit.rolled_back_at).where(SiteEdit.client_id == client_id))
        for at in (done, back)]
    found += db.execute(select(PageEdit.url, PageEdit.verified_at).where(PageEdit.client_id == client_id)).all()
    out: dict[str, tuple[str, datetime]] = {}
    for url, at in found:
        if at is None or at < since:
            continue
        k = key(url)
        if k not in out or at > out[k][1]:
            out[k] = (url, at)
    return out


def _states(db: Session, client_id, subject: str) -> dict:
    """{публикация: in_search или not_in_search} по последней полной выборке Вебмастера."""
    return {pid: state for pid, state in db.execute(select(ArticleResult.publication_id, ArticleResult.state).where(
        ArticleResult.client_id == client_id, ArticleResult.source == article_results.SOURCE_INDEX,
        ArticleResult.subject == subject))}


def wanted(db: Session, client_id, host: str, subject: str, at: datetime) -> tuple[list[Page], int, bool]:
    """(о каких страницах просить, сколько просьб еще можно сегодня, отказано ли в праве). Новые статьи первыми."""
    log = db.execute(select(AuditLog.object_id, AuditLog.created_at, AuditLog.detail).where(
        AuditLog.client_id == client_id, AuditLog.action == ACTION).order_by(AuditLog.id)).all()
    accepted: dict[str, datetime] = {}
    failed: Counter = Counter()
    left, tried = PER_DAY, set()
    for k, when, detail in log:
        result = detail.get("result")
        if result in ACCEPTED:
            accepted[k] = when
        elif when > at - CHANGED_FOR and result != QUOTA:
            failed[k] += 1
        if when > at - DAY:
            if result not in ACCEPTED:
                tried.add(k)
            if not str(result).startswith("page_"):
                left = min(left - 1, detail.get("left", PER_DAY))
    if _refused(db, client_id, subject, log, at):
        return [], 0, True
    edits = _edits(db, client_id, at - CHANGED_FOR)
    states = _states(db, client_id, subject)
    recent = (at - CHANGED_FOR).date()
    out: dict[str, Page] = {}
    for pid, url, day in article_results.site_pages(db, client_id, limit=None):
        k, state = key(url), states.get(pid)
        if k not in accepted and (state == "not_in_search" or state is None and day >= recent):
            out.setdefault(k, Page(url, k, "new"))
    for k, (url, changed) in sorted(edits.items(), key=lambda e: e[1][1], reverse=True):
        if k not in accepted or accepted[k] < changed:
            out.setdefault(k, Page(url, k, "changed"))
    pages = [p for p in out.values() if host_of(p.url) == host and failed[p.key] < TRIES and p.key not in tried]
    return pages, max(0, left), False


def summary(db: Session, client_id) -> dict:
    """Для сводки сервера, без адресов: принято просьб, сколько из этих статей уже в поиске, последний итог и день."""
    log = db.execute(select(AuditLog.object_id, AuditLog.created_at, AuditLog.detail).where(
        AuditLog.client_id == client_id, AuditLog.action == ACTION).order_by(AuditLog.id)).all()
    accepted = {k for k, _, d in log if d.get("result") in ACCEPTED}
    found = db.execute(select(ArticleResult.publication_id).where(
        ArticleResult.client_id == client_id, ArticleResult.source == article_results.SOURCE_INDEX,
        ArticleResult.state == "in_search")).scalars().all()
    urls = {pid: key(url) for pid, url, _ in article_results.site_pages(db, client_id, limit=None)}
    return {"accepted": len(accepted), "refused": sum(d.get("result") not in ACCEPTED for _, _, d in log),
            "in_search": len({urls[p] for p in found if p in urls} & accepted),
            "last": log[-1].detail.get("result") if log else None, "at": log[-1].created_at if log else None}
