"""Услуги клиента, их страницы и цены на его сайте (Issue #2065): что видит сотрудник на экране «Где появиться»."""
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from test_ai_launch import site_draft
from test_ai_panel import make_client
from test_ai_panel_api import setup
from test_strategy_api import sign_boss

from echo_api import service_pages
from echo_api.models import (
    Article,
    CompanyProfileFact,
    CompanyProfileRun,
    Publication,
    Site,
    SiteIndex,
    SiteIndexPage,
    StrategyTopicSet,
)

SITE = "https://zub.ru"
READ = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)
SERVICES = "Имплантация зубов\nЛечение кариеса\nУстановка брекетов"


def client(db, services=SERVICES, slug="zub", url=SITE):
    return make_client(db, slug, url, {"services": services})


def site_of(db, cid):
    return db.scalar(select(Site).where(Site.client_id == cid))


def pages(db, cid, rows, *, unread=0):
    """Индекс страниц: [(путь, заголовок)] или [(путь, заголовок, закрыта ли от поиска)]."""
    site = site_of(db, cid)
    urls = [SITE + r[0] for r in rows]
    db.add(SiteIndex(client_id=cid, site_id=site.id, site_url=site.url, sitemap_state="complete", running=False,
                     targets=urls + [SITE + "/unread-%d" % i for i in range(unread)], sitemap_count=len(urls) + unread))
    db.flush()
    for url, row in zip(urls, rows, strict=True):
        db.add(SiteIndexPage(client_id=cid, site_id=site.id, url=url, kind="page", status=200, title=row[1],
                             noindex=len(row) > 2))
    db.commit()


def prices(db, cid, rows, *, at=READ, status="done", host="zub.ru"):
    run = CompanyProfileRun(client_id=cid, site_id=site_of(db, cid).id, host=host, trigger="refresh", status=status,
                            started_at=at, finished_at=at)
    db.add(run)
    db.flush()
    for path, value, *kind in rows:
        db.add(CompanyProfileFact(run_id=run.id, client_id=cid, field="price_note", kind=kind[0] if kind else "price",
                                  value=value, quote=value, page_path=path, rule="price_line"))
    db.commit()


def seen(db, cid):
    """Услуга: (путь страницы, строка с ценой, где она): own на ее странице, site в другом месте, like похожа."""
    out = {}
    for s in service_pages.view(db, cid)["services"]:
        price = s["price"] or {"value": None, "own": None, "sure": None}
        where = price["value"] and ("like" if not price["sure"] else "own" if price["own"] else "site")
        out[s["name"]] = (s["page"] and s["page"]["url"].removeprefix(SITE), price["value"], where)
    return out


def test_every_service_gets_its_page_and_price(db):
    cid = client(db)
    pages(db, cid, [("/", "Стоматология Улыбка: имплантация зубов, лечение кариеса, установка брекетов"),
                    ("/implantaciya/", "Имплантация зубов в Казани"), ("/karies", "Лечение кариеса")])
    prices(db, cid, [("/implantaciya", "Имплантация зубов под ключ: от 30 000 руб."),
                     ("/ceny", "Лечение кариеса: от 4 000 руб."), ("/karies", "Оплата частями", "condition")])
    assert seen(db, cid) == {
        "Имплантация зубов": ("/implantaciya/", "Имплантация зубов под ключ: от 30 000 руб.", "own"),
        "Лечение кариеса": ("/karies", "Лечение кариеса: от 4 000 руб.", "site"),  # цена есть, но не на странице услуги
        "Установка брекетов": (None, None, None),  # строка в заголовке главной еще не страница услуги
    }
    out = service_pages.view(db, cid)
    assert (out["source"], out["pages"], out["why"], out["prices_on"]) == ("brief", "ok", None, "2026-12-28")
    assert out["services"][0]["page"] == {"url": SITE + "/implantaciya/", "title": "Имплантация зубов в Казани",
                                          "noindex": False}


