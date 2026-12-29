"""Операции счетов из Т-Банка в «Финансы» (Issue #1613, docs/ADMIN.md, раздел 5).

Раз в час (echo-notify) тем же токеном на просмотр, что у сообщений о приходах (echo_api.bank_income), читаем выписку
каждого счета и пишем приходы и расходы в fin_transaction. Отчеты считаются как по загруженным файлам: месяц счета это
импорт с source `api`. Загрузка файла в такой счет закрыта: одна операция попала бы в отчет дважды.

Правила:
- выписка читается целиком или не пишется вовсе: часть выписки выглядела бы как полные данные;
- последние REREAD дней перечитываются каждый раз: банк проводит операции позже их даты и может сменить номер ночной
  операции (22:00-03:00). Сменившую номер узнаем по содержанию, времени и счету второй стороны, разметка остается.
  Подходят несколько строк с разной разметкой: не угадываем, операции придут без разметки, решит человек (_renamed);
- у одного номера две суммы: не берем ни одну, месяц неполный, пока банк не оставит верную;
- операция, которой в выписке больше нет, помечается удаленной; вернулась: возвращается вместе с разметкой;
- пустая выписка вместо известных операций похожа на сбой: читаем с начала года, а если и там пусто, верим только
  остатку;
- операцию, которую не разобрали, не угадываем: ее месяц в отчетах неполный, и мы перечитываем с ее дня, пока не поймем;
- статью перевода между своими счетами ставим и снимаем сами, пока ее не тронул человек. Его выбор не меняем, а если
  банк исправил реквизиты и они ему противоречат, ставим пометку needs_check;
- токен другой компании: счета прежней скрыты (detach), суммы двух компаний в отчетах не складываются;
- перевод между своими счетами узнаем только по номеру счета. По ИНН нельзя: у предпринимателя тот же ИНН стоит и в
  переводе на личную карту, а это расход, который размечает человек;
- читаем счета, которые выбрал владелец (bank_feed.only), показываем те, что он выбрал для отчетов (bank_income.shown):
  выбор меняет только пометку счета hidden_at, операции и их связи с оплатами и расходами остаются как были. Перевод на
  невыбранный счет остается переводом;
- счет, который закрыл человек (closed_on), может исчезнуть из банка или не отдать выписку: это не ошибка чтения. Пришла
  операция позже даты закрытия: дату снимаем, счет снова ждет выписок;
- разметку человека не меняем. В журнал только числа строк.
"""
import hashlib
import hmac
import time
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import NamedTuple, Optional

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from echo_api import access, bank_income, crypto
from echo_api.bank_api import MSK, Account, BankApi, BankError, Operation
from echo_api.finance import categories, reports
from echo_api.finance.cost_models import SiteCost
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


class Choice(NamedTuple):
    """Выбор владельца: операции каких счетов получать и какие счета видны в отчетах. None: все, и новые тоже."""
    read: Optional[list]
    show: Optional[list]


def _choice(row) -> Choice:
    return Choice(row.only, bank_income.shown(row))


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
    sealed, only = bytes(row.token_enc), _choice(row)
    if not _choose(db, sealed, only, moment):
        return counts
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
        picked = [a for a in accounts if bank_income.is_picked(only.read, bank_income.account_key(a))]
        named = {bank_income.account_key(a) for a in accounts}
        listed = [a for a in accounts if a in picked or bank_income.is_picked(only.show, bank_income.account_key(a))]
        if not _open(db, sealed, only, listed, named, moment):
            return counts
        known = db.execute(select(FinAccount.bank_key, FinAccount.bank_read_at, FinAccount.hidden_at)
                           .where(FinAccount.bank_key.is_not(None))).all()
        read = {a.bank_key: a.bank_read_at for a in known}
        closed = set(db.scalars(select(FinAccount.bank_key).where(FinAccount.closed_on.is_not(None))))
        db.commit()
        own = frozenset(a.number for a in accounts if a.number)
        # давно не читанные первыми: не хватит времени, продолжим с них
        for account in sorted(picked, key=lambda a: str(read.get(bank_income.account_key(a)) or "")):
            try:
                if not _account(db, api, sealed, only, account, own, moment, counts):
                    return counts  # токен или выбор счетов сменили посреди прохода
                counts["read"] += 1
            except BankError as e:
                db.rollback()
                if e.code not in bank_income.ACCOUNT_ERRORS:
                    raise
                if bank_income.account_key(account) not in closed:
                    error = "account"
                counts["refused"] += 1
                _refuse(db, [bank_income.account_key(account)], e.code)
        if gone := [a.bank_key for a in known if a.bank_key and a.hidden_at is None and a.bank_key not in named
                    and bank_income.is_picked(only.read, a.bank_key)]:
            _refuse(db, gone, "missing")
            if not closed.issuperset(gone):
                error = "account"
    except BankError as e:
        db.rollback()
        counts["failed_" + e.code] += 1
        error = e.code
    return _finish(db, sealed, only, moment, error, counts)


