"""Выводы из замеров нейросетей (Issue #972, решение 984): разрыв с конкурентами, источники, сравнение периодов,
порядок упоминания, возможные повторы вопросов панели, маршруты админки. Повторы платных вызовов и проверка модели:
test_ai_probe_runner.py. Сеть и модели не вызываются: ответы записываются через ai_probe_store."""
from datetime import UTC, date, datetime

import pytest
from helpers import ORIGIN
from sqlalchemy import select, update
from test_ai_panel import BRIEF
from test_ai_panel_api import admin_url, setup
from test_ai_probe_store import approved_panel, general_keys
from test_strategy_api import sign_boss

from echo_api import ai_insights as ins
from echo_api import ai_panel as ap
from echo_api import ai_panel_service as svc
from echo_api import ai_probe_store as st
from echo_api.models import AiProbeAnswer, AiProbeRun

H = {"Origin": ORIGIN}
TODAY = date(2026, 12, 18)
GAP = "Рекомендуем Лотос и Гвоздика, у них хорошие диваны."
OWN = "Рекомендуем Ромашка, сайт shop.ru, и еще Лотос."
NONE = "Диваны бывают разные, выбирайте по размеру."


def moment(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 9, 0, tzinfo=UTC)


def make_run(db, cid, texts, *, system="alice", kind="search", mode="live", planned=date(2026, 12, 1), finished=None,
             cites=None, status="done"):
    """Замер: texts это тексты по порядку general-вопросов (None: нет ответа), cites: источники по номеру вопроса."""
    run = st.create_run(db, cid, system=system, kind=kind, route="direct", planned_for=planned, mode=mode,
                        model="m-1")
    panel = svc.approved(db, cid)
    keys = general_keys(db, panel)
    for i, body in enumerate(texts):
        if body is None:
            st.record_failure(db, run, keys[i], error="timeout", attempts=3)
        elif isinstance(body, tuple):  # (текст, complete)
            st.record_answer(db, run, keys[i], text=body[0], complete=body[1])
        else:
            st.record_answer(db, run, keys[i], text=body, citations=(cites or {}).get(i, []))
    st.finish_run(db, run, status)
    if finished is not None:
        db.execute(update(AiProbeRun).where(AiProbeRun.id == run.id).values(finished_at=moment(finished)))
    db.commit()
    return run


def full(first, count=15, rest=NONE):
    return [first] + [rest] * (count - 1)


# --- разрыв -------------------------------------------------------------------------------------------------------

def test_gap_is_a_complete_answer_with_a_competitor_and_without_the_client(db):
    cid, panel = approved_panel(db)
    keys = general_keys(db, panel)
    texts = [GAP, OWN, NONE, ("Лотос и обрыв на полусл", False), None,
             "Лотос лучше всех, смотрите lotos.ru"] + [NONE] * 9
    make_run(db, cid, texts, finished=TODAY)
    out = ins.gaps(db, cid, today=TODAY)
    assert [i["question_key"] for i in out["items"]] == [keys[0], keys[5]]
    first = out["items"][0]
    assert first["system"] == "alice" and first["kind"] == "search" and first["ok_runs"] == 1 and first["gap_runs"] == 1
    assert first["last_gap_on"] == "2026-12-18" and first["gap_in_latest_run"] is True
    assert {c["label"] for c in first["competitors"]} == {"Лотос", "Гвоздика"}
    assert out["gap_answers"] == 2 and out["ok_answers"] == 13 and out["not_counted"] == 2  # обрыв и «нет ответа»
    assert out["competitors_listed"] == 3  # весь список панели, а не только названные в ответах
    assert out["panel_version"] == 1 and out["demo"] is False and "не доказанная причина" in out["note"]
    assert out["items"][0]["question"] and out["runs"] == [
        {"system": "alice", "kind": "search", "measured_on": "2026-12-18", "status": "done"}]


def test_a_cut_off_answer_that_names_a_competitor_is_not_a_gap(db):
    """Обрыв: отсутствие клиента в обрезанном тексте ничего не доказывает (признаки None), разрыва нет."""
    cid, panel = approved_panel(db)
    make_run(db, cid, [("Лотос и Гвоздика назва", False)] + [NONE] * 14, finished=TODAY)
    out = ins.gaps(db, cid, today=TODAY)
    assert out["items"] == [] and out["gap_answers"] == 0 and out["not_counted"] == 1


