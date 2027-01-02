"""Месячный отчет клиенту (Issue #1315, B5.9, docs/MONTHLY-REPORT.md): вышедшие материалы, посещения, источники.

Сохраненный снимок одного календарного месяца (по Москве) одного проекта. Числа считает ядро недельного отчета
(echo_api.weekly_report) на окне месяца, поэтому правила те же: число есть, только если прочитан каждый день месяца;
«нет данных» с причиной, не ноль; Яндекс и Google не складываются; части Google отдельно (решение 110); процент только
при достаточной базе. Отличия от недели:
- в месяцах разное число дней, поэтому процент считается по среднему за день;
- месяц, в котором проект впервые собрал числа или впервые выпустил материал, уже получает отчет;
- отчет сохраняется целиком или не сохраняется: при нашей ошибке в любой части он соберется следующим запуском, а
  команда получит оповещение (раз в сутки из token_health).

Когда собирается месяц с последним днем end: с end + READY_AFTER, как только ни один подключенный источник не
отстал (`_lagging`). С end + SILENT_UNTIL не ждем источники, которые за месяц не дали ни одного дня, с end + WAIT_UNTIL
не ждем никого: собираем с тем, что есть. Пропущенные месяцы досборываются за последние BACKFILL_MONTHS с пометкой late.
Дней вклада статей (article_days) тоже ждем до SILENT_UNTIL: их читает отдельный шаг сборщика после чисел сайта.
Внешние сервисы и ИИ не вызываются. Точки вызова те же, что у недельного отчета: `notify run` и запасная в token_health.
"""
import logging
import time
from collections import Counter
from datetime import date, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from echo_api import (
    ai_results,
    alert_sites,
    alerts,
    article_days,
    job_health,
    outlook,
    search_split,
    search_updates,
    service_hold,
    topic_research,
)
from echo_api import connections as conns
from echo_api import service_package as pkgs
from echo_api import site_health as sh
from echo_api import weekly_report as wr
from echo_api.models import (
    Article,
    Client,
    MonthlyReportPart,
    Publication,
    ServicePackage,
    Site,
    SiteTrafficDay,
    StrategyTopicSet,
)

log = logging.getLogger("echo_api.monthly_report")

RULES_VERSION = 2  # 2: части articles, articles_google и ai_answers (Issue #2081)
SINCE = date(2026, 12, 1)  # первый месяц, за который собирается отчет: месяц включения функции (константа релиза)
READY_AFTER = wr.READY_AFTER  # дней после конца месяца: последний день месяца вошел в окно сборщиков
SILENT_UNTIL = wr.WAIT_UNTIL  # столько ждем источник, который за месяц не дал ни одного дня: скорее всего, и не даст
# столько ждем источник, который в этом месяце работал и отстал. Дольше недели: без последнего дня у месяца нет чисел
# источника вовсе, готовый отчет не пересобирается, а доступ после праздников клиент обновляет не сразу
WAIT_UNTIL = 10
TOP_ARTICLES = 3  # лучших статей месяца
# дня вклада статей нет, но сборщик его еще прочитает; сбой дня он тоже повторит
ARTICLES_LATE = frozenset({"days_missing", "error"})
RARE = wr.RARE  # показы в ответах ИИ Google дольше SILENT_UNTIL отчет не держат
BACKFILL_MONTHS = 3
RESEARCH_BACK = timedelta(days=93)  # столько до месяца ищем наборы с тем же разбором: авторам он отдается 62 дня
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
    "articles": "В части «Что сделали наши статьи» только страницы наших статей. Эти числа уже входят в числа всего "
                "сайта, складывать их не нужно.",
    "updates": "В этом месяце были обновления поиска (список ниже).",
}
GOOGLE_NOTES = ("pacific", "google_vs_metrika")
GOOGLE_SHARED = ("whole_site", "month_length", "articles")  # оговорки, верные и для чисел Google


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
    published = db.scalar(select(func.min(Publication.published_at))
                          .join(Article, Article.id == Publication.article_id).where(
        Publication.client_id == client_id, Publication.status == "published", Article.withdrawn_at.is_(None)))
    days = [d for d in (wr.first_collected(db, client_id), published and wr._msk(published)) if d is not None]
    return max(month_of(min(days)), SINCE) if days else None


