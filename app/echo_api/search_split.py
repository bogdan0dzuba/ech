"""Переходы из поиска по названию компании отдельно от остальных запросов (Issue #2055, docs/SEARCH-SPLIT.md).

Зачем: рост переходов от тех, кто и так искал компанию по названию, это не результат статей.
- Google делит запросы сам (brandedClassification), но только у сайтов с достаточным числом запросов. Не дал: «нет
  данных», не ноль.
- Яндекс не делит: правило brand_queries по строкам, которые собирает webmaster_collect. Здесь остаются только четыре
  числа, без текста запросов.
Два вида периода: last28 (окно сборщиков, для «Аналитики») и календарный месяц (для месячного отчета; удачно собранный
больше не меняется). Яндекс и Google не складываются. Пишется под замком строки подключения своей системы, поэтому
после отключения число не появится (стирают webmaster_queries.erase и connections.erase_google_data).
"""
from datetime import date, timedelta

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api import brief as brief_mod
from echo_api import connections as conns
from echo_api import insights
from echo_api import service_package as pkgs
from echo_api import site_health as sh
from echo_api.brand_queries import Brand
from echo_api.models import Client, SearchSplit, Site, SiteMetric, now

LAST = "last28"
SINCE = date(2026, 11, 1)  # раньше не нужно: первый месячный отчет за декабрь сравнивается с ноябрем
LAG_DAYS = 3  # данные последних трех дней сервисы еще уточняют
RETRY_DAYS = 10  # столько после конца месяца повторяем неудачу, как ждет источники месячный отчет
STALE_DAYS = 7  # окно last28 не обновлялось дольше: не показываем
SOURCE = {"yandex": "search", "google": "google_search"}
GOOGLE_CLASSES = {"BRANDED": "brand", "NON_BRANDED": "other"}
FIELDS = ("brand_shows", "brand_clicks", "other_shows", "other_clicks")


# ---------- запись ----------

def brand(db: Session, client_id) -> Brand:
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    brief = brief_mod.get(db, client_id)
    return Brand(db.scalar(select(Client.name).where(Client.id == client_id)),
                 (site.url, site.webmaster_host_id) if site is not None else (),
                 brief.data if brief is not None else None)


def count(rows: list, rule: Brand) -> dict:
    """Строки ответа Яндекса -> четыре числа. Переходов нет хоть у одной строки группы: их сумма неизвестна."""
    out: dict[str, int | None] = dict.fromkeys(FIELDS, 0)
    for row in rows:
        kind = "brand" if rule.named(row["query"]) else "other"
        for field, key in (("shows", "shows"), ("clicks", "clicks")):
            total, value = out[f"{kind}_{field}"], row.get(key)
            out[f"{kind}_{field}"] = None if total is None or value is None else total + value
    return out


def _put(db: Session, client_id, system: str, span: str, subject: str, period: tuple[date, date],
         numbers: dict | None, reason: str | None) -> None:
    """Не фиксирует транзакцию. Замок строки подключения уже у вызывающего."""
    values = {"client_id": client_id, "system": system, "span": span, "subject": sh.norm_subject(subject),
              "status": "ok" if numbers else "no_data", "reason": None if numbers else reason,
              "period_from": period[0], "period_to": period[1], "fetched_at": now(),
              **(numbers or dict.fromkeys(FIELDS))}
    db.execute(insert(SearchSplit).values(**values).on_conflict_do_update(
        index_elements=[SearchSplit.client_id, SearchSplit.system, SearchSplit.span], set_=values))
    if span != LAST:
        old = (now().date() - timedelta(days=sh.HISTORY_DAYS)).isoformat()[:7]
        db.execute(delete(SearchSplit).where(SearchSplit.client_id == client_id, SearchSplit.system == system,
                                             SearchSplit.span != LAST, SearchSplit.span < old))


def put_yandex(db: Session, client_id, span: str, host_id: str, period: tuple, rows: list) -> str:
    """Посчитать и записать. Возвращает исход для строки итога сбора: ok, empty, no_name или no_period."""
    if None in period:
        return "no_period"
    rule = brand(db, client_id) if rows else None
    reason = "empty" if rule is None else None if rule else "no_name"
    _put(db, client_id, "yandex", span, host_id, period, count(rows, rule) if rule else None, reason)
    return reason or "ok"


