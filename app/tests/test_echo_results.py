"""Результаты Echo AI для Главной (Issue #865, пакет П3): GET /api/home/results. Только чтение из базы: сколько статей
вышло, сколько в поиске, правки страниц, вклад статей, динамика по месяцам, выполненное и запланированное.
Нет данных = None с причиной, не ноль; Google скрыт в режиме поддержки (решение 110); клиенты изолированы."""
from datetime import UTC, date, datetime, timedelta

import pytest
from helpers import ORIGIN
from sqlalchemy import select
from test_article_results import published
from test_google_metrics import genv, ggw  # noqa: F401  (фикстуры)
from test_google_metrics import world as gworld
from test_publisher import new_article, pub, variant

from echo_api import article_results as ar
from echo_api import echo_results as er
from echo_api import metric_days
from echo_api.models import (
    Article,
    ArticleResult,
    ArticleSearchDay,
    ServicePackage,
    Site,
    SiteEdit,
    SiteEditSetting,
    YandexQaDay,
    now,
)

TODAY = date(2026, 12, 15)
H = {"Origin": ORIGIN}


@pytest.fixture
def started_on(monkeypatch):
    holder = {"day": None}
    monkeypatch.setattr(metric_days, "start_date", lambda db, cid: holder["day"])
    return holder


def view(db, cid, period="28", hide=False, today=TODAY):
    db.expire_all()
    return er.view(db, cid, period, hide_google=hide, today=today)


def site_of(db, cid):
    return db.scalar(select(Site).where(Site.client_id == cid))


def at(day: date, hour=9):
    return datetime(day.year, day.month, day.day, hour, 0, tzinfo=UTC)


def index_row(db, cid, pid, state, status="ok"):
    db.add(ArticleResult(publication_id=pid, source=ar.SOURCE_INDEX, span="index", client_id=cid,
                         subject="https:example.ru:443", status=status, state=state if status == "ok" else None,
                         error=None if status == "ok" else "http_500"))
    db.commit()


def google_row(db, cid, pid, span, impressions, status="ok", subject="sc-domain:example.ru"):
    ok = status == "ok"
    db.add(ArticleResult(publication_id=pid, source=ar.SOURCE_GOOGLE, span=span, client_id=cid, subject=subject,
                         status=status, impressions=impressions if ok else None, clicks=0 if ok else None))
    db.commit()


def edit(db, cid, pid, status="verified", day=TODAY, field="title"):
    site = site_of(db, cid)
    db.add(SiteEdit(client_id=cid, site_id=site.id, publication_id=pid, post_id=1, post_url="https://example.ru/x/",
                    field=field, before_value="a", after_value="b", before_modified="2026-01-01T00:00:00",
                    before_sha="0" * 64, status=status, expires_at=now() + timedelta(days=3),
                    verified_at=at(day) if status in ("verified", "rolled_back") else None))
    db.commit()


# ---- работы периода -------------------------------------------------------------------------------------------------

def test_published_counts_articles_once_and_only_in_window(web, db, genv, ggw, started_on):  # noqa: F811
    cid = gworld(web, db, ggw)
    aid = new_article(db, cid, slug="a", variants=(variant("tg"),))
    for channel, day in (("site", TODAY - timedelta(days=3)), ("tg", TODAY - timedelta(days=1))):
        row = pub(db, aid, channel)
        row.status, row.url, row.published_at = "published", "https://example.ru/a/", at(day)
    db.commit()
    published(db, cid, "old", TODAY - timedelta(days=40))
    published(db, cid, "gone", TODAY - timedelta(days=2), withdrawn=True)
    # статья, вышедшая и на сайт, и в Telegram, считается один раз
    w = view(db, cid)["work"]["published"]
    assert w == {"period": 1, "site": 1, "total": 2}
    assert view(db, cid, "90")["work"]["published"] == {"period": 2, "site": 2, "total": 2}


