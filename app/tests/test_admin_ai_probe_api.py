"""Лимиты расходов на замеры нейросетей в админке: только суперадмин, журнал платформы, предел владельца
(Issue #661). Сеть и платные запросы не используются."""
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text
from test_ai_probe_runner import approved_panel
from test_strategy_api import sign_boss

from echo_api import ai_probe_limits as lim
from echo_api.admin_routes import guarded
from echo_api.main import app
from echo_api.models import PlatformAuditLog

H = {"Origin": ORIGIN}
URL = "/api/admin/ai-probe"


def test_routes_are_closed_to_clients_and_to_plain_admins(web, db, gw, monkeypatch):
    sign_in(web)  # обычный клиент
    assert web.get(URL).status_code == 403
    assert web.put(URL + "/limits", json={"name": "day_total", "kop": 1}, headers=H).status_code == 403
    assert web.put(URL + "/live", json={"enabled": False}, headers=H).status_code == 403
    boss = sign_boss(gw, monkeypatch)
    assert boss.post("/api/admin/admins", json={"login": "olga"}, headers=H).status_code in (200, 201)
    assert not [p for p in guarded(app) if p.startswith(URL)]  # каждый маршрут проверяет суперадмина


def test_super_admin_reads_and_sets_limits_within_the_owner_cap(web, db, gw, monkeypatch):
    approved_panel(db)
    boss = sign_boss(gw, monkeypatch)
    state = boss.get(URL).json()
    assert state["mode"] == "off" and state["live"] is False and state["clients"] == 1
    assert state["limits"]["total_month"] == 0 and state["client_month_cap_kop"] == 45_500
    r = boss.put(URL + "/limits", json={"name": "total_month", "kop": 45_500}, headers=H)
    assert r.status_code == 200 and r.json()["limits"]["total_month"] == 45_500
    r = boss.put(URL + "/limits", json={"name": "client_month", "kop": 45_501}, headers=H)
    assert r.status_code == 422 and r.json() == {"error": "over_owner_cap"}
    r = boss.put(URL + "/limits", json={"name": "system_month", "kop": 9000, "system": "alice"}, headers=H)
    assert r.status_code == 200 and r.json()["limits"]["system_month"] == {"alice": 9000}
    assert boss.put(URL + "/limits", json={"name": "day_total", "kop": "5"}, headers=H).status_code == 422
    assert boss.put(URL + "/limits", json={"name": "day_total", "kop": 5, "x": 1}, headers=H).status_code == 422
    assert boss.put(URL + "/limits", json={"name": "day_total", "kop": 5, "system": "a"}, headers=H).json() == {
        "error": "bad_system"}
    r = boss.put(URL + "/live", json={"enabled": True}, headers=H)  # клиентский лимит еще ноль
    assert r.status_code == 409 and r.json() == {"error": "no_budget"}
    boss.put(URL + "/limits", json={"name": "client_month", "kop": 45_500}, headers=H)
    assert boss.put(URL + "/live", json={"enabled": True}, headers=H).json()["live"] is True
    assert lim.live_flag(db)
    rows = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action.like("ai_probe.%"))).all()
    assert {r.action for r in rows} == {"ai_probe.limit", "ai_probe.live"}
    assert all("key" not in str(r.detail).lower() for r in rows)


def test_changes_need_a_fresh_code_but_reading_does_not(web, db, gw, monkeypatch):
    """Изменение лимитов и флага live только в первые 10 минут после ввода кода (как у ключей ИИ)."""
    approved_panel(db)
    boss = sign_boss(gw, monkeypatch)
    db.execute(text("UPDATE user_session SET created_at = now() - make_interval(mins => 11)"))
    db.commit()
    assert boss.get(URL).status_code == 200
    for r in (boss.put(URL + "/limits", json={"name": "day_total", "kop": 5}, headers=H),
              boss.put(URL + "/live", json={"enabled": False}, headers=H)):
        assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})
    assert lim.load(db).day_total == 0


def test_state_shows_the_mode_from_the_environment(web, db, gw, monkeypatch):
    boss = sign_boss(gw, monkeypatch)
    monkeypatch.setenv(lim.MODE_ENV, "fake")
    assert boss.get(URL).json()["mode"] == "fake"
    monkeypatch.setenv(lim.MODE_ENV, "bogus")
    assert boss.get(URL).json()["mode"] == "off"
