"""Страницы и статьи сайта по данным Метрики (решение 857): ключ страницы, отчет по странице входа, снимки периодов,
ответ GET /api/site/pages, группы «Статьи Echo AI», «Статьи блога», «Страницы», сводка без значений. Яндекс не
вызывается: поддельная Метрика World из test_metrika_collect."""
import logging
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select, update
from test_metrika_collect import World, make_client
from test_publisher import new_article, pub

from echo_api import metrika_collect, numbers_summary
from echo_api import site_pages as sp
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import Article, Connection, ServicePackage, Site, SiteIndexPage, SitePageWindow, now
from echo_api.yandex_api import ApiError

H = {"Origin": ORIGIN}
SITE = "https://site1.example.ru"


@pytest.fixture
def world():
    return World()


def last_day():
    return metrika_collect.period(now())[1].date()


def collect(gw, world, cid, budget=None, notes=None):
    return metrika_collect.collect_client(session_factory(), gw, world.api(), cid, budget, notes)


def days(n, rows_of_day, start=0):
    """Строки отчета страниц за n дней до последнего дня окна (start: сдвиг назад): rows_of_day(i) -> строки без дня."""
    last = last_day()
    out = []
    for i in range(start, start + n):
        out.extend((last - timedelta(days=i), *r) for r in rows_of_day(i))
    return out


def report(db, cid, period="28"):
    db.expire_all()
    return sp.report(db, cid, period)


def row(body, path):
    return next(r for r in body["rows"] if r["path"] == path)


def publish(db, cid, slug, url, day, title="Наша статья"):
    aid = new_article(db, cid, slug=slug)
    db.get(Article, aid).title = title
    p = pub(db, aid)
    p.status, p.url = "published", url
    p.published_at = datetime(day.year, day.month, day.day, 9, 0, tzinfo=UTC)
    db.commit()
    return p.id


# ---- ключ страницы ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("url,key", [
    ("https://www.Site1.example.ru/blog/post/", "site1.example.ru/blog/post"),
    ("http://site1.example.ru:8080/blog/post?utm_source=x&yclid=1#top", "site1.example.ru/blog/post"),
    ("https://site1.example.ru/?p=123&utm_medium=y", "site1.example.ru?p=123"),
    ("https://site1.example.ru/?page_id=7&p=5", "site1.example.ru?p=5&page_id=7"),
    ("https://site1.example.ru/unsubscribe?email=ivan@example.ru", "site1.example.ru/unsubscribe"),  # почта не хранится
    ("https://site1.example.ru/?p=abc", "site1.example.ru"),  # номер записи только цифрами
    ("https://site1.example.ru/", "site1.example.ru"),
    ("https://сайт.рф/Статья/", "xn--80aswg.xn--p1ai/Статья"),
    ("https://site1.example.ru/%D0%B1%D0%BB%D0%BE%D0%B3/", "site1.example.ru/блог"),
    ("site1.example.ru/a", "site1.example.ru/a"),
    ("", None), (None, None), ("https://", None),
    ("https://site1.example.ru/" + "a" * 500, None),  # длинный путь не храним
    ("https://site1.example.ru/a%0Ab", None),  # управляющие знаки
])
def test_page_key(url, key):
    assert sp.page_key(url) == key


def test_own_host_and_display():
    hosts = frozenset({"site1.example.ru"})
    assert sp.own_host("site1.example.ru/a", hosts) and sp.own_host("blog.site1.example.ru/a", hosts)
    assert not sp.own_host("site1.example.ru.evil.example/a", hosts) and not sp.own_host("xsite1.example.ru", hosts)
    assert sp._display("site1.example.ru", "site1.example.ru") == ("/", "https://site1.example.ru/")
    assert sp._display("site1.example.ru?p=5", "site1.example.ru") == ("/?p=5", "https://site1.example.ru/?p=5")
    assert sp._display("blog.site1.example.ru/x", "site1.example.ru") == ("blog.site1.example.ru/x",
                                                                          "https://blog.site1.example.ru/x")


