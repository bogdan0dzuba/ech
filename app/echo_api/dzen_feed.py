"""Лента полных статей для Дзена на сайте клиента (Issue #1928, docs/research/dzen-rss.md): где и готова ли.

Дзен берет ленту только с домена подтвержденного сайта: у блога на поддомене ее кладет генератор (site/lib/dzen.mjs),
у остальных сайтов она лежит по адресу /dzen.xml сайта, если ее туда поставили. Читаем саму ленту, а не свои счетчики:
к заявке важно то, что увидит Дзен. После отказа новая заявка возможна через полгода, поэтому «нет данных» готовностью
не считаем. Число подписчиков канала отсюда не видно. В Дзен не обращаемся, в базу ничего не пишем.
"""
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit
from xml.etree import ElementTree

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import blog, publish_connection, site_probe, wp_credentials
from echo_api.models import Site, now

FILE = "/dzen.xml"
SPARE = "/?echo_dzen=1"  # второй адрес плагина: веб-сервер сайта может не отдать /dzen.xml в WordPress
NEED_ITEMS, NEED_RECENT, NEED_SUBSCRIBERS = 10, 3, 10  # условия Дзена: docs/research/dzen-rss.md
MONTH = timedelta(days=30)
LIMIT = 8 * 1024 * 1024
OK, NOT_FOUND, BROKEN, NO_DATA, NO_SITE = "ok", "not_found", "broken", "no_data", "no_site"
CYRILLIC, BLOG_WAIT = "cyrillic", "blog_wait"
NOTHING = {"items": 0, "recent": 0, "bad": 0}


def by_plugin(db: Session, client_id, url: str | None) -> str | None:
    """Адрес WordPress, если статьи выходят прямо в него: ленту там отдает плагин Echo AI Connect. url: лента сайта."""
    if url is None or publish_connection.status(db, client_id)["kind"] != "wordpress":
        return None
    root, row = url.removesuffix(FILE), wp_credentials.get(db, client_id)
    # WordPress может стоять в подкаталоге: /blog/dzen.xml
    return row.site_url.rstrip("/") if row and row.site_url and wp_credentials.same_site(row.site_url, root) else root


def place(db: Session, client_id) -> tuple[str | None, bool, bool]:
    """(адрес ленты, кладем ли ее мы сами, ждет ли она подключения блога). Блог на поддомене важнее сайта: статьи
    выходят на нем. Пока он не подключен, на его адрес не ходим и настраивать ленту на основном сайте не просим."""
    status, row = publish_connection.status(db, client_id), blog.get(db, client_id)
    if status["kind"] == "blog" and row is not None and row.enabled:
        return "https://%s%s" % (row.host, FILE), True, status["state"] != "connected"
    site = db.scalar(select(Site.url).where(Site.client_id == client_id))
    parts = urlsplit(site or "")
    own = "https://%s%s" % (parts.hostname, FILE) if parts.scheme == "https" and parts.hostname else None
    return own, False, False


def _bare(url: str | None) -> str:
    try:
        return (urlsplit((url or "").strip()).hostname or "").removeprefix("www.")
    except ValueError:
        return ""


def _recent(raw: str | None, at: datetime) -> bool:
    try:
        day = parsedate_to_datetime(raw or "")
        return at - MONTH <= (day if day.tzinfo else day.replace(tzinfo=UTC)) <= at
    except (ValueError, OverflowError):  # чужая лента: дата любая, в том числе с годом больше календаря
        return False


def read(text: str, host: str, at: datetime) -> dict:
    """Что в ленте. bad: статьи со ссылкой на другой домен, без текста или картинки (Дзен может
    отказать) и без отметки noindex: копия попала бы в поиск рядом со страницей сайта."""
    empty = {"state": BROKEN, **NOTHING}
    if "<!DOCTYPE" in text:  # в ленте им делать нечего, а раскрытие сущностей займет память
        return empty
    try:
        root = ElementTree.fromstring(text.lstrip("\ufeff \r\n\t"))
    except (ElementTree.ParseError, ValueError):
        return empty
    if root.tag != "rss":
        return empty
    # одна статья дважды это одна статья
    items = list({(i.findtext("link") or "").strip(): i for i in root.findall("./channel/item")}.values())
    bad = sum(1 for i in items if _bare(i.findtext("link")) != host.removeprefix("www.") or i.find("enclosure") is None
              or "noindex" not in [(c.text or "").strip() for c in i.findall("category")]
              or not (i.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or "").strip())
    recent = sum(1 for i in items if _recent(i.findtext("pubDate"), at))
    return {"state": OK, "items": len(items), "recent": recent, "bad": bad}


def check(url: str | None, fetcher=None) -> dict:
    """Прочитать ленту по сети. fetcher нужен тестам."""
    host = urlsplit(url or "").hostname or ""
    if not host:
        return {"state": NO_SITE, **NOTHING}
    if not host.isascii() or "xn--" in host:  # условие Дзена: ленту с кириллического домена он не берет
        return {"state": CYRILLIC, **NOTHING}
    try:
        r = (fetcher or site_probe.Fetcher(allowed_hosts=site_probe.site_hosts(host))).get(url, LIMIT)
    except site_probe.ProbeError:
        return {"state": NO_DATA, **NOTHING}
    if r.status in (404, 410):
        return {"state": NOT_FOUND, **NOTHING}
    if r.status != 200 or r.truncated:
        return {"state": NO_DATA, **NOTHING}
    found = read(r.text, host, now())
    # сайт без ленты часто отвечает на любой адрес своей страницей: это «ленты нет», а не испорченная лента
    return {"state": NOT_FOUND, **NOTHING} if found["state"] == BROKEN and "<html" in r.text[:5000].lower() else found


def ready(found: dict) -> bool:
    return found["state"] == OK and found["items"] >= NEED_ITEMS and found["recent"] >= NEED_RECENT and not found["bad"]


def address(db: Session, client_id) -> dict:
    """Где лежит лента клиента: {feed, managed, plugin, wait}. plugin: корень WordPress, который ее отдает."""
    url, managed, wait = place(db, client_id)
    plugin = None if managed else by_plugin(db, client_id, url)
    return {"feed": url if plugin is None else plugin + FILE, "managed": managed, "plugin": plugin, "wait": wait}


def fetch(where: dict, reader=check) -> tuple[str | None, dict]:
    """(адрес, что в ленте). Базы не касается: чужой сайт может отвечать долго. У плагина есть второй адрес."""
    found = reader(where["feed"])
    if where["plugin"] is not None and found["state"] in (NOT_FOUND, BROKEN):
        spare = where["plugin"] + SPARE
        other = reader(spare)
        if other["state"] == OK:
            return spare, other
    return where["feed"], found
