"""Числа одного дня и периоды 28 дней, 90 дней и «с начала сотрудничества» (Issue #643, решение 148).

Дополняет историю по дням (Issue #602, решение 136): точки вида `grain = day` в site_metric_history. Из сумм окна
сборщика (28 дней, `grain = window`) периоды не считаются: скользящие окна не складываются; периоды считаются только из
чисел одного дня.

Кто пишет точки `day`:
- сборщик Вебмастера из того же ответа истории запросов, из которого он считает окно 28 дней (лишних вызовов нет),
  происхождение observed;
- задание `run` этого модуля (из token_health после Метрики и Вебмастера, свой замок и предел времени, решение 124):
  у каждого источника с числами по дням (DAY_SOURCES) смотрит, каких дней за DEPTH_DAYS не хватает (и не пусты ли
  последние REFRESH_DAYS дней), и если не хватает, одним запросом с разрезом по дням читает диапазон. Первое заполнение
  нового объекта (подключение, смена счетчика, сайта или ресурса) это догрузка: origin backfilled; дни новее последнего
  известного дня этого объекта: observed. Наблюденное догрузка не затирает никогда (условие в самом INSERT);
- то же задание дочитывает заявки (fill_leads, Issue #2005): цели-заявки выбрали позже, чем собрали дни. За последние
  LEADS_BACK_DAYS дней заполняется пустое поле заявок; остальные числа дня не меняются. Заявки, записанные по прежнему
  набору сервера, пересчитываются по нынешнему, только если число не стало меньше (Issue #2086).

Правила (AGENTS.md, «Честность»; решения 110, 136):
- день, за который сервис строки не прислал (Google и Метрика так отдают и день без показов или визитов, и день без
  данных), это «проверено, чисел нет»: точка с пустыми числами, нулем не считается; период с таким днем дает «нет
  данных» по этому числу (`days_empty`), частичная сумма не показывается;
- исключение (решение 805): день без строки МЕЖДУ днями, за которые сервис числа прислал (раньше него есть день
  с числами в ответе или в базе, позже него есть день с числами в том же ответе), это ноль от самого сервиса: данные
  за более поздний день уже готовы, значит этот день обработан, и сервис за него показов или визитов не насчитал.
  Так Google, Метрика и Вебмастер отдают дни без активности у малого сайта; без этого один тихий день прятал итог
  всего периода. Дни до первой строки (сервиса или счетчика еще не было) и после последней (данные дня могут прийти
  позже) остаются «проверено, чисел нет»;
- нет точки за день (не собирали, сбой): «нет данных», `days_missing`;
- CTR периода считается из сумм кликов и показов, средняя позиция взвешивается показами (не складываются и не
  усредняются по дням); пользователи GA4 по дням не складываются в пользователей периода: у периода null;
- заявки периода только если каждый день посчитан по нынешнему набору целей (как site_health.history_values);
- ноль заявок за прошлый день пишется, только если цель тогда уже считала (`leads_since`): цель, заведенная вручную
  вчера, за прошлый месяц тоже отдает 0, а это «нет данных» (Issue #2086). У автоцелей Метрики ноль честный: Метрика
  заводит их сама после первого события;
- «с начала сотрудничества»: средний месяц (30 дней) с даты начала против исходного среза (нулевая точка, решение 85)
  с пометкой «без контрольного сравнения»; дата начала из открытого пакета услуги (#601), пакета нет: «нет данных»;
- визиты без роботов дня, у которого они не записались, а все визиты есть, дочитываются отдельно (fill_humans,
  Issue #2166): день без визитов это 0 людей, день без строки в отчете с фильтром тоже 0, если за другие дни того же
  отчета строки есть;
- полная остановка обслуживания клиента (service_hold, #627: одобренная или просроченная заявка на удаление, закрыт,
  удален) останавливает и это задание, как сборщики;
- кто и что видит, решает site_health.gate; числа Google в режиме «поддержка» скрыты (hide_google). Значения в журнал
  не пишутся, только коды и счетчики.
"""
import hashlib
import logging
import sys
import time
from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from functools import partial

from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api import connections as conns
from echo_api import crypto, lead_goals, service_hold, site_baseline
from echo_api import google_api as ga
from echo_api import google_metrics as gm
from echo_api import google_oauth as go
from echo_api import metric_history as mh
from echo_api import site_health as sh
from echo_api import webmaster as wm
from echo_api import webmaster_sitemap as sm
from echo_api import yandex_api as ya
from echo_api import yandex_oauth as y
from echo_api.collect_budget import CLIENT_LIMIT, Budget, ClientTimeout
from echo_api.collect_run import client_token, day_turn, each_client
from echo_api.models import Connection, ServicePackage, Site, SiteMetricHistory, SiteTrafficDay, WmSync, now

log = logging.getLogger("echo_api.metric_days")

GRAIN = "day"
# источники с числами по дням и задержка окончательных данных (как у сборщиков: Метрика, Вебмастер, Search Console
# до «сегодня минус 3 дня», GA4 до «вчера»)
DAY_SOURCES = {"search": 3, "goals": 3, "google_search": 3, "google_genai": 3, "google_traffic": 1}
GOOGLE_DAY = ("google_search", "google_genai", "google_traffic")
NO_ROWS = frozenset(sh.NO_ROWS_REASON.values())  # причины «сервис ответил без строк» (решение 876)
PERIODS = {"28": 28, "90": 90}
DEPTH_DAYS = 180  # глубина догрузки: период 90 дней и прежний такой же для сравнения
REFRESH_DAYS = 7  # пустые последние дни перечитываются (данные дня могут прийти позже)
HUMANS_SPAN = 28  # дней в отчете без роботов: строки соседних дней доказывают, что день без строки это 0 людей
LEADS_BACK_DAYS = 14  # дочитывание заявок: неделя отчета в среду и прошлая, с которой она сравнивается
DAYS_MAX = 400  # дней в одном запросе (google_api.DAILY_MAX_ROWS, yandex_api.METRIKA_DAILY_LIMIT)
MONTH_DAYS = 30  # «средний месяц» периода «с начала»
START_MIN_DAYS = 28  # «с начала» считается, когда с даты начала есть не меньше 28 дней чисел
WM_MIN_WAIT = 60  # секунд паузы после 429 Вебмастера, как webmaster_collect.MIN_WAIT
LOCK_NS = 643_001  # advisory-блокировка задания на клиента (свое пространство, сборщики ее не касаются)
RUN_DEADLINE = 10 * 60
ADDITIVE = {
    "search": ("impressions", "clicks"),
    "google_search": ("impressions", "clicks"),
    "google_genai": ("impressions", "clicks"),
    "google_traffic": ("sessions",),
    "goals": ("visits_no_robots", "visits", "leads"),
}
NOT_ADDITIVE = {"google_traffic": ("users",)}  # уникальные пользователи дня не складываются в пользователей периода


class DaysError(ValueError):
    """Неверный запрос периода (источник без чисел по дням, неизвестный период): маршрут отвечает 422."""


# ---------- запись ----------

def _today() -> date:
    return now().astimezone(sh.MSK).date()


