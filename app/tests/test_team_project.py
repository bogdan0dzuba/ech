"""Общий проект команды: выдача, отзыв и границы доступа (Issue #1194)."""
import re
import uuid
from datetime import timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select, update

from echo_api import alerts, mail, mfa, projects, team_project, totp
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import (
    AppUser,
    Client,
    DeletionRequest,
    Membership,
    PlatformAuditLog,
    Site,
    SiteTrafficDay,
    UserSession,
    UserTotp,
    now,
)

pytestmark = pytest.mark.real_mfa
H = {"Origin": ORIGIN}


@pytest.fixture
def boss(web, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    monkeypatch.setattr(alerts, "send", lambda *a, **k: True)
    monkeypatch.setattr(alerts, "send_async", lambda *a, **k: None)
    monkeypatch.setattr(mail, "send", lambda *a, **k: None)
    monkeypatch.setattr(mfa, "_clock", lambda: 1_800_000_015.0)
    assert sign_in(web).status_code in (200, 302, 303)
    return web


def enroll(session):
    setup = session.post("/api/account/totp/setup", headers=H)
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    code = totp.code_at(secret, totp.step_at(mfa._clock()))
    confirm = session.post("/api/account/totp/confirm", json={"code": code}, headers=H)
    assert confirm.status_code == 200, confirm.text
    return secret


def login(gw, uid, login_name):
    gw.info = y.YandexUser(uid, login_name, "Тест")
    session = TestClient(app, follow_redirects=False)
    response = sign_in(session)
    assert response.status_code in (200, 302, 303), response.text
    return session


def project(session, name, host):
    response = session.post("/api/projects", json={"name": name, "site_url": host}, headers=H)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def user_id(db, login_name):
    return db.scalar(select(AppUser.id).where(AppUser.yandex_login == login_name))


def assign(session, pid):
    return session.put("/api/projects/team", json={"project_id": pid}, headers=H)


def listed(session):
    response = session.get("/api/projects")
    assert response.status_code == 200, response.text
    return response.json()["projects"]


def close_sections(boss, db, login_name):
    """Без раздела «Клиенты» администратору открыт только общий сайт по назначению."""
    r = boss.put(f"/api/admin/admins/{user_id(db, login_name)}/sections", json={"sections": []}, headers=H)
    assert r.status_code == 200, r.text


def viewer(session, pid):
    return session.get(f"/api/projects/team/{pid}")


def test_assignment_requires_verified_mfa_and_ownership(boss, db, gw):
    pid = project(boss, "Рабочий", "work.example")
    foreign = login(gw, "2002", "petr")
    foreign_id = project(foreign, "Рабочий", "work.example")
    assert boss.get("/api/projects/team").json() == {"project_id": None}
    assert viewer(boss, pid).status_code == 404
    assert assign(boss, pid).status_code == 403  # без приложения входа недостаточно
    enroll(boss)
    # Одинаковые названия и домены не дают права.
    assert assign(boss, foreign_id).status_code == 404
    assert assign(boss, "work.example").status_code == 422
    assert boss.put("/api/projects/team", json={"project_id": pid, "slug": "work"}, headers=H).status_code == 422
    assert boss.put("/api/projects/team", json={"project_id": pid}).status_code == 403
    assert assign(boss, pid).json() == {"project_id": pid}
    assert boss.get("/api/projects/team").json() == {"project_id": pid}
    db.expire_all()
    logs = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "team_project.assign")).all()
    assert len(logs) == 1 and logs[0].actor_user_id == user_id(db, "ivan")
    assert logs[0].detail["after"] == pid
    db.query(UserSession).filter(UserSession.user_id == user_id(db, "ivan")).update(
        {"mfa_at": now() - timedelta(minutes=11)})
    db.query(UserTotp).filter(UserTotp.user_id == user_id(db, "ivan")).update(
        {"confirmed_at": now() - timedelta(minutes=20)})
    db.commit()
    assert assign(boss, None).json() == {"project_id": None}  # код введен давно, но в этой сессии (решение 1312)
    assert assign(boss, pid).status_code == 200
    db.query(UserSession).filter(UserSession.user_id == user_id(db, "ivan")).update({"mfa_at": None})
    db.commit()
    assert assign(boss, None).status_code == 403  # приложение подключено, код в этой сессии не введен


def test_existing_and_new_admin_get_only_safe_view_and_revoke_live(boss, db, gw):
    pid = project(boss, "Рабочий", "work.example")
    client = login(gw, "4004", "petr")
    existing = login(gw, "3003", "olga")
    assert boss.post("/api/admin/admins", json={"login": "olga"}, headers=H).status_code == 200
    sign_in(existing)  # выдача роли закрыла прежний сеанс
    close_sections(boss, db, "olga")
    invited = boss.post("/api/admin/admins", json={"login": "anna", "sections": []}, headers=H)
    assert invited.status_code == 201
    assert viewer(existing, pid).status_code == 404
    assert viewer(client, pid).status_code == 404
    enroll(boss)
    assert assign(boss, pid).status_code == 200
    assert viewer(client, pid).status_code == 404
    new_admin = login(gw, "5005", "anna")
    close_sections(boss, db, "anna")
    for admin in (existing, new_admin):
        entry = listed(admin)[0]
        assert entry["id"] == pid and entry["role"] == "team_viewer" and entry["team_shared"] is True
        view = viewer(admin, pid)
        assert view.status_code == 200 and view.headers["cache-control"] == "no-store"
        assert set(view.json()) == {"id", "name", "site_url", "slug", "published_articles", "articles", "metrics"}
        assert view.json()["published_articles"] == 0
        assert view.json()["metrics"]["visits_28d"] is None
        headers = {**H, projects.HEADER: pid}
        assert admin.get("/api/brief", headers=headers).status_code == 200  # тот же кабинет, что у клиента
        for method, path in (("PUT", "/api/brief"), ("PUT", "/api/site"), ("POST", "/api/connections/yandex/start")):
            r = admin.request(method, path, json={}, headers=headers)
            assert (r.status_code, r.json()) == (403, {"error": "view_only"}), (method, path)
        assert admin.patch(f"/api/projects/{pid}", json={"name": "Подмена"}, headers=H).status_code == 404
        assert assign(admin, None).status_code == 403
    assert assign(boss, None).status_code == 200
    for admin in (existing, new_admin):
        assert viewer(admin, pid).status_code == 404
        assert pid not in {p["id"] for p in listed(admin)}


