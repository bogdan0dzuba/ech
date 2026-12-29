"""Слоты и текст сводки: расписание по Москве, окно, пределы, данные только своего клиента (решение 51)."""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from notify_support import (
    NOW,
    SLOT_10,
    make_article,
    make_chat,
    make_client,
    make_published,
    messages,
)
from sqlalchemy import text

from echo_api.database import session_factory
from echo_api.models import Connection, NotifyMessage
from echo_api.notify import digest
from echo_api.notify.sender import Runner
from echo_api.telegram_publisher import tg_len

pytestmark = pytest.mark.usefixtures("plain_only")


def at(day, hour, minute=0):
    """Время по Москве (UTC+3, без перехода на летнее время) -> UTC."""
    return datetime(2026, 12, day, hour, minute, tzinfo=UTC) - timedelta(hours=3)


def run(tg, moment):
    r = Runner(session_factory(), transport=tg.transport, clock=lambda: moment, sleep=lambda s: None,
               monotonic=lambda: 0.0)
    r.run_once()
    return r.counts


@pytest.fixture
def world(db, bot, tg):
    client, user = make_client(db)
    tg.calls.clear()
    return SimpleNamespace(client=client, user=user)


@pytest.mark.parametrize("frequency,moment,expected", [
    ("daily1", at(10, 10, 5), [at(10, 10)]),
    ("daily1", at(10, 9, 59), []),
    ("daily1", at(10, 13, 0), []),                       # ровно 3 часа: слот уже старый
    ("daily1", at(10, 12, 59), [at(10, 10)]),
    ("daily2", at(10, 18, 30), [at(10, 18)]),
    ("daily2", at(10, 14, 0), []),
    ("daily3", at(10, 9, 1), [at(10, 9)]),
    ("daily3", at(10, 14, 30), [at(10, 14)]),
    ("daily3", at(10, 19, 59), [at(10, 19)]),
    ("daily3", at(10, 22, 0), []),                       # слот 19:00 старше 3 часов
    ("daily3", at(10, 21, 59), [at(10, 19)]),
    ("weekly", at(7, 10, 5), [at(7, 10)]),               # понедельник 7 декабря 2026
    ("weekly", at(10, 10, 5), []),                       # четверг
    ("weekly", at(8, 10, 5), []),
])
def test_due_slots_use_moscow_time(frequency, moment, expected):
    assert digest.due_slots(frequency, moment) == expected


def test_digest_lines_for_all_kinds(world, db, tg):
    chat = make_chat(db, world.client, 1001, kinds=("published", "awaiting", "connections"))
    make_published(db, world.client, "Как выбрать кухню", NOW - timedelta(hours=3), url="https://example.ru/kuhni")
    make_published(db, world.client, "Пост в канал", NOW - timedelta(hours=2), url="https://t.me/c/1/2", channel="tg")
    make_article(db, world.client, "Ждет первая")
    make_article(db, world.client, "Ждет вторая")
    make_article(db, world.client, "Уже согласована", status="approved", approved=True)
    make_article(db, world.client, "Отклонена", status="rejected")
    db.add(Connection(client_id=world.client.id, provider="yandex", provider_uid="1", status="needs_action",
                      reason="refresh_rejected"))
    db.add(Connection(client_id=world.client.id, provider="vk", provider_uid="2", status="active"))
    db.commit()
    run(tg, NOW)
    (row,) = messages(db, chat)
    assert row.status == "sent"
    lines = tg.sent()[0]["text"].split("\n")
    assert lines[0] == "Echo AI: сводка на 10.12 10:00 (МСК)"
    pub1, pub2 = (msk(NOW - timedelta(hours=3)), msk(NOW - timedelta(hours=2)))
    assert lines[1:] == [
        "Опубликована %s: Как выбрать кухню — https://example.ru/kuhni" % pub1,
        "Опубликована (Telegram) %s: Пост в канал — https://t.me/c/1/2" % pub2,
        "Ждут согласования: 2 статьи", "- Ждет первая", "- Ждет вторая",
        "Подключение Яндекса требует действия: войдите заново в кабинете",
        digest.FOOTER,
    ]
    assert row.text == tg.sent()[0]["text"] and len(row.text_sha256) == 64
    assert "<" not in row.text and "*" not in row.text  # без разметки


def test_only_selected_kinds_are_in_the_text(world, db, tg):
    make_chat(db, world.client, 1001, kinds=("awaiting",))
    make_published(db, world.client, "Опубликованная", NOW - timedelta(hours=3))
    make_article(db, world.client, "Ждущая")
    run(tg, NOW)
    text_ = tg.sent()[0]["text"]
    assert "Ждущая" in text_ and "Опубликованная" not in text_


