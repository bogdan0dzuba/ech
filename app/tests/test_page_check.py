"""Своя суточная проверка страниц карты сайта (echo_api.page_check, Issue #1768). Сайт клиента подменен."""
import copy
import threading
from collections import Counter
from datetime import timedelta

import pytest
from sqlalchemy import select, text, update
from test_google_metrics import genv, ggw  # noqa: F401  (фикстуры)
from test_page_watch import cid  # noqa: F401
from test_search_problems import Box, clone, google_reason, known, opened, own, scan  # noqa: F401
from test_webmaster_collect import urlset

from echo_api import alerts, site_probe
from echo_api import audit_crawl as ac
from echo_api import page_check as pc
from echo_api import search_problems as sp
from echo_api import token_health as th
from echo_api.collect_budget import Budget, ClientTimeout
from echo_api.database import session_factory
from echo_api.models import Article, Client, PageCheck, Publication, SearchProblem, Site, now

HOST = "example.ru"
SITE = "https://" + HOST
HTML = "<html><head><title>Страница</title>%s</head><body><h1>Страница</h1></body></html>"
NOINDEX = HTML % '<meta name="robots" content="noindex, follow">'
OPEN = "User-agent: *\nDisallow:\n"


def reply(body="", status=200, url="", chain=(), **headers):
    pairs = [("content-type", "text/html")] if "content_type" not in headers else []
    return site_probe.Response(url, status, pairs + [(k.replace("_", "-"), v) for k, v in headers.items()],
                               body if isinstance(body, bytes) else body.encode(), False, list(chain), 5)


def fail(code="connection"):
    return site_probe.ProbeError(code, "сбой")


class Site_:
    """Сайт по словарю «путь: ответ». Чего нет в answers, но есть в карте: обычная страница."""

    def __init__(self, *paths, robots=OPEN, host=HOST, **answers):
        self.paths, self.robots, self.host = list(paths), robots, host
        self.answers = answers.pop("answers", {})
        self.asked, self.sitemap = [], None

    def pages(self):
        return [u for u in self.asked if not u.endswith((".txt", ".xml"))]

    def __call__(self, url, limit):
        self.asked.append(url)
        name, _, path = url.removeprefix("https://").partition("/")
        path = "/" + path
        if name != self.host:
            raise fail("dns")
        if path == "/robots.txt":
            got = self.robots if not isinstance(self.robots, str) else reply(self.robots, content_type="text/plain")
        elif path == "/sitemap.xml":
            got = self.sitemap or reply(urlset(*self.paths, host="https://" + self.host),
                                        content_type="application/xml")
        else:
            got = self.answers.get(path) or reply(HTML % "")
        if isinstance(got, Exception):
            raise got
        got = copy.copy(got)
        got.url = got.url or url
        return got


def go(site):
    """Один проход всех проектов, сутки спустя после прошлого."""
    with session_factory()() as db:
        db.execute(update(PageCheck).values(run_at=PageCheck.run_at - timedelta(days=1)))
        db.commit()
    return pc.run(session_factory(), fetch=site, sleep=lambda s: None)


def row(db, client_id):
    db.expire_all()
    return db.get(PageCheck, client_id)


def ours(db, client_id):
    return {code: pages for (engine, code), pages in opened(db, client_id).items() if engine == "site"}


@pytest.fixture
def quiet(own, db):  # noqa: F811
    """Свой проект без Google и Вебмастера: виден только итог нашей проверки."""
    return own


# ---------- одна страница ----------

@pytest.mark.parametrize("answer, code", [
    (reply(HTML % ""), "fine"),
    (reply(NOINDEX), "noindex"),
    (reply(HTML % '<meta name="googlebot" content="none">'), "noindex"),
    (reply(HTML % "", x_robots_tag="noindex"), "noindex"),
    (reply(HTML % '<meta name="robots" content="index, follow">'), "fine"),
    (reply(status=404), "not_found"), (reply(status=410), "not_found"),
    (reply(status=403), "unknown"), (reply(status=429), "unknown"),
    (reply(status=500), "down"), (reply(status=401), "down"),
    (fail("timeout"), "down"), (fail("tls"), "down"),
    (fail("bad_url"), "unknown"), (fail("blocked_address"), "unknown"),
    (fail("foreign_host"), "redirect"), (fail("too_many_redirects"), "redirect"),
    (reply(HTML % "", url=SITE + "/b/", chain=[(301, SITE + "/a/")]), "redirect"),
    (reply(HTML % "", url=SITE + "/a", chain=[(301, SITE + "/a/")]), "redirect"),
    # сайт поставил cookie и вернул на тот же адрес
    (reply(HTML % "", url=SITE + "/a/", chain=[(302, SITE + "/a/")]), "fine"),
    (reply(status=404, url=SITE + "/b/", chain=[(301, SITE + "/a/")]), "not_found"),
    (reply(HTML % '<link rel="canonical" href="/b/">'), "canonical"),
    (reply(HTML % "", link='<https://example.ru/b/>; rel="canonical"'), "canonical"),
    (reply(HTML % '<link rel="canonical" href="http://www.example.ru/a">'), "fine"),
    (reply(HTML % '<link rel="canonical" href="https://[x/">'), "unknown"),
    (reply(HTML % '<base href="https://example.ru/"><link rel="canonical" href="a/">'), "fine"),
    (reply(HTML % '<base href="https://example.ru/b/"><link rel="canonical" href="a/">'), "canonical"),
    (reply(HTML % '<base href="/b/">', link='<a/>; rel="canonical"', url=SITE + "/"), "fine"),
    (reply(HTML % '<meta name="robots" content="index, max-image-preview:none">'), "fine"),
    (reply(HTML % "", x_robots_tag="GPTBot: noindex, nofollow"), "fine"),
    (reply(HTML % "", x_robots_tag="GPTBot: nofollow, googlebot: noindex"), "noindex"),
    (reply(HTML % "", x_robots_tag="unavailable_after: Wed, 25 Jun 2030 15:00:00 GMT, noindex"), "noindex"),
    (reply(HTML % "", x_robots_tag="unavailable_after: 25 Jun 2030 15:00:00 GMT"), "fine"),
    (reply(HTML % "", x_robots_tag="max-snippet:-1 noindex"), "noindex"),
    (reply(HTML % "", x_robots_tag="googlebot: max-snippet: 0, noindex"), "noindex"),
    (reply(HTML % "", x_robots_tag="GPTBot: max-snippet:0, noindex"), "fine"),
    (reply(HTML % "", x_robots_tag="max-image-preview: large, noindex"), "noindex"),
    (reply("<title>Just a moment...</title>", status=503), "unknown"),
    (reply("<title>Just a moment...</title>", status=500), "down"),
    (reply("<title>Вы не робот?</title>", url=SITE + "/showcaptcha", chain=[(302, SITE + "/a/")]), "unknown"),
    (reply("%PDF", content_type="application/pdf"), "fine"),
    (reply("%PDF", content_type="application/pdf", x_robots_tag="noindex"), "noindex"),
    (reply(NOINDEX, content_type="text/plain"), "fine"),
    (reply(NOINDEX, content_type=""), "noindex"),
    (site_probe.Response("", 200, [], NOINDEX.encode(), False, [], 5), "noindex"),
    (reply("<title>Just a moment...</title>" + NOINDEX), "unknown"),
])
def test_what_an_answer_means(answer, code):
    if not isinstance(answer, Exception):
        answer.url = answer.url or SITE + "/a/"
    assert pc.judge(SITE + "/a/", answer) == code


