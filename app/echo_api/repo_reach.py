"""Проверка «дойдет ли правка до сайта» у подключенного репозитория (Issue #1584, docs/SITE-REPO.md, раздел 3б): когда
идет, где хранится и что останавливает. Сама проверка в `publishing/repo_reach.py`.

Идет в фоне после подтверждения формата и после разрешения на правку или объединение страниц, дальше из суточной
проверки репозиториев. Итог в `repo_access.reach` действует, пока те же репозиторий, формат и адрес сайта (`_key`).
Блог, который выкладываем сами (решение 895), не проверяем: его выкладка наша.
"""
import hashlib
import json
import logging
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from echo_api import alerts, crypto, github_app, repo_access, service_hold, site_blog
from echo_api import webmaster_sitemap as sm
from echo_api.collect_budget import Budget, ClientTimeout
from echo_api.database import session_factory
from echo_api.models import Client, PageEdit, PageEditSetting, PageMergeItem, RepoAccess, now
from echo_api.publishing import github_repo as gh
from echo_api.publishing import live_page
from echo_api.publishing import repo_reach as rules
from echo_api.publishing.repo_detect import DetectError
from echo_api.publishing.repo_format import RepoFormat
from echo_api.yandex_api import host_of

log = logging.getLogger("echo_api.repo_reach")

SITEMAP_BUDGET, GITHUB_BUDGET, SITE_BUDGET = 60.0, 60.0, 60.0  # секунд на одного клиента
PARTS = ("sources", "match", "updates", "removals")
# как часто проверять снова: отказ каждый день (его чинят), неизвестное раз в неделю, доказанное раз в месяц
AGAIN = {rules.NO: timedelta(hours=20), rules.UNKNOWN: timedelta(days=7), rules.PART: timedelta(days=7)}
AGAIN_PROVEN = timedelta(days=30)
KEEP = timedelta(days=30)  # столько помним ответ, который новая проверка не подтвердила и не опровергла
SHOWN = timedelta(days=7)  # столько наша показанная сайтом правка сильнее отказа
WORDS = {"sources": "у большинства страниц сайта нет файлов в основной ветке",
         "match": "страницы сайта не совпадают с исходниками",
         "updates": "выкладка не меняет вышедшие страницы",
         "removals": "выкладка не снимает удаленные страницы"}
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="repo-reach")


class Deps:
    """Тесты подменяют GitHub и сайт."""

    transport = None

    def __init__(self, gateway: github_app.Gateway | None = None):
        self._gateway = gateway

    def factory(self) -> Callable:
        return session_factory()

    def gateway(self) -> github_app.Gateway:
        return self._gateway or github_app.get_gateway()

    def head(self, url: str) -> live_page.Head:
        return live_page.head(url)

    def moved(self, url: str, target: str | None) -> str:
        return live_page.moved(url, target)

    def sitemap(self, origin: str) -> tuple:
        return sm.read(origin, budget=Budget(SITEMAP_BUDGET)).urls


# ---------- что из этого следует ----------

