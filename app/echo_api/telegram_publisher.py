"""Адаптер публикации в Telegram-канал клиента (Issue #109, Refs #17, #95; спецификация docs/TELEGRAM.md).

Бот Echo AI администратор канала клиента. Адаптер отправляет ОДИН короткий пост со ссылкой на статью.
Правила docs/ARCHITECTURE.md, «Публикация без дублей»:
- у Bot API нет ключа повтора, поэтому после любой неопределенности (таймаут, обрыв, 5xx) состояние `unknown`,
  и из него автоповтора нет: решает человек (`store.resolve`); сверка по channel_post только подсказка;
- автоповтор допустим лишь когда пост точно не принят: ответ 429 или соединение не установлено, до 3 раз;
- токен бота живет только в окружении сервера (secrets.env, 0600), не пишется ни в базу, ни в журнал, ни в ошибки.

Модуль сам ничего не вызывает по расписанию: его вызывает публикатор этапа 3 (#95) после согласования клиента.
Хранилище состояний здесь интерфейс `PublicationStore` и проверочная реализация в памяти; таблица publication
в PostgreSQL появится в миграции #95 после копии базы (#18), поэтому миграций в этом коде нет.
"""

import hashlib
import hmac
import http.client
import json
import logging
import os
import re
import socket
import ssl
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass, replace
from typing import Callable, Optional, Protocol
from urllib.parse import urlsplit

API_HOST = "api.telegram.org"
TEXT_LIMIT = 4096  # sendMessage: text 1-4096 символов после разбора разметки (core.telegram.org/bots/api, sendMessage)
CAPTION_LIMIT = 1024  # подпись к медиа; адаптер шлет только текст, предел держим как свой потолок короткого поста
POST_LIMIT = CAPTION_LIMIT  # короткий пост: заголовок, 1-2 фразы и ссылка; полный текст статьи в Telegram не уходит
URL_LIMIT = 400
MAX_ATTEMPTS = 3  # автоповторов до приема: не более 3, затем failed (ARCHITECTURE.md, правило 4)
STALE_SECONDS = 600  # publishing без heartbeat дольше 10 минут -> unknown
RETRY_PAUSE = 30
RETRY_CAP = 3600
CONNECT_TIMEOUT = 10.0
READ_TIMEOUT = 30.0  # один шаг (прием ответа, TLS); DNS системным резолвером этим не ограничен
TOTAL_TIMEOUT = 60.0  # весь вызов после соединения: ответ, пришедший по байту, не продлевает ожидание (< 2 минут)

PENDING, PUBLISHING, PUBLISHED, FAILED, UNKNOWN = "pending", "publishing", "published", "failed", "unknown"

TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")
_TOKEN_IN_TEXT = re.compile(r"\d{5,}:[A-Za-z0-9_-]{20,}")
_CHAT_USERNAME = re.compile(r"^@[A-Za-z][A-Za-z0-9_]{4,31}$")
_CHAT_NUMERIC = re.compile(r"^-?\d{1,20}$")

log = logging.getLogger("echo.telegram")


# ---------- токен не попадает в тексты и журналы (сеть на http.client: адрес с токеном нигде не пишется) ----------


def redact(text, token: Optional[str] = None) -> str:
    """Убрать токен бота (точный и похожий на токен) из любой строки."""
    text = str(text)
    if token:
        text = text.replace(token, "[токен]")
    return _TOKEN_IN_TEXT.sub("[токен]", text)


class TelegramError(RuntimeError):
    """Ошибка адаптера. Текст без токена и без содержимого постов."""


class TelegramDisabled(TelegramError):
    """Токен бота не настроен: отправка выключена."""


class PostError(TelegramError):
    """Пост нельзя собрать (пустой заголовок, неверная ссылка, не влезает): в Telegram ничего не уходит."""