def _same(db: Session, sealed: bytes, only: Choice, lock: bool = False) -> bool:
    """Токен и выбор счетов те же, что в начале прохода."""
    query = select(BankFeed.token_enc, BankFeed.only, BankFeed.shown)
    found = db.execute(query.with_for_update() if lock else query).one_or_none()
    return found is not None and found.token_enc == sealed and _choice(found) == only


def _switch(db: Session, fin: FinAccount, show: bool, moment: datetime) -> None:
    """Скрыть счет или вернуть его в отчеты. Операции, месяцы и отметки о чтении не меняем."""
    if show and fin.hidden_at is not None:
        _revive(db, fin, fin.hidden_at)
    fin.hidden_at = None if show else moment
    access.audit(db, None, "finance.account_show" if show else "finance.account_hide", fin.id)


def _revive(db: Session, fin: FinAccount, hidden_at: datetime) -> None:
    """Прежний выпуск, скрывая счет, помечал его операции удаленными, а месяцы отмененными. Узнаем это по месяцам: месяц
    из банка больше никто не отменяет. Снимаем обе пометки, а ближайшее чтение сверит все с начала учета. Строки,
    которые заменила операция с другой суммой (ключ del:), не возвращаем. Вернулось не столько операций, сколько было
    при последнем чтении месяца: он остается без выписки, а не становится полным без денег."""
    months = list(db.scalars(select(FinImport).where(
        FinImport.account_id == fin.id, FinImport.source == "api", FinImport.status == "rejected")))
    if not months:
        return
    db.execute(update(FinTransaction).where(
        FinTransaction.account_id == fin.id, FinTransaction.is_manual.is_(False),
        FinTransaction.dedup_key.not_like("del:%"), FinTransaction.deleted_at >= hidden_at - timedelta(minutes=1))
        .values(deleted_at=None))
    back = dict(db.execute(select(FinTransaction.import_id, func.count()).where(
        FinTransaction.account_id == fin.id, FinTransaction.deleted_at.is_(None))
        .group_by(FinTransaction.import_id)).all())
    for month in months:
        if back.get(month.id, 0) == month.rows_new:
            month.status = "confirmed"
    fin.bank_read_from = None


def on_screen(db: Session) -> set[str]:
    """Ключи счетов банка, которые сейчас видны в отчетах."""
    return set(db.scalars(select(FinAccount.bank_key).where(FinAccount.bank_key.is_not(None),
                                                            FinAccount.hidden_at.is_(None))))


def refusals(db: Session) -> dict[str, str]:
    """Счета банка, которые не удалось прочитать в «Финансы»: ключ и причина. Отказ по закрытому счету не ошибка."""
    query = select(FinAccount.bank_key, FinAccount.bank_error).where(FinAccount.closed_on.is_(None))
    return {key: code for key, code in db.execute(query) if key and code}


def _bank_accounts(db: Session) -> list[FinAccount]:
    return list(db.scalars(select(FinAccount).where(FinAccount.bank_key.is_not(None)).order_by(FinAccount.id)
                           .with_for_update().execution_options(populate_existing=True)))


