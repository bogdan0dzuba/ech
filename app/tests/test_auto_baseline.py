"""Исходный срез система снимает и печатает сама перед первой публикацией (решение 1313)."""
from datetime import date, timedelta

import pytest
from sqlalchemy import select, text
from test_publisher import T0, FakeChannel, FakeClock, Platform, Source, approve, imp, pub, publisher
from test_service_package import make_pkg
from test_site_baseline import admin_user, ago, numbers, site_client
from test_work_access import pay

from echo_api import client_progress
from echo_api import site_baseline as sb
from echo_api import site_health as sh
from echo_api.models import AuditLog, Client, Site, SiteBaseline, SiteBaselineItem


def collect(db, cid, *sources):
    site = db.scalar(select(Site).where(Site.client_id == cid))
    for source in sources:
        period = {"period_from": ago(days=31), "period_to": ago(days=2)} if sh.SOURCES[source].get("period") else {}
        sh.record(db, cid, source, sh.subject_of(source, site), numbers(source), **period)
    db.commit()


def run(platform, at=T0):
    return publisher(Source(site=FakeChannel(platform)), FakeClock(at)).run_once().counts


def ready(db, slug="srez", **site):
    cid = site_client(db, slug, **site)
    aid = imp(db, cid).article_id
    approve(db, cid, aid)
    return cid, aid


def items(db, cid):
    db.expire_all()
    return {i.source: (i.status, i.reason, i.data) for i in db.scalars(
        select(SiteBaselineItem).where(SiteBaselineItem.client_id == cid))}


def queue(db, cid, at=T0):
    db.expire_all()
    return client_progress.site_queue(db, db.get(Client, cid), at)[0]


def test_numbers_are_ready_first_article_goes_with_system_baseline(db):
    cid, aid = ready(db)
    collect(db, cid, *sb.REQUIRED_SOURCES)
    assert queue(db, cid) == "go"
    platform = Platform()
    run(platform)
    assert platform.count() == 1 and pub(db, aid).status == "published"
    row = sb.baseline_of(db, cid)
    assert (row.sealed_role, row.sealed_by, row.created_by, row.control_url) == ("system", None, None, "https://srez.ru")
    got = items(db, cid)
    assert set(got) == set(sb.REQUIRED_SOURCES) and got["search"][2]["impressions"] == 1000
    log = db.scalar(select(AuditLog).where(AuditLog.action == sb.SEALED))
    assert (log.actor_role, log.detail) == ("system", {"no_data": []})


def test_absent_source_is_recorded_as_no_data_not_zero(db):
    cid, _ = ready(db, metrika_counter_id=None, webmaster_host_id=None)
    collect(db, cid, "speed")
    platform = Platform()
    run(platform)
    got = items(db, cid)
    assert platform.count() == 1 and got["speed"][0] == "ok"
    assert all(got[s] == ("unavailable", "not_connected", None) for s in ("indexing", "search", "goals"))


def test_connected_source_is_awaited_then_recorded_as_not_collected(db):
    cid, _ = ready(db)
    collect(db, cid, "speed", "indexing")
    site = db.scalar(select(Site).where(Site.client_id == cid))
    sh.record_error(db, cid, "goals", sh.subject_of("goals", site), "forbidden")
    db.commit()
    platform = Platform()
    assert queue(db, cid) == "baseline_wait"
    assert run(platform)["baseline_wait"] == 1
    late = T0 + sb.WAIT
    assert run(platform, late - timedelta(minutes=1))["baseline_wait"] == 1
    assert platform.count() == 0 and sb.baseline_of(db, cid) is None
    assert db.scalar(text("SELECT count(*) FROM audit_log WHERE action = 'baseline_waiting'")) == 1
    assert queue(db, cid, late) == "go"
    run(platform, late)
    got = items(db, cid)
    assert platform.count() == 1
    assert got["search"] == ("unavailable", "not_collected", None)
    assert got["goals"] == ("unavailable", "no_access", None)


def test_numbers_that_arrive_during_wait_open_publication(db):
    cid, _ = ready(db)
    platform = Platform()
    assert run(platform)["baseline_wait"] == 1
    collect(db, cid, *sb.REQUIRED_SOURCES)
    run(platform, T0 + timedelta(hours=1))
    assert platform.count() == 1 and {v[0] for v in items(db, cid).values()} == {"ok"}


