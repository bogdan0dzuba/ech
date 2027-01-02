"""Недельный разбор вышедших статей и возврат выводов в выбор тем (Issue #721, B5.9): входы правил из сохраненных чисел,
части отчета, отдельная часть Google, карточка статьи, баллы групп тем. Google и Яндекс не вызываются."""
import json
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select
from test_article_results import published as published_at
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

from echo_api import (
    article_card,
    article_contribution,
    article_days,
    article_reading,
    article_results,
    lead_goals,
    search_updates,
    site_pages,
    topic_groups,
)
from echo_api import article_review as rv
from echo_api import connections as conns
from echo_api import strategy as st
from echo_api import strategy_service as svc
from echo_api import weekly_report as wr
from echo_api.models import (
    Article,
    ArticleDay,
    ArticleDayPage,
    ArticleSearchDay,
    ArticleWindow,
    ArticleWindowPage,
    Connection,
    Publication,
    Site,
    SitePageWindow,
    StrategyTopicSet,
    YandexQaDay,
)

TODAY = NOW.date()
END = date(2026, 12, 27)  # воскресенье недели W0, последний окончательный день
BEFORE, AFTER = rv.windows(END)
DAY = timedelta(days=1)


def published(db, cid, slug, day, url=None, **kw):  # noqa: F811
    """Статья на сайте клиента: адрес входит в выбранный сайт Search Console (GSC), иначе чисел Google о ней нет."""
    return published_at(db, cid, slug, day, url=url or "https://site1.example.ru/%s/" % slug, **kw)


def pick_goals(db, cid):  # noqa: F811
    site = db.scalar(select(Site).where(Site.client_id == cid))
    lead_goals.save(site, [7])
    site.lead_goals_counter = COUNTER
    db.commit()
    return lead_goals.fingerprint([7])


def put_days(db, cid, source, first, last, site, pages=None, leads_set=None, skip=(), rest=None):  # noqa: F811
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
                          fetched_at=NOW, pages_fp=article_contribution.fingerprint(seen, source),
                          articles=len(seen), leads_set=leads_set, site_visits_rest=rest,
                          **{"site_" + n: v for n, v in zip(names, site, strict=True)}))
        db.flush()
        for pid, values in (pages or {}).items():
            db.add(ArticleDayPage(client_id=cid, source=source, day=day, publication_id=pid,
                                  **dict(zip(names, values, strict=True))))
    db.commit()


def put_yandex(db, cid, pid, first, last, shows, clicks, position=3.0, site_clicks=500, skip=()):  # noqa: F811
    """Дни Яндекса, как их оставляет сборщик: день перечитывается 13 дней, поэтому read_age = min(13, возраст дня)."""
    for i in range((last - first).days + 1):
        day = first + i * DAY
        age = min(13, (TODAY - day).days)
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


def test_yandex_threshold_unset_is_no_data_not_zero(db, full, old, monkeypatch):  # noqa: F811
    monkeypatch.setattr(article_results, "FINAL_DAYS", 14)
    put_yandex(db, full, old, BEFORE[0], END, 10, 1)
    (search,) = inputs(db, full).article(old).search
    assert (search.system, search.reason, search.before) == ("yandex", "not_collected", None)


def test_yandex_ctr_drop_reaches_the_rule(db, full, old, monkeypatch):  # noqa: F811
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3)
    monkeypatch.setattr(search_updates, "ranking_updates", lambda *a, **k: ())
    put_yandex(db, full, old, *BEFORE, 40, 4)
    put_yandex(db, full, old, *AFTER, 40, 1, position=3.2)
    got = rv.for_card(db, full, old, None, TODAY, True)
    assert (got["inputs"], got["status"], got["action"]["code"]) == ("numbers", "recommendation", "retitle")
    basis = got["basis"][0]
    assert (basis["before"]["impressions"], basis["before"]["clicks"], basis["after"]["clicks"]) == (1120, 112, 28)
    assert (basis["before"]["position"], basis["after"]["position"]) == (3.0, 3.2)


def test_yandex_missing_day_is_not_a_partial_sum(db, full, old, monkeypatch):  # noqa: F811
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3)
    put_yandex(db, full, old, *BEFORE, 40, 4)
    put_yandex(db, full, old, *AFTER, 40, 1, skip=(AFTER[0] + 3 * DAY,))
    inp = inputs(db, full).article(old)
    state = rv.ao._search_state(inp.search[0])
    assert (state["ok"], state["reason"], state["after"]) == (False, "window_incomplete", None)
    assert rv.judge(inp)["inputs"] == "age_only"  # годного числа правила не видели


@pytest.mark.parametrize("final,shift", [(3, 0), (5, 2), (10, 7), (13, 10), (13, None)])
def test_yandex_windows_end_on_the_last_final_day(db, full, monkeypatch, final, shift):  # noqa: F811
    monkeypatch.setattr(article_results, "FINAL_DAYS", final)
    pid = published(db, full, "davno", BEFORE[0] - 20 * DAY)
    put_yandex(db, full, pid, BEFORE[0] - 10 * DAY, END, 40, 4)
    if shift is None:  # последний окончательный день слишком давно: чтения встали
        db.execute(YandexQaDay.__table__.delete().where(YandexQaDay.day > END - 12 * DAY))
        db.commit()
    got = inputs(db, full)
    search = got.article(pid).search[0]
    if shift is None:
        assert (got.yandex_windows, search.reason) == (None, "window_incomplete")
        return
    assert (search.after.last, search.after.complete, search.before.complete) == (END - shift * DAY, True, True)
    assert search.before.last + DAY == search.after.first and search.site_clicks_after == 28 * 500


def test_yandex_days_of_another_site_do_not_count(db, full, old, monkeypatch):  # noqa: F811
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3)
    put_yandex(db, full, old, BEFORE[0], END, 40, 4)
    db.execute(Site.__table__.update().values(webmaster_host_id="https:new.example.ru:443"))
    db.commit()
    assert inputs(db, full).article(old).search[0].reason == "not_collected"


def test_article_published_inside_previous_window_is_not_compared(db, full, monkeypatch):  # noqa: F811
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3)
    pid = published(db, full, "vnutri", BEFORE[0] + 3 * DAY)
    put_yandex(db, full, pid, BEFORE[0], END, 40, 4)
    assert inputs(db, full).article(pid).search[0].reason == "window_missing"


def test_article_without_rows_is_out_of_yandex_collection(db, full, old, monkeypatch):  # noqa: F811
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3)
    other = published(db, full, "drugaya", BEFORE[0] - 9 * DAY)
    put_yandex(db, full, other, BEFORE[0], END, 40, 4)
    assert inputs(db, full).article(old).search[0].reason == "not_in_collection"


def test_yandex_numbers_reach_the_rule_without_a_manual_threshold(db, full, old, monkeypatch):  # noqa: F811
    """Issue #2069: порог меряет сервер, до полного измерения действует предположение, и выводы уже есть."""
    monkeypatch.setattr(search_updates, "ranking_updates", lambda *a, **k: ())
    put_yandex(db, full, old, BEFORE[0] - 10 * DAY, BEFORE[1] - 5 * DAY, 40, 4)
    put_yandex(db, full, old, BEFORE[1] - 4 * DAY, END, 40, 1)
    got = inputs(db, full)
    assert got.final == article_results.FINAL_DAYS_ASSUMED and got.yandex_windows[1][1] == TODAY - 8 * DAY
    assert rv.judge(got.article(old))["situation"] == "ctr_drop"


@pytest.mark.parametrize("shows, clicks, site, expected", [
    (0, 0, 100, ("technical", "not_shown", "check_technical")),
    (0, 0, 5, ("no_data", None, None)),  # сайт целиком почти не показывают: дело не в статье
    (20, 0, 100, ("recommendation", "shown_not_opened", "retitle")),
    (20, 1, 100, ("no_data", None, None)),  # открывают 5 из 100
    (5, 0, 100, ("no_data", None, None)),  # показов мало
])
def test_one_full_yandex_window_is_enough_for_shown_and_not_opened(db, full, monkeypatch, shows, clicks, site,  # noqa: F811
                                                                  expected):
    """Статья вышла внутри прежнего окна: сравнить не с чем, но последнее окно целое, и правила его видят."""
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3)
    pid = published(db, full, "vnutri", BEFORE[0] + 3 * DAY)
    put_yandex(db, full, pid, *AFTER, shows, clicks)
    db.execute(YandexQaDay.__table__.update().values(impressions=site))
    db.commit()
    got = rv.judge(inputs(db, full).article(pid))
    assert (got["status"], got["situation"], got["action"] and got["action"]["code"]) == expected
    assert got["inputs"] == ("numbers" if got["situation"] else "age_only")


def test_missing_day_in_the_last_window_gives_no_shown_conclusion(db, full, old, monkeypatch):  # noqa: F811
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3)
    put_yandex(db, full, old, *AFTER, 0, 0, skip=(AFTER[0] + DAY,))
    assert rv.judge(inputs(db, full).article(old))["status"] == "no_data"


def test_shared_address_has_no_yandex_numbers_of_the_other_article(db, full, old, monkeypatch):  # noqa: F811
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3)
    new = published(db, full, "novaya", BEFORE[0], url=db.get(Publication, old).url)
    put_yandex(db, full, old, BEFORE[0], END, 40, 4)
    put_yandex(db, full, new, BEFORE[0], END, 40, 4)
    got = inputs(db, full)
    assert {got.article(p).search[0].reason for p in (old, new)} == {None, "not_in_collection"}


def test_goal_visits_known_only_when_no_goal_reached_and_goal_checked_by_the_site(db, full, old):  # noqa: F811
    other = published(db, full, "drugaya", BEFORE[0] - 9 * DAY)
    fp = pick_goals(db, full)
    put_days(db, full, "metrika", *AFTER, (20, 1), {old: (4, 0), other: (6, 1)}, leads_set=fp)
    got = inputs(db, full)
    a, b = got.article(old).goals, got.article(other).goals
    assert (a.entries, a.goal_visits, a.goal_reaches, a.goal_checked) == (112, 0, 0, True)
    assert (b.entries, b.goal_visits, b.goal_reaches) == (168, None, 28)  # достижения это не визиты с целью


