"""Месячный отчет клиенту (Issue #1315, B5.9, docs/MONTHLY-REPORT.md): вышедшие материалы, посещения, источники.

Сохраненный снимок одного календарного месяца (по Москве) одного проекта. Числа считает ядро недельного отчета
(echo_api.weekly_report) на окне месяца, поэтому правила те же: число есть, только если прочитан каждый день месяца;
«нет данных» с причиной, не ноль; Яндекс и Google не складываются; части Google отдельно (решение 110); процент только
при достаточной базе. Отличия от недели:
- в месяцах разное число дней, поэтому процент считается по среднему за день;
- месяц, в котором проект впервые собрал числа или впервые выпустил материал, уже получает отчет;
- отчет сохраняется целиком или не сохраняется: при нашей ошибке в любой части он соберется следующим запуском, а
  команда получит оповещение (раз в сутки из token_health).

Когда собирается месяц с последним днем end: с end + READY_AFTER, как только у всех подключенных источников есть день
end, и в любом случае с end + WAIT_UNTIL. Пропущенные месяцы досборываются за последние BACKFILL_MONTHS с пометкой late.
Внешние сервисы и ИИ не вызываются. Точки вызова те же, что у недельного отчета: `notify run` и запасная в token_health.
"""
import logging
import time
from collections import Counter
from datetime import date, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from echo_api import alerts, search_updates, service_hold
from echo_api import connections as conns
from echo_api import service_package as pkgs
from echo_api import site_health as sh
from echo_api import weekly_report as wr
from echo_api.models import Article, Client, MonthlyReportPart, Publication

log = logging.getLogger("echo_api.monthly_report")

RULES_VERSION = 1
SINCE = date(2026, 12, 1)  # первый месяц, за который собирается отчет: месяц включения функции (константа релиза)
READY_AFTER, WAIT_UNTIL = wr.READY_AFTER, wr.WAIT_UNTIL
BACKFILL_MONTHS = 3
RUN_BUILDS = 40
RUN_DEADLINE = 20  # секунд на запуск из notify run (таймер раз в 5 минут)
RATE_METRICS = frozenset(wr.MIN_BASE)  # показатели, которые складываются по дням: у них процент по среднему за день
# коды причин ядра называют неделю; в месячном отчете период другой
REASONS = {"no_data_week": "no_data_month", "incomplete_week": "incomplete_month",
           "no_previous_week": "no_previous_month"}
NOTES = {
    "whole_site": "Показы, клики и визиты посчитаны по всему сайту, не только по материалам Echo AI. Сравнение с "
                  "прошлым месяцем без контрольной группы: оно не доказывает, что причина изменения в нашей работе.",
    "month_length": "В месяцах разное число дней, поэтому проценты посчитаны по среднему за день.",
    "recalculated": "Числа прошлого месяца пересчитаны на дату сборки: Яндекс и Метрика уточняют прошлые дни.",
    "metrika": "Визиты и заявки посчитаны Яндекс Метрикой без роботов. Заявка относится к источнику того визита, в "
               "котором она оставлена.",
    "updates": "В этом месяце были обновления поиска (список ниже).",
}
GOOGLE_NOTES = ("pacific", "google_vs_metrika")


# ---------- месяцы ----------

def month_of(day: date) -> date:
    return day.replace(day=1)


def next_month(month: date) -> date:
    return pkgs.add_months(month, 1)


def last_day(month: date) -> date:
    return next_month(month) - timedelta(days=1)


def last_complete_month(today: date) -> date:
    return pkgs.add_months(month_of(today), -1)


def first_month(db: Session, client_id) -> date | None:
    """Первый месяц отчета: месяц первого сбора чисел или первого вышедшего материала, не раньше SINCE. Ни того ни
    другого нет: None, отчитываться не о чем."""
    published = db.scalar(select(func.min(Publication.published_at)).where(
        Publication.client_id == client_id, Publication.status == "published"))
    days = [d for d in (wr.first_collected(db, client_id), published and wr._msk(published)) if d is not None]
    return max(month_of(min(days)), SINCE) if days else None


