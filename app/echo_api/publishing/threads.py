"""Текстовый адаптер Threads. Подключение к реестру выполняется отдельной задачей."""
import re
from datetime import timedelta
from urllib.parse import urlsplit

import httpx

from . import marker
from .base import (
    KEY_RE,
    RECONCILE_MIN_DELAY,
    NotSent,
    Outgoing,
    Published,
    ReconcileError,
    ReconcileTooEarly,
    Rejected,
    Unknown,
    UnknownNeedsHuman,
)

API = "https://graph.threads.com"
ID_RE = re.compile(r"^[0-9]{1,32}$")
TEXT_LIMIT = 500


def text_size(text: str) -> int:
    # Консервативный подсчет эмодзи по байтам, включая составные последовательности.
    def size(c):
        n = ord(c)
        if n >= 0x1F000 or 0x2600 <= n <= 0x27BF or n in (0x200D, 0xFE0F, 0x20E3):
            return len(c.encode("utf-8"))
        return 1

    return sum(size(c) for c in text)


class ThreadsChannel:
    """Одна попытка без повторов. При unknown сверку выполняет человек."""

    platform = "threads"
    channel = "threads"
    auto_reconcile = False
    supports_media = False

    def __init__(self, user_id: str, access_token: str, *, marker_secret: bytes, transport=None):
        if not isinstance(user_id, str) or not ID_RE.fullmatch(user_id):
            raise ValueError("неверный идентификатор Threads")
        if not isinstance(access_token, str) or not access_token or any(c.isspace() for c in access_token):
            raise ValueError("неверный токен Threads")
        marker.token(marker_secret, "echo-0-0-threads")  # проверка секрета до запросов
        self._secret = marker_secret
        self._user = user_id
        self._token = access_token
        # Без прокси из окружения и переходов на другой адрес с авторизацией.
        self._http = httpx.Client(transport=transport, timeout=15, follow_redirects=False, trust_env=False)

    def target(self) -> str:
        return "threads:" + self._user

    def ready(self) -> str:
        return ""

    def close(self) -> None:
        self._http.close()

    def _request(self, method, path, fields, *, sending=False):
        try:
            options = {"params": fields} if method == "GET" else {"data": fields}
            response = self._http.request(method, API + "/" + path,
                                          headers={"Authorization": "Bearer " + self._token}, **options)
        except httpx.ConnectError:
            raise NotSent("threads: соединение не установлено") from None
        except httpx.HTTPError:
            if sending:
                raise Unknown("threads: исход отправки неизвестен") from None
            raise UnknownNeedsHuman("threads: состояние контейнера неизвестно") from None
        if response.status_code == 429:
            retry = response.headers.get("Retry-After", "")
            raise NotSent("threads: предел запросов", retry_after=min(int(retry), 3600) if re.fullmatch(r"[0-9]{1,8}", retry) else None)
        if 400 <= response.status_code < 500:
            # Graph может вернуть HTTP 400 при временном сбое уже принятой отправки.
            if sending:
                try:
                    error = response.json().get("error")
                except (ValueError, AttributeError):
                    error = None
                if (not isinstance(error, dict) or not error or error.get("is_transient") is True
                        or error.get("code") in (1, 2)):
                    raise Unknown("threads: исход отправки неизвестен") from None
            raise Rejected("threads: отказ API (%d)" % response.status_code)
        if not 200 <= response.status_code < 300:
            raise Unknown("threads: ответ API не подтвержден")
        try:
            data = response.json()
        except ValueError:
            raise Unknown("threads: неверный ответ API") from None
        if not isinstance(data, dict) or "error" in data:
            raise Unknown("threads: неверный ответ API")
        return data

    def publish(self, item: Outgoing) -> Published:
        if (item.channel != self.channel or not KEY_RE.fullmatch(item.key)
                or not item.key.endswith("-" + self.channel) or item.key.startswith("echo-check-")):
            raise Rejected("threads: неверный ключ канала")
        text = item.body
        try:
            link = marker.article_link(item.article_url, self.channel, marker.token(self._secret, item.key))
        except (marker.VariantError, ValueError):
            raise Rejected("threads: неверный адрес статьи") from None
        if not text.strip() or text_size(text) > TEXT_LIMIT or "\x00" in text:
            raise Rejected("threads: неверный текст")
        first_url = re.search(r"https?://", text, re.IGNORECASE)
        boundary = r"(?<![0-9A-Za-z/._~%?&=:;,+!*$@#-])" + re.escape(link) + r"(?![0-9A-Za-z/._~%?&=+#-])"
        if (not first_url or first_url.start() != text.find(link)
                or text.count(link) != 1 or len(re.findall(boundary, text)) != 1):
            raise Rejected("threads: нужна первая ссылка статьи с токеном повтора")
        container = self._request("POST", self._user + "/threads",
                                  {"media_type": "TEXT", "text": text}, sending=True).get("id")
        if not isinstance(container, str) or not ID_RE.fullmatch(container):
            raise Unknown("threads: нет идентификатора контейнера")
        # При сбое чтения после создания не разрешаем повтор всей операции.
        try:
            status = self._request("GET", container, {"fields": "status"}).get("status")
        except (NotSent, Rejected, Unknown):
            raise UnknownNeedsHuman("threads: не удалось проверить контейнер") from None
        if status == "ERROR" or status == "EXPIRED":
            raise Rejected("threads: контейнер отклонен")
        if status != "FINISHED":
            raise UnknownNeedsHuman("threads: контейнер ожидает обработки или уже опубликован")
        post = self._request("POST", self._user + "/threads_publish",
                             {"creation_id": container}, sending=True).get("id")
        if not isinstance(post, str) or not ID_RE.fullmatch(post):
            raise Unknown("threads: нет идентификатора публикации")
        # После подтвержденной отправки никакая ошибка чтения не разрешает повтор.
        try:
            permalink = self._request("GET", post, {"fields": "permalink"}).get("permalink", "")
            parsed = urlsplit(permalink)
            if (parsed.scheme != "https" or parsed.netloc not in ("threads.net", "www.threads.net",
                                                                    "threads.com", "www.threads.com")
                    or not re.fullmatch(r"/@[A-Za-z0-9._]+/post/[A-Za-z0-9_-]+/?", parsed.path)
                    or parsed.query or parsed.fragment or re.search(r"[\s\x00-\x1f\x7f\\]", permalink)):
                raise ValueError()
        except Exception:  # noqa: BLE001 - после отправки любой сбой должен сохранить ID поста
            raise UnknownNeedsHuman("threads: публикация создана, адрес не подтвержден", external_id=post) from None
        return Published(post, permalink, "publish")

    def reconcile(self, item: Outgoing, *, attempt_started_at, now):
        if attempt_started_at is None or now is None or now < attempt_started_at + timedelta(seconds=RECONCILE_MIN_DELAY):
            raise ReconcileTooEarly("threads: рано для сверки")
        # API не предоставляет ключ идемпотентности Echo. Совпадение текста не доказывает авторство попытки.
        raise ReconcileError("threads: требуется ручная сверка публикации")
