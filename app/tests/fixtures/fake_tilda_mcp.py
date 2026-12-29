"""Поддельный MCP-сервер Тильды для тестов (Issue #2073). Это макет, не Тильда: имена инструментов и полей выдуманы,
настоящих мы не знаем. Транспорт httpx.MockTransport, сеть не нужна."""
import json

import httpx

from echo_api.publishing.tilda_mcp import Profile

KEY = "test-key-0123456789abcdef"
HOST = "client.example"

PROFILE = Profile(
    list_tool="fake_list", create_tool="fake_create", publish_tool="fake_publish",
    list_args={"feed": "feed_id", "cursor": "cursor"},
    create_args={"feed": "feed_id", "title": "title", "alias": "alias", "html": "text", "description": "descr",
                 "date": "date"},
    publish_args={"post": "post_id"},
    posts_key="posts", next_key="next_cursor", id_key="id", alias_key="alias", title_key="title", url_key="url",
    published_key="published",
)


def _tool(name, *names, required=()):
    return {"name": name, "description": "макет", "inputSchema": {
        "type": "object", "properties": {n: {"type": "string"} for n in names}, "required": list(required)}}


def _streamed(text, kind, headers):
    """Тело потоком, как из сети: клиент читает его кусками (`iter_raw`)."""
    return httpx.Response(200, stream=httpx.ByteStream(text.encode()), headers={"content-type": kind, **(headers or {})})


class FakeTildaMcp:
    def __init__(self, sse=False, page=2):
        self.posts = []  # {id, alias, title, url, published, text}
        self.requests = []  # httpx.Request
        self.calls = []  # (имя инструмента, аргументы)
        self.sse, self.page = sse, page
        self.key = KEY
        self.fail = {}  # имя инструмента или метода -> статус HTTP, "timeout", "connect", "tool_error"
        self.tools = [_tool("fake_list", "feed_id", "cursor", required=["feed_id"]),
                      _tool("fake_create", "feed_id", "title", "alias", "text", "descr", "date",
                            required=["feed_id", "title"]),
                      _tool("fake_publish", "post_id", required=["post_id"])]
        self.url = lambda post: "https://%s/blog/tpost/%s-%s" % (HOST, post["id"], post["alias"])
        self.url_on_publish = True
        self.structured, self.ping, self.hide, self.tool_page = False, False, "", 0
        self.session, self.new_id, self.cursor = "s1", "", None

    @property
    def transport(self):
        return httpx.MockTransport(self._handle)

    def created(self):
        return [name for name, _ in self.calls].count("fake_create")

    def _handle(self, request):
        self.requests.append(request)
        body = json.loads(request.content)
        method = body["method"]
        what = body["params"]["name"] if method == "tools/call" else method
        how = self.fail.get(what)
        if how == "timeout":
            raise httpx.ReadTimeout("t", request=request)
        if how == "connect":
            raise httpx.ConnectError("c", request=request)
        if isinstance(how, tuple):  # ответ с ошибкой протокола
            error = {"code": how[1], "message": "x"}
            return _streamed(json.dumps({"jsonrpc": "2.0", "id": body["id"], "error": error}), "application/json", None)
        if how == "compressed":
            return httpx.Response(200, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(b"x"))
        if how == "garbage":
            return _streamed("<html>", "application/json", None)
        if how == "no_result":
            return _streamed(json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": 1}), "application/json", None)
        if isinstance(how, int):
            return httpx.Response(how, headers={"location": "https://evil.example/"} if 300 <= how < 400 else {})
        if request.headers.get("authorization") != "Bearer " + self.key:
            return httpx.Response(401)
        if method == "initialize":
            return self._answer(body, {"protocolVersion": "2025-06-18", "capabilities": {}},
                                {"mcp-session-id": self.session})
        if request.headers.get("mcp-session-id") != "s1":
            return httpx.Response(404)
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "tools/list":
            if not self.tool_page:
                return self._answer(body, {"tools": self.tools})
            start = int((body.get("params") or {}).get("cursor") or 0)
            more = start + self.tool_page < len(self.tools)
            return self._answer(body, {"tools": self.tools[start:start + self.tool_page],
                                       **({"nextCursor": str(start + self.tool_page)} if more else {})})
        name, args = body["params"]["name"], body["params"]["arguments"]
        self.calls.append((name, args))
        if how == "tool_error":
            return self._answer(body, {"isError": True, "content": [{"type": "text", "text": "нет"}]})
        data = getattr(self, "_" + name)(args)
        if name == "fake_list" and self.hide:
            data["posts"] = [{k: v for k, v in post.items() if k != self.hide} for post in data["posts"]]
            data.pop(self.hide, None)
        if self.structured:
            return self._answer(body, {"structuredContent": data})
        return self._answer(body, {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]})

    def _answer(self, body, result, headers=None):
        message = {"jsonrpc": "2.0", "id": body["id"], "result": result}
        if not self.sse:
            return _streamed(json.dumps(message, ensure_ascii=False), "application/json", headers)
        note = {"jsonrpc": "2.0", "method": "notifications/progress"}
        before = [note, {"jsonrpc": "2.0", "id": body["id"], "method": "ping"}] if self.ping else [note]
        text = "".join(": keepalive\r\nevent: message\r\ndata: %s\r\n\r\n" % json.dumps(m, ensure_ascii=False)
                       for m in (*before, message))
        return _streamed(text, "text/event-stream", headers)

    def _fake_list(self, args):
        start = int(args.get("cursor") or 0)
        chunk = self.posts[start:start + self.page]
        shown = [{k: v for k, v in post.items() if k != "text"} for post in chunk]
        more = start + self.page < len(self.posts)
        following = str(start + self.page) if more else None
        return {"posts": shown, "next_cursor": self.cursor if self.cursor is not None else following}

    def add(self, alias, title, published=True):
        post = {"id": "p%d" % (len(self.posts) + 1), "alias": alias, "title": title, "published": published, "url": ""}
        post["url"] = self.url(post) if published else ""
        self.posts.append(post)
        return post

    def _fake_create(self, args):
        post = self.add(args["alias"], args["title"], published=False)
        post["text"] = args["text"]
        return {"id": self.new_id or post["id"]}

    def _fake_publish(self, args):
        post = next(p for p in self.posts if p["id"] == args["post_id"])
        post["published"], post["url"] = True, self.url(post)
        return {"url": post["url"]} if self.url_on_publish else {}
