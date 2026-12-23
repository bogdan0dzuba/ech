"""Синтетический мир нагрузочных проверок: клиенты с подключениями и статьями и подмена всех внешних сервисов.

Подмена стоит на уровне HTTP: разбор ответов, пределы, база и порядок сборщиков настоящие. Формы ответов повторяют то,
что принимает код (yandex_api, google_api), числа выдуманы. Каждый вызов двигает часы на заданную задержку, поэтому
ночь на 50 клиентов считается за минуты. Адреса сайтов в зоне .example, настоящих данных здесь нет."""
import collections
import hashlib
import io
import json
import threading
import time
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime, timedelta

ARTICLES = 20
SECTIONS = ("/", "/kontakty/", "/uslugi/remont/", "/ceny/remont/")  # четыре шаблона адресов вместе с /blog/
COUNTER = 10_000_000
PROPERTY = 500_000_000
SCOPES_YANDEX = "login:info metrika:read webmaster:hostinfo webmaster:verify"


def host(i):
    return f"load-client-{i:03d}.example"


def article_url(i, k):
    return f"https://{host(i)}/blog/statya-{k:02d}/"


def days_between(first, last):
    first, last = date.fromisoformat(first[:10]), date.fromisoformat(last[:10])
    return [(first + timedelta(days=n)).isoformat() for n in range((last - first).days + 1)]


class VirtualClock:
    """time.monotonic и time.sleep со сдвигом: сетевое ожидание прибавляется, а не проживается.

    У каждого потока свой сдвиг: новый поток получает его от родителя, а кто дождался потока (join), переходит на
    более позднее время из двух. Так параллельное ожидание не складывается."""

    def __init__(self):
        self.real, self.local = time.monotonic, threading.local()

    @property
    def offset(self):
        return getattr(self.local, "offset", 0.0)

    def monotonic(self):
        return self.real() + self.offset

    def sleep(self, seconds):
        self.local.offset = self.offset + max(0.0, seconds)

    def install(self):
        clock, start, join = self, threading.Thread.start, threading.Thread.join

        def started(thread):
            run, born = thread.run, clock.offset

            def shifted():
                clock.local.offset = born
                try:
                    run()
                finally:
                    thread.load_offset = clock.offset

            thread.run = shifted
            start(thread)

        def joined(thread, timeout=None):
            join(thread, timeout)
            clock.local.offset = max(clock.offset, getattr(thread, "load_offset", 0.0))

        threading.Thread.start, threading.Thread.join = started, joined
        time.monotonic, time.sleep = self.monotonic, self.sleep


class Reply(io.BytesIO):
    status = 200
    headers: dict = {}


