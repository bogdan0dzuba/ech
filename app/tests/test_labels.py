"""Метки вместо личных данных (labels.py): что прячется, что возвращается, что не отправляется."""
import contextlib
import re
import time
from pathlib import Path
from urllib.parse import quote

import pytest

from echo_api import brief, labels, page_improve, pii
from echo_api import generation_input as gen
from echo_api import page_edit as pe
from echo_api.labels import Labels, Leak


@pytest.mark.parametrize("text,hidden", [
    ("Марина ждет вас", "ИМЯ1 ждет вас"), ("Позвоните Марине и Саше", "Позвоните ИМЯ1 и ИМЯ2"),
    ("Вера ведет замеры", "ИМЯ1 ведет замеры"), ("Роман сказал короче", "ИМЯ1 сказал короче"),
    ("Наш директор Зульфия", "Наш директор ИМЯ1"), ("Пишет Хабибуллин", "Пишет ИМЯ1"),
    ("Подпишите: МАРИНА", "Подпишите: ИМЯ1"), ("Анна-Мария Петрова-Водкина пишет", "ЛИЧНОЕ1 пишет"),
    ("Советует А. С. Петров.", "Советует ЛИЧНОЕ1."), ("Иван Сергеевич Петров решил", "ЛИЧНОЕ1 решил"),
    ("Телефон +7 (900) 123-45-67", "Телефон ЛИЧНОЕ1"), ("Почта ivan.p@mail.ru.", "Почта ЛИЧНОЕ1."),
    ("Меня зовут Аня", "Меня зовут ИМЯ1"), ("Мастер Хабибуллин Ильдар", "Мастер ЛИЧНОЕ1"),
    ("Адрес: ул. Ленина, д. 5, кв. 7", "Адрес: ЛИЧНОЕ1"), ("Пишите @ivan_1985", "Пишите ЛИЧНОЕ1"),
    ("**Марина** советует", "**ИМЯ1** советует"), ("- Марина\n- Иван", "- ИМЯ1\n- ИМЯ2"),
    ("Стоит ИМЯ1 и Марина", "Стоит ЛИЧНОЕ1 и ИМЯ1"),
    ("Автор: Заяц Ольга", "Автор: ЛИЧНОЕ1"), ("мастер Мельник Коля", "мастер ЛИЧНОЕ1"),
    ("мастер Мельник", "мастер ИМЯ1"),
    ("директор Ян Мельник", "директор ЛИЧНОЕ1"), ("Подпишите: Ян", "Подпишите: ИМЯ1"), ("ОЛЬГА КОВАЛЬ", "ЛИЧНОЕ1"),
    ("Мельник А. С. ждет", "ЛИЧНОЕ1 ждет"), ("Мастер Ольга советует", "Мастер ИМЯ1 советует"),
    ("Марина Советует кухни", "ИМЯ1 Советует кухни"), ("Плитка Керама Марацци", "Плитка ИМЯ1"),
    ("Серия Марина0 и Анна", "Серия ИМЯ1 и ИМЯ2"), ("2Марина", "ИМЯ1"), ("Марина_Петрова", "ЛИЧНОЕ1"),
    ("Дизайнер John Smith", "Дизайнер ЛИЧНОЕ1"), ("Советует J. Smith.", "Советует ИМЯ1."),
    ("Пишите в Telegram Maria Petrova", "Пишите в Telegram ЛИЧНОЕ1"), ("Google Zarema Kuz", "Google ИМЯ1"),
    ("Mail Maria", "Mail ИМЯ1"), ("JOHN SMITH ждет", "ЛИЧНОЕ1 ждет"), ("maria petrova ждет", "ЛИЧНОЕ1 ждет"),
    ("Petrova Maria ждет", "ЛИЧНОЕ1 ждет"), ("Кухни Leroy Merlin", "Кухни ИМЯ1"),
    ("телеграм marina_shop", "телеграм ЛИЧНОЕ1"), ("инстаграм: john.smith.", "инстаграм: ЛИЧНОЕ1."),
    ("вк id12345", "вк ЛИЧНОЕ1"), ("Пишите @masha", "Пишите ЛИЧНОЕ1"),
    ("Королев просит", "ИМЯ1 просит"), ("Кухни\nМарина ждет", "Кухни\nИМЯ1 ждет"),
    ("Кухни\nMaria Petrova", "Кухни\nЛИЧНОЕ1"),
    ("Наш \nМельник Коля", "Наш \nЛИЧНОЕ1"), ("**Зайцев** ждет", "**ИМЯ1** ждет"), ("- Комаров", "- ИМЯ1"),
    ("И. Королев, инженер", "ЛИЧНОЕ1, инженер"), ("Замеры ведет Света", "Замеры ведет ИМЯ1"),
    ("София ждет, Алмаз тоже", "ИМЯ1 ждет, ИМЯ2 тоже"), ("Звонил Нгуен", "Звонил ИМЯ1"),
    ("Директор Мельник. Мельник просит", "Директор ИМЯ1. ИМЯ1 просит"),
    ("почта ivan @ mail.ru, ждем", "почта ЛИЧНОЕ1, ждем"), ("ivan [at] mail.ru", "ЛИЧНОЕ1"),
    ("ivan(собака)mail.ru", "ЛИЧНОЕ1"), ("ivan собака mail.ru", "ЛИЧНОЕ1")])
def test_hidden_and_restored(text, hidden):
    names = Labels()
    assert names.hide(text) == hidden and names.restore(hidden) == text


@pytest.mark.parametrize("text", [
    "тел.89001234567", "8–900–123–45–67", "8\u2011900\u2011123\u201145\u201167", "8/900/123/45/67", "+7_900_123_45_67",
    "900 123 45 67", "(4822) 45-67-89", "Советская, д. 12", "Советская дом 12", "Советская 12, кв 5",
    "Телефон 12-34-56", "Телефон 1234567", "Звоните: 123 45 67",
    "ул. Советская, 15", "улица Советская 15", "ул Советская д 15", "пр. Победы, 12, офис 5", "Садовая ул., д. 15",
    "Садовая улица, дом 15", "наб. Мира, д. 5", "ул. 8 Марта, 10", "улица Карла Маркса, 7а",
    "ул. Академика Королева, д. 12, корп. 2, кв. 15"])
