"""Улучшение вышедших страниц без человека (Issue #1605, docs/PAGE-IMPROVE.md).

Страницу показывают на первой странице Google, а кликают по ней мало (очередь «Переписать заголовок», page_watch):
Echo AI сам ставит новый заголовок и описание, через пять недель сравнивает числа и, если стало хуже, сам возвращает
прежнее. Адрес и текст статьи не меняются.

Правила:
- Только с нынешним разрешением владельца проекта (page_edit.auto_allowed). Все проверки файла, запроса, слияния, живой
  страницы и остановок делает page_edit, этот модуль решает, что и когда. На сайте с WordPress (PageImprove.wp) то же
  делает site_edit, а разницу между ними знает improve_wp; решения, пределы и итог здесь общие.
- Новый текст пишут не здесь: page_improve отдает задания (tasks) и принимает ответы (accept), проверяя их сам. Моделей
  и сети к ним здесь нет (решение 2).
- Числа Google наружу не идут. Что страница слабая, сервер никому не говорит: тексты запрашиваются для всех страниц
  раздела по порядку, который от чисел не зависит (_queue_to_ask), а какой из них ставить, решается здесь.
- На сайте одна правка за раз, пока страница не покажет новый заголовок, и не больше PER_DAY за сутки. Правка не
  дошла или два раза подряд стало хуже: пауза (_paused).
- Не трогаем страницы проверки ссылок (page_trials), страницы объединения (page_merge) и те, что меняли за последние
  RECENT дней: сравнить стало бы не с чем.
- Итог (judge) честный: «лучше» только при доказанном росте доли кликов, без страниц для сравнения так и сказано; мало
  показов: «не знаем». Отключили Google: числа и итог стираются (page_watch_gate.forget).
Журнал: действие и код, без адресов и текстов. Обход раз в десять минут в процессе API (start_sweeper).
"""
import hashlib
import html
import logging
import os
import sys
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from sqlalchemy import ColumnElement, and_, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError, InvalidRequestError
from sqlalchemy.orm import Session

from echo_api import brief, improve_text, improve_wp, job_health, labels, page_merge, page_trials, page_watch
from echo_api import page_edit as pe
from echo_api import site_edit as se
from echo_api.article_opportunities import wilson
from echo_api.collect_run import run_lock
from echo_api.models import (
    AuditLog,
    PageEdit,
    PageImprove,
    PageLift,
    PageTask,
    PageWatch,
    PageWatchPage,
    RepoAccess,
    Site,
    SiteEdit,
    SiteIndexPage,
    now,
)
from echo_api.publishing import live_page
from echo_api.publishing.page_links import page_id

log = logging.getLogger("echo_api.page_improve")

LOCK_KEY = 1_605_001  # pg_advisory_lock: один обход за раз, в том числе при смене версии службы
PER_DAY = 3  # правок без человека на сайт за сутки; общий предел page_edit.MAX_PER_DAY действует тоже
ASK_PER_DAY, ASK_OPEN, READS = 20, 20, 4  # текстов в сутки, ждущих ответа, чтений страниц за один обход
TEXT_MAX, TEXT_MIN = 6000, 300  # знаков текста страницы в задании; короче: писать не по чему
ASK_TTL = timedelta(days=14)  # столько ждем текст
RETRY = timedelta(hours=1)  # правку сейчас не поставить (доступ, оплата, пределы): повторим
RETURN_TTL = timedelta(days=14)  # столько пытаемся вернуть прежнее
NUMBERS_OLD = timedelta(days=page_watch.LAG_DAYS + 7)  # числа не обновлялись неделю: доступ Google мог сломаться
RECENT = timedelta(days=35)  # страницу меняли недавно: ее числа еще не устоялись
SETTLE_DAYS = 7  # дней после правки, за которые Google перечитает страницу; окно чисел начинается позже
NUMBERS_TTL = timedelta(days=90)  # столько ждем чисел
PAUSE_FAILED, PAUSE_WORSE = timedelta(days=7), timedelta(days=28)
AGAIN = timedelta(days=14)  # текст не пришел, не подошел или файл изменился: через столько просим заново
AGAIN_SITE = timedelta(days=1)  # WordPress не дал прочитать запись: дело в сайте, а не в ней
AGAIN_EDITED = timedelta(days=180)  # страницу уже правили, или по этому адресу в WordPress не запись
# решает человек; прежний заголовок оказался лучше
NEVER = ("sensitive", "personal", "returned", "not_returned", "rolled_back")
LATE = ("pr_old", "not_live")  # ждать перестали, но правка еще может выйти: владелец сольет запрос, сайт соберется
PEERS = 50  # страниц для сравнения
MIN_SHOWS, SITE_SHOWS, PEER_SHOWS, PEER_CLICKS = page_watch.TITLE_SHOWS, 200, 300, 5
FELL_SHOWS = 100  # показов до правки: меньше, и падение вдвое может быть случайным
LEVEL = page_watch.TITLE_LEVEL
FELL = 0.5  # показов осталось меньше половины, а у остального сайта нет: стало хуже
SWEEP_INTERVAL, SWEEP_FIRST = 600, 150
NOT_READY = "page_" + live_page.NOT_READY
ACTIVE = ("asked", "ready", "applying", "watching", "returning")
LIST_LIMIT = 60

# отказы page_edit, которые пройдут сами или по действию человека: страница здесь ни при чем
_WAIT = {"no_site", "no_access", "needs_action", "no_format", "service_hold", "work_unavailable", "restore_hold",
         "permission_off", "auto_not_allowed", "site_not_updated", "too_many_open", "already_open", "in_progress",
         "repo_changed", "expired", "not_wordpress", "reconnect_needed", "already_proposed", *improve_wp.SITE_CODES}


def _temporary(e: pe.Refused) -> bool:
    return e.status >= 429 or e.code in _WAIT


# ---------- чем правится сайт ----------

def _by_wp(db: Session, site: Site) -> bool:
    """Страницы правит site_edit. Разрешили правку через репозиторий: этот путь важнее."""
    return site.engine == "wordpress" and not pe.enabled(db, site.id)


