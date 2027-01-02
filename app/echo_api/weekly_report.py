"""Недельный отчет клиенту: ядро (Issue #719, B5.9, docs/WEEKLY-REPORT.md, решение 744).

Что это: сохраненный снимок одной календарной недели (понедельник-воскресенье по Москве) одного проекта из уже
собранных данных, без внешних вызовов и без ИИ. Хранение: weekly_report_part (строка на клиента, неделю и часть).

Правила (AGENTS.md, «Честность»; решения 110, 134, 148, 149, 163):
- число недели есть, только если у источника есть каждый из 7 дней (metric_days.aggregate); частичной суммы нет, число
  дней без данных показывается. Нет данных = null с причиной, не ноль; день без строки от сервиса между днями с
  числами это ноль сервиса (решение 805), пустые дни остаются только на краях истории;
- доля изменения только при прошлой неделе не меньше MIN_BASE, позиция только при 50 показах в обеих неделях; иначе
  «было N, стало M» и причина small_base;
- Яндекс и Google не складываются; все, что прочитало данные Google, хранится как часть Google (`*_google`, флаг google):
  ее стирает connections.erase_google_data, поддержка ее не видит;
- после сборки неделя не меняется; прошлая неделя для сравнения пересчитывается при каждой сборке; пересборка только
  командой `rebuild` с причиной в журнале платформы;
- в журнал и оповещения идут только коды и счетчики (в журнал slug, в оповещения адрес сайта и ссылка на клиента), значений нет.

Когда собирается неделя W (конец end = воскресенье): не раньше среды (end + 3 дня, окно сборщиков «сегодня минус 3
дня»); в среду-пятницу, когда ни один подключенный источник с числами по дням не отстал (sources_complete); в пятницу
(end + 5) с COLLECTED_BY часов, после последнего сбора, собирается и неполная неделя (у источника «неполно»); позже пятницы собранная неделя помечена late. Недели
без отчета за последние BACKFILL_WEEKS недель собираются при следующем запуске, более старые получают заглушку
«пропущено» (одно оповещение команде на запуск). Нижняя граница недель: SINCE и первая полная неделя после первого сбора проекта (самое
раннее fetched_at строк site_metric_history по Москве), а не по дням чисел: догрузка дает дни за месяцы до подключения.

Точки вызова одной идемпотентной `run`: первым шагом `python -m echo_api.notify run` (до проверки бота и вне замка
сводок) и запасным первым шагом token_health (на случай выключенного echo-notify.timer). Отправка в Telegram здесь не
живет (Issue #722). Ручной запуск: `python -m echo_api.weekly_report run | rebuild`.
"""
import argparse
import json
import logging
import sys
import time
from collections import Counter
from datetime import date, datetime, timedelta

from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from echo_api import (
    ai_panel_service,
    ai_probe_store,
    ai_results,
    alert_sites,
    alerts,
    article_review,
    crypto,
    job_health,
    lead_goals,
    search_updates,
    service_hold,
)
from echo_api import connections as conns
from echo_api import metric_days as md
from echo_api import service_package as pkgs
from echo_api import site_health as sh
from echo_api import traffic_sources as ts
from echo_api import weekly_signals as wsig
from echo_api.models import (
    AiBotCollector,
    AiBotVisit,
    Article,
    ArticleResult,
    ArticleSearchDay,
    Client,
    ClientBlog,
    Connection,
    PlatformAuditLog,
    Publication,
    Site,
    SiteMetricHistory,
    SiteTrafficDay,
    SiteTrafficState,
    WeeklyReportPart,
    WeeklySignal,
    YandexQaDay,
    now,
)
from echo_api.notify import report as notify_report

log = logging.getLogger("echo_api.weekly_report")

RULES_VERSION = 1
# первая неделя, которую отчет может покрыть: неделя включения функции (константа релиза, понедельник)
SINCE = date(2026, 12, 14)
READY_AFTER = 3  # дней после воскресенья: окно сборщиков «сегодня минус 3 дня», в среду в него входит воскресенье
WAIT_UNTIL = 5  # дней после воскресенья (пятница): неполную неделю собираем с пометкой «неполно»
# час по Москве, к которому утренний сбор чисел закончен: таймер 06:30, 50 клиентов обходятся за час и быстрее. Предел
# самой службы 8 ч 30 мин (решение 1782), при сотнях клиентов час надо сдвигать (Issue #1777)
COLLECTED_BY = 8
BACKFILL_WEEKS = 4  # недели без отчета старше этого числа получают заглушку «пропущено»
HISTORY_WEEKS = sh.HISTORY_DAYS // 7  # дальше срока хранения заглушки не создаем
# порог процентов: прошлая неделя не меньше этих значений, иначе «было N, стало M» (docs/WEEKLY-REPORT.md, 4.2)
MIN_BASE = {"clicks": 20, "impressions": 100, "visits": 20, "visits_no_robots": 20, "sessions": 20, "leads": 5}
MIN_POSITION_IMPRESSIONS = 50
PRIMARY = ("search", "goals")  # источники Яндекса с числами по дням
GOOGLE_SOURCES = md.GOOGLE_DAY  # google_search, google_genai, google_traffic
RARE = "google_genai"  # показы в ответах ИИ Google: у малых сайтов редки, тихие последние дни здесь норма
CLIENT_BUILDS = 8  # собранных недель за запуск на клиента
RUN_BUILDS = 40  # собранных недель за запуск всего
RUN_DEADLINE = 50  # секунд на запуск из notify run (таймер раз в 5 минут)
LOCK_NS = conns.REPORT_LOCK_NS  # advisory-блокировка сборки на клиента; ту же берет стирание Google (приемка 744, С1)
COHORTS = ("0-6", "7-13", "14-27", "28+", "unknown")
YOUNG_DAYS = 28  # статья младше этого возраста оценивается только когортой возраста

NOTES = {
    "recalculated": "Числа прошлой недели пересчитаны и могут отличаться от прошлого отчета: Яндекс и Метрика уточняют "
                    "прошлые дни.",
    "metrika": "Метрика: визиты без роботов; сумма заявок по источникам может быть меньше заявок «Здоровья сайта»; "
               "числа последних 7 дней Метрика еще может уточнить.",
    "young_articles": "Статьи младше 28 дней оцениваются только когортой возраста: рано судить по числам.",
    "robots_not_citation": "Визит робота нейросети это не цитирование и не рекомендация.",
    "updates": "На неделе были обновления поиска (список ниже). Падение мы не приписываем санкциям, рост не приписываем "
               "себе.",
    "incomplete": "У части источников не хватает дней недели: число такого источника не показано (нет данных).",
    "anonymized": "Google не включает анонимизированные запросы в сумму по запросам: итог сайта больше суммы строк.",
    "pacific": "Google считает дни Search Console по тихоокеанскому времени: расхождение с московскими сутками до суток.",
    "google_vs_metrika": "Клики Search Console не равны визитам Метрики из Google: расхождение больше чем вдвое, "
                         "сверяйте с Метрикой.",
}


class ReportError(ValueError):
    """Неверный запрос недели или клиента: маршрут и команда отвечают кодом."""


def _moment() -> datetime:
    return now()


def _today() -> date:
    return _moment().astimezone(sh.MSK).date()


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def _msk(value: datetime) -> date:
    return sh._aware(value).astimezone(sh.MSK).date()


_lock_key = conns.report_lock_key


# ---------- границы и состояние недель ----------

def first_collected(db: Session, client_id) -> date | None:
    """День первого сбора чисел проекта (самое раннее fetched_at строк site_metric_history по Москве); нет ни одной
    строки: None, проект «без источников». Нижняя граница и недель, и месяцев (echo_api.monthly_report).
    Строки Google не берутся (отключение Google стирает их и сдвинуло бы границу вперед), строки догрузки тоже
    (повторная догрузка заменяет их fetched_at, приемка 744, Ж5); если наблюдений нет, то по всем строкам."""
    # оперативные числа (grain fresh, решение 937) заменяются при каждом обновлении: днем первого сбора не считаются
    mine = (SiteMetricHistory.client_id == client_id) & (SiteMetricHistory.grain != "fresh")
    first = None
    for extra in ((SiteMetricHistory.source.notin_(GOOGLE_SOURCES), SiteMetricHistory.origin == "observed"),
                  (SiteMetricHistory.source.notin_(GOOGLE_SOURCES),), ()):
        first = db.scalar(select(func.min(SiteMetricHistory.fetched_at)).where(mine, *extra))
        if first is not None:
            break
    return None if first is None else _msk(first)


def first_week(db: Session, client_id) -> date | None:
    """Первая неделя, которую можно собирать у проекта: не раньше SINCE и начинающаяся не раньше дня первого сбора."""
    day = first_collected(db, client_id)
    if day is None:
        return None
    start = monday(day) if monday(day) == day else monday(day) + timedelta(days=7)
    return max(start, SINCE)


