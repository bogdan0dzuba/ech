"""Threads: только имитация HTTP, без токенов и внешних запросов."""
import threading
from urllib.parse import parse_qs

import httpx
import pytest

from echo_api.publishing import marker
from echo_api.publishing.announce import text_size
from echo_api.publishing.base import NotSent, NotSentFree, Outgoing, ReconcileError, Rejected, Unknown
from echo_api.publishing.threads_channel import MAX_TEXT, ThreadsChannel

SECRET = b"x" * 32
KEY = "echo-1-2-threads"
URL = "https://example.org/blog/article/"
LINK = marker.article_link(URL, "threads", marker.token(SECRET, KEY))
BODY = "**Заголовок**\n\nПольза в двух словах.\n\nЧитать статью: " + LINK
POST_URL = "https://www.threads.net/@echo.ai/post/AbC-1"


def outgoing(**changes):
    fields = dict(key=KEY, channel="threads", slug="article", title="Статья", published_on="2026-12-28",
                  article_url=URL, body=BODY)
    fields.update(changes)
    return Outgoing(**fields)


class Meta:
    """Поддельная площадка: ответы по шагам, все запросы записаны."""

    def __init__(self, **steps):
        self.steps = {"draft": {"id": "500"}, "status": [{"status": "FINISHED"}], "publish": {"id": "900"},
                      "permalink": {"permalink": POST_URL}, **steps}
        self.calls = []

    def __call__(self, request):
        path = request.url.path
        fields = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        assert request.headers["authorization"] == "Bearer test-token"
        assert "test-token" not in str(request.url)
        assert request.url.host == "graph.threads.net" and path.startswith("/v1.0/")
        name = ("publish" if path.endswith("/threads_publish") else "draft" if path.endswith("/threads")
                else "status" if request.url.params.get("fields") == "status" else "permalink")
        self.calls.append((name, path, fields))
        step = self.steps[name]
        if isinstance(step, list):
            step = step.pop(0) if len(step) > 1 else step[0]
        if isinstance(step, Exception):
            raise step
        if callable(step):
            return step(request)
        status, payload = step if isinstance(step, tuple) else (200, step)
        return httpx.Response(status, json=payload)

    def names(self):
        return [c[0] for c in self.calls]


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def publish(meta, item=None, **kwargs):
    clock = Clock()
    ch = ThreadsChannel("77", "echo.ai", "test-token", SECRET, transport=httpx.MockTransport(meta), clock=clock,
                        sleep=clock.sleep, **kwargs)
    try:
        return ch.publish(item or outgoing())
    finally:
        ch.close()


def error(code, status=400, **more):
    return status, {"error": {"code": code, "message": "test-token", **more}}


def test_link_leaves_text_and_becomes_a_card():
    meta = Meta()
    post = publish(meta)
    assert (post.external_id, post.url) == ("900", "https://www.threads.com/@echo.ai/post/AbC-1")
    assert meta.names() == ["draft", "status", "publish", "permalink"]
    assert meta.calls[0] == ("draft", "/v1.0/77/threads", {
        "media_type": "TEXT", "text": "Заголовок\n\nПольза в двух словах.\n\nЧитать статью", "link_attachment": LINK})
    assert meta.calls[2] == ("publish", "/v1.0/77/threads_publish", {"creation_id": "500"})


def test_link_inside_text_stays_where_it_is():
    body = "Таблица: " + LINK + "\n\nВ ней семь строк."
    meta = Meta()
    publish(meta, outgoing(body=body))
    assert meta.calls[0][2] == {"media_type": "TEXT", "text": body}


def test_limit_counts_text_without_card_and_emoji_as_bytes():
    assert text_size("я" * 10) == 10 and text_size("🚀") == 4
    assert text_size("«Цена» № 5 – 100 ₽…") == 19  # обычные знаки идут по одному
    for emoji in "⭐⏰⌚▶™‼ℹ⬅↗㊗©":
        assert text_size(emoji) == len(emoji.encode()), emoji
    assert MAX_TEXT == 500  # предел площадки
    fits = "я" * (MAX_TEXT - len("\n\nЧитать")) + "\n\nЧитать: " + LINK
    publish(Meta(), outgoing(body=fits))
    for text in ("я" + fits, "🚀" + fits[2:]):
        meta = Meta()
        with pytest.raises(Rejected, match="длина"):
            publish(meta, outgoing(body=text))
        assert meta.calls == []


@pytest.mark.parametrize("body", [
    "Без ссылки", BODY + "&x=1", BODY + "\n" + LINK, "Спасибо @friend за идею\n\n" + LINK, LINK,
    "**непарная\n\n" + LINK,
    "невидимый \u202e знак\n\n" + LINK])
def test_bad_text_never_leaves(body):
    meta = Meta()
    with pytest.raises(Rejected):
        publish(meta, outgoing(body=body))
    assert meta.calls == []


@pytest.mark.parametrize("changes", [{"channel": "vk"}, {"key": "echo-1-2-vk"}])
def test_foreign_row_is_refused(changes):
    meta = Meta()
    with pytest.raises(Rejected):
        publish(meta, outgoing(**changes))
    assert meta.calls == []