def _allowed(db: Session, site_id, wp: bool) -> bool:
    return (se.auto_allowed if wp else pe.auto_allowed)(db, site_id)


def _lock(db: Session, client_id, site_id, wp: bool) -> None:
    """Тот же замок, под которым снимают разрешение: клиент раньше сайта в обоих случаях."""
    if wp:
        se._lock(db, client_id, site_id)
    else:
        pe._lock(db, site_id)


def _moved(row: PageImprove):
    """Номер правки, которой страницу меняли."""
    return row.site_edit_id if row.wp else row.edit_id


def _tie(row: PageImprove, edit_id) -> None:
    if row.wp:
        row.site_edit_id = edit_id
    else:
        row.edit_id = edit_id


_EDITED: ColumnElement[bool] = or_(PageImprove.edit_id.is_not(None), PageImprove.site_edit_id.is_not(None))


# ---------- новый текст ----------

def check_text(row: PageImprove, title, description) -> tuple[str, str | None]:
    """(заголовок, описание) для записи в файл или Refused с кодом (improve_text.check)."""
    try:
        return improve_text.check(title, description, before_title=row.before_title,
                                  before_description=row.before_description, page_text=row.page_text,
                                  with_description=row.with_description)
    except improve_text.TextError as e:
        raise pe.Refused(e.code, 422) from None


def no_personal(title: str, description: str | None, text: str | None, keep: frozenset[str]) -> str | None:
    """Текст страницы без абзацев с персональными данными: страница вышла, но телефоны, почта и имена людей
    нейросети не нужны. None: они в самом заголовке или описании, такую страницу оставляем человеку."""
    if labels.found(title, keep) or labels.found(description or "", keep):
        return None
    if _no_capitals(text):
        return ""
    return pe.PARAGRAPH.join(p for p in (text or "").split(pe.PARAGRAPH) if not labels.found(p, keep))


def _no_capitals(text: str | None) -> bool:
    """Весь текст строчными: имена людей проверка узнает по заглавной букве, проверить такой текст нельзя."""
    return text is not None and text != "" and text == text.lower()


def tasks(db: Session, client_id) -> list[dict]:
    """Страницы, для которых нужен текст. Чисел поиска, причины и персональных данных здесь нет. Разрешения нет: текст
    страниц не отдаем."""
    site = pe.site_of(db, client_id)
    if site is None or not _allowed(db, site.id, wp := _by_wp(db, site)):
        return []
    rows = db.scalars(select(PageImprove).where(PageImprove.client_id == client_id, PageImprove.status == "asked",
                                                PageImprove.wp == wp)
                      .order_by(PageImprove.asked_at, PageImprove.url))
    keep = brief.client_words(db, client_id)
    # запрошенные до этого правила лежат с полным текстом: отбор и здесь
    return [{"id": str(r.id), "url": r.url, "title": r.before_title, "description": r.before_description,
             "with_description": r.with_description, "text": text} for r in rows
            if not labels.in_url(r.url, keep)
            and (text := no_personal(r.before_title, r.before_description, r.page_text, keep))]


def accept(db: Session, client_id, items: list[dict]) -> Counter:
    """Ответы [{id, title, description, sensitive}]. Чужой, снятый и повторный пропускаются: повторная доставка
    ничего не меняет. sensitive: медицина, право, деньги, безопасность, такой текст без человека не ставим."""
    counts: Counter = Counter()
    for item in items:
        try:
            wanted = uuid.UUID(str(item.get("id")))
        except (ValueError, AttributeError):  # AttributeError: ответ не словарь
            counts["unknown"] += 1
            continue
        row = db.scalar(select(PageImprove).where(PageImprove.id == wanted, PageImprove.client_id == client_id))
        if row is None or not _claim(db, row, "asked"):
            counts["unknown"] += 1
            continue
        if not _allowed(db, row.site_id, row.wp):  # выключили или отключили доступ
            db.rollback()
            counts["auto_not_allowed"] += 1
            continue
        try:
            if item.get("sensitive") is not False:
                raise pe.Refused("sensitive")
            row.title, row.description = check_text(row, item.get("title"), item.get("description"))
            row.status, row.ready_at, row.page_text = "ready", now(), None
            counts["ready"] += 1
        except pe.Refused as e:
            _stop(row, e.code)
            counts[e.code] += 1
        db.commit()
    return counts


# ---------- состояние строки ----------

def _hold_watch(db: Session, client_id) -> None:
    """Строка проверки страниц раньше наших: отключение Google (page_watch_gate.forget) берет их так же. Пока мы ее
    держим, числа не сотрут, а потом сотрут и то, что мы записали."""
    db.execute(select(PageWatch.client_id).where(PageWatch.client_id == client_id).with_for_update(read=True))


def _claim(db: Session, row: PageImprove, *statuses: str) -> bool:
    """Строка под блокировкой и все еще в этом состоянии: пока шла сеть, ее могли снять. Порядок: клиент, сайт
    (_lock), проверка страниц, строка."""
    try:
        client_id = row.client_id
        _lock(db, client_id, row.site_id, row.wp)
        _hold_watch(db, client_id)
        db.refresh(row, with_for_update=True)
        if row.status in statuses:
            return True
    except InvalidRequestError:  # строку удалили вместе со снятым разрешением (drop)
        pass
    db.rollback()
    return False


def _stop(row: PageImprove, reason: str) -> None:
    row.status, row.reason, row.ended_at, row.next_at, row.page_text = "stopped", reason[:40], now(), None, None


def _done(row: PageImprove, result: str | None, reason: str | None) -> None:
    row.status, row.result, row.reason, row.ended_at, row.next_at = "done", result, reason, now(), None


def _journal(db: Session, row: PageImprove, action: str, **detail) -> None:
    db.add(AuditLog(client_id=row.client_id, actor_user_id=None, actor_role="system", action="page_improve." + action,
                    object_id=str(row.id), detail=detail))