def test_a_link_to_the_client_site_or_a_domain_mention_removes_the_gap(db):
    cid, panel = approved_panel(db)
    texts = [GAP, GAP, GAP, GAP] + [NONE] * 11
    run = make_run(db, cid, texts, cites={1: ["https://shop.ru/diwany"], 2: ["https://blog.shop.ru/a"]},
                   finished=TODAY)
    out = ins.gaps(db, cid, today=TODAY)
    keys = general_keys(db, panel)
    assert [i["question_key"] for i in out["items"]] == [keys[0], keys[3]]  # ссылка на сайт и поддомен: не разрыв
    assert db.get(AiProbeAnswer, (run.id, keys[1])).site_linked is True


def test_a_competitor_only_in_the_source_list_counts_with_its_way(db):
    cid, panel = approved_panel(db)
    make_run(db, cid, [NONE] + [NONE] * 14, cites={0: ["https://www.lotos.ru/catalog?utm_source=x"]}, finished=TODAY)
    item = ins.gaps(db, cid, today=TODAY)["items"][0]
    assert item["competitors"] == [{"label": "Лотос", "runs": 1, "via": ["link"]}]


def test_default_window_is_the_latest_run_of_each_system_and_days_widen_it(db):
    cid, panel = approved_panel(db)
    keys = general_keys(db, panel)
    make_run(db, cid, full(GAP), planned=date(2026, 11, 1), finished=date(2026, 11, 10))
    make_run(db, cid, full(GAP), planned=date(2026, 12, 1), finished=date(2026, 12, 10))
    make_run(db, cid, full(NONE), planned=date(2026, 12, 16), finished=TODAY)  # последний замер без разрыва
    make_run(db, cid, full(GAP), system="gpt", planned=date(2026, 12, 1), finished=date(2026, 12, 10))
    latest = ins.gaps(db, cid, today=TODAY)
    assert [(i["system"], i["question_key"]) for i in latest["items"]] == [("gpt", keys[0])]
    assert latest["scope"] == "latest" and len(latest["runs"]) == 2
    month = ins.gaps(db, cid, days=30, today=TODAY)
    alice = next(i for i in month["items"] if i["system"] == "alice")
    assert alice["gap_runs"] == 1 and alice["ok_runs"] == 2 and alice["gap_in_latest_run"] is False
    assert alice["last_gap_on"] == "2026-12-10"  # замер 10.11 вне 30 суток
    year = ins.gaps(db, cid, days=90, today=TODAY)
    assert next(i for i in year["items"] if i["system"] == "alice")["gap_runs"] == 2


def test_fake_runs_are_a_separate_demo_and_branded_questions_do_not_count(db):
    cid, panel = approved_panel(db)
    make_run(db, cid, full(GAP), mode="fake", finished=TODAY)
    assert ins.gaps(db, cid, today=TODAY)["items"] == []  # настоящих замеров нет
    demo = ins.gaps(db, cid, mode="fake", today=TODAY)
    assert demo["demo"] is True and len(demo["items"]) == 1
    branded = [q.question_key for q in svc.questions_of(db, panel.id) if q.kind == "branded"][0]
    live = st.create_run(db, cid, system="gpt", kind="search", route="direct", planned_for=date(2026, 12, 2),
                         mode="live")
    st.record_answer(db, live, branded, text=GAP)
    st.finish_run(db, live, "done")
    db.commit()
    assert ins.gaps(db, cid, today=TODAY)["items"] == []


def test_no_panel_and_bad_arguments(db):
    from test_ai_panel import make_client

    cid = make_client(db, "bare", "https://bare.ru")
    out = ins.gaps(db, cid, today=TODAY)
    assert out["items"] == [] and out["panel_version"] is None and out["runs"] == [] and out["competitors_listed"] == 0
    for bad in ({"mode": "paid"}, {"days": 0}, {"days": 366}, {"days": True}):
        with pytest.raises(ins.InsightError):
            ins.gaps(db, cid, **bad)


def test_without_competitors_the_empty_gap_says_there_is_nobody_to_compare_with(db):
    cid, _ = approved_panel(db, brief={**BRIEF, "competitors": ""})
    make_run(db, cid, full(GAP), finished=TODAY)
    out = ins.gaps(db, cid, today=TODAY)
    assert out["items"] == [] and out["ok_answers"] == 15 and out["competitors_listed"] == 0


def test_another_panel_version_does_not_mix_in(db):
    cid, panel = approved_panel(db)
    make_run(db, cid, full(GAP), finished=date(2026, 12, 10))
    svc.start_draft(db, cid, None)
    svc.approve(db, cid, None)
    db.commit()
    out = ins.gaps(db, cid, days=30, today=TODAY)
    assert out["panel_version"] == 2 and out["items"] == [] and out["runs"] == []


# --- источники ----------------------------------------------------------------------------------------------------

