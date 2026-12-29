"""Блок «Что изменилось и что делать» (docs/WHAT-CHANGED.md, решение 871): короткие выводы по уже собранным числам.

GET /api/site/health/insights?period=28|90|start|custom (custom с from и to по Москве, проверка как у
analytics_scope.parse_range, решение 879). Только чтение: внешние сервисы и модели не вызываются, новых
расходов нет, данные клиента никуда не уходят. Числа те же, что в плитках «Аналитики»: metric_days.periods по тому же
периоду, поэтому блок и плитки не расходятся при смене периода.

Правила честности (AGENTS.md, «Честность» и «Отчеты клиентам»; решения 110, 148, 163, 805):
- изменение это наблюдение, а не причина: блок не называет причин, которых нет в данных. События периода (наши статьи,
  обновления поиска) подписаны как совпадение по времени;
- нет данных не ноль: источник без полного периода попадает в «не сравнивали» с причиной, а не в «без изменений»;
- процент только при базе не меньше MIN_BASE (тот же порог, что в недельном отчете), позиция только при 50 показах в
  обоих периодах; «заметно» только если разница больше обычного колебания счетного числа (NOISE_Z, раздел 3 документа);
- Яндекс и Google не складываются; в режиме «поддержка» числа Google не попадают в ответ (решение 110);
- «Что делать» берется из каталога правил с фиксированными текстами: только то, что следует из чисел этого блока, без
  обещаний позиций и трафика.
"""
import logging
import math
import sys
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import lead_goals, search_updates
from echo_api import metric_days as md
from echo_api import site_health as sh
from echo_api.models import Article, Publication, Site, SiteMetricHistory, now

log = logging.getLogger("echo_api.insights")

RULES_VERSION = 1
NOTABLE_PCT = 10  # изменение меньше 10% не называем ростом или падением
NOISE_Z = 2.0  # разница счетных чисел больше 2 * sqrt(было + стало): вне обычного колебания (приближение Пуассона)
DROP_PCT = 30  # падение на 30% и больше дает пункт «что проверить» (тот же порог, что weekly_signals.DROP_PCT)
POSITION_STEP = 1.0  # изменение средней позиции меньше одной позиции не называем
POSITION_SHOWS = 50  # показов в обоих периодах для сравнения позиции (решение 163, п. 3)
INDEX_MIN_DELTA = 3  # страниц в поиске: изменение меньше 3 страниц и меньше NOTABLE_PCT не называем
INDEX_EDGE_DAYS = 7  # точка индексации у края периода: не дальше 7 дней от края
MAX_EVENTS = 2
# прошлое значение не меньше порога, иначе «было N, стало M» без процента (weekly_report.MIN_BASE, web/src/change.ts)
MIN_BASE = {"clicks": 20, "impressions": 100, "visits_no_robots": 20, "visits": 20, "sessions": 20, "leads": 5}

# (источник, система, кто дал числа, главный показатель, запасной показатель при малой базе главного)
VOLUME = (
    ("search", "yandex", "Яндекс Вебмастер", "clicks", "impressions"),
    ("goals", "yandex", "Яндекс Метрика", "visits_no_robots", "visits"),
    ("google_search", "google", "Google Search Console", "clicks", "impressions"),
    ("google_traffic", "google", "Google Analytics 4", "sessions", None),
)
# источники, где запасной показатель заменяет главный и при малой базе (переходы -> показы); у остальных только
# при отсутствии числа главного показателя
SPARE_ON_SMALL_BASE = ("search", "google_search")
METRIC_LABEL = {
    ("search", "clicks"): "Переходы из поиска Яндекса",
    ("search", "impressions"): "Показы в поиске Яндекса",
    ("search", "avg_position"): "Средняя позиция в Яндексе",
    ("goals", "visits_no_robots"): "Визиты на сайт без роботов",
    ("goals", "visits"): "Все визиты на сайт (без фильтра роботов)",
    ("goals", "leads"): "Заявки",
    ("google_search", "clicks"): "Переходы из поиска Google",
    ("google_search", "impressions"): "Показы в поиске Google",
    ("google_search", "avg_position"): "Средняя позиция в Google",
    ("google_traffic", "sessions"): "Сеансы по данным Google Analytics 4",
}
SOURCE_TITLE = {"search": "Поиск Яндекса", "goals": "Яндекс Метрика", "google_search": "Поиск Google",
                "google_traffic": "Google Analytics 4"}
