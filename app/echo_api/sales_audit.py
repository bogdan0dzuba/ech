"""Аудит для продаж: сотрудник проверяет сайт потенциального клиента и получает PDF (раздел «Клиенты» админки).

Проверка та же, что у открытой формы (audit_service): те же очередь, защита от SSRF, лимит домена и общий потолок.
Отличие одно: отчет принадлежит сотруднику (staff_at, staff_by), виден в админке целиком и живет год. Ключ такого
отчета никому не выдается, поэтому открыть его с лендинга или привязать к кабинету нельзя. Контактов в нем нет.
Публикации компании (audit_activity) собирает и проверка посетителя, поэтому свежий отчет посетителя сотрудник получает
копией: сайт второй раз не обходим.
Файлов два: клиенту (audit_offer_pdf) и подробный список правок сайта (audit_sales_pdf) для начала работы.
"""
import hashlib
import uuid

from sqlalchemy import and_, func, null, or_, select, text
from sqlalchemy.orm import Session, defer

from echo_api import access, audit_checks, audit_offer_pdf, audit_sales_pdf, audit_service
from echo_api.audit_service import AuditError
from echo_api.models import AppUser, AuditReport

LIMIT_STAFF = ((3600, 30), (86400, 100))
LIST_MAX = 100
# файлов в час на человека: с экрана и через бота
pdf_limiter = audit_service.MemoryLimiter(*audit_service.LIMIT_PDF[0])
ACTIVE = ("queued", "running")


class _ThenDeliver:
    """Очередь, которая после каждой проверки отправляет готовые отчеты тем, кто просил их в Telegram."""

    def __init__(self, runner):
        self._runner = runner

    def submit(self, fn) -> None:
        from echo_api.notify import site_bot

        def job() -> None:
            fn()
            site_bot.deliver_async()

        self._runner.submit(job)


class _StaffProber:
    """Проба с обходом для отчета продаж. Поле activity есть всегда: по нему _repeat отличает отчеты нового вида."""

    def __init__(self, prober):
        self._prober = prober
        self._crawler = getattr(prober, "staff_crawl", None) or getattr(prober, "crawl", None)
        self.crawl = self._crawler and self._staff

    def __call__(self, url):
        return self._prober(url)

    def _staff(self, result, **options):
        return {"activity": None, **self._crawler(result, **options)}


def _subject(user: AppUser) -> str:
    return hashlib.sha256(("staff|%s" % user.id).encode()).hexdigest()


# Сайт открылся и страницы обошли. Неполную проверку сотрудник вправе повторить сразу.
COMPLETE = and_(AuditReport.status == "done", AuditReport.site_status == "ok",
                AuditReport.result[("pages", "status")].as_string() == "ok",
                AuditReport.result["activity"].is_not(null()),
                AuditReport.result[("activity", "telegram", "status")].as_string().is_distinct_from("no_data"),
                AuditReport.result[("activity", "vk", "status")].as_string().is_distinct_from("no_data"))


def _usable(again: bool):
    keep = audit_service.FRESH_SECONDS if again else audit_sales_pdf.VALID_DAYS * 86400
    vk = AuditReport.result[("activity", "vk", "status")].as_string()
    refused = and_(vk == "no_key", AuditReport.result[("activity", "vk", "code")].as_string().is_not(None))
    ready = and_(COMPLETE, func.coalesce(refused, False).is_(False)) if again else COMPLETE
    return and_(ready, AuditReport.finished_at > func.now() - text("interval '%d seconds'" % keep))


def _repeat(db: Session, host: str, again: bool) -> AuditReport | None:
    """Идущая проверка того же сайта, иначе последний полный отчет любого сотрудника не старше VALID_DAYS: один сайт
    вся команда проверяет один раз. again: сотрудник просит новую, тогда годится только отчет моложе 15 минут.
    Отчет, где ВКонтакте не принял ключ, на такую просьбу не годится сразу: ключ могли заменить.
    Блокировка живет до записи нового отчета в accept: два сотрудника разом не обойдут один сайт дважды."""
    audit_service._lock(db, "staff_host", host)
    return db.scalar(select(AuditReport).where(
        AuditReport.host == host, AuditReport.staff_at.is_not(None),
        or_(AuditReport.status.in_(ACTIVE), _usable(again)))
        .order_by(AuditReport.status.in_(ACTIVE).desc(), AuditReport.finished_at.desc()).limit(1))