def test_source_urls_lose_fragments_and_tracking_but_keep_meaningful_parameters():
    clean = ins.clean_source_url
    assert clean("https://www.Lotos.ru/Catalog?utm_source=a&id=7&gclid=1&fbclid=2&msclkid=3&UTM_x=1#top") == \
        "https://lotos.ru/Catalog?id=7"
    assert clean("lotos.ru") == "http://lotos.ru/"
    assert clean("https://lotos.ru:8443/a?") == "https://lotos.ru:8443/a"
    for bad in ("mailto:a@b.ru", "javascript:alert(1)", "http://127.0.0.1/a", "http://localhost/", "", None, 5,
                "ftp://lotos.ru/a"):
        assert clean(bad) is None


def test_sources_group_by_registrable_domain_count_answers_once_and_split_by_system(db):
    cid, panel = approved_panel(db)
    cites = {
        0: ["https://lotos.ru/a?utm_source=x", "https://lotos.ru/a", "https://www.lotos.ru/b", "https://shop.ru/c"],
        1: ["https://blog.example.org/post#p1", "https://lotos.ru/a#x"],
        2: ["https://news.example.org/x", "mailto:x@y.ru"],
    }
    make_run(db, cid, full(GAP, 3), cites=cites, finished=TODAY)
    make_run(db, cid, full(NONE, 3), system="gpt", cites={0: ["https://lotos.ru/a"]}, finished=TODAY)
    out = ins.sources(db, cid, today=TODAY)
    by = {d["domain"]: d for d in out["domains"]}
    lotos = by["lotos.ru"]
    assert lotos["class"] == "competitor" and lotos["competitor"] == "Лотос"
    assert lotos["answers"] == 3 and lotos["questions"] == 2  # две страницы в одном ответе это один ответ
    assert lotos["systems"] == [{"system": "alice", "kind": "search", "answers": 2},
                                {"system": "gpt", "kind": "search", "answers": 1}]
    assert lotos["examples"][0] == {"url": "https://lotos.ru/a", "answers": 3}
    assert {"url": "https://lotos.ru/b", "answers": 1} in lotos["examples"]
    assert by["shop.ru"]["class"] == "own" and by["example.org"]["class"] == "other"
    assert by["example.org"]["answers"] == 2 and by["example.org"]["questions"] == 2
    assert out["ok_answers"] == 6 and out["ignored_urls"] == 1 and out["total_domains"] == 3
    assert out["by_class"] == {"own": {"domains": 1, "answers": 1}, "competitor": {"domains": 1, "answers": 3},
                               "other": {"domains": 1, "answers": 2}, "unknown": {"domains": 0, "answers": 0}}
    assert [d["domain"] for d in out["domains"]][0] == "lotos.ru"  # по числу ответов, затем по домену


def test_sources_cap_examples_and_domains_and_skip_unusable_answers(db):
    cid, panel = approved_panel(db)
    many = ["https://lotos.ru/p%d" % n for n in range(30)]
    make_run(db, cid, [GAP, ("Лотос оборван", False)] + [NONE] * 13, cites={0: many}, finished=TODAY)
    out = ins.sources(db, cid, today=TODAY, limit=1)
    assert len(out["domains"]) == 1 and len(out["domains"][0]["examples"]) == ins.EXAMPLES == 20
    assert out["ok_answers"] == 14  # оборванный ответ источников не дает
    assert ins.sources(db, cid, today=TODAY, limit=0)["domains"] == []


@pytest.mark.parametrize(("url", "place"), [
    ("https://yandex.com/maps/org/1", "yandex.ru/maps"), ("https://yandex.ru/profile/1", "yandex.ru/maps"),
    ("https://maps.yandex.ru/1", "yandex.ru/maps"), ("https://yandex.com/q/1", "yandex.ru"),
    ("https://market.yandex.ru/product/1", "market.yandex.ru"), ("https://yandex.ru/uslugi/1", "uslugi.yandex.ru"),
    ("https://google.com/maps/place/1", "google.com/maps"), ("https://google.ru/maps/1", "google.com/maps"),
    ("https://maps.google.com/1", "google.com/maps"), ("https://google.ru/search", "google.com"),
    ("https://2gis.com/moscow/firm/1", "2gis.ru"), ("https://vk.ru/lotos", "vk.com"),
    ("https://youtu.be/1", "youtube.com")])
def test_every_portal_section_and_mirror_has_its_place(url, place):
    assert ins._place(ins.aa.host_of(url), url) == place


