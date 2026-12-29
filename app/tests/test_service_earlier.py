"""Автоматическое принятие у всех клиентов, новых и прежних (решение 1364): кто может выключить и вернуть режим,
переезд на другой домен, статьи без записи о категории и обновленные до выхода."""
import uuid
from datetime import UTC, datetime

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
from echo_api.models import Article, AuditLog, Client, PlatformAuditLog, Site
from echo_api.publishing import content, service_publication

LONG_AGO = datetime(2026, 12, 1, tzinfo=UTC)
URL = "/api/articles/auto-accept"
OFF = {"enabled": False, "turned_off": True, "can_enable": True}
ON = {"enabled": True, "turned_off": False, "can_enable": False}


@pytest.fixture(autouse=True)
def dates(monkeypatch):
    monkeypatch.setattr(sp, "today", lambda: DAY)
    monkeypatch.setattr(articles_routes, "now", lambda: T0)
    monkeypatch.setattr(client_progress, "now", lambda: T0)


@pytest.fixture
def owner(web, gw, db):
    sign_in(web)
    client = client_of(db, "ivan")
    db.add(Site(client_id=client.id, url="https://ivan.example"))
    make_pkg(db, client, START, apm=30, term=1)
    pay(db, client)
    client.created_at = LONG_AGO
    db.commit()
    return web, client


def admin_view(gw, db, client):
    return staff_user(gw, db, sections=("service_packages",)).get(urls(client)[0]).json()


def put(web, on):
    return web.put(URL, json={"enabled": on}, headers=HEADERS)


def test_earlier_project_starts_with_mode_on(db):
    client, _, site = project(db)
    aid = imp(db, client.id).article_id
    client.created_at = LONG_AGO
    db.commit()
    assert sa.allowed(db, client.id, site.id, DAY)
    assert service_publication.automatic_ids(db, client.id, T0) == {aid}
    assert db.scalars(select(Client.id).where(sa.candidate(Client.id, DAY))).all() == [client.id]
    platform, _ = run()
    assert (platform.calls, pub(db, aid).status) == (1, "published")


def test_client_turns_mode_off_and_on_himself(owner, db):
    web, client = owner
    aid = add_article(db, client)
    assert web.get(URL).json() == {**ON, "stopped": "place"}
    assert web.get("/api/articles").json()[0]["auto_accept"] is True
    assert put(web, False).json() == OFF and put(web, False).json() == OFF
    assert web.get("/api/articles").json()[0]["auto_accept"] is False
    assert service_publication.automatic_ids(db, client.id, T0) == set()
    assert put(web, True).json() == ON
    assert service_publication.automatic_ids(db, client.id, T0) == {aid}
    log = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == sa.SAVED)
                     .order_by(PlatformAuditLog.id)).all()
    assert [(e.actor_role, e.detail["enabled"], e.detail["by_client"]) for e in log] == [
        ("client", False, True), ("client", True, True)]


def test_member_and_wrong_body_do_not_change_mode(owner, db):
    web, client = owner
    for body in ({"enabled": "yes"}, {"enabled": 1}, {}, {"enabled": True, "x": 1}):
        assert web.put(URL, json=body, headers=HEADERS).status_code == 422
    db.execute(text("UPDATE membership SET role = 'member'"))
    db.commit()
    assert put(web, False).status_code == 403 and db.get(sa.ServiceActivation, client.id) is None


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
    assert not service_publication.releases(db, client.id, T0)


@pytest.mark.parametrize("had_row", [True, False])
def test_turning_off_after_address_change_does_not_confirm_it(owner, gw, db, had_row):
    """Адрес сменили, затем клиент выключил режим: новый адрес он этим не подтвердил, включает сотрудник (1277-С4)."""
    web, client = owner
    aid = add_article(db, client)
    if had_row:
        put(web, False)
        put(web, True)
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


def test_staff_sees_mode_on_for_earlier_client(owner, gw, db):
    _, client = owner
    view = staff_user(gw, db, sections=("service_packages",)).get(urls(client)[0]).json()
    assert (view["enabled"], view["by_default"], view["earlier_client"], view["eligible"]) == (True, True, False, True)


def test_row_of_replaced_package_stays_on(owner, db):
    web, client = owner
    aid = add_article(db, client)
    site = db.scalar(select(Site).where(Site.client_id == client.id))
    old = sp.open_package(db, client.id)
    sa.save(db, None, client.id, site, old, True)
    old.closed_at, old.closed_reason = LONG_AGO, "replaced"
    db.commit()
    make_pkg(db, client, START, apm=30, term=1)
    pay(db, client)
    assert web.get(URL).json() == {**ON, "stopped": "place"}
    assert service_publication.automatic_ids(db, client.id, T0) == {aid}


@pytest.mark.parametrize(("before", "after", "goes"), [(None, None, True), (False, None, False), (False, True, True),
                                                       (None, False, False)])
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
    make_pkg(db, target, START, apm=30, term=1)
    pay(db, target)
    if after is not None:
        put(web, after)
    r = admin.post(move + "/activate", json=body | {"project_id": str(target.id)}, headers=H)
    assert r.status_code == 200, r.text
    assert sa.enabled(db, target.id, DAY) is goes
    assert sa.client_can_enable(db, target.id, DAY) is not goes
    view = admin_view(gw, db, target)
    assert (view["enabled"], view["earlier_client"]) == (goes, not goes)
    db.execute(text("UPDATE platform_audit_log SET detail = '{}' WHERE action LIKE 'domain_move.%'"))
    db.commit()  # так удаление прежнего проекта стирает подробности
    assert not sa.enabled(db, target.id, DAY)


