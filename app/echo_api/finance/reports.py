"""Отчеты финансов: ДДС, приходы по клиентам, остатки, покрытие выписками (docs/ADMIN.md, разделы 6, 7; Issue #69).

Только чтение и расчеты. Деньги считаются только по операциям выписок (fin_transaction); оплаты клиентов
(client_payment) описывают период и в суммы не входят (раздел 4а, правило 3). Суммы целыми копейками, валюты не
смешиваются и не пересчитываются (курса нет). Нет выписки за период по счету: «нет выписки», не ноль; остаток, для
которого не хватает выписок, не считается (null с причиной), а не показывается неверным числом.

Счет закрыт датой (fin_account.closed_on, Issue #1618): после нее выписок не ждем. Выписка, в которой не принято ни
одной строки, а ошибки есть, это «нет выписки» (Issue #328).
"""
import re
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import hidden_projects
from echo_api.finance import payments
from echo_api.finance.models import FinAccount, FinCategory, FinImport, FinTransaction
from echo_api.finance.payments import MSK, merged
from echo_api.models import Client

ONE_DAY = timedelta(days=1)
SECTIONS = ("operating", "investing", "financing")
_MONTH = re.compile(r"([0-9]{4})-([0-9]{2})")
_QUARTER = re.compile(r"([0-9]{4})-Q([1-4])")
_YEAR = re.compile(r"([0-9]{4})")  # только ASCII-цифры: «٢٠٢٦» не период
FIRST_YEAR, LAST_YEAR = 2020, 2100
CURRENCY_CODE = re.compile(r"[A-Z]{3}")


def today() -> date:
    """Сегодня по Москве (через payments.today, чтобы тесты задавали дату в одном месте)."""
    return payments.today()


@dataclass(frozen=True)
class Period:
    kind: str  # month, quarter, year
    key: str  # 2026-12, 2026-Q4, 2026
    start: date
    end: date

    def previous(self) -> "Period":
        return parse_period(_key_of(self.kind, self.start - ONE_DAY))


def _key_of(kind: str, day: date) -> str:
    if kind == "month":
        return f"{day.year:04d}-{day.month:02d}"
    if kind == "quarter":
        return f"{day.year:04d}-Q{(day.month - 1) // 3 + 1}"
    return f"{day.year:04d}"


def _month_end(year: int, month: int) -> date:
    return (date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)) - ONE_DAY


def parse_period(raw: str) -> Period:
    """«2026-12» месяц, «2026-Q4» квартал, «2026» год. Иное, в том числе годы вне 2020..2100: ValueError."""
    raw = raw or ""
    if m := _MONTH.fullmatch(raw):
        year, month = int(m[1]), int(m[2])
        if not 1 <= month <= 12:
            raise ValueError("period")
        kind, start, end = "month", date(year, month, 1), _month_end(year, month)
    elif m := _QUARTER.fullmatch(raw):
        year, q = int(m[1]), int(m[2])
        kind, start, end = "quarter", date(year, 3 * q - 2, 1), _month_end(year, 3 * q)
    elif m := _YEAR.fullmatch(raw):
        year = int(m[1])
        kind, start, end = "year", date(year, 1, 1), date(year, 12, 31)
    else:
        raise ValueError("period")
    if not FIRST_YEAR <= year <= LAST_YEAR:
        raise ValueError("period")
    return Period(kind, raw, start, end)


def current_period(kind: str, on: date | None = None) -> Period:
    return parse_period(_key_of(kind, on or today()))


# --- отрезки дат ---------------------------------------------------------------------------------------------

def _clip(ranges, start: date, end: date) -> list[tuple[date, date]]:
    return [(max(a, start), min(b, end)) for a, b in ranges if a <= end and b >= start]


def _minus(ranges, cut) -> list[tuple[date, date]]:
    """Отрезки ranges без дней из cut (оба списка слитые и упорядоченные)."""
    out = []
    for a, b in ranges:
        pieces = [(a, b)]
        for c, d in cut:
            nxt = []
            for x, y in pieces:
                if d < x or c > y:
                    nxt.append((x, y))
                    continue
                if c > x:
                    nxt.append((x, c - ONE_DAY))
                if d < y:
                    nxt.append((d + ONE_DAY, y))
            pieces = nxt
        out.extend(pieces)
    return out