def test_independent_membership_survives_reassignment_and_cookie_fallback(boss, db, gw):
    pid = project(boss, "Рабочий", "work.example")
    replacement = project(boss, "Замена", "replacement.example")
    admin = login(gw, "3003", "olga")
    own = admin.get("/api/me").json()["client"]["id"]
    assert boss.post("/api/admin/admins", json={"login": "olga"}, headers=H).status_code == 200
    sign_in(admin)  # выдача роли закрыла прежний сеанс
    close_sections(boss, db, "olga")
    db.add(Membership(user_id=user_id(db, "olga"), client_id=uuid.UUID(pid), role="member"))
    db.commit()
    enroll(boss)
    assert assign(boss, pid).status_code == 200
    items = listed(admin)
    assert len([p for p in items if p["id"] == pid]) == 1
    assert next(p for p in items if p["id"] == pid)["role"] == "member"
    assert admin.get("/api/brief", headers={**H, projects.HEADER: pid}).status_code == 200
    assert assign(boss, replacement).status_code == 200
    assert viewer(admin, pid).status_code == 404
    assert viewer(admin, replacement).status_code == 200
    assert admin.get("/api/brief", headers={**H, projects.HEADER: pid}).status_code == 200
    assert assign(boss, None).status_code == 200
    admin.cookies.set(projects.COOKIE, replacement, path="/")
    assert admin.get("/api/brief", headers={**H, projects.HEADER: replacement}).status_code == 404
    # По решению 107 устаревший cookie заменяется самым старым доступным проектом.
    # pid создан до регистрации сотрудника, членство выдано независимо и осталось в силе.
    assert admin.get("/api/me").json()["client"]["id"] == pid
    assert admin.get("/api/me", headers={projects.HEADER: own}).json()["client"]["id"] == own
    assert boss.get("/api/brief", headers={**H, projects.HEADER: pid}).status_code == 200


@pytest.mark.parametrize("state", ["off", "suspended", "closed", "deleted", "new", "approved"])
def test_unavailable_project_revokes_existing_view(boss, db, gw, state):
    pid = project(boss, "Рабочий", "work.example")
    admin = login(gw, "3003", "olga")
    assert boss.post("/api/admin/admins", json={"login": "olga"}, headers=H).status_code == 200
    sign_in(admin)  # выдача роли закрыла прежний сеанс
    close_sections(boss, db, "olga")
    enroll(boss)
    assert assign(boss, pid).status_code == 200
    assert viewer(admin, pid).status_code == 200
    db.expire_all()
    client = db.get(Client, uuid.UUID(pid))
    if state == "off":
        client.site_off_at = now()
    elif state in ("new", "approved"):
        db.add(DeletionRequest(client_id=client.id, client_ref=pid, status=state))
    else:
        client.status = state
    db.commit()
    assert viewer(admin, pid).status_code == 404
    assert pid not in {p["id"] for p in listed(admin)}
    assert assign(boss, pid).status_code == 404
    admin.cookies.set(projects.COOKIE, pid, path="/")
    assert admin.get("/api/brief", headers={**H, projects.HEADER: pid}).status_code == 404


@pytest.mark.parametrize("change", ["role", "disabled"])
def test_admin_revocation_is_checked_on_each_request(boss, db, gw, change):
    pid = project(boss, "Рабочий", "work.example")
    admin = login(gw, "3003", "olga")
    assert boss.post("/api/admin/admins", json={"login": "olga"}, headers=H).status_code == 200
    sign_in(admin)  # выдача роли закрыла прежний сеанс
    enroll(boss)
    assert assign(boss, pid).status_code == 200
    assert viewer(admin, pid).status_code == 200
    db.expire_all()
    person = db.get(AppUser, user_id(db, "olga"))
    if change == "role":
        person.platform_role = "client"
    else:
        person.disabled_at = now()
    db.commit()
    assert viewer(admin, pid).status_code in (401, 404)
    response = admin.get("/api/projects")
    assert response.status_code == 401 or pid not in {p["id"] for p in response.json()["projects"]}


def test_support_cannot_use_team_view_or_change_setting(boss, db, gw):
    pid = project(boss, "Рабочий", "work.example")
    other = login(gw, "2002", "petr")
    foreign = other.get("/api/me").json()["client"]["id"]
    enroll(boss)
    assert assign(boss, pid).status_code == 200
    response = boss.post("/api/support/start", json={"client_id": foreign, "reason": "Проверка"}, headers=H)
    assert response.status_code == 200, response.text
    assert viewer(boss, pid).status_code == 403
    assert assign(boss, None).status_code == 403
    assert boss.post("/api/support/end", headers=H).status_code == 200
    assert viewer(boss, pid).status_code == 200


