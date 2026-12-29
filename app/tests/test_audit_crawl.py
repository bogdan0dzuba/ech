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


# ---------------------------------------------------------------- приемка «сломай» PR 273: время разбора чужих файлов

def timed(fn, limit):
    import time
    t = time.perf_counter()
    result = fn()
    spent = time.perf_counter() - t
    assert spent < limit, "заняло %.2f с (предел %s с)" % (spent, limit)
    return result


def test_hostile_robots_rule_is_matched_in_linear_time():
    rule = "/" + "*a" * 30 + "!"
    rules = ac.Rules("User-agent: *\nDisallow: %s\n" % rule)
    path = "/" + "a" * 2000
    assert timed(lambda: rules.allowed(path), 0.1) is True  # правило не совпало: путь разрешен
    assert timed(lambda: [rules.allowed("/" + "a" * n) for n in range(0, 600, 3)], 0.5)
    many = ac.Rules("User-agent: *\n" + "".join("Disallow: /%s*a*a*a*a*a*a*a*a*a*a*a*a*!\n" % ("x" * i) for i in range(2000)))
    assert timed(lambda: [many.allowed("/" + "a" * 500) for _ in range(1000)], 3.0)  # 1000 адресов, правил не больше 500


def test_robots_wildcard_semantics_still_google_like():
    m = ac._match
    assert m("/a*b", "/axxb") and m("/a*b", "/ab") and not m("/a*b", "/axx") and m("/a*b", "/axxbzz")
    assert m("/a*b$", "/axxb") and not m("/a*b$", "/axxbz") and m("/a$", "/a") and not m("/a$", "/ab")
    assert m("/*.pdf$", "/x/y.pdf") and not m("/*.pdf$", "/x/y.pdf?a=1") and m("/*?id=", "/p?id=5")
    assert m("/", "/anything") and m("/a**b", "/a-b") and m("/*", "/") and m("/a*", "/a")
    assert not m("/a*b*c", "/abxc".replace("c", "d")) and m("/a*b*c", "/a1b2c") and not m("/a*b*c$", "/a1b2c3")
    assert not m("/b*", "/a")


def test_crawl_with_hostile_robots_finishes_fast():
    robots = "User-agent: *\nDisallow: /" + "*a" * 14 + "!\nCrawl-delay: nan\nDisallow: /cart\n"
    pages = {"https://shop.ru/robots.txt": (200, [("content-type", "text/plain")], robots),
             "https://shop.ru/": (200, [], page(body="".join("<a href='/%s'>x</a>" % ("a" * 40 + str(i)) for i in range(5))))}
    for i in range(5):
        pages["https://shop.ru/" + "a" * 40 + str(i)] = (200, [], page())
    out = timed(lambda: run(FakeSite(pages)), 1.0)
    assert len(out["pages"]) == 6 and out["stop"] is None


def test_hostile_sitemap_is_parsed_in_linear_time():
    hosts, home = site_probe.site_hosts("shop.ru"), "shop.ru"
    for body in ("<loc" * 250_000, "<loc " * 200_000, "<a:loc " + "x" * 900_000, "<" + "w" * 500_000, "<loc>" * 200_000,
                 "<urlset>" + "<loc>https://shop.ru/p</loc>" * 30_000, "<loc>" + " " * 900_000, "<loc>" + " " * 64_000 + "x",
                 "<loc>  " * 150_000, "<loc>\n" * 150_000, "<loc><![CDATA[" + " " * 900_000, "<loc>" + "a" * 900_000,
                 ("<loc>" + " " * 3000) * 300, "<loc " + "a=" * 400_000, "<ns:loc>" * 120_000, "<loc>" + "]" * 900_000,
                 "<loc>\xa0\ufeff" * 100_000):
        site = FakeSite({"https://shop.ru/sitemap.xml": (200, [], body)})
        urls = timed(lambda site=site: ac._sitemap_urls(site, "https://shop.ru/sitemap.xml", hosts, home), 1.5)
        assert len(urls) <= ac.MAX_SITEMAP_URLS
        timed(lambda site=site: ac._sitemap_urls(site, "https://shop.ru/sitemap.xml", hosts, home, None, {}), 3)
    ok = FakeSite({"https://shop.ru/sitemap.xml": (200, [], "<urlset><url><loc>\n https://shop.ru/a </loc></url>"
                                                          "<url><loc><![CDATA[https://shop.ru/b]]></loc></url>"
                                                          "<url><image:loc>https://shop.ru/c.jpg</image:loc></url></urlset>")})
    assert ac._sitemap_urls(ok, "https://shop.ru/sitemap.xml", hosts, home) == ["https://shop.ru/a", "https://shop.ru/b"]