def remember_days(db: Session, client_id, source: str, subject: str, days: dict, origin: str,
                  fetched_at: datetime) -> int:
    """Записать числа по дням: {date: {числа} или None (проверено, строк нет)}. Проверка каталогом site_health
    (_clean, согласованность); один неверный день отклоняет всю пачку (MetricError): ответ, в котором есть
    невозможный день, не принимается частями. День позже сегодняшнего по Москве не принимается.
    Наблюденное (observed) заменяет догруженное и более раннее наблюденное; догруженное (backfilled) заменяет только
    догруженное и никогда наблюденное. Сессию не фиксирует. Возвращает число строк в пачке."""
    if source not in DAY_SOURCES or origin not in ("observed", "backfilled"):
        raise sh.MetricError("unknown_source")
    if not isinstance(subject, str) or not sh.norm_subject(subject) or len(subject) > 300:
        raise sh.MetricError("bad_subject")
    sh._check_time(fetched_at, now(), sh.FUTURE_SLACK)
    if fetched_at is None:
        raise sh.MetricError("bad_attempt")
    today = _today()
    rows = []
    for day, data in days.items():
        if not isinstance(day, date) or isinstance(day, datetime) or day > today:
            raise sh.MetricError("bad_period")
        clean = {} if data is None else sh._clean(source, data)
        sh._check_consistency(source, clean)
        if all(v is None for v in clean.values()):
            clean = {}
        rows.append({"client_id": client_id, "source": source, "subject": sh.norm_subject(subject), "day": day,
                     "grain": GRAIN, "origin": origin, "data": clean, "period_from": None, "period_to": None,
                     "fetched_at": fetched_at})
    if not rows:
        return 0
    stmt = insert(SiteMetricHistory).values(rows)
    if origin == "observed":
        cond = (SiteMetricHistory.origin == "backfilled") | (SiteMetricHistory.fetched_at <= stmt.excluded.fetched_at)
    else:
        cond = (SiteMetricHistory.origin == "backfilled") & (SiteMetricHistory.fetched_at <= stmt.excluded.fetched_at)
    db.execute(stmt.on_conflict_do_update(
        constraint="uq_site_metric_history_day",
        set_={k: getattr(stmt.excluded, k) for k in ("data", "fetched_at", "origin")}, where=cond))
    cutoff = today - timedelta(days=sh.HISTORY_DAYS)
    db.execute(delete(SiteMetricHistory).where(SiteMetricHistory.client_id == client_id,
                                               SiteMetricHistory.source == source, SiteMetricHistory.day < cutoff))
    return len(rows)


def remember_days_safely(factory, client_id, source: str, subject: str, days: dict, origin: str,
                         fetched_at: datetime) -> bool:
    """Отдельная транзакция: сбой записи чисел дня не трогает остальное (сборщик Вебмастера). Значения не логируются."""
    with factory() as db:
        try:
            remember_days(db, client_id, source, subject, days, origin, fetched_at)
            db.commit()
            return True
        except Exception:  # noqa: BLE001 - числа одного дня не должны ронять сбор
            db.rollback()
            log.warning("числа дня: источник %s не записан (%s)", source, type(sys.exc_info()[1]).__name__)
            return False


# ---------- чтение и периоды ----------

def day_rows(db: Session, client_id, source: str, subject: str | None, first: date, last: date,
             grain: str = GRAIN) -> dict:
    rows = db.scalars(select(SiteMetricHistory).where(
        SiteMetricHistory.client_id == client_id, SiteMetricHistory.source == source,
        SiteMetricHistory.subject == subject, SiteMetricHistory.grain == grain,
        SiteMetricHistory.day >= first, SiteMetricHistory.day <= last))
    return {r.day: r for r in rows}


def _values(row: SiteMetricHistory, source: str, site: Site | None) -> dict | None:
    """Числа дня для периода (без служебных; заявки только по нынешнему набору целей) или None, если строку читать
    нельзя (ручная правка): такой день считается пропущенным."""
    try:
        if not isinstance(row.data, dict):
            raise sh.MetricError("unknown_key")
        clean = sh._clean(source, {k: v for k, v in row.data.items()
                                   if k not in sh.LEGACY_METRICS.get(source, ())})
    except sh.MetricError:
        return None
    return sh.history_values(source, site, clean)


def aggregate(source: str, rows: dict, first: date, last: date, site: Site | None) -> dict:
    """Числа периода first..last из точек дня. Число периода есть, только если оно есть у каждого дня периода."""
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    missing = empty = backfilled = 0
    per_day = []
    for d in days:
        row = rows.get(d)
        vals = None if row is None else _values(row, source, site)
        if vals is None:
            missing += 1
            continue
        if row.origin == "backfilled":
            backfilled += 1
        if all(v is None for v in vals.values()):
            empty += 1
        per_day.append(vals)
    complete = len(per_day) == len(days)
    out = {}
    keys = [m[0] for m in sh.public_metrics(source)]

    def total(key):
        if not complete or any(v.get(key) is None for v in per_day):
            return None
        return sum(v[key] for v in per_day)

    for key in ADDITIVE[source]:
        if key in keys:
            out[key] = total(key)
    for key in NOT_ADDITIVE.get(source, ()):
        out[key] = None
    shows = out.get("impressions")
    if "ctr" in keys:
        clicks = out.get("clicks")
        out["ctr"] = round(clicks * 100 / shows, 2) if shows and clicks is not None else None
    if "avg_position" in keys:
        out["avg_position"] = None
        if shows:
            weighted = [(v["impressions"], v.get("avg_position")) for v in per_day if v["impressions"] > 0]
            if all(p is not None for _, p in weighted):
                avg = sum(w * p for w, p in weighted) / shows
                out["avg_position"] = round(avg, 2) if avg >= 1 else None
    out = {k: out.get(k) for k in keys}
    return {"from": first.isoformat(), "to": last.isoformat(), "days": len(days), "values": out,
            "days_missing": missing, "days_empty": empty, "days_backfilled": backfilled}


def day_points(source: str, rows: dict, first: date, last: date, site: Site | None) -> list:
    """Ряд графика за тот же период, что и числа периода (Issue #808): по точке на каждый день first..last.
    state: ok (числа дня), empty (сервис строки не прислал: «проверено, чисел нет»), missing (точки нет: не собирали,
    сбой, нечитаемая строка). У empty и missing values = null: линия рвется, ноль не подставляется. Ноль внутри
    values это ноль самого сервиса (решение 805), а не подстановка."""
    keys = [m[0] for m in sh.public_metrics(source)]
    out = []
    for i in range((last - first).days + 1):
        d = first + timedelta(days=i)
        row = rows.get(d)
        vals = None if row is None else _values(row, source, site)
        if vals is None:
            out.append({"day": d.isoformat(), "state": "missing", "values": None})
        elif all(vals.get(k) is None for k in keys):
            out.append({"day": d.isoformat(), "state": "empty", "values": None})
        else:
            out.append({"day": d.isoformat(), "state": "ok", "values": {k: vals.get(k) for k in keys}})
    return out


def _changes(source: str, cur: dict, prev: dict) -> dict:
    return mh._changes(source, {"values": cur["values"]}, {"values": prev["values"]})


