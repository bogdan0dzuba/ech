"""Настройка сайта под ключ в кабинете (Issue #1207): /api/site/setup, права Яндекса на запись и создание счетчика.

Яндекс, WordPress и сайт поддельные (test_site_setup.SiteWorld), настоящих запросов нет."""
import io
import uuid
import zipfile
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, begin, sign_in
from sqlalchemy import func, select, update
from test_site_setup import ALL, WRITE, SiteWorld, again, codes, ops
from test_webmaster import api_with

from echo_api import connections, google_site
from echo_api import site_setup as ss
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AppUser, AuditLog, Membership, SiteSetup, SiteSetupOp, now
from echo_api.yandex_api import METRIKA_CREATE, ApiError

H = {"Origin": ORIGIN}
START = {"version": ss.CONSENT_VERSION, "actions": ALL}


@pytest.fixture
def world(web, monkeypatch):
    fake = SiteWorld()
    app.dependency_overrides[ss.get_deps] = lambda: fake
    app.dependency_overrides[ss.get_runner] = lambda: ss.InlineRunner()
    monkeypatch.setenv("ECHO_METRIKA_WRITE", "on")
    return fake


def enter(web, db, scope=WRITE, engine="wordpress", token="tok-kuhni"):
    """Владелец вошел, указал сайт, Яндекс подключен. Возвращает client_id."""
    sign_in(web)
    cid = web.get("/api/me").json()["client"]["id"]
    assert web.put("/api/site", json={"url": "client.example", "engine": engine}, headers=H).status_code == 200
    uid = db.scalar(select(Membership.user_id).where(Membership.client_id == cid))
    connections.save_tokens(db, cid, uid, "ya-kuhni", y.Tokens(token, "ref", 9999999999, scope))
    return cid


def person(gw, uid, login):
    gw.info = y.YandexUser(uid, login, login.title())
    return TestClient(app, follow_redirects=False)


def test_requires_login_origin_and_owner(web, db, gw, world):
    anon = TestClient(app, follow_redirects=False)
    assert anon.get("/api/site/setup").status_code == 401
    assert anon.post("/api/site/setup", json=START, headers=H).status_code == 401
    cid = enter(web, db)
    assert web.post("/api/site/setup", json=START).status_code == 403  # без Origin
    guest = person(gw, "2002", "guest")
    sign_in(guest, "code-2")
    user = db.scalar(select(AppUser.id).where(AppUser.yandex_uid == "2002"))
    db.execute(update(Membership).where(Membership.user_id == user).values(client_id=cid, role="member"))
    db.commit()
    assert guest.get("/api/site/setup").json()["host"] == "client.example"
    for call in (lambda: guest.post("/api/site/setup", json=START, headers=H),
                 lambda: guest.post("/api/site/setup/check", headers=H),
                 lambda: guest.delete("/api/site/setup", headers=H),
                 lambda: guest.post("/api/site/setup/ops/%s/undo" % cid, headers=H)):
        assert call().status_code == 403
    assert db.scalar(select(func.count()).select_from(SiteSetup)) == 0 and world.created == 0


def test_consent_to_the_same_actions_is_not_asked_again(web, db, world):
    """Версию 2026-12-23.1 сменило только слово об отправке карты: кабинет видит согласие действующим."""
    enter(web, db)
    assert web.post("/api/site/setup", json=START, headers=H).status_code == 202
    for stored, same in (("2026-12-23.1", True), ("2026-01-01.1", False)):
        db.execute(update(SiteSetup).values(consent_version=stored))
        db.commit()
        v = web.get("/api/site/setup").json()
        assert (v["consent"]["version"] == v["offer"]["version"]) is same