def test_digest_contains_only_own_client_data(world, db, tg):
    other, _ = make_client(db, "Чужой клиент", "other")
    make_chat(db, world.client, 1001, kinds=("published", "awaiting", "connections"))
    make_chat(db, other, 2002, kinds=("published", "awaiting", "connections"))
    make_published(db, world.client, "Своя статья", NOW - timedelta(hours=3), url="https://own.example/a")
    make_published(db, other, "Чужая тайна", NOW - timedelta(hours=3), url="https://secret.example/b")
    make_article(db, other, "Чужая ждет")
    db.add(Connection(client_id=other.id, provider="yandex", provider_uid="9", status="needs_action"))
    db.commit()
    run(tg, NOW)
    by_chat = {call["chat_id"]: call["text"] for call in tg.sent()}
    assert "Своя статья" in by_chat[1001] and "own.example" in by_chat[1001]
    for foreign in ("Чужая тайна", "secret.example", "Чужая ждет", "требует действия"):
        assert foreign not in by_chat[1001]
    assert "Чужая тайна" in by_chat[2002] and "Своя статья" not in by_chat[2002]
    assert "Подключение Яндекса" in by_chat[2002]


def test_empty_digest_is_skipped_not_sent_and_moves_window(world, db, tg):
    chat = make_chat(db, world.client, 1001, kinds=("published",))
    counts = run(tg, NOW)
    (row,) = messages(db, chat)
    assert (row.status, row.text) == ("skipped", "") and counts["slot_skipped"] == 1 and tg.sent() == []
    run(tg, NOW)  # повтор в тот же слот ничего не создает
    assert len(messages(db, chat)) == 1
    # в следующем слоте окно начинается с конца пустой сводки: прежнее содержимое снова не берется
    make_published(db, world.client, "Вышла утром", NOW + timedelta(hours=1))
    run(tg, SLOT_10 + timedelta(days=1, minutes=5))
    row = messages(db, chat)[1]
    assert row.window_from == SLOT_10 and row.status == "sent"
    assert "Вышла утром" in tg.sent()[0]["text"]


def test_slot_older_than_3_hours_is_not_created_and_content_goes_to_next_digest(world, db, tg):
    chat = make_chat(db, world.client, 1001, frequency="daily2", kinds=("published",))
    make_published(db, world.client, "Вышла утром", at(10, 8))
    run(tg, at(10, 13, 30))  # слот 10:00 старше 3 часов, 18:00 еще не наступил
    assert messages(db, chat) == [] and tg.sent() == []
    run(tg, at(10, 18, 5))
    (row,) = messages(db, chat)
    assert row.slot_at == at(10, 18) and row.status == "sent"
    assert "Вышла утром" in tg.sent()[0]["text"]  # пропущенное вошло в следующую сводку, пачкой не слали


def test_new_subscription_window_starts_at_consent(world, db, tg):
    chat = make_chat(db, world.client, 1001, kinds=("published",), consent_at=NOW - timedelta(hours=2))
    # опубликованные берутся из окна, сдвинутого на час (PUBLISHED_LAG): от согласия минус час до слота минус час
    make_published(db, world.client, "До согласия", NOW - timedelta(hours=3, minutes=30))
    make_published(db, world.client, "После согласия", NOW - timedelta(hours=2, minutes=30))
    run(tg, NOW)
    (row,) = messages(db, chat)
    assert row.window_from == NOW - timedelta(hours=2)
    assert "После согласия" in tg.sent()[0]["text"] and "До согласия" not in tg.sent()[0]["text"]


def test_consent_after_the_slot_creates_no_message(world, db, tg):
    make_chat(db, world.client, 1001, kinds=("published",), consent_at=NOW - timedelta(minutes=1))
    make_published(db, world.client, "Вышла", NOW - timedelta(minutes=30))
    run(tg, NOW)
    assert tg.sent() == [] and messages(db) == []


def test_window_is_at_most_8_days(world, db, tg):
    chat = make_chat(db, world.client, 1001, kinds=("published",), consent_at=NOW - timedelta(days=30))
    make_published(db, world.client, "Девять дней назад", SLOT_10 - timedelta(days=9))
    make_published(db, world.client, "Семь дней назад", SLOT_10 - timedelta(days=7))
    run(tg, NOW)
    (row,) = messages(db, chat)
    assert row.window_from == SLOT_10 - timedelta(days=8)
    assert "Семь дней назад" in tg.sent()[0]["text"] and "Девять" not in tg.sent()[0]["text"]


