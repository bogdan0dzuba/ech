"""Адаптер Telegram: поддельный Telegram (функция-транспорт), без сети и без настоящего токена."""

import base64
import hashlib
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
    TelegramApi,
    TelegramConfig,
    TelegramPublisher,
)

TOKEN = "123456789:" + "Ab_-" * 9  # 36 символов после двоеточия
SECRET = "server-secret-for-idempotency-0123456789"  # отдельный секрет сервера, не токен бота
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


def text_for(key=KEY, template=TEMPLATE, url=URL):
    return tp.render_variant(template, url, key, SECRET)


TEXT = text_for()


def make(script=(), store=None, notify=None, clock=None, fake=None, keys=(KEY,), chat=CHAT):
    fake = fake or FakeTelegram(script)
    api = TelegramApi(TelegramConfig(TOKEN), fake.transport)
    store = store or InMemoryStore()
    for key in keys:
        store.add(key)  # строки создает импорт, адаптер их не создает
    clock = clock or Clock()
    return fake, store, clock, TelegramPublisher(api, store, chat, SECRET, notify=notify, clock=clock)


def send(pub, key=KEY, text=None):
    return pub.claim_and_send(key, text if text is not None else text_for(key), URL)


# ---------- инварианты (ARCHITECTURE.md, «Тесты на инварианты») ----------


def test_invariant1_timeout_after_accept_one_post_and_no_auto_retry():
    alerts = []
    fake, store, clock, pub = make(["accept_then_timeout"], notify=alerts.append)
    first = send(pub)
    assert first.status == UNKNOWN and first.sent
    assert len(fake.posts) == 1
    for _ in range(3):  # сколько ни вызывай, повторной отправки нет
        again = send(pub)
        assert again.skipped and not again.sent and again.status == UNKNOWN
    assert len(fake.calls) == 1 and len(fake.posts) == 1
    assert len(alerts) == 1 and KEY in alerts[0] and "unknown" in alerts[0]
    # сверка подсказывает, но состояние не меняет
    fake.updates = fake.channel_updates()
    hint = pub.reconcile(KEY)
    assert hint.state == "found" and hint.message_ids == (100,)
    assert store.get(KEY).status == UNKNOWN
    assert send(pub).skipped and len(fake.posts) == 1
    # решает человек: «вышло»
    assert store.resolve(KEY, PUBLISHED, "owner", clock(), external_id="100")
    assert store.get(KEY).status == PUBLISHED and store.get(KEY).decided_by == "owner"
    assert send(pub).skipped and len(fake.posts) == 1


def test_invariant1b_502_after_send_is_unknown_not_failed():
    fake, store, _, pub = make(["accept_then_502"])
    assert send(pub).status == UNKNOWN
    assert len(fake.posts) == 1 and store.get(KEY).status == UNKNOWN


def test_invariant2_database_failure_right_after_send_never_resends():
    """finish падает один раз после успешной отправки; повтор задачи с той же попыткой не дает второго поста."""

    class FlakyStore(InMemoryStore):
        broken = True

        def finish(self, key, attempt_id, status, now, **fields):
            if self.broken and status == PUBLISHED:
                self.broken = False
                raise RuntimeError("база недоступна")
            return super().finish(key, attempt_id, status, now, **fields)

    alerts = []
    store = FlakyStore()
    fake, _, clock, pub = make(store=store, notify=alerts.append)
    attempt = store.claim(KEY, clock(), CHAT)
    first = pub.publish(attempt, TEXT, URL)
    assert first.status == UNKNOWN and first.sent and first.message_id == 100  # сбой не выброшен и не принят за успех
    assert len(fake.posts) == 1 and len(alerts) == 1 and "100" in alerts[0]
    again = pub.publish(attempt, TEXT, URL)  # задача повторилась с той же попыткой
    assert again.skipped and not again.sent and len(fake.calls) == 1 and len(fake.posts) == 1
    assert store.get(KEY).status == PUBLISHING  # строку переведет в unknown проверка зависших
    clock.now += 601
    assert pub.recover_stale() == [KEY] and store.get(KEY).status == UNKNOWN
    assert send(pub).skipped and len(fake.posts) == 1