def test_cyrillic_address_is_the_same_address():
    page = reply(HTML % "", url="https://xn--e1afmkfd.xn--p1ai/%D0%B0/", chain=[(302, "x")])
    assert pc.judge("https://пример.рф/а/", page) == "fine"


@pytest.mark.parametrize("robots, closed", [
    ("User-agent: *\nDisallow: /a/", True),
    ("User-agent: Googlebot\nDisallow: /", True),
    ("User-agent: Yandex\nDisallow: /", True),
    ("User-agent: YandexBot\nDisallow: /\nUser-agent: Yandex\nDisallow:", False),
    ("User-agent: Yandex\nDisallow: /\n\nUser-agent: YandexBot\nDisallow:", False),
    ("User-agent: *\nDisallow: /\n\nUser-agent: Googlebot\nAllow: /\n\nUser-agent: Yandex\nAllow: /", False),
    ("User-agent: EchoAI\nDisallow: /", False), ("", False),
])
def test_robots_is_asked_for_the_search_engines(robots, closed):
    if robots.startswith("User-agent: YandexBot"):
        robots, closed = "User-agent: YandexBot\nDisallow: /\n\nUser-agent: Yandex\nDisallow:", True
    assert pc.shut(pc.ac.Rules(robots), SITE + "/a/") is closed


# ---------- путь причины ----------

def test_page_closed_from_search_is_told_once_and_closes_when_fixed(quiet, web, db):
    site, box = Site_("/", "/a/", "/b/"), Box()
    assert go(site) == Counter(ok=1, pages=3)
    scan(box)
    assert box.sent == [] and ours(db, quiet) == {}

    site.answers["/a/"] = reply(NOINDEX)
    go(site)
    scan(box)
    assert len(box.sent) == 1 and ours(db, quiet) == {"noindex": 1}
    assert "- Наша проверка: Страница закрыта от поиска метатегом noindex, страниц 1. Снять запрет" in box.sent[0]
    shown = web.get("/api/site/page-watch").json()["problems"]
    assert [(p["engine"], p["code"], p["pages"]) for p in shown] == [("site", "noindex", 1)]
    go(site)
    scan(box)
    assert len(box.sent) == 1

    del site.answers["/a/"]
    go(site)
    scan(box)
    assert len(box.sent) == 1 and ours(db, quiet) == {} and row(db, quiet).bad == []
    assert web.get("/api/site/page-watch").json()["problems"] == []


def test_two_clients_with_the_same_site_do_not_mix(quiet, db):
    other = clone(db, "sosed-2")
    go(Site_("/", "/a/", answers={"/a/": reply(NOINDEX)}))
    assert ours(db, quiet) == ours(db, other) == {"noindex": 1}
    db.execute(update(PageCheck).where(PageCheck.client_id == quiet).values(run_at=now() - timedelta(days=1)))
    db.commit()
    # проход только первого: у соседа все остается
    pc.run(session_factory(), fetch=Site_("/", "/a/"), sleep=lambda s: None)
    assert ours(db, quiet) == {} and ours(db, other) == {"noindex": 1}
    assert row(db, other).bad[0]["url"] == SITE + "/a/"


def test_every_project_is_read_at_its_own_address(quiet, db):
    other = clone(db, "sosed-3")
    db.execute(update(Site).where(Site.client_id == other).values(url="https://sosed.ru"))
    db.commit()
    here, there = Site_("/", "/a/", answers={"/a/": reply(status=404)}), Site_(
        "/", host="sosed.ru", answers={"/": reply(NOINDEX)})
    pc.run(session_factory(), sleep=lambda s: None,
           fetch=lambda url, limit: (here if "example.ru" in url else there)(url, limit))
    assert ours(db, quiet) == {"not_found": 1} and ours(db, other) == {"noindex": 1}
    box = Box()
    scan(box)
    assert "example.ru" in "".join(box.sent) and "sosed.ru" in "".join(box.sent)
    assert (row(db, quiet).subject, row(db, quiet).total) == ("example.ru", 2)
    assert (row(db, other).subject, row(db, other).total) == ("sosed.ru", 1)


def test_real_requests_go_only_to_the_site_itself(quiet, db, monkeypatch):
    site, hosts = Site_("/", "/a/", answers={"/a/": reply(status=404)}), set()

    def get(self, url, limit):
        hosts.add(self.allowed_hosts)
        return site(url, limit)

    monkeypatch.setattr(site_probe.Fetcher, "get", get)
    assert pc.run(session_factory(), sleep=lambda s: None) == Counter(ok=1, pages=2)
    assert ours(db, quiet) == {"not_found": 1} and hosts == {frozenset({"example.ru", "www.example.ru"})}


def test_name_of_the_reason_is_not_hidden_for_a_client(quiet, db):
    db.execute(update(Client).where(Client.id == quiet).values(internal=False))
    db.commit()
    box = Box()
    go(Site_("/", "/a/", answers={"/a/": reply(status=404)}))
    scan(box)
    assert "Наша проверка: Страница из карты сайта не найдена (404)" in box.sent[0]


def test_page_may_break_in_another_way(quiet, db):
    go(Site_("/", "/a/", answers={"/a/": reply(NOINDEX)}))
    go(Site_("/", "/a/", answers={"/a/": reply(status=404)}))
    assert ours(db, quiet) == {"not_found": 1}


def test_redirect_counts_for_pages_and_for_a_listed_home(quiet, db):
    moved = {p: reply(HTML % "", url=SITE + "/x/", chain=[(301, SITE + p)]) for p in ("/", "/a/")}
    site = Site_("/", "/a/", answers=moved)
    go(site)
    assert ours(db, quiet) == {"redirect": 2}
    site.sitemap = reply(status=404)  # главная без карты ничему не противоречит, а у страницы причина прежняя
    go(site)
    assert ours(db, quiet) == {"redirect": 1}


