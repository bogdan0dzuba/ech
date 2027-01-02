"""Отчеты клиенту в Telegram: за неделю, за месяц и пример.

Недельный (Issue #722, B5.9, docs/WEEKLY-REPORT.md, раздел 7.2, решение 722).

Текст собирается из частей отчета недели (weekly_report.build_parts) в момент сборки недели в свой срок и кладется
в очередь `notify_report_message` для каждого чата клиента, у которого выбран вид `weekly_report` (галочка это
согласие, по умолчанию выключена). Отправляет тот же прогон `notify run` (sender.Runner), в окне 10:00-20:00 по
Москве; строка живет 48 часов от сборки, затем `expired`. Один чат и неделя дают одно сообщение (UNIQUE), пересборка
недели сообщения не повторяет.

Правила текста (те же, что у отчета):
1. числа подписаны «весь сайт»; «наши статьи» только из частей «Статьи Echo AI» и «Разбор статей» (без Google);
2. процент только при прошлой неделе не меньше MIN_BASE (решает weekly_report._change, здесь только чтение pct), иначе
   «было N, стало M»;
3. «нет данных» словами вместо числа, неполный источник помечен «неполно»; числа без всех 7 дней нет (так собрана
   часть отчета);
4. «с начала работы», позиция, запросы, адреса страниц, имена, контакты и находки `team` в Telegram не уходят;
5. числа Google в Telegram не отправляются (решение 1507: политика конфиденциальности этого не допускает,
   #483): текст читает только части без флага `google`, о Google в нем строка «Google: в кабинете».
Уходит таблицей (`table_of`, sendRichMessage), а если Telegram ее не принял, текстом (`render`): смысл один.
Месячный (docs/MONTHLY-REPORT.md) подчинен тем же правилам; пример это те же функции на вымышленных числах.
Последней перед отпиской идет ссылка на страницу этой недели в кабинете (`week_url`): в ней номер проекта, поэтому у
двух сайтов в одном чате ссылки разные. Права проверяет кабинет, в группе ее видят и люди без доступа.
Чтение частей Google ограничено статусом `summary_google` (есть ли в кабинете что смотреть), ни одного числа оттуда.
"""
import hashlib
import logging
import uuid
from collections import Counter
from datetime import date, datetime, timedelta
from typing import NamedTuple, Optional
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import select, update
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from echo_api import tg_format
from echo_api.config import get_settings
from echo_api.models import NotifyChat, NotifyReportMessage
from echo_api.notify import link
from echo_api.notify.digest import FOOTER, TEXT_LIMIT, clean
from echo_api.telegram_publisher import tg_len

log = logging.getLogger("echo_api.notify.report")

KIND = link.REPORT_KIND  # вид чата: согласие на текст отчета
MSK = ZoneInfo("Europe/Moscow")
WINDOW_FROM, WINDOW_TO = 10, 20  # часы по Москве: ночью и вечером не пишем
EXPIRES_AFTER = timedelta(hours=48)  # не отправлено за это время: отменяется (expired)
UNAVAILABLE = "нет данных"
FIRST = "Это первый недельный отчет"  # пересчитывать и сравнивать с прошлым отчетом нечего
# причина «нет данных» простыми словами; код причины части отчета -> слова
WHY = {
    "days_missing": "не хватает данных за дни недели",
    "days_without_numbers": "в некоторых днях нет чисел",
    "no_numbers": "чисел нет",
    "leads_partial": "посчитаны не за все дни недели",
    "not_connected": "источник не подключен",
    "needs_action": "источник требует действия в кабинете",
    "host_not_selected": "сайт не выбран в кабинете",
    "counter_not_selected": "счетчик не выбран в кабинете",
    "site_missing": "сайт не указан в кабинете",
    "no_articles": "к концу недели статей еще не было",
    "not_collected_yet": "первый сбор еще не закончен",
    "range_not_final": "дни недели еще не окончательные",
    "action_required": "источник требует действия в кабинете",
    "error": "сбой чтения, повторим сами",
}


