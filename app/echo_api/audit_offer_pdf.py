"""PDF для потенциального клиента: сколько компания рассказывает о себе и что изменится с Echo AI.

Просьба владельца и отдела продаж 25.12.2026: клиент покупает публикации и видимость, а не правку заголовков, поэтому
правки сайта здесь одной строкой, список целиком в audit_sales_pdf (передается, когда работа началась).

Честность прежняя: «не узнали» не ноль; вилка охвата это нынешние просмотры самого канала, умноженные на число постов,
и названа расчетом; охвата статей, мест в поиске и ответов нейросетей здесь нет, и отчет это говорит.
"""
from reportlab.platypus import Paragraph, Spacer  # type: ignore[import-untyped]

from echo_api import audit_sales_pdf as base
from echo_api.audit_publications import LATER, PER_MONTH, _least, _num, _short, _verdict, places
from echo_api.audit_sales_pdf import BODY, CELL, CELL_B, H1, H2, LEAD, SMALL, _box, _t, _word

ARTICLES = "Статей с датой на сайте за 3 месяца"  # статьи без даты не видны: ноль всегда «не нашли»
STEPS = (("Вопросы покупателей", "Собираем, о чем спрашивают в поиске и у нейросетей, и выбираем то, что приносит вам деньги."),
         ("Статьи на вашем сайте", "Каждая отвечает на один вопрос покупателя. Факты и цены только ваши."),
         ("Анонсы в каналах", "Каждая статья сама уходит в ваш Telegram-канал и сообщество ВКонтакте."),
         ("Замер", "Показываем, что вышло и что изменилось в поиске, с источником у каждого числа."))


def _article_card(a: dict | None, checked: int) -> tuple[str, str, str]:
    if not a:
        return "Нет данных", ARTICLES, ("Прочитали %d %s, дат публикации не нашли" % (
            checked, _word(checked, "страницу", "страницы", "страниц")) if checked else "Страницы сайта прочитать не удалось")
    note = "Последняя: %s" % _short(a["last"])
    return _least(a["d90"], a["whole"] and a["d90"]), ARTICLES, note if a["whole"] else note + ". Среди %d проверенных страниц" % checked


def _channel_card(tg: dict, vk: dict) -> tuple[str, str, str]:
    """Telegram, а если его не прочитали, ВКонтакте: «нет данных» рядом с живым сообществом сбивает."""
    if tg.get("status") != "ok" and vk.get("status") == "ok" and vk["d30"]:
        return _least(vk["d30"], vk["whole"]), "Записей во ВКонтакте за 30 дней", "vk.com/%s, от имени сообщества" % vk["name"]
    name = "Постов в Telegram за 30 дней"
    if tg.get("status") == "ok":
        return _least(tg["d30"], tg["whole"]), name, "Канал @%s, последний пост: %s" % (tg["channel"], _short(tg["last"]))
    return "Нет данных", name, {"none": "На главной странице нет ссылки на канал",
                                "closed": "По ссылке с главной открытых постов нет",
                                "no_data": "Telegram не ответил"}.get(tg.get("status", ""), "Ссылку на канал проверить не удалось")


def _forecast(tg: dict) -> list:
    if tg.get("status") != "ok" or not tg.get("views"):
        return [Paragraph("Вилку охвата не считаем: свежих постов с открытыми просмотрами мало или не видно. Покажем настоящие числа после подключения.", SMALL)]
    low, high = tg["views"]
    month, usual = [("%s – %s" if low < high else "около %s") % ((x, y) if low < high else x) for x, y in (
        (_num(low * PER_MONTH), _num(high * PER_MONTH)), (_num(low), _num(high)))]
    return [_box([Paragraph("Какой охват это может дать в Telegram", H2),
                  Paragraph("%s просмотров в месяц" % month.capitalize(), base.BIG), Spacer(1, 5),
                  Paragraph("Обычный пост вашего канала за последние 3 месяца набирал %s просмотров. %d постов с таким же результатом дадут столько за месяц." % (
                      usual, PER_MONTH), BODY)]), Spacer(1, 10),
            Paragraph("Это расчет по вашим нынешним просмотрам, а не обещание.", SMALL)]


