"""Cookie сеанса с именем __Host- и переход с прежнего имени (session_cookie.py)."""
import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from echo_api import session_cookie as sc
from echo_api.main import app
from echo_api.models import UserSession, now
from tests.test_account_switch import H, box, count, email_login, me, other_key, yandex_login  # noqa: F401 - box фикстура

SECURE, PLAIN = SimpleNamespace(cookie_secure=True), SimpleNamespace(cookie_secure=False)
OLD = "a" * sc.LEGACY_TOKEN_LEN
NEW = "b" * 48


@pytest.fixture(autouse=True)
def transition(monkeypatch):
    """Переход с прежнего имени еще идет: после LEGACY_UNTIL (15.02.2027) тесты перехода иначе упали бы сами."""
    monkeypatch.setattr(sc, "_now", lambda: sc.LEGACY_UNTIL - timedelta(days=1))


@pytest.fixture
def https(web, monkeypatch):
    """Кабинет как на сервере: cookie с Secure и __Host-."""
    monkeypatch.setenv("ECHO_COOKIE_SECURE", "1")
    return browser()


def browser():
    return TestClient(app, follow_redirects=False, base_url="https://testserver")


def bare(cookie, path="/api/me", method="GET", **kw):
    """Запрос ровно с такой строкой cookie, без памяти браузера."""
    return browser().request(method, path, headers={**H, "cookie": cookie}, **kw)


def scope(*lines):
    return {"headers": [(b"cookie", x.encode("latin-1")) for x in lines]}


def set_cookies(r):
    return {x.split("=", 1)[0]: x for x in r.headers.get_list("set-cookie")}


def make_old(db, client):
    """Превратить сеанс браузера в выданный до перехода: короткий ключ под прежним именем."""
    raw = secrets.token_urlsafe(32)
    token = client.cookies.get(sc.HOST_NAME)
    db.execute(update(UserSession).where(UserSession.token_hash == hashlib.sha256(token.encode()).digest())
               .values(token_hash=hashlib.sha256(raw.encode()).digest()))
    db.commit()
    client.cookies.delete(sc.HOST_NAME)
    client.cookies.set(sc.LEGACY_NAME, raw, domain="testserver.local", path="/")
    return raw


def test_names_and_transition_rules(monkeypatch):
    assert sc.token(scope("a=1; __Host-echo_session=%s; b=2" % NEW), SECURE) == NEW
    assert sc.token(scope("echo_session=" + OLD), SECURE) == OLD
    assert sc.token(scope("a=1", "echo_session=" + OLD), SECURE) == OLD  # несколько заголовков Cookie
    assert sc.token(scope("echo_session=" + NEW), SECURE) is None  # сеанс выдан после перехода
    assert sc.token(scope("echo_session=" + OLD[:-1]), SECURE) is None  # таких ключей мы не выдавали
    assert sc.token(scope("echo_session=%s; __Host-echo_session=%s" % (OLD, NEW)), SECURE) == NEW
    assert sc.token(scope("echo_session=%s; __Host-echo_session=" % OLD), SECURE) == ""  # новое важнее
    assert sc.token(scope(), SECURE) is None and sc.token({}, SECURE) is None
    assert sc.token(scope("xecho_session=n; echo_session_x=n; echo_session; __host-echo_session=n"), SECURE) is None
    monkeypatch.setattr(sc, "_now", lambda: datetime(2027, 2, 15, tzinfo=UTC))
    assert sc.token(scope("echo_session=" + OLD), SECURE) is None
    assert sc.token(scope("__Host-echo_session=" + NEW), SECURE) == NEW


def test_two_cookies_with_one_name_are_refused():
    for name, value in ((sc.HOST_NAME, NEW), (sc.LEGACY_NAME, OLD)):
        assert sc.token(scope("%s=%s; %s=%s" % (name, value, name, value)), SECURE) is None
        assert sc.token(scope("%s=%s" % (name, value), "%s=x" % name), SECURE) is None
        assert sc.any_name(scope("%s=%s; %s=x" % (name, value, name))) is None
    assert sc.token(scope("echo_session=a; echo_session=b"), PLAIN) is None


