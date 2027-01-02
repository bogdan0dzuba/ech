"""Страницы и статьи сайта по данным Метрики (решение 872): ключ страницы, отчет по странице входа, снимки периодов,
ответ GET /api/site/pages, группы «Статьи Echo AI», «Статьи блога», «Страницы», сводка без значений. Яндекс не
вызывается: поддельная Метрика World из test_metrika_collect."""
import logging
import re
from collections import Counter
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import func, select, update
from test_metrika_collect import World, make_client
from test_publisher import new_article, pub

from echo_api import lead_goals, metrika_collect, numbers_summary
from echo_api import site_health as sh
from echo_api import site_page_days as spd
from echo_api import site_pages as sp
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import Article, Connection, ServicePackage, Site, SiteIndexPage, SitePageDay, SitePageWindow, now
from echo_api.yandex_api import ApiError

H = {"Origin": ORIGIN}
SITE = "https://site1.example.ru"


@pytest.fixture
def world():
    return World()


def last_day():
    return metrika_collect.period(now())[1].date()


def collect(gw, world, cid, budget=None, notes=None):
    return metrika_collect.collect_client(session_factory(), gw, world.api(), cid, budget, notes)


def days(n, rows_of_day, start=0):
    """Строки отчета страниц за n дней до последнего дня окна (start: сдвиг назад): rows_of_day(i) -> строки без дня."""
    last = last_day()
    out = []
    for i in range(start, start + n):
        out.extend((last - timedelta(days=i), *r) for r in rows_of_day(i))
    return out


def report(db, cid, period="28"):
    db.expire_all()
    return sp.report(db, cid, period)


def row(body, path):
    return next(r for r in body["rows"] if r["path"] == path)


def publish(db, cid, slug, url, day, title="Наша статья"):
    aid = new_article(db, cid, slug=slug)
    db.get(Article, aid).title = title
    p = pub(db, aid)
    p.status, p.url = "published", url
    p.published_at = datetime(day.year, day.month, day.day, 9, 0, tzinfo=UTC)
    db.commit()
    return p.id


# ---- ключ страницы ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("url,key", [
    ("https://www.Site1.example.ru/blog/post/", "site1.example.ru/blog/post"),
    ("http://site1.example.ru:8080/blog/post?utm_source=x&yclid=1#top", "site1.example.ru/blog/post"),
    ("https://site1.example.ru/?p=123&utm_medium=y", "site1.example.ru?p=123"),
    ("https://site1.example.ru/?page_id=7&p=5", "site1.example.ru?p=5&page_id=7"),
    ("https://site1.example.ru/unsubscribe?email=ivan@example.ru", "site1.example.ru/unsubscribe"),  # почта не хранится
    ("https://site1.example.ru/?p=abc", "site1.example.ru"),  # номер записи только цифрами
    ("https://site1.example.ru/", "site1.example.ru"),
    ("https://сайт.рф/Статья/", "xn--80aswg.xn--p1ai/Статья"),
    ("https://site1.example.ru/%D0%B1%D0%BB%D0%BE%D0%B3/", "site1.example.ru/блог"),
    ("site1.example.ru/a", "site1.example.ru/a"),
    ("", None), (None, None), ("https://", None),
    ("https://site1.example.ru/" + "a" * 500, None),  # длинный путь не храним
    ("https://site1.example.ru/a%0Ab", None),  # управляющие знаки
    # сегменты пути с данными посетителя (решение 872, п. 4) заменяются на «*»
    ("https://site1.example.ru/unsubscribe/ivan%40example.ru/", "site1.example.ru/unsubscribe/*"),
    ("https://site1.example.ru/unsubscribe/ivan@example.ru", "site1.example.ru/unsubscribe/*"),
    ("https://site1.example.ru/reset/MTIz/a1b2c3d4e5f6g7h8i9j0/", "site1.example.ru/reset/*"),
    ("https://site1.example.ru/password-reset/MTIz/c7k-4f9e8a1b2c3d4e5f6a7b8c9d/", "site1.example.ru/password-reset/*"),
    ("https://site1.example.ru/ivan@example.ru/x", "site1.example.ru/*"),
    ("https://site1.example.ru/confirm/AbCdEfGhIjKlMnOpQrStUvWx", "site1.example.ru/confirm/*"),
    ("https://site1.example.ru/u/3f2504e0-4f89-11d3-9a0c-0305e82c3301/x", "site1.example.ru/u/*"),
    ("https://site1.example.ru/order/123456789", "site1.example.ru/order/*"),
    ("https://site1.example.ru/call/+79161234567", "site1.example.ru/call/*"),
    # обычные адреса статей и дат не трогаются
    ("https://site1.example.ru/blog/kak-vybrat-ip-2025/", "site1.example.ru/blog/kak-vybrat-ip-2025"),
    ("https://site1.example.ru/2024/05/12/post-3/", "site1.example.ru/2024/05/12/post-3"),
    ("https://site1.example.ru/blog/samyy-dlinnyy-zagolovok-stati-pro-nalogi",
     "site1.example.ru/blog/samyy-dlinnyy-zagolovok-stati-pro-nalogi"),
    ("https://site1.example.ru/blog/gpt4-vs-claude3", "site1.example.ru/blog/gpt4-vs-claude3"),
])
def test_page_key(url, key):
    assert sp.page_key(url) == key


def test_own_host_and_display():
    hosts = frozenset({"site1.example.ru"})
    assert sp.own_host("site1.example.ru/a", hosts) and sp.own_host("blog.site1.example.ru/a", hosts)
    assert not sp.own_host("site1.example.ru.evil.example/a", hosts) and not sp.own_host("xsite1.example.ru", hosts)
    assert sp._display("site1.example.ru", "site1.example.ru") == ("/", "https://site1.example.ru/")
    assert sp._display("site1.example.ru?p=5", "site1.example.ru") == ("/?p=5", "https://site1.example.ru/?p=5")
    assert sp._display("blog.site1.example.ru/x", "site1.example.ru") == ("blog.site1.example.ru/x",
                                                                          "https://blog.site1.example.ru/x")
    assert sp._display("site1.example.ru/unsubscribe/*", "site1.example.ru") == ("/unsubscribe/*", None)


