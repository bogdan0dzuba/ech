"""Визиты и заявки по источнику визита (Issue #613, B14.17): классификация, отчет Метрики с группировками, сбор по
дням, вкладка «Источники и заявки». Яндекс не вызывается: поддельная Метрика World из test_metrika_collect."""
import logging
import random
from collections import Counter
from datetime import date, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in, stable_text
from sqlalchemy import exc as sa_exc
from sqlalchemy import func, select, text
from test_metrika_collect import World, make_client

from echo_api import lead_goals, metrika_collect, numbers_summary
from echo_api import site_health as sh
from echo_api import traffic_sources as ts
from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import Connection, Site, SiteTrafficDay, SiteTrafficState, now
from echo_api.yandex_api import ApiError, YandexApi

H = {"Origin": ORIGIN}


@pytest.fixture
def world():
    return World()


def last_day():
    return metrika_collect.period(now())[1].date()


def collect(gw, world, cid, budget=None):
    return metrika_collect.collect_client(session_factory(), gw, world.api(), cid, budget)


def every_day(days, rows_of_day):
    """Строки отчета за days дней до последнего дня окна: rows_of_day(день) -> список строк без дня."""
    last = last_day()
    out = []
    for i in range(days):
        d = last - timedelta(days=i)
        out.extend((d, *r) for r in rows_of_day(d))
    return out


def table_calls(world):
    """Отчеты разреза по источнику; отчеты страниц сайта (решение 872) идут своим видом и сюда не входят."""
    return [c for c in world.calls if "dimensions" in c[2]
            and not c[2]["dimensions"].startswith(("ym:s:startURL", "ym:pv:", "ym:s:lastTrafficSource,"))]


def report(db, cid, days=28):
    db.expire_all()
    return ts.report(db, cid, days)


def line(body, key, part="rows"):
    return next(r for r in body[part] if r["key"] == key)


DAY_ROWS = [
    ("organic", "https://yandex.ru/", 5, {1: 1}),
    ("organic", "https://www.google.com/", 3, {}),
    ("organic", None, 1, {}),  # переход из поиска без ссылающейся страницы: другая поисковая система
    ("referral", "https://chatgpt.com/", 2, {1: 1}),
    ("referral", "https://www.perplexity.ai/search/x", 1, {}),
    ("direct", None, 4, {2: 1}),
    ("ad", "https://chatgpt.com/", 1, {}),  # реклама с сайта нейросети остается рекламой
    ("social", "https://vk.com/away.php", 1, {}),
    ("email", None, 1, {}),
]


# ---- классификация ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("source,referer,expected", [
    ("organic", "https://yandex.ru/search/?text=x", ("search_yandex", "", None)),
    ("organic", "https://ya.ru/", ("search_yandex", "", None)),
    ("organic", "https://www.google.co.uk/", ("search_google", "", None)),
    ("organic", "https://go.mail.ru/", ("search_other", "", None)),  # узнаваемая другая система: не признак
    ("organic", None, ("search_other", "", "unknown_engine")),
    ("organic", "https://gemini.google.com/app", ("ai", "gemini", None)),  # нейросеть Google это не поиск Google
    ("referral", "https://chat.openai.com/c/1", ("ai", "chatgpt", None)),
    ("referral", "HTTPS://User:pw@ChatGPT.com:443/", ("ai", "chatgpt", None)),
    ("referral", "https://chat.deepseek.com/", ("ai", "deepseek", None)),
    ("referral", "https://alice.yandex.ru/", ("ai", "alice", None)),
    ("referral", "https://chatgpt.com.evil.example/", ("links", "", None)),  # чужой домен с похожим началом
    ("referral", "https://notchatgpt.com/", ("links", "", None)),
    ("referral", "chatgpt.com", ("links", "", None)),  # не адрес страницы: домена нет
    ("ad", "https://chatgpt.com/", ("ads", "", "ai_ad")),  # правило прежнее, признак для живой сверки
    ("internal", "https://chatgpt.com/", ("other", "", None)),
    ("direct", None, ("direct", "", None)),
    ("social", "https://t.me/x", ("links", "", None)),
    ("messenger", None, ("links", "", None)),
    ("recommend", None, ("links", "", None)),
    ("email", None, ("other", "", None)),
    ("something_new", None, ("other", "", "unknown_source")),
    (None, None, ("other", "", "unknown_source")),
])
def test_classify(source, referer, expected):
    assert ts.classify(source, referer) == expected


def test_ai_domain_list_maps_only_to_known_systems_and_labels():
    assert set(ts.AI_DOMAINS.values()) <= set(ts.AI_SYSTEMS) and set(ts.AI_SYSTEMS) == set(ts.AI_LABELS)
    assert "kagi.com" not in ts.AI_DOMAINS and len(ts.AI_DOMAINS_VERSION) <= 16
    assert set(ts.BUCKETS) == set(ts.LABELS) and set(ts.TRAFFIC_SOURCES.values()) - {"search"} <= set(ts.BUCKETS)
    check = next(c for c in SiteTrafficDay.__table__.constraints if c.name == "ck_site_traffic_day_bucket")
    for bucket in ts.BUCKETS + ("total",):  # каждая группа укладывается в проверку базы
        assert "'%s'" % bucket in str(check.sqltext)


# ---- клиент Метрики: отчет с группировками ----------------------------------------------------------------------


def api_with(answer):
    seen = []

    def request(method, url, headers, body=None):
        seen.append((method, url))
        return answer

    return YandexApi(request=request), seen


def test_table_url_and_parsing():
    body = {"data": [{"dimensions": [{"name": None}, {"name": "2026-12-01"}, {"id": "organic", "name": "Поиск"}],
                      "metrics": [3.0, 1.0]}], "total_rows": 1, "totals": [3.0, 1.0], "sampled": False}
    api, seen = api_with((200, body))
    got = api.metrika_table("T", 7, ts.DIMENSIONS, ["ym:s:visits", "ym:s:goal5reaches"], date(2026, 12, 1),
                            date(2026, 12, 2), filters="ym:s:isRobot=='No'", offset=1, limit=10)
    assert got == {"rows": [{"dims": [{"id": None, "name": None}, {"id": None, "name": "2026-12-01"},
                                      {"id": "organic", "name": "Поиск"}], "values": [3.0, 1.0]}],
                   "total_rows": 1, "totals": [3.0, 1.0], "sampled": False}
    q = parse_qs(urlsplit(seen[0][1]).query)
    assert q == {"ids": ["7"], "dimensions": ["ym:s:referer,ym:s:date,ym:s:lastTrafficSource"],
                 "metrics": ["ym:s:visits,ym:s:goal5reaches"], "date1": ["2026-12-01"], "date2": ["2026-12-02"],
                 "accuracy": ["full"], "offset": ["1"], "limit": ["10"], "include_undefined": ["true"],
                 "filters": ["ym:s:isRobot=='No'"]}
    assert seen[0][0] == "GET"


@pytest.mark.parametrize("answer", [
    {}, {"data": []}, {"data": [], "total_rows": "1"}, {"data": "x", "total_rows": 1},
    {"data": [{"dimensions": [{"name": "a"}], "metrics": [1]}], "total_rows": 1},  # группировок меньше
    {"data": [{"dimensions": [{}, {}, {}], "metrics": [1, 2]}], "total_rows": 1},  # показателей больше
    {"data": [{"dimensions": [{}, {}, "x"], "metrics": [1]}], "total_rows": 1},
    {"data": [{"dimensions": [{}, {"id": True}, {}], "metrics": [1]}], "total_rows": 1},
    {"data": [{"dimensions": [{}, {}, {}], "metrics": ["1"]}], "total_rows": 1},
    {"data": [{"dimensions": [{}, {}, {}], "metrics": [float("nan")]}], "total_rows": 1},
    {"data": [], "total_rows": 0, "totals": [1, 2]},
])
def test_table_garbage_is_bad_response(answer):
    with pytest.raises(ApiError) as e:
        api_with((200, answer))[0].metrika_table("T", 7, ts.DIMENSIONS, ["ym:s:visits"], date(2026, 12, 1),
                                                 date(2026, 12, 1))
    assert e.value.code == "bad_response"


