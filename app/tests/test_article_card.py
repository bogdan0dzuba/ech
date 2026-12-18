"""Карточка статьи раздела «Статьи» (Issue #865, пакет П4): GET /api/articles/{id}/card. Собирает сохраненное
(результаты по статье, снимки вклада, журнал, правила улучшения) и ничего не вызывает у Google и Яндекса."""
from datetime import timedelta

from fastapi.testclient import TestClient
from helpers import ORIGIN
from test_article_contribution import SITE, TODAY, collect, fg, fm, setup, started_on  # noqa: F401  (фикстуры)
from test_article_results import published
from test_google_metrics import genv, ggw  # noqa: F401  (фикстуры)
from test_publisher import make_client, new_article

from echo_api import article_card as card
from echo_api.main import app
from echo_api.models import Publication

H = {"Origin": ORIGIN}


def build(db, cid, aid, hide=False):
    db.expire_all()
    return card.build(db, cid, aid, hide_google=hide, today=TODAY)


def article_id(db, pub_id):
    return db.get(Publication, pub_id).article_id


def test_unpublished_article_has_honest_empty_blocks(web, db, genv, ggw):  # noqa: F811
    from test_google_metrics import world as gworld
    cid = gworld(web, db, ggw)
    aid = new_article(db, cid, slug="draft")
    body = build(db, cid, aid)
    assert body["published"] == [] and body["age_days"] is None and body["url"] is None
    assert body["results"]["reason"] == "not_published" and body["results"]["item"] is None
    assert body["periods"] == {}
    # журнал: получена и утверждена, без имен людей
    kinds = [h["kind"] for h in body["history"]]
    assert "article_imported" in kinds and "article_approved" in kinds
    assert all(set(h) == {"at", "kind", "by", "text"} for h in body["history"])
    # улучшения и чтение не выдуманы: «не записано» и «не собирается», не «не было» и не нули
    assert body["optimizations"] == {"status": "none_recorded", "items": []}
    assert body["reading"] == {"status": "not_collected"}
    # правила видят только возраст: возраст неизвестен = наблюдение, а не рекомендация
    rec = body["recommendation"]
    assert rec["inputs"] == "age_only" and rec["status"] == "observe" and rec["action"] is None


