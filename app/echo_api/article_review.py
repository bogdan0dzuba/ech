"""Недельный разбор вышедших статей и обратная связь в выбор тем (Issue #721, B5.9; docs/WEEKLY-REPORT.md, раздел 12).

Что делает. Раз в неделю, вместе с недельным отчетом, по каждой вышедшей статье собирает уже сохраненные числа, отдает
их правилам улучшения (article_opportunities.decide) и хранит вывод частью отчета: что изменилось и что менять. Те же
входы получает карточка статьи (article_card). Выводы по группам тем возвращаются в стратегию (topic_feedback): группа,
статьи которой приводят людей из поиска, поднимается, группа, чьи статьи три месяца никого не привели, опускается.
Где Метрика вывода не дала (она скрывает страницы с малым числом людей), группу судят по Яндексу (_yandex_groups).
Страницы, которые были на сайте до нас, тоже дают вывод (page_feedback), но только в плюс.

Откуда числа (сервисы не вызываются, все прочитали суточные сборщики):
- Яндекс: article_search_day и yandex_qa_day, только окончательные дни (article_results.final_days: порог сервер
  меряет сам). Его окна кончаются последним окончательным днем, не раньше чем за YANDEX_SHIFT_MAX дней до остальных;
- Google: article_day и article_day_page (показы и клики по адресу за день, позиции там нет);
- Метрика: те же таблицы, визиты людей из поиска с началом на странице статьи и достижения выбранных целей в них;
- чтение: article_reading за четыре закрытые недели, только когда граница статьи подтверждена (BOUNDARY_CONFIRMED,
  #857);
- обновления поиска: справочник репозитория (search_updates.ranking_updates).

Правила честности (AGENTS.md, «Отчеты клиентам», решения 110, 805, 864, 869):
- сравниваются два соседних окна по WINDOW_DAYS дней; статья, вышедшая внутри прежнего окна, с ним не сравнивается;
- нет хотя бы одного дня окна: у источника «нет данных», а не неполная сумма и не ноль;
- вывод это наблюдение, а не доказанный эффект статьи: контрольной группы нет;
- достижения целей это не визиты с целью: визитов с целью Метрика по дням не отдает, поэтому они известны, только когда
  достижений ноль (тогда и визитов с целью ноль);
- цель считается проверенной, только если за то же окно она сработала на сайте хотя бы раз;
- Google отдельно: числа и выводы по ним лежат в части `article_review_google` (поддержка их не видит, отключение Google
  их стирает), общая часть Google не читает;
- в частях отчета только id публикаций, числа и тексты правил: названий, адресов и запросов нет;
- в причинах темы стратегии чисел нет, только вывод, источник и даты: стирать при отключении Яндекса нечего.
Клиенты изолированы по client_id в каждом запросе."""
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import article_contribution as ac
from echo_api import article_days as ad
from echo_api import article_opportunities as ao
from echo_api import (
    article_reading,
    article_results,
    article_traits,
    page_address,
    search_updates,
    service_topics,
    site_pages,
    topic_groups,
)
from echo_api import connections as conns
from echo_api import site_health as sh
from echo_api import strategy as st
from echo_api import yandex_api as ya
from echo_api.models import (
    Article,
    ArticleDay,
    ArticleSearchDay,
    ArticleWindowPage,
    Publication,
    Site,
    StrategyTopicSet,
    YandexQaDay,
)

WINDOW_DAYS = 28  # длина окна сравнения; два соседних окна
YANDEX_SHIFT_MAX = article_results.QA_SHIFT_MAX  # на столько дней раньше могут кончаться окна Яндекса
READING_WEEKS = 4  # закрытых недель чтения, столько же дней, сколько в окне
MAX_ITEMS = 50  # статей в части отчета: сначала те, где есть что делать, затем с большими визитами
MAX_TOPIC_SETS = 40  # последних наборов тем сайта, по которым статья узнает свою группу и намерение
GENERAL = ("yandex", "metrika", "reading")
GOOGLE = ("google",)

# обратная связь в выбор тем; пороги предварительные, выбраны до реальных чисел (как у правил улучшения)
FEEDBACK_DAYS = 90
FEEDBACK_VISITS = 10  # визитов из поиска на статьи группы за окно, и с целями тоже: меньше это случайность
FEEDBACK_OLD_DAYS = 90  # статья старше этого была в поиске все окно
FEEDBACK_MIN_ARTICLES = 3  # столько старых статей без визитов, чтобы судить о группе, а не об одной статье
FEEDBACK_SITE_VISITS = 50  # визитов из поиска на весь сайт за окно: меньше, и дело не в группе тем, а в сайте
LEADS_POINTS, VISITS_POINTS, SILENT_POINTS = 1.0, 0.5, -1.0
# отметка автору набора тем (found_pages): ниже, чем у вывода о группе, потому что это подсказка, какие страницы к
# темам привязать, а прибавку к баллу дает сумма по группе
FOUND_VISITS = 3
# вывод о видах статей (works): страницу, куда за окно пришло меньше стольких человек, Метрика не называет. Статья,
# которую она назвала из-за рекламы, а из поиска пришло меньше, считается так же: порог у всех статей один
WORKS_VISITS = 10

_ORDER = {"technical": 0, "recommendation": 1, "observe": 2, "keep": 3, "no_data": 4, "out_of_scope": 5}


def windows(last: date) -> tuple[tuple[date, date], tuple[date, date]]:
    """(прежнее окно, нынешнее окно) по WINDOW_DAYS дней, оба края включены; нынешнее кончается днем last."""
    first = last - timedelta(days=WINDOW_DAYS - 1)
    return (first - timedelta(days=WINDOW_DAYS), first - timedelta(days=1)), (first, last)


