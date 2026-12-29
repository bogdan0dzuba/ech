"""Стратегия продвижения в кабинете и админке (Issue #452, docs/STRATEGY.md): API, версии, отклонение тем, согласование,
вход для генерации, изоляция клиентов, составные ключи в базе. Сеть не вызывается: сборка читает только базу."""
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from test_site_health import rec as record
from test_site_plan import good_site, plan_of

from echo_api import query_norm
from echo_api import strategy_service as svc
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import (
    AppUser,
    AuditLog,
    Client,
    Connection,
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


def t(query, intent="покупка", asset="таблица размеров", demand=None, **over):
    out = {"cluster": "Мебель", "query": query, "intent": intent, "asset": asset, "reason": "есть спрос", **over}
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
    body = topics_body(db, cid, t("кухонный уголок", demand=250), t("шкаф купе на заказ", asset="калькулятор"),
                       t("диваны с доставкой"), t("стул", asset=""))
    r = admin_import(b, cid, {**body, "brief_sha": "f" * 64})
    assert r.status_code == 409 and r.json()["error"] == "brief_mismatch"
    r = admin_import(b, cid, {**body, "source": "model"})
    assert r.status_code == 422 and r.json() == {"error": "demand_from_model", "index": 0, "field": "demand"}
    r = admin_import(b, cid, body)
    assert r.status_code == 201, r.text
    assert r.json()["topic_set"]["count"] == 4
    assert b.put(url + "/strategy-month", json={"month_articles": 99, "reason": "по договору"}, headers=H).status_code == 422
    assert b.put(url + "/strategy-month", json={"month_articles": 2, "reason": "по договору"}, headers=H).json()["month_articles"] == 2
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
    b.put("/api/admin/clients/%s/strategy-month" % cid, json={"month_articles": 3, "reason": "по договору"}, headers=H)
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


# ---------------------------------------------------------------- приемка «сломай» PR 465

def _member(gw, db, cid, login="olga", yid="2002", code="code-2"):
    gw.info = y.YandexUser(yid, login, login.capitalize())
    c = TestClient(app, follow_redirects=False)
    sign_in(c, code)
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == login))
    db.execute(Membership.__table__.delete().where(Membership.user_id == uid))
    db.add(Membership(user_id=uid, client_id=cid, role="member"))
    db.commit()
    gw.info = y.YandexUser("1001", "ivan", "Иван")
    return c


def test_member_cannot_approve_or_restore(web, db, gw, monkeypatch):
    """M14: согласует и возвращает темы только владелец проекта."""
    sign_in(web)
    cid = setup_site(web, db)
    b = sign_boss(gw, monkeypatch)
    admin_import(b, cid, topics_body(db, cid, t("кухонный уголок"), t("шкаф купе на заказ")))
    b.put("/api/admin/clients/%s/strategy-month" % cid, json={"month_articles": 3, "reason": "по договору"}, headers=H)
    s = web.post("/api/strategy", headers=H).json()["strategy"]
    key = s["result"]["topics"][1]["key"]
    assert web.post("/api/strategy/topics/reject", json={"key": key}, headers=H).status_code == 200
    s = web.post("/api/strategy", headers=H).json()["strategy"]
    olga = _member(gw, db, cid)
    assert olga.post("/api/strategy/approve", json={"version": s["version"], "plan_sha": s["plan_sha"]},
                     headers=H).status_code == 403
    assert olga.post("/api/strategy/topics/restore", json={"key": key}, headers=H).status_code == 403
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(StrategyTopicVeto)) == 1
    assert db.scalar(select(Strategy.approved_at).where(Strategy.client_id == cid, Strategy.version == s["version"])) is None


