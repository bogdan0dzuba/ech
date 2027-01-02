"""План оптимизации сайта клиента, чистая часть (Issue #364): проверки на подмененных страницах.

У каждой проверки три случая: ошибка есть, ошибки нет, данных нет (недоступно или обход неполный). Сети нет: сайт
подменен словарем адрес -> ответ, обход идет через настоящий audit_crawl с подставным fetch.
"""
import json

import pytest

from echo_api import audit_crawl as ac
from echo_api import site_plan as sp
from echo_api import site_plan_changes
from echo_api.site_probe import ProbeError, Response

HOME = "https://shop.ru/"
WORDS = " ".join(["слово"] * 130)


def html(title="Магазин мебели в Москве", links=(), lang="ru", canonical=None, noindex=False, ld=None, desc=None, h1="Мебель", words=WORDS):
    desc = desc or "Описание магазина мебели с доставкой по всей Москве и области, цены и сроки: %s" % title  # у страниц разное
    head = "<title>%s</title><meta name=description content='%s'><meta name=viewport content='width=device-width'>" % (title, desc)
    if canonical:
        head += "<link rel=canonical href='%s'>" % canonical
    if noindex:
        head += "<meta name=robots content=noindex>"
    if ld is not None:
        head += "<script type='application/ld+json'>%s</script>" % ld
    body = "%s<h2>Раздел</h2><p>%s</p>%s" % ("<h1>%s</h1>" % h1 if h1 is not None else "", (words + " " + title) if words else "", "".join("<a href='%s'>x</a>" % h for h in links))
    return "<html%s><head>%s</head><body>%s</body></html>" % (" lang=%s" % lang if lang else "", head, body)


ORG = '{"@type":"Organization","name":"Магазин"}'


class Site:
    """Поддельный сайт: адрес -> (код, тело) или ("redirect", адрес) или исключение. Считает запросы и хосты."""

    def __init__(self, pages):
        self.pages, self.calls = dict(pages), []

    def __call__(self, url, limit):
        self.calls.append(url)
        chain, current = [], url
        for _ in range(4):
            item = self.pages.get(current)
            if isinstance(item, Exception):
                raise item
            if item is None:
                item = (404, "not found")
            if item[0] == "redirect":
                chain.append((301, current))
                current = item[1]
                continue
            status, body = item[0], item[1]
            kind = item[2] if len(item) > 2 else "text/html"
            raw = body.encode()
            return Response(current, status, [("content-type", kind)], raw[:limit], len(raw) > limit, chain, 100)
        raise ProbeError("too_many_redirects", "много переадресаций")


def sitemap(*urls):
    return "<urlset>" + "".join("<url><loc>%s</loc></url>" % u for u in urls) + "</urlset>"


def good_site(**over):
    pages = {
        "https://shop.ru/robots.txt": (200, "User-agent: *\nDisallow: /cart\n", "text/plain"),
        HOME: (200, html(links=["/a", "/b"], ld=ORG, canonical=HOME)),
        "https://shop.ru/a": (200, html(title="Диваны с доставкой по Москве", links=["/"], canonical="https://shop.ru/a")),
        "https://shop.ru/b": (200, html(title="Кровати и матрасы в наличии", links=["/a"], canonical="https://shop.ru/b")),
        "https://shop.ru/sitemap.xml": (200, sitemap(HOME, "https://shop.ru/a", "https://shop.ru/b"), "application/xml"),
        # варианты адреса: другой хост переадресует на основной, слеш тоже
        "https://www.shop.ru/": ("redirect", HOME),
        "https://shop.ru/a/": ("redirect", "https://shop.ru/a"),
        "https://shop.ru/b/": ("redirect", "https://shop.ru/b"),
    }
    pages.update(over)
    return Site(pages)


def probe(entries=3, **over):
    base = {"status": "ok", "url": "https://shop.ru", "final_url": HOME, "checked_at": "2026-12-15T10:00:00Z",
            "response": {"status": 200, "redirects": [], "elapsed_ms": 300},
            "https": {"status": "ok", "final_https": True, "http_redirects_to_https": True},
            "robots": {"status": "ok", "exists": True, "blocks_all": False, "blocks_yandex": False},
            "sitemap": {"status": "ok", "exists": True, "url": "https://shop.ru/sitemap.xml", "entries": entries},
            "noindex": {"status": "ok", "noindex": False}, "metrika": {"status": "not_found_in_html"},
            "engine": {"value": "wordpress"}}
    base.update(over)
    return base


