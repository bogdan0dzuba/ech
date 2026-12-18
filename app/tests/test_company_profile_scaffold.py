"""«О компании» с автозаполнением, пакет П0 (решение 935, docs/COMPANY-PROFILE.md): таблицы, выключатель по id клиента,
права маршрутов и режим «поддержка». Логики извлечения и черновика еще нет: маршруты это заглушки контракта."""
import uuid

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError

from echo_api import config, projects, support
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import (
    AppUser,
    Client,
    CompanyProfileChange,
    CompanyProfileConfirm,
    CompanyProfileDraft,
    CompanyProfileFact,
    CompanyProfileRun,
    Membership,
    Site,
)

H = {"Origin": ORIGIN}
ID_A = "aaaaaaaa-1111-4111-8111-bbbbbbbbbbbb"
ID_B = "cccccccc-2222-4222-8222-dddddddddddd"
TABLES = ("company_profile_run", "company_profile_fact", "company_profile_draft", "company_profile_change",
          "company_profile_confirm")
GET_PATHS = ("/api/company-profile", "/api/company-profile/changes", "/api/company-profile/sources?item=x")
WRITES = (
    ("POST", "/api/company-profile/start", None),
    ("PATCH", "/api/company-profile/draft", {"version": 1, "ops": []}),
    ("POST", "/api/company-profile/confirm", {"version": 1, "seen_version": 1}),
    ("POST", "/api/company-profile/refresh", None),
    ("POST", "/api/company-profile/changes/decide", {"version": 1, "ids": [], "accept": True}),
)


# --- выключатель -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("raw,mode", [
    (None, "off"), ("", "off"), ("off", "off"), ("all", "all"), ("ALL", "off"), ("on", "off"),
    (" all ", "off"), ("all\r", "off"), ("\u00a0all", "off"),  # края значения без допусков, как у echo-ctl
    ("true", "off"), ("clients:", "off"), ("clients:" + ID_A, "clients:" + ID_A),
    ("clients:%s,%s" % (ID_A, ID_B), "clients:%s,%s" % (ID_A, ID_B)),
    ("clients:%s\n" % ID_A, "off"),  # хвостовой перевод строки в id
    ("clients:ivanov-shop", "off"),  # slug вместо id не принимается
    ("clients:" + ID_A.upper(), "off"),  # только строчные: сравнение без допусков
    ("clients:%s, %s" % (ID_A, ID_B), "off"),  # пробел внутри списка
    ("clients:%s,%s" % (ID_A, ID_A), "off"),  # повтор
    ("clients:%s,all" % ID_A, "off"),
    ("clients:" + ",".join(str(uuid.uuid4()) for _ in range(21)), "off"),  # больше 20
    ("clients:" + ",".join(str(uuid.uuid4()) for _ in range(20)), None),  # ровно 20 можно
])
def test_switch_parsing_makes_every_mistake_off(raw, mode, monkeypatch):
    """Ошибка в значении выключает функцию и никогда не включает ее для всех."""
    if raw is None:
        monkeypatch.delenv("ECHO_COMPANY_PROFILE", raising=False)
    else:
        monkeypatch.setenv("ECHO_COMPANY_PROFILE", raw)
    got = config.get_settings().company_profile
    assert got == (mode if mode is not None else raw)


def test_enabled_for_by_client_id(monkeypatch):
    monkeypatch.delenv("ECHO_COMPANY_PROFILE", raising=False)
    assert not config.enabled_for(ID_A)
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "clients:%s,%s" % (ID_A, ID_B))
    assert config.enabled_for(ID_A) and config.enabled_for(uuid.UUID(ID_B)) and config.enabled_for(ID_A.upper())
    assert not config.enabled_for(str(uuid.uuid4()))
    assert not config.enabled_for("ivanov-shop")  # slug клиента не совпадает ни с чем
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "all")
    assert config.enabled_for(str(uuid.uuid4()))
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "off")
    assert not config.enabled_for(ID_A)