@pytest.mark.parametrize("kwargs,code", [
    ({"dimensions": ["ym:s:endURL"]}, "bad_dimension"),
    ({"dimensions": ["ym:s:date", "ym:s:date"]}, "bad_dimension"),
    ({"dimensions": []}, "bad_dimension"),
    ({"metrics": ["ym:s:users"]}, "bad_metric"),
    ({"filters": "ym:s:age=='x'"}, "bad_filter"),
    ({"offset": 0}, "bad_page"),
    ({"limit": 10_001}, "bad_page"),
    ({"limit": True}, "bad_page"),
    ({"date_to": date(2026, 11, 1)}, "bad_period"),
    # просмотры (решение 1042): группировки и показатели визитов и просмотров не смешиваются, фильтра у просмотров нет
    ({"dimensions": ["ym:pv:URLDomain", "ym:s:date"]}, "bad_dimension"),
    ({"metrics": ["ym:pv:pageviews"]}, "bad_metric"),
    ({"dimensions": ["ym:pv:URLDomain"]}, "bad_metric"),
    ({"dimensions": ["ym:pv:URLDomain"], "metrics": ["ym:pv:pageviews"], "filters": "ym:s:isRobot=='No'"},
     "bad_filter"),
    ({"dimensions": ["ym:pv:URLDomain"], "metrics": ["ym:pv:pageviews"], "sort": "visits"}, "bad_filter"),
    ({"sort": "pageviews"}, "bad_filter"),
])
def test_table_refuses_bad_input_without_request(kwargs, code):
    api, seen = api_with((200, {}))
    args = {"dimensions": ts.DIMENSIONS, "metrics": ["ym:s:visits"], "date_from": date(2026, 12, 1),
            "date_to": date(2026, 12, 2)}
    args.update(kwargs)
    with pytest.raises(ApiError) as e:
        api.metrika_table("T", 7, **args)
    assert e.value.code == code and not seen


# ---- сбор и вкладка ---------------------------------------------------------------------------------------------


def test_first_collect_backfills_days_and_report_splits_sources_once(db, gw, world):
    cid = make_client(db, picked=[1, 2])
    world.add(111, "TOKEN-A", goals=[1, 2, 3], table=every_day(ts.BACKFILL_DAYS, lambda d: DAY_ROWS))
    assert collect(gw, world, cid) == "ok"
    calls = table_calls(world)
    last = last_day()
    # основа по дню и источнику, затем со ссылающейся страницей (Issue #759), затем уточнение визитов без страницы:
    # поисковая система и метка ссылки (Issue #793)
    assert [c[2]["dimensions"] for c in calls] == ["ym:s:date,ym:s:lastTrafficSource"] + [
        "%s,ym:s:date,ym:s:lastTrafficSource" % d for d in ("ym:s:referer", "ym:s:lastSearchEngineRoot",
                                                            "ym:s:lastUTMSource")]
    for c in calls:
        assert c[2]["date2"] == last.isoformat()
        assert c[2]["date1"] == (last - timedelta(days=ts.BACKFILL_DAYS - 1)).isoformat()
        assert c[2]["metrics"] == "ym:s:visits,ym:s:goal1reaches,ym:s:goal2reaches"  # цель 3 не заявка
    state = db.get(SiteTrafficState, cid)
    assert (state.status, state.error, state.subject, state.unknown_engines, state.ai_ads) == (
        "ok", None, "111", ts.BACKFILL_DAYS, ts.BACKFILL_DAYS)
    assert db.scalar(select(func.count()).where(SiteTrafficDay.bucket == "total")) == ts.BACKFILL_DAYS

    body = report(db, cid)
    assert body["status"] == "ok" and body["leads"] == "ok" and body["days"] == 28
    assert body["period"] == {"from": (last - timedelta(days=27)).isoformat(), "to": last.isoformat()}
    assert body["previous_period"]["to"] == (last - timedelta(days=28)).isoformat()
    n = 28
    expected = {"search_yandex": (5, 1), "search_google": (3, 0), "search_other": (1, 0), "ai": (3, 1),
                "ads": (1, 0), "direct": (4, 1), "links": (1, 0), "other": (1, 0)}
    assert [r["key"] for r in body["rows"]] == list(ts.BUCKETS)
    for key, (visits, leads) in expected.items():
        r = line(body, key)
        assert (r["visits"], r["leads"]) == (visits * n, leads * n), key
        assert r["previous"] == {"visits": visits * n, "leads": leads * n}
        assert r["change"]["visits"] == {"delta": 0, "pct": 0.0 if visits else None}
    assert (body["total"]["visits"], body["total"]["leads"]) == (19 * n, 3 * n)
    # одна заявка один раз: сумма групп равна итогу
    assert sum(r["visits"] for r in body["rows"]) == body["total"]["visits"]
    assert sum(r["leads"] for r in body["rows"]) == body["total"]["leads"]
    assert (line(body, "chatgpt", "ai")["visits"], line(body, "perplexity", "ai")["visits"]) == (2 * n, n)
    assert line(body, "gemini", "ai")["visits"] == 0  # собранный день без переходов: ноль по полному отчету
    assert sum(r["visits"] for r in body["ai"]) == line(body, "ai")["visits"]
    assert body["domains_version"] == ts.AI_DOMAINS_VERSION and body["notes"]
    ninety = report(db, cid, 90)
    assert ninety["status"] == "ok" and line(ninety, "direct")["visits"] == 4 * 90
    assert ninety["previous_period"] is not None  # 182 дня хватает на прежнее окно 90 дней


def test_next_collect_refreshes_only_recent_days(db, gw, world):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(ts.BACKFILL_DAYS, lambda d: DAY_ROWS[:2]))
    assert collect(gw, world, cid) == "ok"
    world.calls.clear()
    assert collect(gw, world, cid) == "ok"
    call = table_calls(world)[0][2]
    assert call["date1"] == (last_day() - timedelta(days=ts.REFRESH_DAYS - 1)).isoformat()
    assert db.scalar(select(func.count()).where(SiteTrafficDay.bucket == "total")) == ts.BACKFILL_DAYS


def test_changed_lead_goals_hide_old_leads_until_full_recollect(db, gw, world):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1, 2], table=every_day(ts.BACKFILL_DAYS, lambda d: DAY_ROWS))
    assert collect(gw, world, cid) == "ok"
    site = db.scalar(select(Site).where(Site.client_id == cid))
    lead_goals.save(site, [2])
    db.commit()
    body = report(db, cid)
    assert body["leads"] == "no_data" and body["leads_text"] == sh.LEADS_NO_DATA
    assert line(body, "direct")["leads"] is None and line(body, "direct")["visits"] == 4 * 28  # визиты остаются
    site.lead_goals_auto = str(lead_goals.fingerprint([2]))  # те же цели выбрал сервер
    db.commit()
    assert report(db, cid)["leads_text"] == sh.LEADS_NO_DATA_AUTO
    site.lead_goals_auto = None
    db.commit()
    world.calls.clear()
    assert collect(gw, world, cid) == "ok"
    assert table_calls(world)[0][2]["date1"] == (last_day() - timedelta(days=ts.BACKFILL_DAYS - 1)).isoformat()
    body = report(db, cid)
    assert body["leads"] == "ok" and line(body, "direct")["leads"] == 28 and line(body, "search_yandex")["leads"] == 0


def test_without_chosen_goals_leads_are_not_chosen_and_reaches_not_requested(db, gw, world):
    cid = make_client(db)
    world.add(111, "TOKEN-A", goals=[1, 2], table=every_day(ts.BACKFILL_DAYS, lambda d: DAY_ROWS))
    assert collect(gw, world, cid) == "ok"
    assert table_calls(world)[0][2]["metrics"] == "ym:s:visits"
    body = report(db, cid)
    assert body["status"] == "ok" and body["leads"] == "not_chosen" and body["leads_text"] == sh.LEADS_NOT_CHOSEN
    assert all(r["leads"] is None for r in body["rows"] + body["ai"]) and body["total"]["leads"] is None
    assert line(body, "direct")["visits"] == 4 * 28


def test_removed_goal_collects_visits_without_leads(db, gw, world):
    cid = make_client(db, picked=[1, 9])  # цели 9 в счетчике нет: итог заявок None, разрез без заявок
    world.add(111, "TOKEN-A", goals=[1], table=every_day(ts.BACKFILL_DAYS, lambda d: DAY_ROWS))
    assert collect(gw, world, cid) == "ok"
    assert table_calls(world)[0][2]["metrics"] == "ym:s:visits"
    body = report(db, cid)
    assert body["leads"] == "no_data" and line(body, "direct")["leads"] is None


def odd_row(world, day_name, metrics, source="direct"):
    """Подменить ответы Метрики одной строкой с нужным днем и показателями (в обоих отчетах: основа и со страницей)."""
    real = world.table

    def table(c_, p):
        src = {"id": source}
        dims = ([{"name": None}, {"name": day_name}, src] if p["dimensions"].startswith("ym:s:referer")
                else [{"name": day_name}, src])
        return dict(real(c_, p), data=[{"dimensions": dims, "metrics": metrics}])

    world.table = table


@pytest.mark.parametrize("change", ["more", "less", "sampled", "bad_day", "out_of_range", "fraction", "too_many",
                                    "no_totals", "no_visits", "referer_exceeds"])
