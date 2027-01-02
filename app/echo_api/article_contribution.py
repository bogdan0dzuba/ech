"""Вклад статей: вариант «Статьи Echo AI» блока результатов (Issue #604, B14.8, решение 864).

Что считается нашим (решение 134, AGENTS.md «Отчеты клиентам»): только то, что пришло через адреса наших вышедших
статей (article_results.site_pages: опубликованы на сайте клиента, не сняты, не больше MAX_PAGES):
- google_search: показы и клики Google по страницам статей (Search Console, разрез по странице, без поисковых фраз);
- metrika: визиты людей из поиска (последний переход organic, без роботов), вошедших на сайт через страницу статьи
  (страница входа: имя сайта и путь, полный адрес только при адресах с параметром), и заявки в этих визитах
  (достижения целей-заявок, lead_goals.chosen).
Те же адреса в ответах ИИ Google (google_genai, scope=generativeAi, Issue #2036) снимаются тем же сбором, только за 28
дней и без итога сайта; отдает их echo_api.article_ai, в числа этого блока они не входят.
Визиты на другие страницы, реклама, прямые заходы и ссылки нашими не считаются. Показов и кликов Яндекса по адресу
статьи здесь нет: их дает #608 (мониторинг запросов Вебмастера, флаг выключен), до него «нет данных».

Доля от сайта считается на одной основе с числами статей: у Google итог сайта по страницам (aggregationType byPage),
у Метрики итог того же отчета (все визиты из поиска без роботов). Числа статей входят в числа сайта, а не добавляются.

Периоды: 28 и 90 дней, заканчивающиеся днем «сегодня минус LAG_DAYS» (как числа одного дня, решение 148), и «с
начала работы» с даты начала (metric_days.start_date, пакет услуги #601) по тот же день. Каждый период это снимок:
сборщик раз в сутки (token_health, после чисел одного дня) читает период целиком и заменяет прежний снимок; при сбое
прежний снимок остается со своими датами. Отчет Метрики принимается только без выборки и не длиннее MAX_REPORT_PAGES
страниц. Адреса страниц, куда вошло мало людей, Метрика не называет, а в итоге эти визиты есть (Issue #1926). Разность
итога и строк с адресом хранится отдельно (site_visits_rest, site_leads_rest) и отдается полем unnamed: при ней числа
статей это «не меньше», а статья без строки это «нет данных», а не ноль (known). Изменение к нулевой
точке до начала работы (весь сайт, без контрольного сравнения) дает metric_days.periods (решение 148), здесь его нет: у
статей до начала работы чисел быть не может.

Правила: нет данных = «нет данных», не ноль; у каждого числа источник, период и дата получения; клиенты изолированы
по client_id; числа Google пишутся под блокировкой подключения (google_metrics.guard) и стираются при отключении
Google; в режиме «поддержка» числа Google скрыты (решение 110); значения в журнал не пишутся, только коды и счетчики.
Запуск: из token_health и отдельно `python -m echo_api.article_contribution`."""
import hashlib
import logging
import sys
import time
from collections import Counter
from datetime import date, datetime, timedelta
from functools import partial
from types import SimpleNamespace

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from echo_api import article_results, counter_goals, crypto, lead_goals, metric_days, service_hold
from echo_api import connections as conns
from echo_api import google_api as ga
from echo_api import google_metrics as gm
from echo_api import google_oauth as go
from echo_api import site_health as sh
from echo_api import yandex_api as ya
from echo_api import yandex_oauth as y
from echo_api.collect_budget import CLIENT_LIMIT, Budget, ClientTimeout
from echo_api.collect_run import client_token, day_turn, each_client
from echo_api.models import Article, ArticleWindow, ArticleWindowPage, Publication, Site, now
from echo_api.page_address import google_regex, in_section, url_key

log = logging.getLogger("echo_api.article_contribution")

SOURCES = ("google_search", "metrika")
GENAI = "google_genai"  # статьи в ответах ИИ Google: отдельный снимок, с источниками вклада не складывается
GOOGLE_SOURCES = ("google_search", GENAI)
COUNTED = {"google_search": "google_", GENAI: "genai_", "metrika": "metrika_"}  # начало имени счетчика в итоге
PERIODS = ("28", "90", "start")
LAG_DAYS = 3  # последний день периода: как у чисел одного дня (metric_days.DAY_SOURCES)
GSC_MAX_DAYS = 16 * 30  # Search Console хранит около 16 месяцев: «с начала» длиннее не читается
FRESH_DAYS = 3  # снимок старше этого показывается с пометкой «устарело»
MIN_GAP = timedelta(hours=6)  # после сбоя период не перечитывается раньше
MAX_REPORT_PAGES = 5  # страниц отчета Метрики по 10 тысяч строк; больше: отчет неполный, сбор пишется сбоем
TOP = 10  # лучших статей в ответе
RUN_DEADLINE = 10 * 60
ORIGIN = {"google_search": "Google Search Console", "metrika": "Яндекс Метрика"}
CODES = frozenset({"rate_limited", "quota_exceeded", "forbidden", "scope_missing", "app_unavailable", "unavailable",
                   "token_rejected", "not_found", "bad_response", "too_many_rows", "sampled", "timeout", "error"})
