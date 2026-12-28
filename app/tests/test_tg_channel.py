"""Канал Telegram клиента через общего бота: кабинет, webhook, публикатор (docs/TELEGRAM.md, «Канал клиента»).

Настоящий PostgreSQL, поддельный Bot API (функция-транспорт, сети нет), настоящая сессия клиента и настоящий webhook.
Главное: канал получает только клиент, чей код опубликован в этом канале и кто подтвердил найденное.
"""
import io
import json
import logging
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from notify_support import (
    BOT,
    TOKEN,
    FakeTelegram,
    channel_post,
    configure_bot,
    group_msg,
    member_update,
    post_update,
    private_msg,
    tg_now,
    web_user,
)
from PIL import Image
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from test_person_locks import meet as meet_at

from echo_api import telegram_publisher as tp
from echo_api import tg_channel
from echo_api.main import app
from echo_api.models import (
    AppUser,
    AuditLog,
    ChannelAutopost,
    Client,
    Membership,
    NotifyChat,
    PlatformSecret,
    TgChannel,
    now,
)
from echo_api.notify import bot as bot_mod
from echo_api.publishing import content, crosspost
from echo_api.publishing.base import NotSent, NotSentFree, Outgoing, Published, Rejected, Unknown
from echo_api.publishing.channels import TelegramChannel
from echo_api.publishing.live import LiveSource

H = {"Origin": ORIGIN}
URL = "/api/connections/telegram"
CHAT = -1001234567890
VERSION = tg_channel.CONSENT_VERSION
SECRET = b"s" * 32
BOT_ID = int(TOKEN.split(":")[0])
UID = iter(range(5000, 10**9))


class FakeBot:
    """Поддельный Bot API общего бота. Что пришло: calls (метод, поля). Исходы вызовов задаются полями."""

    def __init__(self):
        self.calls = []
        self.token_ok = True
        self.chat_type = "channel"
        self.chat_found = True
        self.member = {"status": "administrator", "can_post_messages": True}
        self.network_down = False
        self.send_reply = None  # (status, body) вместо успешной отправки
        self.leave_reply = None
        self.photos = []
        self.chat_id = None  # id в ответе getChat, если он не тот, что спросили
        self.title = "Кухни: заметки"

    def transport(self, path, body, content_type=None):
        method = path.rsplit("/", 1)[-1]
        assert path.startswith("/bot%s/" % TOKEN)
        if self.network_down:
            raise tp.NotSent("ConnectionRefusedError")
        if content_type and content_type.startswith("multipart/form-data"):
            fields, files = parse_multipart(body, content_type)
            self.calls.append((method, fields))
            self.photos.append((fields, files))
        else:
            fields = json.loads(body)
            self.calls.append((method, fields))
        if not self.token_ok:
            return 401, json.dumps({"ok": False, "error_code": 401, "description": "Unauthorized"}).encode()
        if method == "getMe":
            return self._ok({"id": BOT_ID, "is_bot": True, "username": BOT})
        if method == "getChat":
            if not self.chat_found:
                return 400, json.dumps({"ok": False, "error_code": 400,
                                        "description": "Bad Request: chat not found"}).encode()
            return self._ok({"id": self.chat_id or int(fields["chat_id"]), "type": self.chat_type,
                             "title": self.title, "username": "kuhni_ru"})
        if method == "getChatMember":
            assert fields["user_id"] == BOT_ID
            return self._ok(self.member)
        if method == "leaveChat":
            if self.leave_reply is not None:
                return self.leave_reply[0], json.dumps(self.leave_reply[1]).encode()
            return self._ok(True)
        if method in ("sendMessage", "sendPhoto"):
            if self.send_reply is not None:
                return self.send_reply[0], json.dumps(self.send_reply[1]).encode()
            return self._ok({"message_id": 77, "chat": {"id": CHAT}})
        raise AssertionError(method)

    @staticmethod
    def _ok(result):
        return 200, json.dumps({"ok": True, "result": result}).encode()


def parse_multipart(body: bytes, content_type: str):
    boundary = content_type.split("boundary=")[1].encode()
    fields, files = {}, {}
    for part in body.split(b"--" + boundary)[1:-1]:
        head, _, data = part.partition(b"\r\n\r\n")
        data = data[:-2]
        name = re.search(rb'name="([^"]+)"', head).group(1).decode()
        if b"filename=" in head:
            files[name] = (re.search(rb'filename="([^"]+)"', head).group(1).decode(),
                           re.search(rb"Content-Type: ([^\r\n]+)", head).group(1).decode(), data)
        else:
            fields[name] = data.decode()
    return fields, files


@pytest.fixture
def bot(web, db):
    """Общий бот настроен в админке, webhook принят; проверки кабинета идут к поддельному Telegram."""
    b = FakeBot()
    configure_bot(db, FakeTelegram())
    app.dependency_overrides[tg_channel.get_checker] = lambda: tg_channel.Checker(transport=b.transport)
    yield b
    app.dependency_overrides.pop(tg_channel.get_checker, None)


def deliver(web, **kw):
    """Обновление пришло в webhook. Возвращает ответ: в канал бот не отвечает никогда."""
    make = kw.pop("make", channel_post)
    r = post_update(web, make(next(UID), **kw))
    assert r.status_code == 200
    return r.json()


def take_code(c):
    r = c.post(URL + "/code", headers=H)
    assert r.status_code == 200, r.text
    return r.json()["code"]


def post_code(web, code, chat_id=CHAT, title="Кухни: заметки"):
    assert deliver(web, text=code, chat_id=chat_id, title=title) == {"ok": True}


def pending(c):
    return c.get(URL).json()["pending"]


def confirm(c, found_at=None, **kw):
    found_at = found_at or (pending(c) or {}).get("found_at") or "нет"
    return c.post(URL + "/confirm", json={"found_at": found_at, "consent": True, "consent_version": VERSION, **kw},
                  headers=H)


def connect(web, c=None, chat_id=CHAT):
    """Весь путь клиента: код, пост в канале, подтверждение."""
    c = c or web
    post_code(web, take_code(c), chat_id)
    return confirm(c)


def unlimit(db):
    db.execute(text("UPDATE tg_channel SET last_check_at = now() - interval '1 hour', "
                    "code_expires_at = code_expires_at - interval '10 seconds'"))
    db.commit()


def row(db):
    r = db.scalar(select(TgChannel))
    if r is not None:
        db.refresh(r)
    return r


def owner_of(db, client_id):
    return db.scalar(select(Membership.user_id).where(Membership.client_id == client_id, Membership.role == "owner"))


def past(db, minutes=10):
    """Подключение сделано раньше: событие Telegram «сейчас» новее него."""
    db.execute(text("UPDATE tg_channel SET created_at = created_at - interval '%d minutes', "
                    "checked_at = checked_at - interval '%d minutes'" % (minutes, minutes)))
    db.commit()


# ---- состояние и права -----------------------------------------------------------------------------------------------

def test_get_empty_state_and_no_cache(web, bot):
    sign_in(web)
    r = web.get(URL)
    assert r.status_code == 200 and r.json() == {
        "status": "none", "reason": None, "bot": BOT, "pending": None, "consent_version": VERSION,
        "add_url": "https://t.me/%s?startchannel&admin=post_messages" % BOT}
    assert "no-store" in r.headers["cache-control"]


def test_requires_login_and_origin(web, bot):
    assert web.get(URL).status_code == 401
    assert web.post(URL + "/code", headers=H).status_code == 401
    assert web.post(URL + "/confirm", json={}, headers=H).status_code == 401
    sign_in(web)
    assert web.post(URL + "/code").status_code == 403


def test_only_owner_changes_member_reads(web, db, bot, gw):
    sign_in(web)
    assert connect(web).status_code == 200
    from echo_api import yandex_oauth as y
    from echo_api.models import AppUser, Membership

    user = AppUser(yandex_uid="3003", yandex_login="olga", display_name="Ольга")
    db.add(user)
    db.flush()
    db.add(Membership(user_id=user.id, client_id=row(db).client_id, role="member"))
    db.commit()
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    member = TestClient(app, follow_redirects=False)
    sign_in(member)
    assert member.get(URL).json()["channel_title"] == "Кухни: заметки"
    unlimit(db)
    assert member.post(URL + "/code", headers=H).status_code == 403
    assert confirm(member).status_code == 403
    assert member.post(URL + "/check", headers=H).status_code == 403
    assert member.delete(URL, headers=H).status_code == 403
    assert member.put(URL + "/autopost", json={"enabled": False}, headers=H).status_code == 403
    assert row(db).status == "active"


def test_without_platform_bot_nothing_is_promised(web, db):
    sign_in(web)
    j = web.get(URL).json()
    assert j["bot"] is None and j["add_url"] is None
    r = web.post(URL + "/code", headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "bot_unavailable"}) and row(db) is None


def test_bot_whose_webhook_failed_gives_no_codes(web, db, bot):
    sign_in(web)
    db.execute(text("UPDATE platform_secret SET status = 'failed'"))
    db.commit()
    assert web.get(URL).json()["bot"] is None  # пост с кодом никто бы не принял
    assert web.post(URL + "/code", headers=H).json() == {"error": "bot_unavailable"}


# ---- код и пост в канале ---------------------------------------------------------------------------------------------

def test_whole_path_code_post_confirm(web, db, bot):
    sign_in(web)
    code = take_code(web)
    assert re.fullmatch(r"kanal-[A-Za-z0-9_-]{22}", code)
    assert pending(web)["state"] == "waiting" and code not in web.get(URL).text
    post_code(web, code)
    found = web.get(URL)
    assert found.json()["status"] == "none" and found.json()["pending"]["state"] == "found"
    assert found.json()["pending"]["channel_title"] == "Кухни: заметки" and str(CHAT) not in found.text
    assert tg_channel.load(db, row(db).client_id) is None  # без подтверждения публикатор канал не получает
    r = confirm(web)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["status"] == "active" and j["channel"] == "kuhni_ru" and j["pending"] is None
    assert str(CHAT) not in r.text and TOKEN not in r.text
    stored = row(db)
    assert stored.chat_id == str(CHAT) and stored.bot_username == BOT and stored.token_enc is None
    assert stored.code_sha256 is None and stored.found_chat_id is None and stored.code_expires_at is None
    assert [m for m, _ in bot.calls] == ["getChat", "getChatMember"]  # в канал ничего не отправлялось


def test_code_is_stored_only_as_hash_and_not_logged(web, db, bot, caplog):
    caplog.set_level(logging.DEBUG)
    sign_in(web)
    code = take_code(web)
    assert row(db).code_sha256 == tg_channel._hash(code)
    post_code(web, code)
    confirm(web)
    dump = repr([(a.action, a.detail) for a in db.scalars(select(AuditLog))])
    for secret in (code, code[6:], TOKEN, str(CHAT)):
        assert secret not in dump and secret not in caplog.text
    logs = db.scalars(select(AuditLog).where(AuditLog.action == "tg.connect")).all()
    assert len(logs) == 1 and logs[0].detail["consent_version"] == VERSION


def test_code_works_once_and_with_start_prefix(web, db, bot):
    sign_in(web)
    code = take_code(web)
    post_code(web, "  /start %s\n" % code)
    first = row(db).found_at
    post_code(web, code, chat_id=-1005555555555, title="Чужой")  # подписчик скопировал код к себе: поздно
    assert row(db).found_chat_id == str(CHAT) and row(db).found_at == first


