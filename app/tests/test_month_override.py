"""Потолок статей в месяц из тарифа, исключение с причиной (Issue #825, З3; миграция 0077; решения 134, 145)."""
import pytest
from helpers import ORIGIN, sign_in
from notify_support import make_client
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from test_service_package import boss_of, make_pkg, plan_of
from test_strategy_api import admin_import, client_of, setup_site, t, topics_body

from echo_api import service_package as sp
from echo_api import strategy_service as svc
from echo_api.models import Client, PlatformAuditLog

H = {"Origin": ORIGIN}


def url(cid):
    return "/api/admin/clients/%s" % cid


def put(b, cid, value, reason=None):
    body = {"month_articles": value}
    if reason is not None:
        body["reason"] = reason
    return b.put(url(cid) + "/strategy-month", json=body, headers=H)


def test_no_tariff_and_no_override_means_no_plan(web, db, gw, monkeypatch):
    sign_in(web)
    cid = setup_site(web, db)
    b = boss_of(gw, monkeypatch)
    assert admin_import(b, cid, topics_body(db, cid, t("кухонный уголок"))).status_code == 201
    v = b.get(url(cid) + "/strategy-topics").json()
    assert (v["month_articles"], v["month_articles_source"], v["month_tariff"], v["month_override"]) == (
        None, "none", None, None)
    assert "month_articles_manual" not in v
    plan = web.post("/api/strategy", headers=H).json()["strategy"]["result"]["month_plan"]
    assert plan["status"] == "no_data" and plan["month_articles"] is None and plan["reason"].startswith("нет тарифа")


def test_cap_comes_from_tariff_and_old_manual_number_is_not_read(web, db, gw, monkeypatch):
    sign_in(web)
    cid = setup_site(web, db)
    b = boss_of(gw, monkeypatch)
    db.execute(text("UPDATE client SET strategy_month_articles = 9"))  # прежнее ручное число: код его не читает
    db.commit()
    assert admin_import(b, cid, topics_body(db, cid, t("кухонный уголок"))).status_code == 201
    assert b.get(url(cid) + "/strategy-topics").json()["month_articles_source"] == "none"
    pid = str(plan_of(db, 12, 3).id)
    assert b.put(url(cid) + "/package", json={"plan_id": pid, "started_on": sp.today().isoformat()},
                 headers=H).status_code == 201
    v = b.get(url(cid) + "/strategy-topics").json()
    assert (v["month_articles"], v["month_articles_source"], v["month_override"]) == (12, "package", None)
    assert v["month_tariff"]["articles_per_month"] == 12 and v["month_tariff"]["started"] is True
    plan = web.post("/api/strategy", headers=H).json()["strategy"]["result"]["month_plan"]
    assert plan["month_articles"] == 12


def test_override_needs_reason_and_valid_number(web, db, gw, monkeypatch):
    sign_in(web)
    cid = setup_site(web, db)
    b = boss_of(gw, monkeypatch)
    for reason in (None, "", "   ", "\x00\x00"):
        r = put(b, cid, 5, reason)
        assert (r.status_code, r.json()) == (422, {"error": "reason_required"}), reason
    assert put(b, cid, 5, "я" * 501).json() == {"error": "reason_too_long"}
    assert put(b, cid, 0, "причина").status_code == 422 and put(b, cid, 61, "причина").status_code == 422
    bad = {"month_articles": True, "reason": "x"}
    assert b.put(url(cid) + "/strategy-month", json=bad, headers=H).status_code == 422
    assert b.put(url(cid) + "/strategy-month", json={"month_articles": 5, "reason": 7}, headers=H).status_code == 422
    assert b.put(url(cid) + "/strategy-month", json={"month_articles": 5, "reason": "x", "extra": 1},
                 headers=H).status_code == 422
    assert b.get(url(cid) + "/strategy-topics").json()["month_override"] is None  # ничего не записано
    r = put(b, cid, 5, "  согласовано \x00 с клиентом  ")
    assert r.status_code == 200
    ov = r.json()["month_override"]
    assert ov["articles"] == 5 and ov["reason"] == "согласовано  с клиентом" and ov["set_at"]
    assert db.scalar(select(Client.strategy_month_override_by).where(Client.id == cid)) is not None