GOOGLE_SOURCES = ("google_search", "google_traffic")
# закрытый источник (не подключен, не выбран, по желанию): блок о нем молчит, подключение ведут «Подключения» и Главная
SILENT_REASONS = frozenset({
    "not_connected", "site_missing", "host_not_selected", "counter_not_selected", "google_not_connected",
    "gsc_not_selected", "ga4_not_selected", "google_scope_not_granted", "support_hidden",
})
NOT_COMPARED_TEXT = {
    "history_short": "числа есть только с {data_from}: для периода истории мало",
    "incomplete_period": "в периоде есть дни без чисел: сумму не считаем",
    "no_previous_period": "у прошлого периода той же длины нет всех дней: сравнивать не с чем",
    "no_baseline": "исходного среза до начала работы нет: сравнивать не с чем",
    "start_unknown": "дата начала работы не задана",
    "too_early": "с начала работы прошло меньше 28 дней",
    "start_before_history": "начало работы раньше прочитанной истории",
    "days_not_collected_yet": "числа по дням еще не собраны",
    # сервис ответил без строк (решение 876): проверка была, числа нет; это не ноль и не сбой
    "metrika_no_visits": "Метрика не зафиксировала визитов за период: проверьте, что код счетчика стоит на сайте",
    "wm_not_loaded": "Яндекс еще собирает данные по сайту",
    "wm_not_indexed": "Яндекс отвечает, что сайта нет в поиске",
    "google_no_rows": "Google не вернул строк за период",  # и Search Console, и GA4
    "not_collected_yet": "числа еще не собирались",
    "first_collect": "идет первый сбор чисел",
    "internal": "числа не прочитаны из-за сбоя сервиса",
    "no_main_metric": "у главного показателя источника нет числа за один из периодов",
}
# сбой чтения или сбора у подключенного источника: в «Не сравнивали», не молча (решение 871, п. (3))
ERROR_TEXT = "числа не прочитаны: сервис отказал в чтении или сбор не прошел, состояние видно в «Подключениях»"
SOURCES_TAB = ("/analytics?tab=sources", "Открыть «Источники и заявки»")
INDEXING_TAB = ("/analytics?tab=indexing", "Открыть «Индексацию»")
# где смотреть при падении: вкладка с разрезом этого источника, а не догадка о причине
DROP_HINT = {
    "search": ("проверьте вкладку «Индексация» и события поиска за эти даты", *INDEXING_TAB),
    "google_search": ("сравните с переходами из Google по данным Метрики на вкладке «Источники и заявки»",
                      *SOURCES_TAB),
    "goals": ("посмотрите, из каких источников стало меньше визитов, на вкладке «Источники и заявки»", *SOURCES_TAB),
    "google_traffic": ("посмотрите, из каких источников стало меньше визитов, на вкладке «Источники и заявки»",
                       *SOURCES_TAB),
}
PERIOD_CAPTION = {"28": "за 28 дней к прошлым 28 дням", "90": "за 90 дней к прошлым 90 дням",
                  "start": "в среднем за месяц с начала работы к исходному срезу, без контрольного сравнения",
                  "custom": "за выбранные даты к прошлому периоду той же длины сразу перед ними"}


def _n(v) -> str:
    """Число словами для текста: целое с пробелами по разрядам, дробное с запятой и одним знаком."""
    if isinstance(v, float) and not v.is_integer():
        return ("%.1f" % v).replace(".", ",")
    return "{:,}".format(int(round(v))).replace(",", " ")


def _d(value: str | date) -> str:
    day = date.fromisoformat(value) if isinstance(value, str) else value
    return day.strftime("%d.%m.%Y")


def _pct_text(pct: float) -> str:
    sign = "+" if pct > 0 else "−" if pct < 0 else ""
    return "%s%s%%" % (sign, _n(abs(pct)))


