"""Улучшение записей WordPress (Issue #1605, docs/PAGE-IMPROVE.md, раздел 2а): что page_improve делает на таком сайте.

Что и когда менять, решает page_improve, а правку, сверку и возврат делает site_edit с признаком auto. Здесь разница
между записью WordPress и страницей из репозитория:
- меняется только заголовок записи: берет ли тема краткое описание в поиск, зависит от плагинов сайта (у записей Echo AI
  его выводит наш плагин 1.4.0, решение 1668);
- запись берем, только если ее заголовок стоит в `<title>` живой страницы: иначе его задает SEO-плагин и правка поиска
  не касается (title_not_used);
- site_edit сверяет запись через REST, а показал ли сайт новый заголовок посетителю, смотрим сами (progress);
- возврат идет в той же правке, а не отдельным запросом.
Отказы отдаем с теми же кодами и классом, что page_edit: у page_improve один разбор причин.
"""
import html
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from echo_api import page_edit as pe
from echo_api import page_watch
from echo_api import site_edit as se
from echo_api.models import PageImprove, PageTask, Site, SiteEdit, SiteEditSetting, WpCredential, now
from echo_api.publishing import live_page, restore_guard
from echo_api.publishing.page_links import page_id

SHOW_TTL = timedelta(days=7)  # столько ждем, пока сайт покажет новый заголовок: дальше возвращаем прежний
CHECK_TTL = timedelta(days=2)  # столько сверяем правку с неизвестным исходом
RETURN_TTL = timedelta(days=14)
# запись меняли после нас, или она уже не та: прежнее поверх чужого не пишем
KEPT = ("changed_since", "address_changed", "not_ours", "not_a_post", "not_published", "protected")
# такого адреса среди записей нет: рубрики, страницы, записи других проектов. Скоро это не изменится
NOT_POSTS = ("post_not_found", "not_a_post", "other_project", "not_ours")
# дело в сайте, а не в записи: остальные час не читаем
SITE_CODES = ("site_error", "plugin_needed", "no_right")


@dataclass(frozen=True)
class Deps:
    """Сайт и потоки правки; тесты подставляют поддельные."""
    editor: Any = field(default_factory=se.get_editor)
    runner: Any = field(default_factory=se.get_runner)
    head: Callable[[str], live_page.Head] = live_page.head


@contextmanager
def _codes() -> Iterator[None]:
    try:
        yield
    except se.Refused as e:
        raise pe.Refused(e.code, e.status) from None


def _site(db: Session, client_id) -> Site:
    return se._require_wordpress(se.site_of(db, client_id))


def require_on(db: Session, client_id) -> Site:
    """Новую правку можно начать: разрешение, оплата, доступ с отметкой «старые записи»."""
    with _codes():
        site = _site(db, client_id)
        se._require_paid_edit(db, client_id)
        if restore_guard.held_readonly(db):
            raise se.Refused("restore_hold")
        access = se._access_row(db, client_id, site)
        if access is None:  # раньше разрешения: включенное отметкой в плагине без доступа выглядит выключенным
            raise se.Refused("no_access")
        if not se.auto_allowed(db, site.id):
            raise se.Refused("auto_not_allowed")
        if not access.can_reconcile:
            raise se.Refused("no_right")
        return site


def fits(site: Site, url: str) -> bool:
    """Адрес может быть записью. Точно скажет сам сайт: по адресу запись от страницы не отличить."""
    try:
        se._old_address(site, url)
    except se.Refused:
        return False
    return True


def _norm(value: str) -> str:
    """WordPress показывает заголовок со своими кавычками, тире и знаком умножения."""
    return re.sub(r"(?<=\d)×(?=\d)", "x", live_page.norm_text(html.unescape(value)))


def shows(head: live_page.Head, title: str, before: str = "") -> bool:
    """before: прежний заголовок. Новый бывает его частью: прежнего на странице быть не должно (page_edit.shows)."""
    seen, new, old = _norm(head.title), _norm(title), _norm(before)
    return head.state == live_page.OK and new in seen and not (old != new and new in old and old in seen)


