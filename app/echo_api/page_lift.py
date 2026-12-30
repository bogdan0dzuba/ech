"""Страницы почти на первой странице поиска (Issue #2054, решение 2164, docs/PAGE-LIFT.md).

Страницу на местах 11-30 поиск уже выбрал, а люди до нее не долистывают. Поднять ее дешевле, чем написать новую:
ставим на нее ссылку с близкой по теме страницы этого же сайта и примерно через шесть недель смотрим, помогло ли.

- near: какие страницы ждут ссылки. Google по числам проверки страниц (page_watch), Яндекс по нашим статьям
  (ArticleSearchDay), отдельно. Саму ссылку подбирает page_edit.auto_link, согласует человек, как и раньше.
- step: ссылка появилась на сайте: запоминаем место, показы и клики до нее; прошло 7 дней и еще 28: сравниваем (judge).
  Зовет обход page_improve раз в десять минут. Сайт и поиск отсюда не вызываются.
- view: сколько страниц подняли, для кабинета; без чисел и поисковиков для сотрудника (staff).
Числа Google стираются вместе с остальными (page_watch_gate.forget), в журналы ничего не пишем."""
import statistics
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api import article_results, page_trials, page_watch
from echo_api import page_edit as pe
from echo_api import page_improve as pi
from echo_api import site_health as sh
from echo_api.models import ArticleSearchDay, PageEdit, PageLift, PageWatch, PageWatchPage, Site, now
from echo_api.publishing.page_links import page_id
from echo_api.yandex_api import host_of

GOOGLE, YANDEX = "google", "yandex"
ENGINES = (YANDEX, GOOGLE)
ABOVE, BELOW = 10.0, 30.0  # среднее место: ниже первой десятки, но не ниже тридцатого
MIN_SHOWS = 20  # показов за 28 дней, как near_top в еженедельных сигналах
DAYS = page_watch.PERIOD_DAYS
YANDEX_LAG = 7  # дней: свежие дни Яндекс еще дополняет
CAPTURE = timedelta(days=2)  # числа «до» берем сразу; обход стоял дольше: в них уже может быть сама ссылка
MOVED = 2.0  # на столько мест надо подняться сверх остальных страниц: меньше похоже на обычное колебание
PEERS, PEERS_MIN = 50, 3  # страниц для сравнения
LIST_LIMIT = 30  # страниц в ответе; за одно нажатие кабинет подбирает десять (PageEdit.tsx, NearPages)
STANDING = ("merged", "verified", "replaced")  # ссылка на сайте; replaced: файл источника правили и после нее


def _google(db: Session, client_id) -> tuple[date, date, dict[str, dict]] | None:
    """Первый и последний день окна и {страница: числа}. None: проверка выключена или чисел нет."""
    watch = db.scalar(select(PageWatch).where(PageWatch.client_id == client_id, PageWatch.enabled)
                      .execution_options(populate_existing=True))
    if watch is None or watch.numbers_from is None or watch.numbers_to is None:
        return None
    rows = db.execute(select(PageWatchPage.url, PageWatchPage.impressions, PageWatchPage.clicks,
                             PageWatchPage.position).where(
        PageWatchPage.client_id == client_id, PageWatchPage.impressions.is_not(None)))
    return watch.numbers_from, watch.numbers_to, {
        page_id(url): {"url": url, "shows": shows, "clicks": clicks or 0, "position": position}
        for url, shows, clicks, position in rows}


def _yandex(db: Session, client_id, site: Site, last: date) -> tuple[date, date, dict[str, dict]]:
    """То же по нашим статьям за 28 дней по last. Статья, которой не было в чтении хотя бы одного дня, не входит:
    ее числа неполные."""
    first = last - timedelta(days=DAYS - 1)
    subject = sh.norm_subject(sh.subject_of("search", site) or "")
    urls = {pid: url for pid, url, _ in article_results.site_pages(db, client_id, limit=None)}
    days: dict[Any, list] = defaultdict(list)
    for pid, own, shows, clicks, position in db.execute(select(
            ArticleSearchDay.publication_id, ArticleSearchDay.subject, ArticleSearchDay.impressions,
            ArticleSearchDay.clicks, ArticleSearchDay.position).where(
            ArticleSearchDay.client_id == client_id, ArticleSearchDay.day >= first, ArticleSearchDay.day <= last)):
        if subject and pid in urls and sh.norm_subject(own or "") == subject:
            days[pid].append((shows, clicks, position))
    out = {}
    for pid, rows in days.items():
        shows = sum(r[0] for r in rows)
        if len(rows) < DAYS:
            continue
        known = all(p is not None for n, _, p in rows if n)
        out[page_id(urls[pid])] = {
            "url": urls[pid], "shows": shows, "clicks": sum(r[1] for r in rows),
            "position": round(sum(n * p for n, _, p in rows if n) / shows, 2) if shows and known else None}
    return first, last, out


