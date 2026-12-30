"""Отметка темы из месячного разбора и сверка с чужим заголовком (Issue #1772, docs/TOPIC-RESEARCH.md)."""
import pytest

from echo_api import topic_research as tr

TITLE = "Сколько стоит ремонт котла в 2026 году и почему мастера называют разные цены"


@pytest.mark.parametrize("reason,want", [
    ("Разбор 2027-01 (12 материалов, угол 3): вопрос частый, цен нет", ("2027-01", 12, 3)),
    ("Разбор 2027-01 (1 материал, угол 1): нет примера", ("2027-01", 1, 1)),
    ("Разбор 2027-01 (3 материала, угол 1): нет примера", ("2027-01", 3, 1)),
    ("Разбор 2027-01 (22 материала, угол 15, каналов 2, до 7 раз больше обычного): спрос есть", ("2027-01", 22, 15)),
    ("Разбор 2027-13 (12 материалов, угол 3): нет", None), ("Разбор 2027-01: нет", None),
    ("Разбор 2027-01 (12 материалов, угол 3, каналов 2): нет", None),
    ("см. Разбор 2027-01 (12 материалов, угол 3): нет", None), ("", None), (None, None)])
def test_mark(reason, want):
    assert tr.mark(reason) == want


def test_reach_of_the_measured_posts():
    start = "Разбор 2027-01 (22 материала, угол 3"
    assert tr.reach(start + ", каналов 2, до 7 раз больше обычного): спрос есть") == (2, 7)
    assert tr.reach(start + ", каналов 2, до 123456789 раз больше обычного): спрос есть") == (2, 123456789)
    assert tr.reach(start + ", каналов 12, до 121 раза больше обычного): спрос есть") == (12, 121)
    assert tr.reach(start + "): вопрос частый") is None and tr.reach("до 7 раз больше обычного") is None
    assert tr.reach(None) is None
    for never in (", каналов 0, до 0 раз больше обычного): ", ", каналов 02, до 7 раз больше обычного): "):
        assert tr.mark(start + never) is None and tr.reach(start + never) is None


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


def test_common_query_is_not_a_foreign_title():
    query = "Как выбрать подрядчика для ремонта квартиры"
    foreign = [query + " и не ошибиться"]
    title = query + ": список вопросов"
    assert tr.copied(title, foreign) is True and tr.copied(title, foreign, query) is False
    # сверх запроса у чужого заголовка одно слово: это не его формулировка, а сам запрос
    query = "ремонт котла Москва цены"
    assert tr.copied(query + ": мастер", [query + " мастер"], query) is False
    common = "Сколько стоит построить дом из газобетона"
    assert tr.copied(common, [common]) is False
    # длинный свой запрос не прячет чужой заголовок рядом с ним
    long = "монтаж водяного теплого пола гараж дача баня стяжка утепление"
    assert tr.copied(long + ": " + TITLE, [TITLE], long) is True and tr.copied(long + ": " + TITLE, [TITLE]) is False
    assert tr.copied(TITLE, [TITLE], "ремонт котла") is True  # сверх запроса взят весь чужой заголовок


def test_summary_takes_the_newest_set_and_does_not_repeat():
    def topic(query, month, count=12):
        return {"query": query, "reason": f"Разбор {month} ({count} материалов, угол 1): нет цен"}
    sets = [[{"query": "а", "reason": "спрос"}, {"query": "б"}],
            [topic("в", "2027-01", 11), topic("г", "2026-12"), topic("д", "2027-01", 11)],
            [topic("е", "2027-01", 9)]]
    old = [[{"query": "ж"}, topic("г", "2026-12", 5)]]
    assert tr.summary(sets, old) == {"materials": 11, "topics": ["в", "д"]}
    assert tr.summary(sets, []) == {"materials": 11, "topics": ["в", "г", "д"]}
    assert tr.summary(sets[:1], []) is None and tr.summary([], old) is None and tr.summary(old, old) is None
