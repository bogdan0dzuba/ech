"""Проверка роли VK на синтетических ответах."""

import pytest

from echo_api.publishing.vk_connection import check_community


def test_only_selected_group_admin_is_recognized():
    calls = []

    def call(method, params):
        calls.append((method, params))
        return {"response": {"groups": [{"id": 123, "admin_level": 3}]}}

    result = check_community(123, call)
    assert calls == [("groups.getById", {"group_id": "123"})]
    assert result.state == "app_permission_unverified"
    assert not result.can_publish


@pytest.mark.parametrize(
    ("reply", "state"),
    [
        ({"error": {"error_code": 5}}, "access_denied"),
        ({"error": {"error_code": 10}}, "unavailable"),
        ({"response": {"groups": [{"id": 456, "admin_level": 3}]}}, "group_unverified"),
        ({"response": {"groups": [{"id": 123, "is_admin": 1}]}}, "admin_unverified"),
        ({"response": {"groups": [{"id": 123, "admin_level": 2}]}}, "admin_unverified"),
        ({"response": {"groups": [{"id": 123, "admin_level": True}]}}, "admin_unverified"),
        ({"response": {"groups": [{"id": 123, "admin_level": 3}] * 2}}, "group_unverified"),
        (None, "unavailable"),
    ],
)
def test_fail_closed(reply, state):
    result = check_community(123, lambda *_: reply)
    assert result.state == state
    assert not result.can_publish


def test_invalid_id_and_network_failure():
    def fail(*_):
        raise RuntimeError("secret")

    assert check_community(True, fail).state == "invalid_group"
    assert check_community(123, fail).state == "unavailable"


def test_admin_list_paginates():
    from echo_api.publishing.vk_connection import VkCommunity, list_admin_communities

    offsets = []

    def call(method, params):
        assert method == "groups.get"
        assert params["filter"] == "admin"
        assert params["extended"] == 1
        offset = params["offset"]
        offsets.append(offset)
        return {"response": {"count": 2, "items": [{"id": offset + 1, "name": str(offset)}]}}

    report = list_admin_communities(call)
    assert offsets == [0, 1]
    assert report.state == "ok"
    assert report.groups == (VkCommunity(1, "0"), VkCommunity(2, "1"))


@pytest.mark.parametrize(
    "reply",
    [
        None,
        {"response": []},
        {"response": {"count": True, "items": []}},
        {"response": {"count": 1, "items": []}},
        {"response": {"count": 1, "items": [{"id": True, "name": "x"}]}},
        {"response": {"count": 1, "items": [{"id": 1, "name": " "}]}},
        {"response": {"count": 2, "items": [{"id": 1, "name": "x"}] * 2}},
        {"error": {"error_code": 10}},
    ],
)
def test_admin_list_invalid(reply):
    from echo_api.publishing.vk_connection import list_admin_communities

    result = list_admin_communities(lambda *_: reply)
    assert result.state == "unavailable"
    assert result.groups == ()


def test_admin_list_no_partial_result_on_error():
    from echo_api.publishing.vk_connection import list_admin_communities

    replies = iter([{"response": {"count": 2, "items": [{"id": 1, "name": "x"}]}}, {"error": {"error_code": 15}}])
    result = list_admin_communities(lambda *_: next(replies))
    assert result.state == "access_denied"
    assert result.groups == ()


@pytest.mark.parametrize(
    ("reply", "state"),
    [
        ({"response": 8192}, "granted"),
        ({"response": 8193}, "granted"),
        ({"response": 1}, "missing"),
        ({"response": 0}, "missing"),
        ({"response": True}, "unavailable"),
        ({"response": "8192"}, "unavailable"),
        ({"response": -1}, "unavailable"),
        ({"error": {"error_code": 5}}, "access_denied"),
        ({"error": {"error_code": 10}}, "unavailable"),
        (None, "unavailable"),
    ],
)
def test_wall_permission(reply, state):
    from echo_api.publishing.vk_connection import check_user_wall_permission

    def call(method, params):
        assert (method, params) == ("account.getAppPermissions", {})
        return reply

    assert check_user_wall_permission(call) == state


def test_wall_permission_never_enables_publication():
    from echo_api.publishing.vk_connection import check_user_wall_permission

    assert check_user_wall_permission(lambda *_: {"response": 8192}) == "granted"
    assert not check_community(123, lambda *_: {"response": {"groups": [{"id": 123, "admin_level": 3}]}}).can_publish
