"""Заявка на удаление аккаунта и данных (Issue #195, решение 79, 152-ФЗ). Заявка ничего не удаляет.

Клиент (/api/me/deletion-request): владелец клиента подает заявку (слово «удалить» и свежий вход, не позже 10 минут
назад), видит состояние, отзывает заявку, пока ее не рассмотрели. Участник без роли владельца видит состояние, подать и
отозвать не может. В режиме «поддержка» маршруты закрыты целиком (support.DENIED_GET и проверка в зависимости member).

Админ (/api/admin/deletion-requests): список видит раздел «clients»; решение (одобрить, отклонить) только
super_admin: удаление данных клиентов разрешает владелец платформы (AGENTS.md). Одобрение это только отметка: данные
остаются на месте до отдельного шага исполнения по разрешению владельца по каждой заявке (python -m
echo_api.client_delete, Issue #627). С включенным флагом исполнения (ECHO_CLIENT_DELETE_APPLY=1, по умолчанию
выключен) одобрение сразу отзывает внешние доступы клиента (deletion_revoke, docs/DATA-DELETION.md, раздел 5.1).
В ответах нет логинов, почт и ключей людей: название клиента (может совпадать с именем человека, как в списке
клиентов), даты, статус, краткая пометка админа.
"""
import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictStr
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import access, alerts, deletion_alerts, mfa
from echo_api.admin_routes import Admin, require_admin, require_section, require_super_fresh
from echo_api.api_routes import Current, current
from echo_api.client_delete import execution_enabled
from echo_api.database import get_db
from echo_api.db_locks import person_first
from echo_api.deletion_revoke import Gateways, revoke_all
from echo_api.models import AuditLog, BriefExport, Client, DeletionRequest, now
from echo_api.service_hold import (
    DEADLINE_DAYS,
    DEADLINE_WARNING_WORKING_DAYS,
    DECISION_DAY,
    RESPONSE_WORKING_DAYS,
    due_on,
    processes,
    reason_for,
    working_days_before,
)

WORD = "удалить"
BACKUP_RETENTION_DAYS = 56  # docs/BACKUP.md, «Хранение»: копии старше 56 дней удаляются (prune)
ACTIVE = ("new", "approved")
STATUSES = ("new", "approved", "done", "declined", "withdrawn")
NO_STORE = {"Cache-Control": "no-store"}
MAX_NOTE = 500
MAX_REQUESTS_PER_DAY = 3  # подач в сутки на клиента: цикл «подать, отозвать» не плодит строки и записи журнала
log = logging.getLogger(__name__)


def overdue(row: DeletionRequest, today: date | None = None) -> bool:
    return row.status in ACTIVE and due_on(row.created_at) < (today or datetime.now(UTC).date())


def clean_note(text: str, required: bool) -> str | None:
    note = " ".join(text.split())
    if not note:
        if required:
            raise HTTPException(400, "reason_required")
        return None
    if len(note) > MAX_NOTE:
        raise HTTPException(400, "reason_too_long")
    try:
        note.encode("utf-8")  # одиночный суррогат дал бы 500 в psycopg
    except UnicodeEncodeError:
        raise HTTPException(400, "invalid_reason") from None
    if any(ord(c) < 32 or ord(c) == 127 for c in note):
        raise HTTPException(400, "invalid_reason")
    return note


def client_view(row: DeletionRequest | None) -> dict | None:
    if row is None:
        return None
    return {"status": row.status, "created_at": row.created_at.isoformat(),
            "due_on": due_on(row.created_at).isoformat(),
            "decided_at": row.decided_at.isoformat() if row.decided_at else None,
            "note": row.note if row.status in ("approved", "declined") else None,
            "can_withdraw": row.status == "new"}


def _latest(db: Session, client_id) -> DeletionRequest | None:
    return db.scalar(select(DeletionRequest).where(DeletionRequest.client_id == client_id)
                     .order_by(DeletionRequest.created_at.desc(), DeletionRequest.id).limit(1))


def _reply(db: Session, client_id, status: int = 200) -> JSONResponse:
    return JSONResponse({"request": client_view(_latest(db, client_id)),
                         "response_working_days": RESPONSE_WORKING_DAYS,
                         "backup_retention_days": BACKUP_RETENTION_DAYS}, status_code=status, headers=NO_STORE)