def plan_of(site, probe_result=None, engine="wordpress", health=None, **crawl_kw):
    probe_result = probe_result or probe()
    crawl = ac.crawl(probe_result, fetch=site, sleep=lambda s: None, detail=True, **crawl_kw)
    return sp.build(probe_result, crawl, engine=engine, site_url="https://shop.ru", health=health), crawl


def ids(plan):
    return {i["id"] for i in plan["items"]}


def cover(plan):
    return {c["id"]: c for c in plan["coverage"]}


def item(plan, cid):
    return next(i for i in plan["items"] if i["id"] == cid)


# ---- обход в режиме detail ----------------------------------------------------------------------

def test_detail_off_by_default_keeps_free_audit_result_unchanged():
    crawl = ac.crawl(probe(), fetch=good_site(), sleep=lambda s: None)
    assert "sitemap_urls" not in crawl and "variants" not in crawl
    assert all("links" not in p and "redirects" not in p for p in crawl["pages"])


def test_detail_adds_links_sitemap_and_variants():
    crawl = ac.crawl(probe(), fetch=good_site(), sleep=lambda s: None, detail=True)
    home = crawl["pages"][0]
    assert home["links"] == ["https://shop.ru/a", "https://shop.ru/b"] and home["redirects"] == 0 and home["lang"] == "ru"
    assert crawl["sitemap_urls"] == ["https://shop.ru/", "https://shop.ru/a", "https://shop.ru/b"] and crawl["sitemap_complete"] is True
    assert crawl["variants"]["host"] == {"status": "ok", "duplicate": False, "alt_url": "https://www.shop.ru/"}
    assert crawl["variants"]["slash"]["checked"] == 2 and crawl["variants"]["slash"]["duplicates"] == []


def test_detail_does_not_leave_the_site_and_has_a_request_cap():
    site = good_site()
    ac.crawl(probe(), fetch=site, sleep=lambda s: None, detail=True)
    assert {u.split("/")[2] for u in site.calls} <= {"shop.ru", "www.shop.ru"}
    plain = good_site()
    ac.crawl(probe(), fetch=plain, sleep=lambda s: None)
    assert len(site.calls) - len(plain.calls) <= ac.MAX_VARIANT_REQUESTS


def test_variants_respect_robots_and_pause():
    site = good_site(**{"https://shop.ru/robots.txt": (200, "User-agent: *\nDisallow: /a/\nDisallow: /b/\n", "text/plain")})
    pauses = []
    crawl = ac.crawl(probe(), fetch=site, sleep=pauses.append, detail=True)
    assert "https://shop.ru/a/" not in site.calls and "https://shop.ru/b/" not in site.calls
    assert crawl["variants"]["slash"]["status"] == "no_data" and crawl["variants"]["slash"]["checked"] == 0
    assert all(p >= ac.PAUSE for p in pauses)


def test_sitemap_info_incomplete_for_index_with_many_maps_and_broken_map():
    hosts, home = frozenset(("shop.ru", "www.shop.ru")), "shop.ru"
    index = "<sitemapindex>" + "".join("<sitemap><loc>https://shop.ru/s%d.xml</loc></sitemap>" % i for i in range(3)) + "</sitemapindex>"
    info = {}
    site = Site({"https://shop.ru/sitemap.xml": (200, index), "https://shop.ru/s0.xml": (200, sitemap("https://shop.ru/a")),
                 "https://shop.ru/s1.xml": (500, "")})
    assert ac._sitemap_urls(site, "https://shop.ru/sitemap.xml", hosts, home, info) == ["https://shop.ru/a"] and info["complete"] is False
    info = {}
    ok = Site({"https://shop.ru/sitemap.xml": (200, sitemap("https://shop.ru/a", "https://shop.ru/b"))})
    assert len(ac._sitemap_urls(ok, "https://shop.ru/sitemap.xml", hosts, home, info)) == 2 and info["complete"] is True


# ---- хороший сайт, итоги -------------------------------------------------------------------------

