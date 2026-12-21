"""Переговоры по заявке аудита. Каждое событие содержит состояние после действия.
Текущая связь с проектом определяется последним событием, не дает членства и не меняет
audit_report.client_id. Имена, адреса, контакты и свободный текст здесь не хранятся.
"""
import os
import uuid
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    func,
    select,
)
from sqlalchemy.orm import Mapped, Session, mapped_column

from echo_api import access, audit_leads, domain_moves
from echo_api.audit_leads import LeadError
from echo_api.database import Base
from echo_api.models import AdminAccess, AppUser, AuditReport, Client, DeletionRequest, Site, now

MSK = ZoneInfo("Europe/Moscow")
RESULTS = ("no_answer", "callback", "interested", "report_sent", "declined")
REASONS = ("budget", "timing", "no_need", "other_supplier", "not_given")
KINDS = ("start", "finish", "plan", "contact", "link", "unlink")


def enabled() -> bool:
    return os.getenv("ECHO_SALES_WORKSPACE") == "on"


class SalesEvent(Base):
    __tablename__ = "sales_event"
    __table_args__ = (
        Index("ix_sales_report_event", "report_id", "id"),
        Index("ix_sales_client", "client_id"),
        CheckConstraint("kind IN %s" % (KINDS,), name="ck_sales_kind"),
        CheckConstraint("result IS NULL OR result IN %s" % (RESULTS,), name="ck_sales_result"),
        CheckConstraint("reason IS NULL OR reason IN %s" % (REASONS,), name="ck_sales_reason"),
        CheckConstraint("(result IS NOT DISTINCT FROM 'declined') = (reason IS NOT NULL)", name="ck_sales_declined"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    report_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("audit_report.id", ondelete="CASCADE"))
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"))
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"))
    client_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("client.id", ondelete="SET NULL"))
    linked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    kind: Mapped[str] = mapped_column(String(12))
    next_on: Mapped[date | None] = mapped_column(Date)
    result: Mapped[str | None] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(String(20))


def _latest_id():
    return (select(func.max(SalesEvent.id)).where(SalesEvent.report_id == AuditReport.id)
            .correlate(AuditReport).scalar_subquery())


def _active():
    return (AuditReport.lead_at > now() - timedelta(days=audit_leads.RETENTION_DAYS),
            AuditReport.contact_enc.is_not(None), AuditReport.consent_version.not_in(("", "off")))


def _projects():
    deleting = select(DeletionRequest.id).where(DeletionRequest.client_id == Client.id,
                                                DeletionRequest.status.in_(("new", "approved"))).exists()
    return select(Client.id).where(Client.status.is_distinct_from("deleted"), ~deleting,
                                   ~domain_moves.is_unissued(Client.id))


def lock_project(db: Session, project_id: uuid.UUID, *, external_only: bool = False) -> bool:
    # Выдача и отмена тоже блокируют целевую карточку. Проверяем журнал отдельным
    # запросом после ожидания блокировки, чтобы видеть уже принятое решение.
    if not db.scalar(select(Client.id).where(Client.id == project_id).with_for_update()):
        return False
    query = _projects().where(Client.id == project_id)
    if external_only:
        query = query.where(Client.internal.is_(False))
    return db.scalar(query) is not None


def linked_project_id(db: Session, report_id: uuid.UUID) -> uuid.UUID | None:
    if not enabled():
        return None
    return db.scalar(select(SalesEvent.client_id).select_from(AuditReport)
                     .join(SalesEvent, SalesEvent.id == _latest_id())
                     .where(AuditReport.id == report_id, *_active(), SalesEvent.client_id.in_(_projects()),
                            AuditReport.client_id.is_(None) | (AuditReport.client_id == SalesEvent.client_id)))


