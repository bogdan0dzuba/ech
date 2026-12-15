"""Стратегия продвижения в кабинете и админке (Issue #452, docs/STRATEGY.md): API, версии, отклонение тем, согласование,
вход для генерации, изоляция клиентов, составные ключи в базе. Сеть не вызывается: сборка читает только базу."""
import uuid

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from test_site_plan import good_site, plan_of

from echo_api import query_norm
from echo_api import strategy_service as svc
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import (
    AppUser,
    AuditLog,
    Membership,
    PlatformAuditLog,
    Site,
    SitePlan,
    Strategy,
    StrategyTopicSet,
    StrategyTopicVeto,
    now,
)

H = {"Origin": ORIGIN}
SNAP = "clients/shop/wordstat/2026-12-09.json@sha256:" + "b" * 64


def boss(monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "boss")
    return TestClient(app, follow_redirects=False)


def sign_boss(gw, monkeypatch):
    b = boss(monkeypatch)
    gw.info = y.YandexUser("9009", "boss", "Boss")
    sign_in(b, "code-boss")
    gw.info = y.YandexUser("1001", "ivan", "Иван")
    return b


def client_of(db, login="ivan"):
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == login))
    return db.scalar(select(Membership.client_id).where(Membership.user_id == uid))


def setup_site(web, db, url="shop.ru"):
    r = web.put("/api/site", json={"url": url, "engine": "wordpress"}, headers=H)
    assert r.status_code == 200, r.text
    r = web.put("/api/brief", json={"data": {"services": "Диваны и кровати", "goal": "заявки", "regions": "Москва"}}, headers=H)
    assert r.status_code == 200, r.text
    cid = client_of(db)
    plan, _ = plan_of(good_site())
    site = db.scalar(select(Site).where(Site.client_id == cid))
    db.add(SitePlan(client_id=cid, host="shop.ru", site_url=site.url, started_at=now(), finished_at=now(), running=False,
                    result=plan))
    db.commit()
    return cid


def topics_body(db, cid, *topics, source="manual"):
    return {"source": source, "generator": "сотрудник", "brief_sha": svc.cloud_brief_sha(db, cid), "topics": list(topics)}


def t(query, intent="покупка", asset="таблица размеров", demand=None):
    out = {"cluster": "Мебель", "query": query, "intent": intent, "asset": asset, "reason": "есть спрос"}
    if demand is not None:
        out["demand"] = {"count": demand, "month": "2026-11", "region": "Москва", "checked_at": "2026-12-09",
                         "source": "wordstat", "snapshot": SNAP}
    return out


def admin_import(b, cid, body):
    return b.post("/api/admin/clients/%s/strategy-topics" % cid, json=body, headers=H)


def test_no_site(web, db, gw):
    sign_in(web)
    body = web.get("/api/strategy").json()
    assert body["site"] is None and body["strategy"] is None
    assert web.post("/api/strategy", headers=H).json() == {"error": "no_site"}


