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
from sqlalchemy.orm import Session
from test_announce import BODY, DESC
from test_publisher import MERGE, FakeChannel, FakeClock, Platform, approve, pub, publisher, seal_baseline, sha
from test_tg_channel import meet

from echo_api import crypto, deletion_revoke, projects, rewrap, vk_access
from echo_api.backup_check import check as backup_check
from echo_api.main import app
from echo_api.models import (
    Article,
    AuditLog,
    ChannelAutopost,
    Client,
    DeletionRequest,
    Membership,
    Publication,
    PublisherGuard,
    Site,
    VkChannelAccess,
    now,
)
from echo_api.publishing import content as c
from echo_api.publishing import crosspost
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
        self.dead = self.down_for = self.hook = None

    def __call__(self, request):
        method = request.url.path.rsplit("/", 1)[-1]
        assert request.url.host == "api.vk.com" and request.method == "POST" and not request.url.query
        fields = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.calls.append((method, fields))
        if self.hook is not None:
            hook, self.hook = self.hook, None
            hook()
        if self.dead and self.dead in fields["access_token"]:
            return httpx.Response(200, json={"error": {"error_code": 5}})
        if self.down or (self.down_for and self.down_for in fields["access_token"]):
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
    monkeypatch.setattr(vk_access, "OPEN", True)
    return web


def sites(db):
    """Разрешение на анонсы дается для сайта клиента: у каждого клиента есть сайт."""
    for cid in db.scalars(select(Client.id).where(Client.id.not_in(select(Site.client_id)))).all():
        db.add(Site(client_id=cid, url="https://kuhni.ru", engine="wordpress"))
    db.commit()


def enter(web, db):
    sign_in(web)
    sites(db)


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
    enter(web, db)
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
    enter(web, db)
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
    enter(web, db)
    assert put(web, **over).json() == {"error": code}
    assert fake.calls == [] and autopost(db) is None


def test_bad_body_does_not_echo_key(web, db, fake):
    enter(web, db)
    r = put(web, consent="да")
    assert r.status_code == 422 and KEY not in r.text


def test_network_failure_is_not_a_verdict(web, db, fake):
    enter(web, db)
    put(web)
    fake.down = True
    r = web.post(URL + "/check", headers=H).json()
    assert r["status"] == "active" and r["problem"] == "network"


def test_recheck_finds_revoked_key_and_brings_access_back(web, db, fake):
    enter(web, db)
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
    enter(web, db)
    assert put(web).status_code == 200
    r = put(web)
    assert r.status_code == 429 and r.headers["Retry-After"] == "60" and len(fake.calls) == 2


def test_switch_disconnect_and_rights(web, db, gw, fake):
    enter(web, db)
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
        "status": "none", "reason": "client", "consent_version": vk_access.CONSENT_VERSION, "available": True}
    with TestClient(app) as anon:
        assert anon.get(URL).status_code == 401


def test_disconnect_of_replaced_key_is_refused(web, db, fake):
    """Вопрос «Отключить?» открыт до замены ключа (Issue #1206, раунд 14)."""
    enter(web, db)
    shown = put(web).json()["version"]
    assert put(web).json()["version"] != shown
    r = web.delete(URL, params={"expected": shown}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "connection_changed"})
    assert row(db).status == "active" and row(db).token_enc and autopost(db).enabled
    web.post(URL + "/check", headers=H)
    fresh = web.get(URL).json()["version"]
    assert web.delete(URL, params={"expected": fresh}, headers=H).json() == {"disconnected": True}
    assert web.delete(URL, params={"expected": fresh}, headers=H).json() == {"error": "not_connected"}  # повтор


