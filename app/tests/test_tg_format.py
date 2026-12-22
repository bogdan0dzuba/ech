"""Оформление сообщений бота: разметка экранирована, отказ в оформлении не теряет оповещение."""
import dataclasses
import json
from datetime import timedelta

from echo_api import alerts, client_stall, tg_format
from echo_api.config import get_settings
from echo_api.notify import profile
from echo_api.telegram_publisher import TelegramApi, TelegramConfig

TOKEN = "123456:" + "A" * 35


def api(*answers):
    calls = []
    queue = list(answers)

    def transport(path, body, content_type="application/json"):
        calls.append((path.rsplit("/", 1)[1], json.loads(body)))
        status, ok = queue.pop(0) if queue else (200, True)
        return status, json.dumps({"ok": ok, "result": {}, "description": "x"}).encode()

    return TelegramApi(TelegramConfig(TOKEN), transport), calls


def set_origin(monkeypatch, origin):
    changed = dataclasses.replace(get_settings(), app_origin=origin)
    monkeypatch.setattr(tg_format, "get_settings", lambda: changed)
    monkeypatch.setattr(profile, "get_settings", lambda: changed)


def send(text, *answers):
    bot, calls = api(*answers)
    return alerts.send_to("42", text, api_provider=lambda: bot), calls


def test_rich_alert_goes_once_with_button(monkeypatch):
    set_origin(monkeypatch, "https://app.example.test")
    ok, calls = send(tg_format.Alert("простой", "<h3>да</h3>", ("Открыть", "/admin/attention")))
    assert ok and [m for m, _ in calls] == ["sendRichMessage"]
    assert calls[0][1]["rich_message"] == {"html": "<h3>да</h3>"}
    assert calls[0][1]["reply_markup"]["inline_keyboard"][0][0]["url"] == "https://app.example.test/admin/attention"


def test_rejected_rich_alert_falls_back_to_plain_text():
    ok, calls = send(tg_format.Alert("простой", "<h3>да</h3>"), (400, False))
    assert ok and [m for m, _ in calls] == ["sendRichMessage", "sendMessage"]
    assert calls[1][1] == {"chat_id": "42", "text": "простой"}


def test_unknown_outcome_is_not_repeated():
    ok, calls = send(tg_format.Alert("простой", "<h3>да</h3>"), (502, False))
    assert not ok and len(calls) == 1


def test_queue_groups_by_client_escapes_and_marks_missing_site():
    def item(client_id, slug, title):
        return {"client_id": client_id, "slug": slug, "title": title, "who": "client", "hours": 16}

    items = [item("1", "c-75d143c2", "<Сайт>"), item("2", "kuhnimsc", "Яндекс"), item("1", "c-75d143c2", "Пакет")]
    message = client_stall.digest_message(items, frozenset({"1"}))
    assert message.startswith("Очередь на сегодня: 3.")
    assert message.count("c-75d143c2, сайт не добавлен") == 1 and "kuhnimsc, сайт" not in message
    assert message.rich.count("<h4>") == 2 and "&lt;Сайт&gt;" in message.rich and "<Сайт>" not in message.rich


def test_queue_says_how_many_are_not_shown():
    items = [{"client_id": "1", "slug": "a", "title": "Шаг %d" % i, "who": "team", "hours": 1} for i in range(12)]
    message = client_stall.digest_message(items)
    assert "Показаны 10 самых давних, еще пунктов: 2." in message and "Шаг 11" not in message.rich


def test_stall_message_escapes_server_words():
    message = client_stall.message([{"slug": "a", "title": "Шаг", "who": "team", "age": timedelta(hours=30),
                                     "text": "<b>x&y</b>"}], 2)
    assert "&lt;b&gt;x&amp;y&lt;/b&gt;" in message.rich and "<b>x&y</b>" in message


def test_welcome_has_button_only_for_https(monkeypatch):
    set_origin(monkeypatch, "https://app.example.test")
    assert profile.welcome()["reply_markup"] and "app.example.test" not in profile.welcome()["text"]
    set_origin(monkeypatch, "http://localhost:5173")
    assert "reply_markup" not in profile.welcome() and "localhost" in profile.welcome()["text"]
