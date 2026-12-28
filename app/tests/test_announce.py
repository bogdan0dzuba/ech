"""Сборка анонса из текста статьи (publishing/announce.py): только слова статьи, без сумм, призывов купить и адресов."""
import time

import pytest

from echo_api import telegram_publisher as tp
from echo_api.publishing import announce, promo
from echo_api.publishing.marker import article_link

LINK = article_link("https://kuhni.ru/kak-vybrat/", "tg", "0" * 24)
TITLE = "Как выбрать кухню: таблица размеров"
DESC = "Разбираем, как снять размеры помещения и не ошибиться с высотой верхних шкафов."
BODY = """## Замер

Начните с длины стены у пола и у потолка: в старых домах они расходятся на 2-3 см. Меньшее число и берите за основу.

- пункт списка

| a | b |
|---|---|
| 1 | 2 |

Высоту верхних шкафов считают от столешницы, а не от пола. Обычно между ними оставляют 60 см.

```
код не попадает в анонс.
```

Третий абзац рассказывает про [вытяжку](https://kuhni.ru/vytyazhka/) и розетки рядом с ней.
"""


def make(title=TITLE, desc=DESC, body=BODY, channel="tg"):
    return announce.build(title, desc, body, channel, link_len=announce.utf16(LINK))


def test_text_is_title_description_and_plain_paragraphs_with_one_link():
    text = make()
    assert text.split("\n\n") == [
        "**%s**" % TITLE, DESC,
        "Начните с длины стены у пола и у потолка: в старых домах они расходятся на 2-3 см. "
        "Меньшее число и берите за основу.",
        "Высоту верхних шкафов считают от столешницы, а не от пола. Обычно между ними оставляют 60 см.",
        "Третий абзац рассказывает про вытяжку и розетки рядом с ней.",
        "[Читать статью]({{article_url}})"]
    plain, entities = tp.prepare_text(text.replace("{{article_url}}", LINK), LINK)
    assert plain.endswith("Читать статью") and LINK not in plain
    assert [(e["type"], e.get("url")) for e in entities] == [("bold", None), ("text_link", LINK)]


ARTICLE = """Измерьте стену в трех местах и берите меньшее число: в старых домах стены расходятся. \
Запас у пола и потолка оставляйте отдельно, иначе верхние шкафы не встанут по уровню и мастер вернется еще раз.

## Как снять размеры

Абзац раздела о замерах в пост не нужен, за ним читатель идет на сайт.

### Мелкий подзаголовок

## Где чаще всего ошибаются

## Что взять с собой

## Высота верхних шкафов

## Таблица размеров

## Чем поможет наша мастерская

## Вывод

Запишите три размера и сверьте их с таблицей до визита мастера. Спорные места сфотографируйте.

Второй абзац вывода в пост не идет.

## Источники

- список
"""


def test_post_gives_the_answer_the_advice_and_what_is_inside():
    assert make(body=ARTICLE).split("\n\n") == [
        "**%s**" % TITLE,
        ARTICLE.split("\n\n")[0],
        "Запишите три размера и сверьте их с таблицей до визита мастера. Спорные места сфотографируйте.",
        # таблица попала в четверку, хотя стоит пятой; мелкие и служебные подзаголовки не показаны
        "**В статье**\n- Как снять размеры\n- Где чаще всего ошибаются\n- Что взять с собой\n- Таблица размеров",
        "[Читать статью]({{article_url}})"]


def test_vk_gets_the_same_words_and_a_visible_link():
    tg, vk = make(body=ARTICLE), make(body=ARTICLE, channel="vk")
    assert vk.endswith("\n\nЧитать статью: {{article_url}}") and "](" not in vk
    assert vk.rsplit("\n\n", 1)[0] == tg.rsplit("\n\n", 1)[0]


def test_short_introduction_falls_back_to_description_and_paragraphs():
    text = make(body="Коротко о главном.\n\n" + BODY)
    assert DESC in text and "Начните с длины стены" in text


