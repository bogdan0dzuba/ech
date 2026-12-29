"""Оформление сообщений бота: разметка экранирована, отказ в оформлении не теряет оповещение."""
import dataclasses
import json
from datetime import timedelta

import pytest

from echo_api import alert_sites, alerts, client_progress, client_stall, stall_words, tg_format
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
    monkeypatch.setattr(alert_sites, "get_settings", lambda: changed)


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


def item(slug, title, who="client", hours=16, client_id="1"):
    return {"client_id": client_id, "slug": slug, "title": title, "who": who, "hours": hours}


LINK = "https://app.example.test/admin/clients/%s"


def test_digest_first_whom_to_remind_then_our_work(monkeypatch):
    set_origin(monkeypatch, "https://app.example.test")
    message = client_stall.digest_message([
        item("kuhnimsc", "Назначить тариф", "team", 130), item("kuhnimsc", "Подключить Яндекс", hours=120),
        item("kuhnimsc", "Дать доступ к сайту", hours=50), item("trendum", "Собрать план", "system", 24),
        item("chuikoff", "Подключить Яндекс", hours=300)])
    assert message == """Клиенты: кому напомнить и что сделать нам

Напомнить клиенту: 2
- chuikoff: подключить Яндекс. Ждем: 12 дней.
Открыть: https://app.example.test/admin/clients/1
- kuhnimsc: подключить Яндекс, дать доступ к сайту. Ждем: 5 дней.
Открыть: https://app.example.test/admin/clients/1

Сделать нам: 1
- kuhnimsc: назначить тариф. Стоит: 5 дней.
Открыть: https://app.example.test/admin/clients/1

Доделывает сервер: 1
- trendum: собрать план. Ждем: 1 день.
Открыть: https://app.example.test/admin/clients/1

Весь список: админка, «Клиенты», «Что стоит»."""
    assert '<p>Открыть: <a href="%s">chuikoff</a>, <a href="%s">kuhnimsc</a></p>' % (LINK % 1, LINK % 1) in message.rich
    assert "<td>kuhnimsc</td><td>Подключить Яндекс, дать доступ к сайту</td><td>5 дней</td>" in message.rich
    assert message.button == ("Открыть список клиентов", "/admin/clients?tab=stalls")


def test_digest_skips_empty_part_escapes_and_marks_missing_site():
    message = client_stall.digest_message(
        [item("c-75d143c2", "<Сайт>"), item("kuhnimsc", "Яндекс", client_id="2")], frozenset({"1"}))
    assert message.count("c-75d143c2, сайт не добавлен") == 1 and "kuhnimsc, сайт" not in message
    assert "Сделать нам" not in message + message.rich
    assert "&lt;Сайт&gt;" in message.rich and "<Сайт>" not in message.rich


def test_digest_says_how_many_are_not_shown_and_fits_one_message():
    message = client_stall.digest_message([item("a%d" % i, "Шаг") for i in range(12)])
    assert "Напомнить клиенту: 12" in message and message.count("\n- ") == 10
    assert "И еще клиентов: 2." in message and "И еще клиентов: 2." in message.rich
    long = [item("a%d" % i, "д" * 400, who) for i in range(10) for who in ("client", "team")]
    message = client_stall.digest_message(long)
    assert len(message) <= alerts.MAX_TEXT and "Сделать нам: 10" in message and message.endswith("«Что стоит».")


@pytest.mark.parametrize("hours, words", [(0, "меньше дня"), (24, "1 день"), (71, "2 дня"), (120, "5 дней"),
                                          (11 * 24, "11 дней"), (21 * 24, "21 день"), (112 * 24, "112 дней")])
def test_digest_age_words(hours, words):
    assert client_stall._whole_days(hours) == words


@pytest.mark.parametrize("step, who, code, words", [
    ("yandex", "client", "connect_yandex", "Подключить Яндекс"),
    ("yandex", "client", "pick_counter", "Выбрать счетчик Метрики"),
    ("yandex", "team", "site_setup.expired", "Закончить настройку сайта"),
    ("company", "client", "not_approved", "Подтвердить сведения о компании"),
    ("publish_channel", "client", "publish_action_required.no_access", "Пройти «Подключение блога»"),
    ("publish_channel", "client", "publish_action_required.dns_pending", "Добавить запись домена для блога"),
    ("publish_channel", "team", "publish_team_pending.format_pending", "Подтвердить формат статей"),
    ("publish_channel", "team", "publish_team_pending", "Подключить публикацию на сайт"),
    ("publish_channel", "client", "publish_error.engine_changed", "Уточнить, на чем сделан сайт"),
    ("publish_channel", "client", "publish_developer_pending.no_access",
     "Закончить подключение публикации у помощника"),
    ("published", "team", "restore_hold", "Сверить публикации после восстановления базы"),
    ("published", "team", "work_access", "Вернуть допуск к работе"),
    ("published", "team", "auto_publish_blocked", "Разобраться, почему выпуск не разрешен"),
    ("published", "team", "baseline_unsealed", "Зафиксировать исходный срез сайта"),
    ("published", "team", "approved_no_publication", "Проверить, почему статья не встала в очередь"),
    ("published", "team", "nothing_approved", "Подготовить статью к согласованию"),
    ("company", "client", "none", "Заполнить анкету о компании"),
    ("company", "team", "draft_ready", "Подтвердить сведения о компании"),
    ("company", "client", "draft_gaps", "Дополнить и подтвердить сведения о компании"),
    ("company", "system", "draft_pending", "Дождаться, пока соберутся сведения о компании с сайта"),
    ("company", "team", "draft_unread", "Заполнить сведения о компании: сайт не открылся"),
    ("plan", "client", "not_approved", "Согласовать план месяца"),
    ("plan", "system", "not_approved", "Собрать план месяца"),
    ("progress_failed", "team", "progress_failed", "Починить расчет хода работы")])
def test_stall_is_named_by_what_to_do(step, who, code, words):
    assert stall_words.todo(step, who, code) == words


def test_every_step_has_action_words():
    assert set(stall_words._BY_STEP) == set(client_progress.STEPS)
    assert {step for step, _ in (*stall_words._BY_CODE, *stall_words._BY_WHO)} <= set(client_progress.STEPS)


def test_stall_message_escapes_server_words():
    message = client_stall.message([{"client_id": "1", "slug": "a", "site": "a.ru", "title": "<b>x&y</b>",
                                     "who": "team", "age": timedelta(hours=30), "text": "Причина"}], 2)
    assert "&lt;b&gt;x&amp;y&lt;/b&gt;" in message.rich and "<b>x&y</b>" in message


def test_welcome_has_button_only_for_https(monkeypatch):
    set_origin(monkeypatch, "https://app.example.test")
    assert profile.welcome()["reply_markup"] and "app.example.test" not in profile.welcome()["text"]
    set_origin(monkeypatch, "http://localhost:5173")
    assert "reply_markup" not in profile.welcome() and "localhost" in profile.welcome()["text"]