# ------------------------------------------------------------------ клиент

router = APIRouter(prefix="/api/me/deletion-request")


def member(cur: Current = Depends(current)) -> Current:
    if cur.role == "support" or cur.support is not None:
        raise HTTPException(403, "support_forbidden")
    return cur


def owner_fresh(cur: Current = Depends(member), db: Session = Depends(get_db)) -> Current:
    if cur.role != "owner":
        raise HTTPException(403, "owner_only")
    if mfa.fresh_until(db, cur.user, cur.session) is None:
        # заявку подает человек, только что подтвердивший вход; с подключенным TOTP: свежий код (решение 82)
        raise HTTPException(403, "reauth_required")
    return cur


class RequestIn(BaseModel):
    confirm: StrictStr = Field(max_length=64)


@router.get("")
def get_state(cur: Current = Depends(member), db: Session = Depends(get_db)):
    return _reply(db, cur.client.id)


@router.post("")
def create(body: RequestIn, cur: Current = Depends(owner_fresh), db: Session = Depends(get_db)):
    if " ".join(body.confirm.split()).casefold() != WORD:
        raise HTTPException(400, "confirm_required")
    person_first(db, cur.user.id)
    # блокировка строки клиента: две заявки одновременно не пройдут проверку «нет действующей»
    if db.scalar(select(Client.id).where(Client.id == cur.client.id).with_for_update()) is None:
        db.rollback()
        raise HTTPException(403, "no_client")  # клиента только что удалило слияние аккаунтов
    if db.scalar(select(DeletionRequest.id).where(DeletionRequest.client_id == cur.client.id,
                                                  DeletionRequest.status.in_(ACTIVE))) is not None:
        db.rollback()
        raise HTTPException(409, "already_requested")
    since = now() - timedelta(days=1)
    if db.scalar(select(func.count()).select_from(DeletionRequest).where(
            DeletionRequest.client_id == cur.client.id, DeletionRequest.created_at > since)) >= MAX_REQUESTS_PER_DAY:
        db.rollback()
        raise HTTPException(429, "too_many_requests")
    row = DeletionRequest(client_id=cur.client.id, client_ref=str(cur.client.id), requested_by=cur.user.id,
                          status="new", created_at=now())
    try:
        db.add(row)
        db.flush()
        db.add(AuditLog(client_id=cur.client.id, actor_user_id=cur.user.id, actor_role="client",
                        action="deletion.request", object_id=str(row.id), detail={}))
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "already_requested") from None
    return _reply(db, cur.client.id, 201)


@router.delete("")
def withdraw(cur: Current = Depends(owner_fresh), db: Session = Depends(get_db)):
    """Отзыв заявки, пока ее не рассмотрели; как и подача, только со свежим входом (старая, возможно украденная сессия
    не должна молча отменять законное требование). Одобренную онлайн не отозвать (409 not_withdrawable)."""
    row = db.scalar(select(DeletionRequest).where(DeletionRequest.client_id == cur.client.id,
                                                  DeletionRequest.status.in_(ACTIVE)).with_for_update())
    if row is None:
        raise HTTPException(404, "not_found")
    if row.status != "new":
        db.rollback()
        raise HTTPException(409, "not_withdrawable")
    row.status, row.withdrawn_at = "withdrawn", now()
    db.add(AuditLog(client_id=cur.client.id, actor_user_id=cur.user.id, actor_role="client",
                    action="deletion.withdraw", object_id=str(row.id), detail={}))
    db.commit()
    return _reply(db, cur.client.id)


# ------------------------------------------------------------------- админ

admin_router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")


def brief_copies(db: Session, refs) -> dict:
    """Неудаленные производные копии облачного брифа по client_ref (журнал brief_export, решение 87): исполнение
    заявки не закончено, пока у клиента есть выгруженный файл, не отмеченный удаленным у получателя."""
    refs = sorted(set(refs))
    if not refs:
        return {}
    query = (select(BriefExport.client_ref, func.count())
             .where(BriefExport.client_ref.in_(refs), BriefExport.copy_deleted_at.is_(None))
             .group_by(BriefExport.client_ref))
    return dict(db.execute(query).all())


