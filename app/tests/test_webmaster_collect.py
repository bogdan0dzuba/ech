"""Сборщик Вебмастера клиента (Issue #36, решение 117): отправка Sitemap, индексация, диагностика, сигнал 14 дней.

Яндекс подменен (FakeWm), сайты клиентов подменены (fetch), живых вызовов нет. Форматы ответов Яндекса не проверены
на живом аккаунте: формы, которые собирает код, описаны в yandex_api.py и в тестах test_webmaster_sitemap_api.py."""
import hashlib
import logging
import re
import threading
from collections import Counter
from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, TOKEN, sign_in
from notify_support import make_published, restore_hold
from sqlalchemy import select, text, update

from echo_api import connections as conn_svc
from echo_api import site_health as sh
from echo_api import site_probe
from echo_api import webmaster_collect as wc
from echo_api import webmaster_probe as wp
from echo_api import webmaster_sitemap as sm
from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import AuditLog, Client, Connection, DeletionRequest, Site, SiteMetric, WmSnapshot, WmSync, now
from echo_api.yandex_api import ApiError

H = {"Origin": ORIGIN}
HOST = "https:example.ru:443"
SITE = "https://example.ru"
SM_URL = SITE + "/sitemap.xml"
LISTS = ["listed_user-added-sitemaps", "listed_sitemaps"]  # знает ли Вебмастер карту: читается и без права на запись
VERIFY = "login:info metrika:read webmaster:hostinfo webmaster:verify"


# ---- подмены ---------------------------------------------------------------------------------------------------


class FakeWm:
    """Поддельный YandexApi: записывает (метод, токен, хост) каждого вызова; исход задается заранее."""

    def __init__(self):
        self.calls = []
        self.fail = {}  # метод -> ApiError или список ApiError (по очереди)
        self.summary = {"searchable_pages": 40, "excluded_pages": 3}
        self.listing = {"urls": [], "total": 0, "complete": True}
        self.shows, self.clicks, self.pos = 100.0, 7.0, 4.5
        self.history_days = None  # None: все дни окна; список строк: только они
        self.diag = {"FATAL": 0, "CRITICAL": 1, "POSSIBLE_PROBLEM": 2, "RECOMMENDATION": 3, "checked": 9}
        self.verified = True  # что Яндекс отвечает про права на сайт (GET сайта); None: поля нет
        # истории «в поиске» и «индексации» (Issue #607): сколько дней назад последнее ненулевое значение (после него
        # нули до конца окна); None: Яндекс прислал пустую историю
        self.hist_ago = {"in_search": 1, "indexing": 1}
        self.hist_points = None  # строки истории «в поиске» как есть (Issue #940)
        # проба методов (решение 805, (6)): метка метода -> (статус, тело) или ApiError; по умолчанию (200, {})
        self.probe_answer = {}
        self.listed = {}  # список карт Вебмастера -> адреса, которые в нем есть
        self.recrawl_answer = {"already": False, "left": 90}
        self.probe_calls = []  # (метод HTTP, адрес) каждого вызова пробы

    def _auth(self, token):
        return {"Authorization": "OAuth " + token}

    def _wm_user_id(self, token):
        err = self.fail.get("user")
        if err is not None:
            raise err
        return 42

    def request(self, method, url, headers, body=None):
        self.probe_calls.append((method, url))
        path = urlsplit(url).path
        m = re.search(r"/hosts/[^/]+/(.*)$", path)
        label = "hosts" if m is None else {t: lab for lab, t, _, _ in wp.METHODS if t is not None}[m.group(1)]
        got = self.probe_answer.get(label, (200, {}))
        if isinstance(got, Exception):
            raise got
        return got

    def _hit(self, name, token, host, extra=()):
        self.calls.append((name, token, host) + tuple(extra))
        err = self.fail.get(name)
        if isinstance(err, list):
            err = err.pop(0) if err else None
        if err is not None:
            raise err

    def names(self, token=None):
        return [c[0] for c in self.calls if token is None or c[1] == token]

    def webmaster_host_verified(self, token, host_id):
        self._hit("host_verified", token, host_id)
        return self.verified

    def webmaster_summary(self, token, host_id):
        self._hit("summary", token, host_id)
        return dict(self.summary)

    def webmaster_in_search_urls(self, token, host_id, check=None):
        if check is not None:
            check()  # как настоящий клиент: время клиента проверяется перед страницей
        self._hit("in_search", token, host_id)
        return dict(self.listing)

    def webmaster_search_history(self, token, host_id, date_from, date_to):
        self._hit("history", token, host_id, (date_from, date_to))
        days = self.history_days
        if days is None:
            days = [(date_from + timedelta(days=i)).isoformat() for i in range((date_to - date_from).days + 1)]
        return {"TOTAL_SHOWS": {d: self.shows for d in days} if days else {},
                "TOTAL_CLICKS": {d: self.clicks for d in days},
                "AVG_SHOW_POSITION": {d: self.pos for d in days}}

    def webmaster_history(self, token, host_id, kind, date_from, date_to):
        self._hit("history_" + kind, token, host_id, (date_from, date_to))
        ago = self.hist_ago[kind]
        if self.hist_points is not None and kind == "in_search":
            return [p if len(p) == 3 else (*p, "") for p in self.hist_points]
        if ago is None:
            return []
        last = date_to - timedelta(days=ago)
        return [((date_from + timedelta(days=i)).isoformat(), 5 if date_from + timedelta(days=i) <= last else 0, "")
                for i in range((date_to - date_from).days + 1)]

    def webmaster_diagnostics(self, token, host_id):
        self._hit("diagnostics", token, host_id)
        return dict(self.diag)

    def webmaster_submit_sitemap(self, token, host_id, sitemap_url):
        self._hit("submit", token, host_id, (sitemap_url,))
        return {"sitemap_id": "abc", "already_added": False}

    def webmaster_recrawl(self, token, host_id, url):
        self._hit("recrawl", token, host_id, (url,))
        return dict(self.recrawl_answer)

    def webmaster_sitemap_listed(self, token, host_id, tail, sitemap_url):
        self._hit("listed_" + tail, token, host_id, (sitemap_url,))
        return sitemap_url in self.listed.get(tail, ())


def resp(url, status=200, body=b"", headers=(), truncated=False):
    return site_probe.Response(url, status, [(k.lower(), v) for k, v in headers], body, truncated, [], 1)


def urlset(*paths, host=SITE):
    items = "".join("<url><loc>%s%s</loc><lastmod>2026-12-01</lastmod></url>" % (host, p) for p in paths)
    return ('<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">%s</urlset>' % items
            ).encode()


class FakeSite:
    """fetch(url, limit): страницы сайта клиента по таблице; нет страницы = 404."""

    def __init__(self, pages=None):
        self.pages = {SM_URL: resp(SM_URL, body=urlset("/", "/a", "/b"))} if pages is None else pages
        self.calls = []

    def __call__(self, url, limit):
        self.calls.append(url)
        got = self.pages.get(url)
        if isinstance(got, Exception):
            raise got
        return got or resp(url, 404)


def setup_client(web, db, gw, scope=None, wm_state="VERIFIED", host=HOST, token=None):
    """Клиент с подключением Яндекса, сайтом и подтвержденным сайтом Вебмастера. Возвращает (client_id, token)."""
    sign_in(web)
    conn = db.scalar(select(Connection))
    cid = conn.client_id
    db.add(Site(client_id=cid, url=SITE, engine="wordpress", webmaster_host_id=host, wm_state=wm_state,
                wm_checked_at=now()))
    if scope:
        conn.scopes = scope
    db.commit()
    token = token or TOKEN
    if token != TOKEN:
        conn_svc.save_tokens(db, cid, conn.created_by, conn.provider_uid, y.Tokens(token, "R", 9999999999, None))
        if scope:
            db.execute(text("UPDATE connection SET scopes = :s WHERE client_id = :c"), {"s": scope, "c": cid})
            db.commit()
    return cid, token


def collect(gw, api, fetch=None, clock=None, **kw):
    return wc.run(session_factory(), gw, api, fetch=fetch or FakeSite(), clock=clock, **kw)


def metric(db, cid, source):
    db.expire_all()
    return db.get(SiteMetric, (cid, source))


def state(db, cid):
    db.expire_all()
    return db.get(WmSync, cid)


def journal(db, cid, action):
    db.expire_all()
    return list(db.scalars(select(AuditLog).where(AuditLog.client_id == cid, AuditLog.action == action)
                           .order_by(AuditLog.id)))


# ---- сбор источников -------------------------------------------------------------------------------------------


def test_collects_all_sources_with_period_attempt_and_subject(web, db, gw):
    cid, token = setup_client(web, db, gw)
    api = FakeWm()
    api.listing = {"urls": [], "total": 0, "complete": True}
    before = now()
    counts = collect(gw, api)
    assert counts["indexing_ok"] == counts["search_ok"] == counts["diagnostics_ok"] == 1 and counts["error"] == 0
    idx, search, diag = (metric(db, cid, s) for s in ("indexing", "search", "diagnostics"))
    for row in (idx, search, diag):
        assert row.status == "ok" and row.subject == "https:example.ru:443" and row.attempted_at >= before
        assert row.attempted_at <= row.fetched_at  # attempted_at: начало прогона, не момент записи
    # публикаций нет: «опубликовано» это честный 0 нашей базы, «в поиске» и «давно не в поиске» нет данных
    assert idx.data == {"articles_published": 0, "articles_in_search": None, "articles_not_in_search_14d": None,
                        "pages_in_search": 40}
    # период обязателен с обоими краями: 28 дней, последний за три дня до сегодня
    assert search.period_from is not None and search.period_to is not None
    assert (search.period_to - search.period_from).days == 27
    assert search.period_to.date() == (before - timedelta(days=3)).date()
    assert search.data == {"impressions": 2800, "clicks": 196, "avg_position": 4.5}
    assert diag.data == {"problems_fatal": 0, "problems_critical": 1, "problems_possible": 2,
                         "problems_recommendation": 3}
    # без статей выборку страниц не просим; две истории (Issue #607) читаются после сводки
    assert api.names() == ["summary", "history_in_search", "history_indexing", "history", "diagnostics",
                           *LISTS]
    assert all(c[1] == token and c[2] == HOST for c in api.calls)


