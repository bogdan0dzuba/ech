"""Тариф клиента по решению 945: цена в тарифе и пакете, вид пакета (платный, пробный, бесплатный), срок месяцами или
датой, продление, приостановка и возобновление, внутренний проект, история изменений; кабинет клиента цен не видит."""
from datetime import date, timedelta

import pytest
from helpers import ORIGIN, sign_in
from notify_support import make_client
from sqlalchemy import select, text
from test_service_package import boss_of, make_pkg, plan_of
from test_strategy_api import client_of

from echo_api import service_package as sp
from echo_api.models import Client, PlatformAuditLog, ServicePackage, ServicePackageEvent

H = {"Origin": ORIGIN}


def test_last_day_and_months_covering():
    assert sp.months_covering(date(2026, 12, 18), date(2026, 12, 31)) == 1
    assert sp.months_covering(date(2026, 12, 18), date(2027, 1, 17)) == 1
    assert sp.months_covering(date(2026, 12, 18), date(2027, 1, 18)) == 2
    assert sp.months_covering(date(2026, 12, 18), date(2027, 3, 17)) == 3


def test_assign_kinds_price_and_terms(db):
    client, _ = make_client(db)
    plan = plan_of(db, apm=30, term=1, title="Основной")
    plan.price_minor = 1_230_000
    db.commit()
    start = sp.today()
    pkg, _ = sp.assign(db, client.id, None, plan.id, start, months=3)  # оплачено три месяца вперед
    db.commit()
    assert (pkg.kind, pkg.price_minor, pkg.term_months, pkg.ends_on) == ("paid", 1_230_000, 3, None)
    assert sp.last_day(pkg) == sp.add_months(start, 3) - timedelta(days=1)
    # индивидуальная цена, затем бесплатно: цена у free запрещена
    pkg, _ = sp.assign(db, client.id, None, plan.id, start, price_minor=3_000_000)
    assert pkg.price_minor == 3_000_000
    with pytest.raises(sp.PackageError) as e:
        sp.assign(db, client.id, None, plan.id, start, kind="free", price_minor=1)
    assert e.value.code == "bad_price"
    db.rollback()
    with pytest.raises(sp.PackageError) as e:
        sp.assign(db, client.id, None, plan.id, start, kind="trial")
    assert e.value.code == "trial_needs_end"
    db.rollback()
    pkg, _ = sp.assign(db, client.id, None, plan.id, start, kind="trial", ends_on=start + timedelta(days=13))
    db.commit()
    assert (pkg.kind, pkg.price_minor, pkg.term_months, pkg.ends_on) == ("trial", None, 1, start + timedelta(days=13))
    with pytest.raises(sp.PackageError):
        sp.assign(db, client.id, None, plan.id, start, kind="gift")
    db.rollback()
    with pytest.raises(sp.PackageError) as e:
        sp.assign(db, client.id, None, plan.id, start, months=2, ends_on=start)
    assert e.value.code == "bad_term"
    db.rollback()


def test_internal_client_gets_only_free(db):
    client, _ = make_client(db)
    client.internal = True
    db.commit()
    plan = plan_of(db, apm=30, term=1, title="Основной")
    with pytest.raises(sp.PackageError) as e:
        sp.assign(db, client.id, None, plan.id, sp.today())
    assert e.value.code == "internal_free_only"
    db.rollback()
    pkg, _ = sp.assign(db, client.id, None, plan.id, sp.today(), kind="free", months=12)
    db.commit()
    assert pkg.kind == "free" and pkg.price_minor is None and pkg.term_months == 12


