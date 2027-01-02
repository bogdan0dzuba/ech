"""«Аналитика»: произвольный диапазон дат, фильтр групп материалов, сравнение с исходным срезом, отметки на графике,
фильтр системы у источников визитов (Issue #865, пакет П2, решение 879). Внешние сервисы не вызываются: числа лежат в
базе, как после сборщиков."""
from datetime import UTC, date, datetime, timedelta

import pytest
from helpers import ORIGIN
from sqlalchemy import select, text
from test_article_results import published
from test_google_metrics import genv, ggw  # noqa: F401  (фикстуры)
from test_google_metrics import world as gworld

from echo_api import analytics_scope as scope_mod
from echo_api import article_contribution as ac
from echo_api import article_results
from echo_api import metric_days as md
from echo_api import site_health as sh
from echo_api.models import (
    Article,
    ArticleSearchDay,
    ArticleWindow,
    ArticleWindowPage,
    Client,
    Publication,
    Site,
    SiteEdit,
    SiteTrafficDay,
    SiteTrafficState,
    YandexQaDay,
    now,
)

H = {"Origin": ORIGIN}
COUNTER = 114964106
HOST = "https:example.ru:443"
GSC = "sc-domain:example.ru"


def today():
    return now().astimezone(sh.MSK).date()


@pytest.fixture
def cid(genv, web, db, gw, ggw):  # noqa: F811
    return gworld(web, db, ggw)


def put(db, cid, source, first, last, make, subject=None, skip=()):
    days = {first + timedelta(days=i): make(i) for i in range((last - first).days + 1)
            if first + timedelta(days=i) not in skip}
    md.remember_days(db, cid, source, subject or (GSC if source.startswith("google") else
                                                   HOST if source == "search" else str(COUNTER)),
                     days, "observed", now())
    db.commit()