@pytest.mark.parametrize("wrap", ["Наш код %s", "%s!", "%sX", "/stop %s", "KANAL-%s"])
def test_post_that_only_contains_the_code_is_ignored(web, db, bot, wrap):
    sign_in(web)
    code = take_code(web)
    post_code(web, wrap % (code[6:] if wrap.startswith("KANAL") else code))
    assert pending(web)["state"] == "waiting"


def test_code_outside_a_channel_is_ignored(web, db, bot):
    sign_in(web)
    code = take_code(web)
    deliver(web, make=private_msg, text=code)
    deliver(web, make=group_msg, text=code)
    deliver(web, make=group_msg, text="/start " + code, kind="supergroup", chat_id=CHAT)
    assert pending(web)["state"] == "waiting"


@pytest.mark.parametrize("mark", [{"forward_origin": {"type": "channel"}}, {"forward_date": 1},
                                  {"forward_from_chat": {"id": 1}}])
def test_forwarded_code_proves_nothing(web, db, bot, mark):
    """Код опубликовал у себя посторонний, а админ чужого канала переслал пост к себе."""
    sign_in(web)
    code = take_code(web)
    data = channel_post(next(UID), code)
    data["channel_post"].update(mark)
    assert post_update(web, data).status_code == 200
    assert pending(web)["state"] == "waiting"
    post_code(web, code)  # тот же код, опубликованный в канале, по-прежнему годится
    assert pending(web)["state"] == "found"


def test_code_must_be_the_whole_post():
    code = "kanal-" + "a" * 22
    assert tg_channel.code_in(code) == code and tg_channel.code_in(" /start %s " % code) == code
    for text_value in (code + "b", "a" + code, code + " и текст", code[:-1], None, 5):
        assert tg_channel.code_in(text_value) is None


@pytest.mark.parametrize("chat_id", [-5, 5, -100123, -10012345678901234567])
def test_strange_channel_id_is_not_remembered(web, db, bot, chat_id):
    sign_in(web)
    assert tg_channel.redeem(db, take_code(web), chat_id, "Канал", None) is False
    db.rollback()
    assert pending(web)["state"] == "waiting"


def test_invisible_characters_are_removed_from_channel_title(web, db, bot):
    sign_in(web)
    post_code(web, take_code(web), title="Ку\u200bхни\u202e \u2028")
    assert pending(web)["channel_title"] == "Кухни"
    assert tg_channel._clean("Ку\u2028х\u2029ни") == "Кухни"
    assert tg_channel._clean("a\ud800\x00\x7f🙂") == "a🙂" and tg_channel._clean("\u200b ") is None


def test_expired_code_finds_nothing_and_expired_find_is_not_confirmed(web, db, bot):
    sign_in(web)
    code = take_code(web)
    db.execute(text("UPDATE tg_channel SET code_expires_at = now() - interval '1 second'"))
    db.commit()
    post_code(web, code)
    assert pending(web) is None and row(db).found_chat_id is None
    post_code(web, take_code(web))
    found_at = pending(web)["found_at"]
    db.execute(text("UPDATE tg_channel SET code_expires_at = now() - interval '1 second'"))
    db.commit()
    assert confirm(web, found_at).json() == {"error": "code_expired"} and bot.calls == []


def test_new_code_cancels_previous_code_and_found_channel(web, db, bot):
    sign_in(web)
    old = take_code(web)
    unlimit(db)
    code = take_code(web)
    post_code(web, old)
    assert pending(web)["state"] == "waiting"
    post_code(web, code)
    found_at = pending(web)["found_at"]
    take_code(web)
    assert pending(web)["state"] == "waiting"
    assert confirm(web, found_at).json() == {"error": "code_expired"}


@pytest.mark.parametrize("new", ["other.example", "www.example.org"])
@pytest.mark.parametrize("found", [True, False])
def test_code_taken_for_the_previous_site_does_not_allow_posts_about_the_new_one(web, db, bot, new, found):
    """Раунд 13: старое окно подтверждало канал, а анонсы включались для другого сайта."""
    sign_in(web)
    assert web.put("/api/site", headers=H, json={"url": "example.org"}).status_code == 200
    code = take_code(web)
    if found:
        post_code(web, code)
    found_at = (pending(web) or {}).get("found_at")
    assert web.put("/api/site", headers=H, json={"url": "example.org", "engine": "tilda"}).status_code == 200
    assert pending(web)["state"] == ("found" if found else "waiting")  # адрес прежний: код действует
    assert web.put("/api/site", headers=H, json={"url": new}).status_code == 200
    if not found:
        post_code(web, code)
    assert pending(web) is None
    assert confirm(web, found_at).json() == {"error": "code_expired"} and bot.calls == []
    unlimit(db)
    post_code(web, take_code(web))
    assert pending(web)["site"] == f"https://{new}"  # новый сайт называет сервер, не окно
    unlimit(db)
    assert confirm(web).json()["autopost"] is True  # для нового сайта согласие дают заново


def test_codes_are_not_issued_more_often_than_interval(web, db, bot):
    sign_in(web)
    take_code(web)
    r = web.post(URL + "/code", headers=H)
    assert (r.status_code, r.json()) == (429, {"error": "rate_limited"}) and r.headers["retry-after"] == "10"
    unlimit(db)
    take_code(web)


def test_two_clients_codes_do_not_mix(web, db, bot, gw):
    sign_in(web)
    other = web_user(gw, "4004", "kirill")
    mine, his = take_code(web), take_code(other)
    post_code(web, his, chat_id=-1005555555555, title="Канал Кирилла")
    assert pending(web)["state"] == "waiting" and pending(other)["channel_title"] == "Канал Кирилла"
    post_code(web, mine)
    assert confirm(web).json()["status"] == "active" and confirm(other).json()["status"] == "active"
    rows = {r.chat_id for r in db.scalars(select(TgChannel))}
    assert rows == {str(CHAT), "-1005555555555"}


def test_digest_link_in_channel_still_works(web, db, bot):
    """Код сводок (/start без приставки) и код канала для анонсов не путаются."""
    sign_in(web)
    code = take_code(web)
    deliver(web, text="/start " + "A" * 22)
    assert pending(web)["state"] == "waiting" and db.scalar(select(NotifyChat)) is None
    post_code(web, code)
    assert db.scalar(select(NotifyChat)) is None


# ---- подтверждение ---------------------------------------------------------------------------------------------------

def test_without_consent_or_with_old_text_nothing_saved(web, db, bot):
    sign_in(web)
    post_code(web, take_code(web))
    r = confirm(web, consent=False)
    assert (r.status_code, r.json()) == (422, {"error": "consent_required"})
    r = confirm(web, consent_version="1999-01-01")
    assert (r.status_code, r.json()) == (409, {"error": "consent_outdated"})
    for bad in ({"consent": "true"}, {"consent": 1}, {"extra": "x"}, {"chat_id": "-1005555555555"}):
        assert confirm(web, **bad).status_code == 422
    assert row(db).status == "revoked" and bot.calls == []


def test_confirm_without_find_or_with_other_find_is_refused(web, db, bot):
    sign_in(web)
    assert confirm(web).json() == {"error": "code_expired"}
    take_code(web)
    assert confirm(web).json() == {"error": "code_expired"}
    db.rollback()
    unlimit(db)
    post_code(web, take_code(web))
    # в другой вкладке нашли другой канал: владелец подтверждает не то, что видит
    assert confirm(web, "2026-12-21T10:00:00+00:00").json() == {"error": "code_expired"}
    assert bot.calls == []


@pytest.mark.parametrize("setup,status,code", [
    (lambda b: setattr(b, "token_ok", False), 409, "bot_unavailable"),
    (lambda b: setattr(b, "chat_found", False), 422, "channel_not_found"),
    (lambda b: setattr(b, "chat_type", "supergroup"), 422, "not_channel"),
    (lambda b: setattr(b, "chat_id", -1009999999999), 422, "unexpected"),
    (lambda b: setattr(b, "member", {"status": "member"}), 422, "bot_not_admin"),
    (lambda b: setattr(b, "member", {"status": "left"}), 422, "bot_not_admin"),
    (lambda b: setattr(b, "member", {"status": "administrator", "can_post_messages": False}), 422, "no_post_right"),
    (lambda b: setattr(b, "member", {"status": "administrator"}), 422, "no_post_right"),
    (lambda b: setattr(b, "network_down", True), 422, "network"),
])
def test_unverified_channel_is_not_saved_and_can_be_confirmed_after_fix(web, db, bot, setup, status, code):
    sign_in(web)
    post_code(web, take_code(web))
    setup(bot)
    r = confirm(web)
    assert (r.status_code, r.json()) == (status, {"error": code})
    assert row(db).status == "revoked" and row(db).chat_id is None
    unlimit(db)
    bot.__init__()  # клиент исправил: тот же найденный канал подтверждается без нового кода
    assert confirm(web).json()["status"] == "active"


def test_replacing_channel_keeps_previous_until_confirmed(web, db, bot):
    sign_in(web)
    connect(web)
    unlimit(db)
    post_code(web, take_code(web), chat_id=-1005555555555, title="Новый")
    assert row(db).status == "active" and row(db).chat_id == str(CHAT)
    bot.member = {"status": "member"}
    assert confirm(web).json() == {"error": "bot_not_admin"}
    assert row(db).status == "active" and row(db).chat_id == str(CHAT)
    unlimit(db)
    bot.member = {"status": "administrator", "can_post_messages": True}
    assert confirm(web).status_code == 200 and row(db).chat_id == "-1005555555555"


def test_rate_limit_one_call_per_interval(web, db, bot):
    sign_in(web)
    post_code(web, take_code(web))
    bot.member = {"status": "member"}
    assert confirm(web).status_code == 422
    r = confirm(web)
    assert (r.status_code, r.json()) == (429, {"error": "rate_limited"}) and r.headers["retry-after"] == "10"


def test_new_code_during_check_wins(web, db, bot):
    """Пока сервер спрашивал Telegram, владелец выдал новый код: старый найденный канал уже не подключается."""
    sign_in(web)
    post_code(web, take_code(web))
    cid, found_at, bind = row(db).client_id, pending(web)["found_at"], db.get_bind()

    class Slow(tg_channel.Checker):
        def check(self, token, chat_id):
            with Session(bind=bind) as other:
                tg_channel.issue_code(other, cid, owner_of(other, cid))
            return tg_channel.Report(None, chat_id=chat_id)

    with pytest.raises(tg_channel.ConnectError) as e:
        tg_channel.confirm(db, Slow(), cid, owner_of(db, cid), found_at, consent=True,
                           consent_version=VERSION)
    assert e.value.code == "code_expired" and row(db).status == "revoked"


def test_nul_in_channel_title_does_not_break_save(web, db, bot):
    sign_in(web)
    bot.title = "Кухни\x00 заметки\x07"
    post_code(web, take_code(web), title="Кухни\x00!")
    assert pending(web)["channel_title"] == "Кухни!"
    assert confirm(web).status_code == 200 and row(db).chat_title == "Кухни заметки"


def test_disconnect_erases_everything_and_is_idempotent(web, db, bot):
    sign_in(web)
    connect(web)
    unlimit(db)
    take_code(web)
    r = web.delete(URL, headers=H)
    assert (r.status_code, r.json()) == (200, {"disconnected": True})
    stored = row(db)
    assert stored.status == "revoked" and stored.chat_id is None and stored.code_sha256 is None
    assert stored.bot_username is None and stored.chat_title is None
    assert web.delete(URL, headers=H).json() == {"error": "not_connected"}
    assert web.get(URL).json()["status"] == "none"
    unlimit(db)  # канал снова можно подключить
    assert connect(web).status_code == 200


