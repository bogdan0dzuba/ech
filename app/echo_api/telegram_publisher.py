"""Адаптер публикации в Telegram-канал клиента (Issue #109, Refs #17, #95, #106; спецификация docs/TELEGRAM.md).

Общий бот Echo AI администратор канала клиента (tg_channel.py). Адаптер отправляет ровно тот вариант, который согласовал
клиент (docs/CONTENT-QUALITY.md, раздел 14): текст уже собран публикатором, адаптер его не меняет и не обрезает, только
проверяет пределы 14.1 и токен повтора. Правила docs/ARCHITECTURE.md, «Публикация без дублей»:
- у Bot API нет ключа повтора, поэтому после любой неопределенности (таймаут, обрыв, 5xx) состояние `unknown`,
  и из него автоповтора нет: решает человек (`store.resolve`); автосверки нет (у Bot API нет поиска постов по
  каналу, решение 810);
- автоповтор допустим лишь когда пост точно не принят: ответ 429 или соединение не установлено, не более 3 попыток;
- токен общего бота лежит зашифрованным в platform_secret (notify/bot.py), канал клиента в `tg_channel`; не в
  окружении и не в файлах; ни в журнал, ни в ошибки токен не пишется (redact);
- условия публикации (согласование, пауза, суточный предел) проверяются публикатором внутри захвата попытки
  `pending -> publishing` (контракт в `PublicationStore`); адаптер получает уже взятую попытку.

Модуль сам ничего не вызывает по расписанию: его вызывает публикатор этапа 3 (#95).
Хранилище состояний здесь интерфейс `PublicationStore` и проверочная реализация в памяти; таблица publication
в PostgreSQL появится в миграции #95 после копии базы (#18), поэтому миграций в этом коде нет.
"""

import hashlib
import html
import http.client
import json
import logging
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
CAPTION_LIMIT = 1024  # подпись к медиа (sendPhoto)
MIN_TEXT = (
    200  # наши пределы варианта для Telegram: docs/CONTENT-QUALITY.md, раздел 14.1 (после снятия разметки, UTF-16)
)
# развернутый пост, который из канала забирает Дзен (docs/SOCIAL-POSTS.md, раздел 7). Обычный пост до 1000 знаков держат
# announce.LIMITS и check_articles. Длиннее CAPTION_LIMIT обложка уходит внутри оформленного сообщения (send_rich)
MAX_TEXT = 2900
URL_LIMIT = 400
TOKEN_LEN = 24  # знаков hex в токене повтора (решение 42, раздел 14.7)
MIN_SECRET = 32
UTM = "utm_source=tg&utm_medium=social&utm_campaign=echo"
ARTICLE_URL_MARK = "{{article_url}}"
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
_CHANNEL_NUMERIC = re.compile(r"^-100\d{6,15}$")  # числовой идентификатор канала или супергруппы
# ключ канала решения 42 (14.7)
# id клиента и статьи в базе UUID (решение 47); числовая форма оставлена для старых тестов
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
KEY_RE = re.compile(r"^echo-(%s-%s|\d{1,18}-\d{1,18})-tg$" % (_UUID, _UUID))

_BIDI = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")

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


def normalize_chat_id(value, private_ok: bool = False) -> str:
    """Идентификатор канала: `-100...` или @имя. Личные чаты и группы отклоняются (private_ok только для оповещений).

    В базе (#110) хранится числовой `-100...` из getChat: имя канала может перейти к другому владельцу.
    """
    text = str(value).strip()
    if _CHAT_USERNAME.fullmatch(text):
        return text.lower()  # имена каналов не различают регистр
    if _CHANNEL_NUMERIC.fullmatch(text) or (private_ok and _CHAT_NUMERIC.fullmatch(text)):
        return text
    raise TelegramError("Неверный идентификатор канала: нужно число вида -100... или @имя")


# ---------- ключ повтора и текст варианта ----------


