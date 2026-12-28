"""Тема группы для отчетов: ссылка из Telegram, проверка сообщением в тему (docs/TELEGRAM-NOTIFY.md, «Тема группы»)."""
from datetime import timedelta

import pytest
from notify_support import configure_bot, fail, make_chat
from sqlalchemy import delete, select, update
from test_notify_report import H10, cid, full, rows, run, tgw  # noqa: F401
from test_report_group import reload
from test_site_report import H, chat_of, mine, url  # noqa: F401

from echo_api import report_topic, tg_channel
from echo_api.admin_routes import get_notify_transport
from echo_api.main import app
from echo_api.models import AuditLog, Client, Membership, NotifyChat, PlatformSecret
from echo_api.notify import link

GROUP = -1001234567890
LINK = "https://t.me/c/1234567890/77"


def forum(**extra):
    return 200, {"ok": True, "result": {"id": GROUP, "type": "supergroup", "is_forum": True, **extra}}


def said(thread=77):
    return 200, {"ok": True, "result": {"message_id": 5, "message_thread_id": thread, "is_topic_message": True}}


def put(web, client_id, chat, raw):
    return web.put(url(client_id, "/chats/%s/topic" % chat.id), json={"link": raw}, headers=H)


@pytest.fixture
def group(web, db, mine, tgw):  # noqa: F811
    configure_bot(db, tgw)
    app.dependency_overrides[get_notify_transport] = lambda: tgw.transport
    tgw.calls.clear()
    yield chat_of(db, mine[0], GROUP, chat_type="supergroup", kinds=(link.REPORT_KIND,))
    app.dependency_overrides.pop(get_notify_transport, None)


@pytest.mark.parametrize(("raw", "expected"), [
    (LINK, (GROUP, None, 77)), ("  t.me/c/1234567890/77/  ", (GROUP, None, 77)),
    ("https://t.me/c/1234567890/77/1500", (GROUP, None, 77)), ("https://t.me/Kuhni_Chat/12", (None, "kuhni_chat", 12)),
    ("https://t.me/c/1234567890/1500?thread=77", (GROUP, None, 77)),
    ("https://t.me/c/1234567890/77?single", (GROUP, None, 77)),
    ("https://t.me/c/1234567890", None), ("https://t.me/+AbCdEf", None), ("https://evil.example/c/1234567890/77", None),
    ("https://t.me@evil.example/c/1234567890/77", None), ("ftp://t.me/c/1234567890/77", None),
    ("https://[t.me/c/1/7", None),
    ("https://t.me/c/1234567890/0", None), ("https://t.me/c/1234567890/77?thread=x", None), ("77", None),
    ("https://t.me/c/1234567890/٧٧", None),
])
def test_parse(raw, expected):
    assert report_topic.parse(raw) == expected


@pytest.mark.parametrize(("number", "kind", "expected"), [
    (GROUP, "supergroup", "https://t.me/c/1234567890/1"), (-1234567890, "group", None), (555, "private", None),
])
def test_group_link_exists_only_for_supergroups(web, db, mine, number, kind, expected):  # noqa: F811
    chat_of(db, mine[0], number, chat_type=kind, kinds=(link.REPORT_KIND,))
    assert web.get(url(mine[0])).json()["chats"][0]["url"] == expected


def test_topic_is_proved_by_a_message_and_reports_go_there(web, db, mine, tgw, group):  # noqa: F811
    client_id, _ = mine
    tgw.on("getChat", forum())
    tgw.on("sendMessage", said())
    r = put(web, client_id, group, LINK)
    assert (r.status_code, r.json()) == (200, {"thread_id": 77})
    body, = tgw.sent()
    assert (body["chat_id"], body["message_thread_id"]) == (GROUP, 77) and body["text"].startswith("Отчеты по сайту ")
    assert web.get(url(client_id)).json()["chats"][0]["thread_id"] == 77
    assert web.get(url(client_id)).json()["chats"][0]["url"] == LINK
    log = db.scalars(select(AuditLog).where(AuditLog.action == "notify.topic")).all()
    assert [a.detail for a in log] == [{"topic": True}]
    assert web.post(url(client_id, "/chats/%s/sample" % group.id), headers=H).status_code == 202
    run(tgw)
    assert tgw.sent()[-1]["message_thread_id"] == 77 and rows(db)[0].status == "sent"
    before = len(tgw.calls)
    assert put(web, client_id, group, LINK).json() == {"thread_id": 77}  # та же тема: второго сообщения нет
    assert put(web, client_id, group, "").json() == {"thread_id": None}
    assert len(tgw.calls) == before and reload(db, group).tg_thread_id is None