def test_one_window_rule_for_period_and_site(web, db, genv, ggw, started_on):  # noqa: F811
    """Статья вышла в Telegram до окна, а на сайте в окне: она статья периода и «на сайте» (одно правило), строка
    «Выполнено» стоит на дне выхода в окне; «на сайте» никогда не больше числа периода."""
    cid = gworld(web, db, ggw)
    aid = new_article(db, cid, slug="late-site", variants=(variant("tg"),))
    for channel, day in (("tg", TODAY - timedelta(days=40)), ("site", TODAY - timedelta(days=3))):
        row = pub(db, aid, channel)
        row.status, row.url, row.published_at = "published", "https://example.ru/late-site/", at(day)
    db.commit()
    body = view(db, cid)
    assert body["work"]["published"] == {"period": 1, "site": 1, "total": 1}
    assert [(d["kind"], d["day"]) for d in body["done"]] == [("published", (TODAY - timedelta(days=3)).isoformat())]
    assert body["history"][-1]["cumulative"] == 1


def test_no_articles_is_a_real_zero_but_start_without_date_is_no_data(web, db, genv, ggw, started_on):  # noqa: F811
    cid = gworld(web, db, ggw)
    body = view(db, cid)
    assert body["work"]["published"] == {"period": 0, "site": 0, "total": 0}
    assert body["work"]["in_search"]["yandex"]["reason"] == "no_articles"
    assert body["history"] == [] and body["done"] == [] and body["done_total"] == 0
    start = view(db, cid, "start")
    assert start["reason"] == "start_unknown" and start["from"] is None
    assert start["work"]["published"]["period"] is None and start["work"]["published"]["total"] == 0
    with pytest.raises(er.PeriodError):
        view(db, cid, "7")


def test_start_period_counts_from_start_date(web, db, genv, ggw, started_on):  # noqa: F811
    cid = gworld(web, db, ggw)
    published(db, cid, "before", TODAY - timedelta(days=50))
    published(db, cid, "after", TODAY - timedelta(days=10))
    started_on["day"] = TODAY - timedelta(days=20)
    body = view(db, cid, "start")
    assert body["from"] == (TODAY - timedelta(days=20)).isoformat() and body["to"] == TODAY.isoformat()
    assert body["work"]["published"]["period"] == 1
    started_on["day"] = TODAY + timedelta(days=5)
    assert view(db, cid, "start")["reason"] == "too_early"


def test_start_next_month_with_published_article_does_not_fail(web, db, genv, ggw, started_on):  # noqa: F811
    """Тариф начинается в следующем месяце (service_package разрешает дату в будущем), а статья уже вышла: ответ
    есть при любом периоде, пути «с начала» нет (работа еще не началась), число статей периода как есть."""
    cid = gworld(web, db, ggw)
    published(db, cid, "early", TODAY - timedelta(days=4))
    started_on["day"] = date(2027, 1, 1)
    for period in ("28", "90", "start"):
        body = view(db, cid, period)
        assert body["history"] == []
    assert view(db, cid)["work"]["published"]["period"] == 1
    assert view(db, cid, "start")["reason"] == "too_early"


# ---- в поиске -------------------------------------------------------------------------------------------------------

def test_yandex_in_search_from_webmaster_state(web, db, gw, genv, ggw, started_on):  # noqa: F811
    cid = gworld(web, db, ggw)
    a = published(db, cid, "a", TODAY - timedelta(days=30))
    b = published(db, cid, "b", TODAY - timedelta(days=20))
    c = published(db, cid, "c", TODAY - timedelta(days=2))
    y = view(db, cid)["work"]["in_search"]["yandex"]
    assert y["status"] == "no_data" and y["reason"] == "not_checked_yet" and y["in_search"] is None
    index_row(db, cid, a, "in_search")
    index_row(db, cid, b, "not_in_search")
    index_row(db, cid, c, None, status="error")  # ответ Вебмастера с ошибкой: не «в поиске» и не «проверена»
    y = view(db, cid)["work"]["in_search"]["yandex"]
    assert (y["status"], y["in_search"], y["checked"], y["total"]) == ("ok", 1, 2, 3)
    site_of(db, cid).webmaster_host_id = None
    db.commit()
    assert view(db, cid)["work"]["in_search"]["yandex"]["reason"] == "no_site"


