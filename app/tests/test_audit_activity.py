"""Публикации компании для отчета продаж: даты статей, канал Telegram, PDF клиенту. Без сети."""
import itertools
import re
import time
from datetime import date
from xml.sax.saxutils import unescape

import pytest

from echo_api import audit_activity as aa
from echo_api import audit_crawl, audit_offer_pdf, audit_service, sales_audit
from echo_api.site_probe import ProbeError, Response

DAY = date(2026, 12, 25)
NUMBERS = itertools.count()


def page(published=None, status=200, url=None, **kw):
    return {"url": url or "https://a.ru/p%d" % next(NUMBERS), "status": status, "published": published, **kw}


def crawled(*pages, stop=None, **more):
    return {"status": "ok", "stop": stop, "pages": list(pages), **more}


def parsed(html, url="https://a.ru/x"):
    return audit_crawl.parse_page(url, Response(url, 200, [], html.encode(), False, [], 1))


def post(n, day, views="100"):
    mark = "" if views is None else '<span class="tgme_widget_message_views">%s</span>' % views
    return ('<div class="tgme_widget_message" data-post="lead/%d">%s<b>999</b><a><time datetime="%sT10:00:00+00:00">10:00</time></a>'
            '</div>' % (n, mark, day))


LD = '<script type="application/ld+json">%s</script>'
MICRO = '<div itemscope itemtype="https://schema.org/%s"><meta itemprop="datePublished" content="%s"></div>'
POST = "https://a.ru/blog/okna"


@pytest.mark.parametrize("url, html, day", [
    ("/x", '<meta property="article:published_time" content="2026-12-01T10:00:00+03:00">', "2026-12-01"),
    ("/x", MICRO % ("BlogPosting", "2026-12-02"), "2026-12-02"),
    ("/x", MICRO % ("Review", "2026-12-02"), None),  # отзыв о товаре
    ("/x", MICRO % ("Article", "2026-12-02") + MICRO % ("Article", "2026-12-03"), None),  # лента
    ("/x", LD % ('{"@graph":[{"@type":"WebPage","datePublished":"2020-01-01"},'
                 '{"@type":["BlogPosting"],"datePublished":"2026-12-03T00:00:00Z"}]}'), "2026-12-03"),
    ("/x", LD % '{"@type":"WebPage","datePublished":"2026-12-03"}', None),
    ("/x", LD % '[{"@type":"Article","datePublished":"2026-12-03"},{"@type":"Article","datePublished":"2026-12-04"}]', None),
    ("/x", LD % '{"@type":"Article","datePublished":5}', None),
    ("/x", LD % '[{"@type":[{"a":1},"Article"],"datePublished":"2026-12-06"}]', "2026-12-06"),
    ("/blog/okna", '<time datetime="2026-12-04T09:00">4 декабря</time>', "2026-12-04"),
    ("/blog/okna", '<time class="updated" datetime="2026-12-09">9</time><time datetime="2026-12-04">4</time>', "2026-12-04"),
    ("/blog/okna", '<time class="modified" datetime="2026-12-09">9</time>', None),
    ("/%D0%B1%D0%BB%D0%BE%D0%B3/okna", '<time datetime="2026-12-04">4</time>', "2026-12-04"),  # /блог/
    ("/blog/okna", '<time datetime="2026-12-04">4</time><time datetime="2026-12-05">5</time>', None),
    ("/blog/okna", LD % '[{"@type":"Article","datePublished":"2026-12-03"},{"@type":"Article","datePublished":"2026-12-04"}]'
     + '<time datetime="2026-12-04">4</time>', None),
    ("/blog/", '<time datetime="2026-12-04">4</time>', None),  # раздел с одной статьей
    ("/tovar", '<time datetime="2026-12-04">отзыв</time>', None),
    ("/x", '<meta property="article:published_time" content="вчера">', None),
    ("/x", "<h1>Услуги</h1>", None)])
def test_publication_date_of_a_page(url, html, day):
    assert parsed("<html><body>%s</body></html>" % html, "https://a.ru" + url)["published"] == day


@pytest.mark.parametrize("links, names", [
    (["/a", "https://t.me/Lead_Site"], ["lead_site"]), (["https://t.me/s/leadsite?before=5"], ["leadsite"]),
    (["//telegram.me/leadsite/"], ["leadsite"]),
    (["https://t.me/lead_bot", "https://t.me/ivan", "https://t.me/leadsite", "https://t.me/ivan/"], ["ivan", "leadsite"]),
    (["https://t.me/share", "https://t.me/+AbCdEf12345", "https://t.me/joinchat/AAAA"], []),
    (["https://t.me/partner/15", "tg://resolve?a=1&domain=LeadSite&post=2", "tg://resolve?domain=abcd-e", "tg://resolve?phone=79990000000"], ["leadsite", "partner"]),
    (["https://evil.ru/t.me/leadsite", "https://t.me.evil.ru/leadsite", "https://t.me/a'b--", None], []), ([], [])])
