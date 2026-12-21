"""Путь оплаченной услуги через отдельное право сотрудника и поддельный WordPress."""
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select
from test_admin_ai_keys import staff_user
from test_publisher import FakeClock, make_client, pub
from test_publishing_import import MERGE, export_brief, write
from test_publishing_live import connect, publisher, source_for, wp_fake

from echo_api import service_package as sp
from echo_api.database import session_factory
from echo_api.finance.models import ClientPayment
from echo_api.models import Article, AuditLog, Client, Membership, ServicePackage, ServicePlan, Site
from echo_api.publishing.importer import import_tree
from echo_api.service_activation import ServiceActivation


def test_replacement_requires_explicit_valid_target(db, gw, monkeypatch):
    from helpers import ORIGIN

    day = date(2026, 12, 19)
    monkeypatch.setattr(sp, "today", lambda: day)
    cid = make_client(db, slug="replacement", site="https://replace.example")
    owner = staff_user(gw, db, sections=("service_packages",))
    plans = [ServicePlan(title=title, articles_per_month=3, term_months=1, price_minor=100000)
             for title in ("Первый", "Второй")]
    db.add_all(plans)
    db.add(ClientPayment(client_id=cid, amount_minor=100000, paid_on=day,
                         period_from=day, period_to=date(2027, 1, 18)))
    db.commit()
    site = db.scalar(select(Site).where(Site.client_id == cid))
    target = {"site_id": str(site.id), "site_url": site.url}
    url = "/api/admin/clients/%s/service-package" % cid
    headers = {"Origin": ORIGIN}
    body = {"expected_package_id": None, "plan_id": str(plans[0].id), "started_on": day.isoformat()}
    assert owner.put(url, json={**body, "auto_publish": target}, headers=headers).status_code == 200
    old = sp.open_package(db, cid).id
    replacement = {**body, "expected_package_id": str(old), "plan_id": str(plans[1].id)}
    assert owner.put(url, json=replacement, headers=headers).status_code == 409
    assert owner.put(url, json={**replacement, "auto_publish": target}, headers=headers).status_code == 409
    activation = "/api/admin/clients/%s/service-activation" % cid
    assert owner.put(activation, json={**target, "package_id": str(old), "enabled": False},
                     headers=headers).status_code == 200
    response = owner.put(url, json={**replacement, "auto_publish": {**target, "site_url": "https://wrong.example"}},
                         headers=headers)
    assert response.status_code == 409
    db.expire_all()
    assert sp.open_package(db, cid).id == old
    assert db.get(ServiceActivation, cid).package_id == old
    response = owner.put(url, json={**replacement, "auto_publish": target}, headers=headers)
    assert response.status_code == 200, response.text
    db.expire_all()
    new = sp.open_package(db, cid).id
    assert new != old and db.get(ServiceActivation, cid).package_id == new