def _staff(db: Session) -> list[str]:
    # Без каталога команды, имен, почты и логинов. Исключаем уволенных и лишенных раздела.
    grants = select(AdminAccess.user_id).where(AdminAccess.section == "leads")
    ids = db.scalars(select(AppUser.id).where(
        AppUser.disabled_at.is_(None), (AppUser.platform_role == "super_admin") |
        ((AppUser.platform_role == "admin") & AppUser.id.in_(grants))).order_by(AppUser.id))
    return [str(i) for i in ids]


def _summary(event: SalesEvent) -> dict:
    return {"revision": str(event.id), "owner_id": str(event.owner_id) if event.owner_id else None,
            "result": event.result, "reason": event.reason,
            "next_on": event.next_on.isoformat() if event.next_on else None}


def index(db: Session, actor: AppUser, status, before, owner, due, result) -> dict:
    if not enabled():
        return {"enabled": False}
    staff = _staff(db)
    today = now().astimezone(MSK).date()
    # Отбор до пагинации. В списке и счетчиках одна и та же область данных.
    scope = (select(AuditReport.id).outerjoin(SalesEvent, SalesEvent.id == _latest_id()).where(*_active()))
    if owner:
        if owner == "none":
            scope = scope.where(SalesEvent.owner_id.is_(None) |
                                SalesEvent.owner_id.not_in([uuid.UUID(x) for x in staff]))
        elif owner in staff:
            scope = scope.where(SalesEvent.owner_id == uuid.UUID(owner))
        else:
            raise LeadError("bad_owner", 422)
    if due:
        conditions = {"overdue": SalesEvent.next_on < today, "today": SalesEvent.next_on == today,
                      "later": SalesEvent.next_on > today, "none": SalesEvent.next_on.is_(None)}
        if due not in conditions:
            raise LeadError("bad_date", 422)
        scope = scope.where(conditions[due])
    if result:
        if result not in RESULTS:
            raise LeadError("bad_result", 422)
        scope = scope.where(SalesEvent.result == result)
    page = audit_leads.list_leads(db, status, before, 50, scope=scope)
    ids = [uuid.UUID(item["id"]) for item in page["items"]]
    latest = db.scalars(select(SalesEvent).select_from(AuditReport)
                        .join(SalesEvent, SalesEvent.id == _latest_id()).where(AuditReport.id.in_(ids), *_active()))
    return {"enabled": True, "staff": staff, "me": str(actor.id), "today": today.isoformat(),
            "summaries": {str(e.report_id): _summary(e) for e in latest},
            "page": {**page, "counts": audit_leads.counts(db, scope=scope),
                     "retention_days": audit_leads.RETENTION_DAYS,
                     "revoke_working_days": audit_leads.REVOKE_WORKING_DAYS}}


def _current(db, report_id):
    return db.scalar(select(SalesEvent).where(SalesEvent.report_id == report_id)
                     .order_by(SalesEvent.id.desc()).limit(1))


def _event(db: Session, row: AuditReport, actor: AppUser, kind: str) -> SalesEvent:
    last = _current(db, row.id)
    event = SalesEvent(report_id=row.id, kind=kind, actor_id=actor.id, owner_id=actor.id)
    if last:
        event.owner_id, event.next_on = last.owner_id, last.next_on
        event.result, event.reason = last.result, last.reason
        event.client_id, event.linked_at = last.client_id, last.linked_at
    return event


def stage_changed(db: Session, actor: AppUser, row: AuditReport) -> None:
    """В той же транзакции под блокировкой заявки. Старые контакты Telegram не расширяем."""
    if not enabled() or row.contact_kind != "phone" or not row.consent_version or row.consent_version == "off":
        return
    if row.lead_at + timedelta(days=audit_leads.RETENTION_DAYS) <= now():
        raise LeadError("not_found", 404)
    event = _event(db, row, actor, "start" if row.lead_status == "in_work" else "finish")
    event.next_on = None
    db.add(event)


def _phone(db, report_id):
    if not enabled():
        raise LeadError("not_found", 404)
    row = audit_leads.active_lead(db, report_id)
    if row.contact_kind != "phone" or row.lead_status not in ("in_work", "done"):
        raise LeadError("not_found", 404)
    return row


