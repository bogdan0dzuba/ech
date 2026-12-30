"""Результаты по вышедшей статье (Issue #453, решение 126): сборщик Search Console по страницам, состояние в поиске
Яндекса и ответ GET /api/published/results. Google и Яндекс не вызываются: gateway и API подменены."""
import re
from collections import Counter
from datetime import UTC, date, datetime, timedelta

import pytest
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from test_google_metrics import FakeApi as BaseApi
from test_google_metrics import connect, genv, ggw  # noqa: F401  (фикстуры)
from test_publisher import imp, new_article, pub

from echo_api import article_results as ar
from echo_api import article_results_routes, article_review
from echo_api import connections as conns
from echo_api import google_api as ga
from echo_api import google_oauth as g
from echo_api.database import session_factory
from echo_api.google_api import ApiError
from echo_api.models import ArticleDay, ArticleDayPage, ArticleResult, Connection, Publication, Site, now

TODAY = date(2026, 12, 15)
H = {"Origin": ORIGIN}
GSC = {"impressions": 120, "clicks": 7, "ctr": 0.0583, "avg_position": 11.236}
SITE = "sc-domain:example.ru"


class PageApi(BaseApi):
    """gsc_page_totals: ответ по адресу страницы и отрезку из словаря, иначе числа по умолчанию; ошибки из очереди."""

    def __init__(self):
        super().__init__()
        self.page_calls, self.answers, self.errors = [], {}, []

    def gsc_page_totals(self, token, site_url, page_url, start, end):
        self.page_calls.append((token, site_url, page_url, start, end))
        if self.errors:
            raise self.errors.pop(0)
        return self.answers.get((page_url, start, end), GSC if (page_url, start, end) not in self.answers else None)


@pytest.fixture
def papi():
    return PageApi()


def client_of(db):
    return db.scalar(select(Connection.client_id).where(Connection.provider == "yandex"))


def world(web, db, ggw, google=True, gsc=SITE):  # noqa: F811
    sign_in(web)
    if google:
        connect(web, None, ggw)
    cid = client_of(db)
    db.add(Site(client_id=cid, url="https://example.ru", engine="wordpress", gsc_site_url=gsc))
    db.commit()
    return cid


def published(db, cid, slug, day, url=None, withdrawn=False):
    """Статья, вышедшая на сайт `day` (дата UTC): строка публикации в статусе published с адресом."""
    aid = new_article(db, cid, slug=slug)
    row = pub(db, aid)
    row.status, row.url = "published", url or "https://example.ru/%s/" % slug
    row.published_at = datetime(day.year, day.month, day.day, 9, 0, tzinfo=UTC)
    if withdrawn:
        from echo_api.models import Article
        db.get(Article, aid).withdrawn_at = now()
    db.commit()
    return row.id


def collect(cid, ggw, api, today=TODAY):  # noqa: F811
    return ar.collect_one(session_factory(), cid, ggw, api, today)


def rows(db, cid, source="google_search"):
    db.expire_all()
    return {(r.publication_id, r.span): r for r in db.scalars(
        select(ArticleResult).where(ArticleResult.client_id == cid, ArticleResult.source == source))}


# ---- отрезки ----------------------------------------------------------------------------------------------------

def test_spans_and_ready_days():
    s = ar.spans(date(2026, 11, 20))
    assert s["after7"] == (date(2026, 11, 20), date(2026, 11, 26))
    assert s["after28"] == (date(2026, 11, 20), date(2026, 12, 17))
    assert s["before7"] == (date(2026, 11, 13), date(2026, 11, 19))
    assert s["before28"] == (date(2026, 10, 23), date(2026, 11, 19))
    assert ar.ready_on(date(2026, 11, 26)) == date(2026, 12, 1)  # конец + 5 дней запаса


def test_page_pattern_is_anchored_and_escaped():
    def found(page, url):
        return re.search(ga.page_pattern(page), url) is not None

    assert found("https://example.ru/a-b/", "https://example.ru/a-b") and found("https://example.ru/a-b/",
                                                                                "https://www.example.ru/a-b/?gclid=1")
    assert not found("https://example.ru/a-b/", "https://exampleXru/a-b/")
    assert not found("https://example.ru/a-b/", "https://example.ru/a-b/c")
    assert not found("https://example.ru/a-b/", "x https://example.ru/a-b/")
    assert found("https://example.ru/?p=123", "https://example.ru/?p=123")
    assert not found("https://example.ru/?p=123", "https://example.ru/?p=1234")
    assert ga.page_pattern("https://example.ru/a#x") is None  # якорь в адрес страницы не входит
    assert ga.page_pattern("ftp://example.ru/a") is None and ga.page_pattern("https://e.ru/a b") is None
    assert "%D1%81" in ga.page_pattern("https://example.ru/с/")  # кириллица в виде %-кодов


