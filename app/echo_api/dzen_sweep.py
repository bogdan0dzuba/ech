"""Обход подключений Дзена (Issue #1928): появился ли метатег на сайте, готова ли лента к заявке, открывается ли она.

Поток в процессе API (служба одна). Сайты этот обход только читает. Сохраненный метатег, которого еще не видно,
проверяем раз в полчаса первые трое суток: в блог на поддомене его кладет доставка, и клиент ждет вести. Так же часто
смотрим поданную ленту, которая перестала открываться. Остальное дважды в сутки. Что сказать клиенту, решает
`dzen_setup.news`. Лента нашего блога не открывается больше суток: сообщение команде, одно на сбой. Проекты
на полной остановке не обходим (DATA-DELETION 4.1). Следом в том же потоке идет `dzen_repo`: файл ленты в репозитории
сайта, только с разрешением владельца.
"""
import logging
import sys
import threading
import time
from datetime import datetime, timedelta

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from echo_api import alerts, dzen_feed, dzen_repo, dzen_setup, job_health, service_hold, tg_format
from echo_api.database import session_factory
from echo_api.models import Client, DzenSetup, now

log = logging.getLogger("echo_api.dzen_sweep")

WAIT, SHORT, PAUSE = timedelta(days=3), timedelta(minutes=30), timedelta(hours=12)
BATCH = 20  # за один проход: чужой сайт может отвечать долго
SWEEP_INTERVAL = 600
SWEEP_FIRST = 180


def due(db: Session, at: datetime, limit: int = BATCH) -> list:
    """Кого пора проверить: сначала тех, кого проверяли давнее всех."""
    tag = and_(DzenSetup.tag_code.is_not(None), DzenSetup.tag_seen_at.is_(None),
               DzenSetup.site_confirmed_at.is_(None), DzenSetup.updated_at > at - WAIT)
    down = and_(DzenSetup.feed_status.in_(("sent", "accepted")), DzenSetup.feed_down_at > at - WAIT)
    waits = and_(or_(tag, down), DzenSetup.checked_at <= at - SHORT)
    return list(db.execute(
        select(DzenSetup.client_id, DzenSetup.updated_at, DzenSetup.checked_at)
        .join(Client, Client.id == DzenSetup.client_id)
        .where(Client.dzen_url.is_not(None), service_hold.not_held(DzenSetup.client_id, service_hold.FULL),
               or_(DzenSetup.checked_at.is_(None), DzenSetup.checked_at <= at - PAUSE, waits))
        .order_by(DzenSetup.checked_at.asc().nulls_first()).limit(limit)))


def _ready(row: DzenSetup, found: dict) -> bool:
    return row.site_confirmed_at is not None and (row.subscribers or 0) >= dzen_feed.NEED_SUBSCRIBERS \
        and dzen_feed.ready(found)