def test_incomplete_report_keeps_previous_days_and_goals_stay_ok(db, gw, world, change, monkeypatch):
    cid = make_client(db, picked=[1])
    rows = every_day(ts.BACKFILL_DAYS, lambda d: DAY_ROWS)
    world.add(111, "TOKEN-A", goals=[1], table=rows)
    assert collect(gw, world, cid) == "ok"
    before = report(db, cid)
    c = world.counters[111]
    if change == "more":
        c["table_totals"] = [1.0, 1.0]  # итог основы меньше суммы ее строк
    elif change == "less":
        c["table_totals"] = [10.0 ** 7, 10.0 ** 7]  # строки основы потерялись: сумма меньше итога
    elif change == "sampled":
        c["table_sampled"] = True
    elif change == "bad_day":
        odd_row(world, "вчера", [1.0, 0.0])
    elif change == "out_of_range":
        odd_row(world, "2001-01-01", [1.0, 0.0])
    elif change == "fraction":
        odd_row(world, last_day().isoformat(), [1.5, 0.0])
    elif change == "no_totals":
        real = world.table
        world.table = lambda c_, p: {k: v for k, v in real(c_, p).items() if k != "totals"}
    elif change == "no_visits":
        odd_row(world, last_day().isoformat(), [None, 0.0])
    elif change == "referer_exceeds":
        real = world.table

        def table(c_, p):  # со страницей визитов больше, чем всего в основе
            got = real(c_, p)
            if p["dimensions"].startswith("ym:s:referer"):
                got["data"] = [dict(r, metrics=[v + 1000 for v in r["metrics"]]) for r in got["data"]]
            return got

        world.table = table
    else:
        monkeypatch.setattr(ts, "MAX_PAGES", 2)
        c["table_page"] = 1
    detail = {"more": "totals_more", "less": "totals_less", "sampled": "sampled", "bad_day": "bad_day",
              "out_of_range": "day_out_of_range", "fraction": "fraction", "too_many": "too_many_rows",
              "no_totals": "no_totals", "no_visits": "no_visits", "referer_exceeds": "referer_exceeds"}[change]
    # итоги goals записаны, разрез отдельно; причина видна в счетчике сборщика и в состоянии (Issue #759)
    assert collect(gw, world, cid) == "sources_" + detail
    state = db.get(SiteTrafficState, cid)
    db.refresh(state)
    assert (state.status, state.error) == ("error", "bad_response:" + detail) and state.fetched_at is not None
    assert not metrika_collect.failed(Counter({"sources_" + detail: 1}))  # данные Метрики, не наша ошибка
    after = report(db, cid)
    assert after["status"] == "error" and after["reason"] == "bad_response"
    assert after["rows"] == before["rows"]  # прежние дни на месте, частичных чисел нет
    assert sh.build(db, cid)["sources"]  # «Здоровье сайта» не задето
    assert db.get(metrika_collect.SiteMetric, (cid, "goals")).status == "ok"


def test_request_asks_undefined_rows_with_referer_first(db, gw, world):
    """Проверяет только сам запрос: include_undefined и ссылающаяся страница первой группировкой (по справочнику
    параметр действует на первую). Живой сбой Лиды им не вылечен, причину установит не этот тест (решение 788)."""
    assert ts.DIMENSIONS[0] == "ym:s:referer"  # пустой бывает только она, параметр действует только на первую
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(ts.BACKFILL_DAYS, lambda d: DAY_ROWS), drop_undefined=True)
    assert collect(gw, world, cid) == "ok"
    assert table_calls(world)[0][2]["include_undefined"] == "true"
    assert db.get(SiteTrafficState, cid).error is None
    # поддельная Метрика без параметра теряет такие строки (поведение справочника, на живом счетчике не подтверждено)
    api = world.api()
    got = api.metrika_table("TOKEN-A", 111, ts.DIMENSIONS, ["ym:s:visits"], last_day(), last_day(),
                            filters="ym:s:isRobot=='No'", include_undefined=False)
    assert got["totals"][0] > sum(r["values"][0] for r in got["rows"])


def test_visits_without_referer_come_from_the_base_report_even_if_metrika_drops_them(db, gw, world):
    """Метрика не отдает строки с пустой ссылающейся страницей (даже с include_undefined, живой сбой Лиды 16.12): визиты
    без нее берутся остатком основы по дню и источнику, результат тот же, что у полного отчета (Issue #759)."""
    full, dropped = make_client(db, 1, counter=111), make_client(db, 2, token="TOKEN-B", counter=222)
    rows = every_day(ts.BACKFILL_DAYS, lambda d: DAY_ROWS)
    world.add(111, "TOKEN-A", goals=[1], table=rows)
    world.add(222, "TOKEN-B", goals=[1], table=rows, drop_undefined="always")
    assert collect(gw, world, full) == "ok" and collect(gw, world, dropped) == "ok"
    a, b = report(db, full), report(db, dropped)
    assert a["rows"] == b["rows"] and a["ai"] == b["ai"] and a["total"] == b["total"]
    assert line(b, "direct")["visits"] == 4 * 28 and b["status"] == "ok"
    s1, s2 = db.get(SiteTrafficState, full), db.get(SiteTrafficState, dropped)
    assert (s1.unknown_engines, s1.ai_ads) == (s2.unknown_engines, s2.ai_ads)


@pytest.mark.parametrize("dropped,big", [("both", True), ("perplexity", False)])
def test_referral_visits_without_page_are_links_not_a_failure(db, gw, world, dropped, big):
    """Живой сбор 17.12.2026: у обоих клиентов остаток есть и в referral. Причина не установлена (визит без страницы или
    строка, потерянная отчетом со страницей), поэтому это не сбой: визиты идут в «Ссылки» без домена, итог окна не
    теряется, источник виден в rest_referral, а при остатке от половины визитов источника еще и в rest_big_referral.
    Занижение нейросетей меньше порога не видно совсем, тест закрепляет и сам риск (решение 792)."""
    full = make_client(db, 1, counter=111, picked=[1])
    cid = make_client(db, 2, token="TOKEN-B", counter=222, picked=[1])
    rows = every_day(ts.BACKFILL_DAYS, lambda d: DAY_ROWS)
    world.add(111, "TOKEN-A", goals=[1], table=rows)
    world.add(222, "TOKEN-B", goals=[1], table=rows)
    real = world.table

    def table(c_, p):
        got = real(c_, p)
        if p["dimensions"].startswith("ym:s:referer") and p["ids"] == "222":
            got["data"] = [r for r in got["data"] if not (
                r["dimensions"][2]["id"] == "referral"
                and (dropped == "both" or "perplexity" in (r["dimensions"][0]["name"] or "")))]
            got["total_rows"] = len(got["data"])
        return got

    world.table = table
    assert collect(gw, world, full) == "ok"
    notes = Counter()
    assert metrika_collect.collect_client(session_factory(), gw, world.api(), cid, notes=notes) == "ok"
    assert notes["rest_referral"] == 1 and db.get(SiteTrafficState, cid).error is None
    assert notes["rest_big_referral"] == (1 if big else 0)
    a, b = report(db, full), report(db, cid)
    assert b["total"] == a["total"]  # визиты без страницы не пропадают из итога
    ai = {x["key"]: x["visits"] for x in b["ai"]}
    ai_full = {x["key"]: x["visits"] for x in a["ai"]}
    assert ai["perplexity"] == 0 and ai_full["perplexity"] > 0  # perplexity потерян в обоих случаях
    assert ai["chatgpt"] == (0 if dropped == "both" else ai_full["chatgpt"])  # сам риск: нейросеть ушла в «Ссылки»
    assert line(b, "links")["visits"] > line(a, "links")["visits"]


def test_exactly_half_of_a_source_is_big(db, gw, world):
    """Граница rest_big: остаток ровно половина визитов источника это «много» (не меньше половины)."""
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(3, lambda d: [
        ("referral", "https://chatgpt.com/", 1, {}), ("referral", "https://news.example/", 1, {})]))
    real = world.table

    def table(c_, p):
        got = real(c_, p)
        if p["dimensions"].startswith("ym:s:referer"):
            got["data"] = [r for r in got["data"] if "chatgpt" not in (r["dimensions"][0]["name"] or "")]
            got["total_rows"] = len(got["data"])
        return got

    world.table = table
    notes = Counter()
    assert metrika_collect.collect_client(session_factory(), gw, world.api(), cid, notes=notes) == "ok"
    assert notes["rest_big_referral"] == 1


def test_old_referer_lost_record_reads_as_plain_bad_response(db, gw, world):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(3, lambda d: DAY_ROWS))
    assert collect(gw, world, cid) == "ok"
    state = db.get(SiteTrafficState, cid)
    state.status, state.error = "error", "bad_response:referer_lost"  # запись выката 788, кода больше нет
    db.commit()
    assert "sources=error:bad_response " in _goals_line()
    assert ts.unpack("bad_response:referer_lost") == ("bad_response", None)


def test_duplicate_report_row_is_refused(db, gw, world):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(3, lambda d: DAY_ROWS))
    real = world.table

    def table(c_, p):
        got = real(c_, p)
        got["data"] = got["data"] + got["data"][:1]  # строка на границе страниц пришла дважды
        return got

    world.table = table
    assert collect(gw, world, cid) == "sources_duplicate_row"


