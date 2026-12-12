"""Тильда: общий предел 2 минуты на вызов и вторая защита по sha256 (Issue #125). Без Playwright: идут и в CI."""
import hashlib
import os
import sys
import time

import pytest

from echo_api.publishers.base import Article, Status
from echo_api.publishers.tilda import (
    CALL_BUDGET_S,
    COMMIT_RESERVE_S,
    Budget,
    BudgetExceeded,
    HaltFlag,
    PostRef,
    TildaPublisher,
)
from echo_api.publishers.tilda_session import AccountLock

HTML = "<p>Текст статьи</p>"
SHA = hashlib.sha256(HTML.encode()).hexdigest()
ART = Article(key="echo-1-7", slug="kak-vybrat-kuhnyu", title="Как выбрать кухню", html=HTML, published_on="2026-12-10",
              content_sha256=SHA)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("TILDA_SESSION_KEY", "C" * 43)
    monkeypatch.setenv("TILDA_ACCOUNT_NAME", "main")


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class TimedDriver:
    """Драйвер с «временем» шагов: каждый шаг сдвигает часы и, как настоящий драйвер, проверяет остаток предела."""

    def __init__(self, clock, open_s=0.0, list_s=0.0, import_s=0.0, after_commit_s=0.0):
        self.clock, self.open_s, self.list_s = clock, open_s, list_s
        self.import_s, self.after_commit_s = import_s, after_commit_s
        self.budget, self.imports, self.posts = None, 0, []

    def set_budget(self, b):
        self.budget = b

    def _spend(self, s):
        self.clock.t += s
        self.budget.check()

    def open_feed(self):
        self._spend(self.open_s)

    def list_posts(self):
        self._spend(self.list_s)
        return list(self.posts)

    def import_csv(self, path, commit_callback):
        self._spend(self.import_s)
        commit_callback()
        self.imports += 1
        self.posts.append(PostRef(f"https://b/tpost/abc-{ART.slug}"))
        self._spend(self.after_commit_s)

    def close(self):
        pass


def make(tmp_path, driver, clock, **kw):
    notes = []
    lock = lambda: AccountLock(tmp_path / "acc.lock")  # noqa: E731
    pub = TildaPublisher(lambda: driver, HaltFlag(tmp_path / "halt"), notes.append, lock, clock=clock, **kw)
    return pub, notes


def test_budget_is_two_minutes_and_reserve_fits_inside():
    assert CALL_BUDGET_S == 120.0 and 0 < COMMIT_RESERVE_S < CALL_BUDGET_S


def test_budget_caps_step_timeouts_by_remaining():
    c = Clock()
    b = Budget(10, c)
    assert b.ms(20_000) == 10_000
    c.t += 7.5
    assert b.ms(20_000) == 2_500 and b.ms(1_000) == 1_000
    c.t += 3
    with pytest.raises(BudgetExceeded):
        b.ms(20_000)
    with pytest.raises(BudgetExceeded):
        b.check()


def test_driver_gets_budget_started_at_call_start(tmp_path):
    c = Clock()
    d = TimedDriver(c)
    pub, _ = make(tmp_path, d, c)
    assert pub.publish(ART).status is Status.PUBLISHED
    assert d.budget is not None and d.budget.remaining() == pytest.approx(CALL_BUDGET_S, abs=0.01)
    d2 = TimedDriver(c)
    pub2, _ = make(tmp_path, d2, c)
    pub2.reconcile(ART)
    assert d2.budget is not None  # сверка тоже под пределом


def test_no_time_left_before_commit_is_failed_and_nothing_written(tmp_path):
    """Шаги до кнопки съели время: запаса на итог нет, необратимую кнопку не нажимаем (failed, не unknown)."""
    c = Clock()
    d = TimedDriver(c, open_s=60, list_s=30)  # осталось 30 с < запаса 40 с
    pub, notes = make(tmp_path, d, c)
    r = pub.publish(ART)
    assert r.status is Status.FAILED and r.reason == "error_before_commit:BudgetExceeded" and r.needs_human
    assert d.imports == 0 and d.posts == [] and len(notes) == 1
    assert not (tmp_path / "halt").exists()  # это не смена интерфейса: флаг не ставим


def test_deadline_after_commit_is_unknown_not_failed(tmp_path):
    c = Clock()
    d = TimedDriver(c, after_commit_s=200)  # кнопка нажата, итог не дождались
    pub, notes = make(tmp_path, d, c)
    r = pub.publish(ART)
    assert r.status is Status.UNKNOWN and r.reason == "error_after_commit:BudgetExceeded" and len(notes) == 1
    assert d.imports == 1  # повтора нет


def test_exactly_enough_reserve_still_publishes(tmp_path):
    c = Clock()
    d = TimedDriver(c, open_s=10, list_s=10, import_s=10)  # осталось 90 с > запаса
    pub, _ = make(tmp_path, d, c)
    assert pub.publish(ART).status is Status.PUBLISHED