@pytest.mark.parametrize("age, day_of_article", [(None, (0, 0)), (None, (4, 1)), (40, (4, 1))])
def test_visits_and_goals_alone_are_not_a_reason_to_keep(db, full, monkeypatch, age, day_of_article):  # noqa: F811
    """Чисел поиска и чтения нет: ответ «нет данных», а не «оставить как есть», сколько бы ни было визитов."""
    first = TODAY - timedelta(days=age) if age else BEFORE[0] - 5 * DAY
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3 if age else None)
    pid = published(db, full, "bez-chisel", first)
    if age:
        put_yandex(db, full, pid, first, END, 40, 4)
    put_days(db, full, "metrika", *AFTER, (20, 1), {pid: day_of_article}, leads_set=pick_goals(db, full))
    inp = inputs(db, full).article(pid)
    assert inp.goals.entries == 28 * day_of_article[0]
    card = rv.judge(inp)
    assert (card["status"], card["reason"]["code"]) == ("no_data", "window_missing" if age else "not_collected")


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


def test_reading_weeks_know_that_the_address_moved_to_another_article(db, full, old, monkeypatch):  # noqa: F811
    """Issue #1823: недели прежней статьи с общим адресом помечаются shared_address, у новой нет."""
    url = db.get(Publication, old).url
    new = published(db, full, "novaya", AFTER[0], url=url)
    monkeypatch.setattr(article_reading, "BOUNDARY_CONFIRMED", True)
    seen = {}
    real = article_reading._week_item

    def item(week, day, row, page, counter, hosted, shared=False):
        seen.setdefault((day, shared), 0)
        return real(week, day, row, page, counter, hosted, shared)

    monkeypatch.setattr(article_reading, "_week_item", item)
    got = inputs(db, full)
    got.article(old), got.article(new)
    assert {shared for day, shared in seen if day == AFTER[0]} == {False}
    assert {shared for day, shared in seen if day != AFTER[0]} == {True}


# ---- Google отдельно --------------------------------------------------------------------------------------------

def test_google_article_published_inside_previous_window_is_not_compared(db, full, old):  # noqa: F811
    connect_google(db, full)
    pid = published(db, full, "vnutri", BEFORE[0] + 3 * DAY)
    put_days(db, full, "google_search", *BEFORE, (5000, 100), {pid: (300, 9)})
    put_days(db, full, "google_search", *AFTER, (5000, 95), {pid: (300, 4)})
    (search,) = inputs(db, full, rv.GOOGLE).article(pid).search
    assert (search.system, search.before, search.reason) == ("google", None, "window_missing")
    assert inputs(db, full, rv.GOOGLE).article(old).search[0].before is not None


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


def test_two_clients_with_the_same_site_do_not_see_each_other(db, full, old, monkeypatch):  # noqa: F811
    """Один и тот же сайт Вебмастера и счетчик у двух клиентов: разводит только client_id."""
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3)
    other = make_client(db, n=2, counter=COUNTER, webmaster_host_id=HOST, wm_state="VERIFIED")
    foreign = published(db, other, "chuzhaya", BEFORE[0] - 5 * DAY)
    put_days(db, other, "metrika", *AFTER, (99, None), {foreign: (77, None)}, skip=(END,))
    put_yandex(db, other, foreign, BEFORE[0], END, 40, 4)
    topic_set(db, other, topic("ремонт котла", cluster="Чужое"))
    got = inputs(db, full)
    assert foreign not in got.pages and got.article(old).goals is None and got.qa == {} and got.shown == {}
    assert got.topics == {} and rv.collected(db, full, END) is True  # чужие неполные дни нас не держат
    build(full)
    assert str(foreign) not in json.dumps([r.body for r in parts_of(db, full).values()])
    snapshot(db, other)
    assert feedback(db, full)["clusters"] == {}


def test_week_waits_for_article_days_of_open_sources_only(db, full, old):  # noqa: F811
    def waits():
        db.expire_all()
        return "articles" in wr.sources_complete(db, full, END, END + 3 * DAY)[1]

    assert not waits()  # дни статей еще не собирались: не ждем
    put_days(db, full, "metrika", *AFTER, (10, None), skip=(END,))
    assert waits()
    put_days(db, full, "metrika", END, END, (10, None))
    assert not waits()
    other = published(db, full, "eshe", BEFORE[0] - 9 * DAY)
    assert waits()  # набор статей другой: дни перечитает следующий запуск
    db.get(Article, db.get(Publication, other).article_id).withdrawn_at = NOW
    db.execute(ArticleDay.__table__.delete().where(ArticleDay.day == END))
    db.commit()
    assert waits()
    conns.revoke(db, full)
    db.commit()
    assert not waits()  # источник закрыт: новых дней не будет


def test_week_is_not_compared_with_the_week_when_articles_started(db, full):  # noqa: F811
    first = published(db, full, "pervaya", W0 - 2 * DAY)  # суббота прошлой недели
    put_days(db, full, "metrika", W0 - 2 * DAY, END, (100, None), {first: (10, None)})
    chat = tick(db, full)
    build(full)
    rows = parts_of(db, full)
    got, (item,) = rows["articles"].body["contribution"], rows["article_review"].body["items"]
    assert got["values"]["visits"] == 70 and got["previous"] is None
    assert (got["changes"]["visits"]["pct"], got["changes"]["visits"]["reason"]) == (None, "articles_started")
    assert (item["previous_week"], item["changes"]["visits"]["pct"]) == (None, None)
    assert "статьи (Метрика): 70, сравнивать не с чем: первые статьи вышли недавно" in text_of(db, chat)


def test_rules_get_no_lower_bound_as_a_number(db, full, old):  # noqa: F811
    put_days(db, full, "metrika", *AFTER, (20, None), {old: (4, None)})
    assert inputs(db, full).article(old).goals.entries == 112
    db.execute(ArticleDay.__table__.update().where(ArticleDay.day == AFTER[1]).values(site_visits_rest=1))
    db.commit()
    assert inputs(db, full).article(old).goals is None


def test_no_comparison_when_metrika_hid_pages(db, full, old):  # noqa: F811
    """Числа обеих недель это «не меньше» (Issue #1926): рост между ними ничего не значит, правилам они не идут."""
    quiet = published(db, full, "tihaya", W0 - 60 * DAY)
    put_days(db, full, "metrika", W0 - 70 * DAY, W0 - DAY, (100, None), {old: (5, None)})
    put_days(db, full, "metrika", W0, END, (100, None), {old: (10, None)}, rest=3)
    chat = tick(db, full)
    build(full)
    rows = parts_of(db, full)
    got, items = rows["articles"].body["contribution"], rows["article_review"].body["items"]
    assert got["values"]["visits"] == 70 and got["unnamed"]["visits"] == 21
    assert (got["changes"]["visits"]["now"], got["changes"]["visits"]["before"], got["changes"]["visits"]["reason"]) \
        == (70, None, "pages_unnamed")
    week = {i["publication_id"]: (i["week"]["visits"], i["changes"]["visits"]["pct"]) for i in items}
    assert week == {str(old): (70, None), str(quiet): (None, None)}
    assert "статьи (Метрика): не меньше 70, часть страниц Метрика не называет" in text_of(db, chat)


def test_hidden_pages_last_week_keep_this_week_exact(db, full, old):  # noqa: F811
    put_days(db, full, "metrika", W0 - 70 * DAY, W0 - DAY, (100, None), {old: (5, None)}, rest=3)
    put_days(db, full, "metrika", W0, END, (100, None), {old: (10, None)})
    chat = tick(db, full)
    build(full)
    item = parts_of(db, full)["articles"].body["contribution"]["changes"]["visits"]
    assert (item["now"], item["before"], item["reason"]) == (70, None, "no_data_previous")
    assert "статьи (Метрика): 70, за прошлую неделю нет данных" in text_of(db, chat)


def test_no_percent_when_another_article_came_out_last_week(db, full, old):  # noqa: F811
    added = published(db, full, "novaya", W0 - 3 * DAY)
    put_days(db, full, "metrika", W0 - 7 * DAY, W0 - 4 * DAY, (100, None), {old: (5, None)})
    put_days(db, full, "metrika", W0 - 3 * DAY, END, (100, None), {old: (5, None), added: (10, None)})
    chat = tick(db, full)
    build(full)
    got = parts_of(db, full)["articles"].body["contribution"]["changes"]["visits"]
    assert (got["now"], got["before"], got["pct"], got["reason"]) == (105, 65, None, "articles_added")
    said = text_of(db, chat)
    assert "105, было 65 (за эти две недели вышли новые статьи, процент не считаем), без контрольного сравнения" in said


@pytest.mark.parametrize("offset, reason", [
    (-7, None), (-6, "articles_added"), (-1, "articles_added"), (0, "articles_added"), (6, "articles_added")])
def test_percent_only_when_every_article_was_there_both_weeks(db, full, old, offset, reason):  # noqa: F811
    published(db, full, "novaya", W0 + offset * DAY)
    first_day = W0 + offset * DAY
    put_days(db, full, "metrika", W0 - 7 * DAY, first_day - DAY, (100, None), {old: (5, None)})
    put_days(db, full, "metrika", first_day, END, (100, None), {old: (5, None)})
    build(full)
    got = parts_of(db, full)["articles"].body["contribution"]["changes"]["visits"]
    assert (got["now"], got["before"], got["pct"], got["reason"]) == (35, 35, None if reason else 0.0, reason)


def test_contribution_names_the_days_it_covers(db, full):  # noqa: F811
    first = published(db, full, "pervaya", END - DAY)
    put_days(db, full, "metrika", END - DAY, END, (100, None), {first: (10, None)})
    build(full)
    got = parts_of(db, full)["articles"].body["contribution"]
    assert (got["from"], got["to"], got["site"]["visits"]) == ((END - DAY).isoformat(), END.isoformat(), 200)


