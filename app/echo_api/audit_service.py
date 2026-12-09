"""Бесплатный аудит по адресу сайта: создание отчета, очередь проверок, лимиты, заявка (решение 56).

Один случайный ключ = один отчет: в базе только sha256 ключа, сам ключ знает посетитель. Проверку сайта делает
echo_api.site_probe (защита от SSRF там: только http/https, порты 80/443, публичные адреса, проверка на каждом
редиректе). Здесь: валидация адреса до сети, лимиты (по посетителю, по сайту, общий потолок), очередь из нескольких
потоков, повторное использование свежей проверки того же сайта, заявка с контактом и согласием.
Контакты и адреса посетителей в журнал не пишутся; адрес посетителя хранится только как HMAC (audit_hit.subject).
"""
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
from datetime import UTC, datetime

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session

from echo_api import audit_checks, crypto, site_probe
from echo_api.config import Settings
from echo_api.database import session_factory
from echo_api.models import AuditHit, AuditReport, PlatformSetting

LOCK_KEY = 55_001  # первый ключ advisory-блокировки (не пересекается с 110_001 из site_check)
WORKERS = 3  # одновременных проверок сайтов этого процесса
MAX_PENDING = 12  # ждущих и идущих проверок всего: больше busy (худшее ожидание около 4 проб по 25 секунд)
STALE_SECONDS = 300  # дольше этого проверка оборвана (худшее ожидание в очереди ~200 с; перезапуск службы теряет очередь)
FRESH_SECONDS = 15 * 60  # свежую проверку того же сайта другому посетителю отдаем без нового обхода сайта
CONSENT_SETTING = "audit_consent_version"

# (окно в секундах, максимум): создание отчета с одного адреса посетителя
LIMIT_CREATE = ((3600, 6), (86400, 20))
LIMIT_HOST = ((3600, 3),)  # настоящих обходов одного сайта в час (повтор свежей проверки не считается)
LIMIT_GLOBAL = ((3600, 600),)  # настоящих обходов всего за час: потолок на случай распределенного перебора
LIMIT_LEAD = ((3600, 10),)
LIMIT_PDF = ((3600, 30),)
PURGE_DAYS = 30  # отчеты без заявки удаляются через 30 дней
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


def visitor_subject(ip: str | None) -> str:
    """HMAC адреса посетителя. IPv6 считаем по сети /64 (одному абоненту выдают целую сеть). Нет адреса: общая корзина."""
    try:
        addr = ipaddress.ip_address((ip or "").strip())
        addr = getattr(addr, "ipv4_mapped", None) or addr  # ::ffff:1.2.3.4 это IPv4-адрес, а не сеть /64
        if addr.version == 6:
            addr = ipaddress.ip_network("%s/64" % addr, strict=False).network_address
        value = str(addr)
    except ValueError:
        value = "unknown"
    try:
        key = crypto.derive("audit-visitor-v1")
    except crypto.KeyUnavailable:
        key = _FALLBACK_KEY  # без TOKEN_ENC_KEY открытый адрес не падает: лимиты работают до перезапуска службы
    return hmac.new(key, value.encode(), hashlib.sha256).hexdigest()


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

def hit(db: Session, kind: str, subject: str, limits, record: bool = True) -> int | None:
    """Записать обращение, если лимиты позволяют. None: можно. Число: через сколько секунд повторить (обращение не записано).
    Проверка и запись под advisory-блокировкой субъекта: параллельные запросы не обходят лимит."""
    db.execute(select(func.pg_advisory_xact_lock(LOCK_KEY, func.hashtext("%s|%s" % (kind, subject)))))
    for window, maximum in limits:
        rows = db.execute(
            select(AuditHit.at, func.now())
            .where(AuditHit.kind == kind, AuditHit.subject == subject,
                   AuditHit.at > func.now() - text("interval '%d seconds'" % window))
            .order_by(AuditHit.at.desc()).limit(maximum)
        ).all()
        if len(rows) >= maximum:
            oldest, current = rows[-1]
            db.rollback()
            return max(1, math.ceil(window - (current - oldest).total_seconds()))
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
    return site_probe.probe(url)