def _whole(view: dict, source: str) -> dict:
    """Блок источника за диапазон, только если он посчитан до последнего запрошенного дня: диапазон, обрезанный по
    последний окончательный день, это другой, более короткий диапазон."""
    block = view.get(source)
    if block is None:
        return {"status": "no_data", "reason": view.get("reason")}
    if view.get("data_to") is not None:
        return {"status": "no_data", "reason": "range_not_final"}
    return block


class Inputs:
    """Сохраненные числа всех вышедших статей клиента за окна, которые кончаются днем last; читаются один раз."""

    def __init__(self, db: Session, client_id, last: date, today: date, sources: tuple):
        self.db, self.client_id, self.last, self.today, self.sources = db, client_id, last, today, sources
        self.site = db.scalar(select(Site).where(Site.client_id == client_id))
        self.pages = {pid: (url, day) for pid, url, day in article_results.site_pages(db, client_id)}
        self.before, self.after = windows(last)
        listed = [(pid, url, day) for pid, (url, day) in self.pages.items()]
        self.shared = ac.shared_addresses(listed, last)  # числа по адресу у другой статьи: у этой их нет, а не ноль
        # справочник обновлений читается с диска: один раз на систему, а не на каждую статью
        since = self.before[0] - timedelta(days=YANDEX_SHIFT_MAX)
        self.updates = {s: search_updates.ranking_updates(s, since, last, today) for s in ao.SYSTEMS if s in sources}
        self.topics = topics_by_publication(db, client_id, self.site) if "metrika" in sources else {}
        if "yandex" in sources:
            self._load_yandex()
        if "google" in sources or "metrika" in sources:
            self._load_days()
        if "reading" in sources:
            self._load_reading()

    # ---------- чтение ----------

    def _load_yandex(self) -> None:
        self.final = article_results.final_days(self.db, self.client_id)
        self.host = sh.norm_subject(sh.subject_of("search", self.site) or "") if self.site is not None else ""
        self.qa, self.shown, self.yandex_windows = {}, {}, None
        # отключенный Яндекс строк не стирает, но судить по ним уже нельзя: экран их тоже не показывает
        link = conns.get(self.db, self.client_id)
        if self.final is None or not self.host or link is None or link.status != "active":
            return
        span = (self.before[0] - timedelta(days=YANDEX_SHIFT_MAX), self.last)
        self.qa = {r.day: r for r in self.db.scalars(select(YandexQaDay).where(
            YandexQaDay.client_id == self.client_id, YandexQaDay.day.between(*span)))
            if r.read_age >= self.final and sh.norm_subject(r.subject or "") == self.host}
        for r in self.db.scalars(select(ArticleSearchDay).where(
                ArticleSearchDay.client_id == self.client_id, ArticleSearchDay.day.between(*span))):
            if sh.norm_subject(r.subject or "") == self.host:
                self.shown.setdefault(r.publication_id, {})[r.day] = r
        # день Яндекса окончателен позже дня Метрики: окна Яндекса кончаются последним окончательным днем
        if self.qa and max(self.qa) >= self.last - timedelta(days=YANDEX_SHIFT_MAX):
            self.yandex_windows = windows(max(self.qa))

    def _load_days(self) -> None:
        hide = "google" not in self.sources
        self.day_blocks, self.day_rows = {}, {}
        for name, span in (("before", self.before), ("after", self.after)):
            if name == "before" and hide:
                continue  # целевые действия правила берут за одно окно
            view = ad.view(self.db, self.client_id, *span, hide_google=hide)
            self.day_blocks[name] = {s: _whole(view, s) for s in ac.SOURCES}
            self.day_rows[name] = {(r.source, r.publication_id): r
                                   for r in ad._page_sums(self.db, self.client_id, *span)}

    def _load_reading(self) -> None:
        self.reading_ready = article_reading.BOUNDARY_CONFIRMED and self.site is not None
        if not self.reading_ready:
            return
        monday = article_reading.week_monday(self.last)
        if monday + timedelta(days=6) > self.last:
            monday -= timedelta(days=7)  # только закрытые недели
        self.weeks = [monday - timedelta(days=7 * n) for n in range(READING_WEEKS - 1, -1, -1)]
        self.week_rows, self.week_pages = article_reading._load(self.db, self.client_id, self.weeks)
        self.hosted = article_reading.hosted_hosts(self.db, self.client_id)

    # ---------- одна статья ----------

    def _yandex(self, pid) -> ao.Search:
        if not self.qa:
            return ao.Search("yandex", None, None, reason="not_collected")
        rows = self.shown.get(pid)
        if not rows or pid in self.shared:
            return ao.Search("yandex", None, None, reason="not_in_collection")
        if self.yandex_windows is None:
            return ao.Search("yandex", None, None, reason="window_incomplete")
        first, second = self.yandex_windows
        published = self.pages[pid][1]
        if published > second[0]:
            return ao.Search("yandex", None, None, reason="window_missing")

        def one(span) -> tuple[ao.Window, int | None]:
            days = [span[0] + timedelta(days=i) for i in range(WINDOW_DAYS)]
            mine = [rows[d] for d in days if d in rows]
            shows = sum(r.impressions for r in mine)
            seen = [r for r in mine if r.impressions > 0]
            position = None
            if seen and all(r.position is not None for r in seen):
                position = max(1.0, round(sum(r.impressions * r.position for r in seen) / shows, 2))
            whole = all(d in self.qa and d in rows for d in days)
            total = [self.qa[d].clicks if d in self.qa else None for d in days]
            seg = ao.Segment("all", shows, sum(r.clicks for r in mine), position)
            return ao.Window(*span, whole, (seg,)), None if None in total else sum(total)

        after, site_after = one(second)
        shows = self.site_shows(second)
        if published > first[0]:  # сравнивать не с чем, но последнее окно целое: «не показывают» и «не открывают»
            return ao.Search("yandex", None, after, reason="window_missing", site_shows_after=shows)
        before, site_before = one(first)
        return ao.Search("yandex", before, after, site_before, site_after, self.updates["yandex"],
                         site_shows_after=shows)

    def site_shows(self, span) -> int | None:
        """Показы всего сайта в Яндексе за дни span; день без окончательного числа: None, а не меньшая сумма."""
        days = [self.qa.get(span[0] + timedelta(days=i)) for i in range((span[1] - span[0]).days + 1)]
        values = [d.impressions for d in days if d is not None and d.impressions is not None]
        return sum(values) if len(values) == len(days) else None

    def _google(self, pid) -> ao.Search:
        blocks = [self.day_blocks[w]["google_search"] for w in ("before", "after")]
        bad = next((b for b in blocks if b["status"] != "ok"), None)
        if bad is not None:
            reason = {"days_missing": "window_incomplete", "range_not_final": "window_incomplete",
                      "error": "window_incomplete", "no_articles": "window_missing"}.get(bad["reason"], "not_collected")
            return ao.Search("google", None, None, reason=reason)
        if pid in self.shared or not ac.in_property(self.site.gsc_site_url if self.site else None, self.pages[pid][0]):
            return ao.Search("google", None, None, reason="not_in_collection")
        if self.pages[pid][1] > self.before[0]:
            return ao.Search("google", None, None, reason="window_missing")

        def one(name, span) -> ao.Window:
            row = self.day_rows[name].get(("google_search", pid))
            seg = ao.Segment("all", row.impressions if row else 0, row.clicks if row else 0, None)
            return ao.Window(*span, True, (seg,))

        return ao.Search("google", one("before", self.before), one("after", self.after), blocks[0]["site"]["clicks"],
                         blocks[1]["site"]["clicks"], self.updates["google"])

    def _goals(self, pid) -> ao.Goals | None:
        block = self.day_blocks["after"]["metrika"]
        if block["status"] != "ok" or pid in self.shared or any((block.get("unnamed") or {}).values()):
            return None  # часть визитов без названной страницы: «не меньше N» правилам не годится (Issue #1926)
        row = self.day_rows["after"].get(("metrika", pid))
        leads = None if block["site"]["leads"] is None else (row.leads if row else 0)
        return ao.Goals(entries=row.visits if row else 0, goal_visits=0 if leads == 0 else None, goal_reaches=leads,
                        goal_checked=bool(block["site"]["leads"]))

    def _reading(self, pid) -> ao.Reading | None:
        if not self.reading_ready:
            return None
        url, published = self.pages[pid]
        counter = str(self.site.metrika_counter_id or "")
        hosted = ya.host_of(url) in self.hosted
        items = [article_reading._week_item(w, published, self.week_rows.get(w), self.week_pages.get((w, pid)), counter,
                                            hosted, pid in self.shared)
                 for w in self.weeks if w >= article_reading.week_monday(published)]
        win = article_reading.window(items)
        if win["views"] is None:
            return None
        return ao.Reading(win["views"], win["full_scroll"], win["full_read"], win["seconds"],
                          complete=win["complete"] and len(items) == READING_WEEKS,
                          markup_changed=bool(win["other_series"]) or any(i["state"] == "markup_changed"
                                                                          for i in items))

    def article(self, pid, age_days: int | None = None) -> ao.ArticleInput:
        """Входы правил по одной статье. Статья, вышедшая после начала прежнего окна, с ним не сравнивается."""
        published = self.pages[pid][1]
        search = [make(pid) for system, make in (("yandex", self._yandex), ("google", self._google))
                  if system in self.sources]
        return ao.ArticleInput(
            subject=str(pid), age_days=(self.last - published).days if age_days is None else age_days,
            purpose=(self.topics.get(pid) or {}).get("intent"), search=tuple(search),
            goals=self._goals(pid) if "metrika" in self.sources else None,
            reading=self._reading(pid) if "reading" in self.sources else None)


