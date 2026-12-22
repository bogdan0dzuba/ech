"""Строка «cycle auto» сводки чисел: почему статьи клиента не выходят без согласования (Issue #625)."""
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from test_client_progress import numbers
from test_publisher import T0, imp, make_client

from echo_api import numbers_summary
from echo_api import service_activation as sa
from echo_api.models import Article, AuditLog, Client, Publication, ServicePackage, Site
from echo_api.publishing import service_publication

DAY = T0.date()


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(numbers_summary, "now", lambda: T0)


def package(db, cid, kind="free", internal=True, start=DAY):
    db.get(Client, cid).internal = internal
    pkg = ServicePackage(client_id=cid, plan_title="Тест", articles_per_month=30, term_months=1, started_on=start,
                         kind=kind)
    db.add(pkg)
    db.commit()
    return pkg


def site_row(db, art):
    return db.scalar(select(Publication).where(Publication.article_id == art, Publication.channel == "site"))


def auto(db):
    return [x for x in numbers(db) if x.startswith("  cycle auto:")]


def test_internal_free_package_turns_mode_on(db):
    cid = make_client(db)
    imp(db, cid, slug="first")
    package(db, cid)
    assert auto(db) == ["  cycle auto: mode=on hold=- ready=1 client=0"]


@pytest.mark.parametrize("case", ["none", "free_not_internal", "paid_without_payment"])
def test_commercial_reasons_share_one_code(db, case):
    """Журнал запуска публичный: нет тарифа, не тот вид и нет оплаты снаружи не различаются."""
    cid = make_client(db)
    if case != "none":
        package(db, cid, kind="free" if case == "free_not_internal" else "paid", internal=False)
    assert auto(db) == ["  cycle auto: mode=off hold=contract ready=0 client=0"]


def test_all_reasons_are_named_at_once(db):
    cid = make_client(db)
    pkg = package(db, cid, internal=False)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    db.add(sa.ServiceActivation(client_id=cid, site_id=site.id, package_id=pkg.id, site_url="https://old.example",
                                enabled=False))
    db.commit()
    assert auto(db) == ["  cycle auto: mode=off hold=address,switched_off,contract ready=0 client=0"]


def test_future_start_and_pause(db):
    cid = make_client(db)
    package(db, cid, start=DAY + timedelta(days=3))
    assert auto(db) == ["  cycle auto: mode=off hold=not_started ready=0 client=0"]
    db.scalar(select(ServicePackage).where(ServicePackage.client_id == cid)).started_on = DAY
    db.get(Client, cid).publishing_paused_at = datetime.now(UTC)
    db.commit()
    assert auto(db) == ["  cycle auto: mode=on hold=publishing_paused ready=0 client=0"]
    db.get(Client, cid).internal = False
    db.commit()
    assert auto(db) == ["  cycle auto: mode=off hold=publishing_paused,contract ready=0 client=0"]
    db.get(Client, cid).status = "suspended"
    db.commit()
    assert auto(db) == ["  cycle auto: mode=off hold=service_hold,publishing_paused,contract ready=0 client=0"]


def test_article_with_client_decision_is_not_ready(db):
    cid = make_client(db)
    package(db, cid)
    imp(db, cid, slug="first")
    second = imp(db, cid, slug="second").article_id
    db.add(AuditLog(client_id=cid, actor_role="client", action="article_revision_requested", object_id=str(second),
                    detail={}))
    db.commit()
    assert db.get(Article, second).status == "in_review"
    assert auto(db) == ["  cycle auto: mode=on hold=- ready=1 client=1"]


def test_client_places_articles_himself(db, monkeypatch):
    """Раздел на сайте ведет клиент: режим включен, но сами статьи не выйдут."""
    cid = make_client(db)
    package(db, cid)
    for mod in (numbers_summary, service_publication):
        monkeypatch.setattr(mod, "site_target", lambda *a, **kw: {"reason": "manual_section"})
    assert auto(db) == ["  cycle auto: mode=off hold=manual_section ready=0 client=0"]


def test_started_publication_is_not_ready(db):
    cid = make_client(db)
    package(db, cid)
    art = imp(db, cid, slug="first").article_id
    site_row(db, art).status = "unknown"
    db.commit()
    assert auto(db) == ["  cycle auto: mode=on hold=- ready=0 client=1"]


def test_spent_package_and_no_site(db):
    cid = make_client(db)
    pkg = package(db, cid)
    pkg.articles_per_month = 1
    for slug in ("first", "second"):
        art = imp(db, cid, slug=slug).article_id
        if slug == "first":
            row = site_row(db, art)
            row.status, row.published_at = "published", T0
    db.commit()
    assert auto(db) == ["  cycle auto: mode=on hold=package_exhausted ready=1 client=1"]
    other = Client(name="Без сайта", slug="no-site")
    db.add(other)
    db.commit()
    assert auto(db)[-1] == "  cycle auto: mode=off hold=no_site,contract ready=0 client=0"


def test_failure_keeps_the_rest_of_summary(db, monkeypatch):
    make_client(db)
    monkeypatch.setattr(sa, "current", lambda *a: 1 / 0)
    assert auto(db) == ["  cycle auto: failed (zerodivisionerror)"]
    assert any(x.startswith("  cycle: ") for x in numbers(db))
