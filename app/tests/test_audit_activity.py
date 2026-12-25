"""Публикации компании для отчета продаж: даты статей, канал Telegram, PDF клиенту. Без сети."""
import re
from datetime import date
from xml.sax.saxutils import unescape

import pytest

from echo_api import audit_activity as aa
from echo_api import audit_crawl, audit_offer_pdf, audit_service, sales_audit
from echo_api.site_probe import ProbeError, Response

DAY = date(2026, 12, 25)


def page(published=None, status=200, **kw):
    return {"url": "https://a.ru/x", "status": status, "published": published, **kw}


def crawled(*pages, stop=None):
    return {"status": "ok", "stop": stop, "pages": list(pages)}


def parsed(html):
    return audit_crawl.parse_page("https://a.ru/x", Response("https://a.ru/x", 200, [], html.encode(), False, [], 1))


def post(n, day, views="100"):
    mark = "" if views is None else '<span class="tgme_widget_message_views">%s</span>' % views
    return ('<div class="tgme_widget_message" data-post="lead/%d">%s<b>999</b><a><time datetime="%sT10:00:00+00:00">10:00</time></a>'
            '</div>' % (n, mark, day))


@pytest.mark.parametrize("html, day", [
    ('<meta property="article:published_time" content="2026-12-01T10:00:00+03:00">', "2026-12-01"),
    ('<time itemprop="datePublished" datetime="2026-12-02">2 декабря</time>', "2026-12-02"),
    ('<script type="application/ld+json">{"@graph":[{"@type":"WebPage","datePublished":"2020-01-01"},'
     '{"@type":["BlogPosting"],"datePublished":"2026-12-03T00:00:00Z"}]}</script>', "2026-12-03"),
    ('<script type="application/ld+json">{"@type":"WebPage","datePublished":"2026-12-03"}</script>', None),
    ('<time datetime="2026-12-04T09:00">4 декабря</time>', "2026-12-04"),
    ('<time datetime="2026-12-04">4</time><time datetime="2026-12-05">5</time>', None),  # список статей
    ('<meta property="article:published_time" content="вчера">', None),
    ('<script type="application/ld+json">{"@type":"Article","datePublished":5}</script>', None),
    ('<script type="application/ld+json">[{"@type":[{"a":1},"Article"],"datePublished":"2026-12-06"}]</script>',
     "2026-12-06"),
    ("<h1>Услуги</h1>", None)])
def test_publication_date_of_a_page(html, day):
    assert parsed("<html><body>%s</body></html>" % html)["published"] == day


@pytest.mark.parametrize("links, name", [
    (["/a", "https://t.me/Lead_Site"], "lead_site"), (["https://t.me/s/leadsite?before=5"], "leadsite"),
    (["//telegram.me/leadsite/"], "leadsite"), (["https://t.me/lead_bot", "https://t.me/leadsite"], "leadsite"),
    (["https://t.me/share", "https://t.me/+AbCdEf12345", "https://t.me/joinchat/AAAA", "https://t.me/leadsite/15"], None),
    (["https://evil.ru/t.me/leadsite", "https://t.me.evil.ru/leadsite", "https://t.me/a'b--", None], None), ([], None)])
def test_channel_from_links(links, name):
    assert aa.channel_of(links) == name


def test_articles_are_counted_by_date():
    pages = [page("2026-12-25"), page("2026-11-26"), page("2026-11-25"), page("2026-09-27"), page("2026-09-26"),
             page("2027-01-01"), page("2026-12-20", status=404), page("2026-13-45"), page()]
    assert aa.articles(crawled(*pages), DAY) == {"d30": 2, "d90": 4, "last": "2026-12-25", "dated": 5, "whole": True}
    assert aa.articles(crawled(page("2026-12-20"), stop="limit"), DAY)["whole"] is False
    assert aa.articles(crawled(page()), DAY) is None  # дат нет: не узнали, а не ноль