def _iso(ranges) -> list[list[str]]:
    return [[a.isoformat(), b.isoformat()] for a, b in ranges]


# --- покрытие выписками ----------------------------------------------------------------------------------------

@dataclass
class Statement:
    id: str
    filename: str
    period_from: date
    period_to: date
    rows_error: int
    blank: bool = False  # строки были, но не принята ни одна: о своих днях выписка ничего не говорит


def leftover(db: Session, account: FinAccount) -> int | None:
    """Сколько осталось на закрытом счете по операциям, все ли выписки есть, неважно. Ноль: прочитан и последний вывод
    перед закрытием. Не ноль: чего-то не хватает, и «Обзор» об этом скажет. None: счет открыт или начальный остаток не
    задан."""
    if account.closed_on is None or account.opening_date is None:
        return None
    inflow, outflow = _flows(db, account, account.opening_date, account.closed_on)
    return account.opening_balance_minor + inflow - outflow


def statements(db: Session) -> dict:
    """Подтвержденные импорты по счетам. Период импорта это период выписки (указан при загрузке) или, если не указан,
    от первой до последней даты операций в файле. Импорт из банка (source api) читали посреди его последнего дня: когда
    день прошел, а выписку больше не читали, этот день не покрыт. Последний день закрытого счета второй раз прочитать
    нельзя: он покрыт, если остаток по операциям дошел до нуля."""
    out: dict = {}
    closed = {a.id: a for a in db.scalars(select(FinAccount).where(FinAccount.closed_on.is_not(None)))}
    for imp in db.scalars(select(FinImport).where(FinImport.status == "confirmed", FinImport.period_from.is_not(None),
                                                  FinImport.period_to.is_not(None))
                          .order_by(FinImport.period_from, FinImport.id)):
        since, until = imp.period_from, imp.period_to
        if since is None or until is None:  # отобрано запросом
            continue
        account = closed.get(imp.account_id)
        if (imp.source == "api" and until < today() and imp.uploaded_at.astimezone(MSK).date() <= until
                and not (account is not None and account.closed_on == until and leftover(db, account) == 0)):
            until -= ONE_DAY
            if until < since:
                continue
        out.setdefault(imp.account_id, []).append(
            Statement(str(imp.id), imp.filename, since, until, imp.rows_error,
                      blank=0 < imp.rows_total <= imp.rows_error))
    return out


def coverage(stmts: list[Statement], start: date, end: date, on: date, closed_on: date | None = None) -> dict:
    """Покрыт ли отрезок [start, end] выписками (будущие дни не считаются). full: каждый прошедший день в выписке без
    ошибочных строк; partial: есть дни без выписки (gaps) или только в выписке с непринятыми строками (error_ranges);
    none: ни одного дня; future: отрезок целиком в будущем; closed: счет закрыт раньше отрезка. Дни после closed_on не
    считаются. Дни, о которых есть только выписка без единой принятой строки, это дни без выписки."""
    until = min(end, on)
    if until < start:
        return {"state": "future", "until": None, "gaps": [], "error_ranges": []}
    if closed_on is not None and closed_on < until:
        until = closed_on
        if until < start:
            return {"state": "closed", "until": until.isoformat(), "gaps": [], "error_ranges": []}
    good = merged([(s.period_from, s.period_to) for s in stmts if s.rows_error == 0])
    bad = merged([(s.period_from, s.period_to) for s in stmts if s.rows_error > 0 and not s.blank])
    covered = merged(_clip(good + bad, start, until))
    gaps = _minus([(start, until)], covered)
    errors = _minus(merged(_clip(bad, start, until)), merged(_clip(good, start, until)))
    state = "full" if not gaps and not errors else ("none" if not covered else "partial")
    return {"state": state, "until": until.isoformat(), "gaps": _iso(gaps), "error_ranges": _iso(errors)}