@pytest.mark.parametrize("path", ["/blog/implantaciya-zubov", "/poleznoe/2026/zuby/implantaciya", "/kejsy/implantaciya",
                                  "/nashi-otzyvy/implantaciya", "/implantaciya-otzyvy", "/faq/implantaciya",
                                  "/tpost/1abc2-implantaciya", "/sovety/implantaciya", "/media/implantaciya",
                                  "/posts/implantaciya", "/statji/implantaciya", "/статьи/имплантация",
                                  "/2026/05/implantaciya"])
def test_an_article_a_case_or_a_review_is_not_a_service_page(db, path):
    cid = client(db, "Имплантация зубов")
    pages(db, cid, [(path, "Имплантация зубов")])
    assert seen(db, cid)["Имплантация зубов"][0] is None


@pytest.mark.parametrize(("title", "service"), [
    ("Имплантация зубов: 5 ошибок пациента", False), ("Как выбрать имплантацию зубов", False),
    ("Нужна ли имплантация зубов?", False), ("Имплантация зубов: плюсы и минусы", False),
    ("Имплантация зубов: 7 простых советов", False), ("Почему имплантация зубов дорогая", False),
    ("Имплантация зубов в Казани под ключ, 5 клиник", True), ("Имплантация зубов: цены 2026 года", True)])
def test_an_article_in_the_site_root_is_known_by_its_title(db, title, service):
    cid = client(db, "Имплантация зубов")
    pages(db, cid, [("/implantaciya", title)])
    assert (seen(db, cid)["Имплантация зубов"][0] is not None) is service


def test_a_wider_line_is_shown_as_similar_and_the_day_is_moscow(db):
    cid = client(db, "Имплантация зубов")
    prices(db, cid, [("/ceny", "Имплантация: от 45 000 руб.")], at=datetime(2026, 12, 28, 22, 30, tzinfo=UTC))
    assert seen(db, cid)["Имплантация зубов"] == (None, "Имплантация: от 45 000 руб.", "like")
    assert service_pages.view(db, cid)["prices_on"] == "2026-12-29"


def test_a_price_counts_only_when_the_line_names_the_service(db):
    cid = client(db, "Имплантация зубов\nБрекеты\nЛечение кариеса")
    pages(db, cid, [("/implantaciya", "Имплантация зубов"), ("/karies", "Лечение кариеса")])
    prices(db, cid, [("/", "Чистка брекетов: 500 руб."), ("/implantaciya", "Консультация: 900 руб."),
                     ("/implantaciya", "Имплантация зубов: за три дня", "condition"),
                     ("/karies", "Снимок: 300 руб."), ("/karies", "Стоимость лечения кариеса от 4 000 руб.")])
    assert seen(db, cid) == {
        "Имплантация зубов": ("/implantaciya", "Консультация: 900 руб.", "like"),
        "Брекеты": (None, "Чистка брекетов: 500 руб.", "like"),
        "Лечение кариеса": ("/karies", "Стоимость лечения кариеса от 4 000 руб.", "own")}


def test_a_number_inside_the_name_is_not_a_sum(db):
    lines = ["1С сопровождение", "3D-печать", "Печать А4"]
    cid = client(db, "\n".join([*lines, "Чистка"]))
    prices(db, cid, [("/ceny", x + ": от 5 000 руб.") for x in lines] + [("/ceny", "Чистка от 4000р")])
    assert {k: v[2] for k, v in seen(db, cid).items()} == dict.fromkeys([*lines, "Чистка"], "site")


def test_a_shorter_line_is_the_same_service_and_another_page_is_not(db):
    cid = client(db, "Имплантация зубов под ключ\nЛечение кариеса")
    pages(db, cid, [("/karies", "Лечение кариеса")])
    prices(db, cid, [("/ceny", "Имплантация зубов: от 30 000 руб.")])
    assert seen(db, cid) == {"Имплантация зубов под ключ": (None, "Имплантация зубов: от 30 000 руб.", "site"),
                             "Лечение кариеса": ("/karies", None, None)}