def _lagging(db: Session, client_id, month: date, today: date) -> dict:
    """Источники, чьи числа за месяц еще могут дойти: {источник: дал ли он хоть один день этого месяца}. Отстал тот, у
    кого нет дня месяца или день пуст, но сборщик его еще перечитает (metric_days.reread_days): один такой день убирает
    сумму всего месяца. Истекший доступ Google тоже отставание: до входа ядро не показывает и собранные дни."""
    end = last_day(month)
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    conn, gconn = wr._connections(db, client_id)
    sources = wr._open_sources(db, client_id, site, conn, gconn)
    expired = {}
    if site is not None and gconn is not None and gconn.status == "needs_action":
        subjects = {key: sh.subject_of(key, site) for key in wr.GOOGLE_SOURCES}
        expired = {key: sh.norm_subject(subject) for key, subject in subjects.items() if subject}
    out = {}
    for key, subject in (sources | expired).items():
        late, rows = wr.days_late(db, client_id, key, subject, month, end, today)
        if late or key in expired:
            out[key] = any(r.data for r in rows.values())
    if "goals" in sources:
        # источники визитов пишет отдельный шаг сборщика; ни одной строки у счетчика: шаг не работал, его не ждем
        mine = (SiteTrafficDay.client_id == client_id, SiteTrafficDay.subject == sh.subject_of("goals", site),
                SiteTrafficDay.bucket == "total")
        days = db.scalar(select(func.count()).select_from(SiteTrafficDay).where(
            *mine, SiteTrafficDay.day.between(month, end)))
        if days < (end - month).days + 1 and db.scalar(select(func.count()).select_from(SiteTrafficDay).where(*mine)):
            out["traffic"] = days > 0
    if _articles_late(article_days.view(db, client_id, month, end, today=today, stored=True)):
        out["articles"] = False  # работал или нет, дольше SILENT_UNTIL весь отчет ради статей не держим
    return out


def _articles_late(view: dict) -> bool:
    """Не все дни вклада статей собраны или часть прочитана с прежними целями-заявками. Почти всегда сборщик их
    дочитает; пустые дни Google до первого показа сайта и удаленную в Метрике цель нет, тогда ждем зря, но не дольше
    SILENT_UNTIL. Статей, подключения или сайта нет: ждать нечего. Последний день месяца к READY_AFTER уже
    окончательный (article_contribution.LAG_DAYS)."""
    blocks = [view[s] for s in ("google_search", "metrika") if view[s] is not None]
    return any(b["reason"] in ARTICLES_LATE or b.get("leads_reason") == "no_data" for b in blocks)


def _ready(db: Session, client_id, month: date, today: date) -> bool:
    """Пора ли собирать месяц (сроки в начале файла)."""
    age = (today - last_day(month)).days
    if age < READY_AFTER or age >= WAIT_UNTIL:
        return age >= WAIT_UNTIL
    late = _lagging(db, client_id, month, today)
    return not late or (age >= SILENT_UNTIL and not any(worked for key, worked in late.items() if key != RARE))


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
            age = (today - last_day(month)).days
            out.append({"month": month, "action": "build" if _ready(db, client_id, month, today) else "wait",
                        "late": age > WAIT_UNTIL})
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


def _package(ctx: wr.Ctx) -> ServicePackage | None:
    """Пакет, по которому шла работа в этом месяце: последний начатый к концу месяца и не закрытый до его начала. Смена
    пакета между концом месяца и сборкой отчет не меняет."""
    for pkg in ctx.db.scalars(select(ServicePackage).where(
            ServicePackage.client_id == ctx.client_id, ServicePackage.started_on <= ctx.end)
            .order_by(ServicePackage.started_on.desc(), ServicePackage.created_at.desc())):
        if pkg.awaits_first_article:  # срок не начался: в отчете за месяц тарифа еще не было
            continue
        if pkg.closed_at is None or wr._msk(pkg.closed_at) >= ctx.week:
            return pkg
    return None


def _research(ctx: wr.Ctx) -> dict | None:
    """Чужие свежие материалы, которые посмотрели перед набором тем этого месяца, и темы из них
    (docs/TOPIC-RESEARCH.md)."""
    start, stop = (datetime.combine(d, datetime.min.time(), tzinfo=sh.MSK)
                   for d in (ctx.week, ctx.end + timedelta(days=1)))
    rows = ctx.db.execute(select(StrategyTopicSet.imported_at, StrategyTopicSet.topics).where(
        StrategyTopicSet.client_id == ctx.client_id, StrategyTopicSet.imported_at < stop,
        StrategyTopicSet.imported_at >= start - RESEARCH_BACK).order_by(StrategyTopicSet.imported_at.desc())).all()
    return topic_research.summary([r.topics for r in rows if r.imported_at >= start],
                                  [r.topics for r in rows if r.imported_at < start])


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
    pkg = _package(ctx)
    if pkg is not None:
        package = {"started_on": pkg.started_on.isoformat(), "ends_on": pkgs.last_day(pkg).isoformat(),
                   "articles": pkg.opening_balance + pkg.term_months * pkg.articles_per_month,
                   "published": sum(1 for d in site_days if d >= pkg.started_on)}
    return {"status": "ok", "body": {
        "items": items, "counts": dict(Counter(i["channel"] for i in items)), "site_total": len(site_days),
        "date_unknown": sum(1 for r in rows if r.published_at is None), "package": package, "research": _research(ctx)}}


