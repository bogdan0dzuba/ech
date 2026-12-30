"""Сборщик скорости PageSpeed Insights (Issue #38): разбор ответа, пороги важности аудитов Lighthouse, ошибки, пауза,
изоляция клиентов, блокировка. Сеть не используется: ответ PSI подменен имитацией."""
import functools
import http.client
import http.server
import json
import re
import socket
import threading
import time
from collections import Counter
from datetime import timedelta

import pytest
from sqlalchemy import select, text

from echo_api import pagespeed_collect as pc
from echo_api import site_health as sh
from echo_api import token_health
from echo_api.collect_budget import Budget
from echo_api.database import session_factory
from echo_api.models import Client, Site, SiteIndex, SiteIndexPage, SiteMetric, SiteSpeedRun, now

SECRET = "AIza-TEST-SECRET-KEY"


def audit(mode="binary", score=0.0, ms=None, size=None, title="Аудит", numeric=None):
    details = {}
    if ms is not None:
        details["overallSavingsMs"] = ms
    if size is not None:
        details["overallSavingsBytes"] = size
    out = {"scoreDisplayMode": mode, "score": score, "title": title, "details": details}
    if numeric is not None:
        out["numericValue"] = numeric
    return out


def body(perf=0.62, lcp=3100.4, cls=0.123456, tbt=250.0, inp=None, audits=None, experience=None):
    all_audits = {"largest-contentful-paint": {"scoreDisplayMode": "numeric", "score": 0.4, "numericValue": lcp},
                  "cumulative-layout-shift": {"scoreDisplayMode": "numeric", "score": 0.9, "numericValue": cls},
                  "total-blocking-time": {"scoreDisplayMode": "numeric", "score": 0.7, "numericValue": tbt}}
    if inp is not None:
        all_audits["interaction-to-next-paint"] = {"scoreDisplayMode": "numeric", "numericValue": inp}
    all_audits.update(audits or {})
    out = {"lighthouseResult": {"categories": {"performance": {"score": perf}}, "audits": all_audits}}
    if experience is not None:
        out["loadingExperience"] = experience
    return out


class FakeApi:
    """Ответ или ошибка по (адрес, стратегия) из словаря, иначе ответ по умолчанию; журнал вызовов."""

    def __init__(self, default=None, by=None):
        self.default = default if default is not None else body()
        self.by = by or {}
        self.calls = []

    def run(self, url, strategy):
        self.calls.append((url, strategy))
        got = self.by.get((url, strategy), self.default)
        if isinstance(got, Exception):
            raise got
        return got


def make_client(db, slug="shop", url="https://shop.ru"):
    client = Client(name=slug, slug=slug)
    db.add(client)
    db.flush()
    db.add(Site(client_id=client.id, url=url, engine="wordpress"))
    db.commit()
    return client.id


def collect(cid, api, **kw):
    return pc.collect_one(session_factory(), cid, api, **kw)


def runs(db, cid):
    db.rollback()
    return list(db.scalars(select(SiteSpeedRun).where(SiteSpeedRun.client_id == cid).order_by(
        SiteSpeedRun.url, SiteSpeedRun.strategy)))


def metric(db, cid):
    db.rollback()
    return db.get(SiteMetric, (cid, "speed"), populate_existing=True)


# ---------------- пороги важности

@pytest.mark.parametrize("ms,size,pct,expected", [
    (299, 0, 95, "warning"), (300, 0, 95, "critical"),
    (99, 0, 95, "info"), (100, 0, 95, "warning"),
    (0, 149_999, 95, "warning"), (0, 150_000, 95, "critical"),
    (0, 49_999, 95, "info"), (0, 50_000, 95, "warning"),
    (0, 0, 49, "critical"), (0, 0, 50, "warning"),
    (0, 0, 89, "warning"), (0, 0, 90, "info"),
])
def test_severity_thresholds(ms, size, pct, expected):
    assert pc.severity(pct, ms, size) == expected


def test_severity_without_savings_uses_score_only():
    assert pc.severity(49, None, None) == "critical"
    assert pc.severity(60, None, None) == "warning"


@pytest.mark.parametrize("score,pct", [(0.49, 49), (0.5, 50), (0.89, 89), (0.9, 90), (0.895, 90), (0.894, 89), (0, 0),
                                       (1, 100)])
def test_percent_rounding(score, pct):
    assert pc.percent(score) == pct


@pytest.mark.parametrize("bad", [None, "0.5", True, float("nan"), float("inf")])
def test_percent_rejects_non_numbers(bad):
    assert pc.percent(bad) is None


def test_audits_selection_boundaries_and_modes():
    got = pc.lighthouse_audits({
        "a-49": audit(score=0.49),                                   # < 50: critical
        "a-50": audit(score=0.50),                                   # warning
        "a-89": audit(score=0.89),                                   # warning
        "a-90": audit(score=0.90),                                   # не провал
        "a-ms-299": audit(score=0.8, ms=299),                        # warning (оценка < 90)
        "a-ms-300": audit(mode="metricSavings", score=0.8, ms=300),  # critical
        "a-b-149999": audit(score=0.85, size=149_999),
        "a-b-150000": audit(score=0.85, size=150_000),               # critical
        "n-numeric": audit(mode="numeric", score=0.1),
        "n-na": audit(mode="notApplicable", score=0.1),
        "n-info": audit(mode="informative", score=0.1),
        "n-manual": audit(mode="manual", score=0.1),
        "n-error": audit(mode="error", score=0.1),
        "n-noscore": audit(score=None),
    })
    by = {a["id"]: a["severity"] for a in got}
    assert by == {"a-49": "critical", "a-50": "warning", "a-89": "warning", "a-ms-299": "warning",
                  "a-ms-300": "critical", "a-b-149999": "warning", "a-b-150000": "critical"}
    assert [a["severity"] for a in got] == sorted((a["severity"] for a in got), key=pc.SEVERITY_ORDER.get)


def test_numeric_value_is_not_savings():
    # у dom-size numericValue это число элементов, у bootup-time общее время: потерей не считается
    got = pc.lighthouse_audits({"dom-size": audit(mode="metricSavings", score=0.7, numeric=1500)})
    assert got[0]["savings_ms"] is None and got[0]["severity"] == "warning"


def test_diagnostic_audits_skipped():
    audits = {k: audit(mode="metricSavings", score=0.1) for k in pc.DIAGNOSTIC_AUDITS}
    assert pc.lighthouse_audits(audits) == []


