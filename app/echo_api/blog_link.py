"""Ведет ли главная страница сайта клиента на его блог на поддомене (Issue #2076, docs/PAGE-WATCH.md, раздел 8).

Без ссылки с сайта блог не находят ни посетители, ни поисковики. Главную раз в сутки читает page_check, здесь только
правила: чей блог проверяем и что сказала страница. Сомнение всегда «не знаем»: зря просить клиента хуже, чем
промолчать.
"""
import urllib.parse

from sqlalchemy.orm import Session

from echo_api import audit_crawl as ac
from echo_api import blog, domain_names, site_index, site_probe

MAX_SECTIONS = 2  # своих страниц «Блог», которые проверяем на переадресацию


def open_host(db: Session, client_id) -> str | None:
    """Имя блога, куда статьи клиента выходят сейчас и где хоть одна уже открылась. None: блога нет, он закрыт от
    поиска или статьи выходят на самом сайте (WordPress, репозиторий, Тильда, раздел сайта)."""
    from echo_api.publishing.channels import blog_target
    from echo_api.publishing.live import current_target

    row = blog.get(db, client_id)
    if row is None or not row.indexable or not blog.opens(db, row):
        return None
    return row.host if current_target(db, client_id) == blog_target(row.host) else None


def _host(base: str, href: str) -> str | None:
    try:
        return site_probe.parse_url(urllib.parse.urljoin(base, href))[1]
    except (ValueError, site_probe.ProbeError):  # почта, телефон, адрес не разобрать
        return None


def judge(answer, blog_host: str, site_host: str) -> tuple[bool | None, list[str]]:
    """(есть ли ссылка, свои страницы «Блог»). answer: ответ главной (site_probe.Response) или что угодно вместо него.
    True: ссылка на блог есть. None: не знаем (не открылась, защита от роботов, прочитана не вся, ссылки рисует скрипт,
    имя блога стоит в коде не ссылкой или пункт «Блог» ведет на другой сайт, хотя бы через сокращенную ссылку). Со
    своими страницами False еще не окончательный: такая страница может переадресовывать на блог."""
    if not isinstance(answer, site_probe.Response) or answer.status != 200:
        return None, []
    page = ac.parse_page(answer.url, answer)
    if page["response_class"] != "ok":
        return None, []
    try:
        base = urllib.parse.urljoin(answer.url, page["links_base"] or "")
    except ValueError:
        base = answer.url
    if any(_host(base, href) == blog_host for href in page["links"]):
        return True, []
    text = answer.text.lower()
    if (page["links_unread"] or page["js_shell"] or not page["links"]
            or blog_host in text or domain_names.shown_host(blog_host).lower() in text):
        return None, []
    named: dict[str, None] = {}
    for href, label in page["anchors"].items():
        if label.lower() in site_probe.BLOG_LINK_TEXTS and not href.startswith("#"):
            own = site_index.own_links(base, [href], site_host)[0]
            if not own:
                return None, []
            named[own[0]] = None
    sections: dict[str, str] = {}
    for url in sorted(site_index.own_links(base, page["links"], site_host)[0], key=len):
        first = urllib.parse.urlsplit(url).path.strip("/").split("/")[0].lower()
        if first in site_probe.BLOG_TEXT_SEGMENTS:
            sections.setdefault(first, url)
    return False, list(dict.fromkeys([*named, *sections.values()]))[:MAX_SECTIONS]
