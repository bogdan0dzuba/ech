"""Страницы и статьи сайта по данным Метрики: вкладка «Страницы и статьи» раздела «Аналитика» (решение 872).

Период «7 дней» и свои даты складываются из дней (echo_api.site_page_days, Issue #760).

Что показывается: страницы сайта клиента, с которых начинались визиты людей (страница входа Метрики: имя сайта
`ym:s:startURLDomain` и путь без параметров запроса `ym:s:startURLPath`, визиты без роботов), за период 28 дней, 90 дней
или «с начала работы», и прежний период той же длины для сравнения. По каждой странице: все визиты, начавшиеся на ней,
визиты из поиска (источник визита по последнему переходу `organic`, любые поисковые системы) и заявки в этих визитах
(достижения целей-заявок, `lead_goals.chosen`). Визит считается один раз, на странице, где он начался:
сумма страниц равна итогу отчета. Страницы делятся на три группы при чтении: «Статьи Echo AI» (адрес вышедшей у нас
статьи на сайте, не снятой), «Статьи блога» (путь под адресом раздела статей `site.blog_url`, без наших статей) и
«Страницы» (остальное). Так существующие материалы клиента видны с момента подключения Метрики и отделены от созданных
нами.

Чего здесь нет и почему: показов и кликов Google по страницам (Search Console). По страницам, которые не опубликованы
через Echo AI, их хранит только проверка страниц (page_watch, решение 1344): включена у всех с Google, владелец может
выключить. Показов и кликов Яндекса по адресам (мониторинг запросов Вебмастера, решение 154) пока нет: он выключен
флагом.

Хранение (site_page_window): одна строка на клиента и период, снимок нынешнего и прежнего окна. Адрес страницы хранится
только для сайта клиента и его поддоменов (и для имен сайтов, где вышли наши статьи), без схемы, `www`, якоря и
параметров запроса (Метрика отдает путь без них: метки, номера кликов, почта в ссылке рассылки к нам не приходят); путь
с сегментом, похожим на почту, номер или ключ, сводится к первому сегменту и «*» (_masked). Визиты на другие имена
сайтов (зеркала, переводчики, чужие копии) идут одним числом без адресов. Страниц в снимке не больше TOP_ROWS по
визитам, остальные одним числом с их количеством.

Отчет принимается без выборки, строка (имя сайта, путь, источник) не повторяется; сумма строк больше итога отчета это
сбой, меньше итога: разница это визиты, у которых Метрика не дала адрес страницы входа (отдельной строкой, не потерей).
Отчет больше MAX_PAGES страниц читается по убыванию визитов до предела, остаток до итога одним числом (cut): страницы
вне отчета и визиты без адреса тогда не разделить. Сбой оставляет прежний снимок с его датами и пишет код.

Правила: нет данных = «нет данных», не ноль; страница без строки это ноль визитов за окно только в снимке со всеми
страницами (без остатка TOP_ROWS, обрезки cut и визитов без адреса входа), иначе ее число неизвестно (null); у каждого
числа источник и период; значения и адреса в журнал не пишутся (решение 110), только коды.

Окно для выводов (closed_window, решение __PR__): раз в месяц одним отчетом за 90 дней читаются страницы с визитами из
поиска. Метрика не называет страницу, куда за срок отчета вошло меньше 10 человек, поэтому сумма отчетов по дням почти
пуста. Лежит в строке периода «90» ключом closed, вкладка его не показывает, выводы о статьях и темах берет
article_review.

Собирает сборщик Метрики
после разрезов по источнику визита (metrika_collect, тот же токен, блокировка и предел времени), раз в сутки.
"""
import logging
import re
import sys
import urllib.parse
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import article_results, lead_goals, metric_days
from echo_api import connections as conns
from echo_api import site_health as sh
from echo_api.collect_budget import ClientTimeout
from echo_api.models import Article, Publication, Site, SiteIndexPage, SitePageWindow, SiteTrafficDay, now
from echo_api.yandex_api import METRIKA_DIM_MAX, METRIKA_NO_ROBOTS, METRIKA_TABLE_LIMIT, ApiError

log = logging.getLogger("echo_api.site_pages")

PERIODS = ("28", "90", "start")
MAX_PAGES = 5  # страниц отчета по METRIKA_TABLE_LIMIT строк; больше: снимок неполный (cut), строки по убыванию визитов
TOP_ROWS = 500  # страниц в снимке окна; остальные одним числом
FRESH_DAYS = 3  # сбор раз в сутки, запас на выходные (как у разрезов по источнику)
CLOSED_DAYS = 90
CLOSED_LAG = 10  # дней до первого числа: сборщик перечитывает последние 7 (site_page_days), остальное запас на досчет
CLOSED_AGE = 75  # дней от конца окна: месяц его жизни, запас и еще месяц, если новое не прочиталось; старше не судим
MAX_PATH = 400  # длиннее путь не храним: строка идет в «остальные страницы»
SAFE_PARAMS = ("p", "page_id")  # номер записи WordPress без ЧПУ: остальные параметры не храним
# имя сайта и путь страницы входа без параметров запроса (метки, номера кликов, почта в ссылке рассылки к нам не
# приходят, и строк не больше, чем пар «страница, источник»); адрес первым: include_undefined действует на первую
DIMENSIONS = ["ym:s:startURLDomain", "ym:s:startURLPath", "ym:s:lastTrafficSource"]
SORT = "visits"  # строки по убыванию визитов, при равенстве по группировкам: при обрезке остаются главные страницы
SEARCH = "organic"
ORIGIN = "Яндекс Метрика"
GROUPS = ("echo", "blog", "pages")
# обычные имена раздела статей: по ним делятся страницы, пока клиент не указал раздел статей (site.blog_url)
BLOG_SEGMENTS = frozenset({"blog", "stati", "statji", "articles", "article", "news", "novosti", "journal", "zhurnal",
                           "poleznoe", "posts", "post", "wiki", "baza-znaniy", "knowledge", "insights", "media"})
