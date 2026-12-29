"""«Прибыль и счет Echo AI» для совладельца: только просмотр (Issue #1671). Раздел «finance_view» или «finance».

Отчеты «Финансов» сюда целиком не отдаем: в них операции всех счетов, назначения платежей, ИНН и заметки. Здесь свой
белый список полей. Счет ровно один, тот, который владелец выбрал в настройках банка: выбрано несколько или ни
одного, движение закрыто, а не показано по всем.
"""
from datetime import date, datetime, time

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from echo_api import bank_income, hidden_projects
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.finance import costs, payments, reports
from echo_api.finance.models import FinAccount, FinCategory, FinTransaction
from echo_api.models import BankFeed, Client

router = APIRouter(prefix="/api/admin/finance/view", dependencies=[Depends(require_admin)])
require_view = require_section("finance", "finance_view")
OWNER_LINE = {"out": "Вывод владельцу", "in": "Взнос владельца"}
UNLABELED = "Не размечено"
DELETED = "Удаленный клиент"
ABSENT = ("no_package", "unissued")


def _month(raw: str) -> tuple[reports.Period, date]:
    today = payments.today()
    try:
        period = reports.parse_period(raw or today.strftime("%Y-%m"))
    except ValueError:
        raise HTTPException(400, "invalid_month") from None
    if period.kind != "month" or period.start > today:
        raise HTTPException(400, "invalid_month")
    return period, today


def _total(rows: list[dict], field: str) -> dict:
    """Сумма известных значений и по скольким строкам она собрана. Не известно ничего: null, а не ноль."""
    known = [r[field] for r in rows if r[field] is not None]
    return {"amount_minor": sum(known) if known else None, "known": len(known)}


def _stopped(db: Session, start: date) -> set[str]:
    """Проекты, закрытые, приостановленные или отключенные до начала месяца."""
    moment = datetime.combine(start, time.min, tzinfo=payments.MSK)
    return {str(cid) for cid in db.scalars(select(Client.id).where(or_(
        and_(Client.status.in_(("closed", "suspended")), Client.status_changed_at < moment),
        Client.site_off_at < moment)))}


@router.get("/profit")
def profit(month: str = Query("", max_length=7), admin: Admin = Depends(require_view), db: Session = Depends(get_db)):
    """Прибыль по клиентам за месяц: тот же расчет, что в «Прибыли», без журнала расходов и операций банка."""
    period, today = _month(month)
    report = costs.profitability(db, period.start, min(today, period.end), today, False)
    stopped = _stopped(db, period.start)

    def absent(s: dict) -> bool:
        """Проекта в этом месяце не было: ни начисления, ни расхода. Строка «нет данных» только мешала бы."""
        state = s["accrual_state"]
        return (s["accrued_minor"] is None and s["direct_minor"] is None and not s["conflict"]
                and not s["unknown_probes"] and (state in ABSENT or state == "paused" and s["id"] in stopped))

    # внутренний определяем по проекту, а не по accrual_state: пауза или смена условий там важнее
    rows = [{"id": s["id"], "name": s["name"], "site_url": s["site_url"], "accrued_minor": s["accrued_minor"],
             "accrual_state": s["accrual_state"], "cost_minor": s["direct_minor"], "profit_minor": s["margin_minor"],
             "cost_incomplete": bool(s["conflict"] or s["unknown_probes"])}
            for s in report["sites"] if s["organization_state"] != "internal" and not absent(s)]
    # сначала убыточные, без расчета в конце
    rows.sort(key=lambda r: (r["profit_minor"] is None, r["profit_minor"] or 0, r["name"].casefold(), r["id"]))
    full = [r for r in rows if r["profit_minor"] is not None]
    return {"month": report["month"], "through": report["through"], "today": report["today"], "rows": rows,
            "accrued": _total(rows, "accrued_minor"),
            "cost": {**_total(rows, "cost_minor"), "incomplete": sum(r["cost_incomplete"] for r in rows)},
            "profit": {**_total(rows, "profit_minor"), "accrued_minor": _total(full, "accrued_minor")["amount_minor"]},
            "shared_minor": report["subscription_minor"],
            "shared_incomplete": any(e["client_id"] is None and e["state"] == "conflict" for e in report["entries"])}


def chosen_account(db: Session) -> FinAccount:
    """Единственный счет, который владелец выбрал сам. Иначе 409: лишний счет показать хуже, чем не показать ничего.
    Без сохраненного выбора (bank_income.shown пусто) видны все счета: новый токен привел бы сюда чужой счет. Считаем
    сам выбор, а не то, что от него осталось в банке: выбрал два, один пропал, значит единственным второй никто не
    называл."""
    feed = db.get(BankFeed, "bank")
    only = (bank_income.shown(feed) or []) if feed else []
    only = only if len(only) == 1 else []
    keys = [a["key"] for a in feed.accounts if a["key"] in only] if feed else []
    account = db.scalar(select(FinAccount).where(
        FinAccount.bank_key == keys[0], FinAccount.hidden_at.is_(None))) if len(keys) == 1 else None
    if account is None:
        raise HTTPException(409, "account_not_chosen")
    return account