def test_phones_and_addresses_as_people_write_them(text):
    names = Labels()
    hidden = names.hide("Мы тут: %s, ждем" % text)
    assert not any(ch.isdigit() for ch in labels.LABEL.sub("", hidden)) and "Совет" not in hidden, hidden
    assert Labels.private(hidden) == {"ЛИЧНОЕ1"} and names.restore(hidden) == "Мы тут: %s, ждем" % text


@pytest.mark.parametrize("text", [
    "Звоните, цена 15 000 руб.", "Площадь Кухни 12 м", "на улице 5 градусов", "НОВАЯ ВЕРСИЯ САЙТА", "ВЫБРАТЬ ВЕРНО",
    "Впишите имя - 2 минуты", "Размеры 60 60 90 40 50 см", "на проспекте Мира 5 минут", "про лиды и темы в августе",
    "добавьте больше света",
    "Реклама в Telegram Ads и Google Search Console",
    "профиль компании", "сайт kuhni-marina.ru/anna", "сайт victoria.ru", "спросите о сроках",
    "мастер на все руки", "Не решили ли вы", "дом в Жк у парка",
    "Сделайте короче и проще", "Пол кладут после стен. Полы теплые.", "Напишите про кухни в Москве",
    "ИИ и SEO помогают", "Высота 60 см, цена 5 000 руб.", "Первый абзац уберите", "Кухня под окном: что проверить",
    "[Читать статью]({{article_url}})", "Дизайн, ремонт, мебель"])
def test_ordinary_words_stay(text):
    names = Labels()
    assert names.hide(text, ask=True) == text and names.values == {}


@pytest.mark.parametrize("text,hidden", [
    ("спросите марину и ивана", "спросите ИМЯ1 и ИМЯ2"), ("вера ждет", "ИМЯ1 ждет"),
    ("петров просит короче", "ИМЯ1 просит короче"), ("гульнара хабибуллина", "ЛИЧНОЕ1"), ("оля мельник", "ЛИЧНОЕ1"),
    ("подпишите света", "подпишите ИМЯ1"), ("спросите у славы", "спросите у ИМЯ1"), ("замерщик ян", "замерщик ИМЯ1"),
    ("мы на ул ленина 5", "мы на ЛИЧНОЕ1"), ("наш 45-67-89", "наш ЛИЧНОЕ1"),
    ("номер 4500 123456", "номер ЛИЧНОЕ1"), ("12345678900", "ЛИЧНОЕ1"),
    ("Подпишите John Smith", "Подпишите ЛИЧНОЕ1")])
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


@pytest.mark.parametrize("answer", ["Ждет ИМЯ2", "Ждет Имя1", "Ждет ИМЯ 1", "Ждет ИМЯ-1", "Ждет имя1", "ИМЯ10",
                                    "Ждет ИМЯ.", "Ждет ИМЯ один", "Ждет ИМЯ¹"])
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


@pytest.mark.parametrize("text,new", [
    ("Спросите Ивана Петрова", True), ("Мы на ул. Советская, 15", True), ("Звоните 8-900-123-45-67", True),
    ("Рустам Гиззатуллин ждет", True), ("Вам ответит Марина", False), ("ЛИЧНОЕ1 и ИМЯ1 ждут", False),
    ("Пол и стены", False)])
def test_new_personal_data_in_the_answer(text, new):
    assert Labels.found(text) is new and not Labels.found(text, "Уже было: %s." % text)


def test_new_private_labels_are_seen():
    assert Labels.private("ИМЯ1 ЛИЧНОЕ1 ЛИЧНОЕ12") == {"ЛИЧНОЕ1", "ЛИЧНОЕ12"}


@pytest.mark.parametrize("text", ["а" * 40_000, "Иван " * 8000, "a." * 20_000, "1 " * 20_000, "- Марина\n" * 4000,
                                  "Анна\nМельник\n" * 3000])
def test_long_text_is_fast(text):
    labels._person("марина")  # словарь грузится один раз
    start = time.process_time()
    Labels().hide_lines(text)
    assert time.process_time() - start < 15  # обычно 2 с, под нагрузкой до 6; квадратичный поиск идет минуты


KEEP = labels.public_words("Салон Анна\nКафе Максим, Ромашка", "Москва, Владимир")


@pytest.mark.parametrize("text,hidden", [
    ("Мастер Марина делает маникюр", "Мастер ИМЯ1 делает маникюр"),
    ("Ольга отвечает на звонки", "ИМЯ1 отвечает на звонки"),
    ("Наш врач Хабибуллин Ильдар", "Наш врач ЛИЧНОЕ1"), ("иванов иван ведет прием", "ЛИЧНОЕ1 ведет прием"),
    ("Спросите Петрова", "Спросите ИМЯ1"), ("Салон Анна, мастер Анна Петрова", "Салон Анна, мастер ЛИЧНОЕ1"),
    ("Почта a.b@mail.ru", "Почта ЛИЧНОЕ1"), ("Звонить МАРИНЕ", "Звонить ИМЯ1"),
    ("Наш мастер Мариночка", "Наш мастер ИМЯ1"), ("Мари\u0301на ждет", "ИМЯ1 ждет"),
    ("Ждет Андреи\u0306", "Ждет ИМЯ1"), ("<b>Марина</b>", "<b>ИМЯ1</b>"), ("Иван\nПетров", "ИМЯ1\nИМЯ2"),
    ("Мастер Ольга \n Мельник приедет", "Мастер ИМЯ1 \n ИМЯ2 приедет")])
