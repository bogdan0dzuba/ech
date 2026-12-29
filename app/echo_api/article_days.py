"""Вклад статей по дням: «свои даты» для варианта «Статьи Echo AI» (остаток Issue 865, решение 879, миграция 0087).

Снимки article_window (article_contribution) есть только за 28, 90 дней и «с начала работы». Для своего диапазона
дат здесь хранится тот же вклад за каждый день отдельно (article_day, article_day_page), и диапазон считается суммой
дней. Суммировать можно: визиты Метрики считаются по дню начала визита, заявки по дню визита, показы и клики Search
Console по странице за день (итог сайта той же основы, aggregationType byPage). Читается тем же кодом, что снимок
периода (article_contribution.fetch_google и fetch_metrika за один день): те же проверки полноты отчета и выборки.

Сбор: в том же суточном запуске, после снимков периода, тем же токеном и пределом времени клиента. Дни от выхода
первой статьи (не раньше KEEP_DAYS до последнего дня) по последний день «сегодня минус LAG_DAYS», новые первыми; за
прогон не больше CALLS_PER_RUN вызовов на источник (остальное в следующие прогоны). День перечитывается, только если
сменились объект (сайт или счетчик), набор статей, вышедших к этому дню, или набор целей-заявок (у дня хранится
набор, с которым читали, даже если цели в счетчике уже нет); день Search Console без строк, прочитанный раньше
REFRESH_DAYS после себя, перечитывается каждый запуск (данные дня могут прийти позже LAG_DAYS). Строки старше
KEEP_DAYS удаляются.

Ответ за диапазон: день считается, только если он собран для нынешнего объекта и нынешнего набора статей. Нет хотя
бы одного дня: числа нет (days_missing, сколько дней не хватает), неполная сумма не показывается. День без строк
Search Console у сайта: если раньше него есть день со строками (в днях вклада или в дневной истории сайта Google) и
позже него собранный день со строками, показов в этот день не было (Google не присылает дни без показов, данные
окончательные), он считается нулем и пересчитан в zero_days (решение 805: ноль только между днями с числами); иначе
это «нет данных»; пустой день, прочитанный раньше REFRESH_DAYS после себя, тоже «нет данных» до повторного чтения.
Дни до выхода первой статьи не наши: диапазон начинается с data_from. Последние LAG_DAYS дней не окончательные и не
собираются: диапазон по «сегодня» считается по последний окончательный день (data_to), диапазон целиком в них дает
причину range_not_final.

Правила как у article_contribution: нет данных не ноль, клиенты изолированы по client_id, числа Google пишутся под
блокировкой подключения и стираются при отключении Google, в режиме «поддержка» скрыты, значения в журнал не пишутся."""
import logging
from collections import Counter
from datetime import date, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from echo_api import article_contribution as ac
from echo_api import article_results, crypto, lead_goals, service_hold
from echo_api import connections as conns
from echo_api import google_api as ga
from echo_api import site_health as sh
from echo_api import yandex_api as ya
from echo_api import yandex_oauth as y
from echo_api.collect_budget import Budget, ClientTimeout
from echo_api.models import ArticleDay, ArticleDayPage, Site, SiteMetricHistory, now

log = logging.getLogger("echo_api.article_days")

KEEP_DAYS = 400  # дней храним: свой диапазон до 366 дней (analytics_scope.CUSTOM_MAX) с запасом
CALLS_PER_RUN = 120  # вызовов на источник за прогон: догрузка истории растягивается на несколько прогонов
# день Google без строк перечитывается, пока он моложе REFRESH_DAYS на момент чтения: данные дня могут прийти позже
# (как metric_days.REFRESH_DAYS); нулем он может стать только после чтения не раньше REFRESH_DAYS после самого дня
REFRESH_DAYS = 7
_DUE_FIELDS = ("status", "error", "subject", "attempted_at", "fetched_at", "pages_fp", "leads_set",
               "site_impressions")


def calls_per_day(source: str, pages: list) -> int:
    """Вызовов на один день: Google итог сайта и по запросу на часть статей (page_chunks), Метрика не меньше двух
    (цели счетчика и отчет; страниц отчета может быть больше)."""
    if source == "google_search":
        patterns = [(pid, ac.google_regex(url, exact=False)) for pid, url, _ in pages]
        return 1 + max(1, len(ga.page_chunks([p for p in patterns if p[1] is not None])))
    return 2