def complete(states: list[str]) -> bool:
    """По всем счетам есть все выписки. Закрытый раньше отрезка счет отчету не мешает."""
    return bool(states) and all(s in ("full", "closed") for s in states)


def has_data(states: list[str]) -> bool:
    """Есть хоть одна выписка. Одни закрытые счета: движения не было, это ноль, а не «нет данных». Закрытый счет рядом с
    непрочитанным ничего не доказывает."""
    return any(s in ("full", "partial") for s in states) or bool(states) and all(s == "closed" for s in states)


def sources(stmts: list[Statement], start: date, end: date) -> list[dict]:
    """Импорты, из которых получены цифры отрезка (раздел 6: у каждой цифры источник)."""
    return [{"id": s.id, "filename": s.filename, "period_from": s.period_from.isoformat(),
             "period_to": s.period_to.isoformat(), "rows_error": s.rows_error}
            for s in stmts if s.period_from <= end and s.period_to >= start]


def last_statement(stmts: list[Statement]) -> str | None:
    last = max((s.period_to for s in stmts if not s.blank), default=None)
    return last.isoformat() if last else None


# --- остатки -------------------------------------------------------------------------------------------------

def _flows(db: Session, account: FinAccount, start: date, end: date) -> tuple[int, int]:
    """Приходы и расходы по счету за [start, end] в валюте счета (операции в другой валюте в остаток не входят)."""
    rows = db.execute(select(FinTransaction.direction, func.coalesce(func.sum(FinTransaction.amount_minor), 0))
                      .where(FinTransaction.account_id == account.id, FinTransaction.deleted_at.is_(None),
                             FinTransaction.currency == account.currency,
                             FinTransaction.occurred_on >= start, FinTransaction.occurred_on <= end)
                      .group_by(FinTransaction.direction)).all()
    sums = {d: int(s) for d, s in rows}
    return sums.get("in", 0), sums.get("out", 0)


def balance_at_start(db: Session, account: FinAccount, day: date, stmts: list[Statement], on: date) -> dict:
    """Остаток на начало дня day. Начальный остаток счета задан на начало opening_date. Нет даты начального остатка,
    день раньше нее или не хватает выписок между ними: остаток не считается (amount_minor null, reason). После закрытия
    счета его и считать не нужно: с деньгами счет не закрывают, на нем ноль."""
    found = _balance(db, account, day, stmts, on)
    if found["reason"] in ("no_opening", "no_statement") and account.closed_on is not None and day > account.closed_on:
        return {"amount_minor": 0, "reason": None}
    return found


def _balance(db: Session, account: FinAccount, day: date, stmts: list[Statement], on: date) -> dict:
    """Остаток по операциям, без оглядки на закрытие."""
    if account.opening_date is None:
        return {"amount_minor": None, "reason": "no_opening"}
    if day < account.opening_date:
        return {"amount_minor": None, "reason": "before_opening"}
    if day > on + ONE_DAY:
        return {"amount_minor": None, "reason": "future"}
    if day > account.opening_date:
        cov = coverage(stmts, account.opening_date, day - ONE_DAY, on, account.closed_on)
        if not complete([cov["state"]]):
            return {"amount_minor": None, "reason": "no_statement", "gaps": cov["gaps"],
                    "error_ranges": cov["error_ranges"]}
        inflow, outflow = _flows(db, account, account.opening_date, day - ONE_DAY)
    else:
        inflow = outflow = 0
    return {"amount_minor": account.opening_balance_minor + inflow - outflow, "reason": None}