def test_file_for_authors_has_no_people(text, hidden):
    """keep: метка обратно не вернется, прячем людей, а не марки и города."""
    assert Labels().hide(text, keep=KEEP) == hidden and labels.found(text, KEEP)


@pytest.mark.parametrize("text", [
    "Салон Анна в городе Владимир", "Котлы Бакси, Вайлант и Рехау в Химках", "Окна для Лада Веста, Шкода Октавия",
    "Роза чайная. Вера в результат", "Яндекс Директ и Битрикс24", "ОКВЭД и ИНН компании", "Кафе Максим и Ромашка",
    "Клиники в Санкт-Петербурге, Сочи, Набережных Челнах", "Ответы Алисы", "анти-скользящие покрытия"])
def test_file_for_authors_keeps_brands_and_towns(text):
    assert Labels().hide(text, keep=KEEP) == text and not labels.found(text, KEEP)


@pytest.mark.parametrize("text", [
    "Прием ведет София Мельник", "Принимает София Коваль", "Анна Мельник, стаж 10 лет", "Владимир Коваль", "Ольга Гук",
    "Сорока Марина", "Мастер София, стаж 5 лет", "мастер Анна", "Косметолог Сережа", "косметолог Алиса",
    "принимает Лейсан", "Вас ждет Слава", "врачу Ильдару Хабибуллину", "ильдар хабибуллин врач", "Директор: Ли Ян",
    "добавьте про марину", "Аннa ждет", "+7 (999) 123\u201145\u201167"])
def test_rare_surname_and_name_like_the_company_are_people(text):
    """Самопроверка: «Салон Анна» остается, а «Анна Мельник» и «мастер Анна» это уже человек."""
    assert labels.found(text, KEEP)


def test_list_of_masters_has_no_people():
    text = "Мастера:\n- Катя, стаж 5 лет\n- Роман, мастер\n- Вера\n- Лена и Юля"
    assert Labels().hide(text, keep=KEEP) == "Мастера:\n- ИМЯ1, стаж 5 лет\n- ИМЯ2, мастер\n- ИМЯ3\n- ИМЯ4 и ИМЯ5"


@pytest.mark.parametrize("text", [
    "Ремонт техники Никон, Мазда, Порше и Скания", "Поставщики: Леруа Мерлен, Петрович", "Котлы Кнауф, Виссманн",
    "болезнь Бехтерева, синдром Туретта, диета Певзнера", "улица Гагарина, площадь Кирова", "АСТ, АЛТ, МФЦ",
    "Менеджер Яндекс Директа настроит рекламу", "Мастер Класс по выпечке", "Клиенты Газпром, Роснефть, Лукойл",
    "Менеджер Проектов Компании отвечает", "Специалисты Росреестра", "торты Наполеон, салат Оливье"])
def test_brands_streets_and_diseases_stay(text):
    assert Labels().hide(text, keep=KEEP) == text


def test_text_without_people_is_the_same_byte_for_byte():
    """sha одобренной анкеты не меняется: ударения и составные буквы сами по себе текст не правят."""
    for text in ("За\u0301мки на заказ", "И\u0306ога", "Окна"):
        assert Labels().hide(text, keep=KEEP) == text


def test_label_does_not_stick_to_a_word():
    hidden = Labels().hide("ИНН 7701234567 КПП 770101001", keep=KEEP)
    assert labels.LABEL.search(hidden) and "7701234567" not in hidden


def test_topic_with_a_full_name_is_not_a_topic():
    assert labels.found("стоматолог анна смирнова отзывы", KEEP, full=True)
    assert not labels.found("Петр Первый биография", KEEP, full=True) and labels.found("Петр Первый биография", KEEP)


@pytest.mark.parametrize("path,there", [
    ("/врачи/иванов-иван-петрович", True), ("/врачи/королев-лев", True),
    ("/kontakty/+79001234567", True), ("/8-900-123-45-67", True),
    ("/a@mail.ru", True), ("/product/1234567890/", False), ("/catalog/81234567890", False), ("/p/100-20-30", False),
    ("/tovar/9001234567-stul", False), ("/uslugi/api-key-2024", False), ("/кухни-на-заказ", False)])
def test_person_in_the_address_of_a_page(path, there):
    assert labels.in_url("https://a.ru" + path, KEEP) == there


@pytest.mark.parametrize("tail,there", [
    ("?врач=Анна Петрова", True), ("?врач=Петров+И.П.", True), ("?имя=Мария&x=1", True), ("#анна-петрова", True),
    ("#" + quote("иванов_иван"), True), ("?d=" + quote("Петров Иван".encode("cp1251")), True),
    ("?d=" + quote(quote("Иван Петров")), True), ("?email=a.b%40mail.ru", True),
    ("?tel=+79031234567", True), ("?tel=%2B79031234567", True), ("?p=89031234567", True),
    ("?q=8+(903)+123-45-67", True),
    ("?phone=9031234567", True), ("?t=+375291234567", True),
    ("#королев_лев", True), ("?лев&королев", False),
    ("?имя=" + quote("Петров") + "%D0", True), ("?a=" + quote("Анна Петрова") + "&b=%FF%E0", True),
    ("?Лев,врач", True), ("?phone[0]=9031234567", True), ("?phone1=9031234567", True), ("?p=8.903.123.45.67", True),
    ("?p=+7%C2%A0903%C2%A01234567", True), ("?contact=9031234567", True),
    ("?ELEMENT_ID=79031234567", False), ("?mobile_v=1735430400", False), ("?автомобиль=1234567890", False),
    ("?page=2", False), ("?id=1234567890", False), ("?yclid=1234567890123456789", False), ("?hotel=1234567890", False),
    ("?mobile=1&id=1234567890", False), ("?date=2026-12-29", False), ("?город=Владимир&цвет=белый", False),
    ("?q=ремонт+квартир", False), ("#услуги-и-цены", False), ("?tab=салон-анна", False)])
