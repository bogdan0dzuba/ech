"""Проверка записи домена блога без кнопки (Issue #499, этап 3 docs/CONNECT-AUTO.md, раздел 4.7).

Поток в процессе API (служба одна). Пока имя не подтверждено или у адреса есть замечания, запись проверяется через
5 минут, 15 минут и час, раз в 6 часов до 48 часов, а потом раз в сутки (решение 1808). Отсчет от момента, когда
клиент получил записи (создал блог, сменил имя или включил заново: время берется из audit_log) или нажал на своей
странице «Запись добавлена, проверить» (asked). Проверка та же, что у кнопки: тот же предел частоты на клиента и те же
слоты одновременных проверок. Клиенты с остановленным обслуживанием не проверяются.
"""
import logging
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from echo_api import blog, job_health, publish_connection, service_hold
from echo_api.database import session_factory
from echo_api.models import AuditLog, ClientBlog, Site

log = logging.getLogger("echo_api.blog_sweep")

# минуты от начала: 5 минут, еще 15, еще час, дальше каждые 6 часов в пределах 48 часов
POINTS = tuple(timedelta(minutes=m) for m in (5, 20, 80, *range(440, 2880, 360), 2880))
DAILY = timedelta(days=1)  # после 48 часов: клиент часто добавляет запись позже и нам об этом не пишет
GRACE = timedelta(hours=1)  # последняя точка не теряется из-за простоя службы
BATCH = 10  # за один проход: предел нагрузки на резолверы
SWEEP_INTERVAL = 60
SWEEP_FIRST = 120
ASKED = "blog_record_added"
ASK_PAUSE = timedelta(minutes=30)  # чаще отсчет не начинаем: частые нажатия не копят записей и проверок
STARTS = (*blog.RECORD_ISSUED, ASKED)


def asked(db: Session, client_id, user_id) -> None:
    """Клиент сказал, что добавил запись: отсчет проверок начинается заново, даже если первые 48 часов прошли."""
    if db.scalar(select(AuditLog.id).where(
            AuditLog.client_id == client_id, AuditLog.action.in_(STARTS),
            AuditLog.created_at > func.now() - ASK_PAUSE).limit(1)) is None:
        db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client", action=ASKED, detail={}))
        db.commit()


def is_due(started: datetime | None, checked: datetime | None, now: datetime) -> bool:
    if started is None or (elapsed := now - started) > POINTS[-1] + GRACE:
        return checked is None or checked <= now - DAILY
    passed = [p for p in POINTS if p <= elapsed]
    return bool(passed) and (checked is None or checked < started + passed[-1])


def due(db: Session, now: datetime | None = None, limit: int = BATCH) -> list:
    """Клиенты, чью запись пора проверить. Сначала те, кого проверяли давнее всех."""
    now = now or datetime.now(timezone.utc)
    started = (select(AuditLog.client_id, func.max(AuditLog.created_at).label("at"))
               .where(AuditLog.action.in_(STARTS), AuditLog.created_at >= now - POINTS[-1] - GRACE)
               .group_by(AuditLog.client_id).subquery())
    rows = db.execute(
        select(ClientBlog.client_id, started.c.at, ClientBlog.dns_checked_at)
        .outerjoin(started, started.c.client_id == ClientBlog.client_id)
        .join(Site, Site.client_id == ClientBlog.client_id)
        .where(ClientBlog.enabled,
               or_(ClientBlog.verified_at.is_(None), ClientBlog.dns_status.is_distinct_from("ok")),
               Site.blog_place.is_distinct_from("path"),
               service_hold.not_held(ClientBlog.client_id))
        .order_by(ClientBlog.dns_checked_at.asc().nulls_first())).all()
    return [client_id for client_id, at, checked in rows if is_due(at, checked, now)][:limit]


def sweep_once(resolver=None, factory=None, now: datetime | None = None) -> int:
    """Один проход. Возвращает число выполненных проверок."""
    factory = factory or session_factory()
    with factory() as db:
        clients = due(db, now)
        db.rollback()
    ran, failed, last = 0, 0, ""
    for client_id in clients:
        try:
            with factory() as db:
                row = blog.get(db, client_id)
                site = db.scalar(select(Site).where(Site.client_id == client_id))
                if row is None or not row.enabled:
                    continue
                result = publish_connection.check_blog(db, client_id, None, resolver or blog.get_resolver(), row, site)
                ran += bool(result["ran"])
        except Exception:  # noqa: BLE001 - сбой одного клиента не останавливает остальных
            failed, last = failed + 1, type(sys.exc_info()[1]).__name__
            log.warning("блоги: проверка записи не выполнена (%s)", last)
    if failed and failed == len(clients):
        raise job_health.AllFailed(last)
    return ran


def _loop(interval: int, first: int) -> None:
    time.sleep(first)
    while True:
        try:
            job_health.sweep("blog", sweep_once)
        except Exception:  # noqa: BLE001 - база недоступна: следующий обход
            log.warning("блоги: обход не выполнен (%s)", type(sys.exc_info()[1]).__name__)
        time.sleep(interval)


_lock = threading.Lock()
_thread: threading.Thread | None = None


def start_sweeper(interval: int = SWEEP_INTERVAL, first: int = SWEEP_FIRST) -> bool:
    global _thread
    job_health.watch("blog", True)
    with _lock:
        if _thread is not None and _thread.is_alive():
            return False
        _thread = threading.Thread(target=_loop, args=(interval, first), name="blog-sweep", daemon=True)
        _thread.start()
    return True
