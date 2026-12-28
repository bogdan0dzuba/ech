"""Карточка статьи раздела «Статьи» (Issue #865, пакет П4): GET /api/articles/{id}/card. Собирает сохраненное
(результаты по статье, снимки вклада, журнал, правила улучшения) и ничего не вызывает у Google и Яндекса."""
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from helpers import ORIGIN
from sqlalchemy import select
from test_article_contribution import SITE, TODAY, collect, fg, fm, setup, started_on  # noqa: F401  (фикстуры)
from test_article_results import published
from test_google_metrics import genv, ggw  # noqa: F401  (фикстуры)
from test_publisher import make_client, new_article

from echo_api import article_card as card
from echo_api import connections as conns
from echo_api.main import app
from echo_api.models import ArticleWindow, AuditLog, Publication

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


def test_numbers_are_hidden_after_google_is_disconnected(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, _ = setup(web, db, ggw)
    fg.pages = {"https://example.ru/blog/a/": (500, 30)}
    collect(cid, gw, fg, fm, ggw=ggw)
    conns.get(db, cid, provider=conns.GOOGLE).status = "revoked"  # сами числа еще в базе
    db.commit()
    google = build(db, cid, article_id(db, a))["periods"]["28"]["google"]
    assert (google["status"], google["reason"]) == ("no_data", "not_connected")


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
    assert len(changed) == 1 and "согласие сброшено" in changed[0]["text"]
    assert not [h for h in h2 if h["kind"] == "article_content_changed"]
    assert sum(h["kind"] == "article_imported" for h in h1) == 1 == sum(h["kind"] == "article_imported" for h in h2)
    assert [h["at"] for h in h1] == sorted((h["at"] for h in h1), reverse=True)


def block_of(body, period="28", source="metrika"):
    return body["periods"][period][source]


def test_article_published_after_snapshot_gets_no_data_not_zero(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    """Нулевых строк сборщик не пишет: «нет строки» это ноль только у статьи из набора снимка (приемка PR 883, З1)."""
    cid, a, b = setup(web, db, ggw)
    started_on["day"] = TODAY - timedelta(days=90)
    collect(cid, gw, fg, fm, ggw=ggw)
    new = published(db, cid, "fresh", TODAY - timedelta(days=1), url="https://example.ru/blog/fresh/")  # после снимка
    body = build(db, cid, article_id(db, new))
    for src in ("google", "metrika"):
        blk = body["periods"]["28"][src]
        assert blk["status"] == "no_data" and blk["reason"] == "published_after_period"
        assert all(v is None for v in blk["values"].values()) and all(v is None for v in blk["share"].values())


def test_article_published_before_snapshot_end_but_not_in_it_is_not_zero(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    started_on["day"] = TODAY - timedelta(days=90)
    collect(cid, gw, fg, fm, ggw=ggw)
    for r in db.scalars(select(ArticleWindow)):  # снимок сделан шесть дней назад
        r.fetched_at = datetime(TODAY.year, TODAY.month, TODAY.day, tzinfo=UTC) - timedelta(days=6)
    late = published(db, cid, "late2", TODAY - timedelta(days=4),
                     url="https://example.ru/blog/late2/")  # вышла после снимка, дата в периоде
    db.commit()
    blk = block_of(build(db, cid, article_id(db, late)), source="metrika")
    assert blk["status"] == "no_data" and blk["reason"] == "not_collected_yet" and blk["values"]["visits"] is None
    # статья из набора снимка без строки остается нулем: отчет полный (решение 864)
    assert block_of(build(db, cid, article_id(db, b)))["values"]["visits"] == 0


def test_shared_address_and_other_site_are_named_not_zero(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    """Адрес занят другой публикацией (Issue #928) или вне сайта Search Console: причина вместо нуля."""
    cid, a, b = setup(web, db, ggw)
    twin = published(db, cid, "twin", TODAY - timedelta(days=20), url="https://www.example.ru/blog/a/")
    away = published(db, cid, "away", TODAY - timedelta(days=20), url="https://blog.other.ru/x/")
    fm.rows, fg.pages = [("https://example.ru/blog/a/", 30, {})], {"https://example.ru/blog/a/": (9, 1)}
    collect(cid, gw, fg, fm, ggw=ggw)
    old = build(db, cid, article_id(db, a))
    for src in ("google", "metrika"):
        blk = block_of(old, source=src)
        assert (blk["status"], blk["reason"]) == ("no_data", "shared_address")
    assert block_of(build(db, cid, article_id(db, twin)))["values"]["visits"] == 30
    got = build(db, cid, article_id(db, away))
    assert block_of(got, source="google")["reason"] == "other_site" and block_of(got)["values"]["visits"] == 0


def test_article_older_snapshot_does_not_zero_new_article(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    started_on["day"] = TODAY - timedelta(days=90)
    collect(cid, gw, fg, fm, today=TODAY - timedelta(days=6), ggw=ggw)  # снимок до выхода новой статьи
    new = published(db, cid, "new5", TODAY - timedelta(days=5), url="https://example.ru/blog/new5/")
    blk = block_of(build(db, cid, article_id(db, new)))
    assert blk["status"] == "no_data" and blk["reason"] == "published_after_period"


def test_start_period_longer_than_search_console_history_is_named(web, db, gw, genv, ggw, fg, fm, started_on):  # noqa: F811
    cid, a, b = setup(web, db, ggw)
    started_on["day"] = TODAY - timedelta(days=600)
    collect(cid, gw, fg, fm, ggw=ggw)
    g = build(db, cid, article_id(db, a))["periods"]["start"]["google"]
    assert g["status"] == "no_data" and g["reason"] == "start_before_history"


def test_history_scope_order_limit_actor_and_publication_status(web, db, genv, ggw):  # noqa: F811
    from test_google_metrics import world as gworld
    cid = gworld(web, db, ggw)
    aid = new_article(db, cid, slug="hist")
    other = make_client(db, slug="other2", site="https://other2.ru")
    base = datetime(2027, 1, 1, tzinfo=UTC)
    for i in range(35):  # больше предела 30: остаются самые новые
        db.add(AuditLog(client_id=cid, actor_role="system", action="article_content_changed", object_id=str(aid),
                        detail={}, created_at=base + timedelta(minutes=i)))
    db.add(AuditLog(client_id=other, actor_role="client", action="article_rejected", object_id=str(aid),
                    detail={}, created_at=base + timedelta(days=1)))  # чужой клиент с тем же адресом статьи
    db.add(AuditLog(client_id=cid, actor_role="client", action="article_rejected", object_id=str(aid), detail={},
                    created_at=base + timedelta(days=2)))
    pub_row = db.scalar(select(Publication).where(Publication.article_id == aid))
    pub_row.published_at = base  # дата есть, а статус не published: «Вышла» не пишем
    db.commit()
    h = build(db, cid, aid)["history"]
    assert len(h) == 30
    assert h[0]["kind"] == "article_rejected" and h[0]["by"] == "client"  # самая новая, и это действие клиента
    assert sum(x["kind"] == "article_rejected" for x in h) == 1  # запись чужого клиента не вошла
    assert all(x["kind"] != "published" for x in h)
    assert [x["at"] for x in h] == sorted((x["at"] for x in h), reverse=True)
    assert h[-1]["at"] > (base + timedelta(minutes=4)).isoformat().replace("+00:00", "")[:19]  # самые старые отброшены
    assert {x["by"] for x in h if x["kind"] == "article_content_changed"} == {"echo"}
