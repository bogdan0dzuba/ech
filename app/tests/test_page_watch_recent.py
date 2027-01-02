"""Остановка выпуска, когда Google не берет последние статьи (echo_api.page_watch_recent, Issue #1827)."""
from datetime import timedelta

import pytest
from sqlalchemy import select, text, update
from test_google_metrics import genv, ggw  # noqa: F401  (фикстуры)
from test_page_watch import NOINDEX, NOT_TAKEN, NOVEL, SITE, UNKNOWN, Api, H, cid, go, row, save, site_of  # noqa: F401
from test_publisher import new_article, pub
from test_search_problems import Box, clone, known, removed_by_us, scan
from test_webmaster_collect import FakeSite

from echo_api import connections as conns
from echo_api import page_watch_gate as gate
from echo_api import page_watch_recent as recent
from echo_api import search_problems as sp
from echo_api.config import get_settings
from echo_api.models import Article, AuditLog, Client, ClientBlog, PageWatch, PageWatchDay, PageWatchPage, Site, now

TEN = ["/st-%d/" % n for n in range(10)]


def article(db, client_id, path, days=20, site=SITE):
    """Статья, вышедшая на сайт days дней назад."""
    aid = new_article(db, client_id, slug=path.strip("/"))
    p = pub(db, aid)
    p.status, p.url, p.published_at = "published", site + path, now() - timedelta(days=days)
    db.commit()
    return aid


@pytest.fixture
def young(cid, db):  # noqa: F811
    """Молодой сайт: десять статей отстоялись, запрета владельца нет."""
    db.execute(update(PageWatch).where(PageWatch.client_id == cid).values(hold_new=False))
    db.commit()
    for n, path in enumerate(TEN):
        article(db, cid, path, 14 + n)
    return cid


def title(db, path):
    return db.scalar(select(Article.title).where(Article.slug == path.strip("/")))


def check(db, client_id, ggw, bad, answer=UNKNOWN, extra=(), good=30, **more):  # noqa: F811
    """Проход, где у Google нет первых bad статей. good прочих страниц в индексе держат долю выше порога."""
    db.execute(text("UPDATE page_watch_page SET inspected_at = inspected_at - interval '1 day'"))
    db.commit()
    answers = {path: answer for path in TEN[:bad]} | more.get("answers", {})
    go(client_id, ggw, Api(answers), site_of("/", *("/p%d/" % n for n in range(good)), *TEN, *extra))
    return row(db, client_id)


def test_release_stops_on_six_of_ten_and_resumes_by_itself(young, db, ggw, web):  # noqa: F811
    r = check(db, young, ggw, 5)
    assert (r.recent_state, gate.blocked(db, young, now())) == (None, False)  # половина это еще не больше половины
    r = check(db, young, ggw, 6, NOT_TAKEN)
    assert (r.recent_state, r.auto_state, r.gate_state, r.released_at) == ("held", None, "open", None)
    assert gate.blocked(db, young, now())
    assert db.scalar(select(Client.id).where(gate.blocking(Client.id, now()))) == young
    view = web.get("/api/site/page-watch").json()["gate"]
    assert (view["hold_new"], view["auto"], view["by"], view["stuck"], view["blocked"]) == (
        True, "held", ["recent"], 6, True)
    assert view["place"] == "site" and view["articles"] == [
        {"url": SITE + p, "title": title(db, p), "blog": False, "reason": "google_not_taken"} for p in TEN[:6]]
    assert db.scalars(select(AuditLog.detail).where(AuditLog.action == "page_watch.auto_hold")).all() == [
        {"rule": "recent"}]
    assert check(db, young, ggw, 5).recent_state == "held"  # запас: одна статья у границы выпуск не дергает
    r = check(db, young, ggw, 4)
    assert r.recent_state is None and r.released_at and not gate.blocked(db, young, now())


@pytest.mark.parametrize("answer", [NOINDEX, NOVEL, None])
def test_site_errors_and_unknown_answers_do_not_stop(young, db, ggw, answer):  # noqa: F811
    from echo_api.google_api import ApiError
    r = check(db, young, ggw, 6, answer or ApiError("bad_response", 400))
    assert (r.recent_state, recent.look(db, young, now()).stuck) == (None, 0)


