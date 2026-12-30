"""Профиль Threads клиента (threads_access.py, docs/THREADS.md): вход, продление, публикатор, отзыв, приложение Meta.
Поддельный graph.threads.net, сети нет."""
import json
import logging
import os
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from helpers import ORIGIN, project_cookie, sign_in
from notify_support import web_user
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session
from test_announce import BODY, DESC
from test_publisher import MERGE, FakeChannel, FakeClock, Platform, approve, pub, publisher, seal_baseline, sha

from echo_api import crypto, deletion_revoke, rewrap, threads_access, threads_app, token_health
from echo_api.backup_check import check as backup_check
from echo_api.main import app
from echo_api.models import (
    AuditLog,
    ChannelAutopost,
    Client,
    DeletionRequest,
    Membership,
    PlatformAuditLog,
    Site,
    ThreadsApp,
    ThreadsChannelAccess,
    now,
)
from echo_api.publishing import content as c
from echo_api.publishing import crosspost
from echo_api.publishing.live import LiveSource
from echo_api.threads_api import ThreadsApi, ThreadsError, get_threads_api

H = {"Origin": ORIGIN}
URL, APP_URL = "/api/connections/threads", "/api/admin/threads-app"
UID, APP_ID, APP_SECRET = "17841400000000001", "1234567890", "a1b2c3d4" * 4
TOKEN, SHORT, SECRET = "THQ-long-token-1", "THQ-short-token", b"s" * 32
POST_URL = "https://www.threads.com/@echo.ai/post/AbC"


class FakeMeta:
    """graph.threads.net: и для входа (send), и для публикатора (transport)."""

    def __init__(self):
        self.calls, self.token, self.uid, self.name = [], TOKEN, UID, "echo.ai"
        self.answers, self.hook, self.on_status, self.dead = {}, None, None, set()

    def send(self, method, path, body, headers):
        parts = urlsplit(path)
        fields = {k: v[0] for k, v in parse_qs(body if method == "POST" else parts.query).items()}
        name = parts.path.rsplit("/", 1)[-1]
        name = "code" if parts.path == "/oauth/access_token" else name
        self.calls.append((name, fields, headers.get("Authorization")))
        if self.hook is not None:
            hook, self.hook = self.hook, None
            hook()
        if name in self.answers:
            answer = self.answers[name]
            if isinstance(answer, Exception):
                raise answer
            return answer[0], json.dumps(answer[1]).encode()
        if name == "me" and headers.get("Authorization") in self.dead:
            return DEAD[0], json.dumps(DEAD[1]).encode()
        if name == "me":
            return 200, json.dumps({"id": self.uid, "username": self.name}).encode()
        if name == "code":
            return 200, json.dumps({"access_token": SHORT, "user_id": self.uid}).encode()
        return 200, json.dumps({"access_token": self.token, "expires_in": 5183944}).encode()

    def http(self, request):
        path, token = request.url.path, request.headers["authorization"]
        fields = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        name = ("publish" if path.endswith("/threads_publish") else "draft" if path.endswith("/threads") else
                "status" if request.url.params.get("fields") == "status" else "permalink")
        self.calls.append((name, fields, token))
        if name == "status" and self.on_status is not None:
            act, self.on_status = self.on_status, None
            act()
        if name in self.answers:
            return httpx.Response(self.answers[name][0], json=self.answers[name][1])
        return httpx.Response(200, json={"publish": {"id": "900"}, "draft": {"id": "500"},
                                         "status": {"status": "FINISHED"}, "permalink": {"permalink": POST_URL}}[name])

    def names(self):
        return [name for name, _, _ in self.calls]


DEAD = (400, {"error": {"code": 190, "message": TOKEN}})


@pytest.fixture
def meta():
    fake = FakeMeta()
    app.dependency_overrides[get_threads_api] = lambda: ThreadsApi(fake.send)
    yield fake
    app.dependency_overrides.pop(get_threads_api, None)


