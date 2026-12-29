"""Ссылка, по которой человек без входа в кабинет дает доступ к аналитике одного сайта (Issue #1206).

Сотрудник (web) выпускает ссылку в кабинете, человек (phone) открывает ее в своем браузере. Яндекс и Google поддельные,
запросов наружу нет.
"""
import threading
import time
import uuid
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, project_cookie, sign_in
from sqlalchemy import select, text, update
from sqlalchemy.exc import OperationalError
from test_person_locks import paused_at

from echo_api import access_invites as invites
from echo_api import access_providers as providers
from echo_api import (
    connections,
    crypto,
    deletion_revoke,
    first_collect,
    projects,
    resource_match,
    service_hold,
    site_check,
    site_setup,
)
from echo_api import google_oauth as g
from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.domain_names import shown_host
from echo_api.google_api import ApiError as GoogleApiError
from echo_api.google_api import GoogleApi, get_google_api
from echo_api.google_oauth import get_google_gateway
from echo_api.main import app
from echo_api.models import AppUser, AuditLog, Client, Connection, Membership, Site, SiteProbe, SiteSetup, now
from echo_api.yandex_api import ApiError, get_api

API = "https://api.echo-ai.tech"
H = {"Origin": API}
HOST = "example.org"


class Yandex:
    def __init__(self):
        self.counters = [{"id": 11, "name": "", "site": HOST}, {"id": 12, "name": "Чужой", "site": "other.org"}]
        self.hosts = [{"host_id": "https:example.org:443", "url": "https://example.org", "verified": True},
                      {"host_id": "https:other.org:443", "url": "https://other.org", "verified": True}]
        self.fail, self.hook, self.added = set(), None, []

    def metrika_counters(self, token):
        if self.hook:
            self.hook()
        if "metrika" in self.fail:
            raise ApiError("unavailable")
        return [dict(c) for c in self.counters]

    def webmaster_hosts(self, token):
        if "webmaster" in self.fail:
            raise ApiError("unavailable")
        return [dict(h) for h in self.hosts]

    def webmaster_add_host(self, token, url):
        self.added.append(url)
        return {"host_id": "https:example.org:443"}

    def webmaster_verification(self, token, host_id):
        return {"state": "NONE", "uin": None, "method": None, "fail_reason": None}


class Google:
    """Обмен кода, отзыв и списки ресурсов."""

    def __init__(self):
        self.scope = g.GSC_SCOPE + " " + g.GA4_SCOPE
        self.sites = [{"site_url": "sc-domain:example.org", "verified": True},
                      {"site_url": "https://other.org/", "verified": True}]
        self.props = [{"property_id": "111", "streams": [{"uri": "https://www.example.org"}]},
                      {"property_id": "222", "streams": [{"uri": "https://other.org"}]}]
        self.revoked, self.asked, self.hook = [], [], None

    def exchange_code(self, code, revoke_missing=True):
        assert revoke_missing is False  # у аккаунта могут быть подключены сайты других клиентов
        if self.hook:
            self.hook()
        if not g.complete(self.scope):
            raise y.ScopesMissing("нет прав")
        return y.Tokens("g-access", "g-refresh", 9999999999, self.scope)

    def revoke(self, token):
        self.revoked.append(token)
        return True

    def gsc_sites(self, token):
        self.asked.append("gsc")
        return [dict(s) for s in self.sites]

    def ga4_properties(self, token):
        self.asked.append("ga4")
        return [dict(p) for p in self.props]


@pytest.fixture
def ya(web):
    fake = Yandex()
    app.dependency_overrides[get_api] = lambda: fake
    return fake