def test_person_after_the_path_of_a_page(tail, there):
    """Строка запроса и якорь: такой же адрес, как путь."""
    for page in ("https://a.ru/vrach", "/vrach", "https://a.ru"):
        assert labels.in_url(page + tail, KEEP) == there


@pytest.mark.parametrize("name", ["ИП Иванов Иван", "Чуйков Владимир", "Мария Орлова"])
def test_a_person_is_not_a_company_name(name):
    assert labels.public_words(name) == labels.public_words("")


def test_leak_names_only_the_kinds():
    with pytest.raises(Leak) as e:
        Labels().hide("перевод на карту 4276 1234 5678 9014", keep=KEEP)
    assert e.value.kinds == ["банковская карта"] and "4276" not in str(e.value)
    assert labels.found("перевод на карту 4276 1234 5678 9014", KEEP)


def test_article_checker_knows_the_same_labels():
    """Метка в готовой статье это брак: проверка статей узнает ее по тому же правилу."""
    path = Path(__file__).resolve().parents[2] / "scripts/check_articles.py"
    if not path.exists():
        pytest.skip("нет каталога scripts (сборка только приложения)")
    theirs = re.search(r'PERSON_LABEL = re\.compile\(r"(.+?)"\)', path.read_text(encoding="utf-8"))
    for text in ("ИМЯ1", "ждет ЛИЧНОЕ12.", "ИМЯ", "ИМЯ1234", "имя1", "Салон ИМЯ 1"):
        assert bool(re.search(theirs[1], text)) == bool(labels.LABEL.search(text)), text


def test_page_list_for_authors_has_no_people():
    pages = [("https://a.ru/master", "Мастер Марина", "Ольга отвечает"), ("https://a.ru/k", "Кухни", "Кухни на заказ"),
             ("https://a.ru/%2B79001234567", "Телефон", ""), ("https://a.ru/c", "карта 4276 1234 5678 9014", "Оплата")]
    assert gen.hide_personal(pages, KEEP) == [
        ("https://a.ru/master", "Мастер ИМЯ1", "ИМЯ2 отвечает"), ("https://a.ru/k", "Кухни", "Кухни на заказ"),
        ("https://a.ru/c", "", "Оплата")]
    assert "Марина" not in gen.site_pages_tsv(pages, KEEP)


def test_page_with_a_person_gets_no_new_title():
    text = "Кухни на заказ" + pe.PARAGRAPH + "Мастер Марина делает замер" + pe.PARAGRAPH + "Доставка по Москве"
    assert page_improve.no_personal("Кухни", None, text, KEEP) == "Кухни на заказ" + pe.PARAGRAPH + "Доставка по Москве"
    assert page_improve.no_personal("Мастер Марина", None, text, KEEP) is None
    assert page_improve.no_personal("Кухни", "Звоните +79001234567", text, KEEP) is None


def test_company_name_stays_after_a_master_with_the_same_name():
    text = "Мастер Анна принимает. Салон Анна, телеграм salon_anna. Директор Мельник. Мельник просит"
    assert Labels().hide(text, keep=KEEP) == (
        "Мастер ИМЯ1 принимает. Салон Анна, телеграм salon_anna. Директор ИМЯ2. ИМЯ2 просит")
    with pytest.raises(Leak) as e:
        Labels().hide("Пишите ivan собака mail точка ru", keep=KEEP)
    assert e.value.kinds == ["email"]


@pytest.mark.parametrize("space", ["\u00a0", "\u202f", "\u2009", "\u3000"])
@pytest.mark.parametrize("text", [
    "Адрес: ул. Ленина, 5", "Адрес: улица Ленина, д. 5", "ул. имени Калинина, 112",
    "Советская, д. 12", "Мастер Анна Петрова",
    "Пишите: ivan @ mail.ru", "тел. 45-67-89", "Наш директор Мельник", "Советует А. С. Петров", "Мастер John Smith"])
@pytest.mark.parametrize("keep", [None, KEEP])
def test_no_break_space_hides_nobody(text, space, keep):
    """Приемка ech-content 105: «ул.» и номер дома через неразрывный пробел уходили без метки."""
    odd, names = text.replace(" ", space), Labels()
    hidden = names.hide(odd, ask=True, keep=keep)
    assert labels_of(hidden) == labels_of(Labels().hide(text, ask=True, keep=keep)) != []
    assert names.restore(hidden) == odd


def labels_of(text):
    return [m[0] for m in labels.LABEL.finditer(text)]


def test_invisible_sign_inside_a_name():
    assert Labels().hide("Мастер Ма\u200bрина", keep=KEEP) == "Мастер ИМЯ1"


def test_street_named_after_a_person_is_hidden_with_the_house():
    assert Labels().hide("Адрес: ул. имени Калинина, 112") == "Адрес: ЛИЧНОЕ1"


_FIRST = {"m": ("Иван", "Сергей", "Лев", "Роман"), "f": ("Елена", "Алиса", "Роза", "Вера")}
_LAST = ("Королев", "Комаров", "Поляков", "Борисов", "Кириллов", "Ефремов", "Кузин", "Кулаков", "Мещеряков", "Родин")


@pytest.mark.parametrize("phrase", ["Работает {}, стаж 10 лет", "Врач {}", "{} ведет приемы", "Вас встретит {}"])
def test_surname_that_looks_like_a_town_is_hidden_beside_a_name(phrase):
    """Находка приемки 1937: имя становилось меткой, а «Королев» и «Кириллова» оставались: словарь знает их городами."""
    for last in _LAST:
        for sex, end in (("m", ""), ("f", "а")):
            for first in _FIRST[sex]:
                for who in (f"{first} {last}{end}", f"{last}{end} {first}"):
                    assert Labels().hide(phrase.format(who), keep=KEEP) == phrase.format("ЛИЧНОЕ1")