def drop(db: Session, client_id, site_id, wp: bool = False) -> None:
    """Разрешение сняли, доступ отключили, подключили другой репозиторий или сменили сайт: незаконченные тексты
    удаляем, после нового разрешения попросим заново. Без commit, под блокировкой сайта (_lock). Правку, которая уже
    на сайте, досмотрим."""
    _hold_watch(db, client_id)
    db.execute(delete(PageImprove).where(PageImprove.site_id == site_id, PageImprove.wp == wp,
                                         PageImprove.status.in_(("asked", "ready"))))


# ---------- числа ----------

def _numbers(db: Session, client_id) -> tuple[PageWatch, dict[str, PageWatchPage]] | None:
    """Показы и клики страниц за последние 28 дней, под _claim. None: чисел нет."""
    watch = db.scalar(select(PageWatch).where(PageWatch.client_id == client_id, PageWatch.enabled)
                      .execution_options(populate_existing=True))
    if watch is None or watch.numbers_from is None:
        return None
    pages = db.scalars(select(PageWatchPage).where(
        PageWatchPage.client_id == client_id, PageWatchPage.impressions.is_not(None))
        .execution_options(populate_existing=True))
    return watch, {page_id(p.url): p for p in pages}


def _measure(pages: dict[str, PageWatchPage], key: str) -> dict | None:
    page = pages.get(key)
    if page is None:
        return None
    host = key.split("/")[0]  # у клиента с блогом на поддомене среди страниц есть его статьи: это другой сайт
    return {"shows": page.impressions, "clicks": page.clicks or 0, "position": page.position,
            "site_shows": sum(p.impressions or 0 for k, p in pages.items()
                              if k != key and k.split("/")[0] == host)}


def weak_pages(db: Session, client_id, site: Site) -> list[str]:
    """Адреса, по которым мало кликают, важные первыми: очередь page_watch без решений человека. Отметки, которые
    оставили наши прошлые правки, не мешают: когда страницу можно менять снова, решает _askable. Старым числам
    не верим."""
    watch = db.get(PageWatch, client_id, populate_existing=True)
    if watch is None or not watch.enabled or watch.numbers_to is None \
            or watch.numbers_to < (now() - NUMBERS_OLD).date():
        return []
    ours = {page_id(u) for u in db.scalars(select(PageImprove.url).where(PageImprove.site_id == site.id, _EDITED))}
    decided = {(t.url, t.kind): t for t in db.scalars(select(PageTask).where(PageTask.client_id == client_id))
               if t.decided_by is not None or page_id(t.url) not in ours}
    return [i["url"] for i in page_watch._undecided(page_watch.queue(db, client_id, site), "title", decided)]


def judge(base: dict, after: dict, peers: tuple[int, int, int, int] | None) -> tuple[str, str | None]:
    """(итог, причина) по числам до и после. peers: клики и показы страниц сравнения до и клики и показы после.

    worse: доля кликов доказанно упала или показов стало вдвое меньше, а у остального сайта нет. Клики выросли или те
    же: не хуже. better: доля кликов доказанно выросла сильнее, чем у страниц сравнения, и кликов стало
    больше. «Доказанно»: интервалы Уилсона не пересекаются. Слабую страницу отбирали по малой доле, и часть роста это
    случай, поэтому без сравнения итог помечен no_control. Место в выдаче поднялось больше чем на 1: рост объясняет
    оно (position)."""
    k0, n0, k1, n1 = base["clicks"], base["shows"], after["clicks"], after["shows"]
    if n0 >= FELL_SHOWS and (k1 < k0 or k1 == 0) and min(base["site_shows"], after["site_shows"]) >= SITE_SHOWS \
            and n1 < n0 * FELL * min(1.0, after["site_shows"] / base["site_shows"]):
        return "worse", "shows_fell"
    if n1 < MIN_SHOWS:
        return "unknown", "few_shows"
    trend = None
    if peers is not None:
        kb, nb, ka, na = peers
        if min(nb, na) >= PEER_SHOWS and min(kb, ka) >= PEER_CLICKS:
            trend = min(2.0, max(0.5, (ka / na) / (kb / nb)))
    low0, high0 = wilson(k0, n0, LEVEL)
    low1, high1 = wilson(k1, n1, LEVEL)
    if k1 < k0 and high1 < low0 * min(1.0, trend or 1.0):
        return "worse", "ctr_fell"
    if k1 > k0 and low1 > high0 * max(1.0, trend or 1.0):
        if None in (base["position"], after["position"]) or base["position"] - after["position"] > 1.0:
            return "same", "position"
        return "better", None if trend is not None else "no_control"
    return "same", None


# ---------- шаги обхода ----------

def _rows(db: Session, site_id, *statuses: str) -> list[PageImprove]:
    return list(db.scalars(select(PageImprove).where(PageImprove.site_id == site_id, PageImprove.status.in_(statuses))
                           .order_by(PageImprove.asked_at, PageImprove.url)
                           .execution_options(populate_existing=True)))


def _due(row: PageImprove) -> bool:
    return row.next_at is None or row.next_at <= now()


def _touched(db: Session, site_id, since) -> set[str]:
    """Страницы, которые меняли после since или меняют сейчас, вместе с теми, на которые поставили ссылку."""
    out = improve_wp.touched(db, site_id, since)
    for url, links in db.execute(select(PageEdit.url, PageEdit.links).where(
            PageEdit.site_id == site_id, or_(PageEdit.merged_at > since, PageEdit.status.in_(pe.ACTIVE)))):
        out |= {page_id(url), *(page_id(link["url"]) for link in links or ())}
    return out


def _repo_progress(db: Session, row: PageImprove) -> tuple[str, str | None, Any]:
    """Что с правкой в репозитории: ответы как у improve_wp.progress. closing: ждать перестали, а запрос открыт."""
    edit = db.get(PageEdit, row.edit_id, populate_existing=True) if row.edit_id else None
    if edit is None:
        return "failed", "gone", None
    if edit.status in ("opening", "open") and edit.error != "pr_old" \
            or edit.status == "merged" and edit.next_at is not None:
        return "wait", None, None
    if edit.status == "verified":
        return "live", None, edit.verified_at
    return "closing" if edit.status in pe.MOVING else "failed", edit.error or edit.status, None


