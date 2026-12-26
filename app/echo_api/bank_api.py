"""Чтение счетов и выписки Т-Банка через T-API (решение 1599, Issue #1595). Только GET к двум адресам одного узла.

Методы банка: GET /openapi/api/v4/bank-accounts (счета) и GET /openapi/api/v1/statement (операции счета, порциями по
cursor). Других запросов здесь нет и быть не должно: платежи и любая запись в банк запрещены.
Токен идет только в заголовке Authorization. Номера счетов, суммы, плательщики и ответы банка не журналируются:
наружу из модуля выходит BankError с закрытым кодом.
"""
import http.client
import json
import re
import socket
import ssl
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Callable, Optional
from urllib.parse import urlencode

from echo_api import bank_ca

HOST = "business.tbank.ru"
ACCOUNTS_PATH = "/openapi/api/v4/bank-accounts"
STATEMENT_PATH = "/openapi/api/v1/statement"
TIMEOUT = 15  # секунд на весь запрос, а не на одно чтение
MSK = timezone(timedelta(hours=3))
MAX_BODY = 8_000_000
PAGE = 1000
MAX_PAGES = 20
TOKEN_RE = re.compile(r"[A-Za-z0-9._~+/=-]{16,2000}")  # значение заголовка: без пробелов и переводов строк

Moment = tuple[Optional[datetime], bool]  # время операции (None: неизвестно) и есть ли в нем часы
# (путь с параметрами, заголовки) -> (HTTP-статус, тело)
Transport = Callable[[str, dict], "tuple[int, bytes]"]


class BankError(RuntimeError):
    """code: rejected (токен не принят), unavailable (нет связи, 5xx, 429), tls (сертификат банка не проверен),
    refused (банк отказал в этом запросе: нет права или счет не подходит), bad_answer (ответ не того вида).
    shape: вид непонятного ответа без значений (shape_of), его можно показать владельцу."""

    def __init__(self, code: str, shape: str = ""):
        super().__init__(code)
        self.code = code
        self.shape = shape


def shape_of(value, depth: int = 3) -> str:
    """Имена полей и виды значений. Самих значений нет: ни сумм, ни имен, ни номеров."""
    if isinstance(value, dict):
        if not depth:
            return "{}"
        names = ((k if re.fullmatch(r"[A-Za-z_]{1,40}", k) else "?") + ":" + shape_of(v, depth - 1)
                 for k, v in list(value.items())[:40])
        return "{" + ",".join(names) + "}"
    if isinstance(value, list):
        return "[%d%s]" % (len(value), " " + shape_of(value[0], depth) if value else "")
    if isinstance(value, str):
        return "digits%d" % len(value) if value.isdecimal() else "text"
    return {bool: "bool", type(None): "null"}.get(type(value), "number")


@dataclass(frozen=True)
class Account:
    number: str = field(repr=False)
    name: str
    currency: str
    balance: Optional[Decimal] = field(default=None, repr=False)  # None: банк не назвал


@dataclass(frozen=True)
class Income:
    """Поступление. repr без данных: случайная печать не вынесет сумму и плательщика в журнал."""

    operation_id: str = field(repr=False)
    amount: Decimal = field(repr=False)
    at: Optional[datetime] = field(repr=False)
    has_time: bool = field(repr=False)
    payer: str = field(repr=False)
    purpose: str = field(repr=False)


@dataclass(frozen=True)
class Operation:
    """Проведенная операция счета для «Финансов» (finance.bank_sync). repr без данных, как у Income."""

    operation_id: str = field(repr=False)
    direction: str
    amount: Decimal = field(repr=False)
    day: date = field(repr=False)  # по Москве
    party: str = field(repr=False)
    party_inn: str = field(repr=False)
    party_account: str = field(repr=False)
    purpose: str = field(repr=False)
    at: Optional[datetime] = field(default=None, repr=False)  # None: банк прислал только дату


def _context() -> ssl.SSLContext:
    """Обычная проверка сертификата и имени узла плюс корень Минцифры, которым подписан сертификат банка. Строгий разбор
    RFC 5280 (в Python с 3.13) выключен: браузеры его не требуют, и центр ему следовать не обязан."""
    context = ssl.create_default_context()
    context.load_verify_locations(cadata=bank_ca.PEM)
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return context


def https_transport(path: str, headers: dict) -> "tuple[int, bytes]":
    # source_address: только IPv4, токен у банка ограничен IPv4-адресом нашего сервера
    conn = http.client.HTTPSConnection(HOST, 443, timeout=TIMEOUT, context=_context(),
                                       source_address=("0.0.0.0", 0))
    try:
        conn.connect()
        return _exchange(conn, path, headers, TIMEOUT)
    finally:
        conn.close()