# чем темы и плагины отделяют заголовок записи от названия сайта; тире и дефис только с пробелом: «кухни-столовые»
_EDGE = r"[|·•~*<>/\\]|::"


def _whole(head: live_page.Head, title: str) -> bool:
    """Заголовок стоит в `<title>` целиком, рядом только название сайта. Слово «Кухни» внутри «Кухни на заказ в Туле»
    это заголовок SEO-плагина: от правки записи он не изменится."""
    return re.search(r'(?:^|%s|\s[-:"]\s)\s*%s\s*(?:$|%s|(?<=\s)[-:"]\s)' % (_EDGE, re.escape(_norm(title)), _EDGE),
                     _norm(head.title)) is not None


def _article_text(rendered: str, head: live_page.Head) -> str:
    """Абзацы записи, которые страница показывает посетителю целиком: закрытое от него наружу не идет."""
    parser = live_page._Text(paragraphs=True)
    try:
        parser.feed(rendered)
        parser.close()
    except (ValueError, AssertionError):
        return ""
    paras = [" ".join(p.split()) for p in parser.paragraphs]
    return pe.PARAGRAPH.join(p for p in paras if live_page.norm_text(p) in head.text)


def read(db: Session, client_id, url: str, deps: Deps) -> dict:
    """Нынешний заголовок записи и ее текст, по которому пишут новый (ответ как у page_edit.read_page)."""
    site = require_on(db, client_id)
    with _codes():
        address, slug = se._old_address(site, url)
        se._not_control(db, client_id, address)
        st = se._read(db, client_id, deps.editor,
                      lambda a: se._find_old(db, client_id, site, a, address, slug, text=True, ours=True))
        se._own_pub(db, client_id, st)
        if "<" in st.title:
            raise se.Refused("has_markup")  # прежнее с разметкой WordPress при возврате вычистил бы
    head = deps.head(st.link)
    if head.state != live_page.OK:
        raise pe.Refused("page_" + head.state, 502 if head.state == live_page.NOT_READY else 409)
    if not _whole(head, st.title):
        raise pe.Refused("title_not_used")
    return {"file_sha": se._state_sha(st)[:40], "title": html.unescape(st.title), "description": None,
            "description_editable": False, "text": _article_text(st.rendered, head)}


def propose(db: Session, client_id, row: PageImprove, deps: Deps) -> tuple[Any, str]:
    """(номер правки, что в ней согласуем)."""
    with _codes():
        edit = se.propose(db, client_id=client_id, site=_site(db, client_id), user_id=None, url=row.url, field="title",
                          value=row.title, editor=deps.editor, auto=True, version=row.file_sha)
        return edit.id, edit.before_sha


def approve(db: Session, client_id, edit_id, sha: str, url: str, deps: Deps) -> None:
    with _codes():
        se.approve(db, client_id=client_id, site=_site(db, client_id), user_id=None, edit_id=edit_id, sha=sha,
                   editor=deps.editor, runner=deps.runner, auto=True)
    for address in pe._spellings(url):  # пункт «Переписать заголовок» взят в работу, как у page_edit
        try:
            return page_watch.decide(db, client_id, address, "title", "in_work", None, role="system")
        except page_watch.WatchError:
            db.rollback()


def task_done(db: Session, client_id, url: str) -> None:
    db.execute(update(PageTask).where(PageTask.client_id == client_id, PageTask.url.in_(pe._spellings(url)),
                                      PageTask.kind == "title", PageTask.status == "in_work").values(status="done"))


def withdraw(db: Session, client_id, edit_id) -> None:
    try:
        se.reject(db, client_id=client_id, site=_site(db, client_id), user_id=None, edit_id=edit_id, auto=True)
    except se.Refused:
        db.rollback()