def key_secret_from_env() -> bytes:
    """Секрет токена повтора: `ECHO_MARKER_SECRET` (32 байта base64url), как у маркера WordPress (решения 39, 47)."""
    from echo_api.publishing.marker import MarkerSecretMissing, marker_secret_from_env

    try:
        return marker_secret_from_env()
    except MarkerSecretMissing:
        raise TelegramDisabled("нет ECHO_MARKER_SECRET (32 байта base64url)") from None


def idempotency_token(key: str, secret) -> str:
    """Токен из ключа канала `echo-<client_id>-<article_id>-tg`: 24 знака hex от HMAC-SHA256(секрет, ключ).

    Та же функция, что у маркера WordPress и у публикатора (publishing/marker.py, решение 47): публикатор подставляет
    ссылку сам, адаптер сверяет, что в тексте ровно она. Секрет bytes (из окружения) или str (тесты, ручная проверка).
    """
    from echo_api.publishing.marker import token

    raw = secret.encode("utf-8") if isinstance(secret, str) else secret
    if not isinstance(key, str) or not key or not isinstance(raw, bytes) or len(raw) < MIN_SECRET:
        raise PostError("Нужны ключ повтора и секрет не короче %d знаков" % MIN_SECRET)
    return token(raw, key)


def tg_len(text: str) -> int:
    """Длина в UTF-16: так Telegram считает символы; берем ее, чтобы не оказаться над пределом."""
    return len(text.encode("utf-16-le")) // 2


def article_link(url: str, token: str) -> str:
    """Адрес статьи с метками для Метрики и токеном повтора (решение 42, 14.6): utm_content=<токен>."""
    if not isinstance(url, str) or not url or len(url) > URL_LIMIT or re.search(r"[\s\x00-\x1f\x7f]", url):
        raise PostError("Неверная ссылка на статью")
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        raise PostError("Неверная ссылка на статью") from None
    if parts.scheme != "https" or not host or "@" in parts.netloc or "#" in url:
        raise PostError("Ссылка на статью: нужен https-адрес без логина, меток и #")
    if not re.fullmatch(r"[0-9a-f]{%d}" % TOKEN_LEN, token):
        raise PostError("Неверный токен повтора")
    from echo_api.publishing.marker import VariantError
    from echo_api.publishing.marker import article_link as common_link

    try:  # та же сборка ссылки, что у публикатора (решение 47): адрес без ЧПУ `?p=123` получает метки через `&`
        return common_link(url, "tg", token)
    except VariantError:
        raise PostError("Ссылка на статью: нужен https-адрес без логина, меток и #") from None


def render_variant(template: str, article_url: str, key: str, secret: str) -> str:
    """Подстановка `{{article_url}}` в согласованный вариант (его делает публикатор #95 и предпросмотр кабинета).

    Детерминирована: метка заменяется один раз, остальной текст не меняется. Результат и есть текст, который уходит
    на площадку (`published_sha256`).
    """
    if not isinstance(template, str) or template.count(ARTICLE_URL_MARK) != 1:
        raise PostError("В варианте должна быть ровно одна метка %s" % ARTICLE_URL_MARK)
    return template.replace(ARTICLE_URL_MARK, article_link(article_url, idempotency_token(key, secret)))


# то же правило в scripts/check_articles.py
HIDDEN_LINK = r"\[([^\[\]\n*]{0,200}[0-9A-Za-zА-Яа-я][^\[\]\n*]{0,200})\]\(%s\)"


def _bold(text: str) -> "tuple[str, list]":
    """`**жирный**` -> entity bold. Смещения от начала этого куска текста."""
    parts = text.split("**")
    if len(parts) % 2 == 0:
        raise PostError("Непарная разметка ** в тексте")
    plain, entities = "", []
    for index, part in enumerate(parts):
        if index % 2 == 1:
            if not part.strip() or "\n" in part:
                raise PostError("Пустое или многострочное выделение ** в тексте")
            entities.append({"type": "bold", "offset": tg_len(plain), "length": tg_len(part)})
        plain += part
    return plain, entities