OPEN = "Подробно в кабинете, если у вас есть доступ к этому сайту"  # начало строки со ссылкой


def week_path(client_id, week: date) -> str:
    """Страница недели в кабинете. Проект в адресе: без него открылась бы та же неделя сайта, выбранного сейчас."""
    return "/analytics/weeks/%s?project=%s" % (week.isoformat(), client_id)


def week_url(client_id, week: date) -> Optional[str]:
    """Полный адрес страницы недели. Без https-адреса кабинета ссылки нет, как у кнопок (`tg_format.keyboard`)."""
    origin = get_settings().app_origin.rstrip("/")
    return origin + week_path(client_id, week) if origin.startswith("https://") else None


def in_window(moment: datetime) -> bool:
    """Сейчас можно отправлять отчет: с 10:00 до 20:00 по Москве."""
    return WINDOW_FROM <= moment.astimezone(MSK).hour < WINDOW_TO


def first_send(moment: datetime) -> datetime:
    """Самое раннее время отправки: сейчас, если окно открыто, иначе ближайшие 10:00 по Москве."""
    local = moment.astimezone(MSK)
    if local.hour < WINDOW_FROM:
        return local.replace(hour=WINDOW_FROM, minute=0, second=0, microsecond=0).astimezone(moment.tzinfo)
    if local.hour >= WINDOW_TO:
        nxt = (local + timedelta(days=1)).replace(hour=WINDOW_FROM, minute=0, second=0, microsecond=0)
        return nxt.astimezone(moment.tzinfo)
    return moment


# ---------- текст ----------

def _num(value) -> str:
    if isinstance(value, float) and not value.is_integer():
        return ("%.1f" % value).replace(".", ",")
    return "{:,}".format(int(value)).replace(",", " ")


def _pct(value: float) -> str:
    shown = round(abs(value), 1)
    if shown == 0:  # меньше 0,05 %: «+0 %» и «-0 %» ничего не говорят
        return "без изменений"
    return "%s%s %%" % ("+" if value > 0 else "-", ("%.1f" % shown).replace(".", ",").removesuffix(",0"))


def _why(source: dict) -> str:
    """Слова о том, почему числа нет; «неполно» у источника, который собран не целиком."""
    reason = source.get("reason")
    words = WHY.get(reason) or WHY.get(source.get("status") or "")
    if reason == "leads_partial":  # визиты той же Метрики полные, слово «неполно» о них было бы неверным
        return " (%s)" % words
    partial = source.get("status") == "partial" or reason in ("days_missing", "days_without_numbers")
    said = (["неполно"] if partial else []) + ([words] if words else [])
    return " (%s)" % ": ".join(said) if said else ""


# Метрика прячет адреса страниц, куда вошло мало людей: число статей это нижняя граница (Issue #1926)
UNNAMED = "часть страниц Метрика не называет, поэтому с прошлой неделей не сравниваем"


def _change(item: Optional[dict]) -> str:
    """Число недели и сравнение с прошлой по правилам чтения (процент только при достаточной основе)."""
    if not item or item.get("now") is None:
        return "%s, %s" % (UNAVAILABLE, UNNAMED) if (item or {}).get("reason") == "pages_unnamed" else ""
    now, before = _num(item["now"]), item.get("before")
    if item.get("reason") == "pages_unnamed":
        return "не меньше %s, %s" % (now, UNNAMED)
    if item.get("pct") is not None:
        return "%s, было %s, %s" % (now, _num(before), _pct(item["pct"]))
    reason = item.get("reason")
    if reason == "articles_started":
        return "%s, сравнивать не с чем: первые статьи вышли недавно" % now
    if reason == "articles_added":
        return "%s, было %s (за эти две недели вышли новые статьи, процент не считаем)" % (now, _num(before))
    if before is None or reason in ("no_data_previous", "no_data_week"):
        return "%s, за прошлую неделю нет данных" % now
    if reason == "small_base":
        return "%s, было %s (мало для процентов)" % (now, _num(before))
    if reason == "leads_not_comparable":
        return "%s, набор целей менялся, сравнения нет" % now
    return "%s, было %s" % (now, _num(before))


