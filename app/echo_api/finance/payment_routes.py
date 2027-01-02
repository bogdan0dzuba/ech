"""Статусы клиентов и ручные оплаты (/api/admin/finance/clients, /payments, /reconciliation; docs/ADMIN.md, 4а).

Issue #93. Все маршруты только раздела «finance» (у admin закрыт по умолчанию, решение 52).
Платежных интеграций и списаний нет: админ вносит факт оплаты руками.
Журнал платформы: client.status, payment.create, payment.void, payment.link; только id и флаги, без сумм (журнал
видит и admin без раздела «finance»).
"""
import re
import unicodedata
import uuid
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import access, client_overview, domain_moves, hidden_projects
from echo_api import service_package as sp
from echo_api.admin_routes import Admin, fresh_until, require_admin, require_section
from echo_api.database import get_db
from echo_api.finance import commerce
from echo_api.finance import payments as pay
from echo_api.finance.models import ClientPayment, FinTransaction, on_shown_account, visible
from echo_api.models import Client, Membership, PlatformAuditLog, now

router = APIRouter(prefix="/api/admin/finance", dependencies=[Depends(require_admin)])
require_finance = require_section("finance")

MAX_AMOUNT_MINOR = 10**12  # 10 млрд рублей: больше это опечатка, а не оплата
MAX_PERIOD_DAYS = 1100  # около трех лет вперед
EARLIEST = date(2020, 1, 1)
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")  # только ASCII-цифры
_CURRENCY = re.compile(r"[A-Z]{3}")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")  # перевод строки и табуляция в заметке допустимы
_CONTROL_LINE = re.compile(r"[\x00-\x1f\x7f]")


def require_finance_fresh(admin: Admin = Depends(require_finance)) -> Admin:
    """Изменение денег и статусов: только с открытым разделом «finance»."""
    if fresh_until(admin.session) is None:
        raise HTTPException(403, "reauth_required")
    return admin


class StatusIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: StrictStr


class PaymentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount_minor: StrictInt  # копейки целым числом: дробное и строка отвергаются, не округляются
    currency: StrictStr = "RUB"
    paid_on: StrictStr
    period_from: StrictStr
    period_to: StrictStr
    product_label: StrictStr | None = Field(None, max_length=200)
    note: StrictStr = Field("", max_length=2000)
    fin_transaction_id: StrictStr | None = None
    confirm_other_project: StrictBool = False
    allow_overlap: StrictBool = False  # пересечение периодов допускается только после явного подтверждения


class VoidIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: StrictStr


class LinkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    transaction_id: StrictStr


def _uuid(raw: str, error: str = "not_found") -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except (ValueError, AttributeError, TypeError):
        raise HTTPException(404, error) from None


def _date(raw: str, error: str) -> date:
    if not _DATE.fullmatch(raw):
        raise HTTPException(400, error)
    try:
        day = date.fromisoformat(raw)
    except ValueError:
        raise HTTPException(400, error) from None
    if day < EARLIEST or day.year > 2100:
        raise HTTPException(400, error)
    return day


def _unsafe(text: str, allowed: str = "") -> bool:
    """Управляющие (Cc, в том числе C1) и форматные (Cf: смена направления текста U+202E, невидимые) символы
    искажают строку в админке. Допустимы только перечисленные в allowed (перевод строки и табуляция в заметке)."""
    return any(ch not in allowed and unicodedata.category(ch) in ("Cc", "Cf") for ch in text)


def _line(raw: str | None, limit: int, error: str) -> str:
    text = " ".join((raw or "").split())
    if len(text) > limit or _CONTROL_LINE.search(text) or _unsafe(text):
        raise HTTPException(400, error)
    return text


def _client(db: Session, client_id: str, lock: bool = False) -> Client:
    """lock: действия с деньгами одного клиента идут по очереди. key_share: чтение банка держит операции и ссылается на
    клиента (`bank_sync._imports`), а оплата после клиента ждет операцию: с FOR UPDATE они встречались (Issue #2134)."""
    query = select(Client).where(Client.id == _uuid(client_id)).execution_options(populate_existing=True)
    client = db.scalar(query.with_for_update(key_share=True) if lock else query)
    if client is None:
        raise HTTPException(404, "not_found")
    return client