def test_no_data_is_not_zero(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.history_days = []  # Яндекс ответил без дней
    api.diag = {"FATAL": 0, "CRITICAL": 0, "POSSIBLE_PROBLEM": 0, "RECOMMENDATION": 0, "checked": 0}
    api.summary = {"searchable_pages": None, "excluded_pages": None}
    counts = collect(gw, api)
    assert counts["search_empty"] == 1 and counts["diagnostics_empty"] == 1
    assert metric(db, cid, "search") is None and metric(db, cid, "diagnostics") is None  # строки нет: «нет данных»
    idx = metric(db, cid, "indexing")  # сводка без числа страниц: None, а не 0
    assert idx.data["pages_in_search"] is None and idx.data["articles_published"] == 0
    body = web.get("/api/site/health").json()
    by = {s["key"]: s for s in body["sources"]}
    assert by["search"]["status"] == "no_data" and by["search"]["items"] == []


def test_clicks_or_position_missing_stay_none(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.history_days = None
    original = api.webmaster_search_history

    def partial(token, host_id, a, b):
        out = original(token, host_id, a, b)
        out["TOTAL_CLICKS"] = None
        out["AVG_SHOW_POSITION"] = {}
        return out

    api.webmaster_search_history = partial
    collect(gw, api)
    assert metric(db, cid, "search").data == {"impressions": 2800, "clicks": None, "avg_position": None}


def test_signal_14_days_counts_only_old_articles_missing_from_search(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    client = db.get(Client, cid)
    t = now()
    make_published(db, client, "Старая в поиске", t - timedelta(days=30), SITE + "/a")
    make_published(db, client, "Старая не в поиске", t - timedelta(days=20), SITE + "/b/")
    make_published(db, client, "Свежая не в поиске", t - timedelta(days=5), SITE + "/c")
    make_published(db, client, "Другой сайт", t - timedelta(days=40), "https://blog.example.ru/x")
    api = FakeWm()
    api.listing = {"urls": ["https://example.ru/a/", SITE + "/zzz"], "total": 2, "complete": True}
    collect(gw, api)
    idx = metric(db, cid, "indexing")
    assert idx.data == {"articles_published": 3, "articles_in_search": 1, "articles_not_in_search_14d": 1,
                        "pages_in_search": 40}  # страница чужого поддомена в счет не входит; слэш на конце не важен
    assert len(journal(db, cid, "webmaster.not_in_search")) == 1
    health = web.get("/api/site/health").json()
    src = next(s for s in health["sources"] if s["key"] == "indexing")
    assert src["status"] == "ok" and "14" in src["note"]
    collect(gw, api, force=True)  # то же число: второго сигнала нет
    assert len(journal(db, cid, "webmaster.not_in_search")) == 1


def test_incomplete_listing_gives_no_data_for_search_presence(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    make_published(db, db.get(Client, cid), "Старая", now() - timedelta(days=30), SITE + "/a")
    api = FakeWm()
    api.listing = {"urls": [SITE + "/x"], "total": 5000, "complete": False}  # выборка: отсутствие ничего не доказывает
    collect(gw, api)
    data = metric(db, cid, "indexing").data
    assert data["articles_published"] == 1 and data["articles_in_search"] is None
    assert data["articles_not_in_search_14d"] is None
    assert not journal(db, cid, "webmaster.not_in_search")


def test_summary_behind_listing_drops_pages_number(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    make_published(db, db.get(Client, cid), "Статья", now() - timedelta(days=30), SITE + "/a")
    api = FakeWm()
    api.summary = {"searchable_pages": 0, "excluded_pages": 0}
    api.listing = {"urls": [SITE + "/a"], "total": 1, "complete": True}
    counts = collect(gw, api)
    data = metric(db, cid, "indexing").data
    assert data["articles_in_search"] == 1 and data["pages_in_search"] is None
    assert counts["indexing_pages_inconsistent"] == 1


def test_one_source_failing_does_not_hide_others(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    collect(gw, api)
    old = metric(db, cid, "diagnostics").data
    api.fail["diagnostics"] = ApiError("unavailable")
    api.diag = {"FATAL": 9, "CRITICAL": 9, "POSSIBLE_PROBLEM": 9, "RECOMMENDATION": 9, "checked": 9}
    counts = collect(gw, api, force=True)
    assert counts["diagnostics_yandex_unavailable"] == 1 and counts["indexing_ok"] == 1 and counts["search_ok"] == 1
    diag = metric(db, cid, "diagnostics")
    assert diag.status == "error" and diag.error == "yandex_unavailable" and diag.data == old  # прежние числа остались
    assert metric(db, cid, "search").status == "ok"
    health = {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}
    assert health["diagnostics"]["status"] == "error" and health["diagnostics"]["reason"] == "yandex_unavailable"
    assert health["diagnostics"]["items"][0]["value"] == 0  # прежние числа показаны с датой
    assert health["search"]["status"] == "ok"


def test_new_site_without_yandex_data_yet_is_waiting_not_failure(web, db, gw):
    """Issue #1206, замечание 50: у только что подтвержденного сайта данных у Яндекса еще нет."""
    from echo_api import client_stage, insights
    from echo_api import metric_days as md
    from echo_api.models import Site

    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.fail.update(summary=ApiError("not_loaded"), history=ApiError("not_indexed"), diagnostics=ApiError("not_loaded"))
    counts = collect(gw, api)
    seen = ("indexing_wm_not_loaded", "search_wm_not_indexed", "diagnostics_wm_not_loaded")
    assert [counts[k] for k in seen] == [1, 1, 1]
    health = {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}
    for key, why in (("indexing", "wm_not_loaded"), ("search", "wm_not_indexed"), ("diagnostics", "wm_not_loaded")):
        got = health[key]
        assert (got["status"], got["reason"], got["items"], got["observed_at"]) == ("no_data", why, [], None)
        assert got["note"].startswith("Проверено: ")
    db.expire_all()
    assert (lambda p: (p["status"], p["reason"]))(md.periods(db, cid, "search", "28")) == ("no_data", "wm_not_indexed")
    miss = {m["source"]: m for m in insights.build(db, cid, "28")["not_compared"]}
    assert miss["search"]["status"] == "no_data" and "нет в поиске" in miss["search"]["text"]
    site = db.scalar(select(Site).where(Site.client_id == cid))
    row = metric(db, cid, "search")
    state = client_stage._row_state("search", row, site, False)
    assert (state["state"], state["reason"]) == ("waiting", "wm_not_indexed")
    api.fail.clear()  # данные появились: ожидание снимает обычный сбор
    collect(gw, api, force=True)
    assert {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}["search"]["status"] == "ok"


def test_not_ready_answer_keeps_earlier_numbers(web, db, gw):
    from echo_api import client_stage
    from echo_api.models import Site

    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    collect(gw, api)
    api.fail["diagnostics"] = ApiError("not_loaded")
    collect(gw, api, force=True)
    got = {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}["diagnostics"]
    assert (got["status"], got["reason"]) == ("stale", "wm_not_loaded")
    assert got["items"] and got["observed_at"] and "показаны прежние числа" in got["note"]
    db.expire_all()
    site = db.scalar(select(Site).where(Site.client_id == cid))
    state = client_stage._row_state("diagnostics", metric(db, cid, "diagnostics"), site, False)
    assert (state["state"], state["reason"]) == ("waiting", "wm_not_loaded")


@pytest.mark.parametrize("days, attention", [(0, False), (4, True)])
def test_site_that_left_the_search_is_not_shown_as_fine(web, db, gw, days, attention):
    """Числа были, Яндекс отвечает «сайта нет в поиске»: причина видна при любом возрасте чисел (приемка PR 1559)."""
    from echo_api import client_progress, client_stage
    from echo_api.models import Site

    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    collect(gw, api)
    db.execute(text("UPDATE site_metric SET fetched_at = fetched_at - make_interval(days => :d)"), {"d": days})
    db.commit()
    api.fail["history"] = ApiError("not_indexed")
    collect(gw, api, force=True)
    got = {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}["search"]
    assert (got["status"], got["reason"]) == ("stale", "wm_not_indexed") and got["items"]
    db.expire_all()
    site = db.scalar(select(Site).where(Site.client_id == cid))
    state = client_stage._row_state("search", metric(db, cid, "search"), site, False)
    assert (state["state"], state["reason"]) == ("error", "wm_not_indexed")
    assert client_stage.needs_attention(state) is attention
    sources = {k: {"state": "ok", "reason": None} for k in client_stage.SOURCE_KEYS} | {"webmaster": state}
    assert client_stage.next_action("analytics_connected", sources) == {
        "code": "wait_first_data", "who": "team", "reason": "wm_not_indexed"}
    step = client_progress._data("analytics_connected", sources)
    assert step["done"] is False and "не закрыт" in step["text"] and "на нашей стороне" not in step["text"]


def test_unexpected_bug_in_one_source_is_contained(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.fail["summary"] = RuntimeError("boom: token SECRET")
    counts = collect(gw, api)
    assert counts["error"] == 1 and counts["search_ok"] == 1 and counts["diagnostics_ok"] == 1
    row = metric(db, cid, "indexing")
    assert row.status == "error" and row.error == "error"  # в базе код, а не текст исключения
    assert "SECRET" not in repr(row.__dict__)


def test_error_codes_are_from_closed_list(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    cases = (("forbidden", "forbidden"), ("host_not_found", "not_found"), ("bad_response", "bad_response"),
             ("whatever", "error"))
    for api_code, stored in cases:
        api = FakeWm()
        api.fail["diagnostics"] = ApiError(api_code)
        collect(gw, api, force=True)
        assert metric(db, cid, "diagnostics").error == stored


def test_rejected_numbers_become_bad_response_not_a_write(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.clicks = 1000.0  # кликов больше показов: проверка каталога отвергает
    counts = collect(gw, api)
    assert counts["search_rejected"] == 1 and metric(db, cid, "search").error == "bad_response"
    assert metric(db, cid, "search").data is None


def test_recent_attempt_is_skipped_unless_forced(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    collect(gw, api)
    n = len(api.calls)
    counts = collect(gw, api)
    assert counts["recent"] == 3 and len(api.calls) == n
    collect(gw, api, force=True)
    assert len(api.calls) == 2 * n


def test_older_run_does_not_overwrite_newer_row(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    collect(gw, api)
    stamp = metric(db, cid, "diagnostics").attempted_at
    api.diag = {"FATAL": 5, "CRITICAL": 5, "POSSIBLE_PROBLEM": 5, "RECOMMENDATION": 5, "checked": 9}
    counts = collect(gw, api, clock=lambda: stamp - timedelta(hours=1), force=True)
    assert counts["diagnostics_older"] == 1
    assert metric(db, cid, "diagnostics").data["problems_fatal"] == 0  # более старый прогон новый не затер


def test_attempted_at_is_run_start(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    start = now() - timedelta(minutes=2)
    collect(gw, FakeWm(), clock=lambda: start)
    for source in wc.SOURCES:
        assert metric(db, cid, source).attempted_at == start


def test_rows_are_committed_for_other_sessions(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    collect(gw, FakeWm())
    with session_factory()() as other:  # другая сессия видит записанное: прогон не оставил незавершенную транзакцию
        assert other.scalar(select(SiteMetric.status).where(SiteMetric.client_id == cid,
                                                           SiteMetric.source == "indexing")) == "ok"


# ---- блокировка и 429 ------------------------------------------------------------------------------------------


def test_second_run_for_same_client_and_source_is_not_started(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    key = "echo:wm:%s:diagnostics" % cid
    engine = session_factory().kw["bind"]
    with engine.connect() as other:
        assert other.scalar(text("SELECT pg_try_advisory_lock(hashtextextended(:k, 0))"), {"k": key})
        other.commit()
        try:
            api = FakeWm()
            counts = collect(gw, api)
        finally:
            other.execute(text("SELECT pg_advisory_unlock(hashtextextended(:k, 0))"), {"k": key})
            other.commit()
    assert counts["busy"] == 1 and "diagnostics" not in api.names()  # занятая пара пропущена, остальные идут
    assert metric(db, cid, "diagnostics") is None and metric(db, cid, "search").status == "ok"
    assert collect(gw, api, force=True)["busy"] == 0  # блокировка снята: дальше работает


def test_concurrent_runs_of_one_client_write_once(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    gate, entered = threading.Event(), threading.Event()
    api = FakeWm()
    inner = api.webmaster_diagnostics

    def slow(token, host_id):
        entered.set()
        assert gate.wait(10)
        return inner(token, host_id)

    api.webmaster_diagnostics = slow
    result = {}
    t = threading.Thread(target=lambda: result.update(first=collect(gw, api)))
    t.start()
    assert entered.wait(10)
    second_api = FakeWm()
    second = collect(gw, second_api)  # идет, пока первый держит блокировку diagnostics
    gate.set()
    t.join(10)
    assert second["busy"] == 1 and "diagnostics" not in second_api.names()
    assert result["first"]["diagnostics_ok"] == 1


def test_rate_limit_stops_client_and_waits(web, db, gw):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    api = FakeWm()
    api.fail["summary"] = ApiError("rate_limited", 600)
    t0 = now() - timedelta(hours=2)
    counts = collect(gw, api, clock=lambda: t0)
    assert counts["stopped_rate_limited"] == 1 and api.names() == ["summary"]  # остальные вызовы клиента не шли
    row = state(db, cid)
    assert row.retry_after_at == t0 + timedelta(seconds=600)
    assert metric(db, cid, "indexing").error == "rate_limited"
    assert metric(db, cid, "search") is None  # не затронут
    # пока ждем: ни одного вызова Яндекса и ни одной отправки карты, даже с --force
    api2 = FakeWm()
    c2 = collect(gw, api2, clock=lambda: t0 + timedelta(seconds=599), force=True)
    assert api2.calls == [] and c2["rate_limit_wait"] == 1
    # срок вышел: работаем дальше
    c3 = collect(gw, api2, clock=lambda: t0 + timedelta(seconds=601), force=True)
    assert c3["rate_limit_wait"] == 0 and c3["search_ok"] == 1 and "submit" in api2.names()


def test_rate_limit_without_wait_uses_minimum(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.fail["diagnostics"] = ApiError("rate_limited")  # срока нет: не меньше минуты
    t0 = now()
    collect(gw, api, clock=lambda: t0)
    assert state(db, cid).retry_after_at >= t0 + timedelta(seconds=wc.MIN_WAIT - 1)


def test_rejected_token_stops_client_and_leaves_connection_status(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.fail["summary"] = ApiError("token_rejected")
    counts = collect(gw, api)
    assert counts["stopped_token_rejected"] == 1 and api.names() == ["summary"]
    assert metric(db, cid, "indexing").error == "token_rejected"
    db.expire_all()
    assert db.scalar(select(Connection.status)) == "active"  # статус решает ежедневная проверка, не сборщик


# ---- кого собираем ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kw", [{"host": "https:other.ru:443"}, {"host": None}])
def test_skips_mismatched_or_unselected_sites(web, db, gw, kw):
    setup_client(web, db, gw, **kw)
    api = FakeWm()
    counts = collect(gw, api)
    assert api.calls == [] and counts["clients"] == 0
    assert db.scalar(select(text("count(*)")).select_from(SiteMetric)) == 0


# ---- права на сайт Вебмастера: состояние читает сам прогон (решение 132) ------------------------------------------


def site_row(db, cid):
    db.expire_all()
    return db.scalar(select(Site).where(Site.client_id == cid))


@pytest.mark.parametrize("old", [None, "NONE", "IN_PROGRESS", "VERIFICATION_FAILED", "INTERNAL_ERROR"])
def test_unrecorded_rights_are_read_from_yandex_and_collected(web, db, gw, old):
    """Клиент выбрал сайт, но кнопку проверки не нажимал (Лида): сборщик читает права сам и собирает числа."""
    cid, token = setup_client(web, db, gw, wm_state=old)
    db.execute(text("UPDATE site SET wm_checked_at = NULL, wm_fail_reason = :r, wm_method = 'META_TAG', "
                    "wm_uin = 'code-123456' WHERE client_id = :c"),
               {"c": cid, "r": "META_TAG_NOT_FOUND" if old else None})
    db.commit()
    api = FakeWm()
    before = now()
    counts = collect(gw, api)
    assert counts["rights_verified"] == 1 and counts["error"] == 0 and counts["search_ok"] == 1
    assert api.names() == ["host_verified", "summary", "history_in_search", "history_indexing", "history",
                           "diagnostics", *LISTS]  # одно чтение прав, потом числа
    assert all(c[1] == token and c[2] == HOST for c in api.calls)
    site = site_row(db, cid)
    assert site.wm_state == "VERIFIED" and site.wm_checked_at is not None and site.wm_checked_at >= before
    assert site.wm_fail_reason is None and site.wm_method == "META_TAG" and site.wm_uin == "code-123456"
    view = web.get("/api/site/webmaster").json()  # кабинет показывает то же, без нажатия
    assert view["state"] == "verified" and view["instructions"] is None
    health = {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}
    assert health["webmaster"]["status"] == "ok" and health["search"]["status"] == "ok"


def test_run_counts_why_a_client_with_a_site_is_not_collected(web, db, gw):
    """Issue #454: строка «итог webmaster (числа)» в журнале службы показывает причину, почему клиент не собран:
    только закрытые коды и число, без клиентов и адресов."""
    cid, _ = setup_client(web, db, gw)
    assert not any(k.startswith("skip_") for k in collect(gw, FakeWm()))  # собран: ни одного пропуска
    api = FakeWm()
    db.execute(text("UPDATE site SET webmaster_host_id = NULL WHERE client_id = :c"), {"c": cid})
    db.commit()
    counts = collect(gw, api)
    assert counts["skip_no_host"] == 1 and counts["clients"] == 0 and api.calls == []
    db.execute(text("UPDATE site SET webmaster_host_id = 'https:other.ru:443' WHERE client_id = :c"), {"c": cid})
    db.commit()
    counts = collect(gw, api)
    assert counts["skip_host_mismatch"] == 1 and counts["skip_no_host"] == 0 and counts["clients"] == 0
    db.execute(text("UPDATE site SET webmaster_host_id = :h WHERE client_id = :c"), {"c": cid, "h": HOST})
    db.execute(text("UPDATE connection SET status = 'needs_action' WHERE client_id = :c"), {"c": cid})
    db.commit()
    counts = collect(gw, api)
    assert counts["skip_no_connection"] == 1 and counts["clients"] == 0 and not wc.failed(counts)
    db.execute(text("DELETE FROM connection WHERE client_id = :c"), {"c": cid})  # клиент без подключения Яндекса вовсе
    db.commit()
    counts = collect(gw, api)
    assert counts["skip_no_connection"] == 1 and counts["clients"] == 0
    assert collect(gw, api, only_slug="no-such-client") == {}  # чужой фильтр пропусков не добавляет
    assert all(re.fullmatch(r"[a-z_]{1,40}", k) for k in counts)  # ключи для белого списка echo-ctl (решение 133)


def test_counter_keys_of_all_collectors_fit_the_public_log_whitelist():
    """Решение 133: echo-ctl token-health-run печатает только ключи `[a-z_]{1,40}`; ключ с цифрой или дефисом пропал бы
    из публичного журнала с пометкой «не по белому списку». Ключи берутся из литералов `counts[...]` и кодов ошибок
    в коде сборщиков; составные ключи ("rights_" + код) собираются из этих же кодов, целиком тест их не перебирает."""
    import pathlib

    base = pathlib.Path(wc.__file__).parent
    found = set()
    for name in ("metrika_collect", "webmaster_collect", "google_metrics", "article_results"):
        found |= set(re.findall(r'(?:counts|out)\["([^"]+)"\]', (base / (name + ".py")).read_text(encoding="utf-8")))
    for name in ("webmaster_collect", "webmaster_sitemap", "yandex_api", "metrika_collect", "google_metrics",
                 "article_results", "collect_budget"):  # коды ошибок, из которых строятся составные ключи
        found |= set(re.findall(r'(?:ApiError|SitemapError|Stop|ClientTimeout)\("([a-z_]+)"',
                                (base / (name + ".py")).read_text(encoding="utf-8")))
    assert {"clients", "rights_verified", "skip_no_host", "host_not_found"} <= found
    assert [k for k in found if not re.fullmatch(r"[a-z_]{1,40}", k)] == []


def test_already_verified_rights_cost_no_extra_call(web, db, gw):
    setup_client(web, db, gw)
    api = FakeWm()
    counts = collect(gw, api)
    assert "host_verified" not in api.names() and not any(k.startswith("rights_") for k in counts)


@pytest.mark.parametrize("old", [None, "NONE", "VERIFICATION_FAILED"])
def test_not_verified_by_yandex_is_skipped_and_state_is_not_written(web, db, gw, old):
    cid, _ = setup_client(web, db, gw, wm_state=old)
    db.execute(text("UPDATE site SET wm_checked_at = NULL WHERE client_id = :c"), {"c": cid})
    db.commit()
    api = FakeWm()
    api.verified = False
    site = FakeSite()
    counts = collect(gw, api, fetch=site)
    assert counts["rights_not_verified"] == 1 and not wc.failed(counts)
    assert api.names() == ["host_verified"] and site.calls == []  # ни чисел, ни чтения карты
    row = site_row(db, cid)
    assert row.wm_state == old and row.wm_checked_at is None  # «нет данных» не становится ни «подтвержден», ни датой
    # отказ запомнен кодом сбоя в трех источниках (по нему кабинет не покажет «подключено»), чисел нет
    for source in ("indexing", "search", "diagnostics"):
        m = metric(db, cid, source)
        assert (m.status, m.error, m.data, m.subject) == ("error", "forbidden", None, "https:example.ru:443")
    assert db.scalar(select(text("count(*)")).select_from(SiteMetric)) == 3


def test_answer_without_the_flag_is_no_data(web, db, gw):
    cid, _ = setup_client(web, db, gw, wm_state=None)
    api = FakeWm()
    api.verified = None
    counts = collect(gw, api)
    assert counts["rights_unknown"] == 1 and api.names() == ["host_verified"]
    assert site_row(db, cid).wm_state is None
    assert metric(db, cid, "indexing").error == "bad_response"  # попытка записана: завтра клиент не первый


@pytest.mark.parametrize("answer", [False, None, "unavailable", "forbidden", "rate_limited", "token_rejected", "token"])
def test_client_without_rights_is_not_first_every_day(web, db, gw, monkeypatch, answer):
    """Issue #633 (A8-05): чем бы ни кончилась проверка прав, попытка записана, и клиент встает в конец очереди."""
    cid, _ = setup_client(web, db, gw, wm_state=None)
    api = FakeWm()
    if isinstance(answer, str):
        api.fail["host_verified"] = ApiError(answer)
    else:
        api.verified = answer
    if answer == "token":  # сервис токенов Яндекса не ответил
        def refused(*args, **kwargs):
            raise conn_svc.TemporaryError("сеть")

        monkeypatch.setattr(wc.conns, "access", refused)
    collect(gw, api)
    row = metric(db, cid, "indexing")
    assert row.status == "error" and row.data is None and site_row(db, cid).wm_state is None
    assert now() - row.attempted_at < timedelta(minutes=5)


def rights_run(gw, monkeypatch, answer):
    """Один сбор с таким ответом на проверку прав. False: «не подтвержден», token: сервис токенов молчит."""
    api = FakeWm()
    if isinstance(answer, str):
        api.fail["host_verified"] = ApiError(answer)
    else:
        api.verified = answer
    with monkeypatch.context() as m:
        if answer == "token":
            def refused(*args, **kwargs):
                raise conn_svc.TemporaryError("сеть")

            m.setattr(wc.conns, "access", refused)
        m.setattr(wc.ClientRun, "waiting", lambda self: False)  # пауза после прошлого 429 уже прошла
        collect(gw, api)


@pytest.mark.parametrize("today", [None, "rate_limited", "token_rejected", "bad_response", "unavailable", "token"])
@pytest.mark.parametrize("yesterday,shown", [(False, "needs_confirm"), ("forbidden", "needs_confirm"),
                                             ("host_not_found", "host_missing"), ("unavailable", "unavailable")])
def test_passing_failure_keeps_the_known_rights_refusal(web, db, gw, monkeypatch, yesterday, shown, today):
    """Приемка PR 1782: разовый сбой записывает попытку, а просьба подтвердить права в кабинете остается."""
    cid, _ = setup_client(web, db, gw, wm_state=None)
    rights_run(gw, monkeypatch, yesterday)
    assert web.get("/api/me").json()["site"]["webmaster_rights"] == shown
    before = metric(db, cid, "indexing").attempted_at
    rights_run(gw, monkeypatch, today)
    assert web.get("/api/me").json()["site"]["webmaster_rights"] == shown
    assert metric(db, cid, "indexing").attempted_at > before


def test_each_source_keeps_its_own_refusal(web, db, gw, monkeypatch):
    cid, _ = setup_client(web, db, gw, wm_state=None)
    known = {"indexing": "not_found", "search": "forbidden", "diagnostics": "yandex_unavailable"}
    for source, code in known.items():
        assert sh.record_error(db, cid, source, HOST, code)
    db.commit()
    rights_run(gw, monkeypatch, "rate_limited")
    assert {source: metric(db, cid, source).error for source in known} == known


def test_direct_answer_replaces_the_old_refusal_and_a_later_check_cancels_it(web, db, gw, monkeypatch):
    cid, _ = setup_client(web, db, gw, wm_state=None)
    for answer, shown in (("host_not_found", "host_missing"), (False, "needs_confirm"),
                          ("host_not_found", "host_missing")):
        rights_run(gw, monkeypatch, answer)
        assert web.get("/api/me").json()["site"]["webmaster_rights"] == shown
    # кнопка проверки нажата после отказа: разовый сбой следующего сбора прежний отказ не возвращает
    db.execute(update(Site).where(Site.client_id == cid).values(wm_checked_at=now()))
    db.commit()
    rights_run(gw, monkeypatch, "rate_limited")
    assert metric(db, cid, "indexing").error == "rate_limited"


def test_rights_read_failure_skips_client_without_failing_the_run(web, db, gw):
    cid, _ = setup_client(web, db, gw, wm_state=None)
    for code, saved in (("bad_response", "bad_response"), ("unavailable", "yandex_unavailable"),
                        ("host_not_found", "not_found"), ("forbidden", "forbidden")):
        api = FakeWm()
        api.fail["host_verified"] = ApiError(code)
        counts = collect(gw, api)
        assert counts["rights_" + code] == 1 and api.names() == ["host_verified"] and not wc.failed(counts)
        assert site_row(db, cid).wm_state is None
        # отказ запомнен кодом сбоя в трех источниках, чисел нет (кабинет по коду скажет клиенту, что делать)
        for source in ("indexing", "search", "diagnostics"):
            m = metric(db, cid, source)
            assert (m.status, m.error, m.data) == ("error", saved, None), (code, source)
    assert db.scalar(select(text("count(*)")).select_from(SiteMetric)) == 3


def test_rights_forbidden_detail_counter_shows_which_yandex_answer_stands_behind_forbidden(web, db, gw):
    """Issue #758: у Лиды сбор писал только «forbidden»; метка кода Яндекса идет в счетчик итога (без значений)."""
    setup_client(web, db, gw, wm_state=None)
    api = FakeWm()
    api.fail["host_verified"] = ApiError("forbidden", detail="access_forbidden")
    counts = collect(gw, api)
    assert counts["rights_forbidden"] == 1 and counts["rights_forbidden_access_forbidden"] == 1
    # ошибка без метки (старый вызов, иной код) счетчика-метки не создает
    api = FakeWm()
    api.fail["host_verified"] = ApiError("forbidden")
    counts = collect(gw, api)
    assert counts["rights_forbidden"] == 1 and not [k for k in counts if k.startswith("rights_forbidden_")]
    # метка вне формата не проходит в счетчик: итог token-health-run принимает только [a-z_]{1,40}
    for bad in ("ACCESS", "a-b", "a b", "x" * 25, "", "https://x"):
        api = FakeWm()
        api.fail["host_verified"] = ApiError("forbidden", detail=bad)
        counts = collect(gw, api)
        assert not [k for k in counts if k.startswith("rights_forbidden_")], bad
    # все ключи счетчиков укладываются в разрешенный итогом вид
    api = FakeWm()
    api.fail["host_verified"] = ApiError("forbidden", detail="a_" * 12)
    counts = collect(gw, api)
    assert all(re.fullmatch(r"[a-z_]{1,40}", k) for k in counts), list(counts)


def test_number_source_forbidden_detail_counter(web, db, gw):
    """Права подтверждены, а чтение чисел получило 403: метка кода Яндекса рядом со счетчиком источника."""
    setup_client(web, db, gw)
    api = FakeWm()
    api.fail["summary"] = ApiError("forbidden", detail="access_forbidden")
    counts = collect(gw, api)
    assert counts["indexing_forbidden"] == 1 and counts["indexing_forbidden_access_forbidden"] == 1
    assert all(re.fullmatch(r"[a-z_]{1,40}", k) for k in counts), list(counts)


def test_rights_refusal_keeps_earlier_numbers_and_sends_client_to_the_back_of_the_queue(web, db, gw):
    """Прежние числа и их дата остаются (решение 78); попытка пишется, поэтому такой клиент уходит в конец отбора."""
    cid, _ = setup_client(web, db, gw, wm_state="VERIFICATION_FAILED")
    db.execute(text("UPDATE site SET wm_checked_at = NULL WHERE client_id = :c"), {"c": cid})
    db.commit()
    api = FakeWm()
    assert collect(gw, api, clock=lambda: now() - timedelta(hours=2))["rights_verified"] == 1
    db.expire_all()
    before = metric(db, cid, "indexing")
    assert before.status == "ok"
    kept, fetched, attempted = dict(before.data), before.fetched_at, before.attempted_at
    db.execute(text("UPDATE site SET wm_state = NULL WHERE client_id = :c"), {"c": cid})
    db.commit()
    api = FakeWm()
    api.fail["host_verified"] = ApiError("forbidden")
    collect(gw, api, force=True)
    after = metric(db, cid, "indexing")
    assert (after.status, after.error, after.data, after.fetched_at) == ("error", "forbidden", kept, fetched)
    assert after.attempted_at > attempted


def test_rights_read_rate_limit_waits_and_rejected_token_stops(web, db, gw):
    cid, _ = setup_client(web, db, gw, wm_state=None)
    api = FakeWm()
    api.fail["host_verified"] = ApiError("rate_limited", 300)
    counts = collect(gw, api)
    assert counts["rights_rate_limited"] == 1 and counts["stopped_rate_limited"] == 1
    assert state(db, cid).retry_after_at is not None
    again = FakeWm()
    assert collect(gw, again, force=True)["rate_limit_wait"] == 1 and again.calls == []  # до срока клиента не трогаем
    db.execute(text("DELETE FROM wm_sync"))
    db.commit()
    api = FakeWm()
    api.fail["host_verified"] = ApiError("token_rejected")
    counts = collect(gw, api)
    assert counts["stopped_token_rejected"] == 1 and api.names() == ["host_verified"]
    db.expire_all()
    assert db.scalar(select(Connection.status)) == "active"  # статус подключения решает token_health
    assert site_row(db, cid).wm_state is None


def test_site_changed_during_rights_read_is_not_written(web, db, gw):
    """Клиент сменил сайт Вебмастера, пока шел вызов: «подтвержден» про прежний сайт к новому не относится."""
    cid, _ = setup_client(web, db, gw, wm_state=None)

    class Api(FakeWm):
        def webmaster_host_verified(self, token, host_id):
            with session_factory()() as other:
                other.execute(text("UPDATE site SET webmaster_host_id = 'https:www.example.ru:443' "
                                   "WHERE client_id = :c"), {"c": cid})
                other.commit()
            return super().webmaster_host_verified(token, host_id)

    api = Api()
    counts = collect(gw, api)
    assert counts["rights_site_changed"] == 1 and api.names() == ["host_verified"]
    row = site_row(db, cid)
    assert row.wm_state is None and row.webmaster_host_id == "https:www.example.ru:443"


def test_site_url_changed_between_selection_and_rights_read_is_not_collected(web, db, gw, monkeypatch):
    """Клиентов отобрали по прежнему адресу, потом адрес сменили: у нового адреса состояние не читаем и не пишем."""
    cid, _ = setup_client(web, db, gw, wm_state=None)
    real = wc.eligible
    monkeypatch.setattr(wc, "eligible", lambda db_, slug=None: [(c, h, "https://old.example.ru")
                                                                for c, h, _u in real(db_, slug)])
    api = FakeWm()
    counts = collect(gw, api)
    assert counts["rights_site_changed"] == 1 and api.calls == []
    assert site_row(db, cid).wm_state is None


def test_rights_are_read_only_for_own_client_with_own_token(web, db, gw):
    cid_a, token_a = setup_client(web, db, gw, wm_state=None, token="TOKEN-AAAA")
    gw.info = y.YandexUser("2002", "petr", "Петр")
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    cid_b = other.get("/api/me").json()["client"]["id"]
    conn_b = db.scalar(select(Connection).where(Connection.client_id == cid_b))
    db.add(Site(client_id=cid_b, url="https://shop.ru", engine="wordpress", webmaster_host_id="https:shop.ru:443",
                wm_state=None))
    db.commit()
    conn_svc.save_tokens(db, cid_b, conn_b.created_by, conn_b.provider_uid,
                         y.Tokens("TOKEN-BBBB", "R", 9999999999, None))

    class Api(FakeWm):
        def webmaster_host_verified(self, token, host_id):
            super().webmaster_host_verified(token, host_id)
            return host_id == HOST  # у второго клиента Яндекс прав не подтверждает

    api = Api()
    counts = collect(gw, api, fetch=FakeSite({SITE + "/sitemap.xml": resp(SITE + "/sitemap.xml", body=urlset("/"))}))
    assert counts["rights_verified"] == 1 and counts["rights_not_verified"] == 1
    reads = {(c[1], c[2]) for c in api.calls if c[0] == "host_verified"}
    assert reads == {("TOKEN-AAAA", HOST), ("TOKEN-BBBB", "https:shop.ru:443")}
    assert {c[1] for c in api.calls if c[0] == "summary"} == {"TOKEN-AAAA"}  # числа только у подтвержденного
    assert site_row(db, cid_a).wm_state == "VERIFIED" and site_row(db, cid_b).wm_state is None
    other = metric(db, cid_b, "search")  # у второго клиента числа не собраны, отказ запомнен только у него
    assert (other.status, other.error, other.data) == ("error", "forbidden", None)
    assert metric(db, cid_a, "search").status == "ok"


def test_skips_revoked_and_needs_action_connection(web, db, gw):
    setup_client(web, db, gw)
    for status in ("revoked", "needs_action"):
        db.execute(text("UPDATE connection SET status = :s"), {"s": status})
        db.commit()
        api = FakeWm()
        collect(gw, api)
        assert api.calls == []


def test_tokens_come_only_from_own_connection(web, db, gw):
    cid_a, token_a = setup_client(web, db, gw, token="TOKEN-AAAA")
    gw.info = y.YandexUser("2002", "petr", "Петр")
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    cid_b = other.get("/api/me").json()["client"]["id"]
    conn_b = db.scalar(select(Connection).where(Connection.client_id == cid_b))
    db.add(Site(client_id=cid_b, url="https://shop.ru", engine="wordpress", webmaster_host_id="https:shop.ru:443",
                wm_state="VERIFIED", wm_checked_at=now()))
    db.commit()
    tokens_b = y.Tokens("TOKEN-BBBB", "R", 9999999999, None)
    conn_svc.save_tokens(db, cid_b, conn_b.created_by, conn_b.provider_uid, tokens_b)
    api = FakeWm()
    api.fail["summary"] = [None, ApiError("token_rejected")]  # первый клиент проходит, у второго отказ
    site = FakeSite({SITE + "/sitemap.xml": resp(SITE + "/sitemap.xml", body=urlset("/"))})
    counts = collect(gw, api, fetch=site)
    assert counts["stopped_token_rejected"] == 1
    by_token = {}
    for name, token, host, *_ in api.calls:
        by_token.setdefault(token, []).append((name, host))
    # чужой токен и чужой сайт не смешаны; у второго клиента после отказа вызовов больше нет
    assert set(by_token) == {"TOKEN-AAAA", "TOKEN-BBBB"}
    assert {h for _, h in by_token["TOKEN-AAAA"]} == {HOST}
    assert by_token["TOKEN-BBBB"] == [("summary", "https:shop.ru:443")]
    mine = {m.source: m for m in db.scalars(select(SiteMetric).where(SiteMetric.client_id == cid_a))}
    assert {k: v.status for k, v in mine.items()} == {"indexing": "ok", "search": "ok", "diagnostics": "ok"}
    theirs = {m.source: m for m in db.scalars(select(SiteMetric).where(SiteMetric.client_id == cid_b))}
    assert {k: (v.status, v.error) for k, v in theirs.items()} == {"indexing": ("error", "token_rejected")}
    assert all(m.subject == "https:example.ru:443" for m in mine.values())
    assert all(m.subject == "https:shop.ru:443" for m in theirs.values())


def test_only_selected_client_is_collected(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    assert collect(gw, api, only_slug="no-such-client")["clients"] == 0 and api.calls == []
    slug = db.scalar(select(Client.slug).where(Client.id == cid))
    assert collect(gw, api, only_slug=slug)["clients"] == 1


# ---- карта сайта -----------------------------------------------------------------------------------------------


def test_connect_asks_all_read_rights_and_statistics_button_stays(web, db, gw):
    setup_client(web, db, gw)
    route = "/api/connections/yandex/start"
    for extra, expected in (({}, set(y.SCOPES)), ({"json": {"webmaster_access": "statistics"}}, set(VERIFY.split()))):
        response = web.post(route, headers=H, **extra)
        assert response.status_code == 200
        scopes = parse_qs(urlsplit(response.json()["url"]).query)["scope"]
        assert len(scopes) == 1 and set(scopes[0].split()) == expected
    # с решения владельца 19.12 обычное подключение тоже просит webmaster:verify; без него подключение рабочее
    assert "webmaster:verify" in y.SCOPES and "webmaster:verify" not in y.BASE_SCOPES
    for invalid in ({"webmaster_access": True}, {"webmaster_access": "statistics", "write": True}):
        assert web.post(route, headers=H, json=invalid).status_code in (400, 422)


@pytest.mark.parametrize("granted", [None, "login:info metrika:read webmaster:hostinfo"])
def test_normal_connect_without_verify_still_works(web, db, gw, granted):
    """Обычное подключение просит webmaster:verify, но если Яндекс выдал только базовые права, подключение рабочее
    (не scopes_missing), а в connection.scopes нет verify: его добирает кнопка статистики. Полная выдача без списка
    прав (Яндекс опускает scope) записывает весь запрошенный набор."""
    setup_client(web, db, gw)
    url = web.post("/api/connections/yandex/start", headers=H).json()["url"]
    gw.scope = granted
    location = web.get("/auth/yandex/callback", params={"state": parse_qs(urlsplit(url).query)["state"][0],
                                                       "code": "code-3"}).headers["location"]
    assert "connect_error" not in location
    db.expire_all()
    saved = db.scalar(select(Connection))
    assert saved.status == "active"
    assert ("webmaster:verify" in saved.scopes.split()) == (granted is None)


@pytest.mark.parametrize("outcome", ["denied", "partial", "full"])
def test_statistics_callback_keeps_previous_access_on_refusal(web, db, gw, outcome):
    setup_client(web, db, gw)
    before = db.scalar(select(Connection)).access_token_enc
    url = web.post("/api/connections/yandex/start", headers=H, json={"webmaster_access": "statistics"}).json()["url"]
    params = {"state": parse_qs(urlsplit(url).query)["state"][0]}
    if outcome == "denied":
        params["error"] = "access_denied"
    else:
        params["code"] = "code-2"
        if outcome == "full":
            gw.scope = VERIFY
    location = web.get("/auth/yandex/callback", params=params).headers["location"]
    db.expire_all()
    saved = db.scalar(select(Connection))
    if outcome == "full":
        assert "connected=1" in location and "webmaster:verify" in saved.scopes.split()
    else:
        expected = "denied" if outcome == "denied" else "scopes_missing"
        assert "connect_error=" + expected in location
        assert saved.access_token_enc == before and "webmaster:verify" not in saved.scopes.split()


def by_link(db, cid, agreed):
    """Доступ дал клиент по ссылке: agreed это кнопка «Подключить и добавить...», иначе «Только чтение»."""
    db.execute(text("UPDATE connection SET delegated_domain = :d, write_consent_at = :a WHERE client_id = :c"),
               {"d": "example.ru", "a": now() if agreed else None, "c": cid})
    db.commit()


@pytest.mark.parametrize("scope, read_only", [
    ("login:info metrika:read webmaster:hostinfo", False),  # Яндекс не выдал право на запись
    ("login:info metrika:read webmaster:verify", False),
    (VERIFY, True),  # клиент по ссылке нажал «Только чтение, ничего не добавлять»
])
def test_sitemap_without_write_permission_is_read_but_not_submitted(web, db, gw, scope, read_only):
    cid, _ = setup_client(web, db, gw, scope=scope)
    if read_only:
        by_link(db, cid, agreed=False)
    api = FakeWm()
    counts = collect(gw, api)
    assert "submit" not in api.names() and counts["sitemap_permission_missing"] == 1
    row = state(db, cid)
    assert row.read_status == "ok" and row.sitemap_urls == 3 and row.sitemap_url == SM_URL
    assert row.submit_status == "permission_missing" and row.attempted_at is None  # попыткой не считается
    assert not journal(db, cid, "webmaster.sitemap_submit")
    sm_src = {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}["sitemap"]
    assert sm_src["status"] == "no_data" and sm_src["reason"] == "sitemap_permission_missing"
    assert {i["key"]: i["value"] for i in sm_src["items"]}["sitemap_urls"] == 3


def test_sitemap_is_sent_when_the_client_agreed_by_link(web, db, gw):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    by_link(db, cid, agreed=True)
    api = FakeWm()
    assert collect(gw, api)["sitemap_submit_ok"] == 1 and "submit" in api.names()
    assert state(db, cid).submit_status == "ok" and len(journal(db, cid, "webmaster.sitemap_submit")) == 1


def test_sitemap_waiting_for_permission_goes_out_when_it_appears(web, db, gw):
    """Прежние клиенты: карта прочитана и помечена permission_missing, отправка уходит следующим сбором."""
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    by_link(db, cid, agreed=False)
    api, t0 = FakeWm(), now() - timedelta(days=2)
    collect(gw, api, clock=lambda: t0)
    assert state(db, cid).submit_status == "permission_missing"
    by_link(db, cid, agreed=True)
    assert collect(gw, api, clock=lambda: t0 + timedelta(days=1))["sitemap_submit_ok"] == 1


@pytest.mark.parametrize("reason", ["suspended", "deletion_request"])
def test_stopped_client_gets_numbers_but_no_sitemap(web, db, gw, reason):
    """Легкая остановка: сбор чисел идет, а в аккаунт клиента не пишем ничего."""
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    if reason == "suspended":
        db.execute(text("UPDATE client SET status = 'suspended' WHERE id = :c"), {"c": cid})
    else:
        db.add(DeletionRequest(client_id=cid, client_ref=str(cid), status="new"))
    db.commit()
    api = FakeWm()
    counts = collect(gw, api)
    assert metric(db, cid, "indexing").status == "ok" and counts["sitemap_hold"] == 1
    assert "submit" not in api.names() and state(db, cid).attempted_at is None


def test_no_sitemap_after_restore(web, db, gw):
    """Issue #1635: база из копии, доступ могли отозвать после нее. Числа собираем, в аккаунт клиента не пишем."""
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    restore_hold(db)
    api, t0 = FakeWm(), now() - timedelta(days=2)
    counts = collect(gw, api, clock=lambda: t0)
    assert metric(db, cid, "indexing").status == "ok" and counts["sitemap_restore_hold"] == 1
    assert "submit" not in api.names() and state(db, cid).attempted_at is None
    restore_hold(db, None)
    assert collect(gw, api, clock=lambda: t0 + timedelta(days=1))["sitemap_submit_ok"] == 1


@pytest.mark.parametrize("change", ["revoked", "reconnected"])
def test_connection_changed_while_collecting_sends_nothing(web, db, gw, change):
    """Доступ «Только чтение» отключили или заменили, пока читалась карта: разрешение к нашему токену не относится."""
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    by_link(db, cid, agreed=False)

    class Changing(FakeSite):
        def __call__(self, url, limit):
            if not self.calls:
                with session_factory()() as other:
                    if change == "revoked":
                        conn_svc.revoke(other, cid)
                    else:
                        conn = conn_svc.get(other, cid)
                        conn_svc.save_tokens(other, cid, conn.created_by, "other-uid",
                                             y.Tokens("NEW", "R", 9999999999, VERIFY))
                    other.commit()
            return super().__call__(url, limit)

    api = FakeWm()
    counts = collect(gw, api, fetch=Changing())
    assert counts["sitemap_connection_changed"] == 1 and "submit" not in api.names()
    assert state(db, cid).attempted_at is None


def test_health_does_not_blame_read_only_access_once_sending_is_allowed(web, db, gw):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    by_link(db, cid, agreed=False)
    collect(gw, FakeWm())
    by_link(db, cid, agreed=True)  # до ближайшего сбора в базе еще прежняя отметка permission_missing
    src = {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}["sitemap"]
    assert src["reason"] == "sitemap_not_sent_yet"


def test_sitemap_submitted_once_then_only_on_change(web, db, gw):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    api = FakeWm()
    site = FakeSite()
    t0 = now() - timedelta(days=3)
    collect(gw, api, fetch=site, clock=lambda: t0)
    submits = [c for c in api.calls if c[0] == "submit"]
    assert len(submits) == 1 and submits[0][3] == SM_URL and submits[0][2] == HOST
    row = state(db, cid)
    assert row.submit_status == "ok" and row.submit_hash == row.sitemap_hash and row.attempted_at == t0
    entry = journal(db, cid, "webmaster.sitemap_submit")
    assert len(entry) == 1 and entry[0].actor_role == "system"
    assert entry[0].detail == {"result": "ok", "reason": "first", "urls": 3, "robots": False, "listed": False,
                               "map": sm.map_key(HOST, SM_URL)}
    # дальше: сколько ни запускай, карта не менялась и по таймеру не уходит
    for days in (2, 1, 0):
        counts = collect(gw, api, fetch=site, clock=lambda d=days: now() - timedelta(days=d), force=True)
        assert counts["sitemap_unchanged"] == 1
    assert len([c for c in api.calls if c[0] == "submit"]) == 1
    # карта изменилась, но с прошлой попытки не прошло предела SUBMIT_INTERVAL: ждем
    site.pages[SM_URL] = resp(SM_URL, body=urlset("/", "/a", "/b", "/c"))
    soon = collect(gw, api, fetch=site, clock=lambda: t0 + timedelta(hours=21), force=True)
    assert soon["sitemap_daily_limit"] == 1 and len([c for c in api.calls if c[0] == "submit"]) == 1
    # предел прошел: уходит ровно один раз
    later = collect(gw, api, fetch=site, clock=lambda: t0 + timedelta(hours=25), force=True)
    assert later["sitemap_submit_ok"] == 1 and len([c for c in api.calls if c[0] == "submit"]) == 2
    assert journal(db, cid, "webmaster.sitemap_submit")[-1].detail["reason"] == "changed"
    again = collect(gw, api, fetch=site, clock=lambda: t0 + timedelta(hours=50), force=True)
    assert again["sitemap_unchanged"] == 1 and len([c for c in api.calls if c[0] == "submit"]) == 2


def test_sitemap_order_and_lastmod_do_not_count_as_change(web, db, gw):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    api, site = FakeWm(), FakeSite()
    t0 = now() - timedelta(days=3)
    collect(gw, api, fetch=site, clock=lambda: t0)
    body = urlset("/b", "/", "/a").replace(b"2026-12-01", b"2026-12-14")
    site.pages[SM_URL] = resp(SM_URL, body=body)
    counts = collect(gw, api, fetch=site, clock=lambda: t0 + timedelta(days=2), force=True)
    assert counts["sitemap_unchanged"] == 1 and len([c for c in api.calls if c[0] == "submit"]) == 1


def test_failed_submit_is_retried_but_not_more_than_once_a_day(web, db, gw):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    api, site = FakeWm(), FakeSite()
    api.fail["submit"] = [ApiError("forbidden"), ApiError("unavailable")]
    t0 = now() - timedelta(days=5)
    c1 = collect(gw, api, fetch=site, clock=lambda: t0)
    assert c1["sitemap_submit_forbidden"] == 1
    assert state(db, cid).submit_status == "forbidden" and state(db, cid).submit_hash is None
    src = {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}["sitemap"]
    assert src["status"] == "error" and src["reason"] == "sitemap_send_failed"
    c2 = collect(gw, api, fetch=site, clock=lambda: t0 + timedelta(hours=2), force=True)
    assert c2["sitemap_daily_limit"] == 1 and api.names().count("submit") == 1  # в тот же день не повторяем
    c3 = collect(gw, api, fetch=site, clock=lambda: t0 + timedelta(hours=25), force=True)
    assert c3["sitemap_submit_yandex_unavailable"] == 1 and api.names().count("submit") == 2
    src = {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}["sitemap"]
    assert src["reason"] == "yandex_unavailable"
    assert journal(db, cid, "webmaster.sitemap_submit")[-1].detail["reason"] == "retry"
    c4 = collect(gw, api, fetch=site, clock=lambda: t0 + timedelta(hours=50), force=True)
    assert c4["sitemap_submit_ok"] == 1 and state(db, cid).submit_status == "ok"
    c5 = collect(gw, api, fetch=site, clock=lambda: t0 + timedelta(hours=80), force=True)
    assert c5["sitemap_unchanged"] == 1 and api.names().count("submit") == 3


@pytest.mark.parametrize("status, code, reason, counters", [
    (404, "RESOURCE_NOT_FOUND", "sitemap_send_failed",
     {"sitemap_submit_error": 1, "sitemap_submit_http_not_found": 1, "sitemap_submit_code_resource_not_found": 1}),
    (301, None, "sitemap_send_failed", {"sitemap_submit_error": 1, "sitemap_submit_http_redirect": 1}),
    (503, None, "yandex_unavailable",
     {"sitemap_submit_yandex_unavailable": 1, "sitemap_submit_http_busy": 1}),
    (500, "SOME_FAILURE", "yandex_unavailable",
     {"sitemap_submit_yandex_unavailable": 1, "sitemap_submit_http_internal": 1,
      "sitemap_submit_code_some_failure": 1}),
    (502, None, "yandex_unavailable",
     {"sitemap_submit_yandex_unavailable": 1, "sitemap_submit_http_bad_gateway": 1}),
    (504, None, "yandex_unavailable",
     {"sitemap_submit_yandex_unavailable": 1, "sitemap_submit_http_gateway_timeout": 1}),
    (507, None, "yandex_unavailable",
     {"sitemap_submit_yandex_unavailable": 1, "sitemap_submit_http_server": 1}),
    (None, None, "yandex_unavailable",
     {"sitemap_submit_yandex_unavailable": 1, "sitemap_submit_no_answer": 1}),
])
def test_refused_submit_names_the_reply(web, db, gw, status, code, reason, counters):
    """Отказ Яндекса это не «Яндекс не отвечает», и по строке итога видно, чем именно он ответил."""
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    api = FakeWm()
    refusal = ApiError("unavailable", status=status)
    refusal.error_code = code
    api.fail["submit"] = [refusal]
    counts = collect(gw, api, fetch=FakeSite())
    got = {k: v for k, v in counts.items() if k.startswith("sitemap_submit_") and v}
    assert got == counters
    assert all(re.fullmatch(r"[a-z_]{1,40}", k) for k in got)  # иначе итог token-health-run строку не пропустит
    src = {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}["sitemap"]
    assert (src["status"], src["reason"]) == ("error", reason)


@pytest.mark.parametrize("tail, counter", [("user-added-sitemaps", "sitemap_known_added"),
                                           ("sitemaps", "sitemap_known_found")])
@pytest.mark.parametrize("scope, by_client", [(VERIFY, None), (VERIFY, False),
                                              ("login:info metrika:read webmaster:hostinfo", None)])
def test_sitemap_yandex_already_knows_is_not_sent(web, db, gw, tail, counter, scope, by_client):
    """Карта уже есть в списках Вебмастера: записи в аккаунт нет даже при праве на нее, состояние «знает», не сбой."""
    cid, _ = setup_client(web, db, gw, scope=scope)
    if by_client is not None:
        by_link(db, cid, agreed=by_client)
    api, t0 = FakeWm(), now() - timedelta(days=5)
    api.listed = {tail: (SM_URL,)}
    counts = collect(gw, api, clock=lambda: t0)
    assert counts[counter] == 1 and "submit" not in api.names()
    row = state(db, cid)
    assert row.submit_status == "known" and row.submit_hash == row.sitemap_hash and row.submitted_at is None
    assert not journal(db, cid, "webmaster.sitemap_submit")  # в аккаунт клиента ничего не записали
    asked = len(api.names())
    again = collect(gw, api, clock=lambda: t0 + timedelta(days=2))
    assert again["sitemap_unchanged"] == 1
    assert not [n for n in api.names()[asked:] if n.startswith("listed_")]  # карта та же: не переспрашиваем


def test_known_sitemap_is_shown_as_known_not_as_sent(web, db, gw):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    api = FakeWm()
    api.listed = {"sitemaps": (SM_URL,)}
    collect(gw, api)
    src = {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}["sitemap"]
    assert (src["status"], src["reason"]) == ("ok", None) and "уже знает" in src["note"]
    assert "submitted_at" not in {i["key"] for i in src["items"]}


def test_known_sitemap_that_changed_and_vanished_from_the_lists_is_sent(web, db, gw):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    api, site, t0 = FakeWm(), FakeSite(), now() - timedelta(days=5)
    api.listed = {"sitemaps": (SM_URL,)}
    collect(gw, api, fetch=site, clock=lambda: t0)
    api.listed = {}
    site.pages[SM_URL] = resp(SM_URL, body=urlset("/", "/new"))
    counts = collect(gw, api, fetch=site, clock=lambda: t0 + timedelta(days=1))
    assert counts["sitemap_changed"] == 1 and counts["sitemap_submit_ok"] == 1
    assert state(db, cid).submit_status == "ok" and state(db, cid).submitted_at is not None


def test_changed_sitemap_we_sent_before_is_known_and_keeps_its_date(web, db, gw):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    api, site, t0 = FakeWm(), FakeSite(), now() - timedelta(days=5)
    collect(gw, api, fetch=site, clock=lambda: t0)
    sent_at = state(db, cid).submitted_at
    api.listed = {"user-added-sitemaps": (SM_URL,)}  # Яндекс принял карту и держит ее в списке
    site.pages[SM_URL] = resp(SM_URL, body=urlset("/", "/new"))
    collect(gw, api, fetch=site, clock=lambda: t0 + timedelta(days=1))
    row = state(db, cid)
    assert api.names().count("submit") == 1 and row.submit_status == "known"
    assert row.submit_hash == row.sitemap_hash and row.submitted_at == sent_at
    src = {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}["sitemap"]
    assert "submitted_at" in {i["key"] for i in src["items"]} and "уже знает" in src["note"]


@pytest.mark.parametrize("change, counter", [
    ("revoked", "sitemap_connection_changed"), ("read_only", "sitemap_permission_missing"),
    ("held", "sitemap_hold"), ("restored", "sitemap_restore_hold")])
def test_access_lost_while_reading_the_lists_stops_the_submit(web, db, gw, monkeypatch, change, counter):
    """Между проверкой прав и записью идут два чтения: доступ проверяется еще раз прямо перед отправкой."""
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    by_link(db, cid, agreed=True)

    class Losing(FakeWm):
        def webmaster_sitemap_listed(self, token, host_id, tail, sitemap_url):
            if change == "held":
                monkeypatch.setattr(wc.service_hold, "is_held", lambda *a, **k: True)
            elif change == "restored":
                monkeypatch.setattr(wc.restore_guard, "outbound_block", lambda *a, **k: "restored")
            else:
                values = {"status": "revoked"} if change == "revoked" else {"write_consent_at": None}
                with session_factory()() as s:
                    s.execute(update(Connection).where(Connection.client_id == cid).values(**values))
                    s.commit()
            return super().webmaster_sitemap_listed(token, host_id, tail, sitemap_url)

    api = Losing()
    counts = collect(gw, api)
    assert counts[counter] == 1 and "listed_sitemaps" in api.names() and "submit" not in api.names()
    assert state(db, cid).attempted_at is None and not journal(db, cid, "webmaster.sitemap_submit")


def test_time_ran_out_before_the_lists_sends_nothing_and_keeps_the_day(web, db, gw, monkeypatch):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    seen = []

    def late(self, db):
        seen.append(1)
        self.budget = SimpleNamespace(check=lambda: (_ for _ in ()).throw(wc.ClientTimeout()))

    monkeypatch.setattr(wc.ClientRun, "_blocked", late)
    api = FakeWm()
    counts = collect(gw, api)
    assert seen, counts
    assert counts["client_timeout"] == 1 and not [n for n in api.names() if n in (*LISTS, "submit")]
    assert state(db, cid).attempted_at is None and state(db, cid).submit_status is None


def test_refused_list_is_named_as_an_answer(web, db, gw):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    api = FakeWm()
    refusal = ApiError("unavailable", status=404)
    refusal.error_code = "RESOURCE_NOT_FOUND"
    api.fail["listed_sitemaps"] = refusal
    counts = collect(gw, api)
    assert counts["sitemap_list_error"] == 1 and counts["sitemap_list_http_not_found"] == 1
    assert counts["sitemap_list_code_resource_not_found"] == 1 and counts["sitemap_list_no_answer"] == 0


def test_unreadable_sitemap_lists_do_not_stop_the_submit(web, db, gw):
    """Списки не прочитались: это не ответ «карты нет» и не повод молчать, карта отправляется, сбой виден счетчиком."""
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    api = FakeWm()
    refusal = ApiError("unavailable", status=500)
    api.fail["listed_user-added-sitemaps"], api.fail["listed_sitemaps"] = refusal, ApiError("bad_response")
    counts = collect(gw, api)
    assert counts["sitemap_submit_ok"] == 1 and state(db, cid).submit_status == "ok"
    assert counts["sitemap_list_yandex_unavailable"] == 1 and counts["sitemap_list_http_internal"] == 1
    assert counts["sitemap_list_bad_response"] == 1
    assert all(re.fullmatch(r"[a-z_]{1,40}", k) for k in counts if k.startswith("sitemap_"))


@pytest.mark.parametrize("read_only", [False, True])
@pytest.mark.parametrize("code, stopped", [("rate_limited", "stopped_rate_limited"),
                                           ("token_rejected", "stopped_token_rejected")])
def test_429_or_dead_token_on_the_lists_stops_before_the_submit(web, db, gw, read_only, code, stopped):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    if read_only:
        by_link(db, cid, agreed=False)
    api, t0 = FakeWm(), now() - timedelta(days=2)
    api.fail["listed_user-added-sitemaps"] = ApiError(code, 900 if code == "rate_limited" else None)
    counts = collect(gw, api, clock=lambda: t0)
    assert counts[stopped] == 1 and "submit" not in api.names() and "listed_sitemaps" not in api.names()
    row = state(db, cid)
    assert row.submit_status is None and row.attempted_at is None  # не отправляли: попытка дня не потрачена
    assert row.retry_after_at == (t0 + timedelta(seconds=900) if code == "rate_limited" else None)
    assert not journal(db, cid, "webmaster.sitemap_submit")


def test_submit_429_waits_and_does_not_retry_same_run(web, db, gw):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    api = FakeWm()
    api.fail["submit"] = ApiError("rate_limited", 900)
    t0 = now() - timedelta(days=2)
    counts = collect(gw, api, clock=lambda: t0)
    assert counts["stopped_rate_limited"] == 1 and api.names().count("submit") == 1
    row = state(db, cid)
    assert row.submit_status == "rate_limited" and row.retry_after_at == t0 + timedelta(seconds=900)
    api.fail.clear()
    waiting = collect(gw, api, clock=lambda: t0 + timedelta(seconds=100), force=True)
    assert waiting["rate_limit_wait"] == 1 and api.names().count("submit") == 1
    after = collect(gw, api, clock=lambda: t0 + timedelta(hours=25), force=True)
    assert after["sitemap_submit_ok"] == 1


def test_crash_after_claim_is_treated_as_unknown_and_retried_after_a_day(web, db, gw):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    api = FakeWm()
    t0 = now() - timedelta(days=4)
    with session_factory()() as s:
        sm.ensure(s, cid, "https:example.ru:443")
        row = s.get(WmSync, cid)
        found = sm.Sitemap(SM_URL, 3, "d" * 64)
        sm.note_read(s, row, found, t0)
        assert sm.claim(s, cid, t0)  # попытка занята, процесс «упал» до записи исхода
    assert state(db, cid).submit_status == "unknown"
    same_day = collect(gw, api, clock=lambda: t0 + timedelta(hours=1), force=True)
    assert "submit" not in api.names() and same_day["sitemap_daily_limit"] == 1
    collect(gw, api, clock=lambda: t0 + timedelta(hours=26), force=True)
    assert api.names().count("submit") == 1


def test_claim_is_enforced_by_database(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    t0 = now()
    with session_factory()() as s:
        sm.ensure(s, cid, "https:example.ru:443")
        assert sm.claim(s, cid, t0) is True
        assert sm.claim(s, cid, t0 + timedelta(hours=21)) is False  # второй прогон в тот же день отказан базой
        assert sm.claim(s, cid, t0 + sm.SUBMIT_INTERVAL) is True


def test_other_sitemap_address_is_a_new_sitemap(web, db, gw):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    api, site = FakeWm(), FakeSite()
    t0 = now() - timedelta(days=3)
    collect(gw, api, fetch=site, clock=lambda: t0)
    site.pages = {SITE + "/robots.txt": resp(SITE + "/robots.txt", body=b"Sitemap: https://example.ru/map.xml\n"),
                  SITE + "/map.xml": resp(SITE + "/map.xml", body=urlset("/", "/a", "/b"))}
    counts = collect(gw, api, fetch=site, clock=lambda: t0 + timedelta(hours=1), force=True)
    # другая карта это другая карта, но суточный предел записи в аккаунт клиента общий: адрес карты может «мигать»
    # от сбоя robots.txt, и тогда запись шла бы при каждом прогоне
    assert counts["sitemap_submit_ok"] == 0
    assert [c[3] for c in api.calls if c[0] == "submit"] == [SM_URL]
    counts = collect(gw, api, fetch=site, clock=lambda: t0 + timedelta(hours=25), force=True)
    assert counts["sitemap_submit_ok"] == 1
    assert [c[3] for c in api.calls if c[0] == "submit"] == [SM_URL, SITE + "/map.xml"]


def test_flapping_sitemap_address_does_not_write_more_than_once_a_day(web, db, gw):
    setup_client(web, db, gw, scope=VERIFY)
    api = FakeWm()
    robots = SITE + "/robots.txt"
    full = {robots: resp(robots, body=b"Sitemap: https://example.ru/map.xml\n"),
            SITE + "/map.xml": resp(SITE + "/map.xml", body=urlset("/", "/a")),
            SM_URL: resp(SM_URL, body=urlset("/", "/a"))}
    broken = {SM_URL: full[SM_URL]}  # robots.txt не ответил: остался запасной /sitemap.xml
    t0 = now() - timedelta(days=3)
    for i, pages in enumerate([full, broken, full, broken, full]):
        collect(gw, api, fetch=FakeSite(dict(pages)), clock=lambda i=i: t0 + timedelta(minutes=10 * i), force=True)
    assert len([c for c in api.calls if c[0] == "submit"]) == 1


def test_sitemap_index_over_child_limit_is_unreadable_not_cut(web, db, gw):
    children = "".join(f"<sitemap><loc>https://example.ru/s{i}.xml</loc></sitemap>" for i in range(sm.MAX_CHILDREN + 1))
    index = f'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{children}</sitemapindex>'.encode()
    pages = {SM_URL: resp(SM_URL, body=index)}
    for i in range(sm.MAX_CHILDREN + 1):
        pages[f"{SITE}/s{i}.xml"] = resp("s", body=urlset(f"/p{i}"))
    with pytest.raises(sm.SitemapError) as e:  # часть вложенных карт не читаем: хеш по десяти был бы ложным
        sm.read(SITE, FakeSite(pages))
    assert e.value.code == "unreadable"
    pages[SM_URL] = resp(SM_URL, body=index.replace(b"<sitemap><loc>https://example.ru/s10.xml</loc></sitemap>", b""))
    assert sm.read(SITE, FakeSite(pages)).count == sm.MAX_CHILDREN  # ровно предел: читаем целиком


def test_search_period_follows_days_yandex_sent(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    end = now().date() - timedelta(days=3)
    api.history_days = [(end - timedelta(days=i)).isoformat() for i in range(5, 15)]  # свежие пять дней не пришли
    collect(gw, api)
    row = metric(db, cid, "search")
    assert row.data["impressions"] == 1000  # десять дней, не 28
    assert row.period_to.date() == end - timedelta(days=5) and (row.period_to - row.period_from).days == 9


def test_diagnostics_with_unchecked_problems_do_not_claim_zero(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    every = frozenset({"FATAL", "CRITICAL", "POSSIBLE_PROBLEM", "RECOMMENDATION"})
    api.diag = {"FATAL": 0, "CRITICAL": 0, "POSSIBLE_PROBLEM": 0, "RECOMMENDATION": 0, "checked": 1, "undefined": 19,
                "unchecked": every}
    counts = collect(gw, api)
    assert counts["diagnostics_empty"] == 1 and metric(db, cid, "diagnostics") is None


@pytest.mark.parametrize("states, reason", [
    (["UNDEFINED", "UNDEFINED"], "diagnostics_not_checked"),
    ([], "diagnostics_not_checked"),
    (["ABSENT", "UNDEFINED"], "diagnostics_partial"),
])
def test_silent_diagnostics_say_that_yandex_did_not_check(web, db, gw, states, reason):
    """Сбор прошел, чисел нет: экран не говорит «еще не собрано». Снимок другого сайта Вебмастера ответом не служит."""
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.diag = {"FATAL": 0, "CRITICAL": 0, "POSSIBLE_PROBLEM": 0, "RECOMMENDATION": 0,
                "checked": states.count("ABSENT"), "undefined": states.count("UNDEFINED"),
                "unchecked": frozenset({"FATAL", "CRITICAL", "POSSIBLE_PROBLEM", "RECOMMENDATION"}), "bad_codes": 0,
                "problems": [{"code": "P_%d" % i, "severity": "FATAL", "state": s, "last_state_update": None}
                             for i, s in enumerate(states)]}

    def shown():
        return {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}["diagnostics"]

    assert shown()["reason"] == "not_collected_yet"  # сбора еще не было
    assert collect(gw, api)["diagnostics_empty"] == 1
    assert (shown()["status"], shown()["reason"], shown()["items"]) == ("no_data", reason, [])
    with session_factory()() as s:
        s.execute(update(WmSnapshot).where(WmSnapshot.client_id == cid).values(host_id="https:other.ru:443"))
        s.commit()
    assert shown()["reason"] == "not_collected_yet"
    api.diag = {"FATAL": 0, "CRITICAL": 2, "POSSIBLE_PROBLEM": 0, "RECOMMENDATION": 0, "checked": 3, "undefined": 17,
                "unchecked": frozenset({"FATAL", "CRITICAL", "POSSIBLE_PROBLEM"})}
    collect(gw, api, force=True)  # найденные проблемы это факт, непроверенная важность без находок это «нет данных»
    data = metric(db, cid, "diagnostics").data
    assert data == {"problems_fatal": None, "problems_critical": 2, "problems_possible": None,
                    "problems_recommendation": 0}


def test_token_cache_is_dropped_after_each_client(web, db, gw):
    setup_client(web, db, gw)

    class Spy(FakeWm):
        dropped = 0

        def forget_tokens(self):
            Spy.dropped += 1

    collect(gw, Spy())
    assert Spy.dropped == 1


def test_host_change_resets_sitemap_state(web, db, gw):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    api, site = FakeWm(), FakeSite()
    collect(gw, api, fetch=site, clock=lambda: now() - timedelta(days=3))
    db.execute(text("UPDATE site SET webmaster_host_id = 'https:www.example.ru:443'"))
    db.commit()
    site.pages = {"https://www.example.ru/sitemap.xml": resp("x", body=urlset("/", host="https://www.example.ru"))}
    collect(gw, api, fetch=site, force=True)
    row = state(db, cid)
    assert row.host_id == "https:www.example.ru:443" and row.submit_status == "ok"
    assert [c[2] for c in api.calls if c[0] == "submit"] == [HOST, "https:www.example.ru:443"]


def test_switching_webmaster_site_does_not_reset_the_daily_write_limit(web, db, gw):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    api = FakeWm()
    other = "https:www.example.ru:443"
    site = FakeSite({SM_URL: resp(SM_URL, body=urlset("/", "/a")),
                     "https://www.example.ru/sitemap.xml": resp("x", body=urlset("/", host="https://www.example.ru"))})
    t0 = now() - timedelta(days=3)
    for i, host in enumerate([HOST, other, HOST, other, HOST]):
        db.execute(text("UPDATE site SET webmaster_host_id = :h"), {"h": host})
        db.commit()
        collect(gw, api, fetch=site, clock=lambda i=i: t0 + timedelta(minutes=10 * i), force=True)
    assert len([c for c in api.calls if c[0] == "submit"]) == 1  # переключением сайта запись не обходится


def test_single_sitemap_over_url_limit_is_unreadable_not_cut(monkeypatch):
    monkeypatch.setattr(sm, "MAX_URLS", 3)
    with pytest.raises(sm.SitemapError) as e:
        sm.read(SITE, FakeSite({SM_URL: resp(SM_URL, body=urlset("/a", "/b", "/c", "/d"))}))
    assert e.value.code == "unreadable"
    assert sm.read(SITE, FakeSite({SM_URL: resp(SM_URL, body=urlset("/a", "/b", "/c"))})).count == 3
    # повтор внутри предела не прячет, что карта длиннее: считаем теги, а не уникальные адреса
    with pytest.raises(sm.SitemapError):
        sm.read(SITE, FakeSite({SM_URL: resp(SM_URL, body=urlset("/a", "/a", "/b", "/b"))}))


def test_sitemap_read_failures_are_visible_and_not_submitted(web, db, gw):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    cases = [
        ({}, "not_found", "action_required", "sitemap_not_found"),
        ({SM_URL: resp(SM_URL, body=b"\x1f\x8b\x08gzip")}, "unreadable", "error", "sitemap_unreadable"),
        ({SM_URL: resp(SM_URL, body=b"<urlset>", truncated=True)}, "unreadable", "error", "sitemap_unreadable"),
        ({SM_URL: resp(SM_URL, body=urlset())}, "empty", "action_required", "sitemap_empty"),
        ({SM_URL: site_probe.ProbeError("timeout", "x")}, "site_unreachable", "error", "sitemap_site_unreachable"),
        ({SM_URL: resp(SM_URL, status=503)}, "site_unreachable", "error", "sitemap_site_unreachable"),
        ({SM_URL: resp(SM_URL, body=b"<html>no</html>")}, "not_found", "action_required", "sitemap_not_found"),
    ]
    for pages, read, status, reason in cases:
        api = FakeWm()
        collect(gw, api, fetch=FakeSite(pages), force=True)
        assert "submit" not in api.names()
        assert state(db, cid).read_status == read, (pages, read)
        src = {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}["sitemap"]
        assert (src["status"], src["reason"]) == (status, reason), (pages, src)
        assert not any(i["value"] == 0 for i in src["items"])


def test_failed_read_keeps_previous_good_numbers_with_their_date(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    site = FakeSite()
    collect(gw, FakeWm(), fetch=site)
    first = state(db, cid)
    read_at, urls = first.read_at, first.sitemap_urls
    site.pages = {}
    collect(gw, FakeWm(), fetch=site, force=True)
    row = state(db, cid)
    assert row.read_status == "not_found" and row.read_at == read_at and row.sitemap_urls == urls


def test_sitemap_index_and_robots_are_read_same_host_only(web, db, gw):
    index = ('<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
             "<sitemap><loc>https://example.ru/s1.xml</loc></sitemap>"
             "<sitemap><loc>https://evil.example/s2.xml</loc></sitemap></sitemapindex>").encode()
    robots = b"User-agent: *\nSitemap: https://evil.example/x.xml\nSitemap: https://example.ru/index.xml\n"
    pages = {SITE + "/robots.txt": resp("r", body=robots, headers=[("content-type", "text/plain")]),
             SITE + "/index.xml": resp("i", body=index), SITE + "/s1.xml": resp("s", body=urlset("/a", "/b"))}
    fetch = FakeSite(pages)
    found = sm.read(SITE, fetch)
    assert found.url == SITE + "/index.xml" and found.count == 2
    assert not any("evil" in c for c in fetch.calls)  # чужой хост не запрашивался
    pages[SITE + "/s1.xml"] = resp("s", status=500)
    with pytest.raises(sm.SitemapError) as e:  # часть карты не прочитана: хеш по остальному был бы ложным
        sm.read(SITE, fetch)
    assert e.value.code == "unreadable"


def test_sitemap_digest_ignores_order_duplicates_and_entities():
    a = FakeSite({SM_URL: resp("x", body=urlset("/x", "/y", "/x"))})
    b = FakeSite({SM_URL: resp("x", body=urlset("/y", "/x"))})
    assert sm.read(SITE, a) == sm.read(SITE, b)
    c = FakeSite({SM_URL: resp("x", body=b"<urlset><url><loc>https://example.ru/q?a=1&amp;b=2</loc></url></urlset>")})
    d = FakeSite({SM_URL: resp("x", body=b"<urlset><url><loc>https://example.ru/q?a=1&b=2</loc></url></urlset>")})
    assert sm.read(SITE, c).digest == sm.read(SITE, d).digest


def test_real_fetcher_is_pinned_to_the_client_host(monkeypatch):
    seen = []

    class Spy(site_probe.Fetcher):
        def get(self, url, limit, follow=True, request_headers=None):
            seen.append(self.allowed_hosts)
            raise site_probe.ProbeError("connection", "x")

    monkeypatch.setattr(site_probe, "Fetcher", Spy)
    with pytest.raises(sm.SitemapError) as e:
        sm.read(SITE)
    assert e.value.code == "site_unreachable" and set(seen) == {frozenset({"example.ru"})}


# ---- «Здоровье сайта» после сбора ------------------------------------------------------------------------------


def test_health_shows_collected_data_and_new_sources(web, db, gw):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    make_published(db, db.get(Client, cid), "Старая", now() - timedelta(days=30), SITE + "/a")
    api = FakeWm()
    api.listing = {"urls": [], "total": 0, "complete": True}
    collect(gw, api)
    body = web.get("/api/site/health").json()
    keys = [s["key"] for s in body["sources"]]
    assert keys == ["probe", "connection", "webmaster", "sitemap", "indexing", "search", "diagnostics", "goals",
                    "google_search", "google_genai", "google_traffic", "speed"]
    by = {s["key"]: s for s in body["sources"]}
    assert by["sitemap"]["status"] == "ok" and by["sitemap"]["origin"] == "Яндекс Вебмастер"
    assert by["indexing"]["items"][2]["value"] == 1 and by["indexing"]["note"]
    assert by["search"]["period"]["from"] and by["search"]["period"]["to"]
    assert [i["value"] for i in by["diagnostics"]["items"]] == [0, 1, 2, 3]
    assert by["goals"]["status"] == "no_data"  # Метрику этот сборщик не трогает


def test_other_client_does_not_see_numbers(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    collect(gw, FakeWm())
    gw.info = y.YandexUser("2002", "petr", "Петр")
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    other_id = other.get("/api/me").json()["client"]["id"]
    db.add(Site(client_id=other_id, url=SITE, engine="wordpress", webmaster_host_id=HOST))
    db.commit()
    by = {s["key"]: s for s in other.get("/api/site/health").json()["sources"]}
    for key in ("indexing", "search", "diagnostics", "sitemap"):
        assert by[key]["items"] == [] and by[key]["status"] == "no_data"


# ---- секреты ---------------------------------------------------------------------------------------------------


def test_tokens_never_reach_logs_counts_or_tables(web, db, gw, caplog):
    cid, token = setup_client(web, db, gw, scope=VERIFY, token="TOKEN-SECRET-9X")
    api = FakeWm()
    api.fail["diagnostics"] = RuntimeError("TOKEN-SECRET-9X in message")
    with caplog.at_level(logging.DEBUG):
        counts = collect(gw, api)
    dump = " ".join(caplog.messages) + repr(dict(counts))
    dump += repr([(m.data, m.error, m.subject) for m in db.scalars(select(SiteMetric))])
    dump += repr([(a.action, a.detail, a.object_id) for a in db.scalars(select(AuditLog))])
    dump += repr([w.__dict__ for w in db.scalars(select(WmSync))])
    assert "TOKEN-SECRET-9X" not in dump and "SECRET" not in dump.replace("SECRET-ACCESS", "")


def test_url_key_normalizes_host_path_and_encoding():
    encoded = "https://example.ru/%D0%A1%D1%82%D1%80%D0%B0%D0%BD%D0%B8%D1%86%D0%B0"
    assert wc.url_key("https://www.Example.ru/Страница/") == wc.url_key(encoded)
    assert wc.url_key("https://example.ru/") == ("example.ru", "/")
    assert wc.url_key("https://example.ru/a?x=1") != wc.url_key("https://example.ru/a")


def test_digest_is_sha256_of_sorted_urls():
    found = sm.read(SITE, FakeSite({SM_URL: resp("x", body=urlset("/b", "/a"))}))
    want = hashlib.sha256("\n".join([SITE + "/a", SITE + "/b"]).encode()).hexdigest()
    assert found.digest == want and found.count == 2


# ---- замечания проверки: пограничные случаи ---------------------------------------------------------------------


def test_listing_failure_keeps_the_other_indexing_numbers(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    make_published(db, db.get(Client, cid), "Статья", now() - timedelta(days=30), SITE + "/a")
    api = FakeWm()
    api.fail["in_search"] = ApiError("unavailable")  # путь выборки не из реестра: его сбой не должен стереть остальное
    counts = collect(gw, api)
    assert counts["indexing_listing_yandex_unavailable"] == 1
    assert metric(db, cid, "indexing").data == {"articles_published": 1, "articles_in_search": None,
                                                "articles_not_in_search_14d": None, "pages_in_search": 40}
    api.fail["in_search"] = ApiError("rate_limited", 90)  # а 429 по-прежнему останавливает клиента
    counts = collect(gw, api, force=True)
    assert counts["stopped_rate_limited"] == 1


def test_sitemap_candidates_empty_forbidden_and_too_long(web, db, gw):
    robots = resp("r", body=b"Sitemap: https://example.ru/old.xml\nSitemap: https://example.ru/" + b"a" * 600 + b"\n",
                  headers=[("content-type", "text/plain")])
    pages = {SITE + "/robots.txt": robots, SITE + "/old.xml": resp("o", body=urlset()),
             SM_URL: resp(SM_URL, body=urlset("/", "/a"))}
    found = sm.read(SITE, FakeSite(pages))  # пустая карта из robots.txt не мешает живой рядом
    assert found.url == SM_URL and found.count == 2
    pages.pop(SM_URL)
    with pytest.raises(sm.SitemapError) as e:
        sm.read(SITE, FakeSite(pages))
    assert e.value.code == "unreadable"  # длинный адрес пропущен, а не записан в базу
    with pytest.raises(sm.SitemapError) as e:
        sm.read(SITE, FakeSite({SM_URL: resp(SM_URL, status=403)}))
    assert e.value.code == "unreadable"  # защита сайта не пустила: это не «карты нет»
    with pytest.raises(sm.SitemapError) as e:
        sm.read(SITE, FakeSite({SM_URL: resp(SM_URL, status=429)}))
    assert e.value.code == "unreadable"


def test_revoked_permission_does_not_resend_an_accepted_map(web, db, gw):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    api, site = FakeWm(), FakeSite()
    t0 = now() - timedelta(days=6)
    collect(gw, api, fetch=site, clock=lambda: t0)
    db.execute(text("UPDATE connection SET scopes = 'login:info metrika:read webmaster:hostinfo'"))
    db.commit()
    site.pages[SM_URL] = resp(SM_URL, body=urlset("/", "/z"))  # карта изменилась, права на запись нет
    collect(gw, api, fetch=site, clock=lambda: t0 + timedelta(days=2), force=True)
    assert state(db, cid).submit_status == "permission_missing"
    site.pages[SM_URL] = resp(SM_URL, body=urlset("/", "/a", "/b"))  # вернулась прежняя карта, уже принятая Яндексом
    collect(gw, api, fetch=site, clock=lambda: t0 + timedelta(days=3), force=True)
    db.execute(text("UPDATE connection SET scopes = :s"), {"s": VERIFY})
    db.commit()
    counts = collect(gw, api, fetch=site, clock=lambda: t0 + timedelta(days=4), force=True)
    assert counts["sitemap_unchanged"] == 1 and api.names().count("submit") == 1
    src = {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}["sitemap"]
    assert src["status"] in ("ok", "stale")


def test_sitemap_site_is_not_read_more_often_than_every_gap(web, db, gw):
    setup_client(web, db, gw)
    site = FakeSite()
    collect(gw, FakeWm(), fetch=site)
    n = len(site.calls)
    counts = collect(gw, FakeWm(), fetch=site)
    assert counts["sitemap_recent"] == 1 and len(site.calls) == n
    collect(gw, FakeWm(), fetch=site, force=True)
    assert len(site.calls) > n


def test_unknown_submit_outcome_is_pending_not_our_failure(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    collect(gw, FakeWm())
    db.execute(text("UPDATE wm_sync SET submit_status = 'unknown'"))
    db.commit()
    src = {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}["sitemap"]
    assert (src["status"], src["reason"]) == ("pending", "sitemap_send_unknown")


# ---- свежесть по дате последнего реального наблюдения (Issue #607) -------------------------------------------------


def midnight_ago(days):
    d = (now() - timedelta(days=days)).date()
    return wc._utc_midnight(d)


def health_of(web):
    return {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}


def test_live_histories_give_the_real_date_and_a_fresh_source(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    collect(gw, api)
    row = metric(db, cid, "indexing")
    assert row.period_to == midnight_ago(1) and row.period_from is None  # последний ненулевой день: вчера
    src = health_of(web)["indexing"]
    assert src["status"] == "ok" and src["reason"] is None
    assert src["period"] is None  # одного края нет: подпись периода не ставится


def test_frozen_histories_make_indexing_stale_even_after_a_fresh_collection(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.hist_ago = {"in_search": 40, "indexing": 45}  # Яндекс отвечает, но новых ненулевых дней нет с 40 дней
    counts = collect(gw, api)
    assert counts["indexing_ok"] == 1 and counts["error"] == 0
    row = metric(db, cid, "indexing")
    assert row.status == "ok" and row.fetched_at > now() - timedelta(minutes=5)  # сбор сегодняшний
    assert row.period_to == midnight_ago(40)  # поздняя из двух дат
    src = health_of(web)["indexing"]
    assert src["status"] == "stale" and src["reason"] == "history_stalled"
    assert midnight_ago(40).strftime("%d.%m.%Y") in src["note"] and "отличить" in src["note"]
    assert src["items"] and src["items"][0]["value"] == 0  # числа остаются, с датой; ноль это наши записи, не вывод


def test_one_live_history_is_enough_for_fresh(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.hist_ago = {"in_search": 60, "indexing": 2}
    collect(gw, api)
    assert metric(db, cid, "indexing").period_to == midnight_ago(2)
    assert health_of(web)["indexing"]["status"] == "ok"


def test_history_failure_keeps_numbers_and_previous_real_date(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.hist_ago = {"in_search": 40, "indexing": 40}
    collect(gw, api)
    assert metric(db, cid, "indexing").period_to == midnight_ago(40)
    api.fail["history_in_search"] = ApiError("bad_response")  # путь и форма не проверены: сбой не стирает числа
    api.fail["history_indexing"] = ApiError("unavailable")
    api.summary = {"searchable_pages": 55, "excluded_pages": 3}
    counts = collect(gw, api, force=True)
    assert counts["history_in_search_bad_response"] == 1 and counts["history_indexing_yandex_unavailable"] == 1
    assert counts["indexing_ok"] == 1 and counts["error"] == 0
    row = metric(db, cid, "indexing")
    assert row.data["pages_in_search"] == 55  # свежие числа записаны
    assert row.period_to == midnight_ago(40)  # прежняя дата реального наблюдения не стерта и не заменена сегодняшней
    assert health_of(web)["indexing"]["status"] == "stale"


def test_no_history_at_all_keeps_the_old_rule_by_collection_date(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.hist_ago = {"in_search": None, "indexing": None}  # пустые истории: даты нет, выдумывать ее нельзя
    counts = collect(gw, api)
    assert counts["history_in_search_no_real_days"] == 1 and counts["history_indexing_no_real_days"] == 1
    assert metric(db, cid, "indexing").period_to is None
    assert health_of(web)["indexing"]["status"] == "ok"  # как до #607: по дате сбора


def test_history_rate_limit_stops_the_client_like_other_calls(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.fail["history_in_search"] = ApiError("rate_limited", 90)
    counts = collect(gw, api)
    assert counts["stopped_rate_limited"] == 1
    assert "history" not in api.names() and metric(db, cid, "indexing").status == "error"  # дальше клиента не трогаем


def test_search_with_zero_days_is_unchanged_by_the_history_rule(web, db, gw):
    """Источник search без изменений (Issue #607, замечание приемки): честные нули пишутся, период до последнего дня."""
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.shows = api.clicks = api.pos = 0.0
    counts = collect(gw, api)
    assert counts["search_ok"] == 1
    row = metric(db, cid, "search")
    assert row.data["impressions"] == 0 and row.period_to.date() == (now() - timedelta(days=3)).date()
    assert health_of(web)["search"]["status"] == "ok"


def test_previous_real_date_is_kept_when_found_one_is_older_or_site_changed(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.hist_ago = {"in_search": 5, "indexing": 5}
    collect(gw, api)
    assert metric(db, cid, "indexing").period_to == midnight_ago(5)
    api.hist_ago = {"in_search": 9, "indexing": 9}  # история «откатилась»: прежняя, более поздняя дата остается
    collect(gw, api, force=True)
    assert metric(db, cid, "indexing").period_to == midnight_ago(5)
    # другой сайт Вебмастера: чужая дата не переносится, истории не получены -> даты нет
    db.execute(text("UPDATE site SET webmaster_host_id = :h WHERE client_id = :c"),
               {"h": "http:example.ru:80", "c": cid})
    db.commit()
    api2 = FakeWm()
    api2.fail["history_in_search"] = ApiError("unavailable")
    api2.fail["history_indexing"] = ApiError("unavailable")
    collect(gw, api2, force=True)
    row = metric(db, cid, "indexing")
    assert row.subject == "http:example.ru:80" and row.period_to is None  # дата прежнего сайта не перенесена


def test_future_history_days_are_ignored(web, db, gw):
    cid, _ = setup_client(web, db, gw)

    class Api(FakeWm):
        def webmaster_history(self, token, host_id, kind, date_from, date_to):
            self._hit("history_" + kind, token, host_id)
            future = (date_to + timedelta(days=3)).isoformat()  # «завтра» по Москве и дальше: за окном
            return [(future, 7, ""), (date_to.isoformat(), 0, ""), ((date_to - timedelta(days=2)).isoformat(), 4, "")]

    counts = collect(gw, Api())
    assert counts["indexing_ok"] == 1 and counts["error"] == 0  # день из будущего не превращается в сбой источника
    assert metric(db, cid, "indexing").period_to == midnight_ago(2)


def test_baseline_capture_skips_a_frozen_webmaster_source(web, db, gw):
    from echo_api import site_baseline as sb
    from echo_api.models import AppUser

    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.hist_ago = {"in_search": 40, "indexing": 40}
    collect(gw, api)
    user = db.scalars(select(AppUser)).first()
    sb.create(db, cid, user, control_reason="single_page_site")
    got = sb.capture_projection(db, cid, user)
    assert got["indexing"] == "stale"  # застывшая история не становится срезом «до»
    api.hist_ago = {"in_search": 1, "indexing": 1}
    collect(gw, api, force=True)
    assert sb.capture_projection(db, cid, user)["indexing"] == "added"


def test_history_stalled_applies_only_to_webmaster_sources_without_period(web, db, gw):

    from echo_api import site_health as sh

    old = now() - timedelta(days=20)
    fresh = SimpleNamespace(fetched_at=now(), period_to=old)  # сбор свежий, дата данных давняя
    # diagnostics по правилу тоже без периода, но period_to у него не пишется никогда (проверка ниже в сборщике)
    assert {k for k, spec in sh.SOURCES.items() if sh.history_stalled(spec, fresh)} == {"indexing", "diagnostics"}
    # давний сбор: обычный stale без причины
    long_ago = SimpleNamespace(fetched_at=now() - timedelta(days=20), period_to=old)
    assert not any(sh.history_stalled(spec, long_ago) for spec in sh.SOURCES.values())
    assert all(sh.data_old(spec, long_ago) for spec in sh.SOURCES.values())
    # даты данных нет: свежесть по дате сбора
    assert not any(sh.history_stalled(spec, SimpleNamespace(fetched_at=now(), period_to=None))
                   for spec in sh.SOURCES.values())


def test_diagnostics_never_gets_a_real_date(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    collect(gw, FakeWm())
    assert metric(db, cid, "diagnostics").period_to is None and metric(db, cid, "search").period_to is not None


def test_search_with_old_period_stays_stale_without_the_new_reason_and_is_taken_into_baseline(web, db, gw):
    """Источник search ведет себя как раньше (приемка Issue #607): причины history_stalled нет, срез его берет."""
    from echo_api import site_baseline as sb
    from echo_api.models import AppUser

    cid, _ = setup_client(web, db, gw)
    collect(gw, FakeWm())
    db.execute(text("UPDATE site_metric SET period_to = now() - interval '10 days', "
                    "period_from = now() - interval '38 days' WHERE client_id = :c AND source = 'search'"), {"c": cid})
    db.commit()
    src = health_of(web)["search"]
    assert src["status"] == "stale" and src["reason"] is None
    sb.create(db, cid, db.scalars(select(AppUser)).first(), control_reason="single_page_site")
    assert sb.capture_projection(db, cid, db.scalars(select(AppUser)).first())["search"] == "added"


def test_stalled_note_is_joined_with_the_14_day_signal(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    make_published(db, db.get(Client, cid), "Статья", now() - timedelta(days=30), SITE + "/a")
    api = FakeWm()
    api.listing = {"urls": [], "total": 0, "complete": True}  # статьи в поиске нет: сигнал «не в поиске 14 дней»
    api.hist_ago = {"in_search": 40, "indexing": 40}
    collect(gw, api)
    note = health_of(web)["indexing"]["note"]
    assert "дольше %d дней" % 14 in note and midnight_ago(40).strftime("%d.%m.%Y") in note


def test_history_days_before_the_window_are_ignored_and_all_zero_history_has_no_date(web, db, gw):
    """Известное ограничение (docs/CABINET.md): застой дольше окна в 90 дней не отличить от истории, которой нет."""
    cid, _ = setup_client(web, db, gw)

    class Api(FakeWm):
        def webmaster_history(self, token, host_id, kind, date_from, date_to):
            self._hit("history_" + kind, token, host_id)
            return [((date_from - timedelta(days=5)).isoformat(), 9, ""), (date_to.isoformat(), 0, "")]

    counts = collect(gw, Api())
    assert counts["history_in_search_no_real_days"] == 1 and counts["history_indexing_no_real_days"] == 1
    assert metric(db, cid, "indexing").period_to is None
    assert health_of(web)["indexing"]["status"] == "ok"  # по дате сбора, как раньше: даты у нас нет, выдумывать нельзя


def test_previous_real_date_survives_error_row_and_failed_histories(web, db, gw):
    """Цепочка: застывшая история, сбой сводки (строка error), затем сбой обеих историй: дата и «устарело» остаются."""
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.hist_ago = {"in_search": 40, "indexing": 40}
    collect(gw, api)
    api.fail["summary"] = ApiError("unavailable")
    collect(gw, api, force=True)
    assert metric(db, cid, "indexing").status == "error" and metric(db, cid, "indexing").period_to == midnight_ago(40)
    api.fail.pop("summary")
    api.fail["history_in_search"] = ApiError("unavailable")
    api.fail["history_indexing"] = ApiError("unavailable")
    collect(gw, api, force=True)
    row = metric(db, cid, "indexing")
    assert row.status == "ok" and row.period_to == midnight_ago(40)  # дата не потеряна, свежим источник не стал
    assert health_of(web)["indexing"]["status"] == "stale"


def test_history_token_rejected_stops_the_client(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.fail["history_indexing"] = ApiError("token_rejected")
    counts = collect(gw, api)
    assert counts["stopped_token_rejected"] == 1
    assert "history" not in api.names() and "diagnostics" not in api.names()


# ---- проба методов после отказа 403 и чтение после переподключения (решение 805, раздел (6)) ----------------------


KEY = re.compile(r"[a-z_]{1,40}")


def test_probe_runs_after_forbidden_and_reports_status_and_yandex_code_per_method(web, db, gw):
    """У Лиды список сайтов читается, данные сайта получают 403: проба показывает это по каждому методу, без значений,
    адресов и токена, и не вызывает ничего, кроме GET (тем более .../verification, решение 44)."""
    cid, token = setup_client(web, db, gw)
    api = FakeWm()
    api.fail["summary"] = ApiError("forbidden", detail="access_forbidden")
    body = {"error_code": "ACCESS_FORBIDDEN", "error_message": "secret text https://example.ru", "Weird-Key": 1}
    for label in ("host", "summary", "owners", "indexing", "insearch", "popular", "qhistory", "diag", "sitemaps"):
        api.probe_answer[label] = (403, dict(body))
    counts = collect(gw, api)
    assert counts["probe_clients"] == 1
    assert counts["p_user_http"] == 200 and counts["p_hosts_http"] == 200
    assert counts["p_extlinks_http"] == 200 and counts["p_extsample_http"] == 200
    assert counts["p_summary_http"] == 403 and counts["p_summary_access_forbidden"] == 1
    assert counts["p_summary_f_error_code"] == 1 and counts["p_summary_f_error_message"] == 1
    assert not [k for k in counts if "weird" in k.lower()]  # имя поля вне белого списка не выводится
    assert all(KEY.fullmatch(k) for k in counts), list(counts)
    line = ", ".join("%s=%d" % kv for kv in sorted(counts.items()))
    assert "example" not in line and token not in line and "secret" not in line
    assert re.fullmatch(r"[a-z_]{1,40}=[0-9]{1,9}(, [a-z_]{1,40}=[0-9]{1,9}){0,199}", line)  # шаблон echo-ctl
    assert {m for m, _ in api.probe_calls} == {"GET"} and len(api.probe_calls) == len(wp.METHODS)
    assert not [u for _, u in api.probe_calls if "verification" in u]
    # даты только у историй и запросов, период кончается за три дня до сегодня
    dated = [u for _, u in api.probe_calls if "date_from=" in u]
    assert len(dated) == sum(1 for m in wp.METHODS if m[3])
    # строки источников проба не трогает: отказ записан сбором
    assert metric(db, cid, "indexing").error == "forbidden"


def test_no_probe_without_forbidden(web, db, gw):
    setup_client(web, db, gw)
    api = FakeWm()
    api.fail["summary"] = ApiError("unavailable")
    counts = collect(gw, api)
    assert not api.probe_calls and not [k for k in counts if k.startswith("p_") or k.startswith("probe")]


def test_probe_after_rights_refusal_and_outage_statuses(web, db, gw):
    """Отказ при чтении прав тоже запускает пробу; 5xx пишется статусом, отсутствие ответа нулем."""
    setup_client(web, db, gw, wm_state=None)
    api = FakeWm()
    api.fail["host_verified"] = ApiError("forbidden", detail="access_forbidden")
    api.probe_answer["summary"] = ApiError("unavailable", detail="http_503")
    api.probe_answer["diag"] = ApiError("unavailable")
    api.probe_answer["owners"] = ApiError("unavailable", detail="http_bad_request")  # чужая подробность не статус
    counts = collect(gw, api)
    assert counts["probe_clients"] == 1 and counts["p_summary_http"] == 503
    assert counts["p_diag_http"] == 0 and counts["p_owners_http"] == 0


def test_probe_stops_client_on_429_and_rejected_token(web, db, gw):
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.fail["summary"] = ApiError("forbidden")
    api.probe_answer["summary"] = ApiError("rate_limited", 120)
    counts = collect(gw, api)
    assert counts["stopped_rate_limited"] == 1 and counts["p_summary_http"] == 429
    assert state(db, cid).retry_after_at is not None
    n = len(api.probe_calls)
    assert api.probe_calls[-1][1].endswith("/summary/") and n == 3  # hosts, host, summary: дальше не идем
    api = FakeWm()
    api.fail["summary"] = ApiError("forbidden")
    api.probe_answer["host"] = (403, {"error_code": "INVALID_OAUTH_TOKEN"})
    db.execute(text("UPDATE wm_sync SET retry_after_at = NULL"))
    db.commit()
    counts = collect(gw, api, force=True)
    assert counts["stopped_token_rejected"] == 1 and counts["p_host_invalid_oauth_token"] == 1
    assert len(api.probe_calls) == 2


def test_probe_user_call_refused(web, db, gw):
    setup_client(web, db, gw)
    api = FakeWm()
    api.fail["summary"] = ApiError("forbidden")
    api.fail["user"] = ApiError("forbidden", detail="u_access_forbidden")
    counts = collect(gw, api)
    assert counts["p_user_http"] == 403 and not api.probe_calls and counts["error"] == 0


def test_probe_time_out_is_not_a_failed_run(web, db, gw, monkeypatch):
    setup_client(web, db, gw)
    api = FakeWm()
    api.fail["summary"] = ApiError("forbidden")
    calls = {"n": 0}

    def check():
        calls["n"] += 1
        if calls["n"] > 2:
            raise wc.ClientTimeout()

    real = wp.probe
    monkeypatch.setattr(wp, "probe", lambda *a, **kw: real(*a, **{**kw, "check": check}))
    counts = collect(gw, api)
    assert counts["probe_timeout"] == 1 and counts["p_hosts_http"] == 200 and "p_summary_http" not in counts
    assert not wc.failed(counts)


def test_new_tokens_after_failure_lift_the_pause(web, db, gw):
    """После отказа клиент заново подключил Яндекс: следующий прогон читает сразу, а не через 6 часов. Новые токены
    после удачного чтения паузу не снимают (квоты Яндекса), как и сбой без новых токенов."""
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.fail["summary"] = ApiError("forbidden")
    collect(gw, api)
    api = FakeWm()
    counts = collect(gw, api)
    assert counts["recent"] == 3 and not api.calls  # сбой, токены прежние: пауза держится
    conn = db.scalar(select(Connection).where(Connection.client_id == cid))
    conn_svc.save_tokens(db, cid, conn.created_by, conn.provider_uid, y.Tokens("NEW", "R2", 9999999999, None))
    db.commit()
    api = FakeWm()
    counts = collect(gw, api)
    # отказ был только у indexing (summary); search и diagnostics в первом прогоне прочитались: у них пауза остается
    assert counts["renewed"] == 1 and counts["indexing_ok"] == 1 and counts["recent"] == 2
    assert metric(db, cid, "indexing").status == "ok"


def test_our_own_failure_does_not_hold_the_pause(web, db, gw):
    """База пропала на одном источнике: повтор в том же запуске дочитывает его, а не ждет 6 часов (Issue #1777)."""
    cid, _ = setup_client(web, db, gw)
    api = FakeWm()
    api.fail["summary"] = RuntimeError("обрыв")
    assert collect(gw, api)["error"] == 1 and metric(db, cid, "indexing").error == "error"
    counts = collect(gw, FakeWm())
    assert counts["indexing_ok"] == 1 and counts["recent"] == 2 and not counts["renewed"]


def test_probe_keys_are_capped_and_status_kept():
    """Приемка PR 805, Ж9: строка итога пропускает до 200 счетчиков; ключей пробы не больше MAX_KEYS, поля тела ошибки
    отбрасываются первыми, статус каждого метода остается."""
    fields = tuple("field_%s" % c for c in "abcdefghij")[:wp.MAX_FIELDS]
    results = [(label, "403", "ACCESS_FORBIDDEN", fields) for label, *_ in wp.METHODS]
    got = wp.counters(results)
    assert len(results) * (2 + len(fields)) > wp.MAX_KEYS  # без предела ключей было бы больше
    assert len(got) <= wp.MAX_KEYS + 2 * len(results)
    assert all(got["p_%s_http" % r[0]] == 403 and got["p_%s_access_forbidden" % r[0]] == 1 for r in results)
    assert len([k for k in got if "_f_" in k]) < len(results) * len(fields)


def test_probe_user_call_with_rejected_token_is_401(web, db, gw):
    setup_client(web, db, gw)
    api = FakeWm()
    api.fail["summary"] = ApiError("forbidden")
    api.fail["user"] = ApiError("token_rejected")
    counts = collect(gw, api)
    assert counts["p_user_http"] == 401 and counts["stopped_token_rejected"] == 1


def test_probe_keys_of_several_clients_are_capped_together():
    """#818: предел действует и на объединение клиентов, статус каждого метода остается."""
    run = wc.ClientRun.__new__(wc.ClientRun)
    run.counts = Counter()
    for client in "abc":
        fields = tuple("field_%s_%s" % (client, n) for n in "abcd")[:wp.MAX_FIELDS]
        run._probed([(label, "403", "CODE_" + client.upper(), fields) for label, *_ in wp.METHODS])
    keys = [k for k in run.counts if k.startswith("p_")]
    assert len(keys) <= wp.MAX_KEYS + len(wp.METHODS)
    assert all(run.counts["p_%s_http" % label] == 403 for label, *_ in wp.METHODS)
    assert run.counts["probe_clients"] == 3
    kept = next(k for k in keys if "_f_" in k)
    run.counts[kept] = 0  # ключ, уже попавший в итог, значение получает и за пределом
    label, field = kept[2:].split("_f_")
    run._probed([(label, "403", None, (field,))])
    assert run.counts[kept] == 1


@pytest.mark.parametrize("robots, expected", [
    (None, False),  # robots.txt нет (404)
    ("User-agent: *\nDisallow:\n", False),
    ("Sitemap: %s\n" % SM_URL, True),
    ("Sitemap: /sitemap.xml\n", True),
    (500, None),  # не прочитали: «нет» мы не знаем
])
def test_read_notes_whether_robots_has_the_sitemap(robots, expected):
    pages = {SM_URL: resp(SM_URL, body=urlset("/a"))}
    address = SITE + "/robots.txt"
    if robots is not None:
        pages[address] = resp(address, robots) if isinstance(robots, int) else resp(
            address, body=robots.encode(), headers=[("content-type", "text/plain")])
    assert sm.read(SITE, FakeSite(pages)).in_robots is expected


def test_submit_journal_keeps_unread_lists_apart_from_no_sitemap(web, db, gw):
    """Список не прочитался: в журнале listed=null, клиента о robots.txt не просим (Issue #2191)."""
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    api = FakeWm()
    api.fail["listed_user-added-sitemaps"] = ApiError("unavailable")
    collect(gw, api)
    assert journal(db, cid, "webmaster.sitemap_submit")[0].detail["listed"] is None


def test_truncated_robots_without_the_line_is_unknown():
    address = SITE + "/robots.txt"
    pages = {SM_URL: resp(SM_URL, body=urlset("/a")),
             address: resp(address, body=b"User-agent: *\n", headers=[("content-type", "text/plain")], truncated=True)}
    assert sm.read(SITE, FakeSite(pages)).in_robots is None


def test_known_after_a_refusal_is_journaled_once(web, db, gw):
    cid, _ = setup_client(web, db, gw, scope=VERIFY)
    api, t0 = FakeWm(), now() - timedelta(days=3)
    api.fail["submit"] = ApiError("unavailable")
    collect(gw, api, clock=lambda: t0)
    api.listed["sitemaps"] = [SM_URL]
    for days in (1, 2):
        collect(gw, api, clock=lambda d=days: t0 + timedelta(days=d), force=True)
    assert len(journal(db, cid, "webmaster.sitemap_known")) == 1