def test_page_removed_from_the_map_is_no_longer_a_problem(quiet, db):
    go(Site_("/", "/a/", answers={"/a/": reply(status=404)}))
    assert ours(db, quiet) == {"not_found": 1}
    go(Site_("/", answers={"/a/": reply(status=404)}))
    assert ours(db, quiet) == {}


@pytest.mark.parametrize("answer", [reply(status=503), fail("timeout")])
def test_single_failure_is_not_a_reason(quiet, db, answer):
    bad = Site_("/", "/a/", answers={"/a/": answer})
    go(bad)
    assert ours(db, quiet) == {} and row(db, quiet).bad[0]["sure"] is False
    go(Site_("/", "/a/"))
    go(bad)
    assert ours(db, quiet) == {}
    go(bad)
    assert ours(db, quiet) == {"blocked": 1}
    go(Site_("/", "/a/"))
    assert ours(db, quiet) == {}


@pytest.mark.parametrize("answer", [reply(status=403), reply(status=503), fail("timeout")])
def test_no_answer_neither_closes_nor_renames_a_known_reason(quiet, db, answer):
    go(Site_("/", "/a/", answers={"/a/": reply(NOINDEX)}))
    for _ in range(2):
        go(Site_("/", "/a/", answers={"/a/": answer}))
    assert ours(db, quiet) == {"noindex": 1}


def test_robots_closes_the_page_without_a_request(quiet, db):
    site = Site_("/", "/a/", robots="User-agent: *\nDisallow: /a/")
    go(site)
    assert ours(db, quiet) == {"blocked": 1} and SITE + "/a/" not in site.asked


def test_closed_only_to_us_is_not_read_and_says_nothing(quiet, db):
    site = Site_("/", "/a/", robots="User-agent: EchoAI\nDisallow: /a/", answers={"/a/": reply(NOINDEX)})
    go(site)
    assert ours(db, quiet) == {} and SITE + "/a/" not in site.asked and row(db, quiet).checked == 1


# ---------- карта сайта и молчащий сайт ----------

WALL = "<html><head><title>Just a moment...</title></head><body></body></html>"

@pytest.mark.parametrize("sitemap, code", [
    (reply(status=404), "sitemap"), (reply("<urlset></urlset>", content_type="application/xml"), "sitemap"),
    (reply(status=503), "sitemap"),  # сам сайт открывается
    (reply(status=403), None),  # защита сайта не пустила нас
    (reply(b"\x1f\x8b", content_type="application/xml"), None),  # сжатую карту поисковик прочитает, а мы нет
])
def test_lost_sitemap_is_told_on_the_second_day(quiet, db, sitemap, code):
    site, box = Site_("/"), Box()
    site.sitemap = sitemap
    go(site)
    assert ours(db, quiet) == {} and row(db, quiet).run_error.startswith("sitemap_")
    for _ in range(3):
        go(site)
        scan(box)
    assert ours(db, quiet) == ({code: None} if code else {}) and len(box.sent) == bool(code)
    site.sitemap = None
    go(site)
    assert ours(db, quiet) == {} and row(db, quiet).run_error is None


def test_silent_site_is_told_on_the_second_day_and_not_as_pages(quiet, db):
    down = Site_("/", "/a/")
    down.host = "другой"
    go(down)
    assert ours(db, quiet) == {}
    go(down)
    assert ours(db, quiet) == {"unreachable": None} and row(db, quiet).bad == []
    lost = Site_("/")
    lost.sitemap = reply(status=404)
    go(lost)  # сайт ожил, карты нет
    assert ours(db, quiet) == {}
    go(lost)
    assert ours(db, quiet) == {"sitemap": None}


def test_unreadable_robots_means_the_site_is_closed(quiet, db):
    site = Site_("/", robots=reply(status=500))
    go(site)
    go(site)
    assert ours(db, quiet) == {"unreachable": None} and site.pages() == []


def test_home_page_is_read_without_a_sitemap(quiet, db):
    site = Site_("/", answers={"/": reply(NOINDEX)})
    site.sitemap = reply(status=404)
    go(site)
    assert ours(db, quiet) == {"noindex": 1}
    # ее переадресация без карты сайта ничему не противоречит
    site.answers["/"] = reply(HTML % "", url=SITE + "/ru/", chain=[(302, SITE + "/")])
    go(site)
    assert ours(db, quiet) == {"sitemap": None}


def test_map_lives_on_the_name_with_www(quiet, db):
    site = Site_("/", "/a/", host="www.example.ru", answers={"/a/": reply(status=404)})
    go(site)
    assert ours(db, quiet) == {"not_found": 1} and row(db, quiet).total == 2


def test_map_lives_on_the_name_without_www(quiet, db):
    db.execute(update(Site).where(Site.client_id == quiet).values(url="https://www.example.ru"))
    db.commit()
    go(Site_("/", "/a/", answers={"/a/": reply(status=404)}))
    assert ours(db, quiet) == {"not_found": 1} and row(db, quiet).total == 2


@pytest.mark.parametrize("status", [200, 503])
def test_wall_against_robots_is_not_a_breakage(quiet, db, status):
    site, wall = Site_("/", "/a/"), reply(WALL, status=status)
    site.robots = site.sitemap = wall
    site.answers = {"/": wall, "/a/": wall}
    for _ in range(3):
        go(site)
    assert ours(db, quiet) == {}
    site.robots = OPEN  # закрыта только карта сайта
    site.answers = {}
    go(site)
    go(site)
    assert ours(db, quiet) == {}


@pytest.mark.parametrize("where, body, found", [
    ("https://cdn.ru/map.xml", None, {}), ("/map.txt", SITE + "/a/", {}),
    ("/map.html", HTML % "", {"sitemap": None}), ("/map.txt", " ", {"sitemap": None}),
    ("/map.xml", "<urlset></urlset>", {"sitemap": None}),
    ("https://cdn.ru/map.xml\nSitemap: /none.html", None, {}),
    ("https://[x/", None, {"sitemap": None}),  # строка не адрес: карты нет, проход не падает
])
def test_declared_map_that_we_do_not_read_is_not_a_lost_map(quiet, db, where, body, found):
    site = Site_("/", robots=OPEN + "Sitemap: " + where, answers={where: reply(body or "", content_type="text/plain")})
    site.sitemap = reply(status=404)
    go(site)
    go(site)
    assert ours(db, quiet) == found