def _transaction_for(db: Session, raw: str, client_id: uuid.UUID, exclude_payment: uuid.UUID | None = None):
    """Операция, которую можно связать с оплатой этого клиента. Блокируется до конца транзакции."""
    tx = db.scalar(select(FinTransaction).where(
        FinTransaction.id == _uuid(raw, "transaction_not_found"), on_shown_account()).with_for_update())
    if tx is None:
        raise HTTPException(404, "transaction_not_found")
    if tx.deleted_at is not None:
        raise HTTPException(409, "transaction_deleted")
    if tx.direction != "in":
        raise HTTPException(409, "transaction_not_income")
    if tx.client_id != client_id:
        raise HTTPException(409, "client_mismatch")  # сначала отметить клиента у операции, потом связывать
    taken = db.scalar(select(ClientPayment.id).where(
        ClientPayment.fin_transaction_id == tx.id, ClientPayment.voided_at.is_(None),
        *([ClientPayment.id != exclude_payment] if exclude_payment else [])))
    if taken is not None:
        raise HTTPException(409, "transaction_taken")
    return tx


def _tx_view(tx: FinTransaction | None) -> dict | None:
    if tx is None:
        return None
    return {"id": str(tx.id), "occurred_on": tx.occurred_on.isoformat(), "amount_minor": tx.amount_minor,
            "currency": tx.currency, "deleted": tx.deleted_at is not None}


def _payment_view(p: ClientPayment, tx: FinTransaction | None) -> dict:
    link = pay.link_of(p, tx)
    return {
        "id": str(p.id), "client_id": str(p.client_id), "amount_minor": p.amount_minor, "currency": p.currency,
        "paid_on": p.paid_on.isoformat(), "period_from": p.period_from.isoformat(),
        "period_to": p.period_to.isoformat(), "product_label": p.product_label, "note": p.note,
        "created_at": p.created_at.isoformat(),
        "voided_at": p.voided_at.isoformat() if p.voided_at else None, "void_reason": p.void_reason,
        "monthly": pay.monthly(p.period_from, p.period_to, p.amount_minor),
        "link": link.state, "transaction": _tx_view(link.transaction),
    }


def _transactions(db: Session, payments) -> dict:
    ids = {p.fin_transaction_id for p in payments if p.fin_transaction_id}
    if not ids:
        return {}
    return {t.id: t for t in db.scalars(select(FinTransaction).where(FinTransaction.id.in_(ids)))}


def _payment_state(periods, last: ClientPayment | None, on: date) -> dict:
    state = pay.state_of(periods, on)
    state["last"] = None if last is None else {
        "amount_minor": last.amount_minor, "currency": last.currency, "paid_on": last.paid_on.isoformat()}
    return state


@router.get("/clients")
def clients(
    limit: int = Query(100, ge=1, le=200),
    offset: int = Query(0, ge=0, le=100000),
    admin: Admin = Depends(require_finance),
    db: Session = Depends(get_db),
):
    """Сводка и список: статус аккаунта, последний заход, оплаченный период, состояние оплаты, последняя сумма.
    Пустых проектов, которые создались сотрудникам при входе, здесь нет, как и в «Клиентах». Проект, по которому
    оплату уже вносили (хотя бы аннулированную), остается: деньги из списка не пропадают."""
    on = pay.today()
    periods = pay.live_periods(db)
    empty = client_overview.empty_staff_ids(db)
    empty -= set(db.scalars(select(ClientPayment.client_id).where(ClientPayment.client_id.in_(empty))))
    every = db.execute(select(Client.id, Client.status).where(Client.id.not_in(empty))).all()
    states = [pay.state_of(periods.get(cid, []), on)["state"] for cid, _ in every]
    summary = {
        "total": len(every),
        "active": sum(1 for _, st in every if st == "active"),
        "status_unset": sum(1 for _, st in every if st is None),
        "paid_now": sum(1 for s in states if s in ("paid", "expiring")),
        "expiring": states.count("expiring"),
        "expired": states.count("expired"),
        "upcoming": states.count("upcoming"),
        "no_data": states.count("no_data"),
        "today": on.isoformat(),
    }
    money, per = commerce.build(db, on)
    summary["commerce"] = money
    rows = db.execute(
        select(Client.id, Client.name, Client.status, Client.status_changed_at, Client.created_at, pay.site_sq(),
               pay.last_login_sq(), Client.test, Client.test_tag, Client.internal)
        .where(Client.id.not_in(empty)).order_by(Client.created_at.desc(), Client.id).limit(limit).offset(offset)).all()
    last = pay.last_payments(db, [r[0] for r in rows]) if rows else {}
    plans = client_overview.plans(db, [r[0] for r in rows])
    return {
        **summary,
        "items": [
            {"id": str(cid), "name": name, "site_url": url, "status": status,
             "status_changed_at": changed.isoformat() if changed else None,
             "created_at": created.isoformat(),
             "last_login_at": login.isoformat() if login else None,  # нет входов: null, «не входил»
             "payment": _payment_state(periods.get(cid, []), last.get(cid), on),
             "commerce": per.get(cid), "plan": plans.get(cid), "test": test,
             "test_tag": tag, "internal": internal}
            for cid, name, status, changed, created, url, login, test, tag, internal in rows
        ],
    }


