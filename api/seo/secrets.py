"""Источники секретов.

Формат FileSource: отдельный файл с одним значением в UTF-8. Читаются байты, перевод
строк не преобразуется. Ровно один завершающий перевод строки ("\\n" или "\\r\\n")
считается окончанием строки файла и в значение не входит (так файл сохраняют редакторы
и echo). Все остальные символы, включая внутренние CR и LF, пробелы по краям и BOM,
остаются как есть. Невалидный UTF-8 или файл больше 64 КиБ дает SecretError.

Общий secrets.env загружается systemd как EnvironmentFile; FileSource не разбирает shell.
"""
import os
import stat


_LIMIT = 65536  # байт в значении, без завершающего перевода строки


class SecretError(RuntimeError):
    pass


def _value(value):
    if not isinstance(value, str) or not value.strip():
        raise SecretError('Секрет недоступен')
    return value


class EnvironmentSource:
    def __init__(self, environment=None):
        self.environment = os.environ if environment is None else environment

    def get(self, name):
        return _value(self.environment.get(name))


class FileSource:
    def __init__(self, path):
        self.path = path

    def get(self):
        fd = None
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.geteuid() or info.st_size > _LIMIT + 2:
                raise SecretError('Небезопасный файл секрета')
            with os.fdopen(fd, 'rb') as stream:
                fd = None
                raw = stream.read(_LIMIT + 3)
            if raw.endswith(b'\r\n'):
                raw = raw[:-2]
            elif raw.endswith(b'\n'):
                raw = raw[:-1]
            if len(raw) > _LIMIT:
                raise SecretError('Небезопасный файл секрета')
            return _value(raw.decode('utf-8'))
        except (OSError, UnicodeError, ValueError):
            raise SecretError('Файл секрета недоступен') from None
        finally:
            if fd is not None:
                os.close(fd)


class ConnectionSource:
    """read(client_id, name) получает и расшифровывает секрет конкретного клиента.

    Вызывающий код обязан передать проверенный идентификатор клиента из сессии.
    Хранилище и шифрование реализуются отдельно с таблицей connection.
    """
    def __init__(self, read):
        self.read = read

    def get(self, client_id, name):
        if not isinstance(client_id, str) or not client_id.strip() or not isinstance(name, str) or not name:
            raise SecretError('Не задан клиент или источник')
        try:
            value = self.read(client_id, name)
        except Exception:
            raise SecretError('Подключение недоступно') from None
        return _value(value)