def _source_lines(source: Optional[dict], metrics: tuple, title: str) -> list[str]:
    """Строки одного источника: по числу на показатель или одна строка «нет данных» с причиной."""
    if source is None:
        return ["%s: %s" % (title, UNAVAILABLE)]
    week = source.get("week")
    if week is None:  # источник закрыт (не подключен, не выбран): чисел нет вообще
        return ["%s: %s%s" % (title, UNAVAILABLE, _why(source))]
    out = []
    for key, label in metrics:
        if key == "leads" and source.get("leads") == "not_chosen":
            out.append("%s: цели для заявок не отмечены в кабинете" % label)
            continue
        item = (source.get("changes") or {}).get(key)
        value = (week.get("values") or {}).get(key)
        if value is None:
            out.append("%s: %s%s" % (label, UNAVAILABLE, _why(source)))
        else:
            out.append("%s: %s" % (label, _change(item) or _num(value)))
    return out


def _source(parts: dict, part: str, key: str) -> Optional[dict]:
    body = ((parts.get(part) or {}).get("body")) or {}
    return next((s for s in body.get("sources") or [] if s.get("key") == key), None)


# вывод правил по статье -> слова сводки, в порядке строки
REVIEW_WORDS = (("technical", "нужна техническая проверка"), ("recommendation", "есть что уточнить"),
                ("observe", "наблюдаем"), ("keep", "оставляем как есть"), ("no_data", "нет данных"))


def _article_lines(art: dict, review: dict) -> list[str]:
    """Что дали наши статьи за неделю (Метрика) и сколько статей с каким выводом разбора. Нет статей: нет строк."""
    if not art.get("published_total"):
        return []
    got = art.get("contribution") or {}
    label = "Визиты из поиска на наши статьи (Метрика)"
    said = _change((got.get("changes") or {}).get("visits"))
    if ", было " in said:  # рост может дать сам выход новой статьи: нашим результатом сравнение не называем
        said += ", без контрольного сравнения"
    out = ["%s: %s" % (label, said) if got.get("status") == "ok" else "%s: %s%s" % (label, UNAVAILABLE, _why(got))]
    counts = review.get("counts") or {}
    said = ["%s %s" % (words, _num(counts[key])) for key, words in REVIEW_WORDS if counts.get(key)]
    if said:
        out.append("Разбор статей: %s" % ", ".join(said))
    return out


def site_host(url: Optional[str]) -> str:
    raw = (url or "").strip()
    host = urlsplit(raw if "//" in raw else "//" + raw).hostname if raw else None
    return clean(host or "", 100)


def _has_numbers(*sources: Optional[dict]) -> bool:
    for src in sources:
        values = (((src or {}).get("week")) or {}).get("values") or {}
        if any(values.get(k) is not None for k in ("impressions", "clicks", "visits_no_robots", "leads")):
            return True
    return False


