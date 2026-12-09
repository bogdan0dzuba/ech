"""Адаптер Telegram: поддельный Telegram (функция-транспорт), без сети и без настоящего токена."""

import json
import logging
import threading
import time

import pytest

from echo_api import telegram_publisher as tp
from echo_api.telegram_publisher import (
    FAILED,
    PENDING,
    PUBLISHED,
    PUBLISHING,
    UNKNOWN,
    InMemoryStore,
    Post,
    TelegramApi,
    TelegramConfig,
    TelegramPublisher,
)

TOKEN = "123456789:" + "Ab_-" * 9  # 36 символов после двоеточия
CHAT = "-1001234567890"
KEY = "echo-7-42-tg"
POST = Post(
    "Как выбрать кухню: таблица размеров",
    "Размеры модулей, зазоры и проходы в одной таблице.",
    "https://example.ru/kuhni/razmery",
)


class FakeTelegram:
    """Поддельный Bot API. script: исходы вызовов sendMessage по порядку; после него все вызовы принимаются."""

    def __init__(self, script=()):
        self.script = list(script)
        self.posts = []  # то, что реально «вышло» в канал
        self.calls = []  # все вызовы sendMessage: (chat_id, text)
        self.payloads = []
        self.paths = []
        self.updates = None  # None: getUpdates отвечает 409 (стоит webhook); список: ответ
        self.delay = 0.0
        self.lock = threading.Lock()

    def transport(self, path, body):
        self.paths.append(path)
        method = path.rsplit("/", 1)[-1]
        payload = json.loads(body)
        if method == "getUpdates":
            if self.updates is None:
                return self._json(409, {"ok": False, "error_code": 409, "description": "Conflict: webhook is active"})
            return self._json(200, {"ok": True, "result": self.updates})
        assert method == "sendMessage"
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

    def channel_updates(self):
        return [
            {"update_id": i, "channel_post": {"message_id": m, "chat": {"id": int(CHAT), "type": "channel"}, "text": t}}
            for i, (m, c, t) in enumerate(self.posts)
        ]


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


def make(script=(), store=None, notify=None, clock=None, fake=None):
    fake = fake or FakeTelegram(script)
    api = TelegramApi(TelegramConfig(TOKEN), fake.transport)
    store = store or InMemoryStore()
    clock = clock or Clock()
    return fake, store, clock, TelegramPublisher(api, store, CHAT, notify=notify, clock=clock)


# ---------- инварианты (ARCHITECTURE.md, «Тесты на инварианты») ----------


def test_invariant1_timeout_after_accept_one_post_and_no_auto_retry():
    alerts = []
    fake, store, clock, pub = make(["accept_then_timeout"], notify=alerts.append)
    first = pub.publish(KEY, POST)
    assert first.status == UNKNOWN and first.sent
    assert len(fake.posts) == 1
    for _ in range(3):  # сколько ни вызывай, повторной отправки нет
        again = pub.publish(KEY, POST)
        assert again.skipped and not again.sent and again.status == UNKNOWN
    assert len(fake.calls) == 1 and len(fake.posts) == 1
    assert len(alerts) == 1 and KEY in alerts[0] and "unknown" in alerts[0]
    # сверка подсказывает, но состояние не меняет
    fake.updates = fake.channel_updates()
    hint = pub.reconcile(KEY)
    assert hint.state == "found" and hint.message_ids == (100,)
    assert store.get(KEY).status == UNKNOWN
    assert pub.publish(KEY, POST).skipped and len(fake.posts) == 1
    # решает человек: «вышло»
    assert store.resolve(KEY, PUBLISHED, "owner", clock(), external_id="100")
    assert store.get(KEY).status == PUBLISHED and store.get(KEY).decided_by == "owner"
    assert pub.publish(KEY, POST).skipped and len(fake.posts) == 1


def test_invariant1b_502_after_send_is_unknown_not_failed():
    fake, store, _, pub = make(["accept_then_502"])
    assert pub.publish(KEY, POST).status == UNKNOWN
    assert len(fake.posts) == 1 and store.get(KEY).status == UNKNOWN


