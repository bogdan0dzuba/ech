"""Ссылка статьи на страницу своего сайта, которой нет (решение __PR__): статья не уходит, пока страница не откроется,
а в список страниц для автора снятая страница не попадает."""
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from test_publisher import Alerts, FakeChannel, FakeClock, Platform, Source, make_client, new_article, pub, publisher

from echo_api import generation_input as gen
from echo_api import page_check, publish_pace, site_probe
from echo_api import strategy_service as svc
from echo_api.models import PageCheck, PageMergeBatch, PageMergeItem, Publication, Site, now
from echo_api.publishing import own_links
from echo_api.publishing import publisher as P

SITE = "https://kuhni.ru"
GONE = SITE + "/blog/snyata/"
LINK = 'Текст <a href="%s">ссылка</a>'


# ---------- какие ссылки проверяем ----------

def test_only_pages_of_own_site_are_checked():
    html = "".join('<p><a href="%s">x</a></p>' % h for h in (
        GONE, GONE + "#razdel", "/uslugi", "http://www.kuhni.ru/ceny", "https://shop.kuhni.ru/a",
        "https://xn--h1aeawgfg.xn--p1ai/", "https://chuzhoy.ru/a", "https://mykuhni.ru/a", "mailto:a@kuhni.ru",
        "tel:+7", "#vverh", "sosed", "//cdn.other.ru/x", "ftp://kuhni.ru/a", SITE + "/poisk?q=1", SITE + "/blog/kak-vybrat/",
        SITE + "/blog/kak-vybrat.html", SITE + "/cdn-cgi/l/email-protection", "https://[битый", ""))
    html += '<link href="%s/style">' % SITE
    assert own_links.of(html, "kak-vybrat", SITE) == [
        GONE, SITE + "/uslugi", "http://www.kuhni.ru/ceny", "https://shop.kuhni.ru/a"]
    assert own_links.of(html, "kak-vybrat", "") == []


def test_root_link_belongs_to_the_blog_when_the_article_goes_there():
    html = '<a href="/drugaya/">x</a><a href="https://blog.net/b">y</a>'
    assert own_links.of(html, "a", SITE, "blog.net") == ["https://blog.net/drugaya/", "https://blog.net/b"]
    assert own_links.of(html, "a", SITE) == [SITE + "/drugaya/"]


class Net:
    """Поддельный site_probe.Fetcher: {адрес: статус или код ошибки}."""

    def __init__(self, answers, tick=0.0):
        self.answers, self.asked, self.hosts, self.now, self.tick = answers, [], [], 0.0, tick

    def __call__(self, hosts):
        self.hosts.append(hosts)
        return self

    deadline = float("inf")

    def get(self, url, limit):
        self.asked.append(url)
        self.now += self.tick
        answer = self.answers.get(url, 200)
        if isinstance(answer, str):
            raise site_probe.ProbeError(answer, answer)
        return SimpleNamespace(status=answer)


@pytest.mark.parametrize(("answer", "dead"), [(404, True), (410, True), (200, False), (403, False), (429, False),
                                              (500, False), (503, False), ("timeout", False), ("foreign_host", False),
                                              ("blocked_address", False)])
def test_only_a_clear_no_page_answer_is_dead(answer, dead):
    net = Net({GONE: answer})
    assert own_links.first_dead([SITE + "/a", GONE], net) == (GONE if dead else "")
    assert net.asked == [SITE + "/a", GONE] and net.hosts[0] == {"kuhni.ru", "www.kuhni.ru"}


def test_slow_site_does_not_hold_the_publisher():
    urls = ["%s/%d" % (SITE, n) for n in range(own_links.MAX_LINKS)]
    net = Net({urls[-1]: 404}, tick=own_links.ONE_TIME)
    assert own_links.first_dead(urls, net, clock=lambda: net.now) == ""
    assert len(net.asked) * own_links.ONE_TIME <= own_links.ALL_TIME + own_links.ONE_TIME


# ---------- публикатор ----------

class Site404:
    """Страницы, которых на сайте сейчас нет."""

    def __init__(self, *gone):
        self.gone, self.asked, self.factory = set(gone), [], []

    def __call__(self, urls, factory):
        self.asked.append(urls)
        self.factory.append(factory)
        return next((u for u in urls if u in self.gone), "")


