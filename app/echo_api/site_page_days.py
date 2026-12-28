"""Страницы сайта по дням (Issue #760): период «7 дней» и свои даты вкладки «Страницы и статьи».

Снимки site_pages есть только за 28, 90 дней и «с начала работы». Здесь те же числа (страница входа, визиты без роботов,
визиты из поиска, заявки) хранятся за каждый день, и окно любых дат складывается при чтении.

Сбор (refresh, после снимков 28 и 90 дней, тот же токен, блокировка и предел времени): раз в сутки последние
REFRESH_DAYS дней, а недостающие дни до BACKFILL_DAYS назад кусками по CHUNK_DAYS, начиная с новых; каждый кусок
сохраняется отдельно, поэтому первый сбор может занять несколько суток, если времени клиента не хватило. Два отчета
на кусок: основа по источнику и дню (сумма обязана совпасть с итогом) и отчет по страницам с днем. Визиты дня, которых
нет в отчете по страницам, это визиты без адреса входа (no_page). Кусок, не вошедший в предел отчета или не принятый,
делится пополам: один плохой день не закрывает соседние. День больше предела хранится с остатком cut. Непринятый отчет
дни не меняет.

Чтение (snapshot): день без строки не собран, и окно с таким днем не показывается (incomplete_window), частичной суммы
нет. Адреса хранятся по тем же правилам, что в снимках (site_pages.page_key): без параметров запроса, сегменты с
данными посетителя скрыты. Значения и адреса в журнал не пишутся.
"""
import hashlib
import logging
from collections import defaultdict
from datetime import date, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api import lead_goals
from echo_api import site_health as sh
from echo_api import site_pages as sp
from echo_api.models import SitePageDay, now
from echo_api.yandex_api import METRIKA_NO_ROBOTS, METRIKA_TABLE_LIMIT

log = logging.getLogger("echo_api.site_page_days")

REFRESH_DAYS = 7  # поздние данные и переразметка роботов Метрикой, как у разрезов по источнику
BACKFILL_DAYS = 182  # как у разрезов по источнику: 90 дней и прежние 90 дней
CHUNK_DAYS = 30
RESERVE = 60  # секунд времени клиента, при которых новый старый кусок уже не начинаем: они для «с начала работы»
SPLITS = 6  # делений непринятых кусков за сбор: хватает, чтобы из 30 дней отделить один плохой
KEY_RULES = 1  # версия правил ключа страницы (site_pages.page_key): смена перечитывает хранимые дни
DAY_DIMENSIONS = ["ym:s:startURLDomain", "ym:s:startURLPath", "ym:s:date", "ym:s:lastTrafficSource"]
BASE_DIMENSIONS = ["ym:s:lastTrafficSource", "ym:s:date"]


class TooLarge(Exception):
    """Отчет по страницам куска больше предела: кусок делится."""


def basis(hosts: frozenset) -> str:
    """Отпечаток имен сайта и правил ключа. Дни с разными отпечатками не складываются (у одних адрес сайта, у других
    «другие адреса»): день с прежним перечитывается, старше BACKFILL_DAYS стирается."""
    return hashlib.sha256("\n".join([str(KEY_RULES), *sorted(hosts)]).encode()).hexdigest()[:16]


# ---------- чтение Метрики ----------

def _day(dim: dict, days: dict) -> date:
    try:
        day = date.fromisoformat(dim["name"] or dim["id"] or "")
    except ValueError:
        raise sp.SourceError("bad_day") from None
    if day not in days:
        raise sp.SourceError("day_out_of_range")
    return day


