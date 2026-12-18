"""Вклад статей по дням для своих дат (остаток Issue 865, миграция 0087): сбор дня тем же кодом, что снимок периода,
сумма дней за диапазон, «нет данных» при недостающем дне, отпечаток набора статей, ноль Google только при более
позднем дне со строками, маршрут с from и to, фильтр групп и стирание Google. Google и Яндекс не вызываются."""
from datetime import date, timedelta

import pytest
from sqlalchemy import func, select
from test_article_contribution import COUNTER, LAST, SITE, TODAY, FakeGoogle, FakeMetrika, H, setup
from test_article_results import published
from test_google_metrics import genv, ggw  # noqa: F401  (фикстуры)

from echo_api import article_days as ad
from echo_api import connections as conns
from echo_api import lead_goals
from echo_api.collect_budget import Budget
from echo_api.database import session_factory
from echo_api.models import ArticleDay, ArticleDayPage, Site


class DayGoogle(FakeGoogle):
    """Итог сайта по дню: site_by_day[день] (None: Google не прислал строк), иначе self.site."""

    def __init__(self):
        super().__init__()
        self.site_by_day = {}

    def gsc_site_by_page(self, token, site_url, start, end):
        self.calls.append(("site", start, end))
        self._fail()
        return self.site_by_day.get(start, self.site)


@pytest.fixture
def fg():
    return DayGoogle()


@pytest.fixture
def fm():
    return FakeMetrika()


def collect(cid, gw, fg, fm, ggw=None, today=TODAY):  # noqa: F811
    return ad.collect_client(session_factory(), cid, (gw, fm), (ggw, fg) if ggw is not None else None,
                             Budget(240), today)


def collect_all(cid, gw, fg, fm, ggw=None, rounds=10):  # noqa: F811
    for _ in range(rounds):
        c = collect(cid, gw, fg, fm, ggw=ggw)
        if not c["day_later"]:
            return c
    raise AssertionError("дни не собрались")


def view(db, cid, first, last, hide=False):
    db.expire_all()
    return ad.view(db, cid, first, last, hide_google=hide)


def test_days_from_first_article_newest_first_and_capped_per_run(web, db, gw, genv, ggw, fg, fm, monkeypatch):  # noqa: F811
    cid, a, b = setup(web, db, ggw)  # статья a вышла 60 дней назад, b 10 дней назад
    monkeypatch.setattr(ad, "CALLS_PER_RUN", 20)
    fm.rows = [("https://example.ru/blog/a/", 3, {})]
    c = collect(cid, gw, fg, fm, ggw=ggw)
    # Google: итог сайта и один запрос страниц на день, 20 вызовов = 10 дней; Метрика: 20 дней; новые первыми
    assert c["day_ok"] == 30 and c["day_later"] == 2, c
    days = [x[1] for x in fg.calls if x[0] == "site"]
    assert days[0] == LAST.isoformat() and days == sorted(days, reverse=True)
    assert all(x[1] == x[2] for x in fg.calls)  # каждый вызов за один день
    assert fm.calls[0][:2] == (LAST, LAST)
    c = collect_all(cid, gw, fg, fm, ggw=ggw)
    first = TODAY - timedelta(days=60)
    n = (LAST - first).days + 1
    assert db.scalar(select(func.count()).select_from(ArticleDay).where(ArticleDay.client_id == cid)) == 2 * n
    assert db.scalar(select(func.min(ArticleDay.day)).where(ArticleDay.client_id == cid)) == first
    # все дни собраны: следующий прогон ничего не читает
    k, m = len(fg.calls), len(fm.calls)
    assert collect(cid, gw, fg, fm, ggw=ggw)["day_ok"] == 0 and (len(fg.calls), len(fm.calls)) == (k, m)