def test_bounds():
    last = last_day()
    (cur, prev) = sp.bounds("28", last, None)
    assert cur == (last - timedelta(days=27), last) and prev == (last - timedelta(days=55), last - timedelta(days=28))
    assert sp.bounds("start", last, None) == "start_unknown"
    assert sp.bounds("start", last, last + timedelta(days=1)) == "too_early"
    assert sp.bounds("start", last, last - timedelta(days=9)) == ((last - timedelta(days=9), last), None)


# ---- сбор ---------------------------------------------------------------------------------------------------------

PAGE_ROWS = [
    ("organic", SITE + "/", 5, {1: 1}),
    ("direct", SITE + "/", 3, {}),
    ("organic", SITE + "/blog/staraya-statya/?utm_source=x", 4, {1: 2}),
    ("organic", "https://www.site1.example.ru/blog/staraya-statya/", 1, {}),  # тот же адрес через www
    ("referral", SITE + "/ceny", 2, {}),
    ("organic", "https://translate.goog/site1", 1, {}),  # чужое имя сайта: без адреса
    ("direct", None, 1, {}),  # Метрика не дала адрес входа
]


def setup_client(db, world, picked=(1,), rows=None, blog=SITE + "/blog", **kw):
    cid = make_client(db, picked=list(picked) or None, url=SITE, blog_url=blog, blog_place="path" if blog else None)
    world.add(111, "TOKEN-A", goals=list(picked), pages=rows if rows is not None else days(56, lambda i: PAGE_ROWS),
              **kw)
    return cid


def test_collect_writes_all_periods_and_report_groups(db, gw, world):
    cid = setup_client(db, world)
    publish(db, cid, "nasha", SITE + "/blog/nasha/", last_day() - timedelta(days=40))
    assert collect(gw, world, cid) == "ok"
    db.expire_all()
    rows = {r.period: r for r in db.scalars(select(SitePageWindow).where(SitePageWindow.client_id == cid))}
    assert set(rows) == {"28", "90", "start"}
    assert rows["28"].status == "ok" and rows["start"].status == "skipped" and rows["start"].error == "start_unknown"
    body = report(db, cid)
    assert body["status"] == "ok" and body["reason"] is None and body["origin"] == "Яндекс Метрика"
    assert body["leads"] == "ok" and body["previous_range"] is not None
    home = row(body, "/")
    assert (home["group"], home["visits"], home["search"], home["leads"]) == ("pages", 8 * 28, 5 * 28, 28)
    assert home["previous"] == {"visits": 8 * 28, "search": 5 * 28, "leads": 28}
    old = row(body, "/blog/staraya-statya")
    assert (old["group"], old["visits"], old["search"], old["leads"]) == ("blog", 5 * 28, 5 * 28, 2 * 28)
    assert row(body, "/ceny")["search"] == 0
    ours = row(body, "/blog/nasha")  # наша статья без визитов: полный отчет, значит 0, а не «нет данных»
    assert (ours["group"], ours["visits"], ours["title"]) == ("echo", 0, "Наша статья") and ours["published_on"]
    groups = {g["key"]: g for g in body["groups"]}
    assert groups["blog"]["pages"] == 1 and groups["echo"]["pages"] == 1 and groups["pages"]["pages"] == 2
    assert body["total"]["visits"] == 17 * 28 and body["total"]["search"] == 11 * 28
    assert body["other"]["visits"] == 28 and body["no_page"]["visits"] == 28
    assert sum(r["visits"] for r in body["rows"]) + body["other"]["visits"] + body["no_page"]["visits"] == \
        body["total"]["visits"]
    assert "translate" not in str(body) and "utm" not in str(body)
    assert report(db, cid, "start")["reason"] == "start_unknown"
    with pytest.raises(sp.ReportError):
        report(db, cid, "30")


def test_start_period_from_service_package_has_no_previous(db, gw, world):
    cid = setup_client(db, world)
    db.add(ServicePackage(client_id=cid, plan_title="Тест", articles_per_month=4, term_months=6,
                          started_on=last_day() - timedelta(days=9)))
    db.commit()
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid, "start")
    assert body["status"] == "ok" and body["range"]["from"] == (last_day() - timedelta(days=9)).isoformat()
    assert body["previous_reason"] == "no_previous_for_start" and row(body, "/")["previous"] is None
    assert row(body, "/")["visits"] == 8 * 10