def test_attempt_is_single_use_even_when_the_publisher_loop_passes_it_twice():
    fake, store, clock, pub = make()
    attempt = store.claim(KEY, clock(), CHAT)
    assert pub.publish(attempt, TEXT, URL).status == PUBLISHED
    assert pub.publish(attempt, TEXT, URL).skipped
    assert len(fake.posts) == 1


def test_begin_send_failure_means_nothing_was_sent():
    class NoBegin(InMemoryStore):
        broken = True

        def begin_send(self, key, attempt_id, now):
            if self.broken:
                self.broken = False
                raise RuntimeError("база недоступна")
            return super().begin_send(key, attempt_id, now)

    fake, store, clock, pub = make(store=NoBegin())
    attempt = store.claim(KEY, clock(), CHAT)
    result = pub.publish(attempt, TEXT, URL)
    assert result.skipped and not result.sent and fake.calls == []
    assert store.get(KEY).status == PUBLISHING
    clock.now += 601
    assert pub.recover_stale() == [] and store.get(KEY).status == PENDING  # отметки не было: поста быть не может
    assert send(pub).status == PUBLISHED and len(fake.posts) == 1


def test_process_crash_between_telegram_call_and_record_never_resends():
    class CrashingStore(InMemoryStore):
        def finish(self, key, attempt_id, status, now, **fields):
            raise KeyboardInterrupt  # процесс убит: исключение не Exception, наружу уходит

    store = CrashingStore()
    fake, _, clock, pub = make(store=store)
    with pytest.raises(KeyboardInterrupt):
        send(pub)
    assert len(fake.posts) == 1 and store.get(KEY).status == PUBLISHING
    assert send(pub).skipped and len(fake.calls) == 1
    clock.now += 601
    assert pub.recover_stale() == [KEY]
    assert send(pub).skipped and len(fake.posts) == 1


def test_invariant3_two_publishers_at_once_one_post():
    store = InMemoryStore()
    store.add(KEY)
    fake = FakeTelegram()
    fake.delay = 0.05
    pubs = [make(store=store, fake=fake)[3] for _ in range(8)]
    barrier, results = threading.Barrier(len(pubs)), []

    def run(p):
        barrier.wait()
        results.append(send(p))

    threads = [threading.Thread(target=run, args=(p,)) for p in pubs]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(fake.posts) == 1 and len(fake.calls) == 1
    assert sum(1 for r in results if r.sent) == 1 and sum(1 for r in results if r.skipped) == len(pubs) - 1
    assert store.get(KEY).status == PUBLISHED


def test_invariant4_failed_is_not_retried_by_itself_manual_retry_one_post():
    alerts = []
    fake, store, _, pub = make(["400"], notify=alerts.append)
    assert send(pub).status == FAILED
    assert send(pub).skipped and len(fake.calls) == 1
    assert len(alerts) == 1 and "failed" in alerts[0]
    assert store.retry_failed(KEY, "owner")
    assert send(pub).status == PUBLISHED
    assert len(fake.posts) == 1
    assert send(pub).skipped and len(fake.posts) == 1


def test_invariant5_unknown_resolved_as_not_published_allows_exactly_one_new_post():
    fake, store, clock, pub = make(["500_before_accept"])
    assert send(pub).status == UNKNOWN and len(fake.posts) == 0  # 5xx без приема: всё равно unknown
    assert send(pub).skipped
    assert store.resolve(KEY, PENDING, "owner", clock())
    assert send(pub).status == PUBLISHED and len(fake.posts) == 1
    assert send(pub).skipped and len(fake.posts) == 1


def test_invariant8_429_at_most_three_tries_then_failed():
    alerts = []
    fake, store, clock, pub = make(["429", "429", "429", "ok"], notify=alerts.append)
    r1 = send(pub)
    assert r1.status == PENDING and store.get(KEY).next_attempt_at == clock.now + 7  # пауза из retry_after
    assert send(pub).skipped and len(fake.calls) == 1  # раньше срока не вызывает
    clock.now += 8
    assert send(pub).status == PENDING
    clock.now += 8
    r3 = send(pub)
    assert r3.status == FAILED and len(fake.calls) == 3 and len(fake.posts) == 0
    clock.now += 100
    assert send(pub).skipped and len(fake.calls) == 3
    assert len(alerts) == 1