def test_article_day_is_moscow_day(db, full):  # noqa: F811
    pid = published(db, full, "polnoch", END)
    db.get(Publication, pid).published_at = datetime(2026, 12, 27, 22, 30, tzinfo=UTC)  # 28.12 01:30 по Москве
    db.commit()
    build(full)
    rows = parts_of(db, full)
    assert (rows["articles"].body["published_week"], rows["article_review"].body["articles"]) == (0, 0)


def test_last_days_not_final_yet_give_no_number(db, full, old, monkeypatch):  # noqa: F811
    put_days(db, full, "metrika", *AFTER, (10, None), {old: (4, None)})
    monkeypatch.setattr(article_days, "now", lambda: NOW - DAY)  # воскресенье еще не окончательное
    assert inputs(db, full).article(old).goals is None
    build(full)
    assert parts_of(db, full)["articles"].body["contribution"]["reason"] == "range_not_final"


def test_other_system_note_is_not_claimed_when_it_lives_in_its_own_part(db, full, old, monkeypatch):  # noqa: F811
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3)
    put_yandex(db, full, old, BEFORE[0], END, 40, 4)
    build(full)
    (item,) = parts_of(db, full)["article_review"].body["items"]
    assert item["inputs"] == "numbers"
    assert "other_system_no_data" not in [x["code"] for x in item["limitations"]]


def test_updates_directory_is_read_once_per_system(db, full, monkeypatch):  # noqa: F811
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3)
    calls = []
    monkeypatch.setattr(search_updates, "ranking_updates", lambda system, *a, **k: calls.append(system) or ())
    for i in range(5):
        put_yandex(db, full, published(db, full, "t-%d" % i, BEFORE[0] - DAY), BEFORE[0], END, 40, 4)
    build(full)
    assert sorted(calls) == ["google", "yandex"]


def test_telegram_names_visits_and_review_totals_without_google(db, full, old):  # noqa: F811
    put_days(db, full, "metrika", AFTER[0], END, (10, None), {old: (4, None)})
    chat = tick(db, full)
    build(full)
    t = text_of(db, chat)
    assert "Визиты из поиска на наши статьи (Метрика): 28, было 28, без изменений, без контрольного сравнения" in t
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
    rec("lab", category="ai_search", status="limited", scope="Участники Лаборатории Поиска")
    rec("own_filter", category="search_interface", status="published", scope="opt_in")
    rec("interface", category="search_interface", status="published", scope="Поиск товаров")
    rec("reports", category="analytics")
    rec("draft", editorial_status="draft")
    rec("later", published_at="2027-01-10")
    rec("other", platform="yandex")
    got = {u.id: u.end_date for u in search_updates.ranking_updates("google", *AFTER, TODAY, base.parent)}
    assert got == {"done": date(2026, 12, 12), "running": None, "note": date(2026, 12, 10),
                   "interface": date(2026, 12, 10)}
    # событие одного дня раньше окна не попадает, незаконченное попадает
    got = search_updates.ranking_updates("google", date(2026, 12, 11), END, TODAY, base.parent)
    assert {u.id for u in got} == {"done", "running"}


def test_limited_reach_codes_exist_in_the_directory_taxonomy():
    """Код охвата или статус переименовали в справочнике, а здесь нет: правило молча перестало бы работать."""
    taxonomy = json.loads((search_updates.SOURCE.parent / "taxonomy.json").read_text(encoding="utf-8"))
    assert search_updates.LIMITED_STATUS in {s["id"] for s in taxonomy["statuses"]}
    assert search_updates.OPT_IN_SCOPE in {s["id"] for s in taxonomy["scopes"]}


# ---- обратная связь в выбор тем ---------------------------------------------------------------------------------

FIRST90 = END - 89 * DAY


def snapshot(db, cid, fetched=NOW, last=END):  # noqa: F811
    """Снимок вклада за 90 дней из дней put_days, как если бы один отчет назвал все эти страницы."""
    db.execute(ArticleWindow.__table__.delete().where(ArticleWindow.client_id == cid))
    first, known = last - 89 * DAY, article_results.site_pages(db, cid)
    rows = db.scalars(select(ArticleDay).where(ArticleDay.client_id == cid, ArticleDay.source == "metrika",
                                               ArticleDay.day.between(first, last))).all()
    if not rows:
        return
    leads, seen = rows[-1].leads_set is not None, article_contribution.pages_in(known, last)
    db.add(ArticleWindow(
        client_id=cid, source="metrika", period="90", subject=str(COUNTER), status="ok", attempted_at=fetched,
        fetched_at=fetched, day_from=first, day_to=last, pages_fp=article_contribution.fingerprint(seen, "metrika"),
        articles=len(seen), leads_set=rows[-1].leads_set, site_visits=sum(r.site_visits for r in rows),
        site_leads=sum(r.site_leads or 0 for r in rows) if leads else None,
        site_visits_rest=sum(r.site_visits_rest or 0 for r in rows),
        site_leads_rest=sum(r.site_leads_rest or 0 for r in rows) if leads else None))
    db.flush()
    for r in article_days._page_sums(db, cid, first, last):
        db.add(ArticleWindowPage(client_id=cid, source="metrika", period="90", publication_id=r.publication_id,
                                 visits=r.visits, leads=r.leads if leads else None))
    db.flush()
    for source, period in (("metrika", "start"), ("google_search", "90")):  # соседние снимки выводам о темах не указ
        db.add(ArticleWindow(client_id=cid, source=source, period=period, subject=str(COUNTER), status="ok",
                             attempted_at=fetched))
        db.flush()
        db.add_all(ArticleWindowPage(client_id=cid, source=source, period=period, publication_id=pid)
                   for pid in db.scalars(select(Publication.id).where(Publication.client_id == cid)).all())
    db.commit()


def feedback(db, cid):  # noqa: F811
    snapshot(db, cid)
    return rv.topic_feedback(db, cid, TODAY)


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
    got = feedback(db, full)
    assert (got["status"], got["from"], got["to"]) == ("ok", FIRST90.isoformat(), END.isoformat())
    assert {k: v["verdict"] for k, v in got["clusters"].items()} == {
        st.topic_key("Ремонт котла"): "leads", st.topic_key("Выбор"): "visits", st.topic_key("Тихо"): "silent"}
    assert got["clusters"][st.topic_key("ремонт котлов")]["points"] == 1.0  # другая форма того же названия
    assert not any("визит" in v["reason"] or "ё" in v["reason"] for v in got["clusters"].values())


def test_group_is_raised_by_visits_per_article_not_by_their_number(db, full):  # noqa: F811
    """У «Много» 12 визитов на четыре статьи, у «Мало» 11 на одну: поднимается только вторая."""
    fp = pick_goals(db, full)
    topic_set(db, full, *[topic("mnogo %s" % x, cluster="Много") for x in "abcd"],
              *[topic("malo %s" % x, cluster="Мало") for x in "abcde"])
    long_ago = END - 40 * DAY
    many = [published(db, full, "mnogo-%s" % x, long_ago) for x in "abcd"]
    few = published(db, full, "malo-a", long_ago)
    for x in "bcde":  # на этом адресе счетчик никого не видел: среднее «Мало» эти статьи не занижают
        published(db, full, "malo-%s" % x, long_ago, url="https://old.example.ru/malo-%s/" % x)
    put_days(db, full, "metrika", FIRST90, END - DAY, (10, 1), {}, leads_set=fp)
    put_days(db, full, "metrika", END, END, (100, 9), {**dict.fromkeys(many, (3, 1)), few: (11, 0)}, leads_set=fp)
    got = feedback(db, full)["clusters"]
    # заявки есть только у «Много»: на статью их больше среднего, поэтому группа поднята за заявки, а не за визиты
    assert {k: v["verdict"] for k, v in got.items()} == {st.topic_key("Много"): "leads", st.topic_key("Мало"): "visits"}
    db.execute(ArticleDayPage.__table__.update().values(leads=0))
    db.commit()
    got = feedback(db, full)["clusters"]
    assert {k: v["verdict"] for k, v in got.items()} == {
        st.topic_key("Мало"): "visits", st.topic_key("Много"): "below"}
    assert got[st.topic_key("Много")]["points"] == 0
    # одна заявка на четыре статьи против трех на одну: меньше среднего, за заявки поднята только «Мало»
    db.execute(ArticleDayPage.__table__.update().where(ArticleDayPage.publication_id == many[0]).values(leads=1))
    db.execute(ArticleDayPage.__table__.update().where(ArticleDayPage.publication_id == few).values(leads=3))
    db.commit()
    got = feedback(db, full)["clusters"]
    assert {k: v["verdict"] for k, v in got.items()} == {st.topic_key("Мало"): "leads", st.topic_key("Много"): "below"}


def test_hidden_pages_give_no_bad_verdict_and_raise_only_for_sure(db, full):  # noqa: F811
    """Визиты без названной страницы могли быть на любой статье (Issue #1926): «никого не привели» и «меньше среднего»
    не говорим, а поднимаем группу, только если она не ниже среднего и вместе с ними."""
    topic_set(db, full, *[topic("tiho %s" % x, cluster="Тихо") for x in "abc"], topic("gromko a", cluster="Громко"))
    for x in "abc":
        published(db, full, "tiho-%s" % x, FIRST90 - 10 * DAY)
    loud = published(db, full, "gromko-a", FIRST90 - 10 * DAY)
    put_days(db, full, "metrika", FIRST90, END - DAY, (10, None), {})
    put_days(db, full, "metrika", END, END, (900, None), {loud: (20, None)})

    def verdicts(hidden):
        db.execute(ArticleDay.__table__.update().where(ArticleDay.day == END).values(site_visits_rest=hidden))
        db.commit()
        return {k: v["verdict"] for k, v in feedback(db, full)["clusters"].items()}

    quiet, noisy = st.topic_key("Тихо"), st.topic_key("Громко")
    assert verdicts(0) == {quiet: "silent", noisy: "visits"}
    assert verdicts(60) == {noisy: "visits"}  # 20 на статью, среднее не выше (20 + 60) / 4
    assert verdicts(61) == {}