def judge(inp: ao.ArticleInput) -> dict:
    """Вывод правил и поле inputs: numbers, если правила видели хоть одно годное число статьи, иначе age_only (только
    возраст). Оговорка «по другой системе нет данных» снимается, когда вторую систему сюда не подавали: она в своей
    части или скрыта, а не отсутствует."""
    card = ao.decide(inp)
    seen = card["signals"] or {"search": [], "goals": {"entries_from_search": None}, "reading": {"state": "no_data"}}
    numbers = (card["situation"] in ("not_shown", "shown_not_opened")  # вывод по одному последнему окну
               or any(s["state"] == "ok" for s in seen["search"]) or seen["goals"]["entries_from_search"] is not None
               or seen["reading"]["state"] == "ok")
    if len(inp.search) < len(ao.SYSTEMS):
        card["limitations"] = [x for x in card["limitations"] if x["code"] != "other_system_no_data"]
    return dict(card, inputs="numbers" if numbers else "age_only")


def for_card(db: Session, client_id, pid, age_days: int | None, today: date, hide_google: bool) -> dict | None:
    """Вывод правил для карточки статьи по последним окончательным дням или None: статья не в сборе чисел. inputs:
    numbers (правила видели числа) или age_only (только возраст)."""
    got = Inputs(db, client_id, today - timedelta(days=ac.LAG_DAYS), today,
                 GENERAL if hide_google else GENERAL + GOOGLE)
    if pid not in got.pages:
        return None
    return judge(got.article(pid, age_days))


# ---------- части недельного отчета ----------