@pytest.mark.parametrize("path", ["/", "/page.php?id=5"])
def test_other_prices_of_the_home_page_or_a_page_with_parameters_are_not_offered(db, path):
    cid = client(db, "Имплантация зубов")
    pages(db, cid, [(path, "Имплантация зубов")])
    prices(db, cid, [(path.split("?")[0], "Чистка: от 3 000 руб.")])
    assert seen(db, cid)["Имплантация зубов"] == (path, None, None)
    prices(db, cid, [(path.split("?")[0], "Имплантация зубов: от 30 000 руб.")], at=READ + timedelta(days=1))
    assert seen(db, cid)["Имплантация зубов"][2] == "own"


@pytest.mark.parametrize(("text", "found"), [
    ("1С: сопровождение\r\n3D-печать\n24/7 эвакуатор", ["1С: сопровождение", "3D-печать", "24/7 эвакуатор"]),
    ("- Шторы (римские, рулонные)\n2. Ремонт квартир, домов и офисов", ["Шторы (римские, рулонные)",
                                                                    "Ремонт квартир, домов и офисов"]),
    ("Имплантация, брекеты (металл, керамика), имплантация.", ["Имплантация", "брекеты (металл, керамика)"]),
    ("- В первую очередь: Шторы; Карнизы", ["Шторы", "Карнизы"]),
    ("Чистка\n" + "Очень длинная услуга, " * 5, ["Чистка", "Очень длинная услуга"]),
    ("IT\nя\n1С", ["IT", "1С"]), ("я" * 200, []), ("", []), (None, []), (5, [])])
def test_service_names_stay_as_the_client_wrote_them(text, found):
    assert service_pages.names(text) == found


def test_no_more_services_than_the_limit():
    assert service_pages.names("\n".join("Услуга %d" % i for i in range(30))) == ["Услуга %d" % i for i in range(20)]


def test_a_section_named_as_the_service_is_its_page(db):
    cid = client(db, "Проекты домов")
    pages(db, cid, [("/proekty", "Проекты домов"), ("/proekty/dom-7", "Проекты домов: дом 7")])
    assert seen(db, cid)["Проекты домов"][0] == "/proekty"


@pytest.mark.parametrize("reason", service_pages.UNREAD)
def test_a_site_that_was_hardly_read_says_nothing_about_prices(db, reason):
    cid = client(db, "Имплантация зубов")
    prices(db, cid, [], status="partial")
    db.scalar(select(CompanyProfileRun)).reason = reason
    db.commit()
    assert service_pages.view(db, cid)["prices_on"] is None


def test_our_own_article_is_not_a_service_page(db):
    cid = client(db, "Имплантация зубов")
    db.add(Article(client_id=cid, title="Имплантация зубов", slug="implantaciya-zubov", status="in_review",
                   html="", html_sha256="0" * 64, content_sha256="0" * 64, merge_sha="0" * 40))
    db.commit()
    assert seen(db, cid)["Имплантация зубов"][0] is None


def test_the_service_page_we_wrote_is_its_page_once_it_is_out(db):
    """Страница услуги выходит среди статей: по теме набора она находится, пока не вышла, адреса у нее нет."""
    cid = client(db, "Имплантация зубов\nЛечение кариеса")
    site = site_of(db, cid)
    db.add(StrategyTopicSet(client_id=cid, site_id=site.id, site_url=site.url, source="model", generator="",
                            sha256="1" * 64, brief_sha="a" * 64, imported_at=READ, topics=[
                                {"query": "поставить имплант цена", "intent": "покупка", "cluster": "Импланты",
                                 "service": "Имплантация зубов"},
                                {"query": "лечение кариеса", "intent": "обучение", "cluster": "Кариес"}]))
    made = [Article(client_id=cid, title=title, slug=slug, status="approved", html="", html_sha256="0" * 64,
                    content_sha256="0" * 64, merge_sha="0" * 40)
            for title, slug in (("Поставить имплант", "postavit-implant-tsena"),
                                ("Лечение кариеса", "lechenie-kariesa"))]
    db.add_all(made)
    db.commit()
    assert {k: v[0] for k, v in seen(db, cid).items()} == {"Имплантация зубов": None, "Лечение кариеса": None}
    for a in made:
        db.add(Publication(client_id=cid, article_id=a.id, channel="site", target=SITE, status="published",
                           idempotency_key="k-" + a.slug, url=SITE + "/blog/" + a.slug, published_at=READ))
    db.commit()
    assert {k: v[0] for k, v in seen(db, cid).items()} == {
        "Имплантация зубов": "/blog/postavit-implant-tsena", "Лечение кариеса": None}