def _baseline(db: Session, client_id, source: str, subject: str, site: Site | None) -> dict | None:
    """Исходный срез источника (решение 85) на средний месяц: наблюдение ok того же объекта, без разрезов, с периодом.
    Счетные числа приводятся к MONTH_DAYS дням, доли и позиция как есть. None: среза нет или он не подходит."""
    if source not in ("search", "goals"):
        return None  # у Google в исходном срезе своего источника нет (ck_site_baseline_item_source)
    base = site_baseline.baseline_of(db, client_id)
    if base is None:
        return None
    items = [i for i in site_baseline.effective_items(db, base.id)
             if i.source == source and i.status == "ok" and sh.norm_subject(i.subject or "") == subject
             and (i.region, i.query, i.device) in ((None, None, None), ("all", "all", "all"))
             and i.period_from is not None and i.period_to is not None and isinstance(i.data, dict)]
    if not items:
        return None
    item = max(items, key=lambda i: i.recorded_at)
    try:
        values = sh.history_values(source, site, sh._clean(source, {k: v for k, v in item.data.items()
                                                                    if k not in sh.LEGACY_METRICS.get(source, ())}))
    except sh.MetricError:
        return None
    first = sh._aware(item.period_from).astimezone(sh.MSK).date()
    last = sh._aware(item.period_to).astimezone(sh.MSK).date()
    length = (last - first).days + 1
    if length < 1:
        return None
    keys = [m[0] for m in sh.public_metrics(source)]
    out = {}
    for key in keys:
        v = values.get(key)
        if v is not None and key in ADDITIVE[source]:
            v = round(v * MONTH_DAYS / length)
        out[key] = v
    return {"from": first.isoformat(), "to": last.isoformat(), "days": length, "values": out}


def _per_month(source: str, agg: dict) -> dict:
    out = {}
    for key, v in agg["values"].items():
        if v is not None and key in ADDITIVE[source]:
            v = round(v * MONTH_DAYS / agg["days"])
        out[key] = v
    return dict(agg, values=out, scale="month")


def start_date(db: Session, client_id) -> date | None:
    """Дата начала сотрудничества: самое раннее начало в непрерывной цепочке пакетов услуги (#601), которая кончается
    открытым пакетом. Замена пакета (смена тарифа, closed_reason replaced) сотрудничество не прерывает: «с начала»
    остается от первого пакета цепочки; снятый пакет (ended) цепочку обрывает, новый пакет после него это новое начало.
    Пакет, замененный до своего начала (так админ переносит старт), даты не дает. Открытого пакета нет: None, ответ
    «нет данных» с причиной start_unknown."""
    rows = list(db.scalars(select(ServicePackage).where(ServicePackage.client_id == client_id)
                           .order_by(ServicePackage.created_at.desc(), ServicePackage.started_on.desc())))
    if not rows or rows[0].closed_at is not None:
        return None
    start = rows[0].start_day  # тариф ждет первой статьи: числа видны со дня назначения
    for pkg in rows[1:]:
        if pkg.closed_reason != "replaced":
            break
        if pkg.started_on <= sh._aware(pkg.closed_at).astimezone(sh.MSK).date():
            start = min(start, pkg.started_on)  # замененный пакет успел начаться: сотрудничество шло с его даты
        # пакет, замененный до своего начала (перенос старта), датой начала не считается, но цепочку не обрывает
    return start


def periods(db: Session, client_id, key: str, period: str, start: date | None = None,
            upto: date | None = None, custom: tuple | None = None) -> dict:
    """Ответ GET /api/site/health/periods: числа источника за период из точек дня и сравнение. Только чтение.
    upto: последний день, который читается (недельный отчет, Issue #719: «с начала» на воскресенье недели, а не на
    день сборки); по умолчанию сегодня по Москве. custom: (первый, последний день) периода «custom»: произвольный
    диапазон дат (Issue #865), прежний период той же длины сравнивается как у 28 и 90 дней."""
    if key not in DAY_SOURCES:
        raise DaysError("not_daily_source")
    if period not in (*PERIODS, "start", "custom"):
        raise DaysError("bad_period")
    if (period == "custom") != (custom is not None):
        raise DaysError("bad_range")
    spec = sh.SOURCES[key]
    body = {"source": key, "title": spec["title"], "origin": spec["origin"], "period": period, "status": "no_data",
            "reason": None, "metrics": [{"key": m[0], "label": m[1], "unit": m[2]} for m in sh.public_metrics(key)],
            "current": None, "previous": None, "changes": None, "compare_reason": None, "no_control": None,
            "days": [], "previous_days": []}
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    conn = conns.get(db, client_id)
    gconn = conns.get(db, client_id, provider=conns.GOOGLE) if spec["needs"] in sh.GOOGLE_NEEDS else None
    closed = sh.gate(key, site, conn, gconn)
    if closed is not None:
        body.update(status=closed["status"], reason=closed["reason"])
        return body
    subject = sh.subject_of(key, site)
    newest = db.scalar(select(SiteMetricHistory.day).where(
        SiteMetricHistory.client_id == client_id, SiteMetricHistory.source == key,
        SiteMetricHistory.subject == subject, SiteMetricHistory.grain == GRAIN,
        SiteMetricHistory.day <= (upto or _today())).order_by(SiteMetricHistory.day.desc()).limit(1))
    if newest is None:
        # дней еще нет: если сбор источника сам отказал (нет прав, сбой Яндекса или Google), причина его, а не
        # «не собирались» (у Лиды Вебмастер подключен, а Яндекс отказывал в чтении: карточка писала «сбор не подключен»)
        stored = sh._stored_source(db, client_id, key, site, conn, gconn)
        if stored["status"] == "pending" or (stored["status"] in ("ok", "stale")
                                             and key in sh._first_collect_keys(client_id)):
            # первый сбор идет (first_collect): итоги или числа по дням появятся через несколько минут
            body.update(status="pending", reason="first_collect")
        elif stored["status"] in ("error", "action_required") or (
                stored["status"] == "no_data" and (key not in sh.GOOGLE_KEYS or stored.get("reason") in NO_ROWS)
                and stored.get("reason") not in (None, "not_collected_yet", "no_numbers")):
            # сервис ответил без строк (Метрика без единого визита за окно, Google без строк): та же причина, что у
            # «Здоровья сайта», а не «числа по дням еще не собраны» (решение 876)
            body.update(status=stored["status"], reason=stored.get("reason"))
        else:
            body["reason"] = "days_not_collected_yet" if stored["status"] in ("ok", "stale") else "not_collected_yet"
        return body
    last = newest
    if period == "start":
        start = start if start is not None else start_date(db, client_id)
        if start is None:
            body["reason"] = "start_unknown"
            return body
        if (last - start).days + 1 < START_MIN_DAYS:
            body["reason"] = "too_early"  # меньше 28 дней с начала: средний месяц из нескольких дней не строим
            if start <= last:
                # итога нет, но дни с начала работы график показать может (Issue #808)
                body["days"] = day_points(key, day_rows(db, client_id, key, subject, start, last), start, last, site)
            return body
        oldest = db.scalar(select(SiteMetricHistory.day).where(
            SiteMetricHistory.client_id == client_id, SiteMetricHistory.source == key,
            SiteMetricHistory.subject == subject, SiteMetricHistory.grain == GRAIN)
            .order_by(SiteMetricHistory.day.asc()).limit(1))
        if oldest is not None and start < oldest:
            body["reason"] = "start_before_history"  # начало раньше всей прочитанной истории (глубина догрузки)
            return body
        rows = day_rows(db, client_id, key, subject, start, last)
        cur = _per_month(key, aggregate(key, rows, start, last, site))
        body["current"] = cur
        body["days"] = day_points(key, rows, start, last, site)
        body["no_control"] = True  # «с начала» сравнивается с нулевой точкой без контрольной группы и периода
        base = _baseline(db, client_id, key, subject, site)
        if base is None:
            body["compare_reason"] = "no_baseline"
        else:
            body["previous"] = base
            body["changes"] = _changes(key, cur, base)
    else:
        if custom is not None:
            first, last = custom
            n = (last - first).days + 1
        else:
            n = PERIODS[period]
            first = last - timedelta(days=n - 1)
        rows = day_rows(db, client_id, key, subject, first - timedelta(days=n), last)
        cur = aggregate(key, rows, first, last, site)
        prev = aggregate(key, rows, first - timedelta(days=n), first - timedelta(days=1), site)
        body["current"], body["previous"] = cur, prev
        body["days"] = day_points(key, rows, first, last, site)  # те же дни, что у чисел периода (Issue #808)
        # дни прошлого периода той же длины: пунктир на графике «Аналитики» (Issue 865); у «с начала» прошлого ряда нет
        body["previous_days"] = day_points(key, rows, first - timedelta(days=n), first - timedelta(days=1), site)
        if all(v is None for v in prev["values"].values()):
            body["compare_reason"] = "no_previous_period"
        else:
            body["changes"] = _changes(key, cur, prev)
    if all(v is None for v in body["current"]["values"].values()):
        body["reason"] = "incomplete_period"
        cur = body["current"]
        if period != "start" and not cur["days_missing"]:
            # все дни прочитаны, но в начале периода сервис чисел не присылал (счетчика или сайта в поиске еще не было):
            # называем дату, с которой числа есть, и не обещаем, что они появятся сами
            begin = date.fromisoformat(cur["from"])
            filled = sorted(d for d, r in rows.items() if begin <= d <= last and r.data)
            since = filled[0] if filled else None
            if since is not None and since > begin and len(filled) == (last - since).days + 1:
                body["reason"] = "history_short"
                body["data_from"] = since.isoformat()
        return body
    body["status"] = "ok"
    return body


