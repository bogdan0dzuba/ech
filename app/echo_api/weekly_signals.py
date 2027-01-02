"""Сигналы недельного отчета, версия 1 (Issue #720, B5.9, docs/WEEKLY-REPORT.md, раздел 5, решение 786).

Сигнал это наблюдение по правилу с порогом, а не вывод о причине и не обещание. Без ИИ и без внешних вызовов: правила
читают таблицы, которые уже пишут сборщики, и части той же недели (weekly_report.Ctx). Окно сигналов 28 дней по
воскресенье недели отчета. У каждой находки: правило и версия, система, предмет, числа, по которым она сработала
(numbers: основание, исходные строки после замены не воспроизводятся), очки и ссылки на исходные строки (refs).

Правила честности (AGENTS.md, решения 110, 153):
- правило без нужных данных не считается и пишет «не считалось: <чего нет>», а не «сигналов нет». Нет строки в ответе
  не ноль, кроме дней Яндекса, прочитанных целиком (no_impressions);
- до MAX_PER_RULE находок на правило и систему по очкам: находки одного правила не вытесняют другие, Google не вытесняет
  Яндекс;
- находка на данных Google (система google) хранится с флагом google и audience client: ее стирает
  connections.erase_google_data, поддержка видит у нее только число по правилу;
- текст запроса не хранится нигде: у находки по запросу subject это HMAC ключа запроса (query_norm.key) с ключом
  платформы и client_id; текст при показе берется соединением ключа с нынешним снимком wm_query, выпал из снимка:
  «запрос больше не в снимке». Находки по запросам Яндекса стирает webmaster_queries.erase;
- «новый»: пары правило-система-предмет не было в непосредственно предыдущем отчете проекта с частью signals; если
  правило для этой системы там не считалось (или отчета нет), новых нет (счетчик в Telegram не раздувается).

Сборка вызывается из weekly_report.build_parts в той же транзакции, что части; сбой модуля не отменяет части (сигналы
получают «не считалось: internal», код К5 шапки 1). Читает отчет weekly_report.week_view (view).
"""
import hashlib
import hmac
import logging
import math
from collections import Counter
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import article_results, crypto
from echo_api import metric_days as md
from echo_api import site_health as sh
from echo_api import strategy as st
from echo_api import webmaster_queries as wq
from echo_api.models import (
    Article,
    ArticleResult,
    ArticleSearchDay,
    Publication,
    SiteMetricHistory,
    WeeklyReportPart,
    WeeklySignal,
    YandexQaDay,
)

log = logging.getLogger("echo_api.weekly_signals")

RULES_VERSION = 1
WINDOW_DAYS = 28  # окно сигналов: 28 дней по воскресенье недели отчета
MAX_PER_RULE = 10  # находок на правило и систему
NEAR_TOP = (8.0, 20.0)  # средняя позиция от и до включительно
NEAR_TOP_SHOWS = 20
LOW_CTR_POSITION = 10.0  # позиция до 10 включительно
LOW_CTR_SHOWS = 50
LOW_CTR = 0.02  # доля кликов от показов: ниже порога
YOUNG_DAYS = 28  # статьи младше 28 дней оценивает когорта возраста (раздел 4.3 плана), near_top и low_ctr их пропускают
NO_IMPRESSIONS_AGE = 28
NOT_IN_SEARCH_AGE = sh.LATE_DAYS  # статья старше 14 дней не в поиске Яндекса
EMPTY_RUN = 2  # дней подряд без чисел
DROP_PCT = 30  # падение клика или визитов к прошлой неделе, процентов и больше
SEVERITY_WEIGHT = (("fatal", 100), ("critical", 10), ("possible", 1))  # вес важности проблемы Вебмастера
QUERY_SLACK = (-3, 7)  # конец периода снимка запросов относительно воскресенья недели: окно сборщика сдвинуто не больше
EMPTY_KEYS = ("search", "goals", "google_search", "google_genai", "google_traffic")
# объем источника за день (решение 805, приемка С3): день без чисел или с нулем объема это пустой день; ноль кликов при
# показах (выходные малого сайта) или ноль людей при визитах роботов это настоящие числа, не пустой день; нулевой объем
# при ненулевом числе правила (клики без показов) тоже не пустой день (#818)
EMPTY_VOLUME = {"search": "impressions", "google_search": "impressions", "google_genai": "impressions",
                "goals": "visits", "google_traffic": "sessions"}
DROP_KEYS = ("search", "goals", "google_search", "google_traffic")
PRIMARY_METRIC = {"search": "clicks", "goals": "visits_no_robots", "google_search": "clicks", "google_genai": "clicks",
                  "google_traffic": "sessions"}
STALE_STATUSES = ("stale", "error", "action_required")
SITE_SOURCES = ("probe", "speed", "sitemap")  # проверки сайта, а не системы поиска
SYSTEMS = {
    "yandex_not_in_search": ("yandex",),
    "site_problems": ("yandex",),
    "source_stale": ("yandex", "google", "site"),
    "empty_days": ("yandex", "google"),
    "site_drop": ("yandex", "google"),
    "near_top": ("yandex", "google"),
    "low_ctr": ("yandex", "google"),
    "no_impressions": ("yandex", "google"),
}
VIEW_PARTS = ("signals", "signals_google")  # части с правилами: в ответе API их показывает signals
TEAM_ONLY_RULES = ("site_problems",)  # правило только для команды: клиенту его статус не показывается
QUERY_KEY_LABEL = "weekly-signal-query-v1"

