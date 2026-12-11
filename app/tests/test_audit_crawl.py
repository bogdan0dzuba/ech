"""Обход страниц бесплатного аудита (Issue 200): разбор страницы, robots, нагрузка на чужой сайт, честные потолки."""
import pytest

from echo_api import audit_crawl as ac
from echo_api import site_probe
from echo_api.site_probe import ProbeError, Response

OK_PROBE = {"status": "ok", "url": "https://shop.ru", "final_url": "https://shop.ru/",
            "response": {"status": 200}, "sitemap": {"status": "ok", "exists": False}}


def page(title="Магазин мебели в Москве", body="", desc="Описание магазина мебели с доставкой по всей Москве и области", h1="Мебель", extra=""):
    words = " ".join(["слово"] * 120)
    return ("<html lang=ru><head><title>%s</title><meta name=description content='%s'>"
            "<meta name=viewport content='width=device-width'><link rel=canonical href='/x'>%s</head>"
            "<body><h1>%s</h1><h2>Раздел</h2><p>%s</p>%s</body></html>" % (title, desc, extra, h1, words, body))


class FakeSite:
    """Поддельный сайт: адрес -> (код, заголовки, тело). Считает запросы, не ходит в сеть."""

    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def __call__(self, url, limit):
        self.calls.append(url)
        item = self.pages.get(url)
        if isinstance(item, Exception):
            raise item
        status, headers, body = item or (404, [], "not found")
        if not any(k == "content-type" for k, _v in headers):
            headers = [("content-type", "text/html")] + headers
        return Response(url, status, headers, body.encode(), False, [], 120)


def run(site, **kw):
    kw.setdefault("sleep", lambda s: None)
    return ac.crawl(OK_PROBE, fetch=site, **kw)


def test_parse_page_extracts_facts_and_ignores_scripts():
    html = ("<html lang=ru><head><title> Заголовок\n страницы </title><meta name=robots content='NOINDEX, follow'>"
            "<script type='application/ld+json'>{\"@type\":\"Organization\",\"telephone\":\"+7\"}</script></head>"
            "<body><h1>Один</h1><h1>Два</h1><h2>a</h2><img src=a><img src=b alt='x'><script>var words = 1 2 3 4 5</script>"
            "<a href='tel:+7000'>позвонить</a><a href='/o-nas'>О нас</a><p>раз два три</p></body></html>")
    r = Response("https://a.ru/", 200, [("content-type", "text/html")], html.encode(), False, [], 50)
    p = ac.parse_page("https://a.ru/", r)
    assert p["title"] == "Заголовок страницы" and p["h1"] == 2 and p["h2"] == 1 and p["noindex"] is True
    assert p["imgs"] == 2 and p["imgs_no_alt"] == 1 and p["ld_types"] == ["Organization"] and p["contacts"] is True
    assert p["words"] < 12 and p["links"] == ["/o-nas"] and p["viewport"] is False and p["canonical"] is None


def test_parse_page_survives_garbage():
    r = Response("https://a.ru/", 200, [], b"<<<<html <title>x" + b"\xff\xfe" * 100 + b"<script type=ld+json>{bad", False, [], 1)
    assert ac.parse_page("https://a.ru/", r)["status"] == 200
    deep = b"<div>" * 20000
    assert ac.parse_page("https://a.ru/", Response("https://a.ru/", 200, [], deep, False, [], 1))["status"] == 200


def test_robots_rules_longest_match_and_ai_bots():
    rules = ac.Rules("User-agent: *\nDisallow: /admin\nAllow: /admin/public\nCrawl-delay: 2\n\n"
                     "User-agent: GPTBot\nUser-agent: ClaudeBot\nDisallow: /\n\nUser-agent: PerplexityBot\nDisallow: /\nAllow: /\n")
    assert rules.allowed("/shop") and not rules.allowed("/admin/x") and rules.allowed("/admin/public/a")
    assert rules.delay() == 2.0
    assert rules.ai_report()["blocked"] == ["gptbot", "claudebot"]  # PerplexityBot снова открыт правилом Allow: /
    assert ac.Rules("User-agent: *\nDisallow: /\n").ai_report()["blocked"] == []  # закрытие всех роботов это другая проверка
    assert ac.Rules("User-agent: echoai\nDisallow: /private$\n").allowed("/private/a") is True


def test_crawl_uses_sitemap_and_links_only_same_site_and_respects_robots():
    pages = {
        "https://shop.ru/robots.txt": (200, [("content-type", "text/plain")], "User-agent: *\nDisallow: /cart\n"),
        "https://shop.ru/": (200, [], page(body="<a href='/a'>a</a><a href='https://evil.com/x'>e</a><a href='/cart'>c</a>"
                                           "<a href='/f.pdf'>pdf</a><a href='https://www.shop.ru/b?utm_source=1'>b</a>")),
        "https://shop.ru/a": (200, [], page(title="A" * 12)),
        "https://shop.ru/b": (200, [], page(title="B" * 12)),
    }
    site = FakeSite(pages)
    out = run(site)
    urls = [p["url"] for p in out["pages"]]
    assert urls == ["https://shop.ru/", "https://shop.ru/a", "https://shop.ru/b"], urls
    assert all("evil.com" not in u and "/cart" not in u for u in site.calls)  # чужой сайт и закрытое robots не запрашиваются
    assert out["status"] == "ok" and out["stop"] is None and out["robots"]["exists"] is True


