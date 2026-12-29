"""Ссылка статьи на страницу своего сайта, которой нет (решение 1951): статья не уходит, пока страница не откроется,
а в список страниц для автора снятая страница не попадает."""
import time
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from test_publisher import (
    Alerts,
    FakeChannel,
    FakeClock,
    Platform,
    Source,
    approve,
    imp,
    make_client,
    new_article,
    pub,
    publisher,
)

from echo_api import generation_input as gen
from echo_api import page_check, publish_pace, site_probe
from echo_api import strategy_service as svc
from echo_api.models import Article, Client, PageCheck, PageMergeBatch, PageMergeItem, Publication, Site, now
from echo_api.publishing import content as c
from echo_api.publishing import own_links, rewrite_site
from echo_api.publishing import publisher as P

SITE = "https://kuhni.ru"
GONE = SITE + "/blog/snyata/"
LINK = 'Текст <a href="%s">ссылка</a>'


# ---------- какие ссылки проверяем ----------

def test_only_pages_of_own_site_are_checked():
    html = "".join('<p><a href="%s">x</a></p>' % h for h in (
        GONE, GONE + "#razdel", "/uslugi", "http://www.kuhni.ru/ceny", "https://shop.kuhni.ru/a",
        "https://xn--h1aeawgfg.xn--p1ai/", "https://chuzhoy.ru/a", "https://mykuhni.ru/a", "mailto:a@kuhni.ru",
        "tel:+7", "#vverh", "sosed", "//cdn.other.ru/x", "ftp://kuhni.ru/a", SITE + "/poisk?q=1",
        SITE + "/blog/kak-vybrat/", SITE + "/blog/kak-vybrat.html", SITE + "/cdn-cgi/l/email-protection",
        "https://[битый", ""))
    html += '<link href="/style">'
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


@pytest.mark.parametrize(("answer", "dead"), [(404, True), (200, False), (403, True), (503, True), ("timeout", True),
                                              ("foreign_host", False)])
def test_silence_does_not_open_the_page_we_wait_for(answer, dead):
    net = Net({GONE: answer})
    assert own_links.first_dead([SITE + "/a", GONE], net, [GONE]) == (GONE if dead else "")
    assert net.asked[0] == GONE  # ее спрашиваем первой: времени может не хватить
    assert own_links.first_dead([SITE + "/a"], Net({}), [GONE]) == ""  # ссылки в тексте уже нет


def test_one_page_has_its_own_time_limit():
    net = Net({})
    own_links.first_dead([GONE], net)
    assert net.deadline <= time.monotonic() + own_links.ONE_TIME


def test_slow_site_does_not_hold_the_publisher():
    urls = ["%s/%d" % (SITE, n) for n in range(own_links.MAX_LINKS)]
    net = Net({urls[-1]: 404}, tick=own_links.ONE_TIME)
    assert own_links.first_dead(urls, net, clock=lambda: net.now) == ""
    assert len(net.asked) * own_links.ONE_TIME <= own_links.ALL_TIME + own_links.ONE_TIME


# ---------- публикатор ----------

WAITS = "dead_link: с 2026-12-10 "


class Site404:
    """Страницы, которых на сайте сейчас нет."""

    def __init__(self, *gone):
        self.gone, self.asked, self.factory, self.waiting = set(gone), [], [], []

    def __call__(self, urls, factory, waiting):
        self.waiting.append(waiting)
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
    assert (row.status, row.last_reason, row.attempts, row.needs_human) == ("pending", WAITS + GONE, 0, False)
    assert row.not_before == s.clock() + P.LINK_RETRY and not row.maybe_posted
    assert (row.target, row.attempt_started_at, row.attempt_sha256) == (None, None, None)  # как до захвата
    go(s)  # раньше срока сайт не спрашиваем
    assert len(s.site.asked) == 1 and s.site.factory == [None]
    s.site.gone.clear()
    s.clock.t += P.LINK_RETRY
    go(s)
    assert s.site.waiting == [[], [GONE]]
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
    assert "dead_link" not in s.alerts[0] and "с 2026-" not in s.alerts[0]  # человеку адрес страницы, а не код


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
    assert s.plat.calls == 0 and 20 <= row.page_checks <= 30
    assert timedelta(days=6) <= s.clock() - FakeClock()() <= timedelta(days=8)
    assert len(s.alerts) == 2 and "7 суток ждала страницу" in s.alerts[-1]


def test_pages_that_answer_in_turn_do_not_hold_the_article_forever(db):
    other = SITE + "/blog/drugaya/"
    s = stand(db, body=LINK % GONE + LINK % other)
    for step in range(60):
        s.site.gone = {GONE if step % 2 else other}
        go(s)
        if pub(db, s.aid).status == "failed":
            break
        s.clock.t += P.LINK_RETRY
    assert pub(db, s.aid).status == "failed" and s.clock() - FakeClock()() <= timedelta(days=8)
    assert len(s.alerts) == 2


def test_other_articles_of_the_client_do_not_wait(db):
    """Предел одна статья в сутки: ждущая не занимает место, даже если прошлая отправка могла дойти."""
    s = stand(db)
    db.get(Client, s.cid).site_daily_limit = 1
    row = pub(db, s.aid)
    row.maybe_posted, row.attempt_started_at, row.attempt_sha256 = True, FakeClock()() - timedelta(days=5), "0" * 64
    db.get(Article, s.aid).publish_after = FakeClock()() - timedelta(days=1)  # всегда первая в очереди
    db.commit()
    fine = [new_article(db, s.cid, slug="bez-ssylok-%d" % n, body="Без ссылок %d" % n) for n in range(3)]
    days = []
    for _ in range(4 * 24):
        go(s)
        done = sum(pub(db, a).status == "published" for a in fine)
        if done > len(days):
            days.append(s.clock().date())
        s.clock.t += timedelta(hours=1)
    assert len(set(days)) == 3
    assert pub(db, s.aid).status == "pending" and pub(db, s.aid).last_reason == WAITS + GONE
    assert all(urls == [GONE] for urls in s.site.asked)  # без своих ссылок сайт не спрашиваем