def test_community_belongs_to_one_client(web, db, gw, fake):
    enter(web, db)
    put(web)
    other = web_user(gw, "4004", "kirill")
    sites(db)
    assert put(other).json() == {"error": "group_taken"}
    # ключ первого клиента удалили в сообществе: новый ключ администратора его вытесняет
    fake.errors = {"groups.getTokenPermissions": 5}
    web.post(URL + "/check", headers=H)
    fake.errors = {}
    assert put(other).json()["status"] == "active"
    assert web.get(URL).json()["reason"] == "group_released"
    assert [a.enabled for a in db.scalars(select(ChannelAutopost).order_by(ChannelAutopost.since))] == [False, True]


@pytest.mark.parametrize("answer,status", [(5, "active"), (None, None)])
def test_deleted_key_of_holder_does_not_keep_community_forever(web, db, gw, fake, answer, status):
    """Держатель удалил ключ, мы об этом не знаем: перед отказом проверяем его ключ. Сбой сети держателя не трогает."""
    enter(web, db)
    put(web, key="vk1.a." + "O" * 60)
    other = web_user(gw, "4004", "kirill")
    sites(db)
    if answer is None:
        fake.down_for = "O" * 60
        assert put(other).json() == {"error": "group_taken"} and web.get(URL).json()["status"] == "active"
    else:
        fake.dead = "O" * 60
        assert put(other).json()["status"] == "active"
        assert web.get(URL).json()["reason"] == "group_released"


def test_unreadable_key_is_a_verdict_not_a_crash(web, db, fake):
    enter(web, db)
    put(web)
    db.execute(update(VkChannelAccess).values(token_enc=crypto.encrypt(KEY, row(db).client_id, "vk", "group:1")))
    db.commit()
    r = web.post(URL + "/check", headers=H)
    assert (r.status_code, r.json()["status"], r.json()["reason"]) == (200, "needs_action", "key_invalid")
    assert put(web).json()["status"] == "active"


@pytest.mark.parametrize("change", ["replace", "disconnect"])
def test_check_does_not_judge_access_changed_meanwhile(web, db, fake, change):
    enter(web, db)
    put(web)

    def meanwhile():
        fake.errors = {}
        put(web) if change == "replace" else web.delete(URL, headers=H)
        fake.errors = {"groups.getTokenPermissions": 5}

    fake.errors, fake.hook = {"groups.getTokenPermissions": 5}, meanwhile
    web.post(URL + "/check", headers=H)
    r = row(db)
    assert (r.status, r.reason) == (("active", None) if change == "replace" else ("revoked", "client"))


def test_no_site_and_former_owner_get_nothing(web, db, fake):
    sign_in(web)
    assert put(web).json() == {"error": "no_site"} and fake.calls == []
    sites(db)
    fake.hook = lambda: (db.execute(text("UPDATE membership SET role = 'member'")), db.commit())
    r = put(web)
    assert (r.status_code, r.json()) == (403, {"error": "owner_only"})
    assert row(db).status == "revoked" and autopost(db) is None


def test_switch_rechecks_owner_under_lock(web, db, fake, monkeypatch):
    """Проект передали, пока переключатель ждал: включить анонсы прежний владелец уже не может."""
    enter(web, db)
    put(web)
    web.put(URL + "/autopost", json={"enabled": False}, headers=H)
    real = vk_access.svc.lock_owner

    def handed_over(db_, user_id, client_id):
        db_.execute(text("UPDATE membership SET role = 'member'"))
        return real(db_, user_id, client_id)

    monkeypatch.setattr(vk_access.svc, "lock_owner", handed_over)
    r = web.put(URL + "/autopost", json={"enabled": True}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "owner_only"}) and autopost(db).enabled is False


def test_before_live_check_only_staff_can_connect(web, db, fake, monkeypatch):
    monkeypatch.setattr(vk_access, "OPEN", False)
    enter(web, db)
    assert web.get(URL).json()["available"] is False
    r = put(web)
    assert (r.status_code, r.json(), fake.calls) == (403, {"error": "not_open"}, [])
    db.execute(text("UPDATE app_user SET platform_role = 'admin'"))
    db.commit()
    assert web.get(URL).json()["available"] is True
    web.headers[projects.HEADER] = str(db.scalar(select(Client.id)))
    assert put(web).json()["status"] == "active"


