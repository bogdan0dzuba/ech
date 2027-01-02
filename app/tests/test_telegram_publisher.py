"""Telegram-канал: правила поста, исходы вызова и транспорт. Поддельный Telegram (функция-транспорт), без сети и без
настоящего токена. Состояния строки, захват и пределы проверяет test_publisher.py на таблице publication."""

import hashlib
import json
import threading
import time

import pytest

from echo_api import telegram_publisher as tp
from echo_api.publishing.base import NotSent, Outgoing, Rejected, Unknown
from echo_api.publishing.channels import TelegramChannel
from echo_api.telegram_publisher import TelegramApi, TelegramConfig

TOKEN = "123456789:" + "Ab_-" * 9  # 36 символов после двоеточия
SECRET = b"server-secret-for-idempotency-0123456789"  # отдельный секрет сервера, не токен бота
CHAT = "-1001234567890"
KEY = "echo-7-42-tg"
URL = "https://example.ru/kuhni/razmery"
TEMPLATE = (
    "**Как выбрать кухню: таблица размеров**\n\n"
    "Размеры модулей, зазоры и проходы собраны в одной таблице: сверьте свою планировку до замера. "
    "Внутри расчет глубины столешницы и ширины прохода между рядами, чтобы кухня не мешала двигаться.\n\n"
    "- таблица размеров модулей\n- расчет прохода\n\n{{article_url}}"
)


class FakeTelegram:
    """Поддельный Bot API. script: исходы вызовов sendMessage по порядку; после него все вызовы принимаются."""

    def __init__(self, script=()):
        self.script = list(script)
        self.posts = []  # то, что реально «вышло» в канал
        self.calls = []  # все вызовы sendMessage: (chat_id, text)
        self.payloads = []
        self.paths = []
        self.delay = 0.0
        self.lock = threading.Lock()

    def transport(self, path, body):
        self.paths.append(path)
        method = path.rsplit("/", 1)[-1]
        payload = json.loads(body)
        assert method == "sendMessage"  # getUpdates не вызывается никогда (сверки нет, решение 810)
        with self.lock:
            self.payloads.append(payload)
            self.calls.append((payload["chat_id"], payload["text"]))
            mode = self.script.pop(0) if self.script else "ok"
        if self.delay:
            time.sleep(self.delay)
        if mode == "connect_error":
            raise tp.NotSent("ConnectionRefusedError")
        if mode == "429":
            return self._json(
                429,
                {
                    "ok": False,
                    "error_code": 429,
                    "description": "Too Many Requests: retry after 7",
                    "parameters": {"retry_after": 7},
                },
            )
        if mode == "400":
            return self._json(400, {"ok": False, "error_code": 400, "description": "Bad Request: chat not found"})
        if mode == "403_echo_token":
            description = "Forbidden: bot %s was kicked" % TOKEN
            return self._json(403, {"ok": False, "error_code": 403, "description": description})
        if mode == "500_before_accept":
            return self._json(500, {"ok": False, "error_code": 500, "description": "Internal Server Error"})
        if mode == "html_502":
            return 502, b"<html>Bad Gateway</html>"
        if mode == "redirect":
            return 302, b""
        if mode == "ok_no_id":
            return self._json(200, {"ok": True, "result": {}})
        message_id = self._accept(payload)
        if mode == "accept_then_timeout":
            raise TimeoutError("timed out")
        if mode == "accept_then_502":
            return 502, b"Bad Gateway"
        return self._json(200, {"ok": True, "result": {"message_id": message_id, "chat": {"id": int(CHAT)}}})

    @staticmethod
    def _json(status, body):
        return status, json.dumps(body).encode()

    def _accept(self, payload):
        with self.lock:
            message_id = 100 + len(self.posts)
            self.posts.append((message_id, payload["chat_id"], payload["text"]))
            return message_id


def text_for(key=KEY, template=TEMPLATE, url=URL):
    return template.replace("{{article_url}}", tp.article_link(url, tp.idempotency_token(key, SECRET)))


TEXT = text_for()
LINK = tp.article_link(URL, tp.idempotency_token(KEY, SECRET))


def make(script=(), chat=CHAT):
    fake = FakeTelegram(script)
    return fake, TelegramChannel(TelegramApi(TelegramConfig(TOKEN), fake.transport), chat, SECRET)