def test_view_counts_only_published_site_articles_of_shared_project(boss, db, gw):
    from notify_support import make_published

    pid = project(boss, "Рабочий", "work.example")
    other = project(boss, "Другой", "other.example")
    admin = login(gw, "3003", "olga")
    assert boss.post("/api/admin/admins", json={"login": "olga"}, headers=H).status_code == 200
    sign_in(admin)  # выдача роли закрыла прежний сеанс
    db.expire_all()
    shared = db.get(Client, uuid.UUID(pid))
    foreign = db.get(Client, uuid.UUID(other))
    make_published(db, shared, "Первая", now())
    make_published(db, shared, "Вторая", now(), channel="tg")
    make_published(db, foreign, "Чужая", now())
    enroll(boss)
    assert assign(boss, pid).status_code == 200
    assert viewer(admin, pid).json()["published_articles"] == 1


def test_admin_with_totp_needs_verified_session_for_team_view(boss, db, gw):
    pid = project(boss, "Рабочий", "work.example")
    admin = login(gw, "3003", "olga")
    assert boss.post("/api/admin/admins", json={"login": "olga"}, headers=H).status_code == 200
    sign_in(admin)  # выдача роли закрыла прежний сеанс
    enroll(boss)
    assert assign(boss, pid).status_code == 200
    enroll(admin)
    second = login(gw, "3003", "olga")
    assert viewer(admin, pid).status_code == 200
    assert second.get("/api/me").json()["projects"] == []
    for response in (viewer(second, pid), second.get("/api/projects")):
        assert (response.status_code, response.json()) == (403, {"error": "totp_required"})


@pytest.mark.parametrize("change", ["ownership", "super_role", "disabled"])
def test_assignment_stops_when_assigning_owner_loses_authority(boss, db, gw, change):
    pid = project(boss, "Рабочий", "work.example")
    admin = login(gw, "3003", "olga")
    assert boss.post("/api/admin/admins", json={"login": "olga"}, headers=H).status_code == 200
    sign_in(admin)  # выдача роли закрыла прежний сеанс
    close_sections(boss, db, "olga")
    enroll(boss)
    assert assign(boss, pid).status_code == 200
    assert viewer(admin, pid).status_code == 200
    db.expire_all()
    owner = db.get(AppUser, user_id(db, "ivan"))
    if change == "ownership":
        db.query(Membership).filter(Membership.user_id == owner.id,
                                    Membership.client_id == uuid.UUID(pid)).delete()
    elif change == "super_role":
        owner.platform_role = "admin"
    else:
        owner.disabled_at = now()
    db.commit()
    assert viewer(admin, pid).status_code == 404
    assert pid not in {p["id"] for p in listed(admin)}


def test_assignment_rejects_project_without_site_and_nonowner_membership(boss, db, gw):
    response = boss.post("/api/projects", json={"name": "Без сайта"}, headers=H)
    assert response.status_code == 201
    no_site = response.json()["id"]
    other = login(gw, "2002", "petr")
    foreign_id = project(other, "Другой", "other.example")
    db.add(Membership(user_id=user_id(db, "ivan"), client_id=uuid.UUID(foreign_id), role="member"))
    db.commit()
    enroll(boss)
    for pid in (no_site, foreign_id, str(uuid.uuid4())):
        response = assign(boss, pid)
        assert (response.status_code, response.json()) == (404, {"error": "project_not_found"})
    assert boss.get("/api/projects/team").json() == {"project_id": None}


def test_revoked_and_reinvited_admin_gets_only_current_assignment(boss, db, gw):
    pid = project(boss, "Рабочий", "work.example")
    replacement = project(boss, "Замена", "replacement.example")
    admin = login(gw, "3003", "olga")
    assert boss.post("/api/admin/admins", json={"login": "olga"}, headers=H).status_code == 200
    sign_in(admin)  # выдача роли закрыла прежний сеанс
    uid = user_id(db, "olga")
    assert boss.put(f"/api/admin/admins/{uid}/sections", json={"sections": []}, headers=H).status_code == 200
    enroll(boss)
    assert assign(boss, pid).status_code == 200
    # Закрытые разделы не снимают роль администратора.
    assert viewer(admin, pid).status_code == 200
    assert boss.delete(f"/api/admin/admins/{uid}", headers=H).status_code == 204
    assert viewer(admin, pid).status_code == 401
    assert assign(boss, replacement).status_code == 200
    client = login(gw, "3003", "olga")
    assert viewer(client, pid).status_code == 404
    assert viewer(client, replacement).status_code == 404
    assert boss.post("/api/admin/admins", json={"login": "olga"}, headers=H).status_code == 200
    sign_in(client)  # выдача роли закрыла прежний сеанс
    close_sections(boss, db, "olga")
    assert viewer(client, pid).status_code == 404
    assert viewer(client, replacement).status_code == 200


