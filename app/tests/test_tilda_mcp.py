"""Прототип канала Тильды через MCP (Issue #2073): поддельный сервер, настоящий публикатор и база."""
import io
import json
from dataclasses import replace
from datetime import timedelta

import pytest
from fixtures.fake_tilda_mcp import HOST, KEY, PROFILE, FakeTildaMcp
from test_article_media import setup_published
from test_publisher import Alerts, FakeClock, Source, make_client, new_article, pub, publisher
from test_publishing_import import BRIEF_FULL, export_brief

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
    UnknownNeedsHuman,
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


def test_one_session_and_structured_answer():
    """initialize один раз, дальше тот же сеанс; структурный ответ и список инструментов по страницам понимаются."""
    server = FakeTildaMcp()
    server.structured, server.tool_page = True, 1
    server.add("old", "Старое")
    assert channel(server).publish(item()).external_id == "p2"
    methods = [json.loads(r.content)["method"] for r in server.requests]
    assert methods.count("initialize") == 1 and methods.count("tools/list") == 3
    assert "mcp-session-id" not in server.requests[0].headers
    assert "params" not in json.loads(server.requests[1].content)


def test_server_request_with_same_id_is_not_taken_for_the_answer():
    server = FakeTildaMcp(sse=True)
    server.ping = True
    assert channel(server).publish(item()).remote_status == "awaiting"


@pytest.mark.parametrize("code,step,error,text", [
    (-32602, "fake_create", Rejected, "request_rejected"), (-32000, "fake_create", Unknown, "create_server_error"),
    (-32601, "tools/list", Rejected, "request_rejected"),
])
def test_protocol_errors(code, step, error, text):
    server = FakeTildaMcp()
    server.fail[step] = ("rpc", code)
    with pytest.raises(error, match=text):
        channel(server).publish(item())


@pytest.mark.parametrize("how,text", [("compressed", "compressed_reply"), ("garbage", "bad_reply"),
                                      ("no_result", "bad_reply")])
def test_unreadable_reply_is_refused_before_any_write(how, text):
    server = FakeTildaMcp()
    server.fail["fake_list"] = how
    with pytest.raises(Rejected, match=text):
        channel(server).publish(item())
    assert server.created() == 0


@pytest.mark.parametrize("field", ["alias", "title", "id", "next_cursor"])
def test_list_without_expected_field_means_no_write(field):
    server = FakeTildaMcp(page=1)
    server.add("old", "Старое")
    server.add(SLUG, "Как выбрать кухню")
    server.hide = field
    with pytest.raises(Rejected, match="fields_mismatch"):
        channel(server).publish(item())
    assert server.created() == 0


@pytest.mark.parametrize("required", [5, [["a"]], ["feed_id", "cursor"]])
def test_strange_schema_is_a_refusal(required):
    server = FakeTildaMcp()
    server.tools[0]["inputSchema"]["required"] = required
    server.tools.append("не словарь")
    with pytest.raises(Rejected, match="schema_mismatch"):
        channel(server).publish(item())
    assert server.calls == []


def test_deadline_is_checked_between_requests_and_chunks():
    clock = iter([0.0])

    def late():
        return next(clock, 1000.0)

    server = FakeTildaMcp()
    with pytest.raises(NotSent, match="deadline"):
        channel(server, clock=late).publish(item())
    assert server.requests == []
    ticks = iter([0.0, 0.0])
    with pytest.raises(NotSent, match="deadline"):
        channel(server, clock=lambda: next(ticks, 1000.0)).publish(item())
    assert len(server.requests) == 1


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
    ("fake_create", 408, Unknown, "create_server"),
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
    "https://user@%s/tpost/p1-%s" % (HOST, SLUG), "https://%s/blog/kuhni-%s" % (HOST, SLUG),
    "https://%s/tpost/p1-kuhni-%s" % (HOST, SLUG), "https://%s/blog/\x00/p1-%s" % (HOST, SLUG),
    "https://%s/blog\n/tpost/p1-%s" % (HOST, SLUG), "https://%s/бл/tpost/p1-%s" % (HOST, SLUG),
    "https://%s/tpost/p1-%s?x=1" % (HOST, SLUG), "https://%s/tpost/p1-%s#x" % (HOST, SLUG),
])
def test_foreign_address_is_not_taken(url):
    server = FakeTildaMcp()
    server.url = lambda _post: url
    with pytest.raises(Unknown, match="unexpected_url"):
        channel(server).publish(item())