@dataclass(frozen=True)
class TelegramConfig:
    token: str
    alert_chat_id: Optional[str] = None  # чат владельца для оповещений при unknown и failed

    def __repr__(self) -> str:  # токен не должен попасть в журнал через repr
        return "TelegramConfig(token=[токен], alert_chat_id=%r)" % (self.alert_chat_id,)

    @classmethod
    def from_env(cls) -> "TelegramConfig":
        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        if not token:
            raise TelegramDisabled("Telegram не настроен: нет TELEGRAM_BOT_TOKEN")
        if not TOKEN_RE.fullmatch(token):
            raise TelegramDisabled("TELEGRAM_BOT_TOKEN: неверный формат")
        alert = os.getenv("TELEGRAM_ALERT_CHAT_ID", "").strip() or None
        if alert is not None:
            alert = normalize_chat_id(alert)
        return cls(token, alert)


def normalize_chat_id(value) -> str:
    """Идентификатор канала: число (-100...) или @имя. Всё остальное отклоняется до отправки."""
    text = str(value).strip()
    if _CHAT_NUMERIC.fullmatch(text) or _CHAT_USERNAME.fullmatch(text):
        return text
    raise TelegramError("Неверный идентификатор канала: нужно число вида -100... или @имя")


# ---------- ключ повтора и текст поста ----------


def idempotency_token(key: str, secret: str) -> str:
    """Непрозрачный токен из ключа `echo-<client_id>-<article_id>-<канал>`, стабилен между попытками.

    HMAC с секретом сервера (токеном бота): читатель канала не может перебором восстановить client_id и article_id.
    После смены токена бота сверка старых постов токен не найдет: `unknown` решает человек, как и без сверки.
    """
    if not isinstance(key, str) or not key or not secret:
        raise PostError("Нужны ключ повтора и секрет")
    return hmac.new(secret.encode("utf-8"), ("echo-tg:" + key).encode("utf-8"), hashlib.sha256).hexdigest()[:16]


def tg_len(text: str) -> int:
    """Длина в UTF-16: так Telegram считает символы; берем ее, чтобы не оказаться над пределом."""
    return len(text.encode("utf-16-le")) // 2


def _clean(text: str, one_line: bool) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(c for c in text if c == "\n" or unicodedata.category(c) != "Cc")
    if one_line:
        return " ".join(text.split())
    return "\n".join(line.rstrip() for line in text.strip().split("\n"))


def _truncate(text: str, limit: int) -> str:
    """Обрезать по границе слова до limit (UTF-16) с многоточием; пары символов не рвутся."""
    if tg_len(text) <= limit:
        return text
    if limit < 2:
        return ""
    out = ""
    for ch in text:
        if tg_len(out + ch) > limit - 1:
            break
        out += ch
    cut = out.rsplit(" ", 1)[0] if " " in out and len(out) > 20 else out
    return cut.rstrip(" ,.;:-") + "…"


def _valid_url(url) -> str:
    if not isinstance(url, str) or not url or len(url) > URL_LIMIT or re.search(r"[\s\x00-\x1f\x7f]", url):
        raise PostError("Неверная ссылка на статью")
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        raise PostError("Неверная ссылка на статью") from None
    if parts.scheme != "https" or not host or "@" in parts.netloc or "#" in url:
        raise PostError("Ссылка на статью: нужен https-адрес без логина и без #")
    return url


@dataclass(frozen=True)
class Post:
    """Вариант для Telegram: заголовок, краткое содержание и ссылка на полную статью (для людей и роботов одинаково)."""

    title: str
    summary: str
    url: str


def build_text(post: Post, key: str, secret: str) -> str:
    """Короткий пост: заголовок, краткое содержание, ссылка с токеном повтора. Ссылка и токен никогда не обрезаются.

    Длинный текст = короткий пост со ссылкой: summary обрезается, потом заголовок; текст статьи не отправляется.
    """
    title = _clean(post.title or "", one_line=True)
    summary = _clean(post.summary or "", one_line=False)
    if not title:
        raise PostError("Пустой заголовок")
    link = _valid_url(post.url) + "#t=" + idempotency_token(key, secret)
    budget = POST_LIMIT - tg_len(link) - 2  # пустая строка перед ссылкой
    if budget < 20:
        raise PostError("Ссылка слишком длинная для короткого поста")
    title = _truncate(title, budget)
    rest = budget - tg_len(title) - 2
    summary = _truncate(summary, rest) if summary and rest >= 20 else ""
    text = "\n\n".join(part for part in (title, summary, link) if part)
    if not 1 <= tg_len(text) <= min(POST_LIMIT, TEXT_LIMIT):  # страховка: предел проверен на готовом тексте
        raise PostError("Пост не влезает в предел длины")
    return text


