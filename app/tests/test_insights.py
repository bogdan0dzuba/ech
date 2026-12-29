"""Блок «Что изменилось и что делать» (docs/WHAT-CHANGED.md, GET /api/site/health/insights).
Внешние сервисы не вызываются: числа кладутся в site_metric_history так же, как их пишут сборщики."""
import json
from datetime import datetime, time, timedelta

import pytest
from helpers import ORIGIN, sign_in, stable_text
from sqlalchemy import delete, select
from test_metric_days import COUNTER, cid_of, put, today

from echo_api import insights as ins
from echo_api import lead_goals, search_updates
from echo_api import site_health as sh
from echo_api import yandex_oauth as y
from echo_api.models import Connection, Site, SiteMetric, SiteMetricHistory

H = {"Origin": ORIGIN}
HOST = "https:example.ru:443"
INDEXING = {"articles_published": 0, "articles_in_search": 0, "articles_not_in_search_14d": 0, "pages_in_search": 55}


@pytest.fixture
def client(web, db, gw):
    sign_in(web)
    cid = cid_of(db)
    db.add(Site(client_id=cid, url="https://example.ru", engine="wordpress", metrika_counter_id=COUNTER,
                webmaster_host_id=HOST, wm_state="VERIFIED"))
    db.commit()
    return cid


def insights(web, period="28"):
    r = web.get("/api/site/health/insights?period=%s" % period)
    assert r.status_code == 200, r.text
    return r.json()


def search_days(db, cid, prev, cur, shows=(1000, 1000), pos=(10.0, 10.0)):
    """56 дней поиска Яндекса по сегодня минус 3: прошлые 28 дней по prev кликов в день, нынешние по cur."""
    end = today() - timedelta(days=3)
    put(db, cid, "search", end - timedelta(days=55), end - timedelta(days=28),
        lambda i: {"impressions": shows[0], "clicks": prev, "avg_position": pos[0]}, subject=HOST)
    put(db, cid, "search", end - timedelta(days=27), end,
        lambda i: {"impressions": shows[1], "clicks": cur, "avg_position": pos[1]}, subject=HOST)


def goals_current(db, cid, data=None):
    """Строка «Цели и визиты» как после сбора Метрики: статус источника ok."""
    end = datetime.combine(today() - timedelta(days=3), time(23), sh.MSK)
    sh.record(db, cid, "goals", str(COUNTER), data or {"visits_no_robots": 500, "visits": 600},
              period_from=end - timedelta(days=27), period_to=end)
    db.commit()


def codes(body, key="changes"):
    return [(c["code"], c["source"]) for c in body[key]]


# ---- правила чисел ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("now_v,before,expect", [
    (130, 100, False),  # +30%, но разница 30 не больше 2 * sqrt(230) = 30.3: обычное колебание
    (131, 100, True),
    (21, 30, False),  # -30% на малых числах: шум
    (1080, 1000, False),  # +8%: меньше порога доли
    (1100, 1000, True),  # 10%, разница 100 больше 2 * sqrt(2100) = 91.7
    (1099, 1000, False),  # 9.9%: меньше 10%
    (5, 0, False),  # от нуля доли нет
])
def test_notable_needs_share_and_more_than_usual_fluctuation(now_v, before, expect):
    assert ins.notable(now_v, before) is expect


def test_classify_small_base_and_missing():
    assert ins.classify("clicks", 15, 10)["trend"] == "small_base"  # меньше 20 кликов в прошлом периоде
    assert ins.classify("clicks", 15, None) is None and ins.classify("clicks", None, 30) is None  # нет данных не ноль
    ch = ins.classify("clicks", 0, 400)
    assert (ch["trend"], ch["pct"]) == ("down", -100.0)


# ---- ответ API ----------------------------------------------------------------------------------------------------

def test_drop_gives_change_and_check_without_cause(web, db, client):
    search_days(db, client, prev=40, cur=20)  # 1120 -> 560 переходов: -50%
    body = insights(web)
    assert body["status"] == "ok" and body["period"] == "28"
    ch = body["changes"][0]
    assert (ch["code"], ch["source"], ch["trend"], ch["pct"], ch["before"], ch["now"]) == (
        "volume", "search", "down", -50.0, 1120, 560)
    assert ch["text"] == "Переходы из поиска Яндекса снизились на 50%: было 1 120, стало 560."
    act = [a for a in body["actions"] if a["code"] == "drop_check"]
    assert len(act) == 1 and act[0]["kind"] == "check" and act[0]["link"] == "/analytics?tab=indexing"
    assert "Причину по собранным данным определить нельзя" in act[0]["text"]
    assert body["nothing_to_do"] is False


