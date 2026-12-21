"""Канал Telegram клиента в кабинете и в публикаторе (Issue #109, docs/TELEGRAM.md, раздел «Канал клиента»).

Настоящий PostgreSQL, поддельный Bot API (функция-транспорт, сети нет), настоящая сессия клиента. Бот на клиента: токен
только зашифрованным, нигде в ответах, журналах и сообщениях; канал берется из ответа getChat; чужой канал занять
нельзя.
"""
import json
import logging
import re
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from notify_support import web_user
from sqlalchemy import select, text

from echo_api import crypto, tg_channel
from echo_api import telegram_publisher as tp
from echo_api.main import app
from echo_api.models import AuditLog, Client, TgChannel
from echo_api.publishing.base import NotSent, Outgoing, Published, Rejected, Unknown
from echo_api.publishing.channels import TelegramChannel
from echo_api.publishing.live import LiveSource

H = {"Origin": ORIGIN}
URL = "/api/connections/telegram"
TOKEN = "123456789:AAH-fake_token_for_tests_0123456789abcdef"
CHAT = -1001234567890
CHANNEL = "@kuhni_ru"
VERSION = tg_channel.CONSENT_VERSION
SECRET = b"s" * 32
BOT_ID = 123456789


class FakeBot:
    """Поддельный Bot API бота клиента. Что пришло: calls (метод, поля). Исходы вызовов задаются полями."""

    def __init__(self):
        self.calls = []
        self.token_ok = True
        self.chat_type = "channel"
        self.chat_found = True
        self.member = {"status": "administrator", "can_post_messages": True}
        self.network_down = False
        self.send_reply = None  # (status, body) вместо успешной отправки
        self.photos = []
        self.chat_id = CHAT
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
            return self._ok({"id": BOT_ID, "is_bot": True, "username": "kuhni_helper_bot"})
        if method == "getChat":
            if not self.chat_found:
                return 400, json.dumps({"ok": False, "error_code": 400,
                                        "description": "Bad Request: chat not found"}).encode()
            return self._ok({"id": self.chat_id, "type": self.chat_type, "title": self.title, "username": "kuhni_ru"})
        if method == "getChatMember":
            assert fields["user_id"] == BOT_ID
            return self._ok(self.member)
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
def bot(web):
    b = FakeBot()
    app.dependency_overrides[tg_channel.get_checker] = lambda: tg_channel.Checker(transport=b.transport)
    yield b
    app.dependency_overrides.pop(tg_channel.get_checker, None)


def body(**kw):
    return {"token": TOKEN, "channel": CHANNEL, "consent": True, "consent_version": VERSION, **kw}


def connect(web, **kw):
    return web.put(URL, json=body(**kw), headers=H)


def unlimit(db):
    db.execute(text("UPDATE tg_channel SET last_check_at = now() - interval '1 hour'"))
    db.commit()


def row(db):
    r = db.scalar(select(TgChannel))
    if r is not None:
        db.refresh(r)
    return r


def saved_nothing(db):
    r = row(db)
    return r is None or (r.status == "revoked" and r.token_enc is None and r.chat_id is None)


# ---- ввод ------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("raw,want", [
    ("@Kuhni_RU", "@kuhni_ru"), ("kuhni_ru", "@kuhni_ru"), ("https://t.me/kuhni_ru", "@kuhni_ru"),
    ("t.me/kuhni_ru/", "@kuhni_ru"), ("https://t.me/kuhni_ru", "@kuhni_ru"), ("-1001234567890", "-1001234567890"),
])
def test_normalize_channel_accepts(raw, want):
    assert tg_channel.normalize_channel(raw) == want


@pytest.mark.parametrize("raw", ["", "  ", "@ab", "https://t.me/+AbCdEfGh", "https://t.me/joinchat/AAAA",
                                 "https://evil.example/kuhni_ru", "https://user:pw@t.me/kuhni_ru",
                                 "https://t.me:8443/kuhni_ru", "https://t.me/kuhni_ru?x=1", "https://t.me/a/b",
                                 "-123", "12345", "@kuhni ru", None, 5])
def test_normalize_channel_refuses(raw):
    with pytest.raises(tg_channel.InputError):
        tg_channel.normalize_channel(raw)


# ---- состояние и права -----------------------------------------------------------------------------------------------