def render(parts: dict, week: date, data_as_of: Optional[date] = None, url: Optional[str] = None) -> Optional[str]:
    """Текст отчета недели или None, если сказать нечего (ни одного числа Яндекса и Метрики). parts: части отчета
    {имя: {status, body}}; читаются header, summary_yandex, articles, article_review и статус summary_google (в
    Telegram только строка «Google: в кабинете»). url: страница недели (`week_url`)."""
    search, goals = _source(parts, "summary_yandex", "search"), _source(parts, "summary_yandex", "goals")
    if not _has_numbers(search, goals):
        return None
    end = week + timedelta(days=6)
    head = (parts.get("header") or {}).get("body") or {}
    lines = ["Echo AI: отчет за неделю с %s по %s" % (week.strftime("%d.%m"), end.strftime("%d.%m.%Y"))]
    host = site_host(head.get("site"))
    if host:
        lines.append("Сайт: %s" % host)
    lines.append("Числа по всему сайту, не только по нашим статьям.")
    lines += _source_lines(search, (("impressions", "Показы в поиске Яндекса"), ("clicks", "Клики из поиска Яндекса")),
                           "Яндекс, показы и клики")
    lines += _source_lines(goals, (("visits_no_robots", "Визиты без роботов (Метрика)"),
                                   ("leads", "Заявки по отмеченным целям (Метрика)")), "Метрика, визиты и заявки")
    art = ((parts.get("articles") or {}).get("body")) or {}
    if art.get("published_total") is not None:
        lines.append("Наши статьи Echo AI: вышло за неделю %s, всего %s" % (
            _num(art.get("published_week") or 0), _num(art["published_total"])))
        lines += _article_lines(art, ((parts.get("article_review") or {}).get("body")) or {})
    if (parts.get("summary_google") or {}).get("status") in ("ok", "partial"):
        lines.append("Google: в кабинете")
    lines.append("%s%s." % (
        FIRST if head.get("first") else "Числа прошлой недели пересчитаны и могут отличаться от прошлого отчета",
        ", данные на %s" % data_as_of.strftime("%d.%m.%Y") if data_as_of else ""))
    if url:
        lines.append("%s: %s" % (OPEN, url))
    lines.append(FOOTER)
    text = "\n".join(lines)
    if tg_len(text) > TEXT_LIMIT:  # при нынешнем составе недостижимо; длинный текст не уходит обрезанным
        return None
    return text


# ---------- таблица ----------

class Row(NamedTuple):
    """Строка таблицы. note: почему нет числа или сравнения, словами под таблицей."""
    label: str
    now: str
    before: str = "-"
    change: str = "-"
    note: str = ""


METRICS = {"search": (("impressions", "Показы в Яндексе"), ("clicks", "Клики из Яндекса")),
           "goals": (("visits_no_robots", "Визиты без роботов"), ("leads", "Заявки"))}
ARTICLE_VISITS = "Визиты на наши статьи"


def _cells(label: str, item: Optional[dict], value=None) -> Row:
    """То же правило сравнения, что у `_change`, по ячейкам."""
    if not item or item.get("now") is None:
        return Row(label, UNAVAILABLE if value is None else _num(value),
                   note=UNNAMED if (item or {}).get("reason") == "pages_unnamed" else "")
    now, before, reason = _num(item["now"]), item.get("before"), item.get("reason")
    if item.get("pct") is not None:
        return Row(label, now, _num(before), _pct(item["pct"]))
    if reason == "pages_unnamed":
        return Row(label, "не меньше %s" % now, note=UNNAMED)
    if reason == "articles_started":
        return Row(label, now, note="сравнивать не с чем, первые статьи вышли недавно")
    if before is None or reason in ("no_data_previous", "no_data_week", "no_data_month", "leads_not_comparable"):
        return Row(label, now, note="набор целей менялся, сравнения нет" if reason == "leads_not_comparable"
                   else "за прошлый период нет данных")
    if reason == "small_base":
        return Row(label, now, _num(before), note="мало данных для процентов")
    if reason == "articles_added":
        return Row(label, now, _num(before), note="вышли новые статьи, процент не считаем")
    return Row(label, now, _num(before))


def _source_rows(source: Optional[dict], key: str) -> list[Row]:
    week = (source or {}).get("week")
    out = []
    for metric, label in METRICS[key]:
        value = ((week or {}).get("values") or {}).get(metric)
        if metric == "leads" and (source or {}).get("leads") == "not_chosen":
            out.append(Row(label, UNAVAILABLE, note="цели не отмечены в кабинете"))
        elif value is None:
            out.append(Row(label, UNAVAILABLE, note=_why(source or {}).strip(" ()")))
        else:
            out.append(_cells(label, ((source or {}).get("changes") or {}).get(metric), value))
    return out


