"""Услуги клиента и их страницы на его сайте (Issue #2065, экран сотрудника «Где появиться», docs/ADMIN.md, 2д).

У каких услуг нет своей страницы и где на сайте не видно цены. Сайт и модели не вызываются: страницы берутся из индекса
страниц и обхода плана (как в «Темах и плане»), цены из последнего чтения сайта для «О компании». «Не нашли» не значит
«нет»: список страниц бывает неполным, а цены программа читает не на всех страницах, поэтому рядом отдаем полноту.
"""
import re
import urllib.parse

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import ai_launch, article_review, audit_activity, query_norm
from echo_api import company_profile_service as profiles
from echo_api import strategy as st
from echo_api import strategy_service as plans
from echo_api.ai_probe_store import moscow_day
from echo_api.company_extract import _kind_of_segment
from echo_api.models import Brief, Client, CompanyProfileFact, CompanyProfileRun

MAX_SERVICES, MAX_NAME = 20, 80
# статья, работа, вопрос или отзыв об услуге это не страница услуги; сам раздел «Проекты домов» ею быть может
_NOT_SERVICE = frozenset(("blog", "cases", "faq", "reviews", "legal"))
# статья в корне сайта (обычная запись WordPress) узнается по дате в адресе или по заголовку
_DATED = re.compile(r"/20\d\d/\d\d?(?:/|$)")
_ARTICLE = re.compile(
    r"(?i)\?|\b(?:как|почему|зачем|чем|когда|како[йе]|какую|какая|что\s+(?:такое|лучше|нужно|важно)|стоит\s+ли"
    r"|нужн[аоы]?\s+ли|ошибки|советы|мифы|инструкция|рекомендации|обзор|рейтинг|плюсы\s+и\s+минусы)\b"
    r"|\b\d+\s+(?:главн\w+\s+|част\w+\s+|прост\w+\s+)?"
    r"(?:ошиб|совет|причин|способ|признак|вопрос|фактов|шагов|мифов|правил|вещей)")
UNREAD = ("script_site", "blocked")  # причины, при которых сайт прочитан едва-едва
_SPLIT = re.compile(r"[\r\n;]+")
_COMMA = re.compile(r",(?![^()]*\))")  # запятая не внутри скобок
_BULLET = re.compile(r"^\s*(?:[-–—•*·]+|\d{1,2}[.)])\s+|^\s*В первую очередь:\s*", re.I)
_MONEY = re.compile(r"(?i)(?<!\w)\d[\d\s.,]*(?:(?:р|руб\w*|тыс\w*)\b|(?!\w))"  # цифра в «1С» это название
                    r"|\b(?:от|до|руб\w*|р|тыс|цен[аыу]|стоимост\w*|стоит)\b|₽")


def names(text) -> list[str]:
    """Услуги так, как их назвал человек: по строкам и точкам с запятой. По запятым, только если строка одна или слишком
    длинная. `ai_panel.parse_list` режет и внутри скобок, и «3D-печать», а здесь названия уходят клиенту."""
    lines = _SPLIT.split(st.clean(text.replace("\n", ";"))) if isinstance(text, str) else []
    lines = [x for x in (_BULLET.sub("", _BULLET.sub("", line)).strip(" .") for line in lines) if x]
    found = [p for x in lines for p in (_COMMA.split(x) if len(lines) == 1 or len(x) > MAX_NAME else [x])]
    unique: dict[str, str] = {}
    for x in (p.strip(" .") for p in found):
        if 2 <= len(x) <= MAX_NAME:
            unique.setdefault(x.casefold(), x)
    return list(unique.values())[:MAX_SERVICES]


def _path(url: str) -> str:
    """Путь без запроса: `page_path` фактов и адрес из индекса пишут его по-разному (кириллица, последняя черта)."""
    try:
        path = urllib.parse.urlsplit(url).path
    except ValueError:
        path = ""
    return "/" + urllib.parse.unquote(path).strip("/").lower()


def is_service_page(page: dict) -> bool:
    """Страница сайта, где услугу заказывают: не статья, пример работы, вопрос или отзыв.
    Этот же признак у движка (`strategy`)."""
    path = _path(page["url"])
    if (page["kind"] != "page" or audit_activity.BLOG.search(path) or _DATED.search(path)
            or _ARTICLE.search(page["title"])):
        return False
    *above, last = [_kind_of_segment(x) for x in path.split("/")]
    return not _NOT_SERVICE & set(above) and last not in _NOT_SERVICE - {"cases"}


