"""«Аналитика»: произвольный диапазон дат, фильтр «весь сайт / материалы Echo AI / остальные страницы» и сравнение с
исходными показателями (Issue #865, пакет П2, решение 879).

GET /api/site/health/periods принимает period = 28, 90, start или custom (с from и to, по Москве) и scope = all, echo,
rest. Числа «весь сайт» считает metric_days (решение 148), этот модуль добавляет к ответу:
- scope: {key, supported, reason, text, basis}: что за фильтр выбран и можно ли его посчитать. Фильтр, который у
  источника не поддерживается, дает status no_data, reason scope_unsupported, supported false и пустые числа: числа
  всего сайта или другого источника под чужим фильтром не подставляются (в прототипе при Google нижняя таблица
  продолжала показывать Яндекс). reason внутри scope говорит, почему: нет разреза по страницам, другая основа счета,
  у диапазона нет снимка, выключен сбор.
- baseline: сравнение с исходными показателями на момент подключения (исходный срез, решение 85) для любого периода,
  а не только «с начала»: числа периода приводятся к среднему месяцу, как у «с начала». Только у «весь сайт»;
  у наших материалов нулевой точки нет (до начала работы их не было).

Откуда числа фильтра (ничего нового не собирается, вся основа уже в базе):
- Search Console (google_search): снимок вклада статей article_contribution (решение 864) по показам и кликам страниц
  статей. «Остальные страницы» это клики сайта на той же основе минус клики статей; показы статей считаются по
  страницам, показы сайта по ресурсу, их разность не считается (разные основы, решение 864, п. 2).
- Метрика (goals): визиты людей из поиска без роботов и заявки в них (снимок article_contribution). Это не «все визиты»
  источника goals: в ответе ключ visits_organic, подпись говорит «из поиска». Остальные страницы это тот же отчет минус
  страницы статей.
- Яндекс Вебмастер (search): показы и клики Яндекса по адресам статей по дням (article_search_day, решение 154) только
  когда сбор включен и дни окончательные (article_results.final_days). Остальные страницы не считаются: итог сайта и
  мониторинг запросов считаются на разных основах.
- google_genai, google_traffic: разреза по страницам нет.

Снимки article_contribution лежат только за 28, 90 дней и «с начала» со своими датами: произвольный диапазон для них
unsupported (custom_range), сравнения с прежним периодом у них нет (previous_reason no_previous_snapshot), ряда по дням
нет (days пуст). Ряд по дням и прежний период есть только у Яндекс Вебмастера (по дням, когда сбор включен).

Правила: нет данных = «нет данных», не ноль; не приписывать Echo AI весь рост сайта (числа наших материалов отдельно,
прежнее изменение сайта не делится между «нашим» и «остальным»); Google скрыт от поддержки (решение 110, hide_google);
значения в журнал не пишутся."""
import logging
import re
import sys
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import article_contribution as ac
from echo_api import article_results
from echo_api import metric_days as md
from echo_api import site_health as sh
from echo_api import traffic_sources as ts
from echo_api.models import ArticleSearchDay, Site, YandexQaDay, now

log = logging.getLogger("echo_api.analytics_scope")

SCOPES = ("all", "echo", "rest")
CUSTOM_MAX = 366  # дней в одном произвольном диапазоне (и столько же прежнего периода)
FIXED = ("28", "90", "start")
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")