REASONS = {
    "team_review": "есть наблюдения для команды, она их уже видит",
    "internal": "правило не посчиталось из-за сбоя сервиса, команда видит его в журнале",
    "no_articles": "наших вышедших статей на сайте пока нет",
    "index_not_checked": "состояние статей в поиске Яндекса еще не проверялось",
    "no_fresh_point": "нет свежей точки данных не раньше чем за 3 дня до конца недели",
    "no_numbers": "источник не дал чисел",
    "no_sources": "ни один источник правила не подключен или не дал чисел за неделю",
    "source_not_fresh": "источник устарел или в сбое: числа недели для правила не годятся",
    "previous_week_incomplete": "у прошлой недели нет всех чисел: сравнивать не с чем",
    "days_incomplete": "у недели или прошлой недели не хватает дней: числа нет",
    "small_base": "прошлая неделя меньше порога малой выборки: процентов и сигнала нет",
    "monitoring_not_enabled": "мониторинг запросов Яндекса по адресам еще не включен",
    "days_not_final": "Яндекс еще не досчитал все 28 дней окна: сигнал был бы по неполным числам",
    "snapshot_not_for_week": "снимок запросов Яндекса не относится к концу этой недели",
    "key_unavailable": "ключ платформы недоступен: находки по запросам не считаются",
    "google_window_not_collected": "страницы и запросы Google еще не собираются (снимки вклада статей и Search Console "
                                   "по запросам и страницам)",
    "too_young": "статья младше 28 дней: рано судить",
    "not_covered": "статья не входила в чтение Яндекса хотя бы за один день окна (другой сайт, нет адреса): не ноль",
    "position_unknown": "у страницы нет средней позиции",
    "clicks_unknown": "у запроса нет числа кликов",
    "empty_key": "в запросе нет значимых слов",
    "articles_without_index_state": "у статьи нет состояния в поиске Яндекса",
    "date_unknown": "у статьи неизвестна дата выхода",
    "not_for_system": "правило не применимо",
    # причины закрытия источника (site_health.gate): правило его не читает
    "not_connected": "сервис не подключен",
    "site_missing": "сайт клиента не указан",
    "host_not_selected": "сайт в Яндекс Вебмастере не выбран",
    "counter_not_selected": "счетчик Яндекс Метрики не выбран",
    "google_not_connected": "Google не подключен",
    "google_scope_not_granted": "Google не дал нужного права",
    "queries_erased": "запросы Яндекса стерты при отключении Яндекса",
    "google_no_rows": "Google не вернул строк за период",
    "wm_not_loaded": "Яндекс еще собирает данные по сайту",
    "wm_not_indexed": "Яндекс отвечает, что сайта нет в поиске",
    "not_loaded": "Яндекс еще собирает данные по сайту",
    "not_indexed": "Яндекс отвечает, что сайта нет в поиске",
    "metrika_no_visits": "Метрика не зафиксировала визитов за период",
    **{"google_" + r: "Google: доступ нужно обновить"
       for r in ("scopes_missing", "refresh_rejected", "no_refresh_token", "api_rejected")},
    "gsc_not_selected": "сайт в Search Console не выбран",
    "ga4_not_selected": "ресурс GA4 не выбран",
    "disabled": "сбор запросов Яндекса выключен",
    "not_collected": "запросы Яндекса еще не собирались",
    "empty": "Яндекс не прислал запросов за период",
    "host_changed": "сайт Вебмастера сменился: снимок запросов прежнего сайта не берется",
}
UNKNOWN_REASON = "источник недоступен для правила (код в журнале сборки отчета)"


def reason_text(code: str | None) -> str | None:
    """Текст причины «не считалось» по ее коду; неизвестный код (причина закрытия источника, сбой сборщика) получает
    общий текст, а не пустое место."""
    if code is None:
        return None
    return REASONS.get(code) or UNKNOWN_REASON


# ---------- вспомогательное ----------

def _wr():
    """weekly_report импортирует этот модуль: обратный импорт на месте, без цикла."""
    from echo_api import weekly_report

    return weekly_report


def query_id(client_id, topic_key: str) -> str:
    """Опознаватель запроса без текста: первые 16 байт HMAC-SHA256 ключа запроса с ключом платформы (производным от
    TOKEN_ENC_KEY) и client_id (один и тот же запрос у двух клиентов дает разные значения). Меняется с ключом
    платформы: тогда находки прежних недель остаются, а текст к ним не находится."""
    key = crypto.derive(QUERY_KEY_LABEL)
    return hmac.new(key, ("%s|%s" % (client_id, topic_key)).encode(), hashlib.sha256).digest()[:16].hex()


class Result:
    """Итог правила для одной системы: находки, число проверенных источников и пропуски с причинами."""

    def __init__(self):
        self.found = []
        self.evaluated = 0
        self.kinds = set()  # виды предметов, источник которых посчитался (article, query, source, site)
        self.skipped = []  # [{"subject": ..., "reason": код, "count": n}]
        self.why = None  # причина «не считалось», когда проверенных источников нет

    def skip(self, subject: str, reason: str, count: int | None = None) -> None:
        item = {"subject": subject, "reason": reason}
        if count is not None:
            item["count"] = count
        self.skipped.append(item)
        if self.why is None:
            self.why = reason

    def mark(self, kind: str) -> None:
        self.evaluated += 1
        self.kinds.add(kind)

    def counted(self) -> bool:
        return self.evaluated > 0


def _finding(rule: str, system: str, audience: str, kind: str, subject: str, numbers: dict, refs: list,
             score: float) -> dict:
    # находка на данных Google всегда client (решение 110, п. 4): поддержке числа Google не видны
    if not all(math.isfinite(v) for v in (score, *numbers.values()) if isinstance(v, float)):
        raise ValueError("не число")  # база такую строку не примет: без находок остается правило, а не вся неделя
    return {"rule": rule, "system": system, "audience": "client" if system == "google" else audience,
            "subject_kind": kind, "subject": subject, "numbers": numbers, "refs": refs, "score": float(score)}


def _system_of(key: str) -> str:
    if key in sh.GOOGLE_KEYS:
        return "google"
    return "site" if key in SITE_SOURCES else "yandex"


def _in_scope(ctx, system: str) -> bool:
    """Правила идут двумя проходами: общие системы (Яндекс, сайт) и Google. Сбой в данных Google не должен задевать
    правила Яндекса и общую шапку отчета (решение 110, правило частей Google)."""
    return (system == "google") == (ctx.scope == "google")