@pytest.fixture
def web(web, db, monkeypatch):
    monkeypatch.setattr(threads_access, "CHECK_INTERVAL", 0)
    monkeypatch.setattr(threads_access, "OPEN", True)
    db.add(ThreadsApp(id=1, app_id=APP_ID, updated_at=now(),
                      secret_enc=crypto.encrypt(APP_SECRET, "platform", "threads_app", "secret")))
    db.commit()
    return web


def sites(db):
    for cid in db.scalars(select(Client.id).where(Client.id.not_in(select(Site.client_id)))).all():
        db.add(Site(client_id=cid, url="https://kuhni.ru", engine="wordpress"))
    db.commit()


def enter(web, db):
    sign_in(web)
    sites(db)


def start(web, **over):
    return web.post(URL + "/start", headers=H,
                    json={"consent": True, "consent_version": threads_access.CONSENT_VERSION, **over})


def state_of(reply):
    return parse_qs(urlsplit(reply.json()["url"]).query)["state"][0]


def back(web, state, **query):
    r = web.get("/auth/threads/callback", params={"code": "code-1#_", "state": state, **query}, follow_redirects=False)
    at = urlsplit(r.headers["location"])
    assert r.status_code == 302 and at.scheme + "://" + at.netloc == ORIGIN
    assert (at.path, at.fragment) == ("/connect", "threads")
    return parse_qs(at.query)["threads"][0]


def connect(web):
    return back(web, state_of(start(web)))


OK = "ok"


def row(db):
    db.expire_all()
    return db.scalar(select(ThreadsChannelAccess).order_by(ThreadsChannelAccess.created_at))


def autopost(db):
    db.expire_all()
    return db.scalar(select(ChannelAutopost).where(ChannelAutopost.channel == "threads"))


# ---------- подключение ----------


def test_connect_saves_long_token_and_allows_announcements(web, db, meta, caplog):
    caplog.set_level(logging.DEBUG)
    enter(web, db)
    assert web.get(URL).json() == {"status": "none", "reason": None, "available": True, "ready": True,
                                   "consent_version": threads_access.CONSENT_VERSION}
    reply = start(web)
    url = urlsplit(reply.json()["url"])
    query = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert url.netloc == "threads.com" and query["client_id"] == APP_ID and APP_SECRET not in reply.text
    assert query["scope"] == "threads_basic,threads_content_publish"
    assert query["redirect_uri"].endswith("/auth/threads/callback")
    assert back(web, query["state"]) == OK
    code, exchange, me = meta.calls
    assert code[1]["code"] == "code-1" and code[1]["redirect_uri"] == query["redirect_uri"]
    assert exchange[1] == {"grant_type": "th_exchange_token", "client_secret": APP_SECRET, "access_token": SHORT}
    assert me == ("me", {"fields": "id,username"}, "Bearer " + TOKEN)
    body = web.get(URL).json()
    assert (body["status"], body["profile"], body["autopost"]) == ("active", "echo.ai", True)
    assert body["profile_url"] == "https://www.threads.com/@echo.ai"
    r = row(db)
    assert autopost(db).target == "threads:" + UID and 59 <= (r.expires_at - now()).days <= 60
    # токена и секрета нет ни в ответах, ни в журналах, в базе только шифртекст
    log = json.dumps([[a.action, a.detail] for a in db.scalars(select(AuditLog))], ensure_ascii=False)
    for secret in (TOKEN, SHORT, APP_SECRET):
        assert secret not in json.dumps(body) + caplog.text + log
        assert secret.encode() not in r.token_enc
    assert UID not in log and "threads.connect" in log