def test_before_live_check_owner_of_internal_project_can_connect(web, db, fake, monkeypatch):
    """Проектом Echo AI владеет вход с ролью клиента: живая проверка идет там. Обычному проекту отметка не помогает."""
    monkeypatch.setattr(vk_access, "OPEN", False)
    enter(web, db)
    db.add(Client(slug="internal-sosed", name="Сосед", internal=True))
    db.commit()
    assert web.get(URL).json()["available"] is False and put(web).status_code == 403 and fake.calls == []
    db.execute(text("UPDATE client SET internal = true"))
    db.commit()
    assert web.get(URL).json()["available"] is True
    assert put(web).json()["status"] == "active"


def test_two_clients_at_once_get_one_community(web, db, gw, fake):
    enter(web, db)
    other = web_user(gw, "4004", "kirill")
    sites(db)
    with ThreadPoolExecutor(2) as pool:
        got = sorted(r.status_code for r in pool.map(put, (web, other)))
    assert got == [200, 409]


@pytest.mark.parametrize("what", ["connect", "autopost_off", "disconnect"])
def test_article_consent_and_community_change_do_not_deadlock(web, db, fake, monkeypatch, what):
    """#1438: замок клиента берут до его строки и строки сообщества, как согласование статей."""
    enter(web, db)
    put(web)
    cid = row(db).client_id
    user = db.scalar(select(Membership.user_id).where(Membership.client_id == cid))
    db.rollback()

    def job(s):
        if what == "connect":
            return vk_access.connect(s, vk_access.Checker(httpx.MockTransport(fake)), cid, user, KEY, consent=True,
                                     consent_version=vk_access.CONSENT_VERSION).status
        if what == "disconnect":
            return vk_access.revoke(s, cid, user)
        return vk_access.set_autopost(s, cid, user, False).status

    mine, his = meet(monkeypatch, db.get_bind(), c, "lock_client", lambda: web.put(
        "/api/articles/auto-accept", json={"enabled": False}, headers=H).status_code, job)
    assert mine < 500 and his == (True if what == "disconnect" else "active")


@pytest.mark.parametrize("what", ["autopost_off", "disconnect"])
def test_holder_presses_a_button_while_community_is_taken_over(web, db, gw, fake, monkeypatch, what):
    enter(web, db)
    put(web)
    holder = row(db).client_id
    db.execute(text("UPDATE vk_channel SET status = 'needs_action', reason = 'key_invalid'"))
    db.commit()
    web_user(gw, "4004", "kirill")
    sites(db)
    cid = db.scalar(select(Client.id).where(Client.id != holder))
    user = db.scalar(select(Membership.user_id).where(Membership.client_id == cid))
    db.rollback()

    def job(s):
        return vk_access.connect(s, vk_access.Checker(httpx.MockTransport(fake)), cid, user, KEY, consent=True,
                                 consent_version=vk_access.CONSENT_VERSION).status

    def press():
        if what == "disconnect":
            return web.delete(URL, headers=H).status_code
        return web.put(URL + "/autopost", json={"enabled": False}, headers=H).status_code

    assert meet(monkeypatch, db.get_bind(), crosspost, "revoke", press, job) == (200, "active")


def test_community_is_taken_over_when_holder_only_starts_to_disconnect(web, db, gw, fake, monkeypatch):
    """Прежний держатель уже взял свой замок, но еще не строку: новый владелец ждет замка, а не держит строку."""
    enter(web, db)
    put(web)
    holder = row(db).client_id
    db.execute(text("UPDATE vk_channel SET status = 'needs_action', reason = 'key_invalid'"))
    db.commit()
    web_user(gw, "4004", "kirill")
    sites(db)
    cid = db.scalar(select(Client.id).where(Client.id != holder))
    user = db.scalar(select(Membership.user_id).where(Membership.client_id == cid))
    bind = db.get_bind()
    db.rollback()

    def leave():
        with Session(bind=bind) as s:
            return vk_access.revoke(s, holder, None)

    def job(s):
        return vk_access.connect(s, vk_access.Checker(httpx.MockTransport(fake)), cid, user, KEY, consent=True,
                                 consent_version=vk_access.CONSENT_VERSION).status

    assert meet(monkeypatch, bind, vk_access, "get", leave, job) == (True, "active")