def test_unknown_previous_message_still_moves_window_but_cancelled_does_not(world, db, tg):
    chat = make_chat(db, world.client, 1001, kinds=("published",), consent_at=NOW - timedelta(days=5))
    make_published(db, world.client, "Позавчера", SLOT_10 - timedelta(days=2, hours=1))
    for slot_days, status in ((2, "cancelled"), (1, "unknown")):
        db.execute(text(
            "INSERT INTO notify_message (id, client_id, chat_id, slot_at, window_from, window_to, text, text_sha256, "
            "status, created_at) VALUES (gen_random_uuid(), :c, :ch, :s, :s, :s, 'x', '0', :st, now())"),
            {"c": world.client.id, "ch": chat.id, "s": SLOT_10 - timedelta(days=slot_days), "st": status})
    db.commit()
    run(tg, NOW)
    today = messages(db, chat)[-1]
    assert today.window_from == SLOT_10 - timedelta(days=1)  # конец unknown; cancelled окно не двигает
    assert "Позавчера" not in today.text


def test_long_digest_is_cut_to_4096_with_and_more_line(world, db, tg):
    chat = make_chat(db, world.client, 1001, kinds=("awaiting",))
    for i in range(150):
        make_article(db, world.client, "Статья номер %03d " % i + "очень длинное название " * 5)
    run(tg, NOW)
    body = messages(db, chat)[0].text
    assert tg_len(body) <= 4096 and body == tg.sent()[0]["text"]
    *_, last, footer = body.split("\n")
    assert footer == digest.FOOTER
    shown = body.count("\n- ")
    assert last.startswith("и еще ") and int(last.split()[-1]) == 150 - shown and shown > 20


def test_text_has_no_line_injection_from_titles(world, db, tg):
    make_chat(db, world.client, 1001, kinds=("published",))
    make_published(db, world.client, "Строка\nвторая третья\x07", NOW - timedelta(hours=2))
    run(tg, NOW)
    lines = tg.sent()[0]["text"].split("\n")
    assert len(lines) == 3 and lines[2] == digest.FOOTER
    assert lines[1].startswith("Опубликована %s: Строка вторая третья" % msk(NOW - timedelta(hours=2)))


def msk(moment):
    return moment.astimezone(digest.MSK).strftime("%d.%m %H:%M")


def test_published_late_commit_is_not_lost(world, db, tg):
    """Публикатор записал published_at = 09:58, а зафиксировал строку после того, как слот 10:00 уже создан:
    статья все равно попадает в следующую сводку (окно опубликованных сдвинуто на час), и только в одну."""
    make_chat(db, world.client, 1001, kinds=("published",), frequency="daily2", consent_at=SLOT_10 - timedelta(days=1))
    run(tg, SLOT_10 + timedelta(minutes=1))  # слот 10:00 создан, статьи еще нет
    make_published(db, world.client, "Поздняя фиксация", SLOT_10 - timedelta(minutes=2))
    run(tg, SLOT_10 + timedelta(hours=8, minutes=1))  # слот 18:00
    assert sum("Поздняя фиксация" in m["text"] for m in tg.sent()) == 1


def test_relink_after_unlink_window_starts_at_new_consent(world, db, tg):
    """После отвязки старые сводки чата не тянут окно назад: сводка начинается с нового согласия."""
    chat = make_chat(db, world.client, 1001, kinds=("published",), consent_at=SLOT_10 - timedelta(minutes=30))
    db.add(NotifyMessage(client_id=world.client.id, chat_id=chat.id, slot_at=NOW - timedelta(days=6),
                         window_from=NOW - timedelta(days=7), window_to=NOW - timedelta(days=6), text="x",
                         text_sha256="0" * 64, status="sent"))
    db.commit()
    make_published(db, world.client, "Пока чат был отвязан", NOW - timedelta(days=3))
    run(tg, NOW)
    (row,) = [m for m in messages(db, chat) if m.slot_at == SLOT_10]
    assert row.window_from == SLOT_10 - timedelta(minutes=30) and row.status == "skipped" and tg.sent() == []


def test_clean_strips_bidi_controls_but_keeps_emoji_zwj():
    assert digest.clean("abc‮gpj.exe⁦x‏") == "abcgpj.exex"
    family = "\U0001F468‍\U0001F469‍\U0001F467"
    assert digest.clean("семья " + family) == "семья " + family
