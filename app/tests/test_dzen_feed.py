"""Лента полных статей для Дзена (dzen_feed.py, Issue #1928): где лежит и готова ли к заявке."""
import re
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import pytest
from helpers import sign_in
from sqlalchemy import select, update

from echo_api import dzen_feed as f
from echo_api import dzen_routes, site_probe
from echo_api.main import app
from echo_api.models import Client, ClientBlog, Membership, Site, WpCredential, now

URL = "/api/connections/dzen/feed"
HOST = "blog.kuhni.ru"
NOW = datetime(2026, 12, 29, 12, tzinfo=UTC)


def item(n, days=1, host=HOST, mark="noindex",
         image='<enclosure url="https://x/1.png" type="image/png"/>', text="Текст", at=NOW):
    day = format_datetime(at - timedelta(days=days))
    return (f"<item><link>https://{host}/s-{n}/</link><pubDate>{day}</pubDate>{image}<category>{mark}</category>"
            f"<content:encoded><![CDATA[{text}]]></content:encoded></item>")


def feed(*items):
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0" '
            'xmlns:content="http://purl.org/rss/1.0/modules/content/">'
            f"<channel><title>Блог</title>{''.join(items)}</channel></rss>")


def test_counts_articles_and_month():
    got = f.read(feed(*[item(n, days=1 if n < 3 else 40) for n in range(10)], item(0)), HOST, NOW)
    assert got == {"state": "ok", "items": 10, "recent": 3, "bad": 0} and f.ready(got)
    assert not f.ready({**got, "recent": 2}) and not f.ready({**got, "items": 9}) and not f.ready({**got, "bad": 1})
    assert not f.ready({**got, "state": "no_data"})


@pytest.mark.parametrize("spoiled", [
    item(1, host="evil.example"), item(1, host="kuhni.ru"), item(1, image=""), item(1, text=" "),
    item(1, mark="format-article")])
def test_article_that_dzen_may_refuse_is_counted(spoiled):
    assert f.read(feed(item(0), spoiled), HOST, NOW)["bad"] == 1


def test_www_is_the_same_site_and_bad_or_future_date_is_not_recent():
    rows = [item(1, host="www.kuhni.ru"), item(2, host="kuhni.ru", days=-2),
            "<item><link>https://kuhni.ru/3</link><pubDate>вчера</pubDate></item>"]
    got = f.read(feed(*rows), "kuhni.ru", NOW)
    assert (got["items"], got["recent"], got["bad"]) == (3, 1, 1)


@pytest.mark.parametrize("text", [
    "", "просто текст", "<html><body>нет</body></html>", feed(item(1))[:-20], "<feed/>",
    '<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa">]><rss><channel/></rss>',
    "<!DOCTYPE rss><rss><channel/></rss>",
])
def test_not_a_feed(text):
    assert f.read(text, HOST, NOW) == {"state": "broken", "items": 0, "recent": 0, "bad": 0}


@pytest.mark.parametrize("day", ["Tue, 29 Dec 2026 00:00:00 +99999999999999999999",
                                 "Tue, 29 Dec 99999999999999999999 00:00:00 +0000",
                                 "Mon, 01 Jan 0001 00:00:00 +2359"])
def test_impossible_date_is_not_recent(day):
    text = feed(re.sub("<pubDate>.*?</pubDate>", f"<pubDate>{day}</pubDate>", item(1)))
    assert f.read(text, HOST, NOW) == {"state": "ok", "items": 1, "recent": 0, "bad": 0}


def test_empty_item_and_date_without_zone_do_not_break_the_check():
    zoneless = item(1).replace("+0000", "-0000")
    text = feed(zoneless, "<item><title>без полей</title></item>", item(2, text="в тексте есть &lt;html"))
    assert f.read(text, HOST, NOW) == {"state": "ok", "items": 3, "recent": 2, "bad": 1}


class Fake:
    def __init__(self, status=200, text="", truncated=False, error=None):
        self.r = site_probe.Response("u", status, [], text.encode(), truncated, [], 1)
        self.error, self.asked = error, []

    def get(self, url, limit, follow=True):
        self.asked.append(url)
        if self.error:
            raise self.error
        return self.r


