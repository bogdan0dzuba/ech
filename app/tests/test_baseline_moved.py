"""Клиент переехал на другой домен (Issue #401): новому адресу свой срез «до», повтор не застревает."""
import uuid
from datetime import timedelta

import pytest
from notify_support import HEADERS
from sqlalchemy import select, text
from test_article_scope_keys import _alembic, _tmp_db_url
from test_auto_baseline import by_hand, collect, ready, run  # noqa: F401
from test_publisher import T0, FakeChannel, FakeClock, Platform, Source, new_article, pub, publisher
from test_site_baseline import admin_user, ago, site_client

from echo_api import client_progress
from echo_api import site_baseline as sb
from echo_api.models import Client, Publication, Site, SiteBaseline, SiteMetric, now

NEW = "https://novyy.ru"


def move(db, cid, url=NEW, **over):
    """Смена домена: числа прежнего сайта к новому не относятся, объекты источников другие."""
    site = db.scalar(select(Site).where(Site.client_id == cid).execution_options(populate_existing=True))
    host = url.split("//")[1]
    site.url, site.webmaster_host_id, site.metrika_counter_id = url, "https:%s:443" % host, 42
    for k, v in over.items():
        setattr(site, k, v)
    db.execute(SiteMetric.__table__.delete().where(SiteMetric.client_id == cid))
    db.commit()


def unknown(db, aid, at=T0 - timedelta(hours=1)):
    p = pub(db, aid)
    p.status, p.maybe_posted, p.target = "unknown", True, "kuhni.ru"
    p.attempt_id, p.attempt_started_at, p.heartbeat_at = uuid.uuid4(), at, at
    db.commit()
    return p


def repeat(db, aid):
    """Человек сказал «не вышло», но пост мог выйти: повтор со сверкой."""
    p = unknown(db, aid)
    p.status, p.reconcile_first = "pending", True
    db.commit()


def seal_by_hand(db, cid):
    user = admin_user(db)
    sb.create(db, cid, user, control_reason="single_page_site")
    for source in sb.REQUIRED_SOURCES:
        sb.add_item(db, cid, user, source=source, origin=sb.PROJECTION_ORIGIN[source], status="unavailable",
                    subject="x", captured_at=ago(minutes=1), reason="site_new")
    sb.seal(db, cid, user)
    db.commit()


def test_first_article_on_new_domain_waits_for_its_own_baseline(db):
    cid, first = ready(db)
    collect(db, cid, *sb.REQUIRED_SOURCES)
    platform = Platform()
    run(platform)
    assert pub(db, first).site_url == "https://srez.ru" and sb.site_changed(db, cid)
    move(db, cid)
    second = new_article(db, cid, slug="vtoraya")
    later = T0 + timedelta(days=1)
    assert run(platform, later)["baseline_wait"] == 1 and platform.count() == 1  # на новом сайте среза еще нет
    v = sb.view(db, cid)
    assert (v["state"], v["changed"], v["first_change_at"], v["other_site_baselines"]) == ("none", False, None, 1)
    assert sb.list_states(db, [cid])[cid] == {"state": "none", "waiting": 1}
    collect(db, cid, *sb.REQUIRED_SOURCES)
    run(platform, later)
    assert platform.count() == 2 and pub(db, second).site_url == NEW
    pub(db, second).published_at = now() + timedelta(minutes=1)  # часы публикатора в тесте свои, а печать по настоящим
    db.commit()
    db.expire_all()
    assert {b.site_url for b in db.scalars(select(SiteBaseline))} == {"https://srez.ru", NEW}
    v = sb.view(db, cid)
    assert v["state"] == "sealed" and v["late"] is False and v["changed"] is True  # статья прежнего сайта не в счет
    assert pub(db, first).site_url == "https://srez.ru"


def test_repeat_of_uncertain_publication_on_the_same_site_needs_no_baseline(db):
    cid, aid = ready(db)
    repeat(db, aid)
    platform = Platform()
    counts = run(platform)
    assert counts["baseline_wait"] == counts["baseline_missing"] == 0
    assert platform.count() == 1 and pub(db, aid).status == "published" and sb.baseline_of(db, cid) is None


@pytest.mark.parametrize("left", [unknown, repeat])
@pytest.mark.parametrize("numbers", [True, False])
def test_repeat_after_the_move_is_never_stuck(db, numbers, left):
    """Площадка прежняя (тот же репозиторий), домен другой: повтор уходит на новый сайт после его среза. Срез снимает
    система, а без чисел человек: пока стоп стоит, отказать ему нечем."""
    cid, aid = ready(db)
    left(db, aid)
    move(db, cid, **({} if numbers else {"webmaster_host_id": None, "metrika_counter_id": None}))
    assert sb.site_changed(db, cid) is False and pub(db, aid).site_url == "https://srez.ru"
    platform = Platform()
    if numbers:
        collect(db, cid, *sb.REQUIRED_SOURCES)
    else:
        collect(db, cid, "speed")
        db.execute(text("UPDATE site_metric SET status = 'error', data = NULL, error = 'no_rows'"))
        db.commit()
        run(platform)
        assert platform.count() == 0 and sb.list_states(db, [cid])[cid]["waiting"] == 1  # команда видит, что ждет
        seal_by_hand(db, cid)
    run(platform)
    assert platform.count() == 1 and pub(db, aid).status == "published" and pub(db, aid).site_url == NEW


