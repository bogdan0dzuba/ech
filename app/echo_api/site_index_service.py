"""Индекс страниц сайта для стратегии: запись списка адресов после плана оптимизации и дочитывание (Issue #624, A9-02,
решение 137 предв., docs/STRATEGY.md, раздел 3а). Правила полноты и чтение страницы: site_index.

Как идет:
- запуск плана оптимизации (site_plan_service.run_job) после записи плана кладет список адресов (карта сайта целиком,
  страницы обхода, их ссылки без запроса) и уже полученные обходом ответы (record);
- если в списке есть адреса без ответа, не ответившие или прочитанные давно (MAX_AGE_DAYS), в отдельном потоке идет
  проход дочитывания (run_pass): пачками по BATCH адресов, ответы пишутся после каждой пачки, поэтому перезапуск
  службы не теряет прочитанное, а следующий запуск плана продолжает с места остановки.

Нагрузка на сайт клиента (AGENTS.md: не усилитель запросов): один запрос за раз, пауза и Crawl-delay сайта, robots.txt,
только свой сайт (тот же Fetcher), стоп на 403 и 429 и на серии ошибок; замок домена берется на каждую пачку (обход
плана и бесплатный аудит того же домена ждут не дольше пачки); проход не дольше PASS_BUDGET секунд; один проход на
клиента; не больше WORKERS проходов одновременно и MAX_PENDING в очереди процесса (дальше проход не ставится, его
продолжит следующий запуск плана).
"""
import logging
import sys
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from sqlalchemy import delete, func, select, text, true
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api import audit_service, site_index
from echo_api.database import session_factory
from echo_api.models import Site, SiteIndex, SiteIndexPage, now

log = logging.getLogger("echo_api.site_index")

LOCK_KEY = 624_001  # advisory-блокировка индекса клиента (364_001, 452_001 и другие заняты другими модулями)
BATCH = 20
PASS_BUDGET = 600.0  # секунд на проход дочитывания
HEARTBEAT_STALE = 600  # секунд без отметки пачки: проход оборван (пачка до 20 * (10 с паузы + 10 с ответа) = 400 с)
LOCK_WAIT = 120  # секунд ждать замок домена перед пачкой (обход плана занимает его до ~110 с)
MAX_AGE_DAYS = 30  # ответ старше перечитывается (title и h1 меняются)
WORKERS = 1
MAX_PENDING = 4


class Runner:
    def __init__(self, workers: int = WORKERS):
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="site-index")

    def submit(self, fn) -> None:
        self._pool.submit(fn)


_runner = Runner()
_slots = threading.BoundedSemaphore(MAX_PENDING)


def get_runner():
    return _runner


def _lock(db: Session, client_id) -> None:
    db.execute(select(func.pg_advisory_xact_lock(LOCK_KEY, func.hashtext(str(client_id)))))


def _fresh(column, seconds: int):
    return column > func.now() - text("interval '%d seconds'" % seconds)


def _upsert(db: Session, client_id, site_id, url: str, row: dict) -> None:
    values = {"kind": row["kind"], "status": row.get("status"), "final_url": row.get("final_url"),
              "title": row.get("title"), "h1": row.get("h1"), "noindex": bool(row.get("noindex")), "fetched_at": now(),
              "site_id": site_id}
    db.execute(insert(SiteIndexPage).values(client_id=client_id, url=url, **values)
               .on_conflict_do_update(index_elements=[SiteIndexPage.client_id, SiteIndexPage.url], set_=values))


def record(db: Session, client_id, site_url: str, crawl) -> bool:
    """После записи плана оптимизации: список адресов индекса и ответы обхода. Сайт сменился за время запуска или обход
    не дал данных: индекс не трогаем. True: есть что дочитывать. Коммитит сам."""
    t = site_index.targets(crawl)
    if t is None:
        return False
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    if site is None or site.url != site_url:
        return False
    _lock(db, client_id)
    state = db.get(SiteIndex, client_id, with_for_update=True, populate_existing=True)
    if state is None:
        state = SiteIndex(client_id=client_id, site_id=site.id, site_url=site_url, targets=[], sitemap_state="none")
        db.add(state)
    if state.site_url != site_url or state.site_id != site.id:
        db.execute(delete(SiteIndexPage).where(SiteIndexPage.client_id == client_id))  # индекс другого адреса
        state.finished_at, state.stop = None, None
    state.site_id, state.site_url, state.targets = site.id, site_url, t["urls"]
    state.sitemap_count, state.sitemap_state, state.targets_cut = t["sitemap_count"], t["sitemap_state"], t["cut"]
    state.updated_at = now()
    keep = set(t["urls"])
    for url, row in site_index.crawl_rows(crawl).items():
        if url in keep:
            _upsert(db, client_id, site.id, url, row)
    db.execute(delete(SiteIndexPage).where(SiteIndexPage.client_id == client_id,
                                           SiteIndexPage.url.not_in(keep) if keep else true()))
    db.flush()
    left = bool(pending(db, client_id, t["urls"]))
    db.commit()
    return left