def test_link_works_once_and_only_in_the_same_session(web, db, gw, meta):
    enter(web, db)
    state = state_of(start(web))
    assert back(web, state[:-2] + "xx") == "oauth_failed"
    state = state_of(start(web))
    name = project_cookie(web.cookies, "echo_threads_nonce")
    nonce = web.cookies.get(name)
    other = web_user(gw, "4004", "kirill")
    other.cookies.set(name, nonce)
    assert back(other, state) == "oauth_failed"
    assert meta.calls == [] and row(db) is None
    assert back(web, state) == OK and web.cookies.get(name) is None
    seen = len(meta.calls)
    web.cookies.set(name, nonce)
    assert back(web, state) == "oauth_failed" and len(meta.calls) == seen


@pytest.mark.parametrize("query,code", [
    ({"error": "access_denied"}, "denied"), ({"error": "server_error"}, "oauth_failed"), ({"code": ""}, "oauth_failed"),
    ({"code": "x" * 2001}, "oauth_failed")])
def test_refusal_on_the_consent_screen(web, db, meta, query, code):
    enter(web, db)
    assert back(web, state_of(start(web)), **query) == code
    assert meta.calls == [] and row(db) is None


@pytest.mark.parametrize("step,answer,code", [
    ("code", (400, {"error_message": "bad"}), "refused"), ("code", (200, {}), "network"),
    ("code", OSError("нет сети"), "network"), ("access_token", (200, {"access_token": TOKEN}), "network"),
    ("access_token", (200, {"access_token": "a b" * 9, "expires_in": 9}), "network"),
    ("access_token", (200, {"access_token": TOKEN, "expires_in": True}), "network"),
    ("access_token", (503, {}), "network"), ("access_token", (429, {}), "network"), ("me", (200, []), "network"),
    ("me", (200, {"id": UID, "username": "<b>"}), "network"), ("me", (200, {"id": "x", "username": "a"}), "network"),
    ("me", DEAD, "refused")])
def test_failed_connection_keeps_previous_access(web, db, meta, step, answer, code):
    enter(web, db)
    assert connect(web) == OK
    before = row(db).token_enc
    meta.token, meta.answers = "THQ-long-token-2", {step: answer}
    assert connect(web) == code
    assert row(db).token_enc == before and row(db).status == "active" and autopost(db).enabled


def test_consent_app_and_openness_are_required(web, db, meta, monkeypatch):
    enter(web, db)
    assert start(web, consent=False).json() == {"error": "consent_required"}
    assert start(web, consent_version="старая").json() == {"error": "consent_outdated"}
    assert start(web, consent=1).status_code == 422 and start(web, extra=1).status_code == 422
    state = state_of(start(web))
    monkeypatch.setattr(threads_access, "OPEN", False)
    assert start(web).json() == {"error": "not_open"} and web.get(URL).json()["available"] is False
    assert back(web, state) == "not_open"
    db.execute(update(Client).values(internal=True))
    db.commit()
    state = state_of(start(web))
    db.delete(db.get(ThreadsApp, 1))
    db.commit()
    assert start(web).json() == {"error": "not_configured"} and web.get(URL).json()["ready"] is False
    assert back(web, state) == "not_configured" and meta.calls == []
    db.add(ThreadsApp(id=1, app_id=APP_ID, updated_at=now(), secret_enc=b"broken"))
    db.commit()
    assert start(web).json() == {"error": "storage"}


def test_no_site_hold_and_former_owner_get_nothing(web, db, meta):
    sign_in(web)
    assert connect(web) == "no_site" and meta.calls == []
    sites(db)

    def leave():
        db.execute(update(Membership).values(role="member"))
        db.commit()

    meta.hook = leave  # проект передали, пока отвечал Threads
    assert connect(web) == "owner_only" and row(db) is None and autopost(db) is None
    for call in (lambda: start(web), lambda: web.post(URL + "/check", headers=H), lambda: web.delete(URL, headers=H),
                 lambda: web.put(URL + "/autopost", json={"enabled": False}, headers=H)):
        assert call().status_code == 403
    db.execute(update(Membership).values(role="owner"))
    db.commit()
    state = state_of(start(web))
    db.execute(update(Client).values(status="closed"))
    db.commit()
    assert start(web).json() == {"error": "service_hold"} and back(web, state) == "service_hold"