def table(activity: dict | None) -> list:
    """Раздел «Публикации»: сколько сейчас, сколько добавим, вилка охвата."""
    rows = places(activity)
    return [Paragraph("Сколько сейчас и сколько добавим мы", H1),
            Paragraph("Слева то, что нашли сейчас. Справа то, что добавим мы к вашим публикациям.", LEAD),
            base._table(("Площадка", "Сейчас за 30 дней", "Echo AI добавит за 30 дней"),
                        [[Paragraph(_t(x), CELL_B), Paragraph(_t(y), CELL), base._tone(z, "ok") if z != LATER else Paragraph(z, SMALL)] for x, y, z in
                         [*rows, ("Всего", "", "+%d публикаций" % (PER_MONTH * sum(z != LATER for _x, _y, z in rows)))]], (0.3, 0.35, 0.35)),
            Spacer(1, 14), *_forecast((activity or {}).get("telegram") or {}), Spacer(1, 6),
            Paragraph("Посещаемость чужого сайта снаружи не видна, поэтому охвата статей здесь нет: покажем его по вашей Метрике после "
                      "подключения. Число указано для тарифа на 30 статей в месяц: анонс каждой статьи выходит в каналы, которые вы подключите.", SMALL)]


def _site(counts: dict, checked: int) -> str:
    errors, warnings = counts.get("errors") or 0, counts.get("warnings") or 0
    if not checked:
        return "Страницы сайта проверить не удалось, посмотрим вместе в начале работы."
    if not errors + warnings:
        return "Сайт тоже проверили, %d %s: ошибок не нашли." % (checked, _word(checked, "страница", "страницы", "страниц"))
    return ("Сайт тоже проверили, %d %s: видов ошибок %d, предупреждений %d. Список с рекомендациями передаем клиентам в начале работы, "
            "править может ваш специалист." % (checked, _word(checked, "страница", "страницы", "страниц"), errors, warnings))


def render(host: str, checked_at: str | None, activity: dict | None, counts: dict, checked: int) -> bytes:
    """activity: audit_activity.collect или None; counts: audit_checks.summary()['counts']; checked: прочитано страниц."""
    base._fonts()
    a, tg = (activity or {}).get("articles"), (activity or {}).get("telegram") or {"status": "unread"}
    vk = (activity or {}).get("vk") or {"status": "unread"}
    head, text = _verdict(a, tg, vk)
    source = "Источник: открытые страницы сайта и каналов, %s. Статьи считаем по дате публикации на странице. Закрытые разделы и статистику мы не видим." % base._day(checked_at)
    sections = [
        ("Главный вывод", [
            Paragraph(_t(head), H1),
            Paragraph("Посмотрели на %s глазами покупателя: что вы публикуете на сайте и в каналах.%s" % (_t(host), base._valid(checked_at)), LEAD),
            base._cards([_article_card(a, checked), _channel_card(tg, vk)]),
            _box([Paragraph("Что это значит", H2), Paragraph(_t(text), BODY)]), Spacer(1, 12),
            _box([Paragraph("Видят ли вас нейросети", H2),
                  Paragraph("Мест в поиске и ответов нейросетей в этом файле нет. Их показывает подробный отчет: какие компании "
                            "советует нейросеть Яндекса на вопросы ваших покупателей, на каких вы местах в Яндексе и на какие темы у вас "
                            "нет статьи. Попросите его у того, кто прислал этот файл.", BODY)])]),
        ("Публикации", table(activity)),
        ("Как мы поможем", [
            Paragraph("Берем это на себя", H1), Paragraph("От вас нужны доступы и ответы о ваших услугах и ценах.", LEAD),
            base._table(("Шаг", "Что вы получаете"), [[Paragraph("%d. %s" % (n, _t(x)), CELL_B), Paragraph(_t(y), CELL)]
                                                     for n, (x, y) in enumerate(STEPS, 1)], (0.32, 0.68)),
            Spacer(1, 12), _box([Paragraph("А что с самим сайтом?", H2), Paragraph(_t(_site(counts, checked)), BODY)]),
            Spacer(1, 12), _box([Paragraph("С чего начать", H2), Paragraph(
                "Ответьте тому, кто прислал отчет. Покажем первые темы для вашей компании и посчитаем стоимость.", BODY)]), Spacer(1, 10),
            Paragraph("Мест в поиске, трафика и упоминаний не обещаем: они зависят не только от нас. Обещаем понятный процесс и честный замер.", SMALL)])]
    return base.document("Диагностика %s" % host, host, base._day(checked_at), sections, source, ("Как мы поможем",))