def _html(title: str, host: str, column: str, rows: list[Row], facts: list, notes: list[str],
          url: Optional[str] = None) -> str:
    esc = tg_format.esc
    out = ["<h3>%s</h3>" % esc(title)]
    if host:
        out.append("<p>Сайт: <b>%s</b></p>" % esc(host))
    out.append(tg_format.table(["Показатель", column, "Было", "Изменение"],
                               [[r.label, r.now, r.before, r.change] for r in rows]))
    if facts:
        out.append(tg_format.table(["Наши статьи", "Число"], facts))
    said: dict[str, list[str]] = {}
    for r in rows:
        if r.note:
            said.setdefault(r.note, []).append(r.label)
    out += ["<p>%s: %s.</p>" % (esc(", ".join(labels)), esc(note)) for note, labels in said.items()]
    out += ["<p>%s</p>" % esc(n) for n in notes]
    if url:
        out.append('<p><a href="%s">Открыть отчет в кабинете</a>, если у вас есть доступ к этому сайту.</p>' % esc(url))
    return "".join(out) + "<footer>%s</footer>" % esc(FOOTER)


def _google(parts: dict) -> bool:
    return (parts.get("summary_google") or {}).get("status") in ("ok", "partial")


def table_of(parts: dict, week: date, data_as_of: Optional[date] = None, sample: bool = False,
             url: Optional[str] = None) -> Optional[str]:
    """Отчет недели таблицей или None, если сказать нечего (как `render`)."""
    search, goals = _source(parts, "summary_yandex", "search"), _source(parts, "summary_yandex", "goals")
    if not _has_numbers(search, goals):
        return None
    rows = _source_rows(search, "search") + _source_rows(goals, "goals")
    art = ((parts.get("articles") or {}).get("body")) or {}
    facts: list = []
    if art.get("published_total") is not None:
        facts = [["Вышло за неделю", _num(art.get("published_week") or 0)],
                 ["Вышло всего", _num(art["published_total"])]]
    if art.get("published_total"):
        got = art.get("contribution") or {}
        if got.get("status") == "ok":
            row = _cells(ARTICLE_VISITS, (got.get("changes") or {}).get("visits"))
            # рост может дать сам выход новой статьи: нашим результатом сравнение не называем
            rows.append(row._replace(note=row.note or "без контрольного сравнения") if row.before != "-" else row)
        else:
            rows.append(Row(ARTICLE_VISITS, UNAVAILABLE, note=_why(got).strip(" ()")))
        counts = ((parts.get("article_review") or {}).get("body") or {}).get("counts") or {}
        facts += [["Разбор: %s" % words, _num(counts[key])] for key, words in REVIEW_WORDS if counts.get(key)]
    notes = ["Числа по всему сайту, не только по нашим статьям. Визиты и заявки: Метрика.",
             "%s%s." % (
                 FIRST if _head(parts).get("first") else "Числа прошлой недели пересчитаны",
                 ", данные на %s" % data_as_of.strftime("%d.%m.%Y") if data_as_of else "")]
    if _google(parts):
        notes.append("Google: в кабинете.")
    end = week + timedelta(days=6)
    title = "Отчет за неделю %s - %s" % (week.strftime("%d.%m"), end.strftime("%d.%m.%Y"))
    return _html(SAMPLE % title if sample else title, site_host(_head(parts).get("site")), "За неделю", rows, facts,
                 [SAMPLE_NOTE, *notes[:1]] if sample else notes, url)


def _head(parts: dict) -> dict:
    return (parts.get("header") or {}).get("body") or {}


# ---------- месяц ----------

MONTHS = ("январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь", "ноябрь",
          "декабрь")
CHANNELS = (("site", "На сайте"), ("tg", "В Telegram"), ("vk", "ВКонтакте"), ("threads", "В Threads"),
            ("ok", "В Одноклассниках"), ("max", "В MAX"), ("dzen", "В Дзене"))
SAMPLE = "Пример. %s"
SAMPLE_NOTE = "Это пример: числа вымышленные, настоящие придут в таком же виде."