def test_unknown_does_not_resume(young, db, ggw):  # noqa: F811
    """Поставленный запрет не открывают ни устаревшие данные, ни непонятные ответы, ни ошибки сайта."""
    check(db, young, ggw, 6)
    for days, seen in ((6, (10, 6, 4)), (8, (10, 0, 0))):  # срок неделя, числом: вместе с долей страниц
        db.execute(update(PageWatchPage).values(inspected_at=now() - timedelta(days=days)))
        db.commit()
        assert recent.look(db, young, now()) == seen
    assert check(db, young, ggw, 6, NOVEL).recent_state == "held"
    assert check(db, young, ggw, 6, NOINDEX).recent_state == "held"
    assert recent.look(db, young, now()) == (10, 0, 4) and gate.blocked(db, young, now())


def test_window_is_ten_newest_ripe_articles_of_this_site(young, db, ggw):  # noqa: F811
    look = lambda: recent.look(db, young, now())  # noqa: E731
    check(db, young, ggw, 6, extra=("/old/", "/new/"), answers={"/new/": UNKNOWN})
    assert look() == (10, 6, 4)
    article(db, young, "/old/", 90)  # старая взятая статья новых не прикрывает
    article(db, young, "/new/", 13)  # не отстоялась
    article(db, young, "/chuzhoy/", 15, "https://blog.drugoy.ru")  # прежний адрес или другой сайт
    article(db, young, "/dva/", 15, "https://www.example.ru")
    db.execute(text("UPDATE publication SET url = 'https://www.example.ru/st-0' WHERE url LIKE '%/dva/'"))
    db.commit()  # та же страница, записанная иначе: в окне один раз
    assert look() == (10, 6, 4)
    article(db, young, "/net-v-karte/", 14)
    assert look() == (10, 6, 3)  # самая старая из десяти, взятая, вышла из окна


def test_removed_articles_leave_the_window(young, db, ggw):  # noqa: F811
    """Слабые статьи убрали: выпуск возобновляется, хотя полного окна уже нет."""
    check(db, young, ggw, 6)
    removed_by_us(db, young, "/st-0/")
    removed_by_us(db, young, "/st-2/", merged=False)  # запрос не слит: статья на сайте
    removed_by_us(db, clone(db, "sosed"), "/st-3/")  # убрал другой клиент
    assert recent.look(db, young, now()) == (9, 5, 4) and check(db, young, ggw, 6).recent_state == "held"
    db.execute(update(Article).where(Article.id == db.scalar(select(Article.id).where(
        Article.slug == "st-1"))).values(withdrawn_at=now()))
    db.commit()
    assert recent.look(db, young, now()) == (8, 4, 4) and check(db, young, ggw, 6).recent_state is None


def test_nine_articles_are_not_enough(young, db, ggw):  # noqa: F811
    db.execute(update(Article).where(Article.slug == "st-9").values(withdrawn_at=now()))
    db.commit()
    assert check(db, young, ggw, 9).recent_state is None and not gate.blocked(db, young, now())


def test_owner_resumes_and_no_rule_stops_until_it_let_go(young, db, ggw, web):  # noqa: F811
    check(db, young, ggw, 6)
    view = save(web, False)
    assert (view["hold_new"], view["auto"], view["by"], view["stuck"], view["articles"], view["place"]) == (
        False, "released", [], None, [], None)
    assert row(db, young).released_at and not gate.blocked(db, young, now())
    r = check(db, young, ggw, 8)
    assert (r.recent_state, r.auto_state) == ("released", None) and not gate.blocked(db, young, now())
    assert web.get("/api/site/page-watch").json()["gate"]["auto"] == "released"
    assert check(db, young, ggw, 4).recent_state is None
    assert check(db, young, ggw, 6).recent_state == "held"


def test_owner_lifting_one_rule_is_not_overruled_by_the_other(young, db, ggw, web):  # noqa: F811
    """Снят запрет по доле: правило последних статей не вернет его на следующий день, и наоборот."""
    many = ["/m%d/" % n for n in range(gate.AUTO_MIN_STUCK)]
    r = check(db, young, ggw, 5, extra=many, good=0, answers={p: UNKNOWN for p in many})
    assert (r.auto_state, r.recent_state) == ("held", None)
    assert web.get("/api/site/page-watch").json()["gate"]["by"] == ["share"]
    save(web, False)
    r = check(db, young, ggw, 9, extra=many, good=0, answers={p: UNKNOWN for p in many})
    assert (r.auto_state, r.recent_state) == ("released", "released") and not gate.blocked(db, young, now())

    db.execute(update(PageWatch).values(auto_state=None, recent_state=None))
    db.commit()
    assert check(db, young, ggw, 6, good=0).recent_state == "held"
    save(web, False)
    r = check(db, young, ggw, 6, extra=many, good=0, answers={p: UNKNOWN for p in many})
    assert r.gate_reason == "low" and not gate.blocked(db, young, now())