def test_both_reports_are_sorted_by_their_dimensions(db, gw, world):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(3, lambda d: DAY_ROWS))
    assert collect(gw, world, cid) == "ok"
    assert [c[2]["sort"] for c in table_calls(world)] == [
        "ym:s:date,ym:s:lastTrafficSource", "ym:s:referer,ym:s:date,ym:s:lastTrafficSource",
        "ym:s:lastSearchEngineRoot,ym:s:date,ym:s:lastTrafficSource",
        "ym:s:lastUTMSource,ym:s:date,ym:s:lastTrafficSource"]


# ---- визиты без ссылающейся страницы: система поиска по Метрике и метка ссылки (Issue #793) -----------------------


SILENT = [  # как у клиентов 28.12.2026: у большей части визитов страницы, с которой пришли, нет
    ("organic", "https://yandex.ru/", 2, {1: 1}),
    ("organic", None, 6, {1: 2}),
    ("organic", "https://go.mail.ru/", 1, {}),
    ("referral", "https://chatgpt.com/", 1, {}),
    ("referral", None, 4, {1: 1}),
    ("direct", None, 5, {}),
    ("ad", None, 3, {}),
]


def silent(db, gw, world, engine=None, utm=None, rows=SILENT, drop="always"):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(ts.BACKFILL_DAYS, lambda d: rows), drop_undefined=drop,
              engine=engine, utm=utm)
    notes = Counter()
    assert metrika_collect.collect_client(session_factory(), gw, world.api(), cid, notes=notes) == "ok"
    return cid, notes


def by_group(body):
    return {r["key"]: (r["visits"] / 28, r["leads"] / 28) for r in body["rows"] if r["visits"]}


@pytest.mark.parametrize("names", [("yandex", "google"), ("Яндекс", "Google")])
@pytest.mark.parametrize("drop", ["always", False])
def test_search_visits_without_page_go_to_the_engine_named_by_metrika(db, gw, world, names, drop):
    def engine(row):
        return {"https://yandex.ru/": names[0], "https://go.mail.ru/": "mail"}.get(row[2]) or (
            names[1] if row[1] == "organic" else None)

    cid, notes = silent(db, gw, world, engine=engine, drop=drop)
    got = by_group(report(db, cid))
    assert got["search_yandex"] == (2, 1) and got["search_google"] == (6, 2) and got["search_other"] == (1, 0)
    assert not [k for k in notes if "organic" in k or "engines" in k]
    assert db.get(SiteTrafficState, cid).unknown_engines == 0
    assert got["links"] == (4, 1) and got["ai"] == (1, 0) and got["direct"] == (5, 0) and got["ads"] == (3, 0)


def test_part_of_search_visits_nobody_named_stays_other_and_is_counted(db, gw, world):
    rows = [*SILENT, ("organic", "", 3, {1: 1})]
    cid, notes = silent(db, gw, world, rows=rows, engine=lambda r: "yandex" if r[1] == "organic" and r[2] != ""
                        and r[2] != "https://go.mail.ru/" else None)
    got = by_group(report(db, cid))
    assert got["search_yandex"] == (8, 3) and got["search_other"] == (4, 1)  # mail.ru и три без системы
    assert db.get(SiteTrafficState, cid).unknown_engines > 0
    assert notes["rest_organic"] == 1 and notes["rest_big_organic"] == 0 and notes["rest_engines_mismatch"] == 0


def test_engine_report_that_contradicts_pages_keeps_the_old_rule(db, gw, world):
    """По страницам Яндекса больше, чем по отчету систем: отчетам вместе не верим, переходы остаются в «других»."""
    cid, notes = silent(db, gw, world, engine=lambda r: "google" if r[1] == "organic" else None)
    got = by_group(report(db, cid))
    assert got["search_yandex"] == (2, 1) and got["search_other"] == (7, 2) and "search_google" not in got
    assert notes["rest_engines_mismatch"] == 1 and notes["rest_organic"] == 1 and notes["rest_big_organic"] == 1


def test_label_of_an_ai_service_moves_only_visits_without_page(db, gw, world):
    marks = {("referral", None): "chatgpt.com", ("referral", "https://chatgpt.com/"): "chatgpt.com",
             ("direct", None): "newsletter", ("ad", None): "chatgpt.com"}
    cid, notes = silent(db, gw, world, utm=lambda r: marks.get((r[1], r[2])))
    body = report(db, cid)
    got = by_group(body)
    assert got["ai"] == (5, 1) and "links" not in got  # один со страницы ChatGPT, четыре по метке, без задвоения
    assert {x["key"]: x["visits"] for x in body["ai"]}["chatgpt"] == 5 * 28
    assert got["direct"] == (5, 0) and got["ads"] == (3, 0)  # чужая метка и реклама остаются на месте
    assert notes["rest_utm_found"] == 1
    assert sum(v for v, _ in got.values()) == 22 and body["total"]["visits"] == 22 * 28


def test_label_left_in_a_link_on_another_site_is_not_ai(db, gw, world):
    rows = [("referral", "https://forum.example/", 4, {1: 1}), ("direct", None, 1, {})]
    cid, notes = silent(db, gw, world, rows=rows, utm=lambda r: "chatgpt.com" if r[1] == "referral" else None)
    got = by_group(report(db, cid))
    assert got == {"links": (4, 1), "direct": (1, 0)} and notes["rest_utm_found"] == 0


def test_label_on_another_site_does_not_borrow_a_visit_without_page(db, gw, world):
    """Issue #1823: визит с чужого сайта с меткой и визит без страницы и без метки в один день: оба это ссылки."""
    rows = [("referral", "https://forum.example/", 1, {}), ("referral", None, 1, {1: 1})]
    cid, notes = silent(db, gw, world, rows=rows, utm=lambda r: "chatgpt.com" if r[2] else None)
    assert by_group(report(db, cid)) == {"links": (2, 1)}
    assert notes["rest_utm_found"] == 0 and notes["rest_utm_rejected"] == 0


def test_label_counts_when_the_page_address_cannot_be_read(db, gw, world):
    rows = [("referral", "не адрес", 3, {1: 1})]
    cid, _ = silent(db, gw, world, rows=rows, utm=lambda r: "chatgpt.com")
    assert by_group(report(db, cid)) == {"ai": (3, 1)}


def test_ai_page_without_label_does_not_hide_a_labelled_visit_without_page(db, gw, world):
    rows = [("referral", "https://chatgpt.com/", 2, {}), ("referral", None, 3, {1: 1})]
    cid, _ = silent(db, gw, world, rows=rows, utm=lambda r: None if r[2] else "chatgpt.com")
    assert by_group(report(db, cid)) == {"ai": (5, 1)}


@pytest.mark.parametrize("label,asked", [("chatgpt.com", True), ("newsletter", False)])
def test_pages_of_labelled_visits_are_asked_only_for_ai_labels(db, gw, world, label, asked):
    silent(db, gw, world, utm=lambda r: label if r[1] == "referral" else None)
    assert any(c[2]["dimensions"].endswith(",ym:s:lastUTMSource") for c in table_calls(world)) is asked


def test_refused_report_of_labelled_pages_leaves_visits_in_links(db, gw, world):
    real = world.request

    def request(method, url, headers, body=None):
        return (400, {}) if "lastTrafficSource%2Cym%3As%3AlastUTMSource" in url else real(method, url, headers, body)

    world.request = request
    cid, notes = silent(db, gw, world, utm=lambda r: "chatgpt.com" if r[1] == "referral" else None)
    got = by_group(report(db, cid))
    assert got["links"] == (4, 1) and got["ai"] == (1, 0)
    assert notes["rest_utm_rejected"] == 1 and notes["rest_utm_found"] == 0


def test_two_ai_labels_share_visits_without_page_once(db, gw, world):
    rows = [("direct", None, 3, {}), ("direct", "", 2, {}), ("direct", " ", 1, {})]
    marks = {None: "chatgpt.com", "": "PERPLEXITY.ai", " ": None}
    cid, _ = silent(db, gw, world, rows=rows, utm=lambda r: marks[r[2]])
    body = report(db, cid)
    assert {x["key"]: x["visits"] for x in body["ai"] if x["visits"]} == {"chatgpt": 84, "perplexity": 56}
    assert by_group(body) == {"ai": (5, 0), "direct": (1, 0)}


@pytest.mark.parametrize("kind,signal", [("lastSearchEngineRoot", "rest_engines_rejected"),
                                         ("lastUTMSource", "rest_utm_rejected")])
@pytest.mark.parametrize("fault", ["refused", "more", "sampled"])
def test_refused_extra_report_does_not_lose_the_numbers(db, gw, world, kind, signal, fault):
    real = world.request

    def request(method, url, headers, body=None):
        status, got = real(method, url, headers, body)
        if kind in url:
            if fault == "refused":
                return 400, {}
            if fault == "sampled":
                got["sampled"] = True
            else:
                got["data"][0]["metrics"][0] += 100
        return status, got

    world.request = request
    cid, notes = silent(db, gw, world, drop=False)
    assert notes[signal] == 1
    got = by_group(report(db, cid))
    assert got["search_other"] == (7, 2) and got["links"] == (4, 1) and got["ai"] == (1, 0)