def test_team_articles_are_scoped_read_only_and_revoked_live(boss, db, gw):
    from notify_support import make_article, make_published

    pid = project(boss, "Рабочий", "work.example")
    other = project(boss, "Другой", "other.example")
    client = login(gw, "4004", "petr")
    admin = login(gw, "3003", "olga")
    assert boss.post("/api/admin/admins", json={"login": "olga"}, headers=H).status_code == 200
    sign_in(admin)  # выдача роли закрыла прежний сеанс
    close_sections(boss, db, "olga")
    shared = db.get(Client, uuid.UUID(pid))
    foreign = db.get(Client, uuid.UUID(other))
    draft = make_article(db, shared, "Черновик")
    draft.html = ("<p>Текст черновика</p><script>секрет</script><style>скрыто</style>"
                  "<!--комментарий--><p>Вторая строка</p>")
    draft.body_md = "Текст черновика\n\nВторая строка"
    db.commit()
    published = make_published(db, shared, "Опубликованная", now())
    secret = make_article(db, foreign, "Чужой черновик")
    draft_id, published_id, secret_id = str(draft.id), str(published.id), str(secret.id)
    enroll(boss)
    assert assign(boss, pid).status_code == 200
    overview = viewer(admin, pid)
    assert overview.status_code == 200
    articles = {item["id"]: item for item in overview.json()["articles"]}
    assert set(articles) == {draft_id, published_id}
    assert articles[draft_id] == {
        "id": draft_id, "title": "Черновик", "status": "in_review", "publish_at": None,
        "places": [],
    }
    assert articles[published_id]["status"] == "published"
    assert articles[published_id]["publish_at"] is not None
    assert "text" not in articles[draft_id]
    path = f"/api/projects/team/{pid}/articles/"
    for aid in (draft_id, published_id):
        response = admin.get(path + aid)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert response.json()["id"] == aid
        assert isinstance(response.json()["text"], str)
        assert "<p>" not in response.json()["text"]
    text = admin.get(path + draft_id).json()["text"]
    assert "Текст черновика" in text and "Вторая строка" in text
    assert not any(hidden in text for hidden in ("секрет", "скрыто", "комментарий"))
    assert admin.get(path + secret_id).status_code == 404
    assert admin.get(f"/api/projects/team/{other}/articles/{secret_id}").status_code == 404
    assert client.get(path + draft_id).status_code == 404
    assert admin.post(path + draft_id, json={}, headers=H).status_code in (404, 405)
    assert admin.post(f"/api/articles/{draft_id}/decision", json={"decision": "approve"},
                      headers={**H, projects.HEADER: pid}).status_code == 403
    assert assign(boss, None).status_code == 200
    assert admin.get(path + draft_id).status_code == 404


def test_team_metrics_use_only_current_counter_and_complete_days(boss, db, gw):
    pid = project(boss, "Рабочий", "work.example")
    other = project(boss, "Другой", "other.example")
    admin = login(gw, "3003", "olga")
    assert boss.post("/api/admin/admins", json={"login": "olga"}, headers=H).status_code == 200
    sign_in(admin)  # выдача роли закрыла прежний сеанс
    site = db.scalar(select(Site).where(Site.client_id == uuid.UUID(pid)))
    site.metrika_counter_id = 123
    today = now().astimezone(timezone(timedelta(hours=3))).date()
    days = [today - timedelta(days=n) for n in range(28, 0, -1)]

    def traffic(client_id, subject, day, visits):
        return SiteTrafficDay(client_id=uuid.UUID(client_id), subject=subject, day=day, bucket="total",
                              system="", visits=visits, fetched_at=now())

    db.add_all(traffic(pid, "123", day, 2) for day in days[:-1])
    db.add(traffic(other, "123", days[-1], 500))
    db.add(traffic(pid, "456", days[-1], 600))
    db.add(traffic(pid, "123", today, 700))
    db.commit()
    enroll(boss)
    assert assign(boss, pid).status_code == 200
    metrics = viewer(admin, pid).json()["metrics"]
    assert metrics["visits_28d"] is None
    assert metrics["visits_trend"] == [
        {"day": day.isoformat(), "visits": 2 if day != days[-1] else None} for day in days
    ]
    db.add(traffic(pid, "123", days[-1], 3))
    db.commit()
    metrics = viewer(admin, pid).json()["metrics"]
    assert metrics["visits_28d"] == 57
    assert metrics["visits_trend"][-1] == {"day": days[-1].isoformat(), "visits": 3}
    site.metrika_counter_id = 789
    db.commit()
    assert viewer(admin, pid).json()["metrics"]["visits_28d"] is None


def staff(boss, gw):
    admin = login(gw, "3003", "olga")
    assert boss.post("/api/admin/admins", json={"login": "olga"}, headers=H).status_code == 200
    sign_in(admin)  # выдача роли закрыла прежний сеанс
    return admin


def test_team_site_blocks_duplicate_but_not_own_existing_site(boss, db, gw):
    """Назначение запрещает завести тот же сайт второй раз и не мешает настройке своего прежнего сайта (Issue #1194)."""
    pid = project(boss, "Рабочий", "work.example")
    admin = staff(boss, gw)
    own = project(admin, "Мой такой же", "work.example")
    another = project(admin, "Другой", "another.example")
    enroll(boss)

    def save(target, url, engine):
        return admin.put("/api/site", json={"url": url, "engine": engine}, headers={**H, projects.HEADER: target})

    assert save(own, "https://work.example", "wordpress").status_code == 200
    assert assign(boss, pid).status_code == 200
    assert save(own, "https://work.example", "tilda").status_code == 200
    assert save(own, "https://www.work.example", "tilda").status_code == 200  # www не меняет сайт
    # Сам владелец настраивает общий сайт как прежде.
    assert boss.put("/api/site", json={"url": "https://work.example", "engine": "tilda"},
                    headers={**H, projects.HEADER: pid}).status_code == 200

    # Свой прежний сайт перенесли на другой адрес: занять домен общего сайта заново нельзя.
    assert save(own, "https://moved.example", "tilda").status_code == 200
    for response in (save(another, "https://www.work.example", "tilda"), save(own, "https://work.example", "tilda"),
                     admin.post("/api/projects", json={"name": "Дубль", "site_url": "www.work.example"}, headers=H)):
        assert (response.status_code, response.json()) == (409, {"error": "project_exists"})
    # Клиента и снятого назначения запрет не касается.
    client = login(gw, "4004", "petr")
    project(client, "Чужой такой же", "work.example")
    assert assign(boss, None).status_code == 200
    assert save(own, "https://work.example", "tilda").status_code == 200