def test_limiter_knows_both_names():
    for name in (sc.HOST_NAME, sc.LEGACY_NAME):
        assert sc.any_name(scope("%s=%s" % (name, NEW))) == NEW
    assert sc.any_name(scope("%s=%s; %s=%s" % (sc.LEGACY_NAME, OLD, sc.HOST_NAME, NEW))) == NEW
    assert sc.any_name(scope("a=1")) is None


@pytest.mark.parametrize("space", ["\x0b", "\x0c", "\x1c", "\x1f", "\x85", "\xa0"])
def test_unicode_space_does_not_make_the_name(space):
    assert sc.token(scope(space + "__Host-echo_session=" + NEW), SECURE) is None
    assert sc.token(scope("__Host-echo_session" + space + "=" + NEW), SECURE) is None


def test_plain_http_keeps_old_name():
    assert sc.token(scope("echo_session=" + NEW), PLAIN) == NEW
    assert sc.token(scope("__Host-echo_session=" + NEW), PLAIN) is None
    assert not sc.outdated(scope("echo_session=" + NEW), PLAIN)
    assert sc.values({"headers": [(b"x-note", b"echo_session=n"), (b"cookie", b"echo_session")]}, "echo_session") == []


@pytest.mark.parametrize("path", ["/auth/logout", "/auth/logout-browser"])
def test_login_sets_host_cookie_and_logout_drops_it(https, gw, db, path):
    yandex_login(https, gw, "1001", "ivan", "Иван")
    raw = https.cookies.get(sc.HOST_NAME)
    assert len(raw) == 48 and https.cookies.get(sc.LEGACY_NAME) is None
    r = me(https)
    assert r.status_code == 200 and "set-cookie" not in r.headers  # новое имя не перевыдается каждым ответом
    r = https.post(path, headers=H)
    assert r.is_success and count(db, UserSession) == 0
    gone = set_cookies(r)
    for name in (sc.HOST_NAME, sc.LEGACY_NAME):
        parts = {p.strip().lower() for p in gone[name].split(";")}
        assert {"max-age=0", "path=/", "secure"} <= parts and not any(p.startswith("domain") for p in parts)


def test_every_login_sets_only_host_cookie(https, gw, box):  # noqa: F811
    r = yandex_login(https, gw, "1001", "ivan", "Иван")
    line = set_cookies(r)[sc.HOST_NAME].lower()
    assert "path=/;" in line + ";" and "secure" in line and "httponly" in line and "domain" not in line
    assert sc.LEGACY_NAME not in set_cookies(r)
    r = email_login(browser(), box, "client@mail.ru")
    assert sc.HOST_NAME in set_cookies(r) and sc.LEGACY_NAME not in set_cookies(r)


def test_signed_in_before_release_stay_and_get_new_name(https, gw, db):
    yandex_login(https, gw, "1001", "ivan", "Иван")
    raw = make_old(db, https)
    r = me(https)
    assert r.status_code == 200 and r.json()["user"]["yandex_login"] == "ivan"
    assert set_cookies(r)[sc.HOST_NAME].startswith("%s=%s;" % (sc.HOST_NAME, raw))
    assert sc.LEGACY_NAME not in set_cookies(r)  # прежняя остается: откат выката не выбросит людей
    assert "set-cookie" not in me(https).headers and count(db, UserSession) == 1
    max_age = int(set_cookies(r)[sc.HOST_NAME].split("Max-Age=", 1)[1].split(";", 1)[0])
    assert 0 < max_age <= 30 * 86400
    https.post("/auth/logout", headers=H)
    assert me(https).status_code == 401 and count(db, UserSession) == 0


@pytest.mark.parametrize("path", ["/api/me", "/api/account/login-methods", "/api/admin/ai-keys", "/api/account/totp"])
def test_every_entrance_gives_new_name_and_term(https, gw, db, monkeypatch, path):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    yandex_login(https, gw, "1001", "ivan", "Иван")
    r = https.get(path)
    assert r.status_code == 200 and "set-cookie" not in r.headers
    db.execute(update(UserSession).values(last_seen_at=now() - timedelta(hours=3)))
    db.commit()
    assert sc.HOST_NAME in set_cookies(https.get(path))  # продлен срок
    make_old(db, https)
    assert sc.HOST_NAME in set_cookies(https.get(path))  # прежнее имя
    assert "set-cookie" not in https.get(path).headers