def test_leads_not_chosen_are_not_zero(db, gw, world):
    cid = setup_client(db, world, picked=())
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid)
    assert body["leads"] == "not_chosen" and row(body, "/")["leads"] is None and body["total"]["leads"] is None
    assert all(g["leads"] is None for g in body["groups"])


def test_previous_window_before_first_visit_is_not_compared(db, gw, world):
    """Визиты только последние 30 дней: прежнее окно 28 дней начато до первого визита и не сравнивается."""
    from echo_api.models import SiteTrafficDay
    cid = setup_client(db, world, rows=days(30, lambda i: PAGE_ROWS))
    assert collect(gw, world, cid) == "ok"
    first = last_day() - timedelta(days=29)
    # разрез по источнику хранит 182 дня, в том числе нулевые дни до счетчика; визиты с first
    db.execute(update(SiteTrafficDay).where(SiteTrafficDay.client_id == cid, SiteTrafficDay.bucket == "total",
                                            SiteTrafficDay.day >= first).values(visits=5))
    db.commit()
    body = report(db, cid)
    assert body["previous_reason"] == "before_first_visit" and body["previous_range"] is None
    assert row(body, "/")["previous"] is None and body["total"]["previous"] is None


def test_previous_window_without_visits_is_not_compared(db, gw, world):
    cid = setup_client(db, world, rows=days(28, lambda i: PAGE_ROWS))
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid)
    assert body["previous_reason"] == "no_visits_in_previous" and row(body, "/")["previous"] is None


def test_page_missing_in_complete_previous_window_is_zero(db, gw, world):
    rows = days(28, lambda i: PAGE_ROWS) + days(28, lambda i: [("direct", SITE + "/", 2, {})], start=28)
    cid = setup_client(db, world, rows=rows)
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid)
    assert row(body, "/ceny")["previous"] == {"visits": 0, "search": 0, "leads": 0}
    assert row(body, "/")["previous"]["visits"] == 56


def test_truncated_snapshot_rest_and_unknown_previous(db, gw, world, monkeypatch):
    monkeypatch.setattr(sp, "TOP_ROWS", 2)
    many = [("organic", SITE + "/p%d" % n, 10 - n, {}) for n in range(5)]
    cid = setup_client(db, world, picked=(), rows=days(56, lambda i: many))
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid)
    assert [r["path"] for r in body["rows"]] == ["/p0", "/p1"]
    assert body["rest"] == {"pages": 3, "visits": (8 + 7 + 6) * 28, "search": (8 + 7 + 6) * 28, "leads": None}
    assert row(body, "/p0")["previous"]["visits"] == 10 * 28  # есть в прежнем снимке


def test_title_from_site_index(db, gw, world):
    cid = setup_client(db, world)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    db.add(SiteIndexPage(client_id=cid, url=SITE + "/blog/staraya-statya/", site_id=site.id, kind="page",
                         title="Старая статья блога"))
    db.commit()
    assert collect(gw, world, cid) == "ok"
    assert row(report(db, cid), "/blog/staraya-statya")["title"] == "Старая статья блога"


def test_blog_root_is_not_a_blog_section_and_names_are_guessed(db, gw, world):
    rows = days(28, lambda i: PAGE_ROWS + [("organic", SITE + "/news/x", 1, {}), ("organic", SITE + "/blog", 1, {}),
                                           ("organic", SITE + "/catalog/x", 1, {})])
    cid = setup_client(db, world, blog=SITE + "/", rows=rows)
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid)
    assert body["blog_url"] is None and body["blog_by"] == "path_names"
    groups = {r["path"]: r["group"] for r in body["rows"]}
    assert groups["/news/x"] == groups["/blog/staraya-statya"] == "blog"
    assert groups["/blog"] == groups["/catalog/x"] == groups["/"] == "pages"  # список статей это страница


def test_blog_section_from_site_wins_over_names(db, gw, world):
    rows = days(28, lambda i: PAGE_ROWS + [("organic", SITE + "/news/x", 1, {}), ("organic", SITE + "/blog", 1, {})])
    cid = setup_client(db, world, rows=rows)
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid)
    assert body["blog_by"] == "site" and body["blog_url"] == SITE + "/blog"
    groups = {r["path"]: r["group"] for r in body["rows"]}
    assert groups["/news/x"] == "pages" and groups["/blog"] == "pages" and groups["/blog/staraya-statya"] == "blog"


