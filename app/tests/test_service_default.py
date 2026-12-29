"""Автоматическое принятие статей включено по умолчанию: порядок событий, выключение, внутренние проекты, кабинет."""
import itertools
import threading
import time
from datetime import date, timedelta

import pytest
from helpers import ORIGIN, sign_in
from notify_support import HEADERS, client_of
from sqlalchemy import select, text, update
from test_admin_ai_keys import staff_user
from test_articles_api import MERGE, add_article
from test_crosspost import BODY, DESC, World, release
from test_publisher import T0, FakeChannel, FakeClock, Platform, Source, imp, make_client, make_user, pub, publisher
from test_service_package import make_pkg, plan_of, publish
from test_work_access import pay

from echo_api import article_card, client_overview, client_progress
from echo_api import service_activation as sa
from echo_api import service_package as sp
from echo_api.database import session_factory
from echo_api.models import Article, AuditLog, Client, PlatformAuditLog, Publication, Site
from echo_api.notify import digest
from echo_api.publishing import content, restore_guard, service_publication

DAY = T0.date()
START, END = date(2026, 12, 1), date(2026, 12, 31)
H = {"Origin": ORIGIN}
OFF = {"enabled": False, "turned_off": True, "can_enable": True}
PLACE = {"stopped": "place"}  # в GET: сайт этих тестов не подключен, статье выйти некуда (release_stop)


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
    assert web.get("/api/articles/auto-accept").json() == {
        "enabled": True, "turned_off": False, "can_enable": False, **PLACE}
    assert asked() == (False, 0, 1, {"automatic": 1})
    assert web.put("/api/articles/auto-accept", json={"enabled": False}, headers=HEADERS).json() == OFF
    assert web.get("/api/articles/auto-accept").json() == {**OFF, **PLACE}
    assert web.get("/api/articles").json()[0]["auto_accept"] is False
    assert asked() == (True, 1, 0, {"in_review": 1})
    log = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "service.activation")).all()
    assert [(e.actor_role, e.detail["enabled"], e.detail["by_client"]) for e in log] == [("client", False, True)]


@pytest.mark.parametrize("who", ["client", "staff"])
def test_turning_off_returns_unsent_versions_to_client(owner, db, who):
    web, client = owner
    site, package = db.scalar(select(Site).where(Site.client_id == client.id)), sp.open_package(db, client.id)
    accepted, started, by_client = (add_article(db, client, slug=s) for s in ("prinyata", "nachata", "klient"))
    for aid in (accepted, started):
        assert service_publication.approve(db, db.get(Article, aid), T0)
    art = db.get(Article, by_client)
    assert content.approve_article(db, client.id, art.id, art.content_sha256,
                                   user_id=db.scalar(text("SELECT user_id FROM membership LIMIT 1")),
                                   role="client", now=T0)
    pub(db, started).status = "unknown"
    other, _, _ = project(db, "sosed")
    foreign = imp(db, other.id).article_id
    assert service_publication.approve(db, db.get(Article, foreign), T0)
    if who == "staff":
        db.execute(text("UPDATE app_user SET platform_role = 'super_admin'"))
    db.commit()
    if who == "client":
        r = web.put("/api/articles/auto-accept", json={"enabled": False}, headers=HEADERS)
    else:
        r = web.put(urls(client)[0], headers=H, json={
            "site_id": str(site.id), "site_url": site.url, "package_id": str(package.id), "enabled": False})
    assert r.status_code == 200, r.text
    db.expire_all()
    rows = {aid: db.get(Article, aid) for aid in (accepted, started, by_client)}
    assert [(a.status, a.approved_sha256 is not None) for a in rows.values()] == [
        ("in_review", False), ("approved", True), ("approved", True)]
    returned = db.scalars(select(AuditLog.object_id).where(AuditLog.action == "article_service_returned")).all()
    assert returned == [str(accepted)]
    assert service_publication.automatic_ids(db, client.id, T0) == set()  # второй раз сама не принимается
    # клиент согласовал возвращенную версию: повторное выключение его решение не снимает
    art = rows[accepted]
    assert content.approve_article(db, client.id, accepted, art.content_sha256, user_id=rows[by_client].approved_by,
                                   role="client", now=T0)
    assert service_publication.return_unsent(db, client.id, T0) == 0
    assert db.get(Article, foreign, populate_existing=True).status == "approved"  # чужой проект не тронут


