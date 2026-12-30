"""Ссылка с главной сайта клиента на его блог на поддомене: чтение и просьба (Issue #2076). Сайт клиента подменен."""
from datetime import timedelta

import pytest
from sqlalchemy import update
from test_blog import make_ready_blog
from test_page_check import HTML, WALL, Site_, fail, go, linked, reply
from test_publisher import new_article

from echo_api import blog_link, client_asks, page_check
from echo_api.collect_budget import Budget, ClientTimeout
from echo_api.models import Client, ClientBlog, PageCheck, Publication, Site, now
from echo_api.publishing.publisher import blog_target, fit_target

SITE, BLOG = "kuhni.example", "blog.kuhni.example"
MENU = ("/uslugi/", "/kontakty/")


def article(db, cid, host=BLOG, status="published"):
    aid = new_article(db, cid, slug="statya")
    db.execute(update(Publication).where(Publication.article_id == aid, Publication.channel == "site").values(
        status=status, mode="auto", target=fit_target(blog_target(host)), published_at=now()))
    db.commit()


def client(db, slug="kuhni", site=SITE, host=BLOG, **blog):
    cid = make_ready_blog(db, slug, "https://" + site, host, dns_status="ok", **blog)
    db.execute(update(Site).where(Site.client_id == cid).values(blog_place="subdomain"))
    article(db, cid, host)
    return cid


@pytest.fixture
def cid(db):
    return client(db)


def web_site(home, host=SITE, **answers):
    return Site_("/", "/uslugi/", host=host, answers={"/": home, **answers})


def state(db, cid):
    db.expire_all()
    row = db.get(PageCheck, cid)
    return row.blog_host, row.blog_linked


def asks(db, cid, at=None):
    db.expire_all()
    return [a for a in client_asks.found(db, [cid], at)[cid] if a.code == "blog_link"]


LINK = '<a href="/uslugi/">x</a>'
MENU_PAGE = HTML.replace("</body>", LINK + "</body>") % ""


# ---------- четыре случая задачи ----------

def test_missing_link_is_asked_and_the_ask_goes_away_when_it_appears(db, cid):
    site = web_site(linked(*MENU))
    counts = go(site)
    assert state(db, cid) == (BLOG, False) and counts["blog_link_no"] == 1
    ask, = asks(db, cid)
    assert "https://" + BLOG in ask.why and any("https://" + BLOG in s for s in ask.steps)
    assert [a["code"] for a in client_asks.view(db, cid)["items"]] == ["blog_link"]
    site.answers["/"] = linked(*MENU, "https://%s/" % BLOG)
    assert go(site)["blog_link_yes"] == 1
    assert state(db, cid) == (BLOG, True) and asks(db, cid) == []


@pytest.mark.parametrize("home", [
    fail("timeout"), fail("foreign_host"), reply(status=500), reply(status=403), reply(status=404), reply(WALL),
    reply(HTML % ""),  # ссылок в коде нет совсем
    reply('<html><body><div id="root"></div><script src="/app.js"></script></body></html>'),
    reply(HTML.replace("</body>", '<a href="/a/">x</a><button data-to="https://%s/">Блог</button></body>' % BLOG) % ""),
    reply(HTML.replace("</body>", '<a href="/a/">x</a><script>go("//%s")</script></body>' % BLOG.upper()) % ""),
    reply("X", content_type="application/pdf"),
    reply(MENU_PAGE, status=404), reply(MENU_PAGE, status=202), reply(WALL.replace("</body>", LINK + "</body>") + LINK),
    reply('<html><body><div id="root"></div><noscript>%s</noscript><script src="/app.js"></script></body></html>' % LINK),
])
def test_doubt_is_unknown_and_asks_nothing(db, cid, home):
    go(web_site(linked(*MENU)))
    assert len(asks(db, cid)) == 1
    assert go(web_site(home))["blog_link_unknown"] == 1
    assert state(db, cid) == (BLOG, None) and asks(db, cid) == []