def _exchange(conn, path: str, headers: dict, limit: float) -> "tuple[int, bytes]":
    """Общий срок: обрыв сокета будит зависшее чтение, ответ по байту срок не продлевает."""
    sock, expired = conn.sock, threading.Event()

    def abort() -> None:
        expired.set()
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    timer = threading.Timer(limit, abort)
    timer.daemon = True
    timer.start()
    try:
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        body = resp.read(MAX_BODY + 1)
    finally:
        timer.cancel()
    if expired.is_set():
        raise TimeoutError
    if len(body) > MAX_BODY:
        raise BankError("bad_answer")
    return resp.status, body


class BankApi:
    def __init__(self, token: str, transport: Optional[Transport] = None, deadline: Optional[float] = None):
        if not TOKEN_RE.fullmatch(token):
            raise BankError("rejected")
        self._token = token
        self._transport = transport or https_transport
        self._deadline = deadline  # time.monotonic(): после него новых запросов нет
        self.odd = ""  # вид первой операции, которую не разобрали

    def _get(self, path: str, params: Optional[dict] = None):
        if self._deadline is not None and time.monotonic() > self._deadline:
            raise BankError("unavailable")
        headers = {"Authorization": "Bearer " + self._token, "Accept": "application/json",
                   "X-Request-Id": str(uuid.uuid4())}
        try:
            status, raw = self._transport(path + ("?" + urlencode(params) if params else ""), headers)
        except BankError:
            raise
        except ssl.SSLCertVerificationError:
            raise BankError("tls") from None
        except (OSError, http.client.HTTPException):
            raise BankError("unavailable") from None
        if status == 401:
            raise BankError("rejected")
        if status == 429 or status >= 500:
            raise BankError("unavailable")
        if status != 200:
            raise BankError("refused")
        try:
            return json.loads(raw, parse_float=Decimal, parse_constant=lambda _c: None)
        except (ValueError, RecursionError):
            raise BankError("bad_answer", "не JSON") from None

    def accounts(self) -> list[Account]:
        try:
            data = self._get(ACCOUNTS_PATH)
        except BankError as e:
            raise BankError("rejected") if e.code == "refused" else e from None  # счета не открыты: токен не годится
        rows = data
        if isinstance(data, dict):  # список в обертке: {"accounts": [...]}
            lists = [v for v in data.values() if isinstance(v, list)]
            rows = lists[0] if len(lists) == 1 else None
        if not isinstance(rows, list):
            raise BankError("bad_answer", "счета " + shape_of(data))
        found = []
        for item in rows:
            if not isinstance(item, dict):
                raise BankError("bad_answer", "счета " + shape_of(data))
            number = item.get("accountNumber")
            # счет без обычного номера остается в списке с отказом: остальные читаем, а владелец видит, что его нет
            number = number if isinstance(number, str) and re.fullmatch(r"\d{20}", number) else ""
            found.append(Account(number, _text(item.get("name")), str(item.get("currency") or ""),
                                 _number(_party(item, "balance").get("balance"))))
        if found and not any(a.number for a in found):
            raise BankError("bad_answer", "счета " + shape_of(data))
        return found

    def incomes(self, account: Account, since: datetime, own: frozenset[str]) -> tuple[list[Income], list[Moment]]:
        """Проведенные поступления на счет с since, кроме переводов между своими счетами, старые первыми, и
        время операций, которые разобрать не удалось: одна непонятная не должна остановить остальные. Один номер с
        разными суммами: какая верна, неизвестно, такой операции в приходах нет."""
        found: dict[str, Income] = {}
        disputed: dict[str, list[Moment]] = {}
        unclear: list[Moment] = []
        for op in self._statement(account, since):
            try:
                income = _income(op, own)
            except BankError:
                unclear.append(self._odd(op))
                continue
            if income is None:
                continue
            first = found.setdefault(income.operation_id, income)
            if first.amount != income.amount:
                disputed.setdefault(income.operation_id, [(first.at, first.has_time)]).append(
                    (income.at, income.has_time))
        for op_id, moments in disputed.items():
            del found[op_id]
            unclear.append(max(moments, key=lambda m: (m[0] is None, m[0] or since)))
        return sorted(found.values(), key=lambda x: x.at or since), unclear

    def operations(self, account: Account, since: datetime) -> tuple[list[Operation], list[Moment]]:
        """Все проведенные операции счета с since, приходы и расходы, и время тех, которые разобрать не удалось."""
        found: list[Operation] = []
        unclear: list[Moment] = []
        for op in self._statement(account, since):
            try:
                operation = _operation(op, account.currency)
            except BankError:
                unclear.append(self._odd(op))
                continue
            if operation is not None:
                found.append(operation)
        return found, unclear

    def _odd(self, op) -> Moment:
        self.odd = self.odd or "операция " + shape_of(op)
        return _moment(op.get("operationDate") if isinstance(op, dict) else None)

    def _statement(self, account: Account, since: datetime) -> list:
        """Операции выписки как их прислал банк, все порции. Не дочитали до конца: BankError, а не часть выписки."""
        params = {"accountNumber": account.number, "from": since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                  "operationStatus": "Transaction", "limit": PAGE}
        if not account.number:
            raise BankError("refused")
        result: list = []
        seen: set[str] = set()
        size = PAGE
        for _ in range(MAX_PAGES):
            try:
                data = self._get(STATEMENT_PATH, params)
            except BankError as e:
                if e.code == "refused" and "cursor" in params and size < PAGE:
                    break  # неполная порция была последней, а отметка продолжения есть всегда
                raise
            operations = data.get("operations") if isinstance(data, dict) else None
            if not isinstance(operations, list):
                raise BankError("bad_answer", "выписка " + shape_of(data))
            size, before = len(operations), len(seen)
            seen.update(json.dumps(op, sort_keys=True, default=str) for op in operations)
            result += operations
            cursor = data.get("nextCursor")
            # nextCursor может прийти и тогда, когда продолжать нечего (так делает песочница банка). Конец это неполная
            # порция без новых операций; полная значит, что банк не учел отметку и остаток выписки мы не видели
            if not cursor:
                break
            if len(seen) == before:
                if size >= PAGE:
                    raise BankError("bad_answer", "выписка: полная порция повторилась")
                break
            if not isinstance(cursor, (str, int)) or cursor == params.get("cursor") and size >= PAGE:
                raise BankError("bad_answer", "выписка: отметка продолжения " + shape_of(cursor))
            if cursor == params.get("cursor"):
                break
            params["cursor"] = cursor
        else:
            raise BankError("bad_answer", "выписка длиннее %d порций" % MAX_PAGES)
        return result