def latest_balance(db: Session, account: FinAccount, stmts: list[Statement], on: date) -> dict:
    """Остаток на конец последнего дня, до которого все дни от даты начального остатка покрыты выписками без ошибок
    (не позже сегодня). Для «Обзора»: выписка по сегодняшний день бывает редко, поэтому показываем последний
    известный остаток с его датой (end_of), а не «нет данных» и не неверное число. У закрытого счета не позже дня
    закрытия."""
    if account.opening_date is None:
        return {"amount_minor": None, "reason": "no_opening", "end_of": None}
    if account.opening_date > on:
        return {"amount_minor": None, "reason": "future", "end_of": None}
    cov = coverage(stmts, account.opening_date, on, on, account.closed_on)
    if complete([cov["state"]]):
        last = on if account.closed_on is None else min(on, account.closed_on)
    else:
        holes = [date.fromisoformat(a) for a, _ in cov["gaps"] + cov["error_ranges"]]
        last = min(holes) - ONE_DAY
    if last < account.opening_date:
        return {"amount_minor": None, "reason": "no_statement", "end_of": None}
    bal = _balance(db, account, last + ONE_DAY, stmts, on)
    return {**bal, "end_of": last.isoformat() if bal["amount_minor"] is not None else None}


# --- ДДС -----------------------------------------------------------------------------------------------------

def _categories(db: Session) -> dict:
    return {c.id: c for c in db.scalars(select(FinCategory))}


def _grouped(db: Session, start: date, end: date):
    return db.execute(
        select(FinTransaction.account_id, FinTransaction.currency, FinTransaction.direction,
               FinTransaction.category_id, func.sum(FinTransaction.amount_minor), func.count())
        .where(FinTransaction.deleted_at.is_(None), FinTransaction.occurred_on >= start,
               FinTransaction.occurred_on <= end)
        .group_by(FinTransaction.account_id, FinTransaction.currency, FinTransaction.direction,
                  FinTransaction.category_id)).all()


def _blank_block(currency: str) -> dict:
    sections = {}
    for key in SECTIONS:
        sections[key] = {"key": key, "in_minor": 0, "out_minor": 0, "categories": {}}
    return {"currency": currency, "sections": sections, "uncategorized": {"in_minor": 0, "out_minor": 0, "count": 0},
            "transfers": {"in_minor": 0, "out_minor": 0, "count": 0}}


