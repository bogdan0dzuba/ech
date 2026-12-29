"""Индекс страниц сайта для стратегии (Issue #624, A9-02, решение 137 предв., docs/STRATEGY.md, раздел 3а).

Обход плана оптимизации видит не больше 100 страниц (audit_crawl.MAX_PAGES), поэтому у сайта больше 100 страниц
индекс был неполным всегда, и каждая тема без совпадения получала «нужна проверка». Здесь индекс строится из карты
сайта целиком (до audit_crawl.MAX_SITEMAP_URLS адресов), страниц обхода и ссылок без запроса со всех прочитанных страниц
(список пополняется при дочитывании, всего до MAX_TARGETS адресов); title и h1 дочитываются постранично между запусками
(site_index_service). Индекс полный, когда карта сайта прочитана целиком, по каждому адресу списка есть окончательный
ответ и ни одна своя ссылка прочитанных страниц не потеряна (вне списка, глубже предела пути, страница прочитана не
вся): иначе своя страница вне карты сайта дала бы ложную «новую».

Здесь чистые функции и чтение одной страницы. Базы нет, сеть только через fetch: тот же Fetcher и те же правила, что
у обхода (только свой сайт, robots.txt, пауза и Crawl-delay, стоп на 403 и 429 и на серии ошибок).
"""
import time
import urllib.parse

from echo_api import audit_crawl as ac
from echo_api import site_probe
from echo_api.site_probe import ProbeError

MAX_TARGETS = ac.MAX_SITEMAP_URLS + ac.MAX_PAGES + 200  # адресов в списке индекса всего (карта, обход, ссылки)
MAX_URL = 2000  # длиннее адрес не хранится (ключ строки): список считается обрезанным
TITLE, H1 = 300, 120
# окончательный ответ: адрес проверен, своя страница там или ее нет. «unreadable» (401, 403, 408, 429, 5xx, сбой сети):
# страница может существовать, адрес читается снова в следующем проходе, индекс с ним неполный
FINAL = frozenset({"page", "gone", "file", "offsite", "robots"})
KINDS = FINAL | {"unreadable"}
_UNREADABLE = frozenset({401, 403, 408, 429})
# «почти полный» индекс (решение 1287): пробелов (ссылок не видно, адресов без ответа) не больше доли 1/NEAR_SHARE
# списка; один невидимый хвост страницы допустим и на маленьком сайте, если это не главная (на ней ссылки всего
# сайта); адрес без ответа на маленьком сайте недопустим
NEAR_SHARE = 20


