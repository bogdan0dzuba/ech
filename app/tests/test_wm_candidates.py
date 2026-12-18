"""Кандидаты тем из запросов Яндекса по полосам позиций (Issue #679, пакет П2 направления OpenSEO #962, решение 980):
полосы 4-6 и 11-20 по округленной позиции, порог показов, запросы до трех слов, группировка по ключу темы, 3 на полосу и
не больше 10, исключение тем набора и отклоненных, «нет данных» с причиной, только просмотр сотрудником."""
from datetime import date, timedelta

from helpers import ORIGIN, sign_in
from sqlalchemy import select, update
from test_strategy_api import admin_import, setup_site, sign_boss, t, topics_body

from echo_api import webmaster_queries as wq
from echo_api.models import Connection, Site, StrategyTopicVeto, WmQuery, now

H = {"Origin": ORIGIN}
HOST = "https:shop.ru:443"
WORDS = ["белый", "черный", "красный", "зеленый", "синий", "желтый", "серый", "бежевый", "розовый", "оранжевый"]


def row(query, shows=50, position=5.0, clicks=1):
    return {"query": query, "shows": shows, "clicks": clicks, "position": position}


def put(db, cid, rows, status="ok", fetched=None, error=None, no_date=False):
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.webmaster_host_id = HOST
    old = db.get(WmQuery, cid)
    if old is not None:
        db.delete(old)
        db.flush()
    db.add(WmQuery(client_id=cid, host_id=HOST, status=status, error=error, dropped_pii=0, rows=rows,
                   period_from=date(2026, 11, 16), period_to=date(2026, 12, 13),
                   fetched_at=None if no_date else (fetched or now()),
                   attempted_at=now()))
    db.commit()


def make(web, db):
    sign_in(web)
    return setup_site(web, db)


def queries(out):
    return [(i["query"], i["band"]) for i in out["items"]]


def test_only_matching_queries_are_candidates(web, db):
    cid = make(web, db)
    put(db, cid, [
        row("ремонт котла", 100, 5.2), row("котел газовый", 60, 14.0),  # подходят
        row("позиция три", 90, 3.4), row("между полосами", 90, 8.0), row("мало показов", 19, 5.0),  # не подходят
    ])
    out = wq.candidates(db, cid)
    assert out["status"] == "ok" and out["reason"] is None and out["min_shows"] == 20 and out["max_words"] == 3
    assert queries(out) == [("ремонт котла", "top3"), ("котел газовый", "page1")]


def test_membership_without_cut(web, db):
    cid = make(web, db)
    # по одному запросу на проверку: срез «3 на полосу» не мешает
    cases = [(3.4, None), (3.5, "top3"), (6.4, "top3"), (6.5, None), (8.0, None), (10.4, None), (10.5, "page1"),
             (20.4, "page1"), (20.5, None)]
    for pos, band in cases:
        put(db, cid, [row("ремонт котла", 40, pos)])
        out = wq.candidates(db, cid)
        assert out["status"] == "ok"
        assert [i["band"] for i in out["items"]] == ([band] if band else []), pos
    put(db, cid, [row("ремонт котла", 19, 5.0)])
    assert wq.candidates(db, cid)["items"] == []  # ниже порога показов
    put(db, cid, [row("ремонт котла", 20, 5.0)])
    assert len(wq.candidates(db, cid)["items"]) == 1  # ровно порог


def test_long_queries_are_dropped_before_grouping(web, db):
    cid = make(web, db)
    put(db, cid, [row("ремонт газового котла дома", 500, 5.0), row("ремонт котла", 30, 5.0)])
    out = wq.candidates(db, cid)
    assert queries(out) == [("ремонт котла", "top3")]  # четыре слова: не кандидат и не складывается в группу
    assert out["items"][0]["shows"] == 30


def test_group_by_topic_key_sums_shows_and_weights_position(web, db):
    cid = make(web, db)
    # один ключ темы: словоформы, порядок слов, «купить» и город складываются
    put(db, cid, [row("кухонный уголок купить", 80, 14.0, 4), row("кухонный уголок москва", 20, 22.0, None),
                  row("уголок кухонный", 100, 12.0, 2)])
    out = wq.candidates(db, cid)
    assert len(out["items"]) == 1
    c = out["items"][0]
    assert c["query"] == "уголок кухонный"  # самый частый запрос группы
    assert c["shows"] == 200 and c["queries"] == 3
    assert c["clicks"] is None  # у одного запроса клики неизвестны: сумма «нет данных», не 6
    assert c["position"] == round((80 * 14 + 20 * 22 + 100 * 12) / 200, 1) and c["band"] == "page1"