def send(channel, text=None, key=KEY):
    return channel.publish(Outgoing(key=key, channel="tg", slug="razmery", title="Размеры", body=text or text_for(key),
                                    published_on="2026-12-17", article_url=URL))


def refused(text, key=KEY):
    """Пост не принят к отправке: причина, запроса к Telegram не было."""
    fake, channel = make()
    with pytest.raises(Rejected) as e:
        send(channel, text, key)
    assert fake.calls == []
    return str(e.value)


# ---------- исход вызова (ARCHITECTURE.md, «Публикация без дублей») ----------


@pytest.mark.parametrize("mode", ["html_502", "redirect", "ok_no_id", "500_before_accept", "accept_then_timeout",
                                  "accept_then_502"])
def test_unclear_answers_are_unknown(mode):
    fake, channel = make([mode])
    with pytest.raises(Unknown):
        send(channel)
    assert len(fake.calls) == 1  # адаптер сам не повторяет: пост мог выйти


def test_only_a_surely_not_accepted_post_may_be_repeated():
    fake, channel = make(["429", "connect_error"])
    with pytest.raises(NotSent) as e:
        send(channel)
    assert e.value.retry_after == 7 and fake.posts == []  # пауза из ответа Telegram
    with pytest.raises(NotSent):
        send(channel)
    assert send(channel).external_id == "100" and len(fake.posts) == 1


def test_reply_tells_whether_the_request_left():
    api = TelegramApi(TelegramConfig(TOKEN), FakeTelegram(["connect_error", "429"]).transport)
    assert api.send_message(CHAT, "x").sent is False
    assert api.send_message(CHAT, "x").sent is True  # запрос дошел до Telegram, отказ по лимиту


# ---------- что уходит в канал: ровно согласованный вариант (раздел 14) ----------


def test_sent_words_are_the_approved_variant():
    fake, channel = make()
    send(channel)
    plain, entities = tp.prepare_text(TEXT)
    sent = fake.payloads[0]
    assert sent["text"] == plain and "**" not in sent["text"]  # звездочки разметки в канал не выходят
    assert "Как выбрать кухню: таблица размеров" in sent["text"] and "• расчет прохода" in sent["text"]
    assert sent["entities"] == entities == [{"type": "bold", "offset": 0, "length": 35}]
    assert set(sent) == {"chat_id", "text", "entities", "link_preview_options"}  # parse_mode не задается
    assert fake.paths == ["/bot%s/sendMessage" % TOKEN]


def test_link_preview_is_pinned_to_the_article_not_to_a_domain_in_the_text():
    template = TEMPLATE.replace("Размеры модулей", "Сравните с konkurent.ru и размеры модулей")
    text = text_for(template=template)
    assert text.index("konkurent.ru") < text.index("example.ru")  # чужой домен стоит в тексте раньше ссылки
    fake, channel = make()
    send(channel, text)
    assert fake.payloads[0]["link_preview_options"] == {"url": LINK}


def test_foreign_link_with_our_token_does_not_hijack_the_preview():
    token = tp.idempotency_token(KEY, SECRET)
    evil = "https://evil.example/?utm_content=" + token
    template = "Смотрите " + evil + " " + "слова " * 40 + "{{article_url}}"
    fake, channel = make()
    send(channel, text_for(template=template))
    assert fake.payloads[0]["link_preview_options"] == {"url": LINK}


def test_bold_offsets_count_utf16_units():
    template = "😀 **жирный** " + "и обычный текст " * 14 + "{{article_url}}"
    plain, entities = tp.prepare_text(text_for(template=template))
    assert plain.startswith("😀 жирный") and entities == [{"type": "bold", "offset": 3, "length": 6}]


def test_too_long_variant_is_refused_without_call_and_never_truncated():
    text = text_for(template=TEMPLATE.replace("Размеры модулей", "Размеры модулей " + "и еще слова " * 240))
    assert tp.tg_len(text) > tp.MAX_TEXT
    assert "вне предела" in refused(text)