def _published_known(ctx) -> tuple[list, int]:
    """([(publication_id, день выхода по Москве)], число вышедших без даты) наших статей сайта, без снятых."""
    wr = _wr()
    known, unknown = [], 0
    for pid, at in wr._published(ctx):
        if at is None:
            unknown += 1
        else:
            known.append((pid, wr._msk(at)))
    return known, unknown


def _closed_reason(closed: dict) -> str:
    return closed.get("reason") or closed["status"]


# ---------- правила ----------

def rule_yandex_not_in_search(ctx, out: dict) -> None:
    """Статья старше 14 дней не найдена в поиске Яндекса по выборке Вебмастера (article_result yandex_index, состояние
    на дату проверки). Формулировка «не найдена по выборке», а не «исключена»: статусов исключения в данных нет."""
    if ctx.scope == "google":
        return
    res = out[("yandex_not_in_search", "yandex")]
    closed = ctx.gate("indexing")
    if closed is not None:
        res.skip("indexing", _closed_reason(closed))
        return
    known, unknown = _published_known(ctx)
    if not known and not unknown:
        res.skip("articles", "no_articles")
        return
    states = {r.publication_id: r for r in ctx.db.scalars(select(ArticleResult).where(
        ArticleResult.client_id == ctx.client_id, ArticleResult.source == "yandex_index",
        ArticleResult.span == "index", ArticleResult.status == "ok"))}
    if not states:
        res.skip("article_result", "index_not_checked")
        return
    res.mark("article")
    without = 0
    for pid, day in known:
        age = (ctx.end - day).days
        if age <= NOT_IN_SEARCH_AGE:
            continue
        row = states.get(pid)
        if row is None or row.state not in ("in_search", "not_in_search"):
            without += 1
            continue
        if row.state == "not_in_search":
            res.found.append(_finding(
                "yandex_not_in_search", "yandex", "client", "article", str(pid),
                {"days_since_publish": age, "published_on": day.isoformat(), "checked_at": row.fetched_at.isoformat(),
                 "wording": "not_found_in_sample"},
                [{"table": "article_result", "publication_id": str(pid), "source": "yandex_index", "span": "index"}],
                age))
    if without:
        res.skip("articles", "articles_without_index_state", without)
    if unknown:
        res.skip("articles", "date_unknown", unknown)


def rule_site_problems(ctx, out: dict) -> None:
    """Счетчик диагностики Вебмастера по важности больше нуля. Предмет находки это важность: отдельных проблем в данных
    нет. Точка не раньше чем за 3 дня до воскресенья, прошлая такая же для сравнения."""
    if ctx.scope == "google":
        return
    res = out[("site_problems", "yandex")]
    closed = ctx.gate("diagnostics")
    if closed is not None:
        res.skip("diagnostics", _closed_reason(closed))
        return
    subject = sh.norm_subject(sh.subject_of("diagnostics", ctx.site))

    def point(end: date):
        return ctx.db.scalar(select(SiteMetricHistory).where(
            SiteMetricHistory.client_id == ctx.client_id, SiteMetricHistory.source == "diagnostics",
            SiteMetricHistory.subject == subject, SiteMetricHistory.grain == "snapshot",
            SiteMetricHistory.day >= end - timedelta(days=3), SiteMetricHistory.day <= end)
            .order_by(SiteMetricHistory.day.desc()).limit(1))

    cur, prev = point(ctx.end), point(ctx.prev_end)
    if cur is None or not isinstance(cur.data, dict):
        res.skip("diagnostics", "no_fresh_point")
        return
    seen = False
    for severity, weight in SEVERITY_WEIGHT:
        count = cur.data.get("problems_" + severity)
        if not isinstance(count, int) or isinstance(count, bool):
            continue
        seen = True
        before = prev.data.get("problems_" + severity) if prev is not None and isinstance(prev.data, dict) else None
        if count > 0:
            res.found.append(_finding(
                "site_problems", "yandex", "team", "site", severity,
                {"severity": severity, "count": count, "previous_count": before if isinstance(before, int) else None,
                 "day": cur.day.isoformat(), "previous_day": prev.day.isoformat() if prev is not None else None},
                [{"table": "site_metric_history", "source": "diagnostics", "grain": "snapshot",
                  "day": cur.day.isoformat()}],
                weight * count))
    if seen:
        res.mark("site")
    else:
        res.skip("diagnostics", "no_numbers")


def rule_source_stale(ctx, out: dict) -> None:
    """Источник устарел, в сбое или нужен доступ: по статусу «Здоровья сайта» на дату сборки. action_required это
    «Нужно от вас» (client), остальное команде (team); у Google всегда client."""
    for system in SYSTEMS["source_stale"]:
        if not _in_scope(ctx, system):
            continue
        reasons = []
        for key in ctx.health:
            if _system_of(key) != system:
                continue
            closed = ctx.gate(key) if key in sh.SOURCES else ctx.health[key] if (
                ctx.health[key].get("status") == "not_connected") else None  # «connection» не источник чисел
            if closed is None or closed.get("status") not in ("no_data", "not_connected"):
                reasons = None  # есть источник, который можно прочесть, или он ждет действия клиента
                break
            reasons.append((key, _closed_reason(closed)))
        if reasons:  # все источники системы закрыты (не подключена): «сигналов нет» было бы ложью
            out[("source_stale", system)].skip(reasons[0][0], reasons[0][1])
        else:
            out[("source_stale", system)].mark("source")
    for key, src in ctx.health.items():
        status = src.get("status")
        if status not in STALE_STATUSES or not _in_scope(ctx, _system_of(key)):
            continue
        system = _system_of(key)
        observed = src.get("observed_at")
        days = None
        if observed:
            try:
                days = max((ctx.end - sh._aware(datetime.fromisoformat(observed)).astimezone(sh.MSK).date()).days, 0)
            except ValueError:
                days = None
        out[("source_stale", system)].found.append(_finding(
            "source_stale", system, "client" if status == "action_required" else "team", "source", key,
            {"status": status, "reason": src.get("reason"), "days_without_data": days, "as_of": ctx.today.isoformat()},
            [{"table": "site_health", "source": key}], days or 0))