def stand(db, body=LINK % GONE, gone=(GONE,)):
    cid = make_client(db)
    aid = new_article(db, cid, body=body)
    return SimpleNamespace(cid=cid, aid=aid, plat=Platform(), clock=FakeClock(), alerts=Alerts(), site=Site404(*gone))


def go(s, **kw):
    report = publisher(Source(site=FakeChannel(s.plat)), s.clock, s.alerts, dead_link=s.site, **kw).run_once()
    return report


def test_article_with_a_dead_link_waits_and_goes_out_when_the_page_opens(db):
    s = stand(db)
    report = go(s)
    row = pub(db, s.aid)
    assert s.plat.calls == 0 and report.counts["dead_link"] == 1
    assert (row.status, row.last_reason, row.attempts, row.needs_human) == ("pending", "dead_link: " + GONE, 0, False)
    assert row.not_before == s.clock() + P.LINK_RETRY and not row.maybe_posted
    go(s)  # раньше срока сайт не спрашиваем
    assert len(s.site.asked) == 1 and s.site.factory == [None]
    s.site.gone.clear()
    s.clock.t += P.LINK_RETRY
    go(s)
    row = pub(db, s.aid)
    assert s.plat.calls == 1 and (row.status, row.last_reason) == ("published", "published")


def test_team_is_told_once_from_the_second_check(db):
    s = stand(db)
    go(s)
    assert not s.alerts  # разовый 404 во время выкладки сайта
    for _ in range(2):
        s.clock.t += P.LINK_RETRY
        go(s)
    assert len(s.alerts) == 1
    assert "ссылается на страницу сайта, которой нет" in s.alerts[0] and GONE in s.alerts[0]


def test_dead_link_ends_with_a_person(db, monkeypatch):
    monkeypatch.setattr(publish_pace, "SEND_FROM", 10)  # настоящие часы отправок: conftest открывает их на все сутки
    monkeypatch.setattr(publish_pace, "SEND_TO", 21)
    s = stand(db)
    for _ in range(24 * 9):
        go(s)
        if pub(db, s.aid).status == "failed":
            break
        s.clock.t += timedelta(hours=1)
    row = pub(db, s.aid)
    assert (row.status, row.last_reason, row.needs_human) == ("failed", "dead_link_stop: " + GONE, True)
    assert row.page_checks == P.MAX_LINK_CHECKS and s.plat.calls == 0
    assert timedelta(days=6) <= s.clock() - FakeClock()() <= timedelta(days=8)
    assert "не открылась за 7 суток" in s.alerts[-1]


def test_another_dead_page_starts_a_new_count(db):
    other = SITE + "/blog/drugaya/"
    s = stand(db, body=LINK % GONE + LINK % other, gone=(GONE, other))
    for _ in range(3):
        go(s)
        s.clock.t += P.LINK_RETRY
    s.site.gone = {other}
    go(s)
    row = pub(db, s.aid)
    assert (row.page_checks, row.last_reason) == (1, "dead_link: " + other)


def test_other_articles_of_the_client_do_not_wait(db):
    s = stand(db)
    fine = new_article(db, s.cid, slug="bez-ssylok", body="Без ссылок")
    go(s)
    assert pub(db, fine).status == "published" and pub(db, s.aid).status == "pending"
    assert s.site.asked == [[GONE]]  # без своих ссылок сайт не спрашиваем


def test_link_is_measured_by_the_site_of_its_own_client(db):
    other = make_client(db, slug="drugoy", site="https://drugoy.ru")
    both = LINK % GONE + LINK % "https://drugoy.ru/net"
    theirs = new_article(db, other, slug="ih-statya", body=both)
    s = stand(db, body=both, gone=(GONE, "https://drugoy.ru/net"))
    go(s)
    assert sorted(s.site.asked) == [["https://drugoy.ru/net"], [GONE]] and s.plat.calls == 0
    s.clock.t += P.LINK_RETRY
    go(s)
    assert {pub(db, a).last_reason: pub(db, a).page_checks for a in (s.aid, theirs)} == {
        "dead_link: " + GONE: 2, "dead_link: https://drugoy.ru/net": 2}


