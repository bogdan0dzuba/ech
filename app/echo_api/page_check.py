"""Своя суточная проверка страниц карты сайта (Issue #1768, решение 1925, docs/PAGE-WATCH.md, раздел 8).

Google и Яндекс замечают noindex, 404 или запрет в robots.txt только при следующем заходе на страницу, это дни. Мы раз
в сутки сами читаем карту сайта и PORTION ее страниц обычным запросом, как посетитель:
1. главную;
2. статьи, вышедшие за FRESH_FOR (до FRESH), и страницы, которые прошлый раз были плохими (до AGAIN вместе, давно не
   читанные первыми): иначе исправленное не закрыть;
3. остальные по кругу, вразброс по разделам: общая поломка видна уже на них, а вся карта проходится за
   «адресов / десять» дней.
Вторые и третьи через одного: старые поломки не заслоняют новых.
Затем до LINKS адресов своего сайта, на которые эти страницы ведут и которых нет в карте: 404 или 410 значит, что на
странице мертвая ссылка (решение 1976).
Заодно по главной видно, ведет ли сайт на блог клиента на поддомене (blog_link, Issue #2076).
Нагрузка на сайт: один запрос за раз с паузой, robots.txt и Crawl-delay соблюдаем. Чтение останавливают 429, отказ 403
главной, пять отказов или пять сбоев подряд (site_index.Reader).

Память о плохих страницах лежит в page_check.bad, причины с числом страниц в search_problem (engine page_check.ENGINE),
сообщение команде шлет search_problems.run. Причина закрывается, когда по этому коду не осталось ни одной плохой
страницы: каждую мы перечитали и увидели исправленной, ее убрали из карты сайта или FORGET дней она нам не отвечает.

Разовый сбой не причина: страница с ошибкой сервера или без связи, ненайденная карта и молчащий сайт становятся ею со
второго прохода подряд. Отказ 403 и 429, защита от роботов и карта, которую не осилили мы сами (сжатая, большая),
ничего не говорят о том, что видит поисковик: по ним причин не открываем.
"""
import hashlib
import logging
import time
import urllib.parse
from collections import Counter
from datetime import datetime, timedelta
from itertools import zip_longest
from typing import NamedTuple

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from echo_api import audit_crawl as ac
from echo_api import blog_link, search_problems, service_hold, site_index, site_probe
from echo_api import webmaster_sitemap as sm
from echo_api.collect_budget import SITEMAP_LIMIT, Budget, ClientTimeout
from echo_api.collect_run import each_client, run_lock
from echo_api.models import Client, PageCheck, Publication, Site, now
from echo_api.publishing.page_links import page_id
from echo_api.webmaster_collect import url_key
from echo_api.yandex_api import host_of

log = logging.getLogger("echo_api.page_check")

ENGINE = search_problems.SITE
LOCK_KEY = 355_001_768
PORTION, AGAIN = 20, 9  # страниц за проход; из них прежних плохих, чтобы половина порции всегда была новой
MAX_BAD = 30  # плохих страниц в памяти на причину: исправленную общую поломку закрываем за несколько дней
FORGET = timedelta(days=14)  # столько не можем перечитать плохую страницу: о ней уже ничего не знаем
MAX_URL = 1000
CHECK_LIMIT = 3 * 60  # секунд на сайт
RUN_DEADLINE = 30 * 60
MIN_GAP = timedelta(hours=16)  # второй проход за день не «второй день подряд» и лишняя нагрузка на сайт
PAGE_CODES = ("noindex", "redirect", "not_found", "blocked", "canonical", "dead_link")
LINKS = 30  # адресов, на которые ведут прочитанные страницы и которых нет в карте сайта, за проход
MAX_TO = 5  # мертвых ссылок одной страницы в памяти
FRESH, FRESH_FOR = 5, timedelta(days=2)  # недавно вышедших статей читаем вне круга: повторная проверка после выхода
FINE, DOWN, UNKNOWN = "fine", "down", "unknown"
_SILENT = frozenset({"dns", "connection", "timeout", "tls"})
# от имени кого спрашиваем robots.txt: сначала точное имя робота, затем общее имя сервиса
YANDEX_BOT = ("yandexbot", "yandex")
SEARCH_BOTS = (("googlebot",), YANDEX_BOT)


# ---------- что с одной страницей ----------