@pytest.mark.parametrize("old,new", [
    ("Запишите три размера", "Закажите замер у нас. Запишите три размера"),  # реклама: дальше абзац не читается
    ("Запишите три размера и сверьте их с таблицей до визита мастера.",
     "Измерьте стену в трех местах и берите меньшее число."),  # повтор
    ("Запишите три размера", "- размеры\n- фото\n\nС ними запишите три размера"),  # речь о пропущенном списке
    ("## Вывод", "## Заключение договора"), ("## Вывод", "## Коротко о мастерах"),  # раздел не о выводе
    ("Запишите три размера", "Как в примерах выше, запишите три размера"),
    ("Запишите три размера", "Запишите " + "очень " * 50 + "три размера"),
])
def test_advice_that_does_not_fit_is_left_out_whole(old, new):
    text = make(body=ARTICLE.replace(old, new))
    assert "сфотографируйте" not in text and "до визита" not in text and "Таблица размеров" in text


def test_one_heading_is_not_a_list_and_bad_headings_are_dropped():
    one = ARTICLE.split("## Где чаще")[0]
    assert "В статье" not in make(body=one)
    text = make(body=one + "## Закажите замер\n\n## Цена от 5 000 руб.\n\n## kuhni.ru о кухнях\n\n## Фурнитура\n\n"
                           "```\n## Код\n```\n\n## Фурнитура\n")
    assert "**В статье**\n- Как снять размеры\n- Фурнитура\n\n" in text


def test_address_in_parentheses_is_dropped_with_them():
    text = make(body=ARTICLE.replace("берите меньшее число:", "берите меньшее число (вашсайт.ru/zamer/):"))
    assert "берите меньшее число: в старых" in text and "вашсайт" not in text
    mail = ARTICLE.replace("Запас у пола", "Пишите на почту (a@kuhni.ru). Запас у пола") + "\n\n" + BODY
    assert "почт" not in make(body=mail)


@pytest.mark.parametrize("sentence", [
    "Закройте от роботов раздел каталога (кроме страниц вида вашсайт.ru/catalog/stol/).",
    "Удалите старые страницы (только если их нет в отчете webmaster.yandex.ru).",
    "Удалите страницы (не вашсайт.ru).", "Удалите страницы (вашсайт.ru не трогайте).",
])
def test_condition_in_parentheses_is_never_cut_out_of_the_sentence(sentence):
    lead = make(body=ARTICLE.replace("Запас у пола", sentence + " Запас у пола"))
    advice = make(body=ARTICLE.replace("Запишите три размера", sentence + " Запишите три размера"))
    for text in (lead, advice):
        assert "Закройте" not in text and "Удалите" not in text and "Измерьте стену" in text


@pytest.mark.parametrize("address", ["(blog.вашсайт.ru)", "(см. https://kuhni.ru/a?b=1)", "(например, kuhni.ru/a/)",
                                     "(robots.txt)"])
def test_lone_address_in_parentheses_is_dropped(address):
    body = ARTICLE.replace("Запас у пола", "Откройте файл правил %s. Запас у пола" % address)
    assert "Откройте файл правил. " in make(body=body)


@pytest.mark.parametrize("dropped", [
    "Не давайте сироп детям до трех лет.", "Исключение составляют угловые шкафы: %s." % ("слово " * 50),
])
def test_advice_without_its_caveat_is_not_given(dropped):
    three = "Давайте ребенку сироп после еды. Дозу смотрите в инструкции. Храните флакон в холодильнике. "
    body = ARTICLE.split("Запишите три")[0]
    assert "Храните" in make(body=body + three + "Полка подойдет любая.")
    assert "сироп" not in make(body=body + three + dropped)


def test_last_conclusion_is_the_advice():
    text = make(body=ARTICLE.replace("## Что взять с собой", "## Итог первого дня\n\n## Вывод\n\nСначала выспитесь."))
    assert "до визита" in text and "выспитесь" not in text


def test_whole_post_is_measured_with_the_visible_link_and_the_advice():
    room = 1500 - announce.utf16(LINK) - len("Читать статью: ") - len(TITLE) - 4
    fits = "Слово " + "а" * (room - 7) + "."
    assert make(desc="", body=fits, channel="vk").count("а" * 100)
    with pytest.raises(announce.NoText):
        make(desc="", body=fits.replace("Слово ", "Слово а"), channel="vk")
    advice = "Запишите три размера и сверьте их с таблицей до визита мастера."
    text = make(body="Слово " + "а" * 900 + ".\n\n## Вывод\n\n" + advice)
    assert "Запишите" not in text and "ааа" in text


