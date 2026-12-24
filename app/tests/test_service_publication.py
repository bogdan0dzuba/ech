"""Автопубликация оплаченного сайта: версия, разрешение, темп и незавершенная доставка."""

from datetime import timedelta

import pytest
from sqlalchemy import delete, select, update
from test_publisher import (
    T0,
    FakeChannel,
    FakeClock,
    Platform,
    Source,
    imp,
    make_client,
    new_article,
    pub,
    publisher,
    variant,
)

from echo_api import publish_pace, service_activation
from echo_api.models import Article, AuditLog, Publication, ServicePackage, Site
from echo_api.publishing import content as content


def activate(db, monkeypatch, cid):
    site = db.scalar(select(Site).where(Site.client_id == cid))
    pkg = ServicePackage(
        client_id=cid, plan_title="Тест", articles_per_month=60, term_months=1, started_on=T0.date(), kind="paid"
    )
    db.add(pkg)
    db.flush()
    db.add(
        service_activation.ServiceActivation(
            client_id=cid, site_id=site.id, package_id=pkg.id, site_url=site.url, enabled=True
        )
    )
    db.commit()
    # Оплата и срок проверяются тестами service_activation. Здесь моделируем смену разрешения.
    monkeypatch.setattr(
        service_activation,
        "allowed",
        lambda session, client, site_id, on: bool(
            (a := session.get(service_activation.ServiceActivation, client, populate_existing=True))
            and a.enabled
            and a.site_id == site_id
            and a.site_url == session.scalar(select(Site.url).where(Site.id == site_id))
        ),
    )


@pytest.mark.parametrize("start_hour,delay,service", [(20, 90, True), (9, 780, True), (20, 90, False)])
@pytest.mark.send_hours
def test_article_every_day_without_drift(db, monkeypatch, start_hour, delay, service):
    """Статья доходит до сайта через delay минут (PR, сборка): все равно ровно одна в каждый день по Москве."""
    cid = make_client(db, site_daily_limit=1)
    if service:
        activate(db, monkeypatch, cid)
    for i in range(8):
        (imp if service else new_article)(db, cid, slug=f"day-{i}")
    clock = FakeClock(T0.replace(hour=start_hour))
    worker = publisher(Source(site=FakeChannel(Platform())), clock)
    for _ in range(6 * 24):
        if worker.run_once().counts["published"]:
            db.execute(update(Publication).where(Publication.published_at == clock())
                       .values(published_at=clock() + timedelta(minutes=delay)))
            db.commit()
        clock.advance(hours=1)
    rows = db.execute(select(Publication.published_at, Publication.attempt_started_at)
                      .where(Publication.published_at.is_not(None)).order_by(Publication.published_at)).all()
    days = [r.published_at.astimezone(publish_pace.MSK).date() for r in rows]
    assert len(days) >= 6 and days == [days[0] + timedelta(days=i) for i in range(len(days))]
    starts = [r.attempt_started_at for r in rows]
    assert all(10 <= t.astimezone(publish_pace.MSK).hour < 21 for t in starts)
    assert all(b - a >= publish_pace.MIN_GAP for a, b in zip(starts, starts[1:], strict=False))


def test_service_publishes_only_site_one_per_day(db, monkeypatch):
    cid = make_client(db, site_daily_limit=2)
    activate(db, monkeypatch, cid)
    first = imp(db, cid, slug="first", variants=(variant(),), now=T0 - timedelta(seconds=1)).article_id
    second = imp(db, cid, slug="second").article_id
    assert content.approve_variant(
        db,
        cid,
        first,
        "tg",
        db.scalar(
            select(content.ArticleVariant.content_sha256).where(
                content.ArticleVariant.article_id == first, content.ArticleVariant.channel == "tg"
            )
        ),
        user_id=None,
        role="client",
        now=T0,
    )
    db.commit()
    site, social, clock = Platform(), Platform(), FakeClock()
    worker = publisher(Source(site=FakeChannel(site), tg=FakeChannel(social, channel="tg")), clock)
    worker.run_once()
    worker.run_once()
    assert site.calls == 1 and social.calls == 0
    assert db.get(Article, first, populate_existing=True).status == "approved"
    assert pub(db, first, "tg").status == "pending"
    clock.advance(hours=19, minutes=59)  # T0 12:00 по Москве: новый день уже идет, но прошло меньше 20 часов
    worker.run_once()
    assert site.calls == 1
    clock.advance(minutes=2)
    worker.run_once()
    assert site.calls == 2
    assert pub(db, second).status == "published"