def test_crawl_reads_sitemap_and_ignores_foreign_hosts():
    sm = ("<urlset><url><loc>https://shop.ru/p1</loc></url><url><loc>https://other.ru/p2</loc></url>"
          "<url><loc>https://shop.ru/p3</loc></url></urlset>")
    pages = {"https://shop.ru/sitemap.xml": (200, [], sm), "https://shop.ru/": (200, [], page()),
             "https://shop.ru/p1": (200, [], page()), "https://shop.ru/p3": (200, [], page())}
    probe = dict(OK_PROBE, sitemap={"status": "ok", "exists": True, "url": "https://shop.ru/sitemap.xml", "entries": 3})
    site = FakeSite(pages)
    out = ac.crawl(probe, fetch=site, sleep=lambda s: None)
    assert [p["url"] for p in out["pages"]] == ["https://shop.ru/", "https://shop.ru/p1", "https://shop.ru/p3"]
    assert not any("other.ru" in u for u in site.calls)


def test_caps_pause_and_budget():
    many = {"https://shop.ru/": (200, [], page(body="".join("<a href='/p%d'>x</a>" % i for i in range(250))))}
    for i in range(250):
        many["https://shop.ru/p%d" % i] = (200, [], page(title="T%03d страница" % i))
    sleeps = []
    out = run(FakeSite(many), sleep=sleeps.append)
    assert len(out["pages"]) == ac.MAX_PAGES and out["stop"] == "cap" and out["found"] > ac.MAX_PAGES
    assert sleeps and min(sleeps) >= ac.PAUSE and len(sleeps) == ac.MAX_PAGES - 1  # пауза перед каждым запросом, кроме первого
    t = [0.0]

    def clock():
        t[0] += 10.0  # каждый вызов часов = 10 с: бюджет выходит быстро
        return t[0]

    out = run(FakeSite(many), clock=clock, budget=35)
    assert out["stop"] == "budget" and 0 < len(out["pages"]) < 10


def test_site_pushback_stops_crawl_honestly():
    pages = {"https://shop.ru/": (200, [], page(body="".join("<a href='/p%d'>x</a>" % i for i in range(10))))}
    for i in range(10):
        pages["https://shop.ru/p%d" % i] = (429, [], "slow down") if i >= 2 else (200, [], page())
    out = run(FakeSite(pages))
    assert out["stop"] == "limited" and len(out["pages"]) == 4  # стоп на первом 429, дальше сайт не нагружаем
    errors = {"https://shop.ru/": (200, [], page(body="".join("<a href='/p%d'>x</a>" % i for i in range(20))))}
    for i in range(20):
        errors["https://shop.ru/p%d" % i] = ProbeError("timeout", "t")
    out = run(FakeSite(errors))
    assert out["stop"] == "errors" and len(out["pages"]) == 1 + ac.MAX_ERRORS_IN_ROW


def test_unavailable_site_gives_no_data_not_ok():
    for probe in ({"status": "unavailable"}, {"status": "bad_response"}, {"status": "bot_check"}, None, {"status": "ok", "response": {"status": 503}}):
        out = ac.crawl(probe, fetch=lambda u, n: pytest.fail("сети быть не должно"))
        assert out["status"] == "no_data" and out["pages"] == []


def test_non_html_and_error_pages():
    pages = {"https://shop.ru/": (200, [], page(body="<a href='/file'>f</a><a href='/gone'>g</a>")),
             "https://shop.ru/file": (200, [("content-type", "application/pdf")], "%PDF"),
             "https://shop.ru/gone": (404, [], "нет")}
    out = run(FakeSite(pages))
    assert [(p["url"], p["status"]) for p in out["pages"]] == [("https://shop.ru/", 200), ("https://shop.ru/gone", 404)]


def test_normalize_blocks_traps_and_foreign_hosts():
    hosts = site_probe.site_hosts("shop.ru")
    n = lambda h: ac.normalize("https://shop.ru/a/", h, hosts, "shop.ru")  # noqa: E731
    assert n("b") == "https://shop.ru/a/b" and n("https://www.shop.ru/x#frag") == "https://shop.ru/x"
    assert n("https://sub.shop.ru/") is None and n("https://evil.com/") is None and n("//evil.com/x") is None
    assert n("javascript:alert(1)") is None and n("mailto:a@b.ru") is None and n("ftp://shop.ru/") is None
    assert n("https://shop.ru:8080/") is None and n("https://u:p@shop.ru/") is None and n("/a.jpg") is None
    assert n("/s?a=1&b=2&c=3") is None and n("/s?utm_source=x&id=2") == "https://shop.ru/s?id=2"
    assert n("/" + "a/" * 9) is None
    assert n("https://127.0.0.1/") is None


def test_default_fetch_refuses_foreign_host_before_dns():
    resolved = []
    fetch = ac.default_fetch("shop.ru", resolver=lambda h, p: resolved.append(h) or ["93.184.216.34"])
    with pytest.raises(ProbeError) as e:
        fetch("https://evil.com/", 1000)
    assert e.value.code == "foreign_host" and resolved == []
    with pytest.raises(ProbeError) as e:
        fetch("http://localhost/", 1000)
    assert e.value.code in ("bad_host", "bad_url")


def test_default_fetch_blocks_internal_address():
    fetch = ac.default_fetch("shop.ru", resolver=lambda h, p: ["10.0.0.5"])
    with pytest.raises(ProbeError) as e:
        fetch("https://shop.ru/", 1000)
    assert e.value.code == "blocked_address"