def hide_google(body: dict) -> dict:
    """Режим «поддержка»: числа Google за период скрыты (решение 110), остаются статус и причина. Числа убираются при
    любом статусе: у неполного нынешнего окна (no_data, incomplete_period) в теле остается полный прошлый период."""
    if body.get("source") not in sh.GOOGLE_KEYS:
        return body
    if body.get("status") == "ok" or body.get("reason") == "google_no_rows":
        # факт «Google не вернул строк» поддержке тоже не отдается (как site_health.hide_google_numbers)
        return dict(body, status="no_data", reason="support_hidden", current=None, previous=None, changes=None,
                    days=[], previous_days=[])
    # дата начала данных Google (history_short) тоже скрыта: по ней видно, когда у сайта появились показы
    out = dict(body, current=None, previous=None, changes=None, days=[], previous_days=[])
    out.pop("data_from", None)
    return out


def safe_periods(db: Session, client_id, key: str, period: str, custom: tuple | None = None) -> dict:
    """periods с изоляцией сбоя: внутренняя ошибка дает status error без значений, класс ошибки в журнал."""
    try:
        return periods(db, client_id, key, period, custom=custom)
    except DaysError:
        raise
    except Exception:  # noqa: BLE001 - сбой чтения не должен отдавать 500 с текстом; значения не пишем
        log.warning("периоды: %s не собраны (%s)", key, type(sys.exc_info()[1]).__name__)
        db.rollback()
        spec = sh.SOURCES[key]
        return {"source": key, "title": spec["title"], "origin": spec["origin"], "period": period, "status": "error",
                "reason": "internal", "metrics": [], "current": None, "previous": None, "changes": None,
                "compare_reason": None, "no_control": None, "days": [], "previous_days": []}


# ---------- задание: догрузка и числа одного дня ----------

def reread_days(have: dict, end: date) -> tuple[set, set]:
    """Пустые дни («проверено, чисел нет»), которые следующий сбор прочитает снова: последние REFRESH_DAYS дней до end и
    дни между днями с числами. have: точки дня за всю глубину сбора. По этому же правилу месячный отчет решает, ждать ли
    источник (monthly_report)."""
    empty = {d for d, r in have.items() if not r.data}
    numbered = [d for d, r in have.items() if r.data]
    tail = {d for d in empty if d >= end - timedelta(days=REFRESH_DAYS - 1)}
    # пустой день между днями с числами это ноль сервиса (решение 805); записанный до этого правила пустым
    # перечитывается один раз и ложится нулем, после чего пустых дней внутри больше нет и повтора нет
    return tail, {d for d in empty if numbered and min(numbered) < d < max(numbered)}


def needed_range(db: Session, client_id, source: str, subject: str, today: date) -> tuple | None:
    """(начало, конец, последний известный день или None, дни с наблюденной точкой, дни с числами) диапазона, который
    нужно прочитать, или None: все дни глубины DEPTH_DAYS есть и последние REFRESH_DAYS не пусты."""
    end = today - timedelta(days=DAY_SOURCES[source])
    first = end - timedelta(days=DEPTH_DAYS - 1)
    newest = db.scalar(select(SiteMetricHistory.day).where(
        SiteMetricHistory.client_id == client_id, SiteMetricHistory.source == source,
        SiteMetricHistory.subject == subject, SiteMetricHistory.grain == GRAIN)
        .order_by(SiteMetricHistory.day.desc()).limit(1))
    have = day_rows(db, client_id, source, subject, first, end)
    need = [first + timedelta(days=i) for i in range(DEPTH_DAYS) if first + timedelta(days=i) not in have]
    need += set().union(*reread_days(have, end))
    if not need:
        return None
    numbered = frozenset(d for d, r in have.items() if r.data)
    observed = frozenset(d for d, r in have.items() if r.origin == "observed")
    return min(need), end, newest, observed, numbered


def _origin_of(day: date, newest: date | None, observed: frozenset) -> str:
    """Догружено: дни не новее последнего известного дня объекта (и все дни первого заполнения). Наблюдено: новые дни
    и перечитанные дни, которые уже были наблюденными (иначе догрузка не смогла бы их обновить)."""
    return "observed" if (newest is not None and day > newest) or day in observed else "backfilled"


def zero_gaps(days: dict, zero: dict, known: frozenset = frozenset()) -> dict:
    """Дни без строки между днями с числами становятся нулем сервиса (решение 805): раньше дня есть день с числами (в
    этом ответе или в known, дни с числами в базе), позже него есть день с числами в этом же ответе. Остальные дни без
    строки остаются None («проверено, чисел нет»). День из known без строки в ответе тоже остается None: записанные
    числа дня ответ без его строки не затирает (collect_client пропускает None у такого дня, защита решения 148).
    zero: числа нулевого дня источника."""
    present = [d for d, v in days.items() if v is not None]
    if not present:
        return days
    start = min(present + list(known))
    end = max(present)
    return {d: (dict(zero) if v is None and start < d < end and d not in known else v) for d, v in days.items()}