def pending(db: Session, client_id, urls: list) -> list:
    """Адреса списка по порядку, которые нужно прочитать: ответа нет, не ответили или ответ старше MAX_AGE_DAYS."""
    old = now() - timedelta(days=MAX_AGE_DAYS)
    query = (select(SiteIndexPage.url, SiteIndexPage.kind, SiteIndexPage.fetched_at)
             .where(SiteIndexPage.client_id == client_id))
    rows = {u: (k, at) for u, k, at in db.execute(query).all()}
    out = []
    for url in urls:
        row = rows.get(url)
        if row is None or row[0] not in site_index.FINAL or row[1] < old:
            out.append(url)
    return out


def claim(db: Session, client_id, site_url: str) -> list | None:
    """Занять проход клиента: другой проход идет (свежая отметка) или индекс другого адреса: None. Иначе адреса для
    чтения (может быть пусто). Коммитит сам."""
    _lock(db, client_id)
    state = db.get(SiteIndex, client_id, with_for_update=True, populate_existing=True)
    if state is None or state.site_url != site_url:
        db.rollback()
        return None
    if state.running and db.scalar(select(_fresh(SiteIndex.heartbeat_at, HEARTBEAT_STALE))
                                   .where(SiteIndex.client_id == client_id)):
        db.rollback()
        return None
    urls = pending(db, client_id, list(state.targets or []))
    state.running, state.heartbeat_at, state.stop = True, now(), None
    db.commit()
    return urls


def save(db: Session, client_id, site_url: str, batch: list) -> bool:
    """Записать пачку ответов и отметку прохода. Адрес сайта или индекс сменились: False (проход прекращается)."""
    _lock(db, client_id)
    state = db.get(SiteIndex, client_id, with_for_update=True, populate_existing=True)
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    if state is None or site is None or state.site_url != site_url or site.url != site_url:
        db.rollback()
        return False
    keep = set(state.targets or [])
    for url, row in batch:
        if url in keep:
            _upsert(db, client_id, state.site_id, url, row)
    state.heartbeat_at = now()
    db.commit()
    return True


def finish(db: Session, client_id, site_url: str, stop: str | None) -> None:
    _lock(db, client_id)
    state = db.get(SiteIndex, client_id, with_for_update=True, populate_existing=True)
    if state is not None and state.site_url == site_url:
        state.running, state.heartbeat_at, state.finished_at, state.stop = False, None, now(), stop
    db.commit()


def run_pass(client_id, site_url: str, host: str, scheme: str, tools, clock=time.monotonic) -> None:
    """Проход дочитывания (в потоке). Не бросает исключений. Слот процесса освобождается здесь."""
    claimed = False
    stop = None
    try:
        with session_factory()() as db:
            urls = claim(db, client_id, site_url)
        if urls is None:
            return
        claimed = True
        reader = tools.reader(host, scheme)
        started, opened, i = clock(), False, 0
        while i < len(urls):
            if clock() - started >= PASS_BUDGET:
                stop = "budget"
                break
            if i:
                reader.sleep(reader.pause)  # между пачками замок свободен: обход плана того же домена может его взять
            lock = audit_service._domain_lock(host)
            if not lock.acquire(timeout=LOCK_WAIT):
                stop = "busy"
                break
            batch = []
            try:
                if not opened:
                    opened = reader.open()
                if opened:
                    for url in urls[i:i + BATCH]:
                        batch.append((url, reader.read(url)))
                        if reader.stop:
                            break
            finally:
                lock.release()
            if not opened:
                stop = reader.stop or "robots"
                break
            i += len(batch)
            with session_factory()() as db:
                if not save(db, client_id, site_url, batch):
                    stop = "site_changed"
                    break
            if reader.stop:
                stop = reader.stop
                break
    except Exception:  # noqa: BLE001 - проход дочитывания не роняет службу: причину пишем кодом, без текста
        log.warning("индекс страниц: проход прерван (%s)", type(sys.exc_info()[1]).__name__)
        stop = "internal"
    finally:
        try:
            if claimed:
                with session_factory()() as db:
                    finish(db, client_id, site_url, stop)
        except Exception:  # noqa: BLE001 - отметку снимет HEARTBEAT_STALE
            log.warning("индекс страниц: конец прохода не записан (%s)", type(sys.exc_info()[1]).__name__)
        _slots.release()


def after_plan(client_id, site_url: str, probe, crawl, tools) -> None:
    """Вызывается запуском плана после записи плана. Сбой не ломает план: индекс продолжит следующий запуск."""
    try:
        with session_factory()() as db:
            if not record(db, client_id, site_url, crawl):
                return
        # схема и хост главной после переадресаций (с www или без): с ними работали проба и обход
        final = (probe or {}).get("final_url") or (probe or {}).get("url") or site_url
        try:
            parts = urllib.parse.urlsplit(final)
            scheme, host = parts.scheme, (parts.hostname or "").lower().rstrip(".")
        except ValueError:
            return
        if scheme not in ("http", "https") or not host:
            return
        if not _slots.acquire(blocking=False):
            return  # очередь процесса полна: проход поставит следующий запуск плана
        try:
            tools.index_runner().submit(lambda: run_pass(client_id, site_url, host, scheme, tools))
        except Exception:  # noqa: BLE001 - пул не принял работу
            _slots.release()
            raise
    except Exception:  # noqa: BLE001
        log.warning("индекс страниц: проход не поставлен (%s)", type(sys.exc_info()[1]).__name__)

