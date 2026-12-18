"""Входящие ссылки сайта и страницы для ссылок на новую статью (Issue #971, решение 1003): чистая часть.

Сайт подменен словарем страниц, обход идет через настоящий audit_crawl, план собирает настоящий site_plan.
"""
from echo_api import audit_crawl as ac
from echo_api import site_links, site_plan
from tests.fixtures import badseo_site as bad

H = bad.HOST


def sample(extra=None, **page_over):
    """Магазин с блогом: раздел блога ссылается на первую статью, на вторую никто, третья только в карте."""
    p = {
        H + "/robots.txt": (200, "User-agent: *\nDisallow: /cart\n", [("content-type", "text/plain")]),
        bad.HOME: (200, bad.page("Мебельный магазин", h1="Главная", links=["/divany", "/blog", "/kontakty"], head="<link rel=canonical href='%s'>" % bad.HOME), []),
        H + "/divany": (200, bad.page("Диваны в Москве с доставкой", h1="Купить диван", links=["/", "/blog"]), []),
        H + "/kontakty": (200, bad.page("Контакты магазина", h1="Как нас найти", links=["/"]), []),
        H + "/blog": (200, bad.page("Блог магазина", h1="Статьи о мебели", links=["/", "/blog/vybor-divana"]), []),
        H + "/blog/vybor-divana": (200, bad.page("Как выбрать диван", h1="Выбор дивана", links=["/blog"]), []),
        H + "/blog/uhod-za-divanom": (200, bad.page("Уход за диваном", h1="Чистка дивана", links=["/blog"]), []),
        H + "/sitemap.xml": (200, "<urlset><url><loc>%s/blog/uhod-za-divanom</loc></url></urlset>" % H, []),
    }
    p.update(extra or {})
    return bad.BadSite(p)


ARTICLES = [{"id": "a1", "title": "Как выбрать диван", "url": H + "/blog/vybor-divana"},
            {"id": "a2", "title": "Уход за диваном", "url": H + "/blog/uhod-za-divanom"}]


def build(site=None, articles=ARTICLES, with_sitemap=True, **kw):
    probe = bad.probe(sitemap={"status": "ok", "exists": True, "url": H + "/sitemap.xml", "entries": 1} if with_sitemap
                      else {"status": "ok", "exists": False})
    crawl = ac.crawl(probe, fetch=site or sample(), sleep=lambda s: None, detail=True, **kw)
    return site_plan.build(probe, crawl, engine="wordpress", site_url=H, articles=articles), crawl


def link_pages(plan):
    return {p["url"].replace(H, ""): p for p in plan["links"]["pages"]}


def article(plan, aid):
    return next(a for a in plan["links"]["articles"] if a["id"] == aid)


# ---- входящие ссылки и анкоры ---------------------------------------------------------------------

def test_inbound_counts_anchors_and_states():
    plan, _ = build()
    assert plan["links"]["status"] == "ok"
    pages = link_pages(plan)
    assert pages["/blog"]["inbound"] == 4          # главная, диваны, статья о выборе, статья об уходе
    assert pages["/divany"]["inbound"] == 1 and pages["/divany"]["anchors"] == ["ссылка /divany"]
    assert pages["/blog/vybor-divana"]["inbound"] == 1
    assert pages["/blog/uhod-za-divanom"]["inbound"] == 0     # только в карте сайта: страница есть, ссылок на нее нет
    assert article(plan, "a1")["state"] == "ok" and article(plan, "a1")["inbound"] == 1
    assert article(plan, "a1")["from"] == [H + "/blog"]
    assert article(plan, "a2")["state"] == "no_inbound" and article(plan, "a2")["inbound"] == 0


def test_article_without_inbound_links_is_a_finding_with_title_and_key():
    plan, _ = build()
    item = next(i for i in plan["items"] if i["id"] == "article_no_inbound")
    assert item["where"] == ["/blog/uhod-za-divanom (Уход за диваном)"] and item["count"] == 1 and item["of"] == 2
    assert item["severity"] == "warning" and item["prompt"].startswith("Нужно исправить на сайте")
    assert plan["baseline"]["items"]["article_no_inbound"]["addrs"] == ["/blog/uhod-za-divanom"]
    c = {x["id"]: x for x in plan["coverage"]}["article_no_inbound"]
    assert c["status"] == "problem"