def _key(row: RepoAccess, site_url: str) -> str:
    raw = json.dumps([row.repository_id, (row.repo or "").lower(), row.format, site_url], sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def current(db: Session, client_id) -> dict | None:
    """Итог для нынешних репозитория, формата и адреса сайта. None: проверки еще не было."""
    row, site = repo_access.get(db, client_id), repo_access.site_of(db, client_id)
    if row is None or site is None or not isinstance(row.reach, dict) or row.reach.get("key") != _key(row, site.url):
        return None
    return row.reach


def _shown(db: Session, model, client_id, row: RepoAccess | None) -> bool:
    """Наше изменение в этом репозитории и разделе сайт показал не позже SHOWN назад: это надежнее проверки со стороны."""
    from echo_api import page_edit  # page_edit -> repo_reach: импорт на месте, без цикла

    site = repo_access.site_of(db, client_id)
    if row is None or site is None or not row.format:
        return False
    fmt = RepoFormat.parse(row.format, site.url)
    return any(page_edit.in_format(fmt, url) for url in db.scalars(select(model.url).where(
        model.client_id == client_id, func.lower(model.repo) == (row.repo or "").lower(),
        model.verified_at > now() - SHOWN).order_by(model.verified_at.desc()).limit(20)))


def _state(db: Session, client_id, part: str, model) -> str:
    """Состояние части проверки для решений. unknown: проверки не было или ответа не нашли."""
    row = repo_access.get(db, client_id)
    if row is not None and row.repository_id == site_blog.REPO_ID:
        return rules.YES
    found = current(db, client_id)
    state = rules.UNKNOWN if found is None else found[part]
    return state if state == rules.YES or not _shown(db, model, client_id, row) else rules.YES


def edits_stopped(db: Session, client_id) -> bool:
    """Выкладка не меняет вышедшие страницы: новых правок не предлагаем и из очереди не выпускаем."""
    return _state(db, client_id, "updates", PageEdit) == rules.NO


def one_by_one(db: Session, client_id) -> bool:
    """Меняет ли выкладка страницы, неизвестно или меняет не все: из очереди уходит одна, пока сайт ее не покажет."""
    return _state(db, client_id, "updates", PageEdit) in (rules.UNKNOWN, rules.PART)


def merges_stopped(db: Session, client_id) -> bool:
    """Выкладка не снимает удаленные страницы: объединение убрало бы файл, а страница осталась бы открытой."""
    return _state(db, client_id, "removals", PageMergeItem) == rules.NO


def view(db: Session, client_id) -> dict:
    """Для экранов правки и объединения страниц: что остановлено и почему. checked_at пусто: проверки еще не было."""
    found = current(db, client_id) or {}
    return {"edits": "stopped" if edits_stopped(db, client_id) else "one" if one_by_one(db, client_id) else "ok",
            "merges": "stopped" if merges_stopped(db, client_id) else "ok",
            **{k: found.get(k) for k in (*PARTS, "pages", "missing", "checked_at")}}


# ---------- проверка ----------

def _texts_allowed(db: Session, client_id) -> bool:
    """Тексты статей и историю коммитов читаем, только когда владелец разрешил править или объединять страницы: по
    согласию на подключение мы берем список файлов, а из образцов одни названия полей."""
    from echo_api import page_edit, page_merge  # page_edit -> repo_reach: импорт на месте, без цикла

    site = db.scalar(select(PageEditSetting.site_id).where(PageEditSetting.client_id == client_id))
    return site is not None and (page_edit.enabled(db, site) or page_merge.enabled(db, site))


def _due(db: Session, client_id) -> bool:
    found = current(db, client_id)
    if found is None or not found["texts"] and _texts_allowed(db, client_id):
        return True
    states = {found[p] for p in (PARTS if found["texts"] else ("sources",))}
    return now() - datetime.fromisoformat(found["checked_at"]) >= min(AGAIN.get(s, AGAIN_PROVEN) for s in states)


def run_one(client_id, deps: Deps, notify=alerts.send) -> str:
    """Одна проверка. Код итога: saved, bad (saved с отказом), skipped (проверять нечего), later (сбой, прежний итог
    остается), changed (доступ сменили во время проверки), alert_failed. KeyUnavailable идет наружу."""
    with deps.factory()() as db:
        row, site = repo_access.get(db, client_id), repo_access.site_of(db, client_id)
        if (row is None or site is None or repo_access.state(db, client_id) != "active"
                or row.repository_id == site_blog.REPO_ID
                or service_hold.is_held(db, client_id, service_hold.FULL)
                or not repo_access.consent_valid(row, repo_access.consent_version(db, client_id))):
            return "skipped"
        key, repo, site_url, fmt = _key(row, site.url), row.repo or "", site.url, RepoFormat.parse(row.format, site.url)
        texts, before = _texts_allowed(db, client_id), current(db, client_id) or {}
        slug = db.scalar(select(Client.slug).where(Client.id == client_id))
        # время попытки: при сбое очередь суточного обхода все равно идет дальше
        db.execute(update(RepoAccess).where(RepoAccess.id == row.id).values(reach_at=now()))
        db.commit()  # до обращения к GitHub: строку доступа не держим
        try:
            token = repo_access.token_for(row, write=False, gateway=deps.gateway())
        except crypto.KeyUnavailable:
            db.rollback()
            raise
        except (crypto.CryptoError, github_app.AppError):  # сломанный доступ называет суточная проверка доступов
            token = None
        db.commit()
    if token is None:
        return "later"
    pages = _pages(deps, fmt, site_url)
    client = gh.GitHubClient(token, repo, transport=deps.transport, budget=GITHUB_BUDGET)
    site_time: list[Budget] = []  # срок сайта идет с первого обращения к нему, после чтений GitHub

    def late() -> bool:
        if not site_time:
            site_time.append(Budget(SITE_BUDGET))
        return site_time[0].expired()

    try:
        found = rules.examine(client, fmt, pages, texts=texts, now=now(),
                              head=lambda url: live_page.Head(live_page.NOT_READY) if late() else deps.head(url),
                              moved=lambda url, to: live_page.NOT_READY if late() else deps.moved(url, to))
    except DetectError as e:
        log.info("проверка пути правок клиента %s отложена (%s)", client_id, e.code)
        return "later"
    finally:
        client.close()
    at = now()
    found = _remember(found, before, at)
    bad = [p for p in PARTS if found[p] == rules.NO]
    # о новом отказе говорим один раз; не ушло: скажет следующая проверка
    told = [p for p in before.get("told") or [] if p in bad]
    fresh = [p for p in bad if p not in told]
    sent = not fresh or notify(
        "Echo AI, репозиторий сайта клиента %s: %s. Правки страниц могут не дойти до сайта. Что делать: "
        "docs/SITE-REPO.md, раздел 3б." % (slug, "; ".join(WORDS[p] for p in fresh)))
    with deps.factory()() as db:
        row, site = repo_access.get(db, client_id, lock=True), repo_access.site_of(db, client_id)
        if row is None or site is None or row.status == "revoked" or _key(row, site.url) != key:
            db.rollback()
            return "changed"
        row.reach = {**found, "key": key, "told": bad if sent else told, "checked_at": at.isoformat()}
        db.commit()
    return "alert_failed" if not sent else "bad" if bad else "saved"


def _remember(found: dict, before: dict, at: datetime) -> dict:
    """Не узнали (сайт молчал, подходящее изменение ушло из истории): прежний ответ части действует еще KEEP."""
    seen = {p: at.isoformat() for p in PARTS if found[p] != rules.UNKNOWN}
    for part, when in (before.get("seen") or {}).items():
        if part not in seen and at - datetime.fromisoformat(when) < KEEP:
            found, seen[part] = {**found, part: before[part]}, when
    return {**found, "seen": seen}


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


def _quietly(client_id) -> None:
    try:
        run_one(client_id, Deps())
    except Exception as e:  # noqa: BLE001 - в тексте может быть адрес; не вышло сейчас, проверит суточный прогон
        log.warning("проверка пути правок клиента %s: сбой %s", client_id, type(e).__name__)


def check_later(client_id) -> None:
    """В фоне, после того как действие человека сохранено. Ответ кабинету проверку не ждет."""
    try:
        _pool.submit(_quietly, client_id)
    except RuntimeError:  # процесс завершается
        log.warning("проверка пути правок: не поставлена в очередь")


def run_all(deadline: float, deps: Deps | None = None, notify=alerts.send) -> Counter:
    """Суточный обход: у кого проверки не было или подошел срок, давно не пробованные первыми. Счетчики: коды run_one,
    not_checked (не хватило времени, возьмет следующий прогон), key_unavailable, error."""
    deps = deps or Deps()
    counts: Counter = Counter()
    with deps.factory()() as db:
        ids = [i for i in db.scalars(select(RepoAccess.client_id).where(
            RepoAccess.status == "active", RepoAccess.format_confirmed_at.is_not(None),
            service_hold.not_held(RepoAccess.client_id, service_hold.FULL))
            .order_by(RepoAccess.reach_at.asc().nulls_first())).all() if _due(db, i)]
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
