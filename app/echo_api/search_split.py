"""Переходы из поиска по названию компании отдельно от остальных запросов (Issue #2055, docs/SEARCH-SPLIT.md).

Зачем: рост переходов от тех, кто и так искал компанию по названию, это не результат статей.
- Google делит запросы сам (brandedClassification), но только у сайтов с достаточным числом запросов. Не дал: «нет
  данных», не ноль.
- Яндекс не делит: правило brand_queries по строкам, которые собирает webmaster_collect. Здесь остаются только четыре
  числа, без текста запросов.
Два вида периода: last28 (окно сборщиков, для «Аналитики») и календарный месяц (для месячного отчета; собранный целиком
больше не меняется). За месяц Яндекс запросов может не дать, а мониторинг запросов помнит две недели по дням: дни
копятся здесь же (span ГГГГММДД) и складываются в месяц или в его часть, даты части показаны как есть.
Яндекс и Google не складываются. Пишется под замком строки подключения своей системы, поэтому
после отключения число не появится (стирают webmaster_queries.erase и connections.erase_google_data).
"""
import re
from datetime import date, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api import brief as brief_mod
from echo_api import connections as conns
from echo_api import domain_names as names
from echo_api import insights
from echo_api import service_package as pkgs
from echo_api import site_health as sh
from echo_api.brand_queries import Brand
from echo_api.models import AppUser, Client, Membership, SearchSplit, Site, SiteMetric, now

GOOGLE = False  # читать ли деление у Google: политика обещает сначала спросить согласие, решает владелец (2111)
LAST = "last28"
SINCE = date(2026, 11, 1)  # раньше не нужно: первый месячный отчет за декабрь сравнивается с ноябрем
LAG_DAYS = 3  # данные последних трех дней сервисы еще уточняют
RETRY_DAYS = 10  # столько после конца месяца повторяем неудачу, как ждет источники месячный отчет
STALE_DAYS = 7  # окно last28 не обновлялось дольше: не показываем
SOURCE = {"yandex": "search", "google": "google_search"}
GOOGLE_CLASSES = {"BRANDED": "brand", "NON_BRANDED": "other"}
DAY_LEN = 8  # длина span у дня: ГГГГММДД
DAYS_KEPT = 62  # столько храним дни Яндекса: месяц и время, пока его еще можно пересобрать
MIN_DAYS = 7  # меньше недели подряд за месяц не показываем
FIELDS = ("brand_shows", "brand_clicks", "other_shows", "other_clicks")


# ---------- запись ----------

def brand(db: Session, client_id) -> Brand:
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    brief = brief_mod.get(db, client_id)
    users = db.scalars(select(AppUser).join(Membership, Membership.user_id == AppUser.id)
                       .where(Membership.client_id == client_id))
    # регистрация называет проект именем человека или началом его почты (auth_service._first_project)
    people = [x for u in users for x in (u.display_name, u.yandex_login, *(
        (a or "").split("@")[0] for a in (u.email, u.yandex_email)))]
    return Brand(db.scalar(select(Client.name).where(Client.id == client_id)),
                 (site.url, site.webmaster_host_id) if site is not None else (),
                 brief.data if brief is not None else None, people)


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
              **dict.fromkeys((*FIELDS, "rule")), **(numbers or {})}
    db.execute(insert(SearchSplit).values(**values).on_conflict_do_update(
        index_elements=[SearchSplit.client_id, SearchSplit.system, SearchSplit.span], set_=values))
    if span != LAST:
        old = (now().date() - timedelta(days=sh.HISTORY_DAYS)).isoformat()[:7]
        db.execute(delete(SearchSplit).where(SearchSplit.client_id == client_id, SearchSplit.system == system,
                                             SearchSplit.span != LAST, SearchSplit.span < old))


def measure(db: Session, client_id, rows: list) -> tuple[dict | None, str]:
    """Строки ответа Яндекса -> числа или причина, по которой их нет. Считается до замка подключения: разбор сотен
    запросов не должен держать «Отключить»."""
    if not rows:
        return None, "empty"
    rule = brand(db, client_id)
    if rule.reason:
        return None, rule.reason
    return {**count(rows, rule), "rule": rule.mark()}, "ok"


def put_yandex(db: Session, client_id, span: str, host_id: str, period: tuple, numbers: dict | None,
               reason: str) -> str:
    """Записать итог measure. Возвращает исход для строки итога сбора: ok, empty, no_name, no_title или no_period."""
    if None in period:
        return "no_period"
    _put(db, client_id, "yandex", span, host_id, period, numbers, reason)
    if span == LAST:
        drop_old_days(db, client_id, now().date())  # новых дней может не быть, а срок у прежних вышел
    return reason