@pytest.mark.parametrize("sitemap, robots", [
    (reply("<sitemapindex>" + "<sitemap><loc>%s/m.xml</loc></sitemap>" % SITE * 12 + "</sitemapindex>"), OPEN),
    (reply(b"\x1f\x8b"), OPEN), (reply(status=404), OPEN + "Sitemap: https://cdn.ru/map.xml"),
])
def test_map_that_appeared_but_is_too_hard_for_us_closes_the_reason(quiet, db, sitemap, robots):
    site = Site_("/", "/a/")
    site.sitemap = reply(status=404)
    go(site)
    go(site)
    assert ours(db, quiet) == {"sitemap": None}
    site.sitemap, site.robots = sitemap, robots
    go(site)
    assert ours(db, quiet) == {}


def test_lost_map_is_closed_only_by_a_map(quiet, db):
    site = Site_("/")
    site.sitemap = reply("что-то другое", content_type="text/plain")  # в robots.txt такой карты нет
    site.robots = OPEN + "# ddos-guard"
    go(site)
    go(site)
    for sitemap in (reply(status=403), reply("<urlset></urlset>")):  # не пустили, потом пустая
        site.sitemap = sitemap
        go(site)
        assert ours(db, quiet) == {"sitemap": None}


@pytest.mark.parametrize("home, sitemap, found", [
    (reply(status=500), reply(status=503), {"unreachable": None}), (reply(status=500), None, {"blocked": 1}),
    (reply(status=403), reply(status=404), {}),
])
def test_home_tells_a_silent_site_from_a_lost_map(quiet, db, home, sitemap, found):
    site = Site_("/", answers={"/": home})
    site.sitemap = sitemap
    go(site)
    go(site)
    assert ours(db, quiet) == found and len(row(db, quiet).bad) == found.get("blocked", 0)


def test_broken_part_of_the_map_does_not_hide_the_rest(quiet, db):
    site = Site_("/", answers={"/m1.xml": reply(urlset("/a/", host=SITE)), "/m2.xml": reply(status=404),
                               "/a/": reply(NOINDEX)})
    site.sitemap = reply("<sitemapindex><sitemap><loc>%s/m1.xml</loc></sitemap><sitemap><loc>%s/m2.xml</loc></sitemap>"
                         "</sitemapindex>" % (SITE, SITE), content_type="application/xml")
    go(site)
    assert ours(db, quiet) == {"noindex": 1} and row(db, quiet).run_error == "sitemap_unreadable"


def test_site_that_answers_with_a_refusal_is_not_silent(quiet, db):
    down = Site_("/")
    down.host = "другой"
    go(down)
    go(down)
    assert ours(db, quiet) == {"unreachable": None}
    refusal = reply(status=403)
    site = Site_("/", robots=refusal, answers={"/": refusal})
    site.sitemap = refusal
    go(site)
    assert ours(db, quiet) == {}


def test_map_of_another_site_is_not_ours(quiet, db):
    site = Site_("/")
    site.sitemap = reply(urlset("/a/", "/b/", host="https://chuzhoy.ru"), content_type="application/xml")
    go(site)
    go(site)
    assert ours(db, quiet) == {"sitemap": None} and row(db, quiet).run_error == "sitemap_empty"
    assert not [u for u in site.asked if "chuzhoy" in u]


# ---------- нагрузка и порядок ----------

def test_portion_goes_round_the_map_and_reads_the_bad_ones_first(quiet, db):
    paths = ["/", *("/p%02d/" % i for i in range(59))]
    site = Site_(*paths)
    seen = set()
    for _ in range(4):
        before = len(site.pages())
        go(site)
        read = site.pages()[before:]
        assert len(read) == len(set(read)) <= pc.PORTION and read[0] == SITE + "/"
        seen |= set(read)
    assert seen == {SITE + p for p in paths}

    site.answers = {p: reply(status=404) for p in paths[1:]}  # сломалось все
    go(site)
    assert ours(db, quiet) == {"not_found": 19}
    before = len(site.pages())
    go(site)
    read, bad = site.pages()[before:], {r["url"] for r in row(db, quiet).bad}
    assert len(read) == pc.PORTION and len(bad) == 29 and ours(db, quiet) == {"not_found": 29}
    go(site)
    assert len(row(db, quiet).bad) == pc.MAX_BAD
    site.answers = {}
    days = 0
    while ours(db, quiet):
        go(site)
        days += 1
    assert days == 4


def test_bad_home_is_read_once_and_the_circle_moves_by_new_pages(quiet, db):
    paths = ["/", *("/p%02d/" % i for i in range(29))]
    site = Site_(*paths, answers={"/": reply(NOINDEX), "/p00/": reply(NOINDEX)})
    go(site)
    go(site)
    before = len(site.pages())
    site.answers = {p: reply(status=500) for p in paths}
    go(site)  # пять сбоев подряд: главная, прежняя плохая и три новых
    read = site.pages()[before:]
    assert read[:2] == [SITE + "/", SITE + "/p00/"] and len(read) == len(set(read)) == 5
    assert row(db, quiet).cursor == pc._order(read[-1])


@pytest.mark.parametrize("answer", [reply(status=500), reply(status=403), fail("timeout")])
def test_old_breakages_do_not_hide_new_ones(quiet, db, answer):
    paths = ["/", *("/p%02d/" % i for i in range(60))]
    site = Site_(*paths, answers={p: reply(NOINDEX) for p in paths[1:9]})
    for _ in range(5):
        go(site)
    assert ours(db, quiet) == {"noindex": 8}
    site.answers = {**{p: answer for p in paths[1:9]}, **{p: reply(status=404) for p in paths[31:]}}
    for _ in range(6):
        go(site)
    assert ours(db, quiet)["not_found"] == 30


def test_one_kind_of_breakage_does_not_take_the_place_of_another(quiet, db):
    paths = ["/", *("/p%02d/" % i for i in range(60))]
    site = Site_(*paths, answers={p: reply(status=404) for p in paths[1:41]})
    for _ in range(12):
        go(site)
    assert ours(db, quiet) == {"not_found": pc.MAX_BAD}
    site.answers |= {p: reply(NOINDEX) for p in ("/", *paths[41:])}
    for _ in range(12):
        go(site)
    assert ours(db, quiet) == {"not_found": pc.MAX_BAD, "noindex": 21}


@pytest.mark.parametrize("answer, then", [(reply(status=403), {}), (reply(status=500), {"blocked": 1})])
def test_page_that_we_cannot_read_again_is_forgotten(quiet, db, answer, then):
    go(Site_("/", "/a/", answers={"/a/": reply(NOINDEX)}))
    closed = Site_("/", "/a/", answers={"/a/": answer})
    go(closed)
    assert ours(db, quiet) == {"noindex": 1}
    bad = [{**r, "known": (now() - timedelta(days=15)).isoformat()} for r in row(db, quiet).bad]
    db.execute(update(PageCheck).values(bad=bad))
    db.commit()
    go(closed)
    go(closed)
    assert ours(db, quiet) == then


