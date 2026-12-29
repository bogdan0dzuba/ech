"""Статьи в ответах ИИ Google (Issue #2036): сбор по страницам с scope=generativeAi и вид для экрана."""
from datetime import timedelta

import pytest
from sqlalchemy import func, select
from test_article_contribution import (  # noqa: F401  (фикстуры)
    LAST,
    SITE,
    TODAY,
    H,
    age_failures,
    collect,
    fg,
    fm,
    setup,
    started_on,
)
from test_article_contribution import view as contribution
from test_article_results import published
from test_google_metrics import genv, ggw  # noqa: F401  (фикстуры)

from echo_api import article_ai
from echo_api import article_contribution as ac
from echo_api import connections as conns
from echo_api import google_api as ga
from echo_api.models import ArticleWindow, ArticleWindowPage, Connection, Publication, Site

A, B = "https://example.ru/blog/a/", "https://example.ru/blog/b/"
EMPTY = {"status": "no_data", "from": None, "to": None, "fetched_at": None, "stale": None, "articles": None,
         "shown": None, "items": [], "last_error": None}


def ai(db, cid, today=TODAY, hide=False):
    db.expire_all()
    return article_ai.view(db, cid, hide, today)


def calls(fg):  # noqa: F811
    return [c for c in fg.calls if c[0] == "ai"]


# ---- запрос к Google ---------------------------------------------------------------------------------------------

def test_request_asks_generative_scope_only_when_told():
    seen = []

    def req(method, url, headers, body=None):
        seen.append(body)
        return {"rows": [{"keys": [A], "impressions": 5, "clicks": 1}]}

    api, pats = ga.GoogleApi(request=req), [ga.page_pattern(A)]
    assert api.gsc_pages("t", SITE, pats, "2026-11-01", "2026-11-28", generative=True) == [(A, 5, 1)]
    assert seen[-1]["scope"] == "generativeAi" and seen[-1]["dimensions"] == ["page"]
    api.gsc_pages("t", SITE, pats, "2026-11-01", "2026-11-28")
    assert "scope" not in seen[-1]


def test_row_with_position_is_ordinary_search_and_is_refused():
    row = {"keys": [A], "impressions": 5, "clicks": 1, "position": 3.2}
    api, pats = ga.GoogleApi(request=lambda *a, **k: {"rows": [row]}), [ga.page_pattern(A)]
    with pytest.raises(ga.ApiError) as e:
        api.gsc_pages("t", SITE, pats, "2026-11-01", "2026-11-28", generative=True)
    assert e.value.code == "unavailable"
    assert api.gsc_pages("t", SITE, pats, "2026-11-01", "2026-11-28") == [(A, 5, 1)]  # в поиске позиция есть всегда


# ---- сбор и вид --------------------------------------------------------------------------------------------------

