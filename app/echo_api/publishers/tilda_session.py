"""Файл сессии Тильды (storage_state соавтора) и блокировка учетки.

Сессия соавтора равна паролю: хранится только зашифрованной (AES-256-GCM, crypto.py) ОТДЕЛЬНЫМ ключом TILDA_SESSION_KEY
(не TOKEN_ENC_KEY: решение 68, Issue 243). Утечка этого ключа открывает только сессию Тильды, а не токены клиентов, поэтому
`login` можно сделать на доверенной машине владельца и перенести файл на сервер. Ключ совпал с TOKEN_ENC_KEY: отказ.
Открытого JSON на диске нет: Playwright получает словарь из памяти.
Запись: временный файл в том же каталоге создается сразу с правами 0600 (O_EXCL, под umask 0o077), права проверяются
по fstat без молчаливого chmod, затем атомарный os.replace. Окна с правами шире 0600 нет.
Чтение: файл с правами для группы или остальных, символьная ссылка, не наш формат или открытый JSON отвергаются.
Блокировка: один flock на учетку (одна учетка соавтора на всех клиентов): два вызова не пишут одну сессию и не импортируют
одновременно. Вызов публикации не ждет, а получает AccountBusy; `login` ждет до 30 секунд (пробы ready() занимают учетку на
миг). Владелец блокировки пишет в файл время начала и назначение (без секретов): по ним определяется, что учетка занята
дольше 30 минут (зависший вход или вызов), и один раз оповещается человек (`busy_alert_due`, `mark_busy_alerted`).
Каталог сессий и файл блокировки проверяются: свой владелец, не символьная ссылка, нет записи для группы и остальных.
Любая ошибка ОС при работе с каталогом или файлом блокировки это SessionFileError (сбой настройки), а не неожиданное исключение.
"""
import fcntl
import json
import os
import re
import secrets
import stat
import time
from pathlib import Path

from .. import crypto

PROVIDER = "tilda"
FIELD = "storage_state"
KEY_ENV = "TILDA_SESSION_KEY"
KEY_PREV_ENV = "TILDA_SESSION_KEY_PREV"
MAGIC = b"ECHO-TILDA-SESSION-2\n"  # префикс не секретный; версия 2: ключ TILDA_SESSION_KEY (версия 1 шифровалась TOKEN_ENC_KEY)
ACCOUNT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
BUSY_ALERT_S = 30 * 60  # учетка занята дольше: оповещение человеку (Issue 243, п. 3)
LOGIN_LOCK_WAIT_S = 30.0  # login ждет учетку, пока ее на миг занимает проба ready()


class SessionFileError(Exception):
    """Нельзя доверять файлу сессии или его записать. Текст без содержимого файла и без ключа.

    needs_login: сессии нет или она другого формата, поможет только новый вход человеком (иначе сбой настройки сервера)."""

    def __init__(self, msg: str, needs_login: bool = False):
        super().__init__(msg)
        self.needs_login = needs_login


class AccountBusy(Exception):
    """Учетку Тильды уже держит другой вызов."""


LOCK_NAME = "tilda-account.lock"


def account_lock_path(state: Path) -> Path:
    """Один путь на учетку: из TILDA_ACCOUNT_LOCK (абсолютный) или рядом с каталогом сессий, не по имени файла проекта.

    В рабочей сборке канала (tilda_config.load_account) TILDA_ACCOUNT_LOCK обязателен; запасной путь только для прототипа CLI."""
    env = os.environ.get("TILDA_ACCOUNT_LOCK")
    if env:
        p = Path(env)
        if not p.is_absolute():
            raise SessionFileError("TILDA_ACCOUNT_LOCK должен быть абсолютным путем")
        return p
    return state.parent / LOCK_NAME


def _check_dir(d: Path) -> None:
    """Каталог секретов доверенный: наш, настоящий каталог (не ссылка), без записи для группы и остальных."""
    try:
        st = os.lstat(d)
    except OSError:
        raise SessionFileError("каталог сессии недоступен") from None
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) & 0o022:
        raise SessionFileError(f"каталог сессии небезопасен (владелец, ссылка или права {oct(stat.S_IMODE(st.st_mode))}): нужен свой каталог без записи для других")


