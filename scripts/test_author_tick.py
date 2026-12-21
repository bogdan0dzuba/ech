import datetime as dt
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from author_tick import MSK, NotStarted, next_tick, tick


class TickTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = dt.datetime(2026, 12, 31, 23, 35, tzinfo=MSK)
        self.calls = []
        self.args = dict(db_path=Path(folder.name) / "state.sqlite", now=self.now, enabled=True,
                         queue=lambda: {"next": {"action": "articles", "slug": "client"}},
                         admitted_projects=lambda: {"client": "42"},
                         dispatch=lambda project, item: self.calls.append(project) is None)

    def test_boundary(self):
        self.assertEqual(next_tick(self.now.astimezone(dt.timezone.utc)),
                         dt.datetime(2027, 1, 1, 0, 35, tzinfo=MSK))
        self.assertEqual(tick(**(self.args | {"now": self.now - dt.timedelta(minutes=1)})), "outside_window")
        self.assertEqual(tick(**(self.args | {"enabled": False})), "disabled")
        self.assertFalse(self.calls)

    def test_collision(self):
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda _: tick(**self.args), range(4)))
        self.assertEqual(results.count("done"), 1)
        self.assertEqual(self.calls, ["42"])

    def test_unknown_stops_future_tick(self):
        with self.assertRaises(RuntimeError):
            tick(**(self.args | {"dispatch": lambda *_: None}))
        self.assertEqual(tick(**(self.args | {"now": self.now + dt.timedelta(hours=1)})), "already_claimed")

    def test_no_request_does_not_stop_queue(self):
        def refused(*_):
            raise NotStarted
        self.assertEqual(tick(**(self.args | {"dispatch": refused})), "not_started")
        self.assertEqual(tick(**self.args), "already_claimed")
        self.assertEqual(tick(**(self.args | {"now": self.now + dt.timedelta(hours=1)})), "done")

    def test_read_error_does_not_stop_queue(self):
        def broken():
            raise RuntimeError
        for name in ("queue", "admitted_projects"):
            self.setUp()
            with self.subTest(name=name):
                with self.assertRaises(RuntimeError):
                    tick(**(self.args | {name: broken}))
                self.assertFalse(self.calls)
                self.assertEqual(tick(**(self.args | {"now": self.now + dt.timedelta(hours=1)})), "done")

    def test_not_allowed(self):
        self.assertEqual(tick(**(self.args | {"admitted_projects": lambda: {"other": "1"}})), "not_admitted")
        self.assertFalse(self.calls)