def _almost(n: dict | None) -> bool:
    return n is not None and n["position"] is not None and ABOVE < n["position"] <= BELOW and n["shows"] >= MIN_SHOWS


def _fresh(google) -> bool:
    """Числа Google еще обновляются: старое окно ни для отбора, ни для чисел «до» не годится."""
    return google is not None and google[1] >= (now() - pi.NUMBERS_OLD).date()


def _moved(url: str, site: Site) -> bool:
    """Адрес не с нынешнего сайта: у проекта сменили сайт, строка Site при этом прежняя."""
    host, home = host_of(url), host_of(site.url)
    return host != home and not host.endswith("." + home)


def _yandex_last(moment: datetime) -> date:
    return moment.date() - timedelta(days=YANDEX_LAG)


def near(db: Session, client_id, site: Site | None) -> list[dict]:
    """Страницы, которым нужна ссылка: [{url, title, engines}], сначала те, чьих показов теряется больше. Не берем
    главную, стоящие в очереди работ page_watch, измененные за 35 дней или занятые проверкой и объединением, и те,
    на которые наша ссылка уже ведет."""
    if site is None:
        return []
    moment = now()
    seen = {YANDEX: _yandex(db, client_id, site, _yandex_last(moment))[2]}
    google = _google(db, client_id)
    if google is not None and _fresh(google):
        seen[GOOGLE] = google[2]
    found: dict[str, dict] = {}
    for engine in ENGINES:
        for key, n in seen.get(engine, {}).items():
            if _almost(n) and urlsplit(n["url"]).path.strip("/"):
                found.setdefault(key, {"url": n["url"], "engines": {}})["engines"][engine] = n
    if not found:
        return []
    busy = {page_id(i["url"]) for i in page_watch.queue(db, client_id, site)} if google is not None else set()
    busy |= pi._off_limits(db, client_id, site.id)
    linked = {key for key, state in page_trials._links(db, client_id).items() if state is not None}
    titles = page_watch._titles(db, client_id)
    out = [{"url": p["url"], "title": titles.get(page_watch.url_key(p["url"])), "engines": p["engines"]}
           for key, p in found.items() if key not in busy and page_watch.url_key(p["url"]) not in linked]
    return sorted(out, key=lambda p: (-sum(n["shows"] - n["clicks"] for n in p["engines"].values()), p["url"]))


def judge(base: dict, after: dict) -> tuple[str, str | None]:
    """(итог, причина). Место сравниваем за вычетом того, на сколько сдвинулись такие же страницы без ссылки: поиск
    меняет места и сам. better и worse только при сдвиге от MOVED мест и если клики не говорят обратного. Страница
    сдвинулась, а ссылке это не приписать: same с причиной with_others (похожие сдвинулись так же) или clicks."""
    if after["shows"] < MIN_SHOWS or after["position"] is None:
        return "unknown", "few_shows"
    others = [was - after["peers"][key] for key, was in base["peers"].items() if key in after["peers"]]
    drift = statistics.median(others) if len(others) >= PEERS_MIN else None
    up, clicks = base["position"] - after["position"], after["clicks"] - base["clicks"]
    beyond = up - (drift or 0.0)
    for result, sign in (("better", 1), ("worse", -1)):
        if beyond * sign >= MOVED and up * sign > 0 and clicks * sign >= 0:
            return result, None if drift is not None else "no_control"
    if abs(up) < MOVED:
        return "same", None
    return "same", "clicks" if beyond * up > 0 and abs(beyond) >= MOVED else "with_others"


