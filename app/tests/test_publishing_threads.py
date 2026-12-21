"""Threads: только имитация HTTP, без сети и учетных данных."""
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import httpx
import pytest

from echo_api.publishing import marker
from echo_api.publishing.base import (
    NotSent,
    Outgoing,
    ReconcileError,
    ReconcileTooEarly,
    Rejected,
    Unknown,
    UnknownNeedsHuman,
)
from echo_api.publishing.threads import ThreadsChannel

NOW = datetime(2026, 12, 21, tzinfo=UTC)
URL = "https://example.com/blog/test"


SECRET = b"s" * 32
KEY = "echo-1-2-threads"


def item(**changes):
    body = marker.render_variant("Текст\n{{article_url}}", article_url=URL, site_url="https://example.com",
                                 key=KEY, channel="threads", secret=SECRET)
    values = dict(channel="threads", key=KEY, slug="test", title="Статья", body=body,
                  published_on="2026-12-21", article_url=URL)
    values.update(changes)
    return Outgoing(**values)


def channel(replies):
    calls = []

    def handle(request):
        calls.append(request)
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        code, data = reply
        return httpx.Response(code, json=data)

    return ThreadsChannel("123", "test-token", marker_secret=SECRET, transport=httpx.MockTransport(handle)), calls


def test_publish_text_and_permalink():
    adapter, calls = channel([(200, {"id": "456"}), (200, {"status": "FINISHED"}),
                              (200, {"id": "789"}), (200, {"permalink": "https://www.threads.net/@test/post/abc"})])
    try:
        result = adapter.publish(item())
        assert result.external_id == "789" and result.remote_status == "publish"
        assert adapter.target() == "threads:123" and adapter.ready() == ""
        assert [r.url.path for r in calls] == ["/123/threads", "/456", "/123/threads_publish", "/789"]
        assert parse_qs(calls[0].content.decode()) == {"media_type": ["TEXT"], "text": [item().body]}
        assert parse_qs(calls[2].content.decode()) == {"creation_id": ["456"]}
        assert all(r.headers["Authorization"] == "Bearer test-token" for r in calls)
    finally:
        adapter.close()


@pytest.mark.parametrize("changes", [
    {"channel": "tg"}, {"key": "echo-1-2-tg"}, {"body": "x" * 501}, {"body": "без ссылки"},
    {"body": URL + "\n" + URL}, {"article_url": "http://example.com"},
    {"body": "https://evil.example/" + URL}, {"body": "\x00" + URL},
])
def test_invalid_never_sent(changes):
    adapter, calls = channel([])
    with pytest.raises(Rejected):
        adapter.publish(item(**changes))
    assert not calls
    adapter.close()


@pytest.mark.parametrize("reply,exc", [
    ((429, {}), NotSent), ((403, {"error": {"message": "test-token"}}), Rejected),
    ((500, {}), Unknown), ((200, {}), Unknown), (httpx.ReadTimeout("test-token"), Unknown),
    (httpx.ConnectError("test-token"), NotSent),
])
def test_create_failure_no_retry(reply, exc):
    adapter, calls = channel([reply])
    with pytest.raises(exc) as caught:
        adapter.publish(item())
    assert "test-token" not in str(caught.value)
    assert len(calls) == 1
    adapter.close()


@pytest.mark.parametrize("status,exc", [("IN_PROGRESS", UnknownNeedsHuman), ("PUBLISHED", UnknownNeedsHuman),
                                         ("ERROR", Rejected), ("EXPIRED", Rejected), ("???", UnknownNeedsHuman)])
def test_container_not_ready_never_published(status, exc):
    adapter, calls = channel([(200, {"id": "456"}), (200, {"status": status})])
    with pytest.raises(exc):
        adapter.publish(item())
    assert len(calls) == 2
    adapter.close()


def test_status_read_failure_never_recreates():
    adapter, calls = channel([(200, {"id": "456"}), (429, {})])
    with pytest.raises(UnknownNeedsHuman):
        adapter.publish(item())
    assert len(calls) == 2
    adapter.close()


@pytest.mark.parametrize("reply", [(500, {}), (200, {}), httpx.ReadTimeout("secret")])
def test_publish_unknown_never_retries(reply):
    adapter, calls = channel([(200, {"id": "456"}), (200, {"status": "FINISHED"}), reply])
    with pytest.raises(Unknown):
        adapter.publish(item())
    assert len(calls) == 3
    adapter.close()


def test_permalink_failure_preserves_post_id():
    adapter, calls = channel([(200, {"id": "456"}), (200, {"status": "FINISHED"}),
                              (200, {"id": "789"}), (500, {})])
    with pytest.raises(UnknownNeedsHuman) as caught:
        adapter.publish(item())
    assert caught.value.external_id == "789" and len(calls) == 4
    adapter.close()