def one(factory, client_id, at: datetime, reader=dzen_feed.check, look=dzen_setup.look, notify=alerts.send) -> None:
    with factory() as db:
        host, via = dzen_setup.site_of(db, client_id)
        row = dzen_setup.current(db, client_id, host)
        where = dzen_feed.address(db, client_id)
        said = db.scalar(select(DzenSetup.updated_at).where(DzenSetup.client_id == client_id))
        was = row.tag_seen_at if row is not None else None
        code = row.tag_code if row is not None and row.site_confirmed_at is None and not where["wait"] else None
    # соединение с базой отпущено: сайт может отвечать долго
    seen = look(host, code) if row is not None and code else None
    found = dzen_feed.fetch(where, reader)[1] if row is not None and not where["wait"] else None
    with factory() as db:
        row = db.scalar(select(DzenSetup).where(DzenSetup.client_id == client_id).with_for_update())
        if row is None or row.updated_at != said:  # клиент сменил отметки, пока сайт отвечал: в другой раз
            return
        row.checked_at = at
        if row.host != host or found is None:  # строка прежнего сайта: итог не о ней
            db.commit()
            return
        if code and row.tag_seen_at == was:  # иначе метатег только что проверил кабинет, его итог свежее
            if seen == dzen_setup.SEEN:
                row.tag_seen_at = row.tag_seen_at or at
            elif seen == dzen_setup.ABSENT:  # пропал или два запроса разошлись: «стоит» больше не говорим
                row.tag_seen_at = None
        if found["state"] == dzen_feed.OK:
            row.feed_ok_at, row.feed_down_at, row.down_told_at = at, None, None
        elif row.feed_down_at is None and (row.feed_ok_at is not None or found["state"] != dzen_feed.NO_DATA):
            # ни разу не прочитали и не отвечает: сайт может быть закрыт только от нас, сбоем это не считаем
            row.feed_down_at = at
        if found["state"] != dzen_feed.NO_DATA:  # сайт не ответил: готовность не меняем
            ready = row.feed_status is None and _ready(row, found)
            row.ready_at = (row.ready_at or at) if ready else None
        tell = (via == "blog" and row.feed_status in ("sent", "accepted") and row.down_told_at is None
                and row.feed_down_at is not None and row.feed_down_at + dzen_setup.DOWN <= at)
        db.commit()
    if tell and host and notify(_down(host)):
        with factory() as db:
            row = db.scalar(select(DzenSetup).where(DzenSetup.client_id == client_id).with_for_update())
            if row is not None and row.feed_down_at is not None:
                row.down_told_at = at
            db.commit()


def _down(host: str) -> tg_format.Alert:
    plain = "Echo AI: лента Дзена в блоге %s не открывается больше суток. Проверьте доставку блогов." % host
    return tg_format.card(plain, "Лента Дзена не открывается", [["Блог", host], ["Сколько", "больше суток"],
                                                                ["Что сделать", "проверить доставку блогов"]])


def sweep_once(factory=None, at: datetime | None = None, **deps) -> int:
    """Один проход. Возвращает, сколько подключений проверили."""
    factory, at = factory or session_factory(), at or now()
    with factory() as db:
        clients = due(db, at)
    failed, last = 0, ""
    for client_id, updated, checked in clients:
        try:
            one(factory, client_id, at, **deps)
        except Exception:  # noqa: BLE001 - сбой одного клиента не останавливает остальных
            failed, last = failed + 1, type(sys.exc_info()[1]).__name__
            log.warning("Дзен: проверка не выполнена (%s)", last)
            # Учитываем попытку, но не меняем итог и не задерживаем проверку новой настройки.
            try:
                with factory() as db:
                    db.execute(update(DzenSetup).where(
                        DzenSetup.client_id == client_id, DzenSetup.updated_at == updated,
                        DzenSetup.checked_at.is_not_distinct_from(checked)).values(checked_at=at))
                    db.commit()
            except Exception as exc:  # noqa: BLE001 - остальных клиентов проверяем и при недоступности записи
                log.warning("Дзен: время попытки не сохранено (%s)", type(exc).__name__)
    if failed and failed == len(clients):
        raise job_health.AllFailed(last)
    return len(clients) - failed


def _loop(interval: int, first: int) -> None:
    time.sleep(first)
    while True:
        try:
            job_health.sweep("dzen", sweep_once)
        except Exception:  # noqa: BLE001 - база недоступна: следующий обход
            log.warning("Дзен: обход не выполнен (%s)", type(sys.exc_info()[1]).__name__)
        try:
            job_health.sweep("dzen_repo", dzen_repo.sweep_once)
        except Exception:  # noqa: BLE001
            log.warning("Лента Дзена в репозитории: обход не выполнен (%s)", type(sys.exc_info()[1]).__name__)
        time.sleep(interval)


_lock = threading.Lock()
_thread: threading.Thread | None = None


def start_sweeper(interval: int = SWEEP_INTERVAL, first: int = SWEEP_FIRST) -> bool:
    global _thread
    job_health.watch("dzen", True)
    job_health.watch("dzen_repo", True)
    with _lock:
        if _thread is not None and _thread.is_alive():
            return False
        _thread = threading.Thread(target=_loop, args=(interval, first), name="dzen-sweep", daemon=True)
        _thread.start()
    return True
