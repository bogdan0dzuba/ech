"""Тема форум-группы (message_thread_id): привязка, отправка, пропажа темы (решение 54, миграция 0013)."""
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