# --- таблицы ---------------------------------------------------------------------------------------------------

def _fks(db, table):
    out = {}
    for fk in inspect(db.get_bind()).get_foreign_keys(table):
        out[tuple(fk["constrained_columns"])] = (fk["referred_table"], tuple(fk["referred_columns"]),
                                                  (fk["options"].get("ondelete") or "").upper())
    return out


def test_schema_keys_cascades_and_indexes(db):
    insp = inspect(db.get_bind())
    for t in TABLES:
        assert t in insp.get_table_names()
        assert _fks(db, t)[("client_id",)] == ("client", ("id",), "CASCADE"), t
    assert _fks(db, "company_profile_run")[("site_id", "client_id")] == ("site", ("id", "client_id"), "CASCADE")
    assert _fks(db, "company_profile_fact")[("run_id", "client_id")] == (
        "company_profile_run", ("id", "client_id"), "CASCADE")
    # ссылки на человека не каскадные: удаление человека не стирает клиентские данные
    user_links = {
        "company_profile_run": ("requested_by",), "company_profile_draft": ("updated_by", "confirmed_by"),
        "company_profile_change": ("decided_by",), "company_profile_confirm": ("user_id",)}
    for t, cols in user_links.items():
        for col in cols:
            assert _fks(db, t)[(col,)] == ("app_user", ("id",), "SET NULL"), (t, col)
    indexed = {i["name"] for t in TABLES for i in insp.get_indexes(t)}
    assert {"ix_company_profile_run_client", "ix_company_profile_fact_run", "ix_company_profile_change_client",
            "ix_company_profile_confirm_client"} <= indexed


def _client_with_site(db, slug="a"):
    client = Client(name="К " + slug, slug=slug)
    db.add(client)
    db.flush()
    site = Site(client_id=client.id, url="https://%s.example.ru" % slug)
    db.add(site)
    db.flush()
    return client, site


def test_cascade_from_client_and_foreign_site_is_rejected(db):
    a, site_a = _client_with_site(db, "a")
    b, site_b = _client_with_site(db, "b")
    run = CompanyProfileRun(client_id=a.id, site_id=site_a.id, host="a.example.ru", trigger="start")
    db.add(run)
    db.flush()
    db.add_all([
        CompanyProfileFact(run_id=run.id, client_id=a.id, field="services", kind="service", value="Ремонт",
                           quote="Ремонт квартир", page_path="/uslugi", rule="list_item"),
        CompanyProfileDraft(client_id=a.id, host="a.example.ru"),
        CompanyProfileChange(client_id=a.id, run_id=run.id, field="services", action="add", new_text="Ремонт"),
        CompanyProfileConfirm(client_id=a.id, fields=["services"]),
    ])
    db.commit()
    # чужой сайт составным ключом не сослать (решение 88)
    db.add(CompanyProfileRun(client_id=a.id, site_id=site_b.id, host="b.example.ru", trigger="start"))
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()
    # факт чужого запуска не сослать
    db.add(CompanyProfileFact(run_id=run.id, client_id=b.id, field="services", kind="service", value="x", quote="x",
                              page_path="/", rule="r"))
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()
    # старый запуск удаляют по хранению: факты уходят, предложение остается со снимком источника
    db.delete(db.get(CompanyProfileRun, run.id))
    db.commit()
    assert db.scalar(select(CompanyProfileFact.id)) is None
    assert db.scalar(select(CompanyProfileChange.id)) is not None
    db.execute(text("DELETE FROM client WHERE id = :i"), {"i": a.id})
    db.commit()
    for model in (CompanyProfileRun, CompanyProfileFact, CompanyProfileDraft, CompanyProfileChange,
                  CompanyProfileConfirm):
        assert db.scalar(select(model).limit(1)) is None, model


