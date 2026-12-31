"""Бесплатный аудит по адресу сайта: создание отчета, очередь проверок, лимиты, заявка (решение 59).

Один случайный ключ = один отчет: в базе только sha256 ключа, сам ключ знает посетитель. Проверку сайта делает
echo_api.site_probe (защита от SSRF там: только http/https, порты 80/443, публичные адреса, проверка на каждом
редиректе). Здесь: валидация адреса до сети, лимиты (по посетителю, по сайту, общий потолок), очередь из нескольких
потоков, повторное использование свежей проверки того же сайта, заявка с контактом и согласием.
Контакты и адреса посетителей в журнал не пишутся; адрес посетителя хранится только как HMAC (audit_hit.subject).
"""
import functools
import hashlib
import hmac
import ipaddress
import math
import re
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import and_, delete, func, null, or_, select, text, update
from sqlalchemy.orm import Session

from echo_api import (
    audit_activity,
    audit_alerts,
    audit_checks,
    audit_crawl,
    audit_leads,
    audit_links,
    audit_publications,
    audit_source,
    crypto,
    lead_mail,
    site_plan,
    site_probe,
    vk_reader,
)
from echo_api.config import Settings
from echo_api.database import session_factory
from echo_api.db_locks import person_first
from echo_api.domain_names import registrable_domain  # noqa: F401 - совместимость с прежними импортами (Issue #659)
from echo_api.email_auth import normalize_email
from echo_api.models import AuditHit, AuditLog, AuditMail, AuditReport, Client, PlatformSetting

LOCK_KEY = 55_001  # первый ключ advisory-блокировки (не пересекается с 110_001 из site_check)
WORKERS = 3  # одновременных проверок сайтов этого процесса
MAX_PENDING = 12  # ждущих и идущих проверок всего: больше busy (худшее ожидание около 4 проб по 25 секунд)
STALE_SECONDS = 800  # дольше этого проверка оборвана: проба до ~50 с + обход до ~110 с (бюджет 90 с вместе с robots.txt и картами, плюс последняя страница) + Telegram до 15 с и ВКонтакте до 20 с = ~195 с на проверку, до 4 кругов очереди по 3 потока (780 с); перезапуск службы теряет очередь
CRAWL_LOCK_WAIT = 60  # секунд ждать, пока другой отчет закончит обход того же домена (один обход домена за раз)
FRESH_SECONDS = 15 * 60  # свежую проверку того же сайта другому посетителю отдаем без нового обхода сайта
CONSENT_SETTING = "audit_consent_version"

# (окно в секундах, максимум): создание отчета с одного адреса посетителя
LIMIT_CREATE = ((3600, 6), (86400, 20))
LIMIT_CREATE_NET = ((3600, 30), (86400, 100))  # то же с сети IPv6 /48 (65 536 сетей /64 одного абонента или провайдера)
LIMIT_HOST = ((3600, 3),)  # настоящих обходов одного домена (регистрируемого, с поддоменами) в час (повтор свежей проверки не считается)
LIMIT_GLOBAL = ((3600, 600),)  # настоящих обходов всего за час: потолок на случай распределенного перебора
# Сообществ за сутки по просьбам посетителей: до 5 обращений на проверку, это не больше 4,5 тысячи из 10 в месяц.
# Остальное клиентам: ключ у всех один (docs/NICHE-REACH.md)
LIMIT_VK = ((86400, 30),)
LIMIT_LEAD = ((3600, 10),)
LIMIT_PDF = ((3600, 30),)
LIMIT_CLAIM_TOKEN = ((3600, 30),)  # выдача токенов привязки с одного посетителя в час
CLAIM_TOKEN_TTL = 600  # секунд жизни токена привязки к кабинету (решение 81)
PURGE_DAYS = 30  # отчеты без заявки удаляются через 30 дней
STAFF_KEEP_DAYS = 365  # проверки сотрудника для продажи (sales_audit) живут год: к клиенту возвращаются через месяцы
HIT_KEEP = "1 day"

KEY_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_TG = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")
_PHONE = re.compile(r"^\+[1-9][0-9]{9,14}$")

Prober = Callable[[str], dict]


class AuditError(Exception):
    """code уходит в ответ как {"error": code}; status HTTP; retry_after секунд для 429 и 503."""

    def __init__(self, code: str, status: int = 422, retry_after: int | None = None, extra: dict | None = None):
        super().__init__(code)
        self.code, self.status, self.retry_after, self.extra = code, status, retry_after, extra or {}


# ---------------------------------------------------------------- ключ, посетитель, адрес сайта

_FALLBACK_KEY = secrets.token_bytes(32)

def new_key() -> str:
    return secrets.token_urlsafe(32)  # 256 бит, 43 символа


def key_hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _visitor_hmac(value: str) -> str:
    try:
        key = crypto.derive("audit-visitor-v1")
    except crypto.KeyUnavailable:
        key = _FALLBACK_KEY  # без TOKEN_ENC_KEY открытый адрес не падает: лимиты работают до перезапуска службы
    return hmac.new(key, value.encode(), hashlib.sha256).hexdigest()


def mail_subject(address: str) -> str:
    """HMAC почты для предела писем: по простому хешу адрес можно подобрать."""
    return _visitor_hmac("mail|" + address)


