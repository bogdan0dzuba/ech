"""Переговоры по заявке. Каждое событие содержит состояние после действия.
Текущая связь с проектом определяется последним событием, не дает членства и не меняет
audit_report.client_id. Заявку оставляют на сайте или вносит сотрудник (add).
Свободный текст (заметки, следующий шаг) может назвать человека: он зашифрован, виден только разделу «Заявки», в
журнал не пишется и уходит вместе с заявкой (каскад и функция erase_audit_lead_history).
"""
import os
import re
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
    LargeBinary,
    String,
    cast,
    func,
    select,
)
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.orm import Mapped, Session, mapped_column

from echo_api import (
    access,
    audit_leads,
    audit_service,
    audit_source,
    client_overview,
    crypto,
    domain_moves,
    hidden_projects,
    sales_audit,
)
from echo_api.audit_leads import LeadError
from echo_api.audit_service import AuditError
from echo_api.database import Base
from echo_api.domain_names import shown_host
from echo_api.models import AdminAccess, AppUser, AuditReport, Client, DeletionRequest, PlatformAuditLog, Site, now

MSK = ZoneInfo("Europe/Moscow")
RESULTS = ("no_answer", "callback", "interested", "report_sent", "declined")
REASONS = ("budget", "timing", "no_need", "other_supplier", "not_given")
SOURCES = ("call", "telegram", "referral", "event", "other")  # откуда пришла заявка, которую внес сотрудник
SITE_DAYS, SITE_LIST = 28, 20  # воронка с сайта: проверки без заявки живут 30 дней
NOTE_MAX = 2000
STEP_MAX = 200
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
    step_enc: Mapped[bytes | None] = mapped_column(LargeBinary)  # следующий шаг словами, привязан к заявке
    source: Mapped[str | None] = mapped_column(String(12))  # пусто: заявка с сайта


class SalesNote(Base):
    """Заметка сотрудника по заявке. Меняет и удаляет ее автор."""

    __tablename__ = "sales_note"
    __table_args__ = (Index("ix_sales_note_report", "report_id", "created_at"),)
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    report_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("audit_report.id", ondelete="CASCADE"))
    author_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"))
    body_enc: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


def _plain(blob: bytes | None, bound, field: str) -> str | None:
    """Текст или None: пусто либо ключ не подошел. Из-за одной нечитаемой строки раздел не закрываем."""
    if blob is None:
        return None
    try:
        return crypto.decrypt(blob, bound, "audit", field)
    except crypto.CryptoError:
        return None


def _seal(text: str, bound, field: str) -> bytes:
    try:
        return crypto.encrypt(text, bound, "audit", field)
    except crypto.KeyUnavailable:
        raise LeadError("key_unavailable", 503) from None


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
    # Кому можно поручить заявку. Исключаем уволенных и лишенных раздела.
    grants = select(AdminAccess.user_id).where(AdminAccess.section == "leads")
    ids = db.scalars(select(AppUser.id).where(
        AppUser.disabled_at.is_(None), (AppUser.platform_role == "super_admin") |
        ((AppUser.platform_role == "admin") & AppUser.id.in_(grants))).order_by(AppUser.id))
    return [str(i) for i in ids]


def _names(db: Session, *ids) -> dict[str, str]:
    """Имена для экрана. Почты и логины не отдаем; у вошедшего по почте имя это часть адреса до @, пока он его не
    сменил."""
    wanted = {uuid.UUID(str(i)) for i in ids if i}
    rows = db.execute(select(AppUser.id, AppUser.display_name).where(AppUser.id.in_(wanted))) if wanted else ()
    return {str(uid): name for uid, name in rows if name}


def _notes(db: Session, report_ids) -> dict[uuid.UUID, list[SalesNote]]:
    """{заявка: заметки}, последние сверху."""
    out: dict[uuid.UUID, list[SalesNote]] = {}
    for note in db.scalars(select(SalesNote).where(SalesNote.report_id.in_(report_ids))
                           .order_by(SalesNote.created_at.desc(), SalesNote.id)):
        out.setdefault(note.report_id, []).append(note)
    return out


