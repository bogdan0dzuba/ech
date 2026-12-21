"""Проверки общего журнала без сети."""
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from author_ledger import Ledger, LedgerError, periods

NOW = datetime(2026, 12, 31, 20, 59, tzinfo=timezone.utc)
NEXT = datetime(2026, 12, 31, 21, 0, tzinfo=timezone.utc)


def claim(args):
    path, ident, project = args
    try:
        Ledger(path).reserve(ident, project, "3", "10", "10", NOW)
        return True
    except LedgerError:
        return False


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / "ledger.sqlite")
        self.ledger = Ledger(self.path, create=True)

    def test_concurrent_global_limit(self):
        jobs = [(self.path, str(uuid4()), f"project-{i}") for i in range(12)]
        with ProcessPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(claim, jobs))
        self.assertEqual(sum(results), 3)

    def test_concurrent_same_id(self):
        ident = str(uuid4())
        with ProcessPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(claim, [(self.path, ident, str(i)) for i in range(8)]))
        self.assertEqual(sum(results), 1)

    def test_moscow_month_rollover(self):
        self.assertEqual(periods(NOW), ("2026-12-31", "2026-12"))
        self.assertEqual(periods(NEXT), ("2027-01-01", "2027-01"))
        self.ledger.reserve(uuid4(), "a", "10", "10", "10", NOW)
        self.ledger.reserve(uuid4(), "b", "10", "10", "10", NEXT)

    def test_day_rollover_keeps_month_limit(self):
        day1 = datetime(2026, 12, 1, 20, 59, tzinfo=timezone.utc)
        day2 = datetime(2026, 12, 1, 21, 0, tzinfo=timezone.utc)
        self.ledger.reserve(uuid4(), "a", "8", "10", "10", day1)
        with self.assertRaises(LedgerError):
            self.ledger.reserve(uuid4(), "b", "3", "10", "10", day2)

    def test_unknown_keeps_reserve_and_id(self):
        ident = uuid4()
        self.ledger.reserve(ident, "a", "8", "10", "10", NOW)
        self.ledger.unknown(ident)
        with self.assertRaises(LedgerError):
            self.ledger.reserve(uuid4(), "b", "3", "10", "10", NOW)
        self.ledger.settle(ident, "2")
        self.ledger.reserve(uuid4(), "b", "8", "10", "10", NOW)
        with self.assertRaises(LedgerError):
            self.ledger.reserve(ident, "a", "1", "10", "10", NOW)
        with self.assertRaises(LedgerError):
            self.ledger.settle(ident, "0")

    def test_release_frees_only_unsent_work(self):
        ident = uuid4()
        self.ledger.reserve(ident, "a", "8", "10", "10", NOW)
        self.ledger.release(ident)
        other = uuid4()
        self.ledger.reserve(other, "b", "8", "10", "10", NOW)
        self.ledger.settle(other, "0")
        self.ledger.reserve(ident, "a", "8", "10", "10", NOW)
        self.ledger.unknown(ident)
        with self.assertRaises(LedgerError):
            self.ledger.release(ident)
        self.assertEqual(self.ledger.get(ident)["status"], "unknown")

    def test_lost_journal_is_not_recreated(self):
        self.ledger.reserve(uuid4(), "a", "8", "10", "10", NOW)
        self.assertFalse(claim((self.path, str(uuid4()), "b")))
        path = Path(self.path)
        path.unlink()
        with self.assertRaises(LedgerError):
            Ledger(self.path)
        self.assertFalse(path.exists())
        path.touch()
        with self.assertRaises(LedgerError):
            Ledger(self.path)

    def test_overrun_is_recorded(self):
        ident = uuid4()
        self.ledger.reserve(ident, "a", "5", "10", "10", NOW)
        self.ledger.settle(ident, "11")
        self.assertEqual(self.ledger.get(ident)["actual"], 11000000)
        with self.assertRaises(LedgerError):
            self.ledger.reserve(uuid4(), "b", "1", "10", "10", NOW)

    def test_invalid(self):
        for amount in ("NaN", "-1", "0", "0.0000001", "Infinity"):
            with self.subTest(amount=amount), self.assertRaises(LedgerError):
                self.ledger.reserve(uuid4(), "a", amount, "10", "10", NOW)
        with self.assertRaises(LedgerError):
            self.ledger.reserve("bad", "a", "1", "10", "10", NOW)
        with self.assertRaises(LedgerError):
            periods(datetime(2026, 1, 1))


if __name__ == "__main__":
    unittest.main()
