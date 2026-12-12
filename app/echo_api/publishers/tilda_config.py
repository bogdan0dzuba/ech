"""Настройка учетки Тильды для рабочей сборки канала (Issue 243, пп. 1-2, решение 69).

Одна учетка соавтора на всех клиентов: у нее одно имя, один файл сессии, одна блокировка и один флаг остановки. Все пути и имя
задаются ЯВНО и абсолютными путями; умолчаний нет (молчаливое умолчание дало бы две блокировки при двух учетках или
блокировку внутри каталога, который кто-то перенес). Ошибки без значений: имена переменных и причина, без путей и ключей.

Окружение службы публикатора (файл с правами 0600/0640, не репозиторий):
  TILDA_ACCOUNT_NAME   имя учетки (a-z, 0-9, _, -; до 32 знаков), входит в AAD шифрования файла сессии
  TILDA_STORAGE_STATE  абсолютный путь зашифрованного файла сессии
  TILDA_ACCOUNT_LOCK   абсолютный путь файла блокировки учетки
  TILDA_HALT_FLAG      абсолютный путь флага остановки
  TILDA_SESSION_KEY    отдельный ключ шифрования сессии (32 байта base64url), НЕ равен TOKEN_ENC_KEY
  TILDA_SESSION_KEY_PREV (необязательно, при смене ключа)
  TILDA_CHROMIUM       (необязательно) абсолютный путь к Chromium
  TILDA_FEED_HOSTS     (необязательно) дополнительные хосты админки потока через запятую; по умолчанию tilda.cc и tilda.ru
                       (хосты не проверены вживую: нет данных до проверки на тестовом проекте)
Флаг остановки лежит в ДРУГОМ каталоге, чем блокировка: сломанный каталог блокировки не должен лишать нас возможности
поставить флаг (иначе оповещение уходило бы на каждом запуске таймера).
"""
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .. import crypto
from . import tilda_session as ts


class TildaConfigError(Exception):
    """Настройка учетки или проекта неверна. Текст без значений переменных."""


@dataclass(frozen=True)
class TildaAccount:
    name: str
    session_path: Path
    lock_path: Path
    halt_path: Path
    chromium: str | None = None

    def lock(self, wait_s: float = 0.0, purpose: str = "publish") -> ts.AccountLock:
        return ts.AccountLock(self.lock_path, wait_s=wait_s, purpose=purpose)

    def paths(self) -> tuple[Path, Path, Path]:
        return self.session_path, self.lock_path, self.halt_path


def _abs_path(name: str, problems: list[str]) -> Path | None:
    raw = os.environ.get(name, "")
    if not raw:
        problems.append("%s не задан" % name)
        return None
    p = Path(raw)
    if not p.is_absolute() or os.path.normpath(raw) != raw or raw.endswith("/"):
        problems.append("%s: нужен абсолютный путь без «..», «.» и лишних косых черт" % name)
        return None
    return p


def load_account() -> TildaAccount:
    """Читает и проверяет настройку учетки из окружения. Не создает файлов и не запускает браузер."""
    problems: list[str] = []
    name = os.environ.get("TILDA_ACCOUNT_NAME", "").strip()
    if not ts.ACCOUNT_RE.fullmatch(name):
        problems.append("TILDA_ACCOUNT_NAME не задан или неверный (a-z, 0-9, _ и -, до 32 знаков)")
    session = _abs_path("TILDA_STORAGE_STATE", problems)
    lock = _abs_path("TILDA_ACCOUNT_LOCK", problems)
    halt = _abs_path("TILDA_HALT_FLAG", problems)
    paths = [p for p in (session, lock, halt) if p is not None]
    if len(set(paths)) != len(paths):
        problems.append("TILDA_STORAGE_STATE, TILDA_ACCOUNT_LOCK и TILDA_HALT_FLAG должны быть разными файлами")
    if lock is not None and halt is not None and lock.parent == halt.parent:
        problems.append("TILDA_HALT_FLAG должен лежать в другом каталоге, чем TILDA_ACCOUNT_LOCK")
    try:
        crypto._named_key(ts.KEY_ENV)
    except crypto.KeyUnavailable:
        problems.append("%s не задан или не 32 байта в base64url" % ts.KEY_ENV)
    try:
        crypto._named_previous(ts.KEY_PREV_ENV)
    except crypto.KeyUnavailable:
        problems.append("%s задан, но не 32 байта в base64url" % ts.KEY_PREV_ENV)
    try:
        ts._check_keys()
    except ts.SessionFileError as e:
        problems.append(str(e))
    chromium = os.environ.get("TILDA_CHROMIUM") or None
    if chromium is not None and not os.path.isabs(chromium):
        problems.append("TILDA_CHROMIUM: нужен абсолютный путь")
    if problems:
        raise TildaConfigError("; ".join(problems))
    return TildaAccount(name, session, lock, halt, chromium)  # type: ignore[arg-type]


