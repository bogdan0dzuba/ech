"""Сбор Яндекс Метрики клиентов (Issue #35): чтение счетчика и целей, ежедневный сбор в site_metric.

Яндекс не вызывается: YandexApi получает поддельную функцию запроса (World), которая отвечает по счетчикам и
токенам-владельцам, как это делала бы Метрика (чужой токен получает 403)."""
import json
import logging
import threading
import uuid
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from helpers import ORIGIN, sign_in
from sqlalchemy import select

from echo_api import connections as conn_svc
from echo_api import crypto, lead_goals, metrika_collect
from echo_api import site_health as sh
from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.models import Client, Connection, Site, SiteMetric, now
from echo_api.yandex_api import METRIKA_MAX_METRICS, METRIKA_NO_ROBOTS, ApiError, YandexApi, _http_call, _retry_after

H = {"Origin": ORIGIN}
FAR = 9999999999


class World:
    """Поддельная Метрика: счетчики с токеном-владельцем. calls: (токен, путь, параметры). fail: (счетчик, вид) ->
    (статус, тело) или исключение, которое надо поднять (вид: counter, goals, stat)."""

    def __init__(self):
        self.counters = {}
        self.calls = []
        self.fail = {}
        self.gate = None  # (event входа, event выхода): остановить запрос на время теста гонки

    def add(self, counter, token, goals=(), visits=100, reaches=None, sampled=False, human=None, table=None,
            table_page=None, table_totals=None, table_sampled=False, drop_undefined=False, pages=None,
            pages_page=None, pages_totals=None, pages_sampled=False, pages_dup=False, views=None, engine=None,
            utm=None):
        """human: визиты без роботов (ответ на запрос с фильтром); по умолчанию столько же, сколько всех визитов.
        table: строки отчета с группировками (Issue #613): (день, источник, ссылающаяся страница, визиты, {цель:
        достижения}); по умолчанию строк нет. table_page: строк на страницу (по умолчанию limit запроса);
        table_totals: подменить итоги отчета; table_sampled: отчет по выборке; drop_undefined: True как у Метрики без
        параметра include_undefined=true строки с неопределенной ПЕРВОЙ группировкой в ответ не попадают, а итог
        их содержит; "always" не отдает их и с параметром. pages: строки отчета по странице входа (решение 872):
        (день, источник, адрес страницы входа или None, визиты, {цель: достижения}); pages_page, pages_totals,
        pages_sampled как у table; pages_dup: страница отчета повторяет последнюю строку прежней. Отказ отчета
        страниц задается видом «pages» в fail. views: строки отчета просмотров (решение 1042): (день, адрес,
        просмотры); по умолчанию каждая строка pages с адресом это столько же просмотров ее страницы. Отказ отчета
        просмотров задается видом «views» в fail. engine и utm: функция строки table -> поисковая система и метка
        ссылки в уточняющих отчетах (Issue #793); по умолчанию система по адресу страницы, меток нет."""
        self.counters[counter] = {"token": token, "goals": list(goals), "visits": visits, "sampled": sampled,
                                  "human": visits if human is None else human,
                                  "reaches": reaches if reaches is not None else {g: 1 for g in goals},
                                  "table": list(table or []), "table_page": table_page,
                                  "table_totals": table_totals, "table_sampled": table_sampled,
                                  "drop_undefined": drop_undefined, "pages": list(pages or []),
                                  "pages_page": pages_page, "pages_totals": pages_totals,
                                  "pages_sampled": pages_sampled, "pages_dup": pages_dup,
                                  "views": None if views is None else list(views),
                                  "engine": engine or self.engine_of, "utm": utm or (lambda row: None)}

    @staticmethod
    def engine_of(row):
        """Поисковая система перехода из поиска, как ее назвала бы Метрика по адресу страницы (id из справочника)."""
        if row[1] != "organic" or not row[2]:
            return None
        return next((name for name in ("yandex", "google") if name in row[2]), "other")

    def request(self, method, url, headers, body=None):
        assert method == "GET" and body is None  # только чтение: ничего не создаем и не меняем
        token = headers["Authorization"].removeprefix("OAuth ")
        parts = urlsplit(url)
        params = {k: v[0] for k, v in parse_qs(parts.query).items()}
        self.calls.append((token, parts.path, params))
        if self.gate:
            self.gate[0].set()
            self.gate[1].wait(10)
        if parts.path.startswith("/stat/v1/data") and params.get("dimensions", "").startswith("ym:pv:"):
            kind, cid = "views", int(params["ids"])
        elif parts.path.startswith("/stat/v1/data") and params.get("dimensions", "").startswith(
                ("ym:s:startURL", "ym:s:lastTrafficSource,ym:s:date")):
            kind, cid = "pages", int(params["ids"])
        elif parts.path.startswith("/stat/v1/data") and "dimensions" in params:
            kind, cid = "table", int(params["ids"])
        elif parts.path.startswith("/stat/v1/data"):
            kind, cid = ("statf" if "filters" in params else "stat"), int(params["ids"])
        else:
            tail = parts.path.split("/counter/")[1].split("/")
            kind, cid = ("goals" if tail[1:] == ["goals"] else "counter"), int(tail[0])
        bad = (self.fail.get((cid, kind)) or (self.fail.get((cid, "stat")) if kind == "statf" else None)
               or self.fail.get((cid, "*")))
        if isinstance(bad, Exception):
            raise bad
        if bad:
            return bad
        c = self.counters.get(cid)
        if c is None:
            return 404, {}
        if c["token"] != token:
            return 403, {}
        if kind == "counter":
            return 200, {"counter": {"id": cid, "name": "Счетчик", "site2": {"site": "example.ru"}}}
        if kind == "goals":
            return 200, {"goals": [g if isinstance(g, dict) else {"id": g, "name": "g%d" % g, "type": "action"}
                                   for g in c["goals"]]}
        if kind == "table":
            return 200, self.table(c, params)
        if kind == "pages":
            return 200, self.pages(c, params)
        if kind == "views":
            return 200, self.views(c, params)
        values = []
        for m in params["metrics"].split(","):
            if m == "ym:s:visits":
                assert params.get("filters", "ym:s:isRobot=='No'") == "ym:s:isRobot=='No'"  # другого фильтра нет
                values.append(c["human"] if "filters" in params else c["visits"])
            else:
                values.append(c["reaches"][int(m[len("ym:s:goal"):-len("reaches")])])
        return 200, {"query": {}, "data": [{"dimensions": [], "metrics": values}], "totals": values,
                     "sampled": c["sampled"]}

    def table(self, c, params):
        """Ответ отчета с группировками по строкам table: только дни периода, без роботов (фильтр обязателен)."""
        assert params["filters"] == METRIKA_NO_ROBOTS and params["accuracy"] == "full"
        by_referer = params["dimensions"] == "ym:s:referer,ym:s:date,ym:s:lastTrafficSource"
        extra = {"ym:s:lastSearchEngineRoot,ym:s:date,ym:s:lastTrafficSource": "engine",
                 "ym:s:lastUTMSource,ym:s:date,ym:s:lastTrafficSource": "utm"}.get(params["dimensions"])  # Issue #793
        paged = params["dimensions"] == "ym:s:referer,ym:s:date,ym:s:lastTrafficSource,ym:s:lastUTMSource"
        # отчет и основа (Issue #759)
        assert by_referer or extra or paged or params["dimensions"] == "ym:s:date,ym:s:lastTrafficSource"
        d1, d2 = date.fromisoformat(params["date1"]), date.fromisoformat(params["date2"])
        names = params["metrics"].split(",")
        rows = []
        for day, source, referer, visits, reaches in c["table"]:
            if not d1 <= day <= d2:
                continue
            values = [float(visits)] + [float(reaches.get(int(m[len("ym:s:goal"):-len("reaches")]), 0))
                                        for m in names[1:]]
            src = {"id": source, "name": "Источник %s" % source}
            if paged:  # строки, где есть и страница, и метка
                mark = c["utm"]((day, source, referer, visits, reaches))
                if not referer or mark is None:
                    continue
                dims = [{"name": referer, "id": None}, {"name": day.isoformat()}, src, {"name": mark, "id": None}]
            elif extra:
                name = c[extra]((day, source, referer, visits, reaches))
                dims = [{"name": name, "id": None}, {"name": day.isoformat()}, src]
            else:
                dims = ([{"name": referer, "id": None}, {"name": day.isoformat()}, src] if by_referer
                        else [{"name": day.isoformat()}, src])
            rows.append({"dimensions": dims, "metrics": values})
        if not by_referer:  # основа: строки дня и источника сложены (визиты без ссылающейся страницы внутри)
            merged = {}
            for r in rows:
                key = tuple((d.get("id"), d.get("name")) for d in r["dimensions"])
                if key in merged:
                    merged[key]["metrics"] = [a + b for a, b in zip(merged[key]["metrics"], r["metrics"], strict=True)]
                else:
                    merged[key] = r
            rows = list(merged.values())
        totals = [sum(r["metrics"][i] for r in rows) for i in range(len(names))]
        if (by_referer or extra) and c["drop_undefined"] and (c["drop_undefined"] == "always"
                                                    or params.get("include_undefined") != "true"):
            first = lambda r: r["dimensions"][0]  # noqa: E731 - include_undefined действует только на первую группировку
            rows = [r for r in rows if first(r).get("name") is not None or first(r).get("id") is not None]
        offset, limit = int(params["offset"]), int(params["limit"])
        page = c["table_page"] or limit
        return {"query": {}, "data": rows[offset - 1:offset - 1 + min(page, limit)], "total_rows": len(rows),
                "totals": (c["table_totals"] if not (by_referer or extra) else None) or totals,
                "sampled": c["table_sampled"]}

    def pages(self, c, params):
        """Отчет по странице входа и источнику визита (решение 872): строки pages за период сложены по (адрес,
        источник), без роботов, сортировка по группировкам; адрес None это строка без значения первой группировки."""
        assert params["filters"] == METRIKA_NO_ROBOTS and params["accuracy"] == "full"
        dims = params["dimensions"]
        by_day, base = "ym:s:date" in dims, dims == "ym:s:lastTrafficSource,ym:s:date"  # отчеты по дням (Issue #760)
        assert dims in ("ym:s:startURLDomain,ym:s:startURLPath,ym:s:lastTrafficSource",
                        "ym:s:startURLDomain,ym:s:startURLPath,ym:s:date,ym:s:lastTrafficSource",
                        "ym:s:lastTrafficSource,ym:s:date")
        assert params["sort"] == "-ym:s:visits," + dims
        d1, d2 = date.fromisoformat(params["date1"]), date.fromisoformat(params["date2"])
        names = params["metrics"].split(",")
        merged = {}
        for day, source, url, visits, reaches in c["pages"]:
            if not d1 <= day <= d2:
                continue
            values = [float(visits)] + [float(reaches.get(int(m[len("ym:s:goal"):-len("reaches")]), 0))
                                        for m in names[1:]]
            # как Метрика: имя сайта и путь без параметров запроса и якоря; адрес None это визит без страницы входа
            if url is None:
                host = path = None
            else:
                split = urlsplit(url if "//" in url else "//" + url)
                host, path = split.netloc, split.path or "/"
            key = (None, None, source, day) if base else (host, path, source, day if by_day else None)
            merged[key] = [a + b for a, b in zip(merged[key], values, strict=True)] if key in merged else values
        ordered = sorted(merged.items(), key=lambda kv: (-kv[1][0], kv[0][0] or "", kv[0][1] or "", kv[0][2],
                                                                  str(kv[0][3])))
        rows = []
        for (host, path, source, day), v in ordered:
            src, when = {"id": source, "name": "Источник %s" % source}, [{"name": str(day), "id": None}] * by_day
            place = [{"name": host, "id": None}, {"name": path, "id": None}]
            rows.append({"dimensions": [src, *when] if base else [*place, *when, src], "metrics": v})
        if by_day and not base and c.get("days_lost"):
            rows = [r for r in rows if r["dimensions"][0]["name"] is not None]  # Метрика не дала строк без адреса
        totals = [sum(r["metrics"][i] for r in rows) for i in range(len(names))]
        offset, limit = int(params["offset"]), int(params["limit"])
        page = c["pages_page"] or limit
        if c.get("pages_dup") and offset > 1:
            offset -= 1  # страница отчета начинается с последней строки прежней: строка повторяется
        return {"query": {}, "data": rows[offset - 1:offset - 1 + min(page, limit)], "total_rows": len(rows),
                "totals": c["pages_totals"] or totals, "sampled": c["pages_sampled"]}

    def views(self, c, params):
        """Отчет просмотров по имени сайта и пути (решение 1042): без фильтра, по убыванию просмотров."""
        dims = "ym:pv:URLDomain,ym:pv:URLPath"
        assert "filters" not in params and params["accuracy"] == "full" and "include_undefined" not in params
        assert params["dimensions"] == dims and params["metrics"] == "ym:pv:pageviews"
        assert params["sort"] == "-ym:pv:pageviews," + dims
        d1, d2 = date.fromisoformat(params["date1"]), date.fromisoformat(params["date2"])
        rows = c["views"] if c["views"] is not None else [(d, u, v) for d, _, u, v, _ in c["pages"] if u]
        merged = {}
        for day, url, n in rows:
            if d1 <= day <= d2:
                split = urlsplit(url if "//" in url else "//" + url)
                key = (split.netloc, split.path or "/")
                merged[key] = merged.get(key, 0) + n
        ordered = sorted(merged.items(), key=lambda kv: (-kv[1], kv[0]))
        data = [{"dimensions": [{"name": h, "id": None}, {"name": p, "id": None}], "metrics": [float(n)]}
                for (h, p), n in ordered]
        offset, limit = int(params["offset"]), int(params["limit"])
        return {"query": {}, "data": data[offset - 1:offset - 1 + limit], "total_rows": len(data),
                "totals": [float(sum(merged.values()))], "sampled": False}

    def api(self):
        return YandexApi(request=self.request)

    def tokens_used(self):
        return {t for t, _, _ in self.calls}