def month(parts: dict, start: date, data_as_of: Optional[date] = None, sample: bool = False
          ) -> Optional[tuple[str, str]]:
    """(текст, таблица) месячного отчета или None: нет ни одного числа и ни одного вышедшего материала."""
    def source(key: str) -> Optional[dict]:
        found = _source(parts, "summary_yandex", key)
        return found and dict(found, week=found.get("current"))

    search, goals = source("search"), source("goals")
    counts = ((parts.get("materials") or {}).get("body") or {}).get("counts") or {}
    if not _has_numbers(search, goals) and not counts:
        return None
    rows = [r._replace(note=r.note.replace("недели", "месяца"))
            for r in _source_rows(search, "search") + _source_rows(goals, "goals")]
    facts = [[words, _num(counts[key])] for key, words in CHANNELS if counts.get(key)] or [["Вышло за месяц", "0"]]
    title = "Отчет за %s %d" % (MONTHS[start.month - 1], start.year)
    title = SAMPLE % title if sample else title
    host = site_host(_head(parts).get("site"))
    notes = ["Числа по всему сайту, не только по нашим статьям. Визиты и заявки: Метрика. "
             "Процент посчитан по среднему за день."]
    if sample:
        notes.insert(0, SAMPLE_NOTE)
    else:
        notes.append("Числа прошлого месяца пересчитаны%s." % (
            ", данные на %s" % data_as_of.strftime("%d.%m.%Y") if data_as_of else ""))
        if _google(parts):
            notes.append("Google: в кабинете.")
        notes.append("Подробно: в кабинете, «Аналитика», «Отчеты по месяцам».")
    plain = ["Echo AI: %s" % title] + (["Сайт: %s" % host] if host else [])
    plain += [_plain(r) for r in rows] + ["Наши статьи. %s: %s" % (a, b) for a, b in facts]
    return "\n".join([*plain, *notes, FOOTER]), _html(title, host, "За месяц", rows, facts, notes)


def _plain(r: Row) -> str:
    said = [r.now] + (["было %s" % r.before] if r.before != "-" else []) + ([r.change] if r.change != "-" else [])
    return "%s: %s%s" % (r.label, ", ".join(said), " (%s)" % r.note if r.note else "")


def _demo(metric: str, now: int, before: int, days: float = 1) -> dict:
    """days: во сколько раз прошлый период длиннее, процент месяца считается по среднему за день."""
    return {metric: {"now": now, "before": before, "pct": round((now / before * days - 1) * 100, 1), "reason": None}}


def sample(period: str, host: Optional[str], today: date) -> tuple[str, str]:
    """(текст, таблица) примера с вымышленными числами: тем же кодом, что настоящий отчет."""
    monthly = period == "month_sample"
    scale = 4 if monthly else 1
    last = today.replace(day=1) - timedelta(days=1)  # последний день прошлого месяца
    days = (last.replace(day=1) - timedelta(days=1)).day / last.day if monthly else 1
    search = (_demo("impressions", 12480 * scale, 11020 * scale, days)
              | _demo("clicks", 386 * scale, 341 * scale, days))
    goals = (_demo("visits_no_robots", 612 * scale, 574 * scale, days)
             | _demo("leads", 14 * scale, 11 * scale, days))
    sources = [{"key": key, "status": "ok", "changes": changes,
                "current" if monthly else "week": {"values": {m: c["now"] for m, c in changes.items()}}}
               for key, changes in (("search", search), ("goals", goals))]
    parts: dict = {"header": {"body": {"site": host}}, "summary_yandex": {"body": {"sources": sources}}}
    if monthly:
        parts["materials"] = {"body": {"counts": {"site": 8, "tg": 8, "vk": 8}}}
        made = month(parts, last.replace(day=1), sample=True)
        assert made is not None  # числа вымышлены выше: сказать всегда есть что
        return made
    parts["articles"] = {"body": {"published_week": 2, "published_total": 14, "contribution": {
        "status": "ok", "changes": _demo("visits", 96, 71)}}}
    week = today - timedelta(days=today.weekday() + 7)
    text, table = render(parts, week), table_of(parts, week, sample=True)
    assert text is not None and table is not None
    return "%s\n%s" % (SAMPLE_NOTE, text), table