def test_google_shown_counts_only_answered_spans_of_selected_site(web, db, genv, ggw, started_on):  # noqa: F811
    cid = gworld(web, db, ggw)
    a = published(db, cid, "a", TODAY - timedelta(days=40))
    b = published(db, cid, "b", TODAY - timedelta(days=30))
    c = published(db, cid, "c", TODAY - timedelta(days=30))
    google_row(db, cid, a, "after7", 0)
    google_row(db, cid, a, "after28", 12)
    google_row(db, cid, b, "after7", None, status="no_rows")
    google_row(db, cid, c, "after7", 50, subject="https://other.example/")  # чужой ресурс Search Console
    d = published(db, cid, "d", TODAY - timedelta(days=40))
    google_row(db, cid, d, "after7", 0)  # проверена, но ни одного показа: не «показывалась»
    google_row(db, cid, d, "after28", 0)
    g = view(db, cid)["work"]["in_search"]["google"]
    assert (g["status"], g["shown"], g["checked"], g["total"]) == ("ok", 1, 3, 4)
    hidden = view(db, cid, hide=True)["work"]["in_search"]["google"]
    assert hidden["reason"] == "support_hidden" and hidden["shown"] is None and hidden["checked"] is None


def test_google_not_connected_is_reason_not_zero(web, db, genv, ggw, started_on):  # noqa: F811
    cid = gworld(web, db, ggw, google=False)
    published(db, cid, "a", TODAY - timedelta(days=40))
    g = view(db, cid)["work"]["in_search"]["google"]
    assert g["status"] == "no_data" and g["reason"] == "not_connected" and g["shown"] is None


# ---- улучшено страниц -----------------------------------------------------------------------------------------------

def test_improved_pages_need_permission_and_count_verified_once(web, db, genv, ggw, started_on):  # noqa: F811
    cid = gworld(web, db, ggw)
    a = published(db, cid, "a", TODAY - timedelta(days=40))
    b = published(db, cid, "b", TODAY - timedelta(days=40))
    imp = view(db, cid)["work"]["improved"]
    assert imp["status"] == "no_data" and imp["reason"] == "not_enabled" and imp["period"] is None
    db.add(SiteEditSetting(site_id=site_of(db, cid).id, client_id=cid, enabled=True))
    db.commit()
    assert view(db, cid)["work"]["improved"] == {"status": "ok", "reason": None, "period": 0, "total": 0}
    edit(db, cid, a, day=TODAY - timedelta(days=2), field="title")
    edit(db, cid, a, day=TODAY - timedelta(days=1), field="excerpt")
    edit(db, cid, b, status="rolled_back", day=TODAY - timedelta(days=1))
    edit(db, cid, b, status="proposed")
    edit(db, cid, b, day=TODAY - timedelta(days=60))
    imp = view(db, cid)["work"]["improved"]
    assert (imp["period"], imp["total"]) == (1, 2)
    assert view(db, cid)["planned"]["edits_waiting"] == 1


def test_improved_on_other_engines_is_not_available(web, db, genv, ggw, started_on):  # noqa: F811
    cid = gworld(web, db, ggw)
    site_of(db, cid).engine = "tilda"
    db.commit()
    assert view(db, cid)["work"]["improved"]["reason"] == "not_available"


# ---- Яндекс по адресам статей ---------------------------------------------------------------------------------------