def prepare_text(text: str, link: Optional[str] = None) -> "tuple[str, list]":
    """Согласованный текст -> (текст для Telegram, entities). Слова не меняются и не обрезаются.

    Преобразования разметки (без parse_mode она вышла бы в канал как есть): `**жирный**` становится entity bold, `- ` в
    начале строки точкой списка, `[слова](link)` словами со ссылкой (entity text_link), если link это ссылка статьи.
    Пределы 14.1 считаются по тексту без разметки в единицах UTF-16; нарушение это PostError, а не обрезка.
    """
    if not isinstance(text, str):
        raise PostError("Нет текста варианта")
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    for c in text:
        kind = unicodedata.category(c)
        # управляющие, одиночные суррогаты, разделители строк/абзацев и символы смены направления текста
        if (c != "\n" and kind == "Cc") or kind in ("Cs", "Zl", "Zp") or c in _BIDI:
            raise PostError("В тексте управляющие символы или символы смены направления (U+%04X)" % ord(c))
    text = re.sub(r"(?m)^- (?=\S)", "• ", text)
    hidden = re.search(HIDDEN_LINK % re.escape(link), text) if link else None
    if hidden is None:
        plain, entities = _bold(text)
    else:
        label = hidden.group(1)
        plain, entities = _bold(text[:hidden.start()])  # выделение не может начаться до ссылки и кончиться после нее
        entities.append({"type": "text_link", "offset": tg_len(plain), "length": tg_len(label), "url": link})
        plain += label
        tail, more = _bold(text[hidden.end():])
        entities += [{**e, "offset": e["offset"] + tg_len(plain)} for e in more]
        plain += tail
    if not MIN_TEXT <= tg_len(plain) <= MAX_TEXT:
        raise PostError("Длина текста %d вне предела %d-%d" % (tg_len(plain), MIN_TEXT, MAX_TEXT))
    if MAX_TEXT > TEXT_LIMIT:  # страховка от неверной правки константы
        raise PostError("Предел варианта выше предела Telegram")
    return plain, entities


def article_post(text: str, link: str) -> "tuple[str, list, str]":
    """Текст поста со ссылкой статьи: (текст, entities, адрес карточки). Ссылка с токеном ровно одна: видимым адресом
    или внутри слов. Карточка сайта остается в обоих случаях (решение 1483)."""
    from echo_api.publishing.marker import LINK_END, LINK_START

    plain, entities = prepare_text(text, link)
    hidden = sum(1 for e in entities if e["type"] == "text_link")
    # видимая ссылка не вложена в чужой адрес и не продолжена текстом (правило общее с ВКонтакте и check_articles.py)
    seen = len(re.findall(LINK_START + re.escape(link) + LINK_END, plain))
    if plain.count(link) != seen or hidden + seen != 1:
        raise PostError("в тексте нет ровно одной ссылки статьи с токеном")
    if "](" + link in plain:  # разметка ссылки не разобрана: читатель увидел бы скобки
        raise PostError("ссылка в словах записана неверно")
    return plain, entities, link


def rich_post(plain: str, entities: list) -> str:
    """Готовый пост (article_post) разметкой оформленного сообщения: те же слова, абзацы, выделение и ссылка."""
    tags = {"bold": lambda e: ("<b>", "</b>"),
            "text_link": lambda e: ('<a href="%s">' % html.escape(e["url"], quote=True), "</a>")}
    raw, out, end = plain.encode("utf-16-le"), "", 0  # смещения entities в единицах UTF-16

    def cut(a: int, b: Optional[int]) -> str:
        return html.escape(raw[2 * a:None if b is None else 2 * b].decode("utf-16-le"), quote=False)

    for e in sorted(entities, key=lambda e: e["offset"]):  # выделения не вложены: их ставит prepare_text
        opening, closing = tags[e["type"]](e)
        stop = e["offset"] + e["length"]
        out += cut(end, e["offset"]) + opening + cut(e["offset"], stop) + closing
        end = stop
    out += cut(end, None)
    return "".join("<p>%s</p>" % p.strip().replace("\n", "<br>") for p in re.split(r"\n{2,}", out) if p.strip())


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
    # ответ Telegram с ok=false (бот уведомлений, решение 51): описание без токена и id чата, на который группа
    # перенесена при превращении в супергруппу (parameters.migrate_to_chat_id)
    description: str = ""
    migrate_to_chat_id: Optional[int] = None


