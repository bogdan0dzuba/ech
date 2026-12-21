"""Безопасное локальное сохранение ключей Echo AI (Refs #32). Linux, стандартная библиотека."""
import fcntl
import getpass
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import warnings

NAMES = frozenset({
    "PSI_API_KEY", "YANDEX_CLIENT_ID", "YANDEX_CLIENT_SECRET",
    "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET",
    "ECHO_VK_APP_ID", "THREADS_APP_ID", "THREADS_APP_SECRET",
    "OAUTH_STATE_KEY", "WORDSTAT_TOKEN", "WORDSTAT_API_KEY",
    "WORDSTAT_FOLDER_ID", "POSTBOX_KEY_ID", "POSTBOX_KEY_SECRET", "POSTBOX_FROM",
    "TELEGRAM_ALERT_CHAT_ID",
    # выдача Яндекса (Issue #976): отдельный ключ с областью yc.search-api.execute и каталог; службам не передается
    "YANDEX_SEARCH_API_KEY", "YANDEX_SEARCH_FOLDER_ID",
    # GitHub App Echo AI (Issue #757, решение 819): секрет клиента OAuth. Закрытый ключ сюда не пишется (этот файл читает
    # ключ CI): его передает echo-ctl gh-app-key прямо в /etc/echo/api.env
    "ECHO_GH_APP_CLIENT_SECRET",
})
# Снятые имена (решение 54: токен бота Telegram один, вводится в кабинете): строки из старого файла читаются и при
# следующей записи не переносятся; значение не проверяется и не печатается. Если такой токен лежал в файле,
# перевыпустить его через @BotFather (/revoke).
RETIRED = frozenset({"TELEGRAM_BOT_TOKEN", "TELEGRAM_TEST_CHAT_ID"})
# Ключ шифрования токенов клиентов (#48) сюда не входит: этот файл читает ключ CI (echo-deploy),
# ключ шифрования должен лежать отдельно, например в /etc/echo (root:echo, 0640).
TOKEN = re.compile(r"[A-Za-z0-9._~+/:=@-]{1,8192}")
MAX_FILE = 131072


class SecretError(RuntimeError):
    pass


def validate(name, value):
    if name not in NAMES or not isinstance(value, str) or not TOKEN.fullmatch(value):
        raise SecretError("Недопустимое имя или формат значения")


def checked_file(fd):
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
            or info.st_size > MAX_FILE):
        raise SecretError("Небезопасный файл")


def open_dir(parent, name, exact=False):
    try:
        os.mkdir(name, 0o700, dir_fd=parent)
    except FileExistsError:
        pass
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    info = os.fstat(fd)
    mode = stat.S_IMODE(info.st_mode)
    if info.st_uid != os.geteuid() or mode & 0o022 or (exact and mode != 0o700):
        os.close(fd)
        raise SecretError("Небезопасный каталог")
    return fd


def load(directory):
    try:
        fd = os.open("secrets.env", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=directory)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, "rb") as stream:
        checked_file(stream.fileno())
        raw = stream.read(MAX_FILE + 1)
    if len(raw) > MAX_FILE:
        raise SecretError("Слишком большой файл")
    values = {}
    for line in raw.decode("ascii").splitlines():
        name, sep, value = line.partition("=")
        if not sep or name in values:
            raise SecretError("Неизвестный формат файла")
        if name in RETIRED:
            continue
        validate(name, value)
        values[name] = value
    return values


def write_locked(directory, name, value):
    lock = os.open(".secrets.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
                   | os.O_NONBLOCK, 0o600, dir_fd=directory)
    try:
        checked_file(lock)
        fcntl.flock(lock, fcntl.LOCK_EX)
        values = load(directory)
        values[name] = value
        payload = "".join(f"{key}={values[key]}\n" for key in sorted(values)).encode("ascii")
        if len(payload) > MAX_FILE:
            raise SecretError("Слишком большой файл")
        temp = ".secrets-" + secrets.token_hex(16)
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, "secrets.env", src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
        finally:
            try:
                os.unlink(temp, dir_fd=directory)
            except FileNotFoundError:
                pass
    finally:
        os.close(lock)


def set_secret(home, name, value):
    validate(name, value)
    try:
        root = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(root)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o022:
                raise SecretError("Небезопасный домашний каталог")
            config = open_dir(root, ".config")
            try:
                directory = open_dir(config, "echo-ai", exact=True)
                try:
                    write_locked(directory, name, value)
                finally:
                    os.close(directory)
            finally:
                os.close(config)
        finally:
            os.close(root)
    except (OSError, UnicodeError, ValueError):
        raise SecretError("Не удалось безопасно обновить файл") from None


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    from_stdin = argv[:1] == ["--stdin"]  # доставка из сценария: значение только во входном потоке
    if from_stdin:
        del argv[0]
    if len(argv) != 1 or argv[0] not in NAMES:
        print("Укажите только разрешенное имя переменной, без значения.", file=sys.stderr)
        return 2
    if os.geteuid() == 0:
        print("Запускайте от echo-deploy, не от root.", file=sys.stderr)
        return 2
    try:
        if from_stdin:
            if sys.stdin.isatty():
                raise SecretError("Нужен поток, а не терминал")
            value = sys.stdin.read(MAX_FILE).removesuffix("\n")
        else:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                value = getpass.getpass("Введите значение (скрытый ввод): ")
                confirmation = getpass.getpass("Повторите значение: ")
            if value != confirmation:
                raise SecretError("Значения не совпадают")
        set_secret(Path.home(), argv[0], value)
    except (SecretError, OSError, EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        print("Ключ не подтвержден: проверьте формат, терминал и права файла.", file=sys.stderr)
        return 1
    print("Ключ сохранен. Значение не выводилось.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