# ---------- очередь ----------

def _receives() -> tuple:
    return (NotifyChat.status == "active", NotifyChat.paused_at.is_(None), NotifyChat.consent_at.is_not(None),
            sql_text(link.person_allowed()))


def weekly(kind: str = KIND) -> tuple:
    """Чат, в который отчет этого вида приходит сам: работает, не на паузе, согласие на этот вид есть, вход у человека
    в личном чате не отключен."""
    return (*_receives(), NotifyChat.kinds.contains([kind]))


def listening() -> tuple:
    """То же, но хотя бы один вид отчета."""
    return (*_receives(), NotifyChat.kinds.overlap(list(link.REPORT_KINDS)))


def message(client_id, week: date, parts: dict, data_as_of: Optional[date]) -> tuple[Optional[str], Optional[str]]:
    """(текст, таблица) недели со ссылкой на ее страницу у этого клиента; (None, None): сказать нечего."""
    url = week_url(client_id, week)
    return render(parts, week, data_as_of, url), table_of(parts, week, data_as_of, url=url)


def enqueue(db: Session, client_id, week: date, parts: dict, built_at: datetime, now: datetime,
            data_as_of: Optional[date] = None, period: str = "week") -> Counter:
    """Строки очереди для чатов клиента с видом отчета этого периода; week: его первый день. Вызывается при сборке в
    свой срок (не пересборка, не `late`) внутри транзакции сборки: части и строки очереди либо появляются
    вместе, либо нет. Чат, подключенный
    или давший согласие после сборки, этой недели не получает. Повтор вызова строк не дублирует (UNIQUE)."""
    counts: Counter = Counter()
    expires = built_at + EXPIRES_AFTER
    if expires <= now:
        counts["queue_expired"] += 1
        return counts
    chats = db.scalars(select(NotifyChat).where(NotifyChat.client_id == client_id,
                                                *weekly(link.KIND_OF_PERIOD[period]))
        .order_by(NotifyChat.linked_at, NotifyChat.id)).all()
    if not chats:
        return counts
    if period == "month":
        text, table = month(parts, week, data_as_of) or (None, None)
    else:
        text, table = message(client_id, week, parts, data_as_of)
    body = text or ""
    for chat in chats:
        made = db.execute(pg_insert(NotifyReportMessage).values(
            id=uuid.uuid4(), client_id=client_id, chat_id=chat.id, period=period, week_start=week, text=body,
            rich=table,
            text_sha256=hashlib.sha256(body.encode("utf-8")).hexdigest(),
            status="skipped" if text is None else "pending", attempts=0, not_before=first_send(now),
            expires_at=expires, error="no_numbers" if text is None else None, created_at=now)
            .on_conflict_do_nothing(constraint="uq_notify_report_week").returning(NotifyReportMessage.id)).first()
        if made is not None:
            counts["queue_skipped" if text is None else "queued"] += 1
    return counts


def refresh(db: Session, client_id, week: date, parts: dict, data_as_of: Optional[date] = None) -> int:
    """Пересборка недели: текст, который еще ждет отправки, заменяется новым; сказать стало нечего: не отправляется.
    Отправленные и отправляемые строки не трогаются, новых нет. Возвращает число обновленных строк."""
    text, table = message(client_id, week, parts, data_as_of)
    values = ({"status": "skipped", "error": "no_numbers"} if text is None else
              {"text": text, "rich": table, "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()})
    return len(db.execute(update(NotifyReportMessage).where(
        NotifyReportMessage.client_id == client_id, NotifyReportMessage.period == "week",
        NotifyReportMessage.week_start == week, NotifyReportMessage.status == "pending").values(**values)
        .returning(NotifyReportMessage.id)).all())
