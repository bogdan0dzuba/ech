"""Сквозной путь клиента, которого ведет сотрудник (Issue 1206): сайт, ссылка на доступы, телефон клиента, стратегия,
передача коллеге, оплаченный тариф, вход для авторов, статья на сайте. Настоящие маршруты и база; Яндекс, Google и
WordPress поддельные, сеть не вызывается. Отдельные правила проверяют тесты своих модулей, здесь только стыки."""
from datetime import UTC, date, datetime
from uuid import UUID

import pytest
from helpers import ORIGIN
from sqlalchemy import select, text
from test_access_link import OK, browser, give, goo, issue, status, ya  # noqa: F401
from test_admin_ai_keys import staff_user
from test_content_input import item_of, manifest_of, run
from test_publisher import FakeClock, pub, seal_baseline
from test_publishing_import import MERGE, write
from test_publishing_live import connect, publisher, source_for, wp_fake
from test_site_plan import good_site, plan_of
from test_strategy_api import admin_import, sign_boss, t, topics_body

from echo_api import client_progress, projects
from echo_api import service_package as sp
from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.finance.models import ClientPayment
from echo_api.models import AppUser, Article, Client, ServicePlan, Site, SitePlan, now
from echo_api.publishing.importer import import_tree

HOST = "shop.ru"  # адрес готового обхода из test_site_plan
H = {"Origin": ORIGIN}
DAY = date(2026, 12, 19)


def new_project(staff, db, host, study=True):
    """Сотрудник добавляет сайт клиента. Обход сайта подменен готовым результатом: сети в тестах нет."""
    r = staff.post("/api/projects", json={"name": "Клиент " + host, "site_url": host}, headers=H)
    assert r.status_code == 201, r.text
    cid = UUID(r.json()["id"])
    if study:
        row = db.scalar(select(Site).where(Site.client_id == cid))
        db.add(SitePlan(client_id=cid, host=host, site_url=row.url, started_at=now(), finished_at=now(), running=False,
                        result=plan_of(good_site())[0]))
        db.commit()
    return cid, {**H, projects.HEADER: str(cid)}


def resources(ya, goo, host):  # noqa: F811
    """В аккаунтах клиента есть ресурсы его сайта и чужого."""
    ya.counters[0]["site"], ya.hosts[0]["host_id"], ya.hosts[0]["url"] = host, f"https:{host}:443", "https://" + host
    goo.sites[0]["site_url"], goo.props[0]["streams"] = "sc-domain:" + host, [{"uri": "https://" + host}]


def steps(db, cid):
    db.expire_all()
    return {s["key"]: s["state"] for s in client_progress.build(db, db.get(Client, cid))["steps"]}


@pytest.fixture
def team(web, gw, db, monkeypatch):
    """Суперадмин и два сотрудника с разделами, которые выдает владелец. Свои доступы к аналитике они не давали."""
    boss = sign_boss(gw, monkeypatch)
    gw.scope = "login:info"
    sections = ("clients", "service_packages")
    olga = staff_user(gw, db, sections=sections)
    anna = staff_user(gw, db, "4005", "anna", sections=sections)
    gw.scope, gw.info = None, y.YandexUser("9001", "client", "Клиент")
    return boss, olga, anna