def test_published_article_results_periods_and_zero_is_not_invented(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    started_on["day"] = TODAY - timedelta(days=90)
    fm.rows = [("https://example.ru/blog/a/", 4, {})]
    fg.pages = {"https://example.ru/blog/a/": (500, 30)}
    collect(cid, gw, fg, fm, ggw=ggw)
    aid = article_id(db, a)
    body = build(db, cid, aid)
    assert body["age_days"] == 60 and body["url"] == "https://example.ru/blog/a/"
    assert body["results"]["reason"] is None and body["results"]["item"]["article_id"] == str(aid)
    p28 = body["periods"]["28"]
    assert p28["google"]["status"] == "ok" and p28["google"]["values"] == {"impressions": 500, "clicks": 30}
    assert p28["google"]["source"] == "Google Search Console"
    assert p28["metrika"]["values"]["visits"] == 4 and p28["metrika"]["values"]["leads"] is None
    assert p28["metrika"]["leads_reason"] == "not_chosen"  # цели не выбраны: заявок «ноль» не пишем
    assert p28["from"] and p28["to"]
    # вторая статья (вышла 10 дней назад, в снимке без строки): числа Метрики 0 только потому, что отчет полный
    other = build(db, cid, article_id(db, b))
    assert other["periods"]["28"]["metrika"]["values"]["visits"] == 0
    assert other["results"]["item"]["too_early"] is True  # младше 14 дней: рано судить


def test_article_published_after_period_is_not_given_zeroes(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    started_on["day"] = TODAY - timedelta(days=90)
    collect(cid, gw, fg, fm, ggw=ggw)
    late = published(db, cid, "late", TODAY - timedelta(days=2), url="https://example.ru/blog/late/")
    body = build(db, cid, article_id(db, late))
    for src in ("google", "metrika"):
        assert body["periods"]["28"][src]["status"] == "no_data"
        assert body["periods"]["28"][src]["reason"] == "published_after_period"
        assert all(v is None for v in body["periods"]["28"][src]["values"].values())


def test_no_start_date_means_no_data_for_start_period(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    collect(cid, gw, fg, fm, ggw=ggw)
    start = build(db, cid, article_id(db, a))["periods"]["start"]
    assert start["reason"] == "start_unknown" and start["google"]["status"] == "no_data" and start["from"] is None


def test_support_mode_hides_google_numbers_only(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    started_on["day"] = TODAY - timedelta(days=90)
    fm.rows = [("https://example.ru/blog/a/", 4, {})]
    fg.pages = {"https://example.ru/blog/a/": (500, 30)}
    collect(cid, gw, fg, fm, ggw=ggw)
    body = build(db, cid, article_id(db, a), hide=True)
    g = body["periods"]["28"]["google"]
    assert g["reason"] == "support_hidden" and all(v is None for v in g["values"].values())
    assert all(v is None for v in g["site"].values())
    assert body["periods"]["28"]["metrika"]["values"]["visits"] == 4  # Метрика поддержке видна
    for w in body["results"]["item"]["windows"].values():
        assert w["impressions"] is None and w["clicks"] is None


def test_withdrawn_article_has_no_numbers_and_rules_say_out_of_scope(web, db, genv, ggw):  # noqa: F811
    from test_google_metrics import world as gworld
    cid = gworld(web, db, ggw)
    pid = published(db, cid, "gone", TODAY - timedelta(days=40), url="https://example.ru/gone/", withdrawn=True)
    body = build(db, cid, article_id(db, pid))
    assert body["withdrawn"] is True and body["results"]["reason"] == "withdrawn"
    assert body["periods"] == {} and body["recommendation"]["status"] == "out_of_scope"


def test_old_article_without_inputs_is_no_data_not_keep(web, db, genv, ggw):  # noqa: F811
    from test_google_metrics import world as gworld
    cid = gworld(web, db, ggw)
    pid = published(db, cid, "old", TODAY - timedelta(days=60), url="https://example.ru/old/")
    rec = build(db, cid, article_id(db, pid))["recommendation"]
    assert rec["inputs"] == "age_only" and rec["status"] in ("no_data", "observe") and rec["status"] != "keep"
    assert rec["action"] is None  # одной правки из возраста не выводим


def test_route_isolation_and_login(web, db, genv, ggw):  # noqa: F811
    from test_google_metrics import world as gworld
    cid = gworld(web, db, ggw)
    mine = new_article(db, cid, slug="mine")
    other = make_client(db, slug="other", site="https://other.ru")
    theirs = new_article(db, other, slug="theirs")
    r = web.get("/api/articles/%s/card" % mine, headers=H)
    assert r.status_code == 200 and r.json()["article_id"] == str(mine)
    assert web.get("/api/articles/%s/card" % theirs, headers=H).status_code == 404
    assert web.get("/api/articles/00000000-0000-0000-0000-000000000000/card", headers=H).status_code == 404
    assert web.get("/api/articles/not-a-uuid/card", headers=H).status_code == 422
    assert TestClient(app).get("/api/articles/%s/card" % mine).status_code == 401


def test_history_is_limited_to_this_article_and_sorted(web, db, genv, ggw):  # noqa: F811
    from test_google_metrics import world as gworld
    from test_publisher import imp
    cid = gworld(web, db, ggw)
    one = new_article(db, cid, slug="one")
    two = new_article(db, cid, slug="two")
    imp(db, cid, "one", "v2")  # текст первой изменился после согласия: согласие сброшено
    h1, h2 = build(db, cid, one)["history"], build(db, cid, two)["history"]
    changed = [h for h in h1 if h["kind"] == "article_content_changed"]
    assert len(changed) == 1 and "заново" in changed[0]["text"]
    assert not [h for h in h2 if h["kind"] == "article_content_changed"]
    assert sum(h["kind"] == "article_imported" for h in h1) == 1 == sum(h["kind"] == "article_imported" for h in h2)
    assert [h["at"] for h in h1] == sorted((h["at"] for h in h1), reverse=True)