def test_shown_articles_are_listed_and_do_not_mix_with_search(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    published(db, cid, "c", TODAY - timedelta(days=30), url="https://example.ru/blog/c/")
    published(db, cid, "new", TODAY - timedelta(days=1), url="https://example.ru/blog/new/")  # вышла после периода
    published(db, cid, "off", TODAY - timedelta(days=30), url="https://other.example/blog/")  # Google о ней не скажет
    fg.pages = {A: (300, 12)}
    fg.ai = {A: (4, 1), "https://www.example.ru/blog/a/?srsltid=x": (3, 0), B: (90, 0),
             "https://example.ru/price/": (500, 9)}
    collect(cid, gw, fg, fm, ggw=ggw)
    body = ai(db, cid)
    assert (body["status"], body["reason"], body["last_error"], body["stale"]) == ("ok", None, None, False)
    assert (body["from"], body["to"]) == ((LAST - timedelta(days=27)).isoformat(), LAST.isoformat())
    assert (body["shown"], body["articles"]) == (2, 3) and body["fetched_at"]
    assert [(i["publication_id"], i["url"], i["impressions"], i["clicks"]) for i in body["items"]] == [
        (str(b), B, 90, 0), (str(a), A, 7, 1)]
    assert all(i["title"] for i in body["items"])
    assert body["items"][1]["published_on"] == (TODAY - timedelta(days=60)).isoformat()
    assert sum(c[0] == "site" for c in fg.calls) == 2  # итог сайта читаем только для поиска: 28 и 90 дней
    assert len(calls(fg)) == 1 and calls(fg)[0][1:3] == (body["from"], body["to"])  # один период, один запрос
    assert contribution(db, cid)["google_search"]["values"] == {"impressions": 300, "clicks": 12}


def test_no_shows_is_an_answer_not_a_failure(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    assert ai(db, cid) == dict(EMPTY, reason="not_collected_yet")
    c = collect(cid, gw, fg, fm, ggw=ggw)
    assert c["genai_ok"] == 1
    body = ai(db, cid)
    assert (body["status"], body["shown"], body["articles"], body["items"]) == ("ok", 0, 2, [])


def test_failure_keeps_the_last_numbers_and_names_the_reason(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    ordinary = fg.gsc_pages

    def broken(*args, generative=False):
        if generative:
            raise ga.ApiError("unavailable")
        return ordinary(*args)

    fg.gsc_pages = broken
    c = collect(cid, gw, fg, fm, ggw=ggw)
    assert c["genai_failed_unavailable"] == 1 and c["google_ok"] == 2, c  # поиск от ответов ИИ не зависит
    assert ai(db, cid) == dict(EMPTY, status="error", reason="error", last_error="unavailable")
    fg.gsc_pages, fg.ai = ordinary, {A: (4, 1)}
    age_failures(db, cid)
    collect(cid, gw, fg, fm, ggw=ggw)
    fg.gsc_pages = broken
    later = TODAY + timedelta(days=5)
    collect(cid, gw, fg, fm, today=later, ggw=ggw)
    body = ai(db, cid, today=later)
    assert (body["status"], body["last_error"], body["shown"], body["to"]) == ("ok", "unavailable", 1, LAST.isoformat())


def test_shared_refusal_of_search_stops_the_second_question(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fg.errors = [ga.ApiError("rate_limited")]
    c = collect(cid, gw, fg, fm, ggw=ggw)
    assert c["google_failed_rate_limited"] == 1 and c["genai_refused"] == 1 and not calls(fg), c
    assert ai(db, cid) == dict(EMPTY, status="error", reason="error", last_error="rate_limited")  # сбор был, отказан
    assert not ac.failed(c)


def test_no_token_asks_nothing_and_leaves_no_mark(web, db, gw, genv, ggw, fg, fm, started_on, monkeypatch):  # noqa: F811
    cid, a, b = setup(web, db, ggw)

    def refused(*args, **kwargs):
        raise conns.TemporaryError("временный отказ")

    monkeypatch.setattr(ac, "client_token", refused)
    c = collect(cid, gw, fg, fm, ggw=ggw)
    assert c["genai_refused"] == 1 and not fg.calls, c
    assert ai(db, cid) == dict(EMPTY, reason="not_collected_yet")


def test_withdrawn_article_leaves_the_list(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fg.ai = {A: (4, 1), B: (2, 0)}
    collect(cid, gw, fg, fm, ggw=ggw)
    db.get(Publication, a).url = None
    db.commit()
    body = ai(db, cid)
    assert ([i["publication_id"] for i in body["items"]], body["articles"], body["stale"]) == ([str(b)], 1, True)


def test_numbers_are_read_with_google_access(web, db, gw, genv, ggw, fg, fm, started_on, monkeypatch):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    asked, real = [], ac._fetch

    def spy(factory, client_id, source, subject, *rest):
        monkeypatch.setattr(ac, "client_token", lambda f, c, provider, *x, **k: asked.append((source, provider)) or "t")
        return real(factory, client_id, source, subject, *rest)

    monkeypatch.setattr(ac, "_fetch", spy)
    collect(cid, gw, fg, fm, ggw=ggw)
    assert set(asked) == {("google_search", conns.GOOGLE), (ac.GENAI, conns.GOOGLE), ("metrika", conns.PROVIDER)}


def test_changed_articles_are_not_reported_as_never_shown(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    """О новом адресе Google не спрашивали: «пока не показывал» было бы неправдой."""
    cid, a, b = setup(web, db, ggw)
    fg.ai = {A: (4, 1)}
    collect(cid, gw, fg, fm, ggw=ggw)
    db.get(Publication, b).url = "https://example.ru/blog/b-new/"
    db.commit()
    body = ai(db, cid)
    assert (body["status"], body["shown"], body["stale"]) == ("ok", 1, True)
    fg.ai = {}
    collect(cid, gw, fg, fm, ggw=ggw)
    assert (ai(db, cid)["shown"], ai(db, cid)["stale"]) == (0, False)  # перечитано: теперь это ответ Google
    db.get(Publication, a).url = "https://example.ru/blog/a-new/"
    db.commit()
    assert ai(db, cid) == dict(EMPTY, reason="not_collected_yet")


def test_old_snapshot_is_stale_and_not_about_new_articles(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fg.ai = {A: (4, 1), B: (2, 0)}
    collect(cid, gw, fg, fm, ggw=ggw)
    row = db.get(ArticleWindow, (cid, ac.GENAI, "28"))
    row.fetched_at = row.fetched_at - timedelta(days=(row.fetched_at.date() - TODAY).days + ac.FRESH_DAYS)
    db.commit()
    assert ai(db, cid)["stale"] is False and ai(db, cid, today=TODAY + timedelta(days=1))["stale"] is True
    row = db.get(ArticleWindow, (cid, ac.GENAI, "28"))
    row.day_from, row.day_to = TODAY - timedelta(days=98), TODAY - timedelta(days=70)  # раньше обеих статей
    db.commit()
    assert ai(db, cid) == dict(EMPTY, reason="not_collected_yet")


def test_two_articles_at_one_address_count_once(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    published(db, cid, "a2", TODAY - timedelta(days=20), url="https://www.example.ru/blog/a")
    fg.ai = {A: (4, 1)}
    collect(cid, gw, fg, fm, ggw=ggw)
    body = ai(db, cid)
    assert (body["shown"], body["articles"]) == (1, 2)


def test_reasons_without_numbers(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fg.ai = {A: (4, 1)}
    collect(cid, gw, fg, fm, ggw=ggw)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.gsc_site_url = "https://example.ru/shop/"
    db.commit()
    assert ai(db, cid) == dict(EMPTY, reason="other_site")
    site.gsc_site_url = "https://example.ru/"  # другой ресурс того же сайта: прежний снимок не его
    db.commit()
    assert ai(db, cid) == dict(EMPTY, reason="not_collected_yet")
    site.gsc_site_url = SITE
    db.commit()
    assert ai(db, cid)["shown"] == 1
    for p in db.scalars(select(Publication).where(Publication.client_id == cid)):
        p.url = None
    db.commit()
    assert ai(db, cid) == dict(EMPTY, reason="no_articles")


def test_disconnect_erases_and_support_never_sees(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fg.ai = {A: (4, 1)}
    collect(cid, gw, fg, fm, ggw=ggw)
    assert ai(db, cid, hide=True) == dict(EMPTY, reason="support_hidden")
    conns.revoke(db, cid, conns.GOOGLE)
    for table in (ArticleWindow, ArticleWindowPage):
        assert db.scalar(select(func.count()).select_from(table).where(table.source == ac.GENAI)) == 0
    assert ai(db, cid) == dict(EMPTY, reason="not_connected")
    assert ai(db, cid, hide=True) == dict(EMPTY, reason="support_hidden")


def test_route_and_isolation(web, db, gw, genv, ggw, fg, fm, started_on, monkeypatch):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fg.ai = {A: (4, 1)}
    collect(cid, gw, fg, fm, ggw=ggw)
    monkeypatch.setattr(article_ai, "now", lambda: ac.now().replace(year=TODAY.year, month=TODAY.month, day=TODAY.day))
    r = web.get("/api/site/articles-ai", headers=H)
    assert r.status_code == 200 and [i["publication_id"] for i in r.json()["items"]] == [str(a)]
    from test_metrika_collect import make_client
    other = make_client(db, n=9, counter=555, url="https://example.ru", gsc_site_url=SITE)
    published(db, other, "a2", TODAY - timedelta(days=60), url=A)
    assert ai(db, other) == dict(EMPTY, reason="not_connected")
    own = db.scalar(select(Connection).where(Connection.client_id == cid, Connection.provider == conns.GOOGLE))
    db.add(Connection(client_id=other, provider=conns.GOOGLE, provider_uid="g-other", status="active",
                      scopes=own.scopes))
    db.scalar(select(Site).where(Site.client_id == other)).gsc_site_url = "sc-domain:second.example"
    db.commit()
    assert ai(db, other) == dict(EMPTY, reason="other_site")  # сайт берется свой, а не первого клиента
    db.add(ArticleWindow(client_id=other, source=ac.GENAI, period="28", subject=SITE, status="ok",
                         day_from=LAST - timedelta(days=27), day_to=LAST, pages_fp="x", articles=1,
                         attempted_at=ac.now(), fetched_at=ac.now()))
    db.commit()
    assert [i["publication_id"] for i in ai(db, cid)["items"]] == [str(a)]
    web.cookies.clear()
    assert web.get("/api/site/articles-ai", headers=H).status_code == 401