@pytest.mark.parametrize(("fake", "state"), [
    (Fake(404), "not_found"), (Fake(410), "not_found"), (Fake(500), "no_data"),
    (Fake(text=feed(), truncated=True), "no_data"),
    (Fake(error=site_probe.ProbeError("timeout", "x")), "no_data"), (Fake(text="<!doctype html><HTML>"), "not_found"),
    (Fake(text="{}"), "broken"), (Fake(text=feed()), "ok"),
])
def test_what_the_site_answered(fake, state):
    assert f.check(f"https://{HOST}/dzen.xml", fake)["state"] == state and fake.asked == [f"https://{HOST}/dzen.xml"]


@pytest.mark.parametrize(("url", "state"), [
    (None, "no_site"), ("https://xn--h1alffa9f.xn--p1ai/dzen.xml", "cyrillic"),
    ("https://кухни.рф/dzen.xml", "cyrillic")])
def test_site_is_not_asked_when_dzen_would_refuse(url, state):
    fake = Fake()
    assert f.check(url, fake)["state"] == state and fake.asked == []


@pytest.fixture
def client_id(web, db):
    sign_in(web)
    cid = db.scalar(select(Membership.client_id))
    yield cid
    app.dependency_overrides.pop(dzen_routes.get_reader, None)


def reads(answer):
    asked = []
    app.dependency_overrides[dzen_routes.get_reader] = lambda: lambda url: asked.append(url) or answer
    return asked


def site(db, cid, url="https://www.kuhni.ru/shop"):
    row = db.scalar(select(Site).where(Site.client_id == cid))
    if row is None:
        db.add(Site(client_id=cid, url=url))
    else:
        row.url = url
    db.commit()


def test_route_reads_the_site_and_then_the_blog(web, db, client_id):
    full = {"state": "ok", "items": 10, "recent": 3, "bad": 0}
    asked = reads(full)
    site(db, client_id)
    r = web.get(URL)
    assert (r.status_code, r.headers["cache-control"]) == (200, "no-store")
    assert r.json() == {"feed": "https://www.kuhni.ru/dzen.xml", "managed": False, "plugin": False, "ready": True,
                        **full, "need": {"items": 10, "recent": 3, "subscribers": 10}}
    db.add(ClientBlog(client_id=client_id, host=HOST, verify_token="a" * 32, verified_at=now(), enabled=True,
                      description=""))
    db.commit()
    assert web.get(URL).json()["managed"] is True
    assert asked == ["https://www.kuhni.ru/dzen.xml", f"https://{HOST}/dzen.xml"]


def test_wordpress_plugin_has_a_spare_address(web, db, client_id):
    """Сервер сайта не отдал /dzen.xml в WordPress: лента плагина открывается по второму адресу."""
    site(db, client_id)
    db.execute(update(Site).where(Site.client_id == client_id).values(engine="wordpress"))
    db.commit()
    full = {"state": "ok", "items": 10, "recent": 3, "bad": 0}
    main, spare = "https://www.kuhni.ru/dzen.xml", "https://www.kuhni.ru/?echo_dzen=1"
    answers = {main: {**full, "state": "not_found"}, spare: full}
    app.dependency_overrides[dzen_routes.get_reader] = lambda: answers.__getitem__
    r = web.get(URL).json()
    assert (r["feed"], r["plugin"], r["managed"], r["ready"]) == (spare, True, False, True)
    answers[main] = {**full, "state": "broken"}
    assert web.get(URL).json()["feed"] == spare
    answers[main] = {**full, "state": "no_data"}  # сайт молчит: второй раз его не ждем
    assert (web.get(URL).json()["feed"], web.get(URL).json()["state"]) == (main, "no_data")
    answers[main], answers[spare] = {**full, "state": "not_found"}, {**full, "state": "not_found", "items": 0}
    r = web.get(URL).json()
    assert (r["feed"], r["state"], r["ready"]) == (main, "not_found", False)


