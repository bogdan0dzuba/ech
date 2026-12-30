"""Просьба Яндексу обойти новую статью и страницу после правки (Issue #2053): когда просим, когда нет, что помним."""
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from test_article_results import published
from test_numbers_summary import lines_of, summary
from test_webmaster_collect import HOST, SITE, SM_URL, FakeSite, FakeWm, collect, journal, resp, urlset
from test_webmaster_collect import setup_client as _setup
from test_webmaster_sitemap_api import BASE, api_with

from echo_api import site_probe
from echo_api import webmaster_recrawl as wr
from echo_api.models import ArticleResult, AuditLog, Connection, PageEdit, Site, SiteEdit, now
from echo_api.yandex_api import ApiError, YandexApi, _http_call

T0 = datetime(2026, 11, 1, 3, tzinfo=UTC)
DAY = timedelta(days=1)
WRITE = "webmaster:hostinfo webmaster:verify"
HTML = [("Content-Type", "text/html")]


def setup_client(web, db, gw, scope=WRITE):
    got = _setup(web, db, gw, scope=scope)
    granted(db, T0 - 10 * DAY)
    return got


def granted(db, at):
    """Яндекс выдал доступ в этот день (по умолчанию у подключения сегодняшний, а здесь свои часы)."""
    db.execute(text("UPDATE connection SET refreshed_at = :t"), {"t": at})
    db.commit()


def page(url, body=b"<html><title>a</title></html>", status=200, **kw):
    return resp(url, status, body, kw.pop("headers", HTML), **kw)


def site(*slugs, **special):
    urls = [SITE + "/%s/" % s for s in slugs]
    pages = {u: page(u) for u in urls}
    pages[SM_URL] = resp(SM_URL, body=urlset("/", *["/%s/" % s for s in slugs]))
    return FakeSite(pages | special)


def asked(api):
    return [c[3] for c in api.calls if c[0] == "recrawl"]


def notes(db, cid):
    return [(r.detail["result"], r.detail["reason"]) for r in journal(db, cid, wr.ACTION)]


def go(gw, api, fetch, at=T0):
    return collect(gw, api, fetch=fetch, clock=lambda: at)


def articles(db, cid, *slugs):
    return [published(db, cid, s, (T0 - timedelta(days=3 + i)).date()) for i, s in enumerate(slugs)]


# ---- вызов Яндекса ------------------------------------------------------------------------------------------------

def test_request_body_and_answers():
    api, rec = api_with((202, {"task_id": "7", "quota_remainder": 12}))
    assert api.webmaster_recrawl("T", HOST, SITE + "/a/") == {"already": False, "left": 12}
    method, url, _, body = rec.calls[1]
    assert (method, url, body) == ("POST", BASE + "recrawl/queue", {"url": SITE + "/a/"})
    for left in ("5", -1, True, None):  # непонятный остаток не выдаем за число
        api, _ = api_with((200, {"quota_remainder": left}))
        assert api.webmaster_recrawl("T", HOST, SITE + "/a/") == {"already": False, "left": None}
    api, _ = api_with((409, {"error_code": "URL_ALREADY_ADDED"}))
    assert api.webmaster_recrawl("T", HOST, SITE + "/a/") == {"already": True, "left": None}


@pytest.mark.parametrize("reply, code, error", [
    ((409, {"error_code": "OTHER"}), "unavailable", "OTHER"), ((409, {}), "unavailable", None),
    ((403, {"error_code": "ACCESS_FORBIDDEN"}), "forbidden", "ACCESS_FORBIDDEN"),
    ((404, {"error_code": "HOST_NOT_VERIFIED"}), "unavailable", "HOST_NOT_VERIFIED"),
    ((400, {"error_code": "INVALID_URL"}), "bad_url", "INVALID_URL"), ((401, {}), "token_rejected", None)])
def test_refusals_keep_the_code(reply, code, error):
    api, _ = api_with(reply)
    with pytest.raises(ApiError) as e:
        api.webmaster_recrawl("T", HOST, SITE + "/a/")
    assert (e.value.code, e.value.error_code) == (code, error)


