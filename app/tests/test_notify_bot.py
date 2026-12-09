"""Бот уведомлений: токен в админке, секрет webhook, шифрование, журнал, перешифровка (решение 51, инвариант 9)."""
import logging

import pytest
from helpers import sign_in
from notify_support import BOT, HEADERS, TOKEN, configure_bot, fail, web_user
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from echo_api import admin_routes, crypto, rewrap
from echo_api.main import app
from echo_api.models import PlatformAuditLog, PlatformSecret
from echo_api.notify import bot as bot_mod

URL = "/api/admin/telegram-bot"
MIDDLE = TOKEN[12:30]  # средняя часть токена: ее нет и в «последних 4 знаках»


@pytest.fixture
def admin(web, gw, monkeypatch, tg):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    app.dependency_overrides[admin_routes.get_notify_transport] = lambda: tg.transport
    return web


def assert_no_token(*texts):
    for t in texts:
        assert TOKEN not in t and MIDDLE not in t and TOKEN.split(":")[1] not in t


def secret_of(db):
    return db.scalar(select(PlatformSecret).where(PlatformSecret.kind == "telegram_notify"))


def test_webhook_secret_is_derived_not_stored(db, tg, admin):
    secret = bot_mod.webhook_secret(TOKEN)
    assert len(secret) == 43 and all(c.isalnum() or c in "_-" for c in secret)
    assert bot_mod.webhook_secret(TOKEN + "x") != secret  # меняется вместе с токеном
    assert TOKEN not in secret and TOKEN.split(":")[1] not in secret
    assert admin.put(URL, json={"token": TOKEN}, headers=HEADERS).status_code == 200
    # секрета в базе нет: ни в строке секрета, ни в журнале
    dump = db.execute(text("SELECT string_agg(p::text, ' ') FROM platform_secret p")).scalar_one()
    audit = db.execute(text("SELECT string_agg(a::text, ' ') FROM platform_audit_log a")).scalar_one()
    assert secret not in dump and secret not in audit


def test_put_saves_encrypted_sets_webhook_and_hides_token(admin, db, tg, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    r = admin.put(URL, json={"token": TOKEN}, headers=HEADERS)
    assert r.status_code == 200, r.text
    item = r.json()
    assert item["configured"] is True and item["bot"] == "@" + BOT and item["key_hint"] == "…" + TOKEN[-4:]
    assert item["status"] == "ok" and item["webhook"] == {"state": "set"}
    methods = [m for m, _ in tg.calls]
    assert methods == ["getMe", "setWebhook"]
    hook = tg.calls[1][1]
    assert hook == {"url": "https://api.echo-ai.tech/tg/notify", "secret_token": bot_mod.webhook_secret(TOKEN),
                    "allowed_updates": ["message", "channel_post", "my_chat_member"], "drop_pending_updates": True,
                    "max_connections": 1}
    row = secret_of(db)
    assert row.name == "notify" and row.base_url == "https://api.telegram.org" and row.model == "@" + BOT
    assert TOKEN.encode() not in bytes(row.key_enc) and bot_mod.open_token(row) == TOKEN
    shown = admin.get(URL)
    listed = admin.get("/api/admin/ai-keys")
    audit = db.execute(text("SELECT string_agg(a::text, ' ') FROM platform_audit_log a")).scalar_one()
    dump = db.execute(text("SELECT p::text FROM platform_secret p")).scalar_one()
    out = capsys.readouterr()
    assert_no_token(r.text, shown.text, listed.text, audit, dump, caplog.text, out.out, out.err)
    assert listed.json()["items"] == []  # токен бота не виден среди ключей ИИ
    actions = [a.action for a in db.scalars(select(PlatformAuditLog).order_by(PlatformAuditLog.id))
               if a.action.startswith("notify_bot.")]  # выдача super_admin при входе тоже пишется в журнал
    assert actions == ["notify_bot.set", "notify_bot.webhook"]


def test_put_requires_fresh_login_and_admin_role(admin, db, gw):
    assert admin.get(URL).json() == {"configured": False}
    db.execute(text("UPDATE user_session SET created_at = now() - interval '11 minutes'"))
    db.commit()
    for method in ("put", "delete"):
        r = getattr(admin, method)(URL, headers=HEADERS, **({"json": {"token": TOKEN}} if method == "put" else {}))
        assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})
    assert admin.get(URL).status_code == 200  # чтение без свежего входа
    other = web_user(gw, "2002", "petr")
    assert other.get(URL).json() == {"error": "admin_only"}
    assert other.put(URL, json={"token": TOKEN}, headers=HEADERS).status_code == 403
    assert secret_of(db) is None


def test_bad_token_never_echoed(admin, db, tg, caplog):
    caplog.set_level(logging.DEBUG)
    bad = "123456789:short"
    r = admin.put(URL, json={"token": bad}, headers=HEADERS)
    assert (r.status_code, r.json()) == (400, {"error": "bad_token"}) and bad not in r.text and tg.calls == []
    tg.on("getMe", fail(401, "Unauthorized: " + TOKEN))
    r = admin.put(URL, json={"token": TOKEN}, headers=HEADERS)
    assert (r.status_code, r.json()) == (400, {"error": "token_rejected"})
    assert secret_of(db) is None
    assert_no_token(r.text, caplog.text)


