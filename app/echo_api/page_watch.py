"""Проверка страниц сайта в поиске (решение 1344, B5.19): `python -m echo_api.page_watch`.

Включена у всех, кто подключил Google и выбрал сайт Search Console: проход сам включает ее (turn_on), пока человек не
выключил. Что делает раз в сутки для проекта с включенной проверкой (page_watch.enabled):
1. читает карту сайта (webmaster_sitemap.read: только сайт клиента, индекс карт до 10 вложенных); последние статьи
   блога на поддомене добавляет из своей базы (page_watch_recent.blog_urls), карта сайта для них не нужна;
2. спрашивает у Google состояние каждого адреса карты (URL Inspection, GoogleApi.gsc_inspect, только чтение): сначала
   ни разу не проверенные, дальше давно не проверенные; не больше DAILY_LIMIT адресов за проход (квота Google 2000 в
   сутки на сайт), пачками по BATCH в WORKERS потоков, пока есть время клиента;
3. читает показы, клики и позицию всех страниц за 28 дней и за прежние 28 (GoogleApi.gsc_all_pages);
4. считает долю адресов карты в индексе и пишет итог дня, итог запрета новых статей (page_watch_gate) и причины, по
   которым страниц нет в поиске (search_problems).
Состояние в поиске Яндекса пишет сборщик Вебмастера (record_yandex) по полной выборке адресов.

Очередь страниц считается при чтении (queue) из этих данных, строка попадает в один вид работы:
- fix: адрес стоит в карте, но закрыт (noindex, редирект, 404, ошибка доступа) или Google выбрал главным другой адрес;
- title: Google показывает страницу на первой странице выдачи, а кликают мало (TITLE_*);
- merge и rework: слабая страница, то есть Яндекс исключил ее алгоритмом качества (LOW_QUALITY) или Google обошел и не
  взял. Есть похожая по заголовку страница, которая не слабая: предложение слить с ней, иначе переделать. Слияние
  предлагаем, только если точно известно, что из поиска на страницу не приходят: ноль визитов и ноль кликов;
- links: Google адреса не знает или нашел и не обошел. О качестве текста это ничего не говорит: нужны внутренние ссылки.
Главную страницу (/) очередь не предлагает никогда. Сайт этот модуль не меняет: решение и правку делает человек, здесь
хранится только отметка о решении с визитами из поиска по Метрике на его дату, чтобы сравнить результат.

Правила: нет данных это «нет данных», а не ноль; прерванный проход помечается неполным (partial), прежние состояния
остаются со своей датой; значения и адреса в журнал службы не пишутся (решение 110); запись только под guard
(google_metrics): отключенный Google или другой сайт Search Console записи не получает.
"""
import logging
import math
import re
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import NamedTuple
from urllib.parse import urlsplit

from sqlalchemy import case, delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api import connections as conns
from echo_api import google_api as ga
from echo_api import (
    google_metrics,
    learning_cycle,
    page_trials,
    page_watch_recent,
    search_problems,
    service_hold,
    site_pages,
)
from echo_api import google_oauth as go
from echo_api import site_health as sh
from echo_api import webmaster_sitemap as sm
from echo_api import yandex_oauth as y
from echo_api.article_opportunities import wilson
from echo_api.collect_budget import CLIENT_LIMIT, SITEMAP_LIMIT, Budget, ClientTimeout
from echo_api.collect_run import each_client, run_lock
from echo_api.models import (
    AuditLog,
    Client,
    Connection,
    PageTask,
    PageWatch,
    PageWatchDay,
    PageWatchPage,
    Site,
    SiteIndexPage,
    SitePageWindow,
    WmSnapshot,
    now,
)
from echo_api.page_watch_gate import decide_auto, forget, held_by, holds, owner_holds
from echo_api.webmaster import origin_of
from echo_api.webmaster_collect import url_key
from echo_api.yandex_api import host_of

log = logging.getLogger("echo_api.page_watch")

LOCK_KEY = 355_000_355  # pg_advisory_lock: один проход за раз
RUN_DEADLINE = 10 * 60
DAILY_LIMIT = 1800  # адресов за проход: квота URL Inspection 2000 в сутки на сайт, запас на ручные проверки человека
WORKERS, BATCH = 4, 8  # одновременных вопросов к Google и адресов между записями и проверками времени
BREAKER = 10  # подряд неотвеченных адресов: Google не отвечает, проход останавливается
MIN_GAP = timedelta(hours=20)  # проверенный адрес раньше не переспрашиваем (таймер суточный)
FRESH = timedelta(days=7)  # состояние старше в долю не входит
MAX_URL = 1000  # байт в адресе page_watch_page; длиннее считаются в карте, но не проверяются
PERIOD_DAYS = google_metrics.PERIOD_DAYS
LAG_DAYS = google_metrics.LAG_DAYS["google_search"]
HISTORY_DAYS = 90

INDEXED = "indexed"
FIX_BUCKETS = ("noindex", "redirect", "not_found", "blocked", "canonical")
BUCKETS = (INDEXED, "not_crawled", "crawled_not_indexed", *FIX_BUCKETS, "other")
KINDS = ("fix", "title", "merge", "rework", "links")
WEAK_KINDS = ("merge", "rework")  # один вопрос о слабой странице: решение по одному виду закрывает и другой
STATUSES = ("in_work", "done", "dismissed")
TITLE_SHOWS, TITLE_POSITION, TITLE_CTR = 50, 10.0, 0.02  # показов за 28 дней, средняя позиция, доля кликов
# при 50 показах один лишний клик меняет долю на 2%: «кликают мало» говорим, когда и верхняя граница доли ниже порога
TITLE_LEVEL = 0.8  # уровень интервала Уилсона
SIMILAR = 0.6  # доля общих слов заголовков с весом редкости, с которой страницы похожи
ROWS_MAX = 300  # строк одного вида в ответе, общее число видно отдельно
YANDEX_WEAK = "LOW_QUALITY"
SETTINGS = "page_watch.settings"  # запись журнала о настройке человеком
AUTO_ON = "page_watch.auto_on"  # проверку включил суточный проход