def test_addresses_that_are_not_ours_or_do_not_fit_are_dropped():
    found = [SITE + "/a/", "https://www.example.ru/a", "https://chuzhoy.ru/", SITE + "/x\x00y", SITE + "/" + "d" * 1000]
    assert list(pc._own(found, "www.example.ru").values()) == [SITE + "/a/"]


def bad(path, code="noindex", known="2026-12-28T00:00:00+00:00"):
    return {"url": SITE + path, "code": code, "at": "2026-12-28T00:00:00+00:00", "known": known, "sure": True}


def saw(pages, trouble=None):
    return pc.Seen({SITE + p: said for p, said in pages.items()}, None, SITE + "/", None, None, trouble, False, True)


def test_full_memory_still_takes_the_home_page_and_what_it_knows():
    today = "2026-12-29T00:00:00+00:00"
    full = [bad("/p%d/" % i) for i in range(pc.MAX_BAD)]
    rows = pc.remember(full, saw({"/": "noindex", "/p0/": "noindex", "/new/": "noindex"}), today)
    assert len(rows) == pc.MAX_BAD + 1 and {r["url"] for r in rows if r["at"] == today} == {SITE + "/", SITE + "/p0/"}


@pytest.mark.parametrize("code, trouble", [("blocked", None), ("noindex", "unreachable")])
def test_what_is_not_forgotten_after_two_weeks(code, trouble):
    rows = pc.remember([bad("/a/", code, "2026-12-01T00:00:00+00:00")], saw({"/a/": "down"}, trouble),
                       "2026-12-29T00:00:00+00:00")
    assert [(r["code"], r["sure"]) for r in rows] == [(code, True)]


@pytest.mark.parametrize("status, read", [(429, 2), (403, 6)])
def test_refusals_stop_the_reading_and_do_not_move_the_circle(quiet, db, status, read):
    paths = ["/", *("/p%02d/" % i for i in range(29))]
    site = Site_(*paths, answers={"/p00/": reply(NOINDEX)})
    go(site)
    go(site)
    place, before = row(db, quiet).cursor, len(site.pages())
    site.answers = {p: reply(status=status) for p in paths[1:]}
    go(site)
    assert len(site.pages()) - before == read and (row(db, quiet).cursor == place) is (status == 429)


def test_page_without_an_answer_goes_to_the_end_of_the_queue():
    old = [{"url": SITE + p, "code": "noindex", "at": "2026-12-01T00:00:00+00:00", "known": "2026-12-28T00:00:00+00:00",
            "sure": True} for p in ("/a/", "/b/")]
    seen = pc.Seen({SITE + "/a/": "unknown"}, None, SITE + "/", None, None, None, False, True)
    rows = pc.remember(old, seen, "2026-12-29T00:00:00+00:00")
    assert pc.plan({}, SITE + "/", rows, None)[0] == [SITE + p for p in ("/", "/b/", "/a/")]
    assert {r["code"] for r in rows} == {"noindex"} and rows[0]["known"] == old[0]["known"]


def test_nothing_is_read_after_the_deadline(quiet):
    site = Site_("/")
    pc.run(session_factory(), fetch=site, deadline=0, sleep=lambda s: None)
    assert site.asked == []


def test_small_site_reads_all_its_bad_pages(quiet, db):
    paths = ["/", *("/p%02d/" % i for i in range(15))]
    site = Site_(*paths, answers={p: reply(status=404) for p in paths[1:]})
    go(site)
    site.answers = {}
    go(site)
    assert ours(db, quiet) == {}


def test_one_request_at_a_time_with_a_pause(quiet):
    slept = []
    site = Site_("/", "/a/", "/b/", robots="User-agent: *\nCrawl-delay: 3")
    pc.run(session_factory(), fetch=site, sleep=slept.append)
    assert slept == [pc.ac.PAUSE] + [3.0] * 3  # перед картой сайта и перед каждой страницей


@pytest.mark.parametrize("status, read, error", [(429, 1, "limited"), (403, 1, "limited"), (500, 5, "errors")])
def test_refusal_stops_the_reading(quiet, db, status, read, error):
    paths = ["/", *("/p%02d/" % i for i in range(9))]
    site = Site_(*paths, answers={p: reply(status=status) for p in paths})
    assert go(site)["stopped_" + error] == 1
    assert len(site.pages()) == read and row(db, quiet).run_error == error


def test_time_limit_keeps_what_was_read(quiet, db):
    clock = [0.0]

    def tick(seconds):
        clock[0] += 60

    budget = Budget(pc.CHECK_LIMIT, clock=lambda: clock[0])
    site = Site_("/", "/a/", "/b/", "/c/", "/d/", answers={"/": reply(NOINDEX)})
    assert pc.collect_one(session_factory(), quiet, budget, site, tick) == Counter(pages=1, stopped_timeout=1)
    assert ours(db, quiet) == {"noindex": 1} and row(db, quiet).run_error == "timeout"


def test_site_is_read_once_a_day_and_the_oldest_goes_first(quiet, db):
    other = clone(db, "sosed-2")
    site = Site_("/")
    go(site)
    asked = len(site.asked)
    assert pc.run(session_factory(), fetch=site, sleep=lambda s: None) == Counter() and len(site.asked) == asked
    db.execute(update(PageCheck).values(run_at=now() - timedelta(days=1)))
    db.execute(update(PageCheck).where(PageCheck.client_id == other).values(run_at=now() - timedelta(days=2)))
    db.commit()
    order = []
    with pytest.MonkeyPatch.context() as m:
        m.setattr(pc, "collect_one", lambda f, client_id, *a: order.append(client_id) or Counter())
        pc.run(session_factory())
    assert order == [other, quiet]


@pytest.mark.parametrize("values", [
    {"status": "suspended"}, {"status": "closed"}, {"site_off_at": now()}, {"hidden": True}, {"test": True}])
def test_stopped_and_hidden_projects_are_not_read(quiet, db, values):
    db.execute(update(Client).where(Client.id == quiet).values(**values))
    db.commit()
    site = Site_("/")
    go(site)
    assert site.asked == [] and row(db, quiet) is None


def test_new_address_starts_the_memory_anew(quiet, db):
    go(Site_("/", "/a/", answers={"/a/": reply(status=404)}))
    db.execute(update(Site).where(Site.client_id == quiet).values(url="https://new.ru"))
    db.commit()
    assert sp.view(db, quiet, db.scalar(select(Site).where(Site.client_id == quiet))) == []
    go(Site_("/", host="new.ru"))
    assert ours(db, quiet) == {} and (row(db, quiet).subject, row(db, quiet).bad) == ("new.ru", [])


