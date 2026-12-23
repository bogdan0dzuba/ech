"""Безопасная правка в кабинете (Issue #365, решение 109): /api/site/edit. Сайт поддельный, настоящих запросов нет."""
import httpx
import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select
from test_publisher import SECRET, new_article, pub
from test_publishing_wordpress import resolve_public
from test_site_edit import PLAIN, EditSite

from echo_api import site_edit as se
from echo_api import wp_credentials as wpc
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AppUser, Membership, SiteEdit, now
from echo_api.publishing.wordpress import WordPressAdapter

H = {"Origin": ORIGIN}
ON = {"enabled": True, "confirm": True, "site": "https://client.example"}
PASSWORD = "abcd EFGH 1234 ijkl MNOP 5678"


@pytest.fixture
def wp():
    fake = EditSite()

    def factory(creds):
        return WordPressAdapter(creds, marker_secret=SECRET, transport=httpx.MockTransport(fake), resolver=resolve_public)
    app.dependency_overrides[wpc.get_checker] = lambda: wpc.Checker(factory)
    app.dependency_overrides[se.get_editor] = lambda: se.Editor(factory)
    app.dependency_overrides[se.get_runner] = lambda: se.InlineRunner()
    yield fake
    for dep in (wpc.get_checker, se.get_editor, se.get_runner):
        app.dependency_overrides.pop(dep, None)


def connect_owner(web, db, wp, title="Кухни"):
    """Владелец с сайтом на WordPress, доступом и одной опубликованной нами записью. Возвращает (client_id, publication_id, post)."""
    sign_in(web)
    assert web.put("/api/site", json={"url": "client.example", "engine": "wordpress"}, headers=H).status_code == 200
    r = web.put("/api/connections/wordpress", json={"username": "echo-ai", "app_password": PASSWORD, "path": ""}, headers=H)
    assert r.status_code == 200, r.text
    cid = web.get("/api/me").json()["client"]["id"]
    post = wp.add_post(title=title)
    aid = new_article(db, cid, slug="kak-vybrat-api")
    row = pub(db, aid)
    row.status, row.external_id, row.url, row.target, row.published_at = (
        "published", str(post["id"]), post["link"], "wordpress:client.example", now())
    db.commit()
    return cid, str(row.id), post


def body(pid, value="Как выбрать кухню: таблица размеров", field="title"):
    return {"publication_id": pid, "field": field, "value": value}


def test_requires_login_and_origin(web, db, gw, wp):
    anon = TestClient(app, follow_redirects=False)
    assert anon.get("/api/site/edit").status_code == 401
    assert anon.put("/api/site/edit/permission", json=ON, headers=H).status_code == 401
    connect_owner(web, db, wp)
    r = web.put("/api/site/edit/permission", json=ON)  # без Origin
    assert r.status_code == 403 and wp.writes == []


def test_view_explains_why_it_is_unavailable(web, db, gw, wp):
    sign_in(web)
    v = web.get("/api/site/edit").json()
    assert (v["available"], v["reason"], v["enabled"], v["posts"], v["edits"]) == (False, "no_site", False, [], [])
    web.put("/api/site", json={"url": "client.example", "engine": "tilda"}, headers=H)
    assert web.get("/api/site/edit").json()["reason"] == "not_wordpress"
    web.put("/api/site", json={"url": "client.example", "engine": "wordpress"}, headers=H)
    v = web.get("/api/site/edit").json()
    assert v["reason"] == "no_access" and v["available"] is False
    r = web.put("/api/site/edit/permission", json=ON, headers=H)
    assert r.status_code == 409 and r.json() == {"error": "no_access"} and wp.requests == []