def _longest_run(days: list) -> int:
    best = run = 0
    prev = None
    for day in days:
        run = run + 1 if prev is not None and (day - prev).days == 1 else 1
        best, prev = max(best, run), day
    return best


def _metric_of(key: str, values: dict, other: dict) -> str | None:
    """Показатель источника для сравнения недель: у Метрики визиты без роботов, а если фильтр не дал числа, визиты."""
    metric = PRIMARY_METRIC[key]
    if key == "goals" and (values.get(metric) is None or other.get(metric) is None):
        return "visits"
    return metric


def rule_empty_days(ctx, out: dict) -> None:
    """2 и больше дня подряд без чисел или с нулем объема источника (EMPTY_VOLUME: показы, визиты, сеансы) при живом
    источнике (собран свежо, без сбоя) и прошлой неделе не ниже порога малой выборки: у малого сайта дни без показов и
    визитов обычны, без этого условия сигнал был бы ложным. Нулевой день считается: по решению 805 тихий день внутри
    истории записан нулем сервиса, и провал посреди недели (снят счетчик, сайт выпал из поиска) выглядит как подряд
    нулевые дни, а не пустые. Ноль одного числа правила при ненулевом объеме (показы без кликов) пустым не считается
    (приемка PR 805, С3), как и несогласованный день с нулем объема при ненулевом числе правила (клики без показов). Поле находки days_empty: дни без чисел или с нулем объема."""
    wr = _wr()
    for key in (k for k in EMPTY_KEYS if _in_scope(ctx, _system_of(k))):
        res = out[("empty_days", _system_of(key))]
        closed = ctx.gate(key)
        if closed is not None:
            res.skip(key, _closed_reason(closed))
            continue
        if ctx.health.get(key, {}).get("status") != "ok":
            res.skip(key, "source_not_fresh")
            continue
        summary = ctx.summary(key)
        before = summary["previous"]["values"] if summary.get("previous") else {}
        metric = _metric_of(key, summary["week"]["values"] if summary.get("week") else {}, before)
        value = before.get(metric)
        if value is None:
            res.skip(key, "previous_week_incomplete")
            continue
        res.mark("source")
        if value < wr.MIN_BASE[metric]:
            res.skip(key, "small_base")
            continue
        subject = sh.norm_subject(sh.subject_of(key, ctx.site))
        rows = md.day_rows(ctx.db, ctx.client_id, key, subject, ctx.week, ctx.end)
        empty = []
        for day in sorted(rows):
            vals = md._values(rows[day], key, ctx.site)
            if vals is not None and (all(v is None for v in vals.values()) or vals.get(EMPTY_VOLUME[key]) == 0 and not vals.get(metric)):
                empty.append(day)
        run = _longest_run(empty)
        if run >= EMPTY_RUN:
            res.found.append(_finding(
                "empty_days", _system_of(key), "client", "source", key,
                {"metric": metric, "days_empty": len(empty), "longest_run": run,
                 "empty_days": [d.isoformat() for d in empty], "previous_week": value},
                [{"table": "site_metric_history", "source": key, "grain": "day", "from": ctx.week.isoformat(),
                  "to": ctx.end.isoformat()}], run))


def rule_site_drop(ctx, out: dict) -> None:
    """Клики или визиты недели ниже прошлой на 30% и больше при прошлой неделе не меньше порога малой выборки. Числа
    недели берутся из тех же сумм, что в разделе «Весь сайт»; причину падения правило не называет."""
    wr = _wr()
    for key in (k for k in DROP_KEYS if _in_scope(ctx, _system_of(k))):
        res = out[("site_drop", _system_of(key))]
        closed = ctx.gate(key)
        if closed is not None:
            res.skip(key, _closed_reason(closed))
            continue
        summary = ctx.summary(key)
        cur = summary["week"]["values"] if summary.get("week") else {}
        before = summary["previous"]["values"] if summary.get("previous") else {}
        metric = _metric_of(key, cur, before)
        now_v, was = cur.get(metric), before.get(metric)
        if now_v is None or was is None:
            res.skip(key, "days_incomplete")
            continue
        res.mark("source")
        if was < wr.MIN_BASE[metric]:
            res.skip(key, "small_base")
            continue
        if (was - now_v) * 100 >= DROP_PCT * was:
            res.found.append(_finding(
                "site_drop", _system_of(key), "client", "source", key,
                {"metric": metric, "now": now_v, "before": was, "pct": round((now_v - was) * 100 / was, 1)},
                [{"table": "site_metric_history", "source": key, "grain": "day", "from": ctx.prev_start.isoformat(),
                  "to": ctx.end.isoformat()}], was - now_v))


# ---------- окно 28 дней: страницы наших статей и запросы Яндекса ----------

