"""Автоматическое принятие у прежних клиентов (решение 1277): включает его владелец проекта или сотрудник."""
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from helpers import sign_in
from notify_support import HEADERS, client_of
from sqlalchemy import select, text
from test_admin_ai_keys import staff_user
from test_articles_api import add_article
from test_publisher import T0, imp, pub
from test_service_default import DAY, START, H, project, run, urls
from test_service_package import make_pkg
from test_work_access import pay

from echo_api import articles_routes, client_progress
from echo_api import service_activation as sa
from echo_api import service_package as sp
from echo_api.models import Article, Client, PlatformAuditLog, Site
from echo_api.publishing import content, service_publication

SINCE = datetime(2026, 12, 23, tzinfo=UTC) - timedelta(hours=3)  # 23.12.2026 по Москве
URL = "/api/articles/auto-accept"
EARLIER = {"enabled": False, "turned_off": False, "can_enable": True}
ON = {"enabled": True, "turned_off": False, "can_enable": False}
real_since = sa.NEW_SINCE  # до подмены в conftest


@pytest.fixture(autouse=True)
def dates(monkeypatch):
    monkeypatch.setattr(sa, "NEW_SINCE", real_since)
    monkeypatch.setattr(sp, "today", lambda: DAY)
    monkeypatch.setattr(articles_routes, "now", lambda: T0)
    monkeypatch.setattr(client_progress, "now", lambda: T0)


def age(db, client, at):
    client.created_at = at
    db.commit()


@pytest.fixture
def owner(web, gw, db):
    sign_in(web)
    client = client_of(db, "ivan")
    db.add(Site(client_id=client.id, url="https://ivan.example"))
    make_pkg(db, client, START, apm=30, term=1)
    pay(db, client)
    age(db, client, SINCE - timedelta(days=5))
    return web, client


def put(web, on):
    return web.put(URL, json={"enabled": on}, headers=HEADERS)


def test_date_is_the_one_in_the_decision():
    assert real_since == SINCE


@pytest.mark.parametrize(("created", "goes"), [(SINCE - timedelta(seconds=1), False), (SINCE, True)])
def test_only_new_projects_start_with_mode_on(db, created, goes):
    client, _, site = project(db)
    aid = imp(db, client.id).article_id
    age(db, client, created)
    assert sa.allowed(db, client.id, site.id, DAY) is goes
    assert service_publication.automatic_ids(db, client.id, T0) == ({aid} if goes else set())
    found = db.scalars(select(Client.id).where(sa.candidate(Client.id, DAY))).all()
    assert found == ([client.id] if goes else [])
    platform, _ = run()
    assert (platform.calls, pub(db, aid).status) == ((1, "published") if goes else (0, "pending"))


def test_earlier_client_approves_as_before(db):
    client, _, _ = project(db)
    aid = imp(db, client.id).article_id
    age(db, client, SINCE - timedelta(days=5))
    art = db.get(Article, aid)
    assert content.approve_article(db, client.id, aid, art.content_sha256, user_id=None, role="client", now=T0)
    db.commit()
    assert run()[0].calls == 1


def test_earlier_client_turns_mode_on_and_off_himself(owner, db):
    web, client = owner
    aid = add_article(db, client)
    assert web.get(URL).json() == EARLIER
    assert web.get("/api/articles").json()[0]["auto_accept"] is False
    assert put(web, True).json() == ON and put(web, True).json() == ON
    assert web.get("/api/articles").json()[0]["auto_accept"] is True
    assert service_publication.automatic_ids(db, client.id, T0) == {aid}
    assert put(web, False).json() == {"enabled": False, "turned_off": True, "can_enable": True}
    assert service_publication.automatic_ids(db, client.id, T0) == set()
    assert put(web, True).json() == ON
    log = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == sa.SAVED)
                     .order_by(PlatformAuditLog.id)).all()
    assert [(e.actor_role, e.detail["enabled"], e.detail["by_client"]) for e in log] == [
        ("client", True, True), ("client", False, True), ("client", True, True)]


def test_member_and_wrong_body_do_not_turn_mode_on(owner, db):
    web, client = owner
    for body in ({"enabled": "yes"}, {"enabled": 1}, {}, {"enabled": True, "x": 1}):
        assert web.put(URL, json=body, headers=HEADERS).status_code == 422
    db.execute(text("UPDATE membership SET role = 'member'"))
    db.commit()
    assert put(web, True).status_code == 403 and db.get(sa.ServiceActivation, client.id) is None


@pytest.mark.parametrize("why", ["staff", "address", "address_before", "unpaid", "manual"])
def test_client_cannot_turn_on(owner, gw, db, why):
    """Выключил сотрудник, сменили адрес, нет оплаты или статьи ставит на сайт сам клиент."""
    web, client = owner
    site = db.scalar(select(Site).where(Site.client_id == client.id))
    if why == "staff":
        put(web, False)  # сначала выключил клиент, затем сотрудник: решает последний
        helper = staff_user(gw, db, sections=("service_packages",))
        body = {"site_id": str(site.id), "site_url": site.url, "package_id": str(sp.open_package(db, client.id).id),
                "enabled": False}
        assert helper.put(urls(client)[0], json=body, headers=H).status_code == 200
    elif why == "address":
        put(web, False)
        site.url = "https://drugoy.example"
    elif why == "address_before":
        add_article(db, client)
        sa.on_site_changed(db, client.id, None, "client")
    elif why == "unpaid":
        db.execute(text("DELETE FROM finance.client_payment"))
    else:
        site.blog_place, site.blog_url = "path", "https://ivan.example/blog"
    db.commit()
    before = web.get(URL).json()
    assert (before["enabled"], before["can_enable"]) == (False, False)
    r = put(web, True)
    assert (r.status_code, r.json()["error"]) == (409, "auto_accept_unavailable")
    assert not service_publication.enabled(db, client.id, T0)