def test_disconnect_of_replaced_channel_is_refused(web, db, bot):
    """Вопрос «Отключить?» открыт до замены канала (Issue #1206, раунд 14)."""
    sign_in(web)
    shown = connect(web).json()["version"]
    unlimit(db)
    assert connect(web).json()["version"] != shown
    r = web.delete(URL, params={"expected": shown}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "connection_changed"})
    assert row(db).status == "active" and row(db).chat_id == str(CHAT)
    fresh = web.get(URL).json()["version"]
    assert web.delete(URL, params={"expected": fresh}, headers=H).json() == {"disconnected": True}
    assert web.delete(URL, params={"expected": fresh}, headers=H).json() == {"error": "not_connected"}  # повтор



# ---- один канал у одного клиента -------------------------------------------------------------------------------------

def test_channel_cannot_be_taken_from_working_connection(web, db, bot, gw):
    sign_in(web)
    assert connect(web).status_code == 200
    cid = row(db).client_id
    other = web_user(gw, "4004", "kirill")
    r = connect(web, other)
    assert (r.status_code, r.json()) == (409, {"error": "channel_taken"})
    db.expire_all()
    held = db.scalars(select(TgChannel).where(TgChannel.chat_id.is_not(None))).all()
    assert [(r.client_id, r.status) for r in held] == [(cid, "active")]


def test_new_owner_takes_channel_after_removing_the_bot(web, db, bot, gw):
    """Канал сменил владельца: новый убирает бота, добавляет снова и публикует свой код. Прежний клиент вернуть себе
    канал кнопкой не может, хотя бот там снова администратор."""
    sign_in(web)
    connect(web)
    past(db)
    deliver(web, make=member_update, chat_id=CHAT, status="left", chat_type="channel")
    assert row(db).reason == "bot_removed"
    unlimit(db)
    r = web.post(URL + "/check", headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "reconnect_needed"})
    other = web_user(gw, "4004", "kirill")
    assert connect(web, other).json()["status"] == "active"
    db.expire_all()
    first = db.scalar(select(TgChannel).where(TgChannel.status == "revoked"))
    assert first.reason == "channel_released" and first.chat_id is None
    assert web.get(URL).json()["reason"] == "channel_released"
    released = db.scalars(select(AuditLog).where(AuditLog.action == "tg.disconnect")).all()
    assert len(released) == 1 and released[0].client_id == first.client_id


def test_old_client_bot_token_is_erased_on_reconnect_and_disconnect(web, db, bot):
    """Подключение времен решения 810: токен бота клиента не используется и стирается при первом же действии."""
    sign_in(web)
    for act in (lambda: connect(web), lambda: web.delete(URL, headers=H)):
        connect(web)
        db.execute(text("UPDATE tg_channel SET token_enc = :b, token_last4 = 'wxyz', status = 'needs_action', "
                        "reason = 'bot_changed'"), {"b": b"x"})
        db.commit()
        unlimit(db)
        assert "wxyz" not in web.get(URL).text
        assert act().status_code == 200
        assert row(db).token_enc is None and row(db).token_last4 is None
        unlimit(db)


def test_two_clients_confirm_one_channel_at_once(web, db, bot, gw):
    """Второй успел закрепить канал между проверкой и записью: отвечает уникальный индекс, а не ошибка 500."""
    sign_in(web)
    post_code(web, take_code(web))
    cid, found_at, bind = row(db).client_id, pending(web)["found_at"], db.get_bind()
    web_user(gw, "4004", "kirill")
    rival = db.scalar(select(Client.id).where(Client.id != cid))
    db.rollback()
    original = tg_channel._audit

    def rush(session, client_id, user_id, action, **kw):
        if action == "tg.connect":
            with Session(bind=bind) as other:
                other.add(TgChannel(client_id=rival, status="active", chat_id=str(CHAT)))
                other.commit()
        original(session, client_id, user_id, action, **kw)

    with pytest.MonkeyPatch.context() as mp, pytest.raises(tg_channel.ConnectError) as e:
        mp.setattr(tg_channel, "_audit", rush)
        tg_channel.confirm(db, tg_channel.Checker(transport=bot.transport), cid, owner_of(db, cid), found_at,
                           consent=True, consent_version=VERSION)
    assert e.value.code == "channel_taken"
    db.expire_all()
    assert db.scalar(select(TgChannel.client_id).where(TgChannel.status == "active")) == rival


def test_clients_swapping_channels_do_not_deadlock(web, db, bot, gw):
    """А держит канал P и подтверждает Q, Б держит Q и подтверждает P, оба прежних подключения ждут действия."""
    sign_in(web)
    other_chat = -1009876543210
    assert connect(web).status_code == 200
    rival = web_user(gw, "4004", "kirill")
    assert connect(web, rival, other_chat).status_code == 200
    unlimit(db)
    post_code(web, take_code(web), other_chat)
    post_code(web, take_code(rival), CHAT)
    db.execute(text("UPDATE tg_channel SET status = 'needs_action', reason = 'bot_removed'"))
    db.commit()
    jobs = [(r.client_id, tg_channel._iso(r.found_at)) for r in db.scalars(select(TgChannel)).all()]
    db.rollback()
    bind, start = db.get_bind(), threading.Barrier(2)

    class Together(tg_channel.Checker):
        def check(self, token, chat_id):
            report = super().check(token, chat_id)
            start.wait(10)
            return report

    def run(job):
        with Session(bind=bind) as session:
            tg_channel.confirm(session, Together(transport=bot.transport), job[0], owner_of(session, job[0]), job[1],
                               consent=True, consent_version=VERSION)

    with ThreadPoolExecutor(2) as pool:
        for done in [pool.submit(run, job) for job in jobs]:
            done.result(timeout=30)
    db.expire_all()
    assert {r.status for r in db.scalars(select(TgChannel)).all()} == {"active"}


def test_database_refuses_second_owner_of_channel(web, db, bot, gw):
    sign_in(web)
    connect(web)
    web_user(gw, "4004", "kirill")
    free = db.scalar(select(Client.id).where(Client.id != row(db).client_id))
    with pytest.raises(IntegrityError):
        db.execute(text("INSERT INTO tg_channel (id, client_id, status, chat_id, created_at, updated_at) "
                        "VALUES (:i, :c, 'active', :h, now(), now())"), {"i": uuid.uuid4(), "c": free, "h": str(CHAT)})
    db.rollback()


# ---- бот в канале: события Telegram ----------------------------------------------------------------------------------

def rights(uid, can_post, status="administrator", date=None):
    u = member_update(uid, CHAT, status, chat_type="channel", date=date)
    u["my_chat_member"]["new_chat_member"]["can_post_messages"] = can_post
    return u


def test_bot_removed_from_channel_stops_publishing(web, db, bot):
    sign_in(web)
    connect(web)
    past(db)
    deliver(web, make=member_update, chat_id=CHAT, status="kicked", chat_type="channel")
    j = web.get(URL).json()
    assert j["status"] == "needs_action" and j["reason"] == "bot_removed"
    assert tg_channel.load(db, row(db).client_id) is None
    assert db.scalar(select(AuditLog).where(AuditLog.action == "tg.needs_action")) is not None


def test_lost_right_returns_by_check_but_removed_bot_does_not(web, db, bot):
    sign_in(web)
    connect(web)
    past(db)
    deliver(web, make=rights, can_post=False)
    assert row(db).reason == "no_post_right"
    unlimit(db)
    assert web.post(URL + "/check", headers=H).json()["status"] == "active"
    deliver(web, make=rights, can_post=False)
    deliver(web, make=member_update, chat_id=CHAT, status="left", chat_type="channel")
    assert row(db).reason == "bot_removed"  # сильнее «нет права»
    unlimit(db)
    assert web.post(URL + "/check", headers=H).json() == {"error": "reconnect_needed"}
    assert connect(web).json()["status"] == "active"


def test_stale_or_foreign_member_event_changes_nothing(web, db, bot):
    sign_in(web)
    connect(web)
    deliver(web, make=member_update, chat_id=CHAT, status="left", chat_type="channel", date=tg_now() - 600)
    deliver(web, make=member_update, chat_id=-1005555555555, status="left", chat_type="channel")
    past(db)
    deliver(web, make=rights, can_post=True)
    assert row(db).status == "active"


def test_member_event_of_the_same_second_counts(web, db, bot):
    """Время события Telegram в целых секундах: событие сразу после подключения «раньше» его на доли секунды."""
    sign_in(web)
    connect(web)
    at = row(db).created_at
    db.rollback()
    tg_channel.on_bot_member(db, CHAT, {"status": "left"}, at - timedelta(milliseconds=900))
    db.commit()
    assert row(db).reason == "bot_removed"


def test_late_loss_of_right_does_not_override_newer_check(web, db, bot):
    """Раунд 14, п. 24: право сняли и вернули, проверка прошла, и только потом дошло событие о снятии."""
    sign_in(web)
    connect(web)
    past(db)
    unlimit(db)
    assert web.post(URL + "/check", headers=H).json()["status"] == "active"
    deliver(web, make=rights, can_post=False, date=tg_now() - 5)
    assert row(db).status == "active" and tg_channel.load(db, row(db).client_id) is not None
    deliver(web, make=rights, can_post=False, date=tg_now() + 1)  # свежая потеря права учитывается
    assert row(db).reason == "no_post_right"


@pytest.mark.parametrize("member,reason", [({"status": "left"}, "bot_removed"),
                                           ({"status": "administrator", "can_post_messages": False}, "no_post_right")])
def test_loss_during_repeated_confirm_is_not_overwritten(web, db, bot, member, reason):
    """Тот же канал подключают заново, а весть о потере доступа пришла, пока Telegram отвечал: «подключен» не пишем."""
    sign_in(web)
    connect(web)
    past(db)
    unlimit(db)
    post_code(web, take_code(web))
    seen, bind, cid = pending(web)["found_at"], db.get_bind(), row(db).client_id

    class Late(tg_channel.Checker):
        def check(self, token, chat_id):
            with Session(bind=bind) as other:
                tg_channel.on_bot_member(other, CHAT, member, now())
                other.commit()
            return super().check(token, chat_id)

    user = owner_of(db, cid)
    db.rollback()
    with pytest.raises(tg_channel.ConnectError) as e:
        tg_channel.confirm(db, Late(transport=bot.transport), cid, user, seen, consent=True, consent_version=VERSION)
    assert e.value.code == reason and row(db).status == "needs_action"
    unlimit(db)
    assert confirm(web, seen).json()["status"] == "active"  # тупика нет: тот же найденный канал подтверждают снова


@pytest.mark.parametrize("lost,reason", [
    ({"make": member_update, "status": "left", "chat_type": "channel"}, "bot_removed"),
    ({"make": rights, "can_post": False}, "no_post_right"),
])
def test_loss_while_connection_was_being_saved_counts(web, db, bot, lost, reason):
    """Telegram ответил, запись подключения ждала блокировку, а право за это время сняли."""
    sign_in(web)
    connect(web)
    db.execute(text("UPDATE tg_channel SET created_at = created_at + interval '30 seconds'"))
    db.commit()
    if reason == "bot_removed":
        lost = {**lost, "chat_id": CHAT}
    deliver(web, **lost)
    assert row(db).reason == reason


def test_failed_check_does_not_vouch_for_the_right(web, db, bot):
    """Telegram не ответил: о правах ничего не узнали, событие до этой проверки действует."""
    sign_in(web)
    connect(web)
    past(db)
    unlimit(db)
    checked = row(db).checked_at
    bot.network_down = True
    assert web.post(URL + "/check", headers=H).json()["problem"] == "network"
    assert row(db).checked_at == checked
    deliver(web, make=rights, can_post=False, date=tg_now() - 5)
    assert row(db).reason == "no_post_right"