def _article_window(ctx) -> dict:
    """Показы, клики и позиция Яндекса по адресам наших статей за 28 дней по последний окончательный день, не раньше чем
    за article_results.QA_SHIFT_MAX дней до воскресенья: отчет собирается раньше, чем оно станет окончательным.
    {"reason": код} если окно считать нельзя; иначе {"pages": {publication_id: {...}}, "covered": {publication_id: дней со строкой},
    "known": [(id, день выхода)]}. Окно годится, только если каждый из 28 дней прочитан целиком и окончательно
    (article_results.final_days). Статья со строкой не за каждый день окна в чтениях участвовала не всегда (вне охвата:
    другой сайт, нет адреса, правило судит по ней не может), см. _article_rules."""
    closed = ctx.gate("search")
    if closed is not None:
        return {"reason": _closed_reason(closed)}
    final = article_results.final_days(ctx.db, ctx.client_id)
    if not article_results.search_was_read(ctx.db, ctx.client_id):
        return {"reason": "monitoring_not_enabled"}
    if final is None:
        return {"reason": "days_not_final"}
    known, unknown = _published_known(ctx)
    if not known and not unknown:
        return {"reason": "no_articles"}
    earliest = ctx.end - timedelta(days=article_results.QA_SHIFT_MAX)
    host = sh.norm_subject(sh.subject_of("search", ctx.site) or "")
    ready = {day for day, subject in ctx.db.execute(select(YandexQaDay.day, YandexQaDay.subject).where(
        YandexQaDay.client_id == ctx.client_id, YandexQaDay.day > earliest - timedelta(days=WINDOW_DAYS),
        YandexQaDay.day <= ctx.end, YandexQaDay.read_age >= final)) if sh.norm_subject(subject or "") == host}
    last = max(ready, default=None)
    if last is None or last < earliest:
        return {"reason": "days_not_final"}
    first = last - timedelta(days=WINDOW_DAYS - 1)
    if any(first + timedelta(days=i) not in ready for i in range(WINDOW_DAYS)):
        return {"reason": "days_not_final"}
    mine = {pid for pid, _ in known}
    acc, covered = {}, {}
    for row in ctx.db.scalars(select(ArticleSearchDay).where(
            ArticleSearchDay.client_id == ctx.client_id, ArticleSearchDay.day >= first,
            ArticleSearchDay.day <= last)):
        if row.publication_id not in mine:
            continue
        covered[row.publication_id] = covered.get(row.publication_id, 0) + 1
        slot = acc.setdefault(row.publication_id, {"impressions": 0, "clicks": 0, "weighted": 0.0, "pos_known": True})
        slot["impressions"] += row.impressions
        slot["clicks"] += row.clicks
        if row.impressions > 0:
            if row.position is None:
                slot["pos_known"] = False
            else:
                slot["weighted"] += row.impressions * row.position
    for slot in acc.values():
        slot["position"] = (round(slot["weighted"] / slot["impressions"], 2)
                            if slot["impressions"] > 0 and slot["pos_known"] else None)
    return {"pages": acc, "covered": covered, "known": known, "unknown": unknown, "from": first, "to": last}


def _query_groups(ctx) -> dict:
    """Запросы последнего снимка Вебмастера, сведенные по ключу запроса: показы и клики суммой (клики только если они
    известны у всех запросов ключа), позиция средняя, взвешенная показами, по запросам с известной позицией. Текст
    запроса дальше не идет. {"reason": код} если снимка для недели нет."""
    row, why = wq._current(ctx.db, ctx.client_id)
    if row is None:
        return {"reason": why or "not_collected"}
    if row.status != "ok":
        return {"reason": row.error if row.status == "error" and row.error else row.status}
    if row.period_to is None:
        return {"reason": "snapshot_not_for_week"}
    delta = (row.period_to - ctx.end).days
    if not QUERY_SLACK[0] <= delta <= QUERY_SLACK[1]:
        return {"reason": "snapshot_not_for_week"}
    groups, empty_key = {}, 0
    for item in row.rows or []:
        key = st.topic_key(item.get("query") or "")
        if not key:
            empty_key += 1
            continue
        shows = item.get("shows")
        if not isinstance(shows, int) or isinstance(shows, bool):
            continue
        g = groups.setdefault(key, {"shows": 0, "clicks": 0, "clicks_known": True, "weighted": 0.0, "pos_shows": 0,
                                    "queries": 0})
        g["queries"] += 1
        g["shows"] += shows
        clicks = item.get("clicks")
        if isinstance(clicks, int) and not isinstance(clicks, bool):
            g["clicks"] += clicks
        else:
            g["clicks_known"] = False
        pos = item.get("position")
        if isinstance(pos, (int, float)) and not isinstance(pos, bool) and shows > 0:
            g["weighted"] += shows * pos
            g["pos_shows"] += shows
    for g in groups.values():
        g["position"] = round(g["weighted"] / g["pos_shows"], 2) if g["pos_shows"] else None
        if not g["clicks_known"]:
            g["clicks"] = None
    return {"groups": groups, "empty_key": empty_key, "from": row.period_from, "to": row.period_to,
            "fetched_at": row.fetched_at}


def rules_window(ctx, out: dict) -> None:
    """near_top, low_ctr и no_impressions: страницы наших статей (article_search_day, Яндекс) и запросы сайта (wm_query,
    Яндекс). Google: страницы и запросы Search Console и снимки вклада статей этот модуль не читает (задачи #717, #613):
    «не считалось»."""
    if ctx.scope == "google":
        for rule in ("near_top", "low_ctr", "no_impressions"):
            out[(rule, "google")].skip("google", "google_window_not_collected")
        return
    articles = _article_window(ctx)
    if "reason" in articles:
        for rule in ("near_top", "low_ctr", "no_impressions"):
            out[(rule, "yandex")].skip("articles", articles["reason"])
    else:
        _article_rules(ctx, articles, out)
    # запросы сайта: только near_top и low_ctr (у запроса без показов строки нет)
    try:
        crypto.derive(QUERY_KEY_LABEL)  # ключ платформы недоступен: находок по запросам нет, а не сбой всех правил
        groups = _query_groups(ctx)
    except crypto.KeyUnavailable:
        groups = {"reason": "key_unavailable"}
    if "reason" in groups:
        for rule in ("near_top", "low_ctr"):
            out[(rule, "yandex")].skip("queries", groups["reason"])
        return
    _query_rules(ctx, groups, out)


