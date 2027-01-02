"""Сколько компания рассказывает о себе: статьи на сайте и посты в Telegram-канале (отчет для продаж).

Только открытые данные. Статьи считаются по датам публикации на страницах, которые уже
прочитал обход (audit_crawl): новых запросов к сайту нет. Канал берется из ссылок на главной (до MAX_CHANNELS), посты и просмотры с
открытой страницы `t.me/s/<канал>`: до MAX_REQUESTS запросов только к t.me, вход и ключ не нужны.
Ноль и «не узнали» это разное: страниц с датой нет, канал закрыт или не ответил: данных нет, а не «не публикуют».
Имя без открытых постов не хранится: это может быть человек. Записи ВКонтакте читает vk_reader.
Тексты постов не хранятся: остаются имя канала, числа и дата последнего поста.
"""
import html.parser
import logging
import re
import ssl
import time
import urllib.parse
from datetime import date, datetime, timedelta, timezone

from echo_api import site_probe, vk_reader
from echo_api.site_probe import ProbeError

HOST = "t.me"
WINDOWS = (30, 90)  # дней
MAX_REQUESTS = 6  # на странице около 20 постов
MAX_CHANNELS = 3  # ссылок с главной: первая бывает на человека, а не на канал
TIMEOUT = 5.0
BUDGET = 15.0  # все запросы к Telegram вместе: больше не вмещает audit_service.STALE_SECONDS
LIMIT = 1024 * 1024
BLOG = re.compile(r"/(blog|blogs|articles?|stati|statii|statji|news|novosti|journal|zhurnal|posts?|tpost|media|poleznoe|sovety"
                  r"|блог|статьи|новости|советы|полезное)(/|$)", re.I)
_LISTING = re.compile(r"/page/\d+/?$|[?&](page|paged|pagen_\d+)=\d+", re.I)  # листание: не статья
log = logging.getLogger(__name__)
MSK = timezone(timedelta(hours=3))
_CHANNEL = re.compile(r"(?:https?:)?//(?:www\.)?(?:t\.me|telegram\.me)/(?:s/)?([a-z][a-z0-9_]{3,31})(/\d+)?/?(?:[?#].*)?", re.I)
_RESOLVE = re.compile(r"tg://resolve/?\?(?:.*&)?domain=([a-z][a-z0-9_]{3,31})(?=&|$)", re.I)  # без хвоста: иначе перебор
_INVITE = re.compile(r"(?:(?:https?:)?//(?:www\.)?(?:t\.me|telegram\.me)/(?:\+|joinchat/|c/\d)|tg://join\?).*", re.I)
_RESERVED = frozenset(("share", "joinchat", "addstickers", "proxy", "socks", "login", "contact", "addlist", "iv", "invoice"))
_VIEWS = re.compile(r"(\d+(?:\.\d+)?)([KM]?)", re.I)


def blog_first(urls: list, probe=None) -> list:
    """Порядок обхода: главная, затем через одну страницы похожих на блог разделов и остальные. Дат без статей не
    увидеть, а отчету нужны и обычные страницы. Свежие статьи раньше
    старых: по дню правки из карты сайта, а без него с обоих концов списка (новые бывают и в начале, и в конце)."""
    lastmod = (probe or {}).get("lastmod") or {}
    head, rest = urls[:1], urls[1:]
    kind = {u: 0 if not (found := _blog(u)) else 2 if found.string[found.end():].strip("/") else 1 for u in rest}
    inside = [u for u in rest if kind[u] == 2]
    ends = [u for pair in zip(inside, reversed(inside), strict=True) for u in pair][:len(inside)]
    blog = [u for u in rest if kind[u] == 1] + sorted(ends, key=lambda u: lastmod.get(u, ""), reverse=True)
    other = [u for u in rest if not kind[u]]
    out = list(head)
    for n in range(max(len(blog), len(other))):
        out += blog[n:n + 1] + other[n:n + 1]
    return out


def _blog(url: str) -> re.Match | None:
    return BLOG.search(urllib.parse.unquote(url))


def in_blog(url: str) -> bool:
    """Страница внутри раздела статей, а не сам раздел."""
    found = _blog(url)
    return bool(found and found.string[found.end():].strip("/"))


def is_listing(url: str) -> bool:
    """Вторая и следующие страницы списка: /page/2, ?PAGEN_1=2."""
    return bool(_LISTING.search(url))


