"""Есть ли в запросе название компании (Issue #2055): правило для Яндекса, который запросы не делит."""
import pytest

from echo_api.brand_queries import Brand

ECHO = Brand("Echo AI", ["https://echo-ai.tech"], {"services": "SEO продвижение сайтов, видимость в нейросетях"})
LIDA = Brand("Лида", ["https://lida-ai.ru"], {"services": "Голосовой помощник, ИИ администратор для клиник"})
DOCTOR = Brand("Добрый доктор", ["https://dobriy-doktor.ru"], {"services": "стоматология, лечение зубов"})
BUILD = Brand("ООО «Ремонтстрой»", ["https://remontstroy.ru"], {"services": "ремонт квартир, строительство домов"})
MADE_UP = Brand("Вастэко", ["https://vasteco.ru"], {"services": "вывоз мусора"})
BUILDER = Brand("Стройдом", ["https://stroydom.ru"])
FLOWERS = Brand("Роза Ахметова", [], {"services": "доставка букетов"})
MAYA = Brand("Майя", [], {"services": "туры"})
SURNAME = Brand("Клиника доктора Соколова", ["https://sokolov-clinic.ru"], {"services": "стоматология"})


@pytest.mark.parametrize("rule, query", [
    (ECHO, "echo ai"), (ECHO, "Эхо АИ"), (ECHO, "echo-ai.tech"), (ECHO, "ехо ai отзывы"), (ECHO, "эхо ии"),
    (LIDA, "лида"), (LIDA, "лида ии"), (LIDA, "lida ai"),
    (DOCTOR, "добрый доктор"), (DOCTOR, "доброго доктора телефон"), (DOCTOR, "dobriy doctor"),
    (DOCTOR, "добрый доктр"),  # опечатка
    (BUILD, "ремонтстрой"), (BUILD, "ремонт строй"), (BUILD, "remontstroi"), (BUILD, "ремонстрой отзывы"),
    (MADE_UP, "вастэко"), (MADE_UP, "васт эко"), (MADE_UP, "vasteko"), (MADE_UP, "вастеко цены"),
    (SURNAME, "соколов стоматолог"), (SURNAME, "клиника соколова"),
    (BUILDER, "стройдом отзывы"), (FLOWERS, "ахметова цветы"),
])
def test_company_name_is_recognised(rule, query):
    assert rule.named(query)


@pytest.mark.parametrize("rule, query", [
    (ECHO, "продвижение сайтов"), (ECHO, "seo ai сервис"), (ECHO, "эхолот купить"), (ECHO, "эхо москвы"),
    (LIDA, "лидер рынка"), (LIDA, "лидогенерация"), (LIDA, "лиды для клиники"), (LIDA, "ии администратор"),
    (DOCTOR, "доктор"), (DOCTOR, "детский доктор"), (DOCTOR, "добрый день"), (DOCTOR, "стоматология"),
    (BUILD, "ремонт квартир"), (BUILD, "ремонт дома строители"),
    (MADE_UP, "вывоз мусора"), (MADE_UP, "восток эко"),
    (SURNAME, "клиника доктора"), (SURNAME, "стоматология"),
    (ECHO, ""), (ECHO, "!!! 123"), (ECHO, "echo ai " + "слово " * 40),
    # слово услуги из названия, которого нет в анкете
    (ECHO, "echo dot"), (LIDA, "ai лиды"), (BUILDER, "как строить дом"),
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
    # ищут «улыбка казань», а это и услуга: все название целиком почти не пишут
    Brand("Стоматология Улыбка", [], {"services": "стоматология"}), Brand("Барбершоп Бритва"),
    Brand("Клиника АБВ"), Brand("Улыбка Казань", ["https://smile-dent.ru"]),
    # чем название отличается от приписки, видно только по домену
    Brand("Добрый доктор", ["https://dd-kzn.ru"]), Brand("Улыбка (тест)", ["https://smile-dent.ru"]),
    Brand("Echo AI Казань", ["https://echo-ai.tech"]),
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
    ("Вастэко (vst-trade.xn--p1ai)", "https://vst-trade.xn--p1ai", {}, (), None),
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
    ("М.Видео", "https://vst-trade.ru", {}, (), "no_name"),
    # как название пишут в анкете
    ("vst-trade.ru", "https://vst-trade.ru", {"company": "Стоматология «Вастэко» в Казани"}, (), None),
    ("vst-trade.ru", "https://vst-trade.ru", {"company": "ООО Вастэко, вывоз мусора"}, (), None),
    ("vst-trade.ru", "https://vst-trade.ru", {"company": "Дилер компании «Вастэко», двери"}, (), "no_title"),
    ("vst-trade.ru", "https://vst-trade.ru", {"company": "Партнеры ООО Вастэко. ООО «Зубрекс»"}, (), "зубрекс"),
    ("vst-trade.ru", "https://vst-trade.ru", {"company": "Чистим дворы и ставим баки «Вастэко»"}, (), "no_title"),
])
def test_what_we_take_for_the_name(title, site, brief, people, reason):
    rule = Brand(title, [site], brief, people)
    if reason == "зубрекс":  # название второе по счету, первое чужое
        assert rule.named("зубрекс") and not rule.named("вастэко")
        return
    assert (rule.reason, bool(rule)) == (reason, reason is None)
    if reason is None:  # правило, которое не узнает само название, показало бы «по названию ни одного»
        assert rule.named("вастэко отзывы")