def _article_rules(ctx, win: dict, out: dict) -> None:
    near, low, none = (out[("near_top", "yandex")], out[("low_ctr", "yandex")], out[("no_impressions", "yandex")])
    for res in (near, low, none):
        res.mark("article")
    young = unknown_pos = outside = 0

    def refs(pid) -> list:
        return [{"table": "article_search_day", "publication_id": str(pid), "from": win["from"].isoformat(),
                 "to": win["to"].isoformat()}]

    for pid, day in win["known"]:
        age = (win["to"] - day).days  # на конец окна Яндекса: статья, вышедшая позже его начала, еще молода
        if age >= min(YOUNG_DAYS, NO_IMPRESSIONS_AGE) and win["covered"].get(pid, 0) < WINDOW_DAYS:
            # статья не участвовала в чтении хотя бы одного дня окна: ее нули и суммы не доказаны (вне охвата)
            outside += 1
            continue
        slot = win["pages"].get(pid)
        shows = slot["impressions"] if slot else 0
        if age >= NO_IMPRESSIONS_AGE and shows == 0:
            # каждый день окна прочитан целиком, статья в каждом чтении участвовала, показов нет: это не «нет данных»
            none.found.append(_finding("no_impressions", "yandex", "client", "article", str(pid),
                                       {"age_days": age, "published_on": day.isoformat(), "impressions": 0,
                                        "window_days": WINDOW_DAYS}, refs(pid), age))
        if age < YOUNG_DAYS:
            young += 1
            continue
        if not slot or shows == 0:
            continue
        pos = slot["position"]
        if pos is None:
            unknown_pos += 1
            continue
        numbers = {"impressions": shows, "clicks": slot["clicks"], "position": pos, "age_days": age,
                   "window_days": WINDOW_DAYS}
        if shows >= NEAR_TOP_SHOWS and NEAR_TOP[0] <= pos <= NEAR_TOP[1]:
            near.found.append(_finding("near_top", "yandex", "client", "article", str(pid), numbers, refs(pid),
                                       shows * (21 - pos)))
        ctr = slot["clicks"] / shows
        if shows >= LOW_CTR_SHOWS and pos <= LOW_CTR_POSITION and ctr < LOW_CTR:
            low.found.append(_finding("low_ctr", "yandex", "client", "article", str(pid),
                                      dict(numbers, ctr=round(ctr * 100, 2)), refs(pid), shows * (LOW_CTR - ctr)))
    for res in (near, low):
        if young:
            res.skip("articles", "too_young", young)
        if unknown_pos:
            res.skip("articles", "position_unknown", unknown_pos)
    if outside:
        for res in (near, low, none):
            res.skip("articles", "not_covered", outside)
    if win["unknown"]:
        none.skip("articles", "date_unknown", win["unknown"])


def _query_rules(ctx, groups: dict, out: dict) -> None:
    near, low = out[("near_top", "yandex")], out[("low_ctr", "yandex")]
    near.mark("query")
    low.mark("query")
    no_clicks = 0
    window = {"from": groups["from"].isoformat() if groups["from"] else None, "to": groups["to"].isoformat()}
    refs = [{"table": "wm_query", "fetched_at": groups["fetched_at"].isoformat() if groups["fetched_at"] else None}]
    for key, g in groups["groups"].items():
        shows, pos = g["shows"], g["position"]
        if pos is None:
            continue
        numbers = {"impressions": shows, "clicks": g["clicks"], "position": pos, "queries": g["queries"],
                   "window": window}
        if shows >= NEAR_TOP_SHOWS and NEAR_TOP[0] <= pos <= NEAR_TOP[1]:
            near.found.append(_finding("near_top", "yandex", "client", "query", query_id(ctx.client_id, key), numbers,
                                       refs, shows * (21 - pos)))
        if shows >= LOW_CTR_SHOWS and pos <= LOW_CTR_POSITION:
            if g["clicks"] is None:
                no_clicks += 1
            elif g["clicks"] / shows < LOW_CTR:
                ctr = g["clicks"] / shows
                low.found.append(_finding("low_ctr", "yandex", "client", "query", query_id(ctx.client_id, key),
                                          dict(numbers, ctr=round(ctr * 100, 2)), refs, shows * (LOW_CTR - ctr)))
    if groups["empty_key"]:
        near.skip("queries", "empty_key", groups["empty_key"])
        low.skip("queries", "empty_key", groups["empty_key"])
    if no_clicks:
        low.skip("queries", "clicks_unknown", no_clicks)


RULE_FUNCTIONS = (rule_yandex_not_in_search, rule_site_problems, rule_source_stale, rule_empty_days, rule_site_drop,
                  rules_window)
RULES_OF_FUNCTION = {
    rule_yandex_not_in_search: ("yandex_not_in_search",), rule_site_problems: ("site_problems",),
    rule_source_stale: ("source_stale",), rule_empty_days: ("empty_days",), rule_site_drop: ("site_drop",),
    rules_window: ("near_top", "low_ctr", "no_impressions"),
}


# ---------- сборка ----------

def _previous(ctx) -> dict | None:
    """Предыдущий отчет проекта с сигналами: какие правила и системы в нем считались и какие находки были. None:
    сигналов в более ранних отчетах нет (первый отчет проекта)."""
    week = ctx.db.scalar(select(func.max(WeeklyReportPart.week_start)).where(
        WeeklyReportPart.client_id == ctx.client_id, WeeklyReportPart.part == "signals",
        WeeklyReportPart.week_start < ctx.week))
    if week is None:
        return None
    counted = {}
    for part in ctx.db.scalars(select(WeeklyReportPart).where(
            WeeklyReportPart.client_id == ctx.client_id, WeeklyReportPart.week_start == week,
            WeeklyReportPart.part.in_(VIEW_PARTS))):
        for rec in (part.body or {}).get("rules", []):
            if rec.get("status") == "counted":
                counted[(rec["rule"], rec["system"])] = set(rec.get("kinds") or [])
    seen = {}
    for row in ctx.db.scalars(select(WeeklySignal).where(WeeklySignal.client_id == ctx.client_id,
                                                         WeeklySignal.week_start == week)):
        seen.setdefault((row.rule, row.system), set()).add((row.subject_kind, row.subject))
    return {"week": week, "counted": counted, "seen": seen}


