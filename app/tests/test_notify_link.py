"""Привязка чата через webhook /tg/notify: код, команды бота, защита webhook (решение 51, инварианты 7, 8, 10)."""
import secrets
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from notify_support import (
    BOT,
    TOKEN,
    channel_post,
    group_msg,
    make_chat,
    make_client,
    member_update,
    messages,
    post_update,
    private_msg,
    reload,
    tg_now,
    update,
)
from sqlalchemy import func, select, text

from echo_api import telegram_publisher as tp
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import AuditLog, NotifyChat, NotifyLinkCode, NotifyMessage, NotifyTgUpdate, Site, now
from echo_api.notify import bot as bot_mod
from echo_api.notify import link, profile, webhook
from echo_api.notify.link import CODE_RE, code_hash
from echo_api.notify.webhook import TEXT_BAD_CODE, TEXT_LINKED, TEXT_STOPPED


@pytest.fixture(autouse=True)
def no_outbound(monkeypatch):
    """Обработчик webhook не делает исходящих запросов: ответ идет в теле ответа (инвариант 8)."""
    def boom(*a, **k):
        raise AssertionError("исходящий запрос из обработчика webhook")

    monkeypatch.setattr(tp, "make_transport", boom)


def issue(db, client, user, purpose="private"):
    issued = link.issue(db, client.id, user, purpose, "@" + BOT)
    db.commit()
    return issued["code"]


def chats(db):
    db.expire_all()
    return list(db.scalars(select(NotifyChat).order_by(NotifyChat.linked_at)))


def say(response):
    body = response.json()
    assert response.status_code == 200
    return body


def test_private_start_links_chat_and_replies_in_webhook_body(web, db, bot):
    client, user = make_client(db, "Кухни на заказ")
    code = issue(db, client, user)
    assert CODE_RE.fullmatch(code) and len(code) == 22
    body = say(post_update(web, private_msg(1, "/start " + code, chat_id=555)))
    assert body == {"method": "sendMessage", "chat_id": 555, "text": TEXT_LINKED % "Кухни на заказ"}
    (chat,) = chats(db)
    assert (chat.client_id, chat.tg_chat_id, chat.chat_type, chat.status, chat.title) == (client.id, 555, "private",
                                                                                          "active", None)
    assert chat.kinds == [] and chat.consent_at is None and chat.frequency == "daily1" and chat.linked_by == user.id
    row = db.scalar(select(NotifyLinkCode))
    assert row.used_at is not None and row.used_chat == chat.id
    actions = [a.action for a in db.scalars(select(AuditLog).order_by(AuditLog.id))]
    assert actions == ["notify.code", "notify.link"]


@pytest.mark.parametrize("name, site, shown", [
    ("ИП Иванов Иван", None, "без названия"), ("ИП Иванов Иван", "https://kuhni.ru/", "kuhni.ru"),
    ("Кухни", "https://www.kuhni.ru", "www.kuhni.ru"), ("Кухни", None, "Кухни")])
def test_a_persons_name_does_not_go_to_telegram(web, db, bot, name, site, shown):
    client, user = make_client(db, name)
    if site:
        db.add(Site(client_id=client.id, url=site))
        db.commit()
    code = issue(db, client, user)
    assert say(post_update(web, private_msg(1, "/start " + code, chat_id=555)))["text"] == TEXT_LINKED % shown
    assert "«%s»" % shown in say(post_update(web, private_msg(2, "/status", chat_id=555)))["text"]


def test_code_is_stored_only_as_sha256_and_expires_in_30_minutes(db, bot):
    client, user = make_client(db)
    code = issue(db, client, user, "group")
    row = db.scalar(select(NotifyLinkCode))
    assert bytes(row.code_sha256) == code_hash(code) and len(row.code_sha256) == 32
    assert (row.expires_at - row.created_at).total_seconds() == 30 * 60 and row.purpose == "group"
    dump = db.execute(text("SELECT string_agg(t::text, ' ') FROM notify_link_code t")).scalar_one()
    audit = db.execute(text("SELECT string_agg(t::text, ' ') FROM audit_log t")).scalar_one()
    assert code not in dump and code not in audit