def test_bounds():
    last = last_day()
    (cur, prev) = sp.bounds("28", last, None)
    assert cur == (last - timedelta(days=27), last) and prev == (last - timedelta(days=55), last - timedelta(days=28))
    assert sp.bounds("start", last, None) == "start_unknown"
    assert sp.bounds("start", last, last + timedelta(days=1)) == "too_early"
    assert sp.bounds("start", last, last - timedelta(days=9)) == ((last - timedelta(days=9), last), None)


# ---- сбор ---------------------------------------------------------------------------------------------------------

PAGE_ROWS = [
    ("organic", SITE + "/", 5, {1: 1}),
    ("direct", SITE + "/", 3, {}),
    ("organic", SITE + "/blog/staraya-statya/?utm_source=x", 4, {1: 2}),
    ("organic", "https://www.site1.example.ru/blog/staraya-statya/", 1, {}),  # тот же адрес через www
    ("referral", SITE + "/ceny", 2, {}),
    ("organic", "https://translate.goog/site1", 1, {}),  # чужое имя сайта: без адреса
    ("direct", None, 1, {}),  # Метрика не дала адрес входа
]


def setup_client(db, world, picked=(1,), rows=None, blog=SITE + "/blog", **kw):
    cid = make_client(db, picked=list(picked) or None, url=SITE, blog_url=blog, blog_place="path" if blog else None)
    world.add(111, "TOKEN-A", goals=list(picked), pages=rows if rows is not None else days(56, lambda i: PAGE_ROWS),
              **kw)
    return cid


def test_collect_writes_all_periods_and_report_groups(db, gw, world):
    cid = setup_client(db, world)
    publish(db, cid, "nasha", SITE + "/blog/nasha/", last_day() - timedelta(days=40))
    assert collect(gw, world, cid) == "ok"
    db.expire_all()
    rows = {r.period: r for r in db.scalars(select(SitePageWindow).where(SitePageWindow.client_id == cid))}
    assert set(rows) == {"28", "90", "start"}
    assert rows["28"].status == "ok" and rows["start"].status == "skipped" and rows["start"].error == "start_unknown"
    body = report(db, cid)
    assert body["status"] == "ok" and body["reason"] is None and body["origin"] == "Яндекс Метрика"
    assert body["leads"] == "ok" and body["previous_range"] is not None
    home = row(body, "/")
    assert (home["group"], home["visits"], home["search"], home["leads"]) == ("pages", 8 * 28, 5 * 28, 28)
    assert home["previous"] == {"visits": 8 * 28, "search": 5 * 28, "leads": 28}
    old = row(body, "/blog/staraya-statya")
    assert (old["group"], old["visits"], old["search"], old["leads"]) == ("blog", 5 * 28, 5 * 28, 2 * 28)
    assert row(body, "/ceny")["search"] == 0
    # наша статья без строки: в окне есть визиты без адреса входа, они могли начаться на ней, поэтому не 0, а null
    ours = row(body, "/blog/nasha")
    assert (ours["group"], ours["visits"], ours["title"]) == ("echo", None, "Наша статья") and ours["published_on"]
    groups = {g["key"]: g for g in body["groups"]}
    assert groups["blog"]["pages"] == 1 and groups["echo"]["pages"] == 1 and groups["pages"]["pages"] == 2
    # число статьи неизвестно, значит и итог группы неизвестен, а не ноль (Н1 приемки «сломай»)
    assert groups["echo"]["visits"] is None and groups["echo"]["search"] is None
    assert groups["pages"]["visits"] == 10 * 28
    assert body["total"]["visits"] == 17 * 28 and body["total"]["search"] == 11 * 28
    assert body["other"]["visits"] == 28 and body["no_page"]["visits"] == 28
    assert sum(r["visits"] or 0 for r in body["rows"]) + body["other"]["visits"] + body["no_page"]["visits"] == \
        body["total"]["visits"]
    assert "translate" not in str(body) and "utm" not in str(body)
    assert report(db, cid, "start")["reason"] == "start_unknown"
    with pytest.raises(sp.ReportError):
        report(db, cid, "30")


def test_start_period_from_service_package_has_no_previous(db, gw, world):
    cid = setup_client(db, world)
    db.add(ServicePackage(client_id=cid, plan_title="Тест", articles_per_month=4, term_months=6,
                          started_on=last_day() - timedelta(days=9)))
    db.commit()
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid, "start")
    assert body["status"] == "ok" and body["range"]["from"] == (last_day() - timedelta(days=9)).isoformat()
    assert body["previous_reason"] == "no_previous_for_start" and row(body, "/")["previous"] is None
    assert row(body, "/")["visits"] == 8 * 10


@pytest.mark.parametrize("auto", [False, True])
def test_lost_goals_text_depends_on_who_chose_them(db, gw, world, auto):
    cid = setup_client(db, world)
    assert collect(gw, world, cid) == "ok"
    site = db.scalar(select(Site).where(Site.client_id == cid))
    lead_goals.save(site, [2])
    if auto:
        site.lead_goals_auto = str(lead_goals.fingerprint([2]))
    db.commit()
    body = report(db, cid)
    assert (body["leads"], body["leads_text"]) == ("no_data", sh.LEADS_NO_DATA_AUTO if auto else sh.LEADS_NO_DATA)


def test_leads_not_chosen_are_not_zero(db, gw, world):
    cid = setup_client(db, world, picked=())
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid)
    assert body["leads"] == "not_chosen" and row(body, "/")["leads"] is None and body["total"]["leads"] is None
    assert all(g["leads"] is None for g in body["groups"])


def test_previous_window_before_first_visit_is_not_compared(db, gw, world):
    """Визиты только последние 30 дней: прежнее окно 28 дней начато до первого визита и не сравнивается."""
    from echo_api.models import SiteTrafficDay
    cid = setup_client(db, world, rows=days(30, lambda i: PAGE_ROWS))
    assert collect(gw, world, cid) == "ok"
    first = last_day() - timedelta(days=29)
    # разрез по источнику хранит 182 дня, в том числе нулевые дни до счетчика; визиты с first
    db.execute(update(SiteTrafficDay).where(SiteTrafficDay.client_id == cid, SiteTrafficDay.bucket == "total",
                                            SiteTrafficDay.day >= first).values(visits=5))
    db.commit()
    body = report(db, cid)
    assert body["previous_reason"] == "before_first_visit" and body["previous_range"] is None
    assert row(body, "/")["previous"] is None and body["total"]["previous"] is None