def test_refusal_of_replaced_token_does_not_touch_new_access(web, db, meta):
    enter(web, db)
    connect(web)
    cid, old = row(db).client_id, row(db).token_enc
    connect(web)
    assert threads_access.mark_problem(db, cid, old, "token_invalid") is False and row(db).status == "active"
    assert crosspost._broken(db, cid, "threads") is False
    assert threads_access.mark_problem(db, cid, row(db).token_enc, "token_invalid") is True
    assert row(db).status == "needs_action" and crosspost._broken(db, cid, "threads") is True


def test_profile_belongs_to_one_client(web, db, gw, meta, monkeypatch):
    enter(web, db)
    connect(web)
    other = web_user(gw, "4004", "kirill")
    sites(db)
    assert connect(other) == "profile_taken" and web.get(URL).json()["status"] == "active"
    meta.answers = {"me": DEAD}
    web.post(URL + "/check", headers=H)
    meta.answers = {}
    holder, locked, lock = row(db).client_id, [], crosspost.lock_change
    monkeypatch.setattr(crosspost, "lock_change", lambda db, ids, user: locked.append(list(ids)) or lock(db, ids, user))
    assert connect(other) == OK
    assert holder in locked[0] and len(locked[0]) == 2  # прежний держатель меняется под своим замком
    assert web.get(URL).json()["reason"] == "profile_released"
    assert [a.enabled for a in db.scalars(select(ChannelAutopost).order_by(ChannelAutopost.since))] == [False, True]


@pytest.mark.parametrize("dead", [True, False])
def test_dead_access_of_another_client_does_not_hold_the_profile(web, db, gw, meta, dead):
    """Прежний держатель отозвал доступ, а суточной проверки еще не было: профиль свободен сразу."""
    enter(web, db)
    connect(web)
    holder = row(db).client_id
    other = web_user(gw, "4004", "kirill")
    sites(db)
    if dead:
        meta.dead.add("Bearer " + meta.token)
    meta.token = "THQ-of-the-new-owner"
    assert connect(other) == (OK if dead else "profile_taken")
    db.expire_all()
    old = threads_access.get(db, holder)
    assert (old.status, old.reason) == (("revoked", "profile_released") if dead else ("active", None))
    assert web.get(URL).json()["status"] == ("none" if dead else "active")


def test_connection_of_another_profile_does_not_ask_about_strangers(web, db, gw, meta):
    """Подключение своего профиля чужие доступы не проверяет и не трогает."""
    enter(web, db)
    connect(web)
    other = web_user(gw, "4004", "kirill")
    sites(db)
    meta.uid, meta.name = "17841400000000002", "other.name"
    assert connect(other) == OK
    assert (web.get(URL).json()["status"], other.get(URL).json()["profile"]) == ("active", "other.name")


@pytest.mark.parametrize("answer", ["network", "denied"])
def test_outage_does_not_take_the_profile_from_its_client(web, db, gw, meta, monkeypatch, answer):
    enter(web, db)
    connect(web)
    other = web_user(gw, "4004", "kirill")
    sites(db)
    real, asked, waiting = ThreadsApi.profile, [], []

    def profile(self, token):
        asked.append(token)
        if len(asked) == 2:  # первый вопрос о своем новом токене, второй о токене держателя
            with Session(bind=db.get_bind()) as own:
                waiting.append(own.scalar(text(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                    "AND state = 'idle in transaction' AND pid <> pg_backend_pid()")))
            raise ThreadsError(answer)
        return real(self, token)

    monkeypatch.setattr(ThreadsApi, "profile", profile)
    db.rollback()  # своя сессия теста в счет не идет
    assert connect(other) == "profile_taken" and len(asked) == 2
    assert waiting == [0]  # пока Threads отвечает, базу никто не держит
    assert web.get(URL).json()["status"] == "active"