def _reopen(db: Session, row: PageImprove) -> None:
    """Правки не будет: страница снова в очереди «Переписать заголовок»."""
    db.execute(delete(PageTask).where(
        PageTask.client_id == row.client_id, PageTask.url.in_(pe._spellings(row.url)),
        PageTask.kind == "title", PageTask.status == "in_work", PageTask.decided_by.is_(None)))


def _follow(db: Session, site_id, wp: improve_wp.Deps) -> None:
    """Правка, которую мы отправили: дошла до страницы или сорвалась."""
    # согласие и отправка идут сразу за предложением; ничье предложение осталось от прерванного обхода
    lost = set(db.scalars(select(PageEdit.id).where(PageEdit.site_id == site_id, PageEdit.auto,
                                                    PageEdit.status.in_(("proposed", "expired")))))
    lost_wp = improve_wp.lost(db, site_id)
    for row in _rows(db, site_id, "applying"):
        edit_id = _moved(row)
        state, reason, at = improve_wp.progress(db, row, _due(row), wp) if row.wp else _repo_progress(db, row)
        if edit_id in lost:
            state = "lost"
        if state == "wait" or not _claim(db, row, "applying"):
            continue
        if state == "again":
            row.next_at = now() + RETRY
        elif state == "lost":
            row.status, row.base, row.next_at = "ready", None, None
            _tie(row, None)
        elif state == "live":
            row.status, row.applied_at, row.reason, row.next_at = "watching", at or now(), None, None
            if row.wp:
                improve_wp.task_done(db, row.client_id, row.url)
            _journal(db, row, "applied")
        elif state == "hidden":  # записали, а посетителю сайт показывает прежнее: в поиск правка не попадет
            row.status, row.reason, row.ended_at, row.next_at = "returning", reason, now(), None
            _reopen(db, row)
            _journal(db, row, "stopped", reason=reason)
        else:
            _stop(row, reason or state)
            if state == "failed":
                _reopen(db, row)
            _journal(db, row, "stopped", reason=row.reason)
        db.commit()
    for edit_id in lost_wp:
        client_id = db.scalar(select(SiteEdit.client_id).where(SiteEdit.id == edit_id))
        improve_wp.withdraw(db, client_id, edit_id)
    for edit_id in lost:
        _withdraw(db, edit_id)
    # ждать перестали, а правка все-таки вышла: ее тоже надо сравнить и при нужде вернуть
    for row in db.scalars(select(PageImprove).join(PageEdit, PageEdit.id == PageImprove.edit_id).where(
            PageImprove.site_id == site_id, PageImprove.status == "stopped", PageImprove.reason.in_(LATE),
            PageImprove.ended_at > now() - AGAIN_EDITED, PageEdit.status == "verified")).all():
        if _claim(db, row, "stopped"):
            verified, merged, approved = db.execute(select(
                PageEdit.verified_at, PageEdit.merged_at, PageEdit.approved_at).where(PageEdit.id == row.edit_id)).one()
            row.applied_at = verified or now()
            if merged is None or approved is None or merged - approved > RECENT:
                _done(row, "unknown", "late")  # числа «до» собраны за месяц с лишним до правки
            else:
                row.status, row.reason, row.ended_at = "watching", None, None
            _journal(db, row, "applied")
            db.commit()


def _withdraw(db: Session, edit_id) -> None:
    client_id = db.scalar(select(PageEdit.client_id).where(PageEdit.id == edit_id, PageEdit.status == "proposed"))
    if client_id is None:
        return db.rollback()
    try:
        pe.reject(db, client_id=client_id, user_id=None, edit_id=edit_id)
    except pe.Refused:
        db.rollback()


def _after(got: tuple[PageWatch, dict[str, PageWatchPage]] | None, url: str, applied) -> dict | None:
    """Числа страницы за окно, которое началось после правки (got из _numbers). None: еще не собраны или их нет."""
    if got is None or got[0].numbers_from is None \
            or got[0].numbers_from < applied.date() + timedelta(days=SETTLE_DAYS):
        return None
    return _measure(got[1], page_id(url))


def _evaluate(db: Session, client_id, site_id, wp: improve_wp.Deps) -> None:
    """Прошло пять недель: сравнить числа."""
    for row in _rows(db, site_id, "watching"):
        seen = None  # запись клиент правит и мимо нас: перед сравнением смотрим, наш ли на ней заголовок
        if row.wp and _due(row) and _allowed(db, site_id, True) \
                and _after(_numbers(db, client_id), row.url, row.applied_at or row.asked_at) is not None:
            seen = improve_wp.standing(db, row, wp)
        if not _claim(db, row, "watching"):
            continue
        edited = SiteEdit if row.wp else PageEdit
        status = db.scalar(select(edited.status).where(edited.id == _moved(row)))
        applied = row.applied_at or row.asked_at
        # человек возвращает прежнее, или чем это кончилось, неясно: ответит его «Проверить»
        if row.wp and (status in se.ACTIVE_STATES or status == "unknown" and now() - applied <= NUMBERS_TTL):
            db.rollback()
            continue
        if row.wp and status == "verified" and improve_wp.replaced(db, row):
            status = "replaced"
        if status not in ("merged", "verified"):  # вернул человек, заменила другая правка
            _done(row, None, status or "gone")
            db.commit()
            continue
        if not _allowed(db, site_id, row.wp):  # на сравнение нужно то же разрешение: ждем его, пока числа еще сравнимы
            if now() - applied > NUMBERS_TTL:
                _done(row, "unknown", "no_permission")
            db.commit()
            continue
        got = _numbers(db, client_id)
        after = _after(got, row.url, applied)
        since = got[0].numbers_from if got is not None else None
        if row.base is None:  # Google отключали: итога нет, как и у стертых (page_watch_gate.forget)
            _done(row, None, "numbers_erased")
        elif after is None and now() - applied > NUMBERS_TTL:
            _done(row, "unknown", "no_numbers")
        elif row.wp and after is not None and seen != "ours":
            if seen == "site_changed" or seen == "replaced" and row.reason == "replaced":
                _done(row, None, seen)
            elif seen == "replaced":  # бывает разовый 404 или заглушка защиты сайта: верим второму чтению через час
                row.reason, row.next_at = seen, now() + RETRY
            elif now() - applied > NUMBERS_TTL:
                _done(row, "unknown", "unknown")  # числа есть, а какой в записи заголовок, сайт так и не показал
            elif seen == "again":
                row.next_at = now() + RETRY
        elif after is not None and got is not None and since is not None:
            peers = _peers_now(db, row, got[1], applied)
            row.after = {**after, "peers": len(peers), "from": since.isoformat(),
                         "to": got[0].numbers_to.isoformat() if got[0].numbers_to else None}
            row.result, row.reason = judge(row.base, after, (
                sum(p[1] for p in peers), sum(p[2] for p in peers), sum(p[3] for p in peers), sum(p[4] for p in peers))
                if peers else None)
            if row.result == "worse":
                row.status, row.ended_at = "returning", now()
            else:
                _done(row, row.result, row.reason)
            _journal(db, row, "judged")
        db.commit()


