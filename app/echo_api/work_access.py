"""Право на работу по одному проекту. Не выдает членство и не меняет ни тариф, ни платежи."""
import logging
import os
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import service_hold
from echo_api import service_package as sp
from echo_api.finance.finance_db import covers_service
from echo_api.models import Client

log = logging.getLogger(__name__)


def enforcing() -> bool:
    """До сверки с действующими проектами только наблюдаем. Опечатка не отключает защиту."""
    return os.getenv("ECHO_PAID_ACCESS", "observe").strip().lower() != "observe"


def _reason(db: Session, client_id, on: date, *, delivery: bool) -> str | None:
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
        return "not_started"
    last = sp.last_day(pkg)
    if not covers_service(db, pkg, min(on, last), on, lock=not delivery):
        return "payment_required"
    if on <= last:
        return None
    # B14.3: после срока разрешена только сдача остатка полностью оплаченного пакета.
    if delivery and sp.remaining_of(db, pkg, at=on) > 0:
        return None
    return "ended"


def paid_access(db: Session, client_id) -> bool:
    """Для нового приглашения остаток прошлого договора не открывает кабинет."""
    return _reason(db, client_id, sp.today(), delivery=False) is None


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
