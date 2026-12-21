"""Изолированный адаптер ВКонтакте для согласованного анонса (Refs #1129, #107).

Схема VKCOM 5.199: https://github.com/VKCOM/vk-api-schema/blob/master/wall/methods.json
wall.post указывает user token, отрицательный owner_id для сообщества и from_group.
Право wall для пользовательского ключа может требовать выдачи через поддержку VK.
Наличие права у конкретного приложения и публикация на живом сообществе не проверены.
До проверки канал не подключается к LiveSource. Сверка unknown остается за человеком.
"""
import re

import httpx

from . import marker
from .base import Outgoing, Published, ReconcileError, Rejected, Unknown

API_URL = "https://api.vk.com/method/wall.post"
API_VERSION = "5.199"
MAX_TEXT = 1500  # предел Echo AI, docs/CONTENT-QUALITY.md, 14.1
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_KEY = re.compile(r"echo-(?:%s-%s|[0-9]{1,18}-[0-9]{1,18})-vk" % (_UUID, _UUID))
_BEFORE = r"(?<![0-9A-Za-z/._~%?&=:;,+!*@$#-])"
_AFTER = r"(?![0-9A-Za-z])"


class VkChannel:
    """Один вызов wall.post на попытку. Клиент и доступ передает будущая сборка канала."""

    platform = "vk"
    channel = "vk"
    auto_reconcile = False
    supports_media = False

    def __init__(self, group_id: int, user_token: str, marker_secret: bytes, *, transport=None):
        if type(group_id) is not int or not 0 < group_id < 2**63:
            raise ValueError("vk: неверный id сообщества")
        if not isinstance(user_token, str) or not user_token or any(c.isspace() for c in user_token):
            raise ValueError("vk: требуется пользовательский ключ")
        marker.token(marker_secret, "echo-check-vk")
        self._group = group_id
        self._token = user_token
        self._secret = marker_secret
        self._client = httpx.Client(transport=transport, timeout=30, follow_redirects=False, trust_env=False)

    def target(self) -> str:
        return "vk:%d" % self._group

    def ready(self) -> str:
        return ""

    def publish(self, item: Outgoing) -> Published:
        if item.channel != self.channel or not _KEY.fullmatch(item.key):
            raise Rejected("vk: неверный ключ канала")
        try:
            length = len(item.body.encode("utf-16-le")) // 2
            link = marker.article_link(item.article_url, self.channel, marker.token(self._secret, item.key))
        except (ValueError, UnicodeError):
            raise Rejected("vk: неверная ссылка или текст") from None
        if not 1 <= length <= MAX_TEXT or item.body.count(link) != 1 \
                or len(re.findall(_BEFORE + re.escape(link) + _AFTER, item.body)) != 1:
            raise Rejected("vk: неверная длина или ссылка статьи")
        # guid стабилен между попытками и не раскрывает идентификаторы. VK описывает защиту
        # в пределах часа; после unknown автоматического повтора нет даже с тем же guid.
        data = {"access_token": self._token, "v": API_VERSION, "owner_id": str(-self._group),
                "from_group": "1", "message": item.body, "guid": marker.token(self._secret, item.key)}
        try:
            response = self._client.post(API_URL, data=data)
        except Exception:  # после возможной отправки исход неизвестен
            raise Unknown("vk: сбой запроса") from None
        if response.status_code != 200:
            raise Unknown("vk: неожиданный HTTP-статус")
        try:
            payload = response.json()
        except ValueError:
            raise Unknown("vk: неверный ответ") from None
        if not isinstance(payload, dict):
            raise Unknown("vk: неверный ответ")
        if "error" in payload and "response" not in payload:
            error = payload["error"]
            code = error.get("error_code") if isinstance(error, dict) else None
            # VK возвращает 6 при превышении частоты. Остальные неизвестные коды
            # могут означать сбой выполнения, поэтому требуют сверки человеком.
            if type(code) is int and code in (5, 7, 15, 100, 200, 214):
                raise Rejected("vk: отказ API (%d)" % code)
            if type(code) is int and code == 6:
                from .base import NotSent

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