def test_team_site_blocks_new_domain_move_only(boss, db, gw):
    """Переход, подготовленный до назначения, завершается: проверка общего сайта действует только для нового."""
    from echo_api import domain_move_routes

    pid = project(boss, "Рабочий", "work.example")
    staff(boss, gw)
    enroll(boss)
    assert assign(boss, pid).status_code == 200
    person = db.get(AppUser, user_id(db, "olga"))
    assert domain_move_routes._limit_error(db, person, "https://work.example") == "project_exists"
    assert domain_move_routes._limit_error(db, person, "https://free.example") is None
    assert domain_move_routes._limit_error(db, person, "https://work.example", exclude=str(uuid.uuid4())) is None


def test_team_articles_match_cabinet(boss, db, gw):
    """Порядок, статус и дата каждой статьи те же, что в кабинете владельца; снятая не считается вышедшей."""
    from notify_support import make_article, make_published

    from echo_api.models import Publication

    pid = project(boss, "Рабочий", "work.example")
    admin = staff(boss, gw)
    c = db.get(Client, uuid.UUID(pid))
    expected = {"Вышла": "published"}
    make_published(db, c, "Вышла", now())
    for title, status in (("Снята с согласования", "in_review"), ("Снята утвержденная", "approved")):
        art = make_article(db, c, title)
        art.status, art.withdrawn_at = status, now()
        expected[title] = "withdrawn"
    make_published(db, c, "Снята вышедшая", now()).withdrawn_at = now()
    expected["Снята вышедшая"] = "withdrawn"
    for title, status, target, shown in (
            ("Сбой", "failed", None, "failed"), ("Без подтверждения", "unknown", None, "failed"),
            ("Ждет слияния", "awaiting", None, "awaiting_merge"),
            ("Ждет страницу", "awaiting", "tilda:1", "awaiting_page")):
        art = make_published(db, c, title, now())
        db.flush()
        row = db.scalar(select(Publication).where(Publication.article_id == art.id))
        row.status, row.published_at = status, None
        if target:
            row.target = target
        expected[title] = shown
    planned = make_article(db, c, "В расписании")
    planned.status, planned.publish_after = "approved", now() + timedelta(days=3)
    db.add(Publication(client_id=c.id, article_id=planned.id, channel="site", status="pending",
                       idempotency_key="echo-planned"))
    expected["В расписании"] = "scheduled"
    db.commit()
    enroll(boss)
    assert assign(boss, pid).status_code == 200
    seen = viewer(admin, pid).json()
    assert {a["title"]: a["status"] for a in seen["articles"]} == expected
    assert seen["published_articles"] == 1
    cabinet = boss.get("/api/articles", headers={projects.HEADER: pid}).json()
    keys = ("id", "title", "status", "publish_at")
    assert [{k: a[k] for k in keys} for a in seen["articles"]] == [{k: a[k] for k in keys} for a in cabinet]
    for item in seen["articles"]:
        detail = admin.get(f"/api/projects/team/{pid}/articles/{item['id']}").json()
        assert {k: detail[k] for k in (*keys, "places")} == item


def test_team_article_places_are_only_published_and_own(boss, db, gw):
    """Метки площадок: только вышедшие строки этой статьи этого проекта, у каждой своя ссылка."""
    from notify_support import make_article, make_published

    from echo_api.models import ArticleVariant, Publication

    pid = project(boss, "Рабочий", "work.example")
    foreign = login(gw, "4004", "petr")
    other = db.get(Client, uuid.UUID(project(foreign, "Чужой", "other.example")))
    admin = staff(boss, gw)
    c = db.get(Client, uuid.UUID(pid))

    def channel(client, art, name, status, url):
        variant = ArticleVariant(client_id=client.id, article_id=art.id, channel=name, body="Анонс",
                                 body_sha256="b" * 64, content_sha256=art.content_sha256)
        db.add(variant)
        db.flush()
        db.add(Publication(client_id=client.id, article_id=art.id, variant_id=variant.id, channel=name, status=status,
                           url=url, published_at=now() if status == "published" else None,
                           idempotency_key=f"{name}-{art.id}"))

    first = make_published(db, c, "Первая", now() - timedelta(days=1))
    second = make_published(db, c, "Вторая", now() - timedelta(days=1))
    draft = make_article(db, c, "Черновик")
    alien = make_published(db, other, "Чужая", now())
    db.flush()
    channel(c, first, "vk", "published", "https://vk.com/wall-1_1")
    channel(c, first, "tg", "pending", None)
    channel(c, second, "dzen", "failed", "https://dzen.ru/a/1")
    channel(other, alien, "vk", "published", "https://vk.com/wall-2_2")
    db.commit()
    enroll(boss)
    assert assign(boss, pid).status_code == 200
    seen = {a["title"]: a["places"] for a in viewer(admin, pid).json()["articles"]}
    assert set(seen) == {"Первая", "Вторая", "Черновик"}
    assert [p["channel"] for p in seen["Первая"]] == ["site", "vk"]
    assert seen["Первая"][1]["url"] == "https://vk.com/wall-1_1" and seen["Первая"][1]["published_at"]
    assert [p["channel"] for p in seen["Вторая"]] == ["site"]
    assert seen["Черновик"] == []
    assert set(team_project.article_places(db, c.id)) == {first.id, second.id}  # чужих строк нет и в самой выборке
    assert set(team_project.article_places(db, c.id, second.id)) == {second.id}
    for art in (first, second, draft):
        detail = admin.get(f"/api/projects/team/{pid}/articles/{art.id}").json()
        assert detail["places"] == seen[detail["title"]]