def account_name() -> str:
    """Имя учетки соавтора: TILDA_ACCOUNT_NAME, задается явно (a-z, 0-9, _, -; до 32 знаков). Умолчания нет: сессия
    привязана к имени, а не к проекту, и тихая подстановка `main` скрыла бы настройку двух учеток."""
    name = os.environ.get("TILDA_ACCOUNT_NAME", "").strip()
    if not ACCOUNT_RE.fullmatch(name):
        raise SessionFileError("TILDA_ACCOUNT_NAME не задан или неверный (a-z, 0-9, _ и -, до 32 знаков)")
    return name


def _aad_owner() -> str:
    """Сессия принадлежит учетке соавтора, а не проекту: учетка одна на всех клиентов, файл один."""
    return "tilda-account:" + account_name()


def _check_keys() -> None:
    """Ключ сессии отдельный: совпадение с TOKEN_ENC_KEY (или его прежним значением) сводит смысл разделения к нулю."""
    for a in (KEY_ENV, KEY_PREV_ENV):
        for b in ("TOKEN_ENC_KEY", "TOKEN_ENC_KEY_PREV"):
            if crypto.same_key_value(a, b):
                raise SessionFileError("%s совпадает с %s: нужен отдельный ключ только для сессии Тильды" % (a, b))


def write_state(path: Path, state: dict) -> None:
    _check_keys()
    try:
        blob = MAGIC + crypto.encrypt_with(KEY_ENV, json.dumps(state, ensure_ascii=False), _aad_owner(), PROVIDER, FIELD)
    except crypto.CryptoError:
        raise SessionFileError("нет ключа TILDA_SESSION_KEY: сессию не зашифровать, открытой записи нет") from None
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    _check_dir(path.parent)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")  # случайное имя: остаток после SIGKILL не мешает
    old = os.umask(0o077)
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    finally:
        os.umask(old)
    try:
        try:
            mode = stat.S_IMODE(os.fstat(fd).st_mode)
            if mode != 0o600:  # не чиним молча: файл с чужими правами это сбой настройки
                raise SessionFileError(f"права временного файла сессии {oct(mode)}, нужны 0o600")
            with os.fdopen(fd, "wb") as f:
                fd = -1
                f.write(blob)
                f.flush()
                os.fsync(f.fileno())
        finally:
            if fd != -1:
                os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def read_state(path: Path) -> dict:
    _check_keys()
    if path.parent.exists():
        _check_dir(path.parent)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)  # NONBLOCK: FIFO вместо файла не вешает чтение
    except FileNotFoundError:
        raise SessionFileError("нет файла сессии: нужен ручной вход (команда login)", needs_login=True) from None
    except OSError:
        raise SessionFileError("файл сессии не открыть (символьная ссылка или нет доступа)") from None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or stat.S_IMODE(st.st_mode) & 0o077:
            raise SessionFileError(f"права файла сессии {oct(stat.S_IMODE(st.st_mode))}: доступ группе и остальным запрещен")
        if st.st_uid != os.geteuid():
            raise SessionFileError("файл сессии принадлежит другому пользователю")
        raw = f.read()
    if not raw.startswith(MAGIC):
        raise SessionFileError("файл сессии не зашифрован или другого формата: нужен повторный вход (команда login)", needs_login=True)
    try:
        return json.loads(crypto.decrypt_with(KEY_ENV, KEY_PREV_ENV, raw[len(MAGIC):], _aad_owner(), PROVIDER, FIELD))
    except crypto.KeyUnavailable:
        raise SessionFileError("нет ключа TILDA_SESSION_KEY") from None
    except (crypto.CryptoError, ValueError):
        raise SessionFileError("файл сессии не расшифровать: другой ключ или учетка, или файл поврежден", needs_login=True) from None


