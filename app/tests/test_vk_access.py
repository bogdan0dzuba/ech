"""Сообщество ВКонтакте клиента (vk_access.py, docs/VK.md): кабинет, публикатор, отзыв. Поддельный api.vk.com, сети нет.

Главное: сохраняется только проверенный ключ сообщества с правом «Стена», ключ не виден нигде, пост уходит один раз и
только по разрешению владельца.
"""
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from notify_support import web_user
from sqlalchemy import select, text, update
from test_announce import BODY, DESC
from test_publisher import MERGE, FakeChannel, FakeClock, Platform, approve, pub, publisher, seal_baseline, sha

from echo_api import crypto, deletion_revoke, rewrap, vk_access
from echo_api.backup_check import check as backup_check
from echo_api.main import app
from echo_api.models import AuditLog, ChannelAutopost, Client, Site, VkChannelAccess, now
from echo_api.publishing import content as c
from echo_api.publishing.live import LiveSource

H = {"Origin": ORIGIN}
URL = "/api/connections/vk"
KEY = "vk1.a." + "K" * 60
GROUP = 244423491
SECRET = b"s" * 32


class FakeVk:
    def __init__(self):
        self.calls, self.mask, self.group, self.errors, self.down = [], 8192 | 262144, GROUP, {}, False
        self.name = "Кухни: заметки"

    def __call__(self, request):
        method = request.url.path.rsplit("/", 1)[-1]
        assert request.url.host == "api.vk.com" and request.method == "POST" and not request.url.query
        fields = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.calls.append((method, fields))
        if self.down:
            raise httpx.ConnectError("нет сети", request=request)
        if method in self.errors:
            return httpx.Response(200, json={"error": {"error_code": self.errors[method], "error_msg": KEY}})
        return httpx.Response(200, json={"response": {
            "groups.getTokenPermissions": {"mask": self.mask, "permissions": []},
            "groups.getById": {"groups": [{"id": self.group, "name": self.name, "screen_name": "kuhni"}]},
            "wall.post": {"post_id": 77}}[method]})

    def posts(self):
        return [f for m, f in self.calls if m == "wall.post"]


@pytest.fixture
def fake():
    fake = FakeVk()
    app.dependency_overrides[vk_access.get_checker] = lambda: vk_access.Checker(httpx.MockTransport(fake))
    yield fake
    app.dependency_overrides.pop(vk_access.get_checker, None)


@pytest.fixture
def web(web, monkeypatch):
    monkeypatch.setattr(vk_access, "CHECK_INTERVAL", 0)
    return web


def put(web, **over):
    return web.put(URL, headers=H, json={"key": KEY, "consent": True, "consent_version": vk_access.CONSENT_VERSION,
                                         **over})


def row(db):
    db.expire_all()
    return db.scalar(select(VkChannelAccess).order_by(VkChannelAccess.created_at))


def autopost(db):
    db.expire_all()
    return db.scalar(select(ChannelAutopost).where(ChannelAutopost.channel == "vk"))


def test_connect_checks_key_and_allows_announcements(web, db, fake, caplog):
    caplog.set_level(logging.DEBUG)
    sign_in(web)
    assert web.get(URL).json()["status"] == "none"
    r = put(web, key="  %s \n" % KEY)
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
    body = r.json()
    assert (body["status"], body["group"], body["autopost"]) == ("active", "Кухни: заметки", True)
    assert body["group_url"] == "https://vk.com/club%d" % GROUP
    assert [m for m, _ in fake.calls] == ["groups.getTokenPermissions", "groups.getById"]
    assert all(f["access_token"] == KEY for _, f in fake.calls)
    assert autopost(db).target == "vk:%d" % GROUP
    # ключа нет ни в ответах, ни в журналах, в базе только шифртекст
    log = json.dumps([[a.action, a.detail] for a in db.scalars(select(AuditLog))], ensure_ascii=False)
    assert KEY not in r.text + web.get(URL).text + caplog.text + log
    assert KEY.encode() not in row(db).token_enc and str(GROUP) not in log


@pytest.mark.parametrize("mask,errors,code,status", [
    (262144, {}, "no_wall_right", 422), (8192, {"groups.getTokenPermissions": 5}, "key_invalid", 422),
    (8192, {"groups.getTokenPermissions": 15}, "not_community_key", 422),
    (8192, {"groups.getTokenPermissions": 1051}, "not_community_key", 422),
    (8192, {"groups.getById": 10}, "network", 502), ("x", {}, "network", 502),
])
def test_unfit_key_is_not_saved_and_previous_access_stays(web, db, fake, mask, errors, code, status):
    sign_in(web)
    assert put(web).status_code == 200
    before = row(db).token_enc
    fake.mask, fake.errors = mask, errors
    r = put(web, key="vk1.a." + "Z" * 60)
    assert (r.status_code, r.json()) == (status, {"error": code})
    assert row(db).token_enc == before and row(db).status == "active"