@pytest.fixture
def goo(web, monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test")
    fake = Google()
    app.dependency_overrides[get_google_gateway] = lambda: fake
    app.dependency_overrides[get_google_api] = lambda: fake
    return fake


@pytest.fixture
def staff(web, gw):
    """Сотрудник вошел через Яндекс без прав на аналитику: собственное подключение к проекту не создается."""
    gw.scope = "login:info"
    sign_in(web)
    gw.scope = None  # дальше Яндекс выдает все запрошенные права
    gw.info = y.YandexUser("9001", "client", "Клиент")
    return create(web, HOST)


@pytest.fixture
def phone(web):
    return browser()


def browser():
    return TestClient(app, base_url=API, follow_redirects=False)


def create(web, host):
    resp = web.post("/api/projects", json={"name": host, "site_url": host}, headers={"Origin": ORIGIN})
    assert resp.status_code == 201, resp.text
    return {"Origin": ORIGIN, projects.HEADER: resp.json()["id"]}


def issue(web, headers, host=HOST):
    resp = web.post("/api/access-link", headers=headers, json={"domain": host})
    assert resp.status_code == 200, resp.text
    url = urlsplit(resp.json()["url"])
    assert url.path == "/access-link" and not url.query  # секрет только во фрагменте: на сервер и в журналы не уходит
    return url.fragment


def begin(phone, token, provider="yandex", create=False):
    resp = phone.post("/access-link/start", headers=H, json={"token": token, "provider": provider, "create": create})
    assert resp.status_code == 200, resp.text
    return parse_qs(urlsplit(resp.json()["url"]).query)


def back(phone, state, provider="yandex", **params):
    resp = phone.get(f"/auth/{provider}/callback", params={"state": state, **(params or {"code": "c"})})
    return resp


def give(phone, token, provider="yandex", create=False, **params):
    resp = back(phone, begin(phone, token, provider, create)["state"][0], provider, **params)
    assert resp.status_code == 303 and resp.headers["location"] == "/access-link"
    return seen(phone, token)[provider]


@pytest.mark.parametrize("provider", ["yandex", "google"])
def test_return_removes_its_cookie(web, staff, phone, ya, goo, provider):  # noqa: F811
    token = issue(web, staff)
    state = begin(phone, token, provider)["state"][0]
    name = project_cookie(phone.cookies, f"__Host-echo-access-{provider}")
    resp = back(phone, state, provider)
    assert resp.status_code == 303
    assert any(c.startswith(name + '=""') and "Max-Age=0" in c for c in resp.headers.get_list("set-cookie"))


def seen(phone, token):
    resp = phone.post("/access-link/status", headers=H, json={"token": token})
    assert resp.status_code == 200, resp.text
    return resp.json()


def status(web, headers):
    resp = web.get("/api/access-link", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def cid(headers):
    return uuid.UUID(headers[projects.HEADER])


def conn(db, headers, provider="yandex"):
    db.rollback()
    return connections.get(db, cid(headers), provider=provider)


def site(db, headers):
    db.rollback()
    return db.scalar(select(Site).where(Site.client_id == cid(headers)).execution_options(populate_existing=True))


def change(db, *statements):
    for item in statements:
        db.execute(item)
    db.commit()


OK = {"status": "connected", "reason": None}
UNPROVEN = {"status": "connected", "reason": "unproven"}
SAVED = {"status": "missing", "reason": "saved"}


def save_own(db, headers, uid="", provider="yandex"):
    """Сервис подключили кнопкой кабинета, не по ссылке."""
    connections.save_tokens(db, cid(headers), None, uid, y.Tokens("own", "own-r", 9999999999, None), provider=provider)


def lose(db):
    """Сервис отверг доступ: клиент отозвал права у себя."""
    change(db, update(Connection).values(status="needs_action", reason="refresh_rejected"))


def failed(reason):
    return {"status": "failed", "reason": reason}


# ---- кто просит доступ -----------------------------------------------------------------------------------------------

def person(db, **values):
    change(db, update(AppUser).values(**values))


@pytest.mark.parametrize("role", ["admin", "super_admin"])
def test_page_calls_the_asker_staff_only_while_he_is(web, staff, phone, db, role):
    """Роль читается при каждом открытии: после ее снятия или отключения человека страница его сотрудником не зовет."""
    token = issue(web, staff)
    person(db, platform_role=role)
    assert seen(phone, token)["asker"] == {"staff": True}  # ни проекта, ни аккаунта сотрудника клиенту не отдаем
    person(db, disabled_at=now())
    assert seen(phone, token)["asker"] == {"staff": False, "project": HOST, "hint": None}
    person(db, disabled_at=None, platform_role="client")
    assert seen(phone, token)["asker"]["staff"] is False


def test_page_names_the_project_and_masks_the_account(web, staff, phone, db):
    token, owner = issue(web, staff), "Ivan.Petrov@romashka.ru"
    login = db.scalar(select(AppUser.yandex_login))
    person(db, email=owner.lower())
    named = lambda name: (change(db, update(Client).where(Client.id == cid(staff)).values(name=name)),  # noqa: E731
                          seen(phone, token)["asker"])[1]
    hint = "i•••@r•••.ru"
    assert named("Ромашка") == {"staff": False, "project": "Ромашка", "hint": hint}
    assert named("Я" * 200)["project"] == "Я" * 80
    # первый проект назван именем, адресом или логином: такое название раскрыло бы то, что скрывает маска
    person(db, display_name="Иван Петров", yandex_email="petrov-i@ya.ru")
    for same in ("Ivan_Petrov", login.upper(), "почта ivan@old.ru", "иван петров", "Petrov.I"):
        assert named(same) == {"staff": False, "project": None, "hint": hint}, same
    person(db, disabled_at=now())  # отключенного не называем, но и его адрес названием проекта не выдаем
    for same in ("ivan.petrov", login, "Иван Петров"):
        assert named(same) == {"staff": False, "project": None, "hint": None}, same


@pytest.mark.parametrize("issuer_is_staff", [True, False])
def test_page_looks_at_the_one_who_issued_the_link(web, staff, phone, db, issuer_is_staff):
    """В проекте и сотрудник, и клиент: страница говорит о том, кто выпустил ссылку."""
    token = issue(web, staff)
    person(db, platform_role="admin" if issuer_is_staff else "client")
    other = AppUser(email="other@mail.ru", display_name="Другой",
                    platform_role="client" if issuer_is_staff else "admin")
    db.add(other)
    db.flush()
    db.add(Membership(user_id=other.id, client_id=cid(staff), role="member"))
    db.commit()
    assert seen(phone, token)["asker"]["staff"] is issuer_is_staff


def test_page_survives_an_asker_who_is_gone(web, staff, phone, db):
    token = issue(web, staff)
    change(db, update(invites._inv).values(created_by=None))
    assert seen(phone, token)["asker"] == {"staff": False, "project": None, "hint": None}


# ---- ссылка ---------------------------------------------------------------------------------------------------------

def test_one_link_connects_both_services_without_sign_in(web, staff, phone, ya, goo, db):
    token = issue(web, staff)
    assert phone.get("/access-link").status_code == 200
    assert seen(phone, token) == {"domain": HOST, "name": HOST, "held": False,
                                  "asker": {"staff": False, "project": HOST, "hint": "iv•••"},
                                  "google_available": True, "google_ga4": True, "counter_offered": False,
                                  "google_add": False,
                                  "yandex": {"status": "pending", "reason": None}, "yandex_extend": False,
                                  "google": {"status": "pending", "reason": None},
                                  "telegram": {"status": "off"},  # общий бот в этом тесте не настроен
                                  "social": {"offer": ["vk"], "chosen": None, "vk": {"status": "none"}, "dzen": None},
                                  "site": None, "github": None}  # на чем сайт, неизвестно, настройку не запускали
    assert give(phone, token) == OK and give(phone, token, "google") == OK
    row = site(db, staff)
    assert (row.metrika_counter_id, row.webmaster_host_id) == (11, "https:example.org:443")
    assert (row.gsc_site_url, row.ga4_property_id) == ("sc-domain:example.org", "111")
    for provider in invites.PROVIDERS:
        got = conn(db, staff, provider)
        assert got.status == "active" and got.delegated_domain == HOST and got.write_consent_at is None
        assert phone.post("/access-link/start", headers=H,
                          json={"token": token, "provider": provider}).json() == {"error": "step_done"}
    got = status(web, staff)
    assert got["active"] and got["yandex"] == got["google"] == "connected"
    assert phone.get("/api/me").status_code == 401  # вход человеку не выдан
    assert not any("session" in name for name in phone.cookies)
    seen_by_staff = web.get("/api/me", headers=staff).json()["connections"]
    assert [c["delegated"] for c in seen_by_staff] == [True, True]


def test_asked_rights_are_the_usual_ones(web, staff, phone, ya, goo):
    token = issue(web, staff)
    asked = begin(phone, token)
    assert asked["scope"] == [" ".join(y.SCOPES)] and asked["redirect_uri"] == [y.REDIRECT_URI]
    asked = begin(phone, token, "google")
    assert asked["scope"][0].split() == [g.GSC_SCOPE, g.GA4_SCOPE]  # ни почты, ни личности
    assert asked["access_type"] == ["offline"] and asked["include_granted_scopes"] == ["false"]


def allow_counter(phone, token, **over):
    """Нажатие «Подключить и добавить недостающее»: адрес Яндекса."""
    resp = phone.post("/access-link/start", headers=H, json={
        "token": token, "provider": "yandex", "create": True, "counter": True, **over})
    assert resp.status_code == 200, resp.text
    return resp.json()["url"]


@pytest.mark.parametrize("switch, create, counter, asked", [
    ("on", True, True, True),
    ("on", True, False, False),   # страница открыта до включения: слов про счетчик человек не видел
    ("on", False, True, False),   # «Только чтение»
    ("off", True, True, False),   # права в приложении Яндекса нет: иначе invalid_scope у всех
])
def test_counter_right_is_asked_and_recorded_only_with_its_words(web, staff, phone, ya, gw, db, monkeypatch, switch,
                                                                  create, counter, asked):
    """Полная выдача: Яндекс scope не присылает, и право записано, только если его просили."""
    monkeypatch.setenv("ECHO_METRIKA_WRITE", switch)
    token = issue(web, staff)
    assert seen(phone, token)["counter_offered"] is (switch == "on")
    url = allow_counter(phone, token, create=create, counter=counter)
    query = parse_qs(urlsplit(url).query)
    assert query["scope"] == [" ".join(y.SCOPES)]  # обязательный набор прежний
    assert ("optional_scope" in url) is asked and query.get("optional_scope", [y.WRITE_SCOPE]) == [y.WRITE_SCOPE]
    gw.scope = None
    back(phone, query["state"][0])
    got = conn(db, staff)
    assert got.status == "active" and (y.WRITE_SCOPE in got.scopes.split()) is asked
    assert (got.write_consent_at is not None) is create
    detail = db.scalar(select(AuditLog.detail).where(AuditLog.action == "access.callback"))
    assert (detail["create_allowed"], detail["counter"]) == (create, asked)


def test_unticked_counter_right_does_not_break_the_connection(web, staff, phone, ya, gw, db, monkeypatch):
    monkeypatch.setenv("ECHO_METRIKA_WRITE", "on")
    gw.scope = " ".join(y.SCOPES)  # выдано меньше, чем просили: Яндекс перечисляет выданное
    token = issue(web, staff)
    back(phone, parse_qs(urlsplit(allow_counter(phone, token)).query)["state"][0])
    assert seen(phone, token)["yandex"] == OK and y.WRITE_SCOPE not in conn(db, staff).scopes.split()


def test_counter_mark_of_the_state_cannot_be_added(web, staff, phone, ya, db, monkeypatch):
    monkeypatch.setenv("ECHO_METRIKA_WRITE", "on")
    token = issue(web, staff)
    state = begin(phone, token, create=True)["state"][0]
    back(phone, state + invites.COUNTER_MARK)
    assert conn(db, staff) is None and seen(phone, token)["yandex"]["status"] == "waiting"


def test_database_and_journal_keep_no_secret(web, staff, phone, ya, db):
    token = issue(web, staff)
    state = begin(phone, token)["state"][0]
    rows = str(db.execute(text("SELECT row_to_json(i)::text || row_to_json(p)::text FROM access_invite i "
                               "JOIN access_invite_provider p ON p.invite_id = i.id")).all())
    back(phone, state)
    journal = str([(a.action, a.object_id, a.detail) for a in db.scalars(select(AuditLog))])
    for secret in (token, state, "REFRESH-TOKEN-456"):
        assert secret not in rows and secret not in journal
    assert "access.issue" in journal and "'result': 'connected'" in journal


def test_state_belongs_to_one_browser_one_service_and_one_return(web, staff, phone, ya, goo, db):
    token = issue(web, staff)
    state = begin(phone, token)["state"][0]
    begin(browser(), token, "google")
    forged = browser()
    forged.cookies.set(project_cookie(phone.cookies, "__Host-echo-access-yandex"), "другой браузер".encode().hex(),
                       domain="api.echo-ai.tech")
    for other in (web, browser(), forged):
        back(other, state)
    back(phone, state, "google")
    assert conn(db, staff) is None and conn(db, staff, "google") is None
    assert back(phone, state).status_code == 303
    assert seen(phone, token)["yandex"] == OK
    change(db, text("UPDATE access_invite_provider SET status = 'waiting'"))
    ya.counters = []
    back(phone, state)  # повтор того же возврата ничего не делает
    db.rollback()
    assert db.scalar(text("SELECT status FROM access_invite_provider WHERE provider = 'yandex'")) == "waiting"


def test_new_start_replaces_the_previous_one(web, staff, phone, ya, db):
    token = issue(web, staff)
    first = begin(phone, token)["state"][0]
    second = begin(phone, token)["state"][0]
    back(phone, first)
    assert conn(db, staff) is None
    back(phone, second)
    assert conn(db, staff).status == "active"


def test_state_expires_in_ten_minutes(web, staff, phone, ya, db, monkeypatch):
    token = issue(web, staff)
    state = begin(phone, token)["state"][0]
    clock = now() + timedelta(seconds=601)
    monkeypatch.setattr(invites, "_now", lambda: clock)
    back(phone, state)
    assert conn(db, staff) is None


def test_link_expires_in_seven_days(web, staff, phone, monkeypatch):
    token = issue(web, staff)
    start = now()
    monkeypatch.setattr(invites, "_now", lambda: start + timedelta(days=6, hours=23))
    assert seen(phone, token)["domain"] == HOST
    monkeypatch.setattr(invites, "_now", lambda: start + timedelta(days=7, seconds=5))
    assert phone.post("/access-link/status", headers=H, json={"token": token}).status_code == 410
    assert status(web, staff)["active"] is False


def test_reissue_and_revoke_stop_the_old_link(web, staff, phone, ya, db):
    old = issue(web, staff)
    state = begin(phone, old)["state"][0]
    new = issue(web, staff)
    back(phone, state)
    assert conn(db, staff) is None
    for path, body in (("status", {}), ("start", {"provider": "yandex"}), ("skip", {"provider": "yandex"})):
        assert phone.post("/access-link/" + path, headers=H, json={"token": old, **body}).status_code == 410
    assert give(phone, new) == OK
    resp = web.post("/api/access-link/revoke", headers=staff, json={"domain": HOST})
    assert resp.status_code == 200 and resp.json()["active"] is False
    assert phone.post("/access-link/status", headers=H, json={"token": new}).status_code == 410
    assert conn(db, staff).status == "active"  # отзыв ссылки не отключает подключенное


def test_action_is_tied_to_the_link_on_the_screen(web, staff, phone, db):
    """Другое окно уже заменило ссылку: отзыв и перевыпуск с прежнего экрана новую не трогают."""
    issue(web, staff)
    first = status(web, staff)["id"]
    new = issue(web, staff)
    second = status(web, staff)["id"]
    assert first and second and first != second
    alive = lambda: phone.post("/access-link/status", headers=H, json={"token": new}).status_code  # noqa: E731
    for path in ("", "/revoke"):
        for old in (first, None):  # null: на экране ссылки не было
            resp = web.post("/api/access-link" + path, headers=staff, json={"domain": HOST, "link": old})
            assert (resp.status_code, resp.json()) == (409, {"error": "link_changed"})
            assert alive() == 200
        assert web.post("/api/access-link" + path, headers=staff,
                        json={"domain": HOST, "link": "x"}).status_code == 422
    resp = web.post("/api/access-link/revoke", headers=staff, json={"domain": HOST, "link": second})
    assert resp.status_code == 200 and resp.json()["id"] is None and alive() == 410
    # ссылка с экрана уже кончилась: новой никто не лишается, выпуск проходит
    resp = web.post("/api/access-link", headers=staff, json={"domain": HOST, "link": first})
    assert resp.status_code == 200 and resp.json()["id"] not in (None, first, second)


def test_staff_sees_that_google_is_off(web, staff, phone, goo, monkeypatch):
    token = issue(web, staff)
    assert status(web, staff)["google_available"] is seen(phone, token)["google_available"] is True
    monkeypatch.setattr(g, "configured", lambda: False)
    assert status(web, staff)["google_available"] is seen(phone, token)["google_available"] is False


def test_cyrillic_domain_is_shown_in_letters(web, staff, phone):
    headers = create(web, "окна.рф")
    got = seen(phone, issue(web, headers, "xn--80atjc.xn--p1ai"))
    assert (got["domain"], got["name"]) == ("xn--80atjc.xn--p1ai", "окна.рф")
    assert shown_host("localhost") == "localhost"


def test_link_stops_when_the_site_domain_changes(web, staff, phone):
    token = issue(web, staff)
    assert web.put("/api/site", headers=staff, json={"url": "other.org"}).status_code == 200
    for path, body in (("status", {}), ("start", {"provider": "yandex"}), ("skip", {"provider": "yandex"})):
        assert phone.post("/access-link/" + path, headers=H, json={"token": token, **body}).status_code == 410
    assert status(web, staff)["domain"] == "other.org" and status(web, staff)["active"] is False


def test_skip_and_change_of_mind(web, staff, phone, ya):
    token = issue(web, staff)
    resp = phone.post("/access-link/skip", headers=H, json={"token": token, "provider": "google"})
    assert resp.json()["google"]["status"] == "skipped"
    assert status(web, staff)["google"] == "skipped"
    assert give(phone, token) == OK
    resp = phone.post("/access-link/skip", headers=H, json={"token": token, "provider": "yandex"})
    assert (resp.status_code, resp.json()) == (409, {"error": "step_done"})


def test_guards_of_public_and_cabinet_routes(web, staff, phone):
    token = issue(web, staff)
    for path in ("status", "start", "skip"):  # чужая страница не выполнит действие
        body = {"token": token, "provider": "yandex"} if path != "status" else {"token": token}
        assert phone.post("/access-link/" + path, json=body).status_code == 403
        assert phone.post("/access-link/" + path, headers={"Origin": ORIGIN}, json=body).status_code == 403
    assert phone.get("/api/access-link").status_code == 401
    bare = {"Origin": ORIGIN}  # без проекта вкладки: выбор мог смениться в другой вкладке
    assert web.get("/api/access-link", headers=bare).status_code == 409
    for path in ("", "/revoke"):  # у человека два проекта: запись без проекта вкладки отклоняет общее правило (1261)
        resp = web.post("/api/access-link" + path, headers=bare, json={"domain": HOST})
        assert resp.status_code == 400 and resp.json() == {"error": "project_required"}
    for value in ("other.org", "exa mple", "a" * 200):
        resp = web.post("/api/access-link", headers=staff, json={"domain": value})
        assert resp.status_code == 409 and resp.json() == {"error": "site_changed"}


def test_projects_do_not_see_each_other(web, staff, phone, ya, db):
    second = create(web, "second.org")
    token = issue(web, staff)
    assert status(web, second)["active"] is False
    assert web.post("/api/access-link/revoke", headers=second, json={"domain": HOST}).status_code == 409
    assert give(phone, token) == OK
    assert conn(db, second) is None and site(db, second).metrika_counter_id is None
    assert status(web, second)["yandex"] == "missing"


def test_no_link_while_the_service_is_stopped(web, staff, monkeypatch):
    monkeypatch.setattr(service_hold, "is_held", lambda *a: True)
    resp = web.post("/api/access-link", headers=staff, json={"domain": HOST})
    assert resp.status_code == 409 and resp.json() == {"error": "service_hold"}


@pytest.mark.parametrize("how", ["suspended", "closed", "site_off"])
@pytest.mark.parametrize("provider", ["yandex", "google"])
def test_stopped_project_does_not_send_the_client_to_a_service(web, staff, phone, ya, goo, db, how, provider):
    """Раунд 13, п. 9: доступ не сохранился бы. Страница узнает об остановке до ухода; сняли ее, и ссылка работает."""
    token = issue(web, staff)
    values = {"site_off_at": now()} if how == "site_off" else {"status": how}
    assert seen(phone, token)["held"] is False
    change(db, update(Client).where(Client.id == cid(staff)).values(**values))
    shown = seen(phone, token)
    assert shown["held"] is True and shown["site"] is None
    resp = press(phone, token, provider=provider)
    assert (resp.status_code, resp.json()) == (409, {"error": "service_hold"})
    resp = press(phone, token, "skip", provider)  # раунд 14, п. 16: и пропуск из старой вкладки не записан
    assert (resp.status_code, resp.json()) == (409, {"error": "service_hold"})
    assert seen(phone, token)[provider]["status"] == "pending"  # вход не начат
    change(db, update(Client).where(Client.id == cid(staff)).values(status="active", site_off_at=None))
    give(phone, token, provider)
    assert seen(phone, token)[provider]["status"] == "connected"


# ---- что берем из аккаунта ------------------------------------------------------------------------------------------

def test_nothing_about_the_site_saves_nothing(web, staff, phone, ya, goo, db):
    ya.counters, ya.hosts = ya.counters[1:], ya.hosts[1:]
    goo.sites, goo.props = goo.sites[1:], goo.props[1:]
    token = issue(web, staff)
    for provider in invites.PROVIDERS:
        assert give(phone, token, provider) == {"status": "missing", "reason": None}
        assert conn(db, staff, provider) is None
    assert status(web, staff)["yandex"] == "missing"


def test_consent_to_create_keeps_access_without_resources(web, staff, phone, ya, goo, db):
    ya.counters, ya.hosts = [], []
    token = issue(web, staff)
    assert give(phone, token, create=True) == UNPROVEN
    got = conn(db, staff)
    assert got.write_consent_at is not None and got.delegated_domain == HOST
    assert status(web, staff)["reasons"]["yandex"] == "unproven"  # сотрудник видит это до добавления сайта
    assert web.post("/api/site/webmaster/add", headers=staff).status_code == 200 and ya.added == ["https://example.org"]
    assert status(web, staff)["yandex"] == "connected" and status(web, staff)["reasons"]["yandex"] is None
    goo.sites, goo.props = [], []
    assert give(phone, token, "google", create=True)["status"] == "missing"  # в Google ничего не создаем


def test_read_only_access_never_writes(web, staff, phone, ya):
    ya.hosts = []
    assert give(phone, issue(web, staff)) == UNPROVEN
    resp = web.post("/api/site/webmaster/add", headers=staff)
    assert resp.status_code == 403 and resp.json() == {"error": "write_consent_required"}
    assert ya.added == []


def test_read_only_access_never_starts_verification(web, staff, phone, ya, db):
    assert give(phone, issue(web, staff)) == OK
    resp = web.post("/api/site/webmaster/verify", headers=staff, json={"method": "DNS"})
    assert resp.status_code == 403 and resp.json() == {"error": "write_consent_required"}


@pytest.mark.parametrize("installed, expected", [(None, None), (["13"], 13), (["99"], None)])
def test_several_counters(web, staff, phone, ya, db, installed, expected):
    """Счетчиков сайта несколько: берем тот, что стоит на сайте. Непонятно, какой нужен: выбирает сотрудник."""
    ya.counters += [{"id": 13, "name": "", "site": "www.example.org"}]
    token = issue(web, staff)
    if installed:
        change(db, SiteProbe.__table__.delete())
        view = {"status": "ok", "url": "https://example.org", "counters": {"status": "found", "ids": installed}}
        db.add(SiteProbe(client_id=cid(staff), host=HOST, result=view, result_at=now()))
        db.commit()
    assert give(phone, token) == OK
    assert site(db, staff).metrika_counter_id == expected


def gap(*names, reason=None, skipped=False):
    return {**OK, "reason": reason, "gap": list(names), "gap_skipped": skipped}


def test_partial_google_consent(web, staff, phone, goo, db):
    """Клиент снял одну отметку: доступ работает, недостающее право просят по той же ссылке, согласие его добавляет."""
    goo.scope = g.GSC_SCOPE
    token = issue(web, staff)
    assert give(phone, token, "google") == gap("ga4")
    assert goo.asked == ["gsc"] and site(db, staff).ga4_property_id is None
    seen_by_staff = status(web, staff)
    assert (seen_by_staff["google"], seen_by_staff["google_gap"]) == ("connected", ["ga4"])
    assert not seen_by_staff["google_gap_skipped"] and not seen_by_staff["google_missing"]
    goo.scope = g.GSC_SCOPE + " " + g.GA4_SCOPE
    assert give(phone, token, "google") == OK
    assert (site(db, staff).gsc_site_url, site(db, staff).ga4_property_id) == ("sc-domain:example.org", "111")
    assert status(web, staff)["google_gap"] == []
    resp = phone.post("/access-link/start", headers=H, json={"token": token, "provider": "google", "create": False})
    assert (resp.status_code, resp.json()) == (409, {"error": "step_done"})  # живой доступ больше не меняем


def test_missing_search_console_right_is_asked(web, staff, phone, goo, db):
    goo.scope = g.GA4_SCOPE
    token = issue(web, staff)
    assert give(phone, token, "google")["gap"] == ["gsc"]
    goo.scope = g.GSC_SCOPE + " " + g.GA4_SCOPE
    assert give(phone, issue(web, staff), "google") == OK  # и по новой ссылке тоже
    assert site(db, staff).gsc_site_url == "sc-domain:example.org"


def test_missing_right_can_be_skipped(web, staff, phone, goo, db):
    goo.scope = g.GSC_SCOPE
    token = issue(web, staff)
    give(phone, token, "google")
    resp = phone.post("/access-link/skip", headers=H, json={"token": token, "provider": "google"})
    assert resp.status_code == 200 and resp.json()["google"] == gap("ga4", skipped=True)
    got = status(web, staff)
    assert (got["google"], got["google_gap"], got["google_gap_skipped"]) == ("connected", ["ga4"], True)
    assert conn(db, staff, "google").status == "active"
    goo.scope = g.GSC_SCOPE + " " + g.GA4_SCOPE
    assert give(phone, token, "google") == OK  # передумал


@pytest.mark.parametrize("case, reason", [("denied", "denied"), ("same", "scopes"), ("swap", "scopes"),
                                          ("foreign", "other_account"), ("empty", "other_account")])
def test_failed_top_up_keeps_the_working_access(web, staff, phone, goo, db, case, reason):
    """Дозапрос не удался или вошли в другой аккаунт: прежний доступ и выбор целы."""
    goo.scope = g.GSC_SCOPE
    token = issue(web, staff)
    give(phone, token, "google")
    before, params = conn(db, staff, "google").refresh_token_enc, {}
    goo.scope = {"same": g.GSC_SCOPE, "swap": g.GA4_SCOPE}.get(case, g.GSC_SCOPE + " " + g.GA4_SCOPE)
    if case == "denied":
        params = {"error": "access_denied"}
    if case == "foreign":  # к сайту доступ есть, а выбранного ресурса не видно: это другой аккаунт
        goo.sites = [{"site_url": "https://example.org/", "verified": True}]
    if case == "empty":
        goo.sites, goo.props = [], []
    assert give(phone, token, "google", **params) == gap("ga4", reason=reason)
    assert conn(db, staff, "google").refresh_token_enc == before
    assert site(db, staff).gsc_site_url == "sc-domain:example.org" and site(db, staff).ga4_property_id is None
    got = status(web, staff)
    assert (got["google"], got["google_gap"]) == ("connected", ["ga4"])


def test_unconnected_account_does_not_take_over_the_partial_access(web, staff, phone, goo, db):
    """Выбора в проекте нет, у нового аккаунта прав больше, но с сайтом он не связан: адрес в GA4 пишут руками."""
    goo.scope = g.GSC_SCOPE
    token = issue(web, staff)
    give(phone, token, "google")
    change(db, update(Site).where(Site.client_id == cid(staff)).values(gsc_site_url=None))
    before = conn(db, staff, "google").refresh_token_enc
    goo.scope, goo.sites = g.GSC_SCOPE + " " + g.GA4_SCOPE, []
    assert give(phone, token, "google") == gap("ga4", reason="other_account")
    assert conn(db, staff, "google").refresh_token_enc == before and site(db, staff).ga4_property_id is None


def test_refused_top_up_keeps_the_warning_about_the_account(web, staff, phone, goo, db):
    goo.scope, goo.sites = g.GA4_SCOPE, []
    token = issue(web, staff)
    assert give(phone, token, "google") == gap("gsc", reason="unproven")
    assert give(phone, token, "google", error="access_denied") == gap("gsc", reason="unproven_kept")
    assert status(web, staff)["reasons"]["google"] == "unproven"
    phone.post("/access-link/skip", headers=H, json={"token": token, "provider": "google"})
    assert status(web, staff)["reasons"]["google"] == "unproven"


@pytest.mark.parametrize("sites", [[], [{"site_url": "https://example.org/", "verified": True}]])
def test_lost_access_given_again_keeps_the_warning(web, staff, phone, goo, db, sites):
    """Доступ пропал и дан заново по третьей ссылке: GA4 выбран из этого же аккаунта и сам себя не доказывает."""
    goo.sites = []
    assert give(phone, issue(web, staff), "google") == UNPROVEN
    change(db, update(Connection).values(status="needs_action", reason="refresh_rejected"))
    issue(web, staff)  # эту ссылку клиент не открыл
    token, goo.sites = issue(web, staff), sites
    assert give(phone, token, "google") == (OK if sites else UNPROVEN)
    assert status(web, staff)["reasons"]["google"] == (None if sites else "unproven")
    change(db, update(Connection).values(status="needs_action", reason="refresh_rejected"))
    goo.sites = []  # сомнение, снятое доказательством, не возвращается
    assert give(phone, issue(web, staff), "google") == (OK if sites else UNPROVEN)


@pytest.mark.parametrize("sites", [[], [{"site_url": "https://example.org/", "verified": True}]])
def test_top_up_lifts_the_warning_only_with_a_new_proof(web, staff, phone, goo, db, sites):
    """GA4 выбран по этому же непроверенному доступу: сам себя он не доказывает, подтвержденный Search Console может."""
    goo.scope, goo.sites = g.GA4_SCOPE, []
    token = issue(web, staff)
    assert give(phone, token, "google") == gap("gsc", reason="unproven")
    assert site(db, staff).ga4_property_id == "111"
    goo.scope, goo.sites = g.GSC_SCOPE + " " + g.GA4_SCOPE, sites
    want = None if sites else "unproven"
    assert give(phone, token, "google")["reason"] == want
    assert status(web, staff)["reasons"]["google"] == want
    issue(web, staff)  # с новой ссылкой не пропадает и не появляется
    assert status(web, staff)["reasons"]["google"] == want


def test_unread_list_does_not_replace_the_partial_access(web, staff, phone, goo, db, monkeypatch):
    goo.scope = g.GSC_SCOPE
    token = issue(web, staff)
    give(phone, token, "google")
    before = conn(db, staff, "google").refresh_token_enc
    goo.scope = g.GSC_SCOPE + " " + g.GA4_SCOPE

    def broken(token):
        raise ApiError("unavailable")
    monkeypatch.setattr(goo, "ga4_properties", broken)
    assert give(phone, token, "google") == gap("ga4", reason="unavailable")
    assert conn(db, staff, "google").refresh_token_enc == before


def test_own_partial_google_is_not_asked_of_the_client(web, staff, phone, goo, db):
    """Сотрудник подключил Google сам: просить недостающее право у клиента не о чем."""
    connections.save_tokens(db, cid(staff), None, "", y.Tokens("own", "own-r", 9999999999, g.GSC_SCOPE),
                            provider="google")
    db.commit()
    token = issue(web, staff)
    assert seen(phone, token)["google"] == OK and status(web, staff)["google_gap"] == []
    resp = phone.post("/access-link/skip", headers=H, json={"token": token, "provider": "google"})
    assert (resp.status_code, resp.json()) == (409, {"error": "step_done"})


def test_hidden_search_console_is_not_an_absent_site(web, staff, phone, goo, db):
    """Отметку Search Console сняли: сайт там может быть, «сайта нет в Google» говорить нельзя."""
    goo.scope, goo.props = g.GA4_SCOPE, []
    token = issue(web, staff)
    assert give(phone, token, "google") == failed("scopes")
    assert status(web, staff)["google_missing"] is False and goo.asked == ["ga4"]
    goo.scope, goo.sites = g.GSC_SCOPE, []
    assert give(phone, token, "google") == {"status": "missing", "reason": None}  # GA4 необязателен


@pytest.mark.parametrize("how", ["denied", "left"])
def test_loss_after_a_failed_top_up_is_seen(web, staff, phone, goo, db, how):
    goo.scope = g.GSC_SCOPE
    token = issue(web, staff)
    give(phone, token, "google")
    if how == "denied":
        give(phone, token, "google", error="access_denied")
    else:
        begin(phone, token, "google")  # ушел на страницу Google и не вернулся
    change(db, update(Connection).values(status="needs_action", reason="refresh_rejected"))
    got = status(web, staff)
    assert (got["google"], got["reasons"]["google"]) == ("lost", None)


def test_successful_top_up_clears_the_former_refusal(web, staff, phone, goo, db):
    goo.scope = g.GSC_SCOPE
    token = issue(web, staff)
    give(phone, token, "google")
    give(phone, token, "google", error="access_denied")
    goo.scope = g.GSC_SCOPE + " " + g.GA4_SCOPE
    assert give(phone, token, "google") == OK and status(web, staff)["reasons"]["google"] is None


def test_staff_learns_that_the_site_is_not_in_google(web, staff, phone, goo, db):
    assert status(web, staff)["google_missing"] is False  # ссылки еще не было
    token = issue(web, staff)
    assert status(web, staff)["google_missing"] is False  # клиент еще не ответил
    goo.sites, goo.props = [], []
    assert give(phone, token, "google") == {"status": "missing", "reason": None}
    assert status(web, staff)["google_missing"] is True
    web.post("/api/access-link/revoke", headers=staff, json={"domain": HOST})
    assert status(web, staff)["google_missing"] is True  # срок ссылки ответа клиента не отменяет


def test_parent_domain_property_is_not_ours(web, phone, gw, staff, goo, db):
    sub = create(web, "blog.example.org")
    assert give(phone, issue(web, sub, "blog.example.org"), "google")["status"] == "missing"
    goo.sites.append({"site_url": "https://blog.example.org/", "verified": True})
    assert give(phone, issue(web, sub, "blog.example.org"), "google") == OK
    assert site(db, sub).gsc_site_url == "https://blog.example.org/"
    resp = web.put("/api/site/google", headers=sub, json={"gsc_site_url": "sc-domain:example.org"})
    assert resp.status_code == 422 and resp.json() == {"error": "host_mismatch"}
    own = {"gsc_site_url": "https://blog.example.org/"}
    change(db, update(Connection).values(delegated_domain="old.example.org"), update(Site).values(gsc_site_url=None))
    assert web.put("/api/site/google", headers=sub, json=own).status_code == 422  # доступ дан для другого домена
    change(db, update(Connection).values(delegated_domain=None))  # обычному подключению свойство домена подходит
    resp = web.put("/api/site/google", headers=sub, json={"gsc_site_url": "sc-domain:example.org"})
    assert resp.status_code == 200


def test_mixed_ga4_property_is_not_ours(web, staff, phone, goo, db):
    goo.props = [{"property_id": "111", "streams": [{"uri": "https://example.org"}, {"uri": "https://other.org"}]}]
    assert give(phone, issue(web, staff), "google") == OK
    assert site(db, staff).ga4_property_id is None
    resp = web.put("/api/site/google", headers=staff, json={"ga4_property_id": "111"})
    assert resp.status_code == 422 and resp.json() == {"error": "resource_mismatch"}


def test_staff_sees_only_this_site_of_the_account(web, staff, phone, ya, goo, db):
    ya.counters[1]["mirrors"] = [HOST]  # по зеркалу подходит, но основной адрес другой компании
    token = issue(web, staff)
    give(phone, token), give(phone, token, "google")
    got = web.post("/api/connections/yandex/discover", headers=staff).json()
    assert [c["id"] for c in got["metrika"]["items"]] in ([11], ["11"]) and "other.org" not in str(got)
    got = web.post("/api/connections/google/discover", headers=staff).json()
    assert "other.org" not in str(got) and len(got["search_console"]["items"]) == 1
    resp = web.put("/api/site", headers=staff, json={"url": HOST, "metrika_counter_id": "12"})
    assert resp.status_code == 422 and resp.json() == {"error": "resource_mismatch"}


# ---- отказы и сбои --------------------------------------------------------------------------------------------------

def test_reasons_for_the_person(web, staff, phone, ya, goo, gw, db):
    token = issue(web, staff)
    assert give(phone, token, error="access_denied") == failed("denied")
    gw.scope = "login:info"
    assert give(phone, token) == failed("scopes")
    gw.scope = None
    ya.fail = {"metrika", "webmaster"}
    assert give(phone, token) == give(phone, token, create=True) == failed("unavailable")
    ya.fail, ya.counters = {"webmaster"}, []  # половина ответа не доказывает, что сайта в аккаунте нет
    assert give(phone, token) == failed("unavailable")
    goo.scope = ""
    assert give(phone, token, "google") == failed("scopes")
    assert conn(db, staff) is None and conn(db, staff, "google") is None
    got = status(web, staff)
    assert got["yandex"] == "failed" and got["reasons"] == {"yandex": "unavailable", "google": "scopes"}


def test_unexpected_error_saves_nothing_and_leaks_nothing(web, staff, phone, ya, db, monkeypatch, caplog):
    def boom(*a, **k):
        raise ValueError("SECRET-ACCESS-TOKEN-123")

    monkeypatch.setattr(providers.lead_goals, "reset_on_counter_change", boom)  # после записи токенов
    assert give(phone, issue(web, staff)) == failed("unavailable")
    assert conn(db, staff) is None and site(db, staff).metrika_counter_id is None
    assert "ValueError" in caplog.text and "SECRET-ACCESS" not in caplog.text


@pytest.mark.parametrize("what", ["domain", "revoked", "member", "disabled", "hold", "role"])
def test_changes_while_the_service_answers(web, staff, phone, ya, db, monkeypatch, what):
    """Пока Яндекс отвечал, условия изменились: доступ не сохраняется."""
    token = issue(web, staff)

    def during():
        owned = Membership.client_id == cid(staff)
        with session_factory()() as other:
            if what == "domain":
                other.execute(update(Site).where(Site.client_id == cid(staff)).values(url="https://other.org"))
            elif what == "revoked":
                invites.revoke(other, cid(staff))
            elif what == "member":
                other.execute(Membership.__table__.delete().where(owned))
            elif what == "role":
                other.execute(update(Membership).where(owned).values(role="member"))
            elif what == "disabled":
                other.execute(update(AppUser).values(disabled_at=now()))
            other.commit()
        if what == "hold":
            monkeypatch.setattr(service_hold, "is_held", lambda *a: True)

    ya.hook = during
    back(phone, begin(phone, token)["state"][0])
    assert conn(db, staff) is None and site(db, staff).metrika_counter_id is None


# ---- раунд 6 (#1206): шаг ссылки против настоящего состояния доступа ------------------------------------------------

LOST, OFF = {"status": "lost", "reason": None}, {"status": "off", "reason": None}


def press(phone, token, path="start", provider="yandex", **more):
    return phone.post("/access-link/" + path, headers=H, json={"token": token, "provider": provider, **more})


def later(monkeypatch, **delta):
    clock = now() + timedelta(**delta)
    monkeypatch.setattr(invites, "_now", lambda: clock)


def test_lost_access_is_not_ready_and_returns_by_the_same_link(web, staff, phone, ya, goo, db):
    token = issue(web, staff)
    assert give(phone, token) == OK and give(phone, token, "google") == OK
    lose(db)
    got = seen(phone, token)
    assert (got["yandex"], got["google"]) == (LOST, LOST)
    assert (status(web, staff)["yandex"], status(web, staff)["reasons"]["yandex"]) == ("lost", None)
    assert give(phone, token) == OK and seen(phone, token)["google"] == LOST  # возвращаем только затронутый сервис
    assert conn(db, staff).status == "active" and conn(db, staff, "google").status == "needs_action"


def test_explicit_disconnect_is_not_undone_by_the_old_link(web, staff, phone, ya, goo, db):
    token = issue(web, staff)
    assert give(phone, token) == OK and give(phone, token, "google") == OK
    for provider in invites.PROVIDERS:
        assert web.delete("/api/connections/" + provider, headers=staff).status_code in (200, 204)
        assert seen(phone, token)[provider] == OFF
        for path in ("start", "skip"):
            resp = press(phone, token, path, provider)
            assert (resp.status_code, resp.json()) == (409, {"error": "disconnected"})
    got = status(web, staff)
    assert got["yandex"] == "lost" and got["reasons"] == {"yandex": "disconnected", "google": "disconnected"}
    assert give(phone, issue(web, staff)) == OK  # новая ссылка возвращает


def test_disconnect_during_the_login_wins(web, staff, phone, ya, db):
    """Клиент возвращает потерянный доступ, а сотрудник тем временем отключил сервис."""
    token = issue(web, staff)
    assert give(phone, token) == OK
    lose(db)
    state = begin(phone, token)["state"][0]
    assert web.delete("/api/connections/yandex", headers=staff).status_code in (200, 204)
    back(phone, state)
    assert conn(db, staff).status == "revoked" and seen(phone, token)["yandex"] == OFF
    assert press(phone, token).json() == {"error": "disconnected"}
    assert status(web, staff)["reasons"]["yandex"] == "disconnected"


def test_new_link_does_not_ask_for_a_working_yandex(web, staff, phone, ya, goo, db):
    assert give(phone, issue(web, staff), create=True) == OK
    consent = conn(db, staff).write_consent_at
    assert consent is not None
    token = issue(web, staff)
    got = seen(phone, token)
    assert got["yandex"] == OK and got["google"]["status"] == "pending" and got["yandex_extend"] is False
    assert invites.statuses(db, cid(staff))["steps"]["yandex"]["status"] == "connected"  # и «Мои сайты» его не ждут
    resp = press(phone, token, create=False)  # «только чтение» разрешения не снимет
    assert (resp.status_code, resp.json()) == (409, {"error": "step_done"})
    assert conn(db, staff).write_consent_at == consent


def test_read_only_client_can_add_the_permission(web, staff, phone, ya, gw, db):
    ya.hosts = []
    probe(db, staff, counters=["11"])
    token = issue(web, staff)
    assert give(phone, token) == OK and seen(phone, token)["yandex_extend"] is True
    assert press(phone, token).status_code == 409  # без разрешения создавать повторять нечего
    # отказ на странице Яндекса работающий доступ не портит
    back(phone, begin(phone, token, create=True)["state"][0], error="access_denied")
    assert seen(phone, token)["yandex"] == {**OK, "tried": "denied"} and conn(db, staff).status == "active"
    assert status(web, staff)["yandex"] == "connected"
    assert give(phone, token, create=True) == OK
    assert conn(db, staff).write_consent_at is not None and seen(phone, token)["yandex_extend"] is False


def test_new_link_asks_a_read_only_client_for_the_permission(web, staff, phone, ya, db):
    """Дарья дала новую ссылку ради разрешения: шаг ждет ответа, доступ при этом работает и отказ его не снимает."""
    token = issue(web, staff)
    assert give(phone, token) == OK
    change(db, update(Site).values(wm_state="NONE"))
    assert "ask" not in seen(phone, token)["yandex"]  # по прежней ссылке клиент уже ответил
    token = issue(web, staff)
    assert seen(phone, token)["yandex"] == {**OK, "ask": True}
    assert status(web, staff)["yandex"] == "connected"
    assert press(phone, token, create=False).status_code == 409
    assert press(phone, token, "skip").json()["yandex"] == OK
    assert conn(db, staff).status == "active" and press(phone, token, "skip").status_code == 409
    token = issue(web, staff)
    assert give(phone, token, create=True) == OK and conn(db, staff).write_consent_at is not None


def test_disconnect_after_an_unfinished_login_stays(web, staff, phone, ya, db):
    """Вход начали, бросили, сотрудник отключил сервис: второе нажатие по той же ссылке его не возобновит."""
    token = issue(web, staff)
    assert give(phone, token) == OK
    lose(db)
    begin(phone, token)
    assert web.delete("/api/connections/yandex", headers=staff).status_code in (200, 204)
    assert seen(phone, token)["yandex"] == OFF
    assert press(phone, token).json() == {"error": "disconnected"}


def test_extension_is_offered_only_when_something_is_missing(web, staff, phone, ya, db, monkeypatch):
    token = issue(web, staff)
    assert give(phone, token) == OK and seen(phone, token)["yandex_extend"] is False
    change(db, update(Site).values(wm_state="NONE"))
    assert seen(phone, token)["yandex_extend"] is True
    # настройка идет: просим ровно то, чего ждет она, даже если разрешение было, а права у Яндекса не хватило
    real, needs = site_setup.view, []
    monkeypatch.setattr(site_setup, "view", lambda *a: {**real(*a), "status": "active", "needs": needs})
    # настройка ждет другого, но без согласия «Добавить» и «Проверить» в кабинете ответят write_consent_required
    for code in ("add_webmaster", "install_code"):
        needs[:] = [{"code": code}]
        change(db, update(Site).values(wm_state="NONE"))
        assert seen(phone, token)["yandex_extend"] is True
        change(db, update(Site).values(wm_state="VERIFIED"))
        assert seen(phone, token)["yandex_extend"] is False
    change(db, update(Site).values(wm_state="NONE"))
    change(db, update(Connection).values(write_consent_at=now()))
    for code, want in (("choose_counter", False), ("write_consent", True), ("grant_counter_write", True),
                       ("grant_webmaster", True)):
        needs[:] = [{"code": code}]
        assert seen(phone, token)["yandex_extend"] is want
    change(db, update(Connection).values(delegated_domain=None))  # подключил сам владелец проекта
    assert seen(phone, token)["yandex_extend"] is False


def test_refused_webmaster_does_not_send_the_client_to_sign_in_blindly(web, staff, phone, ya, db):
    """Раунд 14, п. 20: клиент все разрешил, а Вебмастер отказал. Вход прячем; новая ссылка просит его прямо."""
    token = issue(web, staff)
    assert give(phone, token, create=True) == OK
    client = cid(staff)
    user = db.scalar(select(Membership.user_id).where(Membership.client_id == client))
    site_setup.start(db, client, user_id=user, actions=["webmaster_add"], version=site_setup.CONSENT_VERSION)
    change(db, update(SiteSetup).values(needs=[{"code": "grant_webmaster"}], code_seen_at=now()))
    got = seen(phone, token)
    assert got["yandex_extend"] is False and got["site"]["code"] == {"status": "staff", "tag": True, "why": "grant"}
    for extra in ("grant_counter_write", "write_consent"):  # счетчик клиент не разрешил: вход его даст
        change(db, update(SiteSetup).values(needs=[{"code": extra}, {"code": "grant_webmaster"}]))
        assert seen(phone, token)["yandex_extend"] is True, extra
    change(db, update(SiteSetup).values(needs=[{"code": "grant_webmaster"}]))
    scopes = connections.get(db, client).scopes
    change(db, update(Connection).values(scopes="login:info metrika:read webmaster:hostinfo"))
    assert seen(phone, token)["yandex_extend"] is True  # права на Вебмастер нет: новый вход поможет
    change(db, update(Connection).values(scopes=scopes, write_consent_at=None))
    assert seen(phone, token)["yandex_extend"] is True  # согласия на запись не было: вход его даст
    change(db, update(Connection).values(write_consent_at=now()))
    token = issue(web, staff)
    fresh = seen(phone, token)
    assert fresh["yandex_extend"] is True and fresh["yandex"]["ask"] is True
    state = begin(phone, token, create=True)["state"][0]
    back(phone, state, error="access_denied")  # отменил случайно: просим повторить, значит кнопка на месте
    got = seen(phone, token)
    assert got["yandex"]["tried"] == "denied" and got["yandex_extend"] is True


def test_rejected_yandex_token_gives_the_client_the_button_back(web, staff, phone, ya, db):
    """Раунд 14, п. 19: Яндекс отверг токен, и та же ссылка дает войти снова, а после входа предупреждения нет."""
    token = issue(web, staff)
    assert give(phone, token) == OK
    conn = connections.get(db, cid(staff))
    assert connections.mark_needs_action(db, conn, used=conn.access_token_enc)
    got = seen(phone, token)
    assert got["yandex"]["status"] == "lost" and got["yandex_extend"] is False
    assert give(phone, token) == OK


@pytest.mark.parametrize("need", ["write_consent", "grant_counter_write"])
def test_page_is_ready_only_after_the_yandex_permission_is_settled(web, staff, phone, ya, db, monkeypatch, need):
    """Карточка Яндекса просит разрешение: о счетчике молчим. Клиент отказался или Яндекс подключали в кабинете:
    просьбы нет, и вместо «Готово» дальше сотрудник (решение 1424)."""
    assert give(phone, issue(web, staff)) == OK
    real = site_setup.view
    steps = {"counter": False, "webmaster": True, "code": False, "data": False}
    monkeypatch.setattr(site_setup, "view", lambda *a: {**real(*a), "status": "active", "steps": steps, "yandex": True,
                                                        "channel": "tilda", "needs": [{"code": need}]})
    token = issue(web, staff)  # новая ссылка просит недостающее
    got = seen(phone, token)
    assert got["yandex"].get("ask") is True and got["site"] is None
    assert phone.post("/access-link/skip", headers=H, json={"token": token, "provider": "yandex"}).status_code == 200
    got = seen(phone, token)
    assert "ask" not in got["yandex"] and got["site"]["code"] == {"status": "staff", "why": "grant"}
    token = issue(web, staff)
    assert seen(phone, token)["site"] is None
    change(db, update(Connection).values(delegated_domain=None))  # подключил сотрудник в кабинете
    got = seen(phone, token)
    assert "ask" not in got["yandex"] and got["site"]["code"] == {"status": "staff", "why": "grant"}


@pytest.mark.parametrize("provider", invites.PROVIDERS)
def test_step_finished_in_another_browser_is_not_a_dead_link(web, staff, phone, ya, goo, provider):
    token = issue(web, staff)
    assert give(browser(), token, provider) == OK
    for path in ("start", "skip"):
        resp = press(phone, token, path, provider)
        assert (resp.status_code, resp.json()) == (409, {"error": "step_done"})
    assert seen(phone, token)[provider] == OK
    web.post("/api/access-link/revoke", headers=staff, json={"domain": HOST})
    for path in ("start", "skip"):
        assert press(phone, token, path, provider).status_code == 410


@pytest.mark.parametrize("provider", invites.PROVIDERS)
def test_expired_login_is_named_and_can_be_repeated(web, staff, phone, ya, goo, db, monkeypatch, provider):
    token = issue(web, staff)
    state = begin(phone, token, provider)["state"][0]
    assert seen(phone, token)[provider] == {"status": "waiting", "reason": None}
    with monkeypatch.context() as m:
        later(m, seconds=601)
        assert back(phone, state, provider).headers["location"] == "/access-link?login=" + provider
        assert seen(phone, token)[provider] == {"status": "waiting", "reason": "expired"}
        got = status(web, staff)
        assert (got[provider], got["reasons"][provider], got["ended"]) == ("waiting", "expired", None)
        assert conn(db, staff, provider) is None
    assert give(phone, token, provider) == OK


def test_late_return_does_not_cancel_a_fresh_login(web, staff, phone, ya, db):
    token = issue(web, staff)
    old = begin(phone, token)["state"][0]
    fresh = begin(phone, token)["state"][0]
    assert back(phone, old).headers["location"] == "/access-link?login=yandex"
    assert back(phone, fresh).headers["location"] == "/access-link" and seen(phone, token)["yandex"] == OK


@pytest.mark.parametrize("answer", ["failed", "read_only"])
def test_late_answer_does_not_touch_a_newer_login(web, staff, phone, ya, db, monkeypatch, answer):
    """Обмен первого входа затянулся, клиент начал и закончил второй с разрешением: ответ первого ничего не меняет."""
    token, second, real = issue(web, staff), browser(), providers.fetch
    first = begin(phone, token)["state"][0]

    def slow(*args):
        monkeypatch.setattr(providers, "fetch", real)
        assert give(second, token, create=True) == OK
        if answer == "failed":
            raise providers.AccessError("unavailable")
        return real(*args)

    monkeypatch.setattr(providers, "fetch", slow)
    assert back(phone, first).headers["location"] == "/access-link?login=yandex"
    assert seen(phone, token)["yandex"] == OK and conn(db, staff).write_consent_at is not None


def test_logins_differ_in_the_last_minutes_of_the_link(web, staff, phone, ya, db, monkeypatch):
    """Ссылка кончится раньше входа. Оба входа на обмене: ответ первого, с разрешением, за второй не принимаем."""
    token, real = issue(web, staff), providers.fetch
    change(db, invites._inv.update().values(expires_at=now() + timedelta(minutes=5)))
    first = begin(phone, token, create=True)["state"][0]

    def slow(*args):
        begin(browser(), token)
        change(db, invites._step.update().where(invites._step.c.provider == "yandex")
               .values(state_hash=None, browser_hash=None))  # второй вернулся из Яндекса, его обмен еще идет
        return real(*args)

    monkeypatch.setattr(providers, "fetch", slow)
    assert back(phone, first).headers["location"] == "/access-link?login=yandex"
    assert conn(db, staff) is None and seen(phone, token)["yandex"]["status"] == "waiting"


def test_late_failure_does_not_cancel_a_started_login(web, staff, phone, ya, db, monkeypatch):
    token, second, real, states = issue(web, staff), browser(), providers.fetch, []
    first = begin(phone, token)["state"][0]

    def slow(*args):
        monkeypatch.setattr(providers, "fetch", real)
        states.append(begin(second, token)["state"][0])
        raise providers.AccessError("unavailable")

    monkeypatch.setattr(providers, "fetch", slow)
    back(phone, first)
    back(second, states[0])
    assert seen(phone, token)["yandex"] == OK


def test_project_stopped_during_the_skip_keeps_the_step(web, staff, phone, ya, db, monkeypatch):
    """Остановка пришла, когда запрос уже шел: она видна под блокировкой клиента, шаг прежний."""
    token, real = issue(web, staff), invites.skip

    def raced(*args, **kw):
        change(db, update(Client).where(Client.id == cid(staff)).values(status="suspended"))
        return real(*args, **kw)

    monkeypatch.setattr(invites, "skip", raced)
    resp = press(phone, token, "skip")
    assert (resp.status_code, resp.json()) == (409, {"error": "service_hold"})
    assert seen(phone, token)["yandex"]["status"] == "pending"


@pytest.mark.parametrize("path", ["start", "skip"])
def test_step_finished_during_the_request_is_not_a_dead_link(web, staff, phone, ya, monkeypatch, path):
    token, name = issue(web, staff), "begin" if path == "start" else "skip"
    real = getattr(invites, name)

    def raced(*args, **kw):
        monkeypatch.setattr(invites, name, real)
        assert give(browser(), token) == OK
        return real(*args, **kw)

    monkeypatch.setattr(invites, name, raced)
    resp = press(phone, token, path)
    assert (resp.status_code, resp.json()) == (409, {"error": "step_done"})


def test_two_projects_in_two_tabs_do_not_mix(web, staff, phone, ya, db):
    """Один браузер, две ссылки: у каждой своя cookie, оба входа принимаются, доступы не путаются (Issue #478)."""
    second = create(web, "second.org")
    one, two = issue(web, staff), issue(web, second, "second.org")
    ya.counters.append({"id": 22, "name": "", "site": "second.org"})
    ya.hosts.append({"host_id": "https:second.org:443", "url": "https://second.org", "verified": True})
    first, other = begin(phone, one)["state"][0], begin(phone, two)["state"][0]
    assert back(phone, first).headers["location"] == "/access-link"
    assert conn(db, second) is None  # возврат первой вкладки дает доступ только своему проекту
    assert back(phone, other).headers["location"] == "/access-link"
    assert conn(db, staff).delegated_domain != "second.org" and conn(db, second).delegated_domain == "second.org"
    assert site(db, staff).metrika_counter_id == 11 and site(db, second).metrika_counter_id == 22


def test_broken_off_exchange_does_not_wait_for_ever(web, staff, phone, ya, db, monkeypatch):
    token = issue(web, staff)
    state = begin(phone, token)["state"][0]
    with session_factory()() as other:  # сервер упал между погашением входа и ответом Яндекса
        name = project_cookie(phone.cookies, "__Host-echo-access-yandex")
        assert invites.claim(other, state, "yandex", phone.cookies[name])
        other.commit()
    later(monkeypatch, seconds=601)
    assert seen(phone, token)["yandex"]["reason"] == "expired"


@pytest.mark.parametrize("end", ["revoked", "expired"])
def test_dead_link_does_not_wait_for_the_client(web, staff, phone, ya, goo, db, monkeypatch, end):
    token = issue(web, staff)
    begin(phone, token)
    assert (status(web, staff)["yandex"], status(web, staff)["google"]) == ("waiting", "pending")
    if end == "revoked":
        assert web.post("/api/access-link/revoke", headers=staff, json={"domain": HOST}).json()["ended"] == "revoked"
    else:
        later(monkeypatch, days=7, seconds=5)
    got = status(web, staff)
    assert (got["active"], got["ended"], got["yandex"], got["google"]) == (False, end, "missing", "missing")
    assert got["reasons"] == {"yandex": None, "google": None}
    assert got["google_missing"] is False  # клиент в Google не входил: про его аккаунт ничего не известно


def test_dead_link_keeps_what_works_and_what_is_lost(web, staff, phone, ya, goo, db):
    token = issue(web, staff)
    assert give(phone, token) == OK and give(phone, token, "google") == OK
    change(db, update(Connection).where(Connection.provider == "google").values(status="needs_action"))
    begin(phone, token, "google")
    web.post("/api/access-link/revoke", headers=staff, json={"domain": HOST})
    got = status(web, staff)
    assert (got["yandex"], got["google"], got["ended"]) == ("connected", "lost", "revoked")


# ---- повторное подключение ------------------------------------------------------------------------------------------

def test_live_connection_of_another_account_is_kept(web, staff, phone, ya, gw, db):
    token = issue(web, staff)
    late = begin(phone, token)["state"][0]
    save_own(db, staff, uid="9001")  # подключили в кабинете, пока человек был на странице Яндекса
    gw.info = y.YandexUser("777", "contractor", "Подрядчик")
    back(phone, late)
    assert seen(phone, token)["yandex"] == {**OK, "tried": "other_account"}
    assert conn(db, staff).provider_uid == "9001"
    assert status(web, staff)["yandex"] == "connected"


@pytest.mark.parametrize("loss", ["disconnect", "rejected"])
def test_access_returns_through_another_account(web, staff, phone, ya, goo, gw, db, loss):
    """Прежний подрядчик пропал: другой аккаунт того же сайта подключается по новой ссылке, старый выбор снимается."""
    token = issue(web, staff)
    assert give(phone, token) == OK and give(phone, token, "google") == OK
    if loss == "disconnect":
        for provider in invites.PROVIDERS:
            assert web.delete("/api/connections/" + provider, headers=staff).status_code in (200, 204)
    else:
        change(db, update(Connection).values(status="needs_action", reason="refresh_rejected"))
    assert (status(web, staff)["yandex"], status(web, staff)["google"]) == ("lost", "lost")
    gw.info = y.YandexUser("777", "new", "Новый")
    ya.counters = [{"id": 77, "name": "", "site": HOST}]
    goo.props = [{"property_id": "777", "streams": [{"uri": "https://example.org"}]}]
    token = issue(web, staff)
    assert give(phone, token) == OK and give(phone, token, "google") == OK
    row = site(db, staff)
    assert (row.metrika_counter_id, row.ga4_property_id) == (77, "777")
    assert conn(db, staff).provider_uid == "777"
    assert status(web, staff)["yandex"] == "connected"


def test_live_google_is_never_replaced(web, staff, phone, goo, db):
    """Личность в Google не запрашиваем: чужой аккаунт с доступом к тем же ресурсам от своего не отличить."""
    early = issue(web, staff)
    state = begin(phone, early, "google")["state"][0]
    connections.save_tokens(db, cid(staff), None, "", y.Tokens("own", "own-r", 9999999999, g.GSC_SCOPE),
                            provider="google")  # подключили в кабинете, пока человек был на странице Google
    before = conn(db, staff, "google").refresh_token_enc
    back(phone, state, "google")
    assert seen(phone, early)["google"] == {**OK, "tried": "other_account"}
    assert conn(db, staff, "google").refresh_token_enc == before
    # новая ссылка о живом Google уже не просит, о потерянном просит снова
    token = issue(web, staff)
    assert seen(phone, token)["google"] == OK
    resp = phone.post("/access-link/start", headers=H, json={"token": token, "provider": "google", "create": False})
    assert (resp.status_code, resp.json()) == (409, {"error": "step_done"})
    change(db, update(Connection).values(status="needs_action", reason="refresh_rejected"))
    assert give(phone, issue(web, staff), "google") == OK


@pytest.mark.parametrize("loss", ["disconnect", "rejected"])
def test_empty_account_does_not_take_over(web, staff, phone, ya, gw, db, loss):
    """Посторонний с пустым аккаунтом и разрешением «создать» не стирает прежний выбор. Снимает его сотрудник."""
    assert give(phone, issue(web, staff)) == OK
    if loss == "disconnect":
        assert web.delete("/api/connections/yandex", headers=staff).status_code in (200, 204)
    else:
        change(db, update(Connection).values(status="needs_action", reason="refresh_rejected"))
    gw.info, ya.counters, ya.hosts = y.YandexUser("666", "x", "X"), [], []
    assert give(phone, issue(web, staff), create=True) == SAVED
    row = site(db, staff)
    assert (row.metrika_counter_id, row.webmaster_host_id) == (11, "https:example.org:443")
    assert conn(db, staff).provider_uid == "9001"
    change(db, update(Site).values(metrika_counter_id=None, webmaster_host_id=None))
    if loss == "rejected":  # выбора нет, но прежний аккаунт еще числится за проектом
        assert give(phone, issue(web, staff), create=True) == SAVED
        assert conn(db, staff).provider_uid == "9001"


def test_failed_start_over_changes_nothing(web, staff, phone, ya, db, monkeypatch):
    assert give(phone, issue(web, staff)) == OK
    change(db, update(Connection).values(status="needs_action", reason="refresh_rejected"))
    monkeypatch.setattr(providers.wm, "reset", lambda *a: 1 / 0)  # после стирания доступа, до конца выпуска
    with pytest.raises(ZeroDivisionError):
        web.post("/api/access-link", headers=staff, json={"domain": HOST, "forget": True})
    assert conn(db, staff).status == "needs_action" and site(db, staff).metrika_counter_id == 11


def test_staff_starts_over_when_the_old_account_is_gone(web, staff, phone, ya, gw, db):
    def again():
        return web.post("/api/access-link", headers=staff, json={"domain": HOST, "forget": True})

    assert give(phone, issue(web, staff)) == OK
    assert again().json() == {"error": "still_connected"} and site(db, staff).metrika_counter_id == 11
    change(db, update(Connection).values(status="needs_action", reason="refresh_rejected"),
           update(Site).values(wm_state="VERIFIED", lead_goals_counter=11, lead_goal_ids=[1]))
    gw.info, ya.counters, ya.hosts = y.YandexUser("777", "new", "Новый"), [], []
    resp = again()
    assert resp.status_code == 200, resp.text
    row = site(db, staff)
    assert (row.metrika_counter_id, row.webmaster_host_id, row.wm_state, row.lead_goal_ids) == (None, None, None, None)
    assert db.scalar(select(AuditLog.detail).where(AuditLog.action == "access.issue")
                     .order_by(AuditLog.id.desc()).limit(1)) == {"forget": True}
    assert give(phone, urlsplit(resp.json()["url"]).fragment, create=True) == UNPROVEN
    assert conn(db, staff).provider_uid == "777"


def typed(site_host=HOST):
    """Счетчик и поток с адресом чужого сайта: адрес пишет сам владелец аккаунта, это не доказательство."""
    return ([{"id": 666, "name": "", "site": site_host}],
            [{"property_id": "666", "streams": [{"uri": "https://" + site_host, "measurement_id": "G-STRANGER"}]}])


def stamp():
    return now().strftime("%Y-%m-%dT%H:%M:%SZ")


def probe(db, headers, asleep=False, **blocks):
    view = {"status": "ok", "url": "https://example.org", "checked_at": stamp(),
            **{k: {"status": "found", "ids": ids, **({"inactive": ids} if asleep else {})}
               for k, ids in blocks.items()}}
    change(db, SiteProbe.__table__.delete(), SiteProbe.__table__.insert().values(
        client_id=cid(headers), host=HOST, result=view, result_at=now()))


@pytest.mark.parametrize("added", [False, True])
@pytest.mark.parametrize("installed", [False, True])
def test_typed_address_is_not_a_proof(web, staff, phone, ya, goo, gw, db, installed, added):
    """Посторонний завел у себя счетчик и GA4 с адресом сайта клиента, а сайт добавил в Вебмастер и Search Console без
    подтверждения (номер у них составлен из адреса и тот же, что выбран): прежний выбор и аккаунт остаются."""
    token = issue(web, staff)
    assert give(phone, token) == OK and give(phone, token, "google") == OK
    if installed:
        probe(db, staff, counters=["11"])
    change(db, update(Connection).values(status="needs_action", reason="refresh_rejected"))
    gw.info = y.YandexUser("666", "x", "X")
    ya.hosts = [{**ya.hosts[0], "verified": False}] if added else []
    goo.sites = [{**goo.sites[0], "verified": False}] if added else []
    ya.counters, goo.props = typed()
    token = issue(web, staff)
    assert give(phone, token, create=True) == SAVED and give(phone, token, "google") == SAVED
    row = site(db, staff)
    assert (row.metrika_counter_id, row.webmaster_host_id) == (11, "https:example.org:443")
    assert (row.gsc_site_url, row.ga4_property_id) == ("sc-domain:example.org", "111")
    assert conn(db, staff).provider_uid == "9001"
    # номер только в выключенной вставке ничего не доказывает (отчет #1206)
    probe(db, staff, asleep=True, counters=["666"], ga4=["G-STRANGER"])
    token = issue(web, staff)
    assert give(phone, token, create=True) == SAVED and give(phone, token, "google") == SAVED
    # код счетчика и потока стоит на сайте: это уже доказательство
    probe(db, staff, counters=["666"], ga4=["G-STRANGER"])
    token = issue(web, staff)
    assert give(phone, token) == OK and give(phone, token, "google") == OK
    row = site(db, staff)
    assert (row.metrika_counter_id, row.webmaster_host_id, row.gsc_site_url, row.ga4_property_id) == (
        666, None, None, "666")


def test_chosen_counter_and_ga4_are_a_proof(web, staff, phone, ya, goo, gw, db):
    """Номер счетчика и ресурса GA4 выдает сервис: другой сотрудник клиента с доступом к ним возвращает подключение."""
    token = issue(web, staff)
    assert give(phone, token) == OK and give(phone, token, "google") == OK
    change(db, update(Connection).values(status="needs_action", reason="refresh_rejected"))
    gw.info, ya.hosts, goo.sites = y.YandexUser("777", "new", "Новый"), [], []
    token = issue(web, staff)
    assert give(phone, token) == OK and give(phone, token, "google") == OK
    assert conn(db, staff).provider_uid == "777"
    row = site(db, staff)
    assert (row.metrika_counter_id, row.ga4_property_id) == (11, "111")


def test_own_connection_has_no_link_warning(web, staff, phone, ya, goo, db):
    """После ссылки сотрудник подключил сервисы сам: предупреждение относилось к прежнему аккаунту."""
    ya.hosts, goo.sites = [], []
    ya.counters, goo.props = typed()
    token = issue(web, staff)
    assert give(phone, token) == UNPROVEN and give(phone, token, "google") == UNPROVEN
    for provider in invites.PROVIDERS:
        connections.save_tokens(db, cid(staff), None, "", y.Tokens("own", "own-r", 9999999999, None), provider=provider)
    assert status(web, staff)["reasons"] == {"yandex": None, "google": None}
    assert web.get("/api/site/webmaster", headers=staff).json().get("unproven") is None


def test_own_connection_ends_the_doubt_of_the_link(web, staff, phone, goo, db):
    """Между ссылками сотрудник подключил Google сам: выбор из прежнего аккаунта он уже видел и оставил."""
    goo.sites = []
    assert give(phone, issue(web, staff), "google") == UNPROVEN
    own = y.Tokens("own", "own-r", 9999999999, goo.scope)
    connections.save_tokens(db, cid(staff), None, "", own, provider="google")
    change(db, update(Connection).values(status="needs_action", reason="refresh_rejected"))
    assert give(phone, issue(web, staff), "google") == OK


def test_doubt_of_another_project_is_not_ours(web, staff, phone, goo, db):
    goo.sites = []
    assert give(phone, issue(web, staff), "google") == UNPROVEN
    sub = create(web, "shop.example.net")
    goo.sites, goo.props = [{"site_url": "sc-domain:shop.example.net", "verified": True}], []
    assert give(phone, issue(web, sub, "shop.example.net"), "google") == OK
    db.rollback()
    assert [invites.doubted(db, cid(h), "google") for h in (staff, sub)] == [True, False]


def test_first_unproven_access_warns_until_the_site_is_added(web, staff, phone, ya, goo, db):
    ya.hosts, goo.sites = [], []
    ya.counters, goo.props = typed()
    token = issue(web, staff)
    assert give(phone, token, create=True) == UNPROVEN and give(phone, token, "google") == UNPROVEN
    assert site(db, staff).metrika_counter_id == 666  # выбранный счетчик предупреждение не гасит
    assert status(web, staff)["reasons"] == {"yandex": "unproven", "google": "unproven"}
    assert web.get("/api/site/webmaster", headers=staff).json()["unproven"] is True
    issue(web, staff)  # новая ссылка предупреждение не теряет
    assert status(web, staff)["reasons"] == {"yandex": "unproven", "google": "unproven"}
    probe(db, staff, asleep=True, counters=["666"])
    assert web.get("/api/site/webmaster", headers=staff).json()["unproven"] is True
    probe(db, staff, counters=["666"])
    assert web.get("/api/site/webmaster", headers=staff).json().get("unproven") is None
    change(db, SiteProbe.__table__.delete())
    assert web.post("/api/site/webmaster/add", headers=staff).status_code == 200
    assert status(web, staff)["reasons"]["yandex"] is None


def test_abandoned_login_keeps_the_warning_for_the_next_link(web, staff, phone, ya, db, monkeypatch):
    ya.hosts = []
    ya.counters, _ = typed()
    assert give(phone, issue(web, staff)) == UNPROVEN
    token = issue(web, staff)  # разрешения добавить сайт нет: новая ссылка его просит
    begin(phone, token, create=True)
    with monkeypatch.context() as m:
        later(m, seconds=601)
        token = issue(web, staff)

    def step(token):
        return db.execute(select(invites._step.c.status, invites._step.c.reason).where(
            invites._step.c.provider == "yandex",
            invites._step.c.invite_id == invites.lookup(db, token)["id"])).one()

    assert step(token) == ("pending", "unproven")
    lose(db)  # предупреждение относится к работающему доступу: новый вход может быть другим аккаунтом
    assert step(issue(web, staff)) == ("pending", None)


def test_hidden_proof_is_not_a_refusal(web, staff, phone, ya, gw, db):
    """Доказательство могло остаться в непрочитанном списке: «другой аккаунт» не говорим."""
    assert give(phone, issue(web, staff)) == OK
    change(db, update(Connection).values(status="needs_action", reason="refresh_rejected"))
    gw.info, ya.fail = y.YandexUser("777", "new", "Новый"), {"webmaster"}
    ya.counters, _ = typed()
    assert give(phone, issue(web, staff)) == failed("unavailable")
    assert conn(db, staff).provider_uid == "9001"


def test_google_of_another_project_does_not_mark_the_step(web, staff, phone, goo, db):
    other = create(web, "second.org")
    connections.save_tokens(db, cid(other), None, "", y.Tokens("a", "r", 9999999999, g.GSC_SCOPE), provider="google")
    assert seen(phone, issue(web, staff))["google"]["status"] == "pending"


# ---- раунд 7 (Issue #1206): какой ресурс Google наш ---------------------------------------------------------------

ROOT, SECTION, DOMAIN = "https://example.org/", "https://example.org/archive/", "sc-domain:example.org"
WWW_DOMAIN, WWW = "sc-domain:www.example.org", "https://www.example.org/"


@pytest.mark.parametrize("back_order", [False, True])
@pytest.mark.parametrize("have, want", [
    ([WWW_DOMAIN, DOMAIN], DOMAIN),
    ([WWW_DOMAIN, ROOT], ROOT),       # домен только для www проекту без www не подходит
    ([WWW_DOMAIN], None),
    (["sc-domain:shop.example.org", "sc-domain:org"], None),
    ([SECTION, ROOT], ROOT),          # весь сайт важнее раздела при любом порядке
    ([SECTION, WWW], WWW),
    (["http://example.org/", ROOT], ROOT),
    ([WWW, ROOT], ROOT),              # точный адрес важнее похожего
    ([ROOT, DOMAIN], DOMAIN),
    ([SECTION], None),                # часть вместо всего сайта сами не берем
    (["https://example.org:8443/"], None),
])
def test_search_console_is_chosen_by_rule_not_by_order(web, staff, phone, goo, db, have, want, back_order):
    goo.sites = [{"site_url": u, "verified": True} for u in (reversed(have) if back_order else have)]
    assert give(phone, issue(web, staff), "google")["status"] == "connected"
    assert site(db, staff).gsc_site_url == want
    assert status(web, staff)["google_notes"]["gsc"] == (None if want else "none")
    # кабинет видит выбранное по ссылке: правило одно
    items = web.post("/api/connections/google/discover", headers=staff).json()["search_console"]["items"]
    assert want is None or [i["site_url"] for i in items if i["selected"]] == [want]
    assert all(i["part"] == (i["site_url"] == SECTION or ":8443" in i["site_url"]) for i in items)
    assert not {WWW_DOMAIN, "sc-domain:shop.example.org", "sc-domain:org"} & {i["site_url"] for i in items}


@pytest.mark.parametrize("back_order", [False, True])
def test_site_on_www_keeps_both_domain_properties(web, staff, phone, goo, db, back_order):
    change(db, update(Site).values(url="https://www.example.org"))
    have = [WWW_DOMAIN, DOMAIN]
    goo.sites = [{"site_url": u, "verified": True} for u in (reversed(have) if back_order else have)]
    assert give(phone, issue(web, staff, "www.example.org"), "google") == OK
    assert site(db, staff).gsc_site_url == DOMAIN
    items = web.post("/api/connections/google/discover", headers=staff).json()["search_console"]["items"]
    assert {i["site_url"] for i in items} == set(have)
    assert web.put("/api/site/google", headers=staff, json={"gsc_site_url": WWW_DOMAIN}).status_code == 200


def test_wrong_search_console_choice_is_named(web, staff, phone, goo, db):
    """Раздел можно выбрать осознанно, но сотрудник видит, что это не весь сайт. Прежний неверный выбор тоже виден."""
    goo.sites = [{"site_url": SECTION, "verified": True}]
    assert give(phone, issue(web, staff), "google") == OK
    assert web.put("/api/site/google", headers=staff, json={"gsc_site_url": SECTION}).status_code == 200
    assert status(web, staff)["google_notes"]["gsc"] == "part"
    change(db, update(Site).values(gsc_site_url=WWW_DOMAIN))
    assert status(web, staff)["google_notes"]["gsc"] == "other"
    assert web.put("/api/site/google", headers=staff, json={"gsc_site_url": WWW_DOMAIN}).status_code == 422
    change(db, update(Connection).values(status="needs_action"))
    assert status(web, staff)["google_notes"] == {"gsc": None, "ga4": []}  # доступ потерян: шаг другой


def stream(number, code, host=HOST):
    return {"property_id": number, "streams": code and [{"uri": "https://" + host, "measurement_id": code}]}


LIVE, OLD, THIRD = "G-LIVE123456", "G-OLD1234567", "G-THIRD12345"


@pytest.mark.parametrize("back_order", [False, True])
@pytest.mark.parametrize("props, codes, want", [
    ([stream("111", OLD)], [LIVE], None),
    ([stream("111", OLD), stream("222", None)], [LIVE], None),  # потоки второго ресурса не прочитаны
    ([stream("222", LIVE), stream("333", None)], [LIVE], "222"),
    ([stream("111", OLD), stream("222", LIVE)], [LIVE], "222"),
    ([stream("111", OLD), stream("222", LIVE)], [LIVE, OLD], None),
    ([stream("111", OLD), stream("222", LIVE)], [], None),
    ([stream("111", OLD), stream("222", None)], [], None),
    ([stream("111", OLD)], [], "111"),
    ([stream("222", LIVE, "other.org")], [LIVE], None),
])
def test_ga4_by_link_is_the_one_on_the_site(web, staff, phone, goo, db, props, codes, want, back_order):
    """На сайте работает код GA4: берем только его ресурс. Расхождение: GA4 не привязан, Search Console остается."""
    goo.props = list(reversed(props)) if back_order else props
    probe(db, staff, ga4=codes)
    assert give(phone, issue(web, staff), "google") == OK
    row = site(db, staff)
    assert (row.gsc_site_url, row.ga4_property_id) == (DOMAIN, want)
    assert status(web, staff)["google_notes"] == {"gsc": None, "ga4": [] if want else sorted(codes)}


def test_ga4_by_link_stays_off_after_it_was_removed(web, staff, phone, goo, db):
    """#1046: GA4 сняли в кабинете, клиент дает доступ по ссылке: Search Console берется, GA4 сам не возвращается."""
    goo.props = [stream("111", LIVE)]
    probe(db, staff, ga4=[LIVE])
    other = db.scalar(select(Client.id).where(Client.id != cid(staff)))
    for owner_of, action in ((cid(staff), resource_match.GA4_DECLINED), (other, resource_match.GA4_CHOSEN),
                             (cid(staff), "site.moved")):  # чужой выбор и прочие записи отказ не снимают
        db.add(AuditLog(client_id=owner_of, actor_role="client", action=action, detail={}))
        db.flush()
    db.commit()
    assert give(phone, issue(web, staff), "google") == OK
    row = site(db, staff)
    assert (row.gsc_site_url, row.ga4_property_id) == (DOMAIN, None)


def test_sleeping_ga4_code_decides_nothing(web, staff, phone, goo, db):
    goo.props = [stream("111", OLD)]
    probe(db, staff, asleep=True, ga4=[LIVE])
    assert give(phone, issue(web, staff), "google") == OK
    assert site(db, staff).ga4_property_id == "111"


class Prober:
    def __init__(self, codes, status="ok"):
        self.asked, self.codes, self.status = [], codes, status

    def __call__(self, url):
        self.asked.append(url)
        return {"status": self.status, "checked_at": stamp(), "ga4": {"status": "found", "ids": self.codes}}


def test_access_given_before_the_site_was_checked(web, staff, phone, goo, db):
    """Доступ раньше пробы: сайт смотрим до выбора, старый поток не привязывается."""
    goo.props = [stream("111", OLD), stream("222", None)]
    look = Prober([LIVE])
    app.dependency_overrides[site_check.get_prober] = lambda: look
    assert give(phone, issue(web, staff), "google") == OK
    assert look.asked == ["https://example.org"] and site(db, staff).ga4_property_id is None
    assert status(web, staff)["google_notes"]["ga4"] == [LIVE]
    change(db, update(Connection).values(status="needs_action"),
           update(SiteProbe).values(probed_at=now() - timedelta(hours=1)))
    goo.props = [stream("111", OLD), stream("222", LIVE)]
    assert give(phone, issue(web, staff), "google") == OK
    assert site(db, staff).ga4_property_id == "222" and len(look.asked) == 1  # найденный код повторно не ищем


def looked(db, headers, running=False, **view):
    """Прошлая проверка сайта без кода GA4."""
    change(db, SiteProbe.__table__.delete(), SiteProbe.__table__.insert().values(
        client_id=cid(headers), host=HOST, running=running, probed_at=now() if running else now() - timedelta(hours=1),
        result_at=now(), result={"status": "ok", "url": "https://example.org",
                                 "checked_at": stamp(), **view}))


@pytest.mark.parametrize("view, asks", [
    ({}, 0), ({"status": "no_data"}, 1), ({"checked_at": "2026-01-01T00:00:00Z"}, 1),
    ({"url": "https://old.example"}, 1)])
def test_failed_or_old_check_is_repeated_before_the_choice(web, staff, phone, goo, db, view, asks):
    goo.props, look = [stream("111", OLD)], Prober([LIVE])
    app.dependency_overrides[site_check.get_prober] = lambda: look
    looked(db, staff, **view)
    assert give(phone, issue(web, staff), "google") == OK
    assert len(look.asked) == asks and site(db, staff).ga4_property_id == (None if asks else "111")


@pytest.mark.parametrize("answers, want", [(True, "222"), (False, None)])
def test_old_check_with_a_code_is_repeated(web, staff, phone, goo, db, answers, want):
    """Код в прошлой пробе устарел: берем нынешний. Сайт молчит: старому коду уже не верим, GA4 не привязываем."""
    goo.props = [stream("111", OLD), stream("222", LIVE)][:2 if answers else 1]
    if answers:
        app.dependency_overrides[site_check.get_prober] = lambda: Prober([LIVE])
    looked(db, staff, checked_at="2026-01-01T00:00:00Z", ga4={"status": "found", "ids": [OLD]})
    assert give(phone, issue(web, staff), "google") == OK
    assert site(db, staff).ga4_property_id == want


def test_silent_site_does_not_erase_what_was_found(web, staff, phone, goo, db):
    """Прежние коды остаются: и вторая попытка старый поток не привяжет, и доказательство связи цело."""
    goo.sites, goo.props = [], [stream("222", LIVE)]
    looked(db, staff, checked_at="2026-01-01T00:00:00Z", ga4={"status": "found", "ids": [LIVE]})
    assert give(phone, issue(web, staff), "google") == OK
    row = db.scalar(select(SiteProbe).where(SiteProbe.client_id == cid(staff)))
    assert row.running is False and now() - row.probed_at < timedelta(minutes=1)
    goo.props = [stream("111", OLD)]
    change(db, update(Connection).values(status="needs_action"),
           update(SiteProbe).values(probed_at=now() - timedelta(minutes=5)))
    give(phone, issue(web, staff), "google")
    assert site(db, staff).ga4_property_id is None


def test_failure_seen_by_another_project_does_not_erase_our_codes(web, staff, phone, goo, db):
    goo.sites, goo.props = [], [stream("222", LIVE)]
    looked(db, staff, checked_at="2026-01-01T00:00:00Z", ga4={"status": "found", "ids": [LIVE]})
    other = create(web, "shop.example.net")
    change(db, SiteProbe.__table__.insert().values(
        client_id=cid(other), host=HOST, running=False, probed_at=now(), result_at=now(),
        result={"status": "no_data", "url": "https://example.org", "checked_at": stamp()}))
    assert give(phone, issue(web, staff), "google") == OK
    assert db.scalar(select(SiteProbe.result).where(SiteProbe.client_id == cid(staff)))["ga4"]["ids"] == [LIVE]


def test_codes_of_the_previous_address_are_not_kept(web, staff, phone, goo, db):
    goo.props = [stream("111", OLD)]
    looked(db, staff, url="https://old.example", ga4={"status": "found", "ids": [OLD]})
    assert give(phone, issue(web, staff), "google") == OK
    assert db.scalar(select(SiteProbe.result).where(SiteProbe.client_id == cid(staff)))["url"] == "https://example.org"


@pytest.mark.parametrize("ga4, props", [("111", True), (None, False)])
def test_site_is_not_checked_when_there_is_no_ga4_to_choose(web, staff, phone, goo, db, ga4, props):
    goo.props, look = [stream("111", OLD)] if props else [], Prober([LIVE])
    app.dependency_overrides[site_check.get_prober] = lambda: look
    token = issue(web, staff)
    change(db, update(Site).values(ga4_property_id=ga4))
    give(phone, token, "google")
    assert look.asked == [] and site(db, staff).ga4_property_id == ga4


@pytest.mark.parametrize("ends", [True, False])
def test_running_check_is_waited_for(web, staff, phone, goo, db, monkeypatch, ends):
    """Мастер уже проверяет сайт: ждем его ответ, а не дождались, GA4 не привязываем."""
    goo.props = [stream("111", OLD)]
    looked(db, staff, running=True, status="no_data")
    waited = []

    def sleep(seconds):
        waited.append(seconds)
        if ends:
            probe(db, staff, ga4=[LIVE])

    monkeypatch.setattr(providers.time, "sleep", sleep)
    assert give(phone, issue(web, staff), "google") == OK
    assert site(db, staff).ga4_property_id is None and len(waited) == (1 if ends else providers.PROBE_WAIT)
    assert status(web, staff)["google_notes"]["ga4"] == ([LIVE] if ends else [])


@pytest.mark.parametrize("sites, want", [([WWW_DOMAIN, DOMAIN], DOMAIN), ([WWW_DOMAIN], WWW_DOMAIN)])
def test_old_wrong_choice_does_not_block_the_top_up(web, staff, phone, goo, db, sites, want):
    """В проекте остался www от прежней ошибки, клиент тем же аккаунтом добавляет GA4: это не «другой аккаунт»."""
    goo.scope = g.GSC_SCOPE
    token = issue(web, staff)
    assert give(phone, token, "google") == gap("ga4")
    change(db, update(Site).values(gsc_site_url=WWW_DOMAIN))
    goo.scope, goo.sites = g.GSC_SCOPE + " " + g.GA4_SCOPE, [{"site_url": u, "verified": True} for u in sites]
    probe(db, staff, ga4=[LIVE])
    goo.props = [stream("222", LIVE)]
    assert give(phone, token, "google") == OK
    row = site(db, staff)
    assert (row.gsc_site_url, row.ga4_property_id) == (want, "222")


def test_top_up_keeps_the_ga4_chosen_by_hand_and_refuses_another_account(web, staff, phone, goo, db):
    """Ресурс GA4, выбранный сотрудником, виден в аккаунте: не трогаем. Не виден: аккаунт другой, ничего не меняем."""
    goo.scope, goo.props = g.GA4_SCOPE, [stream("111", OLD, "other.org"), stream("222", LIVE)]
    probe(db, staff, ga4=[LIVE])
    token = issue(web, staff)
    assert give(phone, token, "google") == gap("gsc")
    change(db, update(Site).values(ga4_property_id="111"))
    goo.scope = g.GSC_SCOPE + " " + g.GA4_SCOPE
    goo.props, both = goo.props[1:], goo.props
    assert give(phone, token, "google") == gap("gsc", reason="other_account")
    assert site(db, staff).ga4_property_id == "111"
    goo.props = both
    assert give(phone, token, "google") == OK
    assert site(db, staff).ga4_property_id == "111"


def test_no_free_slot_for_the_check_leaves_ga4_unchosen(web, staff, phone, goo, db, monkeypatch):
    goo.props = [stream("111", OLD)]
    monkeypatch.setattr(site_check, "try_acquire", lambda: False)
    monkeypatch.setattr(providers.time, "sleep", lambda s: None)
    assert give(phone, issue(web, staff), "google") == OK
    assert site(db, staff).ga4_property_id is None


@pytest.mark.parametrize("sites, props, chosen", [
    ([(DOMAIN, False)], True, DOMAIN), ([(DOMAIN, False), (SECTION, True)], False, DOMAIN),
    ([(DOMAIN, False), (ROOT, True)], False, DOMAIN), ([(WWW_DOMAIN, False)], True, WWW_DOMAIN)])
def test_live_access_is_not_replaced_without_rights(web, staff, phone, goo, db, sites, props, chosen):
    """Выбранный сайт новый аккаунт видит, а прав на него нет: рабочий доступ не меняем."""
    goo.scope = g.GSC_SCOPE
    token = issue(web, staff)
    assert give(phone, token, "google") == gap("ga4")
    change(db, update(Site).values(gsc_site_url=chosen))
    before = conn(db, staff, "google").refresh_token_enc
    probe(db, staff, ga4=[LIVE])
    goo.scope, goo.props = g.GSC_SCOPE + " " + g.GA4_SCOPE, [stream("222", LIVE)] if props else []
    goo.sites = [{"site_url": u, "verified": v} for u, v in sites]
    assert give(phone, token, "google") == gap("ga4", reason="other_account")
    assert conn(db, staff, "google").refresh_token_enc == before and site(db, staff).gsc_site_url == chosen


@pytest.mark.parametrize("running", [True, False])
def test_check_of_the_previous_address_says_nothing_about_the_new_one(web, staff, phone, goo, db, monkeypatch, running):
    goo.props, look = [stream("111", OLD)], Prober([LIVE])
    app.dependency_overrides[site_check.get_prober] = lambda: look
    change(db, SiteProbe.__table__.delete(), SiteProbe.__table__.insert().values(
        client_id=cid(staff), host="old.example", running=running, probed_at=now(), result_at=now(),
        result={"status": "ok", "url": "https://old.example", "checked_at": stamp()}))
    monkeypatch.setattr(providers.time, "sleep", lambda s: None)
    assert give(phone, issue(web, staff), "google") == OK
    assert site(db, staff).ga4_property_id is None


def test_silent_site_does_not_break_the_connection(web, staff, phone, goo, db):
    def broken(url):
        raise RuntimeError("сеть")

    app.dependency_overrides[site_check.get_prober] = lambda: broken
    assert give(phone, issue(web, staff), "google") == OK
    assert site(db, staff).ga4_property_id == "111"
    assert site_check.last(db, cid(staff))["status"] == "no_data"


def test_cabinet_marks_the_property_of_the_site(web, staff, goo, db):
    goo.props = [stream("111", OLD), stream("222", LIVE), stream("333", None)]
    connections.save_tokens(db, cid(staff), None, "", y.Tokens("a", "r", 9999999999, goo.scope), provider="google")

    def marks():
        change(db, update(Connection).values(last_discover_at=None))
        got = web.post("/api/connections/google/discover", headers=staff).json()["analytics"]["items"]
        return [i["on_site"] for i in got]

    assert marks() == [None, None, None]
    probe(db, staff, ga4=[LIVE])
    assert marks() == [False, True, None]
    probe(db, staff, asleep=True, ga4=[LIVE])
    assert marks() == [None, None, None]


# ---- «не прочитали» это не «нет» -------------------------------------------------------------------------------------

def test_unread_ga4_streams_are_not_absence(web, staff, phone, goo, db):
    assert give(phone, issue(web, staff), "google") == OK
    change(db, update(Connection).values(status="needs_action", reason="refresh_rejected"))
    goo.props[0]["streams"] = None
    assert give(phone, issue(web, staff), "google") == OK
    assert site(db, staff).ga4_property_id == "111"  # ресурс в аккаунте есть, потоки не прочитались
    change(db, update(Connection).values(status="needs_action"))
    goo.props = goo.props[1:]  # ресурса в полном списке нет
    assert give(phone, issue(web, staff), "google") == OK
    assert site(db, staff).ga4_property_id is None


@pytest.mark.parametrize("count, reason", [(1, "unavailable"), (21, "too_many")])
def test_only_unread_ga4_is_a_failure(web, staff, phone, goo, db, count, reason):
    goo.sites = []
    goo.props = [{"property_id": str(i), "streams": None} for i in range(1, count + 1)]
    assert give(phone, issue(web, staff), "google") == failed(reason)
    assert conn(db, staff, "google") is None


@pytest.mark.parametrize("count, code", [(1, "unavailable"), (21, "too_many")])
def test_unread_ga4_is_not_shown_as_no_resources(web, staff, phone, goo, db, count, code):
    goo.props = [{"property_id": str(i), "streams": None} for i in range(1, count + 1)]
    assert give(phone, issue(web, staff), "google") == OK
    got = web.post("/api/connections/google/discover", headers=staff).json()["analytics"]
    assert got == {"status": "error", "error": code, "items": []}


@pytest.mark.parametrize("count, status", [(99, "none"), (100, "error")])
def test_cut_lists_are_not_shown_as_no_resources(web, staff, phone, ya, goo, db, count, status):
    assert give(phone, issue(web, staff)) == OK and give(phone, issue(web, staff), "google") == OK
    goo.sites = [{"site_url": "https://s%d.ru/" % n, "verified": True} for n in range(count)]
    ya.counters = [{"id": i, "name": "", "site": "other.org"} for i in range(100, 100 + count)]
    google = web.post("/api/connections/google/discover", headers=staff).json()["search_console"]
    yandex = web.post("/api/connections/yandex/discover", headers=staff).json()["metrika"]
    for got in (google, yandex):
        assert (got["status"], got["items"]) == (status, [])
        assert got.get("error") == ("too_many" if count == 100 else None)


def test_only_counter_of_a_cut_list_is_not_chosen(web, staff, phone, ya, db):
    ya.counters = [ya.counters[0]] + [{"id": i, "name": "", "site": "other.org"} for i in range(100, 199)]
    assert give(phone, issue(web, staff)) == OK
    assert site(db, staff).metrika_counter_id is None


@pytest.mark.parametrize("create", [False, True])
def test_cut_list_is_not_absence(web, staff, phone, ya, goo, db, create):
    many = [{"id": i, "name": "", "site": "other.org"} for i in range(100, 200)]
    ya.hosts, ya.counters = [], many
    assert give(phone, issue(web, staff), create=create) == failed("too_many")
    assert conn(db, staff) is None
    ya.counters, ya.hosts = Yandex().counters, Yandex().hosts
    assert give(phone, issue(web, staff)) == OK
    goo.sites, goo.props = [{"site_url": f"https://s{i}.org/", "verified": True} for i in range(100)], []
    assert give(phone, issue(web, staff), "google") == failed("too_many")
    ya.counters = many  # счетчик мог остаться за пределом: выбор не снимаем и чужим аккаунт не считаем
    change(db, update(Connection).values(status="needs_action", reason="refresh_rejected"))
    assert give(phone, issue(web, staff)) == OK
    assert site(db, staff).metrika_counter_id == 11


def test_unread_list_keeps_the_selection(web, staff, phone, ya, db):
    assert give(phone, issue(web, staff)) == OK
    change(db, update(Connection).values(status="needs_action", reason="refresh_rejected"))
    ya.fail = {"metrika"}
    assert give(phone, issue(web, staff)) == failed("unavailable")
    assert site(db, staff).metrika_counter_id == 11 and conn(db, staff).status == "needs_action"


def test_unverified_resources_are_not_taken(web, staff, phone, ya, goo, db):
    ya.hosts[0]["verified"] = goo.sites[0]["verified"] = False
    token = issue(web, staff)
    assert give(phone, token) == UNPROVEN and give(phone, token, "google") == UNPROVEN
    row = site(db, staff)
    assert row.webmaster_host_id is None and row.gsc_site_url is None
    assert (row.metrika_counter_id, row.ga4_property_id) == (11, "111")


def test_resources_of_another_project_are_not_taken(web, staff, phone, ya, goo, db):
    """Тот же сайт в другом проекте сотрудника уже держит счетчик и ресурс GA4 (решение 814)."""
    other = create(web, "second.org")
    change(db, update(Site).where(Site.client_id == cid(other)).values(
        url="https://www.example.org", metrika_counter_id=11, ga4_property_id="111"))
    token = issue(web, staff)
    assert give(phone, token) == OK and give(phone, token, "google") == OK
    row = site(db, staff)
    assert row.metrika_counter_id is None and row.ga4_property_id is None
    for provider in invites.PROVIDERS:  # название другого проекта в списках доступа по ссылке не показываем
        got = web.post(f"/api/connections/{provider}/discover", headers=staff).json()
        assert "second.org" not in str(got) and '"in_other_project": {' not in str(got).replace("'", '"')


def test_ordinary_connection_drops_the_link_marks(web, staff, phone, ya, db):
    assert give(phone, issue(web, staff), create=True) == OK
    connections.save_tokens(db, cid(staff), None, "9001", y.Tokens("a", "r", 9999999999, None))
    got = conn(db, staff)
    assert got.delegated_domain is None and got.write_consent_at is None
    assert connections.summary(got)[0]["delegated"] is False


# ---- домен и отзыв --------------------------------------------------------------------------------------------------

def test_domain_is_locked_while_access_is_given_for_it(web, staff, phone, ya, db, gw):
    assert give(phone, issue(web, staff)) == OK
    resp = web.put("/api/site", headers=staff, json={"url": "other.org"})
    assert resp.status_code == 409 and resp.json() == {"error": "access_domain_locked"}
    assert web.put("/api/site", headers=staff, json={"url": "www.example.org"}).status_code == 200
    change(db, update(Connection).values(status="needs_action"))
    assert web.put("/api/site", headers=staff, json={"url": "other.org"}).json() == {"error": "access_domain_locked"}
    change(db, update(Connection).values(status="active"))
    change(db, update(Site).values(url="https://other.org"))  # обход маршрута: токен прежнего домена не работает
    with pytest.raises(y.OAuthError):
        connections.access(db, conn(db, staff), gw)
    with pytest.raises(y.OAuthError):
        connections.refresh(db, conn(db, staff), gw, lambda c: True)
    change(db, update(Site).values(url="https://example.org"))
    assert web.delete("/api/connections/yandex", headers=staff).status_code in (200, 204)
    assert web.put("/api/site", headers=staff, json={"url": "other.org"}).status_code == 200


def test_link_access_answer_does_not_mention_other_projects(web, staff, phone, goo, db):
    """Доступ по ссылке у Google не отзываем никогда: ответ и пояснение прежние, есть ли у сотрудника другие проекты."""
    assert give(phone, issue(web, staff), "google") == OK
    other = create(web, "second.example.org")
    connections.save_tokens(db, cid(other), conn(db, staff, "google").created_by, "",
                            y.Tokens("a", "r", 9999999999, g.GSC_SCOPE), provider="google")
    assert web.delete("/api/connections/google", headers=staff).json() == {"google_revoked": False}
    assert goo.revoked == []


def test_disconnect_and_deletion_keep_the_shared_google_grant(web, staff, phone, goo, db):
    assert give(phone, issue(web, staff), "google") == OK
    resp = web.delete("/api/connections/google", headers=staff)
    assert resp.json() == {"google_revoked": False}
    assert conn(db, staff, "google").access_token_enc is None and conn(db, staff, "google").delegated_domain is None
    assert give(phone, issue(web, staff), "google") == OK
    gateways = deletion_revoke.Gateways(google=goo)
    assert deletion_revoke._google(db, cid(staff), gateways) == "erased_client_must_revoke"
    assert goo.revoked == [] and conn(db, staff, "google").refresh_token_enc is None
    connections.save_tokens(db, cid(staff), None, "", y.Tokens("a", "r", 9999999999, g.GSC_SCOPE), provider="google")
    assert deletion_revoke._google(db, cid(staff), gateways) == "revoked" and goo.revoked == ["r"]


def test_tokens_are_encrypted_for_this_project(web, staff, phone, ya, db):
    assert give(phone, issue(web, staff)) == OK
    got = conn(db, staff)
    assert b"SECRET-ACCESS" not in got.access_token_enc
    assert crypto.decrypt(got.access_token_enc, cid(staff), "yandex", "access") == "SECRET-ACCESS-TOKEN-123"


# ---- блокировки -----------------------------------------------------------------------------------------------------

LOCKS = ("SELECT 1 FROM app_user FOR UPDATE NOWAIT", "SELECT 1 FROM client FOR UPDATE NOWAIT",
         "SELECT 1 FROM site FOR UPDATE NOWAIT", "SELECT 1 FROM access_invite FOR UPDATE NOWAIT",
         "SELECT 1 FROM access_invite_provider FOR UPDATE NOWAIT")


def _free(*names):
    with session_factory()() as other:
        for sql in LOCKS:
            if any(f"FROM {n} " in sql for n in names):
                try:
                    other.execute(text(sql))
                except OperationalError:
                    return False
        other.rollback()
    return True


def test_no_row_is_held_while_the_service_answers(web, staff, phone, ya, goo):
    token, held = issue(web, staff), []
    everything = ("app_user", "client", "site", "access_invite", "access_invite_provider")
    ya.hook = goo.hook = lambda: held.append(_free(*everything))
    give(phone, token), give(phone, token, "google")
    assert held == [True, True]


def test_lock_order_is_the_same_as_in_put_site(web, staff, phone, ya, db):
    """put_site держит строку человека и ждет клиента. Сохранение по ссылке, ожидая человека, клиента не держит."""
    token = issue(web, staff)
    state = begin(phone, token)["state"][0]
    answered = threading.Event()
    ya.hook = answered.set
    with session_factory()() as holder:
        holder.execute(text("SELECT 1 FROM app_user FOR UPDATE"))
        thread = threading.Thread(target=back, args=(phone, state))
        thread.start()
        assert answered.wait(10)
        waiting = ("SELECT count(*) FROM pg_stat_activity "
                   "WHERE datname = current_database() AND wait_event_type = 'Lock'")
        for _ in range(200):
            if db.scalar(text(waiting)):
                break
            db.rollback()
            threading.Event().wait(0.05)
        else:
            pytest.fail("сохранение не дошло до блокировки человека")
        assert _free("client", "site", "access_invite")
        holder.rollback()
    thread.join(10)
    assert not thread.is_alive() and conn(db, staff).status == "active"


def test_saving_by_link_does_not_hold_up_the_journal(web, staff, phone, ya, db):
    """Сотрудник работает с клиентом, пока тот подключает сервис по его ссылке: журнал сотрудника не ждет (#1496)."""
    state = begin(phone, issue(web, staff))["state"][0]
    person = db.scalar(select(AppUser.id))
    db.rollback()
    with paused_at(r"FROM membership .*FOR UPDATE$") as (reached, go):  # человек и клиент уже взяты
        thread = threading.Thread(target=back, args=(phone, state))
        thread.start()
        assert reached.wait(10)
        with session_factory()() as work:
            work.execute(text("SET LOCAL lock_timeout = '2s'"))
            work.execute(select(AppUser.id).where(AppUser.id == person).with_for_update(read=True, key_share=True))
        go.set()
        thread.join(10)
    assert not thread.is_alive() and conn(db, staff).status == "active"


def test_first_numbers_are_collected_at_once(web, staff, phone, ya, monkeypatch):
    asked = []
    monkeypatch.setattr(first_collect, "safely", lambda client_id, sources, *a: asked.append((client_id, sources)))
    token = issue(web, staff)
    give(phone, token, error="access_denied")
    assert asked == []
    give(phone, token)
    assert asked == [(cid(staff), first_collect.YANDEX)]


# ---- чужие адреса в общем ресурсе GA4 -------------------------------------------------------------------------------

@pytest.mark.parametrize("method", ["ga4_daily", "ga4_totals"])
def test_ga4_numbers_are_filtered_by_domain(method):
    seen_bodies = []
    api = GoogleApi(request=lambda *a: seen_bodies.append(a[3]) or {})
    getattr(api, method)("t", "12345", "2026-01-01", "2026-01-02", domain=HOST)
    rule = seen_bodies[0]["dimensionFilter"]["filter"]
    assert rule["fieldName"] == "hostName" and rule["inListFilter"]["values"] == [HOST, "www." + HOST]
    getattr(api, method)("t", "12345", "2026-01-01", "2026-01-02")
    assert "dimensionFilter" not in seen_bodies[1]


def test_google_error_is_not_absence(web, staff, phone, goo, monkeypatch):
    def down(token):
        raise GoogleApiError("unavailable")

    goo.gsc_sites, goo.props = down, []
    assert give(phone, issue(web, staff), "google") == failed("unavailable")


@pytest.mark.parametrize("path", ["/api/access-link", "/api/access-link/revoke", "/api/access-link/blog"])
def test_staff_row_is_locked_before_the_client(web, staff, db, path):
    """`put_site` держит человека и ждет клиента: выпуск и отзыв не должны держать клиента и ждать человека."""
    body = {"domain": HOST, **({"blog": "blog." + HOST} if path.endswith("/blog") else {})}
    client, person = cid(staff), db.scalar(select(AppUser.id))
    db.rollback()
    db.execute(select(AppUser.id).where(AppUser.id == person).with_for_update())
    got = []
    worker = threading.Thread(target=lambda: got.append(web.post(path, headers=staff, json=body)))
    worker.start()
    try:
        with session_factory()() as watch:
            for _ in range(100):
                if watch.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                                     "AND wait_event_type = 'Lock'")):
                    break
                watch.rollback()
                time.sleep(0.05)
            else:
                pytest.fail("запрос не дождался строки человека")
        db.execute(text("SET LOCAL lock_timeout = '2s'"))
        db.execute(select(Client.id).where(Client.id == client).with_for_update())
    finally:
        db.rollback()
        worker.join(30)
    assert got[0].status_code == (409 if "blog" in body else 200)  # блога здесь не предлагали


