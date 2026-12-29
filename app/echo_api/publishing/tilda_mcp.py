"""Прототип: статья в Поток Тильды через ее MCP-сервер ключом владельца сайта, без браузера (Issue #2073).

Выключен. В боевой публикатор не подключен: LiveSource этот модуль не берет, ключ в базе не хранится. Живой сервер
Тильды не проверен.

Имен инструментов и полей Тильды в коде нет: они приходят профилем (`Profile`), который заполняется по настоящему
ответу `tools/list` (команда `probe` ниже). Перед любой записью профиль сверяется с этим ответом, расхождение это отказ
до записи. Адрес сервера и передача ключа (`Authorization: Bearer`) взяты из сторонних описаний и тоже не проверены.

Порядок одной отправки: список инструментов, полный список записей потока (запись с нашим адресом или заголовком уже
есть: не создаем), черновик, публикация, адрес вышедшей записи. Итог `awaiting`: «вышла» ставит публикатор после живой
проверки страницы. Сбой после создания черновика это `unknown`, повтор вторую запись не создает.

  python -m echo_api.publishing.tilda_mcp probe --zone tilda.cc   (ключ из stdin; только читает список инструментов)
"""
import argparse
import json
import os
import re
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

import httpx

from echo_api import crypto

from . import page_call
from .base import (
    AMBIGUOUS,
    FOUND,
    NOT_FOUND,
    RECONCILE_MIN_DELAY,
    NotSent,
    NotSentFree,
    Outgoing,
    Published,
    Reconciled,
    ReconcileError,
    ReconcileTooEarly,
    Rejected,
    Unknown,
)
from .github_repo import AWAITING
from .marker import sha256_text

SWITCH = "ECHO_TILDA_MCP"
# адрес выбирает только зона из этого списка: ключ не уходит по адресу, введенному человеком
ENDPOINTS = {"tilda.cc": "https://tilda.cc/api/mcp/", "tilda.kz": "https://tilda.kz/api/mcp/"}
PROVIDER = "tilda_mcp"
PROTOCOL = "2025-06-18"
USER_AGENT = "EchoAI-Publisher/1.0"
TOTAL_DEADLINE = 110.0  # секунд на один вызов канала (ARCHITECTURE.md: меньше 2 минут)
WRITE_RESERVE = 40.0  # остаток, без которого черновик не создаем: на публикацию и адрес нужно время
STEP_TIMEOUT = 30.0
MAX_BODY = 4 * 1024 * 1024
MAX_PAGES = 50  # страниц списка; больше: список не дочитан, записи не создаем
MAX_POSTS = 5000
_KEY = re.compile(r"[\x21-\x7e]{16,512}")
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def enabled() -> bool:
    return os.environ.get(SWITCH, "").strip().lower() == "on"


# ---------- ключ владельца сайта ----------

def _field(project_id: str) -> str:
    return "key:" + str(project_id)


def seal_key(key: str, client_id, project_id: str) -> bytes:
    """Шифртекст ключа, привязанный к клиенту и проекту: в чужой строке не читается. Формат ключа Тильды неизвестен,
    поэтому проверка только от пустого ввода, пробелов и переводов строки (они сломали бы заголовок запроса)."""
    if not _KEY.fullmatch(key or ""):
        raise ValueError("ключ Тильды: ожидается строка без пробелов")
    return crypto.encrypt(key, client_id, PROVIDER, _field(project_id))


def open_key(blob: bytes, client_id, project_id: str) -> str:
    return crypto.decrypt(blob, client_id, PROVIDER, _field(project_id))


# ---------- профиль инструментов ----------

