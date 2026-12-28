"""Адаптер ВКонтакте: анонс на стене сообщества клиента (Refs #1131, #1129, #107; docs/VK.md).

Из текста уходят только парные `**` (как у канала Telegram), слова не меняются и не обрезаются.

Схема VKCOM 5.199: https://github.com/VKCOM/vk-api-schema/blob/master/wall/methods.json
Ключ сообщества с правом «Стена» (vk_access.py), отрицательный owner_id и from_group: запись от имени сообщества.
На живом сообществе не проверено. Сверка unknown остается за человеком: ключ сообщества стену не читает.
"""
import re
import threading
import time
import unicodedata

import httpx

from echo_api.telegram_publisher import _BIDI  # один перечень символов смены направления на все каналы

from . import marker
from .base import NotSent, NotSentFree, Outgoing, Published, ReconcileError, Rejected, Unknown

API_ROOT = "https://api.vk.com/method/"
API_URL = API_ROOT + "wall.post"
API_VERSION = "5.199"
MAX_TEXT = 1500  # предел Echo AI, docs/CONTENT-QUALITY.md, 14.1
CALL_DEADLINE = 90.0  # весь вызов: контракт ChannelAdapter дает не больше 2 минут, timeout httpx считает каждое чтение
# отказ по доступу, а не по тексту: подключение ждет владельца, анонс остается в очереди. Те же причины у vk_access
ACCESS = {5: "key_invalid", 7: "no_wall_right", 15: "no_wall_right", 27: "key_invalid", 28: "not_community_key",
          1051: "not_community_key"}
# отказ по тексту и параметрам из error списка wall.post: записи нет
REFUSED = (100, 200, 219, 220, 222, 224)
LIMIT = 214  # «запись сейчас запрещена»: чаще всего суточный предел стены, повтор через час
# упоминания ВКонтакте превращает в ссылки на чужие страницы: [club1|Имя], *id1 (Имя), @club1 (Имя), @имя
_MENTION = re.compile(r"\[[^\[\]|\n]+\|[^\]\n]*\]|[*@](?:id|club|public|event)\d|(?<![\w.])@[A-Za-z]")
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_KEY = re.compile(r"echo-(?:%s-%s|[0-9]{1,18}-[0-9]{1,18})-vk" % (_UUID, _UUID))