def test_clean_site_has_no_problems_and_honest_no_data():
    plan, _ = plan_of(good_site())
    assert plan["status"] == "ok" and plan["items"] == [], plan["items"]
    c = cover(plan)
    assert c["robots"]["status"] == "ok" and c["broken_links"]["status"] == "ok" and c["orphans"]["status"] == "ok"
    assert c["speed_pagespeed"]["status"] == "no_data" and c["indexing_lag"]["status"] == "no_data"  # источники не подключены
    assert plan["totals"]["items"] == 0 and plan["totals"]["checks"] == len(plan["coverage"]) and plan["crawl"]["partial"] is False
    assert "не обещает" in plan["note"]


# ---- закрыт ли сайт роботам, которые ищут ответы для людей (Issue #2064) ----------------------------

def with_robots(text, status=200):
    return plan_of(good_site(**{"https://shop.ru/robots.txt": (status, text, "text/plain")}))[0]


def test_site_closed_to_an_answer_bot_is_in_the_plan():
    plan = with_robots("User-agent: *\nDisallow: /cart\n\nUser-agent: OAI-SearchBot\nDisallow: /\n")
    found = item(plan, "geo_ai_bots")
    assert ids(plan) == {"geo_ai_bots"}
    assert (found["priority"], found["group"], found["fix_by"]) == ("medium", "indexing", ["client", "developer"])
    assert found["title"] == "Сайт закрыт от нейросетей (robots.txt)"  # в «Что исправить» название говорит о беде
    assert "ChatGPT" in found["what"] and "Алиса" not in found["what"] and "oai-searchbot" in found["fix"]
    assert "это ваше решение" in found["why"] and cover(plan)["geo_ai_bots"]["status"] == "problem"


@pytest.mark.parametrize("bot", ["GPTBot", "ClaudeBot", "CCBot", "SemrushBot"])
def test_a_site_closed_only_to_other_bots_is_not_a_problem(bot):
    plan = with_robots("User-agent: %s\nDisallow: /\n" % bot)
    assert plan["items"] == [] and cover(plan)["geo_ai_bots"]["status"] == "ok"


def test_unread_robots_is_no_data_for_ai_bots():
    plan = with_robots("", 500)
    assert "geo_ai_bots" not in ids(plan)
    c = cover(plan)["geo_ai_bots"]
    assert c["status"] == "no_data" and c["reason"]


# ---- каждая проверка: есть, нет, нет данных --------------------------------------------------------

def test_canonical_broken_and_other():
    site = good_site(**{
        "https://shop.ru/a": (200, html(title="Диваны с доставкой по Москве", links=["/"], canonical="https://shop.ru/gone")),
        "https://shop.ru/b": (200, html(title="Кровати и матрасы в наличии", links=["/a"], canonical="https://shop.ru/closed")),
        "https://shop.ru/closed": (200, html(title="Закрытая страница сайта", noindex=True)),
        HOME: (200, html(links=["/a", "/b", "/closed", "/c"], ld=ORG)),
        "https://shop.ru/c": (200, html(title="Другая страница каталога", canonical="https://other.example/x", links=["/"])),
    })
    plan, _ = plan_of(site)
    broken = item(plan, "canonical_broken")
    assert broken["priority"] == "high" and broken["count"] == 1 and broken["where"] == ["/b → /closed"]
    other = item(plan, "canonical_other")
    # /gone в обход не попал (на него никто не ссылается): про него неизвестно, считается «другой адрес», а не «битый»
    assert other["priority"] == "low" and other["where"] == ["/a → /gone", "/c → https://other.example/x"]
    assert cover(plan)["canonical_broken"]["status"] == "problem"


def test_redirect_chain_and_internal_redirects():
    site = good_site(**{
        HOME: (200, html(links=["/old", "/a", "/b"], ld=ORG)),
        "https://shop.ru/old": ("redirect", "https://shop.ru/mid"),
        "https://shop.ru/mid": ("redirect", "https://shop.ru/a"),
    })
    plan, _ = plan_of(site)
    assert "/old → /a (ссылок: 1)" in item(plan, "internal_redirects")["where"]
    assert item(plan, "redirect_chain")["where"] == ["/old: 2 переадресации"]


