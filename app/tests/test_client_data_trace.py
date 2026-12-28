"""След сотрудника в журнале клиента и закрытие прежних сеансов при выдаче роли (Issue #629)."""
import re
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update
from test_admin_ai_keys import staff_user
from test_team_project import H, boss, close_sections, login, project, staff, user_id  # noqa: F401

from echo_api import admin_routes, team_project
from echo_api.main import app
from echo_api.models import AccessGrant, AuditLog, Client, Membership, PlatformAuditLog, UserSession, now

pytestmark = pytest.mark.real_mfa

# Маршруты админки с id клиента в пути, которым след не нужен. Причина обязательна.
NO_TRACE = {
    "/api/admin/finance/": "учет компании: платежи и статус, данных кабинета нет, действия пишутся в журнал",
}


def views(db, pid):
    db.expire_all()
    return db.scalars(select(AuditLog).where(AuditLog.client_id == uuid.UUID(pid),
                                             AuditLog.action == "support.view")).all()


def client_routes():
    """(путь, методы, зависимость) всех маршрутов админки, где в пути стоит id клиента."""
    return [(p, m, d) for p, m, d in admin_routes.api_routes(app)
            if p.startswith("/api/admin/") and "{client_id}" in p]


def guards(dependant):
    for d in dependant.dependencies:
        yield d.call
        yield from guards(d)


@pytest.fixture
def other(boss, db, gw):  # noqa: F811
    """Чужой клиентский проект и вошедший администратор с правами по умолчанию."""
    pid = project(login(gw, "4004", "petr"), "Клиент", "client.example")
    return pid, staff(boss, gw)


def test_every_admin_route_with_client_in_path_is_covered():
    """Новый маршрут /api/admin/.../{client_id}/... либо пишет след, либо внесен в NO_TRACE с причиной."""
    routes = client_routes()
    assert len(routes) > 80  # список не опустел
    for path, methods, dependant in routes:
        if path.startswith(tuple(NO_TRACE)):
            continue
        assert path.startswith(team_project.CLIENT_DATA), path
        calls = list(guards(dependant))
        assert any(c is admin_routes.require_super or getattr(c, "traced", False) for c in calls), (path, methods)


def test_reading_client_brief_in_admin_leaves_one_trace_a_day(other, db):
    pid, admin = other
    assert views(db, pid) == []
    for _ in range(3):
        assert admin.get(f"/api/admin/clients/{pid}/brief-public").status_code == 200
    rows = views(db, pid)
    assert [(r.actor_user_id, r.actor_role) for r in rows] == [(user_id(db, "olga"), "admin")]
    db.execute(update(AuditLog).where(AuditLog.id == rows[0].id).values(created_at=now() - timedelta(hours=25)))
    db.commit()
    assert admin.get(f"/api/admin/clients/{pid}/overview").status_code == 200
    assert len(views(db, pid)) == 2


def test_every_read_route_leaves_trace(other, boss, db):  # noqa: F811
    """Каждый GET по отдельности: шаблон пути доходит до проверки прав, а не только совпадает на бумаге. Суперадмин
    проходит все разделы и require_super."""
    pid, _ = other
    paths = [p for p, methods, _ in client_routes() if "GET" in methods and not p.startswith(tuple(NO_TRACE))]
    assert len(paths) > 20
    for path in paths:
        db.execute(AuditLog.__table__.delete().where(AuditLog.action == "support.view"))
        db.commit()
        r = boss.get(path.replace("{client_id}", pid))
        assert r.status_code < 500, (path, r.text)
        assert len(views(db, pid)) == 1, path


def test_changing_client_leaves_trace_too(other, db):
    pid, admin = other
    r = admin.post(f"/api/admin/clients/{pid}/publishing/pause", json={"reason": "проверка"}, headers=H)
    assert r.status_code == 200, r.text
    assert len(views(db, pid)) == 1
    db.execute(AuditLog.__table__.delete())
    db.commit()
    admin.post(f"/api/admin/publications/{pid}/{uuid.uuid4()}/retry", json={}, headers=H)
    assert len(views(db, pid)) == 1