# причины фильтра, который нельзя посчитать (scope.reason), и текст простыми словами для экрана
REASONS = {
    "no_page_split": "Этот показатель по страницам сайта не собирается, поэтому для выбранной группы его нет.",
    "not_computed": "Среднюю позицию по группе материалов сервис пока не считает.",
    "other_basis": "Для остальных страниц это число не считается: у сайта и у статей оно считается по-разному.",
    "custom_range": "Для своего диапазона дат числа по группам материалов не собираются: доступны 28 дней, 90 дней "
                    "и период с начала работы.",
    "monitoring_not_enabled": "Показы и клики Яндекса по адресам статей пока не собираются.",
    "days_not_final": "Яндекс еще пересматривает данные последних дней: числа по статьям появятся, когда дни станут "
                      "окончательными.",
    "no_articles": "У сайта пока нет вышедших статей Echo AI.",
    "start_unknown": "Дата начала работы не задана.",
    "no_source_split": "Источники визитов по группам материалов не считаются: сервис знает источник визита и страницу "
                       "входа только по отдельности.",
    "too_early": "С начала работы прошло меньше 28 дней: итог по статьям считать рано.",
}


class RangeError(ValueError):
    """Неверный диапазон или фильтр в запросе: маршрут отвечает 422."""


def today_msk() -> date:
    return now().astimezone(sh.MSK).date()


def parse_range(period: str, date_from: str | None, date_to: str | None, today: date | None = None):
    """(первый день, последний день) для period = custom или None для остальных. 28, 90, start с датами и custom без
    дат это ошибка запроса (bad_range): молча выбрать другой период нельзя."""
    today = today or today_msk()
    if period != "custom":
        if date_from is not None or date_to is not None:
            raise RangeError("bad_range")
        return None
    if not date_from or not date_to or not ISO_DATE.fullmatch(date_from) or not ISO_DATE.fullmatch(date_to):
        raise RangeError("bad_range")
    try:
        first, last = date.fromisoformat(date_from), date.fromisoformat(date_to)
    except ValueError:
        raise RangeError("bad_range") from None
    if first > last or last > today:
        raise RangeError("bad_range")
    if (last - first).days + 1 > CUSTOM_MAX:
        raise RangeError("range_too_long")
    return first, last


def check_scope(scope: str) -> str:
    if scope not in SCOPES:
        raise RangeError("bad_scope")
    return scope


# ---------- сравнение с исходными показателями ----------

def baseline_block(db: Session, client_id, key: str, period: str, body: dict) -> dict:
    """Сравнение чисел периода с исходным срезом на момент подключения (решение 85). У «с начала» это уже
    previous/changes ответа, здесь тот же итог для всех периодов. Числа периода приводятся к среднему месяцу
    (MONTH_DAYS), как исходный срез; доли и позиция как есть."""
    out = {"status": "no_data", "reason": None, "scale": "month", "from": None, "to": None, "days": None,
           "values": None, "current": None, "changes": None}
    if key not in ("search", "goals"):
        out["reason"] = "no_baseline_source"  # у Google исходного среза нет (ck_site_baseline_item_source)
        return out
    cur = body.get("current")
    if cur is None or all(v is None for v in cur["values"].values()):
        out["reason"] = "no_current"
        return out
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    base = md._baseline(db, client_id, key, sh.subject_of(key, site), site)
    if base is None:
        out["reason"] = "no_baseline"
        return out
    per_month = cur if cur.get("scale") == "month" else md._per_month(key, cur)
    out.update(status="ok", reason=None, **{"from": base["from"], "to": base["to"]}, days=base["days"],
               values=base["values"], current=per_month["values"], changes=md._changes(key, per_month, base))
    return out


# ---------- фильтр по группам материалов ----------

def _metrics(source: str, keep: tuple) -> list:
    return [{"key": m[0], "label": m[1], "unit": m[2]} for m in sh.public_metrics(source) if m[0] in keep]


def _diff(site, part):
    if site is None or part is None or part > site:
        return None
    return site - part


def _scoped_body(body: dict, scope: str) -> dict:
    """Ответ под фильтром: те же постоянные поля, чисел всего сайта нет."""
    return {"source": body["source"], "title": body["title"], "origin": body["origin"], "period": body["period"],
            "status": "no_data", "reason": None, "metrics": [], "current": None, "previous": None, "changes": None,
            "compare_reason": None, "no_control": None, "days": [], "previous_days": [], "baseline": None,
            "scope": {"key": scope, "supported": True, "reason": None, "text": None, "basis": None,
                      "unsupported_metrics": []}}


