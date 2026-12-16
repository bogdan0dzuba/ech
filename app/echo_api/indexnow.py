"""Изолированное ядро IndexNow (Refs #39), без подключения к боевому публикатору."""
import re
import secrets
from dataclasses import dataclass, field
from typing import Callable, Protocol
from urllib.parse import urlsplit

import httpx

ENDPOINT = "https://yandex.com/indexnow"
MAX_BATCH = 1000  # протокол допускает до 10 000
KEY_RE = re.compile(r"[A-Za-z0-9-]{8,128}")
HASH_RE = re.compile(r"[0-9a-f]{64}")
LABEL_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


@dataclass(frozen=True)
class SiteKey:
    """Ключ отдельного подтвержденного хоста; в repr не выводится."""

    host: str
    key: str = field(repr=False)

    def __post_init__(self):
        if (len(self.host) > 253 or not all(LABEL_RE.fullmatch(p) for p in self.host.split("."))
                or "." not in self.host or not self.host.rsplit(".", 1)[1][0].isalpha()):
            raise ValueError("invalid_host")
        if not KEY_RE.fullmatch(self.key):
            raise ValueError("invalid_key")

    @classmethod
    def generate(cls, host: str):
        return cls(host, secrets.token_hex(16))

    def key_file(self) -> tuple[str, bytes]:
        """Имя файла в корне сайта и содержимое UTF-8. Не пишет файл и не публикует его."""
        return self.key + ".txt", self.key.encode("utf-8")


@dataclass(frozen=True)
class Change:
    url: str = field(repr=False)
    sha256: str = field(repr=False)


def _validate(site: SiteKey, change: Change) -> None:
    # Только канонические HTTPS-адреса подтвержденного хоста, без параметров и фрагментов.
    # Адреса с query могут содержать идентификаторы; их поддержку согласовывать отдельно.
    if (not change.url.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in change.url)
            or any(c in change.url for c in "\\?#") or not HASH_RE.fullmatch(change.sha256)):
        raise ValueError("invalid_change")
    if re.search(r"%(?![0-9a-fA-F]{2})", change.url):
        raise ValueError("invalid_change")
    parts = urlsplit(change.url)
    if parts.scheme != "https" or parts.netloc != site.host or not parts.path.startswith("/"):
        raise ValueError("invalid_url")


def plan(site: SiteKey, changes: list[Change]) -> list[tuple[Change, ...]]:
    """Проверить всю пачку до отправки; одинаковые записи объединить, конфликт версий отклонить."""
    unique: dict[str, Change] = {}
    for change in changes:
        _validate(site, change)
        if change.url in unique and unique[change.url] != change:
            raise ValueError("conflicting_versions")
        unique[change.url] = change
    items = list(unique.values())
    return [tuple(items[i:i + MAX_BATCH]) for i in range(0, len(items), MAX_BATCH)]


@dataclass(frozen=True)
class Reservation:
    ticket: str = field(repr=False)
    changes: tuple[Change, ...] = field(repr=False)


class Ledger(Protocol):
    """Хранилище вызывающей стороны: реализация и подключение к базе отдельной приемкой.

    reserve атомарно и долговечно резервирует ранее не отправленную версию по клиенту/хосту/URL;
    повтор той же текущей версии и конкурентная попытка не возвращаются. Учитывает паузу клиента,
    ограничения частоты и неподтвержденные исходы; сеть до commit не вызывается.
    finish записывает только итог своей попытки, не перезаписывая новую. Ошибка finish не дает автоповтор.
    """

    def reserve(self, site: SiteKey, changes: tuple[Change, ...]) -> Reservation | None: ...

    def finish(self, reservation: Reservation, outcome: str, status: int | None) -> None: ...


@dataclass(frozen=True)
class Receipt:
    count: int
    outcome: str
    status: int | None


def post_indexnow(payload: dict) -> int:
    """Только фиксированный адрес поисковика; переадресации и автоматические повторы запрещены."""
    with httpx.Client(timeout=15.0, follow_redirects=False, trust_env=False) as client:
        return client.post(ENDPOINT, json=payload).status_code


def submit(site: SiteKey, changes: list[Change], ledger: Ledger, *, verified: bool,
           send: Callable[[dict], int] = post_indexnow) -> list[Receipt]:
    """Только после подтвержденной публикации индексируемого URL и наличия файла ключа.

    Вызывающая сторона проверяет владение хостом и отсутствие noindex. По умолчанию ничего
    не запускается: пока нет проверенного Ledger и подключения к публикатору, вызов запрещен.
    """
    if not verified:
        return []
    batches = plan(site, changes)
    receipts = []
    for batch in batches:
        reservation = ledger.reserve(site, batch)
        if reservation is None:
            continue
        chosen = reservation.changes
        if not chosen or len(set(chosen)) != len(chosen) or not set(chosen).issubset(batch):
            raise ValueError("invalid_reservation")
        payload = {"host": site.host, "key": site.key, "urlList": [c.url for c in chosen]}
        try:
            status = send(payload)
        except Exception:  # не печатаем исключение: оно может содержать адреса и ключ
            status = None
        outcome = {200: "received", 202: "key_pending", 400: "invalid", 403: "invalid_key",
                   422: "invalid", 429: "rate_limited"}.get(status, "unknown")
        ledger.finish(reservation, outcome, status)
        receipts.append(Receipt(len(chosen), outcome, status))
        if outcome != "received":  # не увеличиваем нагрузку после ограничения или неизвестного исхода
            break
    return receipts
