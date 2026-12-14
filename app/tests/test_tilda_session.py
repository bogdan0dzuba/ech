"""Сессия Тильды: шифрование файла, права, блокировка учетки (Issue #124). Без Playwright: идут и в CI."""
import hashlib
import json
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from echo_api.publishers import tilda_session as ts
from echo_api.publishers.base import Article, PublishResult, Status
from echo_api.publishers.tilda import HaltFlag, PostRef, TildaPublisher
from echo_api.publishers.tilda_session import AccountBusy, AccountLock, SessionFileError, read_state, write_state

ART = Article(key="echo-1-7", slug="kak-vybrat-kuhnyu", title="Как выбрать кухню", html="<p>x</p>",
              published_on="2026-12-10", content_sha256=hashlib.sha256(b"<p>x</p>").hexdigest())
STATE = {"cookies": [{"name": "sid", "value": "SECRET-COOKIE-VALUE", "domain": "tilda.ru", "path": "/"}], "origins": []}


@pytest.fixture(autouse=True)
def _enc_key(monkeypatch):
    monkeypatch.setenv("TOKEN_ENC_KEY", "A" * 43)  # только для тестов: боевой ключ токенов; сессия им НЕ шифруется
    monkeypatch.setenv("TILDA_SESSION_KEY", "C" * 43)  # отдельный ключ сессии Тильды
    monkeypatch.setenv("TILDA_ACCOUNT_NAME", "main")


def mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


def test_roundtrip_no_plaintext_and_mode_0600(tmp_path):
    p = tmp_path / "d" / "state.enc"
    write_state(p, STATE)
    raw = p.read_bytes()
    assert b"SECRET-COOKIE-VALUE" not in raw and b"cookies" not in raw and not raw.lstrip().startswith(b"{")
    assert mode(p) == 0o600 and mode(p.parent) == 0o700
    assert read_state(p) == STATE
    assert [x.name for x in p.parent.iterdir()] == ["state.enc"]  # временного файла не осталось


def test_write_is_0600_even_under_permissive_umask(tmp_path):
    old = os.umask(0)
    try:
        write_state(tmp_path / "s", STATE)
        assert mode(tmp_path / "s") == 0o600
    finally:
        os.umask(old)


def test_file_is_created_with_0600_from_the_start_exclusive_no_chmod(tmp_path, monkeypatch):
    """Окна с широкими правами нет: open сразу с 0600 и O_EXCL, chmod не вызывается вовсе."""
    calls, real_open = [], os.open

    def spy(path, flags, m=0o777, **kw):
        calls.append((Path(path).name, flags, m))
        return real_open(path, flags, m, **kw)

    monkeypatch.setattr(os, "open", spy)
    for name in ("chmod", "fchmod"):
        monkeypatch.setattr(os, name, lambda *a, **k: pytest.fail("молчаливый chmod"))
    write_state(tmp_path / "s", STATE)
    (name, flags, m), = [c for c in calls if c[0].endswith(".tmp")]
    assert m == 0o600 and flags & os.O_EXCL and flags & os.O_CREAT


def test_wrong_mode_on_created_file_is_error_not_silent_fix(tmp_path, monkeypatch):
    real = os.fstat

    class St:
        def __init__(self, st):
            self._st, self.st_mode = st, stat.S_IFREG | 0o644

        def __getattr__(self, name):
            return getattr(self._st, name)

    monkeypatch.setattr(os, "fstat", lambda fd: St(real(fd)))
    with pytest.raises(SessionFileError, match="права"):
        write_state(tmp_path / "s", STATE)
    assert list(tmp_path.iterdir()) == []  # ни целевого, ни временного файла


