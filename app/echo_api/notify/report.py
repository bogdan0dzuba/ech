"""Недельный отчет клиенту в Telegram (Issue #722, B5.9, docs/WEEKLY-REPORT.md, раздел 7.2, решение 722).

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
Чтение частей Google ограничено статусом `summary_google` (есть ли в кабинете что смотреть), ни одного числа оттуда.
"""
import hashlib
import logging
import uuid
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Optional
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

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
# причина «нет данных» простыми словами; код причины части отчета -> слова
WHY = {
    "days_missing": "не хватает данных за дни недели",
    "days_without_numbers": "в некоторых днях нет чисел",
    "no_numbers": "чисел нет",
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
    partial = source.get("status") == "partial" or reason in ("days_missing", "days_without_numbers")
    said = (["неполно"] if partial else []) + ([words] if words else [])
    return " (%s)" % ": ".join(said) if said else ""


def _change(item: Optional[dict]) -> str:
    """Число недели и сравнение с прошлой по правилам чтения (процент только при достаточной основе)."""
    if not item or item.get("now") is None:
        return ""
    now, before = _num(item["now"]), item.get("before")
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


def render(parts: dict, week: date, data_as_of: Optional[date] = None) -> Optional[str]:
    """Текст отчета недели или None, если сказать нечего (ни одного числа Яндекса и Метрики). parts: части отчета
    {имя: {status, body}}; читаются header, summary_yandex, articles, article_review и статус summary_google (в
    Telegram только строка «Google: в кабинете»)."""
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
    lines.append("Числа прошлой недели пересчитаны и могут отличаться от прошлого отчета%s." % (
        ", данные на %s" % data_as_of.strftime("%d.%m.%Y") if data_as_of else ""))
    lines.append(FOOTER)
    text = "\n".join(lines)
    if tg_len(text) > TEXT_LIMIT:  # при нынешнем составе недостижимо; длинный текст не уходит обрезанным
        return None
    return text


# ---------- очередь ----------

def weekly() -> tuple:
    """Чат, в который недельный отчет приходит сам: работает, не на паузе, согласие на этот вид есть, вход у человека
    в личном чате не отключен."""
    return (NotifyChat.status == "active", NotifyChat.paused_at.is_(None), NotifyChat.consent_at.is_not(None),
            NotifyChat.kinds.contains([KIND]), sql_text(link.person_allowed()))


def enqueue(db: Session, client_id, week: date, parts: dict, built_at: datetime, now: datetime,
            data_as_of: Optional[date] = None) -> Counter:
    """Строки очереди для чатов клиента с видом weekly_report. Вызывается при сборке недели в свой срок (не пересборка,
    не `late`) внутри транзакции сборки: части и строки очереди либо появляются вместе, либо нет. Чат, подключенный
    или давший согласие после сборки, этой недели не получает. Повтор вызова строк не дублирует (UNIQUE)."""
    counts: Counter = Counter()
    expires = built_at + EXPIRES_AFTER
    if expires <= now:
        counts["queue_expired"] += 1
        return counts
    chats = db.scalars(select(NotifyChat).where(NotifyChat.client_id == client_id, *weekly())
        .order_by(NotifyChat.linked_at, NotifyChat.id)).all()
    if not chats:
        return counts
    text = render(parts, week, data_as_of)
    body = text or ""
    for chat in chats:
        made = db.execute(pg_insert(NotifyReportMessage).values(
            id=uuid.uuid4(), client_id=client_id, chat_id=chat.id, week_start=week, text=body,
            text_sha256=hashlib.sha256(body.encode("utf-8")).hexdigest(),
            status="skipped" if text is None else "pending", attempts=0, not_before=first_send(now),
            expires_at=expires, error="no_numbers" if text is None else None, created_at=now)
            .on_conflict_do_nothing(constraint="uq_notify_report_week").returning(NotifyReportMessage.id)).first()
        if made is not None:
            counts["queue_skipped" if text is None else "queued"] += 1
    return counts