def test_advice_is_three_sentences_at_most():
    text = make(body=ARTICLE.replace("Запишите три", "Возьмите рулетку. Позовите помощника. Запишите три"))
    assert "Позовите помощника." in text and "до визита" in text and "сфотографируйте" not in text


def test_telegram_channel_address_is_an_address():
    body = ARTICLE.replace("Что взять с собой", "Наш канал t.me/kuhni")
    text = make(body=body.replace("Запас у", "Есть t.me/kuhni. Запас у"))
    assert "t.me" not in text


def test_post_shorter_than_telegram_accepts_is_no_text():
    for extra in range(140, 200):
        try:
            text = make(title="", desc="", body="Слово " + "а" * extra + ".")
        except announce.NoText:
            continue
        tp.prepare_text(text.replace("{{article_url}}", LINK), LINK)  # собранный пост канал примет


@pytest.mark.parametrize("evil", [
    "(" + "a-" * 20_000, "[" + "a" * 40_000, "(" * 40_000, "## " + "a-" * 20_000, " " * 40_000 + "("])
def test_hostile_text_does_not_hang(evil):
    started = time.monotonic()
    make(body=ARTICLE + "\n\n" + evil)
    with pytest.raises(tp.PostError):
        tp.prepare_text(evil * 2, LINK)
    assert time.monotonic() - started < 3


@pytest.mark.parametrize("bad", [
    "Кухня стоит от 85 000 рублей.", "Замер обойдется в 1500 за выезд.", "Доставка 900 ₽.", "Цена от $300.",
    "Закажите замер сегодня.", "Купить такую кухню несложно.", "Можно заказать проект.", "Подробности на kuhni.ru.",
    "Пишите на info@example.com.", "Звоните +7 (900) 123-45-67.", "Формула a*b важна.", "Смотрите #кухни.",
    "Бюджетные кухни укладываются в 80-120 тысяч.", "Средний чек составляет 150 000.", "Диван за 90 тысяч.",
    "Замер стоит полторы тысячи.", "Мастер берет 2000 за метр.", "Скидка 20%.", "Кухня 45 т.р. под ключ.",
    "Всего 990 в месяц.", "Уход 300/мес без договора.",
    "Акция действует до 31 декабря.", "Оформите заявку сегодня.", "Кухня за 99.900 под ключ.", "Цена от девятисот.",
    "Дешевле на 30% только до пятницы.", "Гарантируем первое место в Яндексе.", "Смотрите таблицу 2.",
    "Оставьте заявку.", "Запишитесь на замер.", "Оформите рассрочку.", "Смотрите кухни.рф в разделе кухонь.",
    "Есть example.shop для этого.", "Есть example.info для этого.", "Есть ya.cc для этого.", "Есть kuhni.su тут.",
    "Есть kuhni.by тут.", "Номер 555-35-35 для связи.", "Обычно просят 85000 сразу.", "Работа 900 за выезд мастера.",
    "Как видно из таблицы, высота разная.", "Размеры есть на рис. 2.", "Подробности см. в таблице.",
    "На схеме ниже показаны розетки.", "Подставьте в примеры выше свой размер.", "Ниже порядок замера.",
    "Дальше сравнение по трем признакам.", "Таким образом, высота выбрана.",
    "Картинка ![план](https://kuhni.ru/a.png) тут.",
    "Фирма A&#64;B тоже подойдет.", "Вот {{article_url}} еще раз.", "Откройте https://a.example/b.",
    "Текст [club1|Имя] здесь.",
])
def test_bad_sentence_stops_its_paragraph_and_never_gets_out(bad):
    text = make(body="Первое предложение абзаца о замере помещения перед покупкой мебели. %s Хвост без начала.\n\n"
                     "Следующий абзац целиком про высоту шкафов и столешницы, он остается в анонсе." % bad)
    assert bad not in text and "Хвост" not in text
    assert "Первое предложение" in text and "Следующий абзац" in text