def test_reconcile_budget_exceeded_propagates_not_absent(tmp_path):
    """Сверка, не уложившаяся в предел, это ошибка, а не «записи нет» (иначе путь к дублю)."""
    c = Clock()
    d = TimedDriver(c, list_s=500)
    pub, _ = make(tmp_path, d, c)
    with pytest.raises(BudgetExceeded):
        pub.reconcile(ART)


# --- sha256 согласованного текста ------------------------------------------------------------------------------------
@pytest.mark.parametrize("sha,reason", [
    ("", "content_hash_missing"),
    ("xyz", "content_hash_missing"),
    (SHA.upper(), "content_hash_missing"),  # только нижний регистр hex: формат один
    (hashlib.sha256(b"other").hexdigest(), "content_hash_mismatch"),
])
def test_publish_refuses_bad_or_mismatched_hash_without_browser(tmp_path, sha, reason):
    started = []
    notes = []
    pub = TildaPublisher(lambda: started.append(1), HaltFlag(tmp_path / "halt"), notes.append,
                         lambda: AccountLock(tmp_path / "acc.lock"))
    art = Article(**{**ART.__dict__, "content_sha256": sha})
    r = pub.publish(art)
    assert r.status is Status.FAILED and r.reason == reason and r.needs_human and len(notes) == 1
    assert started == [] and not (tmp_path / "halt").exists()  # браузер не запускали, остановки нет: правится данными


def test_changed_html_after_approval_is_refused(tmp_path):
    c = Clock()
    d = TimedDriver(c)
    pub, _ = make(tmp_path, d, c)
    changed = Article(**{**ART.__dict__, "html": HTML + "<p>правка после согласования</p>"})
    r = pub.publish(changed)
    assert r.reason == "content_hash_mismatch" and d.imports == 0


def test_hash_check_runs_after_halt_check(tmp_path):
    (tmp_path / "halt").write_text("x")
    lock = lambda: AccountLock(tmp_path / "acc.lock")  # noqa: E731
    pub = TildaPublisher(lambda: None, HaltFlag(tmp_path / "halt"), lambda m: None, lock)
    r = pub.publish(Article(**{**ART.__dict__, "content_sha256": ""}))
    assert r.reason == "halted"  # поднятый флаг не размывается другими причинами и не шлет второе оповещение


def test_channel_passes_approved_hash_and_rejects_mismatch(tmp_path):
    from echo_api.publishing.base import Outgoing, Published, Rejected
    from echo_api.publishing.channels import TildaChannel

    c = Clock()
    d = TimedDriver(c)
    ch = TildaChannel(lambda: d, HaltFlag(tmp_path / "halt"), "1", lambda: AccountLock(tmp_path / "acc.lock"))
    ok = Outgoing(key="echo-1-7", channel="site", slug=ART.slug, title=ART.title, body=HTML, published_on="2026-12-10",
                  content_sha256=SHA)
    assert isinstance(ch.publish(ok), Published) and d.imports == 1
    bad = Outgoing(key="echo-1-8", channel="site", slug="drugoy-slug", title="t", body=HTML + "x",
                   published_on="2026-12-10", content_sha256=SHA)
    with pytest.raises(Rejected, match="content_hash_mismatch"):
        ch.publish(bad)
    nohash = Outgoing(key="echo-1-9", channel="site", slug="tretiy-slug", title="t", body=HTML,
                      published_on="2026-12-10")
    with pytest.raises(Rejected, match="content_hash_missing"):
        ch.publish(nohash)
    assert d.imports == 1


def test_channel_reconcile_driver_errors_become_reconcile_error(tmp_path):
    from echo_api.publishing.base import Outgoing, ReconcileError
    from echo_api.publishing.channels import TildaChannel

    c = Clock()
    d = TimedDriver(c, list_s=500)
    ch = TildaChannel(lambda: d, HaltFlag(tmp_path / "halt"), "1", lambda: AccountLock(tmp_path / "acc.lock"))
    ch._publisher._clock = c  # предел считаем по условным часам теста
    item = Outgoing(key="echo-1-7", channel="site", slug=ART.slug, title=ART.title, body=HTML,
                    published_on="2026-12-10")
    with pytest.raises(ReconcileError, match="BudgetExceeded"):
        ch.reconcile(item, attempt_started_at=None, now=None)


# --- находки приемки «сломай» PR 279 ---------------------------------------------------------------------------------
def test_feed_incomplete_fails_this_article_without_halting_the_account(tmp_path):
    """Н3: большой блог одного клиента не ставит общий флаг остановки: failed этой статьи и оповещение."""
    from echo_api.publishers.tilda import FeedIncomplete

    class Drv:
        def open_feed(self):
            pass

        def list_posts(self):
            raise FeedIncomplete("scroll_not_finished")

        def close(self):
            pass

    notes = []
    halt = HaltFlag(tmp_path / "halt")
    lock = lambda: AccountLock(tmp_path / "acc.lock")  # noqa: E731
    r = TildaPublisher(lambda: Drv(), halt, notes.append, lock).publish(ART)
    assert r.status is Status.FAILED and r.reason == "feed_incomplete" and r.needs_human and len(notes) == 1
    assert not halt.is_set()