def put_google(db: Session, client_id, span: str, site_url: str, period: tuple, got: dict | None) -> str:
    """got: ответ google_api.gsc_brand_split. Группы, о которой Google промолчал, мы не знаем: None, не ноль."""
    numbers = None
    if got:
        numbers = dict.fromkeys(FIELDS)
        for name, kind in GOOGLE_CLASSES.items():
            if name in got:
                numbers |= {f"{kind}_shows": got[name]["impressions"], f"{kind}_clicks": got[name]["clicks"]}
    _put(db, client_id, "google", span, site_url, period, numbers, "few_data")
    return "ok" if numbers else "few_data"


def months_due(db: Session, client_id, system: str, subject: str, today: date) -> list[tuple[str, tuple[date, date]]]:
    """Какие месяцы пора собрать: последний закончившийся и тот, с которым его сравнивают. Удачный не перечитываем,
    неудачный повторяем раз в сутки до RETRY_DAYS после конца месяца."""
    have = {r.span: r for r in db.scalars(select(SearchSplit).where(
        SearchSplit.client_id == client_id, SearchSplit.system == system, SearchSplit.span != LAST))}
    out = []
    for back in (1, 2):
        first = pkgs.add_months(today.replace(day=1), -back)
        last = pkgs.add_months(first, 1) - timedelta(days=1)
        row = have.get(first.isoformat()[:7])
        if first < SINCE or (today - last).days < LAG_DAYS:
            continue
        if row is not None and row.subject == sh.norm_subject(subject) and (
                row.status == "ok" or (today - last).days > RETRY_DAYS):
            continue
        out.append((first.isoformat()[:7], (first, last)))
    return out


# ---------- чтение ----------

def _total(db: Session, client_id, row: SearchSplit) -> int | None:
    """Все переходы сайта за то же окно: у запросов, которых система не раскрыла, группы нет."""
    m = db.get(SiteMetric, (client_id, SOURCE[row.system]))
    if m is None or not m.data or m.subject != row.subject or m.period_from is None or m.period_to is None:
        return None
    if (sh.history_day(m.period_from, m.fetched_at), sh.history_day(m.period_to, m.fetched_at)) \
            != (row.period_from, row.period_to):
        return None
    return m.data.get("clicks")


def brand_growth_only(row: SearchSplit, before: SearchSplit | None) -> bool:
    """Переходов стало заметно больше, а по запросам без названия компании заметного роста нет."""
    if before is None or before.subject != row.subject:
        return False
    brand_now, other_now, brand_was, other_was = (
        row.brand_clicks, row.other_clicks, before.brand_clicks, before.other_clicks)
    if brand_now is None or other_now is None or brand_was is None or other_was is None:
        return False
    # в месяцах разное число дней: прошлый приводим к длине этого
    scale = ((row.period_to - row.period_from).days + 1) / ((before.period_to - before.period_from).days + 1)
    total, was, was_other = brand_now + other_now, (brand_was + other_was) * scale, other_was * scale
    if was < insights.MIN_BASE["clicks"] or total <= was or not insights.notable(total, was):
        return False
    return other_now <= was_other or (was_other > 0 and not insights.notable(other_now, was_other))


def view(db: Session, client_id, month: date | None = None, hide_google: bool = False) -> dict:
    """{"yandex": ..., "google": ...}: числа за последнее окно или за месяц. None: показать нечего (система не
    подключена, еще не собирали, сайт сменился). hide_google: режим «поддержка» (решение 110)."""
    spans = [LAST] if month is None else [month.isoformat()[:7], pkgs.add_months(month, -1).isoformat()[:7]]
    rows = {(r.system, r.span): r for r in db.scalars(select(SearchSplit).where(
        SearchSplit.client_id == client_id, SearchSplit.span.in_(spans)))}
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    out: dict = {"yandex": None, "google": None}
    for system in out:
        row = rows.get((system, spans[0]))
        if row is None or (system == "google" and hide_google):
            continue
        if month is None:
            conn = conns.get(db, client_id, provider=system)
            subject = sh.subject_of(SOURCE[system], site) if site is not None else None
            if conn is None or conn.status != "active" or subject != row.subject \
                    or (now() - row.fetched_at).days >= STALE_DAYS:
                continue
        out[system] = {"status": row.status, "reason": row.reason, "from": row.period_from.isoformat(),
                       "to": row.period_to.isoformat(), **{f: getattr(row, f) for f in FIELDS},
                       "total_clicks": _total(db, client_id, row) if month is None else None,
                       "brand_growth_only": month is not None
                       and brand_growth_only(row, rows.get((system, spans[1])))}
    return out