OUR_ERRORS = frozenset({"bad_id", "bad_counter", "bad_metric", "bad_period", "bad_filter", "bad_page"})
# причина отказа отчета для строки итога (Issue #875): «bad_response» один на отказ запроса и на расхождение чисел.
# Только эти коды и без значений; в базу и на экран идет по-прежнему основной код
WHY = frozenset({"http_bad_request", "http_other", "shape", "no_totals", "totals_more", "rows_short", "fraction",
                 "negative", "above_site", "goals"})  # goals: непонятен ответ о целях, до отчета


class ReportError(RuntimeError):
    """Отчет нельзя принять целиком (выборка, слишком много строк, строк больше итога)."""

    def __init__(self, code: str, detail: str | None = None):
        super().__init__(code)
        self.code = code
        self.detail = detail


class PeriodError(ValueError):
    """Неверный период в запросе: маршрут отвечает 422."""


# ---------- адреса и периоды ----------

def pages_in(pages: list, last: date) -> list:
    """Статьи, вышедшие не позже последнего дня периода: [(публикация, адрес, день выхода)]."""
    return [p for p in pages if p[2] <= last]


# версия сопоставления строк Google со статьей: снимки прежней версии перечитываются (до Issue #875 строки с www и
# метками терялись, и в снимке стоял ноль)
GOOGLE_MATCH = "url_key"


def fingerprint(pages: list, source: str = "metrika") -> str:
    """Отпечаток набора статей снимка: другой набор (у Google и другое правило сопоставления) значит «перечитать»."""
    raw = "\n".join(sorted("%s %s" % (pid, url) for pid, url, _ in pages))
    if source in GOOGLE_SOURCES:
        raw = GOOGLE_MATCH + "\n" + raw
    return hashlib.sha256(raw.encode()).hexdigest()


def by_key(pages: list) -> dict:
    """{url_key: публикация}: строка отчета по адресу относится к одной статье. Адрес у двух публикаций один и тот же:
    числа у первой в списке (новой), у второй это «адрес общий» (shares_address), а не ноль."""
    keys: dict = {}
    for pid, url, _ in pages:
        key = url_key(url)
        if key is not None:
            keys.setdefault(key, pid)
    return keys


def shared_addresses(pages: list, last: date | None) -> set:
    """Публикации, числа по адресу которых за дни по last отнесены к другой публикации клиента (by_key)."""
    win = pages_in(pages, last) if last is not None else []
    keys = by_key(win)
    return {pid for pid, url, _ in win if url_key(url) in keys and keys[url_key(url)] != pid}


def shares_address(pages: list, pid, last: date | None) -> bool:
    return pid in shared_addresses(pages, last)


def in_property(subject: str | None, url: str | None) -> bool:
    """Можно ли спросить Search Console об этой статье: адрес входит в выбранный сайт и годится для фильтра."""
    pattern = google_regex(url, exact=False) if url else None
    if pattern is None or len(pattern) >= ga.PAGES_REGEX_MAX or not ga.gsc_matches(subject, url):
        return False
    return in_section(subject, url)


def google_closed(site: Site | None, conn, pages: list) -> str | None:
    """Почему чисел Google по статьям нет: доступ закрыт или ни одна статья не входит в выбранный сайт Search Console
    (блог на другом имени): об их показах Google здесь не скажет, это не ноль."""
    reason = sh.gsc_closed(site, conn)
    if reason is None and site is not None and pages and not any(in_property(site.gsc_site_url, p[1]) for p in pages):
        return "other_site"
    return reason


def bounds(period: str, today: date, start: date | None) -> tuple[date, date] | str:
    """(первый, последний день) периода или причина, почему периода нет: start_unknown (нет даты начала работы) или
    too_early (с начала работы еще нет ни одного дня с окончательными данными)."""
    last = today - timedelta(days=LAG_DAYS)
    if period == "start":
        if start is None:
            return "start_unknown"
        if start > last:
            return "too_early"
        return start, last
    return last - timedelta(days=int(period) - 1), last


# ---------- чтение сервисов ----------