def test_lost_map_of_the_previous_site_does_not_count_for_the_new_one(quiet, db):
    old, new = Site_("/"), Site_("/", host="new.ru")
    old.sitemap = new.sitemap = reply(status=404)
    go(old)
    db.execute(update(Site).where(Site.client_id == quiet).values(url="https://new.ru"))
    db.commit()
    go(new)
    assert ours(db, quiet) == {}
    go(new)
    assert ours(db, quiet) == {"sitemap": None}


def test_address_changed_during_the_reading_is_not_recorded(quiet, db):
    site = Site_("/")

    def fetch(url, limit):
        db.execute(update(Site).where(Site.client_id == quiet).values(url="https://new.ru"))
        db.commit()
        return site(url, limit)

    assert go(fetch)["skipped"] == 1 and row(db, quiet) is None


def test_busy_lock_and_one_broken_client(quiet, db, monkeypatch):
    clone(db, "sosed-2")
    with session_factory().kw["bind"].connect() as held:
        held.execute(text("SELECT pg_advisory_lock(:k)"), {"k": pc.LOCK_KEY})
        assert pc.run(session_factory()) == Counter(busy=1)
        held.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": pc.LOCK_KEY})
        held.commit()
    real, broken = pc._save, []

    def save(db, client_id, *a):
        if not broken:
            broken.append(client_id)
            raise RuntimeError
        return real(db, client_id, *a)

    monkeypatch.setattr(pc, "_save", save)
    counts = go(Site_("/"))
    assert (counts["client_failed"], counts["ok"]) == (1, 1) and pc.failed(counts)


# ---------- сообщение ----------

def reason(db, client_id, code, pages, engine="site"):
    db.add(SearchProblem(client_id=client_id, engine=engine, code=code, pages=pages, first_seen=now(), last_seen=now(),
                         subject=HOST if engine == "site" else "sc-domain:example.ru"))
    db.commit()


def grow(db, pages):
    db.execute(update(SearchProblem).values(pages=pages))
    db.commit()


def test_reading_further_is_not_growth_but_a_sudden_breakage_is(quiet, db):
    box = Box()
    reason(db, quiet, "redirect", 1)
    scan(box)
    for pages in range(2, 14):  # дочитываем карту: по одной в день
        grow(db, pages)
        scan(box)
    assert len(box.sent) == 1
    grow(db, 3)
    scan(box)
    grow(db, 13)
    box.ok = False
    scan(box)
    box.ok = True
    scan(box)  # не ушло: рост не забыт
    scan(box)
    assert len(box.sent) == 3


def test_google_does_not_repeat_what_we_have_said(quiet, db):
    db.execute(update(Site).where(Site.client_id == quiet).values(gsc_site_url="sc-domain:example.ru"))
    db.commit()
    box = Box()
    reason(db, quiet, "noindex", 1)
    reason(db, quiet, "noindex", 1, "google")
    reason(db, quiet, "redirect", 1, "google")
    scan(box)
    assert len(box.sent) == 1 and "Google: Адрес из карты" in box.sent[0]
    assert "Google: Страница закрыта" not in box.sent[0]
    assert known(db, quiet)["google", "noindex"].alerted_at is not None

    # мы уже закрыли причину, а Google увидел ее только сейчас
    db.execute(update(SearchProblem).where(SearchProblem.engine == "site").values(
        resolved_at=now() - timedelta(days=6)))
    db.execute(update(SearchProblem).where(SearchProblem.engine == "google").values(alerted_at=None))
    db.execute(update(SearchProblem).where(SearchProblem.code == "redirect").values(resolved_at=now()))
    db.commit()
    scan(box)
    assert len(box.sent) == 1
    # прошло больше недели: это уже другая история
    db.execute(update(SearchProblem).where(SearchProblem.engine == "site").values(
        resolved_at=now() - timedelta(days=8)))
    db.execute(update(SearchProblem).where(SearchProblem.engine == "google").values(alerted_at=None))
    db.commit()
    scan(box)
    assert len(box.sent) == 2


def test_what_is_said_about_a_neighbour_does_not_silence_google(quiet, db):
    other = clone(db, "sosed-4")
    db.execute(update(Site).where(Site.client_id == quiet).values(gsc_site_url="sc-domain:example.ru"))
    db.commit()
    reason(db, other, "noindex", 1)
    scan(Box())
    reason(db, quiet, "noindex", 1, "google")
    box = Box()
    scan(box)
    assert len(box.sent) == 1 and "Google: Страница закрыта" in box.sent[0]


@pytest.mark.parametrize("code, ours_, google, told", [
    ("noindex", 1, 10, False), ("noindex", 1, 11, True), ("not_found", 20, 39, False), ("canonical", 3, 3, True)])
def test_google_speaks_when_it_found_much_more(quiet, db, code, ours_, google, told):
    db.execute(update(Site).where(Site.client_id == quiet).values(gsc_site_url="sc-domain:example.ru"))
    db.commit()
    reason(db, quiet, code, ours_)
    first, second = Box(), Box()
    scan(first)
    reason(db, quiet, code, google, "google")
    scan(second)
    assert len(first.sent) == 1 and len(second.sent) == told


def test_what_was_said_about_the_previous_site_does_not_silence_google(quiet, db):
    db.execute(update(Site).where(Site.client_id == quiet).values(gsc_site_url="sc-domain:example.ru"))
    db.commit()
    reason(db, quiet, "noindex", 1)
    scan(Box())
    db.execute(update(Site).where(Site.client_id == quiet).values(url="https://novyi.ru"))
    db.commit()
    reason(db, quiet, "noindex", 1, "google")
    box = Box()
    scan(box)
    assert len(box.sent) == 1


def test_unsent_message_does_not_silence_google(quiet, db):
    db.execute(update(Site).where(Site.client_id == quiet).values(gsc_site_url="sc-domain:example.ru"))
    db.commit()
    reason(db, quiet, "noindex", 1)
    reason(db, quiet, "noindex", 1, "google")
    scan(Box(ok=False))
    assert known(db, quiet)["google", "noindex"].alerted_at is None


def test_every_reason_has_words():
    assert set(sp.SITE_TEXTS) == {*pc.PAGE_CODES, "sitemap", "unreachable"}
    assert set(sp.NEXT_SITE) <= set(sp.SITE_TEXTS)
    for code in sp.SITE_TEXTS:
        (what, _, todo), = sp._rows(False, [SearchProblem(engine="site", code=code, pages=1)])
        assert what.startswith("Наша проверка: ") and "Google" not in what + todo and len(todo) < 90


