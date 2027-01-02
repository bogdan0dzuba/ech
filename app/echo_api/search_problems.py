"""Причины, по которым страницы сайта не попадают в поиск Google и Яндекса: одна память на оба поиска и нашу проверку и
сообщение команде о новой причине (Issue #355, #973, #1768).

Писем «новая причина, по которой страницы не индексируются» и сводного отчета об индексировании Search Console API не
отдает. Те же причины собираем сами и раньше письма:
- Google: состояние каждого адреса карты сайта (page_watch, URL Inspection). Пишет google_step в той же транзакции,
  что и итог прохода;
- Яндекс: снимок Вебмастера (wm_snapshot), который сборщик и так обновляет раз в сутки: проблемы сайта (diagnostics) и
  страницы, исключенные из поиска, с причиной (events). Пишет yandex_step, новых запросов к Яндексу нет;
- наша проверка: порция страниц карты сайта раз в сутки (page_check). Она видит поломку раньше обоих поисков.

Строка search_problem это причина, а не страница. Закрывается, только когда данные доказывают, что ее больше нет:
все адреса проверены за последние дни (Google) или снимок свежий и полный (Яндекс). Молчание сервиса ничего не
закрывает. Вернулась позже RETURN: новая причина.

run раз в сутки последним шагом token_health шлет команде одно сообщение на причину; снова, только если страниц стало
вдвое больше и хотя бы на GROWTH_MIN (у Google от первого числа по всей карте: пока карта проверена не вся, число
растет само; у нашей проверки от числа прошлого прохода: она дочитывает карту по частям). Причину Google, о которой уже
сказала наша проверка, вторым сообщением не повторяем, если страниц не стало заметно больше (_told_by). Сообщение не
ушло: повтор в следующий проход. Причину Google называем только у своих проектов: Telegram посторонний, а данные Google
клиентов политика третьим лицам не отдает (site/lib/google-policy.mjs). По клиенту пишем, что в кабинете новая находка,
без слов Google. Вид: таблица на каждый сайт, под ней ссылка на этого клиента (слова Кати 28.12.2026).

Там же первой строкой говорим, что новые статьи остановлены, потому что Google не берет последние (page_watch_recent):
один раз на остановку, у клиента без причины.
"""
import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from echo_api import (
    alert_sites,
    alerts,
    client_overview,
    domain_moves,
    hidden_projects,
    page_merge,
    page_watch_recent,
    service_hold,
    tg_format,
    wm_texts,
)
from echo_api.alert_sites import site_name
from echo_api.collect_run import run_lock
from echo_api.models import Client, PageWatch, PageWatchPage, SearchProblem, Site, WmSnapshot, now
from echo_api.publishing.page_links import page_id
from echo_api.wm_details import when
from echo_api.yandex_api import host_of

log = logging.getLogger("echo_api.search_problems")

LOCK_KEY = 355_000_973
GOOGLE, YANDEX, SITE = "google", "yandex", "site"
ENGINE_NAMES = {GOOGLE: "Google", YANDEX: "Яндекс", SITE: "Наша проверка"}
FRESH = timedelta(days=3)  # снимок Вебмастера суточный; старше: не открывает и не закрывает
EVENTS_WINDOW = timedelta(days=90)  # исключения старше не показываем: сайт с тех пор мог измениться
RETURN = timedelta(days=7)  # закрытая причина вернулась раньше: та же, позже: новая
GROWTH, GROWTH_MIN = 2, 10
# страниц, которые Google не прочитал или не взял, у живого сайта всегда несколько: сообщаем с этой доли карты
WAITING = ("not_crawled", "crawled_not_indexed")
WAITING_MIN, WAITING_SHARE = 3, 10
SEVERE = ("FATAL", "CRITICAL", "POSSIBLE_PROBLEM")  # RECOMMENDATION это совет, а не проблема
# проблемы Вебмастера, которые попасть в поиск не мешают; незнакомый код показываем
NOT_ABOUT_SEARCH = frozenset({
    "DOCUMENTS_MISSING_DESCRIPTION", "DOCUMENTS_MISSING_TITLE", "DUPLICATE_CONTENT_ATTRS", "FAVICON_ERROR",
    "MAIN_MIRROR_IS_NOT_HTTPS", "NO_METRIKA_COUNTER_BINDING", "NO_METRIKA_COUNTER_CRAWL_ENABLED", "NON_WORKING_VIDEO",
    "VIDEOHOST_OFFER_FAILED", "VIDEOHOST_OFFER_IS_NEEDED", "VIDEOHOST_OFFER_NEED_PAPER"})
