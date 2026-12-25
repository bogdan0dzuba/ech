"""PDF для потенциального клиента: сколько компания рассказывает о себе и что изменится с Echo AI.

Просьба владельца и отдела продаж 25.12.2026: клиент покупает публикации и видимость, а не правку заголовков, поэтому
правки сайта здесь одной строкой, список целиком в audit_sales_pdf (передается, когда работа началась).

Честность прежняя: «не узнали» не ноль; вилка охвата это нынешние просмотры самого канала, умноженные на число постов,
и названа расчетом; охвата статей, мест в поиске и ответов нейросетей здесь нет, и отчет это говорит.
"""
import io
from datetime import date

from reportlab.lib.pagesizes import A4  # type: ignore[import-untyped]
from reportlab.platypus import (  # type: ignore[import-untyped]
    BaseDocTemplate,
    Frame,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
)

from echo_api import audit_sales_pdf as base
from echo_api.audit_sales_pdf import BODY, CELL, CELL_B, H1, H2, LABEL, LEAD, MARGIN, SMALL, WIDTH, _box, _t, _word

PER_MONTH = 30  # на площадке: тариф на 30 статей в месяц, одна в день, анонс каждой в каналы
UNKNOWN = "Не удалось узнать"
LATER = "Обсудим отдельно"  # сами туда пока не публикуем
ARTICLES = "Статей с датой на сайте за 3 месяца"  # статьи без даты не видны: ноль всегда «не нашли»
STEPS = (("Вопросы покупателей", "Собираем, о чем спрашивают в поиске и у нейросетей, и выбираем то, что приносит вам деньги."),
         ("Статьи на вашем сайте", "Каждая отвечает на один вопрос покупателя. Факты и цены только ваши."),
         ("Анонсы в каналах", "Каждая статья сама уходит в ваш Telegram-канал и сообщество ВКонтакте."),
         ("Замер", "Показываем, что вышло и что изменилось в поиске, с источником у каждого числа."))


