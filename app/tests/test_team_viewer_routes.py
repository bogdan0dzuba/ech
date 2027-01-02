"""Чужой кабинет на чтение по каждому маршруту (решение 1666): тесты независимой приемки."""
import uuid

import pytest
from helpers import ORIGIN
from sqlalchemy import select
from test_team_project import boss, login, project, staff, user_id  # noqa: F401

from echo_api import (
    article_ai,
    article_card,
    article_contribution,
    article_results,
    echo_results,
    monthly_report,
    page_edit_routes,
    projects,
    site_edit_routes,
    site_setup_routes,
    strategy_routes,
)
from echo_api.models import AuditLog, Client, Membership

pytestmark = pytest.mark.real_mfa


def test_every_google_route_hides_numbers_from_viewer(boss, db, gw, monkeypatch):  # noqa: F811
    lead = staff(boss, gw)
    pid = project(lead, "Клиент", "client.example")
    seen = []
    for module, name in ((article_ai, "view"), (article_card, "build"), (article_contribution, "view"),
                         (article_results, "build_view"), (echo_results, "view"),
                         (monthly_report, "month_view"), (strategy_routes.svc, "view")):
        monkeypatch.setattr(module, name, lambda *a, **k: seen.append(k["hide_google"]) or {})
    paths = (f"/api/articles/{uuid.uuid4()}/card", "/api/site/articles-contribution", "/api/published/results",
             "/api/site/articles-ai", "/api/home/results", "/api/reports/monthly/2026-11", "/api/strategy")
    for who, hidden in ((boss, True), (lead, False)):
        for path in paths:
            seen.clear()
            assert who.get(path, headers={projects.HEADER: pid}).status_code == 200, path
            assert seen == [hidden], path


def test_viewer_sees_no_weak_pages_and_no_setup_code(boss, db, gw, monkeypatch):  # noqa: F811
    lead = staff(boss, gw)
    pid = project(lead, "Клиент", "client.example")
    monkeypatch.setattr(page_edit_routes.pe, "view", lambda *a: {"edits": [{"auto": True}]})
    monkeypatch.setattr(site_edit_routes.se, "view", lambda *a: {"auto": True})
    monkeypatch.setattr(site_edit_routes.se, "hide_auto", lambda out: {"auto": False})
    monkeypatch.setattr(site_setup_routes.ss, "view", lambda *a: {
        "values": {"verification_code": "code1", "verification_tag": "code1"},
        "needs": [{"code": "x", "account": "code1"}]})
    for who, open_ in ((boss, False), (lead, True)):
        head = {projects.HEADER: pid}
        assert who.get("/api/site/page-edit", headers=head).json()["edits"][0]["auto"] is open_
        assert who.get("/api/site/edit", headers=head).json()["auto"] is open_
        assert ("code1" in who.get("/api/site/setup", headers=head).text) is open_


@pytest.mark.parametrize("path", ["/api/site/page-watch", "/api/site/page-improve", "/api/site/page-lift",
                                  "/api/me/deletion-request"])
def test_viewer_closed_reads_are_named(boss, db, gw, path):  # noqa: F811
    """Список назван явно: маршрут с числами Google, добавленный в VIEWER_GET по ошибке, обязан уронить тест."""
    pid = project(staff(boss, gw), "Клиент", "client.example")
    assert boss.get(path, headers={projects.HEADER: pid}).json() == {"error": "support_forbidden"}


def test_viewer_reads_social_posts_like_the_client(boss, db, gw):  # noqa: F811
    lead = staff(boss, gw)
    head = {projects.HEADER: project(lead, "Клиент", "client.example")}
    seen = [who.get("/api/site/post-results", headers=head) for who in (boss, lead)]
    assert [r.status_code for r in seen] == [200, 200] and seen[0].json() == seen[1].json()


def test_internal_project_led_by_staff_is_view_only(boss, db, gw):  # noqa: F811
    pid = project(staff(boss, gw), "Наш", "our.example")
    db.get(Client, uuid.UUID(pid)).internal = True
    db.commit()
    assert boss.get("/api/me", headers={projects.HEADER: pid}).json()["view_only"] is True


def test_each_viewer_gets_own_log_row(boss, db, gw):  # noqa: F811
    pid = project(login(gw, "4004", "petr"), "Клиент", "client.example")
    admin = staff(boss, gw)
    for who in (boss, admin, boss):
        assert who.get("/api/brief", headers={projects.HEADER: pid}).status_code == 200
    db.expire_all()
    rows = db.scalars(select(AuditLog.actor_user_id).where(AuditLog.client_id == uuid.UUID(pid),
                                                           AuditLog.action == "support.view")).all()
    assert sorted(rows) == sorted([user_id(db, "ivan"), user_id(db, "olga")])


def test_opening_management_is_not_a_view(boss, db, gw):  # noqa: F811
    """/api/me грузит и управление, а cookie помнит последний сайт: в журнале клиента это не просмотр."""
    pid = project(login(gw, "4004", "petr"), "Клиент", "client.example")
    boss.cookies.set(projects.COOKIE, pid)
    assert boss.get("/api/me").json()["client"]["id"] == pid
    logs = select(AuditLog.id).where(AuditLog.client_id == uuid.UUID(pid), AuditLog.action == "support.view")
    assert db.scalars(logs).all() == []
    assert boss.get("/api/brief").status_code == 200
    db.expire_all()
    assert len(db.scalars(logs).all()) == 1


def test_viewer_sees_the_same_promotion_state_as_owner(boss, db, gw, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    owner = login(gw, "4004", "petr")
    pid = project(owner, "Клиент", "client.example")
    other = project(login(gw, "5005", "anna"), "Другой", "other.example")
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")

    def state(session):
        rows = session.get("/api/me", headers={projects.HEADER: pid}).json()["projects"]
        return {p["id"]: p.get("promotion") for p in rows}

    assert state(owner)[pid] == "setup"
    seen = state(boss)
    assert seen[pid] == "setup" and seen[other] is None
    db.get(Client, uuid.UUID(pid)).status = "suspended"
    db.commit()
    assert state(boss)[pid] == state(owner)[pid]


def test_staff_without_own_project_opens_the_chosen_site_in_a_new_tab(boss, db, gw):  # noqa: F811
    pid = project(login(gw, "4004", "petr"), "Клиент", "client.example")
    admin = staff(boss, gw)
    for row in db.scalars(select(Membership).where(Membership.user_id == user_id(db, "olga"))):
        db.delete(row)
    db.commit()
    assert admin.get("/api/me").json() == {"error": "no_client"}
    admin.cookies.set(projects.COOKIE, pid)
    assert admin.get("/api/me").json()["view_only"] is True
    db.get(Client, uuid.UUID(pid)).internal = True  # здесь сотрудник участник, но запись по одной cookie закрыта
    db.commit()
    assert admin.get("/api/me").json()["membership_role"] == "member"
    assert admin.put("/api/brief", json={}, headers={"Origin": ORIGIN}).json() == {"error": "no_client"}
    admin.cookies.set(projects.COOKIE, str(uuid.uuid4()))
    assert admin.get("/api/me").json() == {"error": "no_client"}
