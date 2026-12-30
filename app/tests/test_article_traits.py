"""Какие статьи лучше работают у клиента (Issue #2070): признаки заголовка и темы, точный тест, строка для автора."""
import random
import re
from itertools import combinations, product

import pytest

from echo_api import article_traits as at
from echo_api import page_trials
from echo_api import strategy as st

NONE = {"more": [], "less": []}


@pytest.mark.parametrize("title, said", [
    ("Сколько стоит ремонт котла", ["price", "question"]),
    ("Цены на пластиковые окна в 2026 году", ["price"]),
    ("Ремонт котла: стоимость и сроки", ["price"]),
    ("Замена стекла за 5 000 рублей", ["price", "number"]),
    ("Стоит ли менять котел летом", ["question"]),
    ("Нужен ли проект для перепланировки", ["question"]),
    ("Какой котел выбрать для дома", ["question"]),
    ("Окна дуют. Что делать?", ["question"]),
    ("7 ошибок при выборе подрядчика", ["number"]),
    ("Топ-10 подрядчиков", ["number"]),
    ("Окна за 3-5 дней", ["number"]),
    ("Кредит до 2,5 млн", ["number"]),
    ("Лестница за 2000 руб.", ["price", "number"]),  # четыре цифры с рублями это не год
    ("Рубленые бани на Рублево-Успенском шоссе", []),
    ("Внедрение 1С, B2B-продажи и 44-ФЗ", []),  # цифра внутри названия ничего не считает
    ("ЕГЭ-2027 по математике", []),
    ("Во сколько обойдется замена проводки", ["price", "question"]),
    ("Сколько стояков в доме", ["question"]),
    ("Сколько стоять бетону в опалубке", ["question"]),
    ("Сколько в среднем стоит ремонт", ["price", "question"]),
    ("Поддержка 24/7", []),
    ("При каких условиях банк одобрит", ["question"]),
    ("В чем разница между ламинатом и паркетом", ["question"]),
    ("С чего начать ремонт", ["question"]),
    ("А нужна ли гидроизоляция", ["question"]),
    ("Как-то раз в старом доме", []),
    ("Оценка бизнеса перед продажей", []),
    ("Ценности бренда и рубашки с логотипом", []),
    ("Комплекс работ, какие бывают котлы", []),
    ("ЧТО ТАКОЕ Учёт", ["question"]),
])
def test_title_traits(title, said):
    got = at.of(title)
    assert [key for key in at.TITLE if got[key]] == said


def test_topic_traits_and_what_is_not_known():
    got = at.of("Окна", "сравнение", "Свой расчет: «цена 5 000 руб»; во сколько обойдется", "Клиники")
    assert {key for key, has in got.items() if has} == {"compare", "calc", "industry"}
    assert [key for key, has in got.items() if has is None] == []
    got = at.of("Окна", None, "Таблица сроков")  # статья без темы, тема из набора до источников ценности
    assert {key for key, has in got.items() if has is None} == {
        "learn", "compare", "buy", "company", "calc", "case", "general"}
    assert got["industry"] is False
    assert set(got) == set(at.TRAITS) and set(at.INTENTS) < set(st.INTENTS)
    assert at.of("", "навигация")["learn"] is False


def test_exact_is_the_fisher_test_for_any_group_sizes():
    chance, better, least = at.exact([(24, 12, 10, 1)])
    assert chance == pytest.approx(0.0027594561852200836) and better is False
    assert least == pytest.approx(66 / 1961256)  # ни одной удачной с признаком или все десять: C(12, 10) из C(24, 10)
    for a, b in ((9, 2), (5, 5), (0, 10), (3, 7)):
        assert at.exact([(20, a + b, 10, a)])[0] == pytest.approx(page_trials.fisher(a, b, 10))


def test_months_are_added_up_and_not_mixed():
    """Расклад по двум месяцам сверяем с полным перебором: в каждом месяце признак достается любым статьям этого же
    месяца."""
    # удачи статей, сколько с признаком, сколько из них удачных
    months = [([1, 1, 0, 0, 0], 2, 2), ([1, 1, 1, 1, 0, 0], 3, 3)]
    sums = [sum(sum(good[i] for i in picked) for (good, _m, _b), picked in zip(months, choice, strict=True))
            for choice in product(*(combinations(range(len(good)), marked) for good, marked, _both in months))]
    share = {k: sums.count(k) / len(sums) for k in set(sums)}
    expected = sum(p for p in share.values() if p <= share[5] + 1e-12)
    assert at.exact([(len(good), sum(good), marked, both) for good, marked, both in months]) == (
        pytest.approx(expected), True, pytest.approx(min(share.values())))
    # сильный месяц, где все статьи с ценой, не делает цену лучше: внутри месяцев сравнивать не с чем
    rows = [((2026, 1), 50, at.of("Цены"))] * 30 + [((2026, 2), 0, at.of("Окна"))] * 30
    assert at.compare(rows) is None


def article(month: int, visits: int, title: str = "Окна", **topic) -> tuple:
    return (2026, month), visits, at.of(title, **topic)