@pytest.fixture
def world():
    return World()


def make_client(db, n=1, token="TOKEN-A", counter=111, expires=FAR, url=None, picked=None, **site):
    """picked: цели-заявки клиента (Issue #603); без них число заявок не считается."""
    c = Client(name="Клиент %d" % n, slug="m%d-%s" % (n, uuid.uuid4().hex[:6]))
    db.add(c)
    db.flush()
    if counter is not False:
        db.add(Site(client_id=c.id, url=url or "https://site%d.example.ru" % n, engine="wordpress",
                    metrika_counter_id=counter, lead_goal_ids=picked, lead_goals_counter=counter if picked else None,
                    **site))
    conn_svc.save_tokens(db, c.id, None, "uid-%d" % n, y.Tokens(token, "REFRESH-" + token, expires, None))
    db.commit()
    return c.id


def collect(gw, world, cid):
    return metrika_collect.collect_client(session_factory(), gw, world.api(), cid)


def row(db, cid) -> SiteMetric | None:
    db.expire_all()
    return db.get(SiteMetric, (cid, "goals"))


def view(db, cid):
    db.expire_all()
    return next(s for s in sh.build(db, cid)["sources"] if s["key"] == "goals")


def items(src):
    return {i["key"]: i["value"] for i in src["items"]}