def test_extend_by_months_days_and_date(db):
    client, _ = make_client(db)
    pkg = make_pkg(db, client, started=date(2026, 10, 1), apm=3, term=3)
    assert sp.last_day(pkg) == date(2026, 12, 31)
    sp.extend(db, client.id, None, months=1)
    assert (pkg.term_months, pkg.ends_on, sp.last_day(pkg)) == (4, None, date(2027, 1, 31))
    sp.extend(db, client.id, None, days=5)  # дни двигают только последний день, объем статей тот же
    assert (pkg.term_months, sp.last_day(pkg)) == (4, date(2027, 2, 5))
    with pytest.raises(sp.PackageError) as e:
        sp.extend(db, client.id, None, until=date(2027, 2, 1))
    assert e.value.code == "extend_not_longer"
    with pytest.raises(sp.PackageError):
        sp.extend(db, client.id, None, months=1, days=1)
    sp.extend(db, client.id, None, until=date(2027, 2, 28))
    assert (pkg.term_months, pkg.ends_on) == (4, date(2027, 2, 28))
    sp.extend(db, client.id, None, months=1)  # месяц сверху сохраняет 28 дней сдвига от конца срока
    assert (pkg.term_months, sp.last_day(pkg)) == (5, date(2027, 3, 28))
    db.commit()
    actions = [e.action for e in db.scalars(select(ServicePackageEvent).where(
        ServicePackageEvent.client_id == client.id))]
    assert actions.count("extend") == 4


def test_admin_routes_price_suspend_internal_history(web, db, gw, monkeypatch):
    sign_in(web)
    cid = client_of(db)
    b = boss_of(gw, monkeypatch)
    r = b.post("/api/admin/tariffs", json={"title": "Основной", "articles_per_month": 30, "term_months": 1,
                                           "price_minor": 1_230_000}, headers=H)
    assert r.status_code == 201, r.text
    assert r.json()["plan"]["price_minor"] == 1_230_000
    pid = r.json()["plan"]["id"]
    assert b.post("/api/admin/tariffs", json={"title": "Ноль", "articles_per_month": 1, "term_months": 1,
                                              "price_minor": 0}, headers=H).json() == {"error": "bad_price"}
    url = "/api/admin/clients/%s" % cid
    r = b.put(url + "/package", json={"plan_id": pid, "started_on": sp.today().isoformat(), "months": 3}, headers=H)
    assert r.status_code == 201, r.text
    pkg = r.json()["package"]
    assert (pkg["price_minor"], pkg["term_months"], pkg["kind"]) == (1_230_000, 3, "paid")
    # кабинет клиента: условия и даты, но не цена и не условия словами
    mine = web.get("/api/package").json()["package"]
    assert "price_minor" not in mine and "note" not in mine and mine["ends_on"] == pkg["ends_on"]
    # продление
    r = b.post(url + "/package/extend", json={"months": 1}, headers=H)
    assert r.status_code == 200 and r.json()["package"]["term_months"] == 4
    assert b.post(url + "/package/extend", json={}, headers=H).json() == {"error": "bad_extend"}
    # приостановка и возобновление: причина обязательна, статус клиента suspended
    assert b.post(url + "/service/suspend", json={"reason": " "}, headers=H).json() == {"error": "bad_reason"}
    r = b.post(url + "/service/suspend", json={"reason": "клиент попросил паузу"}, headers=H)
    assert r.status_code == 200 and r.json()["client"]["status"] == "suspended"
    assert b.post(url + "/service/suspend", json={"reason": "еще"}, headers=H).status_code == 409
    r = b.post(url + "/service/resume", json={"reason": "оплатил"}, headers=H)
    assert r.status_code == 200 and r.json()["client"]["status"] is None and r.json()["paused_days"] == 0
    # внутренний проект только при бесплатном пакете
    assert b.post(url + "/internal", json={"internal": True}, headers=H).json() == {"error": "internal_needs_free"}
    r = b.put(url + "/package", json={"plan_id": pid, "started_on": sp.today().isoformat(), "kind": "free"},
              headers=H)
    assert r.status_code == 201 and r.json()["package"]["price_minor"] is None
    r = b.post(url + "/internal", json={"internal": True}, headers=H)
    assert r.status_code == 200 and r.json()["client"]["internal"] is True
    assert db.scalar(select(Client.internal).where(Client.id == cid)) is True
    # история: новые выше, с ценой для раздела finance
    ev = b.get(url + "/package/history").json()["events"]
    assert [e["action"] for e in ev] == ["internal_on", "replace", "resume", "suspend", "extend", "assign"]
    assert ev[-1]["detail"]["price_minor"] == 1_230_000 and ev[3]["reason"] == "клиент попросил паузу"
    # клиент маршруты админа не видит
    assert web.get(url + "/package/history").status_code in (401, 403)
    # журнал платформы без сумм и причин
    logs = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action.in_(
        ("package.assign", "package.extend", "client.status", "client.internal")))).all()
    assert logs and all("1230000" not in str(x.detail) and "паузу" not in str(x.detail) for x in logs)