def fetch_google(api, token: str, subject: str, pages: list, first: date, last: date, budget: Budget,
                 generative: bool = False) -> dict:
    """Итог сайта по страницам и числа статей за first..last. {"site": {...} или None, "pages": {публикация:
    (показы, клики)}}. generative: числа из ответов ИИ, итог сайта для них не читается (None). Строка Google
    относится к статье по тому же ключу url_key, что у Метрики. Адрес, который не сводится к шаблону страницы,
    пропускается (нет данных по нему)."""
    a, b = first.isoformat(), last.isoformat()
    budget.check()
    site = None if generative else api.gsc_site_by_page(token, subject, a, b)
    keys, patterns = by_key(pages), []
    for pid, url, _ in pages:
        if in_property(subject, url):
            patterns.append((pid, google_regex(url, exact=False)))
    asked, out, seen = {pid for pid, _ in patterns}, {}, set()
    for chunk in ga.page_chunks(patterns):
        budget.check()
        for page, shows, clicks in api.gsc_pages(token, subject, [p for _, p in chunk], a, b, generative=generative):
            pid = keys.get(url_key(page))
            if pid not in asked or page in seen:
                continue  # адрес не наш (фильтр шире ключа) или уже пришел в другой части списка
            seen.add(page)
            got = out.get(pid, (0, 0))
            out[pid] = (got[0] + shows, got[1] + clicks)  # www, метки, косая черта на конце: одна статья
    if site is not None and any(c > site["clicks"] for _, c in out.values()):
        raise ReportError("bad_response", "above_site")  # статья не может дать кликов больше всего сайта
    return {"site": site, "pages": out}


def _int(value) -> int:
    if value is None:
        return 0
    if isinstance(value, float):
        if value != int(value):
            raise ReportError("bad_response", "fraction")
        value = int(value)
    if value < 0:
        raise ReportError("bad_response", "negative")
    return value


def known(value, unnamed):
    """Число статьи или суммы статей при unnamed визитах (заявках) без названной страницы: ноль тогда неизвестен."""
    return None if unnamed and not value else value


def fetch_metrika(api, token: str, counter: int, pages: list, first: date, last: date, lead_ids,
                  budget: Budget) -> dict:
    """Визиты людей из поиска по странице входа за first..last и заявки в них. {"site": {"visits", "leads"},
    "rest": то же без названной страницы, "pages": {публикация: (визиты, заявки или None)}, "leads": считались ли
    заявки, "notes": коды для строки итога, почему есть остаток}. Заявки считаются, только если все
    отмеченные цели есть в счетчике (как metric_days)."""
    ids = lead_goals.normalize(list(lead_ids)) or []
    count_goals = False
    if ids:
        budget.check()
        try:
            present = {g["id"] for g in api.metrika_goals(token, counter)}
        except ya.ApiError as e:
            if e.code != "bad_response":
                raise
            raise ya.ApiError("bad_response", detail="goals") from None
        count_goals = all(i in present for i in ids)
    metrics = ["ym:s:visits"] + (["ym:s:goal%dreaches" % i for i in ids] if count_goals else [])
    keys = by_key(pages)
    # адрес статьи отличается только параметром (?p=123 у WordPress без ЧПУ): без параметров ее страницу не узнать
    full_url = any("?" in key for key in keys)
    out, totals, seen, offset, page = {}, None, [0] * len(metrics), 1, 0
    rows_seen, blank, withheld = 0, False, False
    while True:
        page += 1
        if page > MAX_REPORT_PAGES:
            raise ReportError("too_many_rows")
        budget.check()
        got = api.metrika_landing(token, counter, metrics, first, last, offset=offset, full_url=full_url)
        if got["sampled"]:
            raise ReportError("sampled")  # выборку за точные числа не выдаем
        if totals is None:
            totals = got["totals"]
        withheld = withheld or got["withheld"]
        for url, raw in got["rows"]:
            values = [_int(v) for v in raw]
            rows_seen += 1
            key = url_key(url)
            if key is None:
                blank = True  # визиты без адреса: могли быть и на статье, остаются в остатке
                continue
            seen = [a + b for a, b in zip(seen, values, strict=True)]
            pid = keys.get(key)
            if pid is None:
                continue
            v, leads = out.get(pid, (0, 0))
            out[pid] = (v + values[0], leads + sum(values[1:]))
        offset += len(got["rows"])
        if not got["rows"] or offset > got["total_rows"]:
            break
    if totals is None or (totals[0] is None and (rows_seen or withheld)):
        raise ReportError("bad_response", "no_totals")
    if rows_seen < got["total_rows"] and not withheld:
        raise ReportError("bad_response", "rows_short")  # отчет оборван, а не скрыт: прежний снимок не заменяем
    site_visits = _int(totals[0])
    site_leads = sum(_int(v) for v in totals[1:]) if count_goals else None
    rest = [_int(t) - s for t, s in zip(totals, seen, strict=True)]
    if any(r < 0 for r in rest):
        raise ReportError("bad_response", "totals_more")  # строк больше итога: отчет себе противоречит
    notes = []
    if rest[0]:  # почему остаток: только признаки, без чисел (Issue #1926)
        notes = ["unnamed"] + [n for n, on in (("unnamed_withheld", withheld), ("unnamed_blank_row", blank),
                                               ("unnamed_no_rows", not rows_seen)) if on]
    pages_out = {pid: (v, leads if count_goals else None) for pid, (v, leads) in out.items()}
    return {"site": {"visits": site_visits, "leads": site_leads},
            "rest": {"visits": rest[0], "leads": sum(rest[1:]) if count_goals else None}, "notes": notes,
            "pages": pages_out, "leads": count_goals,
            "leads_set": lead_goals.fingerprint(ids) if count_goals else None}


