"""Доступ к сайту клиента на WordPress в кабинете (решение 76): хранение, права, изоляция, отключение и повтор.

Сайт клиента поддельный (FakeWordPress из тестов адаптера), настоящих запросов нет."""
import base64
import threading
import uuid as uuidlib
from contextlib import ExitStack, contextmanager

import httpx
import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text
from test_publishing_wordpress import EDITOR_CAPS, FakeWordPress, resolve_public

from echo_api import backup_check, crypto
from echo_api import wp_credentials as wpc
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AppUser, AuditLog, Membership, Site, WpCredential
from echo_api.publishing.live import site_target
from echo_api.publishing.wordpress import WordPressAdapter

H = {"Origin": ORIGIN}
PASSWORD = "abcd EFGH 1234 ijkl MNOP 5678"  # формат пароля приложения WordPress: 24 буквы и цифры группами по 4
PLAIN = PASSWORD.replace(" ", "")
UUID = "6f1d2c3b-4a5e-4f60-8a7b-9c0d1e2f3a4b"
AUTHOR_CAPS = {"edit_posts": True, "publish_posts": True}


class FakeSite(FakeWordPress):
    """Поддельный WordPress с паролями приложений: introspect и удаление своего пароля."""

    def __init__(self):
        super().__init__()
        self.expect_auth = ("echo-ai", PLAIN)
        self.caps = dict(AUTHOR_CAPS)
        self.introspect = "ok"  # ok | not_app | no_route
        self.deleted = []
        self.fail_delete = False

    def __call__(self, request):
        path = request.url.path
        if "/application-passwords/" in path:
            self.requests.append(request)
            user, _, pw = base64.b64decode(request.headers.get("authorization", "Basic ")[6:]).decode().partition(":")
            if (user, pw) != self.expect_auth:
                return httpx.Response(401, json={"code": "incorrect_password"})
            if path.endswith("/introspect") and request.method == "GET":
                if self.introspect == "not_app":
                    return httpx.Response(404, json={"code": "rest_no_authenticated_app_password"})
                if self.introspect == "no_route":
                    return httpx.Response(404, json={"code": "rest_no_route"})
                return httpx.Response(200, json={"uuid": UUID, "name": "Echo AI", "last_ip": "1.2.3.4"})
            if request.method == "DELETE":
                if self.fail_delete:
                    return httpx.Response(500, json={"code": "x"})
                self.deleted.append(path.rsplit("/", 1)[1])
                return httpx.Response(200, json={"deleted": True})
        return super().__call__(request)

    def hosts(self):
        return [r.headers.get("host") for r in self.requests]


@pytest.fixture
def site(env):
    fake = FakeSite()

    def factory(creds):
        return WordPressAdapter(creds, marker_secret=b"S" * 32, transport=httpx.MockTransport(fake),
                                resolver=resolve_public)
    app.dependency_overrides[wpc.get_checker] = lambda: wpc.Checker(factory)
    yield fake
    app.dependency_overrides.pop(wpc.get_checker, None)


def owner_with_site(web, url="client.example"):
    sign_in(web)
    r = web.put("/api/site", json={"url": url, "engine": "wordpress"}, headers=H)
    assert r.status_code == 200, r.text


def connect(web, password=PASSWORD, username="echo-ai", path=""):
    return web.put("/api/connections/wordpress", json={"username": username, "app_password": password, "path": path},
                   headers=H)


def unlimit(db):
    db.execute(text("UPDATE wp_credential SET last_check_at = now() - interval '1 hour'"))
    db.commit()


def row(db):
    r = db.scalar(select(WpCredential))
    if r is not None:
        db.refresh(r)
    return r


# ---- сохранение ------------------------------------------------------------------------------------------------

