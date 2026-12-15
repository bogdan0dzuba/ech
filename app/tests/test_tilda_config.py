"""Тильда: отдельный ключ сессии, настройка учетки, оповещения о блокировке и долгой занятости (Issue #243)."""
import os
import stat
import time
from pathlib import Path

import pytest

from echo_api import crypto
from echo_api.publishers import tilda_session as ts
from echo_api.publishers.tilda import HaltFlag
from echo_api.publishers.tilda_config import TildaConfigError, check_accounts, check_project, load_account
from echo_api.publishers.tilda_session import AccountBusy, AccountLock, SessionFileError, read_state, write_state

STATE = {"cookies": [{"name": "sid", "value": "SECRET-COOKIE-VALUE", "domain": "tilda.ru", "path": "/",
                      "expires": 1900000000}], "origins": []}
KEY = "C" * 43


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("TOKEN_ENC_KEY", "A" * 43)
    monkeypatch.delenv("TOKEN_ENC_KEY_PREV", raising=False)
    monkeypatch.setenv("TILDA_SESSION_KEY", KEY)
    monkeypatch.delenv("TILDA_SESSION_KEY_PREV", raising=False)
    monkeypatch.setenv("TILDA_ACCOUNT_NAME", "main")
    d = tmp_path / "tilda"
    monkeypatch.setenv("TILDA_STORAGE_STATE", str(d / "session.enc"))
    monkeypatch.setenv("TILDA_ACCOUNT_LOCK", str(d / "account.lock"))
    monkeypatch.setenv("TILDA_HALT_FLAG", str(tmp_path / "state" / "halt.flag"))
    monkeypatch.delenv("TILDA_CHROMIUM", raising=False)


# --- отдельный ключ сессии -------------------------------------------------------------------------------------------
def test_session_is_encrypted_with_its_own_key_not_token_key(tmp_path, monkeypatch):
    p = tmp_path / "s.enc"
    write_state(p, STATE)
    monkeypatch.setenv("TOKEN_ENC_KEY", "B" * 43)  # боевой ключ сменили или не знают: сессия читается
    assert read_state(p) == STATE
    monkeypatch.delenv("TOKEN_ENC_KEY")
    assert read_state(p) == STATE  # TOKEN_ENC_KEY сессии не нужен вообще
    monkeypatch.setenv("TILDA_SESSION_KEY", "B" * 43)
    with pytest.raises(SessionFileError):
        read_state(p)


def test_session_key_equal_to_token_key_is_refused(tmp_path, monkeypatch):
    """Отдельный ключ только по названию не годится: совпавший с TOKEN_ENC_KEY (или его прежним) отвергается."""
    monkeypatch.setenv("TILDA_SESSION_KEY", "A" * 43)
    with pytest.raises(SessionFileError, match="отдельный ключ"):
        write_state(tmp_path / "s", STATE)
    monkeypatch.setenv("TILDA_SESSION_KEY", KEY)
    monkeypatch.setenv("TOKEN_ENC_KEY_PREV", KEY)
    with pytest.raises(SessionFileError, match="отдельный ключ"):
        write_state(tmp_path / "s", STATE)
    assert not (tmp_path / "s").exists()


def test_session_key_equal_in_other_encoding_is_also_refused(tmp_path, monkeypatch):
    """Тот же ключ в виде openssl base64 (+ и /) это тот же ключ."""
    raw = crypto.generate_key()
    std = raw.replace("-", "+").replace("_", "/") + "="
    assert std != raw  # (на случай, если в ключе нет - и _, меняем один знак на «+/-»)
    monkeypatch.setenv("TOKEN_ENC_KEY", std)
    monkeypatch.setenv("TILDA_SESSION_KEY", raw)
    with pytest.raises(SessionFileError, match="отдельный ключ"):
        write_state(tmp_path / "s", STATE)


def test_old_format_encrypted_with_token_key_needs_login(tmp_path):
    """Файл версии 1 (ключ TOKEN_ENC_KEY, PR 183) не читается и не расшифровывается чужим ключом: нужен login заново."""
    p = tmp_path / "s"
    blob = b"ECHO-TILDA-SESSION-1\n" + crypto.encrypt('{"cookies": []}', "tilda-account:main", "tilda", "storage_state")
    p.write_bytes(blob)
    p.chmod(0o600)
    with pytest.raises(SessionFileError) as e:
        read_state(p)
    assert e.value.needs_login