def test_word_given_before_ten_articles_ripened_still_counts(young, db, ggw):  # noqa: F811
    """Запрет по доле снят до появления этого правила или до десятой статьи: оно ждет, пока доля не дойдет до порога."""
    many = ["/m%d/" % n for n in range(gate.AUTO_MIN_STUCK)]
    db.execute(update(PageWatch).values(auto_state="released"))
    db.commit()
    r = check(db, young, ggw, 6, extra=many, good=0, answers={p: UNKNOWN for p in many})
    assert (r.auto_state, r.recent_state) == ("released", "released") and not gate.blocked(db, young, now())
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == "page_watch.auto_hold")) is None
    check(db, young, ggw, 0, extra=many, good=0)
    assert check(db, young, ggw, 6, extra=many, good=0).recent_state == "held"


def test_window_is_asked_first(young, db, ggw, monkeypatch):  # noqa: F811
    from echo_api import page_watch as pw
    monkeypatch.setattr(pw, "DAILY_LIMIT", 10)
    api = Api()
    go(young, ggw, api, site_of("/", *("/a%d/" % n for n in range(30)), *TEN))
    assert sorted(api.asked) == sorted(SITE + p for p in TEN)


def test_both_rules_must_let_go(young, db, ggw):  # noqa: F811
    many = ["/m%d/" % n for n in range(gate.AUTO_MIN_STUCK)]
    r = check(db, young, ggw, 6, extra=many, good=0, answers={p: UNKNOWN for p in many})
    assert (r.auto_state, r.recent_state) == ("held", "held")
    r = check(db, young, ggw, 6, extra=many, good=0)  # доля дошла до порога, последние статьи Google все еще не берет
    assert (r.auto_state, r.recent_state, r.released_at) == (None, "held", None) and gate.blocked(db, young, now())
    r = check(db, young, ggw, 0, extra=many, good=0)
    assert r.released_at and not gate.blocked(db, young, now())


def test_own_ban_lifted_with_known_failure_is_the_owners_word(young, db, ggw, web):  # noqa: F811
    """Свой запрет: плохое окно владелец уже видел, поэтому «возобновить» относится и к нему, а хорошее нет."""
    check(db, young, ggw, 6)
    for bad, state in ((True, "released"), (False, None)):
        if not bad:
            check(db, young, ggw, 0)
        db.execute(update(PageWatch).values(hold_new=True, gate_state="closed", gate_reason="unchecked",
                                            auto_state=None, recent_state=None))
        db.commit()
        save(web, False)
        assert (row(db, young).recent_state, row(db, young).auto_state) == (state, None)


def test_stop_survives_switch_off_and_goes_with_the_site(young, db, ggw, web):  # noqa: F811
    check(db, young, ggw, 6)
    assert save(web, False, enabled=False)["by"] == ["recent"] and gate.blocked(db, young, now())
    assert save(web, False)["by"] == ["recent"]
    r = web.put("/api/site", headers={"Origin": get_settings().app_origin},
                json={"url": "https://drugoy.ru", "engine": "wordpress"})
    assert r.status_code == 200, r.text
    assert row(db, young).recent_state is None and not gate.blocked(db, young, now())


def test_owner_resumes_even_when_states_are_erased(young, db, ggw, web):  # noqa: F811
    check(db, young, ggw, 6)
    conns.revoke(db, young, provider=conns.GOOGLE)
    r = web.put("/api/site/page-watch/settings", headers=H, json={"hold_new": False})
    assert (r.json()["gate"]["blocked"], r.json()["gate"]["by"]) == (False, [])
    assert row(db, young).recent_state == "released" and not gate.blocked(db, young, now())