@pytest.mark.parametrize("over,code", [
    ({"key": "короткий"}, "key_format"), ({"key": "a b" * 40}, "key_format"), ({"key": "a" * 513}, "key_format"),
    ({"consent": False}, "consent_required"), ({"consent_version": "старая"}, "consent_outdated")])
def test_bad_input_never_goes_to_vk(web, db, fake, over, code):
    sign_in(web)
    assert put(web, **over).json() == {"error": code}
    assert fake.calls == [] and autopost(db) is None


def test_bad_body_does_not_echo_key(web, fake):
    sign_in(web)
    r = put(web, consent="да")
    assert r.status_code == 422 and KEY not in r.text


def test_network_failure_is_not_a_verdict(web, db, fake):
    sign_in(web)
    put(web)
    fake.down = True
    r = web.post(URL + "/check", headers=H).json()
    assert r["status"] == "active" and r["problem"] == "network"


def test_recheck_finds_revoked_key_and_brings_access_back(web, db, fake):
    sign_in(web)
    assert web.post(URL + "/check", headers=H).json() == {"error": "not_connected"}
    put(web)
    fake.errors = {"groups.getTokenPermissions": 5}
    r = web.post(URL + "/check", headers=H).json()
    assert (r["status"], r["reason"], r["autopost"]) == ("needs_action", "key_invalid", True)
    fake.errors = {}
    assert web.post(URL + "/check", headers=H).json()["status"] == "active"
    fake.group = 5
    assert web.post(URL + "/check", headers=H).json()["reason"] == "key_invalid"


def test_rate_limit(web, db, fake, monkeypatch):
    monkeypatch.setattr(vk_access, "CHECK_INTERVAL", 60)
    sign_in(web)
    assert put(web).status_code == 200
    r = put(web)
    assert r.status_code == 429 and r.headers["Retry-After"] == "60" and len(fake.calls) == 2


def test_switch_disconnect_and_rights(web, db, gw, fake):
    sign_in(web)
    assert web.put(URL + "/autopost", json={"enabled": True}, headers=H).json() == {"error": "not_connected"}
    assert web.delete(URL, headers=H).json() == {"error": "not_connected"}
    put(web)
    assert web.put(URL + "/autopost", json={"enabled": False}, headers=H).json()["autopost"] is False
    assert web.put(URL + "/autopost", json={"enabled": True}, headers=H).json()["autopost"] is True
    assert web.put(URL + "/autopost", json={"enabled": 1}, headers=H).status_code == 422
    db.execute(text("UPDATE membership SET role='member'"))
    db.commit()
    assert web.get(URL).json()["status"] == "active"
    for call in (lambda: put(web), lambda: web.post(URL + "/check", headers=H), lambda: web.delete(URL, headers=H),
                 lambda: web.put(URL + "/autopost", json={"enabled": False}, headers=H)):
        assert call().status_code == 403
    db.execute(text("UPDATE membership SET role='owner'"))
    db.commit()
    assert web.delete(URL, headers=H).json() == {"disconnected": True}
    r = row(db)
    assert (r.status, r.token_enc, r.group_id, r.group_name) == ("revoked", None, None, None)
    assert autopost(db).enabled is False and web.get(URL).json() == {
        "status": "none", "reason": "client", "consent_version": vk_access.CONSENT_VERSION}
    with TestClient(app) as anon:
        assert anon.get(URL).status_code == 401


def test_community_belongs_to_one_client(web, db, gw, fake):
    sign_in(web)
    put(web)
    other = web_user(gw, "4004", "kirill")
    assert put(other).json() == {"error": "group_taken"}
    # ключ первого клиента удалили в сообществе: новый ключ администратора его вытесняет
    fake.errors = {"groups.getTokenPermissions": 5}
    web.post(URL + "/check", headers=H)
    fake.errors = {}
    assert put(other).json()["status"] == "active"
    assert web.get(URL).json()["reason"] == "group_released"
    assert [a.enabled for a in db.scalars(select(ChannelAutopost).order_by(ChannelAutopost.since))] == [False, True]


def test_two_clients_at_once_get_one_community(web, db, gw, fake):
    sign_in(web)
    other = web_user(gw, "4004", "kirill")
    with ThreadPoolExecutor(2) as pool:
        got = sorted(r.status_code for r in pool.map(put, (web, other)))
    assert got == [200, 409]


def test_service_hold_blocks_connect_but_not_switching_off(web, db, fake):
    sign_in(web)
    put(web)
    db.execute(update(Client).values(status="closed"))
    db.commit()
    assert put(web).json() == {"error": "service_hold"}
    assert web.put(URL + "/autopost", json={"enabled": True}, headers=H).json() == {"error": "service_hold"}
    assert web.put(URL + "/autopost", json={"enabled": False}, headers=H).json()["autopost"] is False


