"""Резервирование домена до выдачи. Источник состояния — те же события, что записывает сотрудник."""
import hashlib
import uuid

from sqlalchemy import String, cast, select
from sqlalchemy.orm import Session, aliased

from echo_api.models import Membership, PlatformAuditLog

PREPARE = "domain_move.prepare"
ACTIVATE = "domain_move.activate"
CANCEL = "domain_move.cancel"


def digest(*parts):
    return hashlib.sha256("\0".join(str(p) for p in parts).encode()).hexdigest()


def open_preparations():
    closed = aliased(PlatformAuditLog)
    finished = select(closed.id).where(closed.object_id == PlatformAuditLog.object_id,
                                       closed.action.in_((ACTIVATE, CANCEL))).exists()
    return select(PlatformAuditLog).where(PlatformAuditLog.action == PREPARE, ~finished)


def reservations(db, owner_id, *, exclude=None):
    # Когда у исходного проекта уже другой владелец, прежнему не занимаем домен и место.
    # Саму подготовку не переносим и не отменяем. Отсутствие владельца не доказывает его смену.
    owners = select(Membership.user_id).where(
        cast(Membership.client_id, String) == PlatformAuditLog.detail["client_id"].as_string(),
        Membership.role == "owner")
    query = open_preparations().where(
        PlatformAuditLog.detail["owner_id"].as_string() == str(owner_id),
        ~owners.exists() | owners.where(Membership.user_id == owner_id).exists())
    if exclude is not None:
        query = query.where(PlatformAuditLog.object_id != str(exclude))
    return list(db.scalars(query))


def open_for(db: Session, client_id) -> bool:
    """Идет ли переход: проект в нем исходный или новый."""
    return any(str(client_id) in (e.object_id, e.detail.get("client_id")) for e in db.scalars(open_preparations()))


def is_unissued(column):
    """SQL-условие для списков. Отмена освобождает домен, но не превращает карточку в действующий сайт."""
    event = aliased(PlatformAuditLog)
    target = cast(column, String)
    prepared = select(event.id).where(event.object_id == target, event.action == PREPARE).exists()
    activated = select(event.id).where(event.object_id == target, event.action == ACTIVATE).exists()
    return prepared & ~activated


def unissued_ids(db: Session, client_id=None) -> dict[uuid.UUID, str]:
    query = select(PlatformAuditLog.object_id, PlatformAuditLog.action).where(
        PlatformAuditLog.action.in_((PREPARE, CANCEL, ACTIVATE)))
    if client_id is not None:
        query = query.where(PlatformAuditLog.object_id == str(client_id))
    states = {}
    for target, action in db.execute(query.order_by(PlatformAuditLog.id)):
        if action == ACTIVATE:
            states.pop(uuid.UUID(target), None)
        else:
            states[uuid.UUID(target)] = "pending" if action == PREPARE else "cancelled"
    return states


def unissued(db: Session, client_id) -> str | None:
    return unissued_ids(db, client_id).get(client_id)
