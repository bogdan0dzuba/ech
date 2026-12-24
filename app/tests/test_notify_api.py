"""API кабинета /api/notify/telegram: владелец, клиент из сессии, изоляция, журнал (решение 51, инварианты 7, 10)."""
import logging
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import sign_in, stable_text
from notify_support import (
    BOT,
    HEADERS,
    NOW,
    TOKEN,
    client_of,
    make_chat,
    make_client,
    messages,
    reload,
    web_user,
)
from sqlalchemy import select, text

from echo_api.main import app
from echo_api.models import AuditLog, NotifyLinkCode, NotifyMessage, NotifyReportMessage
from echo_api.notify.link import code_hash

URL = "/api/notify/telegram"


@pytest.fixture
def owner(web, gw, db, bot):
    """Вошедший владелец клиента (клиент создается при первом входе) и сам клиент."""
    sign_in(web)
    return web, client_of(db, "ivan")


def audit(db, client):
    db.expire_all()
    return [(a.action, a.actor_role) for a in db.scalars(select(AuditLog).where(AuditLog.client_id == client.id)
                                                         .order_by(AuditLog.id))]


def test_requires_login_and_owner_role(owner, db):
    web, client = owner
    assert TestClient(app).get(URL).status_code == 401
    assert TestClient(app).post(URL + "/codes", json={"purpose": "private"}, headers=HEADERS).status_code == 401
    db.execute(text("UPDATE membership SET role = 'member'"))
    db.commit()
    for call in (lambda: web.get(URL), lambda: web.post(URL + "/codes", json={"purpose": "private"}, headers=HEADERS),
                 lambda: web.patch(URL + "/chats/x", json={}, headers=HEADERS),
                 lambda: web.delete(URL + "/chats/x", headers=HEADERS)):
        r = call()
        assert (r.status_code, r.json()) == (403, {"error": "owner_only"})
    assert db.scalar(select(NotifyLinkCode.id)) is None


def test_overview_without_and_with_bot(web, gw, db):
    sign_in(web)
    r = web.get(URL)
    assert r.status_code == 200 and r.json()["configured"] is False and r.json()["bot"] is None
    assert web.post(URL + "/codes", json={"purpose": "private"}, headers=HEADERS).json() == {"error":
                                                                                             "bot_not_configured"}


def test_overview_lists_bot_options_and_only_own_chats(owner, db):
    web, client = owner
    other = web_user_client(db)
    make_chat(db, client, 1001, title="Мой чат")
    make_chat(db, other, 2002)
    data = web.get(URL).json()
    assert data["configured"] is True and data["bot"] == "@" + BOT
    assert data["frequencies"] == ["daily1", "daily2", "daily3", "weekly"]
    assert data["kinds"] == [{"kind": "published", "available": True}, {"kind": "awaiting", "available": True},
                             {"kind": "connections", "available": True}, {"kind": "weekly_report", "available": True},
                             {"kind": "monthly_report", "available": True},
                                {"kind": "positions", "available": False}]
    (chat,) = data["chats"]
    assert chat["title"] == "Мой чат" and chat["status"] == "active" and chat["kinds"] == ["published"]
    assert set(chat) == {"id", "chat_type", "title", "thread_id", "status", "status_reason", "needs_relink",
                         "frequency", "kinds", "consent_at", "paused", "paused_at", "linked_at", "last_sent_at"}
    assert "tg_chat_id" not in chat and "2002" not in stable_text(data)


def web_user_client(db):
    client, _ = make_client(db, "Чужой", "stranger")
    return client


