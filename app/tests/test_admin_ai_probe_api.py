"""Лимиты расходов на замеры нейросетей в админке: только суперадмин, журнал платформы, предел владельца
(Issue #661). Сеть и платные запросы не используются."""
from helpers import ORIGIN, sign_in
from sqlalchemy import select
from test_ai_probe_runner import approved_panel
from test_strategy_api import sign_boss

from echo_api import ai_probe_limits as lim
from echo_api.admin_routes import guarded
from echo_api.main import app
from echo_api.models import AppUser, PlatformAuditLog

H = {"Origin": ORIGIN}
URL = "/api/admin/ai-probe"


def test_routes_are_closed_to_clients_and_to_plain_admins(web, db, gw, monkeypatch):
    sign_in(web)  # обычный клиент
    assert web.get(URL).status_code == 403
    assert web.put(URL + "/live", json={"enabled": False}, headers=H).status_code == 403
    boss = sign_boss(gw, monkeypatch)
    assert boss.post("/api/admin/admins", json={"login": "olga"}, headers=H).status_code in (200, 201)
    assert not [p for p in guarded(app) if p.startswith(URL)]  # каждый маршрут проверяет суперадмина


def test_super_admin_reads_limits_and_stops_the_probe(web, db, gw, monkeypatch):
    approved_panel(db)
    boss = sign_boss(gw, monkeypatch)
    state = boss.get(URL).json()
    assert state["mode"] == "off" and state["live"] is False and state["clients"] == 1
    assert state["limits"]["total_month"] == 0 and state["client_month_cap_kop"] == 45_500
    who = db.scalar(select(AppUser).where(AppUser.platform_role == "super_admin"))
    lim.set_limit(db, who, "total_month", 45_500)
    lim.set_limit(db, who, "system_month", 9000, system="alice")
    db.commit()
    limits = boss.get(URL).json()["limits"]
    assert limits["total_month"] == 45_500 and limits["system_month"] == {"alice": 9000}
    monkeypatch.setenv(lim.MODE_ENV, "live")  # даже так: включает только launch, где сверяются сумма и ключи
    assert boss.put(URL + "/live", json={"enabled": True}, headers=H).status_code == 422 and not lim.live_flag(db)
    assert boss.put(URL + "/live", json={"enabled": False}, headers=H).json()["live"] is False
    rows = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action.like("ai_probe.%"))).all()
    assert {r.action for r in rows} == {"ai_probe.limit", "ai_probe.live"}
    assert all("key" not in str(r.detail).lower() for r in rows)


def test_state_shows_the_mode_from_the_environment(web, db, gw, monkeypatch):
    boss = sign_boss(gw, monkeypatch)
    monkeypatch.setenv(lim.MODE_ENV, "fake")
    assert boss.get(URL).json()["mode"] == "fake"
    monkeypatch.setenv(lim.MODE_ENV, "bogus")
    assert boss.get(URL).json()["mode"] == "off"