def test_yandex_clicks_off_by_default_then_only_final_days(web, db, genv, ggw, started_on, monkeypatch):  # noqa: F811
    cid = gworld(web, db, ggw)
    a = published(db, cid, "a", TODAY - timedelta(days=60))
    assert view(db, cid)["results"]["yandex"]["reason"] == "not_collected"
    monkeypatch.setenv(ar.QA_FLAG, "1")
    monkeypatch.setattr(ar, "FINAL_DAYS", 4)
    assert view(db, cid)["results"]["yandex"]["reason"] == "not_collected"  # чтений еще не было: досчитывать нечего
    db.add(YandexQaDay(client_id=cid, day=TODAY - timedelta(days=1), subject="s", read_age=1, impressions=1, clicks=1))
    db.commit()
    y = view(db, cid)["results"]["yandex"]
    assert y["reason"] == "not_final_yet" and y["clicks"] is None and y["days_total"] == 28
    last = TODAY - timedelta(days=3)
    for i, age in enumerate((9, 9, 2)):  # два дня окончательны, третий прочитан рано
        day = last - timedelta(days=i)
        db.add(YandexQaDay(client_id=cid, day=day, subject="s", read_age=age, impressions=10, clicks=2))
        db.add(ArticleSearchDay(publication_id=a, day=day, client_id=cid, subject="s", impressions=7, clicks=3))
    db.commit()
    y = view(db, cid)["results"]["yandex"]
    assert (y["status"], y["clicks"], y["impressions"], y["days"], y["days_total"]) == ("partial", 6, 14, 2, 28)
    # окно чисел сервисов кончается на 3 дня раньше окна работ (как у вклада статей), а не сегодня
    assert (y["from"], y["to"]) == ((last - timedelta(days=27)).isoformat(), last.isoformat())


# ---- вклад статей, динамика, выполненное ---------------------------------------------------------------------------

def test_results_carry_contribution_of_same_period(web, db, genv, ggw, started_on):  # noqa: F811
    cid = gworld(web, db, ggw)
    published(db, cid, "a", TODAY - timedelta(days=60))
    res = view(db, cid)["results"]["articles"]
    assert res["period"] == "28" and res["metrika"]["reason"] == "not_collected_yet"
    assert res["metrika"]["values"]["visits"] is None  # не собрано: не ноль
    assert view(db, cid, hide=True)["results"]["articles"]["google_search"]["reason"] in (
        "support_hidden", "not_collected_yet")


def test_history_by_month_with_cumulative_and_before_start(web, db, genv, ggw, started_on):  # noqa: F811
    cid = gworld(web, db, ggw)
    published(db, cid, "early", date(2026, 9, 20))
    published(db, cid, "oct", date(2026, 10, 5))
    published(db, cid, "dec1", date(2026, 12, 1))
    published(db, cid, "dec2", date(2026, 12, 10))
    started_on["day"] = date(2026, 10, 1)
    h = view(db, cid, "start")["history"]
    assert [(m["month"], m["published"], m["cumulative"], m["before"]) for m in h] == [
        ("2026-10", 1, 2, 1), ("2026-11", 0, 2, None), ("2026-12", 2, 4, None)]
    started_on["day"] = None  # без даты начала: с месяца первой статьи
    assert view(db, cid)["history"][0]["month"] == "2026-09"


def test_done_lists_publications_edits_and_plan_newest_first(web, db, genv, ggw, started_on):  # noqa: F811
    cid = gworld(web, db, ggw)
    a = published(db, cid, "a", TODAY - timedelta(days=5))
    published(db, cid, "b", TODAY - timedelta(days=1))
    published(db, cid, "old", TODAY - timedelta(days=50))
    db.add(SiteEditSetting(site_id=site_of(db, cid).id, client_id=cid, enabled=True))
    edit(db, cid, a, day=TODAY - timedelta(days=3))
    edit(db, cid, a, day=TODAY - timedelta(days=45), field="excerpt")  # правка вне окна в «Выполнено» не идет
    body = view(db, cid)
    assert [(d["kind"], d["day"]) for d in body["done"]] == [
        ("published", (TODAY - timedelta(days=1)).isoformat()), ("improved", (TODAY - timedelta(days=3)).isoformat()),
        ("published", (TODAY - timedelta(days=5)).isoformat())]
    assert body["done_total"] == 3 and body["done"][1]["title"] == "Как выбрать кухню: таблица размеров"
    assert body["done"][0]["channels"] == ["site"] and body["done"][0]["url"] == "https://example.ru/b/"