def test_new_codes_links_and_instructions(owner, db):
    web, client = owner
    private = web.post(URL + "/codes", json={"purpose": "private"}, headers=HEADERS)
    assert private.status_code == 201
    body = private.json()
    assert body["link"] == "https://t.me/%s?start=%s" % (BOT, body["code"]) and len(body["code"]) == 22
    assert "Start" in body["instruction"] and body["purpose"] == "private" and body["expires_at"]
    group = web.post(URL + "/codes", json={"purpose": "group"}, headers=HEADERS).json()
    assert group["link"] == "https://t.me/%s?startgroup=%s" % (BOT, group["code"])
    channel = web.post(URL + "/codes", json={"purpose": "channel"}, headers=HEADERS).json()
    assert channel["link"] is None and "/start " + channel["code"] in channel["instruction"] and BOT in \
        channel["instruction"]
    row = db.scalar(select(NotifyLinkCode).where(NotifyLinkCode.code_sha256 == code_hash(body["code"])))
    assert row.client_id == client.id and row.purpose == "private" and row.used_at is None
    assert (row.expires_at - row.created_at) == timedelta(minutes=30)
    # код есть только в ответе: ни в таблицах, ни в журнале
    dump = "".join(db.execute(text("SELECT coalesce(string_agg(t::text, ' '), '') FROM %s t" % t)).scalar_one()
                   for t in ("notify_link_code", "audit_log", "platform_audit_log"))
    assert body["code"] not in dump and group["code"] not in dump
    assert web.post(URL + "/codes", json={"purpose": "email"}, headers=HEADERS).json() == {"error":
                                                                                           "invalid_request"}
    assert [a for a, _ in audit(db, client)] == ["notify.code"] * 3


def test_at_most_10_codes_per_hour_per_client(owner, db):
    web, client = owner
    for _ in range(10):
        assert web.post(URL + "/codes", json={"purpose": "private"}, headers=HEADERS).status_code == 201
    r = web.post(URL + "/codes", json={"purpose": "private"}, headers=HEADERS)
    assert (r.status_code, r.json(), r.headers["Retry-After"]) == (429, {"error": "rate_limited"}, "3600")
    # другой клиент считается отдельно
    other = web_user(_gw(), "2002", "petr")
    assert other.post(URL + "/codes", json={"purpose": "private"}, headers=HEADERS).status_code == 201
    # через час предел снова открыт
    db.execute(text("UPDATE notify_link_code SET created_at = created_at - interval '61 minutes'"))
    db.commit()
    assert web.post(URL + "/codes", json={"purpose": "private"}, headers=HEADERS).status_code == 201


def _gw():
    from echo_api.gateway import get_gateway

    return app.dependency_overrides[get_gateway]()


def test_at_most_5_chats_per_client(owner, db):
    web, client = owner
    for i in range(4):
        make_chat(db, client, 100 + i)
    unlinked = make_chat(db, client, 200, status="unlinked")  # отвязанный чат место не занимает
    assert web.post(URL + "/codes", json={"purpose": "private"}, headers=HEADERS).status_code == 201
    make_chat(db, client, 104)
    r = web.post(URL + "/codes", json={"purpose": "private"}, headers=HEADERS)
    assert (r.status_code, r.json()) == (409, {"error": "chat_limit"})
    assert reload(db, unlinked).status == "unlinked"


def test_patch_saves_settings_and_first_nonempty_kinds_is_consent(owner, db):
    web, client = owner
    chat = make_chat(db, client, 1001, kinds=(), consent=False)
    url = "%s/chats/%s" % (URL, chat.id)
    r = web.patch(url, json={"frequency": "daily3"}, headers=HEADERS)
    assert r.status_code == 200 and r.json()["frequency"] == "daily3" and r.json()["consent_at"] is None
    r = web.patch(url, json={"kinds": ["awaiting", "published", "awaiting"]}, headers=HEADERS)
    assert r.json()["kinds"] == ["awaiting", "published"] and r.json()["consent_at"]
    first = reload(db, chat)
    assert first.consent_at is not None and first.consent_by is not None
    web.patch(url, json={"kinds": []}, headers=HEADERS)  # все галочки сняты: слать нечего, согласие записано
    again = reload(db, chat)
    assert again.kinds == [] and again.consent_at == first.consent_at
    web.patch(url, json={"kinds": ["connections"]}, headers=HEADERS)
    assert reload(db, chat).consent_at == first.consent_at  # согласие пишется один раз
    actions = [a for a, _ in audit(db, client)]
    assert actions == ["notify.settings"] * 4