GROUP_LABELS = {"echo": "Статьи Echo AI", "blog": "Статьи блога", "pages": "Страницы"}
CODES = frozenset({"too_many_rows", "sampled", "no_totals", "totals_more", "duplicate_row", "negative", "fraction",
                   "no_visits", "bad_url", "totals_less", "bad_day", "day_out_of_range",
                   "page_exceeds"})  # SourceError: отчет нельзя принять (подробность для сводки)
NOTES = (
    "Визит учтен один раз, на странице, с которой он начался (страница входа Метрики). Визиты без роботов.",
    "Визиты из поиска: переход из любой поисковой системы по последнему переходу. Яндекс и Google здесь вместе, "
    "так их считает Метрика.",
    "Заявки: достижения отмеченных целей в визитах, начавшихся на странице.",
)


class SourceError(RuntimeError):
    """Отчет нельзя принять целиком: код из CODES."""


class ReportError(ValueError):
    """Неверный запрос вкладки (период): маршрут отвечает 422."""


# ---------- адреса ----------

def _host(raw: str | None) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        host = (urllib.parse.urlsplit(raw.strip() if "//" in raw else "//" + raw.strip()).hostname or "")
        host = host.encode("idna").decode().lower()
    except (ValueError, UnicodeError):
        return None
    if not host:
        return None
    return host[4:] if host.startswith("www.") else host


def page_key(url: str | None) -> str | None:
    """Ключ страницы: имя сайта без www строчными (кириллица в punycode) и путь без %-кодов и косой черты на конце
    (регистр пути сохраняется), плюс номер записи WordPress (p, page_id), если он есть. Схема, порт, остальные
    параметры запроса и якорь не входят: так метки и личные данные из ссылок не хранятся; путь с сегментом, похожим
    на почту, номер или ключ (_secret), сводится к первому сегменту и «*» (_masked). None: не адрес."""
    host = _host(url)
    if host is None:
        return None
    try:
        parts = urllib.parse.urlsplit(url.strip() if "//" in url else "//" + url.strip())
        path = urllib.parse.unquote(parts.path or "/").rstrip("/")
        query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
                 if k in SAFE_PARAMS and re.fullmatch(r"[0-9]{1,12}", v)]
    except (ValueError, UnicodeError):
        return None
    if len(path) > MAX_PATH or any(ord(c) < 32 for c in path):
        return None
    path = _masked(path)
    return host + path + ("?" + urllib.parse.urlencode(sorted(query)) if query else "")


MASK = "*"  # путь с сегментом, похожим на почту, номер или ключ: хранится только первый сегмент и «*»


def _masked(path: str) -> str:
    """Путь, в котором есть сегмент с данными посетителя (_secret), сводится к первому сегменту и «*»
    («/password-reset/MTIz/<ключ>» -> «/password-reset/*», «/unsubscribe/имя@почта» -> «/unsubscribe/*»): соседние
    сегменты таких ссылок (номер пользователя рядом с ключом) тоже не хранятся, визиты всех таких адресов вместе."""
    segs = path.split("/")[1:] if path.startswith("/") else path.split("/")
    if not any(_secret(seg) for seg in segs):
        return path
    head = segs[0] if segs and not _secret(segs[0]) else None
    return "/" + head + "/" + MASK if head else "/" + MASK
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def _secret(seg: str) -> bool:
    """Сегмент пути может нести данные посетителя: адрес почты (/unsubscribe/имя@почта), номер телефона, заказа или
    пользователя (7 и больше цифр подряд), ключ из ссылки сброса пароля или подтверждения (часть длиной от 16 знаков
    из букв и цифр вперемешку, от 24 латинских букв и цифр подряд, uuid). Слова адреса статьи («kak-vybrat-2025»)
    под правило не попадают."""
    if not seg:
        return False
    if "@" in seg or _UUID.search(seg) or re.search(r"[0-9]{7}", seg) or re.search(r"[A-Za-z0-9]{24}", seg):
        return True
    for part in re.split(r"[-_.~+]", seg):
        if len(part) >= 16 and any(c.isdigit() for c in part) and any(c.isalpha() for c in part):
            return True
    return False


_KEY = re.compile(r"([^/?]+)(.*)", re.S)


