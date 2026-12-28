"""Экраны «Финансы»: ДДС, приходы по клиентам, операции и разметка, счета и статьи (docs/ADMIN.md, 4-7; Issue #69).

Все маршруты раздела «finance» (у admin закрыт по умолчанию, решение 52). Сумма, дата и направление
загруженной операции не меняются: разметка меняет только статью,
клиента и заметку. Журнал платформы: только id, число строк и какие поля изменены, без сумм, имен и назначений
(журнал видит и admin без раздела «finance»). Выписки содержат ПДн плательщиков: выгрузка CSV пишется в журнал.
"""
import csv
import io
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr
from sqlalchemy import ColumnElement, delete, func, or_, select
from sqlalchemy.orm import Session

from echo_api import access, hidden_projects
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.db_locks import client_first
from echo_api.finance import categories as starter
from echo_api.finance import costs, reports
from echo_api.finance.models import (
    ClientPayment,
    FinAccount,
    FinBalanceCheck,
    FinCategory,
    FinImport,
    FinTransaction,
)
from echo_api.finance.payment_routes import (
    _CONTROL,
    _date,
    _line,
    _unsafe,
    _uuid,
    require_finance_fresh,
)
from echo_api.models import BankFeed, Client

router = APIRouter(prefix="/api/admin/finance", dependencies=[Depends(require_admin)])
require_finance = require_section("finance")

DIRECTIONS = ("in", "out", "transfer")
KINDS = ("bank", "cash", "payment_system")
MAX_LABEL_IDS = 500
MAX_EXPORT_ROWS = 20000
MAX_BALANCE = 10**15  # 10 трлн рублей: больше это опечатка


# --- статьи ДДС ------------------------------------------------------------------------------------------------

def _category_view(c: FinCategory, used: int = 0) -> dict:
    return {"id": str(c.id), "name": c.name, "direction": c.direction, "dds_section": c.dds_section, "sort": c.sort,
            "is_active": c.is_active, "used": used}


def _usage(db: Session) -> dict:
    return dict(db.execute(select(FinTransaction.category_id, func.count())
                           .where(FinTransaction.category_id.is_not(None), FinTransaction.deleted_at.is_(None))
                           .group_by(FinTransaction.category_id)).all())


def _all_categories(db: Session) -> list[FinCategory]:
    return list(db.scalars(select(FinCategory).order_by(FinCategory.sort, FinCategory.name, FinCategory.id)))


@router.get("/categories")
def categories(admin: Admin = Depends(require_finance), db: Session = Depends(get_db)):
    used = _usage(db)
    return {"items": [_category_view(c, used.get(c.id, 0)) for c in _all_categories(db)]}


class CategoryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: StrictStr
    direction: StrictStr
    dds_section: StrictStr = "operating"
    sort: StrictInt = 0


class CategoryPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: StrictStr | None = None
    direction: StrictStr | None = None
    dds_section: StrictStr | None = None
    sort: StrictInt | None = None
    is_active: StrictBool | None = None


def _category_name(db: Session, raw: str, exclude: uuid.UUID | None = None) -> str:
    name = _line(raw, 200, "invalid_name")
    if not name:
        raise HTTPException(400, "invalid_name")
    same = select(FinCategory.id).where(func.lower(FinCategory.name) == name.lower())
    if exclude is not None:
        same = same.where(FinCategory.id != exclude)
    if db.scalar(same.limit(1)) is not None:
        raise HTTPException(409, "name_taken")
    return name


def _check_kind(direction: str, section: str, sort: int) -> None:
    if direction not in DIRECTIONS:
        raise HTTPException(400, "invalid_direction")
    if section not in reports.SECTIONS:
        raise HTTPException(400, "invalid_section")
    if not 0 <= sort <= 10000:
        raise HTTPException(400, "invalid_sort")