def test_crawl_delay_is_honoured_and_slow_sites_get_home_only():
    def site(delay):
        return FakeSite({"https://shop.ru/robots.txt": (200, [("content-type", "text/plain")], "User-agent: *\nCrawl-delay: %s\n" % delay),
                         "https://shop.ru/": (200, [], page(body="<a href='/a'>a</a><a href='/b'>b</a>")),
                         "https://shop.ru/a": (200, [], page()), "https://shop.ru/b": (200, [], page())})

    sleeps = []
    out = run(site(8), sleep=sleeps.append)
    assert len(out["pages"]) == 3 and sleeps == [8.0, 8.0]  # просимая пауза соблюдается, не обрезается до 5 с
    slow = run(site(60))
    assert [p["url"] for p in slow["pages"]] == ["https://shop.ru/"] and slow["stop"] == "delay"  # сайт просит редко: только главная


# ---------------------------------------------------------------- приемка PR 273, второй круг: B2-B5, B7, B8

def linked(n, **extra):
    pages = {"https://shop.ru/": (200, [], page(body="".join("<a href='/p%d'>x</a>" % i for i in range(n))))}
    pages.update(extra)
    return pages


def test_overloaded_site_stops_after_a_series_of_5xx():
    pages = linked(60, **{"https://shop.ru/p%d" % i: (503, [], "busy") for i in range(60)})
    site = FakeSite(pages)
    out = run(site)
    assert out["stop"] == "errors" and len(site.calls) <= 1 + 1 + ac.MAX_ERRORS_IN_ROW  # главная, robots.txt, пять 503
    ok_between = linked(12, **{"https://shop.ru/p%d" % i: ((503, [], "x") if i % 2 else (200, [], page())) for i in range(12)})
    assert run(FakeSite(ok_between))["stop"] is None  # 5xx вперемешку с успехами серией не считается


def test_cyrillic_and_encoded_rules_apply():
    robots = "User-agent: *\nDisallow: /каталог\nDisallow: /%d0%b0%d1%80%d1%85\n"
    pages = linked(0, **{"https://shop.ru/robots.txt": (200, [("content-type", "text/plain")], robots)})
    pages["https://shop.ru/"] = (200, [], page(body="<a href='/каталог/1'>a</a><a href='/арх/2'>b</a><a href='/открыто'>c</a>"))
    pages["https://shop.ru/%D0%BE%D1%82%D0%BA%D1%80%D1%8B%D1%82%D0%BE"] = (200, [], page())
    site = FakeSite(pages)
    out = run(site)
    assert [p["url"] for p in out["pages"]][-1].endswith("%D0%BE%D1%82%D0%BA%D1%80%D1%8B%D1%82%D0%BE") and len(out["pages"]) == 2
    assert not any("shop.ru/%D0%BA%D0%B0%D1%82" in u or "shop.ru/%D0%B0%D1%80%D1%85" in u for u in site.calls)  # закрытое кириллицей не запрошено
    assert not ac.Rules("User-agent: *\nDisallow: /каталог\n").allowed("/%D0%BA%D0%B0%D1%82%D0%B0%D0%BB%D0%BE%D0%B3/1")


def test_parameter_rules_apply():
    robots = "User-agent: *\nDisallow: /*?sort=\nDisallow: /list?page=9$\n"
    pages = linked(0, **{"https://shop.ru/robots.txt": (200, [("content-type", "text/plain")], robots)})
    pages["https://shop.ru/"] = (200, [], page(body="<a href='/list?sort=asc'>a</a><a href='/list?page=9'>b</a><a href='/list?page=2'>c</a>"))
    pages["https://shop.ru/list?page=2"] = (200, [], page())
    site = FakeSite(pages)
    run(site)
    assert "https://shop.ru/list?page=2" in site.calls
    assert "https://shop.ru/list?sort=asc" not in site.calls and "https://shop.ru/list?page=9" not in site.calls