def _places(pages: dict[str, dict], keys) -> dict[str, float]:
    return {k: pages[k]["position"] for k in keys if k in pages and pages[k]["position"] is not None}


def _shown(n: dict, first: date, last: date) -> dict:
    return {"shows": n["shows"], "clicks": n["clicks"], "position": n["position"],
            "from": first.isoformat(), "to": last.isoformat()}


def _hold(db: Session, client_id) -> None:
    """Пока числа у нас, отключение Google ждет, а потом стирает и нашу строку. Клиента берем раньше, как
    page_watch._write: смена сайта и удаление держат его и потом ждут page_watch, а наша новая строка взяла бы его
    внешним ключом последней."""
    page_watch._key_share(db, client_id)
    pi._hold_watch(db, client_id)


def _capture(db: Session, client_id, site: Site) -> None:
    """Ссылка появилась на сайте: числа страницы до нее."""
    known = select(PageLift.edit_id).where(PageLift.client_id == client_id)
    fresh = db.scalars(select(PageEdit).where(
        PageEdit.client_id == client_id, PageEdit.site_id == site.id, PageEdit.kind == "edit",
        PageEdit.status == "verified", PageEdit.links.is_not(None), PageEdit.verified_at > now() - CAPTURE,
        PageEdit.id.not_in(known)).execution_options(populate_existing=True)).all()
    if not fresh:
        return
    _hold(db, client_id)
    google, closed = _google(db, client_id), pi._off_limits(db, client_id, site.id)
    if not _fresh(google):
        google = None
    for edit in fresh:
        placed = edit.verified_at  # ссылку увидели на живой странице
        assert placed is not None  # условие запроса
        # «до» кончается слиянием: между ним и проверкой живой страницы ссылка уже могла стоять
        day = min(placed, edit.merged_at or placed).astimezone(UTC).date()
        for link in edit.links or ():
            key = page_id(link["url"])
            for engine, got in ((GOOGLE, google), (YANDEX, _yandex(db, client_id, site, min(
                    _yandex_last(now()), day - timedelta(days=1))))):
                if got is None or got[1] >= day or not _almost(got[2].get(key)):
                    continue
                first, last, pages = got
                peers = sorted((k for k, n in pages.items() if k != key and k not in closed and _almost(n)),
                               key=lambda k: (-pages[k]["shows"], k))[:PEERS]
                db.execute(insert(PageLift).values(
                    edit_id=edit.id, engine=engine, client_id=client_id, url=link["url"], placed_at=placed,
                    base={**_shown(pages[key], first, last), "peers": _places(pages, peers)})
                    .on_conflict_do_nothing())
    db.commit()


def _settled(row: PageLift) -> date:
    """С этого дня числа уже после ссылки: поиск успел перечитать страницу."""
    return row.placed_at.astimezone(UTC).date() + timedelta(days=pi.SETTLE_DAYS)


def _changed_too(db: Session, row: PageLift) -> bool:
    """Заголовок самой страницы за это время тоже меняли: что помогло, не понять."""
    return any(page_id(url) == page_id(row.url) for url in db.scalars(select(PageEdit.url).where(
        PageEdit.client_id == row.client_id, PageEdit.links.is_(None), PageEdit.merged_at > row.placed_at)))


def _finish(row: PageLift, result: str, reason: str | None) -> None:
    row.result, row.reason, row.ended_at = result, reason, now()


