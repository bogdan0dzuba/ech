"""Вышедшие статьи клиента в плане оптимизации сайта (Issue #971, решение 1003): отбор, изоляция, сбой чтения."""
from datetime import UTC, datetime

from notify_support import make_article, make_published
from sqlalchemy import select
from test_client_stage import make
from test_site_plan_api import run, save_site, tools  # noqa: F401 - фикстура tools

from echo_api import site_plan_service as svc
from echo_api.models import Article, Client, Publication, SitePlan

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


def client_row(db, cid):
    return db.get(Client, cid)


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