@pytest.mark.parametrize("decision", ["reject", "revision", "no_proof", "api"])
def test_no_automatic_approval_after_decision(db, monkeypatch, decision):
    cid = make_client(db)
    activate(db, monkeypatch, cid)
    aid = imp(db, cid).article_id
    art = db.get(Article, aid, populate_existing=True)
    if decision in ("reject", "revision"):
        fn = content.reject_article if decision == "reject" else content.request_revision
        assert fn(db, cid, aid, "Проверить", user_id=None, role="client", now=T0)
    elif decision == "no_proof":
        db.execute(delete(AuditLog).where(AuditLog.client_id == cid, AuditLog.action == "article_imported"))
    else:
        art.source = "api"
    db.commit()
    site = Platform()
    publisher(Source(site=FakeChannel(site)), FakeClock()).run_once()
    assert site.calls == 0
    assert db.get(Article, aid, populate_existing=True).status != "approved"


def test_revoked_permission_after_claim_prevents_send(db, monkeypatch):
    cid = make_client(db)
    activate(db, monkeypatch, cid)
    aid = imp(db, cid).article_id
    platform = Platform()
    channel = FakeChannel(platform)
    worker = publisher(Source(site=channel), FakeClock())
    from echo_api.publishing.publisher import RunReport

    claim = worker.claim(cid, {"site": channel}, RunReport())
    assert claim and claim.service_authorized
    db.get(service_activation.ServiceActivation, cid).enabled = False
    db.commit()
    worker.publish_claimed(claim, channel, RunReport())
    assert platform.calls == 0 and pub(db, aid).status == "pending"


def test_awaiting_site_blocks_next_even_after_day(db, monkeypatch):
    cid = make_client(db)
    activate(db, monkeypatch, cid)
    first = imp(db, cid, slug="first").article_id
    imp(db, cid, slug="second")
    row = pub(db, first)
    row.status = "awaiting"
    row.attempt_started_at = T0
    db.commit()
    clock = FakeClock(T0 + timedelta(days=2))
    platform = Platform()
    publisher(Source(site=FakeChannel(platform)), clock).run_once()
    assert platform.calls == 0


def test_confirmed_awaiting_row_releases_next_article(db, monkeypatch):
    """Строка, вышедшая через awaiting (блог на поддомене, Тильда, репозиторий сайта), хранит maybe_posted. Ее исход
    известен, поэтому следующую статью она держит только сутки, а не навсегда. У failed признак по-прежнему держит."""
    cid = make_client(db)
    activate(db, monkeypatch, cid)
    first = imp(db, cid, slug="first").article_id
    second = imp(db, cid, slug="second").article_id
    row = pub(db, first)
    row.status, row.maybe_posted, row.attempt_started_at = "failed", True, T0
    db.commit()
    platform = Platform()
    clock = FakeClock(T0 + timedelta(days=2))
    worker = publisher(Source(site=FakeChannel(platform)), clock)
    worker.run_once()
    assert platform.calls == 0
    row = pub(db, first)
    row.status, row.published_at = "published", T0 + timedelta(hours=1)
    db.commit()
    worker.run_once()
    assert platform.calls == 1 and pub(db, second).status == "published"


@pytest.mark.parametrize("change", ["package", "site_url"])
def test_accepted_version_survives_new_package_but_not_new_address(db, monkeypatch, change):
    from echo_api.publishing import service_publication
    from echo_api.publishing.publisher import RunReport

    cid = make_client(db)
    activate(db, monkeypatch, cid)
    aid = imp(db, cid).article_id
    platform = Platform()
    channel = FakeChannel(platform)
    worker = publisher(Source(site=channel), FakeClock())
    claim = worker.claim(cid, {"site": channel}, RunReport())
    assert claim and claim.service_authorized
    activation = db.get(service_activation.ServiceActivation, cid)
    if change == "package":
        pkg = db.get(ServicePackage, activation.package_id)
        pkg.closed_at, pkg.closed_reason = T0, "replaced"
        db.flush()
        db.add(ServicePackage(client_id=cid, plan_title="Новый", articles_per_month=30,
                              term_months=1, started_on=T0.date(), kind="paid"))
        db.commit()
        assert service_publication.enabled(db, cid, T0)
        worker.publish_claimed(claim, channel, RunReport())
        assert platform.calls == 1 and pub(db, aid).status == "published"
        return
    site = db.get(Site, activation.site_id)
    site.url = "https://new.example"
    db.commit()
    assert not service_publication.enabled(db, cid, T0)
    activation.site_url = site.url  # сотрудник сверил новый адрес: версия, принятая для прежнего, сама не выходит
    db.commit()
    assert not service_publication.authorized(db, db.get(Article, aid), T0)
    worker.publish_claimed(claim, channel, RunReport())
    assert platform.calls == 0 and pub(db, aid).status == "pending"
