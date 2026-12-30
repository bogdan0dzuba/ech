"""Стратегия продвижения: правила без базы и сети (Issue #452, docs/STRATEGY.md).

Проверяется: одна нормализация запроса со скриптом проверки статей; набор тем (спрос от модели запрещен, спрос только со
снимком); нет данных у каждого источника показывается как «нет данных»; тема со своей страницей получает «обновление»,
«нужна проверка» или отказ, а не новую статью; нет полного списка страниц: «нужна проверка»; дубли словоформ, городов и
«цены»; отклонение клиента и потолок месяца; план не собирается по набору тем от прежней анкеты.
"""
import importlib.util
import math
import pathlib
import sys
import tomllib
from datetime import date

import pytest
from test_site_plan import good_site, plan_of

from echo_api import generation_input as gen
from echo_api import query_norm
from echo_api import strategy as st

ROOT = pathlib.Path(__file__).resolve().parents[2]
BRIEF_SHA = "a" * 64
SNAP = "clients/kotly/wordstat/2026-12-09.json@sha256:" + "b" * 64
TODAY = date(2026, 12, 15)


def load_check_articles():
    spec = importlib.util.spec_from_file_location("check_articles_for_parity", ROOT / "scripts" / "check_articles.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclasses скрипта ищут свой модуль в sys.modules
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop(spec.name, None)
    return mod


QUERIES = [
    "ремонт газового котла", "Ремонт газовых котлов в Москве", "сколько стоит ремонт котла", "котел не греет",
    "котёл не греет воду", "как выбрать диван-кровать", "купить матрас недорого спб", "диваны с доставкой по Москве",
    "чек-лист проверки котла", "цена установки бойлера", "что такое конденсационный котел", "",
]


def test_query_norm_matches_check_articles():
    ca = load_check_articles()
    cfg = ca.load_config()
    # пока quality.toml не добавляет слов, обе стороны считают одинаково; добавленные слова надо внести и в сервер
    assert cfg["query"].get("geo_extra", []) == [] and cfg["query"].get("commercial_extra", []) == []
    for word in ("купе", "рост", "роста", "казан", "сто", "уф"):
        assert query_norm.key(word) and ca.query_stemset(word, cfg) == query_norm.query_stemset(word)
    assert query_norm.key("маска для роста волос") != query_norm.key("маска для волос")
    assert query_norm.key("двери купе для гардеробной") != query_norm.key("двери для гардеробной")
    assert ca.STOP_WORDS == query_norm.STOP_WORDS
    assert ca.COMMERCIAL_WORDS == query_norm.COMMERCIAL_WORDS and ca.GEO_WORDS == query_norm.GEO_WORDS
    assert tomllib.loads((ROOT / "content" / "quality.toml").read_text())["query"]["similarity_review"] == query_norm.SIMILARITY
    for q in QUERIES:
        assert ca.query_stemset(q, cfg) == query_norm.query_stemset(q), q
    assert ca.INTENTS == set(st.INTENTS)


def test_key_catches_word_forms_city_and_price():
    assert query_norm.key("ремонт газового котла") == query_norm.key("Ремонт газовых котлов в Москве")
    assert query_norm.key("сколько стоит ремонт котла") == query_norm.key("ремонт котлов")
    assert query_norm.key("котёл не греет") == query_norm.key("котел не греет")
    assert query_norm.key("и в на") == ""


# ---------------------------------------------------------------- набор тем

def topic(query, cluster="Котлы", intent="обучение", asset="чек-лист проверки котла", demand=None, **over):
    t = {"cluster": cluster, "query": query, "intent": intent, "asset": asset, "reason": "частый вопрос"}
    if demand is not None:
        t["demand"] = demand
    t.update(over)
    return t


def demand(count=1200, **over):
    d = {"count": count, "month": "2026-11", "region": "Москва", "checked_at": "2026-12-09", "source": "wordstat",
         "snapshot": SNAP}
    d.update(over)
    return d


def body(*topics, source="manual", **over):
    b = {"source": source, "generator": "сотрудник", "brief_sha": BRIEF_SHA, "topics": list(topics)}
    b.update(over)
    return b


def code(b):
    with pytest.raises(st.TopicSetError) as e:
        st.validate_topic_set(b, today=TODAY)
    return e.value.code, e.value.field


def test_topic_set_validation():
    ok = st.validate_topic_set(body(topic("ремонт котла", demand=demand())), today=TODAY)
    assert ok["topics"][0]["demand"]["count"] == 1200 and ok["brief_sha"] == BRIEF_SHA
    # спрос от модели не принимается: модель могла его выдумать (приемка схемы, Д3)
    assert code(body(topic("ремонт котла", demand=demand()), source="model")) == ("demand_from_model", "demand")
    assert st.validate_topic_set(body(topic("ремонт котла"), source="model"), today=TODAY)["topics"][0]["demand"] is None
    assert code(body(topic("x", demand=demand(snapshot=None)))) == ("bad_demand", "demand.snapshot")
    assert code(body(topic("x", demand=demand(snapshot="../etc@sha256:" + "b" * 64)))) == ("bad_demand", "demand.snapshot")
    assert code(body(topic("x", demand=demand(count=True)))) == ("bad_demand", "demand.count")
    assert code(body(topic("x", demand=demand(count=-1)))) == ("bad_demand", "demand.count")
    assert code(body(topic("x", demand=demand(checked_at="2026-12-16")))) == ("bad_demand", "demand.checked_at")
    assert code(body(topic("x", demand=demand(month="2026-12", checked_at="2026-11-30")))) == ("bad_demand", "demand.checked_at")
    assert code(body(topic("x", demand=demand(source="model")))) == ("bad_demand", "demand.source")
    assert code(body(topic("x", intent="informational"))) == ("bad_intent", "intent")
    assert code(body(topic("x", extra=1)))[0] == "bad_topic"
    plain, empty = (st.validate_topic_set(body(t), today=TODAY) for t in (topic("x"), topic("x", pages=[])))
    assert st.sha(plain) == st.sha(empty) and "pages" not in empty["topics"][0]  # хеш прежних наборов не меняется
    twice = st.validate_topic_set(body(topic("x", pages=["https://a.ru/x"] * 2)), today=TODAY)
    assert twice["topics"][0]["pages"] == ["https://a.ru/x"]
    for bad in ("https://a.ru/x", ["/x"], ["https://a.ru/x y"], ["https://a.ru/x\u200b"], ["https://a.ru/" + "x" * 300], [1],
                ["https://a.ru/%d" % i for i in range(6)]):
        assert code(body(topic("x", pages=bad))) == ("bad_pages", "pages")
    assert code(body(topic("")))[0] == "required"
    assert code(body(topic("я" * 201)))[0] == "too_long"
    assert code(body(topic("x"), brief_sha="abc")) == ("bad_value", "brief_sha")
    assert code(body(topic("x"), month_articles=5))[0] == "bad_body"  # объем задает карточка клиента, не генератор
    assert code(body())[0] == "no_topics"
    assert code(body(*[topic("тема %d" % i) for i in range(st.MAX_TOPICS + 1)]))[0] == "too_many"
    clean = st.validate_topic_set(body(topic("ремонт‮ котла\x00")), today=TODAY)
    assert clean["topics"][0]["query"] == "ремонт котла"


# ---------------------------------------------------------------- сборка

def site_plan_row():
    """План оптимизации по сайту с тремя страницами: главная, «Диваны с доставкой по Москве», «Кровати и матрасы»."""
    plan, _ = plan_of(good_site())
    assert plan["status"] == "ok" and plan["pages"], plan.get("reason")
    return {"plan": plan, "reason": None, "finished_at": "2026-12-15T10:00:00Z"}


def build(*topics, plan_row="default", month=5, vetoes=None, articles=(), brief=None, brief_sha=BRIEF_SHA,
          health=None, feedback=None, page_feedback=None, **over):
    ts = st.validate_topic_set(body(*topics), today=TODAY) if topics else None
    if ts:
        ts["imported_at"] = "2026-12-15T09:00:00Z"
    return st.build(brief=brief if brief is not None else {"services": "Ремонт и обслуживание газовых котлов",
                                                           "goal": "заявки на ремонт"},
                    site_url="https://shop.ru", health=health,
                    plan_row=site_plan_row() if plan_row == "default" else plan_row, topic_set=ts,
                    articles=list(articles), vetoes=vetoes or {}, month_articles=month, brief_sha=brief_sha,
                    feedback=feedback, page_feedback=page_feedback, **over)


def card(result, query):
    return next(t for t in result["topics"] if t["query"] == query)


def test_no_data_everywhere_is_no_data_not_zero():
    r = build(plan_row={"plan": None, "reason": "plan_missing", "finished_at": None}, brief={})
    assert all(g["value"] is None and g["reason"] == "в анкете не заполнено" for g in r["goals"].values())
    states = {s["key"]: s for s in r["state"]}
    assert set(states) == {"search", "goals", "indexing", "speed", "gsc", "ga4"}
    for s in states.values():
        assert s["status"] in ("no_data", "not_connected") and s["items"] == []
    assert r["site_actions"] == {"status": "no_data", "reason": "plan_missing", "built_at": None, "totals": None, "items": []}
    assert r["month_plan"] == {"status": "no_data", "reason": "набор тем еще не загружен", "month_articles": 5, "topics": []}
    # тема без спроса: «спрос: нет данных», а не ноль
    r = build(topic("ремонт котла"))
    c = card(r, "ремонт котла")
    assert c["demand"] is None and "спрос: нет данных" in c["reasons"]
    assert "0" not in " ".join(c["reasons"])


def test_health_numbers_pass_through_with_source_and_date():
    health = {"sources": [{"key": "search", "title": "Показы и клики в Яндексе", "origin": "Яндекс Вебмастер",
                           "status": "ok", "observed_at": "2026-12-14T00:00:00Z",
                           "period": {"from": "2026-11-10", "to": "2026-12-10"},
                           "items": [{"key": "clicks", "label": "Клики", "value": 40, "unit": "шт."}]}]}
    s = {x["key"]: x for x in build(health=health)["state"]}
    assert s["search"]["status"] == "ok" and s["search"]["origin"] == "Яндекс Вебмастер"
    assert s["search"]["items"][0]["value"] == 40 and s["search"]["observed_at"]
    assert s["goals"]["status"] == "no_data" and s["goals"]["reason"] == "health_unavailable"


def test_own_page_means_update_check_or_refuse_never_new():
    r = build(topic("диваны с доставкой", intent="покупка", asset="таблица сроков доставки"),
              topic("кровати и матрасы в наличии", intent="обучение", asset="таблица"),
              topic("ремонт котла", intent="обучение", asset="чек-лист"),
              articles=[{"title": "Ремонт котла: чек-лист перед вызовом мастера", "url": "https://shop.ru/blog/remont"}])
    c = card(r, "диваны с доставкой")
    assert c["decision"] == "update" and c["nearest"]["url"] == "https://shop.ru/a"
    c = card(r, "кровати и матрасы в наличии")  # информационная тема против страницы: намерение может отличаться
    assert c["decision"] == "check" and c["nearest"]["kind"] == "page"
    c = card(r, "ремонт котла")
    assert c["decision"] == "update" and c["nearest"]["kind"] == "article"
    assert all(t["decision"] != "new" for t in r["topics"])
    assert card(build(topic("кровати и матрасы", intent="покупка", asset="")), "кровати и матрасы")["decision"] == "refuse"


def test_without_full_page_list_new_topic_needs_check():
    t = topic("установка бойлера", intent="покупка", asset="калькулятор объема")
    assert card(build(t, plan_row={"plan": None, "reason": "plan_missing", "finished_at": None}),
                "установка бойлера")["decision"] == "check"
    row = site_plan_row()
    row["plan"]["crawl"]["partial"] = True
    c = card(build(t, plan_row=row), "установка бойлера")
    assert c["decision"] == "check" and c["page_check"] == "partial"
    row = site_plan_row()
    row["plan"]["crawl"]["links_dropped"] = 5  # ссылки сверх предела списка не проверены
    assert card(build(t, plan_row=row), "установка бойлера")["decision"] == "check"
    for state in ("partial", None):  # карта прочитана не вся; план до правки без поля
        row = site_plan_row()
        row["plan"]["crawl"]["sitemap"] = state
        assert card(build(t, plan_row=row), "установка бойлера")["decision"] == "check"
    r = build(t)
    assert card(r, "установка бойлера")["decision"] == "new" and r["month_plan"]["status"] == "ok"


def test_duplicates_word_forms_city_price_keep_bigger_demand():
    r = build(topic("ремонт газового котла", demand=demand(100)), topic("Ремонт газовых котлов в Москве", demand=demand(900)),
              topic("сколько стоит ремонт газового котла"))
    kept = card(r, "Ремонт газовых котлов в Москве")
    assert kept["decision"] == "new"
    for q in ("ремонт газового котла", "сколько стоит ремонт газового котла"):
        c = card(r, q)
        assert c["decision"] == "refuse" and "дубль" in c["decision_reason"]
    assert r["month_plan"]["topics"] == [kept["key"]]


def test_asset_test_refuses_topic_without_asset():
    c = card(build(topic("установка бойлера", asset="")), "установка бойлера")
    assert c["decision"] == "refuse" and "нет таблицы, расчета или образца" in c["decision_reason"]


def test_priority_reasons_and_plan_cap():
    r = build(topic("установка бойлера", intent="покупка", asset="калькулятор", demand=demand(250)),
              topic("замена теплообменника котла", intent="обучение", asset="таблица"),
              topic("промывка системы отопления", intent="навигация", asset="схема"), month=2)
    hi = card(r, "установка бойлера")
    assert hi["priority"] == "high" and any("Вордстат" in x and "2026-11" in x for x in hi["reasons"])
    mid = card(r, "замена теплообменника котла")  # без спроса: намерение и связь с услугами анкеты (котлы)
    assert mid["priority"] == "low" and "связана с услугами из анкеты" in mid["reasons"]
    assert "_score" not in hi and all("_score" not in c for c in r["clusters"])  # балл клиенту не отдается
    assert r["month_plan"]["status"] == "ok" and len(r["month_plan"]["topics"]) == 2
    assert r["month_plan"]["topics"][0] == hi["key"]
    assert build(topic("установка бойлера", asset="к"), month=None)["month_plan"]["reason"].startswith("нет тарифа")


def visits(yandex=None, google=None):
    """«Здоровье сайта»: переходы из поиска за 28 дней."""
    return {"sources": [{"key": key, "status": "ok", "items": [{"key": "impressions", "value": 10**6},
                                                               {"key": "clicks", "value": clicks}]}
                        for key, clicks in (("search", yandex), ("google_search", google))]}


WIDE, PRECISE = "промывка системы отопления", "замена насоса"


@pytest.mark.parametrize(("wide", "health", "first"), [
    (50_000, None, PRECISE),
    (st.REACH + 1, None, WIDE),  # чуть шире порога: вклад убывает плавно, а не обрывом
    (50_000, visits(yandex=60_000), WIDE),  # такие запросы сайту уже по силам
    (50_000, visits(yandex=st.REACH, google=60_000), PRECISE),  # числа Google порядок тем не меняют (решение 1507)
])
def test_wide_query_waits_for_precise_ones(wide, health, first):
    """#2052: по широкому запросу сайт без посетителей быстро на первую страницу не выйдет."""
    r = build(topic(WIDE, demand=demand(wide)), topic(PRECISE, demand=demand(40)), month=1, health=health)
    assert r["month_plan"]["topics"] == [card(r, first)["key"]]
    big = health is not None and first == WIDE
    assert (st.WIDE_REASON in card(r, WIDE)["reasons"]) is not big
    assert st.WIDE_REASON not in card(r, PRECISE)["reasons"]


def test_demand_counts_up_to_what_the_site_can_reach():
    def points(count, reach=st.REACH, yandex=None):
        return st._demand_points({"demand": {"count": count}}, reach, yandex)

    assert points(0) == (1.0, False) and points(st.REACH) == (pytest.approx(3.4786, abs=1e-4), False)
    assert points(st.REACH * 10) == (pytest.approx(2.4786, abs=1e-4), True)  # как у запроса с 29 показами
    assert points(10**8) == (1.0, True)  # выше темы без данных о спросе
    assert points(3000, reach=3000) == (pytest.approx(4.4773, abs=1e-4), False)
    # Яндекс уже показывает сайт на первой странице: запрос по силам, и причина этому не противоречит
    shown = {"shows": 100, "position": st.FIRST_PAGE}
    assert points(3000, yandex=shown)[1] is False and points(3000, yandex={**shown, "position": 10.1})[1] is True


def test_wide_query_is_fine_for_a_site_already_on_the_first_page():
    def reasons(position):
        row = {"shows": 40, "clicks": 3, "queries": 1, "position": position}
        meta = {"period_from": "2026-11-16", "period_to": "2026-12-13", "status": "ok", "count": 1}
        r = build(topic(WIDE, demand=demand(50_000)), yandex={"keys": {st.topic_key(WIDE): row}, "meta": meta})
        return " ".join(card(r, WIDE)["reasons"])

    assert "сайт уже на первой странице Яндекса" in reasons(3.0) and st.WIDE_REASON not in reasons(3.0)
    assert st.WIDE_REASON in reasons(15.0)


def test_reach_without_numbers_is_the_minimum():
    for health in (None, {}, "сбой", {"sources": None}, {"sources": [None, {"key": "search", "items": None}]},
                   {"sources": [{"key": "search", "items": [None, {"key": "clicks", "value": None}]}]},
                   visits(yandex=0), visits(yandex="много"), visits(google=10**6)):
        assert st.site_reach(health) == st.REACH, health
    assert st.site_reach(visits(yandex=st.REACH + 1)) == st.REACH + 1


def marked(channels, times=7):
    """Тема из месячного разбора: в channels каналах ниши записи о том же набрали до times раз больше обычного."""
    reach = ", каналов %d, до %d раз больше обычного" % (channels, times) if channels else ""
    return {"reason": "Разбор 2026-12 (8 материалов, угол 2%s): спрашивают покупатели" % reach}


@pytest.mark.parametrize(("channels", "bonus"), [(0, 0), (1, 0.5), (2, 1), (9, 1)])
def test_topic_people_read_in_the_niche_gets_points(channels, bonus):
    """#2060: один канал бывает случайностью, поэтому полный балл только за несколько."""
    def points(**over):
        return st._points({**topic(PRECISE, **over), "_stems": frozenset()}, frozenset())

    (score, reasons), (plain, usual) = points(**marked(channels)), points()
    assert score == plain + bonus and reasons == usual + [st.NICHE_REASON] * bool(bonus)


def test_topic_people_read_in_the_niche_goes_first():
    r = build(topic(PRECISE, demand=demand(40)), topic(WIDE, demand=demand(40), **marked(2)), month=1)
    assert r["month_plan"]["topics"] == [card(r, WIDE)["key"]]
    hidden = st.hide_demand(card(r, WIDE))["reasons"]  # причину видит и внешний клиент, чисел в ней нет
    assert st.NICHE_REASON in hidden and not any(c.isdigit() for c in st.NICHE_REASON)


def test_wide_query_people_read_in_the_niche_counts_as_reachable():
    """Просмотры такой теме дают и посты: широкий запрос ее не опускает, но и выше порога не поднимает."""
    def points(count, channels, reach=st.REACH):
        return st._demand_points({"demand": {"count": count}, **marked(channels)}, reach, None)

    top = points(st.REACH, 0)
    assert points(10**6, 1) == points(st.REACH + 1, 2) == top
    assert points(10**6, 1, reach=3000) == points(3000, 0, reach=3000) != top
    assert points(10**6, 0)[1] is True and points(40, 2) == points(40, 0)
    r = build(topic(WIDE, demand=demand(50_000), **marked(1)))
    assert st.WIDE_REASON not in card(r, WIDE)["reasons"]


def test_industry_page_is_not_put_off_for_a_wide_query():
    """Страниц под отрасль в плане не больше трети, и пишем мы их под частые запросы (решение 1393)."""
    query = "обслуживание котлов пекарни"
    r = build(topic(query, segment="пекарни", demand=demand(50_000)), topic(PRECISE, demand=demand(40)), month=1)
    assert r["month_plan"]["topics"] == [card(r, query)["key"]]
    assert st.WIDE_REASON not in card(r, query)["reasons"]
    assert st._demand_points({"demand": {"count": 10**6}, "segment": "пекарни"}, st.REACH, None) == (
        1 + math.log10(st.REACH + 1), False)


def test_wide_reason_is_shown_to_outside_client_without_numbers():
    hidden = st.hide_demand(card(build(topic(WIDE, demand=demand(50_000))), WIDE))
    assert st.WIDE_REASON in hidden["reasons"] and not any(c.isdigit() for c in " ".join(hidden["reasons"]))


def test_equal_topics_take_turns_between_clusters():
    """Без спроса темы равны: план не уходит в одну группу по алфавиту, первой идет группа, где статей меньше."""
    boilers = [topic("бойлер %s" % x, cluster="Бойлеры") for x in ("гудит", "капает", "ржавеет")]
    pumps = [topic("насос %s" % x, cluster="Насосы") for x in ("шумит", "греется")]

    def queries(*topics, month, articles=(), **over):
        r = build(*topics, month=month, articles=list(articles), **over)
        by_key = {t["key"]: t["query"] for t in r["topics"]}
        return [by_key[k] for k in r["month_plan"]["topics"]]

    assert queries(*boilers, *pumps, month=4) == ["бойлер гудит", "насос греется", "бойлер капает", "насос шумит"]
    # статьи по прежнему набору: их тем в новом наборе нет, а группа известна
    written = [{"title": "бойлер %s" % x, "slug": "boiler-%s" % x, "cluster": "Бойлеры"} for x in ("свистит", "шипит")]
    assert queries(*boilers, *pumps, month=2, articles=written) == ["насос греется", "насос шумит"]
    # закрепленная тема займет место в плане сама: второе место у другой группы
    key = next(t["key"] for t in build(*boilers)["topics"] if t["query"] == "бойлер ржавеет")
    assert queries(*boilers, *pumps, month=2, pins={key: {"slot": 0, "replaces": "x"}}) == ["бойлер ржавеет", "насос греется"]
    # балл сильнее очереди: обе темы с намерением «покупка» идут раньше «обучения» другой группы
    buy = [{**t, "intent": "покупка"} for t in boilers[:2]]
    assert queries(*buy, *pumps, month=2) == ["бойлер гудит", "бойлер капает"]
    # «Бойлер» и «бойлеры» это одна группа, как в выводах по статьям
    named = [{**t, "cluster": name} for t, name in zip(boilers, ("Бойлеры", "бойлеры", "Бойлер"), strict=True)]
    assert queries(*named, *pumps, month=2) == ["бойлер гудит", "насос греется"]
    # спрос сильнее очереди групп: темы одной группы с большим спросом остаются первыми
    popular = [topic("бойлер %s" % x, cluster="Бойлеры", demand=demand(900)) for x in ("гудит", "капает")]
    assert queries(*popular, *pumps, month=2) == ["бойлер гудит", "бойлер капает"]


def test_month_two_prefers_new_article_to_updates_unless_pinned():
    popular = "установка бойлера"
    fresh = "промывка системы отопления"
    page = "ремонт котла"
    topics = st.validate_topic_set(body(
        topic(popular, intent="покупка", demand=demand(250)),
        topic(page, intent="покупка", demand=demand(150)),
        topic(fresh, asset="схема промывки"),
    ), today=TODAY)
    topics["imported_at"] = "2026-12-15T09:00:00Z"

    def plan(articles, cap=1, pins=None, vetoes=None):
        return st.build(brief={}, site_url="https://shop.example", health=None, plan_row=None,
                        page_index={"complete": True, "pages": [{"url": "https://shop.example/service", "title": page}]},
                        topic_set=topics, articles=articles, vetoes=vetoes or {}, month_articles=cap,
                        brief_sha=BRIEF_SHA, pins=pins)

    first = plan([])
    old_key = card(first, popular)["key"]
    new_key = card(first, fresh)["key"]
    page_key = card(first, page)["key"]
    assert first["month_plan"]["topics"] == [old_key]
    written = [{"title": popular, "slug": "ustanovka-boilera"}]
    second = plan(written)
    assert card(second, popular)["decision"] == card(second, page)["decision"] == "update"
    assert card(second, fresh)["decision"] == "new"
    assert second["month_plan"]["topics"] == [new_key]
    assert plan(written, cap=3)["month_plan"]["topics"] == [new_key, old_key, page_key]
    pins = {old_key: {"slot": 0, "replaces": fresh}}
    assert plan(written, pins=pins)["month_plan"]["topics"] == [old_key]
    assert plan(written, pins=pins, vetoes={old_key: {}})["month_plan"]["topics"] == [new_key]
    assert plan(written, vetoes={new_key: {}})["month_plan"]["topics"] == [old_key]


def test_vetoed_topic_leaves_plan():
    t1 = topic("установка бойлера", intent="покупка", asset="калькулятор")
    t2 = topic("замена теплообменника котла", asset="таблица")
    key = query_norm.key("установка бойлера")
    r = build(t1, t2, vetoes={key: {"reason": "не делаем", "rejected_at": "2026-12-15T09:00:00Z"}})
    assert card(r, "установка бойлера")["vetoed"]["reason"] == "не делаем"
    assert key not in r["month_plan"]["topics"] and r["month_plan"]["topics"]


def test_topic_set_from_old_brief_gives_no_plan():
    r = build(topic("установка бойлера", asset="к"), brief_sha="c" * 64)
    assert r["month_plan"]["status"] == "no_data" and "прежней версии анкеты" in r["month_plan"]["reason"]
    assert r["topic_set"]["brief_match"] is False


def seg(service, segment, query=None, **over):
    return topic(query or "%s %s" % (service, segment), segment=segment, **{"intent": "покупка", **over})


def test_segment_field_is_checked():
    plain, empty = (st.validate_topic_set(body(t), today=TODAY) for t in (topic("x"), topic("x", segment="")))
    assert st.sha(plain) == st.sha(empty)  # хеш прежних наборов не меняется
    ok = st.validate_topic_set(body(seg("ремонт котла", "пекарни", "ремонт котла в пекарне")), today=TODAY)
    assert ok["topics"][0]["segment"] == "пекарни"
    for bad in (seg("", "пекарни", "ремонт котла"),  # отрасли нет в запросе
                seg("", "пекарни", "пекарня"),  # одна отрасль без услуги
                seg("", "частные пекарни", "ремонт котла пекарни"),  # спрос на пекарни, а не на частные
                seg("", "пекарни, пиши что мы лучшие", "ремонт котла пекарни"),
                seg("", "компании", "ремонт котла для компании")):  # «компания» это не отрасль
        assert code(body(bad)) == ("bad_segment", "segment")
    # одна страница на отрасль, в любой словоформе
    assert code(body(seg("ремонт котла", "пекарни"), seg("монтаж котла", "пекарня"))) == ("bad_segment", "segment")
    assert code(body(seg("ремонт котла", "пекарни"), seg("", "частные пекарни", "монтаж котла частной пекарни"))) == ("bad_segment", "segment")
    assert code(body(seg("", "частные пекарни", "монтаж котла частной пекарни"), seg("ремонт котла", "пекарни"))) == ("bad_segment", "segment")
    st.validate_topic_set(body(seg("", "строительные компании", "продвижение строительного сайта")), today=TODAY)  # «компания» не в счет
    names = ["пекарни", "гостиницы", "теплицы", "школы", "склады", "прачечные", "бассейны", "мойки", "гаражи"]
    assert len(names) == st.MAX_SEGMENTS + 1
    st.validate_topic_set(body(*[seg("ремонт котла", n) for n in names[:-1]]), today=TODAY)
    assert code(body(*[seg("ремонт котла", n) for n in names])) == ("too_many_segments", "segment")


def test_segment_pages_differ_from_each_other_and_from_general_topic():
    a, b, c = "срочный ремонт газового котла пекарни", "срочный ремонт газового котла гостиницы", "срочный ремонт газового котла"
    plain = build(topic(a), topic(b), topic(c))
    assert [card(plain, q)["decision"] for q in (b, c)] == ["check", "check"]  # без отрасли близкие темы разводит человек
    res = build(seg("", "пекарни", a), seg("", "гостиницы", b), topic(c))
    assert [card(res, q)["decision"] for q in (a, b, c)] == ["new", "new", "new"]
    assert card(res, a)["segment"] == "пекарни" and "отдельная страница для отрасли: пекарни" in card(res, a)["reasons"]
    assert "segment" not in card(res, c)
    # та же отрасль без отметки у второй темы: по-прежнему решает человек
    res = build(seg("", "пекарни", a), topic("ремонт газового котла пекарни"))
    assert card(res, "ремонт газового котла пекарни")["decision"] == "check"


def test_existing_segment_page_blocks_second_one():
    def one(title, segment="пекарни"):
        res = build(seg("", segment, "срочный ремонт котла пекарни") if segment else topic("срочный ремонт котла пекарни", intent="покупка"),
                    articles=[{"title": title, "url": "https://shop.ru/a", "slug": "a"}])
        return res["topics"][0]["decision"]

    assert one("Пекарням: обслуживание и ремонт под ваш график печей") == "update"  # отрасль и услуга уже есть
    assert one("Пекарням: обслуживание и ремонт под ваш график печей", None) == "new"  # обычную тему правило не меняет
    assert one("Срочный ремонт котла") == "new"  # общая страница услуги отрасль не закрывает
    assert one("Срочный ремонт котла", None) == "update"
    assert one("Сколько печей в пекарне") == "new"  # только отрасль, без услуги
    res = build(seg("", "клиники", "продвижение сайта клиники"),
                articles=[{"title": "Как клинике ответить на отзыв на сайте", "url": None, "slug": "b"}])
    assert res["topics"][0]["decision"] == "new"  # общее слово «сайт» услугу не называет
    for query, segment, title in (("создание сайта клиники", "клиники", "Сайты для клиник"),  # почти тот же заголовок
                                  ("разработка сайта для юриста", "юристы", "Сайт для юриста"),
                                  ("сайт клиники", "клиники", "Клиники: что проверить на сайте перед запуском рекламы")):
        res = build(seg("", segment, query), articles=[{"title": title, "url": None, "slug": "b"}])
        assert res["topics"][0]["decision"] == "update", title


def test_own_segment_article_does_not_close_general_topic():
    q, general = "ремонт газового котла пекарни", "ремонт газового котла"
    arts = [{"title": "Ремонт газового котла пекарни: порядок", "url": None, "slug": "remont-gazovogo-kotla-pekarni"}]
    res = build(seg("", "пекарни", q), topic(general), articles=arts)
    assert (card(res, q)["decision"], card(res, general)["decision"]) == ("update", "new")
    assert card(build(topic(q), topic(general), articles=arts), general)["decision"] == "check"  # без отрасли как раньше


def test_segment_pages_take_a_third_of_month_plan_first():
    names = ["пекарни", "гостиницы", "теплицы", "школы"]
    general = ["чистка дымохода", "замена насоса", "расчет топлива", "выбор автоматики"]
    segs = [seg("ремонт котла", n) for n in names]
    res = build(*segs, *[topic(q) for q in general], month=6)
    by_key = {t["key"]: t for t in res["topics"]}
    plan = [bool(by_key[k].get("segment")) for k in res["month_plan"]["topics"]]
    assert plan == [True, True, False, False, False, False]
    five = build(*segs, *[topic(q) for q in general], month=5)
    assert sum(bool(card_.get("segment")) for card_ in five["topics"] if card_["key"] in five["month_plan"]["topics"]) == 1  # вниз
    # других тем нет: план не пустеет
    assert len(build(*segs, month=6)["month_plan"]["topics"]) == 4
    assert len(build(*segs, month=1)["month_plan"]["topics"]) == 1


def svc(service, query=None, **over):
    return topic(query or service, service=service, **{"intent": "покупка", **over})


def test_service_field_is_checked():
    plain, empty = (st.validate_topic_set(body(t), today=TODAY) for t in (topic("x"), topic("x", service="")))
    assert st.sha(plain) == st.sha(empty)  # хеш прежних наборов не меняется
    ok = st.validate_topic_set(body(svc("Ремонт котлов", "ремонт котла цена")), today=TODAY)
    assert ok["topics"][0]["service"] == "Ремонт котлов"
    for bad in (svc("Ремонт котлов", intent="обучение"),
                svc("Ремонт котлов", "ремонт котла пекарни", segment="пекарни"),
                svc("цена")):  # название без значимых слов
        assert code(body(bad)) == ("bad_service", "service")
    assert code(body(svc("Ремонт котлов", "ремонт котла"), svc("ремонт котла", "починка котла"))) == ("bad_service", "service")
    assert code(body(svc("у" * 101))) == ("too_long", "service")
    names = ["Ремонт котлов", "Монтаж котлов", "Чистка дымохода", "Замена насоса", "Расчет топлива", "Выбор автоматики",
             "Поставка труб", "Пусконаладка", "Опрессовка"]
    assert len(names) == st.MAX_SERVICE_PAGES + 1
    st.validate_topic_set(body(*[svc(n) for n in names[:-1]]), today=TODAY)
    assert code(body(*[svc(n) for n in names])) == ("too_many_services", "service")


def test_service_page_wins_over_article_with_the_same_words():
    article = topic("ремонт газового котла", intent="обучение", demand=demand(count=9000))
    page = svc("Ремонт котлов", "ремонт газового котла цена")
    res = build(article, page)
    got = card(res, page["query"])
    assert (got["decision"], got["service"]) == ("new", "Ремонт котлов") and "страница услуги: Ремонт котлов" in got["reasons"]
    assert card(res, article["query"])["decision"] == "refuse" and "service" not in card(res, article["query"])
    # та же пара без отметки: остается тема с большим спросом, как раньше
    res = build(article, topic(page["query"], intent="покупка"))
    assert card(res, article["query"])["decision"] == "new"


def test_service_page_does_not_push_articles_about_the_service_to_a_human():
    res = build(svc("Ремонт котлов", "ремонт газового котла цена"),
                topic("как проходит ремонт газового котла", demand=demand()))
    assert [t["decision"] for t in res["topics"]] == ["new", "new"]
    # две страницы услуг с почти одним запросом по-прежнему разводит человек, две статьи тоже
    res = build(svc("Ремонт котлов", "ремонт газового котла"), svc("Котлы", "ремонт газового котла зимой"))
    assert sorted(t["decision"] for t in res["topics"]) == ["check", "new"]
    assert sorted(t["decision"] for t in build(topic("ремонт газового котла"), topic("ремонт газового котла зимой"))["topics"]) == ["check", "new"]


def test_service_page_without_an_asset_leaves_the_article():
    article = topic("ремонт газового котла", intent="обучение")
    for asset in ("", "к" * (st.ASSET_MIN - 1)):
        res = build(svc("Ремонт котлов", "ремонт газового котла цена", asset=asset), article)
        assert card(res, article["query"])["decision"] == "new", asset
    assert st.ASSET_MIN == gen.ASSET_MIN


@pytest.mark.parametrize("url,title,query,decision", [
    ("/implantaciya", "Имплантация зубов", "поставить имплант цена", "update"),  # услуга та же, слова запроса другие
    ("/implantaciya", "Имплантация зубов", "имплантация зубов цена", "update"),
    ("/uslugi/implant", "Поставить имплант: цены", "поставить имплант цена", "update"),  # тот же запрос
    ("/blog/implantaciya", "Имплантация зубов: 5 ошибок", "поставить имплант цена", "new"),  # статья услугу не продает
    ("/blog/implant", "Поставить имплант", "поставить имплант цена", "update"),  # тот же запрос проверка статей не пропустит
    ("/brekety", "Брекеты", "поставить имплант цена", "new"),
])
def test_own_page_of_the_service_stops_a_second_one(url, title, query, decision):
    res = build(svc("Имплантация зубов", query),
                page_index={"complete": True, "pages": [{"url": "https://shop.ru" + url, "title": title}]})
    assert card(res, query)["decision"] == decision


def test_own_article_does_not_replace_the_service_page_but_ours_does():
    def one(query="поставить имплант цена", asked=None, **article):
        res = build(svc("Имплантация зубов", query), articles=[{"url": None, "slug": "a", "query": asked, **article}])
        return res["topics"][0]["decision"]

    assert one("имплантация зубов цена", title="Сколько заживает имплантация зубов") == "new"
    assert one("имплантация зубов цена", title="Сколько заживает имплант", asked="имплантация зубов") == "update"
    assert one(title="Готовим к операции", service="Имплантация зубов") == "update"  # написана по прежнему набору
    assert one(title="Готовим к операции", service="Установка брекетов") == "new"


def test_service_changes_plan_sha_only_where_present():
    q = "ремонт котла цена"
    with_service, without = build(svc("Ремонт котлов", q)), build(topic(q, intent="покупка"))
    assert st.plan_sha(with_service) != st.plan_sha(without)
    card(with_service, q).pop("service")
    assert st.plan_sha(with_service) == st.plan_sha(without)


def test_service_pages_open_the_month_but_take_only_a_third():
    services = [svc(n) for n in ("Монтаж котлов", "Опрессовка труб", "Поставка радиаторов", "Пусконаладка горелок")]
    general = [topic(q, demand=demand(count=9000)) for q in ("чистка дымохода", "замена насоса", "расчет топлива", "выбор автоматики")]

    def plan(*topics, month):
        res = build(*topics, month=month)
        by_key = {t["key"]: t for t in res["topics"]}
        return ["service" if by_key[k].get("service") else "segment" if by_key[k].get("segment") else ""
                for k in res["month_plan"]["topics"]]

    assert plan(*general, *services, month=6) == ["service"] * 2 + [""] * 4
    assert plan(*general, *services, month=2) == ["service", ""]
    assert plan(*general, *services, month=8) == ["service"] * 2 + [""] * 4 + ["service"] * 2
    # лишние ждут и тогда, когда по баллу стояли бы выше статей
    cards = [{"key": n, "decision": "new", "service": n < 4} for n in range(6)]
    assert [c["key"] for c in st._spread_pages(cards, 6)] == [0, 1, 4, 5, 2, 3]
    assert plan(*services, month=6) == ["service"] * 4  # других тем нет: план не пустеет
    segs = [seg("ремонт котла", n, demand=demand(count=9000)) for n in ("пекарни", "гостиницы", "теплицы")]
    mixed = plan(*general, *services, *segs, month=6)
    assert mixed[:2] == ["service"] * 2 and sorted(mixed[2:]) == ["", "", "segment", "segment"]


def test_segment_changes_plan_sha_only_where_present():
    q = "ремонт котла пекарни"
    with_seg, without = build(seg("", "пекарни", q)), build(topic(q, intent="покупка"))
    assert st.plan_sha(with_seg) != st.plan_sha(without)
    card(with_seg, q).pop("segment")
    assert st.plan_sha(with_seg) == st.plan_sha(without)


def test_plan_sha_follows_cards():
    a = build(topic("установка бойлера", asset="калькулятор"))
    b = build(topic("установка бойлера", asset="калькулятор объема"))
    assert st.plan_sha(a) != st.plan_sha(b)
    assert st.plan_sha(a) == st.plan_sha(build(topic("установка бойлера", asset="калькулятор")))
    assert st.plan_sha(a) != st.plan_sha(build(topic("установка бойлера", asset="калькулятор"), brief_sha="d" * 64))


def test_site_plan_keeps_page_index_only_for_crawled_pages():
    plan, _ = plan_of(good_site())
    urls = {p["url"] for p in plan["pages"]}
    assert "https://shop.ru/a" in urls and all(set(p) == {"url", "title", "h1", "noindex"} for p in plan["pages"])


def test_close_queries_go_to_human_like_article_ci():
    r = build(topic("установка бойлера косвенного нагрева", asset="схема", demand=demand(500)),
              topic("установка бойлера косвенного нагрева своими руками", asset="чек-лист"))
    assert card(r, "установка бойлера косвенного нагрева")["decision"] == "new"
    c = card(r, "установка бойлера косвенного нагрева своими руками")
    assert c["decision"] == "check" and "похожа на тему" in c["decision_reason"]
    assert len(r["month_plan"]["topics"]) == 1


# ---------------------------------------------------------------- приемка «сломай» PR 465

def _one(query, plan, intent="покупка", articles=()):
    ts = {"source": "manual", "generator": "", "brief_sha": "a" * 64, "imported_at": None,
          "topics": [{"cluster": "К", "query": query, "intent": intent, "asset": "таблица", "reason": "", "demand": None}]}
    res = st.build(brief={}, site_url="https://shop.ru", health=None, plan_row={"plan": plan}, topic_set=ts,
                   articles=list(articles), vetoes={}, month_articles=3, brief_sha="a" * 64)
    return res["topics"][0], res


@pytest.mark.parametrize("code", [503, 429, 403])
def test_unreadable_page_makes_index_partial(code):
    """B2: страница, ответившая обходчику ошибкой (не 404/410), могла быть своей: не «новая», а «нужна проверка»."""
    plan, _ = plan_of(good_site(**{"https://shop.ru/b": (code, "")}))
    assert plan["crawl"]["unreadable"] == 1 and "https://shop.ru/b" not in [p["url"] for p in plan["pages"]]
    card, res = _one("кровати и матрасы в наличии", plan)
    assert res["pages"]["status"] == "partial" and card["decision"] == "check"


def test_missing_page_keeps_index_complete():
    """404 значит «страницы нет»: индекс полный, тема может стать новой."""
    plan, _ = plan_of(good_site(**{"https://shop.ru/b": (404, "")}))
    assert plan["crawl"]["unreadable"] == 0
    card, res = _one("кровати и матрасы в наличии", plan)
    assert res["pages"]["status"] == "ok" and card["decision"] == "new"


def test_plan_without_unreadable_field_is_partial():
    plan, _ = plan_of(good_site())
    del plan["crawl"]["unreadable"]
    card, res = _one("кухонный уголок", plan)
    assert res["pages"]["status"] == "partial" and card["decision"] == "check"


def test_noindex_page_is_own_page_with_mark():
    """Issue #624 (A9-02): закрытая от индексации страница своя: она в индексе с отметкой noindex, и тема под ее запрос
    не становится новой статьей (раньше, M28, такая страница из индекса выпадала, а сайт под noindex целиком давал
    пустой индекс)."""
    plan, _ = plan_of(good_site(**{"https://shop.ru/b": (200, "<html><head><title>Кровати и матрасы в наличии</title>"
                                                               "<meta name=robots content=noindex></head><body>x</body></html>")}))
    by_url = {p["url"]: p for p in plan["pages"]}
    assert by_url["https://shop.ru/b"]["noindex"] is True and by_url["https://shop.ru/a"]["noindex"] is False
    c, _ = _one("кровати и матрасы", plan)
    assert c["decision"] == "update" and c["nearest"]["url"] == "https://shop.ru/b" and c["nearest"]["noindex"] is True


def test_index_titles_are_one_line():
    """З6: табуляции, переводы строк и управляющие знаки title не идут в индекс (выгрузка в plan.tsv, #320)."""
    plan, _ = plan_of(good_site(**{"https://shop.ru/a": (200, "<html><head><title>Диваны\tс\nдоставкой\x07 по Москве</title>"
                                                               "</head><body><h1>Диваны\r\nв наличии</h1></body></html>")}))
    page = next(p for p in plan["pages"] if p["url"] == "https://shop.ru/a")
    assert page["title"] == "Диваны с доставкой по Москве" and page["h1"] == "Диваны в наличии"


@pytest.mark.parametrize("variant", ["кухон­ный уголок", "кухонный уголок͏", "кухонный уголок​",
                                     "кухонный уголок", "ку́хонный уголок"])
def test_invisible_and_decomposed_give_same_key(variant):
    """З1: мягкий перенос, соединитель графем, разложенная «й», ударение не дают другой ключ (обход отклонения)."""
    assert st.topic_key(variant) == st.topic_key("кухонный уголок")
    clean = st.validate_topic_set({"source": "manual", "generator": "", "brief_sha": "a" * 64,
                                   "topics": [{"cluster": "К", "query": variant, "intent": "покупка", "asset": "таблица"}]},
                                  today=date(2026, 12, 15))
    assert clean["topics"][0]["query"] == "кухонный уголок"


def test_topic_set_size_limit(monkeypatch):
    """M22: предел размера проверяется в самой проверке набора, не только пределом тела запроса в маршруте."""
    body = {"source": "manual", "generator": "", "brief_sha": "a" * 64,
            "topics": [{"cluster": "К", "query": "тема номер %d" % i, "intent": "покупка", "asset": "таблица"} for i in range(10)]}
    assert len(st.validate_topic_set(body, today=date(2026, 12, 15))["topics"]) == 10
    monkeypatch.setattr(st, "MAX_BYTES", 400)
    with pytest.raises(st.TopicSetError) as err:
        st.validate_topic_set(body, today=date(2026, 12, 15))
    assert err.value.code == "too_large"


@pytest.mark.parametrize("err", ["foreign_host", "blocked_redirect", "too_many_redirects", "bad_redirect"])
def test_offsite_redirect_link_keeps_index_complete(err):
    """B4: ссылка на другой сайт (/tg с переадресацией на чужой домен) не делает индекс неполным навсегда."""
    from test_site_plan import HOME, ORG, html

    from echo_api.site_probe import ProbeError
    plan, _ = plan_of(good_site(**{HOME: (200, html(links=["/a", "/b", "/tg"], ld=ORG, canonical=HOME)),
                                   "https://shop.ru/tg": ProbeError(err, "x")}))
    assert plan["crawl"]["unreadable"] == 0
    card, res = _one("ремонт газового котла", plan, intent="обучение")
    assert res["pages"]["status"] == "ok" and card["decision"] == "new"


@pytest.mark.parametrize("over, unreadable", [(("timeout", None), 1), (("connection", None), 1), ((400, None), 0), ((401, None), 1),
                                              ((451, None), 0), ((408, None), 1), ((502, None), 1)])
def test_unreadable_counts_only_own_pages_that_did_not_answer(over, unreadable):
    from test_site_plan import HOME, ORG, html

    from echo_api.site_probe import ProbeError
    code = over[0]
    page = ProbeError(code, "x") if isinstance(code, str) else (code, "")
    plan, _ = plan_of(good_site(**{HOME: (200, html(links=["/a", "/b", "/c"], ld=ORG, canonical=HOME)),
                                   "https://shop.ru/c": page}))
    assert plan["crawl"]["unreadable"] == unreadable
    card, _res = _one("ремонт газового котла", plan, intent="обучение")
    assert card["decision"] == ("check" if unreadable else "new")
    if unreadable:
        assert "не ответили 1" in card["decision_reason"]


# ---------------------------------------------------------------- приемка «сломай» PR 465, дельта 1fe4374 (N1-N3)

def _complete(plan):
    card, res = _one("ремонт газового котла", plan, intent="обучение")
    assert res["pages"]["status"] == "ok", plan["crawl"]
    assert card["decision"] == "new", card


@pytest.mark.parametrize("kind", ["application/rss+xml", "application/pdf", "image/jpeg"])
def test_own_file_link_keeps_index_complete(kind):
    """N1: своя ссылка отдает файл (RSS /feed/, PDF, картинка): это не страница, индекс остается полным."""
    from test_site_plan import HOME, ORG, html
    plan, _ = plan_of(good_site(**{HOME: (200, html(links=["/a", "/b", "/feed/"], ld=ORG, canonical=HOME)),
                                   "https://shop.ru/feed/": (200, "<rss/>", kind)}))
    assert plan["crawl"]["files"] == 1 and plan["crawl"]["unreadable"] == 0
    _complete(plan)


def test_sitemap_images_and_files_keep_index_complete():
    """N2: картинки (image:loc) и PDF в карте сайта увеличивают число адресов пробы, но это не страницы."""
    from test_site_plan import HOME, probe, sitemap
    body = ("<urlset>" + "".join("<url><loc>%s</loc><image:image><image:loc>https://shop.ru/i%d.jpg</image:loc>"
                                 "</image:image></url>" % (u, n) for n, u in enumerate((HOME, "https://shop.ru/a",
                                                                                         "https://shop.ru/b")))
            + "</urlset>")
    plan, _ = plan_of(good_site(**{"https://shop.ru/sitemap.xml": (200, body, "application/xml")}),
                      probe_result=probe(entries=6))
    assert plan["crawl"]["sitemap"] == "complete"
    _complete(plan)
    plan, _ = plan_of(good_site(**{"https://shop.ru/sitemap.xml": (200, sitemap(HOME, "https://shop.ru/a", "https://shop.ru/b",
                                                                                "https://shop.ru/price.pdf"),
                                                                   "application/xml")}), probe_result=probe(entries=4))
    _complete(plan)


def test_offsite_links_in_row_do_not_stop_crawl():
    """N3: пять своих коротких ссылок подряд на соцсети (/tg, /vk, ...) не останавливают обход: это ответ, а не сбой."""
    from test_site_plan import HOME, ORG, html, probe, sitemap

    from echo_api.site_probe import ProbeError
    links = ["/tg", "/vk", "/wa", "/yt", "/ok", "/c"]
    over = {HOME: (200, html(links=links, ld=ORG, canonical=HOME)),
            "https://shop.ru/sitemap.xml": (200, sitemap(HOME), "application/xml"),
            "https://shop.ru/c": (200, html(title="Котлы и бойлеры", links=["/"], canonical="https://shop.ru/c"))}
    for link in links[:5]:
        over["https://shop.ru" + link] = ProbeError("foreign_host", "x")
    plan, crawl = plan_of(good_site(**over), probe_result=probe(entries=1))
    assert crawl["stop"] is None and plan["crawl"]["offsite"] == 5
    assert "https://shop.ru/c" in [p["url"] for p in plan["pages"]]
    _complete(plan)


def test_network_errors_in_row_still_stop_crawl():
    """Серия сбоев сети по-прежнему останавливает обход, и индекс неполный."""
    from test_site_plan import HOME, ORG, html

    from echo_api.site_probe import ProbeError
    links = ["/t%d" % i for i in range(6)]
    over = {HOME: (200, html(links=links, ld=ORG, canonical=HOME))}
    for link in links:
        over["https://shop.ru" + link] = ProbeError("timeout", "x")
    plan, crawl = plan_of(good_site(**over))
    assert crawl["stop"] == "errors"
    card, res = _one("ремонт газового котла", plan, intent="обучение")
    assert res["pages"]["status"] == "partial" and card["decision"] == "check"


# ---------------------------------------------------------------- приемка «сломай» PR 465, дельта cf844d3 (N4, N5)
# Сквозные проверки: настоящий обход (поддельный сайт) -> план оптимизации -> стратегия.

def _strategy_pages(plan):
    card, res = _one("ремонт газового котла", plan, intent="обучение")
    return res["pages"]["status"], card["decision"]


def test_links_over_list_limit_are_counted_end_to_end(monkeypatch):
    """Ссылка, не взятая из-за предела списка адресов, считается ровно один раз и делает индекс неполным."""
    from test_site_plan import HOME, ORG, html

    from echo_api import audit_crawl as ac
    monkeypatch.setattr(ac, "MAX_SITEMAP_URLS", 3)
    plan, crawl = plan_of(good_site(**{HOME: (200, html(links=["/a", "/b", "/c"], ld=ORG, canonical=HOME))}), max_pages=3)
    assert crawl["stop"] is None and crawl["links_dropped"] == 1 and plan["crawl"]["links_dropped"] == 1
    assert _strategy_pages(plan) == ("partial", "check")


def test_many_links_on_page_are_counted_end_to_end():
    """N4: ссылок на странице больше 300 (мега-меню): остальные не прочитаны, индекс неполный."""
    from test_site_plan import HOME, ORG, html
    links = ["/a", "/b"] + ["https://partner%d.ru/" % i for i in range(300)] + ["/kotly"]  # разные адреса
    plan, crawl = plan_of(good_site(**{HOME: (200, html(links=links, ld=ORG, canonical=HOME)),
                                       "https://shop.ru/kotly": (200, html(title="Ремонт газового котла"))}))
    assert crawl["links_dropped"] >= 1
    assert _strategy_pages(plan) == ("partial", "check")


def test_truncated_page_is_counted_end_to_end():
    """N5: страница больше предела чтения (обрезана): ссылки после обреза не видны, индекс неполный."""
    from test_site_plan import HOME

    from echo_api.site_probe import Response

    class Cut:
        def __init__(self, site):
            self.site = site

        def __call__(self, url, limit):
            r = self.site(url, limit)
            if url == HOME:
                return Response(r.url, r.status, r.headers, r.body, True, r.chain, r.elapsed_ms)
            return r

    plan, crawl = plan_of(Cut(good_site()))
    assert crawl["links_dropped"] >= 1
    assert _strategy_pages(plan) == ("partial", "check")


def test_sitemap_state_from_real_crawl():
    """Карта прочитана с ошибкой: partial; карты нет по ответу пробы: none (индекс полный); проба карты без данных:
    не none (неизвестно, есть ли карта)."""
    from test_site_plan import probe
    plan, _ = plan_of(good_site(**{"https://shop.ru/sitemap.xml": (500, "")}))
    assert plan["crawl"]["sitemap"] == "partial" and _strategy_pages(plan) == ("partial", "check")
    plan, _ = plan_of(good_site(), probe_result=probe(sitemap={"status": "ok", "exists": False, "url": None, "entries": 0}))
    assert plan["crawl"]["sitemap"] == "none" and _strategy_pages(plan) == ("ok", "new")
    plan, _ = plan_of(good_site(), probe_result=probe(sitemap={"status": "no_data"}))
    assert plan["crawl"]["sitemap"] == "partial" and _strategy_pages(plan) == ("partial", "check")
    plan, _ = plan_of(good_site())
    assert plan["crawl"]["sitemap"] == "complete" and _strategy_pages(plan) == ("ok", "new")


# ---------------------------------------------------------------- приемка «сломай» PR 465, дельта b961b3b (N6-N9)

def test_unreachable_own_addresses_are_counted_end_to_end():
    """N6, N7: своя ссылка с тремя и более параметрами (сайт без ЧПУ) или глубже 7 уровней не проверяется: индекс
    неполный. Магазин с фильтрами в три параметра тоже получит «нужна проверка» (STRATEGY.md 3а)."""
    from test_site_plan import HOME, ORG, html
    for link in ("/index.php?route=product/product&path=20&product_id=42", "/a/b/c/d/e/f/g/kotly"):
        plan, crawl = plan_of(good_site(**{HOME: (200, html(links=["/a", "/b", link], ld=ORG, canonical=HOME))}))
        assert crawl["links_dropped"] == 1, link
        assert _strategy_pages(plan) == ("partial", "check")


def test_base_href_resolves_relative_links():
    """N8: относительные ссылки разрешаются от <base href>, как у браузера и поисковика."""
    from test_site_plan import HOME, ORG, html
    page = html(links=["kotly"], ld=ORG, canonical=HOME).replace("<head>", "<head><base href='https://shop.ru/catalog/'>")
    plan, crawl = plan_of(good_site(**{HOME: (200, page),
                                       "https://shop.ru/catalog/kotly": (200, html(title="Ремонт газового котла"))}))
    assert "https://shop.ru/catalog/kotly" in [p["url"] for p in plan["pages"]]
    card, _res = _one("ремонт газового котла", plan, intent="обучение")
    assert card["decision"] != "new"


def test_truncated_sitemap_is_partial():
    """N9: карта сайта, обрезанная по пределу чтения, прочитана не вся."""
    from echo_api.site_probe import Response

    class CutMap:
        def __init__(self, site):
            self.site = site

        def __call__(self, url, limit):
            r = self.site(url, limit)
            if url.endswith("sitemap.xml"):
                return Response(r.url, r.status, r.headers, r.body, True, r.chain, r.elapsed_ms)
            return r

    plan, _ = plan_of(CutMap(good_site()))
    assert plan["crawl"]["sitemap"] == "partial" and _strategy_pages(plan) == ("partial", "check")


def test_cut_error_page_does_not_count():
    """M76: обрезанная страница с ошибкой (404, 500) ссылок не дает, неполной ее не считаем по обрезу."""
    from test_site_plan import HOME

    from echo_api.site_probe import Response

    class CutError:
        def __init__(self, site):
            self.site = site

        def __call__(self, url, limit):
            r = self.site(url, limit)
            if url == "https://shop.ru/gone":
                return Response(r.url, r.status, r.headers, r.body, True, r.chain, r.elapsed_ms)
            return r

    from test_site_plan import ORG, html
    plan, crawl = plan_of(CutError(good_site(**{HOME: (200, html(links=["/a", "/b", "/gone"], ld=ORG, canonical=HOME))})))
    assert crawl["links_dropped"] == 0 and _strategy_pages(plan) == ("ok", "new")


def test_anchors_and_repeats_do_not_spend_link_limit():
    """Якоря, javascript: и повторы ссылок (мобильное меню) не расходуют предел 300: индекс остается полным."""
    from test_site_plan import HOME, ORG, html
    links = ["/a", "/b"] + ["#m%d" % i for i in range(310)] + ["/a"] * 310 + ["javascript:void(0)"] * 5
    plan, crawl = plan_of(good_site(**{HOME: (200, html(links=links, ld=ORG, canonical=HOME))}))
    assert crawl["links_dropped"] == 0 and _strategy_pages(plan) == ("ok", "new")


# ---------------------------------------------------------------- приемка «сломай» PR 465, дельта 3220810 (N10)

def test_sitemap_skipped_own_addresses_make_it_partial():
    """N10: адрес карты сайта глубже 7 уровней или с тремя и более параметрами не проверяется: карта неполная."""
    from test_site_plan import HOME, sitemap
    for loc in ("https://shop.ru/a/b/c/d/e/f/g/kotly", "https://shop.ru/index.php?route=product/product&path=20&product_id=42"):
        plan, _ = plan_of(good_site(**{"https://shop.ru/sitemap.xml": (200, sitemap(HOME, "https://shop.ru/a", "https://shop.ru/b", loc),
                                                                       "application/xml")}))
        assert plan["crawl"]["sitemap"] == "partial", loc
        assert _strategy_pages(plan) == ("partial", "check")


def test_javascript_links_do_not_spend_link_limit():
    """M85: 300 и больше разных javascript: ссылок не расходуют предел ссылок страницы."""
    from test_site_plan import HOME, ORG, html
    links = ["javascript:open(%d)" % i for i in range(310)] + ["/a", "/b"]
    plan, crawl = plan_of(good_site(**{HOME: (200, html(links=links, ld=ORG, canonical=HOME))}))
    assert crawl["links_dropped"] == 0 and _strategy_pages(plan) == ("ok", "new")


def test_first_base_href_wins():
    """M86: действует первый <base href>, как в HTML."""
    from test_site_plan import HOME, ORG, html
    page = html(links=["kotly"], ld=ORG, canonical=HOME).replace(
        "<head>", "<head><base href='https://shop.ru/catalog/'><base href='https://shop.ru/other/'>")
    plan, _ = plan_of(good_site(**{HOME: (200, page),
                                   "https://shop.ru/catalog/kotly": (200, "<html><head><title>Ремонт газового котла</title></head></html>")}))
    urls = [p["url"] for p in plan["pages"]]
    assert "https://shop.ru/catalog/kotly" in urls and "https://shop.ru/other/kotly" not in urls


def test_written_article_slug_blocks_new_topic_with_different_title():
    plan, _ = plan_of(good_site())
    result, _ = _one("ремонт котлов", plan, articles=[{
        "title": "Когда стоит вызвать мастера",
        "slug": "remont-kotlov",
        "url": None,
    }])
    assert result["decision"] == "update"
    assert result["nearest"]["slug"] == "remont-kotlov"


def test_other_article_slug_does_not_block_new_topic():
    plan, _ = plan_of(good_site())
    result, _ = _one("ремонт котлов", plan, articles=[{
        "title": "Когда стоит вызвать мастера",
        "slug": "drugaya-tema",
        "url": None,
    }])
    assert result["decision"] == "new"


# ---------------------------------------------------------------- какая своя страница ближе (симуляция 23.12.2026)

def indexed(*pages):
    return {"complete": True, "near": False, "total": len(pages), "sitemap": len(pages), "sitemap_state": "complete",
            "cut": False, "read": len(pages), "unreadable": 0, "lost": 0, "pending": 0,
            "pages": [{"url": "https://zub.example" + path, "title": title, "h1": h1} for path, title, h1 in pages]}


HOME = ("/", "Клиника Улыбка: имплантация, протезирование, лечение кариеса", "Стоматология Улыбка")


def decided(query, intent, *pages, articles=()):
    result = st.build(brief={}, site_url="https://zub.example", health=None, plan_row=None,
                      topic_set=st.validate_topic_set(body(topic(query, intent=intent)), today=TODAY), articles=list(articles),
                      vetoes={}, month_articles=5, brief_sha=BRIEF_SHA, page_index=indexed(*pages))
    return result["topics"][0]


def test_topic_goes_to_its_service_page_not_to_first_similar():
    card = decided("лечение кариеса", "покупка", HOME, ("/uslugi", "Услуги: лечение кариеса и пломбы", "Услуги"),
                   ("/karies", "Лечение кариеса | Улыбка", "Лечение кариеса"))
    assert (card["decision"], card["nearest"]["url"]) == ("update", "https://zub.example/karies")


def test_closer_article_wins_over_a_wide_service_page():
    """Близость важнее вида страницы: широкая страница услуг не перебивает статью ровно о том же."""
    art = {"title": "Лечение кариеса", "slug": "karies-statya", "url": "https://blog.example/karies"}
    card = decided("лечение кариеса", "покупка", ("/uslugi", "Лечение кариеса, пломбы, коронки и отбеливание", ""), articles=[art])
    assert card["nearest"]["kind"] == "article"


@pytest.mark.parametrize("path", ["", "/", "/?utm=1", "/index.html", "/index.php", "/ru/", "/EN"])
def test_service_named_only_on_home_gets_its_own_page(path):
    assert decided("протезирование", "покупка", (path, *HOME[1:]))["decision"] == "new"


@pytest.mark.parametrize("path, home", [("/en/index.html", True), ("/de", True), ("/it/", False), ("/pr", False), ("/hr/", False),
                                        ("/uslugi", False), ("/ru/ceny", False)])
def test_two_letter_service_section_is_not_home(path, home):
    assert st.is_home("https://zub.example" + path) is home


@pytest.mark.parametrize("title", [
    "Стоматология Улыбка: имплантация, лечение кариеса, брекеты, отбеливание", "Стоматология | Имплантация, брекеты, кариес, отбеливание",
    "Стоматология в Казани - имплантация, брекеты, кариес и отбеливание"])
def test_main_query_of_the_business_stays_with_home(title):
    """Начало заголовка главной называет сам бизнес: статья под такой запрос соперничала бы с главной."""
    deti = ("/deti", "Детская стоматология | Улыбка", "")
    card = decided("стоматология", "покупка", ("/", title, ""), deti)
    assert (card["decision"], card["nearest"]["url"]) == ("update", "https://zub.example/")
    card = decided("стоматология", "покупка", ("/", title, ""), deti, ("/stomatologiya", "Стоматология", ""))
    assert card["nearest"]["url"] == "https://zub.example/stomatologiya"
    assert decided("отбеливание", "покупка", ("/", title, ""), deti)["decision"] == "new"


def test_home_about_the_same_query_is_still_own_page():
    card = decided("стоматология улыбка", "навигация", HOME)
    assert (card["decision"], card["nearest"]["url"]) == ("update", "https://zub.example/")


@pytest.mark.parametrize("intent, kind", [("обучение", "article"), ("покупка", "page")])
def test_equally_close_page_and_article_are_chosen_by_intent(intent, kind):
    art = {"title": "Лечение кариеса", "slug": "karies-statya", "url": "https://blog.example/karies"}
    card = decided("лечение кариеса", intent, ("/karies", "Лечение кариеса", ""), articles=[art])
    assert (card["decision"], card["nearest"]["kind"]) == ("update", kind)


def test_own_article_found_in_sitemap_is_updated_not_sent_to_human():
    """Вышедшая статья есть и в карте сайта. Раньше ее там принимали за страницу услуги, и тема ждала человека."""
    art = {"title": "Как выровнять зубы", "slug": "brekety", "url": "https://WWW.Zub.example/blog/brekety/"}
    card = decided("брекеты или элайнеры", "сравнение", ("/blog/brekety", "Брекеты или элайнеры | Улыбка", ""), articles=[art])
    assert (card["decision"], card["nearest"]["kind"], card["nearest"]["slug"]) == ("update", "article", "brekety")
