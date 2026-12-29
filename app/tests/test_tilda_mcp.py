"""Прототип канала Тильды через MCP (Issue #2073): поддельный сервер, настоящий публикатор и база."""
import io
from dataclasses import replace
from datetime import timedelta

import pytest
from fixtures.fake_tilda_mcp import HOST, KEY, PROFILE, FakeTildaMcp
from test_publisher import Alerts, FakeClock, Source, make_client, new_article, pub, publisher

from echo_api import crypto
from echo_api.publishing import live_page, tilda_mcp
from echo_api.publishing.base import (
    AMBIGUOUS,
    FOUND,
    NOT_FOUND,
    NotSent,
    NotSentFree,
    Outgoing,
    ReconcileError,
    ReconcileTooEarly,
    Rejected,
    Unknown,
)
from echo_api.publishing.marker import sha256_text

BLOG = "https://%s/blog/" % HOST
SLUG = "kak-vybrat"
BODY = "<h2>Как выбрать</h2><p>Текст статьи.</p>"


@pytest.fixture(autouse=True)
def _switch(monkeypatch):
    monkeypatch.setenv("TOKEN_ENC_KEY", "A" * 43)
    monkeypatch.setenv("ECHO_TILDA_MCP", "on")


def channel(server, **kw):
    kw.setdefault("profile", PROFILE)
    return tilda_mcp.TildaMcpChannel(KEY, zone="tilda.cc", project_id="5001", feed_id="77", public_base=BLOG,
                                     transport=server.transport, **kw)


def item(**kw):
    values = dict(key="echo-1-2", channel="site", slug=SLUG, title="Как выбрать кухню", body=BODY,
                  published_on="2026-12-30", content_sha256=sha256_text(BODY), description="Кратко")
    values.update(kw)
    return Outgoing(**values)


@pytest.mark.parametrize("sse", [False, True])
def test_draft_then_publish_gives_awaiting_url(sse):
    server = FakeTildaMcp(sse=sse)
    post = channel(server).publish(item())
    assert post.remote_status == "awaiting" and post.external_id == "p1"
    assert post.url == BLOG + "tpost/p1-" + SLUG
    assert [name for name, _ in server.calls] == ["fake_list", "fake_create", "fake_publish"]
    assert server.calls[1][1] == {"feed_id": "77", "title": "Как выбрать кухню", "alias": SLUG, "text": BODY,
                                  "descr": "Кратко", "date": "2026-12-30"}
    assert {str(r.url) for r in server.requests} == {"https://tilda.cc/api/mcp/"}
    assert KEY not in "".join(r.content.decode() for r in server.requests)


def test_call_is_appended_after_hash_check():
    server = FakeTildaMcp()
    channel(server).publish(item(call="Звоните: https://client.example/zayavka"))
    assert server.posts[0]["text"].startswith(BODY + "\n<p>")


def test_url_taken_from_list_when_publish_does_not_return_it():
    server = FakeTildaMcp()
    server.url_on_publish = False
    assert channel(server).publish(item()).url == BLOG + "tpost/p1-" + SLUG


def test_changed_text_is_not_sent():
    server = FakeTildaMcp()
    with pytest.raises(Rejected, match="content_hash_mismatch"):
        channel(server).publish(item(body=BODY + "<p>правка</p>"))
    assert server.requests == []


@pytest.mark.parametrize("alias,title", [(SLUG, "Другое"), (SLUG + "-2", "Другое"), ("x", "как выбрать КУХНЮ ")])
def test_existing_record_on_a_later_page_blocks_a_second_one(alias, title):
    server = FakeTildaMcp(page=2)
    for i in range(4):
        server.add("old-%d" % i, "Старое %d" % i)
    server.add(alias, title, published=False)
    with pytest.raises(Unknown, match="post_already_exists"):
        channel(server).publish(item())
    assert server.created() == 0


def test_longer_slug_of_another_article_does_not_block():
    server = FakeTildaMcp()
    server.add("kuhni-" + SLUG, "Другое")
    server.url = lambda post: "https://%s/blog/tpost/%s-%s" % (HOST, post["id"], post["alias"])
    assert channel(server).publish(item()).url.endswith("-" + SLUG)


def test_incomplete_list_means_no_write(monkeypatch):
    monkeypatch.setattr(tilda_mcp, "MAX_PAGES", 2)
    server = FakeTildaMcp(page=1)
    for i in range(3):
        server.add("old-%d" % i, "Старое %d" % i)
    with pytest.raises(Rejected, match="feed_incomplete"):
        channel(server).publish(item())
    assert server.created() == 0