@router.post("/categories", status_code=201)
def create_category(body: CategoryIn, admin: Admin = Depends(require_finance_fresh), db: Session = Depends(get_db)):
    _check_kind(body.direction, body.dds_section, body.sort)
    starter.lock(db)
    name = _category_name(db, body.name)
    cat = FinCategory(name=name, direction=body.direction, dds_section=body.dds_section, sort=body.sort)
    db.add(cat)
    db.flush()
    access.audit(db, admin.user, "finance.category_create", cat.id)
    db.commit()
    return _category_view(cat)


@router.post("/categories/seed", status_code=201)
def seed_categories(admin: Admin = Depends(require_finance_fresh), db: Session = Depends(get_db)):
    """Стартовый набор статей (раздел 5) одной кнопкой, только пока статей нет совсем."""
    starter.lock(db)
    if not starter.seed(db, admin.user):
        db.rollback()
        raise HTTPException(409, "categories_exist")
    db.commit()
    return {"items": [_category_view(c) for c in _all_categories(db)]}


@router.post("/categories/{category_id}")
def update_category(category_id: str, body: CategoryPatch, admin: Admin = Depends(require_finance_fresh),
                    db: Session = Depends(get_db)):
    """Имя, раздел, порядок, активность. Направление меняется только у статьи без операций: иначе у размеченных
    операций статья разойдется с направлением денег. Неактивная статья остается в отчетах, но не выдается при
    разметке."""
    starter.lock(db)
    cat = db.scalar(select(FinCategory).where(FinCategory.id == _uuid(category_id)).with_for_update()
                    .execution_options(populate_existing=True))
    if cat is None:
        raise HTTPException(404, "not_found")
    direction = body.direction if body.direction is not None else cat.direction
    section = body.dds_section if body.dds_section is not None else cat.dds_section
    sort = body.sort if body.sort is not None else cat.sort
    _check_kind(direction, section, sort)
    changed = sorted(k for k in body.model_fields_set if getattr(body, k) is not None)
    if direction != cat.direction:
        used = db.scalar(select(func.count()).where(FinTransaction.category_id == cat.id))  # и удаленные: история
        if used:
            db.rollback()
            raise HTTPException(409, "category_in_use")
    if body.name is not None:
        cat.name = _category_name(db, body.name, exclude=cat.id)
    cat.direction, cat.dds_section, cat.sort = direction, section, sort
    if body.is_active is not None:
        cat.is_active = body.is_active
    access.audit(db, admin.user, "finance.category_update", cat.id, fields=changed)
    db.commit()
    return _category_view(cat, _usage(db).get(cat.id, 0))


# --- счета -------------------------------------------------------------------------------------------------------

def account_view(a: FinAccount) -> dict:
    """bank: счет ведет банк (bank_sync), файлы в него не загружают. balance_minor: остаток, который назвал банк."""
    return {"id": str(a.id), "name": a.name, "kind": a.kind, "currency": a.currency, "is_active": a.is_active,
            "closed_on": a.closed_on.isoformat() if a.closed_on else None,
            "opening_date": a.opening_date.isoformat() if a.opening_date else None,
            "opening_balance_minor": a.opening_balance_minor if a.opening_date else None,
            "bank": None if a.bank_key is None else {
                "last4": a.bank_last4, "read_at": a.bank_read_at.isoformat() if a.bank_read_at else None,
                "error": a.bank_error, "balance_minor": a.bank_balance_minor}}


class AccountPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: StrictStr | None = None
    kind: StrictStr | None = None
    is_active: StrictBool | None = None
    opening_date: StrictStr | None = None
    opening_balance_minor: StrictInt | None = None
    closed_on: StrictStr | None = None


