"""Имена сайтов, которые наш сервер отдает сам как статику, для пробы, плана и аудита (Issue #438, решение 102).

Статический сайт echo-ai.tech задан в site_probe (OWN_STATIC_SITES). Здесь вторая часть: подтвержденные владением
(TXT-запись, verified_at) и включенные блоги клиентов на поддомене (решение 90), их отдает блок `https://` в
ops/Caddyfile. Список читается из базы только когда DNS имени вернул собственный адрес сервера, и держится
CACHE_SECONDS. Сбой чтения дает пустой список (блоги не проверяются), а не «разрешить все».
"""
import logging
import threading
import time

from sqlalchemy import select, text

from echo_api import site_probe
from echo_api.database import session_factory
from echo_api.models import ClientBlog

log = logging.getLogger("echo_api.own_sites")

CACHE_SECONDS = 30
STATEMENT_TIMEOUT_MS = 2000  # чтение списка блогов: дольше проба не ждет
_lock = threading.Lock()
_cache = {"at": None, "hosts": frozenset()}


def read_blog_hosts(db) -> frozenset:
    rows = db.scalars(select(ClientBlog.host).where(
        ClientBlog.verified_at.is_not(None), ClientBlog.enabled.is_(True))).all()
    return frozenset(h for h in rows if h)


def blog_hosts(clock=time.monotonic) -> frozenset:
    """Кэш под замком, чтение базы вне замка: зависшая база не держит остальные пробы в очереди за замком, а
    запрос ограничен STATEMENT_TIMEOUT_MS."""
    with _lock:
        if _cache["at"] is not None and clock() - _cache["at"] < CACHE_SECONDS:
            return _cache["hosts"]
    try:
        with session_factory()() as db:
            db.execute(text("SET LOCAL statement_timeout = %d" % STATEMENT_TIMEOUT_MS))
            hosts = read_blog_hosts(db)
    except Exception:  # noqa: BLE001 - база недоступна: блоги не проверяются, остальное работает
        log.warning("список блогов не прочитан: собственный адрес только для echo-ai.tech")
        hosts = frozenset()
    with _lock:
        _cache.update(at=clock(), hosts=hosts)
    return hosts


def reset_cache() -> None:
    with _lock:
        _cache.update(at=None, hosts=frozenset())


def install() -> None:
    """Подключить список блогов к проверке адресов site_probe (вызывается при запуске приложения)."""
    site_probe.set_own_hosts_source(blog_hosts)