def _peers_now(db: Session, row: PageImprove, pages: dict, applied) -> list[tuple[str, int, int, int, int]]:
    """Страницы сравнения, которые за это время не меняли: (ключ, клики и показы до, клики и показы после)."""
    touched = _touched(db, row.site_id, applied - RECENT)
    return [(key, clicks, shows, pages[key].clicks or 0, pages[key].impressions or 0)
            for key, clicks, shows in (row.base or {}).get("peers") or () if key in pages and key not in touched]


def _return_wp(db: Session, row: PageImprove, wp: improve_wp.Deps) -> None:
    state = improve_wp.give_back(db, row, _due(row), wp)
    if state == "wait" or not _claim(db, row, "returning"):
        return
    if state == "again":
        row.next_at = now() + RETRY
    else:
        _done(row, row.result, state)
    db.commit()


def _return(db: Session, client_id, site_id, deps, runner, wp: improve_wp.Deps) -> None:
    """Стало хуже: вернуть прежние заголовок и описание."""
    for row in _rows(db, site_id, "returning"):
        if row.wp:
            _return_wp(db, row, wp)
            continue
        back = db.get(PageEdit, row.back_id, populate_existing=True) if row.back_id else None
        if back is None and _due(row):
            code, back_id = None, None
            edit_id = row.edit_id
            db.rollback()
            try:
                back_id = pe.start_rollback(db, client_id=client_id, user_id=None, edit_id=edit_id, deps=deps,
                                            runner=runner, auto=True).id
            except pe.Refused as e:
                db.rollback()
                code = e.code
                if _temporary(e) and row.ended_at and now() - row.ended_at < RETURN_TTL:
                    code = "retry"
            if back_id is None:  # возврат мог начаться в прерванном обходе или рукой человека
                back_id = db.scalar(select(PageEdit.id).where(
                    PageEdit.rollback_of == edit_id, PageEdit.status.not_in(("failed", "stale", "closed")))
                    .order_by(PageEdit.created_at.desc()).limit(1))
            if not _claim(db, row, "returning"):
                continue
            if back_id is not None:
                # в журнал возврат пишет page_edit; вывод по числам туда не идет
                row.back_id, row.next_at = back_id, None
            elif code == "retry":
                row.next_at = now() + RETRY
            else:
                _done(row, row.result, "not_returned")
            db.commit()
        elif back is not None:
            status = back.status
            moving = status in pe.MOVING and not (back.error in ("pr_old", "not_live") and back.next_at is None)
            if moving or not _claim(db, row, "returning"):
                continue
            _done(row, row.result, "returned" if status == "verified" else "not_returned")
            db.commit()


def _repo_busy(db: Session, site_id) -> bool:
    try:
        pe._require_slot(db, site_id)
    except pe.Refused:
        return True
    if pe._used_today(db, site_id) >= pe.MAX_PER_DAY:
        return True
    day = db.scalar(select(func.count()).select_from(PageEdit).where(
        PageEdit.site_id == site_id, PageEdit.auto, PageEdit.kind == "edit",
        PageEdit.approved_at > now() - timedelta(days=1)))
    return (day or 0) >= PER_DAY


def _paused(db: Session, site_id, by_wp: bool) -> bool:
    """Сейчас не ставим ничего: правка в пути, исчерпаны сутки или прошлые правки кончились плохо."""
    if _rows(db, site_id, "applying", "returning"):
        return True
    if improve_wp.busy(db, site_id, PER_DAY) if by_wp else _repo_busy(db, site_id):
        return True
    ended = db.execute(select(PageImprove.status, PageImprove.result, PageImprove.ended_at, PageImprove.reason).where(
        PageImprove.site_id == site_id, _EDITED, PageImprove.ended_at.is_not(None))
        .order_by(PageImprove.ended_at.desc()).limit(20)).all()
    # возврат без итога: сайт так и не показал новый заголовок (improve_wp.progress, hidden)
    if any((status == "stopped" or result is None and reason in ("returned", "not_returned"))
           and at is not None and at > now() - PAUSE_FAILED for status, result, at, reason in ended):
        return True
    known = [(result, at) for _, result, at, _ in ended if result in ("better", "worse", "same")][:2]
    return len(known) == 2 and all(r == "worse" for r, _ in known) \
        and known[0][1] is not None and known[0][1] > now() - PAUSE_WORSE


def _off_limits(db: Session, client_id, site_id) -> set[str]:
    """Страницы, которые сейчас не трогаем и не берем в сравнение."""
    trial = page_trials.running(db, client_id)
    return (_touched(db, site_id, now() - RECENT) | page_merge.leaving(db, site_id)
            | {page_id(p["url"]) for p in (trial.pages if trial is not None else ())})