def test_sitemap_problems_and_not_in_sitemap():
    site = good_site(**{
        "https://shop.ru/sitemap.xml": (200, sitemap(HOME, "https://shop.ru/a", "https://shop.ru/gone", "https://shop.ru/closed",
                                                      "https://shop.ru/moved"), "application/xml"),
        HOME: (200, html(links=["/a", "/b"], ld=ORG)),
        "https://shop.ru/closed": (200, html(title="Закрытая страница сайта", noindex=True, links=["/"])),
        "https://shop.ru/moved": ("redirect", "https://shop.ru/a"),
    })
    plan, _ = plan_of(site, probe(entries=5))
    assert item(plan, "sitemap_errors")["where"] == ["/gone"] and item(plan, "sitemap_errors")["priority"] == "high"
    assert item(plan, "sitemap_noindex")["where"] == ["/closed"]
    assert item(plan, "sitemap_redirects")["where"] == ["/moved → /a"]
    assert item(plan, "not_in_sitemap")["where"] == ["/b"]


def test_not_in_sitemap_is_no_data_when_sitemap_read_partially():
    index = "<sitemapindex>" + "".join("<sitemap><loc>https://shop.ru/s%d.xml</loc></sitemap>" % i for i in range(3)) + "</sitemapindex>"
    site = good_site(**{"https://shop.ru/sitemap.xml": (200, index), "https://shop.ru/s0.xml": (200, sitemap(HOME)),
                        "https://shop.ru/s1.xml": (200, sitemap("https://shop.ru/a"))})
    plan, _ = plan_of(site)
    assert "not_in_sitemap" not in ids(plan) and cover(plan)["not_in_sitemap"]["status"] == "no_data"
    assert "прочитана не полностью" in cover(plan)["not_in_sitemap"]["reason"]


def test_sitemap_with_http_addresses_is_reported_as_redirects():
    site = good_site(**{"https://shop.ru/sitemap.xml": (200, sitemap("http://shop.ru/", "http://shop.ru/a", "http://shop.ru/b"), "application/xml"),
                        "http://shop.ru/": ("redirect", HOME), "http://shop.ru/a": ("redirect", "https://shop.ru/a"),
                        "http://shop.ru/b": ("redirect", "https://shop.ru/b")})
    plan, _ = plan_of(site)
    assert item(plan, "sitemap_redirects")["count"] == 3
    assert "sitemap_errors" not in ids(plan) and "not_in_sitemap" not in ids(plan)


def test_broken_canonical_value_does_not_break_the_plan():
    site = good_site(**{"https://shop.ru/a": (200, html(title="Диваны с доставкой по Москве", links=["/"], canonical="http://[::1/x"))})
    plan, _ = plan_of(site)
    assert plan["status"] == "ok" and "_c_canonical" not in cover(plan)  # проверка не упала, а пропустила непонятный адрес


def test_sitemap_checks_no_data_without_sitemap():
    plan, _ = plan_of(good_site(), probe(sitemap={"status": "ok", "exists": False, "http_status": 404}))
    for cid in ("sitemap_errors", "sitemap_noindex", "sitemap_redirects", "not_in_sitemap"):
        assert cover(plan)[cid]["status"] == "no_data"
    assert "sitemap" in ids(plan)  # отсутствие карты сообщает проверка сайта из бесплатного аудита


def test_broken_links_name_the_pages_that_link_to_them():
    site = good_site(**{HOME: (200, html(links=["/a", "/b", "/missing"], ld=ORG)),
                        "https://shop.ru/a": (200, html(title="Диваны с доставкой по Москве", links=["/missing"]))})
    plan, _ = plan_of(site)
    row = item(plan, "broken_links")
    assert row["priority"] == "high" and row["count"] == 1 and row["where"] == ["/missing (страницы нет, код 404), ссылки с /, /a"]
    assert "page_status" not in ids(plan)  # заменен пунктом «битые ссылки»
    assert "Внешние ссылки не проверяются" in row["what"]


def test_bot_limits_are_not_broken_links():
    site = good_site(**{HOME: (200, html(links=["/a", "/b", "/vip"], ld=ORG)), "https://shop.ru/vip": (403, "forbidden")})
    plan, _ = plan_of(site)
    assert "broken_links" not in ids(plan)