def test_address_without_draft_keeps_record_number():
    server = FakeTildaMcp()
    server.url = lambda _post: "https://evil.example/x"
    with pytest.raises(UnknownNeedsHuman) as caught:
        channel(server).publish(item())
    assert caught.value.external_id == "p1"


@pytest.mark.parametrize("base,url,expected", [
    ("https://кухни.рф/blog/", "https://xn--h1adjxk.xn--p1ai/blog/tpost/p1-", "https://xn--h1adjxk.xn--p1ai/blog/tpost/p1-"),
    ("https://www.client.example/blog/", "https://client.example/tpost/p1-", "https://client.example/tpost/p1-"),
    ("https://client.example/blog/", "https://www.client.example/tpost/p1-", "https://www.client.example/tpost/p1-"),
    ("https://кухни.рф/blog/", "/blog/tpost/p1-", "https://xn--h1adjxk.xn--p1ai/blog/tpost/p1-"),
])
def test_same_site_in_another_spelling(base, url, expected):
    server = FakeTildaMcp()
    server.url = lambda _post: url + SLUG
    ch = tilda_mcp.TildaMcpChannel(KEY, zone="tilda.cc", project_id="5001", feed_id="77", public_base=base,
                                   profile=PROFILE, transport=server.transport)
    assert ch.publish(item()).url == expected + SLUG


def test_address_that_ends_with_the_slug_itself_is_ours():
    server = FakeTildaMcp()
    server.url = lambda _post: BLOG + SLUG
    assert channel(server).publish(item()).url == BLOG + SLUG


def test_record_known_only_by_its_address_blocks():
    server = FakeTildaMcp()
    server.add("drugoi-alias", "Другое")["url"] = BLOG + "tpost/p1-" + SLUG
    with pytest.raises(Unknown, match="post_already_exists"):
        channel(server).publish(item())


def test_strange_record_number_is_not_used():
    server = FakeTildaMcp()
    server.new_id = "p/1"
    with pytest.raises(Unknown, match="create_without_id"):
        channel(server).publish(item())
    assert [name for name, _ in server.calls] == ["fake_list", "fake_create"]


@pytest.mark.parametrize("cursor", [{"page": 2}, ["2"], 1.5])
def test_strange_cursor_is_an_incomplete_list(cursor):
    server = FakeTildaMcp()
    server.cursor = cursor
    with pytest.raises(Rejected, match="feed_incomplete"):
        channel(server).publish(item())
    assert server.created() == 0


def test_too_many_records_is_an_incomplete_list(monkeypatch):
    monkeypatch.setattr(tilda_mcp, "MAX_POSTS", 2)
    server = FakeTildaMcp(page=2)
    for i in range(4):
        server.add("old-%d" % i, "Старое %d" % i)
    with pytest.raises(Rejected, match="feed_incomplete"):
        channel(server).publish(item())


def test_strange_session_number_is_not_sent_back():
    server = FakeTildaMcp()
    server.session = "s" * 300
    with pytest.raises(Rejected, match="http_404"):
        channel(server).publish(item())
    assert all("mcp-session-id" not in r.headers for r in server.requests)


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
    post["url"] = server.url(post)
    assert ch.reconcile(item(), attempt_started_at=start, now=later).outcome == AMBIGUOUS  # адрес есть, не вышла
    post["published"] = True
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


def test_revoked_key_does_not_burn_the_whole_queue(db):
    server = FakeTildaMcp()
    server.key = "another-key-0123456789"
    cid = make_client(db, site="https://" + HOST)
    first, second = new_article(db, cid, slug=SLUG), new_article(db, cid, slug="vtoraya")
    ch = channel(server)
    publisher(Source(site=lambda _cid: ch), FakeClock(), Alerts()).run_once()
    assert sorted(pub(db, a).status for a in (first, second)) == ["failed", "pending"]


@pytest.mark.parametrize("step,how,code", [
    ("tools/list", 404, "http_404"), ("fake_list", "tool_error", "tool_error"), ("fake_list", "garbage", "bad_reply"),
    ("fake_list", ("rpc", -32000), "server_error"),
])
def test_general_read_failure_does_not_burn_the_queue(db, step, how, code):
    server = FakeTildaMcp()
    server.fail[step] = how
    cid = make_client(db, site="https://" + HOST)
    first, second = new_article(db, cid, slug=SLUG), new_article(db, cid, slug="vtoraya")
    ch = channel(server)
    publisher(Source(site=lambda _cid: ch), FakeClock(), Alerts()).run_once()
    assert sorted(pub(db, a).status for a in (first, second)) == ["failed", "pending"]
    assert ch.ready() == "tilda_mcp_" + code and server.created() == 0