def test_more_and_less_need_enough_articles_on_both_sides():
    good, bad = [article(1, 4, "Цены на окна")] * 10, [article(1, 0)] * 10
    assert at.compare(good + bad) == {"more": ["price"], "less": []}
    assert at.compare(good[1:] + bad) == at.compare(good + bad[1:]) is None  # девяти мало, хотя разница полная
    worse = [article(1, 0, "Какие окна выбрать")] * 10 + [article(1, 4)] * 10
    assert at.compare(worse) == {"more": [], "less": ["question"]}


def test_nothing_is_compared_when_no_answer_could_tell():
    """Людей из поиска видели две статьи: даже обе с ценой ничего не доказали бы. «Разницы нет» тут было бы
    неправдой."""
    few = [article(1, 4, "Цены на окна")] * 2 + [article(1, 0, "Цены на окна")] * 20 + [article(1, 0)] * 20
    assert at.compare(few) is None
    assert at.compare([article(1, 4, t) for t in ("Цены на окна", "Окна")] * 20) is None  # удачны все
    even = [article(1, n, t) for t in ("Цены на окна", "Окна") for n in (0, 4)] * 10
    assert at.compare(even) == NONE  # сравнили, разницы нет
    assert at.compare([]) is None


def test_group_of_nine_is_not_a_group_in_any_month():
    """Девять статей без признака, а не с ним: тоже мало. Месяц, где темы ни у одной статьи не нашли, не мешает."""
    rows = [article(1, 4, "Цены на окна")] * 10 + [article(1, 0)] * 9
    assert at.compare(rows) is None
    slow, quick = [article(1, 0, "Цены на окна")] * 20, [article(1, 4)] * 10
    assert at.compare(slow + quick) == {"more": [], "less": ["price"]} and at.compare(slow + quick[1:]) is None
    told = [article(1, 4, intent="сравнение")] * 10 + [article(1, 0, intent="обучение")] * 10
    assert at.compare(told + [article(2, 0)] * 5) == {"more": ["compare"], "less": ["learn"]}


def test_strong_site_is_compared_with_its_own_middle():
    """Люди есть у каждой статьи: доля «есть люди» у всех одна, а статьи с ценами приводят больше."""
    rows = [article(1, 40 + i, "Цены на окна") for i in range(12)] + [article(1, 3 + i % 4) for i in range(24)]
    assert at.compare(rows)["more"] == ["price"]


def test_article_without_a_topic_is_left_out_of_topic_traits_only():
    rows = [article(1, 5, intent="сравнение")] * 12 + [article(1, 0, intent="обучение")] * 12 + [article(1, 0)] * 40
    assert at.compare(rows) == {"more": ["compare"], "less": ["learn"]}


def year(r: random.Random, times: float, found: float = .25) -> list:
    """Выводы за год, раз в месяц: статья в день, 10 и больше человек из поиска пришли на долю found, на статьи с
    ценами в times раз чаще. Судим, как article_review.works: все статьи, вышедшие до начала окна."""
    rows = []
    for day in range(480):
        price = r.random() < .3
        title = ("Цены на окна" if price else "Окна") + (" 5 шагов" if r.random() < .2 else "") + (
            "?" if r.random() < .4 else "")
        source = r.choice(("Данные компании", "Свой расчет", "Разбор случая", "Общая тема"))
        traits = at.of(title, r.choice(tuple(at.INTENTS)), source + ": что-то", "Клиники" if r.random() < .15 else "")
        rows.append((day // 30, r.randint(10, 90) if r.random() < found * (times if price else 1) else 0, traits))
    return [at.compare(rows[:day - 90]) or NONE for day in range(120, 480, 30)]


def test_equal_articles_rarely_give_a_conclusion_and_twice_better_are_seen():
    """«Готово, когда» задачи: у одинаковых статей ложный вывод за весь год не чаще чем у одного клиента из десяти, а
    статьи, которые находят вдвое чаще, за год видны почти всегда."""
    r = random.Random(2070)
    wrong = sum(any(got != NONE for got in year(r, 1)) for _ in range(100))
    assert wrong <= 10
    seen = [year(r, 2) for _ in range(40)]
    assert sum(any("price" in got["more"] for got in looks) for looks in seen) >= 34
    assert not any("price" in got["less"] for looks in seen for got in looks)


def test_line_for_the_author_has_words_only():
    works = {"more": ["price", "case"], "less": ["learn", "general"]}
    line = at.mark(works)
    assert line == ("# article_traits=чаще: цена в заголовке, источник Разбор случая; реже: намерение обучение, "
                    "источник Общая тема\n")
    assert at.read("# new_articles=index_share_hold\n" + line + "https://k.example/\tГлавная\tГлавная\n") == works
    assert at.mark(NONE) == "" and at.read("https://k.example/\t# article_traits=чаще: цена в заголовке\t\n") == NONE
    whole = {"more": list(at.TRAITS), "less": list(at.TRAITS)}
    assert not re.search(r"\d", at.mark(whole)) and at.read(at.mark(whole)) == whole
    newer = line.replace("цена в заголовке", "новый признак")  # сервер новее правил автора
    assert at.read(newer) == works | {"more": ["case"]}
    assert at.told(works | {"status": "ok"}) == {
        "status": "ok", "more": ["статьи с ценами", "разборы случаев из вашей работы"],
        "less": ["статьи, которые учат", "статьи на общие темы"]}