def test_blog_goes_every_other_page_and_nothing_is_lost():
    urls = ["/", "/a", "/b", "/c", "/blog/1", "/blog/2", "/novosti/"]
    order = aa.blog_first(["https://a.ru" + u for u in urls])
    assert [u[12:] for u in order] == ["/", "/blog/1", "/a", "/blog/2", "/b", "/novosti/", "/c"]
    assert aa.blog_first([]) == []


def test_telegram_counts_pages_until_the_month_ends():
    asked = []

    def fetch(url):
        asked.append(url)
        if "before" not in url:
            return post(40, "2026-12-20", "1.2K") + post(41, "2026-12-25", "7")
        return post(38, "2026-11-20") + post(39, "2026-11-26", "300")

    out = aa.telegram("lead", DAY, fetch)
    assert asked == ["https://t.me/s/lead", "https://t.me/s/lead?before=40"]
    assert out == {"status": "ok", "channel": "lead", "d30": 3, "whole": True, "last": "2026-12-25", "views": None}


def test_telegram_range_skips_fresh_and_viral_posts():
    views = ["100", "200", "300", "400", "1M", "5"]
    days = ["2026-12-%02d" % n for n in (10, 11, 12, 13, 14, 24)]
    out = aa.telegram("lead", DAY, lambda _url: "".join(post(n, d, v) for n, (d, v) in enumerate(zip(days, views, strict=True), 1)))
    assert out["views"] == [200, 400] and out["d30"] == 6 and out["whole"] is True


def test_telegram_says_what_it_does_not_know():
    def broken(_url):
        raise ProbeError("timeout", "долго")

    def second_fails(url):
        return broken(url) if "before" in url else post(50, "2026-12-20")

    def endless(url):
        n = int(url.partition("before=")[2] or 1000) - 1
        return post(n, "2026-12-20")

    assert aa.telegram(None, DAY, broken) == {"status": "none"}
    assert aa.telegram("lead", DAY, broken) == {"status": "no_data", "channel": "lead"}
    assert aa.telegram("lead", DAY, lambda _url: "<html>Нет такого</html>") == {"status": "closed", "channel": "lead"}
    assert (aa.telegram("lead", DAY, second_fails)["d30"], aa.telegram("lead", DAY, second_fails)["whole"]) == (1, False)
    assert (aa.telegram("lead", DAY, endless)["d30"], aa.telegram("lead", DAY, endless)["whole"]) == (aa.MAX_REQUESTS, False)
    ticks = iter(range(0, 1000, 6))
    assert aa.telegram("lead", DAY, endless, lambda: next(ticks))["d30"] == 1  # срок вышел


def test_post_without_a_date_is_not_counted_and_page_with_an_error_is_not_read(monkeypatch):
    page_text = post(7, "2026-12-20") + '<div data-post="lead/8">без даты</div>'
    assert aa.telegram("lead", DAY, lambda url: "" if "before" in url else page_text)["d30"] == 1
    asked = []

    def get(self, url, limit):
        asked.append((url, limit, self.allowed_hosts, self.deadline is not None))
        return Response(url, 200 if "ok" in url else 302, [], b"text", False, [], 1)

    monkeypatch.setattr(aa.site_probe.Fetcher, "get", get)
    assert aa.default_fetch("https://t.me/s/ok") == "text" and asked == [
        ("https://t.me/s/ok", aa.LIMIT, frozenset(("t.me",)), True)]
    with pytest.raises(ProbeError):
        aa.default_fetch("https://t.me/s/lead")


def test_collect_takes_the_channel_from_the_home_page():
    fetch = lambda _url: post(1, "2026-12-20")  # noqa: E731
    out = aa.collect(crawled(page(telegram="lead"), page("2026-12-20", telegram="partner")), fetch, DAY)
    assert out["telegram"]["channel"] == "lead" and out["articles"]["d30"] == 1
    assert aa.collect(crawled(page(telegram=None)), fetch, DAY)["telegram"] == {"status": "none"}
    for bad in ({"status": "no_data"}, crawled(), crawled(page(status=500, telegram="lead"))):
        assert aa.collect(bad, fetch, DAY)["telegram"] == {"status": "no_data"}