def test_same_update_id_does_not_create_second_binding(web, db, bot):
    client, user = make_client(db)
    first, second = issue(db, client, user), issue(db, client, user)
    assert say(post_update(web, private_msg(7, "/start " + first)))["method"] == "sendMessage"
    # повторная доставка того же update_id (в том числе с другим кодом) не обрабатывается
    assert say(post_update(web, private_msg(7, "/start " + second, chat_id=556))) == {"ok": True}
    assert len(chats(db)) == 1 and db.scalar(select(func.count()).select_from(NotifyTgUpdate)) == 1
    assert db.scalar(select(NotifyLinkCode.used_at).where(NotifyLinkCode.code_sha256 == code_hash(second))) is None


def test_code_cannot_be_redeemed_twice(web, db, bot):
    client, user = make_client(db)
    code = issue(db, client, user)
    assert "привязан" in say(post_update(web, private_msg(1, "/start " + code, chat_id=555)))["text"]
    again = say(post_update(web, private_msg(2, "/start " + code, chat_id=556)))
    assert again["text"] == TEXT_BAD_CODE and again["chat_id"] == 556
    assert [c.tg_chat_id for c in chats(db)] == [555]


def test_two_parallel_webhooks_with_one_code_link_only_one_chat(db, bot):
    client, user = make_client(db)
    code = issue(db, client, user)
    barrier = threading.Barrier(2)

    def hit(index):
        c = TestClient(app, follow_redirects=False)
        barrier.wait()
        return post_update(c, private_msg(100 + index, "/start " + code, chat_id=900 + index)).json()

    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(hit, (1, 2)))
    texts = sorted(r["text"] for r in replies)
    assert texts == sorted([TEXT_BAD_CODE, TEXT_LINKED % client.name])
    assert len(chats(db)) == 1


def test_purpose_must_match_chat_type(web, db, bot):
    client, user = make_client(db)
    group_code = issue(db, client, user, "group")
    assert say(post_update(web, private_msg(1, "/start " + group_code, chat_id=555)))["text"] == TEXT_BAD_CODE
    assert chats(db) == []
    # неподходящий чат код не тратит: группа его принимает
    assert "привязан" in say(post_update(web, group_msg(2, "/start@%s %s" % (BOT, group_code))))["text"]
    private_code = issue(db, client, user, "private")
    assert say(post_update(web, group_msg(3, "/start@%s %s" % (BOT, private_code), chat_id=-778)))["text"] \
        == TEXT_BAD_CODE
    channel_code = issue(db, client, user, "channel")
    assert say(post_update(web, private_msg(4, "/start " + channel_code, chat_id=557)))["text"] == TEXT_BAD_CODE
    assert say(post_update(web, channel_post(5, "/start " + channel_code))) == {"ok": True}
    assert sorted(c.chat_type for c in chats(db)) == ["channel", "group"]


def test_expired_code_is_rejected(web, db, bot):
    client, user = make_client(db)
    code = issue(db, client, user)
    db.execute(text("UPDATE notify_link_code SET expires_at = now() - interval '1 second'"))
    db.commit()
    assert say(post_update(web, private_msg(1, "/start " + code)))["text"] == TEXT_BAD_CODE
    assert chats(db) == []


@pytest.mark.parametrize("text_", ["/start nope", "/start " + "A" * 22, "/start " + "a/b" * 8])
def test_bad_codes_get_the_same_answer(web, db, bot, text_):
    client, user = make_client(db)
    issue(db, client, user)
    assert say(post_update(web, private_msg(1, text_)))["text"] == TEXT_BAD_CODE
    assert chats(db) == []


def test_start_without_code_and_help_send_instruction(web, db, bot):
    for i, text_ in enumerate(("/start", "/help", "/start@%s" % BOT)):
        said = say(post_update(web, private_msg(i + 1, text_)))["text"]
        assert "«Подключить Telegram»" in said and "«Уведомления»" in said and "%s" not in said
    assert "«Подключить Telegram»" in say(post_update(web, group_msg(9, "/start@%s" % BOT)))["text"]
    for i, text_ in ((20, "/start"), (21, "/help")):  # разметка и кнопка доходят до ответа webhook
        body = say(post_update(web, private_msg(i, text_)))
        assert body["parse_mode"] == "HTML" and body["reply_markup"]["inline_keyboard"][0][0]["url"].endswith("/")
    assert say(post_update(web, group_msg(10, "/help"))) == {"ok": True}  # в группе /help может звать другого бота
    assert chats(db) == []