# ---- согласие на настройку вместе со ссылкой ------------------------------------------------------------------------

class Queue:
    """Проходы настройки сайта: запоминаем, не выполняем."""

    def __init__(self):
        self.jobs = []

    def submit(self, fn):
        self.jobs.append(fn)


@pytest.fixture
def queue(web, monkeypatch):
    fake = Queue()
    monkeypatch.setattr(site_setup, "_queued", set())
    app.dependency_overrides[site_setup.get_runner] = lambda: fake
    return fake


def offer(web, headers):
    data = web.get("/api/site/setup", headers=headers).json()
    return {"version": data["offer"]["version"], "actions": [a["code"] for a in data["offer"]["actions"]
                                                             if not a["separate"]]}


def ask(web, headers, consent):
    return web.post("/api/access-link", headers=headers, json={"domain": HOST, "setup": consent})


def row(db, headers):
    db.rollback()
    return db.scalar(select(SiteSetup).where(SiteSetup.client_id == cid(headers))
                     .execution_options(populate_existing=True))


def test_link_with_consent_starts_the_setup(web, staff, phone, ya, db, queue):
    consent = offer(web, staff)
    assert consent["actions"]
    resp = ask(web, staff, consent)
    assert resp.status_code == 200 and "#" in resp.json()["url"]
    setup = row(db, staff)
    assert len(queue.jobs) == 1  # первый проход сразу: карточка скажет, чего ждем
    assert (setup.status, setup.consent_source, setup.consent_actions) == ("active", "owner", consent["actions"])
    db.execute(update(SiteSetup).values(next_at=now() + timedelta(days=1)))
    db.commit()
    assert give(phone, urlsplit(resp.json()["url"]).fragment, create=True)["status"] == "connected"
    assert row(db, staff).next_at <= now()  # клиент подтвердил доступ: ближайший обход продолжит сам