def test_key_rotation_via_prev_key(tmp_path, monkeypatch):
    p = tmp_path / "s"
    write_state(p, STATE)
    monkeypatch.setenv("TILDA_SESSION_KEY_PREV", KEY)
    monkeypatch.setenv("TILDA_SESSION_KEY", "D" * 43)
    assert read_state(p) == STATE  # читается прежним ключом
    write_state(p, STATE)  # а запись идет уже новым
    monkeypatch.delenv("TILDA_SESSION_KEY_PREV")
    assert read_state(p) == STATE


def test_account_name_is_required_no_silent_default(tmp_path, monkeypatch):
    monkeypatch.delenv("TILDA_ACCOUNT_NAME")
    with pytest.raises(SessionFileError, match="TILDA_ACCOUNT_NAME"):
        write_state(tmp_path / "s", STATE)
    for bad in ("", "Main", "a b", "x" * 33, "../x", "-a"):
        monkeypatch.setenv("TILDA_ACCOUNT_NAME", bad)
        with pytest.raises(SessionFileError):
            ts.account_name()


# --- настройка учетки ------------------------------------------------------------------------------------------------
def test_load_account_ok():
    a = load_account()
    assert a.name == "main" and a.session_path.name == "session.enc" and a.lock_path.name == "account.lock"
    assert a.chromium is None and len(set(a.paths())) == 3


@pytest.mark.parametrize("var", ["TILDA_ACCOUNT_NAME", "TILDA_STORAGE_STATE", "TILDA_ACCOUNT_LOCK", "TILDA_HALT_FLAG",
                                 "TILDA_SESSION_KEY"])
def test_load_account_requires_each_variable(monkeypatch, var):
    monkeypatch.delenv(var)
    with pytest.raises(TildaConfigError, match=var):
        load_account()


@pytest.mark.parametrize("value", ["rel/lock", "/a/../b", "/a//b", "/a/b/", "/a/./b"])
def test_load_account_paths_must_be_normalized_absolute(monkeypatch, value):
    monkeypatch.setenv("TILDA_ACCOUNT_LOCK", value)
    with pytest.raises(TildaConfigError, match="TILDA_ACCOUNT_LOCK"):
        load_account()


def test_load_account_paths_must_differ(monkeypatch, tmp_path):
    monkeypatch.setenv("TILDA_HALT_FLAG", os.environ["TILDA_ACCOUNT_LOCK"])
    with pytest.raises(TildaConfigError, match="разными файлами"):
        load_account()


def test_load_account_key_problems_and_no_values_in_message(monkeypatch):
    monkeypatch.setenv("TILDA_SESSION_KEY", "short")
    with pytest.raises(TildaConfigError) as e:
        load_account()
    assert "short" not in str(e.value) and "TILDA_SESSION_KEY" in str(e.value)
    monkeypatch.setenv("TILDA_SESSION_KEY", "A" * 43)  # равен TOKEN_ENC_KEY
    with pytest.raises(TildaConfigError, match="отдельный ключ"):
        load_account()
    monkeypatch.setenv("TILDA_SESSION_KEY", KEY)
    monkeypatch.setenv("TILDA_SESSION_KEY_PREV", "bad")
    with pytest.raises(TildaConfigError, match="TILDA_SESSION_KEY_PREV"):
        load_account()


def test_check_accounts_same_name_same_paths_ok_and_conflicts_refused(tmp_path):
    a = load_account()
    check_accounts([a, a, load_account()])  # один и тот же набор: все проекты одной учетки делят файлы
    other_lock = type(a)(a.name, a.session_path, tmp_path / "other" / "other.lock", a.halt_path)
    with pytest.raises(TildaConfigError, match="разные файл сессии, блокировка или флаг"):
        check_accounts([a, other_lock])
    second = type(a)("second", tmp_path / "x.enc", a.lock_path, tmp_path / "x.halt")
    with pytest.raises(TildaConfigError, match="делят один путь"):  # две учетки на одной блокировке
        check_accounts([a, second])
    fine = type(a)("second", tmp_path / "x.enc", tmp_path / "x.lock", tmp_path / "x.halt")
    check_accounts([a, fine])