@pytest.mark.parametrize("decline", [content.reject_article, content.request_revision])
def test_declined_text_is_not_accepted_under_new_name(owner, db, decline):
    """Файл переименовали: импорт заводит новую статью с теми же байтами. Решение клиента по ним остается в силе."""
    web, client = owner
    old = add_article(db, client)
    assert decline(db, client.id, old, "Не нужно", user_id=None, role="client", now=T0)
    sha = db.get(Article, old).content_sha256
    renamed, fresh = add_article(db, client, slug="novoe-imya"), add_article(db, client, slug="drugaya")
    assert service_publication.automatic_ids(db, client.id, T0) == {renamed, fresh}
    db.execute(text("UPDATE article SET content_sha256 = :s WHERE id = :a"), {"s": sha, "a": renamed})
    db.execute(text("UPDATE audit_log SET detail = jsonb_set(detail, '{sha}', to_jsonb(CAST(:s AS text))) "
                    "WHERE object_id = :a"), {"s": sha, "a": str(renamed)})
    db.commit()
    assert service_publication.automatic_ids(db, client.id, T0) == {fresh}
    other, _, _ = project(db, "sosed")  # отказ клиента другому проекту не мешает
    same = content.ImportedArticle(slug="tot-zhe", title="Тот же текст", html="<p>v1</p>", content_sha256=sha,
                                   merge_sha="a" * 40, ymyl="нет")
    twin = content.import_article(db, other.id, same, now=T0).article_id
    db.commit()
    assert service_publication.automatic_ids(db, other.id, T0) == {twin}


@pytest.mark.parametrize("ymyl, sensitive", [("медицина", True), ("нет", False), (None, False)])
def test_card_says_why_sensitive_article_waits(owner, db, ymyl, sensitive):
    web, client = owner
    aid = str(add_article(db, client))
    log = db.scalar(select(AuditLog).where(AuditLog.action == "article_imported"))
    log.detail = {**{k: v for k, v in log.detail.items() if k != "ymyl"}, **({"ymyl": ymyl} if ymyl else {})}
    db.commit()
    card = web.get("/api/articles/" + aid).json()
    assert card["sensitive"] is sensitive and card["topic_unmarked"] is (ymyl is None)


@pytest.mark.parametrize("before, after, logged, sensitive, unmarked", [
    ("медицина", "медицина", True, True, False),
    ("нет", "право", True, True, False),
    ("медицина", "нет", True, False, False),    # категорию сменили в карточке вместе с текстом
    ("медицина", "медицина", False, True, False),  # обновление до решения 1329: категории в журнале нет
    ("медицина", "", True, True, False),        # отметку убрали: прежняя чувствительная действует
    ("нет", "нет", False, False, True),         # прежнее «нет» новую версию не описывает
])
def test_changed_text_keeps_sensitive_topic(owner, db, before, after, logged, sensitive, unmarked):
    web, client = owner
    first = content.ImportedArticle(slug="tema", title="Тема", html="<p>v1</p>", content_sha256="b" * 64,
                                    merge_sha=MERGE, ymyl=before)
    aid = content.import_article(db, client.id, first, now=T0).article_id
    second = content.ImportedArticle(slug="tema", title="Тема", html="<p>v2</p>", content_sha256="c" * 64,
                                     merge_sha=MERGE, ymyl=after)
    assert content.import_article(db, client.id, second, now=T0).status == "updated"
    if not logged:
        log = db.scalar(select(AuditLog).where(AuditLog.action == "article_content_changed"))
        log.detail = {k: v for k, v in log.detail.items() if k != "ymyl"}
    db.commit()
    card = web.get("/api/articles/%s" % aid).json()
    assert (card["sensitive"], card["topic_unmarked"]) == (sensitive, unmarked)
    # чувствительную тему или версию без отметки решает человек
    assert service_publication.automatic_ids(db, client.id, T0) == set()


def test_topic_of_returned_text_is_the_latest_one(db):
    """Вернулись к прежнему тексту: действует последняя запись о нем, а не первая."""
    client, _, _ = project(db)
    item = lambda n, ymyl: content.ImportedArticle(slug="tema", title="Тема", html="<p>%s</p>" % n,  # noqa: E731
                                                   content_sha256=n * 64, merge_sha=MERGE, ymyl=ymyl)
    for n, ymyl in (("b", "нет"), ("c", "нет"), ("b", "право")):
        aid = content.import_article(db, client.id, item(n, ymyl), now=T0).article_id
    db.commit()
    assert service_publication.topic(db, db.get(Article, aid)) == "право"