def test_small_drop_and_noise_do_not_ask_to_check(web, db, client):
    search_days(db, client, prev=40, cur=32)  # -20%: заметно, но меньше порога проверки 30%
    body = insights(web)
    assert body["changes"][0]["trend"] == "down"
    assert not [a for a in body["actions"] if a["code"] == "drop_check"]


def test_flat_change_is_named_flat_and_nothing_to_do(web, db, client):
    search_days(db, client, prev=40, cur=41)
    body = insights(web)
    assert body["changes"][0]["trend"] == "flat"
    assert body["changes"][0]["text"].startswith("Переходы из поиска Яндекса: без заметных изменений (+2,5%")
    assert body["actions"] == [] and body["nothing_to_do"] is True


def test_small_clicks_fall_back_to_impressions(web, db, client):
    """Переходов мало для процента (прошлые 28 дней меньше 20), показов хватает: говорим о показах."""
    end = today() - timedelta(days=3)
    put(db, client, "search", end - timedelta(days=55), end - timedelta(days=28),
        lambda i: {"impressions": 10, "clicks": 0 if i % 2 else 1}, subject=HOST)
    put(db, client, "search", end - timedelta(days=27), end,
        lambda i: {"impressions": 20, "clicks": 1}, subject=HOST)
    ch = insights(web)["changes"][0]
    assert (ch["metric"], ch["trend"], ch["before"], ch["now"]) == ("impressions", "up", 280, 560)


def test_position_needs_shows_and_one_step(web, db, client):
    search_days(db, client, prev=40, cur=41, shows=(100, 100), pos=(12.0, 9.5))
    pos = [c for c in insights(web)["changes"] if c["code"] == "position"]
    assert len(pos) == 1 and pos[0]["trend"] == "up" and pos[0]["delta"] == -2.5
    assert "стала выше на 2,5: было 12, стало 9,5" in pos[0]["text"]
    db.execute(sh.SiteMetricHistory.__table__.delete())
    db.commit()
    search_days(db, client, prev=40, cur=41, shows=(100, 100), pos=(12.0, 11.5))  # полпозиции: не называем
    assert not [c for c in insights(web)["changes"] if c["code"] == "position"]


def test_incomplete_period_is_not_compared_and_not_zero(web, db, client):
    end = today() - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=9), end, lambda i: {"visits": 10, "visits_no_robots": 8})
    body = insights(web)
    miss = [m for m in body["not_compared"] if m["source"] == "goals"]
    assert miss and miss[0]["reason"] in ("history_short", "incomplete_period")
    assert ("volume", "goals") not in codes(body)
    assert body["status"] == "no_data" and body["nothing_to_do"] is False


def test_history_short_names_date(web, db, client):
    """Метрика без строк до какой-то даты (счетчика не было), все дни прочитаны: «числа есть только с»."""
    end = today() - timedelta(days=3)
    since = end - timedelta(days=9)
    put(db, client, "goals", end - timedelta(days=55), end,
        lambda i: None if i < 46 else {"visits": 10, "visits_no_robots": 8})
    miss = [m for m in insights(web)["not_compared"] if m["source"] == "goals"]
    assert miss[0]["reason"] == "history_short"
    assert since.strftime("%d.%m.%Y") in miss[0]["text"]


def test_lead_goals_not_chosen_asks_client_once(web, db, client):
    goals_current(db, client)
    body = insights(web)
    act = [a for a in body["actions"] if a["code"] == "lead_goals"]
    assert len(act) == 1 and act[0]["kind"] == "client" and act[0]["link"] == "/settings#lead-goals"
    site = db.scalar(select(Site))
    site.lead_goal_ids, site.lead_goals_counter = [11], COUNTER
    db.commit()
    assert lead_goals.chosen(site) == [11]
    assert not [a for a in insights(web)["actions"] if a["code"] == "lead_goals"]


@pytest.mark.parametrize("ids,mark,asked", [([], None, 0), (None, "no_goals", 0), (None, "unclear", 1)])
def test_goals_are_asked_for_only_when_there_is_something_to_mark(web, db, client, ids, mark, asked):
    """Человек сам оставил пусто или целей в счетчике нет: просьба «отметьте цели» пустая (Issue #2005)."""
    goals_current(db, client)
    site = db.scalar(select(Site))
    site.lead_goal_ids, site.lead_goals_counter, site.lead_goals_auto = ids, COUNTER, mark
    db.commit()
    assert len([a for a in insights(web)["actions"] if a["code"] == "lead_goals"]) == asked