def test_full_flow(web, db, gw, monkeypatch):
    sign_in(web)
    cid = setup_site(web, db)
    b = sign_boss(gw, monkeypatch)
    url = "/api/admin/clients/%s" % cid
    # клиент набор не загружает и потолок не меняет
    assert web.post(url + "/strategy-topics", json={}, headers=H).status_code in (401, 403)
    body = topics_body(db, cid, t("кухонный уголок", demand=3000), t("шкаф купе на заказ", asset="калькулятор"),
                       t("диваны с доставкой"), t("стул", asset=""))
    r = admin_import(b, cid, {**body, "brief_sha": "f" * 64})
    assert r.status_code == 409 and r.json()["error"] == "brief_mismatch"
    r = admin_import(b, cid, {**body, "source": "model"})
    assert r.status_code == 422 and r.json() == {"error": "demand_from_model", "index": 0, "field": "demand"}
    r = admin_import(b, cid, body)
    assert r.status_code == 201, r.text
    assert r.json()["topic_set"]["count"] == 4
    assert b.put(url + "/strategy-month", json={"month_articles": 99}, headers=H).status_code == 422
    assert b.put(url + "/strategy-month", json={"month_articles": 2}, headers=H).json()["month_articles"] == 2
    log = db.scalars(select(PlatformAuditLog.action).where(PlatformAuditLog.action.like("strategy.%"))).all()
    assert sorted(log) == ["strategy.month", "strategy.topics_import"]

    r = web.post("/api/strategy", headers=H)
    assert r.status_code == 201, r.text
    s = r.json()["strategy"]
    assert s["version"] == 1 and s["approved"] is False and r.json()["stale"] == []
    res = s["result"]
    cards = {c["query"]: c for c in res["topics"]}
    assert cards["диваны с доставкой"]["decision"] == "update"  # своя страница /a
    assert cards["стул"]["decision"] == "refuse"
    assert cards["кухонный уголок"]["decision"] == "new" and cards["кухонный уголок"]["priority"] == "high"
    assert res["month_plan"]["status"] == "ok" and len(res["month_plan"]["topics"]) == 2
    assert {x["name"]: x["status"] for x in s["inputs"]}["site_plan"] == "ok"

    # отклонение темы делает версию устаревшей, согласовать устаревшую нельзя
    key = cards["шкаф купе на заказ"]["key"]
    r = web.post("/api/strategy/topics/reject", json={"key": key, "reason": "не продаем"}, headers=H)
    assert r.status_code == 200 and r.json()["stale"] == ["vetoes_changed"]
    assert r.json()["vetoes"][0]["reason"] == "не продаем"
    r = web.post("/api/strategy/approve", json={"version": 1, "plan_sha": s["plan_sha"]}, headers=H)
    assert r.status_code == 409 and r.json() == {"error": "stale"}
    s2 = web.post("/api/strategy", headers=H).json()["strategy"]
    assert s2["version"] == 2 and key not in s2["result"]["month_plan"]["topics"]
    assert web.post("/api/strategy/approve", json={"version": 2, "plan_sha": "0" * 64}, headers=H).json() == {"error": "stale"}
    r = web.post("/api/strategy/approve", json={"version": 2, "plan_sha": s2["plan_sha"]}, headers=H)
    assert r.status_code == 200 and r.json()["strategy"]["approved"] is True
    assert web.post("/api/strategy/approve", json={"version": 2, "plan_sha": s2["plan_sha"]},
                    headers=H).json() == {"error": "already_approved"}

    # вход генерации: согласованный план; отклоненная после согласования тема исключается
    plan = svc.approved_plan(db, cid)
    assert plan["status"] == "ok" and plan["version"] == 2 and plan["topics"]
    first = plan["topics"][0]["key"]
    web.post("/api/strategy/topics/reject", json={"key": first}, headers=H)
    db.expire_all()
    plan = svc.approved_plan(db, cid)
    assert plan["excluded"] == [first] and first not in [x["key"] for x in plan["topics"]]
    web.post("/api/strategy/topics/restore", json={"key": first}, headers=H)
    db.expire_all()
    assert svc.approved_plan(db, cid)["excluded"] == []
    # смена анкеты: план в генерацию не отдается
    web.put("/api/brief", json={"data": {"services": "Только кровати"}}, headers=H)
    db.expire_all()
    assert svc.approved_plan(db, cid) == {"status": "no_data", "reason": "brief_changed", "version": 2, "topics": []}
    assert "brief_changed" in web.get("/api/strategy").json()["stale"]
    actions = db.scalars(select(AuditLog.action).where(AuditLog.client_id == cid, AuditLog.action.like("strategy.%"))).all()
    assert "strategy.approve" in actions and "strategy.topic_reject" in actions and "strategy.build" in actions


def test_site_change_blocks_approved_plan(web, db, gw, monkeypatch):
    sign_in(web)
    cid = setup_site(web, db)
    b = sign_boss(gw, monkeypatch)
    admin_import(b, cid, topics_body(db, cid, t("кухонный уголок")))
    b.put("/api/admin/clients/%s/strategy-month" % cid, json={"month_articles": 3}, headers=H)
    s = web.post("/api/strategy", headers=H).json()["strategy"]
    assert web.post("/api/strategy/approve", json={"version": 1, "plan_sha": s["plan_sha"]}, headers=H).status_code == 200
    web.put("/api/site", json={"url": "other.ru", "engine": "wordpress"}, headers=H)
    db.expire_all()
    assert svc.approved_plan(db, cid)["reason"] in ("site_changed", "brief_changed")
    assert "site_changed" in web.get("/api/strategy").json()["stale"]