def span(pages: list, today: date) -> tuple[date, date] | None:
    """(первый, последний день), которые храним, или None: статей нет. Первый день: выход первой статьи."""
    if not pages:
        return None
    last = today - timedelta(days=ac.LAG_DAYS)
    first = max(min(p[2] for p in pages), last - timedelta(days=KEEP_DAYS - 1))
    return (first, last) if first <= last else None


def due(row, subject: str, pages: list, leads_set, at: datetime, source: str) -> bool:
    """Пора ли читать день: не собран, другой объект, другой набор статей к этому дню или целей-заявок. После недавнего
    сбоя (article_contribution.cooling) не читаем."""
    if ac.cooling(row, subject, at, source):
        return False
    if row is None or row.fetched_at is None or row.subject != subject[:300]:
        return True
    if row.pages_fp != ac.fingerprint(pages, source):
        return True
    if source == "google_search":
        # день без строк, прочитанный раньше REFRESH_DAYS после самого дня: Google мог еще не отдать его, читаем снова
        return row.site_impressions is None and fresh_read(row.fetched_at, row.day)
    return source == "metrika" and row.leads_set != leads_set


def fresh_read(fetched_at: datetime, day: date) -> bool:
    """День прочитан раньше, чем через REFRESH_DAYS после него: пустой ответ Google еще не окончательный."""
    return (fetched_at.date() - day).days < REFRESH_DAYS


def save(db: Session, client_id, source: str, day: date, subject: str, pages: list, got: dict,
         started: datetime, asked_set=None) -> None:
    """Заменить день целиком. Транзакцию не фиксирует."""
    row = db.get(ArticleDay, (client_id, source, day), populate_existing=True)
    if row is None:
        row = ArticleDay(client_id=client_id, source=source, day=day)
        db.add(row)
    site = got["site"] or {}
    row.subject, row.status, row.error, row.attempted_at, row.fetched_at = subject[:300], "ok", None, started, now()
    row.pages_fp, row.articles = ac.fingerprint(pages, source), len(pages)
    row.site_impressions, row.site_clicks = site.get("impressions"), site.get("clicks")
    row.site_visits, row.site_leads = site.get("visits"), site.get("leads")
    rest = got.get("rest") or {}
    row.site_visits_rest, row.site_leads_rest = rest.get("visits"), rest.get("leads")
    # набор целей, с которым читали (asked_set), даже если заявок нет (цель удалена в счетчике): иначе день не совпадал
    # бы с выбранным набором и перечитывался каждый запуск; заявок у такого дня нет (site_leads NULL)
    row.leads_set = got.get("leads_set") if row.site_leads is not None else asked_set
    db.flush()
    db.execute(delete(ArticleDayPage).where(ArticleDayPage.client_id == client_id, ArticleDayPage.source == source,
                                            ArticleDayPage.day == day))
    for pid, values in got["pages"].items():
        item = {"impressions": values[0], "clicks": values[1]} if source == "google_search" else \
            {"visits": values[0], "leads": values[1]}
        if any(item.values()):
            db.add(ArticleDayPage(client_id=client_id, source=source, day=day, publication_id=pid, **item))


def record_failure(db: Session, client_id, source: str, day: date, subject: str, code: str,
                   started: datetime) -> None:
    """Сбой дня: код в строку, прежние числа дня остаются (их объект тот же); у другого объекта они стираются."""
    row = db.get(ArticleDay, (client_id, source, day), populate_existing=True)
    if row is None:
        row = ArticleDay(client_id=client_id, source=source, day=day)
        db.add(row)
    elif row.subject != subject[:300]:
        db.execute(delete(ArticleDayPage).where(ArticleDayPage.client_id == client_id,
                                                ArticleDayPage.source == source, ArticleDayPage.day == day))
        for col in ("fetched_at", "pages_fp", "articles", "site_impressions", "site_clicks", "site_visits",
                    "site_leads", "site_visits_rest", "site_leads_rest", "leads_set"):
            setattr(row, col, None)
    row.subject, row.status, row.error, row.attempted_at = subject[:300], "error", code, started


def _failure(factory, client_id, source, day, subject, code, started) -> None:
    try:
        with factory() as db:
            if not ac._still_same(db, client_id, source, subject):
                return
            record_failure(db, client_id, source, day, subject, code, started)
            db.commit()
    except Exception as e:  # noqa: BLE001 - отметка сбоя не записалась: завтра попытка снова
        log.warning("вклад статей по дням: отметка сбоя не записана (%s)", type(e).__name__)