class NotSent(Exception):
    """Соединение с Telegram не установлено: запрос точно не ушел (можно повторять по правилу 4)."""


# (путь с токеном, тело запроса[, Content-Type]) -> (HTTP-статус, тело ответа). Третий аргумент передается только при
# отправке файла (multipart), обычные вызовы двухаргументные: поддельные транспорты тестов остаются прежними.
Transport = Callable[..., "tuple[int, bytes]"]


def make_transport(host: str = API_HOST, port: int = 443, tls: bool = True) -> Transport:
    """http.client без перенаправлений. Сбой до отправки (соединение) это NotSent, сбой после отправки неясен."""

    def post(path: str, body: bytes, content_type: str = "application/json") -> "tuple[int, bytes]":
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
                conn.request("POST", path, body=body, headers={"Content-Type": content_type})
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


def _multipart(payload: dict, file: tuple) -> "tuple[bytes, str]":
    """Тело multipart/form-data: поля payload и один файл. Граница случайная; значения без CR LF в заголовках."""
    field, filename, mime, data = file
    kind_ok = re.fullmatch(r"image/[a-z0-9.+-]{1,20}|application/pdf", mime)
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", filename) or not kind_ok:
        raise PostError("Неверное имя или тип файла")
    boundary = "echo" + uuid.uuid4().hex
    parts = []
    for name, value in payload.items():
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        parts.append(('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n' % (boundary, name)).encode()
                     + text.encode("utf-8") + b"\r\n")
    parts.append(('--%s\r\nContent-Disposition: form-data; name="%s"; filename="%s"\r\nContent-Type: %s\r\n\r\n'
                  % (boundary, field, filename, mime)).encode() + data + b"\r\n")
    parts.append(("--%s--\r\n" % boundary).encode())
    return b"".join(parts), "multipart/form-data; boundary=" + boundary


