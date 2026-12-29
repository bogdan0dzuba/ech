"""Тема форум-группы (message_thread_id): привязка, отправка, пропажа темы (решение 55, миграция 0013)."""
import json
from datetime import timedelta

import pytest
from notify_support import (
    BOT,
    NOW,
    fail,
    group_msg,
    make_chat,
    make_client,
    make_published,
    messages,
    post_update,
    reload,
)
from sqlalchemy import select
from test_notify_link import chats, issue, say
from test_notify_sender import run

from echo_api.models import NotifyChat

pytestmark = pytest.mark.usefixtures("plain_only")


def topic_msg(uid, text, thread=42, is_topic=True, chat_id=-1001111, kind="supergroup"):
    data = group_msg(uid, text, chat_id=chat_id, kind=kind)
    data["message"]["message_thread_id"] = thread
    if is_topic:
        data["message"]["is_topic_message"] = True
    return data


def test_start_in_topic_stores_thread_and_replies_in_same_topic(web, db, bot):
    client, user = make_client(db)
    code = issue(db, client, user, "group")
    body = say(post_update(web, topic_msg(1, "/start@%s %s" % (BOT, code), thread=42)))
    assert body["message_thread_id"] == 42 and body["chat_id"] == -1001111 and body["method"] == "sendMessage"
    (chat,) = chats(db)
    assert chat.tg_thread_id == 42


@pytest.mark.parametrize("data", [
    topic_msg(1, "/start@%s CODE" % BOT, thread=99, is_topic=False),  # ответ в цепочке обычной супергруппы
    group_msg(1, "/start@%s CODE" % BOT, chat_id=-1001111, kind="supergroup"),  # общий чат
])
def test_no_topic_means_whole_chat(web, db, bot, data):
    client, user = make_client(db)
    code = issue(db, client, user, "group")
    data["message"]["text"] = data["message"]["text"].replace("CODE", code)
    body = say(post_update(web, data))
    assert "message_thread_id" not in body
    (chat,) = chats(db)
    assert chat.tg_thread_id is None


def test_relink_from_another_topic_moves_binding_without_second_row(web, db, bot):
    client, user = make_client(db)
    say(post_update(web, topic_msg(1, "/start@%s %s" % (BOT, issue(db, client, user, "group")), thread=42)))
    say(post_update(web, topic_msg(2, "/start@%s %s" % (BOT, issue(db, client, user, "group")), thread=77)))
    (chat,) = chats(db)
    assert chat.tg_thread_id == 77


def test_digest_goes_to_the_topic(db, bot, tg):
    client, _ = make_client(db)
    make_chat(db, client, -1001111, chat_type="supergroup", tg_thread_id=42)
    make_published(db, client, "Как выбрать кухню", NOW - timedelta(hours=3))
    tg.calls.clear()
    counts, _ = run(tg)
    (sent,) = tg.sent()
    assert counts["sent"] == 1 and sent["message_thread_id"] == 42 and sent["chat_id"] == -1001111


def test_digest_without_topic_has_no_thread_field(db, bot, tg):
    client, _ = make_client(db)
    make_chat(db, client, -1001111, chat_type="supergroup")
    make_published(db, client, "Как выбрать кухню", NOW - timedelta(hours=3))
    tg.calls.clear()
    run(tg)
    (sent,) = tg.sent()
    assert "message_thread_id" not in sent


def test_deleted_topic_blocks_only_that_binding(db, bot, tg):
    first, _ = make_client(db, "Первый", "a")
    second, _ = make_client(db, "Второй", "b")
    topic = make_chat(db, first, -1001111, chat_type="supergroup", tg_thread_id=42)
    other = make_chat(db, second, -1001111, chat_type="supergroup")
    make_published(db, first, "Как выбрать кухню", NOW - timedelta(hours=3))
    make_published(db, second, "Как выбрать шкаф", NOW - timedelta(hours=3))
    tg.calls.clear()
    original = tg.transport

    def transport(path, body):  # отказ только запросу в тему: порядок отправки двух привязок не важен
        if b"message_thread_id" in body:
            status, data = fail(400, "Bad Request: message thread not found")
            return status, json.dumps(data).encode()
        return original(path, body)

    tg.transport = transport
    run(tg)  # один Telegram-чат: за прогон уходит одна сводка, вторая во втором прогоне
    run(tg)
    assert (reload(db, topic).status, reload(db, topic).status_reason) == ("blocked", "chat_not_found")
    assert reload(db, other).status == "active"  # чужая привязка того же чата жива
    assert [m.status for m in messages(db, topic)] == ["cancelled"]