def prune(db: Session, client_id, first: date | None) -> int:
    """Удалить дни раньше first (старше KEEP_DAYS или до выхода первой статьи). Фиксирует транзакцию."""
    if first is None:
        gone = db.execute(delete(ArticleDay).where(ArticleDay.client_id == client_id)).rowcount
    else:
        gone = db.execute(delete(ArticleDay).where(ArticleDay.client_id == client_id, ArticleDay.day < first)).rowcount
    db.commit()
    return gone or 0


def collect_client(factory, client_id, yandex, google, budget: Budget, today: date | None = None) -> Counter:
    """Один клиент: дни по каждому источнику, новые первыми. Счетчики исходов с приставкой day_, без данных клиента."""
    counts = Counter()
    today = today or now().date()
    if service_hold.held_in(factory, client_id, service_hold.FULL):
        counts["day_service_hold"] += 1
        return counts
    with factory() as db:
        todo = ac._plan(db, client_id)
        pages = article_results.site_pages(db, client_id)
        site = db.scalar(select(Site).where(Site.client_id == client_id))
        lead_ids = lead_goals.chosen(site) if site is not None else []
        current_set = lead_goals.fingerprint(lead_ids) if lead_ids else None
        rows = {(r.source, r.day): SimpleNamespace(day=r.day, **{k: getattr(r, k) for k in _DUE_FIELDS})
                for r in db.scalars(select(ArticleDay).where(ArticleDay.client_id == client_id))}
        db.rollback()
    keep = span(pages, today)
    with factory() as db:
        counts["day_pruned"] += prune(db, client_id, keep[0] if keep else None)
    if not todo or keep is None:
        counts["day_nothing_to_do"] += 1
        return counts
    first, last = keep
    tokens = {}
    for source, subject in todo.items():
        service = google if source == "google_search" else yandex
        if service is None:
            counts["day_skipped"] += 1
            continue
        oldest = first
        if source == "google_search":
            oldest = max(first, last - timedelta(days=ac.GSC_MAX_DAYS - 1))
        calls = 0
        day = last
        while day >= oldest:
            win = ac.pages_in(pages, day)
            if not win or not due(rows.get((source, day)), subject, win, current_set, now(), source):
                day -= timedelta(days=1)
                continue
            cost = calls_per_day(source, win)
            if calls and calls + cost > CALLS_PER_RUN:
                counts["day_later"] += 1
                break
            if budget.expired():
                counts["client_timeout"] += 1
                return counts
            calls += cost
            started = now()
            try:
                got = ac._fetch(factory, client_id, source, subject, win, day, day, service, tokens, lead_ids, budget)
            except ClientTimeout:
                counts["client_timeout"] += 1
                return counts
            except (ga.ApiError, ya.ApiError, ac.ReportError) as e:
                code = ac._code(e)
                counts["error" if code == "error" else "day_failed_" + code] += 1
                if (why := getattr(e, "detail", None)) in ac.WHY:
                    counts[("google" if source == "google_search" else "metrika") + "_day_why_" + why] += 1
                _failure(factory, client_id, source, day, subject, code, started)
                if code in ("rate_limited", "quota_exceeded", "token_rejected", "forbidden", "scope_missing"):
                    break  # общий для клиента отказ: остальные дни этого источника не читаем
                day -= timedelta(days=1)
                continue
            except crypto.KeyUnavailable:
                raise
            except (y.OAuthError, conns.TemporaryError, crypto.CryptoError) as e:
                counts["day_skipped_" + type(e).__name__.lower()] += 1
                break
            except Exception as e:  # noqa: BLE001 - один день не отменяет остальные; значения не пишем
                log.error("вклад статей по дням: %s упал (%s)", source, type(e).__name__)
                counts["error"] += 1
                _failure(factory, client_id, source, day, subject, "error", started)
                day -= timedelta(days=1)
                continue
            with factory() as db:
                if not ac._still_same(db, client_id, source, subject):
                    counts["day_skipped"] += 1
                    break
                save(db, client_id, source, day, subject, win, got, started,
                     current_set if source == "metrika" else None)
                db.commit()
                counts["day_ok"] += 1
                counts.update("metrika_day_" + note for note in got.get("notes") or [])
            day -= timedelta(days=1)
    return counts


# ---------- ответ за свой диапазон ----------