@router.get("/clients/{client_id}")
def client_card(client_id: str, admin: Admin = Depends(require_finance), db: Session = Depends(get_db)):
    """Карточка: данные клиента, состояние оплаты, история оплат (с аннулированными) и операции для привязки."""
    client = _client(db, client_id)
    on = pay.today()
    history = list(db.scalars(select(ClientPayment).where(ClientPayment.client_id == client.id)
                              .order_by(ClientPayment.period_from.desc(), ClientPayment.created_at.desc())))
    txs = _transactions(db, history)
    last = pay.last_payments(db, [client.id]).get(client.id)
    info = db.execute(select(pay.site_sq(), pay.last_login_sq()).where(Client.id == client.id)).one()
    return {
        "id": str(client.id), "name": client.name, "site_url": info[0], "status": client.status,
        "status_changed_at": client.status_changed_at.isoformat() if client.status_changed_at else None,
        "created_at": client.created_at.isoformat(), "last_login_at": info[1].isoformat() if info[1] else None,
        "payment": _payment_state(pay.live_periods(db, [client.id]).get(client.id, []), last, on),
        "payments": [_payment_view(p, txs.get(p.fin_transaction_id)) for p in history],
        "candidates": [_tx_view(t) for t in pay.candidate_transactions(db, client.id)],
        "commerce": commerce.build(db, on, [client.id])[1].get(client.id),
        "plan": client_overview.plans(db, [client.id]).get(client.id), "test": client.test,
        "test_tag": client.test_tag, "internal": client.internal,
        "today": on.isoformat(),
    }


@router.post("/clients/{client_id}/status")
def set_status(client_id: str, body: StatusIn, admin: Admin = Depends(require_finance_fresh),
               db: Session = Depends(get_db)):
    if body.status not in pay.STATUSES:
        raise HTTPException(400, "invalid_status")
    client = _client(db, client_id, lock=True)
    if client.status == "deleted":  # заглушку после исполнения удаления (Issue #627) экран денег не меняет
        db.rollback()
        raise HTTPException(409, "client_deleted")
    if client.status == body.status:
        db.rollback()
        raise HTTPException(409, "status_unchanged")
    before = client.status
    if before == "closed" and admin.user.platform_role != "super_admin":
        # выход из closed снимает полную остановку клиента (service_hold, #627, 4.2): только super_admin
        db.rollback()
        raise HTTPException(403, "super_admin_only")
    client.status, client.status_changed_at = body.status, now()
    access.audit(db, admin.user, "client.status", client.id, before=before, after=body.status)
    action = {"suspended": "suspend", "closed": "close"}.get(body.status)
    action = action or ("resume" if before in ("suspended", "closed") else None)
    if action:  # история тарифа (решение 945): пауза и завершение этим маршрутом тоже видны, но без причины
        event = sp.record(db, client.id, action, admin.user, sp.open_package(db, client.id), via="status")
        event.created_at = client.status_changed_at
    db.commit()
    return {"id": str(client.id), "status": client.status, "status_changed_at": client.status_changed_at.isoformat()}