def notable(now_v: float, before: float) -> bool:
    """Изменение счетного числа заметно: доля не меньше NOTABLE_PCT и разница больше обычного колебания. Колебание
    оценивается как у счетного числа (Пуассон): стандартное отклонение разницы двух сумм около sqrt(было + стало)."""
    if before <= 0:
        return False
    delta = abs(now_v - before)
    return delta * 100 >= NOTABLE_PCT * before and delta > NOISE_Z * math.sqrt(now_v + before)


def classify(metric: str, now_v, before) -> dict | None:
    """Изменение одного показателя: trend up, down, flat (в пределах колебаний), small_base (база меньше порога,
    «было, стало»). None: одного из чисел нет (нет данных, не ноль)."""
    if now_v is None or before is None:
        return None
    out = {"metric": metric, "now": now_v, "before": before, "delta": now_v - before, "pct": None}
    base = MIN_BASE.get(metric)
    if base is None or before < base:
        out["trend"] = "small_base"
        return out
    out["pct"] = round((now_v - before) * 100 / before, 1)
    if not notable(now_v, before):
        out["trend"] = "flat"
    else:
        out["trend"] = "up" if now_v > before else "down"
    return out


def _volume_text(label: str, ch: dict) -> str:
    was, cur = _n(ch["before"]), _n(ch["now"])
    if ch["trend"] == "small_base":
        return "%s: было %s, стало %s. Для процента мало данных." % (label, was, cur)
    if ch["trend"] == "flat":
        return "%s: без заметных изменений (%s, было %s, стало %s)." % (label, _pct_text(ch["pct"]), was, cur)
    word = "выросли" if ch["trend"] == "up" else "снизились"
    if label == "Заявки":
        word = "выросло" if ch["trend"] == "up" else "снизилось"
        label = "Число заявок"
    return "%s %s на %s%%: было %s, стало %s." % (label, word, _n(abs(ch["pct"])), was, cur)


def _window(body: dict) -> dict:
    cur, prev = body.get("current") or {}, body.get("previous") or {}
    return {"from": cur.get("from"), "to": cur.get("to"), "prev_from": prev.get("from"), "prev_to": prev.get("to")}


def _volume(source: str, system: str, origin: str, main: str, spare: str | None, body: dict) -> list:
    cur = (body.get("current") or {}).get("values") or {}
    prev = (body.get("previous") or {}).get("values") or {}
    picked = classify(main, cur.get(main), prev.get(main))
    # мало переходов для процента, а показов хватает: говорим о показах (поиск). У Метрики все визиты (с роботами)
    # только когда числа без роботов нет совсем: при малой базе людей колебание роботов не должно подменять
    # «было N, стало M» по людям и давать «Проверить» (С6 приемки «сломай»)
    on_small = source in SPARE_ON_SMALL_BASE
    if spare is not None and (picked is None or (on_small and picked["trend"] == "small_base")):
        other = classify(spare, cur.get(spare), prev.get(spare))
        if other is not None and (picked is None or other["trend"] != "small_base"):
            picked = other
    out = []
    if picked is not None:
        label = METRIC_LABEL[(source, picked["metric"])]
        out.append(dict(picked, code="volume", source=source, system=system, origin=origin, label=label,
                        text=_volume_text(label, picked), **_window(body)))
    if source == "goals":
        leads = classify("leads", cur.get("leads"), prev.get("leads"))
        if leads is not None:
            out.append(dict(leads, code="leads", source=source, system=system, origin=origin, label="Заявки",
                            text=_volume_text("Заявки", leads), **_window(body)))
    if source in ("search", "google_search"):
        pos = _position(source, system, origin, cur, prev, body)
        if pos is not None:
            out.append(pos)
    return out


def _position(source: str, system: str, origin: str, cur: dict, prev: dict, body: dict) -> dict | None:
    """Средняя позиция: только при POSITION_SHOWS показах в обоих периодах и изменении не меньше POSITION_STEP; меньшее
    изменение не называется вовсе (позиция колеблется сама). Меньше число = выше в выдаче."""
    a, b = cur.get("avg_position"), prev.get("avg_position")
    shows = (cur.get("impressions"), prev.get("impressions"))
    if a is None or b is None or None in shows or min(shows) < POSITION_SHOWS:
        return None
    delta = round(a - b, 1)
    if abs(delta) < POSITION_STEP:
        return None
    label = METRIC_LABEL[(source, "avg_position")]
    trend = "up" if delta < 0 else "down"  # позиция 12 -> 9 это подъем
    word = "выше" if trend == "up" else "ниже"
    text = "%s стала %s на %s: было %s, стало %s (меньше число = выше в выдаче)." % (
        label, word, _n(abs(delta)), _n(float(b)), _n(float(a)))
    return {"code": "position", "source": source, "system": system, "origin": origin, "metric": "avg_position",
            "label": label, "now": a, "before": b, "delta": delta, "pct": None, "trend": trend, "text": text,
            **_window(body)}