@pytest.mark.parametrize("waits", [None, "off", "ymyl"])
def test_announcement_does_not_overtake_client_decision(db, waits):
    """Канал подключен и анонсы разрешены (решение 1272): анонс идет только за вышедшей статьей."""
    w = World(db)
    client = db.get(Client, w.cid)
    pkg = make_pkg(db, client, START, apm=30, term=1)
    pay(db, client)
    w.allow()
    item = content.ImportedArticle(slug="kak-vybrat", title="Как выбрать кухню", html="<p>v1</p>", merge_sha="a" * 40,
                                   content_sha256="b" * 64, meta_description=DESC, body_md=BODY,
                                   ymyl="финансы" if waits == "ymyl" else "нет")
    aid = content.import_article(db, w.cid, item, now=T0).article_id
    if waits == "off":
        sa.save(db, None, w.cid, db.scalar(select(Site).where(Site.client_id == w.cid)), pkg, False)
    db.commit()
    w.run(times=4)
    assert (w.site.calls, w.tg_platform.calls) == ((1, 1) if waits is None else (0, 0))
    if waits is None:
        return
    art = db.get(Article, aid, populate_existing=True)
    assert content.approve_article(db, w.cid, aid, art.content_sha256, user_id=None, role="client", now=T0)
    db.commit()
    w.run(times=4)
    assert (w.site.calls, w.tg_platform.calls) == (1, 1)


def test_revised_version_waits_for_client(owner, db):
    web, client = owner
    aid = add_article(db, client)
    assert content.request_revision(db, client.id, aid, "Уточнить", user_id=None, role="client", now=T0)
    add_article(db, client, html="<p>Исправлено</p>")
    db.commit()
    assert db.get(Article, aid, populate_existing=True).status == "in_review"
    assert service_publication.automatic_ids(db, client.id, T0) == set()


def test_only_project_owner_turns_mode_off(owner, db):
    web, client = owner
    db.execute(text("UPDATE membership SET role = 'member'"))
    db.commit()
    assert web.put("/api/articles/auto-accept", json={"enabled": False}, headers=HEADERS).status_code == 403
    assert db.get(sa.ServiceActivation, client.id) is None


def waiting_for_lock(db):
    """Другое соединение этой базы ждет блокировку."""
    for _ in range(200):
        db.rollback()
        if db.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                          "AND wait_event_type = 'Lock'")):
            return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize("change", ["address", "off"])
def test_change_during_first_acceptance_is_respected(db, change):
    """Публикатор уже выбрал статью, а адрес сайта меняют или режим выключают в открытой транзакции."""
    client, pkg, site = project(db)
    cid, site_id, aid = client.id, site.id, imp(db, client.id).article_id
    platform, other = Platform(), session_factory()()
    try:
        if change == "off":
            content.lock_client(other, cid)
        other.scalar(select(Client.id).where(Client.id == cid).with_for_update())
        fresh = other.get(Site, site_id)
        if change == "address":
            fresh.url = "https://new.example"
            sa.on_site_changed(other, cid, None, "client")
        else:
            sa.save(other, None, cid, fresh, sp.open_package(other, cid), False)
        other.flush()
        worker = threading.Thread(target=run, args=(platform,))
        worker.start()
        waited = waiting_for_lock(db)
        other.commit()
        worker.join(30)
    finally:
        other.close()
    assert waited and not worker.is_alive() and platform.calls == 0
    db.expire_all()
    assert db.get(Article, aid).status == "in_review" and not sa.allowed(db, cid, site_id, DAY)
    row = db.get(sa.ServiceActivation, cid)
    assert row is None if change == "address" else row.enabled is False