def get(web, path, **params):
    r = web.get(path, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def periods(web, source, period="28", **params):
    return get(web, "/api/site/health/periods", source=source, period=period, **params)


# ---- произвольный диапазон дат ------------------------------------------------------------------------------------

def test_custom_range_sums_days_and_compares_with_previous_period_of_same_length(web, db, cid):
    end = today() - timedelta(days=3)
    put(db, cid, "goals", end - timedelta(days=59), end, lambda i: {"visits": 10 + i, "visits_no_robots": 5})
    first, last = end - timedelta(days=9), end - timedelta(days=3)  # 7 дней внутри собранных
    body = periods(web, "goals", "custom", **{"from": first.isoformat(), "to": last.isoformat()})
    assert body["status"] == "ok" and body["range"] == {"from": first.isoformat(), "to": last.isoformat()}
    cur, prev = body["current"], body["previous"]
    assert (cur["from"], cur["to"], cur["days"]) == (first.isoformat(), last.isoformat(), 7)
    # прежний период: 7 дней сразу перед первым днем диапазона
    assert (prev["from"], prev["to"], prev["days"]) == ((first - timedelta(days=7)).isoformat(),
                                                        (first - timedelta(days=1)).isoformat(), 7)
    base = (end - timedelta(days=59))
    nums = [10 + (first + timedelta(days=i) - base).days for i in range(7)]
    prev_nums = [10 + (first - timedelta(days=7) + timedelta(days=i) - base).days for i in range(7)]
    assert cur["values"]["visits"] == sum(nums) and prev["values"]["visits"] == sum(prev_nums)
    assert body["changes"]["visits"]["delta"] == sum(nums) - sum(prev_nums)
    assert [p["day"] for p in body["days"]] == [(first + timedelta(days=i)).isoformat() for i in range(7)]
    assert body["days"][0]["values"]["visits"] == nums[0]
    assert [p["day"] for p in body["previous_days"]] == [(first - timedelta(days=7 - i)).isoformat() for i in range(7)]


def test_custom_range_of_one_day_and_of_whole_history(web, db, cid):
    end = today() - timedelta(days=3)
    put(db, cid, "goals", end - timedelta(days=59), end, lambda i: {"visits": 4})
    one = periods(web, "goals", "custom", **{"from": end.isoformat(), "to": end.isoformat()})
    assert one["current"]["days"] == 1 and one["current"]["values"]["visits"] == 4
    wide = periods(web, "goals", "custom", **{"from": (end - timedelta(days=59)).isoformat(), "to": end.isoformat()})
    assert wide["current"]["values"]["visits"] == 240
    # прежний период целиком раньше собранной истории: сравнения нет, а не «ноль»
    assert wide["previous"]["values"]["visits"] is None and wide["compare_reason"] == "no_previous_period"
    assert wide["changes"] is None


def test_custom_range_outside_collected_days_is_null_not_zero(web, db, cid):
    end = today() - timedelta(days=3)
    put(db, cid, "goals", end - timedelta(days=9), end, lambda i: {"visits": 4})
    body = periods(web, "goals", "custom", **{"from": (end - timedelta(days=20)).isoformat(),
                                              "to": (end - timedelta(days=5)).isoformat()})
    assert body["status"] == "no_data" and body["reason"] == "incomplete_period"
    assert body["current"]["values"]["visits"] is None and body["current"]["days_missing"] > 0
    assert all(p["state"] in ("missing", "ok") for p in body["days"]) and body["days"][0]["state"] == "missing"
    assert body["days"][0]["values"] is None


@pytest.mark.parametrize("params", [
    {"period": "custom"},  # нет дат
    {"period": "custom", "from": "2026-12-01"},
    {"period": "28", "from": "2026-12-01", "to": "2026-12-05"},  # даты у периода без диапазона: не выбираем молча
    {"period": "custom", "from": "2026-12-05", "to": "2026-12-01"},
    {"period": "custom", "from": "2026-1-1", "to": "2026-12-01"},
    {"period": "custom", "from": "20261201", "to": "20261205"},
    {"period": "custom", "from": "2026-02-30", "to": "2026-03-01"},
    {"period": "custom", "from": "2020-01-01", "to": "2026-12-01"},  # больше 366 дней
    {"period": "custom", "from": "2026-12-01", "to": "2999-01-01"},  # будущее
    {"period": "7"},
    {"period": "28", "scope": "nope"},
])
def test_period_and_range_validation(web, db, cid, params):
    end = today() - timedelta(days=3)
    put(db, cid, "goals", end - timedelta(days=9), end, lambda i: {"visits": 4})
    r = web.get("/api/site/health/periods", params=dict(params, source="goals"))
    assert r.status_code == 422, r.text


def test_default_request_keeps_old_shape_and_adds_scope_all(web, db, cid):
    end = today() - timedelta(days=3)
    put(db, cid, "goals", end - timedelta(days=59), end, lambda i: {"visits": 3})
    body = periods(web, "goals")
    assert body["status"] == "ok" and body["scope"] == {"key": "all", "supported": True, "reason": None, "text": None,
                                                         "basis": None, "unsupported_metrics": []}
    assert body["current"]["values"]["visits"] == 84 and "range" not in body


# ---- сравнение с исходным срезом ----------------------------------------------------------------------------------

def make_baseline(db, cid, data):
    from echo_api import site_baseline
    end = today() - timedelta(days=3)
    user = db.scalar(text("SELECT id FROM app_user LIMIT 1"))
    who = type("U", (), {"id": user, "role": "admin"})()
    site_baseline.create(db, cid, who)
    p_from = datetime.combine(end - timedelta(days=200), datetime.min.time(), sh.MSK)
    p_to = datetime.combine(end - timedelta(days=187), datetime.max.time().replace(microsecond=0), sh.MSK)  # 14 дней
    site_baseline.add_item(db, cid, who, source="goals", origin="yandex_metrika", status="ok", subject=str(COUNTER),
                           method="api", data=data, period_from=p_from, period_to=p_to, captured_at=p_to,
                           region="all", query="all", device="all", target_version="none")
    db.commit()


def test_baseline_compares_any_period_with_initial_values(web, db, cid):
    end = today() - timedelta(days=3)
    put(db, cid, "goals", end - timedelta(days=59), end, lambda i: {"visits": 4, "visits_no_robots": 4})
    none = periods(web, "goals")["baseline"]
    assert none["status"] == "no_data" and none["reason"] == "no_baseline" and none["values"] is None
    make_baseline(db, cid, {"visits": 28, "visits_no_robots": 28})  # 28 за 14 дней = 60 в месяц
    body = periods(web, "goals", "28")
    base = body["baseline"]
    assert base["status"] == "ok" and base["scale"] == "month" and base["days"] == 14
    assert base["values"]["visits"] == 60 and base["current"]["visits"] == 120  # 112 за 28 дней = 120 в месяц
    assert base["changes"]["visits"] == {"delta": 60, "pct": 100.0}
    assert body["current"]["values"]["visits"] == 112  # числа самого периода не меняются
    custom = periods(web, "goals", "custom", **{"from": (end - timedelta(days=27)).isoformat(),
                                                "to": end.isoformat()})
    assert custom["baseline"]["current"]["visits"] == 120 and custom["baseline"]["status"] == "ok"
    one = periods(web, "goals", "custom", **{"from": end.isoformat(), "to": end.isoformat()})
    assert (one["baseline"]["status"], one["baseline"]["reason"]) == ("no_data", "too_short")  # день не умножаем на 30
    assert one["baseline"]["changes"] is None
    start = md.periods(db, cid, "goals", "start", start=end - timedelta(days=29))
    assert start["previous"]["values"]["visits"] == 60  # у «с начала» прежний ответ не изменился


def test_baseline_for_google_and_empty_period_says_why(web, db, cid):
    end = today() - timedelta(days=3)
    put(db, cid, "google_search", end - timedelta(days=59), end, lambda i: {"impressions": 100, "clicks": 5})
    assert periods(web, "google_search")["baseline"]["reason"] == "no_baseline_source"
    assert periods(web, "goals")["baseline"]["reason"] == "no_current"  # чисел периода еще нет


# ---- фильтр групп материалов --------------------------------------------------------------------------------------

def snapshot(db, cid, source, period, cur, site, leads_set=None, pages=(), first=None, last=None):
    """Снимок вклада статей, как после сборщика: cur = {impressions, clicks} или {visits, leads}."""
    span = ac.bounds(period, now().date(), md.start_date(db, cid) if period == "start" else None)
    first, last = (first, last) if first else span
    rows = list(article_results.site_pages(db, cid))
    db.add(ArticleWindow(client_id=cid, source=source, period=period, subject=GSC if source == "google_search"
                         else str(COUNTER), status="ok", attempted_at=now(), fetched_at=now(), day_from=first,
                         day_to=last, pages_fp=ac.fingerprint(ac.pages_in(rows, last)), articles=len(rows),
                         site_impressions=site.get("impressions"), site_clicks=site.get("clicks"),
                         site_visits=site.get("visits"), site_leads=site.get("leads"), leads_set=leads_set,
                         site_visits_rest=site.get("rest")))
    db.flush()
    for pid, vals in pages:
        db.add(ArticleWindowPage(client_id=cid, source=source, period=period, publication_id=pid, **vals))
    db.commit()


def test_scope_google_search_from_article_snapshot(web, db, cid):
    a = published(db, cid, "a", today() - timedelta(days=60), url="https://example.ru/blog/a/")
    b = published(db, cid, "b", today() - timedelta(days=10), url="https://example.ru/blog/b/")
    snapshot(db, cid, "google_search", "28", {}, {"impressions": 1000, "clicks": 50},
             pages=[(a, {"impressions": 200, "clicks": 12}), (b, {"impressions": 100, "clicks": 3})])
    echo = periods(web, "google_search", "28", scope="echo")
    assert echo["status"] == "ok" and echo["scope"]["supported"] is True and echo["scope"]["key"] == "echo"
    assert echo["current"]["values"] == {"impressions": 300, "clicks": 15, "ctr": 5.0}
    assert [m["key"] for m in echo["metrics"]] == ["impressions", "clicks", "ctr"]
    assert echo["previous"] is None and echo["compare_reason"] == "no_previous_snapshot" and echo["days"] == []
    assert echo["scope"]["unsupported_metrics"] == [{"key": "avg_position", "reason": "not_computed"}]
    rest = periods(web, "google_search", "28", scope="rest")
    assert rest["current"]["values"] == {"clicks": 35}  # клики сайта минус клики статей; показы другой основы
    assert {u["key"] for u in rest["scope"]["unsupported_metrics"]} == {"impressions", "ctr", "avg_position"}
    assert [m["key"] for m in rest["metrics"]] == ["clicks"]
    assert echo["scope"]["fetched_at"] and echo["scope"]["articles"] == 2


def test_scope_goals_uses_organic_visits_key_not_all_visits(web, db, cid):
    a = published(db, cid, "a", today() - timedelta(days=60), url="https://example.ru/blog/a/")
    snapshot(db, cid, "metrika", "28", {}, {"visits": 400, "leads": None},
             pages=[(a, {"visits": 90, "leads": None})])
    echo = periods(web, "goals", "28", scope="echo")
    assert echo["status"] == "ok" and echo["current"]["values"] == {"visits_organic": 90, "leads": None}
    assert [m["key"] for m in echo["metrics"]] == ["visits_organic", "leads"]
    assert echo["scope"]["basis"] == "metrika_search_visits" and "visits" not in echo["current"]["values"]
    assert echo["scope"]["leads_reason"] == "not_chosen"  # цели не выбраны: у заявок нет значения, а не ноль
    rest = periods(web, "goals", "28", scope="rest")
    assert rest["current"]["values"] == {"visits_organic": 310, "leads": None}


def test_scope_rest_is_unknown_when_metrika_hid_pages(web, db, cid):
    """Часть визитов без названной страницы (Issue #1926): они могли быть и на статьях, разность не показываем."""
    a = published(db, cid, "a", today() - timedelta(days=60), url="https://example.ru/blog/a/")
    snapshot(db, cid, "metrika", "28", {}, {"visits": 400, "leads": None, "rest": 30},
             pages=[(a, {"visits": 90, "leads": None})])
    echo, rest = (periods(web, "goals", "28", scope=s) for s in ("echo", "rest"))
    assert echo["current"]["values"]["visits_organic"] == 90 and echo["scope"]["unnamed"]["visits_organic"] == 30
    assert echo["scope"]["unsupported_metrics"] == []
    assert rest["status"] == "no_data" and rest["current"]["values"]["visits_organic"] is None
    assert rest["scope"]["unsupported_metrics"] == [{"key": "visits_organic", "reason": "pages_unnamed"}]


def test_scope_group_never_returns_whole_site_numbers_when_unsupported(web, db, cid):
    end = today() - timedelta(days=3)
    for src, vals in (("google_traffic", {"sessions": 50, "users": 40}),
                      ("google_genai", {"impressions": 9, "clicks": 1}),
                      ("search", {"impressions": 100, "clicks": 5}), ("goals", {"visits": 7})):
        put(db, cid, src, end - timedelta(days=59), end, lambda i, v=vals: v)
    for src in ("google_traffic", "google_genai"):
        for sc in ("echo", "rest"):
            body = periods(web, src, "28", scope=sc)
            assert (body["status"], body["reason"]) == ("no_data", "scope_unsupported"), (src, sc)
            assert body["scope"]["supported"] is False and body["scope"]["reason"] == "no_page_split"
            assert body["current"] is None and body["days"] == [] and body["changes"] is None
            assert body["scope"]["text"]
    rest = periods(web, "search", "28", scope="rest")  # Вебмастер: основы разные
    assert rest["scope"]["reason"] == "other_basis" and rest["current"] is None
    echo = periods(web, "search", "28", scope="echo")  # сбор мониторинга запросов выключен
    assert echo["scope"]["supported"] is True and echo["reason"] == "monitoring_not_enabled"
    assert echo["current"] is None and echo["days"] == []
    for body in (echo, rest):
        assert "visits" not in str(body["metrics"]) and body["baseline"] is None


def test_scope_custom_range_uses_days_not_replaced_by_period_snapshot(web, db, cid):
    """Свои даты под фильтром групп считаются суммой дней (article_days, остаток Issue 865); дней нет: «нет данных»
    с причиной, снимок 28 дней вместо них не подставляется."""
    a = published(db, cid, "a", today() - timedelta(days=60), url="https://example.ru/blog/a/")
    snapshot(db, cid, "google_search", "28", {}, {"impressions": 1000, "clicks": 50},
             pages=[(a, {"impressions": 200, "clicks": 12})])
    end = today() - timedelta(days=3)
    put(db, cid, "google_search", end - timedelta(days=59), end, lambda i: {"impressions": 10, "clicks": 1})
    body = periods(web, "google_search", "custom", scope="echo", **{"from": (end - timedelta(days=9)).isoformat(),
                                                                    "to": end.isoformat()})
    assert body["scope"]["supported"] is True and body["scope"]["reason"] == "days_missing"
    assert body["scope"]["text"] and body["current"] is None and body["reason"] == "days_missing"


def test_scope_without_snapshot_or_articles_is_no_data_not_zero(web, db, cid):
    body = periods(web, "google_search", "28", scope="echo")
    assert body["status"] == "no_data" and body["reason"] == "no_articles" and body["current"] is None
    published(db, cid, "a", today() - timedelta(days=60), url="https://example.ru/blog/a/")
    body = periods(web, "google_search", "28", scope="echo")
    assert body["reason"] == "not_collected_yet" and body["current"] is None  # статья есть, сбор еще не шел


def test_scope_yandex_echo_by_days_requires_final_days(web, db, cid, monkeypatch):
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3)
    end = today() - timedelta(days=3)
    put(db, cid, "search", end - timedelta(days=59), end, lambda i: {"impressions": 1000, "clicks": 50})
    a = published(db, cid, "a", today() - timedelta(days=60), url="https://example.ru/blog/a/")
    first = end - timedelta(days=27)
    for i in range(56):  # текущие 28 и прежние 28 дней
        d = first - timedelta(days=28) + timedelta(days=i)
        db.add(YandexQaDay(client_id=cid, day=d, subject=HOST, read_at=now(), read_age=5, impressions=1000, clicks=50))
        db.add(ArticleSearchDay(publication_id=a, day=d, client_id=cid, subject=HOST, impressions=10 if i >= 28 else 5,
                                clicks=2 if i >= 28 else 1))
    db.commit()
    body = periods(web, "search", "28", scope="echo")
    assert body["status"] == "ok" and body["scope"]["basis"] == "yandex_webmaster_queries_by_page"
    assert body["current"]["values"] == {"impressions": 280, "clicks": 56, "ctr": 20.0}
    assert body["previous"]["values"]["impressions"] == 140 and body["changes"]["impressions"]["delta"] == 140
    assert len(body["days"]) == 28 and body["days"][0]["values"] == {"impressions": 10, "clicks": 2}
    assert len(body["previous_days"]) == 28 and body["previous_days"][0]["values"] == {"impressions": 5, "clicks": 1}
    assert "data_to" not in body["scope"]
    # день внутри периода не окончательный: итога периода нет (не сумма без него), день пропущен
    row = db.get(YandexQaDay, (cid, end - timedelta(days=9)))
    row.read_age = 1
    db.commit()
    body = periods(web, "search", "28", scope="echo")
    assert (body["status"], body["reason"], body["current"], body["days"]) == ("no_data", "days_not_final", None, [])
    # день другого сайта Вебмастера не засчитывается
    row.read_age, row.subject = 5, "https:other.ru:443"
    db.commit()
    body = periods(web, "search", "28", scope="echo")
    assert (body["status"], body["reason"], body["current"]) == ("no_data", "days_not_final", None)


