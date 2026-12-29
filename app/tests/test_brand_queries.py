"""Есть ли в запросе название компании (Issue #2055): правило для Яндекса, который запросы не делит."""
import pytest

from echo_api.brand_queries import Brand

ECHO = Brand("Echo AI", ["https://echo-ai.tech"], {"services": "SEO продвижение сайтов, видимость в нейросетях"})
LIDA = Brand("Лида", ["https://lida-ai.ru"], {"services": "Голосовой помощник, ИИ администратор для клиник"})
DOCTOR = Brand("Добрый доктор", ["https://dobriy-doktor.ru"], {"services": "стоматология, лечение зубов"})
SMILE = Brand("Стоматология Улыбка", [], {"services": "стоматология, лечение зубов", "regions": "Казань"})
BUILD = Brand("ООО «Ремонтстрой»", ["https://remontstroy.ru"], {"services": "ремонт квартир, строительство домов"})
MADE_UP = Brand("Вастэко", ["https://vasteco.ru"], {"services": "вывоз мусора"})
BARBER = Brand("Барбершоп Бритва", [], {"services": "мужские стрижки"})
BUILDER = Brand("Стройдом", ["https://stroydom.ru"])
FLOWERS = Brand("Роза Ахметова", [], {"services": "доставка букетов"})
MAYA = Brand("Майя", [], {"services": "туры"})
SURNAME = Brand("Клиника доктора Соколова", ["https://sokolov-clinic.ru"], {"services": "стоматология"})


@pytest.mark.parametrize("rule, query", [
    (ECHO, "echo ai"), (ECHO, "Эхо АИ"), (ECHO, "echo-ai.tech"), (ECHO, "ехо ai отзывы"), (ECHO, "эхо ии"),
    (LIDA, "лида"), (LIDA, "лида ии"), (LIDA, "lida ai"),
    (DOCTOR, "добрый доктор"), (DOCTOR, "доброго доктора телефон"), (DOCTOR, "dobriy doctor"),
    (DOCTOR, "добрый доктр"),  # опечатка
    (SMILE, "стоматология улыбка казань"), (SMILE, "stomatologiya ulybka"),
    (BUILD, "ремонтстрой"), (BUILD, "ремонт строй"), (BUILD, "remontstroi"), (BUILD, "ремонстрой отзывы"),
    (MADE_UP, "вастэко"), (MADE_UP, "васт эко"), (MADE_UP, "vasteko"), (MADE_UP, "вастеко цены"),
    (SURNAME, "соколов стоматолог"), (SURNAME, "клиника соколова"),
    (BARBER, "барбершоп бритва"), (BUILDER, "стройдом отзывы"), (FLOWERS, "ахметова цветы"),
])
def test_company_name_is_recognised(rule, query):
    assert rule.named(query)


@pytest.mark.parametrize("rule, query", [
    (ECHO, "продвижение сайтов"), (ECHO, "seo ai сервис"), (ECHO, "эхолот купить"), (ECHO, "эхо москвы"),
    (LIDA, "лидер рынка"), (LIDA, "лидогенерация"), (LIDA, "лиды для клиники"), (LIDA, "ии администратор"),
    (DOCTOR, "доктор"), (DOCTOR, "детский доктор"), (DOCTOR, "добрый день"), (DOCTOR, "стоматология"),
    (SMILE, "голливудская улыбка цена"), (SMILE, "улыбка"), (SMILE, "лечение зубов"),
    (BUILD, "ремонт квартир"), (BUILD, "ремонт дома строители"),
    (MADE_UP, "вывоз мусора"), (MADE_UP, "восток эко"),
    (SURNAME, "клиника доктора"), (SURNAME, "стоматология"),
    (ECHO, ""), (ECHO, "!!! 123"), (ECHO, "echo ai " + "слово " * 40),
    # слово услуги из названия, которого нет в анкете
    (ECHO, "echo dot"), (LIDA, "ai лиды"), (BARBER, "барбершоп рядом"), (BARBER, "бритва купить"),
    (BUILDER, "как строить дом"),
    (BUILDER, "строим дом из бруса"), (FLOWERS, "белая роза"), (FLOWERS, "розы купить"), (MAYA, "туры на 9 мая"),
])
def test_service_query_is_not_the_company(rule, query):
    assert not rule.named(query)


@pytest.mark.parametrize("rule", [
    Brand("Окна Казань", ["https://okna-kazan.ru"], {"services": "пластиковые окна", "regions": "Казань"}),
    Brand("Окна Зеленодольск", ["https://okna-zelenodolsk.ru"], {"services": "пластиковые окна"}),  # город не из списка
    # домен необычный, но саму компанию по запросам не отличить
    Brand("Вектор", ["https://vektor-m.ru"]), Brand("Улыбка", ["https://smile-dent.ru"]),
    Brand("Окна Казань", ["https://ok-kzn.ru"]), Brand("Гармония", ["https://garmonia-med.ru"]),
    Brand("Вастэко", ["https://vasteco.ru"], {"company": "ООО «Улыбка»"}),
    Brand("Матрасы Казань", ["https://matrasy-kazan.ru"]), Brand("Мастер окон", [], {"services": "окна"}),
    Brand("Ортодонт", ["https://ortodont-kazan.ru"]), Brand("Эвакуатор Химки", ["https://evakuator-himki.ru"]),
    Brand("Дом и сад"), Brand("Улыбка"), Brand("Роман"), Brand("roman"), Brand("слово " * 7), Brand("я" * 50),
    Brand(None), Brand(""), Brand("ООО"), Brand("Стоматология", [], {"services": "стоматология"}),
])
def test_name_of_ordinary_words_gives_no_rule(rule):
    assert not rule
    assert not any(rule.named(q) for q in ("окна казань", "ортодонт казань", "эвакуатор химки", "читать роман"))