def test_previous_window_without_visits_is_not_compared(db, gw, world):
    cid = setup_client(db, world, rows=days(28, lambda i: PAGE_ROWS))
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid)
    assert body["previous_reason"] == "no_visits_in_previous" and row(body, "/")["previous"] is None


def test_page_missing_in_complete_previous_window_is_zero(db, gw, world):
    rows = days(28, lambda i: PAGE_ROWS) + days(28, lambda i: [("direct", SITE + "/", 2, {})], start=28)
    cid = setup_client(db, world, rows=rows)
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid)
    assert row(body, "/ceny")["previous"] == {"visits": 0, "search": 0, "leads": 0}
    assert row(body, "/")["previous"]["visits"] == 56


def test_truncated_snapshot_rest_and_unknown_previous(db, gw, world, monkeypatch):
    monkeypatch.setattr(sp, "TOP_ROWS", 2)
    many = [("organic", SITE + "/p%d" % n, 10 - n, {}) for n in range(5)]
    cid = setup_client(db, world, picked=(), rows=days(56, lambda i: many))
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid)
    assert [r["path"] for r in body["rows"]] == ["/p0", "/p1"]
    assert body["rest"] == {"pages": 3, "visits": (8 + 7 + 6) * 28, "search": (8 + 7 + 6) * 28, "leads": None}
    assert row(body, "/p0")["previous"]["visits"] == 10 * 28  # есть в прежнем снимке


def test_our_article_zero_only_when_every_visit_is_on_a_known_page(db, gw, world, monkeypatch):
    """Статья Echo AI без строки отчета это 0 только при снимке со всеми страницами и без визитов без адреса входа
    (приемка «сломай» PR 872, С3, С4); иначе null. В прежнем окне то же по прежнему снимку."""
    monkeypatch.setattr(sp, "TOP_ROWS", 2)
    cur = [("organic", SITE + "/", 5, {}), ("organic", SITE + "/new", 3, {})]
    prev = [("organic", SITE + "/p%d" % n, 9 - n, {}) for n in range(4)] + [("organic", SITE + "/", 1, {})]
    cid = setup_client(db, world, picked=(), rows=days(28, lambda i: cur) + days(28, lambda i: prev, start=28))
    publish(db, cid, "nasha", SITE + "/blog/nasha/", last_day() - timedelta(days=80))
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid)
    assert body["rest"] is None and body["no_page"] is None  # нынешний снимок полный
    ours = row(body, "/blog/nasha")
    assert ours["visits"] == 0 and ours["search"] == 0  # строки нет в полном отчете: 0
    assert ours["previous"]["visits"] is None  # прежний снимок обрезан (rest): прошлое число неизвестно
    assert row(body, "/new")["previous"]["visits"] is None and row(body, "/")["previous"]["visits"] is None
    # нынешний снимок обрезан: статья без строки уже не 0
    monkeypatch.setattr(sp, "TOP_ROWS", 1)
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid)
    assert body["rest"] is not None and row(body, "/blog/nasha")["visits"] is None


def test_article_published_after_previous_window_has_no_comparison(db, gw, world):
    """Статья вышла после прошлого периода: сравнения нет, а не рост с нуля (Р1 приемки «сломай»)."""
    rows = days(56, lambda i: [("organic", SITE + "/", 5, {})]) + days(5, lambda i: [("organic", SITE + "/blog/n/",
                                                                                       3, {})])
    cid = setup_client(db, world, picked=(), rows=rows)
    publish(db, cid, "n", SITE + "/blog/n/", last_day() - timedelta(days=5))
    assert collect(gw, world, cid) == "ok"
    ours = row(report(db, cid), "/blog/n")
    assert ours["group"] == "echo" and ours["visits"] == 15 and ours["previous"] is None


def test_report_over_the_row_limit_is_cut_not_failed(db, gw, world):
    """Отчет больше MAX_PAGES страниц: строки по убыванию визитов до предела, остаток до итога одним числом (cut),
    визиты без адреса входа тогда не отделить (no_page null), статья без строки не 0 (С1 приемки «сломай»)."""
    many = [("organic", SITE + "/p%d" % n, 20 - n, {}) for n in range(8)] + [("direct", None, 30, {}),
                                                                             ("direct", SITE + "/p0", 1, {})]
    cid = setup_client(db, world, picked=(), rows=days(28, lambda i: many), pages_page=1)
    publish(db, cid, "nasha", SITE + "/blog/nasha/", last_day() - timedelta(days=80))
    assert collect(gw, world, cid) == "ok"
    db.expire_all()
    assert db.get(SitePageWindow, (cid, "28")).status == "ok"
    body = report(db, cid)
    # прочитаны 5 строк по убыванию визитов: визиты без адреса (30), /p0..p3; строка /p0 direct ушла за предел
    assert body["status"] == "ok" and [r["path"] for r in body["rows"] if r["group"] == "pages"] == [
        "/p%d" % n for n in range(4)]
    assert body["cut"]["visits"] == (16 + 15 + 14 + 13 + 1 + 30) * 28 and body["no_page"] is None
    assert body["total"]["visits"] == (sum(20 - n for n in range(8)) + 31) * 28 and body["total"]["search"] is None
    assert row(body, "/blog/nasha")["visits"] is None
    # сводка: доли без адреса и чужих имен в обрезанном отчете неизвестны, «-», а не none (Д1 приемки PR 910)
    line = next(x for x in numbers_summary.run() if "metrika/pages:" in x)
    assert "pageown=all" in line and "pagenp=- pageoth=-" in line, line