def shut(rules: ac.Rules, url: str, bots=SEARCH_BOTS) -> bool:
    """robots.txt закрывает адрес роботу Google или Яндекса (bots: кого из них спросить)."""
    named = {agent for group in rules.groups for agent in group[0]}
    path = ac._target(url)
    return any(not rules.allowed(path, next((n for n in names if n in named), names[-1])) for names in bots)


def rules_of(answer) -> ac.Rules:
    """Правила из ответа на /robots.txt. Файла нет или вместо него страница: запретов нет."""
    ok = isinstance(answer, site_probe.Response) and answer.status == 200 and not _html(answer.text)
    return ac.Rules(answer.text if ok else "")


def _html(text: str) -> bool:
    return any(tag in text[:4000].lower() for tag in ("<html", "<!doctype html", "<title"))


def _wall(answer) -> bool:
    """Вместо ответа страница защиты от роботов: поисковик ее не видит."""
    return (answer.status < 300 or answer.status == 503) and _html(answer.text) and site_probe.is_bot_wall(answer.text)


def _same(one: str, two: str) -> bool:
    return url_key(urllib.parse.unquote(one)) == url_key(urllib.parse.unquote(two))


def _exact(url: str) -> tuple:
    scheme, host, _port, path = site_probe.parse_url(url)
    return scheme, host, urllib.parse.unquote(path)


def judge(url: str, answer) -> str:
    """Ответ сайта (site_probe.Response или ProbeError) в одно из PAGE_CODES, FINE, DOWN или UNKNOWN."""
    if isinstance(answer, site_probe.ProbeError):
        return "redirect" if answer.code in site_probe.MOVED else DOWN if answer.code in _SILENT else UNKNOWN
    if answer.status in (403, 429):
        return UNKNOWN
    if answer.status in (404, 410):
        return "not_found"
    if _wall(answer):
        return UNKNOWN
    if answer.status >= 400:
        return DOWN
    try:
        if answer.chain and _exact(answer.url) != _exact(url):
            return "redirect"
        kind = (answer.header("content-type") or [""])[0].lower()
        if kind and "html" not in kind:  # у документа разметки нет, запрет бывает только в заголовке ответа
            return "noindex" if site_probe.find_noindex(answer.headers, site_probe.parse_meta("")) else FINE
        if site_probe.find_noindex(answer.headers, site_probe.parse_meta(answer.text)):
            return "noindex"
        page = ac.parse_page(answer.url, answer)
        base = urllib.parse.urljoin(answer.url, page["links_base"] or "") if page["canonical"] else answer.url
        main = page["canonical"] or page["canonical_header"]
        if main and not _same(urllib.parse.urljoin(base, main), url):
            return "canonical"
    except (ValueError, site_probe.ProbeError):  # адрес на странице не разобрать: о ней самой это ничего не говорит
        return UNKNOWN
    return FINE


# ---------- чтение сайта ----------

class Seen(NamedTuple):
    """Что увидели за проход. pages: {адрес: код}; urls: {ключ: адрес} карты или None; home: главная; error: почему
    прочитано не все; trouble: sitemap (карты нет) или unreachable (сайт молчит); alive: карта отдается, хотя бы и не
    по силам нам; answered: сайт хоть на что-то ответил."""
    pages: dict
    urls: dict | None
    home: str
    cursor: str | None
    error: str | None
    trouble: str | None
    alive: bool
    answered: bool
    dead: dict = {}  # {страница: [мертвые ссылки]}
    linked: bool | None = None  # ведет ли главная на блог клиента; None: не знаем или блога нет


def _order(url: str) -> str:
    return hashlib.sha256(repr(url_key(url)).encode()).hexdigest()[:16]


def plan(urls: dict, home: str, bad: list[dict], cursor: str | None, fresh=()) -> tuple[list[str], list[str]]:
    """(главная, недавно вышедшие статьи и прежние плохие, новые по кругу после cursor), вместе не больше PORTION
    адресов. Новых не хватило: место занимают остальные плохие."""
    again = [r["url"] for r in sorted(bad, key=lambda r: r["at"]) if r["url"] != home]
    just = [u for u in dict.fromkeys(urls.get(url_key(f)) for f in fresh) if u and u != home and u not in again][:FRESH]
    again = just + again
    known = {url_key(u) for u in [home, *again]}
    rest = sorted((_order(u), u) for k, u in urls.items() if k not in known)
    after = [u for o, u in rest if o > (cursor or "")]
    before = [u for o, u in rest if o <= (cursor or "")]
    new = (after + before)[:PORTION - 1 - min(len(again), AGAIN)]
    return [home, *again[:PORTION - 1 - len(new)]], new