REMOVED = "removed:"  # код причины исключения страниц Яндексом, чтобы не спутать с кодом проблемы сайта
# страница исключена, потому что ее место заняла другая: так и задумано
BY_DESIGN = ("NOT_CANONICAL", "REDIRECT_NOTSEARCHABLE", "CLEAN_PARAMS")
PROBLEMS_IN_TABLE = 6
NO_COUNT = "-"
# что делать, коротко для таблицы; у остальных причин стоит полный текст (words)
_WAIT_VISIT = "Если сайт открывается, ждем повторного обхода. Если нет, к хостингу"
_OPEN_ROBOTS = "Открыть нужные страницы в robots.txt"
NEXT = {
    # Google
    "noindex": "Если запрет уже снят, ждем нового захода Google. Если стоит, снять его или убрать адрес из карты сайта",
    "redirect": "Поставить в карту сайта конечный адрес",
    "not_found": "Вернуть страницу, поставить переадресацию или убрать адрес из карты сайта",
    "blocked": "Проверить robots.txt и ответ сервера",
    "canonical": "Проверить канонический адрес, похожие страницы объединить",
    "not_crawled": "Ждем Google. Быстрее, если на страницу ведут ссылки с других страниц сайта",
    "crawled_not_indexed": "Переделать страницу или объединить с похожей",
    # Яндекс, сайт целиком
    "CONNECT_FAILED": _WAIT_VISIT, "MAIN_PAGE_ERROR": _WAIT_VISIT,
    "DNS_ERROR": "Проверить домен: оплачен ли и куда ведет",
    "DISALLOWED_IN_ROBOTS": _OPEN_ROBOTS, "DISALLOWED_URLS_ALERT": _OPEN_ROBOTS,
    "NO_SITEMAPS": "Добавить карту сайта и указать ее в robots.txt или Вебмастере",
    "ERRORS_IN_SITEMAPS": "Исправить карту сайта", "SLOW_AVG_RESPONSE_TIME": "Проверить скорость ответа сервера",
    "SSL_CERTIFICATE_ERROR": "Обновить сертификат сайта", "DUPLICATE_PAGES": "Объединить одинаковые страницы",
    # Яндекс, страницы
    REMOVED + "HOST_ERROR": _WAIT_VISIT, REMOVED + "HTTP_ERROR": "Нужную страницу вернуть, ненужную можно оставить",
    REMOVED + "LOW_QUALITY": "Переделать страницу или объединить с похожей",
    REMOVED + "DUPLICATE": "Объединить с похожей или сделать страницу другой",
    REMOVED + "NO_INDEX": "Если запрет уже снят, ждем повторного обхода. Если стоит на нужной странице, снять",
    REMOVED + "ROBOTS_URL_ERROR": _OPEN_ROBOTS, REMOVED + "ROBOTS_HOST_ERROR": _OPEN_ROBOTS,
}
NEXT_SITE = {
    "noindex": "Снять запрет индексации или убрать адрес из карты сайта",
    "blocked": "Открыть страницу в robots.txt, проверить ответ сервера",
    "canonical": "Исправить канонический адрес или убрать страницу из карты сайта",
    "dead_link": "Исправить ссылку или поставить переадресацию. Адреса в кабинете, «Страницы в поиске»",
    "sitemap": "Добавить карту сайта и указать ее в robots.txt",
    "unreachable": "Проверить, открывается ли сайт. Если нет, к хостингу",
}
MESSAGES_MAX = 3