# ---- что дальше -----------------------------------------------------------------------------------------------------

def test_planned_month_queue_and_revising(web, db, genv, ggw, started_on):  # noqa: F811
    cid = gworld(web, db, ggw)
    assert view(db, cid)["planned"] == {"month": None, "package": False, "queue": [], "queue_total": 0,
                                        "revising": 0, "edits_waiting": 0}
    db.add(ServicePackage(client_id=cid, plan_title="Тест", articles_per_month=4, term_months=6,
                          started_on=TODAY - timedelta(days=5)))
    db.commit()
    published(db, cid, "a", TODAY - timedelta(days=1))
    sched = new_article(db, cid, slug="later", publish_after=at(TODAY + timedelta(days=4)))
    waiting = new_article(db, cid, slug="pr")
    pub(db, waiting).status = "awaiting"
    for slug, target in (("blog", "blog:blog.shop.ru"), ("tilda", "tilda:5001")):  # ждут страницу, а не слияния (#620)
        row = pub(db, new_article(db, cid, slug=slug))
        row.status, row.target = "awaiting", target
    rev = new_article(db, cid, slug="rev")
    db.get(Article, rev).status = "revision_requested"
    stuck = new_article(db, cid, slug="stuck")
    pub(db, stuck).status = "failed"  # сбой выхода: статья еще в очереди, «готовим к выходу», а не пропадает
    db.commit()
    p = view(db, cid)["planned"]
    assert p["month"]["due"] == 4 and p["month"]["published"] == 1 and p["month"]["remaining"] == 3
    states = [q["state"] for q in p["queue"]]
    assert sorted(states) == ["awaiting_merge", "in_progress", "in_progress", "in_progress", "scheduled"]
    assert p["queue_total"] == 5
    assert p["revising"] == 1
    assert [q["after"] for q in p["queue"] if q["state"] == "scheduled"] == [(TODAY + timedelta(days=4)).isoformat()]
    assert sched is not None


# ---- маршрут, поддержка, изоляция -----------------------------------------------------------------------------------

def test_route_isolation_and_support(web, db, gw, genv, ggw, started_on, monkeypatch):  # noqa: F811
    cid = gworld(web, db, ggw)
    a = published(db, cid, "mine", date.today() - timedelta(days=30))
    index_row(db, cid, a, "in_search")
    r = web.get("/api/home/results", params={"period": "28"}, headers=H)
    assert r.status_code == 200 and r.json()["work"]["in_search"]["yandex"]["in_search"] == 1
    assert web.get("/api/home/results", params={"period": "x"}, headers=H).status_code == 422
    other = __import__("test_publisher").make_client(db, slug="other", site="https://other.ru")
    published(db, other, "theirs", date.today() - timedelta(days=3), url="https://other.ru/theirs/")
    mine = r.json()
    assert mine["work"]["published"]["total"] == 1
    theirs = er.view(db, other, "28")
    assert theirs["work"]["published"]["total"] == 1 and theirs["work"]["in_search"]["yandex"]["in_search"] is None
    from echo_api import support
    assert "/api/home/results" in support.ALLOWED_GET


