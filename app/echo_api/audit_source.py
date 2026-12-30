"""С какой страницы echo-ai.tech человек пришел к форме проверки и какой контакт пробный (решение 2145).

Путь присылает браузер посетителя, поэтому верим только виду: адрес страницы своего сайта, без параметров. Чужое и
странное превращается в «неизвестно», проверка сайта от этого не страдает.
"""
import re

PATH = re.compile(r"/(?:[a-z0-9]+(?:-[a-z0-9]+)*/){0,3}")
PATH_MAX = 80
TEST_CONTACT = "+70000000000"  # такого номера не бывает: им команда проверяет форму на рабочем сайте
# С какой версии согласие называет страницу среди данных заявки. По прежнему согласию рядом с контактом ее не храним.
PAGE_SINCE = "2026-12-31"
NAMES = {
    "/": "Главная страница",
    "/audit-sayta/": "Аудит сайта",
    "/blog/": "Блог",
    "/kejs/lida/": "Кейс lida-ai.ru",
    "/kontakty/": "Контакты",
    "/obnovleniya/": "Радар поиска",
    "/oferta/": "Оферта",
    "/otrasli/": "Отрасли",
    "/prodvizhenie-avtoservisa/": "Продвижение автосервиса",
    "/prodvizhenie-b2b/": "Продвижение B2B",
    "/prodvizhenie-fitnes-kluba/": "Продвижение фитнес-клуба",
    "/prodvizhenie-internet-magazina/": "Продвижение интернет-магазина",
    "/prodvizhenie-inzhenernyh-sistem/": "Продвижение инженерных систем",
    "/prodvizhenie-it-kompanii/": "Продвижение IT-компании",
    "/prodvizhenie-logisticheskoy-kompanii/": "Продвижение логистической компании",
    "/prodvizhenie-mebeli-na-zakaz/": "Продвижение мебели на заказ",
    "/prodvizhenie-nedvizhimosti/": "Продвижение недвижимости",
    "/prodvizhenie-oborudovaniya/": "Продвижение оборудования",
    "/prodvizhenie-okon-i-dverey/": "Продвижение окон и дверей",
    "/prodvizhenie-onlayn-shkoly/": "Продвижение онлайн-школы и учебного центра",
    "/prodvizhenie-optovoy-kompanii/": "Продвижение оптовой компании",
    "/prodvizhenie-otelya/": "Продвижение отеля",
    "/prodvizhenie-proizvoditelya/": "Продвижение производителя",
    "/prodvizhenie-promyshlennyh-uslug/": "Продвижение промышленных услуг",
    "/prodvizhenie-restorana/": "Продвижение ресторана",
    "/prodvizhenie-salona-krasoty/": "Продвижение салона красоты",
    "/prodvizhenie-sayta-kliniki/": "Продвижение сайта клиники",
    "/prodvizhenie-stomatologii/": "Продвижение стоматологии",
    "/prodvizhenie-stroitelnogo-sayta/": "Продвижение строительного сайта",
    "/prodvizhenie-v-neyrosetyah/": "Продвижение в нейросетях",
    "/prodvizhenie-yuridicheskih-uslug/": "Продвижение юридических и бухгалтерских услуг",
    "/seo-pod-klyuch/": "SEO под ключ",
    "/stati-dlya-sayta/": "Статьи для сайта",
}


def clean(value) -> str | None:
    """Путь страницы или None. Любой другой тип, параметры, заглавные буквы и чужой адрес не проходят."""
    return value if isinstance(value, str) and len(value) <= PATH_MAX and PATH.fullmatch(value) else None


def kept(version: str | None) -> bool:
    """Можно ли оставить страницу в заявке с этой версией согласия."""
    return PAGE_SINCE <= (version or "") < "3"  # версия это дата ГГГГ-ММ-ДД, служебные слова сюда не попадают


def name(path: str | None) -> str | None:
    """Словами для «Продаж». Страницу, которой нет в списке, называем адресом."""
    return path and NAMES.get(path, "страница " + path)