def detach(db: Session, keys: set[str]) -> None:
    """Подключили другую компанию (bank_income.set_token): счета прежней скрыть, операции и разметка остаются в базе и
    вернутся с ее токеном. Общий счет есть (токен удалили и ввели снова): компания та же. commit за вызвавшим."""
    accounts = [fin for fin in _bank_accounts(db) if fin.hidden_at is None]
    if any(fin.bank_key in keys for fin in accounts):
        return
    for fin in accounts:
        _switch(db, fin, False, now())


def _choose(db: Session, sealed: bytes, only: Choice, moment: datetime) -> bool:
    """Привести счета к выбору в начале прохода: обычно это уже сделал set_accounts. False: токен или выбор сменили.
    Порядок замков как у set_token: подключение, потом счета."""
    if not _same(db, sealed, only, lock=True):
        db.rollback()
        return False
    arrange(db, db.get_one(BankFeed, bank_income.NAME, populate_existing=True), moment)
    db.commit()
    return True


def arrange(db: Session, row: BankFeed, moment: datetime) -> None:
    """Скрыть счета, которые убрали из отчетов, и вернуть те, что выбрали. commit за вызвавшим.
    Скрытый счет не из этого подключения принадлежит другой компании и сам не возвращается. Закрытый счет, которого на
    экране выбора уже нет, остается как был: галочку с него никто не снимал, а его история в отчетах."""
    only, listed = _choice(row), {a["key"] for a in row.accounts}
    for fin in _bank_accounts(db):
        key, seen = fin.bank_key or "", fin.hidden_at is None
        if key in listed and not bank_income.is_picked(only.read, key):
            fin.bank_error = None  # не читаем: прежний отказ банка больше ничего не значит
        if fin.closed_on is not None and seen and key not in listed:
            continue
        show = bank_income.is_picked(only.show, key) and (seen or key in listed)
        if show != seen:
            _switch(db, fin, show, moment)


def _finish(db: Session, sealed: bytes, only: Choice, moment: datetime, error: Optional[str],
            counts: Counter) -> Counter:
    if not _same(db, sealed, only, lock=True):  # счета выбрали заново: ledger_at пуст, следующий проход прочитает
        db.rollback()
        return counts
    db.execute(update(BankFeed).where(BankFeed.name == bank_income.NAME, BankFeed.token_enc == sealed)
               .values(ledger_at=moment, ledger_error=error))
    db.commit()
    return counts


def _refuse(db: Session, keys: list[str], code: str) -> None:
    db.execute(select(FinAccount.id).where(FinAccount.bank_key.in_(keys)).order_by(FinAccount.id).with_for_update())
    db.execute(update(FinAccount).where(FinAccount.bank_key.in_(keys)).values(bank_error=code))
    db.commit()


def _minor(amount: Optional[Decimal]) -> Optional[int]:
    """Копейки. Дробная копейка не округляется: None."""
    value = None if amount is None else amount * 100
    return int(value) if value is not None and value == value.to_integral_value() and abs(value) < 2**62 else None


def _currency(account: Account) -> str:
    return CURRENCIES.get(account.currency, account.currency)


def _open(db: Session, sealed: bytes, only: Choice, accounts: list[Account], named: set[str],
          moment: datetime) -> bool:
    """Завести новые счета до чтения выписок: счет, который банк не дал прочитать или который показывают, но не
    получают, виден в отчетах без выписок, и они неполные. Валюту не поняли: пока рубли, поправит первое чтение.
    False: токен или выбор счетов уже сменили."""
    if not _same(db, sealed, only, lock=True):
        db.rollback()
        return False
    known = set()
    for fin in _bank_accounts(db):
        known.add(fin.bank_key)
        if fin.hidden_at is not None and fin.bank_key in named and bank_income.is_picked(only.show, fin.bank_key):
            _switch(db, fin, True, moment)  # банк назвал счет сам, без замены токена
    for account in accounts:
        key, currency, last4 = bank_income.account_key(account), _currency(account), account.number[-4:]
        if key in known:
            continue
        known.add(key)
        fin = FinAccount(name=f"{clean(account.name, 60) or 'Счет'}, {'…' + last4 if last4 else 'без номера'}",
                         kind="bank", currency=currency if reports.CURRENCY_CODE.fullmatch(currency) else "RUB",
                         opening_balance_minor=0, bank_key=key, bank_last4=last4,
                         hidden_at=None if bank_income.is_picked(only.show, key) else moment)
        db.add(fin)
        db.flush()
        access.audit(db, None, "finance.account_create", fin.id)
    db.commit()
    return True