def test_page_pattern_matches_how_google_stores_the_address():
    # имя сайта в punycode и строчными, путь с %-кодами заглавными (приемка «сломай» PR 541, блокеры 2 и 3)
    for page, url, other in (
            ("https://окна.рф/blog/ст/", "https://xn--80atjc.xn--p1ai/blog/%D1%81%D1%82/", "https://xn--80atjc.xn--p1ai/"),
            ("https://Example.RU/A/", "https://example.ru/A/", "https://example.ru/a/"),  # регистр пути остается
            ("HTTPS://example.ru/a?y=%d1%81", "https://example.ru/a?y=%D1%81", "https://example.ru/a"),
            ("http://example.ru:8080/a/", "http://example.ru:8080/a/", "http://example.ru/a/")):
        assert re.search(ga.page_pattern(page), url) and not re.search(ga.page_pattern(page), other)
    assert ga.page_pattern("https://user:pw@example.ru/a/") is None


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-Infinity", -1])
def test_gsc_page_totals_rejects_non_finite_numbers(bad):
    row = {"impressions": 5, "clicks": 1, "ctr": bad, "position": 3.0}
    api = ga.GoogleApi(request=lambda *a, **k: {"rows": [row]})
    with pytest.raises(ApiError) as e:
        api.gsc_page_totals("t", SITE, "https://example.ru/a/", "2026-11-01", "2026-11-07")
    assert e.value.code == "unavailable"
    row["ctr"], row["position"] = 0.1, bad
    with pytest.raises(ApiError):
        api.gsc_page_totals("t", SITE, "https://example.ru/a/", "2026-11-01", "2026-11-07")


# ---- сборщик ----------------------------------------------------------------------------------------------------

def test_collects_only_finished_spans_once_and_never_changes_them(web, db, genv, ggw, papi):  # noqa: F811
    cid = world(web, db, ggw)
    pid = published(db, cid, "a", TODAY - timedelta(days=20))  # after7 и before7 готовы, after28 еще нет
    c = collect(cid, ggw, papi)
    assert c["ok"] == 3  # after7, before7, before28 (before28 закончился давно)
    got = rows(db, cid)
    assert {k[1] for k in got} == {"after7", "before7", "before28"}
    r = got[(pid, "after7")]
    assert (r.status, r.impressions, r.clicks, r.subject) == ("ok", 120, 7, SITE)
    assert round(r.ctr, 4) == 0.0583 and round(r.position, 3) == 11.236
    assert (r.period_from, r.period_to) == (TODAY - timedelta(days=20), TODAY - timedelta(days=14))
    n = len(papi.page_calls)
    again = collect(cid, ggw, papi)  # второй прогон: собранное не читается
    assert len(papi.page_calls) == n and again["nothing_to_do"] == 1
    # после28 готов на 32-й день: читается один раз
    later = collect(cid, ggw, papi, TODAY + timedelta(days=12))
    assert later["ok"] == 1 and len(papi.page_calls) == n + 1
    assert papi.page_calls[-1][2] == "https://example.ru/a/"


def test_no_rows_is_not_zero(web, db, genv, ggw, papi):  # noqa: F811
    cid = world(web, db, ggw)
    pid = published(db, cid, "a", TODAY - timedelta(days=20))
    day = TODAY - timedelta(days=20)
    s = ar.spans(day)
    papi.answers = {("https://example.ru/a/", *(d.isoformat() for d in s["before7"])): None}
    c = collect(cid, ggw, papi)
    assert c["no_rows"] == 1
    r = rows(db, cid)[(pid, "before7")]
    assert r.status == "no_rows" and r.impressions is None and r.clicks is None and r.position is None