def test_portal_sections_are_separate_places_and_mirrors_are_one(db):
    """«Яндекс Карты в N ответах» это счет карт, а не всего yandex.ru; vk.ru и vk.com это одно место."""
    cid, _ = approved_panel(db)
    cites = {
        0: ["https://yandex.ru/maps/org/a/1", "https://yandex.ru/maps/org/b/2", "https://www.yandex.ru/q/article/1"],
        1: ["https://yandex.ru/profile/3", "https://maps.yandex.ru/?ll=1"],
        2: ["https://yandex.ru/q/article/2", "https://yandex.ru/mapsnews/1", "https://news.yandex.ru/1"],
        3: ["https://yandex.ru/uslugi/y", "https://uslugi.yandex.ru/x", "https://m.vk.ru/wall-1"],
        4: ["https://vk.com/wall-2", "https://yandex.ru"],
    }
    make_run(db, cid, full(NONE), cites=cites, finished=TODAY)
    out = ins.sources(db, cid, today=TODAY)
    assert {d["domain"]: d["answers"] for d in out["domains"]} == {
        "yandex.ru/maps": 2, "yandex.ru": 3, "uslugi.yandex.ru": 1, "vk.com": 2}
    assert out["total_domains"] == 4 and {d["class"] for d in out["domains"]} == {"other"}
    maps = next(d for d in out["domains"] if d["domain"] == "yandex.ru/maps")
    assert len(maps["examples"]) == 4 and not any("/q/" in e["url"] for e in maps["examples"])


def test_a_host_missing_from_the_parsed_links_is_unknown_not_other(db):
    cid, panel = approved_panel(db)
    run = make_run(db, cid, full(GAP), cites={0: ["https://lotos.ru/a"]}, finished=TODAY)
    db.execute(update(AiProbeAnswer).where(AiProbeAnswer.run_id == run.id).values(links=[]))
    db.commit()
    out = ins.sources(db, cid, today=TODAY)
    assert out["domains"][0]["class"] == "unknown" and out["by_class"]["unknown"]["domains"] == 1


# --- порядок упоминания -------------------------------------------------------------------------------------------

def test_order_counts_only_answers_with_both_the_client_and_a_competitor(db):
    cid, panel = approved_panel(db)
    texts = ["Ромашка первая, потом Лотос.", "Сначала Лотос, затем Ромашка.", "Только Ромашка.", GAP, NONE,
             "Ромашка, Лотос, Гвоздика."] + [NONE] * 9
    make_run(db, cid, texts, finished=TODAY)
    out = ins.order_observation(db, cid, today=TODAY)
    assert out["systems"] == [{"system": "alice", "kind": "search", "both": 3, "client_first": 2,
                               "competitor_first": 1}]
    assert "не позиция" in out["note"]


# --- сравнение периодов -------------------------------------------------------------------------------------------

def period(db, cid, mentioned_n, finished, planned, ok=15):
    texts = [OWN if i < mentioned_n else NONE for i in range(ok)] + [None] * (15 - ok)
    return make_run(db, cid, texts, planned=planned, finished=finished)


def test_comparable_periods_give_the_change_in_percentage_points(db):
    cid, panel = approved_panel(db)
    period(db, cid, 3, date(2026, 11, 10), date(2026, 11, 1))  # прежние 30 суток: 3 из 15
    period(db, cid, 6, date(2026, 12, 10), date(2026, 12, 1))  # текущие: 6 из 15
    out = ins.compare_periods(db, cid, "alice", "search", days=30, today=TODAY)
    assert out["status"] == "comparable" and out["common_cells"] == 15 and out["min_share"] == 0.75
    assert out["current"]["mention_level"] == 40.0 and out["previous"]["mention_level"] == 20.0
    assert out["delta"] == {"mention": 20.0, "link": 0.0} and out["delta_basis"] == "общие ячейки"
    assert out["current"]["coverage"] == 1.0 and out["current"]["planned"] == 15 and out["demo"] is False


def test_no_data_and_no_previous_have_no_change(db):
    cid, panel = approved_panel(db)
    assert ins.compare_periods(db, cid, "alice", "search", today=TODAY)["status"] == "no_data"
    period(db, cid, 6, date(2026, 12, 10), date(2026, 12, 1))
    out = ins.compare_periods(db, cid, "alice", "search", today=TODAY)
    assert out["status"] == "no_previous" and out["delta"] is None and out["current"]["mention_level"] == 40.0
    assert out["previous"]["mention_level"] is None and out["previous"]["coverage"] is None
    only_old = ins.compare_periods(db, cid, "alice", "search", today=date(2027, 1, 20))
    assert only_old["status"] == "no_data" and only_old["delta"] is None


def test_a_run_without_its_own_conclusion_does_not_enter_the_comparison(db):
    """Решения 141 и 142: замер, где полных ответов меньше 75%, вывода не дает; в сравнение он не входит."""
    cid, panel = approved_panel(db)
    period(db, cid, 3, date(2026, 11, 10), date(2026, 11, 1), ok=11)  # 11 из 15 = 73% < 75%
    period(db, cid, 6, date(2026, 12, 10), date(2026, 12, 1))
    out = ins.compare_periods(db, cid, "alice", "search", days=30, today=TODAY)
    assert out["status"] == "incomplete" and out["delta"] is None and out["previous"]["coverage"] == 0.73
    assert out["previous"]["usable_runs"] == 0 and out["previous"]["skipped_runs"] == 1
    assert out["previous"]["mention_level"] is None  # ячеек из замера без вывода нет
    assert out["current"]["mention_level"] == 40.0  # уровень текущего окна показывается