def test_link_from_blog_fixes_it_and_second_run_shows_fixed():
    from echo_api import site_plan_changes as ch

    first = ch.attach(build()[0], None)
    fixed = sample({H + "/blog": (200, bad.page("Блог магазина", h1="Статьи о мебели", links=["/", "/blog/vybor-divana", "/blog/uhod-za-divanom"]), [])})
    second, _ = build(fixed)
    assert not [i for i in second["items"] if i["id"] == "article_no_inbound"]
    assert {c["id"]: c for c in second["coverage"]}["article_no_inbound"]["status"] == "ok"
    out = ch.attach(second, first)["changes"]
    assert {"id": "article_no_inbound", "title": "Статьи Echo AI без ссылок с других страниц сайта", "address": "/blog/uhod-za-divanom"} in out["fixed"]


def test_anchor_is_cut_to_200_chars_and_empty_anchor_is_skipped():
    long = "слово " * 80
    site = sample({H + "/kontakty": (200, bad.page("Контакты магазина", h1="Как нас найти",
                                                     body="x", links=[], extra="<a href='/blog/uhod-za-divanom'>%s</a><a href='/blog/uhod-za-divanom'></a>" % long), [])})
    plan, _ = build(site)
    anchors = article(plan, "a2")["anchors"]
    assert len(anchors) == 1 and len(anchors[0]) <= ac.MAX_ANCHOR and anchors[0].startswith("слово слово")


def test_noindex_and_self_links_do_not_count_as_inbound():
    only_noindex = sample({
        H + "/blog": (200, bad.page("Блог магазина", h1="Статьи о мебели", links=["/"]), []),
        H + "/kontakty": (200, bad.page("Контакты магазина", h1="Как нас найти", links=["/", "/blog/uhod-za-divanom"],
                                        head="<meta name=robots content=noindex>"), []),
        H + "/blog/uhod-za-divanom": (200, bad.page("Уход за диваном", h1="Чистка дивана", links=["/blog/uhod-za-divanom"]), []),
    })
    plan, _ = build(only_noindex)
    assert article(plan, "a2")["state"] == "no_inbound" and article(plan, "a2")["inbound"] == 0


def test_shell_pages_are_not_counted_as_sources_and_block_the_numbers():
    plan, _ = build(sample({H + "/shell": (200, bad.SHELL, []),
                            bad.HOME: (200, bad.page("Мебельный магазин", h1="Главная", links=["/divany", "/blog", "/kontakty", "/shell"],
                                                     head="<link rel=canonical href='%s'>" % bad.HOME), [])}))
    assert plan["links"]["status"] == "no_data" and "скрипт" in plan["links"]["reason"] and plan["links"]["pages"] == []
    c = {x["id"]: x for x in plan["coverage"]}["article_no_inbound"]
    assert c["status"] == "no_data" and not [i for i in plan["items"] if i["id"] == "article_no_inbound"]


def test_partial_crawl_gives_no_data_not_zeros():
    plan, crawl = build(max_pages=3)
    assert crawl["stop"] == "cap"
    assert plan["links"]["status"] == "no_data" and "неполный" in plan["links"]["reason"] and plan["links"]["pages"] == []
    assert {x["id"]: x for x in plan["coverage"]}["article_no_inbound"]["status"] == "no_data"
    assert not [i for i in plan["items"] if i["id"] == "article_no_inbound"]


def test_excluded_paths_and_cut_links_give_no_data():
    plan, _ = build(exclude_paths=["/kontakty"])
    assert plan["links"]["status"] == "no_data" and "исключена" in plan["links"]["reason"]
    many = "".join("<a href='https://ext.example/p%d'>p</a>" % i for i in range(ac.MAX_LINKS_PER_PAGE + 5))
    plan, _ = build(sample({H + "/kontakty": (200, bad.page("Контакты магазина", h1="Как нас найти", extra=many, links=["/"]), [])}))
    assert plan["links"]["status"] == "no_data" and "не все ссылки" in plan["links"]["reason"]