class TelegramApi:
    def __init__(self, config: TelegramConfig, transport: Optional[Transport] = None):
        self._config = config
        self._transport = transport or make_transport()

    def call(self, method: str, payload: dict, file: Optional[tuple] = None) -> Reply:
        """file: (поле, имя файла, тип, байты): тогда запрос multipart, остальные поля payload строками (вложенные
        значения JSON-строкой, так хочет Bot API)."""
        token = self._config.token
        packed = _multipart(payload, file) if file is not None else None  # PostError до запроса: ничего не ушло
        try:
            if packed is None:
                status, raw = self._transport("/bot%s/%s" % (token, method), json.dumps(payload).encode("utf-8"))
            else:
                status, raw = self._transport("/bot%s/%s" % (token, method), packed[0], packed[1])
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
        params = body.get("parameters")
        migrate = params.get("migrate_to_chat_id") if isinstance(params, dict) else None
        migrate = migrate if isinstance(migrate, int) and not isinstance(migrate, bool) else None
        if body["ok"] is True and status == 200:
            return Reply(OK, result=body.get("result"))
        if body["ok"] is False and status == 429:
            after = params.get("retry_after") if isinstance(params, dict) else None
            after = after if isinstance(after, int) and not isinstance(after, bool) and after > 0 else RETRY_PAUSE
            return Reply(RETRY, code=429, reason="лимит Telegram: %s" % description, retry_after=min(after, RETRY_CAP),
                         description=description)
        if body["ok"] is False and 400 <= status < 500:
            return Reply(REJECTED, code=status, reason="Telegram отказал (%d): %s" % (status, description),
                         description=description, migrate_to_chat_id=migrate)
        return Reply(UNKNOWN_REPLY, code=status, reason="неясный ответ, HTTP %d" % status, description=description)

    def send_photo(self, chat_id: str, photo: bytes, filename: str, mime: str, caption: str,
                   entities: Optional[list] = None) -> Reply:
        """Картинка с подписью одним постом. Подпись до CAPTION_LIMIT единиц UTF-16 (после снятия разметки): длиннее
        Telegram отказывает, поэтому предел проверяется здесь, до запроса. Файл загружается байтами (Telegram не
        ходит на наш адрес и не получит чужую картинку)."""
        if tg_len(caption) > CAPTION_LIMIT:
            raise PostError("Подпись длиннее предела Telegram (%d)" % CAPTION_LIMIT)
        payload = {"chat_id": chat_id, "caption": caption}
        if entities:
            payload["caption_entities"] = entities
        return self.call("sendPhoto", payload, file=("photo", filename, mime, photo))

    def send_document(self, chat_id: str, data: bytes, filename: str, mime: str, caption: str,
                      thread: Optional[int] = None) -> Reply:
        """Файл с подписью, байтами, как и картинка. thread: тема группы."""
        if tg_len(caption) > CAPTION_LIMIT:
            raise PostError("Подпись длиннее предела Telegram (%d)" % CAPTION_LIMIT)
        payload: dict = {"chat_id": chat_id, "caption": caption}
        if thread is not None:
            payload["message_thread_id"] = thread
        return self.call("sendDocument", payload,
                         file=("document", filename, mime, data))

    def send_message(
        self, chat_id: str, text: str, entities: Optional[list] = None, preview_url: Optional[str] = None,
        thread: Optional[int] = None
    ) -> Reply:
        payload: dict = {"chat_id": chat_id, "text": text}
        if thread is not None:
            payload["message_thread_id"] = thread
        if entities:
            payload["entities"] = entities
        if preview_url:  # без этого карточка берется у первой ссылки в тексте, даже если это чужой домен
            payload["link_preview_options"] = {"url": preview_url}
        return self.call("sendMessage", payload)

    def send_rich(self, chat_id: str, rich_html: str, reply_markup: Optional[dict] = None,
                  thread: Optional[int] = None, photo: Optional[tuple] = None) -> Reply:
        """Оформленное сообщение (заголовки, таблицы, списки), Bot API 10.1. photo: (байты, имя, тип) картинки сверху,
        загружается вместе с сообщением (`rich_message.media`, Bot API 10.2)."""
        message: dict = {"html": rich_html}
        if photo is not None:
            message = {"html": '<img src="tg://photo?id=cover"/>' + rich_html,
                       "media": [{"id": "cover", "media": {"type": "photo", "media": "attach://cover"}}]}
        payload: dict = {"chat_id": chat_id, "rich_message": message}
        if thread is not None:
            payload["message_thread_id"] = thread
        if reply_markup:
            payload["reply_markup"] = reply_markup
        if photo is None:
            return self.call("sendRichMessage", payload)
        data, filename, mime = photo
        return self.call("sendRichMessage", payload, file=("cover", filename, mime, data))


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
    sent_at: Optional[float] = None  # отметка begin_send: эта попытка уже отправляла запрос (одноразовая)
    chat_id: Optional[str] = None  # канал первой попытки: другой канал в той же строке отвергается (дубль при смене)