# ---------- вызов Bot API: исход по правилам повтора ----------

OK, RETRY, REJECTED, UNKNOWN_REPLY = "ok", "retry", "rejected", "unknown"


@dataclass(frozen=True)
class Reply:
    kind: str  # ok: принято; retry: точно не принято (429 или соединение не установлено); rejected: явный отказ 4xx;
    #            unknown_reply: пост мог выйти
    result: object = None
    code: Optional[int] = None
    reason: str = ""
    retry_after: Optional[int] = None
    sent: bool = True  # ушел ли запрос с нашего сервера; False только если соединение не установлено


class NotSent(Exception):
    """Соединение с Telegram не установлено: запрос точно не ушел (можно повторять по правилу 4)."""


Transport = Callable[[str, bytes], "tuple[int, bytes]"]  # (путь с токеном, тело JSON) -> (HTTP-статус, тело ответа)


def make_transport(host: str = API_HOST, port: int = 443, tls: bool = True) -> Transport:
    """http.client без перенаправлений. Сбой до отправки (соединение) это NotSent, сбой после отправки неясен."""

    def post(path: str, body: bytes) -> "tuple[int, bytes]":
        if tls:
            conn = http.client.HTTPSConnection(
                host, port, timeout=CONNECT_TIMEOUT, context=ssl.create_default_context()
            )
        else:  # только для тестов с локальным сервером
            conn = http.client.HTTPConnection(host, port, timeout=CONNECT_TIMEOUT)
        try:
            try:
                conn.connect()
            except (OSError, ssl.SSLError) as e:  # отказ, DNS, таймаут и сбой TLS до отправки
                raise NotSent(type(e).__name__) from None
            sock = conn.sock
            sock.settimeout(READ_TIMEOUT)  # каждый шаг: отправка, заголовки, кусок тела
            expired = threading.Event()

            def abort() -> None:  # общий срок: обрыв соединения будит зависшее чтение (ответ по байту его не продлит)
                expired.set()
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            timer = threading.Timer(TOTAL_TIMEOUT, abort)
            timer.daemon = True
            timer.start()
            try:
                conn.request("POST", path, body=body, headers={"Content-Type": "application/json"})
                resp = conn.getresponse()
                data = resp.read(1_000_000)  # ответ Telegram невелик
            finally:
                timer.cancel()
            if expired.is_set():
                raise TimeoutError("общий срок вызова истек")
            return resp.status, data
        finally:
            conn.close()

    return post


class TelegramApi:
    def __init__(self, config: TelegramConfig, transport: Optional[Transport] = None):
        self._config = config
        self._transport = transport or make_transport()

    @property
    def secret(self) -> str:
        """Секрет для HMAC токена повтора. Только внутри модуля: в журналы и тексты не идет."""
        return self._config.token

    def call(self, method: str, payload: dict) -> Reply:
        token = self._config.token
        try:
            status, raw = self._transport("/bot%s/%s" % (token, method), json.dumps(payload).encode("utf-8"))
        except NotSent as e:
            return Reply(RETRY, reason="нет соединения: %s" % e, sent=False)
        except Exception as e:  # noqa: BLE001 - таймаут чтения, обрыв, любая неожиданность: пост мог выйти
            return Reply(UNKNOWN_REPLY, reason="сбой после отправки: %s" % type(e).__name__)
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        if not isinstance(body, dict) or not isinstance(body.get("ok"), bool):
            return Reply(UNKNOWN_REPLY, code=status, reason="ответ не от Telegram, HTTP %d" % status)
        description = redact(body.get("description", ""), token)[:200]
        if body["ok"] is True and status == 200:
            return Reply(OK, result=body.get("result"))
        if body["ok"] is False and status == 429:
            params = body.get("parameters")
            after = params.get("retry_after") if isinstance(params, dict) else None
            after = after if isinstance(after, int) and not isinstance(after, bool) and after > 0 else RETRY_PAUSE
            return Reply(RETRY, code=429, reason="лимит Telegram: %s" % description, retry_after=min(after, RETRY_CAP))
        if body["ok"] is False and 400 <= status < 500:
            return Reply(REJECTED, code=status, reason="Telegram отказал (%d): %s" % (status, description))
        return Reply(UNKNOWN_REPLY, code=status, reason="неясный ответ, HTTP %d" % status)

    def send_message(self, chat_id: str, text: str) -> Reply:
        return self.call("sendMessage", {"chat_id": chat_id, "text": text})

    def get_channel_posts(self) -> Reply:
        """Чтение без offset: обновления не подтверждаются и остаются на сервере Telegram (до 24 часов)."""
        return self.call("getUpdates", {"allowed_updates": ["channel_post"], "limit": 100, "timeout": 0})