def _num(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def _short(day: str) -> str:
    return date.fromisoformat(day).strftime("%d.%m.%Y")


def _least(n: int, whole) -> str:
    if whole:
        return _num(n)
    return "Не меньше %s" % _num(n) if n else "Не нашли"  # прочитали не все: ноль был бы выдумкой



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


def _silent(tg: dict, vk: dict) -> str:
    """Каналы, которые компания завела и забросила: по ним за 30 дней нет ни одной записи. Во ВКонтакте читаем записи
    только от имени сообщества: администратор мог писать от себя, поэтому «записей нет» без этих слов не говорим,
    а тишиной называем только стену, где нет свежих записей ни от кого (quiet)."""
    out = ["%s последняя запись%s была %s" % (name, whose, _short(x["last"])) if x["last"] else "%s записей%s нет" % (name, whose)
           for name, whose, x in (("в Telegram (@%s)" % tg.get("channel"), "", tg),
                                  ("во ВКонтакте (vk.com/%s)" % vk.get("name"), " от имени сообщества", vk)) if x.get("status") == "ok" and x["whole"] and not x["d30"] and x.get("quiet", x is not vk)]
    return ", ".join(out)


def _vk_now(vk: dict, link: bool | None) -> str:
    if vk.get("status") != "ok":
        return {"closed": "vk.com/%s: записи закрыты" % vk.get("name"), "deleted": "vk.com/%s: сообщество удалено или заблокировано" % vk.get("name"),
                "not_group": "Ссылка есть, сообщества по ней не нашли"}.get(
            vk.get("status", ""), UNKNOWN if link is None else "Ссылка есть, записи не считали" if link else "На главной не нашли")
    said = _least(vk["d30"], vk["whole"]) if vk["d30"] or not vk["whole"] else "Нет"
    people = "" if vk.get("members") is None else ". Подписчиков: %s" % _num(vk["members"])
    return "vk.com/%s, записей от имени сообщества: " % vk["name"] + said[0].lower() + said[1:] + (", последняя %s" % _short(vk["last"]) if vk["last"] else "") + people


def _verdict(a: dict | None, tg: dict, vk: dict) -> tuple[str, str]:
    silent = _silent(tg, vk)
    if silent:
        alive = [name for name, x in (("статьи на сайте", a), ("Telegram", tg), ("ВКонтакте", vk))
                 if x and x.get("status", "ok") == "ok" and x["d30"]]
        works = " Остальное обновляется: %s." % ", ".join(alive) if alive else ""
        return ("Площадки у вас есть, но не все работают", "%s. Покупатель заходит туда проверить компанию и видит тишину.%s "
                "В тарифе на %d статей в месяц анонс каждой статьи сам выходит в Telegram и ВКонтакте." % (
                    silent[0].upper() + silent[1:], works, PER_MONTH))
    known = [x["d30"] for x in (a, *(y for y in (tg, vk) if y.get("status") == "ok")) if x is not None]
    if not known:
        return ("Ваших публикаций мы не увидели", "Ни дат статей на сайте, ни открытых постов найти не удалось. Возможно, вы "
                "пишете там, куда мы не заглянули: ответьте тому, кто прислал отчет, посмотрим вместе.")
    channels = [(name, x) for name, x in (("в Telegram", tg), ("во ВКонтакте (vk.com/%s)" % vk.get("name"), vk))
                if x.get("status") == "ok" and x["d30"]]
    # обход оборван (100 страниц, время): свежие статьи могли остаться непрочитанными. Блог без дат: статей не видим.
    # В обоих случаях «мало» не говорим
    if a and (a["whole"] or a["d30"] and a.get("read_all")) and a["d30"] <= PER_MONTH // 3 and sum(x["d30"] for _name, x in channels) >= max(8, 3 * a["d30"]):
        found = [("записей %s" % name, _least(x["d30"], x["whole"])) for name, x in channels]
        found.append(("статей с датой на сайте", _least(a["d30"], a["whole"] and a["d30"])))
        return ("Каналы вы ведете, а свежих статей на сайте нашли мало",
                "За 30 дней %s. Канал читают в основном подписчики. Новый покупатель часто начинает с поиска или вопроса нейросети, и "
                "там нужны страницы вашего сайта. В тарифе на %d статей в месяц каждая статья дает и готовый анонс для канала." % (
                    ", ".join("%s: %s" % (name, n[0].lower() + n[1:]) for name, n in found), PER_MONTH))
    if sum(known) < 8:
        return ("Мы нашли немного ваших публикаций",
                "Посты %s мы не считали. Поиск и нейросети отвечают покупателям по тем материалам, которые "
                "смогли найти. Чем меньше ваших ответов на вопросы покупателей, тем меньше у них поводов назвать вас." % (
                    "в Дзене и Threads" if vk.get("status") == "ok" else "во ВКонтакте, Дзене и Threads"))
    return ("Вы рассказываете о себе, это можно усилить", "Публикации у вас выходят. Следующий шаг: чтобы каждая отвечала на вопрос, который "
            "покупатель задает перед покупкой, и чтобы ее находили поиск и нейросети.")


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
    now_site = _least(a["d30"], a["whole"] and a["d30"]) if a else UNKNOWN
    now_tg = {"ok": _least(tg.get("d30", 0), tg.get("whole", True)), "none": "Ссылки на канал на главной нет", "closed": "Открытых постов нет"}.get(tg["status"], UNKNOWN)
    seen = (activity or {}).get("platforms") or {}
    dzen, threads = (UNKNOWN if seen.get(k) is None else "Ссылка есть" if seen[k] else "На главной не нашли"
                         for k in ("dzen", "threads"))
    rows = [("Статьи с датой на сайте", now_site, "+%d статей" % PER_MONTH), ("Telegram-канал", now_tg, "+%d анонсов" % PER_MONTH),
            ("ВКонтакте", _vk_now(vk, seen.get("vk")), "+%d анонсов" % PER_MONTH),
            ("Дзен", dzen, LATER), ("Threads", threads, LATER)]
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
        ("Публикации", [
            Paragraph("Сколько сейчас и сколько добавим мы", H1),
            Paragraph("Слева то, что нашли сейчас. Справа то, что добавим мы к вашим публикациям.", LEAD),
            base._table(("Площадка", "Сейчас за 30 дней", "Echo AI добавит за 30 дней"),
                        [[Paragraph(_t(x), CELL_B), Paragraph(_t(y), CELL), base._tone(z, "ok") if z != LATER else Paragraph(z, SMALL)] for x, y, z in
                         [*rows, ("Всего", "", "+%d публикаций" % (PER_MONTH * sum(z != LATER for _x, _y, z in rows)))]], (0.3, 0.35, 0.35)),
            Spacer(1, 14), *_forecast(tg), Spacer(1, 6),
            Paragraph("Посещаемость чужого сайта снаружи не видна, поэтому охвата статей здесь нет: покажем его по вашей Метрике после "
                      "подключения. Число указано для тарифа на 30 статей в месяц: анонс каждой статьи выходит в каналы, которые вы подключите.", SMALL)]),
        ("Как мы поможем", [
            Paragraph("Берем это на себя", H1), Paragraph("От вас нужны доступы и ответы о ваших услугах и ценах.", LEAD),
            base._table(("Шаг", "Что вы получаете"), [[Paragraph("%d. %s" % (n, _t(x)), CELL_B), Paragraph(_t(y), CELL)]
                                                     for n, (x, y) in enumerate(STEPS, 1)], (0.32, 0.68)),
            Spacer(1, 12), _box([Paragraph("А что с самим сайтом?", H2), Paragraph(_t(_site(counts, checked)), BODY)]),
            Spacer(1, 12), _box([Paragraph("С чего начать", H2), Paragraph(
                "Ответьте тому, кто прислал отчет. Покажем первые темы для вашей компании и посчитаем стоимость.", BODY)]), Spacer(1, 10),
            Paragraph("Мест в поиске, трафика и упоминаний не обещаем: они зависят не только от нас. Обещаем понятный процесс и честный замер.", SMALL)])]
    story: list = []
    for n, (name, body) in enumerate(sections, 1):
        story += [*([PageBreak()] if n > 1 else []), Paragraph("%02d  /  %s" % (n, _t(name.upper())), LABEL), *body]
        if n < len(sections):
            story += [Spacer(1, 10), Paragraph(_t(source), SMALL)]
    out = io.BytesIO()
    doc = BaseDocTemplate(out, pagesize=A4, title="Диагностика %s" % host, author="Echo AI")
    frame = Frame(MARGIN, base.FOOT + 5 * base.mm, WIDTH, A4[1] - base.BAND - base.FOOT - 14 * base.mm, leftPadding=0, rightPadding=0,
                  topPadding=0, bottomPadding=0)
    doc.addPageTemplates([PageTemplate(frames=[frame], onPage=base._frame(host, base._day(checked_at)))])
    doc.build(story, canvasmaker=base._Numbered)
    return out.getvalue()