def _check_closed(db: Session, acc: FinAccount) -> None:
    """Последний день счета: не в будущем, не раньше начального остатка и последней операции. Иначе операции после
    закрытия стояли бы в отчете, который уже называет себя полным."""
    if acc.closed_on is None:
        return
    if acc.closed_on > reports.today() or acc.opening_date is not None and acc.closed_on < acc.opening_date:
        raise HTTPException(400, "bad_closed_date")
    if db.scalar(select(FinTransaction.id).where(
            FinTransaction.account_id == acc.id, FinTransaction.deleted_at.is_(None),
            FinTransaction.occurred_on > acc.closed_on).limit(1)) or db.scalar(select(FinImport.id).where(
                FinImport.account_id == acc.id, FinImport.source == "api", FinImport.status == "confirmed",
                FinImport.rows_error > 0, FinImport.period_from > acc.closed_on).limit(1)):  # банк прислал непонятное
        raise HTTPException(409, "operations_after_closing")


@router.post("/accounts/{account_id}")
def update_account(account_id: str, body: AccountPatch, admin: Admin = Depends(require_finance_fresh),
                   db: Session = Depends(get_db)):
    """Имя, вид, активность, начальный остаток и его дата. opening_date: null убирает дату (остатки снова «нет
    данных»). closed_on: последний день закрытого счета, после него выписок не ждем; null открывает счет снова. Валюта
    счета не меняется: операции и остатки уже в ней."""
    acc = db.scalar(select(FinAccount).where(FinAccount.id == _uuid(account_id)).with_for_update()
                    .execution_options(populate_existing=True))
    if acc is None:
        raise HTTPException(404, "not_found")
    fields = body.model_fields_set
    if "name" in fields:
        name = _line(body.name, 200, "bad_name")
        if not name:
            raise HTTPException(400, "bad_name")
        acc.name = name
    if "kind" in fields:
        if body.kind not in KINDS:
            raise HTTPException(400, "bad_kind")
        acc.kind = body.kind
    if "is_active" in fields:
        if body.is_active is None:
            raise HTTPException(400, "bad_active")
        acc.is_active = body.is_active
    if "opening_balance_minor" in fields:
        if body.opening_balance_minor is None or abs(body.opening_balance_minor) > MAX_BALANCE:
            raise HTTPException(400, "bad_balance")
        acc.opening_balance_minor = body.opening_balance_minor
    if "opening_date" in fields:
        acc.opening_date = None if body.opening_date is None else _date(body.opening_date, "bad_date")
    if "closed_on" in fields:
        acc.closed_on = None if body.closed_on is None else _date(body.closed_on, "bad_closed_date")
    if fields & {"opening_date", "closed_on"}:
        with db.no_autoflush:
            _check_closed(db, acc)
    access.audit(db, admin.user, "finance.account_update", acc.id, fields=sorted(fields))
    db.commit()
    return account_view(acc)


@router.post("/accounts/{account_id}/remove")
def remove_account(account_id: str, admin: Admin = Depends(require_finance_fresh), db: Session = Depends(get_db)):
    """Убрать счет, который банк назвал без номера, а потом перестал называть: обычно номер появился, и вместо него
    заведен другой счет. Только если операций по нему не было никогда, в том числе удаленных: стирать нечего, кроме
    отметок о чтении."""
    acc = db.scalar(select(FinAccount).where(FinAccount.id == _uuid(account_id), FinAccount.hidden_at.is_(None))
                    .with_for_update().execution_options(populate_existing=True))
    if acc is None:
        raise HTTPException(404, "not_found")
    if (acc.bank_key is None or acc.bank_last4 or acc.bank_error != "missing"
            or db.scalar(select(FinTransaction.id).where(FinTransaction.account_id == acc.id).limit(1))
            or db.scalar(select(FinBalanceCheck.id).where(FinBalanceCheck.account_id == acc.id).limit(1))
            or db.scalar(select(FinImport.id).where(FinImport.account_id == acc.id, FinImport.source != "api")
                         .limit(1))):
        raise HTTPException(409, "account_not_removable")
    db.execute(delete(FinImport).where(FinImport.account_id == acc.id))
    access.audit(db, admin.user, "finance.account_remove", acc.id)
    db.delete(acc)
    db.commit()
    return {"removed": True}


# --- операции ----------------------------------------------------------------------------------------------------