@pytest.mark.parametrize(("where", "feed_url"), [
    ("https://www.kuhni.ru/blog", "https://www.kuhni.ru/blog/dzen.xml"), ("https://staryi.example/blog", "https://www.kuhni.ru/dzen.xml")])
def test_wordpress_in_a_folder(web, db, client_id, where, feed_url):
    """Лента лежит там, где стоит WordPress; доступ к прежнему сайту адрес не меняет."""
    site(db, client_id)
    db.execute(update(Site).where(Site.client_id == client_id).values(engine="wordpress"))
    db.add(WpCredential(client_id=client_id, status="active", site_url=where, username="echo-ai",
                        app_password_enc=b"x"))
    db.commit()
    asked = reads({"state": "ok", "items": 1, "recent": 1, "bad": 0})
    assert web.get(URL).json()["feed"] == feed_url and asked == [feed_url]


def test_route_waits_for_a_blog_that_is_not_connected(web, db, client_id):
    """Лента будет в блоге: на его адрес еще не ходим и ставить ленту на основной сайт не просим."""
    asked = reads({})
    site(db, client_id)
    db.add(ClientBlog(client_id=client_id, host=HOST, verify_token="a" * 32, enabled=True, description=""))
    db.commit()
    r = web.get(URL).json()
    assert (r["feed"], r["managed"], r["state"], r["ready"]) == (f"https://{HOST}/dzen.xml", True, "blog_wait", False)
    assert asked == []


def test_route_reads_only_the_site_of_this_project(web, db, client_id):
    asked = reads({"state": "no_data", "items": 0, "recent": 0, "bad": 0})
    other = Client(name="Чужой", slug="other-feed")
    db.add(other)
    db.flush()
    db.add(Site(client_id=other.id, url="https://chuzhoy.example"))
    db.add(ClientBlog(client_id=other.id, host="blog.chuzhoy.example", verify_token="b" * 32, verified_at=now(),
                      enabled=True, description=""))
    db.execute(Site.__table__.delete().where(Site.client_id == client_id))
    db.commit()
    assert web.get(URL).json()["feed"] is None
    site(db, client_id)
    assert web.get(URL).json()["feed"] == "https://www.kuhni.ru/dzen.xml"
    assert asked == [None, "https://www.kuhni.ru/dzen.xml"]


def test_switched_off_blog_and_plain_http_site(web, db, client_id):
    asked = reads({"state": "not_found", "items": 0, "recent": 0, "bad": 0})
    site(db, client_id)
    db.add(ClientBlog(client_id=client_id, host=HOST, verify_token="a" * 32, verified_at=now(), enabled=False,
                      description=""))
    db.commit()
    assert web.get(URL).json()["managed"] is False
    site(db, client_id, "http://kuhni.ru")
    assert web.get(URL).json()["feed"] is None
    assert asked == ["https://www.kuhni.ru/dzen.xml", None]


def test_reading_goes_only_to_the_same_site(monkeypatch):
    """Переход с сайта клиента на чужой домен не читаем, размер ответа ограничен."""
    seen = {}

    class Probe(Fake):
        def __init__(self, allowed_hosts):
            super().__init__(text=feed())
            seen["hosts"] = allowed_hosts

        def get(self, url, limit, follow=True):
            seen["limit"] = limit
            return super().get(url, limit)

    monkeypatch.setattr(site_probe, "Fetcher", Probe)
    assert f.check(f"https://{HOST}/dzen.xml")["state"] == "ok"
    assert seen == {"hosts": frozenset((HOST, "www." + HOST)), "limit": f.LIMIT}


def test_route_without_site_and_when_busy(web, db, client_id):
    db.execute(Site.__table__.delete())
    db.commit()
    r = web.get(URL).json()
    assert (r["feed"], r["state"], r["ready"]) == (None, "no_site", False)
    for _ in range(4):
        assert dzen_routes._slots.acquire(blocking=False)
    try:
        r = web.get(URL)
        assert (r.status_code, r.json(), r.headers["retry-after"]) == (503, {"error": "busy"}, "10")
    finally:
        for _ in range(4):
            dzen_routes._slots.release()


def test_route_needs_login(web):
    assert web.get(URL).status_code == 401