def test_paged_search_counts_only_memberships(boss, db, gw):
    """Общий сайт идет первым в полном списке и не попадает в страницы поиска: иначе он повторялся бы на каждой."""
    pid = project(boss, "Рабочий", "work.example")
    admin = staff(boss, gw)
    enroll(boss)
    assert assign(boss, pid).status_code == 200
    assert listed(admin)[0]["id"] == pid
    page = admin.get("/api/projects?q=work").json()
    assert (page["projects"], page["total"]) == ([], 0)
    page = admin.get("/api/projects?limit=1").json()
    assert len(page["projects"]) == page["total"] == 1 and page["projects"][0]["id"] != pid


def test_plain_text_separates_table_cells():
    from echo_api.team_project import plain_text

    assert plain_text("<table><tr><th>Услуга</th><th>Цена</th></tr><tr><td>Выезд</td><td>100</td></tr></table>") == \
        "Услуга\nЦена\nВыезд\n100"


def test_staff_led_projects_are_visible_to_other_admins(boss, db, gw):
    """Кабинет клиента открыт каждому администратору целиком, но только на чтение (решение 1666)."""
    from notify_support import make_article

    daria = staff(boss, gw)
    pid = project(daria, "Клиент", "client.example")
    foreign = login(gw, "4004", "petr")
    outside = project(foreign, "Сам себе", "outside.example")
    assert boss.post("/api/admin/admins", json={"login": "anna"}, headers=H).status_code == 201
    anna = login(gw, "5005", "anna")
    draft = str(make_article(db, db.get(Client, uuid.UUID(pid)), "Черновик").id)
    for session in (boss, anna):
        row = next(p for p in listed(session) if p["id"] == pid)
        assert (row["role"], row["lead"]) == ("team_viewer", "Тест") and "team_shared" not in row
        alone = next(p for p in listed(session) if p["id"] == outside)  # сайт ведет сам клиент
        assert alone["role"] == "team_viewer" and "lead" not in alone
        assert viewer(session, pid).status_code == 200
        assert session.get(f"/api/projects/team/{pid}/articles/{draft}").status_code == 200
        assert pid in {s["id"] for s in session.get("/api/projects/overview").json()["sites"]}
        head = {**H, projects.HEADER: pid}
        me = session.get("/api/me", headers=head).json()
        assert (me["client"]["id"], me["membership_role"], me["view_only"]) == (pid, "member", True)
        assert next(p for p in me["projects"] if p["current"])["id"] == pid
        for path in ("/api/brief", "/api/articles", f"/api/articles/{draft}", "/api/connections/wordpress",
                     "/api/publishing"):
            assert session.get(path, headers=head).status_code == 200, path
        for method, path in (("PUT", "/api/site"), ("PUT", "/api/brief"), ("POST", "/api/connections/yandex/start"),
                             ("POST", f"/api/articles/{draft}/decision")):
            r = session.request(method, path, json={}, headers=head)
            assert (r.status_code, r.json()) == (403, {"error": "view_only"}), (method, path)
        assert session.patch(f"/api/projects/{pid}", json={"name": "Подмена"}, headers=H).status_code == 404
        assert session.get(f"/api/projects/{pid}/connections").status_code == 200
        assert session.get(f"/api/projects/{pid}/weekly-report").status_code == 404  # в отчете числа Google
        assert session.put("/api/projects/current", json={"id": pid}, headers=H).status_code == 200
        # следующая вкладка без заголовка открывает тот же кабинет, а запись без заголовка невозможна
        assert session.get("/api/me").json()["client"]["id"] == pid
        assert session.put("/api/brief", json={}, headers=H).json() == {"error": "project_required"}
    # У того, кто ведет сайт, строка обычная и одна; клиент чужого не видит.
    assert [p["role"] for p in listed(daria) if p["id"] == pid] == ["owner"]
    assert pid not in {p["id"] for p in listed(foreign)} and viewer(foreign, pid).status_code == 404
    assert foreign.get("/api/me", headers={projects.HEADER: pid}).status_code == 404
    # Сайты суперадмина открыты администраторам так же (выбор владельца 25.12.2026).
    bosses = project(boss, "Личный", "boss.example")
    assert next(p for p in listed(anna) if p["id"] == bosses)["role"] == "team_viewer"


def test_marks_are_for_staff_only(boss, db, gw):
    """Метки «тест» и «внутренний» видит команда; владельцу проекта они не отдаются."""
    owner = login(gw, "4004", "petr")
    pid = project(owner, "Проба", "proba.example")
    mine = project(boss, "Моя проба", "mine.example")
    plain = project(boss, "Клиент", "plain.example")
    db.execute(update(Client).where(Client.id.in_([uuid.UUID(pid), uuid.UUID(mine)])).values(
        test=True, test_tag="training", archived_at=now()))
    db.execute(update(Client).where(Client.id == uuid.UUID(pid)).values(internal=True))
    db.commit()
    rows = {p["id"]: (p.get("test"), p.get("internal")) for p in listed(boss)}
    assert (rows[pid], rows[mine], rows[plain]) == ((True, True), (True, None), (None, None))
    own = {p["id"]: p for p in boss.get("/api/me").json()["projects"]}[mine]
    assert (own["test"], own["test_tag"], own["archived"]) == (True, "training", True)
    for p in [*listed(owner), *owner.get("/api/me").json()["projects"]]:
        assert not {"test", "test_tag", "internal", "archived"} & set(p)


