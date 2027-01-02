"""Вызовы Bot API и правила поста в Telegram-канале клиента (Issue #109, Refs #17, #95, #106; docs/TELEGRAM.md).

Общий бот Echo AI администратор канала клиента (tg_channel.py). В канал уходит ровно тот вариант, который согласовал
клиент (docs/CONTENT-QUALITY.md, раздел 14): текст собирает публикатор (publishing/publisher.py), здесь он не меняется и
не обрезается, только проверяются пределы 14.1 и токен повтора. Отправляет прослойка `TelegramChannel`
(publishing/channels.py), состояния и попытки ведет публикатор в таблице publication. Исход вызова (`Reply.kind`) по
правилам docs/ARCHITECTURE.md, «Публикация без дублей»:
- у Bot API нет ключа повтора и поиска постов по каналу (решение 810), поэтому после любой неопределенности (таймаут,
  обрыв, 5xx) пост мог выйти: UNKNOWN_REPLY, автоповтора нет, решает человек;
- повторять можно, лишь когда пост точно не принят: ответ 429 или соединение не установлено (RETRY);
- токен общего бота лежит зашифрованным в platform_secret (notify/bot.py), канал клиента в `tg_channel`; не в
  окружении и не в файлах; ни в журнал, ни в ошибки токен не пишется (redact).
"""

import html
import http.client
import json
import re
import socket
import ssl
import threading
import unicodedata
import uuid
from dataclasses import dataclass
from typing import Callable, Optional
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
RETRY_PAUSE = 30
RETRY_CAP = 3600
CONNECT_TIMEOUT = 10.0
READ_TIMEOUT = 30.0  # один шаг (прием ответа, TLS); DNS системным резолвером этим не ограничен
TOTAL_TIMEOUT = 60.0  # весь вызов после соединения: ответ, пришедший по байту, не продлевает ожидание (< 2 минут)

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


# ---------- токен не попадает в тексты и журналы (сеть на http.client: адрес с токеном нигде не пишется) ----------


def redact(text, token: Optional[str] = None) -> str:
    """Убрать токен бота (точный и похожий на токен) из любой строки."""
    text = str(text)
    if token:
        text = text.replace(token, "[токен]")
    return _TOKEN_IN_TEXT.sub("[токен]", text)


class TelegramError(RuntimeError):
    """Ошибка адаптера. Текст без токена и без содержимого постов."""


class PostError(TelegramError):
    """Пост нельзя собрать (пустой заголовок, неверная ссылка, не влезает): в Telegram ничего не уходит."""


@dataclass(frozen=True)
class TelegramConfig:
    token: str

    def __repr__(self) -> str:  # токен не должен попасть в журнал через repr
        return "TelegramConfig(token=[токен])"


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