class WatchError(ValueError):
    """Неверная просьба кабинета: код для ответа."""

    def __init__(self, code, status=422):
        super().__init__(code)
        self.code, self.status = code, status


# ---------- состояние адреса ----------

def bucket_of(status: dict, url: str) -> str:
    """Ответ URL Inspection в одно из BUCKETS. Google отдает состояние свободным текстом (на английском), поэтому
    разбор по словам; незнакомый текст это other, а не «в индексе»."""
    said = (status.get("coverage") or "").lower()
    chosen = status.get("google_canonical")
    if "noindex" in said:
        return "noindex"
    if "redirect" in said:
        return "redirect"
    if "404" in said or "not found" in said:
        return "not_found"
    if "duplicate" in said or "alternate" in said or (chosen and url_key(chosen) != url_key(url)):
        return "canonical"
    if "discovered" in said or "unknown to google" in said:
        return "not_crawled"
    if "crawled" in said:
        return "crawled_not_indexed"
    if status.get("verdict") == "PASS" or ("indexed" in said and "not indexed" not in said):
        return INDEXED
    if any(word in said for word in ("robots", "403", "401", "4xx", "5xx", "server error", "blocked", "forbidden")):
        return "blocked"
    return "other"


def _in_property(url: str, subject: str) -> bool:
    if subject.startswith("sc-domain:"):
        return True  # сайт карты уже сверен с сайтом клиента, а сайт клиента с ресурсом (gsc_matches)
    return url.startswith(subject)


def _read_sitemap(site: Site, subject: str, fetch, budget: Budget) -> dict:
    """{ключ адреса: адрес} страниц карты сайта клиента, в том числе вне выбранного сайта Search Console: доля
    считается от всей карты. SitemapError, если карту не прочитать."""
    parts = urlsplit(site.url)
    origins = ["%s://%s" % (parts.scheme, parts.netloc)]
    other = origin_of(site.webmaster_host_id) if site.webmaster_host_id else None
    if other and other not in origins and host_of(other) == host_of(site.url):
        origins.append(other)  # например, карта открывается только на имени с www
    error, outside = None, None
    for origin in origins:
        try:
            found = sm.read(origin, fetch, budget)
        except sm.SitemapError as e:
            error = error or e
            continue
        urls = {}
        for url in found.urls:
            if host_of(url) == host_of(origin) and "\x00" not in url:
                urls.setdefault(url_key(url), url)
        if any(_in_property(url, subject) for url in urls.values()):
            return urls
        outside = outside or urls
        error = error or sm.SitemapError("empty")
    if outside:
        return outside  # карта есть, но выбранный сайт Search Console ее адреса не покрывает
    raise error


# ---------- проход одного клиента ----------

class _Google:
    """Токен клиента на время прохода: одно обновление после отказа 401, строка подключения между запросами не
    держится (то же правило, что у google_metrics)."""

    def __init__(self, factory, gateway, conn_id):
        self.factory, self.gateway, self.conn_id = factory, gateway, conn_id
        self.token = self.blob = None
        self.renewed = False

    def _conn(self, db):
        conn = db.get(Connection, self.conn_id, populate_existing=True)
        if conn is None or conn.status != "active":
            raise y.OAuthError("подключение не активно")
        return conn

    def get(self) -> str:
        if self.token is None:
            with self.factory() as db:
                self.token, self.blob = conns.access(db, self._conn(db), self.gateway)
                db.rollback()
        return self.token

    def renew(self) -> None:
        if self.renewed:
            raise ga.ApiError("token_rejected", 401)
        rejected, self.renewed = self.blob, True
        with self.factory() as db:
            self.token, self.blob = conns.refresh(db, self._conn(db), self.gateway,
                                                  lambda c: c.access_token_enc == rejected)
            db.rollback()

    def call(self, method, *args):
        try:
            return method(self.get(), *args)
        except ga.ApiError as e:
            if e.code != "token_rejected":
                raise
            self.renew()
            return method(self.token, *args)


class _Target(NamedTuple):
    """Чей проход: сменился сайт Search Console или адрес сайта клиента, собранное уже не о нем."""
    factory: object
    client_id: object
    subject: str
    site_url: str


class _Gone(Exception):
    """Google отключен, выбран другой сайт или владелец выключил проверку: ничего не пишем."""


def _key_share(db: Session, client_id) -> None:
    db.execute(select(Client.id).where(Client.id == client_id).with_for_update(read=True, key_share=True))


def _write(to: _Target, change):
    """Одна запись под guard: change(db, row) в той же транзакции, где проверены подключение, сайт и согласие.
    Ответ: что вернула change.
    Порядок блокировок: клиент, подключение, page_watch, адреса. Клиента берем заранее и слабо (KEY SHARE, как внешний
    ключ новой строки адреса): PUT /api/site держит его целиком и потом ждет page_watch."""
    with to.factory() as db:
        _key_share(db, to.client_id)
        if not google_metrics.guard(db, to.client_id, "google_search", to.subject):
            raise _Gone()
        row = db.get(PageWatch, to.client_id, populate_existing=True, with_for_update=True)
        site_url = db.scalar(select(Site.url).where(Site.client_id == to.client_id))
        if row is None or not row.enabled or host_of(site_url or "") != host_of(to.site_url):
            db.rollback()
            raise _Gone()
        out = change(db, row)
        db.commit()
        return out