def still(bad: list[dict], urls: dict | None, home: str) -> list[dict]:
    """Плохие страницы, которые есть в карте сайта. Адрес из нее убрали: чинить нечего. Карты не прочитали: все."""
    return [r for r in bad if urls is None or r["url"] == home or urls.get(url_key(r["url"])) == r["url"]]


def _mixed(again: list[str], new: list[str]) -> list[str]:
    """Главная, затем прежние плохие и новые через одного: серия сбоев на старых поломках не должна каждый день
    обрывать чтение раньше, чем дошло до новых страниц."""
    return again[:1] + [u for pair in zip_longest(again[1:], new) for u in pair if u is not None]


def _own(found, host: str) -> dict:
    """{ключ: адрес}: адреса карты, которые принадлежат сайту."""
    urls: dict[tuple, str] = {}
    for url in found:
        if host_of(url) == host_of(host) and "\x00" not in url and len(url.encode()) <= MAX_URL:
            urls.setdefault(url_key(url), url)
    return urls


def _sitemap(scheme: str, host: str, fetch, budget: Budget) -> tuple[dict, str]:
    """({ключ: адрес}, имя сайта, на котором карта). Сайт с www и без www один и тот же. SitemapError: карты нет."""
    other = host[4:] if host.startswith("www.") else "www." + host
    failed = []
    for name in (host, other):
        try:
            found = sm.read("%s://%s" % (scheme, name), fetch, budget)
        except sm.SitemapError as e:
            failed.append(e.code)
            continue
        urls = _own(found.urls, name)
        if urls:
            return urls, name
        failed.append("empty")
    # самый содержательный ответ из двух: второго имени у сайта обычно просто нет
    raise sm.SitemapError(next(c for c in ("unreadable", "empty", "not_found", "site_unreachable") if c in failed))


class _Net:
    """Запросы одного прохода и то, что по ним видно о сайте в целом.
    wall: вместо ответа страница защиты от роботов; alive: карта сайта отдается, даже если мы ее не осилили; foreign:
    robots.txt называет карту, которую мы не читаем (другое имя, не XML); answered: сайт хоть раз ответил не ошибкой;
    part: адреса из тех частей карты, что открылись."""

    def __init__(self, fetch, host: str, budget: Budget, sleep):
        self.fetch, self.host, self.budget, self.sleep = fetch, host, budget, sleep
        self.pages = fetch or ac.default_fetch(host)
        self.last: site_probe.Response | site_probe.ProbeError | None = None
        self.wall = self.alive = self.foreign = self.answered = False
        self.declared: set[str] = set()
        self.part: list[str] = []
        self.asked = 0

    def _get(self, get, url: str, limit: int):
        self.budget.check()
        try:
            got = self.last = get(url, limit)
        except site_probe.ProbeError as e:
            self.last = e
            raise
        self.answered = self.answered or got.status < 500
        self.wall = self.wall or _wall(got)
        return got

    def page(self, url: str, limit: int):
        return self._get(self.pages, url, limit)

    def map(self, url: str, limit: int):
        """robots.txt, карта и ее части: с паузой, а ждем дольше, чем страницу (большие карты сайт строит не сразу)."""
        if self.asked:
            self.sleep(ac.PAUSE)
        self.asked += 1
        site = site_probe.Fetcher(allowed_hosts=site_probe.site_hosts(self.host))
        got = self._get(self.fetch or site.get, url, limit)
        if got.status != 200:
            return got
        if url.endswith("/robots.txt"):
            for address in sm.declared(url.removesuffix("/robots.txt"), got.text):
                self.declared.add(address)
                self.foreign = self.foreign or host_of(address) != host_of(self.host)
            return got
        packed, kind = got.body[:2] == b"\x1f\x8b", sm._is_sitemap_xml(got.text)
        self.alive = self.alive or packed or kind is not None
        if url in self.declared and kind is None and got.text.strip() and not _html(got.text):
            self.foreign = True
        if kind == "urlset" and not got.truncated:
            try:
                self.part += sm._locs(got.text)
            except sm.SitemapError:  # адресов больше предела протокола
                pass
        return got