def test_invariant2_crash_between_telegram_call_and_record_never_resends():
    class CrashingStore(InMemoryStore):
        crash = True

        def finish(self, key, attempt_id, status, now, **fields):
            if self.crash and status == PUBLISHED:
                raise RuntimeError("процесс упал")
            return super().finish(key, attempt_id, status, now, **fields)

    store = CrashingStore()
    fake, _, clock, pub = make(store=store)
    with pytest.raises(RuntimeError):
        pub.publish(KEY, POST)
    assert len(fake.posts) == 1 and store.get(KEY).status == PUBLISHING
    # перезапуск: публикатор не публикует, пока строка в publishing
    assert pub.publish(KEY, POST).skipped and len(fake.calls) == 1
    clock.now += 601  # heartbeat устарел
    assert pub.recover_stale() == [KEY]
    assert store.get(KEY).status == UNKNOWN
    assert pub.publish(KEY, POST).skipped and len(fake.calls) == 1 and len(fake.posts) == 1


def test_invariant3_two_publishers_at_once_one_post():
    store = InMemoryStore()
    fake = FakeTelegram()
    fake.delay = 0.05
    pubs = [make(store=store, fake=fake)[3] for _ in range(8)]
    barrier, results = threading.Barrier(len(pubs)), []

    def run(p):
        barrier.wait()
        results.append(p.publish(KEY, POST))

    threads = [threading.Thread(target=run, args=(p,)) for p in pubs]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(fake.posts) == 1 and len(fake.calls) == 1
    assert sum(1 for r in results if r.sent) == 1 and sum(1 for r in results if r.skipped) == len(pubs) - 1
    assert store.get(KEY).status == PUBLISHED


def test_invariant4_failed_is_not_retried_by_itself_manual_retry_one_post():
    alerts = []
    fake, store, _, pub = make(["400"], notify=alerts.append)
    assert pub.publish(KEY, POST).status == FAILED
    assert pub.publish(KEY, POST).skipped and len(fake.calls) == 1
    assert len(alerts) == 1 and "failed" in alerts[0]
    assert store.retry_failed(KEY, "owner")
    assert pub.publish(KEY, POST).status == PUBLISHED
    assert len(fake.posts) == 1
    assert pub.publish(KEY, POST).skipped and len(fake.posts) == 1


def test_invariant5_unknown_resolved_as_not_published_allows_exactly_one_new_post():
    fake, store, clock, pub = make(["500_before_accept"])
    assert pub.publish(KEY, POST).status == UNKNOWN and len(fake.posts) == 0  # 5xx без приема: всё равно unknown
    assert pub.publish(KEY, POST).skipped
    assert store.resolve(KEY, PENDING, "owner", clock())
    assert pub.publish(KEY, POST).status == PUBLISHED and len(fake.posts) == 1
    assert pub.publish(KEY, POST).skipped and len(fake.posts) == 1


def test_invariant8_429_at_most_three_tries_then_failed():
    alerts = []
    fake, store, clock, pub = make(["429", "429", "429", "ok"], notify=alerts.append)
    r1 = pub.publish(KEY, POST)
    assert r1.status == PENDING and store.get(KEY).next_attempt_at == clock.now + 7  # пауза из retry_after
    assert pub.publish(KEY, POST).skipped and len(fake.calls) == 1  # раньше срока не вызывает
    clock.now += 8
    assert pub.publish(KEY, POST).status == PENDING
    clock.now += 8
    r3 = pub.publish(KEY, POST)
    assert r3.status == FAILED and len(fake.calls) == 3 and len(fake.posts) == 0
    clock.now += 100
    assert pub.publish(KEY, POST).skipped and len(fake.calls) == 3
    assert len(alerts) == 1


def test_connection_not_established_is_retried_like_429():
    fake, store, clock, pub = make(["connect_error", "ok"])
    assert pub.publish(KEY, POST).status == PENDING and len(fake.posts) == 0
    clock.now += 61
    assert pub.publish(KEY, POST).status == PUBLISHED and len(fake.posts) == 1


@pytest.mark.parametrize("mode", ["html_502", "redirect", "ok_no_id", "500_before_accept", "accept_then_timeout"])
def test_unclear_answers_are_unknown(mode):
    fake, store, _, pub = make([mode])
    assert pub.publish(KEY, POST).status == UNKNOWN
    assert pub.publish(KEY, POST).skipped and len(fake.calls) == 1


# ---------- длина и формат ----------


def test_long_text_becomes_short_post_with_link():
    long_summary = ("Очень длинное описание статьи. " * 400) + "конец"
    fake, store, _, pub = make()
    assert pub.publish(KEY, Post("З" * 300, long_summary, POST.url)).status == PUBLISHED
    text = fake.posts[0][2]
    assert tp.tg_len(text) <= tp.POST_LIMIT <= tp.TEXT_LIMIT == 4096
    assert text.endswith("#t=" + tp.idempotency_token(KEY, TOKEN)) and POST.url in text
    assert "конец" not in text  # полный текст не уходит, только короткий пост