def _by_visitor(db: Session, host: str, again: bool) -> AuditReport | None:
    """Полная проверка того же сайта с открытой формы, пока она годится: сроки те же, что у своих. Сбор публикаций
    упал (activity пусто): такая не годится, сотруднику нужны именно они."""
    return db.scalar(select(AuditReport).where(AuditReport.host == host, AuditReport.staff_at.is_(None), _usable(again),
        AuditReport.result["activity"].as_string().is_not(None))
        .order_by(AuditReport.finished_at.desc()).limit(1))


def ready(db: Session, host: str) -> AuditReport | None:
    """Готовый полный отчет команды по этому сайту, пока он не устарел."""
    return db.scalar(select(AuditReport).where(
        AuditReport.host == host, AuditReport.staff_at.is_not(None), COMPLETE,
        AuditReport.finished_at > func.now() - text("interval '%d days'" % audit_sales_pdf.VALID_DAYS))
        .order_by(AuditReport.finished_at.desc()).limit(1))


def start(db: Session, user: AppUser, raw_url, prober, runner, again: bool = False) -> tuple[AuditReport, bool]:
    """(отчет, готовый ли он): готовый взят из прежних, сайт не открывали. Копия отчета посетителя тратит
    предел сотрудника, готовый отчет команды нет."""
    url, host, explicit = audit_service.parse_site(raw_url)
    audit_service.maybe_housekeeping(db)
    audit_service.reap(db)  # до блокировки: зависшая проверка не должна выдаваться за идущую
    row = _repeat(db, host, again)
    if row is not None:
        return row, row.status == "done"
    seen = _by_visitor(db, host, again)
    row = audit_service.accept(db, url, host, explicit, seen, [("staff", "staff", _subject(user), LIMIT_STAFF)],
                               _StaffProber(prober), _ThenDeliver(runner), staff_at=func.now(), staff_by=user.id)
    access.audit(db, user, "site_audit.create", row.id)
    db.commit()
    return row, seen is not None


def listing(db: Session) -> list[dict]:
    """Последние проверки сотрудников. Сам результат (сотни килобайт на отчет) не читаем: список опрашивается."""
    audit_service.reap(db)  # служба перезапускалась: честный сбой вместо вечного «идет»
    rows = db.execute(
        select(AuditReport, AppUser.display_name, AppUser.yandex_login)
        .outerjoin(AppUser, AppUser.id == AuditReport.staff_by).where(AuditReport.staff_at.is_not(None))
        .options(defer(AuditReport.result)).order_by(AuditReport.staff_at.desc(), AuditReport.id).limit(LIST_MAX)).all()
    return [view(row, name or login) for row, name, login in rows]


def view(row: AuditReport, by: str | None) -> dict:
    progress = row.progress if row.status == "running" and isinstance(row.progress, dict) else {}
    return {
        "id": str(row.id), "domain": audit_service.display_domain(row.host), "status": row.status,
        "site_status": row.site_status if row.status == "done" else None, "by": by,
        "created_at": audit_service._iso(row.staff_at), "checked_at": audit_service._iso(row.checked_at),
        "pages_checked": progress.get("pages_checked"), "pages_total": progress.get("pages_total"),
        "error": (row.error_code or "internal") if row.status == "failed" else None,
        "pdf": row.status == "done" and row.site_status == "ok",
    }


def pdf(db: Session, user: AppUser, report_id: uuid.UUID, fixes: bool = False) -> bytes:
    """fixes: подробный список правок сайта вместо отчета для клиента."""
    row = db.scalar(select(AuditReport).where(AuditReport.id == report_id, AuditReport.staff_at.is_not(None)))
    if row is None:
        raise AuditError("not_found", 404)
    if row.status != "done" or not row.result:
        raise AuditError("not_ready", 409)
    if row.site_status != "ok":
        raise AuditError("site_unavailable", 409)
    host, day = audit_service.display_domain(row.host), audit_service._iso(row.checked_at)
    summary = audit_checks.summary(row.result, True)
    pages = audit_checks.pages(row.result, True)
    if not fixes and "activity" not in row.result:
        # до 25.12.2026 публикации не считали, а правки сайта клиенту до оплаты не даем
        raise AuditError("old_report", 409)
    if fixes:
        content = audit_sales_pdf.render(host, day, audit_checks.full(row.result), summary, pages)
    else:
        content = audit_offer_pdf.render(host, day, row.result["activity"], summary["counts"],
                                         (pages or {}).get("checked") or 0)
    access.audit(db, user, "site_audit.pdf", row.id)
    db.commit()
    return content