def _missing_tool(server):
    server.tools = server.tools[:2]


def _new_required(server):
    server.tools[1]["inputSchema"]["required"].append("category")


def _renamed_field(server):
    del server.tools[1]["inputSchema"]["properties"]["alias"]


@pytest.mark.parametrize("spoil", [_missing_tool, _new_required, _renamed_field])
def test_unexpected_schema_stops_before_any_write(spoil):
    server = FakeTildaMcp()
    spoil(server)
    with pytest.raises(Rejected, match="schema_mismatch"):
        channel(server).publish(item())
    assert server.calls == []


@pytest.mark.parametrize("step,how,error,text", [
    ("initialize", 401, Rejected, "key_rejected"),
    ("initialize", 302, Rejected, "http_302"),
    ("initialize", "timeout", NotSent, "no_reply"),
    ("tools/list", 503, NotSent, "server"),
    ("fake_list", "connect", NotSent, "network"),
    ("fake_list", "tool_error", Rejected, "tool_error"),
    ("fake_create", "connect", NotSent, "network"),
    ("fake_create", 429, NotSent, "rate_limited"),
    ("fake_create", 403, Rejected, "key_rejected"),
    ("fake_create", "timeout", Unknown, "create_no_reply"),
    ("fake_create", 500, Unknown, "create_server"),
    ("fake_create", "tool_error", Unknown, "create_tool_error"),
    ("fake_publish", 403, Unknown, "draft_left_key_rejected"),
    ("fake_publish", "connect", Unknown, "draft_left_network"),
])
def test_failures(step, how, error, text):
    server = FakeTildaMcp()
    server.fail[step] = how
    with pytest.raises(error, match=text) as caught:
        channel(server).publish(item())
    assert KEY not in str(caught.value) and caught.value.__cause__ is None
    assert {r.url.host for r in server.requests} == {"tilda.cc"}  # перенаправление не выполняется


def test_repeat_after_failed_publish_does_not_create_second_record():
    server = FakeTildaMcp()
    server.fail["fake_publish"] = 500
    with pytest.raises(Unknown, match="draft_left_server"):
        channel(server).publish(item())
    server.fail.clear()
    with pytest.raises(Unknown, match="post_already_exists"):
        channel(server).publish(item())
    assert len(server.posts) == 1


@pytest.mark.parametrize("url", [
    "https://evil.example/blog/tpost/p1-" + SLUG, "http://%s/blog/tpost/p1-%s" % (HOST, SLUG),
    "https://%s/blog/tpost/p1-chuzhoy" % HOST, "https://%s:8443/tpost/p1-%s" % (HOST, SLUG),
    "https://user@%s/tpost/p1-%s" % (HOST, SLUG),
])
def test_foreign_address_is_not_taken(url):
    server = FakeTildaMcp()
    server.url = lambda _post: url
    with pytest.raises(Unknown, match="unexpected_url"):
        channel(server).publish(item())


def test_oversized_reply_is_cut(monkeypatch):
    monkeypatch.setattr(tilda_mcp, "MAX_BODY", 50)
    with pytest.raises(Rejected, match="reply_too_large"):
        channel(FakeTildaMcp()).publish(item())


def test_no_time_left_means_no_draft():
    server = FakeTildaMcp()
    with pytest.raises(NotSent, match="deadline"):
        channel(server, budget=tilda_mcp.WRITE_RESERVE - 1).publish(item())
    assert server.created() == 0