def test_connection_not_established_is_retried_like_429():
    fake, store, clock, pub = make(["connect_error", "ok"])
    assert send(pub).status == PENDING and len(fake.posts) == 0
    clock.now += 61
    assert send(pub).status == PUBLISHED and len(fake.posts) == 1


@pytest.mark.parametrize("mode", ["html_502", "redirect", "ok_no_id", "500_before_accept", "accept_then_timeout"])
def test_unclear_answers_are_unknown(mode):
    fake, store, _, pub = make([mode])
    assert send(pub).status == UNKNOWN
    assert send(pub).skipped and len(fake.calls) == 1


def test_connection_failure_reports_sent_false_but_429_reports_sent_true():
    fake, store, clock, pub = make(["connect_error", "429"])
    assert send(pub).sent is False
    clock.now += 61
    assert send(pub).sent is True  # запрос дошел до Telegram, отказ по лимиту


# ---------- что уходит в канал: ровно согласованный вариант (раздел 14) ----------


def test_sent_text_is_the_approved_variant_unchanged_and_sha_is_reported():
    fake, store, _, pub = make()
    result = send(pub)
    plain, entities = tp.prepare_text(TEXT)
    assert result.status == PUBLISHED and result.text_sha256 == hashlib.sha256(TEXT.encode()).hexdigest()
    sent = fake.payloads[0]
    assert sent["text"] == plain and "**" not in sent["text"]  # звездочки разметки в канал не выходят
    assert "Как выбрать кухню: таблица размеров" in sent["text"] and "- расчет прохода" in sent["text"]
    assert sent["entities"] == entities == [{"type": "bold", "offset": 0, "length": 35}]
    assert set(sent) == {"chat_id", "text", "entities", "link_preview_options"}  # parse_mode не задается
    assert fake.paths == ["/bot%s/sendMessage" % TOKEN]


def test_link_preview_is_pinned_to_the_article_not_to_a_domain_in_the_text():
    template = TEMPLATE.replace("Размеры модулей", "Сравните с konkurent.ru и размеры модулей")
    text = text_for(template=template)
    assert text.index("konkurent.ru") < text.index("example.ru")  # чужой домен стоит в тексте раньше ссылки
    fake, *_, pub = make()
    send(pub, text=text)
    link = tp.article_link(URL, tp.idempotency_token(KEY, SECRET))
    assert fake.payloads[0]["link_preview_options"] == {"url": link}


def test_foreign_link_with_our_token_does_not_hijack_the_preview():
    token = tp.idempotency_token(KEY, SECRET)
    evil = "https://evil.example/?utm_content=" + token
    template = "Смотрите " + evil + " " + "слова " * 40 + "{{article_url}}"
    fake, *_, pub = make()
    send(pub, text=text_for(template=template))
    assert fake.payloads[0]["link_preview_options"] == {"url": tp.article_link(URL, token)}


def test_check_keys_are_refused_by_the_production_adapter():
    key = "echo-check-1-tg"
    fake, store, _, pub = make(keys=(key,))
    assert send(pub, key=key).status == FAILED and fake.calls == []
    fake2, store2, _, pub2 = make(keys=(key,))
    pub2._allow_check_keys = True  # как в подклассе ручной проверки
    assert send(pub2, key=key).status == PUBLISHED


def test_bold_offsets_count_utf16_units():
    template = "😀 **жирный** " + "и обычный текст " * 14 + "{{article_url}}"
    plain, entities = tp.prepare_text(text_for(template=template))
    assert plain.startswith("😀 жирный") and entities == [{"type": "bold", "offset": 3, "length": 6}]


def test_too_long_variant_is_failed_without_call_and_never_truncated():
    template = TEMPLATE.replace("Размеры модулей", "Размеры модулей " + "и еще слова " * 80)
    text = text_for(template=template)
    assert tp.tg_len(text) > tp.MAX_TEXT
    alerts = []
    fake, store, _, pub = make(notify=alerts.append)
    result = send(pub, text=text)
    assert result.status == FAILED and not result.sent and fake.calls == [] and len(alerts) == 1
    assert "вне предела" in result.reason and result.text_sha256 == hashlib.sha256(text.encode()).hexdigest()