def test_no_trace_without_right_or_client(other, boss, db):  # noqa: F811
    pid, admin = other
    close_sections(boss, db, "olga")
    assert admin.get(f"/api/admin/clients/{pid}/brief-public").status_code == 403
    assert views(db, pid) == []
    for missing in (uuid.uuid4(), "не-ид"):  # ни ошибки сервера, ни записи
        assert boss.get(f"/api/admin/clients/{missing}/brief-public").status_code in (404, 422)
    assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == "support.view")) == 0


@pytest.mark.parametrize("sections", [("clients",), ("finance",), ("service_packages",), ()])
def test_refused_request_leaves_no_trace(boss, db, gw, sections):  # noqa: F811
    """Отказ в праве на любом маршруте, в том числе там, где проверок две, просмотром не считается."""
    pid = project(login(gw, "4004", "petr"), "Клиент", "client.example")
    admin = staff_user(gw, db, sections=sections)
    refused = 0
    for path, methods, _ in client_routes():
        url = re.sub(r"\{\w+\}", str(uuid.uuid4()), path.replace("{client_id}", pid))
        for method in methods - {"HEAD", "OPTIONS"}:
            db.execute(AuditLog.__table__.delete().where(AuditLog.action == "support.view"))
            db.commit()
            r = admin.request(method, url, headers=H, json=None if method == "GET" else {})
            if r.status_code == 403 and r.json()["error"] in ("section_closed", "super_admin_only"):
                refused += 1
                assert views(db, pid) == [], (method, path)
    assert refused > 10


@pytest.mark.parametrize("form", ["{}", "%7B{}%7D", "%7B" * 20 + "{}" + "%7D" * 20, "urn:uuid:{}"])
def test_any_accepted_form_of_id_leaves_trace(other, db, form):
    pid, admin = other
    for path in ("brief-public", "overview"):
        db.execute(AuditLog.__table__.delete().where(AuditLog.action == "support.view"))
        db.commit()
        r = admin.get(f"/api/admin/clients/{form.format(pid)}/{path}")
        assert len(views(db, pid)) == 1 or r.status_code in (404, 422), (path, r.status_code)


@pytest.mark.parametrize("case", ["own", "internal", "deleted"])
def test_no_trace_for_own_internal_and_deleted(other, db, case):
    pid, admin = other
    if case == "own":
        db.add(Membership(client_id=uuid.UUID(pid), user_id=user_id(db, "olga"), role="member"))
    elif case == "internal":
        db.execute(update(Client).where(Client.id == uuid.UUID(pid)).values(internal=True))
    else:
        db.execute(update(Client).where(Client.id == uuid.UUID(pid)).values(status="deleted"))
    db.commit()
    assert admin.get(f"/api/admin/clients/{pid}/brief-public").status_code < 500
    assert views(db, pid) == []


# ---- выдача роли закрывает прежние входы ----


def test_grant_closes_earlier_sessions(boss, db, gw):  # noqa: F811
    old = login(gw, "3003", "olga")
    bystander = login(gw, "4004", "petr")
    r = boss.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    assert r.status_code in (200, 201), r.text
    assert old.get("/api/me").status_code == 401
    assert bystander.get("/api/me").status_code == 200 and boss.get("/api/me").status_code == 200
    log = db.scalar(select(PlatformAuditLog).where(PlatformAuditLog.action == "admin.grant"))
    assert log.detail["sessions_ended"] == 1
    assert login(gw, "3003", "olga").get("/api/me").status_code == 200


def test_invite_used_closes_earlier_sessions_but_not_this_login(boss, db, gw):  # noqa: F811
    old = login(gw, "3003", "olga")
    db.add(AccessGrant(kind="admin_invite", identity="ya:olga", expires_at=now() + timedelta(days=7)))
    db.commit()
    fresh = login(gw, "3003", "olga")
    assert old.get("/api/me").status_code == 401
    assert fresh.get("/api/me").status_code == 200
    live = db.scalar(select(func.count()).select_from(UserSession).where(
        UserSession.user_id == user_id(db, "olga")))
    assert live == 1
    log = db.scalar(select(PlatformAuditLog).where(PlatformAuditLog.action == "admin.invite_used"))
    assert log.detail["sessions_ended"] == 1