@pytest.mark.parametrize("text,hidden", [
    ("Мастер Королев", "Мастер ИМЯ1"), ("Директор Комаров", "Директор ИМЯ1"), ("Врач Кириллова", "Врач ИМЯ1"),
    ("Врач Кулаков", "Врач ИМЯ1"), ("ИП Петров", "ИП ИМЯ1"), ("Уберите Борисов из текста", "Уберите ИМЯ1 из текста"),
    ("Кузнецов ведет прием", "ИМЯ1 ведет прием"), ("Соколов, стаж 5 лет", "ИМЯ1, стаж 5 лет"),
    ("Кириллова ведет прием", "ИМЯ1 ведет прием"), ("Вчера Комаров прислал фото", "Вчера ИМЯ1 прислал фото"),
    ("Отзыв Романа Борисова", "Отзыв ЛИЧНОЕ1"), ("Отзыв Веры Кузиной", "Отзыв ЛИЧНОЕ1"),
    ("Рассказ об Иване Кириллове", "Рассказ об ЛИЧНОЕ1"),
    ("Отзыв о Михаиле Кириллове", "Отзыв о ЛИЧНОЕ1"), ("Отзыв Кириллове Сергее", "Отзыв ЛИЧНОЕ1"),
    ("Прием ведет врач Кириллова", "Прием ведет врач ИМЯ1"), ("Звоните, менеджер Осташков", "Звоните, менеджер ИМЯ1"),
    ("Наш главный врач Щелкова", "Наш главный врач ИМЯ1"), ("Пишите менеджеру Осташкову", "Пишите менеджеру ИМЯ1"),
    ("Отзыв о враче Кириллове", "Отзыв о враче ИМЯ1"), ("Прием у врача Осташкова", "Прием у врача ИМЯ1"),
    ("Отзыв Борисова Романа", "Отзыв ЛИЧНОЕ1"),
    ("ИП Кириллова", "ИП ИМЯ1"), ("Принимает хирург Борисов", "Принимает хирург ИМЯ1"),
    ("Отзыв Кузиной Веры", "Отзыв ЛИЧНОЕ1"), ("Прием у стоматолога Кириллова", "Прием у стоматолога ИМЯ1"),
    ("Врач Пак", "Врач ИМЯ1"), ("ИП Ли", "ИП ИМЯ1"),
    ("Работает Елена Пак", "Работает ЛИЧНОЕ1"), ("Кухни\nИван Комаров", "Кухни\nЛИЧНОЕ1"),
    ("Мастер Анна\nМельник выезжает", "Мастер ИМЯ1\nИМЯ2 выезжает"),  # #800: фамилия на новой строке
])
def test_surname_after_a_job_or_before_a_verb_is_hidden(text, hidden):
    assert Labels().hide(text, keep=KEEP) == hidden


@pytest.mark.parametrize("text", [
    "Город Королев", "Королев, Мытищи, Химки", "Мастер в Королеве", "Доставка в Ростов, Саратов, Псков",
    "Наши мастера Казани и Саратова",
    "Лучшие стоматологии Подольска", "сотрудники Тамбова", "Менеджер Проектов", "Основатель Школы Котлов рассказывает",
    "Яндекс Алиса", "Лада Веста", "Комаров летом много", "Марка Villeroy Boch",
])
def test_towns_and_plain_words_stay(text):
    assert Labels().hide(text, keep=KEEP) == text


@pytest.mark.parametrize("town", [
    "Березовский", "Йошкар-Ола", "Сергиев Посад", "Великие Луки", "Нарьян-Мар", "г. Берёзовский", "город Кропоткин",
    "г.Нижний Ломов", "ВЕЛИКИЕ ЛУКИ", "Березовский (Свердловская область)", "Казань и Березовский",
    "Березовский — Екатеринбург", "\n- Березовский\n2. Сергиев Посад",
    "Свердловская область: Березовский", "Краснодарский край: Кропоткин, Тихорецк"])
def test_client_town_that_looks_like_a_surname_stays(town):
    """Проход глазами клиента 29.12: в «Регионах» брифа вместо города автор видел «ИМЯ1»."""
    towns = f"Екатеринбург, {town}; Москва"
    assert Labels().hide(towns, keep=labels.public_words("Окна", towns), towns=True) == towns


@pytest.mark.parametrize("text,hidden", [
    ("Работает Иван Березовский", "Работает ЛИЧНОЕ1"), ("Мастер Березовский", "Мастер ИМЯ1"),
    ("Мастер И. П. Березовский", "Мастер ЛИЧНОЕ1"), ("Березовский, стаж 5 лет", "ИМЯ1, стаж 5 лет"),
    ("Мастера: Петров, Березовский", "Мастера: ИМЯ1, ИМЯ2"),
    ("Мастер Лука", "Мастер ИМЯ1"), ("Мастер Ола", "Мастер ИМЯ1"),
    ("Замеры ведет Матвеев", "Замеры ведет ИМЯ1"), ("Отзыв собирает Павловская", "Отзыв собирает ИМЯ1"),
    ("Отвечает Сергиев", "Отвечает ИМЯ1"), ("Работаем в городе Сергиев Посад", "Работаем в городе Сергиев Посад"),
    ("Вчера Кропоткин прислал фото", "Вчера ИМЯ1 прислал фото")])
def test_town_in_the_list_does_not_open_a_person(text, hidden):
    towns = "Березовский, Кропоткин, Йошкар-Ола\nВеликие Луки, Матвеев Курган, Павловский Посад, Сергиев Посад"
    keep = labels.public_words("Окна", towns)
    assert Labels().hide(text, keep=keep) == hidden


@pytest.mark.parametrize("facts,hidden", [
    ("Спасибо за окна!\nБерезовский", "Спасибо за окна!\nИМЯ1"), ("Наши врачи:\nБерезовский", "Наши врачи:\nИМЯ1"),
    ("Березовский", "ИМЯ1")])
