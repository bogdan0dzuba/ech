"""Тильда: настоящий Chromium против макета tests/fixtures/fake_tilda.py (Issue #126).
Отдельный файл: основной набор идет без Playwright.

Без Playwright или браузера тесты этого файла пропускаются. В CI (задание «Тильда в браузере») стоит
ECHO_REQUIRE_BROWSER_TESTS=1: там отсутствие Playwright или браузера это ПРОВАЛ, а не пропуск, чтобы браузерные тесты не
выпадали молча. Браузер: TILDA_TEST_CHROME, затем google-chrome или chromium в PATH, затем
/opt/pw-browsers/chromium-*/chrome-linux64/chrome.
"""
import hashlib
import os
import shutil
import time
from pathlib import Path

import pytest

from echo_api.publishers.base import Article, Status
from echo_api.publishers.tilda import HaltFlag, TildaPublisher
from echo_api.publishers.tilda_session import AccountLock, read_state, write_state

REQUIRED = os.environ.get("ECHO_REQUIRE_BROWSER_TESTS") == "1"
if REQUIRED:
    import playwright.sync_api  # noqa: F401  (нет пакета: ошибка сбора, то есть провал)
else:
    pytest.importorskip("playwright.sync_api", reason="Playwright не установлен")


def _chrome() -> str | None:
    env = os.environ.get("TILDA_TEST_CHROME")
    if env:
        return env
    for name in ("google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    return next((str(p) for p in sorted(Path("/opt/pw-browsers").glob("chromium-*/chrome-linux64/chrome"))), None)


CHROME = _chrome()
if CHROME is None:
    if REQUIRED:
        raise RuntimeError("ECHO_REQUIRE_BROWSER_TESTS=1, но браузер не найден")
    pytest.skip("нет браузера для Playwright", allow_module_level=True)

HTML = "<p>Текст; с \"кавычками\"</p>"
ART = Article(key="echo-1-7", slug="kak-vybrat-kuhnyu", title="Как выбрать кухню", html=HTML,
              published_on="2026-12-10", description="Кратко", content_sha256=hashlib.sha256(HTML.encode()).hexdigest())


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("TOKEN_ENC_KEY", "A" * 43)
    monkeypatch.setenv("TILDA_SESSION_KEY", "C" * 43)
    monkeypatch.setenv("TILDA_ACCOUNT_NAME", "main")


def _driver_factory(fake, tmp_path, project="123"):
    from echo_api.publishers.tilda_browser import PlaywrightTildaDriver

    state = tmp_path / "state.json"
    if not state.exists():
        write_state(state, {"cookies": [], "origins": []})
    return lambda: PlaywrightTildaDriver(fake.url, project, state, executable_path=CHROME)


def _pub(factory, tmp_path, notify=lambda m: None, **kw):
    lock = lambda: AccountLock(tmp_path / "acc.lock")  # noqa: E731
    return TildaPublisher(factory, HaltFlag(tmp_path / "halt"), notify, lock, **kw)


@pytest.fixture
def fake():
    from tests.fixtures.fake_tilda import FakeTilda

    f = FakeTilda()
    yield f
    f.stop()


def test_browser_full_flow_publishes_exactly_one(tmp_path, fake):
    pub = _pub(_driver_factory(fake, tmp_path), tmp_path)
    r = pub.publish(ART)
    assert r.status is Status.PUBLISHED and fake.writes == 1 and len(fake.posts) == 1
    # повторный вызов при том же состоянии не дает второй записи
    r2 = pub.publish(ART)
    assert r2.status is Status.UNKNOWN and fake.writes == 1 and len(fake.posts) == 1


def test_browser_session_file_stays_encrypted_after_run(tmp_path, fake):
    """Драйвер сохраняет обновленные куки только зашифрованно, права 0600, открытого storage_state на диске нет."""
    from echo_api.publishers.tilda_session import MAGIC, read_state

    factory = _driver_factory(fake, tmp_path)
    assert _pub(factory, tmp_path).publish(ART).status is Status.PUBLISHED
    state = tmp_path / "state.json"
    raw = state.read_bytes()
    assert raw.startswith(MAGIC) and b"cookies" not in raw and (state.stat().st_mode & 0o777) == 0o600
    assert set(read_state(state)) == {"cookies", "origins"}
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith(".")) == []  # ни временных файлов сессии


def test_browser_interface_change_stops_before_write(tmp_path, fake):
    fake.hide_start_button = True
    notes = []
    pub = _pub(_driver_factory(fake, tmp_path), tmp_path, notes.append)
    r = pub.publish(ART)
    assert r.status is Status.FAILED and r.reason == "interface_changed" and fake.writes == 0 and len(notes) == 1