def get_prober() -> Prober:
    return run_probe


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
    db.execute(delete(AuditHit).where(AuditHit.at < func.now() - text("interval '%s'" % HIT_KEEP)))
    db.execute(delete(AuditReport).where(
        AuditReport.lead_at.is_(None), AuditReport.client_id.is_(None),
        AuditReport.created_at < func.now() - text("interval '%d days'" % PURGE_DAYS)))
    db.commit()
    reap(db)


_last_housekeeping = 0.0


def maybe_housekeeping(db: Session) -> None:
    """Очистка не чаще раза в минуту на процесс: отказанные лимитом запросы не должны плодить записи в базу."""
    global _last_housekeeping
    if time.monotonic() - _last_housekeeping >= 60:
        _last_housekeeping = time.monotonic()
        housekeeping(db)


def _run_job(report_id, url: str, explicit_scheme: bool, prober: Prober) -> None:
    """Тело задачи: проверить сайт и записать результат. Своя сессия базы, исключений наружу не бросает."""
    try:
        with session_factory()() as db:
            claimed = db.execute(
                update(AuditReport).where(AuditReport.id == report_id, AuditReport.status == "queued")
                .values(status="running").returning(AuditReport.id)).first()
            db.commit()
            if claimed is None:
                return  # оборвана reap() или уже взята
            try:
                result = prober(url)
                if (not explicit_scheme and isinstance(result, dict) and result.get("status") == "unavailable"
                        and result.get("reason_code") == "connection" and url.startswith("https://")):
                    result = prober("http://" + url[len("https://"):])  # сайт без https: смотрим по http
                stored = audit_checks.build(result)
                checked = _parse_time((result or {}).get("checked_at") if isinstance(result, dict) else None)
                values = dict(status="done", site_status=stored["site_status"], result=stored,
                              checked_at=checked, finished_at=func.now())
            except Exception:  # noqa: BLE001 - проба не бросает, но страховка нужна: отчет получает честный сбой
                values = dict(status="failed", error_code="internal", finished_at=func.now())
            db.execute(update(AuditReport).where(AuditReport.id == report_id, AuditReport.status == "running")
                       .values(**values))
            db.commit()
    except Exception:  # noqa: BLE001 - поток не должен падать молча с необработанным исключением
        return


def _parse_time(value) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else None
    except ValueError:
        return None


def create(db: Session, raw_url, ip: str | None, prober: Prober, runner) -> AuditReport:
    """Принять адрес, проверить лимиты и поставить проверку в очередь (или отдать свежую копию того же сайта)."""
    url, host, explicit = parse_site(raw_url)
    visitor = visitor_subject(ip)
    check_hit(db, "create", visitor, LIMIT_CREATE, record=False, scope="visitor")  # учет только принятого запроса
    maybe_housekeeping(db)
    pending = db.scalar(select(func.count()).select_from(AuditReport).where(
        AuditReport.status.in_(("queued", "running")),
        AuditReport.created_at > func.now() - text("interval '%d seconds'" % STALE_SECONDS)))
    fresh = db.scalar(
        select(AuditReport).where(
            AuditReport.host == host, AuditReport.status == "done",
            AuditReport.site_status != "unavailable",  # сбой мог быть временным: недоступный сайт проверяем заново
            AuditReport.finished_at > func.now() - text("interval '%d seconds'" % FRESH_SECONDS))
        .order_by(AuditReport.finished_at.desc()).limit(1))
    if fresh is None:
        if pending >= MAX_PENDING:
            raise AuditError("busy", 503, retry_after=20)
        check_hit(db, "host", hashlib.sha256(host.encode()).hexdigest(), LIMIT_HOST, scope="domain")  # имя до 253 знаков, subject 64
        wait = hit(db, "all", "probe", LIMIT_GLOBAL)
        if wait is not None:
            raise AuditError("busy", 503, retry_after=min(wait, 600))
    check_hit(db, "create", visitor, LIMIT_CREATE, scope="visitor")
    key = new_key()
    row = AuditReport(key_sha256=key_hash(key), host=host, url=url[:300])
    if fresh is not None:  # тот же сайт смотрели меньше 15 минут назад: результат тот же, дата проверки прежняя
        row.status, row.site_status, row.result = "done", fresh.site_status, fresh.result
        row.checked_at, row.copied_from = fresh.checked_at, fresh.id
        row.finished_at = func.now()
    db.add(row)
    db.commit()
    db.refresh(row)
    row.key = key  # только в памяти этого ответа: в базе ключа нет
    if fresh is None:
        runner.submit(lambda: _run_job(row.id, url, explicit, prober))
        db.refresh(row)
        row.key = key
    return row


