"""Адаптер Threads: пост о статье в профиле клиента (Issue #1133, docs/THREADS.md).

Публикация у Meta идет в два шага: создать заготовку (`POST /{профиль}/threads`) и выпустить ее (`threads_publish`).
Заготовку никто не видит, поэтому любой сбой до второго шага значит «не ушло», и повтор безопасен. Неизвестен исход только
у самого выпуска: его сверяет человек, автоповтора нет.
Ссылка в конце текста уходит карточкой (`link_attachment`): предел 500 знаков целиком остается тексту.
"""
import re
import threading
import time
from urllib.parse import urlsplit

import httpx

from . import marker
from .announce import text_size
from .base import NotSent, NotSentFree, Outgoing, Published, PublishError, ReconcileError, Rejected, Unknown
from .vk_channel import plain_text

HOST = "https://graph.threads.net"
API_ROOT = HOST + "/v1.0/"
MAX_TEXT = 500  # предел площадки
CALL_DEADLINE = 100.0  # весь вызов: контракт ChannelAdapter дает не больше 2 минут
PUBLISH_RESERVE = 35.0  # столько оставляем на выпуск и адрес поста: позже этого срока выпуск не начинаем
POLL = (1, 2, 3, 5, 5, 10, 10, 10)  # паузы между проверками заготовки; текст обычно готов сразу
# отказ по доступу, а не по тексту: подключение ждет владельца, анонс остается в очереди
ACCESS = {190: "token_invalid", 102: "token_invalid", 10: "no_publish_right", 200: "no_publish_right"}
LIMITED = frozenset((4, 17, 32, 613))  # частота запросов и суточный предел постов профиля
UID = re.compile(r"[0-9]{1,32}")
_MENTION = re.compile(r"(?<![\w.])@[A-Za-z0-9_]")  # @имя Threads превращает в упоминание чужого профиля
_KEY = re.compile(r"echo-[0-9a-f-]{1,80}-threads")
_POST_PATH = re.compile(r"/@[A-Za-z0-9._]{1,64}/post/[A-Za-z0-9_-]{1,64}/?")
_POST_HOSTS = ("www.threads.net", "threads.net", "www.threads.com", "threads.com")


def split_link(text: str, link: str) -> tuple[str, str]:
    """(текст, ссылка для карточки). Ссылка не последняя в тексте: остается на месте, карточку соберет сам Threads."""
    if not text.endswith(link):
        return text, ""
    return text[:-len(link)].rstrip().removesuffix(":").rstrip(), link