def test_channels_from_links(links, names):
    assert aa.channels_of(links) == names


@pytest.mark.parametrize("links, names", [
    (["https://vk.com/lead", "//dzen.ru/lead", "https://www.threads.net/@lead"], ["vk", "dzen", "threads"]),
    (["https://m.vk.ru/club1", "https://zen.yandex.ru/lead", "https://threads.com/@lead?x=1"], ["vk", "dzen", "threads"]),
    (["https://vk.me/lead", "https://dzen.ru/id/5f0a", "https://www.threads.net/@lead/#x"], ["vk", "dzen", "threads"]),
    *((["https://vk.com/" + x], ["vk"]) for x in ("shareholders", "apple", "photo24", "market24", "video1", "doc24", "im.okna",
                                                  "write-123", "im?sel=-123", "im?a=1&sel=-5&b=2", "market2_shop")),
    *((["https://dzen.ru/" + x], ["dzen"]) for x in ("news-okna", "help-stroy", "media/okna")),
    (["https://vkontakte.ru/lead", "https://zen.yandex.ru/media/id/5f0a"], ["vk", "dzen"]),
    (["https://vk.com/" + x for x in ("wall-1_2", "photo-1_2", "topic-1_2", "app123", "privacy", "market", "login", "feed", "away.php?to=x",
                                      "js/api/openapi.js", "video-1_2")], []),
    (["https://dzen.ru/" + x for x in ("video/watch/1", "shorts/1", "news/story/1", "search?q=x", "lead/article", "legal", "editor", "media/lead/article")], []),
    (["https://vk.com/share.php?url=x", "https://vk.com/", "https://dzen.ru/a/Zx1", "https://www.threads.net/@a/post/1",
      "https://threads.net/", "https://notvk.com/lead", "https://a.ru/vk.com/lead", "https://vk.com.evil.ru/lead", None], [])])
def test_platforms_from_links(links, names):
    assert aa.platforms_of(links) == names


@pytest.mark.parametrize("head, part", [("https://vk.com/im?", "&sel=-1#"), ("tg://resolve?", "&domain=abcd"),
                                        ("https://vk.com/", "photo1_"), ("https://dzen.ru/", "media/"), ("https://t.me/", "s/a")])