def test_setup_waits_for_the_client_while_the_link_is_alive(web, staff, phone, ya, db, queue):
    def needs():
        return web.get("/api/site/setup", headers=staff).json()["needs"]

    token = urlsplit(ask(web, staff, offer(web, staff)).json()["url"]).fragment
    db.execute(update(SiteSetup).values(needs=[{"code": "connect_yandex"}]))
    db.commit()
    assert needs() == [{"code": "connect_yandex", "link": True}]
    phone.post("/access-link/skip", headers=H, json={"token": token, "provider": "yandex"})
    assert needs() == [{"code": "connect_yandex", "skipped": True}]  # клиент отказался: подключает сотрудник
    issue(web, staff)
    web.post("/api/access-link/revoke", headers=staff, json={"domain": HOST})
    assert needs() == [{"code": "connect_yandex"}]
    assert give(phone, issue(web, staff), create=True)["status"] == "connected"
    assert web.delete("/api/connections/yandex", headers=staff).status_code == 204
    db.execute(update(SiteSetup).values(needs=[{"code": "connect_yandex"}]))
    db.commit()
    assert needs() == [{"code": "connect_yandex"}]  # ссылка действует, но использована: ждать клиента нечего


class NoNetwork(site_setup.Deps):
    """Настоящий проход без обращений наружу: Яндекса нет, сайт не читается."""

    @staticmethod
    def yandex():
        return None, None  # любое обращение уронит проход

    @staticmethod
    def probe(url):
        raise AssertionError("сайт не читаем")