def test_name_comes_from_site_address_and_brief_too():
    assert Brand("Вастэко", ["https:zubrex.ru:443"]).named("зубрекс отзывы")
    assert Brand("Зубрекс", [], {"company": "Работаем как ООО «Вастэко» с прошлого года"}).named("вастэко")


ABOUT = {"company": "Вастэко, вывоз мусора"}


@pytest.mark.parametrize("title, site, brief, people, reason", [
    # проект назван адресом: домен это название, только если так же компанию называет анкета
    ("smile-dent.ru", "https://smile-dent.ru", {"company": "Улыбка, стоматология в Казани"}, (), "no_title"),
    ("vst-trade.ru", "https://vst-trade.ru", ABOUT, (), "no_title"),
    ("vasteco.ru", "https://vasteco.ru", {}, (), "no_title"),
    ("vasteco.ru", "https://vasteco.ru", {"company": "Сайт https://vasteco.ru/a, a@vasteco.ru"}, (), "no_title"),
    ("vasteco.ru", "https://vasteco.ru", ABOUT, (), None),
    ("https://www.vasteco.ru/", None, ABOUT, (), None),
    ("vst-trade.ru", "https://vst-trade.ru", {"company": "Компания «Вастэко» вывозит мусор"}, (), None),
    ("vst-trade.ru", "https://vst-trade.ru", {"company": "Компания «Улыбка»"}, (), "no_name"),
    # зоны нет в списке, адрес записан punycode или стоит рядом с названием
    ("вастэко.онлайн", "https://xn--80adzqng1f.xn--80asehdb", ABOUT, (), None),
    ("улыбка.онлайн", "https://xn--80ab1ac3bxc.xn--80asehdb", {"company": "Улыбка, стоматология"}, (), "no_title"),
    ("xn--80ab1ac3bxc.xn--p1ai", "https://xn--80ab1ac3bxc.xn--p1ai", {}, (), "no_title"),
    ("Улыбка (smile-dent.ru)", "https://smile-dent.ru", {}, (), "no_name"),
    ("вастеко.онлайн", "https://vst-trade.ru", {"company": "Сайт вастеко.онлайн"}, (), "no_title"),  # сайт переехал
    ("xn--80adzqng1f.xn--80asehdb", "https://vst-trade.ru", {}, (), "no_title"),
    ("Улыбка (https://smile-dent.ru/a)", "https://smile-dent.ru", {}, (), "no_name"),
    ("вастеко.рест", "https://вастеко.рест", {}, (), "no_title"),  # зоны нет в списке
    ("Вастэко (vst-trade.ru)", "https://vst-trade.ru", {}, (), None),
    # проект назван при регистрации: почта или имя человека
    ("marketing", "https://vasteco.ru", {}, ("marketing",), "no_title"),
    ("marketing", "https://vasteco.ru", ABOUT, ("Marketing",), None),
    ("Марина", "https://vst-trade.ru", {}, ("Марина",), "no_title"),
    ("Роман", "https://vasteco.ru", ABOUT, ("Роман",), None),
    ("vasteco", "https://vasteco.ru", {}, ("vasteco",), None),  # начало почты и домен называют одинаково
    ("", "https://vasteco.ru", {}, ("",), "no_title"), (None, None, None, (None,), "no_title"),
    # название есть, но узнать его в запросе нельзя
    ("7745", "https://vasteco.ru", ABOUT, (), "no_name"), ("АБ", "https://vasteco.ru", ABOUT, (), "no_name"),
    ("ООО", "https://vasteco.ru", {}, (), "no_name"), ("Дом.ру", "https://vasteco.ru", {}, (), "no_name"),
    ("М.Видео", "https://vst-trade.ru", {}, (), None),
])
def test_what_we_take_for_the_name(title, site, brief, people, reason):
    rule = Brand(title, [site], brief, people)
    assert (rule.reason, bool(rule)) == (reason, reason is None)
    if reason is None:  # правило, которое не узнает само название, показало бы «по названию ни одного»
        assert rule.named("м видео" if title == "М.Видео" else "вастэко отзывы")


def test_words_of_the_brief_are_services_and_long_names_are_whole():
    assert Brand("Флоатинг").named("флоатинг цена")  # редкой услуги нет ни в словаре, ни в анкете: предел правила
    assert not Brand("Флоатинг", [], {"services": "флоатинг, массаж"})
    long = Brand("Мебельная фабрика Вастэко Север")
    assert long.named("адрес мебельной фабрики вастэко север") and not long.named("мебельная фабрика")
