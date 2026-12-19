"""Право на работу по одному проекту. Не выдает членство и не меняет ни тариф, ни платежи."""
import logging
import os
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import service_hold
from echo_api import service_package as sp
from echo_api.finance.finance_db import covers_service, has_payment_history
from echo_api.models import Client, ServicePackage

log = logging.getLogger(__name__)


def enforcing() -> bool:
    """До сверки с действующими проектами только наблюдаем. Опечатка не отключает защиту."""
    return os.getenv("ECHO_PAID_ACCESS", "observe").strip().lower() != "observe"


def domain_locked(db: Session, client: Client) -> bool:
    """Платная история остается на исходном домене после паузы, отмены платежа и закрытия пакета."""
    if client.internal or not enforcing():
        return False
    paid = select(ServicePackage.id).where(ServicePackage.client_id == client.id, ServicePackage.kind == "paid")
    return db.scalar(paid.limit(1)) is not None or has_payment_history(db, client.id)


def _reason(db: Session, client_id, on: date, *, delivery: bool, lock: bool = False,
            setup: bool = False) -> str | None:
    if service_hold.service_hold(db, client_id) is not None:
        return "service_hold"
    internal = db.scalar(select(Client.internal).where(Client.id == client_id))
    if internal is None:
        return "missing_project"
    if internal:
        return None
    pkg = sp.open_package(db, client_id)
    if pkg is None or pkg.kind != "paid":
        return "paid_package_required"
    if on < pkg.started_on:
        if not setup:
            return "not_started"
        # Покрыт первый день, но дата фактического получения должна быть не позже сегодняшней.
        return None if covers_service(db, pkg, pkg.started_on, on, lock=lock) else "payment_required"
    last = sp.last_day(pkg)
    if not covers_service(db, pkg, min(on, last), on, lock=lock):
        return "payment_required"
    if on <= last:
        return None
    # B14.3: после срока разрешена только сдача остатка полностью оплаченного пакета.
    if delivery and sp.remaining_of(db, pkg, at=on) > 0:
        return None
    return "ended"


def paid_access(db: Session, client_id) -> bool:
    """Право владельца действующего проекта добавить еще один сайт."""
    return _reason(db, client_id, sp.today(), delivery=False, lock=True) is None


def invitation_access(db: Session, client_id) -> bool:
    """Предоплата открывает настройку до старта, но не производство и не создание других проектов."""
    return _reason(db, client_id, sp.today(), delivery=False, lock=True, setup=True) is None


def project_state(db: Session, client_id) -> str:
    """Короткое пояснение для владельца сайта. Полномочия на действие проверяются заново при запуске."""
    on = sp.today()
    # До старта обещаем начало работ только при действующей предоплате первого дня, как для приглашения.
    reason = _reason(db, client_id, on, delivery=True, setup=True)
    if reason is None:
        pkg = sp.open_package(db, client_id)
        if pkg and (on < pkg.started_on or on > sp.last_day(pkg)):
            if not db.scalar(select(Client.internal).where(Client.id == client_id)):
                return "scheduled" if on < pkg.started_on else "finishing"
        return "enabled"
    return {"paid_package_required": "setup", "payment_required": "awaiting_payment",
            "ended": "completed"}.get(reason, "paused")


def allows(db: Session, client_id, operation: str, *, on: date | None = None) -> bool:
    """Проверка на границе каждой операции. В журнал не попадают контакты, тариф и суммы."""
    reason = _reason(db, client_id, on or sp.today(), delivery=operation in {
        "topics", "strategy", "approve", "generate", "import", "publish", "merge",
    })
    if reason is None:
        return True
    block = enforcing()
    log.info("work_access project=%s operation=%s reason=%s enforced=%s", client_id, operation, reason, block)
    return not block


def preview(db: Session, on: date) -> dict:
    """Сверка перед включением. Только счетчики, без имен, контактов и сумм."""
    from collections import Counter

    from sqlalchemy import func

    from echo_api.models import AccessGrant

    reasons = Counter()
    for cid in db.scalars(select(Client.id)):
        reason = _reason(db, cid, on, delivery=True)
        reasons[reason or "allowed"] += 1
    old = db.scalar(select(func.count()).select_from(AccessGrant).where(
        AccessGrant.kind == "client_invite", AccessGrant.used_at.is_(None),
        AccessGrant.invited_client_id.is_(None), AccessGrant.expires_at > func.now()))
    return {"day": on.isoformat(), "enforcing": enforcing(), "projects": dict(reasons),
            "unlinked_invites": old}


if __name__ == "__main__":
    import json

    from sqlalchemy import text

    from echo_api.database import session_factory

    with session_factory()() as session:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        print(json.dumps(preview(session, sp.today()), sort_keys=True))