@pytest.mark.parametrize("good", [
    "Столешница длиной 1200 мм подходит почти всем.", "В 2026 году размеры не поменялись.",
    "Меньшее из двух чисел, 60 см. По нему и считайте.", "Между «верхом» и столешницей 60 см &mdash; это норма.",
])
def test_ordinary_sentence_with_numbers_stays(good):
    text = make(body="Первое предложение абзаца о замере помещения для новой мебели. %s Хвост тоже остается." % good)
    assert good.split()[0] in text and "Хвост тоже остается." in text and "&mdash;" not in text


INTRO = "Начните с длины стены у пола и у потолка: в старых домах они расходятся. Меньшее число и берите за основу. "
INTRO += "Высоту меряйте в трех местах, потому что пол редко бывает ровным по всей длине стены."


@pytest.mark.parametrize("line", ["Echo AI сделает замер сам.", "У Echo-AI в услугах есть замер.",
                                  "Наш сервис сделает замер сам.", "Мы поможем с замером.",
                                  "Закажите замер.", "У нас замер входит в договор.", "Подключите сервис за день.",
                                  "Попробуйте прямо сейчас.",
                                  "Поможем снять размеры.", "Специальное предложение до пятницы.",
                                  "Лучший замер в городе.",
                                  "Наши юристы разберут договор.", "Мы проверим план.", "Записывайтесь на замер.",
                                  "Приезжайте к нам в шоурум.", "Подберем кухню под размер.",
                                  "Самые низкие цены в городе.",
                                  "Подписывайтесь на канал.", "Нам доверяют сотни семей.", "Оставьте номер."])
def test_company_and_its_services_are_not_advertised(line):
    """Пост информационный (docs/SOCIAL-POSTS.md, 1а): предложение о компании и все после него в абзаце не берутся.
    Собранный анонс никто не читает, поэтому и сомнительные слова (promo.MAYBE) в него не идут."""
    body = INTRO + "\n\n## Замер Echo AI\n\nТекст.\n\n## Таблица\n\nТекст.\n\n## Вывод\n\nЗапишите размеры в план. "
    text = announce.build(TITLE, DESC, body + line, "tg", link_len=announce.utf16(LINK),
                          brand=promo.brand_of("https://www.echo-ai.tech/"))
    assert "Запишите размеры в план." in text and "Начните с длины" in text
    assert line not in text and "Echo" not in text


@pytest.mark.parametrize("desc", ["Echo AI считает размеры кухни по замеру.", DESC])
def test_company_name_stays_out_of_title_description_and_text(desc):
    """Вводной части нет: в анонс идут описание и первые абзацы, имени компании нет нигде."""
    body = "## Как мерить\n\n%s Echo AI хранит замеры. Хвост без начала.\n" % INTRO
    text = announce.build("Echo AI: как снять размеры кухни", desc, body, "tg", link_len=announce.utf16(LINK),
                          brand=promo.brand_of("https://echo-ai.tech"))
    assert "Начните с длины" in text and "Echo" not in text and "Хвост" not in text
    assert (DESC in text) is (desc == DESC)


def test_advice_is_dropped_together_with_its_caveat():
    """Оговорка не подошла анонсу (в ней «мы»): совет перед ней без оговорки говорит другое."""
    text = make(body=INTRO + " Плинтус можно оставить на месте. Но мы советуем снять его, если стена неровная.")
    assert "Высоту меряйте" in text and "Плинтус" not in text and "советуем" not in text


def test_advice_is_dropped_when_its_caveat_does_not_fit_by_length():
    filler = "".join(" Стену номер %s меряйте у пола и у потолка, числа запишите в план рядом." % w
                     for w in ("один", "два", "три", "четыре"))
    text = make(body=INTRO + filler + " Плинтус можно оставить на месте. Но снимите его, если стена неровная. Конец.")
    assert "номер четыре" in text and "Плинтус" not in text and "Но снимите" not in text


