"""План месяца клиента: плановые даты, комментарий к теме, замена темы из резерва, этап подготовки по теме
(приоритет 3 владельца 18.12.2026, docs/STRATEGY.md, раздел 6г). Сеть не вызывается."""
from datetime import UTC, date, datetime, timedelta

import pytest
from helpers import sign_in
from notify_support import make_article, make_client
from sqlalchemy import select
from test_strategy_api import H, admin_import, client_of, setup_site, sign_boss, t, topics_body

from echo_api import generation_input as gen
from echo_api import service_package as sp
from echo_api import strategy as st
from echo_api import strategy_plan as plan_mod
from echo_api import strategy_service as svc
from echo_api.models import (
    AuditLog,
    Client,
    Publication,
    ServicePackage,
    Site,
    Strategy,
    StrategyTopicNote,
    StrategyTopicPin,
    StrategyTopicVeto,
)

QUERIES = ["кухонный уголок", "шкаф купе на заказ", "диван угловой раскладной", "кровать с матрасом", "стеллаж для книг"]


def make_plan(web, db, gw, monkeypatch, cap=2, queries=QUERIES):
    """Клиент с сайтом, набором тем из пяти разных запросов и потолком `cap`; собранная версия 1."""
    sign_in(web)
    cid = client_of(db)
    setup_site(web, db)
    boss = sign_boss(gw, monkeypatch)
    body = topics_body(db, cid, *[t(q, demand=3000 - 100 * i) for i, q in enumerate(queries)])
    assert admin_import(boss, cid, body).status_code == 201
    url = "/api/admin/clients/%s/strategy-month" % cid
    assert boss.put(url, json={"month_articles": cap, "reason": "по договору"}, headers=H).status_code == 200
    r = web.post("/api/strategy", headers=H)
    assert r.status_code == 201, r.text
    return cid, boss, r.json()


def keys_of(view):
    return {c["query"]: c["key"] for c in view["strategy"]["result"]["topics"]}


def test_slot_dates_one_per_day_for_thirty_in_a_month():
    first = date(2027, 1, 1)
    days = plan_mod.slot_dates(first, 30, 31, 30)
    assert days == [first + timedelta(days=i) for i in range(30)]  # одна статья в день, без пропусков и повторов
    assert plan_mod.slot_dates(first, 12, 31, 12) == [first + timedelta(days=d) for d in
                                                       (0, 2, 5, 7, 10, 12, 15, 18, 20, 23, 25, 28)]
    assert plan_mod.slot_dates(first, 60, 30, 4) == [first, first, first + timedelta(days=1), first + timedelta(days=1)]


def test_schedule_follows_package_month_and_never_invents(db, web):
    sign_in(web)
    cid = client_of(db)
    today = date(2026, 12, 23)  # постоянный день: в феврале график 30 статей другой
    plan = {"status": "ok", "month_articles": 30, "reason": None, "topics": []}
    # нет начавшегося пакета: календарный месяц первой даты, график только ориентир
    sched, dates = plan_mod.schedule(db, cid, plan, None, 3, today=today)
    first = today + timedelta(days=plan_mod.LEAD_DAYS)
    assert sched["status"] == "ok" and sched["basis"] == "preview" and sched["from"] == first.isoformat()
    assert dates == [first, first + timedelta(days=1), first + timedelta(days=2)]
    # согласованный план идет от даты согласования, а не от сегодня
    approved = datetime(2026, 12, 13, 12, tzinfo=UTC)
    sched, dates = plan_mod.schedule(db, cid, plan, approved, 2)
    assert sched["basis"] == "approved"
    assert sched["from"] == (sp.local_day(approved) + timedelta(days=plan_mod.LEAD_DAYS)).isoformat()
    # месяц пакета берется по дате начала: февральский месяц пакета короче
    client = db.get(Client, cid)
    db.add(ServicePackage(client_id=client.id, plan_title="Старт", articles_per_month=30, term_months=12,
                          started_on=date(2027, 2, 1), opening_balance=0))
    db.commit()
    assert plan_mod._window_days(db, cid, date(2027, 2, 10)) == 28
    assert plan_mod._window_days(db, cid, date(2027, 3, 1)) == 31
    # потолка или плана нет: даты не придумываются, причина названа
    for bad in ({"status": "no_data", "reason": "нет тарифа", "month_articles": None, "topics": []},
                {"status": "ok", "month_articles": None}):
        sched, dates = plan_mod.schedule(db, cid, bad, None, 3)
        assert sched["status"] == "no_data" and dates == [] and sched["reason"]