def test_server_summary_says_the_system_stopped(young, db, ggw):  # noqa: F811
    from echo_api import numbers_summary
    check(db, young, ggw, 6)
    db.execute(update(Client).where(Client.id == young).values(internal=True))
    db.commit()
    assert numbers_summary._auto(db, db.get(Client, young))["new"] == "auto"


def test_neighbour_articles_and_pages_do_not_count(young, db, ggw):  # noqa: F811
    other = clone(db, "sosed")
    db.add(PageWatch(client_id=other, enabled=True))
    for path in TEN:
        db.add(PageWatchPage(client_id=other, url=SITE + path, bucket="not_crawled", inspected_at=now()))
    db.commit()
    assert recent.look(db, other, now()) == (0, 0, 0)  # своих статей нет
    assert recent.look(db, young, now()) == (10, 0, 0)  # страницы соседа с теми же адресами не наши
    check(db, young, ggw, 0)
    assert recent.look(db, young, now()) == (10, 0, 10)
    db.execute(update(PageWatch).where(PageWatch.client_id == other).values(recent_state="held"))
    db.commit()
    assert not gate.blocked(db, young, now()) and gate.blocked(db, other, now())
    sp._mark(db, young, [], True, now())
    assert row(db, other).recent_alerted_at is None  # отметка о сообщении чужую остановку не гасит


# ---------- сообщение команде ----------

def scan_text():
    box = Box(ok=False)
    scan(box)
    return box.sent[0]


def test_team_is_told_once_per_stop(young, db, ggw):  # noqa: F811
    db.execute(update(Client).where(Client.id == young).values(internal=True))
    db.commit()
    check(db, young, ggw, 6)
    assert scan(Box(), chat=False)["no_chat"] == 1 and scan(Box(ok=False))["send_failed"] == 1
    box = Box()
    assert scan(box)["sent"] == 1 and scan(box)["sent"] == 0
    plain, rich = str(box.sent[0]), box.sent[0].rich
    first = "Новые статьи остановлены: Google не взял больше половины из 10 последних"
    assert "- %s, страниц 6. Улучшить" % first in plain and "<h4>example.ru</h4>" in rich
    assert rich.index(first) < rich.index("Google еще не прочитал")  # остановка первой строкой, причины ниже
    assert "%s/admin/clients/%s/search" % (get_settings().app_origin, young) in plain
    assert known(db, young)["google", "not_crawled"].alerted_at

    check(db, young, ggw, 0)
    check(db, young, ggw, 6)
    check(db, young, ggw, 5)  # не ушло вчера, а сегодня Google взял одну: половина, числа не называем
    assert "из 10 последних. Улучшить" in str(scan_text())
    check(db, young, ggw, 0)
    check(db, young, ggw, 7)
    assert scan(box)["sent"] == 1 and "страниц 7" in str(box.sent[-1])  # остановился снова: снова сообщение


def test_client_stop_does_not_name_google(young, db, ggw):  # noqa: F811
    check(db, young, ggw, 6)
    box = Box()
    assert scan(box)["sent"] == 1
    for said in (str(box.sent[0]), box.sent[0].rich):
        assert "Новые статьи остановлены" in said and "Google" not in said and "6" not in said.replace(str(young), "")


def test_lifted_before_the_message_is_not_reported(young, db, ggw, web):  # noqa: F811
    check(db, young, ggw, 6)
    db.execute(text("DELETE FROM search_problem"))
    db.commit()
    save(web, False)
    assert scan(Box())["sent"] == 0


def test_stop_is_reported_without_a_number_when_states_are_erased(young, db, ggw):  # noqa: F811
    db.execute(update(Client).where(Client.id == young).values(internal=True))
    db.commit()
    check(db, young, ggw, 6)
    conns.revoke(db, young, provider=conns.GOOGLE)
    box = Box()
    assert scan(box)["sent"] == 1 and "из 10 последних. Улучшить" in str(box.sent[0])
    assert row(db, young).recent_state == "held"


# ---------- блог на поддомене ----------

BLOG = "https://blog.example.ru"


class BlogApi(Api):
    """Ответы Google о блоге. Сам сайт в индексе целиком."""

    def gsc_inspect(self, token, site_url, url):
        path = url.removeprefix(BLOG)
        if path == url:
            return super().gsc_inspect(token, site_url, url)
        self.asked.append(url)
        return {"google_canonical": None, "last_crawl": None, **self.answers.get(BLOG + path, self.default)}