def test_failed_write_keeps_old_session(tmp_path, monkeypatch):
    p = tmp_path / "s"
    write_state(p, STATE)
    before = p.read_bytes()
    monkeypatch.setattr(os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        write_state(p, {"cookies": [], "origins": []})
    assert p.read_bytes() == before and [x.name for x in tmp_path.iterdir()] == ["s"]


@pytest.mark.parametrize("m", [0o640, 0o604, 0o644, 0o660])
def test_read_refuses_loose_permissions(tmp_path, m):
    p = tmp_path / "s"
    write_state(p, STATE)
    p.chmod(m)
    with pytest.raises(SessionFileError, match="права"):
        read_state(p)


def test_read_refuses_symlink_and_missing(tmp_path):
    p = tmp_path / "real"
    write_state(p, STATE)
    link = tmp_path / "link"
    link.symlink_to(p)
    with pytest.raises(SessionFileError):
        read_state(link)
    with pytest.raises(SessionFileError) as e:
        read_state(tmp_path / "nope")
    assert e.value.needs_login


def test_read_refuses_legacy_plaintext_json(tmp_path):
    p = tmp_path / "s"
    p.write_text(json.dumps(STATE))
    p.chmod(0o600)
    with pytest.raises(SessionFileError) as e:
        read_state(p)
    assert e.value.needs_login and "SECRET-COOKIE-VALUE" not in str(e.value)


def test_session_bound_to_account_and_key(tmp_path, monkeypatch):
    p = tmp_path / "s"
    write_state(p, STATE)
    assert read_state(p) == STATE  # учетка одна на всех проектов: любой проект читает тот же файл
    monkeypatch.setenv("TILDA_ACCOUNT_NAME", "other")
    with pytest.raises(SessionFileError):  # файл другой учетки не подходит
        read_state(p)
    monkeypatch.setenv("TILDA_ACCOUNT_NAME", "main")
    monkeypatch.setenv("TILDA_SESSION_KEY", "B" * 43)
    with pytest.raises(SessionFileError) as e:
        read_state(p)
    assert "SECRET" not in str(e.value)
    monkeypatch.delenv("TILDA_SESSION_KEY")
    with pytest.raises(SessionFileError, match="TILDA_SESSION_KEY") as e2:
        read_state(p)
    assert not e2.value.needs_login  # сбой настройки сервера, а не слетевший вход
    with pytest.raises(SessionFileError):
        write_state(tmp_path / "t", STATE)
    assert not (tmp_path / "t").exists()


def test_tampered_file_is_rejected(tmp_path):
    p = tmp_path / "s"
    write_state(p, STATE)
    raw = bytearray(p.read_bytes())
    raw[-1] ^= 1
    p.write_bytes(bytes(raw))
    p.chmod(0o600)
    with pytest.raises(SessionFileError):
        read_state(p)


# --- блокировка учетки ---------------------------------------------------------------------------------------------
def test_lock_second_holder_busy_then_free(tmp_path):
    lk = tmp_path / "l"
    with AccountLock(lk):
        with pytest.raises(AccountBusy):
            AccountLock(lk).__enter__()
        assert mode(lk) == 0o600
    with AccountLock(lk):
        pass


def test_lock_held_by_other_process_is_busy_and_released_on_its_death(tmp_path):
    lk = tmp_path / "l"
    code = ("import sys,time; from pathlib import Path; from echo_api.publishers.tilda_session import AccountLock; "
            "l=AccountLock(Path(sys.argv[1])); l.__enter__(); print('held', flush=True); time.sleep(60)")
    proc = subprocess.Popen([sys.executable, "-c", code, str(lk)], stdout=subprocess.PIPE, text=True,
                            cwd=str(Path(__file__).resolve().parents[1]))
    try:
        assert proc.stdout.readline().strip() == "held"
        with pytest.raises(AccountBusy):
            AccountLock(lk).__enter__()
    finally:
        proc.kill()
        proc.wait()
    with AccountLock(lk):  # процесс убит: блокировка снята ядром
        pass


class BlockingDriver:
    """Подставная Тильда: import_csv стоит, пока тест не отпустит. Считает вызовы."""

    def __init__(self, gate, entered):
        self.gate, self.entered, self.imports, self.opened = gate, entered, 0, 0
        self.posts = []

    def open_feed(self):
        self.opened += 1

    def list_posts(self):
        return list(self.posts)

    def import_csv(self, path, commit_callback):
        commit_callback()
        self.imports += 1
        self.entered.set()
        assert self.gate.wait(10)
        self.posts.append(PostRef(f"https://b/tpost/abc-{ART.slug}"))

    def close(self):
        pass


def test_two_parallel_publish_calls_only_one_imports(tmp_path):
    gate, entered = threading.Event(), threading.Event()
    driver, starts = BlockingDriver(gate, entered), []
    notes = []

    def factory():
        starts.append(1)
        return driver

    pub = TildaPublisher(factory, HaltFlag(tmp_path / "halt"), notes.append, lambda: AccountLock(tmp_path / "acc.lock"))
    first: list[PublishResult] = []
    t = threading.Thread(target=lambda: first.append(pub.publish(ART)))
    t.start()
    assert entered.wait(10)
    second = pub.publish(ART)  # первый вызов держит учетку
    assert second.status is Status.RETRY and second.reason == "account_busy" and not second.needs_human
    with pytest.raises(AccountBusy):
        pub.reconcile(ART)  # и сверка не лезет в браузер параллельно с импортом
    assert len(starts) == 1 and driver.imports == 1 and notes == []
    gate.set()
    t.join(10)
    assert not t.is_alive() and first[0].status is Status.PUBLISHED
    assert driver.imports == 1 and len(starts) == 1
    # после освобождения вызов проходит: повтор найдет запись и не импортирует снова
    assert pub.publish(ART).reason == "post_already_exists" and driver.imports == 1


def test_lock_released_after_failure(tmp_path):
    def boom():
        raise ImportError("playwright")

    pub = TildaPublisher(boom, HaltFlag(tmp_path / "halt"), lambda m: None, lambda: AccountLock(tmp_path / "acc.lock"))
    assert pub.publish(ART).status is Status.FAILED
    with AccountLock(tmp_path / "acc.lock"):  # не осталась занятой
        pass


def _account_env(monkeypatch, tmp_path):
    d = tmp_path / "tilda"
    monkeypatch.setenv("TILDA_STORAGE_STATE", str(d / "session.enc"))
    monkeypatch.setenv("TILDA_ACCOUNT_LOCK", str(d / "account.lock"))
    monkeypatch.setenv("TILDA_HALT_FLAG", str(tmp_path / "state" / "halt.flag"))
    return d


def test_account_lock_comes_from_required_env(tmp_path, monkeypatch):
    from echo_api.publishers.tilda_config import load_account

    d = _account_env(monkeypatch, tmp_path)
    lock = load_account().lock()
    assert isinstance(lock, ts.AccountLock) and lock.path == d / "account.lock"


def test_all_projects_of_one_account_share_one_lock_and_session(tmp_path, monkeypatch):
    """Два проекта одной учетки: один файл сессии, одна блокировка; второй вызов занят."""
    from echo_api.publishers.tilda_config import load_account
    from echo_api.publishing.channels import TildaChannelFactory

    _account_env(monkeypatch, tmp_path)
    f = TildaChannelFactory(load_account(), lambda m: None)
    a = f.channel("111", "https://tilda.cc/projects/feeds/?projectid=111", "client-a")
    b = f.channel("222", "https://tilda.cc/projects/feeds/?projectid=222", "client-b")
    la, lb = a._lock(), b._lock()
    assert la.path == lb.path
    with la:
        with pytest.raises(AccountBusy):
            lb.__enter__()
        assert b.ready() == "tilda_busy"


def test_lock_path_env_override_must_be_absolute(tmp_path, monkeypatch):
    monkeypatch.setenv("TILDA_ACCOUNT_LOCK", str(tmp_path / "x.lock"))
    assert ts.account_lock_path(Path("/a/b/s.enc")) == tmp_path / "x.lock"
    monkeypatch.setenv("TILDA_ACCOUNT_LOCK", "rel.lock")
    with pytest.raises(SessionFileError):
        ts.account_lock_path(Path("/a/b/s.enc"))


def test_writable_by_others_directory_is_refused(tmp_path):
    d = tmp_path / "open"
    d.mkdir()
    d.chmod(0o777)
    with pytest.raises(SessionFileError):
        AccountLock(d / "l").__enter__()
    with pytest.raises(SessionFileError):
        write_state(d / "s", STATE)
    assert list(d.iterdir()) == []


def test_symlinked_directory_is_refused(tmp_path):
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(SessionFileError):
        AccountLock(link / "l").__enter__()


def test_unsafe_lock_file_is_refused(tmp_path):
    lk = tmp_path / "l"
    lk.write_text("")
    lk.chmod(0o666)
    with pytest.raises(SessionFileError):
        AccountLock(lk).__enter__()
    lk.unlink()
    os.mkfifo(lk)
    with pytest.raises(SessionFileError):
        AccountLock(lk).__enter__()


def test_stale_tmp_file_with_reused_pid_does_not_block_write(tmp_path):
    p = tmp_path / "s"
    (tmp_path / f".s.{os.getpid()}.tmp").write_text("junk")  # остаток прежнего процесса с тем же PID
    write_state(p, STATE)
    assert read_state(p) == STATE


def test_unsafe_lock_dir_gives_needs_human_not_exception(tmp_path):
    d = tmp_path / "open"
    d.mkdir()
    d.chmod(0o777)
    started = []
    pub = TildaPublisher(lambda: started.append(1), HaltFlag(tmp_path / "halt"), lambda m: None,
                         lambda: AccountLock(d / "l"))
    r = pub.publish(ART)
    assert r.status is Status.FAILED and r.needs_human and r.reason == "lock_unsafe" and started == []
    assert (tmp_path / "halt").exists()  # остановка, статьи не сгорают по одной


def test_session_save_failure_is_reported_without_exception_text(capsys):
    from echo_api.publishers.tilda_browser import PlaywrightTildaDriver

    class Ctx:
        def storage_state(self):
            raise RuntimeError("SECRET-COOKIE-VALUE /srv/path")

    class Q:
        def close(self): pass
        def stop(self): pass

    d = PlaywrightTildaDriver.__new__(PlaywrightTildaDriver)
    d._ctx, d._browser, d._pw = Ctx(), Q(), Q()
    d._storage_state, d._project_id = Path("/nonexistent/s"), "1"
    TildaPublisher._close(d)
    err = capsys.readouterr().err
    assert "RuntimeError" in err and "SECRET" not in err and "/srv" not in err


# ---- доработка по приемке «сломай» (PR 183): занятая учетка, флаг под блокировкой, FIFO, владелец, остановка ----

def _out():
    from tests.test_publisher import _out as out

    return out()


def test_halt_set_while_waiting_for_lock_does_not_start_browser(tmp_path):
    halt = HaltFlag(tmp_path / "halt")
    started = []

    class LockThatSeesHalt:
        def __enter__(self):
            halt.set("interface_changed")  # процесс A поставил флаг и отпустил учетку между проверкой и захватом
            return self

        def __exit__(self, *a):
            return False

    def factory():
        started.append(1)
        raise RuntimeError("браузер запущен при поднятом флаге")

    pub = TildaPublisher(factory, halt, lambda m: None, LockThatSeesHalt)
    r = pub.publish(ART)
    assert r.reason == "halted" and started == []
    from echo_api.publishers.tilda import Halted

    with pytest.raises(Halted):
        pub.reconcile(ART)
    assert started == []


def test_fifo_instead_of_session_file_does_not_hang(tmp_path):
    f = tmp_path / "s"
    os.mkfifo(f, 0o600)
    code = ("import os,sys; os.environ['TOKEN_ENC_KEY']='A'*43; from pathlib import Path; "
            "from echo_api.publishers.tilda_session import read_state; read_state(Path(sys.argv[1]))")
    r = subprocess.run([sys.executable, "-c", code, str(f)], timeout=15, capture_output=True)
    assert r.returncode != 0 and b"SessionFileError" in r.stderr  # отказ, а не зависание


@pytest.mark.skipif(os.geteuid() != 0, reason="нужен root для chown")
def test_session_file_of_other_owner_is_refused(tmp_path):
    p = tmp_path / "s"
    write_state(p, STATE)
    os.chown(p, 65534, 65534)
    with pytest.raises(SessionFileError, match="другому пользователю"):
        read_state(p)


def test_busy_account_channel_not_ready_and_publish_does_not_count_attempt(tmp_path):
    from echo_api.publishing.base import NotSentFree
    from echo_api.publishing.channels import TildaChannel

    lock = lambda: AccountLock(tmp_path / "acc.lock")  # noqa: E731
    ch = TildaChannel(lambda: None, HaltFlag(tmp_path / "halt"), "1", lock)
    assert ch.ready() == ""
    with lock():  # человек входит в Тильду и ждет код из почты
        assert ch.ready() == "tilda_busy"
        with pytest.raises(NotSentFree):
            ch.publish(_out())
    assert ch.ready() == ""  # снова свободна


def test_busy_account_many_runs_do_not_burn_article_then_publishes(db, tmp_path):
    from echo_api.publishing.channels import TildaChannel
    from tests.test_publisher import Alerts, FakeClock, Source, make_client, new_article, pub, publisher

    starts = []
    lock = lambda: AccountLock(tmp_path / "acc.lock")  # noqa: E731
    ch = TildaChannel(lambda: starts.append(1), HaltFlag(tmp_path / "halt"), "1", lock)
    aid = new_article(db, make_client(db))
    clock, alerts = FakeClock(), Alerts()
    with lock():
        for _ in range(10):
            publisher(Source(site=ch), clock, alerts).run_once()
            clock.advance(minutes=5)
    p = pub(db, aid)
    assert starts == [] and p.status == "pending" and p.attempts == 0


def test_race_busy_in_publish_is_free_not_attempt(db, tmp_path):
    """Редкая гонка: ready() прошел, к publish учетку заняли. Попытка строки не тратится."""
    from echo_api.publishing.channels import TildaChannel
    from tests.test_publisher import Alerts, FakeClock, Source, make_client, new_article, pub, publisher

    lock = lambda: AccountLock(tmp_path / "acc.lock")  # noqa: E731
    ch = TildaChannel(lambda: None, HaltFlag(tmp_path / "halt"), "1", lock)
    ch.ready = lambda: ""  # проверка готовности уже прошла
    aid = new_article(db, make_client(db))
    clock = FakeClock()
    with lock():
        for _ in range(5):
            publisher(Source(site=ch), clock, Alerts()).run_once()
            clock.advance(minutes=5)
    p = pub(db, aid)
    assert p.status == "pending" and p.attempts == 0 and "account_busy" in p.last_reason


def test_unsafe_lock_dir_halts_once_instead_of_burning_articles(tmp_path):
    from echo_api.publishing.channels import TildaChannel

    bad = tmp_path / "bad"
    bad.mkdir()
    bad.chmod(0o777)
    halt = HaltFlag(tmp_path / "halt")
    ch = TildaChannel(lambda: None, halt, "1", lambda: AccountLock(bad / "acc.lock"))
    assert ch.ready() == "tilda_halted" and halt.is_set()
    assert ch.ready() == "tilda_halted"


def test_bad_session_perms_halt_instead_of_failing_each_article(tmp_path):
    from echo_api.publishers.tilda import DriverError, SetupError

    d = tmp_path / "s"
    d.mkdir(mode=0o700)
    f = d / "tilda.state"
    write_state(f, STATE)
    f.chmod(0o640)
    halt = HaltFlag(tmp_path / "halt")

    def factory():
        try:
            read_state(f)
        except SessionFileError as e:
            raise (DriverError(str(e)) if e.needs_login else SetupError(str(e))) from None

    pub = TildaPublisher(factory, halt, lambda m: None, lambda: AccountLock(d / "acc.lock"))
    r = pub.publish(ART)
    assert r.status is Status.FAILED and halt.is_set() and r.reason == "driver_start:SetupError"
    assert pub.publish(ART).reason == "halted"  # следующая статья не берется