def test_group_position_from_known_positions_only(web, db):
    cid = make(web, db)
    put(db, cid, [row("ремонт котла", 40, 5.0), row("ремонт котлов", 40, None)])
    c = wq.candidates(db, cid)["items"][0]
    assert c["shows"] == 80 and c["position"] == 5.0
    put(db, cid, [row("ремонт котла", 40, None)])
    assert wq.candidates(db, cid)["items"] == []  # позиции нет совсем: не кандидат и не нулевая позиция


def test_three_per_band_ten_total_sorted_by_shows(web, db):
    cid = make(web, db)
    top = [row("%s котел" % w, 100 + i, 5.0) for i, w in enumerate(WORDS[:5])]
    page = [row("%s диван" % w, 300 + i, 15.0) for i, w in enumerate(WORDS[5:])]
    put(db, cid, top + page)
    out = wq.candidates(db, cid)
    assert len(out["items"]) == 6
    assert [i["band"] for i in out["items"]].count("top3") == 3
    assert [i["shows"] for i in out["items"]] == [304, 303, 302, 104, 103, 102]
    assert wq.CAND_TOTAL == 10  # общий предел задан отдельно от полос


def test_total_cap_applies(web, db, monkeypatch):
    cid = make(web, db)
    monkeypatch.setattr(wq, "CAND_PER_BAND", 8)
    monkeypatch.setattr(wq, "CAND_TOTAL", 5)
    put(db, cid, [row("%s шкаф" % w, 100 + i, 5.0) for i, w in enumerate(WORDS[:8])])
    assert len(wq.candidates(db, cid)["items"]) == 5


def test_excluded_keys_are_not_offered(web, db):
    cid = make(web, db)
    put(db, cid, [row("ремонт котла", 40, 5.0), row("диван угловой", 40, 5.0)])
    from echo_api import strategy as st
    out = wq.candidates(db, cid, frozenset({st.topic_key("ремонт котлов")}))  # словоформа того же ключа
    assert queries(out) == [("диван угловой", "top3")]


def test_known_topic_keys_cover_topic_set_and_vetoes(web, db, gw, monkeypatch):
    from echo_api import strategy as st
    from echo_api import strategy_service as svc
    cid = make(web, db)
    assert svc.known_topic_keys(db, cid) == frozenset()
    b = sign_boss(gw, monkeypatch)
    assert admin_import(b, cid, topics_body(db, cid, t("диван угловой"))).status_code == 201
    assert svc.known_topic_keys(db, cid) == {st.topic_key("диван угловой")}
    put(db, cid, [row("угловой диван", 40, 5.0), row("шкаф купе", 40, 5.0)])
    out = wq.candidates(db, cid, svc.known_topic_keys(db, cid))
    assert queries(out) == [("шкаф купе", "top3")]


def test_no_data_has_reason_not_empty_list_as_zero(web, db):
    cid = make(web, db)
    out = wq.candidates(db, cid)
    assert out["status"] == "no_data" and out["items"] == [] and out["reason"] in ("no_host", "not_collected")
    put(db, cid, [row("ремонт котла", 40, 5.0)], fetched=now() - timedelta(days=wq.STALE_DAYS))
    out = wq.candidates(db, cid)
    assert out["status"] == "no_data" and out["reason"] == "stale" and out["items"] == [] and out["reason_text"]
    put(db, cid, [], status="empty")
    assert wq.candidates(db, cid)["reason"] == "empty"
    put(db, cid, [], status="error", error="rate_limited")
    assert wq.candidates(db, cid)["reason"] == "rate_limited"
    put(db, cid, [row("ремонт котла", 40, 5.0)])
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.webmaster_host_id = "https:other.ru:443"
    db.commit()
    assert wq.candidates(db, cid)["reason"] == "host_changed"  # снимок прежнего сайта не показывается


def test_ok_without_candidates_is_ok_with_empty_items(web, db):
    cid = make(web, db)
    put(db, cid, [row("ремонт котла", 40, 2.0)])
    out = wq.candidates(db, cid)
    assert out["status"] == "ok" and out["items"] == [] and out["fetched_at"]  # данные есть, подходящих нет


def test_old_snapshot_with_error_keeps_rows_until_stale(web, db):
    cid = make(web, db)
    put(db, cid, [row("ремонт котла", 40, 5.0)], status="error", error="rate_limited")
    assert len(wq.candidates(db, cid)["items"]) == 1  # сбой после снимка: прежние строки с их датой


def test_pii_like_rows_never_reach_candidates(web, db):
    # запись снимка отбрасывает ПДн (clean_rows); отбор не должен их возвращать, даже если строка попала в базу
    cid = make(web, db)
    kept, dropped = wq.clean_rows([{"query": "котел 89161234567", "shows": 90, "clicks": 1, "position": 5.0},
                                   {"query": "ремонт котла", "shows": 90, "clicks": 1, "position": 5.0}])
    assert dropped == 1
    put(db, cid, kept)
    assert queries(wq.candidates(db, cid)) == [("ремонт котла", "top3")]