def _unsupported(out: dict, reason: str, status: str = "no_data") -> dict:
    """Фильтр у источника не поддерживается или не считается: явный признак, числа пустые."""
    out["scope"].update(supported=False, reason=reason, text=REASONS.get(reason))
    out.update(status=status, reason="scope_unsupported", current=None, previous=None, changes=None, days=[],
               previous_days=[])
    return out


def _empty(out: dict, reason: str, status: str = "no_data") -> dict:
    """Фильтр поддерживается, но данных пока нет (сбор не шел, источник не подключен): не ноль и не unsupported.
    status error: последний сбор снимка закончился сбоем, это сбой, а не «нет данных»."""
    out["scope"]["reason"] = reason
    out["scope"]["text"] = REASONS.get(reason)
    out.update(status=status, reason=reason, current=None, previous=None, changes=None, days=[],
               previous_days=[])
    return out


def _block_values(block: dict, scope: str, keys: tuple):
    """Числа группы из блока вклада: echo это числа статей, rest разность сайта и статей (None, если у одного из
    чисел нет значения или статьи не больше сайта)."""
    if scope == "echo":
        return {k: block["values"].get(k) for k in keys}
    return {k: _diff(block["site"].get(k), block["values"].get(k)) for k in keys}


def _from_snapshot(db: Session, client_id, out: dict, source: str, scope: str, period: str,
                   hide_google: bool) -> dict:
    if period not in FIXED:
        return _unsupported(out, "custom_range")
    got = ac.view(db, client_id, period, hide_google=hide_google)
    block = got["google_search" if source == "google_search" else "metrika"]
    if block is None:
        return _empty(out, got.get("reason") or "not_collected_yet")
    if block["status"] != "ok":
        return _empty(out, block["reason"] or "not_collected_yet", "error" if block["status"] == "error" else "no_data")
    if source == "google_search":
        keys = ("impressions", "clicks") if scope == "echo" else ("clicks",)
        values = _block_values(block, scope, keys)
        if scope == "echo":
            shows, clicks = values["impressions"], values["clicks"]
            values["ctr"] = round(clicks * 100 / shows, 2) if shows and clicks is not None else None
            keys = keys + ("ctr",)
        out["metrics"] = _metrics("google_search", keys)
        missing = [("impressions", "other_basis"), ("ctr", "other_basis"), ("avg_position", "not_computed")] \
            if scope == "rest" else [("avg_position", "not_computed")]
        basis = "search_console_by_page"
    else:
        raw = _block_values(block, scope, ("visits", "leads"))
        values = {"visits_organic": raw["visits"], "leads": raw["leads"]}
        out["metrics"] = [{"key": "visits_organic", "label": "Визиты людей из поиска (без роботов)", "unit": "шт."},
                          {"key": "leads", "label": "Заявки в этих визитах", "unit": "шт."}]
        missing = []
        basis = "metrika_search_visits"
        if block.get("leads_reason"):
            out["scope"]["leads_reason"] = block["leads_reason"]  # цели не выбраны или набор сменился: не ноль
    out["scope"].update(basis=basis, unsupported_metrics=[{"key": k, "reason": r} for k, r in missing],
                        fetched_at=block["fetched_at"], stale=block["stale"], articles=block["articles"],
                        previous_reason="no_previous_snapshot")
    out["current"] = {"from": block["from"], "to": block["to"], "days": (date.fromisoformat(block["to"]) -
                                                                         date.fromisoformat(block["from"])).days + 1,
                      "values": values}
    out["compare_reason"] = "no_previous_snapshot"
    out["no_control"] = period == "start"
    out["status"] = "ok"
    if all(v is None for v in values.values()):
        out.update(status="no_data", reason="no_numbers")
    return out


