"""Ссылки статьи на страницы ее же сайта перед отправкой (решение 1951, docs/CONTENT-QUALITY.md).

Статья со ссылкой на отсутствующую страницу на сайт не уходит. Мертвой считается только страница, на которую сайт
ответил 404 или 410: молчание, отказ роботу и ошибка сервера ничего не говорят о странице и статью не держат.
"""
import html.parser
import time
from urllib.parse import urljoin, urlsplit

from echo_api import site_probe

GONE = (404, 410)
MAX_LINKS = 40
ONE_TIME, ALL_TIME = 8.0, 45.0  # секунд на страницу и на статью: публикатору на всю попытку три минуты


class _Links(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hrefs: list[str] = []

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get("href") if tag == "a" else None
        if href and href.strip():
            self.hrefs.append(href.strip())


def _host(url: str) -> str:
    try:
        name = urlsplit(url).hostname or ""
        return name.encode("idna").decode().lower().rstrip(".") if len(name) <= 253 else ""
    except (ValueError, UnicodeError):
        return ""


def of(article_html: str, slug: str, site_url: str, blog_host: str = "") -> list[str]:
    """Адреса страниц своего сайта, его поддоменов и блога, на которые ведет статья, без повторов. Ссылка от корня
    считается от адреса, где выйдет статья. Не берем саму статью (ее страницы еще нет) и адреса с параметрами: поиск
    и фильтры отвечают по-разному."""
    own = _host(site_url).removeprefix("www.")
    parser = _Links()
    parser.feed(article_html or "")
    parser.close()
    out: dict[str, None] = {}
    for href in parser.hrefs:
        try:
            if href.startswith("/"):
                href = urljoin("https://%s/" % blog_host if blog_host else site_url, href)
            parts = urlsplit(href)
        except ValueError:
            continue
        host = _host(href)
        if parts.scheme not in ("http", "https") or not host or parts.query:
            continue
        if not (own and (host == own or host.endswith("." + own)) or host == blog_host):
            continue
        name = parts.path.rstrip("/").rsplit("/", 1)[-1]
        if name.removesuffix(".html") == slug or parts.path.startswith("/cdn-cgi/"):
            continue
        out[parts._replace(fragment="").geturl()] = None
    return list(out)[:MAX_LINKS]


def first_dead(urls: list[str], fetcher_factory=None, waiting: str = "", *, clock=time.monotonic) -> str:
    """Первая страница, которой нет, или пусто. fetcher_factory(имена) -> site_probe.Fetcher. waiting: страница, которой
    не было прошлый раз. Ее спрашиваем первой, и молчание сайта не значит, что она открылась."""
    factory = fetcher_factory or (lambda hosts: site_probe.Fetcher(allowed_hosts=hosts))
    until = clock() + ALL_TIME
    for url in sorted(urls, key=lambda u: u != waiting):
        if clock() >= until:
            return ""
        host = _host(url)
        try:
            fetcher = factory(site_probe.site_hosts(host))
            fetcher.deadline = min(fetcher.deadline, time.monotonic() + ONE_TIME)
            status = fetcher.get(url, 1024).status
            if status in GONE or (url == waiting and status >= 400):
                return url
        except Exception as e:  # noqa: BLE001 - страницу не прочитали: это не «страницы нет»
            if url == waiting and getattr(e, "code", "") not in site_probe.MOVED:
                return url
    return ""