def test_full_flow_through_the_cabinet(web, db, gw, wp):
    cid, pid, post = connect_owner(web, db, wp)
    v = web.get("/api/site/edit").json()
    assert v["available"] is True and v["enabled"] is False and [x["publication_id"] for x in v["posts"]] == [pid]
    n = len(wp.requests)
    r = web.post("/api/site/edit/proposals", json=body(pid), headers=H)  # функция выключена
    assert r.status_code == 409 and r.json() == {"error": "permission_off"} and len(wp.requests) == n
    assert web.put("/api/site/edit/permission", json={"enabled": True}, headers=H).status_code == 422  # без подтверждения
    v = web.put("/api/site/edit/permission", json=ON, headers=H).json()
    assert v["enabled"] is True and v["journal"][0]["action"] == "permission_on"
    r = web.post("/api/site/edit/proposals", json=body(pid), headers=H)
    assert r.status_code == 201, r.text
    edit = r.json()
    assert (edit["status"], edit["before"], edit["after"]) == ("proposed", "Кухни", "Как выбрать кухню: таблица размеров")
    assert edit["can_approve"] and not edit["can_rollback"] and wp.writes == []
    assert web.post("/api/site/edit/%s/approve" % edit["id"], json={"before_sha": "0" * 64}, headers=H).json() == {
        "error": "preview_changed"}
    r = web.post("/api/site/edit/%s/approve" % edit["id"], json={"before_sha": edit["before_sha"]}, headers=H)
    assert r.status_code == 202, r.text
    shown = web.get("/api/site/edit").json()
    done = shown["edits"][0]
    assert done["status"] == "verified" and done["can_rollback"] and post["title"]["raw"] == edit["after"]
    assert shown["limits"]["used_today"] == 1
    assert [e["action"] for e in shown["journal"]][:3] == ["verify", "write", "read_before"]
    r = web.post("/api/site/edit/%s/rollback" % edit["id"], headers=H)
    assert r.status_code == 202
    assert web.get("/api/site/edit").json()["edits"][0]["status"] == "rolled_back" and post["title"]["raw"] == "Кухни"


def test_unknown_engine_with_working_access_keeps_the_permission(web, db, gw, wp):
    """«Не знаю» при работающем доступе: сайт остается на WordPress (№1206), разрешение на правки не снимается."""
    connect_owner(web, db, wp)
    web.put("/api/site/edit/permission", json=ON, headers=H)
    for engine, kept in (("unknown", True), ("tilda", False)):
        assert web.put("/api/site", json={"url": "client.example", "engine": engine}, headers=H).status_code == 200
        assert web.get("/api/site/edit").json()["enabled"] is kept, engine


def test_reject_and_unknown_ids(web, db, gw, wp):
    cid, pid, post = connect_owner(web, db, wp)
    web.put("/api/site/edit/permission", json=ON, headers=H)
    edit = web.post("/api/site/edit/proposals", json=body(pid), headers=H).json()
    assert web.post("/api/site/edit/%s/reject" % edit["id"], headers=H).json()["status"] == "rejected"
    assert web.post("/api/site/edit/%s/reject" % edit["id"], headers=H).json() == {"error": "not_proposed"}
    for path in ("approve", "rollback", "check", "reject"):
        r = web.post("/api/site/edit/not-a-uuid/%s" % path, json={"before_sha": "x"}, headers=H)
        assert (r.status_code, r.json()) == (404, {"error": "not_found"}), path
    assert wp.writes == []


def test_site_read_failure_is_reported_without_details(web, db, gw, wp):
    cid, pid, post = connect_owner(web, db, wp)
    web.put("/api/site/edit/permission", json=ON, headers=H)
    wp.fail_one = 500
    r = web.post("/api/site/edit/proposals", json=body(pid), headers=H)
    assert (r.status_code, r.json()) == (502, {"error": "site_error", "reason": "server"})
    assert PLAIN not in r.text and db.scalar(select(SiteEdit.id)) is None


def test_validation_errors_are_422_and_do_not_touch_site(web, db, gw, wp):
    cid, pid, post = connect_owner(web, db, wp)
    web.put("/api/site/edit/permission", json=ON, headers=H)
    n = len(wp.requests)
    for b in (body(pid, "<b>x</b>"), body(pid, ""), body(pid, "a" * 201), body(pid, "x", field="content")):
        r = web.post("/api/site/edit/proposals", json=b, headers=H)
        assert (r.status_code, r.json()) == (422, {"error": "bad_value"}), b
    assert web.post("/api/site/edit/proposals", json={"publication_id": pid}, headers=H).status_code == 422
    assert len(wp.requests) == n


def test_daily_limit_gives_429_with_retry_after(web, db, gw, wp):
    cid, pid, post = connect_owner(web, db, wp)
    web.put("/api/site/edit/permission", json=ON, headers=H)
    for i in range(se.MAX_PER_DAY):
        e = web.post("/api/site/edit/proposals", json=body(pid, "Заголовок %d" % i), headers=H).json()
        assert web.post("/api/site/edit/%s/approve" % e["id"], json={"before_sha": e["before_sha"]}, headers=H).status_code == 202
    e = web.post("/api/site/edit/proposals", json=body(pid, "Лишний"), headers=H).json()
    r = web.post("/api/site/edit/%s/approve" % e["id"], json={"before_sha": e["before_sha"]}, headers=H)
    assert r.status_code == 429 and r.json()["error"] == "daily_limit" and r.headers["Retry-After"] == "3600"