def test_no_numbers_at_all_is_left_to_person(db):
    cid, _ = ready(db)
    platform = Platform()
    run(platform)
    late = T0 + sb.WAIT
    assert run(platform, late)["baseline_missing"] == 1
    assert platform.count() == 0 and db.scalar(select(SiteBaseline)) is None
    assert queue(db, cid, late) == "baseline_missing"


def test_draft_started_by_person_is_not_touched(db):
    cid, _ = ready(db)
    collect(db, cid, *sb.REQUIRED_SOURCES)
    sb.create(db, cid, admin_user(db), control_url="https://srez.ru/kontakty")
    db.commit()
    platform = Platform()
    assert run(platform)["baseline_missing"] == 1
    row = sb.baseline_of(db, cid)
    assert row.sealed_at is None and row.control_url.endswith("/kontakty") and items(db, cid) == {}
    assert queue(db, cid) == "baseline_unsealed" and platform.count() == 0


def test_new_site_address_waits_again_and_projects_are_separate(db):
    cid, _ = ready(db)
    other, _ = ready(db, "sosed")
    collect(db, other, *sb.REQUIRED_SOURCES)
    platform = Platform()
    counts = run(platform)
    assert counts["baseline_wait"] == 1 and platform.count() == 1
    assert sb.baseline_of(db, cid) is None and sb.baseline_of(db, other) is not None
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.url, site.webmaster_host_id = "https://novyy.ru", "https:novyy.ru:443"
    db.commit()
    collect(db, cid, "speed")
    assert sb.auto_plan(db, cid, T0 + sb.WAIT)[0] == "wait"  # ожидание прежнего адреса новому не засчитано


def test_unapproved_article_does_not_seal(db):
    cid = site_client(db)
    imp(db, cid)
    collect(db, cid, *sb.REQUIRED_SOURCES)
    run(Platform())
    assert sb.baseline_of(db, cid) is None


def test_article_that_waits_for_client_does_not_seal(db):
    """Режим включен, но статья на чувствительную тему ждет клиента: срез до его решения не снимается."""
    cid = site_client(db)
    client = db.get(Client, cid)
    make_pkg(db, client, date(2026, 12, 1), apm=30, term=1)
    pay(db, client)
    imp(db, cid)
    log = db.scalar(select(AuditLog).where(AuditLog.action == "article_imported"))
    log.detail = {**log.detail, "ymyl": "медицина"}
    db.commit()
    collect(db, cid, *sb.REQUIRED_SOURCES)
    assert run(Platform())["service_approval_missing"] == 1
    assert sb.baseline_of(db, cid) is None


@pytest.mark.parametrize("bad", ["one", "all"])
def test_rejected_numbers_never_become_a_baseline_value(db, bad):
    """Число проекции не проходит проверку каталога: «нет данных», а если не прошло ни одно, решает человек."""
    cid, _ = ready(db)
    collect(db, cid, *sb.REQUIRED_SOURCES)
    where = "" if bad == "all" else " AND source = 'speed'"
    db.execute(text("UPDATE site_metric SET data = CAST(:d AS jsonb) WHERE client_id = :c" + where),
               {"c": cid, "d": '{"perf_mobile": 900}'})
    db.commit()
    platform = Platform()
    counts = run(platform)
    if bad == "all":
        assert counts["baseline_missing"] == 1 and db.scalar(select(SiteBaseline)) is None
    else:
        assert platform.count() == 1 and items(db, cid)["speed"] == ("unavailable", "not_collected", None)


def test_wait_of_another_project_with_same_address_does_not_count(db):
    cid, _ = ready(db)
    run(Platform())
    twin, _ = ready(db, "dvoynik", url="https://srez.ru", webmaster_host_id="https:srez.ru:443")
    assert sb.auto_plan(db, cid, T0 + sb.WAIT)[0] == "manual"  # срок вышел, чисел нет
    assert sb.auto_plan(db, twin, T0 + sb.WAIT)[0] == "wait"
