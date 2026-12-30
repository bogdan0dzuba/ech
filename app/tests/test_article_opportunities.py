"""Правила улучшения статей и карточка редактора (Issue #859): шесть ситуаций, границы порогов, охват, честность.

Все входы вымышленные. Правила это чистая функция, база не нужна.
"""
import json
import random
from dataclasses import replace
from datetime import date, timedelta

import pytest

from echo_api import article_opportunities as ao
from echo_api import article_results
from echo_api.article_opportunities import ArticleInput, Coverage, Goals, Reading, Search, Segment, Update, Window

START = date(2026, 10, 1)


def win(shows, clicks, pos, complete=True, first=START, segments=None):
    segs = segments or (Segment("all", shows, clicks, pos),)
    return Window(first, first + timedelta(days=27), complete, tuple(segs))


def pair(system="yandex", before=(1000, 100, 3.0), after=(1000, 30, 3.0), **kw):
    return Search(system, win(*before), win(*after, first=START + timedelta(days=28)), **kw)


def seg_pair(system, before_segs, after_segs, **kw):
    return Search(system, win(0, 0, None, segments=before_segs),
                  win(0, 0, None, first=START + timedelta(days=28), segments=after_segs), **kw)


def art(**kw):
    base = {"subject": "a1", "age_days": 90}
    base.update(kw)
    return ArticleInput(**base)


def decide(**kw):
    return ao.decide(art(**kw))


def key(card):
    return (card["status"], card["situation"], card["reason"] and card["reason"]["code"],
            card["action"] and card["action"]["code"])


GOOD_GOALS = Goals(entries=300, goal_visits=0, goal_reaches=0, goal_checked=True)


# ---------- 1. доля кликов при той же позиции ----------

def test_ctr_drop_same_position_gives_one_retitle_with_competing_explanation():
    card = decide(search=(pair(),))
    assert key(card) == ("recommendation", "ctr_drop", None, "retitle")
    assert card["basis"][0]["system"] == "yandex" and card["basis"][0]["gap_clicks"] == 70.0
    assert card["competing"]["code"] == "ctr_drop" and card["competing"]["text"]
    assert "адрес страницы" in card["unchanged"] and "текст статьи" in card["unchanged"]
    assert card["evaluate"]["baseline"] == "separate_window"
    assert {"code": "no_segments", "text": ao.LIMITATIONS["no_segments"]} in card["limitations"]