ZERO = {
    "search": {"impressions": 0, "clicks": 0, "avg_position": None},
    "google_search": {"impressions": 0, "clicks": 0, "ctr": None, "avg_position": None},
    "google_genai": {"impressions": 0, "clicks": 0, "ctr": None},
    "google_traffic": {"sessions": 0, "users": 0},
}


def _metrika_days(api, token: str, counter: int, first: date, last: date, lead_ids, budget: Budget,
                  known: frozenset = frozenset(), zeros_from: date = date.min) -> dict:
    """Числа Метрики по дням (как metrika_collect.fetch, но с разрезом ym:s:date). {day: числа или None}. День без
    строки между днями с визитами это ноль визитов (zero_gaps, решение 805). zeros_from: с какого дня ноль заявок
    считается измеренным и без заявок в этом ответе (`_proven_zeros`); по умолчанию с любого."""
    ids = lead_goals.normalize(list(lead_ids)) or []
    budget.check()
    api.metrika_counter(token, counter)
    count_goals = False
    if ids:
        budget.check()
        source = {g["id"]: g.get("source") for g in api.metrika_goals(token, counter)}
        count_goals = all(i in source for i in ids)
        if all(source.get(i) == "auto" for i in ids):
            zeros_from = date.min
    metrics = ["ym:s:visits"] + (["ym:s:goal%dreaches" % i for i in ids] if count_goals else [])
    budget.check()
    got = api.metrika_daily(token, counter, metrics, first, last)
    if got["sampled"]:
        raise ya.ApiError("bad_response")  # выборку за точные числа не выдаем
    budget.check()
    humans, humans_ok = {}, False
    try:
        filtered = api.metrika_daily(token, counter, ["ym:s:visits"], first, last, filters=ya.METRIKA_NO_ROBOTS)
        if not filtered["sampled"]:
            humans = {d: v[0] for d, v in filtered["days"].items()}
            # пустой отчет с фильтром при визитах ничего не доказывает: 0 людей ставим, только если строки в нем есть
            humans_ok = bool(humans)
    except ya.ApiError as e:
        if e.code != "bad_response":
            raise
    fp = lead_goals.fingerprint(ids)
    out = {}
    for i in range((last - first).days + 1):
        d = first + timedelta(days=i)
        values = got["days"].get(d.isoformat())
        if values is None:
            out[d] = None
            continue
        reaches = values[1:]
        leads = None if not count_goals or any(v is None for v in reaches) else sum(reaches)
        visits = values[0]
        # день есть в основном отчете, а в отчете без роботов строки нет: визиты были только роботов, людей 0 (оба
        # отчета за тот же диапазон с точностью full; решение 805)
        free = humans.get(d.isoformat(), 0 if humans_ok or visits == 0 else None)
        if free is not None and (visits is None or free > visits):
            free = None  # противоречивый ответ: этого числа нет
        out[d] = {"visits": visits, "visits_no_robots": free, "leads": leads,
                  "leads_set": fp if leads is not None else None}
    # нулевой день: визитов нет, значит и людей нет, что бы ни ответил отчет с фильтром; заявки ноль, если цели считали
    zero = {"visits": 0, "visits_no_robots": 0, "leads": 0 if count_goals else None,
            "leads_set": fp if count_goals else None}
    return _proven_zeros(zero_gaps(out, zero, known), zeros_from, last)


def _search_days(api, token: str, host_id: str, first: date, last: date, budget: Budget,
                 known: frozenset = frozenset()) -> dict:
    budget.check()
    got = api.webmaster_search_history(token, host_id, first, last)
    if not search_history_whole(got):
        raise ya.ApiError("bad_response")  # ничего не пишется, диапазон читается снова в следующий запуск
    return zero_gaps(days_from_search_history(got, first, last, all_days=True), ZERO["search"], known)


def search_history_whole(got: dict) -> bool:
    """Ответ истории Вебмастера годится для чисел одного дня (решение 148, п. 3). Одна проверка для задания дня и
    для сборщика Вебмастера. Нет: показателя нет в ответе целиком, или показы есть, а у кликов (или у позиции при
    ненулевых показах) ни одной точки. Это непонятный ответ («нет данных»), а не дни без кликов: такие дни не
    пишутся, иначе легли бы без кликов и задание их не перечитывало бы."""
    if any(got.get(name) is None for name in ya.SEARCH_INDICATORS):
        return False
    shows = got["TOTAL_SHOWS"]
    return not (shows and (not got["TOTAL_CLICKS"]
                           or (not got["AVG_SHOW_POSITION"] and any(v > 0 for v in shows.values()))))


def days_from_search_history(got: dict, first: date, last: date, all_days: bool = False) -> dict:
    """Числа Вебмастера по дням из ответа webmaster_search_history. all_days: дни без строки дают None (проверено,
    чисел нет); иначе только присланные дни (сборщик Вебмастера: последние дни могут еще не прийти)."""
    shows, clicks, pos = (got.get("TOTAL_SHOWS") or {}), (got.get("TOTAL_CLICKS") or {}), \
        (got.get("AVG_SHOW_POSITION") or {})
    out = {}
    for i in range((last - first).days + 1):
        d = first + timedelta(days=i)
        key = d.isoformat()
        if key not in shows:
            if all_days:
                out[d] = None
            continue
        impressions = round(shows[key])
        click = round(clicks[key]) if key in clicks else None
        p = pos.get(key)
        position = round(p, 2) if impressions > 0 and p is not None and p >= 1 else None
        out[d] = {"impressions": impressions, "clicks": click, "avg_position": position}
    return out


def _google_days(api, source: str, token: str, subject: str, first: date, last: date,
                 known: frozenset = frozenset(), fresh: bool = False, domain=None) -> dict:
    """fresh: оперативные числа (решение 937): Search Console вместе с неокончательными данными (dataState=all)."""
    a, b = first.isoformat(), last.isoformat()
    if source == "google_traffic":
        got = api.ga4_daily(token, subject, a, b, **({"domain": domain} if domain else {}))
        conv = lambda r: {"sessions": r["sessions"], "users": r["users"]}  # noqa: E731
    elif fresh and source == "google_search":
        got = api.gsc_daily(token, subject, a, b, fresh=True)
        conv = lambda r: gm.search_numbers(r, position=True)  # noqa: E731
    else:
        got = (api.gsc_daily if source == "google_search" else api.gsc_generative_daily)(token, subject, a, b)
        # то же правило, что у итогов сборщика: день с нулем показов это нули Google без CTR и позиции (решение 876)
        conv = lambda r: gm.search_numbers(r, position=source == "google_search")  # noqa: E731
    days = {first + timedelta(days=i): (conv(got[(first + timedelta(days=i)).isoformat()])
                                        if (first + timedelta(days=i)).isoformat() in got else None)
            for i in range((last - first).days + 1)}
    return zero_gaps(days, ZERO[source], known)