def test_numbers_summary_masked_blog_address_is_not_a_blog_segment(db, gw, world):
    """Адреса, сведенные к «*», в pageseg не считаются (Д2 приемки PR 910): pageseg=no не доказывает, что входов
    на статьи блога нет."""
    rows = days(28, lambda i: [("organic", SITE + "/blog/zakaz-9876543/", 7, {}), ("organic", SITE + "/", 1, {})])
    cid = setup_client(db, world, picked=(), rows=rows, blog=None)
    assert collect(gw, world, cid) == "ok"
    line = next(x for x in numbers_summary.run() if "metrika/pages:" in x)
    assert "pageblog=no pagenp=none pageoth=none pageseg=no pageblogby=names" in line, line


def test_article_with_hidden_address_does_not_take_other_pages(db, gw, world):
    """Адрес статьи с длинным номером скрывается («/blog/*»): такая статья не опознается как наша, иначе к ней
    прибавились бы визиты чужих скрытых адресов раздела (Н2 приемки «сломай»)."""
    rows = days(56, lambda i: [("organic", SITE + "/blog/otchet-20241205/", 2, {}),
                               ("organic", SITE + "/blog/zakaz-9876543/", 7, {}), ("organic", SITE + "/", 1, {})])
    cid = setup_client(db, world, picked=(), rows=rows)
    publish(db, cid, "otchet", SITE + "/blog/otchet-20241205/", last_day() - timedelta(days=80), title="Отчет")
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid)
    hidden = row(body, "/blog/*")
    assert (hidden["group"], hidden["title"], hidden["url"], hidden["visits"]) == ("pages", None, None, 9 * 28)
    assert all(r["group"] != "echo" for r in body["rows"])
    assert any("нельзя отделить" in n and ": 1." in n for n in body["notes"])


def test_long_address_cut_by_api_goes_to_other_without_duplicate_check(db, gw, world):
    """Два разных адреса, обрезанные yandex_api до одного значения, не роняют период повтором (Р2)."""
    from echo_api.yandex_api import METRIKA_DIM_MAX
    long = SITE + "/x" + "a" * METRIKA_DIM_MAX
    rows = days(28, lambda i: [("organic", long + "1", 1, {}), ("organic", long + "2", 1, {}),
                               ("organic", SITE + "/", 3, {})])
    cid = setup_client(db, world, picked=(), rows=rows)
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid)
    assert body["status"] == "ok" and body["other"]["visits"] == 2 * 28 and len(body["rows"]) == 1


def test_neighbour_articles_titles_and_first_visit_do_not_leak(db, gw, world):
    """Изоляция чтения (С4): у соседа с тем же адресом сайта публикация, заголовок в индексе и ранние визиты;
    клиент их не видит и его сравнение по ним не меняется."""
    from test_metrika_collect import make_client

    from echo_api.models import SiteTrafficDay
    cid = setup_client(db, world, rows=days(30, lambda i: PAGE_ROWS))
    other = make_client(db, 2, token="TOKEN-B", counter=222, url=SITE)
    publish(db, other, "chuzhaya", SITE + "/ceny", last_day() - timedelta(days=80), title="Чужая статья")
    site_b = db.scalar(select(Site).where(Site.client_id == other))
    db.add(SiteIndexPage(client_id=other, url=SITE + "/", site_id=site_b.id, kind="page", title="Чужой заголовок"))
    db.commit()
    assert collect(gw, world, cid) == "ok"
    first = last_day() - timedelta(days=29)
    db.execute(update(SiteTrafficDay).where(SiteTrafficDay.client_id == cid, SiteTrafficDay.bucket == "total",
                                            SiteTrafficDay.day >= first).values(visits=5))
    site_a = db.scalar(select(Site).where(Site.client_id == cid))
    # у соседа визиты с того же счетчика задолго до первого визита клиента
    db.add(SiteTrafficDay(client_id=other, subject=str(site_a.metrika_counter_id), bucket="total",
                          day=last_day() - timedelta(days=100), visits=7, leads=None, fetched_at=now()))
    db.commit()
    body = report(db, cid)
    assert row(body, "/ceny")["group"] == "pages" and row(body, "/ceny")["title"] is None
    assert row(body, "/")["title"] is None and "Чуж" not in str(body)
    assert body["previous_reason"] == "before_first_visit"


def test_leads_of_previous_goal_choice_are_not_shown(db, gw, world):
    """Снимок собран с прежним набором целей: после смены выбора заявки снимка не показываются (С4)."""
    cid = setup_client(db, world)
    assert collect(gw, world, cid) == "ok"
    assert report(db, cid)["leads"] == "ok"
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.lead_goal_ids = [2]
    db.commit()
    body = report(db, cid)
    assert body["leads"] == "no_data" and row(body, "/")["leads"] is None and body["total"]["leads"] is None


def test_counter_change_with_failed_collection_drops_old_snapshot(db, gw, world):
    """Смена счетчика и сбой первого сбора нового: строка периода без прежних чисел (Р4)."""
    cid = setup_client(db, world)
    assert collect(gw, world, cid) == "ok"
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.metrika_counter_id = 222
    db.commit()
    world.add(222, "TOKEN-A", pages=days(28, lambda i: PAGE_ROWS))
    world.fail[(222, "pages")] = ApiError("unavailable")
    collect(gw, world, cid)
    db.expire_all()
    win = db.get(SitePageWindow, (cid, "28"))
    assert win.subject == "222" and win.status == "error" and win.data is None and win.first_day is None


def test_title_from_site_index(db, gw, world):
    cid = setup_client(db, world)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    db.add(SiteIndexPage(client_id=cid, url=SITE + "/blog/staraya-statya/", site_id=site.id, kind="page",
                         title="Старая статья блога"))
    db.commit()
    assert collect(gw, world, cid) == "ok"
    assert row(report(db, cid), "/blog/staraya-statya")["title"] == "Старая статья блога"


def test_blog_root_is_not_a_blog_section_and_names_are_guessed(db, gw, world):
    rows = days(28, lambda i: PAGE_ROWS + [("organic", SITE + "/news/x", 1, {}), ("organic", SITE + "/blog", 1, {}),
                                           ("organic", SITE + "/catalog/x", 1, {})])
    cid = setup_client(db, world, blog=SITE + "/", rows=rows)
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid)
    assert body["blog_url"] is None and body["blog_by"] == "path_names"
    groups = {r["path"]: r["group"] for r in body["rows"]}
    assert groups["/news/x"] == groups["/blog/staraya-statya"] == "blog"
    assert groups["/blog"] == groups["/catalog/x"] == groups["/"] == "pages"  # список статей это страница