@pytest.mark.parametrize("rival", ["site_change", "article_decision"])
def test_turning_off_does_not_deadlock_with_same_person_in_other_tab(owner, db, rival):
    """Смена адреса держит строку человека и ждет строку клиента: выключение клиента занимать не должно. Решение по
    статье держит блокировку клиента и пишет журнал со ссылкой на человека: его строку выключение запирать не должно."""
    web, client = owner
    cid, other, codes = client.id, session_factory()(), []
    try:
        other.execute(text("SET LOCAL lock_timeout = '3s'"))
        user_id = other.scalar(text("SELECT user_id FROM membership"))
        if rival == "site_change":
            other.execute(text("SELECT id FROM app_user FOR UPDATE"))
        else:
            content.lock_client(other, cid)
        worker = threading.Thread(target=lambda: codes.append(
            web.put("/api/articles/auto-accept", json={"enabled": False}, headers=HEADERS).status_code))
        worker.start()
        waited = waiting_for_lock(db)
        if rival == "site_change":
            other.scalar(select(Client.id).where(Client.id == cid).with_for_update())
        else:
            content.audit(other, cid, "article_approved", role="client", user_id=user_id, now=T0)
        other.commit()
        worker.join(30)
    finally:
        other.close()
    assert waited and codes == [200]


def test_client_choice_before_payment_is_kept(web, gw, db, monkeypatch):
    from echo_api import articles_routes
    for module in (articles_routes, sp):
        monkeypatch.setattr(module, "now", lambda: T0)  # пакет и оплата теста кончаются 31.12.2026
    sign_in(web)
    client = client_of(db, "ivan")
    url = "/api/articles/auto-accept"

    def off():
        return web.put(url, json={"enabled": False}, headers=HEADERS)

    assert (off().status_code, off().json()["error"]) == (409, "auto_accept_unavailable")
    db.add(Site(client_id=client.id, url="https://ivan.example"))
    db.commit()
    assert off().status_code == 409
    make_pkg(db, client, START, apm=30, term=1)
    add_article(db, client)
    assert web.get(url).json() == {"enabled": False, "turned_off": False, "can_enable": False, **PLACE}
    unpaid = {**OFF, "can_enable": False}  # включать пока нечего: нет оплаты
    assert off().json() == unpaid and off().json() == unpaid
    pay(db, client)
    assert web.get(url).json() == {**OFF, **PLACE} and service_publication.automatic_ids(db, client.id, T0) == set()
    log = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "service.activation")).all()
    assert len(log) == 1  # повтор ничего не пишет


def test_site_filled_by_client_keeps_decision(owner, db, monkeypatch):
    """Статьи ставит на сайт сам клиент: система их не выпустит, поэтому решение остается за ним."""
    from echo_api import articles_routes
    monkeypatch.setattr(articles_routes, "now", lambda: T0)
    web, client = owner
    add_article(db, client)
    item = web.get("/api/articles").json()[0]
    assert item["auto_accept"] and item["publish_target"]["ready"] is False  # чего не хватает для выхода, видно сразу
    site = db.scalar(select(Site).where(Site.client_id == client.id))
    site.blog_place, site.blog_url = "path", "https://ivan.example/blog"
    db.commit()
    item = web.get("/api/articles").json()[0]
    assert (item["auto_accept"], item["publish_target"]) == (False, None)
    assert web.get("/api/articles/auto-accept").json() == {
        "enabled": False, "turned_off": False, "can_enable": False, "stopped": None}


@pytest.mark.parametrize(("found", "shown", "problem"), [("published", "published", 0), ("unknown", "failed", 1)])
def test_article_found_on_site_after_restore_asks_nothing(owner, db, monkeypatch, found, shown, problem):
    """База восстановлена из копии: согласование пропало, а сверка нашла статью на сайте или не дала ответа."""
    from echo_api import articles_routes
    for module in (articles_routes, sp):
        monkeypatch.setattr(module, "now", lambda: T0)
    web, client = owner
    aid = add_article(db, client)
    row = db.scalar(select(Publication).where(Publication.article_id == aid, Publication.channel == "site"))
    row.status = found
    if found == "published":
        row.published_at, row.url = T0, "https://ivan.example/kak-vybrat/"
    db.commit()
    item = web.get("/api/articles").json()[0]
    assert (item["status"], item["auto_accept"]) == (shown, False)
    assert service_publication.automatic_ids(db, client.id, T0) == set()
    lines = digest.collect(db, client.id, ("awaiting",), T0 - timedelta(days=1), T0 + timedelta(days=1))
    assert not any("Ждут согласования" in line for line in lines)
    pipe = sp.client_view(db, client.id)["pipeline"]
    assert (pipe["waiting_client"], pipe["queued"], pipe["publish_problem"]) == (0, 0, problem)


def _gap(db, now):
    """Запрет из-за разрыва по времени: последний запуск публикатора был два часа назад."""
    restore_guard.check(db, now - timedelta(hours=2), run_gap=None)
    assert restore_guard.check(db, now).hold_reason == "run_gap"