@pytest.mark.parametrize("mode", ["observe", "enforce"])
def test_paid_service_publishes_only_assigned_project(db, gw, monkeypatch, tmp_path, mode):
    from helpers import ORIGIN

    headers = {"Origin": ORIGIN}
    day = date(2026, 12, 19)
    instant = datetime(2026, 12, 19, 9, tzinfo=UTC)
    monkeypatch.setattr(sp, "today", lambda: day)
    first = make_client(db, slug="kuhni", site="https://client.example")
    second = make_client(db, slug="sosed", site="https://other.example")
    owner = staff_user(gw, db, sections=("clients", "service_packages"))
    monkeypatch.setenv("ECHO_PAID_ACCESS", mode)
    # Оба проекта принадлежат одному человеку, который не является сотрудником.
    from notify_support import make_user

    person = make_user(db, "journey-owner")
    db.add_all([Membership(user_id=person.id, client_id=first, role="owner"),
                Membership(user_id=person.id, client_id=second, role="owner")])
    plan = ServicePlan(title="Путь", articles_per_month=3, term_months=1, price_minor=100000)
    db.add(plan)
    db.commit()
    assert owner.get("/api/admin/finance/transactions").status_code == 403
    activation_url = "/api/admin/clients/%s/service-activation" % first
    package_url = "/api/admin/clients/%s/service-package" % first
    site1 = db.scalar(select(Site).where(Site.client_id == first))
    site2 = db.scalar(select(Site).where(Site.client_id == second))
    assignment = {"expected_package_id": None, "plan_id": str(plan.id), "started_on": day.isoformat()}
    target = {"site_id": str(site1.id), "site_url": site1.url}

    def assert_unchanged():
        db.expire_all()
        assert db.scalar(select(ServicePackage.id).where(ServicePackage.client_id == first)) is None
        assert db.get(ServiceActivation, first) is None
        assert not db.scalars(select(AuditLog).where(AuditLog.client_id == first,
                                                    AuditLog.action == "article_service_approved")).all()

    # Чужой сайт и отсутствие оплаты откатывают также создание пакета.
    r = owner.put(package_url, json={**assignment, "auto_publish": {
        "site_id": str(site2.id), "site_url": site2.url}}, headers=headers)
    assert r.status_code == 409 and r.json()["error"] == "assignment_changed"
    assert_unchanged()
    r = owner.put(package_url, json={**assignment, "auto_publish": target}, headers=headers)
    assert r.status_code == 409 and r.json()["error"] == "payment_required"
    assert_unchanged()
    db.add_all([ClientPayment(client_id=cid, amount_minor=100000, paid_on=day,
                              period_from=day, period_to=date(2027, 1, 18)) for cid in (first, second)])
    db.commit()
    r = owner.put(package_url, json={**assignment, "auto_publish": target}, headers=headers)
    assert r.status_code == 200, r.text
    # Ручное назначение сохраняется и не включает публикацию соседнего проекта.
    r = owner.put("/api/admin/clients/%s/service-package" % second, json=assignment, headers=headers)
    assert r.status_code == 200, r.text
    info = owner.get(activation_url).json()
    assert info["enabled"] and info["eligible"]
    payload = {**target, "package_id": info["package_id"], "enabled": True}
    assert owner.put(activation_url, json={**payload, "site_id": str(site2.id)},
                     headers=headers).status_code == 409
    assert owner.put(activation_url, json=payload, headers=headers).status_code == 200
    assert owner.get("/api/admin/clients/%s/service-activation" % second).json()["enabled"] is False

    for cid, slug in ((first, "kuhni"), (second, "sosed")):
        export_brief(db, cid, slug=slug)
        path = write(tmp_path / slug, date="2026-12-15")
        if slug != "kuhni":
            path = path.parent.parent.rename(path.parent.parent.with_name(slug)) / "2026-12" / path.name
        result = import_tree(session_factory(), slug, path, merge_sha=MERGE, now=instant)
        assert [row.status for row in result] == ["created"]
    db.expire_all()
    arts = {a.client_id: a for a in db.scalars(select(Article).where(Article.client_id.in_((first, second))))}
    assert all(a.status == "in_review" and a.approved_sha256 is None for a in arts.values())

    for cid, url in ((first, "https://client.example"), (second, "https://other.example")):
        connect(db, cid, site_url=url)
    fake = wp_fake()
    clock = FakeClock(instant)
    client = db.get(Client, first)
    client.publishing_paused_at = instant
    db.commit()
    publisher(source_for(fake), clock).run_once()
    assert not fake.posts
    client.publishing_paused_at = None
    db.commit()
    report = publisher(source_for(fake), clock).run_once()
    assert not any(key.startswith("client_error:") for key in report.counts), report.counts
    assert pub(db, arts[first].id).status == "published"
    assert len(fake.posts) == 1
    assert fake.requests and {r.headers["host"] for r in fake.requests} == {"client.example"}
    db.expire_all()
    assert arts[first].approved_sha256 == arts[first].content_sha256
    assert arts[first].approved_by is None
    assert arts[second].status == "in_review" and arts[second].approved_sha256 is None
    assert pub(db, arts[second].id).status == "pending"
    events = db.scalars(select(AuditLog).where(AuditLog.action == "article_service_approved")).all()
    assert [(e.client_id, e.actor_role) for e in events] == [(first, "system")]
    publisher(source_for(fake), clock).run_once()
    assert len(fake.posts) == 1


def test_assigned_site_enters_existing_generation_input(web, db, gw, monkeypatch):
    """После назначения готовый проект попадает в штатную выгрузку, без второго расписания."""
    from test_content_input import H, give_ymyl, item_of, manifest_of, ready, run

    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    boss, cid = ready(web, db, gw, monkeypatch)
    give_ymyl(db, cid)
    base = "/api/admin/clients/%s" % cid
    assert boss.put(base + "/strategy-month", json={"month_articles": None}, headers=H).status_code == 200
    day = sp.today()
    plan = ServicePlan(title="Ежедневный", articles_per_month=30, term_months=1, price_minor=100000)
    db.add(plan)
    db.add(ClientPayment(client_id=cid, amount_minor=100000, paid_on=day, period_from=day,
                         period_to=sp.month_window(day, 1)[1]))
    db.commit()
    site = db.scalar(select(Site).where(Site.client_id == cid))
    body = {"expected_package_id": None, "plan_id": str(plan.id), "started_on": day.isoformat(),
            "auto_publish": {"site_id": str(site.id), "site_url": site.url}}
    response = boss.put(base + "/service-package", json=body, headers=H)
    assert response.status_code == 200, response.text
    db.expire_all()
    assert sp.month_cap(db, cid) == (30, "package")
    assert boss.get(base + "/service-activation").json()["enabled"]
    item = item_of(run(db))
    assert set(item["files"]) == {"brief-public.md", "site-pages.tsv", "plan.tsv"}
    assert item_of(run(db, manifest_of(item))) is None