def test_hidden_leads_count_in_the_average(db, full):  # noqa: F811
    """Заявки без названной страницы входят в среднее: за одну заявку против двух скрытых группу не поднимаем."""
    fp = pick_goals(db, full)
    topic_set(db, full, topic("odin a", cluster="Один"), topic("dva a", cluster="Два"))
    one, two = (published(db, full, slug, FIRST90 - 10 * DAY) for slug in ("odin-a", "dva-a"))
    put_days(db, full, "metrika", FIRST90, END - DAY, (10, 0), {}, leads_set=fp)
    put_days(db, full, "metrika", END, END, (100, 9), {one: (20, 1), two: (20, 0)}, leads_set=fp)

    def verdict(hidden):
        db.execute(ArticleDay.__table__.update().where(ArticleDay.day == END).values(site_leads_rest=hidden))
        db.commit()
        return feedback(db, full)["clusters"][st.topic_key("Один")]["verdict"]

    assert (verdict(1), verdict(2)) == ("leads", "visits")  # среднее (1 + 1) / 2 и (1 + 2) / 2


def test_new_group_does_not_lose_by_age(db, full):  # noqa: F811
    """По полвизита в день у обеих групп: статья старой собрала 45, новой 16, поднимаются обе."""
    topic_set(db, full, topic("staraya a", cluster="Старая"), topic("novaya a", cluster="Новая"))
    old_one, new_one = published(db, full, "staraya-a", END - 95 * DAY), published(db, full, "novaya-a", END - 32 * DAY)
    put_days(db, full, "metrika", FIRST90, END - DAY, (10, None), {}, leads_set=None)
    put_days(db, full, "metrika", END, END, (100, None), {old_one: (45, None), new_one: (16, None)}, leads_set=None)
    got = feedback(db, full)["clusters"]
    assert {v["verdict"] for v in got.values()} == {"visits"} and len(got) == 2


def test_group_below_average_is_not_raised_by_former_pages():
    one = topic("замена насоса", cluster="Насосы")
    key = st.topic_key("Насосы")
    fb = {"status": "ok", "clusters": {key: {"verdict": "below", "points": 0.0, "reason": "меньше среднего"}}}
    pages = {"status": "ok", "clusters": {key: {"verdict": "leads", "points": 1.0, "reason": "прежние страницы"}}}
    got, plain = build_strategy(one, feedback=fb, page_feedback=pages), build_strategy(one)
    assert card(got, one["query"])["priority"] == card(plain, one["query"])["priority"]
    assert "прежние страницы" not in card(got, one["query"])["reasons"]
    assert got["article_feedback"]["groups"] == {"leads": 0, "visits": 0, "silent": 0}


def test_silent_group_needs_enough_old_articles_and_a_visible_site(db, full):  # noqa: F811
    topic_set(db, full, *[topic("tiho %s" % x, cluster="Тихо") for x in "abc"])
    for x, day in (("a", FIRST90 - DAY), ("b", FIRST90 - DAY), ("c", END - 40 * DAY)):
        published(db, full, "tiho-%s" % x, day)
    put_days(db, full, "metrika", FIRST90, END, (10, None))
    assert feedback(db, full)["clusters"] == {}  # третья статья моложе 90 дней
    db.execute(Publication.__table__.update().values(published_at=datetime(2026, 9, 1, 9, tzinfo=UTC)))
    db.execute(ArticleDay.__table__.delete())
    db.commit()
    put_days(db, full, "metrika", FIRST90, END, (0, None))
    got = feedback(db, full)
    assert got["status"] == "ok" and got["clusters"] == {}  # сайт никто не находит: дело не в группе тем


def test_one_visit_with_a_goal_is_not_a_reason_to_raise(db, full):  # noqa: F811
    topic_set(db, full, topic("redko a", cluster="Редко"))
    pid = published(db, full, "redko-a", FIRST90 - 10 * DAY)
    fp = pick_goals(db, full)
    put_days(db, full, "metrika", FIRST90, END - DAY, (10, 1), leads_set=fp)
    put_days(db, full, "metrika", END, END, (10, 1), {pid: (9, 1)}, leads_set=fp)
    assert feedback(db, full)["clusters"] == {}
    db.execute(ArticleDayPage.__table__.update().values(visits=10))
    db.commit()
    assert [v["verdict"] for v in feedback(db, full)["clusters"].values()] == ["leads"]


@pytest.mark.parametrize("seen_host, tiho_visits, silent", [
    ("site1.example.ru", 0, True), ("blog.example.ru", 0, False), (None, 0, False),
    ("site1.example.ru", 1, False)])
def test_silent_needs_a_counter_that_sees_articles_there(db, full, seen_host, tiho_visits, silent):  # noqa: F811
    topic_set(db, full, *[topic("tiho %s" % x, cluster="Тихо") for x in "abcd"])
    quiet = [published(db, full, "tiho-%s" % x, FIRST90 - 10 * DAY) for x in "abcd"]
    pages = {quiet[0]: (tiho_visits, None)}
    if seen_host:
        other = published(db, full, "drugaya", FIRST90 - 10 * DAY, url="https://%s/drugaya/" % seen_host)
        pages[other] = (1, None)
    put_days(db, full, "metrika", FIRST90, END - DAY, (10, None))
    put_days(db, full, "metrika", END, END, (10, None), pages)
    got = [v["verdict"] for v in feedback(db, full)["clusters"].values()]
    assert got == (["silent"] if silent else [])


def test_topics_of_the_former_site_are_not_used(db, full, old):  # noqa: F811
    topic_set(db, full, topic("remont kotla", cluster="Ремонт"))
    site = db.scalar(select(Site).where(Site.client_id == full))
    assert rv.topics_by_publication(db, full, site) == {
        old: {"cluster": "Ремонт", "intent": "обучение", "asset": "чек-лист проверки котла",
              "query": "remont kotla"}}
    assert rv.topics_by_publication(db, full, Site(id=uuid.uuid4(), client_id=full)) == {}


def test_feedback_ignores_young_articles_and_leads_without_goals(db, full):  # noqa: F811
    topic_set(db, full, topic("novaya a", cluster="Новое"), topic("vybor a", cluster="Выбор"))
    young = published(db, full, "novaya-a", END - 10 * DAY)
    old_one = published(db, full, "vybor-a", END - 40 * DAY)
    put_days(db, full, "metrika", END - 40 * DAY, END, (100, None), {old_one: (1, 5)}, leads_set=None)
    db.execute(ArticleDayPage.__table__.insert(), [
        {"client_id": full, "source": "metrika", "day": END, "publication_id": young, "impressions": 0, "clicks": 0,
         "visits": 50, "leads": None}])
    db.commit()
    got = feedback(db, full)["clusters"]
    assert {k: v["verdict"] for k, v in got.items()} == {st.topic_key("Выбор"): "visits"}


def test_articles_whose_addresses_are_taken_are_not_silent(db, full):  # noqa: F811
    """Адреса прежних статей заняли новые (Issue #928): визиты посчитаны у новых, прежние «молчащими» не считаются."""
    topic_set(db, full, *[topic("tiho %s" % x, cluster="Тихо") for x in "abc"])
    for x in "abc":
        published(db, full, "tiho-%s" % x, FIRST90 - 10 * DAY)
    new = [published(db, full, "novaya-%s" % x, FIRST90 - 5 * DAY, url="https://www.site1.example.ru/tiho-%s" % x)
           for x in "abc"]
    put_days(db, full, "metrika", FIRST90, END - DAY, (10, None))
    put_days(db, full, "metrika", END, END, (10, None), {p: (3, None) for p in new})
    assert feedback(db, full)["clusters"] == {}


def test_rules_and_week_do_not_give_zero_to_a_taken_or_foreign_address(db, full, old):  # noqa: F811
    connect_google(db, full)
    taken = published(db, full, "prezhnyaya", BEFORE[0] - 9 * DAY)
    new = published(db, full, "novaya", BEFORE[0] - 5 * DAY, url="https://site1.example.ru/prezhnyaya")
    away = published(db, full, "chuzhaya", BEFORE[0] - 9 * DAY, url="https://other.example/x/")
    for source, both in (("google_search", {new: (30, 2)}), ("metrika", {new: (7, None)})):
        put_days(db, full, source, BEFORE[0], AFTER[1], (5000, 100 if source == "google_search" else None), both)
    google, general = inputs(db, full, rv.GOOGLE), inputs(db, full, ("metrika",))
    assert [google.article(p).search[0].reason for p in (taken, away)] == ["not_in_collection"] * 2
    assert google.article(old).search[0].after is not None  # своя статья без показов: ноль по полному отчету
    assert general.article(taken).goals is None and general.article(new).goals.entries > 0
    assert general.article(away).goals.entries == 0  # Метрике сайт Search Console не важен
    put_days(db, full, "google_search", AFTER[1] + DAY, END, (5000, 100), {new: (30, 2)})
    put_days(db, full, "metrika", AFTER[1] + DAY, END, (100, None), {new: (7, None)})
    build(full)
    rows = parts_of(db, full)
    week = {name: {i["publication_id"]: i["week"] for i in rows[name].body["items"]}
            for name in ("article_review", "article_review_google")}
    assert week["article_review"][str(taken)] is None and week["article_review_google"][str(taken)] is None
    assert week["article_review_google"][str(away)] is None and week["article_review_google"][str(old)]["clicks"] == 0
    assert week["article_review"][str(away)]["visits"] == 0 and week["article_review"][str(new)]["visits"] == 49