def _account(db: Session, api: BankApi, sealed: bytes, only: Choice, account: Account, own: frozenset[str],
             moment: datetime, counts: Counter) -> bool:
    key, currency = bank_income.account_key(account), _currency(account)
    if not reports.CURRENCY_CODE.fullmatch(currency):
        raise BankError("bad_answer")
    start = db.scalar(select(FinAccount.bank_read_from).where(FinAccount.bank_key == key)) or LEDGER_FROM
    mine = select(FinAccount.id).where(FinAccount.bank_key == key).scalar_subquery()
    if db.scalar(select(FinTransaction.id).where(  # строки прежней версии: один раз перечитать все и дополнить
            FinTransaction.account_id == mine, FinTransaction.is_manual.is_(False),
            FinTransaction.deleted_at.is_(None), FinTransaction.category_auto.is_(None)).limit(1)):
        start = LEDGER_FROM
    # прежний выпуск у возвращенного счета стирал bank_read_at: пустой выписке верить нельзя и тут
    known = db.scalar(select(FinTransaction.id).join(FinAccount, FinAccount.id == FinTransaction.account_id).where(
        FinAccount.bank_key == key, FinTransaction.is_manual.is_(False),
        or_(FinTransaction.deleted_at.is_(None), FinAccount.bank_read_at.is_(None)),
        FinTransaction.occurred_on >= start).limit(1))
    db.commit()
    ops, unclear, disputed = _read(api, account, start, currency, moment)
    if known and not ops and not disputed and start > LEDGER_FROM:
        start = LEDGER_FROM
        ops, unclear, disputed = _read(api, account, start, currency, moment)
    # остаток годится, только если он один и тот же до и после чтения: иначе между запросами прошла операция
    after = {a.number: a.balance for a in api.accounts()}.get(account.number)
    balance = _minor(account.balance) if after == account.balance else None
    if not _same(db, sealed, only, lock=True):  # до записи: чужая компания не вернется посреди прохода
        db.rollback()
        return False
    transfer = categories.transfer(db)
    fin = db.scalars(select(FinAccount).where(FinAccount.bank_key == key).with_for_update()
                     .execution_options(populate_existing=True)).one_or_none()
    if fin is None:  # счет без операций убрали посреди прохода (ledger_routes.remove_account): заведет следующий
        db.rollback()
        return False
    if fin.bank_read_at is None:
        fin.currency = currency
    elif fin.currency != currency:
        raise BankError("bad_answer")
    # отмену всех платежей доказывает только остаток, который вернулся к начальному
    if known and not ops and not disputed:
        inflow, outflow = reports._flows(db, fin, LEDGER_FROM, date.max)
        if (unclear or fin.opening_date != LEDGER_FROM or balance != fin.opening_balance_minor
                or inflow == outflow):  # приходы равны расходам: остаток тот же и без отмены
            raise BankError("bad_answer")
    done = _reconcile(db, fin, ops, disputed, start, transfer, own, moment)
    added, removed = done["added"], done["removed"]
    _imports(db, fin, min([start, *(op.day for op in ops.values())]), unclear, moment)
    today = moment.astimezone(MSK).date()
    # с начала учета пусто, а операции (пусть удаленные) у счета были: читаем все заново, пока банк их не вернет
    unsure = not ops and start == LEDGER_FROM and db.scalar(select(FinTransaction.id).where(
        FinTransaction.account_id == fin.id, FinTransaction.is_manual.is_(False)).limit(1))
    if None in unclear or unsure:  # или день непонятной операции неизвестен
        fin.bank_read_from = start
    else:
        # с запасом: у края окна «пропавшую» операцию не снимаем, и лишнее в спорный день осталось бы в отчете
        fin.bank_read_from = max(LEDGER_FROM, min([today - REREAD, *(d - EDGE for d in unclear if d)]))
    fin.bank_read_at, fin.bank_error = moment, "bad_answer" if unclear else None
    fin.bank_balance_minor = balance
    if fin.opening_date is None and balance is not None and not unclear:
        inflow, outflow = reports._flows(db, fin, LEDGER_FROM, date.max)
        fin.opening_date, fin.opening_balance_minor = LEDGER_FROM, balance - inflow + outflow
    closed = fin.closed_on  # операция позже закрытия, пусть и непонятная или без дня: счет еще живой
    if closed is not None and (any(d is None or d > closed for d in unclear) or db.scalar(
            select(FinTransaction.id).where(FinTransaction.account_id == fin.id, FinTransaction.deleted_at.is_(None),
                                            FinTransaction.occurred_on > closed).limit(1))):
        fin.closed_on = None
        access.audit(db, None, "finance.account_reopen", fin.id)
    if added or removed:
        access.audit(db, None, "finance.bank_sync", fin.id, rows_new=added, rows_removed=removed)
    db.commit()
    counts.update(done, unclear=len(unclear))
    return True