def admin_view(row: DeletionRequest, client_name: str | None, today: date, copies: dict | None = None,
               client_status: str | None = None, at: datetime | None = None, site_off: bool = False) -> dict:
    """Строка заявки для админки. Для действующей заявки: когда наступает `deletion_overdue` (первый день после срока
    ответа), срок решения (18-й день от подачи) и что у клиента стоит и еще работает (`hold`, docs/DATA-DELETION.md,
    раздел 4.1). Названия процессов закрытые коды, подписи на экране. Для одобренной: срок удаления (30 дней от подачи,
    это не срок ответа) и пора ли напоминать о нем, условие то же, что у оповещения `deadline_near`."""
    active = row.status in ACTIVE and row.client_id is not None
    created = row.created_at.astimezone(UTC).date()
    delete_by = created + timedelta(days=DEADLINE_DAYS) if active and row.status == "approved" else None
    near = delete_by is not None and today >= working_days_before(delete_by, DEADLINE_WARNING_WORKING_DAYS)
    hold = None
    if active:
        hold = processes(reason_for(client_status, [(row.status, row.created_at)], at, site_off=site_off))
    return {"id": str(row.id), "number": deletion_alerts.number(row),
            "client_id": str(row.client_id) if row.client_id else None, "client_name": client_name,
            "client_ref": row.client_ref, "status": row.status, "created_at": row.created_at.isoformat(),
            "due_on": due_on(row.created_at).isoformat(), "overdue": overdue(row, today),
            "overdue_from": (due_on(row.created_at) + timedelta(days=1)).isoformat() if row.status == "new" else None,
            "decision_due_on": (created + timedelta(days=DECISION_DAY)).isoformat() if active else None,
            "delete_by": delete_by.isoformat() if delete_by else None,
            "delete_near": near,
            "hold": hold,
            "decided_at": row.decided_at.isoformat() if row.decided_at else None, "note": row.note,
            "brief_copies": (copies or {}).get(row.client_ref, 0),
            # исполнение (Issue #627): итог отзыва доступов только кодами, без токенов и адресов
            "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None, "revoke_state": row.revoke_state,
            "executed_at": row.executed_at.isoformat() if row.executed_at else None}


@admin_router.get("/deletion-requests")
def admin_list(
    status: Annotated[str | None, Query(max_length=16)] = None,
    limit: int = Query(100, ge=1, le=200),
    offset: int = Query(0, ge=0, le=100000),
    admin: Admin = Depends(require_clients),
    db: Session = Depends(get_db),
):
    if status is not None and status not in STATUSES:
        raise HTTPException(422, "bad_status")
    query = (select(DeletionRequest, Client.name, Client.status, Client.site_off_at)
             .outerjoin(Client, Client.id == DeletionRequest.client_id))
    if status:
        query = query.where(DeletionRequest.status == status)
    rows = db.execute(query.order_by(DeletionRequest.created_at.desc(), DeletionRequest.id)
                      .limit(limit).offset(offset)).all()
    counts = dict(db.execute(select(DeletionRequest.status, func.count()).group_by(DeletionRequest.status)).all())
    today = datetime.now(UTC).date()
    copies = brief_copies(db, [r.client_ref for r, _, _, _ in rows])
    return JSONResponse({"counts": {s: counts.get(s, 0) for s in STATUSES},
                         "response_working_days": RESPONSE_WORKING_DAYS,
                         "can_decide": admin.user.platform_role == "super_admin",  # решение принимает только суперадмин
                         "items": [admin_view(r, name, today, copies, st, site_off=off is not None)
                                   for r, name, st, off in rows]}, headers=NO_STORE)


class DecisionIn(BaseModel):
    note: StrictStr = Field("", max_length=1000)


def _decide(db: Session, admin: Admin, request_id: str, new_status: str, note: str | None) -> DeletionRequest:
    try:
        rid = uuid.UUID(request_id)
    except ValueError:
        raise HTTPException(404, "not_found") from None
    row = db.scalar(select(DeletionRequest).where(DeletionRequest.id == rid).with_for_update())
    if row is None:
        raise HTTPException(404, "not_found")
    if row.status != "new":
        db.rollback()
        raise HTTPException(409, "bad_transition")
    if row.client_id is None:
        db.rollback()
        raise HTTPException(409, "client_gone")
    row.status, row.decided_by, row.decided_at, row.note = new_status, admin.user.id, now(), note
    access.audit(db, admin.user, f"deletion.{new_status}", row.id, client_id=str(row.client_id))
    db.add(AuditLog(client_id=row.client_id, actor_user_id=admin.user.id, actor_role="admin",
                    action=f"deletion.{new_status}", object_id=str(row.id), detail={}))
    db.commit()
    return row