def nums(visits, leads=None, picked=(), robots=None):
    """Ожидаемые данные строки goals: визиты без роботов по умолчанию те же, заявки с отпечатком набора целей."""
    return {"visits": visits, "visits_no_robots": visits if robots is None else robots, "leads": leads,
            "leads_set": lead_goals.fingerprint(list(picked)) if leads is not None else None}


def shown(visits, leads, robots=None):
    """Ожидаемые значения показателей кабинета (без служебного отпечатка)."""
    return {"visits_no_robots": visits if robots is None else robots, "visits": visits, "leads": leads}


# ---- клиент Яндекса: счетчик, цели, отчет ------------------------------------------------------------------------


def api_with(answer):
    seen = []

    def request(method, url, headers, body=None):
        seen.append((method, url, headers, body))
        return answer(url) if callable(answer) else answer

    return YandexApi(request=request), seen


def test_counter_and_goals_are_read_with_get_and_metrika_read_only():
    assert "metrika:write" not in y.SCOPES and "metrika:read" in y.SCOPES  # право на запись не запрашиваем
    api, seen = api_with((200, {"counter": {"id": 7, "name": "Мой", "site": "old.ru", "site2": {"site": "new.ru"},
                                            "owner_login": "secret-login"}}))
    assert api.metrika_counter("T", "7") == {"id": 7, "name": "Мой", "site": "new.ru"}  # логин владельца не уходит
    assert seen[0][0] == "GET" and seen[0][1].endswith("/management/v1/counter/7")
    assert seen[0][2] == {"Authorization": "OAuth T"} and seen[0][3] is None
    api, seen = api_with((200, {"goals": [{"id": 5, "name": "A", "type": "action", "conditions": [], "x": 1}]}))
    assert api.metrika_goals("T", 7) == [
        {"id": 5, "name": "A", "type": "action", "source": "", "status": "", "targets": []}]
    assert seen[0][1].endswith("/management/v1/counter/7/goals")
    assert YandexApi(request=lambda *a: (200, {"goals": []})).metrika_goals("T", 7) == []


@pytest.mark.parametrize("status,code", [(401, "token_rejected"), (403, "token_rejected"), (404, "not_found"),
                                         (400, "bad_response"), (302, "bad_response")])
def test_metrika_http_statuses_map_to_codes(status, code):
    api, _ = api_with((status, {}))
    for call in (lambda: api.metrika_counter("T", 7), lambda: api.metrika_goals("T", 7),
                 lambda: api.metrika_totals("T", 7, ["ym:s:visits"], date(2026, 12, 1), date(2026, 12, 7))):
        with pytest.raises(ApiError) as e:
            call()
        assert e.value.code == code


@pytest.mark.parametrize("answer", [(200, {}), (200, {"counter": {"id": 8}}), (200, {"counter": {}}),
                                    (200, {"counter": "x"})])
def test_counter_with_other_id_or_garbage_is_bad_response(answer):
    with pytest.raises(ApiError) as e:
        api_with(answer)[0].metrika_counter("T", 7)
    assert e.value.code == "bad_response"


@pytest.mark.parametrize("answer", [(200, {}), (200, {"goals": "x"}), (200, {"goals": [{"name": "a"}]}),
                                    (200, {"goals": [{"id": "abc"}]}), (200, {"goals": [None]})])
def test_goals_without_list_or_ids_is_bad_response_not_empty(answer):
    with pytest.raises(ApiError) as e:
        api_with(answer)[0].metrika_goals("T", 7)
    assert e.value.code == "bad_response"


@pytest.mark.parametrize("bad", [0, -1, True, "7x", "", None, 10**18, 1.5])
def test_bad_counter_id_never_reaches_the_url(bad):
    api, seen = api_with((200, {}))
    with pytest.raises(ApiError) as e:
        api.metrika_counter("T", bad)
    assert e.value.code == "bad_counter" and not seen


def test_totals_url_and_parsing():
    api, seen = api_with((200, {"totals": [480.0, 9.0], "sampled": False}))
    got = api.metrika_totals("T", 7, ["ym:s:visits", "ym:s:goal5reaches"], date(2026, 12, 1), date(2026, 12, 7))
    assert got == {"values": [480.0, 9.0], "sampled": False}
    q = parse_qs(urlsplit(seen[0][1]).query)
    assert q == {"ids": ["7"], "metrics": ["ym:s:visits,ym:s:goal5reaches"], "date1": ["2026-12-01"],
                 "date2": ["2026-12-07"], "accuracy": ["full"]}
    assert urlsplit(seen[0][1]).path == "/stat/v1/data"


def test_totals_fallback_to_data_row_none_values_and_empty_rows():
    ok = {"data": [{"dimensions": [], "metrics": [3, None]}]}
    got = api_with((200, ok))[0].metrika_totals("T", 7, ["ym:s:visits", "ym:s:goal5reaches"], date(2026, 12, 1),
                                                date(2026, 12, 1))
    assert got["values"] == [3, None]  # None остается «нет данных», в ноль не превращается
    got = api_with((200, {"data": []}))[0].metrika_totals("T", 7, ["ym:s:visits"], date(2026, 12, 1), date(2026, 12, 1))
    assert got["values"] == [None]
    assert api_with((200, {"sampled": True, "totals": [1]}))[0].metrika_totals(
        "T", 7, ["ym:s:visits"], date(2026, 12, 1), date(2026, 12, 1))["sampled"] is True