def _address(ip: str | None):
    addr = ipaddress.ip_address((ip or "").strip())
    return getattr(addr, "ipv4_mapped", None) or addr  # ::ffff:1.2.3.4 это IPv4-адрес, а не сеть


def visitor_subject(ip: str | None) -> str:
    """HMAC адреса посетителя. IPv6 считаем по сети /64 (одному абоненту выдают целую сеть). Нет адреса: общая корзина."""
    try:
        addr = _address(ip)
        if addr.version == 6:
            addr = ipaddress.ip_network("%s/64" % addr, strict=False).network_address
        value = str(addr)
    except ValueError:
        value = "unknown"
    return _visitor_hmac(value)


def network_subject(ip: str | None) -> str | None:
    """HMAC сети IPv6 /48 для второго уровня лимита (одна /48 это 65 536 сетей /64, то есть «посетителей»). IPv4 и
    неразобранный адрес: None (у них посетитель и есть единица лимита)."""
    try:
        addr = _address(ip)
    except ValueError:
        return None
    if addr.version != 6:
        return None
    return _visitor_hmac("net48|%s" % ipaddress.ip_network("%s/48" % addr, strict=False).network_address)


def parse_site(raw) -> tuple[str, str, bool]:
    """(адрес для пробы, имя сайта без www для лимитов, схема указана посетителем). Только корень сайта: путь и запрос
    отбрасываются. Все запреты (IP, localhost, порты, логин в адресе) делает site_probe.parse_url до сети."""
    if not isinstance(raw, str):
        raise AuditError("bad_url")
    explicit = "://" in raw.strip()
    try:
        scheme, host, _port, _path = site_probe.parse_url(raw)
    except site_probe.ProbeError:
        raise AuditError("bad_url") from None
    label = host[4:] if host.startswith("www.") else host
    return "%s://%s" % (scheme if explicit else "https", host), label, explicit


# ---------------------------------------------------------------- лимиты

def _lock(db: Session, kind: str, subject: str) -> None:
    db.execute(select(func.pg_advisory_xact_lock(LOCK_KEY, func.hashtext("%s|%s" % (kind, subject)))))


def _wait_for(db: Session, kind: str, subject: str, limits) -> int | None:
    """Через сколько секунд лимит снимется (None: лимит не исчерпан). Вызывать под блокировкой субъекта."""
    for window, maximum in limits:
        rows = db.execute(
            select(AuditHit.at, func.now())
            .where(AuditHit.kind == kind, AuditHit.subject == subject,
                   AuditHit.at > func.now() - text("interval '%d seconds'" % window))
            .order_by(AuditHit.at.desc()).limit(maximum)
        ).all()
        if len(rows) >= maximum:
            oldest, current = rows[-1]
            return max(1, math.ceil(window - (current - oldest).total_seconds()))
    return None


def hit_many(db: Session, items, guard=None, on_accept=None) -> tuple[str, int] | None:
    """Все лимиты одной транзакцией: items это (имя, вид, субъект, лимиты). Блокировки всех субъектов берутся в
    одном порядке (нет взаимной блокировки), потом проверяются все лимиты, потом записываются все обращения или ни
    одного. None: принято. (имя, секунды): первый исчерпанный лимит, ничего не записано (отказ не тратит чужие лимиты)."""
    for kind, subject in sorted({(k, s) for _n, k, s, _l in items}):
        _lock(db, kind, subject)
    if guard is not None and guard():  # проверка под теми же блокировками (потолок очереди)
        db.rollback()
        return "busy_queue", 20
    for name, kind, subject, limits in items:
        wait = _wait_for(db, kind, subject, limits)
        if wait is not None:
            db.rollback()
            return name, wait
    for _name, kind, subject, _limits in items:
        db.add(AuditHit(kind=kind, subject=subject, at=func.now()))
    if on_accept is not None:
        on_accept()  # отчет вставляется в той же транзакции: следующий запрос под блокировкой его уже видит
    db.commit()
    return None


def hit(db: Session, kind: str, subject: str, limits, record: bool = True) -> int | None:
    """Записать обращение, если лимиты позволяют. None: можно. Число: через сколько секунд повторить (обращение не записано).
    Проверка и запись под advisory-блокировкой субъекта: параллельные запросы не обходят лимит."""
    _lock(db, kind, subject)
    wait = _wait_for(db, kind, subject, limits)
    if wait is not None:
        db.rollback()
        return wait
    if record:
        db.add(AuditHit(kind=kind, subject=subject, at=func.now()))
        db.commit()
    else:
        db.rollback()  # только проверка: блокировка субъекта снята
    return None