def _sync_pages(db: Session, row: PageWatch, urls: dict | None, subject: str) -> bool:
    """Список адресов: новые добавить, ушедшие удалить. Другой сайт Search Console: начать заново. Кроме карты сайта в
    списке статьи блога на поддомене. urls None: карту не прочитали, ее адреса остаются прежними. Ответ: есть ли о чем
    спрашивать, хотя карты нет (статьи блога)."""
    blog = page_watch_recent.blog_urls(db, row.client_id, subject, now())
    known = urls is not None or bool(blog)
    if known and row.subject != subject:
        forget(db, row.client_id)
        db.refresh(row)
        row.subject = subject
    rows = db.execute(select(PageWatchPage.url).where(PageWatchPage.client_id == row.client_id)).all()
    have = {p.url for p in rows}
    if urls is None:
        keep = {p.url for p in page_watch_recent.own_pages(db, row.client_id, list(rows))}
    else:
        keep = {u for u in urls.values() if len(u.encode()) <= MAX_URL and _in_property(u, subject)}
        row.total = len(urls)
    keep |= {u for u in blog if len(u.encode()) <= MAX_URL}
    gone = have - keep
    if gone:
        db.execute(delete(PageWatchPage).where(PageWatchPage.client_id == row.client_id, PageWatchPage.url.in_(gone)))
    if keep - have:
        db.execute(insert(PageWatchPage), [{"client_id": row.client_id, "url": u} for u in sorted(keep - have)])
    return known


def _inspect(to: _Target, google: _Google, api, budget: Budget, counts: Counter) -> str | None:
    """Спросить Google об адресах. Код причины, по которой проход остановлен раньше конца, или None. Адрес без ответа
    уходит в конец очереди (tried_at): несколько таких адресов не останавливают проверку остальных навсегда."""
    client_id, subject = to.client_id, to.subject
    with to.factory() as db:
        trial = page_trials.running(db, client_id)  # ее страницы первыми: у итога есть срок
        urgent = [p["url"] for p in trial.pages] if trial else []
        first = case((PageWatchPage.url.in_(urgent + page_watch_recent.urls(db, client_id, now())), 0), else_=1)
        todo = list(db.scalars(
            select(PageWatchPage.url).where(
                PageWatchPage.client_id == client_id,
                or_(PageWatchPage.inspected_at.is_(None), PageWatchPage.inspected_at < now() - MIN_GAP))
            .order_by(first, PageWatchPage.tried_at.asc().nulls_first(), PageWatchPage.url).limit(DAILY_LIMIT + 1)))
        db.rollback()
    cut, todo = len(todo) > DAILY_LIMIT, todo[:DAILY_LIMIT]
    streak, silent_total = 0, 0

    def ask(url):
        try:
            return url, api.gsc_inspect(google.token, subject, url), None
        except ga.ApiError as e:
            return url, None, e

    google.get()
    with ThreadPoolExecutor(WORKERS) as pool:
        at = 0
        while at < len(todo):
            if budget.expired():
                return "timeout"
            answers = list(pool.map(ask, todo[at:at + BATCH]))
            if any(e is not None and e.code == "token_rejected" for _, _, e in answers):
                google.renew()  # второй отказ поднимет ApiError: проход остановлен
                answers = [a if a[2] is None or a[2].code != "token_rejected" else ask(a[0]) for a in answers]
            at += BATCH
            rows, silent, stop = [], [], None
            for url, status, error in answers:
                if error is None:
                    streak = 0
                    rows.append((url, bucket_of(status, url), status))
                elif error.status == 400 or error.code == "bad_id":
                    streak = 0  # сам адрес не принят (Google или нашей проверкой): состояние «другое», а не сбой
                    rows.append((url, "other", {}))
                    counts["refused"] += 1
                else:
                    streak += 1
                    counts["failed_" + error.code] += 1
                    if error.rate or error.code in ("rate_limited", "forbidden", "scope_missing", "app_unavailable",
                                                    "token_rejected"):
                        stop = "rate_limited" if error.rate else error.code
                    else:
                        silent.append(url)
            stamp = now()

            def save(db, _row, rows=rows, silent=silent, stamp=stamp):
                for url, bucket, status in rows:
                    db.execute(update(PageWatchPage).where(
                        PageWatchPage.client_id == client_id, PageWatchPage.url == url).values(
                        bucket=bucket, coverage=status.get("coverage"), canonical=status.get("google_canonical"),
                        last_crawl=status.get("last_crawl"), inspected_at=stamp, tried_at=stamp))
                if silent:
                    db.execute(update(PageWatchPage).where(
                        PageWatchPage.client_id == client_id, PageWatchPage.url.in_(silent)).values(tried_at=stamp))

            silent_total += len(silent)
            if rows or silent:
                _write(to, save)
                counts["inspected"] += len(rows)
            if stop is not None or streak >= BREAKER:
                return stop or "unavailable"
    if silent_total:  # очередь прошли, но часть адресов без ответа: это не успешный проход
        return "unanswered" if counts["inspected"] else "unavailable"
    return "daily_limit" if cut else None


def _by_key(rows) -> dict:
    """{ключ адреса: [показы, клики, позиция]}: варианты одного адреса (www, косая черта) складываются, позиция
    взвешена по показам."""
    out = {}
    for url, shows, clicks, position in rows:
        item = out.setdefault(url_key(url), [0, 0, 0.0])
        item[0] += shows
        item[1] += clicks
        item[2] += (position or 0.0) * shows
    return {k: (s, c, round(p / s, 2) if s else None) for k, (s, c, p) in out.items()}