# ---------- состояния публикации ----------


@dataclass(frozen=True)
class Publication:
    key: str
    status: str = PENDING
    attempts: int = 0
    attempt_id: Optional[str] = None
    heartbeat: Optional[float] = None
    next_attempt_at: Optional[float] = None
    external_id: Optional[str] = None
    reason: Optional[str] = None
    decided_by: Optional[str] = None


class PublicationStore(Protocol):
    """Что адаптеру нужно от таблицы publication. Переходы условные (UPDATE ... WHERE status=...), ARCHITECTURE.md."""

    def add(self, key: str) -> Publication: ...
    def get(self, key: str) -> Optional[Publication]: ...
    def claim(self, key: str, now: float) -> Optional[Publication]: ...  # pending -> publishing, один победитель
    def finish(self, key: str, attempt_id: str, status: str, now: float, **fields) -> bool: ...
    def expire_stale(self, now: float, max_age: float = STALE_SECONDS) -> list: ...
    def resolve(
        self, key: str, decision: str, decided_by: str, now: float, external_id: Optional[str] = None
    ) -> bool: ...
    def retry_failed(self, key: str, decided_by: str) -> bool: ...

    # Контракт для SQL-хранилища (#95): resolve(PENDING) и retry_failed обнуляют attempts; resolve допустим только
    # из unknown (условный UPDATE ... WHERE status='unknown'), retry_failed только из failed; оба пишут audit_log.


class InMemoryStore:
    """Реализация для тестов и ручной проверки; SQL-версию пишет #95 с теми же условными переходами."""

    def __init__(self):
        self._lock = threading.Lock()
        self._rows: dict = {}

    def add(self, key: str) -> Publication:
        with self._lock:
            return self._rows.setdefault(key, Publication(key))  # повторный импорт не создает вторую строку

    def get(self, key: str) -> Optional[Publication]:
        with self._lock:
            return self._rows.get(key)

    def claim(self, key: str, now: float) -> Optional[Publication]:
        with self._lock:
            row = self._rows.get(key)
            if row is None or row.status != PENDING or (row.next_attempt_at and now < row.next_attempt_at):
                return None
            row = replace(row, status=PUBLISHING, attempt_id=uuid.uuid4().hex, heartbeat=now, reason=None)
            self._rows[key] = row
            return row

    def finish(self, key: str, attempt_id: str, status: str, now: float, **fields) -> bool:
        if status not in (PUBLISHED, PENDING, FAILED, UNKNOWN):
            raise ValueError(status)
        with self._lock:
            row = self._rows.get(key)
            if row is None or row.status != PUBLISHING or row.attempt_id != attempt_id:
                return False  # результат чужой или устаревшей попытки не записывается
            attempts = row.attempts + (1 if status == PENDING else 0)
            self._rows[key] = replace(row, status=status, attempts=attempts, heartbeat=now, **fields)
            return True

    def expire_stale(self, now: float, max_age: float = STALE_SECONDS) -> list:
        moved = []
        with self._lock:
            for key, row in list(self._rows.items()):
                if row.status == PUBLISHING and row.heartbeat is not None and now - row.heartbeat > max_age:
                    self._rows[key] = replace(row, status=UNKNOWN, reason="процесс прервался во время вызова Telegram")
                    moved.append(key)
        return moved

    def resolve(self, key: str, decision: str, decided_by: str, now: float, external_id: Optional[str] = None) -> bool:
        if decision not in (PUBLISHED, PENDING, FAILED) or not (decided_by or "").strip():
            raise ValueError("нужны решение published|pending|failed и кто решил")
        with self._lock:
            row = self._rows.get(key)
            if row is None or row.status != UNKNOWN:
                return False
            self._rows[key] = replace(
                row,
                status=decision,
                decided_by=decided_by,
                external_id=external_id or row.external_id,
                attempts=0 if decision == PENDING else row.attempts,  # ручной повтор получает полный запас попыток
                next_attempt_at=None,
                reason="решение человека",
            )
            return True

    def retry_failed(self, key: str, decided_by: str) -> bool:
        if not (decided_by or "").strip():
            raise ValueError("нужно указать, кто повторяет")
        with self._lock:
            row = self._rows.get(key)
            if row is None or row.status != FAILED:
                return False
            self._rows[key] = replace(row, status=PENDING, attempts=0, next_attempt_at=None, decided_by=decided_by)
            return True