def test_blog_section_from_site_wins_over_names(db, gw, world):
    rows = days(28, lambda i: PAGE_ROWS + [("organic", SITE + "/news/x", 1, {}), ("organic", SITE + "/blog", 1, {})])
    cid = setup_client(db, world, rows=rows)
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid)
    assert body["blog_by"] == "site" and body["blog_url"] == SITE + "/blog"
    groups = {r["path"]: r["group"] for r in body["rows"]}
    assert groups["/news/x"] == "pages" and groups["/blog"] == "pages" and groups["/blog/staraya-statya"] == "blog"


@pytest.mark.parametrize("kw,code", [
    ({"pages_sampled": True}, "sampled"),
    ({"pages_totals": [1.0, 1.0]}, "totals_more"),
    ({"pages_page": 1, "pages_dup": True}, "duplicate_row"),  # строка повторилась на границе страниц
])
def test_report_that_cannot_be_accepted_keeps_old_snapshot(db, gw, world, kw, code):
    cid = setup_client(db, world)
    assert collect(gw, world, cid) == "ok"
    before = report(db, cid)
    for k, v in kw.items():
        world.counters[111][k] = v
    notes = Counter()
    assert collect(gw, world, cid, notes=notes) == "ok"  # итоги Метрики и разрезы этим не отменяются
    assert notes["pages_bad_response"] >= 1
    db.expire_all()
    win = db.get(SitePageWindow, (cid, "28"))
    assert win.status == "error" and win.error == "bad_response:" + code and win.data is not None
    after = report(db, cid)
    assert after["status"] == "error" and after["reason"] == "bad_response"
    assert after["rows"] == before["rows"]  # прежний снимок со своими датами


def test_yandex_refusal_is_a_note_not_a_failure(db, gw, world):
    cid = setup_client(db, world)
    world.fail[(111, "pages")] = ApiError("unavailable")
    notes = Counter()
    assert collect(gw, world, cid, notes=notes) == "ok"
    assert notes["pages_yandex_unavailable"] == 1 and not metrika_collect.failed(notes)
    assert report(db, cid)["reason"] == "yandex_unavailable"
    # после отказа Яндекса остальные периоды в этот раз не читаются (один запрос отчета страниц)
    assert sum(1 for _t, _p, q in world.calls if q.get("dimensions", "").startswith("ym:s:startURL")) == 1


def test_our_error_fails_the_run(db, gw, world, monkeypatch):
    cid = setup_client(db, world)

    def boom(*a, **k):
        raise ApiError("bad_dimension")

    monkeypatch.setattr(sp, "fetch", boom)
    counts = Counter()
    outcome = collect(gw, world, cid, notes=counts)
    counts[outcome] += 1
    assert outcome == "pages_error" and metrika_collect.failed(counts)


def test_counter_change_hides_old_snapshot(db, gw, world):
    cid = setup_client(db, world)
    assert collect(gw, world, cid) == "ok"
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.metrika_counter_id = 222
    db.commit()
    body = report(db, cid)
    assert body["status"] == "no_data" and body["reason"] == "subject_changed" and body["rows"] == []


def test_stale_snapshot_is_marked(db, gw, world):
    cid = setup_client(db, world)
    assert collect(gw, world, cid) == "ok"
    win = db.get(SitePageWindow, (cid, "28"))
    win.fetched_at = win.tried_at = now() - timedelta(days=sp.FRESH_DAYS + 1)
    db.commit()
    assert report(db, cid)["status"] == "stale"


def test_needs_action_connection(db, gw, world):
    cid = setup_client(db, world)
    assert collect(gw, world, cid) == "ok"
    conn = db.scalar(select(Connection).where(Connection.client_id == cid))
    conn.status, conn.reason = "needs_action", "refresh_rejected"
    db.commit()
    body = report(db, cid)
    assert body["status"] == "action_required" and body["reason"] == "refresh_rejected"


def test_no_visits_at_all_is_no_data(db, gw, world):
    cid = setup_client(db, world, rows=[])
    assert collect(gw, world, cid) == "ok"
    body = report(db, cid)
    assert body["status"] == "no_data" and body["reason"] == "no_visits_yet" and body["rows"] == []


def test_closed_window_is_the_same_all_month():
    """Последние дни сборщик еще перечитывает: они в окно не входят, иначе вывод менялся бы среди месяца."""
    assert sp.closed_window(date(2026, 12, 1)) == sp.closed_window(date(2026, 12, 31)) == (
        date(2026, 8, 24), date(2026, 11, 21))
    assert sp.closed_window(date(2027, 1, 1)) == (date(2026, 9, 24), date(2026, 12, 22))
    assert sp.CLOSED_LAG > spd.REFRESH_DAYS


def closed_reads(monkeypatch):
    """Дни концов окон, которые прочитал сборщик, кроме обычных снимков (их конец последний день или сдвиг от него)."""
    real, seen = sp.fetch, []

    def fetch(api, token, counter, first, last, *a, **kw):
        if (first, last) == sp.closed_window(last_day()):
            seen.append(kw.get("lead_ids", a[1] if len(a) > 1 else ()))
        return real(api, token, counter, first, last, *a, **kw)

    monkeypatch.setattr(sp, "fetch", fetch)
    return seen


def window_of(db, cid, counter="111", today=None):
    db.expire_all()
    return sp.closed(db, cid, counter, today or last_day())


def test_closed_window_is_read_once_and_kept(db, gw, world, monkeypatch):
    cid = setup_client(db, world, rows=days(140, lambda i: PAGE_ROWS))
    seen = closed_reads(monkeypatch)
    assert window_of(db, cid) is None
    assert collect(gw, world, cid) == "ok" and collect(gw, world, cid) == "ok"
    assert seen == [()]  # один отчет без целей на месяц, а снимок 90 дней за это время заменен
    got = window_of(db, cid)
    first, last = sp.closed_window(last_day())
    assert (got["from"], got["to"]) == (first.isoformat(), last.isoformat())
    # страницы с визитами из поиска по убыванию; «/ceny» без поиска, чужого имени и визитов без адреса нет
    assert got["rows"] == [["site1.example.ru", 450], ["site1.example.ru/blog/staraya-statya", 450]]
    assert "closed" not in str(report(db, cid, "90")) and window_of(db, cid, "222") is None
    # другое имя сайта в наборе: прежние «чужие» адреса стали своими, окно читается заново
    publish(db, cid, "nasha", "https://other.example/nasha/", last_day())
    assert collect(gw, world, cid) == "ok" and len(seen) == 2


