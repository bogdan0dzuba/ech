"""Оповещения команды: чат привязывается кодом из админки, без ручного TELEGRAM_ALERT_CHAT_ID (решение 1228)."""
import logging

import pytest
from helpers import sign_in
from notify_support import (
    BOT,
    HEADERS,
    TOKEN,
    channel_post,
    fail,
    group_msg,
    member_update,
    post_update,
    private_msg,
    tg_now,
    update,
    web_user,
)
from sqlalchemy import select, text

from echo_api import admin_routes, alerts
from echo_api.main import app
from echo_api.models import NotifyChat, TeamAlertChat
from echo_api.notify import bot as bot_mod
from echo_api.notify import team, webhook

URL = "/api/admin/telegram-bot/team-chat"
SUPER = -1001234567890
TOPIC_LINK = "https://t.me/c/1234567890/77"
BOT_URL = "/api/admin/telegram-bot"


@pytest.fixture
def admin(web, gw, monkeypatch, tg):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    monkeypatch.delenv("TELEGRAM_ALERT_CHAT_ID", raising=False)
    sign_in(web)
    app.dependency_overrides[admin_routes.get_notify_transport] = lambda: tg.transport

    def deliver(chat, text, thread=None):  # вместо потока с настоящей сетью: тот же путь, поддельный Telegram, сразу
        from echo_api.database import session_factory
        from echo_api.notify import bot as bot_mod

        with session_factory()() as s:
            row = bot_mod.get_row(s)
            return alerts.send_to(chat, text, api_provider=lambda: bot_mod.api_for(row, tg.transport), thread=thread)

    monkeypatch.setattr(alerts, "send_async_to", deliver)
    return web


def code_of(link: str) -> str:
    return link.split("=", 1)[1]


def issue(admin):
    r = admin.post(URL + "/code", headers=HEADERS)
    assert r.status_code == 200, r.text
    return r.json()


def link_chat(admin, tg, uid=1, chat_id=555):
    admin.put(BOT_URL, json={"token": TOKEN}, headers=HEADERS)
    code = code_of(issue(admin)["link"])
    reply = post_update(admin, private_msg(uid, "/start " + code, chat_id=chat_id))
    return code, reply


def test_state_is_off_by_default(admin):
    assert admin.get(URL).json() == {"linked": False, "chat_type": None, "topic": None, "chat_title": None,
                                     "topic_name": None, "topic_url": None, "linked_at": None,
                                     "code_pending": False, "code_expires_at": None, "env_fallback": False}


def test_code_needs_bot_and_super_admin(admin, db, gw):
    assert admin.post(URL + "/code", headers=HEADERS).json() == {"error": "not_configured"}
    admin.put(BOT_URL, json={"token": TOKEN}, headers=HEADERS)
    other = web_user(gw, "2002", "petr")
    assert other.post(URL + "/code", headers=HEADERS).status_code in (401, 403)
    assert other.get(URL).json() == {"error": "admin_only"}
    assert admin.get(URL).status_code == 200


def test_link_by_code_stores_chat_and_hides_it(admin, db, tg):
    code, reply = link_chat(admin, tg, chat_id=987654)
    answer = reply.json()
    assert answer["method"] == "sendMessage" and answer["chat_id"] == 987654 and "Готово" in answer["text"]
    row = db.get(TeamAlertChat, "team")
    assert row.tg_chat_id == 987654 and row.chat_type == "private" and row.code_sha256 is None
    state = admin.get(URL)
    assert state.json()["linked"] is True and state.json()["chat_type"] == "private"
    assert "987654" not in state.text and code not in state.text
    audit = db.execute(text("SELECT string_agg(a::text, ' ') FROM platform_audit_log a")).scalar_one()
    assert "team_alert.code" in audit and "team_alert.linked" in audit
    assert code not in audit and "987654" not in audit and TOKEN not in audit