def test_limits_are_measured_without_markup_in_utf16_units():
    link = tp.tg_len(tp.prepare_text(text_for(template="а" * 300 + " {{article_url}}"))[0]) - 301
    body = "а" * (tp.MAX_TEXT - 20 - 1 - link)  # ссылка с метками тоже входит в длину (14.1)
    ok = "**" + "б" * 20 + "**" + body + " {{article_url}}"
    plain, _ = tp.prepare_text(text_for(template=ok))
    assert tp.tg_len(plain) == tp.MAX_TEXT  # звездочки разметки не считаются
    emoji = "😀" * 1430 + " {{article_url}}"  # 2860 единиц UTF-16 и ссылка
    with pytest.raises(tp.PostError):
        tp.prepare_text(text_for(template=emoji))


def test_too_short_variant_is_refused_without_call():
    refused(text_for(template="Коротко: {{article_url}}"))


@pytest.mark.parametrize(
    "template",
    [
        "**не закрыто " + "слова " * 40 + "{{article_url}}",
        "**" + "\n" + "**" + "слова " * 40 + "{{article_url}}",
        "текст\u202eперевернуть " + "слова " * 40 + "{{article_url}}",
        "текст\u2028разделитель " + "слова " * 40 + "{{article_url}}",
        "слова " * 40 + "\ud800 {{article_url}}",  # одиночный суррогат
        "текст\x07звонок " + "слова " * 40 + "{{article_url}}",
    ],
)
def test_bad_markup_or_control_characters_are_refused_without_call(template):
    refused(text_for(template=template))


def test_preview_is_pinned_to_the_exact_link_even_with_punctuation_after_it():
    for tail in (").", ".", ",", "!"):
        template = "Читать (" + "слова " * 40 + "{{article_url}}" + tail
        fake, channel = make()
        send(channel, text_for(template=template))
        assert fake.payloads[0]["link_preview_options"] == {"url": LINK}


def test_soft_hyphen_and_zero_width_space_are_allowed_but_bidi_is_named():
    ok = text_for(template="сло\u00adва\u200b " * 30 + "{{article_url}}")
    assert tp.prepare_text(ok)[0].startswith("сло\u00adва\u200b")
    assert "U+202E" in refused(text_for(template="\u202e" + "слова " * 40 + "{{article_url}}"))


def test_zwj_emoji_sequences_are_allowed():
    template = "👨\u200d👩\u200d👧 " + "слова " * 40 + "{{article_url}}"
    assert tp.prepare_text(text_for(template=template))[0].startswith("👨\u200d👩\u200d👧")


def test_text_without_our_token_or_with_foreign_token_is_refused_without_call():
    refused(TEXT.split("?")[0] + " " + "слова " * 5)  # ссылка без меток и токена
    refused(text_for(key="echo-7-43-tg"))  # токен другой статьи


@pytest.mark.parametrize("key", ["echo-7-42", "echo-7-42-vk", "echo-check-7-42-tg"])
def test_key_of_another_channel_is_refused_without_call(key):
    refused(text_for(key), key)


def test_article_link_needs_a_plain_https_address():
    token = tp.idempotency_token(KEY, SECRET)
    for url in ("http://a.ru/x", "https://u:p@a.ru/x", "https://a.ru/x#f", "https://a.ru/x?utm_source=x",
                "https://a.ru/x?", "https://[bad/x", "https://a.ru/" + "x" * tp.URL_LIMIT, ""):
        with pytest.raises(tp.PostError):
            tp.article_link(url, token)
    with pytest.raises(tp.PostError):
        tp.article_link(URL, token + "0")
    # адрес без ЧПУ (WordPress ?p=123): метки через & (решение 47)
    assert tp.article_link("https://a.ru/?p=12", token).startswith("https://a.ru/?p=12&utm_source=tg&")
    assert LINK == "%s?utm_source=tg&utm_medium=social&utm_campaign=echo&utm_content=%s" % (URL, token)


def test_idempotency_token_is_24_hex_and_stable():
    token = tp.idempotency_token(KEY, SECRET)
    assert token == tp.idempotency_token(KEY, SECRET) != tp.idempotency_token("echo-7-43-tg", SECRET)
    assert len(token) == 24 and all(c in "0123456789abcdef" for c in token)
    assert token != tp.idempotency_token(KEY, SECRET + b"x")
    assert token != hashlib.sha256(("echo-tg:" + KEY).encode()).hexdigest()[:24]  # без секрета ключ не подобрать
    for bad in (b"", b"short", None):
        with pytest.raises(tp.PostError):
            tp.idempotency_token(KEY, bad)