def dds(db: Session, period: Period, on: date | None = None) -> dict:
    """ДДС за период по валютам операций: статьи внутри разделов, «Без статьи», переводы между своими счетами (в
    итоги не входят), остатки на начало и конец по счетам и по валюте (сумма только если остаток известен у всех
    счетов этой валюты), покрытие выписками и источники (импорты)."""
    on = on or today()
    cats = _categories(db)
    accounts = list(db.scalars(select(FinAccount).where(FinAccount.hidden_at.is_(None))
                               .order_by(FinAccount.name, FinAccount.id)))
    stmts = statements(db)
    blocks: dict[str, dict] = {}
    per_account: dict = {}
    rows_seen: set[str] = set()
    foreign: dict[str, int] = {}  # операции валюты X на счетах в другой валюте: в итоги X входят, в остатки X нет
    for account_id, currency, direction, category_id, total, count in _grouped(db, period.start, period.end):
        rows_seen.add(currency)
        total, key = int(total), "in_minor" if direction == "in" else "out_minor"
        block = blocks.setdefault(currency, _blank_block(currency))
        acc = per_account.setdefault(account_id, {"in_minor": 0, "out_minor": 0, "foreign_rows": 0})
        cat = cats.get(category_id)
        if cat is None:
            block["uncategorized"][key] += total
            block["uncategorized"]["count"] += count
        elif cat.direction == "transfer":
            block["transfers"][key] += total
            block["transfers"]["count"] += count
        else:
            sec = block["sections"][cat.dds_section]
            sec[key] += total
            line = sec["categories"].setdefault(cat.id, {
                "id": str(cat.id), "name": cat.name, "direction": cat.direction, "sort": cat.sort,
                "is_active": cat.is_active, "in_minor": 0, "out_minor": 0, "count": 0})
            line[key] += total
            line["count"] += count
        acc_row = next((a for a in accounts if a.id == account_id), None)
        if acc_row is not None and currency != acc_row.currency:
            acc["foreign_rows"] += count
            foreign[currency] = foreign.get(currency, 0) + count
        else:
            acc[key] += total
    acc_views = []
    for a in accounts:
        mine = stmts.get(a.id, [])
        opening = balance_at_start(db, a, period.start, mine, on)
        closing_day = min(period.end, on) + ONE_DAY
        closing = balance_at_start(db, a, closing_day, mine, on) if period.start <= on else {
            "amount_minor": None, "reason": "future"}
        flows = per_account.get(a.id, {"in_minor": 0, "out_minor": 0, "foreign_rows": 0})
        cov = coverage(mine, period.start, period.end, on, a.closed_on)
        unknown = cov["state"] in ("none", "future") and not flows["in_minor"] and not flows["out_minor"]
        acc_views.append({
            "id": str(a.id), "name": a.name, "currency": a.currency, "is_active": a.is_active,
            "closed_on": a.closed_on.isoformat() if a.closed_on else None, "coverage": cov,
            "last_statement": last_statement(mine),
            # нет выписки за период: приходы и расходы неизвестны (null), а не ноль
            "in_minor": None if unknown else flows["in_minor"],
            "out_minor": None if unknown else flows["out_minor"],
            "foreign_rows": flows["foreign_rows"],
            "opening": opening, "closing": {**closing, "as_of": closing_day.isoformat()},
            "sources": sources(mine, period.start, period.end),
        })
    for a in accounts:  # у валюты счета блок есть даже без операций: остатки видны
        blocks.setdefault(a.currency, _blank_block(a.currency))
    out_blocks = []
    for currency in sorted(blocks, key=lambda c: (c != "RUB", c)):
        b = blocks[currency]
        sections = []
        for key in SECTIONS:
            sec = b["sections"][key]
            lines = sorted(sec["categories"].values(), key=lambda x: (x["sort"], x["name"], x["id"]))
            sections.append({"key": key, "in_minor": sec["in_minor"], "out_minor": sec["out_minor"],
                             "net_minor": sec["in_minor"] - sec["out_minor"], "categories": lines})
        inflow = sum(s["in_minor"] for s in sections) + b["uncategorized"]["in_minor"]
        outflow = sum(s["out_minor"] for s in sections) + b["uncategorized"]["out_minor"]
        mine = [v for v in acc_views if v["currency"] == currency]
        opening = _sum_known([v["opening"]["amount_minor"] for v in mine])
        closing = _sum_known([v["closing"]["amount_minor"] for v in mine])
        has_rows = currency in rows_seen
        states = [v["coverage"]["state"] for v in mine]
        transfers = {**b["transfers"], "net_minor": b["transfers"]["in_minor"] - b["transfers"]["out_minor"]}
        block = {
            "currency": currency, "sections": sections, "uncategorized": b["uncategorized"], "transfers": transfers,
            "in_minor": inflow, "out_minor": outflow, "net_minor": inflow - outflow,
            "opening_minor": opening, "closing_minor": closing,
            "accounts": len(mine),
            # операции этой валюты на счетах в другой валюте не сходятся с остатками: данные не полные
            "complete": complete(states) and not foreign.get(currency),
            "foreign_rows": foreign.get(currency, 0),
            # ни одной принятой выписки за период ни по одному счету валюты и ни одной операции: итоги неизвестны
            "no_data": not has_rows and not has_data(states),
        }
        if block["no_data"]:
            _blank_out(block)
        out_blocks.append(block)
    return {"period": period.key, "kind": period.kind, "from": period.start.isoformat(),
            "to": period.end.isoformat(), "today": on.isoformat(), "currencies": out_blocks, "accounts": acc_views}


def _blank_out(block: dict) -> None:
    """Итоги блока без данных: null вместо нулей (поступления, выплаты, чистый поток, разделы, без статьи, переводы)."""
    for key in ("in_minor", "out_minor", "net_minor"):
        block[key] = None
    for sec in block["sections"]:
        sec["in_minor"] = sec["out_minor"] = sec["net_minor"] = None
    block["uncategorized"] = {"in_minor": None, "out_minor": None, "count": 0}
    block["transfers"] = {"in_minor": None, "out_minor": None, "count": 0, "net_minor": None}


def _sum_known(values: list[int | None]) -> int | None:
    """Сумма остатков только если известны все; иначе null («нет данных»), а не частичная сумма."""
    if not values or any(v is None for v in values):
        return None
    return sum(values)


