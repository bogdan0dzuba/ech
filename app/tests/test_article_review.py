"""Недельный разбор вышедших статей и возврат выводов в выбор тем (Issue #721, B5.9): входы правил из сохраненных чисел,
части отчета, отдельная часть Google, карточка статьи, баллы групп тем. Google и Яндекс не вызываются."""
import json
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select
from test_article_results import published
from test_metrika_collect import make_client
from test_notify_report import text_of, tick
from test_strategy import build as build_strategy
from test_strategy import card, topic
from test_weekly_report import (  # noqa: F401  (фикстуры и помощники)
    COUNTER,
    HOST,
    NOW,
    W0,
    build,
    cid,
    clock,
    full,
    parts_of,
)
from test_weekly_report_api import GSC, connect_google

from echo_api import article_card, article_contribution, article_reading, article_results, lead_goals, search_updates
from echo_api import article_review as rv
from echo_api import connections as conns
from echo_api import strategy as st
from echo_api import strategy_service as svc
from echo_api import weekly_report as wr
from echo_api.models import (
    ArticleDay,
    ArticleDayPage,
    ArticleSearchDay,
    Publication,
    Site,
    StrategyTopicSet,
    YandexQaDay,
)

TODAY = NOW.date()
END = date(2026, 12, 27)  # воскресенье недели W0, последний окончательный день
BEFORE, AFTER = rv.windows(END)
DAY = timedelta(days=1)


def pick_goals(db, cid):  # noqa: F811
    site = db.scalar(select(Site).where(Site.client_id == cid))
    lead_goals.save(site, [7])
    site.lead_goals_counter = COUNTER
    db.commit()
    return lead_goals.fingerprint([7])


def put_days(db, cid, source, first, last, site, pages=None, leads_set=None, skip=()):  # noqa: F811
    """Дни вклада статей, как их пишет article_days: site и pages[публикация] это пары чисел за каждый день."""
    known = article_results.site_pages(db, cid)
    names = ("impressions", "clicks") if source == "google_search" else ("visits", "leads")
    subject = GSC if source == "google_search" else str(COUNTER)
    for i in range((last - first).days + 1):
        day = first + i * DAY
        if day in skip:
            continue
        seen = article_contribution.pages_in(known, day)
        db.add(ArticleDay(client_id=cid, source=source, day=day, subject=subject, status="ok", attempted_at=NOW,
                          fetched_at=NOW,
                          pages_fp=article_contribution.fingerprint(seen), articles=len(seen), leads_set=leads_set,
                          **{"site_" + n: v for n, v in zip(names, site, strict=True)}))
        db.flush()
        for pid, values in (pages or {}).items():
            db.add(ArticleDayPage(client_id=cid, source=source, day=day, publication_id=pid,
                                  **dict(zip(names, values, strict=True))))
    db.commit()


def put_yandex(db, cid, pid, first, last, shows, clicks, position=3.0, site_clicks=500, skip=(), age=10):  # noqa: F811
    for i in range((last - first).days + 1):
        day = first + i * DAY
        if db.get(YandexQaDay, (cid, day)) is None:
            db.add(YandexQaDay(client_id=cid, day=day, subject=HOST, read_at=NOW, read_age=age, impressions=9000,
                               clicks=site_clicks))
        if day not in skip:
            db.add(ArticleSearchDay(publication_id=pid, day=day, client_id=cid, subject=HOST, impressions=shows,
                                    clicks=clicks, position=position if shows else None))
    db.commit()


def topic_set(db, cid, *topics):  # noqa: F811
    site = db.scalar(select(Site).where(Site.client_id == cid))
    db.add(StrategyTopicSet(id=uuid.uuid4(), client_id=cid, site_id=site.id, site_url=site.url, source="manual",
                            generator="", sha256=uuid.uuid4().hex * 2, brief_sha="a" * 64, topics=list(topics),
                            imported_at=NOW))
    db.commit()


def inputs(db, cid, sources=rv.GENERAL):  # noqa: F811
    db.expire_all()
    return rv.Inputs(db, cid, END, TODAY, sources)


@pytest.fixture
def old(db, full):  # noqa: F811
    """Статья, которая была в поиске оба окна."""
    return published(db, full, "remont-kotla", BEFORE[0] - 5 * DAY)


# ---- окна и входы правил ----------------------------------------------------------------------------------------

def test_windows_are_adjacent_28_days_ending_on_the_week():
    assert (AFTER[1], (AFTER[1] - AFTER[0]).days, (BEFORE[1] - BEFORE[0]).days) == (END, 27, 27)
    assert BEFORE[1] + DAY == AFTER[0]