def last_complete_week(today: date) -> date:
    return monday(today) - timedelta(days=7)


def stored_weeks(db: Session, client_id, first: date, last: date) -> dict:
    """{понедельник: заголовок части header} недель first..last, у которых есть отчет."""
    rows = db.scalars(select(WeeklyReportPart).where(
        WeeklyReportPart.client_id == client_id, WeeklyReportPart.part == "header",
        WeeklyReportPart.week_start >= first, WeeklyReportPart.week_start <= last))
    return {r.week_start: r for r in rows}


def _connections(db: Session, client_id):
    conn = conns.get(db, client_id)
    try:
        with db.begin_nested():  # откат точки сохранения, а не транзакции: сборка держит блокировку и снимок
            gconn = conns.get(db, client_id, provider=conns.GOOGLE)
    except Exception:  # noqa: BLE001 - чтение подключения Google не должно ронять Яндекс; значения не пишем
        log.warning("недельный отчет: подключение Google не прочитано (%s)", sys.exc_info()[0].__name__)
        gconn = None
    return conn, gconn


def _open_sources(db: Session, client_id, site, conn, gconn) -> dict:
    """{источник: объект измерения} тех источников с числами по дням, у которых нет закрытия (подключены)."""
    out = {}
    for key in md.DAY_SOURCES:
        if sh.gate(key, site, conn, gconn if key in GOOGLE_SOURCES else None) is None:
            subject = sh.subject_of(key, site)
            if subject:
                out[key] = sh.norm_subject(subject)
    return out


def days_late(db: Session, client_id, key: str, subject: str, first: date, end: date, today: date) -> tuple[bool, dict]:
    """(отстал ли источник, его точки дней first..end). Отстал тот, у кого нет дня или день пуст, но сборщик его еще
    перечитает (metric_days.reread_days): один такой день убирает сумму всего периода. Правило недели и месяца
    (echo_api.monthly_report)."""
    # глубина та же, что у сборщика: перечитать ли пустой день, решают и дни вокруг периода
    until = today - timedelta(days=md.DAY_SOURCES[key])
    have = md.day_rows(db, client_id, key, subject, until - timedelta(days=md.DEPTH_DAYS - 1), until)
    tail, gaps = md.reread_days(have, until)
    rows = {d: r for d, r in have.items() if first <= d <= end}
    if key == RARE:  # последнего дня ждем, чтобы не обогнать идущий сбор
        return end not in rows or not gaps.isdisjoint(rows), rows
    return len(rows) < (end - first).days + 1 or not (tail | gaps).isdisjoint(rows), rows


