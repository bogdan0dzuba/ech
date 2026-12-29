"""Проверки страниц, GEO, оценки и сводка бесплатного аудита (контракт v2, Issue 200)."""
import json

from echo_api import audit_checks as ac
from echo_api import audit_pages as ap

PROBE = {
    "checked_at": "2026-12-11T10:00:00Z", "status": "ok", "url": "https://shop.ru",
    "response": {"status": 200, "redirects": [], "elapsed_ms": 400}, "engine": {"value": "wordpress"},
    "metrika": {"status": "found", "ids": ["1234567"]}, "noindex": {"status": "ok", "noindex": False, "reasons": []},
    "https": {"status": "ok", "final_https": True, "http_redirects_to_https": True},
    "robots": {"status": "ok", "exists": True, "blocks_all": False, "blocks_yandex": False, "sitemaps": []},
    "sitemap": {"status": "ok", "exists": True},
}


def pg(n, **kw):
    base = {"url": "https://shop.ru/p%d" % n, "status": 200, "elapsed_ms": 300, "truncated": False,
            "title": "Заголовок страницы номер %d" % n, "description": "Описание страницы " + "с текстом " * 8 + str(n),
            "h1": 1, "h1_text": "h", "h2": 2, "canonical": "/p%d" % n, "noindex": False, "viewport": True, "imgs": 2,
            "imgs_no_alt": 0, "words": 300, "ld_types": ["Organization"], "microdata": False, "contacts": True}
    base.update(kw)
    return base


def crawl_of(pages, **kw):
    return dict({"status": "ok", "pages": pages, "found": len(pages), "stop": None,
                 "robots": {"status": "ok", "exists": True, "ai": {"blocked": []}}}, **kw)


def test_fourteen_page_checks_each_detect_their_problem():
    assert len(ap.PAGE_CHECKS) == 14
    bad = [pg(1, status=500), pg(2, noindex=True), pg(3, title=None), pg(4, title="Кратко"), pg(5, title="Дубль страницы"),
           pg(6, title="Дубль страницы"), pg(7, description=None), pg(8, description="Коротко"), pg(9, h1=0),
           pg(10, h1=2), pg(11, canonical=None), pg(12, imgs_no_alt=3), pg(13, viewport=False), pg(14, elapsed_ms=9000),
           pg(15, words=20)]
    issues = {i["id"]: i for i in ap.analyze(bad)}
    assert set(issues) == set(ap.PAGE_CHECK_IDS)
    assert all(i["count"] >= 1 and i["pages"] for i in issues.values())
    assert issues["title_duplicate"]["count"] == 2 and issues["page_status"]["pages"] == ["/p1"]
    # страница с ошибкой не считается в проверках содержимого (нет данных, не «нет заголовка»)
    assert issues["title_missing"]["count"] == 1 and issues["title_missing"]["of"] < len(bad)
    sev = [ap.SEV_RANK[i["severity"]] for i in ap.analyze(bad)]
    assert sev == sorted(sev)  # ошибки первыми


def test_clean_pages_have_no_issues_and_no_data_pages_are_skipped():
    assert ap.analyze([pg(n) for n in range(5)]) == []
    assert ap.with_data([{"url": "u", "status": None, "error": "timeout"}, pg(1)]) == [pg(1)]


def test_pages_block_and_views_hide_urls_and_hidden_pages_from_preview():
    pages = [pg(n) for n in range(30)]
    pages[25]["title"] = None  # проблема только за пределами первых 10 страниц
    pages[3]["h1"] = 0
    block = ap.build_pages(crawl_of(pages, found=120, stop="cap"))
    assert block["checked"] == 30 and block["found"] == 120
    pv = ap.pages_view(block, False)
    assert pv["scope"] == "first_10" and pv["checked"] == 10 and pv["total"] == 30
    assert [i["id"] for i in pv["issues"]] == ["h1_missing"]  # проблема страницы 26 в открытой части не видна
    text = json.dumps(pv, ensure_ascii=False)
    assert "/p3" not in text and "/p25" not in text and "fix" not in text and "pages" not in " ".join(pv["issues"][0])
    fv = ap.pages_view(block, True)
    assert fv["scope"] == "all" and fv["checked"] == 30 and {i["id"] for i in fv["issues"]} == {"h1_missing", "title_missing"}
    assert fv["issues"][0]["pages"] and fv["issues"][0]["fix"]
    small = ap.pages_view(ap.build_pages(crawl_of([pg(1), pg(2)])), False)
    assert small["scope"] == "all" and small["checked"] == 2 and small["total"] == 2
    assert ap.pages_view(None, True) is None and ap.build_pages(None) is None