def test_town_stays_only_in_the_field_of_towns(facts, hidden):
    """Подпись под отзывом совпала с единственным городом компании: в остальных полях и текстах это фамилия."""
    data = {"company": "Окна", "services": "Окна", "regions": "Березовский", "facts": facts}
    fields = brief.hidden_fields(data)
    assert (fields["regions"], fields["facts"]) == ("Березовский", hidden)
    assert Labels().hide(facts, keep=brief.public_words(data)) == hidden
    assert Labels().hide(facts, keep=brief.public_words(data), ask=True) == hidden


@pytest.mark.parametrize("towns", [
    "Екатеринбург, директор — Березовский", "Екатеринбург, мастер, Березовский", "Екатеринбург, звоните - Кропоткин",
    "Менеджер по Уралу - Березовский", "Менеджер по Уралу: Березовский", "Мастер\nБерезовский", "Кропоткин, директор",
    "Екатеринбург, Березовский, стаж 5 лет", "Юрист, Свердловская область: Березовский",
    "Екатеринбург, хирург, Березовский"])
def test_worker_among_the_towns_is_hidden(towns):
    """Вторая приемка PR 1970: рядом с работником «Березовский» может быть фамилией, даже в поле «Регионы»."""
    hidden = Labels().hide(towns, keep=labels.public_words("Окна", towns), towns=True)
    assert "Березовский" not in hidden and "Кропоткин" not in hidden, hidden


def test_person_inside_the_list_of_towns_is_hidden():
    towns = "Березовский, Иван Березовский"
    assert Labels().hide(towns, keep=labels.public_words("Окна", towns), towns=True) == "ИМЯ1, ЛИЧНОЕ1"


@pytest.mark.parametrize("text,hidden", [
    ("Салон Анна\nЗима близко", "Салон Анна\nЗима близко"),
    ("Мастер Анна\nМебель на заказ", "Мастер ИМЯ1\nМебель на заказ"),
    ("Спросите Петрова\nЗима близко", "Спросите ИМЯ1\nЗима близко")])
def test_next_line_after_a_name_stays(text, hidden):
    assert Labels().hide(text, keep=KEEP) == hidden


@pytest.mark.parametrize("company,town,who", [
    ("Клиника Кириллова", "", "Кириллова"), ("Клиника Улыбка", "Осташков", "Осташков"),
    ("Стоматология Щелкова", "", "Щелкова")])
def test_surname_after_a_job_is_hidden_even_if_the_brief_has_the_word(company, town, who):
    keep = labels.public_words(company, town)
    assert Labels().hide(f"Прием ведет врач {who}", keep=keep) == "Прием ведет врач ИМЯ1"


def test_brand_after_a_name_stays():
    keep = labels.public_words("Салон Береза")
    assert Labels().hide("Мастер Ольга\nБереза работает", keep=keep) == "Мастер ИМЯ1\nБереза работает"


@pytest.mark.parametrize("text,hidden", [
    ("Кириллова Анна Петровна", "ЛИЧНОЕ1"), ("Врачи:\n1. Щелкова Дарья\n(Пак Елена Юрьевна)",
     "Врачи:\n1. ЛИЧНОЕ1\n(ЛИЧНОЕ2)"),
    ("Кириллова А. П.", "ЛИЧНОЕ1"), ("Тополь А. И., хирург", "ЛИЧНОЕ1, хирург"), ("Родина Вера", "ЛИЧНОЕ1"),
    ("Кириллова-Белых Анна", "ЛИЧНОЕ1"), ("Зима-Береза Анна", "ЛИЧНОЕ1"),
    ("замена полов ольга", "замена полов ИМЯ1"), ("кириллова анна петровна", "ЛИЧНОЕ1"), ("анна кириллова", "ЛИЧНОЕ1"),
    ("Фирма А. С. Петров", "Фирма ЛИЧНОЕ1"), ("Директор А. С.", "Директор ЛИЧНОЕ1"),
    ("Кухни Анна Петровна", "Кухни ЛИЧНОЕ1"), ("Камин Анна Петровна", "Камин ЛИЧНОЕ1"),
    ("окна в саратове ольга", "окна в саратове ИМЯ1"), ("замеры ольга делает", "замеры ИМЯ1 делает")])
@pytest.mark.parametrize("keep", [None, KEEP])
def test_last_name_first_in_a_list(text, hidden, keep):
    """Фамилия, которую словарь знает только городом или словом, стоит в списке перед именем."""
    one = Labels()
    assert one.hide(text, keep=keep) == hidden and one.restore(hidden) == text


@pytest.mark.parametrize("text,hidden", [
    ("Договор А. И.\nДоговор подписан", "ЛИЧНОЕ1\nДоговор подписан"),
    ("Кириллова А. И. ведет прием\nКириллова ждет", "ЛИЧНОЕ1 ведет прием\nИМЯ1 ждет"),
    ("Мастер Анна Кириллова-Белых", "Мастер ЛИЧНОЕ1"), ("ильина анна", "ЛИЧНОЕ1")])
@pytest.mark.parametrize("keep", [None, KEEP])
def test_word_beside_a_name(text, hidden, keep):
    """Приемка PR 1978: слово перед инициалами в остальном файле остается, фамилия через дефис прячется целиком."""
    assert Labels().hide(text, keep=keep) == hidden


def test_long_list_with_initials_is_quick():
    """Проход «сломай сам»: поиск городов по всему тексту на каждом имени занимал 30 с."""
    start = time.process_time()
    Labels().hide("Договор А. И.\n" * 7000, keep=KEEP)
    assert time.process_time() - start < 15


@pytest.mark.parametrize("text", ["Анна" + " " * 40_000 + "Кириллова", "Советская" + "\t" * 40_000 + "12",
                                  "Екатеринбург," + "\n" * 40_000 + "Казань", "ул. Ленина" + " " * 40_000 + "x",
                                  "телеграм" + " " * 40_000 + "!", "квартира" + " " * 40_000 + "x",
                                  "паспорт 1234" + " " * 40_000 + "x", "серия 1234" + " " * 40_000 + "x",
                                  "owner" + " " * 40_000 + "x", "логин" + ":" * 40_000])
