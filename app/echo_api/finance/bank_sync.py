"""Операции счетов из Т-Банка в «Финансы» (Issue #1613, docs/ADMIN.md, раздел 5).

Раз в час (echo-notify) тем же токеном на просмотр, что у сообщений о приходах (echo_api.bank_income), читаем выписку
каждого счета и пишем приходы и расходы в fin_transaction. Отчеты считаются как по загруженным файлам: месяц счета это
импорт с source `api`. Загрузка файла в такой счет закрыта: одна операция попала бы в отчет дважды.

Правила:
- выписка читается целиком или не пишется вовсе: часть выписки выглядела бы как полные данные;
- последние REREAD дней перечитываются каждый раз: банк проводит операции позже их даты и может сменить номер ночной
  операции (22:00-03:00). Сменившую номер узнаем по содержанию, разметка остается;
- операция, которой в выписке больше нет, помечается удаленной; вернулась: возвращается вместе с разметкой;
- пустая выписка вместо известных операций похожа на сбой: читаем с начала года, а если и там пусто, верим только
  остатку;
- операцию, которую не разобрали, не угадываем: ее месяц в отчетах неполный, и мы перечитываем с ее дня, пока не поймем;
- перевод между своими счетами узнаем только по номеру счета. По ИНН нельзя: у предпринимателя тот же ИНН стоит и в
  переводе на личную карту, а это расход, который размечает человек;
- ведем только счета, которые выбрал владелец (bank_feed.only). Остальные скрыты, их операции помечены удаленными;
  вернут счет: читаем с начала учета, операции возвращаются с разметкой. Перевод на невыбранный счет остается переводом;
- разметку человека не меняем. В журнал только числа строк.
"""
import hashlib
import time
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Optional

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from echo_api import access, bank_income, crypto
from echo_api.bank_api import MSK, Account, BankApi, BankError, Operation
from echo_api.finance import categories, reports
from echo_api.finance.importer import _INN
from echo_api.finance.models import FinAccount, FinCategory, FinImport, FinTransaction
from echo_api.models import BankFeed, now
from echo_api.notify.digest import clean

RUN_LOCK = (97, 1613)
LEDGER_FROM = date(2026, 1, 1)  # раньше Echo AI не работал; остаток на эту дату считаем от остатка в банке
REREAD = timedelta(days=10)
EDGE = timedelta(days=2)  # у края окна дата операции могла сдвинуться: по ней «пропавшей» не считаем
EVERY = timedelta(hours=1)
RETRY = timedelta(minutes=10)  # банк не ответил или не успели прочитать все счета
DEADLINE = 60.0  # секунд на проход: в том же запуске сводки клиентам
CURRENCIES = {"643": "RUB", "810": "RUB", "840": "USD", "978": "EUR", "156": "CNY"}
MONTHS = ("январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь", "ноябрь",
          "декабрь")


def run(factory, transport=None) -> Counter:
    """Один проход. Без токена ничего не делает. Наружу только счетчики."""
    return bank_income.exclusive(factory, RUN_LOCK, lambda db: _run(db, transport))


def _due(row: BankFeed, moment: datetime) -> bool:
    if row.ledger_at is None:
        return True
    return moment - row.ledger_at >= (RETRY if row.ledger_error in ("unavailable", "tls") else EVERY)


def _run(db: Session, transport) -> Counter:
    counts: Counter = Counter()
    row, moment = db.get(BankFeed, bank_income.NAME), now()
    if row is None or not _due(row, moment):  # новый выбор счетов срок обнуляет
        return counts
    sealed, only = bytes(row.token_enc), row.only
    _choose(db, only, moment)
    try:
        api = BankApi(crypto.decrypt(sealed, *bank_income.AAD), transport, time.monotonic() + DEADLINE)
    except crypto.KeyUnavailable:
        raise
    except crypto.CryptoError:
        return _finish(db, sealed, only, moment, "key_unreadable", counts)
    db.commit()  # на время запросов к банку транзакцию не держим
    error = None
    try:
        accounts = api.accounts()
        picked = [a for a in accounts if bank_income.is_picked(only, bank_income.account_key(a))]
        if not _open(db, sealed, only, picked):
            return counts
        read = dict(db.execute(select(FinAccount.bank_key, FinAccount.bank_read_at)
                               .where(FinAccount.bank_key.is_not(None), FinAccount.hidden_at.is_(None))).all())
        db.commit()
        own = frozenset(a.number for a in accounts if a.number)
        # давно не читанные первыми: не хватит времени, продолжим с них
        for account in sorted(picked, key=lambda a: str(read.get(bank_income.account_key(a)) or "")):
            try:
                if not _account(db, api, sealed, only, account, own, moment, counts):
                    return counts  # токен или выбор счетов сменили посреди прохода
            except BankError as e:
                db.rollback()
                if e.code not in bank_income.ACCOUNT_ERRORS:
                    raise
                error = "account"
                counts["refused"] += 1
                _refuse(db, [bank_income.account_key(account)], e.code)
        if gone := [k for k in read if k and k not in {bank_income.account_key(a) for a in accounts}]:
            _refuse(db, gone, "missing")
            error = "account"
    except BankError as e:
        db.rollback()
        counts["failed_" + e.code] += 1
        error = e.code
    return _finish(db, sealed, only, moment, error, counts)