def test_closed_window_keeps_pages_found_in_search_first(db, gw, world, monkeypatch):
    """Предел строк по людям из поиска, а не по всем визитам: реклама не вытесняет статьи."""
    monkeypatch.setattr(sp, "TOP_ROWS", 2)
    cid = setup_client(db, world, rows=days(140, lambda i: [
        ("ad", SITE + "/akciya", 90, {}), ("organic", SITE + "/akciya", 1, {}), ("organic", SITE + "/a", 3, {}),
        ("organic", SITE + "/b", 2, {})]))
    assert collect(gw, world, cid) == "ok"
    assert window_of(db, cid)["rows"] == [["site1.example.ru/a", 270], ["site1.example.ru/b", 180]]


def test_failed_closed_window_leaves_snapshots_and_the_former_window(db, gw, world, monkeypatch):
    cid = setup_client(db, world)
    real, ready = sp.fetch, []

    def fetch(api, token, counter, first, last, *a, **kw):
        if (first, last) == sp.closed_window(last_day()):
            ready.append(db.scalar(select(func.count()).select_from(SitePageDay)))
            raise sp.SourceError("sampled")
        return real(api, token, counter, first, last, *a, **kw)

    monkeypatch.setattr(sp, "fetch", fetch)
    notes = Counter()
    assert collect(gw, world, cid, notes=notes) == "ok" and notes == {"pages_bad_response": 1}
    row = db.get(SitePageWindow, (cid, "90"))
    assert (row.status, row.error, "closed" in row.data) == ("ok", None, False)
    assert ready == [spd.BACKFILL_DAYS]  # дни собраны раньше длинного отчета
    former = {"from": "2026-01-01", "to": last_day().isoformat(), "basis": "b", "rows": [["site1.example.ru/a", 5]]}
    row.data = {**row.data, "closed": former}
    db.commit()
    collect(gw, world, cid)
    assert window_of(db, cid) == former


def test_closed_window_read_for_a_former_counter_is_not_kept(db, gw, world, monkeypatch):
    """Пока шел отчет, счетчик сменили: чужие страницы в строку нового счетчика не пишем."""
    cid = setup_client(db, world)
    real = sp.fetch

    def fetch(api, token, counter, first, last, *a, **kw):
        if (first, last) == sp.closed_window(last_day()):
            db.execute(update(SitePageWindow).where(SitePageWindow.client_id == cid).values(subject="222"))
            db.commit()
        return real(api, token, counter, first, last, *a, **kw)

    monkeypatch.setattr(sp, "fetch", fetch)
    collect(gw, world, cid)
    db.expire_all()
    row = db.get(SitePageWindow, (cid, "90"))
    assert row.subject == "222" and "closed" not in row.data


def test_closed_window_of_the_former_counter_is_dropped(db, gw, world):
    cid = setup_client(db, world)
    assert collect(gw, world, cid) == "ok" and window_of(db, cid)["rows"]
    world.add(222, "TOKEN-A", goals=[1], pages=days(140, lambda i: [("organic", SITE + "/novaya", 1, {})]))
    db.scalar(select(Site).where(Site.client_id == cid)).metrika_counter_id = 222
    db.commit()
    assert collect(gw, world, cid) == "ok"
    assert window_of(db, cid) is None
    assert [r[0] for r in window_of(db, cid, "222")["rows"]] == ["site1.example.ru/novaya"]


def test_older_run_does_not_overwrite_newer(db, gw, world):
    cid = setup_client(db, world)
    assert collect(gw, world, cid) == "ok"
    db.expire_all()
    win = db.get(SitePageWindow, (cid, "28"))
    newer = win.tried_at
    site = db.scalar(select(Site).where(Site.client_id == cid))
    sp._save(db, cid, site.id, "28", "111", newer - timedelta(minutes=5), error="error")
    db.expire_all()
    assert db.get(SitePageWindow, (cid, "28")).status == "ok"


def test_values_and_addresses_are_not_logged(db, gw, world, caplog):
    rows = days(3, lambda i: [("organic", SITE + "/secret-page", 987654, {1: 4321})])
    cid = setup_client(db, world, rows=rows, pages_totals=[1.0, 1.0])
    with caplog.at_level(logging.DEBUG):
        collect(gw, world, cid)
    assert "987654" not in caplog.text and "secret-page" not in caplog.text and "TOKEN-A" not in caplog.text