def test_staff_led_view_follows_rights_live(boss, db, gw):
    daria = staff(boss, gw)
    pid = project(daria, "Клиент", "client.example")
    assert boss.post("/api/admin/admins", json={"login": "anna"}, headers=H).status_code == 201
    anna = login(gw, "5005", "anna")

    def seen():
        inside = {pid in {p["id"] for p in listed(anna)}, viewer(anna, pid).status_code == 200,
                  pid in {s["id"] for s in anna.get("/api/projects/overview").json()["sites"]}}
        assert len(inside) == 1
        return inside.pop()

    assert seen()
    # Без раздела «Клиенты» чужих клиентов не видно.
    uid = user_id(db, "anna")
    assert boss.put(f"/api/admin/admins/{uid}/sections", json={"sections": []}, headers=H).status_code == 200
    assert not seen()
    assert boss.put(f"/api/admin/admins/{uid}/sections", json={"sections": ["clients"]}, headers=H).status_code == 200
    assert seen()
    db.expire_all()
    lead = db.get(AppUser, user_id(db, "olga"))
    lead.disabled_at = now()  # коллега отключен: его клиентов команда не теряет
    db.commit()
    assert seen()
    lead.platform_role = "client"  # ведет уже не сотрудник: сайт остался клиентским
    db.commit()
    assert seen()
    lead.platform_role = "admin"
    client = db.get(Client, uuid.UUID(pid))
    client.site_off_at = now()  # отключенный сайт клиент видит, видит и сотрудник
    client.status = "suspended"
    db.commit()
    assert seen()
    client.site_off_at = None
    db.add(DeletionRequest(client_id=client.id, client_ref=pid, status="new"))
    db.commit()
    assert not seen()


def test_internal_project_is_shared_unless_super_admin_owns_it(boss, db, gw):
    """Собственный сайт компании ведет обычный аккаунт с отметкой «внутренний»: его видят все администраторы."""
    company = login(gw, "4004", "petr")
    pid = project(company, "Наш сайт", "our.example")
    bosses = project(boss, "Другой наш", "boss.example")
    admin = staff(boss, gw)
    assert boss.put(f"/api/admin/admins/{user_id(db, 'olga')}/sections", json={"sections": []},
                    headers=H).status_code == 200
    assert viewer(admin, pid).status_code == 404
    db.expire_all()
    for target in (pid, bosses):
        db.get(Client, uuid.UUID(target)).internal = True
    db.commit()
    for session in (admin, boss):
        first = listed(session)[0]
        role = "member" if session is boss else "team_viewer"  # без раздела «Клиенты» только просмотр
        assert (first["id"], first["role"], first["team_shared"]) == (pid, role, True)
        assert viewer(session, pid).status_code == 200
    assert "lead" not in listed(admin)[0]
    # владельца называем тем, кто ведет клиентов: «Подключения» на просмотр говорят, чей аккаунт их меняет
    owner_name = db.scalar(select(AppUser.display_name).where(AppUser.id == user_id(db, "petr")))
    assert listed(boss)[0]["owner_name"] == owner_name and owner_name
    assert "owner_name" not in listed(admin)[0] and "owner_name" not in listed(company)[0]
    outsider = login(gw, "6006", "oleg")  # обычный клиент внутренний сайт не видит
    assert viewer(outsider, pid).status_code == 404 and pid not in {p["id"] for p in listed(outsider)}
    # Сводка с тарифом и подключениями только с разделом «Клиенты».
    assert pid not in {s["id"] for s in admin.get("/api/projects/overview").json()["sites"]}
    assert pid in {s["id"] for s in boss.get("/api/projects/overview").json()["sites"]}
    assert viewer(admin, bosses).status_code == 404 and bosses not in {p["id"] for p in listed(admin)}
    head = {**H, projects.HEADER: pid}
    assert boss.get("/api/me", headers=head).json()["view_only"] is False
    saved = boss.put("/api/brief", json={"answers": {}}, headers=head)
    assert saved.json() != {"error": "view_only"} and saved.status_code not in (403, 404), saved.text
    assert admin.put("/api/brief", json={"answers": {}}, headers=head).json() == {"error": "view_only"}
    assert company.get("/api/projects").json()["projects"][0]["role"] == "owner"
    assert viewer(company, bosses).status_code == 404


def test_lead_name_is_the_staff_owner(boss, db, gw):
    """Админ участником чужого проекта его не ведет; из двух владельцев назван сотрудник."""
    admin = staff(boss, gw)
    assert boss.post("/api/admin/admins", json={"login": "anna"}, headers=H).status_code == 201
    anna = login(gw, "5005", "anna")
    outside = project(login(gw, "4004", "petr"), "Сам себе", "outside.example")
    pid = project(admin, "Клиент", "client.example")
    db.add(Membership(user_id=user_id(db, "olga"), client_id=uuid.UUID(outside), role="member"))
    db.add(Membership(user_id=user_id(db, "petr"), client_id=uuid.UUID(pid), role="owner"))
    db.commit()
    rows = {p["id"]: p for p in listed(anna)}
    assert "lead" not in rows[outside] and rows[pid]["lead"] == "Тест"
    assert len([p for p in listed(anna) if p["id"] == pid]) == 1


def test_viewer_changes_nothing_and_reads_only_listed(boss, db, gw):
    """Каждый маршрут кабинета: запись закрыта, чтение только из списка. Новый маршрут сам остается закрытым."""
    from echo_api.admin_routes import api_routes
    from echo_api.api_routes import current
    from echo_api.support import DENIED_GET, VIEWER_GET, _under

    pid = project(staff(boss, gw), "Клиент", "client.example")
    head = {**H, projects.HEADER: pid}

    def uses(dep):
        return dep.call is current or any(uses(d) for d in dep.dependencies)

    checked = {"write": 0, "closed": 0}
    for path, methods, dependant in api_routes(app):
        if not uses(dependant) or path.startswith("/api/account"):  # способы входа самого сотрудника
            continue
        path = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path)
        for method in methods - {"HEAD", "OPTIONS"}:
            if method == "GET" and _under(path, VIEWER_GET) and not _under(path, DENIED_GET):
                continue
            r = boss.request(method, path, json={} if method != "GET" else None, headers=head)
            want = "support_forbidden" if method == "GET" else "view_only"
            assert (r.status_code, r.json()) == (403, {"error": want}), (method, path)
            checked["closed" if method == "GET" else "write"] += 1
    assert checked["write"] > 40 and checked["closed"] > 2, checked
    db.expire_all()
    assert db.get(Client, uuid.UUID(pid)).name == "Клиент"