def yandex_read_once(db, cid, until_age, days=56):
    """Все дни прочитаны вчера; прежние дни по 5 показов, последние 28 по 10. Последний прочитанный день возраста
    until_age."""
    end = today() - timedelta(days=3)
    put(db, cid, "search", end - timedelta(days=59), end, lambda i: {"impressions": 1000, "clicks": 50})
    a = published(db, cid, "a", today() - timedelta(days=62), url="https://example.ru/blog/a/")
    for i in range(days + 3):
        d = end - timedelta(days=i)
        age = (today() - d).days - 1
        if age < until_age:
            continue
        db.add(YandexQaDay(client_id=cid, day=d, subject=HOST, read_at=now(), read_age=min(age, 13), impressions=1000,
                           clicks=50))
        db.add(ArticleSearchDay(publication_id=a, day=d, client_id=cid, subject=HOST, impressions=10 if i < 28 else 5,
                                clicks=1))
    db.commit()
    return end


def test_last_days_yandex_still_counts_do_not_hide_the_period(web, db, cid, monkeypatch):
    """Issue #2089: порог 8 дней, период кончается три дня назад. Сумма по последний окончательный день, остальные дни
    названы, прежний период это те же дни недели, что у посчитанной части."""
    monkeypatch.setattr(article_results, "FINAL_DAYS", 8)
    end = yandex_read_once(db, cid, 0)
    body = periods(web, "search", "28", scope="echo")
    until = end - timedelta(days=6)  # вчера ему было 8 дней
    assert body["status"] == "ok" and body["scope"]["data_to"] == until.isoformat()
    assert body["current"]["values"]["impressions"] == 220 and body["current"]["to"] == end.isoformat()
    assert (body["current"]["days"], body["current"]["days_missing"]) == (28, 6)
    assert len(body["days"]) == 28 and [d["state"] for d in body["days"][-7:]] == ["ok"] + ["missing"] * 6
    assert body["previous"]["days"] == 22 and body["previous"]["values"]["impressions"] == 110
    first = date.fromisoformat(body["current"]["from"])
    assert body["previous"]["from"] == (first - timedelta(days=28)).isoformat()
    assert body["changes"]["impressions"]["pct"] == 100.0 and len(body["previous_days"]) == 22