def _matching(db: Session, q: str) -> list[uuid.UUID]:
    """Поиск по сайту, ответственному и тексту. Заметки и шаги зашифрованы, поэтому сверяем здесь, а не в базе:
    заявок за год хранения немного."""
    needle = q.strip().casefold()
    site = re.sub(r"^(https?://)?(www\.)?", "", needle)
    if "." in (host := re.split(r"[/?#]", site)[0]):
        site = host  # адрес страницы тоже находит сайт; «а/б» это не адрес
    rows = db.execute(select(AuditReport.id, AuditReport.host, SalesEvent.owner_id, SalesEvent.step_enc)
                      .outerjoin(SalesEvent, SalesEvent.id == _latest_id()).where(*_active())).all()
    names = _names(db, *(r.owner_id for r in rows))
    notes = _notes(db, [r.id for r in rows])

    def texts(r):
        yield names.get(str(r.owner_id), "")
        yield _plain(r.step_enc, r.id, "step") or ""
        for note in notes.get(r.id, ()):
            yield _plain(note.body_enc, note.id, "note") or ""

    return [r.id for r in rows if (site and site in audit_service.display_domain(r.host).casefold())
            or any(needle in t.casefold() for t in texts(r))]


def _summary(event: SalesEvent) -> dict:
    return {"step": _plain(event.step_enc, event.report_id, "step"), "source": event.source,
            "revision": str(event.id), "owner_id": str(event.owner_id) if event.owner_id else None,
            "result": event.result, "reason": event.reason,
            "next_on": event.next_on.isoformat() if event.next_on else None}


def site_funnel(db: Session) -> dict:
    """Путь с открытой формы сайта за SITE_DAYS дней, по сайтам, а не по проверкам: один человек проверяет сайт не раз.
    runs: сколько раз проверку запустили, каждое принятое нажатие кнопки это своя строка отчета.
    Пробные заявки команды (is_test) сюда не входят.
    without: кто контакт не оставил и отчет в кабинет не забрал, новые сверху.
    page: с какой страницы echo-ai.tech пришли к форме, последняя известная."""
    lead = func.bool_or(AuditReport.contact_kind.is_not(None))
    shown = func.bool_or((AuditReport.status == "done") & (AuditReport.site_status != "unavailable"))
    claimed, at = func.bool_or(AuditReport.client_id.is_not(None)), func.max(AuditReport.created_at)
    page = func.array_agg(aggregate_order_by(AuditReport.page, AuditReport.created_at.desc())).filter(
        AuditReport.page.is_not(None))
    since = now() - timedelta(days=SITE_DAYS)
    # внесенную вручную узнаем и по журналу: удаление клиента стирает с отчета все поля заявки
    added = select(PlatformAuditLog.object_id).where(PlatformAuditLog.action == "audit_lead.add",
                                                     PlatformAuditLog.created_at > since)
    found = db.execute(select(AuditReport.host, shown, lead, claimed, at, page, func.count()).where(
        AuditReport.staff_at.is_(None), AuditReport.is_test.is_(False),
        func.coalesce(AuditReport.consent_version, "") != audit_leads.MANUAL,
        AuditReport.created_at > since, AuditReport.status.in_(("done", "failed")),
        cast(AuditReport.id, String).not_in(added),
    ).group_by(AuditReport.host).order_by(at.desc())).all()
    quiet = [{"domain": shown_host(host), "at": when.isoformat(), "shown": bool(ok),
              "page": audit_source.name(pages[0]) if pages else None}
             for host, ok, left, taken, when, pages, _ in found if not left and not taken]
    return {"days": SITE_DAYS, "runs": sum(n for *_, n in found), "checked": len(found),
            "shown": sum(bool(ok) for _, ok, *_ in found),
            "leads": sum(left for _, _, left, *_ in found), "without": quiet[:SITE_LIST]}