def test_page_read_not_to_the_end_is_unknown(db, cid):
    home = linked(*MENU)
    home.truncated = True
    go(web_site(home))
    assert state(db, cid) == (BLOG, None)
    home = linked("https://%s/statya/" % BLOG)
    home.truncated = True
    go(web_site(home))
    assert state(db, cid) == (BLOG, True)


# ---------- что считается ссылкой ----------

@pytest.mark.parametrize(("href", "want"), [
    ("https://%s" % BLOG, True), ("http://%s/statya/?utm_source=site#top" % BLOG, True), ("//%s/" % BLOG, True),
    ("HTTPS://%s./" % BLOG.upper(), True), ("  https://%s/\n" % BLOG, True),
    ("https://drugoy.example/", False), ("https://news.%s/" % SITE, False), ("mailto:a@%s" % SITE, False),
    ("https://[x/", False), ("https://%s.drugoy.example/" % BLOG, None), ("https://my%s/" % BLOG, None),
    ("https://t.me/share?url=https://%s/" % BLOG, None),
])
def test_what_counts_as_a_link(href, want):
    home = linked(*MENU, href)
    home.url = "https://%s/" % SITE
    assert blog_link.judge(home, BLOG, SITE) == (want, [])


def test_cyrillic_name_is_found_in_both_writings():
    host, home = "blog.xn--80atjc.xn--p1ai", "https://xn--80atjc.xn--p1ai/"
    for href, want in (("https://blog.окна.рф/", True), ("https://%s/" % host, True), ("/blog-okna/", False)):
        page = linked(*MENU, href)
        page.url = home
        assert blog_link.judge(page, host, "xn--80atjc.xn--p1ai")[0] is want, href
    for name in ("blog.окна.рф", host):
        page = reply(HTML.replace("</body>", '<a href="/a/">x</a><b>%s</b></body>' % name) % "", url=home)
        assert blog_link.judge(page, host, "xn--80atjc.xn--p1ai")[0] is None


def test_base_of_the_page_is_used():
    page = reply(HTML.replace("</body>", '<a href="/">x</a></body>') % ('<base href="https://%s/">' % BLOG),
                 url="https://%s/" % SITE)
    assert blog_link.judge(page, BLOG, SITE)[0] is True


@pytest.mark.parametrize(("section", "want"), [
    (fail("foreign_host"), None),  # /blog/ переадресует на другой сайт: скорее всего, на блог
    (fail("timeout"), None), (linked("https://%s/" % BLOG), None),
    (reply(status=403), None), (reply(status=503), None), (reply(status=429), None), (reply(status=401), None),
    (linked("/uslugi/"), False), (reply(status=404), False), (reply(status=410), False)])
def test_own_blog_section_may_lead_to_the_blog(db, cid, section, want):
    site = web_site(linked(*MENU, "/blog/statya-1/", "/blog/"), **{"/blog/": section})
    go(site)
    assert state(db, cid) == (BLOG, want) and "https://%s/blog/" % SITE in site.asked


@pytest.mark.parametrize(("href", "want"), [
    ("https://clck.example/abc", (None, [])), ("/go/?id=5", (None, [])), ("javascript:go()", (None, [])),
    ("/company/blog/", (False, ["https://%s/company/blog/" % SITE])), ("#blog", (False, []))])
def test_menu_item_named_blog_with_another_address(href, want):
    page = reply(MENU_PAGE.replace("</body>", '<a href="%s"> <b>Блог</b> </a></body>' % href), url="https://%s/" % SITE)
    assert blog_link.judge(page, BLOG, SITE) == want


def test_limit_of_a_section_stops_the_reading(db, cid):
    site = web_site(linked(*MENU, "/blog/"), **{"/blog/": reply(status=429)})
    go(site)
    assert site.pages()[-1] == "https://%s/blog/" % SITE and db.get(PageCheck, cid).run_error == "limited"