@pytest.mark.parametrize("value", [None, "", "off", "1", "true"])
def test_switch_is_off_unless_on(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("ECHO_TILDA_MCP")
    else:
        monkeypatch.setenv("ECHO_TILDA_MCP", value)
    server = FakeTildaMcp()
    ch = channel(server)
    assert ch.ready() == "tilda_mcp_off"
    with pytest.raises(NotSentFree):
        ch.publish(item())
    assert server.requests == []


def test_nothing_in_the_service_uses_the_prototype():
    """Выключатель не единственная защита: боевой код модуль не импортирует."""
    from pathlib import Path

    root = Path(tilda_mcp.__file__).parents[1]
    users = [p.name for p in root.rglob("*.py") if p.name != "tilda_mcp.py" and "tilda_mcp" in p.read_text("utf-8")]
    assert users == []


@pytest.mark.parametrize("kw", [
    {"zone": "evil.example"}, {"project_id": "1/2"}, {"feed_id": ""}, {"public_base": "http://client.example/blog/"},
])
def test_bad_settings_are_refused(kw):
    values = dict(zone="tilda.cc", project_id="5001", feed_id="77", public_base=BLOG, profile=PROFILE)
    values.update(kw)
    with pytest.raises(ValueError):
        tilda_mcp.TildaMcpChannel(KEY, **values)


def test_profile_needs_alias_field():
    args = dict(PROFILE.create_args)
    del args["alias"]
    with pytest.raises(ValueError):
        replace(PROFILE, create_args=args)
    with pytest.raises(ValueError):
        replace(PROFILE, create_args={**PROFILE.create_args, "image": "img"})


def test_key_is_bound_to_client_and_project():
    blob = tilda_mcp.seal_key(KEY, "client-a", "5001")
    assert KEY.encode() not in blob and tilda_mcp.open_key(blob, "client-a", "5001") == KEY
    for other in (("client-b", "5001"), ("client-a", "5002")):
        with pytest.raises(crypto.CryptoError):
            tilda_mcp.open_key(blob, *other)
    for bad in ("", "короткий", KEY + "\nX: 1", "a b" * 10):
        with pytest.raises(ValueError):
            tilda_mcp.seal_key(bad, "client-a", "5001")
    assert KEY not in repr(tilda_mcp.McpClient("tilda.cc", KEY))


def test_reconcile(monkeypatch):
    server = FakeTildaMcp()
    ch, start = channel(server), FakeClock().t
    later = start + timedelta(minutes=11)
    with pytest.raises(ReconcileTooEarly):
        ch.reconcile(item(), attempt_started_at=start, now=start)
    assert ch.reconcile(item(), attempt_started_at=start, now=later).outcome == NOT_FOUND
    post = server.add(SLUG, item().title, published=False)
    assert ch.reconcile(item(), attempt_started_at=start, now=later).outcome == AMBIGUOUS
    post["published"], post["url"] = True, server.url(post)
    found = ch.reconcile(item(), attempt_started_at=start, now=later)
    assert found.outcome == FOUND and found.post.remote_status == "awaiting"
    server.add(SLUG + "-2", "Копия")
    assert ch.reconcile(item(), attempt_started_at=start, now=later).outcome == AMBIGUOUS
    server.fail["initialize"] = 401
    with pytest.raises(ReconcileError, match="key_rejected"):
        ch.reconcile(item(), attempt_started_at=start, now=later)
    monkeypatch.setenv("ECHO_TILDA_MCP", "off")
    with pytest.raises(ReconcileError, match="off"):
        ch.reconcile(item(), attempt_started_at=start, now=later)


# ---------- вместе с настоящим публикатором ----------

def _run(db, server, live=live_page.OK):
    cid = make_client(db, site="https://" + HOST)
    aid = new_article(db, cid, slug=SLUG)
    clock, alerts = FakeClock(), Alerts()
    p = publisher(Source(site=lambda _cid: channel(server)), clock, alerts, live_check=lambda *_a: live)
    return p, clock, aid


def test_publisher_marks_published_only_after_live_page(db):
    server = FakeTildaMcp()
    p, clock, aid = _run(db, server)
    p.run_once()
    assert pub(db, aid).status == "awaiting" and pub(db, aid).target == "tilda:mcp:5001:77"
    clock.advance(minutes=20)
    p.run_once()
    assert pub(db, aid).status == "published" and pub(db, aid).url == BLOG + "tpost/p1-" + SLUG
    assert server.created() == 1


def test_publisher_shows_revoked_key_as_reason(db):
    server = FakeTildaMcp()
    server.key = "another-key-0123456789"
    p, _clock, aid = _run(db, server)
    p.run_once()
    row = pub(db, aid)
    assert row.status == "failed" and "tilda_mcp:key_rejected" in row.last_reason


def test_publisher_keeps_rows_waiting_while_switched_off(db, monkeypatch):
    monkeypatch.setenv("ECHO_TILDA_MCP", "off")
    server = FakeTildaMcp()
    p, _clock, aid = _run(db, server)
    p.run_once()
    assert pub(db, aid).status == "pending" and pub(db, aid).attempts == 0 and server.requests == []


def test_probe_prints_tools_and_not_the_key(monkeypatch, capsys):
    server = FakeTildaMcp()
    real = tilda_mcp.McpClient
    monkeypatch.setattr(tilda_mcp, "McpClient", lambda zone, key: real(zone, key, transport=server.transport))
    monkeypatch.setattr("sys.stdin", io.StringIO(KEY + "\n"))
    assert tilda_mcp.main(["probe"]) == 0
    out = capsys.readouterr().out
    assert "fake_create" in out and KEY not in out and server.calls == []
    monkeypatch.setattr("sys.stdin", io.StringIO("\n"))
    assert tilda_mcp.main(["probe"]) == 2
