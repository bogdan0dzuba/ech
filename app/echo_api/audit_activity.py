"""Сколько компания рассказывает о себе: статьи на сайте и посты в Telegram-канале (отчет для продаж).

Только открытые данные и только у проверки сотрудника. Статьи считаются по датам публикации на страницах, которые уже
прочитал обход (audit_crawl): новых запросов к сайту нет. Канал берется из ссылки на главной, посты и просмотры с
открытой страницы `t.me/s/<канал>`: до MAX_REQUESTS запросов только к t.me, вход и ключ не нужны.
Ноль и «не узнали» это разное: страниц с датой нет, канал закрыт или не ответил: данных нет, а не «не публикуют».
Тексты постов не хранятся: остаются имя канала, числа и дата последнего поста.
"""
import html.parser
import re
import ssl
import time
from datetime import date, datetime, timedelta, timezone

from echo_api import site_probe
from echo_api.site_probe import ProbeError

HOST = "t.me"
WINDOWS = (30, 90)  # дней
MAX_REQUESTS = 4  # на странице около 20 постов
TIMEOUT = 5.0
BUDGET = 15.0  # все запросы к Telegram вместе: больше не вмещает audit_service.STALE_SECONDS
LIMIT = 1024 * 1024
BLOG = re.compile(r"/(blog|blogs|articles?|stati|statii|statji|news|novosti|journal|zhurnal|posts?|tpost|media|poleznoe)(/|$)", re.I)
_CHANNEL = re.compile(r"(?:https?:)?//(?:www\.)?(?:t\.me|telegram\.me)/(?:s/)?([a-z][a-z0-9_]{3,31})/?(?:[?#].*)?", re.I)
_RESERVED = frozenset(("share", "joinchat", "addstickers", "proxy", "socks", "login", "contact", "addlist", "iv", "invoice"))
_VIEWS = re.compile(r"(\d+(?:\.\d+)?)([KM]?)", re.I)


def blog_first(urls: list, _probe=None) -> list:
    """Порядок обхода: главная, затем через одну страницы похожих на блог разделов и остальные. Дат без статей не
    увидеть, а отчету нужны и обычные страницы."""
    head, rest = urls[:1], urls[1:]
    blog = [u for u in rest if BLOG.search(u)]
    other = [u for u in rest if not BLOG.search(u)]
    out = list(head)
    for n in range(max(len(blog), len(other))):
        out += blog[n:n + 1] + other[n:n + 1]
    return out


def channel_of(links) -> str | None:
    """Первый похожий на канал адрес из ссылок. Боты и служебные адреса пропускаются; чат это, канал или человек, по
    ссылке не видно: у человека на странице не будет постов."""
    for href in links or ():
        found = _CHANNEL.fullmatch(href.strip()) if isinstance(href, str) else None
        name = found.group(1).lower() if found else ""
        if name and name not in _RESERVED and not name.endswith("bot"):
            return name
    return None


def _date(value) -> date | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date() if isinstance(value, str) else None
    except ValueError:
        return None


def articles(crawl: dict, today: date) -> dict | None:
    """Число статей по датам на прочитанных страницах. None: ни на одной странице нет даты публикации."""
    pages = [p for p in crawl.get("pages") or [] if isinstance(p, dict)]
    dates = [d for p in pages if (p.get("status") or 999) < 400 and (d := _date(p.get("published"))) and d <= today]
    if not dates:
        return None
    return {**{"d%d" % n: sum(d > today - timedelta(days=n) for d in dates) for n in WINDOWS}, "last": max(dates).isoformat(),
            "dated": len(dates), "whole": crawl.get("status") == "ok" and crawl.get("stop") is None}


class _Feed(html.parser.HTMLParser):
    """Страница t.me/s: посты [номер, дата, просмотры]."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.posts: list[list] = []
        self._views = False

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        number = a.get("data-post", "").rpartition("/")[2]
        if number.isascii() and number.isdigit() and len(number) < 12:
            self.posts.append([int(number), None, None])
        elif self.posts and tag == "time" and self.posts[-1][1] is None and "datetime" in a:
            self.posts[-1][1] = _date(a["datetime"])
        self._views = "tgme_widget_message_views" in a.get("class", "").split()

    def handle_data(self, data):
        found = _VIEWS.fullmatch(data.strip()) if self._views and self.posts else None
        if found:
            self.posts[-1][2] = int(float(found.group(1)) * {"": 1, "K": 1000, "M": 1_000_000}[found.group(2).upper()])
        self._views = False


def default_fetch(url: str) -> str:
    fetcher = site_probe.Fetcher(site_probe.resolve, site_probe.connect, ssl.create_default_context(), time.monotonic,
                                 allowed_hosts=frozenset((HOST,)), max_redirects=1)
    fetcher.deadline = time.monotonic() + TIMEOUT
    response = fetcher.get(url, LIMIT)
    if response.status != 200:
        raise ProbeError("bad_response", "Telegram ответил %d" % response.status)
    return response.text


def telegram(name: str | None, today: date, fetch=default_fetch, clock=time.monotonic) -> dict:
    """status: none (ссылки на канал на главной нет), closed (открытых постов нет), no_data (не ответил), ok."""
    if name is None:
        return {"status": "none"}
    posts: dict[int, list] = {}
    since, started, whole = today - timedelta(days=WINDOWS[0]), clock(), False
    for _ in range(MAX_REQUESTS):
        if clock() - started > BUDGET - TIMEOUT:
            break
        feed = _Feed()
        try:
            feed.feed(fetch("https://%s/s/%s%s" % (HOST, name, "?before=%d" % min(posts) if posts else "")))
        except ProbeError:
            if posts:
                break  # часть постов уже есть: число станет «не меньше»
            return {"status": "no_data", "channel": name}
        new = {n: [d, v] for n, d, v in feed.posts if d is not None and n not in posts}
        posts.update(new)
        whole = not new or min(posts) <= 1 or min(d for d, _v in posts.values()) <= since
        if whole:
            break
    if not posts:
        return {"status": "closed", "channel": name}
    recent = [v for d, v in posts.values() if since < d <= today]
    # у свежего поста просмотры еще копятся, а вилку портит один вирусный: берем середину, от 25 до 75 %
    views = sorted(v for d, v in posts.values() if v is not None and d < today - timedelta(days=1))
    return {"status": "ok", "channel": name, "d30": len(recent), "whole": whole,
            "last": max(d for d, _v in posts.values()).isoformat(),
            "views": [views[len(views) // 4], views[len(views) * 3 // 4]] if len(views) >= 5 else None}


def collect(crawl: dict, fetch=default_fetch, today: date | None = None) -> dict:
    day = today or datetime.now(timezone(timedelta(hours=3))).date()
    read = crawl.get("status") == "ok" and bool(crawl.get("pages"))
    home = crawl["pages"][0] if read else {}
    known = read and (home.get("status") or 999) < 400
    return {"articles": articles(crawl, day) if read else None,
            "telegram": telegram(home.get("telegram"), day, fetch) if known else {"status": "no_data"}}