def test_late_removal_needs_new_code_even_after_check(web, db, bot):
    """Бота убирали после подключения: его возвращение кнопкой «Проверить» не доказывает, чей теперь канал."""
    sign_in(web)
    connect(web)
    past(db)
    unlimit(db)
    web.post(URL + "/check", headers=H)
    deliver(web, make=member_update, chat_id=CHAT, status="left", chat_type="channel", date=tg_now() - 5)
    assert row(db).reason == "bot_removed"


@pytest.mark.parametrize("still_lost", [True, False])
def test_event_during_check_makes_it_ask_again(web, db, bot, still_lost):
    """Весть о праве пришла, пока шла проверка: новее ее ответ или старее, решает второй вопрос Telegram."""
    sign_in(web)
    connect(web)
    past(db)
    unlimit(db)
    cid, bind, asked = row(db).client_id, db.get_bind(), []
    lost = {"status": "administrator", "can_post_messages": False}

    class Late(tg_channel.Checker):
        def check(self, token, chat_id):
            asked.append(1)
            if len(asked) == 1:
                with Session(bind=bind) as other:
                    tg_channel.on_bot_member(other, CHAT, lost, now())
                    other.commit()
                return tg_channel.Report(None, chat_id=chat_id, chat_title="Кухни")
            return tg_channel.Report("no_post_right" if still_lost else None, chat_id=chat_id, chat_title="Кухни")

    tg_channel.recheck(db, Late(), cid, None)
    assert len(asked) == 2 and row(db).status == ("needs_action" if still_lost else "active")


class Around(tg_channel.Checker):
    """Настоящая проверка поддельного Telegram; before и after выполняются в других сеансах вокруг первого ответа."""

    def __init__(self, db, bot, before=None, after=None):
        super().__init__(transport=bot.transport)
        self.bind, self.before, self.after, self.asked = db.get_bind(), before, after, 0

    def _run(self, step):
        if step is not None and self.asked == 1:
            with Session(bind=self.bind) as other:
                step(other)
                other.commit()

    def check(self, token, chat_id):
        self.asked += 1
        self._run(self.before)
        report = super().check(token, chat_id)
        self._run(self.after)
        return report


LOST = {"status": "administrator", "can_post_messages": False}


def test_overlapping_check_does_not_drop_newer_refusal(web, db, bot):
    """Приемка 1431, Ж1: А видела «право есть» и записала первой, пока Б уже держала ответ «права нет»."""
    sign_in(web)
    connect(web)
    past(db)
    unlimit(db)
    cid = row(db).client_id
    db.rollback()

    def other_check_said_ok(other):
        other.execute(text("UPDATE tg_channel SET checked_at = now(), updated_at = now()"))

    bot.member = LOST
    checker = Around(db, bot, after=other_check_said_ok)
    stored, problem = tg_channel.recheck(db, checker, cid, None)
    assert (stored.status, stored.reason, problem) == ("needs_action", "no_post_right", None)
    assert checker.asked == 2 and tg_channel.load(db, cid) is None


def test_second_loss_of_right_during_check_is_not_missed(web, db, bot):
    """Приемка 1431, Ж2: право вернули, «Проверить» получила «есть», и до записи его сняли снова."""
    sign_in(web)
    connect(web)
    past(db)
    deliver(web, make=rights, can_post=False)
    assert row(db).reason == "no_post_right"
    unlimit(db)
    cid = row(db).client_id
    db.rollback()

    def lost_again(other):
        bot.member = LOST
        tg_channel.on_bot_member(other, CHAT, LOST, now())

    checker = Around(db, bot, after=lost_again)
    tg_channel.recheck(db, checker, cid, None)
    assert checker.asked == 2 and row(db).reason == "no_post_right"


def test_second_loss_of_right_during_confirm_is_not_missed(web, db, bot):
    """То же при повторном подтверждении канала, который уже ждал права."""
    sign_in(web)
    connect(web)
    past(db)
    deliver(web, make=rights, can_post=False)
    unlimit(db)
    post_code(web, take_code(web))
    seen, cid = pending(web)["found_at"], row(db).client_id
    user = owner_of(db, cid)
    db.rollback()
    checker = Around(db, bot, after=lambda other: tg_channel.on_bot_member(other, CHAT, LOST, now()))
    with pytest.raises(tg_channel.ConnectError) as e:
        tg_channel.confirm(db, checker, cid, user, seen, consent=True, consent_version=VERSION)
    assert e.value.code == "no_post_right" and row(db).status == "needs_action"


@pytest.mark.parametrize("reason", ["bot_removed", "bot_changed", "bot_not_admin", "channel_not_found", "not_channel"])
def test_repeated_loss_does_not_weaken_stronger_reason(web, db, bot, reason):
    """Приемка 1435, З1: «нет права» поверх этих причин вернуло бы канал кнопкой «Проверить» без нового кода."""
    sign_in(web)
    connect(web)
    past(db)
    db.execute(text("UPDATE tg_channel SET status = 'needs_action', reason = :r"), {"r": reason})
    db.commit()
    before = row(db).updated_at
    deliver(web, make=rights, can_post=False)
    assert row(db).reason == reason and row(db).updated_at == before


def test_row_deleted_during_second_question(web, db, bot):
    """Приемка 1435, З2: строку удалили, пока Telegram отвечал второй раз: понятный отказ, а не ошибка 500."""
    sign_in(web)
    connect(web)
    past(db)
    unlimit(db)
    cid, bind, asked = row(db).client_id, db.get_bind(), []
    db.rollback()

    class Changing(tg_channel.Checker):
        def check(self, token, chat_id):
            asked.append(1)
            with Session(bind=bind) as other:
                other.execute(text("UPDATE tg_channel SET updated_at = clock_timestamp()" if len(asked) == 1
                                   else "DELETE FROM tg_channel"))
                other.commit()
            return tg_channel.Report("no_post_right", chat_id=chat_id)

    with pytest.raises(tg_channel.ConnectError) as e:
        tg_channel.recheck(db, Changing(), cid, None)
    assert e.value.code == "not_connected" and len(asked) == 2


@pytest.mark.parametrize("changes", [1, 9])
def test_second_question_is_the_last_and_sets_the_check_time(web, db, bot, changes):
    """Приемка 1435, З4: вопросов не больше двух, а время проверки это время того вопроса, чей ответ записан."""
    sign_in(web)
    connect(web)
    past(db)
    unlimit(db)
    cid, bind, asked = row(db).client_id, db.get_bind(), []
    before = row(db).checked_at
    db.rollback()

    class Changing(tg_channel.Checker):
        def check(self, token, chat_id):
            asked.append(now())
            if len(asked) <= changes:
                with Session(bind=bind) as other:
                    other.execute(text("UPDATE tg_channel SET updated_at = clock_timestamp()"))
                    other.commit()
            return tg_channel.Report(None, chat_id=chat_id, chat_title="Кухни")

    tg_channel.recheck(db, Changing(), cid, None)
    assert len(asked) == 2
    checked = row(db).checked_at
    assert checked == before if changes > 1 else asked[0] < checked <= asked[1]


def test_removed_channel_stays_disconnected_after_repeated_loss(web, db, bot):
    """Весть о праве действует только на живое подключение: отключенную строку она не оживляет."""
    sign_in(web)
    connect(web)
    past(db)
    web.delete(URL, headers=H)
    tg_channel.on_bot_member(db, CHAT, LOST, now())
    db.commit()
    assert row(db).status == "revoked"


@pytest.mark.parametrize("way", ["check", "confirm"])
def test_checked_at_is_when_the_question_was_asked(web, db, bot, way):
    """Право сняли, пока Telegram отвечал: ответ мог быть собран раньше, поэтому отсчет от вопроса, а не от записи."""
    sign_in(web)
    connect(web)
    past(db)
    unlimit(db)
    if way == "confirm":
        post_code(web, take_code(web))
        seen = pending(web)["found_at"]
    cid, asked = row(db).client_id, []
    user = owner_of(db, cid)
    db.rollback()
    checker = Around(db, bot, before=lambda other: asked.append(now()))
    if way == "check":
        tg_channel.recheck(db, checker, cid, user)
    else:
        tg_channel.confirm(db, checker, cid, user, seen, consent=True, consent_version=VERSION)
    stored = row(db)
    assert stored.status == "active" and stored.checked_at <= asked[0]


def test_row_deleted_during_confirm_is_a_plain_refusal(web, db, bot):
    sign_in(web)
    post_code(web, take_code(web))
    seen, cid = pending(web)["found_at"], row(db).client_id
    user = owner_of(db, cid)
    db.rollback()
    checker = Around(db, bot, after=lambda other: other.execute(text("DELETE FROM tg_channel")))
    with pytest.raises(tg_channel.ConnectError) as e:
        tg_channel.confirm(db, checker, cid, user, seen, consent=True, consent_version=VERSION)
    assert e.value.code == "code_expired" and row(db) is None


def test_bot_change_overrides_lost_right(web, db, bot):
    """«Нет права» снимается кнопкой «Проверить», но нового бота в канале нет: нужен новый код."""
    sign_in(web)
    connect(web)
    past(db)
    deliver(web, make=rights, can_post=False)
    assert tg_channel.bot_changed(db) == 1
    db.commit()
    assert row(db).reason == "bot_changed"


def test_other_bot_or_no_bot_makes_channels_wait(web, db, bot):
    sign_in(web)
    connect(web)
    unlimit(db)
    take_code(web)
    admin = SimpleNamespace(id=None, platform_role="super_admin")
    bot_mod.remove(db, admin, FakeTelegram().transport)
    stored = row(db)
    assert stored.status == "needs_action" and stored.reason == "bot_changed" and stored.code_sha256 is None
    unlimit(db)
    assert web.post(URL + "/check", headers=H).json() == {"error": "reconnect_needed"}


def test_bot_removed_from_a_channel_while_the_bot_is_changed(web, db, bot):
    """Событие Telegram держит канал и ждет замок оповещений команды, удаление бота берет их наоборот."""
    sign_in(web)
    connect(web)
    past(db)
    admin = SimpleNamespace(id=None, platform_role="super_admin")

    def remove():
        with Session(bind=db.get_bind()) as s:
            return bot_mod.remove(s, admin, FakeTelegram().transport)

    _, removed = meet_at(db, lambda: deliver(web, make=member_update, chat_id=CHAT, status="left", chat_type="channel"),
                         r"pg_advisory_xact_lock", remove)
    db.expire_all()
    assert removed is True and row(db).reason == "bot_changed"


def test_new_token_of_the_same_bot_keeps_channels(web, db, bot):
    sign_in(web)
    connect(web)
    configure_bot(db, FakeTelegram())
    assert row(db).status == "active"
    db.execute(text("UPDATE platform_secret SET model = '@drugoy_bot'"))
    db.commit()
    configure_bot(db, FakeTelegram())
    assert row(db).reason == "bot_changed"


# ---- проверка заново -------------------------------------------------------------------------------------------------

def test_check_ok_keeps_active(web, db, bot):
    sign_in(web)
    connect(web)
    unlimit(db)
    r = web.post(URL + "/check", headers=H)
    assert r.status_code == 200 and r.json()["status"] == "active" and "problem" not in r.json()


def test_check_without_access(web, db, bot):
    sign_in(web)
    assert web.post(URL + "/check", headers=H).json() == {"error": "not_connected"}