def test_patch_rejects_unavailable_and_unknown_values(owner, db):
    web, client = owner
    chat = make_chat(db, client, 1001)
    url = "%s/chats/%s" % (URL, chat.id)
    r = web.patch(url, json={"kinds": ["published", "positions"]}, headers=HEADERS)
    assert (r.status_code, r.json()) == (400, {"error": "kind_unavailable"})
    r = web.patch(url, json={"kinds": ["spam"]}, headers=HEADERS)
    assert (r.status_code, r.json()) == (400, {"error": "invalid_request"})
    for bad in ({"frequency": "hourly"}, {"kinds": "published"}, {"paused": "yes"}, {"frequency": 1}):
        r = web.patch(url, json=bad, headers=HEADERS)
        assert (r.status_code, r.json()) == (422, {"error": "invalid_request"}), bad
    got = reload(db, chat)
    assert got.kinds == ["published"] and got.frequency == "daily1" and audit(db, client) == []


def test_pause_cancels_pending_and_resume_clears_pause(owner, db):
    web, client = owner
    chat = make_chat(db, client, 1001)
    db.add(NotifyMessage(client_id=client.id, chat_id=chat.id, slot_at=NOW, window_from=NOW, window_to=NOW, text="x",
                         text_sha256="0" * 64, status="pending"))
    db.commit()
    url = "%s/chats/%s" % (URL, chat.id)
    r = web.patch(url, json={"paused": True}, headers=HEADERS)
    assert r.json()["paused"] is True and r.json()["paused_at"]
    assert [(m.status, m.error) for m in messages(db)] == [("cancelled", "paused")]
    assert web.patch(url, json={"paused": False}, headers=HEADERS).json()["paused"] is False
    assert reload(db, chat).paused_at is None


def test_delete_unlinks_cancels_pending_and_hides_chat(owner, db, tg):
    web, client = owner
    chat = make_chat(db, client, 1001)
    db.add(NotifyMessage(client_id=client.id, chat_id=chat.id, slot_at=NOW, window_from=NOW, window_to=NOW, text="x",
                         text_sha256="0" * 64, status="pending"))
    db.commit()
    url = "%s/chats/%s" % (URL, chat.id)
    assert web.delete(url, headers=HEADERS).status_code == 204
    got = reload(db, chat)
    assert (got.status, got.status_reason) == ("unlinked", "unlinked")
    assert [m.status for m in messages(db)] == ["cancelled"]
    assert web.get(URL).json()["chats"] == []
    assert web.delete(url, headers=HEADERS).status_code == 404  # отвязанный чат недоступен
    assert web.patch(url, json={"paused": True}, headers=HEADERS).status_code == 404
    assert [a for a, _ in audit(db, client)] == ["notify.unlink"]
    assert tg.sent() == []  # в чат при отвязке ничего не пишется


def test_inv10_foreign_chat_is_404_for_read_change_and_delete(owner, db, gw):
    web, client = owner
    mine = make_chat(db, client, 1001)
    petr = web_user(gw, "2002", "petr")
    petr_client = client_of(db, "petr")
    theirs = make_chat(db, petr_client, 2002, kinds=("published",))
    for call in (lambda: web.patch("%s/chats/%s" % (URL, theirs.id), json={"paused": True}, headers=HEADERS),
                 lambda: web.delete("%s/chats/%s" % (URL, theirs.id), headers=HEADERS)):
        r = call()
        assert (r.status_code, r.json()) == (404, {"error": "not_found"})
    assert web.patch("%s/chats/not-a-uuid" % URL, json={}, headers=HEADERS).status_code == 404
    got = reload(db, theirs)
    assert got.status == "active" and got.paused_at is None and got.kinds == ["published"]
    # и наоборот
    assert petr.delete("%s/chats/%s" % (URL, mine.id), headers=HEADERS).status_code == 404
    assert [c["id"] for c in petr.get("%s" % URL).json()["chats"]] == [str(theirs.id)]
    assert reload(db, mine).status == "active"
    # клиент берется из сессии: поле client_id в теле не действует
    r = petr.post(URL + "/codes", json={"purpose": "private", "client_id": str(client.id)}, headers=HEADERS)
    row = db.scalar(select(NotifyLinkCode).where(NotifyLinkCode.client_id == petr_client.id))
    assert r.status_code == 201 and row is not None