def test_length_counted_in_utf16_units_for_emoji():
    text = tp.build_text(Post("Заголовок", "😀" * 2000, POST.url), KEY, TOKEN)
    assert tp.tg_len(text) <= tp.POST_LIMIT
    text.encode("utf-8")  # пара символов не порвана: нет одиночных суррогатов


def test_short_post_kept_whole():
    text = tp.build_text(POST, KEY, TOKEN)
    assert text.startswith(POST.title) and POST.summary in text and POST.url in text


def test_link_and_token_are_never_cut():
    long_url = "https://example.ru/" + "a" * 300
    text = tp.build_text(Post("Т" * 2000, "С" * 2000, long_url), KEY, TOKEN)
    assert text.endswith(long_url + "#t=" + tp.idempotency_token(KEY, TOKEN)) and tp.tg_len(text) <= tp.POST_LIMIT


@pytest.mark.parametrize(
    "post",
    [
        Post("", "x", POST.url),
        Post("Т", "x", "http://example.ru/a"),
        Post("Т", "x", "https://user:pw@example.ru/a"),
        Post("Т", "x", "https://example.ru/a#frag"),
        Post("Т", "x", "https://example.ru/a b"),
        Post("Т", "x", "https://example.ru/" + "a" * 500),
    ],
)
def test_bad_post_is_failed_without_sending(post):
    alerts = []
    fake, store, _, pub = make(notify=alerts.append)
    result = pub.publish(KEY, post)
    assert result.status == FAILED and not result.sent and fake.calls == []
    assert len(alerts) == 1


def test_idempotency_token_is_stable_opaque_and_has_no_client_id():
    token = tp.idempotency_token("echo-7-42-tg", TOKEN)
    assert token == tp.idempotency_token("echo-7-42-tg", TOKEN) != tp.idempotency_token("echo-7-43-tg", TOKEN)
    assert len(token) == 16 and all(c in "0123456789abcdef" for c in token)
    assert "echo" not in token and "-" not in token


def test_request_has_only_chat_and_text_and_goes_to_bot_path():
    fake, *_, pub = make()
    pub.publish(KEY, POST)
    assert fake.payloads == [{"chat_id": CHAT, "text": fake.posts[0][2]}]  # без parse_mode: разметка не разбирается
    assert fake.paths == ["/bot%s/sendMessage" % TOKEN]


# ---------- токен не попадает в журналы, ошибки и повторы ----------


def test_token_never_in_logs_alerts_reasons_or_repr(caplog):
    caplog.set_level(logging.DEBUG)
    alerts = []
    fake, store, _, pub = make(["403_echo_token", "connect_error"], notify=alerts.append)
    r = pub.publish("k1", POST)
    r2 = pub.publish("k2", POST)
    blob = " ".join(
        [
            caplog.text,
            repr(TelegramConfig(TOKEN)),
            str(r),
            str(r2),
            " ".join(alerts),
            str(store.get("k1")),
            str(store.get("k2")),
        ]
    )
    assert TOKEN not in blob and TOKEN.split(":")[1] not in blob
    assert r.status == FAILED and "[токен]" in r.reason


def test_redact_hides_exact_and_token_like_strings():
    assert tp.redact("bot%s/sendMessage" % TOKEN) == "bot[токен]/sendMessage"
    assert TOKEN not in tp.redact("ошибка " + TOKEN, TOKEN)
    assert tp.redact("обычный текст 12:34") == "обычный текст 12:34"


def test_config_from_env(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_ALERT_CHAT_ID", raising=False)
    with pytest.raises(tp.TelegramDisabled):
        TelegramConfig.from_env()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "не-токен")
    with pytest.raises(tp.TelegramDisabled) as e:
        TelegramConfig.from_env()
    assert "не-токен" not in str(e.value)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_ALERT_CHAT_ID", "12345")
    assert TelegramConfig.from_env().alert_chat_id == "12345"
    monkeypatch.setenv("TELEGRAM_ALERT_CHAT_ID", "12 45; drop")
    with pytest.raises(tp.TelegramError):
        TelegramConfig.from_env()