def test_member_reads_but_cannot_change_and_other_client_sees_nothing(web, db, gw, wp):
    cid, pid, post = connect_owner(web, db, wp)
    web.put("/api/site/edit/permission", json=ON, headers=H)
    edit = web.post("/api/site/edit/proposals", json=body(pid), headers=H).json()
    user = AppUser(yandex_uid="3003", yandex_login="olga", display_name="Ольга")
    db.add(user)
    db.flush()
    import uuid
    db.add(Membership(user_id=user.id, client_id=uuid.UUID(cid), role="member"))
    db.commit()
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    member = TestClient(app, follow_redirects=False)
    sign_in(member)
    assert member.get("/api/site/edit").json()["edits"][0]["id"] == edit["id"]
    n = len(wp.requests)
    assert member.put("/api/site/edit/permission", json={"enabled": False}, headers=H).status_code == 403
    assert member.post("/api/site/edit/proposals", json=body(pid), headers=H).status_code == 403
    for path, b in (("approve", {"before_sha": edit["before_sha"]}), ("reject", None), ("rollback", None), ("check", None)):
        assert member.post("/api/site/edit/%s/%s" % (edit["id"], path), json=b, headers=H).status_code == 403, path
    assert len(wp.requests) == n and wp.writes == []
    gw.info = y.YandexUser("2002", "petr", "Петр")
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    v = other.get("/api/site/edit").json()
    assert v["edits"] == [] and v["posts"] == [] and v["reason"] == "no_site"
    assert other.post("/api/site/edit/%s/reject" % edit["id"], headers=H).status_code in (403, 404, 409)
    assert db.get(SiteEdit, edit["id"]).status == "proposed"


def test_support_mode_reads_state_but_cannot_act(web, db, gw, wp, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    cid, pid, post = connect_owner(petr, db, wp)
    petr.put("/api/site/edit/permission", json=ON, headers=H)
    edit = petr.post("/api/site/edit/proposals", json=body(pid), headers=H).json()
    gw.info = y.YandexUser("1001", "ivan", "Иван")
    admin = TestClient(app, follow_redirects=False)
    sign_in(admin, "code-9")
    assert admin.post("/api/support/start", json={"client_id": cid, "reason": "Проверка правки"}, headers=H).status_code == 200
    assert admin.get("/api/site/edit").json()["edits"][0]["id"] == edit["id"]
    n = len(wp.requests)
    r = admin.post("/api/site/edit/%s/approve" % edit["id"], json={"before_sha": edit["before_sha"]}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "support_read_only"})
    r = admin.put("/api/site/edit/permission", json={"enabled": False}, headers=H)
    assert r.status_code == 403 and len(wp.requests) == n and wp.writes == []


def test_changing_the_site_turns_the_edit_permission_off(web, db, gw, wp):
    cid, pid, post = connect_owner(web, db, wp)
    r = web.put("/api/site/edit/permission", json=ON, headers=H)
    assert r.status_code == 200 and r.json()["enabled"] is True
    # владелец меняет сайт на другой домен: доступ стирается (решение 76), разрешение на правку тоже (решение 109)
    assert web.put("/api/site", json={"url": "other.example", "engine": "wordpress"}, headers=H).status_code == 200
    from echo_api import wp_credentials as wpc
    db.expire_all()
    assert wpc.get(db, cid).status == "revoked"
    wpc.save(db, cid, None, "https://other.example", "echo-ai", PLAIN, wpc.CheckResult(None))
    db.commit()
    state = web.get("/api/site/edit").json()
    assert state["available"] is True and state["enabled"] is False
    assert state["site_url"] == "https://other.example"
    # новое согласие нужно и для нового сайта. Вкладка, открытая до смены, и запрос без адреса его не дают (Issue #1495)
    for old in (ON, {"enabled": True, "confirm": True}, {**ON, "site": "https://[bad"}):
        r = web.put("/api/site/edit/permission", json=old, headers=H)
        assert (r.status_code, r.json()) == (409, {"error": "site_changed"})
        assert web.get("/api/site/edit").json()["enabled"] is False
    r = web.put("/api/site/edit/permission", json={**ON, "site": state["site_url"]}, headers=H)
    assert r.status_code == 200 and r.json()["enabled"] is True
    # выключить можно из любой вкладки
    assert web.put("/api/site/edit/permission", json={"enabled": False}, headers=H).json()["enabled"] is False