def split_key(key: str) -> tuple[str, str]:
    """(имя сайта, путь с запросом) ключа; путь корня это «/»."""
    host, tail = _KEY.fullmatch(key).groups()
    return host, ("/" + tail if tail.startswith("?") else tail or "/")


def own_host(key: str, hosts: frozenset) -> bool:
    """Ключ относится к сайту клиента: имя сайта, его поддомен или имя, где вышла наша статья."""
    host = split_key(key)[0]
    return any(host == h or host.endswith("." + h) for h in hosts)


def site_hosts(db: Session, client_id, site: Site) -> frozenset:
    hosts = {_host(site.url)}
    hosts.update(_host(url) for _pid, url, _day in article_results.site_pages(db, client_id))
    return frozenset(h for h in hosts if h)


# ---------- периоды ----------

def bounds(period: str, last: date, start: date | None) -> tuple:
    """((первый, последний день) окна, (первый, последний) прежнего окна или None) либо причина, почему окна нет:
    start_unknown (нет даты начала работы) или too_early (с начала работы еще нет собранного дня)."""
    if period == "start":
        if start is None:
            return "start_unknown"
        if start > last:
            return "too_early"
        return (start, last), None
    days = int(period)
    first = last - timedelta(days=days - 1)
    prev_last = first - timedelta(days=1)
    return (first, last), (prev_last - timedelta(days=days - 1), prev_last)


def closed_window(last: date) -> tuple[date, date]:
    """Окно для выводов в месяце дня last: его дни уже не изменятся, до следующего первого числа оно одно и то же."""
    end = last.replace(day=1) - timedelta(days=CLOSED_LAG)
    return end - timedelta(days=CLOSED_DAYS - 1), end


# ---------- чтение Метрики ----------

def _int(value) -> int:
    if value is None:
        return 0
    if isinstance(value, float):
        if value != int(value):
            raise SourceError("fraction")
        value = int(value)
    return value


def place(domain: dict, path: dict, hosts: frozenset) -> tuple[str, str | None, tuple | None]:
    """Куда идет строка отчета по странице входа: (pages, other или no_page; ключ страницы сайта; метка адреса для
    проверки повтора). Значение длиннее предела обрезано (yandex_api.METRIKA_DIM_MAX): два разных адреса могли стать
    одним, такие строки идут в «другие адреса» без метки."""
    host = domain["name"] or domain["id"]
    where = path["name"] if path["name"] is not None else path["id"]
    clipped = any(v is not None and len(v) >= METRIKA_DIM_MAX for v in (host, where))
    mark = None if clipped else (host, where)
    if not host or where is None:
        return "no_page", None, mark  # Метрика не дала адрес страницы входа
    key = None if clipped else page_key("//" + host + (where if where.startswith("/") else "/" + where))
    return ("pages", key, mark) if key is not None and own_host(key, hosts) else ("other", None, mark)


def fetch(api, token: str, counter: int, first: date, last: date, hosts: frozenset, lead_ids=(), check=None) -> dict:
    """Окно first..last: {"pages": {ключ: [визиты, из поиска, заявки]}, "other": [...] (другие имена сайтов и
    адреса, которые мы не храним), "no_page": [...] (Метрика не дала адрес входа) или None, "cut": [...] или None,
    "total": [...]}. Заявки None, если цели не выбраны. Отчет больше MAX_PAGES страниц читается по убыванию визитов до
    предела, остаток до итога это «cut» (страницы вне отчета и визиты без адреса вместе, разложить нельзя), no_page
    тогда None. Сбой Яндекса поднимается как ApiError, отчет, который нельзя принять, как SourceError."""
    check = check or (lambda: None)
    ids = lead_goals.normalize(list(lead_ids)) or []
    metrics = ["ym:s:visits"] + ["ym:s:goal%dreaches" % i for i in ids]
    pages, other, no_page, seen = {}, [0, 0, 0], [0, 0, 0], set()
    totals, offset, page, sums, search, cut = None, 1, 0, [0] * len(metrics), 0, False
    while True:
        page += 1
        if page > MAX_PAGES:
            cut = True  # дальше строки с меньшим числом визитов: остаток до итога одним числом
            break
        check()
        got = api.metrika_table(token, counter, DIMENSIONS, metrics, first, last, filters=METRIKA_NO_ROBOTS,
                                offset=offset, limit=METRIKA_TABLE_LIMIT, sort=SORT)
        if got["sampled"]:
            raise SourceError("sampled")  # числа по выборке не выдаем за точные
        if page == 1:
            totals = got["totals"]
        for r in got["rows"]:
            domain, path, source = r["dims"]
            if r["values"][0] is None:
                raise SourceError("no_visits")
            values = [_int(v) for v in r["values"]]
            if any(v < 0 for v in values):
                raise SourceError("negative")
            cell = [values[0], values[0] if source["id"] == SEARCH else 0, sum(values[1:])]
            kind, key, mark = place(domain, path, hosts)
            if mark is not None:
                if (mark, source["id"]) in seen:
                    raise SourceError("duplicate_row")  # граница страниц: сумма была бы неверна
                seen.add((mark, source["id"]))
            for i, v in enumerate(values):
                sums[i] += v
            search += cell[1]
            acc = pages.setdefault(key, [0, 0, 0]) if kind == "pages" else no_page if kind == "no_page" else other
            for i in range(3):
                acc[i] += cell[i]
        offset += len(got["rows"])
        if not got["rows"] or offset > got["total_rows"]:
            break
    if totals is None or totals[0] is None:
        raise SourceError("no_totals")  # без итога потерю строк не проверить
    want = [_int(v) for v in totals]
    if any(s > w for s, w in zip(sums, want, strict=True)):
        raise SourceError("totals_more")  # строки задвоились
    gap = [w - s for s, w in zip(sums, want, strict=True)]
    leads = bool(ids)
    rest = None
    if cut:
        # строки за пределом отчета и визиты без адреса входа вместе: источник и страница неизвестны
        # прочитанные визиты без адреса входа сюда же: без полного отчета их не отделить от строк за пределом
        rest, no_page = [gap[0] + no_page[0], None, sum(gap[1:]) + no_page[2]], None
    else:
        # строки, которых отчет не отдал (сумма меньше итога): визиты без адреса страницы входа, источник не разложен
        no_page[0] += gap[0]
        no_page[2] += sum(gap[1:])
    total = [want[0], search if not cut else None, sum(want[1:]) if leads else None]
    for acc in (*pages.values(), other, no_page, rest):
        if acc is not None and not leads:
            acc[2] = None
    if cut:
        log.info("страницы метрики: отчет больше %d строк, снимок неполный", MAX_PAGES * METRIKA_TABLE_LIMIT)
    return {"pages": pages, "other": other, "no_page": no_page, "cut": rest, "total": total}