def test_no_rows_that_contradicts_daily_numbers_is_reread(web, db, genv, ggw, papi):  # noqa: F811
    """«Строк нет», а по дням показы есть (адрес с www или меткой, Issue #875): отрезок читается снова. Без показов по
    дням ответ «строк нет» остается."""
    cid = world(web, db, ggw)
    day = TODAY - timedelta(days=20)
    pid, quiet = published(db, cid, "a", day), published(db, cid, "b", day)
    span = tuple(d.isoformat() for d in ar.spans(day)["after7"])
    papi.answers = {("https://example.ru/%s/" % x, *span): None for x in "ab"}
    collect(cid, ggw, papi)
    db.execute(text("UPDATE article_result SET attempted_at = now() - interval '6 days'"))
    before = day - timedelta(days=1)
    for source, when, shows, who in (("google_search", day, 0, quiet), ("google_search", before, 5, quiet),
                                     ("metrika", day, None, quiet), ("google_search", day, 4, pid)):
        if db.get(ArticleDay, (cid, source, when)) is None:
            db.add(ArticleDay(client_id=cid, source=source, day=when, subject=SITE, status="ok", attempted_at=now(),
                              fetched_at=now(), pages_fp="x", articles=2))
            db.flush()
        db.add(ArticleDayPage(client_id=cid, source=source, day=when, publication_id=who, impressions=shows, clicks=0
                              if shows is not None else None, visits=None if shows is not None else 3))
    db.commit()
    n = len(papi.page_calls)
    for _ in range(2):  # второй раз: Google ответил тем же, до следующей недели вызова нет (Issue #1823)
        collect(cid, ggw, papi)
        assert len(papi.page_calls) == n
        db.execute(text("UPDATE article_result SET attempted_at = now() - interval '8 days'"))
        db.commit()
        collect(cid, ggw, papi)
        n += 1
        assert [c[2] for c in papi.page_calls[n - 1:]] == ["https://example.ru/a/"]
    papi.answers = {}
    db.execute(text("UPDATE article_result SET attempted_at = now() - interval '8 days'"))
    db.commit()
    n = len(papi.page_calls)
    collect(cid, ggw, papi)
    assert [c[2] for c in papi.page_calls[n:]] == ["https://example.ru/a/"]
    assert rows(db, cid)[(pid, "after7")].status == "ok" and rows(db, cid)[(quiet, "after7")].status == "no_rows"
    collect(cid, ggw, papi)
    assert len(papi.page_calls) == n + 1


def test_error_keeps_other_spans_and_retries_after_gap(web, db, genv, ggw, papi):  # noqa: F811
    cid = world(web, db, ggw)
    pid = published(db, cid, "a", TODAY - timedelta(days=20))
    papi.errors = [ApiError("unavailable")]
    c = collect(cid, ggw, papi)
    assert c["error"] == 1 and c["ok"] == 0  # общий сбой клиента: остальные отрезки в этот прогон не читаем
    r = rows(db, cid)[(pid, "after7")]
    assert r.status == "error" and r.error == "unavailable" and r.impressions is None
    n = len(papi.page_calls)
    nxt = collect(cid, ggw, papi)  # сбой свежий: тот же отрезок сразу не повторяем, остальные читаем
    assert nxt["ok"] == 2 and len(papi.page_calls) == n + 2
    assert rows(db, cid)[(pid, "after7")].status == "error"
    db.execute(text("UPDATE article_result SET attempted_at = now() - interval '7 hours'"
                    " WHERE status = 'error'"))
    db.commit()
    assert collect(cid, ggw, papi)["ok"] == 1  # через 6 часов повтор, отрезок собран
    assert rows(db, cid)[(pid, "after7")].status == "ok" and rows(db, cid)[(pid, "after7")].error is None


def test_other_page_error_does_not_cancel_others(web, db, genv, ggw, papi):  # noqa: F811
    cid = world(web, db, ggw)
    published(db, cid, "a", TODAY - timedelta(days=20))
    papi.errors = [ApiError("bad_id")]
    c = collect(cid, ggw, papi)
    assert c["error"] == 1 and c["ok"] == 2  # страница отвергнута, остальные отрезки прочитаны


def test_not_collected_without_google_site_or_scope_or_foreign_host(web, db, genv, ggw, papi):  # noqa: F811
    cid = world(web, db, ggw, gsc=None)
    published(db, cid, "a", TODAY - timedelta(days=20))
    assert collect(cid, ggw, papi)["skipped"] == 1
    db.execute(text("UPDATE site SET gsc_site_url = 'https://other.ru/'"))
    db.commit()
    assert collect(cid, ggw, papi)["skipped"] == 1  # адрес статьи не принадлежит выбранному сайту
    assert papi.page_calls == [] and rows(db, cid) == {}


def test_withdrawn_and_other_channel_and_unpublished_are_skipped(web, db, genv, ggw, papi):  # noqa: F811
    cid = world(web, db, ggw)
    published(db, cid, "a", TODAY - timedelta(days=20), withdrawn=True)
    new_article(db, cid, slug="b")  # не вышла
    assert collect(cid, ggw, papi)["skipped"] == 1 and papi.page_calls == []