def test_leads_change_compared_when_chosen(web, db, client):
    site = db.scalar(select(Site))
    site.lead_goal_ids, site.lead_goals_counter = [11], COUNTER
    db.commit()
    fp = lead_goals.fingerprint([11])
    end = today() - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=55), end - timedelta(days=28),
        lambda i: {"visits": 100, "visits_no_robots": 90, "leads": 1, "leads_set": fp})
    put(db, client, "goals", end - timedelta(days=27), end,
        lambda i: {"visits": 100, "visits_no_robots": 90, "leads": 2, "leads_set": fp})
    leads = [c for c in insights(web)["changes"] if c["code"] == "leads"]
    assert leads[0]["trend"] == "up" and leads[0]["text"].startswith("Число заявок выросло на 100%")


def test_reconnect_when_yandex_needs_action(web, db, client):
    goals_current(db, client)
    conn = db.scalar(select(Connection).where(Connection.client_id == client, Connection.provider == "yandex"))
    conn.status = "needs_action"
    db.commit()
    acts = insights(web)["actions"]
    assert acts[0]["code"] == "reconnect" and acts[0]["kind"] == "client" and acts[0]["link"] == "/connect"
    assert len([a for a in acts if a["code"] == "reconnect"]) == 1  # одно на поставщика, не на каждый источник


def test_indexing_points_at_period_edges(web, db, client):
    site = db.scalar(select(Site))
    subj = sh.subject_of("indexing", site)
    end = today() - timedelta(days=3)
    for day, pages in ((end - timedelta(days=28), 400), (end - timedelta(days=1), 300)):
        sh.record(db, client, "indexing", subj, dict(INDEXING, pages_in_search=pages),
                  fetched_at=datetime.combine(day, time(9), sh.MSK))
    db.commit()
    search_days(db, client, prev=40, cur=20)
    body = insights(web)
    idx = [c for c in body["changes"] if c["code"] == "indexing"]
    assert len(idx) == 1 and (idx[0]["before"], idx[0]["now"], idx[0]["trend"]) == (400, 300, "down")
    drop = [a for a in body["actions"] if a["code"] == "drop_check"][0]
    assert "страниц в поиске Яндекса за эти даты стало меньше" in drop["text"]


def test_articles_not_in_search(web, db, client):
    site = db.scalar(select(Site))
    sh.record(db, client, "indexing", sh.subject_of("indexing", site),
              dict(INDEXING, articles_published=5, articles_in_search=2, articles_not_in_search_14d=3))
    db.commit()
    act = [a for a in insights(web)["actions"] if a["code"] == "articles_not_in_search"]
    assert len(act) == 1 and "дольше 14 дней: 3." in act[0]["text"]


def test_context_events_are_not_called_cause(web, db, client, monkeypatch):
    search_days(db, client, prev=40, cur=41)
    end = today() - timedelta(days=3)
    event = {"id": "y1", "platform": "yandex", "title": "Обновление алгоритма", "event_date": end.isoformat(),
             "end_date": None, "importance": "major", "status": "", "link": "/obnovleniya/yandex/#y1"}
    minor = dict(event, id="y2", importance="minor")
    monkeypatch.setattr(search_updates, "week_events", lambda first, last, today: [event, minor])
    ctx = insights(web)["context"]
    assert [e["id"] for e in ctx["events"]] == ["y1"]
    assert ctx["text"].endswith("Совпадение по времени не доказывает причину.")
    assert "Обновление алгоритма" in ctx["text"]


def test_bad_period_is_422(web, db, client):
    assert web.get("/api/site/health/insights?period=7").status_code == 422


