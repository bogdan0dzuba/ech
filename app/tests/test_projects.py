"""Несколько проектов в одном аккаунте (Issue #436, решение 107): список, создание, выбор, переименование, роли,
подключение Яндекса к выбранному проекту. Изоляция данных проектов и маршрутов: test_projects_isolation.py."""
import json
import uuid
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, count, sign_in, state_of
from notify_support import web_user
from sqlalchemy import func, select

from echo_api import auth_service as svc
from echo_api import projects
from echo_api import yandex_oauth as y
from echo_api.auth_routes import NONCE_COOKIE, nonce_cookie
from echo_api.main import app
from echo_api.models import AppUser, AuditLog, Client, Connection, Membership, Site

H = {"Origin": ORIGIN}


def at(project_id):
    return {**H, projects.HEADER: str(project_id)}


def new(web, name="Лида", site_url="lida-ai.ru", **kw):
    r = web.post("/api/projects", json={"name": name, "site_url": site_url}, headers=H, **kw)
    assert r.status_code == 201, r.text
    return r.json()


def me(web, headers=None):
    r = web.get("/api/me", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def ivan(web, gw, db):
    """Человек с одним проектом (создан при входе) и вторым, созданным кнопкой «Новый проект»."""
    sign_in(web)
    return web


def test_me_lists_projects_and_marks_the_current_one(ivan):
    body = me(ivan)
    assert [p["role"] for p in body["projects"]] == ["owner"]
    assert body["projects"][0]["id"] == body["client"]["id"] and body["projects"][0]["current"] is True
    assert body["projects"][0]["site_url"] is None


def test_member_only_gets_pause_for_selected_project(ivan, db, monkeypatch):
    from echo_api import work_access

    first = uuid.UUID(me(ivan)["client"]["id"])
    second = new(ivan, name="Другой", site_url="another.example")
    db.scalar(select(Membership).where(Membership.client_id == first)).role = "member"
    client = db.get(Client, first)
    client.status = "suspended"
    db.commit()
    monkeypatch.setattr(work_access, "enforcing", lambda: False)
    assert all("promotion" not in p for p in me(ivan, at(first))["projects"])
    monkeypatch.setattr(work_access, "enforcing", lambda: True)
    other = me(ivan, at(second["id"]))["projects"]
    assert "promotion" not in next(p for p in other if p["id"] == str(first))
    selected = me(ivan, at(first))
    assert selected["membership_role"] == "member"
    member = next(p for p in selected["projects"] if p["current"])
    assert set(member) == {"name", "slug", "id", "site_url", "current", "role", "promotion"}
    assert member["promotion"] == "paused"
    client.status = "active"
    client.internal = True
    db.commit()
    assert "promotion" not in next(p for p in me(ivan, at(first))["projects"] if p["current"])


@pytest.mark.parametrize("mode", ["observe", "enforce"])
def test_owner_project_without_address_tells_about_its_package(ivan, db, monkeypatch, mode):
    """Проект без адреса с тарифом сотруднику не лишний, и видно это в любом режиме доступа (Issue #1206)."""
    from datetime import UTC, datetime

    from test_service_package import make_pkg
    from test_work_access import START

    monkeypatch.setenv("ECHO_PAID_ACCESS", mode)
    pid = uuid.UUID(me(ivan)["client"]["id"])
    second = uuid.uuid4()
    user_id = db.scalar(select(Membership.user_id).where(Membership.client_id == pid))
    db.add(Client(id=second, name="Второй", slug="second-bare"))
    db.flush()
    db.add(Membership(user_id=user_id, client_id=second, role="owner"))
    db.commit()
    client = db.get(Client, pid)

    def flags():
        rows = me(ivan)["projects"]
        for path in ("/api/projects", "/api/projects?limit=10"):
            assert ivan.get(path).json()["projects"] == rows
        return {uuid.UUID(p["id"]): p.get("has_package") for p in rows}

    assert flags() == {pid: None, second: None}
    pkg = make_pkg(db, client, START, apm=1, term=1)
    assert flags() == {pid: True, second: None}  # тариф одного проекта другому не приписан
    pkg = db.merge(pkg)
    pkg.closed_at, pkg.closed_reason = datetime.now(UTC), "ended"
    db.commit()
    assert flags() == {pid: True, second: None}  # завершенный тариф тоже история проекта
    member = db.scalar(select(Membership).where(Membership.client_id == pid))
    member.role = "member"
    db.commit()
    assert flags() == {pid: None, second: None}  # о тарифе знает только владелец
    member.role = "owner"
    db.add(Site(client_id=pid, url="https://lida-ai.ru"))
    db.commit()
    assert flags() == {pid: None, second: None}


def test_member_sees_only_work_stop_until_start_and_after_last_article(ivan, db, monkeypatch):
    from datetime import timedelta

    from test_service_package import make_pkg, publish
    from test_work_access import END, START, pay

    from echo_api import service_package, work_access

    pid = uuid.UUID(me(ivan)["client"]["id"])
    client = db.get(Client, pid)
    db.scalar(select(Membership).where(Membership.client_id == pid)).role = "member"
    db.commit()
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")

    def check(day, state, stopped):
        monkeypatch.setattr(service_package, "today", lambda: day)
        assert work_access.project_state(db, pid) == state
        assert work_access.allows(db, pid, "approve") is not stopped
        expected = projects.view(client, "member", None, pid)
        if stopped:
            expected["promotion"] = "paused"
        assert me(ivan)["projects"] == [expected]
        assert ivan.get("/api/projects").json()["projects"] == [expected]

    check(START, "setup", True)
    make_pkg(db, client, START, apm=1, term=1)
    check(START, "awaiting_payment", True)
    before = START - timedelta(days=1)
    pay(db, client, received=before)
    check(before, "scheduled", True)
    check(START, "enabled", False)
    after = END + timedelta(days=1)
    check(after, "finishing", False)
    publish(db, client, after)
    check(after, "completed", True)


def test_create_project_selects_it_and_creates_site_and_journal(ivan, db):
    first = me(ivan)["client"]["id"]
    project = new(ivan)
    assert project["role"] == "owner" and project["site_url"] == "https://lida-ai.ru" and project["current"] is True
    assert ivan.cookies.get(projects.COOKIE) == project["id"]
    # без заголовка выбор по умолчанию берется из cookie, с заголовком вкладки он главнее
    assert me(ivan)["client"]["id"] == project["id"]
    assert me(ivan, at(first))["client"]["id"] == first
    body = me(ivan)
    assert [(p["id"], p["current"]) for p in body["projects"]] == [(first, False), (project["id"], True)]
    site = db.scalar(select(Site).where(Site.client_id == uuid.UUID(project["id"])))
    assert site.url == "https://lida-ai.ru" and site.engine == "unknown"
    assert db.scalar(select(Membership.role).where(Membership.client_id == uuid.UUID(project["id"]))) == "owner"
    log = db.scalars(select(AuditLog).where(AuditLog.client_id == uuid.UUID(project["id"]))).all()
    assert [(a.action, a.actor_role) for a in log] == [("project.create", "client")]


def test_create_without_site_and_validation(ivan, db):
    r = ivan.post("/api/projects", json={"name": "  Без   сайта "}, headers=H)
    assert r.status_code == 201 and r.json()["name"] == "Без сайта" and r.json()["site_url"] is None
    assert db.scalar(select(Site).where(Site.client_id == uuid.UUID(r.json()["id"]))) is None
    for bad, code in (({"name": "   "}, "bad_name"), ({"name": "x" * 201}, "bad_name"),
                      ({"name": "a\x00b"}, "bad_name"),
                      ({"name": "Ок", "site_url": "10.0.0.1"}, "bad_url"),
                      ({"name": "Ок", "site_url": "localhost"}, "bad_url")):
        r = ivan.post("/api/projects", json=bad, headers=H)
        assert r.status_code == 422 and r.json() == {"error": code}, bad
    raw = {**H, "Content-Type": "application/json"}
    surrogate = ivan.post("/api/projects", content='{"name": "a\\ud800"}', headers=raw)
    assert surrogate.status_code == 422  # одиночный суррогат отклоняет разбор тела или clean_name, в базу он не идет
    assert ivan.post("/api/projects", json={"name": 5}, headers=H).status_code == 422
    assert ivan.post("/api/projects", json={}, headers=H).status_code == 422
    assert ivan.post("/api/projects", json={"name": "Ок"}).status_code == 403  # CSRF: нужен Origin кабинета


def test_same_site_twice_in_one_account_is_refused_but_other_account_may_have_it(ivan, db, gw):
    new(ivan, "Лида", "lida-ai.ru")
    for url in ("https://www.LIDA-ai.ru/", "lida-ai.ru/catalog"):
        r = ivan.post("/api/projects", json={"name": "Дубль", "site_url": url}, headers=H)
        assert r.status_code == 409 and r.json() == {"error": "project_exists"}, url
    assert db.scalar(select(Client.id).where(Client.name == "Дубль")) is None
    petr = web_user(gw, "2002", "petr")
    r = petr.post("/api/projects", json={"name": "Лида у Петра", "site_url": "lida-ai.ru"}, headers=H)
    assert r.status_code == 201


def test_owned_limit_counts_only_owner_roles_and_cannot_be_raced(ivan, db):
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    for i in range(3):  # участие в чужих проектах предел не занимает
        other = Client(name="Чужой %d" % i, slug="x-%d" % i)
        db.add(other)
        db.flush()
        db.add(Membership(user_id=uid, client_id=other.id, role="member"))
    db.commit()
    for i in range(projects.MAX_OWNED - 1):  # один проект владельца уже есть
        assert ivan.post("/api/projects", json={"name": "П%d" % i}, headers=H).status_code == 201
    r = ivan.post("/api/projects", json={"name": "Лишний"}, headers=H)
    assert r.status_code == 409 and r.json() == {"error": "project_limit"}
    owned = db.scalar(select(func.count()).select_from(Membership).where(
        Membership.user_id == uid, Membership.role == "owner"))
    assert owned == projects.MAX_OWNED
    assert len(me(ivan)["projects"]) == projects.MAX_OWNED + 3
    assert db.scalar(select(Client.id).where(Client.name == "Лишний")) is None


def test_select_project_sets_default_and_foreign_or_unknown_ids_are_indistinguishable(ivan, web, db, gw):
    first = me(ivan)["client"]["id"]
    second = new(ivan)["id"]
    r = ivan.put("/api/projects/current", json={"id": first}, headers=H)
    assert r.status_code == 200 and r.json()["id"] == first and ivan.cookies.get(projects.COOKIE) == first
    assert me(ivan)["client"]["id"] == first
    petr = web_user(gw, "2002", "petr")
    foreign = me(petr)["client"]["id"]
    ivan_cookie = ivan.cookies.get(projects.COOKIE)
    answers = []
    for bad in (foreign, str(uuid.uuid4()), "not-a-uuid", "", "0" * 64):
        r = ivan.put("/api/projects/current", json={"id": bad}, headers=H)
        answers.append((r.status_code, r.json()))
    assert set(map(str, answers)) == {str((404, {"error": "project_not_found"}))}
    assert ivan.cookies.get(projects.COOKIE) == ivan_cookie  # отказ выбор не меняет
    assert second != foreign


def test_header_overrides_cookie_and_foreign_header_is_404_on_every_kind_of_request(ivan, db, gw):
    first = me(ivan)["client"]["id"]
    second = new(ivan)["id"]  # cookie указывает на второй
    petr = web_user(gw, "2002", "petr")
    foreign = me(petr)["client"]["id"]
    assert me(ivan, at(first))["client"]["id"] == first
    assert me(ivan, at(second))["client"]["id"] == second
    not_found = (404, {"error": "project_not_found"})
    for bad in (foreign, str(uuid.uuid4()), "zzz", "0" * 100):
        for method, path, body in (("GET", "/api/me", None), ("GET", "/api/brief", None),
                                   ("PUT", "/api/brief", {"data": {}}), ("PUT", "/api/site", {"url": "evil.ru"}),
                                   ("DELETE", "/api/connections/yandex", None)):
            r = ivan.request(method, path, json=body, headers=at(bad))
            assert (r.status_code, r.json()) == not_found, (bad, path)
    assert db.scalar(select(Site.url).where(Site.url == "https://evil.ru")) is None
    r = ivan.get("/api/me", headers={projects.HEADER: "   "})  # пустой заголовок равен «без заголовка»
    assert r.status_code == 200 and r.json()["client"]["id"] == second


def test_stale_or_foreign_cookie_falls_back_to_oldest_project(ivan, gw):
    first = me(ivan)["client"]["id"]
    petr = web_user(gw, "2002", "petr")
    foreign = me(petr)["client"]["id"]
    for value in (foreign, str(uuid.uuid4()), "junk"):
        ivan.cookies.set(projects.COOKIE, value, path="/")
        r = ivan.get("/api/me")
        assert r.status_code == 200 and r.json()["client"]["id"] == first, value
    # чужой cookie ничего не открывает и самому петру: у него свой проект
    assert me(petr)["client"]["id"] == foreign


def test_roles_are_per_project(ivan, db, gw):
    """Владелец в своем проекте, участник в чужом: права по проекту, а не по человеку."""
    own = me(ivan)["client"]["id"]
    petr = web_user(gw, "2002", "petr")
    shared = me(petr)["client"]["id"]
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    db.add(Membership(user_id=uid, client_id=uuid.UUID(shared), role="member"))
    db.commit()
    listed = {p["id"]: p["role"] for p in me(ivan)["projects"]}
    assert listed == {own: "owner", shared: "member"}
    assert me(ivan, at(shared))["membership_role"] == "member"
    assert me(ivan, at(own))["membership_role"] == "owner"
    r = ivan.put("/api/site", json={"url": "example.ru"}, headers=at(shared))
    assert (r.status_code, r.json()) == (403, {"error": "owner_only"})
    assert ivan.put("/api/site", json={"url": "example.ru"}, headers=at(own)).status_code == 200
    assert db.scalar(select(Site.url).where(Site.client_id == uuid.UUID(shared))) is None


def test_rename_owner_only_and_not_found_for_foreign(ivan, db, gw):
    own = me(ivan)["client"]["id"]
    second = new(ivan)["id"]
    r = ivan.patch("/api/projects/" + second, json={"name": "  Лида   AI "}, headers=H)
    assert r.status_code == 200 and r.json()["name"] == "Лида AI"
    assert me(ivan, at(second))["client"]["name"] == "Лида AI"
    assert [a.action for a in db.scalars(select(AuditLog).where(AuditLog.client_id == uuid.UUID(second))
                                         .order_by(AuditLog.id))] == ["project.create", "project.rename"]
    for bad_name in ("", "x" * 201, "a\x07"):
        assert ivan.patch("/api/projects/" + second, json={"name": bad_name}, headers=H).json() == {"error": "bad_name"}
    petr = web_user(gw, "2002", "petr")
    foreign = me(petr)["client"]["id"]
    before = db.scalar(select(Client.name).where(Client.id == uuid.UUID(foreign)))
    for bad in (foreign, str(uuid.uuid4()), "junk"):
        r = ivan.patch("/api/projects/" + bad, json={"name": "Взлом"}, headers=H)
        assert (r.status_code, r.json()) == (404, {"error": "project_not_found"}), bad
    db.expire_all()
    assert db.scalar(select(Client.name).where(Client.id == uuid.UUID(foreign))) == before
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    db.add(Membership(user_id=uid, client_id=uuid.UUID(foreign), role="member"))
    db.commit()
    r = ivan.patch("/api/projects/" + foreign, json={"name": "Взлом"}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "owner_only"})
    assert own