@pytest.mark.parametrize("kw,code", [
    ({"pages_sampled": True}, "sampled"),
    ({"pages_totals": [1.0, 1.0]}, "totals_more"),
    ({"pages_page": 1}, "too_many_rows"),  # 7 строк по одной на страницу отчета больше MAX_PAGES
])
def test_report_that_cannot_be_accepted_keeps_old_snapshot(db, gw, world, kw, code):
    cid = setup_client(db, world)
    assert collect(gw, world, cid) == "ok"
    before = report(db, cid)
    for k, v in kw.items():
        world.counters[111][k] = v
    notes = Counter()
    assert collect(gw, world, cid, notes=notes) == "ok"  # итоги Метрики и разрезы этим не отменяются
    assert notes["pages_bad_response"] >= 1
    db.expire_all()
    win = db.get(SitePageWindow, (cid, "28"))
    assert win.status == "error" and win.error == "bad_response:" + code and win.data is not None
    after = report(db, cid)
    assert after["status"] == "error" and after["reason"] == "bad_response"
    assert after["rows"] == before["rows"]  # прежний снимок со своими датами


def test_yandex_refusal_is_a_note_not_a_failure(db, gw, world):
    cid = setup_client(db, world)
    world.fail[(111, "pages")] = ApiError("unavailable")
    notes = Counter()
    assert collect(gw, world, cid, notes=notes) == "ok"
    assert notes["pages_yandex_unavailable"] == 1 and not metrika_collect.failed(notes)
    assert report(db, cid)["reason"] == "yandex_unavailable"


def test_our_error_fails_the_run(db, gw, world, monkeypatch):
    cid = setup_client(db, world)

    def boom(*a, **k):
        raise ApiError("bad_dimension")

    monkeypatch.setattr(sp, "fetch", boom)
    counts = Counter()
    outcome = collect(gw, world, cid, notes=counts)
    counts[outcome] += 1
    assert outcome == "pages_error" and metrika_collect.failed(counts)


def test_counter_change_hides_old_snapshot(db, gw, world):
    cid = setup_client(db, world)
    assert collect(gw, world, cid) == "ok"
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.metrika_counter_id = 222
    db.commit()
    body = report(db, cid)
    assert body["status"] == "no_data" and body["reason"] == "subject_changed" and body["rows"] == []


def test_stale_snapshot_is_marked(db, gw, world):
    cid = setup_client(db, world)
    assert collect(gw, world, cid) == "ok"
    win = db.get(SitePageWindow, (cid, "28"))
    win.fetched_at = win.tried_at = now() - timedelta(days=sp.FRESH_DAYS + 1)
    db.commit()
    assert report(db, cid)["status"] == "stale"


def test_needs_action_connection(db, gw, world):
    cid = setup_client(db, world)
    assert collect(gw, world, cid) == "ok"
    conn = db.scalar(select(Connection).where(Connection.client_id == cid))
    conn.status, conn.reason = "needs_action", "refresh_rejected"
    db.commit()
    body = report(db, cid)
    assert body["status"] == "action_required" and body["reason"] == "refresh_rejected"


def test_no_visits_at_all_is_no_data(db, gw, world):
    cid = setup_client(db, world, rows=[])
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid)
    assert body["status"] == "no_data" and body["reason"] == "no_visits_yet" and body["rows"] == []


def test_older_run_does_not_overwrite_newer(db, gw, world):
    cid = setup_client(db, world)
    assert collect(gw, world, cid) == "ok"
    db.expire_all()
    win = db.get(SitePageWindow, (cid, "28"))
    newer = win.tried_at
    site = db.scalar(select(Site).where(Site.client_id == cid))
    sp._save(db, cid, site.id, "28", "111", newer - timedelta(minutes=5), error="error")
    db.expire_all()
    assert db.get(SitePageWindow, (cid, "28")).status == "ok"