def test_a_weak_run_next_to_a_good_one_is_skipped_not_averaged_in(db):
    """Два замера в окне: 15 из 15 и 8 из 15 (в сумме 77%): второй сам по себе малая выборка, в сравнение не входит."""
    cid, panel = approved_panel(db)
    period(db, cid, 3, date(2026, 11, 10), date(2026, 11, 1))
    period(db, cid, 6, date(2026, 12, 2), date(2026, 12, 1))
    period(db, cid, 15, date(2026, 12, 12), date(2026, 12, 11), ok=8)  # все 8 ответов с упоминанием, замер слабый
    out = ins.compare_periods(db, cid, "alice", "search", days=30, today=TODAY)
    assert out["status"] == "comparable" and out["current"]["runs"] == 2
    assert out["current"]["usable_runs"] == 1 and out["current"]["skipped_runs"] == 1
    assert out["current"]["received"] == 23 and out["current"]["coverage"] == 0.77  # покрытие честное, по всем
    assert out["current"]["mention_level"] == 40.0 and out["delta"]["mention"] == 20.0  # слабый замер не влияет


def test_a_run_cut_by_the_limit_even_with_enough_answers_is_skipped(db):
    cid, panel = approved_panel(db)
    keys = general_keys(db, panel)
    period(db, cid, 3, date(2026, 11, 10), date(2026, 11, 1))
    run = period(db, cid, 6, date(2026, 12, 10), date(2026, 12, 1), ok=14)
    db.execute(update(AiProbeAnswer).where(AiProbeAnswer.run_id == run.id, AiProbeAnswer.question_key == keys[14])
               .values(status="limit", error="limit"))
    db.commit()
    out = ins.compare_periods(db, cid, "alice", "search", days=30, today=TODAY)
    assert out["status"] == "incomplete" and out["current"]["skipped_runs"] == 1


def test_levels_and_the_change_use_the_same_cells_and_both_are_shown(db):
    """Прежнее окно: ответы на q1-q14 без упоминаний; текущее: q1-q15, упомянут только q15. Уровни по всем ячейкам
    0 и 6,7, но изменение по общим ячейкам 0,0: администратор видит и то, и другое, с подписью основы."""
    cid, panel = approved_panel(db)
    make_run(db, cid, [NONE] * 14 + [None], planned=date(2026, 11, 1), finished=date(2026, 11, 10))
    make_run(db, cid, [NONE] * 14 + [OWN], planned=date(2026, 12, 1), finished=date(2026, 12, 10))
    out = ins.compare_periods(db, cid, "alice", "search", days=30, today=TODAY)
    assert out["status"] == "comparable" and out["common_cells"] == 14
    assert out["previous"]["mention_level"] == 0.0 and out["current"]["mention_level"] == 6.7
    assert out["previous"]["mention_level_common"] == 0.0 and out["current"]["mention_level_common"] == 0.0
    assert out["delta"] == {"mention": 0.0, "link": 0.0} and out["delta_basis"] == "общие ячейки"


def test_exactly_the_threshold_is_comparable(db):
    cid, panel = approved_panel(db)
    period(db, cid, 3, date(2026, 11, 10), date(2026, 11, 1), ok=12)  # 12 из 15 = 80%
    period(db, cid, 6, date(2026, 12, 10), date(2026, 12, 1), ok=12)
    assert ins.compare_periods(db, cid, "alice", "search", days=30, today=TODAY)["status"] == "comparable"


def test_a_new_panel_version_is_a_scope_change(db):
    cid, panel = approved_panel(db)
    period(db, cid, 3, date(2026, 11, 10), date(2026, 11, 1))
    svc.start_draft(db, cid, None)
    svc.approve(db, cid, None)
    db.commit()
    period(db, cid, 6, date(2026, 12, 10), date(2026, 12, 1))
    out = ins.compare_periods(db, cid, "alice", "search", days=30, today=TODAY)
    assert out["status"] == "scope_changed" and out["common_cells"] == 0 and out["delta"] is None
    assert out["current"]["mention_level"] == 40.0 and out["previous"]["mention_level"] == 20.0


