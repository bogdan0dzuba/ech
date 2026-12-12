"""Загрузка выписок CSV (docs/ADMIN.md, раздел 5; Issue #68): разбор, предпросмотр, подтверждение одной транзакцией.

Шаблон CSV: date, direction, amount, currency, counterparty_name, counterparty_inn, purpose, bank_ref. Неизвестные
колонки = «нужен профиль»: файл не угадывается и не импортируется частично. Сумма в рублях с копейками переводится
в целые копейки через Decimal (больше двух знаков или не число = ошибка строки, не округление). XLSX пока не
поддержан (отдельная задача). Содержимое выписок (ПДн плательщиков) в журналы и логи не пишется."""
import csv
import hashlib
import io
import os
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from echo_api.finance.models import FinTransaction

MAX_BYTES = 10 * 1024 * 1024
MAX_ROWS = 20000
TEMPLATE_COLUMNS = ("date", "direction", "amount", "currency", "counterparty_name", "counterparty_inn", "purpose",
                    "bank_ref")
TEMPLATE_CSV = (",".join(TEMPLATE_COLUMNS)
                + "\n2026-12-01,in,15000.00,RUB,ООО Ромашка,7700000000,Оплата по счету 12,PP-001\n")
_CURRENCY = re.compile(r"[A-Z]{3}")
_INN = re.compile(r"([0-9]{10}|[0-9]{12})?")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class ImportRefused(ValueError):
    """code: needs_profile, too_large, empty, bad_encoding, too_many_rows."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class Row:
    line: int
    occurred_on: date
    direction: str
    amount_minor: int
    currency: str
    counterparty_name: str
    counterparty_inn: str
    purpose: str
    bank_ref: str
    dedup_key: str = ""


@dataclass
class Parsed:
    rows: list[Row] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)  # {line, code}: без содержимого строки
    period_from: date | None = None
    period_to: date | None = None

    @property
    def total(self) -> int:
        return len(self.rows) + len(self.errors)


_AMOUNT = re.compile(r"[0-9]+(\.[0-9]+)?")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def to_minor(text: str) -> int:
    """'1234.56' -> 123456. Запятая как разделитель допустима. Больше двух знаков, ноль, минус, не число: ValueError."""
    raw = (text or "").strip().replace(" ", "").replace(" ", "").replace(",", ".")
    if not _AMOUNT.fullmatch(raw) or len(raw) > 20:
        raise ValueError("amount")
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise ValueError("amount") from None
    if not value.is_finite() or value <= 0 or value != value.quantize(Decimal("0.01")):
        raise ValueError("amount")
    minor = int(value * 100)
    if minor >= 2**62:
        raise ValueError("amount")
    return minor


def _clean(text: str, limit: int) -> str:
    value = " ".join((text or "").split())
    if _CONTROL.search(value):
        raise ValueError("text")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("text") from None
    if len(value) > limit:
        raise ValueError("text")
    return value


def parse_csv(data: bytes) -> Parsed:
    if not data.strip():
        raise ImportRefused("empty")
    if len(data) > MAX_BYTES:
        raise ImportRefused("too_large")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ImportRefused("bad_encoding") from None
    first = text.split("\n", 1)[0]
    delimiter = ";" if first.count(";") > first.count(",") else ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    try:
        header = [h.strip().lower() for h in next(reader)]
    except (StopIteration, csv.Error):
        raise ImportRefused("empty") from None
    if tuple(header) != TEMPLATE_COLUMNS:
        raise ImportRefused("needs_profile")  # формат банка пока неизвестен (раздел 5, п. 2)
    parsed = Parsed()
    try:
        for line, cells in enumerate(reader, start=2):
            if not any(c.strip() for c in cells):
                continue
            if parsed.total >= MAX_ROWS:
                raise ImportRefused("too_many_rows")
            try:
                if len(cells) != len(TEMPLATE_COLUMNS):
                    raise ValueError("columns")
                r = dict(zip(TEMPLATE_COLUMNS, cells))
                direction = r["direction"].strip().lower()
                if direction not in ("in", "out"):
                    raise ValueError("direction")
                currency = r["currency"].strip() or "RUB"
                if not _CURRENCY.fullmatch(currency):
                    raise ValueError("currency")
                inn = r["counterparty_inn"].strip()
                if not _INN.fullmatch(inn):
                    raise ValueError("inn")
                if not _DATE.fullmatch(r["date"].strip()):
                    raise ValueError("date")
                parsed.rows.append(Row(
                    line=line, occurred_on=date.fromisoformat(r["date"].strip()), direction=direction,
                    amount_minor=to_minor(r["amount"]), currency=currency,
                    counterparty_name=_clean(r["counterparty_name"], 300), counterparty_inn=inn,
                    purpose=_clean(r["purpose"], 2000), bank_ref=_clean(r["bank_ref"], 120)))
            except ValueError as exc:
                parsed.errors.append({"line": line, "code": str(exc) if str(exc) in (
                    "columns", "direction", "currency", "inn", "amount", "text") else "date"})
    except csv.Error:
        raise ImportRefused("empty") from None
    if parsed.rows:
        parsed.period_from = min(r.occurred_on for r in parsed.rows)
        parsed.period_to = max(r.occurred_on for r in parsed.rows)
    assign_dedup_keys(parsed.rows)
    return parsed


def assign_dedup_keys(rows: list[Row]) -> None:
    """sha256 от account-независимой части: дата, направление, сумма, bank_ref или (ИНН и назначение), порядковый номер
    среди одинаковых в файле. Счет входит в ключ при записи (уникальность по счету и ключу)."""
    seen: dict[str, int] = {}
    for r in rows:
        ref = r.bank_ref or f"{r.counterparty_inn}|{r.purpose}"
        base = f"{r.occurred_on.isoformat()}|{r.direction}|{r.amount_minor}|{r.currency}|{ref}"
        n = seen.get(base, 0)
        seen[base] = n + 1
        r.dedup_key = hashlib.sha256(f"{base}|{n}".encode()).hexdigest()


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def store_file(data: bytes, digest: str) -> str:
    """Файл выписки на сервере (режим 0600, не в репозитории). Возвращает путь; каталог берется из ECHO_FINANCE_DIR."""
    root = os.environ.get("ECHO_FINANCE_DIR", "/var/lib/echo/admin/finance")
    os.makedirs(root, mode=0o700, exist_ok=True)
    path = os.path.join(root, digest + ".csv")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return path


def transactions(account_id, import_id, parsed: Parsed, fresh_keys: set[str]) -> list[FinTransaction]:
    return [FinTransaction(account_id=account_id, import_id=import_id, occurred_on=r.occurred_on,
                           direction=r.direction, amount_minor=r.amount_minor, currency=r.currency,
                           counterparty_name=r.counterparty_name, counterparty_inn=r.counterparty_inn,
                           purpose=r.purpose, bank_ref=r.bank_ref, dedup_key=r.dedup_key, is_manual=False)
            for r in parsed.rows if r.dedup_key in fresh_keys]