def test_admin_route_adds_candidates_and_excludes_topic_set(web, db, gw, monkeypatch):
    cid = make(web, db)
    put(db, cid, [row("угловой диван", 80, 5.0), row("шкаф купе", 40, 15.0)])
    url = "/api/admin/clients/%s/webmaster-queries" % cid
    assert web.get(url).status_code in (401, 403)  # клиент кабинета не читает
    b = sign_boss(gw, monkeypatch)
    body = b.get(url).json()
    assert [i["query"] for i in body["candidates"]["items"]] == ["угловой диван", "шкаф купе"]
    assert body["candidates"]["bands"][0]["band"] == "top3"
    assert admin_import(b, cid, topics_body(db, cid, t("диван угловой"))).status_code == 201
    body = b.get(url).json()
    assert [i["query"] for i in body["candidates"]["items"]] == ["шкаф купе"]
    assert [r["query"] for r in body["rows"]][0] == "угловой диван"  # сами запросы по-прежнему в таблице


def test_candidates_do_not_touch_strategy_or_leave_the_server(web, db, gw, monkeypatch):
    cid = make(web, db)
    put(db, cid, [row("угловой диван", 80, 5.0)])
    b = sign_boss(gw, monkeypatch)
    assert admin_import(b, cid, topics_body(db, cid, t("шкаф купе на заказ"))).status_code == 201
    res = web.post("/api/strategy", headers=H).json()["strategy"]
    assert "угловой диван" not in str(res["result"]) and "candidates" not in str(res["result"])


def test_failed_first_collection_gives_real_reason_not_stale(web, db):
    # приемка PR 980, С1: record_error создает строку без даты снимка; причина та же, что в таблице ниже
    cid = make(web, db)
    put(db, cid, None, status="error", error="rate_limited", no_date=True)
    out = wq.candidates(db, cid)
    assert out["status"] == "no_data" and out["reason"] == "rate_limited" and out["items"] == []
    assert out["reason_text"] == wq.view(db, cid)["reason_text"]
    put(db, cid, None, status="error", error="token_rejected", no_date=True)  # ошибка после смены сайта: дата обнулена
    out = wq.candidates(db, cid)
    assert out["reason"] == "token_rejected" and out["reason_text"] == wq.view(db, cid)["reason_text"]
    put(db, cid, [], status="empty", fetched=now() - timedelta(days=30))  # «пусто» важнее возраста: так же в таблице
    assert wq.candidates(db, cid)["reason"] == "empty"


def test_candidates_need_live_yandex_connection(web, db):
    # приемка PR 980, С2 (М1, М1б): подключение живо = active или needs_action; отозванное закрывает отбор
    cid = make(web, db)
    put(db, cid, [row("ремонт котла", 40, 5.0)])
    for status, expected in (("active", "ok"), ("needs_action", "ok"), ("revoked", "no_data")):
        db.execute(update(Connection).where(Connection.client_id == cid).values(status=status))
        db.commit()
        out = wq.candidates(db, cid)
        assert out["status"] == expected, status
        if expected == "no_data":
            assert out["reason"] == "not_connected" and out["items"] == []
        else:
            assert len(out["items"]) == 1


def test_vetoed_topic_is_not_offered_through_route(web, db, gw, monkeypatch):
    # приемка PR 980, С2 (М9): отклоненная клиентом тема не предлагается ни функцией, ни маршрутом
    from echo_api import strategy as st
    from echo_api import strategy_service as svc
    cid = make(web, db)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    db.add(StrategyTopicVeto(client_id=cid, site_id=site.id, topic_key=st.topic_key("шкаф купе"), query="шкаф купе",
                             reason="не наше"))
    db.commit()
    assert svc.known_topic_keys(db, cid) == {st.topic_key("шкаф купе")}
    put(db, cid, [row("шкаф купе", 40, 5.0), row("угловой диван", 40, 5.0)])
    b = sign_boss(gw, monkeypatch)
    body = b.get("/api/admin/clients/%s/webmaster-queries" % cid).json()
    assert [i["query"] for i in body["candidates"]["items"]] == ["угловой диван"]
    assert body["candidates"]["per_band"] == wq.CAND_PER_BAND and body["candidates"]["total"] == wq.CAND_TOTAL


def test_band_is_decided_by_the_shown_position(web, db):
    # приемка PR 980, Р1: 6,46 показывается как 6,5 и в полосу «4-6» не входит; 6,44 это «6,4» и входит
    cid = make(web, db)
    for pos, band in ((6.46, None), (6.44, "top3"), (20.46, None), (20.44, "page1"), (10.44, None), (10.46, "page1")):
        put(db, cid, [row("ремонт котла", 40, pos)])
        items = wq.candidates(db, cid)["items"]
        assert [i["band"] for i in items] == ([band] if band else []), pos
        if band:
            assert items[0]["position"] == round(pos, 1)