def test_orphans_only_for_complete_crawl_and_deep_pages():
    chain = {HOME: (200, html(links=["/l1"], ld=ORG))}
    for n in range(1, 6):
        chain["https://shop.ru/l%d" % n] = (200, html(title="Раздел номер %d каталога мебели" % n, links=["/l%d" % (n + 1)] if n < 5 else []))
    chain["https://shop.ru/lonely"] = (200, html(title="Страница без ссылок на нее", links=["/"]))
    chain["https://shop.ru/sitemap.xml"] = (200, sitemap(HOME, "https://shop.ru/lonely"), "application/xml")
    plan, crawl = plan_of(Site(chain))
    assert crawl["stop"] is None
    assert item(plan, "orphans")["where"] == ["/lonely"]
    assert [w for w in item(plan, "deep_pages")["where"]] == ["/l5 (переходов: 5)", "/l4 (переходов: 4)"]
    partial, crawl = plan_of(Site(chain), max_pages=3)
    assert crawl["stop"] == "cap" and partial["crawl"]["partial"] is True
    assert "orphans" not in ids(partial) and cover(partial)["orphans"]["status"] == "no_data"
    assert cover(partial)["deep_pages"]["status"] == "no_data" and "неполный" in cover(partial)["orphans"]["reason"]


def test_lang_jsonld_and_organization_recommendation():
    site = good_site(**{HOME: (200, html(links=["/a", "/b"], lang="", ld="{bad json")),
                        "https://shop.ru/a": (200, html(title="Диваны с доставкой по Москве", links=["/"], ld='{"@type":"Article"}'))})
    plan, _ = plan_of(site)
    assert item(plan, "lang_missing")["where"] == ["/"]
    assert item(plan, "jsonld_invalid")["where"] == ["/ (блоков с ошибкой: 1)"]
    rec = item(plan, "structured_org")
    assert rec["kind"] == "recommendation" and rec["priority"] == "low"
    ok, _ = plan_of(good_site())
    assert "structured_org" not in ids(ok) and cover(ok)["structured_org"]["status"] == "ok"


def test_nul_and_lone_surrogates_from_the_site_never_reach_the_plan():
    """JSON-LD с символом NUL (приемка «сломай», B2): JSONB такой текст отклоняет, поэтому план его не содержит."""
    ld = '{"@type":"X\\u0000Y\\ud800Z"}'
    site = good_site(**{HOME: (200, html(links=["/a", "/b"], ld=ld, canonical=HOME))})
    plan, _ = plan_of(site)
    text = json.dumps(plan, ensure_ascii=True)
    assert "\\u0000" not in text and "\\ud800" not in text
    assert "XYZ" in json.dumps(plan, ensure_ascii=False)


def test_host_and_slash_duplicates():
    site = good_site(**{"https://www.shop.ru/": (200, html(links=["/a"])), "https://shop.ru/a/": (200, html(title="Диваны с доставкой по Москве")),
                        "https://shop.ru/b/": (200, html(title="Кровати и матрасы в наличии", canonical="https://shop.ru/b"))})
    plan, crawl = plan_of(site)
    assert crawl["variants"]["host"]["duplicate"] is True
    assert item(plan, "dup_host")["priority"] == "high" and item(plan, "dup_host")["where"] == ["https://www.shop.ru/"]
    assert item(plan, "dup_slash")["where"] == ["/a"] and item(plan, "dup_slash")["of"] == 2  # /b/ указывает на /b каноническим адресом


def test_variants_are_no_data_when_the_variant_does_not_open():
    site = good_site(**{"https://www.shop.ru/": ProbeError("dns", "нет"), "https://shop.ru/a/": ProbeError("timeout", "долго"),
                        "https://shop.ru/b/": (503, "")})
    plan, _ = plan_of(site)
    c = cover(plan)
    assert c["dup_host"]["status"] == "no_data" and c["dup_slash"]["status"] == "no_data"
    assert "dup_host" not in ids(plan) and "dup_slash" not in ids(plan)


def test_variants_run_when_crawl_is_capped_but_not_when_site_limits_us():
    plan, crawl = plan_of(good_site(), max_pages=2)
    assert crawl["stop"] == "cap" and crawl["variants"]["host"]["status"] == "ok"
    limited = good_site(**{"https://shop.ru/b": (429, "slow down")})
    plan, crawl = plan_of(limited)
    assert crawl["stop"] == "limited" and crawl["variants"] is None
    assert cover(plan)["dup_host"]["status"] == "no_data"