def test_service_hold_blocks_connect_but_not_switching_off(web, db, fake):
    enter(web, db)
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
    enter(web, db)
    cid = db.scalar(select(Client.id))
    seal_baseline(db, cid)
    put(web)
    clock, site = FakeClock(now() + timedelta(seconds=1)), Platform()
    live = LiveSource(SECRET, vk_transport=httpx.MockTransport(fake))

    class Both:
        def get(self, db_, client_id, channel):
            return FakeChannel(site) if channel == "site" else live.get(db_, client_id, channel)

    def article(slug="kak-vybrat", **over):
        r = c.import_article(db, cid, c.ImportedArticle(
            slug=slug, title="Как выбрать кухню: таблица размеров", html="<p>%s</p>" % slug, merge_sha=MERGE,
            content_sha256=sha(slug), meta_description=DESC, body_md=BODY, **over), now=clock())
        db.commit()
        if r.status == "created":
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


# 15 бывает и отказом карточке статьи: тот же текст пробуем без нее, поэтому запросов два
@pytest.mark.parametrize("code,reason,tries", [(5, "key_invalid", 1), (15, "no_wall_right", 2), (27, "key_invalid", 1)])
def test_access_refusal_waits_for_owner_and_no_announcement_is_lost(web, db, fake, ready, code, reason, tries):
    cid, article, run = ready
    fake.errors = {"wall.post": code}
    first = article()
    run()
    assert len(fake.posts()) == tries and pub(db, first, "vk").status == "pending"
    r = row(db)
    assert (r.status, r.reason) == ("needs_action", reason)
    second = article("vtoraya")
    run(hours=13)
    assert len(fake.posts()) == tries and pub(db, second, "vk").status == "pending"
    fake.errors = {}
    assert put(web).json()["status"] == "active"
    run(hours=13)
    assert len(fake.posts()) == tries + 2 and {pub(db, a, "vk").status for a in (first, second)} == {"published"}


def test_refusal_of_text_does_not_touch_connection(web, db, fake, ready):
    cid, article, run = ready
    fake.errors = {"wall.post": 222}
    aid = article()
    run()
    assert pub(db, aid, "vk").status == "failed" and row(db).status == "active"


def test_wall_limit_is_retried_later(web, db, fake, ready):
    cid, article, run = ready
    fake.errors = {"wall.post": 214}
    aid = article()
    run()
    assert len(fake.posts()) == 1 and pub(db, aid, "vk").status == "pending" and row(db).status == "active"
    fake.errors = {}
    run(hours=2)
    assert len(fake.posts()) == 2 and pub(db, aid, "vk").status == "published"


def test_unreadable_key_does_not_stop_site(web, db, fake, ready):
    cid, article, run = ready
    db.execute(update(VkChannelAccess).values(token_enc=crypto.encrypt(KEY, cid, "vk", "group:1")))
    db.commit()
    aid = article()
    run()
    assert pub(db, aid, "site").status == "published" and fake.posts() == []
    assert (row(db).status, row(db).reason) == ("needs_action", "key_invalid")


READY = "Готовый анонс про кухню.\n\nЧитать: {{article_url}}"
READY_VARIANT = c.ImportedVariant("vk", READY, sha("vk"))