def _not_compared(source: str, system: str, body: dict) -> dict | None:
    """Источник подключен, но период не сравнить: причина словами. Закрытый (не подключен, по желанию) молчит."""
    status, reason = body.get("status"), body.get("reason") or body.get("compare_reason")
    if status == "action_required" or reason in SILENT_REASONS:
        return None  # переподключение ведет пункт DO-1 (_actions), закрытый источник молчит
    if status == "error":
        text = NOT_COMPARED_TEXT["internal"] if reason == "internal" else ERROR_TEXT
        return {"source": source, "system": system, "title": SOURCE_TITLE[source], "reason": reason or "error",
                "status": "error", "text": text}
    if status == "ok" and body.get("changes") is not None:
        return None
    if status == "ok":
        reason = body.get("compare_reason") or "no_previous_period"
    template = NOT_COMPARED_TEXT.get(reason)
    if template is None:
        return None
    text = template.format(data_from=_d(body["data_from"]) if body.get("data_from") else "недавнего времени")
    return {"source": source, "system": system, "title": SOURCE_TITLE[source], "reason": reason, "status": "no_data",
            "text": text}


# ---------- индексация ----------

def _index_point(db: Session, client_id, subject: str, edge: date) -> SiteMetricHistory | None:
    return db.scalar(select(SiteMetricHistory).where(
        SiteMetricHistory.client_id == client_id, SiteMetricHistory.source == "indexing",
        SiteMetricHistory.subject == subject, SiteMetricHistory.grain == sh.history_grain("indexing"),
        SiteMetricHistory.day <= edge, SiteMetricHistory.day > edge - timedelta(days=INDEX_EDGE_DAYS), sh.COLLECTED)
        .order_by(SiteMetricHistory.day.desc()).limit(1))