def _to_label() -> ColumnElement[bool]:
    """Очередь «Разметить»: без статьи или статья противоречит реквизитам, которые исправил банк."""
    return or_(FinTransaction.category_id.is_(None), FinTransaction.needs_check)


def _filter_id(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise HTTPException(400, "bad_filter") from None


class Filters:
    """Фильтры списка операций и выгрузки: счет, период, статья (none: без статьи), клиент (none: без клиента),
    статус, направление, импорт, поиск по контрагенту и назначению."""

    def __init__(
        self,
        account_id: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        category_id: str | None = None,
        client_id: str | None = None,
        status: str | None = None,
        direction: str | None = None,
        import_id: str | None = None,
        q: str | None = Query(None, max_length=100),
    ):
        self.conds: list[ColumnElement[bool]] = [FinTransaction.deleted_at.is_(None)]
        if account_id:
            self.conds.append(FinTransaction.account_id == _filter_id(account_id))
        if date_from:
            self.conds.append(FinTransaction.occurred_on >= _date(date_from, "bad_filter"))
        if date_to:
            self.conds.append(FinTransaction.occurred_on <= _date(date_to, "bad_filter"))
        if category_id == "none":
            self.conds.append(_to_label())
        elif category_id:
            self.conds.append(FinTransaction.category_id == _filter_id(category_id))
        if client_id == "none":
            self.conds.append(FinTransaction.client_id.is_(None))
        elif client_id:
            self.conds.append(FinTransaction.client_id == _filter_id(client_id))
        if status:
            if status not in ("new", "categorized", "confirmed"):
                raise HTTPException(400, "bad_filter")
            self.conds.append(FinTransaction.status == status)
        if direction:
            if direction not in ("in", "out"):
                raise HTTPException(400, "bad_filter")
            self.conds.append(FinTransaction.direction == direction)
        if import_id:
            self.conds.append(FinTransaction.import_id == _filter_id(import_id))
        text = " ".join((q or "").split())
        self.by_text = False
        if text:
            if _unsafe(text):
                raise HTTPException(400, "bad_filter")
            like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            self.by_text = True
            self.conds.append(or_(FinTransaction.counterparty_name.ilike(like, escape="\\"),
                                  FinTransaction.purpose.ilike(like, escape="\\"),
                                  FinTransaction.counterparty_inn.ilike(like, escape="\\")))

    def hide(self, db: Session) -> None:
        """Поиск по тексту не находит операции скрытых проектов: совпадение выдало бы, чей это платеж."""
        if self.by_text and hidden_projects.of(db):
            self.conds.append(FinTransaction.id.not_in(costs.hidden_operations(db)))


def _names(db: Session):
    accounts = {a.id: a for a in db.scalars(select(FinAccount))}
    cats = {c.id: c for c in db.scalars(select(FinCategory))}
    return accounts, cats


def _linked(db: Session, ids) -> dict:
    if not ids:
        return {}
    return dict(db.execute(select(ClientPayment.fin_transaction_id, ClientPayment.id).where(
        ClientPayment.fin_transaction_id.in_(ids), ClientPayment.voided_at.is_(None))).all())


def _tx_row(t: FinTransaction, accounts, cats, clients, linked, gone) -> dict:
    acc, cat = accounts.get(t.account_id), cats.get(t.category_id)
    # скрытый проект: сумма и статья нужны для остатка, а плательщик и назначение назвали бы его
    hidden = t.id in gone
    return {
        "id": str(t.id), "account_id": str(t.account_id), "account_name": acc.name if acc else "",
        "account_currency": acc.currency if acc else None, "import_id": str(t.import_id) if t.import_id else None,
        "occurred_on": t.occurred_on.isoformat(), "direction": t.direction, "amount_minor": t.amount_minor,
        "currency": t.currency, "counterparty_name": hidden_projects.MASK if hidden else t.counterparty_name,
        "counterparty_inn": "" if hidden else t.counterparty_inn, "purpose": "" if hidden else t.purpose,
        "bank_ref": "" if hidden else t.bank_ref,
        "category_id": str(t.category_id) if t.category_id else None, "category_name": cat.name if cat else None,
        "client_id": str(t.client_id) if t.client_id and not hidden else None,
        "client_name": hidden_projects.MASK if hidden else clients.get(t.client_id) if t.client_id else None,
        "status": t.status, "needs_check": t.needs_check, "note": "" if hidden else t.note, "is_manual": t.is_manual,
        "payment_id": str(linked[t.id]) if t.id in linked else None,
    }


@router.get("/transactions")
def transactions(
    f: Filters = Depends(),
    limit: int = Query(100, ge=1, le=200),
    offset: int = Query(0, ge=0, le=1_000_000),
    admin: Admin = Depends(require_finance),
    db: Session = Depends(get_db),
):
    """Операции по фильтру, новые сверху; итоги по фильтру по валютам и направлениям (не по странице)."""
    f.hide(db)
    total = db.scalar(select(func.count()).select_from(FinTransaction).where(*f.conds))
    sums = db.execute(select(FinTransaction.currency, FinTransaction.direction, func.sum(FinTransaction.amount_minor),
                             func.count()).where(*f.conds)
                      .group_by(FinTransaction.currency, FinTransaction.direction)).all()
    rows = list(db.scalars(select(FinTransaction).where(*f.conds)
                           .order_by(FinTransaction.occurred_on.desc(), FinTransaction.created_at.desc(),
                                     FinTransaction.id).limit(limit).offset(offset)))
    accounts, cats = _names(db)
    clients = dict(db.execute(select(Client.id, Client.name).where(
        Client.id.in_({t.client_id for t in rows if t.client_id}))).all()) if rows else {}
    gone = costs.hidden_operations(db)
    linked = _linked(db, [t.id for t in rows])
    unlabeled = db.scalar(select(func.count()).select_from(FinTransaction).where(
        FinTransaction.deleted_at.is_(None), _to_label()))
    return {
        "total": total, "unlabeled": unlabeled,
        "sums": [{"currency": c, "direction": d, "amount_minor": int(s), "count": n} for c, d, s, n in sums],
        "items": [_tx_row(t, accounts, cats, clients, linked, gone) for t in rows],
    }


_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def _cell(value) -> str:
    """Ячейка CSV: начало с = + - @ (и табуляции, возврата каретки) экранируется апострофом, чтобы таблица не
    исполнила формулу (раздел 5, п. 1)."""
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_FORMULA) else text