def dds_compare(db: Session, period: Period, on: date | None = None) -> dict:
    """ДДС за период и за прошлый такой же период (сравнение)."""
    report = dds(db, period, on)
    try:
        prev = dds(db, period.previous(), on)
    except ValueError:  # раньше 2020 года данных нет
        report["previous"] = None
        return report
    report["previous"] = {
        "period": prev["period"], "from": prev["from"], "to": prev["to"],
        "currencies": [{"currency": b["currency"], "in_minor": b["in_minor"], "out_minor": b["out_minor"],
                        "net_minor": b["net_minor"], "complete": b["complete"], "no_data": b["no_data"],
                        "categories": {line["id"]: {"in_minor": line["in_minor"], "out_minor": line["out_minor"]}
                                       for s in b["sections"] for line in s["categories"]}}
                       for b in prev["currencies"]],
    }
    return report


# --- приходы по клиентам -------------------------------------------------------------------------------------

def income_by_client(db: Session, year: int, on: date | None = None) -> dict:
    """Клиент x месяц за год: приходы (direction in, не удаленные, кроме переводов между своими счетами), число
    платежей, дата последнего. Строка «Без клиента» показывает неразмеченное; доля неразмеченного считается от всех
    приходов валюты. Валюты не смешиваются."""
    on = on or today()
    start, end = date(year, 1, 1), date(year, 12, 31)
    transfer_ids = [c.id for c in db.scalars(select(FinCategory).where(FinCategory.direction == "transfer"))]
    month = func.extract("month", FinTransaction.occurred_on)
    q = (select(FinTransaction.currency, FinTransaction.client_id, month, func.sum(FinTransaction.amount_minor),
                func.count(), func.max(FinTransaction.occurred_on))
         .where(FinTransaction.deleted_at.is_(None), FinTransaction.direction == "in",
                FinTransaction.occurred_on >= start, FinTransaction.occurred_on <= end)
         .group_by(FinTransaction.currency, FinTransaction.client_id, month))
    if transfer_ids:
        q = q.where((FinTransaction.category_id.is_(None)) | (FinTransaction.category_id.not_in(transfer_ids)))
    names = dict(db.execute(select(Client.id, Client.name)).all()) | hidden_projects.names(db)
    blocks: dict[str, dict] = {}
    for currency, client_id, m, total, count, last in db.execute(q).all():
        block = blocks.setdefault(currency, {"rows": {}, "months": [0] * 12})
        row = block["rows"].setdefault(client_id, {
            "client_id": str(client_id) if client_id and client_id not in hidden_projects.of(db) else None,
            "client_name": names.get(client_id, "") if client_id else None,
            "months": [0] * 12, "total_minor": 0, "count": 0, "last_on": None})
        i = int(m) - 1
        row["months"][i] += int(total)
        row["total_minor"] += int(total)
        row["count"] += count
        row["last_on"] = max(row["last_on"] or last.isoformat(), last.isoformat())
        block["months"][i] += int(total)
    out = []
    for currency in sorted(blocks, key=lambda c: (c != "RUB", c)):
        b = blocks[currency]
        unlabeled = b["rows"].pop(None, None)
        rows = sorted(b["rows"].values(), key=lambda r: (
            -r["total_minor"], r["client_name"] or "", r["client_id"] or ""))
        total = sum(b["months"])
        out.append({"currency": currency, "rows": rows, "unlabeled": unlabeled, "months": b["months"],
                    "total_minor": total, "unlabeled_minor": unlabeled["total_minor"] if unlabeled else 0})
    stmts = statements(db)
    accounts = list(db.scalars(select(FinAccount).where(FinAccount.hidden_at.is_(None))
                               .order_by(FinAccount.name, FinAccount.id)))
    return {"year": year, "today": on.isoformat(), "currencies": out,
            "accounts": [{"id": str(a.id), "name": a.name, "currency": a.currency,
                          "coverage": coverage(stmts.get(a.id, []), start, end, on, a.closed_on),
                          "last_statement": last_statement(stmts.get(a.id, [])),
                          "sources": sources(stmts.get(a.id, []), start, end)} for a in accounts]}