def test_topic_thread_column_is_nullable_and_queryable(db):
    client, _ = make_client(db)
    chat = make_chat(db, client, -5, chat_type="group")
    assert db.scalar(select(NotifyChat.tg_thread_id).where(NotifyChat.id == chat.id)) is None


def test_stop_in_topic_stops_only_that_topic(web, db, bot):
    first, _ = make_client(db, "Первый", "a")
    second, _ = make_client(db, "Второй", "b")
    a = make_chat(db, first, -1001111, chat_type="supergroup", tg_thread_id=10)
    b = make_chat(db, second, -1001111, chat_type="supergroup", tg_thread_id=20)
    body = say(post_update(web, topic_msg(1, "/stop@%s" % BOT, thread=10)))
    assert body["message_thread_id"] == 10
    assert (reload(db, a).status, reload(db, b).status) == ("stopped", "active")


def test_stop_in_general_stops_every_binding_of_the_chat(web, db, bot):
    first, _ = make_client(db, "Первый", "a")
    second, _ = make_client(db, "Второй", "b")
    a = make_chat(db, first, -1001111, chat_type="supergroup", tg_thread_id=10)
    b = make_chat(db, second, -1001111, chat_type="supergroup")
    say(post_update(web, group_msg(1, "/stop@%s" % BOT, chat_id=-1001111, kind="supergroup")))
    assert (reload(db, a).status, reload(db, b).status) == ("stopped", "stopped")


def test_deleted_topic_blocks_binding(db, bot, tg):
    client, _ = make_client(db)
    chat = make_chat(db, client, -1001111, chat_type="supergroup", tg_thread_id=42)
    make_published(db, client, "Как выбрать кухню", NOW - timedelta(hours=3))
    tg.on("sendMessage", fail(400, "Bad Request: TOPIC_DELETED"))
    run(tg)
    assert (reload(db, chat).status, reload(db, chat).status_reason) == ("blocked", "chat_not_found")


def test_closed_topic_does_not_block_and_digest_arrives_after_reopening(db, bot, tg):
    client, _ = make_client(db)
    chat = make_chat(db, client, -1001111, chat_type="supergroup", tg_thread_id=42)
    make_published(db, client, "Как выбрать кухню", NOW - timedelta(hours=3))
    tg.on("sendMessage", fail(400, "Bad Request: TOPIC_CLOSED"))
    counts, _ = run(tg)
    assert counts["topic_closed"] == 1
    assert reload(db, chat).status == "active" and [m.status for m in messages(db, chat)] == ["cancelled"]
    assert messages(db, chat)[0].error == "topic_closed"
    # тему открыли: следующий слот (через день) несет и статью, не вышедшую в прошлый раз
    tg.calls.clear()
    run(tg, at=NOW + timedelta(days=1))
    (sent,) = tg.sent()
    assert "Как выбрать кухню" in sent["text"] and sent["message_thread_id"] == 42


def test_relinked_binding_is_not_blocked_by_error_of_old_topic(db):
    from echo_api.notify.webhook import block_binding
    client, _ = make_client(db)
    chat = make_chat(db, client, -1001111, chat_type="supergroup", tg_thread_id=77)
    assert block_binding(db, chat.id, "chat_not_found", 42) == 0  # отправляли в тему 42, привязку уже перенесли в 77
    db.commit()
    assert reload(db, chat).status == "active"


def test_stop_in_topic_also_stops_whole_chat_binding_but_not_other_topics(web, db, bot):
    whole, _ = make_client(db, "Общий", "a")
    mine, _ = make_client(db, "Своя тема", "b")
    other, _ = make_client(db, "Другая тема", "c")
    w = make_chat(db, whole, -1001111, chat_type="supergroup")
    m = make_chat(db, mine, -1001111, chat_type="supergroup", tg_thread_id=10)
    o = make_chat(db, other, -1001111, chat_type="supergroup", tg_thread_id=20)
    body = say(post_update(web, topic_msg(1, "/stop@%s" % BOT, thread=10)))
    assert body["message_thread_id"] == 10
    assert (reload(db, w).status, reload(db, m).status, reload(db, o).status) == ("stopped", "stopped", "active")


def test_stop_in_topic_without_bindings_there_hints_about_other_topics(web, db, bot):
    client, _ = make_client(db)
    chat = make_chat(db, client, -1001111, chat_type="supergroup", tg_thread_id=20)
    body = say(post_update(web, topic_msg(1, "/stop@%s" % BOT, thread=10)))
    assert "В этой теме сводок нет" in body["text"] and body["message_thread_id"] == 10
    assert reload(db, chat).status == "active"
    # группа, где вообще нет наших привязок: молчим, как раньше
    assert say(post_update(web, topic_msg(2, "/stop@%s" % BOT, thread=10, chat_id=-1009999))) == {"ok": True}