@pytest.fixture
def blogger(cid, db):  # noqa: F811
    """Десять отстоявшихся статей в блоге на поддомене, сайт Search Console это весь домен."""
    db.execute(update(PageWatch).where(PageWatch.client_id == cid).values(hold_new=False))
    db.execute(update(Site).where(Site.client_id == cid).values(gsc_site_url="sc-domain:example.ru",
                                                                blog_place="subdomain"))
    db.add(ClientBlog(client_id=cid, host="blog.example.ru", verify_token="a" * 32, verified_at=now()))
    db.commit()
    for n, path in enumerate(TEN):
        article(db, cid, path, 14 + n, BLOG)
    return cid


def blog_pass(db, client_id, ggw, bad, answer=UNKNOWN, site=None, **kw):  # noqa: F811
    db.execute(text("UPDATE page_watch_page SET inspected_at = inspected_at - interval '1 day'"))
    db.commit()
    api = BlogApi({BLOG + path: answer for path in TEN[:bad]})
    api.counts = go(client_id, ggw, api, site or site_of("/", *("/p%d/" % n for n in range(30))), **kw)
    return row(db, client_id), api


def test_blog_on_subdomain_stops_and_resumes(blogger, db, ggw, web):  # noqa: F811
    r, api = blog_pass(db, blogger, ggw, 5)
    assert r.recent_state is None and sum(u.startswith(BLOG) for u in api.asked) == 10
    r, _ = blog_pass(db, blogger, ggw, 6)
    assert r.recent_state == "held" and gate.blocked(db, blogger, now())
    # доля, очередь работы и причины это страницы самого сайта: статьи блога их не меняют
    assert (r.total, r.checked, r.indexed, r.gate_state, r.run_status) == (31, 31, 31, "open", "ok")
    view = web.get("/api/site/page-watch").json()
    assert (view["gate"]["by"], view["gate"]["stuck"], view["gate"]["place"]) == (["recent"], 6, "blog")
    assert view["gate"]["articles"] == [
        {"url": BLOG + p, "title": title(db, p), "blog": True, "reason": "not_crawled"} for p in TEN[:6]]
    assert [g["count"] for g in view["groups"]] == [0] * len(view["groups"]) and known(db, blogger) == {}
    assert sp._whole_map(db, blogger)
    assert blog_pass(db, blogger, ggw, 5)[0].recent_state == "held"
    r, _ = blog_pass(db, blogger, ggw, 4)
    assert r.recent_state is None and r.released_at and not gate.blocked(db, blogger, now())


def test_blog_is_judged_without_the_site_map(blogger, db, ggw):  # noqa: F811
    """Карту основного сайта не прочитали ни разу: доли нет, статьи блога в счет идут."""
    r, api = blog_pass(db, blogger, ggw, 6, NOT_TAKEN, FakeSite({}))
    assert (r.recent_state, r.total, r.gate_state, r.run_error) == ("held", None, None, "sitemap_not_found")
    assert len(api.asked) == 10 and db.scalar(select(PageWatchDay.day)) is None
    blog_pass(db, blogger, ggw, 6)
    r, _ = blog_pass(db, blogger, ggw, 4, site=FakeSite({}))  # известный список сайта на месте
    assert (r.recent_state, r.total, r.checked, r.run_status) == (None, 31, 31, "partial")


@pytest.mark.parametrize("has_blog", [True, False])
def test_slow_site_leaves_time_for_the_blog(blogger, db, ggw, monkeypatch, has_blog):  # noqa: F811
    from echo_api import page_watch as pw
    if not has_blog:
        db.execute(update(ClientBlog).values(enabled=False))
        db.commit()
    blog_pass(db, blogger, ggw, 0)
    monkeypatch.setattr(pw, "SITEMAP_LIMIT", 0)
    r, api = blog_pass(db, blogger, ggw, 6)
    assert (r.recent_state, len(api.asked)) == (("held", 41) if has_blog else (None, 0))
    assert r.run_error == "timeout" and api.counts["stopped_timeout"] == 1


@pytest.mark.parametrize("change", [
    {"gsc_site_url": SITE + "/"}, {"gsc_site_url": "sc-domain:www.example.ru"}, {"indexable": False}])