@pytest.mark.parametrize("setup,reason", [
    (lambda b: setattr(b, "member", {"status": "left"}), "bot_not_admin"),
    (lambda b: setattr(b, "member", {"status": "administrator", "can_post_messages": False}), "no_post_right"),
    (lambda b: setattr(b, "chat_found", False), "channel_not_found"),
])
def test_check_marks_permanent_problem_needs_action(web, db, bot, setup, reason):
    sign_in(web)
    connect(web)
    unlimit(db)
    setup(bot)
    j = web.post(URL + "/check", headers=H).json()
    assert j["status"] == "needs_action" and j["reason"] == reason
    assert tg_channel.state(db, row(db).client_id) == "needs_action"
    assert tg_channel.load(db, row(db).client_id) is None  # публикатор канал не получает, строки ждут


def test_our_token_or_network_failure_is_not_blamed_on_client(web, db, bot):
    sign_in(web)
    connect(web)
    unlimit(db)
    bot.network_down = True
    j = web.post(URL + "/check", headers=H).json()
    assert j["status"] == "active" and j["problem"] == "network"
    unlimit(db)
    bot.network_down, bot.token_ok = False, False
    assert web.post(URL + "/check", headers=H).json() == {"error": "bot_unavailable"}
    assert row(db).status == "active"


def test_check_result_does_not_override_removed_bot(web, db, bot):
    """Проверка успела спросить Telegram до того, как бота убрали: «годен» не затирает «бота убрали»."""
    sign_in(web)
    connect(web)
    past(db)
    unlimit(db)
    cid, bind = row(db).client_id, db.get_bind()

    class Late(tg_channel.Checker):
        def check(self, token, chat_id):
            with Session(bind=bind) as other:
                tg_channel.on_bot_member(other, CHAT, {"status": "left"}, now() + timedelta(seconds=1))
                other.commit()
            return tg_channel.Report(None, chat_id=chat_id, chat_title="Кухни")

    tg_channel.recheck(db, Late(), cid, None)
    assert row(db).reason == "bot_removed"


def test_check_result_does_not_touch_new_connection(web, db, bot):
    """Пока шла проверка, тот же канал подключили заново: отказ прежней проверки его не гасит."""
    sign_in(web)
    connect(web)
    unlimit(db)
    cid, bind, asked = row(db).client_id, db.get_bind(), []

    class Late(tg_channel.Checker):
        def check(self, token, chat_id):
            asked.append(1)
            with Session(bind=bind) as other:
                other.execute(text("UPDATE tg_channel SET created_at = now() + interval '1 second'"))
                other.commit()
            return tg_channel.Report("bot_not_admin", chat_id=chat_id)

    tg_channel.recheck(db, Late(), cid, None)
    assert row(db).status == "active" and len(asked) == 1  # о новом подключении эта проверка не спрашивает


def test_check_is_rate_limited(web, db, bot):
    sign_in(web)
    connect(web)
    unlimit(db)
    assert web.post(URL + "/check", headers=H).status_code == 200
    calls = len(bot.calls)
    r = web.post(URL + "/check", headers=H)
    assert (r.status_code, r.json()) == (429, {"error": "rate_limited"}) and len(bot.calls) == calls


def test_service_hold_blocks_connection_and_calls(web, db, bot):
    sign_in(web)
    connect(web)
    unlimit(db)
    db.execute(text("UPDATE client SET status = 'closed'"))
    db.commit()
    before = len(bot.calls)
    for path in ("/code", "/check"):
        r = web.post(URL + path, headers=H)
        assert (r.status_code, r.json()) == (409, {"error": "service_hold"})
    assert confirm(web).json() == {"error": "service_hold"} and len(bot.calls) == before


# ---- автоматические анонсы -------------------------------------------------------------------------------------------

def autopost(db):
    db.expire_all()
    return db.scalar(select(ChannelAutopost))


def test_confirm_is_the_permission_and_disconnect_ends_it(web, db, bot):
    sign_in(web)
    code = take_code(web)
    post_code(web, code)
    assert autopost(db) is None and "autopost" not in web.get(URL).json()  # канал только найден
    assert confirm(web).json()["autopost"] is True
    allowed = autopost(db)
    assert allowed.enabled and allowed.target == str(CHAT) and allowed.updated_by is not None
    assert web.delete(URL, headers=H).status_code == 200
    assert autopost(db).enabled is False


def test_switch_turns_announcements_off_and_on(web, db, bot):
    sign_in(web)
    assert web.put(URL + "/autopost", json={"enabled": True}, headers=H).json() == {"error": "not_connected"}
    assert autopost(db) is None
    connect(web)
    since = autopost(db).since
    r = web.put(URL + "/autopost", json={"enabled": False}, headers=H)
    assert r.status_code == 200 and r.json()["autopost"] is False and r.json()["status"] == "active"
    assert web.get(URL).json()["autopost"] is False
    r = switch(web, True)
    assert r.json()["autopost"] is True and autopost(db).since > since  # старые статьи после паузы не пойдут
    assert web.put(URL + "/autopost", json={"enabled": True}, headers={}).status_code == 403
    assert web.put(URL + "/autopost", json={"enabled": "yes"}, headers=H).status_code == 422
    actions = db.scalars(select(AuditLog.action).where(AuditLog.action.like("autopost%"))
                         .order_by(AuditLog.id)).all()
    assert actions == ["autopost_on", "autopost_off", "autopost_on"]
    # проект передали, пока запрос выполнялся: прежний владелец анонсы не включит
    cid, user = db.execute(select(Membership.client_id, Membership.user_id)).one()
    db.execute(text("UPDATE membership SET role='member'"))
    db.commit()
    with pytest.raises(tg_channel.ConnectError) as e:
        tg_channel.set_autopost(db, cid, user, False)
    assert e.value.code == "owner_only" and autopost(db).enabled is True


def switch(c, enabled, seen=None):
    """Нажатие на переключатель: вместе с решением уходит то, что показывал экран."""
    seen = seen or c.get(URL).json()
    return c.put(URL + "/autopost", json={"enabled": enabled, "expected": seen["autopost_version"]}, headers=H)


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("change", ["www", "domain", "channel", "same_channel", "permission"])
def test_old_switch_does_not_decide_for_another_site_or_channel(web, db, bot, change, enabled):
    """Раунд 14, п. 33: в другом окне сменили сайт, канал или само разрешение, старый экран ничего не меняет."""
    sign_in(web)
    web.put("/api/site", json={"url": "https://kuhni.ru"}, headers=H)
    connect(web)
    if enabled:
        switch(web, False)
    seen = web.get(URL).json()
    assert seen["site"] == "https://kuhni.ru" and seen["autopost"] is not enabled
    if change in ("www", "domain"):
        url = "https://www.kuhni.ru" if change == "www" else "https://novyi.ru"
        assert web.put("/api/site", json={"url": url}, headers=H).status_code == 200
    elif change == "permission":
        switch(web, not seen["autopost"])
    else:
        unlimit(db)
        assert connect(web, chat_id=CHAT if change == "same_channel" else CHAT - 1).status_code == 200
        if enabled:
            switch(web, False)
    before = autopost(db)
    before = (before.enabled, before.target, before.site_url, before.since, before.updated_at)
    db.rollback()
    r = switch(web, enabled, seen)
    assert (r.status_code, r.json()) == (409, {"error": "autopost_changed"})
    after = autopost(db)
    assert (after.enabled, after.target, after.site_url, after.since, after.updated_at) == before
    db.rollback()
    assert switch(web, enabled).json()["autopost"] is enabled  # по нынешним данным решение действует


def test_tab_of_previous_build_can_only_turn_off(web, db, bot):
    sign_in(web)
    connect(web)
    assert web.put(URL + "/autopost", json={"enabled": False}, headers=H).json()["autopost"] is False
    r = web.put(URL + "/autopost", json={"enabled": True}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "consent_outdated"}) and autopost(db).enabled is False


def test_switch_survives_checks_of_the_channel(web, db, bot):
    """Проверка канала разрешения не меняет: открытый экран остается годным."""
    sign_in(web)
    seen = connect(web).json()
    unlimit(db)
    web.post(URL + "/check", headers=H)
    assert switch(web, False, seen).json()["autopost"] is False


def test_switch_version_does_not_depend_on_database_time_zone(web, db, bot):
    """Приемка 1431, Ж3: сразу после подключения время из памяти в UTC, потом из базы в поясе ее сеанса."""
    sign_in(web)
    seen = connect(web).json()["autopost_version"]
    db.rollback()
    db.execute(text("SET LOCAL TIME ZONE 'Europe/Moscow'"))
    db.expire_all()
    stored = db.scalar(select(TgChannel))
    assert stored.created_at.utcoffset() == timedelta(hours=3)
    assert tg_channel.autopost_version(db, stored) == seen
    db.rollback()


def test_on_hold_switch_only_turns_off(web, db, bot):
    sign_in(web)
    connect(web)
    db.execute(text("UPDATE client SET status = 'closed'"))
    db.commit()
    r = web.put(URL + "/autopost", json={"enabled": True}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "service_hold"})
    assert web.put(URL + "/autopost", json={"enabled": False}, headers=H).json()["autopost"] is False


def test_released_channel_loses_permission_of_previous_client(web, db, bot, gw):
    sign_in(web)
    connect(web)
    past(db)
    deliver(web, make=member_update, chat_id=CHAT, status="left", chat_type="channel")
    unlimit(db)
    assert connect(web, web_user(gw, "4004", "kirill")).json()["autopost"] is True
    db.expire_all()
    assert sorted(a.enabled for a in db.scalars(select(ChannelAutopost))) == [False, True]


# ---- публикатор: канал tg --------------------------------------------------------------------------------------------

def test_live_source_gives_channel_only_for_active_access(web, db, bot):
    sign_in(web)
    cid = db.scalar(select(Client.id))
    src = LiveSource(SECRET, telegram_transport=bot.transport)
    assert src.get(db, cid, "tg") is None  # подключения нет: строки ждут
    connect(web)
    ch = src.get(db, cid, "tg")
    assert isinstance(ch, TelegramChannel) and ch.target() == str(CHAT) and ch.channel == "tg"
    assert ch.auto_reconcile is False
    unlimit(db)
    bot.member = {"status": "left"}
    web.post(URL + "/check", headers=H)
    assert src.get(db, cid, "tg") is None  # needs_action: ждем клиента
    tg_channel.revoke(db, cid, None)
    assert src.get(db, cid, "tg") is None
    assert src.get(db, cid, "max") is None


@pytest.mark.parametrize("field,value", [("token_ok", False), ("network_down", True)])
def test_broken_platform_bot_makes_rows_wait_not_fail(web, db, bot, field, value):
    sign_in(web)
    cid = db.scalar(select(Client.id))
    connect(web)
    setattr(bot, field, value)
    src = LiveSource(SECRET, telegram_transport=bot.transport)
    assert src.get(db, cid, "tg") is None and src.get(db, cid, "tg") is None
    if field == "token_ok":
        assert [m for m, _ in bot.calls].count("getMe") == 1  # один раз на запуск, а не на клиента
    assert row(db).status == "active"  # клиент ни при чем
    db.execute(text("DELETE FROM platform_secret"))
    db.commit()
    assert db.scalar(select(PlatformSecret)) is None
    assert LiveSource(SECRET, telegram_transport=bot.transport).get(db, cid, "tg") is None


