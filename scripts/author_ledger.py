"""Локальный журнал резервов RouterAI. Денежные суммы в миллионных долях рубля."""
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
import sqlite3
from uuid import UUID
from zoneinfo import ZoneInfo

MOSCOW = ZoneInfo("Europe/Moscow")
SCALE = Decimal(1000000)
MAX_SQL_INT = 2**63 - 1


class LedgerError(ValueError):
    """Операция не допущена."""


def micros(value):
    try:
        d = Decimal(str(value))
        if not d.is_finite() or d < 0 or d * SCALE != (d * SCALE).to_integral_value():
            raise LedgerError("сумма должна быть неотрицательной с точностью до 6 знаков")
        n = int(d * SCALE)
        if n > MAX_SQL_INT:
            raise LedgerError("сумма слишком велика")
        return n
    except (InvalidOperation, TypeError, OverflowError):
        raise LedgerError("некорректная сумма") from None


def work_id(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        raise LedgerError("нужен UUID работы") from None


def periods(now):
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise LedgerError("нужно время с часовым поясом")
    local = now.astimezone(MOSCOW)
    return local.strftime("%Y-%m-%d"), local.strftime("%Y-%m")


class Ledger:
    """Один файл SQLite для всех проектов. Лимиты передает доверенный вызывающий код."""
    def __init__(self, path, *, create=False):
        self.path = str(path)
        if not self.path or self.path == ":memory:":
            raise LedgerError("нужен постоянный файл SQLite")
        # Пустой журнал вместо пропавшего обнулил бы расход дня и месяца. Создание только явное.
        if not create:
            if not Path(self.path).is_file():
                raise LedgerError("журнал резервов не найден")
            with self.connection() as db:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone():
                    raise LedgerError("файл не содержит журнал резервов")
            return
        with self.connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, project TEXT NOT NULL, day TEXT NOT NULL,
                month TEXT NOT NULL, reserved INTEGER NOT NULL CHECK(reserved > 0),
                actual INTEGER CHECK(actual >= 0), status TEXT NOT NULL
                CHECK(status IN ('reserved','unknown','settled','released')))""")
            db.execute("CREATE INDEX IF NOT EXISTS jobs_day ON jobs(day)")
            db.execute("CREATE INDEX IF NOT EXISTS jobs_month ON jobs(month)")

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()

    def reserve(self, job, project, amount, daily_limit, monthly_limit, now=None):
        ident = work_id(job)
        if not isinstance(project, str) or not project.strip():
            raise LedgerError("нужен проект")
        reserved, daily, monthly = map(micros, (amount, daily_limit, monthly_limit))
        if min(reserved, daily, monthly) <= 0:
            raise LedgerError("резерв и согласованные лимиты должны быть положительными")
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                day, month = periods(now if now is not None else datetime.now(timezone.utc))
                db.execute("DELETE FROM jobs WHERE id=? AND status='released'", (ident,))
                if db.execute("SELECT 1 FROM jobs WHERE id=?", (ident,)).fetchone():
                    raise LedgerError("UUID уже захвачен, повтор запрещен")
                for column, period, limit in (("day", day, daily), ("month", month, monthly)):
                    # Суммируем в Python, чтобы исключить переполнение SQLite SUM.
                    rows = db.execute(f"SELECT reserved, actual FROM jobs WHERE {column}=? AND status!='released'",
                                      (period,))
                    used = sum(r["reserved"] if r["actual"] is None else r["actual"] for r in rows)
                    if used + reserved > limit:
                        raise LedgerError(f"превышен общий лимит периода {period}")
                db.execute("INSERT INTO jobs VALUES (?, ?, ?, ?, ?, NULL, 'reserved')",
                           (ident, project, day, month, reserved))
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
        return ident

    def _finish(self, job, status):
        ident = work_id(job)
        with self.connection() as db:
            changed = db.execute("UPDATE jobs SET status=? WHERE id=? AND status='reserved'",
                                 (status, ident)).rowcount
            if changed != 1:
                raise LedgerError("нет активного резерва")

    def unknown(self, job):
        """Запрос мог быть оплачен: резерв держится до сверки."""
        self._finish(job, "unknown")

    def release(self, job):
        """Запрос точно не отправлялся: сумма и работа освобождаются."""
        self._finish(job, "released")

    def settle(self, job, actual):
        """Фиксирует подтвержденный расход, в том числе после неизвестного исхода."""
        ident, cost = work_id(job), micros(actual)
        with self.connection() as db:
            changed = db.execute("""UPDATE jobs SET actual=?, status='settled'
                WHERE id=? AND status IN ('reserved','unknown')""", (cost, ident)).rowcount
            if changed != 1:
                raise LedgerError("нет резерва для подтверждения")

    def get(self, job):
        with self.connection() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (work_id(job),)).fetchone()
            return dict(row) if row else None