def test_limits_are_measured_without_markup_in_utf16_units():
    body = "а" * 700  # ссылка с метками тоже входит в длину (14.1)
    ok = "**" + "б" * 20 + "**" + body + " {{article_url}}"
    plain, _ = tp.prepare_text(text_for(template=ok))
    assert tp.tg_len(plain) <= tp.MAX_TEXT  # звездочки разметки не считаются
    emoji = "😀" * 480 + " {{article_url}}"  # 960 единиц UTF-16 и ссылка
    with pytest.raises(tp.PostError):
        tp.prepare_text(text_for(template=emoji))


def test_too_short_variant_is_failed_without_call():
    fake, store, _, pub = make()
    result = send(pub, text=text_for(template="Коротко: {{article_url}}"))
    assert result.status == FAILED and fake.calls == []


@pytest.mark.parametrize(
    "template",
    [
        "**не закрыто " + "слова " * 40 + "{{article_url}}",
        "**" + "\n" + "**" + "слова " * 40 + "{{article_url}}",
        "текст\u202eперевернуть " + "слова " * 40 + "{{article_url}}",
        "текст\u2028разделитель " + "слова " * 40 + "{{article_url}}",
        "текст\x07звонок " + "слова " * 40 + "{{article_url}}",
    ],
)
def test_bad_markup_or_control_characters_are_failed_without_call(template):
    fake, store, _, pub = make()
    assert send(pub, text=text_for(template=template)).status == FAILED and fake.calls == []


def test_lone_surrogate_does_not_leave_the_row_in_publishing():
    fake, store, _, pub = make()
    bad = text_for(template="слова " * 40 + "\ud800 {{article_url}}")
    result = send(pub, text=bad)
    assert result.status == FAILED and fake.calls == [] and store.get(KEY).status == FAILED


def test_preview_is_pinned_to_the_exact_link_even_with_punctuation_after_it():
    link = tp.article_link(URL, tp.idempotency_token(KEY, SECRET))
    for tail in (").", ".", ",", "!"):
        template = "Читать (" + "слова " * 40 + "{{article_url}}" + tail
        fake, *_, pub = make()
        send(pub, text=text_for(template=template))
        assert fake.payloads[0]["link_preview_options"] == {"url": link}


def test_url_with_empty_query_is_rejected():
    with pytest.raises(tp.PostError):
        tp.article_link("https://a.ru/x?", tp.idempotency_token(KEY, SECRET))


def test_channel_name_case_does_not_matter_for_the_pinned_channel():
    store = InMemoryStore()
    fake, _, clock, pub_a = make(["429", "ok"], store=store, chat="@Echo_Channel")
    assert send(pub_a).status == PENDING
    clock.now += 8
    _, _, _, pub_b = make(store=store, fake=fake, clock=clock, chat="@echo_channel")
    assert send(pub_b).status == PUBLISHED


def test_soft_hyphen_and_zero_width_space_are_allowed_but_bidi_is_named():
    ok = text_for(template="сло\u00adва\u200b " * 30 + "{{article_url}}")
    assert tp.prepare_text(ok)[0].startswith("сло\u00adва\u200b")
    fake, store, _, pub = make()
    result = send(pub, text=text_for(template="\u202e" + "слова " * 40 + "{{article_url}}"))
    assert result.status == FAILED and "U+202E" in result.reason and fake.calls == []


def test_zwj_emoji_sequences_are_allowed():
    template = "👨\u200d👩\u200d👧 " + "слова " * 40 + "{{article_url}}"
    assert tp.prepare_text(text_for(template=template))[0].startswith("👨\u200d👩\u200d👧")