def test_support_mode_sees_no_google_insights(web, db, gw, monkeypatch):
    from fastapi.testclient import TestClient

    from echo_api.main import app
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    pid = petr.get("/api/me").json()["client"]["id"]
    db.add(Site(client_id=pid, url="https://example.ru", engine="wordpress", metrika_counter_id=COUNTER,
                gsc_site_url="sc-domain:example.ru"))
    db.add(Connection(client_id=pid, provider="google", provider_uid="", status="active",
                      scopes="https://www.googleapis.com/auth/webmasters.readonly"))
    db.commit()
    end = today() - timedelta(days=3)
    put(db, pid, "google_search", end - timedelta(days=55), end - timedelta(days=28),
        lambda i: {"impressions": 3331, "clicks": 70, "ctr": 2.1, "avg_position": 4.0}, subject="sc-domain:example.ru")
    put(db, pid, "google_search", end - timedelta(days=27), end,
        lambda i: {"impressions": 3331, "clicks": 30, "ctr": 0.9, "avg_position": 4.0}, subject="sc-domain:example.ru")
    own = insights(petr)
    assert ("volume", "google_search") in codes(own)
    assert web.post("/api/support/start", json={"client_id": pid, "reason": "проверка выводов"},
                    headers=H).status_code == 200
    seen = insights(web)
    assert seen["google_hidden"] is True
    assert all(c["system"] != "google" for c in seen["changes"] + seen["actions"])
    assert str(70 * 28) not in stable_text(seen) and str(30 * 28) not in stable_text(seen)


def test_source_with_read_error_is_named_not_silent(web, db, client):
    """З1 приемки PR 871: сбор отказал (дней нет, строка источника error): «Не сравнивали» с причиной, и «ничего делать
    не нужно» не пишется, пока источник не читается."""
    search_days(db, client, prev=40, cur=41)  # Яндекс сравнен, поводов нет
    sh.record_error(db, client, "goals", str(COUNTER), "forbidden")
    db.commit()
    body = insights(web)
    miss = [m for m in body["not_compared"] if m["source"] == "goals"]
    assert miss and miss[0]["status"] == "error" and "не прочитаны" in miss[0]["text"]
    assert body["actions"] == [] and body["nothing_to_do"] is False


def test_source_without_rows_is_named_not_silent(web, db, client):
    """С4 приемки PR 876: сервис ответил без строк (Метрика без единого визита, Search Console и GA4 без строк),
    дней нет. periods отдает причину metrika_no_visits / google_no_rows; блок называет источник в «Не сравнивали», а не
    выкидывает его молча и не пишет ноль."""
    search_days(db, client, prev=40, cur=41)
    site = db.scalar(select(Site))
    site.gsc_site_url, site.ga4_property_id = "sc-domain:example.ru", "properties/123"
    db.add(Connection(client_id=client, provider="google", provider_uid="", status="active",
                      scopes="https://www.googleapis.com/auth/webmasters.readonly "
                             "https://www.googleapis.com/auth/analytics.readonly"))
    db.commit()
    sh.record_error(db, client, "goals", str(COUNTER), "no_rows")
    sh.record_error(db, client, "google_search", "sc-domain:example.ru", "no_rows")
    sh.record_error(db, client, "google_traffic", "properties/123", "no_rows")
    db.commit()
    body = insights(web)
    miss = {m["source"]: m for m in body["not_compared"]}
    assert (miss["goals"]["reason"], miss["goals"]["status"]) == ("metrika_no_visits", "no_data")
    assert "не зафиксировала визитов" in miss["goals"]["text"]
    for key in ("google_search", "google_traffic"):  # одна причина у Search Console и GA4: текст без имени сервиса
        assert (miss[key]["reason"], miss[key]["status"]) == ("google_no_rows", "no_data")
        assert miss[key]["text"] == "Google не вернул строк за период"
    assert not [c for c in body["changes"] if c["source"] in ("goals", "google_search", "google_traffic")]


def test_internal_read_failure_is_named(web, db, client, monkeypatch):
    from echo_api import metric_days as md
    search_days(db, client, prev=40, cur=41)
    real = md.periods

    def broken(db_, cid, key, period, **kw):
        if key == "goals":
            raise RuntimeError("boom")
        return real(db_, cid, key, period, **kw)
    monkeypatch.setattr(md, "periods", broken)
    body = insights(web)
    miss = [m for m in body["not_compared"] if m["source"] == "goals"]
    assert miss and (miss[0]["reason"], miss[0]["status"]) == ("internal", "error")
    assert miss[0]["text"] == "числа не прочитаны из-за сбоя сервиса"
    assert "boom" not in json.dumps(body) and body["nothing_to_do"] is False