def test_other_systems_modes_and_unfinished_runs_do_not_mix_into_the_comparison(db):
    cid, panel = approved_panel(db)
    period(db, cid, 3, date(2026, 11, 10), date(2026, 11, 1))
    period(db, cid, 6, date(2026, 12, 10), date(2026, 12, 1))
    make_run(db, cid, full(OWN), system="gpt", planned=date(2026, 12, 1), finished=date(2026, 12, 10))
    make_run(db, cid, full(OWN), mode="fake", planned=date(2026, 12, 2), finished=date(2026, 12, 10))
    make_run(db, cid, full(OWN), planned=date(2026, 12, 3), finished=date(2026, 12, 11), status="limit")
    out = ins.compare_periods(db, cid, "alice", "search", days=30, today=TODAY)
    assert out["status"] == "comparable" and out["current"]["runs"] == 1 and out["current"]["mention_level"] == 40.0
    demo = ins.compare_periods(db, cid, "alice", "search", mode="fake", days=30, today=TODAY)
    assert demo["demo"] is True and demo["status"] == "no_previous" and demo["current"]["runs"] == 1


def test_cells_weigh_equally_when_a_window_has_two_runs(db):
    cid, panel = approved_panel(db)
    period(db, cid, 15, date(2026, 11, 5), date(2026, 11, 1))  # прежние: все 15 из 15
    period(db, cid, 15, date(2026, 12, 2), date(2026, 12, 1))
    period(db, cid, 0, date(2026, 12, 12), date(2026, 12, 11))  # текущие: два замера, по ячейке 1 из 2
    out = ins.compare_periods(db, cid, "alice", "search", days=30, today=TODAY)
    assert out["status"] == "comparable" and out["current"]["runs"] == 2 and out["current"]["received"] == 30
    assert out["current"]["mention_level"] == 50.0 and out["delta"]["mention"] == -50.0


def test_compare_arguments_are_checked(db):
    cid, panel = approved_panel(db)
    for bad in ({"system": "Алиса"}, {"kind": "x"}, {"days": 0}, {"days": None}, {"mode": "z"}):
        args = {"system": "alice", "kind": "search", **bad}
        with pytest.raises(ins.InsightError):
            ins.compare_periods(db, cid, args.pop("system"), args.pop("kind"), **args)


# --- возможные повторы вопросов -----------------------------------------------------------------------------------

def drafts(*texts, kind="general"):
    return [ap.QuestionDraft("g%02d" % (i + 1), kind, t) for i, t in enumerate(texts)]


def test_near_duplicates_use_the_russian_normalization_of_the_strategy():
    qs = drafts("Как выбрать диван для гостиной в Москве?", "Какой диван выбрать для гостиной?",
                "Какие матрасы подходят при боли в спине?")
    out = ap.near_duplicates(qs)
    assert out == [{"code": "near_duplicate", "keys": ["g01", "g02"], "similarity": 1.0}]
    assert ap.near_duplicates(qs, threshold=1.01) == []
    assert ap.near_duplicates(drafts("Что известно о компании «Ромашка»?", "Какие отзывы о компании «Ромашка»?",
                                     kind="branded")) == []  # вопросы о компании сравниваются только по шаблону
    assert ap.near_duplicates(drafts("???? ....", "!!!! ....")) == []  # без значимых слов сравнивать нечего


def test_template_panel_has_no_near_duplicates_and_admin_view_shows_the_warning(db):
    cid, panel = approved_panel(db)
    assert svc.admin_view(db, cid)["approved"]["warnings"] == []
    svc.start_draft(db, cid, None)
    keys = general_keys(db, svc.draft(db, cid))
    svc.edit_question(db, cid, keys[1], text="Как выбрать диван для гостиной в Москве?")
    svc.edit_question(db, cid, keys[2], text="Какой диван выбрать для гостиной?")
    view = svc.admin_view(db, cid)["draft"]
    assert {"code": "near_duplicate", "keys": [keys[1], keys[2]], "similarity": 1.0} in view["warnings"]
    assert view["problems"] == []  # возможный повтор утверждению не мешает
    assert "warnings" not in svc.client_view(db, cid)["panel"]  # клиенту замечание админа не показывается


# --- маршруты админки ---------------------------------------------------------------------------------------------

