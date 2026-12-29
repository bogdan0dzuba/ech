"""Раздел finance. Регистрация и аннулирование фактов затрат не двигают деньги."""
import hashlib
import re

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import access
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.finance import costs, payments, reports
from echo_api.finance.cost_models import COST_KINDS, MODEL_KINDS, SiteCost
from echo_api.finance.models import FinCategory, FinTransaction, on_shown_account
from echo_api.finance.payment_routes import MAX_AMOUNT_MINOR, _client, _date, _uuid, require_finance_fresh
from echo_api.models import now

router = APIRouter(prefix="/api/admin/finance", dependencies=[Depends(require_admin)])
require_finance = require_section("finance")
SHARED_COST_LOCK = 1_052_001  # общие затраты без проекта, второй ключ — дата
STATEMENT_GAP_DAYS = 3  # от пятницы до понедельника, в обе стороны


class CostIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: StrictStr | None = None
    fin_transaction_id: StrictStr | None = None
    operation_key: StrictStr = Field(min_length=4, max_length=120)
    confirm_similar: StrictBool = False
    kind: StrictStr
    occurred_on: StrictStr
    amount_minor: StrictInt = Field(gt=0, le=MAX_AMOUNT_MINOR)
    model_name: StrictStr | None = None
    tokens_in: StrictInt | None = Field(None, ge=0, le=2_147_483_647)
    tokens_out: StrictInt | None = Field(None, ge=0, le=2_147_483_647)


class CostMatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    existing_cost_id: StrictStr
    fin_transaction_id: StrictStr


@router.get("/profitability")
def overview(month: str = Query("", max_length=7), by_articles: bool = False,
             admin: Admin = Depends(require_finance), db: Session = Depends(get_db)):
    today = payments.today()
    try:
        period = reports.parse_period(month or today.strftime("%Y-%m"))
    except ValueError:
        raise HTTPException(400, "invalid_month") from None
    if period.kind != "month" or period.start > today:
        raise HTTPException(400, "invalid_month")
    return costs.profitability(db, period.start, min(today, period.end), today, by_articles)


def _similar_costs(cost: SiteCost):
    gap = STATEMENT_GAP_DAYS * payments.ONE_DAY
    return select(SiteCost.occurred_on).where(
        SiteCost.client_id == cost.client_id,
        SiteCost.occurred_on.between(cost.occurred_on - gap, cost.occurred_on + gap),
        SiteCost.amount_minor == cost.amount_minor, SiteCost.voided_at.is_(None),
    )


def _new_cost(db, body: CostIn) -> SiteCost:
    day = _date(body.occurred_on, "invalid_cost_date")
    if day > payments.today():
        raise HTTPException(400, "invalid_cost_date")
    if body.kind not in COST_KINDS or (body.kind == "claude") != (body.client_id is None):
        raise HTTPException(400, "invalid_cost_scope")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{3,119}", body.operation_key):
        raise HTTPException(400, "invalid_operation_key")
    if body.kind in MODEL_KINDS:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,79}", body.model_name or ""):
            raise HTTPException(400, "invalid_model")
    elif any(value is not None for value in (body.model_name, body.tokens_in, body.tokens_out)):
        raise HTTPException(400, "invalid_model")
    client = _client(db, body.client_id, lock=True) if body.client_id is not None else None
    if client and client.status == "deleted":
        raise HTTPException(409, "client_deleted")
    cost = SiteCost(client_id=client.id if client else None, occurred_on=day, amount_minor=body.amount_minor,
                    kind=body.kind, operation_hash=hashlib.sha256(body.operation_key.lower().encode()).hexdigest(),
                    model_name=body.model_name, tokens_in=body.tokens_in, tokens_out=body.tokens_out)
    # У общей подписки нет блокировки проекта. Берем ключи по возрастанию.
    # При разнице до трех дней интервалы пересекутся независимо от порядка ввода.
    if client is None:
        first = day.toordinal()
        for key in range(first, first + STATEMENT_GAP_DAYS + 1):
            db.execute(select(func.pg_advisory_xact_lock(SHARED_COST_LOCK, key)))
    if body.fin_transaction_id is None and not body.confirm_similar:
        # Два документа без выписки сравниваем только в один день.
        similar = _similar_costs(cost).where(or_(SiteCost.occurred_on == day, SiteCost.fin_transaction_id.is_not(None)))
        if db.scalar(similar.limit(1)) is None:
            return cost
        # Уникальный номер нельзя подтвердить повторно, даже если исходный документ аннулирован.
        if db.scalar(select(SiteCost.id).where(SiteCost.operation_hash == cost.operation_hash)) is not None:
            raise HTTPException(409, "duplicate_cost")
        raise HTTPException(409, "similar_cost")
    return cost


@router.post("/costs")
def record(body: CostIn | CostMatch, admin: Admin = Depends(require_finance_fresh), db: Session = Depends(get_db)):
    existing = isinstance(body, CostMatch)
    if existing:
        cost = db.scalar(select(SiteCost).where(SiteCost.id == _uuid(body.existing_cost_id)).with_for_update())
        if not cost or cost.voided_at or cost.fin_transaction_id is not None:
            raise HTTPException(409, "cost_mismatch")
    else:
        cost = _new_cost(db, body)
    if body.fin_transaction_id is not None:
        tid = _uuid(body.fin_transaction_id, "transaction_not_found")
        tx = db.scalar(select(FinTransaction).where(FinTransaction.id == tid, on_shown_account()).with_for_update())
        category = db.get(FinCategory, tx.category_id) if tx and tx.category_id else None
        if tid in costs.hidden_operations(db) or not costs.matches(cost, tx, category):
            raise HTTPException(409, "cost_mismatch")
        if not existing:
            used = select(SiteCost.id).where(SiteCost.fin_transaction_id == tid, SiteCost.voided_at.is_(None))
            if db.scalar(used.limit(1)) is not None:
                raise HTTPException(409, "duplicate_cost")
            # Удерживаем блокировки проекта (или даты общей подписки) и операции выписки.
            # Точное совпадение требует привязки даже при наличии документов за соседние дни.
            documents = _similar_costs(cost).where(SiteCost.fin_transaction_id.is_(None))
            matching_day = db.scalar(documents.order_by((SiteCost.occurred_on == cost.occurred_on).desc()).limit(1))
            if matching_day == cost.occurred_on:
                raise HTTPException(409, "cost_link_required")
            if matching_day is not None and not body.confirm_similar:
                raise HTTPException(409, "similar_cost")
        cost.fin_transaction_id = tid
    db.add(cost)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        if (getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)) == "23505":
            raise HTTPException(409, "duplicate_cost") from None
        raise
    access.audit(db, admin.user, "cost.link" if existing else "cost.create", cost.id,
                 linked=cost.fin_transaction_id is not None)
    db.commit()
    return {"id": str(cost.id)}


@router.post("/costs/{cost_id}/void")
def void(cost_id: str, admin: Admin = Depends(require_finance_fresh), db: Session = Depends(get_db)):
    cost = db.scalar(select(SiteCost).where(SiteCost.id == _uuid(cost_id)).with_for_update())
    if not cost:
        raise HTTPException(404, "not_found")
    if cost.voided_at:
        raise HTTPException(409, "cost_voided")
    cost.voided_at = now()
    access.audit(db, admin.user, "cost.void", cost.id)
    db.commit()
    return {"id": str(cost.id)}