def item(key=None):
    import uuid

    key = key or "echo-%s-%s-tg" % (uuid.uuid4(), uuid.uuid4())
    url = "https://kuhni.ru/kak-vybrat/"
    link = tp.article_link(url, tp.idempotency_token(key, SECRET))
    text = ("**Как выбрать кухню**\n\nТаблица размеров модулей, зазоров и проходов собрана в одном месте: сверьте "
            "планировку до замера. Внутри расчет глубины столешницы и ширины прохода между рядами.\n\n" + link)
    return Outgoing(key=key, channel="tg", slug="kak-vybrat", title="Как выбрать кухню", body=text,
                    published_on="2026-12-17", article_url=url)


def _image_type():
    """Контракт #806: `base.Image` из PR 812. Пока он не влит, те же поля в собственном классе; после слияния тесты
    берут настоящий класс и падают при расхождении полей."""
    from echo_api.publishing import base

    if hasattr(base, "Image"):
        return base.Image
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class Image:
        name: str
        role: str
        mime: str
        width: int
        height: int
        sha256: str
        alt: str
        data: bytes

    return Image


def cover_image(name="obl-1.png", mime="image/png", data=b"\x89PNG\r\n\x1a\n" + b"\x00" * 64, width=1200, height=630,
                role="cover"):
    return _image_type()(name=name, role=role, mime=mime, width=width, height=height, sha256="0" * 64,
                         alt="Кухня с островом", data=data)


def with_images(it, *images):
    """Исходящая публикация с картинками по контракту: `images` у Outgoing (PR 812), пока поля нет, тот же объект с
    атрибутом (Outgoing не замораживает атрибуты через __dict__ при frozen=False)."""
    try:
        return replace(it, images=tuple(images))
    except TypeError:  # поля images у Outgoing еще нет
        return SimpleNamespace(channel=it.channel, key=it.key, body=it.body, article_url=it.article_url,
                               images=tuple(images))


def channel(bot, **kw):
    return TelegramChannel(tp.TelegramApi(tp.TelegramConfig(TOKEN), bot.transport), str(CHAT), SECRET, **kw)


def test_publish_text_with_link_card(bot):
    out = channel(bot).publish(item())
    assert isinstance(out, Published) and out.external_id == "77" and out.url == "https://t.me/c/1234567890/77"
    method, fields = bot.calls[-1]
    assert method == "sendMessage" and fields["link_preview_options"]["url"].startswith("https://kuhni.ru/")


def test_publish_cover_goes_as_photo_with_caption(bot):
    cover = cover_image()
    inline = cover_image(name="tablica.png", role="inline", data=b"other")
    out = channel(bot).publish(with_images(item(), inline, cover))
    assert out.external_id == "77"
    method, fields = bot.calls[-1]
    assert method == "sendPhoto" and fields["chat_id"] == str(CHAT)
    fields_, files = bot.photos[-1]
    assert files["photo"] == ("obl-1.png", "image/png", cover.data)  # обложка, а не картинка текста
    assert "**" not in fields_["caption"] and fields_["caption"].count("utm_content=") == 1
    entities = json.loads(fields_["caption_entities"])
    assert entities[0]["type"] == "bold" and entities[0]["offset"] == 0
    assert "link_preview_options" not in fields_


def test_publish_hides_the_address_in_words_in_text_and_in_photo_caption(bot):
    ordinary = item()
    link = tp.article_link(ordinary.article_url, tp.idempotency_token(ordinary.key, SECRET))
    assert ordinary.body.count(link) == 1
    hidden = replace(ordinary, body=ordinary.body.replace(link, "и немного слов " * 10 + "[Читать статью](%s)" % link))
    channel(bot).publish(hidden)
    fields = bot.calls[-1][1]
    assert link not in fields["text"] and fields["link_preview_options"] == {"url": link}
    assert [e["url"] for e in fields["entities"] if e["type"] == "text_link"] == [link]
    channel(bot).publish(with_images(hidden, cover_image()))
    fields_, _ = bot.photos[-1]
    assert link not in fields_["caption"]
    assert [e["url"] for e in json.loads(fields_["caption_entities"]) if e["type"] == "text_link"] == [link]


def test_adapter_declares_media_support_and_cover_only_images_do_not_make_photo(bot):
    assert channel(bot).supports_media is True
    channel(bot).publish(with_images(item(), cover_image(name="tablica.png", role="inline")))
    assert bot.calls[-1][0] == "sendMessage"  # обложки нет: текст с карточкой ссылки


@pytest.mark.parametrize("kw", [dict(width=4000, height=100), dict(width=100, height=4000), dict(width=0, height=0),
                                dict(data=b"x" * 10_000_001)])
def test_cover_telegram_would_refuse_falls_back_to_text(bot, kw):
    channel(bot).publish(with_images(item(), cover_image(**kw)))
    assert [m for m, _ in bot.calls] == ["sendMessage"]  # не failed: анонс выходит без картинки


@pytest.mark.parametrize("name,mime", [("a b.png", "image/png"), ("x\r\ny.png", "image/png"),
                                       ("../a.png", "image/png")])
def test_photo_refuses_bad_file_name_or_type_without_request(bot, name, mime):
    with pytest.raises(Rejected):
        channel(bot).publish(with_images(item(), cover_image(name=name, mime=mime)))
    assert bot.calls == []


def test_photo_caption_over_limit_is_refused_without_request(bot):
    api = tp.TelegramApi(tp.TelegramConfig(TOKEN), bot.transport)
    with pytest.raises(tp.PostError):
        api.send_photo(str(CHAT), b"x", "a.png", "image/png", "я" * (tp.CAPTION_LIMIT + 1))
    assert bot.calls == []


def test_multipart_carries_unicode_and_binary_exactly():
    data = bytes(range(256)) + b"\r\n--echo\r\n"
    payload = {"chat_id": "-1001", "caption": "Кухня: «таблица»\nвторая строка", "caption_entities": [{"a": 1}]}
    packed, ctype = tp._multipart(payload, ("photo", "a.png", "image/png", data))
    fields, files = parse_multipart(packed, ctype)
    assert fields["caption"] == payload["caption"] and json.loads(fields["caption_entities"]) == [{"a": 1}]
    assert files["photo"][2] == data


@pytest.mark.parametrize("status,payload,exc,problem", [
    (401, {"ok": False, "error_code": 401, "description": "Unauthorized"}, NotSentFree, "token_invalid"),
    (403, {"ok": False, "error_code": 403, "description": "Forbidden: bot was kicked from the channel chat"}, Rejected,
     "bot_removed"),
    (400, {"ok": False, "error_code": 400, "description": "Bad Request: chat not found"}, Rejected,
     "channel_not_found"),
    (400, {"ok": False, "error_code": 400, "description": "Bad Request: not enough rights to send text messages"},
     Rejected, "no_post_right"),
    (400, {"ok": False, "error_code": 400, "description": "Bad Request: message text is empty"}, Rejected, None),
    (429, {"ok": False, "error_code": 429, "description": "Too Many Requests", "parameters": {"retry_after": 9}},
     NotSent, None),
    (502, {"ok": False, "description": "Bad Gateway"}, Unknown, None),
])
def test_access_refusals_are_reported_others_are_not(bot, status, payload, exc, problem):
    seen = []
    bot.send_reply = (status, payload)
    with pytest.raises(exc):
        channel(bot, on_access_problem=lambda reason, sent_at: seen.append(reason)).publish(item())
    assert seen == ([problem] if problem else [])


def test_access_problem_marks_needs_action_through_live_source(web, db, bot):
    sign_in(web)
    cid = db.scalar(select(Client.id))
    connect(web)
    src = LiveSource(SECRET, telegram_transport=bot.transport)
    ch = src.get(db, cid, "tg")
    bot.send_reply = (403, {"ok": False, "error_code": 403, "description": "Forbidden: bot was kicked"})
    with pytest.raises(Rejected):
        ch.publish(item())
    db.expire_all()
    assert row(db).status == "needs_action" and row(db).reason == "bot_removed"
    assert src.get(db, cid, "tg") is None
    assert db.scalar(select(AuditLog).where(AuditLog.action == "tg.needs_action")) is not None


REFUSED = {
    "bot_removed": (403, {"ok": False, "error_code": 403, "description": "Forbidden: bot was kicked"}),
    "no_post_right": (400, {"ok": False, "error_code": 400, "description": "Bad Request: not enough rights"}),
}


@pytest.mark.parametrize("meanwhile,reason,want", [
    ("reconnect", "bot_removed", "active"),
    ("reconnect", "no_post_right", "active"),
    ("check", "no_post_right", "active"),
    ("check", "bot_removed", "needs_action"),  # бота убирали: проверка этого не снимает, нужен новый код
    ("nothing", "bot_removed", "needs_action"),
    ("nothing", "no_post_right", "needs_action"),
])
def test_late_refusal_belongs_to_the_connection_it_was_sent_with(web, db, bot, meanwhile, reason, want):
    """Раунд 14, п. 31: пока шла отправка, канал подключили заново или право вернули и проверили."""
    sign_in(web)
    cid = db.scalar(select(Client.id))
    connect(web)
    past(db)
    unlimit(db)

    def slow(path, body, content_type=None):
        if path.endswith("/sendMessage"):
            if meanwhile == "reconnect":
                assert connect(web).json()["status"] == "active"
            elif meanwhile == "check":
                assert web.post(URL + "/check", headers=H).json()["status"] == "active"
            bot.send_reply = REFUSED[reason]
        return bot.transport(path, body)

    ch = LiveSource(SECRET, telegram_transport=slow).get(db, cid, "tg")
    db.rollback()
    with pytest.raises(Rejected):  # сама отправка все равно неудачная
        ch.publish(item())
    stored = row(db)
    assert stored.status == want and stored.reason == (None if want == "active" else reason)


def test_refused_shared_bot_stops_the_run_for_every_client(web, db, bot, gw):
    """Раунд 14, п. 25: токен отозвали между getMe и отправкой. Каналы исправны, остальных клиентов не пробуем."""
    sign_in(web)
    connect(web)
    cid = db.scalar(select(TgChannel.client_id))
    src = LiveSource(SECRET, telegram_transport=bot.transport)
    ch = src.get(db, cid, "tg")
    bot.token_ok = False
    with pytest.raises(NotSentFree):
        ch.publish(item())
    assert ch.ready() == "tg_access" and src.get(db, cid, "tg") is None
    assert row(db).status == "active"
    bot.token_ok = True
    assert LiveSource(SECRET, telegram_transport=bot.transport).get(db, cid, "tg") is not None  # следующий запуск


def test_after_access_refusal_adapter_takes_no_more_rows_in_this_run(bot):
    ch = channel(bot)
    assert ch.ready() == ""
    bot.send_reply = (403, {"ok": False, "error_code": 403, "description": "Forbidden: bot was kicked"})
    with pytest.raises(Rejected):
        ch.publish(item())
    assert ch.ready() == "tg_access"  # публикатор перепроверяет ready() перед каждым захватом


def test_text_refusal_does_not_block_adapter(bot):
    ch = channel(bot)
    bot.send_reply = (400, {"ok": False, "error_code": 400, "description": "Bad Request: message text is empty"})
    with pytest.raises(Rejected):
        ch.publish(item())
    assert ch.ready() == ""


def test_mark_problem_only_for_the_same_channel_and_client_reason(web, db, bot):
    sign_in(web)
    connect(web)
    cid = row(db).client_id
    assert tg_channel.mark_problem(db, cid, "-100777777777", "bot_removed", now()) is False
    assert tg_channel.mark_problem(db, cid, row(db).chat_id, "network", now()) is False  # не постоянная причина
    assert tg_channel.mark_problem(db, cid, row(db).chat_id, "token_invalid", now()) is False  # бот общий
    assert row(db).status == "active"
    assert tg_channel.mark_problem(db, cid, row(db).chat_id, "bot_removed", now()) is True
    assert row(db).status == "needs_action"


