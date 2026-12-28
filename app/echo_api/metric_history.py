"""История чисел источника по дням (Issue #602, решение 136 предв.): ряд для графиков и сравнение двух окон.

Откуда числа: site_metric_history, ее пишет только site_health.record (те же сборщики Метрики, Вебмастера, Search
Console, GA4 и PageSpeed, сами они не менялись). Правила чтения (docs/LIDA-ANALYTICS-CASE.md, раздел 2.1; AGENTS.md,
«Честность»):
- точка ряда это числа одного сбора: у источников с периодом сумма за окно сборщика (28 дней), закончившееся в день
  точки (grain window), а не число одного дня; скользящие окна не складываются. Числа одного дня (grain day: догрузка
  прошлых данных и будущие разрезы по дням) этот ряд не читает: из них считаются периоды 90 дней и «с начала
  сотрудничества» отдельной задачей; у каждой точки origin: observed (сбор) или backfilled (догружено);
- день без сбора (сбой, пропуск, сборщик не работал) это пропуск: values = null, а не ноль;
- ряд строится только по нынешнему объекту измерения (счетчик, сайт Вебмастера, ресурс Google): числа прежнего
  объекта в ряд не попадают (смена объекта рвет ряд);
- сравнение (период «28 дней»): последнее окно против последнего более раннего окна целиком, не пересекающегося с
  ним; у источников без периода против точки не позже чем за COMPARE_DAYS дней до нее. Нет такого окна: previous =
  null с причиной, ни ноль, ни частичное сравнение не подставляются; промежуток между окнами отдается явно; окна
  разной длины не сравниваются (разница и доля null, причина unequal_windows);
- кто и что видит, решает то же правило, что «Здоровье сайта» (site_health.gate); числа Google в режиме «поддержка»
  скрыты (решение 110). Значения в журнал не пишутся.
"""
import logging
import sys
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import connections as conns
from echo_api import site_health as sh
from echo_api.models import Site, SiteMetricHistory, now

log = logging.getLogger("echo_api.metric_history")

# 13 недель: график Аналитики и период 90 дней; до 156 недель: «с начала сотрудничества» (срок хранения
# site_health.HISTORY_DAYS)
WEEKS_MIN, WEEKS_MAX, WEEKS_DEFAULT = 4, 156, 13
COMPARE_DAYS = 28  # у источников без периода (индексация, диагностика, скорость): сравнение с точкой за 4 недели


class HistoryError(ValueError):
    """Неверный запрос ряда (источник или число недель): маршрут отвечает 422."""


def _point(row: SiteMetricHistory | None, spec: dict, site: Site | None) -> dict | None:
    """Точка из строки или None, если строку читать нельзя: глубокая защита, как site_health._check_row."""
    if row is None:
        return None
    try:
        if row.data is not None and not isinstance(row.data, dict):
            raise sh.MetricError("unknown_key")  # не словарь (ручная правка): пропуск точки, а не потеря всего ряда
        stored = {k: v for k, v in (row.data or {}).items() if k not in sh.LEGACY_METRICS.get(row.source, ())}
        values = sh.history_values(row.source, site, sh._clean(row.source, stored))
    except sh.MetricError:
        return None
    if all(v is None for v in values.values()):
        return None
    period = None
    if spec.get("period"):
        if row.period_from is None or row.period_to is None or row.period_from > row.period_to:
            return None
        period = {"from": sh._iso(row.period_from), "to": sh._iso(row.period_to)}
    return {"day": row.day.isoformat(), "values": values, "period": period, "fetched_at": sh._iso(row.fetched_at),
            "origin": row.origin, "_row": row}


def _changes(source: str, cur: dict, prev: dict) -> dict:
    """Изменение по каждому числу: разница, и у счетных чисел доля к прежнему в процентах (прежний больше нуля).
    Нет числа в одном из окон: null, а не ноль."""
    out = {}
    for key, _label, _unit, integer, _lo, _hi in sh.public_metrics(source):
        a, b = cur["values"].get(key), prev["values"].get(key)
        if a is None or b is None:
            out[key] = {"delta": None, "pct": None}
            continue
        delta = a - b if integer else round(a - b, 2)
        pct = round((a - b) * 100 / b, 1) if integer and b > 0 else None
        out[key] = {"delta": delta, "pct": pct}
    return out


def _local(value) -> date:
    return value.astimezone(sh.MSK).date()