@pytest.mark.parametrize("bad", ["", "abc", "@ab", "-100 1", "https://t.me/x", None])
def test_chat_id_validation(bad):
    with pytest.raises(tp.TelegramError):
        tp.normalize_chat_id(bad)
    assert tp.normalize_chat_id("@echo_channel") == "@echo_channel"
    assert tp.normalize_chat_id(-1001234567890) == "-1001234567890"


# ---------- сверка и решения человека ----------


def test_reconcile_no_data_cases():
    fake, store, _, pub = make(["accept_then_timeout"])
    pub.publish(KEY, POST)
    assert pub.reconcile(KEY).state == "no_data"  # getUpdates: 409, стоит webhook
    fake.updates = []
    hint = pub.reconcile(KEY)
    assert hint.state == "no_data" and "не доказывает" in hint.note
    fake.updates = [
        {"update_id": 1, "channel_post": {"message_id": 5, "chat": {"id": -100999}, "text": fake.posts[0][2]}}
    ]
    assert pub.reconcile(KEY).state == "no_data"  # токен в чужом канале не считается


def test_reconcile_matches_username_entity_and_flags_duplicates():
    fake, store, _, pub = make()
    token = tp.idempotency_token(KEY, TOKEN)
    link = "https://example.ru/a#t=" + token
    pub_named = TelegramPublisher(TelegramApi(TelegramConfig(TOKEN), fake.transport), store, "@Echo_Channel")
    fake.updates = [
        {
            "update_id": 1,
            "channel_post": {
                "message_id": 5,
                "chat": {"id": 1, "username": "echo_channel"},
                "text": "x",
                "entities": [{"type": "text_link", "url": link}],
            },
        },
        {
            "update_id": 2,
            "channel_post": {"message_id": 6, "chat": {"id": 1, "username": "echo_channel"}, "text": link},
        },
    ]
    hint = pub_named.reconcile(KEY)
    assert hint.state == "found" and hint.message_ids == (5, 6) and "дубль" in hint.note


def test_resolve_only_from_unknown_and_needs_author():
    fake, store, clock, pub = make(["500_before_accept"])
    store.add("fresh")
    assert not store.resolve("fresh", PUBLISHED, "owner", clock())  # pending не решается руками
    pub.publish(KEY, POST)
    with pytest.raises(ValueError):
        store.resolve(KEY, PUBLISHED, "  ", clock())
    with pytest.raises(ValueError):
        store.resolve(KEY, "whatever", "owner", clock())
    assert not store.retry_failed(KEY, "owner")  # unknown не повторяется кнопкой «повторить failed»


def test_stale_result_of_old_attempt_is_not_recorded():
    store = InMemoryStore()
    store.add(KEY)
    old = store.claim(KEY, 1000.0)
    store.expire_stale(1000.0 + 601)
    assert not store.finish(KEY, old.attempt_id, PUBLISHED, 2000.0, external_id="1")
    assert store.get(KEY).status == UNKNOWN


def test_alert_failure_does_not_change_state():
    def broken(text):
        raise RuntimeError("alert down " + TOKEN)

    fake, store, _, pub = make(["400"], notify=broken)
    assert pub.publish(KEY, POST).status == FAILED and store.get(KEY).status == FAILED


def test_alert_sender_uses_same_api_and_raises_on_refusal():
    fake = FakeTelegram(["400"])
    api = TelegramApi(TelegramConfig(TOKEN), fake.transport)
    send = tp.alert_sender(api, "555")
    with pytest.raises(tp.TelegramError) as e:
        send("текст")
    assert TOKEN not in str(e.value)
    send("текст")
    assert fake.calls[-1] == ("555", "текст")


def test_second_add_does_not_create_second_row_or_reset_state():
    fake, store, _, pub = make()
    pub.publish(KEY, POST)
    assert store.add(KEY).status == PUBLISHED and len(fake.posts) == 1


# ---------- ручная проверка telegram_check ----------


def test_check_requires_yes_and_does_not_touch_network(monkeypatch, capsys):
    from echo_api import telegram_check

    fake = FakeTelegram()
    api = TelegramApi(TelegramConfig(TOKEN), fake.transport)
    assert telegram_check.main([], api) == 2 and telegram_check.main(["--no"], api) == 2
    assert fake.calls == []


