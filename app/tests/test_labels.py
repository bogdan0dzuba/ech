"""Метки вместо личных данных (labels.py): что прячется, что возвращается, что не отправляется."""
import time

import pytest

from echo_api import labels
from echo_api.labels import Labels, Leak


@pytest.mark.parametrize("text,hidden", [
    ("Марина ждет вас", "ИМЯ1 ждет вас"), ("Позвоните Марине и Саше", "Позвоните ИМЯ1 и ИМЯ2"),
    ("Вера ведет замеры", "ИМЯ1 ведет замеры"), ("Роман сказал короче", "ИМЯ1 сказал короче"),
    ("Наш директор Зульфия", "Наш директор ИМЯ1"), ("Пишет Хабибуллин", "Пишет ИМЯ1"),
    ("Подпишите: МАРИНА", "Подпишите: ИМЯ1"), ("Анна-Мария Петрова-Водкина пишет", "ЛИЧНОЕ1 пишет"),
    ("Советует А. С. Петров.", "Советует ЛИЧНОЕ1."), ("Иван Сергеевич Петров решил", "ЛИЧНОЕ1 решил"),
    ("Телефон +7 (900) 123-45-67", "Телефон ЛИЧНОЕ1"), ("Почта ivan.p@mail.ru.", "Почта ЛИЧНОЕ1."),
    ("Меня зовут Аня", "Меня зовут ИМЯ1"), ("Мастер Хабибуллин Ильдар", "Мастер ЛИЧНОЕ1"),
    ("Адрес: ул. Ленина, д. 5, кв. 7", "Адрес: ЛИЧНОЕ1, ЛИЧНОЕ2"), ("Пишите @ivan_1985", "Пишите ЛИЧНОЕ1"),
    ("**Марина** советует", "**ИМЯ1** советует"), ("- Марина\n- Иван", "- ИМЯ1\n- ИМЯ2"),
    ("Стоит ИМЯ1 и Марина", "Стоит ЛИЧНОЕ1 и ИМЯ1")])
def test_hidden_and_restored(text, hidden):
    names = Labels()
    assert names.hide(text) == hidden and names.restore(hidden) == text


@pytest.mark.parametrize("text", [
    "Сделайте короче и проще", "Пол кладут после стен. Полы теплые.", "Напишите про кухни в Москве",
    "ИИ и SEO помогают", "Высота 60 см, цена 5 000 руб.", "Первый абзац уберите", "Кухня под окном: что проверить",
    "[Читать статью]({{article_url}})", "Дизайн, ремонт, мебель"])
def test_ordinary_words_stay(text):
    names = Labels()
    assert names.hide(text, ask=True) == text and names.values == {}


@pytest.mark.parametrize("text,hidden", [
    ("спросите марину и ивана", "спросите ИМЯ1 и ИМЯ2"), ("вера ждет", "ИМЯ1 ждет"),
    ("петров просит короче", "ИМЯ1 просит короче"),
    ("Подпишите John Smith", "Подпишите ИМЯ1")])
def test_in_the_ask_names_are_looked_for_harder(text, hidden):
    assert Labels().hide(text, ask=True) == hidden


def test_one_value_one_label_in_all_texts():
    names = Labels()
    assert [names.hide(t) for t in ("Марина и Иван", "Иван пишет", "Марина, +79001234567")] == [
        "ИМЯ1 и ИМЯ2", "ИМЯ2 пишет", "ИМЯ1, ЛИЧНОЕ1"]
    assert names.values == {"ИМЯ1": "Марина", "ИМЯ2": "Иван", "ЛИЧНОЕ1": "+79001234567"}
    assert "Марина" not in repr(names)


@pytest.mark.parametrize("text", ["Mаpина ждет", "ivan собака mail точка ru",
                                  "восемь девятьсот двадцать один двадцать два тридцать три сорок четыре"])
def test_what_cannot_be_hidden_is_not_sent(text):
    with pytest.raises(Leak):
        Labels().hide(text)
    assert Labels().hide_lines("Кухни\n" + text + "\nШкафы") == "Кухни\nШкафы"


@pytest.mark.parametrize("answer", ["Ждет ИМЯ2", "Ждет Имя1", "Ждет ИМЯ 1", "Ждет ИМЯ-1", "Ждет имя1", "ИМЯ10"])
def test_broken_label_is_not_restored(answer):
    names = Labels()
    names.hide("Марина")
    assert names.restore(answer) is None


def test_value_that_looks_like_a_label_is_not_opened_twice():
    names = Labels()
    hidden = names.hide("ИМЯ1, Марина, ЛИЧНОЕ1")
    assert "Марина" not in hidden and names.restore(hidden) == "ИМЯ1, Марина, ЛИЧНОЕ1"


def test_field_of_titles_keeps_names_of_shops():
    names = Labels()
    assert names.hide("Салон Анна, город Владимир, +79001234567", names=False) == "Салон Анна, город Владимир, ЛИЧНОЕ1"


def test_new_private_labels_are_seen():
    assert Labels.private("ИМЯ1 ЛИЧНОЕ1 ЛИЧНОЕ12") == {"ЛИЧНОЕ1", "ЛИЧНОЕ12"}


@pytest.mark.parametrize("text", ["а" * 40_000, "Иван " * 8000, "a." * 20_000, "1 " * 20_000, "- Марина\n" * 4000])
def test_long_text_is_fast(text):
    labels._person("марина")  # словарь грузится один раз
    start = time.monotonic()
    Labels().hide_lines(text)
    assert time.monotonic() - start < 5