def test_unreadable_robots_closes_the_site_per_rfc_9309():
    for robots in ((503, [], "x"), (500, [], "x"), ProbeError("timeout", "t"), ProbeError("connection", "c")):
        site = FakeSite(linked(3, **{"https://shop.ru/robots.txt": robots}))
        out = run(site)
        assert out["status"] == "no_data" and out["pages"] == [] and out["stop"] == "robots" and "robots.txt" in out["reason"]
        assert all(u.endswith("/robots.txt") for u in site.calls) and len(site.calls) == 2  # две попытки, страниц не запрашивали
    flaky = FakeSite(linked(1))
    seq = iter([ProbeError("timeout", "t")])
    base = flaky.__call__

    def first_fails(url, limit):
        if url.endswith("/robots.txt"):
            err = next(seq, None)
            if err:
                raise err
        return base(url, limit)

    assert run(first_fails)["status"] == "ok"  # одна временная ошибка robots.txt: вторая попытка успешна
    for code in (404, 410, 401, 403):  # 4xx это «ограничений нет»
        assert run(FakeSite(linked(1, **{"https://shop.ru/robots.txt": (code, [], "x")})))["status"] == "ok"
    assert ac.crawl(OK_PROBE, fetch=FakeSite(linked(0)), sleep=lambda s: None)["robots"]["exists"] is False


def test_full_user_agent_name_group_is_honoured():
    for name in ("EchoAI-SiteProbe", "echoai"):
        assert ac.Rules("User-agent: %s\nDisallow: /\n\nUser-agent: *\nDisallow:\n" % name).allowed("/a") is False


def test_internal_redirect_into_disallowed_path_is_dropped():
    class Redirecting(FakeSite):
        def __call__(self, url, limit):
            response = super().__call__(url, limit)
            if url == "https://shop.ru/go":
                response.url = "https://shop.ru/cart"
            return response

    pages = linked(0, **{"https://shop.ru/robots.txt": (200, [("content-type", "text/plain")], "User-agent: *\nDisallow: /cart\n")})
    pages["https://shop.ru/"] = (200, [], page(body="<a href='/go'>g</a>"))
    pages["https://shop.ru/go"] = (200, [], page())
    out = run(Redirecting(pages))
    assert [p["url"] for p in out["pages"]] == ["https://shop.ru/"]


def test_attempts_are_capped_even_when_pages_are_not_html():
    pages = linked(250, **{"https://shop.ru/p%d" % i: (200, [("content-type", "application/pdf")], "%PDF") for i in range(250)})
    site = FakeSite(pages)
    run(site, max_pages=10)
    assert len(site.calls) <= 10 * ac.MAX_ATTEMPTS_FACTOR + 2 + 1


def test_sitemap_whitespace_around_loc_is_linear_and_still_parsed():
    hosts, home = site_probe.site_hosts("shop.ru"), "shop.ru"
    for gap in (" " * 64_000, "\n" * 64_000, "\t " * 32_000):  # приемка PR 273, второй круг: пробелы после <loc> (64 КБ давали 29 с)
        site = FakeSite({"https://shop.ru/sitemap.xml": (200, [], "<loc>" + gap + "</loc><loc>" + gap + "https://shop.ru/a")})
        assert timed(lambda site=site: ac._sitemap_urls(site, "https://shop.ru/sitemap.xml", hosts, home), 0.5) == []  # пробелов больше 200: запись пропущена
    ok = FakeSite({"https://shop.ru/sitemap.xml": (200, [], "<loc>\n   \n  https://shop.ru/a\n  </loc>")})
    assert ac._sitemap_urls(ok, "https://shop.ru/sitemap.xml", hosts, home) == ["https://shop.ru/a"]
    assert list(ac.iter_locs("<LOC>https://a.ru/x</LOC><sm:loc attr='1'>  https://a.ru/y </sm:loc><loc/>", 10)) == [
        "https://a.ru/x", "https://a.ru/y"]
    assert list(ac.iter_locs("<loc>" + "x" * 5000 + "</loc>", 10))[0] == "x" * 2048  # одна запись не длиннее 2048 знаков
    assert len(list(ac.iter_locs("<loc>a</loc>" * 100, 7))) == 7


def test_sitemap_with_non_ascii_capitals_keeps_indexes_aligned():
    text = "İİİİİİİİİİ<loc>https://a.ru/x</loc>ΣΣ<LOC>https://a.ru/y</LOC>"  # lower() у İ удлиняет строку: сдвиг индексов
    assert list(ac.iter_locs(text, 10)) == ["https://a.ru/x", "https://a.ru/y"]