def test_code_is_single_use_and_expires(admin, db, tg):
    code, _ = link_chat(admin, tg, uid=1, chat_id=1)
    again = post_update(admin, private_msg(2, "/start " + code, chat_id=2)).json()
    assert "не подошел" in again["text"] and db.get(TeamAlertChat, "team").tg_chat_id == 1
    code2 = code_of(issue(admin)["link"])
    db.execute(text("UPDATE team_alert_chat SET code_expires_at = now() - interval '1 second'"))
    db.commit()
    assert "не подошел" in post_update(admin, private_msg(3, "/start " + code2, chat_id=3)).json()["text"]
    assert db.get(TeamAlertChat, "team").tg_chat_id == 1  # прежняя привязка не тронута
    assert admin.get(URL).json()["code_pending"] is False


def test_new_code_replaces_old_and_rebinds(admin, db, tg):
    first, _ = link_chat(admin, tg, uid=1, chat_id=10)
    old = code_of(issue(admin)["link"])
    new = code_of(issue(admin)["link"])
    assert "не подошел" in post_update(admin, private_msg(2, "/start " + old, chat_id=20)).json()["text"]
    assert "Готово" in post_update(admin, private_msg(3, "/start " + new, chat_id=30)).json()["text"]
    assert db.get(TeamAlertChat, "team").tg_chat_id == 30


def test_group_and_wrong_shapes(admin, db, tg):
    admin.put(BOT_URL, json={"token": TOKEN}, headers=HEADERS)
    code = code_of(issue(admin)["group_link"])
    assert code.startswith("team-") and admin.post(URL + "/code", headers=HEADERS).status_code == 200
    code = code_of(issue(admin)["group_link"])
    # канал: бот не отвечает и код не гасится
    assert post_update(admin, channel_post(1, "/start " + code)).json() == {"ok": True}
    assert db.get(TeamAlertChat, "team").tg_chat_id is None
    # укороченный и чужой код
    assert "не подошел" in post_update(admin, private_msg(2, "/start team-abc", chat_id=5)).json()["text"]
    assert "не подошел" in post_update(admin, private_msg(3, "/start team-" + "A" * 22, chat_id=5)).json()["text"]
    reply = post_update(admin, group_msg(4, "/start@%s %s" % (BOT, code), chat_id=-777)).json()
    assert "Готово" in reply["text"] and db.get(TeamAlertChat, "team").chat_type == "group"


def test_team_code_does_not_touch_client_codes(admin, db, tg):
    from notify_support import make_client

    client, _ = make_client(db)
    admin.put(BOT_URL, json={"token": TOKEN}, headers=HEADERS)
    code = code_of(issue(admin)["link"])
    post_update(admin, private_msg(1, "/start " + code, chat_id=44))
    assert db.scalar(select(text("count(*)")).select_from(NotifyChat)) == 0


def test_alerts_use_linked_chat_then_env(admin, db, tg, monkeypatch):
    link_chat(admin, tg, chat_id=987654)
    from echo_api.notify import bot as bot_mod

    row = bot_mod.get_row(db)
    real = bot_mod.api_for(row, tg.transport)
    tg.calls.clear()
    assert alerts.send("проверка", api_provider=lambda: real) is True
    assert tg.sent()[-1]["chat_id"] == "987654" and tg.sent()[-1]["text"] == "проверка"
    admin.delete(URL, headers=HEADERS)
    monkeypatch.setenv("TELEGRAM_ALERT_CHAT_ID", "-100123456")
    tg.calls.clear()
    assert alerts.send("через окружение", api_provider=lambda: real) is True
    assert tg.sent()[-1]["chat_id"] == "-100123456"


def test_alerts_without_any_chat_log_and_return_false(admin, db, tg, caplog, monkeypatch):
    admin.put(BOT_URL, json={"token": TOKEN}, headers=HEADERS)
    caplog.set_level(logging.WARNING)
    assert alerts.send("нет чата", api_provider=lambda: None) is False
    assert "чат не привязан" in caplog.text