@pytest.mark.parametrize("shows, hit", [(ao.CTR_MIN_IMPRESSIONS, True), (ao.CTR_MIN_IMPRESSIONS - 1, False)])
def test_ctr_impressions_threshold(shows, hit):
    card = decide(search=(pair(before=(shows, shows // 5, 3.0), after=(shows, 0, 3.0)),))
    assert (card["status"] == "recommendation") is hit
    if not hit:
        assert key(card) == ("observe", "little_data", "small_sample", None)


@pytest.mark.parametrize("shift, hit", [(ao.POSITION_SHIFT, True), (ao.POSITION_SHIFT + 0.01, False)])
def test_ctr_position_tolerance(shift, hit):
    card = decide(search=(pair(after=(1000, 30, 3.0 + shift)),))
    assert (card["status"] == "recommendation") is hit
    if not hit:
        # позиция сменилась: правило о заголовке не применимо, остается наблюдение за падением без обновления
        assert card["reason"]["code"] == "drop_no_update"


def test_ctr_gap_threshold_and_uncertainty():
    # разрыв 10 кликов при 1000 показах: доля 5% -> 4%; неопределенность малой доли больше разрыва
    card = decide(search=(pair(before=(1000, 50, 3.0), after=(1000, 40, 3.0)),))
    assert key(card) == ("observe", None, "gap_not_proven", None)
    # разрыв ниже CTR_MIN_GAP при большой выборке
    card = decide(search=(pair(before=(100000, 5000, 3.0), after=(100000, 4991, 3.0)),))
    assert card["status"] != "recommendation"
    # тот же порог, большой объем: разрыв 10 и уверенный
    card = decide(search=(pair(before=(10000, 1010, 3.0), after=(10000, 600, 3.0)),))
    assert card["status"] == "recommendation"


def test_device_mix_only_is_not_a_title_problem():
    """Общая доля упала только из-за доли телефонов: внутри сегментов доли прежние, разрыв 0 (раздел 7 исследования)."""
    s = seg_pair("yandex", (Segment("desktop", 1800, 180, 3.0), Segment("mobile", 200, 2, 3.0)),
                 (Segment("desktop", 200, 20, 3.0), Segment("mobile", 1800, 18, 3.0)))
    card = decide(search=(s,))
    assert card["status"] != "recommendation"
    assert "no_segments" not in [x["code"] for x in card["limitations"]]


def test_missing_position_blocks_recommendation_and_missing_segment_is_zero():
    s = seg_pair("yandex", (Segment("desktop", 1000, 100, 3.0), Segment("mobile", 1000, 100, 3.0)),
                 (Segment("desktop", 1000, 30, 3.0),))
    card = decide(search=(s,))  # телефоны пропали (ноль показов, не учтены), доля на компьютерах упала сама
    assert key(card) == ("recommendation", "ctr_drop", None, "retitle")
    assert card["basis"][0]["segments"] == ["desktop"]
    assert "segments_merged" in [x["code"] for x in card["limitations"]]
    assert decide(search=(pair(after=(1000, 30, None)),))["status"] != "recommendation"


def test_systems_are_separate_and_not_summed():
    only_yandex = decide(search=(pair("yandex"), pair("google", before=(1000, 100, 3.0), after=(1000, 100, 3.0))))
    assert [b["system"] for b in only_yandex["basis"]] == ["yandex"]
    both = decide(search=(pair("google"), pair("yandex")))
    assert [b["system"] for b in both["basis"]] == ["yandex", "google"]  # каждая со своим разрывом, без суммы
    assert all("gap_clicks" in b for b in both["basis"])
    # малый Google не прячется в большом Яндексе: у Google своя оценка в signals
    s = {x["system"]: x for x in both["signals"]["search"]}
    assert s["google"]["after"]["clicks"] == 30 and s["yandex"]["after"]["clicks"] == 30
    with pytest.raises(ValueError):
        decide(search=(pair("yandex"), pair("yandex")))
    with pytest.raises(ValueError):
        decide(search=(pair("bing"),))


def test_no_combined_score_anywhere():
    for item in ao.examples():
        text = json.dumps(item["card"], ensure_ascii=False)
        assert '"score"' not in text and '"total"' not in text


# ---------- 2. дочитывают редко, целевых визитов достаточно ----------

def test_low_read_with_enough_goal_visits_is_kept():
    goals = Goals(entries=300, goal_visits=ao.GOALS_ENOUGH, goal_reaches=9, goal_checked=True)
    card = decide(purpose="покупка", reading=Reading(400, 80, 59), goals=goals)  # 14,8% дочтений
    assert key(card) == ("keep", "low_read_leads_ok", "leads_ok", None)
    assert card["action"] is None and card["competing"]["code"] == "low_read_leads_ok"


def test_low_read_boundaries():
    goals = Goals(entries=300, goal_visits=ao.GOALS_ENOUGH, goal_checked=True)
    at_low = decide(reading=Reading(400, 80, 60), goals=goals)  # ровно 15%: не «редко»
    assert at_low["situation"] != "low_read_leads_ok"
    few = decide(reading=Reading(400, 80, 59), goals=replace(goals, goal_visits=ao.GOALS_ENOUGH - 1))
    assert few["situation"] != "low_read_leads_ok"
    small = decide(reading=Reading(ao.READ_MIN_VIEWS - 1, 20, 1), goals=goals)
    assert key(small) == ("observe", "little_data", "small_sample", None)


# ---------- 3. короткая статья сразу отвечает ----------

def test_quick_answer_is_kept_and_never_lengthened():
    card = decide(purpose="обучение", answer_first=True, reading=Reading(500, 120, 40, 9000))
    assert key(card) == ("keep", "quick_answer", "quick_answer_ok", None)
    assert card["signals"]["reading"]["seconds_per_view"] == 18.0
    # без отметки «ответ в начале» задача тоже не появляется: оснований нет
    assert decide(purpose="обучение", reading=Reading(500, 120, 40))["action"] is None


def test_no_action_rewrites_or_lengthens():
    assert set(ao.ACTIONS) == {"retitle", "add_service_link", "check_technical", "fix_measurement", "fix_form"}
    for text in ao.ACTIONS.values():
        assert "удлин" not in text.lower() and "перепис" not in text.lower()


# ---------- 4. читают, но целевых визитов нет ----------

def test_reads_no_goal_visits_commercial_gets_one_service_link():
    card = decide(purpose="покупка", reading=Reading(300, 160, 90), goals=GOOD_GOALS)  # ровно 30%
    assert key(card) == ("recommendation", "reads_no_leads", None, "add_service_link")
    assert card["evaluate"]["target"] == "goal_visits" and card["evaluate"]["guard"] == "clicks"


@pytest.mark.parametrize("purpose, expected", [
    ("обучение", ("keep", "reads_no_leads", "info_ok", None)),
    (None, ("no_data", "reads_no_leads", "purpose_unknown", None)),
])
def test_reads_no_goal_visits_depends_on_purpose(purpose, expected):
    assert key(decide(purpose=purpose, reading=Reading(300, 160, 90), goals=GOOD_GOALS)) == expected


def test_reads_no_goal_visits_boundaries():
    under = decide(purpose="покупка", reading=Reading(300, 160, 89), goals=GOOD_GOALS)  # 29,7%
    assert under["status"] != "recommendation"
    few = decide(purpose="покупка", reading=Reading(300, 160, 90),
                 goals=replace(GOOD_GOALS, entries=ao.ENTRIES_MIN - 1))
    assert key(few) == ("observe", "reads_no_leads", "small_sample", None)
    unchecked = decide(purpose="покупка", reading=Reading(300, 160, 90), goals=replace(GOOD_GOALS, goal_checked=False))
    assert key(unchecked) == ("no_data", "reads_no_leads", "goal_not_checked", None)
    broken = decide(purpose="покупка", reading=Reading(300, 160, 90), goals=replace(GOOD_GOALS, form_broken=True))
    assert key(broken) == ("technical", None, "form_broken", "fix_form")


# ---------- 5. падение после обновления поиска ----------

UPD = Update("u1", START + timedelta(days=29), START + timedelta(days=33))


def drop(updates=(UPD,), site=(3000, 2900), after=(1900, 60, 7.5), before=(2000, 120, 5.0)):
    return pair("google", before=before, after=after, site_clicks_before=site[0], site_clicks_after=site[1],
                updates=updates)


def test_drop_after_finished_update_with_stable_site_is_technical_check_first():
    card = decide(search=(drop(),))
    assert key(card) == ("technical", "drop_after_update", None, "check_technical")
    assert card["basis"][0]["updates"] == ["u1"]
    # контроль это остальной сайт без статьи: 3000 - 120 -> 2900 - 60
    assert (card["basis"][0]["rest_clicks_before"], card["basis"][0]["rest_clicks_after"]) == (2880, 2840)
    assert card["competing"]["code"] == "drop_after_update"


def test_drop_whole_site_falls_is_kept():
    # остальной сайт 2880 -> 2016 ровно минус 30%
    assert key(decide(search=(drop(site=(3000, 2076)),))) == ("keep", "drop_after_update", "group_drop", None)
    assert decide(search=(drop(site=(3000, 2077)),))["status"] == "technical"  # 29,97%: не вся группа


def test_control_excludes_the_article_itself():
    """Статья 90 из 100 кликов сайта: «весь сайт падает» был бы падением самой статьи (приемка «сломай» З4)."""
    small_site = drop(before=(2000, 90, 5.0), after=(2000, 40, 5.0), site=(100, 50))
    assert key(decide(search=(small_site,))) == ("observe", "drop_after_update", "no_control", None)
    half = drop(before=(2000, 100, 5.0), after=(2000, 40, 5.0), site=(200, 140))  # ровно половина: контроль есть
    assert decide(search=(half,))["status"] == "technical"
    over = drop(before=(2000, 101, 5.0), after=(2000, 40, 5.0), site=(201, 141))  # больше половины
    assert decide(search=(over,))["reason"]["code"] == "no_control"
    odd = drop(site=(3000, 50))  # остаток сайта меньше нуля: контроль не годится
    assert decide(search=(odd,))["reason"]["code"] == "no_control"


def test_drop_update_in_progress_or_unknown_or_without_control_observes():
    running = Update("u2", START + timedelta(days=40), None)
    assert key(decide(search=(drop(updates=(running,)),))) == \
        ("observe", "drop_after_update", "update_in_progress", None)
    settling = Update("u3", START + timedelta(days=40), START + timedelta(days=55 - ao.SETTLE_DAYS + 1))
    assert decide(search=(drop(updates=(settling,)),))["reason"]["code"] == "update_in_progress"
    settled = Update("u4", START + timedelta(days=40), START + timedelta(days=55 - ao.SETTLE_DAYS))
    assert decide(search=(drop(updates=(settled,)),))["status"] == "technical"
    assert key(decide(search=(drop(updates=None),))) == ("observe", None, "updates_unknown", None)
    assert key(decide(search=(drop(site=(None, None)),))) == ("observe", "drop_after_update", "no_control", None)


def test_drop_thresholds():
    assert decide(search=(drop(before=(2000, 100, 5.0), after=(1900, 70, 7.5)),))["status"] == "technical"  # 30%
    assert decide(search=(drop(before=(2000, 100, 5.0), after=(1900, 71, 7.5)),))["situation"] != "drop_after_update"
    small = drop(before=(2000, ao.DROP_MIN_CLICKS - 1, 5.0), after=(1900, 0, 7.5))
    assert decide(search=(small,))["situation"] != "drop_after_update"


def test_update_outside_windows_is_not_this_situation():
    old = Update("u0", START - timedelta(days=30), START - timedelta(days=25))
    card = decide(search=(drop(updates=(old,)),))
    assert key(card) == ("observe", None, "drop_no_update", None)


def test_ctr_drop_without_update_stays_a_title_question():
    """Клики упали на 70% при той же позиции и без обновления: решает правило о заголовке, а не «падение»."""
    assert decide(search=(pair(updates=()),))["situation"] == "ctr_drop"
    card = decide(search=(pair(updates=(Update("u5", START + timedelta(days=30), START + timedelta(days=31)),),
                               site_clicks_before=500, site_clicks_after=490),))
    assert card["situation"] == "drop_after_update"  # обновление в окне: сначала отделить общую динамику


# ---------- 6. мало данных ----------

def latest(shows, clicks, pos, site=5000, complete=True, before=None, **kw):
    """Только последнее окно: прежнего нет, как у статьи моложе двух окон."""
    return Search("yandex", before, win(shows, clicks, pos, complete, first=START + timedelta(days=28)),
                  reason=None if before else "window_missing", site_shows_after=site, **kw)


@pytest.mark.parametrize("search, expected", [
    (latest(0, 0, None), ("technical", "not_shown", None, "check_technical")),
    (latest(0, 0, None, site=ao.SITE_SHOWS_MIN), ("technical", "not_shown", None, "check_technical")),
    (latest(0, 0, None, site=ao.SITE_SHOWS_MIN - 1), ("no_data", None, "window_missing", None)),
    (latest(0, 0, None, site=None), ("no_data", None, "window_missing", None)),  # показы сайта неизвестны
    (latest(0, 0, None, complete=False), ("no_data", None, "window_missing", None)),
    (latest(200, 0, 10.0), ("recommendation", "shown_not_opened", None, "retitle")),
    (latest(199, 0, 10.0), ("no_data", None, "window_missing", None)),
    (latest(200, 0, 10.1), ("no_data", None, "window_missing", None)),  # дальше первой страницы: дело в месте
    (latest(200, 0, None), ("no_data", None, "window_missing", None)),
    (latest(200, 1, 5.0), ("no_data", None, "window_missing", None)),  # один клик из 200: до 2,8 процента, не доказано
    (latest(600, 5, 5.0), ("recommendation", "shown_not_opened", None, "retitle")),
    (latest(5, 9, 5.0), ("no_data", None, "window_missing", None)),  # невозможные числа выводом не становятся
])
def test_one_window_not_shown_and_shown_not_opened(search, expected):
    card = decide(search=(search,))
    assert key(card) == expected
    if card["situation"]:
        assert card["basis"][0]["after"]["impressions"] == search.after.segments[0].impressions
        assert card["competing"]["code"] == card["situation"]
    assert decide(search=(search,), age_days=20)["reason"]["code"] == "too_young"


def test_enough_goal_visits_win_over_rarely_opened():
    goals = Goals(entries=300, goal_visits=ao.GOALS_ENOUGH, goal_reaches=9, goal_checked=True)
    card = decide(search=(latest(600, 0, 5.0),), goals=goals, reading=Reading(400, 80, 30))
    assert card["situation"] == "low_read_leads_ok"


def test_drop_without_update_keeps_its_answer():
    """Клики упали вместе с местом в выдаче: совет о заголовке не ставится вместо прежнего «сначала спрос и техника»."""
    fell = pair(before=(1000, 60, 3.0), after=(1000, 8, 8.0), site_shows_after=9000, updates=())
    assert key(decide(search=(fell,))) == ("observe", None, "drop_no_update", None)


def test_ctr_drop_is_named_before_rarely_opened_and_google_without_site_shows_is_not_judged():
    assert decide(search=(pair(after=(1000, 5, 3.0), site_shows_after=5000),))["situation"] == "ctr_drop"
    assert decide(search=(pair("google", before=(0, 0, None), after=(0, 0, None)),))["status"] == "no_data"
    # и с позицией: тексты правил 7 и 8 говорят о Яндексе
    google = pair("google", before=(600, 3, 5.0), after=(600, 3, 5.0), site_shows_after=9000)
    assert decide(search=(google,))["situation"] is None


def test_little_data_and_age():
    assert key(decide(search=(pair(before=(60, 3, 9.0), after=(70, 1, 9.2)),))) == \
        ("observe", "little_data", "small_sample", None)
    assert key(decide(age_days=ao.MIN_AGE_DAYS - 1, search=(pair(),))) == ("observe", None, "too_young", None)
    assert decide(age_days=ao.MIN_AGE_DAYS, search=(pair(),))["status"] == "recommendation"
    assert key(decide(age_days=None, search=(pair(),))) == ("observe", None, "age_unknown", None)


# ---------- охват и надежность ----------

def test_201st_article_google_is_no_data_and_yandex_still_counts(monkeypatch):
    """Потолок есть только у Google (решение 868): 201-я статья теряет числа Google, но не Яндекса."""
    cap = article_results.MAX_PAGES
    assert ao.google_in_collection(cap) and not ao.google_in_collection(cap + 1)
    assert not ao.google_in_collection(0)
    outside = Search("google", None, None, reason="not_in_collection")
    only_google = decide(search=(outside,))
    assert key(only_google) == ("no_data", None, "not_in_collection", None)
    assert only_google["signals"]["search"][0]["state"] == "no_data"
    with_yandex = decide(search=(pair("yandex"), outside))
    assert key(with_yandex) == ("recommendation", "ctr_drop", None, "retitle")
    assert [b["system"] for b in with_yandex["basis"]] == ["yandex"]
    monkeypatch.setattr(article_results, "MAX_PAGES", 300)  # потолок одним числом со сборщиком
    assert ao.google_in_collection(cap + 1)


@pytest.mark.parametrize("coverage, code", [(Coverage(withdrawn=True), "withdrawn"),
                                            (Coverage(attribution_ok=False), "attribution_ambiguous")])
def test_other_out_of_scope(coverage, code):
    assert key(decide(coverage=coverage, search=(pair(),))) == ("out_of_scope", None, code, None)


def test_incomplete_day_gives_no_data_not_a_recommendation():
    card = decide(search=(pair(after=(1000, 30, 3.0, False)),))
    assert key(card) == ("no_data", None, "window_incomplete", None)
    assert card["signals"]["search"][0]["state"] == "no_data"
    assert key(decide(search=(Search("yandex", None, None, reason="not_collected"),))) == \
        ("no_data", None, "not_collected", None)
    assert key(decide()) == ("no_data", None, "not_collected", None)


@pytest.mark.parametrize("flag", ["sampled", "markup_changed", "complete"])
def test_unreliable_reading_never_drives_a_recommendation(flag):
    value = flag != "complete"
    reading = replace(Reading(300, 160, 90), **{flag: value})
    card = decide(purpose="покупка", reading=reading, goals=GOOD_GOALS)
    assert card["status"] != "recommendation"
    assert card["signals"]["reading"]["state"] == "no_data"


def test_inconsistent_read_counts_are_a_measurement_task_and_not_fixed():
    card = decide(reading=Reading(100, 20, 40))
    assert key(card) == ("technical", None, "read_counts_inconsistent", "fix_measurement")
    assert card["signals"]["reading"]["full_read"] == 40 and "read_of_views" not in card["signals"]["reading"]


def test_random_inputs_never_recommend_without_reliable_data():
    """2000 случайных входов: рекомендация только при доказанном охвате и надежном источнике в основании."""
    rnd = random.Random(859)
    for _ in range(2000):
        cov = Coverage(rnd.random() > 0.1, rnd.random() < 0.05)
        searches = []
        for system in rnd.sample(ao.SYSTEMS, rnd.randint(0, 2)):
            b, a = rnd.randint(0, 3000), rnd.randint(0, 3000)
            searches.append(pair(system, before=(b, rnd.randint(0, b), rnd.choice([3.0, 3.2, 9.0, None])),
                                 after=(a, rnd.randint(0, a), rnd.choice([3.0, 3.4, 9.0]), rnd.random() > 0.3),
                                 updates=rnd.choice([(), None, (UPD,)]),
                                 site_clicks_before=rnd.choice([None, 1000]),
                                 site_clicks_after=rnd.choice([None, 600, 990])))
        v = rnd.randint(0, 600)
        s = rnd.randint(0, v)
        reading = rnd.choice([None, Reading(v, s, rnd.randint(0, s), sampled=rnd.random() < 0.3,
                                            complete=rnd.random() > 0.2, markup_changed=rnd.random() < 0.2)])
        goals = rnd.choice([None, Goals(rnd.randint(0, 400), rnd.choice([0, 0, 3, 8, None]), None, None,
                                        rnd.random() > 0.3, rnd.random() < 0.05, rnd.random() > 0.2,
                                        rnd.random() < 0.2)])
        inp = art(age_days=rnd.choice([None, 10, 40, 300]), purpose=rnd.choice([None, "покупка", "обучение"]),
                  answer_first=rnd.choice([None, True]), coverage=cov, search=tuple(searches), reading=reading,
                  goals=goals)
        card = ao.decide(inp)
        assert card["status"] in ao.STATUSES
        if card["status"] in ("recommendation", "technical") and card["action"]["code"] in ("retitle",
                                                                                              "add_service_link"):
            assert cov.attribution_ok and not cov.withdrawn
            assert inp.age_days is not None and inp.age_days >= ao.MIN_AGE_DAYS
            if card["action"]["code"] == "retitle":
                used = {b["system"] for b in card["basis"]}
                assert all(x.before.complete and x.after.complete for x in searches if x.system in used)
            else:
                assert reading.complete and not reading.sampled and not reading.markup_changed
                assert goals.goal_checked and goals.complete and not goals.sampled
        if not (cov.attribution_ok and not cov.withdrawn):
            assert card["status"] == "out_of_scope"


# ---------- карточка: числа по отдельности ----------

def test_reading_shares_100_40_20_and_goal_counts_separate():
    goals = Goals(entries=150, goal_visits=6, goal_reaches=11, accepted=None, goal_checked=True)
    card = decide(reading=Reading(100, 40, 20, 3000), goals=goals)
    r, g = card["signals"]["reading"], card["signals"]["goals"]
    assert (r["scroll_of_views"], r["read_of_views"], r["read_of_scrolled"]) == (40.0, 20.0, 50.0)
    assert (g["entries_from_search"], g["goal_visits"], g["goal_reaches"], g["accepted"]) == (150, 6, 11, None)
    assert g["goal_visits_per_entry"] == 4.0 and "не равны принятым заявкам" in g["note"]


def test_pct_rounds_half_up_and_keeps_no_data():
    assert [ao.pct(1, 8), ao.pct(1, 3), ao.pct(2, 3), ao.pct(1, 2000)] == [12.5, 33.3, 66.7, 0.1]
    assert ao.pct(0, 0) is None and ao.pct(None, 5) is None and ao.pct(3, None) is None
    card = decide(reading=Reading(0, 0, 0))
    assert card["signals"]["reading"]["read_of_views"] is None  # ноль просмотров: доли нет, а не 0%


def test_examples_cover_six_situations_and_coverage_cases():
    cards = {e["key"]: e["card"] for e in ao.examples()}
    for situation in ao.SITUATIONS:
        assert cards[situation]["situation"] == situation, situation
    assert (cards["not_in_collection"]["status"], cards["not_in_collection"]["reason"]["code"]) == \
        ("no_data", "not_in_collection")
    assert cards["window_incomplete"]["status"] == "no_data"


# ---------- приемка «сломай»: окна, невозможные числа, сегменты ----------

def _search(before_first, before_days, after_first, after_days, before=(1000, 100, 3.0), after=(1000, 30, 3.0)):
    def w(first, days, nums):
        return Window(first, first + timedelta(days=days - 1), True, (Segment("all", *nums),))
    return Search("yandex", w(before_first, before_days, before), w(after_first, after_days, after))


@pytest.mark.parametrize("search", [
    _search(START, 28, START + timedelta(days=28), 14),  # окно «после» короче
    _search(START + timedelta(days=60), 28, START, 28),  # окна наоборот
    _search(START, 28, START + timedelta(days=7), 28),  # окна перекрываются
    _search(START, 28, START + timedelta(days=30), 28),  # между окнами пропуск
])
def test_windows_must_be_adjacent_and_equal(search):
    card = decide(search=(search,))
    assert key(card) == ("no_data", None, "windows_not_adjacent", None)
    assert card["signals"]["search"][0]["before"] is None  # несопоставимые числа на экран не идут


@pytest.mark.parametrize("before", [(300, 900, 3.0), (300, -50, 3.0), (-1, 0, 3.0), (300, 10, 0.5)])
def test_impossible_search_numbers_are_a_measurement_task(before):
    card = decide(search=(pair(before=before),))
    assert key(card) == ("technical", None, "search_counts_inconsistent", "fix_measurement")
    assert card["signals"]["search"][0]["state"] == "error"


def test_negative_goals_or_seconds_are_a_measurement_task():
    card = decide(goals=Goals(entries=-5, goal_visits=-1, goal_checked=True))
    assert key(card) == ("technical", None, "goal_counts_inconsistent", "fix_measurement")
    card = decide(reading=Reading(300, 100, 50, -900))
    assert key(card) == ("technical", None, "read_counts_inconsistent", "fix_measurement")


def test_mismatched_segments_are_no_data_and_empty_segment_is_ignored():
    mixed = seg_pair("yandex", (Segment("mobile", 1000, 100, 3.0), Segment("desktop", 1000, 100, 3.0)),
                     (Segment("all", 2000, 80, 3.0),))  # разбивка против суммы
    card = decide(search=(mixed,))
    assert key(card) == ("no_data", None, "segments_mismatch", None)
    assert card["signals"]["search"][0]["state"] == "no_data"
    empty = Search("yandex", win(0, 0, None, segments=(Segment("mobile", 1000, 100, 3.0),)),
                   Window(START + timedelta(days=28), START + timedelta(days=55), True, ()))
    assert key(decide(search=(empty,))) == ("no_data", None, "segments_mismatch", None)
    tablet = seg_pair("yandex", (Segment("mobile", 1000, 100, 3.0), Segment("tablet", 0, 0, None)),
                      (Segment("mobile", 1000, 30, 3.0), Segment("tablet", 0, 0, None)))
    assert key(decide(search=(tablet,))) == ("recommendation", "ctr_drop", None, "retitle")


def test_missing_segment_row_equals_zero_row():
    """Наблюдение Н7: API не отдают строк с нулями, пропавшая строка сегмента в полном окне это ноль показов."""
    zero = seg_pair("yandex", (Segment("mobile", 1000, 100, 3.0), Segment("tablet", 5, 1, 3.0)),
                    (Segment("mobile", 1000, 30, 3.0), Segment("tablet", 0, 0, None)))
    gone = seg_pair("yandex", (Segment("mobile", 1000, 100, 3.0), Segment("tablet", 5, 1, 3.0)),
                    (Segment("mobile", 1000, 30, 3.0),))
    assert key(decide(search=(zero,))) == key(decide(search=(gone,))) == (
        "recommendation", "ctr_drop", None, "retitle")


def test_device_mix_shift_with_tiny_segment_is_not_a_retitle():
    """Замечание З5: доля кликов в каждом крупном сегменте прежняя, сместилась только доля устройств; мелкий
    планшет не сводит крупные сегменты в один (иначе парадокс Симпсона дает ложную правку заголовка)."""
    def mix(tablet):
        extra = (Segment("tablet", 10, 1, 3.0),) if tablet else ()
        return seg_pair("yandex", (Segment("desktop", 1000, 200, 3.0), Segment("mobile", 1000, 20, 3.0)) + extra,
                        (Segment("desktop", 200, 40, 3.0), Segment("mobile", 1800, 36, 3.0)) + extra)
    with_tablet, without = decide(search=(mix(True),)), decide(search=(mix(False),))
    assert with_tablet["status"] != "recommendation"
    assert key(with_tablet) == key(without) == ("observe", None, "drop_no_update", None)
    assert "segments_merged" in [x["code"] for x in with_tablet["limitations"]]


def test_shrunk_segment_is_not_pooled_with_small_ones():
    """Замечание З6: компьютер сжался до 40 показов, планшет вырос; доля кликов в каждом сегменте прежняя. Мелкие
    сегменты не сводятся в «прочие» (иначе смена состава внутри корзины дает ложный разрыв), разрыв только по
    крупным."""
    s = seg_pair("yandex", (Segment("desktop", 1000, 200, 3.0), Segment("tablet", 10, 0, 3.0),
                            Segment("mobile", 1000, 20, 3.0)),
                 (Segment("desktop", 40, 8, 3.0), Segment("tablet", 200, 0, 3.0), Segment("mobile", 1000, 20, 3.0)))
    res = ao._ctr(s)
    assert res["merged"] and not res["hit"] and res["gap"] == 0.0
    assert decide(search=(s,))["status"] != "recommendation"


def test_only_large_segments_count_and_all_small_gives_no_retitle():
    big = seg_pair("yandex", (Segment("desktop", 1000, 100, 3.0), Segment("tablet", 40, 30, 3.0)),
                   (Segment("desktop", 1000, 30, 3.0), Segment("tablet", 40, 0, 3.0)))
    res = ao._ctr(big)
    assert res["hit"] and res["segments"] == ["desktop"] and res["gap"] == 70.0
    # наблюдение Н11: все сегменты мелкие, смена состава при той же доле в каждом не дает правки
    regions_b = tuple(Segment("r%d" % i, 45, 18, 3.0) for i in range(5)) + tuple(
        Segment("q%d" % i, 5, 0, 3.0) for i in range(5))
    regions_a = tuple(Segment("r%d" % i, 5, 2, 3.0) for i in range(5)) + tuple(
        Segment("q%d" % i, 45, 0, 3.0) for i in range(5))
    small = seg_pair("yandex", regions_b, regions_a)
    assert ao._ctr(small)["reason"] == "small_sample"
    assert decide(search=(small,))["status"] != "recommendation"


def test_breakdown_without_common_segment_is_no_data():
    """Наблюдение Н12: устройства в одном окне, регионы в другом: разбивки несравнимы."""
    s = seg_pair("yandex", (Segment("desktop", 1000, 100, 3.0), Segment("mobile", 1000, 100, 3.0)),
                 (Segment("moscow", 1000, 30, 3.0), Segment("spb", 1000, 30, 3.0)))
    assert key(decide(search=(s,))) == ("no_data", None, "segments_mismatch", None)


@pytest.mark.parametrize("position", [float("nan"), float("inf"), "3"])
def test_non_numeric_position_is_a_measurement_task(position):
    """Наблюдение Н8: позиция NaN прошла бы сравнения и уронила бы JSON ответа (allow_nan=False)."""
    card = decide(search=(pair(before=(1000, 100, position)),))
    assert key(card) == ("technical", None, "search_counts_inconsistent", "fix_measurement")
    json.dumps(card, allow_nan=False)


@pytest.mark.parametrize("goals", [Goals(entries=3, goal_visits=50, goal_checked=True),
                                   Goals(entries=300, goal_visits=12, goal_reaches=5, goal_checked=True)])
def test_goal_visits_beyond_entries_or_reaches_are_a_measurement_task(goals):
    """Наблюдение Н9: визиты с целью считаются среди входов из поиска, у каждого есть срабатывание цели."""
    assert key(decide(goals=goals)) == ("technical", None, "goal_counts_inconsistent", "fix_measurement")


def test_tiny_segment_is_merged_not_trusted():
    """Сегмент из 5 показов не дает правки на разрыве в 200 кликов: мелкий сегмент не учитывается (Н1, З6)."""
    s = seg_pair("yandex", (Segment("mobile", 5, 5, 3.0), Segment("desktop", 1000, 100, 3.0)),
                 (Segment("mobile", 200, 0, 3.0), Segment("desktop", 1000, 100, 3.0)))
    card = decide(search=(s,))
    assert card["status"] != "recommendation"
    assert "segments_merged" in [x["code"] for x in card["limitations"]]


def test_other_system_without_data_is_named_and_bad_age_is_unknown():
    card = decide(search=(pair("yandex"), Search("google", None, None, reason="not_collected")))
    assert "other_system_no_data" in [x["code"] for x in card["limitations"]]
    assert key(decide(age_days=-5, search=(pair(),))) == ("observe", None, "age_unknown", None)