def part_articles(ctx: wr.Ctx, google: bool) -> dict:
    """Что пришло через страницы наших статей за месяц (article_days, сумма дней) и три лучшие статьи. Числа Google и
    порядок статей с их учетом только в части Google: ее стирает отключение и не видит поддержка (решение 110)."""
    source = "google_search" if google else "metrika"
    got = article_days.view(ctx.db, ctx.client_id, ctx.week, ctx.end, hide_google=not google, today=ctx.today,
                            stored=True)
    block, reason = got[source], got["reason"]
    ok = block is not None and block["status"] == "ok"
    if block is not None:
        reason = "days_missing" if block["reason"] in ARTICLES_LATE else block["reason"]
    body: dict = {"reason": reason, "from": None, "to": None, "values": None, "site": None, "share": None, "top": []}
    if ok:
        body |= {k: block[k] for k in ("from", "to", "values", "site", "share")}
        body |= {k: block[k] for k in ("leads_reason", "unnamed") if k in block}
        keys = ("leads", "visits") + (("clicks",) if google else ())
        best: dict = {}  # адрес, который среди месяца перешел к другой статье, в списке один раз
        for a in got["top"]:
            if any(a[k] for k in keys):
                best.setdefault(a["url"], {k: a[k] for k in ("title", "url", "published_on", *keys)})
        body["top"] = list(best.values())[:TOP_ARTICLES]
    return {"status": "ok" if ok else "no_data", "body": body}


def part_ai_answers(ctx: wr.Ctx) -> dict:
    """Замеры ответов нейросетей, законченные в этом месяце. Замера не было: пустой список, а не ноль упоминаний.
    enabled: включен ли замер у клиента в день сборки, чтобы экран не путал «не включен» с «в этом месяце не было»."""
    systems = ai_results.of_period(ctx.db, ctx.client_id, ctx.week, ctx.end)
    return {"status": "ok" if any(s["named"] is not None for s in systems) else "no_data",
            "body": {"systems": systems, "enabled": ai_results.running(ctx.db, ctx.client_id)}}


def _codes(ctx: wr.Ctx, summary: dict, traffic: dict | None = None) -> list[str]:
    """Оговорки к числам, которые в отчете есть: о ненайденных числах отчет не говорит."""
    sources = summary["body"]["sources"]
    lines = [traffic["body"]["total"]] if traffic and traffic["body"]["total"] else []
    changes = [c for x in sources for c in (x["changes"] or {}).values()]
    changes += [c for x in lines for c in (x["change"] or {}).values()]
    has_now = bool(lines) or any(c["now"] is not None for c in changes)
    codes = ["whole_site"] if has_now else []
    if any(c["now"] is not None and c["before"] is not None for c in changes):
        codes.append("recalculated")
    if (ctx.end - ctx.week).days != (ctx.prev_end - ctx.prev_start).days and any(c["pct"] is not None for c in changes):
        codes.append("month_length")
    if lines or any(c["now"] is not None for x in sources if x["key"] == "goals"
                    for c in (x["changes"] or {}).values()):
        codes.append("metrika")
    return codes


def part_notes(ctx: wr.Ctx, summary: dict, traffic: dict, articles: dict) -> dict:
    codes = _codes(ctx, summary, traffic) + (["articles"] if articles["status"] == "ok" else [])
    events = search_updates.week_events(ctx.week, ctx.end, ctx.today)
    if events:
        codes.append("updates")
    return {"status": "ok", "body": {"notes": [{"code": c, "text": NOTES[c]} for c in codes],
                                     "updates": {"status": "no_data" if events is None else "ok",
                                                 "events": events or []}}}