def test_confirmed_access_clears_the_request_before_the_next_pass(web, staff, phone, ya, gw, db, queue):
    """Живая проверка 22.12.2026, шаг 10: первый проход настоящий, клиент подтвердил, проход еще не прошел заново."""
    app.dependency_overrides[site_setup.get_deps] = NoNetwork

    def card():
        return web.get("/api/site/setup", headers=staff).json()

    token = urlsplit(ask(web, staff, offer(web, staff)).json()["url"]).fragment
    queue.jobs.pop()()
    assert [(n["code"], n.get("link")) for n in card()["needs"]] == [("connect_yandex", True)]
    assert give(phone, token, create=True)["status"] == "connected"
    now_ = card()
    assert (now_["yandex"], now_["needs"]) == (True, []) and len(queue.jobs) == 1  # новый проход уже поставлен
    # причину дописал проход, начатый до подтверждения: подключенный Яндекс подключать не просим
    db.execute(update(SiteSetup).values(needs=[{"code": "connect_yandex"}, {"code": "site_closed"}]))
    db.commit()
    assert card()["needs"] == [{"code": "site_closed"}]


def test_own_yandex_continues_the_setup_at_once(web, staff, ya, gw, db, queue):
    body = offer(web, staff)
    assert web.post("/api/site/setup", headers=staff, json=body).status_code == 202
    db.execute(update(SiteSetup).values(needs=[{"code": "connect_yandex"}]))
    db.commit()
    queue.jobs.clear()
    site_setup._queued.clear()
    start = web.post("/api/connections/yandex/start", headers=staff)
    assert start.status_code == 200, start.text
    state = parse_qs(urlsplit(start.json()["url"]).query)["state"][0]
    done = web.get("/auth/yandex/callback", params={"code": "own", "state": state})
    assert "connected=1" in done.headers["location"]
    assert row(db, staff).needs == [] and len(queue.jobs) == 1