class ThreadsChannel:
    """Одна попытка на вызов. on_access_problem(причина): отказ по доступу, подключение ждет владельца.
    allowed(): действует ли разрешение владельца. Заготовку ждем до минуты, за это время посты могли выключить."""

    platform = "threads"
    channel = "threads"
    auto_reconcile = False
    supports_media = False

    def __init__(self, user_id: str, username: str, token: str, marker_secret: bytes, *, transport=None,
                 on_access_problem=None, allowed=None, sleep=time.sleep, clock=time.monotonic, deadline: float = CALL_DEADLINE):
        if not isinstance(user_id, str) or not UID.fullmatch(user_id):
            raise ValueError("threads: неверный id профиля")
        if not isinstance(token, str) or not token or any(c.isspace() for c in token):
            raise ValueError("threads: требуется токен")
        marker.token(marker_secret, "echo-check-threads")
        self._user, self._name, self._token, self._secret = user_id, username, token, marker_secret
        self._on_problem, self._blocked = on_access_problem, False
        self._allowed = allowed or (lambda: True)
        self._sleep, self._clock, self._deadline = sleep, clock, deadline
        self._until = 0.0
        # токен только в заголовке: адрес запроса httpx пишет в журнал
        self._client = httpx.Client(transport=transport, timeout=20, follow_redirects=False, trust_env=False,
                                    headers={"Authorization": "Bearer " + token})

    def target(self) -> str:
        return "threads:" + self._user

    def ready(self) -> str:
        # отказ по доступу в этом запуске: следующая строка получила бы тот же отказ
        return "threads_access" if self._blocked else ""

    def close(self) -> None:
        self._client.close()

    def reconcile(self, item: Outgoing, *, attempt_started_at, now):
        raise ReconcileError("threads: исход проверяет человек")

    # ---------- обращения ----------

    def _call(self, method: str, path: str, fields: dict, *, judge: bool = True) -> dict:
        """judge: отказ по доступу говорит о праве публиковать. У чтения адреса вышедшего поста это не так.
        Ответ площадки. NotSent, NotSentFree, Rejected: площадка запрос не выполнила. Unknown: исход неизвестен."""
        result: list = []

        def run():
            try:
                body = {"params": fields} if method == "GET" else {"data": fields}
                result.append(self._client.request(method, API_ROOT + path, **body))
            except BaseException as e:  # noqa: BLE001 - исход разбирает вызывающий
                result.append(e)

        # отдельный поток: ответ по байту не нарушает срок чтения httpx, а срок у вызова один на все шаги
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(max(0.0, self._until - self._clock()))
        if not result:
            raise Unknown("threads: вышел срок вызова")
        reply = result[0]
        if isinstance(reply, (httpx.ConnectError, httpx.ConnectTimeout)):
            raise NotSent("threads: нет соединения")
        if isinstance(reply, BaseException):
            raise Unknown("threads: сбой запроса")
        try:
            payload = reply.json()
        except ValueError:
            payload = None
        if reply.status_code == 200 and isinstance(payload, dict) and "error" not in payload:
            return payload
        error = payload.get("error") if isinstance(payload, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        if type(code) is int and code in ACCESS:
            if judge:
                self._report_problem(code)
            raise NotSentFree("threads: отказ в доступе (%d)" % code)
        if reply.status_code == 429 or type(code) is int and code in LIMITED:
            raise NotSent("threads: предел запросов", retry_after=3600)
        # явный отказ: код ошибки назван и сбой не временный. 1 и 2 у Meta это сбой на ее стороне
        if 400 <= reply.status_code < 500 and type(code) is int and code not in (1, 2) \
                and isinstance(error, dict) and error.get("is_transient") is not True:
            raise Rejected("threads: отказ API (%d)" % code)
        raise Unknown("threads: неожиданный ответ (%d)" % reply.status_code)

    def _report_problem(self, code: int) -> None:
        self._blocked = True
        if self._on_problem is None:
            return
        try:
            self._on_problem(ACCESS[code])
        except Exception:  # noqa: BLE001 - отметка доступа не должна подменять исход публикации
            pass

    def _draft(self, fields: dict) -> str:
        """Готовая к выпуску заготовка. Ее никто не видит: неизвестный исход здесь тоже «не ушло»."""
        try:
            draft = self._call("POST", self._user + "/threads", fields).get("id")
            if not isinstance(draft, str) or not UID.fullmatch(draft):
                raise NotSent("threads: нет номера заготовки")
            for pause in (*POLL, None):
                try:
                    status = self._call("GET", draft, {"fields": "status"}).get("status")
                except Rejected as e:  # отказ читать состояние, а не отказ посту: заготовка могла еще не появиться
                    raise NotSent(str(e)) from None
                if status == "FINISHED":
                    break
                if status in ("ERROR", "EXPIRED"):
                    raise Rejected("threads: площадка не приняла пост")
                if pause is None or self._clock() + pause > self._until - PUBLISH_RESERVE:
                    raise NotSent("threads: пост еще обрабатывается")
                self._sleep(pause)
        except Unknown as e:
            raise NotSent(str(e)) from None
        if self._clock() > self._until - PUBLISH_RESERVE:
            raise NotSent("threads: не хватило времени на выпуск")
        return draft

    def publish(self, item: Outgoing) -> Published:
        if item.channel != self.channel or not _KEY.fullmatch(item.key):
            raise Rejected("threads: неверный ключ канала")
        try:
            text = plain_text(item.body)
            link = marker.article_link(item.article_url, self.channel, marker.token(self._secret, item.key))
        except (ValueError, UnicodeError):
            raise Rejected("threads: неверная ссылка или текст") from None
        if text.count(link) != 1 \
                or len(re.findall(marker.LINK_START + re.escape(link) + marker.LINK_END, text)) != 1:
            raise Rejected("threads: неверная ссылка статьи")
        text, card = split_link(text, link)
        if not 1 <= text_size(text) <= MAX_TEXT:
            raise Rejected("threads: неверная длина")
        if _MENTION.search(text):
            raise Rejected("threads: упоминание профиля в тексте")
        fields = {"media_type": "TEXT", "text": text}
        if card:
            fields["link_attachment"] = card
        self._until = self._clock() + self._deadline
        draft = self._draft(fields)
        if not self._allowed():
            raise NotSentFree("threads: разрешение отозвано до выпуска")
        post = self._call("POST", self._user + "/threads_publish", {"creation_id": draft}).get("id")
        if not isinstance(post, str) or not UID.fullmatch(post):
            raise Unknown("threads: нет подтверждения поста")
        return Published(post, self._address(post), "publish")

    def _address(self, post: str) -> str:
        """Адрес поста. Пост уже вышел: не ответили про адрес, даем адрес профиля."""
        try:
            url = self._call("GET", post, {"fields": "permalink"}, judge=False).get("permalink")
            parts = urlsplit(url) if isinstance(url, str) else None
        except (PublishError, ValueError):
            parts = None
        if parts is not None and parts.scheme == "https" and parts.netloc in _POST_HOSTS \
                and _POST_PATH.fullmatch(parts.path):
            return "https://www.threads.com" + parts.path.rstrip("/")
        return "https://www.threads.com/@" + self._name