@pytest.mark.parametrize("project,url,ok", [
    ("123", "https://tilda.cc/projects/feeds/?projectid=123", True),
    ("123", "http://127.0.0.1:8000/feed?projectid=123", True),
    ("123", "http://tilda.cc/feed?projectid=123", False),  # не https и не локальный макет
    ("123", "https://evil.example/?projectid=123", False),  # не хост админки Тильды
    ("١٢٣", "https://tilda.cc/?projectid=١٢٣", False),  # не ASCII-цифры
    ("123", "https://tilda.cc/feed?projectid=124", False),
    ("123", "https://tilda.cc/feed", False),
    ("12a", "https://tilda.cc/feed?projectid=12a", False),
    ("123", "javascript:alert(1)", False),
    ("5", "https://tilda.cc/feed?projectid=5&projectid=6", False),  # два projectid: админка может взять любой
    ("5", "https://tilda.cc/feed?projectid=6&projectid=5", False),
    ("5", "https://tilda.cc/feed?projectid=05", False),  # ведущий ноль
    ("05", "https://tilda.cc/feed?projectid=05", False),
    ("5", "https://tilda.cc/feed?projectid=", False),
    ("123", "https://evil.example\\@tilda.cc/?projectid=123", False),  # обратная косая: Chromium идет на evil.example
    ("123", "https://tilda.cc\\.evil.example/?projectid=123", False),
    ("123", "https://user:pw@tilda.cc/?projectid=123", False),
    ("123", "https://tilda.cc:8443/?projectid=123", False),
    ("123", "https://tilda.cc/feed?projectid=123 ", False),
])
def test_check_project(project, url, ok):
    if ok:
        check_project(project, url)
    else:
        with pytest.raises(TildaConfigError):
            check_project(project, url)


def test_factory_conflicting_feed_for_same_project_refused():
    from echo_api.publishing.channels import TildaChannelFactory

    f = TildaChannelFactory(load_account(), lambda m: None)
    f.channel("5", "https://tilda.cc/feed?projectid=5", "client-a")
    f.channel("5", "https://tilda.cc/feed?projectid=5", "client-a")  # то же самое: можно
    with pytest.raises(TildaConfigError, match="другим адресом"):
        f.channel("5", "https://tilda.ru/feed?projectid=5", "client-a")


def test_factory_one_project_for_two_clients_refused(tmp_path):
    """Н2 приемки PR 279: опечатка в подключении клиента Б не отправляет его статьи в блог клиента А."""
    from echo_api.publishing.channels import TildaChannelFactory

    f = TildaChannelFactory(load_account(), lambda m: None)
    f.channel("5", "https://tilda.cc/feed?projectid=5", "client-a")
    with pytest.raises(TildaConfigError, match="другого клиента"):
        f.channel("5", "https://tilda.cc/feed?projectid=5", "client-b")
    with pytest.raises(TildaConfigError, match="client_id"):
        f.channel("6", "https://tilda.cc/feed?projectid=6", None)
    f.channel("6", "https://tilda.cc/feed?projectid=6", "client-b")  # другой проект другого клиента: можно


def test_extra_feed_hosts_from_env(monkeypatch):
    url = "https://admin.tilda.example/feed?projectid=7"
    with pytest.raises(TildaConfigError):
        check_project("7", url)
    monkeypatch.setenv("TILDA_FEED_HOSTS", "admin.tilda.example, other.example")
    check_project("7", url)


def test_halt_flag_must_not_share_directory_with_lock(monkeypatch, tmp_path):
    """Н4: сломанный каталог блокировки не лишает возможности поставить флаг (иначе оповещение на каждом запуске)."""
    d = tmp_path / "tilda"
    monkeypatch.setenv("TILDA_HALT_FLAG", str(d / "halt.flag"))
    with pytest.raises(TildaConfigError, match="другом каталоге"):
        load_account()


def test_factory_from_env_requires_valid_config(monkeypatch):
    from echo_api.publishing.channels import TildaChannelFactory

    monkeypatch.delenv("TILDA_ACCOUNT_LOCK")
    with pytest.raises(TildaConfigError):
        TildaChannelFactory.from_env(lambda m: None)