def test_a_name_without_meaning_is_not_a_service(db):
    assert seen(db, client(db, "Имплантация зубов\nДля")) == {"Имплантация зубов": (None, None, None)}


def test_cyrillic_address_is_the_same_page(db):
    cid = client(db, "Имплантация зубов")
    pages(db, cid, [("/%D0%98%D0%BC%D0%BF%D0%BB%D0%B0%D0%BD%D1%82%D1%8B/", "Имплантация зубов")])
    prices(db, cid, [("/импланты", "Имплантация зубов: от 30 000 руб.")])
    assert seen(db, cid)["Имплантация зубов"][2] == "own"


def test_only_the_last_good_reading_of_this_site_gives_prices(db):
    cid = client(db, "Имплантация зубов")
    prices(db, cid, [("/ceny", "Имплантация зубов: от 20 000 руб.")], at=READ - timedelta(days=9))
    prices(db, cid, [("/ceny", "Имплантация зубов: от 30 000 руб.")])
    prices(db, cid, [], at=READ + timedelta(days=1), status="failed")
    prices(db, cid, [("/ceny", "Имплантация зубов: от 1 руб.")], at=READ + timedelta(days=2), host="old.ru")
    assert seen(db, cid)["Имплантация зубов"][1] == "Имплантация зубов: от 30 000 руб."
    assert service_pages.view(db, cid)["prices_on"] == "2026-12-28"


def test_what_is_not_known_is_said_and_not_shown_as_missing(db):
    cid = client(db, "Имплантация зубов")
    out = service_pages.view(db, cid)
    assert (out["pages"], out["prices_on"]) == ("none", None)  # страниц не читали: «нет страницы» говорить нельзя
    pages(db, cid, [("/x", "Контакты", True)], unread=30)
    out = service_pages.view(db, cid)
    assert out["pages"] == "partial" and "прочитано 1 из 31" in out["why"]


def test_a_page_closed_from_search_is_marked(db):
    cid = client(db, "Имплантация зубов")
    pages(db, cid, [("/implantaciya", "Имплантация зубов", True)])
    assert service_pages.view(db, cid)["services"][0]["page"]["noindex"] is True


def test_services_from_the_site_until_the_brief_is_filled(db):
    cid = client(db, "")
    assert (service_pages.view(db, cid)["source"], service_pages.view(db, cid)["services"]) == ("none", [])
    unasked = make_client(db, "unasked", SITE, None)
    assert service_pages.view(db, unasked)["source"] == "none"
    site_draft(db, cid, "zub.ru")
    out = service_pages.view(db, cid)
    assert (out["source"], [s["name"] for s in out["services"]][:2]) == ("site", ["Монтаж карнизов", "Пошив штор"])


def test_without_a_site_nothing_is_said(db):
    assert service_pages.view(db, make_client(db, "no-site", None)) == {
        "source": "none", "services": [], "pages": "none", "why": None, "prices_on": None}


def test_other_client_data_is_not_mixed_in(db):
    mine, other = client(db, "Имплантация зубов"), client(db, "Имплантация зубов", "other")
    pages(db, other, [("/implantaciya", "Имплантация зубов")])
    prices(db, other, [("/implantaciya", "Имплантация зубов: от 30 000 руб.")])
    assert seen(db, mine) == {"Имплантация зубов": (None, None, None)}
    assert service_pages.view(db, mine)["prices_on"] is None  # прочитан был сайт соседа с тем же адресом


def test_route_is_for_staff_only(web, db, gw, monkeypatch):
    url = "/api/admin/clients/%s/ai-insights/services" % setup(web, db)
    assert web.get(url).status_code == 403
    r = sign_boss(gw, monkeypatch).get(url)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert [s["name"] for s in r.json()["services"]] == ["Диваны на заказ", "Кровати"]
    assert r.json()["abroad"] is None  # тот же ответ говорит, не закрыт ли сайт для зарубежных адресов (Issue #2064)