def test_set_webhook_failure_keeps_token_and_status_failed(admin, db, tg):
    tg.on("setWebhook", fail(400, "Bad Request: bad webhook for bot " + TOKEN))
    r = admin.put(URL, json={"token": TOKEN}, headers=HEADERS)
    assert r.status_code == 200 and r.json()["status"] == "failed" and r.json()["webhook"] == {"state": "failed"}
    assert r.json()["check_error"] == "webhook_failed" and secret_of(db) is not None
    assert_no_token(r.text)
    r = admin.put(URL, json={"token": TOKEN}, headers=HEADERS)  # повтор той же кнопкой
    assert r.json()["status"] == "ok"
    assert db.scalar(select(text("count(*)")).select_from(PlatformSecret).where(
        PlatformSecret.kind == "telegram_notify")) == 1  # строка одна


def test_get_shows_webhook_state_without_token(admin, db, tg):
    admin.put(URL, json={"token": TOKEN}, headers=HEADERS)
    tg.on("getWebhookInfo", (200, {"ok": True, "result": {
        "url": "https://api.echo-ai.tech/tg/notify", "pending_update_count": 3, "last_error_date": 1765000000,
        "last_error_message": "Wrong response from the webhook for " + TOKEN}}))
    r = admin.get(URL)
    info = r.json()["webhook"]
    assert info["state"] == "ok" and info["url_ours"] is True and info["pending_update_count"] == 3
    assert info["last_error_at"].startswith("2025-") and "[токен]" in info["last_error_message"]
    assert_no_token(r.text)
    tg.on("getWebhookInfo", (200, {"ok": True, "result": {"url": "https://other.example/x"}}))
    assert admin.get(URL).json()["webhook"]["url_ours"] is False
    tg.on("getWebhookInfo", TimeoutError("t"))
    assert admin.get(URL).json()["webhook"] == {"state": "unavailable"}


def test_delete_removes_webhook_and_token(admin, db, tg):
    admin.put(URL, json={"token": TOKEN}, headers=HEADERS)
    tg.calls.clear()
    r = admin.delete(URL, headers=HEADERS)
    assert r.status_code == 200 and r.json() == {"configured": False}
    assert [m for m, _ in tg.calls] == ["deleteWebhook"] and secret_of(db) is None
    audit = db.execute(text("SELECT string_agg(a::text, ' ') FROM platform_audit_log a")).scalar_one()
    assert "notify_bot.remove" in audit
    assert_no_token(audit)
    assert admin.delete(URL, headers=HEADERS).json() == {"configured": False}  # повтор безопасен


def test_rewrap_covers_bot_token_and_ai_keys_do_not_touch_it(db, tg, monkeypatch):
    configure_bot(db, tg)
    old = bytes(secret_of(db).key_enc)
    monkeypatch.setenv("TOKEN_ENC_KEY_PREV", "A" * 43)
    monkeypatch.setenv("TOKEN_ENC_KEY", "B" * 43)
    db.expire_all()
    assert crypto.needs_rewrap(old, "platform", "telegram_notify", bot_mod._field(secret_of(db).id,
                                                                                   "https://api.telegram.org"))
    from echo_api import ai_keys

    assert ai_keys.rewrap_all(db) == (0, 0)  # строка другого вида не считается нечитаемой
    assert rewrap.main() == 0
    db.expire_all()
    new = bytes(secret_of(db).key_enc)
    assert new != old
    monkeypatch.delenv("TOKEN_ENC_KEY_PREV")
    assert bot_mod.open_token(secret_of(db)) == TOKEN


def test_token_not_decryptable_for_other_base_url(db, tg):
    configure_bot(db, tg)
    row = secret_of(db)
    row.base_url = "https://evil.example"
    with pytest.raises(crypto.CryptoError):
        bot_mod.open_token(row)
    db.rollback()


def test_db_checks_for_notify_tables(db, tg):
    configure_bot(db, tg)
    from notify_support import make_chat, make_client

    client, _ = make_client(db)
    base = {"frequency": "daily1", "status": "active", "chat_type": "private", "status_reason": None,
            "kinds": "{}"}
    for column, value, constraint in (("frequency", "hourly", "ck_notify_chat_frequency"),
                                      ("status", "gone", "ck_notify_chat_status"),
                                      ("chat_type", "forum", "ck_notify_chat_type"),
                                      ("status_reason", "because", "ck_notify_chat_reason"),
                                      ("kinds", "{positions}", "ck_notify_chat_kinds")):
        values = dict(base, **{column: value}, c=client.id)
        with pytest.raises(IntegrityError, match=constraint):
            db.execute(text("INSERT INTO notify_chat (id, client_id, tg_chat_id, chat_type, linked_at, frequency, "
                            "status, status_reason, kinds) VALUES (gen_random_uuid(), :c, 1, :chat_type, now(), "
                            ":frequency, :status, :status_reason, CAST(:kinds AS varchar[]))"), values)
        db.rollback()
    chat = make_chat(db, client, kinds=("published", "awaiting", "connections"))
    assert chat.kinds == ["published", "awaiting", "connections"]
    with pytest.raises(IntegrityError, match="uq_notify_chat_client_tg"):  # одна подписка на чат
        make_chat(db, client)
    db.rollback()
    with pytest.raises(IntegrityError, match="ck_platform_secret_kind"):
        db.execute(text("INSERT INTO platform_secret (id, kind, name, base_url, model, key_enc, key_hint, is_primary, "
                        "status, created_at, updated_at) VALUES (gen_random_uuid(), 'other', 'x', 'u', '', '\\x00', "
                        "'', false, 'unchecked', now(), now())"))
    db.rollback()
