"""Сессия Тильды: шифрование файла, права, блокировка учетки (Issue #124). Без Playwright: идут и в CI."""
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
              published_on="2026-12-10")
STATE = {"cookies": [{"name": "sid", "value": "SECRET-COOKIE-VALUE", "domain": "tilda.ru", "path": "/"}], "origins": []}


@pytest.fixture(autouse=True)
def _enc_key(monkeypatch):
    monkeypatch.setenv("TOKEN_ENC_KEY", "A" * 43)  # только для тестов: 32 нулевых байта


def mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


def test_roundtrip_no_plaintext_and_mode_0600(tmp_path):
    p = tmp_path / "d" / "state.enc"
    write_state(p, STATE, "123")
    raw = p.read_bytes()
    assert b"SECRET-COOKIE-VALUE" not in raw and b"cookies" not in raw and not raw.lstrip().startswith(b"{")
    assert mode(p) == 0o600 and mode(p.parent) == 0o700
    assert read_state(p, "123") == STATE
    assert [x.name for x in p.parent.iterdir()] == ["state.enc"]  # временного файла не осталось


def test_write_is_0600_even_under_permissive_umask(tmp_path):
    old = os.umask(0)
    try:
        write_state(tmp_path / "s", STATE, "1")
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
    write_state(tmp_path / "s", STATE, "1")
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
        write_state(tmp_path / "s", STATE, "1")
    assert list(tmp_path.iterdir()) == []  # ни целевого, ни временного файла


def test_failed_write_keeps_old_session(tmp_path, monkeypatch):
    p = tmp_path / "s"
    write_state(p, STATE, "1")
    before = p.read_bytes()
    monkeypatch.setattr(os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        write_state(p, {"cookies": [], "origins": []}, "1")
    assert p.read_bytes() == before and [x.name for x in tmp_path.iterdir()] == ["s"]


@pytest.mark.parametrize("m", [0o640, 0o604, 0o644, 0o660])
def test_read_refuses_loose_permissions(tmp_path, m):
    p = tmp_path / "s"
    write_state(p, STATE, "1")
    p.chmod(m)
    with pytest.raises(SessionFileError, match="права"):
        read_state(p, "1")


def test_read_refuses_symlink_and_missing(tmp_path):
    p = tmp_path / "real"
    write_state(p, STATE, "1")
    link = tmp_path / "link"
    link.symlink_to(p)
    with pytest.raises(SessionFileError):
        read_state(link, "1")
    with pytest.raises(SessionFileError) as e:
        read_state(tmp_path / "nope", "1")
    assert e.value.needs_login


def test_read_refuses_legacy_plaintext_json(tmp_path):
    p = tmp_path / "s"
    p.write_text(json.dumps(STATE))
    p.chmod(0o600)
    with pytest.raises(SessionFileError) as e:
        read_state(p, "1")
    assert e.value.needs_login and "SECRET-COOKIE-VALUE" not in str(e.value)


def test_session_bound_to_project_and_key(tmp_path, monkeypatch):
    p = tmp_path / "s"
    write_state(p, STATE, "111")
    with pytest.raises(SessionFileError):  # файл сессии одного проекта не подходит другому
        read_state(p, "222")
    monkeypatch.setenv("TOKEN_ENC_KEY", "B" * 43)
    with pytest.raises(SessionFileError) as e:
        read_state(p, "111")
    assert "SECRET" not in str(e.value)
    monkeypatch.delenv("TOKEN_ENC_KEY")
    with pytest.raises(SessionFileError, match="TOKEN_ENC_KEY") as e2:
        read_state(p, "111")
    assert not e2.value.needs_login  # сбой настройки сервера, а не слетевший вход
    with pytest.raises(SessionFileError):
        write_state(tmp_path / "t", STATE, "111")
    assert not (tmp_path / "t").exists()


def test_tampered_file_is_rejected(tmp_path):
    p = tmp_path / "s"
    write_state(p, STATE, "1")
    raw = bytearray(p.read_bytes())
    raw[-1] ^= 1
    p.write_bytes(bytes(raw))
    p.chmod(0o600)
    with pytest.raises(SessionFileError):
        read_state(p, "1")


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


def test_cli_builds_lock_next_to_session(tmp_path, monkeypatch):
    from echo_api.publishers import cli

    state = tmp_path / "s.enc"
    lock = cli._lock(state)()
    assert isinstance(lock, ts.AccountLock) and lock.path == tmp_path / ts.LOCK_NAME


def test_lock_path_is_one_for_all_projects_regardless_of_session_file(tmp_path, monkeypatch):
    """Разные файлы сессий двух проектов одной учетки дают один путь блокировки: второй вызов занят."""
    from echo_api.publishers import cli

    monkeypatch.delenv("TILDA_ACCOUNT_LOCK", raising=False)
    a, b = tmp_path / "proj-a.enc", tmp_path / "proj-b.enc"
    la, lb = cli._lock(a)(), cli._lock(b)()
    assert la.path == lb.path
    with la:
        with pytest.raises(AccountBusy):
            lb.__enter__()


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
        write_state(d / "s", STATE, "1")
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
    write_state(p, STATE, "1")
    assert read_state(p, "1") == STATE


def test_unsafe_lock_dir_gives_needs_human_not_exception(tmp_path):
    d = tmp_path / "open"
    d.mkdir()
    d.chmod(0o777)
    started = []
    pub = TildaPublisher(lambda: started.append(1), HaltFlag(tmp_path / "halt"), lambda m: None,
                         lambda: AccountLock(d / "l"))
    r = pub.publish(ART)
    assert r.status is Status.FAILED and r.needs_human and r.reason == "lock_unsafe" and started == []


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