GOOGLE_TEXTS = {
    "noindex": ("Страница закрыта от поиска метатегом noindex",
                "Адрес стоит в карте сайта, но на странице запрет индексации. Нужную страницу откройте, служебную "
                "уберите из карты сайта."),
    "redirect": ("Адрес из карты сайта ведет на другую страницу",
                 "В карте сайта должны стоять конечные адреса. Замените этот адрес на тот, куда он ведет."),
    "not_found": ("Страница из карты сайта не найдена (404)",
                  "Верните страницу, поставьте переадресацию на похожую или уберите адрес из карты сайта."),
    "blocked": ("Google не может открыть страницу",
                "Причина в robots.txt, закрытом доступе (401, 403) или ошибке сервера. Откройте страницу роботу "
                "Google."),
    "canonical": ("Google выбрал главным другой адрес",
                  "Google считает страницу копией другой. Проверьте канонический адрес и чем тексты отличаются."),
    "not_crawled": ("Google еще не прочитал страницу",
                    "Google не знает адреса или нашел его и отложил. Помогают ссылки на страницу с других страниц "
                    "сайта. Новая страница может ждать несколько недель."),
    "crawled_not_indexed": ("Google прочитал страницу, но в поиск не взял",
                            "Обычно страница слабая или похожа на другую: ее стоит переделать или объединить."),
}

SITE_TEXTS = {
    "noindex": GOOGLE_TEXTS["noindex"],
    "redirect": GOOGLE_TEXTS["redirect"],
    "not_found": GOOGLE_TEXTS["not_found"],
    "blocked": ("Страница закрыта в robots.txt или отвечает ошибкой",
                "Адрес стоит в карте сайта, но поисковик его не откроет. Проверьте robots.txt и ответ сервера."),
    "canonical": ("Страница называет главным другой адрес",
                  "В карте сайта стоит один адрес, а канонический на странице другой. В поиск попадет только главный: "
                  "исправьте канонический адрес или уберите страницу из карты сайта."),
    "dead_link": ("На страницах сайта есть ссылки на отсутствующие страницы",
                  "Посетитель и поисковик попадают на ошибку 404. Исправьте ссылку, верните страницу или поставьте "
                  "переадресацию на близкую по теме."),
    "sitemap": ("Карта сайта не открывается",
                "По ней поисковики узнают о новых страницах. Добавьте sitemap.xml и укажите его в robots.txt."),
    "unreachable": ("Сайт не отвечает",
                    "Два дня подряд сайт или его robots.txt не открылся. Проверьте сайт, домен, сертификат и хостинг: "
                    "пока он молчит, поисковики убирают страницы."),
}


# ---------- память о причинах ----------

def sync(db: Session, client_id, engine: str, subject: str, found: dict, gone: Callable[[str], bool],
         at: datetime) -> None:
    """found: {код: страниц или None}. gone(код): данные доказывают, что ненайденной причины больше нет."""
    db.execute(delete(SearchProblem).where(SearchProblem.client_id == client_id, SearchProblem.engine == engine,
                                           SearchProblem.subject != subject))
    rows = {r.code: r for r in db.scalars(select(SearchProblem).where(
        SearchProblem.client_id == client_id, SearchProblem.engine == engine).execution_options(
        populate_existing=True))}
    for code, pages in found.items():
        row = rows.get(code)
        if row is None:
            db.add(SearchProblem(client_id=client_id, engine=engine, code=code, subject=subject, pages=pages,
                                 first_seen=at, last_seen=at))
            continue
        if row.resolved_at is not None and at - row.resolved_at > RETURN:
            row.first_seen, row.alerted_at, row.alerted_pages = at, None, None
        row.pages, row.last_seen, row.resolved_at = pages, at, None
    for code, row in rows.items():
        if code not in found and row.resolved_at is None and gone(code):
            row.resolved_at = at
    db.flush()


