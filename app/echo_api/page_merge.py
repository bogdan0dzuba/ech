"""Объединение слабых страниц сайта через его репозиторий (Issue #1359, этап 3, docs/PAGE-MERGE.md).

Слабая страница уходит с сайта: ее адрес постоянной переадресацией (301) ведет на сильную, а полезное из нее человек
заранее пишет разделом, который дописывается в сильную. Второй исход «убрать из поиска»: страницы больше нет (404).

Правила:
- Отдельное разрешение владельца (page_edit_setting.merge_*): прежнее обещало менять заголовок и ссылки, а не убирать
  страницы. Его снимает все то же, что и разрешение «Правки страниц».
- Список готовит человек, согласие одно на весь показанный список и привязано к версиям файлов слабых страниц и к
  тексту разделов (preview_sha). Слабый файл изменился: эта страница выбывает, остальные идут.
- На сайт список уходит пачками, один PR за раз; следующая только после проверки прежней на живом сайте. Первая
  страница каждого вида (переадресация, «убрать», с разделом) идет одна. Сбой пачки останавливает очередь до решения
  человека (resume). Адрес, файл и виды страниц проверяет page_edit: главная и чужие файлы невозможны.
- Способ переадресации у каждого сайта свой (publishing/redirects), он не известен: страница с целью не принимается.
- Страницы идущей проверки ссылок (page_trials, обе группы) не трогаем и целью не берем.
- Возврат это такой же PR: файл слабой страницы байт в байт из истории репозитория, своя переадресация и свой раздел
  убираются, чужие изменения остаются. Разрешение владельцу для возврата не нужно, сотруднику нужно.
- Состояние двигает обход раз в минуту в процессе API (page_edit: ECHO_PAGE_EDIT_SWEEP). Сети под блокировкой нет.
Журналы без адресов и текстов: действие, количество, номер PR.
"""
import functools
import hashlib
import json
import logging
import sys
import threading
import time
import uuid
from collections import Counter
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import and_, delete, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from echo_api import access, client_seat, job_health, page_trials, repo_reach, site_blog
from echo_api import page_edit as pe
from echo_api.models import (
    AppUser,
    Article,
    AuditLog,
    PageEdit,
    PageEditSetting,
    PageMergeBatch,
    PageMergeItem,
    PageTask,
    Publication,
    SiteIndexPage,
    now,
)
from echo_api.page_edit import (
    Refused,
    _access,
    _iso,
    _lock,
    _seconds,
    _spellings,
    _stopped,
    check_place,
    check_version,
    site_of,
)
from echo_api.publishing import live_page, page_file, page_links, page_section, redirects
from echo_api.publishing.github_repo import GitHubClient, blob_sha
from echo_api.publishing.merge_repo import Change, MergeRepo, Tree
from echo_api.publishing.page_file import PageFileError
from echo_api.publishing.page_links import page_id
from echo_api.publishing.page_repo import PageRepoError
from echo_api.publishing.redirects import RedirectsError
from echo_api.publishing.repo_format import RepoFormat

log = logging.getLogger("echo_api.page_merge")

# версия текста разрешения (блок page-merge-text в web/src/pageMerge.ts): меняется вместе с текстом
PERMISSION_VERSION = "2026-12-23.2"
PROPOSAL_TTL = timedelta(hours=72)
MAX_ROWS = 10  # страниц в одном запросе предложений: каждая это чтение файла и двух живых страниц
ROWS_TIME = 45.0  # секунд на запрос: непрочитанное кабинет присылает снова (code busy)
MAX_OPEN = 300  # страниц, ждущих согласия, и страниц в одном согласии
BATCH = 20  # страниц в одном PR
MAX_PER_DAY = 40  # страниц за 24 часа, считает _used_today
QUEUE_MAX = timedelta(days=14)  # столько действует согласие, пока страница ждет очереди
MAX_TRIES = 5  # сколько раз страница возвращается в очередь из-за чужих изменений репозитория
STRICT_TRIES = 3  # первые проходы проверки: не вышла одна страница, остальные не дергаем (сборка еще идет)
SHOW_TRIES = 4  # с этого прохода показываем, что не так, и человек может продолжить или вернуть
PLAN_TIME = 120.0  # секунд на чтение файлов пачки
LIVE_TIME = 150.0  # секунд на живую проверку в одном проходе, меньше аренды
LIST_LIMIT, BATCH_LIMIT = 500, 10
OPEN_ITEMS = ("proposed", "queued", "moving", "returning")
TARGET_LOST = ("target_not_found", "target_mismatch", "target_closed")  # сильная страница больше не годится
ACTIVE = ("opening", "open")  # есть или вот-вот будет PR
MOVING = ("opening", "open", "merged")
BROKEN = ("failed", "closed", "diverged")  # после такой пачки очередь ждет человека


class Deps(pe.Deps):
    """Внешние вызовы: GitHub и живая страница. Тесты подменяют (настоящих запросов нет)."""

    def merge_repo(self, token: str, repo: str, fmt: RepoFormat, **kw) -> MergeRepo:
        return MergeRepo(GitHubClient(token, repo, transport=self.transport, budget=pe.GITHUB_BUDGET), fmt, **kw)

    def moved(self, url: str, target: str | None) -> str:
        return live_page.moved(url, target)


class _Repos:
    """Те же внешние вызовы для page_edit._open, но репозиторий открывается для пачек."""

    def __init__(self, deps):
        self.factory, self.gateway, self.repo = deps.factory, deps.gateway, deps.merge_repo


_runner, _deps = pe.Runner(1), Deps()


def get_runner():
    return _runner


def get_deps():
    return _deps


def _open(db: Session, client_id, deps, write: bool) -> tuple[Any, str, RepoFormat]:
    return pe._open(db, client_id, _Repos(deps), write)


def _audit(db: Session, client_id, user_id, action: str, object_id="", staff: bool = False, **detail) -> None:
    role = "admin" if staff else "client" if user_id else "system"
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role=role, action="page_merge." + action,
                    object_id=str(object_id), detail=detail))
    if staff:
        access.audit(db, db.get(AppUser, user_id), "page_merge." + action, object_id, client=str(client_id), **detail)


# ---------- разрешение ----------

def enabled(db: Session, site_id) -> bool:
    """Разрешил нынешний владелец проекта. Проект передали: новый владелец решает сам, прежние согласия не действуют."""
    row = db.get(PageEditSetting, site_id, populate_existing=True)
    return (row is not None and row.merge_version == PERMISSION_VERSION and row.merge_at is not None
            and row.merge_by is not None
            and client_seat.may_consent(db, row.client_id, row.merge_by))


def _still_allowed(db: Session, item: PageMergeItem) -> bool:
    """Разрешение, при котором согласовали, действует без перерыва."""
    row = db.get(PageEditSetting, item.site_id, populate_existing=True)
    return (enabled(db, item.site_id) and row is not None and row.merge_at is not None
            and item.approved_at is not None and row.merge_at <= item.approved_at)


def set_permission(db: Session, *, client_id, user_id, on: bool, version: str | None, repo: str | None = None,
                   site_url: str | None = None) -> None:
    site = site_of(db, client_id)
    if site is None:
        raise Refused("no_site")
    if on:
        check_version(version, PERMISSION_VERSION, repo, site_url)
    _lock(db, site.id)
    if on:
        db.expire_all()  # пока ждали строку сайта, могли подключить другой репозиторий или закрыть клиенту вход
        if not client_seat.may_consent(db, client_id, user_id):
            raise Refused("owner_only", 403)
        check_place(db, client_id, repo, site_url, _own_repo(db, client_id)[0])
        if enabled(db, site.id):  # уже разрешено: дату не двигаем, по ней действуют согласия
            db.commit()
            return
    row = db.get(PageEditSetting, site.id, populate_existing=True)
    if row is None:
        row = PageEditSetting(site_id=site.id, client_id=client_id, enabled=False, changed_by=user_id,
                              version=pe.NO_CHOICE)
        db.add(row)
    row.merge_version, row.merge_by, row.merge_at = PERMISSION_VERSION if on else None, user_id, now()
    _audit(db, client_id, user_id, "permission", enabled=on, version=row.merge_version)
    # и при включении: согласованное при прежнем разрешении оно не возвращает
    _drop_waiting(db, site.id, "permission_off")
    _hurry(db, site.id)  # открытый запрос закроет ближайший обход
    db.commit()


def on_login_closed(db: Session, client_id, person_id, user_id) -> None:
    """Клиенту закрыли вход в кабинет, который ведет сотрудник (client_seat): его разрешение снимается, и новый вход
    его не вернет. Без commit."""
    site = site_of(db, client_id)
    if site is None:
        return
    _lock(db, site.id)
    row = db.get(PageEditSetting, site.id, populate_existing=True)
    if row is not None and row.merge_version is not None and row.merge_by == person_id:
        row.merge_version, row.merge_by, row.merge_at = None, user_id, now()
        _audit(db, client_id, user_id, "permission", enabled=False, reason="login_closed")
        _drop_waiting(db, site.id, "permission_off")
        _hurry(db, site.id)