def test_disconnect_google_erases_numbers_and_collector_stops(web, db, genv, ggw, papi):  # noqa: F811
    cid = world(web, db, ggw)
    published(db, cid, "a", TODAY - timedelta(days=20))
    collect(cid, ggw, papi)
    assert rows(db, cid)
    with session_factory()() as other:
        conns.revoke(other, cid, provider=conns.GOOGLE)
    assert rows(db, cid) == {}
    assert collect(cid, ggw, papi)["skipped"] == 1


class DisconnectingPageApi(PageApi):
    """Между чтением Google и записью клиент нажимает «Отключить»: ответ приходит уже после стирания."""

    def __init__(self, cid):
        super().__init__()
        self.cid = cid

    def gsc_page_totals(self, *a):
        out = super().gsc_page_totals(*a)
        with session_factory()() as other:
            conns.revoke(other, self.cid, provider=conns.GOOGLE)
        return out


def test_collector_in_flight_does_not_write_after_disconnect(web, db, genv, ggw):  # noqa: F811
    cid = world(web, db, ggw)
    published(db, cid, "a", TODAY - timedelta(days=20))
    c = collect(cid, ggw, DisconnectingPageApi(cid))
    assert c["ok"] == 0 and rows(db, cid) == {}  # числа, полученные до отключения, после него не записываются


def test_yandex_index_survives_google_disconnect(web, db, genv, ggw):  # noqa: F811
    cid = world(web, db, ggw)
    pid = published(db, cid, "a", TODAY - timedelta(days=20))
    with session_factory()() as s:
        ar.record_index(s, cid, "https:example.ru:443", "example.ru", {"https://example.ru/a"}, key_of, now())
    with session_factory()() as other:
        conns.revoke(other, cid, provider=conns.GOOGLE)
    assert rows(db, cid, "yandex_index")[(pid, "index")].state == "in_search"


def test_other_client_data_untouched(web, db, genv, ggw, papi):  # noqa: F811
    cid = world(web, db, ggw)
    pid = published(db, cid, "a", TODAY - timedelta(days=20))
    collect(cid, ggw, papi)
    other = __import__("test_publisher").make_client(db, slug="other", site="https://other.ru")
    opid = published(db, other, "z", TODAY - timedelta(days=20), url="https://other.ru/z/")
    assert (pid, "after7") in rows(db, cid) and (opid, "after7") not in rows(db, cid)
    assert rows(db, other) == {}
    # каждый запрос сборщика и экрана фильтрует по client_id
    assert {r.client_id for r in db.scalars(select(ArticleResult))} == {cid}


def test_table_constraints_reject_zero_for_no_data(web, db, genv, ggw, papi):  # noqa: F811
    cid = world(web, db, ggw)
    pid = published(db, cid, "a", TODAY - timedelta(days=20))
    db.add(ArticleResult(publication_id=pid, source="google_search", span="after7", client_id=cid, subject=SITE,
                         status="no_rows", impressions=0, clicks=0, fetched_at=now(), attempted_at=now()))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    db.add(ArticleResult(publication_id=pid, source="google_search", span="after7", client_id=cid, subject=SITE,
                         status="ok", impressions=None, clicks=None, fetched_at=now(), attempted_at=now()))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


# ---- Яндекс: состояние в поиске ---------------------------------------------------------------------------------

def key_of(url):
    return url.rstrip("/")


def test_record_index_states_and_skips_foreign_host(web, db, genv, ggw):  # noqa: F811
    cid = world(web, db, ggw, google=False)
    a = published(db, cid, "a", TODAY - timedelta(days=20))
    b = published(db, cid, "b", TODAY - timedelta(days=20))
    f = published(db, cid, "f", TODAY - timedelta(days=20), url="https://blog.other.ru/f/")
    at = now()
    with session_factory()() as s:
        n = ar.record_index(s, cid, "https:example.ru:443", "example.ru", {"https://example.ru/a"}, key_of, at)
    assert n == 2
    got = rows(db, cid, "yandex_index")
    assert got[(a, "index")].state == "in_search" and got[(b, "index")].state == "not_in_search"
    assert (f, "index") not in got
    with session_factory()() as s:  # более старый прогон не затирает новый
        ar.record_index(s, cid, "https:example.ru:443", "example.ru", set(), key_of, at - timedelta(hours=1))
    assert rows(db, cid, "yandex_index")[(a, "index")].state == "in_search"