def test_blog_article_is_checked_at_the_blog(db, monkeypatch):
    s = stand(db, body='Текст <a href="/drugaya/">x</a>', gone=("https://blog.kuhni.ru/drugaya/",))
    seen = []
    monkeypatch.setattr(P.Publisher, "_blog_current", lambda self, cid, target: seen.append(target) or "blog.kuhni.ru")
    channel = FakeChannel(s.plat, target="blog:blog.kuhni.ru")
    publisher(Source(site=channel), s.clock, s.alerts, dead_link=s.site).run_once()
    assert pub(db, s.aid).last_reason == "dead_link: https://blog.kuhni.ru/drugaya/" and seen == ["blog:blog.kuhni.ru"]
    # адрес нашего сервера открыт только для имени этого блога
    assert s.site.factory[0]({"blog.kuhni.ru"}).own_hosts == {"blog.kuhni.ru"}


def test_broken_check_does_not_stop_publishing(db):
    s = stand(db)
    s.site = lambda urls, factory: 1 / 0
    assert go(s).counts["link_check_error"] == 1
    assert pub(db, s.aid).status == "published"


def test_real_check_is_on_by_default(db, monkeypatch):
    s = stand(db)
    net = Net({GONE: 404})
    monkeypatch.setattr(site_probe, "Fetcher", lambda **kw: net(kw["allowed_hosts"]))
    publisher(Source(site=FakeChannel(s.plat)), s.clock, s.alerts).run_once()
    assert pub(db, s.aid).last_reason == "dead_link: " + GONE and net.asked == [GONE]


# ---------- список страниц для автора ----------

def removed(db, cid, url, *, merged=True, status="verified", target=None):
    site = db.scalar(select(Site).where(Site.client_id == cid))
    batch = PageMergeBatch(client_id=cid, site_id=site.id, repo="a/b", mark=uuid.uuid4().hex, status="verified",
                           merged_at=now() if merged else None)
    db.add(batch)
    db.flush()
    db.add(PageMergeItem(client_id=cid, site_id=site.id, batch_id=batch.id, url=url, slug=uuid.uuid4().hex,
                         repo="a/b", path="x.md", blob="0" * 40, title="Т", info={}, preview_sha="0" * 64,
                         target_url=target, status=status, expires_at=now()))
    db.commit()


def test_author_does_not_get_pages_that_are_gone(db, monkeypatch):
    cid, other = make_client(db), make_client(db, slug="drugoy", site="https://drugoy.ru")
    pages = [SITE + "/", GONE, SITE + "/slita", SITE + "/zhdet", SITE + "/vernuli", SITE + "/404", SITE + "/noindex"]
    monkeypatch.setattr(svc, "site_pages", lambda *a: [{"url": u, "title": "T", "h1": "H"} for u in pages])
    assert [p[0] for p in gen.site_pages(db, cid)] == pages
    removed(db, cid, "https://www.kuhni.ru/blog/snyata")
    removed(db, cid, SITE + "/slita/", target=SITE + "/")
    removed(db, cid, SITE + "/zhdet", merged=False, status="queued")
    removed(db, cid, SITE + "/vernuli", status="rolled_back")
    row = PageCheck(client_id=cid, subject="kuhni.ru", run_at=now(), checked=2, bad=[
        {"url": SITE + "/404/", "code": "not_found", "at": "", "known": "", "sure": True},
        {"url": SITE + "/noindex", "code": "noindex", "at": "", "known": "", "sure": True}])
    db.add(row)
    db.commit()
    assert [p[0] for p in gen.site_pages(db, cid)] == [
        SITE + "/", SITE + "/zhdet", SITE + "/vernuli", SITE + "/noindex"]
    assert len(gen.site_pages(db, other)) == len(pages)
    row.subject = "prezhniy.ru"  # память о прежнем адресе сайта
    db.commit()
    assert SITE + "/404" in [p[0] for p in gen.site_pages(db, cid)]
    assert page_check.missing(db, other, db.scalar(select(Site).where(Site.client_id == other))) == set()


def test_reason_of_a_newer_release_has_words_after_rollback():
    from echo_api import search_problems

    assert all(search_problems.words(search_problems.SITE, "budushchiy_kod"))
    with pytest.raises(KeyError):
        search_problems.words(search_problems.GOOGLE, "budushchiy_kod")


def test_reasons_fit_the_column():
    long = SITE + "/" + "a" * 2000
    assert len(("%s: %s" % (P.DEAD_LINK_STOP, long))[:300]) <= Publication.last_reason.type.length