def test_other_client_data_never_changes_the_answer(web, db, genv, ggw, started_on, monkeypatch):  # noqa: F811
    """Изоляция (Issue #865, приемка «сломай» С2): у второго клиента есть все виды данных ответа (выходы, состояние
    в Вебмастере и Google, правки verified и proposed, план, дни Яндекса окончательные за все окно, очередь, сбой
    выхода, доработка, пакет), и ответ первого клиента при любом периоде остается тем же целиком."""
    from test_publisher import make_client

    from echo_api.models import Strategy
    monkeypatch.setenv(ar.QA_FLAG, "1")
    monkeypatch.setattr(ar, "FINAL_DAYS", 4)
    cid = gworld(web, db, ggw)
    started_on["day"] = TODAY - timedelta(days=60)
    mine = published(db, cid, "mine", TODAY - timedelta(days=20))
    index_row(db, cid, mine, "in_search")
    db.add(SiteEditSetting(site_id=site_of(db, cid).id, client_id=cid, enabled=True))
    db.add(YandexQaDay(client_id=cid, day=TODAY - timedelta(days=5), subject="s", read_age=9, impressions=1, clicks=1))
    db.add(ArticleSearchDay(publication_id=mine, day=TODAY - timedelta(days=5), client_id=cid, subject="s",
                            impressions=2, clicks=1))
    db.commit()
    before = {p: view(db, cid, p) for p in ("28", "90", "start")}
    assert before["28"]["results"]["yandex"]["status"] == "partial"

    other = make_client(db, slug="other", site="https://other.ru")
    osite = site_of(db, other)
    osite.webmaster_host_id, osite.gsc_site_url = "https:example.ru:443", "sc-domain:example.ru"  # тот же объект
    db.add(SiteEditSetting(site_id=osite.id, client_id=other, enabled=True))
    db.add(ServicePackage(client_id=other, plan_title="Другой", articles_per_month=9, term_months=6,
                          started_on=TODAY - timedelta(days=5)))
    db.commit()
    theirs = [published(db, other, "t%d" % i, TODAY - timedelta(days=i + 1), url="https://other.ru/t%d/" % i)
              for i in range(3)]
    for pid in theirs:
        index_row(db, other, pid, "in_search")
        google_row(db, other, pid, "after7", 40)
        edit(db, other, pid, day=TODAY - timedelta(days=2))
        edit(db, other, pid, status="proposed")
    for i in range(30):  # все дни окна окончательны у второго клиента
        day = TODAY - timedelta(days=3 + i)
        db.add(YandexQaDay(client_id=other, day=day, subject="s", read_age=20, impressions=50, clicks=9))
        db.add(ArticleSearchDay(publication_id=theirs[0], day=day, client_id=other, subject="s",
                                impressions=50, clicks=9))
    db.add(Strategy(client_id=other, site_id=osite.id, site_url="https://other.ru", version=1, veto_sha="0",
                    inputs=[], result={}, plan_sha="1" * 64, approved_at=at(TODAY - timedelta(days=1)),
                    approved_sha="1" * 64))
    new_article(db, other, slug="their-queue", publish_after=at(TODAY + timedelta(days=2)))
    waiting = new_article(db, other, slug="their-pr")
    pub(db, waiting).status = "awaiting"
    failed = new_article(db, other, slug="their-failed")
    pub(db, failed).status = "failed"
    rev = new_article(db, other, slug="their-rev")
    db.get(Article, rev).status = "revision_requested"
    db.commit()

    for p in ("28", "90", "start"):
        assert view(db, cid, p) == before[p], p
    # второй клиент свои данные видит: проверка, что они вообще попали в выборку
    t = view(db, other)
    assert t["work"]["published"]["period"] == 3 and t["work"]["improved"]["period"] == 3
    assert t["planned"]["queue_total"] == 3 and t["planned"]["revising"] == 1 and t["planned"]["edits_waiting"] == 3
    assert [d["kind"] for d in t["done"]].count("plan_approved") == 1


def test_no_causal_or_promise_words(web, db, genv, ggw, started_on):  # noqa: F811
    cid = gworld(web, db, ggw)
    published(db, cid, "a", TODAY - timedelta(days=3))
    text_ = str(view(db, cid)).lower()
    for word in ("благодаря", "гарантир", "из-за", "обеспечил"):
        assert word not in text_


def test_support_mode_reads_with_google_hidden(web, db, gw, monkeypatch):
    from test_support_mode import go, setup_two
    admin, petr, cid = setup_two(web, gw, monkeypatch)
    assert admin.post("/api/support/start", json=go(cid), headers=H).status_code == 200
    r = admin.get("/api/home/results", params={"period": "90"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["google_hidden"] is True and body["period"] == "90"
    assert petr.get("/api/home/results").json()["google_hidden"] is False