@pytest.mark.parametrize("kind", ["lastSearchEngineRoot", "lastUTMSource"])
def test_temporary_failure_of_extra_report_keeps_previous_days(db, gw, world, kind):
    cid, _ = silent(db, gw, world)
    before = report(db, cid)["rows"]
    real = world.request

    def request(method, url, headers, body=None):
        if kind in url:
            raise ApiError("unavailable")
        return real(method, url, headers, body)

    world.request = request
    assert collect(gw, world, cid) == "sources_yandex_unavailable"
    db.expire_all()
    assert db.get(SiteTrafficState, cid).status == "error" and report(db, cid)["rows"] == before


@pytest.mark.parametrize("alice", ["yandex", "other"])
def test_ai_page_inside_search_does_not_break_the_engine_split(db, gw, world, alice):
    """Алиса среди переходов из поиска своя группа, как бы Метрика ни назвала ее систему."""
    rows = [("organic", "https://alice.yandex.ru/", 2, {1: 1}), ("organic", None, 6, {1: 2})]
    cid, notes = silent(db, gw, world, rows=rows, engine=lambda r: alice if r[2] else "google")
    assert by_group(report(db, cid)) == {"ai": (2, 1), "search_google": (6, 2)}
    assert notes["rest_engines_mismatch"] == 0 and notes["rest_organic"] == 0


def test_named_but_unknown_engine_is_other_without_the_unnamed_flag(db, gw, world):
    rows = [("organic", None, 6, {}), ("direct", "https://yandex.ru/", 9, {})]
    cid, notes = silent(db, gw, world, rows=rows, engine=lambda r: "bing" if r[1] == "organic" else "yandex")
    assert by_group(report(db, cid)) == {"search_other": (6, 0), "direct": (9, 0)}
    assert db.get(SiteTrafficState, cid).unknown_engines == 0 and notes["rest_organic"] == 0


def test_label_seen_on_an_ai_page_is_not_taken_again_from_visits_without_page(db, gw, world):
    rows = [("referral", "https://chatgpt.com/", 5, {}), ("referral", None, 4, {})]
    cid, notes = silent(db, gw, world, rows=rows, utm=lambda r: "chatgpt.com" if r[2] else None)
    assert by_group(report(db, cid)) == {"ai": (5, 0), "links": (4, 0)} and notes["rest_utm_found"] == 0


def test_rules_version_of_another_client_does_not_matter(db, gw, world):
    cid, _ = silent(db, gw, world)
    other = make_client(db, 2, token="TOKEN-B", counter=222)
    world.add(222, "TOKEN-B", table=every_day(ts.BACKFILL_DAYS, lambda d: SILENT))
    assert collect(gw, world, other) == "ok"
    for old, fresh in ((other, cid), (cid, other)):
        db.expire_all()
        db.get(SiteTrafficState, old).domains_version = "2026-12-16"
        db.get(SiteTrafficState, fresh).domains_version = ts.AI_DOMAINS_VERSION
        db.commit()
        subject = db.get(SiteTrafficState, fresh).subject
        days = {db.scalar(select(SiteTrafficDay.leads_set).where(SiteTrafficDay.client_id == fresh).limit(1))}
        assert ts.plan(db, fresh, subject, last_day(), days.pop()) == last_day() - timedelta(days=6)


def test_extra_reports_are_not_asked_without_silent_visits(db, gw, world):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(3, lambda d: [
        ("organic", "https://yandex.ru/", 2, {}), ("internal", None, 1, {}), ("ad", None, 1, {})]))
    assert collect(gw, world, cid) == "ok"
    assert len(table_calls(world)) == 2


def test_new_rules_version_rereads_history_once(db, gw, world):
    cid, _ = silent(db, gw, world)
    db.get(SiteTrafficState, cid).domains_version = "2026-12-16"
    db.commit()
    world.calls.clear()
    assert collect(gw, world, cid) == "ok"
    first = last_day() - timedelta(days=ts.BACKFILL_DAYS - 1)
    assert {c[2]["date1"] for c in table_calls(world)} == {first.isoformat()}
    world.calls.clear()
    assert collect(gw, world, cid) == "ok"
    assert {c[2]["date1"] for c in table_calls(world)} == {(last_day() - timedelta(days=6)).isoformat()}


def test_sources_with_rest_are_counted_without_values(db, gw, world):
    """Визиты без страницы, взятые остатком основы, видны в счетчиках сбора по источникам (rest_<источник>), чтобы после
    выката было видно, подтвердилась ли догадка «Метрика не отдает пустую страницу»: числа в счетчике это клиенты."""
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(ts.BACKFILL_DAYS, lambda d: DAY_ROWS), drop_undefined="always")
    notes = Counter()
    assert metrika_collect.collect_client(session_factory(), gw, world.api(), cid, notes=notes) == "ok"
    assert dict(notes) == {"rest_direct": 1, "rest_email": 1, "rest_organic": 1,
                           "rest_big_direct": 1, "rest_big_email": 1}  # прямые и письма без страницы целиком
    full = make_client(db, 2, token="TOKEN-B", counter=222)
    world.add(222, "TOKEN-B", goals=[1], table=every_day(ts.BACKFILL_DAYS, lambda d: DAY_ROWS))
    notes = Counter()
    assert metrika_collect.collect_client(session_factory(), gw, world.api(), full, notes=notes) == "ok"
    assert not notes  # Метрика отдала строки без страницы сама: остатка нет


def test_run_prints_rest_counters_next_to_outcomes(db, gw, world):
    make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(ts.BACKFILL_DAYS, lambda d: DAY_ROWS), drop_undefined="always")
    counts = metrika_collect.run(session_factory(), gw, world.api())
    assert counts["ok"] == 1 and counts["rest_direct"] == 1 and not metrika_collect.failed(counts)


def test_old_totals_mismatch_record_reads_as_plain_bad_response(db, gw, world):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(3, lambda d: DAY_ROWS))
    assert collect(gw, world, cid) == "ok"
    state = db.get(SiteTrafficState, cid)
    state.status, state.error = "error", "bad_response:totals_mismatch"  # запись выката 765, кода больше нет
    db.commit()
    assert "sources=error:bad_response " in _goals_line()
    assert ts.unpack("bad_response:totals_mismatch") == ("bad_response", None)


@pytest.mark.parametrize("status,detail", [(400, "http_bad_request"), (418, "http_other"), (422, "http_other")])
def test_http_status_of_report_is_recorded_as_detail(db, gw, world, status, detail):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1])
    world.fail[(111, "table")] = (status, {"errors": [{"message": "SECRET-TEXT-9"}]})
    assert collect(gw, world, cid) == "sources_" + detail
    assert db.get(SiteTrafficState, cid).error == "bad_response:" + detail
    assert db.get(metrika_collect.SiteMetric, (cid, "goals")).status == "ok"
    out = "\n".join(numbers_summary.run())
    assert "sources=error:" + detail + " " in out and "SECRET-TEXT" not in out
    body = report(db, cid)
    assert (body["status"], body["reason"]) == ("error", "bad_response")  # экран и API видят только основной код


def test_report_of_wrong_shape_is_recorded_as_shape(db, gw, world):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1])
    world.fail[(111, "table")] = (200, {"data": "x", "total_rows": 1})
    assert collect(gw, world, cid) == "sources_shape"
    assert db.get(SiteTrafficState, cid).error == "bad_response:shape"


@pytest.mark.parametrize("raised,detail", [
    (sa_exc.IntegrityError("INSERT SECRET-SQL", {}, Exception("secret")), "db_integrity"),
    (sa_exc.DataError("INSERT SECRET-SQL", {}, Exception("secret")), "db_data"),
    (sa_exc.OperationalError("INSERT SECRET-SQL", {}, Exception("secret")), "db_other"),
    (KeyError("secret"), "internal"),
])
def test_our_exception_is_recorded_by_class_only(db, gw, world, monkeypatch, raised, detail):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(3, lambda d: DAY_ROWS))

    def boom(*a, **k):
        raise raised

    monkeypatch.setattr(ts, "save", boom)
    assert collect(gw, world, cid) == "sources_error"
    assert db.get(SiteTrafficState, cid).error == "error:" + detail
    out = "\n".join(numbers_summary.run())
    assert "sources=error:" + detail + " " in out and "SECRET" not in out.upper().replace("SECRETS", "")


def test_detail_codes_are_closed_short_and_fit_counter_keys():
    import re

    assert not set(ts.DETAILS) & sh.ERROR_CODES  # подробность не путается с основным кодом
    for d in ts.DETAILS:
        assert re.fullmatch(r"[a-z_]{1,28}", d), d  # ключ счетчика token-health-run: a-z и _ (ops: [a-z_]{1,40})
        assert len("sources_" + d) <= 40
        for code in ("bad_response", "error"):
            assert len(ts.pack(code, d)) <= 32  # колонка error: String(32)
    raised = set(re.findall(r'SourceError\("([a-z_]+)"\)', open(ts.__file__, encoding="utf-8").read()))
    assert set(ts.SOURCE_DETAILS) == raised | {"totals_less", "totals_more"}  # эти два выбираются по направлению