def sources_complete(db: Session, client_id, end: date, today: date) -> tuple[bool, list]:
    """Дочитана ли неделя, которая кончается воскресеньем end, у каждого подключенного источника с числами по дням.
    Источник, который дал за неделю хоть одно число, ждем, пока он не отстает (days_late): иначе один еще не
    пришедший день навсегда убрал бы из отчета его число за неделю. Источник без чисел за всю неделю ждем только до
    точки за воскресенье (день «проверено, чисел нет» тоже точка). Возвращает (все есть, список отставших)."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    conn, gconn = _connections(db, client_id)
    missing = []
    for key, subject in _open_sources(db, client_id, site, conn, gconn).items():
        late, rows = days_late(db, client_id, key, subject, end - timedelta(days=6), end, today)
        if late if any(r.data for r in rows.values()) else end not in rows:
            missing.append(key)
    if "goals" in _open_sources(db, client_id, site, conn, gconn):
        # источники визитов пишет отдельный шаг сборщика Метрики (traffic_sources.refresh), он может не удаться при
        # целых днях goals; если сбор источников у проекта работал (есть строки) или его первый сбор не удался, без
        # воскресенья неделя ждет до пятницы
        subject = sh.subject_of("goals", site)
        mine = (SiteTrafficDay.client_id == client_id, SiteTrafficDay.subject == subject)
        if db.scalar(select(func.count()).select_from(SiteTrafficDay).where(*mine, SiteTrafficDay.bucket == "total",
                                                                            SiteTrafficDay.day == end)) == 0:
            state = db.get(SiteTrafficState, client_id)
            failed = state is not None and state.status == "error" and state.subject == subject
            if failed or db.scalar(select(func.count()).select_from(SiteTrafficDay).where(*mine)):
                missing.append("traffic")
    if not article_review.collected(db, client_id, end):
        missing.append("articles")
    return not missing, missing


def _overdue(end: date, today: date) -> bool:
    """Срок недели, которая кончается днем end, вышел: отставшие источники больше не ждем. В саму пятницу только с
    COLLECTED_BY часов: утренний сбор чисел этого дня еще мог не закончиться, а он для недели последний."""
    moment = _moment().astimezone(sh.MSK)
    if moment.date() == today and moment.hour < COLLECTED_BY:
        today -= timedelta(days=1)
    return (today - end).days >= WAIT_UNTIL


def plan_client(db: Session, client_id, today: date) -> dict:
    """Что делать с неделями проекта сегодня. {"first": первая неделя или None, "actions": [{week, action, reason,
    late}]}; action: build, stub, wait. Только чтение."""
    lo = first_week(db, client_id)
    last = last_complete_week(today)
    out = {"first": lo, "actions": []}
    if lo is None or lo > last:
        return out
    lo = max(lo, last - timedelta(days=7 * (HISTORY_WEEKS - 1)))
    have = stored_weeks(db, client_id, lo, last)
    recent_from = last - timedelta(days=7 * (BACKFILL_WEEKS - 1))
    week = lo
    while week <= last:
        if week not in have:
            if week < recent_from:
                out["actions"].append({"week": week, "action": "stub", "reason": "missed", "late": False})
            else:
                end = week + timedelta(days=6)
                age = (today - end).days
                complete, _ = sources_complete(db, client_id, end, today) if age >= READY_AFTER else (False, [])
                if age < READY_AFTER:
                    out["actions"].append({"week": week, "action": "wait", "reason": "no_data_yet", "late": False})
                elif complete or _overdue(end, today):
                    out["actions"].append({"week": week, "action": "build", "reason": "ok" if complete else "partial",
                                           "late": age > WAIT_UNTIL})
                else:
                    out["actions"].append({"week": week, "action": "wait", "reason": "sources_incomplete",
                                           "late": False})
        week += timedelta(days=7)
    return out


# ---------- сравнения ----------

def _change(metric: str, now_v, before) -> dict:
    out = {"now": now_v, "before": before, "delta": None, "pct": None, "reason": None}
    if now_v is None:
        out["reason"] = "no_data_week"
        return out
    if before is None:
        out["reason"] = "no_data_previous"
        return out
    out["delta"] = round(now_v - before, 2) if isinstance(now_v, float) or isinstance(before, float) else now_v - before
    base = MIN_BASE.get(metric)
    if base is None:
        return out  # доля показателя (CTR) и позиция сравниваются только разницей
    if before >= base and before > 0:
        out["pct"] = round((now_v - before) * 100 / before, 1)
    else:
        out["reason"] = "small_base"  # «было N, стало M», процентов нет
    return out


def changes(cur: dict, prev: dict) -> dict:
    """Изменения чисел недели к прошлой. Позиция сравнивается, только если в обеих неделях не меньше 50 показов."""
    out = {}
    for metric, value in cur["values"].items():
        before = prev["values"].get(metric)
        if metric == "avg_position":
            shows = (cur["values"].get("impressions"), prev["values"].get("impressions"))
            if value is not None and before is not None and (None in shows or min(shows) < MIN_POSITION_IMPRESSIONS):
                out[metric] = {"now": value, "before": before, "delta": None, "pct": None, "reason": "small_base"}
                continue
        item = _change(metric, value, before)
        if metric == "leads" and item["reason"] in ("no_data_week", "no_data_previous") and (
                value is not None or before is not None):
            item["reason"] = "leads_not_comparable"  # набор целей менялся: сравнения нет
        out[metric] = item
    return out


def _agg_view(agg: dict) -> dict:
    return {"from": agg["from"], "to": agg["to"], "days": agg["days"], "values": agg["values"],
            "days_missing": agg["days_missing"], "days_empty": agg["days_empty"]}


# ---------- контекст сборки ----------

class Ctx:
    """Все, что нужно частям одной недели; читается один раз. Построено внутри одной транзакции REPEATABLE READ.
    Окно по умолчанию неделя с `week` и неделя перед ней; месячный отчет (echo_api.monthly_report) задает свой конец
    окна `end` и начало прошлого периода `prev_start`: числа и правила те же."""

    def __init__(self, db: Session, client_id, week: date, today: date, built_at: datetime, late: bool,
                 end: date | None = None, prev_start: date | None = None):
        self.db, self.client_id, self.week, self.today, self.built_at, self.late = (db, client_id, week, today,
                                                                                   built_at, late)
        self.end = end or week + timedelta(days=6)
        self.prev_start, self.prev_end = prev_start or week - timedelta(days=7), week - timedelta(days=1)
        self.site = db.scalar(select(Site).where(Site.client_id == client_id))
        self.conn, self.gconn = _connections(db, client_id)
        self.health = {s["key"]: s for s in sh.build(db, client_id, nested=True)["sources"]}
        self._traffic = None
        # Неполнота, сбои и коды Google копятся отдельно: общие части их не читают (решение 110, правило частей Google)
        self.incomplete = []  # источники Яндекса и общие, у которых в неделе не хватает дней или числа
        self.no_numbers = []  # подключенные источники без числа недели
        self.errors = []  # общие части, которые не собрались по нашей ошибке
        self.g_incomplete = []  # то же для источников Google
        self.g_no_numbers = []
        self.g_errors = []  # части Google (`*_google`), не собравшиеся по нашей ошибке
        self._summaries = {}
        self.signal_rows = []  # строки weekly_signal этой недели (echo_api.weekly_signals.build)
        self.signal_failed = []
        self.scope = "general"  # проход правил сигналов: general (Яндекс, сайт) или google

    def summary(self, key: str) -> dict:
        """Числа источника за неделю и прошлую неделю (общие для частей summary, notes и сигналов)."""
        return _source_summary(self, key)

    def gate(self, key: str):
        return sh.gate(key, self.site, self.conn, self.gconn if key in GOOGLE_SOURCES else None)

    def traffic(self) -> dict:
        """Недельные суммы источников визитов (общие для частей traffic и ai)."""
        if self._traffic is None:
            self._traffic = _traffic_numbers(self)
        return self._traffic


# ---------- части ----------

def _source_summary(ctx: Ctx, key: str) -> dict:
    """Числа источника за неделю и прошлую неделю; считается один раз за сборку (части summary и notes читают одно)."""
    if key not in ctx._summaries:
        ctx._summaries[key] = _source_numbers(ctx, key)
    return ctx._summaries[key]


def _people_from_sources(ctx: Ctx, subject: str, values: dict, first: date, last: date) -> None:
    """У какого-то дня нет визитов без роботов (Метрика не дала отчет с фильтром), а все визиты за период есть: берем
    итог источников визитов, та же Метрика с тем же фильтром роботов, и только если он собран за каждый день и не больше
    всех визитов. Иначе в отчете рядом стояли бы «нет данных» и число в разделе «Источники». Ноль людей при визитах не
    берем: пустой отчет с фильтром при визитах ничего не доказывает (решение 805)."""
    if values.get("visits_no_robots") is not None or values.get("visits") is None:
        return
    got = ts.window_sums(ts.rows_by_day(ctx.db, ctx.client_id, subject, first, last), first, last, None)
    people = got["cells"].get("total", (None, None))[0] if got is not None else None
    if people is not None and people <= values["visits"] and (people or not values["visits"]):
        values["visits_no_robots"] = people


def _source_numbers(ctx: Ctx, key: str) -> dict:
    spec = sh.SOURCES[key]
    base = {"key": key, "title": spec["title"], "origin": spec["origin"]}
    closed = ctx.gate(key)
    if closed is not None:
        return base | {"status": closed["status"], "reason": closed.get("reason"), "week": None, "previous": None,
                       "changes": None}
    subject = sh.norm_subject(sh.subject_of(key, ctx.site))
    rows = md.day_rows(ctx.db, ctx.client_id, key, subject, ctx.prev_start, ctx.end)
    cur = md.aggregate(key, rows, ctx.week, ctx.end, ctx.site)
    prev = md.aggregate(key, rows, ctx.prev_start, ctx.prev_end, ctx.site)
    if key == "goals":
        for agg, first, last in ((cur, ctx.week, ctx.end), (prev, ctx.prev_start, ctx.prev_end)):
            _people_from_sources(ctx, str(subject), agg["values"], first, last)
    # заявки у клиента без выбранных целей не измерены никогда: это не неполная неделя, а «цели не выбраны»
    not_chosen = key == "goals" and not lead_goals.chosen(ctx.site)
    counted = {k: v for k, v in cur["values"].items() if not (not_chosen and k == "leads")}
    if counted.get("impressions") == 0:  # показов не было: позиции и доли кликов не существует, это не пропуск
        counted = {k: v for k, v in counted.items() if k not in ("ctr", "avg_position")}
    whole = all(v is not None for v in counted.values())
    some = any(v is not None for v in counted.values())
    if cur["days_missing"] or cur["days_empty"] or not whole:
        (ctx.g_incomplete if key in GOOGLE_SOURCES else ctx.incomplete).append(key)
    status = "ok" if whole and not cur["days_missing"] and not cur["days_empty"] else "partial" if some else "no_data"
    if status == "no_data":
        (ctx.g_no_numbers if key in GOOGLE_SOURCES else ctx.no_numbers).append(key)
    reason = None
    if status != "ok":
        reason = "days_missing" if cur["days_missing"] else "days_without_numbers" if cur["days_empty"] else "no_numbers"
        if reason == "no_numbers" and [k for k, v in counted.items() if v is None] == ["leads"]:
            reason = "leads_partial"  # визиты есть за все дни, заявки посчитаны не за все (цель новая, решение 2131)
    made = changes(cur, prev)
    if not_chosen:
        made["leads"] = {"now": None, "before": None, "delta": None, "pct": None, "reason": "leads_not_chosen"}
    return base | {"status": status, "reason": reason, "week": _agg_view(cur), "previous": _agg_view(prev),
                   "changes": made} | ({"leads": "not_chosen"} if not_chosen else {})


def _part_status(items: list) -> str:
    live = [i for i in items if i["status"] in ("ok", "partial", "no_data") and i.get("week") is not None]
    if not live or all(i["status"] == "no_data" for i in live):
        return "no_data"
    return "ok" if all(i["status"] == "ok" for i in live) else "partial"


def part_summary(ctx: Ctx, keys) -> dict:
    items = [_source_summary(ctx, k) for k in keys]
    body = {"week": {"from": ctx.week.isoformat(), "to": ctx.end.isoformat()},
            "previous_week": {"from": ctx.prev_start.isoformat(), "to": ctx.prev_end.isoformat()},
            "scope": "whole_site", "sources": items}
    return {"status": _part_status(items), "body": body}


def _is_first(ctx: Ctx) -> bool:
    """Это первый отчет проекта: с прошлым отчетом его числа не сравнить, говорить о пересчете нечего."""
    return ctx.db.scalar(select(func.count()).select_from(WeeklyReportPart).where(
        WeeklyReportPart.client_id == ctx.client_id, WeeklyReportPart.part == "header",
        WeeklyReportPart.status != "skipped", WeeklyReportPart.week_start < ctx.week)) == 0


def part_header(ctx: Ctx, google: bool) -> dict:
    """Шапка и свежесть: статус каждого источника, последний день с числами и дни недели без чисел. Яндекс и общие
    источники в header, Google в header_google (правило частей Google)."""
    keys = [k for k in ctx.health if (k in sh.GOOGLE_KEYS) == google]
    sources = []
    for key in keys:
        src = ctx.health[key]
        entry = {"key": key, "title": src.get("title"), "status": src.get("status"), "reason": src.get("reason")}
        if key in md.DAY_SOURCES and ctx.gate(key) is None:
            subject = sh.norm_subject(sh.subject_of(key, ctx.site))
            last = ctx.db.scalar(select(func.max(SiteMetricHistory.day)).where(
                SiteMetricHistory.client_id == ctx.client_id, SiteMetricHistory.source == key,
                SiteMetricHistory.subject == subject, SiteMetricHistory.grain == md.GRAIN,
                SiteMetricHistory.day <= ctx.end))
            agg = md.aggregate(key, md.day_rows(ctx.db, ctx.client_id, key, subject, ctx.week, ctx.end), ctx.week,
                               ctx.end, ctx.site)
            entry |= {"last_day": _iso(last), "days_missing": agg["days_missing"], "days_empty": agg["days_empty"]}
        sources.append(entry)
    body: dict = {"week": {"from": ctx.week.isoformat(), "to": ctx.end.isoformat()},
                  "built_on": ctx.today.isoformat(), "sources": sources}
    if not google:
        body["site"] = ctx.site.url if ctx.site is not None else None
        body["late"] = ctx.late
        body["first"] = _is_first(ctx)
    return {"status": "ok" if sources else "no_data", "body": body}


def _zero_leads_proven(ctx: Ctx, days: dict, lead: date | None, first: date, last: date, fp: int) -> bool:
    """Ноль заявок периода измерен: у каждого дня с визитами заявки посчитаны (набор сервера: и по прежнему его набору)
    или первая заявка lead в разрезах была до периода, а дни старше 14 просто не дочитывались. Иначе цели тогда могло
    еще не быть (metric_days.leads_since)."""
    if lead is not None and lead <= first:
        return True
    auto = lead_goals.state(ctx.site) == lead_goals.AUTO
    data = [r.data for d, r in days.items() if first <= d <= last and isinstance(r.data, dict) and r.data.get("visits")]
    return all(v.get("leads") is not None and (auto or v.get("leads_set") == fp) for v in data)


def _traffic_numbers(ctx: Ctx) -> dict:
    """Визиты и заявки по группам источника за неделю и прошлую неделю (site_traffic_day, решение 149)."""
    closed = ctx.gate("goals")
    if closed is not None:
        return {"status": closed["status"] if closed["status"] != "ok" else "no_data", "reason": closed.get("reason"),
                "lines": [], "ai": [], "total": None}
    subject = sh.subject_of("goals", ctx.site)
    fp = lead_goals.fingerprint(lead_goals.chosen(ctx.site))
    rows = ts.rows_by_day(ctx.db, ctx.client_id, subject, ctx.prev_start, ctx.end)
    cur, prev = ts.window_sums(rows, ctx.week, ctx.end, fp), ts.window_sums(rows, ctx.prev_start, ctx.prev_end, fp)
    mine = (SiteTrafficDay.client_id == ctx.client_id, SiteTrafficDay.subject == subject,
            SiteTrafficDay.bucket == "total")
    oldest = ctx.db.scalar(select(func.min(SiteTrafficDay.day)).where(*mine))
    data_from = ctx.db.scalar(select(func.min(SiteTrafficDay.day)).where(*mine, SiteTrafficDay.visits > 0))
    out = {"status": "ok", "reason": None, "lines": [], "ai": [], "total": None, "data_from": None,
           "leads": "ok" if fp is not None else "not_chosen", "previous_reason": None}
    if cur is None:
        ctx.incomplete.append("traffic")
        out |= {"status": "no_data", "reason": "incomplete_week"}
        return out
    if data_from is None:
        return out | {"status": "no_data", "reason": "no_visits_yet"}
    leading = oldest is not None and data_from > oldest
    if leading and data_from > ctx.week:
        out["data_from"] = data_from.isoformat()  # до первого визита счетчика, вероятно, не было: нули не измерены
    if prev is not None and leading and data_from > ctx.prev_start:
        prev, out["previous_reason"] = None, "before_first_visit"
    elif prev is None:
        out["previous_reason"] = "no_previous_week"
    if fp is not None:
        # ноль заявок показываем и сравниваем, только если цель тогда уже считала (Issue #2086); настоящие заявки всегда
        days = md.day_rows(ctx.db, ctx.client_id, "goals", str(subject), ctx.prev_start, ctx.end)
        lead = md.first_lead(ctx.db, ctx.client_id, str(subject), fp)
        if prev is not None and not prev["cells"].get("total", (0, 0))[1] \
                and not _zero_leads_proven(ctx, days, lead, ctx.prev_start, ctx.prev_end, fp):
            prev = dict(prev, leads_ok=False)
        if not cur["cells"].get("total", (0, 0))[1] \
                and not _zero_leads_proven(ctx, days, lead, ctx.week, ctx.end, fp):
            cur = dict(cur, leads_ok=False)
        if not cur["leads_ok"]:
            out["leads"] = "no_data"

    def line(key: str, label: str) -> dict:
        visits, leads = cur["cells"].get(key, (0, 0 if cur["leads_ok"] else None))
        leads = leads if cur["leads_ok"] else None
        item = {"key": key, "label": label, "visits": visits, "leads": leads, "change": None}
        if prev is not None:
            pv, pl = prev["cells"].get(key, (0, 0 if prev["leads_ok"] else None))
            pl = pl if prev["leads_ok"] else None
            item["previous"] = {"visits": pv, "leads": pl}
            item["change"] = {"visits": _change("visits", visits, pv), "leads": _change("leads", leads, pl)}
        return item

    out["lines"] = [line(k, ts.LABELS[k]) for k in ts.BUCKETS]
    ai_lines = [line("ai:" + s, ts.AI_LABELS[s]) for s in ts.AI_SYSTEMS]
    out["ai"] = [dict(i, key=i["key"].removeprefix("ai:")) for i in ai_lines
                 if i["visits"] or (i.get("previous") or {}).get("visits")]
    out["total"] = line("total", "Все источники")
    return out


def part_traffic(ctx: Ctx) -> dict:
    data = ctx.traffic()
    status = data["status"] if data["status"] in ("ok", "no_data") else "no_data"
    if data.get("reason") == "incomplete_week":
        status = "no_data"
    return {"status": status, "body": dict(data, week={"from": ctx.week.isoformat(), "to": ctx.end.isoformat()},
                                           notes=["metrika"])}


def _published(ctx: Ctx) -> list:
    """Вышедшие на сайте статьи клиента: [(publication_id, published_at)], без снятых."""
    return ctx.db.execute(
        select(Publication.id, Publication.published_at).join(Article, Article.id == Publication.article_id).where(
            Publication.client_id == ctx.client_id, Publication.channel == "site", Publication.status == "published",
            Article.withdrawn_at.is_(None))).all()


def part_articles(ctx: Ctx) -> dict:
    """«Статьи Echo AI»: сколько вышло и сколько всего в пакете, вклад статей по Метрике за неделю и прошлую неделю
    (вклад по Google лежит в article_review_google), показы и клики Яндекса по адресам статей за неделю, с пометкой
    «предварительно», пока дни не окончательные (решение 154, Issue #2089)."""
    pubs = _published(ctx)
    days = [_msk(p.published_at) for p in pubs if p.published_at is not None]
    body = {"week": {"from": ctx.week.isoformat(), "to": ctx.end.isoformat()},
            "published_week": sum(1 for d in days if ctx.week <= d <= ctx.end), "published_total": len(pubs),
            "published_date_unknown": sum(1 for p in pubs if p.published_at is None),
            "contribution": article_review.contribution(ctx, _change),
            "yandex": _articles_yandex(ctx)}
    pkg = pkgs.open_package(ctx.db, ctx.client_id)
    if pkg is not None and not pkg.awaits_first_article:  # до первой статьи срок не идет, считать нечего
        totals = pkgs.view(ctx.db, pkg, at=ctx.end)["totals"]
        body["package"] = {"plan_title": pkg.plan_title, "articles_per_month": pkg.articles_per_month,
                           "started_on": pkg.started_on.isoformat(), "obligation": totals["obligation"],
                           "published": totals["published"], "remaining": totals["remaining"]}
    else:
        body["package"] = None
    young = sum(1 for d in days if (ctx.end - d).days < YOUNG_DAYS)
    body["young_articles"] = young
    return {"status": "ok", "body": body}


def _articles_yandex(ctx: Ctx) -> dict:
    """Показы и клики Яндекса по адресам наших статей за неделю отчета. Отчет собирается раньше, чем Яндекс досчитает
    неделю (порог article_results.final_days обычно больше 3-5 дней), поэтому сумма бывает предварительной:
    preliminary True, from, to и days из days_total говорят, за какие дни она (Issue #2089).

    День входит в сумму, если прочитан окончательным или прочитан не раньше FINAL_DAYS_MIN дней и Яндекс его уже прислал:
    за последние дни он отдает нули, пока числа не готовы, поэтому день позже последнего дня с показами сайта не
    входит. Не входят только последние дни: пропуск внутри недели оставляет ее без числа (days_missing).
    articles: статей, вышедших до конца недели (по Москве), not_covered: из них не участвовавших в чтении хотя бы одного
    дня из вошедших (сумма без них, #863)."""
    from echo_api import article_results

    if not article_results.search_was_read(ctx.db, ctx.client_id):
        return {"status": "no_data", "reason": "monitoring_not_enabled"}
    final = article_results.final_days(ctx.db, ctx.client_id)
    host = sh.norm_subject(sh.subject_of("search", ctx.site) or "") if ctx.site is not None else ""
    qa = {r.day: r for r in ctx.db.scalars(select(YandexQaDay).where(
        YandexQaDay.client_id == ctx.client_id, YandexQaDay.day >= ctx.week))
        if sh.norm_subject(r.subject or "") == host}
    arrived = max((d for d, r in qa.items() if r.impressions), default=date.min)
    done = {d for d, r in qa.items() if final is not None and r.read_age >= final}
    ready = done | {d for d, r in qa.items() if r.read_age >= article_results.FINAL_DAYS_MIN and d <= arrived}
    week_days = [ctx.week + timedelta(days=i) for i in range((ctx.end - ctx.week).days + 1)]
    days = [d for d in week_days if d in ready]
    if not days:
        return {"status": "no_data", "reason": "days_not_final"}
    last = days[-1]
    if len(days) != (last - ctx.week).days + 1:
        return {"status": "no_data", "reason": "days_missing"}
    mine = (ArticleSearchDay.client_id == ctx.client_id, ArticleSearchDay.day >= ctx.week, ArticleSearchDay.day <= last)
    impressions, clicks = ctx.db.execute(select(
        func.coalesce(func.sum(ArticleSearchDay.impressions), 0),
        func.coalesce(func.sum(ArticleSearchDay.clicks), 0)).where(*mine)).one()
    # охват: статья без строки хотя бы за один день в чтениях не участвовала (другой сайт, нет адреса), ее показов в
    # сумме нет и это не ноль; сколько таких, видно рядом с суммой
    days_of = dict(ctx.db.execute(select(ArticleSearchDay.publication_id, func.count()).where(*mine)
                                  .group_by(ArticleSearchDay.publication_id)).all())
    # только статьи, вышедшие до конца недели отчета (день выхода по Москве, как published_week): вышедшие позже в
    # этой неделе не существовали, в not_covered они были бы шумом каждой недели (приемка «сломай» PR 868)
    pubs = [p for p in _published(ctx) if p.published_at is not None and _msk(p.published_at) <= ctx.end]
    outside = sum(1 for p in pubs if days_of.get(p.id, 0) < len(days))
    return {"status": "ok", "impressions": int(impressions), "clicks": int(clicks), "articles": len(pubs),
            "not_covered": outside, "preliminary": not done.issuperset(week_days), "from": ctx.week.isoformat(),
            "to": last.isoformat(), "days": len(days), "days_total": len(week_days)}


def _cohort(age: int | None) -> str:
    if age is None:
        return "unknown"
    return "0-6" if age < 7 else "7-13" if age < 14 else "14-27" if age < 28 else "28+"


def part_indexing(ctx: Ctx) -> dict:
    """Индексация: суммы источника indexing по последней точке не раньше чем за 3 дня до воскресенья и такой же точке
    прошлой недели; когорты возраста статей и доля в поиске Яндекса «на дату сборки» без сравнения (у article_result
    нет истории состояний)."""
    closed = ctx.gate("indexing")
    if closed is not None:
        return {"status": "no_data", "body": {"reason": closed.get("reason") or closed["status"]}}
    subject = sh.norm_subject(sh.subject_of("indexing", ctx.site))

    def point(end: date) -> dict:
        row = ctx.db.scalar(select(SiteMetricHistory).where(
            SiteMetricHistory.client_id == ctx.client_id, SiteMetricHistory.source == "indexing",
            SiteMetricHistory.subject == subject, SiteMetricHistory.grain == "snapshot",
            SiteMetricHistory.day >= end - timedelta(days=3), SiteMetricHistory.day <= end, sh.COLLECTED)
            .order_by(SiteMetricHistory.day.desc()).limit(1))
        if row is None or not isinstance(row.data, dict):
            return {"day": None, "values": None}
        keys = [m[0] for m in sh.public_metrics("indexing")]
        return {"day": row.day.isoformat(), "values": {k: row.data.get(k) for k in keys}}

    cur, prev = point(ctx.end), point(ctx.prev_end)
    cohorts = {c: {"published": 0, "in_search": 0, "not_in_search": 0, "no_state": 0} for c in COHORTS}
    states = {r.publication_id: r.state for r in ctx.db.scalars(select(ArticleResult).where(
        ArticleResult.client_id == ctx.client_id, ArticleResult.source == "yandex_index",
        ArticleResult.span == "index", ArticleResult.status == "ok"))}
    for pid, published_at in _published(ctx):
        cell = cohorts[_cohort(None if published_at is None else (ctx.today - _msk(published_at)).days)]
        cell["published"] += 1
        state = states.get(pid)
        cell[state if state in ("in_search", "not_in_search") else "no_state"] += 1
    for cell in cohorts.values():
        known = cell["in_search"] + cell["not_in_search"]
        cell["share_in_search"] = round(cell["in_search"] * 100 / known) if known else None
    body = {"week": {"from": ctx.week.isoformat(), "to": ctx.end.isoformat()}, "point": cur, "previous_point": prev,
            "cohorts": cohorts, "cohorts_as_of": ctx.today.isoformat(), "google_indexing": None}
    return {"status": "ok" if cur["values"] is not None else "no_data", "body": body}


def part_ai(ctx: Ctx) -> dict:
    """Нейросети, три слоя отдельно: цитирование (замеры панели за неделю), роботы на блоге клиента и люди из
    нейросетей (группа «нейросети» Метрики). Роботы не цитирование (AGENTS.md)."""
    body = {"week": {"from": ctx.week.isoformat(), "to": ctx.end.isoformat()}, "citation": _citation(ctx),
            "robots": _robots(ctx), "humans": _humans(ctx), "notes": ["robots_not_citation"]}
    layers = (body["citation"]["status"], body["robots"]["status"], body["humans"]["status"])
    return {"status": "ok" if all(s == "ok" for s in layers) else
            "no_data" if all(s == "no_data" for s in layers) else "partial", "body": body}


def _citation(ctx: Ctx) -> dict:
    panel = ai_panel_service.approved(ctx.db, ctx.client_id)
    if panel is None:
        return {"status": "no_data", "reason": "no_panel", "runs": []}
    runs = ai_results._runs(ctx.db, ctx.client_id)
    done = [(r, ai_results.measured_on(r)) for r in runs]
    inside = [(r, d) for r, d in done if ctx.week.isoformat() <= d <= ctx.end.isoformat()]
    last = max((d for _, d in done), default=None)
    items = []
    for run, measured in inside:
        row = ai_probe_store.summary(ctx.db, run)
        items.append({"system": run.system, "kind": run.kind, "measured_on": measured, "status": run.status,
                      "conclusion": row.get("conclusion"), "mention_share": row.get("mention_share"),
                      "link_share": row.get("link_share"), "note": row.get("note")})
    items.sort(key=lambda i: (i["system"], i["kind"], i["measured_on"]))
    return {"status": "ok" if items else "no_data", "reason": None if items else "no_runs_this_week",
            "last_measured_on": last, "runs": items}


def _robots(ctx: Ctx) -> dict:
    blog = ctx.db.scalar(select(ClientBlog).where(ClientBlog.client_id == ctx.client_id))
    if blog is None:
        return {"status": "no_data", "reason": "no_blog"}
    if blog.verified_at is None or not blog.enabled:
        return {"status": "no_data", "reason": "blog_not_live"}
    col = ctx.db.get(AiBotCollector, 1)
    if col is None:
        return {"status": "no_data", "reason": "no_collector"}
    start = datetime.combine(ctx.week, datetime.min.time(), tzinfo=sh.MSK)
    after = datetime.combine(ctx.end + timedelta(days=1), datetime.min.time(), tzinfo=sh.MSK)
    if sh._aware(col.started_at) > start:
        return {"status": "no_data", "reason": "collector_started_later", "since": _msk(col.started_at).isoformat()}
    if sh._aware(col.flushed_at) < after:
        return {"status": "no_data", "reason": "collector_not_flushed"}
    rows = ctx.db.execute(
        select(AiBotVisit.bot_class, func.sum(AiBotVisit.hits)).where(
            AiBotVisit.client_id == ctx.client_id, AiBotVisit.day >= ctx.week, AiBotVisit.day <= ctx.end,
            AiBotVisit.verification != "fake").group_by(AiBotVisit.bot_class)).all()
    hits = {c: 0 for c in ("search", "ai_training", "ai_search", "ai_user")}
    for cls, n in rows:
        hits[cls] = int(n)
    return {"status": "ok", "reason": None, "classes": hits, "total": sum(hits.values())}


def _humans(ctx: Ctx) -> dict:
    data = ctx.traffic()
    if data["status"] != "ok" or data.get("total") is None:
        return {"status": "no_data", "reason": data.get("reason") or "no_traffic"}
    ai = [i for i in data["lines"] if i["key"] == "ai"]
    return {"status": "ok", "reason": None, "line": ai[0] if ai else None, "systems": data["ai"]}


def part_start(ctx: Ctx, keys) -> dict:
    """С начала работы: средний месяц с даты начала против исходного среза, пометка «без контрольного сравнения»
    (решения 85, 148). Считается периодом `start` из чисел одного дня."""
    items = []
    for key in keys:
        body = md.periods(ctx.db, ctx.client_id, key, "start", start=None, upto=ctx.end)
        items.append({k: body.get(k) for k in ("source", "title", "origin", "status", "reason", "current", "previous",
                                               "changes", "compare_reason", "no_control")})
    status = "ok" if any(i["status"] == "ok" for i in items) else "no_data"
    return {"status": status, "body": {"sources": items, "no_control": True}}


def part_notes(ctx: Ctx, google: bool) -> dict:
    """Оговорки чтения, относящиеся к этой неделе. Общие и Google (правило частей Google: оговорки, прочитавшие данные
    Google, хранятся отдельно)."""
    codes = []
    if google:
        gs = _source_summary(ctx, "google_search")
        if gs and gs.get("week") is not None and gs["status"] != "not_connected":
            codes += ["anonymized", "pacific"]
            clicks = (gs["week"]["values"] or {}).get("clicks")
            visits = _google_visits(ctx)
            if clicks and visits and (clicks > 2 * visits or visits > 2 * clicks):
                codes.append("google_vs_metrika")
        if ctx.g_incomplete:
            codes.append("incomplete")
        return {"status": "ok" if codes else "no_data",
                "body": {"incomplete_sources": sorted(set(ctx.g_incomplete)),
                         "notes": [{"code": c, "text": NOTES[c]} for c in codes]}}
    if not _is_first(ctx):
        codes.append("recalculated")
    if ctx.health.get("goals", {}).get("status") not in (None, "not_connected", "no_data"):
        codes.append("metrika")
    if ctx.incomplete:
        codes.append("incomplete")
    body = {"incomplete_sources": sorted(set(ctx.incomplete))}
    events = search_updates.week_events(ctx.week, ctx.end, ctx.today)
    if events is None:
        body["updates"] = {"status": "no_data", "reason": "directory_unavailable", "events": []}
    else:
        body["updates"] = {"status": "ok", "events": events}
        if events:
            codes.append("updates")
    body["notes"] = [{"code": c, "text": NOTES[c]} for c in codes]
    return {"status": "ok", "body": body}


def _google_visits(ctx: Ctx) -> int | None:
    """Визиты Метрики из поиска Google за неделю (число Метрики, но сравнение с кликами Search Console читает данные
    Google, поэтому оговорка хранится в части Google)."""
    data = ctx.traffic()
    line = next((i for i in data["lines"] if i["key"] == "search_google"), None)
    return None if line is None else line["visits"]


# ---------- сборка недели ----------

def _code_of(ctx: Ctx, google: bool = False) -> int:
    """Код метода К5: 0 все собрано и свежо, 2 данные есть, но источник устарел или неполный, 1 источник не собран или
    сбой, 3 нет доступа (нужно действие клиента). Старший код выигрывает: 3, затем 1, затем 2. Код общей шапки не
    читает источники Google (их код в header_google): поддержка видит общий код, а отключение Google его не меняет."""
    statuses = [s.get("status") for k, s in ctx.health.items() if (k in sh.GOOGLE_KEYS) == google]
    errors, no_numbers, incomplete = ((ctx.g_errors, ctx.g_no_numbers, ctx.g_incomplete) if google
                                      else (ctx.errors, ctx.no_numbers, ctx.incomplete))
    if "action_required" in statuses:
        return 3
    if "error" in statuses or errors or no_numbers:
        return 1
    if "stale" in statuses or incomplete:
        return 2
    return 0


def build_parts(ctx: Ctx) -> dict:
    """{часть: {status, body}} одной недели. Каждая часть под своей точкой сохранения: сбой одной (наша ошибка) дает
    ей `no_data` с причиной internal и не отменяет остальные (проверка #719: отчет не должен пропасть из-за одной
    части, а пересборка после исправления возможна командой)."""
    builders = {
        "summary_yandex": lambda: part_summary(ctx, PRIMARY),
        "summary_google": lambda: part_summary(ctx, GOOGLE_SOURCES),
        "traffic": lambda: part_traffic(ctx),
        "articles": lambda: part_articles(ctx),
        "article_review": lambda: article_review.part(ctx, _change),
        "article_review_google": lambda: article_review.part(ctx, _change, google=True),
        "indexing": lambda: part_indexing(ctx),
        "ai": lambda: part_ai(ctx),
        "start_yandex": lambda: part_start(ctx, PRIMARY),
        "start_google": lambda: part_start(ctx, GOOGLE_SOURCES),
        "notes_google": lambda: part_notes(ctx, True),
        "notes": lambda: part_notes(ctx, False),
        "header_google": lambda: part_header(ctx, True),
        "header": lambda: part_header(ctx, False),
    }
    parts = {}
    for name, make in builders.items():
        savepoint = ctx.db.begin_nested()
        try:
            made = make()
            json.dumps(made["body"], allow_nan=False)  # не число (NaN) база не примет: пропала бы вся неделя, а не часть
            savepoint.commit()
            parts[name] = made
        except Exception as e:  # noqa: BLE001 - одна часть не должна отменять отчет; значения в журнал не пишем
            savepoint.rollback()
            if sh.timed_out(e):
                raise
            log.error("недельный отчет: часть %s не собрана (%s)", name, type(e).__name__)
            (ctx.g_errors if name.endswith("_google") else ctx.errors).append(name)
            parts[name] = {"status": "no_data", "body": {"reason": "internal"}}
    # сигналы читают числа недели из ctx; сбой модуля не отменяет части (кроме тайм-аута базы: тогда вся сборка повторится)
    parts.update(wsig.build(ctx))
    # header и header_google собираются последними: их код зависит от неполных источников и сбоев частей
    parts["header"]["body"]["code"] = _code_of(ctx)
    parts["header"]["body"]["failed_parts"] = sorted(ctx.errors)
    parts["header_google"]["body"]["code"] = _code_of(ctx, True)
    parts["header_google"]["body"]["failed_parts"] = sorted(ctx.g_errors)
    return parts


def data_as_of(ctx: Ctx, google: bool) -> date | None:
    """Последний день окна с числами: общие части без источников Google, части Google только по ним."""
    mine = SiteMetricHistory.source.in_(GOOGLE_SOURCES)
    return ctx.db.scalar(select(func.max(SiteMetricHistory.day)).where(
        SiteMetricHistory.client_id == ctx.client_id, SiteMetricHistory.grain == md.GRAIN,
        SiteMetricHistory.day <= ctx.end, mine if google else ~mine))


def _rows(ctx: Ctx, parts: dict) -> list[dict]:
    """Строки частей. «Данные на» общих частей считается без источников Google, у частей Google только по ним: дата
    дня Google это данные Google (решение 110), поддержка ее не видит, отключение Google ее стирает."""
    as_of = {False: data_as_of(ctx, False), True: data_as_of(ctx, True)}
    return [{"client_id": ctx.client_id, "week_start": ctx.week, "part": name, "google": name.endswith("_google"),
             "status": p["status"], "body": p["body"], "rules_version": RULES_VERSION, "built_at": ctx.built_at,
             "data_as_of": as_of[name.endswith("_google")], "late": ctx.late}
            for name, p in parts.items()]


def _cleanup(db: Session, client_id, today: date) -> None:
    db.execute(delete(WeeklyReportPart).where(
        WeeklyReportPart.client_id == client_id,
        WeeklyReportPart.week_start < today - timedelta(days=sh.HISTORY_DAYS)))
    db.execute(delete(WeeklySignal).where(
        WeeklySignal.client_id == client_id, WeeklySignal.week_start < today - timedelta(days=sh.HISTORY_DAYS)))


def _locked(db: Session, client_id) -> bool:
    """Одна сборка клиента за раз: транзакционная блокировка, снимается с концом транзакции. Занята: пропускаем.

    Снимок REPEATABLE READ берется в начале запроса блокировки. Если в этот миг закончилось отключение Google или
    Яндекса (та же блокировка), блокировка уже наша, а снимок видит еще не стертые числа. Стирание Google всегда
    меняет строку сайта, стирание Яндекса строку подключения: взять измененную после снимка строку база не дает
    (40001; FOR KEY SHARE такое изменение пропускает, нужен FOR SHARE). Строку сейчас меняет другой (55P03): тоже
    пропускаем, не ждем. Точка сохранения откатывается всегда: нужна проверка, а не удержание строк (иначе новая
    встреча блокировок)."""
    # зависшая сборка не должна держать отключение Google и Яндекса без предела: база прервет ее сама, и вся неделя
    # соберется заново следующим запуском (site_health.timed_out)
    db.execute(text("SET LOCAL statement_timeout = '20s'"))
    db.execute(text("SET LOCAL idle_in_transaction_session_timeout = '60s'"))
    if not db.scalar(select(func.pg_try_advisory_xact_lock(LOCK_NS, _lock_key(client_id)))):
        return False
    savepoint = db.begin_nested()
    try:
        for model in (Site, Connection):
            db.execute(select(model.id).where(model.client_id == client_id)
                       .with_for_update(read=True, nowait=True)).all()
    except DBAPIError as e:
        if getattr(e.orig, "sqlstate", None) in ("40001", "55P03"):
            return False
        raise
    finally:
        savepoint.rollback()
    return True


def _enqueue_report(db: Session, client_id, week: date, parts: dict, built_at: datetime, info: Counter,
                    data_as_of: date | None = None, period: str = "week") -> None:
    """Отчет в очередь Telegram для чатов клиента с его видом (Issue #722). Под своей точкой
    сохранения: сбой текста или очереди не отменяет сам отчет (код queue_error в итоге запуска, строк очереди нет)."""
    savepoint = db.begin_nested()
    try:
        info.update(notify_report.enqueue(db, client_id, week, parts, built_at, _moment(), data_as_of, period))
        savepoint.commit()
    except DBAPIError as e:
        savepoint.rollback()
        if getattr(e.orig, "sqlstate", None) in ("40001", "23505") or sh.timed_out(e):
            raise  # параллельное изменение чата или сборки, чат занят дольше тайм-аута: вся неделя соберется заново следующим запуском
        log.error("отчет: текст для Telegram не поставлен в очередь (%s)", type(e).__name__)
        info["queue_error"] += 1
    except Exception as e:  # noqa: BLE001 - значения в журнал не пишем
        savepoint.rollback()
        log.error("недельный отчет: текст для Telegram не поставлен в очередь (%s)", type(e).__name__)
        info["queue_error"] += 1


def build_week(factory, client_id, week: date, late: bool, today: date | None = None, replace: bool = False,
               info: Counter | None = None) -> str:
    """Собрать и сохранить неделю одной транзакцией REPEATABLE READ (части видят один срез данных). Возвращает код:
    built, exists (уже собрана другим запуском), busy (клиента собирает другой запуск), held (остановка обслуживания).
    replace: пересборка, прежние части недели заменяются целиком, новых сообщений клиенту нет, а еще не отправленный
    текст недели обновляется (notify.report.refresh). info: счетчики постановки текста в очередь Telegram (queued,
    queue_skipped, queue_expired, queue_error, queue_refreshed). Текст ставится в очередь только для недели, собранной
    в свой срок (не `late`) и не пересборкой, той же транзакцией, что части отчета."""
    info = info if info is not None else Counter()
    today = today or _today()
    with factory() as db:
        db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        if not _locked(db, client_id):
            db.rollback()
            return "busy"
        if service_hold.is_held(db, client_id, service_hold.FULL):  # в том же снимке, что и числа
            db.rollback()
            return "held"
        if not replace and db.scalar(select(func.count()).select_from(WeeklyReportPart).where(
                WeeklyReportPart.client_id == client_id, WeeklyReportPart.week_start == week,
                WeeklyReportPart.part == "header")):
            db.rollback()
            return "exists"
        ctx = Ctx(db, client_id, week, today, _moment(), late)
        parts = build_parts(ctx)
        try:
            if replace:
                db.execute(delete(WeeklyReportPart).where(WeeklyReportPart.client_id == client_id,
                                                          WeeklyReportPart.week_start == week))
                db.execute(delete(WeeklySignal).where(WeeklySignal.client_id == client_id,
                                                      WeeklySignal.week_start == week))
            made = db.execute(insert(WeeklyReportPart).values(_rows(ctx, {"header": parts["header"]}))
                              .on_conflict_do_nothing().returning(WeeklyReportPart.part)).first()
            if made is None:  # параллельная сборка успела раньше
                db.rollback()
                return "exists"
            rest = {k: v for k, v in parts.items() if k != "header"}
            rest_rows = _rows(ctx, rest)
            db.execute(insert(WeeklyReportPart).values(rest_rows))
            if ctx.signal_rows:
                db.execute(insert(WeeklySignal).values(ctx.signal_rows))
            # «данные на» в тексте: последний день данных общих частей (без Google), а не день сборки
            as_of = next((r["data_as_of"] for r in rest_rows if not r["google"]), None)
            if replace:  # сбой здесь отменяет пересборку: отчет в кабинете и ждущий текст не должны разойтись
                info["queue_refreshed"] += notify_report.refresh(db, client_id, week, parts, as_of)
            elif not late:
                _enqueue_report(db, client_id, week, parts, ctx.built_at, info, as_of)
            _cleanup(db, client_id, today)
            db.commit()
        except DBAPIError as e:
            db.rollback()
            if getattr(e.orig, "sqlstate", None) in ("40001", "23505"):  # параллельная сборка этой же недели
                return "exists"
            raise
        return "built"


def stub_week(factory, client_id, week: date, today: date | None = None) -> str:
    """Заглушка «пропущено» для недели, которую не собрали из-за сбоя запусков (старше BACKFILL_WEEKS)."""
    today = today or _today()
    with factory() as db:
        if not _locked(db, client_id):
            db.rollback()
            return "busy"
        row = {"client_id": client_id, "week_start": week, "part": "header", "google": False, "status": "skipped",
               "body": {"reason": "missed", "week": {"from": week.isoformat(), "to": (week + timedelta(days=6)).isoformat()},
                        "sources": []},
               "rules_version": RULES_VERSION, "built_at": _moment(), "data_as_of": None, "late": False}
        made = db.execute(insert(WeeklyReportPart).values(row).on_conflict_do_nothing()
                          .returning(WeeklyReportPart.part)).first()
        db.commit()
        return "skipped" if made is not None else "exists"


# ---------- запуск ----------

def _candidates(factory, today: date) -> list:
    """Клиенты, у которых за последние BACKFILL_WEEKS недель (не раньше SINCE) нет отчета и которых не остановили."""
    last = last_complete_week(today)
    recent = [w for w in (last - timedelta(days=7 * i) for i in range(BACKFILL_WEEKS)) if w >= SINCE]
    if not recent:
        return []
    with factory() as db:
        rows = db.execute(select(Client.id).where(service_hold.not_held(Client.id, service_hold.FULL))
                          .order_by(Client.created_at, Client.id)).all()
        have = {}
        for cid, week in db.execute(select(WeeklyReportPart.client_id, WeeklyReportPart.week_start).where(
                WeeklyReportPart.part == "header", WeeklyReportPart.week_start.in_(recent))):
            have.setdefault(cid, set()).add(week)
        db.rollback()
    return [cid for (cid,) in rows if set(recent) - have.get(cid, set())]


def run_client(factory, client_id, today: date, budget: dict) -> Counter:
    counts = Counter()
    with factory() as db:
        plan = plan_client(db, client_id, today)
        db.rollback()
    if plan["first"] is None:
        counts["no_sources"] += 1
        return counts
    for act in plan["actions"]:
        if act["action"] == "wait":
            counts["wait_" + act["reason"]] += 1
            continue
        if budget["weeks"] <= 0 or budget["client"] <= 0:
            counts["limit"] += 1
            break
        if act["action"] == "stub":
            result = stub_week(factory, client_id, act["week"], today)
            counts["stubs" if result == "skipped" else result] += 1
            continue
        info = Counter()
        result = build_week(factory, client_id, act["week"], act["late"], today, info=info)
        if result == "built":
            counts.update(info)
            budget["weeks"] -= 1
            budget["client"] -= 1
            counts["built"] += 1
            counts["built_late" if act["late"] else "built_in_time"] += 1
            counts["built_" + act["reason"]] += 1
        else:
            counts[result] += 1
    return counts


def _card(factory, client_id, rows: list[tuple]) -> alert_sites.Card:
    with factory() as db:
        site = alert_sites.site_names(db, [client_id]).get(client_id, "?")
        db.rollback()
        return alert_sites.Card(client_id, site, rows)


def run(factory, notify=alerts.send, alert_errors: bool = False, deadline: float | None = None,
        today: date | None = None, limit: int = RUN_BUILDS) -> Counter:
    """Один идемпотентный запуск сборки по всем клиентам. Сбой клиента не останавливает остальных (`error`). Оповещение
    команде: «пропущено» (заглушки созданы) всегда, одно на запуск; сбой сборки только при alert_errors (суточный
    вызов из token_health), иначе запуск раз в 5 минут слал бы одно и то же. В оповещении адрес сайта и числа, значений нет."""
    counts = Counter()
    today = today or _today()
    stop_at = deadline if deadline is not None else time.monotonic() + RUN_DEADLINE
    budget = {"weeks": limit}
    skipped, failed = [], []
    for client_id in _candidates(factory, today):
        if time.monotonic() > stop_at:
            counts["deadline"] += 1
            break
        budget["client"] = CLIENT_BUILDS
        try:
            one = run_client(factory, client_id, today, budget)
        except Exception as e:  # noqa: BLE001 - один клиент не останавливает остальных; значения не пишем
            log.error("недельный отчет: клиент %s (%s)", client_id, type(e).__name__)
            counts["error"] += 1
            failed.append(_card(factory, client_id, [("Отчет не собран", "код error")]))
            continue
        counts.update(one)
        if one["stubs"]:
            skipped.append(_card(factory, client_id, [("Пропущено недель", one["stubs"])]))
    if skipped:
        try:
            intro = ("Пропущено недель %d (запуски отчета не сработали или обслуживание клиента было остановлено, "
                     "смотрите журнал). Клиентам отчет за эти недели не придет."
                     % sum(card.rows[0][1] for card in skipped),)
            for message in alert_sites.listing("Echo AI, недельный отчет: пропущены недели", ("Что", "Сколько"),
                                               skipped, intro=intro, line=lambda row: "- %s: %s." % row):
                notify(message)
        except Exception as e:  # noqa: BLE001 - оповещение не должно ронять запуск
            log.warning("недельный отчет: оповещение не ушло (%s)", type(e).__name__)
    if failed and alert_errors:
        try:
            for message in alert_sites.listing("Echo AI, недельный отчет: сбор не удался", ("Что", "Причина"), failed,
                                               intro=("Смотрите журнал echo-token-health.",),
                                               line=lambda row: "- %s: %s." % row):
                notify(message)
        except Exception as e:  # noqa: BLE001
            log.warning("недельный отчет: оповещение не ушло (%s)", type(e).__name__)
    return counts


def safe_run(factory, notify=alerts.send, alert_errors: bool = False, deadline: float | None = None) -> Counter:
    """Запуск, который не падает: сбой сборки не должен останавливать сводки Telegram (notify run) и проверку
    подключений (token_health). Любое исключение превращается в счетчик error, класс в журнал."""
    try:
        counts = run(factory, notify, alert_errors, deadline)
        if counts["queue_error"]:  # здесь, а не в прогоне сводок: сборку запускает и token_health
            job_health.lost("queue_error")
        return counts
    except Exception as e:  # noqa: BLE001 - база недоступна и т. п.
        log.error("недельный отчет: запуск не удался (%s)", type(e).__name__)
        return Counter({"error": 1})


# ---------- состояние для echo-ctl numbers и API ----------

def status_of(db: Session, client_id, today: date | None = None) -> dict:
    """Итог последней полной недели проекта без чисел: report=ok|partial|waiting|late|skipped|no_sources|error, код К5 и
    причина ожидания. error: неделя должна была собраться (после пятницы), а отчета нет."""
    today = today or _today()
    week = last_complete_week(today)
    lo = first_week(db, client_id)
    out = {"week": week.isoformat(), "report": "no_sources", "code": None, "reason": None, "built": None}
    if lo is None:
        return out
    header = db.get(WeeklyReportPart, (client_id, week, "header"))
    if header is None:
        if lo > week:
            return out | {"report": "waiting", "reason": "no_data_yet"}
        end = week + timedelta(days=6)
        if (today - end).days < READY_AFTER:
            return out | {"report": "waiting", "reason": "no_data_yet"}
        if not _overdue(end, today):
            return out | {"report": "waiting", "reason": "sources_incomplete"}
        return out | {"report": "error", "reason": "not_built"}
    out["built"] = _iso(header.built_at)
    if header.status == "skipped":
        return out | {"report": "skipped"}
    out["code"] = (header.body or {}).get("code")
    status = "late" if header.late else "partial" if out["code"] in (1, 2, 3) else "ok"
    return out | {"report": status}


def expected(db: Session, client_id, today: date | None = None) -> dict | None:
    """Какой отчет ждать и к какому дню, когда за прошлую неделю его еще нет: неделя, день готовности (среда, а если она
    прошла без отчета, пятница) и первый ли это отчет сайта. None: недели без данных или срок уже вышел."""
    today = today or _today()
    lo = first_week(db, client_id)
    if lo is None:
        return None
    week = max(lo, last_complete_week(today))
    end = week + timedelta(days=6)
    age = (today - end).days
    if _overdue(end, today):
        return None
    return {"week_start": week.isoformat(), "week_end": end.isoformat(), "first": week == lo,
            "ready_on": (end + timedelta(days=READY_AFTER if age <= READY_AFTER else WAIT_UNTIL)).isoformat()}


# ---------- чтение для API ----------

def list_weeks(db: Session, client_id, limit: int = 26, today: date | None = None, hide_google: bool = False) -> dict:
    """Недели проекта. signals_new: число новых находок для клиента (у недели без сигналов None); в режиме «поддержка»
    находки Google в счет не входят (решение 110)."""
    today = today or _today()
    rows = db.scalars(select(WeeklyReportPart).where(
        WeeklyReportPart.client_id == client_id, WeeklyReportPart.part == "header")
        .order_by(WeeklyReportPart.week_start.desc()).limit(limit)).all()
    pending = status_of(db, client_id, today)
    new = wsig.new_counts(db, client_id, [r.week_start for r in rows], hide_google)
    return {"weeks": [{"week_start": r.week_start.isoformat(), "week_end": (r.week_start + timedelta(days=6)).isoformat(),
                       "status": r.status, "late": r.late, "built_at": _iso(r.built_at), "data_as_of": _iso(r.data_as_of),
                       "code": (r.body or {}).get("code"), "signals_new": new.get(r.week_start)} for r in rows],
            "pending": {"week_start": pending["week"], "state": pending["report"], "reason": pending["reason"]}
            if pending["report"] in ("waiting", "error") else None,
            "signals": {"rules_version": wsig.RULES_VERSION}}


def week_view(db: Session, client_id, week: date, hide_google: bool = False, team: bool = False) -> dict | None:
    """Отчет недели целиком или None, если его нет. hide_google: режим «поддержка», части Google без чисел (110). team:
    админка и режим «поддержка», видны и находки сигналов для команды."""
    rows = db.scalars(select(WeeklyReportPart).where(
        WeeklyReportPart.client_id == client_id, WeeklyReportPart.week_start == week)).all()
    if not rows:
        return None
    parts = {}
    for r in sorted(rows, key=lambda r: r.part):
        if r.part in wsig.VIEW_PARTS:  # статусы правил отдает signals (командные правила клиенту не показываются)
            continue
        if r.google and hide_google:
            parts[r.part] = {"status": "no_data", "reason": "support_hidden", "body": None}
        else:
            parts[r.part] = {"status": r.status, "body": r.body}
    head = next(r for r in rows if r.part == "header")
    return {"week_start": week.isoformat(), "week_end": (week + timedelta(days=6)).isoformat(), "status": head.status,
            "late": head.late, "built_at": _iso(head.built_at), "data_as_of": _iso(head.data_as_of),
            "rules_version": head.rules_version, "parts": parts,
            "signals": wsig.view(db, client_id, week, team=team, hide_google=hide_google)}


# ---------- команда ----------

def rebuild(factory, slug: str, week: date, reason: str, today: date | None = None) -> str:
    """Пересборка недели командой: часть строк заменяется целиком, запись в журнале платформы (slug, неделя, причина),
    повторного сообщения клиенту нет, ждущее отправки уйдет с новыми числами. Только полная и уже собранная неделя; причина обязательна. Несобранную не строим:
    плановая сборка увидела бы готовый отчет и не отправила бы его клиенту в Telegram."""
    today = today or _today()
    reason = " ".join((reason or "").split())
    if not reason or len(reason) > 200:
        raise ReportError("bad_reason")
    if week != monday(week):
        raise ReportError("bad_week")
    if week + timedelta(days=6) >= today:
        raise ReportError("week_not_complete")
    try:
        crypto.derive(wsig.QUERY_KEY_LABEL)  # без ключа сборка не видит запросы и стерла бы прежние находки по ним
    except crypto.KeyUnavailable:
        raise ReportError("key_unavailable") from None
    with factory() as db:
        client = db.scalar(select(Client).where(Client.slug == slug))
        if client is None:
            raise ReportError("client_not_found")
        client_id = client.id
        was = db.get(WeeklyReportPart, (client_id, week, "header"))
        if was is None:
            raise ReportError("not_built")
        late = was.late
        db.rollback()
    result = build_week(factory, client_id, week, late, today, replace=True)
    if result == "built":
        with factory() as db:
            db.add(PlatformAuditLog(actor_user_id=None, actor_role="system", action="weekly_report.rebuild",
                                    object_id=slug[:64], detail={"week": week.isoformat(), "reason": reason}))
            db.commit()
    return result


def slug_by_number(factory, number: int) -> str:
    """Клиент по номеру из `echo-ctl numbers`: в публичном журнале Actions slug не называем (Issue #180)."""
    from echo_api import numbers_summary

    with factory() as db:
        slugs = [c.slug for c in numbers_summary.in_order(db)]
        db.rollback()
    if not 1 <= number <= len(slugs):
        raise ReportError("client_not_found")
    return slugs[number - 1]


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(prog="python -m echo_api.weekly_report")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    one = sub.add_parser("rebuild")
    who = one.add_mutually_exclusive_group(required=True)
    who.add_argument("--client")
    who.add_argument("--client-number", type=int)
    one.add_argument("--week", required=True)
    one.add_argument("--reason", required=True)
    args = parser.parse_args(argv)
    from echo_api.database import session_factory

    factory = session_factory()
    if args.cmd == "run":
        counts = run(factory, alert_errors=True)
        print("итог: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "нечего собирать"))
        return 1 if counts["error"] else 0
    try:
        slug = args.client if args.client is not None else slug_by_number(factory, args.client_number)
        result = rebuild(factory, slug, date.fromisoformat(args.week), args.reason)
    except (ReportError, ValueError) as e:
        print("отказ: %s" % (e if isinstance(e, ReportError) else "bad_week"), file=sys.stderr)
        return 2
    print("итог: %s" % result)
    return 0 if result == "built" else 1


if __name__ == "__main__":
    sys.exit(main())