# ---------- управление ----------


def test_check_switch_and_disconnect(web, db, meta):
    enter(web, db)
    for call in (web.delete(URL, headers=H), web.post(URL + "/check", headers=H),
                 web.put(URL + "/autopost", json={"enabled": True}, headers=H)):
        assert call.json() == {"error": "not_connected"}
    connect(web)
    meta.answers = {"me": (500, {})}
    r = web.post(URL + "/check", headers=H).json()
    assert (r["status"], r["problem"]) == ("active", "network")
    meta.answers = {"me": DEAD}
    r = web.post(URL + "/check", headers=H).json()
    assert (r["status"], r["reason"]) == ("needs_action", "token_invalid")
    meta.answers, meta.name = {}, "echo.new"
    r = web.post(URL + "/check", headers=H).json()
    assert (r["status"], r["reason"], r["profile"]) == ("active", None, "echo.new")
    assert web.put(URL + "/autopost", json={"enabled": False}, headers=H).json()["autopost"] is False
    assert web.put(URL + "/autopost", json={"enabled": True}, headers=H).json()["autopost"] is True
    shown = web.get(URL).json()["version"]
    connect(web)
    assert web.delete(URL, params={"expected": shown}, headers=H).json() == {"error": "connection_changed"}
    assert web.delete(URL, headers=H).json() == {"disconnected": True}
    r = row(db)
    assert (r.status, r.token_enc, r.user_id, r.username, r.expires_at) == ("revoked", None, None, None, None)
    assert autopost(db).enabled is False


def test_check_limit_and_missing_right_is_not_healed_by_check(web, db, meta, monkeypatch):
    enter(web, db)
    connect(web)
    assert threads_access.mark_problem(db, row(db).client_id, row(db).token_enc, "no_publish_right")
    assert web.post(URL + "/check", headers=H).json()["reason"] == "no_publish_right"
    monkeypatch.setattr(threads_access, "CHECK_INTERVAL", 600)
    r = web.post(URL + "/check", headers=H)
    assert (r.status_code, r.json()) == (429, {"error": "rate_limited"}) and r.headers["Retry-After"] == "600"


# ---------- суточное продление ----------


class Factory:
    """Фабрика сессий, отдающая сессию теста."""

    def __init__(self, db):
        self.db = db

    def __call__(self):
        return self

    def __enter__(self):
        return self.db

    def __exit__(self, *_a):
        self.db.rollback()


def daily(db, meta):
    return dict(threads_access.daily(Factory(db), ThreadsApi(meta.send)))


def test_token_is_refreshed_once_a_week(web, db, meta):
    enter(web, db)
    connect(web)
    version = web.get(URL).json()["version"]
    assert daily(db, meta) == {"ok": 1} and "refresh_access_token" not in meta.names()
    old = now() - timedelta(days=8)
    db.execute(update(ThreadsChannelAccess).values(refreshed_at=old, expires_at=old + timedelta(days=60)))
    db.commit()
    meta.token = "THQ-long-token-2"
    meta.answers = {"refresh_access_token": (500, {})}
    assert daily(db, meta) == {"refresh_failed": 1} and threads_access.load(row(db)).token == TOKEN
    meta.answers = {}
    assert daily(db, meta) == {"refreshed": 1}
    assert meta.calls[-1][1] == {"grant_type": "th_refresh_token", "access_token": TOKEN}
    r = row(db)
    assert threads_access.load(r).token == meta.token and (r.expires_at - now()).days >= 59
    assert web.get(URL).json()["version"] == version  # продление не новое подключение
    assert daily(db, meta) == {"ok": 1}


@pytest.mark.parametrize("answers,late,counts,status", [
    ({"me": DEAD}, False, {"needs_action": 1}, "needs_action"),
    ({"me": (503, {})}, False, {"unavailable": 1}, "active"),
    ({"refresh_access_token": DEAD}, True, {"needs_action": 1}, "needs_action")])