def test_leads_drop_check_text(web, db, client):
    site = db.scalar(select(Site))
    site.lead_goal_ids, site.lead_goals_counter = [11], COUNTER
    db.commit()
    fp = lead_goals.fingerprint([11])
    end = today() - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=55), end - timedelta(days=28),
        lambda i: {"visits": 100, "visits_no_robots": 90, "leads": 2, "leads_set": fp})
    put(db, client, "goals", end - timedelta(days=27), end,
        lambda i: {"visits": 100, "visits_no_robots": 90, "leads": 1, "leads_set": fp})
    drop = [a for a in insights(web)["actions"] if a["code"] == "drop_check" and a["source"] == "goals"]
    assert drop and drop[0]["text"].startswith("Число заявок снизилось на 50%. Причину")


# ---- границы и защиты (приемка «сломай» PR 871, С5) ---------------------------------------------------------------

def test_support_never_gets_google_reconnect():
    """Решение 110: поддержке пункт переподключения Google не показывается, клиенту показывается."""
    health = {"sources": [{"key": "google_search", "status": "action_required"},
                          {"key": "search", "status": "action_required"}]}
    seen = [(a["code"], a["system"]) for a in ins._actions([], health, None, hide_google=True)]
    assert seen == [("reconnect", "yandex")]
    own = [(a["code"], a["system"]) for a in ins._actions([], health, None, hide_google=False)]
    assert ("reconnect", "google") in own and ("reconnect", "yandex") in own


def test_withdrawn_article_not_counted_in_period(web, db, client):
    from test_publisher import new_article, pub

    from echo_api.models import Article
    end = today() - timedelta(days=3)
    for n, withdrawn in ((1, False), (2, True)):
        aid = new_article(db, client, slug="st-%d" % n)
        row = pub(db, aid)
        row.status, row.url = "published", "https://example.ru/st-%d/" % n
        row.published_at = datetime.combine(end - timedelta(days=5), time(9), sh.MSK)
        if withdrawn:
            db.get(Article, aid).withdrawn_at = datetime.combine(end, time(9), sh.MSK)
    db.commit()
    assert ins._published_in(db, client, end - timedelta(days=27), end) == 1


def test_noise_boundary_is_strict():
    # разница ровно на пороге шума не заметна: 2 * sqrt(было + стало) = 20 при было + стало = 100
    assert ins.notable(60, 40) is False  # разница 20 = 2 * sqrt(100): не больше порога
    assert ins.notable(61, 40) is True


def test_small_base_boundary():
    assert ins.classify("clicks", 40, 19)["trend"] == "small_base"
    assert ins.classify("clicks", 40, 20)["trend"] != "small_base"  # ровно 20 в прошлом периоде: процент есть


def test_drop_check_from_exactly_30_percent():
    def ch(pct):
        return {"code": "volume", "source": "search", "system": "yandex", "label": "Переходы из поиска Яндекса",
                "trend": "down", "pct": pct}
    assert [a["code"] for a in ins._actions([ch(-30.0)], {"sources": []}, None, False)] == ["drop_check"]
    assert ins._actions([ch(-29.9)], {"sources": []}, None, False) == []


def test_position_boundaries():
    def pos(a, b, shows=(50, 50)):
        return ins._position("search", "yandex", "x", {"avg_position": a, "impressions": shows[0]},
                             {"avg_position": b, "impressions": shows[1]}, {})
    assert pos(9.0, 10.0) is not None  # ровно 1,0 и ровно 50 показов: называется
    assert pos(9.1, 10.0) is None
    assert pos(9.0, 10.0, (50, 49)) is None


def test_indexing_point_edge_days(web, db, client):
    """Точка у края периода берется не дальше 7 дней от края: на 7-й день назад уже нет."""
    site = db.scalar(select(Site))
    subj = sh.subject_of("indexing", site)
    end = today() - timedelta(days=3)
    first = end - timedelta(days=27)

    def points(back: int):
        # сборы идут по порядку времени: запись старше легшей сборщик отбрасывает (record -> False)
        db.execute(delete(SiteMetricHistory).where(SiteMetricHistory.client_id == client))
        db.execute(delete(SiteMetric).where(SiteMetric.client_id == client))
        db.commit()
        assert sh.record(db, client, "indexing", subj, dict(INDEXING, pages_in_search=400),
                         fetched_at=datetime.combine(first - timedelta(days=back), time(9), sh.MSK))
        assert sh.record(db, client, "indexing", subj, dict(INDEXING, pages_in_search=300),
                         fetched_at=datetime.combine(end, time(9), sh.MSK))
        db.commit()
        return ins.indexing_change(db, client, site, first, end)

    assert points(7) is None
    assert points(6)["before"] == 400