def test_pack_never_exceeds_the_column():
    for code in sh.ERROR_CODES:
        for d in ts.DETAILS:
            assert len(ts.pack(code, d)) <= 32
    assert ts.pack("yandex_unavailable", "http_bad_request") == "yandex_unavailable"  # длинная пара: только код


def test_pack_unpack_keep_only_closed_values():
    assert ts.pack("bad_response", "totals_less") == "bad_response:totals_less"
    assert ts.pack("rate_limited", None) == "rate_limited"
    assert ts.pack("strange", "totals_less") == "error:totals_less"  # код вне списка становится error
    assert ts.pack("bad_response", "free text") == "bad_response"  # подробность вне списка отбрасывается
    assert ts.unpack("bad_response:totals_less") == ("bad_response", "totals_less")
    assert ts.unpack("timeout") == ("timeout", None)
    assert ts.unpack("SECRET:SECRET") == ("error", None) and ts.unpack("bad_response:SECRET") == ("bad_response", None)
    assert ts.unpack(None) == (None, None)


def test_numbers_prints_stored_garbage_as_closed_code(db, gw, world):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(3, lambda d: DAY_ROWS))
    assert collect(gw, world, cid) == "ok"
    state = db.get(SiteTrafficState, cid)
    state.status, state.error = "error", "weird://x.example/?a=1"
    db.commit()
    assert "sources=error:error " in _goals_line() and "x.example" not in _goals_line()
    state.error = "rate_limited"
    db.commit()
    assert "sources=error:rate_limited " in _goals_line()


def test_pages_are_read_until_total_rows(db, gw, world):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(ts.REFRESH_DAYS, lambda d: DAY_ROWS[:2]), table_page=5)
    assert collect(gw, world, cid) == "ok"
    offsets = [int(c[2]["offset"]) for c in table_calls(world)]
    assert offsets[-3:] == [1, 6, 11]  # отчет со страницей: 14 строк по 5 на страницу (перед ним основа)
    assert db.get(SiteTrafficState, cid).status == "ok"


def test_yandex_failure_of_slices_is_recorded_with_closed_code(db, gw, world):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1])
    world.fail[(111, "table")] = ApiError("rate_limited", 120)
    assert collect(gw, world, cid) == "sources_rate_limited"
    state = db.get(SiteTrafficState, cid)
    assert (state.status, state.error, state.fetched_at) == ("error", "rate_limited", None)
    body = report(db, cid)
    assert body["status"] == "error" and body["reason"] == "rate_limited" and body["rows"] == []


def test_slices_timeout_keeps_goals_and_records_timeout(db, gw, world):
    from test_metrika_collect import SlowClock, slow_world

    from echo_api import collect_budget as cb

    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(3, lambda d: DAY_ROWS))
    clock = SlowClock()
    slow_world(world, clock, 100)
    # счетчик, цели, отчет, визиты без роботов (4 запроса по 100 с) укладываются, отчет с группировками уже нет
    out = metrika_collect.collect_client(session_factory(), gw, world.api(), cid, cb.Budget(350, clock=clock))
    assert out == "sources_timeout" and not table_calls(world)
    assert db.get(SiteTrafficState, cid).error == "timeout"


def test_our_error_in_slices_fails_the_run_but_keeps_goals(db, gw, world, monkeypatch):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(3, lambda d: DAY_ROWS))

    def boom(*a, **k):
        raise RuntimeError("bug")

    monkeypatch.setattr(ts, "save", boom)
    assert collect(gw, world, cid) == "sources_error"
    assert metrika_collect.failed(Counter(sources_error=1))
    assert db.get(SiteTrafficState, cid).error == "error:internal"  # класс RuntimeError, текст не пишется
    assert db.get(metrika_collect.SiteMetric, (cid, "goals")).status == "ok"


def test_counter_change_drops_old_counter_days(db, gw, world):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(ts.BACKFILL_DAYS, lambda d: DAY_ROWS[:1]))
    world.add(222, "TOKEN-A", goals=[], table=every_day(ts.BACKFILL_DAYS, lambda d: DAY_ROWS[5:6]))
    assert collect(gw, world, cid) == "ok"
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.metrika_counter_id = 222
    lead_goals.reset_on_counter_change(site, 222)
    db.commit()
    body = report(db, cid)
    assert body["status"] == "no_data" and body["reason"] == "subject_changed" and body["rows"] == []
    assert collect(gw, world, cid) == "ok"
    assert set(db.scalars(select(SiteTrafficDay.subject).distinct())) == {"222"}
    body = report(db, cid)
    assert line(body, "direct")["visits"] == 4 * 28 and line(body, "search_yandex")["visits"] == 0


def test_missing_day_makes_window_incomplete_not_zero(db, gw, world):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(ts.BACKFILL_DAYS, lambda d: DAY_ROWS))
    assert collect(gw, world, cid) == "ok"
    db.execute(SiteTrafficDay.__table__.delete().where(SiteTrafficDay.day == last_day() - timedelta(days=3)))
    db.commit()
    body = report(db, cid)
    assert body["reason"] == "incomplete_window" and body["rows"] == [] and body["total"] is None
    db.execute(SiteTrafficDay.__table__.delete().where(SiteTrafficDay.day == last_day() - timedelta(days=40)))
    db.commit()
    # прежнее окно неполное: нынешнее показывается, сравнения нет
    world.calls.clear()
    assert collect(gw, world, cid) == "ok"  # дыра в 182 днях: сбор снова берет весь срок
    assert table_calls(world)[0][2]["date1"] == (last_day() - timedelta(days=ts.BACKFILL_DAYS - 1)).isoformat()
    db.execute(SiteTrafficDay.__table__.delete().where(SiteTrafficDay.day == last_day() - timedelta(days=40)))
    db.commit()
    body = report(db, cid)
    assert body["status"] == "ok" and body["previous_period"] is None
    assert body["previous_reason"] == "no_previous_window" and line(body, "direct")["change"] is None


def test_old_days_are_removed_after_retention(db, gw, world):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(3, lambda d: DAY_ROWS[:1]))
    db.add(SiteTrafficDay(client_id=cid, subject="111", day=last_day() - timedelta(days=sh.HISTORY_DAYS + 5),
                          bucket="total", system="", visits=1, fetched_at=now()))
    db.commit()
    assert collect(gw, world, cid) == "ok"
    assert db.scalar(select(func.min(SiteTrafficDay.day))) >= last_day() - timedelta(days=ts.BACKFILL_DAYS)


def test_report_gate_and_bad_window(db, gw, world):
    cid = make_client(db, counter=False)
    assert report(db, cid)["reason"] == "site_missing"
    with pytest.raises(ts.ReportError):
        ts.report(db, cid, 7)
    with pytest.raises(ts.ReportError):
        ts.report(db, cid, True)
    other = make_client(db, 2, token="TOKEN-B", counter=None)
    assert report(db, other)["reason"] == "counter_not_selected"
    third = make_client(db, 3, token="TOKEN-C", counter=333)
    assert report(db, third)["reason"] == "not_collected_yet"


def test_needs_action_and_stale_status_keep_numbers(db, gw, world):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(ts.BACKFILL_DAYS, lambda d: DAY_ROWS))
    assert collect(gw, world, cid) == "ok"
    state = db.get(SiteTrafficState, cid)
    state.fetched_at = now() - timedelta(days=ts.FRESH_DAYS + 1)
    db.commit()
    body = report(db, cid)
    assert body["status"] == "stale" and line(body, "direct")["visits"] == 4 * 28
    conn = db.scalar(select(Connection).where(Connection.client_id == cid))
    conn.status, conn.reason = "needs_action", "scopes_missing"
    db.commit()
    body = report(db, cid)
    assert (body["status"], body["reason"]) == ("action_required", "scopes_missing") and body["rows"]


def test_route_over_http_for_member_and_window_validation(web, db, gw, world):
    sign_in(web)
    cid = db.scalar(select(Connection.client_id))
    db.add(Site(client_id=cid, url="https://example.ru", engine="wordpress", metrika_counter_id=555,
                lead_goal_ids=[1], lead_goals_counter=555))
    db.commit()
    world.add(555, "SECRET-ACCESS-TOKEN-123", goals=[1], table=every_day(ts.BACKFILL_DAYS, lambda d: DAY_ROWS))
    assert collect(gw, world, cid) == "ok"
    r = web.get("/api/site/traffic-sources")
    assert r.status_code == 200 and r.json()["status"] == "ok" and r.json()["days"] == 28
    assert web.get("/api/site/traffic-sources?days=90").json()["days"] == 90
    assert web.get("/api/site/traffic-sources?days=30").status_code == 422
    assert web.get("/api/site/traffic-sources?days=x").status_code == 422
    assert "SECRET" not in r.text and "chatgpt.com" not in r.text  # ни токена, ни адресов страниц