def test_week_waits_for_google_days_read_by_the_present_address_rule(db, full, old):  # noqa: F811
    """Дни Google, прочитанные прежним правилом адресов (Issue #875), неделе не годятся: ждем перечитывания."""
    connect_google(db, full)
    put_days(db, full, "google_search", END - 6 * DAY, END, (5000, 100))
    assert rv.collected(db, full, END) is True
    seen = article_contribution.pages_in(article_results.site_pages(db, full), END)
    db.get(ArticleDay, (full, "google_search", END)).pages_fp = article_contribution.fingerprint(seen)
    db.commit()
    assert rv.collected(db, full, END) is False


def test_article_card_says_what_the_numbers_show(db, full, old, monkeypatch):  # noqa: F811
    """Совет без основания клиенту непонятен: карточка отдает, что видно по числам."""
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3)
    put_yandex(db, full, old, *AFTER, 40, 0)
    got = article_card.build(db, full, db.get(Publication, old).article_id, today=TODAY)["recommendation"]
    assert (got["status"], got["action"]["code"], got["reason"]) == ("recommendation", "retitle", None)
    assert got["situation_text"] == "Яндекс показывает статью, но ее почти не открывают"


def yandex_groups(db, full, monkeypatch, *groups):  # noqa: F811
    """Группы тем по три старые статьи: groups это (название, показы, клики каждой статьи за день)."""
    monkeypatch.setattr(article_results, "FINAL_DAYS", 3)
    topic_set(db, full, *[topic("%s %s" % (n, x), cluster=n) for n, _s, _c in groups for x in "abc"])
    out = {}
    for name, shows, clicks in groups:
        out[name] = [published(db, full, "%s-%s" % (name, x), FIRST90 - 10 * DAY) for x in "abc"]
        for pid in out[name]:
            put_yandex(db, full, pid, *AFTER, shows, clicks)
    return out


def group_verdicts(db, full):  # noqa: F811
    got = feedback(db, full)
    return {k: v["verdict"] for k, v in got["clusters"].items()}, got


def metrika_quiet(db, full, seen, **kw):  # noqa: F811
    """Метрика собрана за 90 дней: счетчик видел визиты на статью seen, у остальных ноль. Сайт находят меньше
    FEEDBACK_SITE_VISITS раз: сама Метрика вывода «никого не привели» не дает."""
    put_days(db, full, "metrika", FIRST90, END - DAY, (0, None))
    put_days(db, full, "metrika", END, END, (30, None), {seen: (5, None)}, **kw)


def test_yandex_judges_groups_when_metrika_has_no_numbers(db, full, monkeypatch):  # noqa: F811
    yandex_groups(db, full, monkeypatch, ("alfa", 40, 2), ("beta", 40, 1), ("gamma", 40, 0), ("delta", 0, 0))
    seen, got = group_verdicts(db, full)
    # beta открывают реже среднего, gamma показывают без кликов: балла Яндекс им не меняет и вывод по прежним страницам
    # сайта не вытесняет; delta не показывают, но без Метрики неизвестно, не живет ли группа на Google
    assert seen == {st.topic_key("alfa"): "visits", st.topic_key("beta"): "visits"}
    assert (got["status"], got["reason"], got["from"], got["to"]) == (
        "ok", None, AFTER[0].isoformat(), AFTER[1].isoformat())
    assert got["clusters"][st.topic_key("alfa")]["points"] == 0.5
    # в причине только вывод, источник и даты: чисел клиента нет, стирать при отключении Яндекса нечего
    assert all("Яндекс Вебмастер, 30.11.2026-27.12.2026" in c["reason"] for c in got["clusters"].values())
    db.execute(YandexQaDay.__table__.delete().where(YandexQaDay.day == AFTER[0]))
    db.commit()
    assert group_verdicts(db, full)[1]["status"] == "no_data"  # дня окна нет: вывода нет, а не меньшая сумма


def test_yandex_group_below_average_is_not_raised(db, full, monkeypatch):  # noqa: F811
    yandex_groups(db, full, monkeypatch, ("alfa", 90, 9), ("beta", 90, 1))
    assert group_verdicts(db, full)[0] == {st.topic_key("alfa"): "visits"}


def test_yandex_silent_needs_old_articles_and_a_shown_site(db, full, monkeypatch):  # noqa: F811
    pids = yandex_groups(db, full, monkeypatch, ("delta", 0, 0), ("alfa", 1, 0))
    metrika_quiet(db, full, pids["alfa"][0])
    silent = {st.topic_key("delta"): "silent"}
    seen, got = group_verdicts(db, full)
    assert seen == silent and got["clusters"][st.topic_key("delta")]["points"] == -1.0
    db.execute(YandexQaDay.__table__.update().values(impressions=5))
    db.commit()
    assert group_verdicts(db, full)[0] == {}  # сайт целиком почти не показывают
    db.execute(YandexQaDay.__table__.update().values(impressions=9000))
    db.execute(YandexQaDay.__table__.update().where(YandexQaDay.day == AFTER[0]).values(impressions=None, clicks=None))
    db.commit()
    assert group_verdicts(db, full)[0] == {}  # показы сайта за один день неизвестны: не ноль и не «показывают»
    db.execute(YandexQaDay.__table__.update().values(impressions=9000, clicks=5))
    db.commit()
    assert group_verdicts(db, full)[0] == silent
    db.execute(Publication.__table__.update().where(Publication.id == pids["delta"][0]).values(
        published_at=datetime(2026, 11, 1, 9, tzinfo=UTC)))
    db.commit()
    assert group_verdicts(db, full)[0] == {}  # старше 90 дней только две статьи


@pytest.mark.parametrize("case", ["young", "gap", "visited", "hidden"])
def test_yandex_does_not_sink_a_group_that_is_alive(db, full, monkeypatch, case):  # noqa: F811
    """Самопроверка: «ни разу не показал» неправда, если показали молодую статью группы или статью с пропущенным днем;
    люди из Google и визиты, страницу которых Метрика скрыла, тоже говорят, что группа жива."""
    pids = yandex_groups(db, full, monkeypatch, ("delta", 0, 0), ("alfa", 1, 0))
    metrika_quiet(db, full, pids["alfa"][0])
    assert list(group_verdicts(db, full)[0].values()) == ["silent"]
    if case in ("young", "gap"):
        extra = published(db, full, "delta-d", AFTER[0] + 3 * DAY if case == "young" else FIRST90 - 10 * DAY)
        topic_set(db, full, *[topic("%s %s" % (n, x), cluster=n) for n in ("delta", "alfa") for x in "abcd"])
        put_yandex(db, full, extra, AFTER[0] + 4 * DAY, AFTER[1], 1, 0)
    else:
        db.execute(ArticleDay.__table__.delete())
        db.execute(ArticleDayPage.__table__.delete())
        db.commit()
        if case == "visited":
            put_days(db, full, "metrika", FIRST90, END - DAY, (0, None))
            put_days(db, full, "metrika", END, END, (30, None), {pids["alfa"][0]: (5, None),
                                                                    pids["delta"][0]: (2, None)})
        else:
            metrika_quiet(db, full, pids["alfa"][0], rest=8)
    assert group_verdicts(db, full)[0] == {}


def test_old_metrika_snapshot_does_not_confirm_yandex_silence(db, full, monkeypatch):  # noqa: F811
    """Статьи сменились после снимка Метрики (stale): сама она группу не опускает, и Яндексу подтвердить нечем."""
    pids = yandex_groups(db, full, monkeypatch, ("delta", 0, 0), ("alfa", 1, 0))
    metrika_quiet(db, full, pids["alfa"][0])
    assert list(group_verdicts(db, full)[0].values()) == ["silent"]
    published(db, full, "novaya", END - 20 * DAY)
    assert rv.topic_feedback(db, full, TODAY)["clusters"] == {}


def test_metrika_verdict_is_not_replaced_by_yandex(db, full, monkeypatch):  # noqa: F811
    """Метрика главнее: группу «ниже среднего» по Метрике Яндекс не поднимает, хотя из него открывают чаще всех."""
    pids = yandex_groups(db, full, monkeypatch, ("alfa", 40, 1), ("beta", 40, 9))
    put_days(db, full, "metrika", FIRST90, END - DAY, (10, None))
    put_days(db, full, "metrika", END, END, (100, None), {pids["alfa"][0]: (60, None), pids["beta"][0]: (12, None)})
    seen, got = group_verdicts(db, full)
    assert seen == {st.topic_key("alfa"): "visits", st.topic_key("beta"): "below"}
    assert all("Метрика" in c["reason"] for c in got["clusters"].values())


def test_disconnected_yandex_does_not_judge(db, full, monkeypatch):  # noqa: F811
    yandex_groups(db, full, monkeypatch, ("alfa", 40, 2))
    assert len(group_verdicts(db, full)[0]) == 1
    db.execute(Connection.__table__.update().where(
        Connection.client_id == full, Connection.provider == "yandex").values(status="revoked"))
    db.commit()
    assert group_verdicts(db, full)[1]["status"] == "no_data"


@pytest.mark.parametrize("limit", [3, 13])
def test_any_threshold_leaves_a_window(db, full, monkeypatch, limit):  # noqa: F811
    """Порог до 13 дней: окно Яндекса есть, а не пустые выводы при qa_threshold_unset=0."""
    monkeypatch.setattr(article_results, "FINAL_DAYS", limit)
    last = TODAY - timedelta(days=limit + 1)  # сегодняшнего чтения еще не было
    pid = published(db, full, "old", FIRST90)
    put_yandex(db, full, pid, last - 27 * DAY, last, 0, 0)
    assert rv.Inputs(db, full, END, TODAY, ("yandex",)).yandex_windows[1] == (last - 27 * DAY, last)