def test_time_that_ends_on_a_section_does_not_break_the_run():
    class Clock(Budget):
        left_ = 4  # robots.txt, карта, robots.txt и главная

        def check(self):
            self.left_ -= 1
            if self.left_ < 0:
                raise ClientTimeout()

    site = web_site(linked(*MENU, "/blog/"))
    seen = page_check.look("https://" + SITE, [], None, Clock(60, None), fetch=site, sleep=lambda s: None, blog=BLOG)
    assert seen.error == "timeout" and seen.linked is None and seen.pages == {"https://%s/" % SITE: "fine"}


def test_section_closed_by_robots_is_not_read(db, cid):
    site = web_site(linked(*MENU, "/blog/"))
    site.robots = "User-agent: EchoAI-SiteProbe\nDisallow: /blog/\n"
    go(site)
    assert state(db, cid) == (BLOG, None) and "https://%s/blog/" % SITE not in site.asked


def test_sections_are_read_with_a_pause_and_not_more_than_two():
    slept = []
    site = web_site(linked(*MENU, "/blog/", "/news/", "/stati/", "/articles/"),
                    **{p: linked("/uslugi/") for p in ("/blog/", "/news/")})
    seen = page_check.look("https://" + SITE, [], None, Budget(60, None), fetch=site, sleep=slept.append, blog=BLOG)
    assert seen.linked is False
    after_home = site.asked[site.asked.index("https://%s/" % SITE) + 1:]
    assert after_home[:3] == ["https://%s%s" % (SITE, p) for p in ("/blog/", "/news/", "/uslugi/")]
    assert len(slept) >= len(site.asked) - 2 and min(slept) > 0


# ---------- чей блог проверяем ----------

@pytest.mark.parametrize("change", [
    lambda db, cid: db.execute(update(ClientBlog).values(enabled=False)),
    lambda db, cid: db.execute(update(ClientBlog).values(verified_at=None)),
    lambda db, cid: db.execute(update(ClientBlog).values(indexable=False)),
    lambda db, cid: db.execute(update(Publication).values(status="awaiting")),  # страница еще не открывалась
    lambda db, cid: db.execute(update(Site).values(blog_place="path", blog_url="https://%s/blog/" % SITE)),
    lambda db, cid: db.execute(update(Site).values(tilda_project_id="77", tilda_feed_url="https://%s/f" % SITE)),
])
def test_only_an_open_blog_where_articles_go_is_checked(db, cid, change):
    go(web_site(linked(*MENU)))
    assert len(asks(db, cid)) == 1
    change(db, cid)
    db.commit()
    assert asks(db, cid) == []  # и по прежней проверке, до следующего чтения сайта
    counts = go(web_site(linked(*MENU)))
    assert state(db, cid) == (None, None) and not [k for k in counts if k.startswith("blog_link")]


def test_wordpress_and_repository_sites_are_not_asked(db, cid, monkeypatch):
    from echo_api.publishing import live

    go(web_site(linked(*MENU)))
    for target in ("wordpress:kuhni.example", "repo:kuhni/site", None):
        monkeypatch.setattr(live, "current_target", lambda db, client_id, t=target: t)
        assert blog_link.open_host(db, cid) is None and asks(db, cid) == []


def test_answer_about_the_previous_blog_or_site_is_not_used(db, cid):
    go(web_site(linked(*MENU)))
    db.execute(update(PageCheck).values(blog_host="old.kuhni.example"))
    db.commit()
    assert asks(db, cid) == []
    db.execute(update(PageCheck).values(blog_host=BLOG, subject="prezhniy.example"))
    db.commit()
    assert asks(db, cid) == []


def test_old_check_and_broken_record_ask_nothing(db, cid):
    go(web_site(linked(*MENU)))
    assert len(asks(db, cid, now() + timedelta(days=6))) == 1 and asks(db, cid, now() + timedelta(days=8)) == []
    db.execute(update(ClientBlog).values(dns_status="problem"))
    db.commit()
    assert asks(db, cid) == []