def test_profile_is_sent_once_and_retried_after_failure(db, bot, tg):
    tg.calls.clear()
    assert len(profile.SHORT) <= 120 and len(profile.DESCRIPTION) <= 512
    tg.on("setMyCommands", (500, {"ok": False, "error_code": 500, "description": "x"}))
    assert profile.sync(session_factory(), tg.transport) == "failed"
    assert profile.sync(session_factory(), tg.transport) == "ok"
    assert [m for m, _ in tg.calls] == ["setMyDescription", "setMyShortDescription", "setMyCommands",
                                         "setMyDescription", "setMyShortDescription", "setMyCommands", "setMyCommands"]
    assert [(p["scope"]["type"], p["commands"][0]["command"]) for m, p in tg.calls[-2:]] == [
        ("all_private_chats", "help"), ("all_group_chats", "status")]
    assert profile.sync(session_factory(), tg.transport) == "same" and len(tg.calls) == 7


def test_replaced_bot_gets_its_profile(db, bot, tg):
    assert profile.sync(session_factory(), tg.transport) == "ok"
    row = bot_mod.get_row(db)
    row.model = "@replaced_bot"
    db.commit()
    tg.calls.clear()
    assert profile.sync(session_factory(), tg.transport) == "ok" and len(tg.calls) == 4


def test_group_start_with_bot_name_and_foreign_bot_ignored(web, db, bot):
    client, user = make_client(db)
    code = issue(db, client, user, "group")
    assert say(post_update(web, group_msg(1, "/start@other_bot " + code, kind="supergroup"))) == {"ok": True}
    assert chats(db) == []
    body = say(post_update(web, group_msg(2, "/start@%s %s" % (BOT.upper(), code), kind="supergroup",
                                          title="Наша группа")))
    assert body["chat_id"] == -777 and "привязан" in body["text"]
    (chat,) = chats(db)
    assert chat.chat_type == "supergroup" and chat.title == "Наша группа"


def test_channel_post_links_without_reply_even_on_wrong_code(web, db, bot):
    client, user = make_client(db)
    code = issue(db, client, user, "channel")
    assert say(post_update(web, channel_post(1, "/start nonsense"))) == {"ok": True}
    assert say(post_update(web, channel_post(2, "/start@%s %s" % (BOT, code)))) == {"ok": True}
    (chat,) = chats(db)
    assert (chat.chat_type, chat.tg_chat_id, chat.title, chat.status) == ("channel", -1001234567890, "Канал", "active")


def test_other_messages_are_ignored(web, db, bot):
    for i, data in enumerate((private_msg(1, "привет"), group_msg(2, "/help"), group_msg(3, "просто текст"),
                              update(4, edited_message={"chat": {"id": 1, "type": "private"}, "text": "/stop"}),
                              private_msg(5, "/start@other_bot x"))):
        assert say(post_update(web, data)) == {"ok": True}, i


def test_stop_stops_every_binding_of_the_chat_and_cancels_pending(web, db, bot):
    a, ua = make_client(db, "Клиент А", "a")
    b, ub = make_client(db, "Клиент Б", "b")
    ca, cb = make_chat(db, a, 555), make_chat(db, b, 555)
    other = make_chat(db, b, 556)
    for chat in (ca, cb, other):
        db.add(NotifyMessage(client_id=chat.client_id, chat_id=chat.id, slot_at=now(), window_from=now(),
                             window_to=now(), text="x", text_sha256="0" * 64, status="pending"))
    db.commit()
    assert say(post_update(web, private_msg(1, "/stop", chat_id=555)))["text"] == TEXT_STOPPED
    got = {c.id: (c.status, c.status_reason) for c in chats(db)}
    assert got[ca.id] == got[cb.id] == ("stopped", "stop_command") and got[other.id] == ("active", None)
    states = {m.chat_id: m.status for m in messages(db)}
    assert states == {ca.id: "cancelled", cb.id: "cancelled", other.id: "pending"}
    assert say(post_update(web, private_msg(2, "/stop", chat_id=555))) == {"ok": True}  # повтор молчит
    actions = sorted(x.action for x in db.scalars(select(AuditLog)))
    assert actions == ["notify.stop", "notify.stop"]