@dataclass(frozen=True)
class Profile:
    """Как у сервера называются три действия с Потоком и их поля. `*_args`: наше имя -> имя аргумента инструмента.

    list_args: feed, cursor (cursor можно не задавать); create_args: feed, title, alias, html, по желанию description и
    date; publish_args: post. `*_key`: имена полей в ответах."""
    list_tool: str
    create_tool: str
    publish_tool: str
    list_args: Mapping[str, str]
    create_args: Mapping[str, str]
    publish_args: Mapping[str, str]
    posts_key: str = "posts"
    next_key: str = "next_cursor"
    id_key: str = "id"
    alias_key: str = "alias"
    title_key: str = "title"
    url_key: str = "url"
    published_key: str = "published"

    def __post_init__(self):
        known = ((self.list_args, {"feed"}, {"cursor"}),
                 (self.create_args, {"feed", "title", "alias", "html"}, {"description", "date"}),
                 (self.publish_args, {"post"}, set()))
        if any(not need <= set(args) <= need | optional for args, need, optional in known):
            raise ValueError("профиль Тильды: не заданы обязательные поля или есть незнакомые")


def schema_problem(tools: Mapping[str, dict], profile: Profile) -> str:
    """Пустая строка: инструменты и поля профиля у сервера есть и он не требует того, чего мы не шлем."""
    for name, args in ((profile.list_tool, profile.list_args), (profile.create_tool, profile.create_args),
                       (profile.publish_tool, profile.publish_args)):
        schema = (tools.get(name) or {}).get("inputSchema")
        if not isinstance(schema, dict):
            return name
        properties, required = schema.get("properties") or {}, schema.get("required") or []
        sent = set(args.values())
        always = sent - ({args["cursor"]} if "cursor" in args else set())  # курсор в первом запросе не шлем
        if not isinstance(properties, dict) or not sent <= set(properties) or not set(required) <= always:
            return name
    return ""


# ---------- протокол MCP (Streamable HTTP) ----------

class McpFailure(Exception):
    """code без тел ответов и без ключа; sent: запрос мог быть выполнен сервером."""

    def __init__(self, code: str, sent: bool):
        super().__init__(code)
        self.code, self.sent = code, sent