def test_article_on_another_host_or_noindex_or_broken_is_not_judged():
    arts = ARTICLES + [{"id": "b1", "title": "На поддомене", "url": "https://blog.other.example/post"},
                       {"id": "n1", "title": "Закрыта", "url": H + "/kontakty"},
                       {"id": "x1", "title": "Не открывается", "url": H + "/blog/gone"}]
    site = sample({H + "/kontakty": (200, bad.page("Контакты", links=["/"], head="<meta name=robots content=noindex>"), []),
                   H + "/blog/gone": (404, "no", [])})
    site.pages[H + "/blog"] = (200, bad.page("Блог магазина", h1="Статьи", links=["/", "/blog/vybor-divana", "/blog/gone"]), [])
    plan, _ = build(site, articles=arts)
    states = {a["id"]: a["state"] for a in plan["links"]["articles"]}
    assert states["b1"] == "other_host" and states["n1"] == "noindex" and states["x1"] == "unreachable"
    item = next(i for i in plan["items"] if i["id"] == "article_no_inbound")
    assert item["of"] == 2  # судим только по двум статьям этого сайта


def test_article_missing_in_crawl_counts_as_no_inbound_when_crawl_is_complete():
    arts = [{"id": "z", "title": "Нигде не видна", "url": H + "/blog/hidden"}]
    plan, _ = build(articles=arts)
    row = article(plan, "z")
    assert row["state"] == "no_inbound" and row["found_in_crawl"] is False
    # а ссылка на нее с найденной страницы делает статью «ok» даже без самой страницы в обходе (страница закрыта robots.txt)
    site = sample({H + "/blog": (200, bad.page("Блог", links=["/", "/cart/hidden"]), [])})
    plan, _ = build(site, articles=[{"id": "c", "title": "В закрытом разделе", "url": H + "/cart/hidden"}])
    assert article(plan, "c")["state"] == "ok" and article(plan, "c")["found_in_crawl"] is False


def test_no_articles_or_unknown_list_is_no_data_not_ok():
    for arts, reason in ((None, "не получен"), ([], "пока нет")):
        plan, _ = build(articles=arts)
        c = {x["id"]: x for x in plan["coverage"]}["article_no_inbound"]
        assert c["status"] == "no_data" and reason in c["reason"]
        assert plan["links"]["status"] == "ok" and plan["links"]["articles"] == []


def test_links_block_is_internal_and_failed_plan_has_none():
    from echo_api import site_plan_changes as ch

    plan, _ = build()
    assert "links" in plan and "links" not in ch.public(plan) and "baseline" not in ch.public(plan)
    assert site_plan.failed("https://a.ru", "сбой")["links"] is None


# ---- подбор страниц для ссылки -----------------------------------------------------------------------

def names(out):
    return [p["url"].replace(H, "") for p in out["pages"]]


def test_suggest_matches_title_and_h1_and_excludes_the_article():
    plan, _ = build()
    out = site_links.suggest(plan, "Как выбрать диван для гостиной", article_url=H + "/blog/vybor-divana")
    assert out["status"] == "ok"
    got = names(out)
    assert got == ["/divany", "/blog/uhod-za-divanom"]                    # статья о выборе дивана себя не предлагает
    first = out["pages"][0]
    assert first["inbound"] == 1 and first["matched"] == ["диваны", "диван"] and first["share"] == 0.33
    assert first["title"] == "Диваны в Москве с доставкой" and first["h1"] == "Купить диван"
    assert names(site_links.suggest(plan, "Статьи о мебели"))[0] == "/blog"  # совпали «статьи» и «мебели» (h1 и title)


def test_suggest_more_matched_words_beat_more_inbound_and_inbound_breaks_ties():
    site = sample({H + "/divany2": (200, bad.page("Угловые диваны для гостиной", h1="Диваны для дома", links=["/"]), []),
                   H + "/kontakty": (200, bad.page("Контакты магазина", h1="Как нас найти", links=["/", "/divany2"]), []),
                   H + "/blog": (200, bad.page("Блог магазина", h1="Статьи", links=["/", "/blog/vybor-divana", "/divany2"]), [])})
    plan, _ = build(site, articles=[])
    pages = link_pages(plan)
    assert pages["/divany2"]["inbound"] == 2 and pages["/divany"]["inbound"] == 1
    out = site_links.suggest(plan, "угловой диван в гостиную")
    assert names(out)[0] == "/divany2" and out["pages"][0]["share"] > 0.5      # больше совпавших основ
    tie = site_links.suggest(plan, "диван")
    inbound = [p["inbound"] for p in tie["pages"]]
    assert names(tie)[0] == "/divany2" and inbound == sorted(inbound, reverse=True)


