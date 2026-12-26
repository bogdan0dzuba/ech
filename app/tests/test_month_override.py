"""Потолок статей в месяц из тарифа, исключение с причиной (PR #825, З3; миграция 0077; решения 134, 145)."""
import os
import subprocess
import sys
import uuid
from contextlib import contextmanager
from datetime import timedelta

import pytest
from helpers import ORIGIN, sign_in
from notify_support import make_client
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from test_admin_ai_keys import staff_user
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


def test_exception_is_set_by_who_assigns_tariffs(web, db, gw):
    """Исключение сильнее тарифа: его задает тот, кому открыты тарифы; раздел «clients» только снимает."""
    sign_in(web)
    path = url(client_of(db)) + "/strategy-month"
    body = {"month_articles": 5, "reason": "по договору"}
    plain = staff_user(gw, db, "4004", "anna", sections=("clients",))
    r = plain.put(path, json=body, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "section_closed"})
    author = staff_user(gw, db, "6006", "pavel", sections=("clients", "tariffs"))  # справочник это не назначение
    r = author.put(path, json=body, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "section_closed"})
    manager = staff_user(gw, db, "5005", "oleg", sections=("clients", "service_packages"))
    assert manager.put(path, json=body, headers=H).status_code == 200
    assert plain.put(path, json={"month_articles": None}, headers=H).status_code == 200


def test_client_cannot_use_admin_route(web, db):
    sign_in(web)
    cid = client_of(db)
    r = web.put(url(cid) + "/strategy-month", json={"month_articles": 5, "reason": "x"}, headers=H)
    assert r.status_code in (401, 403)


def test_not_started_tariff_has_its_own_reason_for_client(web, db, gw, monkeypatch):
    sign_in(web)
    cid = setup_site(web, db)
    b = boss_of(gw, monkeypatch)
    assert admin_import(b, cid, topics_body(db, cid, t("кухонный уголок"))).status_code == 201
    start = sp.today() + timedelta(days=30)
    pid = str(plan_of(db, 12, 3).id)
    assert b.put(url(cid) + "/package", json={"plan_id": pid, "started_on": start.isoformat()},
                 headers=H).status_code == 201
    plan = web.post("/api/strategy", headers=H).json()["strategy"]["result"]["month_plan"]
    assert plan["month_articles"] is None
    assert plan["reason"].startswith("тариф начнется %s" % start.strftime("%d.%m.%Y"))  # не «нет тарифа»
    v = b.get(url(cid) + "/strategy-topics").json()
    assert v["month_articles_source"] == "none" and v["month_tariff"]["started"] is False


def legacy(db, client, value=5):
    client.strategy_month_override = value
    client.strategy_month_override_reason = "задано вручную до тарифов"
    client.strategy_month_override_at = sp.now()
    client.strategy_month_override_legacy = True
    db.commit()


def test_legacy_number_yields_to_tariff_that_has_started(db):
    a, _ = make_client(db)
    legacy(db, a)
    assert sp.month_cap(db, a.id) == (5, "override")  # пока тарифа нет: как прежнее ручное число
    make_pkg(db, a, started=sp.today() + timedelta(days=10), apm=12)
    assert sp.month_cap(db, a.id) == (5, "override")  # назначен, но не начался
    assert sp.month_cap_view(db, a.id)["override"]["superseded"] is False
    started, _ = make_client(db)
    legacy(db, started, 5)
    make_pkg(db, started, started=sp.today() - timedelta(days=1), apm=12)
    assert sp.month_cap(db, started.id) == (12, "package")  # тариф начался: перенесенное число не действует
    ov = sp.month_cap_view(db, started.id)["override"]
    assert (ov["legacy"], ov["superseded"], ov["articles"]) == (True, True, 5)  # экран видит и может снять


def test_explicit_override_is_stronger_than_tariff_and_drops_legacy_flag(db):
    a, _ = make_client(db)
    legacy(db, a)
    make_pkg(db, a, started=sp.today() - timedelta(days=1), apm=12)
    assert sp.month_cap(db, a.id)[1] == "package"
    svc.set_month(db, a.id, 3, "решение админа")
    db.commit()
    assert sp.month_cap(db, a.id) == (3, "override")
    assert sp.month_cap_view(db, a.id)["override"]["legacy"] is False
    svc.set_month(db, a.id, None)
    db.commit()
    assert db.scalar(select(Client.strategy_month_override_legacy).where(Client.id == a.id)) is False
    assert sp.month_cap(db, a.id) == (12, "package")


# ---- миграция 0077 на данных ---------------------------------------------------------------------------------

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _alembic(url, *args):
    exe = os.path.join(os.path.dirname(sys.executable), "alembic")
    cmd = [exe] if os.path.exists(exe) else [sys.executable, "-m", "alembic"]
    env = dict(os.environ, DATABASE_URL=url.render_as_string(hide_password=False))
    return subprocess.run([*cmd, *args], cwd=APP_DIR, env=env, capture_output=True, text=True)