def _edit(db: Session, row: PageImprove) -> SiteEdit | None:
    return db.get(SiteEdit, row.site_edit_id, populate_existing=True) if row.site_edit_id else None


def tidy(db: Session, client_id, site_id) -> None:
    """Правки, оборванные перезапуском службы, и наши, и человека: пока они числятся в работе, сайт занят, а сам
    site_edit снимает их только при следующем действии или открытом экране."""
    if db.scalar(select(SiteEdit.id).where(SiteEdit.site_id == site_id,
                                           SiteEdit.status.in_(se.ACTIVE_STATES)).limit(1)):
        se._lock(db, client_id, site_id)
        se._sweep(db, site_id)
    db.commit()


def _moved_away(db: Session, edit: SiteEdit) -> bool:
    """Правка осталась на прежнем сайте клиента."""
    site = se.site_of(db, edit.client_id)
    return site is None or not fits(site, edit.post_url)


def _start(db: Session, fn, client_id, edit_id, deps: Deps) -> pe.Refused | None:
    try:
        with _codes():
            fn(db, client_id=client_id, site=_site(db, client_id), user_id=None, edit_id=edit_id, editor=deps.editor,
               runner=deps.runner, auto=True)
    except pe.Refused as e:
        db.rollback()
        return e
    return None


def progress(db: Session, row: PageImprove, due: bool, deps: Deps) -> tuple[str, str | None, datetime | None]:
    """Что с отправленной правкой: wait ждем, again проверили и ждем дальше, lost к сайту не обращалась, live сайт
    показал новый заголовок, hidden записан, но сайт его так и не показал, failed. Вторым причина, третьим время."""
    edit = _edit(db, row)
    if edit is None:
        return "failed", "gone", None
    if edit.status in ("proposed", "expired"):
        return "lost", None, None
    if edit.status in se.ACTIVE_STATES or edit.status in ("unknown", "verified") and not due:
        return "wait", None, None
    if _moved_away(db, edit):
        return "failed", "site_changed", None
    if edit.status == "unknown":
        if now() - (edit.applying_at or edit.created_at) > CHECK_TTL:
            return "failed", "unknown", None
        _start(db, se.start_check, row.client_id, edit.id, deps)
        return "again", None, None
    if edit.status == "verified":
        url, title, before, since = edit.post_url, edit.after_value, edit.before_value, edit.verified_at or now()
        db.rollback()
        if shows(deps.head(url), title, before):
            return "live", None, now()
        return ("hidden", "not_live", None) if now() - since > SHOW_TTL else ("again", None, None)
    return "failed", edit.status if edit.status == "rolled_back" else edit.error or edit.status, None


def replaced(db: Session, row: PageImprove) -> bool:
    """После нас заголовок, описание или текст записи меняли через «Править страницы» или саму статью убрали: числа уже
    не о нашей правке."""
    ours = _edit(db, row)
    return ours is not None and db.scalar(select(SiteEdit.id).where(
        SiteEdit.site_id == ours.site_id, SiteEdit.post_id == ours.post_id,
        SiteEdit.field.in_(("title", "excerpt", se.TEXT, *se.RETIRE)), SiteEdit.applying_at > ours.applying_at,
        SiteEdit.status.in_(("verified", "rolled_back", "unknown", *se.ACTIVE_STATES))).limit(1)) is not None