def test_only_performance_audit_refs():
    audits = {"unused-css-rules": audit(score=0.3), "is-on-https": audit(score=0.0)}
    got = pc.lighthouse_audits(audits, [{"id": "unused-css-rules"}, {"id": "unused-css-rules"}, {"id": "missing"},
                                        "bad", {"id": 5}])
    assert [a["id"] for a in got] == ["unused-css-rules"]
    assert [a["id"] for a in pc.lighthouse_audits(audits)] == ["is-on-https", "unused-css-rules"]


def test_audits_title_cleaned_and_limited():
    many = {"a-%d" % i: audit(score=0.1, title="X" * 500) for i in range(60)}
    got = pc.lighthouse_audits(many)
    assert len(got) == pc.MAX_AUDITS and len(got[0]["title"]) == 200
    assert pc.lighthouse_audits({"Bad Id!": audit(score=0.1)}) == []


# ---------------- разбор

def test_parse_numbers_and_field_data():
    exp = {"metrics": {"LARGEST_CONTENTFUL_PAINT_MS": {"percentile": 2400, "category": "FAST"},
                       "CUMULATIVE_LAYOUT_SHIFT_SCORE": {"percentile": 5},
                       "INTERACTION_TO_NEXT_PAINT": {"percentile": 180}}, "overall_category": "FAST"}
    got = pc.parse(body(perf=0.62, lcp=3100.4, cls=0.123456, tbt=250.4, inp=190, experience=exp))
    assert (got["score"], got["lcp_ms"], got["cls"], got["tbt_ms"], got["inp_ms"]) == (62, 3100, 0.123, 250, 190)
    assert got["field"] == {"lcp_ms": 2400, "cls": 0.05, "inp_ms": 180, "category": "FAST"}


@pytest.mark.parametrize("experience", [None, {}, {"id": "https://x.ru/", "initial_url": "https://x.ru/"},
                                        {"metrics": {}}, {"metrics": "bad"}])
def test_empty_field_data_is_no_data(experience):
    assert pc.parse(body(experience=experience))["field"] is None


def test_missing_numbers_stay_none_not_zero():
    got = pc.parse({"lighthouseResult": {"categories": {"performance": {"score": 0.5}}, "audits": {}}})
    assert (got["lcp_ms"], got["cls"], got["tbt_ms"], got["inp_ms"], got["field"]) == (None,) * 5


@pytest.mark.parametrize("result", [
    {"categories": {}, "audits": {}},
    {"categories": {"performance": {"score": None}}, "audits": {}},
    {"runtimeError": {"code": "NO_FCP"}, "categories": {"performance": {"score": 0.5}}, "audits": {}},
])
def test_response_without_score_or_with_runtime_error_is_bad_response(result):
    with pytest.raises(pc.PsiError) as e:
        pc.parse({"lighthouseResult": result})
    assert e.value.code == "bad_response"


@pytest.mark.parametrize("bad", [{}, {"lighthouseResult": {}}, {"lighthouseResult": {"audits": []}}, [], None])
def test_parse_rejects_response_without_lighthouse(bad):
    with pytest.raises(pc.PsiError) as e:
        pc.parse(bad)
    assert e.value.code == "bad_response"


@pytest.mark.parametrize("status,raw,code", [
    (429, b"", "rate_limited"), (403, b"", "forbidden"), (500, b"", "unavailable"), (503, b"", "unavailable"),
    (404, b"", "bad_response"),
    (400, json.dumps({"error": {"status": "INVALID_ARGUMENT", "details": [{"reason": "API_KEY_INVALID"}]}}).encode(),
     "forbidden"),
    (400, json.dumps({"error": {"errors": [{"reason": "FAILED_DOCUMENT_REQUEST"}]}}).encode(), "bad_response"),
])
def test_http_status_to_closed_code(status, raw, code):
    assert pc.error_code(status, raw) == code
    assert code in sh.ERROR_CODES


class FakeConn:
    """Подмена соединения: ответ с кодом и телом или исключение; ключ видно только в заголовках запроса."""
    sock = None

    def __init__(self, status=200, raw=b"{}", exc=None):
        self.status, self.raw, self.exc, self.headers, self.path = status, raw, exc, None, None

    def __call__(self, host, port, timeout=None):
        return self

    def request(self, method, path, headers=None):
        if self.exc:
            raise self.exc
        self.path, self.headers = path, headers

    def getresponse(self):
        return self

    def read1(self, n):
        part, self.raw = self.raw[:n], self.raw[n:]
        return part

    def isclosed(self):
        return False

    def close(self):
        pass


def test_api_key_goes_to_header_not_to_url():
    conn = FakeConn(raw=json.dumps(body()).encode())
    assert pc.PsiApi(SECRET, connection=conn).run("https://shop.ru/", "mobile")["lighthouseResult"]
    assert conn.headers["X-Goog-Api-Key"] == SECRET and SECRET not in conn.path
    assert "strategy=mobile" in conn.path


@pytest.mark.parametrize("conn,code", [
    (FakeConn(exc=TimeoutError()), "timeout"), (FakeConn(exc=ConnectionResetError()), "unavailable"),
    (FakeConn(status=429), "rate_limited"), (FakeConn(status=502), "unavailable"),
    (FakeConn(raw=b"<html>"), "bad_response"),
    (FakeConn(raw=b"[]"), "bad_response"),
])
def test_api_errors_are_codes_without_key(conn, code):
    with pytest.raises(pc.PsiError) as e:
        pc.PsiApi(SECRET, connection=conn).run("https://shop.ru/", "mobile")
    assert e.value.code == code and SECRET not in repr(e.value)


@pytest.mark.parametrize("conn,detail", [
    (FakeConn(raw=b"<html>"), "not_json"), (FakeConn(raw=b"[]"), "no_result"),
    (FakeConn(status=404, raw=b"no"), "http"), (FakeConn(status=429, raw=b"NO_FCP"), None),
    (FakeConn(status=400, raw=b'{"error": {"message": "Lighthouse returned error: ERRORED_DOCUMENT_REQUEST. x"}}'),
     "lh_errored_document_request"),
    (FakeConn(status=500, raw=b'{"error": {"message": "Lighthouse returned error: FAILED_DOCUMENT_REQUEST. x"}}'),
     "lh_failed_document_request"),
    (FakeConn(status=500, raw=b'{"error": {"message": "Lighthouse returned error: NO_FCP. x"}}'), None),
    (FakeConn(status=400, raw=b'{"error": {"message": "Secret.Example SOME_NEW_CODE"}}'), "http"),
])
def test_refusal_reason_is_a_closed_detail(conn, detail):
    with pytest.raises(pc.PsiError) as e:
        pc.PsiApi(SECRET, connection=conn).run("https://shop.ru/", "mobile")
    assert e.value.detail == detail