def _apply(db: Session, client_id, site: Site, weak: list[str], deps, runner, wp: improve_wp.Deps) -> bool:
    """Поставить один готовый текст на самую показываемую слабую страницу. True: правка ушла."""
    site_id, by_wp = site.id, _by_wp(db, site)
    ready = {page_id(r.url): r for r in _rows(db, site_id, "ready") if _due(r)}
    closed = _off_limits(db, client_id, site_id)
    keys = [page_id(u) for u in weak]

    def withdraw(edit_id) -> None:
        improve_wp.withdraw(db, client_id, edit_id) if by_wp else _withdraw(db, edit_id)

    for key in [k for k in keys if k in ready and k not in closed][:READS]:
        row = ready[key]
        row_id, url, title, description, sha = row.id, row.url, row.title, row.description, row.file_sha
        db.rollback()
        try:
            if by_wp:
                edit_id, preview = improve_wp.propose(db, client_id, row, wp)
            else:
                edit = pe.propose(db, client_id=client_id, user_id=None, url=url, title=title,
                                  description=description, file_sha=sha, deps=deps, auto=True)
                edit_id, preview = edit.id, edit.preview_sha
        except pe.Refused as e:
            db.rollback()
            if _claim(db, row, "ready"):
                if _temporary(e):
                    row.next_at = now() + RETRY
                    if e.code in improve_wp.SITE_CODES:  # не читать сайт каждый обход ради следующей записи
                        db.execute(update(PageImprove).where(PageImprove.site_id == site_id, PageImprove.wp,
                                                             PageImprove.status == "ready").values(next_at=row.next_at))
                else:
                    _stop(row, e.code)
                db.commit()
            if e.code in _WAIT or e.status == 429:
                return False  # дело не в странице: остальным ответят так же
            continue
        if not _claim(db, row, "ready"):
            withdraw(edit_id)
            continue
        got = _numbers(db, client_id)
        base = _measure(got[1], key) if got is not None else None
        if got is None or base is None:  # Google отключили, пока читали страницу
            db.rollback()
            withdraw(edit_id)
            return False
        peers = [(k, got[1][k].clicks or 0, got[1][k].impressions or 0) for k in keys
                 if k != key and k in got[1] and k not in closed][:PEERS]
        row.status, row.reason, row.next_at = "applying", None, None
        _tie(row, edit_id)
        row.base = {**base, "peers": peers, "from": got[0].numbers_from.isoformat() if got[0].numbers_from else None,
                    "to": got[0].numbers_to.isoformat() if got[0].numbers_to else None}
        db.commit()
        try:
            if by_wp:
                improve_wp.approve(db, client_id, edit_id, preview, url, wp)
            else:
                pe.approve(db, client_id=client_id, user_id=None, edit_id=edit_id, sha=preview, deps=deps,
                           runner=runner, auto=True)
        except pe.Refused:  # заняты места или исчерпаны сутки: правка вернется в готовые (_follow)
            db.rollback()
            withdraw(edit_id)
            db.execute(update(PageImprove).where(PageImprove.id == row_id, PageImprove.status == "applying")
                       .values(status="ready", edit_id=None, site_edit_id=None, base=None, next_at=now() + RETRY))
            db.commit()
            return False
        return True
    return False


def _askable(rows: list[PageImprove], merged: set, returned: set) -> dict[str, bool]:
    """{страница: можно ли просить для нее текст}. Страницы без истории в ответе нет: можно. merged: правки, которые
    вышли на сайт; returned: те, что потом вернули, хотя бы и человек после нашего итога."""
    out: dict[str, bool] = {}
    never = {page_id(r.url) for r in rows if _moved(r) in returned}
    for r in sorted(rows, key=lambda r: r.asked_at):
        wait = AGAIN_EDITED if _moved(r) in merged or r.reason in improve_wp.NOT_POSTS \
            else AGAIN_SITE if r.reason in improve_wp.SITE_CODES else AGAIN
        out[page_id(r.url)] = (r.status not in ACTIVE and r.reason not in NEVER and page_id(r.url) not in never
                               and r.result != "worse"
                               and r.ended_at is not None and r.ended_at < now() - wait)
    return out


def _reached(db: Session, site_id) -> tuple[set, set]:
    """Наши правки, которые вышли на сайт, и те из них, что потом вернули."""
    edits = db.execute(select(PageEdit.id, PageEdit.status).where(
        PageEdit.site_id == site_id, PageEdit.auto, PageEdit.kind == "edit", PageEdit.merged_at.is_not(None))).all()
    on_wp = improve_wp.edited(db, site_id)
    return ({e.id for e in edits} | {i for i, _ in on_wp},
            {e.id for e in edits if e.status == "rolled_back"} | {i for i, back in on_wp if back})


def _queue_to_ask(db: Session, client_id, site: Site, fits: Callable[[str], bool],
                  rows: list[PageImprove]) -> list[str]:
    """Страницы раздела статей, для которых нет текста. Порядок виден по самому сайту и от чисел поиска не зависит:
    сначала слишком длинные и короткие заголовки, дальше вразбивку."""
    can = _askable(rows, *_reached(db, site.id))
    lengths = {page_id(u): len(t or "") for u, t in db.execute(select(SiteIndexPage.url, SiteIndexPage.title).where(
        SiteIndexPage.client_id == client_id, SiteIndexPage.kind == "page", ~SiteIndexPage.noindex))}
    closed = _off_limits(db, client_id, site.id)
    urls = [u for u in db.scalars(select(PageWatchPage.url).where(PageWatchPage.client_id == client_id))
            if len(u) <= 500 and fits(u) and page_id(u) not in closed and can.get(page_id(u), True)]

    def order(url: str):
        size = lengths.get(page_id(url), 40)
        return 25 <= size <= improve_text.TITLE_LEN[1], hashlib.sha256(("%s %s" % (site.id, url)).encode()).hexdigest()

    return sorted(urls, key=order)