def test_daily_check_separates_dead_token_from_outage(web, db, meta, answers, late, counts, status):
    enter(web, db)
    connect(web)
    if late:
        db.execute(update(ThreadsChannelAccess).values(refreshed_at=now() - timedelta(days=8)))
        db.commit()
    meta.answers = answers
    assert daily(db, meta) == counts and row(db).status == status
    logged = db.scalars(select(AuditLog.action)).all()
    assert logged.count("threads.needs_action") == (status == "needs_action")


def test_token_of_another_profile_is_not_accepted_by_daily_check(web, db, meta):
    enter(web, db)
    connect(web)
    meta.uid, meta.name = "17841400000000009", "someone"
    assert daily(db, meta) == {"needs_action": 1}
    assert (row(db).status, row(db).username) == ("needs_action", "echo.ai")


def test_refresh_does_not_revive_disconnected_or_overwrite_new_access(web, db, meta):
    enter(web, db)
    connect(web)
    db.execute(update(ThreadsChannelAccess).values(refreshed_at=now() - timedelta(days=8)))
    db.commit()
    api = ThreadsApi(meta.send)
    current = row(db)

    def swap():
        db.execute(update(ThreadsChannelAccess).values(
            token_enc=crypto.encrypt("THQ-newer-token", current.client_id, "threads", "user:" + UID)))
        db.commit()

    meta.hook = swap
    assert threads_access._refresh(db, api, current) == "changed"
    assert threads_access.load(row(db)).token == "THQ-newer-token"
    meta.hook, meta.answers = lambda: threads_access.revoke(db, current.client_id, None), {"me": DEAD}
    threads_access.verify(db, api, row(db))
    assert (row(db).status, row(db).token_enc) == ("revoked", None)


def test_team_is_called_when_refresh_keeps_failing_near_the_end(web, db, meta, monkeypatch):
    enter(web, db)
    connect(web)
    said = []
    monkeypatch.setattr(token_health.alerts, "send", said.append)
    monkeypatch.setattr("echo_api.threads_api.ThreadsApi.__init__.__defaults__", (meta.send,))
    meta.answers = {"refresh_access_token": (400, {})}
    for left, bad in ((15, False), (13, True)):
        db.execute(update(ThreadsChannelAccess).values(refreshed_at=now() - timedelta(days=9),
                                                       expires_at=now() + timedelta(days=left)))
        db.commit()
        assert token_health._threads_health(lambda: Factory(db)) is bad
    assert len(said) == 1 and "echo.ai" not in said[0]


def test_held_client_is_skipped_and_job_reports_failure(web, db, meta, monkeypatch, capsys):
    enter(web, db)
    connect(web)
    monkeypatch.setattr("echo_api.threads_api._http", meta.send)
    monkeypatch.setattr("echo_api.threads_api.ThreadsApi.__init__.__defaults__", (meta.send,))
    assert token_health._threads_health(lambda: Factory(db)) is False
    assert "итог Threads: ok=1" in capsys.readouterr().out
    db.execute(update(ThreadsChannelAccess).values(token_enc=b"broken", refreshed_at=None))
    db.commit()
    assert daily(db, meta) == {"needs_action": 1}
    db.execute(update(ThreadsChannelAccess).values(status="active", reason=None))
    db.execute(update(Client).values(status="closed"))
    db.commit()
    assert daily(db, meta) == {}


# ---------- публикатор ----------


@pytest.fixture
def ready(web, db, meta):
    """Профиль подключен, статья согласована. run: запуск публикатора с настоящим источником канала."""
    enter(web, db)
    cid = db.scalar(select(Client.id))
    seal_baseline(db, cid)
    assert connect(web) == OK
    clock, site = FakeClock(now() + timedelta(seconds=1)), Platform()
    live = LiveSource(SECRET, threads_transport=httpx.MockTransport(meta.http))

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