def _record(rule: str, system: str, res: Result, capped: bool) -> dict:
    return {"rule": rule, "system": system, "status": "counted" if res.counted() else "not_counted",
            "reason": None if res.counted() else (res.why or "no_sources"), "kinds": sorted(res.kinds), "skipped": res.skipped, "capped": capped}


def _part(records: list, ctx) -> dict:
    counted = [r for r in records if r["status"] == "counted"]
    status = "no_data" if not counted else "ok" if len(counted) == len(records) else "partial"
    return {"status": status, "body": {"rules_version": RULES_VERSION,
                                       "window": {"from": (ctx.end - timedelta(days=WINDOW_DAYS - 1)).isoformat(),
                                                  "to": ctx.end.isoformat()},
                                       "rules": records}}


def compute(ctx) -> tuple[dict, list]:
    """Части signals (Яндекс и общие системы) и signals_google, строки weekly_signal. Каждая функция правил под своей
    точкой сохранения: сбой правила дает ему «не считалось: internal» и не отменяет остальные."""
    out = {(rule, system): Result() for rule, systems in SYSTEMS.items() for system in systems}
    failed = []
    for func_ in RULE_FUNCTIONS:
        for scope in ("general", "google"):
            if scope == "google" and not any("google" in SYSTEMS[r] for r in RULES_OF_FUNCTION[func_]):
                continue
            ctx.scope = scope
            savepoint = ctx.db.begin_nested()
            try:
                func_(ctx, out)
                savepoint.commit()
            except Exception as e:  # noqa: BLE001 - одно правило не отменяет остальные; значения в журнал не пишем
                savepoint.rollback()
                if sh.timed_out(e):
                    raise
                log.error("сигналы недели: правило %s, %s (%s)", func_.__name__, scope, type(e).__name__)
                failed.append((func_, scope))
                for rule in RULES_OF_FUNCTION[func_]:
                    for system in SYSTEMS[rule]:
                        if _in_scope(ctx, system):
                            out[(rule, system)] = Result()
                            out[(rule, system)].skip("rule", "internal")
    ctx.scope = "general"
    ctx.signal_failed = failed
    prev = _previous(ctx)
    rows, records = [], {False: [], True: []}
    for (rule, system), res in sorted(out.items(), key=lambda kv: (list(SYSTEMS).index(kv[0][0]), kv[0][1])):
        ordered = sorted(res.found, key=lambda f: (-f["score"], f["subject"]))
        shown = ordered[:MAX_PER_RULE]
        was = None if prev is None else prev["counted"].get((rule, system))  # виды предметов, посчитанные в прошлый раз
        before = prev["seen"].get((rule, system), set()) if prev is not None else set()
        for place, f in enumerate(shown, 1):
            rows.append({"client_id": ctx.client_id, "week_start": ctx.week, "rule": rule, "system": system,
                         "place": place, "google": system == "google", "audience": f["audience"],
                         "subject_kind": f["subject_kind"], "subject": f["subject"], "numbers": f["numbers"],
                         "refs": f["refs"], "score": f["score"],
                         "is_new": was is not None and f["subject_kind"] in was
                                   and (f["subject_kind"], f["subject"]) not in before,
                         "rules_version": RULES_VERSION, "built_at": ctx.built_at})
        records[system == "google"].append(_record(rule, system, res, len(ordered) > MAX_PER_RULE))
    return {"signals": _part(records[False], ctx), "signals_google": _part(records[True], ctx)}, rows


def build(ctx) -> dict:
    """Части сигналов для build_parts; бросает только при тайм-ауте базы (site_health.timed_out). Строки находок остаются в ctx.signal_rows."""
    ctx.signal_rows, ctx.signal_failed = [], []
    savepoint = ctx.db.begin_nested()
    try:
        parts, rows = compute(ctx)
        savepoint.commit()
        ctx.signal_rows = rows
        for _func, scope in ctx.signal_failed:  # часть правил не посчиталась: код К5 шапки 1, как у части отчета
            errors, name = (ctx.g_errors, "signals_google") if scope == "google" else (ctx.errors, "signals")
            if name not in errors:  # сбой данных Google не попадает в общую шапку (решение 110)
                errors.append(name)
        return parts
    except Exception as e:  # noqa: BLE001 - сигналы не должны отменять отчет; значения в журнал не пишем
        savepoint.rollback()
        if sh.timed_out(e):
            raise
        log.error("сигналы недели не собраны (%s)", type(e).__name__)
        ctx.errors.append("signals")
        ctx.g_errors.append("signals_google")
        parts = {}
        for name, google in (("signals", False), ("signals_google", True)):
            records = [{"rule": r, "system": s, "status": "not_counted", "reason": "internal", "skipped": [],
                        "kinds": [], "capped": False} for r, systems in SYSTEMS.items() for s in systems
                       if (s == "google") == google]
            parts[name] = _part(records, ctx)
        return parts


def forget_queries(db: Session, client_id) -> None:
    """Отключение Яндекса стерло находки по запросам: в прежних отчетах правила не должны говорить «считалось, сигналов
    нет». У записей near_top и low_ctr вид «query» убирается из посчитанных и появляется пропуск «queries_erased»;
    правило, посчитанное только по запросам, становится «не считалось». Вызывается из webmaster_queries.erase в
    транзакции стирания."""
    for part in db.scalars(select(WeeklyReportPart).where(WeeklyReportPart.client_id == client_id,
                                                          WeeklyReportPart.part == "signals")):
        body, touched = dict(part.body or {}), False
        rules = []
        for rec in body.get("rules", []):
            if rec.get("rule") in ("near_top", "low_ctr") and rec.get("system") == "yandex" \
                    and "query" in (rec.get("kinds") or []):
                kinds = [k for k in rec["kinds"] if k != "query"]
                rec = dict(rec, kinds=kinds, skipped=list(rec.get("skipped", [])) + [
                    {"subject": "queries", "reason": "queries_erased"}])
                if not kinds:
                    rec.update(status="not_counted", reason="queries_erased")
                touched = True
            rules.append(rec)
        if touched:
            counted = [r for r in rules if r.get("status") == "counted"]
            part.status = "no_data" if not counted else "ok" if len(counted) == len(rules) else "partial"
            part.body = dict(body, rules=rules)