def _similar_receipt(db, client_id, paid_on, amount, currency):
    """Ищем совпадения только между карточками одного владельца, включая подготовленные и отмененные."""
    # Один и тот же день и сумма могут одновременно вводиться на двух разных карточках.
    key = f"receipt:{paid_on}:{amount}:{currency}"
    db.execute(select(func.pg_advisory_xact_lock(1047, func.hashtext(key))))
    other = set(db.scalars(select(ClientPayment.client_id).where(
        ClientPayment.client_id != client_id, ClientPayment.voided_at.is_(None),
        ClientPayment.paid_on == paid_on, ClientPayment.amount_minor == amount, ClientPayment.currency == currency),
        execution_options=hidden_projects.SEE))
    if not other:
        return False
    ids = other | {client_id}
    owners = {cid: set() for cid in ids}
    for cid, uid in db.execute(select(Membership.client_id, Membership.user_id).where(
            Membership.client_id.in_(ids), Membership.role == "owner"), execution_options=hidden_projects.SEE):
        owners[cid].add(str(uid))
    # После выдачи приоритет у фактического владельца, прежнего владельца сюда не подмешиваем.
    pending = set(domain_moves.unissued_ids(db)).intersection(ids)
    if pending:
        for target, info in db.execute(select(PlatformAuditLog.object_id, PlatformAuditLog.detail).where(
                PlatformAuditLog.action == domain_moves.PREPARE,
                PlatformAuditLog.object_id.in_([str(cid) for cid in pending]))):
            if info.get("owner_id"):
                owners[uuid.UUID(target)].add(info["owner_id"])
    return any(owners[client_id] & owners[cid] for cid in other)


@router.post("/clients/{client_id}/payments")
def create_payment(client_id: str, body: PaymentIn, admin: Admin = Depends(require_finance_fresh),
                   db: Session = Depends(get_db)):
    """Ввод оплаты за период. Пересечение с действующими оплатами клиента: 409 period_overlap со списком, пока
    админ не подтвердит (allow_overlap). Необязательная связь с операцией выписки (кнопка «создать запись оплаты»)."""
    if not 0 < body.amount_minor <= MAX_AMOUNT_MINOR:
        raise HTTPException(400, "invalid_amount")
    if not _CURRENCY.fullmatch(body.currency):
        raise HTTPException(400, "invalid_currency")
    paid_on = _date(body.paid_on, "invalid_paid_on")
    start = _date(body.period_from, "invalid_period")
    end = _date(body.period_to, "invalid_period")
    if end < start or (end - start).days > MAX_PERIOD_DAYS:
        raise HTTPException(400, "invalid_period")
    if paid_on > pay.today() + timedelta(days=1):  # запас на часовой пояс; оплату будущим днем не вносим
        raise HTTPException(400, "paid_on_in_future")
    label = _line(body.product_label, 200, "invalid_product_label") or None
    note = body.note.strip()
    if _CONTROL.search(note) or _unsafe(note, "\n\t"):
        raise HTTPException(400, "invalid_note")
    client = _client(db, client_id, lock=True)  # параллельный ввод одному клиенту идет по очереди
    if client.status == "deleted":  # новых оплат у удаленного клиента нет; прежние хранятся (группа И)
        db.rollback()
        raise HTTPException(409, "client_deleted")
    tx = _transaction_for(db, body.fin_transaction_id, client.id) if body.fin_transaction_id else None
    overlap = list(db.scalars(select(ClientPayment).where(
        ClientPayment.client_id == client.id, ClientPayment.voided_at.is_(None),
        ClientPayment.period_from <= end, ClientPayment.period_to >= start).order_by(ClientPayment.period_from)))
    if overlap and not body.allow_overlap:
        db.rollback()
        return JSONResponse({"error": "period_overlap", "overlaps": [
            {"id": str(p.id), "period_from": p.period_from.isoformat(), "period_to": p.period_to.isoformat()}
            for p in overlap]}, status_code=409)
    similar = _similar_receipt(db, client.id, paid_on, body.amount_minor, body.currency)
    if similar and not body.confirm_other_project:
        db.rollback()
        raise HTTPException(409, "similar_project_payment")
    payment = ClientPayment(client_id=client.id, amount_minor=body.amount_minor, currency=body.currency,
                            paid_on=paid_on, period_from=start, period_to=end, product_label=label, note=note,
                            fin_transaction_id=tx.id if tx else None, entered_by=admin.user.id)
    db.add(payment)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "transaction_taken") from None
    link = pay.link_of(payment, tx)
    access.audit(db, admin.user, "payment.create", payment.id, client_id=str(client.id), overlap=bool(overlap),
                 linked=tx is not None, mismatch=link.state == "mismatch",
                 **({"other_project_confirmed": True} if similar else {}))
    db.commit()
    return {**_payment_view(payment, tx), "overlap": bool(overlap)}