def _by_hand(db, now):
    restore_guard.hold(db, now, window_from=now - timedelta(hours=1))


def _by_hand_then_gap(db, now):
    """restore-hold, затем проход публикатора позже чем через час: причина запрета остается прежней."""
    restore_guard.hold(db, now - timedelta(hours=2), window_from=now - timedelta(hours=3))
    assert restore_guard.check(db, now).hold_since == now


@pytest.mark.parametrize(("hold", "waits"), [(_by_hand, True), (_by_hand_then_gap, True), (_gap, False)])
def test_after_restore_articles_wait_for_client(owner, db, hold, waits):
    """Отказ клиента после копии пропал вместе с базой: статья на рассмотрении сама не выходит (1277-Д25, С3).
    Простой публикатора базу не меняет, после него режим работает как прежде."""
    web, client = owner
    old = add_article(db, client)
    hold(db, T0)
    during = add_article(db, client, slug="vo-vremya", html="<p>во время запрета</p>")  # пропала и импортирована снова
    restore_guard.record_unaccepted(db, {(client.slug, "ne-prinyata")}, T0)
    release(db, T0, user_id=None)
    db.commit()
    assert service_publication.automatic_ids(db, client.id, T0) == (set() if waits else {old, during})
    texts = [h["text"] for h in web.get("/api/articles/%s/card" % old).json()["history"]]
    assert ("После восстановления данных статья ждет вашего решения" in texts) is waits
    late = add_article(db, client, slug="ne-prinyata", html="<p>принята позже</p>")
    fresh = add_article(db, client, slug="novaya", html="<p>новая</p>")
    ids = service_publication.automatic_ids(db, client.id, T0)
    assert late not in ids and fresh in ids
    renamed = add_article(db, client, slug="kak-vybrat-kuhnyu")  # тот же текст в файле с другим именем
    db.execute(update(Article).where(Article.id == renamed).values(
        content_sha256=select(Article.content_sha256).where(Article.id == old).scalar_subquery()))
    db.execute(update(AuditLog).where(AuditLog.object_id == str(renamed), AuditLog.action == "article_imported").values(
        detail={"sha": db.get(Article, old).content_sha256, "merge_sha": MERGE, "ymyl": "нет"}))
    db.commit()
    assert (renamed in service_publication.automatic_ids(db, client.id, T0)) is not waits
    if waits:  # решение клиента по-прежнему действует
        art = db.get(Article, old)
        assert content.approve_article(db, client.id, old, art.content_sha256, user_id=None, role="client", now=T0)


def _system_accepted(db, client, slug, **row):
    """Статья, которую приняла система; row: состояние строки сайта в копии."""
    aid = add_article(db, client, slug=slug, html="<p>%s</p>" % slug)
    assert service_publication.approve(db, db.get(Article, aid), T0)
    if row:
        db.execute(update(Publication).where(Publication.id == pub(db, aid).id).values(**row))
    db.commit()
    return aid


def _waits(db, aid):
    return db.scalars(select(AuditLog.detail).where(AuditLog.object_id == str(aid),
                                                    AuditLog.action == "article_restore_waits")).all()


@pytest.mark.parametrize(("hold", "waits"), [(_by_hand, True), (_by_hand_then_gap, True), (_gap, False)])
@pytest.mark.parametrize("closed_pr", [False, True])
def test_update_of_accepted_article_waits_for_client_after_restore(owner, db, hold, waits, closed_pr):
    """1364-Р1: принятая системой статья в копии `approved`. Просьба клиента о правках после копии пропала, и новую
    версию система не принимает сама, даже если PR со статьей закрыли уже после снятия запрета."""
    web, client = owner
    in_pr = {"status": "awaiting", "maybe_posted": True} if closed_pr else {}
    aid = _system_accepted(db, client, "prinyata", **in_pr)
    hold(db, T0)
    release(db, T0, user_id=None)
    db.commit()
    assert _waits(db, aid) == ([{"accepted": True}] if waits else [])
    assert db.get(Article, aid, populate_existing=True).status == "approved"
    texts = [h["text"] for h in web.get("/api/articles/%s/card" % aid).json()["history"]]
    assert ("После восстановления данных новую версию статьи утверждаете вы" in texts) is waits
    assert "После восстановления данных статья ждет вашего решения" not in texts
    if closed_pr:
        db.execute(update(Publication).where(Publication.article_id == aid).values(status="failed", maybe_posted=False))
        db.commit()
    add_article(db, client, slug="prinyata", html="<p>обновлена</p>")
    assert db.get(Article, aid, populate_existing=True).status == "in_review"
    assert service_publication.automatic_ids(db, client.id, T0) == (set() if waits else {aid})


