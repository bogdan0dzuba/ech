"""Проверка «дойдет ли правка до сайта» у подключенного репозитория (Issue #1584, docs/SITE-REPO.md, раздел 3а): когда
идет, где хранится и что останавливает. Сама проверка в `publishing/repo_reach.py`.

Идет в фоне после подтверждения формата и после разрешения на правку страниц, дальше из суточной проверки
репозиториев. Итог в `repo_access.reach` действует, пока те же репозиторий, формат и адрес сайта (`_key`).
"""
import hashlib
import json
import logging
import time
from collections import Counter
from collections.abc import Callable
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import alerts, crypto, github_app, repo_access, service_hold
from echo_api import webmaster_sitemap as sm
from echo_api.collect_budget import Budget, ClientTimeout
from echo_api.database import session_factory
from echo_api.models import Client, PageEdit, PageEditSetting, RepoAccess, now
from echo_api.publishing import github_repo as gh
from echo_api.publishing import live_page
from echo_api.publishing import repo_reach as rules
from echo_api.publishing.repo_detect import DetectError
from echo_api.publishing.repo_format import RepoFormat
from echo_api.yandex_api import host_of

log = logging.getLogger("echo_api.repo_reach")

GITHUB_BUDGET, SITEMAP_BUDGET = 60.0, 60.0  # секунд на одного клиента
PARTS = ("sources", "match", "updates", "removals")
# как часто проверять снова: отказ каждый день (его чинят), неизвестное раз в неделю, доказанное раз в месяц
AGAIN = {rules.NO: timedelta(hours=20), rules.UNKNOWN: timedelta(days=7)}
AGAIN_PROVEN = timedelta(days=30)
WORDS = {"sources": "у большинства страниц сайта нет исходников в основной ветке",
         "match": "страницы сайта не совпадают с исходниками",
         "updates": "выкладка не меняет вышедшие страницы",
         "removals": "выкладка не снимает удаленные страницы"}


class Deps:
    """Тесты подменяют GitHub и сайт."""

    transport = None

    def factory(self) -> Callable:
        return session_factory()

    def gateway(self) -> github_app.Gateway:
        return github_app.get_gateway()

    def head(self, url: str) -> live_page.Head:
        return live_page.head(url)

    def moved(self, url: str, target: str | None) -> str:
        return live_page.moved(url, target)

    def sitemap(self, origin: str) -> tuple:
        return sm.read(origin, budget=Budget(SITEMAP_BUDGET)).urls


def get_deps() -> Deps:
    return Deps()