def test_article_published_after_the_counted_days_is_not_in_the_coverage(web, db, cid, monkeypatch):
    """Старая статья вне охвата, новая вышла после последнего посчитанного дня: ноль не выдается за ее показы."""
    monkeypatch.setattr(article_results, "FINAL_DAYS", 8)
    yandex_read_once(db, cid, 0)
    db.execute(ArticleSearchDay.__table__.delete())
    published(db, cid, "b", today() - timedelta(days=4), url="https://example.ru/blog/b/")
    scope = periods(web, "search", "28", scope="echo")["scope"]
    assert (scope["articles"], scope["not_covered"]) == (1, 1)  # экран пишет «нет данных», когда вне охвата все


def test_days_lost_by_a_stopped_collection_still_hide_the_period(web, db, cid, monkeypatch):
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3)
    yandex_read_once(db, cid, 9)
    body = periods(web, "search", "28", scope="echo")
    assert (body["status"], body["reason"], body["current"], body["days"]) == ("no_data", "days_not_final", None, [])
    assert "data_to" not in body["scope"]


def test_days_read_for_another_client_do_not_fill_ours(web, db, cid, monkeypatch):
    """У соседа с тем же сайтом день прочитан, у нас нет: чужой день нашу сумму не закрывает."""
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3)
    end = yandex_read_once(db, cid, 0)
    other = Client(name="Сосед", slug="neighbour")
    db.add(other)
    db.flush()
    day = end - timedelta(days=9)
    row = db.get(YandexQaDay, (cid, day))
    db.add(YandexQaDay(client_id=other.id, day=day, subject=HOST, read_at=now(), read_age=row.read_age,
                       impressions=1000, clicks=50))
    db.delete(row)
    db.commit()
    body = periods(web, "search", "28", scope="echo")
    assert (body["status"], body["reason"]) == ("no_data", "days_not_final")