# --- блокировка: ошибки ОС это SessionFileError ----------------------------------------------------------------------
def _deny_lock_open(monkeypatch, name="l"):
    real = os.open

    def deny(path, *a, **k):
        if Path(path).name == name:
            raise PermissionError(13, "denied")
        return real(path, *a, **k)

    monkeypatch.setattr(os, "open", deny)


def test_oserror_on_lock_file_is_session_file_error_not_oserror(tmp_path, monkeypatch):
    """Свой каталог 0500 без файла блокировки: раньше PermissionError уходил наружу (ложный unknown в publish)."""
    d = tmp_path / "d"
    d.mkdir(mode=0o700)
    _deny_lock_open(monkeypatch)
    with pytest.raises(SessionFileError):
        AccountLock(d / "l").__enter__()


@pytest.mark.skipif(os.geteuid() == 0, reason="root обходит права каталога")
def test_unwritable_own_dir_without_lock_file_is_session_file_error_not_oserror(tmp_path):
    d = tmp_path / "ro"
    d.mkdir(mode=0o500)
    with pytest.raises(SessionFileError):
        AccountLock(d / "l").__enter__()


def test_mkdir_failure_under_a_file_is_session_file_error(tmp_path):
    f = tmp_path / "file"
    f.write_text("x")
    with pytest.raises(SessionFileError):
        AccountLock(f / "sub" / "l").__enter__()


def test_lock_symlink_is_session_file_error(tmp_path):
    d = tmp_path / "d"
    d.mkdir(mode=0o700)
    (d / "target").write_text("x")
    (d / "l").symlink_to(d / "target")
    with pytest.raises(SessionFileError):
        AccountLock(d / "l").__enter__()


def test_channel_ready_halts_once_and_notifies_once_on_unsafe_lock(tmp_path, monkeypatch):
    """N1: небезопасная блокировка ставит флаг и дает ровно одно оповещение (раньше молчание); статья не сгорает."""
    from echo_api.publishing.channels import TildaChannel

    d = tmp_path / "d"
    d.mkdir(mode=0o700)
    _deny_lock_open(monkeypatch)
    notes = []
    halt = HaltFlag(tmp_path / "halt")
    ch = TildaChannel(lambda: None, halt, "1", lambda: AccountLock(d / "l"), notify=notes.append)
    assert ch.ready() == "tilda_halted" and halt.is_set()
    for _ in range(11):
        assert ch.ready() == "tilda_halted"
    assert len(notes) == 1 and "небезопасный" in notes[0] and str(tmp_path) not in notes[0]


def test_unsafe_dir_perms_also_notify_once(tmp_path):
    from echo_api.publishing.channels import TildaChannel

    d = tmp_path / "open"
    d.mkdir()
    d.chmod(0o777)  # запись для всех: доверять нельзя
    notes = []
    ch = TildaChannel(lambda: None, HaltFlag(tmp_path / "halt"), "1", lambda: AccountLock(d / "l"), notify=notes.append)
    assert ch.ready() == "tilda_halted" and ch.ready() == "tilda_halted" and len(notes) == 1


def test_notify_failure_does_not_break_ready(tmp_path):
    from echo_api.publishing.channels import TildaChannel

    d = tmp_path / "open"
    d.mkdir()
    d.chmod(0o777)

    def boom(_m):
        raise RuntimeError("telegram down")

    ch = TildaChannel(lambda: None, HaltFlag(tmp_path / "halt"), "1", lambda: AccountLock(d / "l"), notify=boom)
    assert ch.ready() == "tilda_halted"


# --- ожидание и долгая занятость -------------------------------------------------------------------------------------
def test_lock_wait_gets_account_after_short_holder(tmp_path):
    import threading

    p = tmp_path / "l"
    started = threading.Event()

    def hold():
        with AccountLock(p):
            started.set()
            time.sleep(0.5)

    t = threading.Thread(target=hold)
    t.start()
    started.wait(2)
    t0 = time.monotonic()
    with AccountLock(p, wait_s=5, purpose="login"):  # проба ready() или короткий вызов не должны отбивать login
        pass
    assert 0.2 < time.monotonic() - t0 < 4
    t.join()


