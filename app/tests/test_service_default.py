"""Автоматическое принятие статей включено по умолчанию: порядок событий, выключение, внутренние проекты, кабинет."""
import itertools
from datetime import date, timedelta

import pytest
from helpers import ORIGIN, sign_in
from notify_support import HEADERS, client_of
from sqlalchemy import select
from test_admin_ai_keys import staff_user
from test_articles_api import add_article
from test_publisher import T0, FakeChannel, FakeClock, Platform, Source, imp, make_client, pub, publisher
from test_service_package import make_pkg, plan_of, publish
from test_work_access import pay

from echo_api import client_progress
from echo_api import service_activation as sa
from echo_api import service_package as sp
from echo_api.models import Article, Client, PlatformAuditLog, Publication, Site
from echo_api.notify import digest
from echo_api.publishing import service_publication

DAY = T0.date()
START, END = date(2026, 12, 1), date(2026, 12, 31)
H = {"Origin": ORIGIN}


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(sp, "today", lambda: DAY)


def project(db, slug="kuhni", *, paid=True, apm=30, **kw):
    client = db.get(Client, make_client(db, slug=slug, site="https://%s.ru" % slug, **kw))
    pkg = make_pkg(db, client, START, apm=apm, term=1)
    if paid:
        pay(db, client)
    return client, pkg, db.scalar(select(Site).where(Site.client_id == client.id))


def run(platform=None, at=T0):
    platform = platform or Platform()
    source = Source(site=FakeChannel(platform))
    return platform, publisher(source, FakeClock(at)).run_once()


def urls(client):
    base = "/api/admin/clients/%s" % client.id
    return base + "/service-activation", base + "/service-package"


@pytest.mark.parametrize("order", list(itertools.permutations(("site", "package", "payment", "article"))))
def test_any_order_of_events_turns_mode_on_without_button(db, order):
    client = db.get(Client, make_client(db))
    site = db.scalar(select(Site).where(Site.client_id == client.id))
    client.publishing_paused_at = None
    made = {}
    site_id, url = site.id, site.url
    db.delete(site)
    db.commit()
    steps = {"site": lambda: db.add(Site(id=site_id, client_id=client.id, url=url)),
             "package": lambda: make_pkg(db, client, START, apm=30, term=1), "payment": lambda: pay(db, client),
             "article": lambda: made.update(id=imp(db, client.id).article_id)}
    for name in order:
        assert not sa.allowed(db, client.id, site_id, DAY)
        steps[name]()
        db.commit()
        if name == "article":
            continue
        if {"site", "package", "payment"} <= set(order[:order.index(name) + 1]):
            break
    assert sa.allowed(db, client.id, site_id, DAY)
    assert db.get(sa.ServiceActivation, client.id) is None
    if "id" in made:
        # исходный срез относится к удаленной строке сайта: проверяем принятие, не выпуск
        assert service_publication.automatic_ids(db, client.id, T0) == {made["id"]}


def test_publisher_accepts_without_button_and_remembers_address(db):
    client, pkg, site = project(db)
    aid = imp(db, client.id).article_id
    platform, _ = run()
    assert platform.calls == 1 and pub(db, aid).status == "published"
    art = db.get(Article, aid, populate_existing=True)
    assert art.approved_by is None and art.approved_sha256 == art.content_sha256
    row = db.get(sa.ServiceActivation, client.id)
    assert (row.enabled, row.site_url, row.package_id) == (True, site.url, pkg.id)
    log = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "service.activation")).all()
    assert [(e.actor_role, e.detail["by_default"]) for e in log] == [("system", True)]


@pytest.mark.parametrize("why", ["unpaid", "voided", "other_period", "trial", "free", "future", "ended", "paused"])
def test_no_automatic_acceptance_without_valid_paid_package(db, why):
    client, pkg, _ = project(db, paid=why not in ("unpaid", "other_period"))
    if why == "other_period":
        pay(db, client, date(2026, 11, 1), date(2026, 11, 30), date(2026, 11, 1))
    elif why == "voided":
        from echo_api.finance.models import ClientPayment
        payment = db.scalar(select(ClientPayment))
        payment.voided_at, payment.void_reason = T0, "ошибка"
    elif why == "trial":
        pkg.kind, pkg.ends_on = "trial", END
    elif why == "free":
        pkg.kind = "free"  # бесплатный пакет внешнего клиента
    elif why == "future":
        pkg.started_on = DAY + timedelta(days=1)
    elif why == "ended":
        pkg.started_on, pkg.ends_on = START, DAY - timedelta(days=1)
    elif why == "paused":
        client.publishing_paused_at = T0
    aid = imp(db, client.id).article_id
    db.commit()
    platform, report = run()
    assert platform.calls == 0 and db.get(Article, aid, populate_existing=True).status == "in_review"
    assert db.get(sa.ServiceActivation, client.id) is None
    if why in ("unpaid", "voided", "other_period", "trial", "free", "future", "paused"):
        assert report.counts["clients_selected"] == 0  # адаптер сайта зря не открывается