def test_test_button_sends_through_alert_path_and_unlink_restores_env(admin, db, tg, monkeypatch):
    admin.put(BOT_URL, json={"token": TOKEN}, headers=HEADERS)
    assert admin.post(URL + "/test", headers=HEADERS).json() == {"error": "not_linked"}
    code = code_of(issue(admin)["link"])
    post_update(admin, private_msg(1, "/start " + code, chat_id=321))
    tg.calls.clear()
    r = admin.post(URL + "/test", headers=HEADERS)
    assert r.json() == {"sent": True, "topic_lost": False}
    assert [(m, b["chat_id"]) for m, b in tg.calls] == [("sendRichMessage", "321")]  # проверка показывает оформление
    assert TOKEN not in r.text
    assert admin.delete(URL, headers=HEADERS).json() == {"linked": False}
    assert admin.get(URL).json()["linked"] is False and db.get(TeamAlertChat, "team") is None
    assert admin.delete(URL, headers=HEADERS).json() == {"linked": False}  # повтор безопасен
    assert admin.post(URL + "/test", headers=HEADERS).json() == {"error": "not_linked"}


def test_env_fallback_is_reported(admin, monkeypatch):
    monkeypatch.setenv("TELEGRAM_ALERT_CHAT_ID", "-100999")
    state = admin.get(URL).json()
    assert state["env_fallback"] is True and "-100999" not in str(state)


def test_other_bot_or_removal_unlinks(admin, db, tg):
    link_chat(admin, tg, chat_id=11)
    admin.put(BOT_URL, json={"token": TOKEN}, headers=HEADERS)  # тот же бот: привязка живет
    assert db.get(TeamAlertChat, "team").tg_chat_id == 11
    tg.on("getMe", (200, {"ok": True, "result": {"id": 1, "is_bot": True, "username": "other_notify_bot"}}))
    admin.put(BOT_URL, json={"token": TOKEN}, headers=HEADERS)  # другой бот: старый чат ему не подходит
    db.expire_all()
    assert db.get(TeamAlertChat, "team") is None
    link_chat(admin, tg, uid=50, chat_id=12)
    assert admin.delete(BOT_URL, headers=HEADERS).status_code == 200
    db.expire_all()
    assert db.get(TeamAlertChat, "team") is None