class MemoryLimiter:
    """Лимит чтения (опрос состояния) в памяти процесса: в базу на каждый опрос не пишем. Приблизительный, при
    нескольких процессах лимит у каждого свой; точные лимиты создания и заявки лежат в базе."""

    def __init__(self, window: int = 60, maximum: int = 120, cap: int = 20000, clock=time.monotonic):
        self.window, self.maximum, self.cap, self.clock = window, maximum, cap, clock
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()

    def allow(self, subject: str) -> int | None:
        now = self.clock()
        with self._lock:
            if len(self._hits) >= self.cap and subject not in self._hits:
                self._hits = {k: v for k, v in self._hits.items() if v and now - v[-1] < self.window}
                for old in list(self._hits)[: max(0, len(self._hits) - self.cap + 1 + self.cap // 10)]:
                    del self._hits[old]  # все корзины живые: вытесняем самые давние, новые посетители не блокируются
            q = self._hits.setdefault(subject, deque())
            while q and now - q[0] >= self.window:
                q.popleft()
            if len(q) >= self.maximum:
                return max(1, math.ceil(self.window - (now - q[0])))
            q.append(now)
            return None


reads = MemoryLimiter()


def check_hit(db: Session, kind: str, subject: str, limits, record: bool = True, **extra) -> None:
    wait = hit(db, kind, subject, limits, record)
    if wait is not None:
        raise AuditError("rate_limited", 429, retry_after=wait, extra=extra)


# ---------------------------------------------------------------- очередь и выполнение

class Runner:
    """Потоки для проверок: WORKERS одновременно, остальные ждут в очереди. Потерянное при перезапуске добирает reap()."""

    def __init__(self, workers: int = WORKERS):
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="audit")

    def submit(self, fn: Callable[[], None]) -> None:
        self._pool.submit(fn)


class InlineRunner:
    """Для тестов: выполняет сразу."""

    def submit(self, fn: Callable[[], None]) -> None:
        fn()


_runner = Runner()


def get_runner():
    return _runner


def run_probe(url: str) -> dict:
    # открытая проба без входа: только введенный сайт (с www и без), не усилитель запросов на чужие сайты
    return site_probe.probe(url, same_site_only=True)


def _visitor_vk(*args) -> dict:
    """ВКонтакте для посетителя: сверх LIMIT_VK не спрашиваем, отчет скажет «проверить не удалось»."""
    with session_factory()() as db:
        if hit(db, "vk", "visitors", LIMIT_VK) is not None:
            return {"status": "no_data"}
    return vk_reader.activity(*args)


def run_crawl(result: dict, progress=None, read_vk=_visitor_vk) -> dict:
    """Обход страниц того же сайта (audit_crawl): только введенный сайт, потолки и пауза между запросами там. Статьи раньше
    в очереди, затем публикации компании (audit_activity). Один обход и для посетителя, и для сотрудника."""
    crawl = audit_crawl.crawl(result, progress=progress, order=audit_activity.blog_first, dates=True, detail=True, missing=True)
    try:
        crawl["activity"] = audit_activity.collect(crawl, read_vk=read_vk)
    except Exception:  # noqa: BLE001 - дополнение не должно ронять проверку сайта
        crawl["activity"] = None
    for name in ("unread", "lastmod"):  # до пяти тысяч адресов: в базе они не нужны
        crawl.pop(name, None)
    return crawl


run_probe.staff_crawl = functools.partial(run_crawl, read_vk=None)  # type: ignore[attr-defined]  # сотрудника LIMIT_VK не касается
run_probe.crawl = run_crawl  # у подставных проб в тестах атрибута нет: страницы не обходятся, сети нет


def get_prober() -> Prober:
    return run_probe


_domain_locks: dict[str, threading.Lock] = {}
_domain_locks_guard = threading.Lock()


def _domain_lock(host: str) -> threading.Lock:
    key = registrable_domain(host)
    with _domain_locks_guard:
        if len(_domain_locks) > 5000:
            for k in [k for k, v in _domain_locks.items() if not v.locked()][:2500]:
                del _domain_locks[k]
        return _domain_locks.setdefault(key, threading.Lock())


def reap(db: Session) -> None:
    """Оборвать зависшие проверки (служба перезапускалась или сайт не уложился): честный сбой timeout."""
    db.execute(
        update(AuditReport)
        .where(AuditReport.status.in_(("queued", "running")),
               AuditReport.created_at < func.now() - text("interval '%d seconds'" % STALE_SECONDS))
        .values(status="failed", error_code="timeout", finished_at=func.now())
    )
    db.commit()


def housekeeping(db: Session) -> None:
    audit_leads.purge_expired(db)  # срок хранения заявок 365 дней (Issue #202): раньше, чем уберем пустые отчеты
    db.execute(delete(AuditHit).where(AuditHit.at < func.now() - text("interval '%s'" % HIT_KEEP)))
    db.execute(update(AuditReport).where(AuditReport.claim_token_sha256.is_not(None),  # условие частичного индекса
                                        AuditReport.claim_token_expires_at < func.now())  # просроченные токены привязки
               .values(claim_token_sha256=None, claim_token_expires_at=None))
    db.execute(delete(AuditReport).where(
        AuditReport.lead_at.is_(None), AuditReport.client_id.is_(None), or_(
            and_(AuditReport.staff_at.is_(None),
                 AuditReport.created_at < func.now() - text("interval '%d days'" % PURGE_DAYS)),
            AuditReport.staff_at < func.now() - text("interval '%d days'" % STAFF_KEEP_DAYS))))
    db.commit()
    reap(db)


_last_housekeeping = 0.0


def maybe_housekeeping(db: Session) -> None:
    """Очистка не чаще раза в минуту на процесс: отказанные лимитом запросы не должны плодить записи в базу."""
    global _last_housekeeping
    if time.monotonic() - _last_housekeeping >= 60:
        _last_housekeeping = time.monotonic()
        housekeeping(db)


def _save_progress(report_id, checked: int, total: int) -> None:
    """Прогресс обхода для опроса: своя короткая транзакция, ошибка записи обход не останавливает."""
    try:
        with session_factory()() as db:
            db.execute(update(AuditReport).where(AuditReport.id == report_id, AuditReport.status == "running")
                       .values(progress={"stage": "pages", "pages_checked": int(checked), "pages_total": int(total)}))
            db.commit()
    except Exception:  # noqa: BLE001
        return


def _crawl_pages(report_id, host: str, result: dict, crawler) -> dict:
    """Обход страниц под замком домена (один обход одного домена за раз). Любой сбой: «нет данных», отчет не падает."""
    lock = _domain_lock(host)
    if not lock.acquire(timeout=CRAWL_LOCK_WAIT):
        return {"status": "no_data", "reason": "этот сайт уже проверяется другим отчетом, страницы не проверялись", "pages": []}
    try:
        return crawler(result, progress=lambda done, total: _save_progress(report_id, done, total))
    except Exception:  # noqa: BLE001
        return {"status": "no_data", "reason": "внутренняя ошибка обхода страниц", "pages": [], "stop": "internal"}
    finally:
        lock.release()


def _run_job(report_id, url: str, explicit_scheme: bool, prober: Prober) -> None:
    """Тело задачи: проверить сайт, при необходимости обойти страницы, записать результат. Своя сессия базы, исключений
    наружу не бросает. Два этапа: сначала проверки сайта (отчет уже показывается, страницы «проверяются»), потом страницы."""
    try:
        with session_factory()() as db:
            claimed = db.execute(
                update(AuditReport).where(AuditReport.id == report_id, AuditReport.status == "queued")
                .values(status="running").returning(AuditReport.id)).first()
            db.commit()
            if claimed is None:
                return  # оборвана reap() или уже взята
            crawler = getattr(prober, "crawl", None)
            try:
                result = prober(url)
                if (not explicit_scheme and isinstance(result, dict) and result.get("status") == "unavailable"
                        and result.get("reason_code") in ("connection", "tls") and url.startswith("https://")):
                    plain = prober("http://" + url[len("https://"):])  # сайт без https или с плохим сертификатом: по http
                    if isinstance(plain, dict) and plain.get("status") != "unavailable":
                        result = dict(plain, tls=result.get("tls"))
                checked = _parse_time((result or {}).get("checked_at") if isinstance(result, dict) else None)
                if crawler is None or not isinstance(result, dict) or result.get("status") != "ok":
                    stored = audit_checks.build(result, crawl=None if crawler is None else crawler(result))
                    values = dict(status="done", site_status=stored["site_status"], result=stored,
                                  checked_at=checked, finished_at=func.now(), progress=None)
                else:
                    first = audit_checks.build(result, final=False)
                    db.execute(update(AuditReport).where(AuditReport.id == report_id, AuditReport.status == "running")
                               .values(site_status=first["site_status"], result=first, checked_at=checked,
                                       progress={"stage": "pages", "pages_checked": 0, "pages_total": None}))
                    db.commit()
                    host = db.scalar(select(AuditReport.host).where(AuditReport.id == report_id)) or ""
                    crawl = _crawl_pages(report_id, host, result, crawler)
                    stored = audit_links.extend(audit_checks.build(result, crawl=crawl), crawl)
                    stored = site_plan._clean(stored)  # адрес из canonical может нести NUL: JSONB его не примет
                    values = dict(status="done", site_status=stored["site_status"], result=stored,
                                  checked_at=checked, finished_at=func.now(), progress=None)
            except Exception:  # noqa: BLE001 - проба не бросает, но страховка нужна: отчет получает честный сбой
                values = dict(status="failed", error_code="internal", finished_at=func.now(), progress=None)
            saved = db.execute(update(AuditReport).where(AuditReport.id == report_id, AuditReport.status == "running")
                               .values(**values).returning(AuditReport.id)).first()
            db.commit()
        if saved is not None:  # иначе проверку уже оборвала reap()
            audit_alerts.tell(report_id)
    except Exception:  # noqa: BLE001 - поток не должен падать молча с необработанным исключением
        return


def _parse_time(value) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else None
    except ValueError:
        return None


def _pending(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(AuditReport).where(
        AuditReport.status.in_(("queued", "running")),
        AuditReport.created_at > func.now() - text("interval '%d seconds'" % STALE_SECONDS)))


def create(db: Session, raw_url, ip: str | None, prober: Prober, runner, page=None) -> AuditReport:
    """Принять адрес, проверить лимиты и поставить проверку в очередь (или отдать свежую копию того же сайта).
    page: путь страницы с формой, как его прислал браузер."""
    url, host, explicit = parse_site(raw_url)
    visitor, network = visitor_subject(ip), network_subject(ip)
    check_hit(db, "create", visitor, LIMIT_CREATE, record=False, scope="visitor")  # дешевый отказ до работы с базой
    if network:
        check_hit(db, "create48", network, LIMIT_CREATE_NET, record=False, scope="visitor")
    maybe_housekeeping(db)
    # Учет одной транзакцией: все лимиты принятого запроса записываются вместе, отказ по любому не записывает ничего
    # (отказ «занято» не тратит лимит чужого домена, залп запросов не списывает общий потолок сверх принятых отчетов).
    items = [("visitor", "create", visitor, LIMIT_CREATE)]
    if network:
        items.append(("network", "create48", network, LIMIT_CREATE_NET))
    fresh = fresh_copy(db, host)
    row = accept(db, url, host, explicit, fresh, items, prober, runner, page=audit_source.clean(page))
    if fresh is not None:  # готовый результат: проверки, после которой сообщают команде, не будет
        audit_alerts.tell(row.id)
    return row


def fresh_copy(db: Session, host: str) -> AuditReport | None:
    """Готовая проверка того же сайта моложе 15 минут: сайт второй раз не обходим."""
    return db.scalar(
        select(AuditReport).where(
            AuditReport.host == host, AuditReport.status == "done",
            AuditReport.site_status != "unavailable",  # сбой мог быть временным: недоступный сайт проверяем заново
            AuditReport.finished_at > func.now() - text("interval '%d seconds'" % FRESH_SECONDS))
        .order_by(AuditReport.finished_at.desc()).limit(1))


def accept(db: Session, url: str, host: str, explicit: bool, fresh: AuditReport | None, items: list, prober: Prober,
           runner, also: tuple = (), **fields) -> AuditReport:
    """Общая часть открытой формы и проверки сотрудника (sales_audit): лимиты, потолок очереди, отчет и его запуск.
    also: строки, которые пишутся той же транзакцией."""
    key = new_key()
    row = AuditReport(key_sha256=key_hash(key), host=host, url=url[:300], **fields)
    if fresh is not None:
        copy_result(row, fresh)
    spend(db, host, fresh is not None, items, lambda: db.add_all([row, *also]))
    db.refresh(row)
    row.key = key  # только в памяти этого ответа: в базе ключа нет
    if fresh is None:
        report_id = row.id  # потоку только номер: чтение row в потоке идет через сеанс запроса и портит его соединение
        runner.submit(lambda: _run_job(report_id, url, explicit, prober))
        db.refresh(row)
        row.key = key
    return row


def copy_result(row: AuditReport, fresh: AuditReport) -> None:
    """Тот же сайт уже смотрели: результат тот же, дата проверки прежняя."""
    row.status, row.site_status, row.result = "done", fresh.site_status, fresh.result
    row.checked_at, row.copied_from = fresh.checked_at, fresh.id
    row.finished_at = fresh.finished_at  # срок годности считается от настоящей проверки, а не от копии


def spend(db: Session, host: str, free: bool, items: list, on_accept) -> None:
    """Проверка сайта по лимитам: on_accept и учет пишутся одной транзакцией, отказ не пишет ничего (AuditError).
    items: лимиты того, кто просит; лимит домена и общий потолок добавляются здесь и действуют для всех.
    free: берем готовый результат, сайт не открываем."""
    items = list(items)
    if not free:
        if _pending(db) >= MAX_PENDING:  # дешевый отказ; точная проверка ниже под блокировками (guard)
            raise AuditError("busy", 503, retry_after=20)
        # домен как единица лимита: s0.victim.ru и s1.victim.ru это один сервер; subject 64 знака
        items.append(("domain", "host", hashlib.sha256(registrable_domain(host).encode()).hexdigest(), LIMIT_HOST))
        items.append(("global", "all", "probe", LIMIT_GLOBAL))
    # Потолок очереди и вставка отчета в той же транзакции под блокировкой общего потолка: параллельные запросы
    # не обгоняют друг друга (иначе счетчик читается до вставки и предел не держится).
    refused = hit_many(db, items, guard=None if free else lambda: _pending(db) >= MAX_PENDING, on_accept=on_accept)
    if refused is not None:
        name, wait = refused
        if name == "busy_queue":
            raise AuditError("busy", 503, retry_after=wait)
        if name == "global":
            raise AuditError("busy", 503, retry_after=min(wait, 600))
        raise AuditError("rate_limited", 429, retry_after=wait, extra={"scope": "domain" if name == "domain" else "visitor"})


def rerun(db: Session, report_id, url: str, host: str, fresh: AuditReport | None, items: list, prober: Prober, runner,
          take) -> AuditReport:
    """Еще раз проверить сайт для той же строки: прежняя сорвалась, сайт не открылся или страницы не обошли.
    take: закрывает строку и сверяет, что проверка все еще нужна. Строка берется после лимитов, как в accept."""
    def put():
        row = take()
        row.error_code = None
        if fresh is not None:
            copy_result(row, fresh)
            return
        row.status, row.created_at = "queued", func.now()  # от этого времени считается зависшая проверка
        row.site_status = row.checked_at = row.finished_at = row.copied_from = None
        row.result = row.progress = null()  # None лег бы в JSONB значением null, а не пустотой

    spend(db, host, fresh is not None, items, put)
    if fresh is None:
        # схему человек мог не назвать, а в строке этого не видно: https не отвечает, посмотрим и http
        runner.submit(lambda: _run_job(report_id, url, False, prober))
    return db.get_one(AuditReport, report_id, populate_existing=True)


def find(db: Session, key: str) -> AuditReport | None:
    if not isinstance(key, str) or not KEY_RE.match(key):
        return None
    row = db.scalar(select(AuditReport).where(AuditReport.key_sha256 == key_hash(key)))
    if row is not None:
        if row.status in ("queued", "running"):
            _reap_one(db, row)  # оборвать только эту проверку, если зависла; общая очистка идет из create (раз в минуту)
        row.key = key
    return row


def _reap_one(db: Session, row: AuditReport) -> None:
    done = db.execute(
        update(AuditReport)
        .where(AuditReport.id == row.id, AuditReport.status.in_(("queued", "running")),
               AuditReport.created_at < func.now() - text("interval '%d seconds'" % STALE_SECONDS))
        .values(status="failed", error_code="timeout", finished_at=func.now())).rowcount
    if done:
        db.commit()
        db.refresh(row)
    else:
        db.rollback()


# ---------------------------------------------------------------- вид отчета для посетителя

def consent_version(db: Session, settings: Settings, *, lock: bool = False) -> str:
    """Версия текста согласия, при которой сбор контактов включен; пусто: выключен. Только настройка из админки
    (platform_setting, ее пишет audit_leads.set_consent после проверки условий). Переменная окружения
    ECHO_AUDIT_CONSENT_VERSION сбор НЕ включает (Issue #202, приемка PR 277, Р1): иначе она обходила бы проверки
    (очистка работает, список подтверждений, запись в журнал). Значение `off`, длиннее 32 знаков
    или с `|` выключает сбор."""
    if lock:
        # Удерживаем текущую версию до записи заявки. Смена или отключение ждут завершения записи.
        row = db.scalar(select(PlatformSetting).where(PlatformSetting.key == CONSENT_SETTING)
                        .with_for_update(read=True).execution_options(populate_existing=True))
    else:
        row = db.get(PlatformSetting, CONSENT_SETTING)
    value = ((row.value if row is not None else "") or "").strip()
    if value.lower() == "off" or len(value) > 32 or "|" in value:
        return ""  # неверное значение настройки не включает сбор контактов
    return value


def lead_is_current(row: AuditReport) -> bool:
    """Доступ к полному отчету заканчивается по сроку заявки, даже если очистка еще не прошла."""
    cutoff = datetime.now(UTC) - timedelta(days=audit_leads.RETENTION_DAYS)
    return row.lead_at is not None and row.lead_at > cutoff

PdfScope = Literal["preview", "full"]


def pdf_report(db: Session, report_id: UUID, scope: PdfScope | None, *,
               key: str | None = None, client_id: UUID | None = None) -> tuple[AuditReport, bool]:
    """После проверки лимита заново сверяем право чтения и срок заявки, даже если объект уже есть в сессии.
    Старая ссылка без scope получает доступную часть. Явно запрошенный вариант не подменяем другим."""
    if (key is None) == (client_id is None):
        raise AuditError("not_found", 404)
    access = AuditReport.key_sha256 == key_hash(key) if key is not None else AuditReport.client_id == client_id
    query = select(AuditReport).where(AuditReport.id == report_id, access).execution_options(populate_existing=True)
    row = db.scalar(query.with_for_update(read=True))
    if row is None:
        raise AuditError("not_found", 404)
    if row.status != "done" or not row.result:
        raise AuditError("not_ready", 409)
    unlocked = scope != "preview" and lead_is_current(row)
    if scope == "full" and not unlocked:
        raise AuditError("report_locked", 409)
    return row, unlocked



def view(row: AuditReport, db: Session, settings: Settings) -> dict:
    version = consent_version(db, settings)
    unlocked = lead_is_current(row)
    out = {
        "key": row.key, "status": row.status, "domain": row.host, "domain_display": display_domain(row.host),
        "created_at": _iso(row.created_at), "checked_at": _iso(row.checked_at),
        "site_status": row.site_status, "preview": None, "full": None, "locked": not unlocked,
        "lead": {"open": bool(version), "consent_version": version or None},
        "pdf_url": "/public/audit/%s/pdf" % row.key,
        "error": None,
    }
    out["summary"] = out["pages"] = out["progress"] = out["publications"] = None
    if row.result and row.status in ("running", "done"):  # проверки сайта видны, пока страницы еще проверяются (v2)
        out["preview"] = audit_checks.preview(row.result)
        out["summary"] = audit_checks.summary(row.result, unlocked and row.status == "done")
        out["pages"] = audit_checks.pages(row.result, unlocked and row.status == "done")
        if unlocked and row.status == "done":
            out["full"] = audit_checks.full(row.result)
        if row.status == "done":
            out["publications"] = audit_publications.brief(audit_publications.seen(row.result, row.site_status), unlocked)
    if row.status == "running" and isinstance(row.progress, dict):
        out["progress"] = {k: row.progress.get(k) for k in ("stage", "pages_checked", "pages_total")}
    if row.status == "failed":
        out["error"] = {"code": row.error_code or "internal",
                        "message": "Проверка не уложилась во время" if row.error_code == "timeout"
                        else "Не удалось проверить сайт"}
    if row.status in ("queued", "running"):
        out["poll_after_ms"] = 1500
    return out


def display_domain(host: str) -> str:
    """Имя сайта для показа: xn--e1afmkfd.xn--p1ai -> пример.рф. Неразбираемое остается как есть."""
    try:
        return host.encode("ascii").decode("idna")
    except UnicodeError:
        return host


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if value else None


# ---------------------------------------------------------------- заявка

def normalize_contact(kind, value) -> str:
    """Telegram: @имя (из @имя, имя, t.me/имя). Телефон: +цифры (8XXXXXXXXXX и ровно 10 цифр без кода страны считаются российскими)."""
    if kind not in ("telegram", "phone") or not isinstance(value, str) or len(value) > 64:
        raise AuditError("bad_contact")
    value = value.strip()
    if kind == "telegram":
        value = re.sub(r"^(https?://)?(t\.me|telegram\.me)/", "", value, flags=re.I).lstrip("@").rstrip("/")
        if not _TG.match(value):
            raise AuditError("bad_contact")
        return "@" + value
    digits = re.sub(r"[\s().-]", "", value)
    if not re.fullmatch(r"\+?[0-9]+", digits):
        raise AuditError("bad_contact")
    if digits.startswith("+"):
        phone = digits
    elif len(digits) == 11 and digits[0] == "8":
        phone = "+7" + digits[1:]
    elif len(digits) == 10:  # без кода страны: российский номер (мобильный 9XX и городской 495)
        phone = "+7" + digits
    else:
        phone = "+" + digits
    if not _PHONE.match(phone):
        raise AuditError("bad_contact")
    return phone


def _check_lead_consent(db: Session, settings: Settings, version, *, lock: bool = False) -> str:
    current = consent_version(db, settings, lock=lock)
    if not current:
        raise AuditError("leads_disabled", 503)
    if version in (None, ""):
        raise AuditError("consent_required")
    if version != current:
        raise AuditError("consent_version_mismatch", 409)
    return current


def _mail_of(version, address, news: bool, news_version) -> str | None:
    """Почта из заявки: пусто, если ее не указали. Галочка на письма без адреса ни на что не соглашается."""
    if not (address or "").strip():
        return None
    if not lead_mail.named_in(version):
        raise AuditError("bad_mail")
    clean = normalize_email(address)
    if clean is None:
        raise AuditError("bad_mail")
    if news and news_version != lead_mail.NEWS_VERSION:
        raise AuditError("consent_version_mismatch", 409)
    return clean


def submit_lead(db: Session, row: AuditReport, ip: str | None, kind, value, version, settings: Settings, *,
                address: str | None = None, news: bool = False, news_version: str | None = None) -> None:
    """Записать заявку: телефон или имя в Telegram (зашифрованы), версию согласия и время. Повтор действующей заявки с
    тем же контактом безвреден. Контакт действующей заявки можно заменить до ее обработки менеджером."""
    _check_lead_consent(db, settings, version)
    if kind != "phone" and not audit_leads.telegram_allowed(version):
        raise AuditError("bad_contact")
    contact = normalize_contact(kind, value)
    if contact.startswith("+7") and len(contact) != 12:
        raise AuditError("bad_contact")
    to = _mail_of(version, address, news, news_version)
    if row.status != "done":
        raise AuditError("not_ready", 409)
    check_hit(db, "lead", visitor_subject(ip), LIMIT_LEAD, scope="visitor")
    # populate_existing: строка уже в сессии, после ожидания блокировки нужны свежие значения, а не прочитанные раньше
    locked = db.scalar(select(AuditReport).where(AuditReport.id == row.id).with_for_update()
                       .execution_options(populate_existing=True))
    if locked is None:
        raise AuditError("not_found", 404)
    current = _check_lead_consent(db, settings, version, lock=True)
    if lead_is_current(locked):
        try:
            same = locked.contact_kind == kind and crypto.decrypt(locked.contact_enc, locked.id, "audit", "contact") == contact
        except crypto.KeyUnavailable:
            raise
        except crypto.CryptoError:
            same = False  # прежний контакт нечитаем (ключ сменили без перешифровки): новый его заменяет
        if same:
            # второй раз из другой вкладки или после потерянного ответа, но уже с почтой: сайт обещает письмо
            if to is None or lead_mail.known(db, locked.id, to, news):
                return
            locked.consent_version = current
            added = lead_mail.attach(db, locked, to, news)
            db.commit()
            lead_mail.send_async(added, row.key)  # type: ignore[attr-defined]
            db.refresh(row)
            return
        if locked.lead_status != "new":
            raise AuditError("already_processed", 409)
    locked.contact_kind, locked.consent_version = kind, current
    locked.contact_enc = crypto.encrypt(contact, locked.id, "audit", "contact")
    locked.lead_at, locked.lead_status = func.now(), "new"
    locked.is_test = contact == audit_source.TEST_CONTACT  # настоящий контакт на месте пробного отметку снимает
    if not audit_source.kept(current):
        locked.page = None
    db.flush()  # новая заявка: триггер стирает почту и историю прежней, потом пишем новую почту
    mail_id = lead_mail.attach(db, locked, to, news) if to else None
    db.commit()
    audit_alerts.tell(locked.id)
    if mail_id is not None:
        lead_mail.send_async(mail_id, row.key)  # type: ignore[attr-defined]
    db.refresh(row)


# ---------------------------------------------------------------- привязка отчета к клиенту кабинета

MAX_CLAIMED = 20  # отчетов в кабинете одного клиента: чужой ключ не раздувает хранение (привязанный отчет не удаляется)


def issue_claim_token(db: Session, row: AuditReport) -> tuple[str, int]:
    """Одноразовый токен привязки отчета к кабинету (решение 81, Issue #284). Человек доказал знание ключа отчета на
    лендинге; в адрес кабинета (`#audit=`, попадает в историю браузера до замены адреса) уходит не ключ, а этот токен:
    он живет CLAIM_TOKEN_TTL секунд, срабатывает один раз (привязка токеном и повтор токеном тем же клиентом его стирают; привязка ключом нет) и
    дает только привязку, не чтение отчета. У отчета не больше одного токена: новая выдача отзывает прежний. В базе только sha256 токена.
    Возвращает (токен, секунд жизни)."""
    token = new_key()
    row.claim_token_sha256 = key_hash(token)
    row.claim_token_expires_at = datetime.now(UTC) + timedelta(seconds=CLAIM_TOKEN_TTL)
    db.commit()
    return token, CLAIM_TOKEN_TTL


def _by_token(db: Session, token: str, lock: bool = False) -> AuditReport | None:
    """Отчет по действующему токену привязки (не истек, не использован) или None."""
    query = select(AuditReport).where(AuditReport.claim_token_sha256 == key_hash(token),
                                      AuditReport.claim_token_expires_at > datetime.now(UTC))
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def claim(db: Session, key, client_id, user_id=None) -> tuple[AuditReport, bool]:
    """Привязать отчет к клиенту кабинета (Issue #203). Принимает ключ отчета или одноразовый токен привязки (решение 81):
    оба 43 знака, различает сервер. Ключ знает только тот, кто сам запускал проверку (в базе его нет, только sha256).
    Один отчет = один клиент: чужой, неизвестный, просроченный и уже использованный ключ или токен не различаются
    (404); значение неверной формы это 422 `bad_key` (форма не секрет, ее видно по длине любого ключа).
    Повтор ключа тем же клиентом безвреден (claimed=false); токен одноразовый: после успеха повтор дает 404. Токен
    стирается при привязке токеном и при повторе токеном тем же клиентом; привязка ключом его не стирает (токен на
    привязанном отчете чужому клиенту дает 404 и умирает через CLAIM_TOKEN_TTL секунд); отказ (предел, чужой клиент)
    его не тратит.
    Возвращает (отчет, привязан_сейчас). Строка отчета и строка клиента блокируются: два клиента с одним ключом
    получат один успех и один 404, а лимит MAX_CLAIMED не обходится параллельными запросами.
    Заявку (контакт, согласие, lead_status) не трогаем: ее ведет менеджер."""
    if not isinstance(key, str) or not KEY_RE.fullmatch(key):  # fullmatch: «$» пропускал бы перевод строки в конце
        raise AuditError("bad_key")
    found = _by_token(db, key)
    via_token = found is not None
    if found is None:
        found = find(db, key)  # заодно оборвет зависшую проверку: клиент увидит честный сбой, а не вечное «идет»
    if found is None:
        raise AuditError("not_found", 404)
    if user_id is not None:
        person_first(db, user_id)
    # отчет раньше клиента, как в «Заявках» и в списании за заявку: обе работы ведут от отчета (Issue #1514)
    row = db.scalar(select(AuditReport).where(AuditReport.id == found.id).with_for_update()
                    .execution_options(populate_existing=True))
    if db.execute(select(Client.id).where(Client.id == client_id).with_for_update()).first() is None:
        db.rollback()  # клиент удален между проверкой сессии и привязкой: отказ, а не ошибка внешнего ключа
        raise AuditError("not_found", 404)
    if via_token and (row is None or row.claim_token_sha256 != key_hash(key)
                      or row.claim_token_expires_at is None or row.claim_token_expires_at <= datetime.now(UTC)):
        db.rollback()  # токен потрачен или отозван параллельным запросом, пока ждали блокировку
        raise AuditError("not_found", 404)
    if row is None or (row.client_id is not None and row.client_id != client_id):
        db.rollback()
        raise AuditError("not_found", 404)
    if row.client_id == client_id:
        if via_token:
            row.claim_token_sha256 = row.claim_token_expires_at = None
            db.commit()
        else:
            db.rollback()
        return row, False
    if db.scalar(select(func.count()).select_from(AuditReport).where(AuditReport.client_id == client_id)) >= MAX_CLAIMED:
        db.rollback()
        raise AuditError("limit_reached", 409)
    row.client_id, row.claimed_at = client_id, func.now()
    if via_token:
        row.claim_token_sha256 = row.claim_token_expires_at = None
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client", action="audit_claimed",
                    object_id=str(row.id), detail={}))  # без ключа, домена и контакта: в журнал клиента ПДн не идут
    db.commit()
    db.refresh(row)
    return row, True


def peek(db: Session, key, client_id) -> tuple[AuditReport, bool]:
    """Что будет привязано, без записи (токен не тратится): показать человеку, какой отчет он привязывает, до его
    подтверждения. Те же правила видимости, что у claim: неизвестный, неверный по форме, просроченный и чужой ключ или
    токен неразличимы (404). Возвращает (отчет, уже_у_этого_клиента)."""
    row = None
    if isinstance(key, str) and KEY_RE.fullmatch(key):
        row = _by_token(db, key) or find(db, key)
    if row is None or (row.client_id is not None and row.client_id != client_id):
        raise AuditError("not_found", 404)
    return row, row.client_id == client_id


def rewrap_all(db: Session) -> tuple[int, int]:
    """После смены TOKEN_ENC_KEY: перешифровать контакты заявок новым ключом (как connections.rewrap_all)."""
    rows = select(AuditReport).where(AuditReport.contact_enc.is_not(None))
    done = crypto.rewrap_rows(db, rows, lambda row: [("contact_enc", row.id, "audit", "contact")])
    mails = crypto.rewrap_rows(db, select(AuditMail), lambda row: [("email_enc", row.id, "audit", "email")])
    return done[0] + mails[0], done[1] + mails[1]