def test_accepted_article_without_update_goes_out_after_restore(db):
    """Без нового текста принятая статья выходит без клиента. Вышедшая и решенные человеком без отметки."""
    client, _, _ = project(db)
    aid = _system_accepted(db, client, "prinyata")
    done = _system_accepted(db, client, "vyshla", status="published", published_at=T0 - timedelta(days=3))
    mine = add_article(db, client, slug="soglasovana", html="<p>согласована</p>")
    assert content.approve_article(db, client.id, mine, db.get(Article, mine).content_sha256,
                                   user_id=make_user(db), role="client", now=T0)
    no = add_article(db, client, slug="otklonena", html="<p>отклонена</p>")
    assert content.reject_article(db, client.id, no, "Не то", user_id=None, role="client", now=T0)
    _by_hand(db, T0)
    release(db, T0, user_id=None)
    db.commit()
    assert [len(_waits(db, a)) for a in (aid, done, mine, no)] == [1, 0, 0, 0]
    art = db.get(Article, aid, populate_existing=True)
    assert art.status == "approved" and service_publication.authorized(db, art, T0)
    platform = Platform()
    # первый проход сверяет строку с сайтом после восстановления, отправляет следующий; на сайт в день выходит одна
    # статья, при равных датах порядок случаен: вторая из двух готовых выйдет завтра
    for at in (timedelta(minutes=20), timedelta(minutes=40), timedelta(days=1), timedelta(days=1, minutes=20)):
        run(platform, at=T0 + at)
    assert pub(db, aid).status == "published" and platform.count(pub(db, aid).idempotency_key) == 1
    art = db.get(Article, aid, populate_existing=True)
    history = article_card._history(db, client.id, art, [pub(db, aid)])
    assert "article_restore_waits" not in [h["kind"] for h in history]  # вышла: новой версии не будет


@pytest.mark.parametrize("event", service_publication.DECIDED)
def test_any_earlier_decision_keeps_version_for_client(owner, db, event):
    _, client = owner
    aid = add_article(db, client)
    assert service_publication.automatic_ids(db, client.id, T0) == {aid}
    content.audit(db, client.id, event, role="system", object_id=aid, now=T0)
    db.commit()
    assert service_publication.automatic_ids(db, client.id, T0) == set()


@pytest.mark.parametrize("broken", ["sha", "merge_sha", "ymyl_other", "ymyl_absent", "role", "source", "withdrawn",
                                    "approved_sha256"])
def test_only_proven_first_import_is_accepted(owner, db, broken):
    _, client = owner
    aid = add_article(db, client)
    art = db.get(Article, aid)
    log = db.scalar(select(AuditLog).where(AuditLog.action == "article_imported", AuditLog.object_id == str(aid)))
    if broken in ("sha", "merge_sha"):
        log.detail = {**log.detail, broken: "0" * len(log.detail[broken])}
    elif broken == "ymyl_other":
        log.detail = {**log.detail, "ymyl": "медицина"}
    elif broken == "ymyl_absent":  # импорт до решения 1277
        log.detail = {k: v for k, v in log.detail.items() if k != "ymyl"}
    elif broken == "role":
        log.actor_role = "admin"
    elif broken == "source":
        art.source = "api"
    elif broken == "withdrawn":
        art.withdrawn_at = T0
    else:
        art.approved_sha256 = art.content_sha256
    db.commit()
    assert service_publication.automatic_ids(db, client.id, T0) == set()


def test_projects_do_not_affect_each_other(db):
    first, _, _ = project(db)
    second, _, site = project(db, slug="okna")
    one, two = imp(db, first.id).article_id, imp(db, second.id).article_id
    assert service_publication.automatic_ids(db, first.id, T0) == {one}
    sa.on_site_changed(db, first.id, None, "client")
    content.audit(db, first.id, "article_rejected", role="client", object_id=two, now=T0)  # чужая запись о статье
    db.commit()
    assert service_publication.automatic_ids(db, first.id, T0) == set()
    assert service_publication.automatic_ids(db, second.id, T0) == {two}
    assert sa.allowed(db, second.id, site.id, DAY)
    empty = db.get(Client, make_client(db, slug="empty", site="https://empty.ru"))
    sa.on_site_changed(db, empty.id, None, "client")
    db.commit()
    assert not sa._address_changed(db, empty.id)  # статьи есть только у соседей