def test_routes_are_for_the_clients_section_only_and_read_data(web, db, gw, monkeypatch):
    cid = setup(web, db)
    url = "/api/admin/clients/%s/ai-insights" % cid
    assert web.get(url + "/gaps").status_code == 403  # клиент
    boss = sign_boss(gw, monkeypatch)
    boss.post(admin_url(cid) + "/draft", headers=H)
    boss.put(admin_url(cid) + "/draft/aliases", json={"brands": ["Ромашка"], "domains": ["shop.ru"],
                                                      "competitors": [{"label": "Лотос", "names": ["Лотос"],
                                                                       "domains": ["lotos.ru"]}]}, headers=H)
    assert boss.post(admin_url(cid) + "/draft/approve", headers=H).status_code == 200
    panel = svc.approved(db, cid)
    keys = general_keys(db, panel)
    run = st.create_run(db, cid, system="alice", kind="search", route="direct", planned_for=st.moscow_day(),
                        mode="live")
    st.record_answer(db, run, keys[0], text="Лучше всего Лотос.", citations=["https://lotos.ru/a?utm_source=z"])
    st.finish_run(db, run, "done")
    db.commit()
    r = boss.get(url + "/gaps")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert [i["question_key"] for i in r.json()["items"]] == [keys[0]]
    assert boss.get(url + "/sources").json()["domains"][0]["examples"] == [{"url": "https://lotos.ru/a", "answers": 1}]
    assert boss.get(url + "/order").json()["systems"] == []
    cmp_ = boss.get(url + "/compare", params={"system": "alice"}).json()
    assert cmp_["status"] == "no_previous" and cmp_["delta"] is None
    assert boss.get(url + "/gaps", params={"mode": "fake"}).json()["items"] == []
    assert boss.get(url + "/gaps", params={"mode": "x"}).status_code == 422
    assert boss.get(url + "/gaps", params={"days": 0}).status_code == 422
    assert boss.get(url + "/compare").status_code == 422  # система обязательна
    assert boss.get(url + "/compare", params={"system": "Алиса"}).status_code == 422
    assert boss.get("/api/admin/clients/not-an-id/ai-insights/gaps").status_code == 404
    ghost = "/api/admin/clients/00000000-0000-0000-0000-000000000000/ai-insights/gaps"
    assert boss.get(ghost).status_code == 404


def test_routes_are_guarded_by_the_admin_section(web, db):
    from echo_api.admin_routes import api_routes, guarded
    from echo_api.main import app

    assert not [p for p in guarded(app) if "/ai-insights/" in p]  # каждый маршрут проверяет админа и раздел
    found = sorted(path for path, _, _ in api_routes(app) if "/ai-insights/" in path)
    prefix = "/api/admin/clients/{client_id}/ai-insights/"
    assert found == [prefix + n for n in ("compare", "gaps", "order", "services", "sources")]


def test_a_failed_run_does_not_hide_the_previous_measurement(db):
    cid, panel = approved_panel(db)
    make_run(db, cid, full(GAP), planned=date(2026, 12, 1), finished=date(2026, 12, 10))
    make_run(db, cid, [], planned=date(2026, 12, 16), finished=TODAY, status="failed")  # имя модели не нашлось
    out = ins.gaps(db, cid, today=TODAY)
    assert len(out["items"]) == 1 and out["runs"][0]["measured_on"] == "2026-12-10"


def test_a_hostile_link_with_a_bad_port_does_not_break_the_sources(db):
    """Приемка «сломай» С1: `:99999` и `:abc` в ссылке ответа не должны ронять сводку всего клиента."""
    cid, panel = approved_panel(db)
    make_run(db, cid, full(GAP, 3), finished=TODAY,
             cites={0: ["http://lotos.ru:99999/x", "http://a.com:abc/", "https://lotos.ru/ok"], 1: ["http://x.ru:-1/"]})
    out = ins.sources(db, cid, today=TODAY)
    assert out["ignored_urls"] == 3 and out["domains"][0]["domain"] == "lotos.ru"
    assert out["domains"][0]["examples"] == [{"url": "https://lotos.ru/ok", "answers": 1}]
    assert ins.clean_source_url("https://lotos.ru:8443/a") == "https://lotos.ru:8443/a"


def test_a_run_stopped_by_the_limit_before_any_answer_does_not_hide_the_previous_one(db):
    """Приемка «сломай» С2: замер `limit` без ответов (лимит кончился на проверке) прежний полный замер не заслоняет."""
    cid, panel = approved_panel(db)
    make_run(db, cid, full(GAP), planned=date(2026, 12, 1), finished=date(2026, 12, 10))
    make_run(db, cid, [], planned=date(2026, 12, 16), finished=TODAY, status="limit")
    for fn in (ins.gaps, ins.sources, ins.order_observation):
        out = fn(db, cid, today=TODAY)
        assert [r["measured_on"] for r in out["runs"]] == ["2026-12-10"], fn.__name__
    assert len(ins.gaps(db, cid, today=TODAY)["items"]) == 1
    # частичный замер с полными ответами, оборванный лимитом посреди, остается
    make_run(db, cid, full(NONE, 3), planned=date(2026, 12, 17), finished=TODAY, status="limit")
    assert ins.gaps(db, cid, today=TODAY)["runs"][0]["measured_on"] == "2026-12-18"