def _rubles(minor: int) -> str:
    return f"{minor // 100}.{minor % 100:02d}"


@router.get("/transactions.csv")
def export_csv(f: Filters = Depends(), admin: Admin = Depends(require_finance), db: Session = Depends(get_db)):
    """Выгрузка операций по фильтру (до 20 000 строк, иначе 413 too_many_rows: сузить фильтр). Содержит ПДн
    плательщиков: факт выгрузки и число строк пишутся в журнал платформы."""
    f.hide(db)
    total = db.scalar(select(func.count()).select_from(FinTransaction).where(*f.conds))
    if total > MAX_EXPORT_ROWS:
        raise HTTPException(413, "too_many_rows")
    rows = list(db.scalars(select(FinTransaction).where(*f.conds)
                           .order_by(FinTransaction.occurred_on, FinTransaction.created_at, FinTransaction.id)))
    accounts, cats = _names(db)
    clients = dict(db.execute(select(Client.id, Client.name)).all())
    gone = costs.hidden_operations(db)
    buf = io.StringIO()
    out = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    out.writerow(["date", "account", "direction", "amount", "currency", "counterparty_name", "counterparty_inn",
                  "purpose", "bank_ref", "category", "client", "status", "note"])
    for t in rows:
        row = _tx_row(t, accounts, cats, clients, {}, gone)
        out.writerow([_cell(v) for v in (
            row["occurred_on"], row["account_name"], t.direction, _rubles(t.amount_minor), t.currency,
            row["counterparty_name"], row["counterparty_inn"], row["purpose"], row["bank_ref"],
            row["category_name"] or "", row["client_name"] or "", t.status, row["note"])])
    access.audit(db, admin.user, "finance.export", "", rows=len(rows))
    db.commit()
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="echo-operations.csv"',
                             "Cache-Control": "no-store"})