@pytest.mark.parametrize("answer", [{}, {"totals": [1, 2]}, {"totals": ["1"]}, {"totals": [True]},
                                    {"totals": [float("inf")]}, {"data": [{"metrics": [1]}, {"metrics": [2]}]},
                                    {"data": "x"}])
def test_totals_garbage_is_bad_response(answer):
    with pytest.raises(ApiError) as e:
        api_with((200, answer))[0].metrika_totals("T", 7, ["ym:s:visits"], date(2026, 12, 1), date(2026, 12, 1))
    assert e.value.code == "bad_response"


@pytest.mark.parametrize("metrics,d1,d2,code", [
    (["ym:s:users"], date(2026, 12, 1), date(2026, 12, 2), "bad_metric"),
    (["ym:s:visits&x=1"], date(2026, 12, 1), date(2026, 12, 2), "bad_metric"),
    ([], date(2026, 12, 1), date(2026, 12, 2), "bad_metric"),
    (["ym:s:visits"] * 21, date(2026, 12, 1), date(2026, 12, 2), "bad_metric"),
    (["ym:s:visits"], datetime(2026, 12, 1), date(2026, 12, 2), "bad_period"),
    (["ym:s:visits"], "2026-12-01", date(2026, 12, 2), "bad_period"),
    (["ym:s:visits"], date(2026, 12, 3), date(2026, 12, 2), "bad_period"),
])
def test_totals_refuses_bad_input_without_request(metrics, d1, d2, code):
    api, seen = api_with((200, {"totals": [1]}))
    with pytest.raises(ApiError) as e:
        api.metrika_totals("T", 7, metrics, d1, d2)
    assert e.value.code == code and not seen


# ---- 429 и Retry-After: настоящий HTTP на локальном сервере ------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        retry = {"/sec": "37", "/date": (datetime.now(UTC) + timedelta(seconds=90)).strftime(
            "%a, %d %b %Y %H:%M:%S GMT"), "/junk": "soon", "/huge": "99999999", "/zero": "0"}.get(self.path)
        self.send_response(429)
        if retry is not None:
            self.send_header("Retry-After", retry)
        self.end_headers()
        self.wfile.write(json.dumps({"code": 429, "message": "Quota exceeded"}).encode())

    def log_message(self, *args):
        pass


@pytest.fixture
def local_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d" % server.server_port
    server.shutdown()
    server.server_close()


def test_429_reads_retry_after_header(local_server):
    def retry(path):
        with pytest.raises(ApiError) as e:
            _http_call("GET", local_server + path, {"Authorization": "OAuth T"})
        assert e.value.code == "rate_limited"
        return e.value.retry_after

    assert retry("/sec") == 37
    assert 80 <= retry("/date") <= 90
    assert retry("/junk") is None and retry("/none") is None  # заголовка нет или он не разобран: срок неизвестен
    assert retry("/huge") == 86400 and retry("/zero") == 1  # не меньше секунды и не больше суток


def test_retry_after_header_beats_body_and_body_is_fallback():
    body = json.dumps({"exceeded_until": (datetime.now(UTC) + timedelta(hours=1)).isoformat()}).encode()
    assert _retry_after(body, "12") == 12
    assert 3500 <= _retry_after(body) <= 3600 and 3500 <= _retry_after(body, "junk") <= 3600
    assert _retry_after(b"{}", None) is None


# ---- сбор: числа, период, здоровье сайта -------------------------------------------------------------------------


def test_collect_writes_visits_and_leads_with_both_period_edges(db, gw, world):
    cid = make_client(db, picked=[5, 6])
    world.add(111, "TOKEN-A", goals=[5, 6, 7], visits=480, reaches={5: 4, 6: 3, 7: 2}, human=450)
    before = now()
    assert collect(gw, world, cid) == "ok"
    r = row(db, cid)
    # заявки только по отмеченным целям (5 и 6): цель 7 в сумму не входит
    assert r.status == "ok" and r.data == nums(480, 7, [5, 6], robots=450) and r.subject == "111"
    first, last = metrika_collect.period(before)
    assert r.period_from == first and r.period_to == last and r.period_from < r.period_to
    assert (last - first).days == metrika_collect.PERIOD_DAYS - 1 and last < before  # день окончен, сегодня не берем
    assert before <= r.attempted_at <= r.fetched_at  # attempted_at: начало прогона, не конец
    stat = [c for c in world.calls if c[1].startswith("/stat") and "dimensions" not in c[2]]
    assert len(stat) == 2  # все визиты и заявки одним запросом, визиты без роботов вторым
    for call in stat:
        assert (call[2]["date1"], call[2]["date2"]) == (first.date().isoformat(), last.date().isoformat())
    assert stat[0][2]["metrics"] == "ym:s:visits,ym:s:goal5reaches,ym:s:goal6reaches" and "filters" not in stat[0][2]
    assert stat[1][2]["metrics"] == "ym:s:visits" and stat[1][2]["filters"] == "ym:s:isRobot=='No'"
    src = view(db, cid)
    assert src["status"] == "ok" and items(src) == shown(480, 7, robots=450)
    assert src["period"]["from"] and src["period"]["to"] and src["observed_at"]


def test_cabinet_shows_collected_numbers_over_http(web, db, gw, world):
    sign_in(web)
    cid = db.scalar(select(Connection.client_id))
    db.add(Site(client_id=cid, url="https://example.ru", engine="wordpress", metrika_counter_id=555,
                lead_goal_ids=[1], lead_goals_counter=555))
    db.commit()
    world.add(555, "SECRET-ACCESS-TOKEN-123", goals=[1], visits=320, reaches={1: 12})  # токен из входа (helpers.TOKEN)
    assert collect(gw, world, cid) == "ok"
    body = web.get("/api/site/health").json()
    goals = next(s for s in body["sources"] if s["key"] == "goals")
    assert goals["status"] == "ok" and goals["origin"] == "Яндекс Метрика"
    assert {i["key"]: i["value"] for i in goals["items"]} == shown(320, 12)
    assert not any("leads_set" in i["key"] or "goal_reaches" in i["key"] for i in goals["items"])  # служебное не идет
    assert goals["period"]["from"] < goals["period"]["to"]


def test_no_chosen_goals_means_leads_not_chosen_not_sum_and_not_zero(db, gw, world):
    cid = make_client(db)  # цели-заявки не выбраны, хотя в счетчике есть цели с достижениями
    world.add(111, "TOKEN-A", goals=[1, 2], visits=50, reaches={1: 8, 2: 9})
    assert collect(gw, world, cid) == "ok"
    assert row(db, cid).data == nums(50, None)
    src = view(db, cid)
    assert items(src) == shown(50, None)  # не сумма всех целей (17) и не ноль
    lead = next(i for i in src["items"] if i["key"] == "leads")
    assert lead["value"] is None and lead["text"] == sh.LEADS_NOT_CHOSEN
    # список целей прочитан один раз: событие сайта (action) однозначной заявкой не считается (Issue #2005)
    assert len([c for c in world.calls if c[1].endswith("/goals")]) == 1
    assert not any("reaches" in c[2].get("metrics", "") for c in world.calls)  # и достижения целей не запрашиваем