def _key(row: RepoAccess, site_url: str) -> str:
    raw = json.dumps([row.repository_id, (row.repo or "").lower(), row.format, site_url], sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def current(db: Session, client_id) -> dict | None:
    """Итог для нынешних репозитория, формата и адреса сайта. None: проверки еще не было."""
    row, site = repo_access.get(db, client_id), repo_access.site_of(db, client_id)
    if row is None or site is None or not isinstance(row.reach, dict) or row.reach.get("key") != _key(row, site.url):
        return None
    return row.reach


def _proven(db: Session, client_id, repo: str | None) -> bool:
    """Наша правка в этом репозитории уже показана сайтом."""
    return db.scalar(select(PageEdit.id).where(
        PageEdit.client_id == client_id, func.lower(PageEdit.repo) == (repo or "").lower(),
        PageEdit.verified_at.is_not(None)).limit(1)) is not None


def edits_stopped(db: Session, client_id) -> bool:
    """Выкладка не меняет вышедшие страницы: новых правок не предлагаем и из очереди не выпускаем."""
    found = current(db, client_id)
    return found is not None and found["updates"] == rules.NO and not _proven(db, client_id, found["repo"])


def one_by_one(db: Session, client_id) -> bool:
    """Меняет ли выкладка страницы, неизвестно: из очереди уходит одна правка, пока сайт ее не покажет."""
    found = current(db, client_id)
    return found is not None and found["updates"] == rules.UNKNOWN and not _proven(db, client_id, found["repo"])


def view(db: Session, client_id) -> dict | None:
    found = current(db, client_id)
    return None if found is None else {k: found[k] for k in (*PARTS, "pages", "missing", "checked_at")}


def _texts_allowed(db: Session, client_id) -> bool:
    """Тексты статей сравниваем с сайтом, только когда владелец разрешил правку страниц: по согласию на подключение мы
    берем из образцов одни названия полей."""
    from echo_api import page_edit  # page_edit -> repo_reach: импорт на месте, без цикла

    site = db.scalar(select(PageEditSetting.site_id).where(PageEditSetting.client_id == client_id))
    return site is not None and page_edit.enabled(db, site)


def _due(db: Session, client_id) -> bool:
    found = current(db, client_id)
    if found is None or not found["texts"] and _texts_allowed(db, client_id):
        return True
    states = {found[p] for p in (PARTS if found["texts"] else ("sources", "removals"))}
    again = min((AGAIN.get(s, AGAIN_PROVEN) for s in states))
    row = repo_access.get(db, client_id)
    return row is None or row.reach_at is None or now() - row.reach_at >= again


def run_one(client_id, deps: Deps, notify=alerts.send) -> str:
    """Одна проверка. Код итога: saved, bad (saved с отказом), skipped (проверять нечего), later (сбой, прежний итог
    остается), changed (доступ сменили во время проверки), alert_failed. KeyUnavailable идет наружу."""
    with deps.factory()() as db:
        row, site = repo_access.get(db, client_id), repo_access.site_of(db, client_id)
        if (row is None or site is None or repo_access.state(db, client_id) != "active"
                or service_hold.is_held(db, client_id, service_hold.FULL)
                or not repo_access.consent_valid(row, repo_access.consent_version(db, client_id))):
            return "skipped"
        key, repo, site_url, fmt = _key(row, site.url), row.repo or "", site.url, RepoFormat.parse(row.format, site.url)
        texts, before = _texts_allowed(db, client_id), current(db, client_id)
        slug = db.scalar(select(Client.slug).where(Client.id == client_id))
        try:
            token = repo_access.token_for(row, write=False, gateway=deps.gateway())
        except crypto.KeyUnavailable:
            raise
        except (crypto.CryptoError, github_app.AppError):  # сломанный доступ называет суточная проверка доступов
            return "later"
        finally:
            db.rollback()
    pages = _pages(deps, fmt, site_url)
    client = gh.GitHubClient(token, repo, transport=deps.transport, budget=GITHUB_BUDGET)
    try:
        found = rules.examine(client, fmt, pages, texts=texts, now=now(), head=deps.head, moved=deps.moved)
    except DetectError as e:
        log.info("проверка пути правок клиента %s отложена (%s)", client_id, e.code)
        return "later"
    finally:
        client.close()
    at = now()
    with deps.factory()() as db:
        row, site = repo_access.get(db, client_id, lock=True), repo_access.site_of(db, client_id)
        if row is None or site is None or row.status == "revoked" or _key(row, site.url) != key:
            db.rollback()
            return "changed"
        row.reach, row.reach_at = {**found, "key": key, "repo": repo, "checked_at": at.isoformat()}, at
        db.commit()
    bad = [p for p in PARTS if found[p] == rules.NO]
    if any(before is None or before[p] != rules.NO for p in bad) and not notify(
            "Echo AI, репозиторий сайта клиента %s: %s. Правки страниц могут не дойти до сайта. Что делать: "
            "docs/SITE-REPO.md, раздел 3а." % (slug, "; ".join(WORDS[p] for p in bad))):
        return "alert_failed"
    return "bad" if bad else "saved"


def _pages(deps: Deps, fmt: RepoFormat, site_url: str) -> set[str] | None:
    """Имена статей из карты сайта. Адреса вне формата (рубрики, другие разделы) не считаются."""
    from echo_api import page_edit

    try:
        urls = deps.sitemap("https://%s" % host_of(site_url))
    except (sm.SitemapError, ClientTimeout):
        return None
    out = set()
    for url in urls:
        try:
            out.add(page_edit.slug_of(fmt, url))
        except page_edit.Refused:
            continue
    return out


def check_later(client_id, deps: Deps) -> None:
    """После ответа кабинету. Не бросает: не вышло сейчас, проверит суточный прогон."""
    try:
        run_one(client_id, deps)
    except Exception as e:  # noqa: BLE001 - в тексте может быть адрес
        log.warning("проверка пути правок клиента %s: сбой %s", client_id, type(e).__name__)


def run_all(deadline: float, deps: Deps | None = None, notify=alerts.send) -> Counter:
    """Суточный обход: у кого проверки не было или подошел срок, давние первыми."""
    deps = deps or Deps()
    counts: Counter = Counter()
    with deps.factory()() as db:
        ids = db.scalars(select(RepoAccess.client_id).where(
            RepoAccess.status == "active", RepoAccess.format_confirmed_at.is_not(None),
            service_hold.not_held(RepoAccess.client_id, service_hold.FULL))
            .order_by(RepoAccess.reach_at.asc().nulls_first())).all()
        ids = [i for i in ids if _due(db, i)]
    for n, client_id in enumerate(ids):
        if time.monotonic() > deadline:
            counts["not_checked"] += len(ids) - n
            break
        try:
            counts[run_one(client_id, deps, notify)] += 1
        except crypto.KeyUnavailable:
            counts["key_unavailable"] += 1
            break
        except Exception as e:  # noqa: BLE001 - один клиент не останавливает остальных
            log.error("проверка пути правок клиента %s упала: %s", client_id, type(e).__name__)
            counts["error"] += 1
    return counts