def test_staff_crawl_survives_a_failure(monkeypatch):
    assert sales_audit._StaffProber(audit_service.get_prober())._crawler is audit_service.run_staff_crawl
    assert sales_audit._StaffProber(lambda _url: {}).crawl is None  # проба без обхода так и остается без него
    seen = {}
    monkeypatch.setattr(audit_crawl, "crawl", lambda result, **kw: seen.update(kw) or crawled(page(telegram=None)))
    assert audit_service.run_staff_crawl({})["activity"] == {"articles": None, "telegram": {"status": "none"}}
    assert seen["order"] is aa.blog_first
    monkeypatch.setattr(aa, "collect", lambda _crawl: 1 / 0)
    assert audit_service.run_staff_crawl({})["activity"] is None
    audit_service.run_crawl({})
    assert seen["order"] is None  # открытая форма обходит как прежде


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

    def run(articles=ARTICLES, telegram=CHANNEL, checked=40, counts=None, host="a.ru"):
        seen.clear()
        activity = {"articles": articles, "telegram": telegram}
        assert audit_offer_pdf.render(host, "2026-12-24T10:00:00Z", activity, counts or {"errors": 2, "warnings": 3},
                                      checked)[:5] == b"%PDF-"
        out = " ".join(seen)
        assert "ё" not in out and "не обещаем" in out
        return out
    return run


def test_offer_compares_now_and_with_us(draw):
    out = draw()
    assert "Вы мало рассказываете о себе" in out and "Последняя: 20.12.2026" in out and "@lead" in out
    assert "до 90 публикаций" in out and "4 500 – 7 800 просмотров в месяц" in out and "а не обещание" in out
    assert "видов ошибок 2, предупреждений 3" in out and "здесь не измеряли" in out


@pytest.mark.parametrize("telegram, words", [
    ({"status": "none"}, "нет ссылки на канал"), ({"status": "closed", "channel": "lead"}, "@lead открытых постов нет"),
    ({"status": "no_data", "channel": "lead"}, "Telegram не ответил")])
def test_offer_does_not_call_unknown_a_zero(draw, telegram, words):
    out = draw(None, telegram, checked=0)
    assert words in out and "Ваших публикаций мы не увидели" in out and "Не удалось узнать" in out
    assert "Вилку охвата не считаем" in out and "Вы мало рассказываете" not in out and "проверить не удалось" in out


def test_offer_is_careful_when_not_everything_was_read(draw):
    part = {**ARTICLES, "d30": 0, "d90": 4, "whole": False}
    out = draw(part)
    assert "Мы нашли немного ваших публикаций" in out and "Не меньше 4" in out and "Не нашли" in out
    assert "Среди 40 проверенных страниц" in out
    assert "Не меньше 1" in draw(telegram={**CHANNEL, "whole": False})
    assert "Мы нашли немного" in draw(telegram={"status": "none"})
    assert "Мы нашли немного" in draw(telegram={**CHANNEL, "whole": False})
    assert "Вилку охвата не считаем" in draw(telegram={**CHANNEL, "views": None})


def test_offer_praises_an_active_company(draw):
    out = draw({**ARTICLES, "d30": 7})
    assert "это можно усилить" in out and "Вы мало" not in out
    assert "Вы мало" in draw({**ARTICLES, "d30": 6})
    assert "ошибок не нашли" not in draw(counts={"errors": 0, "warnings": 1})
    assert "ошибок не нашли" in draw(counts={"errors": 0, "warnings": 0})


def test_offer_survives_foreign_host(draw):
    assert "<b>" in draw(host="<b>&a.ru")