def _read(api: BankApi, account: Account, start: date, currency: str,
          moment: datetime) -> tuple[dict[str, Operation], list[Optional[date]], set[tuple[str, str]]]:
    """Операции выписки с дня start по ключам, дни тех, которым верить нельзя (None: день неизвестен), и номера с
    несколькими суммами: какая верна, неизвестно, в операции они не попадают."""
    found, odd = api.operations(account, datetime(start.year, start.month, start.day, tzinfo=MSK))
    # проведенной операции в будущем не бывает: настоящего ее дня мы не знаем
    last = moment.astimezone(MSK).date() + reports.ONE_DAY
    days = [at.astimezone(MSK).date() if at else None for at, _ in odd]
    unclear = [None if d is None or d > last else d for d in days]
    ops: dict[str, Operation] = {}
    amounts: dict[tuple[str, str], Decimal] = {}
    disputed: dict[tuple[str, str], set[date]] = {}
    for op in found:
        if op.day < LEDGER_FROM:
            continue
        if op.day > last:
            unclear.append(None)
        elif _minor(op.amount) is None:
            unclear.append(op.day)
        else:
            if amounts.setdefault((op.operation_id, op.direction), op.amount) != op.amount:
                disputed[op.operation_id, op.direction] = set()
            ops.setdefault(_dedup_key(op, currency), op)
    for key, op in list(ops.items()):
        if (op.operation_id, op.direction) in disputed:
            disputed[op.operation_id, op.direction].add(ops.pop(key).day)
    unclear += [day for days_of in disputed.values() for day in days_of]
    return ops, unclear, {(op_id[:120], direction) for op_id, direction in disputed}


def _dedup_key(op: Operation, currency: str) -> str:
    return hashlib.sha256(f"tbank|{op.operation_id}|{op.direction}|{_minor(op.amount)}|{currency}".encode()).hexdigest()


def _fields(op: Operation) -> dict:
    inn = op.party_inn if _INN.fullmatch(op.party_inn) else ""  # банк пишет «0», когда ИНН нет
    return {"counterparty_name": clean(op.party, 300), "counterparty_inn": inn, "purpose": clean(op.purpose, 2000)}


def _party_key(number: str) -> str:
    """Метка счета второй стороны: сам номер не храним. Первые 4 знака называют ключ шифрования: после его смены метки
    не сравниваем."""
    if not number:
        return ""
    key = crypto.derive("bank-party")
    return hashlib.sha256(key).hexdigest()[:4] + hmac.new(key, number.encode(), hashlib.sha256).hexdigest()[:20]


def _other_party(a: str, b: str) -> bool:
    """Точно разные счета. Один неизвестен или ключ сменился: не знаем, значит не «разные»."""
    return bool(a and b) and a[:4] == b[:4] and a != b


def _alike(direction: str, amount: Optional[int], fields: dict) -> tuple:
    return direction, amount, fields["counterparty_name"], fields["counterparty_inn"], fields["purpose"]


def _marks(db: Session, rows: list[FinTransaction]) -> dict:
    """Что решил человек о каждой строке. Пусто (_BLANK): ничего, и строку можно отдать любой из похожих операций."""
    costs = dict(db.execute(select(SiteCost.fin_transaction_id, SiteCost.id).where(
        SiteCost.fin_transaction_id.in_([t.id for t in rows]), SiteCost.voided_at.is_(None))).all()) if rows else {}
    return {t.id: (t.client_id, t.category_id, t.status, t.note, costs.get(t.id)) for t in rows}