def test_table_is_minimal_and_check_constraints(db):
    from sqlalchemy.exc import IntegrityError

    db.add(TeamAlertChat(name="team", tg_chat_id=5, chat_type=None))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    db.add(TeamAlertChat(name="other"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_group_becoming_supergroup_moves_team_chat(admin, db, tg):
    admin.put(BOT_URL, json={"token": TOKEN}, headers=HEADERS)
    code = code_of(issue(admin)["group_link"])
    post_update(admin, group_msg(1, "/start@%s %s" % (BOT, code), chat_id=-777))
    assert db.get(TeamAlertChat, "team").chat_type == "group"
    migrate = {"update_id": 2, "message": {"message_id": 5, "chat": {"id": -777, "type": "group"}, "date": 1,
                                           "migrate_to_chat_id": -1001234567890}}
    assert post_update(admin, migrate).status_code == 200
    db.expire_all()
    row = db.get(TeamAlertChat, "team")
    assert (row.tg_chat_id, row.chat_type) == (-1001234567890, "supergroup")
    # чужой id (не супергруппа) чат не переносит; личный чат с тем же числом не трогается
    bad = {"update_id": 3, "message": {"message_id": 6, "chat": {"id": -1001234567890, "type": "group"}, "date": 1,
                                       "migrate_to_chat_id": -5}}
    post_update(admin, bad)
    db.expire_all()
    assert db.get(TeamAlertChat, "team").tg_chat_id == -1001234567890


def sent_to(tg, chat):
    return [m["text"] for m in tg.sent() if m["chat_id"] == str(chat)]


def test_rebind_tells_previous_chat_without_ids(admin, db, tg):
    link_chat(admin, tg, chat_id=111)
    tg.calls.clear()
    code = code_of(issue(admin)["link"])
    post_update(admin, private_msg(5, "/start " + code, chat_id=222))
    old = sent_to(tg, 111)
    assert len(old) == 1 and "перенесены в другой чат" in old[0] and "222" not in old[0] and "111" not in old[0]
    assert sent_to(tg, 222) == []  # ответ новому чату идет в теле webhook, а не отдельным сообщением
    # тот же чат повторно: переноса нет
    tg.calls.clear()
    code = code_of(issue(admin)["link"])
    post_update(admin, private_msg(6, "/start " + code, chat_id=222))
    assert tg.sent() == []


def test_rebind_tells_env_chat_when_it_was_the_previous_one(admin, db, tg, monkeypatch):
    monkeypatch.setenv("TELEGRAM_ALERT_CHAT_ID", "-100777888")
    admin.put(BOT_URL, json={"token": TOKEN}, headers=HEADERS)
    tg.calls.clear()
    code = code_of(issue(admin)["link"])
    post_update(admin, private_msg(1, "/start " + code, chat_id=333))
    assert len(sent_to(tg, "-100777888")) == 1


def test_unlink_tells_previous_chat(admin, db, tg):
    link_chat(admin, tg, chat_id=111)
    tg.calls.clear()
    assert admin.delete(URL, headers=HEADERS).json() == {"linked": False}
    texts = sent_to(tg, 111)
    assert len(texts) == 1 and "отключены в админке" in texts[0]
    tg.calls.clear()
    admin.delete(URL, headers=HEADERS)  # нечего отвязывать: тишина
    assert tg.sent() == []


def test_bot_change_and_removal_tell_previous_chat(admin, db, tg):
    link_chat(admin, tg, chat_id=111)
    tg.calls.clear()
    tg.on("getMe", (200, {"ok": True, "result": {"id": 1, "is_bot": True, "username": "other_notify_bot"}}))
    admin.put(BOT_URL, json={"token": TOKEN}, headers=HEADERS)
    assert any("заменен или удален" in t for t in sent_to(tg, 111))
    link_chat(admin, tg, uid=50, chat_id=112)
    tg.calls.clear()
    admin.delete(BOT_URL, headers=HEADERS)
    assert any("заменен или удален" in t for t in sent_to(tg, 112))


def test_blocked_bot_drops_team_binding(admin, db, tg):
    from notify_support import member_update

    link_chat(admin, tg, chat_id=111)
    post_update(admin, member_update(9, 111, "kicked"))
    db.expire_all()
    assert admin.get(URL).json()["linked"] is False
    # запоздавшее событие не гасит свежую привязку
    code = code_of(issue(admin)["link"])
    post_update(admin, private_msg(10, "/start " + code, chat_id=111))
    post_update(admin, member_update(11, 111, "kicked", date=1))
    db.expire_all()
    assert admin.get(URL).json()["linked"] is True


def test_code_does_not_work_after_issuer_loses_super_admin(admin, db, tg):
    admin.put(BOT_URL, json={"token": TOKEN}, headers=HEADERS)
    code = code_of(issue(admin)["link"])
    db.execute(text("UPDATE app_user SET platform_role = 'client'"))
    db.commit()
    assert "не подошел" in post_update(admin, private_msg(1, "/start " + code, chat_id=5)).json()["text"]
    db.expire_all()
    assert db.get(TeamAlertChat, "team").tg_chat_id is None


def test_status_in_team_chat_says_so(admin, db, tg):
    link_chat(admin, tg, chat_id=111)
    answer = post_update(admin, private_msg(7, "/status", chat_id=111)).json()
    assert "оповещения команды" in answer["text"]
    assert "ничего не привязано" in post_update(admin, private_msg(8, "/status", chat_id=999)).json()["text"]


# ---------- хвосты приемок PR #1228 (Issue #1239) ----------

def test_outsider_block_does_not_unlink(admin, db, tg):
    link_chat(admin, tg, chat_id=111)
    post_update(admin, member_update(9, 666, "kicked"))
    db.expire_all()
    assert db.get(TeamAlertChat, "team").tg_chat_id == 111


def test_stale_block_event_keeps_newer_link(admin, db, tg):
    link_chat(admin, tg, chat_id=111)
    post_update(admin, member_update(9, 111, "kicked", date=tg_now() - 3600))  # запоздавшее «бот удален»
    db.expire_all()
    assert db.get(TeamAlertChat, "team").tg_chat_id == 111


def test_foreign_group_migration_does_not_steal(admin, db, tg):
    admin.put(BOT_URL, json={"token": TOKEN}, headers=HEADERS)
    code = code_of(issue(admin)["group_link"])
    post_update(admin, group_msg(1, "/start@%s %s" % (BOT, code), chat_id=-777))
    post_update(admin, update(3, message={"message_id": 2, "chat": {"id": -888, "type": "group"}, "date": 1,
                                          "migrate_to_chat_id": -1001999888777}))
    db.expire_all()
    assert db.get(TeamAlertChat, "team").tg_chat_id == -777


def test_linked_chat_wins_over_env(admin, db, tg, monkeypatch):
    link_chat(admin, tg, chat_id=111)
    monkeypatch.setenv("TELEGRAM_ALERT_CHAT_ID", "-100555")
    assert alerts.resolve_chat() == "111"


@pytest.mark.parametrize("fallback,told", (("-100555", 1), ("111", 0), ("", 0)))
def test_bot_removed_is_reported_to_the_fallback_chat(admin, db, tg, monkeypatch, fallback, told):
    link_chat(admin, tg, chat_id=111)
    monkeypatch.setenv("TELEGRAM_ALERT_CHAT_ID", fallback)
    tg.calls.clear()
    post_update(admin, member_update(9, 111, "kicked"))
    db.expire_all()
    assert db.get(TeamAlertChat, "team").tg_chat_id is None
    assert [m["text"] for m in tg.sent()] == [team.REMOVED_TEXT] * told
    assert sent_to(tg, fallback) == [team.REMOVED_TEXT] * told


def test_outsider_block_does_not_report_to_fallback(admin, db, tg, monkeypatch):
    link_chat(admin, tg, chat_id=111)
    monkeypatch.setenv("TELEGRAM_ALERT_CHAT_ID", "-100555")
    tg.calls.clear()
    post_update(admin, member_update(9, 666, "kicked"))
    assert tg.sent() == []


@pytest.mark.parametrize("topic", (True, False))
def test_code_in_a_topic_links_the_topic(admin, db, tg, topic):
    admin.put(BOT_URL, json={"token": TOKEN}, headers=HEADERS)
    code = code_of(issue(admin)["group_link"])
    message = {"message_id": 5, "chat": {"id": SUPER, "type": "supergroup"}, "date": 1,
               "text": "/start@%s %s" % (BOT, code)}
    if topic:
        message.update(is_topic_message=True, message_thread_id=7)
    reply = post_update(admin, update(1, message=message)).json()
    assert reply["text"] == webhook.TEXT_TEAM_OK + (webhook.TEXT_TEAM_TOPIC if topic else "")
    assert reply.get("message_thread_id") == (7 if topic else None)
    assert admin.get(URL).json()["topic"] == (7 if topic else None)


# ---------- тема группы ----------
def link_group(admin, uid=1, chat=SUPER, thread=None, kind="supergroup"):
    admin.put(BOT_URL, json={"token": TOKEN}, headers=HEADERS)
    code = code_of(issue(admin)["group_link"])
    post_update(admin, group_msg(uid, "/start@%s %s" % (BOT, code), chat_id=chat, kind=kind, thread=thread))


def topic_ok(tg, thread=77):
    tg.on("getChat", (200, {"ok": True, "result": {"id": SUPER, "type": "supergroup", "is_forum": True}}))
    said = {"message_id": 5, "message_thread_id": thread, "chat": {"id": SUPER, "title": "ECHO AI |\n Клиенты"},
            "reply_to_message": {"message_id": thread, "forum_topic_created": {"name": "Отчеты ботов"}}}
    for method in ("sendMessage", "sendRichMessage"):
        tg.on(method, (200, {"ok": True, "result": said}))


def choose(admin, raw=TOPIC_LINK):
    return admin.put(URL + "/topic", json={"link": raw}, headers=HEADERS)


def where(tg):
    return [(m, str(b["chat_id"]), b.get("message_thread_id")) for m, b in tg.calls if m.startswith("send")]


def alert(db, tg, text="проверка"):
    real = bot_mod.api_for(bot_mod.get_row(db), tg.transport)
    return alerts.send(text, api_provider=lambda: real)


def test_alerts_go_to_the_chosen_topic(admin, db, tg):
    link_group(admin)
    topic_ok(tg)
    tg.calls.clear()
    r = choose(admin)
    assert r.status_code == 200 and r.json()["topic"] == 77 and str(SUPER) not in r.text
    assert (r.json()["topic_name"], r.json()["chat_title"], r.json()["topic_url"]) == (
        "Отчеты ботов", "ECHO AI | Клиенты", TOPIC_LINK)
    assert alert(db, tg) and admin.post(URL + "/test", headers=HEADERS).json() == {"sent": True, "topic_lost": False}
    assert where(tg) == [("sendMessage", str(SUPER), 77), ("sendMessage", str(SUPER), 77),
                         ("sendRichMessage", str(SUPER), 77)]
    audit = db.execute(text("SELECT string_agg(a::text, ' ') FROM platform_audit_log a")).scalar_one()
    assert "team_alert.topic" in audit and str(SUPER) not in audit
    general = choose(admin, "").json()
    assert (general["topic"], general["topic_name"], general["topic_url"]) == (None, None, None)
    tg.calls.clear()
    assert alert(db, tg) and where(tg) == [("sendMessage", str(SUPER), None)]


@pytest.mark.parametrize("words", ["message thread not found", "TOPIC_CLOSED"])
@pytest.mark.parametrize("rich", [False, True])
def test_alert_is_not_lost_with_the_topic(admin, db, tg, words, rich):
    link_group(admin, thread=77)
    tg.calls.clear()
    refusal = fail(400, "Bad Request: " + words)
    if rich:
        tg.on("sendRichMessage", refusal)
    tg.on("sendMessage", refusal)
    assert alert(db, tg, alerts.check_message() if rich else "проверка")
    assert where(tg)[-1] == ("sendRichMessage" if rich else "sendMessage", str(SUPER), None)


def test_check_learns_the_names_and_only_from_its_own_topic(admin, db, tg):
    link_group(admin, thread=77)  # тема выбрана раньше, чем сервер стал узнавать названия
    assert admin.get(URL).json()["topic_name"] is None and admin.get(URL).json()["topic_url"] == TOPIC_LINK
    topic_ok(tg)
    assert admin.post(URL + "/test", headers=HEADERS).json() == {"sent": True, "topic_lost": False}
    assert admin.get(URL).json()["topic_name"] == "Отчеты ботов"
    other = {"message_id": 6, "message_thread_id": 78, "chat": {"id": SUPER, "title": "Новое"},
             "reply_to_message": {"forum_topic_created": {"name": "Чужая"}}}
    for said in (True, None, {"chat": 5}, other, {**other, "chat": {"id": -5, "title": "Чужая группа"}}):
        team.remember_names(db, said)
    db.commit()
    assert (admin.get(URL).json()["topic_name"], admin.get(URL).json()["chat_title"]) == ("Отчеты ботов", "Новое")
    link_group(admin, uid=2, thread=78)
    assert admin.get(URL).json()["topic_name"] is None  # новая привязка чужого имени не носит


@pytest.mark.parametrize("title", [None, 5, "", " \n "])
def test_blank_names_do_not_replace_the_known_ones(admin, db, tg, title):
    link_group(admin, thread=77)
    topic_ok(tg)
    admin.post(URL + "/test", headers=HEADERS)
    before = admin.get(URL).json()
    team.remember_names(db, {"message_id": 6, "message_thread_id": 77, "chat": {"id": SUPER, "title": title},
                             "reply_to_message": {"forum_topic_created": {"name": title}}})
    db.commit()
    assert admin.get(URL).json() == before and before["chat_title"] and before["topic_name"]


def test_names_need_a_linked_chat_and_a_chosen_topic(admin, db):
    said = {"message_id": 6, "chat": {"title": "Ничья"}, "reply_to_message": {"forum_topic_created": {"name": "Т"}}}
    admin.put(BOT_URL, json={"token": TOKEN}, headers=HEADERS)
    issue(admin)  # код ждет, чата еще нет
    team.remember_names(db, said)
    db.commit()
    assert admin.get(URL).json()["chat_title"] is None
    link_group(admin)
    team.remember_names(db, {**said, "chat": {"id": SUPER, "title": "Группа"}})
    db.commit()
    assert db.execute(text("SELECT chat_title, topic_name FROM team_alert_chat")).one() == ("Группа", None)


@pytest.mark.parametrize("result", [True, None, {}, {"chat": 5}])
def test_unusual_answer_is_still_a_sent_alert(admin, tg, result):
    link_group(admin, thread=77)
    for method in ("sendMessage", "sendRichMessage"):
        tg.on(method, (200, {"ok": True, "result": result}))
    assert admin.post(URL + "/test", headers=HEADERS).json() == {"sent": True, "topic_lost": False}


def test_without_a_topic_the_thread_of_the_answer_does_not_matter(admin, tg):
    link_group(admin)
    topic_ok(tg, thread=1)
    assert admin.post(URL + "/test", headers=HEADERS).json() == {"sent": True, "topic_lost": False}


def test_chat_unlinked_during_the_check_is_not_an_error(admin, db, tg, monkeypatch):
    link_group(admin, thread=77)
    topic_ok(tg)
    real = alerts.send

    def send(*args, **kwargs):
        ok = real(*args, **kwargs)
        db.execute(text("DELETE FROM team_alert_chat"))
        db.commit()
        return ok

    monkeypatch.setattr(alerts, "send", send)
    assert admin.post(URL + "/test", headers=HEADERS).json()["sent"] is True
    assert admin.get(URL).json()["linked"] is False


def test_topic_link_is_only_for_the_super_admin(admin, db):
    link_group(admin, thread=77)
    assert team.view(db, False)["topic_url"] is None and team.view(db, False)["topic"] == 77


def test_staff_with_the_section_does_not_get_the_group_number(admin, db, gw):
    from test_admin_ai_keys import staff_user

    link_group(admin, thread=77)
    staff = staff_user(gw, db)
    r = (staff if hasattr(staff, "get") else staff[0]).get(URL)
    assert r.status_code == 200 and r.json()["topic"] == 77 and r.json()["topic_url"] is None
    assert TOPIC_LINK.split("/")[-2] not in r.text


def test_removed_bot_forgets_the_names(admin, db, tg):
    from notify_support import member_update

    link_group(admin, thread=77)
    topic_ok(tg)
    admin.post(URL + "/test", headers=HEADERS)
    assert admin.get(URL).json()["chat_title"]
    post_update(admin, member_update(9, SUPER, "kicked"))
    assert db.execute(text("SELECT chat_title, topic_name FROM team_alert_chat")).one() == (None, None)


def test_new_topic_without_a_name_drops_the_old_name(admin, tg):
    link_group(admin)
    topic_ok(tg)
    assert choose(admin).json()["topic_name"] == "Отчеты ботов"
    topic_ok(tg)
    for method in ("sendMessage", "sendRichMessage"):
        tg.script[method].clear()
        tg.on(method, (200, {"ok": True, "result": {"message_id": 9, "message_thread_id": 88, "chat": {"id": SUPER}}}))
    r = choose(admin, TOPIC_LINK.rsplit("/", 1)[0] + "/88").json()
    assert (r["topic"], r["topic_name"]) == (88, None)


def test_check_says_the_message_missed_the_topic(admin, tg):
    link_group(admin, thread=77)
    topic_ok(tg, thread=None)  # Telegram принял, но показал в общем чате
    tg.calls.clear()
    assert admin.post(URL + "/test", headers=HEADERS).json() == {"sent": True, "topic_lost": True}
    assert len(where(tg)) == 1  # второй копии нет


def test_check_says_the_topic_is_lost(admin, tg):
    link_group(admin, thread=77)
    refusal = fail(400, "Bad Request: message thread not found")
    tg.on("sendRichMessage", refusal)
    tg.on("sendMessage", refusal)
    assert admin.post(URL + "/test", headers=HEADERS).json() == {"sent": True, "topic_lost": True}


def test_other_refusal_does_not_go_to_the_general_chat(admin, db, tg):
    link_group(admin, thread=77)
    tg.calls.clear()
    tg.on("sendMessage", fail(400, "Bad Request: not enough rights"))
    assert not alert(db, tg)
    assert where(tg) == [("sendMessage", str(SUPER), 77)]


@pytest.mark.parametrize(("chat", "kind", "raw", "code"), [
    (None, "", TOPIC_LINK, "not_linked"), (-777, "group", TOPIC_LINK, "no_topics"),
    (SUPER, "supergroup", "https://example.ru/1", "topic_link_bad"),
    (SUPER, "supergroup", "https://t.me/c/1999999999/77", "topic_other_group")])
def test_wrong_topic_changes_nothing(admin, db, chat, kind, raw, code):
    if chat is not None:
        link_group(admin, chat=chat, kind=kind, thread=12 if chat == SUPER else None)
    r = choose(admin, raw)
    assert (r.status_code, r.json()) == (409, {"error": code})
    assert admin.get(URL).json()["topic"] == (12 if chat == SUPER else None)


@pytest.mark.parametrize("step", ["getChat", "sendMessage"])
def test_chat_changed_while_the_topic_is_checked(admin, db, tg, step):
    from echo_api.database import session_factory

    link_group(admin)
    topic_ok(tg)
    boss = db.get(TeamAlertChat, "team").updated_by
    db.rollback()

    def telegram(path, body, content_type=None):
        answer = tg.transport(path, body)
        if path.endswith(step):
            with session_factory()() as other:
                other.execute(text("UPDATE team_alert_chat SET tg_chat_id = -1009999999999"))
                other.commit()
        return answer

    from echo_api.models import AppUser

    with pytest.raises(team.TopicError, match="chat_moved"):
        team.choose_topic(db, db.get(AppUser, boss), TOPIC_LINK, telegram)
    db.rollback()
    db.expire_all()
    assert team.target(db) == ("-1009999999999", None)


def test_farewells_go_to_the_topic(admin, db, tg):
    link_group(admin, thread=77)
    tg.calls.clear()
    code = code_of(issue(admin)["link"])
    post_update(admin, private_msg(5, "/start " + code, chat_id=222))
    assert where(tg) == [("sendMessage", str(SUPER), 77)]
    assert admin.get(URL).json()["topic"] is None
    link_group(admin, uid=6, thread=77)
    tg.calls.clear()
    admin.delete(URL, headers=HEADERS)
    assert where(tg) == [("sendMessage", str(SUPER), 77)]
    link_group(admin, uid=7, thread=77)
    tg.calls.clear()
    admin.delete(BOT_URL, headers=HEADERS)
    assert where(tg) == [("sendMessage", str(SUPER), 77)]


def test_removed_bot_forgets_the_topic(admin, db):
    link_group(admin, thread=77)
    post_update(admin, member_update(9, SUPER, "kicked", "supergroup"))
    db.expire_all()
    assert db.get(TeamAlertChat, "team").tg_thread_id is None


def test_choosing_a_topic_keeps_the_pending_code(admin, db, tg):
    """Выданный код действует: чат сменят по нему, как и обещано."""
    link_group(admin)
    code = code_of(issue(admin)["link"])
    choose(admin, "")
    assert "Готово" in post_update(admin, private_msg(5, "/start " + code, chat_id=222)).json()["text"]