def test_long_link_is_read_fast(head, part):
    """Адрес берется с чужой страницы и разбирается в процессе API: перебор вариантов подвесил бы сервер."""
    links, started = [head + part * (300_000 // len(part)) + "\n!"], time.monotonic()
    aa.platforms_of(links)
    aa.channels_of(links)
    aa.has_invite(links)
    assert time.monotonic() - started < 1


def test_unread_part_of_the_home_page_is_not_a_missing_link():
    assert parsed("<a href='/x'>x</a><a href='https://t.me/share?url=x'>x</a>")["telegram"] == []
    for invite in ("https://t.me/+AbCdEf12345", "//t.me/joinchat/AAAA", "https://t.me/c/123/4", "tg://join?invite=AAAA"):
        assert parsed("<a href='%s'>x</a>" % invite)["telegram"] is None
    many = "".join("<a href='/%d'>x</a>" % n for n in range(audit_crawl.MAX_LINKS_PER_PAGE + 1))
    assert parsed(many)["telegram"] is None
    assert parsed("<a href='https://t.me/leadsite'>x</a>" + many)["telegram"] == ["leadsite"]


def test_articles_are_counted_by_date():
    pages = [page("2026-12-25"), page("2026-11-26"), page("2026-11-25"), page("2026-09-27"), page("2026-09-26"),
             page("2026-12-27"), page("2026-12-20", status=404), page("2026-13-45"), page()]
    assert aa.articles(crawled(*pages), DAY) == {"d30": 2, "d90": 4, "last": "2026-12-25", "dated": 5, "whole": True, "read_all": True}
    cut = aa.articles({**crawled(*pages), "stop": "cap"}, DAY)
    assert (cut["whole"], cut["read_all"]) == (False, False)  # предел 100 страниц: свежие могли остаться
    assert aa.articles(crawled(page("2026-12-20"), stop="limit"), DAY)["whole"] is False
    assert aa.articles(crawled(page()), DAY) is None  # дат нет: не узнали, а не ноль
    assert aa.articles(crawled(page("2026-12-26")), DAY)["d30"] == 1  # на востоке страны уже завтра
    assert aa.articles(crawled(page("2026-12-20", url="https://a.ru/"), page("2026-12-20")), DAY)["d30"] == 1  # главная
    plain = [page("2026-12-20", url="https://a.ru/?p=%d" % n) for n in range(5)]  # простые ссылки WordPress
    assert aa.articles(crawled(page("2026-12-20", url="https://a.ru/"), *plain), DAY)["d30"] == 5


@pytest.mark.parametrize("extra, crawl", [
    (page(url=POST), {}), (page(status=None), {}), (page(status=503), {}), (page(js_shell=True), {}),
    (page(), {"skipped_by_robots": 1}), (page(), {"links_lost": True}), (page(), {"sitemap_lost": True}), (page(), {"stop": "cap"})])
def test_number_is_a_minimum_when_something_was_not_read(extra, crawl):
    assert aa.articles(crawled(page("2020-01-01"), page()), DAY)["whole"] is True
    part = aa.articles({**crawled(page("2020-01-01"), extra), **crawl}, DAY)
    assert part["whole"] is False
    assert part["read_all"] is (extra["url"] == POST)  # страница открылась, но без даты: остальное прочитали


def test_crawl_tells_that_some_links_were_not_read():
    def run(html):
        answer = Response("https://a.ru/", 200, [("content-type", "text/html")], html.encode(), False, [], 1)
        probe = {"status": "ok", "url": "https://a.ru", "final_url": "https://a.ru/", "response": {"status": 200}}
        return audit_crawl.crawl(probe, fetch=lambda url, _limit: answer if url == "https://a.ru/" else missing(url),
                                 sleep=lambda _s: None, max_pages=2)

    def missing(url):
        return Response(url, 404, [("content-type", "text/html")], b"", False, [], 1)

    many = "".join("<a href='https://b.ru/%d'>x</a>" % n for n in range(audit_crawl.MAX_LINKS_PER_PAGE + 1))
    assert run("<p>текст</p>")["links_lost"] is False and run(many)["links_lost"] is True


def test_copies_of_one_article_are_one():
    a = "https://a.ru/blog/1"
    copies = [page("2026-12-20", url=u, canonical=c) for u, c in (
        (a, None), (a + "/", None), ("https://www.a.ru/blog/1", None), (a + "?print=1", "/blog/1"))]
    assert aa.articles(crawled(*copies), DAY)["d30"] == 1
    broken = [page("2026-12-20", url=a + str(n), canonical="https://a.ru/") for n in range(3)]
    assert aa.articles(crawled(*broken), DAY)["d30"] == 3  # canonical на главную это ошибка сайта, а не одна статья


def test_blog_goes_every_other_page_and_nothing_is_lost():
    urls = ["/", "/a", "/b", "/c", "/blog/1", "/blog/2", "/novosti/"]
    order = aa.blog_first(["https://a.ru" + u for u in urls])
    assert [u[12:] for u in order] == ["/", "/novosti/", "/a", "/blog/1", "/b", "/blog/2", "/c"]
    assert aa.blog_first([]) == []
    many = ["https://a.ru/"] + ["https://a.ru/blog/%d" % n for n in range(5)]
    assert [u[-1] for u in aa.blog_first(many)] == ["/", "0", "4", "1", "3", "2"]  # где новые, не знаем: с обоих концов
    days = {many[2]: "2026-12-01", many[3]: "2026-12-20"}
    assert [u[-1] for u in aa.blog_first(many, {"lastmod": days})] == ["/", "2", "1", "0", "4", "3"]  # сначала правленные недавно


@pytest.mark.parametrize("unread, extra, ready", [
    ([("https://a.ru/blog/1", "2026-11-23"), ("https://a.ru/tovar", "2026-11-23")], {}, True),
    ([("https://a.ru/blog/1", "2026-11-24")], {}, False), ([("https://a.ru/x", None)], {}, False),  # свежая; без даты
    ([("https://a.ru/blog/9", False)], {}, False),  # статьи нет в карте: карта могла отстать
    ([("https://a.ru/blog/page/2/", False), ("https://a.ru/news?PAGEN_1=3", False)], {}, True),
    ([("https://a.ru/kak-vybrat", False)], {}, False), ([("https://a.ru/blog/category/x/y", False)], {}, False),
    ([("https://a.ru/?p=7", False)], {}, False), ([], {"lastmod": {"https://a.ru/1": "2026-12-19"}}, False),  # дни карты застыли
    ([], {"lastmod": {"https://a.ru/1": "2026-12-20"}}, True), ([], {"lastmod": {}}, False),  # статьи нет в карте
    ([], {"sitemap_complete": False}, False), ([], {"stop": "errors"}, False), ([], {"stop": "budget"}, True)])
def test_cut_crawl_is_enough_when_nothing_fresh_is_left(unread, extra, ready):
    crawl = {**crawled(page("2026-12-20", url="https://a.ru/1")), "stop": "cap", "links_lost": True, "sitemap_complete": True, "unread": unread,
             "lastmod": {"https://a.ru/1": "2026-12-21"}}
    out = aa.articles({**crawl, **extra}, DAY)
    assert (out["whole"], out["read_all"]) == (False, ready)


def test_telegram_counts_pages_until_the_month_ends():
    asked = []

    def fetch(url):
        asked.append(url)
        if "before" not in url:
            return post(40, "2026-12-20", "1.2K") + post(41, "2026-12-25", "7")
        return post(38, "2026-11-20") + post(39, "2026-11-26", "300")

    out = aa.telegram(["lead"], DAY, fetch)
    assert asked == ["https://t.me/s/lead", "https://t.me/s/lead?before=40"]
    assert out == {"status": "ok", "channel": "lead", "d30": 3, "whole": True, "last": "2026-12-25", "views": None}


def test_telegram_range_skips_fresh_and_viral_posts():
    views = ["100", "200", "300", "400", "1M", "5"]
    days = ["2026-12-%02d" % n for n in (10, 11, 12, 13, 14, 24)]
    out = aa.telegram(["lead"], DAY, lambda _url: "".join(post(n, d, v) for n, (d, v) in enumerate(zip(days, views, strict=True), 1)))
    assert out["views"] == [200, 400] and out["d30"] == 6 and out["whole"] is True


def test_reposts_do_not_raise_the_range_and_service_records_are_not_posts():
    own = "".join(post(n, "2026-12-10", "120") for n in range(2, 8))
    mark = '<a class="tgme_widget_message_forwarded_from">Чужой канал</a><span'
    foreign = "".join(post(n, "2026-12-11", "850K").replace("<span", mark, 1) for n in range(8, 14))
    created = '<div class="tgme_widget_message service_message" data-post="lead/1"><time datetime="2026-12-01"></time></div>'
    out = aa.telegram(["lead"], DAY, lambda _url: created + foreign + own)
    assert out["views"] == [120, 120] and out["d30"] == 12 and out["whole"] is True


def test_person_first_then_the_channel():
    asked = []

    def fetch(url):
        asked.append(url)
        return post(1, "2026-12-20") if url.endswith("company_news") else "<html></html>"

    out = aa.telegram(["ivan", "company_news"], DAY, fetch)
    assert out["channel"] == "company_news" and len(asked) == 2
    assert "ivan" not in str(aa.telegram(["ivan"], DAY, fetch))
    def own_is_silent(url):
        if url.endswith("okna_msk"):
            raise ProbeError("timeout", "долго")
        return post(1, "2026-12-20")

    assert aa.telegram(["okna_msk", "web_studio"], DAY, own_is_silent) == {"status": "no_data"}
    assert aa._own_first(["studio", "ivan", "partner", "a_company"], "https://www.company.ru/") == ["a_company", "studio", "ivan"]


def test_old_posts_give_no_range():
    out = aa.telegram(["lead"], DAY, lambda _url: "".join(post(n, "2022-12-07", "4K") for n in range(1, 9)))
    assert (out["d30"], out["views"], out["last"]) == (0, None, "2022-12-07")
    for day, views in (("2026-09-26", None), ("2026-09-27", [4000, 4000])):  # граница 90 дней
        assert aa.telegram(["lead"], DAY, lambda _url, d=day: "".join(post(n, d, "4K") for n in range(1, 9)))["views"] == views


def test_post_day_is_moscow_and_an_empty_page_is_not_the_end():
    late = post(9, "2026-12-24").replace("T10:00:00", "T22:30:00")
    out = aa.telegram(["lead"], DAY, lambda url: "" if "before" in url else late)
    assert out["last"] == "2026-12-25" and (out["d30"], out["whole"]) == (1, False)


def test_telegram_says_what_it_does_not_know():
    def broken(_url):
        raise ProbeError("timeout", "долго")

    def second_fails(url):
        return broken(url) if "before" in url else post(50, "2026-12-20")

    def endless(url):
        n = int(url.partition("before=")[2] or 1000) - 1
        return post(n, "2026-12-20")

    assert aa.telegram([], DAY, broken) == {"status": "none"}
    assert aa.telegram(["lead"], DAY, broken) == {"status": "no_data"}
    assert aa.telegram(["lead"], DAY, lambda _url: "<html>Нет такого</html>") == {"status": "closed"}
    assert (aa.telegram(["lead"], DAY, second_fails)["d30"], aa.telegram(["lead"], DAY, second_fails)["whole"]) == (1, False)
    assert (aa.telegram(["lead"], DAY, endless)["d30"], aa.telegram(["lead"], DAY, endless)["whole"]) == (aa.MAX_REQUESTS, False)
    ticks = iter(range(0, 1000, 6))
    assert aa.telegram(["lead"], DAY, endless, lambda: next(ticks))["d30"] == 1  # срок вышел


def test_post_without_a_date_is_not_counted_and_page_with_an_error_is_not_read(monkeypatch):
    page_text = post(7, "2026-12-20") + '<div data-post="lead/8">без даты</div>'
    assert aa.telegram(["lead"], DAY, lambda url: "" if "before" in url else page_text)["d30"] == 1
    asked = []

    def get(self, url, limit):
        asked.append((url, limit, self.allowed_hosts, self.max_redirects))
        return Response(url, 302 if "lead" in url else 200, [], b"text", "cut" in url, [], 1)

    monkeypatch.setattr(aa.site_probe.Fetcher, "get", get)
    assert aa.default_fetch("https://t.me/s/ok") == "text" and asked == [
        ("https://t.me/s/ok", aa.LIMIT, frozenset(("t.me",)), 1)]
    for bad in ("lead", "cut"):
        with pytest.raises(ProbeError):
            aa.default_fetch("https://t.me/s/" + bad)


def test_collect_takes_the_channel_from_the_home_page():
    fetch = lambda _url: post(1, "2026-12-20")  # noqa: E731
    out = aa.collect(crawled(page(telegram=["lead"]), page("2026-12-20", telegram=["partner"])), fetch, DAY)
    assert out["telegram"]["channel"] == "lead" and out["articles"]["d30"] == 1
    assert aa.collect(crawled(page(telegram=[])), fetch, DAY)["telegram"] == {"status": "none"}
    for bad in ({"status": "no_data"}, crawled(), crawled(page(status=500, telegram=["lead"])), crawled(page(telegram=None))):
        assert aa.collect(bad, fetch, DAY)["telegram"] == {"status": "unread"}


def test_cut_crawl_is_marked_only_when_dated_articles_may_be_left():
    def marked(*pages, **crawl):
        return aa.collect(crawled(*pages, **crawl), None, DAY).get("site_cut")

    assert marked(page(), stop="limit") is True
    assert marked(page(), page("2026-12-20"), stop="limit") is None  # статьи видны: об этом говорит articles.whole
    assert marked(page()) is None
    assert [marked(page(), **{k: 1}) for k in ("skipped_by_robots", "links_lost", "sitemap_lost")] == [True] * 3
    assert marked(page(), stop="cap", sitemap_complete=True, unread=[]) is None  # по карте свежего не осталось


def test_offer_says_that_the_site_was_cut(draw):
    assert "могли остаться среди непрочитанных" in draw(None, site_cut=True)


def test_missing_platform_is_said_only_after_the_whole_home_page():
    def places(html):
        return aa.collect(crawled({**parsed(html), "url": "https://a.ru/"}), None, DAY, lambda *_a: {"status": "no_key"})["platforms"]

    link = "<a href='https://vk.com/lead'>x</a>"
    many = "".join("<a href='/%d'>x</a>" % n for n in range(audit_crawl.MAX_LINKS_PER_PAGE + 1))
    assert places(link) == {"vk": True, "dzen": False, "threads": False}
    for bad in ({"status": 403}, {"response_class": "blocked"}):
        out = aa.collect(crawled({**parsed(link), "url": "https://a.ru/", **bad}), None, DAY)
        assert set(out["platforms"].values()) == {None} and out["telegram"] == {"status": "unread"}
    cut = audit_crawl.parse_page("https://a.ru/", Response("https://a.ru/", 200, [], link.encode(), True, [], 1))
    assert (cut["links_whole"], cut["telegram"], cut["platforms"]) == (False, None, ["vk"])
    shell = parsed('<div id="root"></div><script src="/a.js"></script>')
    assert shell["js_shell"] is True and (shell["links_whole"], shell["telegram"]) == (False, None)
    assert places(link + many) == {"vk": True, "dzen": None, "threads": None}


@pytest.mark.parametrize("links, names", [
    (["https://vk.com/Lead?from=site", "https://m.vk.com/lead/", "https://vk.com/wall-1_2", "https://t.me/lead"], ["lead"]),
    (["https://vk.com/write-123", "https://vk.com/im?a=1&sel=-45", "https://vk.com/club7"], ["club123", "club45", "club7"]),
    ([None, "https://vk.com/share?url=1", "https://dzen.ru/lead", "https://vk.com/id5", "https://vk.com/write5", "https://vk.com/blog"], []),
])
def test_community_names_from_links(links, names):
    assert aa.vk_names(links) == names


def test_vk_goes_to_the_next_link_only_when_the_first_is_not_a_community():
    def read(answers):
        return lambda name, day, window, zone, _until: {"status": answers[name], "asked": (name, day, window, zone)}

    home = {**parsed("<a href='https://vk.com/studio'>x</a><a href='https://vk.com/ivanov'>x</a><a href='https://vk.com/lead_ru'>x</a>"),
            "url": "https://lead.ru/"}

    def vk(answers, page_=home):
        return aa.collect(crawled(page_), None, DAY, read(answers))["vk"]

    assert vk({"lead_ru": "ok"}) == {"status": "ok", "asked": ("lead_ru", DAY, 30, aa.MSK)}  # похожее на домен первым
    assert vk({"lead_ru": "not_group", "studio": "ok"})["asked"][0] == "studio"
    noisy = lambda name, *_a: {"status": "not_group"} if name == "lead_ru" else {"status": "ok", "quiet": True}  # noqa: E731
    assert aa.collect(crawled(home), None, DAY, noisy)["vk"]["quiet"] is False  # не первая ссылка: вдруг студия
    for own in ("no_data", "closed"):  # чужое вместо своего не ставим
        assert vk({"lead_ru": own})["asked"][0] == "lead_ru"
    assert vk({}) == {"status": "no_data"}  # сбой чтения не стирает статьи и Telegram
    assert vk({}, {**parsed("<p>x</p>"), "url": "https://lead.ru/"}) == {"status": "none"}
    assert vk({}, {**home, "status": 503}) == {"status": "unread"}


def test_crawl_with_publications_survives_a_failure(monkeypatch):
    assert sales_audit._StaffProber(audit_service.get_prober())._crawler is audit_service.get_prober().staff_crawl
    assert sales_audit._StaffProber(lambda _url: {}).crawl is None  # проба без обхода так и остается без него
    seen = {}
    monkeypatch.setattr(audit_crawl, "crawl", lambda result, **kw: seen.update(kw) or crawled(page(telegram=[])))
    assert audit_service.run_crawl({})["activity"] == {"articles": None, "telegram": {"status": "none"},
                                                             "platforms": dict.fromkeys(("vk", "dzen", "threads")),
                                                             "vk": {"status": "unread"}}
    assert seen["order"] is aa.blog_first and seen["dates"] is True
    monkeypatch.setattr(audit_crawl, "crawl", lambda _r, **kw: seen.update(kw) or {**crawled(page()), "unread": [("u", None)], "lastmod": {}})
    assert not {"unread", "lastmod"} & set(audit_service.run_crawl({}))  # тысячи адресов в базу не кладем
    monkeypatch.setattr(aa, "collect", lambda _crawl, **_kw: 1 / 0)
    assert audit_service.run_crawl({})["activity"] is None


# ---------------------------------------------------------------- PDF клиенту

ARTICLES = {"d30": 2, "d90": 5, "last": "2026-12-20", "dated": 9, "whole": True}
CHANNEL = {"status": "ok", "channel": "lead", "d30": 1, "whole": True, "last": "2026-12-22", "views": [150, 260]}


@pytest.fixture
def draw(monkeypatch):
    seen, real = [], audit_offer_pdf.Paragraph

    def paragraph(value, style):
        seen.append(unescape(re.sub(r"</?(b|font)( color=.#[0-9a-f]+.)?>", "", value)))
        return real(value, style)

    monkeypatch.setattr(audit_offer_pdf, "Paragraph", paragraph)
    monkeypatch.setattr(audit_offer_pdf.base, "Paragraph", paragraph)

    def run(articles=ARTICLES, telegram=CHANNEL, checked=40, counts=None, host="a.ru", platforms=None, vk=None, **more):
        seen.clear()
        activity = {"articles": articles, "telegram": telegram, **({"platforms": platforms} if platforms else {}), "vk": vk or {"status": "none"}, **more}
        assert audit_offer_pdf.render(host, "2026-12-24T10:00:00Z", activity, counts or {"errors": 2, "warnings": 3},
                                      checked)[:5] == b"%PDF-"
        out = " ".join(seen)
        assert "ё" not in out and "не обещаем" in out
        return out
    return run


def test_offer_compares_now_and_with_us(draw):
    out = draw()
    assert "Мы нашли немного ваших публикаций" in out and "Посты во ВКонтакте, Дзене и Threads мы не считали" in out
    assert "Последняя: 20.12.2026" in out and "@lead" in out
    assert "+90 публикаций" in out and "+30 статей" in out and out.count("+30 анонсов") == 2 and "до 30" not in out and "до 90" not in out and "4 500 – 7 800 просмотров в месяц" in out and "а не обещание" in out
    assert "видов ошибок 2, предупреждений 3" in out and "Мест в поиске и ответов нейросетей в этом файле нет" in out


@pytest.mark.parametrize("telegram, words", [
    ({"status": "none"}, "нет ссылки на канал"), ({"status": "closed"}, "открытых постов нет"),
    ({"status": "no_data"}, "Telegram не ответил"), ({"status": "unread"}, "проверить не удалось")])
def test_offer_does_not_call_unknown_a_zero(draw, telegram, words):
    out = draw(None, telegram, checked=0)
    lost = telegram["status"] in ("no_data", "unread")
    head = "Публикации посчитать не удалось" if lost else "Ваших публикаций мы не увидели"
    assert words in out and head in out and "Не удалось узнать" in out
    assert "Вилку охвата не считаем" in out and "Мы нашли немного" not in out and "проверить не удалось" in out


def test_offer_is_careful_when_not_everything_was_read(draw):
    part = {**ARTICLES, "d30": 0, "d90": 4, "whole": False}
    out = draw(part)
    assert "Мы увидели не все ваши публикации" in out and "прочитали не все страницы сайта" in out
    assert "Не меньше 4" in out and "Не нашли" in out
    assert "Среди 40 проверенных страниц" in out
    assert "Не меньше 1" in draw(telegram={**CHANNEL, "whole": False})
    assert "Мы нашли немного" in draw(telegram={"status": "none"})
    assert "Мы нашли немного" in draw(telegram={**CHANNEL, "whole": False})
    assert "Вилку охвата не считаем" in draw(telegram={**CHANNEL, "views": None})
    whole = draw({**ARTICLES, "d30": 0, "d90": 0}, {**CHANNEL, "d30": 0})
    assert "Не нашли Статей с датой" in whole and whole.count("Не нашли") == 2  # статей без даты не видно: не ноль
    same = draw(telegram={**CHANNEL, "views": [100, 100]})
    assert "Около 3 000 просмотров" in same and "набирал около 100 просмотров" in same


def test_offer_shows_every_platform(draw, monkeypatch):
    out = draw(platforms={"vk": True, "dzen": False, "threads": None})
    assert out.count("Обсудим отдельно") == 2 and "Ссылка есть, записи не считали" in out and "Ссылка есть" in draw(platforms={"dzen": True}) and "На главной не нашли" in out
    assert out.count("Не удалось узнать") == 1
    assert draw().count("Не удалось узнать") == 3  # отчет без площадок


def test_offer_praises_an_active_company(draw):
    out = draw({**ARTICLES, "d30": 7})
    assert "это можно усилить" in out and "немного" not in out
    assert "немного" in draw({**ARTICLES, "d30": 6})
    assert "ошибок не нашли" not in draw(counts={"errors": 0, "warnings": 1})
    assert "ошибок не нашли" in draw(counts={"errors": 0, "warnings": 0})


def test_offer_survives_foreign_host(draw):
    assert "<b>" in draw(host="<b>&a.ru")


@pytest.mark.parametrize("vk, linked, said, not_said", [
    ({"status": "ok", "d30": 0, "whole": True, "quiet": True, "name": "lead", "last": "2026-02-03", "members": 1250}, True,
     ["Площадки у вас есть, но не все работают", "Во ВКонтакте (vk.com/lead) последняя запись от имени сообщества была 03.02.2026", "Остальное обновляется: статьи на сайте, Telegram.", "vk.com/lead, записей от имени сообщества: нет, последняя 03.02.2026. Подписчиков: 1 250"], []),
    ({"status": "ok", "d30": 0, "whole": True, "quiet": True, "name": "lead", "last": None, "members": None}, True, ["Во ВКонтакте (vk.com/lead) записей от имени сообщества нет."], ["Подписчиков", "совсем", "она молчит", "статья в день"]),
    ({"status": "ok", "d30": 0, "whole": True, "quiet": False, "name": "lead", "last": None, "members": None}, True,
     ["vk.com/lead, записей от имени сообщества: нет"], ["не все работают", "тишину"]),
    ({"status": "ok", "d30": 2, "whole": True, "name": "lead", "last": "2026-12-20", "members": 5}, True, ["2, последняя 20.12.2026", "Посты в Дзене и Threads мы не считали"], ["не все работают"]),
    ({"status": "ok", "d30": 0, "whole": False, "name": "lead", "last": "2026-02-03", "members": 5}, True, ["vk.com/lead, записей от имени сообщества: не нашли, последняя"], ["не все работают"]),
    ({"status": "no_key"}, True, ["Ссылка есть, записи не считали"], ["не все работают"]),
    ({"status": "not_group"}, True, ["сообщества по ней не нашли"], []),
    ({"status": "closed", "name": "lead"}, True, ["записи закрыты"], []),
    ({"status": "deleted", "name": "lead"}, True, ["сообщество удалено или заблокировано"], ["записи закрыты"]),
    ({"status": "none"}, False, ["ВКонтакте На главной не нашли", "во ВКонтакте, Дзене и Threads мы не считали"], []),
    ({"status": "unread"}, None, ["Не удалось узнать"], []),
])
def test_client_file_says_what_is_in_the_community(draw, vk, linked, said, not_said):
    text = draw(platforms={"vk": linked, "dzen": False, "threads": False}, vk=vk)
    assert all(x in text for x in said) and not any(x in text for x in not_said), text


def test_silent_channel_is_not_the_whole_company(draw):
    vk = {"status": "ok", "d30": 0, "whole": True, "quiet": True, "name": "lead", "last": None, "members": None}
    busy = draw(articles={**ARTICLES, "d30": 28}, telegram={**CHANNEL, "d30": 30}, vk=vk)
    assert "Остальное обновляется: статьи на сайте, Telegram." in busy and "В тарифе на 30 статей" in busy
    quiet = draw(articles={**ARTICLES, "d30": 0}, telegram={**CHANNEL, "d30": 0, "whole": True}, vk=vk)
    assert "не все работают" in quiet and "Остальное обновляется" not in quiet


@pytest.mark.parametrize("site, whole, channel, vk_posts, busy", [
    (5, True, 0, 31, "За 30 дней записей во ВКонтакте (vk.com/lead): 31, статей с датой на сайте: 5."),
    (5, False, 0, 31, "статей с датой на сайте: не меньше 5."),
    (0, True, 0, 8, "статей с датой на сайте: не нашли."), (0, False, 0, 8, None),
    (10, True, 0, 30, "статей с датой на сайте: 10."), (10, True, 0, 29, None), (11, True, 0, 90, None),
    (5, True, 20, 31, "записей в Telegram: 20, записей во ВКонтакте (vk.com/lead): 31"), (1, True, 7, 0, None),
])
def test_busy_channel_needs_articles(draw, site, whole, channel, vk_posts, busy):
    """Канал живой: «30 постов» ему не новость, говорим о статьях. Прочитали не все: число «не меньше»."""
    vk = {"status": "ok", "d30": vk_posts, "whole": True, "quiet": False, "name": "lead", "last": "2026-12-24", "members": 5}
    telegram = {**CHANNEL, "d30": channel} if channel else {"status": "none"}
    partly = {**ARTICLES, "d30": site, "whole": False}  # обход оборван или прежний отчет без read_all
    assert "нашли мало" not in draw(articles=partly, telegram=telegram, vk=vk)
    out = draw(articles={**ARTICLES, "d30": site, "whole": whole, "read_all": True}, telegram=telegram, vk=vk)
    assert ("свежих статей на сайте нашли мало" in out) is bool(busy) and (busy or "") in out, out
    assert ("Записей во ВКонтакте за 30 дней" in out) is (not channel)
    assert "нашли мало" not in draw(articles=None, telegram=telegram, vk=vk)  # дат нет: не знаем


def test_visitors_do_not_spend_the_whole_vk_key(db, monkeypatch):
    """Ключ один с постами клиентов, а форма открыта всем: сверх предела посетителю ВКонтакте не читаем, сотруднику читаем."""
    asked = []
    monkeypatch.setattr(audit_service, "LIMIT_VK", ((86400, 2),))
    monkeypatch.setattr(audit_service.vk_reader, "activity", lambda *a: asked.append(a[0]) or {"status": "not_group"})
    monkeypatch.setattr(audit_crawl, "crawl", lambda _r, **_kw: crawled({**page(), "vk": ["shop"]}))
    got = [audit_service.run_crawl({})["activity"]["vk"]["status"] for _ in range(4)]
    assert got == ["not_group", "not_group", "no_data", "no_data"] and len(asked) == 2
    assert audit_service.get_prober().staff_crawl({})["activity"]["vk"]["status"] == "not_group"