def plan_client(db: Session, client_id, today: date) -> list[dict]:
    """Месяцы без отчета за последние BACKFILL_MONTHS: [{month, action: build | wait, late}]. Только чтение."""
    first, last = first_month(db, client_id), last_complete_month(today)
    if first is None:
        return []
    month = max(first, pkgs.add_months(last, 1 - BACKFILL_MONTHS))
    have = set(db.scalars(select(MonthlyReportPart.month_start).where(
        MonthlyReportPart.client_id == client_id, MonthlyReportPart.part == "header",
        MonthlyReportPart.month_start >= month)))
    out = []
    while month <= last:
        if month not in have:
            end = last_day(month)
            age = (today - end).days
            ready = age >= WAIT_UNTIL or (age >= READY_AFTER and wr.sources_complete(db, client_id, end)[0])
            out.append({"month": month, "action": "build" if ready else "wait", "late": age > WAIT_UNTIL})
        month = next_month(month)
    return out


# ---------- части ----------

def _change(ctx: wr.Ctx, metric: str, item: dict) -> dict:
    """Изменение к прошлому месяцу: причины про месяц, процент по среднему за день."""
    out = dict(item, reason=REASONS.get(item["reason"], item["reason"]))
    if out["pct"] is not None and metric in RATE_METRICS:
        now_days, prev_days = (ctx.end - ctx.week).days + 1, (ctx.prev_end - ctx.prev_start).days + 1
        out["pct"] = round((out["now"] / now_days / (out["before"] / prev_days) - 1) * 100, 1)
    return out


def part_summary(ctx: wr.Ctx, keys) -> dict:
    items = []
    for key in keys:
        s = ctx.summary(key)
        item = {k: s[k] for k in ("key", "title", "origin", "status", "reason")}
        item |= {"current": s["week"], "previous": s["previous"], "leads": s.get("leads"),
                 "changes": s["changes"] and {m: _change(ctx, m, c) for m, c in s["changes"].items()}}
        items.append(item)
    return {"status": wr._part_status([dict(i, week=i["current"]) for i in items]), "body": {"sources": items}}


def part_traffic(ctx: wr.Ctx) -> dict:
    data = ctx.traffic()

    def line(item: dict | None) -> dict | None:
        if item is None or item["change"] is None:
            return item
        return item | {"change": {m: _change(ctx, m, c) for m, c in item["change"].items()}}

    body = data | {"reason": REASONS.get(data["reason"], data["reason"]),
                   "previous_reason": REASONS.get(data.get("previous_reason"), data.get("previous_reason")),
                   "lines": [line(i) for i in data["lines"]], "ai": [line(i) for i in data["ai"]],
                   "total": line(data["total"])}
    return {"status": "ok" if data["status"] == "ok" else "no_data", "body": body}


def part_materials(ctx: wr.Ctx) -> dict:
    """Вышедшие за месяц материалы на всех площадках (день выхода по Москве), кроме снятых статей, и счет статей на
    сайте с начала работы. Название и адрес на дату сборки."""
    rows = ctx.db.execute(
        select(Publication.channel, Publication.published_at, Publication.url, Article.title)
        .join(Article, Article.id == Publication.article_id)
        .where(Publication.client_id == ctx.client_id, Publication.status == "published",
               Article.withdrawn_at.is_(None))
        .order_by(Publication.published_at, Article.title, Publication.channel)).all()
    items, site_days = [], []
    for r in rows:
        if r.published_at is None:
            continue
        day = wr._msk(r.published_at)
        if day > ctx.end:
            continue
        if r.channel == "site":
            site_days.append(day)
        if day >= ctx.week:
            items.append({"channel": r.channel, "title": r.title, "url": r.url, "day": day.isoformat()})
    package = None
    pkg = pkgs.open_package(ctx.db, ctx.client_id)
    if pkg is not None and pkg.started_on <= ctx.end:
        package = {"started_on": pkg.started_on.isoformat(), "ends_on": pkgs.last_day(pkg).isoformat(),
                   "articles": pkg.opening_balance + pkg.term_months * pkg.articles_per_month,
                   "published": sum(1 for d in site_days if d >= pkg.started_on)}
    return {"status": "ok", "body": {
        "items": items, "counts": dict(Counter(i["channel"] for i in items)), "site_total": len(site_days),
        "date_unknown": sum(1 for r in rows if r.published_at is None), "package": package}}