def without_leads(got: dict) -> dict:
    """Снимок без заявок: цели создали уже внутри периода, и ноль по ним не измерен (counter_goals)."""
    return {**got, "leads": False, "leads_set": None, "site": {**got["site"], "leads": None},
            "rest": {**got["rest"], "leads": None}, "pages": {k: (v, None) for k, (v, _) in got["pages"].items()}}


# ---------- запись ----------

def _row(db: Session, client_id, source: str, period: str) -> ArticleWindow | None:
    return db.get(ArticleWindow, (client_id, source, period), populate_existing=True)


def _still_same(db: Session, client_id, source: str, subject: str) -> bool:
    """Перед записью: подключение не отозвано и объект тот же (строка подключения блокируется до конца транзакции)."""
    if source in GOOGLE_SOURCES:
        return gm.guard(db, client_id, source, subject)
    conn = conns.get(db, client_id, lock=True)
    if conn is None or conn.status != "active":
        db.rollback()
        return False
    site = db.scalar(select(Site).where(Site.client_id == client_id).execution_options(populate_existing=True))
    if site is None or str(site.metrika_counter_id or "") != subject:
        db.rollback()
        return False
    return True


def save(db: Session, client_id, source: str, period: str, subject: str, pages: list, first: date, last: date,
         got: dict, started: datetime) -> None:
    """Заменить снимок периода целиком. Транзакцию не фиксирует."""
    row = _row(db, client_id, source, period)
    if row is None:
        row = ArticleWindow(client_id=client_id, source=source, period=period)
        db.add(row)
    site = got["site"] or {}
    row.subject, row.status, row.error, row.attempted_at, row.fetched_at = subject[:300], "ok", None, started, now()
    row.day_from, row.day_to, row.pages_fp, row.articles = first, last, fingerprint(pages, source), len(pages)
    row.site_impressions, row.site_clicks = site.get("impressions"), site.get("clicks")
    row.site_visits, row.site_leads = site.get("visits"), site.get("leads")
    rest = got.get("rest") or {}
    row.site_visits_rest, row.site_leads_rest = rest.get("visits"), rest.get("leads")
    row.leads_set = got.get("leads_set") if row.site_leads is not None else None
    db.flush()
    db.execute(delete(ArticleWindowPage).where(ArticleWindowPage.client_id == client_id,
                                               ArticleWindowPage.source == source,
                                               ArticleWindowPage.period == period))
    for pid, values in got["pages"].items():
        if source in GOOGLE_SOURCES:
            item = {"impressions": values[0], "clicks": values[1]}
        else:
            item = {"visits": values[0], "leads": values[1]}
        if not any(item.values()):
            continue  # нулевая строка не нужна: статья снимка без строки это ноль, при остатке нет данных (known)
        db.add(ArticleWindowPage(client_id=client_id, source=source, period=period, publication_id=pid, **item))


def record_failure(db: Session, client_id, source: str, period: str, subject: str, code: str,
                   started: datetime) -> None:
    """Последняя попытка не удалась: код в строку, прежний снимок остается. Транзакцию не фиксирует. Сбой нового
    объекта (другой счетчик или сайт) стирает снимок прежнего: его числа к новому объекту не относятся."""
    row = _row(db, client_id, source, period)
    if row is None:
        row = ArticleWindow(client_id=client_id, source=source, period=period)
        db.add(row)
    elif row.subject != subject[:300]:
        db.execute(delete(ArticleWindowPage).where(ArticleWindowPage.client_id == client_id,
                                                   ArticleWindowPage.source == source,
                                                   ArticleWindowPage.period == period))
        for col in ("fetched_at", "day_from", "day_to", "pages_fp", "articles", "site_impressions", "site_clicks",
                    "site_visits", "site_leads", "site_visits_rest", "site_leads_rest", "leads_set"):
            setattr(row, col, None)
    row.subject, row.status, row.error, row.attempted_at = subject[:300], "error", code, started