def _hurry(db: Session, site_id) -> None:
    db.execute(update(PageMergeBatch).where(PageMergeBatch.site_id == site_id, PageMergeBatch.status.in_(ACTIVE))
               .values(next_at=func.now()))


def _drop_waiting(db: Session, site_id, reason: str) -> None:
    db.execute(update(PageMergeItem).where(PageMergeItem.site_id == site_id,
                                           PageMergeItem.status.in_(("proposed", "queued")))
               .values(status="rejected", error=reason, approved_at=None))


def on_access_lost(db: Session, client_id, user_id, reason: str) -> None:
    """Доступ отключен, подключен другой репозиторий или сменился сайт. Без commit: вызывающий (repo_access) сохраняет
    все одной транзакцией. Уже слитую пачку можно проверить и без доступа."""
    site = site_of(db, client_id)
    if site is None:
        return
    _lock(db, site.id)
    row = db.get(PageEditSetting, site.id, populate_existing=True)
    if row is not None and row.merge_version is not None:
        row.merge_version, row.merge_by, row.merge_at = None, user_id, now()
        _audit(db, client_id, user_id, "permission", enabled=False, reason=reason)
    _drop_waiting(db, site.id, reason)
    active = list(db.scalars(select(PageMergeBatch).where(
        PageMergeBatch.site_id == site.id, PageMergeBatch.status.in_(ACTIVE))))
    for batch in active:
        batch.status, batch.error, batch.next_at, batch.finished_at = "failed", reason, None, now()
        for item in _items(db, batch):
            _back(item, batch.kind, "failed", reason)
    for item in db.scalars(select(PageMergeItem).where(
            PageMergeItem.site_id == site.id, PageMergeItem.status == "returning",
            PageMergeItem.rollback_id.is_(None))):
        _back(item, "rollback", "failed", reason)


def _back(item: PageMergeItem, kind: str, status: str, error: str | None) -> None:
    """Шаг не вышел. Неудавшийся возврат оставляет страницу убранной: ее прежнее состояние это verified или failed."""
    if kind == "rollback":
        status = "verified" if item.verified_at is not None else "failed"
    item.status, item.error = status, error


def _own_repo(db: Session, client_id) -> tuple[str, RepoFormat]:
    row, fmt = _access(db, client_id)
    if row.repository_id == site_blog.REPO_ID:
        raise Refused("own_blog")  # этот блог выкладываем сами (решение 895), исчезновение файла выкладка держит
    return row.repo or "", fmt


def _require_on(db: Session, client_id, staff: bool) -> Any:
    site = site_of(db, client_id)
    if site is None:
        raise Refused("no_site")
    stopped = _stopped(db, client_id)
    if stopped is not None:
        raise Refused(stopped)
    if not enabled(db, site.id):
        raise Refused("staff_not_allowed" if staff else "permission_off")
    if repo_reach.merges_stopped(db, client_id):
        raise Refused("site_keeps_pages")
    return site


# ---------- предложение ----------

def propose(db: Session, *, client_id, user_id, rows: list[dict], deps, staff: bool = False) -> list[dict]:
    """Предпросмотры для строк {url, target, section}: target пусто это «убрать из поиска». Ответ по каждой строке:
    {url, error}. На сайте и в репозитории ничего не меняется."""
    site_id = _require_on(db, client_id, staff).id
    _own_repo(db, client_id)
    waiting = db.scalar(select(func.count()).select_from(PageMergeItem).where(
        PageMergeItem.site_id == site_id, PageMergeItem.status == "proposed",
        PageMergeItem.expires_at > func.now())) or 0
    if waiting + len(rows) > MAX_OPEN:
        raise Refused("too_many_open")
    with pe._reading_place(db, client_id):
        repo, name, fmt = _open(db, client_id, deps, write=False)
        try:
            desk = _Desk(repo, deps, fmt, _Facts(db, client_id, site_id))
            db.rollback()
            ready, out = [], []
            for row in rows:
                try:
                    item = desk.item(row["url"], row.get("target"), row.get("section"))
                    ready.append(item)
                    out.append({"url": row["url"], "error": None})
                except _Bad as e:
                    out.append({"url": row["url"], "error": e.code})
            desk.count_links(ready)
        except PageRepoError as e:
            raise Refused(e.code, 502 if e.transient else 409) from None
        finally:
            repo.close()
    _save(db, client_id, site_id, user_id, name, ready, out, staff)
    return out


