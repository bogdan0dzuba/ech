"""Проверка подключения VK без публикации (Refs #1148).

Методы и поля: https://github.com/VKCOM/vk-api-schema/blob/master/groups/methods.json
https://github.com/VKCOM/vk-api-schema/blob/master/groups/objects.json
https://github.com/VKCOM/vk-api-schema/blob/master/wall/methods.json
Проверка роли не доказывает доступ приложения к wall.post. До живой проверки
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
        error = reply["error"]
        code = error.get("error_code") if isinstance(error, dict) else None
        return VkConnectionReport("access_denied" if code in (5, 7, 15) else "unavailable")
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
