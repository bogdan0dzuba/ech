"""Входящие ссылки сайта в админке и запуск плана со статьями (Issue #971, решение 1003): маршруты, изоляция клиентов."""
import uuid
from datetime import UTC, datetime

from helpers import ORIGIN
from notify_support import make_article, make_published
from sqlalchemy import select
from test_admin_clients_overview import boss
from test_client_stage import make
from test_site_links import ARTICLES, H, build, sample
from test_site_plan_api import FakeTools, expire, run, save_site, tools  # noqa: F401 - фикстура tools

from echo_api import site_plan_service as svc
from echo_api.models import Article, Client, Publication, Site, SitePlan
from tests.fixtures import badseo_site as bad

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
HDR = {"Origin": ORIGIN}


def put_plan(db, cid, plan, site_url=H, current=H):
    """План клиента и его сайт. current: текущий адрес сайта (None: сайта нет); site_url: адрес, по которому собран план."""
    site = db.scalar(select(Site).where(Site.client_id == cid))
    if site is None and current is not None:
        db.add(Site(client_id=cid, url=current, engine="other"))
    elif site is not None and current is not None:
        site.url = current
    elif site is not None:
        db.delete(site)
    db.add(SitePlan(client_id=cid, host="bad.example", site_url=site_url, started_at=NOW, finished_at=NOW, running=False, result=plan))
    db.commit()


def client_row(db, cid):
    return db.get(Client, cid)


# ---- вышедшие статьи клиента -----------------------------------------------------------------------

def test_published_articles_are_only_own_site_published_not_withdrawn(db):
    mine, other = make(db, "Мой"), make(db, "Чужой")
    make_published(db, client_row(db, mine), "Своя вышла", NOW, url="https://my.example/a")
    make_published(db, client_row(db, other), "Чужая вышла", NOW, url="https://other.example/b")
    make_published(db, client_row(db, mine), "В телеграм", NOW, url="https://t.me/x", channel="tg")
    make_published(db, client_row(db, mine), "Снята", NOW, url="https://my.example/c")
    snapped = db.get(Article, db.scalar(select(Publication.article_id).where(Publication.url == "https://my.example/c")))
    snapped.withdrawn_at = NOW
    make_article(db, client_row(db, mine), "Черновик без публикации")
    make_published(db, client_row(db, mine), "Ждет выхода", NOW, url="https://my.example/d")
    make_published(db, client_row(db, mine), "Не вышла", NOW, url="https://my.example/e")
    make_published(db, client_row(db, mine), "Без адреса", NOW, url="https://my.example/f")
    for url, status in (("https://my.example/d", "pending"), ("https://my.example/e", "failed")):
        db.execute(Publication.__table__.update().where(Publication.url == url).values(status=status))
    db.execute(Publication.__table__.update().where(Publication.url == "https://my.example/f").values(url=None))
    db.commit()
    got = svc.published_articles(db, mine)
    assert [a["title"] for a in got] == ["Своя вышла"] and got[0]["url"] == "https://my.example/a"
    assert [a["title"] for a in svc.published_articles(db, other)] == ["Чужая вышла"]


def test_plan_run_reads_the_clients_own_articles_and_hides_links_from_the_client(web, db, gw, tools):  # noqa: F811
    from helpers import sign_in
    from test_site_plan import good_site

    sign_in(web)
    save_site(web)
    from echo_api.models import Membership

    cid = db.scalar(select(Membership.client_id))
    make_published(db, client_row(db, cid), "Статья без ссылок", NOW, url="https://shop.ru/blog/lonely")
    other = make(db, "Другой")
    make_published(db, client_row(db, other), "Чужая статья", NOW, url="https://shop.ru/blog/alien")
    pages = good_site().pages
    pages["https://shop.ru/blog/lonely"] = (200, "<html lang=ru><head><title>Статья без ссылок</title></head><body><h1>Статья</h1><a href='/'>на главную</a><p>%s</p></body></html>" % ("слово " * 120))
    pages["https://shop.ru/sitemap.xml"] = (200, "<urlset><url><loc>https://shop.ru/</loc></url><url><loc>https://shop.ru/a</loc></url><url><loc>https://shop.ru/b</loc></url><url><loc>https://shop.ru/blog/lonely</loc></url></urlset>", "application/xml")
    tools.site.pages = pages
    assert run(web).status_code == 202
    body = web.get("/api/site/plan").json()["plan"]
    assert "links" not in body and "baseline" not in body
    item = next(i for i in body["items"] if i["id"] == "article_no_inbound")
    assert item["where"] == ["/blog/lonely (Статья без ссылок)"] and item["count"] == 1
    assert "alien" not in str(body)                      # статья другого клиента в план не попала
    stored = db.scalar(select(SitePlan.result).where(SitePlan.client_id == cid))
    assert stored["links"]["status"] == "ok" and [a["title"] for a in stored["links"]["articles"]] == ["Статья без ссылок"]