class McpClient:
    """Один сеанс: initialize при первом обращении, дальше tools/list и tools/call. Перенаправления не выполняются:
    ключ уходит только на адрес своей зоны."""

    def __init__(self, zone: str, key: str, *, transport=None, budget: float = TOTAL_DEADLINE, clock=time.monotonic):
        self._url = ENDPOINTS[zone]
        self._key = key
        self._clock = clock
        self._end = clock() + budget
        self._http = httpx.Client(transport=transport, follow_redirects=False, trust_env=False)
        self._session = ""
        self._ready = False
        self._id = 0

    def __repr__(self):
        return "McpClient(%r, key=***)" % self._url

    def remaining(self) -> float:
        return self._end - self._clock()

    def close(self) -> None:
        self._http.close()

    def _send(self, method: str, params: dict | None, notify: bool = False):
        left = self.remaining()
        if left <= 0:
            raise McpFailure("deadline", sent=False)
        body: dict[str, object] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        if not notify:
            self._id += 1
            body["id"] = self._id
        headers = {"Authorization": "Bearer " + self._key, "Accept": "application/json, text/event-stream",
                   "Accept-Encoding": "identity", "User-Agent": USER_AGENT, "MCP-Protocol-Version": PROTOCOL}
        if self._session:
            headers["Mcp-Session-Id"] = self._session
        try:
            with self._http.stream("POST", self._url, json=body, headers=headers,
                                   timeout=min(STEP_TIMEOUT, left)) as response:
                status = response.status_code
                if status in (401, 403):
                    raise McpFailure("key_rejected", sent=False)
                if status == 429:
                    raise McpFailure("rate_limited", sent=False)
                if status >= 500 or status == 408:
                    raise McpFailure("server", sent=True)
                if status >= 300:
                    raise McpFailure("http_%d" % status, sent=False)
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise McpFailure("compressed_reply", sent=True)
                self._session = response.headers.get("mcp-session-id", self._session)[:200]
                if notify:
                    return None
                return self._reply(response, self._id)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            raise McpFailure("network", sent=False) from None
        except httpx.HTTPError:
            raise McpFailure("no_reply", sent=True) from None

    def _reply(self, response, request_id: int):
        """Ответ на наш запрос из JSON или из потока событий. Размер и общий срок ограничены на каждом куске."""
        stream = response.headers.get("content-type", "").startswith("text/event-stream")
        buffer, size, data = b"", 0, []
        for chunk in response.iter_raw():
            size += len(chunk)
            if size > MAX_BODY:
                raise McpFailure("reply_too_large", sent=True)
            if self.remaining() <= 0:
                raise McpFailure("deadline", sent=True)
            buffer += chunk
            if not stream:
                continue
            *lines, buffer = buffer.split(b"\n")
            for line in lines:
                line = line.rstrip(b"\r")
                if line.startswith(b"data:"):
                    data.append(line[5:].lstrip(b" "))
                elif not line and data:
                    message = _parse(b"\n".join(data))
                    data = []
                    if isinstance(message, dict) and message.get("id") == request_id:
                        return _result(message)
        if not stream:
            message = _parse(buffer)
            if isinstance(message, dict) and message.get("id") == request_id:
                return _result(message)
        raise McpFailure("bad_reply", sent=True)

    def _start(self) -> None:
        if self._ready:
            return
        try:
            self._send("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                      "clientInfo": {"name": "echo-ai-publisher", "version": "1"}})
            self._send("notifications/initialized", None, notify=True)
        except McpFailure as e:
            raise McpFailure(e.code, sent=False) from None  # до инструментов дело не дошло: записи нет
        self._ready = True

    def tools(self) -> dict[str, dict]:
        self._start()
        found: dict[str, dict] = {}
        cursor = None
        for _ in range(MAX_PAGES):
            result = self._send("tools/list", {"cursor": cursor} if cursor else {})
            listed = result.get("tools")
            if not isinstance(listed, list):
                raise McpFailure("bad_reply", sent=False)
            for tool in listed:
                if isinstance(tool, dict) and isinstance(tool.get("name"), str):
                    found[tool["name"]] = tool
            cursor = result.get("nextCursor")
            if not cursor:
                return found
        raise McpFailure("bad_reply", sent=False)

    def call(self, name: str, arguments: dict) -> dict:
        """Данные ответа инструмента: structuredContent или JSON из текстового блока."""
        self._start()
        result = self._send("tools/call", {"name": name, "arguments": arguments})
        if result.get("isError"):
            raise McpFailure("tool_error", sent=True)
        data = result.get("structuredContent")
        if not isinstance(data, dict):
            blocks = result.get("content")
            text = next((b.get("text") for b in blocks if isinstance(b, dict) and b.get("type") == "text"),
                        None) if isinstance(blocks, list) else None
            data = _parse(text.encode("utf-8")) if isinstance(text, str) else None
        if not isinstance(data, dict):
            raise McpFailure("bad_reply", sent=True)
        return data


def _parse(raw: bytes):
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        return None


def _result(message: dict) -> dict:
    error = message.get("error")
    if error is not None:
        code = error.get("code") if isinstance(error, dict) else None
        if code in (-32700, -32600, -32601, -32602):  # запрос не принят к исполнению
            raise McpFailure("request_rejected", sent=False)
        raise McpFailure("server_error", sent=True)
    result = message.get("result")
    if not isinstance(result, dict):
        raise McpFailure("bad_reply", sent=True)
    return result


# ---------- канал ----------

_RETRY = ("network", "rate_limited", "deadline")  # запрос точно не выполнен, повтор допустим


def _code(value: str) -> str:
    return "tilda_mcp:" + value


def _address_of(url: str, slug: str) -> bool:
    """Последняя часть адреса это наш slug или `<id>-<slug>` (как у записей Тильды `/tpost/<id>-<slug>`); номер после
    slug не считается: так выглядит вторая запись с тем же адресом."""
    tail = url.split("?")[0].split("#")[0].rstrip("/").rsplit("/", 1)[-1]
    return tail == slug or bool(re.fullmatch("[A-Za-z0-9]+-" + re.escape(slug), tail))


def _before_write(e: McpFailure):
    """Сбой чтения: на Тильде ничего не появилось. Ключ, адрес и формат чинит человек, сеть и сбой сервера пройдут."""
    if e.code in _RETRY or e.code in ("server", "no_reply"):
        return NotSent(_code(e.code))
    return Rejected(_code(e.code))


@dataclass(frozen=True)
class Post:
    id: str
    alias: str
    title: str
    url: str
    published: bool | None = field(default=None)  # None: сервер не сказал


class TildaMcpChannel:
    """Прослойка к контракту ChannelAdapter. Состояния не хранит, сама не повторяет и не оповещает."""
    platform = "tilda"
    channel = "site"
    auto_reconcile = False  # спорный unknown решает человек, как у браузерного канала Тильды
    supports_media = False  # как MCP Тильды принимает картинки, неизвестно: статья с картинками на канал не уходит

    def __init__(self, key: str, *, zone: str, project_id: str, feed_id: str, public_base: str, profile: Profile,
                 transport=None, budget: float = TOTAL_DEADLINE, clock=time.monotonic):
        """public_base: раздел блога на сайте клиента (ответ «В разделе моего сайта»): чужой хост в ответе это unknown."""
        if not _KEY.fullmatch(key or ""):
            raise ValueError("Тильда: ключ не годится")
        if zone not in ENDPOINTS or not _ID.fullmatch(str(project_id)) or not _ID.fullmatch(str(feed_id)):
            raise ValueError("Тильда: зона, номер проекта или потока не годятся")
        parts = urlsplit(public_base or "")
        if parts.scheme != "https" or not parts.hostname:
            raise ValueError("Тильда: нужен https-адрес блога на сайте")
        self._key, self._zone = key, zone
        self._project, self._feed = str(project_id), str(feed_id)
        self._base, self._host = public_base.rstrip("/") + "/", parts.hostname.lower()
        self._profile = profile
        self._options = {"transport": transport, "budget": budget, "clock": clock}

    def target(self) -> str:
        return "tilda:mcp:%s:%s" % (self._project, self._feed)

    def ready(self) -> str:
        return "" if enabled() else "tilda_mcp_off"

    def close(self) -> None:
        pass

    def _client(self) -> McpClient:
        return McpClient(self._zone, self._key, **self._options)

    def publish(self, item: Outgoing) -> Published:
        if not enabled():
            raise NotSentFree(_code("off"))
        if not item.content_sha256 or sha256_text(item.body) != item.content_sha256:
            raise Rejected(_code("content_hash_mismatch"))
        body = item.body + ("\n" + page_call.as_html(item.call) if item.call else "")
        client = self._client()
        try:
            try:
                if schema_problem(client.tools(), self._profile):
                    raise Rejected(_code("schema_mismatch"))
                posts = self._posts(client)
            except McpFailure as e:
                raise _before_write(e) from None
            if any(self._same(post, item) for post in posts):
                raise Unknown(_code("post_already_exists"))
            if client.remaining() < WRITE_RESERVE:
                raise NotSent(_code("deadline"))
            post_id = self._create(client, item, body)
            url = self._release(client, item, post_id)
            return Published(external_id=post_id, url=url, remote_status=AWAITING)
        finally:
            client.close()

    def _create(self, client: McpClient, item: Outgoing, body: str) -> str:
        args, names = {}, self._profile.create_args
        values = {"feed": self._feed, "title": item.title, "alias": item.slug, "html": body,
                  "description": item.description, "date": item.published_on}
        for ours, theirs in names.items():
            args[theirs] = values[ours]
        try:
            data = client.call(self._profile.create_tool, args)
        except McpFailure as e:
            if not e.sent:
                raise (NotSent if e.code in _RETRY else Rejected)(_code(e.code)) from None
            raise Unknown(_code("create_" + e.code)) from None
        post_id = str(data.get(self._profile.id_key) or "")
        if not _ID.fullmatch(post_id):
            raise Unknown(_code("create_without_id"))
        return post_id

    def _release(self, client: McpClient, item: Outgoing, post_id: str) -> str:
        """Публикует черновик и отдает адрес. Любой сбой здесь unknown: запись в потоке уже есть."""
        try:
            data = client.call(self._profile.publish_tool, {self._profile.publish_args["post"]: post_id})
            url = data.get(self._profile.url_key)
            if not url:
                url = next((p.url for p in self._posts(client) if p.id == post_id), "")
        except McpFailure as e:
            raise Unknown(_code("draft_left_" + e.code)) from None
        url = self._public(url, item.slug)
        if not url:
            raise Unknown(_code("unexpected_url"))
        return url

    def _public(self, url, slug: str) -> str:
        """Адрес записи на сайте клиента: https, его хост, в конце наш slug. Иначе пусто."""
        if not isinstance(url, str) or not url or len(url) > 900:
            return ""
        try:
            full = urljoin(self._base, url)
            parts = urlsplit(full)
            port = parts.port
        except ValueError:
            return ""
        if parts.scheme != "https" or (parts.hostname or "").lower() != self._host or "@" in parts.netloc:
            return ""
        ours = _address_of(parts.path, slug)
        return full if ours and port in (None, 443) and not parts.query and not parts.fragment else ""

    def _posts(self, client: McpClient) -> list[Post]:
        """Все записи потока, черновики тоже. Не дочитали до конца: отказ, «записи нет» из части списка не выводим."""
        p, names = self._profile, self._profile.list_args
        posts: list[Post] = []
        cursor, seen = None, set()
        for _ in range(MAX_PAGES):
            args = {names["feed"]: self._feed}
            if cursor is not None:
                args[names["cursor"]] = cursor
            data = client.call(p.list_tool, args)
            listed = data.get(p.posts_key)
            if not isinstance(listed, list) or not all(isinstance(x, dict) for x in listed):
                raise McpFailure("bad_reply", sent=False)
            for x in listed:
                published = x.get(p.published_key)
                posts.append(Post(str(x.get(p.id_key) or ""), str(x.get(p.alias_key) or ""),
                                  str(x.get(p.title_key) or ""), str(x.get(p.url_key) or ""),
                                  published if isinstance(published, bool) else None))
            cursor = data.get(p.next_key)
            if not cursor:
                return posts
            if "cursor" not in names or not isinstance(cursor, (str, int)) or cursor in seen or len(posts) >= MAX_POSTS:
                break
            seen.add(cursor)
        raise McpFailure("feed_incomplete", sent=False)

    @staticmethod
    def _same(post: Post, item: Outgoing) -> bool:
        """Наш адрес, его вариант с номером или тот же заголовок: вторую запись не создаем, решает человек."""
        alias = re.compile(re.escape(item.slug) + r"(-\d+)?")
        return (bool(alias.fullmatch(post.alias)) or _address_of(post.url, item.slug)
                or post.title.strip().casefold() == item.title.strip().casefold())

    def reconcile(self, item: Outgoing, *, attempt_started_at, now) -> Reconciled:
        if attempt_started_at is None or (now - attempt_started_at).total_seconds() < RECONCILE_MIN_DELAY:
            raise ReconcileTooEarly(_code("too_early"))
        if not enabled():
            raise ReconcileError(_code("off"))
        client = self._client()
        try:
            same = [p for p in self._posts(client) if self._same(p, item)]
        except McpFailure as e:
            raise ReconcileError(_code(e.code)) from None
        finally:
            client.close()
        if not same:
            return Reconciled(NOT_FOUND)
        post = same[0]
        url = self._public(post.url, item.slug)
        if len(same) == 1 and post.alias == item.slug and url and post.published is True:
            return Reconciled(FOUND, Published(external_id=post.id, url=url, remote_status=AWAITING))
        return Reconciled(AMBIGUOUS, detail="draft_or_similar")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m echo_api.publishing.tilda_mcp")
    parser.add_argument("command", choices=["probe"])
    parser.add_argument("--zone", choices=sorted(ENDPOINTS), default="tilda.cc")
    args = parser.parse_args(argv)
    key = sys.stdin.readline().strip()  # не аргумент и не переменная: не видно в списке процессов и истории
    if not _KEY.fullmatch(key):
        print("ключ не принят: ожидается одна строка без пробелов", file=sys.stderr)
        return 2
    client = McpClient(args.zone, key)
    try:
        tools = client.tools()
    except McpFailure as e:
        print("сервер Тильды: " + e.code, file=sys.stderr)
        return 1
    finally:
        client.close()
    shown = [{"name": t["name"], "description": t.get("description"), "inputSchema": t.get("inputSchema")}
             for t in tools.values()]
    print(json.dumps(shown, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