def test_browser_session_expired(tmp_path, fake):
    fake.logged_in = False
    pub = _pub(_driver_factory(fake, tmp_path), tmp_path)
    assert pub.publish(ART).reason == "session_expired" and fake.writes == 0


def test_browser_write_dropped_is_unknown(tmp_path, fake):
    fake.drop_write = True
    pub = _pub(_driver_factory(fake, tmp_path), tmp_path)
    r = pub.publish(ART)
    assert r.status is Status.UNKNOWN and fake.writes == 1


@pytest.mark.parametrize("setup", ["other_login_path", "http_503", "wrong_project"])
def test_browser_non_list_page_never_means_absent(tmp_path, fake, setup):
    """B1: страница входа по другому пути, 503 и чужой проект не дают «записи нет» (путь к дублю), а остановку."""
    from echo_api.publishers.tilda import DriverError
    from echo_api.publishers.tilda_browser import PlaywrightTildaDriver

    fake.add_post(ART.slug)  # запись на самом деле есть
    if setup == "other_login_path":
        fake.logged_in, fake.login_path = False, "/auth/"
    elif setup == "http_503":
        fake.status = 503
    pid = "999" if setup == "wrong_project" else "123"
    state = tmp_path / "state.json"
    write_state(state, {"cookies": [], "origins": []})
    factory = lambda: PlaywrightTildaDriver(fake.url, pid, state, executable_path=CHROME)  # noqa: E731
    pub = _pub(factory, tmp_path)
    with pytest.raises(DriverError):
        pub.reconcile(ART)
    r = pub.publish(ART)
    assert r.status is Status.FAILED and fake.writes == 0 and (tmp_path / "halt").exists()


# --- общий предел времени на настоящем браузере ----------------------------------------------------------------------
def test_browser_no_reserve_before_commit_is_failed_nothing_written(tmp_path, fake):
    """Запаса на итог нет: до кнопки записи не доходим (failed), на макете ничего не записано."""
    notes = []
    pub = _pub(_driver_factory(fake, tmp_path), tmp_path, notes.append, budget_s=20, commit_reserve_s=60)
    r = pub.publish(ART)
    assert r.status is Status.FAILED and r.reason == "error_before_commit:BudgetExceeded"
    assert fake.writes == 0 and fake.posts == [] and len(notes) == 1 and not (tmp_path / "halt").exists()


def test_browser_slow_pages_stop_within_budget(tmp_path, fake):
    fake.delay_s = 4
    t0 = time.monotonic()
    pub = _pub(_driver_factory(fake, tmp_path), tmp_path, budget_s=6, commit_reserve_s=1)
    r = pub.publish(ART)
    took = time.monotonic() - t0
    assert r.status is Status.FAILED and fake.writes == 0
    assert took < 6 + 8, took  # предел 6 с плюс закрытие браузера, а не по 20 с на шаг


def test_browser_slow_write_after_commit_is_unknown_within_budget(tmp_path, fake):
    """Кнопка нажата, итог не пришел до предела: unknown (запись могла пройти), повтора нет, вызов не дольше предела."""
    fake.write_delay_s = 30
    notes = []
    t0 = time.monotonic()
    pub = _pub(_driver_factory(fake, tmp_path), tmp_path, notes.append, budget_s=15, commit_reserve_s=3)
    r = pub.publish(ART)
    took = time.monotonic() - t0
    assert r.status is Status.UNKNOWN and r.reason == "error_after_commit:BudgetExceeded" and len(notes) == 1
    assert fake.writes == 1 and took < 15 + 8, took
    assert not (tmp_path / "halt").exists()  # медленный ответ не смена интерфейса


def test_browser_reconcile_slow_page_is_error_not_absent(tmp_path, fake):
    from echo_api.publishers.tilda import DriverError

    fake.add_post(ART.slug)
    fake.delay_s = 4
    pub = _pub(_driver_factory(fake, tmp_path), tmp_path, budget_s=5)
    with pytest.raises(DriverError):
        pub.reconcile(ART)


def test_browser_endless_scroll_is_not_a_complete_list(tmp_path, fake, monkeypatch):
    """Список растет при каждой прокрутке: «записи нет» делать нельзя (путь к дублю), нужна остановка."""
    from echo_api.publishers import tilda_browser

    monkeypatch.setattr(tilda_browser, "SCROLL_MAX_S", 0.0)
    fake.add_post("other-post")
    pub = _pub(_driver_factory(fake, tmp_path), tmp_path)
    r = pub.publish(ART)
    assert r.status in (Status.FAILED, Status.UNKNOWN) and fake.writes <= 1