def _yandex_echo(db: Session, client_id, out: dict, body: dict, period: str) -> dict:
    """Показы и клики Яндекса по адресам статей по дням за период ответа (и прежний период той же длины). День
    засчитывается, только когда он прочитан окончательным (read_age не меньше article_results.final_days), как в
    недельном отчете: нет такого дня в периоде, числа периода нет (не ноль)."""
    final = article_results.final_days()
    if final is None:
        return _empty(out, "monitoring_not_enabled")
    cur = body.get("current")
    if cur is None:
        return _empty(out, body.get("reason") or "not_collected_yet")
    first, last = date.fromisoformat(cur["from"]), date.fromisoformat(cur["to"])
    n = (last - first).days + 1
    prev_first = first - timedelta(days=n)
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    subject = sh.norm_subject(sh.subject_of("search", site) or "")
    qa = {r.day: r for r in db.scalars(select(YandexQaDay).where(
        YandexQaDay.client_id == client_id, YandexQaDay.day >= prev_first, YandexQaDay.day <= last))}
    sums = {}
    for d, imp, clk in db.execute(select(ArticleSearchDay.day, func.sum(ArticleSearchDay.impressions),
                                         func.sum(ArticleSearchDay.clicks)).where(
            ArticleSearchDay.client_id == client_id, ArticleSearchDay.day >= prev_first,
            ArticleSearchDay.day <= last).group_by(ArticleSearchDay.day)):
        sums[d] = (int(imp), int(clk))

    def day_ok(d: date) -> bool:
        row = qa.get(d)
        return row is not None and row.read_age >= final and sh.norm_subject(row.subject or "") == subject

    def point(d: date) -> dict:
        if not day_ok(d):
            return {"day": d.isoformat(), "state": "missing", "values": None}
        imp, clk = sums.get(d, (0, 0))  # день прочитан окончательным: статьи без строки в этот день вне охвата, не ноль
        return {"day": d.isoformat(), "state": "ok", "values": {"impressions": imp, "clicks": clk}}

    def window(a: date, b: date) -> dict:
        pts = [point(a + timedelta(days=i)) for i in range((b - a).days + 1)]
        whole = all(p["state"] == "ok" for p in pts)
        vals = {k: sum(p["values"][k] for p in pts) if whole else None for k in ("impressions", "clicks")}
        vals["ctr"] = round(vals["clicks"] * 100 / vals["impressions"], 2) \
            if whole and vals["impressions"] else None
        return {"from": a.isoformat(), "to": b.isoformat(), "days": len(pts), "values": vals,
                "days_missing": sum(1 for p in pts if p["state"] != "ok")}, pts

    cur_w, pts = window(first, last)
    prev_w, prev_pts = window(prev_first, first - timedelta(days=1)) if period != "start" else (None, [])
    out["metrics"] = _metrics("search", ("impressions", "clicks", "ctr"))
    out["scope"].update(basis="yandex_webmaster_queries_by_page", articles=_count_articles(db, client_id, last),
                        unsupported_metrics=[{"key": "avg_position", "reason": "not_computed"}])
    out["current"], out["days"], out["previous_days"] = cur_w, pts, prev_pts
    if all(v is None for v in cur_w["values"].values()):
        return _empty(out, "days_not_final")
    out["status"] = "ok"
    if prev_w is None:
        out["compare_reason"] = "no_previous_period"  # «с начала» с прежним периодом не сравнивается
        out["no_control"] = True
    elif all(v is None for v in prev_w["values"].values()):
        out["compare_reason"] = "no_previous_period"
    else:
        out["previous"] = prev_w
        out["changes"] = {k: _change(cur_w["values"][k], prev_w["values"][k]) for k in ("impressions", "clicks", "ctr")}
    return out


def _change(cur, prev) -> dict:
    if cur is None or prev is None:
        return {"delta": None, "pct": None}
    return {"delta": round(cur - prev, 2), "pct": round((cur - prev) * 100 / prev, 1) if prev > 0 else None}