PV_DIMENSIONS = ["ym:pv:URLDomain", "ym:pv:URLPath"]
PV_METRICS = ["ym:pv:pageviews"]


def views(api, token: str, counter: int, first: date, last: date, hosts: frozenset, blog: str | None) -> dict:
    """Просмотры страниц сайта за окно (решение 1042): ставит ли счетчик просмотры на страницах раздела статей,
    даже если визиты там не начинаются. Одна страница отчета по убыванию просмотров, без фильтра роботов (у отчета
    просмотров его нет). Возвращает {"pages": число своих страниц с просмотрами, "blog": просмотры страниц группы
    «Статьи блога» (как _group при нынешнем разделе), "seg": просмотры внутри раздела с обычным именем
    (BLOG_SEGMENTS), "own": просмотры своих страниц, "total": итог, "cut": отчет больше страницы} или {"error": код}:
    сбой этого отчета снимок страниц входа не роняет. Блог на поддомене (раздел статей в корне другого имени)
    группой «Статьи блога» здесь не считается, как и в _group: признаки просмотров его не различают."""
    try:
        got = api.metrika_table(token, counter, PV_DIMENSIONS, PV_METRICS, first, last, offset=1,
                                limit=METRIKA_TABLE_LIMIT, include_undefined=False, sort="pageviews")
        if got["sampled"]:
            raise SourceError("sampled")
        out = {"pages": 0, "blog": 0, "seg": 0, "own": 0, "total": None, "cut": got["total_rows"] > len(got["rows"])}
        keys = set()  # варианты адреса одной страницы (www, косая черта, скрытые сегменты) это одна страница
        for r in got["rows"]:
            domain, path = r["dims"]
            host, where = domain["name"] or domain["id"], path["name"] if path["name"] is not None else path["id"]
            n = _int(r["values"][0])
            if n < 0:
                raise SourceError("negative")
            if not host or where is None or any(len(v) >= METRIKA_DIM_MAX for v in (host, where)):
                continue
            key = page_key("//" + host + (where if where.startswith("/") else "/" + where))
            if key is None or not own_host(key, hosts) or not n:
                continue
            keys.add(key)
            out["own"] += n
            out["blog"] += n if _group(key, {}, blog) == "blog" else 0
            out["seg"] += n if _group(key, {}, None) == "blog" else 0
        out["pages"] = len(keys)
        totals = got["totals"]
        out["total"] = _int(totals[0]) if totals and totals[0] is not None else None
        return out
    except (ApiError, SourceError) as e:
        return {"error": _exception_code(e) if not (isinstance(e, ApiError) and e.detail) else
                _exception_code(e) + ":" + (e.detail if re.fullmatch(r"[a-z_]{1,40}", e.detail or "") else "other")}


def compact(win: dict) -> dict:
    """Снимок окна для хранения: TOP_ROWS страниц по визитам, остальные одним числом."""
    ranked = sorted(win["pages"].items(), key=lambda kv: (-kv[1][0], -kv[1][1], kv[0]))
    top, rest = ranked[:TOP_ROWS], ranked[TOP_ROWS:]
    leads = win["total"][2] is not None
    tail = None
    if rest:
        tail = [len(rest), sum(v[0] for _, v in rest), sum(v[1] for _, v in rest),
                sum(v[2] for _, v in rest) if leads else None]
    return {"rows": [[k, *v] for k, v in top], "rest": tail, "other": win["other"], "no_page": win["no_page"],
            "cut": win.get("cut"), "total": win["total"], "pages": len(ranked)}