def test_yandex_threshold_unset_is_no_data_not_zero(db, full, old):  # noqa: F811
    put_yandex(db, full, old, BEFORE[0], END, 10, 1)
    (search,) = inputs(db, full).article(old).search
    assert (search.system, search.reason, search.before) == ("yandex", "not_collected", None)


def test_yandex_ctr_drop_reaches_the_rule(db, full, old, monkeypatch):  # noqa: F811
    monkeypatch.setattr(article_results, "FINAL_DAYS", 7)
    monkeypatch.setattr(search_updates, "ranking_updates", lambda *a, **k: ())
    put_yandex(db, full, old, *BEFORE, 40, 4)
    put_yandex(db, full, old, *AFTER, 40, 1, position=3.2)
    got = rv.for_card(db, full, old, None, TODAY, True)
    assert (got["inputs"], got["status"], got["action"]["code"]) == ("numbers", "recommendation", "retitle")
    basis = got["basis"][0]
    assert (basis["before"]["impressions"], basis["before"]["clicks"], basis["after"]["clicks"]) == (1120, 112, 28)
    assert (basis["before"]["position"], basis["after"]["position"]) == (3.0, 3.2)


@pytest.mark.parametrize("skip,age", [((AFTER[0] + 3 * DAY,), 10), ((), 3)])
def test_yandex_missing_or_not_final_day_is_not_a_partial_sum(db, full, old, monkeypatch, skip, age):  # noqa: F811
    monkeypatch.setattr(article_results, "FINAL_DAYS", 7)
    put_yandex(db, full, old, *BEFORE, 40, 4)
    put_yandex(db, full, old, *AFTER, 40, 1, skip=skip, age=age)
    got = inputs(db, full)
    state = rv.ao._search_state(got.article(old).search[0])
    assert (state["ok"], state["reason"], state["after"]) == (False, "window_incomplete", None)


def test_article_published_inside_previous_window_is_not_compared(db, full, monkeypatch):  # noqa: F811
    monkeypatch.setattr(article_results, "FINAL_DAYS", 7)
    pid = published(db, full, "vnutri", BEFORE[0] + 3 * DAY)
    put_yandex(db, full, pid, BEFORE[0], END, 40, 4)
    assert inputs(db, full).article(pid).search[0].reason == "window_missing"


def test_article_without_rows_is_out_of_yandex_collection(db, full, old, monkeypatch):  # noqa: F811
    monkeypatch.setattr(article_results, "FINAL_DAYS", 7)
    other = published(db, full, "drugaya", BEFORE[0] - 9 * DAY)
    put_yandex(db, full, other, BEFORE[0], END, 40, 4)
    assert inputs(db, full).article(old).search[0].reason == "not_in_collection"


def test_goal_visits_known_only_when_no_goal_reached_and_goal_checked_by_the_site(db, full, old):  # noqa: F811
    other = published(db, full, "drugaya", BEFORE[0] - 9 * DAY)
    fp = pick_goals(db, full)
    put_days(db, full, "metrika", *AFTER, (20, 1), {old: (4, 0), other: (6, 1)}, leads_set=fp)
    got = inputs(db, full)
    a, b = got.article(old).goals, got.article(other).goals
    assert (a.entries, a.goal_visits, a.goal_reaches, a.goal_checked) == (112, 0, 0, True)
    assert (b.entries, b.goal_visits, b.goal_reaches) == (168, None, 28)  # достижения это не визиты с целью


def test_goals_not_chosen_or_missing_day_give_no_goal_numbers(db, full, old):  # noqa: F811
    put_days(db, full, "metrika", *AFTER, (20, None), {old: (4, None)})
    g = inputs(db, full).article(old).goals
    assert (g.entries, g.goal_visits, g.goal_reaches, g.goal_checked) == (112, None, None, False)
    db.execute(ArticleDay.__table__.delete().where(ArticleDay.day == AFTER[0]))
    db.commit()
    assert inputs(db, full).article(old).goals is None


def test_reading_is_used_only_after_the_boundary_is_confirmed(db, full, old, monkeypatch):  # noqa: F811
    assert inputs(db, full).article(old).reading is None
    monkeypatch.setattr(article_reading, "BOUNDARY_CONFIRMED", True)
    monkeypatch.setattr(article_reading, "_week_item", lambda w, *a: {
        "week_start": w.isoformat(), "week_end": (w + 6 * DAY).isoformat(), "state": "ok", "markup": "external",
        "tz": "Europe/Moscow", "views": 50, "full_scroll": 30, "full_read": 20, "seconds": 900})
    r = inputs(db, full).article(old).reading
    assert (r.views, r.full_scroll, r.full_read, r.complete, r.markup_changed) == (200, 120, 80, True, False)