def test_start_check_stop_and_undo_through_the_cabinet(web, db, world):
    sign_in(web)
    assert web.get("/api/site/setup").json() == {"site": None}
    assert web.post("/api/site/setup", json=START, headers=H).json() == {"error": "no_site"}
    cid = enter(web, db)
    v = web.get("/api/site/setup").json()
    assert (v["status"], v["consent"], v["yandex"], v["channel"]) == ("off", None, True, "wordpress")
    assert [a["code"] for a in v["offer"]["actions"]] == [
        "counter_create", "counter_reading", "counter_goals", "webmaster_add", "install_wordpress", "counter_new"]
    assert [a["code"] for a in v["offer"]["actions"] if a["separate"]] == ["counter_new"]
    r = web.post("/api/site/setup", json=START, headers=H)
    assert r.status_code == 202, r.text
    v = r.json()
    assert v["status"] == "active" and v["steps"]["counter"] is True and world.created == 1
    assert v["journal"] and all(row["by"] == "client" for row in v["journal"])
    r = web.post("/api/site/setup/check", headers=H)
    assert (r.status_code, r.json()) == (429, {"error": "rate_limited"}) and int(r.headers["Retry-After"]) > 0
    again(db, cid)
    db.execute(update(SiteSetup).values(checked_at=now() - timedelta(hours=1)))
    db.commit()
    assert web.post("/api/site/setup/check", headers=H).status_code == 202 and world.created == 1
    v = web.delete("/api/site/setup", headers=H).json()
    assert (v["status"], v["consent"], v["needs"]) == ("off", None, []) and v["journal"]
    assert web.post("/api/site/setup/check", headers=H).json() == {"error": "not_active"}
    created = next(o for o in v["journal"] if o["action"] == "counter_create")
    r = web.post("/api/site/setup/ops/%s/undo" % created["id"], headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "not_undoable"}) and created["can_undo"] is False
    actions = db.scalars(select(AuditLog.action).where(AuditLog.action.like("site_setup.%"))).all()
    assert sorted(actions) == ["site_setup.counter", "site_setup.start", "site_setup.stop"]


def test_word_about_a_closed_request_reaches_the_check(web, db, world, monkeypatch):
    enter(web, db)
    web.post("/api/site/setup", json=START, headers=H)
    told = []
    monkeypatch.setattr(ss, "check_now", lambda db, cid, closed=None: bool(told.append(closed)))
    for body, code in (({"closed": 7}, 200), (None, 200), ({"closed": 0}, 422), ({"closed": 7, "url": "x"}, 422)):
        assert web.post("/api/site/setup/check", json=body, headers=H).status_code == code
    assert told == [7, None]


def test_check_after_the_setup_is_finished_is_not_a_refusal(web, db, world):
    """Обход закончил настройку, пока кнопка была на экране: отвечаем «готово», а не «не запущена»."""
    enter(web, db)
    web.post("/api/site/setup", json=START, headers=H)
    old = now() - timedelta(hours=1)
    db.execute(update(SiteSetup).values(status="done", checked_at=old))
    db.commit()
    r = web.post("/api/site/setup/check", headers=H)
    assert (r.status_code, r.json()["status"]) == (200, "done")
    db.expire_all()
    assert db.scalar(select(SiteSetup.checked_at)) == old  # проход не запускали


@pytest.mark.parametrize("body, status, error", [
    ({"version": "2020-01-01.1", "actions": ALL}, 409, "consent_outdated"),
    ({"version": ss.CONSENT_VERSION, "actions": ["delete_site"]}, 422, "bad_action"),
    ({"version": ss.CONSENT_VERSION, "actions": ALL, "url": "https://evil.example"}, 422, None),
    ({"version": ss.CONSENT_VERSION, "actions": ALL * 9}, 422, None),
    ({"version": ss.CONSENT_VERSION}, 422, None),
])
def test_bad_start_body(web, db, world, body, status, error):
    enter(web, db)
    r = web.post("/api/site/setup", json=body, headers=H)
    assert r.status_code == status and (error is None or r.json() == {"error": error})
    assert db.scalar(select(func.count()).select_from(SiteSetup)) == 0 and world.created == 0