def part_notes(ctx: wr.Ctx) -> dict:
    codes = ["whole_site", "recalculated"]
    if (ctx.end - ctx.week).days != (ctx.prev_end - ctx.prev_start).days:
        codes.append("month_length")
    if ctx.gate("goals") is None:
        codes.append("metrika")
    events = search_updates.week_events(ctx.week, ctx.end, ctx.today)
    if events:
        codes.append("updates")
    return {"status": "ok", "body": {"notes": [{"code": c, "text": NOTES[c]} for c in codes],
                                     "updates": {"status": "no_data" if events is None else "ok",
                                                 "events": events or []}}}


def part_notes_google(ctx: wr.Ctx) -> dict:
    notes = [n for n in wr.part_notes(ctx, True)["body"]["notes"] if n["code"] in GOOGLE_NOTES]
    return {"status": "ok" if notes else "no_data", "body": {"notes": notes}}


def build_parts(ctx: wr.Ctx) -> dict:
    return {
        "header": {"status": "ok", "body": {
            "month": {"from": ctx.week.isoformat(), "to": ctx.end.isoformat()},
            "previous_month": {"from": ctx.prev_start.isoformat(), "to": ctx.prev_end.isoformat()},
            "built_on": ctx.today.isoformat(), "site": ctx.site.url if ctx.site is not None else None}},
        "materials": part_materials(ctx),
        "summary_yandex": part_summary(ctx, wr.PRIMARY),
        "summary_google": part_summary(ctx, wr.GOOGLE_SOURCES),
        "traffic": part_traffic(ctx),
        "notes": part_notes(ctx),
        "notes_google": part_notes_google(ctx),
    }


# ---------- сборка ----------

def build_month(factory, client_id, month: date, today: date, late: bool = False) -> str:
    """Собрать и сохранить месяц одной транзакцией REPEATABLE READ под той же блокировкой клиента, что недельный отчет и
    стирание Google. Возвращает built, exists, busy или held. Ошибка любой части отменяет сборку целиком."""
    if service_hold.held_in(factory, client_id, service_hold.FULL):
        return "held"
    with factory() as db:
        db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        if not wr._locked(db, client_id):
            return "busy"
        if db.get(MonthlyReportPart, (client_id, month, "header")) is not None:
            return "exists"
        # ядро при сбое чтения подключения Google считает его неподключенным; здесь это ошибка сборки
        conns.get(db, client_id, provider=conns.GOOGLE)
        ctx = wr.Ctx(db, client_id, month, today, wr._moment(), late, end=last_day(month),
                     prev_start=pkgs.add_months(month, -1))
        parts = build_parts(ctx)
        as_of = {g: wr.data_as_of(ctx, g) for g in (False, True)}
        try:
            db.execute(insert(MonthlyReportPart).values([
                {"client_id": client_id, "month_start": month, "part": name, "google": name.endswith("_google"),
                 "status": p["status"], "body": p["body"], "rules_version": RULES_VERSION, "built_at": ctx.built_at,
                 "data_as_of": as_of[name.endswith("_google")], "late": late} for name, p in parts.items()]))
        except DBAPIError as e:
            if getattr(e.orig, "sqlstate", None) in ("40001", "23505"):  # месяц успел собрать параллельный запуск
                return "exists"
            raise
        db.execute(delete(MonthlyReportPart).where(
            MonthlyReportPart.client_id == client_id,
            MonthlyReportPart.month_start < today - timedelta(days=sh.HISTORY_DAYS)))
        db.commit()
        return "built"


def _candidates(factory, today: date) -> list:
    """Клиенты без полной остановки обслуживания, у которых нет отчета хотя бы за один месяц из последних."""
    last = last_complete_month(today)
    months = {m for m in (pkgs.add_months(last, -i) for i in range(BACKFILL_MONTHS)) if m >= SINCE}
    if not months:
        return []
    with factory() as db:
        ids = db.scalars(select(Client.id).where(service_hold.not_held(Client.id, service_hold.FULL))
                         .order_by(Client.created_at, Client.id)).all()
        have = Counter(db.scalars(select(MonthlyReportPart.client_id).where(
            MonthlyReportPart.part == "header", MonthlyReportPart.month_start.in_(months))))
    return [i for i in ids if have[i] < len(months)]