def google_step(db: Session, client_id, subject: str, at: datetime, fresh: timedelta) -> None:
    """Причины Google по только что проверенным адресам. Зовет page_watch под своими блокировками, без commit."""
    pages = page_watch_recent.own_pages(db, client_id, list(db.execute(select(
        PageWatchPage.url, PageWatchPage.bucket, PageWatchPage.inspected_at).where(
        PageWatchPage.client_id == client_id))))
    known = [bucket for _, bucket, seen in pages if bucket is not None and seen is not None and seen >= at - fresh]
    counts = Counter(known)
    complete = bool(pages) and len(known) == len(pages)
    sync(db, client_id, GOOGLE, subject, {code: counts[code] for code in GOOGLE_TEXTS if counts[code]},
         lambda code: complete, at)


def yandex_step(db: Session, client_id, at: datetime) -> None:
    """Причины Яндекса по последнему снимку Вебмастера нынешнего сайта клиента (без commit)."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    host = site.webmaster_host_id if site is not None else None
    if site is None or host is None:
        db.execute(delete(SearchProblem).where(SearchProblem.client_id == client_id, SearchProblem.engine == YANDEX))
        return
    snaps = {s.kind: s for s in db.scalars(select(WmSnapshot).where(
        WmSnapshot.client_id == client_id, WmSnapshot.host_id == host, WmSnapshot.items.is_not(None),
        WmSnapshot.fetched_at >= at - FRESH))}
    found: dict[str, int | None] = {}
    unsure: set[str] = set()
    checked, events = snaps.get("diagnostics"), snaps.get("events")
    for row in (checked.items or {}).get("problems") or [] if checked is not None else []:
        if row["code"] in NOT_ABOUT_SEARCH:
            continue
        if row.get("severity") in SEVERE and row.get("state") == "PRESENT":
            found[row["code"]] = None
        elif row.get("state") not in ("PRESENT", "ABSENT"):
            unsure.add(row["code"])  # Яндекс сам не знает: не открываем и не закрываем
    if events is not None:
        found.update(_removed(db, site.id, events, at))

    def gone(code: str) -> bool:
        if code.startswith(REMOVED):
            return events is not None and not events.truncated
        return checked is not None and code not in unsure and not (checked.items or {}).get("bad_codes")

    sync(db, client_id, YANDEX, host, found, gone, at)


def last_events(db: Session, site_id, events: WmSnapshot, at: datetime) -> list[tuple[dict, str | None]]:
    """[(последнее событие страницы, причина исключения)], новые первыми. Причины нет: страница в поиске, исключена
    намеренно (ее заменила другая, убрали мы сами) или исключение старше EVENTS_WINDOW."""
    ours = page_merge.missing(db, site_id)
    seen: set[str] = set()
    out = []
    rows = [r for r in (events.items or {}).get("rows") or [] if r.get("event_date")]
    for row in sorted(rows, key=lambda r: when(r["event_date"]), reverse=True):
        key = page_id(row["url"])
        if key in seen:
            continue  # решает последнее событие страницы: могла вернуться
        seen.add(key)
        why = row.get("excluded_url_status") or "OTHER"
        bad = (row.get("event") == "REMOVED_FROM_SEARCH" and why not in BY_DESIGN and key not in ours
               and when(row["event_date"]) >= at - EVENTS_WINDOW)
        out.append((row, why if bad else None))
    return out


def _removed(db: Session, site_id, events: WmSnapshot, at: datetime) -> dict:
    """{код: страниц}, исключенных из поиска и не вернувшихся. Страницы, которые убрали мы сами, не в счет."""
    return dict(Counter(REMOVED + why for _, why in last_events(db, site_id, events, at) if why))


# ---------- показ ----------

def words(engine: str, code: str) -> tuple[str, str]:
    """Название причины и что с ней делать."""
    if engine == SITE:  # после отката в базе может лежать причина более новой версии
        return SITE_TEXTS.get(code, ("Нашли ошибку на странице сайта",
                                     "Откройте страницу и проверьте, что она работает."))
    if engine == GOOGLE:
        return GOOGLE_TEXTS[code]
    said = wm_texts.reason(code[len(REMOVED):]) if code.startswith(REMOVED) else wm_texts.problem(code)
    return said["title"], said["text"]


def _open(db: Session, client_id, site: Site | None) -> list[SearchProblem]:
    """Открытые причины нынешних сайтов Search Console и Вебмастера и нынешнего адреса сайта."""
    subject = {GOOGLE: site.gsc_site_url, YANDEX: site.webmaster_host_id,
               SITE: host_of(site.url)} if site is not None else {}
    rows = db.scalars(select(SearchProblem).where(SearchProblem.client_id == client_id,
                                                  SearchProblem.resolved_at.is_(None))).all()
    return sorted((r for r in rows if r.subject == subject.get(r.engine)),
                  key=lambda r: (r.engine, -(r.pages or 0), r.code))


def view(db: Session, client_id, site: Site | None) -> list[dict]:
    from echo_api import page_check  # модули ссылаются друг на друга

    out = []
    for r in _open(db, client_id, site):
        title, text = words(r.engine, r.code)
        dead = page_check.dead_links(db, client_id, site) if site and (r.engine, r.code) == (SITE, "dead_link") else []
        out.append({"links": dead, "engine": r.engine, "code": r.code, "title": title, "text": text, "pages": r.pages,
                    "since": r.first_seen.isoformat(), "seen": r.last_seen.isoformat()})
    return out


# ---------- сообщение команде ----------

def _grown(pages: int, was: int) -> bool:
    return pages >= was * GROWTH and pages >= was + GROWTH_MIN


def due(row: SearchProblem, total: int | None) -> bool:
    """alerted_pages пусто: сравнивать рост пока не с чем (_baseline)."""
    if row.alerted_at is not None:
        return bool(row.pages and row.alerted_pages and _grown(row.pages, row.alerted_pages))
    if row.engine == GOOGLE and row.code in WAITING:
        return (row.pages or 0) >= WAITING_MIN and (row.pages or 0) * WAITING_SHARE >= (total or 0)
    return True


# что делать со статьями, из-за которых встал выпуск: вышедшую статью блога на поддомене не переписать (импорт отказывает)
STOPPED_TODO = {
    "blog": "Это статьи блога: поставить на них ссылки с сайта, слабые снять. Переписать вышедшую статью блога нельзя",
    "both": "Те, что на сайте, улучшить. На статьи блога поставить ссылки с сайта, слабые снять: переписать их нельзя",
}


def _stopped(internal: bool, stuck: int, place: str | None) -> tuple[str, str, str]:
    """Строка об остановке выпуска по последним статьям. stuck 0: с тех пор состояния стерли или Google взял часть
    статей, числа не называем. place: где эти статьи (page_watch_recent.stuck_articles)."""
    if not internal:
        return "Новые статьи остановлены", NO_COUNT, "Причину видит в кабинете тот, кто ведет сайт"
    return ("Новые статьи остановлены: Google не взял больше половины из %d последних" % page_watch_recent.ARTICLES,
            str(stuck) if stuck else NO_COUNT,
            STOPPED_TODO.get(place or "", "Улучшить эти статьи и поставить на них ссылки")
            + ". Возобновим сами, когда Google их возьмет")


def _rows(internal: bool, rows: list) -> list[tuple[str, str, str]]:
    """Строки таблицы: что случилось, сколько страниц, что делать."""
    said = []
    for r in rows:
        if internal or r.engine != GOOGLE:
            engine = ENGINE_NAMES[r.engine]
            what, text = words(r.engine, r.code)
            todo = NEXT_SITE.get(r.code) if r.engine == SITE else None
            said.append((what if what.startswith(engine) else "%s: %s" % (engine, what),
                         str(r.pages) if r.pages else NO_COUNT, todo or NEXT.get(r.code, text.rstrip("."))))
    more = len(said) - PROBLEMS_IN_TABLE
    if more > 0:
        said = said[:PROBLEMS_IN_TABLE] + [("И еще причин: %d" % more, NO_COUNT, "Весь список в кабинете")]
    if not internal and any(r.engine == GOOGLE for r in rows):
        said.append(("Новая находка по страницам сайта", NO_COUNT, "Причину видит в кабинете тот, кто ведет сайт"))
    return said


@dataclass(frozen=True)
class Found(alert_sites.SearchCard):
    keys: list[tuple] = field(default_factory=list)  # (поиск, код, страниц): что отметить после отправки
    stopped: bool = False  # в таблице есть строка об остановке выпуска


HEAD = "Почему страницы сайтов не попадают в поиск"
FOOT = "Здесь только новые причины и те, что заметно выросли."


def _line(row: tuple) -> str:
    what, count, todo = row
    return "- %s%s. %s." % (what, "" if count == NO_COUNT else ", страниц %s" % count, todo)


def message(items: list[Found]) -> tg_format.Alert:
    """Таблица на каждый сайт и под ней ссылка в его кабинет."""
    return alert_sites.compose(HEAD, ("Что случилось", "Страниц", "Что делать"), items, foot=FOOT, line=_line)


def _batches(items: list[Found]) -> list[list[Found]]:
    return alert_sites.batches(items, message, alerts.MAX_TEXT)


def lock(db: Session, client_id) -> None:
    """Клиент, затем проверка страниц: тот же порядок, что у page_watch. Отключение Google (page_watch_gate.forget)
    стирает причины под этой же строкой, поэтому ждет, а не встречается с нами на строках причин."""
    db.execute(select(Client.id).where(Client.id == client_id).with_for_update(read=True, key_share=True))
    db.execute(select(PageWatch.client_id).where(PageWatch.client_id == client_id).with_for_update())


def _whole_map(db: Session, client_id) -> bool:
    """Google ответил по всей карте. Один адрес или двадцатая часть могут молчать всегда: сообщений о росте это не
    отменяет."""
    pages = page_watch_recent.own_pages(db, client_id, list(db.execute(
        select(PageWatchPage.url, PageWatchPage.bucket).where(PageWatchPage.client_id == client_id))))
    return sum(p.bucket is None for p in pages) <= max(1, len(pages) // 20)


def _spoken(db: Session, client_id, site: Site | None, at: datetime) -> dict[str, int]:
    """{код: страниц}: причины этого сайта, о которых команде уже сказала наша проверка. Закрытую помним RETURN дней:
    Google еще долго держит в памяти то, что мы увидели исправленным."""
    if site is None:
        return {}
    return {r.code: r.pages or 0 for r in db.scalars(select(SearchProblem).where(
        SearchProblem.client_id == client_id, SearchProblem.engine == SITE, SearchProblem.subject == host_of(site.url),
        SearchProblem.alerted_at.is_not(None),
        or_(SearchProblem.resolved_at.is_(None), SearchProblem.resolved_at >= at - RETURN)))}


def _told_by(r: SearchProblem, told: dict[str, int]) -> bool:
    """Причина Google это та же поломка, что назвала наша проверка. Выбранный Google другой адрес (canonical) с
    каноническим адресом страницы не одно и то же, а страниц заметно больше: это новость."""
    return (r.engine == GOOGLE and r.alerted_at is None and r.code in told and r.code != "canonical"
            and not _grown(r.pages or 0, told[r.code]))


def _look(db: Session, client_id, at: datetime
          ) -> tuple[int, list[SearchProblem], list[SearchProblem], tuple[int, str | None] | None]:
    """Обновить причины Яндекса клиента; ответ: сколько причин открыто, о каких пора сказать, какие причины Google
    считаются сказанными вместе с ними (ту же причину называет наша проверка) и, если пора сказать об остановке выпуска
    по последним статьям, скольких из них Google не взял и где они."""
    lock(db, client_id)
    yandex_step(db, client_id, at)
    whole = _whole_map(db, client_id)
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    rows = _open(db, client_id, site)
    watch = db.get(PageWatch, client_id)
    spoken = _spoken(db, client_id, site, at)
    for r in rows:
        if _told_by(r, spoken):
            r.alerted_at = at
    new = [r for r in rows if due(r, watch.total if watch is not None else None)]
    named = {r.code: r.pages or 0 for r in new if r.engine == SITE}
    twins = [r for r in new if _told_by(r, named)]
    new = [r for r in new if r not in twins]
    for r in rows:
        if r.alerted_at is None or r in new:
            continue
        if r.engine == SITE or (r.alerted_pages is None and (whole or r.engine == YANDEX)):
            # наша проверка дочитывает карту по частям: рост считаем от прошлого прохода. Google сказали, когда карта
            # была проверена не вся: рост считаем отсюда
            r.alerted_pages = r.pages
    db.commit()
    stopped = watch is not None and watch.recent_state == "held" and watch.recent_alerted_at is None
    if not stopped:
        return len(rows), new, twins, None
    got = page_watch_recent.look(db, client_id, at)
    return len(rows), new, twins, (got.stuck if got.bad else 0, page_watch_recent.stuck_articles(db, client_id, at)[1])


def _mark(db: Session, client_id, keys: list, stopped: bool, at: datetime) -> None:
    lock(db, client_id)
    whole = _whole_map(db, client_id)
    for engine, code, pages in keys:
        db.execute(update(SearchProblem).where(
            SearchProblem.client_id == client_id, SearchProblem.engine == engine, SearchProblem.code == code).values(
            alerted_at=at, alerted_pages=pages if whole or engine != GOOGLE else None))
    if stopped:
        db.execute(update(PageWatch).where(PageWatch.client_id == client_id, PageWatch.recent_state == "held").values(
            recent_alerted_at=at))
    db.commit()


def silent_ids(db: Session) -> set:
    """Проекты, о которых команде не пишем: чат общий, а это скрытые, тестовые и убранные в архив."""
    return client_overview.not_client_ids(db) | hidden_projects.ids(db) | set(domain_moves.unissued_ids(db))


def run(factory, notify=alerts.send, at: datetime | None = None, ready=lambda: bool(alerts.resolve_chat()),
        stop_at: float | None = None) -> Counter:
    """Обновить причины Яндекса у всех и сообщить команде о новых причинах обоих поисков и нашей проверки.
    stop_at: после этого момента time.monotonic() сообщений не начинаем, их пошлет следующий проход."""
    at = at or now()
    counts: Counter = Counter()
    with run_lock(factory, LOCK_KEY) as got:
        if not got:
            return Counter(busy=1)
        with factory() as db:
            clients = db.execute(select(Client.id, Client.slug, Client.internal, Site.url).outerjoin(
                Site, Site.client_id == Client.id).order_by(Client.created_at, Client.id)).all()
            silent = silent_ids(db)
            db.rollback()
        found = []
        for cid, slug, internal, url in clients:
            try:
                with factory() as db:
                    if service_hold.is_held(db, cid, service_hold.LIGHT):
                        counts["held"] += 1
                        continue
                    opened, new, twins, stop = _look(db, cid, at)
                    counts["open"] += opened
                    if (new or stop is not None) and cid not in silent:
                        stopped = [_stopped(internal, *stop)] if stop is not None else []
                        found.append(Found(cid, site_name(url, slug), stopped + _rows(internal, new),
                                           [(r.engine, r.code, r.pages) for r in new + twins], bool(stopped)))
            except Exception as e:  # noqa: BLE001 - один клиент не должен остановить остальных
                log.error("Причины поиска: клиент упал (%s)", type(e).__name__)
                counts["client_failed"] += 1
        if not found:
            return counts
        if not ready():
            counts["no_chat"] += len(found)
            return counts
        batches = _batches(found)
        for n, batch in enumerate(batches):
            if n == MESSAGES_MAX or (stop_at is not None and time.monotonic() >= stop_at):
                counts["deferred"] += sum(len(b) for b in batches[n:])
                break
            if not notify(message(batch)):
                counts["send_failed"] += len(batch)
                break
            counts["sent"] += len(batch)
            for item in batch:
                with factory() as db:
                    _mark(db, item.client_id, item.keys, item.stopped, at)
    return counts


def failed(counts: Counter) -> bool:
    return bool(counts["client_failed"])
