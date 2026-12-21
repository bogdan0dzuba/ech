"""ВКонтакте: только имитация HTTP, без ключей и внешних запросов."""
from urllib.parse import parse_qs

import httpx
import pytest

from echo_api.publishing import marker
from echo_api.publishing.base import NotSent, Outgoing, ReconcileError, Rejected, Unknown
from echo_api.publishing.vk_channel import API_URL, VkChannel

SECRET = b"x" * 32
KEY = "echo-1-2-vk"
URL = "https://example.org/article"


def outgoing(**changes):
    fields = dict(key=KEY, channel="vk", slug="article", title="Статья", published_on="2026-12-21",
                  article_url=URL, body="Анонс " + marker.article_link(URL, "vk", marker.token(SECRET, KEY)))
    fields.update(changes)
    return Outgoing(**fields)


def channel(handler):
    return VkChannel(123, "test-token", SECRET, transport=httpx.MockTransport(handler))


def test_post_is_exact_and_guid_stable():
    calls = []

    def handler(request):
        assert str(request.url) == API_URL
        calls.append(parse_qs(request.content.decode()))
        return httpx.Response(200, json={"response": {"post_id": 42}})

    vk = channel(handler)
    try:
        assert vk.target() == "vk:123"
        assert not vk.auto_reconcile
        post = vk.publish(outgoing())
        vk.publish(outgoing())
        assert post.url == "https://vk.com/wall-123_42"
        assert post.external_id == "42"
        assert calls[0] == calls[1]
        assert calls[0] == {"access_token": ["test-token"], "v": ["5.199"], "owner_id": ["-123"],
                            "from_group": ["1"], "message": [outgoing().body],
                            "guid": [marker.token(SECRET, KEY)]}
        with pytest.raises(ReconcileError):
            vk.reconcile(outgoing(), attempt_started_at=None, now=None)
    finally:
        vk.close()


@pytest.mark.parametrize(("payload", "status", "error"), [
    ({"error": {"error_code": 5, "error_msg": "test-token"}}, 200, Rejected),
    ({"error": {"error_code": 15}}, 200, Rejected),
    ({"error": {"error_code": 6}}, 200, NotSent),
    ({"error": {"error_code": 10}}, 200, Unknown),
    ({"response": {"post_id": True}}, 200, Unknown),
    ({"response": {"post_id": 0}}, 200, Unknown),
    ({"response": {"post_id": 42}, "error": {}}, 200, Unknown),
    ([], 200, Unknown),
    ({}, 503, Unknown),
    ({}, 302, Unknown),
])
def test_response_classification(payload, status, error):
    vk = channel(lambda _: httpx.Response(status, json=payload))
    try:
        with pytest.raises(error) as caught:
            vk.publish(outgoing())
        assert "test-token" not in str(caught.value)
    finally:
        vk.close()


def test_timeout_is_unknown_and_never_retried():
    calls = []

    def handler(request):
        calls.append(1)
        raise httpx.ReadTimeout("test-token", request=request)

    vk = channel(handler)
    try:
        with pytest.raises(Unknown, match="сбой запроса"):
            vk.publish(outgoing())
        assert len(calls) == 1
    finally:
        vk.close()


@pytest.mark.parametrize("item", [
    outgoing(channel="tg"), outgoing(key="echo-other-vk"), outgoing(body="без ссылки"),
    outgoing(body=outgoing().body + " " + outgoing().body),
    outgoing(body="😀" * 750 + outgoing().body),
    outgoing(body="x" + outgoing().body.split(" ", 1)[1]),
    *[outgoing(body=outgoing().body + suffix)
      for suffix in ("-other", "_other", "&extra=1", "#fragment", "/path", "%20", "?x=1")],
])
def test_invalid_input_never_sends(item):
    def handler(_):
        pytest.fail("запрос не должен отправляться")

    vk = channel(handler)
    try:
        with pytest.raises(Rejected):
            vk.publish(item)
    finally:
        vk.close()


@pytest.mark.parametrize("group", [0, -1, True, "123", 2**63])
def test_invalid_group(group):
    with pytest.raises(ValueError):
        VkChannel(group, "test-token", SECRET)


def test_invalid_credentials():
    with pytest.raises(ValueError):
        VkChannel(123, "bad token", SECRET)
    with pytest.raises(RuntimeError):
        VkChannel(123, "test-token", b"short")
