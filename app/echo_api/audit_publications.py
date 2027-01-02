"""Публикации компании словами: вывод и таблица «сейчас и сколько добавим». Из них собраны файл для клиента
(audit_offer_pdf), полный отчет посетителя (audit_visitor_pdf) и блок на сайте (audit_service.view).

Числа собирает audit_activity. «Не узнали» здесь не ноль, и текст это говорит.
"""
from datetime import date

PER_MONTH = 30  # на площадке: тариф на 30 статей в месяц, одна в день, анонс каждой в каналы
UNKNOWN = "Не удалось узнать"
TARIFF = "Число указано для тарифа на %d статей в месяц: анонс каждой статьи выходит в каналы, которые вы подключите." % PER_MONTH
LATER = "Обсудим отдельно"  # сами туда пока не публикуем


def _num(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def _short(day: str) -> str:
    return date.fromisoformat(day).strftime("%d.%m.%Y")


def _least(n: int, whole) -> str:
    if whole:
        return _num(n)
    return "Не меньше %s" % _num(n) if n else "Не нашли"  # прочитали не все: ноль был бы выдумкой


def _silent(tg: dict, vk: dict) -> str:
    """Каналы, которые компания завела и забросила: по ним за 30 дней нет ни одной записи. Во ВКонтакте читаем записи
    только от имени сообщества: администратор мог писать от себя, поэтому «записей нет» без этих слов не говорим,
    а тишиной называем только стену, где нет свежих записей ни от кого (quiet)."""
    out = ["%s последняя запись%s была %s" % (name, whose, _short(x["last"])) if x["last"] else "%s записей%s нет" % (name, whose)
           for name, whose, x in (("в Telegram (@%s)" % tg.get("channel"), "", tg),
                                  ("во ВКонтакте (vk.com/%s)" % vk.get("name"), " от имени сообщества", vk)) if x.get("status") == "ok" and x["whole"] and not x["d30"] and x.get("quiet", x is not vk)]
    return ", ".join(out)


def _lost(tg: dict, vk: dict) -> str:
    """Каналы, про которые ничего не узнали: не ответили или ссылку на них не удалось проверить."""
    return " и ".join(name for name, x in (("Telegram", tg), ("ВКонтакте", vk)) if x.get("status") in ("no_data", "unread", "no_key"))


def _vk_now(vk: dict, link: bool | None) -> str:
    if vk.get("status") != "ok":
        return {"closed": "vk.com/%s: записи закрыты" % vk.get("name"), "deleted": "vk.com/%s: сообщество удалено или заблокировано" % vk.get("name"),
                "not_group": "Ссылка есть, сообщества по ней не нашли"}.get(
            vk.get("status", ""), UNKNOWN if link is None else "Ссылка есть, записи не считали" if link else "На главной не нашли")
    said = _least(vk["d30"], vk["whole"]) if vk["d30"] or not vk["whole"] else "Нет"
    people = "" if vk.get("members") is None else ". Подписчиков: %s" % _num(vk["members"])
    return "vk.com/%s, записей от имени сообщества: " % vk["name"] + said[0].lower() + said[1:] + (", последняя %s" % _short(vk["last"]) if vk["last"] else "") + people


def _verdict(a: dict | None, tg: dict, vk: dict, contact: str = "Ответьте тому, кто прислал отчет, посмотрим вместе.",
             cut: bool = False) -> tuple[str, str]:
    """cut: статей с датой не нашли, а сайт прочитали не весь (audit_activity.collect, site_cut)."""
    unread = "Прочитали не все страницы сайта, статьи могли остаться среди непрочитанных. " if cut else ""
    silent = _silent(tg, vk)
    if silent:
        alive = [name for name, x in (("статьи на сайте", a), ("Telegram", tg), ("ВКонтакте", vk))
                 if x and x.get("status", "ok") == "ok" and x["d30"]]
        works = " Остальное обновляется: %s." % ", ".join(alive) if alive else ""
        return ("Площадки у вас есть, но не все работают", "%s. Покупатель заходит туда проверить компанию и видит тишину.%s "
                "В тарифе на %d статей в месяц анонс каждой статьи сам выходит в Telegram и ВКонтакте." % (
                    silent[0].upper() + silent[1:], works, PER_MONTH))
    known = [x["d30"] for x in (a, *(y for y in (tg, vk) if y.get("status") == "ok")) if x is not None]
    lost = _lost(tg, vk)
    if not known and lost:
        return ("Публикации посчитать не удалось", "Статей с датой на сайте мы не нашли, а %s проверить не удалось. Поэтому не "
                "говорим, что публикаций нет или мало. %s%s" % (lost, unread, contact))
    if not known:
        return ("Ваших публикаций мы не увидели", "Ни дат статей на сайте, ни открытых постов найти не удалось. Возможно, вы "
                "пишете там, куда мы не заглянули. %s%s" % (unread, contact))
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
        # обход сайта оборван, и свежие статьи могли остаться непрочитанными (read_all: не могли)
        part = cut if a is None else not (a["whole"] or a.get("read_all"))
        return ("Мы увидели не все ваши публикации" if lost or part else "Мы нашли немного ваших публикаций",
                "%s%sПосты %s мы не считали. Поиск и нейросети отвечают покупателям по тем материалам, которые "
                "смогли найти. Чем меньше ваших ответов на вопросы покупателей, тем меньше у них поводов назвать вас." % (
                    "" if not part else "Мы прочитали не все страницы сайта, свежих статей может быть больше. " if a else
                    "Мы прочитали не все страницы сайта. Статей с датой не увидели, но они могли остаться среди непрочитанных. ",
                    "%s проверить не удалось, публикаций может быть больше. " % lost if lost else "",
                    "в Дзене и Threads" if vk.get("status") == "ok" or "ВКонтакте" in lost else "во ВКонтакте, Дзене и Threads"))
    return ("Вы рассказываете о себе, это можно усилить", "Публикации у вас выходят. Следующий шаг: чтобы каждая отвечала на вопрос, который "
            "покупатель задает перед покупкой, и чтобы ее находили поиск и нейросети.")


def places(activity: dict | None) -> list[tuple[str, str, str]]:
    """(площадка, сейчас за 30 дней, сколько добавим). Показаны все площадки, и те, которых не нашли."""
    seen = (activity or {}).get("platforms") or {}
    a, tg, vk = _parts(activity)
    now_site = _least(a["d30"], a["whole"] and a["d30"]) if a else UNKNOWN
    now_tg = {"ok": _least(tg.get("d30", 0), tg.get("whole", True)), "none": "Ссылки на канал на главной нет",
              "closed": "Открытых постов нет"}.get(tg["status"], UNKNOWN)
    dzen, threads = (UNKNOWN if seen.get(k) is None else "Ссылка есть" if seen[k] else "На главной не нашли" for k in ("dzen", "threads"))
    return [("Статьи с датой на сайте", now_site, "+%d статей" % PER_MONTH), ("Telegram-канал", now_tg, "+%d анонсов" % PER_MONTH),
            ("ВКонтакте", _vk_now(vk, seen.get("vk")), "+%d анонсов" % PER_MONTH), ("Дзен", dzen, LATER), ("Threads", threads, LATER)]


def _parts(activity: dict | None) -> tuple[dict | None, dict, dict]:
    got = activity or {}
    return got.get("articles"), got.get("telegram") or {"status": "unread"}, got.get("vk") or {"status": "unread"}


def seen(result: dict | None, site_status: str | None) -> dict | None:
    """Публикации из результата проверки, если их было где искать. Сайт не открылся, или страницы не обошли и каналы не
    ответили: None, иначе отчет сказал бы «публикаций не увидели» о том, чего не смотрели."""
    got = (result or {}).get("activity")
    if site_status != "ok" or not isinstance(got, dict):
        return None
    walked = ((result or {}).get("pages") or {}).get("status") == "ok"
    return got if walked or any((got.get(k) or {}).get("status") == "ok" for k in ("telegram", "vk")) else None


def brief(activity, unlocked: bool) -> dict | None:
    """Блок отчета посетителя: вывод виден всем, таблица площадок после контакта. None: публикации не считали."""
    if not isinstance(activity, dict):
        return None
    title, text = _verdict(*_parts(activity), cut=activity.get("site_cut") is True, contact="Посмотрим вместе, когда свяжемся с вами." if unlocked else "Оставьте контакт, посмотрим вместе.")
    return {"title": title, "text": text,
            "places": [{"name": a, "now": b, "add": c} for a, b, c in places(activity)] if unlocked else None,
            "note": TARIFF if unlocked else None}