def drafts(meta):
    return [f for name, f, _ in meta.calls if name == "draft"]


def test_published_article_goes_to_profile_once(web, db, meta, ready):
    cid, article, run = ready
    aid = article()
    run()
    (post,) = drafts(meta)
    assert post["text"].startswith("Как выбрать кухню") and len(post["text"]) <= 500 and "http" not in post["text"]
    assert post["link_attachment"].startswith("https://kuhni.ru/kak-vybrat/?utm_source=threads")
    assert meta.names().count("publish") == 1 and ("publish", {"creation_id": "500"}, "Bearer " + TOKEN) in meta.calls
    p = pub(db, aid, "threads")
    assert (p.status, p.mode, p.target, p.url) == ("published", "auto", "threads:" + UID, POST_URL)


def test_switched_off_profile_gets_nothing(web, db, meta, ready):
    cid, article, run = ready
    web.put(URL + "/autopost", json={"enabled": False}, headers=H)
    aid = article()
    run()
    assert drafts(meta) == [] and pub(db, aid, "threads") is None


@pytest.mark.parametrize("path", ["off", "delete", "other", "pause", "stop"])
def test_switched_off_while_draft_is_processed(web, db, meta, ready, path):
    """Заготовку ждем до минуты: выключенный за это время профиль пост не получает."""
    cid, article, run = ready
    aid = article()

    def act():
        if path == "off":
            assert web.put(URL + "/autopost", json={"enabled": False}, headers=H).status_code == 200
        elif path == "delete":
            assert web.delete(URL, headers=H).status_code == 200
        elif path == "other":  # подключили другой профиль: заготовка сделана для прежнего
            meta.uid, meta.name = "17841400000000002", "echo.new"
            assert connect(web) == OK
        else:
            db.execute(update(Client).values(**({"publishing_paused_at": now()} if path == "pause" else
                                                {"status": "closed"})))
            db.commit()

    meta.on_status = act
    run()
    assert len(drafts(meta)) == 1 and "publish" not in meta.names()
    left = pub(db, aid, "threads")
    if path == "other":  # общее правило каналов: начатая отправка в прежний адрес сама в новый не уходит
        assert left.status == "failed" and left.last_reason.startswith("target_changed"), left.last_reason
    else:
        assert left is None or left.status == "pending"


@pytest.mark.parametrize("code,reason", [(190, "token_invalid"), (10, "no_publish_right")])
def test_access_refusal_waits_for_owner_and_no_announcement_is_lost(web, db, meta, ready, code, reason):
    cid, article, run = ready
    meta.answers = {"draft": (400, {"error": {"code": code}})}
    aid = article()
    run()
    assert len(drafts(meta)) == 1 and pub(db, aid, "threads").status == "pending"
    assert (row(db).status, row(db).reason) == ("needs_action", reason)
    meta.answers = {}
    assert connect(web) == OK
    run(hours=13)
    assert len(drafts(meta)) == 2 and pub(db, aid, "threads").status == "published"


def test_unreadable_token_does_not_stop_site(web, db, meta, ready):
    cid, article, run = ready
    db.execute(update(ThreadsChannelAccess).values(token_enc=crypto.encrypt(TOKEN, cid, "threads", "user:1")))
    db.commit()
    aid = article()
    run()
    assert drafts(meta) == [] and pub(db, aid, "site").status == "published" and row(db).status == "needs_action"


# ---------- удаление данных, копии, смена ключа ----------