def test_chosen_goals_of_empty_counter_have_no_data(db, gw, world):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[], visits=50)
    assert collect(gw, world, cid) == "ok"
    assert row(db, cid).data == nums(50, None)
    lead = next(i for i in view(db, cid)["items"] if i["key"] == "leads")
    assert lead["value"] is None and lead["text"] == sh.LEADS_NO_DATA


def test_chosen_goal_removed_from_counter_gives_no_partial_sum(db, gw, world):
    cid = make_client(db, picked=[1, 2])
    world.add(111, "TOKEN-A", goals=[1], visits=60, reaches={1: 5})  # цель 2 удалили в Метрике
    assert collect(gw, world, cid) == "ok"
    assert row(db, cid).data == nums(60, None)  # заявки по одной цели из двух не выдаем за итог
    assert items(view(db, cid)) == shown(60, None)
    assert not any("reaches" in c[2].get("metrics", "") for c in world.calls)


def test_repeated_goal_id_is_not_counted_twice(db, gw, world):
    cid = make_client(db, picked=[5, 6])
    world.add(111, "TOKEN-A", goals=[5, 5, 6], visits=10, reaches={5: 4, 6: 3})
    assert collect(gw, world, cid) == "ok"
    assert row(db, cid).data == nums(10, 7, [5, 6])
    first = next(c for c in world.calls if c[1].startswith("/stat") and "dimensions" not in c[2])
    assert first[2]["metrics"] == "ym:s:visits,ym:s:goal5reaches,ym:s:goal6reaches"
    assert lead_goals.normalize([5, "5", 6, 5]) == [5, 6]


def test_max_chosen_goals_fit_one_report_request(db, gw, world):
    goals = list(range(1, lead_goals.MAX_CHOSEN + 1))
    cid = make_client(db, picked=goals)
    world.add(111, "TOKEN-A", goals=goals + [99], visits=1000, reaches={g: g for g in goals + [99]})
    assert collect(gw, world, cid) == "ok"
    stat = [c for c in world.calls if c[1].startswith("/stat") and "dimensions" not in c[2] and "filters" not in c[2]]
    assert [len(c[2]["metrics"].split(",")) for c in stat] == [20]  # visits плюс 19 целей: один запрос
    assert row(db, cid).data == nums(1000, sum(goals), goals)
    assert lead_goals.MAX_CHOSEN + 1 == METRIKA_MAX_METRICS
    assert lead_goals.normalize(list(range(1, lead_goals.MAX_CHOSEN + 2))) is None  # больше предела не принимается


def test_robot_filter_rejected_by_metrika_keeps_the_other_numbers(db, gw, world):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], visits=70, reaches={1: 3})
    world.fail[(111, "statf")] = (400, {})  # Метрика не знает измерения isRobot: числа без роботов нет
    assert collect(gw, world, cid) == "ok"
    r = row(db, cid)
    assert r.status == "ok" and r.data == {"visits": 70, "visits_no_robots": None, "leads": 3,
                                           "leads_set": lead_goals.fingerprint([1])}
    assert items(view(db, cid)) == {"visits_no_robots": None, "visits": 70, "leads": 3}  # «нет данных», не ноль и не 70


@pytest.mark.parametrize("failure,outcome", [
    ((401, {}), "token_rejected"), ((404, {}), "not_found"), (ApiError("unavailable"), "unavailable"),
    (ApiError("rate_limited", 30), "rate_limited"),
])
def test_robot_filter_failures_other_than_rejection_fail_the_run(db, gw, world, failure, outcome):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], visits=70, reaches={1: 3})
    world.fail[(111, "statf")] = failure
    assert collect(gw, world, cid) == outcome  # недоступность не прячем за «нет данных без роботов»
    assert row(db, cid).status == "error"


def test_sampled_robot_free_answer_is_not_presented_as_exact(db, gw, world):
    cid = make_client(db)
    world.add(111, "TOKEN-A", visits=70)
    real = world.request

    def request(method, url, headers, body=None):
        status, data = real(method, url, headers, body)
        if "filters" in url and status == 200:
            data = dict(data, sampled=True)
        return status, data

    world.request = request
    # итоги записаны, а отчет с группировками тоже по выборке: разрез не принят, причина видна (Issue #759)
    assert collect(gw, world, cid) == "sources_sampled"
    assert row(db, cid).data == nums(70, None, robots=None) | {"visits_no_robots": None}


def test_api_accepts_only_known_report_filter():
    api, seen = api_with((200, {"totals": [5], "sampled": False}))
    assert api.metrika_totals("T", 7, ["ym:s:visits"], date(2026, 12, 1), date(2026, 12, 2),
                              filters=METRIKA_NO_ROBOTS)["values"] == [5]
    assert parse_qs(urlsplit(seen[0][1]).query)["filters"] == ["ym:s:isRobot=='No'"]
    api.metrika_totals("T", 7, ["ym:s:visits"], date(2026, 12, 1), date(2026, 12, 2))
    assert "filters" not in parse_qs(urlsplit(seen[1][1]).query)  # без фильтра запрос прежний
    for bad in ("ym:s:isRobot=='Yes'", "", "ym:s:visits>0"):
        with pytest.raises(ApiError) as e:
            api.metrika_totals("T", 7, ["ym:s:visits"], date(2026, 12, 1), date(2026, 12, 2), filters=bad)
        assert e.value.code == "bad_filter"
    assert len(seen) == 2  # чужой фильтр до сети не доходит


def test_window_without_visits_is_no_rows_not_zero_and_missing_numbers_are_not_numbers(db, gw, world):
    # решение 876: итог 0 визитов за окно это «Метрика визитов не зафиксировала» (строк отчета нет; счетчик новый или
    # его кода нет на сайте), а не ноль трафика: отметка проверки no_rows без чисел, на экране своя причина
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], visits=0, reaches={1: 0})
    assert collect(gw, world, cid) == "no_visits"
    r = row(db, cid)
    assert (r.status, r.error, r.data) == ("error", "no_rows", None)
    v = view(db, cid)
    assert (v["status"], v["reason"], v["items"], v["observed_at"]) == ("no_data", "metrika_no_visits", [], None)
    assert v["note"].startswith("Проверено: ")
    other = make_client(db, 2, "TOKEN-B", 222)
    world.add(222, "TOKEN-B", goals=[1])
    world.fail[(222, "stat")] = (200, {"data": []})  # Метрика строк не дала: чисел нет совсем
    assert collect(gw, world, other) == "bad_numbers"
    r = row(db, other)
    assert r.status == "error" and r.error == "bad_response" and not r.data