def find(db: Session, key: str) -> AuditReport | None:
    if not isinstance(key, str) or not KEY_RE.match(key):
        return None
    reap(db)
    row = db.scalar(select(AuditReport).where(AuditReport.key_sha256 == key_hash(key)))
    if row is not None:
        row.key = key
    return row


# ---------------------------------------------------------------- вид отчета для посетителя

def consent_version(db: Session, settings: Settings) -> str:
    """Версия текста согласия, при которой сбор контактов включен; пусто: выключен. Настройка из кабинета важнее окружения."""
    row = db.get(PlatformSetting, CONSENT_SETTING)
    value = ((row.value if row is not None else settings.audit_consent_version) or "").strip()
    if value.lower() == "off" or len(value) > 32 or "|" in value:
        return ""  # неверное значение настройки не включает сбор контактов (в окружении то же проверяет get_settings)
    return value


def view(row: AuditReport, db: Session, settings: Settings) -> dict:
    version = consent_version(db, settings)
    unlocked = row.lead_at is not None
    out = {
        "key": row.key, "status": row.status, "domain": row.host, "domain_display": display_domain(row.host),
        "created_at": _iso(row.created_at), "checked_at": _iso(row.checked_at),
        "site_status": row.site_status, "preview": None, "full": None, "locked": not unlocked,
        "lead": {"open": bool(version), "consent_version": version or None},
        "pdf_url": "/public/audit/%s/pdf" % row.key,
        "error": None,
    }
    if row.status == "done" and row.result:
        out["preview"] = audit_checks.preview(row.result)
        if unlocked:
            out["full"] = audit_checks.full(row.result)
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


def submit_lead(db: Session, row: AuditReport, ip: str | None, kind, value, version, settings: Settings) -> None:
    """Записать заявку: контакт (зашифрован), версию согласия и время. Повтор с тем же контактом безвреден; другой
    контакт заменяет прежний, пока менеджер заявку не обработал."""
    current = consent_version(db, settings)
    if not current:
        raise AuditError("leads_disabled", 503)
    if version in (None, ""):
        raise AuditError("consent_required")
    if version != current:
        raise AuditError("consent_version_mismatch", 409)
    contact = normalize_contact(kind, value)
    if row.status != "done":
        raise AuditError("not_ready", 409)
    check_hit(db, "lead", visitor_subject(ip), LIMIT_LEAD, scope="visitor")
    # populate_existing: строка уже в сессии, после ожидания блокировки нужны свежие значения, а не прочитанные раньше
    locked = db.scalar(select(AuditReport).where(AuditReport.id == row.id).with_for_update()
                       .execution_options(populate_existing=True))
    if locked.lead_at is not None:
        try:
            same = locked.contact_kind == kind and crypto.decrypt(locked.contact_enc, locked.id, "audit", "contact") == contact
        except crypto.KeyUnavailable:
            raise
        except crypto.CryptoError:
            same = False  # прежний контакт нечитаем (ключ сменили без перешифровки): новый его заменяет
        if same:
            return
        if locked.lead_status != "new":
            raise AuditError("already_processed", 409)
    locked.contact_kind, locked.consent_version = kind, current
    locked.contact_enc = crypto.encrypt(contact, locked.id, "audit", "contact")
    locked.lead_at, locked.lead_status = func.now(), "new"
    db.commit()
    db.refresh(row)


def rewrap_all(db: Session) -> tuple[int, int]:
    """После смены TOKEN_ENC_KEY: перешифровать контакты заявок новым ключом (как connections.rewrap_all)."""
    done = unreadable = 0
    for row in db.scalars(select(AuditReport).where(AuditReport.contact_enc.is_not(None)).with_for_update()):
        try:
            if crypto.needs_rewrap(row.contact_enc, row.id, "audit", "contact"):
                row.contact_enc = crypto.encrypt(crypto.decrypt(row.contact_enc, row.id, "audit", "contact"),
                                                 row.id, "audit", "contact")
                done += 1
        except crypto.KeyUnavailable:
            db.rollback()
            raise
        except crypto.CryptoError:
            unreadable += 1
    db.commit()
    return done, unreadable