# ---- ответ кабинета ---------------------------------------------------------------------------------------------

def view(web, db=None):
    r = web.get("/api/published/results")
    assert r.status_code == 200, r.text
    return r.json()


def test_requires_login(web, db, genv, ggw):  # noqa: F811
    from fastapi.testclient import TestClient

    from echo_api.main import app
    assert TestClient(app).get("/api/published/results").status_code == 401
    assert TestClient(app).get("/api/published/works").status_code == 401


def test_view_names_the_kinds_of_articles_that_work(web, db, genv, ggw, monkeypatch):  # noqa: F811
    cid = world(web, db, ggw)

    def told():
        r = web.get("/api/published/works", headers=H)
        assert r.status_code == 200, r.text
        return r.json()

    assert told() == {"status": "no_data", "articles": 0, "need": 20, "more": [], "less": []}
    asked = []

    def works(_db, client_id, today):
        asked.append((client_id, today))
        return {"status": "ok", "articles": 64, "need": 20, "more": ["price"], "less": ["general"]}

    monkeypatch.setattr(article_review, "works", works)
    assert told() == {"status": "ok", "articles": 64, "need": 20, "more": ["статьи с ценами"],
                      "less": ["статьи на общие темы"]}
    assert asked == [(cid, article_results_routes.now().date())]  # свой проект
    monkeypatch.setattr(article_review, "works", lambda *a: 1 / 0)
    assert view(web)["items"] == []  # сбой вывода таблицу статей не роняет


def test_view_too_early_pending_ok_and_dates(web, db, genv, ggw, papi, monkeypatch):  # noqa: F811
    cid = world(web, db, ggw)
    young = published(db, cid, "young", date.today() - timedelta(days=5))
    mid = published(db, cid, "mid", date.today() - timedelta(days=20))
    collect(cid, ggw, papi, date.today())
    body = view(web)
    items = {i["publication_id"]: i for i in body["items"]}
    assert body["google"] == "ok" and body["min_age_days"] == 14
    y = items[str(young)]
    assert y["too_early"] is True
    assert {w["status"] for w in y["windows"].values()} == {"too_early"}
    assert all(w["impressions"] is None for w in y["windows"].values())  # рано судить: чисел нет вообще
    m = items[str(mid)]
    assert m["too_early"] is False and m["age_days"] == 20
    w = m["windows"]["after7"]
    assert w["status"] == "ok" and w["impressions"] == 120 and w["clicks"] == 7 and w["ctr"] == 5.83
    assert w["position"] == 11.24 and w["source"] == "Google Search Console" and w["fetched_at"] and w["from"] < w["to"]
    assert m["windows"]["after28"]["status"] == "pending" and m["windows"]["after28"]["ready_on"]
    assert m["indexing"] == {"source": "Яндекс Вебмастер", "state": None, "checked_at": None}


def test_view_unavailable_reasons(web, db, genv, ggw, papi):  # noqa: F811
    cid = world(web, db, ggw, google=False)
    published(db, cid, "mid", date.today() - timedelta(days=20))
    body = view(web)
    assert body["google"] == "not_connected"
    w = body["items"][0]["windows"]["after7"]
    assert (w["status"], w["reason"], w["impressions"]) == ("unavailable", "not_connected", None)
    connect(web, None, ggw)
    db.execute(text("UPDATE site SET gsc_site_url = NULL"))
    db.commit()
    assert view(web)["google"] == "no_site"
    db.execute(text("UPDATE site SET gsc_site_url = 'https://other.ru/'"))
    db.commit()
    w = view(web)["items"][0]["windows"]["after7"]
    assert w["status"] == "unavailable" and w["reason"] == "other_site"


def test_article_outside_the_chosen_section_names_the_reason_and_costs_no_calls(
        web, db, genv, ggw, papi):  # noqa: F811
    """Issue #1823: в Search Console выбран раздел /a/, статья /b/ вне его: причина, а не «Google не вернул данных»."""
    cid = world(web, db, ggw)
    day = date.today() - timedelta(days=20)
    inside, outside = published(db, cid, "a", day), published(db, cid, "b", day)
    db.execute(text("UPDATE site SET gsc_site_url = 'https://example.ru/a/'"))
    db.commit()
    collect(cid, ggw, papi, date.today())
    assert {c[2] for c in papi.page_calls} == {"https://example.ru/a/"}
    items = {i["publication_id"]: i["windows"]["after7"] for i in view(web)["items"]}
    assert (items[str(outside)]["status"], items[str(outside)]["reason"]) == ("unavailable", "other_site")
    assert items[str(inside)]["status"] == "ok"