def test_sampled_numbers_are_not_presented_as_exact(db, gw, world):
    cid = make_client(db)
    world.add(111, "TOKEN-A", goals=[1], sampled=True)
    assert collect(gw, world, cid) == "bad_response"
    r = row(db, cid)
    assert r.status == "error" and r.error == "bad_response" and not r.data
    assert view(db, cid)["status"] == "error" and view(db, cid)["items"] == []


# ---- сбои Яндекса: прежние числа остаются, ноль не появляется ----------------------------------------------------


@pytest.mark.parametrize("failure,outcome,code", [
    ((401, {}), "token_rejected", "token_rejected"),
    ((403, {}), "token_rejected", "token_rejected"),
    ((404, {}), "not_found", "not_found"),
    ((400, {}), "bad_response", "bad_response"),
    (ApiError("unavailable"), "unavailable", "yandex_unavailable"),
    (ApiError("rate_limited", 30), "rate_limited", "rate_limited"),
])
@pytest.mark.parametrize("kind", ["counter", "goals", "stat"])
def test_failure_keeps_previous_numbers_and_date(db, gw, world, failure, outcome, code, kind):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], visits=77, reaches={1: 5})
    assert collect(gw, world, cid) == "ok"
    fetched = row(db, cid).fetched_at
    world.fail[(111, kind)] = failure
    assert collect(gw, world, cid) == outcome
    r = row(db, cid)
    assert r.status == "error" and r.error == code and r.data == nums(77, 5, [1])
    assert r.fetched_at == fetched and r.attempted_at > fetched  # дата данных прежняя, попытка новая
    src = view(db, cid)
    assert src["status"] == "error" and src["reason"] == code and items(src) == shown(77, 5)


def test_failure_without_previous_numbers_shows_no_data_and_no_zero(db, gw, world):
    cid = make_client(db)
    world.add(111, "TOKEN-A", goals=[1])
    world.fail[(111, "*")] = (403, {})
    assert collect(gw, world, cid) == "token_rejected"
    src = view(db, cid)
    assert src["status"] == "error" and src["items"] == [] and src["observed_at"] is None


def test_rate_limit_skips_client_without_retry_and_does_not_block_others(db, gw, world):
    a = make_client(db, 1, "TOKEN-A", 111)
    b = make_client(db, 2, "TOKEN-B", 222, picked=[1])
    world.add(111, "TOKEN-A", goals=[1])
    world.add(222, "TOKEN-B", goals=[1], visits=9, reaches={1: 2})
    world.fail[(111, "*")] = ApiError("rate_limited", 120)
    counts = metrika_collect.run(session_factory(), gw, world.api())
    assert counts == Counter(rate_limited=1, ok=1)
    assert len([c for c in world.calls if c[0] == "TOKEN-A"]) == 1  # после 429 повторов и ожидания нет
    assert row(db, a).error == "rate_limited" and row(db, b).data == nums(9, 2, [1])
    assert conn_svc.get(db, a).status == "active"  # статус подключения сбором не меняется


# ---- изоляция клиентов и токены ----------------------------------------------------------------------------------


def test_clients_are_isolated_each_uses_own_token_counter_and_row(db, gw, world):
    a = make_client(db, 1, "TOKEN-A", 111, picked=[1])
    b = make_client(db, 2, "TOKEN-B", 222, picked=[2, 3])
    world.add(111, "TOKEN-A", goals=[1], visits=10, reaches={1: 1})
    world.add(222, "TOKEN-B", goals=[2, 3], visits=20, reaches={2: 4, 3: 5})
    counts = metrika_collect.run(session_factory(), gw, world.api())
    assert counts == Counter(ok=2)
    owner = {"TOKEN-A": "111", "TOKEN-B": "222"}
    for token, path, params in world.calls:  # каждый токен ходил только к счетчику своего клиента
        assert (params.get("ids") or path.split("/counter/")[1].split("/")[0]) == owner[token]
    assert row(db, a).data == nums(10, 1, [1]) and row(db, b).data == nums(20, 9, [2, 3])
    assert {r.client_id: r.subject for r in db.scalars(select(SiteMetric))} == {a: "111", b: "222"}
    assert world.tokens_used() == {"TOKEN-A", "TOKEN-B"}  # ни одного чужого или общего токена (World дал бы 403)
    assert items(view(db, a)) == shown(10, 1)


def test_token_comes_only_from_the_clients_connection_and_is_refreshed_there(db, gw, world):
    cid = make_client(db, 1, "TOKEN-OLD", 111, expires=1)  # просрочен: обновление через шлюз клиента
    world.add(111, "NEW-ACCESS-TOKEN", goals=[1])  # шлюз выдает NEW-ACCESS-TOKEN
    assert collect(gw, world, cid) == "ok" and gw.refreshed == 1
    assert world.tokens_used() == {"NEW-ACCESS-TOKEN"}
    c = conn_svc.get(db, cid)
    assert crypto.decrypt(c.access_token_enc, cid, "yandex", "access") == "NEW-ACCESS-TOKEN"


def test_other_clients_counter_is_refused_by_metrika_and_recorded_as_rejected(db, gw, world):
    a = make_client(db, 1, "TOKEN-A", 222)  # клиент A выбрал счетчик клиента B
    world.add(222, "TOKEN-B", goals=[1])
    assert collect(gw, world, a) == "token_rejected"
    assert row(db, a).error == "token_rejected" and not row(db, a).data


def test_nothing_is_called_without_counter_connection_or_with_needs_action(db, gw, world):
    no_site = make_client(db, 1, counter=False)
    no_counter = make_client(db, 2, counter=None)
    revoked = make_client(db, 3, "TOKEN-R", 333)
    conn_svc.revoke(db, revoked)
    action = make_client(db, 4, "TOKEN-N", 444)
    db.execute(Connection.__table__.update().where(Connection.client_id == action).values(
        status="needs_action", reason="scopes_missing"))
    db.commit()
    world.add(333, "TOKEN-R")
    world.add(444, "TOKEN-N")
    assert metrika_collect.due_clients(session_factory()) == []
    assert collect(gw, world, no_site) == "no_counter" and collect(gw, world, no_counter) == "no_counter"
    assert collect(gw, world, revoked) == "not_connected" and collect(gw, world, action) == "needs_action"
    assert world.calls == [] and db.scalar(select(SiteMetric.client_id).limit(1)) is None


def test_rejected_refresh_marks_needs_action_through_connections_and_calls_nothing(db, gw, world):
    cid = make_client(db, 1, "TOKEN-OLD", 111, expires=1)

    def refuse(refresh):
        raise y.OAuthRejected("invalid_grant")

    gw.refresh = refuse
    world.add(111, "TOKEN-OLD", goals=[1])
    assert collect(gw, world, cid) == "needs_action"
    assert conn_svc.get(db, cid).status == "needs_action" and world.calls == []