def _support_setup(web, db, gw, world, monkeypatch):
    """Суперадмин ivan со своим клиентом (счетчик 555, свои числа) и чужой клиент petr (счетчик 222, другие числа)."""
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    own = db.scalar(select(Connection.client_id))
    db.add(Site(client_id=own, url="https://own.example.ru", engine="wordpress", metrika_counter_id=555,
                lead_goal_ids=[1], lead_goals_counter=555))
    db.commit()
    world.add(555, "SECRET-ACCESS-TOKEN-123", goals=[1],
              table=every_day(ts.BACKFILL_DAYS, lambda d: [("direct", None, 7, {})]))
    assert collect(gw, world, own) == "ok"
    other = make_client(db, 2, token="TOKEN-B", counter=222, picked=[1])
    world.add(222, "TOKEN-B", goals=[1], table=every_day(ts.BACKFILL_DAYS, lambda d: DAY_ROWS))
    assert collect(gw, world, other) == "ok"
    return own, other


def test_support_mode_reads_traffic_sources_of_the_client_only(web, db, gw, world, monkeypatch):
    """Issue #746, решение 149 п. 7: поддержка читает источники визита клиента (числа Метрики), чужой кабинет и
    собственный клиент админа не смешиваются, Яндекс не вызывается, запись закрыта, запрос идет в журнал."""
    own, other = _support_setup(web, db, gw, world, monkeypatch)
    mine = web.get("/api/site/traffic-sources").json()  # до режима админ видит свой кабинет
    assert line(mine, "direct")["visits"] == 7 * 28 and line(mine, "search_yandex")["visits"] == 0
    calls = len(world.calls)
    r = web.post("/api/support/start", json={"client_id": str(other), "reason": "проверка источников"}, headers=H)
    assert r.status_code == 200, r.text
    r = web.get("/api/site/traffic-sources")
    assert r.status_code == 200, r.text
    seen = r.json()
    assert seen["status"] == "ok" and seen["days"] == 28
    assert line(seen, "direct")["visits"] == 4 * 28 and line(seen, "search_yandex")["visits"] == 5 * 28  # чужие числа
    assert line(seen, "direct")["visits"] != line(mine, "direct")["visits"]
    assert web.get("/api/site/traffic-sources?days=90").json()["days"] == 90
    assert web.get("/api/site/traffic-sources?days=30").status_code == 422  # проверка окна работает и в поддержке
    assert len(world.calls) == calls  # только чтение базы: Метрика не вызывалась
    assert "TOKEN-B" not in r.text and "SECRET-ACCESS-TOKEN" not in r.text and "chatgpt.com" not in r.text
    # записи нет: у маршрута только GET, изменяющий метод не выполняется (405 от роутера, 403 от режима поддержки)
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        r = web.request(method, "/api/site/traffic-sources", json={}, headers=H)
        assert r.status_code in (403, 405), method
    rows = db.execute(text("SELECT detail FROM platform_audit_log WHERE action = 'support.request' "
                           "AND detail->>'route' = '/api/site/traffic-sources'")).scalars().all()
    assert len(rows) == 3 and all(d["method"] == "GET" for d in rows)  # три успешных чтения, отказы не пишутся
    assert "TOKEN" not in str(rows) and "visits" not in str(rows)  # журнал без содержимого ответа
    assert web.post("/api/support/end", headers=H).json() == {"ended": True}
    back = web.get("/api/site/traffic-sources").json()  # после выхода снова свой кабинет
    assert line(back, "direct")["visits"] == 7 * 28 and line(back, "search_yandex")["visits"] == 0


def test_support_mode_traffic_sources_do_not_carry_google_numbers(web, db, gw, world, monkeypatch):
    """Решение 110: числа Search Console и GA4 поддержке закрыты. Ответ источников визита их не читает: группа
    `search_google` это визиты из поиска Google по Метрике (решение 149 п. 7), а не данные Google по OAuth."""
    own, other = _support_setup(web, db, gw, world, monkeypatch)
    site = db.scalar(select(Site).where(Site.client_id == other))
    site.gsc_site_url, site.ga4_property_id = "sc-domain:petr.example", "777"
    db.add(Connection(client_id=other, provider="google", provider_uid="", status="active",
                      scopes="https://www.googleapis.com/auth/webmasters.readonly "
                             "https://www.googleapis.com/auth/analytics.readonly"))
    got = now()
    for key, data in (("google_search", {"impressions": 918273, "clicks": 40617, "ctr": 4.44, "avg_position": 7.5}),
                      ("google_traffic", {"sessions": 556677, "users": 445566})):
        assert sh.record(db, other, key, sh.subject_of(key, site), data, period_from=got - timedelta(days=31),
                         period_to=got - timedelta(days=1))
    db.commit()
    assert web.post("/api/support/start", json={"client_id": str(other), "reason": "проверка источников"},
                    headers=H).status_code == 200
    body = web.get("/api/site/traffic-sources").json()
    blob = stable_text(body)
    for sentinel in ("918273", "40617", "556677", "445566", "google_search", "google_traffic", "777", "sc-domain"):
        assert sentinel not in blob, sentinel
    assert line(body, "search_google")["visits"] == 3 * 28  # визиты из поиска Google по Метрике: числа Метрики
    health = {s["key"]: s for s in web.get("/api/site/health").json()["sources"]}  # решение 110 держится рядом
    assert health["google_search"]["items"] == [] and health["google_search"]["reason"] == "support_hidden"
    assert "918273" not in stable_text(health)


def test_support_mode_traffic_sources_without_closed_or_foreign_access(web, db, gw, world, monkeypatch):
    """Маршрут открыт только через сессию поддержки админа: обычный участник не получает доступа к другому клиенту,
    истекшая сессия возвращает админа в собственный кабинет."""
    own, other = _support_setup(web, db, gw, world, monkeypatch)
    gw.info = y.YandexUser("4004", "olga", "Ольга")
    olga = TestClient(app, follow_redirects=False)
    sign_in(olga, "code-3")
    olga_body = olga.get("/api/site/traffic-sources").json()
    assert olga_body["status"] == "no_data" and olga_body["rows"] == []  # у Ольги свой пустой кабинет
    assert olga.post("/api/support/start", json={"client_id": str(other), "reason": "x"}, headers=H).status_code == 403
    assert olga.get("/api/site/traffic-sources").json() == olga_body  # попытка не открыла чужие числа
    web.post("/api/support/start", json={"client_id": str(other), "reason": "проверка источников"}, headers=H)
    assert web.get("/api/site/traffic-sources").status_code == 200
    db.execute(text("UPDATE support_session SET expires_at = now() - interval '1 minute'"))
    db.commit()
    back = web.get("/api/site/traffic-sources").json()  # сессия истекла: снова только свой кабинет
    assert line(back, "direct")["visits"] == 7 * 28


def test_route_needs_sign_in(web):
    assert web.get("/api/site/traffic-sources").status_code == 401


def test_values_and_addresses_are_not_logged(db, gw, world, caplog):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(3, lambda d: [
        ("referral", "https://secret-partner.example/page", 987654, {1: 4321})]))
    world.counters[111]["table_totals"] = [1.0, 1.0]
    with caplog.at_level(logging.DEBUG):
        assert collect(gw, world, cid) == "sources_totals_more"
    text = stable_text(caplog.text)
    assert "987654" not in text and "4321" not in text and "secret-partner" not in text and "TOKEN-A" not in text


def test_safe_report_hides_internal_errors(db, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("secret value 123")

    monkeypatch.setattr(ts, "report", boom)
    body = ts.safe_report(db, None, 28)
    assert body["status"] == "error" and body["reason"] == "internal" and body["rows"] == []


def _goals_lines():
    out = "\n".join(numbers_summary.run())
    assert out.isascii()
    return [ln for ln in out.splitlines() if ln.lstrip().startswith("metrika/goals:")]


def _goals_line():
    return _goals_lines()[0]


def test_numbers_summary_flags_without_values(db, gw, world):
    cid = make_client(db, picked=[1])
    per_day = sum(r[2] for r in DAY_ROWS)
    world.add(111, "TOKEN-A", goals=[1], visits=99999, human=per_day * 28,
              table=every_day(ts.BACKFILL_DAYS, lambda d: DAY_ROWS))
    assert collect(gw, world, cid) == "ok"
    line_ = _goals_line()
    # переход из поиска без ссылающейся страницы и реклама с домена ChatGPT в DAY_ROWS
    assert "sources=ok unknown=engines ai_ads=yes" in line_
    assert str(per_day * 28) not in line_ and "99999" not in line_
    world.counters[111]["human"] = per_day * 28 - 1
    assert collect(gw, world, cid) == "ok"
    assert "sources=differ" in _goals_line()  # группировки потеряли визиты: видно без чисел
    world.fail[(111, "table")] = ApiError("unavailable")
    assert collect(gw, world, cid) == "sources_yandex_unavailable"
    assert "sources=error:yandex_unavailable " in _goals_line()  # причина без значений (Issue #759)
    make_client(db, 2, token="TOKEN-B", counter=222)  # клиент без сбора разреза
    assert "sources=- unknown=- ai_ads=-" in _goals_lines()[1]


def test_days_before_first_visit_are_not_compared_as_zero(db, gw, world):
    """Новый счетчик: Метрика отдает пустые дни до его установки. Прежнее окно из таких нулей не сравнивается."""
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(40, lambda d: DAY_ROWS[:1]))
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid)
    assert body["status"] == "ok" and line(body, "search_yandex")["visits"] == 5 * 28
    assert body["previous_period"] is None and body["previous_reason"] == "before_first_visit"
    assert line(body, "search_yandex")["change"] is None and body["data_from"] is None
    ninety = report(db, cid, 90)
    assert ninety["data_from"] == (last_day() - timedelta(days=39)).isoformat()  # окно шире данных: подпись
    assert line(ninety, "search_yandex")["visits"] == 5 * 40