def _refresh_closed(db: Session, api, token: str, client_id, counter: int, last: date, hosts: frozenset, check) -> None:
    """Окно для выводов в строке периода «90», если его для этого счетчика, имен сайта и месяца еще нет."""
    from echo_api import site_page_days  # site_page_days -> site_pages: импорт на месте, без цикла

    first, end = closed_window(last)
    want = {"from": first.isoformat(), "to": end.isoformat(), "basis": site_page_days.basis(hosts)}
    row = db.get(SitePageWindow, (client_id, "90"))
    if (row is None or row.data is None or row.subject != str(counter)  # снимка нет: окно хранить негде
            or want.items() <= (row.data.get("closed") or {}).items()):
        db.rollback()
        return
    db.rollback()  # на время запроса к Яндексу транзакции нет
    pages = fetch(api, token, counter, first, end, hosts, check=check)["pages"]
    found = sorted(((key, v[1]) for key, v in pages.items() if v[1]), key=lambda kv: (-kv[1], kv[0]))
    row = db.get(SitePageWindow, (client_id, "90"))
    if row is not None and row.data is not None and row.subject == str(counter):
        row.data = {**row.data, "closed": want | {"rows": [list(kv) for kv in found[:TOP_ROWS]]}}
        db.commit()


def closed(db: Session, client_id, subject: str, today: date) -> dict | None:
    """Окно для выводов: {"from", "to", "rows": [[ключ страницы, визиты из поиска], ...] по убыванию} или None. Страницы
    без строки: из поиска никого или Метрика ее не назвала (меньше 10 человек за окно)."""
    row = db.get(SitePageWindow, (client_id, "90"))
    got = (row.data or {}).get("closed") if row is not None and row.subject == subject else None
    return got if got and today - date.fromisoformat(got["to"]) <= timedelta(days=CLOSED_AGE) else None


def _exception_code(e: BaseException) -> str:
    if isinstance(e, SourceError) and str(e) in CODES:
        return "bad_response:" + str(e)
    if isinstance(e, ApiError):
        code = {"unavailable": "yandex_unavailable"}.get(e.code, e.code)
        return code if code in sh.ERROR_CODES else "error"
    if isinstance(e, ClientTimeout):
        return "timeout"
    return "error"


def refresh(db: Session, api, token: str, client_id, counter: int, last: date, lead_ids, started: datetime,
            budget=None) -> str:
    """Снимки всех периодов клиента после удачного сбора итогов Метрики. Исход: ok или код сбоя (основной код
    из site_health.ERROR_CODES, «error» это наша ошибка). Сбой здесь итоги Метрики и разрезы не меняет."""
    check = budget.check if budget is not None else (lambda: None)
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    if site is None:
        db.rollback()
        return "ok"
    subject = str(counter)
    hosts = site_hosts(db, client_id, site)
    start = metric_days.start_date(db, client_id)
    site_id = site.id
    blog = _blog_prefix(site)
    ids = lead_goals.normalize(list(lead_ids)) or []
    fp = lead_goals.fingerprint(ids) if ids else None
    db.rollback()  # на время запросов к Яндексу транзакции нет
    from echo_api import site_page_days  # site_page_days -> site_pages: импорт на месте, без цикла

    outcome = "ok"
    # дни до «с начала работы»: длинный период у большого сайта может падать каждый день, 7 дней от него не зависят
    for period in ("28", "90", "closed", "days", "start"):
        try:
            if period == "closed":
                _refresh_closed(db, api, token, client_id, counter, last, hosts, check)
                continue
            if period == "days":
                site_page_days.refresh(db, api, token, client_id, site_id, counter, last, ids, hosts, budget)
                continue
            span = bounds(period, last, start)
            if isinstance(span, str):
                _save(db, client_id, site_id, period, subject, started, skip=span)
                continue
            (first, end), prev = span
            cur = compact(fetch(api, token, counter, first, end, hosts, ids, check))
            if period == "28":
                check()
                cur["views"] = views(api, token, counter, first, end, hosts, blog)
            old = compact(fetch(api, token, counter, prev[0], prev[1], hosts, ids, check)) if prev else None
            _save(db, client_id, site_id, period, subject, started, data={"cur": cur, "prev": old},
                  span=(first, end), prev=prev, fp=fp)
        except Exception as e:  # noqa: BLE001 - сбой одного периода пишется кодом, прежний снимок остается
            db.rollback()
            code = _exception_code(e)
            if code == "error" and not isinstance(e, ApiError):
                log.error("страницы метрики клиента %s: ошибка %s", client_id, type(e).__name__)
            outcome = code.split(":", 1)[0] if outcome == "ok" else outcome
            if period not in PERIODS:
                log.info("страницы (%s) клиента %s: %s", period, client_id, code)
                continue  # у дней и окна для выводов своей строки снимка нет: собранное остается, другие периоды читаем
            try:
                _save(db, client_id, site_id, period, subject, started, error=code)
            except Exception as e2:  # noqa: BLE001 - запись сбоя не должна ронять сбор
                db.rollback()
                log.error("страницы метрики клиента %s: сбой не записан (%s)", client_id, type(e2).__name__)
            if isinstance(e, ClientTimeout | ApiError):
                break  # время вышло или Яндекс отказал: остальное в этот раз не читаем
    return outcome