def test_suggest_excludes_noindex_the_article_itself_and_pages_already_linking():
    site = sample({H + "/skrytaya": (200, bad.page("Диваны скрытая страница", links=["/"], head="<meta name=robots content=noindex>"), []),
                   bad.HOME: (200, bad.page("Мебельный магазин", h1="Главная", links=["/divany", "/blog", "/kontakty", "/skrytaya"],
                                            head="<link rel=canonical href='%s'>" % bad.HOME), [])})
    plan, _ = build(site)
    out = site_links.suggest(plan, "диван")
    got = names(out)
    assert "/skrytaya" not in got and "/blog/vybor-divana" in got   # без article_url статья обычная страница
    out = site_links.suggest(plan, "диван", article_url=H + "/blog/vybor-divana", linked_from=[H + "/blog"])
    assert "/blog/vybor-divana" not in names(out) and "/blog" not in names(out)


def test_suggest_threshold_commercial_and_geo_words_and_limit():
    plan, _ = build()
    # слова «цена», «москва» отброшены как у стратегии: остается «диван»
    assert names(site_links.suggest(plan, "диван цена москва"))[0] in ("/divany", "/blog/vybor-divana")
    # одно совпавшее слово из четырех (25%) ниже порога
    assert site_links.suggest(plan, "диван ремонт обивка перетяжка")["pages"] == []
    two = site_links.suggest(plan, "диван обивка")  # 1 из 2 = 50% проходит
    assert two["status"] == "ok" and two["pages"]
    assert len(site_links.suggest(plan, "диван магазин статьи контакты блог", limit=2)["pages"]) <= 2
    assert site_links.suggest(plan, "цена в москве")["status"] == "no_data"   # значимых слов нет
    assert site_links.suggest(plan, "")["status"] == "no_data" and site_links.suggest(plan, None)["status"] == "no_data"


def test_suggest_without_full_crawl_is_no_data_with_reason():
    plan, _ = build(max_pages=3)
    out = site_links.suggest(plan, "диван")
    assert out["status"] == "no_data" and "неполный" in out["reason"] and out["pages"] == []
    assert site_links.suggest(None, "диван")["status"] == "no_data"
    assert site_links.suggest(site_plan.failed("https://a.ru", "сбой"), "диван")["status"] == "no_data"
    legacy, _ = build()
    legacy.pop("links")
    assert site_links.suggest(legacy, "диван")["status"] == "no_data"


def test_suggest_never_offers_a_page_the_index_marks_noindex_even_if_links_list_it():
    plan = {"status": "ok", "pages": [{"url": H + "/closed", "title": "Диваны закрытая", "h1": "Диваны", "noindex": True},
                                      {"url": H + "/open", "title": "Диваны открытая", "h1": "Диваны", "noindex": False}],
            "links": {"status": "ok", "reason": None, "pages": [{"url": H + "/closed", "inbound": 9, "anchors": []},
                                                              {"url": H + "/open", "inbound": 1, "anchors": []}], "articles": []}}
    assert names(site_links.suggest(plan, "диван")) == ["/open"]


def test_public_view_strips_internal_blocks_even_without_a_baseline():
    from echo_api import site_plan_changes as ch

    plan = {"status": "ok", "links": {"status": "ok"}, "baseline": None, "items": []}
    assert ch.public(plan) == {"status": "ok", "items": []}
    assert ch.public({"status": "ok", "links": {"status": "ok"}}) == {"status": "ok"}   # неполный прогон: срез пуст, links есть


# ---- приемка «сломай» PR 1003: страница, которую не прочитали, не дает «нет ссылок» -------------------------------

import pytest  # noqa: E402

from echo_api.site_probe import ProbeError  # noqa: E402


@pytest.mark.parametrize("answer", [(500, "ошибка", []), (503, "занято", []), (408, "долго", []), ProbeError("timeout", "долго"),
                                    (403, "закрыто", []), (401, "вход", []), (200, bad.WALL, [])],
                         ids=["500", "503", "408", "timeout", "403", "401", "wall-200"])