# ---------- суточная служба ----------

def test_service_reports_and_survives_failure(monkeypatch, capsys):
    sent = []
    monkeypatch.setattr(alerts, "send", sent.append)
    monkeypatch.setattr(pc, "run", lambda *a, **k: Counter(ok=2))
    assert th._check_pages(session_factory, 0.0) is False
    assert "итог своей проверки страниц: ok=2" in capsys.readouterr().out
    monkeypatch.setattr(pc, "run", lambda *a, **k: Counter(client_failed=1))
    assert th._check_pages(session_factory, 0.0) is True and len(sent) == 1

    def broken(*a, **k):
        raise RuntimeError
    monkeypatch.setattr(pc, "run", broken)
    assert th._check_pages(session_factory, 0.0) is True and len(sent) == 2


def test_runs_beside_the_collectors_after_the_speed_and_before_the_message(monkeypatch):
    """Обе открывают сайт клиента: одна полоса, поэтому вместе никогда; срок полосы делится поровну."""
    order, threads, got = [], {}, {}

    def step(name):
        def do(*a, **k):
            order.append(name)
            threads[name] = threading.current_thread().name
            return False
        return do

    for name in ("_collect_google_site_numbers", "_collect_article_results", "_collect_yandex", "_collect_days",
                 "_collect_contribution", "_collect_fresh", "_collect_reading", "_collect_posts", "_collect_pages",
                 "_collect_speed", "_search_problems"):
        monkeypatch.setattr(th, name, step(name))
    monkeypatch.setattr(pc, "run", lambda *a, **k: got.update(k, thread=threading.current_thread().ident) or Counter())
    monkeypatch.setattr(th, "_day", lambda: 0)
    monkeypatch.setattr(th.time, "monotonic", lambda: 1000.0)
    assert th._collect_numbers(session_factory, 1000.0, Counter()) is False
    assert got["deadline"] == 1000.0 + th.METRICS_DEADLINE and got["hard_stop"] == 1000.0 + th.HARD_STOP
    assert got["thread"] != threading.main_thread().ident and order[-1] == "_search_problems"


# ---------- ссылки на отсутствующие страницы (решение 1976) ----------

def linked(*hrefs):
    return reply(HTML.replace("</body>", "".join('<a href="%s">x</a>' % h for h in hrefs) + "</body>") % "")


def memory(db, client_id):
    return {r["url"]: r.get("to") for r in row(db, client_id).bad if r["code"] == "dead_link"}


def test_dead_link_on_a_live_page_is_found_shown_and_closed_when_fixed(quiet, web, db):
    site = Site_("/", "/a/", "/b/", answers={"/a/": linked("/net/", "/est/", "/net/#x", "https://drugoy.ru/net", "/b/"),
                                             "/net/": reply(status=404)})
    go(site)
    assert ours(db, quiet) == {"dead_link": 1}
    assert memory(db, quiet) == {SITE + "/a/": [SITE + "/net/"]}
    assert site.pages().count(SITE + "/net/") == 1 and SITE + "/est/" in site.pages()
    owner = db.scalar(select(Site).where(Site.client_id == quiet))
    shown = sp.view(db, quiet, owner)
    assert [p["links"] for p in shown] == [[{"page": SITE + "/a/", "to": [SITE + "/net/"]}]]
    owner.url = "https://drugoy.ru"
    assert pc.dead_links(db, quiet, owner) == []
    db.rollback()
    site.answers["/net/"] = reply(HTML % "", url=SITE + "/b/", chain=[(301, SITE + "/net/")])
    go(site)
    assert ours(db, quiet) == {} and memory(db, quiet) == {}


def test_dead_link_is_closed_when_it_is_taken_off_the_page(quiet, db):
    site = Site_("/", "/a/", answers={"/a/": linked("/net/"), "/net/": reply(status=410)})
    go(site)
    assert ours(db, quiet) == {"dead_link": 1}
    site.answers["/a/"] = linked("/")
    go(site)
    assert ours(db, quiet) == {}


def test_dead_link_is_closed_by_a_redirect_to_another_site(quiet, db):
    site = Site_("/", "/a/", answers={"/a/": linked("/net/"), "/net/": reply(status=404)})
    go(site)
    site.answers["/net/"] = fail("foreign_host")
    go(site)
    assert ours(db, quiet) == {}


@pytest.mark.parametrize("answer", [fail("timeout"), reply(status=403), reply(status=500), reply(status=429),
                                    reply(WALL)])
def test_silence_neither_opens_nor_closes_a_dead_link(quiet, db, answer):
    site = Site_("/", "/a/", answers={"/a/": linked("/net/"), "/net/": answer})
    go(site)
    assert ours(db, quiet) == {} and row(db, quiet).run_error is None
    site.answers["/net/"] = reply(status=404)
    go(site)
    site.answers["/net/"] = answer
    go(site)
    assert ours(db, quiet) == {"dead_link": 1} and row(db, quiet).run_error is None


@pytest.mark.parametrize("answer", [fail("timeout"), reply(status=403), reply(status=500)])
def test_silence_of_a_page_from_the_map_does_not_close_a_dead_link(quiet, db, answer):
    site = Site_("/", "/a/", "/net/", answers={"/a/": linked("/net"), "/net/": reply(status=404),
                                               "/net": reply(status=404)})
    go(site)
    assert ours(db, quiet) == {"dead_link": 1, "not_found": 1}  # в карте со слешем, в ссылке без
    site.answers["/net/"] = site.answers["/net"] = answer
    go(site)
    assert "dead_link" in ours(db, quiet)
    site.answers["/net/"] = site.answers["/net"] = reply(HTML % "")
    go(site)
    assert ours(db, quiet) == {}


def test_time_that_ends_on_pages_does_not_close_a_dead_link(quiet):
    class Clock(Budget):
        left_ = 5  # robots.txt, карта, robots.txt, главная и страница со ссылкой

        def check(self):
            self.left_ -= 1
            if self.left_ < 0:
                raise ClientTimeout()

    site = Site_("/", "/a/", "/b/", "/c/", answers={"/a/": linked("/net/"), "/net/": reply(status=404)})
    known = [{**bad("/a/", "dead_link"), "to": [SITE + "/net/"]}]
    seen = pc.look(SITE, known, None, Clock(60, None), fetch=site, sleep=lambda s: None)
    assert seen.error == "timeout" and seen.pages[SITE + "/a/"] == "unknown"
    assert [r["to"] for r in pc.remember(known, seen, now().isoformat())] == [[SITE + "/net/"]]