def _fits(db: Session, client_id, site: Site, by_wp: bool) -> Callable[[str], bool]:
    """Проверка адреса: та ли это страница, которую мы умеем править. Refused: доступа к сайту нет."""
    if by_wp:
        return lambda url: improve_wp.fits(site, url)
    fmt = pe._access(db, client_id)[1]
    return lambda url: pe.in_format(fmt, url)


def _ask(db: Session, client_id, site: Site, weak: list[str], deps, wp: improve_wp.Deps) -> int:
    """Запросить тексты впрок, пока есть слабая страница, которой нечего поставить."""
    site_id, by_wp = site.id, _by_wp(db, site)
    rows = list(db.scalars(select(PageImprove).where(PageImprove.site_id == site_id)))
    if any(r.reason in (NOT_READY, *improve_wp.SITE_CODES) and r.asked_at > now() - RETRY for r in rows):
        return 0  # сайт только что не ответил: не перебираем остальные страницы
    room = min(READS, ASK_OPEN - sum(r.status == "asked" for r in rows),
               ASK_PER_DAY - sum(r.asked_at > now() - timedelta(days=1) for r in rows))
    if room <= 0:
        return 0
    # прежние заголовки, которые мы уже меняли: стоит снова такой, значит, его вернул человек мимо нас
    reached, _ = _reached(db, site_id)
    was = {(page_id(r.url), r.before_title) for r in rows if _moved(r) in reached}
    try:
        waiting = _queue_to_ask(db, client_id, site, _fits(db, client_id, site, by_wp), rows)
    except pe.Refused:
        return 0
    if not {page_id(u) for u in weak} & {page_id(u) for u in waiting}:
        return 0
    asked, keep = 0, brief.client_words(db, client_id)
    for url in waiting[:room]:
        db.rollback()
        row = PageImprove(id=uuid.uuid4(), client_id=client_id, site_id=site_id, url=url, status="asked", file_sha="",
                          before_title="", with_description=False, wp=by_wp)
        try:
            got = improve_wp.read(db, client_id, url, wp) if by_wp else \
                pe.read_page(db, client_id=client_id, url=url, deps=deps, auto=True)
            row.file_sha, row.before_title, row.before_description = got["file_sha"], got["title"], got["description"]
            row.with_description = got["description_editable"]
            text = no_personal(got["title"], got["description"], got["text"].replace("\0", ""), keep)  # NUL базе нельзя
            row.page_text = (text or "")[:TEXT_MAX]
            if (page_id(url), row.before_title) in was:
                _stop(row, "rolled_back")
            elif text is None or labels.in_url(url, keep):
                _stop(row, "personal")
            elif len(row.page_text) < TEXT_MIN or _no_capitals(row.page_text):  # иначе _expire удалял бы ее по кругу
                _stop(row, "short_text")
        except pe.Refused as e:
            db.rollback()
            if _temporary(e) and e.code not in (NOT_READY, *improve_wp.SITE_CODES):
                break
            # такой файл мы не правим или страница не открылась: запомним, чтобы не читать ее каждый обход
            _stop(row, e.code)
        try:
            _lock(db, client_id, site_id, by_wp)
            if not _allowed(db, site_id, by_wp):
                break  # разрешение сняли, пока читали
            db.add(row)
            db.commit()
        except IntegrityError:
            db.rollback()
            continue
        asked += row.status == "asked"
        if row.reason in (NOT_READY, *improve_wp.SITE_CODES):
            break
    db.rollback()
    return asked


def _expire(db: Session, site_id) -> None:
    db.execute(update(PageImprove).where(PageImprove.site_id == site_id, PageImprove.status == "asked",
                                         PageImprove.asked_at < now() - ASK_TTL)
               .values(status="stopped", reason="no_text", ended_at=now(), page_text=None))
    # до решения 1625 текст страницы брали одной строкой строчными буквами: просим заново
    old = [r.id for r in _rows(db, site_id, "asked") if _no_capitals(r.page_text)]
    db.execute(delete(PageImprove).where(PageImprove.id.in_(old), PageImprove.status == "asked"))
    db.commit()


def one_site(db: Session, client_id, deps=None, runner=None, wp: improve_wp.Deps | None = None) -> None:
    """Один обход сайта. Начатое доводим и без разрешения, новое только с ним."""
    deps, runner, wp = deps or pe.get_deps(), runner or pe.get_runner(), wp or improve_wp.Deps()
    site = pe.site_of(db, client_id)
    if site is None:
        return
    site_id = site.id
    _expire(db, site_id)
    improve_wp.tidy(db, client_id, site_id)
    _follow(db, site_id, wp)
    _evaluate(db, client_id, site_id, wp)
    _return(db, client_id, site_id, deps, runner, wp)
    db.expire_all()
    site = pe.site_of(db, client_id)
    if site is None:
        return db.rollback()
    by_wp = _by_wp(db, site)
    if db.scalar(select(PageImprove.id).where(PageImprove.site_id == site_id, PageImprove.wp != by_wp,
                                              PageImprove.status.in_(("asked", "ready"))).limit(1)):
        _lock(db, client_id, site_id, not by_wp)
        drop(db, client_id, site_id, wp=not by_wp)  # сайт правим теперь другим путем: тексты просим заново
        db.commit()
    try:
        if by_wp:
            improve_wp.require_on(db, client_id)
        else:
            pe._require_on(db, client_id, auto=True)
    except pe.Refused:
        return db.rollback()
    site = pe.site_of(db, client_id)
    weak = weak_pages(db, client_id, site) if site is not None else []
    if site is None or not weak:
        return db.rollback()
    if not _paused(db, site_id, by_wp):
        _apply(db, client_id, site, weak, deps, runner, wp)
    db.expire_all()
    site = pe.site_of(db, client_id)
    if site is not None:
        _ask(db, client_id, site, weak, deps, wp)


def _clients(db: Session) -> list:
    allowed = select(RepoAccess.client_id)  # можно ли править, решает one_site: это включает само подключение
    begun = select(PageImprove.client_id).where(PageImprove.status.in_(ACTIVE))
    lifted = select(PageLift.client_id).where(PageLift.result.is_(None))  # ссылка ждет итога, хоть доступ и сняли
    return sorted(set().union(*(db.scalars(q) for q in (allowed, lifted, improve_wp.clients(), begun))), key=str)