def test_waiting_article_goes_to_the_new_place_of_publishing(db):
    s = stand(db)
    go(s)
    s.site.gone.clear()
    s.clock.t += P.LINK_RETRY
    publisher(Source(site=FakeChannel(s.plat, target="github:a/b")), s.clock, s.alerts, dead_link=s.site).run_once()
    assert pub(db, s.aid).status == "published"


@pytest.mark.parametrize("stopped", [False, True])
def test_new_text_does_not_wait_for_the_old_link(db, stopped):
    s = stand(db)
    go(s)
    if stopped:
        s.clock.t += P.LINK_MAX + timedelta(days=1)
        go(s)
        assert pub(db, s.aid).status == "failed"
    imp(db, s.cid, body="Без ссылки", now=s.clock())
    row = pub(db, s.aid)
    assert (row.status, row.last_reason, row.not_before, row.page_checks) == ("pending", "", None, 0)
    assert not row.needs_human and not row.alert_pending
    approve(db, s.cid, s.aid, now=s.clock())
    go(s)
    assert pub(db, s.aid).status == "published"


def rewritten(db, s):
    """Клиент переделал текст, ссылка та же: убрать ее ему не дает rewrite_site.problems."""
    art = db.get(Article, s.aid, populate_existing=True)
    rewrite_site._put(db, art, "site", "# %s\n\nТекст клиента, [ссылка](%s)" % (art.title, GONE), s.clock())
    db.commit()
    approve(db, s.cid, s.aid, now=s.clock())


def test_client_edit_with_the_same_link_does_not_restart_the_week(db):
    s = stand(db)
    go(s)
    s.clock.t += timedelta(days=5)
    rewritten(db, s)
    go(s)
    assert pub(db, s.aid).last_reason.startswith(WAITS)
    s.clock.t += timedelta(days=3)
    go(s)
    assert pub(db, s.aid).status == "failed"


@pytest.mark.parametrize("stopped", [False, True])
def test_new_file_frees_the_article_that_the_client_rewrote(db, stopped):
    s = stand(db)
    rewritten(db, s)
    go(s)
    s.clock.t += timedelta(days=8 if stopped else 1)
    go(s)
    assert pub(db, s.aid).status == ("failed" if stopped else "pending")
    assert imp(db, s.cid, body=LINK % GONE, now=s.clock()).status == "unchanged"  # прежний файл правку не затирает
    assert imp(db, s.cid, body="Без ссылки", now=s.clock()).status == "updated"
    approve(db, s.cid, s.aid, now=s.clock())
    go(s)
    assert pub(db, s.aid).status == "published"


def test_new_text_leaves_other_reasons_alone(db):
    s = stand(db)
    row = pub(db, s.aid)
    row.last_reason, row.not_before = "work_unavailable", s.clock() + timedelta(hours=1)
    db.commit()
    imp(db, s.cid, body="Другой текст", now=s.clock())
    assert pub(db, s.aid).last_reason == "work_unavailable" and pub(db, s.aid).not_before is not None
    c.forget_dead_link(None)


def test_undelivered_word_about_the_link_is_dropped_when_the_article_goes_out(db):
    s = stand(db)
    s.alerts = type("Mute", (list,), {"__call__": lambda self, text: self.append(text) and False})()
    for _ in range(2):
        go(s)
        s.clock.t += P.LINK_RETRY
    assert pub(db, s.aid).alert_pending
    s.site.gone.clear()
    s.alerts = Alerts()
    go(s)
    assert pub(db, s.aid).status == "published" and not s.alerts


def test_silence_does_not_free_an_article_with_a_long_address(db):
    long = SITE + "/blog/" + "%D0%B0" * 50 + "/"  # в причине такой адрес обрезан
    s = stand(db, body=LINK % (long + "drugaya/") + LINK % long, gone=(long,))
    for _ in range(2):
        go(s)
        s.clock.t += P.LINK_RETRY
    assert len(pub(db, s.aid).last_reason) == 300 and long in s.site.waiting[1]


def test_undelivered_word_about_the_link_is_dropped_by_a_new_file(db):
    s = stand(db)
    s.alerts = type("Mute", (list,), {"__call__": lambda self, text: self.append(text) and False})()
    for _ in range(2):
        go(s)
        s.clock.t += P.LINK_RETRY
    assert pub(db, s.aid).alert_pending
    imp(db, s.cid, body="Без ссылки", now=s.clock())
    assert not pub(db, s.aid).alert_pending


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
        WAITS + GONE: 2, WAITS + "https://drugoy.ru/net": 2}


def test_blog_article_is_checked_at_the_blog(db, monkeypatch):
    s = stand(db, body='Текст <a href="/drugaya/">x</a>', gone=("https://blog.kuhni.ru/drugaya/",))
    seen = []
    monkeypatch.setattr(P.Publisher, "_blog_current", lambda self, cid, target: seen.append(target) or "blog.kuhni.ru")
    channel = FakeChannel(s.plat, target="blog:blog.kuhni.ru")
    publisher(Source(site=channel), s.clock, s.alerts, dead_link=s.site).run_once()
    assert pub(db, s.aid).last_reason == WAITS + "https://blog.kuhni.ru/drugaya/" and seen == ["blog:blog.kuhni.ru"]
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
    assert pub(db, s.aid).last_reason == WAITS + GONE and net.asked == [GONE]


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