def test_unreadable_token_is_recorded_and_missing_key_stops_the_run(db, gw, world, monkeypatch):
    a = make_client(db, 1, "TOKEN-A", 111)
    make_client(db, 2, "TOKEN-B", 222)
    world.add(111, "TOKEN-A")
    monkeypatch.setenv("TOKEN_ENC_KEY", "B" * 43)  # другой ключ: токен не расшифровывается
    assert collect(gw, world, a) == "unreadable" and row(db, a).error == "error" and world.calls == []
    monkeypatch.delenv("TOKEN_ENC_KEY")
    counts = metrika_collect.run(session_factory(), gw, world.api())
    assert counts == Counter(key_unavailable=1) and world.calls == []


def test_unexpected_error_of_one_client_does_not_stop_the_others(db, gw, world):
    a = make_client(db, 1, "TOKEN-A", 111)
    b = make_client(db, 2, "TOKEN-B", 222, picked=[1])
    world.add(111, "TOKEN-A", goals=[1])
    world.add(222, "TOKEN-B", goals=[1], visits=3, reaches={1: 1})
    world.fail[(111, "*")] = RuntimeError("наша ошибка")
    counts = metrika_collect.run(session_factory(), gw, world.api())
    assert counts == Counter(error=1, ok=1)
    assert row(db, a).status == "error" and row(db, a).error == "error"
    assert row(db, b).data == nums(3, 1, [1])


def test_failure_of_goals_source_does_not_touch_other_sources(db, gw, world):
    cid = make_client(db)
    world.add(111, "TOKEN-A", goals=[1])
    assert sh.record(db, cid, "indexing", "x", {"articles_published": 3}, fetched_at=now())
    world.fail[(111, "*")] = (403, {})
    collect(gw, world, cid)
    assert db.get(SiteMetric, (cid, "indexing")).status == "ok"  # чужой источник не тронут
    keys = {s["key"]: s["status"] for s in sh.build(db, cid)["sources"]}
    assert keys["goals"] == "error" and keys["search"] == "no_data" and keys["speed"] == "no_data"


# ---- блокировка и порядок записи ---------------------------------------------------------------------------------


def test_lock_blocks_second_run_of_same_client_and_source_only(db, gw, world):
    a = make_client(db, 1, "TOKEN-A", 111)
    b = make_client(db, 2, "TOKEN-B", 222)
    world.add(111, "TOKEN-A", goals=[1])
    world.add(222, "TOKEN-B", goals=[1])
    engine = session_factory().kw["bind"]
    with metrika_collect.source_lock(engine, a, "goals") as got:
        assert got
        assert collect(gw, world, a) == "busy" and world.calls == []  # тот же клиент и источник: пропуск
        assert collect(gw, world, b) == "ok"  # другой клиент не задет
        with metrika_collect.source_lock(engine, a, "search") as other:
            assert other  # другой источник того же клиента не задет
    assert collect(gw, world, a) == "ok"  # блокировка снята


def test_two_concurrent_runs_of_one_client_do_not_overlap(db, gw, world):
    a = make_client(db)
    world.add(111, "TOKEN-A", goals=[1])
    entered, release = threading.Event(), threading.Event()
    world.gate = (entered, release)
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("first", collect(gw, world, a)))
    t.start()
    assert entered.wait(10)  # первый прогон внутри запроса к Метрике, блокировка держится
    second = collect(gw, world, a)
    release.set()
    t.join(10)
    assert second == "busy" and result["first"] == "ok"
    assert len([c for c in world.calls if c[1].startswith("/management/v1/counter/111") and "goals" not in c[1]]) == 1


def test_lock_released_after_exception(db, gw, world):
    a = make_client(db)
    engine = session_factory().kw["bind"]
    with pytest.raises(RuntimeError), metrika_collect.source_lock(engine, a, "goals"):
        raise RuntimeError("x")
    with metrika_collect.source_lock(engine, a, "goals") as got:
        assert got


def test_record_gets_attempted_at_and_session_is_committed(db, gw, world, monkeypatch):
    cid = make_client(db)
    world.add(111, "TOKEN-A", goals=[1])
    seen = {}
    real = sh.record

    def spy(session, *args, **kw):
        seen.update(kw)
        seen["before"] = now()
        return real(session, *args, **kw)

    monkeypatch.setattr(sh, "record", spy)
    assert collect(gw, world, cid) == "ok"
    assert seen["attempted_at"] is not None and seen["attempted_at"] <= seen["fetched_at"] <= seen["before"]
    with session_factory()() as other:  # другая сессия видит запись: commit сделан
        assert other.get(SiteMetric, (cid, "goals")).status == "ok"


def test_older_run_does_not_overwrite_a_newer_row(db, gw, world, monkeypatch):
    cid = make_client(db)
    world.add(111, "TOKEN-A", goals=[1], visits=1, reaches={1: 1})
    future = now() + timedelta(seconds=60)
    sh.record(db, cid, "goals", "111", {"visits": 999}, now() - timedelta(days=7),
              now() - timedelta(days=1), fetched_at=future - timedelta(seconds=1), attempted_at=future - timedelta(
                  seconds=2))
    assert collect(gw, world, cid) == "superseded"
    assert row(db, cid).data == {"visits": 999}
    world.fail[(111, "*")] = (403, {})
    assert collect(gw, world, cid) == "token_rejected"  # запись сбоя тоже старее: отброшена, строка не затерта
    assert row(db, cid).status == "ok"


# ---- токены не в журналах и не в базе ----------------------------------------------------------------------------


def test_tokens_never_reach_logs_output_or_database(db, gw, world, caplog, capsys):
    secret = "SECRET-TOKEN-ZZZ-9981"
    a = make_client(db, 1, secret, 111)
    b = make_client(db, 2, secret + "B", 222)
    world.add(111, secret, goals=[1])
    world.add(222, secret + "B", goals=[1])
    world.fail[(222, "stat")] = ApiError("rate_limited", 5)
    caplog.set_level(logging.DEBUG)
    metrika_collect.run(session_factory(), gw, world.api())
    world.fail[(111, "*")] = RuntimeError("Authorization: OAuth " + secret)  # текст исключения в журнал не попадает
    metrika_collect.run(session_factory(), gw, world.api())
    out = capsys.readouterr()
    logs = caplog.text + out.out + out.err
    assert secret not in logs and "REFRESH-" not in logs and "Authorization" not in logs
    for r in db.scalars(select(SiteMetric)):
        assert secret not in json.dumps([r.data, r.error, r.subject], default=str)
    assert {a, b} == {r.client_id for r in db.scalars(select(SiteMetric))}