def test_text_without_our_token_or_with_foreign_token_is_failed_without_call():
    fake, store, _, pub = make()
    plain = TEXT.split("?")[0] + " " + "слова " * 5  # ссылка без меток и токена
    assert send(pub, text=plain).status == FAILED and fake.calls == []
    store2 = InMemoryStore()
    fake2, _, _, pub2 = make(store=store2)
    assert send(pub2, text=text_for(key="echo-7-43-tg")).status == FAILED and fake2.calls == []  # токен другой статьи


@pytest.mark.parametrize("key", ["echo-7-42", "echo-7-42-vk", "echo-x-1-tg", "7-42-tg", "echo-7-42-tg\n"])
def test_bad_channel_key_is_failed_without_call(key):
    fake, store, _, pub = make(keys=(key,))
    assert send(pub, key=key, text=TEXT).status == FAILED and fake.calls == []


def test_render_variant_needs_exactly_one_mark_and_valid_link():
    for template in ("нет метки", TEMPLATE + " {{article_url}}"):
        with pytest.raises(tp.PostError):
            tp.render_variant(template, URL, KEY, SECRET)
    for url in ("http://a.ru/x", "https://u:p@a.ru/x", "https://a.ru/x#f", "https://a.ru/x?utm_source=x",
                "https://a.ru/x?", "https://[bad/x", ""):
        with pytest.raises(tp.PostError):
            tp.render_variant(TEMPLATE, url, KEY, SECRET)
    token = tp.idempotency_token(KEY, SECRET)
    # адрес без ЧПУ (WordPress ?p=123): метки через & (решение 47)
    assert tp.article_link("https://a.ru/?p=12", token).startswith("https://a.ru/?p=12&utm_source=tg&")
    assert text_for().endswith("%s?utm_source=tg&utm_medium=social&utm_campaign=echo&utm_content=%s" % (URL, token))


def test_idempotency_token_is_24_hex_stable_and_independent_of_bot_token():
    token = tp.idempotency_token(KEY, SECRET)
    assert token == tp.idempotency_token(KEY, SECRET) != tp.idempotency_token("echo-7-43-tg", SECRET)
    assert len(token) == 24 and all(c in "0123456789abcdef" for c in token)
    assert token != tp.idempotency_token(KEY, SECRET + "x")
    assert token != hashlib.sha256(("echo-tg:" + KEY).encode()).hexdigest()[:24]  # без секрета ключ не подобрать
    for bad in ("", "short", None):
        with pytest.raises(tp.PostError):
            tp.idempotency_token(KEY, bad)
    # новый токен бота (после утечки) не меняет токены повтора: сверка старых постов работает
    other = TelegramApi(TelegramConfig("987654321:" + "Zz9_" * 9), FakeTelegram().transport)
    assert TelegramPublisher(other, InMemoryStore(), CHAT, SECRET)._key_secret == SECRET


def test_key_secret_from_env(monkeypatch):
    monkeypatch.delenv("ECHO_MARKER_SECRET", raising=False)
    with pytest.raises(tp.TelegramDisabled):
        tp.key_secret_from_env()
    monkeypatch.setenv("ECHO_MARKER_SECRET", "короткий")
    with pytest.raises(tp.TelegramDisabled):
        tp.key_secret_from_env()
    monkeypatch.setenv("ECHO_MARKER_SECRET", base64.urlsafe_b64encode(b"k" * 32).decode().rstrip("="))
    assert tp.key_secret_from_env() == b"k" * 32
    with pytest.raises(tp.PostError):
        TelegramPublisher(TelegramApi(TelegramConfig(TOKEN), FakeTelegram().transport), InMemoryStore(), CHAT, "x")


# ---------- условия публикации внутри захвата, канал строки ----------


def test_adapter_does_not_create_rows_and_missing_row_is_not_sent():
    fake, store, _, pub = make(keys=())
    result = send(pub)
    assert result.skipped and result.status == "none" and fake.calls == [] and store.get(KEY) is None


def test_publish_requires_an_attempt_already_taken_by_the_publisher():
    fake, store, _, pub = make()
    with pytest.raises(tp.TelegramError):
        pub.publish(store.get(KEY), TEXT, URL)  # строка pending, захвата не было
    assert fake.calls == []


