"""Файл сессии Тильды (storage_state соавтора) и блокировка учетки.

Сессия соавтора равна паролю: хранится только зашифрованной (AES-256-GCM, crypto.py, ключ TOKEN_ENC_KEY из окружения,
вне базы и репозитория). Открытого JSON на диске нет: Playwright получает словарь из памяти.
Запись: временный файл в том же каталоге создается сразу с правами 0600 (O_EXCL, под umask 0o077), права проверяются
по fstat без молчаливого chmod, затем атомарный os.replace. Окна с правами шире 0600 нет.
Чтение: файл с правами для группы или остальных, символьная ссылка, не наш формат или открытый JSON отвергаются.
Блокировка: один flock на учетку (одна учетка соавтора на всех клиентов): два вызова не пишут одну сессию и не импортируют
одновременно. Второй вызов не ждет, а получает AccountBusy.
"""
import fcntl
import json
import os
import stat
from pathlib import Path

from .. import crypto

PROVIDER = "tilda"
FIELD = "storage_state"
MAGIC = b"ECHO-TILDA-SESSION-1\n"  # префикс не секретный: отличает наш файл от открытого JSON


class SessionFileError(Exception):
    """Нельзя доверять файлу сессии или его записать. Текст без содержимого файла и без ключа.

    needs_login: сессии нет или она другого формата, поможет только новый вход человеком (иначе сбой настройки сервера)."""

    def __init__(self, msg: str, needs_login: bool = False):
        super().__init__(msg)
        self.needs_login = needs_login


class AccountBusy(Exception):
    """Учетку Тильды уже держит другой вызов."""


def _aad_owner(project_id: str) -> str:
    return f"project:{project_id}"  # сессию нельзя подложить под другой проект


def write_state(path: Path, state: dict, project_id: str) -> None:
    try:
        blob = MAGIC + crypto.encrypt(json.dumps(state, ensure_ascii=False), _aad_owner(project_id), PROVIDER, FIELD)
    except crypto.CryptoError:
        raise SessionFileError("нет ключа TOKEN_ENC_KEY: сессию не зашифровать, открытой записи нет") from None
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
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


def read_state(path: Path, project_id: str) -> dict:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        raise SessionFileError("нет файла сессии: нужен ручной вход (команда login)", needs_login=True) from None
    except OSError:
        raise SessionFileError("файл сессии не открыть (символьная ссылка или нет доступа)") from None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or stat.S_IMODE(st.st_mode) & 0o077:
            raise SessionFileError(f"права файла сессии {oct(stat.S_IMODE(st.st_mode))}: доступ группе и остальным запрещен")
        raw = f.read()
    if not raw.startswith(MAGIC):
        raise SessionFileError("файл сессии не зашифрован или другого формата: нужен повторный вход (команда login)", needs_login=True)
    try:
        return json.loads(crypto.decrypt(raw[len(MAGIC):], _aad_owner(project_id), PROVIDER, FIELD))
    except crypto.KeyUnavailable:
        raise SessionFileError("нет ключа TOKEN_ENC_KEY") from None
    except (crypto.CryptoError, ValueError):
        raise SessionFileError("файл сессии не расшифровать: другой ключ или проект, или файл поврежден", needs_login=True) from None


class AccountLock:
    """flock на файл рядом с сессией. Держится на время вызова; снимается и при падении процесса."""

    def __init__(self, path: Path):
        self.path = path
        self._fd: int | None = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        old = os.umask(0o077)
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        finally:
            os.umask(old)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise AccountBusy("учетка Тильды занята другим вызовом") from None
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd
        return self

    def __exit__(self, *exc):
        fd, self._fd = self._fd, None
        if fd is not None:
            os.close(fd)  # закрытие снимает flock
        return False