def _proven_zeros(days: dict, zeros_from: date, last: date) -> dict:
    """Ноль заявок раньше zeros_from и раньше первой заявки в ответе это «нет данных»: цели тогда могло еще не быть.
    У последнего дня чтения last остается отпечаток набора: отметка, что в эту ночь цели в счетчике были."""
    start = min([zeros_from] + [d for d, v in days.items() if v is not None and v["leads"]])
    return {d: {**v, "leads": None, "leads_set": v["leads_set"] if d == last else None}
            if v is not None and d < start else v for d, v in days.items()}


def leads_since(db: Session, client_id, subject: str, fp: int | None, auto: bool, today: date) -> date:
    """С какого дня ноль заявок по нынешнему набору целей измерен. Самое раннее из: день, где заявки уже записаны; ночь,
    когда цели впервые увидели (`_proven_zeros`: ее отметка стоит у дня на DAY_SOURCES раньше); день первой заявки в
    разрезах Метрики за полгода (site_traffic_day, их сбор идет раньше); сегодня. Набор брал сервер: годятся записи по
    любому его набору. День без визитов ничего не доказывает."""
    lag = timedelta(days=DAY_SOURCES["goals"])
    found = [today]
    for d, row in day_rows(db, client_id, "goals", subject, today - timedelta(days=DEPTH_DAYS) - lag, today).items():
        data = _data(row)
        if data.get("leads_set") is None or not (auto or data["leads_set"] == fp):
            continue
        if _leads(data) is None:
            found.append(d + lag)
        elif data.get("visits"):
            found.append(d)
    lead = first_lead(db, client_id, subject, fp)
    return min(found + ([lead] if lead is not None else []))


def first_lead(db: Session, client_id, subject: str, fp: int | None) -> date | None:
    """День первой заявки по набору целей fp в разрезах Метрики (полгода): с него цель точно считала."""
    return db.scalar(select(func.min(SiteTrafficDay.day)).where(
        SiteTrafficDay.client_id == client_id, SiteTrafficDay.subject == subject, SiteTrafficDay.bucket == "total",
        SiteTrafficDay.leads > 0, SiteTrafficDay.leads_set == fp))


@contextmanager
def client_lock(engine, client_id):
    """Блокировка задания на клиента (сессионная, на своем соединении): второй прогон того же клиента пропускается."""
    digest = hashlib.sha256(str(client_id).encode()).digest()
    keys = {"a": LOCK_NS, "b": int.from_bytes(digest[:4], "big", signed=True)}
    with engine.connect() as lock:
        got = bool(lock.scalar(text("SELECT pg_try_advisory_lock(:a, :b)"), keys))
        lock.commit()
        try:
            yield got
        finally:
            if got:
                try:
                    lock.execute(text("SELECT pg_advisory_unlock(:a, :b)"), keys)
                    lock.commit()
                except Exception:  # noqa: BLE001 - соединение закроется, сервер снимет блокировку
                    lock.invalidate()