def test_refused_link_does_not_start_the_setup(web, staff, phone, ya, db, queue):
    assert give(phone, issue(web, staff), create=True)["status"] == "connected"
    body = {"domain": HOST, "forget": True, "setup": offer(web, staff)}
    assert web.post("/api/access-link", headers=staff, json=body).json() == {"error": "still_connected"}
    assert row(db, staff) is None and queue.jobs == []


def test_link_does_not_touch_a_running_setup(web, staff, db, queue):
    consent = offer(web, staff)
    ask(web, staff, {**consent, "actions": ["webmaster_add"]})
    first = row(db, staff).consent_at
    assert ask(web, staff, consent).status_code == 200
    setup = row(db, staff)
    assert setup.consent_actions == ["webmaster_add"] and setup.consent_at == first


@pytest.mark.parametrize("state", ["done", "expired"])
def test_link_does_not_restart_a_finished_setup(web, staff, db, queue, state):
    consent = offer(web, staff)
    ask(web, staff, consent)
    change(db, update(SiteSetup).values(status=state, consent_actions=["webmaster_add"], needs=[{"code": "x"}]))
    before, jobs = row(db, staff).updated_at, len(queue.jobs)
    assert ask(web, staff, consent).status_code == 200
    setup = row(db, staff)
    assert (setup.status, setup.consent_actions, setup.updated_at) == (state, ["webmaster_add"], before)
    assert len(queue.jobs) == jobs