def _count_articles(db: Session, client_id, last: date) -> int:
    """Вышедшие на сайт и не снятые статьи на последний день периода (по Москве)."""
    return sum(1 for _pid, _url, day in article_results.site_pages(db, client_id, limit=None) if day <= last)


def apply_scope(db: Session, client_id, key: str, period: str, scope: str, body: dict,
                hide_google: bool = False) -> dict:
    """Ответ под фильтром scope = echo или rest. body: ответ «весь сайт» за тот же период (даты и статус). Только
    чтение. Числа всего сайта в ответ не попадают."""
    out = _scoped_body(body, scope)
    if key in ("google_genai", "google_traffic"):
        return _unsupported(out, "no_page_split")
    if key == "search":
        if scope == "rest":
            return _unsupported(out, "other_basis")
        return _yandex_echo(db, client_id, out, body, period)
    # google_search и goals: снимки вклада статей
    return _from_snapshot(db, client_id, out, key, scope, period, hide_google)


# ---------- общий вход ----------

def view(db: Session, client_id, key: str, period: str, scope: str = "all", date_from: str | None = None,
         date_to: str | None = None, hide_google: bool = False) -> dict:
    """Ответ GET /api/site/health/periods с произвольным диапазоном, фильтром групп материалов и сравнением с исходным
    срезом. Ошибка запроса: RangeError или metric_days.DaysError (422)."""
    check_scope(scope)
    custom = parse_range(period, date_from, date_to)
    body = md.safe_periods(db, client_id, key, period, custom=custom)
    if scope == "all":
        body["scope"] = {"key": "all", "supported": True, "reason": None, "text": None, "basis": None,
                         "unsupported_metrics": []}
        body["baseline"] = baseline_block(db, client_id, key, period, body)
    else:
        try:
            body = apply_scope(db, client_id, key, period, scope, body, hide_google=hide_google)
        except Exception:  # noqa: BLE001 - сбой фильтра не должен отдавать 500 с текстом; значения не пишем
            log.warning("фильтр аналитики: %s не собран (%s)", key, type(sys.exc_info()[1]).__name__)
            db.rollback()
            body = dict(_scoped_body(body, scope), status="error", reason="internal")
    if custom is not None:
        body["range"] = {"from": custom[0].isoformat(), "to": custom[1].isoformat()}
    return body


def traffic_view(db: Session, client_id, days: int = 28, date_from: str | None = None, date_to: str | None = None,
                 source: str = "all", scope: str = "all") -> dict:
    """Ответ GET /api/site/traffic-sources с диапазоном дат, фильтром системы (source = all, yandex, google) и группы
    материалов. Разреза «источник визита × страница входа» в базе нет (снимки по страницам не делятся по системе и
    источнику), поэтому у echo и rest ответ явно «не поддерживается», а не чисто сайта. Ошибка запроса: RangeError."""
    check_scope(scope)
    if source != "all" and source not in ts.ENGINES:
        raise RangeError("bad_source")
    if (date_from is None) != (date_to is None):
        raise RangeError("bad_range")
    window = parse_range("custom", date_from, date_to) if date_from is not None else None
    try:
        body = ts.safe_report(db, client_id, days, window=window, engine=source)
    except ts.ReportError as exc:
        raise RangeError(str(exc)) from None
    body["scope"] = {"key": scope, "supported": True, "reason": None, "text": None, "basis": None,
                     "unsupported_metrics": []}
    if scope != "all":
        body.update(status="no_data", reason="scope_unsupported", rows=[], ai=[], total=None, previous_period=None)
        body["scope"].update(supported=False, reason="no_source_split", text=REASONS["no_source_split"])
    if window is not None:
        body["range"] = {"from": window[0].isoformat(), "to": window[1].isoformat()}
    return body