def _block(source: str, subject: str | None, reason: str | None, pages: list, first: date, last: date,
           rows: dict, page_rows: list, leads_set, earliest: date | None = None) -> dict:
    """Блок вклада за first..last суммой дней, в форме article_contribution._block (period custom)."""
    keys = ("impressions", "clicks") if source == "google_search" else ("visits", "leads")
    body = {"source": ac.ORIGIN[source], "status": "no_data", "reason": reason, "from": None, "to": None,
            "fetched_at": None, "stale": None, "articles": None, "values": {k: None for k in keys},
            "site": {k: None for k in keys}, "share": {k: None for k in keys}, "last_error": None,
            "days_missing": None}
    if reason is not None:
        return body
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    good, failed = {}, False
    for d in days:
        r = rows.get(d)
        if r is not None and r.status == "error":
            failed = True
        if (r is not None and r.fetched_at is not None and r.subject == (subject or "")[:300]
                and r.pages_fp == ac.fingerprint(ac.pages_in(pages, d), source)):
            good[d] = r
    missing = len(days) - len(good)
    zero_days = 0
    if source == "google_search" and not missing:
        # день без строк Google у сайта: ноль только между днями со строками (решение 805): раньше него есть день со
        # строками (earliest: дни вклада или дневная история сайта Google), позже него собранный день со строками
        later = max((d for d, r in rows.items() if r.fetched_at is not None and r.site_impressions is not None
                     and r.subject == (subject or "")[:300]), default=None)
        for d in days:
            if good[d].site_impressions is None:
                if (earliest is not None and earliest < d and later is not None and later > d
                        and not fresh_read(good[d].fetched_at, d)):
                    zero_days += 1
                else:
                    missing += 1
    if missing:
        body.update(status="error" if failed else "no_data", reason="error" if failed else "days_missing",
                    days_missing=missing)
        return body
    site = {k: 0 for k in keys}
    for d in days:
        r = good[d]
        for k in keys:
            v = getattr(r, "site_" + k)
            if v is None and source == "google_search":
                v = 0  # день без строк между днями со строками: показов не было (zero_days, решение 805)
            site[k] = None if v is None or site[k] is None else site[k] + v
    values = {k: 0 for k in keys}
    for p in page_rows:  # уже суммы статей за дни диапазона (_page_sums); сюда доходим, только если собраны все дни
        for k in keys:
            v = getattr(p, k)
            values[k] = None if v is None or values[k] is None else values[k] + v
    if source == "metrika":
        if site["leads"] is None or any(good[d].leads_set != leads_set for d in days):
            site["leads"] = values["leads"] = None
            body["leads_reason"] = "not_chosen" if leads_set is None else "no_data"
        rest = {k: sum(getattr(good[d], "site_%s_rest" % k) or 0 for d in days) for k in keys}
        hidden = ac.unnamed(rest, site)  # визиты без названной страницы (Issue #1926)
        values = {k: ac.known(values[k], hidden[k]) for k in keys}
        body["unnamed"] = hidden  # type: ignore[assignment]
    body.update(status="ok", reason=None, **{"from": first.isoformat(), "to": last.isoformat()},
                fetched_at=min(good[d].fetched_at for d in days).isoformat(), stale=False,
                articles=len(ac.pages_in(pages, last)), values=values, site=site,
                share={k: ac._share(values[k], site[k]) for k in keys}, days_missing=0)
    if source == "google_search":
        body["zero_days"] = zero_days
    return body


