"""Путь оплаченной услуги через отдельное право сотрудника и поддельный WordPress."""
from datetime import UTC, date, datetime

from sqlalchemy import select
from test_admin_ai_keys import staff_user
from test_publisher import FakeClock, make_client, pub
from test_publishing_import import MERGE, export_brief, write
from test_publishing_live import connect, publisher, source_for, wp_fake

from echo_api import service_package as sp
from echo_api.database import session_factory
from echo_api.finance.models import ClientPayment
from echo_api.models import Article, AuditLog, Membership, ServicePlan, Site
from echo_api.publishing.importer import import_tree


def test_paid_service_publishes_only_assigned_project(db, gw, monkeypatch, tmp_path):
    from helpers import ORIGIN

    headers = {"Origin": ORIGIN}
    day = date(2026, 12, 19)
    instant = datetime(2026, 12, 19, 9, tzinfo=UTC)
    monkeypatch.setattr(sp, "today", lambda: day)
    first = make_client(db, slug="kuhni", site="https://client.example")
    second = make_client(db, slug="sosed", site="https://other.example")
    owner = staff_user(gw, db, sections=("clients", "service_packages"))
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    # Оба проекта принадлежат одному человеку, который не является сотрудником.
    from notify_support import make_user

    person = make_user(db, "journey-owner")
    db.add_all([Membership(user_id=person.id, client_id=first, role="owner"),
                Membership(user_id=person.id, client_id=second, role="owner")])
    plan = ServicePlan(title="Путь", articles_per_month=3, term_months=1, price_minor=100000)
    db.add(plan)
    db.add_all([ClientPayment(client_id=cid, amount_minor=100000, paid_on=day,
                              period_from=day, period_to=date(2027, 1, 18)) for cid in (first, second)])
    db.commit()
    assert owner.get("/api/admin/finance/transactions").status_code == 403
    for cid in (first, second):
        r = owner.put("/api/admin/clients/%s/service-package" % cid,
                      json={"expected_package_id": None, "plan_id": str(plan.id), "started_on": day.isoformat()},
                      headers=headers)
        assert r.status_code == 200, r.text
    activation_url = "/api/admin/clients/%s/service-activation" % first
    info = owner.get(activation_url).json()
    site2 = db.scalar(select(Site).where(Site.client_id == second))
    payload = {"site_id": info["site_id"], "site_url": "https://client.example",
               "package_id": info["package_id"], "enabled": True}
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