def test_goals_without_robot_filter_uses_all_visits(web, db, client):
    """Ж1 «сломай»: визитов без роботов нет (фильтр не прочитан), все визиты есть: сравниваются все визиты."""
    end = today() - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=55), end - timedelta(days=28), lambda i: {"visits": 100})
    put(db, client, "goals", end - timedelta(days=27), end, lambda i: {"visits": 50})
    body = insights(web)
    ch = [c for c in body["changes"] if c["source"] == "goals"]
    assert ch and ch[0]["metric"] == "visits" and ch[0]["label"] == "Все визиты на сайт (без фильтра роботов)"
    assert not [m for m in body["not_compared"] if m["source"] == "goals"]


def test_small_human_visits_not_replaced_by_robot_visits(web, db, client):
    """С6 «сломай»: визитов людей мало (малая база), все визиты с роботами падают на 60%: блок говорит о людях
    «было N, стало M», без процента и без «Проверить»."""
    end = today() - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=55), end - timedelta(days=28),
        lambda i: {"visits": 100, "visits_no_robots": 0})
    put(db, client, "goals", end - timedelta(days=27), end, lambda i: {"visits": 40, "visits_no_robots": 0})
    body = insights(web)
    ch = [c for c in body["changes"] if c["source"] == "goals" and c["code"] == "volume"]
    assert len(ch) == 1 and (ch[0]["metric"], ch[0]["trend"]) == ("visits_no_robots", "small_base")
    assert not [a for a in body["actions"] if a["code"] == "drop_check"]


def test_site_health_failure_keeps_changes(web, db, client, monkeypatch):
    """Ж1 «сломай»: сбой чтения статусов источников не роняет блок, изменения по числам остаются."""
    search_days(db, client, prev=40, cur=20)

    def broken(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(sh, "build", broken)
    body = insights(web)
    assert [c for c in body["changes"] if c["source"] == "search" and c["trend"] == "down"]
    assert not [a for a in body["actions"] if a["code"] in ("reconnect", "lead_goals", "articles_not_in_search")]


# ---- свои даты (решение 879, остаток Issue 865) -------------------------------------------------------------------

def test_custom_range_compares_with_previous_period_of_same_length(web, db, client):
    """Свои даты: те же числа, что у плиток за этот диапазон (periods custom), и прежний период той же длины."""
    search_days(db, client, prev=40, cur=20)
    end = today() - timedelta(days=3)
    first = end - timedelta(days=20)
    rng = {"period": "custom", "from": first.isoformat(), "to": end.isoformat()}
    r = web.get("/api/site/health/insights", params=rng)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["period"] == "custom" and body["range"] == {"from": first.isoformat(), "to": end.isoformat()}
    assert "выбранные даты" in body["caption"]
    tiles = web.get("/api/site/health/periods", params={"source": "search", **rng}).json()
    ch = [c for c in body["changes"] if c["source"] == "search" and c["metric"] == "clicks"][0]
    # 21 день по 20 против прежних 21 дня: 14 дней по 40 и 7 дней по 20
    assert (ch["before"], ch["now"]) == (tiles["previous"]["values"]["clicks"], tiles["current"]["values"]["clicks"])
    assert (ch["before"], ch["now"], ch["trend"]) == (700, 420, "down")


def test_custom_range_without_numbers_keeps_the_chosen_dates(web, db, client):
    first, last = today() - timedelta(days=200), today() - timedelta(days=190)
    body = web.get("/api/site/health/insights", params={"period": "custom", "from": first.isoformat(),
                                                         "to": last.isoformat()}).json()
    assert all(c["code"] != "volume" for c in body["changes"])
    assert body["range"] == {"from": first.isoformat(), "to": last.isoformat()}
    assert any(m["source"] == "search" for m in body["not_compared"])  # нет данных названо, не ноль


@pytest.mark.parametrize("params", [
    {"period": "custom"},
    {"period": "custom", "from": "2026-12-10", "to": "2026-12-01"},
    {"period": "28", "from": "2026-12-01", "to": "2026-12-10"},
    {"period": "custom", "from": "2020-01-01", "to": "2026-12-01"},
    {"period": "custom", "from": "2026-12-01", "to": "2999-01-01"},
])
def test_custom_range_validation_is_422(web, db, client, params):
    assert web.get("/api/site/health/insights", params=params).status_code == 422