def test_payment_end_after_acceptance_keeps_mode_but_stops_release(db):
    """Режим остается включенным и ждет оплаты: клиента решение не спрашиваем, без оплаты статья не выходит."""
    from echo_api.finance.models import ClientPayment
    client, _, _ = project(db)
    imp(db, client.id, slug="first")
    platform, _ = run()
    second = imp(db, client.id, slug="second").article_id
    payment = db.scalar(select(ClientPayment))
    payment.voided_at, payment.void_reason = T0, "ошибка"
    db.commit()
    run(platform, T0 + timedelta(days=2))
    assert platform.calls == 1 and service_publication.automatic_ids(db, client.id, T0) == {second}


def test_staff_cannot_confirm_new_address_by_repeat_or_new_package(db, gw):
    client, pkg, site = project(db)
    sa.remember(db, client.id)
    site.url = "https://new.example"
    db.commit()
    helper = staff_user(gw, db, sections=("service_packages",))
    mode, package = urls(client)
    body = {"site_id": str(site.id), "site_url": site.url, "package_id": str(pkg.id), "enabled": True}
    r = helper.put(mode, json=body, headers=H)
    assert (r.status_code, r.json()["error"]) == (409, "site_changed")
    r = helper.put(package, headers=H, json={
        "plan_id": str(plan_of(db).id), "started_on": START.isoformat(), "expected_package_id": str(pkg.id),
        "auto_publish": {"site_id": str(site.id), "site_url": site.url}})
    assert (r.status_code, r.json()["error"]) == (409, "site_changed")
    db.expire_all()
    assert sp.open_package(db, client.id).id == pkg.id and not sa.enabled(db, client.id, DAY)


def test_progress_queue_follows_default_mode(db):
    """«Ход работы» и публикатор согласны и без строки режима: в очереди, ждет сверки адреса, ждет решения клиента."""
    client, _, site = project(db)
    imp(db, client.id)

    def queue():
        db.expire_all()
        return client_progress.site_queue(db, db.get(Client, client.id), T0)[0]

    assert queue() == "go"
    site.engine, site.blog_place, site.blog_url = "other", "path", site.url + "/blog"
    db.commit()
    assert queue() == ""  # на сайт ставит клиент: сначала его решение
    site.engine, site.blog_place, site.blog_url = "wordpress", None, None
    sa.on_site_changed(db, client.id, None, "client")
    db.commit()
    assert queue() == "auto_blocked"
    platform, _ = run()
    assert platform.calls == 0


def medical(db, aid):
    """Чувствительная тема: статью смотрит специалист клиента, система ее не принимает."""
    for log in db.scalars(select(AuditLog).where(AuditLog.object_id == str(aid))):
        if (log.detail or {}).get("ymyl"):
            log.detail = {**log.detail, "ymyl": "медицина"}


@pytest.mark.parametrize("why", ["unpaid", "ended", "lapsed"])
def test_progress_names_the_tariff_that_holds_a_ready_article(db, monkeypatch, why):
    """Issue #1778, п. 3: выход держит только тариф, согласовывать статью никого не просим. После оплаты она выходит."""
    monkeypatch.setattr(client_progress, "NEEDS", {**client_progress.NEEDS, "published": ()})
    client, pkg, site = project(db, paid=False)
    if why == "ended":
        pay(db, client)
        pkg.ends_on = DAY - timedelta(days=1)
    elif why == "lapsed":  # режим уже действовал, а статью система приняла до того, как оплату аннулировали
        sa.remember(db, client.id)
        db.get(sa.ServiceActivation, client.id).enabled = True
    aid = imp(db, client.id).article_id
    db.commit()
    monkeypatch.setattr(client_progress, "datetime", type("D", (), {"now": staticmethod(lambda tz: T0)}))

    def published():
        db.expire_all()
        built = client_progress.build(db, db.get(Client, client.id))
        return built["steps"][-1], built

    step, built = published()
    assert (step["key"], step["code"], step["who"], step["text"]) == (
        "published", "tariff_hold", "team", client_progress.TARIFF_HOLD)
    assert "оплат" not in step["text"]  # общие слова: решение 1257, Д3
    assert built["tariff_hold"] == ("package_ended" if why == "ended" else "payment_required")
    assert "tariff" not in str(built["codes"]) and "published" not in built["codes"]["blocked"]  # журнал публичный
    exact = {t: client_overview.card(db, db.get(Client, client.id), tariffs=t)["progress"] for t in (True, False)}
    assert exact[False]["steps"][-1]["text"] == client_progress.TARIFF_HOLD and "tariff_hold" not in exact[False]
    assert exact[True]["steps"][-1]["text"] == client_overview.HOLDS[built["tariff_hold"]]
    if why == "unpaid":
        pay(db, client)
        db.commit()
        assert published()[0]["code"] == "queued"
        assert run()[0].calls == 1 and pub(db, aid).status == "published"