def _same(db: Session, sealed: bytes, only: Optional[list], lock: bool = False) -> bool:
    """Токен и выбор счетов те же, что в начале прохода."""
    query = select(BankFeed.token_enc, BankFeed.only)
    found = db.execute(query.with_for_update() if lock else query).one_or_none()
    return found is not None and found.token_enc == sealed and found.only == only


def _choose(db: Session, only: Optional[list], moment: datetime) -> None:
    """Скрыть счета, с которых сняли галочку, и вернуть те, на которые поставили. Месяцы снятого счета больше не
    считаются прочитанными: вернут его, и до первого удачного чтения в отчетах «нет выписки», а не полный ноль."""
    for fin in db.scalars(select(FinAccount).where(FinAccount.bank_key.is_not(None)).with_for_update()):
        picked = bank_income.is_picked(only, fin.bank_key or "")
        if not picked:  # каждый раз: прежний код после отката мог вернуть операции скрытого счета
            db.execute(update(FinTransaction).where(
                FinTransaction.account_id == fin.id, FinTransaction.is_manual.is_(False),
                FinTransaction.deleted_at.is_(None)).values(deleted_at=moment))
            db.execute(update(FinImport).where(FinImport.account_id == fin.id, FinImport.source == "api")
                       .values(status="rejected"))
        if picked == (fin.hidden_at is None):
            continue
        fin.hidden_at = None if picked else moment
        fin.bank_read_at = fin.bank_read_from = fin.bank_error = fin.bank_balance_minor = None
        access.audit(db, None, "finance.account_show" if picked else "finance.account_hide", fin.id)
    db.commit()


def _finish(db: Session, sealed: bytes, only: Optional[list], moment: datetime, error: Optional[str],
            counts: Counter) -> Counter:
    if not _same(db, sealed, only, lock=True):  # счета выбрали заново: ledger_at пуст, следующий проход прочитает
        db.rollback()
        return counts
    db.execute(update(BankFeed).where(BankFeed.name == bank_income.NAME, BankFeed.token_enc == sealed)
               .values(ledger_at=moment, ledger_error=error))
    db.commit()
    return counts


def _refuse(db: Session, keys: list[str], code: str) -> None:
    db.execute(update(FinAccount).where(FinAccount.bank_key.in_(keys)).values(bank_error=code))
    db.commit()


def _minor(amount: Optional[Decimal]) -> Optional[int]:
    """Копейки. Дробная копейка не округляется: None."""
    value = None if amount is None else amount * 100
    return int(value) if value is not None and value == value.to_integral_value() and abs(value) < 2**62 else None


def _currency(account: Account) -> str:
    return CURRENCIES.get(account.currency, account.currency)


def _open(db: Session, sealed: bytes, only: Optional[list], accounts: list[Account]) -> bool:
    """Завести новые счета до чтения выписок: счет, который банк не дал прочитать, виден в отчетах без выписок, и они
    неполные. Валюту не поняли: пока рубли, поправит первое чтение. False: токен или выбор счетов уже сменили."""
    if not _same(db, sealed, only):
        db.rollback()
        return False
    known = set(db.scalars(select(FinAccount.bank_key).where(FinAccount.bank_key.is_not(None))))
    for account in accounts:
        key, currency, last4 = bank_income.account_key(account), _currency(account), account.number[-4:]
        if key in known:
            continue
        known.add(key)
        fin = FinAccount(name=f"{clean(account.name, 60) or 'Счет'}, {'…' + last4 if last4 else 'без номера'}",
                         kind="bank", currency=currency if reports.CURRENCY_CODE.fullmatch(currency) else "RUB",
                         opening_balance_minor=0, bank_key=key, bank_last4=last4)
        db.add(fin)
        db.flush()
        access.audit(db, None, "finance.account_create", fin.id)
    db.commit()
    return True