def test_view_has_schedule_stages_and_reserve(web, db, gw, monkeypatch):
    cid, _boss, v = make_plan(web, db, gw, monkeypatch, cap=2)
    p = v["strategy"]["plan"]
    plan_keys = v["strategy"]["result"]["month_plan"]["topics"]
    assert len(plan_keys) == 2 and [i["key"] for i in p["items"]] == plan_keys
    assert p["schedule"]["status"] == "ok" and p["schedule"]["basis"] == "preview" and p["schedule"]["per_month"] == 2
    assert all(i["stage"] == "topic" and i["date"] and i["article_id"] is None for i in p["items"])
    assert p["items"][0]["date"] < p["items"][1]["date"]
    assert len(p["reserve"]) == 3 and not set(p["reserve"]) & set(plan_keys) and p["swap"] is True


def test_note_without_rejecting_keeps_plan_and_hash(web, db, gw, monkeypatch):
    cid, _boss, v = make_plan(web, db, gw, monkeypatch)
    key = v["strategy"]["result"]["month_plan"]["topics"][0]
    sha = v["strategy"]["plan_sha"]
    r = web.post("/api/strategy/topics/note", json={"key": key, "text": "  Упомяните доставку по области\x00 "}, headers=H)
    assert r.status_code == 200, r.text
    got = r.json()
    card = next(c for c in got["strategy"]["result"]["topics"] if c["key"] == key)
    assert card["note"]["text"] == "Упомяните доставку по области" and card["vetoed_now"] is None
    assert got["stale"] == [] and got["strategy"]["plan_sha"] == sha and got["vetoes"] == []
    assert key in got["strategy"]["result"]["month_plan"]["topics"]
    # журнал действий не хранит текст комментария
    log = db.scalars(select(AuditLog).where(AuditLog.action == "strategy.topic_note")).all()
    assert len(log) == 1 and log[0].detail == {"key": key, "cleared": False}
    # повтор заменяет текст, пустой текст удаляет, план после этого согласуется как раньше
    web.post("/api/strategy/topics/note", json={"key": key, "text": "Лучше про рассрочку"}, headers=H)
    assert db.scalars(select(StrategyTopicNote.note)).all() == ["Лучше про рассрочку"]
    r = web.post("/api/strategy/approve", json={"version": 1, "plan_sha": sha}, headers=H)
    assert r.status_code == 200 and r.json()["strategy"]["approved"] is True
    r = web.post("/api/strategy/topics/note", json={"key": key, "text": "После согласования"}, headers=H)  # комментарий разрешен
    assert r.status_code == 200
    r = web.post("/api/strategy/topics/note", json={"key": key, "text": " "}, headers=H)
    assert next(c for c in r.json()["strategy"]["result"]["topics"] if c["key"] == key)["note"] is None
    assert db.scalars(select(StrategyTopicNote)).all() == []


def test_note_refusals(web, db, gw, monkeypatch):
    cid, _boss, v = make_plan(web, db, gw, monkeypatch)
    key = v["strategy"]["result"]["month_plan"]["topics"][0]
    assert web.post("/api/strategy/topics/note", json={"key": key, "text": "я" * 1001}, headers=H).json() == {"error": "too_long"}
    assert web.post("/api/strategy/topics/note", json={"key": "net-takoj", "text": "x"}, headers=H).status_code == 404
    assert web.post("/api/strategy/topics/note", json={"key": key, "text": 5}, headers=H).status_code == 422
    assert web.post("/api/strategy/topics/note", json={"key": key, "text": "x", "lie": 1}, headers=H).status_code == 422
    assert db.scalars(select(StrategyTopicNote)).all() == []