def test_stopped_repeat_does_not_count_as_change_of_the_new_site(db):
    """Подключение сменили вместе с доменом: повтор останавливается, на новый сайт ничего не ушло."""
    cid, aid = ready(db)
    unknown(db, aid).status = "pending"
    db.commit()
    move(db, cid)
    publisher(Source(site=FakeChannel(Platform(), target="novyy.ru")), FakeClock(T0)).run_once()
    p = pub(db, aid)
    assert (p.status, p.maybe_posted, p.site_url) == ("failed", True, "https://srez.ru")
    assert sb.publish_gate(db, cid) == "baseline_missing"


@pytest.mark.parametrize("url", ["https://www.srez.ru", "http://srez.ru", "https://srez.ru/"])
def test_same_domain_written_differently_is_not_a_move(db, url):
    cid, aid = ready(db)
    unknown(db, aid)
    move(db, cid, url)
    assert sb.site_changed(db, cid) and sb.publish_gate(db, cid) is None
    assert sb.list_states(db, [cid])[cid]["state"] == "late" and sb.view(db, cid)["changed"] is True


@pytest.mark.parametrize("page,address", [
    (NEW + "/a/", NEW), ("https://blog.novyy.ru/a", NEW), ("https://NOVYY.ru?p=1", NEW),
    ("https://srez.ru/a/", "https://srez.ru"), ("https://drugoynovyy.ru/a/", "https://srez.ru"),
    (None, "https://srez.ru")])
def test_article_sent_before_the_move_and_live_after_it(db, page, address):
    """Запрос на слияние открыли до переезда, приняли после: нынешний сайт изменен, срез «до» уже не снять."""
    cid, aid = ready(db)
    p = unknown(db, aid)
    p.status = "awaiting"
    db.commit()
    move(db, cid)
    assert sb.publish_gate(db, cid) == "baseline_missing"
    p = pub(db, aid)
    p.status, p.url, p.published_at = "published", page, now()
    db.commit()
    assert pub(db, aid).site_url == address
    assert sb.site_changed(db, cid) is (address == NEW)


def test_attempt_that_never_left_forgets_the_old_address(db):
    """Отправка сорвалась до площадки: следующий неясный исход относится уже к нынешнему сайту."""
    cid, aid = ready(db)
    p = unknown(db, aid)
    p.status = "publishing"
    db.commit()
    p = pub(db, aid)
    p.status, p.maybe_posted = "pending", False
    db.commit()
    move(db, cid)
    unknown(db, aid)
    assert pub(db, aid).site_url == NEW


def test_return_to_the_old_domain_remembers_its_articles(db):
    cid, aid = ready(db)
    p = unknown(db, aid)
    p.status, p.published_at = "published", T0
    db.commit()
    move(db, cid)
    assert sb.publish_gate(db, cid) == "baseline_missing"
    move(db, cid, "https://srez.ru")
    assert sb.publish_gate(db, cid) is None and sb.list_states(db, [cid])[cid]["state"] == "late"


def test_moves_of_one_client_do_not_touch_another(db):
    a, aid = ready(db)
    b, bid = ready(db, "sosed")
    for x in (aid, bid):
        unknown(db, x)
    move(db, a)
    states = sb.list_states(db, [a, b])
    assert (states[a]["state"], states[b]["state"]) == ("none", "late")
    assert not sb.site_changed(db, a) and sb.site_changed(db, b)


def test_article_taken_by_hand_before_the_move_gets_baseline_of_the_new_site(by_hand, db, web):  # noqa: F811
    cid, _, state, take = by_hand
    collect(db, cid, *sb.REQUIRED_SOURCES)
    assert take().json() == {"taken": True}
    aid = db.scalar(select(Publication.article_id).where(Publication.client_id == cid, Publication.channel == "site"))
    base = "/api/articles/%s/manual" % aid

    def row():
        return next(r for r in web.get(base).json()["rows"] if r["channel"] == "site")

    move(db, cid)
    def card():
        db.expire_all()
        return client_progress.hand_queue(db, db.get(Client, cid), T0)

    assert row()["ready"] is True and card() == "manual"  # нажатие начнет ожидание чисел
    r = web.post(base + "/site/text", headers=HEADERS)
    assert r.status_code == 409 and r.json()["error"] == "baseline_wait"
    assert (row()["ready"], row()["reason"], card()) == (False, "baseline_wait", "baseline_wait")
    r = web.post(base + "/site/published", json={"url": NEW + "/a/"}, headers=HEADERS)
    assert r.status_code == 409 and r.json()["error"] == "baseline_wait"
    collect(db, cid, *sb.REQUIRED_SOURCES)
    assert row()["ready"] is True and card() == "manual"
    assert web.post(base + "/site/text", headers=HEADERS).status_code == 200
    db.expire_all()
    assert sb.baseline_of(db, cid).sealed_at is not None
    assert web.post(base + "/site/published", json={"url": NEW + "/a/"}, headers=HEADERS).json() == {"published": True}
    assert pub(db, aid).site_url == NEW