def test_page_checks_from_free_audit_are_reused():
    site = good_site(**{"https://shop.ru/b": (200, html(title="", links=["/a"], h1=None)), HOME: (200, html(links=["/a", "/b"], ld=ORG))})
    plan, _ = plan_of(site)
    assert item(plan, "title_missing")["priority"] == "high" and item(plan, "title_missing")["where"] == ["/b"]
    assert item(plan, "h1_missing")["fix_by"] == ["client", "developer"]
    assert cover(plan)["viewport_missing"]["status"] == "ok"


def test_unavailable_site_gives_no_data_not_ok():
    unavailable = {"status": "unavailable", "reason": "Сайт недоступен", "reason_code": "connection", "checked_at": "2026-12-15T10:00:00Z"}
    crawl = ac.crawl(unavailable, fetch=good_site(), sleep=lambda s: None, detail=True)
    plan = sp.build(unavailable, crawl, engine="unknown", site_url="https://shop.ru")
    assert plan["status"] == "no_data" and plan["reason"] == "Сайт недоступен"
    assert {c["status"] for c in plan["coverage"] if c["id"] in ("broken_links", "orphans", "title_missing", "dup_host")} == {"no_data"}
    assert plan["totals"]["ok"] == 0 or all(c["status"] != "ok" for c in plan["coverage"] if c["group"] != "indexing")


def test_bot_wall_gives_no_data():
    blocked = probe(status="bot_check", reason="Сайт закрыт проверкой от ботов")
    plan, _ = plan_of(good_site(), blocked)
    assert plan["status"] == "no_data" and "ботов" in plan["reason"]


# ---- данные подключенных источников -----------------------------------------------------------------

def health(speed=None, indexing=None):
    def src(key, origin, status, items):
        return {"key": key, "origin": origin, "status": status, "observed_at": "2026-12-14T08:00:00Z" if status in ("ok", "stale") else None,
                "items": [{"key": k, "value": v} for k, v in items.items()]}
    sources = []
    if speed:
        sources.append(src("speed", "Google PageSpeed Insights", *speed))
    if indexing:
        sources.append(src("indexing", "Яндекс Вебмастер", *indexing))
    return {"sources": sources}


def test_connected_sources_add_items_with_source_and_date():
    plan, _ = plan_of(good_site(), health=health(("ok", {"perf_mobile": 38}), ("ok", {"articles_published": 10, "articles_not_in_search_14d": 4})))
    s = item(plan, "speed_pagespeed")
    assert s["source"] == {"name": "Google PageSpeed Insights", "kind": "integration", "checked_at": "2026-12-14T08:00:00Z"}
    assert s["what"] == "Оценка скорости на телефоне: 38 из 100"
    lag = item(plan, "indexing_lag")
    assert lag["count"] == 4 and lag["of"] == 10 and lag["source"]["name"] == "Яндекс Вебмастер"


def test_stale_or_missing_sources_are_no_data_never_zero():
    plan, _ = plan_of(good_site(), health=health(("stale", {"perf_mobile": 10}), ("no_data", {})))
    c = cover(plan)
    assert c["speed_pagespeed"]["status"] == "no_data" and "устарели" in c["speed_pagespeed"]["reason"]
    assert c["indexing_lag"]["status"] == "no_data" and "speed_pagespeed" not in ids(plan)
    good, _ = plan_of(good_site(), health=health(("ok", {"perf_mobile": 90}), ("ok", {"articles_not_in_search_14d": 0})))
    assert cover(good)["speed_pagespeed"]["status"] == "ok" and cover(good)["indexing_lag"]["status"] == "ok"
    missing_value, _ = plan_of(good_site(), health=health(("ok", {"lcp_ms": 4000})))
    assert cover(missing_value)["speed_pagespeed"]["status"] == "no_data"
    bad, _ = plan_of(good_site(), health={"sources": [{"key": "speed", "status": "ok", "observed_at": "x", "items": [{"key": "perf_mobile", "value": True}]}]})
    assert cover(bad)["speed_pagespeed"]["status"] == "no_data"  # булево число не принимается