def _account(db: Session, api: BankApi, sealed: bytes, only: Optional[list], account: Account, own: frozenset[str],
             moment: datetime, counts: Counter) -> bool:
    key, currency = bank_income.account_key(account), _currency(account)
    if not reports.CURRENCY_CODE.fullmatch(currency):
        raise BankError("bad_answer")
    start = db.scalar(select(FinAccount.bank_read_from).where(FinAccount.bank_key == key)) or LEDGER_FROM
    # у возвращенного счета (bank_read_at пуст) все операции помечены удаленными, но пустой выписке верить нельзя и тут
    known = db.scalar(select(FinTransaction.id).join(FinAccount, FinAccount.id == FinTransaction.account_id).where(
        FinAccount.bank_key == key, FinTransaction.is_manual.is_(False),
        or_(FinTransaction.deleted_at.is_(None), FinAccount.bank_read_at.is_(None)),
        FinTransaction.occurred_on >= start).limit(1))
    db.commit()
    ops, unclear = _read(api, account, start, currency, moment)
    if known and not ops and start > LEDGER_FROM:
        start = LEDGER_FROM
        ops, unclear = _read(api, account, start, currency, moment)
    # остаток годится, только если он один и тот же до и после чтения: иначе между запросами прошла операция
    after = {a.number: a.balance for a in api.accounts()}.get(account.number)
    balance = _minor(account.balance) if after == account.balance else None
    if not _same(db, sealed, only):
        db.rollback()
        return False
    transfer = categories.transfer(db)
    fin = db.scalars(select(FinAccount).where(FinAccount.bank_key == key).with_for_update()
                     .execution_options(populate_existing=True)).one()
    if fin.bank_read_at is None:
        fin.currency = currency
    elif fin.currency != currency:
        raise BankError("bad_answer")
    if known and not ops:  # отмену всех платежей доказывает только остаток, который вернулся к начальному
        inflow, outflow = reports._flows(db, fin, LEDGER_FROM, date.max)
        if (unclear or fin.opening_date != LEDGER_FROM or balance != fin.opening_balance_minor
                or inflow == outflow):  # приходы равны расходам: остаток тот же и без отмены
            raise BankError("bad_answer")
    added, removed = _reconcile(db, fin, ops, start, transfer, own, moment)
    _imports(db, fin, min([start, *(op.day for op in ops.values())]), unclear, moment)
    today = moment.astimezone(MSK).date()
    # с начала учета пусто, а операции (пусть удаленные) у счета были: читаем все заново, пока банк их не вернет
    unsure = not ops and start == LEDGER_FROM and db.scalar(select(FinTransaction.id).where(
        FinTransaction.account_id == fin.id, FinTransaction.is_manual.is_(False)).limit(1))
    if None in unclear or unsure:  # или день непонятной операции неизвестен
        fin.bank_read_from = start
    else:
        fin.bank_read_from = max(LEDGER_FROM, min([today - REREAD, *(d for d in unclear if d)]))
    fin.bank_read_at, fin.bank_error = moment, "bad_answer" if unclear else None
    fin.bank_balance_minor = balance
    if fin.opening_date is None and balance is not None and not unclear:
        inflow, outflow = reports._flows(db, fin, LEDGER_FROM, date.max)
        fin.opening_date, fin.opening_balance_minor = LEDGER_FROM, balance - inflow + outflow
    if added or removed:
        access.audit(db, None, "finance.bank_sync", fin.id, rows_new=added, rows_removed=removed)
    db.commit()
    counts.update(added=added, removed=removed, unclear=len(unclear))
    return True


def _read(api: BankApi, account: Account, start: date, currency: str,
          moment: datetime) -> tuple[dict[str, Operation], list[Optional[date]]]:
    """Операции выписки с дня start по ключам и дни тех, которым верить нельзя (None: день неизвестен)."""
    found, odd = api.operations(account, datetime(start.year, start.month, start.day, tzinfo=MSK))
    # проведенной операции в будущем не бывает: настоящего ее дня мы не знаем
    last = moment.astimezone(MSK).date() + reports.ONE_DAY
    days = [at.astimezone(MSK).date() if at else None for at, _ in odd]
    unclear = [None if d is None or d > last else d for d in days]
    ops: dict[str, Operation] = {}
    amounts: dict[tuple[str, str], Decimal] = {}
    for op in found:
        if op.day < LEDGER_FROM:
            continue
        if op.day > last:
            unclear.append(None)
        elif _minor(op.amount) is None:
            unclear.append(op.day)
        else:
            if amounts.setdefault((op.operation_id, op.direction), op.amount) != op.amount:
                unclear.append(op.day)  # один номер, разные суммы: какая верна, неизвестно
            ops.setdefault(_dedup_key(op, currency), op)
    return ops, unclear