def _nothing_fresh_left(crawl: dict, today: date) -> bool:
    """Обход остановился на пределе, но карта сайта прочитана вся и свежих статей среди непрочитанного нет. Адрес вне
    карты может быть статьей, даже если не похож на блог. Карте верим, пока прочитанные статьи ей не противоречат."""
    if crawl.get("status") != "ok" or crawl.get("stop") not in (None, "cap", "budget") or not crawl.get("sitemap_complete"):
        return False
    since = (today - timedelta(days=WINDOWS[0] + 1)).isoformat()
    lastmod = crawl.get("lastmod") or {}
    for p in crawl.get("pages") or ():
        day, address = _date(p.get("published")), urllib.parse.urlsplit(p.get("url") or "")
        if day and (address.path.strip("/") or address.query) and day.isoformat() > lastmod.get(p["url"], ""):
            return False  # статьи нет в карте или она вышла позже дня своей «правки»: о статьях карта не знает
    return all(day < since if day else day is False and _LISTING.search(url)
               for url, day in crawl.get("unread") or ())


def channels_of(links) -> list[str]:
    """Похожие на канал адреса из ссылок. Боты и служебные адреса пропускаются; чат это, канал или человек, по
    ссылке не видно: у человека на странице не будет постов. Ссылки на отдельный пост в конце: пост бывает чужой."""
    out: list[str] = []
    texts = [href.strip() for href in links or () if isinstance(href, str)]
    matches = [_CHANNEL.fullmatch(x) or _RESOLVE.match(x) for x in texts]
    for found in sorted(matches, key=lambda m: bool(m and m.re is _CHANNEL and m.group(2))):
        name = found.group(1).lower() if found else ""
        if name and name not in _RESERVED and not name.endswith("bot") and name not in out:
            out.append(name)
    return out[:20]


def has_invite(links) -> bool:
    """Приглашение без имени канала: ссылка на Telegram есть, но постов по ней снаружи не посмотреть."""
    return any(isinstance(href, str) and _INVITE.fullmatch(href.strip()) for href in links or ())


_END = r"/?(?:[?#].*)?$"  # только страница площадки, не запись внутри нее
# запись, товар или служебный адрес это не страница компании; photo24 и news-okna это имена компаний
_VK_OTHER = (r"(?!(?:share|away|login|feed|terms|privacy|search|im|video|clips|market|groups|dev|business|widget_\w+"
             r"|\w+\.php|app\d+)(?:[/?#]|$)|(?:wall|photo|clip|video|topic|album|market|doc|app|audio)s?(?:-\d|\d+_\d))")
_DZEN_OTHER = (r"(?!(?:share|help|news|video|shorts|search|away|legal|articles|about|profile|editor|subscriptions|live)"
               r"(?:[/?#]|$))")
_PLATFORMS = (
    ("vk", r"(?:m\.)?vk\.(?:com|ru|me)|vkontakte\.ru",
     r"(?:im\?(?:.*&)?sel=-\d|(?:write-\d+|" + _VK_OTHER + r"[a-z0-9_.]{2,})" + _END + ")"),  # write-1: написать сообществу
    ("dzen", r"(?:m\.)?dzen\.ru|zen\.yandex\.(?:ru|com)",
     r"(?:(?:media/)?id/\w+|(?:media/)?" + _DZEN_OTHER + r"[\w.-]{2,})" + _END),
    ("threads", r"threads\.(?:net|com)", r"@[\w.]+" + _END),
)


def platforms_of(links) -> list[str]:
    """Площадки, на которые ведут ссылки: сами адреса не храним, посты там не считаем."""
    texts = [href.strip() for href in links or () if isinstance(href, str)]
    return [name for name, host, path in _PLATFORMS
            if any(re.match(r"(?:https?:)?//(?:www\.)?(?:%s)/%s" % (host, path), x, re.I) for x in texts)]


_VK_NAME = re.compile(r"(?:https?:)?//(?:www\.)?(?:%s)/(?:write-(\d+)|im\?(?:.*&)?sel=-(\d+)|([a-z0-9_.]+))" % _PLATFORMS[0][1], re.I)


_VK_PAGES = frozenset(("about", "apps", "blog", "support", "rtrg", "terms", "privacy", "feed", "dev", "business"))  # самого ВКонтакте