def test_blog_out_of_reach_is_unknown(blogger, db, ggw, change):  # noqa: F811
    """Ресурс Google не покрывает поддомен или клиент закрыл блог от поиска: выпуск не встает и сам не открывается."""
    model = ClientBlog if "indexable" in change else Site
    for state in (None, "held"):
        db.execute(update(model).values(**change))
        db.execute(update(PageWatch).values(recent_state=state))
        db.commit()
        r, api = blog_pass(db, blogger, ggw, 10)
        assert r.recent_state == state and not any(u.startswith(BLOG) for u in api.asked)
        assert recent.look(db, blogger, now()) == (10, 0, 0)
        assert (r.total, r.checked) == (31, 31)


@pytest.mark.parametrize("change", [{"indexable": False}, {"enabled": False}])
def test_blog_closed_later_is_not_asked_even_without_the_site_map(blogger, db, ggw, change):  # noqa: F811
    blog_pass(db, blogger, ggw, 0)
    db.execute(update(ClientBlog).values(**change))
    db.commit()
    r, api = blog_pass(db, blogger, ggw, 10, site=FakeSite({}))
    assert (r.recent_state, r.total, r.checked, len(api.asked)) == (None, 31, 31, 31)
    assert recent.look(db, blogger, now()).stuck == 0


@pytest.mark.parametrize("off", ["enabled", "verified_at", "blog_place", "host"])
def test_only_the_working_blog_counts(blogger, db, ggw, off):  # noqa: F811
    """Блог выключен, имя не подтверждено или чужое, статьи выходят в разделе сайта: как раньше, поддомен не в счет."""
    if off == "blog_place":
        db.execute(update(Site).values(blog_place="path", blog_url=SITE + "/blog/"))
    else:
        db.execute(update(ClientBlog).values(**{off: {"enabled": False, "verified_at": None,
                                                      "host": "blog.drugoy.ru"}[off]}))
    db.commit()
    r, api = blog_pass(db, blogger, ggw, 10)
    assert r.recent_state is None and len(api.asked) == 31 and recent.look(db, blogger, now()) == (0, 0, 0)


def test_window_joins_site_and_blog_and_keeps_states(blogger, db, ggw):  # noqa: F811
    blog_pass(db, blogger, ggw, 6)
    article(db, blogger, "/p0/", 14)  # на сайте, в индексе: вытеснила из окна самую старую, взятую
    assert recent.look(db, blogger, now()) == (10, 6, 4)
    from echo_api.google_api import ApiError
    api = BlogApi(default=ApiError("unavailable"))
    api.gsc_inspect = lambda *a: (_ for _ in ()).throw(ApiError("unavailable"))
    db.execute(text("UPDATE page_watch_page SET inspected_at = inspected_at - interval '1 day'"))
    db.commit()
    go(blogger, ggw, api, site_of("/", *("/p%d/" % n for n in range(30))))
    assert recent.look(db, blogger, now()) == (10, 6, 4)  # Google промолчал: вчерашние состояния на месте
    assert db.scalar(select(PageWatchPage.url).where(PageWatchPage.url == BLOG + "/st-9/")) is None


def test_blog_numbers_stay_out_of_page_improvement(blogger, db, ggw):  # noqa: F811
    from echo_api import page_improve
    blog_pass(db, blogger, ggw, 0)
    db.execute(update(PageWatchPage).values(impressions=100, clicks=0, position=5.0))
    db.execute(update(PageWatch).values(numbers_from=now().date(), numbers_to=now().date()))
    db.commit()
    pages = page_improve._numbers(db, blogger)[1]
    assert len(pages) == 41 and page_improve._measure(pages, "example.ru/p0")["site_shows"] == 3000
    site = db.scalar(select(Site).where(Site.client_id == blogger))
    assert not [u for u in page_improve.weak_pages(db, blogger, site) if u.startswith(BLOG)]