def collected(db: Session, client_id, end: date) -> bool:
    """Можно ли собирать неделю, которая кончается днем end, по вкладу статей. Дни статей читаются позже чисел сайта в
    том же суточном запуске: без этой проверки неделя собралась бы между ними и навсегда осталась бы без вклада. Ждем
    только открытый источник, дни которого для нынешнего сайта или счетчика уже собирались: каждый день недели прочитан
    с нынешним набором статей (снятая или новая статья требует перечитать дни)."""
    pages = article_results.site_pages(db, client_id)
    win = ac.pages_in(pages, end)
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    if not win or site is None:
        return True
    first = max(end - timedelta(days=6), min(p[2] for p in win))
    open_sources = {}
    if ac._metrika_gate(site, conns.get(db, client_id)) is None:
        open_sources["metrika"] = str(site.metrika_counter_id or "")
    if sh.gsc_closed(site, conns.get(db, client_id, provider=conns.GOOGLE)) is None:
        open_sources["google_search"] = site.gsc_site_url
    for source, subject in open_sources.items():
        mine = (ArticleDay.client_id == client_id, ArticleDay.source == source, ArticleDay.subject == subject[:300],
                ArticleDay.fetched_at.is_not(None))
        if not db.scalar(select(func.count()).select_from(ArticleDay).where(*mine)):
            continue
        have = dict(db.execute(select(ArticleDay.day, ArticleDay.pages_fp).where(
            *mine, ArticleDay.day.between(first, end))).all())
        days = [first + timedelta(days=i) for i in range((end - first).days + 1)]
        if any(have.get(d) != ac.fingerprint(ac.pages_in(pages, d), source) for d in days):
            return False
    return True


def _born(db: Session, client_id, pids) -> dict:
    """{id публикации: день выхода по Москве}, как «вышло за неделю» в части articles и дни Метрики."""
    return {pid: sh._aware(at).astimezone(sh.MSK).date() for pid, at in db.execute(
        select(Publication.id, Publication.published_at).where(Publication.client_id == client_id,
                                                               Publication.id.in_(list(pids))))}


def _at_least(changes: dict, cur: dict, prev: dict) -> None:
    """Метрика назвала не все страницы одной из недель (unnamed): сравнения нет. Неполна эта неделя: число «не меньше»,
    неполна только прошлая: число этой точное, а прошлого нет."""
    for key, item in changes.items():
        now_hidden, was_hidden = (bool((b.get("unnamed") or {}).get(key)) for b in (cur, prev))
        if now_hidden or was_hidden:
            item.update(before=None, delta=None, pct=None, reason="pages_unnamed" if now_hidden else "no_data_previous")


def contribution(ctx, change, google: bool = False) -> dict:
    """Вклад наших статей за неделю отчета и за прошлую неделю одним источником: Метрика (визиты из поиска, начавшиеся
    на статье, и достижения выбранных целей) или Google (показы и клики по адресам статей). change: правило сравнения
    отчета. Прошлой недели нет (дни не собраны): сравнения нет, число недели остается. Первые статьи вышли на прошлой
    неделе или позже: сравнения тоже нет (articles_started), иначе неполная неделя дала бы ложный рост. В прошлую неделю
    или в неделю отчета вышла еще одна статья: числа обеих недель есть, процента нет (articles_added). from и to: дни,
    за которые посчитаны число, итог сайта и доля (неделя выхода первой статьи начинается с дня выхода)."""
    source, keys = ("google_search", ("impressions", "clicks")) if google else ("metrika", ("visits", "leads"))

    cur = _whole(ad.view(ctx.db, ctx.client_id, ctx.week, ctx.end, hide_google=not google), source)
    out = {"source": ac.ORIGIN[source], "status": cur["status"], "reason": cur["reason"], "from": None, "to": None,
           "values": None, "site": None, "share": None, "previous": None, "changes": None}
    if cur["status"] != "ok":
        out["status"] = "no_data"
        return out
    view = ad.view(ctx.db, ctx.client_id, ctx.prev_start, ctx.prev_end, hide_google=not google)
    prev = _whole(view, source)
    started = view["reason"] == "no_articles" or view["data_from"] is not None
    before = prev["values"] if prev["status"] == "ok" and not started else None
    out.update(values=cur["values"], site=cur["site"], share=cur["share"], previous=before,
               changes={k: change(k, cur["values"][k], (before or {}).get(k)) for k in keys},
               **{"from": cur["from"], "to": cur["to"]})
    if started:
        for item in out["changes"].values():
            item["reason"] = "articles_started" if item["now"] is not None else item["reason"]
    elif before is not None:
        known = [pid for pid, _url, _day in article_results.site_pages(ctx.db, ctx.client_id)]
        if any(ctx.prev_start < day <= ctx.end for day in _born(ctx.db, ctx.client_id, known).values()):
            for item in out["changes"].values():
                if item["pct"] is not None:
                    item.update(pct=None, reason="articles_added")
    _at_least(out["changes"], cur, prev)
    out["unnamed"] = cur.get("unnamed")
    if cur.get("leads_reason"):
        out["leads_reason"] = cur["leads_reason"]
    return out