# ---- Google отдельно --------------------------------------------------------------------------------------------

def test_google_drop_after_update_goes_only_to_the_google_part(db, full, old, monkeypatch):  # noqa: F811
    connect_google(db, full)
    ended = AFTER[0] + 2 * DAY
    monkeypatch.setattr(search_updates, "ranking_updates",
                        lambda system, *a, **k: (rv.ao.Update("u1", ended - DAY, ended),) if system == "google" else ())
    put_days(db, full, "google_search", *BEFORE, (5000, 100), {old: (300, 9)})
    put_days(db, full, "google_search", *AFTER, (5000, 95), {old: (300, 4)})
    put_days(db, full, "metrika", BEFORE[0], END, (20, None), {old: (4, None)})
    build(full)
    rows = parts_of(db, full)
    google, general = rows["article_review_google"], rows["article_review"]
    (item,) = google.body["items"]
    assert google.google is True and item["publication_id"] == str(old)
    assert (item["status"], item["action"]["code"]) == ("technical", "check_technical")
    assert item["week"] == {"impressions": 2100, "clicks": 28} and google.body["counts"] == {"technical": 1}
    assert google.body["contribution"]["values"] == {"impressions": 2100, "clicks": 28}
    (own,) = general.body["items"]
    assert general.google is False and own["week"] == {"visits": 28, "leads": None}
    shared = json.dumps([r.body for r in rows.values() if not r.google])
    assert "check_technical" not in shared and "2100" not in shared
    # поддержке часть Google отдается без чисел, отключение Google стирает ее
    seen = wr.week_view(db, full, W0, hide_google=True)["parts"]["article_review_google"]
    assert seen == {"status": "no_data", "reason": "support_hidden", "body": None}
    conns.revoke(db, full, provider=conns.GOOGLE)
    db.commit()
    assert "article_review_google" not in parts_of(db, full) and "article_review" in parts_of(db, full)


def test_card_uses_numbers_and_support_view_ignores_google(db, full, old, monkeypatch):  # noqa: F811
    connect_google(db, full)
    monkeypatch.setattr(search_updates, "ranking_updates", lambda *a, **k: ())
    put_days(db, full, "google_search", *BEFORE, (5000, 100), {old: (300, 9)})
    put_days(db, full, "google_search", *AFTER, (5000, 95), {old: (300, 4)})
    aid = db.get(Publication, old).article_id
    own = article_card.build(db, full, aid, today=TODAY)["recommendation"]
    assert (own["inputs"], own["reason"]["code"]) == ("numbers", "drop_no_update")
    seen = article_card.build(db, full, aid, hide_google=True, today=TODAY)["recommendation"]
    assert (seen["inputs"], seen["status"]) == ("age_only", "no_data")


# ---- недельный отчет --------------------------------------------------------------------------------------------

def test_week_contribution_compares_with_previous_week(db, full, old):  # noqa: F811
    fp = pick_goals(db, full)
    put_days(db, full, "metrika", AFTER[0], W0 - DAY, (10, 1), {old: (4, 0)}, leads_set=fp)
    put_days(db, full, "metrika", W0, END, (12, 1), {old: (6, 1)}, leads_set=fp)
    build(full)
    rows = parts_of(db, full)
    got = rows["articles"].body["contribution"]
    assert got["status"] == "ok"
    assert (got["values"], got["previous"]) == ({"visits": 42, "leads": 7}, {"visits": 28, "leads": 0})
    assert got["changes"]["visits"]["pct"] == 50.0 and got["share"]["visits"] == 50.0
    (item,) = rows["article_review"].body["items"]
    assert item["week"] == {"visits": 42, "leads": 7} and item["changes"]["visits"]["delta"] == 14


def test_missing_day_of_the_week_gives_no_contribution_number(db, full, old):  # noqa: F811
    put_days(db, full, "metrika", AFTER[0], END, (10, None), {old: (4, None)}, skip=(W0 + DAY,))
    build(full)
    rows = parts_of(db, full)
    got = rows["articles"].body["contribution"]
    assert (got["status"], got["reason"], got["values"]) == ("no_data", "days_missing", None)
    assert rows["article_review"].body["items"][0]["week"] is None