def _dedup_key(op: Operation, currency: str) -> str:
    return hashlib.sha256(f"tbank|{op.operation_id}|{op.direction}|{_minor(op.amount)}|{currency}".encode()).hexdigest()


def _fields(op: Operation) -> dict:
    inn = op.party_inn if _INN.fullmatch(op.party_inn) else ""  # банк пишет «0», когда ИНН нет
    return {"counterparty_name": clean(op.party, 300), "counterparty_inn": inn, "purpose": clean(op.purpose, 2000)}


def _alike(direction: str, amount: Optional[int], fields: dict) -> tuple:
    return direction, amount, fields["counterparty_name"], fields["counterparty_inn"], fields["purpose"]


def _reconcile(db: Session, fin: FinAccount, ops: dict[str, Operation], start: date, transfer: Optional[FinCategory],
               own: frozenset[str], moment: datetime) -> tuple[int, int]:
    """Привести операции счета к выписке с дня start. Возвращает (добавлено, помечено удаленными)."""
    tx = FinTransaction
    window = tx.occurred_on >= start
    rows = {t.dedup_key: t for t in db.scalars(
        select(tx).where(tx.account_id == fin.id, tx.is_manual.is_(False), or_(tx.dedup_key.in_(ops), window))
        .order_by(tx.id).with_for_update().execution_options(populate_existing=True))}
    spare = [t for key, t in rows.items() if key not in ops]  # и удаленные: номер мог смениться, пока операции не было
    lost = [t for t in spare if t.deleted_at is None]
    renamed: dict[tuple, list[FinTransaction]] = {}
    for t in spare:
        renamed.setdefault(_alike(t.direction, t.amount_minor, {k: getattr(t, k) for k in (
            "counterparty_name", "counterparty_inn", "purpose")}), []).append(t)
    added = 0
    for key, op in ops.items():
        fields, amount = _fields(op), _minor(op.amount)
        row = rows.get(key)
        if row is None:  # новый номер у прежней операции: то же содержание и день не дальше соседнего
            twins = renamed.get(_alike(op.direction, amount, fields), [])
            twin = min(twins, key=lambda t: (t.deleted_at is not None, abs(t.occurred_on - op.day)), default=None)
            if twin is not None and abs(twin.occurred_on - op.day) <= reports.ONE_DAY:
                twins.remove(twin)
                if twin.deleted_at is None:
                    lost.remove(twin)
                row, row.dedup_key = twin, key
        if row is None:
            inner = transfer.id if transfer is not None and op.party_account in own else None
            row = tx(account_id=fin.id, direction=op.direction, amount_minor=amount, currency=fin.currency,
                     dedup_key=key, category_id=inner,
                     status="new" if inner is None else "categorized")
            db.add(row)
            added += 1
        row.occurred_on, row.bank_ref, row.deleted_at = op.day, op.operation_id[:120], None
        for name, value in fields.items():
            setattr(row, name, value)
    edge = start if start == LEDGER_FROM else start + EDGE
    gone = [t for t in lost if t.occurred_on >= edge]
    for t in gone:
        t.deleted_at = moment
    db.flush()
    return added, len(gone)


def _imports(db: Session, fin: FinAccount, start: date, unclear: list[Optional[date]], moment: datetime) -> None:
    """Месяцы окна как импорты source `api`: по ним отчеты знают, какие дни прочитаны и где есть непонятые операции."""
    today, month = moment.astimezone(MSK).date(), start.replace(day=1)
    while month <= today:
        end = reports._month_end(month.year, month.month)
        digest = hashlib.sha256(f"api|{fin.id}|{month.isoformat()}".encode()).hexdigest()
        imp = db.scalar(select(FinImport).where(FinImport.sha256 == digest))
        if imp is None:
            imp = FinImport(account_id=fin.id, sha256=digest, source="api", status="confirmed", format_profile="tbank",
                            filename=f"Т-Банк, {MONTHS[month.month - 1]} {month.year}", period_from=month)
            db.add(imp)
            db.flush()
        mine = (FinTransaction.account_id == fin.id, FinTransaction.occurred_on.between(month, end))
        db.execute(update(FinTransaction).where(*mine, FinTransaction.import_id.is_distinct_from(imp.id))
                   .values(import_id=imp.id).execution_options(synchronize_session=False))
        rows = db.scalar(select(func.count()).select_from(FinTransaction).where(
            *mine, FinTransaction.deleted_at.is_(None))) or 0
        imp.rows_error = sum(day is None or month <= day <= end for day in unclear)
        imp.rows_new, imp.rows_total = rows, rows + imp.rows_error
        imp.period_to, imp.uploaded_at, imp.status = min(end, today), moment, "confirmed"
        month = end + reports.ONE_DAY
