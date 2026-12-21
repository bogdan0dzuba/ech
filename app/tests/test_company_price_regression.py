"""Цены собственных услуг на вымышленных страницах."""
import pytest

from echo_api import company_extract as ce
from echo_api import page_capture


def prices(body):
    html = '<html lang="ru"><head><title>Тарифы</title></head><body>' + body + '</body></html>'
    page = page_capture.capture("https://example.test/prices", 200, html)
    return [f["value"] for f in ce.extract([page])["facts"]
            if f["field"] == "price_note" and f["kind"] == "price"]


@pytest.mark.parametrize("body", [
    "<p>Выплата партнерам — 7000 рублей.</p>",
    "<h2>Сколько получают партнеры</h2><p>7000 рублей</p>",
    "<table><tr><td>Партнер</td><td>7000 рублей</td></tr></table>",
    "<p>Комиссия составляет 7000 рублей за каждого клиента.</p>",
    "<p>Стоимость базы в нашем примере — 8000 рублей.</p>",
    "<h2>Сколько зарабатывают наши партнеры?</h2><h3>Бонус</h3><p>За клиента — 7000 рублей</p>",
    "<p>За каждого приведенного клиента вы получите 7000 рублей.</p>",
    "<p>За каждого привлеченного клиента вы получите 5 000 ₽</p>",
    "<p>За приведенного клиента начисляем 5000 рублей</p>",
    "<p>Ваш заработок за каждого клиента — 5000 рублей</p>",
    "<p>Получите 7000 рублей за приглашенного друга</p>",
    "<h2>Партнерская сеть</h2><p>За каждого клиента начисляется 7000 рублей</p>",
    "<h2>Партнерская сеть</h2><p>Первая покупка — 5000 рублей</p>",
    "<p>За каждого клиента мы платим 7000 рублей</p>",
    "<p>Мы платим 7000 рублей за каждого клиента</p>",
    "<p>Начисляем 7000 рублей за нового пользователя</p>",
    "<p>Порог выручки — 90000 рублей.</p>",
    "<p>Пример: магазин получил 45000 рублей.</p>",
    "<p>Размер базы — 120000 записей.</p><p>Стоимость базы в примере — 8000 рублей.</p>",
    "<p>Скидка партнерам — 500 рублей.</p>",
    "<table><tr><td>Выплаты партнерам</td><td>7000 рублей</td></tr></table>",
    "<h2>Партнерские выплаты</h2><p>7000 рублей</p>",
    "<p>Партнерам выплачиваем 7000 рублей за заявку.</p>",
])
def test_non_service_money_not_a_price(body):
    assert prices(body) == []


@pytest.mark.parametrize("body, expected", [
    ("<p>Стоимость услуги за каждого привлеченного клиента — 3500 рублей</p>", "3500"),
    ("<p>Аудит сайта — 15000 рублей.</p>", "15000"),
    ("<table><tr><td>Пакет Старт</td><td>12000 рублей</td></tr></table>", "12000"),
    ("<h2>Тариф Бизнес</h2><p>25000 рублей</p>", "25000"),
    ("<p>Настройка CRM для бизнеса — 18000 рублей.</p>", "18000"),
    ("<ul><li>Консультация — от 3000 рублей</li></ul>", "3000"),
])
def test_real_service_price(body, expected):
    assert any(expected in p for p in prices(body))


def test_mixed_sections_do_not_hide_tariffs():
    values = prices("""<h2>Выплаты партнерам</h2><p>7000 рублей</p>
        <h2>Наши тарифы</h2><p>Аудит сайта — 15000 рублей</p>
        <h2>Примеры</h2><p>Стоимость базы — 8000 рублей</p>""")
    assert any("15000" in p for p in values)
    assert not any("7000" in p or "8000" in p for p in values)


def test_plain_text_lines():
    values = prices("<pre>Выплата партнерам — 7000 рублей\nПакет Старт — 12000 рублей</pre>")
    assert any("12000" in p for p in values)
    assert not any("7000" in p for p in values)


@pytest.mark.parametrize("body", [
    "<h2>Партнерская программа</h2><h3>Оплата</h3><p>Оплата за первую покупку 700 рублей.</p>",
    "<h2>Примеры баз</h2><h3>Строители</h3><p>Монтаж — 700 рублей</p>",
    "<p>Баллами можно оплатить до 20% стоимости пакета</p>",
    "<p>Эти шаги бесплатны</p>",
    "<p>Вознаграждение кредитами сервиса: 1 кредит = 1 ₽.</p>",
    "<p>Деньги выплачиваем раз в месяц от 700 рублей.</p>",
    "<p>Предприятия в СРО с выручкой от 70 млн ₽, 4500 компаний</p>",
    "<p>Поставщики по 44-ФЗ с контрактами от 4 млн ₽ за год</p>",
    "<p>Деньгами: первая / повторные оплаты</p>",
    "<p>Что входит в сервис</p><p>Доставка во входящие за 3 минуты</p>",
])
def test_non_tariff_does_not_resurface_as_condition_or_claim(body):
    page = page_capture.capture("https://example.test/prices", 200, body)
    facts = ce.extract([page])["facts"]
    assert not [f for f in facts if f["field"] in {"price_note", "experience", "facts"}]


def test_own_package_after_example_preserves_literal_quote():
    offer = "Пакет на 300 организаций за 4 650 ₽ в месяц"
    body = ("<h2>Примеры</h2><h3>Подбор</h3><p>Подбор — 900 ₽</p>"
            f"<h2>Наши тарифы</h2><p>{offer}</p>")
    page = page_capture.capture("https://example.test/prices", 200, body)
    facts = [f for f in ce.extract([page])["facts"] if f["field"] == "price_note"]
    assert [f["value"] for f in facts] == [offer]
    assert facts[0]["quotes"] == [offer]


@pytest.mark.parametrize("service", ["Расчет выплат сотрудникам", "Создание базы данных",
                                     "Консультация для партнеров", "Обслуживание по 44-ФЗ"])
def test_related_service_is_a_price(service):
    assert prices(f"<p>{service} — от 2500 рублей</p>") == [f"{service} — от 2500 рублей"]


def test_mixed_conditions_in_separate_clauses():
    values = prices("<p>Выплата партнеру после оплаты — 700 рублей; Аудит сайта — 3100 рублей</p>")
    assert values == ["Аудит сайта — 3100 рублей"]