def test_site_without_a_threshold_says_days_are_not_final(web, db, cid, monkeypatch):
    monkeypatch.setattr(article_results, "FINAL_DAYS", 14)
    yandex_read_once(db, cid, 0)
    assert periods(web, "search", "28", scope="echo")["reason"] == "days_not_final"


def test_support_mode_sees_no_google_scope_numbers_but_sees_yandex_ones(web, db, gw, monkeypatch):
    from fastapi.testclient import TestClient
    from helpers import sign_in

    from echo_api import yandex_oauth as y
    from echo_api.main import app
    from echo_api.models import Connection
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    pid = petr.get("/api/me").json()["client"]["id"]
    db.add(Site(client_id=pid, url="https://example.ru", engine="wordpress", metrika_counter_id=COUNTER,
                gsc_site_url=GSC))
    db.add(Connection(client_id=pid, provider="google", provider_uid="", status="active",
                      scopes="https://www.googleapis.com/auth/webmasters.readonly"))
    db.commit()
    a = published(db, pid, "a", today() - timedelta(days=60), url="https://example.ru/blog/a/")
    snapshot(db, pid, "google_search", "28", {}, {"impressions": 1000, "clicks": 50},
             pages=[(a, {"impressions": 200, "clicks": 12})])
    snapshot(db, pid, "metrika", "28", {}, {"visits": 400, "leads": None}, pages=[(a, {"visits": 90, "leads": None})])
    mine = petr.get("/api/site/health/periods", params={"source": "google_search", "scope": "echo"}).json()
    assert mine["current"]["values"]["clicks"] == 12
    assert web.post("/api/support/start", json={"client_id": pid, "reason": "проверка фильтра"},
                    headers=H).status_code == 200
    seen = web.get("/api/site/health/periods", params={"source": "google_search", "scope": "echo"}).json()
    assert (seen["status"], seen["reason"], seen["current"], seen["days"]) == ("no_data", "support_hidden", None, [])
    assert "200" not in str(seen.get("scope")) and seen["scope"]["supported"] is True
    rest = web.get("/api/site/health/periods", params={"source": "google_search", "scope": "rest"}).json()
    assert rest["current"] is None and rest["status"] == "no_data"
    ym = web.get("/api/site/health/periods", params={"source": "goals", "scope": "echo"}).json()
    assert ym["current"]["values"]["visits_organic"] == 90  # числа Метрики поддержке открыты (решение 110)
    assert web.get("/api/site/health/markers", params={"period": "28"}).status_code == 200


# ---- отметки на графике -------------------------------------------------------------------------------------------

def edit(db, cid, pid, url, status="verified", verified=None, field="title"):
    site = db.scalar(select(Site).where(Site.client_id == cid))
    at = verified or now()
    db.add(SiteEdit(client_id=cid, site_id=site.id, publication_id=pid, post_id=1, post_url=url, field=field,
                    before_value="a", after_value="b", before_modified="x", before_sha="0" * 64, status=status,
                    expires_at=at + timedelta(days=1), verified_at=at if status == "verified" else None))
    db.commit()


def test_markers_list_publications_and_verified_edits_with_urls(web, db, cid):
    day = today() - timedelta(days=5)
    a = published(db, cid, "a", day, url="https://example.ru/blog/a/")
    old = published(db, cid, "old", today() - timedelta(days=60), url="https://example.ru/blog/old/")
    gone = published(db, cid, "gone", day, url="https://example.ru/blog/gone/", withdrawn=True)
    edit(db, cid, a, "https://example.ru/blog/a/", verified=datetime.now(UTC) - timedelta(days=2))
    edit(db, cid, a, "https://example.ru/blog/a/", status="failed")
    edit(db, cid, a, "https://example.ru/blog/a/", status="rolled_back")
    edit(db, cid, old, "https://example.ru/blog/old/", field="excerpt", verified=datetime.now(UTC) - timedelta(days=1))
    edit(db, cid, gone, "https://example.ru/blog/gone/")
    body = get(web, "/api/site/health/markers", period="28")
    kinds = sorted((m["kind"], m["url"]) for m in body["markers"])
    assert kinds == [("optimization", "https://example.ru/blog/a/"), ("optimization", "https://example.ru/blog/old/"),
                     ("publication", "https://example.ru/blog/a/")]
    pub = next(m for m in body["markers"] if m["kind"] == "publication")
    assert pub["day"] == day.isoformat() and pub["publication_id"] == str(a) and pub["title"] and pub["article_id"]
    opt = next(m for m in body["markers"] if m["kind"] == "optimization" and m["field"] == "excerpt")
    assert opt["publication_id"] == str(old) and opt["edit_id"]
    assert body["truncated"] is False and body["from"] == (today() - timedelta(days=27)).isoformat()