def test_yandex_corrects_metrika_only_about_silent_groups(db, full, monkeypatch):  # noqa: F811
    """Метрика «никого не привели»: группу, которую Яндекс много показывает или открывают, не опускаем. Группу, где
    Метрика видела людей, Яндекс не опускает и ее вывод не меняет."""
    pids = yandex_groups(db, full, monkeypatch, ("shown", 40, 0), ("few", 1, 0), ("google", 0, 0), ("maybe", 0, 0))
    put_days(db, full, "metrika", FIRST90, END - DAY, (10, None))
    put_days(db, full, "metrika", END, END, (100, None), {pids["google"][0]: (30, None), pids["maybe"][0]: (3, None)})
    seen, got = group_verdicts(db, full)
    assert seen == {st.topic_key("few"): "silent", st.topic_key("google"): "visits"}
    assert got["from"] == FIRST90.isoformat()  # период ответа прежний, Метрики
    db.execute(ArticleSearchDay.__table__.update().where(
        ArticleSearchDay.publication_id == pids["few"][0], ArticleSearchDay.day == AFTER[0]).values(clicks=1))
    db.commit()
    assert st.topic_key("few") not in group_verdicts(db, full)[0]  # из Яндекса открывали: «никого» было бы неправдой


def test_yandex_groups_do_not_see_another_client(db, full, monkeypatch):  # noqa: F811
    other = make_client(db, 7)
    yandex_groups(db, full, monkeypatch, ("alfa", 40, 2))
    topic_set(db, other, topic("alfa a", cluster="alfa"))
    published(db, other, "alfa-a", FIRST90 - 10 * DAY)
    assert group_verdicts(db, other)[1]["status"] == "no_data"
    assert len(group_verdicts(db, full)[0]) == 1


def test_silent_group_keeps_a_named_priority():
    lonely = topic("вход в кабинет", cluster="Вход", intent="навигация")
    fb = {"status": "ok", "clusters": {st.topic_key("Вход"): {"verdict": "silent", "points": -1.0, "reason": "никого"}}}
    (cluster,) = build_strategy(lonely, feedback=fb)["clusters"]
    assert (cluster["admitted"], cluster["priority"]) == (1, "low")


def test_feedback_needs_a_recent_report(db, full, old):  # noqa: F811
    """Дни собраны, а отчета за 90 дней нет: их сумма почти пуста, и вывода по ней нет. Давний отчет тоже не годится."""
    topic_set(db, full, topic("remont kotla", cluster="Ремонт"))
    put_days(db, full, "metrika", FIRST90 - 9 * DAY, END, (10, None), {old: (4, None)})
    got = rv.topic_feedback(db, full, TODAY)
    assert (got["status"], got["reason"], got["clusters"]) == ("no_data", "not_collected_yet", {})
    for days, status, reason in ((rv.ac.FRESH_DAYS, "ok", None), (rv.ac.FRESH_DAYS + 1, "no_data", "stale")):
        snapshot(db, full, last=END - days * DAY)
        got = rv.topic_feedback(db, full, TODAY)
        assert (got["status"], got["reason"], len(got["clusters"])) == (status, reason, status == "ok")
        db.commit()


def test_article_missing_from_the_report_is_not_silent(db, full):  # noqa: F811
    """После отчета набор статей сменился: статья без строки могла в нем не участвовать, «никого не привели» не
    говорим."""
    topic_set(db, full, *[topic("tiho %s" % x, cluster="Тихо") for x in "abc"])
    for x in "abc":
        published(db, full, "tiho-%s" % x, FIRST90 - 10 * DAY)
    seen = published(db, full, "drugaya", FIRST90 - 10 * DAY)
    put_days(db, full, "metrika", FIRST90, END, (10, None), {seen: (1, None)})
    assert [v["verdict"] for v in feedback(db, full)["clusters"].values()] == ["silent"]
    published(db, full, "vernulas", FIRST90 - 10 * DAY)
    assert rv.topic_feedback(db, full, TODAY)["clusters"] == {}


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
    put_days(db, full, "metrika", FIRST90, END, (10, None), {old: (4, None)})
    snapshot(db, full)
    site = db.scalar(select(Site).where(Site.client_id == full))
    result, listed, _ = svc.calculate(db, full, site, db.scalar(select(StrategyTopicSet)))
    assert next(i for i in listed if i["name"] == "article_feedback") == {
        "name": "article_feedback", "status": "ok", "at": END.isoformat(), "reason": None}
    assert result["article_feedback"]["groups"] == {"leads": 0, "visits": 1, "silent": 0}
    assert any("приводят людей из поиска" in r for r in card(result, "котел шумит")["reasons"])


def test_new_topic_set_remembers_groups_of_written_articles(db, full, monkeypatch):  # noqa: F811
    """После смены набора написанных тем в нем нет, но группа, по которой статья уже есть, уступает очередь."""
    monkeypatch.setattr(svc, "now", lambda: NOW)
    topic_set(db, full, topic("boiler gudit", cluster="Бойлеры"))
    published(db, full, "boiler-gudit", END - 40 * DAY)
    db.execute(StrategyTopicSet.__table__.update().values(imported_at=NOW - timedelta(days=30)))
    db.commit()
    topic_set(db, full, topic("бойлер капает", cluster="Бойлеры"), topic("насос шумит", cluster="Насосы"))
    site = db.scalar(select(Site).where(Site.client_id == full))
    ts = db.scalar(select(StrategyTopicSet).order_by(StrategyTopicSet.imported_at.desc()))
    seen = {}
    real = st._written
    monkeypatch.setattr(st, "_written", lambda articles: seen.setdefault("n", real(articles)))
    svc.calculate(db, full, site, ts)
    assert seen["n"] == {st.topic_key("Бойлеры"): 1}


NEW_GROUPS = ("Поисковое продвижение (SEO)", "Подготовка экспертных статей", "Анализ поискового спроса и конкурентов",
              "Продвижение на картах", "Продвижение в соцсетях")


@pytest.mark.parametrize("old_name, now_name", [
    ("Поисковые продвижения SEO", NEW_GROUPS[0]),  # то же имя в другой форме
    ("Статьи", NEW_GROUPS[1]),  # прежнее внутри нового
    ("Подготовка экспертных статей для сайтов производителей мебели", NEW_GROUPS[1]),  # новое внутри прежнего
    ("Анализ рекламного спроса и конкурентов", None),  # общих слов большинство, но одно другое: услуга может быть иной
    ("Продвижение на картах и в соцсетях", None),  # внутри него две новые группы
    ("Продвижение", None),  # похожи сразу три
    ("Публикация материалов", None),
])
def test_former_group_continues_under_its_new_name(db, full, old_name, now_name):  # noqa: F811
    """Набор каждый раз пишется заново: вывод о прежних статьях находит группу, даже если ее назвали иначе."""
    topic_set(db, full, topic("proshlaya a", cluster=old_name))
    db.execute(StrategyTopicSet.__table__.update().values(imported_at=NOW - timedelta(days=30)))
    db.commit()
    topic_set(db, full, *[topic("novaya %d" % i, cluster=name) for i, name in enumerate(NEW_GROUPS)])
    pid = published(db, full, "proshlaya-a", END - 40 * DAY)
    put_days(db, full, "metrika", FIRST90, END, (10, None), {pid: (1, None)})
    site = db.scalar(select(Site).where(Site.client_id == full))
    assert rv.topics_by_slug(db, full, site)["proshlaya-a"]["cluster"] == (now_name or old_name)
    assert set(feedback(db, full)["clusters"]) == {st.topic_key(now_name or old_name)}


def test_pair_of_names_without_a_guess():
    def now(name, newest, *former):
        return topic_groups.Groups(newest, former).now(name)

    assert now("Продвижения", ["Продвижение на картах", "Продвижение"]) == "Продвижение"  # то же имя важнее вложенных
    for newest in (["Цена", None, 5], ["Ремонт"]):
        assert now("Цены", newest) == "Цены"  # значимых слов нет: пары не бывает
    assert now(None, ["Продвижение"]) is None
    # обе группы уже стояли рядом хотя бы в одном прежнем наборе: это разные группы
    assert now("Ремонт", ["Ремонт котлов"], ["Ремонт котла"], ["Ремонт", "Насосы"]) == "Ремонт котлов"
    assert now("Ремонт", ["Ремонт котлов"], ["Ремонт"], ["Ремонты", "Ремонт котла", None]) == "Ремонт"


def test_group_that_kept_its_name_does_not_take_articles_of_a_neighbour(db, full):  # noqa: F811
    topic_set(db, full, *[topic("remont %s" % x, cluster="Ремонт") for x in "abc"],
              topic("kotel a", cluster="Ремонт котлов"), topic("nasos a", cluster="Насосы"))
    db.execute(StrategyTopicSet.__table__.update().values(imported_at=NOW - timedelta(days=30)))
    db.commit()
    topic_set(db, full, topic("kotel b", cluster="Ремонт котлов"), topic("nasos b", cluster="Насосы"))
    long_ago = END - 40 * DAY
    for slug in ("kotel-a", "nasos-a", "remont-b", "remont-c"):
        published(db, full, slug, long_ago)
    repair = published(db, full, "remont-a", long_ago)
    put_days(db, full, "metrika", FIRST90, END, (10, None), {repair: (1, None)})
    got = feedback(db, full)["clusters"]
    assert {k: v["verdict"] for k, v in got.items()} == {st.topic_key("Ремонт"): "visits"}


def test_topic_of_two_sets_belongs_to_its_newest_group(db, full):  # noqa: F811
    topic_set(db, full, topic("remont a", cluster="Насосы", intent="покупка"))
    db.execute(StrategyTopicSet.__table__.update().values(imported_at=NOW - timedelta(days=30)))
    db.commit()
    topic_set(db, full, topic("remont a", cluster="Котлы", asset="Свой расчет"), topic("remont b", cluster="Насосы"))
    site = db.scalar(select(Site).where(Site.client_id == full))
    assert rv.topics_by_slug(db, full, site)["remont-a"] == {
        "cluster": "Котлы", "intent": "обучение", "asset": "Свой расчет",
         "query": "remont a"}


def test_same_query_twice_in_a_set_belongs_to_the_service_page(db, full):  # noqa: F811
    """Как в плане: порядок строк набора не важен."""
    page = dict(topic("okna", intent="покупка", asset="цены и сроки"), service="Окна")
    topic_set(db, full, topic("okna"), page)
    site = db.scalar(select(Site).where(Site.client_id == full))
    assert rv.topics_by_slug(db, full, site)["okna"]["service"] == "Окна"