def _lines(db: Session, account: FinAccount, start: date, until: date) -> list[dict]:
    """Операции месяца, новые выше. Расчеты с владельцем (раздел «Финансовая деятельность» и переводы между своими
    счетами) одной строкой на статью в конце, без дат и получателей. Неразмеченное без имени плательщика: чье это,
    еще никто не решил."""
    query = (select(FinTransaction, FinCategory, Client.name, Client.status)
             .outerjoin(FinCategory, FinCategory.id == FinTransaction.category_id)
             .outerjoin(Client, Client.id == FinTransaction.client_id)
             .where(FinTransaction.account_id == account.id, FinTransaction.deleted_at.is_(None),
                    FinTransaction.currency == account.currency,
                    FinTransaction.occurred_on.between(start, until))
             .order_by(FinTransaction.occurred_on.desc(), FinTransaction.created_at.desc(), FinTransaction.id))
    gone = costs.hidden_operations(db)
    lines: list[dict] = []
    owner: dict[tuple[str, str], int] = {}
    for tx, category, client, status in db.execute(query):
        if category is not None and (category.direction == "transfer" or category.dds_section == "financing"):
            title = OWNER_LINE[tx.direction] if category.direction == "transfer" else category.name
            owner[tx.direction, title] = owner.get((tx.direction, title), 0) + tx.amount_minor
            continue
        if tx.id in gone:
            client = hidden_projects.MASK  # и без имени плательщика: по нему проект узнали бы
        name = DELETED if status == "deleted" else client or tx.counterparty_name or "Без названия"
        marked = category is not None or client is not None
        lines.append({"day": tx.occurred_on.isoformat(), "direction": tx.direction, "amount_minor": tx.amount_minor,
                      "title": name if marked else UNLABELED,
                      "category": category.name if category is not None else None})
    return lines + [{"day": None, "direction": direction, "amount_minor": amount, "title": title, "category": None}
                    for (direction, title), amount in sorted(owner.items())]


@router.get("/account")
def movement(month: str = Query("", max_length=7), admin: Admin = Depends(require_view),
             db: Session = Depends(get_db)):
    """Движение по счету Echo AI за месяц: остатки, поступило, списано и строки."""
    period, today = _month(month)
    account = chosen_account(db)
    statements = reports.statements(db).get(account.id, [])
    # бывают и завтрашние операции: в остаток на сегодня они не входят
    until = min(period.end, today)
    lines = _lines(db, account, period.start, until)
    cover = reports.coverage(statements, period.start, period.end, today, account.closed_on)
    known = bool(lines) or cover["state"] != "none"  # ни выписки, ни операций: неизвестно, а не ноль
    foreign = db.scalar(select(func.count()).select_from(FinTransaction).where(
        FinTransaction.account_id == account.id, FinTransaction.deleted_at.is_(None),
        FinTransaction.currency != account.currency, FinTransaction.occurred_on.between(period.start, until)))

    def balance(day: date) -> dict:
        found = reports.balance_at_start(db, account, day, statements, today)
        return {"amount_minor": found["amount_minor"], "reason": found["reason"]}

    def total(direction: str) -> int | None:
        return sum(x["amount_minor"] for x in lines if x["direction"] == direction) if known else None

    closing = balance(until + payments.ONE_DAY)
    # банк называет остаток только на сейчас: прошлый месяц сравнить не с чем. Завтрашняя операция в его остатке уже
    # может быть, а в нашем ее еще нет: расхождением это не называем
    ahead = db.scalar(select(FinTransaction.id).where(
        FinTransaction.account_id == account.id, FinTransaction.deleted_at.is_(None),
        FinTransaction.occurred_on > today).limit(1))
    mismatch = (period.end >= today and account.bank_error is None and ahead is None
                and None not in (account.bank_balance_minor, closing["amount_minor"])
                and account.bank_balance_minor != closing["amount_minor"])
    return {"month": period.key, "today": today.isoformat(),
            "account": {"name": account.name, "currency": account.currency,
                        "read_at": account.bank_read_at.isoformat() if account.bank_read_at else None},
            "complete": reports.complete([cover["state"]]), "foreign_rows": foreign, "mismatch": mismatch,
            "opening": balance(period.start), "closing": closing,
            "in_minor": total("in"), "out_minor": total("out"), "lines": lines}