def part(ctx, change, google: bool = False) -> dict:
    """Часть отчета `article_review` (Яндекс, Метрика, чтение) или `article_review_google`: вывод правил по каждой
    статье, вышедшей до конца недели, и ее визиты за неделю и прошлую неделю."""
    got = Inputs(ctx.db, ctx.client_id, ctx.end, ctx.today, GOOGLE if google else GENERAL)
    born = _born(ctx.db, ctx.client_id, got.pages)
    pids = [pid for pid in got.pages if born[pid] <= ctx.end]

    def dates(pair) -> dict:
        return {name: [d.isoformat() for d in span] for name, span in zip(("before", "after"), pair, strict=True)}

    body = {"week": {"from": ctx.week.isoformat(), "to": ctx.end.isoformat()},
            "windows": dates((got.before, got.after)),
            "rules_version": ao.RULES_VERSION, "articles": len(pids), "counts": {}, "items": [], "no_control": True}
    if google:
        body["contribution"] = contribution(ctx, change, google=True)
    elif got.yandex_windows is not None:
        body["yandex_windows"] = dates(got.yandex_windows)
    if not pids:
        return {"status": "no_data", "body": dict(body, reason="no_articles")}
    source, keys = ("google_search", ("impressions", "clicks")) if google else ("metrika", ("visits", "leads"))
    weeks = []
    for span in ((ctx.week, ctx.end), (ctx.prev_start, ctx.prev_end)):
        block = _whole(ad.view(ctx.db, ctx.client_id, *span, hide_google=not google), source)
        weeks.append((span, block, {r.publication_id: r for r in ad._page_sums(ctx.db, ctx.client_id, *span)
                                    if r.source == source}))

    def counted(pid) -> bool:
        return pid not in got.shared and (not google or ac.in_property(
            got.site.gsc_site_url if got.site else None, got.pages[pid][0]))

    def numbers(pid, week) -> dict | None:
        _span, block, rows = week
        if block["status"] != "ok" or not counted(pid):
            return None  # дни не собраны или числа по адресу не у этой статьи: не ноль
        row = rows.get(pid)
        rest = block.get("unnamed") or {}
        return {k: None if block["site"][k] is None else ac.known(getattr(row, k) if row else 0, rest.get(k))
                for k in keys}

    items = []
    for pid in pids:
        inp = got.article(pid)
        card = judge(inp)
        # прошлая неделя только у статьи, которая была на сайте все ее дни: иначе ложный рост
        now_v, was = numbers(pid, weeks[0]), numbers(pid, weeks[1]) if born[pid] <= ctx.prev_start else None
        moved = None if now_v is None else {k: change(k, now_v[k], (was or {}).get(k)) for k in keys}
        _at_least(moved or {}, weeks[0][1], weeks[1][1])
        items.append({
            "publication_id": str(pid), "published_on": born[pid].isoformat(), "age_days": inp.age_days,
            "week": now_v, "previous_week": was,
            "changes": moved,
            **{k: card[k] for k in ("inputs", "status", "status_text", "situation", "reason", "action", "competing",
                                    "basis", "limitations")}})
    for item in items:
        body["counts"][item["status"]] = body["counts"].get(item["status"], 0) + 1
    items.sort(key=lambda i: (_ORDER[i["status"]], -((i["week"] or {}).get(keys[0]) or 0), i["publication_id"]))
    body["items"] = items[:MAX_ITEMS]
    known = any(i["inputs"] == "numbers" or i["week"] is not None for i in items)
    if not known:
        body["reason"] = "no_numbers"
    return {"status": "ok" if known else "no_data", "body": body}


# ---------- обратная связь в выбор тем ----------

def topics_by_slug(db: Session, client_id, site: Site) -> dict:
    """{slug: {"cluster", "intent", "asset", "query"}, у страницы услуги еще "service"}: темы всех недавних наборов
    этого сайта, новые наборы первыми. Выгрузка дает автору slug из запроса темы (generation_input.translit), поэтому
    по нему статья узнает свою тему и после смены набора.
    Группа названа именем из новейшего набора (topic_groups): по нему балл темы находит вывод о прежних статьях."""
    from echo_api.generation_input import translit  # модули ссылаются друг на друга

    stored = db.scalars(select(StrategyTopicSet.topics).where(
        StrategyTopicSet.client_id == client_id, StrategyTopicSet.site_id == site.id)
        .order_by(StrategyTopicSet.imported_at.desc(), StrategyTopicSet.id.desc()).limit(MAX_TOPIC_SETS))
    sets = [[t for t in topics or [] if isinstance(t, dict)] for topics in stored]
    names = [[t.get("cluster") for t in rows] for rows in sets]
    groups = topic_groups.Groups(names[0] if names else (), names[1:])
    by_slug: dict[str, dict] = {}
    for t in (t for rows in sets for t in sorted(rows, key=st.service_first)):  # дубль в наборе: как решил план
        slug = translit(t["query"]) if isinstance(t.get("query"), str) else ""
        if slug and slug not in by_slug:
            by_slug[slug] = {"cluster": groups.now(t.get("cluster")), "intent": t.get("intent"),
                             "asset": t.get("asset"), "query": t["query"],
                             **({"service": t["service"]} if t.get("service") else {})}
    return by_slug


def topics_by_publication(db: Session, client_id, site: Site | None) -> dict:
    """{id публикации: {"cluster", "intent", "asset"}} вышедших статей (topics_by_slug). Статья без темы не попадает."""
    if site is None:
        return {}
    by_slug = topics_by_slug(db, client_id, site)
    rows = db.execute(select(Publication.id, Article.slug).join(Article, Article.id == Publication.article_id).where(
        Publication.client_id == client_id, Publication.channel == "site", Publication.status == "published"))
    return {pid: by_slug[slug] for pid, slug in rows if slug in by_slug}