def test_pause_set_before_claim_stops_publication_and_other_client_is_not_affected():
    paused = {"7"}
    store = InMemoryStore(gate=lambda key, rows: key.split("-")[1] not in paused)
    fake, _, _, pub = make(store=store, keys=(KEY, "echo-8-1-tg"))
    assert send(pub).skipped and fake.calls == []
    assert send(pub, key="echo-8-1-tg").status == PUBLISHED
    paused.clear()  # снятие паузы: публикация возобновляется
    assert send(pub).status == PUBLISHED and len(fake.posts) == 2


def test_daily_limit_inside_claim_holds_under_concurrent_publishers():
    keys = ["echo-7-%d-tg" % n for n in range(1, 9)]

    def gate(key, rows):  # предел 1 в сутки на канал клиента 7: считаем строки под тем же замком, что и захват
        return not any(r.status in (PUBLISHING, PUBLISHED, UNKNOWN) for k, r in rows.items() if k != key)

    store = InMemoryStore(gate=gate)
    fake = FakeTelegram()
    fake.delay = 0.03
    pubs = [make(store=store, fake=fake, keys=keys)[3] for _ in keys]
    barrier = threading.Barrier(len(keys))

    def run(p, key):
        barrier.wait()
        send(p, key=key)

    threads = [threading.Thread(target=run, args=(p, k)) for p, k in zip(pubs, keys)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(fake.posts) == 1  # проверка предела вне захвата выпустила бы несколько постов


def test_channel_change_after_unknown_does_not_duplicate_the_post():
    store = InMemoryStore()
    fake, _, clock, pub_a = make(["accept_then_timeout"], store=store)
    assert send(pub_a).status == UNKNOWN and len(fake.posts) == 1
    _, _, _, pub_b = make(store=store, fake=fake, chat="-1009999999999")
    assert store.resolve(KEY, PENDING, "owner", clock())  # человек в новом канале поста не увидел: «не вышло»
    alerts = []
    pub_b._notify = alerts.append
    result = send(pub_b)
    assert result.skipped and len(fake.calls) == 1  # строка привязана к первому каналу
    assert "канал строки другой" in result.reason and len(alerts) == 1  # отказ не молчаливый
    assert store.retry_failed(KEY, "owner") is False  # не failed: канал меняется только после failed


def test_channel_can_change_after_failed_manual_retry():
    store = InMemoryStore()
    fake, _, _, pub_a = make(["400"], store=store)
    assert send(pub_a).status == FAILED
    assert store.retry_failed(KEY, "owner")
    _, _, _, pub_b = make(store=store, fake=fake, chat="-1009999999999")
    assert send(pub_b).status == PUBLISHED and fake.posts[0][1] == "-1009999999999"


@pytest.mark.parametrize("bad", ["", "abc", "@ab", "-100 1", "https://t.me/x", "12345", "-12345", "0", None])
def test_publisher_chat_must_be_a_channel_id_or_name(bad):
    with pytest.raises(tp.TelegramError):
        tp.normalize_chat_id(bad)
    assert tp.normalize_chat_id("@echo_channel") == "@echo_channel"
    assert tp.normalize_chat_id(-1001234567890) == "-1001234567890"
    assert tp.normalize_chat_id("12345", private_ok=True) == "12345"  # чат владельца для оповещений


# ---------- токен бота не попадает в журналы, ошибки и повторы ----------


def test_token_never_in_logs_alerts_reasons_or_repr(caplog):
    caplog.set_level(logging.DEBUG)
    alerts = []
    fake, store, _, pub = make(
        ["403_echo_token", "connect_error"], notify=alerts.append, keys=("echo-1-1-tg", "echo-1-2-tg")
    )
    r = send(pub, key="echo-1-1-tg")
    r2 = send(pub, key="echo-1-2-tg")
    blob = " ".join(
        [
            caplog.text,
            repr(TelegramConfig(TOKEN)),
            str(r),
            str(r2),
            " ".join(alerts),
            str(store.get("echo-1-1-tg")),
            str(store.get("echo-1-2-tg")),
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


# ---------- сверка и решения человека ----------


def test_reconcile_no_data_cases():
    fake, store, _, pub = make(["accept_then_timeout"])
    send(pub)
    assert pub.reconcile(KEY).state == "no_data"  # getUpdates: 409, стоит webhook
    fake.updates = []
    hint = pub.reconcile(KEY)
    assert hint.state == "no_data" and "не доказывает" in hint.note
    fake.updates = [
        {"update_id": 1, "channel_post": {"message_id": 5, "chat": {"id": -100999}, "text": fake.posts[0][2]}}
    ]
    assert pub.reconcile(KEY).state == "no_data"  # токен в чужом канале не считается


def test_reconcile_matches_username_entity_and_flags_duplicates():
    fake, store, _, _ = make()
    link = tp.article_link(URL, tp.idempotency_token(KEY, SECRET))
    pub_named = TelegramPublisher(TelegramApi(TelegramConfig(TOKEN), fake.transport), store, "@Echo_Channel", SECRET)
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


def test_reconcile_does_not_match_a_longer_token_with_the_same_prefix():
    fake, store, _, pub = make()
    token = tp.idempotency_token(KEY, SECRET)
    fake.updates = [
        {
            "update_id": 1,
            "channel_post": {"message_id": 5, "chat": {"id": int(CHAT)}, "text": "?utm_content=" + token + "ab"},
        }
    ]
    assert pub.reconcile(KEY).state == "no_data"


def test_reconcile_reads_updates_without_offset_and_keeps_my_chat_member():
    fake, store, _, pub = make()
    seen = []
    original = fake.transport

    def spy(path, body):
        seen.append(json.loads(body))
        return original(path, body)

    pub._api._transport = spy
    pub.reconcile(KEY)
    assert seen == [{"allowed_updates": ["channel_post", "my_chat_member"], "limit": 100, "timeout": 0}]


def test_reconcile_full_window_says_absence_means_nothing():
    fake, store, _, pub = make()
    fake.updates = [
        {"update_id": i, "channel_post": {"message_id": i, "chat": {"id": 5}, "text": "x"}} for i in range(100)
    ]
    hint = pub.reconcile(KEY)
    assert hint.state == "no_data" and "ничего не значит" in hint.note


def test_resolve_only_from_unknown_and_needs_author():
    fake, store, clock, pub = make(["500_before_accept"], keys=(KEY, "fresh"))
    assert not store.resolve("fresh", PUBLISHED, "owner", clock())  # pending не решается руками
    send(pub)
    with pytest.raises(ValueError):
        store.resolve(KEY, PUBLISHED, "  ", clock())
    with pytest.raises(ValueError):
        store.resolve(KEY, "whatever", "owner", clock())
    assert not store.retry_failed(KEY, "owner")  # unknown не повторяется кнопкой «повторить failed»


def test_resolve_to_pending_gives_full_attempt_budget():
    fake, store, clock, pub = make(["429", "500_before_accept"])
    assert send(pub).status == PENDING and store.get(KEY).attempts == 1
    clock.now += 8
    assert send(pub).status == UNKNOWN
    assert store.resolve(KEY, PENDING, "owner", clock())
    assert store.get(KEY).attempts == 0


def test_stale_result_of_old_attempt_is_not_recorded():
    store = InMemoryStore()
    store.add(KEY)
    old = store.claim(KEY, 1000.0, CHAT)
    assert store.begin_send(KEY, old.attempt_id, 1000.0)
    store.expire_stale(1000.0 + 601)
    assert not store.finish(KEY, old.attempt_id, PUBLISHED, 2000.0, external_id="1")
    assert store.get(KEY).status == UNKNOWN


def test_result_of_stale_attempt_is_not_reported_as_published():
    """unknown по таймауту пришел, пока вызов шел: итог не записан, человек предупрежден, успех не объявлен."""
    alerts = []
    fake, store, clock, pub = make(notify=alerts.append)
    real_send = pub._api.send_message

    def send_and_expire(*args):
        reply = real_send(*args)
        clock.now += 601
        assert pub.recover_stale() == [KEY]  # другой процесс перевел строку в unknown во время вызова
        return reply

    pub._api.send_message = send_and_expire
    result = send(pub)
    assert len(fake.posts) == 1
    assert result.status == UNKNOWN and "не записан" in result.reason and "100" in result.reason
    assert store.get(KEY).status == UNKNOWN
    assert len(alerts) == 2  # от recover_stale и о потерянном итоге


def test_alert_failure_does_not_change_state():
    def broken(text):
        raise RuntimeError("alert down " + TOKEN)

    fake, store, _, pub = make(["400"], notify=broken)
    assert send(pub).status == FAILED and store.get(KEY).status == FAILED


def test_alert_sender_uses_same_api_and_raises_on_refusal():
    fake = FakeTelegram(["400"])
    api = TelegramApi(TelegramConfig(TOKEN), fake.transport)
    sender = tp.alert_sender(api, "555")
    with pytest.raises(tp.TelegramError) as e:
        sender("текст")
    assert TOKEN not in str(e.value)
    sender("текст")
    assert fake.calls[-1] == ("555", "текст")


def test_alert_is_cut_by_utf16_units():
    fake = FakeTelegram()
    sender = tp.alert_sender(TelegramApi(TelegramConfig(TOKEN), fake.transport), "555")
    sender("😀" * 3000)  # 6000 единиц UTF-16
    assert tp.tg_len(fake.calls[-1][1]) <= tp.TEXT_LIMIT


def test_second_add_does_not_reset_state():
    fake, store, _, pub = make()
    send(pub)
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
    secrets.write_text(
        "TELEGRAM_BOT_TOKEN=%s\nTELEGRAM_TEST_CHAT_ID=-1001234567777\nOTHER=1\n" % TOKEN, encoding="utf-8"
    )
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
    assert len(fake.posts) == 1 and fake.posts[0][1] == "-1001234567777"
    assert TOKEN not in out and "published" in out and "no_data" in out


def test_check_without_token_does_not_send(monkeypatch, capsys):
    from echo_api import telegram_check

    for name in telegram_check.NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(telegram_check, "load_secrets", lambda path=None: None)
    assert telegram_check.main(["--yes"], None) == 1
    assert "Не отправлено" in capsys.readouterr().out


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


def test_link_nested_in_a_foreign_address_is_failed_without_call():
    template = "Читайте: https://evil.example/go?to={{article_url}} " + "слова " * 40
    fake, store, _, pub = make()
    assert send(pub, text=text_for(template=template)).status == FAILED and fake.calls == []
    for ok in ("(", "«", '"', "\n"):
        fake, store, _, pub = make()
        assert send(pub, text=text_for(template=ok + "{{article_url}} " + "слова " * 40)).status == PUBLISHED


def test_store_outage_after_send_does_not_raise_from_a_retry():
    class Dead(InMemoryStore):
        down = False

        def get(self, key):
            if self.down:
                raise RuntimeError("база недоступна")
            return super().get(key)

        def begin_send(self, key, attempt_id, now):
            if self.down:
                raise RuntimeError("база недоступна")
            return super().begin_send(key, attempt_id, now)

    store = Dead()
    fake, _, clock, pub = make(store=store)
    attempt = store.claim(KEY, clock(), CHAT)
    assert pub.publish(attempt, TEXT, URL).status == PUBLISHED
    store.down = True
    again = pub.publish(attempt, TEXT, URL)  # база лежит: исключение не выходит, запрос не уходит
    assert again.skipped and len(fake.posts) == 1


def test_never_sent_attempt_goes_back_to_pending_but_sent_one_goes_to_unknown():
    store = InMemoryStore()
    store.add("echo-1-1-tg")
    store.add("echo-1-2-tg")
    a = store.claim("echo-1-1-tg", 1000.0, CHAT)
    b = store.claim("echo-1-2-tg", 1000.0, CHAT)
    assert store.begin_send("echo-1-2-tg", b.attempt_id, 1001.0) and not store.begin_send(
        "echo-1-2-tg", b.attempt_id, 1002.0
    )
    assert store.expire_stale(2000.0) == ["echo-1-2-tg"]
    assert store.get("echo-1-1-tg").status == PENDING and store.get("echo-1-2-tg").status == UNKNOWN
    assert not store.begin_send("echo-1-1-tg", a.attempt_id, 2001.0)  # старая попытка закрыта