def sweep_once(deps=None, runner=None, wp: improve_wp.Deps | None = None) -> int:
    from echo_api import page_lift  # page_lift -> page_improve: импорт на месте

    deps = deps or pe.get_deps()
    factory = deps.factory()
    with run_lock(factory, LOCK_KEY) as mine:
        if not mine:
            return 0
        with factory() as db:
            ids = _clients(db)
        failed, last = 0, ""
        for client_id in ids:
            try:
                with factory() as db:
                    one_site(db, client_id, deps, runner, wp)
                with factory() as db:
                    page_lift.step(db, client_id)
            except Exception:  # noqa: BLE001 - сбой одного проекта не останавливает остальных
                failed, last = failed + 1, type(sys.exc_info()[1]).__name__
                log.warning("улучшение страниц: обход проекта не выполнен (%s)", last)
    if failed and failed == len(ids):
        raise job_health.AllFailed(last)
    return len(ids)


def _sweep_loop(interval: int, first: int) -> None:
    time.sleep(first)
    while True:
        try:
            job_health.sweep("page_improve", sweep_once)
        except Exception:  # noqa: BLE001 - база недоступна: следующий обход
            log.warning("улучшение страниц: обход не выполнен (%s)", type(sys.exc_info()[1]).__name__)
        time.sleep(interval)


_sweeper_lock = threading.Lock()
_sweeper: threading.Thread | None = None


def sweep_enabled() -> bool:
    return os.getenv("ECHO_PAGE_IMPROVE", "on").strip().lower() != "off" and pe.sweep_enabled()


def start_sweeper(interval: int = SWEEP_INTERVAL, first: int = SWEEP_FIRST) -> bool:
    """Поток обхода в процессе API. Выключатели: ECHO_PAGE_IMPROVE=off только здесь, ECHO_PAGE_EDIT_SWEEP=off вместе с
    «Правкой страниц»: без нее правка не дойдет до сайта."""
    global _sweeper
    on = sweep_enabled()
    job_health.watch("page_improve", on)
    if not on:
        return False
    with _sweeper_lock:
        if _sweeper is not None and _sweeper.is_alive():
            return False
        _sweeper = threading.Thread(target=_sweep_loop, args=(interval, first), name="page-improve-sweep", daemon=True)
        _sweeper.start()
    return True


# ---------- кабинет ----------

def _shown_numbers(raw: dict | None) -> dict | None:
    return None if raw is None else {k: raw.get(k) for k in ("shows", "clicks", "position", "from", "to")}


def view(db: Session, client_id) -> dict:
    """GET /api/site/page-improve: что Echo AI изменил сам и что это дало."""
    site = pe.site_of(db, client_id)
    out: dict[str, Any] = {"enabled": False, "running": sweep_enabled(),
                           "numbers": False, "preparing": 0, "personal": 0, "wordpress": False,
                           "counts": dict.fromkeys(("total", "better", "returned", "waiting"), 0), "items": []}
    if site is None:
        return out
    out["wordpress"] = _by_wp(db, site)
    out["enabled"] = _allowed(db, site.id, out["wordpress"])
    out["numbers"] = bool(db.scalar(select(PageWatch.enabled).where(PageWatch.client_id == client_id)))
    mine = and_(PageImprove.client_id == client_id, PageImprove.site_id == site.id)
    out["preparing"] = db.scalar(select(func.count()).select_from(PageImprove).where(
        mine, PageImprove.status.in_(("asked", "ready")))) or 0
    out["personal"] = db.scalar(select(func.count(PageImprove.url.distinct())).where(
        mine, PageImprove.status == "stopped", PageImprove.reason == "personal")) or 0
    # экран показывает последние LIST_LIMIT страниц, а считает все
    back = or_(func.coalesce(PageEdit.status, SiteEdit.status) == "rolled_back", PageImprove.status == "returning")

    def with_edit(query):
        return query.outerjoin(PageEdit, PageEdit.id == PageImprove.edit_id).outerjoin(
            SiteEdit, SiteEdit.id == PageImprove.site_edit_id).where(mine, _EDITED)

    live = with_edit(select(func.count()).select_from(PageImprove)).where(
        PageImprove.status.not_in(("applying", "stopped")))
    out["counts"] = {"total": db.scalar(live) or 0, "returned": db.scalar(live.where(back)) or 0,
                     "better": db.scalar(live.where(~back, PageImprove.result == "better")) or 0,
                     "waiting": db.scalar(live.where(~back, PageImprove.status == "watching")) or 0}
    rows = db.execute(with_edit(select(PageImprove, PageEdit, SiteEdit)).order_by(
        func.coalesce(PageImprove.applied_at, PageEdit.approved_at, SiteEdit.approved_at).desc().nulls_last(),
        PageImprove.url).limit(LIST_LIMIT)).all()
    for row, edit, post in rows:
        due = row.applied_at + timedelta(days=SETTLE_DAYS + page_watch.PERIOD_DAYS + page_watch.LAG_DAYS) \
            if out["enabled"] and out["running"] and row.applied_at and row.status == "watching" else None
        changed = {"edit_id": str(edit.id), "url": edit.url, "returned": edit.status == "rolled_back",
                   "before_title": edit.before_title, "after_title": edit.after_title,
                   "before_description": edit.before_description, "after_description": edit.after_description} \
            if edit is not None else {
                "edit_id": str(post.id), "url": post.post_url, "returned": post.status == "rolled_back",
                "before_title": html.unescape(post.before_value), "after_title": post.after_value,
                "before_description": None, "after_description": None}
        out["items"].append({
            "id": str(row.id), "status": row.status, "wordpress": row.wp, **changed,
            "applied_at": pe._iso(row.applied_at), "ended_at": pe._iso(row.ended_at), "due_at": pe._iso(due),
            "result": row.result, "reason": row.reason,
            "before": _shown_numbers(row.base), "after": _shown_numbers(row.after)})
    return out