def _yandex_groups(db: Session, client_id, today: date, topics: dict) -> dict | None:
    """Что показы и клики Яндекса говорят о группах тем за последние WINDOW_DAYS окончательных дней: {"from", "to",
    "alive": группы, которые открывают или много показывают, "clusters": выводы того же вида, что topic_feedback} или
    None, если хотя бы одного дня окна нет.
    Выводы: visits (открывают, на одну статью не меньше среднего) и silent (статей старше FEEDBACK_OLD_DAYS дней не
    меньше FEEDBACK_MIN_ARTICLES, а показа нет ни у одной статьи группы, хотя сайт в целом Яндекс показывает). Среднее
    и возраст считаются по статьям, которые были на сайте и участвовали в чтении каждый день окна; любой показ
    остальных статей группы, молодых и с пропуском дня, silent снимает."""
    got = Inputs(db, client_id, today - timedelta(days=ac.LAG_DAYS), today, ("yandex",))
    if got.yandex_windows is None:
        return None
    first, last = got.yandex_windows[1]
    days = [first + timedelta(days=i) for i in range(WINDOW_DAYS)]
    if any(d not in got.qa for d in days):
        return None
    groups: dict[str, dict] = {}
    for pid, (_url, published) in got.pages.items():
        key = st.topic_key((topics.get(pid) or {}).get("cluster") or "")
        if not key:
            continue
        rows = got.shown.get(pid) or {}
        g = groups.setdefault(key, {"articles": 0, "clicks": 0, "old": 0, "any_shows": 0, "any_clicks": 0})
        g["any_shows"] += sum(rows[d].impressions for d in days if d in rows)
        g["any_clicks"] += sum(rows[d].clicks for d in days if d in rows)
        if published > first or pid in got.shared or any(d not in rows for d in days):
            continue
        g["articles"] += 1
        g["clicks"] += sum(rows[d].clicks for d in days)
        g["old"] += (last - published).days >= FEEDBACK_OLD_DAYS
    total = {k: sum(g[k] for g in groups.values()) for k in ("articles", "clicks")}
    site_shows = got.site_shows((first, last))
    period = "Яндекс Вебмастер, %s-%s" % (first.strftime("%d.%m.%Y"), last.strftime("%d.%m.%Y"))
    clusters = {}
    for key, g in groups.items():
        if g["clicks"] >= FEEDBACK_VISITS and g["clicks"] * total["articles"] >= total["clicks"] * g["articles"]:
            found = ("visits", VISITS_POINTS, "вышедшие статьи этой группы уже открывают из Яндекса (%s)" % period)
        elif g["old"] >= FEEDBACK_MIN_ARTICLES and not g["any_shows"] and not g["any_clicks"] and \
                (site_shows or 0) >= ao.SITE_SHOWS_MIN:
            found = ("silent", SILENT_POINTS, "вышедшие статьи этой группы Яндекс за четыре недели ни разу не показал, "
                                              "хотя сайт показывает (%s): тема ниже в очереди" % period)
        else:
            continue
        clusters[key] = dict(zip(("verdict", "points", "reason"), found, strict=True))
    return {"from": first.isoformat(), "to": last.isoformat(), "clusters": clusters,
            "alive": {key for key, g in groups.items() if g["any_clicks"] or
                      ao.rarely_opened(g["any_clicks"], g["any_shows"])}}


def topic_feedback(db: Session, client_id, today: date) -> dict:
    """Что вышедшие статьи говорят о группах тем: визиты из поиска по Метрике (_visit_groups), а где она вывода не дала,
    показы и клики Яндекса (_yandex_groups). Метрика видит людей из любого поиска, Яндекс только своих, поэтому:
    - «никого не привели» по Метрике не ставится группе, которую Яндекс открывают или много показывает;
    - «не показывает» по Яндексу ставится, только если и Метрика полным сбором не видела на статьях группы никого из
      поиска. Метрики нет или она скрыла часть страниц: группа могла жить на Google, балл не меняется."""
    topics = topics_by_publication(db, client_id, db.scalar(select(Site).where(Site.client_id == client_id)))
    out, unvisited = _visit_groups(db, client_id, today, topics)
    seen = _yandex_groups(db, client_id, today, topics)
    if seen is None:
        return out
    if out["status"] != "ok":
        out.update(status="ok", reason=None, **{"from": seen["from"], "to": seen["to"]})
    clusters = {k: c for k, c in out["clusters"].items() if c["verdict"] != "silent" or k not in seen["alive"]}
    for key, found in seen["clusters"].items():
        if key not in clusters and (found["verdict"] != "silent" or key in unvisited):
            clusters[key] = found
    return dict(out, clusters=clusters)