def test_two_clients_cannot_see_or_undo_each_other(web, db, gw, world):
    cid = enter(web, db)
    web.post("/api/site/setup", json=START, headers=H)
    mine = ops(db, cid)[0]
    other = person(gw, "2002", "olga")
    sign_in(other, "code-2")
    assert other.get("/api/site/setup").json() == {"site": None}
    other.put("/api/site", json={"url": "other.example", "engine": "wordpress"}, headers=H)
    v = other.get("/api/site/setup").json()
    assert (v["host"], v["journal"], v["values"]["counter_id"], v["consent"]) == ("other.example", [], None, None)
    for op_id in (mine.id, "нет такого", "0" * 40):
        r = other.post("/api/site/setup/ops/%s/undo" % op_id, headers=H)
        assert (r.status_code, r.json()) == (404, {"error": "not_found"})
    other.delete("/api/site/setup", headers=H)
    assert web.get("/api/site/setup").json()["status"] == "active"


def test_support_mode_reads_but_cannot_act(web, db, gw, world, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    petr = person(gw, "4004", "petr")
    cid = enter(petr, db)
    petr.post("/api/site/setup", json=START, headers=H)
    admin = person(gw, "1001", "ivan")
    sign_in(admin, "code-9")
    assert admin.post("/api/support/start", json={"client_id": cid, "reason": "Проверка"}, headers=H).status_code == 200
    assert petr.get("/api/site/setup").json()["values"]["verification_code"]
    kept = ss.setup_of(db, uuid.UUID(cid)).needs
    db.execute(update(SiteSetup).values(needs=[{"code": "check_account", "account": "petr"}]))
    db.commit()
    assert petr.get("/api/site/setup").json()["needs"][0]["account"] == "petr"
    assert admin.get("/api/site/setup").json()["needs"] == [{"code": "check_account"}]
    db.execute(update(SiteSetup).values(needs=kept))
    db.commit()
    waits = {"need": "install_code", "tag": "<meta g1>", "channel": "tilda"}
    monkeypatch.setattr(google_site, "view", lambda *a: waits)
    assert petr.get("/api/site/setup").json()["values"]["google_tag"] == "<meta g1>"
    v = admin.get("/api/site/setup").json()
    assert v["values"]["verification_code"] is None and v["values"]["verification_tag"] is None
    assert v["values"].pop("google_tag") is None
    assert v["status"] == "active" and "google" not in str(v).lower().replace("google_verification", "")
    created = world.created
    for r in (admin.post("/api/site/setup", json=START, headers=H), admin.delete("/api/site/setup", headers=H),
              admin.post("/api/site/setup/check", headers=H),
              admin.post("/api/site/setup/ops/%s/undo" % v["journal"][0]["id"], headers=H)):
        assert (r.status_code, r.json()) == (403, {"error": "support_read_only"})
    assert world.created == created and petr.get("/api/site/setup").json()["status"] == "active"


def test_saving_site_and_connecting_wake_the_setup(web, db, world):
    """Человек выбрал счетчик или вернул доступ: проход назначается сразу. Другой адрес сайта снимает согласие."""
    cid = enter(web, db)
    web.post("/api/site/setup", json=START, headers=H)

    def later():
        db.execute(update(SiteSetup).values(next_at=now() + timedelta(days=2)))
        db.commit()

    def soon():
        db.expire_all()
        return ss.setup_of(db, cid).next_at <= now() + timedelta(seconds=5)
    later()
    uid = db.scalar(select(Membership.user_id).where(Membership.client_id == cid))
    connections.save_tokens(db, cid, uid, "ya-kuhni", y.Tokens("tok-kuhni", "ref", 9999999999, WRITE))
    assert soon()
    later()
    same = {"url": "client.example", "engine": "wordpress", "metrika_counter_id": None}
    r = web.put("/api/site", json=same, headers=H)
    assert r.status_code == 200, r.text
    assert web.put("/api/site", json={"url": "new.example", "engine": "wordpress"}, headers=H).status_code == 200
    v = web.get("/api/site/setup").json()
    assert (v["host"], v["status"], v["consent"]) == ("new.example", "off", None)
    assert v["journal"] and not any(row["can_undo"] for row in v["journal"])


@pytest.mark.parametrize("url", ["https://a..b/", "https://.example/", "https://%s.example/" % ("a" * 70), "https://"])
def test_broken_host_is_refused_without_a_crash(web, db, world, url):
    """Замечание к PR 1215: имя с пустой меткой давало UnicodeEncodeError при переводе в punycode."""
    sign_in(web)
    assert web.put("/api/site", json={"url": url, "engine": "other"}, headers=H).status_code in (400, 422)
    api, rec, _ = api_with()
    try:
        ss.host_of(url)
    except UnicodeError:
        pytest.fail("имя сайта не разобрано")
    if not ss.host_of(url):
        with pytest.raises(ApiError, match="bad_url"):
            api.metrika_create_counter("T", url, "Имя")
        assert rec.calls == []


def test_plugin_archive_is_open_and_the_same_for_everyone(web, db, world):
    enter(web, db)
    web.post("/api/site/setup", json=START, headers=H)
    r = TestClient(app).get("/api/public/echo-ai-connect.zip")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip" and r.content == ss.plugin_zip()
    files = [*(f"dzen-{n}.png" for n in range(1, 13)), "dzen.php", "echo-ai-connect.php", "readme.txt", "retire.php",
             "uninstall.php"]
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert sorted(z.namelist()) == sorted("echo-ai-connect/" + n for n in files)
        text = "".join(z.read(n).decode() for n in z.namelist() if not n.endswith(".png"))
    assert "client.example" not in text and str(world.counters[0]["id"]) not in text


def test_google_is_never_touched_by_the_setup(web, db, world, monkeypatch):
    """Решения 802 и 1044: счетчик Google не создаем и не ставим, в том числе по согласию на все действия."""
    from echo_api import google_oauth as g
    monkeypatch.setattr(g, "refresh", lambda *a, **k: pytest.fail("настройка обратилась к Google"), raising=False)
    cid = enter(web, db)
    everything = {"version": ss.CONSENT_VERSION, "actions": list(ss.CONSENT)}
    assert web.post("/api/site/setup", json=everything, headers=H).status_code == 202
    assert not any("google" in c or "ga4" in c for c in [*ss.CONSENT, *codes(db, cid)])
    allowed = {"counter_create", "webmaster_add", "install_wordpress"}
    assert {o.action for o in db.scalars(select(SiteSetupOp)).all()} <= allowed


# ---------- вызов создания счетчика ----------

def test_create_counter_request_format():
    api, rec, _ = api_with((200, {"counter": {"id": 12345678}}))
    assert api.metrika_create_counter("T", "https://www.example.ru", "Ку\x00хни " + "я" * 300) == 12345678
    method, url, headers, body = rec.calls[0]
    assert (method, url, headers) == ("POST", METRIKA_CREATE, {"Authorization": "OAuth T"})
    counter = body["counter"]
    assert counter["code_options"] == {"async": 1, "visor": 0, "clickmap": 1}  # Вебвизор выключен
    assert counter["site2"] == {"site": ss.host_of("https://www.example.ru")}
    assert "\x00" not in counter["name"] and len(counter["name"]) <= 100 and len(rec.calls) == 1


@pytest.mark.parametrize("reply, code", [
    ((401, {}), "token_rejected"), ((403, {}), "forbidden"), ((400, {}), "rejected"), ((422, {}), "rejected"),
    ((200, {}), "bad_response"), ((200, {"counter": {"id": "0"}}), "bad_response"),
    ((200, {"counter": None}), "bad_response"), ((200, []), "bad_response"),
])
def test_create_counter_error_mapping(reply, code):
    api, rec, _ = api_with(reply)
    with pytest.raises(ApiError) as e:
        api.metrika_create_counter("T", "https://example.ru", "Кухни")
    assert e.value.code == code and len(rec.calls) == 1  # сам вызов не повторяется


# ---------- право metrika:write ----------

def test_write_scope_only_at_connect_and_only_with_the_switch(web, db, gw, monkeypatch):
    monkeypatch.delenv("ECHO_METRIKA_WRITE", raising=False)

    def asked(url):
        q = parse_qs(urlparse(url).query)
        return q["scope"][0].split(), q.get("optional_scope", [""])[0].split()

    def connect():
        return web.post("/api/connections/yandex/start", headers=H).json()["url"]

    def granted(cid):
        db.expire_all()
        return connections.get(db, cid).scopes.split()
    gw.scope = None  # Яндекс при полной выдаче список прав не присылает
    sign_in(web)
    cid = web.get("/api/me").json()["client"]["id"]
    for value in ("off", "yes", ""):
        monkeypatch.setenv("ECHO_METRIKA_WRITE", value)
        assert y.WRITE_SCOPE not in sum(asked(connect()), [])
    state = parse_qs(urlparse(connect()).query)["state"][0]
    web.get("/auth/yandex/callback", params={"code": "code-2", "state": state})
    assert y.WRITE_SCOPE not in granted(cid)  # выключено: права не просили, полная выдача его не содержит
    monkeypatch.setenv("ECHO_METRIKA_WRITE", "on")
    assert y.WRITE_SCOPE not in sum(asked(begin(web)), [])  # вход просит прежнее
    sign_in(web, "code-3")
    assert y.WRITE_SCOPE not in granted(cid)  # и выданным это право не считает
    url = connect()
    scope, optional = asked(url)
    assert y.WRITE_SCOPE not in scope and y.WRITE_SCOPE in optional  # отказ от права не ломает подключение
    r = web.get("/auth/yandex/callback", params={"code": "code-4", "state": parse_qs(urlparse(url).query)["state"][0]})
    assert "connected" in r.headers["location"] and y.WRITE_SCOPE in granted(cid)
    gw.scope = "login:info metrika:read webmaster:hostinfo webmaster:verify"  # галочку сняли: права нет
    url = connect()
    web.get("/auth/yandex/callback", params={"code": "code-5", "state": parse_qs(urlparse(url).query)["state"][0]})
    assert y.WRITE_SCOPE not in granted(cid)


@pytest.mark.parametrize("status", ["done", "active"])
def test_lost_yandex_access_is_not_shown_as_collecting(web, db, world, status):
    """Отчет #1206: после отзыва законченная настройка не обещает сбор данных и просит подключить заново."""
    cid = enter(web, db)
    web.post("/api/site/setup", json=START, headers=H)
    db.execute(update(SiteSetup).values(status=status, code_seen_at=now(), data_seen_at=now(), needs=[]))
    db.commit()
    v = web.get("/api/site/setup").json()
    assert (v["yandex"], v["steps"]["data"], v["needs"]) == (True, True, [])
    conn = connections.get(db, cid)
    conn.status = "needs_action"
    db.commit()
    v = web.get("/api/site/setup").json()
    assert (v["yandex"], v["steps"]["code"], v["steps"]["data"]) == (False, True, False)
    assert v["needs"] == [{"code": "reconnect_yandex"}]
    assert web.delete("/api/connections/yandex", headers=H).status_code in (200, 204)
    v = web.get("/api/site/setup").json()
    assert (v["status"], v["steps"]["code"], v["steps"]["data"]) == (status, True, False)
    assert v["needs"] == [{"code": "connect_yandex"}]
    uid = db.scalar(select(Membership.user_id).where(Membership.client_id == cid))
    connections.save_tokens(db, cid, uid, "ya-kuhni", y.Tokens("tok-new", "ref", 9999999999, WRITE))
    v = web.get("/api/site/setup").json()
    assert (v["yandex"], v["status"], v["needs"]) == (True, status, [])
    assert v["steps"]["data"] is True  # тот же аккаунт: прежние отметки снова в силе


def test_lost_access_given_by_link_is_asked_from_the_client_again(web, db, world):
    cid = enter(web, db)
    web.post("/api/site/setup", json=START, headers=H)
    db.execute(update(SiteSetup).values(status="done", needs=[]))
    conn = connections.get(db, cid)
    conn.status, conn.delegated_domain = "needs_action", "client.example"
    db.commit()
    assert web.get("/api/site/setup").json()["needs"] == [{"code": "reconnect_yandex", "link": True}]
