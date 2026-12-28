"""Отметка темы из месячного разбора и сверка с чужим заголовком (Issue #1772, docs/TOPIC-RESEARCH.md)."""
import pytest

from echo_api import topic_research as tr

TITLE = "Сколько стоит ремонт котла в 2026 году и почему мастера называют разные цены"


@pytest.mark.parametrize("reason,want", [
    ("Разбор 2027-01 (12 материалов, угол 3): вопрос частый, цен нет", ("2027-01", 12, 3)),
    ("Разбор 2027-01 (1 материал, угол 1): нет примера", ("2027-01", 1, 1)),
    ("Разбор 2027-01 (3 материала, угол 1): нет примера", ("2027-01", 3, 1)),
    ("Разбор 2027-13 (12 материалов, угол 3): нет", None), ("Разбор 2027-01: нет", None),
    ("см. Разбор 2027-01 (12 материалов, угол 3): нет", None), ("", None), (None, None)])
def test_mark(reason, want):
    assert tr.mark(reason) == want


@pytest.mark.parametrize("text,want", [
    (TITLE, True),
    ("Почему мастера называют разную цену: сколько стоил ремонт котлов в 2026 году", True),  # формы и порядок слов
    ("Сколько стоит ремонт котла", False),  # обычный запрос, чужого в нем нет
    ("Из чего складывается счет за ремонт котла", False),
    (TITLE + ". Дальше разбираем каждую строку сметы, выясняем состав работ, считаем запчасти, выезд, скидки", False),
    ("", False)])
def test_copied(text, want):
    assert tr.copied(text, ["Окна", TITLE]) is want


def test_short_title_is_a_search_phrase():
    assert tr.copied("Как выбрать окна", ["Как выбрать окна"]) is False
    assert tr.copied(TITLE, []) is False


def test_summary_takes_the_newest_set_of_the_month():
    def topic(query, month, count=12):
        return {"query": query, "reason": f"Разбор {month} ({count} материалов, угол 1): нет цен"}
    sets = [[{"query": "а", "reason": "спрос"}, {"query": "б"}],
            [topic("в", "2027-01", 11), topic("г", "2026-12"), topic("д", "2027-01", 11)],
            [topic("е", "2027-01", 9)]]
    assert tr.summary(sets, "2027-01") == {"materials": 11, "topics": ["в", "д"]}
    assert tr.summary(sets, "2026-12") == {"materials": 12, "topics": ["г"]}
    assert tr.summary(sets, "2027-02") is None and tr.summary([], "2027-01") is None