@contextmanager
def schema_at(revision):
    if not os.getenv("DATABASE_URL") or os.getenv("ECHO_TESTS_ALLOW_TRUNCATE") != "1":
        pytest.skip("нужны DATABASE_URL тестовой базы и ECHO_TESTS_ALLOW_TRUNCATE=1")
    base = make_url(os.environ["DATABASE_URL"])
    name = "echo_mo_%s" % uuid.uuid4().hex[:10]
    admin = create_engine(base, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as c:
            c.execute(text('CREATE DATABASE "%s" ENCODING UTF8 TEMPLATE template0' % name))
    except Exception:  # noqa: BLE001 - нет права создавать базу: тест пропускается
        admin.dispose()
        pytest.skip("нет права CREATE DATABASE")
    url = base.set(database=name)
    try:
        r = _alembic(url, "upgrade", revision)
        assert r.returncode == 0, r.stderr[-800:]
        eng = create_engine(url)
        yield url, eng
        eng.dispose()
    finally:
        with admin.connect() as c:
            c.execute(text('DROP DATABASE IF EXISTS "%s" WITH (FORCE)' % name))
        admin.dispose()


@pytest.fixture
def schema_0076():
    with schema_at("0076") as got:
        yield got


def test_migration_0077_moves_only_numbers_that_acted(schema_0076):
    url, eng = schema_0076
    ids = {k: str(uuid.uuid4()) for k in ("free", "started", "future", "closed", "empty")}
    manual = {"free": 4, "started": 5, "future": 6, "closed": 7, "empty": None}
    with eng.begin() as c:
        for k, cid in ids.items():
            c.execute(text("INSERT INTO client (id, name, slug, created_at, strategy_month_articles) "
                           "VALUES (:i, :n, :n, now(), :m)"), {"i": cid, "n": k, "m": manual[k]})
        for k, days, closed in (("started", -5, False), ("future", 30, False), ("closed", -50, True)):
            c.execute(text(
                "INSERT INTO service_package (id, client_id, plan_title, articles_per_month, term_months, started_on, "
                "created_at, closed_at, closed_reason) VALUES (gen_random_uuid(), :i, 't', 12, 3, "
                "current_date + :d, now(), CASE WHEN :cl THEN now() END, CASE WHEN :cl THEN 'ended' END)"),
                {"i": ids[k], "d": days, "cl": closed})
    r = _alembic(url, "upgrade", "0077")
    assert r.returncode == 0, r.stderr[-800:]
    with eng.connect() as c:
        rows = {r[0]: tuple(r[1:]) for r in c.execute(text(
            "SELECT slug, strategy_month_override, strategy_month_override_reason, strategy_month_override_legacy, "
            "strategy_month_articles FROM client"))}
    moved = (None, None, False)
    assert rows["free"] == (4, "задано вручную до тарифов", True, 4)
    assert rows["future"] == (6, "задано вручную до тарифов", True, 6)
    assert rows["closed"] == (7, "задано вручную до тарифов", True, 7)
    assert rows["started"] == (*moved, 5)  # у клиента с начавшимся пакетом число не действовало: не переносится
    assert rows["empty"] == (*moved, None)
    r = _alembic(url, "downgrade", "0076")
    assert r.returncode == 0, r.stderr[-800:]
    with eng.connect() as c:
        back = dict(c.execute(text("SELECT slug, strategy_month_articles FROM client")).all())
    assert back == {"free": 4, "started": 5, "future": 6, "closed": 7, "empty": None}


def test_number_needs_finance_section_but_clearing_stays_with_clients(web, db, gw, monkeypatch):
    sign_in(web)
    cid = setup_site(web, db)
    boss = boss_of(gw, monkeypatch)
    assert put(boss, cid, 5, "решение суперадмина").status_code == 200
    clients_only = staff_user(gw, db, "4004", "anna", sections=("clients",))
    r = put(clients_only, cid, 60, "поднять")
    assert (r.status_code, r.json()) == (403, {"error": "section_closed"})
    assert sp.month_cap(db, cid) == (5, "override")  # число не изменилось
    assert put(clients_only, cid, None).status_code == 200  # вернуть тариф может и «clients»
    assert sp.month_cap(db, cid) == (None, "none")
    with_finance = staff_user(gw, db, "5005", "oleg", sections=("clients", "finance"))
    assert put(with_finance, cid, 6, "договор").status_code in (200, 403)  # 403 reauth_required, если вход не свежий


def test_clearing_needs_explicit_null_and_old_column_mirrors(web, db, gw, monkeypatch):
    sign_in(web)
    cid = setup_site(web, db)
    b = boss_of(gw, monkeypatch)
    assert put(b, cid, 5, "договор").status_code == 200
    assert db.scalar(select(Client.strategy_month_articles).where(Client.id == cid)) == 5  # зеркало для отката релиза
    for body in ({}, {"reason": "поднять до 10"}):
        r = b.put(url(cid) + "/strategy-month", json=body, headers=H)
        assert (r.status_code, r.json()) == (422, {"error": "bad_body"})
    db.expire_all()
    assert sp.month_cap(db, cid) == (5, "override")  # ничего не снято
    assert put(b, cid, None).status_code == 200
    db.expire_all()
    assert db.scalar(select(Client.strategy_month_articles).where(Client.id == cid)) is None  # снятое не воскресает


def test_lone_surrogate_in_reason_is_cleaned_not_500(web, db, gw, monkeypatch):
    sign_in(web)
    cid = setup_site(web, db)
    b = boss_of(gw, monkeypatch)
    r = b.put(url(cid) + "/strategy-month", content='{"month_articles": 5, "reason": "по \\ud800 просьбе"}',
              headers={**H, "content-type": "application/json"})
    assert r.status_code == 200, r.text
    assert db.get(Client, cid).strategy_month_override_reason == "по  просьбе"