def _evaluate(db: Session, client_id, site: Site) -> None:
    waiting = select(PageLift).where(PageLift.client_id == client_id, PageLift.result.is_(None),
                                     PageLift.placed_at < now() - timedelta(days=pi.SETTLE_DAYS))
    if db.scalar(waiting.limit(1)) is None:
        return
    _hold(db, client_id)
    google = _google(db, client_id)
    for row in db.scalars(waiting.with_for_update().execution_options(populate_existing=True)).all():
        edit = db.get(PageEdit, row.edit_id, populate_existing=True)
        if edit is None or edit.status not in STANDING or edit.site_id != site.id or _moved(row.url, site):
            _finish(row, "unknown", "link_gone")
            continue
        since = _settled(row)
        if row.engine == GOOGLE:
            got = google if google is not None and google[0] >= since else None
        else:
            last = since + timedelta(days=DAYS - 1)
            got = _yandex(db, client_id, site, last) if last <= _yandex_last(now()) else None
        n = got[2].get(page_id(row.url)) if got is not None else None
        if got is None or n is None:
            if now() - row.placed_at > pi.NUMBERS_TTL:
                _finish(row, "unknown", "no_numbers")
            continue
        if _changed_too(db, row):
            _finish(row, "unknown", "changed_too")
            continue
        # страницы сравнения, на которые ссылку потом поставили тоже, сравнением не служат
        closed = pi._touched(db, site.id, row.placed_at)
        after = {**_shown(n, got[0], got[1]),
                 "peers": _places(got[2], [k for k in row.base["peers"] if k not in closed])}
        row.after = after
        _finish(row, *judge(row.base, after))
    db.commit()


def step(db: Session, client_id) -> None:
    site = pe.site_of(db, client_id)
    if site is not None:
        _capture(db, client_id, site)
        _evaluate(db, client_id, site)
    db.rollback()


def _in_reach(db: Session, client_id, pages: list[dict]) -> list[dict]:
    """Страницы, на которые «Правка страниц» умеет поставить ссылку. Репозитория нет: ни одной."""
    try:
        fmt = pe._access(db, client_id)[1]
    except pe.Refused:
        return []

    def fits(url: str) -> bool:
        try:
            return bool(pe._target(fmt, url))
        except pe.Refused:
            return False
    return [p for p in pages if fits(p["url"])]


def view(db: Session, client_id, staff: bool = False) -> dict:
    """Сколько страниц подняли и какие ждут ссылки. staff: сотруднику чисел, мест и поисковика не показываем, как и в
    «Правке страниц» (docs/PAGE-EDIT.md, раздел 4а)."""
    site = pe.site_of(db, client_id)
    if staff and (site is None or not pe.staff_allowed(db, site.id)):
        return {"total": 0, "pages": []}  # отобрано по числам Google: без разрешения сотруднику не отдаем
    waiting = _in_reach(db, client_id, near(db, client_id, site))
    out: dict[str, Any] = {"total": len(waiting), "pages": [{"url": p["url"], "title": p["title"]}
                                                          for p in waiting[:LIST_LIMIT]]}
    if staff:
        return out
    rows = [r for r in db.scalars(select(PageLift).join(PageEdit, PageEdit.id == PageLift.edit_id).where(
        PageLift.client_id == client_id, PageEdit.site_id == (site.id if site is not None else None),
        or_(PageLift.result.is_not(None), PageEdit.status.in_(STANDING)))
        .order_by(PageLift.placed_at.desc(), PageLift.url, PageLift.engine))
        if site is not None and not _moved(r.url, site)]
    raised = {page_id(r.url) for r in rows if r.result == "better"}
    out["raised"] = len(raised)
    out["waiting"] = len({page_id(r.url) for r in rows if r.result is None} - raised)
    out["items"] = [{
        "url": r.url, "engine": r.engine, "placed_at": r.placed_at.isoformat(), "result": r.result,
        "reason": r.reason, "before": _numbers(r.base), "after": _numbers(r.after),
        "due_at": (_settled(r) + timedelta(days=DAYS + (YANDEX_LAG if r.engine == YANDEX else page_watch.LAG_DAYS)))
        .isoformat() if r.result is None else None} for r in rows[:LIST_LIMIT]]
    return out


def _numbers(raw: dict | None) -> dict | None:
    return None if raw is None else {k: raw[k] for k in ("shows", "clicks", "position")}


def summary(db: Session, client_id) -> dict:
    """Для сводки сервера, без адресов и чисел поиска: есть ли кого поднимать, сколько ссылок ждут итога и итоги."""
    pages = near(db, client_id, pe.site_of(db, client_id))
    found = {engine for p in pages for engine in p["engines"]}
    rows = db.execute(select(PageLift.result).where(PageLift.client_id == client_id)).scalars().all()
    return {**{engine: engine in found for engine in ENGINES}, "reach": bool(_in_reach(db, client_id, pages)),
            "results": Counter(r or "waiting" for r in rows)}