@pytest.mark.parametrize("url", ["", "ftp://example.ru/", SITE + "/a b/", SITE + "/a/#x", "https://u:p@example.ru/",
                                 None, SITE + "/" + "a" * 2050])
def test_strange_address_is_not_sent(url):
    api, rec = api_with()
    with pytest.raises(ApiError) as e:
        api.webmaster_recrawl("T", HOST, url)
    assert e.value.code == "bad_url" and rec.calls == []


def test_daily_quota_is_told_from_other_limits():
    import io
    import urllib.error
    from unittest import mock

    for body, code in ((b'{"error_code": "QUOTA_EXCEEDED"}', "QUOTA_EXCEEDED"), (b"<html>", None), (b"", None)):
        refusal = urllib.error.HTTPError("https://x", 429, "", {"Retry-After": "60"}, io.BytesIO(body))
        with mock.patch("echo_api.yandex_api._OPENER.open", side_effect=refusal), pytest.raises(ApiError) as e:
            _http_call("POST", "https://x", {}, {})
        assert (e.value.code, e.value.retry_after, e.value.error_code) == ("rate_limited", 60, code)
    assert callable(YandexApi().webmaster_recrawl)


# ---- когда просим -------------------------------------------------------------------------------------------------

def test_new_article_is_asked_once_and_the_answer_is_remembered(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    articles(db, cid, "a", "b")
    api, fetch = FakeWm(), site("a", "b")
    counts = go(gw, api, fetch)
    assert asked(api) == [SITE + "/a/", SITE + "/b/"] and counts["recrawl_ok"] == 2  # новые первыми
    assert notes(db, cid) == [("ok", "new")] * 2
    rows = journal(db, cid, wr.ACTION)
    assert all("example" not in r.object_id + str(r.detail) and r.actor_role == "system" for r in rows)
    assert rows[0].created_at == T0
    for later in (DAY, 40 * DAY):
        go(gw, api, fetch, T0 + later)
    assert len(asked(api)) == 2


def test_article_already_in_search_or_elsewhere_is_not_asked(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    articles(db, cid, "a")
    published(db, cid, "gone", T0.date() - DAY, withdrawn=True)
    published(db, cid, "sub", T0.date() - DAY, url="https://blog.example.ru/sub/")
    api = FakeWm()
    api.listing = {"urls": [SITE + "/a/"], "total": 1, "complete": True}
    assert not [k for k in go(gw, api, site("a")) if k.startswith("recrawl")] and asked(api) == []
    row = db.scalar(select(ArticleResult).where(ArticleResult.source == "yandex_index"))
    row.subject = "https:old.example:443"  # состояние прежнего сайта Вебмастера о нынешнем не говорит
    db.commit()
    assert [p.url for p in wr.wanted(db, cid, "example.ru", HOST, T0)[0]] == [SITE + "/a/"]


def test_nothing_of_another_client_counts(web, db, gw):
    """Сосед с тем же адресом сайта: его статьи, правки, журнал и состояние поиска на нас не влияют, и наоборот."""
    from test_metrika_collect import make_client

    cid, _ = setup_client(web, db, gw)
    other = make_client(db, n=9, counter=555, url=SITE)
    granted(db, T0 - 10 * DAY)
    theirs = published(db, other, "a", (T0 - DAY).date())
    edited(db, other, SITE + "/a/", T0 - DAY)
    repo_edited(db, other, "b", T0 - DAY)
    assert wr.wanted(db, cid, "example.ru", HOST, T0)[0] == []
    assert {(p.url, p.why) for p in wr.wanted(db, other, "example.ru", HOST, T0)[0]} == {
        (SITE + "/a/", "new"), (SITE + "/b/", "changed")}
    k = wr.key(SITE + "/a/")
    for result in ("ok", "forbidden"):
        db.add(AuditLog(client_id=other, actor_role="system", action=wr.ACTION, object_id=k, created_at=T0 - DAY / 2,
                        detail={"result": result, "reason": "new", "site": wr.site_key(HOST)}))
    db.add(ArticleResult(client_id=other, publication_id=theirs, source="yandex_index", span="index", subject=HOST,
                         state="in_search", status="ok", attempted_at=now()))
    db.commit()
    articles(db, cid, "a")
    assert wr.wanted(db, other, "example.ru", HOST, T0)[2]
    pages, left, refused = wr.wanted(db, cid, "example.ru", HOST, T0)
    assert ([p.why for p in pages], left, refused) == (["new"], wr.PER_DAY, False)
    assert wr.summary(db, cid) == {"accepted": 0, "refused": 0, "in_search": 0, "last": None, "at": None}
    assert wr.summary(db, other)["in_search"] == 1


def edited(db, cid, url, at, back=None):
    s = db.scalar(select(Site).where(Site.client_id == cid))
    db.add(SiteEdit(client_id=cid, site_id=s.id, post_id=1, post_url=url, field="title", before_value="a",
                    after_value="b", before_modified="x", before_sha="0" * 64, status="verified", expires_at=now(),
                    verified_at=at, rolled_back_at=back))
    db.commit()


def test_page_is_asked_again_after_our_edit_and_after_its_return(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    articles(db, cid, "a")
    api, fetch = FakeWm(), site("a", "old", **{SITE + "/a": page(SITE + "/a")})
    go(gw, api, fetch)
    edited(db, cid, SITE + "/a", T0 + DAY)  # без косой черты на конце: та же страница
    edited(db, cid, SITE + "/old/", None)  # правка еще не на сайте
    go(gw, api, fetch, T0 + 2 * DAY)
    go(gw, api, fetch, T0 + 3 * DAY)
    assert notes(db, cid) == [("ok", "new"), ("ok", "changed")] and len(asked(api)) == 2
    edited(db, cid, SITE + "/a/", T0 + DAY, back=T0 + 4 * DAY)
    go(gw, api, fetch, T0 + 5 * DAY)
    assert notes(db, cid)[2:] == [("ok", "changed")]


def repo_edited(db, cid, slug, at):
    s = db.scalar(select(Site).where(Site.client_id == cid))
    db.add(PageEdit(client_id=cid, site_id=s.id, url=SITE + "/%s/" % slug, slug=slug, repo="o/r", path=slug + ".md",
                    before_title="a", after_title="b", before_tokens={}, after_tokens={}, before_blob="0" * 40,
                    after_blob="1" * 40, preview_sha="0" * 64, mark="m", status="verified", expires_at=now(),
                    verified_at=at))
    db.commit()


def test_repository_edit_counts_and_old_edit_does_not(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    repo_edited(db, cid, "fresh", T0 - DAY)
    repo_edited(db, cid, "old", T0 - 31 * DAY)
    api = FakeWm()
    go(gw, api, site("fresh", "old"))
    assert asked(api) == [SITE + "/fresh/"] and notes(db, cid) == [("ok", "changed")]


# ---- когда не просим ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("answer, result", [
    (page(SITE + "/a/", status=404), "page_not_found"), (page(SITE + "/a/", status=500), "page_down"),
    (page(SITE + "/a/", b'<html><meta name="robots" content="noindex"></html>'), "page_noindex"),
    (page(SITE + "/a/", status=500), "page_down")])
def test_page_a_robot_should_not_see_is_not_shown(web, db, gw, answer, result):
    cid, _ = setup_client(web, db, gw)
    articles(db, cid, "a")
    api = FakeWm()
    bad = site("a", **{SITE + "/a/": answer})
    counts = go(gw, api, bad)
    assert asked(api) == [] and notes(db, cid) == [(result, "new")] and counts["recrawl_" + result] == 1
    go(gw, api, site("a"), T0 + timedelta(minutes=5))  # повторный запуск в тот же день попытку не тратит
    assert len(notes(db, cid)) == 1 and asked(api) == []
    assert wr.wanted(db, cid, "example.ru", HOST, T0)[1] == wr.PER_DAY  # Яндекс не просили, доля цела
    go(gw, api, site("a"), T0 + DAY)  # исправили: просим
    assert notes(db, cid)[1:] == [("ok", "new")]


def test_page_closed_by_robots_is_not_shown(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    articles(db, cid, "a", "b")
    api, plain = FakeWm(), [("Content-Type", "text/plain")]

    def robots(text, **kw):
        return {SITE + "/robots.txt": page(SITE + "/robots.txt", text, headers=plain, **kw)}

    go(gw, api, site("a", "b", **robots(b"User-agent: Googlebot\nDisallow: /\n\nUser-agent: Yandex\nDisallow: /a/")))
    assert asked(api) == [SITE + "/b/"] and notes(db, cid) == [("page_blocked", "new"), ("ok", "new")]
    shown = site("a", **robots(b"<html>User-agent: *\nDisallow: /</html>"))  # вместо файла страница: запретов нет
    go(gw, api, shown, T0 + DAY)
    assert asked(api)[1:] == [SITE + "/a/"]


@pytest.mark.parametrize("robots", [site_probe.ProbeError("timeout", "x"), page(SITE + "/robots.txt", status=502)])
def test_silent_site_does_not_burn_attempts(web, db, gw, robots):
    cid, _ = setup_client(web, db, gw)
    articles(db, cid, "a", "b")
    api, fetch = FakeWm(), site("a", "b", **{SITE + "/robots.txt": robots})
    counts = go(gw, api, fetch)
    assert counts["recrawl_site_down"] == 1 and asked(api) == [] and notes(db, cid) == []
    assert SITE + "/a/" not in fetch.calls


def test_incomplete_list_of_yandex_speaks_only_for_new_articles(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    published(db, cid, "old", (T0 - 31 * DAY).date())
    published(db, cid, "new", (T0 - 30 * DAY).date())
    api = FakeWm()
    api.listing = {"urls": [], "total": 9000, "complete": False}
    go(gw, api, site("old", "new"))
    assert asked(api) == [SITE + "/new/"]
    api.listing = {"urls": [], "total": 0, "complete": True}
    go(gw, api, site("old", "new"), T0 + DAY)
    assert asked(api)[1:] == [SITE + "/old/"]


def test_own_error_does_not_spoil_the_run(web, db, gw, monkeypatch):
    from echo_api import webmaster_collect as wc

    setup_client(web, db, gw)
    monkeypatch.setattr(wr, "wanted", lambda *a: 1 / 0)
    monkeypatch.setattr(wr, "summary", lambda *a: 1 / 0)
    counts = go(gw, FakeWm(), site("a"))
    assert counts["recrawl_error"] == 1 and not wc.failed(counts)
    assert not lines_of(summary(db), "yandex recrawl") and lines_of(summary(db), "page watch")


def test_site_that_shuts_only_us_out_is_still_asked(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    articles(db, cid, "a")
    api = FakeWm()
    go(gw, api, site("a", **{SITE + "/a/": page(SITE + "/a/", status=403)}))
    assert notes(db, cid) == [("ok", "new")]


def test_daily_share_and_yandex_remainder(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    slugs = ["s%d" % i for i in range(8)]
    articles(db, cid, *slugs)
    api, fetch = FakeWm(), site(*slugs)
    counts = go(gw, api, fetch)
    assert len(asked(api)) == wr.PER_DAY == 5 and counts["recrawl_daily_limit"] == 1
    go(gw, api, fetch, T0 + timedelta(hours=1))
    assert len(asked(api)) == 5  # второй запуск за день доли не прибавляет
    api.recrawl_answer = {"already": False, "left": 0}  # у Яндекса больше нет: клиент просит и сам
    go(gw, api, fetch, T0 + DAY)
    go(gw, api, fetch, T0 + DAY + timedelta(hours=1))  # остаток 0 помним до завтра
    assert len(asked(api)) == 6
    api.recrawl_answer = {"already": True, "left": None}
    go(gw, api, fetch, T0 + 2 * DAY)
    assert len(asked(api)) == 8 and notes(db, cid)[-1] == ("known", "new")
    go(gw, api, fetch, T0 + 3 * DAY)
    assert len(asked(api)) == 8  # уже в очереди: больше не просим


def test_quota_answer_waits_for_tomorrow_and_does_not_stop_the_client(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    articles(db, cid, "a", "b")
    api, fetch = FakeWm(), site("a", "b")
    limited = ApiError("rate_limited", 3600)
    limited.error_code = "QUOTA_EXCEEDED"
    api.fail["recrawl"] = [limited]
    counts = go(gw, api, fetch)
    assert len(asked(api)) == 1 and notes(db, cid) == [("quota_exceeded", "new")]
    assert counts["recrawl_code_quota_exceeded"] == 1
    assert not any(k.startswith("stopped") for k in counts)
    go(gw, api, fetch, T0 + timedelta(minutes=5))
    assert len(asked(api)) == 1  # сегодня больше не просим
    go(gw, api, fetch, T0 + DAY)
    assert len(asked(api)) == 3


def test_used_up_quota_does_not_spend_attempts(web, db, gw):
    """Клиент сам каждый день выбирает предел: статья без просьбы не остается."""
    cid, _ = setup_client(web, db, gw)
    articles(db, cid, "a")
    api, fetch = FakeWm(), site("a")
    for i in range(wr.TRIES + 1):
        limited = ApiError("rate_limited", 3600)
        limited.error_code = "QUOTA_EXCEEDED"
        api.fail["recrawl"] = [limited]
        go(gw, api, fetch, T0 + i * DAY)
    go(gw, api, fetch, T0 + (wr.TRIES + 1) * DAY)
    assert notes(db, cid) == [("quota_exceeded", "new")] * (wr.TRIES + 1) + [("ok", "new")]


def test_other_limit_pauses_the_client(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    articles(db, cid, "a", "b")
    api, fetch = FakeWm(), site("a", "b")
    api.fail["recrawl"] = [ApiError("rate_limited", 3600)]
    counts = go(gw, api, fetch)
    assert counts["stopped_rate_limited"] == 1 and notes(db, cid) == []
    assert go(gw, api, fetch, T0 + timedelta(minutes=5))["rate_limit_wait"] == 1 and len(asked(api)) == 1


def refusal(code, error=None, status=None):
    e = ApiError(code, status=status)
    e.error_code = error
    return e


@pytest.mark.parametrize("error, result", [
    (("forbidden", "ACCESS_FORBIDDEN", 403), "forbidden"),
    (("unavailable", "HOST_NOT_VERIFIED", 404), "host_not_verified")])
def test_no_right_is_asked_again_only_in_a_week(web, db, gw, error, result):
    cid, _ = setup_client(web, db, gw)
    articles(db, cid, "a", "b")
    api, fetch = FakeWm(), site("a", "b")
    api.fail["recrawl"] = [refusal(*error)]
    go(gw, api, fetch)
    assert notes(db, cid) == [(result, "new")] and len(asked(api)) == 1
    assert go(gw, api, fetch, T0 + 6 * DAY)["recrawl_refused_wait"] == 1 and len(asked(api)) == 1
    go(gw, api, fetch, T0 + 8 * DAY)
    assert len(asked(api)) == 3


@pytest.mark.parametrize("how", ["token", "site"])
def test_refusal_ends_with_new_access_or_another_site(web, db, gw, how):
    cid, _ = setup_client(web, db, gw)
    articles(db, cid, "a")
    api = FakeWm()
    api.fail["recrawl"] = [refusal("forbidden", "ACCESS_FORBIDDEN", 403)]
    go(gw, api, site("a"))
    from test_metrika_collect import make_client

    other = make_client(db, n=9, counter=555, url=SITE)  # новый доступ соседа и доступ к Google отказ не снимают
    db.execute(text("INSERT INTO connection SELECT (jsonb_populate_record(c, jsonb_build_object('id', "
                    "gen_random_uuid(), 'provider', 'google', 'refreshed_at', now()))).* FROM connection c "
                    "WHERE client_id = :c"), {"c": cid})
    db.execute(text("UPDATE connection SET refreshed_at = now() WHERE client_id = :c"), {"c": other})
    db.commit()
    assert wr.wanted(db, cid, "example.ru", HOST, T0 + DAY)[2]
    if how == "token":
        granted(db, T0 + DAY / 2)
    pages, _, refused = wr.wanted(db, cid, "example.ru", HOST if how == "token" else "https:example.ru:8443", T0 + DAY)
    assert not refused and [p.url for p in pages] == [SITE + "/a/"]


def test_failure_is_repeated_next_day_but_not_forever(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    articles(db, cid, "a", "b")
    api, fetch = FakeWm(), site("a", "b")
    api.fail["recrawl"] = refusal("unavailable", status=503)
    go(gw, api, fetch)
    assert len(asked(api)) == 1 and notes(db, cid) == [("yandex_unavailable", "new")]  # Яндекс лежит: вторую не шлем
    api.fail["recrawl"] = refusal("bad_url", "INVALID_URL", 400)
    for i in range(1, 9):
        go(gw, api, fetch, T0 + i * DAY)
    results = [r for r, _ in notes(db, cid)]
    assert results.count("invalid_url") == 2 * wr.TRIES - 1
    go(gw, api, fetch, T0 + 32 * DAY)
    assert len(asked(api)) > 2 * wr.TRIES  # старые неудачи забыты


@pytest.mark.parametrize("stop", ["scope", "read_only", "hold", "restore"])
def test_no_right_to_write_no_request(web, db, gw, stop, monkeypatch):
    cid, _ = setup_client(web, db, gw, scope="webmaster:hostinfo" if stop == "scope" else WRITE)
    articles(db, cid, "a")
    if stop == "read_only":
        conn = db.scalar(select(Connection))
        conn.delegated_domain, conn.write_consent_at = "example.ru", None
        db.commit()
    if stop == "hold":
        db.execute(text("UPDATE client SET status = 'suspended'"))
        db.commit()
    if stop == "restore":
        from echo_api.publishing import restore_guard
        monkeypatch.setattr(restore_guard, "outbound_block", lambda db: "x")
    api = FakeWm()
    fetch = site("a")
    counts = go(gw, api, fetch)
    assert asked(api) == [] and notes(db, cid) == []
    assert SITE + "/a/" not in str(fetch.calls)  # и страницу зря не читаем
    want = {"scope": "permission_missing", "read_only": "permission_missing", "hold": "hold", "restore": "restore_hold"}
    assert counts["recrawl_" + want[stop]] == 1


def test_access_revoked_while_reading_the_page(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    articles(db, cid, "a")
    fetch = site("a")

    def read(url, *a, **kw):
        if url.endswith("/a/"):
            db.execute(text("UPDATE client SET status = 'suspended'"))
            db.commit()
        return fetch(url, *a, **kw)

    api = FakeWm()
    counts = go(gw, api, read)
    assert asked(api) == [] and counts["recrawl_hold"] == 1 and notes(db, cid) == []


def test_out_of_time_is_not_a_failure(web, db, gw, monkeypatch):
    from echo_api import webmaster_collect as wc
    from echo_api.collect_budget import Budget

    cid, _ = setup_client(web, db, gw)
    articles(db, cid, "a")
    monkeypatch.setattr(wc.ClientRun, "sitemap", lambda self: setattr(self, "budget", Budget(0)))
    api = FakeWm()
    counts = go(gw, api, site("a"))
    assert counts["recrawl_timeout"] == 1 and asked(api) == [] and not wc.failed(counts)


# ---- сводка сервера -----------------------------------------------------------------------------------------------

def test_summary_shows_accepted_and_found_without_addresses(web, db, gw):
    cid, _ = setup_client(web, db, gw)

    def line():
        return lines_of(summary(db), "yandex recrawl")[0].strip()

    assert line() == "yandex recrawl: accepted=0 in_search=0 refused=0 last=- at=-"
    a, b = articles(db, cid, "a", "b")
    api = FakeWm()
    api.fail["recrawl"] = [None, refusal("bad_url", "INVALID_URL", 400)]
    go(gw, api, site("a", "b"))
    assert line() == "yandex recrawl: accepted=1 in_search=0 refused=1 last=invalid_url at=2026-11-01T03:00Z"
    db.execute(text("UPDATE article_result SET state = 'in_search' WHERE publication_id = :p"), {"p": a})
    db.commit()
    assert "accepted=1 in_search=1 refused=1" in line()