@pytest.mark.parametrize("step, link", [("pending", True), ("waiting", True), ("failed", True), ("skipped", False),
                                        ("missing", None)])
def test_who_connects_yandex_depends_on_the_client_step(web, staff, db, queue, step, link):
    ask(web, staff, offer(web, staff))
    change(db, update(SiteSetup).values(needs=[{"code": "connect_yandex"}, {"code": "x"}]),
           invites._step.update().where(invites._step.c.provider == "yandex").values(status=step))
    got = web.get("/api/site/setup", headers=staff).json()["needs"]
    mark = {"link": True} if link else {"skipped": True} if link is False else {}
    assert got == [{"code": "connect_yandex", **mark}, {"code": "x"}]


@pytest.mark.parametrize("change, status, code", [
    ({"version": "old"}, 409, "consent_outdated"), ({"actions": ["nope"]}, 422, "bad_action"),
    ({"actions": ["account_checked"]}, 422, "bad_action"), ({"actions": ["counter_new"]}, 422, "bad_action")])
def test_bad_consent_issues_no_link(web, staff, db, queue, change, status, code):
    resp = ask(web, staff, {**offer(web, staff), **change})
    assert (resp.status_code, resp.json()["error"]) == (status, code)
    assert row(db, staff) is None and invites.statuses(db, cid(staff)) is None