def test_relink_after_stop_returns_active_and_keeps_settings(web, db, bot):
    client, user = make_client(db)
    chat = make_chat(db, client, 555, kinds=("published",), frequency="daily2", status="stopped",
                     status_reason="stop_command", paused=True)
    consent = chat.consent_at
    code = issue(db, client, user)
    assert "привязан" in say(post_update(web, private_msg(1, "/start " + code, chat_id=555)))["text"]
    (again,) = chats(db)
    assert again.id == chat.id and again.status == "active" and again.status_reason is None
    assert (again.frequency, again.kinds, again.consent_at, again.paused_at is not None) == ("daily2", ["published"],
                                                                                             consent, True)


def test_status_command(web, db, bot):
    client, _ = make_client(db, "Кухни на заказ")
    make_chat(db, client, 555, kinds=("published",), frequency="daily3", paused=True)
    text_ = say(post_update(web, private_msg(1, "/status", chat_id=555)))["text"]
    assert "«Кухни на заказ»: три раза в день, активна, на паузе" in text_
    assert say(post_update(web, private_msg(2, "/status", chat_id=999)))["text"] == webhook.TEXT_NOTHING
    assert say(post_update(web, group_msg(3, "/status@%s" % BOT, chat_id=-5))) == {"ok": True}  # группа без привязки


def test_status_does_not_name_clients_when_login_is_disabled(web, db, bot):
    client, user = make_client(db, "Кухни на заказ")
    make_chat(db, client, 555, kinds=("published",)).linked_by = user.id
    user.disabled_at = now()
    db.commit()
    assert say(post_update(web, private_msg(1, "/status", chat_id=555)))["text"] == webhook.TEXT_NOTHING


def test_my_chat_member_kicked_blocks_chat(web, db, bot):
    client, _ = make_client(db)
    chat = make_chat(db, client, -777, chat_type="group")
    db.add(NotifyMessage(client_id=client.id, chat_id=chat.id, slot_at=now(), window_from=now(), window_to=now(),
                         text="x", text_sha256="0" * 64, status="pending"))
    db.commit()
    member = {"chat": {"id": -777, "type": "group", "title": "Наша группа"}, "new_chat_member": {"status": "member"},
              "date": tg_now()}
    assert say(post_update(web, update(1, my_chat_member=member))) == {"ok": True}
    assert reload(db, chat).status == "active"
    member["new_chat_member"] = {"status": "kicked"}
    assert say(post_update(web, update(2, my_chat_member=member))) == {"ok": True}
    got = reload(db, chat)
    assert (got.status, got.status_reason) == ("blocked", "bot_removed")
    assert [m.status for m in messages(db)] == ["cancelled"]
    private = make_chat(db, client, 555)
    left = {"chat": {"id": 555, "type": "private"}, "new_chat_member": {"status": "kicked"}, "date": tg_now()}
    post_update(web, update(3, my_chat_member=left))
    assert reload(db, private).status_reason == "user_blocked"


def test_migrate_to_chat_id_updates_chat_id(web, db, bot):
    client, _ = make_client(db)
    chat = make_chat(db, client, -777, chat_type="group", kinds=("published",))
    data = update(1, message={"message_id": 1, "chat": {"id": -777, "type": "group", "title": "G"},
                              "migrate_to_chat_id": -1001999888777})
    assert say(post_update(web, data)) == {"ok": True}
    got = reload(db, chat)
    assert (got.tg_chat_id, got.chat_type, got.status, got.kinds) == (-1001999888777, "supergroup", "active",
                                                                      ["published"])


def test_chat_limit_is_five_per_client(web, db, bot):
    client, user = make_client(db)
    for i in range(link.MAX_CHATS):
        make_chat(db, client, 100 + i)
    with pytest.raises(link.LinkError) as error:
        link.issue(db, client.id, user, "private", "@" + BOT)
    assert error.value.code == "chat_limit"
    db.rollback()
    # код выдан до того, как набралось 5 чатов: при погашении предел проверяется еще раз
    db.execute(text("DELETE FROM notify_chat WHERE tg_chat_id = 104"))
    db.commit()
    code = issue(db, client, user)
    make_chat(db, client, 104)
    assert say(post_update(web, private_msg(1, "/start " + code, chat_id=999)))["text"] == webhook.TEXT_LIMIT
    assert db.scalar(select(NotifyLinkCode.used_at)) is None  # код не потрачен
    # уже привязанный чат перепривязывается и при пределе
    code2 = issue_unlimited(db, client, user)
    assert "привязан" in say(post_update(web, private_msg(2, "/start " + code2, chat_id=100)))["text"]