def test_groups_of_another_client_do_not_rename(db, full):  # noqa: F811
    other = make_client(db, n=2, counter=COUNTER)
    topic_set(db, full, topic("statya a", cluster="Экспертные статьи"), "не тема", {"cluster": "Без запроса"})
    topic_set(db, other, topic("statya b", cluster="Подготовка экспертных статей"))
    site = db.scalar(select(Site).where(Site.client_id == full))
    assert rv.topics_by_slug(db, full, site) == {
        "statya-a": {"cluster": "Экспертные статьи", "intent": "обучение", "asset": "чек-лист проверки котла",
                    "query": "statya a"}}


def test_renamed_group_raises_its_new_topics(db, full, monkeypatch):  # noqa: F811
    monkeypatch.setattr(svc, "now", lambda: NOW)
    topic_set(db, full, topic("remont a", cluster="Ремонт котлов"))
    pid = published(db, full, "remont-a", END - 40 * DAY)
    db.execute(StrategyTopicSet.__table__.update().values(imported_at=NOW - timedelta(days=30)))
    db.commit()
    topic_set(db, full, topic("котел шумит", cluster="Ремонт газовых котлов"), topic("насос шумит", cluster="Насосы"))
    put_days(db, full, "metrika", FIRST90, END, (10, None), {pid: (1, None)})
    snapshot(db, full)
    site = db.scalar(select(Site).where(Site.client_id == full))
    result, _, _ = svc.calculate(db, full, site, svc.topic_set_of(db, full, site))
    assert result["article_feedback"]["groups"]["visits"] == 1
    assert any("приводят людей из поиска" in r for r in card(result, "котел шумит")["reasons"])
    assert not any("приводят людей из поиска" in r for r in card(result, "насос шумит")["reasons"])


def test_telegram_does_not_call_a_technical_check_an_edit():
    from echo_api.notify import report

    lines = report._article_lines(
        {"published_total": 3, "contribution": {"status": "no_data", "reason": "days_missing"}},
        {"counts": {"technical": 2, "keep": 1}})
    assert lines == ["Визиты из поиска на наши статьи (Метрика): "
                     "нет данных (неполно: не хватает данных за дни недели)",
                     "Разбор статей: нужна техническая проверка 2, оставляем как есть 1"]
    assert report._article_lines({"published_total": 0}, {"counts": {}}) == []


# ---- прежние страницы сайта ----------------------------------------------------------------------------------------

NAME = "example.ru"


def put_pages(db, cid, *rows, leads_set=None, fetched=NOW):  # noqa: F811
    site = db.scalar(select(Site).where(Site.client_id == cid))
    total = [sum(r[i] or 0 for r in rows) for i in (1, 2)] + [None if leads_set is None else 0]
    snap = {"rows": [list(r) for r in rows], "rest": None, "cut": None, "other": [0, 0, None],
            "no_page": [0, 0, None], "total": total, "pages": len(rows)}
    db.add(SitePageWindow(client_id=cid, site_id=site.id, period="90", subject=str(COUNTER), status="ok",
                          first_day=FIRST90, last_day=END, data={"cur": snap, "prev": None}, leads_set=leads_set,
                          fetched_at=fetched, tried_at=fetched))
    db.commit()


def linked(cluster, *paths):
    return dict(topic("запрос " + cluster, cluster=cluster), pages=["https://%s%s" % (NAME, p) for p in paths])


@pytest.fixture
def pages_clock(monkeypatch):
    monkeypatch.setattr(site_pages, "now", lambda: NOW)


def verdicts(got):
    return {k: v["verdict"] for k, v in got["clusters"].items()}


def test_old_pages_raise_their_group_by_search_visits_only(db, full, pages_clock):  # noqa: F811
    fp = pick_goals(db, full)
    put_pages(db, full, [NAME + "/a", 9, 6, 0], [NAME + "/b", 5, 4, 1], [NAME + "/c", 10, 10, 0],
              [NAME + "/d", 90, 9, 9], [NAME + "/e", 50, 50, 0], leads_set=fp)
    got = rv.page_feedback(db, full, [linked("Котлы", "/a/", "/b"), linked("Насосы", "/c"), linked("Реклама", "/d"),
                                      linked("Тихо", "/net"), topic("без страниц", cluster="Пусто"),
                                      linked("и на", "/e")])  # имя без значимых слов группой не считается
    assert (got["status"], got["from"], got["to"]) == ("ok", FIRST90.isoformat(), END.isoformat())
    assert verdicts(got) == {st.topic_key("Котлы"): "leads", st.topic_key("Насосы"): "visits"}
    assert not any("визит" in v["reason"] for v in got["clusters"].values())


def test_pages_that_say_nothing_about_one_group_are_skipped(db, full, pages_clock):  # noqa: F811
    published(db, full, "nasha", FIRST90 - DAY)
    ours = site_pages.page_key(article_results.site_pages(db, full)[0][1])
    put_pages(db, full, [NAME, 50, 50, None], [NAME + "/obshaya", 50, 50, None], [NAME + "/z/*", 50, 50, None],
              [ours, 50, 50, None])
    got = rv.page_feedback(db, full, [linked("Главная", "/"), linked("Котлы", "/obshaya"),
                                      linked("Насосы", "/obshaya"), linked("Скрытая", "/z/12345678"),
                                      linked("Наша", ours.removeprefix(NAME))])
    assert (got["status"], got["clusters"]) == ("ok", {})
    db.execute(Article.__table__.update().values(withdrawn_at=NOW))
    db.commit()
    assert rv.page_feedback(db, full, [linked("Наша", ours.removeprefix(NAME))])["clusters"] == {}


def test_old_pages_without_links_or_fresh_numbers_give_no_data(db, full, pages_clock):  # noqa: F811
    assert rv.page_feedback(db, full, [topic("без страниц")])["reason"] == "no_page_links"
    assert rv.page_feedback(db, full, [linked("Котлы", "/a")])["reason"] == "not_collected_yet"
    put_pages(db, full, [NAME + "/a", 50, 50, None], fetched=NOW - 10 * DAY)
    got = rv.page_feedback(db, full, [linked("Котлы", "/a")])
    assert (got["status"], got["reason"], got["clusters"]) == ("no_data", "stale", {})


def test_old_pages_of_another_client_do_not_count(db, full, pages_clock):  # noqa: F811
    other = make_client(db, n=2, counter=COUNTER)
    put_pages(db, full, [NAME + "/a", 50, 50, None])
    assert rv.page_feedback(db, full, [linked("Котлы", "/a")])["clusters"]
    assert rv.page_feedback(db, other, [linked("Котлы", "/a")])["clusters"] == {}


def test_strategy_prefers_own_articles_over_old_pages(db, full, old, pages_clock, monkeypatch):  # noqa: F811
    monkeypatch.setattr(svc, "now", lambda: NOW)
    topic_set(db, full, linked("Насосы", "/c"))
    put_pages(db, full, [NAME + "/c", 10, 10, None])
    site = db.scalar(select(Site).where(Site.client_id == full))
    result, listed, _ = svc.calculate(db, full, site, db.scalar(select(StrategyTopicSet)))
    assert result["page_feedback"]["groups"] == {"leads": 0, "visits": 1}
    assert result["article_feedback"]["groups"] == {"leads": 0, "visits": 0, "silent": 0}
    assert any("прежние страницы" in r for r in result["topics"][0]["reasons"])
    assert next(i for i in listed if i["name"] == "page_feedback")["status"] == "ok"
    key = st.topic_key("Насосы")

    def learned(verdict, points, reason):
        return {"status": "ok", "clusters": {key: {"verdict": verdict, "points": points, "reason": reason}}}

    both = build_strategy(topic("замена насоса", cluster="Насосы"), feedback=learned("silent", -1.0, "по статьям"),
                          page_feedback=learned("visits", 0.5, "по страницам"))
    assert both["page_feedback"]["groups"] == {"leads": 0, "visits": 0}  # группа посчитана один раз, по статьям
    assert both["article_feedback"]["groups"]["silent"] == 1
    other = build_strategy(topic("ремонт котла", cluster="Котлы"), feedback=learned("silent", -1.0, "по статьям"))
    assert other["article_feedback"]["groups"]["silent"] == 0  # такой группы в нынешнем наборе нет
    both = both["topics"][0]["reasons"]
    assert "по статьям" in both and "по страницам" not in both


# ---- окно для выводов: страницы, которые люди находят в поиске ------------------------------------------------------

CLOSED = (date(2026, 8, 24), date(2026, 11, 21))  # 90 дней до 1 декабря, последние 10 еще досчитываются
WORKS_FIRST = CLOSED[0]


def put_closed(db, cid, *rows, window=CLOSED):  # noqa: F811
    """Окно сборщика (site_pages._refresh_closed). rows: (ключ страницы, визиты из поиска)."""
    row = db.get(SitePageWindow, (cid, "90"))
    if row is None:
        put_pages(db, cid)
        row = db.get(SitePageWindow, (cid, "90"))
    row.data = {**row.data, "closed": {"from": window[0].isoformat(), "to": window[1].isoformat(), "basis": "b",
                                       "rows": sorted(map(list, rows), key=lambda r: (-r[1], r[0]))}}
    db.commit()


def test_found_pages_are_former_pages_with_visits_from_search(db, full):  # noqa: F811
    published(db, full, "nasha", FIRST90 - DAY)
    ours = site_pages.page_key(article_results.site_pages(db, full)[0][1])
    put_closed(db, full, (NAME + "/malo", 2), (NAME + "/hvataet", 3), (NAME + "/mnogo", 40), (NAME + "/?p=5", 9),
               *[(key, 99) for key in (NAME, NAME + "/en", NAME + "/index.php", NAME + "/z/*", ours)])
    assert rv.found_pages(db, full, TODAY) == [NAME + "/mnogo", NAME + "/?p=5", NAME + "/hvataet"]
    db.execute(Article.__table__.update().values(withdrawn_at=NOW))  # снятая статья «страницей до нас» не была
    db.commit()
    assert ours not in rv.found_pages(db, full, TODAY)