def test_neighbour_blog_does_not_count(blogger, db, ggw):  # noqa: F811
    other = clone(db, "sosed")
    db.add(PageWatch(client_id=other, enabled=True))
    db.commit()
    blog_pass(db, blogger, ggw, 6)
    assert recent.look(db, other, now()) == (0, 0, 0) and recent.blog_urls(
        db, other, "sc-domain:example.ru", now()) == set()
    aid = article(db, other, "/chuzhaya/", 14, BLOG)
    db.execute(update(Article).where(Article.id == aid).values(title="Чужая статья"))
    db.execute(text("UPDATE publication SET url = :url WHERE article_id = :id"), {"url": BLOG + "/st-0/", "id": aid})
    db.commit()
    assert recent.stuck_articles(db, other, now())[0] == []
    assert recent.stuck_articles(db, blogger, now())[0][0]["title"] == title(db, "/st-0/") != "Чужая статья"


def places(db, client_id):
    got, place = recent.stuck_articles(db, client_id, now())
    return len(got), place


def test_place_of_stuck_articles(blogger, db, ggw):  # noqa: F811
    """Где не взятые статьи. Ни одной не знаем: где все статьи окна; окна нет: не знаем и этого."""
    blog_pass(db, blogger, ggw, 6)
    article(db, blogger, "/p0/", 14)  # статья сайта взята: не взятые только в блоге
    assert places(db, blogger) == (6, "blog")
    db.execute(update(PageWatchPage).where(PageWatchPage.url == SITE + "/p0/").values(bucket="crawled_not_indexed"))
    db.commit()
    assert places(db, blogger) == (7, "both")
    db.execute(update(PageWatchPage).where(PageWatchPage.url.startswith(BLOG)).values(bucket="indexed"))
    db.commit()
    assert places(db, blogger) == (1, "site")
    db.execute(update(PageWatchPage).values(inspected_at=now() - timedelta(days=8)))
    db.commit()
    assert places(db, blogger) == (0, "both")
    db.execute(update(Article).values(withdrawn_at=now()))
    db.commit()
    assert places(db, blogger) == (0, None)


def test_team_is_not_told_to_rewrite_the_blog(blogger, db, ggw):  # noqa: F811
    db.execute(update(Client).where(Client.id == blogger).values(internal=True))
    db.commit()
    blog_pass(db, blogger, ggw, 6)
    said = str(scan_text())
    assert "страниц 6. Это статьи блога, их не правим: поставить на них ссылки с сайта. Возобновим" in said
    assert "Улучшить" not in said and "Возобновим сами, когда Google их возьмет." in said
    article(db, blogger, "/p0/", 14)
    db.execute(update(PageWatchPage).where(PageWatchPage.url == SITE + "/p0/").values(bucket="not_crawled"))
    db.commit()
    assert "страниц 7. Те, что на сайте, улучшить. Статьи блога не правим: поставить" in str(scan_text())


def test_blog_of_the_former_subdomain_does_not_count(blogger, db, ggw):  # noqa: F811
    """Сайт переехал на другой поддомен того же домена, ресурс Google прежний: блог остался от прежнего адреса."""
    db.execute(update(Site).where(Site.client_id == blogger).values(url="https://shop.example.ru"))
    db.commit()
    assert recent.look(db, blogger, now()) == (0, 0, 0)
    assert recent.blog_urls(db, blogger, "sc-domain:example.ru", now()) == set()


def test_blog_urls_hold_only_the_blog(blogger, db, ggw):  # noqa: F811
    """Статья сайта, которой нет в его карте, в проверку вместе с блогом не попадает."""
    article(db, blogger, "/net-v-karte/", 14)
    _, api = blog_pass(db, blogger, ggw, 0)
    assert SITE + "/net-v-karte/" not in api.asked and sum(u.startswith(BLOG) for u in api.asked) == 9


def test_too_long_blog_address_is_skipped(blogger, db, ggw):  # noqa: F811
    from echo_api.page_watch import MAX_URL

    def size(n):  # в байтах: столбец publication.url считает знаки, поэтому длиннее бывает только кириллица
        rest = n - len(BLOG) - 2
        return BLOG + "/" + "я" * (rest // 2) + "a" * (rest % 2) + "/"

    for path, n in (("st-0", MAX_URL), ("st-1", MAX_URL + 1)):
        db.execute(text("UPDATE publication SET url = :new WHERE url = :old"),
                   {"new": size(n), "old": "%s/%s/" % (BLOG, path)})
    db.commit()
    _, api = blog_pass(db, blogger, ggw, 0)
    assert size(MAX_URL) in api.asked and size(MAX_URL + 1) not in api.asked
    assert recent.look(db, blogger, now()) == (10, 0, 9)