def test_markers_follow_custom_range_and_msk_day_boundary(web, db, cid):
    # 22:30 UTC = 01:30 следующего дня по Москве: отметка на московском дне, как точка графика
    a = published(db, cid, "a", date(2026, 12, 10), url="https://example.ru/blog/a/")
    db.get(Publication, a).published_at = datetime(2026, 12, 10, 22, 30, tzinfo=UTC)
    db.commit()
    inside = get(web, "/api/site/health/markers", period="custom", **{"from": "2026-12-11", "to": "2026-12-11"})
    assert [m["day"] for m in inside["markers"]] == ["2026-12-11"]
    outside = get(web, "/api/site/health/markers", period="custom", **{"from": "2026-12-10", "to": "2026-12-10"})
    assert outside["markers"] == []
    assert web.get("/api/site/health/markers", params={"period": "custom"}).status_code == 422
    assert web.get("/api/site/health/markers", params={"period": "5"}).status_code == 422


def test_markers_start_period_needs_start_date(web, db, cid, monkeypatch):
    body = get(web, "/api/site/health/markers", period="start")
    assert (body["status"], body["reason"], body["markers"]) == ("no_data", "start_unknown", [])
    monkeypatch.setattr(md, "start_date", lambda db_, cid_: today() - timedelta(days=40))
    published(db, cid, "a", today() - timedelta(days=30), url="https://example.ru/blog/a/")
    body = get(web, "/api/site/health/markers", period="start")
    assert body["from"] == (today() - timedelta(days=40)).isoformat() and len(body["markers"]) == 1


def test_markers_do_not_cross_clients(web, db, cid):
    from echo_api.models import Client
    other = Client(name="Другой", slug="other-client")
    db.add(other)
    db.commit()
    db.add(Site(client_id=other.id, url="https://other.ru", engine="wordpress"))
    db.commit()
    published(db, other.id, "x", today() - timedelta(days=3), url="https://other.ru/x/")
    assert get(web, "/api/site/health/markers", period="28")["markers"] == []
    assert db.scalar(select(Article.id).where(Article.client_id == other.id)) is not None


def test_markers_limit_marks_truncated(web, db, cid, monkeypatch):
    from echo_api import analytics_markers
    monkeypatch.setattr(analytics_markers, "LIMIT", 2)
    for i in range(3):
        published(db, cid, "s%d" % i, today() - timedelta(days=i + 1), url="https://example.ru/s%d/" % i)
    body = get(web, "/api/site/health/markers", period="28")
    assert body["truncated"] is True and len(body["markers"]) == 2
    assert {m["url"] for m in body["markers"]} == {"https://example.ru/s0/", "https://example.ru/s1/"}  # новые первыми


# ---- источники визитов: диапазон и фильтр системы -----------------------------------------------------------------

def traffic(db, cid, first, last, yandex=10, google=4, total=30):
    subject = str(COUNTER)
    for i in range((last - first).days + 1):
        d = first + timedelta(days=i)
        for bucket, visits in (("total", total), ("search_yandex", yandex), ("search_google", google),
                               ("direct", total - yandex - google)):
            db.add(SiteTrafficDay(client_id=cid, subject=subject, day=d, bucket=bucket, visits=visits,
                                  fetched_at=now()))
    db.add(SiteTrafficState(client_id=cid, subject=subject, status="ok", attempted_at=now(), fetched_at=now(),
                            day_from=first, day_to=last))
    db.commit()


def test_traffic_sources_engine_filter_keeps_only_that_search_system(web, db, cid):
    end = today() - timedelta(days=1)
    traffic(db, cid, end - timedelta(days=59), end)
    allb = get(web, "/api/site/traffic-sources")
    assert {r["key"] for r in allb["rows"]} >= {"search_yandex", "search_google", "direct"} and allb["engine"] == "all"
    ya = get(web, "/api/site/traffic-sources", source="yandex")
    assert [r["key"] for r in ya["rows"]] == ["search_yandex"] and ya["total"]["key"] == "search_yandex"
    assert ya["total"]["visits"] == 280 and ya["ai"] == [] and ya["engine"] == "yandex"
    go = get(web, "/api/site/traffic-sources", source="google")
    assert [r["key"] for r in go["rows"]] == ["search_google"] and go["total"]["visits"] == 112
    assert go["total"]["previous"]["visits"] == 112  # прежнее окно тоже только Google, не Яндекс
    assert web.get("/api/site/traffic-sources", params={"source": "bing"}).status_code == 422