def test_range_is_sum_of_days_with_share_and_top(web, db, gw, genv, ggw, fg, fm):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fg.site = {"impressions": 100, "clicks": 5}
    fg.pages = {"https://example.ru/blog/a/": (10, 1)}
    fm.goals = [7]
    site = db.scalar(select(Site).where(Site.client_id == cid))
    lead_goals.save(site, [7])
    site.lead_goals_counter = COUNTER
    db.commit()
    fm.rows = [("https://example.ru/blog/a/", 3, {7: 1}), ("https://example.ru/price/", 7, {})]
    collect_all(cid, gw, fg, fm, ggw=ggw)
    first = LAST - timedelta(days=6)
    body = view(db, cid, first, LAST)
    g, m = body["google_search"], body["metrika"]
    assert body["status"] == "ok" and body["range"] == {"from": first.isoformat(), "to": LAST.isoformat()}
    assert g["values"] == {"impressions": 70, "clicks": 7} and g["site"] == {"impressions": 700, "clicks": 35}
    assert g["share"] == {"impressions": 10.0, "clicks": 20.0} and g["zero_days"] == 0
    assert m["values"] == {"visits": 21, "leads": 7} and m["site"] == {"visits": 70, "leads": 7}
    assert (m["from"], m["to"]) == (first.isoformat(), LAST.isoformat()) and m["days_missing"] == 0
    assert body["top"][0]["publication_id"] == str(a) and body["top"][0]["visits"] == 21
    assert body["top"][0]["clicks"] == 7


def test_missing_day_gives_no_number_not_partial_sum(web, db, gw, genv, ggw, fg, fm):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fm.rows = [("https://example.ru/blog/a/", 3, {})]
    collect_all(cid, gw, fg, fm, ggw=ggw)
    gap = LAST - timedelta(days=3)
    db.execute(ArticleDay.__table__.delete().where(ArticleDay.client_id == cid, ArticleDay.source == "metrika",
                                                   ArticleDay.day == gap))
    db.commit()
    m = view(db, cid, LAST - timedelta(days=6), LAST)["metrika"]
    assert (m["status"], m["reason"], m["days_missing"]) == ("no_data", "days_missing", 1)
    assert m["values"] == {"visits": None, "leads": None}
    # диапазон без этого дня считается
    assert view(db, cid, gap + timedelta(days=1), LAST)["metrika"]["values"]["visits"] == 9


def test_new_article_rereads_only_days_after_its_publication(web, db, gw, genv, ggw, fg, fm):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fm.rows = [("https://example.ru/blog/a/", 3, {})]
    collect_all(cid, gw, fg, fm, ggw=ggw)
    day = TODAY - timedelta(days=5)
    published(db, cid, "c", day, url="https://example.ru/blog/c/")
    # до пересбора дни после выхода новой статьи не считаются: набор статей другой
    assert view(db, cid, day, LAST)["metrika"]["reason"] == "days_missing"
    assert view(db, cid, LAST - timedelta(days=30), day - timedelta(days=1))["metrika"]["status"] == "ok"
    n = len(fm.calls)
    c = collect(cid, gw, fg, fm)
    assert c["day_ok"] == (LAST - day).days + 1 and len(fm.calls) - n == (LAST - day).days + 1
    assert view(db, cid, day, LAST)["metrika"]["status"] == "ok"


def test_google_day_without_rows_is_zero_only_before_a_later_day_with_rows(web, db, gw, genv, ggw, fg, fm):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    quiet = LAST - timedelta(days=2)
    fg.site_by_day = {quiet.isoformat(): None, LAST.isoformat(): None}
    collect_all(cid, gw, fg, fm, ggw=ggw)
    g = view(db, cid, LAST - timedelta(days=6), LAST - timedelta(days=1))["google_search"]
    assert g["status"] == "ok" and g["zero_days"] == 1 and g["site"]["impressions"] == 5 * 1000
    # последний день без строк и позже строк нет: это «нет данных», а не ноль
    g = view(db, cid, LAST - timedelta(days=6), LAST)["google_search"]
    assert (g["status"], g["reason"], g["days_missing"]) == ("no_data", "days_missing", 1)