def known(db: Session, client_id, system: str, span: str, subject: str) -> bool:
    """Числа за этот период уже есть."""
    row = db.get(SearchSplit, (client_id, system, span))
    return row is not None and row.status == "ok" and row.subject == sh.norm_subject(subject)


def day_span(day: date) -> str:
    return day.strftime("%Y%m%d")


def whole_month(row: SearchSplit) -> bool:
    """Строка месяца собрана за весь месяц, а не за часть дней."""
    first = date.fromisoformat(row.span + "-01")
    return (row.period_from, row.period_to) == (first, pkgs.add_months(first, 1) - timedelta(days=1))


def daily(db: Session, client_id, got: dict, today: date) -> tuple[dict[date, dict], str | None]:
    """Ответ мониторинга запросов (дни у каждой строки) -> ({день: четыре числа}, отпечаток правила). Между первым и
    последним днем ответа день без запросов это ноль раскрытых запросов. Список прочитан не весь: дней не даем, иначе
    неполный ответ затер бы полный."""
    try:
        first, last = (date.fromisoformat(got[k] or "") for k in ("date_from", "date_to"))
    except ValueError:
        return {}, None
    rows = [r for r in got["rows"] if r.get("days")]
    first, last = max(first, today - timedelta(days=DAYS_KEPT)), min(last, today)
    if got.get("partial") or not rows or first > last:
        return {}, None
    rule = brand(db, client_id)
    if rule.reason:
        return {}, None
    out = {first + timedelta(days=n): dict.fromkeys(FIELDS, 0) for n in range((last - first).days + 1)}
    for row in rows:
        kind = "brand" if rule.named(row["query"]) else "other"
        for day, (shows, clicks) in row["days"].items():
            numbers = out.get(date.fromisoformat(day))
            if numbers is not None:
                numbers[f"{kind}_shows"] += shows
                numbers[f"{kind}_clicks"] += clicks
    return out, rule.mark()


def put_days(db: Session, client_id, host_id: str, days: dict[date, dict], mark: str | None, today: date) -> None:
    """Записать дни поверх прежних: последние дни Яндекс уточняет. Не фиксирует; замок подключения у вызывающего."""
    for day, numbers in days.items():
        _put(db, client_id, "yandex", day_span(day), host_id, (day, day), {**numbers, "rule": mark}, None)
    drop_old_days(db, client_id, today)


def drop_old_days(db: Session, client_id, today: date) -> None:
    db.execute(delete(SearchSplit).where(
        SearchSplit.client_id == client_id, SearchSplit.system == "yandex", func.length(SearchSplit.span) == DAY_LEN,
        SearchSplit.period_to < today - timedelta(days=DAYS_KEPT)))


def month_of_days(db: Session, client_id, host_id: str, first: date, last: date) -> tuple[tuple, dict] | None:
    """Месяц из накопленных дней: ((с, по), числа) за последние дни подряд, посчитанные одним правилом. None: дней
    подряд меньше MIN_DAYS."""
    spans = [day_span(first + timedelta(days=n)) for n in range((last - first).days + 1)]
    have = {r.period_from: r for r in db.scalars(select(SearchSplit).where(
        SearchSplit.client_id == client_id, SearchSplit.system == "yandex", SearchSplit.span.in_(spans),
        SearchSplit.subject == sh.norm_subject(host_id)))}
    if not have:
        return None
    end = start = max(have)
    while (before := have.get(start - timedelta(days=1))) is not None and before.rule == have[end].rule:
        start = before.period_from
    if (end - start).days + 1 < MIN_DAYS:
        return None
    rows = [r for day, r in have.items() if day >= start]
    return (start, end), {**{f: sum(getattr(r, f) for r in rows) for f in FIELDS}, "rule": have[end].rule}


def keep_part(db: Session, client_id, span: str, host_id: str, numbers: dict | None) -> bool:
    """Часть месяца Яндекса уже собрана, и новое чтение ее не заменяет: чисел в нем нет или оно про другой сайт."""
    row = db.get(SearchSplit, (client_id, "yandex", span))
    return row is not None and row.status == "ok" and (not numbers or row.subject != sh.norm_subject(host_id))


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