def plain_text(text: str) -> str:
    """Согласованный текст без служебных `**`: у wall.post нет разметки, звездочки увидел бы читатель. Длина по 14.1
    считается по результату. ValueError: непарная или пустая разметка, управляющие знаки, смена направления текста."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    for c in text:
        kind = unicodedata.category(c)
        if (c != "\n" and kind == "Cc") or kind in ("Cs", "Zl", "Zp") or c in _BIDI:
            raise ValueError("служебный символ в тексте")
    parts = text.split("**")
    if len(parts) % 2 == 0 or any(not p.strip() or "\n" in p for p in parts[1::2]):
        raise ValueError("неверная разметка")
    return "".join(parts)


class VkChannel:
    """Один вызов wall.post на попытку. on_access_problem(причина): отказ по доступу, подключение ждет владельца."""

    platform = "vk"
    channel = "vk"
    auto_reconcile = False
    supports_media = False

    def __init__(self, group_id: int, token: str, marker_secret: bytes, *, transport=None,
                 deadline: float = CALL_DEADLINE, on_access_problem=None):
        if type(group_id) is not int or not 0 < group_id < 2**63:
            raise ValueError("vk: неверный id сообщества")
        if not isinstance(token, str) or not token or any(c.isspace() for c in token):
            raise ValueError("vk: требуется ключ сообщества")
        marker.token(marker_secret, "echo-check-vk")
        self._group = group_id
        self._token = token
        self._on_problem, self._blocked = on_access_problem, False
        self._secret = marker_secret
        self._deadline = deadline
        self._client = httpx.Client(transport=transport, timeout=30, follow_redirects=False, trust_env=False)

    def target(self) -> str:
        return "vk:%d" % self._group

    def ready(self) -> str:
        # отказ по доступу в этом запуске: следующая строка получила бы тот же отказ
        return "vk_access" if self._blocked else ""

    def _report_problem(self, code: int) -> None:
        self._blocked = True
        if self._on_problem is None:
            return
        try:
            self._on_problem(ACCESS[code])
        except Exception:  # noqa: BLE001 - отметка доступа не должна подменять исход публикации
            pass

    def _send(self, data: dict, deadline: float) -> httpx.Response:
        """POST со сроком на весь вызов. Отдельный поток нужен потому, что сервер, отдающий ответ по байту, не нарушает
        срок чтения httpx; брошенный по сроку поток доживает фоном, а исход остается неизвестным."""
        result = []

        def call():
            try:
                result.append(self._client.post(API_URL, data=data))
            except BaseException as e:  # noqa: BLE001 - исход разбирает вызывающий
                result.append(e)

        worker = threading.Thread(target=call, daemon=True)
        worker.start()
        worker.join(deadline)
        if not result:
            raise Unknown("vk: вышел срок вызова")
        if isinstance(result[0], (httpx.ConnectError, httpx.ConnectTimeout)):  # соединения не было: запрос не ушел
            raise NotSent("vk: нет соединения")
        if isinstance(result[0], BaseException):  # после возможной отправки исход неизвестен
            raise Unknown("vk: сбой запроса")
        return result[0]

    @staticmethod
    def _payload(response: httpx.Response) -> dict:
        if response.status_code != 200:
            raise Unknown("vk: неожиданный HTTP-статус")
        try:
            payload = response.json()
        except ValueError:
            raise Unknown("vk: неверный ответ") from None
        if not isinstance(payload, dict):
            raise Unknown("vk: неверный ответ")
        return payload

    def publish(self, item: Outgoing) -> Published:
        if item.channel != self.channel or not _KEY.fullmatch(item.key):
            raise Rejected("vk: неверный ключ канала")
        try:
            text = plain_text(item.body)
            length = len(text.encode("utf-16-le")) // 2
            link = marker.article_link(item.article_url, self.channel, marker.token(self._secret, item.key))
        except (ValueError, UnicodeError):
            raise Rejected("vk: неверная ссылка или текст") from None
        if not 1 <= length <= MAX_TEXT or text.count(link) != 1 \
                or len(re.findall(marker.LINK_START + re.escape(link) + marker.LINK_END, text)) != 1:
            raise Rejected("vk: неверная длина или ссылка статьи")
        if _MENTION.search(text):
            raise Rejected("vk: упоминание страницы в тексте")
        # guid стабилен между попытками и не раскрывает идентификаторы. VK описывает защиту
        # в пределах часа; после unknown автоматического повтора нет даже с тем же guid.
        data = {"access_token": self._token, "v": API_VERSION, "owner_id": str(-self._group),
                "from_group": "1", "message": text, "guid": marker.token(self._secret, item.key)}
        # карточка статьи с ее картинкой (og:image): загрузить фото ключом сообщества нельзя (docs/VK.md). ВКонтакте прямо
        # отказал: записи нет, тот же текст уходит без карточки в остаток срока, и его ответ решает исход
        started = time.monotonic()
        payload = self._payload(self._send({**data, "attachments": link}, self._deadline))
        error = payload.get("error")
        left = self._deadline - (time.monotonic() - started)
        if isinstance(error, dict) and error.get("error_code") in (*REFUSED, 7, 15) and "response" not in payload \
                and left > 1:  # срок вышел: 7 и 15 отметят подключение, хотя виновата могла быть карточка; владелец проверит ключ
            payload = self._payload(self._send(data, left))
        if "error" in payload and "response" not in payload:
            error = payload["error"]
            code = error.get("error_code") if isinstance(error, dict) else None
            # VK возвращает 6 при превышении частоты. Остальные неизвестные коды
            # могут означать сбой выполнения, поэтому требуют сверки человеком.
            if type(code) is int and code in ACCESS:
                self._report_problem(code)
                raise NotSentFree("vk: отказ в доступе (%d)" % code)
            if type(code) is int and code in REFUSED:
                raise Rejected("vk: отказ API (%d)" % code)
            if type(code) is int and code == LIMIT:
                raise NotSent("vk: стена временно не принимает записи", retry_after=3600)
            if type(code) is int and code == 6:
                raise NotSent("vk: превышена частота запросов")
            raise Unknown("vk: ошибка API")
        result = payload.get("response")
        post_id = result.get("post_id") if isinstance(result, dict) else None
        if type(post_id) is not int or post_id <= 0 or "error" in payload:
            raise Unknown("vk: нет подтверждения записи")
        address = "https://vk.com/wall-%d_%d" % (self._group, post_id)
        return Published(str(post_id), address, "publish")

    def reconcile(self, item: Outgoing, *, attempt_started_at, now):
        raise ReconcileError("vk: исход проверяет человек")

    def close(self) -> None:
        self._client.close()