def test_safe_report_hides_internal_errors(db, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("secret value 123")

    monkeypatch.setattr(sp, "report", boom)
    body = sp.safe_report(db, None, "28")
    assert body["status"] == "error" and body["reason"] == "internal" and body["rows"] == []


# ---- маршрут и режим поддержки --------------------------------------------------------------------------------------


def test_route_over_http(web, db, gw, world):
    sign_in(web)
    cid = db.scalar(select(Connection.client_id))
    db.add(Site(client_id=cid, url=SITE, engine="wordpress", metrika_counter_id=555, blog_url=SITE + "/blog",
                blog_place="path"))
    db.commit()
    world.add(555, "SECRET-ACCESS-TOKEN-123", pages=days(56, lambda i: PAGE_ROWS))
    assert collect(gw, world, cid) == "ok"
    r = web.get("/api/site/pages")
    assert r.status_code == 200 and r.json()["status"] == "ok" and r.json()["period"] == "28"
    assert web.get("/api/site/pages?period=90").json()["period"] == "90"
    assert web.get("/api/site/pages?period=start").json()["reason"] == "start_unknown"
    assert web.get("/api/site/pages?period=30").status_code == 422
    assert "SECRET" not in r.text


def test_route_needs_sign_in(web):
    assert web.get("/api/site/pages").status_code == 401


def test_support_mode_reads_pages_of_the_client_only(web, db, gw, world, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    own = db.scalar(select(Connection.client_id))
    db.add(Site(client_id=own, url="https://own.example.ru", engine="wordpress", metrika_counter_id=555))
    db.commit()
    world.add(555, "SECRET-ACCESS-TOKEN-123", pages=days(28, lambda i: [("direct", "https://own.example.ru/mine",
                                                                           7, {})]))
    assert collect(gw, world, own) == "ok"
    other = make_client(db, 2, token="TOKEN-B", counter=222, url=SITE)
    world.add(222, "TOKEN-B", pages=days(28, lambda i: PAGE_ROWS))
    assert collect(gw, world, other) == "ok"
    assert [r["path"] for r in web.get("/api/site/pages").json()["rows"]] == ["/mine"]
    calls = len(world.calls)
    r = web.post("/api/support/start", json={"client_id": str(other), "reason": "проверка страниц"}, headers=H)
    assert r.status_code == 200, r.text
    seen = web.get("/api/site/pages").json()
    assert seen["status"] == "ok" and "/mine" not in [x["path"] for x in seen["rows"]] and row(seen, "/ceny")
    assert len(world.calls) == calls  # чтение без вызова Яндекса
    olga = TestClient(app, follow_redirects=False)
    sign_in(olga, "code-3")
    assert olga.get("/api/site/pages").json()["reason"] in ("site_missing", "counter_not_selected", None)


# ---- сводка без значений ------------------------------------------------------------------------------------------


def test_numbers_summary_flags_without_values(db, gw, world):
    rows = [(d, *r) for d, *r in days(56, lambda i: PAGE_ROWS) if r[1] is not None and "translate" not in r[1]]
    cid = setup_client(db, world, rows=rows, visits=15 * 28)  # визиты без роботов goals за то же окно 28 дней
    assert collect(gw, world, cid) == "ok"
    line = next(x for x in numbers_summary.run() if "metrika/pages:" in x)
    assert "pages=ok pagesum=ok pageown=all pageblog=yes" in line, line
    assert "staraya" not in line and "site1" not in line
    world.counters[111]["human"] = 1
    assert collect(gw, world, cid) == "ok"
    line = next(x for x in numbers_summary.run() if "metrika/pages:" in x)
    assert "pagesum=differ" in line
    world.fail[(111, "pages")] = (200, {"data": "x"})
    collect(gw, world, cid)
    line = next(x for x in numbers_summary.run() if "metrika/pages:" in x)
    assert "pages=error:bad_response" in line or "pages=error:shape" in line, line


def test_numbers_summary_diagnostic_flags(db, gw, world):
    """Признаки для разбора без значений (уточнение решения 872 после сверки на Лиде): доля визитов без адреса и на
    чужие имена, строки в разделе с обычным именем, способ поиска раздела статей, число страниц словом."""
    cid = setup_client(db, world, blog=None)
    assert collect(gw, world, cid) == "ok"
    line = next(x for x in numbers_summary.run() if "metrika/pages:" in x)
    # в день: свои 15, чужое имя 1, без адреса 1; своя доля считается от визитов с известным адресом (15 из 16)
    assert ("pageown=most pageblog=yes pagenp=low pageoth=low pageseg=yes pageblogby=names pagerows=1-9"
            in line), line


def test_numbers_summary_no_page_visits_do_not_lower_own_share(db, gw, world):
    """Визиты без адреса входа не «чужие»: прежде доля своих считалась от всех визитов и давала most или some там,
    где все визиты с известным адресом на сайте клиента."""
    rows = days(28, lambda i: [("direct", SITE + "/", 3, {}), ("direct", None, 5, {})])
    cid = setup_client(db, world, rows=rows)
    assert collect(gw, world, cid) == "ok"
    line = next(x for x in numbers_summary.run() if "metrika/pages:" in x)
    assert ("pageown=all pageblog=no pagenp=most pageoth=none pageseg=no pageblogby=site pagerows=1-9"
            in line), line


def test_numbers_summary_views_show_blog_counter_without_entries(db, gw, world):
    """Визиты начинаются только на главной, а просмотры статей блога есть: счетчик на страницах блога работает
    (решение 1042); сбой отчета просмотров снимок страниц входа не роняет."""
    rows = days(28, lambda i: [("organic", SITE + "/", 5, {})])
    views = [(d, SITE + "/blog/staraya-statya/", 2) for d, *_ in rows] + [(d, SITE + "/", 5) for d, *_ in rows]
    cid = setup_client(db, world, rows=rows, views=views)
    assert collect(gw, world, cid) == "ok"
    line = next(x for x in numbers_summary.run() if "metrika/pages:" in x)
    assert "pageblog=no" in line and "pageseg=no" in line and "pvrows=1-9 pvblog=yes pvseg=yes" in line, line
    world.counters[111]["views"] = [(d, SITE + "/", 5) for d, *_ in rows]
    assert collect(gw, world, cid) == "ok"
    line = next(x for x in numbers_summary.run() if "metrika/pages:" in x)
    assert "pvrows=1-9 pvblog=no pvseg=no" in line, line
    world.fail[(111, "views")] = (400, {"errors": []})
    assert collect(gw, world, cid) == "ok"
    db.expire_all()
    assert db.get(SitePageWindow, (cid, "28")).status == "ok"
    line = next(x for x in numbers_summary.run() if "metrika/pages:" in x)
    assert "pages=ok" in line and "pvrows=- pvblog=error:bad_response:http_bad_request pvseg=-" in line, line
    assert report(db, cid)["status"] == "ok"


def _pages_line():
    return next(x for x in numbers_summary.run() if "metrika/pages:" in x)


def test_views_blog_section_named_unusually_and_foreign_hosts(db, gw, world):
    """pvblog идет по разделу статей сайта (site.blog_url), pvseg по обычным именам; просмотры на чужом имени сайта и
    строки без просмотров не считаются; варианты адреса одной страницы это одна страница (приемка «сломай» PR 1042,
    С1, Н1)."""
    rows = days(28, lambda i: [("organic", SITE + "/", 5, {})])
    own = ["", "ceny", "kontakty", "o-nas", "uslugi", "faq", "dostavka", "otzyvy"]
    views = ([(d, SITE + "/poleznye-materialy/kak-vybrat/", 2) for d, *_ in rows]
             + [(d, "https://copy.example.com/blog/x/", 3) for d, *_ in rows]
             + [(d, SITE + "/" + p, 5) for d, *_ in rows for p in own]
             + [(d, "https://www.site1.example.ru/ceny/", 1) for d, *_ in rows]  # та же страница через www
             + [(d, SITE + "/pusto", 0) for d, *_ in rows])  # строка без просмотров
    cid = setup_client(db, world, rows=rows, views=views, blog=SITE + "/poleznye-materialy")
    assert collect(gw, world, cid) == "ok"
    db.expire_all()
    seen = db.get(SitePageWindow, (cid, "28")).data["cur"]["views"]
    assert seen["pages"] == 9 and seen["blog"] == 2 * 28 and seen["seg"] == 0 and not seen["cut"]
    assert seen["own"] == (2 + 5 * 8 + 1) * 28 and seen["total"] == (2 + 3 + 5 * 8 + 1) * 28
    assert "pvrows=1-9 pvblog=yes pvseg=no" in _pages_line()


def test_views_report_over_one_page_is_cut(db, gw, world, monkeypatch):
    monkeypatch.setattr(sp, "METRIKA_TABLE_LIMIT", 2)
    rows = days(28, lambda i: [("organic", SITE + "/", 5, {})])
    views = [(d, SITE + "/" + p, n) for d, *_ in rows for p, n in (("", 9), ("ceny", 8), ("blog/x/", 1))]
    cid = setup_client(db, world, rows=rows, views=views)
    assert collect(gw, world, cid) == "ok"
    assert "pvrows=1-9 pvblog=cut pvseg=cut" in _pages_line()


@pytest.mark.parametrize("spoil,code", [
    (lambda r: {**r, "sampled": True}, "bad_response:sampled"),
    (lambda r: {**r, "data": [{**r["data"][0], "metrics": [-1.0]}]}, "bad_response:negative"),
    (lambda r: {**r, "data": [{**r["data"][0], "metrics": [1.5]}]}, "bad_response:fraction"),
])
def test_views_unaccepted_report_keeps_page_snapshot(db, gw, world, monkeypatch, spoil, code):
    """Отчет просмотров, который нельзя принять, дает код, а снимок страниц входа и итог сбора остаются (С1)."""
    rows = days(28, lambda i: [("organic", SITE + "/", 5, {})])
    cid = setup_client(db, world, rows=rows)
    orig = world.views
    monkeypatch.setattr(world, "views", lambda c, p: spoil(orig(c, p)))
    assert collect(gw, world, cid) == "ok"
    db.expire_all()
    win = db.get(SitePageWindow, (cid, "28"))
    assert win.status == "ok" and win.data["cur"]["views"] == {"error": code} and win.data["cur"]["rows"]
    line = _pages_line()
    assert "pages=ok" in line and "pvrows=- pvblog=error:%s pvseg=-" % code in line, line


def test_views_error_detail_and_code_are_filtered():
    """Подробность сбоя вне шаблона в снимок не идет, код вне шаблона в журнал тоже (С1)."""
    class Api:
        def __init__(self, error):
            self.error = error

        def metrika_table(self, *a, **kw):
            raise self.error
    day = last_day()
    assert sp.views(Api(ApiError("bad_response", detail="Тело ответа 1")), "T", 1, day, day, frozenset(), None) == {
        "error": "bad_response:other"}
    assert sp.views(Api(ApiError("bad_response", detail="http_bad_request")), "T", 1, day, day, frozenset(),
                    None) == {"error": "bad_response:http_bad_request"}
    assert sp.views(Api(ApiError("unavailable")), "T", 1, day, day, frozenset(), None) == {
        "error": "yandex_unavailable"}


def test_numbers_views_code_outside_template_is_other(db, gw, world):
    rows = days(28, lambda i: [("organic", SITE + "/", 5, {})])
    cid = setup_client(db, world, rows=rows)
    assert collect(gw, world, cid) == "ok"
    win = db.get(SitePageWindow, (cid, "28"))
    win.data = {**win.data, "cur": {**win.data["cur"], "views": {"error": "Bad Code https://x"}}}
    db.commit()
    assert "pvblog=error:other" in _pages_line()


def test_rows_words():
    assert [numbers_summary._rows(n) for n in (None, True, 0, 1, 9, 10, 99, 100)] == [
        "-", "-", "0", "1-9", "1-9", "10-99", "10-99", "100+"]


def test_share_words():
    assert [numbers_summary._share(p, 100) for p in (0, 9, 10, 49, 50, 100)] == [
        "none", "low", "some", "some", "most", "most"]


def test_numbers_lines_fit_echo_ctl_limit_with_longest_codes():
    """Строка metrika/goals с самыми длинными кодами не выходит за предел echo-ctl (300 знаков), признаки страниц
    идут отдельной строкой metrika/pages (приемка «документы» PR 872, Д2)."""
    longest = max(sh.ERROR_CODES, key=len)
    s = {"key": "goals", "status": "error", "reason": longest, "values": 12, "total": 12, "data": "2026-12-15",
         "period": "2026-11-18..2026-12-15", "attempt": "2026-12-18T06:30Z", "result": longest, "robots": "differ",
         "leads": "not_chosen", "sources": "error:" + longest, "unknown": "-", "ai_ads": "-",
         "pages": "error:" + "x" * 40, "pagesum": "nocmp", "pageown": "most", "pageblog": "yes",
         "pagenp": "some", "pageoth": "none", "pageseg": "yes", "pageblogby": "names", "pagerows": "10-99",
         "pvrows": "100+", "pvblog": "error:bad_response:http_bad_request" + "x" * 30, "pvseg": "cut"}
    goals, pages = numbers_summary._line("metrika", s), numbers_summary._pages_line(s)
    assert "pages=" not in goals and pages.startswith("  metrika/pages: pages=error:")
    assert all(re.fullmatch(r"[A-Za-z0-9 _=:.,()/+-]{0,300}", ln) for ln in (goals, pages)), (len(goals), len(pages))