def test_range_before_first_article_starts_at_data_from(web, db, gw, genv, ggw, fg, fm):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fm.rows = [("https://example.ru/blog/a/", 2, {})]
    collect_all(cid, gw, fg, fm, ggw=ggw)
    first_article = TODAY - timedelta(days=60)
    body = view(db, cid, first_article - timedelta(days=30), first_article + timedelta(days=4))
    assert body["data_from"] == first_article.isoformat()
    assert body["metrika"]["from"] == first_article.isoformat() and body["metrika"]["values"]["visits"] == 10
    assert view(db, cid, date(2020, 1, 1), date(2020, 1, 31))["reason"] == "no_articles"


def test_route_custom_range_validation_support_and_google_erase(web, db, gw, genv, ggw, fg, fm):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fg.pages = {"https://example.ru/blog/a/": (10, 1)}
    fm.rows = [("https://example.ru/blog/a/", 3, {})]
    collect_all(cid, gw, fg, fm, ggw=ggw)
    rng = {"period": "custom", "from": (LAST - timedelta(days=6)).isoformat(), "to": LAST.isoformat()}
    r = web.get("/api/site/articles-contribution", params=rng, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["metrika"]["values"]["visits"] == 21 and r.json()["google_search"]["values"]["clicks"] == 7
    for bad in ({"period": "custom"}, {"period": "28", "from": "2026-12-01", "to": "2026-12-02"},
                {"period": "custom", "from": "2026-12-05", "to": "2026-12-01"}):
        assert web.get("/api/site/articles-contribution", params=bad, headers=H).status_code == 422
    # фильтр групп за свои даты: Метрика по статьям суммой дней, а не «не поддерживается»
    p = web.get("/api/site/health/periods", params={"source": "goals", "scope": "echo", **rng}, headers=H).json()
    assert p["status"] == "ok" and p["current"]["values"]["visits_organic"] == 21
    # режим поддержки: числа Google скрыты
    hidden = view(db, cid, LAST - timedelta(days=6), LAST, hide=True)["google_search"]
    assert hidden["reason"] == "support_hidden" and hidden["values"]["clicks"] is None
    # отключение Google стирает дни Google, дни Метрики остаются
    conns.erase_google_data(db, cid)
    db.commit()
    left = {s for (s,) in db.execute(select(ArticleDay.source).where(ArticleDay.client_id == cid)).all()}
    assert left == {"metrika"}
    assert not db.scalar(select(func.count()).select_from(ArticleDayPage).where(
        ArticleDayPage.client_id == cid, ArticleDayPage.source == "google_search"))


def test_failure_keeps_other_days_and_waits_min_gap(web, db, gw, genv, ggw, fg, fm):  # noqa: F811
    from echo_api import yandex_api as ya
    cid, a, b = setup(web, db, ggw)
    fm.rows = [("https://example.ru/blog/a/", 3, {})]
    fm.errors = [ya.ApiError("unavailable")]
    c = collect(cid, gw, fg, fm)
    assert c["day_failed_unavailable"] == 1, c
    row = db.get(ArticleDay, (cid, "metrika", LAST))
    assert row.status == "error" and row.fetched_at is None
    n = len(fm.calls)
    collect(cid, gw, fg, fm)
    assert all(call[0] != LAST for call in fm.calls[n:])  # после сбоя день не перечитывается раньше MIN_GAP
    assert view(db, cid, LAST - timedelta(days=1), LAST)["metrika"]["reason"] == "error"


def test_prune_without_articles(web, db, gw, genv, ggw, fg, fm):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    fm.rows = [("https://example.ru/blog/a/", 3, {})]
    collect(cid, gw, fg, fm)
    assert db.scalar(select(func.count()).select_from(ArticleDay).where(ArticleDay.client_id == cid))
    from echo_api.models import Article, now
    for art in db.scalars(select(Article).where(Article.client_id == cid)):
        art.withdrawn_at = now()  # все статьи сняты: считать нечего, дни удаляются
    db.commit()
    c = collect(cid, gw, fg, fm)
    assert c["day_nothing_to_do"] == 1 and c["day_pruned"] > 0
    assert not db.scalar(select(func.count()).select_from(ArticleDay).where(ArticleDay.client_id == cid))
    assert SITE  # тот же сайт Search Console, что у снимков периода