@pytest.mark.parametrize("earlier", [True, False])
@pytest.mark.parametrize("had_row", [True, False])
def test_turning_off_after_address_change_does_not_confirm_it(owner, gw, db, earlier, had_row):
    """Адрес сменили, затем клиент выключил режим: новый адрес он этим не подтвердил, включает сотрудник (1277-С4)."""
    web, client = owner
    if not earlier:
        age(db, client, SINCE)
    aid = add_article(db, client)
    if had_row:
        put(web, not earlier)  # любая прежняя запись: у нового проекта режим действует и так
        put(web, earlier)
    put_site = {"url": "https://drugoy.example", "engine": "unknown"}
    assert web.put("/api/site", json=put_site, headers=HEADERS).status_code == 200
    assert put(web, False).json() == {"enabled": False, "turned_off": True, "can_enable": False}
    assert put(web, True).status_code == 409
    assert service_publication.automatic_ids(db, client.id, T0) == set()
    helper = staff_user(gw, db, sections=("service_packages",))
    mode, _ = urls(client)
    view = helper.get(mode).json()
    assert (view["enabled"], view["site_changed"]) == (False, True)
    body = {"site_id": view["site_id"], "site_url": view["sites"][0]["url"], "package_id": view["package_id"],
            "enabled": True}
    view = helper.put(mode, json=body, headers=H).json()  # сотрудник сверил адрес
    assert (view["enabled"], view["site_changed"]) == (True, False)
    assert service_publication.automatic_ids(db, client.id, T0) == {aid}


def test_staff_sees_earlier_client_and_can_turn_mode_on(owner, gw, db):
    _, client = owner
    helper = staff_user(gw, db, sections=("service_packages",))
    mode, _ = urls(client)
    view = helper.get(mode).json()
    assert (view["enabled"], view["by_default"], view["earlier_client"], view["eligible"]) == (False, False, True, True)
    site = view["sites"][0]
    body = {"site_id": site["id"], "site_url": site["url"], "package_id": view["package_id"], "enabled": True}
    view = helper.put(mode, json=body, headers=H).json()
    assert (view["enabled"], view["earlier_client"]) == (True, False)
    assert service_publication.enabled(db, client.id, T0)


@pytest.mark.parametrize(("closed", "goes"), [(timedelta(seconds=-1), False), (timedelta(0), True)])
def test_row_of_package_closed_before_the_decision_does_not_revive(owner, gw, db, closed, goes):
    """Раньше включение кончалось с пакетом, а строка оставалась включенной (1277-Д30)."""
    web, client = owner
    aid = add_article(db, client)
    site = db.scalar(select(Site).where(Site.client_id == client.id))
    old = sp.open_package(db, client.id)
    sa.save(db, None, client.id, site, old, True)
    old.closed_at, old.closed_reason = SINCE + closed, "replaced"
    db.commit()
    make_pkg(db, client, START, apm=30, term=1)
    pay(db, client)
    assert sa.allowed(db, client.id, site.id, DAY) is goes
    assert service_publication.automatic_ids(db, client.id, T0) == ({aid} if goes else set())
    assert web.get(URL).json() == (ON if goes else EARLIER)
    view = staff_user(gw, db, sections=("service_packages",)).get(urls(client)[0]).json()
    assert (view["enabled"], view["earlier_client"]) == (goes, not goes)
    assert put(web, True).json() == ON and sa.allowed(db, client.id, site.id, DAY)


@pytest.mark.parametrize(("before", "after", "goes"), [(None, None, False), (True, None, True), (False, True, True),
                                                       (True, False, False)])
def test_domain_move_keeps_who_approves(owner, gw, db, monkeypatch, before, after, goes):
    """Переезд создает новую карточку, но клиент тот же. Решает режим прежнего проекта в момент выдачи (1277-С5)."""
    web, client = owner
    if before is not None:
        put(web, before)
    admin = staff_user(gw, db, sections=("clients", "finance"))
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")  # после входа: новых людей этот режим не пускает
    move, new = "/api/admin/clients/%s/domain-move" % client.id, "https://novyi.example"
    body = {"expected_url": "https://ivan.example", "url": new, "confirmed": True}
    r = admin.post(move, json=body | {"reason": "relocation"}, headers=H)
    assert r.status_code == 201, r.text
    target = db.get(Client, uuid.UUID(r.json()["id"]))
    target.created_at = SINCE
    make_pkg(db, target, START, apm=30, term=1)
    pay(db, target)
    if after is not None:
        put(web, after)
    r = admin.post(move + "/activate", json=body | {"project_id": str(target.id)}, headers=H)
    assert r.status_code == 200, r.text
    assert sa.enabled(db, target.id, DAY) is goes
    assert sa.client_can_enable(db, target.id, DAY) is not goes
    db.execute(text("UPDATE platform_audit_log SET detail = '{}' WHERE action LIKE 'domain_move.%'"))
    db.commit()  # так удаление прежнего проекта стирает подробности
    assert not sa.enabled(db, target.id, DAY)


def test_progress_does_not_blame_us_while_client_approves(owner, db):
    """Старая включенная строка не действует: статья ждет клиента, а не проверки пакета (1277-Д37)."""
    _, client = owner
    add_article(db, client)
    site = db.scalar(select(Site).where(Site.client_id == client.id))
    old = sp.open_package(db, client.id)
    sa.save(db, None, client.id, site, old, True)
    old.closed_at, old.closed_reason = SINCE - timedelta(days=1), "replaced"
    db.commit()
    make_pkg(db, client, START, apm=30, term=1)
    pay(db, client)
    assert client_progress.site_queue(db, client, T0) == ("", None)