def _number(value) -> Optional[Decimal]:
    """Число из ответа банка. None: числа нет, это не ноль."""
    if isinstance(value, bool) or not isinstance(value, (int, str, Decimal)):
        return None
    try:
        number = Decimal(value)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _text(value) -> str:
    return value.encode("utf-8", "ignore").decode() if isinstance(value, str) else ""  # без одиночных суррогатов


def _party(op: dict, key: str) -> dict:
    value = op.get(key)
    return value if isinstance(value, dict) else {}


def _income(op, own: frozenset[str]) -> Optional[Income]:
    """None: списание, непроведенная операция или свой перевод. Незнакомая форма: BankError, а не тихий пропуск."""
    if not isinstance(op, dict):
        raise BankError("bad_answer")
    kind = op.get("typeOfOperation")
    if kind == "Debit":
        return None
    if kind != "Credit":
        raise BankError("bad_answer")
    if op.get("operationStatus") not in (None, "Transaction"):
        return None
    payer, receiver = _party(op, "payer"), _party(op, "receiver")
    inn = _text(payer.get("inn")).strip()
    same_person = inn.strip("0") != "" and inn == _text(receiver.get("inn")).strip()  # «0» банк пишет, когда ИНН нет
    if same_person or _text(payer.get("acct") or payer.get("account")) in own:
        return None
    op_id = _text(op.get("operationId"))
    raw = op.get("accountAmount")
    if raw is None:
        raw = op.get("operationAmount")
    amount = _number(raw)
    if not op_id or amount is None:
        raise BankError("bad_answer")
    at, has_time = _moment(op.get("operationDate"))
    return Income(op_id, amount, at, has_time, _text(payer.get("name")), _text(op.get("payPurpose")))


def _operation(op, currency: str) -> Optional[Operation]:
    """None: непроведенная операция. Без номера, даты или суммы в валюте счета: BankError, в отчет ее брать нельзя."""
    if not isinstance(op, dict):
        raise BankError("bad_answer")
    direction = {"Credit": "in", "Debit": "out"}.get(_text(op.get("typeOfOperation")))
    if direction is None:
        raise BankError("bad_answer")
    if op.get("operationStatus") not in (None, "Transaction"):
        return None
    raw = op.get("accountAmount")
    if raw is None and str(op.get("operationCurrencyDigitalCode") or currency) == currency:
        raw = op.get("operationAmount")
    amount, op_id = _number(raw), _text(op.get("operationId"))
    if amount is not None and direction == "out":
        amount = abs(amount)  # списание со знаком минус это то же списание
    at, has_time = _moment(op.get("operationDate"))
    if not op_id or at is None or amount is None or amount <= 0:
        raise BankError("bad_answer")
    party = _party(op, "payer" if direction == "in" else "receiver")
    other = _party(op, "counterParty")
    name, inn = (_text(party.get(k)) or _text(other.get(k)) for k in ("name", "inn"))
    account = _text(party.get("acct") or party.get("account") or other.get("account"))
    purpose = _text(op.get("payPurpose")) or _text(op.get("description"))
    return Operation(op_id, direction, amount, at.astimezone(MSK).date(), name, inn.strip(), account, purpose,
                     at if has_time else None)


def _moment(value) -> Moment:
    try:
        at = datetime.fromisoformat(value)
        at = at if at.tzinfo else at.replace(tzinfo=UTC)
        both = at.astimezone(UTC), at.astimezone(MSK)
    except (TypeError, ValueError, OverflowError):  # OverflowError: 0001 или 9999 год
        return None, False
    midnight = (0, 0, 0)  # полночь UTC или Москвы: банк прислал только дату
    return at, midnight not in ((x.hour, x.minute, x.second) for x in both)