def test_check_constraints_close_values(db):
    a, site = _client_with_site(db)
    for bad in (CompanyProfileRun(client_id=a.id, site_id=site.id, host="h", trigger="cron"),
                CompanyProfileRun(client_id=a.id, site_id=site.id, host="h", trigger="start", status="weird"),
                CompanyProfileChange(client_id=a.id, field="f", action="delete"),
                CompanyProfileChange(client_id=a.id, field="f", action="add", status="maybe")):
        db.add(bad)
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()
        a, site = _client_with_site(db, uuid.uuid4().hex[:6])


def test_user_deletion_keeps_client_data(db):
    a, site = _client_with_site(db)
    user = AppUser(platform_role="client", yandex_uid="77", yandex_login="u77", display_name="У")
    db.add(user)
    db.flush()
    db.add(CompanyProfileConfirm(client_id=a.id, user_id=user.id, fields=["services"]))
    db.add(CompanyProfileDraft(client_id=a.id, host="h", updated_by=user.id, confirmed_by=user.id))
    db.commit()
    db.delete(user)
    db.commit()
    assert db.scalar(select(CompanyProfileConfirm.user_id)) is None
    draft = db.scalar(select(CompanyProfileDraft))
    assert draft is not None and draft.updated_by is None and draft.confirmed_by is None


# --- маршруты ---------------------------------------------------------------------------------------------------

def cid_of(web):
    return web.get("/api/me").json()["client"]["id"]


@pytest.fixture
def owner(web, gw, monkeypatch):
    sign_in(web)
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "clients:" + cid_of(web))
    return web


def call(client, method, path, body=None, **kw):
    return client.request(method, path, json=body, headers={**H, **kw.pop("headers", {})}, **kw)


def test_off_by_default_every_route_is_404_feature_off(web, monkeypatch):
    sign_in(web)
    monkeypatch.delenv("ECHO_COMPANY_PROFILE", raising=False)
    for path in GET_PATHS:
        r = call(web, "GET", path)
        assert (r.status_code, r.json()) == (404, {"error": "feature_off"}), path
    for method, path, body in WRITES:
        r = call(web, method, path, body)
        assert (r.status_code, r.json()) == (404, {"error": "feature_off"}), path
    # прежняя анкета работает при любом значении выключателя
    assert web.get("/api/brief").status_code == 200
    assert call(web, "PUT", "/api/brief", {"data": {"company": "Ромашка"}}).status_code == 200


def test_switch_names_clients_by_id_not_by_slug(web, db, monkeypatch):
    sign_in(web)
    cid = cid_of(web)
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "clients:" + str(uuid.uuid4()))
    assert call(web, "GET", "/api/company-profile").json() == {"error": "feature_off"}
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "clients:" + cid)
    assert call(web, "GET", "/api/company-profile").status_code == 200
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "all")
    assert call(web, "GET", "/api/company-profile").status_code == 200
    slug = db.scalar(select(Client.slug).where(Client.id == uuid.UUID(cid)))
    assert slug
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "clients:" + slug)  # slug в значении не принимается: это off
    assert call(web, "GET", "/api/company-profile").json() == {"error": "feature_off"}


def test_get_is_empty_state_without_side_effects(owner, db):
    r = call(owner, "GET", "/api/company-profile")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["enabled"] is True and body["analysis"]["status"] == "not_started"
    assert set(body) == {"enabled", "analysis", "fields", "questions", "changes_pending", "version", "saved_at",
                         "confirmed_at", "needs_confirm", "unseen", "required_missing"}
    assert call(owner, "GET", "/api/company-profile/changes").json() == {"changes": []}
    assert call(owner, "GET", "/api/company-profile/sources?item=abc").json() == {"error": "item_not_found"}
    for model in (CompanyProfileRun, CompanyProfileFact, CompanyProfileDraft, CompanyProfileChange,
                  CompanyProfileConfirm):
        assert db.scalar(select(model).limit(1)) is None  # GET ничего не запускает и не пишет


def test_sources_requires_a_short_item(owner):
    assert call(owner, "GET", "/api/company-profile/sources").status_code == 422
    assert call(owner, "GET", "/api/company-profile/sources?item=").status_code == 422
    assert call(owner, "GET", "/api/company-profile/sources?item=" + "x" * 65).status_code == 422