def test_new_session_does_not_work_under_old_name(https, gw):
    yandex_login(https, gw, "1001", "ivan", "Иван")
    raw = https.cookies.get(sc.HOST_NAME)
    assert bare("%s=%s" % (sc.HOST_NAME, raw)).status_code == 200
    assert bare("%s=%s" % (sc.LEGACY_NAME, raw)).status_code == 401
    # вошедший со своим новым именем: прежнее имя рядом ни на что не влияет
    petr = browser()
    yandex_login(petr, gw, "3003", "petr", "Петр", "code-3")
    mine = "%s=%s" % (sc.HOST_NAME, petr.cookies.get(sc.HOST_NAME))
    for line in ("%s=%s; %s" % (sc.LEGACY_NAME, raw, mine), "%s; %s=%s" % (mine, sc.LEGACY_NAME, raw)):
        assert bare(line).json()["user"]["yandex_login"] == "petr"


def test_ended_session_does_not_fall_back_to_old_name(https, gw, db):
    yandex_login(https, gw, "1001", "ivan", "Иван")
    raw = make_old(db, https)
    assert bare("%s=%s" % (sc.LEGACY_NAME, raw)).status_code == 200
    assert bare("%s=%s; %s=%s" % (sc.LEGACY_NAME, raw, sc.HOST_NAME, NEW)).status_code == 401


def test_switch_works_for_old_and_new_sessions(https, gw, box, db):  # noqa: F811
    yandex_login(https, gw, "1001", "ivan", "Иван")
    make_old(db, https)
    email_login(https, box, "client@mail.ru")  # прежний сеанс под прежним именем уходит в список
    assert me(https).json()["user"]["email"] == "client@mail.ru"
    r = https.post("/auth/switch", json={"key": other_key(https)}, headers=H)
    assert r.status_code == 200 and sc.HOST_NAME in set_cookies(r) and sc.LEGACY_NAME not in set_cookies(r)
    assert me(https).json()["user"]["yandex_login"] == "ivan"
    assert https.post("/auth/switch", json={"key": other_key(https)}, headers=H).status_code == 200
    assert me(https).json()["user"]["email"] == "client@mail.ru"
    assert https.post("/auth/logout-browser", headers=H).json()["ended"] == 2
    assert me(https).status_code == 401 and count(db, UserSession) == 0


def test_yandex_login_needs_flow_cookie_of_this_host(https, gw, db):
    """Поток входа начинает и завершает один браузер: cookie потока без __Host- не принимается."""
    r = https.post("/auth/yandex/start", json={"consent": True, "offer": True}, headers=H)
    line = set_cookies(r)["__Host-echo_oauth_flow"].lower()
    assert "path=/;" in line + ";" and "secure" in line and "domain" not in line
    state = r.json()["url"].split("state=", 1)[1].split("&", 1)[0]
    flow, nonce = https.cookies.get("__Host-echo_oauth_flow"), https.cookies.get("echo_oauth_nonce")
    url = "/auth/yandex/callback?code=code-1&state=" + state
    rest = "echo_oauth_nonce=%s; echo_offer=1; " % nonce
    for name in ("echo_oauth_flow", "\xa0__Host-echo_oauth_flow"):
        r = browser().get(url, headers={"cookie": (rest + "%s=%s" % (name, flow)).encode("latin-1")})
        assert "auth_error=oauth_failed" in r.headers["location"] and sc.HOST_NAME not in set_cookies(r)
    assert not db.scalars(select(UserSession)).all()
    r = https.get(url)
    assert "auth_error" not in r.headers["location"]
    assert {sc.HOST_NAME, "__Host-echo_oauth_flow"} <= set(set_cookies(r))
    assert "secure" in set_cookies(r)["__Host-echo_oauth_flow"].lower()