def _dead_links(reader, net: _Net, listed: dict, bad: list[dict], pages: dict, links: dict) -> dict:
    """{страница: [ссылки на отсутствующие страницы]} и отметка в pages. Адреса карты сайта проверяет сам круг, здесь
    остальные и прежние мертвые. Прежние первыми, затем вразброс по дням, иначе меню сайта каждый день занимало бы все
    места. Прежняя мертвая ссылка без ответа ничего не закрывает: страница остается под вопросом."""
    known = {r["url"]: {url_key(u) for u in r.get("to") or ()} for r in bad if r["code"] == "dead_link"}
    before = {k for page in links for k in known.get(page, ())}
    gone = {url_key(u) for u, said in pages.items() if said == "not_found"}
    alive = {url_key(u) for u, said in pages.items() if said not in ("not_found", UNKNOWN, DOWN)}
    day = now().date().isoformat()
    ours: dict[tuple[str, str], str] = {}
    for url in (u for found in links.values() for u in found if _worth(u)):
        k = url_key(url)
        if k not in gone and k not in alive and (k in before or k not in listed):
            ours.setdefault(k, url)
    order = sorted(ours, key=lambda k: (k not in before, hashlib.sha256((day + ours[k]).encode()).hexdigest()))
    refused = 0
    try:
        for k in order[:LINKS]:
            if reader.stop:
                break
            if not reader.rules.allowed(ac._target(ours[k])):
                continue
            net.last = None
            reader.read(ours[k])
            status = getattr(net.last, "status", None)
            if getattr(net.last, "code", None) in site_probe.MOVED:
                alive.add(k)  # ведет на другой сайт: страница не пропала
            refused = refused + 1 if status == 403 else 0
            if refused and refused < ac.MAX_ERRORS_IN_ROW:
                reader.stop = None  # закрыта эта страница (вход, админка), а не весь сайт
            if status in (404, 410):
                gone.add(k)
            elif status is not None and status < 400 and not _wall(net.last):
                alive.add(k)
    except ClientTimeout:  # сами страницы уже прочитаны
        pass
    dead = {}
    for page, found in links.items():
        if pages[page] != FINE:
            continue
        keys = {url_key(u): u for u in found}
        to = [u for k, u in keys.items() if k in gone and _worth(u)]
        if to:
            pages[page], dead[page] = "dead_link", to[:MAX_TO]
        elif any(k in keys and k not in alive for k in known.get(page, ())):
            pages[page] = UNKNOWN
    return dead


def _linked(reader, net: _Net, answer, blog: str, host: str) -> bool | None:
    """Ведет ли главная на блог. Ссылки нет, а у сайта есть свой раздел «Блог»: смотрим, не уводит ли он на блог.
    Раздел не ответил, отказал или уводит на другой сайт: не знаем."""
    linked, sections = blog_link.judge(answer, blog, host)
    for url in sections:
        if not reader.rules.allowed(ac._target(url)):
            return None
        reader.sleep(reader.pause)
        try:
            section = net.page(url, ac.PAGE_LIMIT)
        except (site_probe.ProbeError, ClientTimeout):  # время вышло: проход дальше остановится сам
            return None
        if section.status == 429:
            reader.stop = "limited"
        if section.status not in (404, 410) and blog_link.judge(section, blog, host)[0] is not False:
            return None
    return linked


def _worth(url: str) -> bool:
    """Не адрес страницы: почта, которую прячет Cloudflare (без браузера это 404), и заготовка шаблона {{id}}."""
    path = ac._target(url)
    return not path.startswith("/cdn-cgi/") and "{" not in urllib.parse.unquote(path)