def test_too_big_body_is_refused(monkeypatch):
    monkeypatch.setattr(pc, "MAX_BODY", 100_000)
    with pytest.raises(pc.PsiError) as e:
        pc.PsiApi(SECRET, connection=FakeConn(raw=b" " * 100_001)).run("https://shop.ru/", "mobile")
    assert (e.value.code, e.value.detail) == ("bad_response", "too_big")
    assert pc.PsiApi(SECRET, connection=FakeConn(raw=b"{}" + b" " * 99_998)).run("https://shop.ru/", "mobile") == {}


@pytest.mark.parametrize("error,detail", [({"code": "NO_FCP", "message": "x"}, "lh_no_fcp"),
                                          ({"code": "Client.example"}, "lh_other"), ("text", "lh_other")])
def test_lighthouse_failure_is_counted_by_closed_code(db, error, detail):
    answer = body()
    answer["lighthouseResult"]["runtimeError"] = error
    counts = collect(make_client(db), FakeApi(by={("https://shop.ru/", s): answer for s in ("mobile", "desktop")}))
    assert counts["error_bad_response"] == 2 and counts["why_" + detail] == 2
    assert all(re.fullmatch(r"[a-z_]{1,40}", k) for k in counts)  # иной ключ уронил бы итог в ops/echo-ctl


def test_detail_keys_fit_the_server_log():
    assert all(re.fullmatch(r"[a-z_]{1,40}", "why_lh_" + c.lower()) for c in pc.LH_CODES)


def serve(answer):
    """Местный сервер на один запрос: answer(соединение) пишет ответ сам. Возвращает класс соединения для PsiApi."""
    srv = socket.create_server(("127.0.0.1", 0))

    def work():
        with srv, srv.accept()[0] as peer:
            peer.recv(65536)
            try:
                answer(peer)
            except OSError:
                pass  # клиент ушел по сроку

    threading.Thread(target=work, daemon=True).start()
    return lambda host, port, timeout: http.client.HTTPConnection("127.0.0.1", srv.getsockname()[1], timeout=timeout)


@pytest.mark.parametrize("head", [b"Content-Length: 1000\r\n", b"Connection: close\r\n"])
def test_slow_body_does_not_outlive_the_call_limit(monkeypatch, head):
    """Тело по байту: каждая операция укладывается в предел сокета, весь вызов нет (Issue #38, С1)."""
    monkeypatch.setattr(pc, "CALL_TIMEOUT", 0.6)

    def drip(peer):
        peer.sendall(b"HTTP/1.1 200 OK\r\n" + head + b"\r\n")
        for _ in range(40):
            peer.sendall(b" ")
            time.sleep(0.1)

    began = time.monotonic()
    with pytest.raises(pc.PsiError) as e:
        pc.PsiApi(SECRET, connection=serve(drip)).run("https://shop.ru/", "mobile")
    assert e.value.code == "timeout" and time.monotonic() - began < 2