def issue_unlimited(db, client, user):
    """Код в обход предела выдачи (он считает чаты): как если бы он был выдан раньше."""
    code = secrets.token_urlsafe(16)
    db.add(NotifyLinkCode(id=uuid.uuid4(), client_id=client.id, created_by=user.id, purpose="private",
                          code_sha256=code_hash(code), created_at=now(), expires_at=now() + timedelta(minutes=30)))
    db.commit()
    return code


def test_same_telegram_chat_can_belong_to_two_clients(web, db, bot):
    a, ua = make_client(db, "Клиент А", "a")
    b, ub = make_client(db, "Клиент Б", "b")
    for client, user, uid in ((a, ua, 1), (b, ub, 2)):
        code = issue(db, client, user)
        assert "привязан" in say(post_update(web, private_msg(uid, "/start " + code, chat_id=555)))["text"]
    rows = chats(db)
    assert sorted(c.client_id for c in rows) == sorted([a.id, b.id]) and {c.tg_chat_id for c in rows} == {555}


# ---- защита webhook (инвариант 8) ------------------------------------------------------------------

def test_wrong_or_missing_secret_is_403_and_nothing_is_written(web, db, bot):
    client, user = make_client(db)
    code = issue(db, client, user)
    data = private_msg(1, "/start " + code)
    for secret in ("wrong", "", bot_secret()[:-1], bot_secret() + "x"):
        r = post_update(web, data, secret=secret)
        assert (r.status_code, r.json()) == (403, {"error": "forbidden"}), secret
    r = web.post("/tg/notify", json=data)  # заголовка нет
    assert r.status_code == 403
    assert chats(db) == [] and db.scalar(select(func.count()).select_from(NotifyTgUpdate)) == 0
    assert db.scalar(select(NotifyLinkCode.used_at)) is None


def bot_secret():
    from echo_api.notify import bot as bot_mod

    return bot_mod.webhook_secret(TOKEN)


def test_bot_not_configured_is_403(web, db):
    client, user = make_client(db)
    r = post_update(web, private_msg(1, "/start abc"), secret=bot_secret())
    assert r.status_code == 403
    assert db.scalar(select(func.count()).select_from(NotifyTgUpdate)) == 0


def test_body_limit_and_garbage(web, db, bot):
    big = b'{"update_id": 1, "x": "' + b"a" * 70000 + b'"}'
    assert post_update(web, None, raw=big).status_code == 413
    for raw in (b"not json", b"[]", b'{"update_id": "7"}', b'{"update_id": true}', b'{"no": 1}'):
        r = post_update(web, None, raw=raw)
        assert (r.status_code, r.json()) == (200, {"ok": True})
    assert db.scalar(select(func.count()).select_from(NotifyTgUpdate)) == 0


def test_processing_failure_rolls_back_update_id_so_telegram_retries(db, bot, monkeypatch):
    client, user = make_client(db)
    code = issue(db, client, user)
    calls = []
    real = webhook.dispatch

    def broken(db_, update_obj, bot_):
        calls.append(1)
        if len(calls) == 1:
            real(db_, update_obj, bot_)  # привязка уже выполнена внутри транзакции...
            raise RuntimeError("сбой после привязки")
        return real(db_, update_obj, bot_)

    monkeypatch.setattr(webhook, "dispatch", broken)
    quiet = TestClient(app, follow_redirects=False, raise_server_exceptions=False)
    assert post_update(quiet, private_msg(9, "/start " + code)).status_code == 500
    assert chats(db) == [] and db.scalar(select(func.count()).select_from(NotifyTgUpdate)) == 0  # ... но откатана
    assert db.scalar(select(NotifyLinkCode.used_at)) is None
    r = post_update(quiet, private_msg(9, "/start " + code))  # повторная доставка Telegram
    assert r.status_code == 200 and "привязан" in r.json()["text"]
    assert len(chats(db)) == 1