def test_from_domain_to_published_article(team, ya, goo, db, monkeypatch, tmp_path):  # noqa: F811
    boss, olga, anna = team
    monkeypatch.setattr(sp, "today", lambda: DAY)
    resources(ya, goo, HOST)

    # 1. сайт и одна ссылка; клиент подтверждает Яндекс и Google с телефона, без кабинета
    cid, project = new_project(olga, db, HOST)
    assert steps(db, cid)["yandex"] == "blocked"
    phone, token = browser(), issue(olga, project, HOST)
    assert give(phone, token) == OK and give(phone, token, "google") == OK
    assert (status(olga, project)["yandex"], status(olga, project)["google"]) == ("connected", "connected")
    site = db.scalar(select(Site).where(Site.client_id == cid))
    assert (site.metrika_counter_id, site.webmaster_host_id) == (11, "https:shop.ru:443")
    assert (site.gsc_site_url, site.ga4_property_id) == ("sc-domain:shop.ru", "111")
    assert steps(db, cid)["yandex"] == "blocked"  # права на сайт еще не читали (Issue #1447)
    site.wm_state, site.wm_checked_at = "VERIFIED", now()  # на сервере это пишут настройка сайта и первый сбор
    db.commit()
    assert steps(db, cid)["yandex"] == "done"

    # 2. сведения о компании, темы и план месяца
    about = {"company": "Мебель Плюс", "services": "Диваны и кровати", "goal": "заявки", "regions": "Москва"}
    r = olga.put("/api/brief", json={"data": about}, headers=project)
    assert r.status_code == 200, r.text
    admin = "/api/admin/clients/%s" % cid
    sha = boss.get(admin + "/brief-public").json()["full_sha"]
    r = boss.post(admin + "/brief-public/approve", json={"sha": sha}, headers=H)
    assert r.status_code == 200, r.text
    topics = topics_body(db, cid, t("кухонный уголок"), t("шкаф купе на заказ", asset="калькулятор"))
    assert admin_import(boss, cid, topics).status_code == 201

    # 3. клиента передают коллеге: подключенное и подготовленное остается, прежний сотрудник доступ теряет
    ids = dict(db.execute(select(AppUser.yandex_login, AppUser.id)).all())
    r = boss.post(admin + "/handoff", headers=H, json={
        "expected_url": site.url, "from_user_id": str(ids["olga"]), "to_user_id": str(ids["anna"])})
    assert r.status_code == 200, r.text
    assert olga.get("/api/access-link", headers=project).status_code == 403  # остался кабинет на чтение
    assert (status(anna, project)["yandex"], status(anna, project)["google"]) == ("connected", "connected")

    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")  # дальше без оплаты ничего не выходит

    # 4. новый сотрудник назначает оплаченный тариф и ежедневный выпуск, затем согласует план
    plan = ServicePlan(title="Ежедневный", articles_per_month=30, term_months=1, price_minor=100000)
    db.add(plan)
    db.commit()
    body = {"expected_package_id": None, "plan_id": str(plan.id), "started_on": DAY.isoformat(),
            "auto_publish": {"site_id": str(site.id), "site_url": site.url}}
    assert anna.put(admin + "/service-package", json=body, headers=H).json()["error"] == "payment_required"
    db.add(ClientPayment(client_id=cid, amount_minor=100000, paid_on=DAY, period_from=DAY, period_to=date(2027, 1, 18)))
    db.commit()
    r = anna.put(admin + "/service-package", json=body, headers=H)
    assert r.status_code == 200, r.text
    strategy = anna.post("/api/strategy", headers=project).json()["strategy"]
    r = anna.post("/api/strategy/approve", json={"version": 1, "plan_sha": strategy["plan_sha"]}, headers=project)
    assert r.status_code == 200, r.text

    # 5. план сам попадает авторам, готовая статья сама выходит на сайте клиента
    slug = db.scalar(select(Client.slug).where(Client.id == cid))
    item = item_of(run(db), slug)
    assert set(item["files"]) == {"brief-public.md", "site-pages.tsv", "plan.tsv"}
    assert item_of(run(db, manifest_of(item)), slug) is None  # авторы получили: повторно не выдается
    seal_baseline(db, cid)
    r = anna.put("/api/site", json={"url": HOST, "engine": "wordpress", "metrika_counter_id": 11}, headers=project)
    assert r.status_code == 200, r.text
    connect(db, cid, site_url="https://" + HOST)
    brief_sha = db.scalar(text("SELECT sha FROM brief_export WHERE client_id = :c ORDER BY id DESC LIMIT 1"),
                          {"c": cid})[:12]
    path = write(tmp_path, date="2026-12-15", brief_sha=brief_sha)
    folder = path.parent.parent.rename(path.parent.parent.with_name(slug))
    result = import_tree(session_factory(), slug, folder / "2026-12" / path.name, merge_sha=MERGE,
                         now=datetime(2026, 12, 19, 9, tzinfo=UTC))
    assert [r.status for r in result] == ["created"], result
    fake, clock = wp_fake(), FakeClock(datetime(2026, 12, 19, 9, tzinfo=UTC))
    report = publisher(source_for(fake), clock).run_once()
    article = db.scalar(select(Article).where(Article.client_id == cid).execution_options(populate_existing=True))
    assert pub(db, article.id).status == "published" and len(fake.posts) == 1, report.counts
    assert article.approved_by is None  # выпуск разрешен тарифом, а не согласованием клиента
    got = steps(db, cid)
    # числа собирает сборщик, в тесте его нет; единственная тема набора написана: для следующего плана нужен новый набор
    assert [k for k, v in got.items() if v != "done"] == ["data", "strategy"], got


def test_several_clients_of_one_person_at_once(team, ya, db, gw):  # noqa: F811
    """Ссылки двух клиентов открыты одновременно: доступ и ресурсы каждого остаются в его проекте."""
    _, olga, anna = team
    hosts = {"example.org": 11, "other.org": 12}
    mine = {host: new_project(olga, db, host, study=False) for host in hosts}
    links = {host: (browser(), issue(olga, project, host)) for host, (_, project) in mine.items()}
    for n, (host, (phone, token)) in enumerate(links.items()):
        gw.info = y.YandexUser(str(700 + n), "client%d" % n, "Клиент")
        assert give(phone, token) == OK
    for host, (cid, project) in mine.items():
        row = db.scalar(select(Site).where(Site.client_id == cid).execution_options(populate_existing=True))
        assert row.metrika_counter_id == hosts[host] and host in row.webmaster_host_id
        assert status(olga, project)["yandex"] == "connected"
        assert anna.get("/api/access-link", headers=project).status_code == 403  # чужой кабинет только на чтение