# ---------- чтение для API ----------

def _query_texts(db: Session, client_id, wanted: set) -> dict:
    """Текст запросов по их опознавателям: соединение ключа с нынешним снимком wm_query нынешнего сайта. Нет снимка или
    ключ платформы недоступен: пусто (текст не показывается, находка остается)."""
    if not wanted:
        return {}
    row, _ = wq._current(db, client_id)
    if row is None or row.status != "ok":
        return {}
    best = {}
    try:
        for item in row.rows or []:
            key = st.topic_key(item.get("query") or "")
            if not key:
                continue
            qid = query_id(client_id, key)
            if qid not in wanted:
                continue
            shows = item.get("shows") if isinstance(item.get("shows"), int) else 0
            slot = best.get(qid)
            if slot is None:
                best[qid] = {"text": item["query"], "shows": shows, "queries": 1}
            else:
                slot["queries"] += 1
                if shows > slot["shows"]:
                    slot["text"], slot["shows"] = item["query"], shows
    except crypto.KeyUnavailable:
        return {}
    return {k: {"text": v["text"], "queries": v["queries"]} for k, v in best.items()}


def _labels(db: Session, client_id, ids: set) -> dict:
    if not ids:
        return {}
    rows = db.execute(select(Publication.id, Article.title, Publication.url)
                      .join(Article, Article.id == Publication.article_id)
                      .where(Publication.client_id == client_id, Publication.id.in_(ids))).all()
    return {str(pid): {"title": title, "url": url} for pid, title, url in rows}


def view(db: Session, client_id, week: date, team: bool = False, hide_google: bool = False) -> dict:
    """Сигналы недели для ответа API. team: админка и режим «поддержка» видят и находки team. hide_google: режим
    «поддержка»: находки Google заменены числом по правилу (решение 110). Отчета с сигналами нет: not_available."""
    parts = {r.part: r for r in db.scalars(select(WeeklyReportPart).where(
        WeeklyReportPart.client_id == client_id, WeeklyReportPart.week_start == week,
        WeeklyReportPart.part.in_(VIEW_PARTS)))}
    if "signals" not in parts:
        return {"status": "not_available", "reason": "signals_not_built_yet", "items": [], "rules": [],
                "google_counts": []}
    visible = [p for name, p in parts.items() if not (p.google and hide_google)]
    statuses = {p.status for p in visible}
    status = "ok" if statuses == {"ok"} else "no_data" if statuses == {"no_data"} else "partial"
    rows = db.scalars(select(WeeklySignal).where(WeeklySignal.client_id == client_id, WeeklySignal.week_start == week)
                      .order_by(WeeklySignal.rule, WeeklySignal.system, WeeklySignal.place)).all()
    # правило, у которого все находки для команды: клиенту нельзя отдать его как «считалось, наблюдений нет»
    for_client = {(r.rule, r.system) for r in rows if r.audience == "client"}
    for_team = {(r.rule, r.system) for r in rows if r.audience == "team"} - for_client
    rules = []
    for p in visible:
        for rec in (p.body or {}).get("rules", []):
            if rec["rule"] in TEAM_ONLY_RULES and not team:
                continue
            if not team and (rec["rule"], rec["system"]) in for_team:
                rec = dict(rec, reason="team_review")
            rules.append(dict(rec, reason_text=reason_text(rec.get("reason")),
                              skipped=[dict(s, text=reason_text(s["reason"])) for s in rec.get("skipped", [])]))
    items, hidden = [], Counter()
    for r in rows:
        if r.google and hide_google:
            hidden[r.rule] += 1
            continue
        if r.audience == "team" and not team:
            continue
        items.append({"rule": r.rule, "system": r.system, "audience": r.audience, "place": r.place,
                      "subject_kind": r.subject_kind, "subject": r.subject, "numbers": r.numbers, "refs": r.refs,
                      "score": r.score, "is_new": r.is_new})
    texts = _query_texts(db, client_id, {i["subject"] for i in items if i["subject_kind"] == "query"})
    labels = _labels(db, client_id, {i["subject"] for i in items if i["subject_kind"] == "article"})
    for item in items:
        if item["subject_kind"] == "query":
            item["query"] = texts.get(item["subject"]) or {"text": None, "reason": "not_in_snapshot"}
        elif item["subject_kind"] == "article":
            item["label"] = labels.get(item["subject"])
    first = parts["signals"]
    return {"status": status, "rules_version": first.rules_version, "window": (first.body or {}).get("window"),
            "rules": rules, "items": items,
            "google_counts": [{"rule": r, "count": n} for r, n in sorted(hidden.items())] if hide_google else []}


def new_counts(db: Session, client_id, weeks: list, hide_google: bool = False) -> dict:
    """{понедельник: число новых находок для клиента} у недель, где сигналы считались; у остальных None. Числа находок
    Google в счет не входят при hide_google (поддержка) и для Telegram (до решения владельца по Google)."""
    if not weeks:
        return {}
    have = set(db.scalars(select(WeeklyReportPart.week_start).where(
        WeeklyReportPart.client_id == client_id, WeeklyReportPart.part == "signals",
        WeeklyReportPart.week_start.in_(weeks))))
    query = select(WeeklySignal.week_start, func.count()).where(
        WeeklySignal.client_id == client_id, WeeklySignal.week_start.in_(weeks), WeeklySignal.is_new,
        WeeklySignal.audience == "client")
    if hide_google:
        query = query.where(WeeklySignal.google.is_(False))
    counts = dict(db.execute(query.group_by(WeeklySignal.week_start)).all())
    return {w: (counts.get(w, 0) if w in have else None) for w in weeks}