def test_old_update_ids_are_cleaned_by_runner(db, bot):
    from notify_support import FakeTelegram

    from echo_api.database import session_factory
    from echo_api.notify.sender import Runner

    db.add_all([NotifyTgUpdate(update_id=1, received_at=now() - timedelta(days=8)),
                NotifyTgUpdate(update_id=2, received_at=now() - timedelta(days=6))])
    db.commit()
    Runner(session_factory(), transport=FakeTelegram().transport).run_once()
    assert [u.update_id for u in db.scalars(select(NotifyTgUpdate))] == [2]



def test_blocked_chat_can_be_relinked_when_client_has_five_chats(web, db, bot):
    """Предел 5 считает только активные чаты: заблокированный пятый чат привязывается заново."""
    client, user = make_client(db)
    for i in range(link.MAX_CHATS - 1):
        make_chat(db, client, 100 + i)
    make_chat(db, client, 555, status="blocked", kinds=("published",))
    code = issue(db, client, user)  # 4 активных: код выдается
    assert "привязан" in say(post_update(web, private_msg(1, "/start " + code, chat_id=555)))["text"]
    blocked = [c for c in chats(db) if c.tg_chat_id == 555][0]
    assert blocked.status == "active" and blocked.kinds == ["published"] and blocked.consent_at is not None
    with pytest.raises(link.LinkError):  # теперь 5 активных
        link.issue(db, client.id, user, "private", "@" + BOT)
    db.rollback()


def test_relink_after_unlink_requires_new_consent(web, db, bot):
    """Отвязанный в кабинете чат после новой привязки без сохранения выбора ничего не получает."""
    client, user = make_client(db)
    make_chat(db, client, 555, status="unlinked", kinds=("published", "awaiting"), paused=True)
    code = issue(db, client, user)
    assert "привязан" in say(post_update(web, private_msg(1, "/start " + code, chat_id=555)))["text"]
    (chat,) = chats(db)
    assert (chat.status, chat.kinds, chat.consent_at, chat.consent_by, chat.paused_at) == ("active", [], None, None,
                                                                                          None)


def test_late_old_kicked_or_stop_does_not_cancel_fresh_binding(web, db, bot):
    """Старое «бот удален» или /stop, доставленное после новой привязки, ее не гасит (сравнение по date)."""
    client, user = make_client(db)
    old_moment = tg_now() - 600
    assert "привязан" in say(post_update(web, private_msg(11, "/start " + issue(db, client, user))))["text"]
    post_update(web, member_update(10, 555, "kicked", date=old_moment))
    post_update(web, private_msg(9, "/stop", date=old_moment))
    (chat,) = chats(db)
    assert chat.status == "active"
    post_update(web, member_update(12, 555, "kicked"))  # без устаревания: блокирует
    assert chats(db)[0].status == "blocked"


def test_member_update_without_date_is_ignored(web, db, bot):
    client, _ = make_client(db)
    make_chat(db, client, 555)
    post_update(web, update(5, my_chat_member={"chat": {"id": 555, "type": "private"},
                                               "new_chat_member": {"status": "kicked"}}))
    assert chats(db)[0].status == "active"


def test_client_name_is_cleaned_in_replies_and_hidden_in_group_status(web, db, bot):
    client, user = make_client(db, "Кухни\n«Чужой»: раз в день, активна‮")
    reply = say(post_update(web, group_msg(1, "/start@%s %s" % (BOT, issue(db, client, user, "group")))))["text"]
    assert "\n" not in reply.split(". Что")[0] and "‮" not in reply
    status = say(post_update(web, group_msg(2, "/status")))["text"]
    assert "Кухни" not in status and status.startswith("К этому чату привязано кабинетов Echo AI: 1")
    private = say(post_update(web, private_msg(3, "/start " + issue(db, client, user))))  # личный чат
    lines = say(post_update(web, private_msg(4, "/status")))["text"].split("\n")
    assert len(lines) == 2 and private["method"] == "sendMessage" and "‮" not in lines[1]


def test_migrate_update_only_from_group_to_supergroup_id(web, db, bot):
    client, _ = make_client(db)
    make_chat(db, client, -777, chat_type="group")
    forged = update(1, message={"message_id": 1, "chat": {"id": -777, "type": "group"}, "date": tg_now(),
                                "migrate_to_chat_id": 424242})
    post_update(web, forged)
    assert chats(db)[0].tg_chat_id == -777