class LabelIn(BaseModel):
    """Массовая разметка. Меняются только переданные поля: category_id и client_id со значением null снимают метку."""

    model_config = ConfigDict(extra="forbid")
    ids: list[StrictStr] = Field(min_length=1, max_length=MAX_LABEL_IDS)
    category_id: StrictStr | None = None
    client_id: StrictStr | None = None
    note: StrictStr | None = Field(None, max_length=2000)
    only_without_client: bool = False  # список мог устареть: чужую привязку не перезаписывать (409 client_already_set)


@router.post("/transactions/label")
def label(body: LabelIn, admin: Admin = Depends(require_finance_fresh), db: Session = Depends(get_db)):
    """Статья, клиент, заметка у одной или многих операций одной транзакцией: либо все, либо ни одной.
    Статья должна совпадать с направлением операции (или быть переводом между счетами) и быть активной. Клиента у
    операции, связанной с действующей оплатой, сменить нельзя (409 transaction_linked): сначала аннулировать оплату."""
    fields = body.model_fields_set - {"ids", "only_without_client"}
    if not fields:
        raise HTTPException(400, "nothing_to_change")
    ids = sorted({_uuid(raw, "transaction_not_found") for raw in body.ids})
    cat = None
    if "category_id" in fields and body.category_id is not None:
        starter.lock(db)  # иначе параллельная смена направления или выключение статьи проходит мимо проверки
        cat = db.scalar(select(FinCategory).where(FinCategory.id == _uuid(body.category_id, "category_not_found"))
                        .execution_options(populate_existing=True))
        if cat is None:
            raise HTTPException(404, "category_not_found")
        if not cat.is_active:
            raise HTTPException(409, "category_inactive")
    client_id = None
    if "client_id" in fields and body.client_id is not None:
        client_id = _uuid(body.client_id, "client_not_found")
        if db.scalar(select(Client.id).where(Client.id == client_id)) is None:
            raise HTTPException(404, "client_not_found")
        client_first(db, client_id)  # раньше операций, как у ввода оплаты (Issue #1514)
    note = None
    if "note" in fields:
        note = (body.note or "").strip()
        if _CONTROL.search(note) or _unsafe(note, "\n\t"):
            raise HTTPException(400, "invalid_note")
    rows = list(db.scalars(select(FinTransaction).where(FinTransaction.id.in_(ids)).order_by(FinTransaction.id)
                           .with_for_update().execution_options(populate_existing=True)))
    if len(rows) != len(ids):
        db.rollback()
        raise HTTPException(404, "transaction_not_found")
    if any(t.deleted_at is not None for t in rows):
        db.rollback()
        raise HTTPException(409, "transaction_deleted")
    if cat is not None and cat.direction != "transfer" and any(t.direction != cat.direction for t in rows):
        db.rollback()
        raise HTTPException(409, "category_direction")
    if costs.hidden_operations(db) & set(ids):
        db.rollback()  # заметки и клиента сотрудник не видит и перезаписал бы их вслепую
        raise HTTPException(409, "transaction_hidden")
    if "client_id" in fields and body.only_without_client and any(t.client_id not in (None, client_id) for t in rows):
        db.rollback()
        raise HTTPException(409, "client_already_set")
    if "client_id" in fields:
        linked = db.execute(select(ClientPayment.fin_transaction_id, ClientPayment.client_id).where(
            ClientPayment.fin_transaction_id.in_(ids), ClientPayment.voided_at.is_(None))
            .with_for_update()).all()
        if any(owner != client_id for _, owner in linked):
            db.rollback()
            raise HTTPException(409, "transaction_linked")
    for t in rows:
        if "category_id" in fields:
            t.category_id = cat.id if cat else None
            t.category_auto = False
            if t.status != "confirmed" or cat is None:
                t.status = "categorized" if cat else "new"
        if "client_id" in fields:
            t.client_id = client_id
        if fields & {"category_id", "client_id"}:
            t.needs_check = False
        if note is not None:
            t.note = note
    # id операций (не ПДн) нужны, чтобы по журналу найти, чью выручку переразметили; значений полей нет: журнал
    # видит и admin без раздела «finance» (ADMIN.md, правило 6 раздела 2 сужено решением 77)
    access.audit(db, admin.user, "finance.label", "", rows=len(rows), fields=sorted(fields),
                 ids=[str(t.id) for t in rows])
    db.commit()
    return {"updated": len(rows)}