# --- login ------------------------------------------------------------------------------------------------------------
def _login(fake, tmp_path, wait, timeout_s=900, url=None):
    from echo_api.publishers.tilda_browser import interactive_login

    lock = lambda: AccountLock(tmp_path / "acc.lock", purpose="login")  # noqa: E731
    interactive_login(url or fake.url, tmp_path / "login-state.enc", lock, CHROME, wait=wait, timeout_s=timeout_s,
                      headless=True, feed_url=fake.url, project_id="123")


def test_login_writes_encrypted_session_and_releases_account(tmp_path, fake):
    from echo_api.publishers.tilda_session import MAGIC

    seen = {}
    _login(fake, tmp_path, lambda prompt, t: seen.setdefault("t", t) or True)
    p = tmp_path / "login-state.enc"
    raw = p.read_bytes()
    assert raw.startswith(MAGIC) and b"fake-session" not in raw and (p.stat().st_mode & 0o777) == 0o600
    assert any(c["name"] == "sid" for c in read_state(p)["cookies"]) and seen["t"] == 900
    with AccountLock(tmp_path / "acc.lock"):  # учетка отпущена
        pass


def test_login_timeout_writes_nothing_and_releases_account(tmp_path, fake):
    from echo_api.publishers.tilda_browser import LoginError

    with pytest.raises(LoginError, match="не подтвержден"):
        _login(fake, tmp_path, lambda prompt, t: False, timeout_s=60)
    assert not (tmp_path / "login-state.enc").exists()
    with AccountLock(tmp_path / "acc.lock"):
        pass


def test_login_without_cookies_is_refused(tmp_path, fake):
    from echo_api.publishers.tilda_browser import LoginError

    fake.set_cookie = False
    with pytest.raises(LoginError, match="нет куки"):
        _login(fake, tmp_path, lambda prompt, t: True, url="about:blank")
    assert not (tmp_path / "login-state.enc").exists()


def test_login_while_account_busy_does_not_open_browser(tmp_path, fake):
    from echo_api.publishers.tilda_session import AccountBusy

    with AccountLock(tmp_path / "acc.lock"):
        with pytest.raises(AccountBusy):
            _login(fake, tmp_path, lambda prompt, t: True)


def test_login_without_signing_in_keeps_working_session(tmp_path, fake):
    """Н1 приемки PR 279: Enter без входа (на странице входа уже есть куки) не заменяет рабочую сессию гостевой."""
    from echo_api.publishers.tilda_browser import LoginError

    good = {"cookies": [{"name": "sid", "value": "WORKING", "domain": "127.0.0.1", "path": "/"}], "origins": []}
    p = tmp_path / "login-state.enc"
    write_state(p, good)
    before = p.read_bytes()
    fake.logged_in = False  # поток уводит на страницу входа, куки у страницы входа свои
    with pytest.raises(LoginError, match="не список потока"):
        _login(fake, tmp_path, lambda prompt, t: True)
    assert p.read_bytes() == before and read_state(p) == good


def test_login_wrong_project_is_refused(tmp_path, fake):
    from echo_api.publishers.tilda_browser import LoginError, interactive_login

    lock = lambda: AccountLock(tmp_path / "acc.lock", purpose="login")  # noqa: E731
    with pytest.raises(LoginError, match="не список потока"):
        interactive_login(fake.url, tmp_path / "login-state.enc", lock, CHROME, wait=lambda p, t: True, headless=True,
                          feed_url=fake.url, project_id="999")
    assert not (tmp_path / "login-state.enc").exists()


def test_login_late_redirect_to_login_keeps_working_session(tmp_path, fake):
    """О2 приемки PR 288: страница потока 200 с маркером, затем скрипт уводит на вход (где тоже есть «Ещё»): адрес
    перепроверяется после ожидания маркера, рабочая сессия не заменяется гостевой."""
    from echo_api.publishers.tilda_browser import LoginError

    good = {"cookies": [{"name": "sid", "value": "WORKING", "domain": "127.0.0.1", "path": "/"}], "origins": []}
    p = tmp_path / "login-state.enc"
    write_state(p, good)
    before = p.read_bytes()
    fake.late_login_redirect = True
    with pytest.raises(LoginError, match="не список потока"):
        _login(fake, tmp_path, lambda prompt, t: True)
    assert p.read_bytes() == before and read_state(p) == good