def test_neighbours_do_not_mix(db, cid):
    other = client(db, "okna", "okna.example", "blog.okna.example")
    sites = {SITE: web_site(linked(*MENU, "https://blog.okna.example/")),  # на чужой блог
             "okna.example": web_site(linked(*MENU, "https://blog.okna.example/"), host="okna.example")}
    page_check.run(page_check_factory(), fetch=lambda url, limit: sites[url.split("/")[2]](url, limit)
                   if url.split("/")[2] in sites else (_ for _ in ()).throw(fail("dns")), sleep=lambda s: None)
    assert state(db, cid) == (BLOG, False) and state(db, other) == ("blog.okna.example", True)
    got = client_asks.found(db, [cid, other])
    assert [a.code for a in got[cid]] == ["blog_link"] and got[other] == []
    assert "okna" not in str(got[cid])


def page_check_factory():
    from echo_api.database import session_factory

    return session_factory()


# ---------- просьба ----------

def test_steps_follow_the_engine_and_name_the_blog(db, cid):
    go(web_site(linked(*MENU)))
    said = {}
    for engine in ("tilda", "bitrix", "other", "unknown", "static"):
        db.execute(update(Site).values(engine=engine))
        db.commit()
        said[engine], = asks(db, cid)
        text = client_asks.message(SITE, [said[engine]])
        assert "https://" + BLOG in text and len(text) < 1500
    assert any("Опубликуйте" in s or "опубликуйте" in s for s in said["tilda"].steps) and said["tilda"].forward is None
    assert any("Режим правки" in s for s in said["bitrix"].steps) and SITE in said["bitrix"].forward
    assert said["other"].steps != said["bitrix"].steps
    assert said["other"] == said["unknown"] == said["static"] and "nofollow" in said["other"].forward


def test_cyrillic_blog_is_named_in_letters():
    ask = client_asks._blog_link("other", "окна.рф", "blog.xn--80atjc.xn--p1ai")
    assert "https://blog.окна.рф" in ask.why and "xn--" not in str(ask)


def test_sent_ask_rests_for_ninety_days(db, cid):
    from echo_api.models import AuditLog

    go(web_site(linked(*MENU)))
    db.add(AuditLog(client_id=cid, actor_role="admin", action=client_asks.SEND, created_at=now(),
                    detail={"attempt": "a", "codes": ["blog_link"]}))
    db.add(AuditLog(client_id=cid, actor_role="admin", action=client_asks.RESULT, created_at=now(),
                    detail={"attempt": "a", "result": "sent"}))
    db.commit()
    for days, again in ((1, []), (89, []), (91, ["blog_link"])):
        at = now() + timedelta(days=days)
        db.execute(update(PageCheck).values(run_at=at))
        db.commit()
        assert [a["code"] for a in client_asks.briefly(db, [cid], at)[cid]] == again, days


def test_stopped_client_is_not_asked(db, cid):
    go(web_site(linked(*MENU)))
    assert len(asks(db, cid)) == 1
    db.execute(update(Client).where(Client.id == cid).values(status="suspended"))
    db.commit()
    assert asks(db, cid) == []


def test_list_reads_the_tables_once_for_all_clients(db, cid):
    from sqlalchemy import event

    def count(ids):
        seen = []
        listen = lambda *a: seen.append(1)  # noqa: E731
        event.listen(db.get_bind(), "before_cursor_execute", listen)
        try:
            assert all([a.code for a in v] == ["blog_link"] for v in client_asks.found(db, ids).values())
        finally:
            event.remove(db.get_bind(), "before_cursor_execute", listen)
        return len(seen)

    ids = [cid] + [client(db, "k%d" % n, "k%d.example" % n, "blog.k%d.example" % n) for n in range(4)]
    for one, name in zip(ids, [SITE] + ["k%d.example" % n for n in range(4)]):
        db.add(PageCheck(client_id=one, subject=name, run_at=now(), checked=1, bad=[], blog_host="blog." + name,
                         blog_linked=False))
    db.commit()
    db.expire_all()
    first = count(ids[:1])
    assert count(ids) - first <= 2 * 4  # на клиента: открывалась ли страница и подключена ли Тильда