def test_tariff_words_do_not_hide_other_articles(db, monkeypatch):
    """Рядом статья на ручной публикации и медицинская: каждая остановка названа, шаг остается сделанным."""
    client, pkg, _ = project(db)
    first = imp(db, client.id, slug="pervaya").article_id
    assert run()[0].calls == 1 and pub(db, first).status == "published"
    db.get(sa.ServiceActivation, client.id).enabled = True
    db.execute(text("UPDATE finance.client_payment SET voided_at = now(), void_reason = 'ошибка'"))
    imp(db, client.id, slug="vtoraya")
    aid = imp(db, client.id, slug="medicina").article_id
    medical(db, aid)
    db.commit()
    monkeypatch.setattr(client_progress, "datetime", type("D", (), {"now": staticmethod(lambda tz: T0)}))

    def last():
        db.expire_all()
        return client_progress.build(db, db.get(Client, client.id))["steps"][-1]

    got = last()
    assert got["done"] and got["text"] == "Вышло статей на сайте: 1. %s %s" % (
        client_progress.TARIFF_HOLD, "Остальные статьи на рассмотрении ждут согласования («Статьи»).")
    monkeypatch.setattr(client_progress, "queue_state", lambda *a: ("manual", None))
    got = last()["text"]
    assert client_progress.QUEUE_STOP["manual"][1] in got and client_progress.TARIFF_HOLD in got


@pytest.mark.parametrize("sections, exact", [(("clients",), False), (("clients", "service_packages"), True),
                                             (("clients", "receipts"), True), (("clients", "finance"), True)])
def test_exact_tariff_reason_needs_the_right_section(web, db, gw, monkeypatch, sections, exact):
    monkeypatch.setattr(client_progress, "NEEDS", {**client_progress.NEEDS, "published": ()})
    monkeypatch.setattr(client_progress, "datetime", type("D", (), {"now": staticmethod(lambda tz: T0)}))
    client, _, _ = project(db, paid=False)
    imp(db, client.id)
    staff = staff_user(gw, db, sections=sections)
    r = staff.get("/api/admin/clients/%s/overview" % client.id)
    step = r.json()["progress"]["steps"][-1]
    assert step["code"] == "tariff_hold" and ("не оплачен" in r.text) is exact
    assert step["text"] == (client_overview.HOLDS["payment_required"] if exact else client_progress.TARIFF_HOLD)


@pytest.mark.parametrize("why", ["client_approves", "address", "manual", "trial", "future", "ymyl"])
def test_progress_does_not_blame_the_tariff_for_other_stops(db, monkeypatch, why):
    monkeypatch.setattr(client_progress, "NEEDS", {**client_progress.NEEDS, "published": ()})
    client, pkg, site = project(db, paid=False)
    aid = imp(db, client.id).article_id
    if why == "client_approves":
        sa.remember(db, client.id)
        db.get(sa.ServiceActivation, client.id).enabled = False
    elif why == "address":
        sa.on_site_changed(db, client.id, None, "client")
    elif why == "manual":
        site.engine, site.blog_place, site.blog_url = "other", "path", site.url + "/blog"
    elif why == "trial":
        pkg.kind, pkg.ends_on = "trial", END
    elif why == "future":
        pkg.started_on = DAY + timedelta(days=1)
    elif why == "ymyl":  # медицину смотрит специалист клиента, оплата этого не меняет
        medical(db, aid)
    db.commit()
    monkeypatch.setattr(client_progress, "datetime", type("D", (), {"now": staticmethod(lambda tz: T0)}))
    built = client_progress.build(db, client)
    assert built["tariff_hold"] is None and built["steps"][-1]["code"] == "waiting_client_approval"