def _read_small(path: Path, limit: int = 256) -> bytes | None:
    """Читает маленький служебный файл рядом с блокировкой; любое отклонение (ссылка, чужой владелец, права) дает None."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as f:
            fd = -1
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) & 0o077:
                return None
            return f.read(limit)
    except OSError:
        return None
    finally:
        if fd != -1:
            os.close(fd)


def holder_info(lock_path: Path) -> tuple[int, str] | None:
    """(время начала в секундах Unix, назначение) текущего владельца блокировки, если он записал их в файл; иначе None.
    Файл читается без блокировки: данные подсказка для оповещения, не основание для решения о публикации."""
    raw = _read_small(lock_path)
    if not raw:
        return None
    m_since = re.search(rb"^since=(\d{1,12})$", raw, re.M)
    m_purpose = re.search(rb"^purpose=([a-z]{1,16})$", raw, re.M)
    if not m_since or not m_purpose:
        return None
    return int(m_since.group(1)), m_purpose.group(1).decode()


def _marker(lock_path: Path) -> Path:
    return lock_path.with_name(lock_path.name + ".alerted")


def busy_alert_due(lock_path: Path, now: float | None = None, threshold_s: int = BUSY_ALERT_S) -> tuple[int, str] | None:
    """Вызывается, когда учетка занята. Владелец держит ее дольше threshold_s и об этом еще не оповещали: (since, purpose).
    Иначе None. Данные читаются дважды с паузой: окно между захватом блокировки и записью времени не дает ложных оповещений."""
    now = time.time() if now is None else now
    first = holder_info(lock_path)
    if first is None or now - first[0] < threshold_s:
        return None
    time.sleep(0.1)
    if holder_info(lock_path) != first:
        return None
    done = _read_small(_marker(lock_path))
    if done is not None and done.strip() == str(first[0]).encode():
        return None  # об этом владельце уже оповещали
    return first


def mark_busy_alerted(lock_path: Path, since: int) -> None:
    """Запоминает, что об учетке, занятой с времени since, оповестили (один раз на один период занятости)."""
    old = os.umask(0o077)
    try:
        fd = os.open(_marker(lock_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    finally:
        os.umask(old)
    with os.fdopen(fd, "wb") as f:
        f.write(str(since).encode())


def clear_busy_alert(lock_path: Path) -> None:
    try:
        _marker(lock_path).unlink()
    except OSError:
        pass


class AccountLock:
    """flock на файл блокировки учетки. Держится на время вызова; снимается и при падении процесса.

    wait_s: сколько ждать занятую учетку (публикация 0: не ждет, login до LOGIN_LOCK_WAIT_S). purpose: назначение для оповещения."""

    def __init__(self, path: Path, wait_s: float = 0.0, purpose: str = "publish"):
        if not re.fullmatch(r"[a-z]{1,16}", purpose):
            raise ValueError("purpose: до 16 строчных латинских букв")
        self.path = path
        self.wait_s = wait_s
        self.purpose = purpose
        self._fd: int | None = None

    def __enter__(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError:
            raise SessionFileError("каталог блокировки учетки недоступен") from None
        _check_dir(self.path.parent)
        old = os.umask(0o077)
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError:
            raise SessionFileError("файл блокировки учетки недоступен (права, ссылка или каталог)") from None
        finally:
            os.umask(old)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) & 0o077:
                raise SessionFileError("файл блокировки учетки небезопасен (не обычный файл, чужой владелец или права шире 0600)")
            deadline = time.monotonic() + max(self.wait_s, 0.0)
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise AccountBusy("учетка Тильды занята другим вызовом") from None
                    time.sleep(0.2)
            try:  # время начала и назначение для оповещения о долгой занятости; сбой записи вызову не мешает
                os.ftruncate(fd, 0)
                os.pwrite(fd, b"since=%d\npurpose=%s\n" % (int(time.time()), self.purpose.encode()), 0)
            except OSError:
                pass
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd
        return self

    def __exit__(self, *exc):
        fd, self._fd = self._fd, None
        if fd is not None:
            try:
                os.ftruncate(fd, 0)  # владельца больше нет: устаревшее время не должно давать ложную «долгую занятость»
            except OSError:
                pass
            os.close(fd)  # закрытие снимает flock
        return False