def test_internal_toggle_is_super_admin_only(db):
    # admin с разделом finance не может отметить внутренним: проверка зависимостью require_super (решение 945)
    from echo_api import package_routes

    route = next(r for r in package_routes.admin_router.routes if r.path.endswith("/internal"))
    deps = {d.call.__name__ for d in route.dependant.dependencies}
    assert "require_super" in deps


def test_stale_session_cannot_change(web, db, gw, monkeypatch):
    sign_in(web)
    cid = client_of(db)
    b = boss_of(gw, monkeypatch)
    db.execute(text("UPDATE user_session SET created_at = now() - make_interval(mins => 11)"))
    db.commit()
    url = "/api/admin/clients/%s" % cid
    for path, body in (("/package/extend", {"months": 1}), ("/service/suspend", {"reason": "x"}),
                       ("/service/resume", {"reason": "x"}), ("/internal", {"internal": True})):
        r = b.post(url + path, json=body, headers=H)
        assert r.status_code == 403 and r.json() in ({"detail": "reauth_required"}, {"error": "reauth_required"}), path
    assert db.scalar(select(ServicePackage.id)) is None


def test_old_status_route_also_writes_history(web, db, gw, monkeypatch):
    """Пауза из «Оплат клиентов» (решение 72) тоже видна в истории тарифа, без причины (решение 945, п. 3)."""
    sign_in(web)
    cid = client_of(db)
    b = boss_of(gw, monkeypatch)
    url = "/api/admin/finance/clients/%s/status" % cid
    for status in ("active", "suspended", "active", "closed"):
        assert b.post(url, json={"status": status}, headers=H).status_code == 200
    ev = b.get("/api/admin/clients/%s/package/history" % cid).json()["events"]
    assert [e["action"] for e in ev] == ["close", "resume", "suspend"]
    assert all(e["detail"].get("via") == "status" and e["reason"] is None for e in ev)


def test_extend_by_days_keeps_article_volume(db):
    """С1 приемки: продление на день паузы не дарит месяц статей."""
    client, _ = make_client(db)
    pkg = make_pkg(db, client, started=sp.today(), apm=30, term=1)
    before = sp.view(db, pkg)["totals"]["paid"]
    sp.extend(db, client.id, None, days=1)
    db.commit()
    assert before == sp.view(db, pkg)["totals"]["paid"] == 30
    assert sp.last_day(pkg) == sp.add_months(pkg.started_on, 1)
    sp.extend(db, client.id, None, days=40)  # пауза через границу месяца: тоже без новых статей
    assert sp.view(db, pkg)["totals"]["paid"] == 30 and pkg.term_months == 1


def test_trial_remainder_not_carried_into_paid(db):
    """С2 приемки: остаток пробного или бесплатного в платный не переносится; платный в платный переносится."""
    client, _ = make_client(db)
    plan = plan_of(db, apm=30, term=1, title="Тест С2")
    start = sp.today()
    sp.assign(db, client.id, None, plan.id, start, kind="trial", ends_on=start + timedelta(days=6))
    db.commit()
    pkg, carried = sp.assign(db, client.id, None, plan.id, start)
    db.commit()
    assert (carried, pkg.opening_balance, sp.view(db, pkg)["totals"]["obligation"]) == (0, 0, 30)
    _, carried = sp.assign(db, client.id, None, plan.id, start)
    db.commit()
    assert carried == 30


@pytest.mark.parametrize("start", [date(2026, 1, 31), date(2026, 1, 29), date(2026, 3, 30), date(2028, 2, 29)])
def test_extend_month_from_month_end_equals_longer_term(db, start):
    """С3 приемки: «1 месяц и продлить на 1» кончается там же, где «сразу 2 месяца»."""
    client, _ = make_client(db)
    pkg = make_pkg(db, client, started=start, apm=3, term=1)
    sp.extend(db, client.id, None, months=1, at=start)
    assert (pkg.term_months, pkg.ends_on) == (2, None)
    assert sp.last_day(pkg) == sp.add_months(start, 2) - timedelta(days=1)


