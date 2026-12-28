"""ВКонтакте: только имитация HTTP, без ключей и внешних запросов."""
import threading
from urllib.parse import parse_qs

import httpx
import pytest

from echo_api.publishing import marker
from echo_api.publishing.base import NotSent, NotSentFree, Outgoing, ReconcileError, Rejected, Unknown
from echo_api.publishing.vk_channel import API_URL, VkChannel

SECRET = b"x" * 32
KEY = "echo-1-2-vk"
URL = "https://example.org/article"


def outgoing(**changes):
    fields = dict(key=KEY, channel="vk", slug="article", title="Статья", published_on="2026-12-21",
                  article_url=URL, body="Анонс " + marker.article_link(URL, "vk", marker.token(SECRET, KEY)))
    fields.update(changes)
    return Outgoing(**fields)


def channel(handler, **kwargs):
    return VkChannel(123, "test-token", SECRET, transport=httpx.MockTransport(handler), **kwargs)


def link(key=KEY):
    return marker.article_link(URL, "vk", marker.token(SECRET, key))


def sent_message(body):
    """Текст, который ушел в wall.post."""
    calls = []

    def handler(request):
        calls.append(parse_qs(request.content.decode())["message"][0])
        return httpx.Response(200, json={"response": {"post_id": 42}})

    vk = channel(handler)
    try:
        vk.publish(outgoing(body=body))
    finally:
        vk.close()
    return calls[0]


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
                            "from_group": ["1"], "message": [outgoing().body], "attachments": [link()],
                            "guid": [marker.token(SECRET, KEY)]}
        with pytest.raises(ReconcileError):
            vk.reconcile(outgoing(), attempt_started_at=None, now=None)
    finally:
        vk.close()


@pytest.mark.parametrize(("payload", "status", "error"), [
    ({"error": {"error_code": 5, "error_msg": "test-token"}}, 200, NotSentFree),
    ({"error": {"error_code": 15}}, 200, NotSentFree),
    ({"error": {"error_code": 214}}, 200, NotSent),
    ({"error": {"error_code": 6}}, 200, NotSent),
    ({"error": {"error_code": 1}}, 200, Unknown),
    ({"error": {"error_code": 9}}, 200, Unknown),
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


@pytest.mark.parametrize("code", [100, 222, 15])
def test_refused_article_card_does_not_lose_the_post(code):
    """Картинка статьи под записью (og:image) не принята: записи нет, тот же текст уходит без нее один раз."""
    calls = []

    def handler(request):
        calls.append(parse_qs(request.content.decode()))
        if "attachments" in calls[-1]:
            return httpx.Response(200, json={"error": {"error_code": code}})
        return httpx.Response(200, json={"response": {"post_id": 42}})

    vk = channel(handler)
    try:
        assert vk.publish(outgoing()).external_id == "42"
    finally:
        vk.close()
    assert len(calls) == 2 and {**calls[1], "attachments": [link()]} == calls[0]
    assert vk.ready() == ""


@pytest.mark.parametrize("code", [1, 5, 6, 10, 27, 214])
def test_other_answers_are_not_repeated_without_the_card(code):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, json={"error": {"error_code": code}})

    vk = channel(handler)
    try:
        with pytest.raises((NotSent, Unknown)):
            vk.publish(outgoing())
    finally:
        vk.close()
    assert len(calls) == 1


def test_error_with_a_post_in_the_same_answer_is_not_repeated():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, json={"error": {"error_code": 100}, "response": {"post_id": 42}})

    vk = channel(handler)
    try:
        with pytest.raises(Unknown):
            vk.publish(outgoing())
    finally:
        vk.close()
    assert len(calls) == 1


@pytest.mark.parametrize(("spent", "limits"), [(30, [90.0, 60.0]), (89.5, [90.0])])
def test_repeat_without_the_card_has_only_the_rest_of_the_deadline(monkeypatch, spent, limits):
    clock, seen = [100.0], []
    vk = channel(lambda _: None)
    monkeypatch.setattr("echo_api.publishing.vk_channel.time.monotonic", lambda: clock[0])

    def send(data, deadline):
        seen.append(deadline)
        clock[0] += spent
        return httpx.Response(200, json={"error": {"error_code": 100}})

    monkeypatch.setattr(vk, "_send", send)
    try:
        with pytest.raises(Rejected):
            vk.publish(outgoing())
    finally:
        vk.close()
    assert seen == limits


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


@pytest.mark.parametrize(("body", "expected"), [
    ("**Как посчитать** стоимость: {l}", "Как посчитать стоимость: {l}"),
    ("**Польза**\r\n\r\nЧитать: **{l}**", "Польза\n\nЧитать: {l}"),
])
def test_bold_marks_are_not_sent_to_readers(body, expected):
    assert sent_message(body.format(l=link())) == expected.format(l=link())