def test_cabinet_responses_and_audit_never_contain_bot_token(owner, db, caplog, capsys):
    web, client = owner
    caplog.set_level(logging.DEBUG)
    chat = make_chat(db, client, 1001, status="blocked", status_reason="user_blocked")
    shown = [web.get(URL), web.post(URL + "/codes", json={"purpose": "group"}, headers=HEADERS),
             web.patch("%s/chats/%s" % (URL, chat.id), json={"kinds": ["published"]}, headers=HEADERS),
             web.get("/api/me")]
    assert shown[0].json()["chats"][0]["needs_relink"] is True and shown[0].json()["chats"][0]["status_reason"] \
        == "user_blocked"
    dump = "".join(db.execute(text("SELECT coalesce(string_agg(t::text, ' '), '') FROM %s t" % t)).scalar_one()
                   for t in ("audit_log", "notify_chat", "notify_link_code"))
    out = capsys.readouterr()
    for blob in [r.text for r in shown] + [dump, caplog.text, out.out, out.err]:
        assert TOKEN not in blob and TOKEN.split(":")[1] not in blob and TOKEN[-4:] not in blob


def report_row(db, client, chat, status="pending"):
    monday = NOW.date() - timedelta(days=NOW.weekday())
    db.add(NotifyReportMessage(client_id=client.id, chat_id=chat.id, week_start=monday, text="отчет",
                               text_sha256="0" * 64, status=status, expires_at=NOW + timedelta(hours=48),
                               created_at=NOW))
    db.commit()


def report_states(db):
    db.expire_all()
    return [(r.status, r.error) for r in db.scalars(select(NotifyReportMessage))]


def test_weekly_report_is_off_by_default_and_ticking_it_is_the_consent(owner, db):
    """Недельный отчет (Issue #722): по умолчанию выключен, галочка в кабинете это согласие на отправку чисел в чат."""
    web, client = owner
    chat = make_chat(db, client, 1001, kinds=(), consent=False)
    assert chat.kinds == [] and chat.consent_at is None
    url = "%s/chats/%s" % (URL, chat.id)
    r = web.patch(url, json={"kinds": ["weekly_report"]}, headers=HEADERS)
    assert r.status_code == 200 and r.json()["kinds"] == ["weekly_report"] and r.json()["consent_at"]
    assert audit(db, client) == [("notify.settings", "client")]


def test_unticking_weekly_report_cancels_pending_report_but_not_digests(owner, db):
    web, client = owner
    chat = make_chat(db, client, 1001, kinds=("published", "weekly_report"))
    report_row(db, client, chat)
    db.add(NotifyMessage(client_id=client.id, chat_id=chat.id, slot_at=NOW, window_from=NOW, window_to=NOW, text="x",
                         text_sha256="0" * 64, status="pending"))
    db.commit()
    url = "%s/chats/%s" % (URL, chat.id)
    r = web.patch(url, json={"kinds": ["published"]}, headers=HEADERS)
    assert r.json()["kinds"] == ["published"]
    assert report_states(db) == [("cancelled", "kind_removed")]
    assert [(m.status, m.error) for m in messages(db)] == [("pending", None)]  # сводка идет по своим видам


def test_pause_and_unlink_cancel_pending_report(owner, db):
    web, client = owner
    chat = make_chat(db, client, 1001, kinds=("weekly_report",))
    report_row(db, client, chat)
    url = "%s/chats/%s" % (URL, chat.id)
    web.patch(url, json={"paused": True}, headers=HEADERS)
    assert report_states(db) == [("cancelled", "paused")]
    other = make_chat(db, client, 1002, kinds=("weekly_report",))
    db.execute(text("DELETE FROM notify_report_message"))
    report_row(db, client, other)
    assert web.delete("%s/chats/%s" % (URL, other.id), headers=HEADERS).status_code == 204
    assert report_states(db) == [("cancelled", "unlinked")]


def test_other_clients_chat_report_is_untouched(owner, db):
    web, client = owner
    foreign = web_user_client(db)
    theirs = make_chat(db, foreign, 2002, kinds=("weekly_report",))
    report_row(db, foreign, theirs)
    mine = make_chat(db, client, 1001, kinds=("weekly_report",))
    web.patch("%s/chats/%s" % (URL, mine.id), json={"kinds": [], "paused": True}, headers=HEADERS)
    r = web.patch("%s/chats/%s" % (URL, theirs.id), json={"paused": True}, headers=HEADERS)
    assert r.status_code == 404 and report_states(db) == [("pending", None)]