def test_swap_puts_reserve_topic_on_the_same_place(web, db, gw, monkeypatch):
    cid, _boss, v = make_plan(web, db, gw, monkeypatch, cap=3)
    plan = v["strategy"]["result"]["month_plan"]["topics"]
    reserve = v["strategy"]["plan"]["reserve"]
    out_key, in_key = plan[1], reserve[-1]  # заменяем вторую тему последней из резерва
    r = web.post("/api/strategy/topics/swap", json={"key": out_key, "with_key": in_key}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["stale"] == ["vetoes_changed"]
    veto = db.scalar(select(StrategyTopicVeto).where(StrategyTopicVeto.topic_key == out_key))
    assert veto.reason.startswith("Заменена по вашему выбору на тему «")
    pin = db.scalar(select(StrategyTopicPin))
    assert (pin.topic_key, pin.replaces_key, pin.slot) == (in_key, out_key, 1)
    # согласовать устаревшую версию нельзя: сначала сборка, она ставит выбранную тему на место замененной
    assert web.post("/api/strategy/approve", json={"version": 1, "plan_sha": v["strategy"]["plan_sha"]},
                    headers=H).json() == {"error": "stale"}
    v2 = web.post("/api/strategy", headers=H).json()
    new_plan = v2["strategy"]["result"]["month_plan"]["topics"]
    assert v2["stale"] == [] and len(new_plan) == 3
    assert new_plan[0] == plan[0] and new_plan[1] == in_key and out_key not in new_plan
    card = next(c for c in v2["strategy"]["result"]["topics"] if c["key"] == in_key)
    assert card["pinned"] == {"replaces": next(c["query"] for c in v["strategy"]["result"]["topics"] if c["key"] == out_key)}
    # замененная тема не лежит в резерве (она отклонена), выбранная ушла из резерва в план
    assert out_key not in v2["strategy"]["plan"]["reserve"] and in_key not in v2["strategy"]["plan"]["reserve"]
    log = db.scalars(select(AuditLog.detail).where(AuditLog.action == "strategy.topic_swap")).all()
    assert log == [{"out": out_key, "in": in_key}]
    # планы согласует клиент: после согласования план неизменен, замена отказывает, комментарий и отклонение остаются
    r = web.put("/api/strategy/approval-mode", json={"auto": False}, headers=H)
    assert r.status_code == 200 and r.json()["auto_approve"] is False
    r = web.post("/api/strategy/approve", json={"version": 2, "plan_sha": v2["strategy"]["plan_sha"]}, headers=H)
    assert r.status_code == 200
    assert v2["strategy"]["plan"]["swap"] is True and r.json()["strategy"]["plan"]["swap"] is False
    spare = r.json()["strategy"]["plan"]["reserve"][0]
    assert web.post("/api/strategy/topics/swap", json={"key": in_key, "with_key": spare},
                    headers=H).json() == {"error": "already_approved"}
    # планы согласует система: клиент не успел бы до согласования, поэтому замена доступна и после него
    r = web.put("/api/strategy/approval-mode", json={"auto": True}, headers=H)
    assert r.json()["auto_approve"] is True and r.json()["strategy"]["plan"]["swap"] is True
    r = web.post("/api/strategy/topics/swap", json={"key": in_key, "with_key": spare}, headers=H)
    assert r.status_code == 200 and r.json()["stale"] == ["vetoes_changed"]
    assert in_key not in [c["key"] for c in svc.approved_plan(db, cid)["topics"]]
    v3 = web.post("/api/strategy", headers=H).json()
    assert spare in v3["strategy"]["result"]["month_plan"]["topics"]


def test_restore_of_replaced_topic_cancels_the_swap(web, db, gw, monkeypatch):
    cid, _boss, v = make_plan(web, db, gw, monkeypatch, cap=2)
    out_key = v["strategy"]["result"]["month_plan"]["topics"][0]
    in_key = v["strategy"]["plan"]["reserve"][0]
    assert web.post("/api/strategy/topics/swap", json={"key": out_key, "with_key": in_key}, headers=H).status_code == 200
    r = web.post("/api/strategy/topics/restore", json={"key": out_key}, headers=H)
    assert r.status_code == 200 and db.scalars(select(StrategyTopicPin)).all() == []
    # версия не менялась: хеш отклонений вернулся к прежнему, план снова актуален
    assert r.json()["stale"] == []
    # отклонение закрепленной темы тоже снимает закрепление
    web.post("/api/strategy/topics/swap", json={"key": out_key, "with_key": in_key}, headers=H)
    web.post("/api/strategy/topics/reject", json={"key": in_key, "reason": "не надо"}, headers=H)
    assert db.scalars(select(StrategyTopicPin)).all() == []


def test_swap_refusals(web, db, gw, monkeypatch):
    cid, _boss, v = make_plan(web, db, gw, monkeypatch, cap=2)
    plan = v["strategy"]["result"]["month_plan"]["topics"]
    spare = v["strategy"]["plan"]["reserve"]

    def swap(out, inn):
        r = web.post("/api/strategy/topics/swap", json={"key": out, "with_key": inn}, headers=H)
        return r.status_code, r.json().get("error")

    assert swap(plan[0], plan[0]) == (422, "same_topic")
    assert swap(plan[0], plan[1]) == (409, "already_in_plan")
    assert swap(spare[0], spare[1]) == (404, "topic_not_found")  # заменять можно только тему плана
    assert swap(plan[0], "net-takoj") == (404, "topic_not_found")
    assert swap(plan[0], "") == (404, "topic_not_found")
    # тема, которую клиент отклонил, из резерва исчезла: ее выбрать нельзя
    web.post("/api/strategy/topics/reject", json={"key": spare[0]}, headers=H)
    web.post("/api/strategy", headers=H)
    v = web.get("/api/strategy").json()
    assert spare[0] not in v["strategy"]["plan"]["reserve"]
    assert swap(v["strategy"]["result"]["month_plan"]["topics"][0], spare[0]) == (409, "not_in_reserve")
    # версия устарела (отклонили тему и не пересобрали): замена просит пересобрать
    web.post("/api/strategy/topics/reject", json={"key": spare[1]}, headers=H)
    assert swap(v["strategy"]["result"]["month_plan"]["topics"][0], spare[2]) == (409, "stale")
    assert db.scalars(select(StrategyTopicPin)).all() == []


def test_swap_and_note_belong_to_the_owner_only(web, db, gw, monkeypatch):
    cid, _boss, v = make_plan(web, db, gw, monkeypatch)
    plan = v["strategy"]["result"]["month_plan"]["topics"]
    from fastapi.testclient import TestClient

    from echo_api.main import app
    anon = TestClient(app, follow_redirects=False)
    for path, body in (("/api/strategy/topics/swap", {"key": plan[0], "with_key": v["strategy"]["plan"]["reserve"][0]}),
                       ("/api/strategy/topics/note", {"key": plan[0], "text": "x"})):
        assert anon.post(path, json=body, headers=H).status_code in (401, 403)
    assert db.scalars(select(StrategyTopicPin)).all() == [] and db.scalars(select(StrategyTopicNote)).all() == []


def test_stage_follows_article_from_topic_to_published_page(web, db, gw, monkeypatch):
    cid, _boss, v = make_plan(web, db, gw, monkeypatch, cap=2)
    cards = {c["key"]: c for c in v["strategy"]["result"]["topics"]}
    plan = v["strategy"]["result"]["month_plan"]["topics"]
    r = web.post("/api/strategy/approve", json={"version": 1, "plan_sha": v["strategy"]["plan_sha"]}, headers=H)
    items = r.json()["strategy"]["plan"]["items"]
    assert [i["stage"] for i in items] == ["queued", "queued"]  # согласован, статьи еще нет
    assert r.json()["strategy"]["plan"]["schedule"]["basis"] == "approved"
    client = db.get(Client, cid)
    slug = gen.translit(cards[plan[0]]["query"])
    stranger = make_client(db, "Чужой", "stranger")[0]
    make_article(db, stranger, title="Чужая", status="in_review", slug=slug)
    [mine, _] = web.get("/api/strategy").json()["strategy"]["plan"]["items"]
    assert (mine["stage"], mine["article_id"], mine["title"], mine["channels"]) == ("queued", None, None, [])
    art = make_article(db, client, title="Кухонный уголок", status="in_review", slug=slug)

    def stage(key=plan[0]):
        got = web.get("/api/strategy").json()["strategy"]["plan"]["items"]
        return next(i for i in got if i["key"] == key)

    s = stage()
    assert s["stage"] == "review" and s["article_id"] == str(art.id) and s["url"] is None
    assert s["needs_client"] is True
    with monkeypatch.context() as m:  # режим действует, статья выйдет сама (решение 1277)
        m.setattr(plan_mod.service_publication, "automatic_ids", lambda *a: {art.id})
        s = stage()
        assert (s["stage"], s["needs_client"]) == ("review", False)
    art.status = "revision_requested"
    db.commit()
    assert stage()["stage"] == "revision"
    art.status, art.publish_after = "approved", datetime(2027, 1, 20, 9, tzinfo=UTC)
    db.commit()
    s = stage()
    assert s["stage"] == "approved" and s["date"] == "2027-01-20" and s["date_kind"] == "article"
    pub = Publication(client_id=cid, article_id=art.id, channel="site", status="awaiting", idempotency_key="k1")
    db.add(pub)
    db.commit()
    assert stage()["stage"] == "awaiting" and stage()["needs_client"] is False
    pub.status = "failed"
    db.commit()
    assert stage()["stage"] == "problem"
    pub.status, pub.url, pub.published_at = "published", "https://shop.ru/kuhonnyj-ugolok", datetime(2027, 1, 21, 9, tzinfo=UTC)
    db.commit()
    s = stage()
    assert s["stage"] == "published" and s["url"] == "https://shop.ru/kuhonnyj-ugolok" and s["date"] == "2027-01-21"
    assert s["date_kind"] == "published" and s["late"] is False
    # статья со снятием из main: «снята», на сайте ее нет
    art.withdrawn_at = datetime.now(UTC)
    pub.status = "pending"
    db.commit()
    assert stage()["stage"] == "withdrawn"
    # другая тема: slug с суффиксом -2 тоже ее статья, чужой slug нет
    make_article(db, client, title="Чужая", status="in_review", slug="drugaya-tema")
    assert stage(plan[1])["stage"] == "queued"
    make_article(db, client, title="Шкаф", status="rejected", slug=gen.translit(cards[plan[1]]["query"]) + "-2")
    assert stage(plan[1])["stage"] == "rejected"


def test_pins_are_ignored_when_topic_is_not_admitted_and_slot_is_clamped():
    keys = ["a", "b", "c", "d", "e"]
    assert st.apply_pins(keys, {}, 3) == ["a", "b", "c"]
    assert st.apply_pins(keys, {"e": {"slot": 1}}, 3) == ["a", "e", "b"]
    assert st.apply_pins(keys, {"e": {"slot": 99}}, 5) == ["a", "b", "c", "d", "e"]
    assert st.apply_pins(keys, {"zzz": {"slot": 0}}, 2) == ["a", "b"]  # не допущена: игнорируется
    assert st.apply_pins(keys, {"d": {"slot": 0}, "e": {"slot": 0}}, 3) == ["d", "e", "a"]


@pytest.mark.parametrize("n", [1, 2])
def test_old_versions_do_not_become_stale_without_pins(web, db, gw, monkeypatch, n):
    """Хеш отклонений без закреплений прежний: версии, собранные до миграции, не устаревают."""
    assert svc._veto_sha({"a": 1, "b": 2}) == st.sha(["a", "b"]) == svc._veto_sha({"a": 1, "b": 2}, {})
    assert svc._veto_sha({"a": 1}, {"x": {"slot": n}}) != svc._veto_sha({"a": 1}, {"x": {"slot": n + 1}})


def test_team_sees_client_note_next_to_plan_topic_and_generation_does_not(web, db, gw, monkeypatch):
    """Комментарий клиента виден команде в шагах «Стратегии»; в карточку версии, план для генерации и plan.tsv он не идет."""
    from test_strategy_generation_input import export, files_of, ready
    boss, cid = ready(web, db, gw, monkeypatch)
    v = boss.get("/api/admin/clients/%s/strategy-topics" % cid).json()
    key = v["plan_topics"][0]["key"]
    assert v["plan_topics"][0]["client_note"] is None
    assert web.post("/api/strategy/topics/note", json={"key": key, "text": "Упомяните рассрочку"}, headers=H).status_code == 200
    v = boss.get("/api/admin/clients/%s/strategy-topics" % cid).json()
    assert {x["key"]: x["client_note"] for x in v["plan_topics"]}[key] == "Упомяните рассрочку"
    assert "рассрочк" not in str(svc.approved_plan(db, cid))  # план для генерации комментария не несет
    for x in v["plan_topics"]:
        assert boss.put("/api/admin/clients/%s/strategy-ymyl" % cid, json={"key": x["key"], "ymyl": "нет"}, headers=H).status_code == 200
    files = files_of(export(boss, cid))
    assert files and all("рассрочк".encode() not in data for data in files.values())


def test_number_in_query_does_not_borrow_another_topics_article(web, db, gw, monkeypatch):
    """«кухонный уголок 2026» (slug kuhonnyj-ugolok-2026) не вторая статья темы «кухонный уголок» (приемка PR 956, С1):
    у темы без статьи нет ни этапа «опубликована», ни чужой ссылки."""
    queries = ["кухонный уголок", "кухонный уголок 2026", "шкаф купе на заказ"]
    cid, _boss, v = make_plan(web, db, gw, monkeypatch, cap=3, queries=queries)
    cards = {c["query"]: c for c in v["strategy"]["result"]["topics"]}
    plan = v["strategy"]["result"]["month_plan"]["topics"]
    web.post("/api/strategy/approve", json={"version": 1, "plan_sha": v["strategy"]["plan_sha"]}, headers=H)
    client = db.get(Client, cid)
    base, year = gen.translit("кухонный уголок"), gen.translit("кухонный уголок 2026")
    assert year == base + "-2026"
    art = make_article(db, client, title="Кухонный уголок 2026", status="approved", slug=year)
    db.add(Publication(client_id=cid, article_id=art.id, channel="site", status="published", idempotency_key="k9",
                       url="https://shop.ru/2026", published_at=datetime(2027, 1, 21, 9, tzinfo=UTC)))
    db.commit()
    items = {i["key"]: i for i in web.get("/api/strategy").json()["strategy"]["plan"]["items"]}
    mine = items[cards["кухонный уголок"]["key"]]
    assert (mine["stage"], mine["article_id"], mine["url"]) == ("queued", None, None)
    assert mine["date_kind"] == "plan" and plan[0] == cards["кухонный уголок"]["key"]
    # темы «кухонный уголок 2026» в плане нет (близкий запрос, решает человек), но ее статья чужая и в первую не попадает;
    # год больше суффикса генерации, поэтому чужой и тогда, когда темы с таким slug в версии вообще нет
    assert plan_mod._match(base, [art]) is None
    # суффикс генерации при совпадении slug в одной выгрузке остается своим
    two = make_article(db, client, title="Кухонный уголок 2", status="in_review", slug=base + "-2")
    assert plan_mod._match(base, [art, two]).slug == base + "-2"


def test_apply_pins_keeps_pinned_topic_when_cap_is_below_its_slot():
    keys = ["a", "b", "c", "d", "e"]
    # потолок снизили до 2, а закрепление стояло на месте 4: тема не выпадает, встает на последнее место плана
    assert st.apply_pins(keys, {"e": {"slot": 4}}, 2) == ["a", "e"]
    assert st.apply_pins(keys, {"e": {"slot": 4}, "d": {"slot": 3}}, 3) == ["a", "d", "e"]
    assert st.apply_pins(keys, {"e": {"slot": 1}}, 3) == ["a", "e", "b"]


def _chain(web, db, gw, monkeypatch):
    cid, _boss, v = make_plan(web, db, gw, monkeypatch, cap=3)
    plan = v["strategy"]["result"]["month_plan"]["topics"]
    reserve = v["strategy"]["plan"]["reserve"]
    a, b, c = plan[0], reserve[0], reserve[1]
    assert web.post("/api/strategy/topics/swap", json={"key": a, "with_key": b}, headers=H).status_code == 200
    web.post("/api/strategy", headers=H)
    r = web.post("/api/strategy/topics/swap", json={"key": b, "with_key": c}, headers=H)
    assert r.status_code == 200, r.text
    pins = {p.topic_key: p.replaces_key for p in db.scalars(select(StrategyTopicPin)).all()}
    assert pins == {b: a, c: b}  # B осталась закрепленной, но отклонена: сборка плана ее пропускает
    v3 = web.post("/api/strategy", headers=H).json()
    assert v3["strategy"]["result"]["month_plan"]["topics"][0] == c
    return plan, a, b, c


def test_restoring_the_first_topic_undoes_the_whole_chain_of_swaps(web, db, gw, monkeypatch):
    plan, a, b, c = _chain(web, db, gw, monkeypatch)
    r = web.post("/api/strategy/topics/restore", json={"key": a}, headers=H)
    assert r.status_code == 200 and db.scalars(select(StrategyTopicPin)).all() == []
    assert web.post("/api/strategy", headers=H).json()["strategy"]["result"]["month_plan"]["topics"] == plan


def test_restoring_the_middle_topic_undoes_only_the_last_swap(web, db, gw, monkeypatch):
    plan, a, b, c = _chain(web, db, gw, monkeypatch)
    r = web.post("/api/strategy/topics/restore", json={"key": b}, headers=H)
    assert r.status_code == 200
    assert {p.topic_key for p in db.scalars(select(StrategyTopicPin)).all()} == {b}  # замена B на месте A действует
    new_plan = web.post("/api/strategy", headers=H).json()["strategy"]["result"]["month_plan"]["topics"]
    assert new_plan[0] == b and c not in new_plan and a not in new_plan


def test_restore_unwinds_only_own_pins_not_another_clients(web, db, gw, monkeypatch):
    plan, a, b, c = _chain(web, db, gw, monkeypatch)
    other, _owner = make_client(db, name="Чужой", owner="petr")
    site = Site(client_id=other.id, url="https://other.example", engine="wordpress")
    db.add(site)
    db.flush()
    # у другого клиента те же ключи тем: восстановление первого клиента их не трогает ни в начале, ни по цепочке
    for key, replaces in ((b, a), (c, b)):
        db.add(StrategyTopicPin(client_id=other.id, site_id=site.id, topic_key=key, query=key, replaces_key=replaces,
                                replaces_query=replaces, slot=0, pinned_at=datetime.now(UTC)))
    db.commit()
    assert web.post("/api/strategy/topics/restore", json={"key": a}, headers=H).status_code == 200
    assert db.scalars(select(StrategyTopicPin).where(StrategyTopicPin.client_id == other.id)).all() != []
    assert len(db.scalars(select(StrategyTopicPin).where(StrategyTopicPin.client_id == other.id)).all()) == 2
    assert db.scalars(select(StrategyTopicPin).where(StrategyTopicPin.client_id != other.id)).all() == []


def test_lone_surrogate_in_note_and_reject_reason_is_cleaned_not_500(web, db, gw, monkeypatch):
    cid, _boss, v = make_plan(web, db, gw, monkeypatch, cap=2)
    key = v["strategy"]["result"]["month_plan"]["topics"][0]
    body = '{"key": "%s", "text": "до \\ud800 после"}' % key
    r = web.post("/api/strategy/topics/note", content=body, headers={**H, "content-type": "application/json"})
    assert r.status_code == 200, r.text
    assert db.scalar(select(StrategyTopicNote)).note == "до  после"
    body = '{"key": "%s", "reason": "нет \\udfff"}' % key
    r = web.post("/api/strategy/topics/reject", content=body, headers={**H, "content-type": "application/json"})
    assert r.status_code == 200, r.text
    assert db.scalar(select(StrategyTopicVeto).where(StrategyTopicVeto.topic_key == key)).reason == "нет"


def test_new_keys_keep_old_decisions(web, db, gw, monkeypatch):
    with monkeypatch.context() as old:
        old.setattr(st.query_norm, "KEEP_WORDS", frozenset())
        cid, _, v = make_plan(web, db, gw, monkeypatch, cap=5)
        key = keys_of(v)[QUERIES[1]]
        assert web.post("/api/strategy/approve", json={"version": 1, "plan_sha": v["strategy"]["plan_sha"]},
                        headers=H).status_code == 200
        svc.set_ymyl(db, cid, None, key, "медицина")
        svc.review(db, cid, None, key, "refuse", "повтор")
        svc.reject(db, cid, None, key, "не нужно")
        svc.set_note(db, cid, None, key, "важно")
        db.commit()
    new = st.topic_key(QUERIES[1])
    assert new != key
    assert new in svc.approved_plan(db, cid)["excluded"]
    assert svc.notes_of(db, cid)[new]["text"] == "важно"
    svc.restore(db, cid, None, new)
    assert new in svc.approved_plan(db, cid)["excluded"]
    svc.unreview(db, cid, new)
    assert {t["key"]: t["ymyl"] for t in svc.approved_plan(db, cid)["topics"]}[new] == "медицина"
    svc.review(db, cid, None, new, "refuse", "повтор")
    assert new in svc.approved_plan(db, cid)["excluded"]
    svc.unreview(db, cid, new)
    assert new not in svc.approved_plan(db, cid)["excluded"]
    svc.reject(db, cid, None, new, "не нужно")
    assert new in svc.approved_plan(db, cid)["excluded"]


def test_old_reserve_pin_follows_query(web, db, gw, monkeypatch):
    with monkeypatch.context() as old:
        old.setattr(st.query_norm, "KEEP_WORDS", frozenset())
        cid, _, v = make_plan(web, db, gw, monkeypatch, cap=1)
        out = v["strategy"]["result"]["month_plan"]["topics"][0]
        key = keys_of(v)[QUERIES[1]]
        assert web.post("/api/strategy/topics/swap", json={"key": out, "with_key": key}, headers=H).status_code == 200
    site = svc.site_of(db, cid)
    assert set(svc._pins(db, cid, site)) == {st.topic_key(QUERIES[1])} != {key}
    svc.restore(db, cid, None, out)
    assert not svc._pins(db, cid, site)


def test_other_topic_takes_old_key(web, db, gw, monkeypatch):
    """Строка первой темы лежит под прежним ключом, который после смены правил принадлежит второй."""
    a, b = "шкаф купе на заказ", "шкаф на заказ"
    with monkeypatch.context() as old:
        old.setattr(st.query_norm, "KEEP_WORDS", frozenset())
        cid, _, v = make_plan(web, db, gw, monkeypatch, cap=5, queries=[a, "диван угловой", b])
        svc.reject(db, cid, None, keys_of(v)[a], "про купе")
        svc.set_note(db, cid, None, keys_of(v)[a], "купе")
        db.commit()
    ka, kb = st.topic_key(a), st.topic_key(b)
    for fn, arg in ((svc.reject, "про шкаф"), (svc.set_note, "шкаф")):
        fn(db, cid, None, kb, arg)
        db.commit()
    assert {k: v["text"] for k, v in svc.notes_of(db, cid).items()} == {ka: "купе", kb: "шкаф"}
    vetoes = svc._vetoes(db, cid, svc.site_of(db, cid))
    assert {k: v["reason"] for k, v in vetoes.items()} == {ka: "про купе", kb: "про шкаф"}


@pytest.mark.parametrize("reverse", [False, True])
def test_swapped_duplicate_stays_out_after_key_change(web, db, gw, monkeypatch, reverse):
    pair = ["двери для гардеробной", "двери купе для гардеробной"]
    if reverse:
        pair.reverse()
    sofa, reserve = "диван угловой раскладной", "стеллаж для книг"
    with monkeypatch.context() as old:
        old.setattr(st.query_norm, "KEEP_WORDS", frozenset())
        cid, _, v = make_plan(web, db, gw, monkeypatch, queries=[*pair, sofa, reserve])
        keys = keys_of(v)
        assert keys[pair[0]] == keys[pair[1]]
        assert web.post("/api/strategy/approve", json={"version": 1, "plan_sha": v["strategy"]["plan_sha"]},
                        headers=H).status_code == 200
        assert web.post("/api/strategy/topics/swap", json={"key": keys[pair[0]], "with_key": keys[reserve]},
                        headers=H).status_code == 200
        assert [t["query"] for t in svc.approved_plan(db, cid)["topics"]] == [sofa]
    assert st.topic_key(pair[0]) != st.topic_key(pair[1])
    assert [t["query"] for t in svc.approved_plan(db, cid)["topics"]] == [sofa]


PAIR = ["двери для гардеробной", "купить двери для гардеробной"]


@pytest.mark.parametrize("reverse", [False, True])
def test_duplicate_in_the_set_never_reaches_the_author(web, db, gw, monkeypatch, reverse):
    """Issue #1705: два запроса с одним ключом. Автору, на экран и в замену идет допущенная тема, а не ее дубль."""
    pair = PAIR[::-1] if reverse else PAIR
    sofa, spare = "диван угловой раскладной", "стеллаж для книг"
    cid, _, v = make_plan(web, db, gw, monkeypatch, queries=[*pair, sofa, spare])
    keys = keys_of(v)
    key = keys[pair[0]]
    assert key == keys[pair[1]]
    cards = {c["query"]: c["decision"] for c in v["strategy"]["result"]["topics"]}
    assert (cards[pair[0]], cards[pair[1]]) == ("new", "refuse")
    assert web.post("/api/strategy/approve", json={"version": 1, "plan_sha": v["strategy"]["plan_sha"]},
                    headers=H).status_code == 200

    def handed():
        return {(c["query"], c["decision"]) for c in svc.approved_plan(db, cid)["topics"]}

    assert handed() == {(pair[0], "new"), (sofa, "new")}
    assert {r["primary_query"] for r in gen.rows_of(db, cid, svc.approved_plan(db, cid)["topics"])[0]} == {pair[0], sofa}
    items = web.get("/api/strategy").json()["strategy"]["plan"]["items"]
    assert [i["stage"] for i in items if i["key"] == key] == ["queued"]
    # согласуется тема, а не дубль: с ним и без него хеш плана один; внешнему клиенту число спроса не отдается, поэтому из базы
    result = db.scalar(select(Strategy.result).where(Strategy.client_id == cid))
    alone = {**result, "topics": [c for c in result["topics"] if c["query"] != pair[1]]}
    assert st.plan_sha(result) == st.plan_sha(alone) == v["strategy"]["plan_sha"]
    art = make_article(db, db.get(Client, cid), slug=gen.translit(pair[0]))
    db.commit()
    items = web.get("/api/strategy").json()["strategy"]["plan"]["items"]
    assert [i["article_id"] for i in items if i["key"] == key] == [str(art.id)]
    db.delete(art)
    db.commit()
    svc.reject(db, cid, None, key, "не нужно")
    db.commit()
    assert handed() == {(sofa, "new")}
    assert db.scalar(select(StrategyTopicVeto.query)) == pair[0]
    svc.restore(db, cid, None, key)
    db.commit()
    r = web.post("/api/strategy/topics/swap", json={"key": key, "with_key": keys[spare]}, headers=H)
    assert r.status_code == 200, r.text
    assert handed() == {(sofa, "new")}
    assert db.scalar(select(StrategyTopicPin.replaces_query)) == pair[0]


@pytest.mark.parametrize("reverse", [False, True])
def test_team_decides_on_the_topic_not_on_its_duplicate(web, db, gw, monkeypatch, reverse):
    """Первая тема пары ждет решения человека, дублю отказало правило: «новая» относится к теме и доходит до автора."""
    pair = PAIR[::-1] if reverse else PAIR
    decide = st._decide

    def check(card, *args):
        decide(card, *args)
        if card["query"] in pair:
            card["decision"] = "check"
    monkeypatch.setattr(st, "_decide", check)
    cid, _, v = make_plan(web, db, gw, monkeypatch, queries=[*pair, "диван угловой раскладной"])
    key = keys_of(v)[pair[0]]
    svc.review(db, cid, None, key, "new", "")
    db.commit()
    v = web.post("/api/strategy", headers=H).json()
    assert web.post("/api/strategy/approve", json={"version": 2, "plan_sha": v["strategy"]["plan_sha"]},
                    headers=H).status_code == 200
    assert pair[0] in [c["query"] for c in svc.approved_plan(db, cid)["topics"]]
    svc.unreview(db, cid, key)
    db.commit()
    assert key in svc.approved_plan(db, cid)["excluded"]
