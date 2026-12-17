"""Шаги экрана «Стратегия» и ymyl тем плана, названный человеком (PR З2, docs/CLIENT-PIPELINE.md, задача З2)."""
import hashlib

from fastapi.testclient import TestClient
from helpers import sign_in
from sqlalchemy import select, text
from test_strategy_api import client_of, sign_boss
from test_strategy_generation_input import H, export, files_of, ready
from test_strategy_generation_input import url as gen_url

from echo_api import strategy_service as svc
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import PlatformAuditLog, StrategyTopicYmyl


def url(cid):
    return "/api/admin/clients/%s" % cid


def view(boss, cid):
    r = boss.get(url(cid) + "/strategy-topics")
    assert r.status_code == 200, r.text
    return r.json()


def steps(v):
    return {s["key"]: s for s in v["steps"]}


def put_ymyl(boss, cid, key, value):
    return boss.put(url(cid) + "/strategy-ymyl", json={"key": key, "ymyl": value}, headers=H)


def test_new_client_starts_at_tariff_and_waits_for_brief_and_site(web, db, gw, monkeypatch):
    sign_in(web)
    cid = client_of(db)
    boss = sign_boss(gw, monkeypatch)
    v = view(boss, cid)
    assert [s["key"] for s in v["steps"]] == ["tariff", "brief", "site", "topics", "review", "plan", "ymyl"]
    s = steps(v)
    assert v["current"] == "tariff" and s["tariff"]["state"] == "current" and s["tariff"]["who"] == "admin"
    assert "Нет тарифа" in s["tariff"]["text"] and s["tariff"]["action"] == "month_override"
    assert s["brief"]["state"] == "pending" and s["brief"]["who"] == "client"
    assert s["site"]["who"] == "client" and "адрес сайта" in s["site"]["text"]
    assert s["topics"]["action"] == "topics_input"
    assert s["plan"]["done"] is False and v["plan_topics"] == []
    # одно текущее, у готового шага нет «кто действует»
    assert [x["state"] for x in v["steps"]].count("current") == 1


def test_steps_follow_the_path_and_ymyl_is_the_last_step(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    v = view(boss, cid)
    s = steps(v)
    assert s["tariff"]["done"] and "Исключение из тарифа: 5" in s["tariff"]["text"]
    assert s["brief"]["done"] and s["topics"]["done"] and s["plan"]["done"] and s["plan"]["at"]
    assert v["current"] == "ymyl" and s["ymyl"]["action"] == "ymyl" and s["ymyl"]["who"] == "admin"
    keys = [x["key"] for x in v["plan_topics"]]
    assert len(keys) == 2 and all(x["ymyl"] is None and x["query"] for x in v["plan_topics"])
    for k in keys:
        r = put_ymyl(boss, cid, k, "нет")
        assert r.status_code == 200, r.text
    v = r.json()
    assert steps(v)["ymyl"]["done"] and [x["ymyl"] for x in v["plan_topics"]] == ["нет", "нет"]
    plan = svc.approved_plan(db, cid)
    # в плане и тема, которая в генерацию не идет: ей ymyl не нужен, поля у нее нет
    assert {t["key"]: t.get("ymyl") for t in plan["topics"] if t["key"] in keys} == {k: "нет" for k in keys}
    assert len(plan["topics"]) == 3 and sum("ymyl" in t for t in plan["topics"]) == 2
    # версия стратегии неизменна: ymyl лежит отдельно, а не в карточке версии
    assert "ymyl" not in str(db.execute(text("SELECT result FROM strategy WHERE client_id = :c"), {"c": cid}).scalar())


def test_generation_export_takes_named_ymyl_and_choice_in_export_is_stronger(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    keys = [x["key"] for x in view(boss, cid)["plan_topics"]]
    assert put_ymyl(boss, cid, keys[0], "финансы").status_code == 200
    g = boss.get(gen_url(cid)).json()
    assert [x["ymyl"] for x in g["topics"]] == ["финансы", None]
    r = export(boss, cid, g, ymyl={})  # у второй темы значения нет нигде
    assert (r.status_code, r.json()["error"], r.json()["index"]) == (422, "ymyl_missing", 1)
    assert put_ymyl(boss, cid, keys[1], "право").status_code == 200
    plan = files_of(export(boss, cid, g, ymyl={}))["content/shop-ru/plan.tsv"].decode().splitlines()
    assert [x.split("\t")[7] for x in plan[1:]] == ["финансы", "право"]
    plan = files_of(export(boss, cid, g, ymyl={keys[0]: "нет"}))["content/shop-ru/plan.tsv"].decode().splitlines()
    assert [x.split("\t")[7] for x in plan[1:]] == ["нет", "право"]


def test_ymyl_refusals_and_clearing(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    key = view(boss, cid)["plan_topics"][0]["key"]
    for bad in ("здоровье", "НЕТ", " нет", ""):
        r = put_ymyl(boss, cid, key, bad)
        assert (r.status_code, r.json()["error"]) == (422, "bad_ymyl"), bad
    assert put_ymyl(boss, cid, "нет такой темы", "нет").json()["error"] == "topic_not_found"
    assert put_ymyl(boss, cid, "x" * 201, "нет").status_code == 404
    assert boss.put(url(cid) + "/strategy-ymyl", json={"key": key}, headers=H).status_code == 422
    assert boss.put(url(cid) + "/strategy-ymyl", json={"key": key, "ymyl": "нет", "x": 1}, headers=H).status_code == 422
    assert put_ymyl(boss, cid, key, "медицина").status_code == 200
    assert put_ymyl(boss, cid, key, "право").status_code == 200  # повтор заменяет
    assert db.scalars(select(StrategyTopicYmyl.ymyl).where(StrategyTopicYmyl.client_id == cid)).all() == ["право"]
    assert put_ymyl(boss, cid, key, None).status_code == 200
    assert put_ymyl(boss, cid, key, None).status_code == 200  # снять снятое не ошибка
    assert db.scalars(select(StrategyTopicYmyl).where(StrategyTopicYmyl.client_id == cid)).all() == []
    rows = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "strategy.topic_ymyl")
                      .order_by(PlatformAuditLog.id)).all()
    ref = hashlib.sha256(key.encode()).hexdigest()[:16]
    assert [(r.detail["ymyl"], r.detail["key"]) for r in rows] == [("медицина", ref), ("право", ref), (None, ref),
                                                                    (None, ref)]
    assert all(key not in str(r.detail) for r in rows)  # слова запроса в журнал не идут


def test_ymyl_only_for_approved_plan_and_own_client(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    key = view(boss, cid)["plan_topics"][0]["key"]
    gw.info = y.YandexUser("3003", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    petr.put("/api/site", json={"url": "petr.ru", "engine": "wordpress"}, headers=H)
    cid2 = client_of(db, "petr")
    r = put_ymyl(boss, cid2, key, "нет")
    assert (r.status_code, r.json()["error"]) == (409, "not_approved")
    assert put_ymyl(boss, "00000000-0000-0000-0000-000000000000", key, "нет").status_code == 404
    assert db.scalars(select(StrategyTopicYmyl).where(StrategyTopicYmyl.client_id == cid2)).all() == []


def test_client_cannot_use_ymyl_route(web, db):
    sign_in(web)
    cid = client_of(db)
    r = web.put(url(cid) + "/strategy-ymyl", json={"key": "k", "ymyl": "нет"}, headers=H)
    assert r.status_code in (401, 403)