def test_two_caveats_in_a_row_go_together_and_an_addition_is_not_a_caveat():
    start = INTRO + " Плинтус можно оставить на месте."
    text = make(body=start + " Но снимите его, если стена неровная. Однако мы советуем снять.")
    assert "Высоту меряйте" in text and "Плинтус" not in text and "Но снимите" not in text
    assert "Плинтус можно оставить" in make(body=start + " Кроме того, мы советуем взять рулетку.")


@pytest.mark.parametrize("turn", ["Но", "Однако", "Хотя", "Зато", "Впрочем,", "Правда,", "А вот",
                                  "За исключением ванной", "Кроме ванной", "Исключение:", "Если стена неровная,",
                                  "А если стена неровная,", "Это не относится к ванной:"])
def test_every_caveat_takes_its_advice_away(turn):
    text = make(body=INTRO + " Плинтус можно оставить на месте. %s мы советуем снять его." % turn)
    assert "Высоту меряйте" in text and "Плинтус" not in text


def test_row_of_ifs_is_a_list_and_not_a_chain_of_caveats():
    rows = ["Если стены %s, меряйте их у пола и у потолка и запишите меньшее число в план." % w
            for w in ("бетонные", "кирпичные", "деревянные", "каркасные", "из блоков", "из гипса", "из бруса")]
    text = make(body=" ".join(rows))
    assert text.count("Если стены") >= 4
    spoiled = make(body=" ".join([*rows[:3], "Если стена на схеме справа, мы ее пропустим."]))
    assert spoiled.count("Если стены") == 3


@pytest.mark.parametrize("line", ["Хотя мы советуем снять его.", "Зато у нас есть монтажник."])
def test_conclusion_does_not_give_advice_without_its_caveat(line):
    text = make(body=INTRO + "\n\n## Вывод\n\nПлинтус можно оставить на месте. " + line)
    assert "Плинтус" not in text


def test_at_least_is_not_a_caveat():
    assert "Плинтус" in make(body=INTRO + " Плинтус снимите до замера. Хотя бы раз мы проверим стену.")


def test_dropped_advice_gives_its_place_back():
    """Снятое предложение не занимает место: следующий абзац в анонс входит."""
    advice = "Плинтус " + "и порог " * 45 + "можно оставить на месте."
    text = make(body=INTRO + " " + advice + " Но мы советуем снять его.\n\nПотолок проверьте по уровню в двух углах.")
    assert "Плинтус" not in text and "Потолок проверьте" in text


def test_doubtful_word_in_the_title_is_the_topic():
    assert make(title="Лучшие способы замера кухни").startswith("**Лучшие способы замера кухни**")
    assert "Наш сервис" not in make(title="Наш сервис замера кухни")


@pytest.mark.parametrize("title", [
    "Почему наши кухни лучшие в городе", "Приезжайте к нам на замер", "Как мы делаем кухню"])
def test_title_about_the_company_is_not_the_topic(title):
    assert title not in make(title=title)


@pytest.mark.parametrize("sentence,ok", [
    ("Подключите обе панели до начала работ.", True), ("Подключайте второй счетчик сразу.", True),
    ("Подключите сервис до начала работ.", False), ("Заполните форму до начала работ.", False),
    ("Ждем вас каждый день до вечера.", False), ("Переходите на сайт за примером.", False),
    ("Подпишитесь, чтобы не пропустить.", False)])
def test_connect_is_advice_unless_it_sells_a_service(sentence, ok):
    assert announce.clean(sentence) is ok


def test_brand_is_the_whole_name_from_the_address():
    brand = promo.brand_of("https://blog.echo-ai.tech")
    assert all(brand.search(s) for s in ("Echo AI", "echo-ai", "«EchoAI»")) and not brand.search("echo aim")
    assert all(promo.brand_of(site) is None for site in ("", "https://seo.ru", "seo.com.ru", "http://localhost"))
    assert promo.brand_of("https://shop.kuhni.com.ru").search("Kuhni") and promo.brand_of("kuhni.ru").search("KUHNI")