class PublicationStore(Protocol):
    """Что нужно от таблицы publication. Переходы условные (UPDATE ... WHERE status=...), ARCHITECTURE.md.

    Строки создает импорт (#95), адаптер их не создает: строка канала, удаленная кнопкой «Не публиковать в этом
    канале», не должна появиться снова.

    Контракт `claim` для SQL-хранилища (решения 35, 42, раздел 14.6): `pending -> publishing` только если в той же
    транзакции под `pg_advisory_xact_lock(client_id)` верны все условия: `approved_sha256 = content_sha256` варианта,
    статья на сайте `published`, у клиента нет паузы, суточный предел канала (1, не выше 2) не исчерпан. Любое условие
    не выполнено: вернуть None и ничего не менять. Проверять условия отдельно от `claim` нельзя: два публикатора пройдут
    проверку предела одновременно, а пауза между проверкой и захватом не сработает. Адаптер получает уже взятую попытку.
    Запрос к странице статьи (ответ 200) делается ДО транзакции, внутри проверяется только состояние строки сайта.
    `expire_stale` (publishing без heartbeat дольше 10 минут): при `sent_at IS NULL` строка возвращается в `pending`
    (запрос не уходил), иначе в `unknown`; возвращает только строки, ушедшие в `unknown`.
    Одноразовость: `begin_send` это `UPDATE ... SET sent_at = now() WHERE status = 'publishing' AND attempt_id = :id AND
    sent_at IS NULL`; адаптер отправляет только при True. Иначе повтор задачи с той же попыткой после сбоя базы сразу
    после отправки, или ошибка в цикле публикатора, выпустили бы второй пост. `claim` сбрасывает `sent_at`.
    Канал: `claim` записывает `chat_id` при первой попытке и отказывает (None) при другом `chat_id`: иначе после
    `unknown` смена канала в кабинете дала бы пост в двух каналах. Канал строки меняет только ручной повтор `failed`
    (поста точно нет), он сбрасывает `chat_id`.
    """

    def add(self, key: str) -> Publication: ...
    def get(self, key: str) -> Optional[Publication]: ...
    def claim(self, key: str, now: float, chat_id: str) -> Optional[Publication]: ...  # pending -> publishing
    def begin_send(self, key: str, attempt_id: str, now: float) -> bool: ...  # одноразовая отметка перед вызовом
    def finish(self, key: str, attempt_id: str, status: str, now: float, **fields) -> bool: ...
    def expire_stale(self, now: float, max_age: float = STALE_SECONDS) -> list: ...
    def resolve(
        self, key: str, decision: str, decided_by: str, now: float, external_id: Optional[str] = None
    ) -> bool: ...
    def retry_failed(self, key: str, decided_by: str) -> bool: ...

    # Контракт для SQL-хранилища (#95): resolve(PENDING) и retry_failed обнуляют attempts; resolve допустим только
    # из unknown (условный UPDATE ... WHERE status='unknown'), retry_failed только из failed; оба пишут audit_log.


class InMemoryStore:
    """Реализация для тестов и ручной проверки; SQL-версию пишет #95 с теми же условными переходами.

    gate(key, rows) -> bool моделирует условия захвата (пауза, согласование, суточный предел): вызывается под тем же
    замком, что и переход pending -> publishing, как проверки под pg_advisory_xact_lock в одной транзакции.
    """

    def __init__(self, gate: Optional[Callable[[str, dict], bool]] = None):
        self._lock = threading.Lock()
        self._rows: dict = {}
        self._gate = gate

    def add(self, key: str) -> Publication:
        with self._lock:
            return self._rows.setdefault(key, Publication(key))  # повторный импорт не создает вторую строку

    def get(self, key: str) -> Optional[Publication]:
        with self._lock:
            return self._rows.get(key)

    def claim(self, key: str, now: float, chat_id: str) -> Optional[Publication]:
        with self._lock:
            row = self._rows.get(key)
            if row is None or row.status != PENDING or (row.next_attempt_at and now < row.next_attempt_at):
                return None
            if row.chat_id is not None and row.chat_id != chat_id:
                return None
            if self._gate is not None and not self._gate(key, dict(self._rows)):
                return None
            row = replace(
                row,
                status=PUBLISHING,
                attempt_id=uuid.uuid4().hex,
                heartbeat=now,
                reason=None,
                chat_id=chat_id,
                sent_at=None,
            )
            self._rows[key] = row
            return row

    def begin_send(self, key: str, attempt_id: str, now: float) -> bool:
        with self._lock:
            row = self._rows.get(key)
            if row is None or row.status != PUBLISHING or row.attempt_id != attempt_id or row.sent_at is not None:
                return False
            self._rows[key] = replace(row, sent_at=now, heartbeat=now)
            return True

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
                    if row.sent_at is None:  # begin_send не ставился: запрос точно не уходил, поста быть не может
                        self._rows[key] = replace(
                            row, status=PENDING, reason="попытка не дошла до отправки", sent_at=None
                        )
                        continue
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
            self._rows[key] = replace(
                row, status=PENDING, attempts=0, next_attempt_at=None, decided_by=decided_by, chat_id=None
            )
            return True


