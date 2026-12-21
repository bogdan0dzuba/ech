"""Проверки измерителя П5б. Эталон и правила извлечения остаются независимыми."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("eval_company_profile", ROOT / "scripts/eval_company_profile.py")
measure = importlib.util.module_from_spec(spec)
spec.loader.exec_module(measure)


def fact(field, value, status="found", **kw):
    return {"field": field, "value": value, "status": status, "quotes": [value],
            "page_path": "/", "page_title": "Главная", "sensitive": False, **kw}


def test_key_numbers_and_field_status():
    assert measure.same("Монтаж кондиционеров 7 500 руб.", "Монтаж кондиционера 7500 руб")
    assert not measure.same("Монтаж 7500", "Монтаж 6900")
    assert not measure._matches({"field": "services", "value": "Монтаж", "status": "found"},
                                fact("services", "Монтаж", "suggested"))
    assert not measure._matches({"field": "services", "value": "Монтаж", "status": "found"},
                                fact("regions", "Монтаж"))


def test_matching_is_one_to_one_and_company_candidates():
    gold = [{"field": "company", "status": "found",
             "candidates": [{"value": "Ремонт обуви"}, {"value": "Чиним обувь"}]},
            {"field": "services", "status": "found", "value": "Ремонт обуви"}]
    found = [fact("company", "Чиним обувь"), fact("company", "Ремонт обуви")]
    assert len(measure._match_pairs(gold, found)) == 1


def test_forbidden_overrides_match_and_extra():
    f = fact("services", "Ремонт обуви")
    expected = {"forbidden": [{"text": "обуви"}], "not_facts": [{"field": "services", "text": "Ремонт"}]}
    assert len(measure._forbidden(f, expected)) == 2
    assert measure._extra(f, [{"fields": ["services"], "pages": "/"}])
    assert not measure._extra(f, [{"fields": ["price_note"], "pages": "/"}])


def test_sensitive_invariants_and_unsupported_quotes():
    capture = {"path": "/", "title": "Главная", "meta": {}, "blocks": [{"text": "Гарантия 2 года"}]}
    good = fact("facts", "Гарантия 2 года", sensitive=True)
    assert not measure.invariant_errors([good], [capture], {})
    bad = fact("facts", "Гарантия 5 лет", sensitive=True, quotes=["Гарантия 2 года"])
    assert any("не покрыто" in e for e in measure.invariant_errors([bad], [capture], {}))
    bad["quotes"] = ["Гарантия 5 лет"]
    assert any("цитата" in e for e in measure.invariant_errors([bad], [capture], {}))
    assert measure.invariant_errors([fact("facts", "Гарантия", "suggested", sensitive=True)], [], {})


def test_conflict_requires_status_and_item():
    g = {"field": "price_note", "status": "needs_input", "value": None, "item": "Монтаж кондиционера"}
    assert measure._matches(g, fact("price_note", "Монтаж кондиционера 7500", "needs_input"))
    assert not measure._matches(g, fact("price_note", "Монтаж кондиционера 7500"))
    assert not measure._matches(g, fact("price_note", "Чистка 7500", "needs_input"))


def test_summary_ignores_empty_cases_and_keeps_weighted_metrics():
    result = measure.summarize([
        {"recall": 1, "precision": .5, "matched": 1, "expected": 1, "correct": 1, "scored": 2},
        {"recall": .5, "precision": 1, "matched": 2, "expected": 4, "correct": 2, "scored": 2},
        {"recall": None, "precision": None, "matched": 0, "expected": 0, "correct": 0, "scored": 0},
    ])
    assert result["mean_recall"] == .75
    assert result["micro_recall"] == .6
    assert result["micro_precision"] == .75


@pytest.mark.parametrize("name,variant", [("minimal", None), ("unavailable", "robots_closed"),
                                           ("conflicting_prices", None), ("script_site", None)])
def test_local_end_to_end(name, variant, monkeypatch):
    import socket

    def no_network(*args, **kwargs):
        raise AssertionError("Сеть запрещена")

    monkeypatch.setattr(socket, "socket", no_network)
    result = measure.run_case(name, variant)
    assert result["site"] == name and result["variant"] == variant
    assert not result["analysis_errors"]
    assert "dropped" in result


def test_complete_reference_corpus_passes_thresholds(monkeypatch, capsys):
    """Пороги раздела 10.3 для всех типов и вариантов, в том числе при изменении правил."""
    import socket

    def no_network(*args, **kwargs):
        raise AssertionError("Корпус должен работать без сети")

    monkeypatch.setattr(socket, "socket", no_network)
    result = measure.main(["--strict"])
    report = capsys.readouterr().out
    assert result == 0, report


def test_thresholds_reject_incomplete_or_inaccurate_results(monkeypatch):
    sample = {"site": "demo", "variant": None, "expected": 100, "matched": 80, "scored": 100,
              "correct": 95, "precision": .95, "recall": .80, "invariant_errors": [], "analysis_errors": []}
    monkeypatch.setattr(measure.corpus, "TYPES", ("demo",))
    monkeypatch.setattr(measure.corpus, "variants", lambda name: [None])
    monkeypatch.setattr(measure, "run_case", lambda name, variant: sample)
    assert measure.main(["--strict", "--json"]) == 0
    for patch in ({"correct": 94, "precision": .94}, {"matched": 79, "recall": .79},
                  {"invariant_errors": ["Цена без цитаты"]}, {"analysis_errors": ["Нет страницы"]}):
        monkeypatch.setattr(measure, "run_case", lambda name, variant, patch=patch: {**sample, **patch})
        assert measure.main(["--strict", "--json"]) == 1


@pytest.mark.parametrize("actual,quoted", [
    ("Гарантия действует", "Гарантия не действует"),
    ("Гарантия действует", "Гарантия действует при условии оплаты"),
    ("Гарантия действует", "Гарантия действует в течение 12 месяцев"),
    ("Монтаж бесплатно", "Монтаж бесплатно по воскресеньям"),
    ("Монтаж с гарантией", "Монтаж без гарантии"),
    ("Выезжаем на дом", "Не выезжаем на дом"),
    ("Доставка до 5 дней", "Доставка от 5 дней"),
    ("Мы не продаем, а покупаем", "Мы продаем, а не покупаем"),
    ("Shipping available", "Shipping not available"),
])
def test_qualifiers_and_negation_must_match(actual, quoted):
    assert not measure.same(actual, quoted)
    assert not measure.quote_covers(actual, [quoted])
    capture = {"path": "/", "blocks": [{"text": quoted}]}
    item = fact("facts", actual, quotes=[quoted], sensitive=True)
    assert not measure._matches(fact("facts", quoted), item)
    assert any("не покрыто" in e for e in measure.invariant_errors([item], [capture], {}))


def test_extra_requires_allowed_value_and_status():
    rules = [{"fields": ["services"], "pages": "/", "values": ["Изготовление металлоконструкций"]}]
    assert measure._extra(fact("services", "Изготовление металлоконструкций"), rules)
    assert not measure._extra(fact("services", "Незаявленная услуга"), rules)
    assert not measure._extra(fact("services", "Изготовление металлоконструкций", "needs_input"), rules)
    assert not measure.same("/", "/about/")