def look(site_url: str, bad: list[dict], cursor: str | None, budget: Budget, fetch=None, sleep=time.sleep,
         fresh=(), blog: str | None = None) -> Seen:
    """Прочитать карту сайта и порцию страниц. Базы здесь нет. fresh: адреса недавно вышедших статей. blog: имя блога
    клиента, ссылку на который ищем на главной."""
    scheme, host = site_probe.parse_url(site_url)[:2]
    net = _Net(fetch, host, budget, sleep)
    pages: dict[str, str] = {}
    links: dict[str, list] = {}
    dead: dict[str, list] = {}
    listed: dict = {}
    linked = None
    urls, map_error, error, home = None, None, None, "%s://%s/" % (scheme, host)
    reader = site_index.Reader(net.page, scheme, host, sleep)
    try:
        try:
            urls, host = _sitemap(scheme, host, net.map, budget.child(SITEMAP_LIMIT))
            reader.home_host = host
        except sm.SitemapError as e:
            map_error = e.code
        listed = urls if urls is not None else _own(net.part, host)
        home = listed.get(url_key(home), "%s://%s/" % (scheme, host))
        if reader.open():
            refused = 0
            again, new = plan(listed, home, still(bad, urls, home), cursor, fresh)
            for url in _mixed(again, new):
                if shut(reader.rules, url):
                    said = "blocked"
                elif not reader.rules.allowed(ac._target(url)):
                    said = UNKNOWN  # закрыто только нам
                else:
                    links[url] = reader.read(url).get("links") or []
                    said = judge(url, net.last)
                    refused = refused + 1 if getattr(net.last, "status", None) == 403 else 0
                    if refused and pages.get(home, UNKNOWN) != UNKNOWN and refused < ac.MAX_ERRORS_IN_ROW:
                        reader.stop = None  # главную сайт нам отдал: закрыта эта страница, а не мы
                    if blog and url == home:
                        linked = _linked(reader, net, net.last, blog, host)
                if url == home and url_key(home) not in listed and said in ("redirect", "canonical"):
                    said = FINE  # главной нет в карте сайта: ее переадресация карте не противоречит
                pages[url] = said
                if url in new:
                    cursor = _order(url)
                if reader.stop:
                    break
        error = reader.stop
    except ClientTimeout:
        error = "timeout"
    if links:  # и когда время вышло на страницах: прочитанная без проверки ссылок не значит исправленная
        dead = _dead_links(reader, net, listed, bad, pages, links)
    said = pages.get(home, UNKNOWN)
    if net.wall:
        trouble = None
    elif reader.stop == "robots" or (map_error == "site_unreachable" and said == DOWN):
        trouble = "unreachable"
    elif map_error in ("not_found", "empty", "site_unreachable") and said != UNKNOWN and not net.foreign:
        trouble = "sitemap"
    else:
        trouble = None
    return Seen(pages, urls, home, cursor, "sitemap_" + map_error if map_error else error, trouble,
                net.alive or net.foreign, net.answered, dead, linked)


# ---------- память ----------

def remember(bad: list[dict], seen: Seen, at: str) -> list[dict]:
    """Плохие страницы после прохода. sure: можно сообщать (ошибка сервера только со второго раза подряд)."""
    rows = {r["url"]: dict(r) for r in still(bad, seen.urls, seen.home)}
    for url, said in seen.pages.items():
        row = rows.get(url)
        if row and said in (UNKNOWN, DOWN) and row["code"] != "blocked" and seen.trouble != "unreachable" and (
                datetime.fromisoformat(at) - datetime.fromisoformat(row["known"]) > FORGET):
            del rows[url]
            row = None
        if said == FINE:
            rows.pop(url, None)
        elif said == UNKNOWN or (said == DOWN and (seen.trouble == "unreachable" or row and row["code"] != "blocked")):
            if row:
                row["at"] = at  # ответа нет: прежнее остается, страница уходит в конец очереди
        else:
            code = "blocked" if said == DOWN else said
            if row or url == seen.home or sum(r["code"] == code for r in rows.values()) < MAX_BAD:
                rows[url] = {"url": url, "code": code, "at": at, "known": at, "sure": said != DOWN or row is not None}
                if code == "dead_link":
                    rows[url]["to"] = seen.dead.get(url, [])
    return list(rows.values())


def missing(db: Session, client_id, site: Site) -> set[str]:
    """page_id страниц нынешнего адреса сайта, которые ответили нам 404 или 410."""
    row = db.get(PageCheck, client_id)
    if row is None or row.subject != host_of(site.url):
        return set()
    return {page_id(r["url"]) for r in row.bad if r["code"] == "not_found"}


def opened(db: Session, client_id, site: Site) -> tuple[datetime, bool | None] | None:
    """Последний проход по нынешнему адресу сайта: когда и открылся ли нам сайт. None вместо ответа: не поняли (отказ
    403, защита от роботов, не хватило времени, главная с прежней бедой в этот раз не ответила)."""
    row = db.get(PageCheck, client_id)
    if row is None or row.subject != host_of(site.url):
        return None
    home = next((r for r in row.bad if url_key(r["url"]) == (row.subject, "/")), None)
    if row.trouble == "unreachable" or home and home["code"] in ("blocked", "not_found"):
        return row.run_at, False
    silent = home and home["at"] != home["known"]  # код у главной прежний, но в этот раз она не ответила (remember)
    return row.run_at, True if row.checked and not silent else None


def dead_links(db: Session, client_id, site: Site) -> list[dict]:
    """Где стоят мертвые ссылки: [{"page", "to": [адреса]}]."""
    row = db.get(PageCheck, client_id)
    if row is None or row.subject != host_of(site.url):
        return []
    return [{"page": r["url"], "to": r["to"]} for r in row.bad if r["code"] == "dead_link" and r.get("to")]