def check_accounts(accounts: Iterable[TildaAccount]) -> None:
    """Все проекты одной учетки используют один файл сессии, одну блокировку и один флаг; разные учетки не делят пути.

    Вызывается при сборке каналов всех клиентов: расхождение это ошибка настройки, публикация не стартует."""
    by_name: dict[str, TildaAccount] = {}
    owner_of: dict[Path, str] = {}
    for a in accounts:
        prev = by_name.setdefault(a.name, a)
        if prev.paths() != a.paths():
            raise TildaConfigError("учетка «%s»: у ее проектов разные файл сессии, блокировка или флаг остановки" % a.name)
        for p in a.paths():
            if owner_of.setdefault(p, a.name) != a.name:
                raise TildaConfigError("учетки «%s» и «%s» делят один путь (сессия, блокировка или флаг)" % (owner_of[p], a.name))


DEFAULT_FEED_HOSTS = ("tilda.cc", "tilda.ru")


def feed_hosts() -> tuple[str, ...]:
    extra = tuple(h.strip().lower() for h in os.environ.get("TILDA_FEED_HOSTS", "").split(",") if h.strip())
    return DEFAULT_FEED_HOSTS + extra


def single_projectid(query: str) -> str | None:
    """Значение projectid, если оно в запросе ровно одно (два значения, пустое или с ведущим нулем: None). Админка Тильды при
    двух значениях может взять любое, поэтому такой адрес не принимается."""
    vals = parse_qs(query, keep_blank_values=True).get("projectid", [])
    return vals[0] if len(vals) == 1 and re.fullmatch(r"[1-9][0-9]{0,11}", vals[0]) else None


def check_project(project_id: str, feed_url: str) -> None:
    """Адрес потока ведет на https-хост админки Тильды (tilda.cc, tilda.ru, TILDA_FEED_HOSTS; на 127.0.0.1 для проверки на
    макете допускается http) и содержит projectid, равный project_id (только ASCII-цифры)."""
    if not re.fullmatch(r"[1-9][0-9]{0,11}", str(project_id)):
        raise TildaConfigError("project_id Тильды: цифры 0-9 без ведущего нуля")
    if "\\" in feed_url or any(ord(c) < 33 for c in feed_url):
        raise TildaConfigError("адрес потока Тильды: обратная косая черта, пробелы и управляющие символы не допускаются")
    u = urlsplit(feed_url)
    host = (u.hostname or "").lower()
    loopback = host in ("127.0.0.1", "localhost")
    if not host or (u.scheme != "https" and not (u.scheme == "http" and loopback)):
        raise TildaConfigError("адрес потока Тильды: нужен https")
    if not loopback and host not in feed_hosts():
        raise TildaConfigError("адрес потока Тильды: хост не из списка админки Тильды (tilda.cc, tilda.ru, TILDA_FEED_HOSTS)")
    if u.username is not None or u.password is not None or "@" in u.netloc:
        raise TildaConfigError("адрес потока Тильды: имя пользователя в адресе не допускается")
    if not loopback and u.port is not None:
        raise TildaConfigError("адрес потока Тильды: порт в адресе не допускается")
    if single_projectid(u.query) != str(project_id):
        raise TildaConfigError("адрес потока Тильды: нужен ровно один projectid, равный project_id")