def _numbers(to: _Target, google: _Google, api, today: date, check) -> None:
    client_id, subject = to.client_id, to.subject
    end = today - timedelta(days=LAG_DAYS)
    start = end - timedelta(days=PERIOD_DAYS - 1)
    before = start - timedelta(days=1)
    cur, cur_full = google.call(api.gsc_all_pages, subject, start.isoformat(), end.isoformat(), check)
    old, old_full = google.call(api.gsc_all_pages, subject, (before - timedelta(days=PERIOD_DAYS - 1)).isoformat(),
                                before.isoformat(), check)
    # строк нет совсем: Google еще не считал этот ресурс, а не «ни одного показа» (как no_rows в google_metrics)
    cur_none = (0, 0, None) if cur_full and cur else (None, None, None)
    old_none = (0, 0, None) if old_full and old else (None, None, None)
    cur, old = _by_key(cur), _by_key(old)

    def save(db, row):
        for url in db.scalars(select(PageWatchPage.url).where(PageWatchPage.client_id == client_id)).all():
            key = url_key(url)
            shows, clicks, position = cur.get(key, cur_none)
            old_shows, old_clicks, _ = old.get(key, old_none)
            db.execute(update(PageWatchPage).where(PageWatchPage.client_id == client_id, PageWatchPage.url == url)
                       .values(impressions=shows, clicks=clicks, position=position, prev_impressions=old_shows,
                               prev_clicks=old_clicks))
        row.numbers_from, row.numbers_to, row.numbers_at = start, end, now()

    _write(to, save)


def _evaluate(db: Session, row: PageWatch, at: datetime) -> None:
    """Итог обоих правил запрета. Карту сайта не читали ни разу (total пуст): доли нет, а статьи блога судим."""
    held = holds(row, at)
    if row.total is not None:
        _evaluate_share(db, row, at)
    if page_watch_recent.decide(row, page_watch_recent.look(db, row.client_id, at)):
        _journal(db, row.client_id, None, "system", "page_watch.auto_hold", {"rule": "recent"})
    if held and not holds(row, at):  # запрет держал выпуск до этого итога: сроки ждавших PR идут отсюда
        row.released_at = at


def _evaluate_share(db: Session, row: PageWatch, at: datetime) -> None:
    """Доля адресов карты в индексе Google и итог дня. Непроверенный или давно проверенный адрес «в индексе» не
    считается: запрет открывается только доказанной долей."""
    pages = page_watch_recent.own_pages(db, row.client_id, list(db.scalars(
        select(PageWatchPage).where(PageWatchPage.client_id == row.client_id))))
    fresh = [p for p in pages if p.bucket is not None and p.inspected_at >= at - FRESH]
    row.checked, row.indexed = len(fresh), sum(1 for p in fresh if p.bucket == INDEXED)
    total, need = row.total or 0, row.min_share
    if total and row.indexed * 100 >= need * total:
        state, reason = "open", None
    elif (row.indexed + total - row.checked) * 100 >= need * total:
        state, reason = "closed", "unchecked"
    else:
        state, reason = "closed", "low"
    row.gate_state, row.gate_reason, row.gate_at = state, reason, at
    buckets = Counter(p.bucket for p in fresh)
    if decide_auto(row, buckets):
        _journal(db, row.client_id, None, "system", "page_watch.auto_hold", {"min_share": need})
    if not fresh:  # Google ничего не ответил: дня в истории нет, а не «0 в индексе»
        return
    seen = [p for p in pages if p.yandex_in_search is not None and p.yandex_at >= at - FRESH]
    values = {"total": total, "checked": row.checked, "indexed": row.indexed,
              "yandex_in_search": sum(1 for p in seen if p.yandex_in_search) if seen else None,
              "buckets": dict(buckets)}
    db.execute(insert(PageWatchDay).values(client_id=row.client_id, day=at.date(), **values).on_conflict_do_update(
        index_elements=[PageWatchDay.client_id, PageWatchDay.day], set_=values))


def collect_one(factory, client_id, gateway, api, fetch=None, today: date | None = None,
                budget: Budget | None = None) -> Counter:
    """Один проект. Счетчики исходов без данных клиента."""
    counts = Counter()
    budget = budget or Budget(CLIENT_LIMIT)
    if service_hold.held_in(factory, client_id, service_hold.FULL):
        counts["service_hold"] += 1
        return counts
    with factory() as db:
        site = db.scalar(select(Site).where(Site.client_id == client_id))
        conn = conns.get(db, client_id, provider=conns.GOOGLE)
        ready = sh.gsc_closed(site, conn) is None
        db.expunge_all()
        db.rollback()
    if not ready:
        counts["skipped"] += 1
        return counts
    subject = site.gsc_site_url
    to = _Target(factory, client_id, subject, site.url)
    google = _Google(factory, gateway, conn.id)
    urls, stop, sitemap_failed, outside = None, None, None, None
    try:
        try:
            urls = _read_sitemap(site, subject, fetch, budget.child(SITEMAP_LIMIT))
            covered = sum(1 for u in urls.values() if _in_property(u, subject))
            outside = None if covered == len(urls) else "property_partial" if covered else "property_mismatch"
        except sm.SitemapError as e:  # прежний список адресов остается, состояния обновляем по нему
            sitemap_failed = "sitemap_" + e.code
        except ClientTimeout:
            sitemap_failed = ClientTimeout.code
        listed = _write(to, lambda db, row: _sync_pages(db, row, urls, subject))
        if sitemap_failed == ClientTimeout.code and not listed:
            raise ClientTimeout()  # сайт медленный: проход окончен. Есть блог на поддомене: спрашиваем о его статьях
        try:
            # числа раньше состояний: два запроса, а обход адресов может занять все время клиента
            budget.check()
            numbers_failed = None
            try:
                _numbers(to, google, api, today or now().date(), budget.check)
            except ga.ApiError as e:
                if e.code not in ("unavailable", "bad_response") or e.rate:
                    raise  # отказ доступа или предел запросов: обход адресов получит то же самое
                numbers_failed = e.code  # прежние числа остаются со своим периодом
            stop = _inspect(to, google, api, budget, counts) or numbers_failed
        except ga.ApiError as e:
            stop = "rate_limited" if e.rate else e.code
        except conns.TemporaryError as e:
            stop = "app_unavailable" if e.app else "unavailable"
        except y.OAuthError:
            stop = "action_required"
    except ClientTimeout:
        stop = "timeout"
    except _Gone:
        counts["skipped"] += 1
        return counts
    code = sitemap_failed or stop or outside

    def finish(db, row):
        if row.subject == subject:  # карта этого сайта читалась хотя бы раз: доля считается по известному списку
            _evaluate(db, row, now())
            page_trials.step(db, row, now())
            search_problems.google_step(db, client_id, subject, now(), FRESH)
        row.run_at, row.run_error = now(), code
        row.run_status = "ok" if code is None else "partial" if counts["inspected"] else "error"

    try:
        _write(to, finish)
    except _Gone:
        counts["skipped"] += 1
        return counts
    counts["ok" if code is None else "stopped_" + code] += 1
    return counts