def test_young_article_waits_and_later_one_is_not_in_the_week(db, full):  # noqa: F811
    young = published(db, full, "novaya", W0 + DAY)
    published(db, full, "zavtra", END + DAY)
    withdrawn = published(db, full, "snyata", W0 - 40 * DAY, withdrawn=True)
    build(full)
    body = parts_of(db, full)["article_review"].body
    assert body["articles"] == 1 and [i["publication_id"] for i in body["items"]] == [str(young)]
    assert body["items"][0]["reason"]["code"] == "too_young" and str(withdrawn) not in json.dumps(body)


def test_no_articles_is_no_data_with_reason(db, full):  # noqa: F811
    build(full)
    row = parts_of(db, full)["article_review"]
    assert (row.status, row.body["reason"], row.body["items"]) == ("no_data", "no_articles", [])


def test_part_has_no_titles_and_no_addresses_and_is_capped(db, full, monkeypatch):  # noqa: F811
    monkeypatch.setattr(rv, "MAX_ITEMS", 2)
    for i in range(3):
        published(db, full, "tema-%d" % i, BEFORE[0] - (i + 1) * DAY)
    build(full)
    body = parts_of(db, full)["article_review"].body
    assert body["articles"] == 3 and len(body["items"]) == 2 and sum(body["counts"].values()) == 3
    assert "example.ru" not in json.dumps(body) and "tema-" not in json.dumps(body)


def test_two_clients_do_not_see_each_other(db, full, old):  # noqa: F811
    other = make_client(db, n=2, counter=222, webmaster_host_id="https:site2.example.ru:443", wm_state="VERIFIED")
    foreign = published(db, other, "chuzhaya", BEFORE[0] - 5 * DAY)
    put_days(db, other, "metrika", *AFTER, (99, None), {foreign: (77, None)})
    topic_set(db, other, topic("чужая", cluster="Чужое"))
    got = inputs(db, full)
    assert foreign not in got.pages and got.article(old).goals is None
    build(full)
    assert str(foreign) not in json.dumps([r.body for r in parts_of(db, full).values()])
    assert rv.topic_feedback(db, full, TODAY)["clusters"] == {}


def test_week_waits_for_article_days_only_if_they_were_collected(db, full, old):  # noqa: F811
    assert "articles" not in wr.sources_complete(db, full, END)[1]  # дни статей еще не собирались: не ждем
    put_days(db, full, "metrika", *AFTER, (10, None), skip=(END,))
    assert "articles" in wr.sources_complete(db, full, END)[1]
    put_days(db, full, "metrika", END, END, (10, None))
    assert "articles" not in wr.sources_complete(db, full, END)[1]


def test_telegram_names_visits_and_review_totals_without_google(db, full, old):  # noqa: F811
    put_days(db, full, "metrika", AFTER[0], END, (10, None), {old: (4, None)})
    chat = tick(db, full)
    build(full)
    t = text_of(db, chat)
    assert "Визиты из поиска на наши статьи (Метрика): 28, было 28, без изменений" in t
    assert "Разбор статей: " in t and "ё" not in t


# ---- обновления поиска ------------------------------------------------------------------------------------------

def test_ranking_updates_take_launched_search_events_only(tmp_path):
    base = tmp_path / "records" / "google"
    base.mkdir(parents=True)

    def rec(name, **kw):
        data = {"id": name, "platform": "google", "category": "core", "event_date": "2026-12-10", "end_date": None,
                "editorial_status": "published", "published_at": "2026-12-11", "status": "completed"} | kw
        (base / (name + ".json")).write_text(json.dumps(data), encoding="utf-8")

    rec("done", end_date="2026-12-12")
    rec("running", status="rolling_out")
    rec("note", status="published")
    rec("announced", status="announced")
    rec("reports", category="analytics")
    rec("draft", editorial_status="draft")
    rec("later", published_at="2027-01-10")
    rec("other", platform="yandex")
    got = {u.id: u.end_date for u in search_updates.ranking_updates("google", *AFTER, TODAY, base.parent)}
    assert got == {"done": date(2026, 12, 12), "running": None, "note": date(2026, 12, 10)}
    # событие одного дня раньше окна не попадает, незаконченное попадает
    got = search_updates.ranking_updates("google", date(2026, 12, 11), END, TODAY, base.parent)
    assert {u.id for u in got} == {"done", "running"}


# ---- обратная связь в выбор тем ---------------------------------------------------------------------------------

FIRST90 = END - 89 * DAY