# ---------- сбор ----------

def _plan(db: Session, client_id) -> dict:
    """{источник: объект} того, что можно читать: то же правило, что у сборщиков чисел сайта."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    if site is None:
        return {}
    todo = {}
    yconn = conns.get(db, client_id)
    if yconn is not None and yconn.status == "active" and site.metrika_counter_id:
        todo["metrika"] = str(site.metrika_counter_id)
    gconn = conns.get(db, client_id, provider=conns.GOOGLE)
    if (gconn is not None and gconn.status == "active" and site.gsc_site_url
            and go.GSC_SCOPE in go.granted_set(gconn.scopes)):
        todo["google_search"] = site.gsc_site_url
    return todo


_DUE_FIELDS = ("status", "error", "subject", "attempted_at", "fetched_at", "day_from", "day_to", "pages_fp",
               "leads_set")


def cooling(row, subject: str, at: datetime, source: str) -> bool:
    """Недавний сбой того же объекта (MIN_GAP): не перечитываем. Не в счет наша ошибка (база перезапускалась: сервис ни
    при чем) и отказ Метрики по пределу: его паузу ведет очередь сборщика (account_limit)."""
    return (row is not None and row.status == "error" and row.subject == subject[:300]
            and at - row.attempted_at < MIN_GAP and row.error != "error"
            and not (source == "metrika" and row.error == "rate_limited"))


def due(row, subject: str, pages: list, first: date, last: date, leads_set, at: datetime,
        source: str) -> bool:
    """Пора ли перечитать период: снимка нет, сменились объект, даты, набор статей или набор целей-заявок. После
    недавнего сбоя (cooling) не перечитываем."""
    if cooling(row, subject, at, source):
        return False
    if row is None or row.fetched_at is None or row.subject != subject[:300]:
        return True
    if (row.day_from, row.day_to) != (first, last) or row.pages_fp != fingerprint(pages, source):
        return True
    return source == "metrika" and row.leads_set != leads_set


def _code(e: Exception) -> str:
    code = getattr(e, "code", None)
    if code in OUR_ERRORS:
        return "error"
    return code if code in CODES else "error"


def collect_client(factory, client_id, yandex, google, budget: Budget, today: date | None = None) -> Counter:
    """Один клиент: каждый источник и период своим try. Счетчики исходов без данных клиента."""
    counts = Counter()
    today = today or now().date()
    if service_hold.held_in(factory, client_id, service_hold.FULL):  # полная остановка (#627): как у сборщиков
        counts["service_hold"] += 1
        return counts
    with factory() as db:
        todo = _plan(db, client_id)
        pages = article_results.site_pages(db, client_id)
        start = metric_days.start_date(db, client_id)
        site = db.scalar(select(Site).where(Site.client_id == client_id))
        lead_ids = lead_goals.chosen(site) if site is not None else []
        current_set = lead_goals.fingerprint(lead_ids) if lead_ids else None
        zeros_from = counter_goals.counts_from(db, client_id, str(todo.get("metrika", "")), lead_ids)
        rows = {(r.source, r.period): SimpleNamespace(**{k: getattr(r, k) for k in _DUE_FIELDS})
                for r in db.scalars(select(ArticleWindow).where(ArticleWindow.client_id == client_id))}
        db.rollback()
    if not todo or not pages:
        counts["nothing_to_do"] += 1
        return counts
    if "google_search" in todo:
        todo[GENAI] = todo["google_search"]
    tokens: dict = {}
    refused = None  # общий отказ Google (код) в числах поиска: об ответах ИИ не спрашиваем, отказ записываем и там
    for source, subject in todo.items():
        service = google if source in GOOGLE_SOURCES else yandex
        # исходы еще и по источникам: в общем «ok» не видно, читался ли Google (Issue #875). «ok» значит «запрос прошел
        # и снимок записан», а не «у статей есть числа»: значения Google в журнал не идут (решение 110). Строку итога
        # печатает echo-ctl token-health-run, ее белый список пропускает строчные латинские буквы и подчеркивания
        mine = COUNTED[source]
        if service is None:
            counts["skipped"] += 1
            continue
        for period in ("28",) if source == GENAI else PERIODS:
            span = bounds(period, today, start)
            if isinstance(span, str):
                counts["period_" + span] += 1
                continue
            first, last = span
            if source == "google_search" and (last - first).days + 1 > GSC_MAX_DAYS:
                counts["period_too_long"] += 1
                continue
            win = pages_in(pages, last)
            if not win:
                counts["no_articles"] += 1
                continue
            if not due(rows.get((source, period)), subject, win, first, last, current_set, now(), source):
                counts["fresh"] += 1
                row = rows[(source, period)]  # перечитывать не пора: снимок на месте или недавний сбой
                counts[mine + ("last_failed" if row.status == "error" else "fresh")] += 1
                continue
            if budget.expired():
                counts["client_timeout"] += 1
                return counts
            started = now()
            if source == GENAI and refused:
                counts[mine + "refused"] += 1
                if refused in CODES:
                    _failure(factory, client_id, source, period, subject, refused, started)
                continue
            try:
                got = _fetch(factory, client_id, source, subject, win, first, last, service, tokens, lead_ids,
                             budget)
                if source == "metrika" and first < zeros_from and not got["site"]["leads"]:
                    got = without_leads(got)
            except ClientTimeout:
                counts["client_timeout"] += 1
                return counts
            except (ga.ApiError, ya.ApiError, ReportError) as e:
                code = _code(e)
                counts["error" if code == "error" else "failed_" + code] += 1
                counts[mine + "failed_" + code] += 1
                if (why := getattr(e, "detail", None)) in WHY:
                    counts[mine + "why_" + why] += 1
                _failure(factory, client_id, source, period, subject, code, started)
                if code in ("rate_limited", "quota_exceeded", "token_rejected", "forbidden", "scope_missing"):
                    refused = code if source == "google_search" else refused
                    break  # общий для клиента отказ: остальные периоды этого источника не читаем
                continue
            except crypto.KeyUnavailable:
                raise
            except (y.OAuthError, conns.TemporaryError, crypto.CryptoError) as e:
                counts["skipped_" + type(e).__name__.lower()] += 1
                counts[mine + "skipped_" + type(e).__name__.lower()] += 1
                refused = "skipped" if source == "google_search" else refused  # доступа нет: и другим отметки нет
                break
            except Exception as e:  # noqa: BLE001 - один период не отменяет остальные; значения не пишем
                log.error("вклад статей: %s/%s упал (%s)", source, period, type(e).__name__)
                counts["error"] += 1
                counts[mine + "failed_error"] += 1
                _failure(factory, client_id, source, period, subject, "error", started)
                continue
            with factory() as db:
                if not _still_same(db, client_id, source, subject):
                    counts["skipped"] += 1
                    break
                save(db, client_id, source, period, subject, win, first, last, got, started)
                db.commit()
                counts["ok"] += 1
                counts[mine + "ok"] += 1
                counts.update(mine + note for note in got.get("notes") or [])
    return counts


def _failure(factory, client_id, source, period, subject, code, started) -> None:
    try:
        with factory() as db:
            if not _still_same(db, client_id, source, subject):
                return
            record_failure(db, client_id, source, period, subject, code, started)
            db.commit()
    except Exception as e:  # noqa: BLE001 - отметка сбоя не записалась: завтра попытка снова
        log.warning("вклад статей: отметка сбоя не записана (%s)", type(e).__name__)


def _fetch(factory, client_id, source, subject, pages, first, last, service, tokens, lead_ids, budget) -> dict:
    provider = conns.GOOGLE if source in GOOGLE_SOURCES else conns.PROVIDER
    gateway, api = service
    token = partial(client_token, factory, client_id, provider, gateway, tokens, budget)

    if source in GOOGLE_SOURCES:
        ai = source == GENAI
        try:
            return fetch_google(api, token(), subject, pages, first, last, budget, ai)
        except ga.ApiError as e:
            if e.code != "token_rejected":
                raise
            return fetch_google(api, token(fresh=True), subject, pages, first, last, budget, ai)
    return fetch_metrika(api, token(), int(subject), pages, first, last, lead_ids, budget)


def due_clients(factory) -> list:
    """Клиенты с вышедшими на сайт статьями (остальным считать нечего), очередь дня (collect_run.day_turn)."""
    with factory() as db:
        ids = list(dict.fromkeys(db.scalars(
            select(Publication.client_id).where(Publication.channel == "site", Publication.status == "published")
            .order_by(Publication.client_id))))
    return day_turn(ids, now().date().toordinal())


def run(factory, yandex=None, google=None, deadline: float | None = None, hard_stop: float | None = None) -> Counter:
    """Один прогон по клиентам. yandex, google: пары (gateway, api) или None (сервис не настроен)."""
    counts = Counter()
    if google is not None and not go.configured():
        google = None
        counts["google_not_configured"] = 1
    ids = due_clients(factory)
    stop_at = deadline if deadline is not None else time.monotonic() + RUN_DEADLINE

    def collect(client_id) -> None:
        budget = Budget(CLIENT_LIMIT, hard_stop)
        counts.update(collect_client(factory, client_id, yandex, google, budget))
        # те же числа по дням для своих дат (article_days): после снимков периода, тем же пределом времени
        from echo_api import article_days
        counts.update(article_days.collect_client(factory, client_id, yandex, google, budget))

    each_client(ids, stop_at, counts, collect, log, "вклад статей: клиент упал (%(error)s)",
                "ключ шифрования токенов недоступен: вклад статей не читался", yandex, factory=factory)
    return counts


def failed(counts: Counter) -> bool:
    """Сбой, о котором нужно знать: ключ шифрования или наша ошибка. Отказ сервиса и лимит повторятся завтра сами."""
    return bool(counts["key_unavailable"] or counts["client_failed"] or counts["error"])


# ---------- ответ кабинета ----------

def _share(part, whole):
    if part is None or not whole or part > whole:
        return None
    return round(part * 100 / whole, 1)


def _metrika_gate(site: Site | None, conn, stored: bool = False) -> str | None:
    """Почему чисел Метрики нет (код) или None. stored: истекший вход уже собранные числа не закрывает."""
    closed = sh.gate("goals", site, conn)
    if closed is not None:
        return closed.get("reason") or closed["status"]
    if conn.status != "active" and not stored:
        return "action_required"
    return None


def unnamed(rest: dict, site: dict) -> dict:
    """{"visits", "leads"}: сколько из итога сайта Метрика посчитала, не назвав страницу. Ноль: числа статей точные."""
    return {k: (rest[k] or 0) if site[k] is not None else 0 for k in ("visits", "leads")}


def _block(source: str, row: ArticleWindow | None, subject: str | None, reason: str | None, pages: list, today: date,
           page_rows: list, leads_set) -> dict:
    keys = ("impressions", "clicks") if source == "google_search" else ("visits", "leads")
    body = {"source": ORIGIN[source], "status": "no_data", "reason": reason, "from": None, "to": None,
            "fetched_at": None, "stale": None, "articles": None, "values": {k: None for k in keys},
            "site": {k: None for k in keys}, "share": {k: None for k in keys}, "last_error": None}
    if reason is not None:
        return body
    if row is None or row.subject != (subject or "")[:300]:
        body["reason"] = "not_collected_yet"
        return body
    if row.status == "error":
        body["last_error"] = row.error
    if row.fetched_at is None:
        body.update(status="error" if row.status == "error" else "no_data",
                    reason="error" if row.status == "error" else "not_collected_yet")
        return body
    site = {"impressions": row.site_impressions, "clicks": row.site_clicks} if source == "google_search" else \
        {"visits": row.site_visits, "leads": row.site_leads}
    values = {k: 0 for k in keys}
    for p in page_rows:
        for k in keys:
            v = getattr(p, k)
            values[k] = None if v is None or values[k] is None else values[k] + v
    if source == "google_search" and site["impressions"] is None:
        values = {k: None for k in keys}  # у сайта за период нет строк Google: нет данных, а не ноль
    if source == "metrika":
        if site["leads"] is None or row.leads_set != leads_set:
            site["leads"] = values["leads"] = None
            body["leads_reason"] = "not_chosen" if leads_set is None else "no_data"
        hidden = unnamed({"visits": row.site_visits_rest, "leads": row.site_leads_rest}, site)
        values = {k: known(values[k], hidden[k]) for k in keys}
        body["unnamed"] = hidden  # type: ignore[assignment]
    body.update(status="ok", reason=None, **{"from": row.day_from.isoformat(), "to": row.day_to.isoformat()},
                fetched_at=row.fetched_at.isoformat(), articles=row.articles, values=values, site=site,
                share={k: _share(values[k], site[k]) for k in keys},
                stale=(today - row.fetched_at.date()).days > FRESH_DAYS or row.pages_fp != fingerprint(pages, source))
    return body


def hidden_google() -> dict:
    """Ответ поддержки не зависит от наличия и состояния данных Google (решение 110)."""
    empty = {"impressions": None, "clicks": None}
    return {"source": ORIGIN["google_search"], "status": "no_data", "reason": "support_hidden",
            "from": None, "to": None, "fetched_at": None, "stale": None, "articles": None,
            "values": dict(empty), "site": dict(empty), "share": dict(empty), "last_error": None}


def view(db: Session, client_id, period: str, hide_google: bool = False, today: date | None = None) -> dict:
    """Ответ GET /api/site/articles-contribution: вариант «Статьи Echo AI» за период. Только чтение.
    hide_google: режим «поддержка», числа Google админу не показываются (решение 110)."""
    if period not in PERIODS:
        raise PeriodError("bad_period")
    today = today or now().date()
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    pages = article_results.site_pages(db, client_id)
    start = metric_days.start_date(db, client_id) if period == "start" else None
    body = {"period": period, "status": "no_data", "reason": None, "google_search": None, "metrika": None,
            "top": []}
    span = bounds(period, today, start)
    if isinstance(span, str):
        body["reason"] = span
        return body
    win = pages_in(pages, span[1])
    if not win:
        body["reason"] = "no_articles"
        return body
    rows = {r.source: r for r in db.scalars(select(ArticleWindow).where(ArticleWindow.client_id == client_id,
                                                                         ArticleWindow.period == period))}
    page_rows = list(db.scalars(select(ArticleWindowPage).where(ArticleWindowPage.client_id == client_id,
                                                                ArticleWindowPage.period == period)))
    lead_ids = lead_goals.chosen(site) if site is not None else []
    leads_set = lead_goals.fingerprint(lead_ids) if lead_ids else None
    yconn = conns.get(db, client_id)
    g_rows = [] if hide_google else [p for p in page_rows if p.source == "google_search"]
    m_rows = [p for p in page_rows if p.source == "metrika"]
    if hide_google:
        google = hidden_google()
    else:
        gconn = conns.get(db, client_id, provider=conns.GOOGLE)
        g_reason = google_closed(site, gconn, win)
        if g_reason is None and (span[1] - span[0]).days + 1 > GSC_MAX_DAYS:
            g_reason = "start_before_history"
        google = _block("google_search", rows.get("google_search"), site.gsc_site_url if site else None, g_reason, win,
                        today, g_rows, None)
    metrika = _block("metrika", rows.get("metrika"), str(site.metrika_counter_id or "") if site else None,
                     _metrika_gate(site, yconn), win, today, m_rows, leads_set)
    body.update(google_search=google, metrika=metrika)
    body["top"] = _top(db, client_id, win, g_rows if google["status"] == "ok" else [],
                       m_rows if metrika["status"] == "ok" else [], metrika.get("leads_reason") is None,
                       site.gsc_site_url if site else None, span[1], metrika.get("unnamed"))
    if google["status"] == "ok" or metrika["status"] == "ok":
        body["status"] = "ok"
    else:
        body["reason"] = "not_collected_yet"
    return body


def _top(db: Session, client_id, pages: list, g_rows: list, m_rows: list, leads_ok: bool, subject: str | None,
         last: date, rest: dict | None = None) -> list:
    """Самые результативные статьи периода: заявки, затем визиты, затем клики. Только статьи с данными. rest: визиты и
    заявки без названной страницы (unnamed), при них ноль статьи неизвестен (known). Чисел, которых у
    статьи быть не может, нет, а не ноль: Google у статьи вне выбранного в Search Console сайта subject (other_site),
    обе системы у статьи, чей адрес к дню last перешел к другой (shared_address)."""
    stats = {}
    for p in g_rows:
        stats.setdefault(p.publication_id, {})["clicks"] = p.clicks
        stats[p.publication_id]["impressions"] = p.impressions
    for p in m_rows:
        stats.setdefault(p.publication_id, {})["visits"] = p.visits
        stats[p.publication_id]["leads"] = p.leads if leads_ok else None
    ours = {pid: (url, day) for pid, url, day in pages}
    stats = {pid: s for pid, s in stats.items() if pid in ours}
    rest = rest or {}
    if not stats:
        return []
    titles = dict(db.execute(select(Publication.id, Article.title).join(Article, Article.id == Publication.article_id)
                             .where(Publication.client_id == client_id, Publication.id.in_(list(stats)))).all())
    order = sorted(stats, key=lambda pid: (-(stats[pid].get("leads") or 0), -(stats[pid].get("visits") or 0),
                                           -(stats[pid].get("clicks") or 0), str(pid)))
    out, shared = [], shared_addresses(pages, last)
    for pid in order[:TOP]:
        s = stats[pid]
        google = bool(g_rows) and (pid not in shared or "clicks" in s) and in_property(subject, ours[pid][0])
        metrika = bool(m_rows) and (pid not in shared or "visits" in s)
        out.append({"publication_id": str(pid), "title": titles.get(pid), "url": ours[pid][0],
                    "published_on": ours[pid][1].isoformat(),
                    "impressions": s.get("impressions", 0) if google else None,
                    "clicks": s.get("clicks", 0) if google else None,
                    "visits": known(s.get("visits", 0), rest.get("visits")) if metrika else None,
                    "leads": known(s.get("leads") or 0, rest.get("leads")) if metrika and leads_ok else None})
    return out


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    from echo_api.database import session_factory
    from echo_api.gateway import YandexGateway

    try:
        counts = run(session_factory(), (YandexGateway(), ya.YandexApi()), (go.GoogleGateway(), ga.GoogleApi()))
    except Exception as e:  # noqa: BLE001 - база недоступна и т. п.
        log.error("вклад статей упал: %s", type(e).__name__)
        return 1
    print("итог вклада статей: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "клиентов нет"))
    return 1 if failed(counts) else 0


if __name__ == "__main__":
    sys.exit(main())