@pytest.mark.parametrize("how,code", [(403, "key_rejected"), (404, "http_404"), (302, "http_302")])
def test_refused_draft_does_not_burn_the_queue(db, how, code):
    server = FakeTildaMcp()
    server.fail["fake_create"] = how  # поток читается, а записать нельзя
    cid = make_client(db, site="https://" + HOST)
    first, second = new_article(db, cid, slug=SLUG), new_article(db, cid, slug="vtoraya")
    ch = channel(server)
    publisher(Source(site=lambda _cid: ch), FakeClock(), Alerts()).run_once()
    assert sorted(pub(db, a).status for a in (first, second)) == ["failed", "pending"]
    assert ch.ready() == "tilda_mcp_" + code


@pytest.mark.parametrize("how", [400, ("rpc", -32602), 429])
def test_refusal_of_one_draft_does_not_block_the_channel(how):
    server = FakeTildaMcp()
    server.fail["fake_create"] = how
    ch = channel(server)
    with pytest.raises((Rejected, NotSent)):
        ch.publish(item())
    assert ch.ready() == ""


@pytest.mark.parametrize("how", ["timeout", 500, 429])
def test_passing_failure_does_not_block_the_channel(how):
    server = FakeTildaMcp()
    server.fail["fake_list"] = how
    ch = channel(server)
    with pytest.raises(NotSent):
        ch.publish(item())
    assert ch.ready() == ""


def test_unexpected_error_while_reading_blocks_the_channel(monkeypatch):
    server = FakeTildaMcp()
    ch = channel(server)

    def posts(client):
        raise TypeError

    monkeypatch.setattr(ch, "_posts", posts)
    with pytest.raises(Rejected, match="bad_reply"):
        ch.publish(item())
    assert ch.ready() == "tilda_mcp_bad_reply" and server.created() == 0


def test_unexpected_error_after_draft_keeps_record_number(monkeypatch):
    server = FakeTildaMcp()
    server.url_on_publish = False  # адрес придется искать вторым списком
    ch = channel(server)
    real, reads = ch._posts, []

    def posts(client):
        reads.append(1)
        if len(reads) > 1:
            raise RecursionError
        return real(client)

    monkeypatch.setattr(ch, "_posts", posts)
    with pytest.raises(UnknownNeedsHuman, match="draft_left_bad_reply") as caught:
        ch.publish(item())
    assert caught.value.external_id == "p1"


def test_publisher_does_not_reconcile_unknown_on_its_own(db):
    """auto_reconcile = False: спорный исход уходит человеку, к Тильде публикатор больше не обращается."""
    server = FakeTildaMcp()
    server.fail["fake_create"] = "timeout"
    p, clock, aid = _run(db, server)
    p.run_once()
    assert (pub(db, aid).status, pub(db, aid).needs_human) == ("unknown", False)
    sent = len(server.requests)
    clock.advance(minutes=11)
    p.run_once()
    assert (pub(db, aid).status, pub(db, aid).needs_human) == ("unknown", True)
    assert len(server.requests) == sent


def test_publisher_does_not_send_article_with_images(db, tmp_path):
    """supports_media = False: статья с картинками на канал не уходит."""
    server = FakeTildaMcp()
    cid = make_client(db, slug="kuhni")
    export_brief(db, cid, sha=BRIEF_FULL)
    article = setup_published(db, cid, tmp_path)
    publisher(Source(site=lambda _cid: channel(server)), FakeClock(), Alerts()).run_once()
    row = pub(db, article.id)
    assert row.status == "failed" and row.last_reason.startswith("media_unsupported")
    assert server.requests == []


def test_publisher_keeps_record_number_of_left_draft(db):
    server = FakeTildaMcp()
    server.fail["fake_publish"] = 500
    p, _clock, aid = _run(db, server)
    p.run_once()
    row = pub(db, aid)
    assert (row.status, row.external_id, row.needs_human) == ("unknown", "p1", True)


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
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO((KEY + "\n").encode())))
    assert tilda_mcp.main(["probe"]) == 0
    out = capsys.readouterr().out
    assert "fake_create" in out and KEY not in out and server.calls == []
    server.requests.clear()
    for odd in (b"\n", b"\xff\xfe" * 20 + b"\n", b"k" * 100_000, b"key\x00" * 8, "ключ 🔑".encode()):
        monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(odd)))
        assert tilda_mcp.main(["probe"]) == 2
    assert server.requests == []