class Net:
    """Поддельные Яндекс, Google, PageSpeed и сайты клиентов. calls: число вызовов по сервисам, waited: их время."""

    def __init__(self, sleep, latency):
        self.sleep, self.latency = sleep, latency
        self.calls, self.waited, self.unknown = collections.Counter(), collections.Counter(), collections.Counter()

    def spend(self, service):
        self.calls[service] += 1
        self.waited[service] += self.latency[service]
        self.sleep(self.latency[service])

    def install(self):
        from echo_api import google_api, pagespeed_collect, site_probe, yandex_api

        opener = type("Opener", (), {"open": staticmethod(self.open)})
        yandex_api._OPENER = google_api._OPENER = opener
        urllib.request.urlopen = self.open
        site_probe.Fetcher.get = lambda _self, url, limit=None, *a, **k: self.site(url)
        pagespeed_collect.PsiApi.run = lambda _self, url, strategy: self.speed()

    def open(self, req, timeout=None, **_):
        parts = urllib.parse.urlsplit(req.full_url)
        body = json.loads(req.data) if req.data and req.data[:1] == b"{" else {}
        query = {k: v[-1] for k, v in urllib.parse.parse_qs(parts.query).items()}
        name = parts.hostname or ""
        if name.startswith("oauth"):
            self.spend("oauth")
            data = {"access_token": "load-access", "refresh_token": "load-refresh", "expires_in": 31_536_000}
        elif name == "api-metrika.yandex.net":
            self.spend("metrika")
            data = self.metrika(parts.path, query)
        elif name == "api.webmaster.yandex.net":
            self.spend("webmaster")
            data = self.webmaster(urllib.parse.unquote(parts.path), query, body)
        elif name == "searchconsole.googleapis.com":
            self.spend("inspect")
            data = {"inspectionResult": {"indexStatusResult": {"verdict": "PASS",
                                                               "coverageState": "Submitted and indexed"}}}
        elif name.endswith("googleapis.com"):
            self.spend("google")
            data = self.google(urllib.parse.unquote(parts.path), body)
        else:
            data = None
        if data is None:
            self.unknown[f"{req.get_method()} {name}{parts.path}"] += 1
            raise OSError("неизвестный адрес подмены")
        return Reply(json.dumps(data).encode())

    # ---- Метрика: 20 визитов людей из поиска в день, по одному на статью
    def metrika(self, path, q):
        if path.startswith("/management/v1/counter/"):
            cid = int(path.split("/")[4])
            if path.endswith("/goals"):
                return {"goals": []}
            return {"counter": {"id": cid, "name": "load", "site": host(cid - COUNTER),
                                "time_zone_name": "Europe/Moscow", "publisher": {"enabled": True}}}
        if path == "/management/v1/counters":
            return {"counters": []}
        if path != "/stat/v1/data":
            return None
        i, metrics = int(q["ids"]) - COUNTER, q["metrics"].split(",")
        dims = [d for d in q.get("dimensions", "").split(",") if d]
        days = days_between(q["date1"], q["date2"])
        by_page = any(d.split(":")[-1] in ("startURL", "startURLPath", "publisherArticleURL", "URLPath") for d in dims)
        rows = []
        for day in (days if "ym:s:date" in dims else [None]):
            for k in (range(ARTICLES) if by_page else [None]):
                visits = (1 if day else len(days)) * (1 if by_page else ARTICLES)
                url = None if k is None else article_url(i, k)
                names = {"date": day, "lastTrafficSource": "organic", "referer": "https://yandex.ru/",
                         "startURL": url, "publisherArticleURL": url, "startURLDomain": host(i), "URLDomain": host(i),
                         "startURLPath": f"/blog/statya-{k:02d}/" if k is not None else None,
                         "URLPath": f"/blog/statya-{k:02d}/" if k is not None else None}
                values = [0 if "goal" in m else visits for m in metrics]
                rows.append({"dimensions": [{"name": names[d.split(":")[-1]], "id": names[d.split(":")[-1]]}
                                            for d in dims], "metrics": values})
        if not dims:
            return {"totals": rows[0]["metrics"], "data": rows, "total_rows": 1, "sampled": False}
        start = int(q.get("offset", 1)) - 1
        totals = [sum(r["metrics"][n] for r in rows) for n in range(len(metrics))]
        return {"data": rows[start:start + int(q.get("limit", 100))], "total_rows": len(rows), "totals": totals,
                "sampled": False}

    # ---- Вебмастер
    def webmaster(self, path, q, body):
        if path == "/v4/user":
            return {"user_id": 1}
        if path.rstrip("/").endswith("/hosts"):
            return {"hosts": [{"host_id": f"https:{host(i)}:443", "verified": True} for i in range(100)]}
        site = path.split("/hosts/")[1].split(":")[1]
        i, tail = int(site.split(".")[0][-3:]), path.split(":443/", 1)[1].rstrip("/")
        urls = [article_url(i, k) for k in range(ARTICLES)]
        start = int(q.get("offset", 0))
        today = datetime.now(UTC).date()
        if tail == "summary":
            return {"searchable_pages_count": ARTICLES, "excluded_pages_count": 3}
        if tail == "diagnostics":
            return {"problems": {"NO_SITEMAPS": {"severity": "POSSIBLE_PROBLEM", "state": "ABSENT"}}}
        if tail == "search-urls/in-search/samples":
            return {"count": ARTICLES, "samples": [{"url": u} for u in urls[start:]]}
        if tail == "search-urls/events/samples":
            return {"count": ARTICLES, "samples": [
                {"url": u, "title": "Статья", "event": "APPEARED_IN_SEARCH",
                 "event_date": (today - timedelta(days=5)).isoformat()} for u in urls[start:]]}
        if tail == "links/external/samples":
            links = [{"source_url": "https://other.example/a", "destination_url": urls[0]}]
            return {"count": 1, "links": links[start:]}
        if tail == "query-analytics/list":
            days = [(today - timedelta(days=n)).isoformat() for n in range(1, 15)]
            stats = [{"date": d, "field": f, "value": v} for d in days
                     for f, v in (("IMPRESSIONS", 10), ("CLICKS", 1), ("POSITION", 5.0))]
            return {"count": ARTICLES, "text_indicator_to_statistics": [
                {"text_indicator": {"type": "URL", "value": u}, "statistics": stats} for u in urls[body["offset"]:]]}
        if tail == "search-queries/popular":
            return {"count": 50, "queries": [{"query_text": f"запрос {n}", "indicators": {
                "TOTAL_SHOWS": 100, "TOTAL_CLICKS": 5, "AVG_SHOW_POSITION": 7.0}} for n in range(50)]}
        first = q.get("date_from") or (today - timedelta(days=90)).isoformat()
        days = days_between(first, q.get("date_to") or today.isoformat())
        if tail == "search-queries/all/history":
            return {"indicators": {name: [{"date": d, "value": v} for d in days] for name, v in (
                ("TOTAL_SHOWS", 200), ("TOTAL_CLICKS", 10), ("AVG_SHOW_POSITION", 7.0))}}
        if tail == "links/external/history":
            return {"indicators": {"LINKS_TOTAL_COUNT": [{"date": d, "value": 1} for d in days]}}
        if tail in ("search-urls/in-search/history", "indexing/history"):
            return {"history": [{"date": d, "value": ARTICLES} for d in days]}
        return None

    # ---- Google
    def google(self, path, body):
        if path == "/webmasters/v3/sites":
            return {"siteEntry": []}
        if path == "/v1beta/accountSummaries":
            return {"accountSummaries": []}
        if path.endswith("/searchAnalytics/query"):
            i = int(path.split("load-client-")[1][:3])
            days = days_between(body["startDate"], body["endDate"])
            place = {} if body.get("scope") else {"position": 6.0}
            row = lambda keys, n: {"keys": keys, "impressions": 100 * n, "clicks": 5 * n, "ctr": .05, **place}  # noqa: E731
            if body.get("dimensions") == ["date"]:
                return {"rows": [row([d], 1) for d in days]}
            if body.get("dimensions") == ["page"]:
                return {"rows": [row([article_url(i, k)], 1) for k in range(ARTICLES)]}
            return {"rows": [row([], len(days))]}
        if path.endswith(":runReport"):
            days = days_between(body["dateRanges"][0]["startDate"], body["dateRanges"][0]["endDate"])
            if body.get("dimensions"):
                return {"rows": [{"dimensionValues": [{"value": d.replace("-", "")}],
                                  "metricValues": [{"value": "20"}, {"value": "15"}]} for d in days]}
            return {"rows": [{"metricValues": [{"value": str(20 * len(days))}, {"value": str(15 * len(days))}]}]}
        return None

    def site(self, url):
        from echo_api.site_probe import Response

        self.spend("site")
        parts = urllib.parse.urlsplit(url)
        origin, i = f"https://{parts.hostname}", int(parts.hostname.split(".")[0][-3:])
        kind, status = "text/html; charset=utf-8", 200
        if parts.path == "/robots.txt":
            kind, body = "text/plain", f"User-agent: *\nSitemap: {origin}/sitemap.xml\n"
        elif parts.path == "/sitemap.xml":
            kind = "application/xml"
            urls = [origin + "/", *(article_url(i, k) for k in range(ARTICLES))]
            body = ('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                    + "".join(f"<url><loc>{u}</loc></url>" for u in urls) + "</urlset>")
        else:
            body = "<html><head><title>Тест</title></head><body><h1>Тест</h1></body></html>"
        return Response(url, status, [("content-type", kind)], body.encode(), False, [], 10)

    def speed(self):
        self.spend("pagespeed")
        audits = {name: {"numericValue": value, "score": .9} for name, value in (
            ("largest-contentful-paint", 1800.0), ("cumulative-layout-shift", .05), ("total-blocking-time", 90.0))}
        return {"lighthouseResult": {"categories": {"performance": {"score": .8}}, "audits": audits}}


def seed(db, count, watch=0):
    """count клиентов: сайт, счетчик, Вебмастер, Search Console, GA4, живые токены и ARTICLES вышедших статей.
    watch: у стольких первых клиентов включена проверка страниц в Google. Возвращает (пользователь, клиент, метка)."""
    from echo_api import connections as conns
    from echo_api import google_oauth as go
    from echo_api.models import (
        AppUser,
        Article,
        Brief,
        Client,
        Membership,
        PageWatch,
        Publication,
        Site,
        SiteIndex,
        now,
    )
    from echo_api.yandex_oauth import Tokens

    made, year = [], int(time.time()) + 365 * 86400
    for i in range(count):
        marker = f"load-client-{i:03d}"
        user = AppUser(yandex_uid=marker, yandex_login=marker, display_name=marker)
        client = Client(name=marker, slug=marker)
        db.add_all([user, client])
        db.flush()
        site = Site(client_id=client.id, url=f"https://{host(i)}", engine="wordpress", metrika_counter_id=COUNTER + i,
                    webmaster_host_id=f"https:{host(i)}:443", wm_state="VERIFIED",
                    gsc_site_url=f"sc-domain:{host(i)}", ga4_property_id=str(PROPERTY + i))
        db.add_all([
            Membership(user_id=user.id, client_id=client.id, role="owner"),
            Brief(client_id=client.id, data={"company": marker}),
            site])
        db.flush()
        targets = [f"https://{host(i)}{path}" for path in SECTIONS] + [article_url(i, k) for k in range(ARTICLES)]
        db.add(SiteIndex(client_id=client.id, site_id=site.id, site_url=site.url, targets=targets,
                         sitemap_count=len(targets), sitemap_state="complete"))
        db.flush()
        if i < watch:
            db.add(PageWatch(client_id=client.id, enabled=True))
        conns.save_tokens(db, client.id, user.id, marker, Tokens("load-access", "load-refresh", year, SCOPES_YANDEX),
                          commit=False)
        conns.save_tokens(db, client.id, user.id, "", Tokens("load-access", "load-refresh", year, " ".join(go.SCOPES)),
                          provider=conns.GOOGLE, commit=False)
        for k in range(ARTICLES):
            text = f"<p>{marker} {k}</p>" + "<p>Проверочный абзац статьи без смысла.</p>" * 150
            sha = hashlib.sha256(text.encode()).hexdigest()
            article = Article(client_id=client.id, slug=f"statya-{k:02d}", title=f"{marker} {k:02d}", html=text,
                              html_sha256=sha, content_sha256=sha, approved_sha256=sha, status="approved",
                              merge_sha="a" * 40)
            db.add(article)
            db.flush()
            db.add(Publication(client_id=client.id, article_id=article.id, channel="site", status="published",
                               idempotency_key=f"load-{client.id}-{article.id}", url=article_url(i, k),
                               published_at=now() - timedelta(days=60 - k)))
        made.append((user.id, str(client.id), marker))
    return made