# --- отчеты ------------------------------------------------------------------------------------------------------

@router.get("/dds")
def dds(period: str | None = Query(None, max_length=7), admin: Admin = Depends(require_finance),
        db: Session = Depends(get_db)):
    """ДДС за месяц (2026-12), квартал (2026-Q4) или год (2026) со сравнением с прошлым периодом. Без period:
    текущий месяц по Москве."""
    try:
        p = reports.parse_period(period) if period else reports.current_period("month")
    except ValueError:
        raise HTTPException(400, "bad_period") from None
    return reports.dds_compare(db, p)


@router.get("/income")
def income(year: int | None = Query(None, ge=reports.FIRST_YEAR, le=reports.LAST_YEAR),
           admin: Admin = Depends(require_finance), db: Session = Depends(get_db)):
    """Приходы по клиентам за год (без year: текущий год по Москве)."""
    return reports.income_by_client(db, year or reports.today().year)


def overview_extra(db: Session) -> dict:
    """Для «Обзора» (GET /api/admin/finance): остатки на сегодня, ДДС текущего месяца, очередь «Разметить»,
    импорты без подтверждения."""
    on = reports.today()
    month = reports.dds(db, reports.current_period("month", on), on)
    to_label = db.scalar(select(func.count()).select_from(FinTransaction).where(
        FinTransaction.deleted_at.is_(None), _to_label()))
    parsed = db.scalar(select(func.count()).select_from(FinImport).where(FinImport.status == "parsed"))
    stmts = reports.statements(db)
    accounts = {a.id: a for a in db.scalars(select(FinAccount))}
    feed = db.scalar(select(BankFeed))
    error = feed.ledger_error if feed is not None else None
    if error == "account" and not any(a.bank_error and a.closed_on is None and a.hidden_at is None
                                      for a in accounts.values()):
        error = None  # счет, из-за которого была ошибка, только что закрыли: следующего чтения не ждем
    return {
        "today": on.isoformat(),
        "balances": [{"id": a["id"], "closing": a["closing"], "last_statement": a["last_statement"],
                      "coverage": a["coverage"],
                      "latest": reports.latest_balance(db, accounts[uuid.UUID(a["id"])],
                                                       stmts.get(uuid.UUID(a["id"]), []), on),
                      "leftover_minor": reports.leftover(db, accounts[uuid.UUID(a["id"])])}
                     for a in month["accounts"]],
        "month": {"period": month["period"], "currencies": [
            {"currency": b["currency"], "in_minor": b["in_minor"], "out_minor": b["out_minor"],
             "net_minor": b["net_minor"], "uncategorized": b["uncategorized"], "complete": b["complete"],
             "no_data": b["no_data"]}
            for b in month["currencies"]]},
        "to_label": to_label, "imports_parsed": parsed,
        # чтение выписки из банка (bank_sync): null, пока токена нет
        "bank": None if feed is None else {
            "read_at": feed.ledger_at.isoformat() if feed.ledger_at else None, "error": error},
    }