def test_get_empty_state_and_no_cache(web, bot):
    sign_in(web)
    r = web.get(URL)
    assert r.status_code == 200 and r.json() == {"status": "none", "reason": None, "consent_version": VERSION}
    assert "no-store" in r.headers["cache-control"]


def test_requires_login(web, bot):
    assert web.get(URL).status_code == 401
    assert web.put(URL, json=body(), headers=H).status_code == 401
    assert bot.calls == []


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
    assert member.get(URL).json()["token_mask"] == "…" + TOKEN[-4:]
    unlimit(db)
    assert member.put(URL, json=body(), headers=H).status_code == 403
    assert member.post(URL + "/check", headers=H).status_code == 403
    assert member.delete(URL, headers=H).status_code == 403
    assert row(db).status == "active"


# ---- сохранение ------------------------------------------------------------------------------------------------------

def test_connect_stores_ciphertext_numeric_chat_view_has_mask_not_token(web, db, bot):
    sign_in(web)
    r = connect(web)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["status"] == "active" and j["bot"] == "kuhni_helper_bot" and j["channel"] == "kuhni_ru"
    assert j["token_mask"] == "…" + TOKEN[-4:] and j["channel_title"] == "Кухни: заметки"
    assert TOKEN not in r.text and str(CHAT) not in r.text
    stored = row(db)
    assert stored.chat_id == str(CHAT)  # числовой id из getChat, а не имя из ввода
    assert stored.token_enc is not None and TOKEN.encode() not in bytes(stored.token_enc)
    assert [m for m, _ in bot.calls] == ["getMe", "getChat", "getChatMember"]  # в канал ничего не отправлялось
    assert tg_channel._decrypt(stored) == TOKEN


def test_token_is_bound_to_client_and_channel(web, db, bot):
    sign_in(web)
    connect(web)
    stored = row(db)
    with pytest.raises(crypto.CryptoError):
        crypto.decrypt(stored.token_enc, stored.client_id, tg_channel.PROVIDER, tg_channel._aad_field("-100999999999"))
    import uuid

    with pytest.raises(crypto.CryptoError):
        crypto.decrypt(stored.token_enc, uuid.uuid4(), tg_channel.PROVIDER, tg_channel._aad_field(stored.chat_id))


def test_journal_has_no_secret(web, db, bot, caplog):
    caplog.set_level(logging.DEBUG)
    sign_in(web)
    connect(web)
    dump = repr([(a.action, a.detail) for a in db.scalars(select(AuditLog))])
    assert TOKEN not in dump and TOKEN[-4:] not in dump and TOKEN.split(":")[1] not in caplog.text
    logs = db.scalars(select(AuditLog).where(AuditLog.action == "tg.connect")).all()
    assert len(logs) == 1 and logs[0].detail["consent_version"] == VERSION


def test_without_consent_or_with_old_text_nothing_saved(web, db, bot):
    sign_in(web)
    r = connect(web, consent=False)
    assert (r.status_code, r.json()) == (422, {"error": "consent_required"})
    r = connect(web, consent_version="1999-01-01")
    assert (r.status_code, r.json()) == (409, {"error": "consent_outdated"})
    for bad in ({"consent": "true"}, {"consent": 1}, {"extra": "x"}):
        assert connect(web, **bad).status_code == 422
    assert saved_nothing(db) and bot.calls == []


@pytest.mark.parametrize("token", ["", "abc", "123456789:short", "  ", TOKEN + " x"])
def test_bad_token_form_refused_before_any_request(web, db, bot, token):
    sign_in(web)
    assert connect(web, token=token).json() == {"error": "bad_token"}
    assert bot.calls == [] and saved_nothing(db)


@pytest.mark.parametrize("setup,code", [
    (lambda b: setattr(b, "token_ok", False), "token_invalid"),
    (lambda b: setattr(b, "chat_found", False), "channel_not_found"),
    (lambda b: setattr(b, "chat_type", "supergroup"), "not_channel"),
    (lambda b: setattr(b, "chat_type", "private"), "not_channel"),
    (lambda b: setattr(b, "member", {"status": "member"}), "bot_not_admin"),
    (lambda b: setattr(b, "member", {"status": "left"}), "bot_not_admin"),
    (lambda b: setattr(b, "member", {"status": "administrator", "can_post_messages": False}), "no_post_right"),
    (lambda b: setattr(b, "member", {"status": "administrator"}), "no_post_right"),
    (lambda b: setattr(b, "network_down", True), "network"),
])
def test_unverified_access_is_not_saved(web, db, bot, setup, code):
    sign_in(web)
    setup(bot)
    r = connect(web)
    assert (r.status_code, r.json()) == (422, {"error": code})
    assert saved_nothing(db) and all(m != "sendMessage" for m, _ in bot.calls)