def test_words_of_the_brief_are_services_and_long_names_are_whole():
    assert Brand("Флоатинг").named("флоатинг цена")  # редкой услуги нет ни в словаре, ни в анкете: предел правила
    assert not Brand("Флоатинг", [], {"services": "флоатинг, массаж"})
    long = Brand("Мебельная фабрика Вастэко Север")
    assert long.named("адрес мебельной фабрики вастэко север") and not long.named("мебельная фабрика")


@pytest.mark.parametrize("title", ["Клиника Вастэко", "Вастэко Казань", "Вастэко (тест)", "Группа компаний Вастэко",
                                   "Вастэко, вывоз мусора", "Клиника Vasteco", "Vasteco Group", "Клиника «Вастэко»",
                                   "Вастэко Групп", "Стоматология доктора Вастэко"])
def test_own_word_beside_ordinary_ones_is_the_company(title):
    """Сайт vasteco-kzn.ru: ищут просто «вастэко», а не название проекта целиком."""
    rule = Brand(title, ["https://vasteco-kzn.ru"], {"services": "лечение зубов", "regions": "Казань"})
    assert all(map(rule.named, ("вастэко", "вастэко отзывы", "vasteco телефон")))
    assert not any(map(rule.named, ("клиника казань", "вывоз мусора", "лечение зубов")))


def test_name_of_two_own_words_is_whole_and_other_firm_does_not_replace_the_title():
    pair = Brand("Клиника Вастэко Зубрекс")
    assert pair.named("вастэко зубрекс") and pair.named("вастэко зубрекс казань") and not pair.named("клиника")
    rule = Brand("Вастэко", [], {"company": "Окна «Зубрекс», дилер компании «Торекс»"})
    assert rule.named("вастэко") and not rule.named("зубрекс") and not rule.named("купить двери торекс")


@pytest.mark.parametrize("name", ["Вастэко", "Vasteco", "Лида", "Соколов", "Добрый доктор", "Echo AI", "Улыбка",
                                  "АБВ"])
def test_rule_knows_the_bare_name_or_gives_no_number(name):
    """Как бы ни назвали проект: либо узнаем запрос из одного названия, либо числа нет."""
    service = ("вывоз мусора", "клиника казань", "центр", "доктор", "ии администратор", "мебельная фабрика", "сервис")
    views = ("{}", "Клиника {}", "{} Казань", "{} (тест)", "{} Групп", "{} ИИ", "ТД {}", "{} и партнеры", "{} Сервис")
    for view in views:
        for site in ("vst-trade.ru", "echo-ai.tech", "dobriy-doktor.ru"):
            for about in ("", "Компания «{}»", "ООО {}, вывоз мусора"):
                brief = {"company": about.format(name), "services": "мусор"}
                rule = Brand(view.format(name), ["https://" + site], brief)
                assert not rule or rule.named(name.lower() + " отзывы"), (view, site, about)
                assert not any(map(rule.named, service)), (view, site, about)