def turn_on(factory) -> Counter:
    """Включить проверку всем, у кого Google подключен и сайт Search Console выбран, кроме тех, где ее выключил
    человек. Блокировки в том же порядке, что у _write: клиент, подключение, page_watch."""
    counts: Counter = Counter()
    with factory() as db:
        on = select(PageWatch.client_id).where(PageWatch.enabled)
        ids = list(db.scalars(select(Site.client_id).where(Site.gsc_site_url.is_not(None), Site.client_id.not_in(on))
                              .order_by(Site.client_id)))
    for client_id in ids:
        try:
            if not service_hold.held_in(factory, client_id, service_hold.LIGHT) and _turn_on(factory, client_id):
                counts["turned_on"] += 1
        except Exception as e:  # noqa: BLE001 - один клиент не должен остановить остальных
            log.error("Проверка страниц: не включена у клиента (%s)", type(e).__name__)
            counts["client_failed"] += 1
    return counts


def off_by_hand(db: Session, client_id) -> bool:
    """Проверку выключил человек: последнее слово в журнале это «выключить» (off). Снятие запрета статей при уже
    выключенной проверке (например, отключили Google) пишет ту же запись с enabled false, но без off. У записей
    прежнего релиза поля off нет: выключением считаем ту, раньше которой проверка была включена."""
    older = False
    for action, said in db.execute(select(AuditLog.action, AuditLog.detail).where(
            AuditLog.client_id == client_id, AuditLog.action.in_((SETTINGS, AUTO_ON))).order_by(AuditLog.id.desc())):
        if action == AUTO_ON or said.get("enabled"):
            return older
        if said.get("off"):
            return True
        older = older or "off" not in said
    return False


def starts_itself(db: Session, row: PageWatch) -> bool:
    """Выключена не человеком: ближайший суточный проход включит ее сам, если Google готов."""
    return (not row.enabled and not off_by_hand(db, row.client_id)
            and not service_hold.is_held(db, row.client_id, service_hold.LIGHT))


def _turn_on(factory, client_id) -> bool:
    with factory() as db:
        _key_share(db, client_id)
        site = db.scalar(select(Site).where(Site.client_id == client_id))
        if sh.gsc_closed(site, conns.get(db, client_id, lock=True, provider=conns.GOOGLE)) is not None:
            return False
        db.execute(insert(PageWatch).values(client_id=client_id, updated_at=now()).on_conflict_do_nothing())
        row = db.get(PageWatch, client_id, populate_existing=True, with_for_update=True)
        if row is None or row.enabled or off_by_hand(db, client_id):
            return False
        row.enabled, row.updated_by, row.updated_at = True, None, now()
        _journal(db, client_id, None, "system", AUTO_ON, {})
        db.commit()
        return True


def run(factory, gateway, api, fetch=None, deadline: float | None = None, hard_stop: float | None = None) -> Counter:
    """Включить проверку новым подключениям и пройти по всем проектам, давно не проверявшиеся первыми."""
    counts = Counter()
    if not go.configured():
        counts["not_configured"] = 1
        return counts
    deadline = deadline if deadline is not None else time.monotonic() + RUN_DEADLINE
    with run_lock(factory, LOCK_KEY) as got:
        if not got:
            return Counter(busy=1)
        counts.update(turn_on(factory))
        with factory() as db:
            ids = list(db.scalars(select(PageWatch.client_id).where(PageWatch.enabled.is_(True))
                                  .order_by(PageWatch.run_at.asc().nulls_first(), PageWatch.client_id)))

        def collect(client_id) -> None:
            counts.update(collect_one(factory, client_id, gateway, api, fetch, budget=Budget(CLIENT_LIMIT, hard_stop)))

        each_client(ids, deadline, counts, collect, log, "Проверка страниц: клиент упал (%(error)s)",
                    factory=factory)
    return counts


def failed(counts: Counter) -> bool:
    return bool(counts["key_unavailable"] or counts["client_failed"])


# ---------- Яндекс ----------

def watched(db: Session, client_id) -> bool:
    return bool(db.scalar(select(PageWatch.enabled).where(PageWatch.client_id == client_id)))


def record_yandex(db: Session, client_id, present: set, host: str, at: datetime) -> None:
    """Состояние адресов карты в поиске Яндекса по ПОЛНОЙ выборке Вебмастера (present: url_key адресов в поиске)."""
    row = db.get(PageWatch, client_id, with_for_update=True)
    if row is None or not row.enabled:
        db.rollback()
        return
    for page in db.scalars(select(PageWatchPage).where(PageWatchPage.client_id == client_id)):
        if host_of(page.url) == host:
            page.yandex_in_search, page.yandex_at = url_key(page.url) in present, at
    db.commit()


# ---------- очередь ----------

_WORD = re.compile(r"[0-9a-zа-я]{3,}")
_STOP = frozenset({"для", "что", "как", "это", "или", "при", "без", "под", "над", "the", "and", "for", "про", "все"})


def _words(title: str | None) -> frozenset:
    """Слова заголовка для сравнения: первые шесть букв вместо словоформы."""
    found = _WORD.findall((title or "").lower().replace("ё", "е"))
    return frozenset(w[:6] for w in found if w not in _STOP)