def _pages(row: SiteMetricHistory | None):
    value = (row.data or {}).get("pages_in_search") if row is not None and isinstance(row.data, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def indexing_change(db: Session, client_id, site: Site | None, first: date, last: date) -> dict | None:
    """Страницы сайта в поиске Яндекса: точка у конца периода против точки у начала (каждая не дальше
    INDEX_EDGE_DAYS от края). Точек нет или изменение мало: None, блок молчит (график на вкладке «Индексация»)."""
    subject = sh.subject_of("indexing", site) if site is not None else None
    if not subject:
        return None
    end_row = _index_point(db, client_id, subject, last)
    start_row = _index_point(db, client_id, subject, first)
    if end_row is None or start_row is None or end_row.day <= start_row.day:
        return None
    a, b = _pages(end_row), _pages(start_row)
    if a is None or b is None:
        return None
    delta = a - b
    if abs(delta) < INDEX_MIN_DELTA or abs(delta) * 100 < NOTABLE_PCT * max(b, 1):
        return None
    trend = "up" if delta > 0 else "down"
    text = "Страниц сайта в поиске Яндекса стало %s: было %s на %s, стало %s на %s." % (
        "больше" if trend == "up" else "меньше", _n(b), _d(start_row.day), _n(a), _d(end_row.day))
    return {"code": "indexing", "source": "indexing", "system": "yandex", "origin": "Яндекс Вебмастер",
            "metric": "pages_in_search", "label": "Страниц сайта в поиске Яндекса", "now": a, "before": b,
            "delta": delta, "pct": None, "trend": trend, "text": text, "from": start_row.day.isoformat(),
            "to": end_row.day.isoformat(), "prev_from": None, "prev_to": None}


# ---------- события периода ----------

def _published_in(db: Session, client_id, first: date, last: date) -> int:
    rows = db.scalars(select(Publication.published_at).join(Article, Article.id == Publication.article_id).where(
        Publication.client_id == client_id, Publication.channel == "site", Publication.status == "published",
        Article.withdrawn_at.is_(None), Publication.published_at.is_not(None)))
    return sum(1 for at in rows if first <= sh._aware(at).astimezone(sh.MSK).date() <= last)


def context(db: Session, client_id, first: date, last: date, today: date) -> dict:
    """Что происходило в те же даты: наши статьи и обновления поиска из справочника. Совпадение по времени не причина:
    текст это говорит прямо."""
    published = _published_in(db, client_id, first, last)
    events = search_updates.week_events(first, last, today)
    major = [e for e in (events or []) if e["importance"] == "major"]  # площадки отобраны в week_events
    parts = []
    if published:
        parts.append("вышло статей Echo AI: %s" % _n(published))
    for e in major[:MAX_EVENTS]:
        parts.append("обновление поиска %s «%s» (%s)" % ("Google" if e["platform"] == "google" else "Яндекса",
                                                       e["title"], _d(e["event_date"])))
    text = None
    if parts:
        text = "В эти даты: %s. Совпадение по времени не доказывает причину." % "; ".join(parts)
    return {"from": first.isoformat(), "to": last.isoformat(), "articles_published": published,
            "events": major[:MAX_EVENTS], "events_available": events is not None, "text": text}


# ---------- что делать ----------

def _actions(changes: list, health: dict, site: Site | None, hide_google: bool) -> list:
    """Пункты «что делать» по каталогу (docs/WHAT-CHANGED.md, раздел 4), по важности: сначала то, что нужно от клиента,
    чтобы числа этого блока появились, затем что проверить. Причин не называем."""
    out = []
    by_key = {s["key"]: s for s in health.get("sources", [])}
    # DO-1: переподключить сервис, без которого чисел блока нет (одно на поставщика)
    seen = set()
    for key, system, *_ in VOLUME:
        src = by_key.get(key)
        provider = "google" if key in GOOGLE_SOURCES else "yandex"
        if src is None or provider in seen or (hide_google and provider == "google"):
            continue
        if src.get("status") == "action_required":
            seen.add(provider)
            name = "Google" if provider == "google" else "Яндекс"
            out.append({"code": "reconnect", "kind": "client", "system": system, "source": key,
                        "text": "Подключите %s заново: без этого числа %s не обновляются." % (
                            name, "Google" if provider == "google" else "Вебмастера и Метрики"),
                        "link": "/connect", "link_text": "Открыть «Подключения»"})
    # DO-2: цели-заявки не отмечены, а Метрика собирает визиты. Человек сам оставил пусто или целей в счетчике нет:
    # отмечать нечего, не просим (Issue #2005)
    goals = by_key.get("goals")
    if goals is not None and goals.get("status") in ("ok", "stale") and not lead_goals.chosen(site) \
            and lead_goals.state(site) not in (lead_goals.DECLINED, lead_goals.NO_GOALS):
        out.append({"code": "lead_goals", "kind": "client", "system": "yandex", "source": "goals",
                    "text": "Отметьте в Метрике цели, которые считаются заявками: без этого заявки не считаются и "
                            "не сравниваются.",
                    "link": "/settings#lead-goals", "link_text": "Выбрать цели-заявки"})
    # DO-3: заметное падение на DROP_PCT и больше: где смотреть, без названия причины
    index_down = any(c["code"] == "indexing" and c["trend"] == "down" for c in changes)
    for ch in changes:
        if ch["code"] not in ("volume", "leads") or ch["trend"] != "down" or ch["pct"] is None or -ch["pct"] < DROP_PCT:
            continue
        hint, link, link_text = DROP_HINT[ch["source"]]
        if ch["source"] == "search" and index_down:
            hint = "страниц в поиске Яндекса за эти даты стало меньше, начните с вкладки «Индексация»"
        subject = "Число заявок снизилось" if ch["code"] == "leads" else "%s снизились" % ch["label"]
        out.append({"code": "drop_check", "kind": "check", "system": ch["system"], "source": ch["source"],
                    "text": "%s на %s%%. Причину по собранным данным определить нельзя: %s." % (
                        subject, _n(abs(ch["pct"])), hint),
                    "link": link, "link_text": link_text})
    # DO-4: наши статьи не в поиске Яндекса дольше 14 дней
    idx = by_key.get("indexing")
    late = None
    if idx is not None and idx.get("status") in ("ok", "stale"):
        late = next((i.get("value") for i in idx.get("items", [])
                     if i.get("key") == "articles_not_in_search_14d"), None)
    if isinstance(late, int) and late > 0:
        out.append({"code": "articles_not_in_search", "kind": "check", "system": "yandex", "source": "indexing",
                    "text": "Статей Echo AI не в поиске Яндекса дольше %d дней: %s. Это повод проверить страницы и "
                            "карту сайта, а не доказанная ошибка." % (sh.LATE_DAYS, _n(late)),
                    "link": INDEXING_TAB[0], "link_text": INDEXING_TAB[1]})
    return out


# ---------- сборка ----------

def build(db: Session, client_id, period: str, hide_google: bool = False, today: date | None = None,
          custom: tuple | None = None) -> dict:
    """custom: (первый день, последний день) для period = custom, уже проверенные analytics_scope.parse_range."""
    if period not in (*md.PERIODS, "start", "custom"):
        raise md.DaysError("bad_period")
    if (period == "custom") != (custom is not None):
        raise md.DaysError("bad_range")
    today = today or md._today()
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    changes, not_compared, first, last = [], [], None, None
    for source, system, origin, main, spare in VOLUME:
        if hide_google and source in GOOGLE_SOURCES:
            continue  # режим «поддержка»: чисел Google нет и в выводах (решение 110)
        body = md.safe_periods(db, client_id, source, period, custom=custom)
        if body.get("status") == "ok" and body.get("changes") is not None:
            got = _volume(source, system, origin, main, spare, body)
            changes.extend(got)
            if got and body.get("current"):
                cur = body["current"]
                first = first or date.fromisoformat(cur["from"])
                last = last or date.fromisoformat(cur["to"])
            if not got:
                miss = _not_compared(source, system, dict(body, status="no_data", reason="no_main_metric"))
                if miss:
                    not_compared.append(miss)
        else:
            miss = _not_compared(source, system, body)
            if miss:
                not_compared.append(miss)
    if first is None and custom is not None:  # чисел нет: период ровно выбранные даты
        first, last = custom
    elif first is None:  # дат Яндекса нет: период по последнему дню окна сборщиков
        last = today - timedelta(days=3)
        first = last - timedelta(days=md.PERIODS.get(period, 28) - 1)
    if period != "start":
        try:
            idx = indexing_change(db, client_id, site, first, last)
        except Exception:  # noqa: BLE001 - сбой индексации не роняет блок; значения не пишем
            log.warning("выводы: индексация не прочитана (%s)", type(sys.exc_info()[1]).__name__)
            db.rollback()
            idx = None
        if idx is not None:
            changes.append(idx)
    try:
        health = sh.build(db, client_id)
    except Exception:  # noqa: BLE001 - без статусов источников пунктов DO-1, DO-2, DO-4 нет, изменения остаются
        log.warning("выводы: здоровье сайта не прочитано (%s)", type(sys.exc_info()[1]).__name__)
        db.rollback()
        health = {"sources": []}
    actions = _actions(changes, health, site, hide_google)
    ctx = context(db, client_id, first, last, today) if period != "start" else None
    order = {"down": 0, "up": 1, "small_base": 2, "flat": 3}
    changes.sort(key=lambda c: (order[c["trend"]], -abs(c["pct"] or 0)))
    status = "ok" if changes else "no_data"
    failed = any(m["status"] == "error" for m in not_compared)
    # все пункты каталога (их мало): экран показывает до трех по выбранной системе и считает остаток сам
    out = {"period": period, "caption": PERIOD_CAPTION[period], "rules_version": RULES_VERSION,
            "generated_at": now().isoformat(), "status": status, "changes": changes,
            "not_compared": not_compared, "context": ctx, "actions": actions,
            "google_hidden": hide_google, "nothing_to_do": status == "ok" and not actions and not failed}
    if custom is not None:
        out["range"] = {"from": custom[0].isoformat(), "to": custom[1].isoformat()}
    return out
