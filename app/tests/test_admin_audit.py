"""Чтение журнала действий админки (Issue #191): раздел audit, пагинация, фильтр, формы значений."""
from helpers import ORIGIN, sign_in
from sqlalchemy import select
from test_admin_team import actions, login_as

from echo_api.models import AppUser, PlatformAuditLog

H = {"Origin": ORIGIN}


def boss_client(web, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    monkeypatch.setenv("ECHO_SIGNUP", "open")
    sign_in(web)
    return web


def test_anonymous_and_client_have_no_access(web, db, gw, monkeypatch):
    assert web.get("/api/admin/audit").status_code == 401
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    monkeypatch.setenv("ECHO_SIGNUP", "open")
    c, _ = login_as(gw, "9009", "klient")
    assert (c.get("/api/admin/audit").status_code, c.get("/api/admin/audit").json()) == (403, {"error": "admin_only"})


def test_admin_needs_open_section(web, db, gw, monkeypatch):
    boss = boss_client(web, monkeypatch)
    olga, _ = login_as(gw, "3003", "olga")
    boss.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    sign_in(olga)  # выдача роли закрыла прежний сеанс
    assert olga.get("/api/admin/audit").json() == {"error": "section_closed"}
    olga_id = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "olga"))
    r = boss.put(f"/api/admin/admins/{olga_id}/sections", json={"sections": ["audit"]}, headers=H)
    assert r.status_code == 200, r.text
    r = olga.get("/api/admin/audit")
    assert r.status_code == 200 and r.json()["items"]


def test_listing_order_paging_and_filter(web, db, gw, monkeypatch):
    boss = boss_client(web, monkeypatch)
    boss.put("/api/admin/signup", json={"mode": "allowlist"}, headers=H)
    boss.post("/api/admin/signup/allowlist", json={"login": "anna"}, headers=H)
    boss.put("/api/admin/signup", json={"mode": "closed"}, headers=H)
    names = actions(db)
    r = boss.get("/api/admin/audit").json()
    got = [i["action"] for i in r["items"]]
    assert got == list(reversed(names)) and r["next_before"] is None
    top = r["items"][0]
    assert top["actor_role"] == "super_admin" and top["actor_name"] and top["at"]
    page = boss.get("/api/admin/audit?limit=2").json()
    assert len(page["items"]) == 2 and page["next_before"] == page["items"][-1]["id"]
    rest = boss.get(f"/api/admin/audit?limit=100&before={page['next_before']}").json()
    assert [i["action"] for i in page["items"] + rest["items"]] == got
    only = boss.get("/api/admin/audit?action=signup").json()["items"]
    assert only and all(i["action"].startswith("signup.") for i in only)
    assert boss.get("/api/admin/audit?action=sign%25").json()["items"] == []  # знак % не маска


def test_detail_keeps_only_plain_values(web, db, gw, monkeypatch):
    boss = boss_client(web, monkeypatch)
    detail = {"ok": True, "n": 3, "s": "я" * 500, "l": ["a", 1, {"k": "v"}], "d": {"secret": "zzz"}}
    db.add(PlatformAuditLog(actor_role="system", action="x.test", object_id="1", detail=detail))
    db.commit()
    item = boss.get("/api/admin/audit?action=x.test").json()["items"][0]
    assert item["actor_name"] is None
    assert item["detail"] == {"ok": True, "n": 3, "s": "я" * 200, "l": ["a", 1]}
    assert "zzz" not in boss.get("/api/admin/audit").text


def test_bad_params(web, db, gw, monkeypatch):
    boss = boss_client(web, monkeypatch)
    assert boss.get("/api/admin/audit?limit=0").status_code == 422
    assert boss.get("/api/admin/audit?limit=101").status_code == 422
    assert boss.get("/api/admin/audit?before=%d" % 2**63).status_code == 422  # вне bigint: было 500
    assert boss.get("/api/admin/audit?action=a%00b").status_code == 422  # NUL в PostgreSQL: было 500