def test_view_ignores_rows_from_other_search_console_site(web, db, genv, ggw, papi):  # noqa: F811
    cid = world(web, db, ggw)
    pid = published(db, cid, "mid", date.today() - timedelta(days=20))
    collect(cid, ggw, papi, date.today())
    db.execute(text("UPDATE site SET gsc_site_url = 'https://example.ru/'"))  # выбрали другое свойство
    db.commit()
    w = view(web)["items"][0]["windows"]["after7"]
    assert w["status"] == "pending" and w["impressions"] is None and pid  # старые числа к новому сайту не относятся


def test_view_support_mode_hides_google_numbers(web, db, genv, ggw, papi):  # noqa: F811
    cid = world(web, db, ggw)
    published(db, cid, "mid", date.today() - timedelta(days=20))
    collect(cid, ggw, papi, date.today())
    body = ar.build_view(db, cid, hide_google=True)
    w = body["items"][0]["windows"]["after7"]
    assert w["status"] == "support_hidden" and w["impressions"] is None and w["clicks"] is None
    assert w["fetched_at"] is None and w["position"] is None


def test_view_isolation_between_clients(web, db, genv, ggw, papi):  # noqa: F811
    cid = world(web, db, ggw)
    published(db, cid, "mine", date.today() - timedelta(days=20))
    other = __import__("test_publisher").make_client(db, slug="other", site="https://other.ru")
    published(db, other, "theirs", date.today() - timedelta(days=20), url="https://other.ru/theirs/")
    urls = [i["url"] for i in view(web)["items"]]
    assert urls == ["https://example.ru/mine/"]


def test_no_causal_words_in_view(web, db, genv, ggw, papi):  # noqa: F811
    cid = world(web, db, ggw)
    published(db, cid, "mid", date.today() - timedelta(days=20))
    collect(cid, ggw, papi, date.today())
    text_ = str(view(web)).lower()
    assert "причина" not in text_ and "эффект" not in text_ and "рост" not in text_


def test_unused_imports_kept_for_api_shape():
    assert Publication and Connection and conns and g and imp


# ---- сборщик Вебмастера пишет состояние статей ------------------------------------------------------------------

def test_webmaster_collector_records_article_index_state(web, db, gw):
    from notify_support import make_published
    from test_webmaster_collect import SITE as WM_SITE
    from test_webmaster_collect import FakeWm, setup_client
    from test_webmaster_collect import collect as wm_collect

    from echo_api.models import Client
    cid, _ = setup_client(web, db, gw)
    client = db.get(Client, cid)
    t = now()
    make_published(db, client, "В поиске", t - timedelta(days=30), WM_SITE + "/a")
    make_published(db, client, "Не в поиске", t - timedelta(days=20), WM_SITE + "/b/")
    api = FakeWm()
    api.listing = {"urls": ["https://example.ru/a/"], "total": 1, "complete": True}
    wm_collect(gw, api)
    got = {p.url: rows(db, cid, "yandex_index")[(p.id, "index")]
           for p in db.scalars(select(Publication).where(Publication.client_id == cid))}
    assert got[WM_SITE + "/a"].state == "in_search" and got[WM_SITE + "/b/"].state == "not_in_search"
    assert got[WM_SITE + "/a"].subject == "https:example.ru:443" and got[WM_SITE + "/a"].status == "ok"
    body = web.get("/api/published/results").json()
    states = {i["url"]: i["indexing"]["state"] for i in body["items"]}
    assert states == {WM_SITE + "/a": "in_search", WM_SITE + "/b/": "not_in_search"}


def test_webmaster_incomplete_listing_writes_no_article_state(web, db, gw):
    from notify_support import make_published
    from test_webmaster_collect import SITE as WM_SITE
    from test_webmaster_collect import FakeWm, setup_client
    from test_webmaster_collect import collect as wm_collect

    from echo_api.models import Client
    cid, _ = setup_client(web, db, gw)
    make_published(db, db.get(Client, cid), "Статья", now() - timedelta(days=30), WM_SITE + "/a")
    api = FakeWm()
    api.listing = {"urls": [WM_SITE + "/x"], "total": 5000, "complete": False}  # отсутствие адреса ничего не доказывает
    wm_collect(gw, api)
    assert rows(db, cid, "yandex_index") == {}