def test_values_and_addresses_are_not_logged(db, gw, world, caplog):
    rows = days(3, lambda i: [("organic", SITE + "/secret-page", 987654, {1: 4321})])
    cid = setup_client(db, world, rows=rows, pages_totals=[1.0, 1.0])
    with caplog.at_level(logging.DEBUG):
        collect(gw, world, cid)
    assert "987654" not in caplog.text and "secret-page" not in caplog.text and "TOKEN-A" not in caplog.text


def test_safe_report_hides_internal_errors(db, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("secret value 123")

    monkeypatch.setattr(sp, "report", boom)
    body = sp.safe_report(db, None, "28")
    assert body["status"] == "error" and body["reason"] == "internal" and body["rows"] == []


# ---- маршрут и режим поддержки --------------------------------------------------------------------------------------


def test_route_over_http(web, db, gw, world):
    sign_in(web)
    cid = db.scalar(select(Connection.client_id))
    db.add(Site(client_id=cid, url=SITE, engine="wordpress", metrika_counter_id=555, blog_url=SITE + "/blog",
                blog_place="path"))
    db.commit()
    world.add(555, "SECRET-ACCESS-TOKEN-123", pages=days(56, lambda i: PAGE_ROWS))
    assert collect(gw, world, cid) == "ok"
    r = web.get("/api/site/pages")
    assert r.status_code == 200 and r.json()["status"] == "ok" and r.json()["period"] == "28"
    assert web.get("/api/site/pages?period=90").json()["period"] == "90"
    assert web.get("/api/site/pages?period=start").json()["reason"] == "start_unknown"
    assert web.get("/api/site/pages?period=30").status_code == 422
    assert "SECRET" not in r.text


def test_route_needs_sign_in(web):
    assert web.get("/api/site/pages").status_code == 401


def test_support_mode_reads_pages_of_the_client_only(web, db, gw, world, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    own = db.scalar(select(Connection.client_id))
    db.add(Site(client_id=own, url="https://own.example.ru", engine="wordpress", metrika_counter_id=555))
    db.commit()
    world.add(555, "SECRET-ACCESS-TOKEN-123", pages=days(28, lambda i: [("direct", "https://own.example.ru/mine",
                                                                           7, {})]))
    assert collect(gw, world, own) == "ok"
    other = make_client(db, 2, token="TOKEN-B", counter=222, url=SITE)
    world.add(222, "TOKEN-B", pages=days(28, lambda i: PAGE_ROWS))
    assert collect(gw, world, other) == "ok"
    assert [r["path"] for r in web.get("/api/site/pages").json()["rows"]] == ["/mine"]
    calls = len(world.calls)
    r = web.post("/api/support/start", json={"client_id": str(other), "reason": "проверка страниц"}, headers=H)
    assert r.status_code == 200, r.text
    seen = web.get("/api/site/pages").json()
    assert seen["status"] == "ok" and "/mine" not in [x["path"] for x in seen["rows"]] and row(seen, "/ceny")
    assert len(world.calls) == calls  # чтение без вызова Яндекса
    olga = TestClient(app, follow_redirects=False)
    sign_in(olga, "code-3")
    assert olga.get("/api/site/pages").json()["reason"] in ("site_missing", "counter_not_selected", None)


# ---- сводка без значений ------------------------------------------------------------------------------------------


def test_numbers_summary_flags_without_values(db, gw, world):
    rows = [(d, *r) for d, *r in days(56, lambda i: PAGE_ROWS) if r[1] is not None and "translate" not in r[1]]
    cid = setup_client(db, world, rows=rows, visits=15 * 28)  # визиты без роботов goals за то же окно 28 дней
    assert collect(gw, world, cid) == "ok"
    line = next(x for x in numbers_summary.run() if "metrika/goals" in x)
    assert "pages=ok pagesum=ok pageown=all pageblog=yes" in line, line
    assert "staraya" not in line and "site1" not in line
    world.counters[111]["human"] = 1
    assert collect(gw, world, cid) == "ok"
    line = next(x for x in numbers_summary.run() if "metrika/goals" in x)
    assert "pagesum=differ" in line
    world.fail[(111, "pages")] = (200, {"data": "x"})
    collect(gw, world, cid)
    line = next(x for x in numbers_summary.run() if "metrika/goals" in x)
    assert "pages=error:bad_response" in line or "pages=error:shape" in line, line