def test_traffic_sources_custom_range_and_validation(web, db, cid):
    end = today() - timedelta(days=1)
    traffic(db, cid, end - timedelta(days=59), end)
    first, last = end - timedelta(days=9), end - timedelta(days=3)
    body = get(web, "/api/site/traffic-sources", **{"from": first.isoformat(), "to": last.isoformat()})
    assert body["days"] == 7 and body["period"] == {"from": first.isoformat(), "to": last.isoformat()}
    assert body["total"]["visits"] == 210 and body["total"]["previous"]["visits"] == 210
    assert body["previous_period"]["to"] == (first - timedelta(days=1)).isoformat()
    assert body["range"] == {"from": first.isoformat(), "to": last.isoformat()}
    early = get(web, "/api/site/traffic-sources", **{"from": (end - timedelta(days=80)).isoformat(),
                                                     "to": (end - timedelta(days=70)).isoformat()})
    assert early["reason"] == "incomplete_window" and early["total"] is None  # дней нет: не ноль
    for bad in ({"from": first.isoformat()}, {"to": last.isoformat()}, {"from": "x", "to": "y"},
                {"from": last.isoformat(), "to": first.isoformat()}):
        assert web.get("/api/site/traffic-sources", params=bad).status_code == 422


def test_traffic_sources_group_filter_is_unsupported_not_whole_site(web, db, cid):
    end = today() - timedelta(days=1)
    traffic(db, cid, end - timedelta(days=59), end)
    for sc in ("echo", "rest"):
        body = get(web, "/api/site/traffic-sources", scope=sc)
        assert (body["status"], body["reason"]) == ("no_data", "scope_unsupported")
        assert body["scope"]["supported"] is False and body["scope"]["reason"] == "no_source_split"
        assert body["rows"] == [] and body["total"] is None
    assert get(web, "/api/site/traffic-sources")["scope"]["supported"] is True
    assert web.get("/api/site/traffic-sources", params={"scope": "x"}).status_code == 422


def test_snapshot_error_stays_error_under_scope(web, db, cid):
    a = published(db, cid, "a", today() - timedelta(days=60), url="https://example.ru/blog/a/")
    snapshot(db, cid, "google_search", "28", {}, {"impressions": 1000, "clicks": 50},
             pages=[(a, {"impressions": 200, "clicks": 12})])
    row = db.get(ArticleWindow, (cid, "google_search", "28"))
    row.status, row.error, row.fetched_at, row.day_from, row.day_to = "error", "timeout", None, None, None
    db.commit()
    body = periods(web, "google_search", "28", scope="echo")
    assert body["status"] == "error" and body["current"] is None and body["scope"]["supported"] is True


def yandex_world(db, cid, end, days=56):
    """Окончательные дни Вебмастера и мониторинга за days дней до end включительно."""
    put(db, cid, "search", end - timedelta(days=59), end, lambda i: {"impressions": 1000, "clicks": 50})
    for i in range(days):
        d = end - timedelta(days=days - 1) + timedelta(days=i)
        db.add(YandexQaDay(client_id=cid, day=d, subject=HOST, read_at=now(), read_age=5, impressions=1000, clicks=50))
    db.commit()


def search_rows(db, cid, pid, first, last, imp=10, clk=2):
    d = first
    while d <= last:
        db.add(ArticleSearchDay(publication_id=pid, day=d, client_id=cid, subject=HOST, impressions=imp, clicks=clk))
        d += timedelta(days=1)
    db.commit()


def test_yandex_echo_without_articles_is_no_data_not_zero(web, db, cid, monkeypatch):
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3)
    yandex_world(db, cid, today() - timedelta(days=3))
    body = periods(web, "search", "28", scope="echo")
    assert (body["status"], body["reason"], body["current"], body["days"]) == ("no_data", "no_articles", None, [])


def test_yandex_echo_keeps_closed_source_status_and_reason(web, db, cid, monkeypatch):
    """Яндекс не подключен или не выбран сайт в Вебмастере: под фильтром статус и причина сайта, а не общее «нет данных»
    (экран по ним пишет, что сделать, и ведет в «Подключения»)."""
    from echo_api.models import Connection
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3)
    published(db, cid, "a", today() - timedelta(days=20), url="https://example.ru/blog/a/")
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.webmaster_host_id = None
    db.commit()
    body = periods(web, "search", "28", scope="echo")
    assert (body["status"], body["reason"], body["current"]) == ("no_data", "host_not_selected", None)
    assert body["scope"]["reason"] == "host_not_selected"
    for c in db.scalars(select(Connection).where(Connection.client_id == cid, Connection.provider == "yandex")):
        c.status = "revoked"
    db.commit()
    body = periods(web, "search", "28", scope="echo")
    assert (body["status"], body["reason"], body["current"]) == ("not_connected", "not_connected", None)


def test_yandex_echo_ignores_other_clients_and_withdrawn_articles_and_counts_not_covered(web, db, cid, monkeypatch):
    from echo_api.models import Client
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3)
    end = today() - timedelta(days=3)
    yandex_world(db, cid, end)
    first = end - timedelta(days=55)
    live = published(db, cid, "live", today() - timedelta(days=80), url="https://example.ru/blog/live/")
    gone = published(db, cid, "gone", today() - timedelta(days=80), url="https://example.ru/blog/gone/", withdrawn=True)
    lost = published(db, cid, "lost", today() - timedelta(days=80), url="https://example.ru/blog/lost/")
    search_rows(db, cid, live, first, end, 10, 2)
    search_rows(db, cid, gone, first, end, 100, 20)  # снятая статья в сумму не входит
    search_rows(db, cid, lost, first, end - timedelta(days=1), 1, 0)  # в чтение не вошла за последний день
    other = Client(name="Другой", slug="other-client")
    db.add(other)
    db.commit()
    db.add(Site(client_id=other.id, url="https://other.ru", engine="wordpress"))
    db.commit()
    x = published(db, other.id, "x", today() - timedelta(days=80), url="https://other.ru/x/")
    search_rows(db, other.id, x, first, end, 99, 9)
    body = periods(web, "search", "28", scope="echo")
    assert body["current"]["values"]["impressions"] == 307 and body["current"]["values"]["clicks"] == 56
    assert body["scope"]["articles"] == 2 and body["scope"]["not_covered"] == 1  # live и lost; lost без строки за день