def test_yandex_disconnect_hides_index_state_in_view(web, db, genv, ggw):  # noqa: F811
    cid = world(web, db, ggw)
    published(db, cid, "mid", date.today() - timedelta(days=20))
    with session_factory()() as s:
        ar.record_index(s, cid, "https:example.ru:443", "example.ru", {"https://example.ru/mid"}, key_of, now())
    assert view(web)["items"][0]["indexing"]["state"] == "in_search"
    db.execute(text("UPDATE connection SET status = 'revoked' WHERE provider = 'yandex'"))
    db.commit()
    assert view(web)["items"][0]["indexing"] == {"source": "Яндекс Вебмастер", "state": None, "checked_at": None}


def test_token_health_main_runs_article_results_and_reports_its_failure(monkeypatch):
    from echo_api import token_health

    monkeypatch.setattr("echo_api.threads_access.daily", lambda *a, **k: Counter())  # профили Threads (#1133)
    monkeypatch.setattr("echo_api.index_gate.run", lambda *a, **k: Counter())  # калитка (Issue #609) отдельно
    monkeypatch.setattr("echo_api.repo_health.run", lambda *a, **k: Counter())  # доступы к репозиторию (#824)
    monkeypatch.setattr("echo_api.article_contribution.run", lambda *a, **k: Counter())  # вклад статей (#604)
    monkeypatch.setattr("echo_api.article_reading.run", lambda *a, **k: Counter())  # чтение статей (#858)
    monkeypatch.setattr("echo_api.post_results.run", lambda *a, **k: Counter())  # отклик постов (#1131)
    monkeypatch.setattr("echo_api.page_watch.run", lambda *a, **k: Counter())  # проверка страниц (1344)
    monkeypatch.setattr("echo_api.search_problems.run", lambda *a, **k: Counter())  # причины поиска (355)
    monkeypatch.setattr("echo_api.page_check.run", lambda *a, **k: Counter())  # своя проверка страниц (1768)
    monkeypatch.setattr("echo_api.fresh_numbers.run", lambda *a, **k: Counter())  # оперативные числа (937)

    called = []
    monkeypatch.setattr(token_health, "run", lambda *a, **k: Counter(ok=1))
    monkeypatch.setattr("echo_api.database.session_factory", lambda: None)
    for mod in ("google_metrics", "metrika_collect", "webmaster_collect", "metric_days"):
        monkeypatch.setattr("echo_api.%s.run" % mod, lambda *a, **k: Counter())
    monkeypatch.setattr("echo_api.article_results.run", lambda *a, **k: called.append(1) or Counter())
    assert token_health.main() == 0 and called == [1]
    monkeypatch.setattr("echo_api.article_results.run", lambda *a, **k: Counter(client_failed=1))
    assert token_health.main() == 1  # сбой сбора результатов виден в коде возврата службы
    monkeypatch.setattr("echo_api.article_results.run", lambda *a, **k: 1 / 0)
    assert token_health.main() == 1


def test_unsupported_urls_do_not_use_the_call_limit_and_screen_says_why(web, db, genv, ggw, papi):  # noqa: F811
    cid = world(web, db, ggw)
    for i in range(12):  # адреса с якорем: фильтр построить нельзя, занимать лимит они не должны
        published(db, cid, "bad%d" % i, TODAY - timedelta(days=60 + i), url="https://example.ru/p%d/#top" % i)
    good = published(db, cid, "good", TODAY - timedelta(days=20))
    c = collect(cid, ggw, papi)
    assert c["ok"] == 3 and {k[0] for k in rows(db, cid)} == {good}
    assert collect(cid, ggw, papi, TODAY + timedelta(days=30))["ok"] == 1  # после28 хорошей статьи
    body = ar.build_view(db, cid, today=TODAY)
    bad = [i for i in body["items"] if i["url"].endswith("#top")]
    assert len(bad) == 12 and {i["windows"]["after7"]["reason"] for i in bad} == {"unsupported_url"}


def test_wordpress_query_address_is_collected(web, db, genv, ggw, papi):  # noqa: F811
    cid = world(web, db, ggw)
    published(db, cid, "q", TODAY - timedelta(days=20), url="https://example.ru/?p=123")
    assert collect(cid, ggw, papi)["ok"] == 3
    assert papi.page_calls[0][2] == "https://example.ru/?p=123"