def test_feed_incomplete_after_commit_is_unknown_not_halting(tmp_path):
    from echo_api.publishers.tilda import FeedIncomplete

    class Drv:
        calls = 0

        def open_feed(self):
            pass

        def list_posts(self):
            type(self).calls += 1
            if type(self).calls == 2:  # список после записи не дочитан
                raise FeedIncomplete("scroll_not_finished")
            return []

        def import_csv(self, path, commit_callback):
            commit_callback()

        def close(self):
            pass

    halt = HaltFlag(tmp_path / "halt")
    lock = lambda: AccountLock(tmp_path / "acc.lock")  # noqa: E731
    r = TildaPublisher(lambda: Drv(), halt, lambda m: None, lock).publish(ART)
    assert r.status is Status.UNKNOWN and r.reason == "feed_incomplete_after_commit" and not halt.is_set()


class _Loc:
    def __init__(self, page):
        self.page = page

    def count(self):
        self.page.n += 7  # ленивая подгрузка: каждый раз есть еще записи
        return self.page.n


class _Mouse:
    def wheel(self, *a):
        pass


class _Page:
    n = 0
    mouse = _Mouse()

    def locator(self, _sel):
        return _Loc(self)

    def wait_for_timeout(self, _ms):
        pass

    def set_default_timeout(self, _ms):
        pass


def test_endless_scroll_raises_feed_incomplete_not_interface_changed():
    from echo_api.publishers.tilda import FeedIncomplete, InterfaceChanged
    from echo_api.publishers.tilda_browser import PlaywrightTildaDriver

    drv = object.__new__(PlaywrightTildaDriver)
    drv._page, drv._budget = _Page(), Budget()
    with pytest.raises(FeedIncomplete) as e:
        drv._scroll_to_end()
    assert not isinstance(e.value, InterfaceChanged)


def test_close_is_bounded_and_keeps_going(monkeypatch):
    """Н7: зависшее закрытие браузера не держит учетку: каждое действие закрытия ограничено."""
    from echo_api.publishers import tilda_browser as tb

    monkeypatch.setattr(tb, "CLOSE_TIMEOUT_S", 0.3)

    class Hang:
        def close(self):
            time.sleep(5)

        def stop(self):
            time.sleep(5)

        def storage_state(self):
            return {"cookies": [], "origins": []}

    drv = object.__new__(tb.PlaywrightTildaDriver)
    drv._browser, drv._pw, drv._ctx, drv._storage_state = Hang(), Hang(), Hang(), "/nonexistent/x"
    t0 = time.monotonic()
    drv.close()
    assert time.monotonic() - t0 < 2.0


def test_close_each_step_has_its_own_bound(monkeypatch):
    """О1 приемки PR 288: зависшая запись сессии не лишает срока закрытие браузера и остановку Playwright."""
    from echo_api.publishers import tilda_browser as tb

    monkeypatch.setattr(tb, "CLOSE_TIMEOUT_S", 0.3)
    calls = []

    class Hang:
        def close(self):
            calls.append("close")
            time.sleep(5)

        def stop(self):
            calls.append("stop")
            time.sleep(5)

        def storage_state(self):
            calls.append("state")
            time.sleep(5)

    drv = object.__new__(tb.PlaywrightTildaDriver)
    drv._browser, drv._pw, drv._ctx, drv._storage_state = Hang(), Hang(), Hang(), "/nonexistent/x"
    t0 = time.monotonic()
    drv.close()
    assert time.monotonic() - t0 < 2.0 and calls == ["state", "close", "stop"]
    assert drv.session_save_error == "TimeoutError"


def test_wait_for_enter_partial_line_does_not_hold_past_timeout(monkeypatch):
    """Н6: неполная строка без перевода в трубе не держит ожидание дольше срока."""
    import io

    from echo_api.publishers.tilda_browser import wait_for_enter

    r, w = os.pipe()
    os.write(w, b"abc")
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.FileIO(r, "r")))
    t0 = time.monotonic()
    assert wait_for_enter("", 0.4) is False
    assert time.monotonic() - t0 < 1.5
    os.write(w, b"def\n")
    assert wait_for_enter("", 1.0) is True  # а полная строка подтверждает
    os.close(w)


def test_wait_for_enter_without_fileno_is_not_confirmation(monkeypatch):
    import io

    from echo_api.publishers.tilda_browser import wait_for_enter

    monkeypatch.setattr(sys, "stdin", io.StringIO("\n"))
    assert wait_for_enter("", 0.1) is False