def test_feedback_raises_and_lowers_groups(db, full):  # noqa: F811
    fp = pick_goals(db, full)
    topic_set(db, full, topic("remont a", cluster="Ремонт котла"), topic("vybor a", cluster="Выбор"),
              topic("redko a", cluster="Редко"),
              *[topic("tiho %s" % x, cluster="Тихо") for x in "abc"])
    long_ago = FIRST90 - 10 * DAY
    a, b, c = (published(db, full, s, long_ago) for s in ("remont-a", "vybor-a", "redko-a"))
    for x in "abc":
        published(db, full, "tiho-%s" % x, long_ago)
    put_days(db, full, "metrika", FIRST90, END - DAY, (10, 1), {a: (1, 1), b: (1, 0)}, leads_set=fp)
    put_days(db, full, "metrika", END, END, (10, 1), {a: (1, 0), b: (1, 0), c: (3, 0)}, leads_set=fp)
    got = rv.topic_feedback(db, full, TODAY)
    assert (got["status"], got["from"], got["to"]) == ("ok", FIRST90.isoformat(), END.isoformat())
    assert {k: v["verdict"] for k, v in got["clusters"].items()} == {
        st.topic_key("Ремонт котла"): "leads", st.topic_key("Выбор"): "visits", st.topic_key("Тихо"): "silent"}
    assert got["clusters"][st.topic_key("ремонт котлов")]["points"] == 1.0  # другая форма того же названия
    assert not any("визит" in v["reason"] or "ё" in v["reason"] for v in got["clusters"].values())


def test_silent_group_needs_enough_old_articles_and_a_visible_site(db, full):  # noqa: F811
    topic_set(db, full, *[topic("tiho %s" % x, cluster="Тихо") for x in "abc"])
    for x, day in (("a", FIRST90 - DAY), ("b", FIRST90 - DAY), ("c", END - 40 * DAY)):
        published(db, full, "tiho-%s" % x, day)
    put_days(db, full, "metrika", FIRST90, END, (10, None))
    assert rv.topic_feedback(db, full, TODAY)["clusters"] == {}  # третья статья моложе 90 дней
    db.execute(Publication.__table__.update().values(published_at=datetime(2026, 9, 1, 9, tzinfo=UTC)))
    db.execute(ArticleDay.__table__.delete())
    db.commit()
    put_days(db, full, "metrika", FIRST90, END, (0, None))
    got = rv.topic_feedback(db, full, TODAY)
    assert got["status"] == "ok" and got["clusters"] == {}  # сайт никто не находит: дело не в группе тем


def test_feedback_without_whole_period_is_no_data(db, full, old):  # noqa: F811
    put_days(db, full, "metrika", *AFTER, (10, None), {old: (4, None)})
    got = rv.topic_feedback(db, full, TODAY)
    assert (got["status"], got["reason"], got["clusters"]) == ("no_data", "days_missing", {})


def test_feedback_changes_only_the_order_of_topics():
    one, two = topic("замена насоса", cluster="Насосы"), topic("чистка дымохода", cluster="Дымоход")
    plain = build_strategy(one, two, month=1)
    fb = {"status": "ok", "reason": None, "from": "a", "to": "b", "clusters": {
        st.topic_key("Дымоход"): {"verdict": "leads", "points": 1.0, "reason": "приводят людей"}}}
    learned = build_strategy(one, two, month=1, feedback=fb)
    assert plain["month_plan"]["topics"] == [st.topic_key("замена насоса")]
    assert learned["month_plan"]["topics"] == [st.topic_key("чистка дымохода")]
    assert "приводят людей" in card(learned, "чистка дымохода")["reasons"]
    assert card(learned, "замена насоса") == card(plain, "замена насоса")
    assert learned["article_feedback"]["groups"] == {"leads": 1, "visits": 0, "silent": 0}
    assert plain["article_feedback"]["status"] == "no_data"


def test_strategy_reads_feedback_and_names_the_input(db, full, old, monkeypatch):  # noqa: F811
    monkeypatch.setattr(svc, "now", lambda: NOW)
    topic_set(db, full, topic("ремонт котла", cluster="Ремонт"), topic("котел шумит", cluster="Ремонт"))
    put_days(db, full, "metrika", BEFORE[0] - 5 * DAY, END, (10, None), {old: (4, None)})
    site = db.scalar(select(Site).where(Site.client_id == full))
    result, listed, _ = svc.calculate(db, full, site, db.scalar(select(StrategyTopicSet)))
    assert next(i for i in listed if i["name"] == "article_feedback") == {
        "name": "article_feedback", "status": "ok", "at": END.isoformat(), "reason": None}
    assert result["article_feedback"]["groups"] == {"leads": 0, "visits": 1, "silent": 0}
    assert any("приводят людей из поиска" in r for r in card(result, "котел шумит")["reasons"])