def test_writes_are_stubs_with_strict_bodies(owner):
    for method, path, body in WRITES:
        r = call(owner, method, path, body)
        assert (r.status_code, r.json()) == (501, {"error": "not_implemented"}), path
    for method, path, body in WRITES:
        if body is not None:
            assert call(owner, method, path, {**body, "extra": 1}).status_code == 422, path  # лишние поля запрещены
    assert call(owner, "PATCH", "/api/company-profile/draft", {"version": "1", "ops": []}).status_code == 422
    too_many = [{"op": "set_text", "field": "services"}] * 201
    assert call(owner, "PATCH", "/api/company-profile/draft", {"version": 1, "ops": too_many}).status_code == 422
    assert call(owner, "POST", "/api/company-profile/changes/decide",
                {"version": 1, "ids": ["x"] * 201, "accept": True}).status_code == 422
    assert call(owner, "POST", "/api/company-profile/changes/decide",
                {"version": 1, "ids": [], "accept": "yes"}).status_code == 422
    # пределы длины и числа: seen, значение правки, идентификаторы
    assert call(owner, "POST", "/api/company-profile/confirm",
                {"version": 1, "seen_version": 1, "seen": ["x"] * 41}).status_code == 422
    assert call(owner, "PATCH", "/api/company-profile/draft", {"version": 1, "ops": [
        {"op": "set_text", "field": "services", "value": "я" * 6001}]}).status_code == 422
    assert call(owner, "PATCH", "/api/company-profile/draft", {"version": 1, "ops": [
        {"op": "set_text", "field": "f" * 65}]}).status_code == 422
    assert call(owner, "PATCH", "/api/company-profile/draft", {"version": 1, "ops": [
        {"op": "set_text", "field": "services", "value": "я" * 6000}]}).status_code == 501


def test_anonymous_gets_401_before_the_switch(web, monkeypatch):
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "all")
    anon = TestClient(app, follow_redirects=False)
    for path in GET_PATHS:
        assert call(anon, "GET", path).status_code == 401, path
    for method, path, body in WRITES:
        assert call(anon, method, path, body).status_code == 401, path


def test_until_roles_890_any_member_writes_and_foreign_project_is_closed(owner, db, gw):
    own = cid_of(owner)
    gw.info = y.YandexUser("2002", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-2")
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "petr"))
    db.add(Membership(user_id=uid, client_id=uuid.UUID(own), role="member"))
    db.commit()
    at = {projects.HEADER: own}
    assert call(petr, "GET", "/api/company-profile", headers=at).status_code == 200
    # пока в схеме нет роли editor (решение 890), пишет любой член проекта, как PUT /api/brief
    assert call(petr, "POST", "/api/company-profile/start", headers=at).status_code == 501
    # не член проекта: проект запроса не найден, данные клиента не отдаются
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    olga = TestClient(app, follow_redirects=False)
    sign_in(olga, "code-3")
    r = call(olga, "GET", "/api/company-profile", headers=at)
    assert (r.status_code, r.json()) == (404, {"error": "project_not_found"})


def test_role_outside_editor_roles_cannot_write_and_switch_goes_first(owner, db, monkeypatch):
    """Роль вне EDITOR_ROLES записи не получает (чтение остается); выключатель проверяется раньше роли."""
    from echo_api import company_profile_routes as routes

    monkeypatch.setattr(routes, "EDITOR_ROLES", ("owner",))
    own = cid_of(owner)
    db.execute(text("UPDATE membership SET role = 'member' WHERE client_id = :c"), {"c": own})
    db.commit()
    for method, path, body in WRITES:
        r = call(owner, method, path, body)
        assert (r.status_code, r.json()) == (403, {"error": "editor_only"}), path
    assert call(owner, "GET", "/api/company-profile").status_code == 200
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "off")  # выключатель раньше роли: вне значения запись тоже 404
    for method, path, body in WRITES:
        r = call(owner, method, path, body)
        assert (r.status_code, r.json()) == (404, {"error": "feature_off"}), path