def test_staff_crawl_reads_dates_and_blog_maps_first():
    """Обход отчета продаж: свежие статьи находит по lastmod, даже когда карт много, а товаров больше предела страниц."""
    def urls(kind, day):
        return "<urlset>%s</urlset>" % "".join(
            "<url><loc>https://shop.ru/%s/%d</loc><image:loc>https://shop.ru/i.jpg</image:loc><lastmod>%s</lastmod></url>"
            % (kind, n, day(n)) for n in range(150))

    maps = ["goods%d" % n for n in range(6)] + ["blog"]
    pages = linked(0, **{"https://shop.ru/sitemap.xml": (200, [], "<sitemapindex>%s</sitemapindex>" % "".join(
        "<sitemap><loc>https://shop.ru/%s.xml</loc><lastmod>2026-12-2%d</lastmod></sitemap>" % (m, n) for n, m in enumerate(maps)))})
    pages.update({"https://shop.ru/%s.xml" % m: (200, [], urls(m, lambda n: "2026-%02d-10T01:00:00+03:00" % (n % 12 + 1)))
                  for m in maps})
    site, got = FakeSite(pages), {}

    def order(known, probe):
        got.update(probe["lastmod"])
        return known

    found = {**OK_PROBE, "sitemap": {"status": "ok", "exists": True, "url": "https://shop.ru/sitemap.xml"}}
    out = ac.crawl(found, fetch=site, sleep=lambda _s: None, max_pages=5, order=order, dates=True)
    read = [u for u in site.calls if u.endswith(".xml")][1:]
    assert read == ["https://shop.ru/%s.xml" % m for m in ("blog", "goods5", "goods4", "goods3", "goods2")]
    assert got["https://shop.ru/blog/11"] == "2026-12-10" and (out["sitemap_complete"], out["sitemap_lost"]) == (False, True)
    assert ("https://shop.ru/blog/149", "2026-06-10") in out["unread"]
    plain = FakeSite(pages)
    assert "unread" not in ac.crawl(found, fetch=plain, sleep=lambda _s: None, max_pages=5)
    assert [u for u in plain.calls if u.endswith(".xml")][1:] == ["https://shop.ru/goods0.xml", "https://shop.ru/goods1.xml"]


def _dated(pages, robots=(), **kw):
    found = {**OK_PROBE, "robots": {"sitemaps": list(robots)},
             "sitemap": {"status": "ok", "exists": True, "url": "https://shop.ru/sitemap.xml"}}
    kw = {"sleep": lambda _s: None, "max_pages": 5, **kw}
    return ac.crawl(found, fetch=FakeSite(pages), dates=True, **kw)


def _map(*paths, day="2026-01-01"):
    return 200, [], "<urlset>%s</urlset>" % "".join(
        "<url><loc>https://shop.ru%s</loc><lastmod>%s</lastmod></url>" % (p, day) for p in paths)


def test_staff_crawl_never_calls_an_unread_part_complete():
    """По sitemap_complete и unread отчет клиенту говорит «свежих статей мало»: любое непрочитанное должно быть видно."""
    goods = ["/tovar/%d" % n for n in range(1200)]
    out = _dated(linked(3, **{"https://shop.ru/sitemap.xml": _map(*goods)}))
    lost = [u for u, day in out["unread"] if day is False]
    assert out["sitemap_complete"] is True and "https://shop.ru/p0" in lost  # ссылка вне большой карты
    blog = {"https://shop.ru/sitemap.xml": _map("/a"), "https://shop.ru/blog.xml": _map("/blog/1", day="2026-12-20")}
    both = ["https://shop.ru/sitemap.xml", "https://shop.ru/blog.xml"]
    out = _dated(linked(0, **blog), both, max_pages=1)
    assert out["sitemap_complete"] is True and ("https://shop.ru/blog/1", "2026-12-20") in out["unread"]
    assert _dated(linked(0, **blog), [*both, "https://cdn.other.ru/s.xml"])["sitemap_complete"] is False
    blog["https://shop.ru/blog.xml"] = (200, [], "<html>oops</html>")
    assert _dated(linked(0, **blog), both)["sitemap_lost"] is True
    out = _dated(linked(0, **{"https://shop.ru/sitemap.xml": _map("/blog/1", day="0001-01-01")}), max_pages=1)
    assert out["unread"] == [("https://shop.ru/blog/1", None)]
    ticks = iter(range(0, 10**6, 50))
    assert _dated(linked(0, **{"https://shop.ru/sitemap.xml": _map("/a")}), clock=lambda: next(ticks))["sitemap_complete"] is False


def test_staff_crawl_stops_checking_robots_rules_on_a_huge_closed_site():
    pages = linked(0, **{"https://shop.ru/sitemap.xml": _map(*["/x/%d" % n for n in range(3000)]),
                         "https://shop.ru/robots.txt": (200, [("content-type", "text/plain")], "User-agent: *\nDisallow: /x/")})
    out = _dated(pages)
    assert (out["stop"], out["skipped_by_robots"], len(out["unread"])) == ("cap", ac.MAX_SITEMAP_URLS, 3000)