def _rows(api, token, counter, dims, metrics, first, last, check, limited=False):
    """Строки отчета страница за страницей: (группировки, числа). Последней приходит (None, итог, прочитан целиком)."""
    offset, page, totals = 1, 0, None
    while True:
        page += 1
        if page > sp.MAX_PAGES:
            if not limited:
                raise sp.SourceError("too_many_rows")
            yield None, totals, False
            return
        check()
        got = api.metrika_table(token, counter, dims, metrics, first, last, filters=METRIKA_NO_ROBOTS, offset=offset,
                                limit=METRIKA_TABLE_LIMIT, sort=sp.SORT)
        if got["sampled"]:
            raise sp.SourceError("sampled")
        if page == 1:
            totals = got["totals"]
            if got["total_rows"] == 0 and (totals is None or totals[0] is None):
                totals = [0] * len(metrics)  # строк нет совсем: визитов в этих днях не было (счетчика еще не было)
            if limited and first < last and got["total_rows"] > sp.MAX_PAGES * METRIKA_TABLE_LIMIT:
                raise TooLarge
        for r in got["rows"]:
            if r["values"][0] is None:
                raise sp.SourceError("no_visits")
            values = [sp._int(v) for v in r["values"]]
            if any(v < 0 for v in values):
                raise sp.SourceError("negative")
            yield r["dims"], values, None
        offset += len(got["rows"])
        if not got["rows"] or offset > got["total_rows"]:
            yield None, totals, True
            return


def fetch(api, token: str, counter: int, first: date, last: date, hosts: frozenset, lead_ids=(), check=None) -> dict:
    """{день: снимок дня}: {"rows": [[ключ, визиты, из поиска, заявки], ...] до TOP_ROWS, "other", "no_page", "cut",
    "total"}. У cut и no_page источник известен из основы. Заявки None, если цели не выбраны."""
    check = check or (lambda: None)
    ids = lead_goals.normalize(list(lead_ids)) or []
    metrics = ["ym:s:visits"] + ["ym:s:goal%dreaches" % i for i in ids]
    days: dict[date, dict[str, list]] = {
        first + timedelta(days=i): {"other": [0, 0, 0], "no_page": [0, 0, 0], "total": [0, 0, 0]}
        for i in range((last - first).days + 1)}
    pages: dict[date, dict[str, list]] = {day: {} for day in days}

    def cell(source, values):
        return [values[0], values[0] if source["id"] == sp.SEARCH else 0, sum(values[1:])]

    def add(acc, c):
        for i in range(3):
            acc[i] += c[i]

    left: dict[tuple, list[int]] = defaultdict(lambda: [0] * len(metrics))
    sums, seen = [0] * len(metrics), set()
    for dims, values, _ in _rows(api, token, counter, BASE_DIMENSIONS, metrics, first, last, check):
        if dims is None:
            if values is None or values[0] is None:
                raise sp.SourceError("no_totals")
            want = [sp._int(v) for v in values]
            if sums != want:
                raise sp.SourceError("totals_more" if any(s > w for s, w in zip(sums, want, strict=True))
                                     else "totals_less")
            break
        source, day = dims[0], _day(dims[1], days)
        if (day, source["id"]) in seen:
            raise sp.SourceError("duplicate_row")
        seen.add((day, source["id"]))
        for i, v in enumerate(values):
            sums[i] += v
            left[(day, source["id"])][i] += v
        add(days[day]["total"], cell(source, values))

    marks, whole = set(), True
    for dims, values, done in _rows(api, token, counter, DAY_DIMENSIONS, metrics, first, last, check, limited=True):
        if dims is None:
            whole = done
            break
        domain, path, when, source = dims
        day = _day(when, days)
        kind, key, mark = sp.place(domain, path, hosts)
        if mark is not None:
            if (mark, day, source["id"]) in marks:
                raise sp.SourceError("duplicate_row")
            marks.add((mark, day, source["id"]))
        for i, v in enumerate(values):
            left[(day, source["id"])][i] -= v
        add(pages[day].setdefault(key, [0, 0, 0]) if key is not None else days[day][kind], cell(source, values))
    if not whole and first < last:
        raise TooLarge  # Метрика отдала страницы короче предела: границу видно только в конце
    if any(v < 0 for rest in left.values() for v in rest):
        raise sp.SourceError("page_exceeds")  # по страницам визитов больше, чем всего: отчеты не согласуются
    out = {}
    for day, acc in days.items():
        rest = [0, 0, 0]
        for (d, source), values in left.items():
            if d == day:
                add(rest, cell({"id": source}, values))
        cut = None if whole else rest
        if whole:
            add(acc["no_page"], rest)
        ranked = sorted(pages[day].items(), key=lambda kv: (-kv[1][0], -kv[1][1], kv[0]))
        if ranked[sp.TOP_ROWS:]:  # страница вне предела одного дня могла войти в другой: общий остаток без адресов
            cut = cut or [0, 0, 0]
            for _key, v in ranked[sp.TOP_ROWS:]:
                add(cut, v)
        day_cells = [acc["other"], acc["no_page"], acc["total"], *([cut] if cut else [])]
        for c in (*day_cells, *(v for _, v in ranked)):
            if not ids:
                c[2] = None
        out[day] = {"rows": [[k, *v] for k, v in ranked[:sp.TOP_ROWS]], "other": acc["other"],
                    "no_page": acc["no_page"], "cut": cut, "total": acc["total"]}
    return out