def test_yandex_echo_before_first_article_is_not_zero_and_not_compared(web, db, cid, monkeypatch):
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3)
    end = today() - timedelta(days=3)
    yandex_world(db, cid, end)
    a = published(db, cid, "a", end - timedelta(days=9), url="https://example.ru/blog/a/")  # вышла 10 дней назад
    search_rows(db, cid, a, end - timedelta(days=9), end, 10, 2)
    body = periods(web, "search", "28", scope="echo")
    assert body["status"] == "ok" and body["current"]["values"]["impressions"] == 100
    assert body["current"]["days_without_articles"] == 18 and body["scope"]["data_from"] == (
        end - timedelta(days=9)).isoformat()
    assert body["previous"] is None and body["changes"] is None and body["compare_reason"] == "before_first_article"
    assert [p["state"] for p in body["days"]][:2] == ["empty", "empty"] and body["days"][0]["values"] is None


def test_yandex_echo_older_than_stored_history_says_so(web, db, cid, monkeypatch):
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3)
    end = today() - timedelta(days=3)
    yandex_world(db, cid, end)
    published(db, cid, "a", today() - timedelta(days=200), url="https://example.ru/blog/a/")
    body = periods(web, "search", "90", scope="echo")
    assert (body["status"], body["reason"], body["current"]) == ("no_data", "older_than_history", None)
    assert body["scope"]["supported"] is True and body["scope"]["text"]
    assert periods(web, "search", "start", scope="echo")["reason"] in ("older_than_history", "start_unknown",
                                                                      "not_collected_yet")


def test_baseline_not_offered_for_period_before_the_baseline(web, db, cid):
    end = today() - timedelta(days=3)
    make_baseline(db, cid, {"visits": 28, "visits_no_robots": 28})  # исходный срез кончается за 187 дней до end
    base = scope_mod.baseline_block(db, cid, "goals", "custom", {"current": {
        "from": (end - timedelta(days=300)).isoformat(), "to": (end - timedelta(days=250)).isoformat(), "days": 50,
        "values": {"visits": 100, "visits_no_robots": 90, "leads": None}}})
    assert (base["status"], base["reason"], base["changes"]) == ("no_data", "before_baseline", None)


def test_markers_of_foreign_publication_never_leak(web, db, cid):
    from echo_api.models import Client
    other = Client(name="Другой", slug="other-client")
    db.add(other)
    db.commit()
    db.add(Site(client_id=other.id, url="https://other.ru", engine="wordpress"))
    db.commit()
    x = published(db, other.id, "x", today() - timedelta(days=3), url="https://other.ru/x/")
    # такую правку база отклоняет (миграция 0166), но старая строка могла остаться: кладем ее в обход ключа
    db.execute(text("SET LOCAL session_replication_role = replica"))
    edit(db, cid, x, "https://other.ru/x/")
    assert db.scalar(select(SiteEdit).where(SiteEdit.client_id == cid)).publication_id == x
    body = get(web, "/api/site/health/markers", period="28")
    assert body["markers"] == []


def test_markers_skip_unpublished_rows_and_future_range(web, db, cid):
    row = published(db, cid, "a", today() - timedelta(days=3), url="https://example.ru/blog/a/")
    db.get(Publication, row).status = "pending"
    db.commit()
    assert get(web, "/api/site/health/markers", period="28")["markers"] == []
    tomorrow = (today() + timedelta(days=1)).isoformat()
    assert web.get("/api/site/health/markers", params={"period": "custom", "from": tomorrow, "to": tomorrow}
                   ).status_code == 422


def test_custom_range_length_limit_and_future_boundary(web, db, cid):
    end = today()
    ok = (end - timedelta(days=365)).isoformat()
    assert web.get("/api/site/health/periods", params={"source": "goals", "period": "custom", "from": ok,
                                                      "to": end.isoformat()}).status_code == 200  # ровно 366 дней
    too_long = (end - timedelta(days=366)).isoformat()
    r = web.get("/api/site/health/periods", params={"source": "goals", "period": "custom", "from": too_long,
                                                    "to": end.isoformat()})
    assert r.status_code == 422 and r.json()["error"] == "range_too_long"
    day = (end + timedelta(days=1)).isoformat()
    r = web.get("/api/site/health/periods", params={"source": "goals", "period": "custom", "from": day, "to": day})
    assert r.status_code == 422 and r.json()["error"] == "bad_range"  # одна дата в будущем, длина не при чем


def test_scope_rest_is_none_when_articles_exceed_site(web, db, cid):
    a = published(db, cid, "a", today() - timedelta(days=60), url="https://example.ru/blog/a/")
    snapshot(db, cid, "google_search", "28", {}, {"impressions": 1000, "clicks": 5},
             pages=[(a, {"impressions": 200, "clicks": 12})])  # клики статей больше клика сайта: противоречие
    rest = periods(web, "google_search", "28", scope="rest")
    assert rest["current"]["values"] == {"clicks": None}


def test_traffic_sources_days_with_range_is_rejected(web, db, cid):
    end = today() - timedelta(days=1)
    traffic(db, cid, end - timedelta(days=59), end)
    params = {"days": 7, "from": (end - timedelta(days=9)).isoformat(), "to": (end - timedelta(days=3)).isoformat()}
    assert web.get("/api/site/traffic-sources", params=params).status_code == 422