@pytest.mark.parametrize("how", [{"keep": KEEP, "towns": True}, {}, {"ask": True}])
def test_long_row_of_spaces_is_quick(text, how):
    """Приемка PR 1978: время росло как квадрат числа пробелов, 20 тысяч разбирались 4,5 с."""
    labels._person("марина")
    start = time.process_time()
    Labels().hide(text, **how)
    assert time.process_time() - start < 5  # обычно меньше 0,2 с


@pytest.mark.parametrize("start,unit,end", [
    ("", "A.", ""), ("", "A'", ""), ("", "звон", ""), ("", "tg.", ""), ("", "tgA.", ""), ("", "пер-", ""),
    ("", "не", ""), ("", "недо" * 16 + " ", ""), ("телеграм", "a", "/"), ("аккаунт", "a_", "я"), ("ватсап", "1a", "/")])
def test_long_text_without_spaces_is_quick(start, unit, end):
    labels._person("марина")
    text = start + (unit * 100_000)[:100_000] + end
    begin = time.process_time()
    with contextlib.suppress(Leak):
        Labels().hide(text, ask=True)
    assert time.process_time() - begin < 5  # обычно меньше 1,5 с, при квадратичном поиске от 14 с


def test_many_values_are_numbered_quickly():
    found, begin = Labels(), time.process_time()
    assert [found._put(str(i), labels.OTHER) for i in range(30_000)][-1] == "ЛИЧНОЕ30000"
    assert time.process_time() - begin < 5  # обычно меньше 0,1 с


@pytest.mark.parametrize("word", [
    "Горячая_линия_звоните", "бесплатныйвидеозвонок:", "звонокпобесплатномуномерукруглосуточно"])
def test_short_phone_after_a_long_word_is_hidden(word):
    assert Labels().hide(f"{word} 45-67-89") == f"{word} ЛИЧНОЕ1"


@pytest.mark.parametrize("word", [
    "телеграмканал" + "нашейкомпании" * 4 + " ", "аккаунт_" + "нашей_компании" * 4 + ": "])
def test_nick_after_a_long_word_is_hidden(word):
    assert Labels().hide(f"{word}marina_shop") == f"{word}ЛИЧНОЕ1"


@pytest.mark.parametrize("text", ["телеграмshop_777", "скайпkuhni_tut", "аккаунтid12345", "вайберmebel_plus"])
def test_nick_glued_to_the_word_is_hidden(text):
    assert Labels().hide(f"Пишите: {text}!") == "Пишите: ЛИЧНОЕ1!"


@pytest.mark.parametrize("last", ["Сова", "Беркут", "Гуцул", "Пономарь", "Азов", "Совы", "Липа-Беркут", "Чеботарь"])
@pytest.mark.parametrize("keep", [None, KEEP])
def test_noun_as_a_last_name_before_the_name(last, keep):
    assert Labels().hide(f"{last} Анна", keep=keep) == "ЛИЧНОЕ1"


@pytest.mark.parametrize("word", ["Косметолог", "Пекарь", "Салон", "Кухни", "Пятница", "Мама", "Чайник",
                                  "Пасечник", "Груша", "Уже", "Ели", "Шила"])
@pytest.mark.parametrize("keep", [None, KEEP])
def test_word_before_a_name_that_is_not_a_last_name(word, keep):
    assert Labels().hide(f"{word} Ольга", keep=keep) == f"{word} ИМЯ1"


@pytest.mark.parametrize("text", ["Сова анна кириллова просит", "Береза анна кириллова просит"])
@pytest.mark.parametrize("ask", [False, True])
def test_both_sides_of_a_name(text, ask):
    """Самопроверка: слово слева от имени не закрывает фамилию справа."""
    assert "кириллова" not in Labels().hide(text, ask=ask)


def test_other_form_of_a_noun_is_not_a_last_name():
    text = "Зимой Анна принимает дома. Зимой окна потеют"  # «Зима» фамилия, «Зимой» нет
    assert Labels().hide(text) == "Зимой ИМЯ1 принимает дома. Зимой окна потеют"


@pytest.mark.parametrize("text", [
    "На фото Анна\nКириллова у окна", "На фото Анна\nкириллова у окна", "фото Ольги\nПак", "анна\n\nсова просит",
    "Отзыв от Романа\nМельник принимает", "Хирург\nКириллова ведет", "Кириллова\nАнна у окна", "Анна\r\nДзюба у окна",
    "Иванов И.\nП. у окна", "фото А. П.\nКириллова", "фото А.\nП. Кириллова", "Анна Петровна\nКириллова",
    "анна\nдзюба у окна", "анна сова", "сова анна", "фото Кириллова\nА. П. у окна", "фото Дзюба\nА.П.",
    "фото А.\nП.\nКириллова", "хирург\nсова"])
def test_line_break_inside_a_person_in_a_request(text):
    """Просьбу пишут наспех: перенос внутри имени не открывает его, а сам перенос остается на месте."""
    one = Labels()
    hidden = one.hide(text, ask=True)
    assert not re.search(r"(?i)кирил|пак|сова|мельник|дзюба|анна|[А-Я]\.", hidden), hidden
    assert hidden.count("\n") == text.count("\n") and one.restore(hidden) == text


@pytest.mark.parametrize("text", [
    "светлый фон\nБарбершоп вечером", "Менеджер\nпродаж", "стоматолог\nвиниры и импланты",
    "Нужен клининг\nсвета побольше", "кешбэк\nА. Цена", "согласовать\nА. П. у окна", "от директора\nСделай пост",
    "окна в Саратове\nСветлый фон", "пункт А.\nКухни на заказ"])