def test_override_beats_tariff_and_clearing_returns_to_tariff(web, db, gw, monkeypatch):
    sign_in(web)
    cid = setup_site(web, db)
    b = boss_of(gw, monkeypatch)
    assert admin_import(b, cid, topics_body(db, cid, t("кухонный уголок"), t("шкаф купе"))).status_code == 201
    pid = str(plan_of(db, 12, 3).id)
    assert b.put(url(cid) + "/package", json={"plan_id": pid, "started_on": sp.today().isoformat()},
                 headers=H).status_code == 201
    s1 = web.post("/api/strategy", headers=H)
    assert s1.status_code == 201
    v = put(b, cid, 2, "клиент просил меньше").json()
    assert (v["month_articles"], v["month_articles_source"]) == (2, "override")
    assert v["month_tariff"]["articles_per_month"] == 12  # тариф виден рядом с исключением
    stale = web.get("/api/strategy").json()["stale"]
    assert "month_changed" in stale  # потолок плана изменился: версия устарела
    plan = web.post("/api/strategy", headers=H).json()["strategy"]["result"]["month_plan"]
    assert plan["month_articles"] == 2 and len(plan["topics"]) == 2
    v = put(b, cid, None).json()
    assert (v["month_articles"], v["month_articles_source"], v["month_override"]) == (12, "package", None)
    row = db.execute(select(Client.strategy_month_override_reason, Client.strategy_month_override_at,
                            Client.strategy_month_override_by).where(Client.id == cid)).one()
    assert tuple(row) == (None, None, None)  # причина снимается вместе с числом


def test_override_works_without_tariff_and_after_tariff_ends(web, db, gw, monkeypatch):
    sign_in(web)
    cid = setup_site(web, db)
    b = boss_of(gw, monkeypatch)
    assert admin_import(b, cid, topics_body(db, cid, t("кухонный уголок"))).status_code == 201
    v = put(b, cid, 4, "договор до тарифов").json()
    assert (v["month_articles"], v["month_articles_source"], v["month_tariff"]) == (4, "override", None)
    assert web.post("/api/strategy", headers=H).json()["strategy"]["result"]["month_plan"]["month_articles"] == 4


def test_override_of_one_client_does_not_touch_another(db):
    a, _ = make_client(db)
    b, _ = make_client(db)
    svc.set_month(db, a.id, 7, "причина A")
    db.commit()
    assert sp.month_cap(db, a.id) == (7, "override") and sp.month_cap(db, b.id) == (None, "none")
    make_pkg(db, b, apm=12)
    svc.set_month(db, b.id, None)  # снять у B: A не меняется
    db.commit()
    assert sp.month_cap(db, a.id) == (7, "override") and sp.month_cap(db, b.id) == (12, "package")
    assert sp.month_cap_view(db, a.id)["override"]["reason"] == "причина A"
    assert sp.month_cap_view(db, b.id)["override"] is None


def test_unknown_client_and_unknown_value(db):
    import uuid

    with pytest.raises(svc.StrategyError) as exc:
        svc.set_month(db, uuid.uuid4(), 5, "причина")
    assert (exc.value.code, exc.value.status) == ("not_found", 404)
    a, _ = make_client(db)
    for bad in (True, "5", 5.0, 0, 61, -1):
        with pytest.raises(svc.StrategyError) as exc:
            svc.set_month(db, a.id, bad, "причина")
        assert exc.value.code == "bad_value"


def test_database_refuses_override_without_reason(db):
    a, _ = make_client(db)
    for sql in ("strategy_month_override = 5",
                "strategy_month_override = 5, strategy_month_override_reason = '  ', "
                "strategy_month_override_at = now()",
                "strategy_month_override_reason = 'причина', strategy_month_override_at = now()",
                "strategy_month_override = 61, strategy_month_override_reason = 'x', "
                "strategy_month_override_at = now()"):
        with pytest.raises(IntegrityError):
            db.execute(text("UPDATE client SET %s WHERE id = :i" % sql), {"i": a.id})
        db.rollback()


def test_audit_has_value_but_not_free_text_reason(web, db, gw, monkeypatch):
    sign_in(web)
    cid = setup_site(web, db)
    b = boss_of(gw, monkeypatch)
    assert put(b, cid, 6, "секретная причина договора").status_code == 200
    assert put(b, cid, None).status_code == 200
    rows = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "strategy.month")
                      .order_by(PlatformAuditLog.id)).all()
    assert [(r.detail["value"], r.detail["cleared"]) for r in rows] == [(6, False), (None, True)]
    assert all("причина" not in str(r.detail) for r in rows)


def test_client_cannot_use_admin_route(web, db):
    sign_in(web)
    cid = client_of(db)
    r = web.put(url(cid) + "/strategy-month", json={"month_articles": 5, "reason": "x"}, headers=H)
    assert r.status_code in (401, 403)