def key(url):
    """Адрес страницы для сравнения: без схемы, www и слеша в конце (как site_plan._key)."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
    except ValueError:
        return url
    if host.startswith("www."):
        host = host[4:]
    return "%s%s%s" % (host, (parts.path or "/").rstrip("/") or "/", "?" + parts.query if parts.query else "")


def _text(value, limit):
    """title и h1 одной строкой без управляющих знаков (они ушли бы в site-pages.tsv и в промпт генерации)."""
    if not isinstance(value, str):
        return None
    value = " ".join(value.replace("\x00", " ").split())
    value = "".join(ch for ch in value if ch.isprintable())
    return value[:limit] or None


class _List:
    """Список адресов индекса без повторов (по key) с пределом MAX_TARGETS. cut: адрес не вошел, индекс неполный."""

    def __init__(self, urls=()):
        self.urls, self.seen, self.cut = [], set(), False
        for u in urls:
            self.add(u)

    def add(self, url) -> bool:
        if not isinstance(url, str) or not url:
            return False
        k = key(url)
        if k in self.seen:
            return False
        if len(url) > MAX_URL or len(self.urls) >= MAX_TARGETS:
            self.cut = True  # адрес не войдет в индекс: индекс неполный
            return False
        self.seen.add(k)
        self.urls.append(url)
        return True


def _links(row) -> list:
    row = row or {}
    return [u for u in row.get("links") or [] if isinstance(u, str)] if row.get("kind") == "page" else []


def extend(lst: "_List", rows: dict, start: int = 0) -> list:
    """Пополнить список ссылками прочитанных страниц (с адреса start, включая добавленные по ходу): страница, которой
    нет в карте сайта и на которую ведет своя ссылка, тоже своя. Возвращает добавленные адреса."""
    added, i = [], start
    while i < len(lst.urls):
        for u in _links(rows.get(lst.urls[i])):
            if lst.add(u):
                added.append(u)
        i += 1
    return added


def targets(crawl) -> dict | None:
    """Список адресов индекса из обхода плана оптимизации (режим detail): сначала адреса карты сайта по порядку, затем
    страницы обхода и их ссылки на свой сайт без запроса (фильтры и сортировки это варианты страниц, а не страницы).
    None: обход не дал данных, индекс не трогаем."""
    if not isinstance(crawl, dict) or crawl.get("status") != "ok" or "sitemap_state" not in crawl:
        return None
    lst = _List()
    for u in crawl.get("sitemap_urls") or []:
        lst.add(u)
    sitemap_count = len(lst.urls)
    pages = [p for p in crawl.get("pages") or [] if isinstance(p, dict) and isinstance(p.get("url"), str)]
    for p in pages:
        lst.add(p.get("requested") or p["url"])
    for p in pages:
        for u in p.get("links") or []:
            if isinstance(u, str) and "?" not in u:
                lst.add(u)
    urls, cut = lst.urls, lst.cut
    state = crawl.get("sitemap_state")
    return {"urls": urls, "sitemap_count": sitemap_count, "cut": cut,
            "sitemap_state": state if state in ("complete", "partial", "none") else "partial"}


def own_links(base, hrefs, home_host) -> tuple[list, int]:
    """Ссылки страницы -> (свои адреса без запроса, число своих ссылок, которые не проверить: глубже предела пути).
    Ссылки с запросом это варианты страниц (фильтры, сортировки), индекс их не берет и не считает потерей."""
    hosts = site_probe.site_hosts(home_host)
    out, seen, cut = [], set(), set()
    for href in hrefs or []:
        if not isinstance(href, str):
            continue
        n = ac.normalize(base, href, hosts, home_host, cut=cut)
        if n and "?" not in n and n not in seen:
            seen.add(n)
            out.append(n)
    return out, sum(1 for c in cut if "?" not in c)


def page_row(status, error=None, final_url=None, title=None, h1=None, noindex=False, links=None, lost=0) -> dict:
    """Вид ответа по адресу, как его понимает индекс (те же коды, что у полноты обхода, docs/STRATEGY.md, раздел 3а).
    У страницы: links (свои адреса без запроса, до audit_crawl.MAX_DETAIL_LINKS) и lost (своих ссылок не видно)."""
    if status is None:
        return {"kind": "offsite" if error in ac.OFFSITE_ERRORS else "unreadable", "status": None}
    if error == "limited" or status in _UNREADABLE or status >= 500:
        return {"kind": "unreadable", "status": status}
    if status >= 400:
        return {"kind": "gone", "status": status}  # 404, 410 и прочие 4xx: страницы нет
    links = [u for u in links or [] if isinstance(u, str)]
    lost = int(lost or 0) + max(0, len(links) - ac.MAX_DETAIL_LINKS)
    return {"kind": "page", "status": status, "final_url": (final_url or "")[:MAX_URL] or None,
            "title": _text(title, TITLE), "h1": _text(h1, H1), "noindex": bool(noindex),
            "links": links[:ac.MAX_DETAIL_LINKS], "lost": min(lost, 32767)}


def crawl_rows(crawl) -> dict:
    """Ответы, уже полученные обходом плана: {адрес: строка}. Файлы и закрытые robots.txt обход в pages не кладет,
    их прочитает проход дочитывания."""
    out = {}
    for p in (crawl or {}).get("pages") or []:
        if not isinstance(p, dict) or not isinstance(p.get("url"), str):
            continue
        url = p.get("requested") or p["url"]
        status = p.get("status") if isinstance(p.get("status"), int) else None
        links = [u for u in p.get("links") or [] if isinstance(u, str) and "?" not in u]
        # обход до этой правки не считал потерянные ссылки: без поля страница считается прочитанной не вся
        lost = p.get("links_lost") if isinstance(p.get("links_lost"), int) else 1
        out[url] = page_row(status, p.get("error"), p["url"], p.get("title"), p.get("h1_text"), p.get("noindex"),
                            links, lost)
    return out


class Reader:
    """Чтение адресов индекса по одному. robots.txt читается один раз (open), между запросами пауза не меньше
    audit_crawl.PAUSE и Crawl-delay сайта; сайт, который просит паузу больше audit_crawl.MAX_DELAY, не читается.
    stop: почему читать дальше нельзя (robots, delay, limited, errors) или None."""

    def __init__(self, fetch, scheme, home_host, sleep=time.sleep):
        self.fetch, self.scheme, self.home_host, self.sleep = fetch, scheme, home_host, sleep
        self.rules, self.stop, self.errors, self.pause = None, None, 0, ac.PAUSE

    def open(self) -> bool:
        rules, _robots, unavailable = ac.read_robots(self.fetch, self.scheme, self.home_host)
        if unavailable:
            self.stop = "robots"  # RFC 9309, 2.3.1.4: robots.txt недоступен, сайт закрыт для обхода
            return False
        delay = rules.delay()
        if delay > ac.MAX_DELAY:
            self.stop = "delay"
            return False
        self.rules, self.pause = rules, max(ac.PAUSE, delay)
        return True

    def _error(self) -> None:
        self.errors += 1
        if self.errors >= ac.MAX_ERRORS_IN_ROW:
            self.stop = "errors"

    def read(self, url) -> dict:
        if not self.rules.allowed(ac._target(url)):
            return {"kind": "robots", "status": None}
        self.sleep(self.pause)  # пауза и перед первым адресом: перед ним был запрос robots.txt
        try:
            r = self.fetch(url, ac.PAGE_LIMIT)
        except ProbeError as error:
            if error.code not in ac.OFFSITE_ERRORS:
                self._error()
            return page_row(None, error.code)
        if r.status in (403, 429):
            self.stop = "limited"  # сайт ограничивает запросы: дальше не идем
            return page_row(r.status, "limited")
        if r.status >= 500 or r.status in (401, 408):  # 401: сайт за паролем, серия таких ответов останавливает проход
            self._error()
            return page_row(r.status)
        self.errors = 0
        if r.status >= 400:
            return page_row(r.status)
        kind = (r.header("content-type") or [""])[0].lower()
        if kind and "html" not in kind:
            return {"kind": "file", "status": r.status}
        if r.url != url and not self.rules.allowed(ac._target(r.url)):
            return {"kind": "robots", "status": r.status}  # переадресация на закрытый robots.txt адрес
        page = ac.parse_page(r.url, r)
        try:
            base = urllib.parse.urljoin(r.url, page["links_base"]) if page.get("links_base") else r.url
        except ValueError:
            base = r.url
        links, lost = own_links(base, page.get("links"), self.home_host)
        lost += page.get("links_unread") or 0  # страница прочитана не вся или ссылок больше предела
        return page_row(r.status, None, r.url, page.get("title"), page.get("h1_text"), page.get("noindex"), links, lost)


def summary(state: dict | None, rows: dict) -> dict | None:
    """Полнота индекса. state: {urls, sitemap_count, sitemap_state, cut}; rows: {адрес: строка}. Полный: карта сайта
    есть и прочитана целиком, список не обрезан, по каждому адресу списка окончательный ответ. Страницы индекса:
    строки «page» адресов списка (с noindex тоже: дубль темы со своей страницей от noindex не зависит).
    near: индекс неполный, но карта сайта прочитана целиком, список не обрезан, каждый адрес прочитан или спрошен, а
    пробелов мало (NEAR_SHARE)."""
    if not state:
        return None
    urls = list(state.get("urls") or [])
    listed, inside, listed_links = {key(u) for u in urls}, set(urls), True
    done = unreadable = lost = 0
    home_cut = False
    pages, seen = [], set()
    for url in urls:
        row = rows.get(url)
        kind = row.get("kind") if row else None
        if kind in FINAL:
            done += 1
        elif kind == "unreadable":
            unreadable += 1
        if kind == "page":
            lost += int(row.get("lost") or 0)
            # главная; адрес вида «/p?next=/» тоже считается ею, это осторожная сторона
            home_cut = home_cut or (bool(row.get("lost")) and key(url).endswith("/"))
            if listed_links:  # одни и те же ссылки стоят на каждой странице: каждый адрес разбирается один раз
                new = set(_links(row)) - inside
                inside |= new
                listed_links = all(key(u) in listed for u in new)
            address = row.get("final_url") or url
            k = key(address)
            if k not in seen:
                seen.add(k)
                pages.append({"url": address, "title": row.get("title"), "h1": row.get("h1"),
                              "noindex": bool(row.get("noindex"))})
    sitemap = int(state.get("sitemap_count") or 0)
    cut = bool(state.get("cut")) or not listed_links  # ссылка вне списка: список пополнится только до предела
    complete = (state.get("sitemap_state") == "complete" and sitemap > 0 and not cut and lost == 0
                and done == len(urls))
    share = len(urls) // NEAR_SHARE
    near = (not complete and state.get("sitemap_state") == "complete" and sitemap > 0 and not cut
            and done + unreadable == len(urls) and unreadable <= share and lost + unreadable <= max(1, share)
            and not (home_cut and not share))
    return {"complete": complete, "near": near, "total": len(urls), "sitemap": sitemap,
            "sitemap_state": state.get("sitemap_state"), "cut": cut, "read": done, "unreadable": unreadable,
            "lost": lost, "pending": len(urls) - done - unreadable, "pages": pages}