# ---------- сбор ----------

def missing(db: Session, client_id, subject: str, last: date, fp: int | None, mark: str) -> list[date]:
    """Дни до BACKFILL_DAYS назад, которых нет, или собранные по другим целям или именам сайта. Новые первыми."""
    first = last - timedelta(days=BACKFILL_DAYS - 1)
    have = {day for day, leads, hosts in db.execute(select(SitePageDay.day, SitePageDay.leads_set, SitePageDay.basis)
                                                    .where(SitePageDay.client_id == client_id,
                                                           SitePageDay.subject == subject, SitePageDay.day >= first))
            if leads == fp and hosts == mark}
    return [d for d in (last - timedelta(days=i) for i in range(BACKFILL_DAYS)) if d not in have]


def chunks(need: list[date], last: date) -> list[tuple[date, date]]:
    """Куски сбора (первый, последний день), новые первыми: последние REFRESH_DAYS дней всегда, дальше недостающие дни
    подряд не длиннее CHUNK_DAYS."""
    edge = last - timedelta(days=REFRESH_DAYS - 1)
    out = [(edge, last)]
    for day in need:
        if day >= edge:
            continue
        first, end = out[-1]
        if len(out) > 1 and first - timedelta(days=1) == day and (end - day).days < CHUNK_DAYS:
            out[-1] = (day, end)
        else:
            out.append((day, day))
    return out


def save(db: Session, client_id, site_id, subject: str, got: dict, fp: int | None, mark: str, last: date) -> None:
    """Переписать дни куска одной транзакцией, стереть дни прежнего счетчика, старше срока хранения и те, что с
    прежним отпечатком уже не перечитать."""
    stamp = now()
    db.execute(delete(SitePageDay).where(SitePageDay.client_id == client_id,
                                         (SitePageDay.subject != subject) | SitePageDay.day.in_(list(got))
                                         | (SitePageDay.day < last - timedelta(days=sh.HISTORY_DAYS))
                                         | ((SitePageDay.basis != mark)
                                            & (SitePageDay.day <= last - timedelta(days=BACKFILL_DAYS)))))
    same = {"client_id": client_id, "site_id": site_id, "subject": subject, "leads_set": fp, "basis": mark,
            "fetched_at": stamp}
    db.execute(insert(SitePageDay), [{**same, "day": day, "data": data} for day, data in got.items()])
    db.commit()


def refresh(db: Session, api, token: str, client_id, site_id, counter: int, last: date, lead_ids, hosts: frozenset,
            budget=None) -> None:
    """Собрать дни клиента. Сбой поднимается вызывающему (site_pages.refresh), сохраненные куски остаются."""
    subject, mark = str(counter), basis(hosts)
    fp = lead_goals.fingerprint(list(lead_ids)) if lead_ids else None
    queue = chunks(missing(db, client_id, subject, last, fp, mark), last)
    db.rollback()  # на время запросов к Яндексу транзакции нет
    fresh, bad, splits = queue[0], None, SPLITS
    while queue:
        first, end = queue.pop(0)
        if end < fresh[0] and budget is not None and budget.left() < RESERVE:
            log.info("страницы по дням клиента %s: остальные дни в следующий сбор", client_id)
            break
        try:
            got = fetch(api, token, counter, first, end, hosts, lead_ids, budget.check if budget is not None else None)
        except (TooLarge, sp.SourceError) as e:
            if isinstance(e, sp.SourceError):
                bad = bad or e  # этот кусок не принят, остальные дни от него не зависят
                splits -= 1
                if first == end or splits < 0:
                    continue
            half = first + (end - first) // 2
            queue[:0] = [(half + timedelta(days=1), end), (first, half)]
            continue
        save(db, client_id, site_id, subject, got, fp, mark, last)
    if bad is not None:
        raise bad