@router.post("/payments/{payment_id}/void")
def void_payment(payment_id: str, body: VoidIn, admin: Admin = Depends(require_finance_fresh),
                 db: Session = Depends(get_db)):
    """Аннулировать ошибочную запись (удаления нет). Причина обязательна, в журнал платформы она не пишется."""
    reason = _line(body.reason, 500, "invalid_reason")
    if not reason:
        raise HTTPException(400, "reason_required")
    payment = db.scalar(select(ClientPayment).where(ClientPayment.id == _uuid(payment_id)).with_for_update()
                        .execution_options(populate_existing=True))
    if payment is None:
        raise HTTPException(404, "not_found")
    if payment.voided_at is not None:
        db.rollback()
        raise HTTPException(409, "already_voided")
    payment.voided_at, payment.voided_by, payment.void_reason = now(), admin.user.id, reason
    access.audit(db, admin.user, "payment.void", payment.id, client_id=str(payment.client_id))
    db.commit()
    return _payment_view(payment, _transactions(db, [payment]).get(payment.fin_transaction_id))


@router.post("/payments/{payment_id}/link")
def link_payment(payment_id: str, body: LinkIn, admin: Admin = Depends(require_finance_fresh),
                 db: Session = Depends(get_db)):
    """Привязать оплату к операции выписки (один к одному). Сумма или валюта не совпали: связь создается с
    пометкой mismatch и попадает в очередь сверки «расхождение»."""
    # операция раньше оплаты, как у разметки выписки (Issue #1514); годится ли она, решает _transaction_for ниже
    pid, tid = _uuid(payment_id), _uuid(body.transaction_id, "transaction_not_found")
    db.execute(select(FinTransaction.id).where(FinTransaction.id == tid).with_for_update())
    payment = db.scalar(select(ClientPayment).where(ClientPayment.id == pid).with_for_update()
                        .execution_options(populate_existing=True))
    if payment is None:
        raise HTTPException(404, "not_found")
    if payment.voided_at is not None:
        db.rollback()
        raise HTTPException(409, "payment_voided")
    if payment.fin_transaction_id is not None:
        current = db.get(FinTransaction, payment.fin_transaction_id)
        if current is not None and current.deleted_at is None:
            db.rollback()
            raise HTTPException(409, "already_linked")  # исправление: аннулировать и внести заново
    tx = _transaction_for(db, body.transaction_id, payment.client_id, exclude_payment=payment.id)
    payment.fin_transaction_id = tx.id
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "transaction_taken") from None
    link = pay.link_of(payment, tx)
    access.audit(db, admin.user, "payment.link", payment.id, client_id=str(payment.client_id),
                 transaction_id=str(tx.id), mismatch=link.state == "mismatch")
    db.commit()
    return _payment_view(payment, tx)


@router.get("/reconciliation")
def reconciliation(admin: Admin = Depends(require_finance), db: Session = Depends(get_db)):
    """Очереди сверки (раздел 4а, правило 5): (а) оплата без операции или с удаленной операцией: ждет выписки, это
    не ошибка; (б) приход с меткой клиента без записи оплаты: нет периода; (в) сумма или валюта не совпали."""
    names = dict(db.execute(select(Client.id, Client.name)).all())
    live = list(db.scalars(select(ClientPayment).where(ClientPayment.voided_at.is_(None))
                           .order_by(ClientPayment.paid_on.desc(), ClientPayment.id)))
    txs = _transactions(db, live)
    waiting, mismatch = [], []
    for p in live:
        link = pay.link_of(p, txs.get(p.fin_transaction_id))
        item = {**_payment_view(p, link.transaction), "client_name": names.get(p.client_id, "")}
        item.pop("monthly")
        if link.state in ("none", "deleted"):
            waiting.append(item)
        elif link.state == "mismatch":
            mismatch.append(item)
    unpaired_q = (select(FinTransaction)
                  .where(FinTransaction.direction == "in", visible(),
                         FinTransaction.client_id.is_not(None),
                         FinTransaction.client_id.not_in(hidden_projects.of(db)),
                         FinTransaction.id.not_in(pay.linked_transaction_ids(db))))
    unpaired_total = db.scalar(select(func.count()).select_from(unpaired_q.subquery()))
    unpaired = db.scalars(unpaired_q.order_by(FinTransaction.occurred_on.desc(), FinTransaction.id).limit(200))
    return {
        "waiting": {"total": len(waiting), "items": waiting[:200]},
        "no_period": {"total": unpaired_total,
                      "items": [{**_tx_view(t), "client_id": str(t.client_id),
                                 "client_name": names.get(t.client_id, "")} for t in unpaired]},
        "mismatch": {"total": len(mismatch), "items": mismatch[:200]},
    }