def test_client_approval_still_works_without_payment(db):
    """Режим по умолчанию не отбирает обычный путь: согласованная клиентом статья выходит, как раньше."""
    client, _, _ = project(db, paid=False)
    aid = imp(db, client.id).article_id
    from test_publisher import approve
    approve(db, client.id, aid)
    platform, _ = run()
    assert platform.calls == 1


@pytest.mark.parametrize("quota", ["month", "day"])
def test_default_mode_keeps_limits(db, quota):
    client, _, _ = project(db, apm=1 if quota == "month" else 30)
    publish(db, client, date(2026, 12, 5) if quota == "month" else DAY)
    db.query(Publication).update({"attempt_started_at": None})
    if quota == "day":
        db.query(Publication).update({"published_at": T0 - timedelta(hours=2)})
    aid = imp(db, client.id).article_id
    db.commit()
    platform, _ = run()
    assert platform.calls == 0 and db.get(Article, aid, populate_existing=True).status == "in_review"


def test_staff_off_survives_package_payment_and_runs(db, gw):
    client, pkg, site = project(db)
    aid = imp(db, client.id).article_id
    helper = staff_user(gw, db, sections=("service_packages",))
    mode, package = urls(client)
    view = helper.get(mode).json()
    assert view["enabled"] and view["by_default"] and view["eligible"]
    off = {"site_id": str(site.id), "site_url": site.url, "package_id": str(pkg.id), "enabled": False}
    assert helper.put(mode, json=off, headers=H).json()["enabled"] is False
    body = {"plan_id": str(plan_of(db).id), "started_on": START.isoformat(), "expected_package_id": str(pkg.id)}
    assert helper.put(package, json=body, headers=H).status_code == 200
    pay(db, client, date(2027, 1, 1), date(2027, 1, 31), DAY)
    platform, _ = run()
    view = helper.get(mode).json()
    assert platform.calls == 0 and not view["enabled"] and not view["by_default"]
    assert db.get(Article, aid, populate_existing=True).status == "in_review"


def test_mode_continues_on_replaced_package(db, gw):
    client, pkg, _ = project(db)
    imp(db, client.id, slug="first")
    platform, _ = run()
    helper = staff_user(gw, db, sections=("service_packages",))
    body = {"plan_id": str(plan_of(db).id), "started_on": START.isoformat(), "expected_package_id": str(pkg.id)}
    assert helper.put(urls(client)[1], json=body, headers=H).status_code == 200
    second = imp(db, client.id, slug="second").article_id
    run(platform, T0 + timedelta(days=2))
    assert platform.calls == 2 and pub(db, second).status == "published"
    db.expire_all()
    assert db.get(sa.ServiceActivation, client.id).package_id == sp.open_package(db, client.id).id != pkg.id


@pytest.mark.parametrize("accepted", [False, True])
def test_new_address_waits_for_staff(web, gw, db, accepted):
    sign_in(web)
    client = client_of(db, "ivan")
    assert web.put("/api/site", headers=HEADERS, json={"url": "old.example", "engine": "tilda"}).status_code == 200
    pkg = make_pkg(db, client, START, apm=30, term=1)
    pay(db, client)
    add_article(db, client)
    site = db.scalar(select(Site).where(Site.client_id == client.id))
    if accepted:
        sa.remember(db, client.id)
        db.commit()
    assert sa.allowed(db, client.id, site.id, DAY)
    assert web.put("/api/site", headers=HEADERS, json={"url": "new.example", "engine": "tilda"}).status_code == 200
    db.expire_all()
    assert not sa.allowed(db, client.id, site.id, DAY) and not sa.enabled(db, client.id, DAY)
    helper = staff_user(gw, db, sections=("service_packages",))
    mode, _ = urls(client)
    view = helper.get(mode).json()
    assert view["site_changed"] and view["enabled"] is accepted
    body = {"site_id": str(site.id), "site_url": view["sites"][0]["url"], "package_id": str(pkg.id)}
    if accepted:
        assert view["reason"] == "site_changed"
        assert helper.put(mode, json=dict(body, enabled=False), headers=H).status_code == 200
    assert helper.put(mode, json=dict(body, enabled=True), headers=H).json()["eligible"] is True
    db.expire_all()
    assert sa.allowed(db, client.id, site.id, DAY)