def _save(db: Session, client_id, site_url: str, before: PageCheck | None, seen: Seen, blog: str | None) -> bool:
    """Записать итог и причины. False: за время чтения сменился адрес сайта или клиент удален."""
    search_problems.lock(db, client_id)
    if db.scalar(select(Site.url).where(Site.client_id == client_id)) != site_url:
        return False
    at, subject = now(), host_of(site_url)
    row = db.get(PageCheck, client_id, populate_existing=True)
    if row is None:
        row = PageCheck(client_id=client_id)
        db.add(row)
    bad = remember(before.bad if before else [], seen, at.isoformat())
    found: dict[str, int | None] = dict(Counter(r["code"] for r in bad if r["sure"]))
    if seen.trouble and before is not None and before.trouble == seen.trouble:
        found[seen.trouble] = None
    left = {r["code"] for r in bad}

    def gone(code: str) -> bool:
        if code in PAGE_CODES:
            return code not in left
        return seen.trouble != code and (seen.alive if code == "sitemap" else seen.answered)

    row.subject, row.run_at, row.run_error, row.trouble = subject, at, seen.error, seen.trouble
    row.total = len(seen.urls) if seen.urls is not None else None
    row.checked = sum(1 for said in seen.pages.values() if said != UNKNOWN)
    row.bad, row.cursor = bad, seen.cursor
    row.blog_host, row.blog_linked = blog, seen.linked
    db.flush()
    search_problems.sync(db, client_id, ENGINE, subject, found, gone, at)
    db.commit()
    return True


# ---------- проход ----------

def collect_one(factory, client_id, budget: Budget, fetch=None, sleep=time.sleep) -> Counter:
    with factory() as db:
        if service_hold.is_held(db, client_id, service_hold.LIGHT):
            return Counter(held=1)
        site_url = db.scalar(select(Site.url).where(Site.client_id == client_id))
        before = db.get(PageCheck, client_id)
        fresh = list(db.scalars(select(Publication.url).where(
            Publication.client_id == client_id, Publication.channel == "site", Publication.status == "published",
            Publication.url.is_not(None), Publication.published_at > now() - FRESH_FOR)
            .order_by(Publication.published_at.desc()).limit(FRESH)))
        blog = blog_link.open_host(db, client_id)
        db.expunge_all()
        db.rollback()
    if not site_url:
        return Counter(skipped=1)
    if before is not None and before.subject != host_of(site_url):
        before = None  # память о прежнем сайте
    try:
        seen = look(site_url, before.bad if before else [], before.cursor if before else None, budget, fetch, sleep,
                    fresh, blog)
    except site_probe.ProbeError:  # такой адрес сайта не открыть
        return Counter(skipped=1)
    with factory() as db:
        if not _save(db, client_id, site_url, before, seen, blog):
            return Counter(skipped=1)
    counts = Counter({"pages": len(seen.pages), "stopped_" + seen.error if seen.error else "ok": 1})
    if blog:
        counts["blog_link_" + {True: "yes", False: "no", None: "unknown"}[seen.linked]] = 1
    return counts


def run(factory, fetch=None, deadline: float | None = None, hard_stop: float | None = None,
        sleep=time.sleep) -> Counter:
    """Один проход по сайтам, давно не проверенные первыми. Остановленных, скрытых, тестовых и убранных в архив не
    читаем."""
    counts: Counter = Counter()
    deadline = deadline if deadline is not None else time.monotonic() + RUN_DEADLINE
    with run_lock(factory, LOCK_KEY) as got:
        if not got:
            return Counter(busy=1)
        with factory() as db:
            silent = search_problems.silent_ids(db)
            ids = [cid for cid in db.scalars(
                select(Client.id).join(Site, Site.client_id == Client.id).outerjoin(
                    PageCheck, PageCheck.client_id == Client.id)
                .where(or_(PageCheck.run_at.is_(None), PageCheck.run_at <= now() - MIN_GAP))
                .order_by(PageCheck.run_at.asc().nulls_first(), Client.created_at, Client.id)) if cid not in silent]
            db.rollback()
        each_client(ids, deadline, counts, lambda cid: counts.update(
            collect_one(factory, cid, Budget(CHECK_LIMIT, hard_stop), fetch, sleep)), log,
            "Своя проверка страниц: клиент упал (%(error)s)", factory=factory)
    return counts


def failed(counts: Counter) -> bool:
    return bool(counts["client_failed"])