def test_failed_crawl_is_no_data_not_clean():
    block = ap.build_pages({"status": "no_data", "reason": "главная не открылась", "pages": []})
    assert block["status"] == "no_data" and block["checked"] == 0 and block["issues"] == []
    assert ap.pages_view(block, True)["reason"] == "главная не открылась"


def test_geo_checks_are_facts_with_honest_no_data():
    s = ac.build(PROBE, crawl=crawl_of([pg(0, words=300), pg(1)]))
    geo = {c["id"]: c for c in s["checks"] if c["group"] == "geo"}
    assert set(geo) == {"geo_ai_bots", "geo_text_in_html", "geo_structured_data", "geo_structure", "geo_contacts"}
    assert all(c["status"] == "ok" for c in geo.values())
    bad = crawl_of([pg(0, words=10, ld_types=[], contacts=False, h1=0, h2=0), pg(1, h1=0, h2=0, contacts=False)],
                   robots={"status": "ok", "exists": True, "ai": {"blocked": ["oai-searchbot", "yandexadditional"], "training": ["gptbot"]}})
    g2 = {c["id"]: c for c in ac.build(PROBE, crawl=bad)["checks"] if c["group"] == "geo"}
    assert all(c["status"] == "problem" for c in g2.values())
    assert g2["geo_ai_bots"]["summary"].endswith("ChatGPT, Алиса") and "oai-searchbot" in g2["geo_ai_bots"]["fix"] and g2["geo_ai_bots"]["severity"] == "warning"
    assert "llms" not in json.dumps(g2).lower()  # llms.txt не инструмент продвижения, не проверяем
    none = ac.build(PROBE, crawl={"status": "no_data", "reason": "сайт закрыт от бота", "pages": []})
    assert all(c["status"] == "no_data" for c in none["checks"] if c["group"] == "geo")
    assert ac.build(PROBE)["pages"] is None and not [c for c in ac.build(PROBE)["checks"] if c["group"] == "geo"]
    for words, status in ((300, "ok"), (10, "no_data")):  # в прочитанном начале большой главной текста уже хватает или нет
        cut = crawl_of([pg(0, truncated=True, words=words)])
        assert next(c for c in ac.build(PROBE, crawl=cut)["checks"] if c["id"] == "geo_text_in_html")["status"] == status


def test_scores_explain_composition_and_refuse_without_data():
    clean = ac.build(PROBE, crawl=crawl_of([pg(n) for n in range(5)]))
    sm = ac.summary(clean, True)
    assert sm["scores"]["seo"]["value"] == 100 and sm["scores"]["geo"]["value"] == 100 and sm["final"] is True
    assert sm["scores"]["seo"]["basis"] == "site+pages" and sm["scores"]["seo"]["explain"]
    assert "не оценка Google или Яндекса" in sm["note"]
    broken = ac.build(dict(PROBE, noindex={"status": "ok", "noindex": True}), crawl=crawl_of([pg(n, title=None) for n in range(5)]))
    low = ac.summary(broken, True)
    assert low["scores"]["seo"]["value"] < 80 and low["counts"]["errors"] >= 2
    assert ac.summary(ac.build(PROBE), True)["scores"]["geo"]["value"] is None  # GEO без обхода: нет данных
    dead = ac.build({"status": "unavailable", "reason": "dns", "reason_code": "dns"}, crawl={"status": "no_data", "pages": []})
    d = ac.summary(dead, True)
    assert d["scores"]["seo"]["value"] is None and d["scores"]["geo"]["value"] is None  # недоступный сайт не дает «100»
    assert d["counts"]["errors"] == 0 and d["top_problems"] == []
    first = ac.summary(ac.build(PROBE, final=False), False)
    assert first["final"] is False and first["scores"]["seo"]["basis"] == "site"


def test_preview_summary_does_not_reveal_hidden_checks():
    s = ac.build(dict(PROBE, noindex={"status": "ok", "noindex": True}, sitemap={"status": "ok", "exists": False},
                      https={"status": "ok", "final_https": False}),
                 crawl=crawl_of([pg(n, imgs_no_alt=1) for n in range(40)]))
    shown = set(s["preview_ids"])
    top = ac.summary(s, False)["top_problems"]
    assert top and all(t["id"] in shown or t["id"] in ap.PAGE_CHECK_IDS for t in top) and len(top) <= 3
    page_view = ac.pages(s, False)
    assert page_view["scope"] == "first_10" and all("pages" not in i for i in page_view["issues"])