def _save(db: Session, client_id, site_id, period: str, subject: str, started: datetime, data=None, span=None,
          prev=None, fp=None, error=None, skip=None) -> None:
    row = db.get(SitePageWindow, (client_id, period))
    if row is not None and row.tried_at is not None and sh._aware(row.tried_at) > started:
        db.rollback()
        return  # в базе прогон новее
    if row is None:
        row = SitePageWindow(client_id=client_id, period=period)
        db.add(row)
    row.site_id, row.tried_at = site_id, started
    if error is not None:
        if row.subject != subject:
            row.data = row.first_day = row.last_day = row.prev_first = row.prev_last = row.fetched_at = None
            row.leads_set = None
        row.subject, row.status, row.error = subject, "error", error[:48]
    elif skip is not None:
        row.subject, row.status, row.error = subject, "skipped", skip
        row.data = row.first_day = row.last_day = row.prev_first = row.prev_last = row.leads_set = None
        row.fetched_at = started
    else:
        if row.subject == subject and row.data is not None and "closed" in row.data:
            data = data | {"closed": row.data["closed"]}  # окно для выводов живет месяц, снимок сутки
        row.subject, row.status, row.error, row.data, row.leads_set = subject, "ok", None, data, fp
        row.first_day, row.last_day = span
        row.prev_first, row.prev_last = prev if prev else (None, None)
        row.fetched_at = started
    db.commit()


# ---------- чтение для вкладки ----------

def _empty(period: str) -> dict:
    return {"status": "no_data", "reason": None, "period": period, "origin": ORIGIN, "range": None,
            "previous_range": None, "previous_reason": None, "fetched_at": None, "leads": None, "leads_text": None,
            "total": None, "groups": [], "rows": [], "rest": None, "other": None, "no_page": None,
            "cut": None, "blog_url": None, "blog_by": None, "days": None, "data_from": None, "notes": list(NOTES)}


def _values(v: list | None) -> dict:
    if v is None:
        return {"visits": None, "search": None, "leads": None}
    return {"visits": v[0], "search": v[1], "leads": v[2]}


def _status(conn, row: SitePageWindow) -> tuple[str, str | None]:
    if conn is not None and conn.status == "needs_action":
        return "action_required", conn.reason or "unknown"
    if row.status == "error":
        return "error", (row.error or "error").split(":", 1)[0]
    if row.fetched_at is None or now() - sh._aware(row.fetched_at) > timedelta(days=FRESH_DAYS):
        return "stale", None
    return "ok", None


def _first_visit(db: Session, client_id, subject: str):
    """(самый ранний хранимый день разреза по источнику, первый день с визитами) счетчика: до первого визита
    счетчика, вероятно, не было, и нули там не измерены."""
    mine = (SiteTrafficDay.client_id == client_id, SiteTrafficDay.subject == subject, SiteTrafficDay.bucket == "total")
    oldest = db.scalar(select(func.min(SiteTrafficDay.day)).where(*mine))
    first = db.scalar(select(func.min(SiteTrafficDay.day)).where(*mine, SiteTrafficDay.visits > 0))
    return oldest, first


def _titles(db: Session, client_id, keys: set) -> dict:
    """Заголовки страниц из индекса сайта (решение 137) по ключу страницы. Только этот клиент."""
    out = {}
    for url, title, h1 in db.execute(select(SiteIndexPage.url, SiteIndexPage.title, SiteIndexPage.h1).where(
            SiteIndexPage.client_id == client_id, SiteIndexPage.kind == "page")):
        key = page_key(url)
        if key in keys and key not in out and (title or h1):
            out[key] = (title or h1)[:200]
    return out


def _hidden(key: str) -> bool:
    """Ключ со скрытым сегментом пути («*», _masked): это несколько адресов сразу."""
    return MASK in split_key(key)[1].split("?", 1)[0].split("/")


def _ours(db: Session, client_id) -> dict:
    """Наши вышедшие на сайт статьи: {ключ: (заголовок, адрес, день выхода)}. Статья, чей адрес скрывается (_masked:
    в нем 7 и больше цифр подряд или похожая на ключ часть), сюда не входит: ее ключ «/раздел/*» сложил бы визиты
    всех скрытых адресов раздела и завысил бы ее числа; их число в out[None] (только если есть)."""
    rows = db.execute(
        select(Publication.url, Publication.published_at, Article.title)
        .join(Article, Article.id == Publication.article_id)
        .where(Publication.client_id == client_id, Publication.channel == "site", Publication.status == "published",
               Publication.url.is_not(None), Publication.published_at.is_not(None), Article.withdrawn_at.is_(None))
        .order_by(Publication.published_at.desc()).limit(article_results.MAX_PAGES)
    ).all()
    out = {}
    for url, at, title in rows:
        key = page_key(url)
        if key and _hidden(key):
            out[None] = out.get(None, 0) + 1
        elif key and key not in out:
            out[key] = ((title or "")[:200], url, sh._aware(at).astimezone(sh.MSK).date())
    return out