def test_address_fixed_before_first_article_needs_no_check(web, gw, db):
    sign_in(web)
    client = client_of(db, "ivan")
    for url in ("tipo.example", "right.example"):
        assert web.put("/api/site", headers=HEADERS, json={"url": url, "engine": "tilda"}).status_code == 200
    make_pkg(db, client, START, apm=30, term=1)
    pay(db, client)
    assert sa.enabled(db, client.id, DAY)


def test_internal_project_uses_free_package_without_payment(db):
    client, pkg, site = project(db, paid=False)
    client.internal, pkg.kind = True, "free"
    aid = imp(db, client.id).article_id
    db.commit()
    platform, _ = run()
    assert platform.calls == 1 and pub(db, aid).status == "published"
    client.internal = False  # отметку сняли: бесплатный пакет внешнего клиента режим не дает
    db.commit()
    assert not sa.allowed(db, client.id, site.id, DAY)
    assert sa.eligibility(db, client.id, site.id, pkg.id, DAY) == "paid_package_required"


@pytest.fixture
def owner(web, gw, db):
    sign_in(web)
    client = client_of(db, "ivan")
    db.add(Site(client_id=client.id, url="https://ivan.example"))
    make_pkg(db, client, START, apm=30, term=1)
    pay(db, client)
    return web, client


def test_cabinet_does_not_ask_client_and_client_can_take_over(owner, db, monkeypatch):
    web, client = owner
    aid = str(add_article(db, client))
    window = (T0 - timedelta(days=1), T0)

    def asked():
        db.expire_all()
        lines = digest.collect(db, client.id, ("awaiting",), *window)
        pipe = sp.client_view(db, client.id)["pipeline"]
        counts = client_progress.article_counts(db, [client.id])[client.id]["articles"]
        return bool(lines), pipe["waiting_client"], pipe["queued"], dict(counts)

    from echo_api import articles_routes
    for module in (articles_routes, sp, client_progress):
        monkeypatch.setattr(module, "now", lambda: T0)
    assert web.get("/api/articles").json()[0]["auto_accept"] is True
    assert web.get("/api/articles/" + aid).json()["auto_accept"] is True
    assert web.get("/api/articles/auto-accept").json() == {"enabled": True}
    assert asked() == (False, 0, 1, {"automatic": 1})
    assert web.put("/api/articles/auto-accept", json={"enabled": True}, headers=HEADERS).status_code == 422
    assert web.put("/api/articles/auto-accept", json={"enabled": False}, headers=HEADERS).json() == {"enabled": False}
    assert web.get("/api/articles/auto-accept").json() == {"enabled": False}
    assert web.get("/api/articles").json()[0]["auto_accept"] is False
    assert asked() == (True, 1, 0, {"in_review": 1})
    log = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "service.activation")).all()
    assert [(e.actor_role, e.detail["enabled"], e.detail["by_client"]) for e in log] == [("client", False, True)]


def test_revised_version_waits_for_client(owner, db):
    web, client = owner
    aid = add_article(db, client)
    from echo_api.publishing import content
    assert content.request_revision(db, client.id, aid, "Уточнить", user_id=None, role="client", now=T0)
    add_article(db, client, html="<p>Исправлено</p>")
    db.commit()
    assert db.get(Article, aid, populate_existing=True).status == "in_review"
    assert service_publication.automatic_ids(db, client.id, T0) == set()


def test_only_project_owner_turns_mode_off(owner, db):
    from sqlalchemy import text
    web, client = owner
    db.execute(text("UPDATE membership SET role = 'member'"))
    db.commit()
    assert web.put("/api/articles/auto-accept", json={"enabled": False}, headers=HEADERS).status_code == 403
    assert db.get(sa.ServiceActivation, client.id) is None