def test_foreign_client_articles_do_not_count(web, db, gw):
    """M30: статья другого клиента с тем же заголовком не становится «своей страницей» и не меняет решение."""
    from notify_support import make_article

    from echo_api.models import Client
    sign_in(web)
    cid = setup_site(web, db)
    gw.info = y.YandexUser("3003", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    petr.put("/api/site", json={"url": "petr.ru", "engine": "wordpress"}, headers=H)
    other = db.get(Client, client_of(db, "petr"))
    make_article(db, other, title="Кухонный уголок: таблица размеров", slug="kuhonnyj-ugolok")
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    db.add(StrategyTopicSet(id=uuid.uuid4(), client_id=cid, site_id=db.scalar(select(Site.id).where(Site.client_id == cid)),
                            site_url="https://shop.ru", source="manual", generator="", sha256="0" * 64,
                            brief_sha=svc.cloud_brief_sha(db, cid), topics=[{**t("кухонный уголок"), "demand": None}]))
    db.commit()
    row = svc.build(db, cid, uid)
    card = row.result["topics"][0]
    assert card["decision"] == "new" and card["nearest"] is None, card
    db.rollback()
    # своя статья с тем же заголовком: обновление, с slug для выгрузки (статья еще не вышла, адреса нет)
    make_article(db, db.get(Client, cid), title="Кухонный уголок: таблица размеров", slug="ugolok")
    row = svc.build(db, cid, uid)
    card = row.result["topics"][0]
    assert card["decision"] == "update" and card["nearest"] == {"url": None, "slug": "ugolok", "kind": "article",
                                                                "title": "Кухонный уголок: таблица размеров"}


def test_build_holds_site_lock_when_health_source_fails(web, db, gw, monkeypatch):
    """B1: site_health.build делает rollback при сбое источника; блокировка сайта берется после него и держится до конца."""
    from echo_api import site_health
    from echo_api.database import session_factory
    sign_in(web)
    cid = setup_site(web, db)
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    monkeypatch.setattr(site_health, "_probe_source", lambda *a, **k: 1 / 0)
    with session_factory()() as s:
        row = svc.build(s, cid, uid)
        held = s.scalar(text("select count(*) from pg_locks where locktype = 'advisory' and pid = pg_backend_pid()"))
        assert held == 2 and row.version == 1  # сайт и стирание данных Google (решение 1507)
        assert {x["name"]: x["status"] for x in row.inputs}["health"] == "ok"  # источник с ошибкой, остальное есть
        s.rollback()


def test_parallel_builds_get_distinct_versions(web, db, gw, monkeypatch):
    """B1, M26: две сборки одновременно (одна ждет блокировку) дают версии 1 и 2, а не 500 IntegrityError."""
    import threading

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import NullPool

    from echo_api import site_health
    from echo_api.database import database_url
    sign_in(web)
    cid = setup_site(web, db)
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    monkeypatch.setattr(site_health, "_probe_source", lambda *a, **k: 1 / 0)
    # свои соединения, не общий пул: в полном наборе пул бывает занят, и поток ждал бы соединение, а не блокировку
    engine = create_engine(database_url(), poolclass=NullPool)
    barrier = threading.Barrier(2, timeout=5)
    real = svc._lock

    def lock_then_wait(s, site):
        real(s, site)
        try:
            barrier.wait(timeout=1)  # без блокировки обе сборки встретятся здесь и посчитают один номер версии
        except threading.BrokenBarrierError:
            pass

    monkeypatch.setattr(svc, "_lock", lock_then_wait)
    errors = []

    def run():
        with Session(engine, expire_on_commit=False) as s:
            try:
                svc.build(s, cid, uid)
                s.commit()
            except Exception as exc:  # noqa: BLE001
                errors.append("%s: %s" % (type(exc).__name__, str(exc)[:300]))
                s.rollback()

    threads = [threading.Thread(target=run) for _ in range(2)]
    for x in threads:
        x.start()
    for x in threads:
        x.join(timeout=60)
    engine.dispose()
    assert errors == []
    db.expire_all()
    assert sorted(db.scalars(select(Strategy.version).where(Strategy.client_id == cid)).all()) == [1, 2]


def test_approved_plan_needs_same_site(web, db, gw, monkeypatch):
    """M05: смена адреса без смены брифа (http -> https того же домена) тоже останавливает выдачу плана."""
    sign_in(web)
    cid = setup_site(web, db)
    b = sign_boss(gw, monkeypatch)
    admin_import(b, cid, topics_body(db, cid, t("кухонный уголок")))
    b.put("/api/admin/clients/%s/strategy-month" % cid, json={"month_articles": 3, "reason": "по договору"}, headers=H)
    s = web.post("/api/strategy", headers=H).json()["strategy"]
    assert web.post("/api/strategy/approve", json={"version": 1, "plan_sha": s["plan_sha"]}, headers=H).status_code == 200
    db.expire_all()
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.url = "http://shop.ru"  # облачный бриф по домену тот же
    db.commit()
    db.expire_all()
    assert svc.approved_plan(db, cid) == {"status": "no_data", "reason": "site_changed", "version": 1, "topics": []}


def test_stale_on_month_and_plan_change(web, db, gw, monkeypatch):
    """M15, M16: смена потолка и новый запуск плана оптимизации видны как stale."""
    sign_in(web)
    cid = setup_site(web, db)
    b = sign_boss(gw, monkeypatch)
    b.put("/api/admin/clients/%s/strategy-month" % cid, json={"month_articles": 3, "reason": "по договору"}, headers=H)
    web.post("/api/strategy", headers=H)
    assert web.get("/api/strategy").json()["stale"] == []
    b.put("/api/admin/clients/%s/strategy-month" % cid, json={"month_articles": 4, "reason": "по договору"}, headers=H)
    assert web.get("/api/strategy").json()["stale"] == ["month_changed"]
    web.post("/api/strategy", headers=H)
    plan, _ = plan_of(good_site())
    site = db.scalar(select(Site).where(Site.client_id == cid))
    db.execute(SitePlan.__table__.delete().where(SitePlan.client_id == cid))
    db.add(SitePlan(client_id=cid, host="shop.ru", site_url=site.url, started_at=now(), finished_at=now(), running=False,
                    result=plan))
    db.commit()
    assert web.get("/api/strategy").json()["stale"] == ["plan_changed"]


def test_admin_limits(web, db, gw, monkeypatch):
    """M20, M22, M29: предел загрузок в сутки, предел размера набора, потолок 0 отклоняется 422, не 500."""
    from echo_api import strategy as st
    sign_in(web)
    cid = setup_site(web, db)
    b = sign_boss(gw, monkeypatch)
    url = "/api/admin/clients/%s" % cid
    assert b.put(url + "/strategy-month", json={"month_articles": 0, "reason": "по договору"}, headers=H).status_code == 422
    limit = st.MAX_BYTES
    monkeypatch.setattr(st, "MAX_BYTES", 400)
    r = admin_import(b, cid, topics_body(db, cid, *[t("тема номер %d" % i) for i in range(10)]))
    assert r.status_code in (413, 422) and r.json()["error"] in ("too_large", "too_many")
    monkeypatch.setattr(st, "MAX_BYTES", limit)
    monkeypatch.setattr(svc, "SETS_PER_DAY", 1)
    assert admin_import(b, cid, topics_body(db, cid, t("кухонный уголок"))).status_code == 201
    r = admin_import(b, cid, topics_body(db, cid, t("кухонный уголок")))
    assert r.status_code == 429 and r.json()["error"] == "rate_limited"
    deep = "[" * 100000 + "]" * 100000  # глубокая вложенность: 422, а не 500
    r = b.post(url + "/strategy-topics", content=deep, headers={**H, "Content-Type": "application/json"})
    assert r.status_code in (413, 422)


def test_support_reads_strategy_only(web, db, gw, monkeypatch):
    """Админ в режиме «поддержка» читает стратегию, но не собирает (docs/STRATEGY.md, раздел 6)."""
    sign_in(web)
    cid = setup_site(web, db)
    b = sign_boss(gw, monkeypatch)
    r = b.post("/api/support/start", json={"client_id": str(cid), "reason": "Проверка стратегии"}, headers=H)
    assert r.status_code == 200, r.text
    assert b.get("/api/strategy").status_code == 200
    assert b.post("/api/strategy", headers=H).status_code == 403


def test_wordstat_number_is_not_sent_to_external_client(web, db, gw, monkeypatch):
    """Решение владельца 28.12.2026 (#1773): числа Вордстата внешний клиент не получает ни в одном ответе кабинета, а
    команда видит их во входе генерации. У своего проекта (Лида, Echo AI) все как раньше."""
    sign_in(web)
    cid = setup_site(web, db)
    b = sign_boss(gw, monkeypatch)
    url = "/api/admin/clients/%s" % cid
    first = t("кухонный уголок", demand=73519)
    first["demand"]["phrase"] = "угловой диванчик"
    first["reason"] = "в месяц ищут 73519"
    assert admin_import(b, cid, topics_body(db, cid, first, t("шкаф купе на заказ", asset="калькулятор"))).status_code == 201
    b.put(url + "/strategy-month", json={"month_articles": 2, "reason": "по договору"}, headers=H)

    def clean(r):
        assert r.status_code in (200, 201), r.text
        body = r.json()
        assert body["demand_shown"] is False
        for word in ("73519", "73 519", "Вордстат", "wordstat", "угловой диванчик", "спрос"):
            assert word not in r.text, word
        cards = body["strategy"]["result"]["topics"]
        assert len(cards) == 2 and all(c["demand"] is None and c["reasons"] for c in cards)  # остальные причины на месте
        return body["strategy"]

    s = clean(web.post("/api/strategy", headers=H))
    levels = {c["query"]: c["priority"] for c in s["result"]["topics"]}
    assert levels == {"кухонный уголок": "medium", "шкаф купе на заказ": "low"}  # спрос учтен
    key = s["result"]["topics"][0]["key"]
    clean(web.post("/api/strategy/topics/note", json={"key": key, "text": "важно"}, headers=H))
    clean(web.post("/api/strategy/topics/reject", json={"key": key}, headers=H))
    clean(web.post("/api/strategy/topics/restore", json={"key": key}, headers=H))
    clean(web.post("/api/strategy/approve", json={"version": 1, "plan_sha": s["plan_sha"]}, headers=H))
    clean(web.put("/api/strategy/approval-mode", json={"auto": True}, headers=H))
    clean(web.get("/api/strategy"))
    saved = db.scalar(select(Strategy.result).where(Strategy.client_id == cid))
    assert "73519" in str(saved)  # в базе число есть: порядок тем считается по нему
    assert "73519, Вордстат" in b.get(url + "/generation-input").text

    db.get(Client, cid).internal = True
    db.commit()
    body = web.get("/api/strategy").json()
    card = next(c for c in body["strategy"]["result"]["topics"] if c["query"] == "кухонный уголок")
    assert body["demand_shown"] is True and card["demand"]["count"] == 73519
    assert card["reasons"][0].startswith("спрос 73 519 в месяц по запросу «угловой диванчик» (Яндекс Вордстат")


def test_health_of_previous_address_is_dropped(web, db, gw, monkeypatch):
    """M40: здоровье, собранное по прежнему адресу (адрес сменился во время сборки), в стратегию не идет."""
    from echo_api import site_health
    sign_in(web)
    cid = setup_site(web, db)
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    monkeypatch.setattr(site_health, "build", lambda s, client_id: {"generated_at": "2026-12-15T10:00:00Z",
                                                                    "site": "https://old.ru", "sources": []})
    row = svc.build(db, cid, uid)
    assert {x["name"]: x["status"] for x in row.inputs}["health"] == "no_data"
    db.rollback()
    site_url = db.scalar(select(Site.url).where(Site.client_id == cid))
    monkeypatch.setattr(site_health, "build", lambda s, client_id: {"generated_at": "2026-12-15T10:00:00Z",
                                                                    "site": site_url, "sources": []})
    row = svc.build(db, cid, uid)
    assert {x["name"]: x["status"] for x in row.inputs}["health"] == "ok"


def test_manual_build_goes_on_without_health(web, db, gw, monkeypatch):
    """«Здоровье сайта» целиком упало с ошибкой базы: ручная сборка идет без чисел, порванной транзакции не остается."""
    sign_in(web)
    cid = setup_site(web, db)
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    monkeypatch.setattr(svc.site_health, "build", lambda s, client_id: s.execute(text("SELECT 1 / 0")))
    row = svc.build(db, cid, uid)
    assert row.version == 1 and {x["name"]: x["status"] for x in row.inputs}["health"] == "no_data"


def test_wide_query_limit_grows_with_collected_yandex_clicks(web, db, gw, monkeypatch):
    """#2052: порог берется из чисел, которые записал сборщик Вебмастера; доступ к Яндексу отозван: порог наименьший."""
    sign_in(web)
    cid = setup_site(web, db)
    db.scalar(select(Site).where(Site.client_id == cid)).webmaster_host_id = "https:shop.ru:443"
    db.commit()
    wide, precise = "кухонный уголок", "шкаф купе в узкую прихожую"
    b = sign_boss(gw, monkeypatch)
    assert admin_import(b, cid, topics_body(db, cid, t(wide, demand=3000), t(precise, demand=100))).status_code == 201
    b.put("/api/admin/clients/%s/strategy-month" % cid, json={"month_articles": 1, "reason": "по договору"}, headers=H)
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))

    def first():
        [key] = svc.build(db, cid, uid).result["month_plan"]["topics"]
        db.commit()
        return key

    assert first() == svc.st.topic_key(precise)
    # сбор стоит 10 дней: действуют последние собранные числа
    record(db, cid, "search", {"impressions": 90_000, "clicks": 3000, "avg_position": 9.0}, fetched_at=now() - timedelta(days=10))
    assert first() == svc.st.topic_key(wide)
    db.execute(update(Connection).values(status="revoked", revoked_at=now()))
    db.commit()
    assert first() == svc.st.topic_key(precise)


def test_site_reread_after_health(web, db, gw, monkeypatch):
    """Адрес сменился, пока собиралось здоровье: версия пишется с новым адресом, здоровье прежнего адреса отброшено."""
    from echo_api import site_health
    from echo_api.database import session_factory
    sign_in(web)
    cid = setup_site(web, db)
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))

    def change_site(s, client_id):
        old = s.scalar(select(Site.url).where(Site.client_id == client_id))
        with session_factory()() as other:
            other.scalar(select(Site).where(Site.client_id == client_id)).url = "https://new-shop.ru"
            other.commit()
        return {"generated_at": "2026-12-15T10:00:00Z", "site": old, "sources": []}

    monkeypatch.setattr(site_health, "build", change_site)
    with session_factory()() as s:
        held = s.scalar(select(Site).where(Site.client_id == cid))  # сайт уже в карте сессии (ссылка держится)
        row = svc.build(s, cid, uid)
        assert row.site_url == "https://new-shop.ru" and held.url == "https://new-shop.ru"
        assert {x["name"]: x["status"] for x in row.inputs}["health"] == "no_data"
        s.rollback()