@pytest.mark.parametrize("ask", [False, True])
def test_line_break_without_a_person_stays(text, ask):
    assert Labels().hide(text, ask=ask) == text


@pytest.mark.parametrize("text,hidden", [
    ("Анна\nКириллова ждет", "ИМЯ1\nИМЯ2 ждет"), ("Мастер Анна\nКухни на заказ", "Мастер ИМЯ1\nКухни на заказ"),
    ("окна в Саратове\nОльга ждет", "окна в Саратове\nИМЯ1 ждет"), ("Анна\nДзюба ждет", "ИМЯ1\nИМЯ2 ждет"),
    ("Город Саратов\nСоколов ведет прием", "Город Саратов\nИМЯ1 ведет прием"),
    ("Адрес: Саратов\nСоколов ведет прием", "Адрес: Саратов\nИМЯ1 ведет прием")])
@pytest.mark.parametrize("ask", [False, True])
def test_next_line_after_a_name_in_a_draft(text, hidden, ask):
    assert Labels().hide(text, ask=ask) == hidden


@pytest.mark.parametrize("who", ["Анны К.", "Ольги П.", "Петровой Е. А.", "Иванова И. П."])
@pytest.mark.parametrize("ask", ["Уберите цены", "Сделайте короче", "Пишите проще"])
def test_request_on_the_line_after_initials_stays(who, ask):
    assert Labels().hide(f"Добавьте отзыв {who}\n{ask}", ask=True) == f"Добавьте отзыв ЛИЧНОЕ1\n{ask}"


@pytest.mark.parametrize("text,hidden", [
    ("Напишите про виниры\nОльга", "Напишите про виниры\nИМЯ1"), ("Уберите клининг\nА. П.", "Уберите клининг\nА. П."),
    ("Отзыв Анны К.\nвиниры дешевле", "Отзыв ЛИЧНОЕ1\nвиниры дешевле"),
    ("мельник\nанна", "ИМЯ1\nИМЯ2"), ("Дзюба\nАнна", "ИМЯ1\nИМЯ2")])
def test_service_beside_a_signature_stays(text, hidden):
    assert Labels().hide(text, ask=True) == hidden


@pytest.mark.parametrize("ask,text,hidden", [
    (True, "Анна литвин-воронова", "ЛИЧНОЕ1"), (True, "Анна литвин-дуб", "ЛИЧНОЕ1"),
    (False, "Анна Литвин-воронова", "ЛИЧНОЕ1"), (True, "анна литвин-дзюба", "ЛИЧНОЕ1"),
    (True, "анна мельник-кириллова", "ЛИЧНОЕ1"),
    (True, "Анна коваль-уберите цены", "ЛИЧНОЕ1-уберите цены"),
    (False, "Анна Санкт-Петербург. Доставка в Петербург", "ЛИЧНОЕ1-Петербург. Доставка в Петербург")])
def test_second_half_of_a_last_name(ask, text, hidden):
    assert Labels().hide(text, ask=ask) == hidden


def test_name_on_two_lines_in_a_note_to_an_edit():
    assert Labels().hide("Дзюба\nОльга", ask=True, keep=KEEP) == "ИМЯ1\nИМЯ2"


@pytest.mark.parametrize("text", ["Яр Анна Ивановна", "Анна Яр", "Еж Анна"])
def test_last_name_of_two_letters_beside_a_name(text):
    assert Labels().hide(text, keep=KEEP) == "ЛИЧНОЕ1"


def test_company_named_with_a_noun_keeps_its_name():
    text = "Клиника Белка Анна Ивановна"
    assert Labels().hide(text, keep=labels.public_words("Клиника Белка")) == "Клиника Белка ЛИЧНОЕ1"
    assert Labels().hide(text, keep=KEEP) == "Клиника ЛИЧНОЕ1"
    # «Береза» частая фамилия: такая прячется и в клинике с этим названием
    birch = "Клиника Береза А. И."
    assert Labels().hide(birch, keep=labels.public_words("Клиника Береза")) == "Клиника ЛИЧНОЕ1"
    # фамилия, которая не обычное слово, прячется и в компании с этим названием
    assert Labels().hide("мастер кириллова анна", keep=labels.public_words("Салон Кириллова")) == "мастер ЛИЧНОЕ1"


@pytest.mark.parametrize("text,seen", [
    ("пароль:=a12", True), ("логин ---1a", True), ("логин: ab1", False), ("пароль: abc1", True),
    ("логин -----,5", True), ("логин ::a1", True), ("логин :a1", False), ("логин :::1", True),
    ("token: ваш код x123", True)])
def test_secret_counts_signs_before_the_value(text, seen):
    assert bool(pii.SECRET_VALUE_RE.search(text)) == seen


def test_rare_last_name_with_initials_is_hidden_again():
    assert Labels().hide("Дзюба А. П. ведет прием.\nДзюба ждет") == "ЛИЧНОЕ1 ведет прием.\nИМЯ1 ждет"


@pytest.mark.parametrize("text", ["ильина а. п.", "кириллова а. п."])
def test_lower_case_last_name_with_initials(text):
    assert Labels().hide(text, keep=KEEP) == "ЛИЧНОЕ1"


@pytest.mark.parametrize("text,hidden", [
    ("Матвеев Курган Анна Ивановна", "Матвеев Курган ЛИЧНОЕ1"), ("Сергиев Посад А. И.", "Сергиев Посад ЛИЧНОЕ1"),
    ("Сергиев Посад Вера", "Сергиев Посад ИМЯ1"),
    ("Мастер Анна сергиев посад", "Мастер ИМЯ1 сергиев посад")])
def test_town_beside_a_name_stays(text, hidden):
    """Города решения 1970 правило «фамилия рядом с именем» не забирает."""
    assert Labels().hide(text, keep=KEEP, towns=True) == hidden


def test_sole_trader_is_not_a_brand():
    assert labels.public_words("ИП Петров") == frozenset()