def _visit_groups(db: Session, client_id, today: date, topics: dict) -> tuple[dict, set]:
    """(ответ topic_feedback по одной Метрике, группы, у которых не меньше FEEDBACK_MIN_ARTICLES старых статей и точно
    ни одного визита). Что вышедшие статьи говорят о группах тем за FEEDBACK_DAYS дней:
    {"status", "reason", "from", "to", "clusters":
    {ключ группы: {"verdict", "points", "reason"}}}. verdict: leads (статьи группы привели людей из поиска, и цели на
    сайте сработали), visits (привели людей), silent (не меньше FEEDBACK_MIN_ARTICLES статей старше FEEDBACK_OLD_DAYS
    дней, ни одного визита, а сайт в целом люди из поиска находят). Статья считается молчащей, только если счетчик за
    это время видел хоть один визит на какую-нибудь статью того же адреса: иначе счетчика там может не быть вовсе.
    Группа поднимается, только если на одну ее статью приходится не меньше визитов (заявок), чем в среднем по всем
    группам: иначе выше стояла бы группа, где статей просто больше, и следующие статьи снова шли бы в нее. Ниже
    среднего: below, балл не меняется. Сравниваем за день жизни статьи в окне, иначе новая группа проигрывала бы
    возрастом. Статьи на адресе, где счетчик визитов не видел, в среднее не входят.
    Числа из одного отчета за все дни (снимок вклада статей): за день Метрика почти ни одной страницы не называет
    (меньше 10 человек за срок отчета), и сумма дней была бы почти пуста. Группа без вывода не попадает."""
    out = {"status": "no_data", "reason": None, "from": None, "to": None, "clusters": {}}
    view = ac.view(db, client_id, str(FEEDBACK_DAYS), hide_google=True, today=today)
    block = view["metrika"] or {"status": "no_data", "reason": view["reason"]}
    if block["status"] != "ok":
        out["reason"] = block["reason"]
        return out, set()
    last = date.fromisoformat(block["to"])
    if (today - last).days > ac.LAG_DAYS + ac.FRESH_DAYS:
        out["reason"] = "stale"
        return out, set()
    out.update(status="ok", **{"from": block["from"], "to": block["to"]})
    rows = {r.publication_id: r for r in db.scalars(select(ArticleWindowPage).where(
        ArticleWindowPage.client_id == client_id, ArticleWindowPage.source == "metrika",
        ArticleWindowPage.period == str(FEEDBACK_DAYS)))}
    pages = article_results.site_pages(db, client_id)
    shared = ac.shared_addresses(pages, last)
    seen_hosts = {ya.host_of(url) for pid, url, _day in pages if pid in rows and rows[pid].visits}
    groups = {}
    for pid, url, published in pages:
        age = (last - published).days
        key = st.topic_key((topics.get(pid) or {}).get("cluster") or "")
        if not key or age < ao.MIN_AGE_DAYS or pid in shared:
            continue  # адрес занят другой статьей: «без визитов» о ней сказать нельзя
        g = groups.setdefault(key, {"days": 0, "visits": 0, "leads": 0, "old": 0})
        seen = ya.host_of(url) in seen_hosts
        g["days"] += min(age, FEEDBACK_DAYS) if seen else 0  # новая статья собрала меньше только из-за возраста
        row = rows.get(pid)
        g["visits"] += row.visits if row else 0
        g["leads"] += (row.leads or 0) if row else 0
        g["old"] += age >= FEEDBACK_OLD_DAYS and seen
    period = "Метрика, %s-%s" % tuple(date.fromisoformat(out[k]).strftime("%d.%m.%Y") for k in ("from", "to"))
    with_leads = block["site"]["leads"] is not None
    total = {k: sum(g[k] for g in groups.values()) for k in ("days", "visits", "leads")}
    # визиты без названной страницы могли быть на любой статье (Issue #1926): среднее берем с ними, а выводов «меньше
    # среднего» и «никого не привели» тогда нет
    hidden = block.get("unnamed") or {}
    for k in ("visits", "leads"):
        total[k] += hidden.get(k) or 0

    def not_below_average(g: dict, what: str) -> bool:
        return g[what] * total["days"] >= total[what] * g["days"]

    for key, g in groups.items():
        if with_leads and g["leads"] > 0 and g["visits"] >= FEEDBACK_VISITS and not_below_average(g, "leads"):
            got = ("leads", LEADS_POINTS, "вышедшие статьи этой группы приводят людей из поиска, и отмеченные цели на "
                                          "сайте срабатывают (%s)" % period)
        elif g["visits"] >= FEEDBACK_VISITS and not_below_average(g, "visits"):
            got = ("visits", VISITS_POINTS, "вышедшие статьи этой группы уже приводят людей из поиска (%s)" % period)
        elif hidden.get("visits") or block["stale"]:  # stale: статьи с тех пор сменились, молчащей могла стать не та
            continue
        elif g["visits"] >= FEEDBACK_VISITS:  # не поднимает, но важнее вывода по прежним страницам
            got = ("below", 0.0, "вышедшие статьи этой группы приводят людей из поиска, но с учетом возраста статей "
                                 "меньше, чем в среднем по всем группам (%s)" % period)
        elif g["old"] >= FEEDBACK_MIN_ARTICLES and g["visits"] == 0 and block["site"]["visits"] >= FEEDBACK_SITE_VISITS:
            got = ("silent", SILENT_POINTS, "вышедшие статьи этой группы за три месяца никого не привели из поиска, "
                                            "хотя сайт люди находят (%s): тема ниже в очереди" % period)
        else:
            continue
        out["clusters"][key] = dict(zip(("verdict", "points", "reason"), got, strict=True))
    sure = not hidden.get("visits") and not block["stale"]
    return out, {key for key, g in groups.items() if sure and not g["visits"] and g["old"] >= FEEDBACK_MIN_ARTICLES}