class _Bad(Exception):
    """Эта строка списка не подходит, остальные идут."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class _Facts:
    """Что база знает о страницах сайта: читается один раз на запрос."""

    def __init__(self, db: Session, client_id, site_id):
        from echo_api import page_watch

        self.trial = _Trial(db, client_id)
        self.ours = set(db.scalars(select(Article.slug).join(Publication, Publication.article_id == Article.id).where(
            Article.client_id == client_id, Publication.channel == "site", Publication.status != "pending")))
        self.editing = set(db.scalars(select(PageEdit.slug).where(
            PageEdit.site_id == site_id, PageEdit.status.in_(("proposed", *pe.ACTIVE)))))
        self.weak, self.targets = _pairs(db, site_id)
        visits = page_watch._visits(db, client_id, site_of(db, client_id))
        self.db, self.scope = db, (client_id, site_id)
        self.visits, self.missing = {page_id(u): n for u, n in visits["pages"].items()}, visits["missing"]

    @functools.cached_property
    def linked(self) -> dict[str, set[str]] | None:
        """Нужны только исходу «убрать»: индекс большого сайта это мегабайты."""
        return _linked(self.db, *self.scope)


def _linked(db: Session, client_id, site_id) -> dict[str, set[str]] | None:
    """page_id страницы: какие страницы сайта на нее ссылаются, по индексу страниц. Индекс отстает на дни. None: его
    нет."""
    rows = db.execute(select(SiteIndexPage.url, SiteIndexPage.final_url, SiteIndexPage.links).where(
        SiteIndexPage.client_id == client_id, SiteIndexPage.site_id == site_id, SiteIndexPage.kind == "page")).all()
    ids = {u: page_id(u) for u in {u for *_, links in rows for u in links or () if isinstance(u, str)}}  # меню на всех
    out: dict[str, set[str]] = {}
    for url, final, links in rows:
        me = page_id(final or url)
        for there in {ids[u] for u in links or () if u in ids}:
            out.setdefault(there, set()).add(me)
    return out if rows else None


def _pairs(db: Session, site_id) -> tuple[set[str], set[str]]:
    """Страницы, которые уже убраны или в списке, и страницы, на которые ведут их переадресации."""
    weak, targets = set(), set()
    for url, target in db.execute(select(PageMergeItem.url, PageMergeItem.target_url).where(
            PageMergeItem.site_id == site_id, or_(PageMergeItem.status.in_((*OPEN_ITEMS, "verified")), gone()))):
        weak.add(page_id(url))
        if target is not None:
            targets.add(page_id(target))
    return weak, targets


def leaving(db: Session, site_id) -> set[str]:
    """page_id страниц, которые убраны или ждут этого, вместе с теми, куда ведут их переадресации. Старые статьи
    WordPress, которые убрали через site_retire, здесь же."""
    from echo_api import site_retire  # site_retire -> page_merge: импорт на месте, без цикла

    (weak, targets), (old, goals) = _pairs(db, site_id), site_retire.pairs(db, site_id)
    return weak | targets | old | goals


def gone(item: Any = PageMergeItem):
    """Страница физически убрана и не возвращена: ее пачка слита."""
    return and_(item.status.in_(("moving", "failed", "verified", "returning")), item.batch_id.in_(
        select(PageMergeBatch.id).where(PageMergeBatch.merged_at.is_not(None))))


def missing(db: Session, site_id) -> set[str]:
    """page_id страниц, которых на сайте уже нет: убраны движком, с переадресацией или без нее."""
    from echo_api import site_retire

    return {page_id(u) for u in db.scalars(select(PageMergeItem.url).where(PageMergeItem.site_id == site_id, gone()))
            } | site_retire.pairs(db, site_id)[0]


class _Desk:
    """Одно чтение репозитория на весь запрос предложений."""

    def __init__(self, repo: MergeRepo, deps, fmt: RepoFormat, facts: _Facts):
        self.repo, self.deps, self.fmt, self.facts = repo, deps, fmt, facts
        self.tree = repo.tree()
        self.until = time.monotonic() + ROWS_TIME
        self.heads: dict[str, live_page.Head] = {}
        self.rules: tuple[bytes, str] | None = None
        self.no_rules = "no_redirects"
        try:
            found = _place_of_rules(repo, self.tree)
            if found is not None:
                self.rules = (_read(repo, self.tree, found[0]) or b"", found[1])
        except RedirectsError as e:
            self.no_rules = e.code
        except PageRepoError as e:
            if e.transient:
                raise
            self.no_rules = "redirects_unreadable"

    def item(self, url: str, target: str | None, section: str | None) -> PageMergeItem:
        if time.monotonic() > self.until:
            raise _Bad("busy")
        try:
            return self._item(url, target, section)
        except (Refused, PageFileError, RedirectsError) as e:
            raise _Bad(e.code) from None
        except PageRepoError as e:
            if e.transient:
                raise
            raise _Bad(e.code) from None

    def _item(self, url: str, target: str | None, section: str | None) -> PageMergeItem:
        fmt, facts = self.fmt, self.facts
        slug = pe.slug_of(fmt, url)
        address = fmt.page_url(slug)
        me, there = page_id(address), None
        if target is not None:
            target = pe._target(fmt, target)
            there = page_id(target)
        if there == me:
            raise _Bad("same_page")
        if facts.trial.holds(address, target):
            raise _Bad("trial_running")
        if slug in facts.ours:
            raise _Bad("our_article")
        if slug in facts.editing:
            raise _Bad("already_open")
        if me in facts.weak:
            raise _Bad("already_listed")
        if me in facts.targets:
            raise _Bad("is_target")
        if there in facts.weak:
            raise _Bad("target_is_weak")
        text_ = page_section.normalize(section)
        path = _file_of(self.tree, fmt, slug)
        data = self.repo.blob(self.tree.files[path])
        title = page_file.read(data, pe._keys(fmt)).get("title")
        if title is None:
            raise _Bad("no_key")
        head = self._head(address, "page_")
        same = live_page.norm_text
        if not same(title.value) or not (same(title.value) in same(head.title) or same(title.value) == same(head.h1)):
            raise _Bad("title_not_used")  # живая страница собрана не из этого файла
        info: dict[str, Any] = {**page_section.outline(data), "visited": self._visited(me)}
        name = None
        if target is not None:
            name = self._check_target(address, target, text_, info)
        elif text_ is not None:
            raise _Bad("section_needs_target")
        else:
            info["old_redirects"] = self._old_redirects(address)
        item = PageMergeItem(id=uuid.uuid4(), url=address, slug=slug, path=path, blob=self.tree.files[path],
                             title=title.value[:500], target_url=target, target_title=name, section=text_, info=info)
        facts.weak.add(me)
        if there is not None:
            facts.targets.add(there)
        return item

    def count_links(self, items) -> None:
        """Сколько остающихся страниц ссылается на каждую убираемую. После разбора всего списка: страницы, которые
        уходят вместе с ней, не в счет, в каком бы порядке их ни дали."""
        for item in items:
            if item.target_url is None:
                linked = self.facts.linked
                item.info["linked_from"] = None if linked is None else len(
                    linked.get(page_id(item.url), set()) - self.facts.weak)

    def _check_target(self, address: str, target: str, section: str | None, info: dict) -> str:
        if self.rules is None:
            raise _Bad(self.no_rules)
        redirects.add(*self.rules, _path(address), _path(target))  # правило можно поставить, спора с прежними нет
        head = self._head(target, "target_")
        if head.robots & {"noindex", "none"}:
            raise _Bad("target_closed")
        if section is not None:
            try:
                slug = pe.slug_of(self.fmt, target)
                strong = self.repo.blob(self.tree.files[_target_file(self.tree, self.fmt, slug)])
            except (Refused, PageRepoError) as e:
                if getattr(e, "transient", False):
                    raise
                raise _Bad("target_no_file") from None  # раздел дописать некуда, без раздела объединить можно
            if slug in self.facts.ours:
                raise _Bad("target_our_article")
            page_section.insert(strong, section)
            info["target"] = page_section.outline(strong)
        try:
            info["target_file"] = bool(_beside(self.tree, self.fmt, pe.slug_of(self.fmt, target)))
        except Refused:
            info["target_file"] = False  # страница другого раздела: файла по правилам статей у нее нет
        return page_links.clean(head.h1 or head.title)[:500]

    def _old_redirects(self, address: str) -> str:
        """Ведут ли на страницу прежние переадресации сайта: уберем ее, и их старые адреса ответят 404. yes, no или
        unknown: файл есть, а прочитать его не вышло."""
        if self.rules is None:
            return "no" if self.no_rules == "no_redirects" else "unknown"
        try:
            return "yes" if redirects.leads(*self.rules, _path(address), urlsplit(address).hostname) else "no"
        except RedirectsError:
            return "unknown"

    def _head(self, address: str, prefix: str) -> live_page.Head:
        head = self.heads.get(address) or self.deps.head(address)
        self.heads[address] = head
        if head.state != live_page.OK:
            raise _Bad(prefix + head.state)
        return head

    def _visited(self, me: str) -> bool | None:
        got = self.facts.visits.get(me, self.facts.missing)
        return None if got is None else got > 0


def _path(address: str) -> str:
    return page_links.href_of(address)


def _file_of(tree: Tree, fmt: RepoFormat, slug: str) -> str:
    found = _beside(tree, fmt, slug)
    if any(tree.odd(p) for p in found):
        raise PageRepoError("file_unsupported")
    if not found:
        raise PageRepoError("file_not_found")
    if len(found) > 1:
        raise PageRepoError("file_ambiguous")
    return found[0]


def _beside(tree: Tree, fmt: RepoFormat, slug: str) -> list[str]:
    """Чем занят адрес страницы, вместе с файлами, которые мы не меняем."""
    return [p for p in fmt.neighbors(slug) if p in tree.files or tree.odd(p)]


def _target_stands(tree: Tree, fmt: RepoFormat, item: PageMergeItem) -> bool:
    """Файл сильной страницы на месте, если при согласии он был. Формат адресов сменили, и ее адрес в него не подходит:
    страницы по этому адресу больше нет."""
    if not (item.info or {}).get("target_file"):
        return True
    try:
        return bool(_beside(tree, fmt, pe.slug_of(fmt, item.target_url or "")))
    except Refused:
        return False


def _target_file(tree: Tree, fmt: RepoFormat, slug: str) -> str:
    path = _file_of(tree, fmt, slug)
    if not path.endswith(".md"):
        raise PageRepoError("file_unsupported")  # в .mdx раздел может оказаться кодом
    return path


def _read(repo: MergeRepo, tree: Tree, path: str) -> bytes | None:
    if tree.odd(path):
        raise PageRepoError("file_unsupported")  # симлинк или исполняемый файл это не «файла нет»
    return repo.blob(tree.files[path]) if path in tree.files else None


def _place_of_rules(repo: MergeRepo, tree: Tree) -> tuple[str, str] | None:
    return redirects.locate(_read(repo, tree, redirects.CONTRACT), {*tree.files, *tree.other})


def preview_sha(i: PageMergeItem) -> str:
    """Что именно видел человек: страница, версия ее файла, исход и текст раздела."""
    return hashlib.sha256(json.dumps([i.url, i.repo.lower(), i.path, i.blob, i.title, i.target_url, i.target_title,
                                      i.section], ensure_ascii=False).encode()).hexdigest()


def _save(db: Session, client_id, site_id, user_id, repo: str, items: list, out: list[dict], staff: bool) -> None:
    """Пока читали репозиторий и сайт, все могло измениться: проверяем заново под блокировкой."""
    _lock(db, site_id)
    try:
        _require_on(db, client_id, staff)
        if _own_repo(db, client_id)[0].lower() != repo.lower():
            raise Refused("needs_action")
        _expire(db, site_id)
        weak, targets = _pairs(db, site_id)
        taken = set(db.scalars(select(PageMergeItem.path).where(  # адрес мог смениться вместе с форматом, а файл тот же
            PageMergeItem.site_id == site_id, PageMergeItem.status.in_(OPEN_ITEMS))))
        row_of = {pe.slug_of(_access(db, client_id)[1], r["url"]): r for r in out if r["error"] is None}
        saved = 0
        for item in items:
            row = row_of[item.slug]
            me, there = page_id(item.url), page_id(item.target_url) if item.target_url else None
            if me in weak or item.path in taken:
                row["error"] = "already_listed"
            elif me in targets or there in weak:
                row["error"] = "is_target" if me in targets else "target_is_weak"
            else:
                item.client_id, item.site_id, item.repo, item.proposed_by = client_id, site_id, repo, user_id
                item.status, item.expires_at = "proposed", now() + PROPOSAL_TTL
                item.preview_sha = preview_sha(item)
                db.add(item)
                weak.add(me)
                targets |= {there} if there else set()
                saved += 1
    except Refused:
        db.rollback()
        raise
    if saved:
        _audit(db, client_id, user_id, "proposed", staff=staff, count=saved)
    db.commit()


# ---------- согласие и решения ----------

def _expire(db: Session, site_id) -> None:
    db.execute(update(PageMergeItem).where(PageMergeItem.site_id == site_id, PageMergeItem.status == "proposed",
                                           PageMergeItem.expires_at < func.now()).values(status="expired"))
    db.execute(update(PageMergeItem).where(PageMergeItem.site_id == site_id, PageMergeItem.status == "queued",
                                           PageMergeItem.approved_at < func.now() - _seconds(QUEUE_MAX))
               .values(status="expired"))


def _listed(db: Session, client_id, ids: list[str]) -> list[PageMergeItem]:
    """Страницы этого проекта под блокировкой сайта: все названные или отказ."""
    try:
        wanted = {uuid.UUID(str(i)) for i in ids}
    except ValueError:
        raise Refused("not_found", 404) from None
    if not wanted or len(wanted) != len(ids) or len(ids) > MAX_OPEN:
        raise Refused("bad_list", 422)
    site = site_of(db, client_id)
    if site is None:
        raise Refused("not_found", 404)
    _lock(db, site.id)
    _expire(db, site.id)
    items = list(db.scalars(select(PageMergeItem).where(
        PageMergeItem.id.in_(wanted), PageMergeItem.client_id == client_id, PageMergeItem.site_id == site.id)
        .order_by(PageMergeItem.id).with_for_update().execution_options(populate_existing=True)))
    if len(items) != len(wanted):
        db.rollback()
        raise Refused("not_found", 404)
    return items


def approve(db: Session, *, client_id, user_id, items: list[tuple[str, str]], deps, runner,
            staff: bool = False) -> None:
    """Одно согласие на показанный список [(id, preview_sha)]: на все страницы или ни на одну."""
    wanted = {str(i).lower(): sha for i, sha in items}
    rows = _listed(db, client_id, [i for i, _ in items])
    try:
        _require_on(db, client_id, staff)
        repo, trial = _own_repo(db, client_id)[0], _Trial(db, client_id)
        for item in rows:
            if item.status != "proposed":
                raise Refused("expired" if item.status == "expired" else "not_proposed")
            if wanted.get(str(item.id)) != item.preview_sha:
                raise Refused("preview_changed")
            if item.repo.lower() != repo.lower():
                raise Refused("repo_changed")
            if trial.holds(item.url, item.target_url):
                raise Refused("trial_running")
    except Refused:
        db.commit()  # отметки expired сохраняются
        raise
    at = now()  # один момент на список: дальше страницы идут в том порядке, в каком их показали
    for item in rows:
        item.status, item.approved_by, item.approved_at = "queued", user_id, at
    _audit(db, client_id, user_id, "approved", staff=staff, count=len(rows))
    site_id = rows[0].site_id
    db.commit()
    _submit(site_id, runner, deps)


class _Trial:
    """Идущая проверка ссылок: страницы обеих групп и страницы, с которых на них ведут наши ссылки."""

    def __init__(self, db: Session, client_id):
        trial = page_trials.running(db, client_id)
        self.pages = {page_id(p["url"]) for p in trial.pages} if trial is not None else set()
        self.sources = set() if trial is None else {page_id(url) for url, links in db.execute(
            select(PageEdit.url, PageEdit.links).where(
                PageEdit.client_id == client_id, PageEdit.kind == "edit", PageEdit.links.is_not(None),
                PageEdit.status.not_in(page_trials.OVER)))
            if any(page_id(link["url"]) in self.pages for link in links or ())}

    def holds(self, url: str, target: str | None) -> bool:
        """Убрать url сейчас нельзя: исказился бы итог проверки. Сильной страницей источник ссылки быть может."""
        return page_id(url) in self.pages | self.sources or target is not None and page_id(target) in self.pages


def reject(db: Session, *, client_id, user_id, ids: list[str], staff: bool = False) -> None:
    """Убрать из списка или из очереди: на сайт эти страницы еще не уходили."""
    rows = _listed(db, client_id, ids)
    if any(item.status not in ("proposed", "queued") for item in rows):
        db.commit()
        raise Refused("not_proposed")
    for item in rows:
        item.status, item.error, item.approved_at = "rejected", None, None
    _audit(db, client_id, user_id, "rejected", staff=staff, count=len(rows))
    db.commit()


def start_rollback(db: Session, *, client_id, user_id, ids: list[str], deps, runner, staff: bool = False) -> None:
    """Вернуть убранные страницы. Само нажатие и есть согласие."""
    rows = _listed(db, client_id, ids)
    try:
        stopped = _stopped(db, client_id)
        if stopped is not None:
            raise Refused(stopped)
        if staff and not enabled(db, rows[0].site_id):
            raise Refused("staff_not_allowed")
        repo = _own_repo(db, client_id)[0]
        if len({i.path for i in rows}) != len(rows):  # одну страницу по двум записям разом не возвращают
            raise Refused("wrong_state")
        for item in rows:
            if not _can_return(db, item):
                raise Refused("wrong_state")
            if item.repo.lower() != repo.lower():
                raise Refused("repo_changed")
    except Refused:
        db.commit()
        raise
    # предложили заново, и на сайт эта запись еще не уходила: возврату она уступает место
    db.execute(update(PageMergeItem).where(
        PageMergeItem.site_id == rows[0].site_id, PageMergeItem.path.in_({i.path for i in rows}),
        PageMergeItem.status.in_(("proposed", "queued"))).values(status="rejected", error=None, approved_at=None))
    for item in rows:
        item.status, item.error, item.rollback_id, item.tries = "returning", None, None, 0
    _hurry(db, rows[0].site_id)  # открытый запрос на объединение уступит место возврату
    _audit(db, client_id, user_id, "rollback", staff=staff, count=len(rows))
    site_id = rows[0].site_id
    db.commit()
    _submit(site_id, runner, deps)


def _can_return(db: Session, item: PageMergeItem) -> bool:
    batch = db.get(PageMergeBatch, item.batch_id) if item.batch_id is not None else None
    return _could_leave(batch) and item.status in ("moving", "verified", "failed") and item.id not in _replaced(
        db, item.site_id)


def _replaced(db: Session, site_id) -> set[uuid.UUID]:
    """Записи, вместо которых страницу возвращают по другой: та уже в работе (вторую такую же база не примет) или новее
    и убрала страницу. Предложение и очередь не замена: по ним страница еще не уходила."""
    other = aliased(PageMergeItem)
    return set(db.scalars(select(PageMergeItem.id).join(other, and_(
        other.site_id == PageMergeItem.site_id, other.path == PageMergeItem.path, other.id != PageMergeItem.id)).where(
        PageMergeItem.site_id == site_id, or_(
            other.status.in_(("moving", "returning")),
            and_(other.repo == PageMergeItem.repo, other.created_at > PageMergeItem.created_at,
                 gone(other))))))


def _could_leave(batch: PageMergeBatch | None) -> bool:
    """Страницы этой пачки убраны или могли быть убраны: доступ отключили при открытом PR, а слил ли его владелец потом,
    мы не видели. Лишний возврат ничего не меняет: файл на месте, проверяется только живая страница."""
    return batch is not None and (batch.merged_at is not None or
                                  batch.status == "failed" and batch.pr_number is not None)


def resume(db: Session, *, client_id, user_id, deps, runner, staff: bool = False) -> None:
    """Человек посмотрел, что не вышло, и продолжает очередь."""
    site = _require_on(db, client_id, staff)
    _lock(db, site.id)
    if _blocker(db, site.id, shown=True) is None:
        db.rollback()
        raise Refused("wrong_state")
    row = db.get(PageEditSetting, site.id, populate_existing=True)
    assert row is not None  # разрешение проверено
    row.merge_resumed_at = now()
    _audit(db, client_id, user_id, "resumed", staff=staff)
    site_id = site.id
    db.commit()
    _submit(site_id, runner, deps)


def check(db: Session, *, client_id, deps, runner) -> None:
    """Проверить сейчас: PR и живые страницы незаконченных пачек."""
    site = site_of(db, client_id)
    if site is None:
        raise Refused("no_site")
    _lock(db, site.id)
    rows = list(db.scalars(select(PageMergeBatch).where(PageMergeBatch.site_id == site.id,
                                                        PageMergeBatch.status.in_(MOVING))))
    if not rows:
        db.rollback()
        raise Refused("wrong_state")
    if any(b.checked_at is not None and now() - b.checked_at < timedelta(seconds=pe.CHECK_INTERVAL) for b in rows):
        db.rollback()
        raise Refused("rate_limited", 429, retry_after=pe.CHECK_INTERVAL)
    for batch in rows:
        batch.next_at = now()
    site_id = site.id
    db.commit()
    _submit(site_id, runner, deps)


def _submit(site_id, runner, deps) -> None:
    try:
        runner.submit(lambda: work(site_id, deps))
    except Exception:  # noqa: BLE001 - пул не принял: возьмет обход
        log.warning("объединение страниц: проход не поставлен в очередь")


# ---------- очередь ----------

def _blocker(db: Session, site_id, shown: bool = False) -> PageMergeBatch | None:
    """Пачка, из-за которой новые страницы на сайт не уходят: ее надо довести или по ней решает человек (resume).
    shown: только те, о которых человеку уже есть что решать."""
    row = db.get(PageEditSetting, site_id, populate_existing=True)
    since = row.merge_resumed_at if row is not None else None
    unfinished = PageMergeBatch.status == "merged"
    if shown:
        unfinished = and_(unfinished, PageMergeBatch.error.is_not(None))
    q = select(PageMergeBatch).where(PageMergeBatch.site_id == site_id,
                                     or_(PageMergeBatch.status.in_(BROKEN), unfinished))
    if since is not None:
        q = q.where(PageMergeBatch.created_at > since)
    return db.scalar(q.order_by(PageMergeBatch.created_at.desc()).limit(1))


def _kinds(item: PageMergeItem) -> set[str]:
    return {"redirect" if item.target_url is not None else "gone"} | ({"section"} if item.section else set())


def _form(db: Session, site_id) -> uuid.UUID | None:
    """Собрать следующую пачку. Возврат идет вперед и остановкой очереди не держится."""
    client_id = db.scalar(select(PageMergeItem.client_id).where(PageMergeItem.site_id == site_id).limit(1))
    if client_id is None:
        return None
    _lock(db, site_id)
    _expire(db, site_id)
    picked, kind = _pick(db, client_id, site_id)
    if not picked:
        db.commit()
        return None
    batch = PageMergeBatch(id=uuid.uuid4(), client_id=client_id, site_id=site_id, kind=kind, repo=picked[0].repo,
                           mark=uuid.uuid4().hex, status="opening", next_at=now())
    db.add(batch)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return None
    for item in picked:
        if kind == "rollback":
            item.rollback_id = batch.id
        else:
            item.status, item.error, item.batch_id = "moving", None, batch.id
    _audit(db, client_id, None, "batch", batch.id, kind=kind, count=len(picked))
    made = batch.id
    db.commit()
    return made


def _pick(db: Session, client_id, site_id) -> tuple[list[PageMergeItem], str]:
    if db.scalar(select(PageMergeBatch.id).where(PageMergeBatch.site_id == site_id,
                                                 PageMergeBatch.status.in_(ACTIVE))) is not None:
        return [], ""
    if _stopped(db, client_id) is not None:
        return [], ""
    try:
        repo = _own_repo(db, client_id)[0].lower()
    except Refused:  # доступ чинят в «Подключениях»: согласие из-за этого не сгорает
        return [], ""
    mine = select(PageMergeItem).where(PageMergeItem.site_id == site_id, func.lower(PageMergeItem.repo) == repo)
    back = list(db.scalars(mine.where(PageMergeItem.status == "returning", PageMergeItem.rollback_id.is_(None))
                           .order_by(PageMergeItem.id).limit(BATCH)))
    if back:
        return back, "rollback"
    if _blocker(db, site_id) is not None or not enabled(db, site_id) or repo_reach.merges_stopped(db, client_id):
        return [], ""
    left = MAX_PER_DAY - _used_today(db, site_id)
    trial, waiting = _Trial(db, client_id), []
    for item in db.scalars(mine.where(PageMergeItem.status == "queued")
                           .order_by(PageMergeItem.approved_at, PageMergeItem.created_at, PageMergeItem.id)):
        if not _still_allowed(db, item):
            item.status, item.error = "rejected", "permission_off"
        elif trial.holds(item.url, item.target_url):
            item.status, item.error = "stale", "trial_running"  # проверка началась после согласия
        else:
            waiting.append(item)
    if left <= 0 or not waiting:
        return [], ""
    proven = _proven(db, site_id, repo)
    if not _kinds(waiting[0]) <= proven:
        return waiting[:1], "merge"  # первая страница такого вида: на ней проверяется сам способ
    return [i for i in waiting if _kinds(i) <= proven][:min(BATCH, left)], "merge"


def _used_today(db: Session, site_id) -> int:
    """Страниц в частях, начатых или слитых за сутки: запрос мог ждать слияния дольше суток. Открытой части здесь нет:
    пока она есть, новую не собираем."""
    day = func.now() - text("interval '24 hours'")
    return db.scalar(select(func.count()).select_from(PageMergeItem).join(
        PageMergeBatch, PageMergeBatch.id == PageMergeItem.batch_id).where(
        PageMergeItem.site_id == site_id, or_(PageMergeBatch.created_at > day, PageMergeBatch.merged_at > day))) or 0


def _proven(db: Session, site_id, repo: str) -> set[str]:
    done = db.scalars(select(PageMergeItem).where(
        PageMergeItem.site_id == site_id, func.lower(PageMergeItem.repo) == repo,
        PageMergeItem.verified_at.is_not(None)))
    return {kind for item in done for kind in _kinds(item)}


def _items(db: Session, batch: PageMergeBatch) -> list[PageMergeItem]:
    """Страницы, которые эта пачка еще ведет."""
    back = batch.kind == "rollback"
    return list(db.scalars(select(PageMergeItem).where(
        (PageMergeItem.rollback_id if back else PageMergeItem.batch_id) == batch.id,
        PageMergeItem.status == ("returning" if back else "moving")).order_by(PageMergeItem.id)))


# ---------- план изменений ----------

class _Plan:
    """Что пачка сделает с файлами нынешней ветки. dropped: страницы, которые в нее не войдут, и почему."""

    def __init__(self, repo: MergeRepo, tree: Tree, fmt: RepoFormat, items: list[PageMergeItem], rules):
        self.repo, self.tree, self.fmt, self.rules = repo, tree, fmt, rules
        self.data: dict[str, bytes] = {}  # новое содержимое файлов
        self.blobs: dict[str, str | None] = {}  # файлы, версия которых уже есть в git (None: удалить)
        self.placed: dict[uuid.UUID, dict | None] = {}
        self.dropped: dict[uuid.UUID, str] = {}
        self.titles: dict[uuid.UUID, str] = {}  # страницы, которые владелец уже вернул сам, с их нынешним заголовком
        self.weak = {i.path for i in items}

    def _now(self, path: str) -> bytes | None:
        return self.data[path] if path in self.data else _read(self.repo, self.tree, path)

    def each(self, items, step) -> "_Plan":
        for item in items:
            before = dict(self.data), dict(self.blobs)
            try:
                step(item)
            except (PageFileError, RedirectsError) as e:
                self.data, self.blobs = before
                self.dropped[item.id] = e.code
            except PageRepoError as e:
                if e.transient:
                    raise
                self.data, self.blobs = before
                self.dropped[item.id] = e.code
        return self

    def merge(self, item: PageMergeItem) -> None:
        if _file_of(self.tree, self.fmt, item.slug) != item.path or self.tree.files[item.path] != item.blob:
            raise PageRepoError("changed")  # согласие было для другой версии слабой страницы
        if not _target_stands(self.tree, self.fmt, item):
            raise PageRepoError("target_not_found")  # сильную страницу убрали, переадресация повела бы в никуда
        self.placed[item.id] = None
        if item.target_url is not None:
            if self.rules is None:
                raise RedirectsError("no_redirects")
            path, kind = self.rules
            self.data[path] = redirects.add(self._now(path) or b"", kind, _path(item.url), _path(item.target_url))
            if item.section:
                strong = _target_file(self.tree, self.fmt, pe.slug_of(self.fmt, item.target_url))
                if strong in self.weak:
                    raise PageRepoError("target_is_weak")
                self.data[strong], piece = page_section.insert(self._now(strong) or b"", item.section)
                self.placed[item.id] = {"path": strong, "piece": piece}
        self.blobs[item.path] = None

    def restore(self, item: PageMergeItem) -> None:
        there = _beside(self.tree, self.fmt, item.slug)
        if any(self.tree.odd(p) for p in there):
            raise PageRepoError("changed_since")
        own = bool(there) and (there != [item.path] or self.tree.files[item.path] != item.blob)
        if own:  # владелец уже поставил сюда свою страницу: ее файл не трогаем, убираем только свое
            title = page_file.read(self.repo.blob(self.tree.files[there[0]]), pe._keys(self.fmt)).get("title")
            if title is None:
                raise PageRepoError("changed_since")
            self.titles[item.id] = title.value[:500]
        if item.target_url is not None and self.rules is not None and self._now(self.rules[0]) is not None:
            path, kind = self.rules
            self.data[path] = redirects.drop(self._now(path) or b"", kind, _path(item.url), _path(item.target_url))
        if item.placed and self._now(item.placed["path"]) is not None:
            path = item.placed["path"]
            try:
                self.data[path] = page_section.remove(self._now(path) or b"", item.placed["piece"])
            except PageFileError:
                if not own:
                    raise  # раздел правили после нас. Страница уже на сайте: оставляем его как есть
        if not own:
            self.blobs[item.path] = item.blob

    def changes(self) -> list[Change]:
        out = [Change(p, self.tree.files.get(p), blob_sha(data), data) for p, data in self.data.items()]
        out += [Change(p, self.tree.files.get(p), after) for p, after in self.blobs.items()]
        return sorted((c for c in out if c.before != c.after), key=lambda c: c.path)


# ---------- проход ----------

def work(site_id, deps) -> bool:
    """Довести начатые пачки сайта, затем собрать следующую и провести ее, сколько получится. False: не получилось
    ничего."""
    results = []
    try:
        for _ in range(3):  # проверенная сразу пачка освобождает место следующей
            with deps.factory()() as db:
                ids = list(db.scalars(select(PageMergeBatch.id).where(PageMergeBatch.site_id == site_id, _due())
                                      .order_by(PageMergeBatch.next_at)))
                db.rollback()
                if not ids:
                    made = _form(db, site_id)
                    ids = [made] if made is not None else []
            if not ids:
                break
            results += [advance(batch_id, deps) for batch_id in ids]
    except Exception:  # noqa: BLE001 - база недоступна: повторит обход
        log.warning("объединение страниц: сбой прохода (%s)", type(sys.exc_info()[1]).__name__)
        return False
    return not results or set(results) != {"error"}


def _due():
    return and_(PageMergeBatch.status.in_(MOVING), PageMergeBatch.next_at <= func.now(),
                or_(PageMergeBatch.lease_until.is_(None), PageMergeBatch.lease_until < func.now()))


def advance(batch_id, deps) -> str:
    """Один проход пачки под арендой. Исключений нет: сбой оставляет состояние, следующий проход повторит."""
    try:
        with deps.factory()() as db:
            got = db.scalar(update(PageMergeBatch).where(
                PageMergeBatch.id == batch_id, PageMergeBatch.status.in_(MOVING),
                or_(PageMergeBatch.lease_until.is_(None), PageMergeBatch.lease_until < func.now()))
                .values(lease_until=func.now() + _seconds(pe.LEASE), checked_at=func.now())
                .returning(PageMergeBatch.id))
            db.commit()
            if got is None:
                return "busy"
            try:
                return _Pass(db, batch_id, deps).run()
            finally:
                db.rollback()
                db.execute(update(PageMergeBatch).where(PageMergeBatch.id == batch_id).values(lease_until=None))
                db.commit()
    except Exception:  # noqa: BLE001 - база или ошибка в коде: аренда истечет, обход повторит
        log.warning("объединение страниц: сбой пачки (%s)", type(sys.exc_info()[1]).__name__)
        return "error"


class _Cancelled(Exception):
    """Пока шла сеть, пачку сняли (отключили доступ): ничего не пишем."""


class _Pass:
    """self.batch и self.items это копии строк вне сессии: сеть идет без открытой транзакции."""

    def __init__(self, db: Session, batch_id, deps):
        self.db, self.id, self.deps = db, batch_id, deps
        self._load()

    def _load(self) -> None:
        self.db.expire_all()
        self.batch = self.db.scalars(select(PageMergeBatch).where(PageMergeBatch.id == self.id)).one()
        self.items = _items(self.db, self.batch)
        self.db.expunge_all()
        self.db.rollback()

    def run(self) -> str:
        try:
            for status, step in (("opening", self._opening), ("open", self._following), ("merged", self._live)):
                if self.batch.status == status:
                    step()
        except _Cancelled:
            self._load()
        return self.batch.status

    def _to(self, status: str, error: str | None = None, *, delay: float | None = None, items=None, **values) -> None:
        """Записать состояние пачки и ее страниц одной транзакцией и только если пачка все еще та, с которой начат
        шаг. items(строка страницы): что с ней сделать."""
        batch = self.batch
        _lock(self.db, batch.site_id)
        if status in ("verified", "stale", *BROKEN):
            values["finished_at"] = now()
        done = self.db.scalar(update(PageMergeBatch).where(
            PageMergeBatch.id == self.id, PageMergeBatch.status == batch.status).values(
            status=status, error=error, next_at=None if delay is None else func.now() + text(
                "interval '%d seconds'" % delay), **values).returning(PageMergeBatch.id))
        if done is None:
            self.db.rollback()
            raise _Cancelled
        if items is not None:
            for item in _items(self.db, batch):
                items(item)
        if status != batch.status:
            _audit(self.db, batch.client_id, None, status, self.id, kind=batch.kind, error=error,
                   pr=values.get("pr_number") or batch.pr_number)
        self.db.commit()
        self._load()

    def _stop(self) -> str | None:
        """Почему сейчас нельзя писать в репозиторий: перечитывается перед каждой записью."""
        self.db.rollback()
        try:
            if self.db.scalar(select(PageMergeBatch.status).where(PageMergeBatch.id == self.id)) != self.batch.status:
                return "cancelled"
            stopped = _stopped(self.db, self.batch.client_id)
            if stopped is not None:
                return stopped
            if self.batch.kind == "merge" and not all(_still_allowed(self.db, i) for i in self.items):
                return "permission_off"
            if _own_repo(self.db, self.batch.client_id)[0].lower() != self.batch.repo.lower():
                return "repo_changed"
            if self.batch.kind == "merge":
                trial = _Trial(self.db, self.batch.client_id)
                if any(trial.holds(i.url, i.target_url) for i in self.items):
                    return "trial_running"
                if repo_reach.merges_stopped(self.db, self.batch.client_id):
                    return "site_keeps_pages"
        except Refused as e:
            return e.code
        finally:
            self.db.rollback()
        return None

    def _repo(self) -> tuple[MergeRepo, RepoFormat]:
        repo, name, fmt = _open(self.db, self.batch.client_id, self.deps, write=True)
        if name.lower() != self.batch.repo.lower():
            repo.close()
            raise Refused("repo_changed")
        return repo, fmt

    def _undo(self, code: str | None, status: str = "stale") -> None:
        """PR этой пачки нет или он закрыт нами: страницы возвращаются в очередь."""
        def again(item: PageMergeItem) -> None:
            item.tries += 1
            if self.batch.kind == "rollback":
                item.rollback_id = None
                if item.tries >= MAX_TRIES:
                    _back(item, "rollback", "failed", "repo_busy")
            else:
                item.status, item.batch_id, item.placed = "queued", None, None
                if item.tries >= MAX_TRIES:
                    item.status, item.error = "stale", "repo_busy"

        self._to(status, code, items=again)

    def _close(self, status: str, code: str | None, **values) -> None:
        """Пачка кончилась неудачей: новое согласие или решение человека."""
        self._to(status, code, items=lambda item: _back(item, self.batch.kind, "closed" if status == "closed"
                                                        else "failed", code), **values)

    # PR
    def _opening(self) -> None:
        batch = self.batch
        if now() - batch.created_at > pe.PR_MAX_AGE:
            return self._close("failed", "github_unavailable")
        try:
            repo, fmt = self._repo()
        except Refused as e:
            return self._again(e.code) if e.status >= 500 else self._undo(e.code)
        try:
            title, body = _pull_text(batch, self.items)
            ready = [Change(p, before, after) for p, before, after in batch.changes or ()]
            stop = self._stop()
            if stop == "cancelled":
                raise _Cancelled
            number = None
            if ready:  # прошлый проход оборвался: PR или хотя бы ветка могли появиться
                number = repo.find(batch.mark, ready) if stop is not None else repo.resume(
                    mark=batch.mark, changes=ready, title=title, body=body)
            if number is None and stop is not None:
                return self._undo(stop)
            if number is None:
                planned = self._plan(repo, fmt)
                if planned is None:
                    return None
                commit, changes = planned
                title, body = _pull_text(batch, self.items)
                if self._stop() is not None:  # пока читали, могли выключить: следующий проход разберется
                    return self._again(None)
                repo.commit(mark=batch.mark, commit=commit, changes=changes, title=title)
                number = repo.resume(mark=batch.mark, changes=changes, title=title, body=body)
                if number is None:
                    return self._again("github_unavailable")
            self._to("open", pr_number=number, tries=0, delay=0)
        except PageRepoError as e:
            if e.transient:
                return self._again(e.code)
            self._undo(e.code, "failed")  # очередь ждет человека, согласие остается
        finally:
            repo.close()

    def _plan(self, repo: MergeRepo, fmt: RepoFormat) -> tuple[str, list[Change]] | None:
        """Посчитать изменения и записать их в пачку до обращения к GitHub: по ним обрыв узнает свою ветку. None:
        делать нечего."""
        batch = self.batch
        back = batch.kind == "rollback"
        if back:
            self._close_left_open(repo)
        tree = repo.tree()
        rules, old = None, self._rules_of_items(tree) if back else {}
        if not back:
            try:
                rules = _place_of_rules(repo, tree)
            except RedirectsError:
                pass  # страницы с целью выбудут с no_redirects
            except PageRepoError as e:
                if e.transient:
                    raise
        plan = _Plan(repo, tree, fmt, self.items, None)
        heads: dict[str, live_page.Head] = {}
        until = time.monotonic() + PLAN_TIME
        # возврат идет от последнего раздела к первому: тогда в сильной странице не остается лишних пустых строк
        order = sorted(self.items, key=self._order, reverse=back)
        alone = rules is not None and not self._way_proven(rules)
        if alone:  # новый способ переадресации проверяется на одной странице, остальные ждут в очереди
            order.sort(key=lambda i: i.target_url is None)
        later: set[uuid.UUID] = set()
        for item in order:
            if alone and (plan.placed.keys() - plan.dropped.keys()) & {i.id for i in order if i.target_url}:
                later.add(item.id)
                continue
            if time.monotonic() > until:
                raise PageRepoError("github_unavailable", transient=True)
            if not back and (code := self._closed_target(item, heads)) is not None:
                plan.dropped[item.id] = code
                continue
            plan.rules = old.get(item.batch_id) if back else rules
            plan.each([item], plan.restore if back else plan.merge)
        changes, kept = plan.changes(), [i for i in self.items if i.id not in {*plan.dropped, *later}]

        def note(item: PageMergeItem) -> None:
            if item.id in plan.dropped:
                _back(item, batch.kind, "stale", plan.dropped[item.id])
            elif item.id in later:
                item.status, item.batch_id, item.placed = "queued", None, None
            elif not back:
                item.placed = plan.placed[item.id]
            else:
                item.title = plan.titles.get(item.id, item.title)

        if not kept:
            self._to("stale", items=note)
            return None
        if not changes:  # возврат: владелец уже сделал то же сам, осталось посмотреть живые страницы
            self._to("merged", items=note, changes=[], merged_at=now(), tries=0, delay=0)
            return None
        self._to("opening", items=note, changes=[[c.path, c.before, c.after] for c in changes], delay=60,
                 redirects=None if rules is None else {"file": rules[0], "kind": rules[1]})
        return tree.commit, changes

    def _close_left_open(self, repo: MergeRepo) -> None:
        """Доступ отключали при открытом запросе, он мог остаться открытым: слитый позже, он снова убрал бы страницу."""
        left = self.db.execute(select(PageMergeBatch.pr_number, PageMergeBatch.mark).where(
            PageMergeBatch.id.in_({i.batch_id for i in self.items}), PageMergeBatch.merged_at.is_(None),
            PageMergeBatch.pr_number.is_not(None))).all()
        self.db.rollback()
        for number, mark in left:
            repo.withdraw(number, mark)

    def _way_proven(self, rules: tuple[str, str]) -> bool:
        """Переадресацию в этом файле уже видели на живом сайте. Способ могли сменить: тогда он снова неизвестен."""
        done = self.db.scalars(select(PageMergeBatch.redirects).join(
            PageMergeItem, PageMergeItem.batch_id == PageMergeBatch.id).where(
            PageMergeItem.site_id == self.batch.site_id, func.lower(PageMergeItem.repo) == self.batch.repo.lower(),
            PageMergeItem.target_url.is_not(None), PageMergeItem.verified_at.is_not(None))).all()
        self.db.rollback()
        return {"file": rules[0], "kind": rules[1]} in done

    @staticmethod
    def _order(item: PageMergeItem):
        return item.approved_at or now(), item.created_at, item.id

    def _closed_target(self, item: PageMergeItem, heads: dict[str, live_page.Head]) -> str | None:
        """Почему на сильную страницу вести уже нельзя: с согласия могли пройти дни. Сайт молчит: ждем, но не вечно."""
        if item.target_url is None:
            return None
        head = heads.get(item.target_url) or self.deps.head(item.target_url)
        heads[item.target_url] = head
        if head.state == live_page.NOT_READY and self.batch.tries < MAX_TRIES:
            raise PageRepoError("target_not_ready", transient=True)
        if head.state != live_page.OK:
            return "target_" + head.state
        return "target_closed" if head.robots & {"noindex", "none"} else None

    def _lost_target(self) -> str | None:
        """То же перед самым слиянием: запрос мог простоять открытым до двух недель."""
        if self.batch.kind == "rollback":
            return None
        until = time.monotonic() + PLAN_TIME
        heads: dict[str, live_page.Head] = {}
        for item in self.items:
            code: str | None
            try:
                code = "target_not_ready" if time.monotonic() > until else self._closed_target(item, heads)
            except PageRepoError as e:
                code = e.code
            if code is not None:
                return code
        return None

    def _rules_of_items(self, tree: Tree) -> dict:
        """Где стоит переадресация каждой возвращаемой страницы: файл записан в пачке, которая ее убрала."""
        got = self.db.execute(select(PageMergeBatch.id, PageMergeBatch.redirects).where(
            PageMergeBatch.id.in_({i.batch_id for i in self.items}))).all()
        self.db.rollback()
        return {key: (r["file"], r["kind"]) for key, r in got
                if r is not None and (r["file"] in tree.files or tree.odd(r["file"]))}

    def _again(self, code: str | None) -> None:
        tries = min(self.batch.tries + 1, 1000)
        self._to("opening", code, tries=tries, delay=min(30 * 2 ** min(tries, 7), 3600))

    def _wait(self, code: str | None) -> None:
        """PR открыт, ждем: проверок сборки, слияния владельцем или ответа GitHub."""
        n = min(self.batch.tries, len(pe.MERGE_DELAYS) - 1)
        self._to("open", code, tries=min(self.batch.tries + 1, 1000), delay=pe.MERGE_DELAYS[n])

    def _following(self) -> None:
        batch = self.batch
        try:
            repo, fmt = self._repo()
        except Refused as e:
            return self._wait(e.code)
        number, changes = batch.pr_number or 0, [Change(p, a, b) for p, a, b in batch.changes or ()]
        try:
            state, merged_at = repo.pull(number, batch.mark)
            if state == "open":
                stop = self._stop()
                if stop == "cancelled":
                    raise _Cancelled
                old = now() - batch.created_at > pe.PR_MAX_AGE
                if old or stop in ("permission_off", "trial_running"):  # согласия больше нет: открытым PR не держим
                    repo.withdraw(number, batch.mark)
                    return self._close("closed", "pr_old" if old else stop)
                if stop == "site_keeps_pages" and self._return_waits():  # возврат страниц остановка не держит
                    repo.withdraw(number, batch.mark)
                    return self._undo("return_first")
                if stop is not None:
                    return self._wait(stop)
                res = repo.merge_batch(number, mark=batch.mark, changes=changes, title=_pull_text(batch, self.items)[0],
                                       allowed=lambda: self._stop() is None,
                                       stands=lambda tree: batch.kind == "rollback" or all(
                                           _target_stands(tree, fmt, i) for i in self.items),
                                       lost=self._lost_target)
                if res.code in ("base_changed", "conflict", *TARGET_LOST):  # соберем пачку заново, негодное выбудет
                    repo.withdraw(number, batch.mark)
                    return self._undo(res.code)
                if not res.merged and self._return_waits():
                    repo.withdraw(number, batch.mark)
                    return self._undo("return_first")
                if not res.merged:
                    return self._wait(None if res.code in ("not_open", "pending", "sha_changed") else res.code)
                state, merged_at = repo.pull(number, batch.mark)
            if state == "closed":
                return self._close("closed", None)
            if state != "merged":  # слито, а чтение отстало
                return self._wait(None)
            self._merged(repo, fmt, changes, merged_at or now())
        except PageRepoError as e:
            self._wait(e.code)
        finally:
            repo.close()

    def _return_waits(self) -> bool:
        """Человек возвращает страницы, а эта пачка объединения застряла на открытом запросе."""
        got = self.batch.kind == "merge" and self.db.scalar(select(PageMergeItem.id).where(
            PageMergeItem.site_id == self.batch.site_id, PageMergeItem.status == "returning",
            PageMergeItem.rollback_id.is_(None)).limit(1)) is not None
        self.db.rollback()
        return got

    def _merged(self, repo: MergeRepo, fmt: RepoFormat, changes: list[Change], at) -> None:
        """Слито. Сверяем ветку: владелец мог поправить PR и слить сам."""
        tree = repo.tree()
        if all(tree.files.get(c.path) == c.before for c in changes) and now() - at < pe.READ_LAG:
            return self._to("open", delay=pe.MERGE_DELAYS[0])  # чтение отстало от слияния
        back = self.batch.kind == "rollback"
        good = all(bool(_beside(tree, fmt, i.slug)) if back else i.path not in tree.files for i in self.items)
        rules = self.batch.redirects
        if good and not back and rules is not None:
            data = _read(repo, tree, rules["file"]) or b""
            try:
                good = all(redirects.mentions(data, rules["kind"], _path(i.url)) for i in self.items
                           if i.target_url is not None)
            except RedirectsError:
                good = False
        if not good:
            return self._close("diverged", "edited", merged_at=at)
        self._to("merged", merged_at=at, tries=0, delay=pe.LIVE_DELAYS[0])

    # живой сайт
    def _live(self) -> None:
        batch = self.batch
        if not self.items:  # все страницы уже возвращают
            return self._to("closed", "returned")
        site = site_of(self.db, batch.client_id)
        here = site is not None and pe._host(site.url) == pe._host(self.items[0].url)
        self.db.rollback()
        if not here:  # адрес сайта сменили: страницы прежнего больше не читаем
            return self._close("failed", "site_changed")
        until, bad, seen = time.monotonic() + LIVE_TIME, None, {}
        heads: dict[str, live_page.Head] = {}
        for item in self.items:
            if time.monotonic() > until:
                break
            seen[item.id] = code = self._shows(item, heads)
            if code is not None:
                bad = bad or code
                if batch.tries < STRICT_TRIES:
                    break
        good = {key for key, code in seen.items() if code is None}
        done_as = "rolled_back" if batch.kind == "rollback" else "verified"

        def note(item: PageMergeItem) -> None:
            if item.id in good:
                item.status, item.error = done_as, None
                if done_as == "verified":
                    item.verified_at = now()
                _task_over(self.db, item, done_as)
            elif item.id in seen:
                item.error = seen[item.id] if batch.tries + 1 >= SHOW_TRIES else None

        if len(good) == len(self.items):
            return self._to("verified", items=note)
        if bad is None:  # не успели посмотреть все
            return self._to("merged", batch.error, items=note, delay=5)
        age = now() - (batch.merged_at or batch.created_at)
        n = min(batch.tries, len(pe.LIVE_DELAYS) - 1)
        self._to("merged", bad if batch.tries + 1 >= SHOW_TRIES else None, items=note,
                 tries=min(batch.tries + 1, 1000), delay=None if age > pe.LIVE_MAX else pe.LIVE_DELAYS[n])

    def _shows(self, item: PageMergeItem, heads: dict[str, live_page.Head]) -> str | None:
        """None: живой сайт показывает то, что согласовано."""
        same = live_page.norm_text
        if self.batch.kind == "rollback":
            head = self.deps.head(item.url)
            if head.state != live_page.OK:
                return "page_" + head.state
            return None if same(item.title) in same(head.title) + " " + same(head.h1) else "title_not_used"
        got = self.deps.moved(item.url, item.target_url)
        if got != live_page.OK:
            return "no_redirect" if got == live_page.NOT_FOUND else got
        if item.target_url is None:
            return None
        head = heads.get(item.target_url) or self.deps.head(item.target_url)
        heads[item.target_url] = head
        if head.state != live_page.OK:
            return "target_" + head.state
        if head.robots & {"noindex", "none"}:
            return "target_closed"
        want = same(page_section.fragment(item.section))[:live_page.MAX_FRAGMENT] if item.section else ""
        return None if want in head.text else "section_not_shown"


def _pull_text(batch: PageMergeBatch, items: list[PageMergeItem]) -> tuple[str, str]:
    back = batch.kind == "rollback"
    lines = ["Echo AI возвращает страницы, которые убрал раньше." if back else
             "Echo AI объединяет слабые страницы сайта с сильными. Список проверил и согласовал человек: владелец "
             "проекта или, с его разрешения, сотрудник Echo AI.", ""]
    for i in items:
        what = "страница убирается" if i.target_url is None else "переадресация на %s" % i.target_url
        if back:
            what = "страница возвращается"
        elif i.section:
            what += ", раздел переносится"
        lines.append("- %s: %s" % (i.url, what))
    lines += ["", "Остальные файлы не меняются. Если это не нужно, закройте запрос без слияния: очередь остановится."]
    return ("Вернуть страницы: %d" if back else "Объединить страницы: %d") % len(items), "\n".join(lines)


# ---------- очередь «Страницы в поиске» ----------

def _task_over(db: Session, item: PageMergeItem, status: str) -> None:
    """Пункт «Слить со страницей» закрыт. Страницу вернули: решение о ней снимается, она снова в очереди."""
    mine = (PageTask.client_id == item.client_id, PageTask.url.in_(_spellings(item.url)), PageTask.kind == "merge")
    if status == "rolled_back":
        db.execute(delete(PageTask).where(*mine))
    else:
        db.execute(update(PageTask).where(*mine).values(status="done"))


# ---------- обход ----------

def sweep_once(deps=None) -> int:
    deps = deps or _deps
    with deps.factory()() as db:
        waiting = select(PageMergeItem.site_id).where(or_(
            PageMergeItem.status == "queued",
            and_(PageMergeItem.status == "returning", PageMergeItem.rollback_id.is_(None))))
        sites = list(db.scalars(waiting.union(select(PageMergeBatch.site_id).where(_due()))))
        db.rollback()
    if sites and not any([work(site_id, deps) for site_id in sites]):
        raise job_health.AllFailed()
    return len(sites)


def _sweep_loop(interval: int, first: int) -> None:
    time.sleep(first)
    while True:
        try:
            job_health.sweep("page_merge", sweep_once)
        except Exception:  # noqa: BLE001 - база недоступна: следующий обход
            log.warning("объединение страниц: обход не выполнен (%s)", type(sys.exc_info()[1]).__name__)
        time.sleep(interval)


_sweeper_lock = threading.Lock()
_sweeper: threading.Thread | None = None


def start_sweeper(interval: int = pe.SWEEP_INTERVAL, first: int = pe.SWEEP_FIRST + 20) -> bool:
    """Поток обхода в процессе API (служба одна). Выключатель общий с «Правкой страниц»: ECHO_PAGE_EDIT_SWEEP=off."""
    global _sweeper
    on = pe.sweep_enabled()
    job_health.watch("page_merge", on)
    if not on:
        return False
    with _sweeper_lock:
        if _sweeper is not None and _sweeper.is_alive():
            return False
        _sweeper = threading.Thread(target=_sweep_loop, args=(interval, first), name="page-merge-sweep", daemon=True)
        _sweeper.start()
    return True


# ---------- кабинет ----------

def _item_view(item: PageMergeItem, batches: dict, repo: str | None, replaced: set) -> dict:
    status = "expired" if item.status == "proposed" and item.expires_at < now() else item.status
    batch = batches.get(item.batch_id)
    return {"id": str(item.id), "batch": str(item.batch_id) if item.batch_id else None, "url": item.url,
            "title": item.title, "target": item.target_url,
            "target_title": item.target_title, "section": item.section if status == "proposed" else None,
            "has_section": bool(item.section), "status": status, "error": item.error,
            "info": item.info if status == "proposed" else None, "preview_sha": item.preview_sha,
            "expires_at": _iso(item.expires_at), "approved_at": _iso(item.approved_at),
            "verified_at": _iso(item.verified_at),
            "can_rollback": (_could_leave(batch) and status in ("moving", "verified", "failed")
                             and repo == item.repo.lower() and item.id not in replaced)}


def _batch_view(batch: PageMergeBatch, count: int) -> dict:
    return {"id": str(batch.id), "kind": batch.kind, "status": batch.status, "error": batch.error, "count": count,
            "pr_url": "https://github.com/%s/pull/%d" % (batch.repo, batch.pr_number) if batch.pr_number else None,
            "created_at": _iso(batch.created_at), "merged_at": _iso(batch.merged_at),
            "checked_at": _iso(batch.checked_at)}


def view(db: Session, client_id) -> dict:
    """GET /api/site/page-merge. Ни сайт, ни GitHub не вызываются."""
    out: dict[str, Any] = {"available": False, "reason": None, "enabled": False,
                           "version": PERMISSION_VERSION, "repo": None, "site_url": None, "paused": None, "reach": None,
                           "limits": {"rows": MAX_ROWS, "open": MAX_OPEN, "batch": BATCH, "per_day": MAX_PER_DAY,
                                      "section_max": page_section.MAX_SECTION},
                           "items": [], "batches": []}
    site, repo = site_of(db, client_id), None
    try:
        shown = _own_repo(db, client_id)[0]
        repo = shown.lower()
        out["repo"], out["site_url"] = shown, site.url if site is not None else None
        out["available"], out["reason"] = True, _stopped(db, client_id)
        out["reach"] = repo_reach.view(db, client_id)
    except Refused as e:
        out["reason"] = e.code
    if site is None:
        return out
    out["enabled"] = enabled(db, site.id)
    batches = {b.id: b for b in db.scalars(select(PageMergeBatch).where(
        PageMergeBatch.site_id == site.id, PageMergeBatch.client_id == client_id)
        .order_by(PageMergeBatch.created_at.desc()))}
    mine = select(PageMergeItem).where(PageMergeItem.site_id == site.id, PageMergeItem.client_id == client_id)
    rows = db.scalars(mine.order_by(PageMergeItem.status.in_(OPEN_ITEMS).desc(), PageMergeItem.created_at.desc(),
                                    PageMergeItem.id).limit(LIST_LIMIT).execution_options(populate_existing=True))
    replaced = _replaced(db, site.id)
    out["items"] = [_item_view(i, batches, repo, replaced) for i in rows]
    counts = Counter(key for pair in db.execute(select(PageMergeItem.batch_id, PageMergeItem.rollback_id).where(
        PageMergeItem.site_id == site.id)) for key in pair if key is not None)
    out["batches"] = [_batch_view(b, counts[b.id]) for b in list(batches.values())[:BATCH_LIMIT]]
    stuck = _blocker(db, site.id, shown=True)
    out["paused"] = {"batch": str(stuck.id), "error": stuck.error or stuck.status} if stuck is not None else None
    return out