def run(factory, notify=alerts.send, alert_errors: bool = False, deadline: float | None = None,
        today: date | None = None) -> Counter:
    """Один идемпотентный запуск по всем клиентам. Сбой клиента не останавливает остальных; о нем сообщает только
    суточный вызов (alert_errors): slug без значений."""
    counts, failed = Counter(), []
    today = today or wr._today()
    stop_at = deadline if deadline is not None else time.monotonic() + RUN_DEADLINE
    for client_id in _candidates(factory, today):
        if time.monotonic() > stop_at or counts["built"] >= RUN_BUILDS:
            counts["limit"] += 1
            break
        try:
            with factory() as db:
                plan = plan_client(db, client_id, today)
            for act in plan:
                counts["wait" if act["action"] == "wait" else
                       build_month(factory, client_id, act["month"], today, act["late"])] += 1
        except Exception as e:  # noqa: BLE001 - один клиент не останавливает остальных; значения не пишем
            log.error("месячный отчет: клиент %s (%s)", client_id, type(e).__name__)
            counts["error"] += 1
            failed.append(client_id)
    if failed and alert_errors:
        try:
            notify("Echo AI, месячный отчет: сборка не удалась у клиентов %s (журнал echo-token-health). Клиент "
                   "видит, что отчет еще собирается." % ", ".join(wr._slug(factory, c) for c in failed[:20]))
        except Exception as e:  # noqa: BLE001 - оповещение не должно ронять запуск
            log.warning("месячный отчет: оповещение не ушло (%s)", type(e).__name__)
    return counts


def safe_run(factory, notify=alerts.send, alert_errors: bool = False, deadline: float | None = None) -> Counter:
    """Запуск, который не падает: сбой не должен останавливать сводки Telegram и проверку подключений."""
    try:
        return run(factory, notify, alert_errors, deadline)
    except Exception as e:  # noqa: BLE001 - база недоступна и т. п.
        log.error("месячный отчет: запуск не удался (%s)", type(e).__name__)
        return Counter({"error": 1})


# ---------- чтение ----------

def upcoming(db: Session, client_id, today: date) -> dict:
    """Ближайший отчет, которого еще нет: {month, state, from, to}. state: collecting (месяц кончился, ждем дни
    источников), delayed (срок сборки прошел), later (месяц еще идет), no_data (нет ни чисел, ни материалов)."""
    first, last = first_month(db, client_id), last_complete_month(today)
    month, state = month_of(today), "later"
    if first is None:
        state = "no_data"
    elif first <= last and db.get(MonthlyReportPart, (client_id, last, "header")) is None:
        month = last
        state = "delayed" if (today - last_day(last)).days > WAIT_UNTIL else "collecting"
    elif first > month:
        month = first
    end = last_day(month)
    return {"month": month.isoformat()[:7], "state": state, "from": (end + timedelta(days=READY_AFTER)).isoformat(),
            "to": (end + timedelta(days=WAIT_UNTIL)).isoformat()}


def list_months(db: Session, client_id, today: date | None = None) -> dict:
    rows = db.scalars(select(MonthlyReportPart).where(
        MonthlyReportPart.client_id == client_id, MonthlyReportPart.part == "header")
        .order_by(MonthlyReportPart.month_start.desc())).all()
    return {"months": [{"month": r.month_start.isoformat()[:7], "built_at": r.built_at.isoformat(), "late": r.late}
                       for r in rows],
            "next": upcoming(db, client_id, today or wr._today())}


def month_view(db: Session, client_id, month: date, hide_google: bool = False) -> dict | None:
    """Отчет месяца или None. hide_google: режим «поддержка», части Google без чисел и текста (решение 110)."""
    rows = {r.part: r for r in db.scalars(select(MonthlyReportPart).where(
        MonthlyReportPart.client_id == client_id, MonthlyReportPart.month_start == month))}
    head = rows.get("header")
    if head is None:
        return None
    parts = {name: {"status": "no_data", "reason": "support_hidden", "body": None} if r.google and hide_google
             else {"status": r.status, "body": r.body} for name, r in sorted(rows.items())}
    return {"month": month.isoformat()[:7], "built_at": head.built_at.isoformat(), "late": head.late,
            "data_as_of": head.data_as_of and head.data_as_of.isoformat(), "rules_version": head.rules_version,
            "parts": parts}