def test_refusal_at_the_very_moment_of_the_check_counts(web, db, bot):
    """Отправка начата в тот же миг, что и проверка: порядок неизвестен, верим отказу."""
    sign_in(web)
    connect(web)
    stored = row(db)
    cid, chat, at = stored.client_id, stored.chat_id, stored.checked_at
    db.rollback()
    assert tg_channel.mark_problem(db, cid, chat, "no_post_right", at - timedelta(microseconds=1)) is False
    assert tg_channel.mark_problem(db, cid, chat, "no_post_right", at) is True


# ---- порядок блокировок (#1433) --------------------------------------------------------------------------------------

def blocked(bind):
    """Ждет ли кто-нибудь блокировку в этой базе."""
    with Session(bind=bind) as s:
        return s.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                             "AND wait_event_type = 'Lock'")) > 0


def meet(monkeypatch, bind, module, name, first, second):
    """first доходит до module.name, тут стартует second(сеанс) и доходит до ожидания (или до конца). Итоги обоих."""
    real, jobs, claimed = getattr(module, name), [], []

    def run():
        with Session(bind=bind) as s:
            return second(s)

    with ThreadPoolExecutor(1) as pool:
        def slow(*a, **kw):
            result = real(*a, **kw) if name == "lock_client" else None
            # отметка до submit: под нагрузкой second доходит сюда раньше, чем заполнится jobs, и встает в очередь
            # за самим собой (Issue #1712)
            if not claimed:
                claimed.append(True)
                jobs.append(pool.submit(run))
                until = time.monotonic() + 10
                while not blocked(bind) and not jobs[0].done():
                    assert time.monotonic() < until
                    time.sleep(0.02)
            return result if name == "lock_client" else real(*a, **kw)

        monkeypatch.setattr(module, name, slow)
        mine = first()
        assert jobs, "работы не встретились"
        return mine, jobs[0].result(timeout=20)


def confirming(bot, cid, user, seen):
    def run(s):
        try:
            return tg_channel.confirm(s, tg_channel.Checker(transport=bot.transport), cid, user, seen, consent=True,
                                      consent_version=VERSION).status
        except tg_channel.ConnectError as e:
            return e.code
    return run


def pressing(web, what):
    if what == "disconnect":
        return lambda: web.delete(URL, headers=H).status_code
    return lambda: web.put(URL + "/autopost", json={"enabled": False}, headers=H).status_code


@pytest.mark.parametrize("what", ["disconnect", "autopost_off"])
def test_holder_presses_a_button_while_channel_is_taken_over(web, db, bot, gw, monkeypatch, what):
    """Приемка 1437, Б1: канал забирает другой клиент, а прежний держатель отключает его или выключает анонсы."""
    sign_in(web)
    web.put("/api/site", json={"url": "https://kuhni.ru"}, headers=H)
    connect(web)
    holder = row(db).client_id
    db.execute(text("UPDATE tg_channel SET status = 'needs_action', reason = 'bot_removed'"))
    db.commit()
    unlimit(db)
    rival = web_user(gw, "4004", "kirill")
    post_code(web, take_code(rival))
    seen = pending(rival)["found_at"]
    cid = db.scalar(select(TgChannel.client_id).where(TgChannel.client_id != holder))
    job = confirming(bot, cid, owner_of(db, cid), seen)
    db.rollback()
    assert meet(monkeypatch, db.get_bind(), crosspost, "revoke", pressing(web, what), job) == (200, "active")


@pytest.mark.parametrize("what,confirmed", [("disconnect", "code_expired"), ("autopost_off", "active")])
def test_button_in_another_tab_while_channel_is_confirmed(web, db, bot, monkeypatch, what, confirmed):
    """Б1, один проект: подтверждение уже получило ответ Telegram, а в другой вкладке канал отключают."""
    sign_in(web)
    web.put("/api/site", json={"url": "https://kuhni.ru"}, headers=H)
    connect(web)
    past(db)
    unlimit(db)
    post_code(web, take_code(web))
    unlimit(db)
    seen, cid = pending(web)["found_at"], row(db).client_id
    user, bind, real = owner_of(db, cid), db.get_bind(), crosspost.revoke
    db.rollback()
    reached, answered = threading.Event(), threading.Event()

    def slow(*a, **kw):  # кнопка уже держит строку канала
        reached.set()
        assert answered.wait(10)
        until = time.monotonic() + 10
        while not blocked(bind):
            assert time.monotonic() < until
            time.sleep(0.02)
        return real(*a, **kw)

    monkeypatch.setattr(crosspost, "revoke", slow)
    with ThreadPoolExecutor(1) as pool, Session(bind=bind) as s:
        jobs = []

        class Answering(tg_channel.Checker):
            def check(self, token, chat_id):
                jobs.append(pool.submit(pressing(web, what)))
                assert reached.wait(10)
                answered.set()
                return super().check(token, chat_id)

        try:
            mine = tg_channel.confirm(s, Answering(transport=bot.transport), cid, user, seen, consent=True,
                                      consent_version=VERSION).status
        except tg_channel.ConnectError as e:
            mine = e.code
        assert (jobs[0].result(timeout=20), mine) == (200, confirmed)


@pytest.mark.parametrize("what", ["disconnect", "autopost_off"])
def test_article_consent_and_own_channel_button_do_not_deadlock(web, db, bot, monkeypatch, what):
    """#1438: согласование статей берет замок клиента, потом его строку; кнопки канала теперь так же."""
    sign_in(web)
    web.put("/api/site", json={"url": "https://kuhni.ru"}, headers=H)
    connect(web)
    cid = row(db).client_id
    user = owner_of(db, cid)
    db.rollback()

    def job(s):
        if what == "disconnect":
            return tg_channel.revoke(s, cid, user)
        return tg_channel.set_autopost(s, cid, user, False).status

    mine, his = meet(monkeypatch, db.get_bind(), content, "lock_client", lambda: web.put(
        "/api/articles/auto-accept", json={"enabled": False}, headers=H).status_code, job)
    assert mine < 500 and his == (True if what == "disconnect" else "active")


def while_site_moves(web, db, monkeypatch, job):
    """Настоящий PUT /api/site держит человека, клиента и сайт; job(сеанс) в это время доходит до ожидания, и только
    потом смена адреса берет строку канала. Возвращает (ответ смены адреса, итог job)."""
    bind, drop = db.get_bind(), tg_channel.drop_code
    db.rollback()

    def run():
        with Session(bind=bind) as s:
            result = job(s)
            s.commit()
            return result

    with ThreadPoolExecutor(1) as pool:
        started = []

        def slow_drop(session, client_id):
            started.append(pool.submit(run))
            until = time.monotonic() + 10
            while not blocked(bind):
                assert time.monotonic() < until and not started[0].done(), "работа не встретилась со сменой адреса"
                time.sleep(0.02)
            drop(session, client_id)

        monkeypatch.setattr(tg_channel, "drop_code", slow_drop)
        moved = web.put("/api/site", json={"url": "https://novyi.ru"}, headers=H)
        return moved, started[0].result(timeout=15)


@pytest.mark.parametrize("path", ["recheck", "refusal", "member", "bot_changed", "disconnect", "code"])
def test_site_change_and_channel_change_do_not_deadlock(web, db, bot, monkeypatch, path):
    sign_in(web)
    web.put("/api/site", json={"url": "https://kuhni.ru"}, headers=H)
    connect(web)
    past(db)
    unlimit(db)
    code = take_code(web)
    cid = row(db).client_id
    user = owner_of(db, cid)
    if path == "bot_changed":  # бота меняет тот же человек, что и адрес: журнал платформы сошлется на него
        db.execute(text("UPDATE platform_secret SET model = '@prezhnii_bot'"))
        db.commit()
    jobs = {
        "recheck": lambda s: tg_channel.recheck(s, tg_channel.Checker(transport=bot.transport), cid, user)[0].status,
        "refusal": lambda s: tg_channel.mark_problem(s, cid, str(CHAT), "no_post_right", now()),
        "member": lambda s: tg_channel.on_bot_member(s, CHAT, LOST, now()),
        "bot_changed": lambda s: bot_mod.set_token(s, s.get(AppUser, user), TOKEN, ORIGIN, FakeTelegram().transport)[
            "status"],
        "disconnect": lambda s: tg_channel.revoke(s, cid, user),
        "code": lambda s: tg_channel.redeem(s, code, CHAT, "Кухни", None),
    }
    moved, result = while_site_moves(web, db, monkeypatch, jobs[path])
    assert moved.status_code == 200, moved.text
    assert result == {"recheck": "active", "refusal": True, "member": None, "bot_changed": "ok", "disconnect": True,
                      "code": False}[path]  # код сменой адреса погашен
    stored = row(db)
    want = {"refusal": "no_post_right", "member": "no_post_right", "bot_changed": "bot_changed", "disconnect": "client"}
    assert stored.reason == want.get(path) and stored.code_expires_at is None


@pytest.mark.parametrize("path", ["recheck", "disconnect", "bot_changed"])
def test_person_is_locked_before_the_client(web, db, bot, path):
    """Смена адреса взяла строку человека и еще не дошла до клиента: журнал сошлется и на человека тоже."""
    sign_in(web)
    connect(web)
    unlimit(db)
    cid, bind = row(db).client_id, db.get_bind()
    user = owner_of(db, cid)
    db.execute(text("UPDATE platform_secret SET model = '@prezhnii_bot'"))
    db.commit()

    def run():
        with Session(bind=bind) as s:
            if path == "bot_changed":
                bot_mod.set_token(s, s.get(AppUser, user), TOKEN, ORIGIN, FakeTelegram().transport)
            elif path == "recheck":
                tg_channel.recheck(s, tg_channel.Checker(transport=bot.transport), cid, user)
            else:
                tg_channel.revoke(s, cid, user)

    with ThreadPoolExecutor(1) as pool, Session(bind=bind) as site:
        site.execute(text("SELECT id FROM app_user WHERE id = :u FOR UPDATE"), {"u": user})
        job, until = pool.submit(run), time.monotonic() + 10
        while not blocked(bind):
            assert time.monotonic() < until and not job.done()
            time.sleep(0.02)
        site.execute(text("SELECT id FROM client WHERE id = :c FOR UPDATE"), {"c": cid})
        site.commit()
        job.result(timeout=15)


def test_taking_over_a_channel_waits_for_the_article_consent_of_its_holder(web, db, bot, gw, monkeypatch):
    """Прежний держатель в этот миг меняет согласование статей: замок клиента и его строка берутся в одном порядке."""
    sign_in(web)
    web.put("/api/site", json={"url": "https://kuhni.ru"}, headers=H)
    connect(web)
    holder = row(db).client_id
    db.execute(text("UPDATE tg_channel SET status = 'needs_action', reason = 'bot_removed'"))
    db.commit()
    unlimit(db)
    rival = web_user(gw, "4004", "kirill")
    post_code(web, take_code(rival))
    seen = pending(rival)["found_at"]
    cid = db.scalar(select(TgChannel.client_id).where(TgChannel.client_id != holder))
    job = confirming(bot, cid, owner_of(db, cid), seen)
    db.rollback()
    mine, his = meet(monkeypatch, db.get_bind(), content, "lock_client", lambda: web.put(
        "/api/articles/auto-accept", json={"enabled": False}, headers=H).status_code, job)
    assert mine < 500 and his == "active"