def test_unread_source_page_gives_no_data_and_no_false_article_finding(answer):
    plan, crawl = build(sample({H + "/blog": answer}))
    assert crawl["stop"] in (None, "limited"), crawl["stop"]
    cov = {c["id"]: c for c in plan["coverage"]}
    assert plan["links"]["status"] == "no_data" and plan["links"]["articles"] == [] and plan["links"]["pages"] == []
    assert cov["article_no_inbound"]["status"] == "no_data" and not [i for i in plan["items"] if i["id"] == "article_no_inbound"]
    # то же правило у сирот и глубины (решение 982): нет данных, а не «на страницу никто не ссылается»
    assert cov["orphans"]["status"] == "no_data" and cov["deep_pages"]["status"] == "no_data"
    assert ("не прочитана" in cov["orphans"]["reason"] or "неполный" in cov["orphans"]["reason"]) and not [i for i in plan["items"] if i["id"] == "orphans"]
    assert site_links.suggest(plan, "диваны")["status"] == "no_data"


def test_missing_page_404_is_not_an_unread_page():
    plan, _ = build(sample({H + "/gone-link": (404, "нет", [])}, ), articles=ARTICLES)
    # битая ссылка: страница отвечает 404 и ссылок на самом деле не имеет; остальные ссылки считаются как обычно
    pages = dict(sample().pages)
    pages[bad.HOME] = (200, bad.page("Мебельный магазин", h1="Главная", links=["/divany", "/blog", "/kontakty", "/gone-link"],
                                     head="<link rel=canonical href='%s'>" % bad.HOME), [])
    plan, _ = build(bad.BadSite(pages))
    assert plan["links"]["status"] == "ok"
    assert {a["id"]: a["state"] for a in plan["links"]["articles"]} == {"a1": "ok", "a2": "no_inbound"}
    assert {c["id"]: c for c in plan["coverage"]}["orphans"]["status"] != "no_data"


def test_foreign_host_redirect_error_is_not_an_unread_page():
    pages = dict(sample().pages)
    pages[H + "/kontakty"] = ("redirect", "https://elsewhere.example/")
    plan, _ = build(bad.BadSite(pages))
    assert plan["links"]["status"] == "ok" or "не прочитана" not in str(plan["links"]["reason"])


def test_noindex_page_does_not_enter_the_links_block_and_a_noindex_source_is_ignored():
    pages = dict(sample().pages)
    pages[H + "/kontakty"] = (200, bad.page("Контакты магазина", h1="Как нас найти", links=["/", "/divany"],
                                            head="<meta name=robots content=noindex>"), [])
    plan, _ = build(bad.BadSite(pages))
    got = link_pages(plan)
    assert "/kontakty" not in got
    pages[H + "/kontakty"] = (200, bad.page("Контакты магазина", h1="Как нас найти", links=["/", "/divany"]), [])
    assert link_pages(build(bad.BadSite(pages))[0])["/divany"]["inbound"] == 2  # без noindex: главная и /kontakty
    assert got["/divany"]["inbound"] == 1  # noindex-страница /kontakty источником не считается


def test_links_block_limits(monkeypatch):
    monkeypatch.setattr(site_plan, "MAX_LINK_PAGES", 2)
    monkeypatch.setattr(site_plan, "MAX_ANCHORS_SHOWN", 1)
    monkeypatch.setattr(site_plan, "MAX_FROM", 1)
    pages = dict(sample().pages)
    pages[H + "/blog"] = (200, bad.page("Блог магазина", h1="Статьи о мебели", links=["/", "/blog/vybor-divana"]), [])
    pages[H + "/divany"] = (200, bad.page("Диваны в Москве с доставкой", h1="Купить диван", links=["/", "/blog/vybor-divana"]), [])
    plan, _ = build(bad.BadSite(pages))
    assert len(plan["links"]["pages"]) == 2
    art = {a["id"]: a for a in plan["links"]["articles"]}["a1"]
    assert art["inbound"] >= 2 and len(art["from"]) == 1 and len(art["anchors"]) <= 1


def test_link_to_the_address_before_a_redirect_counts_for_the_final_page():
    pages = dict(sample().pages)
    pages[H + "/old-article"] = ("redirect", H + "/blog/uhod-za-divanom")
    pages[H + "/kontakty"] = (200, bad.page("Контакты магазина", h1="Как нас найти", links=["/", "/old-article"]), [])
    plan, _ = build(bad.BadSite(pages))
    art = {a["id"]: a for a in plan["links"]["articles"]}["a2"]
    assert art["state"] == "ok" and art["inbound"] == 1