def test_articles_read_failure_gives_no_data_not_a_failed_plan(web, db, gw, tools, monkeypatch):  # noqa: F811
    from helpers import sign_in

    sign_in(web)
    save_site(web)
    monkeypatch.setattr(svc, "published_articles", lambda db, cid: (_ for _ in ()).throw(RuntimeError("сбой")))
    assert run(web).status_code == 202
    body = web.get("/api/site/plan").json()["plan"]
    assert body["status"] == "ok"
    cov = {c["id"]: c for c in body["coverage"]}["article_no_inbound"]
    assert cov["status"] == "no_data" and "не получен" in cov["reason"]


# ---- админка -----------------------------------------------------------------------------------------

def test_admin_sees_links_and_suggestions_of_the_requested_client_only(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    a, c = make(db, "Клиент А"), make(db, "Клиент Б")
    make_published(db, client_row(db, a), "Как выбрать диван", NOW, url=H + "/blog/vybor-divana")
    plan, _ = build(articles=ARTICLES)
    put_plan(db, a, plan)
    other_plan, _ = build(sample({H + "/divany": (200, bad.page("Кровати Б", h1="Кровати", links=["/"]), [])}), articles=[])
    put_plan(db, c, other_plan)
    r = b.get("/api/admin/clients/%s/site-links" % a)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["status"] == "ok", body
    assert body["site_url"] == H and body["partial"] is False
    assert {x["id"]: x["state"] for x in body["articles"]} == {"a1": "ok", "a2": "no_inbound"}
    assert any(p["url"] == H + "/divany" and p["inbound"] == 1 for p in body["pages"])
    # подбор по теме
    s = b.get("/api/admin/clients/%s/site-links/suggest" % a, params={"topic": "диваны для гостиной"}).json()
    assert s["status"] == "ok" and s["topic"] == "диваны для гостиной" and H + "/divany" in [p["url"] for p in s["pages"]]
    # у клиента Б своя страница /divany про кровати: подбор считается по его плану
    s2 = b.get("/api/admin/clients/%s/site-links/suggest" % c, params={"topic": "кровати"}).json()
    assert s2["pages"][0]["title"] == "Кровати Б"
    assert not [p for p in b.get("/api/admin/clients/%s/site-links/suggest" % c, params={"topic": "диваны"}).json()["pages"]
                if p["title"] == "Диваны в Москве с доставкой"]


def test_suggest_by_article_uses_its_title_and_skips_pages_that_already_link(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid = make(db, "Клиент")
    pub = make_published(db, client_row(db, cid), "Как выбрать диван", NOW, url=H + "/blog/vybor-divana")
    article_id = db.scalar(select(Publication.article_id).where(Publication.url == H + "/blog/vybor-divana"))
    pages = dict(sample().pages)
    pages[H + "/divany"] = (200, bad.page("Диваны в Москве с доставкой", h1="Купить диван", links=["/", "/blog/vybor-divana"]), [])
    pages[H + "/divany-kupit"] = (200, bad.page("Диваны купить недорого", h1="Каталог диванов", links=["/"]), [])
    pages[bad.HOME] = (200, bad.page("Мебельный магазин", h1="Главная", links=["/divany", "/divany-kupit", "/blog", "/kontakty"],
                                     head="<link rel=canonical href='%s'>" % bad.HOME), [])
    plan, _ = build(bad.BadSite(pages), articles=[{"id": str(article_id), "title": "Как выбрать диван", "url": H + "/blog/vybor-divana"}])
    put_plan(db, cid, plan)
    s = b.get("/api/admin/clients/%s/site-links/suggest" % cid, params={"article_id": str(article_id)}).json()
    got = [p["url"].replace(H, "") for p in s["pages"]]
    assert s["topic"] == "Как выбрать диван" and "/blog/vybor-divana" not in got  # сама статья не предлагается
    assert "/divany-kupit" in got and pub is not None
    assert "/divany" not in got  # эта страница по словам подходит, но уже ссылается на статью


def test_admin_route_errors_and_isolation(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    a, c = make(db, "А"), make(db, "Б")
    other_article = make_published(db, client_row(db, c), "Чужая статья", NOW, url="https://x.example/z")
    other_article_id = db.scalar(select(Publication.article_id).where(Publication.client_id == c))
    assert other_article is not None
    base = "/api/admin/clients/%s/site-links" % a
    assert b.get("/api/admin/clients/%s/site-links" % uuid.uuid4()).status_code == 404
    assert b.get("/api/admin/clients/not-a-uuid/site-links").status_code == 404
    assert b.get(base).json() == {"status": "no_data", "reason": "план оптимизации сайта еще не собран", "checked_at": None,
                                  "pages": [], "articles": []}
    assert b.get(base + "/suggest", params={"topic": "диван"}).json()["status"] == "no_data"
    assert b.get(base + "/suggest").status_code == 422
    assert b.get(base + "/suggest", params={"topic": "x", "article_id": str(other_article_id)}).status_code == 422
    # статья другого клиента по номеру не открывается
    assert b.get(base + "/suggest", params={"article_id": str(other_article_id)}).status_code == 404
    assert b.get(base + "/suggest", params={"article_id": "not-a-uuid"}).status_code == 404
    assert b.get(base + "/suggest", params={"article_id": str(uuid.uuid4())}).status_code == 404
    assert b.get(base + "/suggest", params={"topic": "я" * 201}).status_code == 422


def test_old_plan_without_links_block_and_partial_plan_say_no_data(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    old, part = make(db, "Старый план"), make(db, "Неполный")
    plan, _ = build()
    legacy = {k: v for k, v in plan.items() if k != "links"}
    put_plan(db, old, legacy)
    r = b.get("/api/admin/clients/%s/site-links" % old).json()
    assert r["status"] == "no_data" and "запустите проверку заново" in r["reason"]
    partial_plan, _ = build(max_pages=3)
    put_plan(db, part, partial_plan)
    r = b.get("/api/admin/clients/%s/site-links" % part).json()
    assert r["status"] == "no_data" and r["partial"] is True and r["pages"] == []
    s = b.get("/api/admin/clients/%s/site-links/suggest" % part, params={"topic": "диван"}).json()
    assert s["status"] == "no_data" and "неполный" in s["reason"]


def test_after_the_site_address_changed_the_old_plan_is_not_offered_as_current(web, db, gw, monkeypatch):
    """Решение 987: итог прежнего адреса, пока новый не проверен, планом нового сайта не считается ни в одном маршруте."""
    b = boss(web, monkeypatch)
    cid = make(db, "Сменил адрес")
    plan, _ = build(articles=ARTICLES)
    put_plan(db, cid, plan)
    assert b.get("/api/admin/clients/%s/site-links" % cid).json()["status"] == "ok"
    assert b.get("/api/admin/clients/%s/site-links/suggest" % cid, params={"topic": "диваны для гостиной"}).json()["status"] == "ok"
    db.execute(Site.__table__.update().where(Site.client_id == cid).values(url="https://new.example"))
    db.commit()
    r = b.get("/api/admin/clients/%s/site-links" % cid).json()
    assert r["status"] == "no_data" and "адрес сайта сменился" in r["reason"] and r["pages"] == [] and r["articles"] == []
    s = b.get("/api/admin/clients/%s/site-links/suggest" % cid, params={"topic": "диваны для гостиной"}).json()
    assert s["status"] == "no_data" and "адрес сайта сменился" in s["reason"] and s["pages"] == []
    assert "bad.example" not in str(s) and "bad.example" not in str(r)
    # по статье тоже: статья клиента проверяется, страницы прежнего сайта не предлагаются
    make_published(db, client_row(db, cid), "Как выбрать диван", NOW, url=H + "/blog/vybor-divana")
    article_id = db.scalar(select(Publication.article_id).where(Publication.client_id == cid))
    s = b.get("/api/admin/clients/%s/site-links/suggest" % cid, params={"article_id": str(article_id)}).json()
    assert s["status"] == "no_data" and s["pages"] == []


def test_interrupted_marker_and_missing_site_are_no_data(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid, nosite = make(db, "Метка обрывов"), make(db, "Без сайта")
    plan, _ = build()
    put_plan(db, cid, {**plan, "interrupted": 1})
    put_plan(db, nosite, plan, current=None)
    for client in (cid, nosite):
        r = b.get("/api/admin/clients/%s/site-links" % client).json()
        assert r["status"] == "no_data" and r["pages"] == []
        assert b.get("/api/admin/clients/%s/site-links/suggest" % client, params={"topic": "диван"}).json()["status"] == "no_data"


def test_each_address_condition_alone_hides_the_plan(web, db, gw, monkeypatch):
    """Решение 987: чужой адрес в строке плана и чужой адрес внутри результата прячут план по отдельности."""
    b = boss(web, monkeypatch)
    row_changed, result_changed = make(db, "Адрес строки"), make(db, "Адрес в результате")
    plan, _ = build(articles=ARTICLES)
    put_plan(db, row_changed, plan, site_url="https://old.example")             # строка относится к другому адресу
    put_plan(db, result_changed, {**plan, "site_url": "https://old.example"})   # строка своя, а итог внутри чужой
    for client in (row_changed, result_changed):
        r = b.get("/api/admin/clients/%s/site-links" % client).json()
        assert r["status"] == "no_data" and "адрес сайта сменился" in r["reason"], client
        assert b.get("/api/admin/clients/%s/site-links/suggest" % client, params={"topic": "диваны"}).json()["status"] == "no_data"


def test_plan_without_ok_status_is_no_data(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid = make(db, "План без данных")
    plan, _ = build(articles=ARTICLES)
    put_plan(db, cid, {**plan, "status": "no_data"})
    assert b.get("/api/admin/clients/%s/site-links" % cid).json()["status"] == "no_data"