def test_check_posts_one_test_post_to_test_channel_only(monkeypatch, capsys, tmp_path):
    from echo_api import telegram_check

    secrets = tmp_path / "secrets.env"
    secrets.write_text("TELEGRAM_BOT_TOKEN=%s\nTELEGRAM_TEST_CHAT_ID=-100777\nOTHER=1\n" % TOKEN, encoding="utf-8")
    for name in telegram_check.NAMES:
        monkeypatch.delenv(name, raising=False)
    for name in telegram_check.NAMES:
        monkeypatch.setenv(name, "")  # после теста окружение вернется как было
        monkeypatch.delenv(name)
    telegram_check.load_secrets(secrets)  # читает только строки из NAMES, остальное игнорирует
    assert "OTHER" not in __import__("os").environ
    fake = FakeTelegram()
    fake.updates = []
    api = TelegramApi(TelegramConfig(TOKEN), fake.transport)
    assert telegram_check.main(["--yes"], api) == 0
    out = capsys.readouterr().out
    assert len(fake.posts) == 1 and fake.posts[0][1] == "-100777"
    assert TOKEN not in out and "published" in out and "no_data" in out


def test_check_without_token_does_not_send(monkeypatch, capsys):
    from echo_api import telegram_check

    for name in telegram_check.NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(telegram_check, "load_secrets", lambda path=None: None)
    assert telegram_check.main(["--yes"], None) == 1
    assert "Не отправлено" in capsys.readouterr().out


# ---------- замечания проверки кода ----------


def test_malformed_url_is_failed_not_exception():
    alerts = []
    fake, store, _, pub = make(notify=alerts.append)
    result = pub.publish(KEY, Post("Т", "x", "https://[bad/x"))
    assert result.status == FAILED and not result.sent and fake.calls == [] and len(alerts) == 1
    assert pub.publish(KEY, POST).skipped  # строка не зависла в pending: падения по кругу нет


def test_trailing_hash_in_url_is_rejected():
    with pytest.raises(tp.PostError):
        tp.build_text(Post("Т", "x", "https://a.ru/x#"), KEY, TOKEN)


def test_result_of_stale_attempt_is_not_reported_as_published():
    """unknown по таймауту пришел, пока вызов шел: итог не записан, человек предупрежден, успех не объявлен."""
    alerts = []
    store = InMemoryStore()
    fake, _, clock, pub = make(store=store, notify=alerts.append)
    real_send = pub._api.send_message

    def send_and_expire(chat, text):
        reply = real_send(chat, text)
        clock.now += 601
        assert pub.recover_stale() == [KEY]  # другой процесс перевел строку в unknown во время вызова
        return reply

    pub._api.send_message = send_and_expire
    result = pub.publish(KEY, POST)
    assert len(fake.posts) == 1
    assert result.status == UNKNOWN and "не записан" in result.reason and "100" in result.reason
    assert store.get(KEY).status == UNKNOWN
    assert len(alerts) == 2  # от recover_stale и о потерянном итоге


def test_resolve_to_pending_gives_full_attempt_budget():
    fake, store, clock, pub = make(["429", "500_before_accept"])
    assert pub.publish(KEY, POST).status == PENDING and store.get(KEY).attempts == 1
    clock.now += 8
    assert pub.publish(KEY, POST).status == UNKNOWN
    assert store.resolve(KEY, PENDING, "owner", clock())
    assert store.get(KEY).attempts == 0


def test_token_depends_on_secret_and_hides_ids():
    other = tp.idempotency_token(KEY, "987654321:" + "Zz9_" * 9)
    assert other != tp.idempotency_token(KEY, TOKEN)
    # без секрета ключ по хешу не подобрать
    import hashlib

    assert tp.idempotency_token(KEY, TOKEN) != hashlib.sha256(("echo-tg:" + KEY).encode()).hexdigest()[:16]
    with pytest.raises(tp.PostError):
        tp.idempotency_token(KEY, "")


def test_reconcile_full_window_says_absence_means_nothing():
    fake, store, _, pub = make(["accept_then_timeout"])
    pub.publish(KEY, POST)
    fake.updates = [
        {"update_id": i, "channel_post": {"message_id": i, "chat": {"id": 5}, "text": "x"}} for i in range(100)
    ]
    hint = pub.reconcile(KEY)
    assert hint.state == "no_data" and "ничего не значит" in hint.note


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


def test_connection_failure_reports_sent_false_but_429_reports_sent_true():
    fake, store, clock, pub = make(["connect_error", "429"])
    assert pub.publish(KEY, POST).sent is False
    clock.now += 61
    assert pub.publish(KEY, POST).sent is True  # запрос дошел до Telegram, отказ по лимиту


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