# ---------- публикатор ----------


@pytest.fixture
def ready(web, db, fake):
    """Клиент подключил сообщество; статья согласована. run: запуск публикатора с настоящим источником канала."""
    sign_in(web)
    cid = db.scalar(select(Client.id))
    db.add(Site(client_id=cid, url="https://kuhni.ru", engine="wordpress"))
    db.commit()
    seal_baseline(db, cid)
    put(web)
    clock, site = FakeClock(now() + timedelta(seconds=1)), Platform()
    live = LiveSource(SECRET, vk_transport=httpx.MockTransport(fake))

    class Both:
        def get(self, db_, client_id, channel):
            return FakeChannel(site) if channel == "site" else live.get(db_, client_id, channel)

    def article(slug="kak-vybrat"):
        r = c.import_article(db, cid, c.ImportedArticle(
            slug=slug, title="Как выбрать кухню: таблица размеров", html="<p>%s</p>" % slug, merge_sha=MERGE,
            content_sha256=sha(slug), meta_description=DESC, body_md=BODY), now=clock())
        db.commit()
        approve(db, cid, r.article_id)
        return r.article_id

    def run(times=4, **step):
        for _ in range(times):
            publisher(Both(), clock, page_ok=lambda url: True).run_once()
            clock.advance(**(step or {"minutes": 5}))
        db.expire_all()

    return cid, article, run


def test_published_article_goes_to_wall_once(web, db, fake, ready):
    cid, article, run = ready
    aid = article()
    run()
    (post,) = fake.posts()
    assert post["owner_id"] == "-%d" % GROUP and post["from_group"] == "1" and post["access_token"] == KEY
    assert post["message"].startswith("Как выбрать кухню") and "**" not in post["message"]
    assert post["message"].count("https://kuhni.ru/kak-vybrat/?utm_source=vk") == 1
    p = pub(db, aid, "vk")
    assert (p.status, p.mode, p.target) == ("published", "auto", "vk:%d" % GROUP)
    assert p.url == "https://vk.com/wall-%d_77" % GROUP


def test_switched_off_community_gets_nothing(web, db, fake, ready):
    cid, article, run = ready
    web.put(URL + "/autopost", json={"enabled": False}, headers=H)
    aid = article()
    run()
    assert fake.posts() == [] and pub(db, aid, "vk") is None


@pytest.mark.parametrize("code,reason", [(5, "key_invalid"), (15, "no_wall_right"), (27, "not_community_key")])
def test_access_refusal_waits_for_owner_and_next_article_does_not_burn(web, db, fake, ready, code, reason):
    cid, article, run = ready
    fake.errors = {"wall.post": code}
    first = article()
    run()
    assert len(fake.posts()) == 1 and pub(db, first, "vk").status == "failed"
    r = row(db)
    assert (r.status, r.reason) == ("needs_action", reason)
    second = article("vtoraya")
    run(hours=13)
    assert len(fake.posts()) == 1 and pub(db, second, "vk").status == "pending"
    fake.errors = {}
    assert put(web).json()["status"] == "active"
    run(hours=13)
    assert len(fake.posts()) == 2 and pub(db, second, "vk").status == "published"


def test_refusal_of_text_does_not_touch_connection(web, db, fake, ready):
    cid, article, run = ready
    fake.errors = {"wall.post": 214}
    aid = article()
    run()
    assert pub(db, aid, "vk").status == "failed" and row(db).status == "active"


def test_mark_problem_ignores_replaced_key(web, db, fake):
    sign_in(web)
    put(web)
    old, cid = row(db).token_enc, row(db).client_id
    put(web)
    assert vk_access.mark_problem(db, cid, old, "key_invalid") is False and row(db).status == "active"
    assert vk_access.mark_problem(db, cid, row(db).token_enc, "network") is False


# ---------- удаление данных, копии, смена ключа ----------


def test_deletion_backup_check_and_rewrap(web, db, fake, monkeypatch):
    sign_in(web)
    put(web)
    cid = row(db).client_id
    assert backup_check(db)["vk_group"] == (1, 0)
    db.rollback()
    monkeypatch.setenv("TOKEN_ENC_KEY_PREV", __import__("os").environ["TOKEN_ENC_KEY"])
    monkeypatch.setenv("TOKEN_ENC_KEY", crypto.generate_key())
    before = row(db).token_enc
    assert rewrap.main() == 0
    assert row(db).token_enc != before
    monkeypatch.delenv("TOKEN_ENC_KEY_PREV")
    assert vk_access.load(db, cid).token == KEY and KEY not in repr(vk_access.load(db, cid))
    assert "vk" in deletion_revoke.live_access(db, cid)
    assert deletion_revoke._vk(db, cid) == "erased_client_must_revoke"
    assert deletion_revoke._vk(db, cid) == "none" and "vk" not in deletion_revoke.live_access(db, cid)