_BLANK = (None, None, "new", "", None)


def _settle(ops: list[tuple[str, Operation]], rows: list[FinTransaction], marks: dict) -> Optional[dict]:
    """Раздать строки операциям, которые по содержанию не различить. None: разметка у строк разная или размеченных строк
    меньше, чем операций, и чей это клиент, решать человеку."""
    live = [t for t in rows if t.deleted_at is None]
    rows = live if len(ops) <= len(live) else rows
    found = {marks[t.id] for t in rows}
    if len(found) > 1 or found != {_BLANK} and len(ops) > len(rows):
        return None
    pairs, free = {}, list(rows)
    for key, op in ops:
        near = [t for t in free if abs(t.occurred_on - op.day) <= reports.ONE_DAY]
        if near:
            pairs[key] = min(near, key=lambda t: (t.deleted_at is not None, abs(t.occurred_on - op.day)))
            free.remove(pairs[key])
    return pairs


def _renamed(db: Session, fresh: dict[str, Operation], spare: list[FinTransaction]
             ) -> tuple[dict[str, FinTransaction], list[FinTransaction], int]:
    """Операции под новым номером: чья это прежняя строка. Содержание то же и день не дальше соседнего. Сначала по
    точному времени и счету второй стороны, потом все, что друг другу подходит (ночью время могло сдвинуться, но другой
    счет это другая операция). Возвращает пары, строки, которые без угадывания не раздать, и число операций,
    ждущих человека."""
    pairs: dict[str, FinTransaction] = {}
    doubtful: list[FinTransaction] = []
    waiting: set[str] = set()
    marks = _marks(db, spare)
    alike: dict[tuple, tuple[list, list]] = {}
    for t in spare:
        same = {k: getattr(t, k) for k in ("counterparty_name", "counterparty_inn", "purpose")}
        alike.setdefault(_alike(t.direction, t.amount_minor, same), ([], []))[1].append(t)
    for key, op in fresh.items():
        if group := alike.get(_alike(op.direction, _minor(op.amount), _fields(op))):
            group[0].append((key, op))

    def settle(ops: list, rows: list) -> None:
        got = _settle(ops, rows, marks)
        if got is None:
            doubtful.extend(rows)
            waiting.update(key for key, _ in ops)
        pairs.update(got or {})

    for ops, rows in alike.values():
        exact: dict[tuple, tuple[list, list]] = {}
        for key, op in ops:
            if op.at is not None:
                exact.setdefault((op.at, _party_key(op.party_account)), ([], []))[0].append((key, op))
        for t in rows:
            if (t.bank_at, t.party_key) in exact:
                exact[t.bank_at, t.party_key][1].append(t)
        for some, mine in exact.values():
            if mine:
                settle(some, mine)
        ops = [x for x in ops if x[0] not in pairs and x[0] not in waiting]
        gone = {t.id for t in [*pairs.values(), *doubtful]}
        rows = [t for t in rows if t.id not in gone]
        while ops:  # очередная связка: операции и строки, которые подходят друг другу хотя бы через соседей
            some, mine = [ops.pop(0)], []
            for _ in range(len(ops) + len(rows) + 1):
                mine += [t for t in rows if t not in mine and any(_fits(op, t) for _, op in some)]
                more = [x for x in ops if any(_fits(x[1], t) for t in mine)]
                if not more:
                    break
                some += more
                ops = [x for x in ops if x not in more]
            if mine:
                settle(some, mine)
    return pairs, doubtful, len(waiting)


def _fits(op: Operation, row: FinTransaction) -> bool:
    return (abs(row.occurred_on - op.day) <= reports.ONE_DAY
            and not _other_party(row.party_key, _party_key(op.party_account)))