def _blog_prefix(site: Site) -> str | None:
    """Ключ раздела статей сайта (site.blog_url, ответ «раздел сайта», решение 768), если он задан и не корень."""
    key = page_key(site.blog_url) if site.blog_url else None
    if not key or "?" in key or split_key(key)[1] == "/":
        return None
    return key


def _group(key: str, ours: dict, blog: str | None) -> str:
    """Группа страницы: наша статья; страница внутри раздела статей (сам раздел, то есть список статей, это
    страница); без заданного раздела: внутри раздела с обычным именем (BLOG_SEGMENTS); иначе страница."""
    if key in ours:
        return "echo"
    if _hidden(key):
        return "pages"  # несколько адресов под «*»: ни статья блога, ни наша статья
    if blog:
        return "blog" if key.startswith(blog + "/") else "pages"
    path = split_key(key)[1].split("?", 1)[0].strip("/").split("/")
    return "blog" if len(path) >= 2 and path[0].lower() in BLOG_SEGMENTS else "pages"


def _display(key: str, main: str | None) -> tuple[str, str | None]:
    """(адрес для показа: путь на основном имени сайта, иначе имя и путь; полный адрес https или None)."""
    host, path = split_key(key)
    shown = path if host == main else host + path
    # путь со скрытым сегментом это несколько страниц сразу: ссылки на него нет
    return shown, (None if MASK in path.split("?")[0].split("/") else "https://" + host + path)


def _days_row(db: Session, client_id, site: Site, subject: str, window: tuple, last_try, body: dict):
    """Окно своих дат из дней в виде строки снимка; None: показать нечего, причина записана в body. last_try: снимок 28
    дней того же сбора, его сбой объясняет, почему дней еще нет."""
    from echo_api import site_page_days  # site_page_days -> site_pages: импорт на месте, без цикла

    known = site_page_days.collected(db, client_id, subject)
    if known is None:
        failed = last_try is not None and last_try.status == "error"
        body.update(status="error" if failed else "no_data",
                    reason=(last_try.error or "error").split(":", 1)[0] if failed else "not_collected_yet")
        return None
    body["days"] = {"from": known[0].isoformat(), "to": known[1].isoformat()}
    fp = lead_goals.fingerprint(lead_goals.chosen(site))
    row = site_page_days.snapshot(db, client_id, subject, window[0], window[1], fp)
    if row is None:
        body["reason"] = "incomplete_window"
    return row


