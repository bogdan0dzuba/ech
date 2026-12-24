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
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Callable, Optional
from urllib.parse import urlencode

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
    refused (банк отказал в этом запросе: нет права или счет не подходит), bad_answer (ответ не того вида)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Account:
    number: str = field(repr=False)
    name: str
    currency: str


@dataclass(frozen=True)
class Income:
    """Поступление. repr без данных: случайная печать не вынесет сумму и плательщика в журнал."""

    operation_id: str = field(repr=False)
    amount: Decimal = field(repr=False)
    at: Optional[datetime] = field(repr=False)
    has_time: bool = field(repr=False)
    payer: str = field(repr=False)
    purpose: str = field(repr=False)


def https_transport(path: str, headers: dict) -> "tuple[int, bytes]":
    # source_address: только IPv4, токен у банка ограничен IPv4-адресом нашего сервера
    conn = http.client.HTTPSConnection(HOST, 443, timeout=TIMEOUT, context=ssl.create_default_context(),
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
            raise BankError("bad_answer") from None

    def accounts(self) -> list[Account]:
        try:
            data = self._get(ACCOUNTS_PATH)
        except BankError as e:
            raise BankError("rejected") if e.code == "refused" else e from None  # счета не открыты: токен не годится
        if not isinstance(data, list):
            raise BankError("bad_answer")
        found = []
        for item in data:
            number = item.get("accountNumber") if isinstance(item, dict) else None
            if not isinstance(number, str) or not re.fullmatch(r"\d{20}", number):
                raise BankError("bad_answer")
            found.append(Account(number, _text(item.get("name")), str(item.get("currency") or "")))
        return found

    def incomes(self, account: Account, since: datetime, own: frozenset[str]) -> tuple[list[Income], list[Moment]]:
        """Проведенные поступления на счет с since, кроме переводов между своими счетами, старые первыми, и
        время операций, которые разобрать не удалось: одна непонятная не должна остановить остальные."""
        params = {"accountNumber": account.number, "from": since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                  "operationStatus": "Transaction", "limit": PAGE}
        found: dict[str, Income] = {}
        unclear: list[Moment] = []
        for _ in range(MAX_PAGES):
            data = self._get(STATEMENT_PATH, params)
            operations = data.get("operations") if isinstance(data, dict) else None
            if not isinstance(operations, list):
                raise BankError("bad_answer")
            for op in operations:
                try:
                    income = _income(op, own)
                except BankError:
                    unclear.append(_moment(op.get("operationDate") if isinstance(op, dict) else None))
                    continue
                if income is None:
                    continue
                if found.setdefault(income.operation_id, income).amount != income.amount:  # один номер, разные суммы
                    unclear.append((income.at, income.has_time))
            cursor = data.get("nextCursor")
            if not cursor:
                return sorted(found.values(), key=lambda x: x.at or since), unclear
            if not isinstance(cursor, str) or cursor == params.get("cursor"):
                raise BankError("bad_answer")
            params["cursor"] = cursor
        raise BankError("bad_answer")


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
    if not op_id or isinstance(raw, bool) or not isinstance(raw, (int, str, Decimal)):
        raise BankError("bad_answer")
    try:
        amount = Decimal(raw)
    except InvalidOperation:
        raise BankError("bad_answer") from None
    if not amount.is_finite():
        raise BankError("bad_answer")
    at, has_time = _moment(op.get("operationDate"))
    return Income(op_id, amount, at, has_time, _text(payer.get("name")), _text(op.get("payPurpose")))


def _moment(value) -> Moment:
    try:
        at = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None, False
    at = at if at.tzinfo else at.replace(tzinfo=UTC)
    midnight = (0, 0, 0)  # полночь UTC или Москвы: банк прислал только дату
    return at, midnight not in ((x.hour, x.minute, x.second) for x in (at.astimezone(UTC), at.astimezone(MSK)))