@pytest.mark.parametrize("bad", ["", "abc", "@ab", "-100 1", "https://t.me/x", "12345", "-12345", "0", None])
def test_publisher_chat_must_be_a_channel_id_or_name(bad):
    with pytest.raises(tp.TelegramError):
        make(chat=bad)
    assert make(chat="@Echo_Channel")[1].target() == "@echo_channel"  # имя канала без учета регистра
    assert tp.normalize_chat_id("@Echo_Channel") == "@echo_channel"
    assert tp.normalize_chat_id(-1001234567890) == "-1001234567890"
    assert tp.normalize_chat_id("12345", private_ok=True) == "12345"  # чат команды для оповещений


# ---------- токен бота не попадает в журналы, ошибки и повторы ----------


def test_token_never_in_logs_reasons_or_repr(caplog, capsys):
    caplog.set_level("DEBUG")
    fake, channel = make(["connect_error", "403_echo_token"])
    with pytest.raises(NotSent) as lost:
        send(channel)
    with pytest.raises(Rejected) as kicked:
        send(channel)
    assert "[токен]" in str(kicked.value)
    errors = str(lost.value) + str(kicked.value)
    blob = " ".join([caplog.text, *capsys.readouterr(), repr(TelegramConfig(TOKEN)), errors])
    assert TOKEN.split(":")[1] not in blob


def test_reply_itself_has_no_token():
    """Ответ читают и сводки, и оповещения: токен вырезает сам вызов, а не только канал."""
    reply = TelegramApi(TelegramConfig(TOKEN), FakeTelegram(["403_echo_token"]).transport).send_message(CHAT, "x")
    assert reply.description == "Forbidden: bot [токен] was kicked" and TOKEN not in repr(reply)


def test_redact_hides_exact_and_token_like_strings():
    assert tp.redact("bot%s/sendMessage" % TOKEN) == "bot[токен]/sendMessage"
    assert tp.redact("ошибка короткий-токен", "короткий-токен") == "ошибка [токен]"  # не похож на токен, но он и есть
    assert tp.redact("обычный текст 12:34") == "обычный текст 12:34"


# ---------- настоящий транспорт против локального сервера ----------


@pytest.fixture
def local_server():
    import http.server

    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        mode = "ok"

        def log_message(self, *a):
            pass

        def do_POST(self):
            length = int(self.headers["Content-Length"])
            seen.append((self.path, self.headers["Content-Type"], self.rfile.read(length)))
            if Handler.mode == "slow":
                time.sleep(1.0)
            code, body = {
                "ok": (200, b'{"ok":true,"result":{"message_id":7}}'),
                "404": (404, b'{"ok":false,"error_code":404,"description":"Not Found"}'),
                "redirect": (302, b""),
                "slow": (200, b"{}"),
            }[Handler.mode]
            self.send_response(code)
            if code == 302:
                self.send_header("Location", "http://127.0.0.1:1/")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1], Handler, seen
    server.shutdown()


def test_real_transport_sends_json_post_and_maps_statuses(local_server):
    port, handler, seen = local_server
    api = TelegramApi(TelegramConfig(TOKEN), tp.make_transport("127.0.0.1", port, tls=False))
    reply = api.send_message(CHAT, "текст")
    assert reply.kind == tp.OK and reply.result == {"message_id": 7}
    path, ctype, body = seen[0]
    assert path == "/bot%s/sendMessage" % TOKEN and ctype == "application/json"
    assert json.loads(body) == {"chat_id": CHAT, "text": "текст"}
    handler.mode = "404"
    assert api.send_message(CHAT, "x").kind == tp.REJECTED
    handler.mode = "redirect"  # перенаправление не выполняется: неясный ответ, не успех
    assert api.send_message(CHAT, "x").kind == tp.UNKNOWN_REPLY and len(seen) == 3


