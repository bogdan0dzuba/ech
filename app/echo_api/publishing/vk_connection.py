"""Проверка подключения VK без публикации (Refs #1160).

Методы и поля: https://github.com/VKCOM/vk-api-schema/blob/master/groups/methods.json
https://github.com/VKCOM/vk-api-schema/blob/master/groups/objects.json
https://github.com/VKCOM/vk-api-schema/blob/master/wall/methods.json
Список groups.get с filter=admin содержит сообщества администратора.
account.getAppPermissions возвращает маску прав пользовательского ключа.
Бит wall (8192) не доказывает доступ приложения к wall.post.
Источники методов и фильтра — VKCOM/vk-api-schema и VKCOM/vk-android-sdk
(AccountService.kt). До живой проверки
автопубликация остается выключенной. Ключ и ответы не записываются в журнал.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class VkConnectionReport:
    state: str
    can_publish: bool = False


def check_community(group_id: int, call) -> VkConnectionReport:
    """call(method, params) возвращает декодированный ответ VK с оболочкой response/error.

    Вызывающий передает транспорт с пользовательским ключом. Только чтение.
    Даже положительная роль оставляет публикацию заблокированной.
    """
    if type(group_id) is not int or not 0 < group_id < 2**63:
        return VkConnectionReport("invalid_group")
    try:
        reply = call("groups.getById", {"group_id": str(group_id)})
    except Exception:
        return VkConnectionReport("unavailable")
    if not isinstance(reply, dict):
        return VkConnectionReport("unavailable")
    if "error" in reply:
        return VkConnectionReport(_error_state(reply))
    response = reply.get("response")
    groups = response.get("groups") if isinstance(response, dict) else None
    if not isinstance(groups, list):
        return VkConnectionReport("unavailable")
    matches = [g for g in groups if isinstance(g, dict) and type(g.get("id")) is int and g["id"] == group_id]
    if len(matches) != 1:
        return VkConnectionReport("group_unverified")
    group = matches[0]
    # is_admin само по себе включает редакторов и модераторов.
    if group.get("admin_level") != 3 or type(group.get("admin_level")) is not int:
        return VkConnectionReport("admin_unverified")
    return VkConnectionReport("app_permission_unverified")


@dataclass(frozen=True)
class VkCommunity:
    id: int
    name: str


@dataclass(frozen=True)
class VkCommunitiesReport:
    state: str
    groups: tuple[VkCommunity, ...] = ()


def list_admin_communities(call) -> VkCommunitiesReport:
    """Список сообществ из groups.get с фильтром admin. Ошибка отменяет весь список."""
    groups = []
    seen = set()
    total = None
    # Ограничение защищает от бесконечной пагинации при неверном ответе.
    for _ in range(100):
        try:
            reply = call(
                "groups.get",
                {
                    "filter": "admin",
                    "extended": 1,
                    "count": 1000,
                    "offset": len(groups),
                },
            )
        except Exception:
            return VkCommunitiesReport("unavailable")
        if not isinstance(reply, dict):
            return VkCommunitiesReport("unavailable")
        if "error" in reply:
            return VkCommunitiesReport(_error_state(reply))
        response = reply.get("response")
        if not isinstance(response, dict):
            return VkCommunitiesReport("unavailable")
        count, items = response.get("count"), response.get("items")
        if (
            type(count) is not int
            or count < 0
            or count > 100000
            or not isinstance(items, list)
            or len(items) > 1000
            or (total is not None and count != total)
            or len(groups) + len(items) > count
        ):
            return VkCommunitiesReport("unavailable")
        total = count
        for item in items:
            if not isinstance(item, dict):
                return VkCommunitiesReport("unavailable")
            gid, name = item.get("id"), item.get("name")
            if (
                type(gid) is not int
                or not 0 < gid < 2**63
                or gid in seen
                or not isinstance(name, str)
                or not name.strip()
                or len(name) > 512
            ):
                return VkCommunitiesReport("unavailable")
            seen.add(gid)
            groups.append(VkCommunity(gid, name))
        if len(groups) == total:
            return VkCommunitiesReport("ok", tuple(groups))
        if not items:
            return VkCommunitiesReport("unavailable")
    return VkCommunitiesReport("unavailable")


def _error_state(reply):
    error = reply.get("error")
    code = error.get("error_code") if isinstance(error, dict) else None
    return "access_denied" if type(code) is int and code in (5, 7, 15) else "unavailable"


def check_user_wall_permission(call) -> str:
    """Проверяет бит wall пользовательского ключа. Не дает допуска к выпуску."""
    try:
        reply = call("account.getAppPermissions", {})
    except Exception:
        return "unavailable"
    if not isinstance(reply, dict):
        return "unavailable"
    if "error" in reply:
        return _error_state(reply)
    mask = reply.get("response")
    if type(mask) is not int or not 0 <= mask < 2**63:
        return "unavailable"
    return "granted" if mask & 8192 else "missing"