def test_failed_replace_keeps_previous_access(web, db, bot):
    sign_in(web)
    connect(web)
    before = bytes(row(db).token_enc)
    unlimit(db)
    bot.member = {"status": "member"}
    assert connect(web).json() == {"error": "bot_not_admin"}
    after = row(db)
    assert after.status == "active" and bytes(after.token_enc) == before


def test_rate_limit_one_call_per_interval(web, db, bot):
    sign_in(web)
    assert connect(web).status_code == 200
    r = connect(web)
    assert (r.status_code, r.json()) == (429, {"error": "rate_limited"}) and r.headers["retry-after"] == "10"


def test_channel_cannot_be_taken_by_another_client(web, db, bot, gw):
    sign_in(web)
    assert connect(web).status_code == 200
    other = web_user(gw, "4004", "kirill")
    r = other.put(URL, json=body(), headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "channel_taken"})
    assert db.scalar(select(TgChannel).where(TgChannel.status == "active")) is not None
    assert len(db.scalars(select(TgChannel).where(TgChannel.chat_id.is_not(None))).all()) == 1


def test_disconnect_erases_everything_and_is_idempotent(web, db, bot):
    sign_in(web)
    connect(web)
    r = web.delete(URL, headers=H)
    assert (r.status_code, r.json()) == (200, {"disconnected": True})
    stored = row(db)
    assert stored.status == "revoked" and stored.token_enc is None and stored.chat_id is None
    assert stored.bot_username is None and stored.chat_title is None
    assert web.delete(URL, headers=H).json() == {"error": "not_connected"}
    assert web.get(URL).json()["status"] == "none"
    unlimit(db)  # канал снова можно подключить
    assert connect(web).status_code == 200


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
    (lambda b: setattr(b, "token_ok", False), "token_invalid"),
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


def test_check_network_failure_does_not_change_status(web, db, bot):
    sign_in(web)
    connect(web)
    unlimit(db)
    bot.network_down = True
    j = web.post(URL + "/check", headers=H).json()
    assert j["status"] == "active" and j["problem"] == "network"


def test_recheck_restores_active_after_fix(web, db, bot):
    sign_in(web)
    connect(web)
    unlimit(db)
    bot.member = {"status": "left"}
    assert web.post(URL + "/check", headers=H).json()["status"] == "needs_action"
    unlimit(db)
    bot.member = {"status": "administrator", "can_post_messages": True}
    assert web.post(URL + "/check", headers=H).json()["status"] == "active"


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
    (401, {"ok": False, "error_code": 401, "description": "Unauthorized"}, Rejected, "token_invalid"),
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
        channel(bot, on_access_problem=seen.append).publish(item())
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


def test_rewrap_and_backup_check_read_tokens(web, db, bot):
    from echo_api import backup_check

    sign_in(web)
    connect(web)
    assert tg_channel.rewrap_all(db) == (0, 0)
    assert list(backup_check.check(db)["tg_token"]) == [1, 0]


def test_deletion_erases_token_and_tells_client_to_revoke_it(web, db, bot):
    from echo_api import deletion_revoke as dr

    sign_in(web)
    connect(web)
    cid = row(db).client_id
    assert "tg_channel" in dr.live_access(db, cid)
    assert dr._tg_channel(db, cid) == "erased_client_must_revoke"  # токен у Telegram отзывает клиент (@BotFather)
    assert dr._tg_channel(db, cid) == "none"
    assert "tg_channel" not in dr.live_access(db, cid)
    stored = row(db)
    assert stored.status == "revoked" and stored.token_enc is None


# ---- приемка «сломай» PR 810 -----------------------------------------------------------------------------------------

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


def test_nul_in_channel_title_does_not_break_save(web, db, bot):
    sign_in(web)
    bot.title = "Кухни\x00 заметки\x07"
    r = connect(web)
    assert r.status_code == 200 and "\x00" not in r.json()["channel_title"]
    assert row(db).chat_title == "Кухни заметки"


