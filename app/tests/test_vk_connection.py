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


@pytest.mark.parametrize(("reply", "state"), [
    ({"error": {"error_code": 5}}, "access_denied"),
    ({"error": {"error_code": 10}}, "unavailable"),
    ({"response": {"groups": [{"id": 456, "admin_level": 3}]}}, "group_unverified"),
    ({"response": {"groups": [{"id": 123, "is_admin": 1}]}}, "admin_unverified"),
    ({"response": {"groups": [{"id": 123, "admin_level": 2}]}}, "admin_unverified"),
    ({"response": {"groups": [{"id": 123, "admin_level": True}]}}, "admin_unverified"),
    ({"response": {"groups": [{"id": 123, "admin_level": 3}] * 2}}, "group_unverified"),
    (None, "unavailable"),
])
def test_fail_closed(reply, state):
    result = check_community(123, lambda *_: reply)
    assert result.state == state
    assert not result.can_publish


def test_invalid_id_and_network_failure():
    def fail(*_):
        raise RuntimeError("secret")

    assert check_community(True, fail).state == "invalid_group"
    assert check_community(123, fail).state == "unavailable"