def standing(db: Session, row: PageImprove, deps: Deps) -> str:
    """Наш ли заголовок показывает сайт перед сравнением чисел: ours, again (сайт не ответил), replaced (заголовок
    сменил или дописал сам клиент, страницы больше нет; одному чтению page_improve не верит) или site_changed.
    По странице не понять, где кончается заголовок и начинается название сайта («Кухни - цены 2026»), поэтому сверяем
    и страницу, и сам заголовок записи."""
    edit = _edit(db, row)
    if edit is None:
        return "ours"  # чем кончилось, скажет _evaluate
    if _moved_away(db, edit):
        return "site_changed"
    # после rollback строк может уже не быть: разрешение сняли, пока читали сайт
    client_id, post_id, url, title = edit.client_id, edit.post_id, edit.post_url, edit.after_value
    db.rollback()
    head = deps.head(url)
    if head.state == live_page.NOT_READY:
        return "again"
    if not _whole(head, title):
        return "replaced"  # у неоткрывшейся страницы заголовка нет
    try:
        post = se._read(db, client_id, deps.editor,
                        lambda a: a.read_post(post_id, deadline=a.deadline_in(se.CALL_DEADLINE)))
    except se.Refused:
        return "again"  # запись не прочитать: рост чисел себе не приписываем
    finally:
        db.rollback()
    return "ours" if se._same(post.title, title) else "replaced"


def give_back(db: Session, row: PageImprove, due: bool, deps: Deps) -> str:
    """Вернуть прежний заголовок: wait, again, returned или not_returned."""
    edit = _edit(db, row)
    if edit is not None and edit.status == "rolled_back":
        return "returned"
    late = row.ended_at is None or now() - row.ended_at > RETURN_TTL
    if edit is None or edit.status not in ("verified", "unknown", *se.ACTIVE_STATES) or edit.error in KEPT:
        return "not_returned"
    if edit.status in se.ACTIVE_STATES:
        return "wait"
    if late or _moved_away(db, edit):
        return "not_returned"
    if not due:
        return "wait"
    act = se.start_rollback if edit.status == "verified" else se.start_check
    refused = _start(db, act, row.client_id, edit.id, deps)
    return "not_returned" if refused is not None and refused.code in ("not_found", "not_wordpress") else "again"


def touched(db: Session, site_id, since: datetime) -> set[str]:
    """Записи, которые меняли на сайте после since или меняют сейчас, и страницы, на которые поставили ссылку."""
    out: set[str] = set()
    for url, link in db.execute(select(SiteEdit.post_url, func.coalesce(SiteEdit.link, SiteEdit.retire)).where(
            SiteEdit.site_id == site_id, or_(SiteEdit.applying_at > since, SiteEdit.status.in_(se.ACTIVE_STATES)))):
        out |= {page_id(url), *((page_id(link["url"]),) if link and link["url"] else ())}
    return out


def busy(db: Session, site_id, per_day: int) -> bool:
    """Сейчас новую не ставим: на сайте идет действие или исчерпаны сутки."""
    if db.scalar(select(SiteEdit.id).where(SiteEdit.site_id == site_id,
                                           SiteEdit.status.in_(se.ACTIVE_STATES)).limit(1)):
        return True
    day = select(func.count()).select_from(SiteEdit).where(
        SiteEdit.site_id == site_id, SiteEdit.applying_at > now() - timedelta(days=1))
    return (db.scalar(day) or 0) >= se.MAX_PER_DAY or (db.scalar(day.where(SiteEdit.auto)) or 0) >= per_day


def edited(db: Session, site_id) -> list[tuple[Any, bool]]:
    """Правки без человека, которые вышли на сайт: (номер, вернули ли прежнее)."""
    return [(i, status == "rolled_back") for i, status in db.execute(select(SiteEdit.id, SiteEdit.status).where(
        SiteEdit.site_id == site_id, SiteEdit.auto, SiteEdit.verified_at.is_not(None)))]


def lost(db: Session, site_id) -> set:
    """Предложения без согласия: они остались от прерванного обхода."""
    return set(db.scalars(select(SiteEdit.id).where(SiteEdit.site_id == site_id, SiteEdit.auto,
                                                    SiteEdit.status == "proposed")))


def clients():
    """Кому открыты старые записи: кнопкой или отметкой в плагине. Можно ли править сейчас, решает require_on."""
    return select(SiteEditSetting.client_id).where(SiteEditSetting.old_version.in_(se.AUTO_VERSIONS)).union(
        select(WpCredential.client_id).where(WpCredential.can_reconcile, WpCredential.status == "active"))