def test_projects_routes_require_login_and_origin(web, ivan):
    anon = TestClient(app, follow_redirects=False)
    for method, path, body in (("GET", "/api/projects", None), ("POST", "/api/projects", {"name": "x"}),
                               ("PUT", "/api/projects/current", {"id": str(uuid.uuid4())}),
                               ("PATCH", "/api/projects/" + str(uuid.uuid4()), {"name": "x"})):
        assert anon.request(method, path, json=body, headers=H).status_code == 401, path
        if method != "GET":
            assert ivan.request(method, path, json=body).status_code == 403, path  # без Origin


def test_get_projects_lists_with_limit_and_current(ivan):
    first = me(ivan)["client"]["id"]
    second = new(ivan)["id"]
    r = ivan.get("/api/projects", headers=at(first))
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["current"] == first and body["limit"] == projects.MAX_OWNED
    assert [p["id"] for p in body["projects"]] == [first, second]
    assert ivan.get("/api/projects", headers=at(uuid.uuid4())).json() == {"error": "project_not_found"}


def test_support_mode_closes_projects_and_hides_the_list(web, gw, db, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    own = me(web)["client"]["id"]
    new(web)
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    target = me(petr)["client"]["id"]
    r = web.post("/api/support/start", json={"client_id": target, "reason": "Проверка заявки"}, headers=H)
    assert r.status_code == 200, r.text
    body = me(web)
    assert body["client"]["id"] == target and body["projects"] == []
    # заголовок в режиме поддержки ничего не выбирает: смотрим только выбранного клиента
    assert me(web, at(own))["client"]["id"] == target
    for method, path, payload in (("GET", "/api/projects", None), ("POST", "/api/projects", {"name": "Х"}),
                                  ("PUT", "/api/projects/current", {"id": own}),
                                  ("PATCH", "/api/projects/" + own, {"name": "Х"}),
                                  ("GET", "/api/projects/%s/connections" % own, None),
                                  ("GET", "/api/projects/%s/overview" % own, None),
                                  ("GET", "/api/projects/%s/overview" % target, None),
                                  ("GET", "/api/projects/%s/weekly-report" % own, None),
                                  ("GET", "/api/projects/%s/weekly-report.pdf?week=2026-12-21" % target, None),
                                  ("POST", "/api/projects/%s/weekly-report/telegram" % target,
                                   {"chat_id": own, "week_start": "2026-12-21"})):
        r = web.request(method, path, json=payload, headers=H)
        assert (r.status_code, r.json()) == (403, {"error": "support_forbidden"}), path
    assert db.scalar(select(Client.id).where(Client.name == "Х")) is None


def test_owner_with_two_projects_keeps_their_names(ivan, db, gw, monkeypatch):
    """Владелец платформы с двумя проектами: вход ничего не переименовывает и не добавляет сайт (решение 99, #440)."""
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    new(ivan, "Лида", None)
    before = sorted((c.name, c.slug) for c, _ in projects.memberships(db, db.get(AppUser, uid)))
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    ivan.post("/auth/logout", headers=H)
    sign_in(ivan)
    db.expire_all()
    after = sorted((c.name, c.slug) for c, _ in projects.memberships(db, db.get(AppUser, uid)))
    assert after == before and db.scalar(select(Client.id).where(Client.slug == "echo-ai")) is None


def test_merge_with_two_projects_still_needs_support(web, db, gw):
    """Правила слияния (A-DB-01) не меняются: человек с двумя проектами не удаляется как «пустой» дубль."""
    sign_in(web)
    new(web)
    petr = web_user(gw, "2002", "petr")
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    assert svc._droppable(db, db.get(AppUser, uid)) is False
    assert petr.get("/api/me").status_code == 200


# --- подключение Яндекса к выбранному проекту ---------------------------------------------------------------------

def connect_start(web, headers):
    r = web.post("/api/connections/yandex/start", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["url"]


def callback(web, state, code="c2"):
    r = web.get("/auth/yandex/callback", params={"code": code, "state": state})
    return parse_qs(urlparse(r.headers["location"]).query)


def test_yandex_connect_saves_into_the_project_of_the_state_not_the_first_one(web, db, gw):
    sign_in(web)
    first = me(web)["client"]["id"]
    second = new(web)["id"]
    before = {c.client_id: c.provider_uid for c in db.scalars(select(Connection))}
    assert before == {uuid.UUID(first): "1001"}  # токены входа легли в самый старый проект
    gw.info = y.YandexUser("9009", "lida-analytics", "Аналитика Лиды")
    state = state_of(connect_start(web, at(second)))
    assert callback(web, state) == {"connected": ["1"]}
    got = {str(c.client_id): c.provider_uid for c in db.scalars(select(Connection))}
    assert got == {first: "1001", second: "9009"}
    # и наоборот: подключение под первым проектом не трогает второй
    gw.info = y.YandexUser("7007", "other", "Другой")
    db.expire_all()
    web.delete("/api/connections/yandex", headers=at(first))
    state = state_of(connect_start(web, at(first)))
    assert callback(web, state) == {"connected": ["1"]}
    got = {str(c.client_id): (c.provider_uid, c.status) for c in db.scalars(select(Connection))}
    assert got == {first: ("7007", "active"), second: ("9009", "active")}


def test_connecting_two_sites_in_two_tabs_finishes_both(web, db, gw):
    """Issue #478: вторая вкладка перезаписывала cookie первой, и первое подключение падало с `oauth_failed`."""
    sign_in(web)
    db.query(Connection).delete()
    db.commit()
    first, second = me(web)["client"]["id"], new(web)["id"]
    states = {pid: state_of(connect_start(web, at(pid))) for pid in (first, second)}
    for pid, state in states.items():
        assert callback(web, state) == {"connected": ["1"]}, pid
        assert callback(web, state) == {"connect_error": ["oauth_failed"]}  # повтор той же ссылки не действует
    assert {str(c.client_id) for c in db.scalars(select(Connection))} == {first, second}
    assert not [c.name for c in web.cookies.jar if "nonce" in c.name]  # за собой убрали


def test_connecting_a_site_does_not_break_a_login_started_in_another_tab(web, db, gw):
    sign_in(web)
    r = web.post("/auth/yandex/start", json={"consent": True, "offer": True}, headers=H)
    login = state_of(r.json()["url"])
    assert callback(web, state_of(connect_start(web, at(me(web)["client"]["id"])))) == {"connected": ["1"]}
    assert callback(web, login) == {}  # вход закончен, ошибки в адресе нет


def test_yandex_connect_state_of_a_project_the_person_is_not_in_is_refused(web, db, gw):
    sign_in(web)
    mine = me(web)["client"]["id"]
    petr = web_user(gw, "2002", "petr")
    theirs = me(petr)["client"]["id"]
    # state под чужой проект петра, выданный самому петру, подсовывается владельцу: чужой браузер, чужая сессия
    state = state_of(connect_start(petr, at(theirs)))
    name = nonce_cookie(NONCE_COOKIE, theirs)
    web.cookies.set(name, petr.cookies.get(name, path="/auth/yandex"), path="/auth/yandex")
    gw.info = y.YandexUser("6006", "attacker", "Атакующий")
    assert callback(web, state) == {"connect_error": ["oauth_failed"]}
    assert gw.exchanged[-1:] != ["c2"]
    assert {str(c.client_id) for c in db.scalars(select(Connection).where(Connection.provider_uid == "6006"))} == set()
    assert mine


def test_yandex_connect_state_with_forged_project_is_refused(web, db, gw):
    sign_in(web)
    first = me(web)["client"]["id"]
    second = new(web)["id"]
    state = state_of(connect_start(web, at(second)))
    payload, sig = state.split(".", 1)
    data = json.loads(y._unb64(payload))
    assert data["c"] == second
    data["c"] = first  # подмена проекта в подписанных данных: подпись больше не сходится
    forged = y._b64(json.dumps(data).encode())
    for bad in (forged + "." + sig, payload + ".AAAA", "junk", "." + sig, ""):
        gw.info = y.YandexUser("6006", "attacker", "Атакующий")
        got = callback(web, bad)
        # разобранный, но неподписанный state идет по ветке подключения, нечитаемый по ветке входа: оба отказ
        assert got in ({"connect_error": ["oauth_failed"]}, {"auth_error": ["oauth_failed"]}), (bad, got)
    assert db.scalar(select(Connection).where(Connection.provider_uid == "6006")) is None


def test_member_cannot_connect_to_a_project_where_they_are_only_a_member(web, db, gw):
    sign_in(web)
    own = me(web)["client"]["id"]
    petr = web_user(gw, "2002", "petr")
    shared = me(petr)["client"]["id"]
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    db.add(Membership(user_id=uid, client_id=uuid.UUID(shared), role="member"))
    db.commit()
    assert web.post("/api/connections/yandex/start", headers=at(shared)).json() == {"error": "owner_only"}
    assert web.post("/api/connections/yandex/start", headers=at(own)).status_code == 200


def test_connecting_a_yandex_id_that_is_a_login_of_another_account_merges_nothing(web, db, gw):
    """Яндекс ID для аналитики сайта может быть входом другого аккаунта: подключение ничего не объединяет, не меняет
    вход ни у одного из двух людей и не трогает подключение чужого аккаунта."""
    sign_in(web)
    first = me(web)["client"]["id"]
    second = new(web)["id"]
    petr = web_user(gw, "2002", "petr")
    petr_me = me(petr)
    petr_conn = {str(c.client_id): (c.provider_uid, c.status) for c in db.scalars(select(Connection))}
    people = {u.yandex_login: (u.id, u.yandex_uid) for u in db.scalars(select(AppUser))}
    gw.info = y.YandexUser("2002", "petr", "Петр")  # тот же Яндекс ID, которым Петр входит в свой аккаунт
    state = state_of(connect_start(web, at(second)))
    assert callback(web, state) == {"connected": ["1"]}
    db.expire_all()
    assert {u.yandex_login: (u.id, u.yandex_uid) for u in db.scalars(select(AppUser))} == people  # аккаунты те же
    assert count(db, AppUser) == 2 and count(db, Client) == 3
    assert me(web, at(second))["user"]["yandex_login"] == "ivan"  # вход Ивана не изменился
    assert me(web)["user"]["id"] != petr_me["user"]["id"]
    assert me(petr)["client"]["id"] == petr_me["client"]["id"] and me(petr)["user"]["yandex_login"] == "petr"
    got = {str(c.client_id): (c.provider_uid, c.status) for c in db.scalars(select(Connection))}
    assert got[second] == ("2002", "active")  # подключение сайта Ивана на Яндекс ID Петра
    assert got[first] == ("1001", "active")
    assert all(got[k] == v for k, v in petr_conn.items() if k not in (first, second))  # подключение Петра цело
    assert db.scalar(select(func.count()).select_from(Membership)) == 3


# ---- приемка «сломай» PR 450: правило «один сайт дважды», гонки, CORS ---------------------------------

def test_same_site_cannot_be_set_through_the_site_screen_either(web, db, gw):
    """PUT /api/site (экран «Сайт») обходил запрет на тот же сайт дважды: пустому проекту задавали www.lida-ai.ru."""
    sign_in(web)
    first = me(web)["client"]["id"]
    new(web, "Лида", "lida-ai.ru")
    empty = new(web, "Пусто", None)["id"]
    r = web.put("/api/site", json={"url": "https://www.lida-ai.ru"}, headers=at(empty))
    assert r.status_code == 409 and r.json() == {"error": "project_exists"}
    assert db.scalar(select(Site).where(Site.client_id == uuid.UUID(empty))) is None
    # другой адрес можно, свой же адрес в своем проекте сохраняется повторно, первый проект правило тоже не обходит
    assert web.put("/api/site", json={"url": "https://other.ru"}, headers=at(empty)).status_code == 200
    again = {"url": "https://other.ru", "engine": "wordpress"}
    assert web.put("/api/site", json=again, headers=at(empty)).status_code == 200
    r = web.put("/api/site", json={"url": "lida-ai.ru"}, headers=at(first))
    assert r.status_code == 409 and r.json() == {"error": "project_exists"}
    # чужой аккаунт на правило не влияет
    petr = web_user(gw, "2002", "petr")
    assert petr.put("/api/site", json={"url": "https://lida-ai.ru"}, headers=H).status_code == 200


def test_duplicate_made_before_the_rule_can_still_be_edited(web, db, gw):
    """Issue #478: дубль завели до правила, и его владелец не мог сохранить даже движок. Адрес не меняется: можно."""
    sign_in(web)
    first = me(web)["client"]["id"]
    second = new(web, "Лида", "lida-ai.ru")["id"]
    db.add(Site(client_id=uuid.UUID(first), url="https://www.lida-ai.ru"))
    db.commit()
    for pid, url in ((first, "https://www.lida-ai.ru"), (second, "https://lida-ai.ru")):
        r = web.put("/api/site", json={"url": url, "engine": "wordpress"}, headers=at(pid))
        assert r.status_code == 200, r.text
    assert db.scalars(select(Site.engine)).all() == ["wordpress"] * 2
    # уйти с дубля можно, вернуться на занятый адрес уже нельзя
    assert web.put("/api/site", json={"url": "https://other.ru"}, headers=at(first)).status_code == 200
    r = web.put("/api/site", json={"url": "https://lida-ai.ru"}, headers=at(first))
    assert (r.status_code, r.json()) == (409, {"error": "project_exists"})


def test_site_screen_duplicate_check_survives_a_race(web, db, gw):
    """Две одновременные правки адреса в разных проектах одного человека: сайт остается у одного."""
    import threading

    sign_in(web)
    a = new(web, "А", None)["id"]
    b = new(web, "Б", None)["id"]
    barrier = threading.Barrier(2)
    codes = []

    def go(pid, url):
        c = TestClient(app)
        c.cookies.update(web.cookies)
        barrier.wait()
        codes.append(c.put("/api/site", json={"url": url}, headers=at(pid)).status_code)
    ts = [threading.Thread(target=go, args=(a, "https://race.ru")), threading.Thread(target=go, args=(b, "https://www.race.ru"))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(codes) == [200, 409], codes


def _race(uid, count_threads, make):
    import threading

    from echo_api.database import session_factory
    ok, errors, barrier = [], [], threading.Barrier(count_threads)

    def go(i):
        s = session_factory()()
        try:
            barrier.wait()
            make(s, s.get(AppUser, uid), i)
            ok.append(i)
        except projects.ProjectError as e:
            errors.append(e.code)
        finally:
            s.close()
    ts = [threading.Thread(target=go, args=(i,)) for i in range(count_threads)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    return ok, errors


def test_race_on_the_last_free_place_gives_one_project(web, db, gw):
    sign_in(web)
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    for i in range(projects.MAX_OWNED - 2):
        new(web, "П%d" % i, None)
    ok, _ = _race(uid, 8, lambda s, u, i: projects.create(s, u, "Г%d" % i, None))
    assert len(ok) == 1
    owned = db.scalar(select(func.count()).select_from(Membership).where(
        Membership.user_id == uid, Membership.role == "owner"))
    assert owned == projects.MAX_OWNED


def test_race_on_the_same_site_with_and_without_www_gives_one_project(web, db, gw):
    sign_in(web)
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    sites = ("https://race.ru", "https://www.race.ru/")
    ok, errors = _race(uid, 8, lambda s, u, i: projects.create(s, u, "Г%d" % i, sites[i % 2]))
    assert len(ok) == 1 and set(errors) == {"project_exists"}
    mine = db.scalars(select(Site.url).join(Membership, Membership.client_id == Site.client_id)
                      .where(Membership.user_id == uid)).all()
    assert len([u for u in mine if "race.ru" in u]) == 1


def test_cors_preflight_allows_the_project_header(web):
    """Без X-Echo-Project в Access-Control-Allow-Headers предзапрос браузера падает и ломается весь кабинет."""
    from echo_api.config import get_settings
    r = web.options("/api/me", headers={"Origin": get_settings().app_origin, "Access-Control-Request-Method": "GET",
                                        "Access-Control-Request-Headers": "x-echo-project"})
    assert r.status_code == 200
    assert "x-echo-project" in r.headers.get("access-control-allow-headers", "").lower()


def test_paid_only_extra_project_needs_owner_and_does_not_start_diagnostics(ivan, db, monkeypatch):
    from echo_api import projects_routes

    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    data = {"name": "Второй проект", "site_url": "other.example"}
    blocked = ivan.post("/api/projects", json=data, headers=H)
    assert (blocked.status_code, blocked.json()) == (403, {"error": "paid_project_required"})
    first = uuid.UUID(me(ivan)["client"]["id"])
    db.get(Client, first).internal = True
    db.commit()
    monkeypatch.setattr(projects_routes.site_plan_service, "after_save", lambda *a: pytest.fail("Ранний запуск"))
    second = new(ivan, **data)
    client = db.get(Client, uuid.UUID(second["id"]))
    assert not client.internal and client.id != first
    own = {p["id"]: p["promotion"] for p in me(ivan)["projects"]}
    assert own == {str(first): "enabled", second["id"]: "setup"}
    db.scalar(select(Membership).where(Membership.client_id == first)).role = "member"
    db.commit()
    assert "promotion" not in next(p for p in me(ivan)["projects"] if p["id"] == str(first))
    assert ivan.post("/api/projects", json={"name": "Третий"}, headers=H).status_code == 403


def test_invisible_project_names(ivan):
    project = me(ivan)["client"]["id"]
    for cp in [0x61C, *range(0x200B, 0x2010), *range(0x202A, 0x202F), *range(0x2066, 0x206A), 0xFEFF]:
        body = {"name": "А" + chr(cp) + "Б"}
        for r in (ivan.post("/api/projects", json=body, headers=H),
                  ivan.patch("/api/projects/" + project, json=body, headers=H)):
            assert r.status_code == 422 and r.json() == {"error": "bad_name"}, hex(cp)


@pytest.mark.parametrize("char", ["\u061c", "\u202e", "\u2067", "\u200b", "\ufeff"])
def test_bad_initial_name(web, gw, db, char):
    gw.info = y.YandexUser("1001", "ivan", "А" + char + "Б")
    response = sign_in(web)
    assert parse_qs(urlparse(response.headers["location"]).query)["auth_error"] == ["bad_name"]
    assert count(db, Client) == 0