def _decided_reply(db: Session, row: DeletionRequest) -> JSONResponse:
    db.refresh(row)
    name, status, off = db.execute(select(Client.name, Client.status, Client.site_off_at)
                                   .where(Client.id == row.client_id)).one()
    return JSONResponse(admin_view(row, name, datetime.now(UTC).date(), brief_copies(db, [row.client_ref]), status,
                                   site_off=off is not None),
                        headers=NO_STORE)


def get_revoke_gateways() -> Gateways:
    """Внешние вызовы отзыва доступов; в тестах подменяются зависимостью FastAPI."""
    return Gateways()


@admin_router.post("/deletion-requests/{request_id}/approve")
def approve(request_id: str, body: DecisionIn, admin: Admin = Depends(require_super_fresh),
            db: Session = Depends(get_db), gateways: Gateways = Depends(get_revoke_gateways)):
    """Одобрение: заявка признана обоснованной. Ничего не удаляет; исполнение отдельным шагом по разрешению.
    С включенным флагом исполнения сразу отзывает внешние доступы клиента (раздел 5.1, шаг 1): отзыв необратим и
    допустим, пока super_admin только владелец. Сбой отзыва не отменяет одобрение: отзыв повторяет команда
    `python -m echo_api.client_delete revoke` до сухого прогона."""
    row = _decide(db, admin, request_id, "approved", clean_note(body.note, required=False))
    rid = row.id
    # до отзыва доступов: он долгий и идет к внешним сервисам, а владелец должен узнать сразу (Issue #1737)
    alerts.send_async(alerts.DELETION_APPROVED_TEXT % (deletion_alerts.number(row),
                                                       alerts.DELETION_REVOKES_TEXT if execution_enabled() else ""))
    if execution_enabled():
        try:
            revoke_all(db, rid, gateways)
        except Exception as e:  # noqa: BLE001 - одобрение зафиксировано; итог отзыва пуст, повтор командой revoke
            db.rollback()
            log.warning("deletion revoke %s failed: %s", rid, type(e).__name__)
    return _decided_reply(db, db.get(DeletionRequest, rid))


@admin_router.post("/deletion-requests/{request_id}/decline")
def decline(request_id: str, body: DecisionIn, admin: Admin = Depends(require_super_fresh),
            db: Session = Depends(get_db)):
    """Отказ с обязательной причиной: ее видит клиент."""
    return _decided_reply(db, _decide(db, admin, request_id, "declined", clean_note(body.note, required=True)))


@admin_router.post("/deletion-requests/{request_id}/reopen")
def reopen(request_id: str, admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db)):
    """Возврат одобренной заявки в рассмотрение (docs/DATA-DELETION.md, раздел 4.2): снимает остановку
    `deletion_approved`, пока исполнения не было. Только суперадмин; в журнале платформы и в журнале
    клиента. Отозванные при одобрении доступы не возвращаются (revoke_state остается историей): клиент подключает их
    заново. Срок ответа считается от подачи, поэтому давняя заявка сразу снова `deletion_overdue`."""
    try:
        rid = uuid.UUID(request_id)
    except ValueError:
        raise HTTPException(404, "not_found") from None
    row = db.scalar(select(DeletionRequest).where(DeletionRequest.id == rid).with_for_update())
    if row is None:
        raise HTTPException(404, "not_found")
    if row.status != "approved":
        db.rollback()
        raise HTTPException(409, "bad_transition")
    if row.client_id is None:
        db.rollback()
        raise HTTPException(409, "client_gone")
    row.status, row.decided_by, row.decided_at, row.note = "new", None, None, None
    access.audit(db, admin.user, "deletion.reopen", row.id, client_id=str(row.client_id))
    db.add(AuditLog(client_id=row.client_id, actor_user_id=admin.user.id, actor_role="admin",
                    action="deletion.reopen", object_id=str(row.id), detail={}))
    db.commit()
    return _decided_reply(db, row)