def detail(db: Session, actor: AppUser, report_id: uuid.UUID) -> dict:
    row = _phone(db, report_id)
    history = db.scalars(select(SalesEvent).where(SalesEvent.report_id == row.id).order_by(SalesEvent.id.desc()))
    events = [{**_summary(e), "kind": e.kind, "at": e.created_at.isoformat(),
               "actor_id": str(e.actor_id) if e.actor_id else None} for e in history]
    can_link = "clients" in access.sections_of(db, actor)
    out = {"events": events, "can_link": can_link, "status": row.lead_status, "lead_at": row.lead_at.isoformat()}
    if can_link:
        query = _projects().add_columns(Site.url).outerjoin(Site, Site.client_id == Client.id)
        if row.client_id is not None:
            query = query.where(Client.id == row.client_id)
        choices = []
        for cid, url in db.execute(query.order_by(Site.url, Client.id)):
            try:
                host = urlsplit(url or "").hostname
            except ValueError:
                host = None
            choices.append({"id": str(cid), "domain": host})
        current = linked_project_id(db, row.id)
        out.update(projects=choices, project_id=str(current) if current else None)
    return out


def record(db: Session, actor: AppUser, report_id: uuid.UUID, data: dict) -> dict:
    row = _phone(db, report_id)
    kind = data["kind"]
    if kind in ("link", "unlink") and "clients" not in access.sections_of(db, actor):
        raise LeadError("section_closed", 403)
    # У двух разных обращений без событий может быть одна и та же пустая версия переговоров.
    if data["expected_lead_at"] != row.lead_at.isoformat():
        raise LeadError("lead_changed", 409)
    latest = _current(db, row.id)
    if data["revision"] != (str(latest.id) if latest else None):
        raise LeadError("stale_sale", 409)
    event = _event(db, row, actor, kind)
    if kind in ("link", "unlink"):
        if kind == "link":
            project_id = data["project_id"]
            if row.client_id is not None and row.client_id != project_id:
                raise LeadError("project_unavailable", 409)
            if not lock_project(db, project_id):
                raise LeadError("project_unavailable", 409)
            if event.client_id is not None:
                raise LeadError("already_linked", 409)
            event.client_id, event.linked_at = project_id, now()
        else:
            if event.client_id is None:
                raise LeadError("stale_sale", 409)
            event.client_id = event.linked_at = None
    else:
        if row.lead_status != "in_work":
            raise LeadError("bad_transition", 409)
        if str(data["owner_id"]) not in _staff(db):
            raise LeadError("bad_owner", 422)
        event.owner_id = data["owner_id"]
        target = data["next_on"]
        if target and not (now().astimezone(MSK).date() <= target <
                           (row.lead_at + timedelta(days=audit_leads.RETENTION_DAYS)).astimezone(MSK).date()):
            raise LeadError("bad_next_date", 422)
        event.next_on = target
        if kind == "contact":
            event.result, event.reason = data["result"], data["reason"]
            declined = event.result == "declined"
            if declined != bool(event.reason) or (declined and target) or (event.result == "callback" and not target):
                raise LeadError("bad_result", 422)
            if declined:
                row.lead_status = "done"
                access.audit(db, actor, "audit_lead.status", row.id, before="in_work", after="done")
    db.add(event)
    access.audit(db, actor, "audit_lead.sales", row.id)
    db.flush()
    result = detail(db, actor, report_id)
    db.commit()
    return result


def reports_for_deletion(client_id):
    """Отчет принадлежит проекту или последняя связь заявки подтверждена именно с ним."""
    linked = select(SalesEvent.id).where(SalesEvent.client_id == client_id)
    return select(AuditReport.id).where((AuditReport.client_id == client_id) | (
        AuditReport.client_id.is_(None) & _latest_id().in_(linked)))