def _services(db: Session, client_id) -> tuple[list[str], str]:
    """Услуги и откуда они: `brief` анкета, `site` черновик «О компании», пока списка в анкете нет, `none` не знаем."""
    row = db.get(Brief, client_id)
    found = names((row.data if row else {}).get("services"))
    if found:
        return found, "brief"
    fields, _ = ai_launch.site_fields(db, db.get_one(Client, client_id))
    found = names((fields or {}).get("services"))
    return found, "site" if found else "none"


def _prices(db: Session, client_id, site) -> tuple[list[tuple[str, frozenset, str]], str | None]:
    """([(путь страницы, основы предмета, строка с ценой)], день чтения). Сайт не читали или текста на нем не видно (его
    рисует скрипт, нас не пустили): день None, тогда «цены не увидели» говорить нельзя."""
    run = db.scalar(select(CompanyProfileRun).where(
        CompanyProfileRun.client_id == client_id, CompanyProfileRun.host == profiles.host_key(site.url),
        CompanyProfileRun.status.in_(profiles.FINISHED_OK),
        CompanyProfileRun.reason.is_(None) | CompanyProfileRun.reason.not_in(UNREAD)).order_by(
        CompanyProfileRun.started_at.desc(), CompanyProfileRun.id.desc()).limit(1))
    if run is None:
        return [], None
    rows = db.execute(select(CompanyProfileFact.page_path, CompanyProfileFact.value).where(
        CompanyProfileFact.client_id == client_id, CompanyProfileFact.run_id == run.id,
        CompanyProfileFact.kind == "price").order_by(CompanyProfileFact.id)).all()
    return ([(_path(path), st.stemset(_MONEY.sub(" ", value.split(":")[0])), value) for path, value in rows],
            moscow_day(run.finished_at or run.started_at).isoformat())


def _price(prices: list, stems: frozenset, page: dict | None) -> dict | None:
    """Цена услуги. `sure`: строка названа почти как услуга; иначе это похожая строка («Чистка брекетов» для «Брекеты»,
    «Доставка» на странице услуги), ее проверит человек. `own`: строка на странице этой услуги."""
    path = _path(page["url"]) if page else None
    # на главной цены разных услуг, а страницы, отличные только параметром адреса, по строке не различить
    alone = page is not None and "?" not in page["url"] and not st.is_home(page["url"])

    def rank(p: tuple) -> tuple:
        near = query_norm.jaccard(stems, p[1])
        return near >= query_norm.SIMILARITY, p[0] == path, near

    found = [(rank(p), p[2]) for p in prices
             if stems <= p[1] or p[1] and p[1] <= stems or rank(p)[0] or alone and p[0] == path]
    if not found:
        return None
    (sure, own, _), value = max(found, key=lambda x: x[0])
    return {"value": value, "own": own, "sure": sure}


def view(db: Session, client_id) -> dict:
    """`services`: название, страница (адрес, заголовок, закрыта ли от поиска) и цена, каждое или None. `pages`: полнота
    списка страниц (ok, partial, none), `why`: чего в нем не хватает. `prices_on`: когда читали цены."""
    services: list[dict] = []
    out = {"source": "none", "services": services, "pages": "none", "why": None, "prices_on": None}
    site = profiles.site_of(db, client_id)
    if site is None:
        return out
    found, out["source"] = _services(db, client_id)
    listed, out["pages"], _, why = st._own_pages(plans._plan_row(db, client_id, site), plans._articles(db, client_id),
                                                 plans.page_index(db, client_id, site))
    out["why"] = why if out["pages"] == "partial" else None
    pages = [p for p in listed if p["url"] and is_service_page(p)]
    # наша страница услуги (docs/STRATEGY.md, раздел 5б) лежит среди статей: ее узнаем по теме набора, а не по адресу
    ours = article_review.topics_by_slug(db, client_id, site)
    pages += [{**p, "key": st.stemset(ours[p["slug"]]["service"])} for p in listed
              if p["url"] and ours.get(p["slug"], {}).get("service")]
    prices, out["prices_on"] = _prices(db, client_id, site)
    for name in found:
        stems = st.stemset(name)
        if not stems:
            continue
        page = st._nearest(pages, stems, frozenset(), "покупка")
        services.append({
            "name": name, "price": _price(prices, stems, page),
            "page": page and {"url": page["url"], "title": page["title"], "noindex": page["noindex"]}})
    return out