@pytest.mark.parametrize("steps", [
    {"draft": httpx.ReadTimeout("t")}, {"draft": (500, {})}, {"draft": error(1)}, {"draft": error(2, 500)},
    {"draft": error(100, is_transient=True)}, {"draft": {"id": 5}}, {"draft": {}}, {"draft": httpx.ConnectError("c")},
    {"status": [httpx.ReadTimeout("t")]}, {"status": [(502, {})]}, {"status": [{"status": "IN_PROGRESS"}]},
    {"draft": error(4)}, {"draft": error(613, 429)}])
def test_nothing_is_public_before_publish_step_so_retry_is_safe(steps):
    meta = Meta(**steps)
    with pytest.raises(NotSent) as e:
        publish(meta)
    assert not isinstance(e.value, NotSentFree)
    assert "publish" not in meta.names() and "test-token" not in str(e.value)


def test_waits_until_draft_is_ready():
    meta = Meta(status=[{"status": "IN_PROGRESS"}, {"status": "IN_PROGRESS"}, {"status": "FINISHED"}])
    assert publish(meta).external_id == "900"
    assert meta.names().count("status") == 3


def test_late_draft_is_not_published():
    """Заготовка готова, но на выпуск времени не осталось: лучше повтор, чем неизвестный исход."""
    clock = Clock()

    def slow(_request):
        clock.now += 70
        return httpx.Response(200, json={"status": "FINISHED"})

    meta = Meta(status=slow)
    ch = ThreadsChannel("77", "echo.ai", "test-token", SECRET, transport=httpx.MockTransport(meta), clock=clock,
                        sleep=clock.sleep)
    with pytest.raises(NotSent, match="времени"):
        ch.publish(outgoing())
    assert "publish" not in meta.names()


@pytest.mark.parametrize("steps", [{"draft": error(100)}, {"status": [{"status": "ERROR"}]},
                                   {"status": [{"status": "EXPIRED"}]}, {"publish": error(100)}])
def test_refusal_of_the_post(steps):
    with pytest.raises(Rejected):
        publish(Meta(**steps))


@pytest.mark.parametrize("step", [httpx.ReadTimeout("t"), (500, {}), (200, {}), (200, {"id": 9}), error(1),
                                  error(2, 500), error(2),
                                  error(100, is_transient=True), (400, {}), (200, {"id": "1", "error": {}})])
def test_unknown_outcome_only_at_publish_step(step):
    meta = Meta(publish=step)
    with pytest.raises(Unknown):
        publish(meta)
    assert meta.names().count("publish") == 1


@pytest.mark.parametrize(("code", "reason"), [(190, "token_invalid"), (102, "token_invalid"), (10, "no_publish_right"),
                                              (200, "no_publish_right")])
@pytest.mark.parametrize("step", ["draft", "status", "publish"])
def test_access_refusal_keeps_the_row_and_blocks_the_next(code, reason, step):
    seen = []
    meta = Meta(**{step: [error(code)]})
    ch = ThreadsChannel("77", "echo.ai", "test-token", SECRET, transport=httpx.MockTransport(meta),
                        on_access_problem=seen.append, sleep=lambda _s: None)
    assert ch.ready() == "" and ch.target() == "threads:77" and not ch.auto_reconcile
    with pytest.raises(NotSentFree):
        ch.publish(outgoing())
    assert seen == [reason] and ch.ready() == "threads_access"


@pytest.mark.parametrize("step", [httpx.ReadTimeout("t"), (500, {}), error(190), {"permalink": "http://evil.example/@a/post/1"},
                                  {"permalink": "https://evil.example/@a/post/1"}, {"permalink": None}, {"permalink": "https://["}])
def test_post_is_out_even_without_its_address(step):
    post = publish(Meta(permalink=step))
    assert (post.external_id, post.url) == ("900", "https://www.threads.com/@echo.ai")


def test_whole_call_has_a_deadline():
    release = threading.Event()
    ch = ThreadsChannel("77", "echo.ai", "test-token", SECRET, deadline=0.2,
                        transport=httpx.MockTransport(lambda _r: release.wait(5) and None))
    try:
        with pytest.raises(NotSent):
            ch.publish(outgoing())
    finally:
        release.set()


@pytest.mark.parametrize("args", [("", "t"), ("abc", "t"), (77, "t"), ("77", ""), ("77", "a b"), ("77", None)])
def test_bad_access_is_refused_at_once(args):
    with pytest.raises(ValueError):
        ThreadsChannel(args[0], "n", args[1], SECRET)


def test_reconcile_is_for_a_person():
    with pytest.raises(ReconcileError):
        ThreadsChannel("77", "n", "t", SECRET).reconcile(outgoing(), attempt_started_at=None, now=None)


def test_permission_is_asked_again_right_before_the_post():
    meta = Meta(status=[{"status": "IN_PROGRESS"}, {"status": "FINISHED"}])
    with pytest.raises(NotSentFree):
        publish(meta, allowed=lambda: meta.names().count("status") < 2)
    assert "publish" not in meta.names()


@pytest.mark.parametrize("code", [100, 24])
def test_refusal_to_show_draft_status_is_not_a_refusal_of_the_post(code):
    with pytest.raises(NotSent):
        publish(Meta(status=error(code)))


def test_refused_address_does_not_break_the_connection():
    problems = []
    done = publish(Meta(permalink=error(10)), on_access_problem=problems.append)
    assert done.external_id == "900" and problems == []