def _plan(db: Session, client_id) -> dict:
    """{источник: объект} того, что можно читать по дням: то же правило, что у сборщиков (подключение активно, объект
    выбран, право выдано; сайт Вебмастера того же имени, что сайт клиента, и права на него подтверждены)."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    if site is None:
        return {}
    todo = {}
    yconn = conns.get(db, client_id)
    if yconn is not None and yconn.status == "active":
        if site.metrika_counter_id:
            todo["goals"] = str(site.metrika_counter_id)
        if site.webmaster_host_id and wm.origin_of(site.webmaster_host_id) and wm.host_matches(site) \
                and site.wm_state == "VERIFIED":
            todo["search"] = site.webmaster_host_id
    gconn = conns.get(db, client_id, provider=conns.GOOGLE)
    if gconn is not None and gconn.status == "active":
        granted = go.granted_set(gconn.scopes)
        for key in GOOGLE_DAY:
            subject = {"google_search": site.gsc_site_url, "google_genai": site.gsc_site_url,
                       "google_traffic": site.ga4_property_id}[key]
            if subject and sh.GOOGLE_NEEDS[sh.SOURCES[key]["needs"]] in granted:
                todo[key] = str(subject)
    return todo


def _still_same(db: Session, client_id, source: str, subject: str) -> bool:
    """Перед записью: подключение не отозвано и объект тот же (строка подключения блокируется до конца транзакции,
    как google_metrics.guard: «Отключить» ждет записи или запись видит отзыв)."""
    provider = conns.GOOGLE if source in GOOGLE_DAY else conns.PROVIDER
    conn = conns.get(db, client_id, lock=True, provider=provider)
    if conn is None or conn.status != "active":
        return False
    site = db.scalar(select(Site).where(Site.client_id == client_id).execution_options(populate_existing=True))
    return site is not None and sh.subject_of(source, site) == sh.norm_subject(subject)


def _data(row: SiteMetricHistory) -> dict:
    """Числа дня; испорченная вручную строка чисел не дает."""
    return row.data if isinstance(row.data, dict) else {}


def _leads(data: dict) -> int | None:
    """Записанное число заявок; испорченное вручную это «нет»."""
    value = data.get("leads")
    return value if isinstance(value, int) else None


def _without_leads(row: SiteMetricHistory) -> bool:
    """Визиты дня записаны, а заявок нет: цели тогда еще не выбрали или Метрика их числа не дала."""
    return _data(row).get("visits") is not None and _leads(_data(row)) is None


def _keep_leads(old: dict, new: dict | None, auto: bool) -> dict | None:
    """Числа дня new без потери записанных заявок (Issue #2086): прежние остаются, если новых нет или сервер сменил
    набор, а по новому вышло меньше. Человек сменил набор: действует число по его выбору."""
    if new is None:
        return new
    before, value = _leads(old), new.get("leads")
    if before is None:  # заявок не было и нет: отметка «цели видели» (_proven_zeros) остается
        return new if value is not None or new.get("leads_set") else {**new, "leads_set": old.get("leads_set")}
    if value is None or (auto and old.get("leads_set") != new.get("leads_set") and value < before):
        return {**new, "leads": before, "leads_set": old.get("leads_set")}
    return new


def fill_leads(factory, client_id, subject: str, lead_ids, yandex, tokens: dict, budget: Budget, today: date,
               auto: bool = False) -> int:
    """Дочитать заявки дням, где их нет, а цели уже выбраны (Issue #2005). Возвращает число заполненных дней.
    Пишутся только заявки с отпечатком набора: визиты, происхождение и время чтения дня прежние. auto: набор взял
    сервер; тогда и дни с заявками по прежнему его набору переходят на нынешний, если число не меньше записанного
    (Issue #2086): появилась новая автоцель, и без этого неделя отчета осталась бы без заявок. День без визитов это ноль
    заявок, если за другие дни Метрика заявки по этим целям посчитала."""
    fp = lead_goals.fingerprint(list(lead_ids))
    last = today - timedelta(days=DAY_SOURCES["goals"])
    first = last - timedelta(days=LEADS_BACK_DAYS - 1)

    def wanted(row) -> bool:
        return _without_leads(row) or (auto and _leads(_data(row)) is not None
                                       and _data(row).get("leads_set") != fp)

    with factory() as db:
        gaps = [d for d, r in day_rows(db, client_id, "goals", subject, first, last).items() if wanted(r)]
        since = leads_since(db, client_id, subject, fp, auto, today)
        db.rollback()
    if not gaps:
        return 0
    got = _fetch(factory, client_id, "goals", subject, min(gaps), max(gaps), yandex, None, tokens, lead_ids, budget,
                 zeros_from=since)
    leads = {d: v["leads"] for d, v in got.items() if v is not None and v["leads"] is not None}
    if not leads:
        return 0
    filled = 0
    with factory() as db:
        if not _still_same(db, client_id, "goals", subject):
            db.rollback()
            return 0
        site = db.scalar(select(Site).where(Site.client_id == client_id))
        # пока читали, цели выбрал человек или сервер взял другие: записанные заявки не трогаем
        auto = auto and lead_goals.fingerprint(lead_goals.chosen(site)) == fp
        rows = db.scalars(select(SiteMetricHistory).where(
            SiteMetricHistory.client_id == client_id, SiteMetricHistory.source == "goals",
            SiteMetricHistory.subject == subject, SiteMetricHistory.grain == GRAIN,
            SiteMetricHistory.day.in_(gaps)).order_by(SiteMetricHistory.day).with_for_update())
        for row in rows:
            if not wanted(row):  # пока читали, заявки записал другой прогон
                continue
            value = 0 if not row.data.get("visits") else leads.get(row.day)
            if value is None or value < (_leads(row.data) or 0):  # записанное число не теряем
                continue
            row.data = {**row.data, **sh._clean("goals", {"leads": value, "leads_set": fp})}
            filled += 1
        db.commit()
    return filled


def without_humans(data: dict) -> bool:
    """Все визиты дня записаны, а визитов без роботов нет."""
    return data.get("visits") is not None and data.get("visits_no_robots") is None


def fill_humans(factory, client_id, subject: str, yandex, tokens: dict, budget: Budget, today: date) -> Counter:
    """Дочитать визиты без роботов дням, где есть только все визиты (Issue #2166). Остальные числа дня, происхождение и
    время чтения прежние. Ежедневный сбор читает один новый день: ходили только роботы, и отчет с фильтром пуст целиком,
    а пустой отчет ничего не доказывает. Здесь он читается не меньше чем за HUMANS_SPAN дней. Счетчики дней говорят
    причину: humans_zero_day (визитов не было), humans_robots_only (строки дня в отчете нет), humans_late (число
    есть, тогда не записалось), humans_over (людей больше, чем визитов: не пишем), humans_no_report (отчета без
    роботов нет)."""
    counts: Counter = Counter()
    last = today - timedelta(days=DAY_SOURCES["goals"])
    with factory() as db:
        rows = day_rows(db, client_id, "goals", subject, last - timedelta(days=DEPTH_DAYS - 1), last)
        gaps = {d: _data(r)["visits"] for d, r in rows.items() if without_humans(_data(r))}
        db.rollback()
    if not gaps:
        return counts
    humans: dict = {}
    if any(gaps.values()):
        end = max(d for d, visits in gaps.items() if visits)
        start = min(min(d for d, visits in gaps.items() if visits), end - timedelta(days=HUMANS_SPAN - 1))
        token = client_token(factory, client_id, conns.PROVIDER, yandex[0], tokens, budget)
        budget.check()
        got = yandex[1].metrika_daily(token, int(subject), ["ym:s:visits"], start, end, filters=ya.METRIKA_NO_ROBOTS)
        humans = {} if got["sampled"] else {d: v[0] for d, v in got["days"].items()}
    with factory() as db:
        if not _still_same(db, client_id, "goals", subject):
            db.rollback()
            return counts
        for row in db.scalars(select(SiteMetricHistory).where(
                SiteMetricHistory.client_id == client_id, SiteMetricHistory.source == "goals",
                SiteMetricHistory.subject == subject, SiteMetricHistory.grain == GRAIN,
                SiteMetricHistory.day.in_(gaps)).order_by(SiteMetricHistory.day).with_for_update()):
            if not without_humans(_data(row)):  # пока читали, число записал другой прогон
                continue
            visits, key = row.data["visits"], row.day.isoformat()
            if not visits:
                value, why = 0, "humans_zero_day"
            elif not humans:
                value, why = None, "humans_no_report"
            else:
                value, why = (humans[key], "humans_late") if key in humans else (0, "humans_robots_only")
                if value is not None and value > visits:
                    value, why = None, "humans_over"
            counts[why] += 1
            if value is not None:
                row.data = {**row.data, **sh._clean("goals", {"visits_no_robots": value})}
        db.commit()
    return counts


def collect_client(factory, client_id, yandex, google, budget: Budget, today: date | None = None) -> Counter:
    """Один клиент: каждый источник своим try. Ничего не пишет в site_metric (экран «Здоровье сайта» этим заданием не
    меняется). Возвращает счетчики исходов без данных клиента."""
    counts = Counter()
    today = today or _today()
    if service_hold.held_in(factory, client_id, service_hold.FULL):  # полная остановка (#627): как у сборщиков
        counts["service_hold"] += 1
        return counts
    with client_lock(factory.kw["bind"], client_id) as got:
        if not got:
            counts["busy"] += 1
            return counts
        with factory() as db:
            todo = _plan(db, client_id)
            ranges = {}
            for source, subject in todo.items():
                rng = needed_range(db, client_id, source, sh.norm_subject(subject), today)
                if rng is not None:
                    ranges[source] = rng
                else:
                    counts["complete"] += 1
            site = db.scalar(select(Site).where(Site.client_id == client_id))
            lead_ids = lead_goals.chosen(site) if site is not None else []
            auto = lead_goals.state(site) == lead_goals.AUTO
            zeros_from = date.min
            if lead_ids and "goals" in ranges:
                zeros_from = leads_since(db, client_id, sh.norm_subject(todo["goals"]),
                                         lead_goals.fingerprint(lead_ids), auto, today)
            db.rollback()
        tokens = {}
        yandex_stopped, failed_sources = False, set()
        for source, (first, last, newest, observed, numbered) in ranges.items():
            subject = todo[source]
            is_google = source in GOOGLE_DAY
            if (is_google and google is None) or (not is_google and (yandex is None or yandex_stopped)):
                counts["skipped"] += 1
                continue
            if source == "search" and _webmaster_waiting(factory, client_id):
                counts["wm_retry_after"] += 1  # Яндекс просил не обращаться (429): срок общий со сборщиком Вебмастера
                continue
            if budget.expired():
                counts["client_timeout"] += 1
                break
            try:
                days = _fetch(factory, client_id, source, subject, first, last, yandex, google, tokens, lead_ids,
                              budget, numbered, zeros_from=zeros_from)
            except ClientTimeout:
                counts["client_timeout"] += 1
                break
            except (ya.ApiError, ga.ApiError) as e:
                counts["error_" + (e.code if isinstance(e.code, str) and len(e.code) < 30 else "error")] += 1
                failed_sources.add(source)
                if not is_google and e.code == "token_rejected":
                    yandex_stopped = True  # токен общий; пределы у Метрики и Вебмастера свои (Issue #1777)
                if source == "search" and e.code == "rate_limited":
                    _webmaster_hold(factory, client_id, subject, getattr(e, "retry_after", None))
                continue
            except crypto.KeyUnavailable:
                raise
            except (y.OAuthError, conns.TemporaryError, crypto.CryptoError) as e:
                counts["skipped_" + type(e).__name__] += 1
                continue
            except Exception as e:  # noqa: BLE001 - один источник не отменяет остальные; значения не пишем
                log.error("числа дня: источник %s упал (%s)", source, type(e).__name__)
                counts["error"] += 1
                continue
            with factory() as db:
                try:
                    if not _still_same(db, client_id, source, subject):
                        db.rollback()
                        counts["skipped"] += 1
                        continue
                    if not any(v for v in days.values()):
                        # ни одного дня с числами: ответ пуст целиком (сбой у сервиса или данных еще нет), отметки
                        # «проверено, чисел нет» по всему диапазону не ставим, чтобы завтра прочитать его снова
                        db.rollback()
                        counts["empty_response"] += 1
                        continue
                    stamp = now()
                    if source == "goals" and numbered:
                        old = day_rows(db, client_id, source, sh.norm_subject(subject), first, last)
                        days = {d: _keep_leads(_data(old[d]) if d in old else {}, v, auto) for d, v in days.items()}
                    by_origin = {}
                    for d, values in days.items():
                        if values is None and d in numbered:
                            continue  # пустой ответ за день не затирает уже записанные числа этого дня
                        by_origin.setdefault(_origin_of(d, newest, observed), {})[d] = values
                    for origin, part in by_origin.items():
                        remember_days(db, client_id, source, subject, part, origin, stamp)
                    db.commit()
                    counts["ok"] += 1
                    counts["days_written"] += len(days)
                except sh.MetricError as e:
                    db.rollback()
                    counts["rejected"] += 1
                    log.warning("числа дня: источник %s отклонен (%s)", source, e)
        # Метрика сегодня отказала: за прошлыми днями тоже не идем
        if "goals" in todo and yandex is not None and not yandex_stopped and "goals" not in failed_sources:
            subject = sh.norm_subject(todo["goals"])
            fills = [("визиты без роботов", lambda: fill_humans(factory, client_id, subject, yandex, tokens, budget,
                                                                 today))]
            if lead_ids:
                fills.insert(0, ("заявки", lambda: Counter(leads_filled=fill_leads(
                    factory, client_id, subject, lead_ids, yandex, tokens, budget, today, auto))))
            for what, fill in fills:
                try:
                    counts.update(fill())
                except ClientTimeout:
                    counts["client_timeout"] += 1
                    break
                except ya.ApiError as e:
                    counts["error_" + e.code] += 1
                    break
                except crypto.KeyUnavailable:
                    raise
                except (y.OAuthError, conns.TemporaryError, crypto.CryptoError) as e:
                    counts["skipped_" + type(e).__name__] += 1
                    break
                except Exception as e:  # noqa: BLE001 - дни уже записаны, остальное дочитает следующий запуск
                    log.error("числа дня: %s прошлых дней не дочитаны (%s)", what, type(e).__name__)
                    counts["error"] += 1
    return counts


def _webmaster_waiting(factory, client_id) -> bool:
    """Срок «не обращаться» после 429 Вебмастера (wm_sync.retry_after_at, его ставит и сборщик Вебмастера) не вышел."""
    with factory() as db:
        until = db.scalar(select(WmSync.retry_after_at).where(WmSync.client_id == client_id))
        db.rollback()
    return until is not None and now() < until


def _webmaster_hold(factory, client_id, subject: str, seconds) -> None:
    """429 Вебмастера: тот же срок, что ставит сборщик (не меньше минуты), чтобы и он клиента не трогал."""
    try:
        with factory() as db:
            sm.ensure(db, client_id, sh.norm_subject(subject))
            sm.hold(db, client_id, max(WM_MIN_WAIT, seconds or 0), now())
    except Exception as e:  # noqa: BLE001 - срок не записался: задание завтра попробует снова, сбор не падает
        log.warning("числа дня: срок после 429 не записан (%s)", type(e).__name__)


def _fetch(factory, client_id, source, subject, first, last, yandex, google, tokens, lead_ids, budget,
           known: frozenset = frozenset(), preliminary: bool = False, zeros_from: date = date.min) -> dict:
    """Числа источника по дням first..last. preliminary: оперативные числа (echo_api.fresh_numbers, решение 937)."""
    is_google = source in GOOGLE_DAY
    provider = conns.GOOGLE if is_google else conns.PROVIDER
    gateway, api = google if is_google else yandex
    token = partial(client_token, factory, client_id, provider, gateway, tokens, budget)

    if is_google:
        budget.check()
        try:
            return _google_days(api, source, token(), subject, first, last, known, fresh=preliminary,
                                domain=tokens.get("google_domain"))
        except ga.ApiError as e:
            if e.code != "token_rejected":
                raise
            budget.check()
            return _google_days(api, source, token(fresh=True), subject, first, last, known, fresh=preliminary,
                                domain=tokens.get("google_domain"))
    if source == "goals":
        return _metrika_days(api, token(), int(subject), first, last, lead_ids, budget, known, zeros_from)
    return _search_days(api, token(), subject, first, last, budget, known)


def due_clients(factory) -> list:
    """Клиенты с активным подключением Яндекса или Google, очередь дня (collect_run.day_turn)."""
    with factory() as db:
        ids = list(dict.fromkeys(db.scalars(
            select(Connection.client_id).where(Connection.status == "active")
            .order_by(Connection.created_at, Connection.client_id))))
    return day_turn(ids, _today().toordinal())


def run(factory, yandex=None, google=None, deadline: float | None = None, hard_stop: float | None = None) -> Counter:
    """Один прогон по клиентам. yandex, google: пары (gateway, api) или None (сервис не настроен). Сбой одного клиента
    не останавливает остальных; недоступный ключ шифрования останавливает прогон (key_unavailable)."""
    counts = Counter()
    if google is not None and not go.configured():
        google = None
        counts["google_not_configured"] = 1
    ids = due_clients(factory)
    stop_at = deadline if deadline is not None else time.monotonic() + RUN_DEADLINE

    def collect(client_id) -> None:
        counts.update(collect_client(factory, client_id, yandex, google, Budget(CLIENT_LIMIT, hard_stop)))

    each_client(ids, stop_at, counts, collect, log, "числа дня: клиент %(client)s (%(error)s)",
                "ключ шифрования токенов недоступен: числа дня не читались", yandex, factory=factory)
    return counts


def failed(counts: Counter) -> bool:
    """Сбой, о котором нужно знать: ключ шифрования или наша ошибка. Отказ сервиса и лимит повторятся завтра сами."""
    return bool(counts["key_unavailable"] or counts["client_failed"] or counts["error"])


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    from echo_api.database import session_factory
    from echo_api.gateway import YandexGateway

    try:
        counts = run(session_factory(), (YandexGateway(), ya.YandexApi()), (go.GoogleGateway(), ga.GoogleApi()))
    except Exception as e:  # noqa: BLE001 - база недоступна и т. п.
        log.error("числа дня упали: %s", type(e).__name__)
        return 1
    print("итог чисел дня: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "клиентов нет"))
    return 1 if failed(counts) else 0


if __name__ == "__main__":
    sys.exit(main())