# ---------- чтение ----------

def _sum(rows: list, fp: int | None) -> dict:
    """Снимок окна из дней (вид как у site_pages.compact). Заявки только если все дни посчитаны по целям fp."""
    leads = fp is not None and all(r.leads_set == fp for r in rows)
    pages: dict[str, list] = defaultdict(lambda: [0, 0, 0])
    other: list = [0, 0, 0]
    no_page: list = [0, 0, 0]
    total: list = [0, 0, 0]
    cut: list | None = None

    def add(acc, v):
        for i in range(3):
            acc[i] += v[i] or 0

    for r in rows:
        for key, *v in r.data["rows"]:
            add(pages[key], v)
        add(other, r.data["other"])
        add(no_page, r.data["no_page"])
        add(total, r.data["total"])
        if r.data["cut"]:
            cut = cut or [0, 0, 0]
            add(cut, r.data["cut"])
    if not leads:
        for c in (*pages.values(), other, no_page, total, *([cut] if cut else [])):
            c[2] = None
    return sp.compact({"pages": pages, "other": other, "no_page": no_page, "cut": cut, "total": total})


def collected(db: Session, client_id, subject: str) -> tuple[date, date] | None:
    """(первый, последний) из дней, собранных подряд по одним именам сайта, считая от последнего: какие даты сейчас
    можно выбрать."""
    days = db.execute(select(SitePageDay.day, SitePageDay.basis).where(
        SitePageDay.client_id == client_id, SitePageDay.subject == subject).order_by(SitePageDay.day.desc())).all()
    if not days:
        return None
    first, mark = days[0]
    for day, other in days[1:]:
        if day != first - timedelta(days=1) or other != mark:
            break
        first = day
    return first, days[0].day


def snapshot(db: Session, client_id, subject: str, first: date, last: date, fp: int | None):
    """Окно first..last и прежнее окно той же длины в виде строки SitePageWindow либо None: в окне есть несобранный
    день. Прежнее окно с несобранным днем это нет сравнения. День с иным отпечатком, чем у последнего собранного,
    считается несобранным: сумма по разным именам сайта была бы занижена."""
    size = (last - first).days + 1
    if (first - date.min).days < size:
        return None  # прежнее окно не помещается в календарь
    mark = db.scalar(select(SitePageDay.basis).where(
        SitePageDay.client_id == client_id, SitePageDay.subject == subject).order_by(SitePageDay.day.desc()).limit(1))
    prev_first, prev_last = first - timedelta(days=size), first - timedelta(days=1)
    rows = db.execute(select(SitePageDay.day, SitePageDay.data, SitePageDay.leads_set).where(
        SitePageDay.client_id == client_id, SitePageDay.subject == subject,
        SitePageDay.basis == mark, SitePageDay.day >= prev_first, SitePageDay.day <= last)).all()
    cur = [r for r in rows if r.day >= first]
    prev = [r for r in rows if r.day < first]
    if len(cur) != size:
        return None
    fetched: datetime | None = db.scalar(select(func.max(SitePageDay.fetched_at)).where(
        SitePageDay.client_id == client_id, SitePageDay.subject == subject))
    return SimpleNamespace(status="ok", error=None, fetched_at=fetched, first_day=first, last_day=last,
                           prev_first=prev_first, prev_last=prev_last, leads_set=fp,
                           data={"cur": _sum(cur, fp), "prev": _sum(prev, fp) if len(prev) == size else None})