# ---- кто исправит, приоритет, честность --------------------------------------------------------------

def test_priorities_roles_and_adapter_flag():
    site = good_site(**{"https://shop.ru/b": (200, html(title="", links=["/a"])), HOME: (200, html(links=["/a", "/b", "/missing"], ld=ORG))})
    plan, _ = plan_of(site, engine="wordpress")
    order = [i["priority"] for i in plan["items"]]
    assert order == sorted(order, key=sp.PRIORITY_RANK.get)
    t = item(plan, "title_missing")
    assert t["fix_by"] == ["client"] and t["adapter"]["fits"] is True and t["adapter"]["available"] is False
    assert "еще не включена" in t["adapter"]["note"]
    assert item(plan, "broken_links")["adapter"] == {"fits": False, "available": False, "note": None}
    # главную и страницы клиента адаптер не правит (решение 76, Issue 365): рекомендация разметки признака не получает
    assert "structured_org" not in sp.ADAPTER_FITS and "jsonld_invalid" not in sp.ADAPTER_FITS  # тело записи в первой версии не правится (решение 109)
    org, _ = plan_of(good_site(**{HOME: (200, html(links=["/a", "/b"]))}), engine="wordpress")
    assert item(org, "structured_org")["adapter"]["fits"] is False
    tilda, _ = plan_of(site, engine="tilda")
    assert item(tilda, "title_missing")["adapter"]["fits"] is False  # адаптер #365 только для WordPress
    assert all(i["adapter"]["available"] is False for i in plan["items"] + tilda["items"])


def test_every_item_has_source_date_status_and_no_promises():
    site = good_site(**{"https://shop.ru/b": (200, html(title="", links=["/a", "/missing"])), HOME: (200, html(links=["/a", "/b"], lang=""))})
    plan, _ = plan_of(site)
    assert plan["items"]
    for i in plan["items"]:
        assert i["status"] == "problem" and i["source"]["name"] and i["source"]["checked_at"] and i["fix_by"] and i["what"]
        text = (i["why"] + i["fix"] + i["what"]).lower()
        assert "гаранти" not in text and "вырастет" not in text and "поднимет" not in text and "топ" not in text.split()


def test_where_is_capped_and_count_is_real():
    many = {"https://shop.ru/p%d" % n: (200, html(title="", links=["/"])) for n in range(30)}
    site = good_site(**many, **{HOME: (200, html(links=["/p%d" % n for n in range(30)], ld=ORG))})
    plan, _ = plan_of(site)
    row = item(plan, "title_missing")
    assert row["count"] == 30 and len(row["where"]) == sp.MAX_WHERE


def test_build_survives_garbage_input():
    for crawl in (None, {}, {"status": "ok", "pages": [None, {"url": 5}, {"url": "https://shop.ru/", "status": "x"}]},
                  {"status": "ok", "pages": [{"url": "https://shop.ru/", "status": 200, "links": None, "title": None}]}):
        plan = sp.build({"status": "ok"}, crawl, health={"sources": "bad"})
        assert plan["v"] == sp.VERSION and isinstance(plan["items"], list)
    assert sp.build(None, None)["status"] == "no_data"
    f = sp.failed("https://shop.ru", "Внутренняя ошибка проверки")
    assert f["status"] == "no_data" and f["items"] == [] and f["reason"] == "Внутренняя ошибка проверки"


def test_plan_does_not_keep_page_text_or_secrets():
    plan, _ = plan_of(good_site())
    blob = repr(plan)
    assert WORDS not in blob and "слово слово" not in blob


def test_partly_read_page_without_h1_is_not_counted_as_fixed(monkeypatch):
    """Обрезанная страница без h1 это «нет данных»: в срезе она не прочитана, и сравнение не назовет ее исправленной."""
    parse = ac.parse_page

    def cut(url, response):
        page = parse(url, response)
        if url.endswith("/a"):
            page.update(truncated=True, h1=0)
        if url.endswith("/b"):
            page.update(truncated=True)
        return page

    monkeypatch.setattr(ac, "parse_page", cut)
    plan, _crawl = plan_of(good_site())
    read = plan["baseline"]["read"]
    assert "/" in read and "/a" not in read and "/b" in read