def version(n, ymyl, slug="tema"):
    return content.ImportedArticle(slug=slug, title="Тема", html="<p>%s</p>" % n, content_sha256=n * 64,
                                   merge_sha=n * 40, ymyl=ymyl)


def put_version(db, client, n, ymyl="нет"):
    result = content.import_article(db, client.id, version(n, ymyl), now=T0)
    db.commit()
    return result.article_id


def records(db, aid):
    return db.scalars(select(AuditLog).where(AuditLog.object_id == str(aid),
                                             AuditLog.action == content.VERSION_RECORDED)).all()


@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize(("ymyl", "goes"), [("нет", True), ("финансы", False), ("", False)])
def test_repeated_import_records_missing_category(owner, db, changed, ymyl, goes):
    """Статьи, принятые до записи категории и коммита в журнал: повторный импорт дописывает их один раз."""
    web, client = owner
    if changed:
        put_version(db, client, "a", ymyl)
    aid = put_version(db, client, "b", ymyl)
    for log in db.scalars(select(AuditLog).where(AuditLog.object_id == str(aid))):
        log.detail = {k: v for k, v in log.detail.items() if k not in ("ymyl", "merge_sha")}
    db.commit()
    assert service_publication.automatic_ids(db, client.id, T0) == set()
    assert web.get("/api/articles/%s" % aid).json()["topic_unmarked"] is True
    again = content.ImportedArticle(**{**vars(version("b", ymyl)), "merge_sha": "d" * 40})  # новый коммит, файл прежний
    for _ in range(2):
        assert content.import_article(db, client.id, again, now=T0).status == "unchanged"
        db.commit()
    added = [{"sha": "b" * 64, "merge_sha": "b" * 40, "ymyl": ymyl}] if ymyl else []
    assert [r.detail for r in records(db, aid)] == added
    assert service_publication.automatic_ids(db, client.id, T0) == ({aid} if goes else set())
    card = web.get("/api/articles/%s" % aid).json()
    assert (card["sensitive"], card["topic_unmarked"]) == (ymyl == "финансы", ymyl == "")
    assert all(h["kind"] != content.VERSION_RECORDED for h in web.get("/api/articles/%s/card" % aid).json()["history"])


def test_complete_record_is_not_repeated(owner, db):
    _, client = owner
    for n in "aabb":
        aid = put_version(db, client, n)
    assert records(db, aid) == []


def test_record_does_not_cancel_client_decision(owner, db):
    """Отказ по статье без категории: повторный импорт дописывает категорию, но решение остается за клиентом."""
    _, client = owner
    aid = put_version(db, client, "a")
    db.execute(text("UPDATE audit_log SET detail = detail - 'ymyl' WHERE action = 'article_imported'"))
    assert content.request_revision(db, client.id, aid, "Уточнить", user_id=None, role="client", now=T0)
    put_version(db, client, "a")
    assert len(records(db, aid)) == 1
    put_version(db, client, "b")
    assert db.get(Article, aid, populate_existing=True).status == "in_review"
    assert service_publication.automatic_ids(db, client.id, T0) == set()


def test_our_update_before_release_does_not_need_client(db):
    """Текст или дату обновил наш импорт, клиент по статье ничего не решал: выходит новая версия."""
    client, _, _ = project(db)
    put_version(db, client, "a")
    aid = put_version(db, client, "b")
    assert service_publication.automatic_ids(db, client.id, T0) == {aid}
    assert run()[0].calls == 1
    assert db.get(Article, aid, populate_existing=True).approved_sha256 == "b" * 64


@pytest.mark.parametrize(("steps", "goes"), [
    (("system", "b"), True),              # приняла система, затем обновили текст: принимает и новый
    (("system", "withdraw", "a"), False),  # тот же текст после снятия требует нового согласия (решение 84)
    (("client", "b"), False),             # согласовал человек: новую версию решает он
    (("system", "return", "b"), False),   # режим выключали, статью вернули клиенту
])
def test_who_decides_after_acceptance(owner, db, steps, goes):
    _, client = owner
    aid = put_version(db, client, "a")
    for step in steps:
        art = db.get(Article, aid, populate_existing=True)
        if step == "system":
            assert service_publication.approve(db, art, T0)
        elif step == "client":
            assert content.approve_article(db, client.id, aid, art.content_sha256, user_id=None, role="client", now=T0)
        elif step == "return":
            assert service_publication.return_unsent(db, client.id, T0) == 1
        elif step == "withdraw":
            assert content.withdraw_article(db, client.id, "tema", now=T0).status == "withdrawn"
        else:
            put_version(db, client, step)
        db.commit()
    assert db.get(Article, aid, populate_existing=True).status == "in_review"
    assert service_publication.automatic_ids(db, client.id, T0) == ({aid} if goes else set())


@pytest.mark.parametrize(("first", "second"), [("право", "нет"), ("нет", "право"), ("нет", "")])
def test_sensitive_or_unmarked_update_waits_for_client(owner, db, first, second):
    _, client = owner
    put_version(db, client, "a", first)
    put_version(db, client, "b", second)
    assert service_publication.automatic_ids(db, client.id, T0) == set()


def test_progress_waits_for_client_only_when_mode_is_off(owner, db):
    web, client = owner
    add_article(db, client)
    assert client_progress.site_queue(db, client, T0) != ("", None)
    put(web, False)
    assert client_progress.site_queue(db, client, T0) == ("", None)