def months_due(db: Session, client_id, system: str, today: date) -> list[tuple[str, tuple[date, date]]]:
    """Какие месяцы пора собрать: последний закончившийся и тот, с которым его сравнивают. Удачный не перечитываем, даже
    если сайт сменился: отчет того месяца уже собран. Неудачный и собранный за часть дней повторяем раз в сутки до
    RETRY_DAYS после конца."""
    have = {r.span: r for r in db.scalars(select(SearchSplit).where(
        SearchSplit.client_id == client_id, SearchSplit.system == system))}
    out = []
    for back in (1, 2):
        first = pkgs.add_months(today.replace(day=1), -back)
        last = pkgs.add_months(first, 1) - timedelta(days=1)
        row = have.get(first.isoformat()[:7])
        if first < SINCE or (today - last).days < LAG_DAYS:
            continue
        if row is not None and (row.status == "ok" and whole_month(row) or (today - last).days > RETRY_DAYS):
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


def brand_growth_only(row: SearchSplit, before: SearchSplit | None, total: int | None, total_was: int | None) -> bool:
    """Переходов за месяц стало заметно больше, и все прибавившиеся по названию компании: остальных, вместе с теми, о
    которых система промолчала, не прибавилось. Чего-то не знаем: вывода нет."""
    if before is None or before.subject != row.subject or before.rule != row.rule:
        return False  # другой сайт, или название между месяцами сменилось и считали по-разному
    if not (whole_month(row) and whole_month(before)):
        return False  # часть месяца с целым не сравниваем
    brand_was, brand_now = before.brand_clicks, row.brand_clicks
    if brand_now is None or brand_was is None or total is None or total_was is None:
        return False
    # в месяцах разное число дней: прошлый приводим к длине этого
    scale = ((row.period_to - row.period_from).days + 1) / ((before.period_to - before.period_from).days + 1)
    was = total_was * scale
    return was >= insights.MIN_BASE["clicks"] and total > was and insights.notable(total, was) \
        and total - brand_now <= (total_was - brand_was) * scale


def _domain(address: str | None) -> str | None:
    """Домен из адреса сайта и из записи объекта: `https:x.ru:443`, `sc-domain:x.ru`, `https://x.ru/`."""
    host = re.sub(r"^(sc-domain:|https?:(//)?)", "", (address or "").strip().lower())
    try:
        return names.registrable_domain(names.ascii_domain(re.split(r"[/:?#]", host)[0]))
    except ValueError:
        return None


def _show(row: SearchSplit, total: int | None, growth: bool, partial: bool = False) -> dict:
    return {"status": row.status, "reason": row.reason, "from": row.period_from.isoformat(),
            "to": row.period_to.isoformat(), **{f: getattr(row, f) for f in FIELDS}, "total_clicks": total,
            "brand_growth_only": growth, "partial": partial}


def _rows(db: Session, client_id, spans: list[str]) -> dict:
    return {(r.system, r.span): r for r in db.scalars(select(SearchSplit).where(
        SearchSplit.client_id == client_id, SearchSplit.span.in_(spans)))}


def view(db: Session, client_id, hide_google: bool = False) -> dict:
    """{"yandex": ..., "google": ...} за последнее собранное окно. None: показать нечего (система не подключена, еще не
    собирали, сайт сменился). hide_google: режим «поддержка» (решение 110)."""
    rows = _rows(db, client_id, [LAST])
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    out: dict = {"yandex": None, "google": None}
    for system in out:
        row = rows.get((system, LAST))
        if row is None or site is None or (system == "google" and hide_google):
            continue
        conn = conns.get(db, client_id, provider=system)
        if conn is not None and conn.status == "active" and sh.subject_of(SOURCE[system], site) == row.subject \
                and (now() - row.fetched_at).days < STALE_DAYS:
            out[system] = _show(row, _total(db, client_id, row), False)
    return out


def month_view(db: Session, client_id, month: date, site_url: str | None, totals: dict,
               hide_google: bool = False) -> dict:
    """То же за месяц отчета. site_url: сайт, про который отчет собран; числа другого сайта в него не попадают.
    totals: {"yandex": (все переходы месяца, прошлого месяца), ...} из частей отчета."""
    spans = [month.isoformat()[:7], pkgs.add_months(month, -1).isoformat()[:7]]
    rows = _rows(db, client_id, spans)
    out: dict = {"yandex": None, "google": None}
    for system in out:
        row = rows.get((system, spans[0]))
        if row is None or (system == "google" and hide_google) or _domain(row.subject) is None \
                or _domain(row.subject) != _domain(site_url):
            continue
        total, total_was = totals.get(system, (None, None))
        partial = not whole_month(row)  # все переходы известны только за целый месяц: с частью дней их не сравнить
        out[system] = _show(row, None if partial else total,
                            brand_growth_only(row, rows.get((system, spans[1])), total, total_was), partial)
    return out