def _twins(weak: list, strong: list, titles: dict) -> dict:
    """{ключ слабой страницы: ключ похожей сильной}. Похожесть: вес общих слов к весу всех слов двух заголовков, вес
    слова тем больше, чем реже оно в заголовках сайта: слова из каждого заголовка (имя сайта) почти не считаются."""
    words = {k: _words(titles.get(k)) for k in [*weak, *strong]}
    seen = Counter(w for ws in words.values() for w in ws)
    size = len(words)
    weight = {w: math.log(1 + size / n) for w, n in seen.items()}
    holders = defaultdict(list)
    for key in strong:
        for w in words[key]:
            holders[w].append(key)
    out = {}
    for key in weak:
        mine = words[key]
        if len(mine) < 2:
            continue
        shared = Counter()
        for w in mine:
            if seen[w] <= max(50, size // 4):  # слово почти каждой страницы пару не выдает
                for other in holders[w]:
                    shared[other] += 1
        best = None
        for other in shared:
            both, either = mine & words[other], mine | words[other]
            score = sum(weight[w] for w in both) / sum(weight[w] for w in either)
            if score >= SIMILAR and (best is None or (score, other) > best):
                best = (score, other)
        if best is not None:
            out[key] = best[1]
    return out


def classify(pages: list[dict]) -> list[dict]:
    """Очередь работы по страницам. Вход: key, url, title, bucket, impressions, clicks, position, yandex_in_search,
    yandex_reason, visits (из поиска по Метрике, None: не знаем). Выход: те же строки с kind, reason и target."""
    out, weak = [], []
    pages = [p for p in pages if p["key"][1] != "/"]
    for p in pages:
        shows, clicks, bucket = p["impressions"], p["clicks"], p["bucket"]
        yandex_weak = p["yandex_reason"] == YANDEX_WEAK and p["yandex_in_search"] is not True
        if bucket in FIX_BUCKETS:
            out.append({**p, "kind": "fix", "reason": bucket})
        elif (shows is not None and shows >= TITLE_SHOWS and p["position"] is not None
                and p["position"] <= TITLE_POSITION and clicks < shows * TITLE_CTR
                and wilson(clicks, shows, TITLE_LEVEL)[1] < TITLE_CTR):
            out.append({**p, "kind": "title", "reason": "low_ctr"})
        elif yandex_weak or bucket == "crawled_not_indexed":
            reason = "both" if yandex_weak and bucket == "crawled_not_indexed" else \
                "yandex_low_quality" if yandex_weak else "google_not_taken"
            weak.append({**p, "kind": "rework", "reason": reason})
        elif bucket == "not_crawled":
            out.append({**p, "kind": "links", "reason": bucket})
    weak_keys = {p["key"] for p in weak}
    strong = [p["key"] for p in pages if p["key"] not in weak_keys and p["bucket"] == INDEXED]
    twins = _twins([p["key"] for p in weak if p["visits"] == 0 and p["clicks"] == 0], strong,
                   {p["key"]: p["title"] for p in pages})
    by_key = {p["key"]: p for p in pages}
    for p in weak:
        if p["key"] in twins:
            target = by_key[twins[p["key"]]]
            p.update(kind="merge", target_url=target["url"], target_title=target["title"])
        out.append(p)

    def order(p):  # сначала то, где уже есть показы: там результат виден раньше
        return KINDS.index(p["kind"]), -(p["impressions"] or 0), p["url"]

    return sorted(out, key=order)


# ---------- кабинет ----------

def _visits(db: Session, client_id, site: Site | None) -> dict:
    """Визиты из поиска по Метрике за 28 дней (снимок site_pages): по страницам, итог, прежний период."""
    empty = {"pages": {}, "missing": None, "prev_pages": {}, "prev_missing": None, "from": None, "to": None,
             "search": None, "previous": None}
    row = db.get(SitePageWindow, (client_id, "28"))
    if site is None or row is None or row.data is None or row.subject != sh.subject_of("goals", site):
        return empty
    cur, prev = row.data["cur"], row.data.get("prev")

    def absent(snap):  # страницы нет в снимке: ноль, только если снимок полный (то же правило, что у site_pages)
        whole = snap and snap.get("rest") is None and snap.get("cut") is None and not (snap.get("no_page") or [0])[0]
        return 0 if whole else None

    return {"pages": {r[0]: r[2] for r in cur["rows"]}, "missing": absent(cur),
            "prev_pages": {r[0]: r[2] for r in prev["rows"]} if prev else {}, "prev_missing": absent(prev),
            "from": row.first_day, "to": row.last_day, "search": cur["total"][1],
            "previous": prev["total"][1] if prev else None}


def _yandex_reasons(db: Session, client_id) -> dict:
    """{ключ адреса: причина исключения} из последних событий Вебмастера (события читает webmaster_collect)."""
    snap = db.scalar(select(WmSnapshot).where(WmSnapshot.client_id == client_id, WmSnapshot.kind == "events"))
    out = {}
    # снимок событий это {"rows": [...], счетчики} (webmaster_collect._read_events), а не список
    for item in ((snap.items if snap is not None else None) or {}).get("rows") or ():
        if item.get("url") and item.get("event") == "REMOVED_FROM_SEARCH" and item.get("excluded_url_status"):
            out.setdefault(url_key(item["url"]), item["excluded_url_status"])
    return out


def _titles(db: Session, client_id) -> dict:
    """{ключ адреса: заголовок} из индекса сайта (план оптимизации): h1, а без него title."""
    rows = db.execute(select(SiteIndexPage.url, SiteIndexPage.h1, SiteIndexPage.title).where(
        SiteIndexPage.client_id == client_id, SiteIndexPage.kind == "page"))
    return {url_key(url): h1 or title for url, h1, title in rows if h1 or title}


def queue(db: Session, client_id, site: Site | None, visits: dict | None = None) -> list[dict]:
    visits = visits if visits is not None else _visits(db, client_id, site)
    reasons, titles = _yandex_reasons(db, client_id), _titles(db, client_id)
    pages = []
    for p in page_watch_recent.own_pages(db, client_id, list(db.scalars(
            select(PageWatchPage).where(PageWatchPage.client_id == client_id).order_by(PageWatchPage.url)))):
        key = url_key(p.url)
        pages.append({"key": key, "url": p.url, "title": titles.get(key), "bucket": p.bucket, "coverage": p.coverage,
                      "canonical": p.canonical, "impressions": p.impressions, "clicks": p.clicks,
                      "position": p.position, "prev_impressions": p.prev_impressions, "prev_clicks": p.prev_clicks,
                      "yandex_in_search": p.yandex_in_search, "yandex_reason": reasons.get(key),
                      "visits": _of(visits, p.url),
                      "prev_visits": _of(visits, p.url, "prev_pages", "prev_missing"),
                      "target_url": None, "target_title": None})
    return classify(pages)


def _of(visits: dict, url: str, pages="pages", missing="missing") -> int | None:
    """Визиты страницы. Страницы с номером или почтой в адресе Метрика у нас хранит одной суммой (site_pages.MASK):
    у отдельной такой страницы визитов не знаем."""
    key = site_pages.page_key(url)
    return None if key is None or site_pages.MASK in key else visits[pages].get(key, visits[missing])


def _iso(value):
    return value.isoformat() if value is not None else None


def _undecided(items: list[dict], kind: str, tasks) -> list[dict]:
    """Строки очереди одного вида, по которым решения еще нет."""
    same = WEAK_KINDS if kind in WEAK_KINDS else (kind,)
    return [i for i in items if i["kind"] == kind and not any((i["url"], k) in tasks for k in same)]


def view(db: Session, client_id) -> dict:
    """Ответ GET /api/site/page-watch: только чтение, Google и Яндекс не вызываются."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    row = db.get(PageWatch, client_id) or PageWatch(client_id=client_id, enabled=False, hold_new=False, min_share=60)
    visits = _visits(db, client_id, site)
    tasks = {(t.url, t.kind): t for t in db.scalars(select(PageTask).where(PageTask.client_id == client_id))}
    items = queue(db, client_id, site, visits) if row.enabled else []
    groups, arms, trial = [], page_trials.arms(page_trials.running(db, client_id)), None
    for kind in KINDS:
        rows = [dict(i, trial=arms.get(i["key"])) for i in _undecided(items, kind, tasks)]
        if kind == "links":
            trial = page_trials.view(db, client_id, rows, now()) if row.enabled else None
            # страницы проверки первыми: их очередь длинная и в ответ целиком может не войти
            rows.sort(key=lambda i: ("link", "control", None).index(i["trial"]))
        groups.append({"kind": kind, "count": len(rows), "rows": [
            {k: v for k, v in i.items() if k not in ("key", "kind")} for i in rows[:ROWS_MAX]]})
    decided = [{"url": t.url, "kind": t.kind, "status": t.status, "target_url": t.target_url,
                "base_visits": t.base_visits, "base_to": _iso(t.base_to), "decided_at": _iso(t.decided_at),
                "visits": _of(visits, t.target_url if t.kind == "merge" and t.target_url else t.url)}
               for t in sorted(tasks.values(), key=lambda t: t.decided_at, reverse=True)
               if site is not None and host_of(t.url) == host_of(site.url)]  # адрес сайта сменили: решения о прежнем
    last = db.scalar(select(PageWatchDay).where(PageWatchDay.client_id == client_id,
                                                PageWatchDay.day >= (now() - FRESH).date())
                     .order_by(PageWatchDay.day.desc()).limit(1))
    days = db.scalars(select(PageWatchDay).where(PageWatchDay.client_id == client_id,
                                                 PageWatchDay.day >= now().date() - timedelta(days=HISTORY_DAYS))
                      .order_by(PageWatchDay.day)).all()
    by = held_by(row)
    stuck, place = page_watch_recent.stuck_articles(db, client_id, now()) if "recent" in by else ([], None)
    return {
        "enabled": row.enabled, "not_ready": sh.gsc_closed(site, conns.get(db, client_id, provider=conns.GOOGLE)),
        "run": {"at": _iso(row.run_at), "status": row.run_status, "error": row.run_error},
        # ни один адрес не проверен: доля неизвестна, а не ноль
        "total": row.total, "checked": row.checked, "indexed": row.indexed if row.checked else None,
        "yandex_in_search": last.yandex_in_search if last else None, "buckets": last.buckets if last else {},
        # by: кто держит выпуск (правила проверки, запрет владельца); stuck: скольких последних статей нет у Google,
        # articles: каких, place: где они (site, blog, both)
        "gate": {"hold_new": row.hold_new or bool(by),
                 "auto": "held" if by else "released" if "released" in (row.auto_state, row.recent_state) else None,
                 "by": by + (["owner"] if owner_holds(row, now()) else []),
                 "stuck": len(stuck) or None, "articles": stuck, "place": place,
                 "min_share": row.min_share, "blocked": holds(row, now()),
                 "reason": row.gate_reason if row.gate_state else "no_data", "at": _iso(row.gate_at)},
        "numbers": {"from": _iso(row.numbers_from), "to": _iso(row.numbers_to)},
        "visits": {"search": visits["search"], "previous": visits["previous"], "from": _iso(visits["from"]),
                   "to": _iso(visits["to"])},
        "starts_itself": starts_itself(db, row),
        "problems": search_problems.view(db, client_id, site),
        "groups": groups, "decided": decided, "trial": trial,
        "cycle": learning_cycle.view(db, row, trial, now()) if row.enabled else None,
        "history": [{"day": d.day.isoformat(), "total": d.total, "checked": d.checked, "indexed": d.indexed,
                     "yandex_in_search": d.yandex_in_search} for d in days],
    }


def _journal(db: Session, client_id, user_id, role: str, action: str, detail: dict) -> None:
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role=role, action=action, object_id="",
                    detail=detail))


def configure(db: Session, client_id, enabled: bool | None, hold_new: bool, user_id) -> None:
    """Настройка владельца проекта. Выключение проверки стирает состояния и показы Google по страницам. enabled None:
    меняется только запрет статей, что бы ни показывала давно открытая вкладка."""
    _key_share(db, client_id)  # запись журнала возьмет ту же блокировку позже, когда page_watch уже наш (см. _write)
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    db.execute(insert(PageWatch).values(client_id=client_id, updated_at=now()).on_conflict_do_nothing())
    row = db.get(PageWatch, client_id, populate_existing=True, with_for_update=True)
    assert row is not None  # создана строкой выше
    off = enabled is False  # отказ человека: сама проверка больше не включится
    enabled = row.enabled if enabled is None else enabled
    if enabled and not row.enabled:
        why = sh.gsc_closed(site, conns.get(db, client_id, provider=conns.GOOGLE))
        if why is not None:
            db.rollback()
            raise WatchError(why, 409)
    # Запрет проверки (held) снимает только отдельное действие «снять запрет»: включение и выключение проверки
    # присылают hold_new заодно, а открытая с вечера страница о ночном запрете не знает.
    system = bool(held_by(row))
    auto = system and enabled != row.enabled
    own = hold_new
    if system and hold_new and not (enabled and not row.enabled):
        own = row.hold_new  # кабинет вернул запрет проверки как включенный: запретом владельца он не становится
    if holds(row, now()) and not hold_new and not auto:
        row.released_at = now()
        # решение при известном заторе: ни одно правило не остановит, пока сначала не отпустит. Запрет системы сняли
        # целиком: второе правило не должно вернуть его на следующий день
        if system or row.gate_reason == "low":
            row.auto_state = "released"
        if system or page_watch_recent.look(db, client_id, now()).bad:
            row.recent_state = "released"
        db.flush()
    if row.enabled and not enabled:
        forget(db, client_id)
        db.refresh(row)
    row.enabled, row.hold_new, row.updated_by, row.updated_at = enabled, own, user_id, now()
    _journal(db, client_id, user_id, "client", SETTINGS,
             {"enabled": enabled, "hold_new": own, "off": off})
    db.commit()


def decide(db: Session, client_id, url: str, kind: str, status: str | None, user_id, role: str = "client") -> None:
    """Решение по странице. status None: вернуть в очередь. Новое решение только о том, что сейчас в очереди."""
    if kind not in KINDS or (status is not None and status not in STATUSES) or "\x00" in url:
        raise WatchError("bad_request")
    if status is not None and page_trials.is_control(db, client_id, url):
        raise WatchError("trial_control", 409)
    row = db.get(PageTask, (client_id, url, kind), with_for_update=True)
    if status is None:
        if row is not None:
            db.delete(row)
    elif row is not None:
        row.status, row.decided_by, row.decided_at = status, user_id, now()  # визиты «до» остаются с первого решения
    else:
        site = db.scalar(select(Site).where(Site.client_id == client_id))
        visits = _visits(db, client_id, site)
        found = next((i for i in queue(db, client_id, site, visits) if i["url"] == url and i["kind"] == kind), None)
        if found is None:
            raise WatchError("not_in_queue", 409)
        base = found["visits"]
        if kind == "merge":  # результат слияния виден на странице, с которой слили
            base = _of(visits, found["target_url"])
        db.execute(insert(PageTask).values(
            client_id=client_id, url=url, kind=kind, status=status, target_url=found["target_url"], base_visits=base,
            base_to=visits["to"], decided_by=user_id, decided_at=now()).on_conflict_do_nothing())
    _journal(db, client_id, user_id, role, "page_watch.task", {"kind": kind, "status": status or "open"})
    db.commit()


def set_trial(db: Session, client_id, on: bool, user_id) -> None:
    """Начать или остановить проверку ссылок (page_trials). Порядок блокировок: клиент, сайт (его же берет page_edit
    при согласии на ссылку), page_watch."""
    from echo_api import page_edit, page_merge  # тянут репозиторий сайта, сборщику он не нужен
    from echo_api.publishing.page_links import page_id

    site = db.scalar(select(Site).where(Site.client_id == client_id))
    if site is not None:
        page_edit._lock(db, site.id)
    row = db.get(PageWatch, client_id, populate_existing=True, with_for_update=True)
    if row is None or not row.enabled or site is None:
        raise WatchError("watch_off", 409)
    if on:
        if not page_edit.ready(db, client_id):
            raise WatchError("edit_off", 409)  # ссылки ставит и проверяет «Правка страниц», без нее итога не будет
        tasks = {(url, kind) for url, kind in db.execute(
            select(PageTask.url, PageTask.kind).where(PageTask.client_id == client_id))}
        leaving = page_merge.leaving(db, site.id)  # эти страницы уходят с сайта: сравнивать будет нечего
        rows = [r for r in _undecided(queue(db, client_id, site), "links", tasks) if page_id(r["url"]) not in leaving]
        refused = page_trials.begin(db, client_id, rows, user_id, now())
        if refused is not None:
            raise WatchError(refused, 409)
    elif not page_trials.stop(db, client_id, now()):
        raise WatchError("no_trial", 409)
    _journal(db, client_id, user_id, "client", "page_watch.trial", {"on": on})
    db.commit()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    from echo_api.database import session_factory

    try:
        counts = run(session_factory(), go.GoogleGateway(), ga.GoogleApi())
    except Exception as e:  # noqa: BLE001 - база недоступна и т. п.
        log.error("Проверка страниц упала: %s", type(e).__name__)
        return 1
    print("итог проверки страниц: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "нет проектов"))
    return 1 if failed(counts) else 0


if __name__ == "__main__":
    sys.exit(main())