def vk_names(links) -> list[str]:
    """Адреса сообществ из ссылок. Кнопка «Написать» называет номер сообщества: это club<номер>."""
    out: list[str] = []
    for href in links or ():
        found = _VK_NAME.match(href.strip()) if isinstance(href, str) and platforms_of([href]) == ["vk"] else None
        if found:
            name = found[3].lower() if found[3] else "club" + (found[1] or found[2])
            if name not in out and name not in _VK_PAGES and not re.fullmatch(r"(?:id|write)\d+", name):  # это человек
                out.append(name)
    return out[:20]


def _own_first(names: list[str], url: str) -> list[str]:
    """Сначала похожие на домен: в подвале бывает и канал студии, сделавшей сайт."""
    host = (urllib.parse.urlsplit(url).hostname or "").removeprefix("www.").rpartition(".")[0]
    label = re.sub(r"[^a-z0-9]", "", host.rpartition(".")[2])
    return sorted(names, key=lambda n: len(label) < 4 or label not in n.replace("_", ""))[:MAX_CHANNELS]


def _date(value) -> date | None:
    """День по Москве; время без пояса берем как есть."""
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else None
    except ValueError:
        return None
    return (moment.astimezone(MSK) if moment.tzinfo else moment).date() if moment else None


def _address(page: dict) -> tuple:
    """Один адрес у копий страницы: canonical, иначе свой. Canonical на главную у всех страниц это ошибка сайта."""
    url = page.get("url") or ""
    for candidate in (page.get("canonical"), url):
        try:
            parts = urllib.parse.urlsplit(urllib.parse.urljoin(url, candidate or ""))
        except ValueError:
            continue
        if candidate and parts.path.strip("/"):
            return (parts.netloc.lower().removeprefix("www."), parts.path.rstrip("/"), parts.query)
    return (url,)


def _walked_whole(crawl: dict) -> bool:
    return (crawl.get("status") == "ok" and crawl.get("stop") is None
            and not any(crawl.get(k) for k in ("skipped_by_robots", "links_lost", "sitemap_lost")))


def articles(crawl: dict, today: date) -> dict | None:
    """Число статей по датам на прочитанных страницах. None: ни на одной странице нет даты публикации. whole: прочитан
    весь сайт и в блоге нет страниц без даты; иначе число это «не меньше». read_all:
    свежих статей с датой среди непрочитанного нет, могли остаться только страницы без даты."""
    pages = crawl.get("pages") or []
    dated, whole = {}, _walked_whole(crawl)
    read_all = whole or _nothing_fresh_left(crawl, today)
    for p in pages:
        code = p.get("status") or 999
        address = urllib.parse.urlsplit(p.get("url") or "")
        if code < 400 and not address.path.strip("/") and not address.query:  # /?p=123 это статья WordPress
            continue  # главная не статья, даже с такой разметкой
        day = _date(p.get("published")) if code < 400 else None
        if day and day <= today + timedelta(days=1):  # на востоке страны уже завтра
            dated[_address(p)] = day
        elif code not in (404, 410) and (code >= 400 or in_blog(p.get("url") or "") or p.get("js_shell")):
            whole = False
            read_all = read_all and code < 400 and not p.get("js_shell")
    dates = list(dated.values())
    if not dates:
        return None
    return {**{"d%d" % n: sum(d > today - timedelta(days=n) for d in dates) for n in WINDOWS}, "last": max(dates).isoformat(),
            "dated": len(dates), "whole": whole, "read_all": read_all}