def _retag(row: FinTransaction, op: Operation, own: frozenset[str], was: str, transfer: Optional[FinCategory],
           transfers: set) -> None:
    """Статья перевода между своими счетами после того, как банк назвал реквизиты. was: прежняя метка второй стороны."""
    inner, marked = op.party_account in own, row.category_id in transfers
    if row.category_auto is None:  # строка прежней версии: кто поставил статью, неизвестно, судим по реквизитам
        row.category_auto = (row.client_id is None and marked == inner and (marked or row.category_id is None))
        row.needs_check = bool(op.party_account) and row.category_id is not None and marked != inner
        return
    moved = _other_party(was, row.party_key)
    if not row.category_auto or row.client_id is not None or row.status == "confirmed":
        row.needs_check = row.needs_check or moved and marked != inner
    elif inner and row.category_id is None and transfer is not None:
        row.category_id, row.status = transfer.id, "categorized"
    elif moved and not inner and marked:
        row.category_id, row.status = None, "new"


def _reconcile(db: Session, fin: FinAccount, ops: dict[str, Operation], disputed: set[tuple[str, str]], start: date,
               transfer: Optional[FinCategory], own: frozenset[str], moment: datetime) -> Counter:
    """Привести операции счета к выписке с дня start. Считает добавленные, помеченные удаленными и ждущие человека."""
    tx = FinTransaction
    window = tx.occurred_on >= start
    rows = {t.dedup_key: t for t in db.scalars(
        select(tx).where(tx.account_id == fin.id, tx.is_manual.is_(False), tx.dedup_key.not_like("del:%"),
                          or_(tx.dedup_key.in_(ops), window))
        .order_by(tx.id).with_for_update().execution_options(populate_existing=True))}
    # и удаленные: номер мог смениться, пока операции не было. Строку со спорной суммой не трогаем
    spare = [t for key, t in rows.items() if key not in ops and (t.bank_ref, t.direction) not in disputed]
    # номер на месте, а сумма другая: номер не менялся, похожий платеж рядом это другой платеж
    numbers = {(op.operation_id[:120], op.direction) for op in ops.values()}
    pairs, doubtful, waiting = _renamed(db, {k: op for k, op in ops.items() if k not in rows},
                                        [t for t in spare if (t.bank_ref, t.direction) not in numbers])
    transfers = set(db.scalars(select(FinCategory.id).where(FinCategory.direction == "transfer")))
    taken = {t.id for t in pairs.values()}
    lost = [t for t in spare if t.deleted_at is None and t.id not in taken]
    counts = Counter(added=0, removed=0, doubtful=waiting, to_check=0)
    for key, op in ops.items():
        row = rows.get(key) or pairs.get(key)
        if row is None:
            row = tx(account_id=fin.id, direction=op.direction, amount_minor=_minor(op.amount), currency=fin.currency,
                     status="new", party_key="", category_auto=True, needs_check=False)
            db.add(row)
            counts["added"] += 1
        row.dedup_key = key
        row.occurred_on, row.bank_ref, row.deleted_at = op.day, op.operation_id[:120], None
        row.bank_at, was = op.at, row.party_key
        row.party_key = _party_key(op.party_account) or was
        for name, value in _fields(op).items():
            setattr(row, name, value)
        flagged = row.needs_check
        _retag(row, op, own, was, transfer, transfers)
        counts["to_check"] += row.needs_check and not flagged
    edge = start if start == LEDGER_FROM else start + EDGE
    # тот же номер пришел с другой суммой: прежняя неверна, в какой бы день окна она ни стояла
    wrong = [t for t in spare if t.id not in taken and (t in doubtful or (t.bank_ref, t.direction) in numbers)]
    gone = [t for t in lost if t.occurred_on >= edge or t in wrong]
    for t in gone:
        t.deleted_at = moment
    for t in wrong:  # решение о ней уже у человека: своего клиента новой похожей операции она отдать не должна
        t.dedup_key = f"del:{t.id}"
    counts["removed"] = len(gone)
    db.flush()
    if start == LEDGER_FROM:  # прочитано все: остались строки со спорной суммой, второй раз ради них не перечитываем
        db.execute(update(tx).where(tx.account_id == fin.id, tx.is_manual.is_(False), tx.deleted_at.is_(None),
                                    tx.category_auto.is_(None)).values(category_auto=False)
                   .execution_options(synchronize_session=False))
    return counts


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