def test_note_about_closed_pages_keeps_its_own_title_and_advice():
    closed = (200, html(title="Корзина покупателя магазина", noindex=True, links=["/"]))
    pages = {HOME: (200, html(links=["/a", "/b", "/korzina"], ld=ORG, canonical=HOME)), "https://shop.ru/korzina": closed}
    plan, _crawl = plan_of(good_site(**pages))
    got = item(plan, "page_noindex")
    assert got["severity"] == "info" and got["title"] == sp.audit_pages.NOINDEX_UNLISTED_TITLE
    assert got["fix"] == sp.audit_pages.NOINDEX_UNLISTED_FIX and got["what"].startswith(got["title"])



def test_new_kind_of_check_is_neither_new_nor_fixed_in_the_first_comparison():
    """Прежний срез проверки «закрыт от нейросетей» не знал: в первом сравнении ее нет ни в «новом», ни в «исправленном»."""
    closed = {"https://shop.ru/robots.txt": (200, "User-agent: OAI-SearchBot\nDisallow: /\n", "text/plain")}
    new = plan_of(good_site(**closed))[0]["baseline"]
    old = {**new, "items": {}, "checked": [c for c in new["checked"] if c != "geo_ai_bots"]}
    assert "geo_ai_bots" in new["checked"]
    out = site_plan_changes.compare(old, new)
    assert (out["status"], out["fixed"], out["new"]) == ("ok", [], [])


SHUT = {"status": "ok", "exists": True}


@pytest.mark.parametrize("found,check,title", [
    ({"robots": {**SHUT, "blocks_all": True}}, "robots", "Сайт закрыт от поиска (robots.txt)"),
    ({"robots": {**SHUT, "blocks_yandex": True}}, "robots", "Сайт закрыт от поиска (robots.txt)"),
    ({"robots": {"status": "ok", "exists": False}}, "robots", "Нет файла robots.txt"),
    ({"robots": {"status": "ok", "exists": False}, "noindex": {"status": "ok", "noindex": True}}, "noindex",
     "Главная закрыта от индексации (noindex)"),
    ({"noindex": {"status": "ok", "noindex": True}}, "noindex", "Главная закрыта от индексации (noindex)"),
    ({"sitemap": {"status": "ok", "exists": False}}, "sitemap", "Карта сайта (sitemap)"),
    (None, "geo_ai_bots", "Сайт закрыт от нейросетей (robots.txt)")])
def test_problem_of_the_whole_site_is_new_then_stays_then_fixed(found, check, title):
    """У находки обо всем сайте нет адреса страницы: сайт закрыли и открыли, и сравнение это видит (Issue #2151)."""
    bots = {"https://shop.ru/robots.txt": (200, "User-agent: OAI-SearchBot\nDisallow: /\n", "text/plain")}
    bad = plan_of(good_site(**({} if found else bots)), probe(**(found or {})))[0]
    good = plan_of(good_site())[0]
    count = len(found or bots)
    assert item(bad, check)["title"] == title and len(ids(bad)) == count and ids(good) == set()
    shut, still, opened = [site_plan_changes.compare(a["baseline"], b["baseline"])
                           for a, b in ((good, bad), (bad, bad), (bad, good))]
    row = {"id": check, "title": title, "address": None}
    assert row in shut["new"] and shut["counts"] == {"fixed": 0, "new": count, "remaining": 0}
    assert still["counts"] == {"fixed": 0, "new": 0, "remaining": count}
    assert row in opened["fixed"] and opened["counts"] == {"fixed": count, "new": 0, "remaining": 0}


def test_site_closed_to_every_robot_is_not_compared():
    """Запрет для всех закрывает сайт и нам: прогон без среза, прежний полный срез ждет открытия (решение 982)."""
    closed = {"https://shop.ru/robots.txt": (200, "User-agent: *\nDisallow: /\n", "text/plain")}
    good = site_plan_changes.attach(plan_of(good_site())[0], None)
    shut = site_plan_changes.attach(plan_of(good_site(**closed), probe(robots={**SHUT, "blocks_all": True}))[0], good)
    assert item(shut, "robots")["title"] == "Сайт закрыт от поиска (robots.txt)"
    assert shut["changes"]["status"] == "no_data" and shut["baseline"] == good["baseline"]