def test_noindex_outside_the_sitemap_is_a_notice_without_penalty():
    """Вход и согласия закрыты нарочно и в карте не числятся: справка. Страница из карты или неизвестная карта: предупреждение."""
    def one(*pages):
        rest = [pg(n, in_sitemap=True) for n in range(20, 30)]
        return next(i for i in ap.analyze([*pages, *rest]) if i["id"] == "page_noindex")

    notice = one(pg(1, noindex=True, in_sitemap=False), pg(2, noindex=True, in_sitemap=False), pg(3, in_sitemap=True))
    assert notice["severity"] == "info" and notice["count"] == 2 and notice["title"] == ap.NOINDEX_UNLISTED_TITLE
    assert one(pg(1, noindex=True, in_sitemap=True))["severity"] == "warning"
    assert one(pg(1, noindex=True, in_sitemap=False), pg(2, noindex=True, in_sitemap=True))["severity"] == "warning"
    assert one(pg(1, noindex=True, in_sitemap=True), pg(2, noindex=True, in_sitemap=False))["severity"] == "warning"
    assert one(pg(1, noindex=True))["severity"] == "warning"  # карта не прочитана: намерение неизвестно
    # другие пункты на странице вне карты остаются собой и снижают оценку, в том числе справки
    other = ac.build(PROBE, crawl=crawl_of([pg(0, in_sitemap=True), pg(1, canonical=None, title=None, in_sitemap=False)]))
    assert {i["id"]: i["severity"] for i in other["pages"]["issues"]} == {"title_missing": "error", "canonical_missing": "info"}
    assert ac.summary(other, True)["scores"]["seo"]["value"] == 90

    for in_sitemap, value, warnings, top in ((False, 100, 0, []), (True, 97, 1, ["page_noindex"])):
        rest = [pg(n, in_sitemap=True) for n in range(2, 8)]
        report = ac.build(PROBE, crawl=crawl_of([pg(0, in_sitemap=True), pg(1, noindex=True, in_sitemap=in_sitemap), *rest]))
        summary = ac.summary(report, True)
        assert summary["scores"]["seo"]["value"] == value, in_sitemap
        assert summary["counts"]["warnings"] == warnings
        assert [t["id"] for t in summary["top_problems"]] == top


def test_missing_h1_on_a_partly_read_page_is_no_data():
    def ids(**kw):
        return [i["id"] for i in ap.analyze([pg(1, **kw)])]

    assert ids(h1=0, truncated=True) == []
    assert ids(h1=0) == ["h1_missing"]
    assert ids(h1=2, truncated=True) == ["h1_multiple"]
    assert ids(h1=0, js_shell=True) == [] and "h1_missing" not in ids(h1=0, status=404)
    # найденный h1 на обрезанной странице это данные: страница входит в число проверенных
    assert ap.analyze([pg(1, h1=0), pg(2, truncated=True)])[0]["of"] == 2


def test_many_closed_pages_outside_the_sitemap_stay_a_warning():
    """Плагины убирают noindex из карты сами: закрыто больше четверти сайта, значит это не служебные страницы."""
    def severity(closed, total):
        pages = [pg(n, noindex=n < closed, in_sitemap=n >= closed) for n in range(total)]
        return next(i["severity"] for i in ap.analyze(pages) if i["id"] == "page_noindex")

    assert severity(2, 8) == "info" and severity(3, 8) == "warning" and severity(99, 100) == "warning"


def test_noindex_is_decided_once_for_the_whole_crawl():
    """Открытая часть (первые 10) говорит то же, что полный отчет; остановленный обход справки не дает."""
    closed = [pg(n, noindex=True, in_sitemap=False) for n in range(3)]
    listed = [pg(n, in_sitemap=True) for n in range(3, 22)]

    def severities(stop=None, pages=(*closed, *listed)):
        block = ap.build_pages(crawl_of(list(pages), stop=stop))
        return [[i["severity"] for i in part if i["id"] == "page_noindex"] for part in (block["issues"], block["first"]["issues"])]

    assert severities() == [["info"], ["info"]]
    assert severities(stop="cap") == [["warning"], ["warning"]]
    # в первых десяти закрытые только вне карты, дальше закрытая из карты: предупреждение в обеих частях
    assert severities(pages=(*closed, *listed, pg(30, noindex=True, in_sitemap=True))) == [["warning"], ["warning"]]
    report = ac.build(PROBE, crawl=crawl_of([*closed, *listed]))
    assert "page_noindex" not in [t["id"] for t in ac.summary(report, False)["top_problems"]]

