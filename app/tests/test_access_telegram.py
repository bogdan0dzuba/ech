"""Telegram-канал клиента по ссылке сотрудника (решение 1317): клиент без входа добавляет бота, публикует код и сам
разрешает анонсы. Поддельные Bot API и webhook из test_tg_channel, ссылка и люди из test_access_link."""
from datetime import timedelta
from pathlib import Path

import pytest
from helpers import ORIGIN
from sqlalchemy import select, update
from test_access_link import H, browser, cid, issue, seen, staff, status  # noqa: F401
from test_tg_channel import CHAT, VERSION, bot, deliver, post_code  # noqa: F401

from echo_api import access_invites, access_telegram, service_hold, tg_channel
from echo_api.models import AuditLog, ChannelAutopost, Membership, TgChannel, now


@pytest.fixture
def link(web, staff, bot):  # noqa: F811
    return issue(web, staff)


def call(token, path, **body):
    return browser().post("/access-link/telegram/" + path, headers=H, json={"token": token, **body})


def code(token):
    resp = call(token, "code")
    assert resp.status_code == 200, resp.text
    return resp.json()["code"]


def confirm(token, found_at=None, **kw):
    found_at = found_at or seen(browser(), token)["telegram"].get("found_at") or "нет"
    return call(token, "confirm", **{"found_at": found_at, "consent": True, "consent_version": VERSION, **kw})


def row(db, headers):
    db.rollback()
    return db.scalar(select(TgChannel).where(TgChannel.client_id == cid(headers)))


def test_client_connects_channel_and_allows_posts_without_sign_in(web, db, staff, link):  # noqa: F811
    first = seen(browser(), link)["telegram"]
    assert first["status"] == "none" and first["add_url"].startswith("https://t.me/")
    assert status(web, staff)["telegram"] == "pending"
    value = code(link)
    assert "code" not in seen(browser(), link)["telegram"]  # код отдается один раз
    assert status(web, staff)["telegram"] == "waiting"
    post_code(web, value)
    found = seen(browser(), link)["telegram"]
    assert (found["status"], found["channel_title"]) == ("found", "Кухни: заметки")
    assert row(db, staff).chat_id is None  # без подтверждения ничего не подключено
    done = confirm(link)
    assert done.status_code == 200 and done.json()["status"] == "connected"
    assert str(CHAT) not in done.text
    assert status(web, staff)["telegram"] == "connected"
    allowed = db.get(ChannelAutopost, (cid(staff), "tg"))
    assert allowed.enabled and allowed.target == str(CHAT) and allowed.updated_by is None
    for action in ("tg.code", "tg.connect"):  # разрешение дал клиент, а не сотрудник, выпустивший ссылку
        log = db.scalar(select(AuditLog).where(AuditLog.client_id == cid(staff), AuditLog.action == action))
        assert log.actor_user_id is None and log.detail["by_link"] is True


def test_working_channel_is_not_replaced_by_link(web, db, staff, link):  # noqa: F811
    post_code(web, code(link))
    found_at = seen(browser(), link)["telegram"]["found_at"]
    assert confirm(link).status_code == 200
    for resp in (call(link, "code"), confirm(link, found_at)):
        assert (resp.status_code, resp.json()["error"]) == (409, "already_connected")
    assert row(db, staff).status == "active"


def test_channel_that_lost_the_bot_is_reconnected_by_link(web, db, staff, link):  # noqa: F811
    post_code(web, code(link))
    assert confirm(link).status_code == 200
    db.execute(update(TgChannel).values(status="needs_action", reason="bot_removed", last_check_at=None))
    db.commit()
    assert status(web, staff)["telegram"] == "lost" and seen(browser(), link)["telegram"]["status"] == "none"
    post_code(web, code(link))
    assert confirm(link).status_code == 200 and row(db, staff).status == "active"


@pytest.mark.parametrize("spoil", ["revoked", "expired", "owner"])
def test_dead_link_gives_nothing(web, db, staff, link, spoil):  # noqa: F811
    post_code(web, code(link))
    found_at = seen(browser(), link)["telegram"]["found_at"]
    if spoil == "revoked":
        access_invites.revoke(db, cid(staff))
    elif spoil == "expired":
        db.execute(update(access_invites._inv).values(created_at=now() - timedelta(days=2),
                                                      expires_at=now() - timedelta(days=1)))
    else:
        db.execute(update(Membership).where(Membership.client_id == cid(staff)).values(role="member"))
    db.commit()
    for resp in (call(link, "code"), confirm(link, found_at)):
        assert (resp.status_code, resp.json()["error"]) == (410, "invalid_link")
    assert row(db, staff).chat_id is None


def test_link_revoked_while_telegram_answers(web, db, staff, link, bot, monkeypatch):  # noqa: F811
    post_code(web, code(link))
    real = tg_channel.Checker.check

    def slow(self, token, chat_id):
        assert web.post("/api/access-link/revoke", headers=staff, json={"domain": "example.org"}).status_code == 200
        return real(self, token, chat_id)

    monkeypatch.setattr(tg_channel.Checker, "check", slow)
    assert confirm(link).status_code == 410
    assert row(db, staff).chat_id is None and db.get(ChannelAutopost, (cid(staff), "tg")) is None


def test_refusals_have_codes(web, db, staff, link, bot, monkeypatch):  # noqa: F811
    assert confirm(link).json()["error"] == "code_expired"
    post_code(web, code(link))
    assert confirm(link, consent=False).json()["error"] == "consent_required"
    assert confirm(link, consent_version="old").json()["error"] == "consent_outdated"
    bot.member = {"status": "administrator", "can_post_messages": False}
    assert confirm(link).json()["error"] == "no_post_right"
    monkeypatch.setattr(service_hold, "is_held", lambda *a, **k: True)
    assert call(link, "code").json()["error"] == "service_hold"
    assert seen(browser(), link)["telegram"] == {"status": "off"}


def test_without_bot_the_block_is_hidden(web, db, staff):  # noqa: F811
    token = issue(web, staff)
    assert seen(browser(), token)["telegram"] == {"status": "off"} and status(web, staff)["telegram"] is None
    assert call(token, "code").json()["error"] == "bot_unavailable"


def test_foreign_origin_and_unknown_secret(web, db, staff, link):  # noqa: F811
    body = {"token": link}
    assert browser().post("/access-link/telegram/code", headers={"Origin": ORIGIN}, json=body).status_code == 403
    for path, extra in (("code", {}), ("confirm", {"found_at": "x", "consent": True, "consent_version": VERSION})):
        assert call("0" * 43, path, **extra).status_code == 410


def test_consent_text_is_the_same_as_in_cabinet():
    source = Path(__file__).parents[2] / "web/src/tgChannel.ts"
    assert '"%s"' % access_telegram.CONSENT_TEXT in source.read_text(encoding="utf-8")