class _Feed(html.parser.HTMLParser):
    """Страница t.me/s: посты [номер, дата, просмотры]. Просмотры чужого поста (репоста) не берем: они не канала."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.posts: list[list] = []
        self._views = self._foreign = False
        self.lowest: int | None = None  # вместе со служебными записями

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        classes = a.get("class", "").split()
        number = a.get("data-post", "").rpartition("/")[2]
        if number.isascii() and number.isdigit() and len(number) < 12:
            self.lowest = min(int(number), self.lowest or int(number))
            self._foreign = False
            if "service_message" not in classes:  # «канал создан», «название изменено»
                self.posts.append([int(number), None, None])
        elif self.posts and tag == "time" and self.posts[-1][1] is None and "datetime" in a:
            self.posts[-1][1] = _date(a["datetime"])
        self._foreign = self._foreign or "tgme_widget_message_forwarded_from" in classes
        self._views = "tgme_widget_message_views" in classes and not self._foreign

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
    if response.truncated:
        raise ProbeError("bad_response", "страница Telegram прочитана не вся")
    return response.text


def telegram(names: list[str], today: date, fetch=default_fetch, clock=time.monotonic) -> dict:
    """status: none (ссылки на канал на главной нет), closed (открытых постов нет), no_data (не ответил), ok."""
    if not names:
        return {"status": "none"}
    started, left = clock(), MAX_REQUESTS
    for name in names:
        out, left = _channel(name, today, fetch, clock, started, left)
        if out["status"] != "closed":
            return out  # не ответил: следующий канал бывает чужим, вместо своего его не ставим
    return {"status": "closed"}


def _channel(name: str, today: date, fetch, clock, started, left: int) -> tuple[dict, int]:
    posts: dict[int, list] = {}
    since, whole, before, asked = today - timedelta(days=WINDOWS[0]), False, None, False
    while left:
        if clock() - started > BUDGET - TIMEOUT:
            break
        feed, left = _Feed(), left - 1
        try:
            feed.feed(fetch("https://%s/s/%s%s" % (HOST, name, "?before=%d" % before if before else "")))
        except ProbeError:
            break  # часть постов может уже быть: число станет «не меньше»
        asked = True
        new = {n: [d, v] for n, d, v in feed.posts if d is not None and n not in posts}
        posts.update(new)
        before = min(feed.lowest or before or 1, before or feed.lowest or 1)
        whole = bool(posts) and (before <= 1 or min(d for d, _v in posts.values()) <= since)
        if whole or not new:
            break
    if not posts:
        return {"status": "closed" if asked else "no_data"}, left
    recent = [v for d, v in posts.values() if since < d]
    # просмотры старых постов копились годами, нынешними их не назвать; у свежего поста просмотры еще копятся, а вилку портит один вирусный: берем середину, от 25 до 75 %
    views = sorted(v for d, v in posts.values() if v is not None
                   and today - timedelta(days=WINDOWS[1]) < d < today - timedelta(days=1))
    return {"status": "ok", "channel": name, "d30": len(recent), "whole": whole,
            "last": max(d for d, _v in posts.values()).isoformat(),
            "views": [views[len(views) // 4], views[len(views) * 3 // 4]] if len(views) >= 5 else None}, left


def _vk(names: list[str], url: str, today: date, read) -> dict:
    """status: none и статусы vk_reader.activity. Дальше первого сообщества не идем: если оно закрыто или не ответило,
    следующее бывает студии. Пропускаем только личные страницы."""
    out, until = {"status": "none"}, time.monotonic() + vk_reader.BUDGET
    try:
        for n, name in enumerate(_own_first(names, url)):
            out = read(name, today, WINDOWS[0], MSK, until)
            if out["status"] != "not_group":
                # сообщество не по первой ссылке бывает студии: числа с его адресом покажем, вывода о тишине не делаем
                return {**out, "quiet": False} if n and "quiet" in out else out
    except Exception as e:  # noqa: BLE001 - дополнение не должно стирать статьи и Telegram
        log.warning("ВКонтакте не прочитан: %s", type(e).__name__)
        return {"status": "no_data"}
    return out


def collect(crawl: dict, fetch=default_fetch, today: date | None = None, read_vk=None) -> dict:
    """telegram.status еще бывает unread: главную прочитать не удалось или не всю, ссылки на канал не увидели."""
    day = today or datetime.now(MSK).date()
    home = (crawl.get("pages") or [{}])[0]
    if (home.get("status") or 999) >= 400 or home.get("response_class", "ok") != "ok":
        home = {}  # ошибка или заглушка защиты: ссылок на настоящей главной мы не видели
    names, communities = home.get("telegram"), home.get("vk")
    seen, whole = home.get("platforms") or [], home.get("links_whole")
    found = articles(crawl, day)
    # статей с датой не нашли, но прочитали не весь сайт: они могли остаться среди непрочитанных страниц
    cut = found is None and crawl.get("status") == "ok" and not (_walked_whole(crawl) or _nothing_fresh_left(crawl, day))
    return {"articles": found, **({"site_cut": True} if cut else {}),
            # True: ссылка на главной есть, False: нет, None: главную прочитали не всю
            "platforms": {name: name in seen or (False if whole else None) for name, _host, _path in _PLATFORMS},
            "telegram": {"status": "unread"} if names is None
            else telegram(_own_first(names, home.get("url") or ""), day, fetch),
            "vk": _vk(communities, home.get("url") or "", day, read_vk or vk_reader.activity)
            if communities or home.get("links_whole") else {"status": "unread"}}