def test_closed_pages_among_links_do_not_end_the_check(quiet, db):
    closed = ["/z%d/" % n for n in range(4)]
    paths = {p: reply(status=403) for p in closed}
    site = Site_("/", "/a/", answers={"/a/": linked(*closed, "/net/", "/{{id}}/"), "/net/": reply(status=404), **paths})
    go(site)
    assert memory(db, quiet) == {SITE + "/a/": [SITE + "/net/"]}
    assert set(site.pages()[2:]) == {SITE + p for p in (*closed, "/net/")}  # заготовку шаблона не спрашивали


@pytest.mark.parametrize(("status", "asked"), [(403, ac.MAX_ERRORS_IN_ROW), (429, 1)])
def test_site_that_refuses_link_after_link_is_left_alone(quiet, db, status, asked):
    closed = ["/z%d/" % n for n in range(9)]
    site = Site_("/", "/a/", answers={"/a/": linked(*closed), **{p: reply(status=status) for p in closed}})
    go(site)
    assert len(site.pages()) == 2 + asked


def test_link_closed_to_robots_and_a_hidden_mail_are_not_asked(quiet, db):
    site = Site_("/", "/a/", answers={"/a/": linked("/vhod/", "/cdn-cgi/l/email-protection", "/est/")},
                 robots="User-agent: *\nDisallow: /vhod/")
    go(site)
    assert site.pages()[2:] == [SITE + "/est/"]


def test_known_dead_link_to_a_page_of_the_map_is_asked_once_and_not_forgotten(quiet):
    def seen(*paths, answer):
        site = Site_("/", "/a/", "/net/", *paths, answers={"/a/": linked("/net/"), "/net/": answer})
        known = [{**bad("/a/", "dead_link"), "to": [SITE + "/net/"]}]
        found = pc.look(SITE, known, None, Budget(60, None), fetch=site, sleep=lambda s: None)
        return found.pages[SITE + "/a/"], site.pages().count(SITE + "/net/")

    big = ["/p%d/" % n for n in range(300)]  # до страницы из карты круг сегодня не дошел
    for more in ([], big):
        assert seen(*more, answer=reply(status=404)) == ("dead_link", 1)
        assert seen(*more, answer=reply(HTML % "")) == ("fine", 1)


def test_link_to_a_lost_page_of_the_map_is_seen_without_a_second_request(quiet, db):
    site = Site_("/", "/a/", "/net/", answers={"/a/": linked("/net/"), "/net/": reply(status=404)})
    go(site)
    assert ours(db, quiet) == {"dead_link": 1, "not_found": 1}
    assert site.pages().count(SITE + "/net/") == 1


def test_page_with_its_own_trouble_keeps_that_reason(quiet, db):
    page = linked("/net/")
    page.body = page.body.replace(b"</head>", b'<meta name="robots" content="noindex"></head>')
    go(Site_("/", "/a/", answers={"/a/": page, "/net/": reply(status=404)}))
    assert ours(db, quiet) == {"noindex": 1}


def test_links_are_asked_within_the_limit_and_known_dead_first(quiet):
    many = ["/n%d/" % n for n in range(pc.LINKS * 3)]
    site = Site_("/", "/a/", answers={"/a/": linked(*many, "/cdn-cgi/l/email-protection", "/p?x=1"),
                                      "/n77/": reply(status=404)})
    known = [{**bad("/a/", "dead_link"), "to": [SITE + "/n77/"]}]
    seen = pc.look(SITE, known, None, Budget(60, None), fetch=site, sleep=lambda s: None)
    asked = site.pages()[2:]
    assert asked[0] == SITE + "/n77/" and seen.dead == {SITE + "/a/": [SITE + "/n77/"]}
    assert len(asked) == pc.LINKS and not any("cdn-cgi" in u or "?" in u for u in asked)


def test_order_of_links_changes_with_the_day(quiet, db, monkeypatch):
    many = ["/n%d/" % n for n in range(pc.LINKS * 3)]
    site, seen = Site_("/", "/a/", answers={"/a/": linked(*many)}), set()
    today = now()
    for day in range(12):
        monkeypatch.setattr(pc, "now", lambda day=day: today + timedelta(days=day))
        pc.run(session_factory(), fetch=site, sleep=lambda s: None)
        seen |= set(site.pages())
    assert len(seen) > pc.LINKS * 2.5


def test_time_that_ends_on_links_keeps_the_pages(quiet):
    class Clock(Budget):
        left_ = 6

        def check(self):
            self.left_ -= 1
            if self.left_ < 0:
                raise ClientTimeout()

    site = Site_("/", "/a/", answers={"/a/": linked("/x/", "/y/", "/z/", "/w/", "/v/")})
    seen = pc.look(SITE, [], None, Clock(60, None), fetch=site, sleep=lambda s: None)
    assert seen.error is None and seen.pages == {SITE + "/": "fine", SITE + "/a/": "fine"}


def test_fresh_article_is_read_first_when_it_is_in_the_map(quiet, db):
    paths = ["/p%d/" % n for n in range(200)]
    alien = Client(name="Сосед", slug="sosed-3")
    db.add(alien)
    db.flush()
    for n, (path, age, status, owner) in enumerate([
            ("/p150/", 1, "published", quiet), ("/p151", 1, "published", quiet), ("/p152/", 5, "published", quiet),
            ("/net-v-karte/", 0, "published", quiet), ("/p154/", 1, "failed", quiet),
            ("/p155/", 1, "published", alien.id)]):
        art = Article(client_id=owner, slug="s%d" % n, title="T", html="", html_sha256="0" * 64,
                      content_sha256=str(n) * 64, status="approved", source="import", merge_sha="a" * 40)
        db.add(art)
        db.flush()
        db.add(Publication(client_id=owner, article_id=art.id, channel="site", mode="auto",
                           idempotency_key="k%d" % n, status=status, url=SITE + path,
                           published_at=now() - timedelta(days=age)))
    db.commit()
    site = Site_("/", *paths)
    go(site)
    pages = site.pages()
    assert {SITE + "/p150/", SITE + "/p151/"} <= set(pages[:5]) and len(pages) == pc.PORTION
    assert not {SITE + p for p in ("/net-v-karte/", "/p152/", "/p154/", "/p155/")} & set(pages)


def test_plan_puts_fresh_pages_next_to_the_home_page():
    urls = {pc.url_key(u): u for u in (SITE + "/%d" % n for n in range(40))}
    home = SITE + "/"
    again, new = pc.plan(urls, home, [bad("/3")], None, [SITE + "/7/", SITE + "/3", home, SITE + "/none", SITE + "/7"])
    assert again == [home, SITE + "/7", SITE + "/3"] and len(again) + len(new) == pc.PORTION
    assert not set(again) & set(new)