def test_length_is_counted_without_marks():
    tail = " " + link()
    body = "**" + "а" * (1500 - len(tail)) + "**" + tail
    assert len(sent_message(body)) == 1500


@pytest.mark.parametrize("body", [
    "Читать: {l}.", "Читать: {l}, это важно", "(подробности {l})", "({l}).", "«статья {l}»", 
    "“статья {l}”", "'статья {l}'", "Уже читали {l}?",
])
def test_punctuation_after_link_is_accepted(body):
    assert sent_message(body.format(l=link())) == body.format(l=link())


@pytest.mark.parametrize("body", [
    "Читать {l}.evil", "Читать {l},x=1", "Читать {l})/path", "Читать {l}?utm_content=other", "Читать {l}:8080",
    "**Польза {l}", "**** {l}", "**две\nстроки** {l}", "ноль \x00 {l}", "наоборот \u202e {l}", "таб\t{l}",
    "разделитель\u2028{l}",
])
def test_bad_text_never_sends(body):
    vk = channel(lambda _: pytest.fail("запрос не должен отправляться"))
    try:
        with pytest.raises(Rejected):
            vk.publish(outgoing(body=body.format(l=link())))
    finally:
        vk.close()


@pytest.mark.parametrize("item", [
    # ссылка собрана именно для этого ключа: отказ дает только проверка формы ключа
    outgoing(key="echo-other-vk", body="Анонс " + link("echo-other-vk")),
    outgoing(key="echo-1-2-tg", body="Анонс " + link("echo-1-2-tg")),
    # вторая копия прилеплена к слову: проверку границ она не задевает, отказ дает только счет ссылок
    outgoing(body="Анонс " + link() + " x" + link()),
])
def test_each_guard_refuses_on_its_own(item):
    vk = channel(lambda _: pytest.fail("запрос не должен отправляться"))
    try:
        with pytest.raises(Rejected):
            vk.publish(item)
    finally:
        vk.close()


@pytest.mark.parametrize("status", [201, 302, 500, 503])
def test_success_body_with_wrong_status_is_unknown_and_not_followed(status):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(status, json={"response": {"post_id": 42}},
                              headers={"location": "https://example.org/elsewhere"})

    vk = channel(handler)
    try:
        with pytest.raises(Unknown):
            vk.publish(outgoing())
        assert len(calls) == 1
    finally:
        vk.close()


def test_client_ignores_environment_and_redirects():
    vk = channel(lambda _: httpx.Response(200))
    try:
        assert vk._client.trust_env is False and vk._client.follow_redirects is False
    finally:
        vk.close()


@pytest.mark.parametrize("code", [100, 200, 219, 220, 222, 224])
def test_refusal_codes_are_rejected(code):
    vk = channel(lambda _: httpx.Response(200, json={"error": {"error_code": code}}))
    try:
        with pytest.raises(Rejected):
            vk.publish(outgoing())
    finally:
        vk.close()


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ConnectTimeout])
def test_no_connection_means_not_sent(failure):
    def handler(request):
        raise failure("test-token", request=request)

    vk = channel(handler)
    try:
        with pytest.raises(NotSent) as caught:
            vk.publish(outgoing())
        assert "test-token" not in str(caught.value)
    finally:
        vk.close()


def test_whole_call_deadline_is_unknown():
    release = threading.Event()

    def handler(_):
        release.wait(10)
        return httpx.Response(200, json={"response": {"post_id": 42}})

    vk = channel(handler, deadline=0.2)
    try:
        with pytest.raises(Unknown, match="срок"):
            vk.publish(outgoing())
    finally:
        release.set()
        vk.close()


@pytest.mark.parametrize("bad", ["[club1|Имя]", "[https://a.example|Имя]", "*id1 (Имя)", "@club1 (Имя)", "@durov"])
def test_mentions_never_get_out(bad):
    vk = channel(lambda _: pytest.fail("запрос ушел"))
    with pytest.raises(Rejected, match="упоминание"):
        vk.publish(outgoing(body="Анонс %s %s" % (bad, link())))


def test_call_fits_adapter_contract_and_access_refusal_stops_the_run():
    from echo_api.publishing.vk_channel import CALL_DEADLINE

    assert CALL_DEADLINE <= 120
    got = []
    vk = channel(lambda _: httpx.Response(200, json={"error": {"error_code": 15}}), on_access_problem=got.append)
    assert vk.ready() == ""
    with pytest.raises(NotSentFree):
        vk.publish(outgoing())
    assert got == ["no_wall_right"] and vk.ready() == "vk_access"
