"""Есть ли в запросе название компании (Issue #2055): правило для Яндекса, который запросы не делит."""
import pytest

from echo_api.brand_queries import Brand

ECHO = Brand("Echo AI", ["https://echo-ai.tech"], {"services": "SEO продвижение сайтов, видимость в нейросетях"})
LIDA = Brand("Лида", ["https://lida-ai.ru"], {"services": "Голосовой помощник, ИИ администратор для клиник"})
DOCTOR = Brand("Добрый доктор", ["https://dobriy-doktor.ru"], {"services": "стоматология, лечение зубов"})
SMILE = Brand("Улыбка", ["https://ulybka-kazan.ru"], {"services": "стоматология, лечение зубов", "regions": "Казань"})
BUILD = Brand("ООО «Ремонтстрой»", ["https://remontstroy.ru"], {"services": "ремонт квартир, строительство домов"})
MADE_UP = Brand("Вастэко", ["https://vasteco.ru"], {"services": "вывоз мусора"})
SURNAME = Brand("Клиника доктора Соколова", ["https://sokolov-clinic.ru"], {"services": "стоматология"})


@pytest.mark.parametrize("rule, query", [
    (ECHO, "echo ai"), (ECHO, "Эхо АИ"), (ECHO, "echo-ai.tech"), (ECHO, "ехо ai отзывы"),
    (LIDA, "лида"), (LIDA, "лида ии"), (LIDA, "lida ai"),
    (DOCTOR, "добрый доктор"), (DOCTOR, "доброго доктора телефон"), (DOCTOR, "dobriy doctor"),
    (DOCTOR, "добрый доктр"),  # опечатка
    (SMILE, "улыбка"), (SMILE, "улыбка стоматология казань"), (SMILE, "ulybka"),
    (BUILD, "ремонтстрой"), (BUILD, "ремонт строй"), (BUILD, "remontstroi"), (BUILD, "ремонстрой отзывы"),
    (MADE_UP, "вастэко"), (MADE_UP, "васт эко"), (MADE_UP, "vasteko"), (MADE_UP, "вастеко цены"),
    (SURNAME, "соколов стоматолог"), (SURNAME, "клиника соколова"),
])
def test_company_name_is_recognised(rule, query):
    assert rule.named(query)


@pytest.mark.parametrize("rule, query", [
    (ECHO, "продвижение сайтов"), (ECHO, "seo ai сервис"), (ECHO, "эхолот купить"), (ECHO, "эхо москвы"),
    (LIDA, "лидер рынка"), (LIDA, "лидогенерация"), (LIDA, "лиды для клиники"), (LIDA, "ии администратор"),
    (DOCTOR, "доктор"), (DOCTOR, "детский доктор"), (DOCTOR, "добрый день"), (DOCTOR, "стоматология"),
    (SMILE, "голливудская улыбка цена"), (SMILE, "лечение зубов"),
    (BUILD, "ремонт квартир"), (BUILD, "ремонт дома строители"),
    (MADE_UP, "вывоз мусора"), (MADE_UP, "восток эко"),
    (SURNAME, "клиника доктора"), (SURNAME, "стоматология"),
    (ECHO, ""), (ECHO, "!!! 123"),
])
def test_service_query_is_not_the_company(rule, query):
    assert not rule.named(query)


@pytest.mark.parametrize("rule", [
    Brand("Окна Казань", ["https://okna-kazan.ru"], {"services": "пластиковые окна", "regions": "Казань"}),
    Brand(None), Brand(""), Brand("ООО"), Brand("Стоматология", [], {"services": "стоматология"}),
])
def test_name_of_ordinary_words_gives_no_rule(rule):
    assert not rule and not rule.named("окна казань")


def test_name_comes_from_site_address_and_brief_too():
    assert Brand("vasteco.ru").named("вастеко")  # проект назван адресом
    assert Brand("Окна Казань", ["https://vasteco.ru"]).named("vasteco")
    assert Brand("Окна Казань", [], {"company": "Работаем как ООО «Вастэко» с прошлого года"}).named("вастэко")
