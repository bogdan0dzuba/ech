"""Строка «cycle auto» сводки чисел: почему статьи клиента не выходят без согласования (Issue #625)."""
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from test_client_progress import numbers
from test_publisher import T0, imp, make_client

from echo_api import client_progress, numbers_summary
from echo_api import service_activation as sa
from echo_api.finance.models import ClientPayment
from echo_api.models import Article, AuditLog, Client, PageWatch, Publication, ServicePackage, Site
from echo_api.publishing import service_publication

DAY = T0.date()


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(numbers_summary, "now", lambda: T0)


def package(db, cid, kind="free", internal=True, start=DAY):
    db.get(Client, cid).internal = internal
    pkg = ServicePackage(client_id=cid, plan_title="Тест", articles_per_month=30, term_months=1, started_on=start,
                         kind=kind, ends_on=start + timedelta(days=30) if kind == "trial" else None)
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
    assert auto(db) == ["  cycle auto: mode=on hold=- ready=1 client=0 new=-"]


def pay(db, cid):
    """Оплата покрывает весь срок пакета."""
    db.add(ClientPayment(client_id=cid, amount_minor=100, currency="RUB", paid_on=DAY, period_from=DAY,
                         period_to=DAY + timedelta(days=60)))
    db.commit()


def test_public_log_does_not_tell_who_paid(db):
    """Журнал запуска публичный: у внешнего клиента с готовой статьей строки про статьи одинаковы, оплачен тариф или
    нет, а вид и допуск не названы."""
    cid = make_client(db)
    imp(db, cid, slug="first")
    pkg = package(db, cid, kind="paid", internal=False)

    def shown():
        db.expire_all()
        return [x for x in numbers(db) if x.startswith("  cycle")]

    unpaid = shown()
    pay(db, cid)
    assert service_publication.releases(db, cid, T0)  # оплата действительно меняет режим
    assert shown() == unpaid
    assert "  cycle auto: external" in unpaid and "  cycle articles: in_review:1" in unpaid
    assert "published/" not in str(unpaid)
    pkg.kind = "free"
    db.commit()
    assert shown() == unpaid


@pytest.mark.parametrize("code, outside", [("queued", False), ("waiting_client_approval", False),
                                           ("work_access", False), ("paused_client", True), ("publish_problem", True)])
def test_blocked_publication_is_named_outside_only_without_payment_hint(code, outside):
    steps = [{"key": "plan", "state": "blocked", "code": "x"}, {"key": "articles", "state": "done", "code": "ok"},
             {"key": "published", "state": "blocked", "code": code}]

    def named(internal):
        return [s["key"] for s in client_progress._named_blocked(Client(internal=internal), steps)]

    assert named(True) == ["plan", "published"]
    assert named(False) == (["plan", "published"] if outside else ["plan"])


def test_internal_project_without_package(db):
    cid = make_client(db)
    db.get(Client, cid).internal = True
    db.commit()
    assert auto(db) == ["  cycle auto: mode=off hold=contract ready=0 client=0 new=-"]


def test_all_reasons_are_named_at_once(db):
    cid = make_client(db)
    pkg = package(db, cid, kind="trial")
    site = db.scalar(select(Site).where(Site.client_id == cid))
    db.add(sa.ServiceActivation(client_id=cid, site_id=site.id, package_id=pkg.id, site_url="https://old.example",
                                enabled=False))
    db.commit()
    assert auto(db) == ["  cycle auto: mode=off hold=address,switched_off,contract ready=0 client=0 new=-"]


def test_future_start_and_pause(db):
    cid = make_client(db)
    package(db, cid, start=DAY + timedelta(days=3))
    assert auto(db) == ["  cycle auto: mode=off hold=not_started ready=0 client=0 new=-"]
    db.scalar(select(ServicePackage).where(ServicePackage.client_id == cid)).started_on = DAY
    db.get(Client, cid).publishing_paused_at = datetime.now(UTC)
    db.commit()
    assert auto(db) == ["  cycle auto: mode=on hold=publishing_paused ready=0 client=0 new=-"]
    row = db.scalar(select(ServicePackage).where(ServicePackage.client_id == cid))
    row.kind, row.ends_on = "trial", DAY + timedelta(days=30)
    db.commit()
    assert auto(db) == ["  cycle auto: mode=off hold=publishing_paused,contract ready=0 client=0 new=-"]
    db.get(Client, cid).status = "suspended"
    db.commit()
    assert auto(db) == ["  cycle auto: mode=off hold=service_hold,publishing_paused,contract ready=0 client=0 new=-"]


def test_article_with_client_decision_is_not_ready(db):
    cid = make_client(db)
    package(db, cid)
    imp(db, cid, slug="first")
    second = imp(db, cid, slug="second").article_id
    db.add(AuditLog(client_id=cid, actor_role="client", action="article_revision_requested", object_id=str(second),
                    detail={}))
    db.commit()
    assert db.get(Article, second).status == "in_review"
    assert auto(db) == ["  cycle auto: mode=on hold=- ready=1 client=1 new=-"]


def test_client_places_articles_himself(db, monkeypatch):
    """Раздел на сайте ведет клиент: режим включен, но сами статьи не выйдут."""
    cid = make_client(db)
    package(db, cid)
    for mod in (numbers_summary, service_publication):
        monkeypatch.setattr(mod, "site_target", lambda *a, **kw: {"reason": "manual_section"})
    assert auto(db) == ["  cycle auto: mode=off hold=manual_section ready=0 client=0 new=-"]


def test_started_publication_is_not_ready(db):
    cid = make_client(db)
    package(db, cid)
    art = imp(db, cid, slug="first").article_id
    site_row(db, art).status = "unknown"
    db.commit()
    assert auto(db) == ["  cycle auto: mode=on hold=- ready=0 client=1 new=-"]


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
    assert auto(db) == ["  cycle auto: mode=on hold=package_exhausted ready=1 client=1 new=-"]
    other = Client(name="Без сайта", slug="no-site", internal=True)
    db.add(other)
    db.commit()
    assert auto(db)[-1] == "  cycle auto: mode=off hold=no_site,contract ready=0 client=0 new=-"


def test_failure_keeps_the_rest_of_summary(db, monkeypatch):
    package(db, make_client(db))
    monkeypatch.setattr(sa, "current", lambda *a: 1 / 0)
    assert auto(db) == ["  cycle auto: failed (zerodivisionerror)"]
    assert any(x.startswith("  cycle: ") for x in numbers(db))


@pytest.mark.parametrize("values, word", [
    ({"enabled": True}, "go"), ({"enabled": True, "auto_state": "held"}, "auto"), ({"hold_new": True}, "owner"),
    ({"enabled": True, "auto_state": "released"}, "go"), ({}, "-"),
])
def test_log_says_who_holds_new_articles(db, values, word):
    cid = make_client(db)
    package(db, cid)
    db.add(PageWatch(client_id=cid, **values))
    db.commit()
    assert auto(db)[0].endswith(" new=" + word)