def part_notes_google(ctx: wr.Ctx, summary: dict, general: dict, articles: dict) -> dict:
    """Оговорки чисел Google; общие (весь сайт, длина месяца) только если их нет в общей части."""
    said = {n["code"] for n in general["body"]["notes"]}
    codes = _codes(ctx, summary) + (["articles"] if articles["status"] == "ok" else [])
    notes = [{"code": c, "text": NOTES[c]} for c in codes if c in GOOGLE_SHARED and c not in said]
    notes += [n for n in wr.part_notes(ctx, True)["body"]["notes"] if n["code"] in GOOGLE_NOTES]
    return {"status": "ok" if notes else "no_data", "body": {"notes": notes}}


def build_parts(ctx: wr.Ctx) -> dict:
    yandex, google, traffic = part_summary(ctx, wr.PRIMARY), part_summary(ctx, wr.GOOGLE_SOURCES), part_traffic(ctx)
    articles, articles_google = part_articles(ctx, google=False), part_articles(ctx, google=True)
    notes = part_notes(ctx, yandex, traffic, articles)
    return {
        "header": {"status": "ok", "body": {
            "month": {"from": ctx.week.isoformat(), "to": ctx.end.isoformat()},
            "previous_month": {"from": ctx.prev_start.isoformat(), "to": ctx.prev_end.isoformat()},
            "built_on": ctx.today.isoformat(), "site": ctx.site.url if ctx.site is not None else None,
            "outlook": outlook.view(ctx.db, ctx.client_id, ctx.end)["text"]}},
        "materials": part_materials(ctx),
        "articles": articles,
        "articles_google": articles_google,
        "ai_answers": part_ai_answers(ctx),
        "summary_yandex": yandex,
        "summary_google": google,
        "traffic": traffic,
        "notes": notes,
        "notes_google": part_notes_google(ctx, google, notes, articles_google),
    }


# ---------- сборка ----------