def test_pages_know_whether_the_sitemap_declares_them():
    """in_sitemap есть только по полностью прочитанной карте; www и слеш в конце страницу не меняют, адрес переадресации тоже."""
    links = '<a href="/a/">a</a><a href="/closed">c</a>'
    urls = ("https://shop.ru/", "https://www.shop.ru/a", "https://shop.ru/old", "https://shop.ru/new-form")
    sm = "<urlset>%s</urlset>" % "".join("<url><loc>%s</loc></url>" % u for u in urls)
    pages = {"https://shop.ru/sitemap.xml": (200, [], sm), "https://shop.ru/": (200, [], page(body=links)),
             "https://shop.ru/a": (200, [], page()), "https://shop.ru/a/": (200, [], page()),
             "https://shop.ru/closed": (200, [], page()), "https://shop.ru/old": (200, [], page()),
             "https://shop.ru/new-form": (200, [], page())}
    probe = dict(OK_PROBE, sitemap={"status": "ok", "exists": True, "url": "https://shop.ru/sitemap.xml", "entries": 4})

    def got(site_pages, moved=None):
        site = FakeSite(site_pages)

        def fetch(url, limit):
            response = site(url, limit)
            response.url = (moved or {}).get(url, url)
            return response

        return {p.get("url"): p.get("in_sitemap") for p in ac.crawl(probe, fetch=fetch, sleep=lambda s: None)["pages"]}

    # /old переехала на /moved (в карте старый адрес), /new-form открывается по адресу из карты после переадресации
    seen = got(pages, {"https://shop.ru/old": "https://shop.ru/moved", "https://shop.ru/closed": "https://shop.ru/new-form"})
    assert seen["https://shop.ru/"] is True and seen["https://shop.ru/a/"] is True and seen["https://shop.ru/moved"] is True
    assert seen["https://shop.ru/new-form"] is True
    assert got(pages)["https://shop.ru/closed"] is False
    broken = dict(pages, **{"https://shop.ru/sitemap.xml": (500, [], "")})
    assert set(got(broken).values()) == {None}
    empty = dict(pages, **{"https://shop.ru/sitemap.xml": (200, [], "<urlset></urlset>")})
    assert set(got(empty).values()) == {None}  # пустая карта ничего не объявляет: по ней намерение не видно
    # карта прочитана не вся (вложенная не открылась): адреса из нее не повод считать остальные «вне карты»
    part = "<sitemapindex><sitemap><loc>https://shop.ru/1.xml</loc></sitemap><sitemap><loc>https://shop.ru/2.xml</loc></sitemap></sitemapindex>"
    half = dict(pages, **{"https://shop.ru/sitemap.xml": (200, [], part), "https://shop.ru/1.xml": (200, [], sm),
                          "https://shop.ru/2.xml": (500, [], "")})
    assert set(got(half).values()) == {None}
    # вложенная карта ответила заглушкой с кодом 200: ее адресов мы не видели
    stub = dict(half, **{"https://shop.ru/2.xml": (200, [], "<html>ой</html>")})
    assert set(got(stub).values()) == {None}
    # разбор остановился на пределе тегов loc (карта с картинками): остаток не прочитан
    huge = "<urlset><url><loc>https://shop.ru/</loc></url>%s</urlset>" % ("<url><loc>https://other.ru/i</loc></url>" * 3000)
    assert set(got(dict(pages, **{"https://shop.ru/sitemap.xml": (200, [], huge)})).values()) == {None}
    # в robots.txt две карты, а читается первая: «вне карты» утверждать нельзя; та же карта под www не в счет
    for maps, known in ((["https://shop.ru/sitemap.xml", "https://shop.ru/second.xml"], False),
                        (["https://www.shop.ru/sitemap.xml"], True)):
        probe["robots"] = {"sitemaps": maps}
        assert (None not in got(pages).values()) is known, maps
    # кривая строка Sitemap не роняет обход: это «другая карта», признак снят, страницы на месте
    for bad in ("https://[site]/sitemap.xml", "http://[shop.ru/sm.xml"):
        probe["robots"] = {"sitemaps": ["https://shop.ru/sitemap.xml", bad]}
        seen = got(pages)
        assert len(seen) == 6 and set(seen.values()) == {None}, bad
    # с датами правки (отчет продаж) читаются все названные карты: две полные карты намерение не прячут
    two = dict(pages, **{"https://shop.ru/second.xml": (200, [], "<urlset><url><loc>https://shop.ru/a/</loc></url></urlset>")})
    probe["robots"] = {"sitemaps": ["https://shop.ru/sitemap.xml", "https://shop.ru/second.xml"]}
    dated = ac.crawl(probe, fetch=FakeSite(two), sleep=lambda s: None, dates=True)["pages"]
    assert dated and None not in {p.get("in_sitemap") for p in dated}