def view(db: Session, client_id, first: date, last: date, hide_google: bool = False, today: date | None = None,
         stored: bool = False) -> dict:
    """Ответ GET /api/site/articles-contribution?period=custom&from&to: вклад статей за first..last суммой дней.
    Даты уже проверены (analytics_scope.parse_range). Только чтение. Месячный отчет задает свой день сборки today и
    stored: собранные дни Метрики показать и при истекшем входе в Яндекс, как остальные числа отчета."""
    today = today or now().date()
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    pages = article_results.site_pages(db, client_id)
    body = {"period": "custom", "status": "no_data", "reason": None, "google_search": None, "metrika": None,
            "top": [], "range": {"from": first.isoformat(), "to": last.isoformat()}, "data_from": None}
    win = ac.pages_in(pages, last)
    if not win:
        body["reason"] = "no_articles"
        return body
    start = max(first, min(p[2] for p in win))  # дни до выхода первой статьи не наши
    body["data_from"] = start.isoformat() if start > first else None
    # последние LAG_DAYS дней не окончательные и не собираются (как у снимков периода): диапазон до «сегодня» считается
    # по последний окончательный день, экран это называет (data_to); весь диапазон в них: чисел пока нет
    final = today - timedelta(days=ac.LAG_DAYS)
    end = min(last, final)
    body["data_to"] = end.isoformat() if end < last else None
    if end < start:
        body["reason"] = "range_not_final"
        return body
    last = end
    # дни после last тоже: по ним видно, что у Google уже есть более поздние окончательные данные (zero_days)
    day_rows = list(db.scalars(select(ArticleDay).where(ArticleDay.client_id == client_id, ArticleDay.day >= start)))
    page_rows = _page_sums(db, client_id, start, last)
    lead_ids = lead_goals.chosen(site) if site is not None else []
    leads_set = lead_goals.fingerprint(lead_ids) if lead_ids else None
    by = {s: {r.day: r for r in day_rows if r.source == s} for s in ac.SOURCES}
    g_rows = [] if hide_google else [p for p in page_rows if p.source == "google_search"]
    m_rows = [p for p in page_rows if p.source == "metrika"]
    if hide_google:
        google = dict(ac.hidden_google(), days_missing=None)
    else:
        g_reason = ac.google_closed(site, conns.get(db, client_id, provider=conns.GOOGLE), win)
        if g_reason is None and (today - start).days + 1 > ac.GSC_MAX_DAYS:
            g_reason = "start_before_history"
        google = _block("google_search", site.gsc_site_url if site else None, g_reason, pages, start, last,
                        by["google_search"], g_rows, None,
                        _google_earliest(db, client_id, site.gsc_site_url if site else None)
                        if g_reason is None else None)
    metrika = _block("metrika", str(site.metrika_counter_id or "") if site else None,
                     ac._metrika_gate(site, conns.get(db, client_id), stored), pages, start, last, by["metrika"],
                     m_rows, leads_set)
    body.update(google_search=google, metrika=metrika)
    body["top"] = ac._top(db, client_id, win, g_rows if google["status"] == "ok" else [],
                          m_rows if metrika["status"] == "ok" else [], metrika.get("leads_reason") is None,
                          site.gsc_site_url if site else None, last, metrika.get("unnamed"))
    if google["status"] == "ok" or metrika["status"] == "ok":
        body["status"] = "ok"
    else:
        body["reason"] = "days_missing" if "days_missing" in (google["reason"], metrika["reason"]) else \
            (google["reason"] or metrika["reason"] or "not_collected_yet")
    return body


def _google_earliest(db: Session, client_id, subject: str | None) -> date | None:
    """Самый ранний день со строками Search Console у сайта: день вклада с итогом сайта или день дневной истории
    (site_metric_history, grain day) с показами. До него дни без строк остаются «нет данных», а не нулем (решение 805:
    до первой строки сервиса чисел нет, ресурс могли добавить позже)."""
    if not subject:
        return None
    a = db.scalar(select(func.min(ArticleDay.day)).where(
        ArticleDay.client_id == client_id, ArticleDay.source == "google_search", ArticleDay.subject == subject[:300],
        ArticleDay.fetched_at.is_not(None), ArticleDay.site_impressions.is_not(None)))
    hist = db.scalars(select(SiteMetricHistory).where(
        SiteMetricHistory.client_id == client_id, SiteMetricHistory.source == "google_search",
        SiteMetricHistory.subject == sh.norm_subject(subject), SiteMetricHistory.grain == "day")
        .order_by(SiteMetricHistory.day))
    b = next((r.day for r in hist if isinstance(r.data, dict) and isinstance(r.data.get("impressions"), int)
              and not isinstance(r.data.get("impressions"), bool) and r.data["impressions"] > 0), None)
    return min((d for d in (a, b) if d is not None), default=None)


def _page_sums(db: Session, client_id, first: date, last: date) -> list:
    """Числа каждой статьи за first..last суммой в базе (строка на источник и статью, а не на день: при сотнях статей
    за год строк дней сотни тысяч). Заявки статьи None, если хоть у одного ее дня их нет."""
    q = (select(ArticleDayPage.source, ArticleDayPage.publication_id,
                func.sum(ArticleDayPage.impressions), func.sum(ArticleDayPage.clicks),
                func.sum(ArticleDayPage.visits), func.sum(ArticleDayPage.leads),
                func.count().filter(ArticleDayPage.leads.is_(None)))
         .where(ArticleDayPage.client_id == client_id, ArticleDayPage.day >= first, ArticleDayPage.day <= last)
         .group_by(ArticleDayPage.source, ArticleDayPage.publication_id))
    return [SimpleNamespace(source=src, publication_id=pid, impressions=int(imp or 0), clicks=int(cl or 0),
                            visits=int(vis or 0), leads=None if no_leads else int(leads or 0))
            for src, pid, imp, cl, vis, leads, no_leads in db.execute(q)]