def index(db: Session, actor: AppUser, status, before, owner, due, result, *, kind=None, q=None) -> dict:
    if not enabled():
        return {"enabled": False}
    audit_service.reap(db)  # служба перезапускалась: «не удалось» вместо вечного «проверяем»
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
        conditions = {"now": SalesEvent.next_on <= today, "overdue": SalesEvent.next_on < today,
                      "today": SalesEvent.next_on == today,
                      "later": SalesEvent.next_on > today, "none": SalesEvent.next_on.is_(None)}
        if due not in conditions:
            raise LeadError("bad_date", 422)
        scope = scope.where(conditions[due])
    if result:
        if result not in RESULTS:
            raise LeadError("bad_result", 422)
        scope = scope.where(SalesEvent.result == result)
    if kind:
        if kind not in ("phone", "telegram"):
            raise LeadError("bad_kind", 422)
        scope = scope.where(AuditReport.contact_kind == kind)
    if q and q.strip():
        scope = scope.where(AuditReport.id.in_(_matching(db, q)))
    page = audit_leads.list_leads(db, status, before, 50, scope=scope)
    ids = [uuid.UUID(item["id"]) for item in page["items"]]
    latest = list(db.scalars(select(SalesEvent).select_from(AuditReport).join(
        SalesEvent, SalesEvent.id == _latest_id()).where(AuditReport.id.in_(ids), *_active())))
    notes = _notes(db, ids)
    return {"enabled": True, "staff": staff, "names": _names(db, *staff, *(e.owner_id for e in latest)),
            "notes": {str(rid): {"count": len(found), "last": _plain(found[0].body_enc, found[0].id, "note")}
                      for rid, found in notes.items()}, "me": str(actor.id), "today": today.isoformat(),
            "summaries": {str(e.report_id): _summary(e) for e in latest}, "site": site_funnel(db),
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
        event.owner_id, event.next_on, event.step_enc = last.owner_id, last.next_on, last.step_enc
        event.source = last.source
        event.result, event.reason = last.result, last.reason
        event.client_id, event.linked_at = last.client_id, last.linked_at
    return event


def stage_changed(db: Session, actor: AppUser, row: AuditReport) -> None:
    """В той же транзакции под блокировкой заявки."""
    if not enabled() or not audit_leads.workable(row) or not row.consent_version or row.consent_version == "off":
        return
    if row.lead_at + timedelta(days=audit_leads.RETENTION_DAYS) <= now():
        raise LeadError("not_found", 404)
    event = _event(db, row, actor, "start" if row.lead_status == "in_work" else "finish")
    event.next_on = event.step_enc = None
    db.add(event)


def _lead(db, report_id):
    if not enabled():
        raise LeadError("not_found", 404)
    row = audit_leads.active_lead(db, report_id)
    if not audit_leads.workable(row) or row.lead_status not in ("in_work", "done"):
        raise LeadError("not_found", 404)
    return row


def detail(db: Session, actor: AppUser, report_id: uuid.UUID) -> dict:
    row = _lead(db, report_id)
    history = list(db.scalars(select(SalesEvent).where(SalesEvent.report_id == row.id).order_by(SalesEvent.id.desc())))
    notes = _notes(db, [row.id]).get(row.id, [])
    staff = _staff(db)
    events = [{**_summary(e), "kind": e.kind, "at": e.created_at.isoformat(),
               "actor_id": str(e.actor_id) if e.actor_id else None} for e in history]
    can_link = "clients" in access.sections_of(db, actor)
    out = {"notes": [{"id": str(n.id), "author_id": str(n.author_id) if n.author_id else None,
                      "at": n.created_at.isoformat(), "edited_at": n.edited_at.isoformat() if n.edited_at else None,
                      "text": _plain(n.body_enc, n.id, "note"), "mine": n.author_id == actor.id} for n in notes],
           "staff": staff, "names": _names(db, *staff, *(x for e in history for x in (e.owner_id, e.actor_id)),
                                           *(n.author_id for n in notes)),
           "events": events, "can_link": can_link, "status": row.lead_status, "lead_at": row.lead_at.isoformat()}
    if can_link:
        query = _projects().add_columns(Site.url).outerjoin(Site, Site.client_id == Client.id)
        if row.client_id is not None:
            query = query.where(Client.id == row.client_id)
        # пустые проекты, которые создались сотрудникам при входе, не клиенты: в списке выбора их нет
        empty = client_overview.empty_staff_ids(db) - {row.client_id, linked_project_id(db, row.id)}
        query = query.where(Client.id.not_in(empty))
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
    _apply(db, actor, report_id, data)
    result = detail(db, actor, report_id)
    db.commit()
    return result


def won(db: Session, actor: AppUser, report_id: uuid.UUID, expected_lead_at: str, revision: str | None,
        project_id: uuid.UUID) -> None:
    """Человек стал клиентом: заявка связана с его новым проектом и обработана. Без commit."""
    row = _apply(db, actor, report_id, {"kind": "link", "expected_lead_at": expected_lead_at, "revision": revision,
                                        "project_id": project_id})
    if row.lead_status == "in_work":
        row.lead_status = "done"
        stage_changed(db, actor, row)
        access.audit(db, actor, "audit_lead.status", row.id, before="in_work", after="done")


def brief(db: Session, report_id: uuid.UUID) -> dict:
    """Что из заявки нужно форме нового клиента. Контакта здесь нет: его показ пишется в журнал отдельно."""
    row = _lead(db, report_id)
    latest = _current(db, row.id)
    if row.client_id is not None:
        raise LeadError("already_client", 409)  # человек сам забрал отчет в свой кабинет
    if latest and latest.client_id:
        raise LeadError("already_linked", 409)
    return {"id": str(row.id), "host": row.host, "lead_at": row.lead_at.isoformat(),
            "revision": str(latest.id) if latest else None,
            "owner_id": str(latest.owner_id) if latest and latest.owner_id else None}


def _apply(db: Session, actor: AppUser, report_id: uuid.UUID, data: dict) -> AuditReport:
    """Одна запись в переговорах под блокировкой заявки, без commit."""
    row = _lead(db, report_id)
    kind = data["kind"]
    if kind in ("link", "unlink") and "clients" not in access.sections_of(db, actor):
        raise LeadError("section_closed", 403)
    # У двух разных обращений без событий может быть одна и та же пустая версия переговоров.
    if data["expected_lead_at"] != row.lead_at.isoformat():
        raise LeadError("lead_changed", 409)
    latest = _current(db, row.id)
    if data["revision"] != (str(latest.id) if latest else None):
        raise LeadError("stale_sale", 409)
    event = _event(db, row, actor, "start" if kind == "reopen" else kind)
    if kind == "reopen":  # закрыли по ошибке или человек вернулся: отказ снимаем, история остается
        if row.lead_status != "done":
            raise LeadError("bad_transition", 409)
        row.lead_status = "in_work"
        event.next_on = event.step_enc = None
        if event.result == "declined":
            event.result = event.reason = None
        access.audit(db, actor, "audit_lead.status", row.id, before="done", after="in_work")
    elif kind in ("link", "unlink"):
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
        step = _text(data["step"], STEP_MAX, "bad_step") if data["step"] else None
        event.step_enc = _seal(step, row.id, "step") if step else None
        if kind == "contact":
            event.result, event.reason = data["result"], data["reason"]
            declined = event.result == "declined"
            if (declined != bool(event.reason) or (declined and (target or step))
                    or (event.result == "callback" and not target)):
                raise LeadError("bad_result", 422)
            if declined:
                row.lead_status = "done"
                access.audit(db, actor, "audit_lead.status", row.id, before="in_work", after="done")
    db.add(event)
    access.audit(db, actor, "audit_lead.sales", row.id)
    db.flush()
    return row


def _text(raw: str, limit: int, error: str) -> str:
    text = raw.replace("\r\n", "\n").strip()
    if len(text) > limit or "\x00" in text or not any(c.isprintable() and not c.isspace() for c in text):
        raise LeadError(error, 422)
    return text


def note(db: Session, actor: AppUser, report_id: uuid.UUID, expected_lead_at: str, text: str | None,
         note_id: uuid.UUID | None = None) -> dict:
    """Добавить заметку, изменить свою или удалить свою (text None). Чужую не меняет никто: под ней другое имя."""
    row = _lead(db, report_id)
    if expected_lead_at != row.lead_at.isoformat():
        raise LeadError("lead_changed", 409)
    if note_id is None:
        item = SalesNote(id=uuid.uuid4(), report_id=row.id, author_id=actor.id)
        db.add(item)
        done = "add"
    else:
        found = db.scalar(select(SalesNote).where(SalesNote.id == note_id, SalesNote.report_id == row.id))
        if found is None:
            raise LeadError("note_not_found", 404)
        item = found
        if item.author_id != actor.id:
            raise LeadError("not_your_note", 403)
        done = "delete" if text is None else "edit"
    if text is None:
        db.delete(item)
    else:
        item.body_enc = _seal(_text(text, NOTE_MAX, "bad_note"), item.id, "note")
        item.edited_at = now() if note_id else None
    access.audit(db, actor, "audit_lead.note", row.id, note_id=str(item.id), done=done)
    db.flush()
    result = detail(db, actor, report_id)
    db.commit()
    return result


def add(db: Session, actor: AppUser, site: str, kind: str, value: str, source: str, prober, runner) -> dict:
    """Заявка от человека, который обратился сам: позвонил, написал, пришел по совету. Срок хранения, показ контакта и
    удаление по отзыву те же, что у заявки с сайта. Сразу в работе у того, кто ее внес.
    Сайт проверяем как для продаж: есть готовый полный отчет команды, берем его, иначе запускаем проверку."""
    if not enabled():
        raise LeadError("not_found", 404)
    url, host, explicit = audit_service.parse_site(site)
    contact = audit_service.normalize_contact(kind, value)
    if contact.startswith("+7") and len(contact) != 12:
        raise LeadError("bad_contact", 422)
    audit_service.maybe_housekeeping(db)

    def prepare() -> tuple[dict, SalesEvent]:
        """Поля заявки и первое событие; журнал запишется той же транзакцией."""
        audit_service._lock(db, "lead_host", host)  # двойное нажатие не заводит вторую заявку
        for other in db.scalars(select(AuditReport).where(AuditReport.host == host, *_active()),
                                execution_options=hidden_projects.SEE):
            # старую заявку с Telegram вести нельзя, поэтому и новой она не мешает
            if audit_leads.workable(other) and (
                    _plain(other.contact_enc, other.id, "contact") or "").casefold() == contact.casefold():
                raise LeadError("lead_exists", 409)
        rid = uuid.uuid4()
        access.audit(db, actor, "audit_lead.add", rid, kind=kind, source=source)
        return dict(id=rid, contact_kind=kind, contact_enc=_seal(contact, rid, "contact"),
                    consent_version=audit_leads.MANUAL, lead_at=now(), lead_status="in_work",
                    is_test=contact == audit_source.TEST_CONTACT), SalesEvent(
                        report_id=rid, kind="start", actor_id=actor.id, owner_id=actor.id, source=source)

    fields, event = prepare()
    try:
        row = audit_service.accept(db, url, host, explicit, sales_audit.ready(db, host), _limits(actor),
                                   sales_audit._StaffProber(prober), runner, also=(event,), **fields)
    except AuditError as exc:
        if exc.extra.get("scope") == "visitor":  # предел самого сотрудника
            raise
        # Сайт сейчас не проверить (очередь, предел домена): человека не теряем, проверку повторят (recheck)
        db.rollback()
        fields, event = prepare()
        row = AuditReport(key_sha256=audit_service.key_hash(audit_service.new_key()), host=host, url=url[:300],
                          status="failed", error_code="busy", finished_at=now(), **fields)
        db.add_all([row, event])
        db.commit()
    return audit_leads.lead_view(row)


def _limits(actor: AppUser) -> list:
    return [("staff", "staff", sales_audit._subject(actor), sales_audit.LIMIT_STAFF)]


def recheck(db: Session, actor: AppUser, report_id: uuid.UUID, expected_lead_at: str, prober, runner) -> dict:
    """Проверить сайт еще раз, если у внесенной вручную заявки нет полного отчета (audit_leads.can_recheck).
    Полный не трогаем: по нему уже могли составить предложение."""
    audit_service.reap(db)  # зависшая проверка не выдается за идущую

    def take() -> AuditReport:
        row = _lead(db, report_id)
        if expected_lead_at != row.lead_at.isoformat():
            raise LeadError("lead_changed", 409)
        if row.consent_version == audit_leads.MANUAL and row.status in sales_audit.ACTIVE:
            raise LeadError("check_running", 409)
        if not audit_leads.can_recheck(row):
            raise LeadError("already_checked", 409)
        return row

    row = take()
    url, host = row.url, row.host
    db.rollback()  # строку отпускаем: сначала лимиты, потом она, иначе встречная проверка из бота нас заблокирует

    def again() -> AuditReport:
        access.audit(db, actor, "audit_lead.recheck", report_id)
        return take()

    return audit_leads.lead_view(audit_service.rerun(
        db, report_id, url, host, sales_audit.ready(db, host), _limits(actor), sales_audit._StaffProber(prober), runner,
        again))


def rewrap_all(db: Session) -> tuple[int, int]:
    """После смены TOKEN_ENC_KEY: заметки и следующие шаги (как audit_service.rewrap_all)."""
    notes = crypto.rewrap_rows(db, select(SalesNote), lambda n: [("body_enc", n.id, "audit", "note")])
    steps = crypto.rewrap_rows(db, select(SalesEvent).where(SalesEvent.step_enc.is_not(None)),
                               lambda e: [("step_enc", e.report_id, "audit", "step")])
    return notes[0] + steps[0], notes[1] + steps[1]


def reports_for_deletion(client_id):
    """Отчет принадлежит проекту или последняя связь заявки подтверждена именно с ним."""
    linked = select(SalesEvent.id).where(SalesEvent.client_id == client_id)
    return select(AuditReport.id).where((AuditReport.client_id == client_id) | (
        AuditReport.client_id.is_(None) & _latest_id().in_(linked)))