@dataclass(frozen=True)
class PublishResult:
    status: str  # состояние после вызова; при skipped это текущее состояние строки
    sent: bool  # уходил ли запрос в Telegram
    skipped: bool = False
    message_id: Optional[int] = None
    reason: Optional[str] = None


@dataclass(frozen=True)
class Reconciliation:
    """Подсказка человеку. found: пост с токеном есть в канале. no_data: не знаем (это НЕ значит, что поста нет)."""

    state: str  # found | no_data
    message_ids: tuple = ()
    note: str = ""


class TelegramPublisher:
    def __init__(
        self,
        api: TelegramApi,
        store: PublicationStore,
        chat_id,
        notify: Optional[Callable[[str], None]] = None,
        clock: Callable[[], float] = time.time,
    ):
        self._api, self._store, self._clock, self._notify = api, store, clock, notify
        self._chat_id = normalize_chat_id(chat_id)

    def publish(self, key: str, post: Post) -> PublishResult:
        """Одна попытка публикации. Вызывать только для статьи, согласованной клиентом (#95)."""
        self._store.add(key)
        try:
            text = build_text(post, key, self._api.secret)
        except PostError as e:
            attempt = self._store.claim(key, self._clock())
            if attempt is None:
                return self._skipped(key)
            reason = "пост не собран: %s" % e
            return self._record(key, attempt, Reply(REJECTED, reason=reason), sent=False)
        attempt = self._store.claim(key, self._clock())
        if attempt is None:  # не pending, или еще рано после 429, или другой публикатор уже взял
            return self._skipped(key)
        try:
            reply = self._api.send_message(self._chat_id, text)
        except Exception as e:  # noqa: BLE001 - адаптер не должен падать после того, как запрос мог уйти
            reply = Reply(UNKNOWN_REPLY, reason="сбой после отправки: %s" % type(e).__name__)
        return self._record(key, attempt, reply, sent=True)

    def _skipped(self, key: str) -> PublishResult:
        row = self._store.get(key)
        return PublishResult(
            row.status if row else PENDING, sent=False, skipped=True, reason=row.reason if row else None
        )

    def _record(self, key: str, attempt: Publication, reply: Reply, sent: bool) -> PublishResult:
        now = self._clock()
        message_id = None
        sent = sent and reply.sent
        if reply.kind == OK:
            message_id = reply.result.get("message_id") if isinstance(reply.result, dict) else None
            if not isinstance(message_id, int) or isinstance(message_id, bool):
                message_id = None
                reply = Reply(UNKNOWN_REPLY, reason="ответ ok без message_id")
        if reply.kind == OK:
            status, fields, reason = PUBLISHED, {"external_id": str(message_id), "reason": None}, None
        elif reply.kind == RETRY and attempt.attempts + 1 < MAX_ATTEMPTS:
            wait = reply.retry_after or RETRY_PAUSE * (attempt.attempts + 1)
            status, fields, reason = PENDING, {"reason": reply.reason, "next_attempt_at": now + wait}, reply.reason
        elif reply.kind in (RETRY, REJECTED):  # явный отказ, непригодный пост или третий отказ до приема
            reason = reply.reason
            if reply.kind == RETRY:
                reason = "после %d отказов до приема: %s" % (MAX_ATTEMPTS, reply.reason)
            status, fields = FAILED, {"reason": reason}
        else:  # неопределенность: автоповтора нет, решает человек
            status, reason = UNKNOWN, reply.reason
            fields = {"reason": reply.reason}
        if not self._store.finish(key, attempt.attempt_id, status, now, **fields):
            # строку успели перевести (например в unknown по таймауту), результат этой попытки не записан
            row = self._store.get(key)
            note = "результат вызова не записан (строка в состоянии %s); итог вызова: %s%s" % (
                row.status if row else "нет данных",
                status,
                ", message_id %s" % message_id if message_id else "",
            )
            log.warning("telegram: итог не записан key=%s message_id=%s", key, message_id)
            self._alert(UNKNOWN, key, note)
            return PublishResult(row.status if row else UNKNOWN, sent=sent, message_id=message_id, reason=note)
        if status in (FAILED, UNKNOWN):
            self._alert(status, key, reason)
        return PublishResult(status, sent=sent, message_id=message_id, reason=reason)

    def recover_stale(self) -> list:
        """При старте публикатора: publishing без heartbeat дольше 10 минут -> unknown (вызова повторять нельзя)."""
        moved = self._store.expire_stale(self._clock())
        for key in moved:
            self._alert(UNKNOWN, key, "процесс прервался во время вызова Telegram")
        return moved

    def reconcile(self, key: str) -> Reconciliation:
        """Подсказка для `unknown`: ищет в обновлениях канала пост с токеном повтора. Состояние НЕ меняет."""
        token = idempotency_token(key, self._api.secret)
        reply = self._api.get_channel_posts()
        if reply.kind != OK or not isinstance(reply.result, list):
            return Reconciliation("no_data", note="обновления недоступны: %s" % (reply.reason or "ответ неясен"))
        found = tuple(m for m in (_match_post(u, self._chat_id, token) for u in reply.result) if m is not None)
        if found:
            note = "пост с токеном есть в канале"
            if len(found) > 1:
                note = "ВНИМАНИЕ: %d постов с одним токеном, возможен дубль" % len(found)
            return Reconciliation("found", found, note)
        note = "в обновлениях за последние 24 часа поста нет; это не доказывает, что его нет в канале"
        if len(reply.result) >= 100:
            note = (
                "окно из 100 обновлений заполнено, свежие посты могли не поместиться: отсутствие поста ничего не значит"
            )
        return Reconciliation("no_data", note=note)

    def _alert(self, status: str, key: str, reason: Optional[str]) -> None:
        log.warning("telegram %s key=%s", status, key)
        if self._notify is None:
            return
        try:
            self._notify(
                "Echo AI, Telegram: публикация %s в состоянии %s. Причина: %s. Нужно решение человека."
                % (key, status, redact(reason or "нет данных"))
            )
        except Exception:  # noqa: BLE001 - сбой оповещения не меняет состояние публикации
            log.warning("telegram: оповещение не отправлено key=%s", key)


def _match_post(update, chat_id: str, token: str) -> Optional[int]:
    post = update.get("channel_post") if isinstance(update, dict) else None
    if not isinstance(post, dict) or not isinstance(post.get("chat"), dict):
        return None
    chat = post["chat"]
    if chat_id.startswith("@"):
        if str(chat.get("username", "")).lower() != chat_id[1:].lower():
            return None
    elif chat.get("id") != int(chat_id):
        return None
    haystack = [str(post.get("text", ""))]
    haystack += [str(e.get("url", "")) for e in post.get("entities", []) if isinstance(e, dict)]
    if any(("#t=" + token) in h for h in haystack):
        message_id = post.get("message_id")
        return message_id if isinstance(message_id, int) else None
    return None


def alert_sender(api: TelegramApi, chat_id: str) -> Callable[[str], None]:
    """Оповещение владельцу тем же ботом. Ошибка отправки не скрывается от вызывающего, он ее перехватывает."""
    chat_id = normalize_chat_id(chat_id)

    def send(text: str) -> None:
        reply = api.send_message(chat_id, text[:TEXT_LIMIT])
        if reply.kind != OK:
            raise TelegramError("оповещение не отправлено: %s" % reply.reason)

    return send