@pytest.mark.parametrize("line, is_ad", [
    ("Наша опытная команда приедет.", True), ("Мы подберем решение.", True),
    ("Оставьте свою заявку.", True),
    ("Напишите нам о задаче.", True), ("Отправьте нам план.", True), ("Свяжитесь с нами.", True), ("Пишите нам.", True),
    ("Наши цены ниже.", True),
    ("Вы нашли компанию по отзывам.", False), ("Если нашли цену ниже, сравните состав.", False),
    ("Наш центр города.", False),
    ("Мы делаем вывод по трем месяцам.", False), ("Наш магазин не находят по названию.", False),
    ("Посетитель не может оставить заявку.", False), ("Проверьте, что видно после отправки заявки.", False),
    ("Оставшиеся номера страниц закройте от поиска.", False), ("Подключитесь к Wi-Fi и повторите замер.", False),
    ("Напишите подрядчику.", False)])
def test_ad_words_do_not_catch_useful_text(line, is_ad):
    assert bool(promo.AD.search(line)) is is_ad


def test_year_in_title_is_not_a_price():
    title = "Сколько стоит кухня в 2026 году"
    assert make(title=title).startswith("**%s**" % title)
    assert "Сколько" not in make(title="Сколько стоит кухня в 2026 году: от 90")


def test_indented_code_and_list_tail_are_not_text():
    tail = "Абзац с отступом под пунктом списка не должен попасть в анонс статьи."
    text = make(body="- пункт\n\n  %s\n\n    %s\n\n\t%s\n\n• %s\n\n%s" % (tail, tail, tail, tail, BODY))
    assert "отступом" not in text and "Начните с длины" in text


def test_description_equal_to_title_is_said_once():
    assert make(desc=TITLE + ".").count("таблица размеров") == 1


def test_title_or_description_with_offer_is_left_out():
    text = make(title="Как заказать кухню", desc="Кухни от 50 000 руб.")
    assert "заказать" not in text and "руб" not in text and text.startswith("Начните с длины")


def test_description_repeated_by_first_paragraph_is_said_once():
    text = make(body=DESC + " Затем идет подробный разбор замеров с примерами для угловых помещений.\n\n" + BODY)
    assert text.count("Разбираем, как снять размеры") == 1 and "подробный разбор" in text


def test_abbreviation_and_initials_do_not_cut_sentence():
    assert announce.sentences("В 2020 г. Москва выросла. По данным И. Иванова так.") == [
        "В 2020 г. Москва выросла.", "По данным И. Иванова так."]


@pytest.mark.parametrize("channel,limit", [("tg", 1000), ("vk", 1500)])
def test_length_stays_inside_limit_with_link(channel, limit):
    long = "\n\n".join("Предложение номер%s рассказывает про %s и детали %s." % ("ы" * i, "слово " * 30, "ф" * i)
                       for i in range(1, 30))
    text = make(body=long, desc="О" * 299 + ".", channel=channel).replace("**", "")
    assert announce.MIN_LEN <= announce.utf16(text.replace("{{article_url}}", LINK)) <= limit


def test_threads_length_counts_emoji_in_bytes():
    """Один эмодзи для Threads это 4 знака и больше: по UTF-16 пост влезал бы, а площадка его отклонила бы."""
    words = ("Кухня", "Стена", "Пол", "Окно", "Дверь", "Полка", "Плита")
    body = "\n\n".join("%s %s." % (word, "🚀" * 25) for word in words)
    text = make(title="Как выбрать место", body=body, desc="", channel="threads").replace("**", "")
    size = announce.text_size(text.replace("{{article_url}}", ""))
    assert "🚀" in text and announce.MIN_LEN <= size <= 500
    title = "Кухня " + "🚀" * 130  # 266 по UTF-16, 526 по счету Threads: такой заголовок в пост не берем
    text = make(title=title, channel="threads")
    assert "🚀" not in text and announce.text_size(text) <= 520


@pytest.mark.parametrize("title,desc,body", [
    (TITLE, "", ""), (TITLE, "", "- только\n- список"), ("", "", "Коротко."), (TITLE, "", "Кухня стоит 100 000 руб."),
])
def test_nothing_to_say_is_refused_not_invented(title, desc, body):
    with pytest.raises(announce.NoText):
        make(title, desc, body)


def test_control_and_direction_marks_never_get_out():
    text = make(body="Обычное предложение про кухню и ее размеры без знаков. Плохое \u202e предложение.\n\n" + BODY)
    assert "\u202e" not in text