def test_chat_id_comes_from_telegram_answer_not_from_input(web, db, bot):
    sign_in(web)
    bot.chat_id = -1009999999999  # группа переехала: числовой id в ответе другой
    assert connect(web, channel="-1001234567890").status_code == 200
    assert row(db).chat_id == "-1009999999999"


def test_check_under_service_hold_does_not_call_telegram(web, db, bot):
    sign_in(web)
    connect(web)
    unlimit(db)
    db.execute(text("UPDATE client SET status = 'closed'"))
    db.commit()
    before = len(bot.calls)
    r = web.post(URL + "/check", headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "service_hold"}) and len(bot.calls) == before
    assert web.put(URL, json=body(), headers=H).json() == {"error": "service_hold"}
    assert len(bot.calls) == before


def test_mark_problem_only_for_the_same_channel(web, db, bot):
    sign_in(web)
    connect(web)
    cid = row(db).client_id
    assert tg_channel.mark_problem(db, cid, "-100777777777", "bot_removed") is False
    assert row(db).status == "active"
    assert tg_channel.mark_problem(db, cid, row(db).chat_id, "network") is False  # не постоянная причина
    assert tg_channel.mark_problem(db, cid, row(db).chat_id, "bot_removed") is True
    assert row(db).status == "needs_action"


def test_recheck_result_is_not_applied_if_token_was_replaced_meanwhile(web, db, bot):
    from sqlalchemy.orm import Session

    sign_in(web)
    connect(web)
    cid = row(db).client_id
    unlimit(db)
    bind = db.get_bind()

    class Swapping(tg_channel.Checker):
        def check(self, token, channel):
            with Session(bind=bind) as other:  # клиент за время проверки подключил другой доступ
                other.execute(text("UPDATE tg_channel SET token_enc = :b"), {"b": b"\x01" + b"n" * 40})
                other.commit()
            return tg_channel.Report("token_invalid")

    tg_channel.recheck(db, Swapping(), cid, None)
    db.expire_all()
    assert row(db).status == "active"  # итог старой проверки к новому доступу не применяется


def test_needs_action_row_does_not_hold_channel_forever(web, db, bot, gw):
    sign_in(web)
    connect(web)
    unlimit(db)
    bot.member = {"status": "left"}
    assert web.post(URL + "/check", headers=H).json()["status"] == "needs_action"
    bot.member = {"status": "administrator", "can_post_messages": True}
    other = web_user(gw, "4004", "kirill")
    r = other.put(URL, json=body(), headers=H)
    assert r.status_code == 200 and r.json()["status"] == "active"
    rows = db.scalars(select(TgChannel)).all()
    db.expire_all()
    first = [x for x in rows if x.status == "revoked"][0]
    assert first.reason == "channel_released" and first.token_enc is None and first.chat_id is None
    released = [a for a in db.scalars(select(AuditLog).where(AuditLog.action == "tg.disconnect"))
                if a.detail.get("reason") == "channel_released"]
    assert len(released) == 1 and released[0].client_id == first.client_id


def test_active_row_of_another_client_still_holds_channel(web, db, bot, gw):
    sign_in(web)
    connect(web)
    other = web_user(gw, "4004", "kirill")
    assert other.put(URL, json=body(), headers=H).json() == {"error": "channel_taken"}
    db.expire_all()
    assert db.scalar(select(TgChannel).where(TgChannel.status == "active")) is not None


def test_revoke_all_includes_the_client_bot(web, db, bot):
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
    assert state["tg_channel"] == "erased_client_must_revoke"
    db.expire_all()
    assert row(db).status == "revoked" and row(db).token_enc is None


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


def test_long_text_is_rejected_before_request(bot):
    it = item()
    with pytest.raises(Rejected):
        channel(bot).publish(with_images(replace(it, body=it.body + "я" * 1024), cover_image()))
    assert bot.calls == []


@pytest.mark.parametrize("mime,data,method", [
    ("image/png", b"\x89PNG\r\n\x1a\nphoto", "sendPhoto"),
    ("image/jpeg", b"\xff\xd8\xffphoto", "sendPhoto"),
    ("image/webp", b"RIFFxxxxWEBPphoto", "sendMessage"),
])
def test_cover_formats(bot, mime, data, method):
    channel(bot).publish(with_images(item(), cover_image(mime=mime, data=data)))
    assert [m for m, _ in bot.calls] == [method]