def _compare(db: Session, client_id, key: str, subject: str, spec: dict, current: dict | None,
             site: Site | None = None) -> dict | None:
    if current is None:
        return None
    row = current["_row"]
    q = (select(SiteMetricHistory)
         .where(SiteMetricHistory.client_id == client_id, SiteMetricHistory.source == key,
                SiteMetricHistory.subject == subject, SiteMetricHistory.grain == sh.history_grain(key))
         .order_by(SiteMetricHistory.day.desc()))
    if spec.get("period"):
        start = _local(row.period_from)
        # окно целиком раньше нынешнего: последний день прежнего окна до первого дня нынешнего
        candidates = db.scalars(q.where(SiteMetricHistory.day < start).limit(30))
        prev = next((p for p in (_point(r, spec, site) for r in candidates)
                     if p is not None and _local(p["_row"].period_to) < start), None)
    else:
        # точка сбора важнее точки из истории сервиса (Issue #940): в той нет чисел по статьям
        candidates = db.scalars(q.where(SiteMetricHistory.day <= row.day - timedelta(days=COMPARE_DAYS))
                                .order_by(None).order_by((SiteMetricHistory.origin == "observed").desc(),
                                                         SiteMetricHistory.day.desc()).limit(30))
        prev = next((p for p in (_point(r, spec, site) for r in candidates) if p is not None), None)
    out = {"current": _public(current), "previous": None, "reason": None, "changes": None, "gap_days": None,
           "same_length": None}
    if prev is None:
        out["reason"] = "no_previous_window"
        return out
    p = prev["_row"]
    out.update(previous=_public(prev), changes=_changes(key, current, prev))
    if spec.get("period"):
        cur_len = (_local(row.period_to) - _local(row.period_from)).days + 1
        prev_len = (_local(p.period_to) - _local(p.period_from)).days + 1
        out["gap_days"] = (_local(row.period_from) - _local(p.period_to)).days - 1  # дни между окнами, 0 = подряд
        out["same_length"] = cur_len == prev_len
        if not out["same_length"]:
            # суммы за окна разной длины не сравниваются (7 дней против 28 дали бы «рост» на 300%): разницы и доли
            # нет, оба окна отдаются как есть, причина явно
            out["reason"] = "unequal_windows"
            out["changes"] = {m[0]: {"delta": None, "pct": None} for m in sh.public_metrics(key)}
    else:
        out["gap_days"] = (row.day - p.day).days - COMPARE_DAYS
    return out


def _empty(day: date) -> dict:
    """День без точки: пропуск ряда, а не ноль."""
    return {"day": day.isoformat(), "values": None, "period": None, "fetched_at": None, "origin": None}


def _public(point: dict) -> dict:
    return {k: v for k, v in point.items() if k != "_row"}


def series(db: Session, client_id, key: str, weeks: int = WEEKS_DEFAULT) -> dict:
    """Ответ GET /api/site/health/history: ряд источника по дням за weeks недель (до сегодня по Москве) и сравнение
    двух последних окон. Только чтение."""
    if key not in sh.SOURCES:
        raise HistoryError("unknown_source")
    if isinstance(weeks, bool) or not isinstance(weeks, int) or not WEEKS_MIN <= weeks <= WEEKS_MAX:
        raise HistoryError("bad_weeks")
    spec = sh.SOURCES[key]
    last = now().astimezone(sh.MSK).date()
    first = last - timedelta(days=weeks * 7 - 1)
    days = [first + timedelta(days=i) for i in range(weeks * 7)]
    body = {"source": key, "title": spec["title"], "origin": spec["origin"], "status": "no_data", "reason": None,
            "kind": "window" if spec.get("period") else "snapshot", "weeks": weeks, "from": first.isoformat(),
            "to": last.isoformat(),
            "metrics": [{"key": m[0], "label": m[1], "unit": m[2]} for m in sh.public_metrics(key)],
            "points": [_empty(d) for d in days],
            "compare": None}
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    conn = conns.get(db, client_id)
    gconn = None
    if spec["needs"] in sh.GOOGLE_NEEDS:
        gconn = conns.get(db, client_id, provider=conns.GOOGLE)
    closed = sh.gate(key, site, conn, gconn)
    if closed is not None:
        body.update(status=closed["status"], reason=closed["reason"])
        return body
    subject = sh.subject_of(key, site)
    rows = db.scalars(select(SiteMetricHistory).where(
        SiteMetricHistory.client_id == client_id, SiteMetricHistory.source == key,
        SiteMetricHistory.subject == subject, SiteMetricHistory.grain == sh.history_grain(key),
        SiteMetricHistory.day >= first, SiteMetricHistory.day <= last))
    by_day = {}
    for r in rows:
        point = _point(r, spec, site)
        if point is not None:
            by_day[r.day] = point
    if not by_day:
        body["reason"] = "not_collected_yet"
        return body
    body["points"] = [_public(by_day[d]) if d in by_day else _empty(d) for d in days]
    body["status"] = "ok"
    body["compare"] = _compare(db, client_id, key, subject, spec, by_day[max(by_day)], site)
    return body


def hide_google(body: dict) -> dict:
    """Режим «поддержка»: у источников Google ряд и сравнение убираются (решение 110), остаются статус и причина.
    Числа убираются при любом статусе, не только у ok."""
    if body.get("source") not in sh.GOOGLE_KEYS:
        return body
    points = [_empty(date.fromisoformat(p["day"])) for p in body.get("points") or []]
    if body.get("status") == "ok":
        return dict(body, status="no_data", reason="support_hidden", compare=None, points=points)
    return dict(body, compare=None, points=points)


def safe_series(db: Session, client_id, key: str, weeks: int) -> dict:
    """series с изоляцией сбоя: внутренняя ошибка дает status error без значений, класс ошибки в журнал."""
    try:
        return series(db, client_id, key, weeks)
    except HistoryError:
        raise
    except Exception:  # noqa: BLE001 - сбой чтения истории не должен отдавать 500 с текстом; значения не пишем
        log.warning("история чисел: ряд %s не собран (%s)", key, type(sys.exc_info()[1]).__name__)
        db.rollback()
        spec = sh.SOURCES[key]
        return {"source": key, "title": spec["title"], "origin": spec["origin"], "status": "error",
                "reason": "internal", "kind": "window" if spec.get("period") else "snapshot", "weeks": weeks,
                "from": None, "to": None, "metrics": [], "points": [], "compare": None}