def test_counter_without_any_visit_is_no_data_not_zero_without_change(db, gw, world):
    """Новый счетчик или счетчик не на сайте: ни одного визита за все дни. Не «0, без изменений», а «нет данных»."""
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=[])
    assert collect(gw, world, cid) == "ok"
    assert db.scalar(select(func.count()).where(SiteTrafficDay.bucket == "total")) == ts.BACKFILL_DAYS
    for days in ts.WINDOWS:
        body = report(db, cid, days)
        assert body["status"] == "no_data" and body["reason"] == "no_visits_yet"
        assert body["rows"] == [] and body["total"] is None and body["previous_period"] is None
        assert body["fetched_at"] is not None  # сбор был: видно, что это не «еще не собирали»


def test_no_visits_yet_does_not_hide_action_error_or_stale(db, gw, world):
    """Счетчик без визитов: нужное действие, сбой сбора и устаревший сбор важнее «визитов еще нет»."""
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=[])
    assert collect(gw, world, cid) == "ok"
    state = db.get(SiteTrafficState, cid)
    state.fetched_at = now() - timedelta(days=46)
    db.commit()
    body = report(db, cid)
    assert (body["status"], body["reason"]) == ("stale", None) and body["rows"] == [] and body["total"] is None
    world.fail[(111, "table")] = ApiError("bad_metric")
    assert collect(gw, world, cid) == "sources_error"
    body = report(db, cid)
    assert (body["status"], body["reason"]) == ("error", "error") and body["rows"] == []
    conn = db.scalar(select(Connection).where(Connection.client_id == cid))
    conn.status, conn.reason = "needs_action", "scopes_missing"
    db.commit()
    body = report(db, cid)
    assert (body["status"], body["reason"]) == ("action_required", "scopes_missing") and body["rows"] == []


def test_window_without_visits_after_earlier_visits_asks_to_check_counter(db, gw, world):
    """Визиты были только давно (счетчик сняли): окно из нулей это измеренный ноль, но с причиной для подписи."""
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1], table=every_day(ts.BACKFILL_DAYS,
                                                       lambda d: DAY_ROWS if d < last_day() - timedelta(days=100)
                                                       else []))
    assert collect(gw, world, cid) == "ok"
    for days in ts.WINDOWS:
        body = report(db, cid, days)
        assert (body["status"], body["reason"]) == ("ok", "no_visits_in_window")
        assert body["total"]["visits"] == 0
    body = report(db, cid)
    assert body["previous_period"] is not None  # прежнее окно тоже из нулей, но сравнение честное


def test_two_goals_of_one_request_are_two_leads_and_the_screen_says_so(db, gw, world):
    cid = make_client(db, picked=[1, 2])
    world.add(111, "TOKEN-A", goals=[1, 2], table=every_day(ts.BACKFILL_DAYS, lambda d: [
        ("direct", None, 1, {1: 1, 2: 1})]))  # одно обращение засчитали обе отмеченные цели
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid)
    assert line(body, "direct")["leads"] == 2 * 28 and line(body, "direct")["visits"] == 28
    assert any("две заявки" in n for n in body["notes"])


@pytest.mark.parametrize("code", ["bad_metric", "bad_dimension", "bad_page", "bad_period", "bad_filter", "bad_counter"])
def test_our_request_errors_in_slices_fail_the_run(db, gw, world, code):
    cid = make_client(db, picked=[1])
    world.add(111, "TOKEN-A", goals=[1])
    world.fail[(111, "table")] = ApiError(code)
    assert collect(gw, world, cid) == "sources_error"
    assert db.get(SiteTrafficState, cid).error == "error:" + code  # наш запрос: error, подробность это код ApiError


@pytest.mark.parametrize("old_visits,reason,status", [(False, "no_visits_yet", "no_data"),
                                                      (True, "no_visits_in_window", "ok")])
def test_zero_visit_window_still_refreshes_sources_with_their_own_reason(old_visits, reason, status, db, gw, world):
    """Решение 876: окно Метрики без визитов пишется в «Здоровье сайта» отметкой no_rows, но разрез по источникам
    читается и так (решение 149): «Источники и заявки» говорят «визитов еще нет» или «за окно визитов нет», а не
    «еще не собирались» (приемка «документы» PR 876, Д1)."""
    cid = make_client(db, picked=[1])
    table = every_day(ts.BACKFILL_DAYS, lambda d: DAY_ROWS if d < last_day() - timedelta(days=100) else []) \
        if old_visits else []
    world.add(111, "TOKEN-A", goals=[1], visits=0, reaches={1: 0}, table=table)
    assert collect(gw, world, cid) == "no_visits"
    assert db.get(SiteTrafficState, cid).status == "ok"
    for days in ts.WINDOWS:
        body = report(db, cid, days)
        assert (body["status"], body["reason"]) == (status, reason)
        assert body["fetched_at"] is not None


def test_random_reports_never_lose_or_invent_visits():
    """Случайные отчеты: сумма групп за день равна основе, отрицательных чисел нет, группы вне поиска, ссылок, прямых и
    нейросетей уточняющие отчеты не трогают."""
    rnd = random.Random(793)
    first, last = date(2026, 12, 1), date(2026, 12, 3)
    refs = [None, "https://yandex.ru/", "https://google.com/", "https://go.mail.ru/", "https://chatgpt.com/",
            "https://alice.yandex.ru/", "https://site.example/"]
    for _ in range(300):
        rows = [(first + timedelta(days=rnd.randrange(3)), rnd.choice(["organic", "referral", "direct", "ad", "email"]),
                 rnd.choice(refs), rnd.randrange(1, 9), rnd.randrange(3),
                 rnd.choice(["yandex", "google", "mail", None]),
                 rnd.choice(["chatgpt.com", "perplexity.ai", "vk", None]))
                for _ in range(rnd.randrange(1, 25))]
        lost = rnd.random() < 0.5

        class Api:
            def metrika_table(self, token, counter, dims, metrics, d1, d2, **kw):
                place = {"ym:s:referer": 2, "ym:s:lastSearchEngineRoot": 5, "ym:s:lastUTMSource": 6}.get(dims[0])
                sums = Counter()
                for r in rows:  # noqa: B023
                    key = (r[0].isoformat(), r[1]) if place is None else (r[place], r[0].isoformat(), r[1])
                    if len(dims) == 4:  # страница и метка вместе: Метрика отдает строки, где есть обе
                        if r[2] is None or r[6] is None:
                            continue
                        key += (r[6],)
                    if place is None or key[0] is not None or not lost:  # noqa: B023
                        sums[(key, 0)] += r[3]
                        sums[(key, 1)] += r[4]
                keys = {k for k, _ in sums}
                return {"rows": [{"dims": [{"id": v, "name": v} for v in k], "values": [sums[(k, 0)], sums[(k, 1)]]}
                                 for k in keys], "total_rows": len(keys), "sampled": False,
                        "totals": [sum(r[3] for r in rows), sum(r[4] for r in rows)]}  # noqa: B023

        got = ts.fetch(Api(), "T", 1, first, last, [7])
        for day, cells in got["days"].items():
            assert all(v >= 0 and lv >= 0 for v, lv in cells.values()), (day, dict(cells))
            for i in (0, 1):
                assert sum(c[i] for c in cells.values()) == sum(r[3 + i] for r in rows if r[0] == day)
            assert cells[("ads", "")][0] == sum(r[3] for r in rows if r[0] == day and r[1] == "ad")
            for system, domain in (("chatgpt", "chatgpt.com"), ("perplexity", "perplexity.ai")):  # Issue #1823
                truth = sum(r[3] for r in rows if r[0] == day and r[1] != "ad" and (
                    r[2] and domain in r[2] or r[2] is None and r[6] == domain and r[1] != "organic"))
                assert cells[("ai", system)][0] == truth