def test_lock_without_wait_is_busy_immediately(tmp_path):
    p = tmp_path / "l"
    with AccountLock(p):
        t0 = time.monotonic()
        with pytest.raises(AccountBusy):
            AccountLock(p).__enter__()
        assert time.monotonic() - t0 < 0.5


def test_lock_wait_times_out_with_busy(tmp_path):
    p = tmp_path / "l"
    with AccountLock(p):
        with pytest.raises(AccountBusy):
            AccountLock(p, wait_s=0.5).__enter__()


def test_holder_info_written_and_cleared(tmp_path):
    p = tmp_path / "l"
    before = int(time.time())
    with AccountLock(p, purpose="login"):
        since, purpose = ts.holder_info(p)
        assert before <= since <= before + 5 and purpose == "login"
        assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert ts.holder_info(p) is None  # владельца нет: устаревшее время не остается


def test_holder_info_ignores_garbage_and_foreign_files(tmp_path):
    p = tmp_path / "l"
    p.write_text("since=abc\npurpose=\x00\n")
    p.chmod(0o600)
    assert ts.holder_info(p) is None
    p.chmod(0o644)  # права шире: файлу не верим
    p.write_text("since=1\npurpose=login\n")
    assert ts.holder_info(p) is None
    assert ts.holder_info(tmp_path / "nope") is None


def _fake_old_holder(path: Path, age_s: int, purpose: str = "login"):
    """Файл блокировки с записью старого владельца и взятая flock'ом блокировка (как зависший login)."""
    lock = AccountLock(path, purpose=purpose)
    lock.__enter__()
    os.pwrite(lock._fd, b"since=%d\npurpose=%s\n" % (int(time.time()) - age_s, purpose.encode()), 0)
    return lock


def test_busy_alert_only_after_30_minutes_and_only_once(tmp_path):
    p = tmp_path / "l"
    lock = _fake_old_holder(p, 29 * 60)
    try:
        assert ts.busy_alert_due(p) is None  # 29 минут: еще рано
        os.pwrite(lock._fd, b"since=%d\npurpose=login\n" % (int(time.time()) - 31 * 60), 0)
        due = ts.busy_alert_due(p)
        assert due is not None and due[1] == "login"
        ts.mark_busy_alerted(p, due[0])
        assert ts.busy_alert_due(p) is None  # уже оповещали об этом владельце
        assert stat.S_IMODE(ts._marker(p).stat().st_mode) == 0o600
    finally:
        lock.__exit__(None, None, None)


def test_channel_busy_over_30_min_notifies_once_then_again_after_free(tmp_path):
    from echo_api.publishing.channels import TildaChannel

    p = tmp_path / "l"
    notes = []
    ch = TildaChannel(lambda: None, HaltFlag(tmp_path / "halt"), "1", lambda: AccountLock(p),
                      notify=lambda m: notes.append(m) or True)  # доставку подтверждает только True (решение 94)
    held = _fake_old_holder(p, 40 * 60)
    try:
        for _ in range(6):  # таймер каждые 5 минут
            assert ch.ready() == "tilda_busy"
        assert len(notes) == 1 and "30 минут" in notes[0] and "login" in notes[0]
    finally:
        held.__exit__(None, None, None)
    assert ch.ready() == "" and not ts._marker(p).exists()  # свободна: отметка снята
    held = _fake_old_holder(p, 50 * 60)
    try:
        assert ch.ready() == "tilda_busy" and len(notes) == 2  # новая долгая занятость оповещает заново
    finally:
        held.__exit__(None, None, None)


def test_channel_busy_notify_not_confirmed_repeats_until_delivered(tmp_path):
    """Транспорт вернул False или None: отметка «оповещено» не ставится, оповещение повторяется (решение 94)."""
    from echo_api.publishing.channels import TildaChannel

    p = tmp_path / "l"
    notes, answers = [], [False, None, True]
    ch = TildaChannel(lambda: None, HaltFlag(tmp_path / "halt"), "1", lambda: AccountLock(p),
                      notify=lambda m: notes.append(m) or answers.pop(0) if answers else notes.append(m) or True)
    held = _fake_old_holder(p, 40 * 60)
    try:
        for _ in range(5):
            assert ch.ready() == "tilda_busy"
        assert len(notes) == 3  # три отправки: False, None, True; после подтверждения тишина
    finally:
        held.__exit__(None, None, None)