@dataclass(frozen=True)
class PublishResult:
    status: str  # состояние после вызова; при skipped это текущее состояние строки
    sent: bool  # уходил ли запрос в Telegram
    skipped: bool = False
    message_id: Optional[int] = None
    reason: Optional[str] = None
    text_sha256: Optional[str] = None  # sha256 текста варианта, как он передан адаптеру: для `published_sha256` (14.6)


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
        key_secret: str,
        notify: Optional[Callable[[str], None]] = None,
        clock: Callable[[], float] = time.time,
    ):
        self._api, self._store, self._clock, self._notify = api, store, clock, notify
        self._chat_id = normalize_chat_id(chat_id)
        idempotency_token("echo-0-0-tg", key_secret)  # секрет проверяется при создании, а не при первой публикации
        self._key_secret = key_secret

    def publish(self, attempt: Publication, text: str, article_url: str) -> PublishResult:
        """Отправить согласованный вариант по УЖЕ ВЗЯТОЙ публикатором попытке (status publishing, #95).

        `text` это вариант после подстановки ссылки (`render_variant` с тем же `article_url`). Адаптер его не меняет и
        не обрезает: вне пределов 14.1, без ссылки статьи с токеном повтора или с неверным ключом это `failed` без
        вызова Telegram. Попытка одноразовая: перед отправкой `begin_send` ставит отметку, без нее запрос не уходит.
        """
        if attempt.status != PUBLISHING or not attempt.attempt_id:
            raise TelegramError("Попытка не взята: нужна строка в состоянии publishing")
        key = attempt.key
        digest = None
        try:
            digest = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()
            if not isinstance(key, str) or not KEY_RE.fullmatch(key):
                raise PostError("неверный ключ канала")
            # ссылка этой статьи с токеном, ровно один раз (чужая ссылка с тем же токеном не пройдет)
            plain, entities, preview = article_post(
                text, article_link(article_url, idempotency_token(key, self._key_secret)))
            if attempt.chat_id != self._chat_id:
                raise PostError("канал попытки не совпал с каналом адаптера")
        except Exception as e:  # noqa: BLE001 - любая ошибка проверки: попытка закрывается как failed, строка не виснет
            detail = str(e) if isinstance(e, PostError) else "ошибка проверки текста (%s)" % type(e).__name__
            return self._record(
                key, attempt, Reply(REJECTED, reason="пост не принят к отправке: %s" % detail), False, digest
            )
        try:
            begun = self._store.begin_send(key, attempt.attempt_id, self._clock())
        except Exception as e:  # noqa: BLE001 - отметку не поставили, запрос не уходил: строка дойдет до unknown по таймауту
            log.warning("telegram: begin_send не выполнен key=%s %s", key, type(e).__name__)
            self._alert(
                PUBLISHING, key, "хранилище недоступно: запрос не отправлялся, попытка зависнет до проверки зависших"
            )
            return PublishResult(
                PUBLISHING,
                sent=False,
                skipped=True,
                reason="хранилище недоступно: запрос не отправлялся",
                text_sha256=digest,
            )
        if not begun:  # эта попытка уже отправляла (повтор задачи, второй вызов с той же попыткой)
            row = self._row(key)
            return PublishResult(
                row.status if row else "none",
                sent=False,
                skipped=True,
                reason="попытка уже использована",
                text_sha256=digest,
            )
        try:
            reply = self._api.send_message(self._chat_id, plain, entities, preview)
        except Exception as e:  # noqa: BLE001 - адаптер не должен падать после того, как запрос мог уйти
            reply = Reply(UNKNOWN_REPLY, reason="сбой после отправки: %s" % type(e).__name__)
        return self._record(key, attempt, reply, True, digest)

    def _row(self, key: str) -> Optional[Publication]:
        try:
            return self._store.get(key)
        except Exception:  # noqa: BLE001 - база недоступна: итог сообщаем без текущей строки
            return None

    def claim_and_send(self, key: str, text: str, article_url: str) -> PublishResult:
        """Захват без условий 35/14.6 и отправка: только для тестов (публикатор #95 берет сам)."""
        attempt = self._store.claim(key, self._clock(), self._chat_id)
        if attempt is None:
            row = self._row(key)
            reason = row.reason if row else None
            if row is not None and row.chat_id is not None and row.chat_id != self._chat_id:
                reason = "канал строки другой: после неясного исхода смену канала решает человек (docs/TELEGRAM.md)"
                self._alert(row.status, key, reason)
            return PublishResult(row.status if row else "none", sent=False, skipped=True, reason=reason)
        return self.publish(attempt, text, article_url)

    def _record(
        self, key: str, attempt: Publication, reply: Reply, sent: bool, digest: Optional[str] = None
    ) -> PublishResult:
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
        try:
            written = self._store.finish(key, attempt.attempt_id, status, now, **fields)
        except Exception as e:  # noqa: BLE001 - сбой базы после отправки: пост мог выйти, повтор запрещен begin_send
            note = (
                "итог вызова не записан (сбой хранилища, %s); итог: %s%s; строку переведет в unknown проверка зависших"
                % (
                    type(e).__name__,
                    status,
                    ", message_id %s" % message_id if message_id else "",
                )
            )
            log.warning("telegram: итог не записан key=%s message_id=%s", key, message_id)
            self._alert(UNKNOWN, key, note)
            return PublishResult(UNKNOWN, sent=sent, message_id=message_id, reason=note, text_sha256=digest)
        if not written:
            # строку успели перевести (например в unknown по таймауту), результат этой попытки не записан
            row = self._row(key)
            note = "результат вызова не записан (строка в состоянии %s); итог вызова: %s%s" % (
                row.status if row else "нет данных",
                status,
                ", message_id %s" % message_id if message_id else "",
            )
            log.warning("telegram: итог не записан key=%s message_id=%s", key, message_id)
            self._alert(UNKNOWN, key, note)
            return PublishResult(
                row.status if row else UNKNOWN, sent=sent, message_id=message_id, reason=note, text_sha256=digest
            )
        if status in (FAILED, UNKNOWN):
            self._alert(status, key, reason)
        return PublishResult(status, sent=sent, message_id=message_id, reason=reason, text_sha256=digest)

    def recover_stale(self) -> list:
        """При старте публикатора: publishing без heartbeat дольше 10 минут -> unknown (вызова повторять нельзя)."""
        moved = self._store.expire_stale(self._clock())
        for key in moved:
            self._alert(UNKNOWN, key, "процесс прервался во время вызова Telegram")
        return moved

    def reconcile(self, key: str) -> Reconciliation:
        """Сверки нет: у Bot API нет поиска постов по каналу, а getUpdates у бота с webhook не работает.
        Запросов к Telegram не делает. Всегда «нет данных»: `unknown` решает человек
        (docs/TELEGRAM.md, «Сверка»)."""
        return Reconciliation(
            "no_data",
            note="автосверки нет; откройте канал и найдите пост по тексту, "
            "решение за человеком",
        )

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


def alert_sender(api: TelegramApi, chat_id: str) -> Callable[[str], None]:
    """Оповещение владельцу тем же ботом. Ошибка отправки не скрывается от вызывающего, он ее перехватывает."""
    chat_id = normalize_chat_id(chat_id, private_ok=True)

    def send(text: str) -> None:
        while tg_len(text) > TEXT_LIMIT:  # предел в единицах UTF-16, не в символах Python
            text = text[: max(1, len(text) - max(1, (tg_len(text) - TEXT_LIMIT) // 2 + 1))]
        reply = api.send_message(chat_id, text)
        if reply.kind != OK:
            raise TelegramError("оповещение не отправлено: %s" % reply.reason)

    return send