def test_manual_row_is_hidden_while_announcement_goes_itself(web, db, fake, ready):
    """Рядом с «выйдет сам» строка «публикуете вы» звала бы выложить анонс второй раз."""
    cid, article, run = ready
    aid = article(variants=(READY_VARIANT,))

    def rows():
        return [r["channel"] for r in web.get(f"/api/articles/{aid}/manual").json()["rows"]]

    assert rows() == ["site"]
    web.put(URL + "/autopost", json={"enabled": False}, headers=H)
    assert rows() == ["site", "vk"]
    web.put(URL + "/autopost", json={"enabled": True}, headers=H)
    assert rows() == ["site"]
    db.execute(update(VkChannelAccess).values(status="needs_action", reason="key_invalid"))
    db.commit()
    assert rows() == ["site", "vk"]  # сам не уйдет, пока ключ не починят


@pytest.mark.parametrize("shown", [False, True])
def test_ready_announcement_from_repo_goes_by_same_permission(web, db, fake, ready, shown):
    """Одно правило: разрешение есть, готовый анонс уходит сам; текст уже выдан человеку: решает человек."""
    cid, article, run = ready
    aid = article(variants=(READY_VARIANT,))
    p = pub(db, aid, "vk")
    assert p.mode == "manual"
    if shown:
        c.audit(db, cid, "manual_text_shown", role="client", object_id=p.id, now=now())
        db.commit()
    run()
    db.refresh(p)
    if shown:
        assert (p.mode, p.status, fake.posts()) == ("manual", "pending", [])
    else:
        assert (p.mode, p.status) == ("auto", "published")
        assert fake.posts()[0]["message"].startswith("Готовый анонс про кухню.")


def test_ready_announcement_returns_to_person_when_switched_off(web, db, fake, ready):
    cid, article, run = ready
    fake.errors = {"wall.post": 214}
    aid = article(variants=(READY_VARIANT,))
    run()
    assert (pub(db, aid, "vk").mode, len(fake.posts())) == ("auto", 1)
    web.put(URL + "/autopost", json={"enabled": False}, headers=H)
    fake.errors = {}
    run(hours=2)
    p = pub(db, aid, "vk")
    assert (p.mode, p.status, len(fake.posts())) == ("manual", "pending", 1)


@pytest.mark.parametrize("flag", ["maybe_posted", "restore_check"])
def test_ready_announcement_that_may_be_posted_is_not_given_to_person(web, db, fake, ready, flag):
    cid, article, run = ready
    fake.errors = {"wall.post": 214}
    aid = article(variants=(READY_VARIANT,))
    run()
    db.execute(update(Publication).where(Publication.channel == "vk").values(**{flag: True}))
    db.commit()
    web.put(URL + "/autopost", json={"enabled": False}, headers=H)
    crosspost.expire(db, now() + timedelta(days=30))
    db.commit()
    assert pub(db, aid, "vk").mode == "auto"


def test_ready_announcement_too_late_for_server_returns_to_person(web, db, fake, ready):
    """Ключ не работал дольше недели: сам анонс уже не уйдет, человек может скопировать текст."""
    cid, article, run = ready
    fake.errors = {"wall.post": 5}
    aid = article(variants=(READY_VARIANT,))
    run()
    assert pub(db, aid, "vk").mode == "auto"
    run(times=9, days=1)
    fake.errors = {}
    put(web)
    run(times=2)
    p = pub(db, aid, "vk")
    assert (p.mode, p.status, len(fake.posts())) == ("manual", "pending", 1)
    assert c.manual_material(db, cid, p.id, secret=SECRET).body.startswith("Готовый анонс про кухню.")


def test_undone_manual_mark_is_not_followed_by_server_post(web, db, fake, ready):
    """Человек отметил пост «вышло» своим текстом, отметку отменили: пост мог выйти, сервер второй не делает."""
    cid, article, run = ready
    aid = article(variants=(READY_VARIANT,))
    p = pub(db, aid, "vk")
    p.status, p.url, p.published_at = "published", "https://vk.com/wall-1_1", now()
    db.commit()
    c.undo_manual_published(db, cid, p.id, reason="не тот адрес", user_id=None, now=now())
    db.commit()
    run(times=2)
    p = pub(db, aid, "vk")
    assert (p.mode, p.status, fake.posts()) == ("manual", "pending", [])