def test_connect_stores_only_ciphertext_and_view_has_no_password(web, db, gw, site):
    owner_with_site(web)
    r = connect(web)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "connected" and body["site_url"] == "https://client.example"
    assert body["username"] == "echo-ai" and body["app_password_confirmed"] is True and body["can_reconcile"] is False
    assert PLAIN not in r.text and PASSWORD not in r.text
    stored = row(db)
    assert stored.app_password_enc and PLAIN.encode() not in stored.app_password_enc
    assert stored.app_password_uuid == UUID
    dump = db.execute(text("SELECT row_to_json(w)::text FROM wp_credential w")).scalar()
    assert PLAIN not in dump  # в базе нет открытого пароля ни в одной колонке
    assert wpc.load(db, stored.client_id)[0].app_password == PLAIN
    assert web.get("/api/connections/wordpress").json() == body
    logs = db.scalars(select(AuditLog).where(AuditLog.action == "wordpress.connect")).all()
    assert len(logs) == 1 and "echo-ai" not in str(logs[0].detail) and PLAIN not in str(logs[0].detail)


def test_password_goes_only_to_client_site_with_pinned_host(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    assert site.requests and all(r.url.host == "93.184.216.34" for r in site.requests)
    assert set(site.hosts()) == {"client.example"}


def test_main_password_format_is_refused_before_any_request(web, db, gw, site):
    owner_with_site(web)
    for bad in ("MyMainPassword!2026", "short", "abcd EFGH 1234 ijkl MNOP 567", "abcd-EFGH-1234-ijkl-MNOP-5678", ""):
        r = connect(web, password=bad)
        assert r.status_code == 422 and r.json() == {"error": "not_app_password_format"}, bad
    assert site.requests == []
    assert row(db) is None


@pytest.mark.parametrize("username", ["", " ", "a:b", "x" * 61, "line\nbreak"])
def test_bad_username_is_refused(web, db, gw, site, username):
    owner_with_site(web)
    r = connect(web, username=username)
    assert r.status_code == 422
    assert site.requests == []


def test_admin_rights_are_refused_and_nothing_saved(web, db, gw, site):
    owner_with_site(web)
    site.caps = dict(EDITOR_CAPS, manage_options=True, install_plugins=True)
    r = connect(web)
    assert r.status_code == 422 and r.json() == {"error": "excessive_rights"}
    assert row(db).status == "revoked" and row(db).app_password_enc is None


def test_contributor_without_publish_is_refused(web, db, gw, site):
    owner_with_site(web)
    site.caps = {"edit_posts": True}
    r = connect(web)
    assert r.status_code == 422 and r.json() == {"error": "insufficient_rights"}


def test_editor_gets_automatic_reconcile(web, db, gw, site):
    owner_with_site(web)
    site.caps = dict(EDITOR_CAPS)
    assert connect(web).json()["can_reconcile"] is True
    assert wpc.load(db, row(db).client_id)[1] is True


def test_not_app_password_reported_by_wordpress_is_refused(web, db, gw, site):
    owner_with_site(web)
    site.introspect = "not_app"
    r = connect(web)
    assert r.status_code == 422 and r.json() == {"error": "not_app_password"}
    assert row(db).app_password_enc is None


def test_old_wordpress_without_introspect_is_accepted_unconfirmed(web, db, gw, site):
    owner_with_site(web)
    site.introspect = "no_route"
    body = connect(web).json()
    assert body["status"] == "connected" and body["app_password_confirmed"] is False


@pytest.mark.parametrize("setup, code", [
    (lambda s: setattr(s, "expect_auth", ("echo-ai", "x" * 24)), "credentials"),
    (lambda s: setattr(s, "strip_auth", True), "not_logged_in"),
    (lambda s: setattr(s, "fail_get", 404), "rest_disabled"),
    (lambda s: setattr(s, "fail_get", "connect"), "network"),
])
def test_failed_check_saves_nothing(web, db, gw, site, setup, code):
    owner_with_site(web)
    setup(site)
    r = connect(web)
    assert r.status_code == 422 and r.json() == {"error": code}
    assert row(db).app_password_enc is None
    assert web.get("/api/connections/wordpress").json()["status"] == "not_connected"


def test_subdirectory_path_and_bad_paths(web, db, gw, site):
    owner_with_site(web)
    assert connect(web, path="/blog").json()["site_url"] == "https://client.example/blog"
    assert site.requests[0].url.path.startswith("/blog/wp-json/")
    unlimit(db)
    for bad in ("blog", "/../x", "/..", "/.", "/.hidden", "/a b", "/x?y=1", "//evil.example", "/a/b/c/d"):
        assert connect(web, path=bad).json() == {"error": "url"}, bad


def test_no_site_means_409(web, db, gw, site):
    sign_in(web)
    assert connect(web).status_code == 409 and connect(web).json() == {"error": "no_site"}
    assert site.requests == []


def test_rate_limit_one_call_per_interval(web, db, gw, site):
    owner_with_site(web)
    site.expect_auth = ("echo-ai", "y" * 24)
    assert connect(web).json() == {"error": "credentials"}
    r = connect(web)
    assert r.status_code == 429 and r.headers["Retry-After"] == str(wpc.CHECK_INTERVAL)
    assert web.post("/api/connections/wordpress/check", headers=H).status_code == 409  # нечего проверять
    n = len(site.requests)
    unlimit(db)
    connect(web)
    assert len(site.requests) > n


# ---- права в кабинете и изоляция ------------------------------------------------------------------------------

def test_member_reads_status_but_cannot_change(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    user = AppUser(yandex_uid="3003", yandex_login="olga", display_name="Ольга")
    db.add(user)
    db.flush()
    db.add(Membership(user_id=user.id, client_id=row(db).client_id, role="member"))
    db.commit()
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    member = TestClient(app, follow_redirects=False)
    sign_in(member)
    assert member.get("/api/connections/wordpress").json()["status"] == "connected"
    unlimit(db)
    assert connect(member).status_code == 403
    assert member.post("/api/connections/wordpress/check", headers=H).status_code == 403
    assert member.delete("/api/connections/wordpress", headers=H).status_code == 403
    assert row(db).status == "active"


def test_client_b_does_not_see_or_touch_client_a_access(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    gw.info = y.YandexUser("2002", "petr", "Петр")
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    assert other.get("/api/connections/wordpress").json()["status"] == "not_connected"
    assert other.delete("/api/connections/wordpress", headers=H).json() == {"error": "not_connected"}
    assert other.post("/api/connections/wordpress/check", headers=H).json() == {"error": "not_connected"}
    assert row(db).status == "active"


def test_ciphertext_moved_to_other_client_or_site_does_not_decrypt(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    a = row(db)
    other = uuidlib.uuid4()
    with pytest.raises(crypto.CryptoError):
        crypto.decrypt(a.app_password_enc, other, wpc.PROVIDER, wpc._aad_field(a.site_url, a.username))
    with pytest.raises(crypto.CryptoError):  # адрес подменили в базе: пароль на чужой сайт не уйдет
        evil = wpc._aad_field("https://evil.example", a.username)
        crypto.decrypt(a.app_password_enc, a.client_id, wpc.PROVIDER, evil)


def test_password_binding_does_not_mix_address_and_login(monkeypatch):
    """Логин с «|»: пара (адрес, логин) не читается парой с иной границей (аудит A3-07). Сохраненные раньше пароли
    читаются: привязка обычных адресов и логинов прежняя."""
    monkeypatch.setenv("TOKEN_ENC_KEY", crypto.generate_key())
    client, home = uuidlib.uuid4(), "https://client.example"
    saved = crypto.encrypt("pw", client, "wordpress", "app_password|https://client.example/blog|x|y")
    assert crypto.decrypt(saved, client, wpc.PROVIDER, wpc._aad_field(home + "/blog", "x|y")) == "pw"
    blob = wpc._encrypt(client, home, "x|y", "pw")
    for address, login in ((home + "|x", "y"), (home + "%7Cx", "y")):
        with pytest.raises(crypto.CryptoError):
            crypto.decrypt(blob, client, wpc.PROVIDER, wpc._aad_field(address, login))
    assert wpc._aad_field("a|b", "c") != wpc._aad_field("a%7Cb", "c")


def test_site_url_tampered_in_db_never_sends_password_elsewhere(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    db.execute(text("UPDATE wp_credential SET site_url = 'https://evil.example', last_check_at = NULL"))
    db.commit()
    n = len(site.requests)
    r = web.post("/api/connections/wordpress/check", headers=H)
    assert r.status_code == 409 and r.json() == {"error": "reconnect_needed"}
    assert len(site.requests) == n


def test_support_mode_cannot_change(web, db, gw, site):
    from echo_api import support
    assert "/api/connections/wordpress" in support.ALLOWED_GET  # чтение статуса без пароля разрешено, запись нет


# ---- проверка, отключение, повторное подключение ----------------------------------------------------------------

def test_recheck_marks_needs_action_and_recovers(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    unlimit(db)
    site.caps = dict(EDITOR_CAPS, manage_options=True)  # пользователя повысили до администратора
    body = web.post("/api/connections/wordpress/check", headers=H).json()
    assert body["status"] == "action_required" and body["reason"] == "excessive_rights"
    assert wpc.load(db, row(db).client_id) is None  # публикатор такой доступ не получит
    unlimit(db)
    site.caps = dict(AUTHOR_CAPS)
    body = web.post("/api/connections/wordpress/check", headers=H).json()
    assert body["status"] == "connected" and body["reason"] is None


def engine_now(db, value=None):
    if value is not None:
        db.execute(text("UPDATE site SET engine = :e"), {"e": value})
        db.commit()
    return db.scalar(select(Site.engine))


@pytest.mark.parametrize("before, after, ready", [("unknown", "wordpress", True), ("wordpress", "wordpress", True),
                                                  ("other", "other", False)])
def test_connecting_wordpress_settles_an_unknown_engine(web, db, gw, site, before, after, ready):
    """Доступ принят, значит, сайт на WordPress: без движка публикатор его не берет. Ответ человека не меняем."""
    owner_with_site(web)
    engine_now(db, before)
    assert connect(web).status_code == 200
    assert engine_now(db) == after
    assert site_target(db, row(db).client_id)["ready"] is ready
    detail = db.scalar(select(AuditLog.detail).where(AuditLog.action == "wordpress.connect"))
    assert detail.get("engine_set") is (True if before == "unknown" else None)


def test_refused_access_does_not_settle_the_engine(web, db, gw, site):
    owner_with_site(web)
    engine_now(db, "unknown")
    site.caps = dict(EDITOR_CAPS, manage_options=True)
    assert connect(web).status_code == 422
    assert engine_now(db) == "unknown"


def test_recheck_settles_the_engine_of_an_older_access(web, db, gw, site):
    """Доступ сохранили до этого правила: «Проверить» доводит дело до конца, отказ сайта ничего не доказывает."""
    owner_with_site(web)
    connect(web)
    engine_now(db, "unknown")
    unlimit(db)
    site.caps = dict(EDITOR_CAPS, manage_options=True)
    web.post("/api/connections/wordpress/check", headers=H)
    assert engine_now(db) == "unknown"
    unlimit(db)
    site.caps = dict(AUTHOR_CAPS)
    assert web.post("/api/connections/wordpress/check", headers=H).json()["status"] == "connected"
    assert engine_now(db) == "wordpress" and site_target(db, row(db).client_id)["ready"]


@pytest.mark.parametrize("why", ["replaced", "other_site"])
def test_late_check_does_not_settle_the_engine(web, db, gw, site, why):
    """Итог проверки относится к прежнему паролю или к другому сайту: о движке нынешнего он ничего не говорит."""
    owner_with_site(web)
    connect(web)
    engine_now(db, "unknown")
    read = row(db)
    used = b"earlier password" if why == "replaced" else read.app_password_enc
    if why == "other_site":  # запись мимо put_site
        db.execute(text("UPDATE site SET url = 'https://drugoi.example'"))
        db.commit()
    wpc.record_check(db, read, used, wpc.CheckResult(None), None, wpc.begin_attempt(db, read.client_id))
    assert engine_now(db) == "unknown"


def test_engine_named_during_the_check_is_kept(web, db, gw, site, monkeypatch):
    """Человек назвал движок, пока сайт отвечал на проверку: сайт к этому времени уже прочитан, решает свежая строка."""
    owner_with_site(web)
    connect(web)
    engine_now(db, "unknown")
    unlimit(db)
    real = wpc.Checker.check

    def named(self, client_id, creds):
        result = real(self, client_id, creds)
        assert web.put("/api/site", json={"url": "client.example", "engine": "tilda"}, headers=H).status_code == 200
        return result
    monkeypatch.setattr(wpc.Checker, "check", named)
    body = web.post("/api/publish-connection/check", headers=H).json()  # этот путь читает сайт до проверки
    assert (body["check"]["ran"], body["check"]["error"]) == (True, None)
    assert engine_now(db) == "tilda"


def test_unknown_engine_does_not_replace_a_proven_one(web, db, gw, site):
    """«Не знаю» при работающем доступе не останавливает публикацию, другой движок человек выбрать может. Без доступа
    или для другого сайта «Не знаю» остается ответом."""
    save = lambda engine, url="client.example": web.put(  # noqa: E731
        "/api/site", json={"url": url, "engine": engine}, headers=H).json()["engine"]
    owner_with_site(web)
    assert save("unknown") == "unknown"
    connect(web)
    assert save("unknown") == "wordpress"
    db.execute(text("UPDATE wp_credential SET status = 'needs_action'"))
    db.commit()
    assert save("unknown") == "unknown"
    db.execute(text("UPDATE wp_credential SET status = 'active'"))
    db.commit()
    assert save("tilda") == "tilda"
    assert save("unknown", "drugoi.example") == "unknown"


def test_recheck_network_failure_keeps_status(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    unlimit(db)
    site.fail_get = "connect"
    body = web.post("/api/connections/wordpress/check", headers=H).json()
    assert body["status"] == "connected"


def test_disconnect_erases_here_and_revokes_on_site(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    r = web.delete("/api/connections/wordpress", headers=H)
    assert r.status_code == 200 and r.json() == {"remote_revoked": True}
    assert site.deleted == [UUID]
    stored = row(db)
    assert (stored.status, stored.reason, stored.app_password_enc, stored.username, stored.site_url) == \
        ("revoked", "client", None, None, None)
    view = web.get("/api/connections/wordpress").json()
    assert view["status"] == "revoked" and view["reason"] == "client" and view["username"] is None
    assert wpc.load(db, stored.client_id) is None
    assert web.delete("/api/connections/wordpress", headers=H).status_code == 409


def test_disconnect_of_replaced_access_touches_nothing(web, db, gw, site):
    """Вопрос «Отключить?» открыт до замены доступа (Issue #1206, раунд 14): сайт не спрашиваем."""
    owner_with_site(web)
    shown = connect(web).json()["version"]
    unlimit(db)
    fresh = connect(web).json()["version"]
    assert fresh != shown
    n = len(site.requests)
    r = web.delete("/api/connections/wordpress", params={"expected": shown}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "connection_changed"})
    assert len(site.requests) == n and site.deleted == [] and row(db).app_password_enc is not None
    r = web.delete("/api/connections/wordpress", params={"expected": fresh}, headers=H)
    assert r.json() == {"remote_revoked": True}
    r = web.delete("/api/connections/wordpress", params={"expected": fresh}, headers=H)
    assert r.json() == {"error": "not_connected"}  # повтор


def test_disconnect_erases_even_if_site_refuses(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    site.fail_delete = True
    assert web.delete("/api/connections/wordpress", headers=H).json() == {"remote_revoked": False}
    assert row(db).app_password_enc is None


def test_disconnect_without_confirmed_uuid_does_not_call_site(web, db, gw, site):
    owner_with_site(web)
    site.introspect = "no_route"
    connect(web)
    n = len(site.requests)
    assert web.delete("/api/connections/wordpress", headers=H).json() == {"remote_revoked": False}
    assert len(site.requests) == n


def test_reconnect_after_disconnect(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    web.delete("/api/connections/wordpress", headers=H)
    unlimit(db)
    body = connect(web).json()
    assert body["status"] == "connected" and body["reason"] is None
    assert wpc.load(db, row(db).client_id)[0].app_password == PLAIN


def test_replace_password_keeps_one_row(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    first = row(db).app_password_enc
    unlimit(db)
    new = "zyxw VUTS 9876 rqpo NMLK 5432"
    site.expect_auth = ("echo-ai", new.replace(" ", ""))
    assert connect(web, password=new).json()["status"] == "connected"
    assert db.scalar(select(text("count(*)")).select_from(WpCredential)) == 1
    assert row(db).app_password_enc != first


def test_site_change_erases_access(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    r = web.put("/api/site", json={"url": "other.example", "engine": "wordpress"}, headers=H)
    assert r.status_code == 200
    stored = row(db)
    assert stored.status == "revoked" and stored.reason == "site_changed" and stored.app_password_enc is None


def test_same_site_resave_keeps_access(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    web.put("/api/site", json={"url": "https://client.example", "engine": "wordpress"}, headers=H)
    assert row(db).status == "active"


def test_load_refuses_when_site_differs(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    db.execute(text("UPDATE site SET url = 'https://other.example'"))
    db.commit()
    assert wpc.load(db, row(db).client_id) is None


def test_db_constraint_forbids_password_in_revoked_row(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    with pytest.raises(Exception):
        db.execute(text("UPDATE wp_credential SET status = 'revoked'"))
        db.commit()
    db.rollback()


# ---- ключ: перешифровка и проверка копии --------------------------------------------------------------------------

def test_rewrap_and_backup_check(web, db, gw, site, monkeypatch):
    owner_with_site(web)
    connect(web)
    assert backup_check.check(db)["wordpress"] == (1, 0)
    db.rollback()
    monkeypatch.setenv("TOKEN_ENC_KEY_PREV", "A" * 43)
    monkeypatch.setenv("TOKEN_ENC_KEY", "B" * 43)
    assert wpc.rewrap_all(db) == (1, 0)
    monkeypatch.delenv("TOKEN_ENC_KEY_PREV")
    assert wpc.load(db, row(db).client_id)[0].app_password == PLAIN


def test_password_not_in_repr_or_exceptions():
    creds = wpc.WordPressCredentials("https://client.example", "echo-ai", PLAIN)
    assert PLAIN not in repr(creds)
    body = __import__("echo_api.wp_routes", fromlist=["AccessBody"]).AccessBody(username="u", app_password=PLAIN)
    assert PLAIN not in repr(body)


def test_site_model_is_unchanged_by_wordpress_access(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    assert db.scalar(select(Site.url)) == "https://client.example"


def test_adapter_revoke_refuses_bad_uuid_without_request(env):
    fake = FakeSite()
    ad = WordPressAdapter(wpc.WordPressCredentials("https://client.example", "echo-ai", PLAIN), marker_secret=b"S" * 32,
                          transport=httpx.MockTransport(fake), resolver=resolve_public)
    for bad in ("../../users/1", "", None, UUID.upper(), UUID + "/x"):
        assert ad.revoke_app_password(bad) is False
    assert fake.requests == []


def test_adapter_introspect_odd_answers_are_unknown(env):
    for answer in (httpx.Response(200, json={"uuid": "../x"}), httpx.Response(200, text="<html>"),
                   httpx.Response(500, json={"code": "rest_no_authenticated_app_password"}),
                   httpx.Response(404, json={"code": "rest_no_route"})):
        ad = WordPressAdapter(wpc.WordPressCredentials("https://client.example", "echo-ai", PLAIN),
                              marker_secret=b"S" * 32, transport=httpx.MockTransport(lambda r, a=answer: a),
                              resolver=resolve_public)
        assert ad.introspect() == ("unknown", None)


# ---- находки приемки «сломай» на 04e5d54 -------------------------------------------------------------------------

@pytest.mark.parametrize("step", [wpc.CABINET_DEADLINE - 5, wpc.CABINET_DEADLINE + 5])
def test_cabinet_check_has_one_total_deadline(env, step):
    """Сайт отвечает медленно: оба вызова проверки (права и подтверждение пароля) делят один срок CABINET_DEADLINE,
    второй вызов получает только остаток срока, а ответ после срока не принимается."""
    t = [0.0]
    fake = FakeSite()
    timeouts = []

    def slow(request):
        timeouts.append(request.extensions["timeout"]["read"])
        t[0] += step
        return fake(request)

    def factory(c):
        return WordPressAdapter(c, marker_secret=b"S" * 32, transport=httpx.MockTransport(slow),
                                resolver=resolve_public, clock=lambda: t[0])
    res = wpc.Checker(factory).check("client", wpc.WordPressCredentials("https://client.example", "echo-ai", PLAIN))
    assert timeouts[0] <= wpc.CABINET_DEADLINE
    if step > wpc.CABINET_DEADLINE:
        assert res.problem == "network" and len(timeouts) == 1  # ответ после срока: проверка не прошла
    else:
        assert len(timeouts) == 2 and timeouts[1] <= wpc.CABINET_DEADLINE - step  # только остаток срока


@contextmanager
def all_taken(places):
    """Все места заняты другими клиентами."""
    with ExitStack() as stack:
        for n in range(wpc.MAX_PARALLEL):
            stack.enter_context(places.take("другой %d" % n))
        yield


def test_parallel_checks_are_limited_busy_without_request(web, db, gw, site):
    owner_with_site(web)
    with all_taken(wpc.CHECKS):
        r = connect(web)
        assert r.status_code == 503 and r.json() == {"error": "busy"} and r.headers["Retry-After"]
        assert site.requests == []
    unlimit(db)
    assert connect(web).json()["status"] == "connected"


def test_disconnect_when_busy_still_erases(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    with all_taken(wpc.REVOKES):
        assert web.delete("/api/connections/wordpress", headers=H).json() == {"remote_revoked": False}
    assert row(db).app_password_enc is None and site.deleted == []


def test_disconnect_does_not_wait_for_checks_of_others(web, db, gw, site):
    """Все места проверок заняты чужими сайтами: пароль на сайте клиента все равно отозван (#340)."""
    owner_with_site(web)
    connect(web)
    with all_taken(wpc.CHECKS):
        assert web.delete("/api/connections/wordpress", headers=H).json() == {"remote_revoked": True}
    assert site.deleted == [UUID]


def test_slow_site_of_one_client_takes_one_check(env):
    """Сайт клиента А висит, он жмет «Проверить» и «Разрешить» без конца: занято одно место, клиент Б проверяется."""
    hang, inside = threading.Event(), threading.Event()
    fake = FakeSite()

    def slow(request):
        inside.set()
        assert hang.wait(20)
        return fake(request)

    def checker(answer):
        return wpc.Checker(lambda c: WordPressAdapter(c, marker_secret=b"S" * 32, transport=httpx.MockTransport(answer),
                                                      resolver=resolve_public))
    creds, results = wpc.WordPressCredentials("https://client.example", "echo-ai", PLAIN), []
    first = threading.Thread(target=lambda: results.append(checker(slow).check("А", creds)))
    first.start()
    try:
        assert inside.wait(20)
        for _ in range(wpc.MAX_PARALLEL + 1):
            with pytest.raises(wpc.Busy):
                checker(slow).check("А", creds)
            with pytest.raises(wpc.Busy):
                checker(slow).find_authorize("А", "https://client.example")
        for other in "БВГД":
            assert checker(fake).check(other, creds).problem is None
        assert checker(fake).revoke("А", creds, UUID) is True  # отключить свой сайт можно и посреди проверки
    finally:
        hang.set()
        first.join(20)
    assert results[0].problem is None and checker(fake).check("А", creds).problem is None  # место возвращено


def test_second_revoke_of_a_client_does_not_wait_for_the_first(env):
    """Первый отзыв завис: второй пароль того же клиента все равно отозван, третий места других не занимает."""
    fake, creds = FakeSite(), wpc.WordPressCredentials("https://client.example", "echo-ai", PLAIN)
    checker = wpc.Checker(lambda c: WordPressAdapter(c, marker_secret=b"S" * 32, transport=httpx.MockTransport(fake),
                                                     resolver=resolve_public))
    with wpc.REVOKES.take("А"):
        assert checker.revoke("А", creds, UUID) is True
        with wpc.REVOKES.take("А"):
            assert checker.revoke("А", creds, UUID) is False and checker.revoke("Б", creds, UUID) is True


@pytest.mark.parametrize("call", ["check", "find_authorize", "discard", "revoke"])
def test_place_is_returned_after_a_failure(env, call):
    def broken(creds):
        raise RuntimeError("сбой")
    creds = wpc.WordPressCredentials("https://client.example", "echo-ai", PLAIN)
    args = {"find_authorize": ("https://client.example",), "revoke": (creds, UUID)}.get(call, (creds,))
    for _ in range(2):
        try:
            getattr(wpc.Checker(broken), call)("А", *args)
        except RuntimeError:
            pass
    assert not wpc.CHECKS._taken and not wpc.REVOKES._taken


def test_site_changed_during_check_is_not_saved(web, db, gw, site, monkeypatch):
    from echo_api.database import session_factory
    owner_with_site(web)
    real = wpc.Checker.check

    def racy(self, client_id, creds):
        result = real(self, client_id, creds)
        with session_factory()() as s:  # параллельный PUT /api/site зафиксировался во время проверки
            s.execute(text("UPDATE site SET url = 'https://other.example'"))
            s.commit()
        return result
    monkeypatch.setattr(wpc.Checker, "check", racy)
    r = connect(web)
    assert r.status_code == 409 and r.json() == {"error": "site_changed"}
    assert web.get("/api/connections/wordpress").json()["status"] == "not_connected"


@pytest.mark.parametrize("name", ["echo‮ia", "echo​", "echo\u0085", "echo x", "echo﻿"])
def test_invisible_characters_in_username_are_refused(web, db, gw, site, name):
    owner_with_site(web)
    assert connect(web, username=name).json() == {"error": "bad_input"}
    assert site.requests == []


def test_cyrillic_username_is_allowed(web, db, gw, site):
    owner_with_site(web)
    site.expect_auth = ("эхо-автор", PLAIN)
    assert connect(web, username="эхо-автор").json()["status"] == "connected"


def test_password_with_trailing_newline_is_refused(web, db, gw, site):
    owner_with_site(web)
    assert connect(web, password=PLAIN + "\n").json() == {"error": "not_app_password_format"}
    assert site.requests == []


def test_unfiltered_html_is_excessive(web, db, gw, site):
    """«Редактор» обычного WordPress может вставлять любой HTML и скрипты: такой пароль не принимаем (решение 76)."""
    owner_with_site(web)
    site.caps = dict(EDITOR_CAPS, unfiltered_html=True)
    assert connect(web).json() == {"error": "excessive_rights"}