def test_viewer_sees_no_google_numbers_but_company_site_shows_them(boss, db, gw):
    """Политика обещает числа Google только ведущему сотруднику; в сайте компании мы и есть участники."""
    from echo_api import fresh_numbers
    from echo_api.models import Connection

    lead = staff(boss, gw)
    pid = project(lead, "Клиент", "client.example")
    ours = project(login(gw, "4004", "petr"), "Наш", "our.example")
    day = now().astimezone(timezone(timedelta(hours=3))).date()
    db.get(Client, uuid.UUID(ours)).internal = True
    for cid in (uuid.UUID(pid), uuid.UUID(ours)):
        site = db.scalar(select(Site).where(Site.client_id == cid))
        site.gsc_site_url = "sc-domain:x.example"
        db.add(Connection(client_id=cid, provider="google", provider_uid="", status="active",
                          scopes="https://www.googleapis.com/auth/webmasters.readonly"))
        db.commit()
        fresh_numbers.remember(db, cid, "google_search", "sc-domain:x.example",
                               {day: {"impressions": 3331, "clicks": 7, "ctr": 0.21, "avg_position": 4.0}}, now())
        db.commit()

    def seen(session, project_id):
        r = session.get("/api/site/health/fresh", headers={projects.HEADER: project_id})
        assert r.status_code == 200, r.text
        return "3331" in r.text

    assert seen(lead, pid) and not seen(boss, pid)
    assert seen(boss, ours) and seen(lead, ours)


def test_view_is_logged_once_a_day_per_person(boss, db, gw):
    from echo_api.models import AuditLog

    pid = project(staff(boss, gw), "Клиент", "client.example")
    head = {projects.HEADER: pid}
    logs = select(AuditLog).where(AuditLog.client_id == uuid.UUID(pid), AuditLog.action == "support.view")
    for _ in range(3):
        assert boss.get("/api/brief", headers=head).status_code == 200
    db.expire_all()
    rows = db.scalars(logs).all()
    assert [(row.actor_user_id, row.detail) for row in rows] == [(user_id(db, "ivan"), {"team": True})]
    rows[0].created_at = now() - timedelta(hours=25)
    db.commit()
    assert boss.get("/api/brief", headers=head).status_code == 200
    db.expire_all()
    assert len(db.scalars(logs).all()) == 2


def test_viewer_needs_code_when_totp_is_on(boss, db, gw):
    pid = project(login(gw, "4004", "petr"), "Клиент", "client.example")
    admin = staff(boss, gw)
    assert admin.get("/api/brief", headers={projects.HEADER: pid}).status_code == 200
    enroll(admin)
    second = login(gw, "3003", "olga")
    r = second.get("/api/brief", headers={projects.HEADER: pid})
    assert (r.status_code, r.json()) == (403, {"error": "totp_required"})
    # /api/me отвечает и без кода, но чужой кабинет не называет ни по заголовку, ни по cookie
    r = second.get("/api/me", headers={projects.HEADER: pid})
    assert r.status_code in (403, 404) and "client.example" not in r.text
    second.cookies.set(projects.COOKIE, pid)
    assert "client.example" not in second.get("/api/me").text


def test_viewer_sees_no_webmaster_code_and_keeps_own_login_settings(boss, db, gw):
    lead = staff(boss, gw)
    pid = project(lead, "Клиент", "client.example")
    db.scalar(select(Site).where(Site.client_id == uuid.UUID(pid))).wm_uin = "abc123code"
    db.commit()
    head = {**H, projects.HEADER: pid}
    assert "abc123code" in lead.get("/api/site/webmaster", headers=head).text
    r = boss.get("/api/site/webmaster", headers=head)
    assert r.status_code == 200 and "abc123code" not in r.text and r.json()["instructions"] is None
    r = boss.post("/api/account/email/start", json={"email": "bad"}, headers=head)
    assert r.json() != {"error": "view_only"} and r.json() != {"error": "support_forbidden"}, r.text


def test_viewer_weekly_report_hides_team_findings(boss, db, gw, monkeypatch):
    """Сотрудник в чужом кабинете видит отчет клиента: без находок для команды и без чисел Google."""
    from echo_api import weekly_report

    pid = project(staff(boss, gw), "Клиент", "client.example")
    seen = {}
    monkeypatch.setattr(weekly_report, "week_view", lambda *a, **k: seen.update(k) or {})
    assert boss.get("/api/reports/weekly/2026-12-21", headers={projects.HEADER: pid}).status_code == 200
    assert seen == {"hide_google": True, "team": False}


def test_failed_colleague_row_keeps_own_summary(boss, db, gw, monkeypatch):
    from echo_api import sites_overview

    pid = project(staff(boss, gw), "Клиент", "client.example")
    own = project(boss, "Свой", "own.example")
    real = sites_overview._brief

    def broken(db, cid, *rest):
        if str(cid) == pid:
            raise RuntimeError("сбой")
        return real(db, cid, *rest)

    monkeypatch.setattr(sites_overview, "_brief", broken)
    ids = {s["id"] for s in boss.get("/api/projects/overview").json()["sites"]}
    assert own in ids and pid not in ids