def test_real_transport_closed_port_is_not_sent_and_read_timeout_is_unknown(local_server, monkeypatch):
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        closed = sock.getsockname()[1]
    api = TelegramApi(TelegramConfig(TOKEN), tp.make_transport("127.0.0.1", closed, tls=False))
    assert api.send_message(CHAT, "x").kind == tp.RETRY  # соединения нет: запрос точно не ушел
    port, handler, seen = local_server
    handler.mode = "slow"
    monkeypatch.setattr(tp, "READ_TIMEOUT", 0.2)
    api = TelegramApi(TelegramConfig(TOKEN), tp.make_transport("127.0.0.1", port, tls=False))
    reply = api.send_message(CHAT, "x")
    assert reply.kind == tp.UNKNOWN_REPLY and len(seen) == 1  # запрос дошел, ответа нет: unknown


def test_real_transport_total_deadline_stops_a_dripping_server(monkeypatch):
    import http.server

    class Drip(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Length", "100000")
            self.end_headers()
            try:
                for _ in range(100):  # по байту каждые 0.1 с: каждый кусок короче READ_TIMEOUT
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.1)
            except OSError:
                pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Drip)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(tp, "TOTAL_TIMEOUT", 0.5)
    api = TelegramApi(TelegramConfig(TOKEN), tp.make_transport("127.0.0.1", server.server_address[1], tls=False))
    started = time.monotonic()
    reply = api.send_message(CHAT, "x")
    server.shutdown()
    assert reply.kind == tp.UNKNOWN_REPLY and time.monotonic() - started < 3


def test_link_nested_in_a_foreign_address_is_refused_without_call():
    refused(text_for(template="Читайте: https://evil.example/go?to={{article_url}} " + "слова " * 40))
    for ok in ("(", "«", '"', "\n"):
        send(make()[1], text_for(template=ok + "{{article_url}} " + "слова " * 40))


HIDDEN = TEMPLATE.replace("{{article_url}}", "[Читать статью]({{article_url}})")


def test_link_inside_words_is_sent_without_the_address_and_keeps_the_card():
    fake, channel = make()
    send(channel, text_for(template="😀 " + HIDDEN + " **и еще**"))
    sent = fake.payloads[0]
    assert sent["text"].endswith("\n\nЧитать статью и еще") and "http" not in sent["text"]
    units = sent["text"].encode("utf-16-le")
    words = [(e["type"], units[2 * e["offset"]:2 * (e["offset"] + e["length"])].decode("utf-16-le"), e.get("url"))
             for e in sent["entities"]]
    assert words == [("bold", "Как выбрать кухню: таблица размеров", None), ("text_link", "Читать статью", LINK),
                     ("bold", "и еще", None)]
    assert sent["link_preview_options"] == {"url": LINK}


@pytest.mark.parametrize("template", [
    HIDDEN + " {{article_url}}", HIDDEN + "\n\n[Еще раз]({{article_url}})",  # ссылка вторая
    HIDDEN + " https://evil.example/go?to={{article_url}}",  # вторая внутри чужого адреса
    HIDDEN.replace("[Читать", "**[Читать") + "**",  # выделение вокруг ссылки
    HIDDEN.replace("Читать статью", " "), HIDDEN.replace("Читать статью", "\u200b"),
    HIDDEN.replace("Читать статью", "Читать **всю** статью"),
    HIDDEN.replace("({{article_url}})", "({{article_url}}&x=1)"), HIDDEN.replace("]({{", "](https://evil.example/?u={{"),
    HIDDEN.replace("({{article_url}})", "(https://evil.example/)"),  # ссылки статьи нет
])
def test_wrong_link_inside_words_is_refused_without_call(template):
    refused(template.replace("{{article_url}}", LINK))


def test_only_a_leading_dash_becomes_a_list_dot():
    plain, _ = tp.prepare_text("- пункт\nкухня - это комната\n -5 градусов\n-слитно\n" + "слово " * 40)
    assert plain.startswith("• пункт\nкухня - это комната\n -5 градусов\n-слитно\n")


def test_hidden_address_is_not_counted_in_the_length():
    template = "а" * (tp.MAX_TEXT - 14) + " [Читать статью]({{article_url}})"
    plain, _ = tp.prepare_text(text_for(template=template), LINK)
    assert tp.tg_len(plain) == tp.MAX_TEXT
    with pytest.raises(tp.PostError):
        tp.prepare_text(text_for(template="а" + template), LINK)
    with pytest.raises(tp.PostError):  # виден только короткий текст: адрес его не удлиняет
        tp.prepare_text(text_for(template="а" * 150 + " [Читать статью]({{article_url}})"), LINK)