def test_silent_server_is_a_timeout_and_cut_body_is_unavailable(monkeypatch):
    monkeypatch.setattr(pc, "CALL_TIMEOUT", 0.4)
    with pytest.raises(pc.PsiError) as e:
        pc.PsiApi(SECRET, connection=serve(lambda peer: time.sleep(2))).run("https://shop.ru/", "mobile")
    assert e.value.code == "timeout"
    with pytest.raises(pc.PsiError) as e:
        pc.PsiApi(SECRET, connection=serve(lambda peer: peer.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Length: 50\r\n\r\n{}"))).run("https://shop.ru/", "mobile")
    assert e.value.code == "unavailable"


# ---------------- ключ

def test_run_without_key_is_no_data_with_reason(db, monkeypatch):
    monkeypatch.delenv(pc.KEY_ENV, raising=False)
    cid = make_client(db)
    counts = pc.run(session_factory())
    assert counts["no_key"] == 1 and counts["clients"] == 0
    assert runs(db, cid) == [] and metric(db, cid) is None  # ни строки, ни нуля
    assert not pc.failed(counts)


@pytest.mark.parametrize("value", ["", "   ", "two words", "a\nb"])
def test_bad_key_value_counts_as_no_key(monkeypatch, value):
    monkeypatch.setenv(pc.KEY_ENV, value)
    assert pc.api_key() is None


def test_key_never_in_journal_or_counts(db, monkeypatch, caplog):
    monkeypatch.setenv(pc.KEY_ENV, SECRET)
    make_client(db)
    fake = FakeApi(by={("https://shop.ru/", "mobile"): pc.PsiError("unavailable")})
    monkeypatch.setattr(pc, "PsiApi", lambda key: fake)
    with caplog.at_level("DEBUG"):
        counts = pc.run(session_factory())
    assert SECRET not in caplog.text and SECRET not in repr(dict(counts))


# ---------------- сбор

def test_collects_home_both_strategies_and_writes_site_metric(db):
    cid = make_client(db)
    api = FakeApi(by={("https://shop.ru/", "desktop"): body(perf=0.95, lcp=1200, cls=0.01)})
    counts = collect(cid, api)
    assert counts["measured"] == 2 and counts["speed_ok"] == 1
    assert api.calls == [("https://shop.ru/", "mobile"), ("https://shop.ru/", "desktop")]
    rows = runs(db, cid)
    assert {(r.strategy, r.score, r.status) for r in rows} == {("mobile", 62, "ok"), ("desktop", 95, "ok")}
    row = metric(db, cid)
    assert row.status == "ok" and row.data == {"perf_mobile": 62, "perf_desktop": 95, "lcp_ms": 3100, "cls": 0.123}
    assert row.subject == "https://shop.ru"


def test_audits_and_field_stored_per_measurement(db):
    cid = make_client(db)
    exp = {"metrics": {"LARGEST_CONTENTFUL_PAINT_MS": {"percentile": 2600}}, "overall_category": "AVERAGE"}
    api = FakeApi(default=body(audits={"unused-css-rules": audit(mode="metricSavings", score=0.3, ms=350,
                                                                 size=20_000, title="Уберите css")}, experience=exp))
    collect(cid, api)
    r = next(x for x in runs(db, cid) if x.strategy == "mobile")
    assert r.audits[0]["id"] == "unused-css-rules" and r.audits[0]["severity"] == "critical"
    assert r.field["lcp_ms"] == 2600 and r.fetched_at is not None and r.day is not None


def test_pages_one_per_template_from_site_index(db):
    cid = make_client(db)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    urls = ["https://shop.ru/", "https://shop.ru/about", "https://shop.ru/contacts", "https://shop.ru/blog/a",
            "https://shop.ru/blog/b", "https://shop.ru/catalog/x", "https://shop.ru/news/n", "https://shop.ru/a/b/c",
            "https://shop.ru/p/1", "https://other.ru/x/y", "https://shop.ru/blog/c?page=2", "https://shop.ru/gone"]
    db.add(SiteIndex(client_id=cid, site_id=site.id, site_url="https://shop.ru", targets=urls,
                     sitemap_state="complete"))
    db.flush()
    db.add(SiteIndexPage(client_id=cid, url="https://shop.ru/gone", site_id=site.id, kind="gone", status=404))
    db.add(SiteIndexPage(client_id=cid, url="https://shop.ru/about", site_id=site.id, kind="page", status=200,
                         noindex=True))
    db.commit()
    pages = pc.pick_pages(db, cid, site, "https://shop.ru/", [])
    assert pages == ["https://shop.ru/contacts", "https://shop.ru/blog/a", "https://shop.ru/catalog/x",
                     "https://shop.ru/news/n", "https://shop.ru/a/b/c"]
    # 5 шаблонов; about закрыт, gone и чужой отброшены
    # прежняя страница шаблона предпочитается новой
    again = pc.pick_pages(db, cid, site, "https://shop.ru/", ["https://shop.ru/blog/b"])
    assert "https://shop.ru/blog/b" in again and "https://shop.ru/blog/a" not in again
    api = FakeApi()
    collect(cid, api)
    assert len(api.calls) == 12 and api.calls[:2] == [("https://shop.ru/", "mobile"), ("https://shop.ru/", "desktop")]


def test_no_index_means_home_only(db):
    cid = make_client(db)
    api = FakeApi()
    collect(cid, api)
    assert len(api.calls) == 2


def test_weekly_pause_and_force(db):
    cid = make_client(db)
    api = FakeApi()
    collect(cid, api)
    counts = collect(cid, api)
    assert counts["recent"] == 1 and len(api.calls) == 2
    collect(cid, api, force=True)
    assert len(api.calls) == 4
    # через неделю замер повторяется
    with session_factory()() as s:
        s.execute(text("UPDATE site_speed_run SET fetched_at = fetched_at - interval '8 days'"))
        s.commit()
    collect(cid, api)
    assert len(api.calls) == 6


def test_429_stops_run_keeps_old_numbers_and_writes_error_not_zero(db):
    cid = make_client(db)
    collect(cid, FakeApi())  # прежние числа
    with session_factory()() as s:
        s.execute(text("UPDATE site_speed_run SET fetched_at = fetched_at - interval '8 days', day = day - 8"))
        s.commit()
    api = FakeApi(default=pc.PsiError("rate_limited", 429))
    with pytest.raises(pc.Stop) as e:
        collect(cid, api)
    assert e.value.code == "rate_limited" and len(api.calls) == 1
    row = metric(db, cid)
    assert row.status == "error" and row.error == "rate_limited"
    assert row.data["perf_mobile"] == 62  # прежние числа и их дата остаются
    err = [r for r in runs(db, cid) if r.status == "error"][0]
    assert err.error == "rate_limited" and err.score is None and err.lcp_ms is None


@pytest.mark.parametrize("code", ["unavailable", "timeout", "bad_response", "forbidden"])
def test_error_codes_written_without_numbers(db, code):
    cid = make_client(db)
    api = FakeApi(default=pc.PsiError(code))
    try:
        collect(cid, api)
    except pc.Stop:
        pass
    row = metric(db, cid)
    assert row.status == "error" and row.error == code and row.data is None
    assert all(r.status == "error" and r.score is None and r.audits is None for r in runs(db, cid))


def test_one_strategy_fails_other_numbers_kept(db):
    cid = make_client(db)
    api = FakeApi(by={("https://shop.ru/", "desktop"): pc.PsiError("unavailable")})
    collect(cid, api)
    row = metric(db, cid)
    assert row.status == "ok" and row.data["perf_mobile"] == 62 and row.data["perf_desktop"] is None


def test_unknown_error_code_becomes_error(db):
    cid = make_client(db)
    collect(cid, FakeApi(default=pc.PsiError("secret-text-from-somewhere")))
    assert metric(db, cid).error == "error"


def test_run_429_stops_all_clients_forbidden_alerts(db, monkeypatch):
    make_client(db, "a", "https://a.ru")
    make_client(db, "b", "https://b.ru")
    api = FakeApi(default=pc.PsiError("rate_limited", 429))
    counts = pc.run(session_factory(), api, workers=1)
    assert counts["stopped_rate_limited"] == 1 and counts["not_collected"] == 1 and len(api.calls) == 1
    assert not pc.failed(counts)
    api = FakeApi(default=pc.PsiError("forbidden", 403))
    counts = pc.run(session_factory(), api, workers=1)
    assert counts["stopped_forbidden"] == 1 and pc.failed(counts)


class TogetherApi(FakeApi):
    """Помнит, сколько замеров шло одновременно; первый ждет, пока начнутся остальные."""

    def __init__(self, together, **kwargs):
        super().__init__(**kwargs)
        self.barrier = threading.Barrier(together)

    def run(self, url, strategy):
        if strategy == "mobile":
            self.barrier.wait(timeout=10)  # BrokenBarrierError = замеры идут по одному
        return super().run(url, strategy)


def test_clients_are_measured_together(db):
    """На 50 клиентах замеры по одному занимали бы почти 3 часа в неделю (Issue #1099)."""
    cids = [make_client(db, "c%d" % n, "https://c%d.ru" % n) for n in range(pc.WORKERS * 2)]
    counts = pc.run(session_factory(), TogetherApi(pc.WORKERS))
    assert counts["clients"] == counts["speed_ok"] == len(cids) and not counts["client_failed"]
    assert all(metric(db, cid).status == "ok" for cid in cids)


def test_stop_in_one_thread_stops_the_queue(db):
    for n in range(pc.WORKERS * 3):
        make_client(db, "s%d" % n, "https://s%d.ru" % n)
    api = TogetherApi(pc.WORKERS, default=pc.PsiError("rate_limited", 429))
    counts = pc.run(session_factory(), api)
    assert len(api.calls) == counts["stopped_rate_limited"] == pc.WORKERS  # начатые вместе, новых нет
    assert counts["not_collected"] == pc.WORKERS * 2


def test_one_refusal_stops_other_threads(db):
    """Квота кончилась у одного потока: остальные доделывают своего клиента и новых не берут."""
    for n in range(pc.WORKERS * 3):
        make_client(db, "q%d" % n, "https://q%d.ru" % n)
    together, refused = threading.Barrier(pc.WORKERS), []

    class Api(FakeApi):
        def run(self, url, strategy):
            if strategy == "mobile" and not refused:
                if url == "https://q0.ru/":
                    together.wait(timeout=10)
                    refused.append(threading.current_thread())
                    raise pc.PsiError("rate_limited", 429)
                together.wait(timeout=10)
                while not refused:
                    time.sleep(0.01)
                refused[0].join(10)  # ответ приходит, когда отказавший поток уже закрыл очередь
            return super().run(url, strategy)

    counts = pc.run(session_factory(), Api())
    assert counts["stopped_rate_limited"] == 1 and counts["clients"] == counts["speed_ok"] == pc.WORKERS - 1
    assert counts["not_collected"] == pc.WORKERS * 2


def test_home_number_survives_a_stop_on_pages(db):
    """Службу остановили на страницах сайта: число по главной уже записано (Issue #1475). Раньше его не было неделю:
    следующий запуск свежую главную не меряет."""
    cid = make_client(db)
    with_index(db, cid, ["https://shop.ru/s%d/p" % i for i in range(3)])

    class Killed(BaseException):
        pass

    class Api(FakeApi):
        def run(self, url, strategy):
            if url != "https://shop.ru/":
                raise Killed
            return super().run(url, strategy)

    with pytest.raises(Killed):
        collect(cid, Api())
    row = metric(db, cid)
    assert row.status == "ok" and row.data["perf_mobile"] == 62
    api = FakeApi()
    counts = collect(cid, api)
    assert not [c for c in api.calls if c[0] == "https://shop.ru/"] and counts["measured"] == 6
    db.expire_all()
    assert metric(db, cid).status == "ok"
    other = make_client(db, "other", "https://other.ru")
    with_index(db, other, ["https://other.ru/s%d/p" % i for i in range(3)])
    counts = collect(other, FakeApi())
    assert counts["speed_ok"] == 1 and not counts["speed_older"]  # итог один на прогон, а не на каждую страницу


def test_refusal_on_pages_keeps_the_home_result(db):
    """Квота кончилась уже на страницах: итог главной записан один раз, причина ее собственная, а не квота."""
    cid = make_client(db)
    with_index(db, cid, ["https://shop.ru/s1/p"])
    home = {("https://shop.ru/", s): pc.PsiError("unavailable") for s in pc.STRATEGIES}
    written = []
    with pytest.MonkeyPatch.context() as patch:
        real = pc._speed_summary
        patch.setattr(pc, "_speed_summary", lambda *args: written.append(1) or real(*args))
        with pytest.raises(pc.Stop):
            collect(cid, FakeApi(default=pc.PsiError("rate_limited", 429), by=home))
    assert len(written) == 1 and metric(db, cid).error == "unavailable"


def test_deadline_closes_the_queue(db, monkeypatch):
    """После срока новых клиентов не берет ни один поток, остальные посчитаны как недошедшие."""
    for n in range(4):
        make_client(db, "d%d" % n, "https://d%d.ru" % n)
    clock = [1000.0]
    monkeypatch.setattr(pc.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr("echo_api.collect_budget.time.monotonic", lambda: clock[0])
    counts = pc.run(session_factory(), SlowApi(clock, 60), deadline=1100.0, workers=1)
    assert counts["clients"] == 1 and counts["not_collected"] == 3 and pc.failed(counts)


def test_threads_do_not_hold_a_stopped_service(db):
    """Служба, остановленная сигналом, не ждет ответа PageSpeed: все потоки daemon."""
    make_client(db)
    daemons = []

    class Api(FakeApi):
        def run(self, url, strategy):
            daemons.append(threading.current_thread().daemon)
            return super().run(url, strategy)

    pc.run(session_factory(), Api())
    token_health._alongside(lambda: daemons.append(threading.current_thread().daemon))()
    assert len(daemons) == 3 and all(daemons)


def test_slow_speed_does_not_hold_the_numbers(monkeypatch):
    """Пока идет замер скорости, остальные сборщики работают; сбой скорости остается в коде возврата."""
    order, others = [], threading.Event()

    def speed(*args):
        assert others.wait(10), "числа ждут скорость"
        order.append("speed")
        return True

    monkeypatch.setattr(token_health, "_collect_speed", speed)
    names = ("_collect_google_site_numbers", "_collect_article_results", "_collect_yandex", "_collect_days",
             "_collect_contribution", "_collect_fresh", "_collect_reading", "_collect_posts", "_collect_pages")

    def step(*args, name):
        order.append(name)
        if set(order) == set(names):
            others.set()
        return False

    for name in names:
        monkeypatch.setattr(token_health, name, functools.partial(step, name=name))
    monkeypatch.setattr(token_health, "_check_pages", lambda *args: False)
    monkeypatch.setattr(token_health, "_search_problems", lambda *args: False)
    assert token_health._collect_numbers(None, 0.0, Counter()) is True
    assert order[-1] == "speed" and "_collect_reading" in order


def test_crash_of_speed_is_a_failure(monkeypatch):
    monkeypatch.setattr(threading, "excepthook", lambda args: None)
    assert token_health._alongside(lambda: 1 / 0)() is True
    assert token_health._alongside(lambda: False)() is False


def test_clients_are_isolated(db):
    a = make_client(db, "a", "https://a.ru")
    b = make_client(db, "b", "https://b.ru")
    api = FakeApi(by={("https://a.ru/", "mobile"): body(perf=0.2), ("https://a.ru/", "desktop"): body(perf=0.3),
                      ("https://b.ru/", "mobile"): body(perf=0.8), ("https://b.ru/", "desktop"): body(perf=0.9)})
    pc.run(session_factory(), api)
    assert {r.url for r in runs(db, a)} == {"https://a.ru/"} and {r.url for r in runs(db, b)} == {"https://b.ru/"}
    assert metric(db, a).data["perf_mobile"] == 20 and metric(db, b).data["perf_mobile"] == 80
    # сбой одного клиента (не квота) не трогает числа другого
    with session_factory()() as s:
        s.execute(text("UPDATE site_speed_run SET fetched_at = fetched_at - interval '8 days', day = day - 8"))
        s.commit()
    api2 = FakeApi(by={("https://a.ru/", "mobile"): pc.PsiError("unavailable"),
                       ("https://a.ru/", "desktop"): pc.PsiError("unavailable")})
    pc.run(session_factory(), api2)
    assert metric(db, a).status == "error" and metric(db, a).data["perf_mobile"] == 20  # прежние числа остались
    assert metric(db, b).status == "ok" and metric(db, b).data["perf_mobile"] == 62  # b собран заново


def test_second_run_of_same_client_is_blocked_by_advisory_lock(db):
    cid = make_client(db)
    factory = session_factory()
    key = "echo:psi:%s:%s" % (cid, pc.LOCK_SOURCE)
    with factory.kw["bind"].connect() as lock:
        assert lock.scalar(text("SELECT pg_try_advisory_lock(hashtextextended(:k, 0))"), {"k": key})
        lock.commit()
        try:
            api = FakeApi()
            counts = pc.collect_one(factory, cid, api)
            assert counts["busy"] == 1 and api.calls == []
            other = make_client(db, "other", "https://other.ru")  # другой клиент не блокируется
            assert pc.collect_one(factory, other, FakeApi())["measured"] == 2
        finally:
            lock.execute(text("SELECT pg_advisory_unlock(hashtextextended(:k, 0))"), {"k": key})
            lock.commit()
    assert pc.collect_one(factory, cid, FakeApi())["measured"] == 2


def test_service_hold_client_not_collected(db):
    cid = make_client(db)
    db.execute(text("UPDATE client SET status = 'closed' WHERE id = :i"), {"i": cid})
    db.commit()
    api = FakeApi()
    assert collect(cid, api)["service_hold"] == 1 and api.calls == []


def test_client_budget_expired_stops_before_new_call_and_resumes_next_run(db):
    cid = make_client(db)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    db.add(SiteIndex(client_id=cid, site_id=site.id, site_url="https://shop.ru", targets=["https://shop.ru/x/1"],
                     sitemap_state="complete"))
    db.commit()
    ticks = iter([0, 0, 0, 100, 100, 100, 100])
    budget = Budget(10, clock=lambda: next(ticks))  # после первого вызова время вышло
    api = FakeApi()
    counts = collect(cid, api, budget=budget)
    assert counts["client_timeout"] == 1 and len(api.calls) < 4
    done = len(api.calls)
    again = FakeApi()
    collect(cid, again)
    assert len(again.calls) == 4 - done  # недособранное добирается, сделанное не повторяется


def test_bad_site_address_skipped(db):
    for n, url in enumerate(["localhost", "http://127.0.0.1/", "ftp://x.ru", ""]):
        cid = make_client(db, "c%d" % n, url or " ")
        api = FakeApi()
        assert collect(cid, api)["skipped"] == 1 and api.calls == []


def test_home_url_normalization(db):
    site = Site(url="Shop.RU/path?x=1#f")
    assert pc.home_url(site) == "https://shop.ru/path"


def test_history_cleanup_and_same_day_replace(db):
    cid = make_client(db)
    collect(cid, FakeApi())
    collect(cid, FakeApi(default=body(perf=0.5)), force=True)
    rows = runs(db, cid)
    assert len(rows) == 2 and {r.score for r in rows} == {50}  # день тот же: замена, не дубль
    with session_factory()() as s:
        s.execute(text("UPDATE site_speed_run SET day = day - 500"))
        s.commit()
    collect(cid, FakeApi(), force=True)
    assert all(r.day > now().date() - timedelta(days=pc.HISTORY_DAYS) for r in runs(db, cid))


def test_baseline_catalog_accepts_collector_numbers(db):
    """Числа главной проходят каталог site_health (их же копирует срез site_baseline)."""
    cid = make_client(db)
    collect(cid, FakeApi())
    row = metric(db, cid)
    assert sh._clean("speed", row.data) == row.data


# ---------------- запуск из token_health

def test_token_health_step_runs_speed_without_key(db, monkeypatch, capsys):
    monkeypatch.delenv(pc.KEY_ENV, raising=False)
    assert token_health._collect_speed(session_factory, 0.0) is False
    assert "no_key=1" in capsys.readouterr().out


def test_token_health_step_alerts_on_rejected_key(db, monkeypatch):
    sent = []
    monkeypatch.setattr(token_health.alerts, "send", lambda text, *a, **k: sent.append(text))
    monkeypatch.setattr(pc, "run", lambda *a, **k: Counter(stopped_forbidden=1, not_collected=2))
    assert token_health._collect_speed(session_factory, 0.0) is True
    assert sent and SECRET not in sent[0] and "PageSpeed" in sent[0]


def test_token_health_step_swallows_crash(db, monkeypatch):
    sent = []
    monkeypatch.setattr(token_health.alerts, "send", lambda text, *a, **k: sent.append(text))

    def boom(*a, **k):
        raise RuntimeError("секрет")

    monkeypatch.setattr(pc, "run", boom)
    assert token_health._collect_speed(session_factory, 0.0) is True
    assert "секрет" not in sent[0]


# ---------------- приемка «сломай» PR 1016: предел времени, хранение, изоляция по клиенту

def with_index(db, cid, targets, site_url=None):
    site = db.scalar(select(Site).where(Site.client_id == cid))
    db.add(SiteIndex(client_id=cid, site_id=site.id, site_url=site_url or site.url, targets=targets,
                     sitemap_state="complete"))
    db.commit()


class SlowApi(FakeApi):
    """Каждый вызов двигает подмененные монотонные часы на per секунд."""

    def __init__(self, clock, per):
        super().__init__()
        self.clock, self.per = clock, per

    def run(self, url, strategy):
        self.clock[0] += self.per
        return super().run(url, strategy)


@pytest.mark.parametrize("per,complete", [(25, True), (40, False)])
def test_realistic_latency_is_not_a_failure(db, monkeypatch, per, complete):
    """Главная и 5 страниц = 12 вызовов. 25 с на вызов укладываются в предел скорости; 40 с нет, но это добор
    завтра, не сбой: ни оповещения, ни кода выхода 1 (Б1 приемки)."""
    cid = make_client(db)
    with_index(db, cid, ["https://shop.ru/s%d/p" % i for i in range(5)])
    clock = [1000.0]
    monkeypatch.setattr(pc.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr("echo_api.collect_budget.time.monotonic", lambda: clock[0])
    api = SlowApi(clock, per)
    monkeypatch.setattr(pc, "PsiApi", lambda key: api)
    monkeypatch.setenv(pc.KEY_ENV, SECRET)
    sent = []
    monkeypatch.setattr(token_health.alerts, "send", lambda t, *a, **k: sent.append(t))
    assert token_health._collect_speed(session_factory, 1000.0) is False and sent == []
    assert (len(api.calls) == 12) is complete
    if not complete:
        clock[0] += 86400
        again = SlowApi(clock, per)
        monkeypatch.setattr(pc, "PsiApi", lambda key: again)
        assert token_health._collect_speed(session_factory, clock[0]) is False
        assert len(again.calls) == 12 - len(api.calls)  # сделанное не повторяется


def test_new_call_not_started_after_hard_stop_minus_overrun(db, monkeypatch):
    cid = make_client(db)
    clock = [1000.0]
    monkeypatch.setattr(pc.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr("echo_api.collect_budget.time.monotonic", lambda: clock[0])
    api = SlowApi(clock, 10)
    counts = pc.run(session_factory(), api, hard_stop=1000 + pc.CALL_OVERRUN + 5)
    assert len(api.calls) == 1 and counts["client_timeout"] == 1 and not pc.failed(counts)
    assert cid


def test_failed_counts():
    assert pc.failed(Counter(stopped_forbidden=1))
    assert pc.failed(Counter(client_failed=1))
    assert pc.failed(Counter(not_collected=2))
    assert not pc.failed(Counter(not_collected=2, stopped_rate_limited=1))
    assert not pc.failed(Counter(client_timeout=3, measured=9))
    assert not pc.failed(Counter(no_key=1))


def test_no_data_is_sql_null_not_json_null(db):
    cid = make_client(db)
    collect(cid, FakeApi(by={("https://shop.ru/", "desktop"): pc.PsiError("unavailable")}))
    rows = db.execute(text("SELECT status, field IS NULL, audits IS NULL FROM site_speed_run "
                           "WHERE client_id = :c ORDER BY strategy"), {"c": cid}).all()
    assert rows == [("error", True, True), ("ok", True, False)]  # у ok полевых данных нет, аудиты есть (список)


def test_force_same_day_error_keeps_ok(db):
    cid = make_client(db)
    collect(cid, FakeApi(default=body(perf=0.7)))
    collect(cid, FakeApi(default=pc.PsiError("unavailable")), force=True)
    assert [(r.status, r.score) for r in runs(db, cid)] == [("ok", 70), ("ok", 70)]
    collect(cid, FakeApi(default=body(perf=0.4)), force=True)  # успех заменяет успех
    assert {r.score for r in runs(db, cid)} == {40}


def test_runtime_error_response_is_error_and_retried(db):
    cid = make_client(db)
    rb = {"lighthouseResult": {"runtimeError": {"code": "NO_FCP"},
                               "categories": {"performance": {"score": None}}, "audits": {}}}
    assert collect(cid, FakeApi(default=rb))["measure_error"] == 2
    assert {(r.status, r.error) for r in runs(db, cid)} == {("error", "bad_response")}
    again = FakeApi()
    assert collect(cid, again)["measured"] == 2  # не успех, поэтому без паузы в неделю


def test_page_closed_to_google_has_its_own_code_but_the_metric_keeps_the_old_one(db):
    """Сайт не открылся у Google (Issue #2064): код виден в замере, а число «Здоровья сайта» объясняется как прежде."""
    cid = make_client(db)
    counts = collect(cid, FakeApi(default=pc.PsiError("bad_response", 400, "lh_failed_document_request")))
    assert {r.error for r in runs(db, cid)} == {pc.UNREACHABLE}
    assert counts["error_bad_response"] == 2 and metric(db, cid).error == "bad_response"


def test_same_url_two_clients_pause_is_per_client(db):
    a = make_client(db, "a", "https://shop.ru")
    b = make_client(db, "b", "https://shop.ru")
    collect(a, FakeApi())
    api = FakeApi()
    assert collect(b, api)["measured"] == 2 and len(api.calls) == 2


def test_same_url_two_clients_home_numbers_not_shared(db):
    a = make_client(db, "a", "https://shop.ru")
    b = make_client(db, "b", "https://shop.ru")
    collect(a, FakeApi(default=body(perf=0.2)))
    collect(b, FakeApi(default=pc.PsiError("unavailable")))
    assert metric(db, a).data["perf_mobile"] == 20
    assert metric(db, b).status == "error" and (metric(db, b).data or {}).get("perf_mobile") is None
    c = make_client(db, "c", "https://shop.ru")
    collect(c, FakeApi(default=body(perf=0.8), by={("https://shop.ru/", "desktop"): pc.PsiError("unavailable")}))
    assert metric(db, c).data["perf_mobile"] == 80 and metric(db, c).data["perf_desktop"] is None  # не 20 у a


def test_previous_pages_are_per_client(db):
    a = make_client(db, "a", "https://shop.ru")
    b = make_client(db, "b", "https://shop.ru")
    with_index(db, b, ["https://shop.ru/blog/1"])
    collect(b, FakeApi())
    with_index(db, a, ["https://shop.ru/blog/2", "https://shop.ru/blog/1"])
    api = FakeApi()
    collect(a, api)
    assert {u for u, _ in api.calls} == {"https://shop.ru/", "https://shop.ru/blog/2"}  # чужие прежние не берутся


def test_cleanup_does_not_touch_other_client(db):
    a = make_client(db, "a", "https://a.ru")
    b = make_client(db, "b", "https://b.ru")
    collect(b, FakeApi())
    with session_factory()() as s:
        s.execute(text("UPDATE site_speed_run SET day = day - 500 WHERE client_id = :c"), {"c": b})
        s.commit()
    collect(a, FakeApi())
    assert len(runs(db, b)) == 2


def test_history_cleanup_boundary(db):
    assert pc.HISTORY_DAYS == 400  # срок хранения из решения 1016
    cid = make_client(db)
    collect(cid, FakeApi())
    with session_factory()() as s:
        s.execute(text("UPDATE site_speed_run SET day = day - :d, fetched_at = fetched_at - make_interval(days => :d) "
                       "WHERE strategy = 'mobile'"), {"d": pc.HISTORY_DAYS - 1})
        s.execute(text("UPDATE site_speed_run SET day = day - :d, fetched_at = fetched_at - make_interval(days => :d) "
                       "WHERE strategy = 'desktop'"), {"d": pc.HISTORY_DAYS + 1})
        s.commit()
    with_index(db, cid, ["https://shop.ru/x/1"])
    collect(cid, FakeApi())  # главная старше недели: измеряется заново, старые строки дня другие
    days = {(r.url, r.strategy, r.day) for r in runs(db, cid)}
    assert ("https://shop.ru/", "mobile", now().astimezone(pc.MSK).date() - timedelta(days=pc.HISTORY_DAYS - 1)) in days
    assert all(d > now().astimezone(pc.MSK).date() - timedelta(days=pc.HISTORY_DAYS) for _, _, d in days)


def test_index_page_skip_is_per_client(db):
    a = make_client(db, "a", "https://shop.ru")
    b = make_client(db, "b", "https://shop.ru")
    site_b = db.scalar(select(Site).where(Site.client_id == b))
    db.add(SiteIndexPage(client_id=b, url="https://shop.ru/x/1", site_id=site_b.id, kind="page", noindex=True))
    db.commit()
    with_index(db, a, ["https://shop.ru/x/1"])
    api = FakeApi()
    collect(a, api)
    assert ("https://shop.ru/x/1", "mobile") in api.calls


def test_index_of_other_address_and_foreign_host_ignored(db):
    a = make_client(db, "a", "https://shop.ru")
    with_index(db, a, ["https://shop.ru/x/1"], site_url="https://old-shop.ru")
    api = FakeApi()
    collect(a, api)
    assert {u for u, _ in api.calls} == {"https://shop.ru/"}
    b = make_client(db, "b", "https://b.ru")
    with_index(db, b, ["https://evil.ru/x/1", "https://www.b.ru/y/1"])
    api = FakeApi()
    collect(b, api)
    assert {u for u, _ in api.calls} == {"https://b.ru/", "https://www.b.ru/y/1"}


def test_recent_error_is_retried_recent_ok_is_not(db):
    cid = make_client(db)
    collect(cid, FakeApi(by={("https://shop.ru/", "desktop"): pc.PsiError("unavailable")}))
    api = FakeApi()
    collect(cid, api)
    assert api.calls == [("https://shop.ru/", "desktop")]


def test_week_gap_boundary(db):
    cid = make_client(db)
    collect(cid, FakeApi())
    with session_factory()() as s:
        s.execute(text("UPDATE site_speed_run SET fetched_at = fetched_at - interval '5 days 23 hours'"))
        s.commit()
    api = FakeApi()
    assert collect(cid, api)["recent"] == 1 and api.calls == []
    with session_factory()() as s:
        s.execute(text("UPDATE site_speed_run SET fetched_at = fetched_at - interval '2 hours'"))
        s.commit()
    assert collect(cid, FakeApi())["measured"] == 2


def test_light_service_hold_still_collected(db):
    cid = make_client(db)
    db.execute(text("UPDATE client SET status = 'suspended' WHERE id = :i"), {"i": cid})
    db.commit()
    assert collect(cid, FakeApi())["measured"] == 2  # останавливает только полная ступень (FULL)


def test_body_over_limit_is_bad_response(monkeypatch):
    monkeypatch.setattr(pc, "MAX_BODY", 100)
    conn = FakeConn(raw=b"{}" + b" " * 99)  # корректный JSON длиной MAX_BODY + 1: отвергается по длине, не разбором
    with pytest.raises(pc.PsiError) as e:
        pc.PsiApi(SECRET, connection=conn).run("https://shop.ru/", "mobile")
    assert e.value.code == "bad_response"


@pytest.mark.parametrize("cut,code", [(0, None), (5, "unavailable")])
def test_answer_with_length_and_close_is_read_to_the_end(cut, code):
    """Issue #1823: на последнем байте такого ответа соединение закрывает сокет. Полный ответ принимается, оборванный
    нет. Сервер настоящий, без шифрования."""
    raw = json.dumps(body()).encode()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(raw[:len(raw) - cut])

        def log_message(self, *args):
            pass

    with http.server.HTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.handle_request, daemon=True).start()
        api = pc.PsiApi(SECRET, connection=lambda host, port, timeout=None: http.client.HTTPConnection(
            "127.0.0.1", server.server_port, timeout=timeout))
        if code is None:
            assert api.run("https://shop.ru/", "mobile")["lighthouseResult"]
        else:
            with pytest.raises(pc.PsiError) as e:
                api.run("https://shop.ru/", "mobile")
            assert e.value.code == code


def test_index_non_page_skipped_for_own_client(db):
    cid = make_client(db)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    db.add(SiteIndexPage(client_id=cid, url="https://shop.ru/x/file", site_id=site.id, kind="file", noindex=False))
    db.add(SiteIndexPage(client_id=cid, url="https://shop.ru/y/closed", site_id=site.id, kind="page", noindex=True))
    db.commit()
    with_index(db, cid, ["https://shop.ru/x/file", "https://shop.ru/y/closed", "https://shop.ru/z/ok"])
    api = FakeApi()
    collect(cid, api)
    assert {u for u, _ in api.calls} == {"https://shop.ru/", "https://shop.ru/z/ok"}


def test_call_timeout_keeps_worst_service_end_of_other_collectors():
    """Вызов, начатый в последний разрешенный момент (hard_stop - CALL_OVERRUN), кончается не позже hard_stop + 25 с,
    как у других сборщиков (срок службы против TimeoutStartSec: tests/test_collect_budget.py)."""
    assert 120 <= pc.CALL_TIMEOUT <= 150
    assert token_health.HARD_STOP - pc.CALL_OVERRUN + pc.CALL_TIMEOUT == token_health.HARD_STOP + 25
