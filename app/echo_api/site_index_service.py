"""Индекс страниц сайта для стратегии: запись списка адресов после плана оптимизации и дочитывание (Issue #624, A9-02,
решение 137 предв., docs/STRATEGY.md, раздел 3а). Правила полноты и чтение страницы: site_index.

Как идет:
- запуск плана оптимизации (site_plan_service.run_job) после записи плана кладет список адресов (карта сайта целиком,
  страницы обхода, их ссылки без запроса, ссылки страниц, прочитанных раньше) и уже полученные обходом ответы (record);
- ссылки каждой прочитанной страницы пополняют список (save), до site_index.MAX_TARGETS адресов: своя страница вне
  карты сайта тоже попадает в индекс;
- если в списке есть адреса без ответа, не ответившие или прочитанные давно (MAX_AGE_DAYS), в отдельном потоке идет
  проход дочитывания (run_pass): пачками по BATCH адресов, ответы пишутся после каждой пачки, поэтому перезапуск
  службы не теряет прочитанное, а следующий запуск плана продолжает с места остановки.

Нагрузка на сайт клиента (AGENTS.md: не усилитель запросов): один запрос за раз, пауза и Crawl-delay сайта, robots.txt,
только свой сайт (тот же Fetcher), стоп на 403 и 429 и на серии ошибок; замок домена берется на каждую пачку (обход
плана и бесплатный аудит того же домена ждут его до 60 с, поэтому пачка держит замок не дольше BATCH_HOLD и одного
запроса); проход не дольше PASS_BUDGET секунд; один проход на клиента; не больше WORKERS проходов одновременно и
MAX_PENDING в очереди процесса (дальше проход не ставится, его продолжит следующий запуск плана).
"""
import logging
import sys
import threading
import time
import urllib.parse
import uuid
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
# секунд без отметки пачки: проход оборван (между отметками: ожидание замка до LOCK_WAIT и пачка под замком до ~55 с)
HEARTBEAT_STALE = 300
# секунд чтения под замком домена в одной пачке: обход плана и бесплатный аудит ждут замок не дольше
# audit_service.CRAWL_LOCK_WAIT (60 с); худший случай: robots.txt дважды (2 * PAGE_TIMEOUT) + BATCH_HOLD + последний
# запрос (MAX_DELAY + PAGE_TIMEOUT) = 20 + 15 + 20 = 55 с
BATCH_HOLD = 15.0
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
              "title": row.get("title"), "h1": row.get("h1"), "noindex": bool(row.get("noindex")),
              "links": row.get("links") if row["kind"] == "page" else None,
              "links_lost": int(row.get("lost") or 0) if row["kind"] == "page" else 0, "fetched_at": now(),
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
        # проход старого адреса больше не пишет (pass_id), новый можно начинать сразу
        state.finished_at, state.stop, state.running, state.heartbeat_at, state.pass_id = None, None, False, None, None
    rows = {u: {"kind": k, "links": links} for u, k, links in db.execute(
        select(SiteIndexPage.url, SiteIndexPage.kind, SiteIndexPage.links)
        .where(SiteIndexPage.client_id == client_id)).all()}
    fresh = site_index.crawl_rows(crawl)
    rows.update(fresh)
    lst = site_index._List(t["urls"])
    site_index.extend(lst, rows)  # ссылки страниц, прочитанных раньше: их страниц может не быть в карте сайта
    state.site_id, state.site_url, state.targets = site.id, site_url, lst.urls
    state.sitemap_count, state.sitemap_state = t["sitemap_count"], t["sitemap_state"]
    state.targets_cut = bool(t["cut"] or lst.cut)
    state.updated_at = now()
    keep = set(lst.urls)
    for url, row in fresh.items():
        if url in keep:
            _upsert(db, client_id, site.id, url, row)
    db.execute(delete(SiteIndexPage).where(SiteIndexPage.client_id == client_id,
                                           SiteIndexPage.url.not_in(keep) if keep else true()))
    db.flush()
    left = bool(pending(db, client_id, lst.urls))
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


def claim(db: Session, client_id, site_url: str) -> tuple[list, str] | None:
    """Занять проход клиента: другой проход идет (свежая отметка) или индекс другого адреса: None. Иначе адреса для
    чтения (может быть пусто) и метка прохода. Коммитит сам."""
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
    mark = uuid.uuid4().hex
    state.running, state.heartbeat_at, state.stop, state.pass_id = True, now(), None, mark
    db.commit()
    return urls, mark


def _own(db: Session, client_id, site_url: str, mark: str):
    """Состояние индекса под замком, если проход mark еще свой и адрес сайта прежний, иначе None (с откатом)."""
    _lock(db, client_id)
    state = db.get(SiteIndex, client_id, with_for_update=True, populate_existing=True)
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    if (state is None or site is None or state.site_url != site_url or site.url != site_url
            or state.pass_id != mark):
        db.rollback()
        return None
    return state


def save(db: Session, client_id, site_url: str, batch: list, mark: str) -> list | None:
    """Записать пачку ответов и отметку прохода; ссылки прочитанных страниц пополняют список. Возвращает адреса,
    добавленные в список (их прочитает этот же проход). Адрес сайта сменился или проход уже не свой: None."""
    state = _own(db, client_id, site_url, mark)
    if state is None:
        return None
    keep = set(state.targets or [])
    rows = {}
    for url, row in batch:
        if url in keep:
            _upsert(db, client_id, state.site_id, url, row)
            rows[url] = row
    lst = site_index._List(state.targets or [])
    added = site_index.extend(lst, rows)
    if added:
        state.targets = list(lst.urls)
    if lst.cut:
        state.targets_cut = True
    if added or lst.cut:
        state.updated_at = now()  # список адресов изменился: версия стратегии на старом списке устарела
    state.heartbeat_at = now()
    db.commit()
    return added


def finish(db: Session, client_id, site_url: str, stop: str | None, mark: str, wrote: bool) -> None:
    """Конец прохода mark. finished_at меняется, только если проход что-то записал: пустой проход (домен занят,
    robots.txt недоступен) не делает версию стратегии устаревшей."""
    state = _own(db, client_id, site_url, mark)
    if state is None:
        return
    state.running, state.heartbeat_at, state.stop, state.pass_id = False, None, stop, None
    if wrote:
        state.finished_at = now()
    db.commit()


def run_pass(client_id, site_url: str, host: str, scheme: str, tools, clock=time.monotonic) -> None:
    """Проход дочитывания (в потоке). Не бросает исключений. Слот процесса освобождается здесь."""
    mark, wrote = None, False
    stop = None
    try:
        with session_factory()() as db:
            got = claim(db, client_id, site_url)
        if got is None:
            return
        urls, mark = got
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
                    held = clock()
                    for url in urls[i:i + BATCH]:
                        batch.append((url, reader.read(url)))
                        if reader.stop or clock() - held >= BATCH_HOLD:
                            break
            finally:
                lock.release()
            if not opened:
                stop = reader.stop or "robots"
                break
            i += len(batch)
            with session_factory()() as db:
                added = save(db, client_id, site_url, batch, mark)
            if added is None:
                stop = "site_changed"
                break
            wrote = wrote or bool(batch)
            urls.extend(added)
            if reader.stop:
                stop = reader.stop
                break
    except Exception:  # noqa: BLE001 - проход дочитывания не роняет службу: причину пишем кодом, без текста
        log.warning("индекс страниц: проход прерван (%s)", type(sys.exc_info()[1]).__name__)
        stop = "internal"
    finally:
        try:
            if mark is not None:
                with session_factory()() as db:
                    finish(db, client_id, site_url, stop, mark, wrote)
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