def test_channel_busy_short_holder_does_not_notify(tmp_path):
    from echo_api.publishing.channels import TildaChannel

    p = tmp_path / "l"
    notes = []
    ch = TildaChannel(lambda: None, HaltFlag(tmp_path / "halt"), "1", lambda: AccountLock(p), notify=notes.append)
    with AccountLock(p, purpose="publish"):
        assert ch.ready() == "tilda_busy"
    assert notes == []


def test_failed_notification_is_retried_next_time(tmp_path):
    from echo_api.publishing.channels import TildaChannel

    p = tmp_path / "l"
    calls = []

    def flaky(m):
        calls.append(m)
        if len(calls) == 1:
            raise RuntimeError("down")
        return True

    ch = TildaChannel(lambda: None, HaltFlag(tmp_path / "halt"), "1", lambda: AccountLock(p), notify=flaky)
    held = _fake_old_holder(p, 40 * 60)
    try:
        ch.ready()
        ch.ready()
        ch.ready()
    finally:
        held.__exit__(None, None, None)
    assert len(calls) == 2  # первая не дошла: отметки нет, вторая дошла, третьей нет


# --- login: срок ожидания и ввод -------------------------------------------------------------------------------------
def test_wait_for_enter_timeout_eof_and_enter(monkeypatch):
    import io
    import sys

    from echo_api.publishers.tilda_browser import wait_for_enter

    r, w = os.pipe()
    monkeypatch.setattr(sys, "stdin", os.fdopen(r))
    assert wait_for_enter("", 0.2) is False  # ничего не ввели: время вышло
    os.write(w, b"\n")
    assert wait_for_enter("", 1) is True
    os.close(w)
    assert wait_for_enter("", 1) is False  # ввод закрыт без Enter: вход не подтвержден
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert wait_for_enter("", 0.1) in (True, False)  # не-файловый stdin не роняет ожидание


# --- CLI -------------------------------------------------------------------------------------------------------------
def test_cli_gen_key_writes_0600_never_prints_and_never_overwrites(tmp_path, capsys):
    from echo_api.publishers import cli

    out = tmp_path / "k.env"
    assert cli.main(["gen-key", "--out", str(out)]) == 0
    text = out.read_text()
    key = text.strip().split("=", 1)[1]
    assert stat.S_IMODE(out.stat().st_mode) == 0o600 and len(crypto._decode(key)) == 32
    assert key not in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["gen-key", "--out", str(out)])
    assert out.read_text() == text
    with pytest.raises(SystemExit):
        cli.main(["gen-key", "--out", "relative.env"])


def test_cli_check_config_and_session_info_print_no_secrets(tmp_path, capsys):
    from echo_api.publishers import cli

    assert cli.main(["check-config"]) == 0
    write_state(Path(os.environ["TILDA_STORAGE_STATE"]), STATE)
    assert cli.main(["session-info"]) == 0
    out = capsys.readouterr().out
    assert "куки: 1" in out and "2030" in out
    assert "SECRET-COOKIE-VALUE" not in out and "sid" not in out and KEY not in out


def test_cli_session_info_without_file_fails_cleanly(capsys):
    from echo_api.publishers import cli

    assert cli.main(["session-info"]) == 1
    assert "нет файла сессии" in capsys.readouterr().err


def test_cli_login_busy_gives_hint_not_traceback(monkeypatch, capsys):
    import echo_api.publishers.tilda_browser as tb
    from echo_api.publishers import cli

    def busy(*a, **k):
        raise AccountBusy("x")

    monkeypatch.setenv("TILDA_LOGIN_URL", "https://tilda.ru/login/")
    monkeypatch.setenv("TILDA_FEED_URL", "https://tilda.cc/projects/feeds/?projectid=1")
    monkeypatch.setenv("TILDA_PROJECT_ID", "1")
    monkeypatch.setattr(tb, "interactive_login", busy)
    assert cli.main(["login"]) == 1
    assert "занята" in capsys.readouterr().err