@pytest.mark.parametrize(("raw", "info", "answer", "code", "error"), [
    ("https://t.me/c/999999999/77", None, None, 409, "topic_other_group"),
    ("https://t.me/other_group/77", forum(username="kuhni"), None, 409, "topic_other_group"),
    (LINK, forum(is_forum=False), None, 409, "no_topics"),
    (LINK, fail(429, "Too Many Requests", retry_after=5), None, 503, "telegram_unavailable"),
    (LINK, fail(401, "Unauthorized"), None, 503, "telegram_unavailable"),
    (LINK, forum(), fail(400, "Bad Request: message thread not found"), 409, "topic_not_found"),
    (LINK, forum(), fail(400, "Bad Request: TOPIC_CLOSED"), 409, "topic_closed"),
    (LINK, forum(), fail(403, "Forbidden: bot was kicked"), 409, "topic_refused"),
    (LINK, forum(), (502, b"bad gateway"), 503, "telegram_unavailable"),
    (LINK, forum(), said(5), 409, "topic_not_found"),
    ("просто текст", None, None, 422, "topic_link_bad"),
])
def test_refused_link_changes_nothing(web, db, mine, tgw, group, raw, info, answer, code, error):  # noqa: F811
    db.execute(update(NotifyChat).values(tg_thread_id=9))
    db.commit()
    if info:
        tgw.on("getChat", info)
    if answer:
        tgw.on("sendMessage", answer)
    r = put(web, mine[0], group, raw)
    assert (r.status_code, r.json()["error"]) == (code, error)
    got = reload(db, group)
    assert (got.tg_thread_id, got.status) == (9, "active") and len(tgw.sent()) == (answer is not None)


def test_public_name_and_the_general_topic(web, db, mine, tgw, group):  # noqa: F811
    tgw.on("getChat", forum(username="Main", active_usernames=["Main", "Kuhni"]), forum())
    tgw.on("sendMessage", said())
    assert put(web, mine[0], group, "t.me/kuhni/77").json() == {"thread_id": 77}
    assert put(web, mine[0], group, "https://t.me/c/1234567890/78").status_code == 429  # не чаще раза в 10 секунд
    db.execute(update(tg_channel.TgChannel).values(last_check_at=H10 - timedelta(days=900)))
    db.commit()
    assert put(web, mine[0], group, "https://t.me/c/1234567890/1").json() == {"thread_id": None}
    assert len(tgw.sent()) == 1


@pytest.mark.parametrize("change", [
    lambda db, chat: db.execute(update(NotifyChat).where(NotifyChat.id == chat.id).values(tg_thread_id=5)),
    lambda db, chat: db.execute(update(NotifyChat).where(NotifyChat.id == chat.id).values(status="unlinked")),
    lambda db, chat: db.execute(update(NotifyChat).where(NotifyChat.id == chat.id).values(tg_chat_id=GROUP - 1)),
    lambda db, chat: db.execute(update(Membership).where(Membership.client_id == chat.client_id).values(role="member")),
])
@pytest.mark.parametrize("method", ["getChat", "sendMessage"])
def test_changed_while_telegram_answered(web, db, mine, tgw, group, change, method):  # noqa: F811
    """Пока Telegram отвечал, чат привязали заново, отвязали или сайт передали: ответ ничего не перезаписывает.
    Правка идет другой сессией, поэтому блокировка, удержанная на время запроса, здесь повисла бы."""
    def meanwhile():
        change(db, group)
        db.commit()
    tgw.on("getChat", forum())
    tgw.on("sendMessage", said())

    def transport(path, body):
        if path.endswith("/" + method):
            meanwhile()
        return tgw.transport(path, body)
    app.dependency_overrides[get_notify_transport] = lambda: transport
    r = put(web, mine[0], group, LINK)
    assert r.status_code in (404, 409) and reload(db, group).tg_thread_id in (None, 5)
    assert len(tgw.sent()) == (method == "sendMessage")  # изменилось до сообщения: группе не пишем


def test_same_topic_number_of_another_group_busy_slot_and_no_bot(web, db, mine, tgw, group):  # noqa: F811
    db.execute(update(NotifyChat).values(tg_thread_id=77))
    db.commit()
    assert put(web, mine[0], group, "https://t.me/c/999999999/77").json()["error"] == "topic_other_group"
    db.execute(update(tg_channel.TgChannel).values(last_check_at=None))
    db.commit()
    slots = [tg_channel._SLOTS.acquire(blocking=False) for _ in range(tg_channel.MAX_PARALLEL)]
    try:
        assert all(slots) and put(web, mine[0], group, LINK + "8").json()["error"] == "telegram_unavailable"
    finally:
        for _ in slots:
            tg_channel._SLOTS.release()
    assert put(web, mine[0], group, "").status_code == 200
    log = db.scalars(select(AuditLog).where(AuditLog.action == "notify.topic")).all()
    assert [a.detail for a in log] == [{"topic": False}] and tgw.calls == []
    db.execute(delete(PlatformSecret))
    db.commit()
    assert put(web, mine[0], group, LINK).json()["error"] == "bot_not_configured"


def test_only_the_owner_only_own_chat_and_only_a_supergroup(web, db, mine, tgw, group):  # noqa: F811
    client_id, user = mine
    other = Client(name="Окна", slug="c-okna")
    db.add(other)
    db.flush()
    alien = make_chat(db, other, -1009, chat_type="supergroup")
    plain = chat_of(db, client_id, -4001, chat_type="group")
    assert put(web, client_id, alien, LINK).status_code == 404 and put(web, client_id, alien, "").status_code == 404
    assert put(web, client_id, plain, LINK).json()["error"] == "no_topics"
    db.execute(update(Membership).where(Membership.client_id == client_id, Membership.user_id == user)
               .values(role="member"))
    db.commit()
    assert put(web, client_id, group, LINK).status_code == 403 and tgw.calls == []