def test_editor_roles_follow_membership_roles():
    """Растяжка решения 890: `member` это наблюдатель. Когда в схему придет роль `editor`, `member` обязан уйти из
    EDITOR_ROLES (иначе наблюдатель получит запись «О компании», а редактор 403): тест упадет в PR ролей 890."""
    from echo_api import company_profile_routes as routes

    check = next(c for c in Membership.__table__.constraints if getattr(c, "name", None) == "ck_membership_role")
    roles = str(check.sqltext)
    if "editor" in roles:
        assert "member" not in routes.EDITOR_ROLES and "editor" in routes.EDITOR_ROLES
    else:
        assert set(routes.EDITOR_ROLES) == {"owner", "member"}  # временно, до кода ролей решения 890


def test_cabinet_editor_roles_match_server():
    """Кабинет решает, показывать ли форму правки «О компании», по COMPANY_EDITOR_ROLES
    (web/src/screens/CompanyProfile.tsx). Список обязан совпадать с EDITOR_ROLES сервера, иначе наблюдатель увидит
    форму и получит 403 или редактор ее не увидит."""
    import re
    from pathlib import Path

    from echo_api import company_profile_routes as routes

    src = (Path(__file__).resolve().parents[2] / "web/src/screens/CompanyProfile.tsx").read_text(encoding="utf-8")
    m = re.search(r"COMPANY_EDITOR_ROLES: readonly MembershipRole\[\] = \[([^\]]*)\]", src)
    assert m, "COMPANY_EDITOR_ROLES не найден в CompanyProfile.tsx"
    assert sorted(re.findall(r'"([a-z_]+)"', m.group(1))) == sorted(routes.EDITOR_ROLES)


def test_write_routes_all_depend_on_editor():
    """Контроль полноты (docs/TEAM.md, 2.1): каждая изменяющая ручка этого раздела требует editor, а чтение reader."""
    from echo_api import company_profile_routes as routes

    seen = set()
    for route in routes.router.routes:
        path = route.path
        deps = {d.call for d in route.dependant.dependencies}
        for method in route.methods:
            seen.add((method, path))
            if method == "GET":
                assert routes.reader in deps, path
            else:
                assert routes.writer in deps, (method, path)
    assert seen == {("GET", "/api/company-profile"), ("POST", "/api/company-profile/start"),
                    ("PATCH", "/api/company-profile/draft"), ("POST", "/api/company-profile/confirm"),
                    ("POST", "/api/company-profile/refresh"), ("GET", "/api/company-profile/changes"),
                    ("POST", "/api/company-profile/changes/decide"), ("GET", "/api/company-profile/sources")}
    published = app.openapi()["paths"]  # роутер подключен к приложению
    for _method, path in seen:
        assert path in published, path


# --- режим «поддержка» ------------------------------------------------------------------------------------------

def test_support_reads_but_never_writes(web, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    cid = cid_of(petr)
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "clients:" + cid)
    assert web.post("/api/support/start", json={"client_id": cid, "reason": "Проверка"}, headers=H).status_code == 200
    for path in GET_PATHS:
        assert call(web, "GET", path).status_code in (200, 404), path  # GET пропущен поддержкой (404 item_not_found)
    assert call(web, "GET", "/api/company-profile").status_code == 200
    assert call(web, "GET", "/api/company-profile/changes").status_code == 200
    assert call(web, "GET", "/api/company-profile/sources?item=x").json() == {"error": "item_not_found"}
    for method, path, body in WRITES:
        r = call(web, method, path, body)
        assert (r.status_code, r.json()) == (403, {"error": "support_read_only"}), path
    assert "/api/company-profile" in support.ALLOWED_GET
    # в режиме поддержки выключатель смотрит клиента кабинета, а не админа: для другого id маршрута нет
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "clients:" + str(uuid.uuid4()))
    assert call(web, "GET", "/api/company-profile").json() == {"error": "feature_off"}