def works(db: Session, client_id, today: date) -> dict:
    """Какие статьи этого клиента люди чаще находят в поиске (article_traits, Метрика, окно site_pages.closed):
    {"status", "articles", "need", "more", "less"}. Сравниваются статьи, вышедшие не позже первого дня окна. "no_data":
    окна нет; "early": таких статей меньше need; "quiet": статей хватает, но людей из поиска на них мало или статьи
    одного вида, сравнивать нечего; "ok": хоть один признак сравнили, а вывод может быть и пустым. Меняется раз в месяц,
    вместе с окном. Заголовок тот, с которым статья вышла.
    Страница услуги не статья (service_topics), ее не сравниваем."""
    need = 2 * article_traits.MIN_ARTICLES
    out = {"status": "no_data", "articles": 0, "need": need, "more": [], "less": []}
    site, window = _closed(db, client_id, today)
    if window is None:
        return out
    visits = {key: n for key, n in window["rows"] if n >= WORKS_VISITS}
    hosts = {site_pages.split_key(key)[0] for key, _n in window["rows"]}
    topics = topics_by_publication(db, client_id, site)
    rows = db.execute(select(Publication.id.label("pid"), Article.id, Article.title, Article.segment, Article.slug,
                             Article.created_at).join(Article, Article.id == Publication.article_id)
                      .where(Publication.client_id == client_id, Publication.channel == "site")).all()
    named = {r.pid: (r.title, r.segment) for r in rows}
    offers = service_topics.ids(db, client_id, rows)
    services = {r.pid for r in rows if r.id in offers}
    pages = article_results.site_pages(db, client_id, limit=None)  # все: старые статьи и есть предмет сравнения
    shared = ac.shared_addresses(pages, date.fromisoformat(window["to"]))
    # страницы, которые отличаются одним параметром («/news/?ID=5»): в отчете их визиты вместе или без него
    mixed = {site_pages.page_key(url) for _pid, url, _day in pages if "?" in (page_address.url_key(url) or "")}
    old, articles = 0, []
    for pid, url, published in pages:
        key = site_pages.page_key(url)
        if published.isoformat() > window["from"] or pid in shared or pid in services or key is None or key in mixed \
                or site_pages._hidden(key):
            continue
        old += 1
        if site_pages.split_key(key)[0] not in hosts:
            continue  # на этом адресе счетчик никого из поиска не видел: может быть, его там нет
        topic, (title, segment) = topics.get(pid) or {}, named[pid]
        articles.append(((published.year, published.month), visits.get(key, 0),
                         article_traits.of(title, topic.get("intent"), topic.get("asset"), segment)))
    said = article_traits.compare(articles)
    out.update(status="early" if old < need else "quiet" if said is None else "ok", articles=old)
    return out | (said or {})


def _closed(db: Session, client_id, today: date) -> tuple[Site | None, dict | None]:
    """(сайт, окно для выводов); окна нет, если Метрика закрыта или его не собрали."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    if sh.gate("goals", site, conns.get(db, client_id)) is not None:
        return site, None
    subject = sh.subject_of("goals", site) if site is not None else None
    assert subject is not None  # без сайта и счетчика ответ дал gate
    return site, site_pages.closed(db, client_id, subject, today)


def _one_page(key: str) -> bool:
    """Ключ одной страницы: не главная (она не про одну услугу) и не скрытый адрес, под которым их несколько. С номером
    записи WordPress («/?p=5») это уже не главная."""
    return not site_pages._hidden(key) and ("?" in key or not st.is_home(key))


def _ours(db: Session, client_id) -> set:
    """Ключи наших вышедших статей, и снятых тоже: их визиты остаются в числах, а страницей «до нас» они не были."""
    return {site_pages.page_key(url) for url in db.scalars(select(Publication.url).where(
        Publication.client_id == client_id, Publication.channel == "site", Publication.url.is_not(None)))}


def found_pages(db: Session, client_id, today: date) -> list[str]:
    """Ключи страниц, которые были на сайте до нас и которые люди находят в поиске (Метрика, окно site_pages.closed):
    первой та, куда приходит больше людей. Числа дальше этой функции не идут. Меняются раз в месяц, вместе с окном."""
    _site, window = _closed(db, client_id, today)
    if window is None:
        return []
    ours = _ours(db, client_id)
    return [key for key, search in window["rows"] if search >= FOUND_VISITS and key not in ours and _one_page(key)]


def page_feedback(db: Session, client_id, topics) -> dict:
    """Что прежние страницы сайта (не наши статьи) говорят о группах тем: ответ того же вида, что topic_feedback.
    Страницы к группе привязывает набор тем (поле pages), числа за 90 дней берутся из снимка страниц входа Метрики
    (site_pages.report). Главная, адрес, под которым сложено несколько страниц, и страница, названная у разных групп,
    не считаются: их визиты нельзя отнести к одной группе.
    Вывод только в плюс. Страница без визитов ничего не говорит о теме: ее возраст неизвестен, и поиск мог ее не
    прочитать. Заявки Метрика отдает по всем визитам на страницу, не только из поиска."""
    out: dict[str, Any] = {"status": "no_data", "reason": None, "from": None, "to": None, "clusters": {}}
    groups: dict[str, set] = {}  # ключ страницы: ключи групп, которые ее назвали
    for t in topics or []:
        cluster = st.topic_key(t.get("cluster") or "")
        for url in t.get("pages") or []:
            key = site_pages.page_key(url)
            if cluster and key and _one_page(key):
                groups.setdefault(key, set()).add(cluster)
    if not groups:
        out["reason"] = "no_page_links"
        return out
    report = site_pages.report(db, client_id, str(FEEDBACK_DAYS))
    if report["status"] != "ok":
        out["reason"] = report["reason"] or report["status"]
        return out
    out.update(status="ok", **report["range"])
    ours = _ours(db, client_id)
    sums: dict[str, list[int]] = {}
    for row in report["rows"]:
        mine = groups.get(row["key"], ())
        if row["key"] in ours or len(mine) != 1:
            continue
        total = sums.setdefault(next(iter(mine)), [0, 0])
        total[0] += row["search"] or 0
        total[1] += row["leads"] or 0
    period = "Метрика, %s-%s" % tuple(date.fromisoformat(out[k]).strftime("%d.%m.%Y") for k in ("from", "to"))
    for key, (visits, leads) in sums.items():
        if visits < FEEDBACK_VISITS:
            continue
        if leads:
            got = ("leads", LEADS_POINTS, "прежние страницы сайта этой группы приводят людей из поиска, и отмеченные "
                                          "цели на них срабатывают, считая все источники (%s)" % period)
        else:
            got = ("visits", VISITS_POINTS, "прежние страницы сайта этой группы уже приводят людей из поиска "
                                            "(%s)" % period)
        out["clusters"][key] = dict(zip(("verdict", "points", "reason"), got, strict=True))
    return out