def test_conclusions_need_the_window_and_the_connected_counter_of_the_client(db, full):  # noqa: F811
    other = make_client(db, n=2, counter=COUNTER)
    published(db, other, "a", FIRST90 - DAY, url="https://%s/a" % NAME)  # чужая статья нашу страницу не закрывает
    assert rv.found_pages(db, full, TODAY) == []
    put_closed(db, full, (NAME + "/a", 9))
    assert (rv.found_pages(db, full, TODAY), rv.found_pages(db, other, TODAY)) == ([NAME + "/a"], [])
    assert rv.works(db, full, TODAY)["status"] == "early" and rv.works(db, other, TODAY)["status"] == "no_data"
    last = CLOSED[1] + timedelta(days=site_pages.CLOSED_AGE)  # новое окно не читается: месяц ждем, дальше не судим
    assert rv.found_pages(db, full, last) and rv.found_pages(db, full, last + DAY) == []
    site = db.scalar(select(Site).where(Site.client_id == full))
    site.metrika_counter_id = COUNTER + 1
    db.commit()
    assert rv.found_pages(db, full, TODAY) == [] and rv.works(db, full, TODAY)["status"] == "no_data"
    site.metrika_counter_id = COUNTER
    conns.get(db, full).status = "revoked"
    db.commit()
    assert rv.found_pages(db, full, TODAY) == [] and rv.works(db, full, TODAY)["status"] == "no_data"


# ---- какие статьи работают у этого клиента (Issue #2070) ------------------------------------------------------------

ONE = "site1.example.ru"
PRICED = ["Цены на окна"] * 10 + ["Окна"] * 10
NOTHING = {"more": [], "less": []}


def put_articles(db, cid, titles, visits, day=WORKS_FIRST, host=ONE, tag="s"):  # noqa: F811
    """Статьи с заголовками titles; ответ: строки окна с их визитами из поиска."""
    pids = [published(db, cid, "%s-%d" % (tag, i), day, url="https://%s/%s-%d/" % (host, tag, i))
            for i in range(len(titles))]
    for pid, title in zip(pids, titles, strict=True):
        db.execute(Article.__table__.update().values(title=title).where(
            Article.id == db.get(Publication, pid).article_id))
    db.commit()
    return [("%s/%s-%d" % (host, tag, i), n) for i, n in enumerate(visits) if n]


def test_works_names_the_kind_of_articles_people_find(db, full):  # noqa: F811
    put_closed(db, full, *put_articles(db, full, PRICED, [10] * 10 + [0] * 10))
    assert rv.works(db, full, TODAY) == {"status": "ok", "articles": 20, "need": 20, "more": ["price"], "less": []}


def test_works_of_two_clients_do_not_mix(db, full):  # noqa: F811
    """Тот же счетчик и сайт у соседа, а работает у него обратное."""
    other = make_client(db, n=2, counter=COUNTER)
    put_closed(db, full, *put_articles(db, full, PRICED, [30] * 10 + [0] * 10))
    put_closed(db, other, *put_articles(db, other, PRICED, [0] * 10 + [30] * 10))
    assert [rv.works(db, full, TODAY)[w] for w in ("more", "less")] == [["price"], []]
    assert [rv.works(db, other, TODAY)[w] for w in ("more", "less")] == [[], ["price"]]


def test_works_has_one_threshold_for_every_article(db, full):  # noqa: F811
    """Статью с 9 людьми из поиска Метрика не называет, если больше никто не пришел, и называет, если пришли с
    рекламы. Успехом девять человек не считаются ни там, ни там."""
    put_closed(db, full, (ONE, 500), *put_articles(db, full, PRICED, [9] * 10 + [0] * 10))
    assert rv.works(db, full, TODAY) == {"status": "quiet", "articles": 20, "need": 20} | NOTHING


def test_works_reads_topic_and_industry_of_the_article(db, full):  # noqa: F811
    rows = put_articles(db, full, ["Окна"] * 20, [30] * 10 + [0] * 10)
    topic_set(db, full, *[dict(topic("s %d" % i, intent="сравнение" if i < 10 else "обучение"),
                               asset="Свой расчет: x" if i < 10 else "Общая тема: x") for i in range(20)])
    winners = select(Publication.article_id).where(Publication.url.in_(["https://%s/" % key for key, _n in rows]))
    db.execute(Article.__table__.update().values(segment="Клиники").where(Article.id.in_(winners)))
    db.commit()
    put_closed(db, full, *rows)
    assert rv.works(db, full, TODAY) == {"status": "ok", "articles": 20, "need": 20,
                                         "more": ["compare", "calc", "industry"], "less": ["learn", "general"]}


def test_works_does_not_count_service_pages(db, full):  # noqa: F811
    """Страница услуги (STRATEGY, раздел 5б) не статья: с нею вывод «намерение купить» судил бы о них вместе."""
    put_closed(db, full, *put_articles(db, full, ["Окна"] * 20, [30] * 10 + [0] * 10))
    topic_set(db, full, *[dict(topic("s %d" % i, intent="покупка"), service="Окна %d" % i) for i in range(5)])
    db.execute(StrategyTopicSet.__table__.update().values(imported_at=NOW - timedelta(days=900)))
    db.commit()
    assert rv.works(db, full, TODAY)["articles"] == 15


def test_works_compares_articles_of_one_month(db, full):  # noqa: F811
    """Статьи с ценой вышли в другом месяце и успели больше: внутри месяцев сравнивать не с чем."""
    early = put_articles(db, full, PRICED[:10], [30] * 10, day=WORKS_FIRST - 40 * DAY, tag="e")
    put_closed(db, full, *early, *put_articles(db, full, PRICED[10:], [0] * 10))
    assert rv.works(db, full, TODAY) == {"status": "quiet", "articles": 20, "need": 20} | NOTHING


@pytest.mark.parametrize("spoil, status, articles", [
    ("young", "early", 19), ("withdrawn", "early", 19), ("same_address", "early", 19), ("hidden_address", "early", 19),
    ("only_parameter", "early", 19), ("own_parameter", "early", 19), ("unseen_host", "quiet", 20)])
def test_works_judges_only_articles_that_could_be_found(db, full, spoil, status, articles):  # noqa: F811
    """Последнюю из двадцати статей судить нельзя: сравнения нет, а не «ее не находят»."""
    rows = put_articles(db, full, PRICED[:-1], [30] * 10 + [0] * 9)
    if spoil == "young":
        put_articles(db, full, ["Окна"], [0], day=WORKS_FIRST + DAY, tag="new")
    elif spoil == "unseen_host":
        put_articles(db, full, ["Окна"], [0], host="blog." + ONE, tag="far")
    else:
        day = WORKS_FIRST - 9 * DAY if spoil == "same_address" else WORKS_FIRST
        put_articles(db, full, ["Окна"], [0], day=day, tag="x")
        pub = db.scalar(select(Publication).where(Publication.url == "https://%s/x-0/" % ONE))
        if spoil == "withdrawn":
            db.get(Article, pub.article_id).withdrawn_at = NOW
        else:  # адрес заняла более поздняя статья; Метрика хранит только «/z/*»; адрес отличается одним параметром
            pub.url = {"same_address": "https://%s/s-15/", "hidden_address": "https://%s/z/12345678",
                       "only_parameter": "https://%s/?p=5", "own_parameter": "https://%s/news/?ID=5"}[spoil] % ONE
    db.commit()
    put_closed(db, full, *rows)
    assert rv.works(db, full, TODAY) == {"status": status, "articles": articles, "need": 20} | NOTHING


def test_works_does_not_give_every_article_the_visits_of_all(db, full):  # noqa: F811
    """«/news/?ID=1» и «/news/?ID=2» Метрика отдает одной страницей: чьи это визиты, сказать нельзя, и странице «/news/»
    тоже."""
    put_articles(db, full, PRICED, [30] * 10 + [0] * 10)
    pubs = db.scalars(select(Publication).where(Publication.channel == "site").order_by(Publication.url)).all()
    for i, pub in enumerate(pubs):
        pub.url = "https://%s/news/%s" % (ONE, "?ID=%d" % i if i else "")
    db.commit()
    put_closed(db, full, ("%s/news" % ONE, 5000))
    assert rv.works(db, full, TODAY) == {"status": "early", "articles": 0, "need": 20} | NOTHING


def test_works_tells_why_there_is_no_conclusion(db, full):  # noqa: F811
    assert rv.works(db, full, TODAY) == {"status": "no_data", "articles": 0, "need": 20} | NOTHING
    rows = put_articles(db, full, PRICED, [30, 0] * 10)
    put_closed(db, full)
    assert rv.works(db, full, TODAY)["status"] == "quiet"  # статей хватает, людей на них нет
    put_closed(db, full, *rows)
    assert rv.works(db, full, TODAY) == {"status": "ok", "articles": 20, "need": 20} | NOTHING  # сравнили, разницы нет
    db.execute(Article.__table__.update().values(title="Окна"))
    db.commit()
    assert rv.works(db, full, TODAY)["status"] == "quiet"  # статьи одного вида: сравнивать не с чем


def test_works_does_not_lose_old_articles_of_a_large_blog(db, full, monkeypatch):  # noqa: F811
    """Новая статья не вытесняет старую: предел сбора Search Console к сравнению не относится."""
    monkeypatch.setattr(article_results.site_pages, "__defaults__", (5,))
    put_closed(db, full, *put_articles(db, full, PRICED, [30] * 10 + [0] * 10))
    assert len(article_results.site_pages(db, full)) == 5
    assert (rv.works(db, full, TODAY)["articles"], rv.works(db, full, TODAY)["more"]) == (20, ["price"])