def test_deletion_backup_check_and_rewrap(web, db, meta, monkeypatch):
    enter(web, db)
    connect(web)
    cid = row(db).client_id
    assert (backup_check(db)["threads"], backup_check(db)["threads_app"]) == ((1, 0), (1, 0))
    db.rollback()
    monkeypatch.setenv("TOKEN_ENC_KEY_PREV", os.environ["TOKEN_ENC_KEY"])
    monkeypatch.setenv("TOKEN_ENC_KEY", crypto.generate_key())
    assert rewrap.main() == 0
    monkeypatch.delenv("TOKEN_ENC_KEY_PREV")
    loaded = threads_access.load(row(db))
    assert loaded.token == TOKEN and TOKEN not in repr(loaded)
    saved = threads_app.load(db)
    assert saved.secret == APP_SECRET and APP_SECRET not in repr(saved)
    assert "threads" in deletion_revoke.live_access(db, cid)
    req = DeletionRequest(client_id=cid, client_ref=str(cid), status="approved")
    db.add(req)
    db.commit()
    assert deletion_revoke.revoke_all(db, req.id)["threads"] == "erased_client_must_revoke"
    assert row(db).token_enc is None and "threads" not in deletion_revoke.live_access(db, cid)


# ---------- приложение Meta в админке ----------


@pytest.fixture
def admin(web, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    assert web.delete(APP_URL, headers=H).status_code == 200
    return web


def test_app_secret_is_saved_encrypted_and_never_shown(admin, db):
    def put(app_id=APP_ID, secret=APP_SECRET):
        return admin.put(APP_URL, json={"app_id": app_id, "secret": secret}, headers=H)

    empty = admin.get(APP_URL).json()
    assert empty["configured"] is False and empty["redirect_uri"].endswith("/auth/threads/callback")
    for bad in (put("не номер"), put(secret="короткий"), put(APP_ID, "a b" * 10)):
        assert (bad.status_code, bad.json()) == (400, {"error": "app_format"})
    reply = put(" %s " % APP_ID, APP_SECRET + "\n")
    assert reply.status_code == 200 and reply.json()["app_id"] == APP_ID
    db.expire_all()
    assert APP_SECRET.encode() not in db.get(ThreadsApp, 1).secret_enc and threads_app.load(db).secret == APP_SECRET
    assert APP_SECRET not in reply.text + admin.get(APP_URL).text
    assert APP_SECRET not in json.dumps([[a.action, a.detail] for a in db.scalars(select(PlatformAuditLog))])
    assert put(secret="b" * 32).status_code == 200
    db.expire_all()
    assert threads_app.load(db).secret == "b" * 32
    assert admin.delete(APP_URL, headers=H).json()["configured"] is False
    db.expire_all()
    assert db.get(ThreadsApp, 1) is None


# ---------- запрос к площадке ----------


@pytest.mark.parametrize("answer,code", [
    ((200, b"x" * 70000), "network"), ((200, b"["), "network"), ((400, b"{}"), "denied"),
    ((200, b'{"error": {"code": 190}}'), "dead"), ((400, b'{"error": {"code": "190"}}'), "denied")])
def test_answers_of_the_platform(answer, code):
    with pytest.raises(ThreadsError) as e:
        ThreadsApi(lambda *_a: answer).refresh(TOKEN)
    assert e.value.code == code and TOKEN not in str(e.value) and e.value.__cause__ is None


def test_two_projects_in_two_tabs_both_connect(web, db, meta):
    """Issue #478: вторая вкладка перезаписывала cookie первой, и первое подключение падало с `oauth_failed`."""
    enter(web, db)
    first = web.get("/api/me").json()["client"]["id"]
    second = web.post("/api/projects", json={"name": "Лида", "site_url": "lida.example"}, headers=H).json()["id"]
    sites(db)
    states = {}
    for pid in (first, second):
        states[pid] = state_of(web.post(URL + "/start", headers={**H, "X-Echo-Project": pid}, json={
            "consent": True, "consent_version": threads_access.CONSENT_VERSION}))
    for number, pid in enumerate((first, second)):
        meta.uid, meta.name = str(int(UID) + number), "echo.%d" % number
        assert back(web, states[pid]) == OK, pid
    assert {str(r.client_id) for r in db.scalars(select(ThreadsChannelAccess))} == {first, second}
    assert not [c.name for c in web.cookies.jar if "nonce" in c.name]