def build_month(factory, client_id, month: date, today: date, late: bool = False, info: Counter | None = None) -> str:
    """Собрать и сохранить месяц одной транзакцией REPEATABLE READ под той же блокировкой клиента, что недельный отчет и
    стирание Google. Возвращает built, exists, busy или held. Ошибка любой части отменяет сборку целиком."""
    with factory() as db:
        db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        if not wr._locked(db, client_id):
            return "busy"
        if service_hold.is_held(db, client_id, service_hold.FULL):
            return "held"
        if db.get(MonthlyReportPart, (client_id, month, "header")) is not None:
            return "exists"
        # ядро при сбое чтения подключения Google считает его неподключенным; здесь это ошибка сборки
        conns.get(db, client_id, provider=conns.GOOGLE)
        ctx = wr.Ctx(db, client_id, month, today, wr._moment(), late, end=last_day(month),
                     prev_start=pkgs.add_months(month, -1))
        parts = build_parts(ctx)
        queued: Counter = Counter()
        as_of = {g: wr.data_as_of(ctx, g) for g in (False, True)}
        try:
            db.execute(insert(MonthlyReportPart).values([
                {"client_id": client_id, "month_start": month, "part": name, "google": name.endswith("_google"),
                 "status": p["status"], "body": p["body"], "rules_version": RULES_VERSION, "built_at": ctx.built_at,
                 "data_as_of": as_of[name.endswith("_google")], "late": late} for name, p in parts.items()]))
            if not late:
                wr._enqueue_report(db, client_id, month, parts, ctx.built_at, queued, as_of[False], period="month")
        except DBAPIError as e:
            if getattr(e.orig, "sqlstate", None) in ("40001", "23505"):  # собрал другой запуск или чат изменился
                return "exists"
            raise
        db.execute(delete(MonthlyReportPart).where(
            MonthlyReportPart.client_id == client_id,
            MonthlyReportPart.month_start < today - timedelta(days=sh.HISTORY_DAYS)))
        db.commit()
        if info is not None and queued["queue_error"]:  # остальные счетчики очереди месяца в итог не идут
            info["queue_error"] += queued["queue_error"]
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
    суточный вызов (alert_errors): сайты без значений."""
    counts, failed = Counter(), []
    today = today or wr._today()

    def fail(client_id, e: Exception) -> None:
        log.error("месячный отчет: клиент %s (%s)", client_id, type(e).__name__)
        counts["error"] += 1
        if client_id not in failed:
            failed.append(client_id)

    stop_at = deadline if deadline is not None else time.monotonic() + RUN_DEADLINE
    for client_id in _candidates(factory, today):
        if time.monotonic() > stop_at or counts["built"] >= RUN_BUILDS:
            counts["limit"] += 1
            break
        try:
            with factory() as db:
                plan = plan_client(db, client_id, today)
        except Exception as e:  # noqa: BLE001 - один клиент не останавливает остальных; значения не пишем
            fail(client_id, e)
            continue
        for act in plan:  # сбой одного месяца не мешает остальным месяцам клиента
            if act["action"] == "wait":
                counts["wait"] += 1
                continue
            try:
                counts[build_month(factory, client_id, act["month"], today, act["late"], counts)] += 1
            except Exception as e:  # noqa: BLE001 - то же
                fail(client_id, e)
    if failed and alert_errors:
        try:
            cards = [wr._card(factory, c, [("Отчет за месяц", "не собран")]) for c in failed]
            for message in alert_sites.listing(
                    "Echo AI, месячный отчет: сборка не удалась", ("Что", "Сейчас"), cards,
                    intro=("Следующий запуск повторит сборку (журнал echo-token-health).",),
                    line=lambda row: "- %s: %s." % row):
                notify(message)
        except Exception as e:  # noqa: BLE001 - оповещение не должно ронять запуск
            log.warning("месячный отчет: оповещение не ушло (%s)", type(e).__name__)
    return counts


def safe_run(factory, notify=alerts.send, alert_errors: bool = False, deadline: float | None = None) -> Counter:
    """Запуск, который не падает: сбой не должен останавливать сводки Telegram и проверку подключений."""
    try:
        counts = run(factory, notify, alert_errors, deadline)
        if counts["queue_error"]:  # здесь, а не в прогоне сводок: сборку запускает и token_health
            job_health.lost("queue_error")
        return counts
    except Exception as e:  # noqa: BLE001 - база недоступна и т. п.
        log.error("месячный отчет: запуск не удался (%s)", type(e).__name__)
        return Counter({"error": 1})


# ---------- чтение ----------

def upcoming(db: Session, client_id, today: date) -> dict:
    """Ближайший отчет, которого еще нет: {month, state, from, to}. state: collecting (месяц кончился, ждем дни
    источников), delayed (срок сборки прошел), later (месяц еще идет), no_data (нет ни чисел, ни материалов), held
    (обслуживание остановлено полностью, отчеты не собираются)."""
    first, last = first_month(db, client_id), last_complete_month(today)
    month, state = month_of(today), "later"
    if first is None:
        state = "no_data"
    elif first <= last and db.get(MonthlyReportPart, (client_id, last, "header")) is None:
        month = last
        state = "delayed" if (today - last_day(last)).days > WAIT_UNTIL else "collecting"
    elif first > month:
        month = first
    if service_hold.is_held(db, client_id, service_hold.FULL):
        state = "held"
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


def month_view(db: Session, client_id, month: date, hide_google: bool = False, hide_ai: bool = False) -> dict | None:
    """Отчет месяца или None. hide_google: режим «поддержка» и сотрудник в чужом кабинете, части Google без чисел и
    текста (решение 110). hide_ai: режим «поддержка», замеры нейросетей тоже закрыты, как их раздел."""
    rows = {r.part: r for r in db.scalars(select(MonthlyReportPart).where(
        MonthlyReportPart.client_id == client_id, MonthlyReportPart.month_start == month))}
    head = rows.get("header")
    if head is None:
        return None
    hidden = {"status": "no_data", "reason": "support_hidden", "body": None}
    parts = {name: hidden if (r.google and hide_google) or (name == "ai_answers" and hide_ai)
             else {"status": r.status, "body": r.body} for name, r in sorted(rows.items())}
    return {"month": month.isoformat()[:7], "built_at": head.built_at.isoformat(), "late": head.late,
            "data_as_of": head.data_as_of and head.data_as_of.isoformat(), "rules_version": head.rules_version,
            "parts": parts, "search_split": search_split.month_view(
                db, client_id, month, (head.body or {}).get("site"), _search_clicks(rows), hide_google)}


def _search_clicks(rows: dict) -> dict:
    """Все переходы из поиска за месяц и за прошлый, как они стоят в отчете: {"yandex": (число, число), ...}."""
    out = {}
    for system, part, key in (("yandex", "summary_yandex", "search"), ("google", "summary_google", "google_search")):
        row = rows.get(part)
        sources = ((row.body if row else None) or {}).get("sources", [])
        item: dict = next((s for s in sources if s.get("key") == key), {})
        out[system] = tuple(((item.get(k) or {}).get("values") or {}).get("clicks") for k in ("current", "previous"))
    return out