def test_not_final_days_are_left_for_later(web, db, genv, ggw, papi):  # noqa: F811
    cid = world(web, db, ggw)
    published(db, cid, "a", TODAY - timedelta(days=10))  # after7 закончился 4 дня назад: запас в 5 дней еще не прошел
    assert collect(cid, ggw, papi)["ok"] == 2  # before7 и before28, after7 ждет запаса в 5 дней
    assert collect(cid, ggw, papi, TODAY + timedelta(days=1))["ok"] == 1


# ---- предел времени на клиента и общий срок службы (решение 124, Issue #523) --------------------------------------

class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_slow_google_stops_at_client_limit_and_counts_timeout(web, db, genv, ggw, papi):  # noqa: F811
    """Google отвечает за 19 с (меньше таймаута 20 с): без предела клиент занял бы 40 * 19 = 760 с, с пределом 240 с
    новых запросов после срока нет, клиент считается один раз в client_timeout, собранное остается."""
    from echo_api.collect_budget import CLIENT_LIMIT, Budget
    cid = world(web, db, ggw)
    for i in range(10):
        published(db, cid, "a%d" % i, TODAY - timedelta(days=20))
    clock = Clock()
    budget = Budget(CLIENT_LIMIT, clock=clock)
    base = papi.gsc_page_totals

    def slow(*a):
        clock.t += 19.0
        return base(*a)

    papi.gsc_page_totals = slow
    c = ar.collect_one(session_factory(), cid, ggw, papi, TODAY, budget=budget)
    assert c["client_timeout"] == 1
    assert len(papi.page_calls) == 13  # 13 * 19 = 247 с: последний вызов начат до срока (228 < 240), следующий нет
    assert clock.t <= CLIENT_LIMIT + 19
    assert c["ok"] == 13
    assert ar.failed(c)  # попадает в оповещение и код возврата, как у чисел сайта


def test_client_budget_is_capped_by_run_hard_stop(web, db, genv, ggw, papi, monkeypatch):  # noqa: F811
    """Клиент, начатый за секунду до общего срока службы, не делает запросов после него."""
    import time as _time

    cid = world(web, db, ggw)
    published(db, cid, "a", TODAY - timedelta(days=20))
    now_mono = _time.monotonic()
    c = ar.run(session_factory(), ggw, papi, deadline=now_mono + 1000, hard_stop=now_mono - 1)
    assert papi.page_calls == [] and c["client_timeout"] == 1 and ar.failed(c)
    assert not rows(db, cid)  # ничего не записано: прежнее остается, остальное в следующем запуске


def test_run_serves_longest_waiting_clients_first(web, db, genv, ggw, papi, monkeypatch):  # noqa: F811
    """Очередь сдвигается: первыми клиенты без попыток, затем те, у кого самая ПОЗДНЯЯ попытка Google давнее. Самая
    ранняя не годится: отрезок пишется один раз и она не растет; строки Яндекса в счет не идут."""
    import uuid

    from test_publisher import make_client

    from echo_api import models as m
    cid = world(web, db, ggw)
    pid_a = published(db, cid, "a", TODAY - timedelta(days=20))
    b = make_client(db, slug="b", site="https://b.ru")
    pid_b = published(db, b, "b", TODAY - timedelta(days=20), url="https://b.ru/b/")
    c = make_client(db, slug="c", site="https://c.ru")  # без записей
    src = db.scalar(select(Connection).where(Connection.client_id == cid, Connection.provider == "google"))
    for other in (b, c):
        db.add(Connection(**{col.key: getattr(src, col.key) for col in m.Connection.__table__.columns
                             if col.key not in ("id", "client_id")}, id=uuid.uuid4(), client_id=other))
    t0 = now()

    def row(client, pid, span, days_ago, source="google_search"):
        db.add(ArticleResult(publication_id=pid, source=source, span=span, client_id=client, subject=SITE,
                             status="error", error="error", fetched_at=t0, attempted_at=t0 - timedelta(days=days_ago)))

    # A: самая ранняя попытка 30 дней назад, но недавно собирался (2 дня назад); B: одна попытка 10 дней назад
    row(cid, pid_a, "after7", 30)
    row(cid, pid_a, "before7", 2)
    row(b, pid_b, "after7", 10)
    row(b, pid_b, "index", 0, source="yandex_index")  # сегодняшняя запись Яндекса очередь Google не сдвигает
    db.commit()
    order = []
    monkeypatch.setattr(ar, "collect_one", lambda f, client_id, *a, **k: order.append(client_id) or Counter())
    ar.run(session_factory(), ggw, papi)
    assert order == [c, b, cid]  # без записей; давнее всех B; недавно собиравшийся A в конце (по минимуму было бы A, B)