def test_text_given_before_the_move_can_be_marked_published(by_hand, db, web):  # noqa: F811
    cid, _, _, take = by_hand
    collect(db, cid, *sb.REQUIRED_SOURCES)
    take()
    aid = db.scalar(select(Publication.article_id).where(Publication.client_id == cid, Publication.channel == "site"))
    base = "/api/articles/%s/manual/site" % aid
    assert web.post(base + "/text", headers=HEADERS).status_code == 200
    move(db, cid)
    collect(db, cid, *sb.REQUIRED_SOURCES)
    r = web.post(base + "/published", json={"url": "https://srez.ru/a/"}, headers=HEADERS)
    assert r.json()["error"] == "foreign_host"
    db.expire_all()
    assert sb.baseline_of(db, cid) is None  # отказ срез не печатает
    assert web.post(base + "/published", json={"url": NEW + "/a/"}, headers=HEADERS).json() == {"published": True}
    db.expire_all()
    assert sb.baseline_of(db, cid).sealed_role == "system"


def test_only_site_rows_remember_the_address(db):
    from test_publisher import variant

    cid = site_client(db)
    aid = new_article(db, cid, variants=(variant(),))
    for channel in ("site", "tg"):
        p = pub(db, aid, channel)
        assert p.site_url is None  # статья еще не уходила
        p.status, p.published_at = "published", T0
    db.commit()
    assert pub(db, aid).site_url == "https://srez.ru" and pub(db, aid, "tg").site_url is None


def test_migration_marks_started_rows_with_the_current_address():
    from sqlalchemy import create_engine

    admin, name, url = _tmp_db_url()
    try:
        r = _alembic(url, "upgrade", "0188")
        assert r.returncode == 0, r.stderr[-800:]
        eng = create_engine(url)
        cid = str(uuid.uuid4())
        with eng.begin() as c:
            c.execute(text("INSERT INTO client (id, name, slug, status, created_at) "
                           "VALUES (:i, 'a', 'a', 'active', now())"), {"i": cid})
            c.execute(text("INSERT INTO site (id, client_id, url, engine, created_at, updated_at) "
                           "VALUES (:i, :c, 'https://srez.ru', 'unknown', now(), now())"),
                      {"i": str(uuid.uuid4()), "c": cid})
            for n, (status, maybe) in enumerate((("published", False), ("failed", True), ("pending", False))):
                aid = str(uuid.uuid4())
                c.execute(text("INSERT INTO article (id, client_id, slug, title, html, html_sha256, content_sha256, "
                               "merge_sha, status, brief_sha, source, created_at, updated_at) VALUES (:i, :c, :s, 't', "
                               "'h', 'h', 'c', 'm', 'in_review', '', 'import', now(), now())"),
                          {"i": aid, "c": cid, "s": "s%d" % n})
                c.execute(text("INSERT INTO publication (id, client_id, article_id, channel, mode, idempotency_key, "
                               "status, attempts, auto_retries_from_unknown, page_checks, reconcile_first, "
                               "maybe_posted, reconcile_errors, needs_human, alert_pending, last_reason, "
                               "created_at, updated_at) "
                               "VALUES (:i, :c, :a, 'site', 'auto', :k, :s, 0, 0, 0, false, :m, 0, false, false, '', "
                               "now(), now())"),
                          {"i": str(uuid.uuid4()), "c": cid, "a": aid, "k": "k%d" % n, "s": status, "m": maybe})
        r = _alembic(url, "upgrade", "head")
        assert r.returncode == 0, r.stderr[-800:]
        with eng.begin() as c:
            got = dict(c.execute(text("SELECT idempotency_key, site_url FROM publication")).all())
            assert got == {"k0": "https://srez.ru", "k1": "https://srez.ru", "k2": None}
            c.execute(text("UPDATE site SET url = 'https://novyy.ru'"))
            c.execute(text("UPDATE publication SET status = 'published' WHERE idempotency_key = 'k2'"))
            assert c.scalar(text("SELECT site_url FROM publication WHERE idempotency_key = 'k2'")) == NEW
        r = _alembic(url, "downgrade", "0188")
        assert r.returncode == 0, r.stderr[-800:]
        with eng.connect() as c:
            assert c.scalar(text("SELECT count(*) FROM pg_proc WHERE proname = 'publication_site_url'")) == 0
        eng.dispose()
    finally:
        with admin.connect() as c:
            c.execute(text('DROP DATABASE IF EXISTS "%s" WITH (FORCE)' % name))
        admin.dispose()