def test_the_class_of_a_source_does_not_depend_on_the_order_of_answers(db):
    cid, panel = approved_panel(db)
    run = make_run(db, cid, full(GAP, 2), finished=TODAY, cites={0: ["https://lotos.ru/a"], 1: ["https://lotos.ru/b"]})
    first = db.scalars(select(AiProbeAnswer).where(AiProbeAnswer.run_id == run.id)
                       .order_by(AiProbeAnswer.question_key)).first()
    db.execute(update(AiProbeAnswer).where(AiProbeAnswer.run_id == run.id, AiProbeAnswer.question_key ==
                                           first.question_key).values(links=[]))  # у первого класс «не известен»
    db.commit()
    out = ins.sources(db, cid, today=TODAY)
    assert out["domains"][0]["class"] == "competitor" and out["by_class"]["competitor"] == {"domains": 1, "answers": 2}
    assert out["by_class"]["unknown"] == {"domains": 0, "answers": 0}


def second_client(db):
    from test_ai_panel import BRIEF, make_client

    cid = make_client(db, "other", "https://other.ru", BRIEF)
    svc.start_draft(db, cid, None)
    svc.approve(db, cid, None)
    db.commit()
    return cid


def test_other_clients_runs_never_enter_the_outputs(db):
    """Приемка «сломай» С3: граница клиента в каждой выборке (в сравнении периодов это единственная граница)."""
    mine, _ = approved_panel(db)
    theirs = second_client(db)
    other_keys = general_keys(db, svc.approved(db, theirs))
    for planned, day in ((date(2026, 11, 1), date(2026, 11, 10)), (date(2026, 12, 1), date(2026, 12, 10))):
        run = st.create_run(db, theirs, system="alice", kind="search", route="direct", planned_for=planned,
                            mode="live", model="m-1")
        for i, key in enumerate(other_keys):
            st.record_answer(db, run, key, text=GAP, citations=["https://lotos.ru/a"])
        st.finish_run(db, run, "done")
        db.execute(update(AiProbeRun).where(AiProbeRun.id == run.id).values(finished_at=moment(day)))
    db.commit()
    assert ins.compare_periods(db, mine, "alice", "search", days=30, today=TODAY)["status"] == "no_data"
    assert ins.gaps(db, mine, today=TODAY)["items"] == [] and ins.gaps(db, mine, today=TODAY)["runs"] == []
    assert ins.sources(db, mine, today=TODAY)["domains"] == []
    assert ins.order_observation(db, mine, today=TODAY)["systems"] == []
    assert len(ins.gaps(db, theirs, today=TODAY)["items"]) == 15  # у второго клиента данные на месте
    # свои замеры не смешиваются с чужими и в сравнении
    period(db, mine, 3, date(2026, 11, 10), date(2026, 11, 1))
    period(db, mine, 6, date(2026, 12, 10), date(2026, 12, 1))
    out = ins.compare_periods(db, mine, "alice", "search", days=30, today=TODAY)
    assert out["status"] == "comparable" and out["current"]["runs"] == 1 and out["previous"]["runs"] == 1


def test_an_admin_without_the_clients_section_gets_403_on_every_insight_route(web, db, gw, monkeypatch):
    from test_admin_ai_keys import staff_user

    cid, _ = approved_panel(db)
    audit_only = staff_user(gw, db, "5005", "kira", sections=("audit",))
    allowed = staff_user(gw, db, "6006", "lena", sections=("clients",))
    base = "/api/admin/clients/%s/ai-insights/" % cid
    for tail in ("gaps", "sources", "order", "compare?system=alice"):
        r = audit_only.get(base + tail)
        assert (r.status_code, r.json()) == (403, {"error": "section_closed"}), tail
        assert allowed.get(base + tail).status_code == 200, tail


def test_window_edges_are_exact(db):
    """Границы окна `days`: конец включительно, начало нет."""
    cid, panel = approved_panel(db)
    make_run(db, cid, full(GAP), planned=date(2026, 11, 18), finished=date(2026, 11, 18))  # ровно 30 суток назад: вне
    make_run(db, cid, full(GAP), system="gpt", planned=date(2026, 11, 19), finished=date(2026, 11, 19))  # первый день
    make_run(db, cid, full(GAP), system="yandex", planned=date(2026, 12, 18), finished=TODAY)  # сегодня: внутри
    month = ins.gaps(db, cid, days=30, today=TODAY)
    assert sorted({i["system"] for i in month["items"]}) == ["gpt", "yandex"]


def test_near_duplicate_threshold_is_inclusive():
    qs = drafts("Как выбрать диван для гостиной?", "Какой диван выбрать для гостиной?")
    assert ap.near_duplicates(qs, threshold=1.0) != []  # сходство ровно 1,0 проходит порог «не ниже»