def test_empty_plan_cannot_be_approved_and_member_cannot_write(web, db, gw):
    sign_in(web)
    cid = setup_site(web, db)
    s = web.post("/api/strategy", headers=H).json()["strategy"]
    assert s["result"]["month_plan"]["status"] == "no_data"
    assert web.post("/api/strategy/approve", json={"version": 1, "plan_sha": s["plan_sha"]},
                    headers=H).json() == {"error": "empty_plan"}
    # участник (не владелец) видит, но не меняет
    gw.info = y.YandexUser("2002", "olga", "Ольга")
    olga = TestClient(app, follow_redirects=False)
    sign_in(olga, "code-2")
    oid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "olga"))
    db.execute(Membership.__table__.delete().where(Membership.user_id == oid))
    db.add(Membership(user_id=oid, client_id=cid, role="member"))
    db.commit()
    assert olga.get("/api/strategy").json()["strategy"]["version"] == 1
    assert olga.post("/api/strategy", headers=H).status_code == 403
    assert olga.post("/api/strategy/topics/reject", json={"key": "x"}, headers=H).status_code == 403


def test_isolation_between_clients(web, db, gw, monkeypatch):
    sign_in(web)
    cid = setup_site(web, db)
    b = sign_boss(gw, monkeypatch)
    admin_import(b, cid, topics_body(db, cid, t("кухонный уголок")))
    web.post("/api/strategy", headers=H)
    gw.info = y.YandexUser("3003", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    petr.put("/api/site", json={"url": "petr.ru", "engine": "wordpress"}, headers=H)
    pid = client_of(db, "petr")
    assert pid != cid
    view = petr.get("/api/strategy").json()
    assert view["site"] == "https://petr.ru" and view["strategy"] is None and view["topic_set"] is None
    key = query_norm.key("кухонный уголок")
    assert petr.post("/api/strategy/topics/reject", json={"key": key}, headers=H).status_code == 404
    r = petr.post("/api/strategy", headers=H).json()
    assert r["strategy"]["version"] == 1 and r["strategy"]["result"]["topics"] == []
    assert db.scalar(select(func.count()).select_from(StrategyTopicVeto)) == 0


def test_composite_key_forbids_foreign_site(web, db, gw):
    sign_in(web)
    cid = setup_site(web, db)
    gw.info = y.YandexUser("3003", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    petr.put("/api/site", json={"url": "petr.ru", "engine": "wordpress"}, headers=H)
    pid = client_of(db, "petr")
    foreign_site = db.scalar(select(Site.id).where(Site.client_id == pid))
    for row in (StrategyTopicSet(id=uuid.uuid4(), client_id=cid, site_id=foreign_site, site_url="x", source="manual",
                                 generator="", sha256="0" * 64, brief_sha="0" * 64, topics=[]),
                StrategyTopicVeto(client_id=cid, site_id=foreign_site, topic_key="k", query="k", reason=""),
                Strategy(id=uuid.uuid4(), client_id=cid, site_id=foreign_site, site_url="x", version=1, veto_sha="0",
                         inputs=[], result={}, plan_sha="0")):
        db.add(row)
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()


def test_build_rate_limit(web, db, gw, monkeypatch):
    sign_in(web)
    setup_site(web, db)
    monkeypatch.setattr(svc, "BUILDS_PER_DAY", 2)
    assert web.post("/api/strategy", headers=H).status_code == 201
    assert web.post("/api/strategy", headers=H).status_code == 201
    r = web.post("/api/strategy", headers=H)
    assert r.status_code == 429 and r.json() == {"error": "rate_limited"}
    assert web.get("/api/strategy").json()["builds_left"] == 0
