"""Уведомления таблицами (слова Кати 29.12.2026): сводка клиенту и приходы на счет уходят sendRichMessage, отказ
Telegram от таблицы заменяется тем же текстом, неясный исход и предел не повторяются вторым сообщением."""
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
import test_bank_income as bi
from notify_support import NOW, fail, make_chat, make_client, make_published, messages
from test_notify_digest import run

from echo_api import ai_probe_limits, ai_probe_runner, alerts, api_errors, deletion_alerts, tg_format

bank, feed = bi.bank, bi.feed  # фикстуры тестов приходов
go, op, BOX = bi.go, bi.op, bi.BOX


@pytest.fixture
def world(db, bot, tg):
    client, user = make_client(db)
    chat = make_chat(db, client, 1001)
    tg.calls.clear()
    return SimpleNamespace(client=client, user=user, chat=chat)


def methods(tg):
    return [method for method, _ in tg.calls if method.startswith("send")]


def publish(db, world, title="Как выбрать кухню", url="https://example.ru/kuhni", ago=3, **kw):
    make_published(db, world.client, title, NOW - timedelta(hours=ago), url=url, **kw)


def test_digest_goes_as_tables_with_links_below(world, db, tg):
    publish(db, world, "Кухни <под> ключ & «цены»")
    run(tg, NOW)
    (row,) = messages(db, world.chat)
    assert row.status == "sent" and methods(tg) == ["sendRichMessage"]
    html = tg.calls[-1][1]["rich_message"]["html"]
    assert html == row.rich
    assert "<h4>Вышли статьи</h4><table bordered striped>" in html
    assert "Кухни &lt;под&gt; ключ &amp; «цены»" in html and "<под>" not in html
    assert '<p>Открыть: <a href="https://example.ru/kuhni">статью</a></p>' in html
    assert "<footer>" in html
    assert "Кухни <под> ключ" in row.text and "<table" not in row.text  # запасной текст без разметки


def test_digest_numbers_links_and_skips_address_that_is_not_http(world, db, tg):
    publish(db, world, "Первая", "https://example.ru/1")
    publish(db, world, "Вторая", "javascript:alert(1)", ago=2, channel="tg")
    run(tg, NOW)
    html = tg.calls[-1][1]["rich_message"]["html"]
    assert '<a href="https://example.ru/1">1</a>' in html and "javascript" not in html
    assert ", Telegram</td>" in html


def test_refused_table_is_sent_once_as_text(world, db, tg):
    publish(db, world)
    tg.on("sendRichMessage", fail(400, "Bad Request: can't parse rich message"))
    counts = run(tg, NOW)
    (row,) = messages(db, world.chat)
    assert methods(tg) == ["sendRichMessage", "sendMessage"]
    assert (row.status, row.rich) == ("sent", None) and counts["table_refused"] == 1
    assert tg.calls[-1][1]["text"] == row.text


@pytest.mark.parametrize("outcome,status", [
    (fail(429, "Too Many Requests", retry_after=30), "pending"),
    ((502, b"bad gateway"), "unknown"),
])
def test_limit_or_unclear_answer_to_table_sends_nothing_else(world, db, tg, outcome, status):
    publish(db, world)
    tg.on("sendRichMessage", outcome)
    run(tg, NOW)
    (row,) = messages(db, world.chat)
    assert methods(tg) == ["sendRichMessage"] and row.status == status and row.rich


def income_calls(tg):
    return [(method, body) for method, body in tg.calls if method.startswith("send")]


def one_income(db, tg, bank):
    go(db, tg, bank)
    bank.ops[BOX] = [op("new")]
    tg.calls.clear()


def test_income_goes_as_table_with_the_sum_on_top(db, tg, bank, feed):
    one_income(db, tg, bank)
    assert go(db, tg, bank)["sent"] == 1
    ((method, body),) = income_calls(tg)
    html = body["rich_message"]["html"]
    assert method == "sendRichMessage" and body["chat_id"] == "777"
    assert html.startswith("<h3>Приход 45 000,00 ₽</h3><table")
    assert "<td>Проект, …2222</td>" in html
    assert "Ромашка" not in html and "Оплата" not in html  # без согласия ни плательщика, ни назначения


def test_income_with_refused_table_goes_as_text(db, tg, bank, feed):
    one_income(db, tg, bank)
    tg.on("sendRichMessage", fail(400, "Bad Request: can't parse rich message"))
    assert go(db, tg, bank)["sent"] == 1
    assert [method for method, _ in income_calls(tg)] == ["sendRichMessage", "sendMessage"]
    assert income_calls(tg)[-1][1]["text"].startswith("Приход: 45 000,00 ₽\n")


@pytest.mark.parametrize("outcome", [fail(429, "Too Many Requests", retry_after=30), (502, b"bad gateway")])
def test_income_limit_or_unclear_answer_is_repeated_by_next_pass_only(db, tg, bank, feed, outcome):
    one_income(db, tg, bank)
    tg.on("sendRichMessage", outcome)
    assert go(db, tg, bank)["sent"] == 0
    assert [method for method, _ in income_calls(tg)] == ["sendRichMessage"]
    assert go(db, tg, bank)["sent"] == 1


def test_deletion_alert_is_a_table_with_the_old_text():
    row = SimpleNamespace(id=uuid.UUID("12345678-0000-0000-0000-000000000000"), status="new", created_at=NOW)
    for kind in deletion_alerts.KINDS:
        said = deletion_alerts.text_for(kind, row)
        assert said.startswith("Echo AI:") and "12345678" in said
        assert "<table" in said.rich and "<td>12345678</td>" in said.rich
        assert said.button == ("Открыть заявки", "/admin/clients#deletion")
        assert ("<td>Остановлено</td>" in said.rich) == (kind in ("submitted", "overdue"))


def test_api_error_alert_is_a_table(monkeypatch):
    said = []
    monkeypatch.setattr(alerts, "send_async", said.append)
    api_errors.ErrorMeter().note("GET", "/api/x/{id}", "KeyError")
    (alert,) = said
    assert isinstance(alert, tg_format.Alert) and "KeyError на GET /api/x/{id}" in alert
    assert "<td>GET /api/x/{id}</td>" in alert.rich


def test_probe_limit_alert_is_a_table():
    said = []
    exc = ai_probe_limits.LimitExceeded("month_total", 100, 250)
    ai_probe_runner._alert_limit(lambda text: said.append(text) or True,
                                 SimpleNamespace(mode="real", system="sys"), exc)
    (alert,) = said
    assert "замер нейросети sys не выполнен" in alert and "<td>sys</td>" in alert.rich