def report(db: Session, client_id, period: str = "28", window: tuple | None = None) -> dict:
    """Ответ GET /api/site/pages: страницы сайта за период и прежнее окно. Только чтение. window: (первый, последний
    день) периода custom; окно складывается из дней (site_page_days) и показывается, только если собраны все его дни."""
    if (period == "custom") != (window is not None) or period not in (*PERIODS, "custom"):
        raise ReportError("bad_period")
    body = _empty(period)
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    conn = conns.get(db, client_id)
    closed = sh.gate("goals", site, conn)
    if closed is not None:
        body.update(status=closed["status"], reason=closed["reason"])
        return body
    subject = sh.subject_of("goals", site)
    assert site is not None and subject is not None  # без сайта и счетчика ответ дал gate
    body["blog_url"] = site.blog_url if _blog_prefix(site) else None
    body["blog_by"] = "site" if body["blog_url"] else "path_names"
    row = db.get(SitePageWindow, (client_id, "28" if window else period))
    if row is not None and row.subject != subject:
        body["reason"] = "subject_changed"
        return body
    if window is not None:
        row = _days_row(db, client_id, site, subject, window, row, body)
        if row is None:
            return body
    if row is None:
        body["reason"] = "not_collected_yet"
        return body
    if row.status == "skipped":
        body["reason"] = row.error
        return body
    if row.data is None:
        body.update(status="error" if row.status == "error" else "no_data",
                    reason=(row.error or "not_collected_yet").split(":", 1)[0])
        return body
    status, reason = _status(conn, row)
    cur, prev = row.data["cur"], row.data.get("prev")
    body["range"] = {"from": row.first_day.isoformat(), "to": row.last_day.isoformat()}
    body["fetched_at"] = sh._iso(row.fetched_at)
    oldest, first = _first_visit(db, client_id, subject)
    counted = first is not None and oldest is not None and first > oldest  # до первого визита счетчика еще не было
    if counted and first > row.first_day:
        body["data_from"] = first.isoformat()
    if not cur["total"][0]:
        if first is None and status == "ok":
            body.update(status="no_data", reason="no_visits_yet", range=None)
            return body
        if counted and first > row.last_day:
            body.update(status="no_data", reason="before_counter", range=None)
            return body
        if status == "ok":
            reason = "no_visits_in_window"
    if period == "start":
        body["previous_reason"] = "no_previous_for_start"
        prev = None
    elif prev is None:
        body["previous_reason"] = "no_previous_window"
    else:
        if counted and first > row.prev_first:
            prev, body["previous_reason"] = None, "before_first_visit"
        elif not prev["total"][0]:
            prev, body["previous_reason"] = None, "no_visits_in_previous"
    if prev is not None:
        body["previous_range"] = {"from": row.prev_first.isoformat(), "to": row.prev_last.isoformat()}
    fp = lead_goals.fingerprint(lead_goals.chosen(site))
    leads_ok = fp is not None and row.leads_set == fp and cur["total"][2] is not None
    if fp is None:
        body.update(leads="not_chosen", leads_text=sh.LEADS_NOT_CHOSEN)
    elif not leads_ok:
        body.update(leads="no_data", leads_text=sh.LEADS_NO_DATA)
    else:
        body["leads"] = "ok"

    def strip(v):
        if v is None:
            return None
        return v if leads_ok else [*v[:2], None]

    ours = _ours(db, client_id)
    hidden_ours = ours.pop(None, 0)
    # статья вышла после окна: визиты этого адреса были у прежней страницы сайта, не у нее
    ours = {key: v for key, v in ours.items() if v[2] <= row.last_day}
    blog = _blog_prefix(site)
    main = _host(site.url)
    prev_rows = {r[0]: r[1:] for r in prev["rows"]} if prev else {}
    def whole(snap) -> bool:
        """В снимке все страницы окна: нет остатка вне снимка, отчет не обрезан, у каждого визита есть адрес входа.
        Только тогда страница без строки это 0 (иначе визиты могли начаться на ней, а число неизвестно)."""
        return (snap is not None and snap.get("rest") is None and snap.get("cut") is None
                and snap.get("no_page") is not None and not snap["no_page"][0])

    prev_whole, cur_whole = whole(prev), whole(cur)
    rows = [(r[0], r[1:]) for r in cur["rows"]]
    shown = {k for k, _ in rows}
    for key in ours:
        if key not in shown:
            # полный отчет, где у каждого визита есть адрес входа: строки нет = 0; иначе число неизвестно (null)
            zero = 0 if cur_whole else None
            rows.append((key, [zero, zero, zero if cur["total"][2] is not None else None]))
            shown.add(key)
    titles = _titles(db, client_id, shown)
    groups = {g: {"key": g, "label": GROUP_LABELS[g], "pages": 0, "visits": 0, "search": 0,
                  "leads": 0 if leads_ok else None} for g in GROUPS}
    out = []
    for key, v in rows:
        g = _group(key, ours, blog)
        v = strip(v)
        if cur.get("cut"):
            v = [None if x == 0 else x for x in v]  # обрезанный отчет: строки за пределом могли быть, ноль не известен
        after = g == "echo" and row.prev_last is not None and ours[key][2] > row.prev_last
        if after:
            p = None  # статья вышла после прошлого периода: сравнивать не с чем, это не рост с нуля
        elif key in prev_rows:
            p = strip(prev_rows[key])
        elif prev is not None and prev_whole:
            p = [0, 0, 0 if leads_ok and prev["total"][2] is not None else None]
        else:
            p = None
        if p is not None and prev.get("cut"):
            p = [None if x == 0 else x for x in p]
        title = ours[key][0] if g == "echo" and ours[key][0] else titles.get(key)
        shown_as, full = _display(key, main)
        item = {"key": key, "path": shown_as, "url": full, "title": title, "group": g,
                **_values(v), "previous": _values(p) if prev is not None and not after else None}
        if g == "echo":
            item["published_on"] = ours[key][2].isoformat()
        out.append(item)
        acc = groups[g]
        acc["pages"] += 1
        # число группы неизвестно, если неизвестно у одной ее страницы: иначе плитка показала бы ноль за «нет данных»
        for i, name in enumerate(("visits", "search", "leads")):
            if name == "leads" and not leads_ok:
                continue
            acc[name] = None if acc[name] is None or v[i] is None else acc[name] + v[i]
    body["rows"] = out
    body["groups"] = [groups[g] for g in GROUPS]
    total = strip(cur["total"])
    body["total"] = {**_values(total), "previous": _values(strip(prev["total"])) if prev else None}
    if cur.get("rest"):
        n, *v = cur["rest"]
        body["rest"] = {"pages": n, **_values(strip(v))}
    body["other"] = _values(strip(cur["other"])) if cur["other"][0] else None
    body["no_page"] = _values(strip(cur["no_page"])) if cur.get("no_page") and cur["no_page"][0] else None
    body["cut"] = _values(strip(cur["cut"])) if cur.get("cut") and cur["cut"][0] else None
    if hidden_ours:
        body["notes"].append("Статей Echo AI, чей адрес нельзя отделить от других страниц (в нем длинный номер "
                             "или код, такие адреса мы храним без этой части): %d. Их визиты в группе «Страницы»."
                             % hidden_ours)
    body.update(status=status, reason=reason)
    return body


def safe_report(db: Session, client_id, period: str, window: tuple | None = None) -> dict:
    """report с изоляцией сбоя: внутренняя ошибка дает status error без значений."""
    try:
        return report(db, client_id, period, window)
    except ReportError:
        raise
    except Exception:  # noqa: BLE001 - сбой чтения не должен отдавать 500 с текстом; значения не пишем
        log.warning("страницы сайта: ответ не собран (%s)", type(sys.exc_info()[1]).__name__)
        db.rollback()
        body = _empty(period)
        body.update(status="error", reason="internal")
        return body