def test_taking_over_a_channel_does_not_deadlock_with_site_change_of_its_holder(web, db, bot, gw, monkeypatch):
    """Канал забирает тот, чей код в нем опубликован, а прежний держатель в этот миг меняет адрес сайта."""
    sign_in(web)
    web.put("/api/site", json={"url": "https://kuhni.ru"}, headers=H)
    connect(web)
    holder = row(db).client_id
    db.execute(text("UPDATE tg_channel SET status = 'needs_action', reason = 'bot_removed'"))
    db.commit()
    unlimit(db)
    take_code(web)
    rival = web_user(gw, "4004", "kirill")
    post_code(web, take_code(rival))
    seen = pending(rival)["found_at"]
    cid = db.scalar(select(TgChannel.client_id).where(TgChannel.client_id != holder))
    user = owner_of(db, cid)

    def take(s):
        return tg_channel.confirm(s, tg_channel.Checker(transport=bot.transport), cid, user, seen, consent=True,
                                  consent_version=VERSION).status

    moved, result = while_site_moves(web, db, monkeypatch, take)
    assert moved.status_code == 200, moved.text
    assert result == "active"
    db.expire_all()
    assert db.scalar(select(TgChannel.reason).where(TgChannel.client_id == holder)) == "channel_released"


# ---- удаление данных -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("reply,want", [
    (None, "revoked"),
    ((403, {"ok": False, "error_code": 403, "description": "Forbidden: bot is not a member"}), "revoked"),
    ((400, {"ok": False, "error_code": 400, "description": "Bad Request"}), "not_confirmed"),
    ((502, {"ok": False, "description": "Bad Gateway"}), "not_confirmed"),
])
def test_deletion_erases_channel_and_bot_leaves(web, db, bot, reply, want):
    from echo_api import deletion_revoke as dr

    sign_in(web)
    connect(web)
    bot.leave_reply = reply
    cid = row(db).client_id
    gw = dr.Gateways(telegram=tp.TelegramApi(tp.TelegramConfig(TOKEN), bot.transport))
    assert "tg_channel" in dr.live_access(db, cid)
    assert dr._tg_channel(db, cid, gw) == want
    assert bot.calls[-1] == ("leaveChat", {"chat_id": str(CHAT)})
    assert dr._tg_channel(db, cid, gw) == "none"
    assert "tg_channel" not in dr.live_access(db, cid) and row(db).chat_id is None


def leaving(bot):
    from echo_api import deletion_revoke as dr

    return dr.Gateways(telegram=tp.TelegramApi(tp.TelegramConfig(TOKEN), bot.transport))


def left(bot):
    return [fields["chat_id"] for method, fields in bot.calls if method == "leaveChat"]


def test_deletion_keeps_bot_in_channel_with_digests_of_another_client(web, db, bot, gw):
    """Бот один: анонсы удаляемого клиента и сводки действующего идут в один канал."""
    from echo_api import deletion_revoke as dr

    sign_in(web)
    connect(web)
    cid = row(db).client_id
    web_user(gw, "4004", "kirill")
    alive = db.scalar(select(Client.id).where(Client.id != cid))
    chat = NotifyChat(client_id=alive, tg_chat_id=CHAT, chat_type="channel")
    db.add(chat)
    db.commit()
    assert dr._tg_channel(db, cid, leaving(bot)) == "shared" and left(bot) == []
    assert row(db).status == "revoked" and row(db).chat_id is None  # у нас канал удаляемого стерт
    chat.status = "unlinked"
    db.commit()
    connect(web)
    assert dr._tg_channel(db, cid, leaving(bot)) == "revoked" and left(bot) == [str(CHAT)]


def test_deletion_keeps_bot_in_channel_with_posts_of_another_client(web, db, bot, gw):
    from echo_api import deletion_revoke as dr

    sign_in(web)
    connect(web)
    web_user(gw, "4004", "kirill")
    gone = db.scalar(select(Client.id).where(Client.id != row(db).client_id))
    db.add_all([NotifyChat(client_id=gone, tg_chat_id=CHAT, chat_type="channel"),
                NotifyChat(client_id=gone, tg_chat_id=-300, chat_type="group")])
    db.commit()
    assert dr._telegram(db, gone, leaving(bot)) == {"left": 1, "failed": 0, "private": 0, "shared": 1}
    assert left(bot) == [-300] and row(db).status == "active"


def test_own_digests_and_posts_in_one_channel_do_not_hold_the_bot(web, db, bot):
    from echo_api import deletion_revoke as dr

    sign_in(web)
    connect(web)
    cid = row(db).client_id
    db.add(NotifyChat(client_id=cid, tg_chat_id=CHAT, chat_type="channel"))
    db.commit()
    assert dr._telegram(db, cid, leaving(bot)) == {"left": 1, "failed": 0, "private": 0}
    assert left(bot) == [CHAT]


def two_clients(web, db, gw):
    """Удаляемый клиент с подключенным каналом и действующий: (id первого, id второго, браузер второго)."""
    sign_in(web)
    connect(web)
    gone = row(db).client_id
    other = web_user(gw, "4004", "kirill")
    return gone, db.scalar(select(Client.id).where(Client.id != gone)), other


@pytest.mark.parametrize("live,want", [(True, "shared"), (False, "revoked")])
def test_channel_found_by_another_client_holds_the_bot_while_code_lives(web, db, bot, gw, live, want):
    from echo_api import deletion_revoke as dr

    gone, alive, other = two_clients(web, db, gw)
    post_code(web, take_code(other))
    if not live:
        db.execute(text("UPDATE tg_channel SET code_expires_at = now() - interval '1 minute' WHERE client_id = :c"),
                   {"c": alive})
        db.commit()
    assert dr._tg_channel(db, gone, leaving(bot)) == want
    assert left(bot) == ([] if live else [str(CHAT)])


def test_digests_in_another_chat_or_own_digests_do_not_hold_the_bot(web, db, bot, gw):
    from echo_api import deletion_revoke as dr

    gone, alive, _ = two_clients(web, db, gw)
    db.add_all([NotifyChat(client_id=alive, tg_chat_id=CHAT - 1, chat_type="channel"),
                NotifyChat(client_id=gone, tg_chat_id=CHAT, chat_type="channel")])
    db.commit()
    assert dr._tg_channel(db, gone, leaving(bot)) == "revoked" and left(bot) == [str(CHAT)]


@pytest.mark.parametrize("held,reply,want", [
    (True, (400, {"ok": False, "error_code": 400, "description": "Bad Request"}), "not_confirmed"),
    (True, None, "shared"),
    (False, None, "revoked"),
])
def test_worst_result_of_two_channels_is_reported(web, db, bot, gw, held, reply, want):
    """Подключен один канал, найден другой: итог один, и человек видит то, что еще надо сделать руками."""
    from echo_api import deletion_revoke as dr

    gone, alive, _ = two_clients(web, db, gw)
    if held:
        db.add(NotifyChat(client_id=alive, tg_chat_id=CHAT, chat_type="channel"))
        db.commit()
    unlimit(db)
    post_code(web, take_code(web), CHAT - 1)
    bot.leave_reply = reply
    assert dr._tg_channel(db, gone, leaving(bot)) == want
    assert left(bot) == ([] if held else [str(CHAT)]) + [str(CHAT - 1)]


def test_deletion_leaves_found_but_not_confirmed_channel(web, db, bot):
    from echo_api import deletion_revoke as dr

    sign_in(web)
    post_code(web, take_code(web))
    cid = row(db).client_id
    assert dr._tg_channel(db, cid, leaving(bot)) == "revoked" and left(bot) == [str(CHAT)]
    assert row(db).found_chat_id is None
    assert dr._tg_channel(db, cid, leaving(bot)) == "none"


def test_deletion_survives_telegram_failure(web, db, bot):
    from echo_api import deletion_revoke as dr

    sign_in(web)
    connect(web)

    def broken(*a, **kw):
        raise RuntimeError("сеть")

    assert dr._tg_channel(db, row(db).client_id, dr.Gateways(telegram=SimpleNamespace(call=broken))) == "not_confirmed"
    assert row(db).status == "revoked"


def test_revoke_all_includes_the_channel(web, db, bot):
    from echo_api import deletion_revoke as dr
    from echo_api.models import DeletionRequest

    sign_in(web)
    connect(web)
    cid = row(db).client_id
    req = DeletionRequest(client_id=cid, client_ref=str(cid), status="approved")
    db.add(req)
    db.commit()
    state = dr.revoke_all(db, req.id, dr.Gateways(google=SimpleNamespace(revoke=lambda t: True),
                                                  telegram=SimpleNamespace(call=lambda *a, **k: None)))
    assert state["tg_channel"] == "not_confirmed"  # ответа Telegram нет: бота из канала убирает клиент
    db.expire_all()
    assert row(db).status == "revoked" and row(db).chat_id is None


@pytest.mark.parametrize("kw", [
    dict(width=6000, height=5000),
    dict(mime="image/webp"),
    dict(mime="image/jpeg"),
    dict(data=b"not a photo"),
])
def test_unusable_cover_uses_one_text_request(bot, kw):
    channel(bot).publish(with_images(item(), cover_image(**kw)))
    assert [method for method, _ in bot.calls] == ["sendMessage"]


@pytest.mark.parametrize("suffix", ["/other", "?extra=1", "&extra=1", "#fragment", "%2fother", ".evil"])
def test_link_with_suffix_is_rejected_before_photo_or_message(bot, suffix):
    it = item()
    with pytest.raises(Rejected):
        channel(bot).publish(with_images(replace(it, body=it.body + suffix), cover_image()))
    assert bot.calls == []


@pytest.mark.parametrize("suffix", [".", ").", "!", "»", ", и еще", "\"", "”", "…"])
def test_link_followed_by_punctuation_is_sent(bot, suffix):
    it = item()
    channel(bot).publish(with_images(replace(it, body=it.body + suffix), cover_image()))
    assert [m for m, _ in bot.calls] == ["sendPhoto"]


def test_long_text_is_rejected_before_request(bot):
    it = item()
    with pytest.raises(Rejected):
        channel(bot).publish(with_images(replace(it, body=it.body + "я" * 1024), cover_image()))
    assert bot.calls == []


@pytest.mark.parametrize("mime,data,method", [
    ("image/png", b"\x89PNG\r\n\x1a\nphoto", "sendPhoto"),
    ("image/jpeg", b"\xff\xd8\xffphoto", "sendPhoto"),
    ("image/webp", b"RIFFxxxxWEBPphoto", "sendMessage"),  # поврежденный файл: анонс уходит текстом
])
def test_cover_formats(bot, mime, data, method):
    channel(bot).publish(with_images(item(), cover_image(mime=mime, data=data)))
    assert [m for m, _ in bot.calls] == [method]


def test_webp_cover_goes_as_jpeg(bot):
    """Обложки статей обычно WebP: в Telegram уходит JPEG тех же размеров, прозрачное белым."""
    out = io.BytesIO()
    Image.new("RGBA", (1200, 630), (0, 0, 0, 0)).save(out, "WEBP")
    ch = channel(bot)
    webp = cover_image(name="cover.webp", mime="image/webp", data=out.getvalue())
    data, name, mime = ch._cover(with_images(item(), webp))
    img = Image.open(io.BytesIO(data))
    assert (name, mime, img.format, img.size) == ("cover.jpg", "image/jpeg", "JPEG", (1200, 630))
    assert img.getpixel((5, 5)) == (255, 255, 255)
    ch.publish(with_images(item(), cover_image(name="cover.webp", mime="image/webp", data=out.getvalue())))
    assert [m for m, _ in bot.calls] == ["sendPhoto"]