def test_reconcile_never_authorizes_repeat():
    adapter, calls = channel([])
    with pytest.raises(ReconcileTooEarly):
        adapter.reconcile(item(), attempt_started_at=NOW, now=NOW + timedelta(seconds=599))
    with pytest.raises(ReconcileError):
        adapter.reconcile(item(), attempt_started_at=NOW, now=NOW + timedelta(seconds=600))
    assert not calls and not adapter.auto_reconcile
    adapter.close()


@pytest.mark.parametrize("uid,token", [("../123", "token"), ("123", ""), ("123", "a\nb")])
def test_invalid_credentials(uid, token):
    with pytest.raises(ValueError):
        ThreadsChannel(uid, token, marker_secret=SECRET)


def test_emoji_limit_and_first_link():
    adapter, calls = channel([])
    for body in ("😀" * 120 + "\n" + URL, "https://other.example\n" + URL):
        with pytest.raises(Rejected):
            adapter.publish(item(body=body))
    assert not calls
    adapter.close()


@pytest.mark.parametrize("link", [
    "https://evil.example/@test/post/abc",
    "https://www.threads.net.evil.example/@test/post/abc",
    "https://user@www.threads.net/@test/post/abc",
    "https://www.threads.net:443/@test/post/abc",
    "https://www.threads.net/",
    "https://www.threads.net/@test/post/abc?redirect=evil",
    "https://www.threads.net/@test/post/abc#bad",
    "https://www.threads.net/@test/post/abc\\n",
    None,
])
def test_invalid_permalink_requires_human_without_repost(link):
    adapter, calls = channel([(200, {"id": "456"}), (200, {"status": "FINISHED"}),
                              (200, {"id": "789"}), (200, {"permalink": link})])
    with pytest.raises(UnknownNeedsHuman) as caught:
        adapter.publish(item())
    assert caught.value.external_id == "789"
    assert len(calls) == 4
    adapter.close()


@pytest.mark.parametrize("header,expected", [("120", 120), ("99999999", 3600), ("-1", None),
                                            ("bad", None), ("9" * 100, None)])
def test_retry_after_is_bounded_and_no_internal_retry(header, expected):
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": header})

    adapter = ThreadsChannel("123", "test-token", marker_secret=SECRET, transport=httpx.MockTransport(handle))
    with pytest.raises(NotSent) as caught:
        adapter.publish(item())
    assert caught.value.retry_after == expected and len(calls) == 1
    adapter.close()


def test_wrong_marker_and_raw_link_never_sent():
    adapter, calls = channel([])
    for body in ("Текст\\n" + URL, item().body.replace("utm_source=threads", "utm_source=tg"),
                 item().body + "\\n" + item().body):
        with pytest.raises(Rejected):
            adapter.publish(item(body=body))
    assert not calls
    adapter.close()


def test_channel_extension_matches_import_registry():
    from echo_api.publishing.base import CHANNEL_RE

    assert CHANNEL_RE.fullmatch("threads")
    assert not CHANNEL_RE.fullmatch("threads-other")
    assert item().channel == "threads"
    with pytest.raises(ValueError):
        item(channel="other")


@pytest.mark.parametrize("failure", [
    httpx.ConnectError("secret"), httpx.ReadTimeout("secret"), RuntimeError("secret"),
    (429, {}), (403, {}), (500, {}), (200, {"error": {}}), (200, {}),
])
def test_every_post_read_failure_keeps_id(failure):
    adapter, calls = channel([(200, {"id": "456"}), (200, {"status": "FINISHED"}),
                              (200, {"id": "789"}), failure])
    with pytest.raises(UnknownNeedsHuman) as caught:
        adapter.publish(item())
    assert caught.value.external_id == "789"
    assert "secret" not in str(caught.value)
    assert len(calls) == 4
    adapter.close()


@pytest.mark.parametrize("error", [
    {"code": 1, "is_transient": True}, {"code": 2}, {"code": 999, "is_transient": True}, {},
])
def test_graph_transient_publish_never_retries(error):
    adapter, calls = channel([(200, {"id": "456"}), (200, {"status": "FINISHED"}),
                              (400, {"error": error})])
    with pytest.raises(Unknown):
        adapter.publish(item())
    assert len(calls) == 3
    adapter.close()


def test_graph_explicit_permission_denial():
    adapter, calls = channel([(200, {"id": "456"}), (200, {"status": "FINISHED"}),
                              (400, {"error": {"code": 200, "is_transient": False}})])
    with pytest.raises(Rejected):
        adapter.publish(item())
    assert len(calls) == 3
    adapter.close()