def test_far_end_dates_are_refused_not_500(db, web, gw, monkeypatch):
    """С4 приемки: дата окончания в 9999 году: понятный отказ, а не ValueError."""
    client, _ = make_client(db)
    plan = plan_of(db, apm=3, term=1, title="Тест С4")
    with pytest.raises(sp.PackageError) as e:
        sp.assign(db, client.id, None, plan.id, sp.today(), kind="trial", ends_on=date(9999, 12, 31))
    assert e.value.code == "term_too_long"
    db.rollback()
    make_pkg(db, client, started=sp.today(), apm=3, term=1)
    with pytest.raises(sp.PackageError) as e:
        sp.extend(db, client.id, None, until=date(9999, 12, 31))
    assert e.value.code == "extend_too_long"
    db.rollback()
    sign_in(web)
    cid = client_of(db)
    b = boss_of(gw, monkeypatch)
    url = "/api/admin/clients/%s" % cid
    r = b.put(url + "/package", json={"plan_id": str(plan.id), "started_on": sp.today().isoformat(), "kind": "trial",
                                      "ends_on": "9999-12-31"}, headers=H)
    assert r.status_code == 422 and r.json() == {"error": "term_too_long"}
    assert b.put(url + "/package", json={"plan_id": str(plan.id), "started_on": sp.today().isoformat()},
                 headers=H).status_code == 201
    r = b.post(url + "/package/extend", json={"until": "9999-12-31"}, headers=H)
    assert r.status_code == 422 and r.json() == {"error": "extend_too_long"}


def test_trial_for_exactly_a_month_keeps_its_end(db):
    """С5 приемки: пробный ровно на месяц (или продленный до конца месяца) хранит дату, а не падает CHECK."""
    client, _ = make_client(db)
    plan = plan_of(db, apm=30, term=1, title="Тест С5")
    start = sp.today()
    month_end = sp.add_months(start, 1) - timedelta(days=1)
    pkg, _ = sp.assign(db, client.id, None, plan.id, start, kind="trial", ends_on=month_end)
    db.commit()
    assert (pkg.kind, pkg.ends_on, pkg.term_months) == ("trial", month_end, 1)
    pkg, _ = sp.assign(db, client.id, None, plan.id, start, kind="trial", ends_on=start + timedelta(days=13))
    db.commit()
    sp.extend(db, client.id, None, until=month_end)
    db.commit()
    assert pkg.ends_on == month_end
    sp.extend(db, client.id, None, months=1)
    db.commit()
    assert (pkg.term_months, pkg.ends_on) == (2, sp.add_months(start, 2) - timedelta(days=1))


def test_extend_by_days_bounded_by_36_months(db):
    """Н5 приемки: продление днями не уводит последний день дальше 36 месяцев от начала."""
    client, _ = make_client(db)
    pkg = make_pkg(db, client, started=sp.today(), apm=3, term=1)
    for _ in range(2):
        sp.extend(db, client.id, None, days=366)
    with pytest.raises(sp.PackageError) as e:
        sp.extend(db, client.id, None, days=366)
    assert e.value.code == "term_too_long"
    assert sp.last_day(pkg) < sp.add_months(pkg.started_on, 36)


def test_paid_remainder_survives_trial_in_between(db):
    """Н6 приемки: платный остаток, перенесенный в пробный, при возврате в платный не теряется."""
    client, _ = make_client(db)
    plan = plan_of(db, apm=30, term=1, title="Тест Н6")
    start = sp.today()
    sp.assign(db, client.id, None, plan.id, start)
    db.commit()
    _, carried = sp.assign(db, client.id, None, plan.id, start, kind="trial", ends_on=start + timedelta(days=6))
    db.commit()
    assert carried == 30
    _, carried = sp.assign(db, client.id, None, plan.id, start)
    db.commit()
    assert carried == 30  # платный остаток, без 30 статей пробного