def test_main_exit_code_and_summary(db, monkeypatch, capsys):
    monkeypatch.setattr(metrika_collect, "run", lambda *a: Counter(ok=2, rate_limited=1))
    assert metrika_collect.main() == 0 and "ok=2, rate_limited=1" in capsys.readouterr().out
    monkeypatch.setattr(metrika_collect, "run", lambda *a: Counter(error=1))
    assert metrika_collect.main() == 1
    monkeypatch.setattr(metrika_collect, "run", lambda *a: Counter(key_unavailable=1))
    assert metrika_collect.main() == 1
    monkeypatch.setattr(metrika_collect, "run", lambda *a: Counter(unreadable=3))
    assert metrika_collect.main() == 1  # ключ шифрования не подходит ко всем токенам
    monkeypatch.setattr(metrika_collect, "run", lambda *a: Counter())
    assert metrika_collect.main() == 0 and "клиентов нет" in capsys.readouterr().out


def test_period_window_is_pinned_to_28_days_with_3_day_gap():
    """Окно закреплено числами раздела 7 SEO-INTEGRATIONS (28 суток, отступ 3), а не константами модуля."""
    first, last = metrika_collect.period(datetime(2026, 12, 15, 9, 0, tzinfo=UTC))
    assert first.isoformat() == "2026-11-15T00:00:00+03:00"
    assert last.isoformat() == "2026-12-12T23:59:59+03:00"


# ---- Issue #523: предел времени на клиента (решение 119) ----------------------------------------------------------


class SlowClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def slow_world(world, clock, seconds):
    """Каждый запрос к Метрике «занимает» seconds по часам теста."""
    real = world.request

    def request(*a, **k):
        clock.t += seconds
        return real(*a, **k)

    world.request = request


def test_slow_client_stops_between_requests_at_the_limit_and_keeps_old_numbers(db, gw, world):
    from echo_api import collect_budget as cb

    cid = make_client(db, picked=[1, 2, 3])
    world.add(111, "TOKEN-A", goals=range(1, 46), visits=100)
    assert collect(gw, world, cid) == "ok"
    good = row(db, cid)
    keep = (dict(good.data), good.fetched_at)
    world.calls.clear()
    clock = SlowClock()
    slow_world(world, clock, 100)
    out = metrika_collect.collect_client(session_factory(), gw, world.api(), cid, cb.Budget(240, clock=clock))
    assert out == "client_timeout"
    after = row(db, cid)
    assert (after.status, after.error) == ("error", "timeout") and (dict(after.data), after.fetched_at) == keep
    assert len(world.calls) == 3  # счетчик, цели и отчет; запрос визитов без роботов не начат
    assert view(db, cid)["status"] == "error" and view(db, cid)["reason"] == "timeout"


@pytest.mark.parametrize("limit,calls", [(50, 1), (150, 2), (250, 3)])
def test_every_request_of_one_run_checks_the_client_time_first(db, gw, world, limit, calls):
    """Каждый из четырех запросов (счетчик, цели, отчет, визиты без роботов) начинается только если время клиента не
    вышло: при пределе 50, 150 и 250 секунд (запрос «занимает» 100) прогон останавливается перед вторым, третьим и
    четвертым запросом."""
    from echo_api import collect_budget as cb

    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], visits=10, reaches={1: 1})
    clock = SlowClock()
    slow_world(world, clock, 100)
    out = metrika_collect.collect_client(session_factory(), gw, world.api(), cid, cb.Budget(limit, clock=clock))
    assert out == "client_timeout" and len(world.calls) == calls


def test_run_gives_every_client_its_own_limit_and_keeps_going(db, gw, world, monkeypatch):
    from echo_api import collect_budget as cb

    a, b = make_client(db, 1, "TOKEN-A", 111, picked=[1, 2, 3]), make_client(db, 2, "TOKEN-B", 222)
    world.add(111, "TOKEN-A", goals=range(1, 46))
    world.add(222, "TOKEN-B", goals=[1])
    clock = SlowClock()
    monkeypatch.setattr(metrika_collect, "Budget",
                        lambda limit, hard_stop=None: cb.Budget(limit, hard_stop, clock=clock))
    real = world.request

    def request(method, url, headers, body=None):
        if "TOKEN-A" in headers["Authorization"]:
            clock.t += 100  # у первого клиента запросы медленные, у второго мгновенные
        return real(method, url, headers, body)

    world.request = request
    counts = metrika_collect.run(session_factory(), gw, world.api())
    assert counts["client_timeout"] == 1 and counts["ok"] == 1 and metrika_collect.failed(counts)
    assert {row(db, a).error, row(db, b).error} == {"timeout", None}
    assert row(db, b).status == "ok"


def test_run_with_service_deadline_passed_starts_no_requests(db, gw, world):
    import time

    cid = make_client(db)
    world.add(111, "TOKEN-A", goals=[1])
    counts = metrika_collect.run(session_factory(), gw, world.api(), hard_stop=time.monotonic() - 1)
    assert counts["client_timeout"] == 1 and world.calls == [] and metrika_collect.failed(counts)
    assert row(db, cid).error == "timeout"  # у клиента виден сбой «не уложились», а не молчание


def test_window_without_visits_after_counted_visits_is_measured_zero_not_old_numbers(db, gw, world):
    """Приемка «сломай» PR 876, С1: у счетчика уже были визиты, а за окно их нет (код сняли с сайта). Это измеренный
    ноль (решение 149, no_visits_in_window), а не прежние 50 визитов под видом свежих."""
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], visits=50, reaches={1: 2})
    assert collect(gw, world, cid) == "ok" and row(db, cid).data["visits"] == 50
    world.add(111, "TOKEN-A", goals=[1], visits=0, reaches={1: 0})
    assert collect(gw, world, cid) == "ok"
    r = row(db, cid)
    assert r.status == "ok" and r.data["visits"] == 0 and r.data["leads"] == 0
    v = view(db, cid)
    assert v["status"] == "ok" and items(v)["visits"] == 0


def test_window_without_visits_after_old_zero_row_is_still_not_counted(db, gw, world):
    """echo-ai.tech: прежний код записал 0 визитов числом. Ноль визитом не считается: следующий сбор дает no_rows."""
    cid = make_client(db, picked=[1])
    with session_factory()() as s:
        sh.record(s, cid, "goals", "111", {"visits": 0, "visits_no_robots": 0, "leads": None},
                  period_from=now() - timedelta(days=31), period_to=now() - timedelta(days=4), fetched_at=now())
    world.add(111, "TOKEN-A", goals=[1], visits=0, reaches={1: 0})
    assert collect(gw, world, cid) == "no_visits"
    v = view(db, cid)
    assert (v["status"], v["reason"], v["items"]) == ("no_data", "metrika_no_visits", [])  # прежний 0 не показан


def test_leads_without_visits_are_a_contradiction_not_no_rows(db, gw, world):
    """Ж6 приемки «сломай»: 0 визитов и 3 заявки это противоречивый ответ, а не «визитов нет» (людей больше всех
    визитов fetch уже отбрасывает в None)."""
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], visits=0, reaches={1: 3}, human=0)
    assert collect(gw, world, cid) == "bad_numbers"
    r = row(db, cid)
    assert (r.status, r.error, r.data) == ("error", "bad_response", None)