def test_text_given_to_person_is_never_followed_by_server_post(web, db, fake, ready):
    """Человек получил текст, потом вариант убрали из репозитория и вернули: сервер второй записи не делает."""
    cid, article, run = ready
    aid = article(variants=(READY_VARIANT,))
    pid = pub(db, aid, "vk").id
    c.audit(db, cid, "manual_text_shown", role="client", object_id=pid, now=now())
    db.commit()
    run()
    for variants in ((), (READY_VARIANT,), (c.ImportedVariant("vk", READY + " ", sha("vk2")),), ()):
        article(variants=variants)
        run(times=2)
        p = pub(db, aid, "vk")
        assert (p.id, p.mode, p.status, fake.posts()) == (pid, "manual", "pending", [])


@pytest.mark.parametrize("resent", [False, True])
@pytest.mark.parametrize("own_text", [False, True])
def test_announcement_lost_in_restore_goes_to_human(web, db, fake, ready, own_text, resent):
    """База из копии: анонс (готовый или собранный сервером) мог уже уйти, решает человек. resent: после снятия запрета
    дату сдвинули и статья отправлена на сайт заново (решение 1259)."""
    cid, article, run = ready
    web.put(URL + "/autopost", json={"enabled": False}, headers=H)
    aid = article(variants=(READY_VARIANT,) if own_text else ())
    db.execute(update(ChannelAutopost).values(enabled=True))
    at = now()
    released = at - timedelta(minutes=1) if resent else at + timedelta(minutes=1)
    if resent:
        db.execute(update(Article).values(created_at=at - timedelta(days=1), publish_after=at))
    db.commit()
    site = pub(db, aid, "site")
    db.execute(update(Publication).where(Publication.id == site.id).values(
        status="published", url="https://kuhni.ru/kak-vybrat/", published_at=at, attempt_started_at=at))
    db.execute(update(PublisherGuard).values(released_at=released))
    if db.get(PublisherGuard, 1) is None:
        db.add(PublisherGuard(id=1, released_at=released))
    db.commit()
    assert crosspost.prepare(db, cid, aid, "vk", now()) == ("approved" if own_text else "created")
    db.commit()
    p = pub(db, aid, "vk")
    assert (p.mode, p.restore_check) == ("auto", True)


def test_mark_problem_ignores_replaced_key(web, db, fake):
    enter(web, db)
    put(web)
    old, cid = row(db).token_enc, row(db).client_id
    put(web)
    assert vk_access.mark_problem(db, cid, old, "key_invalid") is False and row(db).status == "active"
    assert vk_access.mark_problem(db, cid, row(db).token_enc, "network") is False


# ---------- удаление данных, копии, смена ключа ----------


def test_deletion_backup_check_and_rewrap(web, db, fake, monkeypatch):
    enter(web, db)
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
    assert vk_access.load(row(db)).token == KEY and KEY not in repr(vk_access.load(row(db)))
    assert "vk" in deletion_revoke.live_access(db, cid)
    assert deletion_revoke._vk(db, cid) == "erased_client_must_revoke"
    assert deletion_revoke._vk(db, cid) == "none" and "vk" not in deletion_revoke.live_access(db, cid)


def test_revoke_all_includes_community(web, db, fake):
    enter(web, db)
    put(web)
    cid = row(db).client_id
    req = DeletionRequest(client_id=cid, client_ref=str(cid), status="approved")
    db.add(req)
    db.commit()
    assert deletion_revoke.revoke_all(db, req.id)["vk"] == "erased_client_must_revoke"
    assert (row(db).status, row(db).token_enc, row(db).group_id) == ("revoked", None, None)
